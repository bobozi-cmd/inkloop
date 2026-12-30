"""Core domain enums, value objects, entities, and exception hierarchy."""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit


class InkloopError(ValueError):
    """Base domain error carrying an HTTP status code and optional machine code."""

    status_code = 400

    def __init__(self, message: str, status_code: Optional[int] = None, code: Optional[str] = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        self.code = code


class ValidationError(InkloopError):
    status_code = 400


class ForbiddenError(InkloopError):
    status_code = 403


class NotFoundError(InkloopError):
    status_code = 404


class ConflictError(InkloopError):
    """Raised when a client acts on a stale node or comment revision."""

    status_code = 409


@dataclass(frozen=True)
class SyncConflict:
    """Describes a Git merge conflict or semantic integrity conflict in the text store."""

    path: str
    entity_type: str
    entity_label: str = ""
    lines: tuple = field(default_factory=tuple)
    reason: str = "检测到 Git 合并冲突标记"

    def format_lines(self) -> str:
        if not self.lines:
            return ""
        parts = []
        for start, end in self.lines:
            parts.append(f"第 {start} 行" if start == end else f"第 {start}-{end} 行")
        return "、".join(parts)

    def format_summary(self) -> str:
        details = []
        if self.entity_label:
            details.append(self.entity_label)
        line_text = self.format_lines()
        if line_text:
            details.append(line_text)
        suffix = f"（{'，'.join(details)}）" if details else ""
        return f"{self.path}{suffix}：{self.reason}"

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "entity_type": self.entity_type,
            "entity_label": self.entity_label,
            "lines": [[start, end] for start, end in self.lines],
            "reason": self.reason,
        }


class SyncConflictError(ConflictError):
    """Raised when the Git text persistence store contains unresolved merge or semantic conflicts."""

    def __init__(self, conflicts: list, message: Optional[str] = None):
        self.conflicts = list(conflicts)
        if message is None:
            lines = ["检测到文本持久化层冲突，已暂停同步以保护本地任务库："]
            for item in self.conflicts[:10]:
                lines.append(f"- {item.format_summary()}")
            if len(self.conflicts) > 10:
                lines.append(f"- 另有 {len(self.conflicts) - 10} 处冲突，请运行 inkloop sync status 查看全部")
            lines.append("请先解决上述文件中的冲突标记或异常内容，再重新运行 inkloop sync rebuild 或 inkloop show 恢复任务库。")
            message = "\n".join(lines)
        super().__init__(message, status_code=409, code="sync_conflict")


class PayloadTooLargeError(InkloopError):
    status_code = 413


class UnsupportedMediaError(InkloopError):
    status_code = 415


class ServiceUnavailableError(InkloopError):
    """Raised when a local resource (such as a locked SQLite database) is temporarily busy."""

    status_code = 503


class NodeStatus(str, Enum):
    TODO = "todo"
    ACTIVE = "active"
    DONE = "done"
    BLOCKED = "blocked"
    REJECTED = "rejected"

    @property
    def label(self) -> str:
        return _STATUS_LABELS[self]

    @classmethod
    def choices(cls) -> tuple:
        return tuple(item.value for item in cls)

    @classmethod
    def stage_choices(cls) -> tuple:
        return (cls.TODO.value, cls.ACTIVE.value, cls.DONE.value, cls.BLOCKED.value)

    @classmethod
    def parse(cls, value: str) -> "NodeStatus":
        try:
            return cls(value)
        except ValueError as exc:
            raise ValidationError("无效的节点状态") from exc


_STATUS_LABELS = {
    NodeStatus.TODO: "待开始",
    NodeStatus.ACTIVE: "进行中",
    NodeStatus.DONE: "已完成",
    NodeStatus.BLOCKED: "受阻",
    NodeStatus.REJECTED: "已否决",
}


class NodeKind(str, Enum):
    NODE = "node"
    REQUEST = "request"
    DESIGN = "design"
    IMPLEMENTATION = "implementation"

    @property
    def label(self) -> str:
        return _KIND_LABELS.get(self, "")

    @property
    def default_title(self) -> str:
        if self not in _STAGE_DEFAULT_TITLES:
            raise ValidationError("阶段只能是 design 或 implementation")
        return _STAGE_DEFAULT_TITLES[self]

    @classmethod
    def stage_choices(cls) -> tuple:
        return (cls.DESIGN.value, cls.IMPLEMENTATION.value)

    @classmethod
    def parse_stage(cls, value: str) -> "NodeKind":
        if value not in cls.stage_choices():
            raise ValidationError("阶段只能是 design 或 implementation")
        return cls(value)


