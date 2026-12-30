"""SQLite database management, schema creation, and automatic migrations."""
from contextlib import closing, contextmanager
import contextvars
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
from typing import Optional

from .domain import ConflictError, ValidationError, clean_text
from .sync import SyncManager, backfill_missing_uids, compute_db_content_digest

_EXPECTED_INSTANCE_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "inkloop_expected_instance_id", default=None
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
  id INTEGER PRIMARY KEY CHECK(id=1), title TEXT NOT NULL, goal TEXT NOT NULL,
  instance_id TEXT NOT NULL DEFAULT '',
  task_uid TEXT NOT NULL DEFAULT ''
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
CREATE TABLE IF NOT EXISTS artifact (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_id INTEGER REFERENCES node(id), location TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  freshness TEXT NOT NULL DEFAULT 'current' CHECK(freshness IN ('current','stale')),
  stale_reason TEXT NOT NULL DEFAULT '',
  updated_at TEXT,
  updated_by_node INTEGER REFERENCES node(id),
  revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS artifact_revision (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  artifact_id INTEGER NOT NULL REFERENCES artifact(id) ON DELETE CASCADE,
  location TEXT NOT NULL,
  node_id INTEGER REFERENCES node(id),
  note TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'version' CHECK(kind IN ('version','check')),
  version INTEGER,
  content_sha256 TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS node_edge (
  from_id INTEGER NOT NULL REFERENCES node(id) ON DELETE CASCADE,
  to_id INTEGER NOT NULL REFERENCES node(id) ON DELETE CASCADE,
  relation TEXT NOT NULL DEFAULT 'flow' CHECK(relation IN ('flow','depends')),
  PRIMARY KEY (from_id, to_id),
  CHECK (from_id <> to_id)
);
CREATE TABLE IF NOT EXISTS sync_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


class Database:
    """Encapsulates SQLite connections, migrations, and transaction boundaries."""

    SCHEMA_VERSION = 12

    def __init__(self, path, connect_timeout: float = 5.0):
        self.path = Path(path)
        self.connect_timeout = max(0.05, float(connect_timeout))
        self.sync = SyncManager(self.path)

    @property
    def project_root(self) -> Path:
        return self.path.resolve().parent.parent

    def exists(self) -> bool:
        return self.path.is_file()

    def is_initialized(self) -> bool:
        return self.exists() or self.sync.has_initialized_source()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=self.connect_timeout)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='comment'").fetchone():
            self.migrate(conn)
        return conn

    def migrate(self, conn: sqlite3.Connection) -> None:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= self.SCHEMA_VERSION:
            return
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA legacy_alter_table=ON")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version >= self.SCHEMA_VERSION:
                    return
                if version < 1:
                    conn.execute("ALTER TABLE comment ADD COLUMN edited TEXT")
                    conn.execute("ALTER TABLE comment ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0")
                    conn.execute("ALTER TABLE comment ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
                    conn.execute("ALTER TABLE comment ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                if version < 2:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(node)")}
                    conn.execute("DROP INDEX IF EXISTS node_stage_active")
                    conn.execute("ALTER TABLE node RENAME TO node_old")
                    conn.execute("""CREATE TABLE node (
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
                    conn.execute(
                        f"""INSERT INTO node(id,title,body,status,revision,deleted,kind,requirement_id,bound)
                            SELECT id,title,body,status,{rev_expr},{del_expr},{kind_expr},{req_expr},{bound_expr}
                            FROM node_old"""
                    )
                    conn.execute("DROP TABLE node_old")
                    conn.execute("""CREATE UNIQUE INDEX node_stage_active
                                  ON node(requirement_id, kind)
                                  WHERE deleted=0 AND status <> 'rejected' AND requirement_id IS NOT NULL""")
                if version < 3:
                    conn.execute("""CREATE TABLE IF NOT EXISTS artifact (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        node_id INTEGER REFERENCES node(id), location TEXT NOT NULL
                    )""")
                    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS artifact_target ON artifact(IFNULL(node_id,0),location)")
                if version < 7:
                    art_cols = {r[1] for r in conn.execute("PRAGMA table_info(artifact)")}
                    migrations = [
                        ("title", "TEXT NOT NULL DEFAULT ''"),
                        ("category", "TEXT NOT NULL DEFAULT ''"),
                        ("summary", "TEXT NOT NULL DEFAULT ''"),
                        ("freshness", "TEXT NOT NULL DEFAULT 'current' CHECK(freshness IN ('current','stale'))"),
                        ("stale_reason", "TEXT NOT NULL DEFAULT ''"),
                        ("updated_at", "TEXT"),
                        ("updated_by_node", "INTEGER REFERENCES node(id)"),
                    ]
                    for col_name, col_def in migrations:
                        if col_name not in art_cols:
                            conn.execute(f"ALTER TABLE artifact ADD COLUMN {col_name} {col_def}")
                    conn.execute("""CREATE TABLE IF NOT EXISTS artifact_revision (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        artifact_id INTEGER NOT NULL REFERENCES artifact(id) ON DELETE CASCADE,
                        location TEXT NOT NULL,
                        node_id INTEGER REFERENCES node(id),
                        note TEXT NOT NULL DEFAULT '',
                        created TEXT NOT NULL
                    )""")
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS artifact_revision_art ON artifact_revision(artifact_id, id)"
                    )
                    conn.execute("""INSERT INTO artifact_revision(artifact_id, location, node_id, note, created)
                                    SELECT a.id, a.location, a.updated_by_node, '', COALESCE(a.updated_at, '')
                                    FROM artifact a
                                    WHERE a.node_id IS NULL
                                      AND NOT EXISTS (
                                        SELECT 1 FROM artifact_revision r WHERE r.artifact_id = a.id
                                      )""")
                if version < 8:
                    art_cols = {r[1] for r in conn.execute("PRAGMA table_info(artifact)")}
                    if "revision" not in art_cols:
                        conn.execute("ALTER TABLE artifact ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                if version < 9:
                    rev_cols = {r[1] for r in conn.execute("PRAGMA table_info(artifact_revision)")}
                    rev_migrations = [
                        ("kind", "TEXT NOT NULL DEFAULT 'version' CHECK(kind IN ('version','check'))"),
                        ("version", "INTEGER"),
                        ("content_sha256", "TEXT NOT NULL DEFAULT ''"),
                    ]
                    for col_name, col_def in rev_migrations:
                        if col_name not in rev_cols:
                            conn.execute(f"ALTER TABLE artifact_revision ADD COLUMN {col_name} {col_def}")
                    # Backfill immutable version numbers for existing revision rows (oldest -> newest per artifact)
                    rows = conn.execute(
                        "SELECT id, artifact_id, location, version FROM artifact_revision ORDER BY artifact_id, id ASC"
                    ).fetchall()
                    prev_by_art = {}
                    ver_by_art = {}
                    for r in rows:
                        art_id = r["artifact_id"]
                        prev_loc = prev_by_art.get(art_id)
                        if prev_loc is None or r["location"] != prev_loc:
                            ver_no = ver_by_art.get(art_id, 0) + 1
                            ver_by_art[art_id] = ver_no
                            conn.execute(
                                "UPDATE artifact_revision SET kind='version', version=? WHERE id=?",
                                (ver_no, r["id"]),
                            )
                        else:
                            conn.execute(
                                "UPDATE artifact_revision SET kind='check', version=NULL WHERE id=?",
                                (r["id"],),
                            )
                        prev_by_art[art_id] = r["location"]
                if version < 10:
                    conn.execute("DROP INDEX IF EXISTS node_stage_active")
                    conn.execute("""CREATE TABLE IF NOT EXISTS node_edge (
                        from_id INTEGER NOT NULL REFERENCES node(id) ON DELETE CASCADE,
                        to_id INTEGER NOT NULL REFERENCES node(id) ON DELETE CASCADE,
                        relation TEXT NOT NULL DEFAULT 'flow' CHECK(relation IN ('flow','depends')),
                        PRIMARY KEY (from_id, to_id),
                        CHECK (from_id <> to_id)
                    )""")
                    conn.execute("CREATE INDEX IF NOT EXISTS node_edge_to ON node_edge(to_id)")
                    node_rows = conn.execute(
                        "SELECT id, kind, status, requirement_id, deleted FROM node ORDER BY id"
                    ).fetchall()
                    by_req = {}
                    for r in node_rows:
                        if r["requirement_id"] is not None:
                            by_req.setdefault(r["requirement_id"], []).append(r)
                    for req_id, group in by_req.items():
                        live_designs = [
                            r for r in group if r["kind"] == "design" and r["deleted"] == 0 and r["status"] != "rejected"
                        ]
                        any_designs = [r for r in group if r["kind"] == "design"]
                        default_design = live_designs[-1] if live_designs else (any_designs[-1] if any_designs else None)
                        for r in group:
                            if r["id"] == req_id:
                                continue
                            if r["kind"] == "design":
                                conn.execute(
                                    "INSERT OR IGNORE INTO node_edge(from_id, to_id, relation) VALUES(?, ?, 'flow')",
                                    (req_id, r["id"]),
                                )
                            elif r["kind"] == "implementation":
                                parent_id = default_design["id"] if default_design else req_id
                                conn.execute(
                                    "INSERT OR IGNORE INTO node_edge(from_id, to_id, relation) VALUES(?, ?, 'flow')",
                                    (parent_id, r["id"]),
                                )
                if version < 11:
                    task_cols = {r[1] for r in conn.execute("PRAGMA table_info(task)")}
                    if "instance_id" not in task_cols:
                        conn.execute("ALTER TABLE task ADD COLUMN instance_id TEXT NOT NULL DEFAULT ''")
                    conn.execute(
                        "UPDATE task SET instance_id=? WHERE id=1 AND (instance_id IS NULL OR instance_id='')",
                        (secrets.token_hex(16),),
                    )
                if version < 12:
                    task_cols = {r[1] for r in conn.execute("PRAGMA table_info(task)")}
                    if "task_uid" not in task_cols:
                        conn.execute("ALTER TABLE task ADD COLUMN task_uid TEXT NOT NULL DEFAULT ''")
                    for tbl in ("node", "comment", "reply", "artifact", "artifact_revision"):
                        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}
                        if "uid" not in cols:
                            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN uid TEXT NOT NULL DEFAULT ''")
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS sync_meta (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        )"""
                    )
                    backfill_missing_uids(conn)
                    for tbl in ("node", "comment", "reply", "artifact", "artifact_revision"):
                        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {tbl}_uid_uq ON {tbl}(uid) WHERE uid <> ''")
                conn.execute(f"PRAGMA user_version={self.SCHEMA_VERSION}")
        finally:
            conn.execute("PRAGMA legacy_alter_table=OFF")
            conn.execute("PRAGMA foreign_keys=ON")

    def initialize(self, title: str, goal: str = "") -> None:
        title = clean_text(title, 160)
        if not self.exists() and self.sync.has_initialized_source():
            raise ValidationError("当前目录已有可同步的任务持久化数据，请直接运行 inkloop show")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(self.connect()) as conn, conn:
            conn.executescript(SCHEMA)
            self.migrate(conn)
            instance_id = secrets.token_hex(16)
            task_uid = secrets.token_hex(16)
            if not conn.execute(
                "INSERT OR IGNORE INTO task(id, title, goal, instance_id, task_uid) VALUES (1,?,?,?,?)",
                (title, goal.strip(), instance_id, task_uid),
            ).rowcount:
                raise ValidationError("当前目录已有任务，请运行 inkloop show")

    def _read_sync_fingerprint(self) -> str:
        if not self.exists():
            return ""
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM sync_meta WHERE key='store_fingerprint'").fetchone()
            return str(row["value"]) if row else ""
        finally:
            conn.close()

    def _rebuild_from_parsed(self, parsed: dict, fingerprint: str) -> dict:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.exists():
            fd, tmp_name = tempfile.mkstemp(prefix=".task-rebuild-", suffix=".db", dir=str(self.path.parent))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                tmp_db = Database(tmp_path, connect_timeout=self.connect_timeout)
                with closing(tmp_db.connect()) as conn, conn:
                    conn.executescript(SCHEMA)
                    tmp_db.migrate(conn)
                    conn.execute("BEGIN IMMEDIATE")
                    stats = self.sync.import_into_connection(conn, parsed, fingerprint)
                os.replace(tmp_path, self.path)
                return stats
            except Exception:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                raise

        conn = self.connect()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                return self.sync.import_into_connection(conn, parsed, fingerprint)
        finally:
            conn.close()

    def _adopt_sync_baseline(self, fingerprint: str, task_uid: str) -> None:
        conn = self.connect()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                db_digest = compute_db_content_digest(conn)
                self.sync._write_sync_baseline(conn, fingerprint, task_uid, db_digest)
        finally:
            conn.close()

    def ensure_synced(self) -> bool:
        """Rebuild local SQLite index transparently when the Git text store has changed safely."""
        if not self.sync.is_enabled():
            return False
        cfg = self.sync.load_config()
        if not cfg.enabled or cfg.store_dir is None:
            return False

        action, _, _ = self.sync.check_auto_sync_plan(self, cfg)
        if action == "noop":
            return False
        with self.sync.sync_lock():
            cfg = self.sync.load_config()
            if not cfg.enabled or cfg.store_dir is None:
                return False
            with self.sync.store_lock(cfg.store_dir):
                action, parsed, store_fp = self.sync.check_auto_sync_plan(self, cfg)
                if action == "noop":
                    return False
                if action == "adopt_baseline" and parsed is not None:
                    self._adopt_sync_baseline(store_fp, parsed["task"]["task_uid"])
                    return False
                self._rebuild_from_parsed(parsed, store_fp)
                return True

    @contextmanager
    def expect_instance(self, expected_instance_id: Optional[str]):
        if not expected_instance_id:
            yield
            return
        token = _EXPECTED_INSTANCE_ID.set(expected_instance_id)
        try:
            yield
        finally:
            _EXPECTED_INSTANCE_ID.reset(token)

    @staticmethod
    def _check_expected_instance(conn: sqlite3.Connection) -> None:
        expected = _EXPECTED_INSTANCE_ID.get()
        if expected:
            row = conn.execute("SELECT instance_id FROM task WHERE id=1").fetchone()
            actual = str(row["instance_id"] or "") if row else ""
            if actual != expected:
                raise ConflictError(
                    "目标项目的任务库已被替换，已拒绝写入以防覆盖新库，请先复制草稿再刷新页面",
                    code="project_db_changed",
                )

    @contextmanager
    def transaction(self, immediate: bool = True):
        if not self.sync.is_enabled():
            conn = self.connect()
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                    self._check_expected_instance(conn)
                    yield conn
                    backfill_missing_uids(conn)
                    conn.execute(
                        "INSERT INTO sync_meta(key, value) VALUES('local_dirty', '1') "
                        "ON CONFLICT(key) DO UPDATE SET value='1'"
                    )
            finally:
                conn.close()
            return

        with self.sync.sync_lock():
            cfg = self.sync.load_config()
            with self.sync.store_lock(cfg.store_dir if cfg.enabled else None):
                pre_write_fp = None
                if cfg.enabled and cfg.store_dir is not None:
                    action, parsed, store_fp = self.sync.check_auto_sync_plan(self, cfg)
                    if action == "rebuild" and parsed is not None:
                        self._rebuild_from_parsed(parsed, store_fp)
                    elif action == "adopt_baseline" and parsed is not None:
                        self._adopt_sync_baseline(store_fp, parsed["task"]["task_uid"])
                    pre_write_fp = store_fp
                conn = self.connect()
                store_tx = None
                try:
                    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                    self._check_expected_instance(conn)
                    yield conn
                    if cfg.enabled and cfg.store_dir is not None:
                        store_tx = self.sync.export_from_connection(
                            conn,
                            cfg.store_dir,
                            expected_store_fp=pre_write_fp,
                        )
                    else:
                        backfill_missing_uids(conn)
                        conn.execute(
                            "INSERT INTO sync_meta(key, value) VALUES('local_dirty', '1') "
                            "ON CONFLICT(key) DO UPDATE SET value='1'"
                        )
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

    @contextmanager
    def read_only(self):
        self.ensure_synced()
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.rollback()
            conn.close()
