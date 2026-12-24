"""Inkloop — one local task, its nodes, and threaded feedback."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import sys

WEB = Path(__file__).resolve().parent / "web"
STATUS = {"todo": "待开始", "active": "进行中", "done": "已完成", "blocked": "受阻", "rejected": "已否决"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
  id INTEGER PRIMARY KEY CHECK(id=1), title TEXT NOT NULL, goal TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS node (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('todo','active','done','blocked','rejected'))
);
CREATE TABLE IF NOT EXISTS comment (
  id INTEGER PRIMARY KEY, node_id INTEGER NOT NULL REFERENCES node(id),
  body TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reply (
  id INTEGER PRIMARY KEY, comment_id INTEGER NOT NULL REFERENCES comment(id),
  body TEXT NOT NULL, created TEXT NOT NULL
);
"""


def clean(value, limit=8000):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("内容不能为空")
    if len(value) > limit:
        raise ValueError(f"内容不能超过 {limit} 字")
    return value.strip()


def key(prefix, number):
    return f"{prefix}-{number:02d}"


def number(ref, prefix):
    if not isinstance(ref, str) or not ref.startswith(prefix + "-") or not ref[2:].isascii() or not ref[2:].isdigit() or len(ref) > 15:
        raise ValueError(f"编号格式应为 {prefix}-01")
    return int(ref[2:])


class Conflict(ValueError):
    """A browser is looking at an older revision."""


def migrate(db):
    if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
        return
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("PRAGMA legacy_alter_table=ON")
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version >= 2:
                return
            if version < 1:
                db.execute("ALTER TABLE comment ADD COLUMN edited TEXT")
                db.execute("ALTER TABLE comment ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE comment ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE comment ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            if version < 2:
                cols = {r[1] for r in db.execute("PRAGMA table_info(node)")}
                db.execute("DROP INDEX IF EXISTS node_stage_active")
                db.execute("ALTER TABLE node RENAME TO node_old")
                db.execute("""CREATE TABLE node (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('todo','active','done','blocked','rejected')),
                    revision INTEGER NOT NULL DEFAULT 0,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    kind TEXT NOT NULL DEFAULT 'node' CHECK(kind IN ('node','request','design','implementation')),
                    requirement_id INTEGER REFERENCES node(id),
                    bound INTEGER NOT NULL DEFAULT 1
                )""")
                rev_expr = "revision" if "revision" in cols else "0"
                del_expr = "deleted" if "deleted" in cols else "0"
                kind_expr = "kind" if "kind" in cols else "'node'"
                req_expr = "requirement_id" if "requirement_id" in cols else "NULL"
                bound_expr = "bound" if "bound" in cols else "CASE WHEN " + kind_expr + "='node' THEN 1 ELSE 0 END"
                db.execute(f"""INSERT INTO node(id,title,body,status,revision,deleted,kind,requirement_id,bound)
                               SELECT id,title,body,status,{rev_expr},{del_expr},{kind_expr},{req_expr},{bound_expr}
                               FROM node_old""")
                db.execute("DROP TABLE node_old")
                db.execute("""CREATE UNIQUE INDEX node_stage_active
                              ON node(requirement_id, kind)
                              WHERE deleted=0 AND status <> 'rejected' AND requirement_id IS NOT NULL""")
                db.execute("PRAGMA user_version=2")
    finally:
        db.execute("PRAGMA legacy_alter_table=OFF")
        db.execute("PRAGMA foreign_keys=ON")


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='comment'").fetchone():
        migrate(db)
    return db


def initialize(path, title, goal):
    title = clean(title, 160)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.executescript(SCHEMA)
        migrate(db)
        if not db.execute("INSERT OR IGNORE INTO task VALUES (1,?,?)", (title, goal.strip())).rowcount:
            raise ValueError("当前目录已有任务，请运行 inkloop show")


STAGES = {"request": "需求", "design": "设计", "implementation": "实现"}
STAGE_DEFAULTS = {"design": "设计方案", "implementation": "功能实现"}


def create_requirement(db, title, body=""):
    title = clean(title, 160)
    if not isinstance(body, str) or len(body) > 8000:
        raise ValueError("需求说明应为 8000 字以内的文本")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("INSERT INTO node(title,body,status,kind,bound) VALUES(?,?,'todo','request',0)",
                         (title, body.strip()))
        ident = row.lastrowid
        db.execute("UPDATE node SET requirement_id=? WHERE id=?", (ident, ident))
    ref = key("N", ident)
    return {"id": ref, "kind": "request", "requirement_id": ref, "bound": False}


def _chain_active_stages(db, req_id):
    return {r["kind"]: r for r in db.execute(
        "SELECT * FROM node WHERE requirement_id=? AND deleted=0 AND status <> 'rejected'", (req_id,))}


def add_stage(db, ref, kind, title=None, body="", status="todo"):
    ident = number(ref, "N")
    if kind not in STAGE_DEFAULTS:
        raise ValueError("阶段只能是 design 或 implementation")
    title = STAGE_DEFAULTS[kind] if title is None else clean(title, 160)
    if not isinstance(body, str) or len(body) > 8000:
        raise ValueError("说明应为 8000 字以内的文本")
    if status not in ("todo", "active", "done", "blocked"):
        raise ValueError("无效的节点状态")
    with db:
        db.execute("BEGIN IMMEDIATE")
        target = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (ident,)).fetchone()
        if not target:
            raise ValueError("找不到对应的节点")
        req_id = target["requirement_id"] if target["requirement_id"] is not None else target["id"]
        root = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
        if not root:
            raise ValueError("找不到对应的需求节点")
        if root["status"] == "rejected":
            raise ValueError("该需求已否决，请先重新打开")
        active = _chain_active_stages(db, req_id)
        if kind in active:
            raise ValueError(f"该需求已有进行中的{STAGES[kind]}节点")
        if kind == "implementation":
            if "design" not in active:
                raise ValueError("请先添加设计阶段")
            if not root["bound"]:
                raise ValueError("请先将需求纳入当前任务后再添加实现")
        parent = root["id"] if kind == "design" else active["design"]["id"]
        if root["requirement_id"] is None:
            db.execute("UPDATE node SET requirement_id=? WHERE id=?", (req_id, req_id))
        row = db.execute(
            "INSERT INTO node(title,body,status,kind,requirement_id,bound) VALUES(?,?,?,?,?,?)",
            (title, body.strip(), status, kind, req_id, root["bound"]))
        new_id = row.lastrowid
    return {
        "id": key("N", new_id),
        "kind": kind,
        "requirement_id": key("N", req_id),
        "parent_id": key("N", parent),
        "bound": bool(root["bound"]),
    }


