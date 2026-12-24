"""Domain operations for tasks, nodes, requirement stages, artifacts, and discussions."""
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

STATUS = {"todo": "待开始", "active": "进行中", "done": "已完成", "blocked": "受阻", "rejected": "已否决"}
STAGES = {"request": "需求", "design": "设计", "implementation": "实现"}
STAGE_DEFAULTS = {"design": "设计方案", "implementation": "功能实现"}
ACTIONS = {
    "edit": "编辑评论",
    "resolve": "解决讨论",
    "reopen": "重新打开讨论或已否决节点",
    "delete": "移除讨论或节点",
    "restore": "恢复删除的讨论或节点",
}


class Conflict(ValueError):
    """A browser is looking at an older revision."""


def clean(value, limit=8000):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("内容不能为空")
    if len(value) > limit:
        raise ValueError(f"内容不能超过 {limit} 字")
    return value.strip()


def key(prefix, num):
    return f"{prefix}-{num:02d}"


def number(ref, prefix):
    if (not isinstance(ref, str) or not ref.startswith(prefix + "-")
            or not ref[2:].isascii() or not ref[2:].isdigit() or len(ref) > 15):
        raise ValueError(f"编号格式应为 {prefix}-01")
    return int(ref[2:])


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
        if kind == "implementation" and status == "done" and root["status"] not in ("done", "rejected"):
            db.execute("UPDATE node SET status='done', revision=revision+1 WHERE id=?", (req_id,))
        elif root["status"] == "todo":
            db.execute("UPDATE node SET status='active', revision=revision+1 WHERE id=?", (req_id,))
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
        if bound:
            if root["status"] == "todo":
                db.execute("UPDATE node SET status='active' WHERE id=?", (req_id,))
            if active["design"]["status"] != "done":
                db.execute("UPDATE node SET status='done' WHERE id=?", (active["design"]["id"],))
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
        if row["kind"] == "implementation" and row["requirement_id"] is not None:
            if new_status == "done":
                db.execute(
                    "UPDATE node SET status='done', revision=revision+1 WHERE id=? AND deleted=0 AND status NOT IN ('done','rejected')",
                    (row["requirement_id"],),
                )
            elif new_status == "active":
                db.execute(
                    "UPDATE node SET status='active', revision=revision+1 WHERE id=? AND deleted=0 AND status='todo'",
                    (row["requirement_id"],),
                )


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


def attach(db, target, location):
    node = None if target == "task" else number(target, "N")
    location = clean(location, 2048)
    if any(ord(c) < 32 for c in location) or "\\" in location:
        raise ValueError("请使用项目相对路径或 HTTP(S) 链接")
    url = urlsplit(location)
    if url.scheme:
        if url.scheme not in ("http", "https") or not url.hostname or any(c.isspace() for c in location):
            raise ValueError("只支持 HTTP(S) 链接")
    else:
        path = Path(location)
        if not path.parts or path.is_absolute() or ".." in path.parts:
            raise ValueError("请使用项目内的相对路径")
        location = path.as_posix()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if node is not None and not db.execute("SELECT 1 FROM node WHERE id=? AND deleted=0", (node,)).fetchone():
            raise ValueError("节点不存在")
        row = db.execute("SELECT id FROM artifact WHERE node_id IS ? AND location=?", (node, location)).fetchone()
        if row:
            return key("A", row[0])
        result = db.execute("INSERT INTO artifact(node_id,location) VALUES(?,?)", (node, location))
        return key("A", result.lastrowid)


def detach(db, ref):
    with db:
        if not db.execute("DELETE FROM artifact WHERE id=?", (number(ref, "A"),)).rowcount:
            raise ValueError("关联不存在")
    return ref


def get_artifact(db, ref):
    ident = number(ref, "A")
    row = db.execute(
        """SELECT a.id, a.node_id, a.location
           FROM artifact a
           LEFT JOIN node n ON n.id = a.node_id
           WHERE a.id=? AND (a.node_id IS NULL OR n.deleted=0)""",
        (ident,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": key("A", row["id"]),
        "node_id": key("N", row["node_id"]) if row["node_id"] is not None else None,
        "location": row["location"],
    }


def snapshot(db):
    db.execute("BEGIN")
    try:
        task = dict(db.execute("SELECT title, goal FROM task").fetchone())
        task["artifacts"] = []
        nodes, comments, chains = {}, {}, {}
        for r in db.execute(
            "SELECT id, title, body, status, revision, kind, requirement_id, bound FROM node WHERE deleted=0 ORDER BY id"
        ):
            req_id = r["requirement_id"]
            node = dict(
                id=key("N", r["id"]), title=r["title"], body=r["body"], status=r["status"],
                revision=r["revision"], comments=[], artifacts=[], kind=r["kind"], parent_id=None,
                requirement_id=key("N", req_id) if req_id is not None else None,
                bound=bool(r["bound"]),
            )
            nodes[r["id"]] = node
            if req_id is not None:
                chains.setdefault(req_id, []).append(node)
        for row in db.execute("SELECT id, node_id, location FROM artifact ORDER BY id"):
            if row["node_id"] is not None and row["node_id"] not in nodes:
                continue
            owner = task if row["node_id"] is None else nodes[row["node_id"]]
            owner["artifacts"].append(dict(id=key("A", row["id"]), location=row["location"]))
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
