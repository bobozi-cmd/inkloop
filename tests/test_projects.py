import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from helpers import ROOT
from inkloop import InkloopServer, ProjectManager, ProjectRegistry, server
from inkloop.domain import ForbiddenError, ValidationError
from inkloop.projects import ProjectEntry, compute_display_labels

http_client = http.client.HTTPConnection


class MultiProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.registry_path = self.tmp / "registry" / "projects.json"

    def run_cli(self, *args, cwd=None, env_extra=None, fail=False):
        env = os.environ.copy()
        env["INKLOOP_REGISTRY"] = str(self.registry_path)
        if env_extra:
            env.update(env_extra)
        result = subprocess.run(
            [sys.executable, str(ROOT / "inkloop"), *args],
            cwd=str(cwd or self.tmp),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2 if fail else 0, result.stderr or result.stdout)
        return (result.stderr if fail else result.stdout).strip()

    def init_project(self, rel_path: str, title: str, first_node: str = "初始节点") -> Path:
        proj = self.tmp / rel_path
        proj.mkdir(parents=True, exist_ok=True)
        self.run_cli("--project", str(proj), "init", title)
        self.run_cli("--project", str(proj), "add", first_node, "--status", "active")
        return proj

    def test_registry_lifecycle_disambiguation_and_security_guards(self):
        proj_main = self.init_project("inkloop-demo", "主项目任务")
        proj_api_a = self.init_project("team-a/api", "订单接口重构")
        proj_api_b = self.init_project("team-b/api", "账务接口升级")
        uninit_dir = self.tmp / "not-initialized"
        uninit_dir.mkdir()

        # init must NOT touch global registry by default
        self.assertFalse(self.registry_path.exists())

        # Uninitialized directory is rejected
        err = self.run_cli("project", "add", str(uninit_dir), fail=True)
        self.assertIn("尚未初始化", err)

        # Register 3 projects, check idempotency and alias update
        r1 = json.loads(self.run_cli("project", "add", str(proj_main), "--json"))
        self.assertEqual(r1["status"], "added")
        r1_dup = json.loads(self.run_cli("project", "add", str(proj_main), "--json"))
        self.assertEqual(r1_dup["status"], "unchanged")
        self.assertEqual(r1_dup["id"], r1["id"])

        r2 = json.loads(self.run_cli("project", "add", str(proj_api_a), "--json"))
        r3 = json.loads(self.run_cli("project", "add", str(proj_api_b), "--json"))
        self.assertNotEqual(r2["id"], r3["id"])

        # Registry file permissions should be owner-only (0600) on POSIX
        if os.name == "posix":
            mode = self.registry_path.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

        listing = json.loads(self.run_cli("project", "list", "--json"))
        by_id = {p["id"]: p for p in listing["projects"]}
        self.assertEqual(by_id[r1["id"]]["display_name"], "inkloop-demo")
        self.assertFalse(by_id[r1["id"]]["disambiguated"])
        self.assertEqual(by_id[r2["id"]]["display_name"], "team-a/api")
        self.assertTrue(by_id[r2["id"]]["disambiguated"])
        self.assertEqual(by_id[r3["id"]]["display_name"], "team-b/api")
        self.assertTrue(by_id[r3["id"]]["disambiguated"])
        self.assertEqual(by_id[r2["id"]]["task_title"], "订单接口重构")

        # Alias overrides display name and clears disambiguated flag
        r2_alias = json.loads(self.run_cli("project", "add", str(proj_api_a), "--alias", "支付网关", "--json"))
        self.assertEqual(r2_alias["status"], "updated")
        listing_alias = json.loads(self.run_cli("project", "list", "--json"))
        by_id_alias = {p["id"]: p for p in listing_alias["projects"]}
        self.assertEqual(by_id_alias[r2["id"]]["display_name"], "支付网关")
        self.assertFalse(by_id_alias[r2["id"]]["disambiguated"])
        # Only one remaining unaliased 'api' -> collapses back to plain 'api'
        self.assertEqual(by_id_alias[r3["id"]]["display_name"], "api")
        self.assertFalse(by_id_alias[r3["id"]]["disambiguated"])

        # Delete team-b/api directory -> marked unavailable, prune dry-run + actual prune cleans it
        shutil.rmtree(proj_api_b)
        listing_missing = json.loads(self.run_cli("project", "list", "--json"))
        missing_item = next(p for p in listing_missing["projects"] if p["id"] == r3["id"])
        self.assertFalse(missing_item["available"])
        self.assertIn("不存在", missing_item["error"])

        dry = json.loads(self.run_cli("project", "prune", "--dry-run", "--json"))
        self.assertEqual([x["id"] for x in dry["removed"]], [r3["id"]])
        self.assertEqual(len(json.loads(self.run_cli("project", "list", "--json"))["projects"]), 3)

        pruned = json.loads(self.run_cli("project", "prune", "--json"))
        self.assertEqual([x["id"] for x in pruned["removed"]], [r3["id"]])
        self.assertEqual(len(json.loads(self.run_cli("project", "list", "--json"))["projects"]), 2)

        # Remove by path does NOT delete disk files
        removed = json.loads(self.run_cli("project", "remove", str(proj_api_a), "--json"))
        self.assertEqual(removed["id"], r2["id"])
        self.assertTrue((proj_api_a / ".inkloop" / "task.db").is_file())

        # init --register explicitly adds to registry
        proj_reg = self.tmp / "explicit-reg"
        proj_reg.mkdir()
        self.run_cli("--project", str(proj_reg), "init", "显式登记任务", "--register")
        ids = [p["path"] for p in json.loads(self.run_cli("project", "list", "--json"))["projects"]]
        self.assertIn(str(proj_reg), ids)

        # Corrupted registry file must refuse overwrite instead of silently resetting
        corrupt_path = self.tmp / "corrupt.json"
        corrupt_path.write_text("{broken json", encoding="utf-8")
        reg_corrupt = ProjectRegistry(corrupt_path)
        with self.assertRaises(ValidationError):
            reg_corrupt.load()
        with self.assertRaises(ValidationError):
            reg_corrupt.add(proj_main)
        self.assertEqual(corrupt_path.read_text(encoding="utf-8"), "{broken json")

        # Symlink registry file or parent is refused
        sym_file = self.tmp / "sym-projects.json"
        sym_file.symlink_to(self.registry_path)
        with self.assertRaises(ForbiddenError):
            ProjectRegistry(sym_file).load()

    def test_nested_three_level_disambiguation(self):
        entries = [
            ProjectEntry(id="p1", path=Path("/work/org1/team/api")),
            ProjectEntry(id="p2", path=Path("/work/org2/team/api")),
            ProjectEntry(id="p3", path=Path("/work/org3/core/api")),
        ]
        labels = compute_display_labels(entries)
        self.assertEqual(labels["p1"], ("org1/team/api", True))
        self.assertEqual(labels["p2"], ("org2/team/api", True))
        self.assertEqual(labels["p3"], ("core/api", True))

    def test_multi_project_http_isolation_hot_reload_and_anti_miswrite(self):
        proj_a = self.init_project("alpha/app", "项目 Alpha", "Alpha 节点")
        proj_b = self.init_project("beta/app", "项目 Beta", "Beta 节点")
        (proj_a / "note.txt").write_text("ALPHA_FILE_CONTENT", encoding="utf-8")
        (proj_b / "note.txt").write_text("BETA_FILE_CONTENT", encoding="utf-8")
        art_a = self.run_cli("--project", str(proj_a), "artifact", "add", "N-01", "note.txt")
        art_b = self.run_cli("--project", str(proj_b), "artifact", "add", "N-01", "note.txt")
        self.assertEqual(art_a, "A-01")
        self.assertEqual(art_b, "A-01")

        registry = ProjectRegistry(self.registry_path)
        entry_a, _ = registry.add(proj_a)
        entry_b, _ = registry.add(proj_b)

        httpd = server(proj_a / ".inkloop" / "task.db", 0, registry=registry)
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def req(path, body=None, **headers):
            conn = http_client("127.0.0.1", httpd.server_port, timeout=3)
            try:
                conn.request("GET" if body is None else "POST", path, body, headers)
                resp = conn.getresponse()
                return resp.status, resp.read()
            finally:
                conn.close()

        # GET /api/projects returns both disambiguated projects
        status, raw = req("/api/projects")
        self.assertEqual(status, 200)
        proj_list = json.loads(raw)
        token = proj_list["token"]
        self.assertEqual(proj_list["default_project_id"], entry_a.id)
        names = {p["id"]: (p["display_name"], p["disambiguated"], p["task_title"]) for p in proj_list["projects"]}
        self.assertEqual(names[entry_a.id], ("alpha/app", True, "项目 Alpha"))
        self.assertEqual(names[entry_b.id], ("beta/app", True, "项目 Beta"))

        # GET /api/task?project= returns isolated snapshots with project metadata
        st_a, raw_a = req(f"/api/task?project={entry_a.id}")
        st_b, raw_b = req(f"/api/task?project={entry_b.id}")
        self.assertEqual(st_a, 200)
        self.assertEqual(st_b, 200)
        snap_a, snap_b = json.loads(raw_a), json.loads(raw_b)
        self.assertEqual(snap_a["title"], "项目 Alpha")
        self.assertEqual(snap_a["project"]["display_name"], "alpha/app")
        self.assertEqual(snap_b["title"], "项目 Beta")
        self.assertEqual(snap_b["project"]["display_name"], "beta/app")

        # Same artifact ref A-01 resolves strictly to each project's own file sandbox
        st_fa, body_fa = req(f"/api/artifacts/A-01/raw?project={entry_a.id}")
        st_fb, body_fb = req(f"/api/artifacts/A-01/raw?project={entry_b.id}")
        self.assertEqual((st_fa, body_fa.decode()), (200, "ALPHA_FILE_CONTENT"))
        self.assertEqual((st_fb, body_fb.decode()), (200, "BETA_FILE_CONTENT"))

        # POST /api/comments with X-Inkloop-Project writes ONLY to Project B
        st_post, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "仅属于 Beta 的评论"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_b.id},
        )
        self.assertEqual(st_post, 201)
        snap_a2 = json.loads(req(f"/api/task?project={entry_a.id}")[1])
        snap_b2 = json.loads(req(f"/api/task?project={entry_b.id}")[1])
        self.assertEqual(snap_a2["nodes"][0]["comments"], [])
        self.assertEqual(snap_b2["nodes"][0]["comments"][0]["body"], "仅属于 Beta 的评论")

        # Anti-miswrite guards: unknown/traversal project ID returns 404 (never falls back to default!)
        for bad_id in ("missing-123456", "../etc/passwd"):
            st_get, _ = req(f"/api/task?project={bad_id}")
            self.assertEqual(st_get, 404)
            st_wr, _ = req(
                "/api/comments",
                json.dumps({"node": "N-01", "body": "不应误写到 Alpha"}),
                **{"X-Inkloop": token, "X-Inkloop-Project": bad_id},
            )
            self.assertEqual(st_wr, 404)
        self.assertEqual(json.loads(req(f"/api/task?project={entry_a.id}")[1])["nodes"][0]["comments"], [])

        # Mismatched query vs header project ID returns 400
        st_mis, _ = req(
            f"/api/comments?project={entry_a.id}",
            json.dumps({"node": "N-01", "body": "冲突项目标识"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_b.id},
        )
        self.assertEqual(st_mis, 400)

        # Hot reload: registering a 3rd project while server is running requires NO restart
        proj_c = self.init_project("gamma", "项目 Gamma", "Gamma 节点")
        entry_c, _ = registry.add(proj_c)
        list_after = json.loads(req("/api/projects")[1])
        self.assertIn(entry_c.id, [p["id"] for p in list_after["projects"]])
        st_c, raw_c = req(f"/api/task?project={entry_c.id}")
        self.assertEqual(st_c, 200)
        self.assertEqual(json.loads(raw_c)["title"], "项目 Gamma")

        # Removing Project B from registry immediately blocks further writes to B (404)
        registry.remove(entry_b.id)
        st_b_gone, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "移除后不可再写"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_b.id},
        )
        self.assertEqual(st_b_gone, 404)

    def test_ephemeral_startup_project_does_not_write_registry_and_single_mode_isolates(self):
        proj_reg = self.init_project("registered-proj", "已登记项目")
        proj_ephem = self.init_project("ephemeral-proj", "临时启动项目")
        registry = ProjectRegistry(self.registry_path)
        reg_entry, _ = registry.add(proj_reg)

        # Startup with an unregistered project mounts it ephemerally without modifying projects.json
        mgr = ProjectManager(default_db_path=proj_ephem / ".inkloop" / "task.db", registry=registry)
        listing = mgr.list_projects()
        self.assertEqual(len(listing["projects"]), 2)
        self.assertFalse(listing["projects"][0]["registered"])
        self.assertEqual(listing["default_project_id"], listing["projects"][0]["id"])
        self.assertEqual([e.id for e in registry.load()], [reg_entry.id])

        # Single-project server(db_path) ignores registry completely
        single_srv = InkloopServer(proj_ephem / ".inkloop" / "task.db", 0)
        single_list = single_srv.projects.list_projects()
        self.assertEqual(len(single_list["projects"]), 1)
        self.assertEqual(single_list["projects"][0]["name"], "ephemeral-proj")


if __name__ == "__main__":
    unittest.main()