def bind_requirement(db, ref, bound=True, revision=None):
    ident = number(ref, "N")
    with db:
        db.execute("BEGIN IMMEDIATE")
        target = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (ident,)).fetchone()
        if not target:
            raise ValueError("节点不存在")
        if revision is not None and revision != target["revision"]:
            raise Conflict("节点已被其他会话更新，请重新查看后再操作")
        req_id = target["requirement_id"] if target["requirement_id"] is not None else target["id"]
        root = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
        if not root:
            raise ValueError("节点不存在")
        if bound:
            if root["status"] == "rejected":
                raise ValueError("已否决的需求不能纳入当前任务")
            if root["bound"]:
                raise ValueError("该需求已在当前任务中")
            active = _chain_active_stages(db, req_id)
            if "design" not in active:
                raise ValueError("至少需要经过设计阶段，才能纳入当前任务")
        else:
            if root["kind"] == "node":
                raise ValueError("普通任务节点不支持移出任务")
            if not root["bound"]:
                raise ValueError("该需求尚未纳入当前任务")
            active = _chain_active_stages(db, req_id)
            if "implementation" in active:
                raise ValueError("已有实现节点，请先删除实现后再移出任务")
        db.execute("UPDATE node SET bound=?, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                   (1 if bound else 0, req_id, req_id))
    return {"id": key("N", req_id), "bound": bool(bound)}


def reject_node(db, ref, reason="", revision=None):
    ident = number(ref, "N")
    if not isinstance(reason, str) or len(reason) > 2000:
        raise ValueError("否决原因应为 2000 字以内的文本")
    reason = reason.strip()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (ident,)).fetchone()
        if not row:
            raise ValueError("节点不存在")
        if revision is not None and revision != row["revision"]:
            raise Conflict("节点已被其他会话更新，请重新查看后再操作")
        if row["kind"] not in ("request", "design"):
            raise ValueError("仅支持否决需求或设计节点")
        if row["status"] == "rejected":
            raise ValueError("该节点已处于否决状态")
        req_id = row["requirement_id"]
        active = _chain_active_stages(db, req_id) if req_id is not None else {}
        if row["kind"] == "design":
            if "implementation" in active:
                raise ValueError("该设计已有实现节点，请先删除实现后再否决当前设计")
            new_body = row["body"]
            if reason:
                note = f"否决原因：{reason}"
                new_body = f"{new_body}\n\n{note}" if new_body else note
            db.execute("UPDATE node SET status='rejected', body=?, revision=revision+1 WHERE id=?",
                       (new_body, row["id"]))
            root = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
            if root and root["kind"] == "request" and root["bound"]:
                db.execute("UPDATE node SET bound=0, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                           (req_id, req_id))
            return [key("N", row["id"])]
        chain_rows = db.execute(
            "SELECT * FROM node WHERE (id=? OR requirement_id=?) AND deleted=0 AND status <> 'rejected' ORDER BY id",
            (req_id, req_id)).fetchall()
        rejected_ids = []
        for item in chain_rows:
            body = item["body"]
            if item["id"] == row["id"] and reason:
                note = f"否决原因：{reason}"
                body = f"{body}\n\n{note}" if body else note
            db.execute("UPDATE node SET status='rejected', bound=0, body=?, revision=revision+1 WHERE id=?",
                       (body, item["id"]))
            rejected_ids.append(key("N", item["id"]))
        db.execute("UPDATE node SET bound=0 WHERE requirement_id=? AND deleted=0", (req_id,))
        return rejected_ids


def update_node(db, ref, fields, revision=None):
    ident = number(ref, "N")
    if not fields or set(fields) - {"title", "body", "status"}:
        raise ValueError("请指定标题、说明或状态")
    if "title" in fields:
        fields["title"] = clean(fields["title"], 160)
    if "status" in fields and fields["status"] not in tuple(STATUS):
        raise ValueError("无效的节点状态")
    if "body" in fields and not isinstance(fields["body"], str):
        raise ValueError("说明必须是文本")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (ident,)).fetchone()
        if not row:
            raise ValueError("节点不存在")
        if revision is not None and revision != row["revision"]:
            raise Conflict("节点已被其他会话更新，请复制草稿并重新打开后再编辑")
        new_status = fields.get("status")
        if new_status == "rejected" and row["status"] != "rejected":
            raise ValueError("请使用 reject 否决需求或设计节点")
        if row["status"] == "rejected" and new_status and new_status != "rejected":
            req_id = row["requirement_id"]
            if req_id is not None and row["id"] != req_id:
                root = db.execute("SELECT status FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
                if not root or root["status"] == "rejected":
                    raise ValueError("所属需求已否决，请先重新打开需求节点")
                active = _chain_active_stages(db, req_id)
                if row["kind"] in active:
                    raise ValueError(f"该需求已存在进行中的{STAGES[row['kind']]}节点")
                if row["kind"] == "implementation" and ("design" not in active or not row["bound"]):
                    raise ValueError("请先确保存在有效设计且已纳入当前任务")
        cols = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE node SET {cols}, revision=revision+1 WHERE id=?", (*fields.values(), ident))


def delete_node(db, ref, revision=None):
    ident = number(ref, "N")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id, revision, kind, status, requirement_id, bound FROM node WHERE id=? AND deleted=0",
            (ident,)).fetchone()
        if not row:
            raise ValueError("节点不存在")
        if revision is not None and revision != row["revision"]:
            raise Conflict("节点已被其他会话更新，请重新查看后再删除")
        ids = [row["id"]]
        req_id = row["requirement_id"]
        if req_id is not None:
            if row["id"] == req_id:
                for child in db.execute(
                    "SELECT id FROM node WHERE requirement_id=? AND id<>? AND deleted=0 ORDER BY id",
                    (req_id, row["id"])):
                    ids.append(child["id"])
            elif row["kind"] == "design" and row["status"] != "rejected":
                for child in db.execute(
                    "SELECT id FROM node WHERE requirement_id=? AND kind='implementation' AND deleted=0 ORDER BY id",
                    (req_id,)):
                    ids.append(child["id"])
        for item in ids:
            db.execute("UPDATE node SET deleted=1, revision=revision+1 WHERE id=?", (item,))
        if req_id is not None and row["id"] != req_id and row["kind"] == "design":
            root = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
            if root and root["kind"] == "request" and root["bound"] and "design" not in _chain_active_stages(db, req_id):
                db.execute("UPDATE node SET bound=0, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                           (req_id, req_id))
    return [key("N", item) for item in ids]


def restore_node(db, ref):
    ident = number(ref, "N")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id, kind, status, requirement_id FROM node WHERE id=? AND deleted=1",
            (ident,)).fetchone()
        if not row:
            raise ValueError("找不到已删除的节点")
        req_id = row["requirement_id"]
        new_bound = None
        if req_id is not None and row["id"] != req_id:
            root = db.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
            if not root:
                raise ValueError("请先恢复所属的需求或任务节点")
            new_bound = root["bound"]
            active = _chain_active_stages(db, req_id)
            if row["status"] != "rejected":
                if row["kind"] == "implementation" and ("design" not in active or not root["bound"]):
                    raise ValueError("请先恢复上游设计并确保需求已纳入当前任务")
                if row["kind"] in active:
                    raise ValueError(f"该需求已存在进行中的{STAGES[row['kind']]}节点")
        if new_bound is not None:
            db.execute("UPDATE node SET deleted=0, bound=?, revision=revision+1 WHERE id=?", (new_bound, ident))
        else:
            db.execute("UPDATE node SET deleted=0, revision=revision+1 WHERE id=?", (ident,))
    return key("N", ident)