_KIND_LABELS = {
    NodeKind.REQUEST: "需求",
    NodeKind.DESIGN: "设计",
    NodeKind.IMPLEMENTATION: "实现",
}
_STAGE_DEFAULT_TITLES = {
    NodeKind.DESIGN: "设计方案",
    NodeKind.IMPLEMENTATION: "功能实现",
}


class CommentAction(str, Enum):
    EDIT = "edit"
    RESOLVE = "resolve"
    REOPEN = "reopen"
    DELETE = "delete"
    RESTORE = "restore"

    @property
    def label(self) -> str:
        return _ACTION_LABELS[self]

    @classmethod
    def parse(cls, value: str) -> "CommentAction":
        try:
            return cls(value)
        except ValueError as exc:
            raise ValidationError("未知评论操作") from exc


_ACTION_LABELS = {
    CommentAction.EDIT: "编辑评论",
    CommentAction.RESOLVE: "解决讨论",
    CommentAction.REOPEN: "重新打开讨论或已否决节点",
    CommentAction.DELETE: "移除讨论或节点",
    CommentAction.RESTORE: "恢复删除的讨论或节点",
}


class ArtifactCategory(str, Enum):
    DESIGN = "设计"
    CONVENTION = "规范"
    REFERENCE = "资料"

    @property
    def label(self) -> str:
        return self.value

    @classmethod
    def choices(cls) -> tuple:
        return tuple(item.value for item in cls)

    @classmethod
    def parse_optional(cls, value) -> str:
        if value is None or value == "":
            return ""
        if not isinstance(value, str):
            raise ValidationError("全局信息分类必须是文本")
        raw = value.strip()
        if not raw:
            return ""
        if len(raw) > 32 or any(ord(ch) < 32 for ch in raw):
            raise ValidationError("全局信息分类应为 32 字以内的单行短标签")
        return _CATEGORY_ALIASES.get(raw.lower(), raw)


_CATEGORY_ALIASES = {
    "design": ArtifactCategory.DESIGN.value,
    "convention": ArtifactCategory.CONVENTION.value,
    "reference": ArtifactCategory.REFERENCE.value,
}


class ArtifactFreshness(str, Enum):
    CURRENT = "current"
    STALE = "stale"

    @property
    def label(self) -> str:
        return _FRESHNESS_LABELS[self]

    @classmethod
    def parse(cls, value: str) -> "ArtifactFreshness":
        try:
            return cls(value)
        except ValueError as exc:
            raise ValidationError("鲜活度只能是 current 或 stale") from exc


_FRESHNESS_LABELS = {
    ArtifactFreshness.CURRENT: "已同步",
    ArtifactFreshness.STALE: "待更新",
}


def clean_text(value, limit: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("内容不能为空")
    if len(value) > limit:
        raise ValidationError(f"内容不能超过 {limit} 字")
    return value.strip()


@dataclass(frozen=True)
class EntityRef:
    """Typed identifier such as N-01, C-01, A-01, or R-01."""

    prefix: str
    number: int

    def format(self) -> str:
        return f"{self.prefix}-{self.number:02d}"

    def __str__(self) -> str:
        return self.format()

    @classmethod
    def parse(cls, raw: str, prefix: str) -> "EntityRef":
        if (
            not isinstance(raw, str)
            or not raw.startswith(prefix + "-")
            or not raw[2:].isascii()
            or not raw[2:].isdigit()
            or len(raw) > 15
        ):
            raise ValidationError(f"编号格式应为 {prefix}-01")
        return cls(prefix=prefix, number=int(raw[2:]))


@dataclass
class ArtifactRevision:
    id: int
    location: str
    node_id: Optional[str] = None
    note: str = ""
    created: str = ""
    kind: str = "version"
    version: Optional[int] = None
    content_sha256: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "location": self.location,
            "node_id": self.node_id,
            "note": self.note,
            "created": self.created,
            "kind": self.kind,
            "version": self.version,
        }


