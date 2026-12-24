"""Command-line interface and text display for Inkloop."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .db import connect, initialize
from .models import (
    ACTIONS,
    STAGE_DEFAULTS,
    STAGES,
    STATUS,
    add_stage,
    attach,
    bind_requirement,
    change_comment,
    clean,
    create_requirement,
    delete_node,
    detach,
    key,
    post,
    reject_node,
    restore_node,
    snapshot,
    update_node,
)
from .server import server


def display_artifacts(owner):
    for item in owner.get("artifacts", []):
        print("  产物", item["id"], item["location"])


def display(task):
    print(task["title"], "\n" + task["goal"])
    print("待回复:", ", ".join(task["pending"]) or "无")
    display_artifacts(task)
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
        display_artifacts(n)
        for c in n["comments"]:
            state = "已解决" if c["resolved"] else ("待回复" if c["pending"] else "已回复")
            if c["edited"]:
                state += " · 已编辑"
            print(f"  {c['id']} [{state}] 用户评论 {c['created']}: {c['body']}")
            for r in c["replies"]:
                print(f"    AI 回复 {r['created']}: {r['body']}")


def build_parser():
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
    artifacts = sub.add_parser("artifact", help="关联或移除任务、节点的产物").add_subparsers(
        dest="action", required=True
    )
    link = artifacts.add_parser("add", help="关联文件路径或网址")
    link.add_argument("target", metavar="task|N-01")
    link.add_argument("location", help="项目相对路径或 HTTP(S) 链接")
    artifacts.add_parser("remove", help="仅解除关联").add_argument("ref", metavar="A-01")
    return p


def main():
    p = build_parser()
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
            elif a.command == "artifact":
                print(attach(db, a.target, a.location) if a.action == "add" else detach(db, a.ref))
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