def snapshot(db):
    db.execute("BEGIN")
    try:
        task = dict(db.execute("SELECT title, goal FROM task").fetchone())
        nodes, comments, chains = {}, {}, {}
        for r in db.execute(
            "SELECT id, title, body, status, revision, kind, requirement_id, bound FROM node WHERE deleted=0 ORDER BY id"
        ):
            req_id = r["requirement_id"]
            node = dict(
                id=key("N", r["id"]), title=r["title"], body=r["body"], status=r["status"],
                revision=r["revision"], comments=[], kind=r["kind"], parent_id=None,
                requirement_id=key("N", req_id) if req_id is not None else None,
                bound=bool(r["bound"]),
            )
            nodes[r["id"]] = node
            if req_id is not None:
                chains.setdefault(req_id, []).append(node)
        for req_id, group in chains.items():
            root_ref = key("N", req_id)
            active_design = next((n for n in group if n["kind"] == "design" and n["status"] != "rejected"), None)
            fallback_design = next((n for n in reversed(group) if n["kind"] == "design"), None)
            for node in group:
                if node["kind"] == "design":
                    node["parent_id"] = root_ref
                elif node["kind"] == "implementation":
                    parent_design = active_design or fallback_design
                    node["parent_id"] = parent_design["id"] if parent_design else root_ref
        for r in db.execute("""SELECT c.* FROM comment c JOIN node n ON n.id=c.node_id
                               WHERE c.deleted=0 AND n.deleted=0 ORDER BY c.id"""):
            c = dict(id=key("C", r["id"]), body=r["body"], created=r["created"], replies=[],
                     edited=r["edited"], resolved=bool(r["resolved"]), revision=r["revision"])
            comments[r["id"]] = c
            nodes[r["node_id"]]["comments"].append(c)
        for r in db.execute("""SELECT r.* FROM reply r JOIN comment c ON c.id=r.comment_id
                               JOIN node n ON n.id=c.node_id
                               WHERE c.deleted=0 AND n.deleted=0 ORDER BY r.id"""):
            comments[r["comment_id"]]["replies"].append(dict(body=r["body"], created=r["created"]))
        for c in comments.values():
            c["pending"] = not c["resolved"] and (
                not c["replies"] or (c["edited"] or "") > c["replies"][-1]["created"]
            )
        task["nodes"] = list(nodes.values())
        task["pending"] = [c["id"] for c in comments.values() if c["pending"]]
        return task
    finally:
        db.rollback()