@dataclass
class Artifact:
    id: str
    location: str
    node_id: Optional[str] = None
    title: str = ""
    category: str = ""
    summary: str = ""
    freshness: ArtifactFreshness = ArtifactFreshness.CURRENT
    stale_reason: str = ""
    updated_at: Optional[str] = None
    updated_by_node: Optional[str] = None
    revision: int = 0
    revisions: list = field(default_factory=list)
    expected_sha256: Optional[str] = None

    @property
    def is_web_url(self) -> bool:
        return urlsplit(self.location).scheme in ("http", "https")

    @property
    def is_global(self) -> bool:
        return self.node_id is None

    @property
    def is_stale(self) -> bool:
        return self.freshness == ArtifactFreshness.STALE

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.is_web_url:
            return self.location
        return Path(self.location).name or self.location

    @property
    def category_label(self) -> str:
        return self.category

    @staticmethod
    def normalize_location(location: str) -> str:
        cleaned = clean_text(location, 2048)
        if any(ord(c) < 32 for c in cleaned) or "\\" in cleaned:
            raise ValidationError("请使用项目相对路径或 HTTP(S) 链接")
        parsed = urlsplit(cleaned)
        if parsed.scheme:
            if parsed.scheme not in ("http", "https") or not parsed.hostname or any(c.isspace() for c in cleaned):
                raise ValidationError("只支持 HTTP(S) 链接")
            return cleaned
        rel = Path(cleaned)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            raise ValidationError("请使用项目内的相对路径")
        return rel.as_posix()

    def to_summary_dict(self) -> dict:
        if not self.is_global:
            return {"id": self.id, "location": self.location}
        return {
            "id": self.id,
            "location": self.location,
            "title": self.title,
            "category": self.category,
            "summary": self.summary,
            "freshness": self.freshness.value,
            "stale_reason": self.stale_reason,
            "updated_at": self.updated_at,
            "updated_by_node": self.updated_by_node,
        }

    def to_dict(self) -> dict:
        if not self.is_global:
            return {"id": self.id, "location": self.location}
        data = self.to_summary_dict()
        data["revision"] = self.revision
        data["revisions"] = [rev.to_dict() for rev in self.revisions]
        return data


@dataclass
class Reply:
    body: str
    created: str

    def to_dict(self) -> dict:
        return {"body": self.body, "created": self.created}


@dataclass
class Comment:
    id: str
    body: str
    created: str
    replies: list = field(default_factory=list)
    edited: Optional[str] = None
    resolved: bool = False
    revision: int = 0

    @property
    def is_pending(self) -> bool:
        if self.resolved:
            return False
        if not self.replies:
            return True
        latest_reply = max(reply.created for reply in self.replies)
        return (self.edited or "") > latest_reply

    @property
    def state_label(self) -> str:
        base = "已解决" if self.resolved else ("待回复" if self.is_pending else "已回复")
        return f"{base} · 已编辑" if self.edited else base

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "body": self.body,
            "created": self.created,
            "replies": [reply.to_dict() for reply in self.replies],
            "edited": self.edited,
            "resolved": self.resolved,
            "revision": self.revision,
            "pending": self.is_pending,
        }


class EdgeRelation(str, Enum):
    FLOW = "flow"
    DEPENDS = "depends"

    @classmethod
    def choices(cls) -> tuple:
        return tuple(item.value for item in cls)

    @classmethod
    def parse(cls, value: str) -> "EdgeRelation":
        try:
            return cls(value)
        except ValueError as exc:
            raise ValidationError("边类型只能是 flow 或 depends") from exc


@dataclass(frozen=True)
class NodeEdge:
    from_id: str
    to_id: str
    relation: EdgeRelation = EdgeRelation.FLOW

    def to_dict(self) -> dict:
        return {"from": self.from_id, "to": self.to_id, "relation": self.relation.value}


@dataclass
class Node:
    id: str
    title: str
    body: str
    status: NodeStatus
    revision: int = 0
    kind: NodeKind = NodeKind.NODE
    requirement_id: Optional[str] = None
    bound: bool = True
    parent_id: Optional[str] = None
    parents: list = field(default_factory=list)
    comments: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)

    @property
    def is_rejected(self) -> bool:
        return self.status == NodeStatus.REJECTED

    @property
    def is_root(self) -> bool:
        return self.requirement_id is None or self.id == self.requirement_id

    def check_revision(self, expected: Optional[int], message: str) -> None:
        if expected is not None and expected != self.revision:
            raise ConflictError(message)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "body": self.body,
            "status": self.status.value,
            "revision": self.revision,
            "comments": [comment.to_dict() for comment in self.comments],
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "kind": self.kind.value,
            "parent_id": self.parent_id,
            "parents": list(self.parents),
            "requirement_id": self.requirement_id,
            "bound": self.bound,
        }


_STAGE_ORDER = {
    NodeKind.NODE: 0,
    NodeKind.REQUEST: 1,
    NodeKind.DESIGN: 2,
    NodeKind.IMPLEMENTATION: 3,
}
_ACTIVE_STATUS_ORDER = {
    NodeStatus.BLOCKED: 0,
    NodeStatus.ACTIVE: 1,
    NodeStatus.TODO: 2,
    NodeStatus.DONE: 3,
    NodeStatus.REJECTED: 4,
}


