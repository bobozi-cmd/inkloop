import json
import sqlite3

from helpers import InkloopTestCase


class MigrationTests(InkloopTestCase):
    def test_old_database_keeps_threads(self):
        path = self.project / ".inkloop/task.db"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
          DROP INDEX IF EXISTS node_stage_active;
          DROP TABLE IF EXISTS node_edge;
          ALTER TABLE node RENAME TO node_v2;
          CREATE TABLE node (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                             status TEXT NOT NULL);
          INSERT INTO node SELECT id,title,body,status FROM node_v2;
          DROP TABLE node_v2;
          DROP TABLE comment;
          CREATE TABLE comment (
              id INTEGER PRIMARY KEY, node_id INTEGER NOT NULL REFERENCES node(id),
              body TEXT NOT NULL, created TEXT NOT NULL
          );
          DROP TABLE reply;
          CREATE TABLE reply (
              id INTEGER PRIMARY KEY, comment_id INTEGER NOT NULL REFERENCES comment(id),
              body TEXT NOT NULL, created TEXT NOT NULL
          );
          PRAGMA user_version=0;
          INSERT INTO comment VALUES (1,1,'原评论','2026-01-01');
          INSERT INTO reply VALUES (1,1,'原回复','2026-01-02');
        """)
        data = json.loads(self.cli("show", "--json"))
        old = data["nodes"][0]["comments"][0]
        self.assertEqual(old["body"], "原评论")
        self.assertFalse(old["resolved"])
        self.assertFalse(old["pending"])
        self.assertEqual(old["replies"][0]["body"], "原回复")
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_v1_migration(self):
        self.cli("comment", "N-01", "保留评论")
        self.cli("reply", "C-01", "保留回复")
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA legacy_alter_table=ON;
          DROP INDEX IF EXISTS node_stage_active;
          DROP TABLE IF EXISTS node_edge;
          ALTER TABLE node RENAME TO node_v2;
          CREATE TABLE node (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                             status TEXT NOT NULL);
          INSERT INTO node SELECT id,title,body,status FROM node_v2;
          DROP TABLE node_v2;
          PRAGMA legacy_alter_table=OFF;
          PRAGMA user_version=1;
        """)
        self.cli("requirement", "新增独立需求")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(view["nodes"][0]["comments"][0]["replies"][0]["body"], "保留回复")
        self.assertEqual(len(view["nodes"]), 3)
        self.assertEqual(view["nodes"][2]["kind"], "request")
        self.assertEqual(view["nodes"][2]["parent_id"], None)
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v2_migration_adds_artifact_table(self):
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          DROP TABLE IF EXISTS artifact;
          PRAGMA user_version=2;
        """)
        ref = self.cli("artifact", "add", "N-01", "docs/spec.md")
        self.assertEqual(ref, "A-01")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(view["nodes"][0]["artifacts"], [{"id": "A-01", "location": "docs/spec.md"}])
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)

    def test_v3_and_v6_migration_seeds_global_artifact_revisions(self):
        for old_version in (3, 6):
            with self.subTest(old_version=old_version):
                db = sqlite3.connect(self.project / ".inkloop/task.db")
                self.addCleanup(db.close)
                db.executescript(f"""
                  DROP TABLE IF EXISTS artifact_revision;
                  DROP TABLE IF EXISTS artifact;
                  CREATE TABLE artifact (
                      id INTEGER PRIMARY KEY,
                      node_id INTEGER REFERENCES node(id),
                      location TEXT NOT NULL
                  );
                  INSERT INTO artifact(id, node_id, location) VALUES (1, NULL, 'docs/arch.svg');
                  INSERT INTO artifact(id, node_id, location) VALUES (2, 1, 'docs/node-spec.md');
                  PRAGMA user_version={old_version};
                """)
                view = json.loads(self.cli("show", "--json"))
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

                self.assertEqual(len(view["artifacts"]), 1)
                g1 = view["artifacts"][0]
                self.assertEqual(g1["id"], "A-01")
                self.assertEqual(g1["location"], "docs/arch.svg")
                self.assertEqual(g1["freshness"], "current")
                self.assertEqual(g1["revision"], 0)
                self.assertEqual(len(g1["revisions"]), 1)
                self.assertEqual(g1["revisions"][0]["location"], "docs/arch.svg")
                self.assertEqual(g1["revisions"][0]["kind"], "version")
                self.assertEqual(g1["revisions"][0]["version"], 1)

                self.assertEqual(view["nodes"][0]["artifacts"], [{"id": "A-02", "location": "docs/node-spec.md"}])
                node_rev_count = db.execute("SELECT COUNT(*) FROM artifact_revision WHERE artifact_id=2").fetchone()[0]
                self.assertEqual(node_rev_count, 0)

    def test_v7_and_v8_migration_backfills_revision_kinds_and_immutable_versions(self):
        (self.project / "docs").mkdir()
        (self.project / "docs/arch.svg").write_text("<svg/>", encoding="utf-8")
        self.cli("global", "add", "docs/arch.svg", "--title", "架构图")
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA foreign_keys=OFF;
          DROP TABLE artifact_revision;
          CREATE TABLE artifact_revision (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              artifact_id INTEGER NOT NULL REFERENCES artifact(id) ON DELETE CASCADE,
              location TEXT NOT NULL,
              node_id INTEGER REFERENCES node(id),
              note TEXT NOT NULL DEFAULT '',
              created TEXT NOT NULL
          );
          INSERT INTO artifact_revision(artifact_id, location, node_id, note, created) VALUES
            (1, 'docs/a.md', 1, 'v1', '2026-01-01'),
            (1, 'docs/a.md', NULL, '原地维护', '2026-01-02'),
            (1, 'docs/b.md', 2, 'v2', '2026-01-03'),
            (1, 'docs/a.md', NULL, '切回 a', '2026-01-04');
          ALTER TABLE artifact RENAME TO artifact_v7;
          CREATE TABLE artifact (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              node_id INTEGER REFERENCES node(id), location TEXT NOT NULL,
              title TEXT NOT NULL DEFAULT '',
              category TEXT NOT NULL DEFAULT '',
              summary TEXT NOT NULL DEFAULT '',
              freshness TEXT NOT NULL DEFAULT 'current' CHECK(freshness IN ('current','stale')),
              stale_reason TEXT NOT NULL DEFAULT '',
              updated_at TEXT,
              updated_by_node INTEGER REFERENCES node(id)
          );
          INSERT INTO artifact SELECT id, node_id, location, title, category, summary, freshness, stale_reason, updated_at, updated_by_node FROM artifact_v7;
          DROP TABLE artifact_v7;
          PRAGMA user_version=7;
        """)
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
        art = view["artifacts"][0]
        self.assertEqual(art["revision"], 0)
        self.assertEqual(art["title"], "架构图")
        self.assertEqual(
            [(r["location"], r["kind"], r["version"]) for r in art["revisions"]],
            [
                ("docs/a.md", "version", 3),
                ("docs/b.md", "version", 2),
                ("docs/a.md", "check", None),
                ("docs/a.md", "version", 1),
            ],
        )

    def test_v9_to_v10_migration_backfills_explicit_node_edges_and_drops_single_stage_index(self):
        self.cli("requirement", "旧需求")  # N-03
        self.cli("stage", "N-03", "design", "--title", "旧设计")  # N-04
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation", "--title", "旧实现")  # N-05
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          DROP TABLE IF EXISTS node_edge;
          CREATE UNIQUE INDEX IF NOT EXISTS node_stage_active
            ON node(requirement_id, kind)
            WHERE deleted=0 AND status <> 'rejected' AND requirement_id IS NOT NULL;
          PRAGMA user_version=9;
        """)
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
        self.assertEqual(
            db.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='node_stage_active'").fetchall(),
            [],
        )
        self.assertEqual(
            view["edges"],
            [
                {"from": "N-03", "to": "N-04", "relation": "flow"},
                {"from": "N-04", "to": "N-05", "relation": "flow"},
            ],
        )
        by_id = {n["id"]: n for n in view["nodes"]}
        self.assertEqual(by_id["N-04"]["parents"], ["N-03"])
        self.assertEqual(by_id["N-05"]["parents"], ["N-04"])
        self.assertEqual(by_id["N-05"]["parent_id"], "N-04")

    def test_v10_to_v11_migration_backfills_persistent_unique_task_instance_id(self):
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA foreign_keys=OFF;
          ALTER TABLE task RENAME TO task_v10;
          CREATE TABLE task (
              id INTEGER PRIMARY KEY CHECK(id=1),
              title TEXT NOT NULL,
              goal TEXT NOT NULL
          );
          INSERT INTO task(id, title, goal) SELECT id, title, goal FROM task_v10;
          DROP TABLE task_v10;
          PRAGMA user_version=10;
          PRAGMA foreign_keys=ON;
        """)
        self.cli("show", "--json")
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
        first_id = db.execute("SELECT instance_id FROM task WHERE id=1").fetchone()[0]
        self.assertEqual(len(first_id), 32)
        # Re-opening preserves the exact same persistent instance_id.
        self.cli("show", "--json")
        second_id = db.execute("SELECT instance_id FROM task WHERE id=1").fetchone()[0]
        self.assertEqual(first_id, second_id)

    def test_v11_to_v12_migration_backfills_stable_uids_and_sync_meta(self):
        self.cli("comment", "N-01", "待迁移评论")
        self.cli("reply", "C-01", "待迁移回复")
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA foreign_keys=OFF;
          DROP TABLE IF EXISTS sync_meta;
          ALTER TABLE task RENAME TO task_v11;
          CREATE TABLE task (
              id INTEGER PRIMARY KEY CHECK(id=1),
              title TEXT NOT NULL,
              goal TEXT NOT NULL,
              instance_id TEXT NOT NULL DEFAULT ''
          );
          INSERT INTO task(id, title, goal, instance_id) SELECT id, title, goal, instance_id FROM task_v11;
          DROP TABLE task_v11;
          DROP INDEX IF EXISTS node_uid_uq;
          ALTER TABLE node RENAME TO node_v11;
          CREATE TABLE node (
              id INTEGER PRIMARY KEY,
              title TEXT NOT NULL,
              body TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN ('todo','active','done','blocked','rejected')),
              revision INTEGER NOT NULL DEFAULT 0,
              deleted INTEGER NOT NULL DEFAULT 0,
              kind TEXT NOT NULL DEFAULT 'node' CHECK(kind IN ('node','request','design','implementation')),
              requirement_id INTEGER REFERENCES node(id),
              bound INTEGER NOT NULL DEFAULT 1
          );
          INSERT INTO node SELECT id, title, body, status, revision, deleted, kind, requirement_id, bound FROM node_v11;
          DROP TABLE node_v11;
          DROP INDEX IF EXISTS comment_uid_uq;
          ALTER TABLE comment RENAME TO comment_v11;
          CREATE TABLE comment (
              id INTEGER PRIMARY KEY,
              node_id INTEGER NOT NULL REFERENCES node(id),
              body TEXT NOT NULL,
              created TEXT NOT NULL,
              edited TEXT,
              resolved INTEGER NOT NULL DEFAULT 0,
              deleted INTEGER NOT NULL DEFAULT 0,
              revision INTEGER NOT NULL DEFAULT 0
          );
          INSERT INTO comment SELECT id, node_id, body, created, edited, resolved, deleted, revision FROM comment_v11;
          DROP TABLE comment_v11;
          DROP INDEX IF EXISTS reply_uid_uq;
          ALTER TABLE reply RENAME TO reply_v11;
          CREATE TABLE reply (
              id INTEGER PRIMARY KEY,
              comment_id INTEGER NOT NULL REFERENCES comment(id),
              body TEXT NOT NULL,
              created TEXT NOT NULL
          );
          INSERT INTO reply SELECT id, comment_id, body, created FROM reply_v11;
          DROP TABLE reply_v11;
          PRAGMA user_version=11;
          PRAGMA foreign_keys=ON;
        """)
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        task_uid = db.execute("SELECT task_uid FROM task WHERE id=1").fetchone()[0]
        self.assertEqual(len(task_uid), 32)
        node_uids = [r[0] for r in db.execute("SELECT uid FROM node ORDER BY id").fetchall()]
        self.assertEqual(len(node_uids), 2)
        self.assertEqual(len(set(node_uids)), 2)
        self.assertTrue(all(u.startswith("n_") for u in node_uids))
        self.assertTrue(db.execute("SELECT uid FROM comment WHERE id=1").fetchone()[0].startswith("c_"))
        self.assertTrue(db.execute("SELECT uid FROM reply WHERE id=1").fetchone()[0].startswith("r_"))
        self.assertEqual(view["nodes"][0]["comments"][0]["replies"][0]["body"], "待迁移回复")
