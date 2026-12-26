import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from inkloop.agent_docs import (
    AGENTS_END,
    AGENTS_START,
    CLAUDE_END,
    CLAUDE_START,
    AgentGuideInstaller,
)
from inkloop.domain import ForbiddenError, ValidationError


class AgentGuideInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)

    def run_cli(self, *args, project=None, fail=False):
        target = self.project if project is None else project
        cmd = [sys.executable, str(ROOT / "inkloop"), "--project", str(target), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if fail:
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_install_works_without_task_db_and_is_idempotent(self):
        # Target project has no .inkloop/task.db yet.
        self.assertFalse((self.project / ".inkloop").exists())
        out = json.loads(self.run_cli("agent", "install", "--json"))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["file"], "AGENTS.md")
        self.assertEqual(out[0]["status"], "created")
        expected_cmd = str((ROOT / "inkloop").resolve())
        self.assertEqual(out[0]["command"], expected_cmd)

        agents_text = (self.project / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(AGENTS_START, agents_text)
        self.assertIn(AGENTS_END, agents_text)
        self.assertIn(f"`{expected_cmd} show --json`", agents_text)
        self.assertIn("merged: true", agents_text)
        # Must NOT leak Inkloop-repo-specific rules (e.g. restarting inkloop serve).
        self.assertNotIn("重启本机", agents_text)
        self.assertNotIn("serve", agents_text)
        self.assertFalse((self.project / "CLAUDE.md").exists())

        # Re-running with identical arguments is a no-op (unchanged).
        second = json.loads(self.run_cli("agent", "install", "--json"))
        self.assertEqual(second[0]["status"], "unchanged")
        self.assertEqual((self.project / "AGENTS.md").read_text(encoding="utf-8"), agents_text)

    def test_preserves_existing_agents_content_crlf_and_updates_only_managed_block(self):
        agents = self.project / "AGENTS.md"
        original = "# My Project\r\n\r\n- Keep this rule verbatim.\r\n"
        agents.write_bytes(original.encode("utf-8"))

        first = json.loads(self.run_cli("agent", "install", "--cmd", "/tmp/my inkloop/inkloop", "--json"))
        self.assertEqual(first[0]["status"], "appended")
        self.assertEqual(first[0]["command"], "'/tmp/my inkloop/inkloop'")

        after_append = agents.read_bytes().decode("utf-8")
        self.assertTrue(after_append.startswith(original))
        self.assertIn("\r\n", after_append)
        self.assertIn("`'/tmp/my inkloop/inkloop' show --json`", after_append)

        # User adds a custom section AFTER the managed block.
        trailing = "\r\n## Local Notes\r\nDo not overwrite me.\r\n"
        agents.write_bytes((after_append + trailing).encode("utf-8"))

        # Re-installing with --cmd inkloop updates ONLY the managed span.
        updated = json.loads(self.run_cli("agent", "install", "--cmd", "inkloop", "--json"))
        self.assertEqual(updated[0]["status"], "updated")
        after_update = agents.read_bytes().decode("utf-8")
        self.assertTrue(after_update.startswith(original))
        self.assertTrue(after_update.endswith(trailing))
        self.assertIn("`inkloop show --json`", after_update)
        self.assertNotIn("/tmp/my inkloop/inkloop", after_update)
        self.assertEqual(after_update.count(AGENTS_START), 1)
        self.assertEqual(after_update.count(AGENTS_END), 1)

        # Uninstall removes only the managed block and keeps both original sections intact.
        removed = json.loads(self.run_cli("agent", "uninstall", "--json"))
        self.assertEqual(removed[0]["status"], "removed_block")
        after_remove = agents.read_bytes().decode("utf-8")
        self.assertNotIn(AGENTS_START, after_remove)
        self.assertIn("Keep this rule verbatim.", after_remove)
        self.assertIn("Do not overwrite me.", after_remove)

    def test_claude_reference_create_existing_append_and_uninstall(self):
        # Fresh project with --claude creates both AGENTS.md and CLAUDE.md.
        res = json.loads(self.run_cli("agent", "install", "--claude", "--cmd", "inkloop", "--json"))
        self.assertEqual([(r["file"], r["status"]) for r in res], [("AGENTS.md", "created"), ("CLAUDE.md", "created")])
        self.assertEqual((self.project / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n")

        # Re-run detects existing @AGENTS.md and leaves CLAUDE.md unchanged.
        res2 = json.loads(self.run_cli("agent", "install", "--claude", "--cmd", "inkloop", "--json"))
        self.assertEqual([(r["file"], r["status"]) for r in res2], [("AGENTS.md", "unchanged"), ("CLAUDE.md", "unchanged")])

        # Uninstall --claude deletes both files since they only contained Inkloop content.
        un = json.loads(self.run_cli("agent", "uninstall", "--claude", "--json"))
        self.assertEqual(
            [(r["file"], r["status"]) for r in un],
            [("AGENTS.md", "removed_file"), ("CLAUDE.md", "removed_file")],
        )
        self.assertFalse((self.project / "AGENTS.md").exists())
        self.assertFalse((self.project / "CLAUDE.md").exists())

        # Existing CLAUDE.md with custom text gets a managed reference block and preserves original text.
        claude = self.project / "CLAUDE.md"
        claude.write_text("# Claude Instructions\n\nCustom guidance.\n", encoding="utf-8")
        res3 = json.loads(self.run_cli("agent", "install", "--claude", "--cmd", "inkloop", "--json"))
        self.assertEqual(res3[1]["status"], "appended")
        c_text = claude.read_text(encoding="utf-8")
        self.assertIn("Custom guidance.", c_text)
        self.assertIn(CLAUDE_START, c_text)
        self.assertIn("@AGENTS.md", c_text)
        self.assertIn(CLAUDE_END, c_text)

        # Uninstall --claude strips only the managed block from CLAUDE.md.
        un2 = json.loads(self.run_cli("agent", "uninstall", "--claude", "--json"))
        self.assertEqual(un2[1]["status"], "removed_block")
        self.assertEqual(claude.read_text(encoding="utf-8"), "# Claude Instructions\n\nCustom guidance.\n")

    def test_security_and_validation_guards(self):
        # Refuses to run on Inkloop's own repository root so repo AGENTS.md is never polluted.
        err = self.run_cli("agent", "install", project=ROOT, fail=True)
        self.assertIn("Inkloop 仓库本身", err)

        # Rejects non-existent project directory.
        self.run_cli("agent", "install", project=self.project / "missing-dir", fail=True)

        # Rejects invalid --cmd values.
        for bad_cmd in ("", "   ", "inkloop\nrm -rf /", "ink`id`loop"):
            self.run_cli("agent", "install", "--cmd", bad_cmd, fail=True)

        # Rejects symlink pointing outside target project.
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / "outside.md"
        secret.write_text("do not touch", encoding="utf-8")
        (self.project / "AGENTS.md").symlink_to(secret)
        with self.assertRaises(ForbiddenError):
            AgentGuideInstaller(self.project).install(cmd="inkloop")
        self.assertEqual(secret.read_text(encoding="utf-8"), "do not touch")
        (self.project / "AGENTS.md").unlink()

        # Rejects corrupted/unclosed markers without altering file.
        corrupt = f"# Guide\n\n{AGENTS_START}\npartial\n"
        (self.project / "AGENTS.md").write_text(corrupt, encoding="utf-8")
        with self.assertRaises(ValidationError):
            AgentGuideInstaller(self.project).install(cmd="inkloop")
        self.assertEqual((self.project / "AGENTS.md").read_text(encoding="utf-8"), corrupt)

        # Rejects directory named AGENTS.md.
        (self.project / "AGENTS.md").unlink()
        (self.project / "AGENTS.md").mkdir()
        with self.assertRaises(ValidationError):
            AgentGuideInstaller(self.project).install(cmd="inkloop")


if __name__ == "__main__":
    unittest.main()
