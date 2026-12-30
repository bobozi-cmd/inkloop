"""Object-oriented domain services for tasks, requirements, comments, and artifacts."""
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from .db import Database
from .domain import (
    Artifact,
    ArtifactCategory,
    ArtifactFreshness,
    ArtifactRevision,
    Comment,
    CommentAction,
    ConflictError,
    EdgeRelation,
    EntityRef,
    Node,
    NodeEdge,
    NodeKind,
    NodeStatus,
    NotFoundError,
    Reply,
    TaskSnapshot,
    ValidationError,
    clean_text,
)
from .files import ArtifactFileService


def _active_stage_rows(conn, req_id: int) -> dict:
    by_kind = {}
    for row in conn.execute(
        "SELECT * FROM node WHERE requirement_id=? AND deleted=0 AND status <> 'rejected' ORDER BY id",
        (req_id,),
    ):
        by_kind.setdefault(row["kind"], []).append(row)
    return by_kind


def _has_dag_path(conn, start_id: int, target_id: int) -> bool:
    if start_id == target_id:
        return True
    adj = {}
    for row in conn.execute(
        """SELECT e.from_id, e.to_id FROM node_edge e
           JOIN node f ON f.id=e.from_id
           JOIN node t ON t.id=e.to_id
           WHERE f.deleted=0 AND t.deleted=0"""
    ):
        adj.setdefault(row["from_id"], []).append(row["to_id"])
    seen = {start_id}
    queue = deque([start_id])
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt == target_id:
                return True
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return False


def _exclusive_req_descendants(conn, initial_ids: list, req_id: int) -> list:
    req_rows = conn.execute(
        "SELECT id FROM node WHERE requirement_id=? AND deleted=0 ORDER BY id",
        (req_id,),
    ).fetchall()
    req_ids = {r["id"] for r in req_rows}
    incoming = {}
    for row in conn.execute(
        """SELECT e.from_id, e.to_id FROM node_edge e
           JOIN node f ON f.id=e.from_id
           JOIN node t ON t.id=e.to_id
           WHERE f.deleted=0 AND t.deleted=0"""
    ):
        if row["to_id"] in req_ids:
            incoming.setdefault(row["to_id"], set()).add(row["from_id"])

    deleted = set(initial_ids)
    changed = True
    while changed:
        changed = False
        for nid in sorted(req_ids):
            if nid in deleted or nid == req_id:
                continue
            parents = incoming.get(nid)
            if parents and parents.issubset(deleted):
                deleted.add(nid)
                changed = True
    return sorted(deleted)


