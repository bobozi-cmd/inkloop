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
STATUS = {"todo": "待开始", "active": "进行中", "done": "已完成", "blocked": "受阻"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
  id INTEGER PRIMARY KEY CHECK(id=1), title TEXT NOT NULL, goal TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS node (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('todo','active','done','blocked'))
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
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            db.execute("ALTER TABLE comment ADD COLUMN edited TEXT")
            db.execute("ALTER TABLE comment ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE comment ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE comment ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
        if version < 2:
            db.execute("ALTER TABLE node ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            db.execute("""CREATE TABLE requirement (
                request INTEGER PRIMARY KEY REFERENCES node(id),
                design INTEGER NOT NULL UNIQUE REFERENCES node(id),
                implementation INTEGER NOT NULL UNIQUE REFERENCES node(id),
                CHECK(request <> design AND design <> implementation AND request <> implementation)
            )""")
            db.execute("PRAGMA user_version=2")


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


def create_requirement(db, title, body):
    title = clean(title, 160)
    if not isinstance(body, str) or len(body) > 8000:
        raise ValueError("需求说明应为 8000 字以内的文本")
    ids = []
    with db:
        for name, description in [(title, body.strip()), ("设计方案", ""), ("功能实现", "")]:
            row = db.execute("INSERT INTO node(title,body,status) VALUES(?,?,'todo')",
                             (name, description))
            ids.append(row.lastrowid)
        db.execute("INSERT INTO requirement(request,design,implementation) VALUES(?,?,?)", ids)
    return {kind: key("N", ident) for kind, ident in zip(STAGES, ids)}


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
        row = db.execute("SELECT revision FROM node WHERE id=?", (ident,)).fetchone()
        if not row:
            raise ValueError("节点不存在")
        if revision is not None and revision != row["revision"]:
            raise Conflict("节点已被其他会话更新，请复制草稿并重新打开后再编辑")
        cols = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE node SET {cols}, revision=revision+1 WHERE id=?", (*fields.values(), ident))


def snapshot(db):
    db.execute("BEGIN")
    try:
        task = dict(db.execute("SELECT title, goal FROM task").fetchone())
        nodes, comments = {}, {}
        for r in db.execute("SELECT * FROM node ORDER BY id"):
            nodes[r["id"]] = dict(r, id=key("N", r["id"]), comments=[],
                                  kind="node", parent_id=None, requirement_id=None)
        for chain in db.execute("SELECT * FROM requirement ORDER BY request"):
            parent = None
            for kind in STAGES:
                node = nodes[chain[kind]]
                node.update(kind=kind, parent_id=parent, requirement_id=key("N", chain["request"]))
                parent = node["id"]
        for r in db.execute("SELECT * FROM comment WHERE deleted=0 ORDER BY id"):
            c = dict(id=key("C", r["id"]), body=r["body"], created=r["created"], replies=[],
                     edited=r["edited"], resolved=bool(r["resolved"]), revision=r["revision"])
            comments[r["id"]] = c
            nodes[r["node_id"]]["comments"].append(c)
        for r in db.execute("SELECT r.* FROM reply r JOIN comment c ON c.id=r.comment_id WHERE c.deleted=0 ORDER BY r.id"):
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
            row = db.execute("UPDATE comment SET revision=revision+1 WHERE id=? AND deleted=0 AND resolved=0", (ident,))
            if not row.rowcount:
                raise ValueError("该评论不存在、已删除或已解决")
        elif not db.execute("SELECT 1 FROM node WHERE id=?", (ident,)).fetchone():
            raise ValueError("找不到对应的节点")
        row = db.execute(f"INSERT INTO {table}({column},body,created) VALUES (?,?,?)",
                         (ident, body, datetime.now(timezone.utc).isoformat()))
        return key("R" if reply else "C", row.lastrowid)


ACTIONS = {"edit": "编辑评论", "resolve": "解决讨论", "reopen": "重新打开讨论",
           "delete": "移除讨论", "restore": "恢复删除的讨论"}


def change_comment(db, action, ref, body=None, revision=None):
    ident = number(ref, "C")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM comment WHERE id=?", (ident,)).fetchone()
        if not row or bool(row["deleted"]) != (action == "restore"):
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
            if self.path not in ("/api/comments", "/api/requirements", "/api/nodes/update") and not (action in ACTIONS and self.path == "/api/comments/" + action):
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
                        ids = create_requirement(db, data.get("title"), data.get("body", ""))
                        return self.send_data(ids, code=201)
                    if self.path == "/api/nodes/update":
                        if type(data.get("revision")) is not int:
                            raise ValueError("缺少节点版本")
                        fields = {k: data[k] for k in ("title", "body", "status") if k in data}
                        update_node(db, data.get("id"), fields, data["revision"])
                        return self.send_data({"id": data["id"]})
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
    req = sub.add_parser("requirement", help="新建独立的需求 → 设计 → 实现")
    req.add_argument("title")
    req.add_argument("--body", default="")
    req.add_argument("--json", action="store_true")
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
        cmd.add_argument("ref", metavar="C-01")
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
                ids = create_requirement(db, a.title, a.body)
                print(json.dumps(ids) if a.json else " → ".join(f"{STAGES[k]} {v}" for k, v in ids.items()))
            elif a.command == "update":
                fields = {k: v for k, v in vars(a).items() if k in ("title", "body", "status") and v is not None}
                update_node(db, a.node, fields)
                print(a.node)
            elif a.command in ACTIONS:
                change_comment(db, a.command, a.ref, getattr(a, "body", None))
                print(a.ref)
            else:
                print(post(db, a.ref, a.body, a.command == "reply"))
    except (ValueError, OSError, sqlite3.Error) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        pass
