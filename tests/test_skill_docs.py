import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from inkloop.domain import ForbiddenError, ValidationError
from inkloop.skill_docs import SKILL_MARKER, SkillInstaller


class SkillInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.fake_home = self.base / "home"
        self.fake_home.mkdir()

    def run_cli(self, *args, cwd=None, fail=False):
        env = dict(os.environ)
        env["HOME"] = str(self.fake_home)
        cmd = [sys.executable, str(ROOT / "inkloop"), *args]
        proc = subprocess.run(cmd, cwd=cwd or ROOT, env=env, capture_output=True, text=True)
        if fail:
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_two_projects_acceptance_install_once_use_across_projects_and_leave_project_files_untouched(self):
        # Simulate user home with Codex and Claude directories already present.
        (self.fake_home / ".codex").mkdir()
        (self.fake_home / ".claude").mkdir()

        # Project A has custom AGENTS.md and CLAUDE.md; Project B has neither.
        proj_a = self.base / "project-a"
        proj_b = self.base / "project-b"
        proj_a.mkdir()
        proj_b.mkdir()
        orig_agents_a = "# Project A Custom Rules\n\nDo not modify this file.\n"
        orig_claude_a = "# Project A Claude Rules\n"
        (proj_a / "AGENTS.md").write_text(orig_agents_a, encoding="utf-8")
        (proj_a / "CLAUDE.md").write_text(orig_claude_a, encoding="utf-8")

        # Install Skill ONCE (no task.db needed, no --project needed).
        installed = json.loads(self.run_cli("skill", "install", "--json", cwd=proj_a))
        self.assertEqual(
            [(r["target"], r["status"]) for r in installed],
            [("codex", "created"), ("claude", "created")],
        )
        codex_skill = self.fake_home / ".codex/skills/inkloop/SKILL.md"
        claude_skill = self.fake_home / ".claude/skills/inkloop/SKILL.md"
        self.assertTrue(codex_skill.is_file())
        self.assertTrue(claude_skill.is_file())

        # Installing Skill never initializes .inkloop/task.db or touches any project instruction files.
        self.assertFalse((proj_a / ".inkloop").exists())
        self.assertFalse((proj_b / ".inkloop").exists())
        self.assertEqual((proj_a / "AGENTS.md").read_text(encoding="utf-8"), orig_agents_a)
        self.assertEqual((proj_a / "CLAUDE.md").read_text(encoding="utf-8"), orig_claude_a)
        self.assertFalse((proj_b / "AGENTS.md").exists())
        self.assertFalse((proj_b / "CLAUDE.md").exists())

        # Verify Skill content is concise, omits Inkloop-repo-only rules and defensive trigger boilerplate.
        skill_text = codex_skill.read_text(encoding="utf-8")
        self.assertIn("name: inkloop", skill_text)
        self.assertIn("description:", skill_text)
        self.assertIn(".inkloop/task.db", skill_text)
        self.assertNotIn("Do NOT trigger", skill_text)
        self.assertNotIn("触发条件", skill_text)
        self.assertNotIn("重启本机", skill_text)
        self.assertNotIn("serve", skill_text)

        # Initialize independent tasks in Project A and Project B, then run the exact show command embedded in SKILL.md.
        self.run_cli("--project", str(proj_a), "init", "项目 A 的任务")
        self.run_cli("--project", str(proj_a), "add", "A 节点")
        self.run_cli("--project", str(proj_b), "init", "项目 B 的任务")
        self.run_cli("--project", str(proj_b), "add", "B 节点")

        match = re.search(r"`([^`]+ show --json)`", skill_text)
        self.assertIsNotNone(match)
        embedded_cmd = match.group(1)

        out_a = json.loads(subprocess.check_output(embedded_cmd, shell=True, cwd=proj_a, text=True))
        out_b = json.loads(subprocess.check_output(embedded_cmd, shell=True, cwd=proj_b, text=True))
        self.assertEqual(out_a["title"], "项目 A 的任务")
        self.assertEqual([n["title"] for n in out_a["nodes"]], ["A 节点"])
        self.assertEqual(out_b["title"], "项目 B 的任务")
        self.assertEqual([n["title"] for n in out_b["nodes"]], ["B 节点"])

        # Re-install (idempotent), update (--cmd), and uninstall.
        reinstall = json.loads(self.run_cli("skill", "install", "--json", cwd=proj_b))
        self.assertEqual([r["status"] for r in reinstall], ["unchanged", "unchanged"])

        updated = json.loads(self.run_cli("skill", "install", "--cmd", "inkloop", "--json"))
        self.assertEqual([r["status"] for r in updated], ["updated", "updated"])
        self.assertIn("`inkloop show --json`", codex_skill.read_text(encoding="utf-8"))

        removed = json.loads(self.run_cli("skill", "uninstall", "--json"))
        self.assertEqual([(r["target"], r["status"]) for r in removed], [("codex", "removed"), ("claude", "removed")])
        self.assertFalse(codex_skill.exists())
        self.assertFalse(claude_skill.exists())
        self.assertFalse(codex_skill.parent.exists())

        # Both projects' instruction files remain 100% untouched after install, update, and uninstall.
        self.assertEqual((proj_a / "AGENTS.md").read_text(encoding="utf-8"), orig_agents_a)
        self.assertEqual((proj_a / "CLAUDE.md").read_text(encoding="utf-8"), orig_claude_a)
        self.assertFalse((proj_b / "AGENTS.md").exists())
        self.assertFalse((proj_b / "CLAUDE.md").exists())

    def test_auto_fallback_custom_dir_explicit_targets_and_quoted_cmd(self):
        # Empty HOME falls back to ~/.agents/skills/inkloop/SKILL.md.
        res = json.loads(self.run_cli("skill", "install", "--cmd", "/tmp/my inkloop/inkloop", "--json"))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["target"], "agents")
        self.assertEqual(res[0]["status"], "created")
        self.assertEqual(res[0]["command"], "'/tmp/my inkloop/inkloop'")
        agents_skill = self.fake_home / ".agents/skills/inkloop/SKILL.md"
        self.assertIn("`'/tmp/my inkloop/inkloop' show --json`", agents_skill.read_text(encoding="utf-8"))

        # Explicit --target all installs into all 4 standard roots.
        res_all = json.loads(self.run_cli("skill", "install", "--target", "all", "--cmd", "inkloop", "--json"))
        self.assertEqual([r["target"] for r in res_all], ["agents", "codex", "claude", "antigravity"])
        self.assertEqual([r["status"] for r in res_all], ["updated", "created", "created", "created"])

        # Custom --dir works independently and rejects combining with --target.
        custom = self.base / "custom-skills"
        res_custom = json.loads(self.run_cli("skill", "install", "--dir", str(custom), "--cmd", "inkloop", "--json"))
        self.assertEqual(res_custom[0]["target"], "custom")
        self.assertTrue((custom / "inkloop/SKILL.md").is_file())
        self.run_cli("skill", "install", "--dir", str(custom), "--target", "codex", fail=True)

        # Uninstall from custom --dir removes cleanly.
        un_custom = json.loads(self.run_cli("skill", "uninstall", "--dir", str(custom), "--json"))
        self.assertEqual(un_custom[0]["status"], "removed")
        self.assertFalse((custom / "inkloop").exists())
        un_again = json.loads(self.run_cli("skill", "uninstall", "--dir", str(custom), "--json"))
        self.assertEqual(un_again[0]["status"], "not_installed")

    def test_security_and_unmanaged_skill_guards(self):
        # Rejects invalid --cmd values.
        for bad_cmd in ("", "   ", "inkloop\nrm -rf /", "ink`id`loop"):
            self.run_cli("skill", "install", "--cmd", bad_cmd, fail=True)

        # Refuses to overwrite or delete an unmanaged hand-written inkloop/SKILL.md.
        custom = self.base / "user-skills"
        handwritten_dir = custom / "inkloop"
        handwritten_dir.mkdir(parents=True)
        handwritten = handwritten_dir / "SKILL.md"
        handwritten.write_text("---\nname: inkloop\n---\n# My custom skill\n", encoding="utf-8")

        installer = SkillInstaller(self.fake_home)
        with self.assertRaises(ValidationError):
            installer.install(cmd="inkloop", custom_dir=custom)
        with self.assertRaises(ValidationError):
            installer.uninstall(custom_dir=custom)
        self.assertIn("# My custom skill", handwritten.read_text(encoding="utf-8"))

        # Rejects symlink escaping skills root.
        outside = self.base / "outside.md"
        outside.write_text(f"{SKILL_MARKER}\noutside", encoding="utf-8")
        handwritten.unlink()
        handwritten.symlink_to(outside)
        with self.assertRaises(ForbiddenError):
            installer.install(cmd="inkloop", custom_dir=custom)
        with self.assertRaises(ForbiddenError):
            installer.uninstall(custom_dir=custom)
        self.assertTrue(outside.is_file())


if __name__ == "__main__":
    unittest.main()
