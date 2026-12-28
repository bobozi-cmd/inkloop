"""Explicit user-level project registry and multi-project runtime context manager."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
from typing import Optional, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

from .db import Database
from .domain import ForbiddenError, NotFoundError, ServiceUnavailableError, ValidationError
from .files import ArtifactFileService
from .models import TaskService

REGISTRY_ENV = "INKLOOP_REGISTRY"
DEFAULT_REGISTRY_REL = Path(".inkloop") / "projects.json"
REGISTRY_VERSION = 1
PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
SLUG_BAD_RE = re.compile(r"[^a-z0-9_-]+")
_LOCK_MAP_GUARD = threading.Lock()
_THREAD_LOCKS: dict = {}


def _same_path(a: Path, b: Path) -> bool:
    """Compare two paths by string equality or underlying filesystem identity (dev/inode)."""
    if a == b:
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _thread_lock_for(lock_path: Path) -> threading.RLock:
    key = str(lock_path.parent.resolve() / lock_path.name)
    with _LOCK_MAP_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


def default_registry_path(home_dir: Optional[Path] = None) -> Path:
    """Return the user-level registry file path (env INKLOOP_REGISTRY overrides default)."""
    if home_dir is None:
        env_path = os.environ.get(REGISTRY_ENV, "").strip()
        if env_path:
            return Path(env_path).expanduser()
        base = Path.home().expanduser().resolve()
    else:
        base = Path(home_dir).expanduser().resolve()
    return base / DEFAULT_REGISTRY_REL


def format_short_path(path: Path, home_dir: Optional[Path] = None) -> str:
    """Shorten paths under the user's home directory using a leading '~'."""
    resolved = Path(path).resolve()
    home = (Path.home() if home_dir is None else Path(home_dir)).expanduser().resolve()
    try:
        rel = resolved.relative_to(home)
        return "~" if str(rel) == "." else "~/" + rel.as_posix()
    except ValueError:
        return str(resolved)


