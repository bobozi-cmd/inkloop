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

    def test_explicit_empty_or_whitespace_project_id_is_rejected_without_touching_default(self):
        proj = self.init_project("default-proj", "默认项目", "默认节点")
        (proj / "doc.txt").write_text("HELLO", encoding="utf-8")
        self.run_cli("--project", str(proj), "artifact", "add", "N-01", "doc.txt")
        registry = ProjectRegistry(self.registry_path)
        registry.add(proj)

        httpd = server(proj / ".inkloop" / "task.db", 0, registry=registry)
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

        # Omitted project parameter still falls back to default project
        st_ok, raw_ok = req("/api/task")
        self.assertEqual(st_ok, 200)
        token = json.loads(raw_ok)["token"]
        initial_nodes = len(json.loads(raw_ok)["nodes"])

        # Explicit empty or whitespace query/header on GET must be rejected (400)
        for bad_get, hdrs in [
            ("/api/task?project=", {}),
            ("/api/task?project=%20%20", {}),
            ("/api/task", {"X-Inkloop-Project": ""}),
            ("/api/task", {"X-Inkloop-Project": "   "}),
            ("/api/artifacts/A-01/raw?project=", {}),
            ("/api/artifacts/A-01/raw?project=%20", {}),
        ]:
            st, _ = req(bad_get, **hdrs)
            self.assertEqual(st, 400, f"expected 400 for GET {bad_get} {hdrs}")

        # Explicit empty or whitespace query/header on POST must be rejected (400) and NOT mutate default DB
        payload = json.dumps({"title": "不应写入默认库"})
        for bad_post, hdrs in [
            ("/api/requirements?project=", {"X-Inkloop": token}),
            ("/api/requirements?project=%20%20", {"X-Inkloop": token}),
            ("/api/requirements", {"X-Inkloop": token, "X-Inkloop-Project": ""}),
            ("/api/requirements", {"X-Inkloop": token, "X-Inkloop-Project": "   "}),
        ]:
            st, _ = req(bad_post, payload, **hdrs)
            self.assertEqual(st, 400, f"expected 400 for POST {bad_post} {hdrs}")

        after_nodes = len(json.loads(req("/api/task")[1])["nodes"])
        self.assertEqual(after_nodes, initial_nodes)

        # Completely omitting project on POST succeeds on default project
        st_create, _ = req("/api/requirements", json.dumps({"title": "省略项目正常写入"}), **{"X-Inkloop": token})
        self.assertEqual(st_create, 201)
        self.assertEqual(len(json.loads(req("/api/task")[1])["nodes"]), initial_nodes + 1)

    def test_explicit_non_standard_db_path_coexisting_with_task_db(self):
        from inkloop import Database

        proj = self.init_project("dual-db-proj", "主库 task.db", "主库节点")
        alt_db_path = (proj / ".inkloop" / "alt.db").resolve()
        Database(alt_db_path).initialize("备用库 alt.db", "仅命中 alt.db")
        (proj / "readme.txt").write_text("SHARED_ROOT_FILE", encoding="utf-8")

        registry = ProjectRegistry(self.registry_path)
        registry.add(proj)

        srv = InkloopServer(alt_db_path, 0, registry=registry)
        self.assertEqual(srv.db.path.resolve(), alt_db_path)

        httpd = srv.build_http_server()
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

        st, raw = req("/api/task")
        self.assertEqual(st, 200)
        snap = json.loads(raw)
        self.assertEqual(snap["title"], "备用库 alt.db")
        token = snap["token"]

        # Writes hit alt.db only, leaving coexisting task.db untouched
        st_post, _ = req("/api/requirements", json.dumps({"title": "写入 alt.db 的需求"}), **{"X-Inkloop": token})
        self.assertEqual(st_post, 201)
        self.assertEqual(len(json.loads(req("/api/task")[1])["nodes"]), 1)

        task_db_nodes = json.loads(self.run_cli("--project", str(proj), "show", "--json"))["nodes"]
        self.assertEqual([n["title"] for n in task_db_nodes], ["主库节点"])

        # Project root artifact file still resolves under proj/
        st_att, att_raw = req(
            "/api/artifacts",
            json.dumps({"target": "N-01", "location": "readme.txt"}),
            **{"X-Inkloop": token},
        )
        self.assertEqual(st_att, 200)
        art_id = json.loads(att_raw)["id"]
        st_file, file_body = req(f"/api/artifacts/{art_id}/raw")
        self.assertEqual((st_file, file_body.decode()), (200, "SHARED_ROOT_FILE"))

    def test_special_uri_characters_in_project_paths_do_not_misread_or_create_files(self):
        special_root = self.tmp / "uri-chars"
        special_root.mkdir()
        specs = [
            ("a%20b", "百分比标题"),
            ("a b", "空格标题"),
            ("api#team", "井号标题"),
            ("proj?v=1", "问号标题"),
        ]
        registry = ProjectRegistry(self.registry_path)
        entries_by_dir = {}
        for dirname, title in specs:
            proj = self.init_project(f"uri-chars/{dirname}", title)
            entry, _ = registry.add(proj)
            entries_by_dir[dirname] = entry

        before_names = sorted(p.name for p in special_root.iterdir())
        mgr = ProjectManager(registry=registry)
        listing = mgr.list_projects()
        after_names = sorted(p.name for p in special_root.iterdir())

        # Listing must not create any stray files (e.g. truncated 'api' next to 'api#team')
        self.assertEqual(before_names, after_names)

        by_id = {p["id"]: p for p in listing["projects"]}
        for dirname, title in specs:
            item = by_id[entries_by_dir[dirname].id]
            self.assertTrue(item["available"], f"{dirname} should be available, got error={item['error']}")
            self.assertEqual(item["task_title"], title)

    def test_corrupted_first_project_skips_to_healthy_default_and_explicit_returns_404_code(self):
        bad_proj = self.init_project("bad-first", "损坏前标题")
        good_proj = self.init_project("good-second", "健康项目", "健康节点")

        registry = ProjectRegistry(self.registry_path)
        bad_entry, _ = registry.add(bad_proj)
        good_entry, _ = registry.add(good_proj)

        # Corrupt the first registered project's DB file on disk
        (bad_proj / ".inkloop" / "task.db").write_bytes(b"corrupted-not-sqlite-content")

        httpd = server(None, 0, registry=registry)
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

        # /api/projects marks first unavailable and picks the healthy second project as default
        st_list, raw_list = req("/api/projects")
        self.assertEqual(st_list, 200)
        listing = json.loads(raw_list)
        token = listing["token"]
        self.assertEqual(listing["default_project_id"], good_entry.id)
        by_id = {p["id"]: p for p in listing["projects"]}
        self.assertFalse(by_id[bad_entry.id]["available"])
        self.assertTrue(by_id[good_entry.id]["available"])

        # Default GET /api/task succeeds with the healthy project
        st_def, raw_def = req("/api/task")
        self.assertEqual(st_def, 200)
        self.assertEqual(json.loads(raw_def)["title"], "健康项目")

        # Explicit GET/POST targeting corrupted project returns 404 + project_unavailable (never falls back!)
        st_bad_get, raw_bad_get = req(f"/api/task?project={bad_entry.id}")
        self.assertEqual(st_bad_get, 404)
        self.assertEqual(json.loads(raw_bad_get).get("code"), "project_unavailable")

        st_bad_post, raw_bad_post = req(
            "/api/requirements",
            json.dumps({"title": "不应落到健康项目"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": bad_entry.id},
        )
        self.assertEqual(st_bad_post, 404)
        self.assertEqual(json.loads(raw_bad_post).get("code"), "project_unavailable")

        # Healthy project must remain untouched
        self.assertEqual(len(json.loads(req(f"/api/task?project={good_entry.id}")[1])["nodes"]), 1)

    def test_transient_sqlite_lock_refuses_writes_without_redirecting_and_recovers_on_unlock(self):
        import sqlite3

        proj_a = self.init_project("lock-a", "项目 A", "A 节点")
        proj_b = self.init_project("lock-b", "项目 B", "B 节点")

        registry = ProjectRegistry(self.registry_path)
        entry_a, _ = registry.add(proj_a)
        entry_b, _ = registry.add(proj_b)

        mgr = ProjectManager(registry=registry, probe_timeout=0.08)
        httpd = InkloopServer(None, 0, manager=mgr).build_http_server()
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

        # 1. Confirm default GET /api/task selects and pins A
        st0, raw0 = req("/api/task")
        self.assertEqual(st0, 200)
        snap0 = json.loads(raw0)
        self.assertEqual(snap0["title"], "项目 A")
        token = snap0["token"]

        # 2. Mutate A so title cache signature changes, then hold an EXCLUSIVE SQLite lock on A
        self.run_cli("--project", str(proj_a), "add", "触发缓存失效节点")
        locker = sqlite3.connect(proj_a / ".inkloop" / "task.db", isolation_level=None, timeout=1)
        self.addCleanup(locker.close)
        locker.execute("BEGIN EXCLUSIVE")
        try:
            # Explicit GET on locked A returns 503 project_busy (not 404 project_unavailable)
            st_exp, raw_exp = req(f"/api/task?project={entry_a.id}")
            self.assertEqual(st_exp, 503)
            self.assertEqual(json.loads(raw_exp).get("code"), "project_busy")

            # Omitted-project GET & POST stay pinned to A and refuse with 503 instead of redirecting to B
            st_def_get, raw_def_get = req("/api/task")
            self.assertEqual(st_def_get, 503)
            self.assertEqual(json.loads(raw_def_get).get("code"), "project_busy")

            st_def_post, raw_def_post = req(
                "/api/requirements",
                json.dumps({"title": "锁定期间不应写入 B"}),
                **{"X-Inkloop": token},
            )
            self.assertEqual(st_def_post, 503)
            self.assertEqual(json.loads(raw_def_post).get("code"), "project_busy")

            # Project B must have zero new records
            snap_b_locked = json.loads(req(f"/api/task?project={entry_b.id}")[1])
            self.assertEqual([n["title"] for n in snap_b_locked["nodes"]], ["B 节点"])
        finally:
            locker.execute("ROLLBACK")
            locker.close()

        # 3. After unlock (with no further file mtime/size change), A recovers immediately!
        st_rec, raw_rec = req(f"/api/task?project={entry_a.id}")
        self.assertEqual(st_rec, 200)
        self.assertEqual(json.loads(raw_rec)["title"], "项目 A")

        # Omitted-project POST writes to A and B remains untouched
        st_write, _ = req(
            "/api/requirements",
            json.dumps({"title": "解锁后写入 A"}),
            **{"X-Inkloop": token},
        )
        self.assertEqual(st_write, 201)
        snap_a_after = json.loads(req(f"/api/task?project={entry_a.id}")[1])
        snap_b_after = json.loads(req(f"/api/task?project={entry_b.id}")[1])
        self.assertIn("解锁后写入 A", [n["title"] for n in snap_a_after["nodes"]])
        self.assertEqual([n["title"] for n in snap_b_after["nodes"]], ["B 节点"])

    def test_replaced_database_at_same_path_rejects_stale_db_id_writes(self):
        proj_a = self.init_project("same-path", "旧任务库", "旧节点")
        registry = ProjectRegistry(self.registry_path)
        entry_a, _ = registry.add(proj_a)

        srv = server(None, 0, registry=registry)
        thread = Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_port

        def req(path, body=None, **headers):
            conn = http_client("127.0.0.1", port, timeout=5)
            try:
                method = "POST" if body is not None else "GET"
                hdrs = {"Host": f"127.0.0.1:{port}"}
                if body is not None:
                    hdrs["Content-Type"] = "application/json"
                hdrs.update(headers)
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                return resp.status, resp.read().decode("utf-8")
            finally:
                conn.close()

        snap1 = json.loads(req(f"/api/task?project={entry_a.id}")[1])
        token = snap1["token"]
        old_db_id = snap1["project"]["db_id"]
        self.assertEqual(len(old_db_id), 32)
        st_c1, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "旧库评论"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id, "X-Inkloop-Db": old_db_id},
        )
        self.assertEqual(st_c1, 201)

        # Replace the directory with a brand-new task database at the EXACT same path,
        # also containing N-01 and C-01 at revision 0.
        backup = self.tmp / "same-path-old"
        shutil.move(str(proj_a), str(backup))
        self.init_project("same-path", "新任务库", "新节点")
        snap2 = json.loads(req(f"/api/task?project={entry_a.id}")[1])
        new_db_id = snap2["project"]["db_id"]
        self.assertEqual(len(new_db_id), 32)
        self.assertNotEqual(old_db_id, new_db_id)
        st_c2, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "新库原始正文"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id, "X-Inkloop-Db": new_db_id},
        )
        self.assertEqual(st_c2, 201)

        # Empty X-Inkloop-Db header is rejected with 400.
        st_empty, _ = req(
            "/api/comments/edit",
            json.dumps({"id": "C-01", "revision": 0, "body": "非法空标识"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id, "X-Inkloop-Db": "   "},
        )
        self.assertEqual(st_empty, 400)

        # Stale editor holding old_db_id is rejected with 409 project_db_changed; new DB C-01 stays untouched!
        st_stale, raw_stale = req(
            "/api/comments/edit",
            json.dumps({"id": "C-01", "revision": 0, "body": "旧页面草稿覆盖尝试"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id, "X-Inkloop-Db": old_db_id},
        )
        self.assertEqual(st_stale, 409)
        self.assertEqual(json.loads(raw_stale).get("code"), "project_db_changed")

        snap_after = json.loads(req(f"/api/task?project={entry_a.id}")[1])
        c1 = snap_after["nodes"][0]["comments"][0]
        self.assertEqual(c1["body"], "新库原始正文")
        self.assertEqual(c1["revision"], 0)

    def test_removing_pinned_default_rejects_implicit_writes_without_falling_over_to_second_project(self):
        proj_a = self.init_project("pin-a", "项目 A", "A 节点")
        proj_b = self.init_project("pin-b", "项目 B", "B 节点")
        registry = ProjectRegistry(self.registry_path)
        entry_a, _ = registry.add(proj_a)
        entry_b, _ = registry.add(proj_b)

        srv = server(None, 0, registry=registry)
        thread = Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        port = srv.server_port

        def req(path, body=None, **headers):
            conn = http_client("127.0.0.1", port, timeout=5)
            try:
                method = "POST" if body is not None else "GET"
                hdrs = {"Host": f"127.0.0.1:{port}"}
                if body is not None:
                    hdrs["Content-Type"] = "application/json"
                hdrs.update(headers)
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                return resp.status, resp.read().decode("utf-8")
            finally:
                conn.close()

        st_init, raw_init = req("/api/task")
        self.assertEqual(st_init, 200)
        init_snap = json.loads(raw_init)
        self.assertEqual(init_snap["project"]["id"], entry_a.id)
        token = init_snap["token"]

        # Remove pinned default A from registry.
        registry.remove(entry_a.id)

        # Explicit A -> 404, implicit GET /api/task -> 404, implicit POST /api/requirements -> 404 (NEVER writes to B!).
        self.assertEqual(req(f"/api/task?project={entry_a.id}")[0], 404)
        st_imp_get, raw_imp_get = req("/api/task")
        self.assertEqual(st_imp_get, 404)
        self.assertEqual(json.loads(raw_imp_get).get("code"), "project_not_found")

        st_imp_post, raw_imp_post = req(
            "/api/requirements",
            json.dumps({"title": "不应落到 B 的隐式需求"}),
            **{"X-Inkloop": token},
        )
        self.assertEqual(st_imp_post, 404)
        self.assertEqual(json.loads(raw_imp_post).get("code"), "project_not_found")

        # Verify B was not touched by the implicit request.
        snap_b = json.loads(req(f"/api/task?project={entry_b.id}")[1])
        self.assertEqual([n["title"] for n in snap_b["nodes"]], ["B 节点"])

        # Explicit write targeting B still works normally.
        st_exp_b, _ = req(
            "/api/requirements",
            json.dumps({"title": "显式写入 B"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_b.id},
        )
        self.assertEqual(st_exp_b, 201)
        snap_b_after = json.loads(req(f"/api/task?project={entry_b.id}")[1])
        self.assertIn("显式写入 B", [n["title"] for n in snap_b_after["nodes"]])

    def test_concurrent_cli_project_add_preserves_all_entries(self):
        projects = [self.init_project(f"conc-{i}", f"并发项目 {i}") for i in range(8)]
        env = os.environ.copy()
        env["INKLOOP_REGISTRY"] = str(self.registry_path)

        for _ in range(4):
            if self.registry_path.exists():
                self.registry_path.unlink()
            procs = [
                subprocess.Popen(
                    [sys.executable, str(ROOT / "inkloop"), "project", "add", str(p), "--json"],
                    cwd=str(self.tmp),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for p in projects
            ]
            added_ids = []
            try:
                for proc in procs:
                    out, err = proc.communicate(timeout=20)
                    self.assertEqual(proc.returncode, 0, err or out)
                    added_ids.append(json.loads(out)["id"])
            finally:
                for proc in procs:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    if proc.stdout:
                        proc.stdout.close()
                    if proc.stderr:
                        proc.stderr.close()

            listed = json.loads(self.run_cli("project", "list", "--json"))
            listed_ids = [item["id"] for item in listed["projects"]]
            self.assertEqual(len(listed_ids), 8)
            self.assertEqual(set(listed_ids), set(added_ids))

    def test_case_insensitive_path_dedup_and_case_sensitive_distinction(self):
        upper_dir = self.init_project("Api", "API 项目")
        lower_path = self.tmp / "api"
        registry = ProjectRegistry(self.registry_path)
        entry1, status1 = registry.add(upper_dir)
        self.assertEqual(status1, "added")

        is_case_insensitive = lower_path.exists() and os.path.samefile(upper_dir, lower_path)
        if is_case_insensitive:
            # Same directory via different case MUST deduplicate to the same ID.
            entry2, status2 = registry.add(lower_path)
            self.assertEqual(status2, "unchanged")
            self.assertEqual(entry2.id, entry1.id)
            self.assertEqual(len(registry.load()), 1)

            # Starting ProjectManager from the differently-cased path matches the registered entry (no duplicate).
            mgr = ProjectManager(default_db_path=lower_path / ".inkloop" / "task.db", registry=registry)
            listing = mgr.list_projects()
            self.assertEqual(len(listing["projects"]), 1)
            self.assertEqual(listing["default_project_id"], entry1.id)

            # Removing by differently-cased path removes the entry cleanly.
            removed = registry.remove(str(lower_path))
            self.assertEqual(removed.id, entry1.id)
            self.assertEqual(registry.load(), [])
        else:
            # On case-sensitive volumes, Api and api are distinct directories with distinct IDs.
            lower_dir = self.init_project("api", "小写 API 项目")
            entry2, status2 = registry.add(lower_dir)
            self.assertEqual(status2, "added")
            self.assertNotEqual(entry2.id, entry1.id)
            self.assertEqual(len(registry.load()), 2)

        # Two genuinely separate directories always remain distinct on any filesystem.
        other_dir = self.init_project("api-other", "独立项目")
        e_a, _ = registry.add(upper_dir)
        e_b, st_b = registry.add(other_dir)
        self.assertEqual(st_b, "added")
        self.assertNotEqual(e_a.id, e_b.id)

    def test_conflicting_registry_mappings_rejected_without_overwriting_file(self):
        dir1 = self.init_project("conf-1", "冲突一")
        dir2 = self.init_project("conf-2", "冲突二")
        dir3 = self.init_project("conf-3", "冲突三")
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry = ProjectRegistry(self.registry_path)

        # Case 1: Same project ID pointing to two different directories.
        same_id_payload = json.dumps(
            {
                "version": 1,
                "projects": [
                    {"id": "dup-id", "path": str(dir1), "alias": "", "added_at": ""},
                    {"id": "dup-id", "path": str(dir2), "alias": "", "added_at": ""},
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        self.registry_path.write_text(same_id_payload, encoding="utf-8")
        with self.assertRaises(ValidationError):
            registry.add(dir3)
        self.assertEqual(self.registry_path.read_text(encoding="utf-8"), same_id_payload)
        with self.assertRaises(ValidationError):
            registry.remove("dup-id")
        self.assertEqual(self.registry_path.read_text(encoding="utf-8"), same_id_payload)
        with self.assertRaises(ValidationError):
            registry.prune()
        self.assertEqual(self.registry_path.read_text(encoding="utf-8"), same_id_payload)

        # Case 2: Same directory mapped to two different project IDs.
        same_path_payload = json.dumps(
            {
                "version": 1,
                "projects": [
                    {"id": "id-one", "path": str(dir1), "alias": "", "added_at": ""},
                    {"id": "id-two", "path": str(dir1), "alias": "", "added_at": ""},
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        self.registry_path.write_text(same_path_payload, encoding="utf-8")
        for fn in (lambda: registry.add(dir3), lambda: registry.remove("id-one"), lambda: registry.prune()):
            with self.assertRaises(ValidationError):
                fn()
            self.assertEqual(self.registry_path.read_text(encoding="utf-8"), same_path_payload)

        # Case 3: Exact identical duplicates remain harmless and load cleanly.
        exact_dup_payload = json.dumps(
            {
                "version": 1,
                "projects": [
                    {"id": "exact-1", "path": str(dir1), "alias": "同别名", "added_at": ""},
                    {"id": "exact-1", "path": str(dir1), "alias": "同别名", "added_at": ""},
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        self.registry_path.write_text(exact_dup_payload, encoding="utf-8")
        loaded = registry.load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].id, "exact-1")

    def test_corrupted_registry_during_runtime_preserves_last_good_list_and_recovers(self):
        proj_a = self.init_project("corrupt-rt-a", "运行期项目 A", "A 节点")
        proj_b = self.init_project("corrupt-rt-b", "运行期项目 B", "B 节点")
        proj_c = self.init_project("corrupt-rt-c", "恢复后项目 C", "C 节点")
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

        st0, raw0 = req("/api/projects")
        self.assertEqual(st0, 200)
        list0 = json.loads(raw0)
        token = list0["token"]
        self.assertEqual(list0.get("registry_error"), "")
        self.assertEqual({p["id"] for p in list0["projects"]}, {entry_a.id, entry_b.id})

        # Corrupt projects.json while server is running.
        saved_good_json = self.registry_path.read_text(encoding="utf-8")
        self.registry_path.write_text("{bad", encoding="utf-8")

        # /api/projects still returns 200 with last known projects AND non-empty registry_error.
        st_bad_list, raw_bad_list = req("/api/projects")
        self.assertEqual(st_bad_list, 200)
        bad_list = json.loads(raw_bad_list)
        self.assertTrue(bad_list.get("registry_error"))
        self.assertIn("损坏", bad_list["registry_error"])
        self.assertEqual({p["id"] for p in bad_list["projects"]}, {entry_a.id, entry_b.id})

        # Default /api/task, explicit /api/task?project=, and POST writes keep working without 400!
        self.assertEqual(req("/api/task")[0], 200)
        self.assertEqual(req(f"/api/task?project={entry_a.id}")[0], 200)
        self.assertEqual(req(f"/api/task?project={entry_b.id}")[0], 200)
        st_post_a, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "登记册损坏期间写入 A"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id},
        )
        st_post_b, _ = req(
            "/api/comments",
            json.dumps({"node": "N-01", "body": "登记册损坏期间写入 B"}),
            **{"X-Inkloop": token, "X-Inkloop-Project": entry_b.id},
        )
        self.assertEqual(st_post_a, 201)
        self.assertEqual(st_post_b, 201)

        # Repair projects.json and add project C -> registry_error clears and C hot-reloads.
        self.registry_path.write_text(saved_good_json, encoding="utf-8")
        entry_c, _ = registry.add(proj_c)
        st_rec, raw_rec = req("/api/projects")
        self.assertEqual(st_rec, 200)
        rec_list = json.loads(raw_rec)
        self.assertEqual(rec_list.get("registry_error"), "")
        self.assertIn(entry_c.id, {p["id"] for p in rec_list["projects"]})

    def test_corrupted_registry_at_startup_still_serves_startup_project_and_recovers(self):
        import socket
        import time

        proj_a = self.init_project("corrupt-start-a", "损坏启动项目 A", "启动节点 A")
        proj_b = self.init_project("corrupt-start-b", "修复后项目 B", "节点 B")
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text("{bad", encoding="utf-8")

        # `project list` CLI must still report error on corrupted registry.
        err = self.run_cli("project", "list", fail=True)
        self.assertIn("损坏", err)

        # Starting `inkloop serve` inside initialized proj_a must NOT exit 2!
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        env = os.environ.copy()
        env["INKLOOP_REGISTRY"] = str(self.registry_path)
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "inkloop"), "serve", "--port", str(port)],
            cwd=str(proj_a),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            def req(path, body=None, **headers):
                conn = http_client("127.0.0.1", port, timeout=3)
                try:
                    conn.request("GET" if body is None else "POST", path, body, headers)
                    resp = conn.getresponse()
                    return resp.status, resp.read()
                finally:
                    conn.close()

            listing = None
            for _ in range(50):
                if proc.poll() is not None:
                    out, err_out = proc.communicate()
                    self.fail(f"serve exited early ({proc.returncode}): {out}\n{err_out}")
                try:
                    st, raw = req("/api/projects")
                    if st == 200:
                        listing = json.loads(raw)
                        break
                except OSError:
                    time.sleep(0.1)
            self.assertIsNotNone(listing)
            self.assertTrue(listing.get("registry_error"))
            self.assertEqual(len(listing["projects"]), 1)
            self.assertEqual(listing["projects"][0]["task_title"], "损坏启动项目 A")
            token = listing["token"]

            st_task, raw_task = req("/api/task")
            self.assertEqual(st_task, 200)
            self.assertEqual(json.loads(raw_task)["title"], "损坏启动项目 A")

            st_write, _ = req(
                "/api/comments",
                json.dumps({"node": "N-01", "body": "损坏启动仍可写入"}),
                **{"X-Inkloop": token},
            )
            self.assertEqual(st_write, 201)

            # Repair registry -> hot reload picks up proj_b and clears registry_error.
            self.registry_path.unlink()
            registry = ProjectRegistry(self.registry_path)
            entry_a, _ = registry.add(proj_a)
            entry_b, _ = registry.add(proj_b)
            st_fixed, raw_fixed = req("/api/projects")
            self.assertEqual(st_fixed, 200)
            fixed_list = json.loads(raw_fixed)
            self.assertEqual(fixed_list.get("registry_error"), "")
            self.assertEqual({p["id"] for p in fixed_list["projects"]}, {entry_a.id, entry_b.id})
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_locked_project_does_not_block_other_projects_and_probes_run_in_parallel(self):
        import sqlite3
        import time

        proj_a = self.init_project("nonblock-a", "项目 A", "A 节点")
        proj_b = self.init_project("nonblock-b", "项目 B", "B 节点")
        proj_c = self.init_project("nonblock-c", "项目 C", "C 节点")
        registry = ProjectRegistry(self.registry_path)
        entry_a, _ = registry.add(proj_a)
        entry_b, _ = registry.add(proj_b)
        entry_c, _ = registry.add(proj_c)

        probe_timeout = 0.45
        mgr = ProjectManager(registry=registry, probe_timeout=probe_timeout, db_timeout=0.1)
        httpd = InkloopServer(None, 0, manager=mgr).build_http_server()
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

        # Warm up Project A context.
        st_init, raw_init = req(f"/api/task?project={entry_a.id}")
        self.assertEqual(st_init, 200)
        token = json.loads(raw_init)["token"]

        # Mutate all three projects so title cache mtime/size changes.
        self.run_cli("--project", str(proj_a), "add", "A 新节点")
        self.run_cli("--project", str(proj_b), "add", "B 新节点")
        self.run_cli("--project", str(proj_c), "add", "C 新节点")

        # Verify warm resolve(A) does NOT open an extra SQLite probe connection even after mtime change.
        probe_calls = []
        orig_probe_sqlite = mgr._probe_sqlite

        def tracked_probe_sqlite(db_file, sig):
            probe_calls.append(Path(db_file).resolve())
            return orig_probe_sqlite(db_file, sig)

        mgr._probe_sqlite = tracked_probe_sqlite
        st_warm, _ = req(f"/api/task?project={entry_a.id}")
        self.assertEqual(st_warm, 200)
        self.assertNotIn((proj_a / ".inkloop" / "task.db").resolve(), probe_calls)

        # Lock BOTH B and C with EXCLUSIVE SQLite transactions, then run /api/projects concurrently with /api/task?project=A.
        lock_b = sqlite3.connect(proj_b / ".inkloop" / "task.db", isolation_level=None, timeout=1)
        lock_c = sqlite3.connect(proj_c / ".inkloop" / "task.db", isolation_level=None, timeout=1)
        self.addCleanup(lock_b.close)
        self.addCleanup(lock_c.close)
        lock_b.execute("BEGIN EXCLUSIVE")
        lock_c.execute("BEGIN EXCLUSIVE")
        try:
            list_result = {}

            def fetch_projects():
                t0 = time.monotonic()
                list_result["status"], list_result["body"] = req("/api/projects")
                list_result["elapsed"] = time.monotonic() - t0

            list_thread = Thread(target=fetch_projects, daemon=True)
            list_thread.start()
            # Give /api/projects a moment to enter SQLite probing on B and C.
            time.sleep(0.08)

            # Requesting Project A while /api/projects is probing locked B & C must finish quickly (not blocked by B/C).
            t_a0 = time.monotonic()
            st_a, raw_a = req(f"/api/task?project={entry_a.id}")
            elapsed_a = time.monotonic() - t_a0
            self.assertEqual(st_a, 200)
            self.assertEqual(json.loads(raw_a)["title"], "项目 A")
            self.assertLess(elapsed_a, probe_timeout * 0.6, f"Project A was blocked by locked B/C: {elapsed_a:.3f}s")

            # Writing to Project A while B/C are locked also completes quickly.
            t_w0 = time.monotonic()
            st_w, _ = req(
                "/api/comments",
                json.dumps({"node": "N-01", "body": "B/C 锁定时快速写入 A"}),
                **{"X-Inkloop": token, "X-Inkloop-Project": entry_a.id},
            )
            elapsed_w = time.monotonic() - t_w0
            self.assertEqual(st_w, 201)
            self.assertLess(elapsed_w, probe_timeout * 0.6, f"Write to A was blocked by locked B/C: {elapsed_w:.3f}s")

            list_thread.join(timeout=3)
            self.assertEqual(list_result["status"], 200)
            # Two locked projects probed in parallel must finish well under 2 * probe_timeout.
            self.assertLess(
                list_result["elapsed"],
                probe_timeout * 1.75,
                f"Probing B and C appears serialized: {list_result['elapsed']:.3f}s",
            )
            by_id = {p["id"]: p for p in json.loads(list_result["body"])["projects"]}
            self.assertTrue(by_id[entry_a.id]["available"])
            self.assertTrue(by_id[entry_b.id]["busy"])
            self.assertTrue(by_id[entry_c.id]["busy"])
        finally:
            lock_b.execute("ROLLBACK")
            lock_c.execute("ROLLBACK")
            lock_b.close()
            lock_c.close()

        # When already-warm Project A itself gets locked, direct query returns 503 project_busy cleanly.
        lock_a = sqlite3.connect(proj_a / ".inkloop" / "task.db", isolation_level=None, timeout=1)
        self.addCleanup(lock_a.close)
        lock_a.execute("BEGIN EXCLUSIVE")
        try:
            st_busy, raw_busy = req(f"/api/task?project={entry_a.id}")
            self.assertEqual(st_busy, 503)
            self.assertEqual(json.loads(raw_busy).get("code"), "project_busy")
        finally:
            lock_a.execute("ROLLBACK")
            lock_a.close()

    def test_sqlite_error_classification_readonly_and_transient_return_503_only_corrupt_returns_404(self):
        import sqlite3

        proj_ro = self.init_project("ro-proj", "只读库项目", "只读节点")
        proj_bad = self.init_project("corrupt-warm-proj", "热坏库项目", "坏库节点")
        proj_empty = self.init_project("empty-sqlite-proj", "空表库项目", "空表节点")
        registry = ProjectRegistry(self.registry_path)
        entry_ro, _ = registry.add(proj_ro)
        entry_bad, _ = registry.add(proj_bad)
        entry_empty, _ = registry.add(proj_empty)

        httpd = server(proj_ro / ".inkloop" / "task.db", 0, registry=registry)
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

        # Warm all three project contexts.
        st0, raw0 = req(f"/api/task?project={entry_ro.id}")
        self.assertEqual(st0, 200)
        token = json.loads(raw0)["token"]
        self.assertEqual(req(f"/api/task?project={entry_bad.id}")[0], 200)
        self.assertEqual(req(f"/api/task?project={entry_empty.id}")[0], 200)

        # 1. Read-only task.db (chmod 444): POST write returns 503 "保存失败，请稍后重试", NEVER 404 project_unavailable!
        ro_db = proj_ro / ".inkloop" / "task.db"
        orig_mode = ro_db.stat().st_mode
        os.chmod(ro_db, 0o444)
        self.addCleanup(lambda: os.chmod(ro_db, orig_mode) if ro_db.exists() else None)
        if os.geteuid() != 0:
            st_ro_get, _ = req(f"/api/task?project={entry_ro.id}")
            self.assertEqual(st_ro_get, 200)
            st_ro_post, raw_ro_post = req(
                "/api/comments",
                json.dumps({"node": "N-01", "body": "只读库写入尝试"}),
                **{"X-Inkloop": token, "X-Inkloop-Project": entry_ro.id},
            )
            self.assertEqual(st_ro_post, 503)
            ro_payload = json.loads(raw_ro_post)
            self.assertEqual(ro_payload.get("error"), "保存失败，请稍后重试")
            self.assertNotEqual(ro_payload.get("code"), "project_unavailable")
        os.chmod(ro_db, orig_mode)

        # 2. Transient OperationalError / IntegrityError must stay 503 (never unmount tab with 404).
        for exc in (
            sqlite3.OperationalError("disk I/O error"),
            sqlite3.OperationalError("unable to open database file"),
            sqlite3.OperationalError("attempt to write a readonly database"),
            sqlite3.IntegrityError("FOREIGN KEY constraint failed"),
        ):
            payload_r, code_r = InkloopServer._sqlite_error_response(exc, is_write=False)
            self.assertEqual(code_r, 503, str(exc))
            self.assertNotEqual(payload_r.get("code"), "project_unavailable")
            payload_w, code_w = InkloopServer._sqlite_error_response(exc, is_write=True)
            self.assertEqual(code_w, 503, str(exc))
            self.assertEqual(payload_w.get("error"), "保存失败，请稍后重试")

        # 3. Confirmed corruption (non-SQLite bytes) on warm context returns 404 project_unavailable.
        (proj_bad / ".inkloop" / "task.db").write_bytes(b"corrupted-garbage-bytes")
        st_bad, raw_bad = req(f"/api/task?project={entry_bad.id}")
        self.assertEqual(st_bad, 404)
        self.assertEqual(json.loads(raw_bad).get("code"), "project_unavailable")

        # 4. Valid SQLite file missing Inkloop `task` table on warm context returns 404 project_unavailable.
        empty_db = proj_empty / ".inkloop" / "task.db"
        empty_db.unlink()
        conn = sqlite3.connect(empty_db)
        try:
            conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            conn.commit()
        finally:
            conn.close()
        st_empty, raw_empty = req(f"/api/task?project={entry_empty.id}")
        self.assertEqual(st_empty, 404)
        self.assertEqual(json.loads(raw_empty).get("code"), "project_unavailable")


if __name__ == "__main__":
    unittest.main()