class RequirementWorkflow:
    """Encapsulates the request -> design -> bind -> implementation lifecycle invariants."""

    def __init__(self, db: Database):
        self.db = db

    def create_requirement(self, title: str, body: str = "") -> dict:
        title = clean_text(title, 160)
        if not isinstance(body, str) or len(body) > 8000:
            raise ValidationError("需求说明应为 8000 字以内的文本")
        with self.db.transaction() as conn:
            row = conn.execute(
                "INSERT INTO node(title,body,status,kind,bound) VALUES(?,?,'todo','request',0)",
                (title, body.strip()),
            )
            ident = row.lastrowid
            conn.execute("UPDATE node SET requirement_id=? WHERE id=?", (ident, ident))
        ref = EntityRef("N", ident).format()
        return {"id": ref, "kind": NodeKind.REQUEST.value, "requirement_id": ref, "bound": False}

    def add_edge(self, from_ref: str, to_ref: str, relation: str = EdgeRelation.FLOW.value) -> dict:
        src = EntityRef.parse(from_ref, "N")
        dst = EntityRef.parse(to_ref, "N")
        rel = EdgeRelation.parse(relation)
        if src.number == dst.number:
            raise ValidationError("不能将节点连接到自身")
        with self.db.transaction() as conn:
            src_row = conn.execute("SELECT id FROM node WHERE id=? AND deleted=0", (src.number,)).fetchone()
            dst_row = conn.execute("SELECT id FROM node WHERE id=? AND deleted=0", (dst.number,)).fetchone()
            if not src_row or not dst_row:
                raise NotFoundError("找不到对应的节点")
            if _has_dag_path(conn, dst.number, src.number):
                raise ValidationError("不能添加循环依赖边")
            conn.execute(
                """INSERT INTO node_edge(from_id, to_id, relation) VALUES(?,?,?)
                   ON CONFLICT(from_id, to_id) DO UPDATE SET relation=excluded.relation""",
                (src.number, dst.number, rel.value),
            )
            conn.execute("UPDATE node SET revision=revision+1 WHERE id=?", (dst.number,))
        return {"from": src.format(), "to": dst.format(), "relation": rel.value}

    def remove_edge(self, from_ref: str, to_ref: str) -> dict:
        src = EntityRef.parse(from_ref, "N")
        dst = EntityRef.parse(to_ref, "N")
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM node_edge WHERE from_id=? AND to_id=?",
                (src.number, dst.number),
            )
            if not cur.rowcount:
                raise NotFoundError("边不存在")
            conn.execute("UPDATE node SET revision=revision+1 WHERE id=? AND deleted=0", (dst.number,))
        return {"from": src.format(), "to": dst.format()}

    def add_stage(
        self,
        ref: str,
        kind: str,
        title: Optional[str] = None,
        body: str = "",
        status: str = NodeStatus.TODO.value,
        parents: Optional[list] = None,
    ) -> dict:
        node_ref = EntityRef.parse(ref, "N")
        stage_kind = NodeKind.parse_stage(kind)
        title_clean = stage_kind.default_title if title is None else clean_text(title, 160)
        if not isinstance(body, str) or len(body) > 8000:
            raise ValidationError("说明应为 8000 字以内的文本")
        if status not in NodeStatus.stage_choices():
            raise ValidationError("无效的节点状态")
        parsed_parents = [EntityRef.parse(p, "N").number for p in (parents or [])]
        with self.db.transaction() as conn:
            target = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (node_ref.number,)).fetchone()
            if not target:
                raise NotFoundError("找不到对应的节点")
            req_id = target["requirement_id"] if target["requirement_id"] is not None else target["id"]
            root = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
            if not root:
                raise NotFoundError("找不到对应的需求节点")
            if root["status"] == NodeStatus.REJECTED.value:
                raise ValidationError("该需求已否决，请先重新打开")
            active_by_kind = _active_stage_rows(conn, req_id)
            active_designs = active_by_kind.get(NodeKind.DESIGN.value, [])
            if stage_kind == NodeKind.IMPLEMENTATION:
                if not active_designs:
                    raise ValidationError("请先添加设计阶段")
                if not root["bound"]:
                    raise ValidationError("请先将需求纳入当前任务后再添加实现")

            if parsed_parents:
                parent_ids = []
                for pid in parsed_parents:
                    if pid not in parent_ids:
                        parent_ids.append(pid)
                parent_rows = {}
                for pid in parent_ids:
                    prow = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (pid,)).fetchone()
                    if not prow:
                        raise NotFoundError(f"找不到父节点 {EntityRef('N', pid).format()}")
                    if prow["status"] == NodeStatus.REJECTED.value:
                        raise ValidationError(f"父节点 {EntityRef('N', pid).format()} 已否决，不能作为上游")
                    parent_rows[pid] = prow
            else:
                if stage_kind == NodeKind.DESIGN:
                    default_pid = (
                        target["id"]
                        if target["status"] != NodeStatus.REJECTED.value
                        and target["kind"] in (NodeKind.NODE.value, NodeKind.REQUEST.value, NodeKind.DESIGN.value)
                        else root["id"]
                    )
                    parent_ids = [default_pid]
                else:
                    if (
                        target["status"] != NodeStatus.REJECTED.value
                        and target["kind"] in (NodeKind.DESIGN.value, NodeKind.IMPLEMENTATION.value)
                    ):
                        parent_ids = [target["id"]]
                    else:
                        parent_ids = [active_designs[-1]["id"]]
                parent_rows = {
                    pid: conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (pid,)).fetchone()
                    for pid in parent_ids
                }

            if root["requirement_id"] is None:
                conn.execute("UPDATE node SET requirement_id=? WHERE id=?", (req_id, req_id))
            row = conn.execute(
                "INSERT INTO node(title,body,status,kind,requirement_id,bound) VALUES(?,?,?,?,?,?)",
                (title_clean, body.strip(), status, stage_kind.value, req_id, root["bound"]),
            )
            new_id = row.lastrowid
            ordered_parents = []
            for pid in parent_ids:
                prow = parent_rows[pid]
                same_req = prow["id"] == req_id or prow["requirement_id"] == req_id
                rel = EdgeRelation.FLOW.value if same_req else EdgeRelation.DEPENDS.value
                conn.execute(
                    "INSERT OR IGNORE INTO node_edge(from_id, to_id, relation) VALUES(?,?,?)",
                    (pid, new_id, rel),
                )
                ordered_parents.append((0 if rel == EdgeRelation.FLOW.value else 1, pid))
            ordered_parents.sort()

            if root["status"] == NodeStatus.TODO.value:
                conn.execute("UPDATE node SET status='active', revision=revision+1 WHERE id=?", (req_id,))

        parent_refs = [EntityRef("N", pid).format() for _, pid in ordered_parents]
        return {
            "id": EntityRef("N", new_id).format(),
            "kind": stage_kind.value,
            "requirement_id": EntityRef("N", req_id).format(),
            "parent_id": parent_refs[0] if parent_refs else None,
            "parents": parent_refs,
            "bound": bool(root["bound"]),
        }

    def bind(self, ref: str, bound: bool = True, revision: Optional[int] = None) -> dict:
        node_ref = EntityRef.parse(ref, "N")
        with self.db.transaction() as conn:
            target = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (node_ref.number,)).fetchone()
            if not target:
                raise NotFoundError("节点不存在")
            if revision is not None and revision != target["revision"]:
                raise ConflictError("节点已被其他会话更新，请重新查看后再操作")
            req_id = target["requirement_id"] if target["requirement_id"] is not None else target["id"]
            root = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
            if not root:
                raise NotFoundError("节点不存在")
            active_by_kind = _active_stage_rows(conn, req_id)
            active_designs = active_by_kind.get(NodeKind.DESIGN.value, [])
            active_impls = active_by_kind.get(NodeKind.IMPLEMENTATION.value, [])
            if bound:
                if root["status"] == NodeStatus.REJECTED.value:
                    raise ValidationError("已否决的需求不能纳入当前任务")
                if root["bound"]:
                    raise ValidationError("该需求已在当前任务中")
                if not active_designs:
                    raise ValidationError("至少需要经过设计阶段，才能纳入当前任务")
            else:
                if root["kind"] == NodeKind.NODE.value:
                    raise ValidationError("普通任务节点不支持移出任务")
                if not root["bound"]:
                    raise ValidationError("该需求尚未纳入当前任务")
                if active_impls:
                    raise ValidationError("已有实现节点，请先删除实现后再移出任务")
            conn.execute(
                "UPDATE node SET bound=?, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                (1 if bound else 0, req_id, req_id),
            )
            if bound:
                if root["status"] == NodeStatus.TODO.value:
                    conn.execute("UPDATE node SET status='active' WHERE id=?", (req_id,))
                for design in active_designs:
                    if design["status"] != NodeStatus.DONE.value:
                        conn.execute("UPDATE node SET status='done' WHERE id=?", (design["id"],))
        return {"id": EntityRef("N", req_id).format(), "bound": bool(bound)}

    def reject(self, ref: str, reason: str = "", revision: Optional[int] = None) -> list:
        node_ref = EntityRef.parse(ref, "N")
        if not isinstance(reason, str) or len(reason) > 2000:
            raise ValidationError("否决原因应为 2000 字以内的文本")
        reason = reason.strip()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (node_ref.number,)).fetchone()
            if not row:
                raise NotFoundError("节点不存在")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("节点已被其他会话更新，请重新查看后再操作")
            if row["kind"] not in (NodeKind.REQUEST.value, NodeKind.DESIGN.value, NodeKind.IMPLEMENTATION.value):
                raise ValidationError("仅支持否决需求、设计或实现分支节点")
            if row["status"] == NodeStatus.REJECTED.value:
                raise ValidationError("该节点已处于否决状态")
            req_id = row["requirement_id"]
            if row["kind"] in (NodeKind.DESIGN.value, NodeKind.IMPLEMENTATION.value):
                # Block only if this branch has an active child in the same requirement that depends exclusively on it.
                active_children = conn.execute(
                    """SELECT t.id FROM node_edge e
                       JOIN node t ON t.id=e.to_id
                       WHERE e.from_id=? AND t.deleted=0 AND t.status <> 'rejected' AND t.requirement_id=?""",
                    (row["id"], req_id),
                ).fetchall()
                for child in active_children:
                    other_parents = conn.execute(
                        """SELECT 1 FROM node_edge e
                           JOIN node f ON f.id=e.from_id
                           WHERE e.to_id=? AND e.from_id<>? AND f.deleted=0 AND f.status <> 'rejected'""",
                        (child["id"], row["id"]),
                    ).fetchone()
                    if not other_parents:
                        raise ValidationError("该分支仍有依赖它的下游活跃节点，请先处理下游节点")
                new_body = row["body"]
                if reason:
                    note = f"否决原因：{reason}"
                    new_body = f"{new_body}\n\n{note}" if new_body else note
                conn.execute(
                    "UPDATE node SET status='rejected', body=?, revision=revision+1 WHERE id=?",
                    (new_body, row["id"]),
                )
                if row["kind"] == NodeKind.DESIGN.value and req_id is not None:
                    active_after = _active_stage_rows(conn, req_id)
                    root = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
                    if (
                        root
                        and root["kind"] == NodeKind.REQUEST.value
                        and root["bound"]
                        and not active_after.get(NodeKind.DESIGN.value)
                        and not active_after.get(NodeKind.IMPLEMENTATION.value)
                    ):
                        conn.execute(
                            "UPDATE node SET bound=0, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                            (req_id, req_id),
                        )
                return [EntityRef("N", row["id"]).format()]
            chain_rows = conn.execute(
                "SELECT * FROM node WHERE (id=? OR requirement_id=?) AND deleted=0 AND status <> 'rejected' ORDER BY id",
                (req_id, req_id),
            ).fetchall()
            rejected_ids = []
            for item in chain_rows:
                body = item["body"]
                if item["id"] == row["id"] and reason:
                    note = f"否决原因：{reason}"
                    body = f"{body}\n\n{note}" if body else note
                conn.execute(
                    "UPDATE node SET status='rejected', bound=0, body=?, revision=revision+1 WHERE id=?",
                    (body, item["id"]),
                )
                rejected_ids.append(EntityRef("N", item["id"]).format())
            conn.execute("UPDATE node SET bound=0 WHERE requirement_id=? AND deleted=0", (req_id,))
            return rejected_ids


