"""Object-oriented local HTTP server for the Inkloop Web UI and JSON API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit

from .db import Database
from .domain import ArtifactFreshness, CommentAction, InkloopError, NotFoundError, ValidationError
from .files import ArtifactFileService
from .models import TaskService

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/js/main.js": ("js/main.js", "text/javascript"),
    "/js/api.js": ("js/api.js", "text/javascript"),
    "/js/store.js": ("js/store.js", "text/javascript"),
    "/js/canvas.js": ("js/canvas.js", "text/javascript"),
    "/js/pool-view.js": ("js/pool-view.js", "text/javascript"),
    "/js/global-view.js": ("js/global-view.js", "text/javascript"),
    "/js/panel.js": ("js/panel.js", "text/javascript"),
    "/js/dialogs.js": ("js/dialogs.js", "text/javascript"),
    "/js/markdown.js": ("js/markdown.js", "text/javascript"),
    "/js/viewer.js": ("js/viewer.js", "text/javascript"),
    "/vendor/marked.esm.js": ("vendor/marked.esm.js", "text/javascript"),
    "/vendor/purify.es.mjs": ("vendor/purify.es.mjs", "text/javascript"),
}
APP_CSP = (
    "default-src 'self'; img-src 'self' blob:; frame-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _require_revision(data: dict, message: str) -> int:
    revision = data.get("revision")
    if type(revision) is not int:
        raise ValidationError(message)
    return revision


class InkloopRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler delegating routing and domain execution to InkloopServer."""

    def send_data(self, data, mime: str = "application/json", code: int = 200) -> None:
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

    def send_raw(self, data: bytes, content_type: str, csp: str, disposition=None, code: int = 200) -> None:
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

    def _is_local_host(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _read_json_body(self) -> dict:
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 65536:
            raise ValidationError("请求大小无效")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValidationError("请求无效")
        return data

    def do_GET(self) -> None:
        if not self._is_local_host():
            return self.send_error(403)
        self.server.app.dispatch_get(self)

    def do_POST(self) -> None:
        app = self.server.app
        if not self._is_local_host() or self.headers.get("X-Inkloop") != app.token:
            return self.send_error(403)
        app.dispatch_post(self)

    def log_message(self, *args) -> None:
        pass


class InkloopServer:
    """Owns the local HTTP server, CSRF token, routing table, and domain services."""

    def __init__(self, db_path, port: int = 7842, web_dir: Path = WEB):
        self.db = Database(db_path)
        self.service = TaskService(self.db)
        self.files = ArtifactFileService(self.db.project_root)
        self.port = port
        self.web_dir = Path(web_dir)
        self.token = secrets.token_urlsafe(24)
        self._post_routes = {
            "/api/artifacts": self._post_artifact_attach,
            "/api/artifacts/remove": self._post_artifact_remove,
            "/api/artifacts/update": self._post_artifact_update,
            "/api/artifacts/freshness": self._post_artifact_freshness,
            "/api/artifacts/promote": self._post_artifact_promote,
            "/api/requirements": self._post_requirement_create,
            "/api/requirements/stage": self._post_requirement_stage,
            "/api/edges/add": self._post_edge_add,
            "/api/edges/remove": self._post_edge_remove,
            "/api/nodes/update": self._post_node_update,
            "/api/nodes/delete": self._post_node_delete,
            "/api/nodes/bind": self._post_node_bind,
            "/api/nodes/unbind": self._post_node_unbind,
            "/api/nodes/reject": self._post_node_reject,
            "/api/comments": self._post_comment_create,
        }
        for action in CommentAction:
            self._post_routes[f"/api/comments/{action.value}"] = (
                lambda data, act=action.value: self._post_comment_action(act, data)
            )

    @staticmethod
    def _parse_artifact_route(route_path: str):
        parts = route_path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "artifacts" and parts[3] in ("meta", "raw"):
            return parts[2], parts[3]
        return None, None

    def dispatch_get(self, handler: InkloopRequestHandler) -> None:
        parsed = urlsplit(handler.path)
        route = parsed.path
        if route == "/api/task":
            payload = self.service.snapshot().to_dict()
            payload["token"] = self.token
            return handler.send_data(payload)
        if route in ASSETS:
            name, mime = ASSETS[route]
            return handler.send_data((self.web_dir / name).read_bytes(), mime)
        ref, action = self._parse_artifact_route(route)
        if ref:
            try:
                query = parse_qs(parsed.query)
                rev_id = None
                if "rev" in query and query["rev"][0] != "":
                    raw_rev = query["rev"][0]
                    if not raw_rev.isascii() or not raw_rev.isdigit():
                        raise ValidationError("版本号无效")
                    rev_id = int(raw_rev)
                artifact = self.service.artifacts.get(ref, revision_id=rev_id)
                if not artifact:
                    raise NotFoundError("产物不存在")
                if action == "meta":
                    return handler.send_data(self.files.inspect(artifact).to_dict())
                download = query.get("download", ["0"])[0] == "1"
                content = self.files.read(artifact, download=download)
                return handler.send_raw(content.data, content.content_type, content.csp, content.disposition)
            except InkloopError as exc:
                return handler.send_data({"error": str(exc)}, code=exc.status_code)
            except ValueError as exc:
                return handler.send_data({"error": str(exc)}, code=400)
        handler.send_error(404)

    def dispatch_post(self, handler: InkloopRequestHandler) -> None:
        endpoint = self._post_routes.get(handler.path)
        if endpoint is None:
            return handler.send_error(404)
        try:
            data = handler._read_json_body()
            payload, status_code = endpoint(data)
            handler.send_data(payload, code=status_code)
        except InkloopError as exc:
            handler.send_data({"error": str(exc)}, code=exc.status_code)
        except ValueError as exc:
            handler.send_data({"error": str(exc)}, code=400)
        except sqlite3.Error:
            handler.send_data({"error": "保存失败，请稍后重试"}, code=503)

    def _post_artifact_attach(self, data: dict):
        target = data.get("target")
        ref = self.service.artifacts.attach(
            target,
            data.get("location"),
            title=data.get("title", ""),
            category=data.get("category", ""),
            summary=data.get("summary", ""),
            node_ref=data.get("node"),
            note=data.get("note", ""),
            allow_existing=(target != "task"),
        )
        return {"id": ref}, 200

    def _post_artifact_remove(self, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        return {"id": self.service.artifacts.detach(data.get("id"), revision=rev)}, 200

    def _post_artifact_update(self, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        ref = self.service.artifacts.update(
            data.get("id"),
            title=data["title"] if "title" in data else None,
            category=data["category"] if "category" in data else None,
            summary=data["summary"] if "summary" in data else None,
            location=data["location"] if "location" in data else None,
            node_ref=data["node"] if "node" in data else None,
            note=data.get("note", ""),
            revision=rev,
        )
        return {"id": ref}, 200

    def _post_artifact_freshness(self, data: dict):
        freshness = ArtifactFreshness.parse(data.get("freshness"))
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        if freshness == ArtifactFreshness.STALE:
            ref = self.service.artifacts.mark_stale(data.get("id"), data.get("reason", ""), revision=rev)
        else:
            ref = self.service.artifacts.mark_synced(
                data.get("id"),
                location=data["location"] if "location" in data else None,
                node_ref=data["node"] if "node" in data else None,
                note=data.get("note", ""),
                revision=rev,
                mode=data.get("mode"),
            )
        return {"id": ref, "freshness": freshness.value}, 200

    def _post_artifact_promote(self, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        ref = self.service.artifacts.promote(
            data.get("id"),
            target_ref=data.get("target") or None,
            title=data.get("title", ""),
            category=data.get("category", ""),
            summary=data.get("summary", ""),
            note=data.get("note", ""),
            revision=rev,
        )
        return {"id": ref}, 200

    def _post_requirement_create(self, data: dict):
        return self.service.requirements.create_requirement(data.get("title"), data.get("body", "")), 201

    def _post_requirement_stage(self, data: dict):
        result = self.service.requirements.add_stage(
            data.get("requirement"),
            data.get("kind"),
            data.get("title"),
            data.get("body", ""),
            data.get("status", "todo"),
            parents=data.get("parents"),
        )
        return result, 201

    def _post_edge_add(self, data: dict):
        result = self.service.requirements.add_edge(
            data.get("from"),
            data.get("to"),
            data.get("relation", "flow"),
        )
        return result, 200

    def _post_edge_remove(self, data: dict):
        result = self.service.requirements.remove_edge(data.get("from"), data.get("to"))
        return result, 200

    def _post_node_update(self, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        fields = {k: data[k] for k in ("title", "body", "status") if k in data}
        self.service.update_node(data.get("id"), fields, rev)
        return {"id": data["id"]}, 200

    def _post_node_delete(self, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        expected_deleted = data["expected_deleted"] if "expected_deleted" in data else None
        if "expected_deleted" in data and expected_deleted is None:
            raise ValidationError("待删除节点范围无效")
        removed = self.service.delete_node(data.get("id"), rev, expected_deleted)
        return {"id": data["id"], "deleted": removed}, 200

    def _post_node_bind(self, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        return self.service.requirements.bind(data.get("id"), True, rev), 200

    def _post_node_unbind(self, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        return self.service.requirements.bind(data.get("id"), False, rev), 200

    def _post_node_reject(self, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        rejected = self.service.requirements.reject(data.get("id"), data.get("reason", ""), rev)
        return {"id": data["id"], "rejected": rejected}, 200

    def _post_comment_create(self, data: dict):
        return {"id": self.service.comments.post_comment(data.get("node"), data.get("body"))}, 201

    def _post_comment_action(self, action: str, data: dict):
        rev = _require_revision(data, "缺少评论版本")
        ref = data.get("id")
        self.service.comments.apply_action(action, ref, data.get("body"), rev)
        return {"id": ref}, 200

    def build_http_server(self) -> ThreadingHTTPServer:
        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), InkloopRequestHandler)
        httpd.app = self
        return httpd

    def serve_forever(self) -> None:
        with self.build_http_server() as httpd:
            print(f"Inkloop · http://127.0.0.1:{httpd.server_port}/", flush=True)
            httpd.serve_forever()


def server(path, port: int = 7842) -> ThreadingHTTPServer:
    """Compatibility factory returning a configured ThreadingHTTPServer instance."""
    return InkloopServer(path, port).build_http_server()
