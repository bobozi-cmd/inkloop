import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from inkloop.domain import ForbiddenError, ValidationError
from inkloop.installer import (
    LAUNCHER_MARKER,
    MANIFEST_NAME,
    PATH_BLOCK_END,
    PATH_BLOCK_START,
    StandaloneInstaller,
)
from inkloop.skill_docs import SKILL_MARKER


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _make_source_tarball(dest_tar: Path) -> Path:
    """Package the current repository's src/ and scripts/ into a GitHub-style tarball."""
    with tarfile.open(dest_tar, "w:gz") as tf:
        for rel in ("src", "scripts", "pyproject.toml", "README.md", "LICENSE"):
            full = ROOT / rel
            if not full.exists():
                continue
            if full.is_file():
                tf.add(full, arcname=f"inkloop-main/{rel}")
            else:
                for path in sorted(full.rglob("*")):
                    if "__pycache__" in path.parts or path.name == ".DS_Store" or path.suffix in (".pyc", ".pyo"):
                        continue
                    arc = Path("inkloop-main") / path.relative_to(ROOT)
                    tf.add(path, arcname=arc.as_posix(), recursive=False)
    return dest_tar


def _http_get(url: str):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read()


class StandaloneInstallAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.fake_home = self.base / "home"
        self.fake_home.mkdir()

    def _clean_env(self, *, home: Path = None, shell: str = "/bin/zsh", path_val: str = None) -> dict:
        env = {
            "HOME": str(home or self.fake_home),
            "SHELL": shell,
            "PATH": path_val if path_val is not None else "/usr/bin:/bin",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        return env

    def test_end_to_end_no_source_repo_install_multi_project_serve_skill_and_uninstall(self):
        # 1. Prepare a pre-existing registered project B (with existing task.db and ~/.inkloop/projects.json)
        #    and an uninitialized project A containing custom AGENTS.md / CLAUDE.md.
        proj_a = self.base / "new-project-a"
        proj_b = self.base / "existing-project-b"
        proj_a.mkdir()
        proj_b.mkdir()
        orig_agents = "# Project A Rules\nDo not touch.\n"
        orig_claude = "@AGENTS.md\n"
        (proj_a / "AGENTS.md").write_text(orig_agents, encoding="utf-8")
        (proj_a / "CLAUDE.md").write_text(orig_claude, encoding="utf-8")

        # Seed existing ~/.zshrc user line, project B task DB, and ~/.inkloop/projects.json.
        zshrc = self.fake_home / ".zshrc"
        zshrc.write_text("# user existing zsh config\nexport MY_TEST_VAR=1\n", encoding="utf-8")

        seed_env = dict(os.environ)
        seed_env["HOME"] = str(self.fake_home)
        subprocess.run(
            [sys.executable, str(ROOT / "inkloop"), "--project", str(proj_b), "init", "已有项目 B 任务"],
            env=seed_env,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [sys.executable, str(ROOT / "inkloop"), "--project", str(proj_b), "add", "B 的既有节点"],
            env=seed_env,
            check=True,
            capture_output=True,
            text=True,
        )
        reg_out = subprocess.run(
            [sys.executable, str(ROOT / "inkloop"), "project", "add", str(proj_b), "--alias", "老项目B", "--json"],
            env=seed_env,
            check=True,
            capture_output=True,
            text=True,
        )
        proj_b_id = json.loads(reg_out.stdout)["id"]

        # 2. Simulate `curl ... | sh` in an environment with NO source repository checkout:
        #    pipe install.sh via stdin and pull from a temporary file:// tarball, then delete the tarball!
        tarball = _make_source_tarball(self.base / "inkloop-release.tar.gz")
        install_script_text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        env = self._clean_env(shell="/bin/zsh")

        proc = subprocess.run(
            [
                "/bin/sh",
                "-s",
                "--",
                "--archive-url",
                tarball.resolve().as_uri(),
                "--python",
                sys.executable,
                "--json",
            ],
            input=install_script_text,
            cwd=proj_a,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        installed = json.loads(proc.stdout)
        self.assertEqual(installed["status"], "installed")
        bin_path = Path(installed["bin_path"])
        self.assertEqual(bin_path, (self.fake_home / ".local" / "bin" / "inkloop").resolve())
        self.assertTrue(bin_path.is_file())

        # Remove the temporary tarball so no source/archive copy remains anywhere in temp workspace.
        tarball.unlink()

        # 3. Verify install did NOT modify project A's AGENTS.md/CLAUDE.md or auto-init project A.
        self.assertEqual((proj_a / "AGENTS.md").read_text(encoding="utf-8"), orig_agents)
        self.assertEqual((proj_a / "CLAUDE.md").read_text(encoding="utf-8"), orig_claude)
        self.assertFalse((proj_a / ".inkloop").exists())

        # 4. Verify installed Skill points to the installed CLI, NOT the source repository.
        skill_file = self.fake_home / ".agents" / "skills" / "inkloop" / "SKILL.md"
        self.assertTrue(skill_file.is_file())
        skill_text = skill_file.read_text(encoding="utf-8")
        self.assertIn(SKILL_MARKER, skill_text)
        self.assertNotIn(str(ROOT), skill_text)
        self.assertIn(str(bin_path), skill_text)

        # 5. Verify a new terminal sourcing ~/.zshrc finds `inkloop` on PATH from any directory.
        new_term = subprocess.run(
            ["/bin/sh", "-c", '. "$HOME/.zshrc" && command -v inkloop && inkloop --version'],
            cwd=self.base,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(new_term.returncode, 0, new_term.stderr)
        term_lines = [line.strip() for line in new_term.stdout.splitlines() if line.strip()]
        self.assertEqual(Path(term_lines[0]).resolve(), bin_path)
        self.assertTrue(term_lines[1].startswith("inkloop "))

        # 6. Use installed `inkloop` in new Project A: init, add, show.
        run_env = self._clean_env(path_val=f"{bin_path.parent}:/usr/bin:/bin")
        subprocess.run(["inkloop", "init", "新项目 A 任务"], cwd=proj_a, env=run_env, check=True, capture_output=True)
        subprocess.run(["inkloop", "add", "A 的新节点"], cwd=proj_a, env=run_env, check=True, capture_output=True)
        show_a = json.loads(
            subprocess.check_output(["inkloop", "show", "--brief", "--json"], cwd=proj_a, env=run_env, text=True)
        )
        self.assertEqual(show_a["title"], "新项目 A 任务")
        self.assertEqual([g["title"] for g in show_a["groups"]], ["A 的新节点"])

        # 7. Start `inkloop serve` from Project A and verify Web assets + switching to pre-registered Project B.
        port = _free_port()
        srv = subprocess.Popen(
            ["inkloop", "serve", "--port", str(port)],
            cwd=proj_a,
            env=run_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            base_url = f"http://127.0.0.1:{port}"
            projects_payload = None
            for _ in range(50):
                if srv.poll() is not None:
                    out, err = srv.communicate()
                    self.fail(f"inkloop serve exited early ({srv.returncode}): {out}\n{err}")
                try:
                    code, raw = _http_get(f"{base_url}/api/projects")
                    if code == 200:
                        projects_payload = json.loads(raw.decode("utf-8"))
                        break
                except OSError:
                    time.sleep(0.1)
            self.assertIsNotNone(projects_payload, "inkloop serve did not become ready in time")

            # Verify Web UI assets load directly from installed ~/.local/share/inkloop/app/inkloop/web.
            for asset_path in ("/", "/style.css", "/js/main.js", "/vendor/marked.esm.js"):
                code, body = _http_get(f"{base_url}{asset_path}")
                self.assertEqual(code, 200, asset_path)
                self.assertGreater(len(body), 0, asset_path)

            # Verify top-bar switcher sees both Project A and pre-existing registered Project B.
            by_id = {item["id"]: item for item in projects_payload["projects"]}
            self.assertIn(proj_b_id, by_id)
            self.assertEqual(by_id[proj_b_id]["display_name"], "老项目B")
            self.assertEqual(len(by_id), 2)

            # Verify Project A (default) and Project B (?project=) tasks are completely independent.
            _, raw_a = _http_get(f"{base_url}/api/task")
            task_a = json.loads(raw_a.decode("utf-8"))
            self.assertEqual(task_a["title"], "新项目 A 任务")
            self.assertEqual([n["title"] for n in task_a["nodes"]], ["A 的新节点"])

            _, raw_b = _http_get(f"{base_url}/api/task?project={proj_b_id}")
            task_b = json.loads(raw_b.decode("utf-8"))
            self.assertEqual(task_b["title"], "已有项目 B 任务")
            self.assertEqual([n["title"] for n in task_b["nodes"]], ["B 的既有节点"])
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait(timeout=5)
            if srv.stdout:
                srv.stdout.close()
            if srv.stderr:
                srv.stderr.close()

        # 8. Assistant executes exact command from SKILL.md WITHOUT ~/.local/bin on PATH!
        match = re.search(r"`([^`]+ show --brief --json)`", skill_text)
        self.assertIsNotNone(match)
        embedded_cmd = match.group(1)
        bare_env = self._clean_env(path_val="/usr/bin:/bin")
        skill_read_a = json.loads(subprocess.check_output(embedded_cmd, shell=True, cwd=proj_a, env=bare_env, text=True))
        skill_read_b = json.loads(subprocess.check_output(embedded_cmd, shell=True, cwd=proj_b, env=bare_env, text=True))
        self.assertEqual(skill_read_a["title"], "新项目 A 任务")
        self.assertEqual(skill_read_b["title"], "已有项目 B 任务")

        # 9. Re-running `inkloop skill install` from installed binary keeps installed CLI path (never repo path).
        re_skill = json.loads(
            subprocess.check_output(["inkloop", "skill", "install", "--json"], cwd=proj_a, env=run_env, text=True)
        )
        self.assertEqual(re_skill["status"], "unchanged")
        self.assertEqual(re_skill["command"], str(bin_path))

        # 10. `inkloop self status` and `inkloop self uninstall` cleanly remove install while keeping user data.
        status_info = json.loads(
            subprocess.check_output(["inkloop", "self", "status", "--json"], cwd=self.base, env=run_env, text=True)
        )
        self.assertTrue(status_info["installed"])
        self.assertEqual(status_info["mode"], "standalone")

        uninst = json.loads(
            subprocess.check_output(["inkloop", "self", "uninstall", "--json"], cwd=self.base, env=run_env, text=True)
        )
        self.assertEqual(uninst["status"], "uninstalled")
        self.assertTrue(uninst["removed_bin"])
        self.assertTrue(uninst["removed_app"])
        self.assertFalse(bin_path.exists())
        self.assertFalse((self.fake_home / ".local" / "share" / "inkloop").exists())
        self.assertFalse(skill_file.exists())

        # User's zshrc custom lines, project DBs, and ~/.inkloop/projects.json are all preserved!
        zshrc_after = zshrc.read_text(encoding="utf-8")
        self.assertIn("export MY_TEST_VAR=1", zshrc_after)
        self.assertNotIn(PATH_BLOCK_START, zshrc_after)
        self.assertNotIn(PATH_BLOCK_END, zshrc_after)
        self.assertTrue((proj_a / ".inkloop" / "task.db").is_file())
        self.assertTrue((proj_b / ".inkloop" / "task.db").is_file())
        self.assertTrue((self.fake_home / ".inkloop" / "projects.json").is_file())

    def test_spaces_in_paths_custom_skill_dirs_idempotent_reinstall_and_script_uninstall(self):
        spaced_home = self.base / "user home with spaces"
        spaced_home.mkdir()
        custom_app = spaced_home / "opt share" / "inkloop"
        custom_bin = spaced_home / "my bin"
        claude_skills = spaced_home / ".claude" / "skills"
        agents_skills = spaced_home / ".agents" / "skills"

        env = self._clean_env(home=spaced_home, shell="/bin/zsh")
        install_cmd = [
            "/bin/sh",
            str(ROOT / "scripts" / "install.sh"),
            "--home",
            str(custom_app),
            "--bin-dir",
            str(custom_bin),
            "--skill-dir",
            str(agents_skills),
            "--skill-dir",
            str(claude_skills),
            "--python",
            sys.executable,
            "--json",
        ]
        first = json.loads(subprocess.check_output(install_cmd, env=env, text=True))
        self.assertEqual(first["status"], "installed")
        self.assertEqual(len(first["skills"]), 2)
        self.assertTrue((agents_skills / "inkloop" / "SKILL.md").is_file())
        self.assertTrue((claude_skills / "inkloop" / "SKILL.md").is_file())

        # Running installed CLI from spaced path works cleanly.
        ver = subprocess.check_output([str(custom_bin / "inkloop"), "--version"], env=env, text=True).strip()
        self.assertTrue(ver.startswith("inkloop "))

        # Sourcing ~/.zshrc puts spaced bin dir on PATH cleanly.
        path_check = subprocess.check_output(
            ["/bin/sh", "-c", '. "$HOME/.zshrc" && inkloop --version'],
            env=env,
            text=True,
        ).strip()
        self.assertEqual(path_check, ver)

        # Re-running install is idempotent (no duplicate PATH block in ~/.zshrc).
        second = json.loads(subprocess.check_output(install_cmd, env=env, text=True))
        self.assertEqual(second["status"], "installed")
        self.assertTrue(all(s["status"] == "unchanged" for s in second["skills"]))
        zshrc_text = (spaced_home / ".zshrc").read_text(encoding="utf-8")
        self.assertEqual(zshrc_text.count(PATH_BLOCK_START), 1)
        self.assertEqual(zshrc_text.count(PATH_BLOCK_END), 1)

        # Piped `install.sh --uninstall` works with zero source repo reference!
        script_text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        un = subprocess.run(
            ["/bin/sh", "-s", "--", "--uninstall", "--home", str(custom_app), "--bin-dir", str(custom_bin), "--json"],
            input=script_text,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(un.returncode, 0, un.stderr)
        un_data = json.loads(un.stdout)
        self.assertEqual(un_data["status"], "uninstalled")
        self.assertFalse((custom_bin / "inkloop").exists())
        self.assertFalse(custom_app.exists())
        self.assertFalse((agents_skills / "inkloop" / "SKILL.md").exists())
        self.assertFalse((claude_skills / "inkloop" / "SKILL.md").exists())

    def test_security_guards_unmanaged_files_symlinks_and_tar_traversal(self):
        installer = StandaloneInstaller(home_dir=self.fake_home, shell_path="/bin/zsh")

        # 1. Refuses to overwrite an unmanaged bin/inkloop before creating app/.
        bin_dir = self.fake_home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        existing_bin = bin_dir / "inkloop"
        existing_bin.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
        with self.assertRaises(ValidationError):
            installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable)
        self.assertEqual(existing_bin.read_text(encoding="utf-8"), "#!/bin/sh\necho custom\n")
        self.assertFalse((self.fake_home / ".local" / "share" / "inkloop" / "app").exists())
        existing_bin.unlink()

        # 2. Refuses to overwrite an unmanaged hand-written SKILL.md before writing bin/inkloop or app/.
        hand_dir = self.fake_home / ".agents" / "skills" / "inkloop"
        hand_dir.mkdir(parents=True)
        hand_skill = hand_dir / "SKILL.md"
        hand_skill.write_text("---\nname: inkloop\n---\n# Hand written\n", encoding="utf-8")
        with self.assertRaises(ValidationError):
            installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable)
        self.assertFalse(existing_bin.exists())
        self.assertFalse((self.fake_home / ".local" / "share" / "inkloop" / "app").exists())

        # With --skip-skill, install succeeds and leaves hand-written SKILL.md intact.
        res = installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable, install_skill=False)
        self.assertTrue(Path(res.bin_path).is_file())
        self.assertIn("# Hand written", hand_skill.read_text(encoding="utf-8"))
        installer.uninstall(keep_skill=True)
        self.assertTrue(hand_skill.is_file())
        hand_skill.unlink()
        hand_dir.rmdir()

        # 3. Skips symlinked ~/.zshrc safely without touching target file.
        if (self.fake_home / ".zshrc").exists():
            (self.fake_home / ".zshrc").unlink()
        outside_rc = self.base / "dotfiles-zshrc"
        outside_rc.write_text("# external dotfiles\n", encoding="utf-8")
        (self.fake_home / ".zshrc").symlink_to(outside_rc)
        res_sym = installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable)
        self.assertEqual(res_sym.shell_files, [])
        self.assertEqual(res_sym.skipped_shell_files, [str(self.fake_home.resolve() / ".zshrc")])
        self.assertEqual(outside_rc.read_text(encoding="utf-8"), "# external dotfiles\n")
        installer.uninstall()
        (self.fake_home / ".zshrc").unlink()

        # 4. Refuses symlinked install_home or bin_dir.
        evil_dir = self.base / "evil-target"
        evil_dir.mkdir()
        (self.fake_home / ".local" / "share").mkdir(parents=True, exist_ok=True)
        (self.fake_home / ".local" / "share" / "inkloop").symlink_to(evil_dir)
        with self.assertRaises(ForbiddenError):
            installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable)
        (self.fake_home / ".local" / "share" / "inkloop").unlink()

        # 5. Rejects incomplete source package missing web assets.
        incomplete = self.base / "incomplete-pkg"
        incomplete.mkdir()
        (incomplete / "__init__.py").write_text("", encoding="utf-8")
        with self.assertRaises(ValidationError):
            installer.install(incomplete, python_exe=sys.executable)

        # 6. Refuses to uninstall when only an unmanaged/package bin/inkloop exists (preserves Skill & binary).
        unmanaged_bin = self.fake_home / ".local" / "bin" / "inkloop"
        unmanaged_bin.parent.mkdir(parents=True, exist_ok=True)
        unmanaged_bin.write_text("#!/bin/sh\necho pkg\n", encoding="utf-8")
        managed_skill = self.fake_home / ".agents" / "skills" / "inkloop" / "SKILL.md"
        managed_skill.parent.mkdir(parents=True, exist_ok=True)
        managed_skill.write_text(f"{SKILL_MARKER}\n# keep\n", encoding="utf-8")
        un_noop = installer.uninstall()
        self.assertEqual(un_noop.status, "not_installed")
        self.assertTrue(unmanaged_bin.is_file())
        self.assertTrue(managed_skill.is_file())
        unmanaged_bin.unlink()
        managed_skill.unlink()
        managed_skill.parent.rmdir()

        # 7. scripts/install.sh rejects tarballs containing `..` path traversal.
        bad_tar = self.base / "evil.tar.gz"
        payload = self.base / "p.txt"
        payload.write_text("evil", encoding="utf-8")
        with tarfile.open(bad_tar, "w:gz") as tf:
            tf.add(payload, arcname="../escaped.txt")
        proc = subprocess.run(
            ["/bin/sh", str(ROOT / "scripts" / "install.sh"), "--source", str(bad_tar), "--python", sys.executable],
            env=self._clean_env(),
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.base / "escaped.txt").exists())

    def test_pyproject_standard_package_install_bundles_web_assets_and_skill(self):
        if not (importlib.util.find_spec("pip") and importlib.util.find_spec("setuptools")):
            self.skipTest("pip/setuptools not available in test Python")

        venv_dir = self.base / "pkg-venv"
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)], check=True)
        venv_py = venv_dir / "bin" / "python"
        venv_bin = venv_dir / "bin" / "inkloop"

        # Install from a copied source dir, then delete the source copy to verify zero repo coupling.
        src_copy = self.base / "repo-copy"
        shutil.copytree(
            ROOT,
            src_copy,
            ignore=shutil.ignore_patterns(".git", ".inkloop", "__pycache__", "*.pyc", "docs", "tests"),
        )
        proc = subprocess.run(
            [str(venv_py), "-m", "pip", "install", "--no-build-isolation", "--no-deps", str(src_copy)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        shutil.rmtree(src_copy)

        self.assertTrue(venv_bin.is_file())
        env = self._clean_env(path_val=f"{venv_dir / 'bin'}:/usr/bin:/bin")
        ver = subprocess.check_output([str(venv_bin), "--version"], env=env, text=True).strip()
        self.assertTrue(ver.startswith("inkloop "))

        # Skill install from packaged CLI references the installed console script, not source repo.
        skill_res = json.loads(
            subprocess.check_output([str(venv_bin), "skill", "install", "--json"], env=env, text=True)
        )
        self.assertEqual(skill_res["status"], "created")
        self.assertEqual(skill_res["command"], str(venv_bin))

        # Verify web assets were packaged inside site-packages.
        web_ok = subprocess.check_output(
            [
                str(venv_py),
                "-c",
                "import importlib; s = importlib.import_module('inkloop.server'); "
                "print(all((s.WEB / f).is_file() for f, _ in s.ASSETS.values()))",
            ],
            env=env,
            text=True,
        ).strip()
        self.assertEqual(web_ok, "True")

    def test_fish_bash_rc_handling_and_atomic_upgrade_cleanup(self):
        # Fish shell writes and cleanly removes conf.d/inkloop.fish.
        fish_home = self.base / "fish-home"
        fish_home.mkdir()
        fish_installer = StandaloneInstaller(home_dir=fish_home, shell_path="/usr/bin/fish", platform_name="linux")
        res = fish_installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable, skill_cmd="inkloop")
        fish_conf = fish_home / ".config" / "fish" / "conf.d" / "inkloop.fish"
        self.assertTrue(fish_conf.is_file())
        self.assertIn("fish_add_path --prepend $HOME/.local/bin", fish_conf.read_text(encoding="utf-8"))
        skill_text = (fish_home / ".agents" / "skills" / "inkloop" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`inkloop show --brief --json`", skill_text)

        # Atomic upgrade over existing install leaves no staging/backup leftovers.
        res2 = fish_installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable, skill_cmd="inkloop")
        self.assertEqual(res2.version, res.version)
        leftovers = [p.name for p in Path(res2.install_home).iterdir() if p.name.startswith((".staging-", ".backup-"))]
        self.assertEqual(leftovers, [])

        fish_installer.uninstall()
        self.assertFalse(fish_conf.exists())

        # Linux bash writes ~/.bashrc and uninstall removes only managed block.
        bash_home = self.base / "bash-home"
        bash_home.mkdir()
        bashrc = bash_home / ".bashrc"
        bashrc.write_text("alias ll='ls -la'\n", encoding="utf-8")
        bash_installer = StandaloneInstaller(home_dir=bash_home, shell_path="/bin/bash", platform_name="linux")
        bash_installer.install(ROOT / "src" / "inkloop", python_exe=sys.executable)
        self.assertIn(PATH_BLOCK_START, bashrc.read_text(encoding="utf-8"))
        bash_installer.uninstall()
        self.assertEqual(bashrc.read_text(encoding="utf-8"), "alias ll='ls -la'\n")


if __name__ == "__main__":
    unittest.main()
