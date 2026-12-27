import http.client
import json
from threading import Thread

from helpers import InkloopTestCase
from inkloop import server

http_client = http.client.HTTPConnection


class HttpApiTests(InkloopTestCase):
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
        for asset in [
            "/",
            "/style.css",
            "/js/main.js",
            "/js/api.js",
            "/js/store.js",
            "/js/canvas.js",
            "/js/panel.js",
            "/js/dialogs.js",
            "/js/global-view.js",
            "/js/markdown.js",
            "/js/viewer.js",
            "/vendor/marked.esm.js",
            "/vendor/purify.es.mjs",
        ]:
            self.assertEqual(request(asset)[0], 200)
        self.assertEqual(request("/js/../db.py")[0], 404)

        headers = {"X-Inkloop": read()["token"]}
        create = "/api/requirements"
        self.assertEqual(request(create, b"{}")[0], 403)
        self.assertEqual(request(create, b'{"title":" "} ', **headers)[0], 400)
        status, body = request(create, json.dumps({"title": "导出报告", "body": "保留原始结果"}), **headers)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["id"], "N-03")
        stage = "/api/requirements/stage"
        self.assertEqual(request(stage, b"{}")[0], 403)
        self.assertEqual(request(stage, json.dumps({"requirement": "N-03", "kind": "implementation"}), **headers)[0], 400)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id": "N-03", "revision": 0}), **headers)[0], 400)
        status, body = request(
            stage,
            json.dumps({"requirement": "N-03", "kind": "design", "title": "设计方案", "body": "生成 CSV"}),
            **headers,
        )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["id"], "N-04")
        self.assertEqual(read()["nodes"][2]["status"], "active")
        self.assertEqual(
            request(stage, json.dumps({"requirement": "N-03", "kind": "implementation", "title": "功能实现"}), **headers)[0],
            400,
        )
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id": "N-04", "revision": 0}))[0], 403)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id": "N-04", "revision": 99}), **headers)[0], 409)
        self.assertEqual(request("/api/nodes/bind", json.dumps({"id": "N-04", "revision": 0}), **headers)[0], 200)
        self.assertEqual(read()["nodes"][3]["status"], "done")
        status, body = request(
            stage,
            json.dumps({"requirement": "N-03", "kind": "implementation", "title": "功能实现"}),
            **headers,
        )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["parent_id"], "N-04")
        update = "/api/nodes/update"
        payload = json.dumps({"id": "N-04", "body": "生成 CSV v2", "revision": 1, "status": "active"})
        self.assertEqual(request(update, payload)[0], 403)
        self.assertEqual(request(update, payload, **headers)[0], 200)
        self.assertEqual(request(update, payload, **headers)[0], 409)
        self.assertIn("生成 CSV v2", self.cli("show", "N-04"))
        self.assertIn("生成 CSV v2", self.cli("show", "--all"))
        self.assertEqual(read()["nodes"][4]["parent_id"], "N-04")
        self.assertEqual(request(update, json.dumps({"id": "N-05", "revision": 0, "status": "done"}), **headers)[0], 200)
        self.assertEqual(read()["nodes"][2]["status"], "active")
        n03_rev = read()["nodes"][2]["revision"]
        self.assertEqual(request(update, json.dumps({"id": "N-03", "revision": n03_rev, "status": "done"}), **headers)[0], 200)
        self.assertEqual(read()["nodes"][2]["status"], "done")
        self.assertEqual(request("/api/nodes/reject", json.dumps({"id": "N-04", "revision": 2}), **headers)[0], 400)
        delete = "/api/nodes/delete"
        self.assertEqual(request(delete, json.dumps({"id": "N-04", "revision": 2}))[0], 403)
        self.assertEqual(request(delete, json.dumps({"id": "N-04", "revision": 0}), **headers)[0], 409)
        status, body = request(delete, json.dumps({"id": "N-04", "revision": 2}), **headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["deleted"], ["N-04", "N-05"])
        self.assertEqual([n["id"] for n in read()["nodes"]], ["N-01", "N-02", "N-03"])
        n03_rev = read()["nodes"][2]["revision"]
        self.assertEqual(
            request("/api/nodes/reject", json.dumps({"id": "N-03", "revision": n03_rev, "reason": "暂缓"}), **headers)[0],
            200,
        )
        self.assertEqual(read()["nodes"][2]["status"], "rejected")

        path = "/api/comments"
        self.assertEqual(request(path, b"{}")[0], 403)
        for body in [b"[]", b"{", b'{"node":"N-01","body":" "}']:
            self.assertEqual(request(path, body, **headers)[0], 400)
        payload = json.dumps({"node": "N-01", "body": "请补充 P95 < 200ms"})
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

    def test_dual_session_cascade_delete_conflict(self):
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

        headers = {"X-Inkloop": read()["token"]}
        # Session A creates requirement N-03 -> design N-04 and binds it to the task.
        self.assertEqual(self.cli("requirement", "并发删除保护"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "设计"), "N-04")
        self.assertEqual(self.cli("bind", "N-03"), "N-03")
        n03_before = next(n for n in read()["nodes"] if n["id"] == "N-03")
        self.assertEqual(n03_before["revision"], 2)

        # User opens delete dialog seeing [N-03, N-04]. Meanwhile Session B stages N-05 via CLI.
        self.assertEqual(self.cli("stage", "N-03", "implementation", "--title", "实现"), "N-05")
        n03_after = next(n for n in read()["nodes"] if n["id"] == "N-03")
        self.assertEqual(n03_after["revision"], 2)

        # Invalid expected_deleted payloads are rejected with 400.
        for bad in (None, [], "N-03", ["X-01"]):
            self.assertEqual(
                request(
                    "/api/nodes/delete",
                    json.dumps({"id": "N-03", "revision": 2, "expected_deleted": bad}),
                    **headers,
                )[0],
                400,
            )

        # Session A confirms stale cascade scope [N-03, N-04] -> 409 Conflict, ZERO nodes deleted!
        status, body = request(
            "/api/nodes/delete",
            json.dumps({"id": "N-03", "revision": 2, "expected_deleted": ["N-03", "N-04"]}),
            **headers,
        )
        self.assertEqual(status, 409, body)
        remaining_ids = [n["id"] for n in read()["nodes"]]
        self.assertEqual(remaining_ids, ["N-01", "N-02", "N-03", "N-04", "N-05"])

        # After refreshing and confirming the updated scope [N-03, N-04, N-05], deletion succeeds.
        status, body = request(
            "/api/nodes/delete",
            json.dumps({"id": "N-03", "revision": 2, "expected_deleted": ["N-03", "N-04", "N-05"]}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["deleted"], ["N-03", "N-04", "N-05"])
        self.assertEqual([n["id"] for n in read()["nodes"]], ["N-01", "N-02"])
