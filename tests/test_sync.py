import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from helpers import ROOT

from inkloop.db import Database
from inkloop.projects import ProjectRegistry
from inkloop.server import InkloopServer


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

        # Resolve conflict markers in the node file (combining both edits)
        conflict_file = dev_b / conflict["path"]
        raw_text = conflict_file.read_text(encoding="utf-8")
        self.assertIn("<<<<<<<", raw_text)
        # Keep frontmatter and write merged body cleanly
        front_end = raw_text.find("\n---\n")
        self.assertGreater(front_end, 0)
        resolved_text = raw_text[: front_end + 5] + "设备 A 与设备 B 合并后的第一段\n\n第二段说明\n"
        conflict_file.write_text(resolved_text, encoding="utf-8")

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
        _run_cli(dev_b, "sync", "disable")
        _run_cli(dev_b, "add", "仅存在于本地库的新节点")
        err_div = _run_cli(dev_b, "sync", "enable", fail=True)
        self.assertIn("内容不一致", err_div)
        # Explicit sync export is allowed once sync.json is enabled or via disable/rebuild
        (dev_b / ".inkloop" / "sync.json").write_text(
            json.dumps({"enabled": True, "format_version": 1, "store_dir": ".inkloop/store"}) + "\n",
            encoding="utf-8",
        )
        _run_cli(dev_b, "sync", "export")
        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertTrue(st["in_sync"])


if __name__ == "__main__":
    unittest.main()
