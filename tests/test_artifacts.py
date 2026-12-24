import http.client
import json
from pathlib import Path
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
        self.assertEqual(data["artifacts"], [{"id": "A-01", "location": "docs/design.md"}])
        self.assertEqual(data["nodes"][0]["artifacts"], [{"id": "A-02", "location": "https://example.com/report"}])
        self.assertIn("产物 A-01 docs/design.md", self.cli("show"))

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