def post(db, ref, body, reply=False):
    table, column, prefix = ("reply", "comment_id", "C") if reply else ("comment", "node_id", "N")
    ident = number(ref, prefix)
    body = clean(body)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if reply:
            row = db.execute("""UPDATE comment SET revision=revision+1
                                WHERE id=? AND deleted=0 AND resolved=0
                                  AND EXISTS (SELECT 1 FROM node WHERE id=comment.node_id AND deleted=0)""", (ident,))
            if not row.rowcount:
                raise ValueError("该评论不存在、已删除或已解决")
        elif not db.execute("SELECT 1 FROM node WHERE id=? AND deleted=0", (ident,)).fetchone():
            raise ValueError("找不到对应的节点")
        row = db.execute(f"INSERT INTO {table}({column},body,created) VALUES (?,?,?)",
                         (ident, body, datetime.now(timezone.utc).isoformat()))
        return key("R" if reply else "C", row.lastrowid)


ACTIONS = {"edit": "编辑评论", "resolve": "解决讨论", "reopen": "重新打开讨论或已否决节点",
           "delete": "移除讨论或节点", "restore": "恢复删除的讨论或节点"}


def change_comment(db, action, ref, body=None, revision=None):
    ident = number(ref, "C")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT c.*, n.deleted AS node_deleted FROM comment c JOIN node n ON n.id=c.node_id WHERE c.id=?",
            (ident,)).fetchone()
        if not row or row["node_deleted"] or bool(row["deleted"]) != (action == "restore"):
            raise ValueError("找不到对应评论")
        if revision is not None and revision != row["revision"]:
            raise Conflict("讨论已更新，请重新查看后再操作")
        if action == "edit":
            body = clean(body)
            if body == row["body"]:
                return
            db.execute("""UPDATE comment SET body=?, edited=?, resolved=0,
                          revision=revision+1 WHERE id=?""",
                       (body, datetime.now(timezone.utc).isoformat(), ident))
        elif action in ("resolve", "reopen"):
            db.execute("UPDATE comment SET resolved=?, revision=revision+1 WHERE id=?",
                       (action == "resolve", ident))
        elif action in ("delete", "restore"):
            # Keep IDs stable and allow recovery of the entire thread.
            db.execute("UPDATE comment SET deleted=?, revision=revision+1 WHERE id=?",
                       (action == "delete", ident))
        else:
            raise ValueError("未知评论操作")


