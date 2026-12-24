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
