import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Thread

from helpers import InkloopTestCase
from inkloop import server
from inkloop.files import TEXT_LIMIT

http_client = http.client.HTTPConnection


class ArtifactAndPreviewTests(InkloopTestCase):
    def start_server(self):
        http = server(self.project / ".inkloop/task.db", 0)
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        def request(path="/api/task", body=None, **headers):
            conn = http_client("127.0.0.1", http.server_port, timeout=5)
            try:
                conn.request("GET" if body is None else "POST", path, body, headers)
                resp = conn.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                conn.close()

        return request

    def test_cli_artifact_lifecycle_and_validation(self):
        (self.project / "docs").mkdir()
        (self.project / "docs/design.md").write_text("# 标题\n", encoding="utf-8")

        a1 = self.cli("artifact", "add", "task", "docs/design.md")
        self.assertEqual(a1, "A-01")
        # Duplicate attachment on same owner returns the same ID.
        self.assertEqual(self.cli("artifact", "add", "task", "./docs/design.md"), "A-01")
        a2 = self.cli("artifact", "add", "N-01", "https://example.com/report")
        self.assertEqual(a2, "A-02")

        for bad in ["../outside.txt", "/etc/passwd", "file:///etc/passwd", "javascript:alert(1)", "a\\b.md"]:
            self.cli("artifact", "add", "N-01", bad, fail=True)
        self.cli("artifact", "add", "N-99", "docs/design.md", fail=True)

        data = json.loads(self.cli("show", "--json"))
        self.assertEqual(len(data["artifacts"]), 1)
        g1 = data["artifacts"][0]
        self.assertEqual(g1["id"], "A-01")
        self.assertEqual(g1["location"], "docs/design.md")
        self.assertEqual(g1["freshness"], "current")
        self.assertEqual(len(g1["revisions"]), 1)
        self.assertEqual(g1["revisions"][0]["location"], "docs/design.md")
        self.assertEqual(g1["revisions"][0]["note"], "初始登记")
        self.assertEqual(data["nodes"][0]["artifacts"], [{"id": "A-02", "location": "https://example.com/report"}])
        self.assertIn("全局信息 A-01 docs/design.md", self.cli("show"))

        self.assertEqual(self.cli("artifact", "remove", "A-01"), "A-01")
        self.cli("artifact", "remove", "A-01", fail=True)
        self.assertTrue((self.project / "docs/design.md").is_file())

    def test_http_artifact_preview_types_and_security(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "design.md").write_text("# 设计\n\n![图](arch.svg)\n", encoding="utf-8")
        (docs / "arch.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
        (docs / "page.html").write_text("<h1>Hello</h1><script>alert(1)</script>", encoding="utf-8")
        (docs / "metrics.csv").write_text("name,latency\np50,12\np95,48\n", encoding="utf-8")
        (docs / "config.json").write_text('{"k":1}', encoding="utf-8")
        (docs / "sample.pdf").write_bytes(b"%PDF-1.4\n%EOF\n")
        (docs / "blob.bin").write_bytes(b"\x00\x01\x02\xffbinary")
        (docs / "notes").write_text("plain utf8 without extension\n", encoding="utf-8")
        (docs / "huge.txt").write_bytes(b"a" * (TEXT_LIMIT + 16))
        (docs / "subdir").mkdir()

        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside_file = Path(outside_dir.name) / "secret.txt"
        outside_file.write_text("top-secret", encoding="utf-8")
        (docs / "escape.txt").symlink_to(outside_file)

        request = self.start_server()
        token = json.loads(request("/api/task")[2])["token"]
        headers = {"X-Inkloop": token}

        def attach_via_api(target, location):
            status, _, body = request(
                "/api/artifacts",
                json.dumps({"target": target, "location": location}),
                **headers,
            )
            self.assertEqual(status, 200, body)
            return json.loads(body)["id"]

        self.assertEqual(request("/api/artifacts", json.dumps({"target": "task", "location": "docs/design.md"}))[0], 403)
        self.assertEqual(request("/api/artifacts", json.dumps({"target": "task", "location": "../x"}), **headers)[0], 400)

        a_md = attach_via_api("N-01", "docs/design.md")
        a_svg = attach_via_api("N-01", "docs/arch.svg")
        a_html = attach_via_api("N-01", "docs/page.html")
        a_csv = attach_via_api("N-01", "docs/metrics.csv")
        a_json = attach_via_api("N-01", "docs/config.json")
        a_pdf = attach_via_api("N-01", "docs/sample.pdf")
        a_bin = attach_via_api("N-01", "docs/blob.bin")
        a_notes = attach_via_api("N-01", "docs/notes")
        a_huge = attach_via_api("N-01", "docs/huge.txt")
        a_missing = attach_via_api("N-01", "docs/missing.md")
        a_escape = attach_via_api("N-01", "docs/escape.txt")
        a_dir = attach_via_api("N-01", "docs/subdir")
        a_url = attach_via_api("task", "https://example.com/pr/1")

        # Markdown meta & raw
        status, hdrs, body = request(f"/api/artifacts/{a_md}/meta")
        self.assertEqual(status, 200)
        meta = json.loads(body)
        self.assertEqual(meta["kind"], "markdown")
        self.assertTrue(meta["previewable"])
        status, hdrs, body = request(f"/api/artifacts/{a_md}/raw")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", hdrs["Content-Type"])
        self.assertIn("sandbox", hdrs["Content-Security-Policy"])
        self.assertEqual(hdrs["X-Content-Type-Options"], "nosniff")
        self.assertIn("# 设计", body.decode("utf-8"))

        # SVG served with image/svg+xml and strict sandbox CSP
        status, hdrs, body = request(f"/api/artifacts/{a_svg}/meta")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["kind"], "image")
        status, hdrs, body = request(f"/api/artifacts/{a_svg}/raw")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs["Content-Type"], "image/svg+xml")
        self.assertIn("sandbox", hdrs["Content-Security-Policy"])

        # HTML served as text/plain (never executed as text/html)
        status, hdrs, body = request(f"/api/artifacts/{a_html}/meta")
        self.assertEqual(json.loads(body)["kind"], "text")
        status, hdrs, body = request(f"/api/artifacts/{a_html}/raw")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", hdrs["Content-Type"])
        self.assertIn("sandbox", hdrs["Content-Security-Policy"])

        # CSV, JSON, extensionless UTF-8 text
        self.assertEqual(json.loads(request(f"/api/artifacts/{a_csv}/meta")[2])["kind"], "csv")
        self.assertEqual(json.loads(request(f"/api/artifacts/{a_json}/meta")[2])["mime"], "application/json")
        self.assertEqual(json.loads(request(f"/api/artifacts/{a_notes}/meta")[2])["kind"], "text")

        # PDF inline allowed in same-origin iframe
        status, hdrs, _ = request(f"/api/artifacts/{a_pdf}/raw")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs["Content-Type"], "application/pdf")
        self.assertIn("frame-ancestors 'self'", hdrs["Content-Security-Policy"])

        # Binary rejected for inline preview (415) but downloadable with ?download=1
        meta_bin = json.loads(request(f"/api/artifacts/{a_bin}/meta")[2])
        self.assertEqual(meta_bin["kind"], "binary")
        self.assertFalse(meta_bin["previewable"])
        self.assertEqual(request(f"/api/artifacts/{a_bin}/raw")[0], 415)
        status, hdrs, body = request(f"/api/artifacts/{a_bin}/raw?download=1")
        self.assertEqual(status, 200)
        self.assertIn("attachment;", hdrs["Content-Disposition"])
        self.assertEqual(body, b"\x00\x01\x02\xffbinary")

        # Oversized text file reports non-previewable in meta, 413 on inline raw, 200 on download
        meta_huge = json.loads(request(f"/api/artifacts/{a_huge}/meta")[2])
        self.assertFalse(meta_huge["previewable"])
        self.assertEqual(request(f"/api/artifacts/{a_huge}/raw")[0], 413)
        self.assertEqual(request(f"/api/artifacts/{a_huge}/raw?download=1")[0], 200)

        # Missing file -> 404; symlink escape & directory -> 403
        self.assertEqual(request(f"/api/artifacts/{a_missing}/meta")[0], 404)
        self.assertEqual(request(f"/api/artifacts/{a_missing}/raw")[0], 404)
        self.assertEqual(request(f"/api/artifacts/{a_escape}/meta")[0], 403)
        self.assertEqual(request(f"/api/artifacts/{a_escape}/raw")[0], 403)
        self.assertEqual(request(f"/api/artifacts/{a_dir}/meta")[0], 403)
        self.assertEqual(request(f"/api/artifacts/{a_dir}/raw")[0], 403)

        # Web URL artifact meta & raw
        meta_url = json.loads(request(f"/api/artifacts/{a_url}/meta")[2])
        self.assertEqual(meta_url["kind"], "url")
        self.assertFalse(meta_url["previewable"])
        self.assertEqual(request(f"/api/artifacts/{a_url}/raw")[0], 400)

        # Unknown artifact ID & non-local host
        self.assertEqual(request("/api/artifacts/A-99/meta")[0], 404)
        self.assertEqual(request(f"/api/artifacts/{a_md}/raw", Host="evil.invalid")[0], 403)

        # Soft-deleting owning node hides its artifacts from preview
        self.cli("delete", "N-01")
        self.assertEqual(request(f"/api/artifacts/{a_md}/meta")[0], 404)
        self.assertEqual(request(f"/api/artifacts/{a_md}/raw")[0], 404)

        # Removing task artifact works via API
        self.assertEqual(request("/api/artifacts/remove", json.dumps({"id": a_url}), **headers)[0], 200)
        self.assertEqual(request(f"/api/artifacts/{a_url}/meta")[0], 404)

    def test_global_artifact_cli_and_evolution_lifecycle(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "arch-v1.svg").write_text("<svg>v1</svg>", encoding="utf-8")
        (docs / "arch-v2.svg").write_text("<svg>v2</svg>", encoding="utf-8")
        (docs / "er-v1.svg").write_text("<svg>er1</svg>", encoding="utf-8")
        (docs / "er-v2.svg").write_text("<svg>er2</svg>", encoding="utf-8")

        g1 = self.cli(
            "global",
            "add",
            "docs/arch-v1.svg",
            "--title",
            "系统架构图",
            "--category",
            "design",
            "--summary",
            "后端与前端整体分层",
            "--node",
            "N-01",
            "--note",
            "初版架构",
        )
        self.assertEqual(g1, "A-01")
        self.assertEqual(self.cli("global", "list", "--stale"), "暂无全局信息")

        listed = json.loads(self.cli("global", "list", "--json"))
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["title"], "系统架构图")
        self.assertEqual(listed[0]["category"], "设计")
        self.assertEqual(listed[0]["updated_by_node"], "N-01")
        self.assertEqual(listed[0]["revisions"][0]["note"], "初版架构")

        # Metadata-only update does not append a new revision.
        self.assertEqual(self.cli("global", "update", "A-01", "--summary", "更新后的说明"), "A-01")
        after_meta = json.loads(self.cli("global", "list", "--json"))[0]
        self.assertEqual(after_meta["summary"], "更新后的说明")
        self.assertEqual(len(after_meta["revisions"]), 1)

        # Mark stale and verify text + --stale filter + snapshot stale_artifacts.
        self.assertEqual(self.cli("global", "stale", "A-01", "--reason", "新增全局视图模块"), "A-01")
        show_text = self.cli("show")
        self.assertIn("待更新全局信息: A-01", show_text)
        self.assertIn("待更新 · 新增全局视图模块", show_text)
        stale_items = json.loads(self.cli("global", "list", "--stale", "--json"))
        self.assertEqual([i["id"] for i in stale_items], ["A-01"])

        # Sync to a new version path: resets freshness, records node and appends revision.
        self.assertEqual(
            self.cli("global", "sync", "A-01", "--location", "docs/arch-v2.svg", "--node", "N-02", "--note", "补全双视图"),
            "A-01",
        )
        synced = json.loads(self.cli("global", "list", "--json"))[0]
        self.assertEqual(synced["location"], "docs/arch-v2.svg")
        self.assertEqual(synced["freshness"], "current")
        self.assertEqual(synced["stale_reason"], "")
        self.assertEqual(synced["updated_by_node"], "N-02")
        self.assertEqual([r["location"] for r in synced["revisions"]], ["docs/arch-v2.svg", "docs/arch-v1.svg"])

        # Promote node artifact -> new global artifact with custom freeform category (source node snapshot untouched).
        node_er1 = self.cli("artifact", "add", "N-01", "docs/er-v1.svg")
        self.assertEqual(node_er1, "A-02")
        g_er = self.cli("global", "promote", "A-02", "--title", "数据库 ER 图", "--category", "数据库")
        self.assertEqual(g_er, "A-03")

        # Promote second node artifact -> upgrades existing global A-03 as a new revision.
        node_er2 = self.cli("artifact", "add", "N-02", "docs/er-v2.svg")
        self.assertEqual(node_er2, "A-04")
        self.assertEqual(self.cli("global", "promote", "A-04", "--target", "A-03", "--note", "新增演进历史表"), "A-03")

        snap = json.loads(self.cli("show", "--json"))
        self.assertEqual(snap["stale_artifacts"], [])
        self.assertEqual(snap["nodes"][0]["artifacts"], [{"id": "A-02", "location": "docs/er-v1.svg"}])
        self.assertEqual(snap["nodes"][1]["artifacts"], [{"id": "A-04", "location": "docs/er-v2.svg"}])
        er_global = next(a for a in snap["artifacts"] if a["id"] == "A-03")
        self.assertEqual(er_global["location"], "docs/er-v2.svg")
        self.assertEqual(er_global["category"], "数据库")
        self.assertEqual(er_global["updated_by_node"], "N-02")
        self.assertEqual([r["location"] for r in er_global["revisions"]], ["docs/er-v2.svg", "docs/er-v1.svg"])
        self.assertEqual(er_global["revisions"][0]["note"], "新增演进历史表")

        # Validation guards: node artifacts cannot be marked stale/synced/updated; global cannot be promoted.
        self.cli("global", "stale", "A-02", fail=True)
        self.cli("global", "sync", "A-02", fail=True)
        self.cli("global", "update", "A-02", "--title", "bad", fail=True)
        self.cli("global", "promote", "A-01", fail=True)
        self.cli("global", "update", "A-03", "--location", "docs/arch-v2.svg", fail=True)

    def test_http_global_artifact_api_and_revision_preview(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "arch-v1.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>V1</text></svg>', encoding="utf-8")
        (docs / "arch-v2.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>V2</text></svg>', encoding="utf-8")
        (docs / "conv.md").write_text("# 代码规范\n", encoding="utf-8")

        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        secret = Path(outside_dir.name) / "secret.txt"
        secret.write_text("nope", encoding="utf-8")
        (docs / "bad-link.txt").symlink_to(secret)

        request = self.start_server()
        token = json.loads(request("/api/task")[2])["token"]
        headers = {"X-Inkloop": token}

        # CSRF check on new endpoints
        for route in ("/api/artifacts/update", "/api/artifacts/freshness", "/api/artifacts/promote"):
            self.assertEqual(request(route, b"{}")[0], 403)

        # Create two global artifacts (English alias -> Chinese preset, plus custom tag)
        status, _, body = request(
            "/api/artifacts",
            json.dumps({
                "target": "task",
                "location": "docs/arch-v1.svg",
                "title": "架构图",
                "category": "设计",
                "summary": "初始版本",
                "node": "N-01",
            }),
            **headers,
        )
        self.assertEqual(status, 200, body)
        a1 = json.loads(body)["id"]

        status, _, body = request(
            "/api/artifacts",
            json.dumps({"target": "task", "location": "docs/conv.md", "title": "规范", "category": "convention"}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        a2 = json.loads(body)["id"]
        art2_init = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a2)
        self.assertEqual(art2_init["category"], "规范")

        # Duplicate location on update returns 409 Conflict
        status, _, _ = request(
            "/api/artifacts/update",
            json.dumps({"id": a2, "location": "docs/arch-v1.svg"}),
            **headers,
        )
        self.assertEqual(status, 409)

        # Mark stale -> sync to v2
        status, _, body = request(
            "/api/artifacts/freshness",
            json.dumps({"id": a1, "freshness": "stale", "reason": "架构变更"}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(request("/api/task")[2])["stale_artifacts"], [a1])

        status, _, body = request(
            "/api/artifacts/freshness",
            json.dumps({
                "id": a1,
                "freshness": "current",
                "location": "docs/arch-v2.svg",
                "node": "N-02",
                "note": "升级到 v2",
            }),
            **headers,
        )
        self.assertEqual(status, 200, body)

        snap = json.loads(request("/api/task")[2])
        art1 = next(a for a in snap["artifacts"] if a["id"] == a1)
        self.assertEqual(len(art1["revisions"]), 2)
        rev_v2_id = art1["revisions"][0]["id"]
        rev_v1_id = art1["revisions"][1]["id"]

        # Preview current (v2) vs historical revision (v1) via ?rev=
        status, _, raw_cur = request(f"/api/artifacts/{a1}/raw")
        self.assertEqual(status, 200)
        self.assertIn(b"<text>V2</text>", raw_cur)

        status, _, meta_v1 = request(f"/api/artifacts/{a1}/meta?rev={rev_v1_id}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(meta_v1)["name"], "arch-v1.svg")

        status, _, raw_v1 = request(f"/api/artifacts/{a1}/raw?rev={rev_v1_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"<text>V1</text>", raw_v1)

        # Invalid or unknown rev parameter rejected cleanly
        self.assertEqual(request(f"/api/artifacts/{a1}/meta?rev=abc")[0], 400)
        self.assertEqual(request(f"/api/artifacts/{a1}/meta?rev=9999")[0], 404)
        self.assertEqual(request(f"/api/artifacts/{a2}/meta?rev={rev_v2_id}")[0], 404)

        # Symlink escape in a historical revision (e.g., replaced on disk after attach) is still blocked (403)
        (docs / "swap-link.txt").write_text("initial ok", encoding="utf-8")
        status, _, body = request(
            "/api/artifacts",
            json.dumps({"target": "task", "location": "docs/swap-link.txt", "title": "越权测试"}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        a_bad = json.loads(body)["id"]
        bad_rev_id = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a_bad)["revisions"][0]["id"]
        (docs / "swap-link.txt").unlink()
        (docs / "swap-link.txt").symlink_to(secret)
        self.assertEqual(request(f"/api/artifacts/{a_bad}/raw?rev={bad_rev_id}")[0], 403)
        # Attaching a symlink escape directly as global artifact is also rejected (403)
        self.assertEqual(
            request("/api/artifacts", json.dumps({"target": "task", "location": "docs/bad-link.txt"}), **headers)[0],
            403,
        )

        # Promote node artifact via HTTP API (overlong/multiline category rejects atomically before mutating target)
        node_art = self.cli("artifact", "add", "N-01", "docs/arch-v1.svg")
        for bad_cat in ("a" * 33, "线1\n线2"):
            status, _, _ = request(
                "/api/artifacts/promote",
                json.dumps({"id": node_art, "target": a2, "category": bad_cat}),
                **headers,
            )
            self.assertEqual(status, 400)
        art2_after_fail = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a2)
        self.assertEqual(art2_after_fail["location"], "docs/conv.md")

        # Valid promote to existing target updates location & appends revision
        status, _, body = request(
            "/api/artifacts/promote",
            json.dumps({"id": node_art, "target": a2, "title": "沉淀后的图", "note": "从 N-01 沉淀"}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        art2_after = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a2)
        self.assertEqual(art2_after["location"], "docs/arch-v1.svg")
        self.assertEqual(art2_after["title"], "沉淀后的图")
        self.assertEqual(len(art2_after["revisions"]), 2)

    def test_global_p1_guards_concurrency_duplicate_create_and_missing_file(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "er-v1.svg").write_text("<svg>er1</svg>", encoding="utf-8")
        (docs / "er-v2.svg").write_text("<svg>er2</svg>", encoding="utf-8")

        request = self.start_server()
        token = json.loads(request("/api/task")[2])["token"]
        headers = {"X-Inkloop": token}

        # P1-2: Duplicate global add via API or promote-as-new returns 409 and never mutates existing A-01
        status, _, body = request(
            "/api/artifacts",
            json.dumps({"target": "task", "location": "docs/er-v1.svg", "title": "原 ER 图", "category": "设计"}),
            **headers,
        )
        self.assertEqual(status, 200, body)
        a1 = json.loads(body)["id"]

        status, _, _ = request(
            "/api/artifacts",
            json.dumps({"target": "task", "location": "docs/er-v1.svg", "title": "覆盖尝试", "category": "规范"}),
            **headers,
        )
        self.assertEqual(status, 409)
        self.cli("global", "add", "docs/er-v1.svg", "--title", "CLI覆盖尝试", fail=True)

        node_er = self.cli("artifact", "add", "N-01", "docs/er-v1.svg")
        status, _, _ = request(
            "/api/artifacts/promote",
            json.dumps({"id": node_er, "title": "新建覆盖尝试", "category": "规范"}),
            **headers,
        )
        self.assertEqual(status, 409)
        cur = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a1)
        self.assertEqual(cur["title"], "原 ER 图")
        self.assertEqual(cur["category"], "设计")
        self.assertEqual(cur["revision"], 0)

        # P1-3: Missing local file cannot be marked synced or switched via update
        self.assertEqual(
            request("/api/artifacts/freshness", json.dumps({"id": a1, "revision": 0, "freshness": "stale", "reason": "待改"}), **headers)[0],
            200,
        )
        status, _, body = request(
            "/api/artifacts/freshness",
            json.dumps({"id": a1, "revision": 1, "freshness": "current", "location": "docs/not-found.svg"}),
            **headers,
        )
        self.assertEqual(status, 400, body)
        self.assertEqual(
            request("/api/artifacts/update", json.dumps({"id": a1, "revision": 1, "location": "docs/not-found.svg"}), **headers)[0],
            400,
        )
        # Still stale after rejected sync
        cur_after_missing = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a1)
        self.assertEqual(cur_after_missing["freshness"], "stale")
        self.assertEqual(cur_after_missing["revision"], 1)

        # P1-1: Concurrent Agent sync increments revision -> stale Web edit gets 409 Conflict instead of overwriting
        self.cli("global", "sync", a1, "--location", "docs/er-v2.svg", "--node", "N-02")
        status, _, _ = request(
            "/api/artifacts/update",
            json.dumps({"id": a1, "revision": 1, "title": "旧页面改标题"}),
            **headers,
        )
        self.assertEqual(status, 409)
        # Stale remove and stale freshness also get 409
        self.assertEqual(request("/api/artifacts/remove", json.dumps({"id": a1, "revision": 1}), **headers)[0], 409)
        self.assertEqual(
            request("/api/artifacts/freshness", json.dumps({"id": a1, "revision": 1, "freshness": "stale"}), **headers)[0],
            409,
        )

        # Fresh edit with updated revision=2 succeeds without touching location
        cur_v2 = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a1)
        self.assertEqual(cur_v2["revision"], 2)
        self.assertEqual(cur_v2["location"], "docs/er-v2.svg")
        status, _, _ = request(
            "/api/artifacts/update",
            json.dumps({"id": a1, "revision": 2, "title": "新页面改标题"}),
            **headers,
        )
        self.assertEqual(status, 200)
        cur_final = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a1)
        self.assertEqual(cur_final["title"], "新页面改标题")
        self.assertEqual(cur_final["location"], "docs/er-v2.svg")
        self.assertEqual(cur_final["revision"], 3)

    def test_pr7_review_fixes_version_stability_digest_drift_missing_add_cli_node_and_timestamp(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "a.md").write_text("# A v1\n", encoding="utf-8")
        (docs / "b.md").write_text("# B v2\n", encoding="utf-8")

        request = self.start_server()
        token = json.loads(request("/api/task")[2])["token"]
        headers = {"X-Inkloop": token}

        # Fix #3: First-time missing global file is rejected on both Web API and CLI with zero leftover rows
        self.assertEqual(
            request("/api/artifacts", json.dumps({"target": "task", "location": "docs/missing.md"}), **headers)[0],
            400,
        )
        self.cli("global", "add", "docs/missing.md", fail=True)
        self.cli("artifact", "add", "task", "docs/missing.md", fail=True)
        self.assertEqual(json.loads(request("/api/task")[2])["artifacts"], [])

        # Fix #1 (A -> B -> A): Reusing an old path assigns immutable v3 and NEVER renumbers b.md (v2)
        a_id = self.cli("global", "add", "docs/a.md", "--title", "架构说明", "--node", "N-01")
        # ./docs/a.md normalized on server must be rejected when mode="version"
        cur = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a_id)
        self.assertEqual(
            request(
                "/api/artifacts/freshness",
                json.dumps({
                    "id": a_id,
                    "revision": cur["revision"],
                    "freshness": "current",
                    "mode": "version",
                    "location": "./docs/a.md",
                }),
                **headers,
            )[0],
            400,
        )
        # Publish B (v2) via CLI WITHOUT --node (Fix #4: must NOT inherit N-01)
        self.cli("global", "sync", a_id, "--location", "docs/b.md")
        after_b = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a_id)
        self.assertIsNone(after_b["updated_by_node"])
        self.assertIsNone(after_b["revisions"][0]["node_id"])
        self.assertEqual(after_b["revisions"][1]["node_id"], "N-01")

        # Re-publish A -> becomes v3, while B stays v2 and original A stays v1
        self.cli("global", "sync", a_id, "--location", "docs/a.md", "--node", "N-02")
        after_aba = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a_id)
        self.assertEqual(
            [(r["location"], r["kind"], r["version"]) for r in after_aba["revisions"]],
            [
                ("docs/a.md", "version", 3),
                ("docs/b.md", "version", 2),
                ("docs/a.md", "version", 1),
            ],
        )

        # Fix #2: Digest drift detection (verified / modified / unverified) + missing file 404
        b_rev_id = after_aba["revisions"][1]["id"]
        meta_current = json.loads(request(f"/api/artifacts/{a_id}/meta")[2])
        self.assertIsNone(meta_current["content_status"])
        meta_clean = json.loads(request(f"/api/artifacts/{a_id}/meta?rev={b_rev_id}")[2])
        self.assertEqual(meta_clean["content_status"], "verified")
        self.assertFalse(meta_clean["content_changed"])
        (docs / "b.md").write_text("# B modified on disk\n", encoding="utf-8")
        meta_drifted = json.loads(request(f"/api/artifacts/{a_id}/meta?rev={b_rev_id}")[2])
        self.assertEqual(meta_drifted["content_status"], "modified")
        self.assertTrue(meta_drifted["content_changed"])
        (docs / "b.md").unlink()
        self.assertEqual(request(f"/api/artifacts/{a_id}/meta?rev={b_rev_id}")[0], 404)

        # Fix #1 (A -> in-place check -> B): original A stays v1, check stays check/None, new file gets v2
        (docs / "c1.md").write_text("c1", encoding="utf-8")
        (docs / "c2.md").write_text("c2", encoding="utf-8")
        c_id = self.cli("global", "add", "docs/c1.md", "--title", "规范")
        self.cli("global", "sync", c_id, "--note", "原地校对")
        self.cli("global", "sync", c_id, "--location", "docs/c2.md", "--note", "换新文件")
        c_item = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == c_id)
        self.assertEqual(
            [(r["location"], r["kind"], r["version"]) for r in c_item["revisions"]],
            [
                ("docs/c2.md", "version", 2),
                ("docs/c1.md", "check", None),
                ("docs/c1.md", "version", 1),
            ],
        )

        # Fix #5: Editing title/category/summary does NOT overwrite updated_at, while still incrementing revision
        orig_updated_at = c_item["updated_at"]
        orig_rev = c_item["revision"]
        status, _, _ = request(
            "/api/artifacts/update",
            json.dumps({"id": c_id, "revision": orig_rev, "title": "规范（仅改标题）", "summary": "补充说明"}),
            **headers,
        )
        self.assertEqual(status, 200)
        c_edited = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == c_id)
        self.assertEqual(c_edited["updated_at"], orig_updated_at)
        self.assertEqual(c_edited["revision"], orig_rev + 1)

        # Stale timestamp is also preserved across pure metadata edits
        self.cli("global", "stale", c_id, "--reason", "待同步")
        c_stale = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == c_id)
        stale_ts = c_stale["updated_at"]
        self.cli("global", "update", c_id, "--category", "规范")
        c_stale_after = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == c_id)
        self.assertEqual(c_stale_after["updated_at"], stale_ts)
        self.assertEqual(c_stale_after["revision"], c_stale["revision"] + 1)

    def test_update_location_and_v8_migrated_unverified_preview(self):
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "u1.md").write_text("u1 original", encoding="utf-8")
        (docs / "u2.md").write_text("u2 original", encoding="utf-8")
        (docs / "u3.md").write_text("u3 original", encoding="utf-8")

        # Contrast test: global add --node N-01 -> update --location u2 -> sync --location u3
        art_id = self.cli("global", "add", "docs/u1.md", "--title", "版本对照", "--node", "N-01")
        # Pure metadata edit preserves N-01
        self.cli("global", "update", art_id, "--title", "版本对照（改标题）")
        after_title = json.loads(self.cli("global", "list", "--json"))[0]
        self.assertEqual(after_title["updated_by_node"], "N-01")

        # Path change via update without --node clears updated_by_node & leaves v2 node_id empty, matching sync
        self.cli("global", "update", art_id, "--location", "docs/u2.md")
        self.cli("global", "sync", art_id, "--location", "docs/u3.md")
        after_seq = json.loads(self.cli("global", "list", "--json"))[0]
        self.assertIsNone(after_seq["updated_by_node"])
        self.assertEqual(
            [(r["location"], r["version"], r["node_id"]) for r in after_seq["revisions"]],
            [
                ("docs/u3.md", 3, None),
                ("docs/u2.md", 2, None),
                ("docs/u1.md", 1, "N-01"),
            ],
        )

        # v8 -> v9 migrated revision has empty content_sha256 -> preview reports content_status="unverified"
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA foreign_keys=OFF;
          DROP TABLE artifact_revision;
          CREATE TABLE artifact_revision (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              artifact_id INTEGER NOT NULL REFERENCES artifact(id) ON DELETE CASCADE,
              location TEXT NOT NULL,
              node_id INTEGER REFERENCES node(id),
              note TEXT NOT NULL DEFAULT '',
              created TEXT NOT NULL
          );
          INSERT INTO artifact_revision(artifact_id, location, node_id, note, created) VALUES
            (1, 'docs/u1.md', 1, 'v1', '2026-01-01'),
            (1, 'docs/u2.md', NULL, 'v2', '2026-01-02');
          PRAGMA user_version=8;
        """)
        # Overwrite u1.md on disk before opening with v9 server
        (docs / "u1.md").write_text("completely different content after v8", encoding="utf-8")

        request = self.start_server()
        snap = json.loads(request("/api/task")[2])
        revs = snap["artifacts"][0]["revisions"]
        v1_rev_id = next(r["id"] for r in revs if r["version"] == 1)
        # Ensure migration kept content_sha256 empty (never backfilled with post-edit disk content)
        stored_sha = db.execute("SELECT content_sha256 FROM artifact_revision WHERE id=?", (v1_rev_id,)).fetchone()[0]
        self.assertEqual(stored_sha, "")

        status, _, body = request(f"/api/artifacts/{art_id}/meta?rev={v1_rev_id}")
        self.assertEqual(status, 200)
        meta = json.loads(body)
        self.assertEqual(meta["content_status"], "unverified")
        self.assertFalse(meta["content_changed"])

        # HTTP /api/artifacts/update with location change respects explicit node (blank, re-selected same node, other node)
        token = snap["token"]
        headers = {"X-Inkloop": token}
        (docs / "j1.md").write_text("j1", encoding="utf-8")
        (docs / "j2.md").write_text("j2", encoding="utf-8")
        (docs / "j3.md").write_text("j3", encoding="utf-8")
        (docs / "j4.md").write_text("j4", encoding="utf-8")
        a_j = self.cli("global", "add", "docs/j1.md", "--node", "N-01")
        for idx, (loc, node_val, expected_node) in enumerate([
            ("docs/j2.md", "N-01", "N-01"),  # re-select original N-01
            ("docs/j3.md", "", None),        # explicitly unselected
            ("docs/j4.md", "N-02", "N-02"),  # select another node
        ]):
            status, _, resp = request(
                "/api/artifacts/update",
                json.dumps({"id": a_j, "revision": idx, "location": loc, "node": node_val}),
                **headers,
            )
            self.assertEqual(status, 200, resp)
            cur = next(a for a in json.loads(request("/api/task")[2])["artifacts"] if a["id"] == a_j)
            self.assertEqual(cur["updated_by_node"], expected_node)
            self.assertEqual(cur["revisions"][0]["node_id"], expected_node)