class CommentService:
    """Manages comment threads, AI replies, and state mutations."""

    def __init__(self, db: Database):
        self.db = db

    def post_comment(self, node_ref: str, body: str) -> str:
        return self._post(node_ref, body, is_reply=False)

    def post_reply(self, comment_ref: str, body: str) -> str:
        return self._post(comment_ref, body, is_reply=True)

    def _post(self, ref: str, body: str, is_reply: bool) -> str:
        table, column, prefix = ("reply", "comment_id", "C") if is_reply else ("comment", "node_id", "N")
        parsed = EntityRef.parse(ref, prefix)
        cleaned = clean_text(body)
        with self.db.transaction() as conn:
            if is_reply:
                updated = conn.execute(
                    """UPDATE comment SET revision=revision+1
                       WHERE id=? AND deleted=0 AND resolved=0
                         AND EXISTS (SELECT 1 FROM node WHERE id=comment.node_id AND deleted=0)""",
                    (parsed.number,),
                )
                if not updated.rowcount:
                    raise ValidationError("该评论不存在、已删除或已解决")
            elif not conn.execute("SELECT 1 FROM node WHERE id=? AND deleted=0", (parsed.number,)).fetchone():
                raise NotFoundError("找不到对应的节点")
            row = conn.execute(
                f"INSERT INTO {table}({column},body,created) VALUES (?,?,?)",
                (parsed.number, cleaned, datetime.now(timezone.utc).isoformat()),
            )
            return EntityRef("R" if is_reply else "C", row.lastrowid).format()

    def apply_action(
        self,
        action: str,
        ref: str,
        body: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> None:
        parsed_action = CommentAction.parse(action)
        comment_ref = EntityRef.parse(ref, "C")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT c.*, n.deleted AS node_deleted FROM comment c JOIN node n ON n.id=c.node_id WHERE c.id=?",
                (comment_ref.number,),
            ).fetchone()
            if not row or row["node_deleted"] or bool(row["deleted"]) != (parsed_action == CommentAction.RESTORE):
                raise NotFoundError("找不到对应评论")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("讨论已更新，请重新查看后再操作")
            if parsed_action == CommentAction.EDIT:
                cleaned = clean_text(body)
                if cleaned == row["body"]:
                    return
                conn.execute(
                    """UPDATE comment SET body=?, edited=?, resolved=0,
                       revision=revision+1 WHERE id=?""",
                    (cleaned, datetime.now(timezone.utc).isoformat(), comment_ref.number),
                )
            elif parsed_action in (CommentAction.RESOLVE, CommentAction.REOPEN):
                conn.execute(
                    "UPDATE comment SET resolved=?, revision=revision+1 WHERE id=?",
                    (parsed_action == CommentAction.RESOLVE, comment_ref.number),
                )
            elif parsed_action in (CommentAction.DELETE, CommentAction.RESTORE):
                conn.execute(
                    "UPDATE comment SET deleted=?, revision=revision+1 WHERE id=?",
                    (parsed_action == CommentAction.DELETE, comment_ref.number),
                )


