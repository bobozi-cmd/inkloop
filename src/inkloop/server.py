"""Object-oriented local HTTP server for the Inkloop Web UI and JSON API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from .domain import ArtifactFreshness, CommentAction, InkloopError, NotFoundError, ValidationError
from .models import TaskService
from .projects import ProjectManager, ProjectRegistry, is_sqlite_busy, is_sqlite_corrupt_or_not_inkloop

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
    """Owns the local HTTP server, CSRF token, routing table, and multi-project manager."""

    def __init__(
        self,
        db_path=None,
        port: int = 7842,
        web_dir: Path = WEB,
        *,
        registry: Optional[ProjectRegistry] = None,
        manager: Optional[ProjectManager] = None,
    ):
        if manager is not None:
            self.projects = manager
        else:
            self.projects = ProjectManager(default_db_path=db_path, registry=registry)
        default_ctx = self.projects.get_default_context()
        self.db = default_ctx.db if default_ctx else None
        self.service = default_ctx.service if default_ctx else None
        self.files = default_ctx.files if default_ctx else None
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
                lambda service, data, act=action.value: self._post_comment_action(service, act, data)
            )

    @staticmethod
    def _parse_artifact_route(route_path: str):
        parts = route_path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "artifacts" and parts[3] in ("meta", "raw"):
            return parts[2], parts[3]
        return None, None

    @staticmethod
    def _error_payload(exc: InkloopError) -> dict:
        payload = {"error": str(exc)}
        if getattr(exc, "code", None):
            payload["code"] = exc.code
        conflicts = getattr(exc, "conflicts", None)
        if conflicts:
            payload["conflicts"] = [item.to_dict() for item in conflicts]
        return payload

    @staticmethod
    def _sqlite_error_response(exc: sqlite3.Error, *, is_write: bool = False) -> tuple:
        if is_sqlite_busy(exc):
            return {"error": "数据库正忙，请稍后重试", "code": "project_busy"}, 503
        if is_sqlite_corrupt_or_not_inkloop(exc):
            return {"error": "项目不可用：无法读取任务数据库", "code": "project_unavailable"}, 404
        msg = "保存失败，请稍后重试" if is_write else "读取任务失败，请稍后重试"
        return {"error": msg}, 503

    @staticmethod
    def _extract_project_id(query: dict, handler: InkloopRequestHandler) -> Optional[str]:
        has_query = "project" in query
        has_header = "X-Inkloop-Project" in handler.headers

        q_proj = None
        if has_query:
            q_vals = query["project"]
            if len(q_vals) != 1 or not q_vals[0].strip():
                raise ValidationError("项目标识不能为空")
            q_proj = q_vals[0].strip()

        h_proj = None
        if has_header:
            raw_h = handler.headers.get("X-Inkloop-Project")
            if raw_h is None or not raw_h.strip():
                raise ValidationError("项目标识不能为空")
            h_proj = raw_h.strip()

        if q_proj and h_proj and q_proj != h_proj:
            raise ValidationError("请求中的项目标识不一致")
        return h_proj or q_proj

    @staticmethod
    def _extract_db_id(handler: InkloopRequestHandler) -> Optional[str]:
        if "X-Inkloop-Db" not in handler.headers:
            return None
        raw = handler.headers.get("X-Inkloop-Db")
        if raw is None or not raw.strip():
            raise ValidationError("任务库标识不能为空")
        return raw.strip()

    def dispatch_get(self, handler: InkloopRequestHandler) -> None:
        parsed = urlsplit(handler.path)
        route = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)
        if route == "/api/projects":
            try:
                payload = self.projects.list_projects()
                payload["token"] = self.token
                return handler.send_data(payload)
            except InkloopError as exc:
                return handler.send_data(self._error_payload(exc), code=exc.status_code)
        if route == "/api/task":
            try:
                project_id = self._extract_project_id(query, handler)
                ctx, project_meta = self.projects.resolve(project_id)
                snap = ctx.service.snapshot()
                payload = snap.to_dict()
                project_meta = dict(project_meta)
                project_meta["db_id"] = snap.db_id
                payload["project"] = project_meta
                payload["token"] = self.token
                return handler.send_data(payload)
            except InkloopError as exc:
                return handler.send_data(self._error_payload(exc), code=exc.status_code)
            except sqlite3.Error as exc:
                payload, code = self._sqlite_error_response(exc, is_write=False)
                return handler.send_data(payload, code=code)
        if route in ASSETS:
            name, mime = ASSETS[route]
            return handler.send_data((self.web_dir / name).read_bytes(), mime)
        ref, action = self._parse_artifact_route(route)
        if ref:
            try:
                project_id = self._extract_project_id(query, handler)
                ctx, _ = self.projects.resolve(project_id)
                rev_id = None
                if "rev" in query and query["rev"][0] != "":
                    raw_rev = query["rev"][0]
                    if not raw_rev.isascii() or not raw_rev.isdigit():
                        raise ValidationError("版本号无效")
                    rev_id = int(raw_rev)
                artifact = ctx.service.artifacts.get(ref, revision_id=rev_id)
                if not artifact:
                    raise NotFoundError("产物不存在")
                if action == "meta":
                    return handler.send_data(ctx.files.inspect(artifact).to_dict())
                download = query.get("download", ["0"])[0] == "1"
                content = ctx.files.read(artifact, download=download)
                return handler.send_raw(content.data, content.content_type, content.csp, content.disposition)
            except InkloopError as exc:
                return handler.send_data(self._error_payload(exc), code=exc.status_code)
            except ValueError as exc:
                return handler.send_data({"error": str(exc)}, code=400)
            except sqlite3.Error as exc:
                payload, code = self._sqlite_error_response(exc, is_write=False)
                return handler.send_data(payload, code=code)
        handler.send_error(404)

    def dispatch_post(self, handler: InkloopRequestHandler) -> None:
        parsed = urlsplit(handler.path)
        endpoint = self._post_routes.get(parsed.path)
        if endpoint is None:
            return handler.send_error(404)
        query = parse_qs(parsed.query, keep_blank_values=True)
        try:
            project_id = self._extract_project_id(query, handler)
            expected_db_id = self._extract_db_id(handler)
            ctx, _ = self.projects.resolve(project_id)
            data = handler._read_json_body()
            with ctx.db.expect_instance(expected_db_id):
                payload, status_code = endpoint(ctx.service, data)
            handler.send_data(payload, code=status_code)
        except InkloopError as exc:
            handler.send_data(self._error_payload(exc), code=exc.status_code)
        except ValueError as exc:
            handler.send_data({"error": str(exc)}, code=400)
        except sqlite3.Error as exc:
            payload, code = self._sqlite_error_response(exc, is_write=True)
            handler.send_data(payload, code=code)

    def _post_artifact_attach(self, service: TaskService, data: dict):
        target = data.get("target")
        ref = service.artifacts.attach(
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

    def _post_artifact_remove(self, service: TaskService, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        return {"id": service.artifacts.detach(data.get("id"), revision=rev)}, 200

    def _post_artifact_update(self, service: TaskService, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        ref = service.artifacts.update(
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

    def _post_artifact_freshness(self, service: TaskService, data: dict):
        freshness = ArtifactFreshness.parse(data.get("freshness"))
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        if freshness == ArtifactFreshness.STALE:
            ref = service.artifacts.mark_stale(data.get("id"), data.get("reason", ""), revision=rev)
        else:
            ref = service.artifacts.mark_synced(
                data.get("id"),
                location=data["location"] if "location" in data else None,
                node_ref=data["node"] if "node" in data else None,
                note=data.get("note", ""),
                revision=rev,
                mode=data.get("mode"),
            )
        return {"id": ref, "freshness": freshness.value}, 200

    def _post_artifact_promote(self, service: TaskService, data: dict):
        rev = _require_revision(data, "全局信息版本无效") if "revision" in data else None
        ref = service.artifacts.promote(
            data.get("id"),
            target_ref=data.get("target") or None,
            title=data.get("title", ""),
            category=data.get("category", ""),
            summary=data.get("summary", ""),
            note=data.get("note", ""),
            revision=rev,
        )
        return {"id": ref}, 200

    def _post_requirement_create(self, service: TaskService, data: dict):
        return service.requirements.create_requirement(data.get("title"), data.get("body", "")), 201

    def _post_requirement_stage(self, service: TaskService, data: dict):
        result = service.requirements.add_stage(
            data.get("requirement"),
            data.get("kind"),
            data.get("title"),
            data.get("body", ""),
            data.get("status", "todo"),
            parents=data.get("parents"),
        )
        return result, 201

    def _post_edge_add(self, service: TaskService, data: dict):
        result = service.requirements.add_edge(
            data.get("from"),
            data.get("to"),
            data.get("relation", "flow"),
        )
        return result, 200

    def _post_edge_remove(self, service: TaskService, data: dict):
        result = service.requirements.remove_edge(data.get("from"), data.get("to"))
        return result, 200

    def _post_node_update(self, service: TaskService, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        fields = {k: data[k] for k in ("title", "body", "status") if k in data}
        service.update_node(data.get("id"), fields, rev)
        return {"id": data["id"]}, 200

    def _post_node_delete(self, service: TaskService, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        expected_deleted = data["expected_deleted"] if "expected_deleted" in data else None
        if "expected_deleted" in data and expected_deleted is None:
            raise ValidationError("待删除节点范围无效")
        removed = service.delete_node(data.get("id"), rev, expected_deleted)
        return {"id": data["id"], "deleted": removed}, 200

    def _post_node_bind(self, service: TaskService, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        return service.requirements.bind(data.get("id"), True, rev), 200

    def _post_node_unbind(self, service: TaskService, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        return service.requirements.bind(data.get("id"), False, rev), 200

    def _post_node_reject(self, service: TaskService, data: dict):
        rev = _require_revision(data, "缺少节点版本")
        rejected = service.requirements.reject(data.get("id"), data.get("reason", ""), rev)
        return {"id": data["id"], "rejected": rejected}, 200

    def _post_comment_create(self, service: TaskService, data: dict):
        return {"id": service.comments.post_comment(data.get("node"), data.get("body"))}, 201

    def _post_comment_action(self, service: TaskService, action: str, data: dict):
        rev = _require_revision(data, "缺少评论版本")
        ref = data.get("id")
        service.comments.apply_action(action, ref, data.get("body"), rev)
        return {"id": ref}, 200

    def build_http_server(self) -> ThreadingHTTPServer:
        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), InkloopRequestHandler)
        httpd.app = self
        return httpd

    def serve_forever(self) -> None:
        with self.build_http_server() as httpd:
            print(f"Inkloop · http://127.0.0.1:{httpd.server_port}/", flush=True)
            listing = self.projects.list_projects()
            items = listing.get("projects", [])
            default_id = listing.get("default_project_id")
            default_item = next((p for p in items if p["id"] == default_id), None)
            if default_item:
                print(
                    f"默认项目：{default_item['display_name']} ({default_item['short_path']}) · 共 {len(items)} 个项目",
                    flush=True,
                )
            if listing.get("registry_error"):
                print(
                    f"警告：{listing['registry_error']}（已保留可用项目，不影响当前项目读写）",
                    flush=True,
                )
            httpd.serve_forever()


def server(path=None, port: int = 7842, *, registry: Optional[ProjectRegistry] = None) -> ThreadingHTTPServer:
    """Compatibility factory returning a configured ThreadingHTTPServer instance."""
    return InkloopServer(path, port, registry=registry).build_http_server()
