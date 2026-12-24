import http.client
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from inkloop import server


class RoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.cli("init", "性能分析", "--goal", "缩短延迟")
        self.cli("add", "基准测试", "--status", "active")
        self.cli("add", "比较两个方案")

    def cli(self, *args, fail=False):
        result = subprocess.run([sys.executable, "inkloop", "--project", str(self.project), *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2 if fail else 0, result.stderr)
        return result.stdout.strip()

    def test_thread_identity_and_persistence(self):
        self.cli("comment", "N-02", "记录峰值")
        self.cli("comment", "N-01", "记录负载")
        for _ in range(2):
            self.assertEqual(json.loads(self.cli("show", "--json"))["pending"], ["C-01", "C-02"])
        self.cli("reply", "C-02", "500 QPS")
        self.cli("reply", "C-02", "另测 1000 QPS")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(view["pending"], ["C-01"])
        self.assertEqual(len(view["nodes"][0]["comments"][0]["replies"]), 2)
        self.assertIn("记录峰值", self.cli("show"))

    def test_invalid_writes(self):
        for args in [("init", "覆盖"), ("reply", "C-99", "x"), ("comment", "N-99", "x"),
                     ("comment", "N-01", "  "), ("update", "N-01", "--status", "other"),
                     ("update", "N-01", "--title", " ")]:
            self.cli(*args, fail=True)
        self.assertIn("性能分析", self.cli("show"))

    def test_old_database_keeps_threads(self):
        path = self.project / ".inkloop/task.db"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
          DROP INDEX node_stage_active;
          ALTER TABLE node RENAME TO node_v2;
          CREATE TABLE node (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                             status TEXT NOT NULL);
          INSERT INTO node SELECT id,title,body,status FROM node_v2;
          DROP TABLE node_v2;
          DROP TABLE comment;
          CREATE TABLE comment (
              id INTEGER PRIMARY KEY, node_id INTEGER NOT NULL REFERENCES node(id),
              body TEXT NOT NULL, created TEXT NOT NULL
          );
          PRAGMA user_version=0;
          INSERT INTO comment VALUES (1,1,'原评论','2026-01-01');
          INSERT INTO reply VALUES (1,1,'原回复','2026-01-02');
        """)
        data = json.loads(self.cli("show", "--json"))
        old = data["nodes"][0]["comments"][0]
        self.assertEqual(old["body"], "原评论")
        self.assertFalse(old["resolved"])
        self.assertFalse(old["pending"])
        self.assertEqual(old["replies"][0]["body"], "原回复")
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_edit_resolve_delete_restore(self):
        def view():
            return json.loads(self.cli("show", "--json"))

        self.cli("comment", "N-01", "初稿")
        self.cli("reply", "C-01", "答复一")
        self.cli("edit", "C-01", "  ", fail=True)
        self.cli("edit", "C-01", "初稿")
        self.assertEqual(view()["pending"], [])
        self.cli("edit", "C-01", "修正")
        self.assertEqual(view()["pending"], ["C-01"])
        self.cli("resolve", "C-01")
        self.assertEqual(view()["pending"], [])
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.cli("reopen", "C-01")
        self.assertEqual(view()["pending"], ["C-01"])
        self.cli("reply", "C-01", "答复二")
        self.assertEqual(view()["pending"], [])
        self.cli("delete", "C-01")
        self.assertEqual(view()["nodes"][0]["comments"], [])
        self.assertNotIn("答复", self.cli("show"))
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.assertEqual(self.cli("comment", "N-02", "新评论"), "C-02")
        self.cli("restore", "C-01")
        old = view()["nodes"][0]["comments"][0]
        self.assertEqual(old["body"], "修正")
        self.assertTrue(old["edited"])
        self.assertEqual([r["body"] for r in old["replies"]], ["答复一", "答复二"])

    def test_independent_requirements(self):
        self.cli("comment", "N-02", "原讨论")
        self.cli("requirement", "  ", fail=True)
        self.cli("requirement", "太长", "--body", "x" * 8001, fail=True)
        first = json.loads(self.cli("requirement", "第一条需求", "--body", "第一条说明", "--json"))
        self.assertEqual(first, {"id": "N-03", "kind": "request", "requirement_id": "N-03", "bound": False})
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(len(view["nodes"]), 3)
        self.cli("bind", "N-03", fail=True)
        self.cli("stage", "N-03", "implementation", fail=True)
        design = json.loads(self.cli("stage", "N-03", "design", "--body", "设计正文", "--status", "active", "--json"))
        self.assertEqual(design, {"id": "N-04", "kind": "design", "requirement_id": "N-03", "parent_id": "N-03", "bound": False})
        self.cli("stage", "N-03", "design", fail=True)
        self.cli("stage", "N-04", "implementation", fail=True)
        self.assertEqual(self.cli("bind", "N-04"), "N-03")
        impl = json.loads(self.cli("stage", "N-04", "implementation", "--json"))
        self.assertEqual(impl, {"id": "N-05", "kind": "implementation", "requirement_id": "N-03", "parent_id": "N-04", "bound": True})
        self.cli("unbind", "N-03", fail=True)
        n02_design = json.loads(self.cli("stage", "N-02", "design", "--title", "N-02 设计", "--json"))
        self.assertEqual(n02_design, {"id": "N-06", "kind": "design", "requirement_id": "N-02", "parent_id": "N-02", "bound": True})
        self.assertEqual(self.cli("requirement", "第二条需求"), "N-07")
        self.cli("comment", "N-05", "验证了吗？")
        view = json.loads(self.cli("show", "--json"))
        nodes = view["nodes"]
        self.assertEqual(len(nodes), 7)
        self.assertEqual([n["kind"] for n in nodes], ["node", "node", "request", "design", "implementation", "design", "request"])
        self.assertEqual([n["parent_id"] for n in nodes], [None, None, None, "N-03", "N-04", "N-02", None])
        self.assertEqual([n["requirement_id"] for n in nodes], [None, "N-02", "N-03", "N-03", "N-03", "N-02", "N-07"])
        self.assertEqual([n["bound"] for n in nodes], [True, True, True, True, True, True, False])
        self.assertEqual(nodes[1]["comments"][0]["body"], "原讨论")
        self.assertEqual(nodes[2]["body"], "第一条说明")
        self.assertEqual(nodes[3]["body"], "设计正文")
        self.assertEqual(nodes[3]["status"], "active")
        self.assertEqual(nodes[4]["comments"][0]["body"], "验证了吗？")
        self.assertEqual(nodes[6]["body"], "")
        self.assertIn("实现 ← N-04", self.cli("show"))

    def test_reject_design_and_requirement(self):
        self.cli("requirement", "探索需求")
        self.cli("stage", "N-03", "design", "--title", "设计 A")
        self.assertEqual(self.cli("reject", "N-04", "--reason", "成本过高"), "N-04")
        self.cli("bind", "N-03", fail=True)
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "设计 B"), "N-05")
        self.cli("reopen", "N-04", fail=True)
        self.cli("bind", "N-03")
        self.assertEqual(self.cli("reject", "N-03", "--reason", "需求取消"), "N-03 N-05")
        view = json.loads(self.cli("show", "--json"))
        by_id = {n["id"]: n for n in view["nodes"]}
        self.assertEqual(by_id["N-03"]["status"], "rejected")
        self.assertFalse(by_id["N-03"]["bound"])
        self.assertIn("需求取消", by_id["N-03"]["body"])
        self.assertEqual(by_id["N-05"]["status"], "rejected")
        self.assertFalse(by_id["N-05"]["bound"])
        self.assertIn("成本过高", by_id["N-04"]["body"])
        self.cli("stage", "N-03", "design", fail=True)
        self.cli("bind", "N-03", fail=True)
        self.assertEqual(self.cli("reopen", "N-03"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "设计 C"), "N-06")

    def test_delete_and_restore_nodes(self):
        self.cli("requirement", "待删除需求")
        self.cli("stage", "N-03", "design")
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation")
        self.cli("comment", "N-05", "实现评论")
        self.assertEqual(self.cli("delete", "N-04"), "N-04 N-05")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual([n["id"] for n in view["nodes"]], ["N-01", "N-02", "N-03"])
        self.assertFalse(view["nodes"][2]["bound"])
        self.assertEqual(view["pending"], [])
        self.cli("comment", "N-04", "不应写入", fail=True)
        self.cli("update", "N-04", "--status", "done", fail=True)
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.cli("restore", "N-05", fail=True)
        self.assertEqual(self.cli("restore", "N-04"), "N-04")
        self.cli("bind", "N-03")
        self.assertEqual(self.cli("restore", "N-05"), "N-05")
        self.assertEqual(json.loads(self.cli("show", "--json"))["pending"], ["C-01"])
        self.cli("delete", "N-04")
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "新设计"), "N-06")
        self.cli("restore", "N-04", fail=True)
        self.assertEqual(self.cli("delete", "N-03"), "N-03 N-06")
        self.assertEqual([n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]], ["N-01", "N-02"])
        self.assertEqual(self.cli("restore", "N-03"), "N-03")
        self.assertEqual(self.cli("delete", "N-02"), "N-02")
        self.assertEqual([n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]], ["N-01", "N-03"])
        self.assertEqual(self.cli("restore", "N-02"), "N-02")

    def test_v1_migration(self):
        self.cli("comment", "N-01", "保留评论")
        self.cli("reply", "C-01", "保留回复")
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA legacy_alter_table=ON;
          DROP INDEX node_stage_active;
          ALTER TABLE node RENAME TO node_v2;
          CREATE TABLE node (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                             status TEXT NOT NULL);
          INSERT INTO node SELECT id,title,body,status FROM node_v2;
          DROP TABLE node_v2;
          PRAGMA legacy_alter_table=OFF;
          PRAGMA user_version=1;
        """)
        self.cli("requirement", "新增独立需求")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(view["nodes"][0]["comments"][0]["replies"][0]["body"], "保留回复")
        self.assertEqual(len(view["nodes"]), 3)
        self.assertEqual(view["nodes"][2]["kind"], "request")
        self.assertEqual(view["nodes"][2]["parent_id"], None)
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_web_cli_round_trip(self):
        http = server(self.project / ".inkloop/task.db", 0)
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        def request(path="/api/task", body=None, **headers):
            conn = http_client("127.0.0.1", http.server_port, timeout=3)
            try:
                conn.request("GET" if body is None else "POST", path, body, headers)
                resp = conn.getresponse()
                return resp.status, resp.read()
            finally:
                conn.close()

        def read():
            status, data = request()
            self.assertEqual(status, 200)
            return json.loads(data)

        self.assertEqual(request("/", Host="example.invalid")[0], 403)
        for path in ["/", "/app.js", "/style.css"]:
            self.assertEqual(request(path)[0], 200)
        headers = {"X-Inkloop": read()["token"]}
        create = "/api/requirements"
        self.assertEqual(request(create, b"{}")[0], 403)
        self.assertEqual(request(create, b'{"title":" "} ', **headers)[0], 400)
        status, body = request(create, json.dumps({"title":"导出报告","body":"保留原始结果"}), **headers)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["id"], "N-03")
        stage = "/api/requirements/stage"
        self.assertEqual(request(stage, b"{}")[0], 403)
        self.assertEqual(request(stage, json.dumps({"requirement":"N-03","kind":"implementation"}), **headers)[0], 400)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id":"N-03","revision":0}), **headers)[0], 400)
        status, body = request(stage, json.dumps({"requirement":"N-03","kind":"design","title":"设计方案","body":"生成 CSV"}), **headers)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["id"], "N-04")
        self.assertEqual(request(stage, json.dumps({"requirement":"N-03","kind":"implementation","title":"功能实现"}), **headers)[0], 400)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id":"N-04","revision":0}))[0], 403)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id":"N-04","revision":99}), **headers)[0], 409)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id":"N-04","revision":0}), **headers)[0], 200)
        status, body = request(stage, json.dumps({"requirement":"N-03","kind":"implementation","title":"功能实现"}), **headers)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["parent_id"], "N-04")
        update = "/api/nodes/update"
        payload = json.dumps({"id":"N-04","body":"生成 CSV v2","revision":1,"status":"active"})
        self.assertEqual(request(update, payload)[0], 403)
        self.assertEqual(request(update, payload, **headers)[0], 200)
        self.assertEqual(request(update, payload, **headers)[0], 409)
        self.assertIn("生成 CSV v2", self.cli("show"))
        self.assertEqual(read()["nodes"][4]["parent_id"], "N-04")
        self.assertEqual(request("/api/nodes/reject", json.dumps({"id":"N-04","revision":2}), **headers)[0], 400)
        delete = "/api/nodes/delete"
        self.assertEqual(request(delete, json.dumps({"id":"N-04","revision":2}))[0], 403)
        self.assertEqual(request(delete, json.dumps({"id":"N-04","revision":0}), **headers)[0], 409)
        status, body = request(delete, json.dumps({"id":"N-04","revision":2}), **headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["deleted"], ["N-04", "N-05"])
        self.assertEqual([n["id"] for n in read()["nodes"]], ["N-01", "N-02", "N-03"])
        self.assertEqual(request("/api/nodes/reject", json.dumps({"id":"N-03","revision":2,"reason":"暂缓"}), **headers)[0], 200)
        self.assertEqual(read()["nodes"][2]["status"], "rejected")
        path = "/api/comments"
        self.assertEqual(request(path, b"{}")[0], 403)
        for body in [b"[]", b"{", b'{"node":"N-01","body":" "}']:
            self.assertEqual(request(path, body, **headers)[0], 400)
        payload = json.dumps({"node":"N-01","body":"请补充 P95 < 200ms"})
        self.assertEqual(request(path, payload, **headers)[0], 201)
        self.assertIn("请补充 P95", self.cli("show"))
        self.cli("update", "N-01", "--body", "P95 为 180ms", "--status", "done")
        self.cli("reply", "C-01", "已补充")
        data = read()
        self.assertEqual(data["pending"], [])
        self.assertEqual(data["nodes"][0]["status"], "done")
        self.assertEqual(data["nodes"][0]["comments"][0]["replies"][0]["body"], "已补充")
        self.assertEqual(data["nodes"][1]["comments"], [])

        def mutate(action, revision, **kwargs):
            payload = json.dumps({"id": "C-01", "revision": revision, **kwargs})
            return request(path + "/" + action, payload, **headers)[0]

        self.assertEqual(mutate("delete", 0), 409)  # newer CLI reply
        self.assertEqual(mutate("edit", 1, body="调整目标"), 200)
        self.assertEqual(mutate("edit", 1, body="旧页面"), 409)
        self.assertEqual(read()["pending"], ["C-01"])
        self.assertEqual(mutate("resolve", 2), 200)
        self.assertEqual(read()["pending"], [])
        self.assertEqual(mutate("reopen", 3), 200)
        self.assertEqual(mutate("delete", 4), 200)
        self.assertEqual(read()["nodes"][0]["comments"], [])
        self.assertEqual(mutate("restore", 5), 200)
        self.assertEqual(read()["nodes"][0]["comments"][0]["body"], "调整目标")
        self.assertEqual(request(path + "/delete", b"{}")[0], 403)


http_client = http.client.HTTPConnection