class ArtifactService:
    """Manages task-level global living artifacts, evolution history, and node attachments."""

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _clean_optional(value, limit: int, label: str) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValidationError(f"{label}必须是文本")
        text = value.strip()
        if len(text) > limit:
            raise ValidationError(f"{label}不能超过 {limit} 字")
        return text

    @staticmethod
    def _resolve_node_id(conn, node_ref: Optional[str]) -> Optional[int]:
        if node_ref is None or node_ref == "":
            return None
        parsed = EntityRef.parse(node_ref, "N")
        if not conn.execute("SELECT 1 FROM node WHERE id=? AND deleted=0", (parsed.number,)).fetchone():
            raise NotFoundError("关联节点不存在")
        return parsed.number

    def _validate_local_file_readable(self, location: str) -> str:
        probe = Artifact(id="A-00", location=location)
        if probe.is_web_url:
            return ""
        files = ArtifactFileService(self.db.project_root)
        try:
            target = files.resolve_path(probe)
        except NotFoundError as exc:
            raise ValidationError("目标文件不存在，无法登记或标记为已同步") from exc
        try:
            return files.compute_sha256(target)
        except OSError as exc:
            raise ValidationError("目标文件无法读取，无法登记或标记为已同步") from exc

    @staticmethod
    def _next_version(conn, artifact_id: int) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM artifact_revision WHERE artifact_id=? AND kind='version'",
            (artifact_id,),
        ).fetchone()
        return row[0]

    def attach(
        self,
        target: str,
        location: str,
        title: str = "",
        category: str = "",
        summary: str = "",
        node_ref: Optional[str] = None,
        note: str = "",
        allow_existing: bool = True,
    ) -> str:
        node_id = None if target == "task" else EntityRef.parse(target, "N").number
        normalized = Artifact.normalize_location(location)
        clean_title = self._clean_optional(title, 120, "标题")
        clean_cat = ArtifactCategory.parse_optional(category)
        clean_summary = self._clean_optional(summary, 500, "说明")
        clean_note = self._clean_optional(note, 400, "同步说明")
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            if node_id is not None and not conn.execute(
                "SELECT 1 FROM node WHERE id=? AND deleted=0", (node_id,)
            ).fetchone():
                raise NotFoundError("节点不存在")
            source_node_id = self._resolve_node_id(conn, node_ref) if node_id is None else None
            existing = conn.execute(
                "SELECT id FROM artifact WHERE node_id IS ? AND location=?",
                (node_id, normalized),
            ).fetchone()
            if existing:
                existing_ref = EntityRef("A", existing[0]).format()
                if node_id is None and not allow_existing:
                    raise ConflictError(f"路径已被全局信息 {existing_ref} 登记，请直接编辑或更新该条目")
                return existing_ref
            if node_id is None:
                sha256 = self._validate_local_file_readable(normalized)
                result = conn.execute(
                    """INSERT INTO artifact(node_id, location, title, category, summary, freshness, stale_reason, updated_at, updated_by_node, revision)
                       VALUES(NULL, ?, ?, ?, ?, 'current', '', ?, ?, 0)""",
                    (normalized, clean_title, clean_cat, clean_summary, now, source_node_id),
                )
                art_id = result.lastrowid
                conn.execute(
                    """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                       VALUES(?,?,?,?,?,'version',1,?)""",
                    (art_id, normalized, source_node_id, clean_note or "初始登记", now, sha256),
                )
                return EntityRef("A", art_id).format()
            result = conn.execute("INSERT INTO artifact(node_id,location) VALUES(?,?)", (node_id, normalized))
            return EntityRef("A", result.lastrowid).format()

    def update(
        self,
        ref: str,
        title: Optional[str] = None,
        category: Optional[str] = None,
        summary: Optional[str] = None,
        location: Optional[str] = None,
        node_ref: Optional[str] = None,
        note: str = "",
        revision: Optional[int] = None,
    ) -> str:
        parsed = EntityRef.parse(ref, "A")
        updates = {}
        if title is not None:
            updates["title"] = self._clean_optional(title, 120, "标题")
        if category is not None:
            updates["category"] = ArtifactCategory.parse_optional(category)
        if summary is not None:
            updates["summary"] = self._clean_optional(summary, 500, "说明")
        new_loc = Artifact.normalize_location(location) if location is not None else None
        clean_note = self._clean_optional(note, 400, "同步说明")
        if not updates and new_loc is None and node_ref is None:
            raise ValidationError("请至少指定一项需要更新的字段")
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM artifact WHERE id=?", (parsed.number,)).fetchone()
            if not row:
                raise NotFoundError("关联不存在")
            if row["node_id"] is not None:
                raise ValidationError("仅全局信息支持编辑元信息与演进版本")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("该全局信息已被其他会话更新，请刷新后再操作")
            location_changed = new_loc is not None and new_loc != row["location"]
            resolved_node = row["updated_by_node"]
            if location_changed:
                resolved_node = self._resolve_node_id(conn, node_ref)
                updates["updated_by_node"] = resolved_node
            elif node_ref is not None:
                resolved_node = self._resolve_node_id(conn, node_ref)
                updates["updated_by_node"] = resolved_node
            sha256 = ""
            if location_changed:
                sha256 = self._validate_local_file_readable(new_loc)
                dup = conn.execute(
                    "SELECT id FROM artifact WHERE node_id IS NULL AND location=? AND id<>?",
                    (new_loc, parsed.number),
                ).fetchone()
                if dup:
                    raise ConflictError(f"路径已被全局信息 {EntityRef('A', dup[0]).format()} 使用")
                updates["location"] = new_loc
                updates["freshness"] = ArtifactFreshness.CURRENT.value
                updates["stale_reason"] = ""
                updates["updated_at"] = now
            if updates:
                cols = ", ".join(f"{k}=?" for k in updates)
                conn.execute(f"UPDATE artifact SET {cols}, revision=revision+1 WHERE id=?", (*updates.values(), parsed.number))
            else:
                conn.execute("UPDATE artifact SET revision=revision+1 WHERE id=?", (parsed.number,))
            if location_changed:
                next_ver = self._next_version(conn, parsed.number)
                conn.execute(
                    """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                       VALUES(?,?,?,?,?,'version',?,?)""",
                    (parsed.number, new_loc, resolved_node, clean_note or "更新版本路径", now, next_ver, sha256),
                )
        return parsed.format()

    def mark_stale(self, ref: str, reason: str = "", revision: Optional[int] = None) -> str:
        parsed = EntityRef.parse(ref, "A")
        clean_reason = self._clean_optional(reason, 400, "待更新原因")
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id, node_id, revision FROM artifact WHERE id=?", (parsed.number,)).fetchone()
            if not row:
                raise NotFoundError("关联不存在")
            if row["node_id"] is not None:
                raise ValidationError("仅全局信息支持标记待更新")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("该全局信息已被其他会话更新，请刷新后再操作")
            conn.execute(
                "UPDATE artifact SET freshness='stale', stale_reason=?, updated_at=?, revision=revision+1 WHERE id=?",
                (clean_reason, now, parsed.number),
            )
        return parsed.format()

    def mark_synced(
        self,
        ref: str,
        location: Optional[str] = None,
        node_ref: Optional[str] = None,
        note: str = "",
        revision: Optional[int] = None,
        mode: Optional[str] = None,
    ) -> str:
        parsed = EntityRef.parse(ref, "A")
        if mode is not None and mode not in ("check", "version"):
            raise ValidationError("无效的更新模式")
        new_loc = Artifact.normalize_location(location) if location is not None and location != "" else None
        clean_note = self._clean_optional(note, 400, "同步说明")
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM artifact WHERE id=?", (parsed.number,)).fetchone()
            if not row:
                raise NotFoundError("关联不存在")
            if row["node_id"] is not None:
                raise ValidationError("仅全局信息支持同步版本")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("该全局信息已被其他会话更新，请刷新后再操作")
            if mode == "version" and (new_loc is None or new_loc == row["location"]):
                raise ValidationError("发布新版本请填写新的文件路径；如原地修改文件请切换到「确认已更新」")
            if mode == "check" and new_loc is not None and new_loc != row["location"]:
                raise ValidationError("确认已更新不能更改文件路径；如需关联新文件请切换到「发布新版本」")
            resolved_node = self._resolve_node_id(conn, node_ref)
            final_loc = new_loc or row["location"]
            sha256 = self._validate_local_file_readable(final_loc)
            is_new_version = final_loc != row["location"]
            if is_new_version:
                dup = conn.execute(
                    "SELECT id FROM artifact WHERE node_id IS NULL AND location=? AND id<>?",
                    (final_loc, parsed.number),
                ).fetchone()
                if dup:
                    raise ConflictError(f"路径已被全局信息 {EntityRef('A', dup[0]).format()} 使用")
            conn.execute(
                """UPDATE artifact
                   SET location=?, freshness='current', stale_reason='', updated_at=?, updated_by_node=?, revision=revision+1
                   WHERE id=?""",
                (final_loc, now, resolved_node, parsed.number),
            )
            if is_new_version:
                next_ver = self._next_version(conn, parsed.number)
                conn.execute(
                    """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                       VALUES(?,?,?,?,?,'version',?,?)""",
                    (parsed.number, final_loc, resolved_node, clean_note or "发布新版本", now, next_ver, sha256),
                )
            else:
                conn.execute(
                    """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                       VALUES(?,?,?,?,?,'check',NULL,'')""",
                    (parsed.number, final_loc, resolved_node, clean_note or "确认已更新", now),
                )
        return parsed.format()

    def promote(
        self,
        source_ref: str,
        target_ref: Optional[str] = None,
        title: str = "",
        category: str = "",
        summary: str = "",
        note: str = "",
        revision: Optional[int] = None,
    ) -> str:
        clean_title = self._clean_optional(title, 120, "标题")
        clean_cat = ArtifactCategory.parse_optional(category)
        clean_summary = self._clean_optional(summary, 500, "说明")
        clean_note = self._clean_optional(note, 400, "同步说明")
        src = self.get(source_ref)
        if not src:
            raise NotFoundError("来源产物不存在")
        if src.is_global:
            raise ValidationError("该产物已是全局信息")
        sha256 = self._validate_local_file_readable(src.location)
        default_note = clean_note or f"来自 {src.node_id}"
        if target_ref:
            target_parsed = EntityRef.parse(target_ref, "A")
            now = datetime.now(timezone.utc).isoformat()
            with self.db.transaction() as conn:
                row = conn.execute("SELECT * FROM artifact WHERE id=?", (target_parsed.number,)).fetchone()
                if not row:
                    raise NotFoundError("目标全局信息不存在")
                if row["node_id"] is not None:
                    raise ValidationError("目标必须是全局信息")
                if revision is not None and revision != row["revision"]:
                    raise ConflictError("目标全局信息已被其他会话更新，请刷新后再操作")
                resolved_node = self._resolve_node_id(conn, src.node_id)
                is_new_version = src.location != row["location"]
                if is_new_version:
                    dup = conn.execute(
                        "SELECT id FROM artifact WHERE node_id IS NULL AND location=? AND id<>?",
                        (src.location, target_parsed.number),
                    ).fetchone()
                    if dup:
                        raise ConflictError(f"路径已被全局信息 {EntityRef('A', dup[0]).format()} 使用")
                updates = {
                    "location": src.location,
                    "freshness": ArtifactFreshness.CURRENT.value,
                    "stale_reason": "",
                    "updated_at": now,
                    "updated_by_node": resolved_node,
                }
                if clean_title:
                    updates["title"] = clean_title
                if clean_cat:
                    updates["category"] = clean_cat
                if clean_summary:
                    updates["summary"] = clean_summary
                cols = ", ".join(f"{k}=?" for k in updates)
                conn.execute(
                    f"UPDATE artifact SET {cols}, revision=revision+1 WHERE id=?",
                    (*updates.values(), target_parsed.number),
                )
                if is_new_version:
                    next_ver = self._next_version(conn, target_parsed.number)
                    conn.execute(
                        """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                           VALUES(?,?,?,?,?,'version',?,?)""",
                        (target_parsed.number, src.location, resolved_node, default_note, now, next_ver, sha256),
                    )
                else:
                    conn.execute(
                        """INSERT INTO artifact_revision(artifact_id, location, node_id, note, created, kind, version, content_sha256)
                           VALUES(?,?,?,?,?,'check',NULL,'')""",
                        (target_parsed.number, src.location, resolved_node, default_note, now),
                    )
            return target_parsed.format()
        return self.attach(
            "task",
            src.location,
            title=clean_title,
            category=clean_cat,
            summary=clean_summary,
            node_ref=src.node_id,
            note=default_note,
            allow_existing=False,
        )

    def detach(self, ref: str, revision: Optional[int] = None) -> str:
        parsed = EntityRef.parse(ref, "A")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id, revision FROM artifact WHERE id=?", (parsed.number,)).fetchone()
            if not row:
                raise NotFoundError("关联不存在")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("该全局信息已被其他会话更新，请刷新后再操作")
            conn.execute("DELETE FROM artifact WHERE id=?", (parsed.number,))
        return parsed.format()

    def get(self, ref: str, revision_id: Optional[int] = None) -> Optional[Artifact]:
        parsed = EntityRef.parse(ref, "A")
        with self.db.read_only() as conn:
            row = conn.execute(
                """SELECT a.*
                   FROM artifact a
                   LEFT JOIN node n ON n.id = a.node_id
                   WHERE a.id=? AND (a.node_id IS NULL OR n.deleted=0)""",
                (parsed.number,),
            ).fetchone()
            if not row:
                return None
            location = row["location"]
            expected_sha256 = None
            if revision_id is not None:
                rev = conn.execute(
                    "SELECT location, kind, content_sha256 FROM artifact_revision WHERE id=? AND artifact_id=?",
                    (revision_id, parsed.number),
                ).fetchone()
                if not rev:
                    return None
                location = rev["location"]
                if rev["kind"] == "version":
                    expected_sha256 = rev["content_sha256"] or ""
        return Artifact(
            id=EntityRef("A", row["id"]).format(),
            location=location,
            node_id=EntityRef("N", row["node_id"]).format() if row["node_id"] is not None else None,
            title=row["title"],
            category=row["category"],
            summary=row["summary"],
            freshness=ArtifactFreshness(row["freshness"]),
            stale_reason=row["stale_reason"],
            updated_at=row["updated_at"],
            updated_by_node=EntityRef("N", row["updated_by_node"]).format()
            if row["updated_by_node"] is not None
            else None,
            revision=row["revision"],
            expected_sha256=expected_sha256,
        )


