import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from helpers import ROOT

from inkloop.db import Database
from inkloop.domain import ConflictError
from inkloop.models import TaskService
from inkloop.projects import ProjectManager, ProjectRegistry
from inkloop.server import InkloopServer
from inkloop.sync import SyncManager


def _run_git(cwd: Path, *args, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Inkloop Tester",
            "GIT_AUTHOR_EMAIL": "tester@example.com",
            "GIT_COMMITTER_NAME": "Inkloop Tester",
            "GIT_COMMITTER_EMAIL": "tester@example.com",
        }
    )
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return proc


def _run_cli(project: Path, *args, fail: bool = False) -> str:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "inkloop"), "--project", str(project), *args],
        capture_output=True,
        text=True,
    )
    if fail:
        if proc.returncode != 2:
            raise AssertionError(f"expected exit code 2, got {proc.returncode}\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        return proc.stderr.strip()
    if proc.returncode != 0:
        raise AssertionError(f"cli {' '.join(args)} failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return proc.stdout.strip()


def _http_json(url: str, *, method: str = "GET", headers: dict = None, body: dict = None):
    raw_body = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=raw_body, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class GitTextPersistenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def _setup_synced_git_pair(self):
        remote = self.base / "remote.git"
        _run_git(self.base, "init", "--bare", str(remote))

        dev_a = self.base / "device-a"
        _run_git(self.base, "clone", str(remote), str(dev_a))
        _run_git(dev_a, "checkout", "-b", "main")

        # Create relative-path artifacts in repo
        (dev_a / "docs").mkdir()
        (dev_a / "docs" / "arch.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        (dev_a / "docs" / "spec.md").write_text("# Spec\n\nInitial spec\n", encoding="utf-8")

        _run_cli(dev_a, "init", "跨设备协同任务", "--goal", "验证 Git 文本层合并与自动重建", "--sync")
        self.assertEqual(_run_cli(dev_a, "add", "节点一", "--body", "第一段说明\n\n第二段说明", "--status", "active"), "N-01")
        self.assertEqual(_run_cli(dev_a, "add", "节点二", "--body", "待处理事项", "--status", "todo"), "N-02")
        self.assertEqual(_run_cli(dev_a, "add", "节点三", "--body", "后续检查", "--status", "todo"), "N-03")
        self.assertEqual(_run_cli(dev_a, "global", "add", "docs/arch.svg", "--title", "架构图", "--category", "设计", "--node", "N-01"), "A-01")
        self.assertEqual(_run_cli(dev_a, "artifact", "add", "N-01", "docs/spec.md"), "A-02")

        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "init synced inkloop task")
        _run_git(dev_a, "push", "-u", "origin", "main")

        # Verify task.db is NOT tracked by Git, while sync.json and store/ ARE tracked
        tracked = set(_run_git(dev_a, "ls-files").stdout.splitlines())
        self.assertNotIn(".inkloop/task.db", tracked)
        self.assertIn(".inkloop/sync.json", tracked)
        self.assertIn(".inkloop/.gitignore", tracked)
        self.assertIn(".inkloop/store/format.json", tracked)
        self.assertIn(".inkloop/store/task.md", tracked)

        dev_b = self.base / "device-b"
        _run_git(self.base, "clone", str(remote), str(dev_b))
        self.assertFalse((dev_b / ".inkloop" / "task.db").exists())
        return remote, dev_a, dev_b

    def test_dual_device_git_concurrent_edits_auto_merge_and_serve_rebuild(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()

        # Fresh clone on Device B transparently rebuilds task.db on first read without dirtying Git
        snap_b0 = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b0["nodes"]], ["N-01", "N-02", "N-03"])
        self.assertTrue((dev_b / ".inkloop" / "task.db").is_file())
        self.assertEqual(_run_git(dev_b, "status", "--porcelain").stdout.strip(), "")

        # Concurrent offline work:
        # Device A: comment + reply under N-01, update N-02 status & body
        c_a = _run_cli(dev_a, "comment", "N-01", "设备 A 在 N-01 留下的反馈")
        self.assertEqual(c_a, "C-01")
        _run_cli(dev_a, "reply", c_a, "设备 A 的回复")
        _run_cli(dev_a, "update", "N-02", "--status", "active", "--body", "设备 A 已接手 N-02")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "device A: comment on N-01 and update N-02")
        _run_git(dev_a, "push")

        # Device B: comment under N-03 (ALSO local C-01!) + new independent requirement + design stage
        c_b = _run_cli(dev_b, "comment", "N-03", "设备 B 在 N-03 留下的反馈")
        self.assertEqual(c_b, "C-01")
        req_b = _run_cli(dev_b, "requirement", "设备 B 提出的独立需求", "--body", "支持多端合并")
        self.assertEqual(req_b, "N-04")
        des_b = _run_cli(dev_b, "stage", req_b, "design", "--title", "方案草案", "--body", "详细设计")
        self.assertEqual(des_b, "N-05")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "device B: comment on N-03 and add requirement")

        # Merge Device A into Device B via real Git merge — ZERO conflicts!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_git(dev_b, "push", "origin", "main")

        # Pull merged commit back to Device A too
        _run_git(dev_a, "pull", "--ff-only", "origin", "main")

        # Remove Device B's local SQLite cache to verify full cold rebuild on serve/show
        (dev_b / ".inkloop" / "task.db").unlink()

        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        snap_a = json.loads(_run_cli(dev_a, "show", "--json"))

        def _strip_local_revisions(snap: dict) -> dict:
            out = json.loads(json.dumps(snap))
            for art in out.get("artifacts", []):
                art.pop("revision", None)
            for node in out.get("nodes", []):
                node.pop("revision", None)
                for comment in node.get("comments", []):
                    comment.pop("revision", None)
            return out

        # Both devices must see identical deterministic merged domain state (excluding local-only revision counters)!
        self.assertEqual(_strip_local_revisions(snap_a), _strip_local_revisions(snap_b))
        by_id = {n["id"]: n for n in snap_b["nodes"]}
        self.assertEqual(set(by_id.keys()), {"N-01", "N-02", "N-03", "N-04", "N-05"})
        self.assertEqual(by_id["N-02"]["status"], "active")
        self.assertEqual(by_id["N-02"]["body"], "设备 A 已接手 N-02")
        self.assertEqual(by_id["N-01"]["comments"][0]["body"], "设备 A 在 N-01 留下的反馈")
        self.assertEqual(by_id["N-01"]["comments"][0]["replies"][0]["body"], "设备 A 的回复")
        self.assertEqual(by_id["N-03"]["comments"][0]["body"], "设备 B 在 N-03 留下的反馈")
        # Colliding C-01s were deterministically assigned distinct IDs (C-01 and C-02)
        comment_ids = {by_id["N-01"]["comments"][0]["id"], by_id["N-03"]["comments"][0]["id"]}
        self.assertEqual(comment_ids, {"C-01", "C-02"})
        self.assertEqual(by_id["N-04"]["kind"], "request")
        self.assertFalse(by_id["N-04"]["bound"])
        self.assertEqual(by_id["N-05"]["kind"], "design")
        self.assertEqual(by_id["N-05"]["parents"], ["N-04"])
        self.assertEqual(snap_b["edges"], [{"from": "N-04", "to": "N-05", "relation": "flow"}])
        self.assertEqual(snap_b["artifacts"][0]["location"], "docs/arch.svg")

        # Serve Device B (even after deleting task.db) and verify Web UI API + artifact preview + write-through
        (dev_b / ".inkloop" / "task.db").unlink()
        app = InkloopServer(dev_b / ".inkloop" / "task.db", port=0)
        httpd = app.build_http_server()
        port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))

        status, task_payload = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(status, 200)
        self.assertEqual(len(task_payload["nodes"]), 5)
        self.assertEqual(task_payload["artifacts"][0]["location"], "docs/arch.svg")

        # Relative-path artifact preview works transparently after rebuild
        with urlopen(f"http://127.0.0.1:{port}/api/artifacts/A-01/raw", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"<svg", resp.read())

        # Posting a comment via HTTP API immediately persists to text store
        before_files = set((dev_b / ".inkloop" / "store" / "comments").glob("*.md"))
        status, created = _http_json(
            f"http://127.0.0.1:{port}/api/comments",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Inkloop": task_payload["token"],
                "X-Inkloop-Db": task_payload["project"]["db_id"],
            },
            body={"node": "N-02", "body": "来自网页端的新评论"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["id"], "C-03")
        after_files = set((dev_b / ".inkloop" / "store" / "comments").glob("*.md"))
        self.assertEqual(len(after_files - before_files), 1)

    def test_same_node_body_git_conflict_detection_web_409_and_recovery(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # Record pre-conflict SQLite body on Device B to ensure conflict never corrupts it
        before_snap = json.loads(_run_cli(dev_b, "show", "--json"))
        orig_n1_body = before_snap["nodes"][0]["body"]

        # Both Device A and Device B modify the SAME line of N-01 body
        _run_cli(dev_a, "update", "N-01", "--body", "设备 A 改写的第一段\n\n第二段说明")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "device A edits N-01")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "update", "N-01", "--body", "设备 B 改写的第一段\n\n第二段说明")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "device B edits N-01")

        # Real Git merge fails with text conflict on N-01's markdown file
        merge_proc = _run_git(dev_b, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        # sync status --json identifies exact conflicted file, entity label, and line range
        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertTrue(st["enabled"])
        self.assertFalse(st["in_sync"])
        self.assertEqual(len(st["conflicts"]), 1)
        conflict = st["conflicts"][0]
        self.assertTrue(conflict["path"].startswith(".inkloop/store/nodes/"))
        self.assertEqual(conflict["entity_type"], "node")
        self.assertIn("N-01", conflict["entity_label"])
        self.assertTrue(len(conflict["lines"]) >= 1)

        # CLI read, write, and export all refuse cleanly with actionable guidance
        err_show = _run_cli(dev_b, "show", fail=True)
        self.assertIn(conflict["path"], err_show)
        self.assertIn("Git 合并冲突标记", err_show)
        self.assertIn("inkloop sync rebuild", err_show)

        err_write = _run_cli(dev_b, "update", "N-02", "--status", "done", fail=True)
        self.assertIn("冲突", err_write)

        err_export = _run_cli(dev_b, "sync", "export", fail=True)
        self.assertIn("冲突", err_export)

        # Existing SQLite DB was NOT overwritten with conflict markers
        with sqlite3.connect(dev_b / ".inkloop" / "task.db") as conn:
            n1_db_body = conn.execute("SELECT body FROM node WHERE id=1").fetchone()[0]
        self.assertNotIn("<<<<<<<", n1_db_body)
        self.assertIn("设备 B 改写的第一段", n1_db_body)
        self.assertNotEqual(orig_n1_body, n1_db_body)

        # Web UI server reports HTTP 409 sync_conflict (not 404 or silent corruption)
        app = InkloopServer(dev_b / ".inkloop" / "task.db", port=0)
        httpd = app.build_http_server()
        port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))

        code, body = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "sync_conflict")
        self.assertEqual(len(body["conflicts"]), 1)
        self.assertEqual(body["conflicts"][0]["path"], conflict["path"])

        code_proj, proj_body = _http_json(f"http://127.0.0.1:{port}/api/projects")
        self.assertEqual(code_proj, 200)
        self.assertFalse(proj_body["projects"][0]["available"])
        self.assertTrue(proj_body["projects"][0]["conflict"])

        # Resolve conflict markers in the node file (combining both edits) and mark resolved in Git index
        conflict_file = dev_b / conflict["path"]
        raw_text = conflict_file.read_text(encoding="utf-8")
        self.assertIn("<<<<<<<", raw_text)
        # Keep frontmatter and write merged body cleanly
        front_end = raw_text.find("\n---\n")
        self.assertGreater(front_end, 0)
        resolved_text = raw_text[: front_end + 5] + "设备 A 与设备 B 合并后的第一段\n\n第二段说明\n"
        conflict_file.write_text(resolved_text, encoding="utf-8")
        _run_git(dev_b, "add", conflict["path"])

        # Rebuild & verify both CLI and live Web server recover cleanly!
        rebuilt = json.loads(_run_cli(dev_b, "sync", "rebuild", "--json"))
        self.assertEqual(rebuilt["action"], "rebuilt")
        recovered = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(recovered["nodes"][0]["body"], "设备 A 与设备 B 合并后的第一段\n\n第二段说明")

        code_after, task_after = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(code_after, 200)
        self.assertEqual(task_after["nodes"][0]["body"], "设备 A 与设备 B 合并后的第一段\n\n第二段说明")

    def test_concurrent_same_node_different_fields_and_parallel_replies_auto_merge(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_a, "comment", "N-01", "共享讨论")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add shared comment")
        _run_git(dev_a, "push")
        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        _run_cli(dev_b, "show", "--json")

        # Device A changes N-02 status and adds 1 reply to C-01
        _run_cli(dev_a, "update", "N-02", "--status", "active")
        _run_cli(dev_a, "reply", "C-01", "A 的回复 1")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A status + 1 reply")
        _run_git(dev_a, "push")

        # Device B changes N-02 body and adds 2 replies to C-01
        _run_cli(dev_b, "update", "N-02", "--body", "B 更新了 N-02 的详细正文")
        _run_cli(dev_b, "reply", "C-01", "B 的回复 1")
        _run_cli(dev_b, "reply", "C-01", "B 的回复 2")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B body + 2 replies")

        # Because volatile revision is omitted from text store, Git merges cleanly with ZERO conflicts!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        snap = json.loads(_run_cli(dev_b, "show", "--json"))
        by_id = {n["id"]: n for n in snap["nodes"]}
        self.assertEqual(by_id["N-02"]["status"], "active")
        self.assertEqual(by_id["N-02"]["body"], "B 更新了 N-02 的详细正文")
        reply_bodies = [r["body"] for r in by_id["N-01"]["comments"][0]["replies"]]
        self.assertEqual(set(reply_bodies), {"A 的回复 1", "B 的回复 1", "B 的回复 2"})

    def test_semantic_conflicts_dag_cycle_dangling_ref_duplicate_artifact_and_setext_heading(self):
        proj = self.base / "sem-proj"
        proj.mkdir()
        _run_cli(proj, "init", "语义冲突校验", "--sync")
        _run_cli(proj, "add", "节点 A", "--body", "Setext 标题\n=======\n\n---\n水平分割线")
        _run_cli(proj, "add", "节点 B", "--body", "普通正文")
        _run_cli(proj, "comment", "N-01", "评论一")
        _run_cli(proj, "reply", "C-01", "回复一")

        # Setext heading '=======' and Markdown '---' must round-trip losslessly with ZERO false conflicts!
        (proj / ".inkloop" / "task.db").unlink()
        snap = json.loads(_run_cli(proj, "show", "--json"))
        self.assertEqual(snap["nodes"][0]["body"], "Setext 标题\n=======\n\n---\n水平分割线")

        # Simulate concurrent merge adding conflicting cycle edges N-01 -> N-02 and N-02 -> N-01
        store = proj / ".inkloop" / "store"
        with sqlite3.connect(proj / ".inkloop" / "task.db") as conn:
            u1, u2 = [r[0] for r in conn.execute("SELECT uid FROM node ORDER BY id").fetchall()]
        e1 = store / "edges" / f"{u1}__{u2}.json"
        e2 = store / "edges" / f"{u2}__{u1}.json"
        e1.write_text(json.dumps({"from_uid": u1, "to_uid": u2, "relation": "depends"}) + "\n", encoding="utf-8")
        e2.write_text(json.dumps({"from_uid": u2, "to_uid": u1, "relation": "depends"}) + "\n", encoding="utf-8")

        st_cycle = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertEqual(len(st_cycle["conflicts"]), 2)
        self.assertTrue(all("DAG 循环依赖" in c["reason"] for c in st_cycle["conflicts"]))
        e2.unlink()
        _run_cli(proj, "sync", "rebuild")

        # Simulate orphan reply referencing missing comment UID
        orphan_reply = store / "replies" / "r_9999999999999_deadbeef.md"
        orphan_reply.write_text(
            '---\n{\n  "comment_uid": "c_0000000000000_missing1",\n  "created": "2026-12-30T00:00:00+00:00",\n  "id": 99,\n  "uid": "r_9999999999999_deadbeef"\n}\n---\n孤儿回复\n',
            encoding="utf-8",
        )
        st_orphan = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertEqual(len(st_orphan["conflicts"]), 1)
        self.assertIn("评论不存在", st_orphan["conflicts"][0]["reason"])
        orphan_reply.unlink()

        # Simulate duplicate artifact files claiming the same (node_uid, location)
        dup_a = store / "artifacts" / "a_1000000000001_aaaa1111.json"
        dup_b = store / "artifacts" / "a_1000000000002_bbbb2222.json"
        for path, uid, aid in ((dup_a, "a_1000000000001_aaaa1111", 1), (dup_b, "a_1000000000002_bbbb2222", 2)):
            path.write_text(
                json.dumps(
                    {
                        "category": "",
                        "freshness": "current",
                        "id": aid,
                        "location": "docs/dup.md",
                        "node_uid": u1,
                        "stale_reason": "",
                        "summary": "",
                        "title": "",
                        "uid": uid,
                        "updated_at": None,
                        "updated_by_node_uid": None,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        st_dup = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertEqual(len(st_dup["conflicts"]), 1)
        self.assertIn("重复关联", st_dup["conflicts"][0]["reason"])
        dup_b.unlink()
        _run_cli(proj, "sync", "rebuild")

    def test_external_dir_security_guards_disable_revisions_and_registry_integration(self):
        # 1. Default init stays pure-local without creating sync.json or store/
        local_proj = self.base / "pure-local"
        local_proj.mkdir()
        _run_cli(local_proj, "init", "纯本地任务")
        self.assertFalse((local_proj / ".inkloop" / "sync.json").exists())
        self.assertFalse((local_proj / ".inkloop" / "store").exists())
        st_off = json.loads(_run_cli(local_proj, "sync", "status", "--json"))
        self.assertFalse(st_off["enabled"])
        self.assertEqual(st_off["mode"], "disabled")

        # 2. External independent store directory (e.g. separate worktree)
        ext_store = self.base / "external-sync-worktree"
        _run_cli(local_proj, "add", "任务一", "--body", "原始内容")
        _run_cli(local_proj, "add", "任务二", "--body", "保持不变")
        en = json.loads(_run_cli(local_proj, "sync", "enable", "--external-dir", str(ext_store), "--json"))
        self.assertEqual(en["mode"], "external")
        self.assertTrue((local_proj / ".inkloop" / "sync.local.json").is_file())
        self.assertFalse((local_proj / ".inkloop" / "sync.json").exists())
        self.assertTrue((ext_store / "format.json").is_file())

        # Local instance_id is preserved across external edits, while revision bumps ONLY for changed node
        db = Database(local_proj / ".inkloop" / "task.db")
        with db.read_only() as conn:
            orig_instance = conn.execute("SELECT instance_id FROM task WHERE id=1").fetchone()[0]
            revs_before = {r["id"]: r["revision"] for r in conn.execute("SELECT id, revision FROM node").fetchall()}
            u1 = conn.execute("SELECT uid FROM node WHERE id=1").fetchone()[0]

        n1_file = ext_store / "nodes" / f"{u1}.md"
        n1_file.write_text(n1_file.read_text(encoding="utf-8").replace("原始内容", "外部拉取后的新内容"), encoding="utf-8")
        snap_after = json.loads(_run_cli(local_proj, "show", "--json"))
        self.assertEqual(snap_after["nodes"][0]["body"], "外部拉取后的新内容")
        with db.read_only() as conn:
            after_instance = conn.execute("SELECT instance_id FROM task WHERE id=1").fetchone()[0]
            revs_after = {r["id"]: r["revision"] for r in conn.execute("SELECT id, revision FROM node").fetchall()}
        self.assertEqual(orig_instance, after_instance)
        self.assertEqual(revs_after[1], revs_before[1] + 1)
        self.assertEqual(revs_after[2], revs_before[2])

        # 3. Multi-project registry add & prune accept freshly cloned synced project without task.db
        reg = ProjectRegistry(path=self.base / "projects.json")
        (local_proj / ".inkloop" / "task.db").unlink()
        entry, status = reg.add(local_proj)
        self.assertEqual(status, "added")
        self.assertEqual(reg.prune(), [])

        # 4. Disable sync returns to pure-local mode cleanly
        _run_cli(local_proj, "show", "--json")  # rebuild task.db first
        dis = json.loads(_run_cli(local_proj, "sync", "disable", "--remove-store", "--json"))
        self.assertFalse(dis["enabled"])
        self.assertTrue(dis["removed_store"])
        self.assertFalse(ext_store.exists())
        self.assertTrue((local_proj / ".inkloop" / "task.db").is_file())
        self.assertEqual(len(json.loads(_run_cli(local_proj, "show", "--json"))["nodes"]), 2)

        # 5. Security guard: committed sync.json rejects path traversal, absolute path, and symlink escape
        sec_proj = self.base / "sec-proj"
        sec_proj.mkdir()
        _run_cli(sec_proj, "init", "安全校验")
        for bad_dir in ("../escape", "/tmp/evil-store", "."):
            (sec_proj / ".inkloop" / "sync.json").write_text(
                json.dumps({"enabled": True, "format_version": 1, "store_dir": bad_dir}),
                encoding="utf-8",
            )
            err = _run_cli(sec_proj, "show", fail=True)
            self.assertTrue(bool(err))

        outside = self.base / "outside-target"
        outside.mkdir()
        symlink_store = sec_proj / ".inkloop" / "linked-store"
        symlink_store.symlink_to(outside)
        (sec_proj / ".inkloop" / "sync.json").write_text(
            json.dumps({"enabled": True, "format_version": 1, "store_dir": ".inkloop/linked-store"}),
            encoding="utf-8",
        )
        err_sym = _run_cli(sec_proj, "show", fail=True)
        self.assertIn("软链接", err_sym)

    def test_concurrent_new_nodes_collision_free_and_enable_divergence_guard(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # Both Device A and Device B concurrently create N-04 with their own comments and design stages
        self.assertEqual(_run_cli(dev_a, "requirement", "A 的新需求"), "N-04")
        self.assertEqual(_run_cli(dev_a, "stage", "N-04", "design", "--title", "A 的设计"), "N-05")
        self.assertEqual(_run_cli(dev_a, "comment", "N-04", "A 对新需求的评论"), "C-01")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A creates N-04/N-05")
        _run_git(dev_a, "push")

        self.assertEqual(_run_cli(dev_b, "requirement", "B 的新需求"), "N-04")
        self.assertEqual(_run_cli(dev_b, "stage", "N-04", "design", "--title", "B 的设计"), "N-05")
        self.assertEqual(_run_cli(dev_b, "comment", "N-04", "B 对新需求的评论"), "C-01")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B creates N-04/N-05")

        # Real Git merge succeeds with ZERO conflicts despite identical local N-04/N-05/C-01 IDs!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        snap = json.loads(_run_cli(dev_b, "show", "--json"))
        by_title = {n["title"]: n for n in snap["nodes"]}
        self.assertIn("A 的新需求", by_title)
        self.assertIn("A 的设计", by_title)
        self.assertIn("B 的新需求", by_title)
        self.assertIn("B 的设计", by_title)
        # Each design still points to its own requirement via UID resolution!
        self.assertEqual(by_title["A 的设计"]["requirement_id"], by_title["A 的新需求"]["id"])
        self.assertEqual(by_title["A 的设计"]["parents"], [by_title["A 的新需求"]["id"]])
        self.assertEqual(by_title["B 的设计"]["requirement_id"], by_title["B 的新需求"]["id"])
        self.assertEqual(by_title["B 的设计"]["parents"], [by_title["B 的新需求"]["id"]])
        self.assertEqual(by_title["A 的新需求"]["comments"][0]["body"], "A 对新需求的评论")
        self.assertEqual(by_title["B 的新需求"]["comments"][0]["body"], "B 对新需求的评论")

        # Enable divergence guard: disabling, mutating local DB, then re-enabling refuses silent overwrite
        # and provides executable --source store / --source db CLI recovery without manual config edits.
        _run_cli(dev_b, "sync", "disable")
        _run_cli(dev_b, "add", "仅存在于本地库的新节点")
        err_div = _run_cli(dev_b, "sync", "enable", fail=True)
        self.assertIn("内容不一致", err_div)
        self.assertIn("--source store", err_div)
        self.assertIn("--source db", err_div)

        # Direction 1: pure CLI recovery trusting db (--source db)
        en_db = json.loads(_run_cli(dev_b, "sync", "enable", "--source", "db", "--json"))
        self.assertEqual(en_db["action"], "exported")
        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertTrue(st["in_sync"])
        titles_db = {n["title"] for n in json.loads(_run_cli(dev_b, "show", "--json"))["nodes"]}
        self.assertIn("仅存在于本地库的新节点", titles_db)

        # Direction 2: disable, mutate local DB again, recover via pure CLI trusting store (--source store)
        _run_cli(dev_b, "sync", "disable")
        _run_cli(dev_b, "add", "将被丢弃的临时本地节点")
        en_store = json.loads(_run_cli(dev_b, "sync", "enable", "--source", "store", "--json"))
        self.assertEqual(en_store["action"], "rebuilt")
        titles_store = {n["title"] for n in json.loads(_run_cli(dev_b, "show", "--json"))["nodes"]}
        self.assertNotIn("将被丢弃的临时本地节点", titles_store)
        self.assertIn("仅存在于本地库的新节点", titles_store)

    def test_p0_pulling_sync_config_into_existing_local_db_preserves_local_db(self):
        # Project A: existing independent pure-local Inkloop task
        proj_local = self.base / "existing-local"
        proj_local.mkdir()
        _run_cli(proj_local, "init", "原有本地任务")
        _run_cli(proj_local, "add", "纯本地私密节点", "--body", "不可被共享库静默覆盖")

        # Project B: another device's synced store
        proj_shared = self.base / "other-shared"
        proj_shared.mkdir()
        _run_cli(proj_shared, "init", "另一台设备的共享任务", "--sync")
        _run_cli(proj_shared, "add", "共享节点一")

        # Simulate pulling sync.json + store/ into existing pure-local project
        import shutil

        shutil.copy2(proj_shared / ".inkloop" / "sync.json", proj_local / ".inkloop" / "sync.json")
        shutil.copytree(proj_shared / ".inkloop" / "store", proj_local / ".inkloop" / "store")

        # Both CLI show and multi-project ProjectManager probe MUST refuse auto-overwrite and preserve local DB
        err_show = _run_cli(proj_local, "show", fail=True)
        self.assertIn("保留本地库原样", err_show)

        reg = ProjectRegistry(path=self.base / "p0-projects.json")
        reg.add(proj_local)
        listing = ProjectManager(registry=reg).list_projects()
        self.assertEqual(len(listing["projects"]), 1)
        self.assertFalse(listing["projects"][0]["available"])
        self.assertTrue(listing["projects"][0]["conflict"])

        # Assert local task.db was NOT overwritten!
        with sqlite3.connect(proj_local / ".inkloop" / "task.db") as conn:
            task_title = conn.execute("SELECT title FROM task WHERE id=1").fetchone()[0]
            node_titles = [r[0] for r in conn.execute("SELECT title FROM node").fetchall()]
        self.assertEqual(task_title, "原有本地任务")
        self.assertEqual(node_titles, ["纯本地私密节点"])

    def test_p0_pure_local_branch_edits_do_not_leak_back_to_shared_branch(self):
        repo = self.base / "branch-switch-repo"
        repo.mkdir()
        _run_git(repo, "init")
        _run_git(repo, "checkout", "-b", "legacy")
        (repo / "README.md").write_text("# legacy\n", encoding="utf-8")
        _run_git(repo, "add", "README.md")
        _run_git(repo, "commit", "-m", "legacy base")

        _run_git(repo, "checkout", "-b", "main")
        _run_cli(repo, "init", "共享主线任务", "--sync")
        _run_cli(repo, "add", "共享节点")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "enable sync on main")

        # Switch to legacy branch (no sync.json), confirm disabled, add private node
        _run_git(repo, "checkout", "legacy")
        st_legacy = json.loads(_run_cli(repo, "sync", "status", "--json"))
        self.assertFalse(st_legacy["enabled"])
        _run_cli(repo, "add", "私有本地节点")

        # Switch back to main: sync status must detect local_dirty divergence and block both read & write!
        _run_git(repo, "checkout", "main")
        st_main = json.loads(_run_cli(repo, "sync", "status", "--json"))
        self.assertTrue(st_main["local_dirty"])
        self.assertFalse(st_main["in_sync"])
        self.assertEqual(len(st_main["conflicts"]), 1)

        err_show = _run_cli(repo, "show", fail=True)
        self.assertIn("未同步修改", err_show)
        err_add = _run_cli(repo, "add", "试图写入的新共享节点", fail=True)
        self.assertIn("未同步修改", err_add)

        # Verify private node was NEVER leaked into .inkloop/store/
        store_text = "\n".join(p.read_text(encoding="utf-8") for p in (repo / ".inkloop" / "store" / "nodes").glob("*.md"))
        self.assertNotIn("私有本地节点", store_text)
        self.assertNotIn("试图写入的新共享节点", store_text)
        # And local DB still has the private node intact until user explicitly decides
        with sqlite3.connect(repo / ".inkloop" / "task.db") as conn:
            local_titles = [r[0] for r in conn.execute("SELECT title FROM node").fetchall()]
        self.assertIn("私有本地节点", local_titles)

        # Explicit rebuild cleanly returns to shared main store
        _run_cli(repo, "sync", "rebuild")
        snap = json.loads(_run_cli(repo, "show", "--json"))
        self.assertEqual([n["title"] for n in snap["nodes"]], ["共享节点"])

    def test_p0_ownership_guards_nonempty_dir_remove_store_and_custom_gitignore(self):
        proj = self.base / "ownership-proj"
        proj.mkdir()
        (proj / "docs" / "nodes").mkdir(parents=True)
        intro = proj / "docs" / "nodes" / "intro.md"
        intro.write_text("# User Guide\nDo not delete me!\n", encoding="utf-8")

        _run_cli(proj, "init", "归属保护测试")
        _run_cli(proj, "add", "节点一")

        # 1. Pre-populate custom rules in .inkloop/.gitignore
        custom_gi = proj / ".inkloop" / ".gitignore"
        custom_gi.write_text("# my custom local rule\n*.bak\n", encoding="utf-8")

        # 2. sync enable --dir docs MUST refuse non-empty unmanaged directory and keep intro.md intact
        err_takeover = _run_cli(proj, "sync", "enable", "--dir", "docs", fail=True)
        self.assertIn("非空", err_takeover)
        self.assertTrue(intro.is_file())
        self.assertIn("Do not delete me!", intro.read_text(encoding="utf-8"))

        # 3. Enable in default .inkloop/store: custom .inkloop/.gitignore rule is preserved!
        _run_cli(proj, "sync", "enable")
        gi_text = custom_gi.read_text(encoding="utf-8")
        self.assertIn("# my custom local rule", gi_text)
        self.assertIn("*.bak", gi_text)
        self.assertIn("# >>> inkloop sync >>>", gi_text)
        self.assertIn("task.db", gi_text)

        # 4. Drop unmanaged files inside store/; subsequent writes and disable --remove-store must NEVER delete them
        user_note = proj / ".inkloop" / "store" / "nodes" / "intro.md"
        user_readme = proj / ".inkloop" / "store" / "README.md"
        user_note.write_text("# Hand-written note\n", encoding="utf-8")
        user_readme.write_text("# Store readme\n", encoding="utf-8")

        _run_cli(proj, "add", "节点二")
        self.assertTrue(user_note.is_file())
        self.assertTrue(user_readme.is_file())

        dis = json.loads(_run_cli(proj, "sync", "disable", "--remove-store", "--json"))
        self.assertFalse(dis["enabled"])
        self.assertFalse(dis["removed_store"])  # dir kept because unmanaged files remain
        self.assertGreater(dis["removed_files"], 0)
        self.assertTrue(user_note.is_file())
        self.assertTrue(user_readme.is_file())
        self.assertFalse((proj / ".inkloop" / "store" / "format.json").exists())

    def test_p0_id_collision_rotates_instance_id_blocking_stale_http_writes_for_node_comment_artifact(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # Prepare relative files on both sides so global artifacts can be registered cleanly
        (dev_a / "docs" / "a-doc.md").write_text("# A\n", encoding="utf-8")
        (dev_b / "docs" / "b-doc.md").write_text("# B\n", encoding="utf-8")

        # A creates colliding N-04, C-01, A-03 (earlier UIDs)
        self.assertEqual(_run_cli(dev_a, "add", "A 的节点四", "--body", "A 正文"), "N-04")
        self.assertEqual(_run_cli(dev_a, "comment", "N-01", "A 的评论一"), "C-01")
        self.assertEqual(_run_cli(dev_a, "global", "add", "docs/a-doc.md", "--title", "A 全局文档"), "A-03")
        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "A adds colliding N-04 C-01 A-03")
        _run_git(dev_a, "push")

        # B concurrently creates colliding N-04, C-01, A-03 (later UIDs)
        self.assertEqual(_run_cli(dev_b, "add", "B 的节点四", "--body", "B 正文"), "N-04")
        self.assertEqual(_run_cli(dev_b, "comment", "N-02", "B 的评论一"), "C-01")
        self.assertEqual(_run_cli(dev_b, "global", "add", "docs/b-doc.md", "--title", "B 全局文档"), "A-03")
        _run_git(dev_b, "add", ".")
        _run_git(dev_b, "commit", "-m", "B adds colliding N-04 C-01 A-03")

        # Start InkloopServer on B and capture pre-merge db_id and entity revisions
        app = InkloopServer(dev_b / ".inkloop" / "task.db", port=0)
        httpd = app.build_http_server()
        port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))

        st0, snap0 = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st0, 200)
        stale_db_id = snap0["project"]["db_id"]
        token = snap0["token"]
        stale_headers = {
            "Content-Type": "application/json",
            "X-Inkloop": token,
            "X-Inkloop-Db": stale_db_id,
        }

        # Now merge A into B -> A keeps N-04 / C-01 / A-03, B's entities shift to N-05 / C-02 / A-04
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")

        # Replay B's stale HTTP writes targeting N-04, C-01, A-03 with old X-Inkloop-Db: ALL MUST return 409!
        c_node, b_node = _http_json(
            f"http://127.0.0.1:{port}/api/nodes/update",
            method="POST",
            headers=stale_headers,
            body={"id": "N-04", "revision": 0, "body": "B 的旧草稿覆盖 A"},
        )
        self.assertEqual(c_node, 409)
        self.assertEqual(b_node["code"], "project_db_changed")

        c_comm, b_comm = _http_json(
            f"http://127.0.0.1:{port}/api/comments/edit",
            method="POST",
            headers=stale_headers,
            body={"id": "C-01", "revision": 0, "body": "B 的旧评论覆盖 A"},
        )
        self.assertEqual(c_comm, 409)
        self.assertEqual(b_comm["code"], "project_db_changed")

        c_art, b_art = _http_json(
            f"http://127.0.0.1:{port}/api/artifacts/update",
            method="POST",
            headers=stale_headers,
            body={"id": "A-03", "revision": 0, "title": "B 的旧标题覆盖 A"},
        )
        self.assertEqual(c_art, 409)
        self.assertEqual(b_art["code"], "project_db_changed")

        # Verify A's N-04, C-01, A-03 remain completely intact and instance_id was rotated!
        st1, snap1 = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st1, 200)
        self.assertNotEqual(snap1["project"]["db_id"], stale_db_id)
        nodes_by_id = {n["id"]: n for n in snap1["nodes"]}
        self.assertEqual(nodes_by_id["N-04"]["title"], "A 的节点四")
        self.assertEqual(nodes_by_id["N-04"]["body"], "A 正文")
        self.assertEqual(nodes_by_id["N-01"]["comments"][0]["body"], "A 的评论一")
        arts_by_id = {a["id"]: a for a in snap1["artifacts"]}
        self.assertEqual(arts_by_id["A-03"]["title"], "A 全局文档")

    def test_p1_multifile_write_failure_rolls_back_store_without_orphan_files(self):
        proj = self.base / "fault-proj"
        proj.mkdir()
        _run_cli(proj, "init", "故障回滚测试", "--sync")
        _run_cli(proj, "requirement", "需求一")

        db = Database(proj / ".inkloop" / "task.db")
        service = TaskService(db)
        store = proj / ".inkloop" / "store"
        before_files = sorted(p.relative_to(store).as_posix() for p in store.rglob("*") if p.is_file())

        # Inject OSError on the 2nd file swap when adding a design stage (touches edge + node files)
        real_replace = SyncManager._replace_file
        call_count = {"n": 0}

        def flaky_replace(src, dst):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise OSError("simulated disk full during multi-file commit")
            return real_replace(src, dst)

        with mock.patch.object(SyncManager, "_replace_file", side_effect=flaky_replace):
            with self.assertRaises(OSError):
                service.requirements.add_stage("N-01", "design", title="中断设计", body="不应留下孤儿边")

        # Both SQLite and store rolled back cleanly — zero orphan files, next read succeeds cleanly!
        after_files = sorted(p.relative_to(store).as_posix() for p in store.rglob("*") if p.is_file())
        self.assertEqual(before_files, after_files)
        snap = json.loads(_run_cli(proj, "show", "--json"))
        self.assertEqual([n["id"] for n in snap["nodes"]], ["N-01"])
        self.assertEqual(snap["edges"], [])

    def test_p1_disable_sync_materializes_cold_clone_and_pulled_updates_before_disabling(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()

        # Case 1: Cold clone (no task.db yet) runs `sync disable --remove-store`: MUST materialize task.db first!
        self.assertFalse((dev_b / ".inkloop" / "task.db").exists())
        dis_cold = json.loads(_run_cli(dev_b, "sync", "disable", "--remove-store", "--json"))
        self.assertFalse(dis_cold["enabled"])
        self.assertTrue(dis_cold["materialized_db"])
        self.assertTrue(dis_cold["removed_store"])
        self.assertTrue((dev_b / ".inkloop" / "task.db").is_file())
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b["nodes"]], ["N-01", "N-02", "N-03"])

        # Case 2: Existing task.db pulls newer commit from A, then runs `sync disable` without running `show` first
        _run_cli(dev_a, "add", "最新拉取的节点四")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add N-04")
        _run_git(dev_a, "push")

        dev_c = self.base / "device-c"
        _run_git(self.base, "clone", str(self.base / "remote.git"), str(dev_c))
        _run_git(dev_c, "checkout", "HEAD~1")
        _run_cli(dev_c, "show", "--json")  # builds task.db with 3 nodes
        _run_git(dev_c, "checkout", "main")  # store now has 4 nodes, task.db still has 3
        dis_pull = json.loads(_run_cli(dev_c, "sync", "disable", "--json"))
        self.assertTrue(dis_pull["materialized_db"])
        snap_c = json.loads(_run_cli(dev_c, "show", "--json"))
        self.assertEqual(len(snap_c["nodes"]), 4)
        self.assertEqual(snap_c["nodes"][3]["title"], "最新拉取的节点四")

    def test_p1_git_modify_delete_unmerged_conflict_detected(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # Device A removes global artifact A-01 (deletes artifacts/a_*.json)
        _run_cli(dev_a, "artifact", "remove", "A-01")
        _run_git(dev_a, "add", "-A", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A removes global artifact A-01")
        _run_git(dev_a, "push")

        # Device B marks A-01 stale (modifies artifacts/a_*.json)
        _run_cli(dev_b, "global", "stale", "A-01", "--reason", "待同步")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B marks A-01 stale")

        # Git merge produces modify/delete conflict (no <<<<<<< markers inside file, only unmerged index entry!)
        merge_proc = _run_git(dev_b, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertGreaterEqual(len(st["conflicts"]), 1)
        self.assertTrue(any("未合并" in c["reason"] for c in st["conflicts"]))

        err_add = _run_cli(dev_b, "add", "冲突期间不允许写入", fail=True)
        self.assertIn("未合并", err_add)
        err_show = _run_cli(dev_b, "show", fail=True)
        self.assertIn("未合并", err_show)

        # Resolve Git modify/delete conflict by keeping B's modified artifact (git add) and rebuilding
        _run_git(dev_b, "add", ".inkloop")
        _run_cli(dev_b, "sync", "rebuild")
        snap = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(snap["artifacts"][0]["freshness"], "stale")

    def test_p1_export_runs_full_semantic_validation_and_supports_force_recovery(self):
        proj = self.base / "export-val-proj"
        proj.mkdir()
        _run_cli(proj, "init", "导出校验测试", "--sync")
        _run_cli(proj, "add", "节点一")
        _run_cli(proj, "comment", "N-01", "引用节点一的评论")

        # Delete node file while comment file still references it
        node_files = list((proj / ".inkloop" / "store" / "nodes").glob("*.md"))
        self.assertEqual(len(node_files), 1)
        node_files[0].unlink()

        # Normal `sync export` MUST fail semantic validation instead of silently overwriting
        err_exp = _run_cli(proj, "sync", "export", fail=True)
        self.assertIn("引用的节点不存在", err_exp)

        # Explicit `sync export --force` recovers from healthy local DB
        res_force = json.loads(_run_cli(proj, "sync", "export", "--force", "--json"))
        self.assertEqual(res_force["action"], "exported")
        st = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertTrue(st["in_sync"])
        self.assertEqual(st["conflicts"], [])

    def test_p2_dag_cycle_detection_reports_only_cycle_edges_not_downstream_branch(self):
        proj = self.base / "scc-cycle-proj"
        proj.mkdir()
        _run_cli(proj, "init", "SCC 精准环定位", "--sync")
        _run_cli(proj, "add", "A")  # N-01
        _run_cli(proj, "add", "B")  # N-02
        _run_cli(proj, "add", "C")  # N-03 (downstream of B)
        _run_cli(proj, "add", "X")  # N-04 (upstream of A)

        with sqlite3.connect(proj / ".inkloop" / "task.db") as conn:
            u_a, u_b, u_c, u_x = [r[0] for r in conn.execute("SELECT uid FROM node ORDER BY id").fetchall()]
        edges_dir = proj / ".inkloop" / "store" / "edges"
        for src, dst in ((u_a, u_b), (u_b, u_a), (u_b, u_c), (u_x, u_a)):
            (edges_dir / f"{src}__{dst}.json").write_text(
                json.dumps({"from_uid": src, "to_uid": dst, "relation": "depends"}) + "\n",
                encoding="utf-8",
            )

        st = json.loads(_run_cli(proj, "sync", "status", "--json"))
        reported_paths = {c["path"] for c in st["conflicts"]}
        self.assertEqual(
            reported_paths,
            {
                f".inkloop/store/edges/{u_a}__{u_b}.json",
                f".inkloop/store/edges/{u_b}__{u_a}.json",
            },
        )

    def test_p2_custom_dir_gitignore_warning_and_cloned_whitelist_workflow(self):
        remote = self.base / "gi-remote.git"
        _run_git(self.base, "init", "--bare", str(remote))
        dev_a = self.base / "gi-dev-a"
        _run_git(self.base, "clone", str(remote), str(dev_a))
        _run_git(dev_a, "checkout", "-b", "main")

        # Root .gitignore ignores .inkloop/: enabling with custom --dir MUST still warn about .inkloop/sync.json
        (dev_a / ".gitignore").write_text(".inkloop/\n", encoding="utf-8")
        _run_cli(dev_a, "init", "自定义目录测试")
        _run_cli(dev_a, "add", "节点一")
        en = json.loads(_run_cli(dev_a, "sync", "enable", "--dir", ".inkloop-sync", "--json"))
        self.assertIn(".inkloop/sync.json", en["gitignore_warning"])

        # Follow documented whitelist snippet -> warning clears and fresh clone works immediately
        (dev_a / ".gitignore").write_text(".inkloop/*\n!.inkloop/.gitignore\n!.inkloop/sync.json\n", encoding="utf-8")
        st = json.loads(_run_cli(dev_a, "sync", "status", "--json"))
        self.assertEqual(st["gitignore_warning"], "")

        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "custom dir with whitelisted sync.json")
        _run_git(dev_a, "push", "-u", "origin", "main")

        dev_b = self.base / "gi-dev-b"
        _run_git(self.base, "clone", str(remote), str(dev_b))
        self.assertFalse((dev_b / ".inkloop" / "task.db").exists())
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["title"] for n in snap_b["nodes"]], ["节点一"])

    def test_r2_p0_sync_json_without_store_blocks_ordinary_writes_without_creating_files(self):
        proj = self.base / "missing-store-proj"
        proj.mkdir()
        _run_cli(proj, "init", "原有私密任务")
        _run_cli(proj, "add", "已有私有节点")

        # Only sync.json is pulled (store directory is missing)
        (proj / ".inkloop" / "sync.json").write_text(
            json.dumps({"enabled": True, "format_version": 1, "store_dir": ".inkloop/store"}) + "\n",
            encoding="utf-8",
        )
        store_dir = proj / ".inkloop" / "store"
        self.assertFalse(store_dir.exists())

        # Ordinary add and show MUST fail and create ZERO shared files
        err_add = _run_cli(proj, "add", "试图新增的节点", fail=True)
        self.assertIn("缺少有效任务文件", err_add)
        self.assertFalse(store_dir.exists())

        err_show = _run_cli(proj, "show", fail=True)
        self.assertIn("缺少有效任务文件", err_show)
        self.assertFalse(store_dir.exists())

        # Local DB remained intact (only original private node)
        with sqlite3.connect(proj / ".inkloop" / "task.db") as conn:
            titles = [r[0] for r in conn.execute("SELECT title FROM node ORDER BY id").fetchall()]
        self.assertEqual(titles, ["已有私有节点"])

        # Explicit `sync export --force` initializes store intentionally
        res = json.loads(_run_cli(proj, "sync", "export", "--force", "--json"))
        self.assertEqual(res["action"], "exported")
        self.assertTrue((store_dir / "format.json").is_file())

    def test_r2_p0_old_cli_edits_and_inserts_detected_via_db_content_digest(self):
        repo = self.base / "old-cli-mix-repo"
        repo.mkdir()
        _run_git(repo, "init")
        _run_git(repo, "checkout", "-b", "legacy")
        (repo / "README.md").write_text("# base\n", encoding="utf-8")
        _run_git(repo, "add", "README.md")
        _run_git(repo, "commit", "-m", "base")

        _run_git(repo, "checkout", "-b", "main")
        _run_cli(repo, "init", "共享任务", "--sync")
        _run_cli(repo, "add", "既有共享节点", "--body", "原始正文")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "enable sync on main")

        db_path = repo / ".inkloop" / "task.db"
        store_nodes = repo / ".inkloop" / "store" / "nodes"

        # Subcase 1: Simulate old CLI (1a4c916) editing an EXISTING node (UID already non-empty, local_dirty still '0')
        _run_git(repo, "checkout", "legacy")
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE node SET body='旧版本CLI私自编辑的正文', revision=revision+1 WHERE id=1")
            conn.commit()
        _run_git(repo, "checkout", "main")

        st_edit = json.loads(_run_cli(repo, "sync", "status", "--json"))
        self.assertTrue(st_edit["local_dirty"])
        self.assertFalse(st_edit["in_sync"])
        self.assertEqual(len(st_edit["conflicts"]), 1)
        _run_cli(repo, "add", "不应泄漏的写入", fail=True)
        store_text = "\n".join(p.read_text(encoding="utf-8") for p in store_nodes.glob("*.md"))
        self.assertNotIn("旧版本CLI私自编辑的正文", store_text)

        # Recover back to main store cleanly
        _run_cli(repo, "sync", "rebuild")

        # Subcase 2: Simulate old CLI (1a4c916) inserting a NEW private node (empty uid, local_dirty still '0')
        _run_git(repo, "checkout", "legacy")
        with sqlite3.connect(db_path) as conn:
            conn.execute("INSERT INTO node(title, body, status) VALUES('旧版本CLI私有节点', '私有内容', 'todo')")
            conn.commit()
        _run_git(repo, "checkout", "main")

        st_ins = json.loads(_run_cli(repo, "sync", "status", "--json"))
        self.assertTrue(st_ins["local_dirty"])
        self.assertFalse(st_ins["in_sync"])
        _run_cli(repo, "add", "再次试图新增", fail=True)
        store_text2 = "\n".join(p.read_text(encoding="utf-8") for p in store_nodes.glob("*.md"))
        self.assertNotIn("旧版本CLI私有节点", store_text2)

    def test_r2_p0_branch_switch_id_disappear_then_reuse_blocks_stale_http_write(self):
        repo = self.base / "id-reuse-repo"
        repo.mkdir()
        _run_git(repo, "init")
        _run_git(repo, "checkout", "-b", "main")
        _run_cli(repo, "init", "分支编号复用测试", "--sync")
        _run_cli(repo, "add", "主干节点一", "--body", "N-01")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "main with N-01")

        # Switch to topic and add N-02
        _run_git(repo, "checkout", "-b", "topic")
        self.assertEqual(_run_cli(repo, "add", "topic 节点二", "--body", "topic 正文"), "N-02")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "topic adds N-02")

        app = InkloopServer(repo / ".inkloop" / "task.db", port=0)
        httpd = app.build_http_server()
        port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))

        # Record topic's db_id and N-02 (revision 0)
        st_topic, snap_topic = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st_topic, 200)
        topic_db_id = snap_topic["project"]["db_id"]
        token = snap_topic["token"]
        self.assertEqual([n["id"] for n in snap_topic["nodes"]], ["N-01", "N-02"])

        # Switch back to main -> GET /api/task confirms N-02 disappeared and db_id rotated!
        _run_git(repo, "checkout", "main")
        st_main1, snap_main1 = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st_main1, 200)
        self.assertEqual([n["id"] for n in snap_main1["nodes"]], ["N-01"])
        self.assertNotEqual(snap_main1["project"]["db_id"], topic_db_id)

        # Add a new node on main reusing N-02 (revision 0)
        self.assertEqual(_run_cli(repo, "add", "main 新节点二", "--body", "main 原始正文"), "N-02")

        # Replay topic's stale POST /api/nodes/update targeting N-02 with topic_db_id & revision=0 -> MUST return 409!
        code, resp = _http_json(
            f"http://127.0.0.1:{port}/api/nodes/update",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Inkloop": token,
                "X-Inkloop-Db": topic_db_id,
            },
            body={"id": "N-02", "revision": 0, "body": "来自 topic 旧页的误写草稿"},
        )
        self.assertEqual(code, 409)
        self.assertEqual(resp["code"], "project_db_changed")

        # Verify main's new N-02 body was NOT overwritten
        st_main2, snap_main2 = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st_main2, 200)
        self.assertEqual(snap_main2["nodes"][1]["body"], "main 原始正文")

    def test_r2_p1_normal_export_refuses_unimported_remote_updates_and_diverged_task_uid(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # Device A adds N-04 and pushes; Device B pulls WITHOUT running show
        self.assertEqual(_run_cli(dev_a, "add", "远端新增节点四"), "N-04")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A adds N-04")
        _run_git(dev_a, "push")

        _run_git(dev_b, "pull", "--ff-only", "origin", "main")

        # Normal `sync export` MUST refuse overwriting un-imported remote node!
        err_exp = _run_cli(dev_b, "sync", "export", fail=True)
        self.assertIn("尚未导入", err_exp)

        # Remote node is still intact and visible on subsequent show
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b["nodes"]], ["N-01", "N-02", "N-03", "N-04"])
        self.assertEqual(snap_b["nodes"][3]["title"], "远端新增节点四")

        # Mismatched task_uid: normal `sync export` MUST refuse; `--force` succeeds
        other = self.base / "other-task-uid"
        other.mkdir()
        _run_cli(other, "init", "另一个任务", "--sync")
        _run_cli(other, "add", "其他节点")
        import shutil

        shutil.rmtree(dev_b / ".inkloop" / "store")
        shutil.copytree(other / ".inkloop" / "store", dev_b / ".inkloop" / "store")
        err_uid = _run_cli(dev_b, "sync", "export", fail=True)
        self.assertIn("task_uid", err_uid)
        res_force = json.loads(_run_cli(dev_b, "sync", "export", "--force", "--json"))
        self.assertEqual(res_force["action"], "exported")

    def test_r2_p1_sqlite_commit_lock_timeout_rolls_back_store_files(self):
        proj = self.base / "lock-timeout-proj"
        proj.mkdir()
        _run_cli(proj, "init", "提交锁超时回滚测试", "--sync")
        _run_cli(proj, "add", "原始节点一")

        db_path = proj / ".inkloop" / "task.db"
        store_nodes = proj / ".inkloop" / "store" / "nodes"
        before_files = sorted(p.name for p in store_nodes.glob("*.md"))
        self.assertEqual(len(before_files), 1)

        # Hold an open SQLite SHARED read lock so writer's COMMIT times out with "database is locked"
        reader = sqlite3.connect(db_path, isolation_level=None)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM node").fetchall()

        writer_db = Database(db_path, connect_timeout=0.1)
        writer_svc = TaskService(writer_db)
        with self.assertRaises(sqlite3.OperationalError):
            writer_svc.add_node("提交超时节点")

        reader.execute("ROLLBACK")
        reader.close()

        # Both SQLite AND store MUST have ONLY the original node — failed write must NEVER resurrect!
        after_files = sorted(p.name for p in store_nodes.glob("*.md"))
        self.assertEqual(after_files, before_files)
        snap = json.loads(_run_cli(proj, "show", "--json"))
        self.assertEqual([n["title"] for n in snap["nodes"]], ["原始节点一"])

    def test_r2_p2_force_export_refuses_corrupt_uid_named_blocking_file(self):
        proj = self.base / "corrupt-uid-file-proj"
        proj.mkdir()
        _run_cli(proj, "init", "损坏UID文件测试", "--sync")
        _run_cli(proj, "add", "健康节点")

        bad_file = proj / ".inkloop" / "store" / "nodes" / "n_1798643370487_1234abcd.md"
        bad_file.write_text("这是一份缺少 Frontmatter 的损坏文件\n", encoding="utf-8")

        # `sync export --force` MUST NOT falsely report success while leaving bad_file blocking future reads
        err_force = _run_cli(proj, "sync", "export", "--force", fail=True)
        self.assertIn("n_1798643370487_1234abcd.md", err_force)
        self.assertTrue(bad_file.is_file())  # preserved untouched for user inspection

        # Once user removes the blocking file, force export succeeds and status is clean
        bad_file.unlink()
        res = json.loads(_run_cli(proj, "sync", "export", "--force", "--json"))
        self.assertEqual(res["action"], "exported")
        st = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertTrue(st["in_sync"])
        self.assertEqual(st["conflicts"], [])

    def test_r2_p2_external_git_worktree_subdir_succeeds_while_root_refused(self):
        sync_repo = self.base / "sync-branch-repo"
        sync_repo.mkdir()
        _run_git(sync_repo, "init")
        _run_git(sync_repo, "checkout", "-b", "main")
        (sync_repo / "README.md").write_text("# sync repo\n", encoding="utf-8")
        _run_git(sync_repo, "add", "README.md")
        _run_git(sync_repo, "commit", "-m", "init sync repo")

        worktree = self.base / "inkloop-sync-worktree"
        _run_git(sync_repo, "worktree", "add", "-b", "inkloop-sync", str(worktree))

        proj = self.base / "app-proj"
        proj.mkdir()
        _run_cli(proj, "init", "业务项目")
        _run_cli(proj, "add", "业务节点一")

        # Worktree root contains .git -> refused cleanly
        err_root = _run_cli(proj, "sync", "enable", "--external-dir", str(worktree), fail=True)
        self.assertIn("非空", err_root)

        # Dedicated subdirectory inside worktree -> succeeds cleanly!
        res = json.loads(_run_cli(proj, "sync", "enable", "--external-dir", str(worktree / "store"), "--json"))
        self.assertEqual(res["mode"], "external")
        self.assertTrue((worktree / "store" / "format.json").is_file())

    def test_r3_p0_concurrent_external_writers_and_mid_tx_git_pull_never_delete_new_nodes(self):
        # Subcase 1: Project A and Project B share the same --external-dir; concurrent writes serialize cleanly
        shared_store = self.base / "shared-external-store"
        proj_a = self.base / "ext-proj-a"
        proj_b = self.base / "ext-proj-b"
        proj_a.mkdir()
        proj_b.mkdir()

        _run_cli(proj_a, "init", "共享外部目录任务")
        _run_cli(proj_a, "add", "初始节点一", "--body", "初始内容")
        _run_cli(proj_a, "sync", "enable", "--external-dir", str(shared_store))
        _run_cli(proj_b, "sync", "enable", "--external-dir", str(shared_store))
        self.assertEqual(len(json.loads(_run_cli(proj_b, "show", "--json"))["nodes"]), 1)

        # Pause A inside its transaction right before export while B starts a real CLI write in parallel.
        # Because store_lock serializes both projects on the shared store, B waits cleanly until A commits,
        # then imports A's update and adds B's node without losing either!
        entered_a = threading.Event()
        release_a = threading.Event()
        real_export = SyncManager.export_from_connection

        def paused_export_for_a(self_mgr, conn, store_dir, *, expected_store_fp=None):
            if self_mgr.project_root == proj_a.resolve():
                entered_a.set()
                release_a.wait(timeout=5)
            return real_export(self_mgr, conn, store_dir, expected_store_fp=expected_store_fp)

        a_errors = []

        def run_a():
            try:
                svc_a = TaskService(Database(proj_a / ".inkloop" / "task.db"))
                svc_a.update_node("N-01", {"body": "A 更新后的内容"})
            except BaseException as exc:
                a_errors.append(exc)

        b_done = threading.Event()
        b_out = []

        def run_b():
            b_out.append(_run_cli(proj_b, "add", "B 并发新增节点二"))
            b_done.set()

        with mock.patch.object(SyncManager, "export_from_connection", autospec=True, side_effect=paused_export_for_a):
            t_a = threading.Thread(target=run_a)
            t_a.start()
            self.assertTrue(entered_a.wait(timeout=5))
            t_b = threading.Thread(target=run_b)
            t_b.start()
            # B must be blocked on store_lock while A is in flight (cannot race past A)
            self.assertFalse(b_done.wait(timeout=0.3))
            release_a.set()
            t_a.join(timeout=5)
            t_b.join(timeout=5)

        self.assertEqual(a_errors, [])
        self.assertEqual(b_out, ["N-02"])
        snap_a = json.loads(_run_cli(proj_a, "show", "--json"))
        snap_b = json.loads(_run_cli(proj_b, "show", "--json"))
        self.assertEqual([n["title"] for n in snap_a["nodes"]], ["初始节点一", "B 并发新增节点二"])
        self.assertEqual(snap_a["nodes"][0]["body"], "A 更新后的内容")
        self.assertEqual([n["title"] for n in snap_b["nodes"]], ["初始节点一", "B 并发新增节点二"])

        # Subcase 2: Out-of-band `git pull --ff-only` runs mid-transaction (bypasses Inkloop locks) -> CAS aborts!
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")
        self.assertEqual(_run_cli(dev_a, "add", "远端刚拉取的节点四"), "N-04")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "remote adds N-04")
        _run_git(dev_a, "push")

        pulled_once = {"done": False}

        def pull_before_export(self_mgr, conn, store_dir, *, expected_store_fp=None):
            if not pulled_once["done"] and self_mgr.project_root == dev_b.resolve():
                pulled_once["done"] = True
                _run_git(dev_b, "pull", "--ff-only", "origin", "main")
            return real_export(self_mgr, conn, store_dir, expected_store_fp=expected_store_fp)

        svc_b = TaskService(Database(dev_b / ".inkloop" / "task.db"))
        with mock.patch.object(SyncManager, "export_from_connection", autospec=True, side_effect=pull_before_export):
            with self.assertRaises(ConflictError) as ctx:
                svc_b.update_node("N-02", {"body": "B 本地修改"})
        self.assertEqual(ctx.exception.code, "sync_store_changed")
        # Git working tree must stay clean — newly pulled N-04 MUST NOT be marked deleted!
        self.assertEqual(_run_git(dev_b, "status", "--porcelain").stdout.strip(), "")
        # Retry succeeds and preserves BOTH pulled N-04 and B's update to N-02!
        svc_b.update_node("N-02", {"body": "B 本地修改"})
        snap_final = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_final["nodes"]], ["N-01", "N-02", "N-03", "N-04"])
        self.assertEqual(snap_final["nodes"][1]["body"], "B 本地修改")
        self.assertEqual(snap_final["nodes"][3]["title"], "远端刚拉取的节点四")

    def test_r3_p1_keyboard_interrupt_during_file_replace_rolls_back_without_orphan_edges(self):
        proj = self.base / "sigint-proj"
        proj.mkdir()
        _run_cli(proj, "init", "中断回滚测试", "--sync")
        _run_cli(proj, "requirement", "需求一")

        db = Database(proj / ".inkloop" / "task.db")
        service = TaskService(db)
        store = proj / ".inkloop" / "store"

        def snapshot_dir(root: Path) -> dict:
            return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

        before_contents = snapshot_dir(store)
        real_replace = SyncManager._replace_file
        call_count = {"n": 0}

        def interrupt_on_second(src, dst):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise KeyboardInterrupt("simulated Ctrl+C during second file replace")
            return real_replace(src, dst)

        with mock.patch.object(SyncManager, "_replace_file", side_effect=interrupt_on_second):
            with self.assertRaises(KeyboardInterrupt):
                service.requirements.add_stage("N-01", "design", title="被 Ctrl+C 中断的设计", body="不应残留孤儿边")

        # Exact byte-for-byte store equality (no orphan edge, no stray temp files), and clean status/show!
        self.assertEqual(snapshot_dir(store), before_contents)
        st = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertTrue(st["in_sync"])
        self.assertEqual(st["conflicts"], [])
        snap = json.loads(_run_cli(proj, "show", "--json"))
        self.assertEqual([n["id"] for n in snap["nodes"]], ["N-01"])
        self.assertEqual(snap["edges"], [])

    def test_r3_p1_switching_sync_dir_after_pull_syncs_pending_remote_updates_first(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "show", "--json")

        # A adds N-04 and pushes; B pulls WITHOUT running `show`, then switches to an empty external dir
        self.assertEqual(_run_cli(dev_a, "add", "拉取后待切换同步的新节点"), "N-04")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A adds N-04")
        _run_git(dev_a, "push")

        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        new_ext = self.base / "new-empty-external-store"
        res = json.loads(_run_cli(dev_b, "sync", "enable", "--external-dir", str(new_ext), "--json"))
        self.assertEqual(res["mode"], "external")

        # Both the new external store AND B's task view MUST include the newly pulled N-04!
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b["nodes"]], ["N-01", "N-02", "N-03", "N-04"])
        self.assertEqual(snap_b["nodes"][3]["title"], "拉取后待切换同步的新节点")
        self.assertEqual(len(list((new_ext / "nodes").glob("*.md"))), 4)

    def test_r3_p1_concurrent_replies_keep_chronological_order_and_pending_status(self):
        import time

        _, dev_a, dev_b = self._setup_synced_git_pair()
        self.assertEqual(_run_cli(dev_a, "comment", "N-01", "原始评论"), "C-01")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add shared C-01")
        _run_git(dev_a, "push")
        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        _run_cli(dev_b, "show", "--json")

        # Strictly ordered timestamps: T1 A reply -> T2 B reply -> T3 A edit C-01 -> T4 A reply
        _run_cli(dev_a, "reply", "C-01", "A 旧回复")
        time.sleep(0.02)
        _run_cli(dev_b, "reply", "C-01", "B 旧回复")
        time.sleep(0.02)
        _run_cli(dev_a, "edit", "C-01", "A 编辑后的评论")
        time.sleep(0.02)
        _run_cli(dev_a, "reply", "C-01", "A 编辑后的回复")

        # On A, comment is already replied after edit -> pending must be empty
        self.assertEqual(json.loads(_run_cli(dev_a, "show", "--json"))["pending"], [])

        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A replies, edits, replies")
        _run_git(dev_a, "push")

        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B replies concurrently")
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_git(dev_b, "push", "origin", "main")

        # Verify on existing merged DB (Device B)
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(snap_b["pending"], [])
        c_b = snap_b["nodes"][0]["comments"][0]
        self.assertFalse(c_b["pending"])
        self.assertEqual([r["body"] for r in c_b["replies"]], ["A 旧回复", "B 旧回复", "A 编辑后的回复"])

        # Verify on a fresh cold clone (rebuild from scratch)
        dev_c = self.base / "device-c-replies"
        _run_git(self.base, "clone", str(self.base / "remote.git"), str(dev_c))
        snap_c = json.loads(_run_cli(dev_c, "show", "--json"))
        self.assertEqual(snap_c["pending"], [])
        c_c = snap_c["nodes"][0]["comments"][0]
        self.assertFalse(c_c["pending"])
        self.assertEqual([r["body"] for r in c_c["replies"]], ["A 旧回复", "B 旧回复", "A 编辑后的回复"])

    def test_r3_p2_literal_git_conflict_example_in_body_round_trips_and_detects_real_conflict(self):
        remote = self.base / "conflict-doc-remote.git"
        _run_git(self.base, "init", "--bare", str(remote))
        dev_a = self.base / "conflict-doc-a"
        _run_git(self.base, "clone", str(remote), str(dev_a))
        _run_git(dev_a, "checkout", "-b", "main")

        example_body = (
            "冲突解决示例：\n\n"
            "```text\n"
            "<<<<<<< HEAD\n"
            "本地内容\n"
            "=======\n"
            "远端内容\n"
            ">>>>>>> origin/main\n"
            "```\n\n"
            "字面反斜杠示例：\n"
            "\\<<<<<<< literal\n"
        )
        _run_cli(dev_a, "init", "文档含冲突示例", "--sync")
        _run_cli(dev_a, "add", "冲突示例节点", "--body", example_body)

        # Original repo `sync status` reports clean & in_sync (no false conflict)
        st_a = json.loads(_run_cli(dev_a, "sync", "status", "--json"))
        self.assertTrue(st_a["in_sync"])
        self.assertEqual(st_a["conflicts"], [])

        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "add node containing conflict marker example")
        _run_git(dev_a, "push", "-u", "origin", "main")

        # Fresh clone rebuilds cleanly and restores the EXACT original body byte-for-byte!
        dev_b = self.base / "conflict-doc-b"
        _run_git(self.base, "clone", str(remote), str(dev_b))
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(snap_b["nodes"][0]["body"], example_body.strip())
        _run_cli(dev_b, "sync", "rebuild")

        # Real Git merge conflict on that SAME node file is STILL detected accurately!
        _run_cli(dev_a, "update", "N-01", "--body", example_body + "\nA 追加行")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A appends line")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "update", "N-01", "--body", example_body + "\nB 追加行")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B appends conflicting line")
        merge_proc = _run_git(dev_b, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        st_conflict = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertEqual(len(st_conflict["conflicts"]), 1)
        self.assertEqual(st_conflict["conflicts"][0]["reason"], "检测到 Git 合并冲突标记")
        self.assertTrue(len(st_conflict["conflicts"][0]["lines"]) >= 1)


if __name__ == "__main__":
    unittest.main()
