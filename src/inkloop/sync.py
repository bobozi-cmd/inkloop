"""Git-friendly deterministic text persistence layer and SQLite index synchronizer."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from typing import Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

from .domain import (
    ArtifactFreshness,
    ConflictError,
    EdgeRelation,
    EntityRef,
    ForbiddenError,
    NodeKind,
    NodeStatus,
    SyncConflict,
    SyncConflictError,
    ValidationError,
)

FORMAT_VERSION = 1
DEFAULT_STORE_REL = ".inkloop/store"
SYNC_CONFIG_NAME = "sync.json"
SYNC_LOCAL_CONFIG_NAME = "sync.local.json"
SYNC_LOCK_NAME = ".sync.lock"
STORE_SUBDIRS = ("nodes", "edges", "comments", "replies", "artifacts", "artifact_revisions")
UID_RE = re.compile(r"^[a-z][a-z0-9_-]{2,80}$")

# Strict filename stems owned by Inkloop per entity directory.
_SUBDIR_SPECS = {
    "nodes": (".md", re.compile(r"^n_[0-9]{13}_[0-9a-f]{8}$")),
    "edges": (".json", re.compile(r"^n_[0-9]{13}_[0-9a-f]{8}__n_[0-9]{13}_[0-9a-f]{8}$")),
    "comments": (".md", re.compile(r"^c_[0-9]{13}_[0-9a-f]{8}$")),
    "replies": (".md", re.compile(r"^r_[0-9]{13}_[0-9a-f]{8}$")),
    "artifacts": (".json", re.compile(r"^a_[0-9]{13}_[0-9a-f]{8}$")),
    "artifact_revisions": (".json", re.compile(r"^ar_[0-9]{13}_[0-9a-f]{8}$")),
}

GITIGNORE_BLOCK_START = "# >>> inkloop sync >>>"
GITIGNORE_BLOCK_END = "# <<< inkloop sync <<<"
_LEGACY_GITIGNORE_CONTENT = """# Inkloop local SQLite index and transient files (auto-rebuilt from text store)
task.db
task.db-journal
task.db-wal
task.db-shm
sync.local.json
.sync.lock
*.tmp
"""
INKLOOP_GITIGNORE_BLOCK = f"""{GITIGNORE_BLOCK_START}
# Inkloop local SQLite index and transient files (auto-rebuilt from text store)
task.db
task.db-journal
task.db-wal
task.db-shm
sync.local.json
.sync.lock
*.tmp
{GITIGNORE_BLOCK_END}
"""

_UID_LOCK = threading.Lock()
_LAST_UID_MS = 0
_SYNC_LOCK_GUARD = threading.Lock()
_SYNC_THREAD_LOCKS: dict = {}


def generate_uid(prefix: str) -> str:
    """Generate a globally unique, lexicographically time-ordered, filesystem-safe UID."""
    global _LAST_UID_MS
    with _UID_LOCK:
        now_ms = time.time_ns() // 1_000_000
        if now_ms <= _LAST_UID_MS:
            now_ms = _LAST_UID_MS + 1
        _LAST_UID_MS = now_ms
    return f"{prefix}_{now_ms:013d}_{secrets.token_hex(4)}"


def _thread_lock_for(lock_path: Path) -> threading.RLock:
    key = str(lock_path.parent.resolve() / lock_path.name)
    with _SYNC_LOCK_GUARD:
        lock = _SYNC_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SYNC_THREAD_LOCKS[key] = lock
        return lock


def backfill_missing_uids(conn: sqlite3.Connection) -> bool:
    """Ensure task_uid and all entity uids are populated; returns True if any row was updated."""
    changed = False
    task_row = conn.execute("SELECT task_uid FROM task WHERE id=1").fetchone()
    if task_row is not None and not (task_row["task_uid"] or ""):
        conn.execute("UPDATE task SET task_uid=? WHERE id=1", (secrets.token_hex(16),))
        changed = True
    for table, prefix in (
        ("node", "n"),
        ("comment", "c"),
        ("reply", "r"),
        ("artifact", "a"),
        ("artifact_revision", "ar"),
    ):
        rows = conn.execute(f"SELECT id FROM {table} WHERE uid='' OR uid IS NULL ORDER BY id ASC").fetchall()
        for row in rows:
            conn.execute(f"UPDATE {table} SET uid=? WHERE id=?", (generate_uid(prefix), row["id"]))
            changed = True
    return changed


def encode_json_document(data: dict) -> str:
    """Encode a structured record deterministically for clean Git diffs."""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


_MARKER_LINE_RE = re.compile(r"^\\*(?:<<<<<<<|=======|>>>>>>>|\|\|\|\|\|\|\|)(?:$| )")
_ESCAPED_MARKER_LINE_RE = re.compile(r"^\\+(?:<<<<<<<|=======|>>>>>>>|\|\|\|\|\|\|\|)(?:$| )")
_BODY_ENCODING_ESCAPED_MARKERS = "escaped-markers"


def encode_md_document(meta: dict, body: str) -> str:
    """Encode metadata as sorted JSON frontmatter followed by raw multiline Markdown body.

    If ``body`` itself contains literal Git conflict marker blocks (e.g. inside a Markdown
    example), reversibly escape only those marker lines so real Git merge conflicts remain
    unambiguously detectable while user content round-trips losslessly.
    """
    out_meta = {k: v for k, v in meta.items() if k != "body_encoding"}
    encoded_body = body
    if body and find_conflict_marker_ranges(body):
        out_meta["body_encoding"] = _BODY_ENCODING_ESCAPED_MARKERS
        lines = body.replace("\r\n", "\n").split("\n")
        encoded_body = "\n".join(("\\" + line if _MARKER_LINE_RE.match(line) else line) for line in lines)
    front = json.dumps(out_meta, ensure_ascii=False, indent=2, sort_keys=True)
    if encoded_body == "":
        return f"---\n{front}\n---\n"
    return f"---\n{front}\n---\n{encoded_body}\n"


def decode_md_document(text: str) -> tuple:
    """Parse a JSON-frontmatter + raw Markdown document losslessly."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise ValueError("缺少合法的 Frontmatter 起始标记 '---'")
    lines = normalized.split("\n")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("缺少 Frontmatter 结束标记 '---'")
    front_raw = "\n".join(lines[1:end_idx])
    meta = json.loads(front_raw)
    if not isinstance(meta, dict):
        raise ValueError("Frontmatter 必须是 JSON 对象")
    rest = "\n".join(lines[end_idx + 1 :])
    if rest.endswith("\n"):
        rest = rest[:-1]
    encoding = meta.get("body_encoding")
    if encoding == _BODY_ENCODING_ESCAPED_MARKERS and rest:
        rest = "\n".join(
            (line[1:] if _ESCAPED_MARKER_LINE_RE.match(line) else line) for line in rest.split("\n")
        )
    elif encoding is not None and encoding != _BODY_ENCODING_ESCAPED_MARKERS:
        raise ValueError(f"不支持的正文编码：{encoding!r}")
    return meta, rest


def find_conflict_marker_ranges(text: str) -> list:
    """Detect Git merge conflict marker blocks (2-way and diff3) without false positives on Setext headings."""
    lines = text.replace("\r\n", "\n").split("\n")
    ranges = []
    start_line = None
    saw_mid = False
    for idx, line in enumerate(lines, start=1):
        if line == "<<<<<<<" or line.startswith("<<<<<<< "):
            if start_line is not None:
                ranges.append((start_line, idx - 1))
            start_line = idx
            saw_mid = False
        elif start_line is not None and line == "=======":
            saw_mid = True
        elif line == ">>>>>>>" or line.startswith(">>>>>>> "):
            if start_line is not None:
                ranges.append((start_line, idx))
                start_line = None
                saw_mid = False
            else:
                ranges.append((idx, idx))
    if start_line is not None:
        ranges.append((start_line, start_line if not saw_mid else len(lines)))
    return ranges


def _best_effort_entity_label(entity_type: str, text: str, stem: str) -> str:
    prefix_map = {
        "node": ("N", "节点"),
        "comment": ("C", "评论"),
        "reply": ("R", "回复"),
        "artifact": ("A", "产物"),
        "artifact_revision": ("AR", "产物版本"),
        "edge": ("", "依赖边"),
        "task": ("", "任务信息"),
        "format": ("", "格式清单"),
    }
    ref_prefix, kind_label = prefix_map.get(entity_type, ("", entity_type))
    if entity_type in ("task", "format"):
        return kind_label
    if entity_type == "edge":
        return f"依赖边 {stem}"
    id_match = re.search(r'"id"\s*:\s*(\d+)', text)
    title_match = re.search(r'"title"\s*:\s*"([^"\n]{1,60})"', text)
    parts = []
    if id_match and ref_prefix in ("N", "C", "R", "A"):
        parts.append(f"{kind_label} {EntityRef(ref_prefix, int(id_match.group(1))).format()}")
    else:
        parts.append(f"{kind_label} {stem}")
    if title_match and title_match.group(1).strip():
        parts.append(title_match.group(1).strip())
    return " · ".join(parts)


def _assign_stable_ids(items: list) -> dict:
    """Deterministically map entity UIDs to positive SQLite integer IDs without collisions."""
    ordered = sorted(
        items,
        key=lambda it: (it["local_id"] if isinstance(it["local_id"], int) and it["local_id"] >= 1 else 10**18, it["uid"]),
    )
    assigned = {}
    used = set()
    deferred = []
    for item in ordered:
        lid = item["local_id"]
        if isinstance(lid, int) and lid >= 1 and lid not in used:
            assigned[item["uid"]] = lid
            used.add(lid)
        else:
            deferred.append(item)
    next_id = 1
    for item in deferred:
        while next_id in used:
            next_id += 1
        assigned[item["uid"]] = next_id
        used.add(next_id)
        next_id += 1
    return assigned


def _any_id_reassigned(prev_id_to_uid: dict, new_uid_to_id: dict) -> bool:
    """Return True if any existing (id -> uid) disappeared or changed, preventing ID reuse across stale sessions."""
    for old_id, old_uid in prev_id_to_uid.items():
        if not old_uid:
            continue
        if new_uid_to_id.get(old_uid) != old_id:
            return True
    return False


