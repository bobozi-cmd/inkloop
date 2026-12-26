"""Core domain enums, value objects, entities, and exception hierarchy."""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit


class InkloopError(ValueError):
    """Base domain error carrying an HTTP status code."""

    status_code = 400

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class ValidationError(InkloopError):
    status_code = 400


class ForbiddenError(InkloopError):
    status_code = 403


class NotFoundError(InkloopError):
    status_code = 404


class ConflictError(InkloopError):
    """Raised when a client acts on a stale node or comment revision."""

    status_code = 409


class PayloadTooLargeError(InkloopError):
    status_code = 413


class UnsupportedMediaError(InkloopError):
    status_code = 415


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

    def to_dict(self) -> dict:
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
            "revision": self.revision,
            "revisions": [rev.to_dict() for rev in self.revisions],
        }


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
        return not self.resolved and (not self.replies or (self.edited or "") > self.replies[-1].created)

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
            "requirement_id": self.requirement_id,
            "bound": self.bound,
        }


@dataclass
class TaskSnapshot:
    title: str
    goal: str
    artifacts: list = field(default_factory=list)
    nodes: list = field(default_factory=list)
    pending: list = field(default_factory=list)

    @property
    def stale_artifacts(self) -> list:
        return [item.id for item in self.artifacts if item.is_stale]

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "goal": self.goal,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "stale_artifacts": self.stale_artifacts,
            "nodes": [node.to_dict() for node in self.nodes],
            "pending": list(self.pending),
        }
