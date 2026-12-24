"""Local HTTP server for the Inkloop Web UI and JSON API."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3

from .db import connect
from .models import (
    ACTIONS,
    Conflict,
    add_stage,
    bind_requirement,
    change_comment,
    create_requirement,
    delete_node,
    post,
    reject_node,
    snapshot,
    update_node,
)

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/js/main.js": ("js/main.js", "text/javascript"),
    "/js/api.js": ("js/api.js", "text/javascript"),
    "/js/canvas.js": ("js/canvas.js", "text/javascript"),
    "/js/panel.js": ("js/panel.js", "text/javascript"),
    "/js/dialogs.js": ("js/dialogs.js", "text/javascript"),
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
)


def server(path, port):
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def send_data(self, data, mime="application/json", code=200):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )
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
            if self.path == "/api/task":
                with closing(connect(path)) as db:
                    return self.send_data(dict(snapshot(db), token=token))
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                return self.send_data((WEB / name).read_bytes(), mime)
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
