"""Local HTTP server for the Inkloop Web UI and JSON API."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3

from .db import connect
from .files import FilePreviewError, inspect_artifact, read_artifact_content
from .models import (
    ACTIONS,
    Conflict,
    add_stage,
    attach,
    bind_requirement,
    change_comment,
    create_requirement,
    delete_node,
    detach,
    get_artifact,
    post,
    reject_node,
    snapshot,
    update_node,
)
from urllib.parse import parse_qs, urlsplit

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/js/main.js": ("js/main.js", "text/javascript"),
    "/js/api.js": ("js/api.js", "text/javascript"),
    "/js/canvas.js": ("js/canvas.js", "text/javascript"),
    "/js/panel.js": ("js/panel.js", "text/javascript"),
    "/js/dialogs.js": ("js/dialogs.js", "text/javascript"),
    "/js/markdown.js": ("js/markdown.js", "text/javascript"),
    "/js/viewer.js": ("js/viewer.js", "text/javascript"),
    "/vendor/marked.esm.js": ("vendor/marked.esm.js", "text/javascript"),
    "/vendor/purify.es.mjs": ("vendor/purify.es.mjs", "text/javascript"),
}
POST_ROUTES = (
    "/api/comments",
    "/api/requirements",
    "/api/requirements/stage",
    "/api/nodes/update",
    "/api/nodes/delete",
    "/api/nodes/bind",
    "/api/nodes/unbind",
    "/api/nodes/reject",
    "/api/artifacts",
    "/api/artifacts/remove",
)
APP_CSP = (
    "default-src 'self'; img-src 'self' blob:; frame-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _artifact_route(route_path):
    parts = route_path.strip("/").split("/")
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "artifacts" and parts[3] in ("meta", "raw"):
        return parts[2], parts[3]
    return None, None


def server(path, port):
    token = secrets.token_urlsafe(24)
    project_root = Path(path).resolve().parent.parent

    class Handler(BaseHTTPRequestHandler):
        def send_data(self, data, mime="application/json", code=200):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", APP_CSP)
            self.end_headers()
            self.wfile.write(data)

        def send_raw(self, data, content_type, csp, disposition=None, code=200):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", csp)
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            self.wfile.write(data)

        def local(self):
            return self.headers.get("Host") in (
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            )

        def do_GET(self):
            if not self.local():
                return self.send_error(403)
            parsed = urlsplit(self.path)
            route = parsed.path
            if route == "/api/task":
                with closing(connect(path)) as db:
                    return self.send_data(dict(snapshot(db), token=token))
            if route in ASSETS:
                name, mime = ASSETS[route]
                return self.send_data((WEB / name).read_bytes(), mime)
            ref, action = _artifact_route(route)
            if ref:
                try:
                    with closing(connect(path)) as db:
                        artifact = get_artifact(db, ref)
                    if not artifact:
                        return self.send_data({"error": "产物不存在"}, code=404)
                    if action == "meta":
                        return self.send_data(inspect_artifact(project_root, artifact))
                    query = parse_qs(parsed.query)
                    download = query.get("download", ["0"])[0] == "1"
                    data, content_type, csp, disposition = read_artifact_content(
                        project_root, artifact, download=download
                    )
                    return self.send_raw(data, content_type, csp, disposition)
                except FilePreviewError as exc:
                    return self.send_data({"error": str(exc)}, code=exc.status_code)
                except ValueError as exc:
                    return self.send_data({"error": str(exc)}, code=400)
            self.send_error(404)

        def do_POST(self):
            if not self.local() or self.headers.get("X-Inkloop") != token:
                return self.send_error(403)
            action = self.path.rsplit("/", 1)[-1]
            if self.path not in POST_ROUTES and not (
                action in ACTIONS and self.path == "/api/comments/" + action
            ):
                return self.send_error(404)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError("请求大小无效")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("请求无效")
                with closing(connect(path)) as db:
                    if self.path == "/api/artifacts":
                        ref = attach(db, data.get("target"), data.get("location"))
                        return self.send_data({"id": ref})
                    if self.path == "/api/artifacts/remove":
                        return self.send_data({"id": detach(db, data.get("id"))})
                    if self.path == "/api/requirements":
                        result = create_requirement(db, data.get("title"), data.get("body", ""))
                        return self.send_data(result, code=201)
                    if self.path == "/api/requirements/stage":
                        result = add_stage(
                            db,
                            data.get("requirement"),
                            data.get("kind"),
                            data.get("title"),
                            data.get("body", ""),
                        )
                        return self.send_data(result, code=201)
                    if self.path == "/api/nodes/update":
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        fields = {k: data[k] for k in ("title", "body", "status") if k in data}
                        update_node(db, data.get("id"), fields, data["revision"])
                        return self.send_data({"id": data["id"]})
                    if self.path == "/api/nodes/delete":
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        removed = delete_node(db, data.get("id"), data["revision"])
                        return self.send_data({"id": data["id"], "deleted": removed})
                    if self.path in ("/api/nodes/bind", "/api/nodes/unbind"):
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        result = bind_requirement(
                            db, data.get("id"), self.path.endswith("/bind"), data["revision"]
                        )
                        return self.send_data(result)
                    if self.path == "/api/nodes/reject":
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        rejected = reject_node(
                            db, data.get("id"), data.get("reason", ""), data["revision"]
                        )
                        return self.send_data({"id": data["id"], "rejected": rejected})
                    if action == "comments":
                        ref = post(db, data.get("node"), data.get("body"))
                    else:
                        ref = data.get("id")
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少评论版本")
                        change_comment(db, action, ref, data.get("body"), data["revision"])
                self.send_data({"id": ref}, code=201 if action == "comments" else 200)
            except Conflict as exc:
                self.send_data({"error": str(exc)}, code=409)
            except ValueError as exc:
                self.send_data({"error": str(exc)}, code=400)
            except sqlite3.Error:
                self.send_data({"error": "保存失败，请稍后重试"}, code=503)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