def clean_alias(raw: Optional[str]) -> str:
    """Validate and normalize an optional single-line display alias."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValidationError("项目别名必须是字符串")
    cleaned = raw.strip()
    if len(cleaned) > 64 or any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError("项目别名必须是 64 字以内的单行文本")
    return cleaned


def make_project_id(resolved_path: Path) -> str:
    """Derive a stable, URL-safe, opaque-suffixed identifier from a normalized project path."""
    digest = hashlib.sha256(str(resolved_path).encode("utf-8")).hexdigest()
    raw_name = (resolved_path.name or "").lower()
    slug = SLUG_BAD_RE.sub("-", raw_name).strip("-_")[:24].strip("-_")
    if slug and slug[0].isalnum():
        return f"{slug}-{digest[:6]}"
    return f"proj-{digest[:8]}"


@dataclass(frozen=True)
class ProjectEntry:
    """A single registered (or ephemeral startup) Inkloop project."""

    id: str
    path: Path
    alias: str = ""
    added_at: str = ""
    registered: bool = True
    db_file: Optional[Path] = None

    @property
    def name(self) -> str:
        return self.path.name or str(self.path)

    @property
    def db_path(self) -> Path:
        return self.db_file if self.db_file is not None else (self.path / ".inkloop" / "task.db")

    def to_record(self) -> dict:
        return {
            "id": self.id,
            "path": str(self.path),
            "alias": self.alias,
            "added_at": self.added_at,
        }


def compute_display_labels(entries: Sequence[ProjectEntry], home_dir: Optional[Path] = None) -> dict:
    """Compute minimal disambiguated display names for a list of projects.

    Returns ``{project_id: (display_name, disambiguated)}``.
    Entries with an explicit alias always display the alias (``disambiguated=False``).
    Entries without an alias share a basename group; colliding basenames add parent
    directory segments from right to left until every item in the collision group is unique.
    """
    result = {}
    by_basename = {}
    for entry in entries:
        if entry.alias:
            result[entry.id] = (entry.alias, False)
        else:
            by_basename.setdefault(entry.name, []).append(entry)

    for basename, group in by_basename.items():
        if len(group) == 1:
            result[group[0].id] = (basename, False)
            continue

        segs_by_id = {}
        for entry in group:
            parts = [p for p in entry.path.parts if p not in ("/", "\\", "")]
            segs_by_id[entry.id] = parts or [entry.name]

        pending = list(group)
        depth = 2
        max_depth = max(len(segs) for segs in segs_by_id.values())
        while pending and depth <= max_depth:
            candidates = {}
            for entry in pending:
                segs = segs_by_id[entry.id]
                label = "/".join(segs[-depth:]) if len(segs) >= depth else "/".join(segs)
                candidates.setdefault(label, []).append(entry)
            next_pending = []
            for label, items in candidates.items():
                if len(items) == 1:
                    result[items[0].id] = (label, True)
                else:
                    next_pending.extend(items)
            pending = next_pending
            depth += 1

        for entry in pending:
            result[entry.id] = (format_short_path(entry.path, home_dir=home_dir), True)

    return result


class ProjectRegistry:
    """Manages ~/.inkloop/projects.json with atomic writes and symlink safety."""

    def __init__(self, path: Optional[Path] = None, home_dir: Optional[Path] = None):
        self.home_dir = (Path.home() if home_dir is None else Path(home_dir)).expanduser().resolve()
        if path is not None:
            self.path = Path(path).expanduser()
        else:
            self.path = default_registry_path(home_dir=home_dir)
        self.lock_path = self.path.parent / (self.path.name + ".lock")

    def _check_safe_paths(self, for_write: bool = False) -> None:
        parent = self.path.parent
        if parent.is_symlink():
            raise ForbiddenError(f"{parent} 是软链接，已拒绝访问项目登记册")
        if parent.exists() and not parent.is_dir():
            raise ValidationError(f"{parent} 不是目录，无法读取项目登记册")
        if self.path.is_symlink():
            raise ForbiddenError(f"{self.path} 是软链接，已拒绝访问项目登记册")
        if self.path.exists() and not self.path.is_file():
            raise ValidationError(f"{self.path} 不是普通文件，无法读取项目登记册")
        if for_write:
            if self.lock_path.is_symlink():
                raise ForbiddenError(f"{self.lock_path} 是软链接，已拒绝访问项目登记册锁文件")
            if self.lock_path.exists() and not self.lock_path.is_file():
                raise ValidationError(f"{self.lock_path} 不是普通文件，无法加锁项目登记册")

    @contextmanager
    def _file_lock(self):
        self._check_safe_paths(for_write=True)
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tlock = _thread_lock_for(self.lock_path)
        with tlock:
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(str(self.lock_path), flags, 0o600)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ForbiddenError(f"{self.lock_path} 是软链接，已拒绝访问项目登记册锁文件") from exc
                raise
            try:
                try:
                    os.chmod(self.lock_path, 0o600)
                except OSError:
                    pass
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

    def stat_signature(self) -> tuple:
        if self.path.is_symlink():
            raise ForbiddenError(f"{self.path} 是软链接，已拒绝访问项目登记册")
        try:
            st = self.path.stat()
            return (True, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return (False, 0, 0, 0, 0)

    def load(self) -> list:
        self._check_safe_paths(for_write=False)
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValidationError(f"项目登记册格式损坏，请检查或修复：{self.path}") from exc
        if not isinstance(raw, dict) or raw.get("version") != REGISTRY_VERSION or not isinstance(raw.get("projects"), list):
            raise ValidationError(f"项目登记册格式损坏，请检查或修复：{self.path}")
        entries = []
        by_id = {}
        for item in raw["projects"]:
            if not isinstance(item, dict):
                raise ValidationError(f"项目登记册条目格式无效：{self.path}")
            pid = item.get("id")
            raw_path = item.get("path")
            if not isinstance(pid, str) or not PROJECT_ID_RE.match(pid):
                raise ValidationError(f"项目登记册包含无效的项目编号：{pid}")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValidationError(f"项目登记册包含无效的项目路径：{pid}")
            resolved = Path(raw_path).expanduser().resolve()
            alias = clean_alias(item.get("alias", ""))
            added_at = item.get("added_at") if isinstance(item.get("added_at"), str) else ""

            prev_by_id = by_id.get(pid)
            if prev_by_id is not None:
                if _same_path(prev_by_id.path, resolved) and prev_by_id.alias == alias:
                    continue
                raise ValidationError(
                    f"项目登记册存在冲突：项目编号 {pid} 对应多个冲突条目（{prev_by_id.path} 与 {resolved}），已拒绝覆盖，请先手动修复：{self.path}"
                )

            prev_by_path = next((e for e in entries if _same_path(e.path, resolved)), None)
            if prev_by_path is not None:
                raise ValidationError(
                    f"项目登记册存在冲突：目录 {resolved} 同时映射了多个项目编号（{prev_by_path.id} 与 {pid}），已拒绝覆盖，请先手动修复：{self.path}"
                )

            entry = ProjectEntry(id=pid, path=resolved, alias=alias, added_at=added_at, registered=True)
            entries.append(entry)
            by_id[pid] = entry
        return entries

    def save(self, entries: Sequence[ProjectEntry]) -> None:
        self._check_safe_paths(for_write=True)
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = {
            "version": REGISTRY_VERSION,
            "projects": [entry.to_record() for entry in entries if entry.registered],
        }
        encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".projects-", suffix=".tmp", dir=str(parent))
        tmp_path = Path(tmp_name)
        try:
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise

    def add(self, project_path: Path, alias: Optional[str] = None) -> tuple:
        root = Path(project_path).expanduser().resolve()
        if not root.is_dir():
            raise ValidationError(f"项目目录不存在：{root}")
        db_file = root / ".inkloop" / "task.db"
        if not db_file.is_file():
            raise ValidationError(f"目标目录尚未初始化 Inkloop 任务（缺少 {db_file}），请先运行 inkloop --project {root} init 任务名称")
        cleaned_alias = clean_alias(alias) if alias is not None else None
        with self._file_lock():
            entries = self.load()
            for idx, existing in enumerate(entries):
                if _same_path(existing.path, root):
                    if cleaned_alias is not None and cleaned_alias != existing.alias:
                        updated = ProjectEntry(
                            id=existing.id,
                            path=existing.path,
                            alias=cleaned_alias,
                            added_at=existing.added_at,
                            registered=True,
                        )
                        entries[idx] = updated
                        self.save(entries)
                        return updated, "updated"
                    return existing, "unchanged"
            used_ids = {e.id for e in entries}
            base_id = make_project_id(root)
            pid = base_id
            suffix = 2
            while pid in used_ids:
                pid = f"{base_id[:58]}-{suffix}"
                suffix += 1
            now = datetime.now(timezone.utc).isoformat()
            entry = ProjectEntry(
                id=pid,
                path=root,
                alias=cleaned_alias or "",
                added_at=now,
                registered=True,
            )
            entries.append(entry)
            self.save(entries)
            return entry, "added"

    def remove(self, ref: str) -> ProjectEntry:
        if not isinstance(ref, str) or not ref.strip():
            raise ValidationError("请提供要移除的项目编号或路径")
        key = ref.strip()
        with self._file_lock():
            entries = self.load()
            target_idx = None
            for idx, entry in enumerate(entries):
                if entry.id == key:
                    target_idx = idx
                    break
            if target_idx is None:
                resolved = Path(key).expanduser().resolve()
                for idx, entry in enumerate(entries):
                    if _same_path(entry.path, resolved):
                        target_idx = idx
                        break
            if target_idx is None:
                raise NotFoundError(f"未在项目登记册中找到：{key}")
            removed = entries.pop(target_idx)
            self.save(entries)
            return removed

    def prune(self, dry_run: bool = False) -> list:
        def _run() -> list:
            entries = self.load()
            kept = []
            removed = []
            for entry in entries:
                if entry.path.is_dir() and entry.db_path.is_file():
                    kept.append(entry)
                else:
                    removed.append(entry)
            if removed and not dry_run:
                self.save(kept)
            return removed

        if dry_run:
            return _run()
        with self._file_lock():
            return _run()


class ProjectContext:
    """Holds per-project Database, TaskService, and ArtifactFileService instances."""

    def __init__(self, entry: ProjectEntry):
        self.entry = entry
        self.db = Database(entry.db_path)
        self.service = TaskService(self.db)
        self.files = ArtifactFileService(entry.path)

    def check_available(self) -> tuple:
        if not self.entry.path.is_dir():
            return False, "项目目录不存在"
        if not self.entry.db_path.is_file():
            rel = ".inkloop/task.db" if self.entry.db_file is None else self.entry.db_path.name
            return False, f"缺少 {rel}"
        return True, ""


def _is_sqlite_busy(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        busy_codes = tuple(
            getattr(sqlite3, name)
            for name in ("SQLITE_BUSY", "SQLITE_LOCKED")
            if hasattr(sqlite3, name)
        )
        if code in busy_codes:
            return True
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class ProjectManager:
    """Thread-safe multi-project resolver with automatic registry hot-reload."""

    def __init__(
        self,
        default_db_path: Optional[Path] = None,
        registry: Optional[ProjectRegistry] = None,
        home_dir: Optional[Path] = None,
        probe_timeout: float = 1.0,
    ):
        self.registry = registry
        self.home_dir = (
            registry.home_dir
            if registry is not None
            else (Path.home() if home_dir is None else Path(home_dir)).expanduser().resolve()
        )
        self._probe_timeout = max(0.05, float(probe_timeout))
        self._default_db_path: Optional[Path] = None
        self._default_root: Optional[Path] = None
        if default_db_path is not None:
            self._default_db_path = Path(default_db_path).resolve()
            self._default_root = self._default_db_path.parent.parent
        self._lock = threading.RLock()
        self._registry_sig = None
        self._entries: list = []
        self._entry_by_id: dict = {}
        self._explicit_default_id: Optional[str] = None
        self._pinned_default_id: Optional[str] = None
        self._contexts: dict = {}
        self._title_cache: dict = {}
        self._reload_locked(force=True)
        # Pin the initial default project at startup so removing it later never silently redirects implicit requests.
        self._effective_default_id_locked()

    def _effective_default_id_locked(self) -> Optional[str]:
        if self._explicit_default_id and self._explicit_default_id in self._entry_by_id:
            return self._explicit_default_id
        if self._pinned_default_id:
            return self._pinned_default_id
        for entry in self._entries:
            status, _, _ = self._probe_project_locked(entry)
            if status == "ok":
                self._pinned_default_id = entry.id
                return entry.id
            if status == "busy":
                # Pin and do not skip past a temporarily locked first project to silently route writes elsewhere.
                self._pinned_default_id = entry.id
                return entry.id
        return self._entries[0].id if self._entries else None

    @property
    def default_project_id(self) -> Optional[str]:
        with self._lock:
            self._reload_locked()
            default_id = self._effective_default_id_locked()
            return default_id if (default_id and default_id in self._entry_by_id) else None

    def _reload_locked(self, force: bool = False) -> None:
        if self.registry is not None:
            sig = self.registry.stat_signature()
            if not force and sig == self._registry_sig:
                return
            reg_entries = self.registry.load()
            self._registry_sig = sig
        else:
            if not force and self._entries:
                return
            reg_entries = []

        entries = list(reg_entries)
        explicit_default_id = None

        if self._default_db_path is not None and self._default_root is not None:
            matched = next(
                (
                    e
                    for e in entries
                    if _same_path(e.path, self._default_root) and _same_path(e.db_path, self._default_db_path)
                ),
                None,
            )
            if matched is not None:
                explicit_default_id = matched.id
            else:
                standard_db = self._default_root / ".inkloop" / "task.db"
                id_source = self._default_root if self._default_db_path == standard_db else self._default_db_path
                ephemeral = ProjectEntry(
                    id=make_project_id(id_source),
                    path=self._default_root,
                    alias="",
                    added_at="",
                    registered=False,
                    db_file=self._default_db_path,
                )
                entries.insert(0, ephemeral)
                explicit_default_id = ephemeral.id

        self._entries = entries
        self._entry_by_id = {e.id: e for e in entries}
        self._explicit_default_id = explicit_default_id

        # Evict cached contexts for removed or repointed entries.
        stale_ids = [
            pid
            for pid, ctx in self._contexts.items()
            if pid not in self._entry_by_id
            or not _same_path(self._entry_by_id[pid].path, ctx.entry.path)
            or not _same_path(self._entry_by_id[pid].db_path, ctx.entry.db_path)
        ]
        for pid in stale_ids:
            del self._contexts[pid]

    def _probe_project_locked(self, entry: ProjectEntry) -> tuple:
        """Probe project readability; returns (status, task_title, error) where status in {'ok','busy','unavailable'}.

        Only successful ('ok') probes are cached by (dev, ino, mtime_ns, size) so transient locks or file replacements
        at the same path recover or refresh immediately.
        """
        if not entry.path.is_dir():
            return "unavailable", "", "项目目录不存在"
        db_file = entry.db_path
        if not db_file.is_file():
            rel = ".inkloop/task.db" if entry.db_file is None else db_file.name
            return "unavailable", "", f"缺少 {rel}"
        try:
            st = db_file.stat()
            sig = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return "unavailable", "", "无法访问任务数据库"
        cache_key = str(db_file)
        cached = self._title_cache.get(cache_key)
        if cached is not None and cached[0] == sig:
            return "ok", cached[1], ""
        try:
            db_uri = db_file.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(db_uri, uri=True, timeout=self._probe_timeout)) as conn:
                row = conn.execute("SELECT title FROM task WHERE id=1").fetchone()
                if not row:
                    return "unavailable", "", "任务数据未初始化"
                title = str(row[0] or "")
        except sqlite3.Error as exc:
            if _is_sqlite_busy(exc):
                return "busy", "", "数据库正忙，请稍后重试"
            return "unavailable", "", "无法读取任务数据库"
        self._title_cache[cache_key] = (sig, title)
        return "ok", title, ""

    def _entry_meta(self, entry: ProjectEntry, labels: dict) -> dict:
        display_name, disambiguated = labels.get(entry.id, (entry.name, False))
        return {
            "id": entry.id,
            "name": entry.name,
            "display_name": display_name,
            "disambiguated": disambiguated,
            "alias": entry.alias,
            "path": str(entry.path),
            "short_path": format_short_path(entry.path, home_dir=self.home_dir),
            "registered": entry.registered,
        }

    def list_projects(self) -> dict:
        with self._lock:
            self._reload_locked()
            labels = compute_display_labels(self._entries, home_dir=self.home_dir)
            items = []
            for entry in self._entries:
                status, task_title, error = self._probe_project_locked(entry)
                meta = self._entry_meta(entry, labels)
                meta.update(
                    {
                        "available": status == "ok",
                        "busy": status == "busy",
                        "task_title": task_title,
                        "error": error,
                    }
                )
                items.append(meta)
            default_id = self._effective_default_id_locked()
            return {
                "default_project_id": default_id if (default_id and default_id in self._entry_by_id) else None,
                "projects": items,
            }

    def resolve(self, project_id: Optional[str] = None) -> tuple:
        with self._lock:
            self._reload_locked()
            if project_id is not None:
                if not PROJECT_ID_RE.match(project_id):
                    raise NotFoundError("项目不存在或已从登记册移除", code="project_not_found")
                entry = self._entry_by_id.get(project_id)
                if entry is None:
                    raise NotFoundError("项目不存在或已从登记册移除", code="project_not_found")
            else:
                default_id = self._effective_default_id_locked()
                if default_id and default_id not in self._entry_by_id:
                    raise NotFoundError(
                        "默认项目已从登记册移除，已拒绝未指定项目的请求；请在请求中显式指定目标项目（?project= 或 X-Inkloop-Project）",
                        code="project_not_found",
                    )
                if not default_id:
                    raise NotFoundError(
                        "当前没有可用项目，请先运行 inkloop project add 登记项目",
                        code="project_unavailable",
                    )
                entry = self._entry_by_id[default_id]

            status, _, reason = self._probe_project_locked(entry)
            if status == "busy":
                raise ServiceUnavailableError(reason, code="project_busy")
            if status != "ok":
                raise NotFoundError(f"项目不可用：{reason}", code="project_unavailable")

            ctx = self._contexts.get(entry.id)
            if ctx is None or not _same_path(ctx.entry.path, entry.path) or not _same_path(ctx.entry.db_path, entry.db_path):
                ctx = ProjectContext(entry)
                self._contexts[entry.id] = ctx

            labels = compute_display_labels(self._entries, home_dir=self.home_dir)
            return ctx, self._entry_meta(entry, labels)

    def get_default_context(self) -> Optional[ProjectContext]:
        with self._lock:
            self._reload_locked()
            default_id = self._effective_default_id_locked()
            if not default_id or default_id not in self._entry_by_id:
                return None
            entry = self._entry_by_id[default_id]
            ctx = self._contexts.get(entry.id)
            if ctx is None or not _same_path(ctx.entry.path, entry.path) or not _same_path(ctx.entry.db_path, entry.db_path):
                ctx = ProjectContext(entry)
                self._contexts[entry.id] = ctx
            return ctx