def compute_db_content_digest(conn: sqlite3.Connection) -> str:
    """Compute a read-only deterministic SHA-256 digest of all 7 business tables (detects old-CLI/external writes)."""
    task_row = conn.execute("SELECT title, goal, task_uid FROM task WHERE id=1").fetchone()
    payload = {
        "task": [task_row["title"], task_row["goal"], task_row["task_uid"]] if task_row else None,
        "nodes": [
            [
                r["id"],
                r["uid"],
                r["title"],
                r["body"],
                r["status"],
                r["deleted"],
                r["kind"],
                r["requirement_id"],
                r["bound"],
            ]
            for r in conn.execute(
                "SELECT id, uid, title, body, status, deleted, kind, requirement_id, bound FROM node ORDER BY id ASC"
            ).fetchall()
        ],
        "edges": [
            [r["from_id"], r["to_id"], r["relation"]]
            for r in conn.execute("SELECT from_id, to_id, relation FROM node_edge ORDER BY from_id ASC, to_id ASC").fetchall()
        ],
        "comments": [
            [r["id"], r["uid"], r["node_id"], r["body"], r["created"], r["edited"], r["resolved"], r["deleted"]]
            for r in conn.execute(
                "SELECT id, uid, node_id, body, created, edited, resolved, deleted FROM comment ORDER BY id ASC"
            ).fetchall()
        ],
        "replies": [
            [r["id"], r["uid"], r["comment_id"], r["body"], r["created"]]
            for r in conn.execute("SELECT id, uid, comment_id, body, created FROM reply ORDER BY id ASC").fetchall()
        ],
        "artifacts": [
            [
                r["id"],
                r["uid"],
                r["node_id"],
                r["location"],
                r["title"],
                r["category"],
                r["summary"],
                r["freshness"],
                r["stale_reason"],
                r["updated_at"],
                r["updated_by_node"],
            ]
            for r in conn.execute(
                """SELECT id, uid, node_id, location, title, category, summary, freshness,
                          stale_reason, updated_at, updated_by_node
                   FROM artifact ORDER BY id ASC"""
            ).fetchall()
        ],
        "artifact_revisions": [
            [
                r["id"],
                r["uid"],
                r["artifact_id"],
                r["location"],
                r["node_id"],
                r["note"],
                r["created"],
                r["kind"],
                r["version"],
                r["content_sha256"],
            ]
            for r in conn.execute(
                """SELECT id, uid, artifact_id, location, node_id, note, created, kind, version, content_sha256
                   FROM artifact_revision ORDER BY id ASC"""
            ).fetchall()
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class StoreWriteTransaction:
    """Holds rollback journal for multi-file store writes until SQLite commit succeeds."""

    def __init__(self, applied: list, backups: dict, stats: dict, fingerprint: str):
        self._applied = list(applied)
        self._backups = dict(backups)
        self.stats = dict(stats)
        self.fingerprint = fingerprint
        self._rolled_back = False

    def rollback(self) -> None:
        if self._rolled_back:
            return
        self._rolled_back = True
        for target in reversed(self._applied):
            old_bytes = self._backups.get(target)
            try:
                if old_bytes is None:
                    target.unlink()
                else:
                    _atomic_write_bytes(target, old_bytes)
            except OSError:
                pass


def _validate_safe_rel_store_dir(raw: str, project_root: Path) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError("sync.json 中的 store_dir 不能为空")
    cleaned = raw.strip()
    if any(ord(ch) < 32 for ch in cleaned) or "\\" in cleaned:
        raise ValidationError("store_dir 必须是项目内的安全相对路径")
    rel = Path(cleaned)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts:
        raise ValidationError("store_dir 必须是项目内的相对路径，不能包含 '..' 或绝对路径")
    root_resolved = project_root.resolve()
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ForbiddenError(f"同步目录路径包含软链接，已拒绝访问：{cur}")
    resolved = cur.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ForbiddenError("store_dir 超出项目根目录范围，已拒绝访问") from exc
    if resolved == root_resolved:
        raise ValidationError("store_dir 不能直接指向项目根目录，请使用子目录（如 .inkloop/store）")
    return resolved


def _check_not_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ForbiddenError(f"{label} 是软链接，已拒绝访问：{path}")


def _stage_temp_bytes(target: Path, content: bytes) -> Path:
    _check_not_symlink(target.parent, "目标目录")
    _check_not_symlink(target, "目标文件")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return tmp_path
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _atomic_write_bytes(target: Path, content: bytes) -> None:
    tmp_path = _stage_temp_bytes(target, content)
    try:
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _find_git_worktree_root(path: Path) -> Optional[Path]:
    """Return enclosing Git worktree root if path sits inside one, without spawning git."""
    cur = path if path.is_dir() else path.parent
    try:
        cur = cur.resolve()
    except OSError:
        return None
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _is_valid_inkloop_store_dir(store_dir: Path) -> bool:
    """Return True if store_dir contains a parseable Inkloop format.json (or conflicted format.json)."""
    fmt = store_dir / "format.json"
    if not fmt.is_file() or fmt.is_symlink():
        return False
    try:
        text = fmt.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if find_conflict_marker_ranges(text):
        return True
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return (
        isinstance(data, dict)
        and isinstance(data.get("format_version"), int)
        and isinstance(data.get("task_uid"), str)
        and bool(data["task_uid"].strip())
    )


def _file_looks_like_inkloop_entity(rel: str, abs_path: Path) -> bool:
    """Verify file ownership before deleting a managed file from store_dir."""
    if rel == "format.json":
        return _is_valid_inkloop_store_dir(abs_path.parent)
    if rel == "task.md":
        try:
            meta, _ = decode_md_document(abs_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return False
        return isinstance(meta.get("task_uid"), str) and isinstance(meta.get("title"), str)
    parts = rel.split("/", 1)
    if len(parts) != 2 or parts[0] not in _SUBDIR_SPECS:
        return False
    sub_name, fname = parts
    expected_ext, stem_re = _SUBDIR_SPECS[sub_name]
    p = Path(fname)
    if p.suffix != expected_ext or not stem_re.match(p.stem):
        return False
    try:
        text = abs_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if expected_ext == ".md":
        try:
            meta, _ = decode_md_document(text)
        except ValueError:
            return False
        return meta.get("uid") == p.stem
    try:
        data = json.loads(text)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    if sub_name == "edges":
        return f"{data.get('from_uid')}__{data.get('to_uid')}" == p.stem
    return data.get("uid") == p.stem


def _merge_gitignore_block(existing: str) -> str:
    """Insert or update the Inkloop managed block in .inkloop/.gitignore while preserving custom rules."""
    normalized = existing.replace("\r\n", "\n")
    if normalized == _LEGACY_GITIGNORE_CONTENT or normalized.strip() == _LEGACY_GITIGNORE_CONTENT.strip():
        return INKLOOP_GITIGNORE_BLOCK
    start_idx = normalized.find(GITIGNORE_BLOCK_START)
    end_idx = normalized.find(GITIGNORE_BLOCK_END)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        after_end = end_idx + len(GITIGNORE_BLOCK_END)
        if after_end < len(normalized) and normalized[after_end] == "\n":
            after_end += 1
        prefix = normalized[:start_idx]
        suffix = normalized[after_end:]
        return prefix + INKLOOP_GITIGNORE_BLOCK + suffix
    if not normalized.strip():
        return INKLOOP_GITIGNORE_BLOCK
    sep = "\n" if normalized.endswith("\n") else "\n\n"
    if normalized.endswith("\n\n"):
        sep = ""
    return normalized + sep + INKLOOP_GITIGNORE_BLOCK


@dataclass(frozen=True)
class SyncConfig:
    """Resolved text persistence configuration for an Inkloop project."""

    enabled: bool
    mode: str  # "disabled" | "repo" | "external"
    store_dir: Optional[Path]
    store_dir_label: str = ""
    format_version: int = FORMAT_VERSION
    config_path: Optional[Path] = None


class SyncManager:
    """Coordinates Git-friendly text persistence, conflict detection, and SQLite cache rebuild."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.inkloop_dir = self.db_path.parent
        self.project_root = self.inkloop_dir.parent
        self.repo_config_path = self.inkloop_dir / SYNC_CONFIG_NAME
        self.local_config_path = self.inkloop_dir / SYNC_LOCAL_CONFIG_NAME
        self.lock_path = self.inkloop_dir / SYNC_LOCK_NAME
        self.gitignore_path = self.inkloop_dir / ".gitignore"

    def _display_rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.project_root).as_posix()
        except ValueError:
            return str(path)

    @staticmethod
    def _replace_file(src: Path, dst: Path) -> None:
        """Indirection over os.replace to allow deterministic fault-injection testing."""
        os.replace(src, dst)

    def _git_unmerged_conflicts_for_paths(self, targets: list) -> list:
        """Query Git index for unmerged entries (e.g. modify/delete, add/add) under managed paths."""
        if not targets or shutil.which("git") is None:
            return []
        by_root = {}
        for target in targets:
            root = _find_git_worktree_root(target)
            if root is None:
                continue
            try:
                rel = target.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            by_root.setdefault(root, []).append(rel or ".")

        conflicts = []
        seen_paths = set()
        for root, rels in by_root.items():
            try:
                proc = subprocess.run(
                    ["git", "-C", str(root), "ls-files", "-u", "-z", "--", *rels],
                    capture_output=True,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if proc.returncode != 0 or not proc.stdout:
                continue
            for entry in proc.stdout.split(b"\0"):
                if not entry or b"\t" not in entry:
                    continue
                _, raw_rel = entry.split(b"\t", 1)
                git_rel = raw_rel.decode("utf-8", errors="replace")
                abs_path = (root / git_rel).resolve()
                disp = self._display_rel(abs_path)
                if disp in seen_paths:
                    continue
                seen_paths.add(disp)
                entity_type = self._entity_type_for_abs_path(abs_path)
                label = abs_path.stem
                marker_ranges = ()
                if abs_path.is_file() and not abs_path.is_symlink():
                    try:
                        text = abs_path.read_text(encoding="utf-8")
                        label = _best_effort_entity_label(entity_type, text, abs_path.stem)
                        marker_ranges = tuple(find_conflict_marker_ranges(text))
                    except (OSError, UnicodeDecodeError):
                        pass
                reason = (
                    "检测到 Git 合并冲突标记"
                    if marker_ranges
                    else "检测到 Git 未合并冲突条目（如 modify/delete 或 add/add），请解决冲突并执行 git add/rm 后重试"
                )
                conflicts.append(
                    SyncConflict(
                        path=disp,
                        entity_type=entity_type,
                        entity_label=label,
                        lines=marker_ranges,
                        reason=reason,
                    )
                )
        return conflicts

    def _entity_type_for_abs_path(self, abs_path: Path) -> str:
        name = abs_path.name
        if name == SYNC_CONFIG_NAME or name == "format.json":
            return "format"
        if name == "task.md":
            return "task"
        parent_name = abs_path.parent.name
        return self._entity_type_for_rel(f"{parent_name}/{name}")

    def find_git_unmerged_conflicts(self, store_dir: Optional[Path] = None) -> list:
        targets = []
        if self.repo_config_path.exists() or self.inkloop_dir.is_dir():
            targets.append(self.repo_config_path)
        if store_dir is not None and (store_dir.exists() or store_dir.parent.is_dir()):
            targets.append(store_dir)
        return self._git_unmerged_conflicts_for_paths(targets)

    def load_config(self) -> SyncConfig:
        """Load active sync configuration (local external override > committed sync.json > disabled)."""
        if self.local_config_path.exists() or self.local_config_path.is_symlink():
            _check_not_symlink(self.inkloop_dir, ".inkloop 目录")
            _check_not_symlink(self.local_config_path, SYNC_LOCAL_CONFIG_NAME)
            raw = self._read_config_json(self.local_config_path)
            if raw.get("enabled", True):
                ext_raw = raw.get("external_store_dir")
                if not isinstance(ext_raw, str) or not ext_raw.strip():
                    raise ValidationError(f"{self.local_config_path} 缺少有效的 external_store_dir")
                ext_path = Path(ext_raw).expanduser()
                if not ext_path.is_absolute():
                    ext_path = (self.project_root / ext_path).resolve()
                else:
                    ext_path = ext_path.resolve()
                _check_not_symlink(ext_path, "外部同步目录")
                return SyncConfig(
                    enabled=True,
                    mode="external",
                    store_dir=ext_path,
                    store_dir_label=str(ext_path),
                    format_version=int(raw.get("format_version", FORMAT_VERSION)),
                    config_path=self.local_config_path,
                )

        if self.repo_config_path.exists() or self.repo_config_path.is_symlink():
            _check_not_symlink(self.inkloop_dir, ".inkloop 目录")
            _check_not_symlink(self.repo_config_path, SYNC_CONFIG_NAME)
            git_cfg_conflicts = self._git_unmerged_conflicts_for_paths([self.repo_config_path])
            if git_cfg_conflicts:
                raise SyncConflictError(git_cfg_conflicts)
            raw = self._read_config_json(self.repo_config_path)
            if not raw.get("enabled", False):
                return SyncConfig(enabled=False, mode="disabled", store_dir=None, config_path=self.repo_config_path)
            fmt = raw.get("format_version", FORMAT_VERSION)
            if type(fmt) is not int or fmt != FORMAT_VERSION:
                raise ValidationError(f"不支持的文本持久化格式版本：{fmt}（当前仅支持版本 {FORMAT_VERSION}）")
            rel_str = raw.get("store_dir", DEFAULT_STORE_REL)
            store_dir = _validate_safe_rel_store_dir(rel_str, self.project_root)
            return SyncConfig(
                enabled=True,
                mode="repo",
                store_dir=store_dir,
                store_dir_label=self._display_rel(store_dir),
                format_version=fmt,
                config_path=self.repo_config_path,
            )

        return SyncConfig(enabled=False, mode="disabled", store_dir=None)

    def _read_config_json(self, path: Path) -> dict:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValidationError(f"无法读取同步配置 {path}：{exc}") from exc
        ranges = find_conflict_marker_ranges(text)
        if ranges:
            raise SyncConflictError(
                [
                    SyncConflict(
                        path=self._display_rel(path),
                        entity_type="format",
                        entity_label="同步配置",
                        lines=tuple(ranges),
                        reason="检测到 Git 合并冲突标记",
                    )
                ]
            )
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SyncConflictError(
                [
                    SyncConflict(
                        path=self._display_rel(path),
                        entity_type="format",
                        entity_label="同步配置",
                        reason=f"JSON 解析失败：{exc}",
                    )
                ]
            ) from exc
        if not isinstance(data, dict):
            raise ValidationError(f"同步配置格式无效：{path}")
        return data

    def has_sync_config(self) -> bool:
        """Fast check for presence of local or repo sync config file."""
        return (
            self.local_config_path.exists()
            or self.local_config_path.is_symlink()
            or self.repo_config_path.exists()
            or self.repo_config_path.is_symlink()
        )

    def is_enabled(self) -> bool:
        if not self.has_sync_config():
            return False
        return self.load_config().enabled

    def has_store_files(self, cfg: Optional[SyncConfig] = None) -> bool:
        cfg = cfg or self.load_config()
        if not cfg.enabled or cfg.store_dir is None:
            return False
        if not cfg.store_dir.is_dir():
            return False
        return (cfg.store_dir / "format.json").is_file() or (cfg.store_dir / "task.md").is_file()

    def has_initialized_source(self) -> bool:
        """Return True if sync is enabled and a text store directory exists (even if conflicted)."""
        if not (
            self.local_config_path.exists()
            or self.local_config_path.is_symlink()
            or self.repo_config_path.exists()
            or self.repo_config_path.is_symlink()
        ):
            return False
        try:
            cfg = self.load_config()
        except SyncConflictError:
            return True
        if not cfg.enabled or cfg.store_dir is None:
            return False
        return cfg.store_dir.is_dir() and (
            (cfg.store_dir / "format.json").exists() or (cfg.store_dir / "task.md").exists()
        )

    @contextmanager
    def _exclusive_file_lock(self, lock_path: Path, label: str):
        _check_not_symlink(lock_path.parent, f"{label}目录")
        lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_not_symlink(lock_path, label)
        tlock = _thread_lock_for(lock_path)
        with tlock:
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(str(lock_path), flags, 0o600)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ForbiddenError(f"{label}是软链接，已拒绝访问：{lock_path}") from exc
                raise
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                elif msvcrt is not None:  # pragma: no cover - Windows fallback
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                yield
            finally:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    elif msvcrt is not None:  # pragma: no cover - Windows fallback
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)

    @contextmanager
    def sync_lock(self):
        """Acquire cross-thread and cross-process exclusive lock for this project's sync operations."""
        with self._exclusive_file_lock(self.lock_path, "同步锁文件"):
            yield

    @contextmanager
    def store_lock(self, store_dir: Optional[Path]):
        """Acquire cross-project exclusive lock keyed by canonical store_dir path without polluting Git."""
        if store_dir is None:
            yield
            return
        digest = hashlib.sha256(str(store_dir.resolve()).encode("utf-8")).hexdigest()[:32]
        uid_part = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
        lock_dir = Path(tempfile.gettempdir()) / f"inkloop-store-locks{uid_part}"
        with self._exclusive_file_lock(lock_dir / f"{digest}.lock", "共享目录同步锁"):
            yield

    def _collect_managed_files(self, store_dir: Path) -> list:
        """Return sorted list of (rel_posix, abs_path) ONLY for Inkloop-owned store files."""
        _check_not_symlink(store_dir, "文本持久化目录")
        if not store_dir.is_dir():
            return []
        entries = []
        for top_name in ("format.json", "task.md"):
            p = store_dir / top_name
            if p.exists() or p.is_symlink():
                _check_not_symlink(p, f"同步文件 {top_name}")
                if p.is_file():
                    entries.append((top_name, p))
        for sub_name in STORE_SUBDIRS:
            sub_dir = store_dir / sub_name
            if sub_dir.is_symlink():
                raise ForbiddenError(f"同步子目录是软链接，已拒绝访问：{sub_dir}")
            if not sub_dir.is_dir():
                continue
            expected_ext, stem_re = _SUBDIR_SPECS[sub_name]
            for child in sorted(sub_dir.iterdir(), key=lambda x: x.name):
                if child.name.startswith("."):
                    continue
                _check_not_symlink(child, f"同步文件 {sub_name}/{child.name}")
                if child.is_file() and child.suffix == expected_ext and stem_re.match(child.stem):
                    entries.append((f"{sub_name}/{child.name}", child))
        entries.sort(key=lambda item: item[0])
        return entries

    @staticmethod
    def compute_fingerprint_from_map(file_map: dict) -> str:
        hasher = hashlib.sha256()
        for rel in sorted(file_map):
            raw = file_map[rel]
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(str(len(raw)).encode("ascii"))
            hasher.update(b"\0")
            hasher.update(raw)
            hasher.update(b"\0")
        return hasher.hexdigest()

    def compute_store_fingerprint(self, store_dir: Path) -> str:
        files = self._collect_managed_files(store_dir)
        hasher = hashlib.sha256()
        for rel, abs_path in files:
            raw = abs_path.read_bytes()
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(str(len(raw)).encode("ascii"))
            hasher.update(b"\0")
            hasher.update(raw)
            hasher.update(b"\0")
        return hasher.hexdigest()

    def render_store_files(self, conn: sqlite3.Connection, *, backfill: bool = True) -> dict:
        """Render complete deterministic file map {rel_posix: utf8_bytes} from a SQLite connection."""
        if backfill:
            backfill_missing_uids(conn)
        task_row = conn.execute("SELECT title, goal, task_uid FROM task WHERE id=1").fetchone()
        if not task_row:
            raise ValidationError("任务数据库未初始化，无法导出文本持久化层")
        task_uid = str(task_row["task_uid"])
        file_map = {}
        file_map["format.json"] = encode_json_document(
            {"format_version": FORMAT_VERSION, "task_uid": task_uid}
        ).encode("utf-8")
        file_map["task.md"] = encode_md_document(
            {"task_uid": task_uid, "title": task_row["title"]},
            task_row["goal"] or "",
        ).encode("utf-8")

        node_uid_by_id = {}
        node_rows = conn.execute(
            "SELECT id, uid, title, body, status, deleted, kind, requirement_id, bound FROM node ORDER BY id ASC"
        ).fetchall()
        for r in node_rows:
            node_uid_by_id[r["id"]] = r["uid"]

        for r in node_rows:
            req_uid = node_uid_by_id.get(r["requirement_id"]) if r["requirement_id"] is not None else None
            meta = {
                "bound": bool(r["bound"]),
                "deleted": bool(r["deleted"]),
                "id": int(r["id"]),
                "kind": r["kind"],
                "requirement_uid": req_uid,
                "status": r["status"],
                "title": r["title"],
                "uid": r["uid"],
            }
            file_map[f"nodes/{r['uid']}.md"] = encode_md_document(meta, r["body"] or "").encode("utf-8")

        for r in conn.execute("SELECT from_id, to_id, relation FROM node_edge ORDER BY from_id, to_id").fetchall():
            from_uid = node_uid_by_id.get(r["from_id"])
            to_uid = node_uid_by_id.get(r["to_id"])
            if not from_uid or not to_uid:
                continue
            edge_data = {"from_uid": from_uid, "relation": r["relation"], "to_uid": to_uid}
            file_map[f"edges/{from_uid}__{to_uid}.json"] = encode_json_document(edge_data).encode("utf-8")

        comment_uid_by_id = {}
        comment_rows = conn.execute(
            "SELECT id, uid, node_id, body, created, edited, resolved, deleted FROM comment ORDER BY id ASC"
        ).fetchall()
        for r in comment_rows:
            comment_uid_by_id[r["id"]] = r["uid"]
            meta = {
                "created": r["created"],
                "deleted": bool(r["deleted"]),
                "edited": r["edited"],
                "id": int(r["id"]),
                "node_uid": node_uid_by_id[r["node_id"]],
                "resolved": bool(r["resolved"]),
                "uid": r["uid"],
            }
            file_map[f"comments/{r['uid']}.md"] = encode_md_document(meta, r["body"] or "").encode("utf-8")

        for r in conn.execute("SELECT id, uid, comment_id, body, created FROM reply ORDER BY id ASC").fetchall():
            meta = {
                "comment_uid": comment_uid_by_id[r["comment_id"]],
                "created": r["created"],
                "id": int(r["id"]),
                "uid": r["uid"],
            }
            file_map[f"replies/{r['uid']}.md"] = encode_md_document(meta, r["body"] or "").encode("utf-8")

        artifact_uid_by_id = {}
        for r in conn.execute(
            """SELECT id, uid, node_id, location, title, category, summary, freshness,
                      stale_reason, updated_at, updated_by_node
               FROM artifact ORDER BY id ASC"""
        ).fetchall():
            artifact_uid_by_id[r["id"]] = r["uid"]
            data = {
                "category": r["category"] or "",
                "freshness": r["freshness"],
                "id": int(r["id"]),
                "location": r["location"],
                "node_uid": node_uid_by_id.get(r["node_id"]) if r["node_id"] is not None else None,
                "stale_reason": r["stale_reason"] or "",
                "summary": r["summary"] or "",
                "title": r["title"] or "",
                "uid": r["uid"],
                "updated_at": r["updated_at"],
                "updated_by_node_uid": node_uid_by_id.get(r["updated_by_node"])
                if r["updated_by_node"] is not None
                else None,
            }
            file_map[f"artifacts/{r['uid']}.json"] = encode_json_document(data).encode("utf-8")

        for r in conn.execute(
            """SELECT id, uid, artifact_id, location, node_id, note, created, kind, version, content_sha256
               FROM artifact_revision ORDER BY id ASC"""
        ).fetchall():
            data = {
                "artifact_uid": artifact_uid_by_id[r["artifact_id"]],
                "content_sha256": r["content_sha256"] or "",
                "created": r["created"],
                "id": int(r["id"]),
                "kind": r["kind"],
                "location": r["location"],
                "node_uid": node_uid_by_id.get(r["node_id"]) if r["node_id"] is not None else None,
                "note": r["note"] or "",
                "uid": r["uid"],
                "version": r["version"],
            }
            file_map[f"artifact_revisions/{r['uid']}.json"] = encode_json_document(data).encode("utf-8")

        return file_map

    def write_store_files(self, store_dir: Path, desired: dict) -> StoreWriteTransaction:
        """Incrementally, atomically, and recoverably apply multi-file store updates.

        Returns a ``StoreWriteTransaction`` so callers can roll back disk files if a subsequent
        SQLite ``commit()`` fails (e.g. due to a concurrent read lock timeout).
        """
        _check_not_symlink(store_dir, "文本持久化目录")
        store_dir.mkdir(parents=True, exist_ok=True)
        for sub_name in STORE_SUBDIRS:
            sub_dir = store_dir / sub_name
            _check_not_symlink(sub_dir, f"同步子目录 {sub_name}")
            sub_dir.mkdir(exist_ok=True)

        existing = dict(self._collect_managed_files(store_dir))
        to_write = []
        for rel, content in sorted(desired.items()):
            target = store_dir / rel
            if rel in existing:
                try:
                    if target.read_bytes() == content:
                        continue
                except OSError:
                    pass
            to_write.append((rel, target, content))

        to_delete = []
        blocking_unknown = []
        for rel, abs_path in sorted(existing.items()):
            if rel not in desired:
                if _file_looks_like_inkloop_entity(rel, abs_path):
                    to_delete.append((rel, abs_path))
                else:
                    blocking_unknown.append(
                        SyncConflict(
                            path=self._display_rel(abs_path),
                            entity_type=self._entity_type_for_rel(rel),
                            entity_label=abs_path.stem,
                            reason="文件名符合 Inkloop UID 规则但格式损坏或无法确认归属，已保留原文件未删除；请先手工移走或修复后重试",
                        )
                    )
        if blocking_unknown:
            raise SyncConflictError(blocking_unknown)

        fingerprint = self.compute_fingerprint_from_map(desired)
        if not to_write and not to_delete:
            return StoreWriteTransaction([], {}, {"written": 0, "removed": 0, "total": len(desired)}, fingerprint)

        # Phase 1: Stage all temp files and snapshot previous bytes before touching any live file.
        staged = []
        backups = {}
        try:
            for rel, target, content in to_write:
                backups[target] = target.read_bytes() if target.is_file() else None
                tmp_path = _stage_temp_bytes(target, content)
                staged.append((target, tmp_path))
            for rel, target in to_delete:
                backups[target] = target.read_bytes()
        except BaseException:
            for _, tmp_path in staged:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        # Phase 2: Commit swaps & deletions; roll back every applied file on ANY error or interrupt.
        applied = []
        pending_temps = {target: tmp_path for target, tmp_path in staged}
        try:
            for target, tmp_path in staged:
                self._replace_file(tmp_path, target)
                pending_temps.pop(target, None)
                applied.append(target)
            for _, target in to_delete:
                target.unlink()
                applied.append(target)
        except BaseException:
            for tmp_path in pending_temps.values():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            StoreWriteTransaction(applied, backups, {}, fingerprint).rollback()
            raise

        return StoreWriteTransaction(
            applied,
            backups,
            {"written": len(to_write), "removed": len(to_delete), "total": len(desired)},
            fingerprint,
        )

    @staticmethod
    def _write_sync_baseline(conn: sqlite3.Connection, fingerprint: str, task_uid: str, db_digest: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for key, value in (
            ("store_fingerprint", fingerprint),
            ("synced_task_uid", task_uid),
            ("synced_db_digest", db_digest),
            ("last_synced_at", now),
        ):
            conn.execute(
                "INSERT INTO sync_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    @staticmethod
    def _read_db_sync_state(conn: sqlite3.Connection) -> dict:
        task_row = conn.execute("SELECT task_uid, instance_id FROM task WHERE id=1").fetchone()
        meta = {r["key"]: str(r["value"]) for r in conn.execute("SELECT key, value FROM sync_meta").fetchall()}
        return {
            "task_uid": str(task_row["task_uid"] or "") if task_row else "",
            "instance_id": str(task_row["instance_id"] or "") if task_row else "",
            "store_fingerprint": meta.get("store_fingerprint", ""),
            "synced_task_uid": meta.get("synced_task_uid", ""),
            "synced_db_digest": meta.get("synced_db_digest", ""),
        }

    def export_from_connection(
        self,
        conn: sqlite3.Connection,
        store_dir: Path,
        *,
        expected_store_fp: Optional[str] = None,
    ) -> StoreWriteTransaction:
        """Export current SQLite connection state to store_dir with CAS check and rollbackable journal."""
        if expected_store_fp is not None:
            git_conflicts = self.find_git_unmerged_conflicts(store_dir)
            if git_conflicts:
                raise SyncConflictError(git_conflicts)
            live_fp = self.compute_store_fingerprint(store_dir) if store_dir.is_dir() else ""
            if live_fp != expected_store_fp:
                raise ConflictError(
                    "导出前检测到文本持久化目录已被其他写入者或 Git 操作更新，已中止本次写入以防覆盖新变更，请重试",
                    code="sync_store_changed",
                )
        desired = self.render_store_files(conn)
        task_row = conn.execute("SELECT task_uid FROM task WHERE id=1").fetchone()
        task_uid = str(task_row["task_uid"])
        db_digest = compute_db_content_digest(conn)
        tx = self.write_store_files(store_dir, desired)
        try:
            actual_fp = self.compute_store_fingerprint(store_dir)
            if actual_fp != tx.fingerprint:
                raise ValidationError("导出后检测到文本持久化目录仍包含未清理文件，请检查同步目录后重试")
            self._write_sync_baseline(conn, tx.fingerprint, task_uid, db_digest)
        except BaseException:
            tx.rollback()
            raise
        return tx

    def scan_conflicts_only(self, store_dir: Path) -> list:
        """Quickly scan store_dir for Git conflict markers and Git unmerged index entries."""
        conflicts = self.find_git_unmerged_conflicts(store_dir)
        seen = {c.path for c in conflicts}
        for rel, abs_path in self._collect_managed_files(store_dir):
            disp = self._display_rel(abs_path)
            if disp in seen:
                continue
            entity_type = self._entity_type_for_rel(rel)
            try:
                text = abs_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                conflicts.append(
                    SyncConflict(
                        path=disp,
                        entity_type=entity_type,
                        entity_label=abs_path.stem,
                        reason=f"无法按 UTF-8 读取文件：{exc}",
                    )
                )
                continue
            ranges = find_conflict_marker_ranges(text)
            if ranges:
                conflicts.append(
                    SyncConflict(
                        path=disp,
                        entity_type=entity_type,
                        entity_label=_best_effort_entity_label(entity_type, text, abs_path.stem),
                        lines=tuple(ranges),
                        reason="检测到 Git 合并冲突标记",
                    )
                )
        return conflicts

    @staticmethod
    def _entity_type_for_rel(rel: str) -> str:
        if rel == "format.json":
            return "format"
        if rel == "task.md":
            return "task"
        prefix = rel.split("/", 1)[0]
        mapping = {
            "nodes": "node",
            "edges": "edge",
            "comments": "comment",
            "replies": "reply",
            "artifacts": "artifact",
            "artifact_revisions": "artifact_revision",
        }
        return mapping.get(prefix, "unknown")

    def load_and_validate_store(self, store_dir: Path) -> dict:
        """Load, parse, and fully validate the text store; raises SyncConflictError on any conflict."""
        if not store_dir.is_dir():
            raise ValidationError(f"文本持久化目录不存在：{store_dir}")
        managed = self._collect_managed_files(store_dir)
        by_rel = dict(managed)
        conflicts = self.find_git_unmerged_conflicts(store_dir)
        unmerged_paths = {c.path for c in conflicts}

        if "format.json" not in by_rel and self._display_rel(store_dir / "format.json") not in unmerged_paths:
            conflicts.append(
                SyncConflict(
                    path=self._display_rel(store_dir / "format.json"),
                    entity_type="format",
                    entity_label="格式清单",
                    reason="缺少 format.json",
                )
            )
        if "task.md" not in by_rel and self._display_rel(store_dir / "task.md") not in unmerged_paths:
            conflicts.append(
                SyncConflict(
                    path=self._display_rel(store_dir / "task.md"),
                    entity_type="task",
                    entity_label="任务信息",
                    reason="缺少 task.md",
                )
            )

        texts = {}
        for rel, abs_path in managed:
            disp = self._display_rel(abs_path)
            entity_type = self._entity_type_for_rel(rel)
            try:
                text = abs_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                if disp not in unmerged_paths:
                    conflicts.append(
                        SyncConflict(
                            path=disp,
                            entity_type=entity_type,
                            entity_label=abs_path.stem,
                            reason=f"无法按 UTF-8 读取文件：{exc}",
                        )
                    )
                continue
            ranges = find_conflict_marker_ranges(text)
            if ranges:
                # Replace generic Git unmerged entry with line-accurate conflict marker entry if present.
                conflicts = [c for c in conflicts if c.path != disp]
                conflicts.append(
                    SyncConflict(
                        path=disp,
                        entity_type=entity_type,
                        entity_label=_best_effort_entity_label(entity_type, text, abs_path.stem),
                        lines=tuple(ranges),
                        reason="检测到 Git 合并冲突标记",
                    )
                )
                continue
            texts[rel] = text

        parsed = {
            "format": None,
            "task": None,
            "nodes": [],
            "edges": [],
            "comments": [],
            "replies": [],
            "artifacts": [],
            "artifact_revisions": [],
        }

        for rel, text in sorted(texts.items()):
            abs_path = by_rel[rel]
            disp = self._display_rel(abs_path)
            entity_type = self._entity_type_for_rel(rel)
            stem = abs_path.stem
            try:
                if rel == "format.json":
                    data = json.loads(text)
                    if not isinstance(data, dict):
                        raise ValueError("format.json 必须是 JSON 对象")
                    if data.get("format_version") != FORMAT_VERSION:
                        raise ValueError(f"不支持的格式版本：{data.get('format_version')}")
                    t_uid = data.get("task_uid")
                    if not isinstance(t_uid, str) or not t_uid.strip():
                        raise ValueError("缺少有效的 task_uid")
                    parsed["format"] = {"format_version": FORMAT_VERSION, "task_uid": t_uid.strip()}
                elif rel == "task.md":
                    meta, goal = decode_md_document(text)
                    title = meta.get("title")
                    t_uid = meta.get("task_uid")
                    if not isinstance(title, str) or not title.strip():
                        raise ValueError("task.md 缺少有效的 title")
                    if not isinstance(t_uid, str) or not t_uid.strip():
                        raise ValueError("task.md 缺少有效的 task_uid")
                    parsed["task"] = {"task_uid": t_uid.strip(), "title": title.strip(), "goal": goal}
                elif entity_type == "node":
                    meta, body = decode_md_document(text)
                    rec = self._validate_node_record(meta, body, stem)
                    rec["_path"] = disp
                    parsed["nodes"].append(rec)
                elif entity_type == "edge":
                    data = json.loads(text)
                    rec = self._validate_edge_record(data, stem)
                    rec["_path"] = disp
                    parsed["edges"].append(rec)
                elif entity_type == "comment":
                    meta, body = decode_md_document(text)
                    rec = self._validate_comment_record(meta, body, stem)
                    rec["_path"] = disp
                    parsed["comments"].append(rec)
                elif entity_type == "reply":
                    meta, body = decode_md_document(text)
                    rec = self._validate_reply_record(meta, body, stem)
                    rec["_path"] = disp
                    parsed["replies"].append(rec)
                elif entity_type == "artifact":
                    data = json.loads(text)
                    rec = self._validate_artifact_record(data, stem)
                    rec["_path"] = disp
                    parsed["artifacts"].append(rec)
                elif entity_type == "artifact_revision":
                    data = json.loads(text)
                    rec = self._validate_artifact_revision_record(data, stem)
                    rec["_path"] = disp
                    parsed["artifact_revisions"].append(rec)
            except (ValueError, KeyError, TypeError) as exc:
                conflicts.append(
                    SyncConflict(
                        path=disp,
                        entity_type=entity_type,
                        entity_label=_best_effort_entity_label(entity_type, text, stem),
                        reason=f"文件解析或字段校验失败：{exc}",
                    )
                )

        if conflicts:
            raise SyncConflictError(conflicts)

        if parsed["format"]["task_uid"] != parsed["task"]["task_uid"]:
            conflicts.append(
                SyncConflict(
                    path=self._display_rel(store_dir / "task.md"),
                    entity_type="task",
                    entity_label="任务信息",
                    reason="task.md 与 format.json 的 task_uid 不一致",
                )
            )

        # Cross-entity semantic validation
        nodes_by_uid = {}
        for rec in parsed["nodes"]:
            if rec["uid"] in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="node",
                        entity_label=f"节点 {rec['uid']}",
                        reason="节点 UID 重复",
                    )
                )
            nodes_by_uid[rec["uid"]] = rec

        for rec in parsed["nodes"]:
            if rec["requirement_uid"] is not None and rec["requirement_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="node",
                        entity_label=f"节点 {rec['title']}",
                        reason=f"引用的所属需求节点不存在：{rec['requirement_uid']}",
                    )
                )

        edge_pairs = {}
        for rec in parsed["edges"]:
            pair = (rec["from_uid"], rec["to_uid"])
            if rec["from_uid"] not in nodes_by_uid or rec["to_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="edge",
                        entity_label=f"依赖边 {rec['from_uid']} -> {rec['to_uid']}",
                        reason="依赖边引用了不存在的节点",
                    )
                )
            elif pair in edge_pairs:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="edge",
                        entity_label=f"依赖边 {rec['from_uid']} -> {rec['to_uid']}",
                        reason=f"与 {edge_pairs[pair]['_path']} 重复定义了同一条边",
                    )
                )
            else:
                edge_pairs[pair] = rec

        # Exact DAG cycle edge detection via Tarjan's Strongly Connected Components
        if not conflicts:
            cycle_edges = self._find_live_dag_cycle_edges(nodes_by_uid, parsed["edges"])
            for edge_rec in cycle_edges:
                conflicts.append(
                    SyncConflict(
                        path=edge_rec["_path"],
                        entity_type="edge",
                        entity_label=f"依赖边 {edge_rec['from_uid']} -> {edge_rec['to_uid']}",
                        reason="并发合并引入了 DAG 循环依赖，请删除其中一条冲突边文件后重试",
                    )
                )

        comments_by_uid = {}
        for rec in parsed["comments"]:
            if rec["node_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="comment",
                        entity_label=f"评论 {rec['uid']}",
                        reason=f"评论引用的节点不存在：{rec['node_uid']}",
                    )
                )
            comments_by_uid[rec["uid"]] = rec

        for rec in parsed["replies"]:
            if rec["comment_uid"] not in comments_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="reply",
                        entity_label=f"回复 {rec['uid']}",
                        reason=f"回复引用的评论不存在：{rec['comment_uid']}",
                    )
                )

        artifacts_by_uid = {}
        artifact_targets = {}
        for rec in parsed["artifacts"]:
            if rec["node_uid"] is not None and rec["node_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="artifact",
                        entity_label=f"产物 {rec['location']}",
                        reason=f"产物引用的节点不存在：{rec['node_uid']}",
                    )
                )
            if rec["updated_by_node_uid"] is not None and rec["updated_by_node_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="artifact",
                        entity_label=f"产物 {rec['location']}",
                        reason=f"产物同步来源节点不存在：{rec['updated_by_node_uid']}",
                    )
                )
            target_key = (rec["node_uid"] or "", rec["location"])
            if target_key in artifact_targets:
                other = artifact_targets[target_key]
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="artifact",
                        entity_label=f"产物 {rec['location']}",
                        reason=f"与 {other['_path']} 重复关联了同一路径（{rec['location']}），请合并或删除重复条目",
                    )
                )
            else:
                artifact_targets[target_key] = rec
            artifacts_by_uid[rec["uid"]] = rec

        for rec in parsed["artifact_revisions"]:
            if rec["artifact_uid"] not in artifacts_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="artifact_revision",
                        entity_label=f"产物版本 {rec['uid']}",
                        reason=f"演进记录引用的全局产物不存在：{rec['artifact_uid']}",
                    )
                )
            if rec["node_uid"] is not None and rec["node_uid"] not in nodes_by_uid:
                conflicts.append(
                    SyncConflict(
                        path=rec["_path"],
                        entity_type="artifact_revision",
                        entity_label=f"产物版本 {rec['uid']}",
                        reason=f"演进记录引用的节点不存在：{rec['node_uid']}",
                    )
                )

        if conflicts:
            raise SyncConflictError(conflicts)

        return parsed

    @staticmethod
    def _find_live_dag_cycle_edges(nodes_by_uid: dict, edges: list) -> list:
        """Return ONLY edges that belong to a directed cycle via iterative Tarjan SCC."""
        live_nodes = sorted(uid for uid, rec in nodes_by_uid.items() if not rec["deleted"])
        live_set = set(live_nodes)
        live_edges = [e for e in edges if e["from_uid"] in live_set and e["to_uid"] in live_set]
        adj = {uid: [] for uid in live_nodes}
        for e in live_edges:
            adj[e["from_uid"]].append(e["to_uid"])

        index_counter = 0
        indices = {}
        lowlink = {}
        on_stack = set()
        tarjan_stack = []
        scc_by_node = {}
        scc_sizes = {}

        for start in live_nodes:
            if start in indices:
                continue
            call_stack = [(start, 0)]
            while call_stack:
                v, next_i = call_stack[-1]
                if next_i == 0 and v not in indices:
                    indices[v] = lowlink[v] = index_counter
                    index_counter += 1
                    tarjan_stack.append(v)
                    on_stack.add(v)
                neighbors = adj[v]
                if next_i < len(neighbors):
                    call_stack[-1] = (v, next_i + 1)
                    w = neighbors[next_i]
                    if w not in indices:
                        call_stack.append((w, 0))
                    elif w in on_stack:
                        if indices[w] < lowlink[v]:
                            lowlink[v] = indices[w]
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        if lowlink[v] < lowlink[parent]:
                            lowlink[parent] = lowlink[v]
                    if lowlink[v] == indices[v]:
                        comp_id = len(scc_sizes)
                        comp = []
                        while True:
                            member = tarjan_stack.pop()
                            on_stack.remove(member)
                            scc_by_node[member] = comp_id
                            comp.append(member)
                            if member == v:
                                break
                        scc_sizes[comp_id] = len(comp)

        return [
            e
            for e in live_edges
            if e["from_uid"] == e["to_uid"]
            or (
                scc_by_node.get(e["from_uid"]) == scc_by_node.get(e["to_uid"])
                and scc_sizes.get(scc_by_node.get(e["from_uid"], -1), 0) > 1
            )
        ]

    @staticmethod
    def _validate_uid(value, stem: str) -> str:
        if not isinstance(value, str) or not UID_RE.match(value):
            raise ValueError(f"无效的 uid：{value!r}")
        if value != stem:
            raise ValueError(f"文件名 {stem} 与 uid {value} 不一致")
        return value

    @staticmethod
    def _validate_local_id(value) -> int:
        if type(value) is not int or value < 1:
            raise ValueError(f"无效的 id：{value!r}")
        return value

    def _validate_node_record(self, meta: dict, body: str, stem: str) -> dict:
        uid = self._validate_uid(meta.get("uid"), stem)
        local_id = self._validate_local_id(meta.get("id"))
        title = meta.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("节点 title 不能为空")
        status = NodeStatus.parse(meta.get("status")).value
        kind = meta.get("kind")
        if kind not in tuple(item.value for item in NodeKind):
            raise ValueError(f"无效的节点类型：{kind!r}")
        req_uid = meta.get("requirement_uid")
        if req_uid is not None and (not isinstance(req_uid, str) or not UID_RE.match(req_uid)):
            raise ValueError(f"无效的 requirement_uid：{req_uid!r}")
        bound = meta.get("bound")
        deleted = meta.get("deleted")
        if type(bound) is not bool or type(deleted) is not bool:
            raise ValueError("bound 与 deleted 必须是布尔值")
        return {
            "uid": uid,
            "local_id": local_id,
            "title": title.strip(),
            "body": body,
            "status": status,
            "kind": kind,
            "requirement_uid": req_uid,
            "bound": bound,
            "deleted": deleted,
        }

    def _validate_edge_record(self, data: dict, stem: str) -> dict:
        if not isinstance(data, dict):
            raise ValueError("边文件必须是 JSON 对象")
        from_uid = data.get("from_uid")
        to_uid = data.get("to_uid")
        if not isinstance(from_uid, str) or not UID_RE.match(from_uid):
            raise ValueError(f"无效的 from_uid：{from_uid!r}")
        if not isinstance(to_uid, str) or not UID_RE.match(to_uid):
            raise ValueError(f"无效的 to_uid：{to_uid!r}")
        if from_uid == to_uid:
            raise ValueError("不能将节点连接到自身")
        expected_stem = f"{from_uid}__{to_uid}"
        if stem != expected_stem:
            raise ValueError(f"边文件名 {stem} 与端点 {expected_stem} 不一致")
        relation = EdgeRelation.parse(data.get("relation")).value
        return {"from_uid": from_uid, "to_uid": to_uid, "relation": relation}

    def _validate_comment_record(self, meta: dict, body: str, stem: str) -> dict:
        uid = self._validate_uid(meta.get("uid"), stem)
        local_id = self._validate_local_id(meta.get("id"))
        node_uid = meta.get("node_uid")
        if not isinstance(node_uid, str) or not UID_RE.match(node_uid):
            raise ValueError(f"无效的 node_uid：{node_uid!r}")
        created = meta.get("created")
        if not isinstance(created, str) or not created.strip():
            raise ValueError("评论缺少 created 时间戳")
        edited = meta.get("edited")
        if edited is not None and not isinstance(edited, str):
            raise ValueError("评论 edited 字段无效")
        resolved = meta.get("resolved")
        deleted = meta.get("deleted")
        if type(resolved) is not bool or type(deleted) is not bool:
            raise ValueError("resolved 与 deleted 必须是布尔值")
        return {
            "uid": uid,
            "local_id": local_id,
            "node_uid": node_uid,
            "body": body,
            "created": created,
            "edited": edited,
            "resolved": resolved,
            "deleted": deleted,
        }

    def _validate_reply_record(self, meta: dict, body: str, stem: str) -> dict:
        uid = self._validate_uid(meta.get("uid"), stem)
        local_id = self._validate_local_id(meta.get("id"))
        comment_uid = meta.get("comment_uid")
        if not isinstance(comment_uid, str) or not UID_RE.match(comment_uid):
            raise ValueError(f"无效的 comment_uid：{comment_uid!r}")
        created = meta.get("created")
        if not isinstance(created, str) or not created.strip():
            raise ValueError("回复缺少 created 时间戳")
        return {
            "uid": uid,
            "local_id": local_id,
            "comment_uid": comment_uid,
            "body": body,
            "created": created,
        }

    def _validate_artifact_record(self, data: dict, stem: str) -> dict:
        if not isinstance(data, dict):
            raise ValueError("产物文件必须是 JSON 对象")
        uid = self._validate_uid(data.get("uid"), stem)
        local_id = self._validate_local_id(data.get("id"))
        node_uid = data.get("node_uid")
        if node_uid is not None and (not isinstance(node_uid, str) or not UID_RE.match(node_uid)):
            raise ValueError(f"无效的 node_uid：{node_uid!r}")
        location = data.get("location")
        if not isinstance(location, str) or not location.strip():
            raise ValueError("产物缺少 location")
        freshness = ArtifactFreshness.parse(data.get("freshness", "current")).value
        updated_by_node_uid = data.get("updated_by_node_uid")
        if updated_by_node_uid is not None and (
            not isinstance(updated_by_node_uid, str) or not UID_RE.match(updated_by_node_uid)
        ):
            raise ValueError(f"无效的 updated_by_node_uid：{updated_by_node_uid!r}")
        updated_at = data.get("updated_at")
        if updated_at is not None and not isinstance(updated_at, str):
            raise ValueError("updated_at 必须是字符串或 null")
        for key in ("title", "category", "summary", "stale_reason"):
            val = data.get(key, "")
            if not isinstance(val, str):
                raise ValueError(f"产物 {key} 必须是字符串")
        return {
            "uid": uid,
            "local_id": local_id,
            "node_uid": node_uid,
            "location": location,
            "title": data.get("title", ""),
            "category": data.get("category", ""),
            "summary": data.get("summary", ""),
            "freshness": freshness,
            "stale_reason": data.get("stale_reason", ""),
            "updated_at": updated_at,
            "updated_by_node_uid": updated_by_node_uid,
        }

    def _validate_artifact_revision_record(self, data: dict, stem: str) -> dict:
        if not isinstance(data, dict):
            raise ValueError("产物版本文件必须是 JSON 对象")
        uid = self._validate_uid(data.get("uid"), stem)
        local_id = self._validate_local_id(data.get("id"))
        artifact_uid = data.get("artifact_uid")
        if not isinstance(artifact_uid, str) or not UID_RE.match(artifact_uid):
            raise ValueError(f"无效的 artifact_uid：{artifact_uid!r}")
        node_uid = data.get("node_uid")
        if node_uid is not None and (not isinstance(node_uid, str) or not UID_RE.match(node_uid)):
            raise ValueError(f"无效的 node_uid：{node_uid!r}")
        location = data.get("location")
        if not isinstance(location, str) or not location.strip():
            raise ValueError("产物版本缺少 location")
        kind = data.get("kind", "version")
        if kind not in ("version", "check"):
            raise ValueError(f"无效的版本类型：{kind!r}")
        version = data.get("version")
        if version is not None and type(version) is not int:
            raise ValueError("version 必须是整数或 null")
        created = data.get("created", "")
        if not isinstance(created, str):
            raise ValueError("created 必须是字符串")
        note = data.get("note", "")
        sha256 = data.get("content_sha256", "")
        if not isinstance(note, str) or not isinstance(sha256, str):
            raise ValueError("note 与 content_sha256 必须是字符串")
        return {
            "uid": uid,
            "local_id": local_id,
            "artifact_uid": artifact_uid,
            "location": location,
            "node_uid": node_uid,
            "note": note,
            "created": created,
            "kind": kind,
            "version": version,
            "content_sha256": sha256,
        }

    def check_sync_state(self, db, cfg: SyncConfig) -> dict:
        """Pure read-only inspection of local DB vs text store against the recorded sync baseline.

        Returns a dict with ``state`` in:
        ``"in_sync"`` | ``"cold_clone"`` | ``"local_ahead"`` | ``"store_ahead"`` |
        ``"diverged"`` | ``"store_missing"`` | ``"conflict"``.
        """
        assert cfg.store_dir is not None
        git_conflicts = self.find_git_unmerged_conflicts(cfg.store_dir)
        if git_conflicts:
            return {
                "state": "conflict",
                "store_fp": "",
                "db_fp": "",
                "parsed": None,
                "conflicts": git_conflicts,
                "needs_baseline": False,
                "reason": git_conflicts[0].reason,
            }

        if not self.has_store_files(cfg):
            conflict = SyncConflict(
                path=cfg.store_dir_label or self._display_rel(cfg.store_dir),
                entity_type="format",
                entity_label="同步目录缺失",
                reason=(
                    "已启用文本持久化层，但同步目录缺少有效任务文件（format.json / task.md）；"
                    "请恢复缺失的文本文件，或显式运行 inkloop sync export --force 以本地库初始化文本层，或运行 inkloop sync disable 关闭同步"
                ),
            )
            return {
                "state": "store_missing",
                "store_fp": "",
                "db_fp": "",
                "parsed": None,
                "conflicts": [conflict],
                "needs_baseline": False,
                "reason": conflict.reason,
            }

        try:
            parsed = self.load_and_validate_store(cfg.store_dir)
        except SyncConflictError as exc:
            return {
                "state": "conflict",
                "store_fp": "",
                "db_fp": "",
                "parsed": None,
                "conflicts": list(exc.conflicts),
                "needs_baseline": False,
                "reason": str(exc),
            }

        store_fp = self.compute_store_fingerprint(cfg.store_dir)
        if not db.exists():
            return {
                "state": "cold_clone",
                "store_fp": store_fp,
                "db_fp": "",
                "parsed": parsed,
                "conflicts": [],
                "needs_baseline": False,
                "reason": "尚未生成本地 .inkloop/task.db，可运行 inkloop sync 或 inkloop sync import 重建",
            }

        conn = db.connect()
        try:
            meta = self._read_db_sync_state(conn)
            current_db_digest = compute_db_content_digest(conn)
            has_baseline = bool(meta["store_fingerprint"] and meta["synced_task_uid"] and meta["synced_db_digest"])
            if not has_baseline:
                rendered_fp = self.compute_fingerprint_from_map(self.render_store_files(conn, backfill=False))
                if rendered_fp == store_fp and meta["task_uid"] == parsed["task"]["task_uid"]:
                    return {
                        "state": "in_sync",
                        "store_fp": store_fp,
                        "db_fp": meta["store_fingerprint"],
                        "parsed": parsed,
                        "conflicts": [],
                        "needs_baseline": True,
                        "reason": "",
                    }
                conflict = SyncConflict(
                    path=self._display_rel(self.db_path),
                    entity_type="task",
                    entity_label="本地任务库分歧",
                    reason=(
                        "当前目录已有独立的本地任务库且缺少同步基线，与文本持久化层内容不一致，已保留本地库原样；"
                        "请显式选择：运行 inkloop sync import --force（以文本层覆盖本地库）或 inkloop sync export --force（以本地库覆盖文本层）"
                    ),
                )
                return {
                    "state": "diverged",
                    "store_fp": store_fp,
                    "db_fp": meta["store_fingerprint"],
                    "parsed": parsed,
                    "conflicts": [conflict],
                    "needs_baseline": False,
                    "reason": conflict.reason,
                }

            store_task_uid = parsed["task"]["task_uid"]
            if meta["task_uid"] != store_task_uid or meta["synced_task_uid"] != store_task_uid:
                conflict = SyncConflict(
                    path=self._display_rel(self.db_path),
                    entity_type="task",
                    entity_label="任务标识不匹配",
                    reason=(
                        "文本持久化层的 task_uid 与本地任务库不一致，已保留本地库原样；"
                        "请显式运行 inkloop sync import --force（改用文本层任务）或 inkloop sync export --force（以本地库覆盖文本层）"
                    ),
                )
                return {
                    "state": "diverged",
                    "store_fp": store_fp,
                    "db_fp": meta["store_fingerprint"],
                    "parsed": parsed,
                    "conflicts": [conflict],
                    "needs_baseline": False,
                    "reason": conflict.reason,
                }

            db_changed = current_db_digest != meta["synced_db_digest"]
            store_changed = store_fp != meta["store_fingerprint"]
            if not db_changed and not store_changed:
                return {
                    "state": "in_sync",
                    "store_fp": store_fp,
                    "db_fp": meta["store_fingerprint"],
                    "parsed": parsed,
                    "conflicts": [],
                    "needs_baseline": False,
                    "reason": "",
                }
            if db_changed and not store_changed:
                return {
                    "state": "local_ahead",
                    "store_fp": store_fp,
                    "db_fp": meta["store_fingerprint"],
                    "parsed": parsed,
                    "conflicts": [],
                    "needs_baseline": False,
                    "reason": "本地任务库有未导出的修改，可运行 inkloop sync 或 inkloop sync export 写入文本层",
                }
            if not db_changed and store_changed:
                return {
                    "state": "store_ahead",
                    "store_fp": store_fp,
                    "db_fp": meta["store_fingerprint"],
                    "parsed": parsed,
                    "conflicts": [],
                    "needs_baseline": False,
                    "reason": "文本持久化层有未导入的远端更新，可运行 inkloop sync 或 inkloop sync import 更新本地库",
                }
            conflict = SyncConflict(
                path=self._display_rel(self.db_path),
                entity_type="task",
                entity_label="本地与文本层双边修改",
                reason=(
                    "本地任务库与文本持久化层自上次同步后均发生了变更，已拒绝静默覆盖；"
                    "请显式选择：运行 inkloop sync import --force（以文本层为准）或 inkloop sync export --force（以本地库为准）"
                ),
            )
            return {
                "state": "diverged",
                "store_fp": store_fp,
                "db_fp": meta["store_fingerprint"],
                "parsed": parsed,
                "conflicts": [conflict],
                "needs_baseline": False,
                "reason": conflict.reason,
            }
        finally:
            conn.close()

    def import_into_connection(self, conn: sqlite3.Connection, parsed: dict, fingerprint: str) -> dict:
        """Replace SQLite content atomically from validated store data, rotating instance_id on ID reassignment."""
        prev_task = conn.execute("SELECT task_uid, instance_id FROM task WHERE id=1").fetchone()
        prev_task_uid = str(prev_task["task_uid"] or "") if prev_task else ""
        prev_instance_id = str(prev_task["instance_id"] or "") if prev_task else ""

        prev_nodes = {}
        prev_node_uids = {}
        for r in conn.execute("SELECT * FROM node").fetchall():
            prev_node_uids[r["id"]] = r["uid"]
        prev_incoming_edges = {}
        for r in conn.execute("SELECT from_id, to_id, relation FROM node_edge").fetchall():
            src_u = prev_node_uids.get(r["from_id"])
            dst_u = prev_node_uids.get(r["to_id"])
            if src_u and dst_u:
                prev_incoming_edges.setdefault(dst_u, []).append((src_u, r["relation"]))
        for r in conn.execute("SELECT * FROM node").fetchall():
            if r["uid"]:
                prev_nodes[r["uid"]] = (
                    (
                        r["title"],
                        r["body"],
                        r["status"],
                        bool(r["deleted"]),
                        r["kind"],
                        prev_node_uids.get(r["requirement_id"]) if r["requirement_id"] is not None else None,
                        bool(r["bound"]),
                        tuple(sorted(prev_incoming_edges.get(r["uid"], ()))),
                    ),
                    int(r["revision"]),
                )

        prev_comment_uids = {}
        for r in conn.execute("SELECT id, uid FROM comment").fetchall():
            prev_comment_uids[r["id"]] = r["uid"]
        prev_reply_uids = {}
        prev_replies_by_comment = {}
        for r in conn.execute("SELECT id, comment_id, uid, body, created FROM reply").fetchall():
            prev_reply_uids[r["id"]] = r["uid"]
            cu = prev_comment_uids.get(r["comment_id"])
            if cu:
                prev_replies_by_comment.setdefault(cu, []).append((r["uid"], r["body"], r["created"]))
        prev_comments = {}
        for r in conn.execute("SELECT * FROM comment").fetchall():
            if r["uid"]:
                prev_comments[r["uid"]] = (
                    (
                        prev_node_uids.get(r["node_id"]),
                        r["body"],
                        r["created"],
                        r["edited"],
                        bool(r["resolved"]),
                        bool(r["deleted"]),
                        tuple(sorted(prev_replies_by_comment.get(r["uid"], ()))),
                    ),
                    int(r["revision"]),
                )

        prev_art_uids = {}
        for r in conn.execute("SELECT id, uid FROM artifact").fetchall():
            prev_art_uids[r["id"]] = r["uid"]
        prev_rev_uids = {}
        prev_art_revs = {}
        for r in conn.execute("SELECT * FROM artifact_revision").fetchall():
            prev_rev_uids[r["id"]] = r["uid"]
            au = prev_art_uids.get(r["artifact_id"])
            if au:
                prev_art_revs.setdefault(au, []).append(
                    (
                        r["uid"],
                        r["location"],
                        prev_node_uids.get(r["node_id"]) if r["node_id"] is not None else None,
                        r["note"],
                        r["created"],
                        r["kind"],
                        r["version"],
                        r["content_sha256"],
                    )
                )
        prev_artifacts = {}
        for r in conn.execute("SELECT * FROM artifact").fetchall():
            if r["uid"]:
                prev_artifacts[r["uid"]] = (
                    (
                        prev_node_uids.get(r["node_id"]) if r["node_id"] is not None else None,
                        r["location"],
                        r["title"],
                        r["category"],
                        r["summary"],
                        r["freshness"],
                        r["stale_reason"],
                        r["updated_at"],
                        prev_node_uids.get(r["updated_by_node"]) if r["updated_by_node"] is not None else None,
                        tuple(sorted(prev_art_revs.get(r["uid"], ()))),
                    ),
                    int(r["revision"]),
                )

        node_ids = _assign_stable_ids(parsed["nodes"])
        comment_ids = _assign_stable_ids(parsed["comments"])
        # Assign reply IDs strictly in chronological (created, uid) order so merged concurrent replies
        # never invert chronological order or falsely re-open pending status.
        ordered_replies = sorted(parsed["replies"], key=lambda it: (it["created"], it["uid"]))
        reply_ids = {rec["uid"]: idx for idx, rec in enumerate(ordered_replies, start=1)}
        artifact_ids = _assign_stable_ids(parsed["artifacts"])
        rev_ids = _assign_stable_ids(parsed["artifact_revisions"])

        id_reassigned = any(
            (
                _any_id_reassigned(prev_node_uids, node_ids),
                _any_id_reassigned(prev_comment_uids, comment_ids),
                _any_id_reassigned(prev_reply_uids, reply_ids),
                _any_id_reassigned(prev_art_uids, artifact_ids),
                _any_id_reassigned(prev_rev_uids, rev_ids),
            )
        )

        new_incoming_edges = {}
        for e in parsed["edges"]:
            new_incoming_edges.setdefault(e["to_uid"], []).append((e["from_uid"], e["relation"]))
        new_replies_by_comment = {}
        for r in parsed["replies"]:
            new_replies_by_comment.setdefault(r["comment_uid"], []).append((r["uid"], r["body"], r["created"]))
        new_art_revs = {}
        for r in parsed["artifact_revisions"]:
            new_art_revs.setdefault(r["artifact_uid"], []).append(
                (
                    r["uid"],
                    r["location"],
                    r["node_uid"],
                    r["note"],
                    r["created"],
                    r["kind"],
                    r["version"],
                    r["content_sha256"],
                )
            )

        task_data = parsed["task"]
        if (
            prev_task_uid
            and prev_task_uid == task_data["task_uid"]
            and prev_instance_id
            and not id_reassigned
        ):
            instance_id = prev_instance_id
        else:
            instance_id = secrets.token_hex(16)

        conn.execute("DELETE FROM artifact_revision")
        conn.execute("DELETE FROM artifact")
        conn.execute("DELETE FROM reply")
        conn.execute("DELETE FROM comment")
        conn.execute("DELETE FROM node_edge")
        conn.execute("UPDATE node SET requirement_id=NULL")
        conn.execute("DELETE FROM node")
        conn.execute("DELETE FROM task")

        conn.execute(
            "INSERT INTO task(id, title, goal, instance_id, task_uid) VALUES(1, ?, ?, ?, ?)",
            (task_data["title"], task_data["goal"], instance_id, task_data["task_uid"]),
        )

        for rec in sorted(parsed["nodes"], key=lambda it: node_ids[it["uid"]]):
            nid = node_ids[rec["uid"]]
            sig = (
                rec["title"],
                rec["body"],
                rec["status"],
                rec["deleted"],
                rec["kind"],
                rec["requirement_uid"],
                rec["bound"],
                tuple(sorted(new_incoming_edges.get(rec["uid"], ()))),
            )
            prev = prev_nodes.get(rec["uid"])
            rev = 0 if prev is None else (prev[1] if prev[0] == sig else prev[1] + 1)
            conn.execute(
                """INSERT INTO node(id, uid, title, body, status, revision, deleted, kind, requirement_id, bound)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
                (
                    nid,
                    rec["uid"],
                    rec["title"],
                    rec["body"],
                    rec["status"],
                    rev,
                    1 if rec["deleted"] else 0,
                    rec["kind"],
                    1 if rec["bound"] else 0,
                ),
            )
        for rec in parsed["nodes"]:
            if rec["requirement_uid"] is not None:
                conn.execute(
                    "UPDATE node SET requirement_id=? WHERE id=?",
                    (node_ids[rec["requirement_uid"]], node_ids[rec["uid"]]),
                )

        for e in sorted(parsed["edges"], key=lambda it: (node_ids[it["from_uid"]], node_ids[it["to_uid"]])):
            conn.execute(
                "INSERT INTO node_edge(from_id, to_id, relation) VALUES(?, ?, ?)",
                (node_ids[e["from_uid"]], node_ids[e["to_uid"]], e["relation"]),
            )

        for rec in sorted(parsed["comments"], key=lambda it: comment_ids[it["uid"]]):
            cid = comment_ids[rec["uid"]]
            sig = (
                rec["node_uid"],
                rec["body"],
                rec["created"],
                rec["edited"],
                rec["resolved"],
                rec["deleted"],
                tuple(sorted(new_replies_by_comment.get(rec["uid"], ()))),
            )
            prev = prev_comments.get(rec["uid"])
            rev = 0 if prev is None else (prev[1] if prev[0] == sig else prev[1] + 1)
            conn.execute(
                """INSERT INTO comment(id, uid, node_id, body, created, edited, resolved, deleted, revision)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cid,
                    rec["uid"],
                    node_ids[rec["node_uid"]],
                    rec["body"],
                    rec["created"],
                    rec["edited"],
                    1 if rec["resolved"] else 0,
                    1 if rec["deleted"] else 0,
                    rev,
                ),
            )

        for rec in sorted(parsed["replies"], key=lambda it: reply_ids[it["uid"]]):
            conn.execute(
                "INSERT INTO reply(id, uid, comment_id, body, created) VALUES(?, ?, ?, ?, ?)",
                (
                    reply_ids[rec["uid"]],
                    rec["uid"],
                    comment_ids[rec["comment_uid"]],
                    rec["body"],
                    rec["created"],
                ),
            )

        for rec in sorted(parsed["artifacts"], key=lambda it: artifact_ids[it["uid"]]):
            aid = artifact_ids[rec["uid"]]
            sig = (
                rec["node_uid"],
                rec["location"],
                rec["title"],
                rec["category"],
                rec["summary"],
                rec["freshness"],
                rec["stale_reason"],
                rec["updated_at"],
                rec["updated_by_node_uid"],
                tuple(sorted(new_art_revs.get(rec["uid"], ()))),
            )
            prev = prev_artifacts.get(rec["uid"])
            rev = 0 if prev is None else (prev[1] if prev[0] == sig else prev[1] + 1)
            conn.execute(
                """INSERT INTO artifact(id, uid, node_id, location, title, category, summary, freshness,
                                        stale_reason, updated_at, updated_by_node, revision)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    aid,
                    rec["uid"],
                    node_ids[rec["node_uid"]] if rec["node_uid"] is not None else None,
                    rec["location"],
                    rec["title"],
                    rec["category"],
                    rec["summary"],
                    rec["freshness"],
                    rec["stale_reason"],
                    rec["updated_at"],
                    node_ids[rec["updated_by_node_uid"]] if rec["updated_by_node_uid"] is not None else None,
                    rev,
                ),
            )

        for rec in sorted(parsed["artifact_revisions"], key=lambda it: rev_ids[it["uid"]]):
            conn.execute(
                """INSERT INTO artifact_revision(id, uid, artifact_id, location, node_id, note, created,
                                                 kind, version, content_sha256)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rev_ids[rec["uid"]],
                    rec["uid"],
                    artifact_ids[rec["artifact_uid"]],
                    rec["location"],
                    node_ids[rec["node_uid"]] if rec["node_uid"] is not None else None,
                    rec["note"],
                    rec["created"],
                    rec["kind"],
                    rec["version"],
                    rec["content_sha256"],
                ),
            )

        db_digest = compute_db_content_digest(conn)
        self._write_sync_baseline(conn, fingerprint, task_data["task_uid"], db_digest)
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise ValidationError("重建本地 SQLite 索引时检测到外键约束异常")
        return {
            "nodes": len(parsed["nodes"]),
            "edges": len(parsed["edges"]),
            "comments": len(parsed["comments"]),
            "replies": len(parsed["replies"]),
            "artifacts": len(parsed["artifacts"]),
            "artifact_revisions": len(parsed["artifact_revisions"]),
            "fingerprint": fingerprint,
            "instance_rotated": id_reassigned,
        }

    def ensure_inkloop_gitignore(self) -> None:
        _check_not_symlink(self.inkloop_dir, ".inkloop 目录")
        self.inkloop_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_not_symlink(self.gitignore_path, ".inkloop/.gitignore")
        existing = ""
        if self.gitignore_path.is_file():
            existing = self.gitignore_path.read_text(encoding="utf-8")
        merged = _merge_gitignore_block(existing).encode("utf-8")
        if self.gitignore_path.is_file():
            try:
                if self.gitignore_path.read_bytes() == merged:
                    return
            except OSError:
                pass
        _atomic_write_bytes(self.gitignore_path, merged)

    def check_root_gitignore_warning(self, cfg: SyncConfig) -> str:
        """Warn whenever root .gitignore ignores .inkloop/ in repo mode (since .inkloop/sync.json lives there)."""
        if not cfg.enabled or cfg.mode != "repo" or cfg.store_dir is None:
            return ""
        root_gi = self.project_root / ".gitignore"
        if not root_gi.is_file() or root_gi.is_symlink():
            return ""
        try:
            lines = [line.strip() for line in root_gi.read_text(encoding="utf-8").splitlines()]
        except OSError:
            return ""
        ignores_inkloop_dir = any(line in (".inkloop", ".inkloop/", "/.inkloop", "/.inkloop/") for line in lines)
        ignores_inkloop_glob = any(line in (".inkloop/*", "/.inkloop/*") for line in lines)
        unignores_sync_json = any(
            line in ("!.inkloop/sync.json", "!/ .inkloop/sync.json", "!/.inkloop/sync.json")
            for line in lines
        )
        if ignores_inkloop_dir:
            return (
                "项目根 .gitignore 忽略了整个 .inkloop/ 目录，会导致 .inkloop/sync.json 无法提交（新克隆后无法自动识别同步目录）；"
                "请删除根 .gitignore 中的 .inkloop/（改由 .inkloop/.gitignore 仅忽略 task.db），"
                "或改写为 .inkloop/* 配合 !.inkloop/.gitignore 与 !.inkloop/sync.json（若使用默认目录还需 !.inkloop/store/）。"
            )
        if ignores_inkloop_glob and not unignores_sync_json:
            return (
                "项目根 .gitignore 匹配了 .inkloop/* 但未放行 !.inkloop/sync.json，新克隆仓库将无法自动识别同步配置；"
                "请在根 .gitignore 中添加 !.inkloop/.gitignore 与 !.inkloop/sync.json（若使用默认目录还需 !.inkloop/store/）。"
            )
        return ""

    @staticmethod
    def _ensure_safe_target_dir_for_enable(target_dir: Path) -> bool:
        """Return True if target_dir is already a valid Inkloop store; refuse non-empty unmanaged dirs."""
        if not target_dir.exists():
            return False
        _check_not_symlink(target_dir, "文本持久化目录")
        if not target_dir.is_dir():
            raise ValidationError(f"目标路径不是目录：{target_dir}")
        if _is_valid_inkloop_store_dir(target_dir):
            return True
        if any(target_dir.iterdir()):
            raise ValidationError(
                f"目标目录非空且不是有效的 Inkloop 文本持久化目录，已拒绝接管以防误删现有文件：{target_dir}"
            )
        return False

    def enable(
        self,
        db,
        *,
        store_dir: Optional[str] = None,
        external_dir: Optional[Path] = None,
        source: Optional[str] = None,
    ) -> dict:
        """Enable Git text persistence for this project and perform initial export or rebuild."""
        if store_dir is not None and external_dir is not None:
            raise ValidationError("--dir 和 --external-dir 不能同时使用")
        if source is not None and source not in ("store", "db"):
            raise ValidationError("--source 只能是 store 或 db")
        _check_not_symlink(self.inkloop_dir, ".inkloop 目录")
        self.inkloop_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.sync_lock():
            if external_dir is not None:
                ext_path = Path(external_dir).expanduser()
                if not ext_path.is_absolute():
                    ext_path = (self.project_root / ext_path).resolve()
                else:
                    ext_path = ext_path.resolve()
                _check_not_symlink(ext_path, "外部同步目录")
                target_dir = ext_path
                mode = "external"
                cfg_payload = {
                    "enabled": True,
                    "format_version": FORMAT_VERSION,
                    "external_store_dir": str(ext_path),
                }
                cfg_path = self.local_config_path
            else:
                rel_str = store_dir if store_dir is not None else DEFAULT_STORE_REL
                target_dir = _validate_safe_rel_store_dir(rel_str, self.project_root)
                rel_norm = self._display_rel(target_dir)
                mode = "repo"
                cfg_payload = {
                    "enabled": True,
                    "format_version": FORMAT_VERSION,
                    "store_dir": rel_norm,
                }
                cfg_path = self.repo_config_path

            prev_cfg = self.load_config()
            if (
                prev_cfg.enabled
                and prev_cfg.store_dir is not None
                and prev_cfg.store_dir.resolve() != target_dir.resolve()
                and source != "db"
                and db.exists()
            ):
                # Before switching away from an active sync source, validate & sync any un-imported remote updates
                # so stale SQLite cache is never exported as if it were up to date.
                with self.store_lock(prev_cfg.store_dir):
                    prev_info = self.check_sync_state(db, prev_cfg)
                    if prev_info["state"] in ("conflict", "diverged", "store_missing"):
                        raise SyncConflictError(prev_info["conflicts"])
                    if prev_info["state"] == "store_ahead" and prev_info["parsed"] is not None:
                        db._rebuild_from_parsed(prev_info["parsed"], prev_info["store_fp"])

            with self.store_lock(target_dir):
                store_has_data = self._ensure_safe_target_dir_for_enable(target_dir)
                db_exists = db.exists()
                if not db_exists and not store_has_data:
                    raise ValidationError("当前目录既没有任务数据库也没有现有文本持久化目录，请先运行 inkloop init 任务名称")
                if source == "store" and not store_has_data:
                    raise ValidationError(f"指定了 --source store，但目标目录缺少有效文本持久化数据：{target_dir}")
                if source == "db" and not db_exists:
                    raise ValidationError("指定了 --source db，但本地任务数据库不存在")

                action = "exported"
                stats = {}
                if source == "db" or (db_exists and not store_has_data):
                    if store_has_data:
                        conflicts = self.scan_conflicts_only(target_dir)
                        if conflicts:
                            raise SyncConflictError(conflicts)
                    conn = db.connect()
                    store_tx = None
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        store_tx = self.export_from_connection(conn, target_dir)
                        conn.commit()
                        fingerprint = store_tx.fingerprint
                        stats = store_tx.stats
                    except BaseException:
                        try:
                            conn.rollback()
                        except sqlite3.Error:
                            pass
                        if store_tx is not None:
                            store_tx.rollback()
                        raise
                    finally:
                        conn.close()
                    action = "exported"
                elif source == "store" or (store_has_data and not db_exists):
                    parsed = self.load_and_validate_store(target_dir)
                    fingerprint = self.compute_store_fingerprint(target_dir)
                    stats = db._rebuild_from_parsed(parsed, fingerprint)
                    action = "imported"
                else:
                    # Both exist and no explicit --source given: check if identical; refuse silent overwrite if diverged.
                    parsed = self.load_and_validate_store(target_dir)
                    store_fp = self.compute_store_fingerprint(target_dir)
                    already_same_target = (
                        prev_cfg.enabled
                        and prev_cfg.store_dir is not None
                        and prev_cfg.store_dir.resolve() == target_dir.resolve()
                    )
                    conn = db.connect()
                    try:
                        state = self._read_db_sync_state(conn)
                        current_db_digest = compute_db_content_digest(conn)
                        rendered_fp = self.compute_fingerprint_from_map(self.render_store_files(conn, backfill=False))
                    finally:
                        conn.close()
                    local_unmodified = bool(state["synced_db_digest"]) and current_db_digest == state["synced_db_digest"]
                    same_content = rendered_fp == store_fp and state["task_uid"] == parsed["task"]["task_uid"]
                    same_clean_baseline = (
                        already_same_target
                        and local_unmodified
                        and state["store_fingerprint"] == store_fp
                        and state["synced_task_uid"] == parsed["task"]["task_uid"]
                    )
                    if same_content or same_clean_baseline:
                        if (
                            state["store_fingerprint"] != store_fp
                            or state["synced_task_uid"] != parsed["task"]["task_uid"]
                            or state["synced_db_digest"] != current_db_digest
                        ):
                            conn = db.connect()
                            try:
                                with conn:
                                    conn.execute("BEGIN IMMEDIATE")
                                    self._write_sync_baseline(
                                        conn,
                                        store_fp,
                                        parsed["task"]["task_uid"],
                                        compute_db_content_digest(conn),
                                    )
                            finally:
                                conn.close()
                        fingerprint = store_fp
                        action = "unchanged"
                        stats = {"nodes": len(parsed["nodes"]), "comments": len(parsed["comments"])}
                    else:
                        dir_flag = f" --external-dir {target_dir}" if mode == "external" else (
                            f" --dir {self._display_rel(target_dir)}" if store_dir is not None else ""
                        )
                        raise ValidationError(
                            f"本地数据库与现有文本持久化目录（{target_dir}）内容不一致，已拒绝静默覆盖。"
                            f"如需以文本层为准请运行 inkloop sync enable{dir_flag} --source store，"
                            f"如需以本地数据库为准请运行 inkloop sync enable{dir_flag} --source db。"
                        )

                self.ensure_inkloop_gitignore()
                _atomic_write_bytes(cfg_path, encode_json_document(cfg_payload).encode("utf-8"))
                if mode == "repo" and self.local_config_path.exists() and not self.local_config_path.is_symlink():
                    self.local_config_path.unlink()

            cfg = self.load_config()
            return {
                "enabled": True,
                "mode": cfg.mode,
                "action": action,
                "store_dir": cfg.store_dir_label,
                "config_path": self._display_rel(cfg_path),
                "fingerprint": fingerprint,
                "stats": stats,
                "gitignore_warning": self.check_root_gitignore_warning(cfg),
            }

    def _safe_remove_managed_store(self, store_dir: Path) -> tuple:
        """Delete ONLY verified Inkloop-managed files and empty dirs; never rmtree unmanaged files."""
        _check_not_symlink(store_dir, "文本持久化目录")
        if not _is_valid_inkloop_store_dir(store_dir):
            raise ValidationError(f"目标目录缺少有效的 Inkloop format.json，拒绝删除非托管目录：{store_dir}")
        removed_files = 0
        for rel, abs_path in self._collect_managed_files(store_dir):
            if _file_looks_like_inkloop_entity(rel, abs_path):
                abs_path.unlink()
                removed_files += 1
        for sub_name in STORE_SUBDIRS:
            sub_dir = store_dir / sub_name
            if sub_dir.is_dir() and not sub_dir.is_symlink():
                try:
                    sub_dir.rmdir()
                except OSError:
                    pass
        removed_dir = False
        try:
            store_dir.rmdir()
            removed_dir = True
        except OSError:
            removed_dir = False
        return removed_files, removed_dir

    def disable(self, db=None, *, remove_store: bool = False) -> dict:
        """Disable text persistence safely: materialize valid store into task.db first so no data is lost."""
        with self.sync_lock():
            cfg = self.load_config()
            removed_store = False
            removed_files = 0
            materialized = False
            store_dir = cfg.store_dir

            with self.store_lock(store_dir if cfg.enabled else None):
                if cfg.enabled and store_dir is not None and self.has_store_files(cfg):
                    if db is None:
                        raise ValidationError("停用同步时缺少数据库上下文")
                    info = self.check_sync_state(db, cfg)
                    if info["state"] in ("cold_clone", "store_ahead") and info["parsed"] is not None:
                        db._rebuild_from_parsed(info["parsed"], info["store_fp"])
                        materialized = True
                    elif info["state"] in ("conflict", "diverged"):
                        if remove_store:
                            raise SyncConflictError(info["conflicts"])
                        # Without --remove-store, allow detaching while preserving both local DB and store.

                if self.local_config_path.exists():
                    _check_not_symlink(self.local_config_path, SYNC_LOCAL_CONFIG_NAME)
                    self.local_config_path.unlink()
                if self.repo_config_path.exists():
                    _check_not_symlink(self.repo_config_path, SYNC_CONFIG_NAME)
                    self.repo_config_path.unlink()

                if db is not None and db.exists():
                    conn = db.connect()
                    try:
                        with conn:
                            conn.execute("BEGIN IMMEDIATE")
                            conn.execute(
                                "DELETE FROM sync_meta WHERE key IN ('store_fingerprint', 'synced_task_uid', 'synced_db_digest')"
                            )
                    finally:
                        conn.close()

                if remove_store and store_dir is not None and store_dir.is_dir():
                    removed_files, removed_store = self._safe_remove_managed_store(store_dir)

            return {
                "enabled": False,
                "materialized_db": materialized,
                "removed_store": removed_store,
                "removed_files": removed_files,
                "store_dir": cfg.store_dir_label,
            }

    def status(self, db) -> dict:
        """Inspect sync configuration, direction state, conflicts, and entity counts without mutating data."""
        try:
            cfg = self.load_config()
        except SyncConflictError as exc:
            return {
                "enabled": True,
                "mode": "conflict",
                "state": "conflict",
                "store_dir": "",
                "db_exists": db.exists(),
                "store_exists": False,
                "in_sync": False,
                "conflicts": [c.to_dict() for c in exc.conflicts],
                "error": str(exc),
            }

        if not cfg.enabled or cfg.store_dir is None:
            return {
                "enabled": False,
                "mode": "disabled",
                "state": "disabled",
                "store_dir": "",
                "db_exists": db.exists(),
                "store_exists": False,
                "in_sync": False,
                "conflicts": [],
            }

        info = self.check_sync_state(db, cfg)
        parsed = info["parsed"]
        counts = {}
        if parsed is not None:
            counts = {
                "nodes": len(parsed["nodes"]),
                "edges": len(parsed["edges"]),
                "comments": len(parsed["comments"]),
                "replies": len(parsed["replies"]),
                "artifacts": len(parsed["artifacts"]),
                "artifact_revisions": len(parsed["artifact_revisions"]),
            }

        return {
            "enabled": True,
            "mode": cfg.mode,
            "state": info["state"],
            "store_dir": cfg.store_dir_label,
            "db_exists": db.exists(),
            "store_exists": self.has_store_files(cfg),
            "in_sync": info["state"] == "in_sync",
            "local_ahead": info["state"] == "local_ahead",
            "store_ahead": info["state"] in ("store_ahead", "cold_clone"),
            "diverged": info["state"] == "diverged",
            "store_fingerprint": info["store_fp"],
            "db_fingerprint": info["db_fp"],
            "counts": counts,
            "conflicts": [c.to_dict() for c in info["conflicts"]],
            "reason": info["reason"],
            "gitignore_warning": self.check_root_gitignore_warning(cfg),
        }

    def sync(self, db) -> dict:
        """Smart explicit sync: auto-imports on cold_clone/store_ahead, auto-exports on local_ahead, blocks divergence."""
        with self.sync_lock():
            cfg = self.load_config()
            if not cfg.enabled or cfg.store_dir is None:
                raise ValidationError("当前项目尚未启用文本持久化层，请先运行 inkloop sync enable")
            with self.store_lock(cfg.store_dir):
                info = self.check_sync_state(db, cfg)
                state = info["state"]
                if state in ("conflict", "store_missing", "diverged"):
                    raise SyncConflictError(info["conflicts"])
                if state == "in_sync":
                    if info["needs_baseline"] and info["parsed"] is not None:
                        conn = db.connect()
                        try:
                            with conn:
                                conn.execute("BEGIN IMMEDIATE")
                                self._write_sync_baseline(
                                    conn,
                                    info["store_fp"],
                                    info["parsed"]["task"]["task_uid"],
                                    compute_db_content_digest(conn),
                                )
                        finally:
                            conn.close()
                    return {
                        "action": "noop",
                        "state": "in_sync",
                        "store_dir": cfg.store_dir_label,
                        "fingerprint": info["store_fp"],
                    }
                if state in ("cold_clone", "store_ahead"):
                    counts = db._rebuild_from_parsed(info["parsed"], info["store_fp"])
                    return {
                        "action": "imported",
                        "state": state,
                        "store_dir": cfg.store_dir_label,
                        **counts,
                    }
                # state == "local_ahead"
                return self._export_locked(db, cfg, expected_fp=info["store_fp"])

    def import_store(self, db, *, force: bool = False) -> dict:
        """Explicitly import text store into local SQLite index.

        Refuses to overwrite un-exported local DB edits unless ``force=True``.
        Always validates store integrity and refuses unresolved conflicts.
        """
        with self.sync_lock():
            cfg = self.load_config()
            if not cfg.enabled or cfg.store_dir is None:
                raise ValidationError("当前项目尚未启用文本持久化层，请先运行 inkloop sync enable")
            with self.store_lock(cfg.store_dir):
                info = self.check_sync_state(db, cfg)
                state = info["state"]
                if state in ("conflict", "store_missing"):
                    raise SyncConflictError(info["conflicts"])
                if not force:
                    if state == "local_ahead":
                        raise SyncConflictError(
                            [
                                SyncConflict(
                                    path=self._display_rel(self.db_path),
                                    entity_type="task",
                                    entity_label="本地存在未导出修改",
                                    reason=(
                                        "本地任务库包含尚未导出到文本层的修改，普通导入已拒绝覆盖；"
                                        "请先运行 inkloop sync export 导出本地改动，或确认放弃本地改动时运行 inkloop sync import --force"
                                    ),
                                )
                            ]
                        )
                    if state == "diverged":
                        raise SyncConflictError(info["conflicts"])
                    if state == "in_sync" and not info["needs_baseline"]:
                        return {
                            "action": "noop",
                            "state": "in_sync",
                            "store_dir": cfg.store_dir_label,
                            "fingerprint": info["store_fp"],
                        }
                counts = db._rebuild_from_parsed(info["parsed"], info["store_fp"])
                return {
                    "action": "imported",
                    "state": state,
                    "store_dir": cfg.store_dir_label,
                    **counts,
                }

    def _export_locked(self, db, cfg: SyncConfig, *, expected_fp: Optional[str]) -> dict:
        assert cfg.store_dir is not None
        conn = db.connect()
        store_tx = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            store_tx = self.export_from_connection(conn, cfg.store_dir, expected_store_fp=expected_fp)
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if store_tx is not None:
                store_tx.rollback()
            raise
        finally:
            conn.close()
        self.ensure_inkloop_gitignore()
        return {
            "action": "exported",
            "store_dir": cfg.store_dir_label,
            "fingerprint": store_tx.fingerprint,
            **store_tx.stats,
        }

    def export(self, db, *, force: bool = False) -> dict:
        """Explicitly export local SQLite database into the configured text store.

        Normal export refuses to overwrite un-imported remote updates or diverged state.
        ``force=True`` explicitly overrides a diverged/missing/broken store from local DB while still
        refusing active Git merge conflicts, non-empty unmanaged directories, and corrupt UID-named files.
        """
        with self.sync_lock():
            cfg = self.load_config()
            if not cfg.enabled or cfg.store_dir is None:
                raise ValidationError("当前项目尚未启用文本持久化层，请先运行 inkloop sync enable")
            if not db.exists():
                raise ValidationError("本地任务数据库不存在，请先运行 inkloop init 或 inkloop sync import")

            with self.store_lock(cfg.store_dir):
                expected_fp = None
                if force:
                    self._ensure_safe_target_dir_for_enable(cfg.store_dir)
                    if cfg.store_dir.is_dir():
                        conflicts = self.scan_conflicts_only(cfg.store_dir)
                        if conflicts:
                            raise SyncConflictError(conflicts)
                else:
                    info = self.check_sync_state(db, cfg)
                    state = info["state"]
                    if state in ("conflict", "store_missing", "diverged"):
                        raise SyncConflictError(info["conflicts"])
                    if state == "store_ahead":
                        raise SyncConflictError(
                            [
                                SyncConflict(
                                    path=cfg.store_dir_label or self._display_rel(cfg.store_dir),
                                    entity_type="task",
                                    entity_label="待导入远端更新",
                                    reason=(
                                        "文本持久化层包含尚未导入本地库的远端更新，普通导出已拒绝覆盖；"
                                        "请先运行 inkloop sync import 导入远端更新，或确认以本地库覆盖时运行 inkloop sync export --force"
                                    ),
                                )
                            ]
                        )
                    expected_fp = info["store_fp"]

                return self._export_locked(db, cfg, expected_fp=expected_fp)