class TaskService:
    """Primary domain facade coordinating nodes, requirements, comments, and artifacts."""

    def __init__(self, db: Database):
        self.db = db
        self.requirements = RequirementWorkflow(db)
        self.comments = CommentService(db)
        self.artifacts = ArtifactService(db)

    def add_node(self, title: str, body: str = "", status: str = NodeStatus.TODO.value) -> str:
        cleaned_title = clean_text(title, 160)
        parsed_status = NodeStatus.parse(status)
        if not isinstance(body, str):
            raise ValidationError("说明必须是文本")
        with self.db.transaction() as conn:
            row = conn.execute(
                "INSERT INTO node(title,body,status) VALUES(?,?,?)",
                (cleaned_title, body.strip(), parsed_status.value),
            )
            return EntityRef("N", row.lastrowid).format()

    def update_node(self, ref: str, fields: dict, revision: Optional[int] = None) -> None:
        node_ref = EntityRef.parse(ref, "N")
        if not fields or set(fields) - {"title", "body", "status"}:
            raise ValidationError("请指定标题、说明或状态")
        updates = dict(fields)
        if "title" in updates:
            updates["title"] = clean_text(updates["title"], 160)
        if "status" in updates:
            updates["status"] = NodeStatus.parse(updates["status"]).value
        if "body" in updates and not isinstance(updates["body"], str):
            raise ValidationError("说明必须是文本")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (node_ref.number,)).fetchone()
            if not row:
                raise NotFoundError("节点不存在")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("节点已被其他会话更新，请复制草稿并重新打开后再编辑")
            new_status = updates.get("status")
            if new_status == NodeStatus.REJECTED.value and row["status"] != NodeStatus.REJECTED.value:
                raise ValidationError("请使用 reject 否决需求或设计节点")
            if row["status"] == NodeStatus.REJECTED.value and new_status and new_status != NodeStatus.REJECTED.value:
                req_id = row["requirement_id"]
                if req_id is not None and row["id"] != req_id:
                    root = conn.execute("SELECT status, bound FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
                    if not root or root["status"] == NodeStatus.REJECTED.value:
                        raise ValidationError("所属需求已否决，请先重新打开需求节点")
                    active_by_kind = _active_stage_rows(conn, req_id)
                    if row["kind"] == NodeKind.IMPLEMENTATION.value and (
                        not active_by_kind.get(NodeKind.DESIGN.value) or not root["bound"]
                    ):
                        raise ValidationError("请先确保存在有效设计且已纳入当前任务")
            cols = ", ".join(f"{col}=?" for col in updates)
            conn.execute(
                f"UPDATE node SET {cols}, revision=revision+1 WHERE id=?",
                (*updates.values(), node_ref.number),
            )
            if (
                row["kind"] == NodeKind.IMPLEMENTATION.value
                and row["requirement_id"] is not None
                and new_status == NodeStatus.ACTIVE.value
            ):
                conn.execute(
                    "UPDATE node SET status='active', revision=revision+1 WHERE id=? AND deleted=0 AND status='todo'",
                    (row["requirement_id"],),
                )

    def delete_node(self, ref: str, revision: Optional[int] = None, expected_deleted: Optional[list] = None) -> list:
        node_ref = EntityRef.parse(ref, "N")
        expected_set = None
        if expected_deleted is not None:
            if not isinstance(expected_deleted, list) or not expected_deleted:
                raise ValidationError("待删除节点范围无效")
            expected_set = {EntityRef.parse(item, "N").format() for item in expected_deleted}
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id, revision, kind, status, requirement_id, bound FROM node WHERE id=? AND deleted=0",
                (node_ref.number,),
            ).fetchone()
            if not row:
                raise NotFoundError("节点不存在")
            if revision is not None and revision != row["revision"]:
                raise ConflictError("节点已被其他会话更新，请重新查看后再删除")
            ids = [row["id"]]
            req_id = row["requirement_id"]
            if req_id is not None:
                if row["id"] == req_id:
                    for child in conn.execute(
                        "SELECT id FROM node WHERE requirement_id=? AND id<>? AND deleted=0 ORDER BY id",
                        (req_id, row["id"]),
                    ):
                        ids.append(child["id"])
                    placeholders = ",".join("?" for _ in ids)
                    ext_refs = conn.execute(
                        f"""SELECT e.from_id, e.to_id FROM node_edge e
                            JOIN node f ON f.id=e.from_id
                            JOIN node t ON t.id=e.to_id
                            WHERE f.deleted=0 AND t.deleted=0
                              AND e.to_id IN ({placeholders})
                              AND e.from_id NOT IN ({placeholders})
                            ORDER BY e.to_id, e.from_id""",
                        (*ids, *ids),
                    ).fetchall()
                    if ext_refs:
                        pairs = ", ".join(
                            f"{EntityRef('N', r['from_id']).format()} -> {EntityRef('N', r['to_id']).format()}"
                            for r in ext_refs[:4]
                        )
                        raise ValidationError(
                            f"存在被外部节点引用的共享汇聚节点（{pairs}），请先移除跨需求边后再删除该需求"
                        )
                else:
                    ids = _exclusive_req_descendants(conn, [row["id"]], req_id)
            actual_refs = [EntityRef("N", item).format() for item in ids]
            if expected_set is not None and set(actual_refs) != expected_set:
                raise ConflictError("待删除节点范围已变化，请刷新后重新确认")
            for item in ids:
                conn.execute("UPDATE node SET deleted=1, revision=revision+1 WHERE id=?", (item,))
            if req_id is not None and row["id"] != req_id and row["kind"] == NodeKind.DESIGN.value:
                root = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
                active_after = _active_stage_rows(conn, req_id)
                if (
                    root
                    and root["kind"] == NodeKind.REQUEST.value
                    and root["bound"]
                    and not active_after.get(NodeKind.DESIGN.value)
                    and not active_after.get(NodeKind.IMPLEMENTATION.value)
                ):
                    conn.execute(
                        "UPDATE node SET bound=0, revision=revision+1 WHERE (id=? OR requirement_id=?) AND deleted=0",
                        (req_id, req_id),
                    )
        return actual_refs

    def restore_node(self, ref: str) -> str:
        node_ref = EntityRef.parse(ref, "N")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id, kind, status, requirement_id FROM node WHERE id=? AND deleted=1",
                (node_ref.number,),
            ).fetchone()
            if not row:
                raise NotFoundError("找不到已删除的节点")
            req_id = row["requirement_id"]
            new_bound = None
            if req_id is not None and row["id"] != req_id:
                root = conn.execute("SELECT * FROM node WHERE id=? AND deleted=0", (req_id,)).fetchone()
                if not root:
                    raise ValidationError("请先恢复所属的需求或任务节点")
                new_bound = root["bound"]
                active_by_kind = _active_stage_rows(conn, req_id)
                if row["status"] != NodeStatus.REJECTED.value and row["kind"] == NodeKind.IMPLEMENTATION.value:
                    if not active_by_kind.get(NodeKind.DESIGN.value) or not root["bound"]:
                        raise ValidationError("请先恢复上游设计并确保需求已纳入当前任务")
            if new_bound is not None:
                conn.execute(
                    "UPDATE node SET deleted=0, bound=?, revision=revision+1 WHERE id=?",
                    (new_bound, node_ref.number),
                )
            else:
                conn.execute("UPDATE node SET deleted=0, revision=revision+1 WHERE id=?", (node_ref.number,))
            # Guard DAG acyclicity after reactivating edges touching this restored node.
            live_children = conn.execute(
                """SELECT e.to_id FROM node_edge e
                   JOIN node t ON t.id=e.to_id
                   WHERE e.from_id=? AND t.deleted=0""",
                (node_ref.number,),
            ).fetchall()
            for child in live_children:
                if _has_dag_path(conn, child["to_id"], node_ref.number):
                    child_ref = EntityRef("N", child["to_id"]).format()
                    raise ValidationError(
                        f"恢复 {node_ref.format()} 会与 {child_ref} 形成循环依赖，请先移除冲突边后再恢复"
                    )
        return node_ref.format()

    def snapshot(self) -> TaskSnapshot:
        with self.db.read_only() as conn:
            task_row = conn.execute("SELECT title, goal, instance_id FROM task WHERE id=1").fetchone()
            if not task_row:
                raise NotFoundError("项目不可用：任务数据未初始化", code="project_unavailable")
            snap = TaskSnapshot(
                title=task_row["title"],
                goal=task_row["goal"],
                db_id=str(task_row["instance_id"] or ""),
            )
            nodes: dict[int, Node] = {}
            comments: dict[int, Comment] = {}
            chains: dict[int, list[Node]] = {}

            for row in conn.execute(
                "SELECT id, title, body, status, revision, kind, requirement_id, bound FROM node WHERE deleted=0 ORDER BY id"
            ):
                req_id = row["requirement_id"]
                node = Node(
                    id=EntityRef("N", row["id"]).format(),
                    title=row["title"],
                    body=row["body"],
                    status=NodeStatus(row["status"]),
                    revision=row["revision"],
                    kind=NodeKind(row["kind"]),
                    requirement_id=EntityRef("N", req_id).format() if req_id is not None else None,
                    bound=bool(row["bound"]),
                )
                nodes[row["id"]] = node
                if req_id is not None:
                    chains.setdefault(req_id, []).append(node)

            revisions_by_art: dict[int, list[ArtifactRevision]] = {}
            for rev in conn.execute(
                "SELECT id, artifact_id, location, node_id, note, created, kind, version, content_sha256 FROM artifact_revision ORDER BY id DESC"
            ):
                revisions_by_art.setdefault(rev["artifact_id"], []).append(
                    ArtifactRevision(
                        id=rev["id"],
                        location=rev["location"],
                        node_id=EntityRef("N", rev["node_id"]).format() if rev["node_id"] is not None else None,
                        note=rev["note"],
                        created=rev["created"],
                        kind=rev["kind"],
                        version=rev["version"],
                        content_sha256=rev["content_sha256"],
                    )
                )

            for row in conn.execute("SELECT * FROM artifact ORDER BY id"):
                if row["node_id"] is not None and row["node_id"] not in nodes:
                    continue
                artifact = Artifact(
                    id=EntityRef("A", row["id"]).format(),
                    location=row["location"],
                    node_id=EntityRef("N", row["node_id"]).format() if row["node_id"] is not None else None,
                    title=row["title"],
                    category=row["category"],
                    summary=row["summary"],
                    freshness=ArtifactFreshness(row["freshness"]),
                    stale_reason=row["stale_reason"],
                    updated_at=row["updated_at"],
                    updated_by_node=EntityRef("N", row["updated_by_node"]).format()
                    if row["updated_by_node"] is not None
                    else None,
                    revision=row["revision"],
                    revisions=revisions_by_art.get(row["id"], []) if row["node_id"] is None else [],
                )
                if row["node_id"] is None:
                    snap.artifacts.append(artifact)
                else:
                    nodes[row["node_id"]].artifacts.append(artifact)

            for row in conn.execute(
                """SELECT e.from_id, e.to_id, e.relation FROM node_edge e
                   JOIN node f ON f.id=e.from_id
                   JOIN node t ON t.id=e.to_id
                   WHERE f.deleted=0 AND t.deleted=0
                   ORDER BY CASE e.relation WHEN 'flow' THEN 0 ELSE 1 END, e.from_id, e.to_id"""
            ):
                src_ref = EntityRef("N", row["from_id"]).format()
                dst_ref = EntityRef("N", row["to_id"]).format()
                rel = EdgeRelation(row["relation"])
                snap.edges.append(NodeEdge(from_id=src_ref, to_id=dst_ref, relation=rel))
                dst_node = nodes[row["to_id"]]
                dst_node.parents.append(src_ref)
                if dst_node.parent_id is None:
                    dst_node.parent_id = src_ref

            for row in conn.execute(
                """SELECT c.* FROM comment c JOIN node n ON n.id=c.node_id
                   WHERE c.deleted=0 AND n.deleted=0 ORDER BY c.id"""
            ):
                comment = Comment(
                    id=EntityRef("C", row["id"]).format(),
                    body=row["body"],
                    created=row["created"],
                    edited=row["edited"],
                    resolved=bool(row["resolved"]),
                    revision=row["revision"],
                )
                comments[row["id"]] = comment
                nodes[row["node_id"]].comments.append(comment)

            for row in conn.execute(
                """SELECT r.* FROM reply r JOIN comment c ON c.id=r.comment_id
                   JOIN node n ON n.id=c.node_id
                   WHERE c.deleted=0 AND n.deleted=0 ORDER BY r.created ASC, r.id ASC"""
            ):
                comments[row["comment_id"]].replies.append(Reply(body=row["body"], created=row["created"]))

            snap.nodes = list(nodes.values())
            snap.pending = [comment.id for comment in comments.values() if comment.is_pending]
            return snap