def display(task):
    print(task["title"], "\n" + task["goal"])
    print("待回复:", ", ".join(task["pending"]) or "无")
    for n in task["nodes"]:
        stage = STAGES.get(n["kind"], "")
        if n["parent_id"]:
            stage += f" ← {n['parent_id']}"
        elif n["kind"] == "request" and n["bound"]:
            stage += " · 已纳入任务"
        prefix = f" {stage}" if stage else ""
        print(f"\n{n['id']}{prefix} [{STATUS[n['status']]}] {n['title']}")
        if n["body"]:
            print("  " + n["body"])
        for c in n["comments"]:
            state = "已解决" if c["resolved"] else ("待回复" if c["pending"] else "已回复")
            if c["edited"]:
                state += " · 已编辑"
            print(f"  {c['id']} [{state}] 用户评论 {c['created']}: {c['body']}")
            for r in c["replies"]:
                print(f"    AI 回复 {r['created']}: {r['body']}")


def server(path, port):
    token = secrets.token_urlsafe(24)
    assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
              "/style.css": ("style.css", "text/css")}

    class Handler(BaseHTTPRequestHandler):
        def send_data(self, data, mime="application/json", code=200):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(data)

        def local(self):
            return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

        def do_GET(self):
            if not self.local():
                return self.send_error(403)
            if self.path == "/api/task":
                with closing(connect(path)) as db:
                    return self.send_data(dict(snapshot(db), token=token))
            if self.path in assets:
                name, mime = assets[self.path]
                return self.send_data((WEB / name).read_bytes(), mime)
            self.send_error(404)

        def do_POST(self):
            if not self.local() or self.headers.get("X-Inkloop") != token:
                return self.send_error(403)
            action = self.path.rsplit("/", 1)[-1]
            if self.path not in ("/api/comments", "/api/requirements", "/api/requirements/stage",
                                  "/api/nodes/update", "/api/nodes/delete", "/api/nodes/bind",
                                  "/api/nodes/unbind", "/api/nodes/reject") and not (action in ACTIONS and self.path == "/api/comments/" + action):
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
                        result = add_stage(db, data.get("requirement"), data.get("kind"),
                                           data.get("title"), data.get("body", ""))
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
                        result = bind_requirement(db, data.get("id"), self.path.endswith("/bind"), data["revision"])
                        return self.send_data(result)
                    if self.path == "/api/nodes/reject":
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        rejected = reject_node(db, data.get("id"), data.get("reason", ""), data["revision"])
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


