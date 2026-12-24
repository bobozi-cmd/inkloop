"""SQLite connection, schema creation, and automatic migrations."""
from contextlib import closing
import sqlite3

from .models import clean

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
CREATE TABLE IF NOT EXISTS artifact (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_id INTEGER REFERENCES node(id), location TEXT NOT NULL
);
"""


def migrate(db):
    if db.execute("PRAGMA user_version").fetchone()[0] >= 3:
        return
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("PRAGMA legacy_alter_table=ON")
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version >= 3:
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
            if version < 3:
                db.execute("""CREATE TABLE IF NOT EXISTS artifact (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_id INTEGER REFERENCES node(id), location TEXT NOT NULL
                )""")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS artifact_target ON artifact(IFNULL(node_id,0),location)")
                db.execute("PRAGMA user_version=3")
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
