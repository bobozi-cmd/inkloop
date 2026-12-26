import json
import sqlite3

from helpers import InkloopTestCase


class MigrationTests(InkloopTestCase):
    def test_old_database_keeps_threads(self):
        path = self.project / ".inkloop/task.db"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
          DROP INDEX node_stage_active;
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
          DROP INDEX node_stage_active;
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
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)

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
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)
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

                self.assertEqual(view["nodes"][0]["artifacts"], [{"id": "A-02", "location": "docs/node-spec.md"}])
                node_rev_count = db.execute("SELECT COUNT(*) FROM artifact_revision WHERE artifact_id=2").fetchone()[0]
                self.assertEqual(node_rev_count, 0)

    def test_v7_to_v8_migration_adds_artifact_revision_column(self):
        self.cli("global", "add", "docs/arch.svg", "--title", "架构图")
        db = sqlite3.connect(self.project / ".inkloop/task.db")
        self.addCleanup(db.close)
        db.executescript("""
          PRAGMA foreign_keys=OFF;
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
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertEqual(view["artifacts"][0]["revision"], 0)
        self.assertEqual(view["artifacts"][0]["title"], "架构图")