def main():
    p = argparse.ArgumentParser(prog="inkloop", description="Inkloop · 回笺")
    p.add_argument("--project", type=Path, default=Path.cwd(), help="项目目录，默认当前目录")
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="初始化当前任务")
    init.add_argument("title")
    init.add_argument("--goal", default="")
    add = sub.add_parser("add", help="添加任务节点")
    add.add_argument("title")
    add.add_argument("--body", default="")
    add.add_argument("--status", choices=STATUS, default="todo")
    req = sub.add_parser("requirement", help="新建独立需求节点")
    req.add_argument("title")
    req.add_argument("--body", default="")
    req.add_argument("--json", action="store_true")
    stage = sub.add_parser("stage", help="为需求或任务节点逐步添加设计或实现阶段")
    stage.add_argument("requirement", metavar="N-01")
    stage.add_argument("kind", choices=tuple(STAGE_DEFAULTS))
    stage.add_argument("--title")
    stage.add_argument("--body", default="")
    stage.add_argument("--status", choices=("todo", "active", "done", "blocked"), default="todo")
    stage.add_argument("--json", action="store_true")
    sub.add_parser("bind", help="将已有设计的需求纳入当前任务").add_argument("node", metavar="N-01")
    sub.add_parser("unbind", help="将需求移出当前任务").add_argument("node", metavar="N-01")
    rej = sub.add_parser("reject", help="否决需求或当前设计")
    rej.add_argument("node", metavar="N-01")
    rej.add_argument("--reason", default="")
    update = sub.add_parser("update", help="更新节点")
    update.add_argument("node")
    update.add_argument("--title")
    update.add_argument("--body")
    update.add_argument("--status", choices=STATUS)
    sub.add_parser("show", help="读取任务、评论和回复").add_argument("--json", action="store_true")
    for name, help_text in [("comment", "给节点写评论"), ("reply", "回复评论")]:
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("ref", metavar="N-01" if name == "comment" else "C-01")
        cmd.add_argument("body")
    for name, help_text in ACTIONS.items():
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("ref", metavar="C-01|N-01" if name in ("delete", "restore", "reopen") else "C-01")
        if name == "edit":
            cmd.add_argument("body")
    sub.add_parser("serve", help="启动本地 Web UI").add_argument("--port", type=int, default=7842)
    a = p.parse_args()
    path = a.project.resolve() / ".inkloop" / "task.db"
    try:
        if a.command == "init":
            initialize(path, a.title, a.goal)
            print("已创建任务", a.title)
            return
        if not path.is_file():
            raise ValueError("请先运行 inkloop init 任务名称")
        if a.command == "serve":
            if not 0 <= a.port <= 65535:
                raise ValueError("端口无效")
            with server(path, a.port) as http:
                print(f"Inkloop · http://127.0.0.1:{http.server_port}/", flush=True)
                http.serve_forever()
            return
        with closing(connect(path)) as db, db:
            if a.command == "show":
                task = snapshot(db)
                if a.json:
                    print(json.dumps(task, ensure_ascii=False, indent=2))
                else:
                    display(task)
            elif a.command == "add":
                row = db.execute("INSERT INTO node(title,body,status) VALUES(?,?,?)",
                                 (clean(a.title, 160), a.body.strip(), a.status))
                print(key("N", row.lastrowid))
            elif a.command == "requirement":
                result = create_requirement(db, a.title, a.body)
                print(json.dumps(result, ensure_ascii=False) if a.json else result["id"])
            elif a.command == "stage":
                result = add_stage(db, a.requirement, a.kind, a.title, a.body, a.status)
                print(json.dumps(result, ensure_ascii=False) if a.json else result["id"])
            elif a.command in ("bind", "unbind"):
                result = bind_requirement(db, a.node, a.command == "bind")
                print(result["id"])
            elif a.command == "reject":
                print(" ".join(reject_node(db, a.node, a.reason)))
            elif a.command == "update":
                fields = {k: v for k, v in vars(a).items() if k in ("title", "body", "status") and v is not None}
                update_node(db, a.node, fields)
                print(a.node)
            elif a.command == "reopen" and a.ref.startswith("N-"):
                update_node(db, a.ref, {"status": "todo"})
                print(a.ref)
            elif a.command in ("delete", "restore") and a.ref.startswith("N-"):
                if a.command == "delete":
                    print(" ".join(delete_node(db, a.ref)))
                else:
                    print(restore_node(db, a.ref))
            elif a.command in ACTIONS:
                change_comment(db, a.command, a.ref, getattr(a, "body", None))
                print(a.ref)
            else:
                print(post(db, a.ref, a.body, a.command == "reply"))
    except (ValueError, OSError, sqlite3.Error) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        pass