def _node_num(node_id: str) -> int:
    try:
        return EntityRef.parse(node_id, "N").number
    except ValidationError:
        return 0


def _excerpt(text: str, limit: int = 80) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


@dataclass
class TaskSnapshot:
    title: str
    goal: str
    artifacts: list = field(default_factory=list)
    nodes: list = field(default_factory=list)
    edges: list = field(default_factory=list)
    pending: list = field(default_factory=list)
    db_id: str = ""

    @property
    def stale_artifacts(self) -> list:
        return [item.id for item in self.artifacts if item.is_stale]

    def grouped_nodes(self) -> dict:
        groups = {}
        for node in self.nodes:
            key = node.requirement_id or node.id
            groups.setdefault(key, []).append(node)
        for group in groups.values():
            group.sort(
                key=lambda n: (
                    _STAGE_ORDER.get(n.kind, 9),
                    1 if n.status == NodeStatus.REJECTED else 0,
                    n.id,
                )
            )
        return groups

    def group_terminal_implementations(self, group: list) -> list:
        ids = {n.id for n in group if n.status != NodeStatus.REJECTED}
        outgoing_flow = {
            e.from_id
            for e in self.edges
            if e.relation == EdgeRelation.FLOW and e.from_id in ids and e.to_id in ids
        }
        impls = [n for n in group if n.kind == NodeKind.IMPLEMENTATION and n.status != NodeStatus.REJECTED]
        if not impls:
            return []
        terminals = [n for n in impls if n.id not in outgoing_flow]
        return terminals or impls

    def group_effective_status(self, group: list) -> NodeStatus:
        return group[0].status

    def group_effective_node(self, group: list) -> Node:
        return group[0]

    def group_delivery_flags(self, group: list) -> tuple:
        root = group[0]
        active_children = [n for n in group[1:] if n.status != NodeStatus.REJECTED]
        active_impls = [n for n in active_children if n.kind == NodeKind.IMPLEMENTATION]
        ready_to_complete = (
            root.bound
            and root.status == NodeStatus.ACTIVE
            and bool(active_impls)
            and all(n.status == NodeStatus.DONE for n in active_children)
        )
        has_unfinished_branches = root.status == NodeStatus.DONE and any(
            n.status in (NodeStatus.BLOCKED, NodeStatus.ACTIVE, NodeStatus.TODO)
            for n in active_children
        )
        return ready_to_complete, has_unfinished_branches

    def group_bucket(self, group: list) -> str:
        root = group[0]
        if root.status == NodeStatus.REJECTED:
            return "pool_rejected"
        if not root.bound:
            return "pool_open"
        if root.status == NodeStatus.DONE:
            return "bound_done"
        return "bound_active"

    def bound_progress(self, groups: Optional[dict] = None) -> dict:
        groups = self.grouped_nodes() if groups is None else groups
        bound = [g for g in groups.values() if g[0].bound and g[0].status != NodeStatus.REJECTED]
        done = sum(1 for g in bound if g[0].status == NodeStatus.DONE)
        return {"done": done, "total": len(bound)}

    def classify_groups(self, groups: Optional[dict] = None) -> dict:
        groups = self.grouped_nodes() if groups is None else groups
        buckets = {
            "bound_active": [],
            "pool_open": [],
            "bound_done": [],
            "pool_rejected": [],
        }
        for group in groups.values():
            buckets[self.group_bucket(group)].append(group)

        def active_key(g):
            eff_st = self.group_effective_status(g)
            stage_pri = min(
                (_ACTIVE_STATUS_ORDER.get(n.status, 9) for n in g if n.status != NodeStatus.REJECTED),
                default=_ACTIVE_STATUS_ORDER.get(eff_st, 9),
            )
            return (min(_ACTIVE_STATUS_ORDER.get(eff_st, 9), stage_pri), -_node_num(g[0].id))

        buckets["bound_active"].sort(key=active_key)
        buckets["pool_open"].sort(key=active_key)
        buckets["bound_done"].sort(key=lambda g: -_node_num(g[0].id))
        buckets["pool_rejected"].sort(key=lambda g: -_node_num(g[0].id))
        return buckets

    def to_brief_dict(self) -> dict:
        groups = self.grouped_nodes()
        buckets = self.classify_groups(groups)
        progress = self.bound_progress(groups)
        group_entries = []
        pending_comments = []

        for bucket_name in ("bound_active", "pool_open", "bound_done", "pool_rejected"):
            is_active_bucket = bucket_name in ("bound_active", "pool_open")
            for group in buckets[bucket_name]:
                root = group[0]
                eff_status = self.group_effective_status(group)
                open_count = sum(1 for n in group for c in n.comments if not c.resolved)
                pending_count = sum(1 for n in group for c in n.comments if c.is_pending)
                id_set = {n.id for n in group}
                internal_edges = [e for e in self.edges if e.from_id in id_set and e.to_id in id_set]
                external_edges = [
                    e for e in self.edges if (e.from_id in id_set) != (e.to_id in id_set)
                ]
                ready_to_complete, has_unfinished_branches = self.group_delivery_flags(group)
                entry = {
                    "id": root.id,
                    "title": root.title,
                    "bucket": bucket_name,
                    "bound": root.bound,
                    "status": eff_status.value,
                    "node_count": len(group),
                    "edge_count": len(internal_edges),
                    "external_edge_count": len(external_edges),
                    "open_count": open_count,
                    "pending_count": pending_count,
                }
                if ready_to_complete:
                    entry["ready_to_complete"] = True
                if has_unfinished_branches:
                    entry["has_unfinished_branches"] = True
                if is_active_bucket:
                    entry["excerpt"] = _excerpt(root.body, 80)
                    entry["stages"] = [
                        {
                            "id": n.id,
                            "kind": n.kind.value,
                            "status": n.status.value,
                            "title": n.title,
                            "parents": list(n.parents),
                            "open_count": sum(1 for c in n.comments if not c.resolved),
                            "pending_count": sum(1 for c in n.comments if c.is_pending),
                            "artifact_count": len(n.artifacts),
                        }
                        for n in group
                    ]
                    if internal_edges:
                        entry["edges"] = [e.to_dict() for e in internal_edges]
                    if external_edges:
                        entry["external_edges"] = [e.to_dict() for e in external_edges]
                group_entries.append(entry)

                for n in group:
                    for c in n.comments:
                        if c.is_pending:
                            pending_comments.append(
                                {
                                    "id": c.id,
                                    "node_id": n.id,
                                    "group_id": root.id,
                                    "bucket": bucket_name,
                                    "node_status": n.status.value,
                                    "body": c.body,
                                    "created": c.created,
                                    "edited": c.edited,
                                    "reply_count": len(c.replies),
                                }
                            )

        return {
            "view": "brief",
            "title": self.title,
            "goal": self.goal,
            "progress": progress,
            "artifacts": [artifact.to_summary_dict() for artifact in self.artifacts],
            "stale_artifacts": self.stale_artifacts,
            "pending": list(self.pending),
            "groups": group_entries,
            "pending_comments": pending_comments,
        }

    def resolve_chain(self, node_ref: str) -> tuple:
        EntityRef.parse(node_ref, "N")
        target = next((n for n in self.nodes if n.id == node_ref), None)
        if target is None:
            raise NotFoundError(f"节点 {node_ref} 不存在")
        groups = self.grouped_nodes()
        group_id = target.requirement_id or target.id
        group = groups[group_id]
        return group_id, target, group

    def to_chain_dict(self, node_ref: str) -> dict:
        group_id, target, group = self.resolve_chain(node_ref)
        id_set = {n.id for n in group}
        by_id = {n.id: n for n in self.nodes}
        internal_edges = [e.to_dict() for e in self.edges if e.from_id in id_set and e.to_id in id_set]
        external_edges = []
        for e in self.edges:
            if (e.from_id in id_set) != (e.to_id in id_set):
                peer_id = e.to_id if e.from_id in id_set else e.from_id
                peer = by_id.get(peer_id)
                item = e.to_dict()
                if peer is not None:
                    item["peer"] = {
                        "id": peer.id,
                        "title": peer.title,
                        "status": peer.status.value,
                        "group_id": peer.requirement_id or peer.id,
                    }
                external_edges.append(item)
        return {
            "view": "chain",
            "title": self.title,
            "group_id": group_id,
            "target_id": target.id,
            "bound": group[0].bound,
            "artifacts": [artifact.to_summary_dict() for artifact in self.artifacts],
            "stale_artifacts": self.stale_artifacts,
            "pending": [c.id for n in group for c in n.comments if c.is_pending],
            "nodes": [n.to_dict() for n in group],
            "edges": internal_edges,
            "external_edges": external_edges,
        }

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "goal": self.goal,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "stale_artifacts": self.stale_artifacts,
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
            "pending": list(self.pending),
        }
