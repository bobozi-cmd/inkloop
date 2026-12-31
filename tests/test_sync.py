import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from helpers import ROOT

from inkloop.db import Database
from inkloop.domain import ConflictError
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
        _run_git(self.base, "init", "--bare", "--initial-branch=main", str(remote))

        dev_a = self.base / "device-a"
        _run_git(self.base, "clone", str(remote), str(dev_a))
        _run_git(dev_a, "checkout", "-b", "main")

        # Create relative-path artifacts in repo
        (dev_a / "docs").mkdir()
        (dev_a / "docs" / "arch.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        (dev_a / "docs" / "spec.md").write_text("# Spec\n\nInitial spec\n", encoding="utf-8")

        _run_cli(dev_a, "init", "跨设备协同任务", "--goal", "验证手动显式同步与 Git 合并", "--sync")
        self.assertEqual(_run_cli(dev_a, "add", "节点一", "--body", "第一段说明\n\n第二段说明", "--status", "active"), "N-01")
        self.assertEqual(_run_cli(dev_a, "add", "节点二", "--body", "待处理事项", "--status", "todo"), "N-02")
        self.assertEqual(_run_cli(dev_a, "add", "节点三", "--body", "后续检查", "--status", "todo"), "N-03")
        self.assertEqual(_run_cli(dev_a, "global", "add", "docs/arch.svg", "--title", "架构图", "--category", "设计", "--node", "N-01"), "A-01")
        self.assertEqual(_run_cli(dev_a, "artifact", "add", "N-01", "docs/spec.md"), "A-02")

        # Daily edits stay purely local until explicit `inkloop sync`
        st_before = json.loads(_run_cli(dev_a, "sync", "status", "--json"))
        self.assertEqual(st_before["state"], "local_ahead")
        self.assertEqual(len(list((dev_a / ".inkloop" / "store" / "nodes").glob("*.md"))), 0)

        synced = json.loads(_run_cli(dev_a, "sync", "--json"))
        self.assertEqual(synced["action"], "exported")
        st_after = json.loads(_run_cli(dev_a, "sync", "status", "--json"))
        self.assertEqual(st_after["state"], "in_sync")
        self.assertTrue(st_after["in_sync"])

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

    def test_dual_device_git_concurrent_edits_manual_sync_and_serve(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()

        # Fresh clone on Device B: `show` gives a clear hint without implicitly creating task.db
        hint = _run_cli(dev_b, "show", fail=True)
        self.assertIn("inkloop sync", hint)
        self.assertFalse((dev_b / ".inkloop" / "task.db").exists())

        st_cold = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertEqual(st_cold["state"], "cold_clone")
        self.assertTrue(st_cold["store_ahead"])

        # Explicit `inkloop sync` imports cold clone cleanly without dirtying Git
        imp0 = json.loads(_run_cli(dev_b, "sync", "--json"))
        self.assertEqual(imp0["action"], "imported")
        self.assertEqual(imp0["state"], "cold_clone")
        self.assertTrue((dev_b / ".inkloop" / "task.db").is_file())
        self.assertEqual(_run_git(dev_b, "status", "--porcelain").stdout.strip(), "")

        # Running `inkloop sync` again is a clean no-op
        noop = json.loads(_run_cli(dev_b, "sync", "--json"))
        self.assertEqual(noop["action"], "noop")
        self.assertEqual(noop["state"], "in_sync")

        snap_b0 = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b0["nodes"]], ["N-01", "N-02", "N-03"])

        # Concurrent offline work:
        # Device A: comment + reply under N-01, update N-02 status & body -> explicit sync -> commit & push
        c_a = _run_cli(dev_a, "comment", "N-01", "设备 A 在 N-01 留下的反馈")
        self.assertEqual(c_a, "C-01")
        _run_cli(dev_a, "reply", c_a, "设备 A 的回复")
        _run_cli(dev_a, "update", "N-02", "--status", "active", "--body", "设备 A 已接手 N-02")
        self.assertEqual(_run_git(dev_a, "status", "--porcelain").stdout.strip(), "")  # still pure local!
        self.assertEqual(json.loads(_run_cli(dev_a, "sync", "--json"))["action"], "exported")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "device A: comment on N-01 and update N-02")
        _run_git(dev_a, "push")

        # Device B: comment under N-03 (ALSO local C-01!) + new independent requirement + design stage -> sync -> commit
        c_b = _run_cli(dev_b, "comment", "N-03", "设备 B 在 N-03 留下的反馈")
        self.assertEqual(c_b, "C-01")
        req_b = _run_cli(dev_b, "requirement", "设备 B 提出的独立需求", "--body", "支持多端合并")
        self.assertEqual(req_b, "N-04")
        des_b = _run_cli(dev_b, "stage", req_b, "design", "--title", "方案草案", "--body", "详细设计")
        self.assertEqual(des_b, "N-05")
        self.assertEqual(json.loads(_run_cli(dev_b, "sync", "--json"))["action"], "exported")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "device B: comment on N-03 and add requirement")

        # Merge Device A into Device B via real Git merge — ZERO conflicts!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_git(dev_b, "push", "origin", "main")
        _run_git(dev_a, "pull", "--ff-only", "origin", "main")

        # Both sides detect store_ahead and import cleanly via `inkloop sync`
        self.assertEqual(json.loads(_run_cli(dev_a, "sync", "status", "--json"))["state"], "store_ahead")
        self.assertEqual(json.loads(_run_cli(dev_b, "sync", "status", "--json"))["state"], "store_ahead")
        self.assertEqual(json.loads(_run_cli(dev_a, "sync", "--json"))["action"], "imported")
        self.assertEqual(json.loads(_run_cli(dev_b, "sync", "--json"))["action"], "imported")

        snap_a = json.loads(_run_cli(dev_a, "show", "--json"))
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))

        def _strip_local_revisions(snap: dict) -> dict:
            out = json.loads(json.dumps(snap))
            for art in out.get("artifacts", []):
                art.pop("revision", None)
            for node in out.get("nodes", []):
                node.pop("revision", None)
                for comment in node.get("comments", []):
                    comment.pop("revision", None)
            return out

        # Both devices must see identical deterministic merged domain state!
        self.assertEqual(_strip_local_revisions(snap_a), _strip_local_revisions(snap_b))
        by_id = {n["id"]: n for n in snap_b["nodes"]}
        self.assertEqual(set(by_id.keys()), {"N-01", "N-02", "N-03", "N-04", "N-05"})
        self.assertEqual(by_id["N-02"]["status"], "active")
        self.assertEqual(by_id["N-02"]["body"], "设备 A 已接手 N-02")
        self.assertEqual(by_id["N-01"]["comments"][0]["body"], "设备 A 在 N-01 留下的反馈")
        self.assertEqual(by_id["N-01"]["comments"][0]["replies"][0]["body"], "设备 A 的回复")
        self.assertEqual(by_id["N-03"]["comments"][0]["body"], "设备 B 在 N-03 留下的反馈")
        comment_ids = {by_id["N-01"]["comments"][0]["id"], by_id["N-03"]["comments"][0]["id"]}
        self.assertEqual(comment_ids, {"C-01", "C-02"})
        self.assertEqual(by_id["N-04"]["kind"], "request")
        self.assertFalse(by_id["N-04"]["bound"])
        self.assertEqual(by_id["N-05"]["kind"], "design")
        self.assertEqual(by_id["N-05"]["parents"], ["N-04"])
        self.assertEqual(snap_b["edges"], [{"from": "N-04", "to": "N-05", "relation": "flow"}])
        self.assertEqual(snap_b["artifacts"][0]["location"], "docs/arch.svg")

        # Serve Device B: Web UI reads local SQLite cleanly; posting stays local until explicit `inkloop sync`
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

        with urlopen(f"http://127.0.0.1:{port}/api/artifacts/A-01/raw", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"<svg", resp.read())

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
        # Store unchanged before explicit sync
        self.assertEqual(set((dev_b / ".inkloop" / "store" / "comments").glob("*.md")), before_files)
        self.assertEqual(json.loads(_run_cli(dev_b, "sync", "status", "--json"))["state"], "local_ahead")
        # Explicit sync exports the new web comment
        self.assertEqual(json.loads(_run_cli(dev_b, "sync", "--json"))["action"], "exported")
        after_files = set((dev_b / ".inkloop" / "store" / "comments").glob("*.md"))
        self.assertEqual(len(after_files - before_files), 1)

    def test_same_node_body_git_conflict_detection_and_recovery(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        # Both Device A and Device B modify the SAME line of N-01 body and export
        _run_cli(dev_a, "update", "N-01", "--body", "设备 A 改写的第一段\n\n第二段说明")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "device A edits N-01")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "update", "N-01", "--body", "设备 B 改写的第一段\n\n第二段说明")
        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "device B edits N-01")

        # Real Git merge fails with text conflict on N-01's markdown file
        merge_proc = _run_git(dev_b, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        # sync status --json identifies exact conflicted file, entity label, and line range
        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertTrue(st["enabled"])
        self.assertEqual(st["state"], "conflict")
        self.assertFalse(st["in_sync"])
        self.assertEqual(len(st["conflicts"]), 1)
        conflict = st["conflicts"][0]
        self.assertTrue(conflict["path"].startswith(".inkloop/store/nodes/"))
        self.assertEqual(conflict["entity_type"], "node")
        self.assertIn("N-01", conflict["entity_label"])
        self.assertTrue(len(conflict["lines"]) >= 1)

        # Sync commands all refuse cleanly with actionable guidance
        err_sync = _run_cli(dev_b, "sync", fail=True)
        self.assertIn(conflict["path"], err_sync)
        self.assertIn("Git 合并冲突标记", err_sync)
        err_imp = _run_cli(dev_b, "sync", "import", fail=True)
        self.assertIn("冲突", err_imp)
        err_exp = _run_cli(dev_b, "sync", "export", fail=True)
        self.assertIn("冲突", err_exp)
        err_force_exp = _run_cli(dev_b, "sync", "export", "--force", fail=True)
        self.assertIn("冲突", err_force_exp)

        # Meanwhile local task.db is untouched and local `show` keeps working cleanly
        local_snap = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertNotIn("<<<<<<<", local_snap["nodes"][0]["body"])
        self.assertIn("设备 B 改写的第一段", local_snap["nodes"][0]["body"])

        # Resolve conflict markers in the node file and mark resolved in Git index
        conflict_file = dev_b / conflict["path"]
        raw_text = conflict_file.read_text(encoding="utf-8")
        self.assertIn("<<<<<<<", raw_text)
        front_end = raw_text.find("\n---\n")
        self.assertGreater(front_end, 0)
        resolved_text = raw_text[: front_end + 5] + "设备 A 与设备 B 合并后的第一段\n\n第二段说明\n"
        conflict_file.write_text(resolved_text, encoding="utf-8")
        _run_git(dev_b, "add", conflict["path"])

        # Explicit `inkloop sync` imports the resolved merge cleanly!
        imp = json.loads(_run_cli(dev_b, "sync", "--json"))
        self.assertEqual(imp["action"], "imported")
        recovered = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(recovered["nodes"][0]["body"], "设备 A 与设备 B 合并后的第一段\n\n第二段说明")

    def test_concurrent_same_node_different_fields_and_parallel_replies_auto_merge(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_a, "comment", "N-01", "共享讨论")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add shared comment")
        _run_git(dev_a, "push")
        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        _run_cli(dev_b, "sync")

        # Device A changes N-02 status and adds 1 reply to C-01
        _run_cli(dev_a, "update", "N-02", "--status", "active")
        _run_cli(dev_a, "reply", "C-01", "A 的回复 1")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A status + 1 reply")
        _run_git(dev_a, "push")

        # Device B changes N-02 body and adds 2 replies to C-01
        _run_cli(dev_b, "update", "N-02", "--body", "B 更新了 N-02 的详细正文")
        _run_cli(dev_b, "reply", "C-01", "B 的回复 1")
        _run_cli(dev_b, "reply", "C-01", "B 的回复 2")
        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B body + 2 replies")

        # Git merges cleanly with ZERO conflicts!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_cli(dev_b, "sync")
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
        _run_cli(proj, "sync")

        # Setext heading '=======' and Markdown '---' must round-trip losslessly with ZERO false conflicts!
        (proj / ".inkloop" / "task.db").unlink()
        _run_cli(proj, "sync", "import")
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
        self.assertEqual(st_cycle["state"], "conflict")
        self.assertEqual(len(st_cycle["conflicts"]), 2)
        self.assertTrue(all("DAG 循环依赖" in c["reason"] for c in st_cycle["conflicts"]))
        e2.unlink()
        _run_cli(proj, "sync", "import")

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
        _run_cli(proj, "sync", "import")

    def test_external_dir_security_guards_disable_and_revisions(self):
        # 1. Default init stays pure-local without creating sync.json or store/
        local_proj = self.base / "pure-local"
        local_proj.mkdir()
        _run_cli(local_proj, "init", "纯本地任务")
        self.assertFalse((local_proj / ".inkloop" / "sync.json").exists())
        self.assertFalse((local_proj / ".inkloop" / "store").exists())
        st_off = json.loads(_run_cli(local_proj, "sync", "status", "--json"))
        self.assertFalse(st_off["enabled"])
        self.assertEqual(st_off["state"], "disabled")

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
        self.assertEqual(json.loads(_run_cli(local_proj, "sync", "status", "--json"))["state"], "store_ahead")
        self.assertEqual(json.loads(_run_cli(local_proj, "sync", "--json"))["action"], "imported")
        snap_after = json.loads(_run_cli(local_proj, "show", "--json"))
        self.assertEqual(snap_after["nodes"][0]["body"], "外部拉取后的新内容")
        with db.read_only() as conn:
            after_instance = conn.execute("SELECT instance_id FROM task WHERE id=1").fetchone()[0]
            revs_after = {r["id"]: r["revision"] for r in conn.execute("SELECT id, revision FROM node").fetchall()}
        self.assertEqual(orig_instance, after_instance)
        self.assertEqual(revs_after[1], revs_before[1] + 1)
        self.assertEqual(revs_after[2], revs_before[2])

        # 3. Disable sync returns to pure-local mode cleanly
        dis = json.loads(_run_cli(local_proj, "sync", "disable", "--remove-store", "--json"))
        self.assertFalse(dis["enabled"])
        self.assertTrue(dis["removed_store"])
        self.assertFalse(ext_store.exists())
        self.assertTrue((local_proj / ".inkloop" / "task.db").is_file())
        self.assertEqual(len(json.loads(_run_cli(local_proj, "show", "--json"))["nodes"]), 2)

        # 4. Security guard: committed sync.json rejects path traversal, absolute path, and symlink escape
        sec_proj = self.base / "sec-proj"
        sec_proj.mkdir()
        _run_cli(sec_proj, "init", "安全校验")
        for bad_dir in ("../escape", "/tmp/evil-store", "."):
            (sec_proj / ".inkloop" / "sync.json").write_text(
                json.dumps({"enabled": True, "format_version": 1, "store_dir": bad_dir}),
                encoding="utf-8",
            )
            err = _run_cli(sec_proj, "sync", fail=True)
            self.assertTrue(bool(err))

        outside = self.base / "outside-target"
        outside.mkdir()
        symlink_store = sec_proj / ".inkloop" / "linked-store"
        symlink_store.symlink_to(outside)
        (sec_proj / ".inkloop" / "sync.json").write_text(
            json.dumps({"enabled": True, "format_version": 1, "store_dir": ".inkloop/linked-store"}),
            encoding="utf-8",
        )
        err_sym = _run_cli(sec_proj, "sync", fail=True)
        self.assertIn("软链接", err_sym)

    def test_concurrent_new_nodes_collision_free_and_enable_divergence_guard(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        # Both Device A and Device B concurrently create N-04 with their own comments and design stages
        self.assertEqual(_run_cli(dev_a, "requirement", "A 的新需求"), "N-04")
        self.assertEqual(_run_cli(dev_a, "stage", "N-04", "design", "--title", "A 的设计"), "N-05")
        self.assertEqual(_run_cli(dev_a, "comment", "N-04", "A 对新需求的评论"), "C-01")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A creates N-04/N-05")
        _run_git(dev_a, "push")

        self.assertEqual(_run_cli(dev_b, "requirement", "B 的新需求"), "N-04")
        self.assertEqual(_run_cli(dev_b, "stage", "N-04", "design", "--title", "B 的设计"), "N-05")
        self.assertEqual(_run_cli(dev_b, "comment", "N-04", "B 对新需求的评论"), "C-01")
        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B creates N-04/N-05")

        # Real Git merge succeeds with ZERO conflicts despite identical local N-04/N-05/C-01 IDs!
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_cli(dev_b, "sync")
        snap = json.loads(_run_cli(dev_b, "show", "--json"))
        by_title = {n["title"]: n for n in snap["nodes"]}
        self.assertIn("A 的新需求", by_title)
        self.assertIn("A 的设计", by_title)
        self.assertIn("B 的新需求", by_title)
        self.assertIn("B 的设计", by_title)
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
        self.assertEqual(en_store["action"], "imported")
        titles_store = {n["title"] for n in json.loads(_run_cli(dev_b, "show", "--json"))["nodes"]}
        self.assertNotIn("将被丢弃的临时本地节点", titles_store)
        self.assertIn("仅存在于本地库的新节点", titles_store)

    def test_pulling_sync_config_into_existing_local_db_and_branch_switch_zero_rollback(self):
        # Part 1: Existing pure-local DB + pulled sync.json/store -> detected as diverged, local DB stays intact
        proj_local = self.base / "existing-local"
        proj_local.mkdir()
        _run_cli(proj_local, "init", "原有本地任务")
        _run_cli(proj_local, "add", "纯本地私密节点", "--body", "不可被共享库静默覆盖")

        proj_shared = self.base / "other-shared"
        proj_shared.mkdir()
        _run_cli(proj_shared, "init", "另一台设备的共享任务", "--sync")
        _run_cli(proj_shared, "add", "共享节点一")
        _run_cli(proj_shared, "sync")

        shutil.copy2(proj_shared / ".inkloop" / "sync.json", proj_local / ".inkloop" / "sync.json")
        shutil.copytree(proj_shared / ".inkloop" / "store", proj_local / ".inkloop" / "store")

        # Daily `show` continues reading local task.db intact!
        snap_local = json.loads(_run_cli(proj_local, "show", "--json"))
        self.assertEqual(snap_local["title"], "原有本地任务")
        self.assertEqual([n["title"] for n in snap_local["nodes"]], ["纯本地私密节点"])

        # `sync status` detects diverged, and `inkloop sync` refuses silent overwrite
        st_div = json.loads(_run_cli(proj_local, "sync", "status", "--json"))
        self.assertEqual(st_div["state"], "diverged")
        self.assertTrue(st_div["diverged"])
        err_sync = _run_cli(proj_local, "sync", fail=True)
        self.assertIn("保留本地库原样", err_sync)

        # Part 2: Branch switching has ZERO implicit rollback; bilateral edits cleanly detected as diverged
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
        _run_cli(repo, "sync")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "enable sync on main")

        # Create feature branch with an extra synced node
        _run_git(repo, "checkout", "-b", "feature")
        _run_cli(repo, "add", "feature 共享节点")
        _run_cli(repo, "sync")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "feature adds node")

        # Switch back to main: local task.db is NOT rolled back!
        _run_git(repo, "checkout", "main")
        snap_no_rb = json.loads(_run_cli(repo, "show", "--json"))
        self.assertEqual([n["title"] for n in snap_no_rb["nodes"]], ["共享节点", "feature 共享节点"])
        # Because feature committed a sync baseline, main's store differs from that baseline -> store_ahead
        self.assertEqual(json.loads(_run_cli(repo, "sync", "status", "--json"))["state"], "store_ahead")
        # Now edit locally on main too -> both DB and store differ from baseline -> diverged!
        _run_cli(repo, "add", "本地临时记录")
        st_both = json.loads(_run_cli(repo, "sync", "status", "--json"))
        self.assertEqual(st_both["state"], "diverged")
        # Both `sync`, `sync import`, and `sync export` refuse without `--force`
        _run_cli(repo, "sync", fail=True)
        _run_cli(repo, "sync", "import", fail=True)
        _run_cli(repo, "sync", "export", fail=True)

        # Explicit `sync import --force` returns cleanly to main's store
        imp_force = json.loads(_run_cli(repo, "sync", "import", "--force", "--json"))
        self.assertEqual(imp_force["action"], "imported")
        snap_main = json.loads(_run_cli(repo, "show", "--json"))
        self.assertEqual([n["title"] for n in snap_main["nodes"]], ["共享节点"])

        # Add a local-only edit -> `sync import` (without --force) refuses to overwrite local_ahead
        _run_cli(repo, "add", "未导出节点")
        self.assertEqual(json.loads(_run_cli(repo, "sync", "status", "--json"))["state"], "local_ahead")
        err_imp = _run_cli(repo, "sync", "import", fail=True)
        self.assertIn("尚未导出", err_imp)

    def test_ownership_guards_nonempty_dir_remove_store_and_custom_gitignore(self):
        proj = self.base / "ownership-proj"
        proj.mkdir()
        (proj / "docs" / "nodes").mkdir(parents=True)
        intro = proj / "docs" / "nodes" / "intro.md"
        intro.write_text("# User Guide\nDo not delete me!\n", encoding="utf-8")

        _run_cli(proj, "init", "归属保护测试")
        _run_cli(proj, "add", "节点一")

        custom_gi = proj / ".inkloop" / ".gitignore"
        custom_gi.write_text("# my custom local rule\n*.bak\n", encoding="utf-8")

        # sync enable --dir docs MUST refuse non-empty unmanaged directory and keep intro.md intact
        err_takeover = _run_cli(proj, "sync", "enable", "--dir", "docs", fail=True)
        self.assertIn("非空", err_takeover)
        self.assertTrue(intro.is_file())
        self.assertIn("Do not delete me!", intro.read_text(encoding="utf-8"))

        # Enable in default .inkloop/store: custom .inkloop/.gitignore rule is preserved!
        _run_cli(proj, "sync", "enable")
        gi_text = custom_gi.read_text(encoding="utf-8")
        self.assertIn("# my custom local rule", gi_text)
        self.assertIn("*.bak", gi_text)
        self.assertIn("# >>> inkloop sync >>>", gi_text)
        self.assertIn("task.db", gi_text)

        # Unmanaged files inside store/ must NEVER be deleted on sync or disable --remove-store
        user_note = proj / ".inkloop" / "store" / "nodes" / "intro.md"
        user_readme = proj / ".inkloop" / "store" / "README.md"
        user_note.write_text("# Hand-written note\n", encoding="utf-8")
        user_readme.write_text("# Store readme\n", encoding="utf-8")

        _run_cli(proj, "add", "节点二")
        _run_cli(proj, "sync")
        self.assertTrue(user_note.is_file())
        self.assertTrue(user_readme.is_file())

        dis = json.loads(_run_cli(proj, "sync", "disable", "--remove-store", "--json"))
        self.assertFalse(dis["enabled"])
        self.assertFalse(dis["removed_store"])
        self.assertGreater(dis["removed_files"], 0)
        self.assertTrue(user_note.is_file())
        self.assertTrue(user_readme.is_file())
        self.assertFalse((proj / ".inkloop" / "store" / "format.json").exists())

    def test_id_collision_and_branch_id_disappear_rotate_instance_id_blocking_stale_http_writes(self):
        # Case A: ID collision across devices rotates instance_id on `inkloop sync`, blocking stale HTTP writes
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        (dev_a / "docs" / "a-doc.md").write_text("# A\n", encoding="utf-8")
        (dev_b / "docs" / "b-doc.md").write_text("# B\n", encoding="utf-8")

        self.assertEqual(_run_cli(dev_a, "add", "A 的节点四", "--body", "A 正文"), "N-04")
        self.assertEqual(_run_cli(dev_a, "comment", "N-01", "A 的评论一"), "C-01")
        self.assertEqual(_run_cli(dev_a, "global", "add", "docs/a-doc.md", "--title", "A 全局文档"), "A-03")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "A adds colliding N-04 C-01 A-03")
        _run_git(dev_a, "push")

        self.assertEqual(_run_cli(dev_b, "add", "B 的节点四", "--body", "B 正文"), "N-04")
        self.assertEqual(_run_cli(dev_b, "comment", "N-02", "B 的评论一"), "C-01")
        self.assertEqual(_run_cli(dev_b, "global", "add", "docs/b-doc.md", "--title", "B 全局文档"), "A-03")
        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".")
        _run_git(dev_b, "commit", "-m", "B adds colliding N-04 C-01 A-03")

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

        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        imp = json.loads(_run_cli(dev_b, "sync", "--json"))
        self.assertTrue(imp["instance_rotated"])

        for endpoint, payload in (
            ("/api/nodes/update", {"id": "N-04", "revision": 0, "body": "B 的旧草稿覆盖 A"}),
            ("/api/comments/edit", {"id": "C-01", "revision": 0, "body": "B 的旧评论覆盖 A"}),
            ("/api/artifacts/update", {"id": "A-03", "revision": 0, "title": "B 的旧标题覆盖 A"}),
        ):
            code, body = _http_json(
                f"http://127.0.0.1:{port}{endpoint}",
                method="POST",
                headers=stale_headers,
                body=payload,
            )
            self.assertEqual(code, 409)
            self.assertEqual(body["code"], "project_db_changed")

        st1, snap1 = _http_json(f"http://127.0.0.1:{port}/api/task")
        self.assertEqual(st1, 200)
        self.assertNotEqual(snap1["project"]["db_id"], stale_db_id)
        nodes_by_id = {n["id"]: n for n in snap1["nodes"]}
        self.assertEqual(nodes_by_id["N-04"]["title"], "A 的节点四")
        self.assertEqual(nodes_by_id["N-04"]["body"], "A 正文")
        self.assertEqual(nodes_by_id["N-01"]["comments"][0]["body"], "A 的评论一")
        arts_by_id = {a["id"]: a for a in snap1["artifacts"]}
        self.assertEqual(arts_by_id["A-03"]["title"], "A 全局文档")

        # Case B: Branch switch ID disappearance & reuse also rotates instance_id on sync import
        repo = self.base / "id-reuse-repo"
        repo.mkdir()
        _run_git(repo, "init")
        _run_git(repo, "checkout", "-b", "main")
        _run_cli(repo, "init", "分支编号复用测试", "--sync")
        _run_cli(repo, "add", "主干节点一", "--body", "N-01")
        _run_cli(repo, "sync")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "main with N-01")

        _run_git(repo, "checkout", "-b", "topic")
        self.assertEqual(_run_cli(repo, "add", "topic 节点二", "--body", "topic 正文"), "N-02")
        _run_cli(repo, "sync")
        _run_git(repo, "add", ".inkloop")
        _run_git(repo, "commit", "-m", "topic adds N-02")

        app2 = InkloopServer(repo / ".inkloop" / "task.db", port=0)
        httpd2 = app2.build_http_server()
        port2 = httpd2.server_port
        t2 = threading.Thread(target=httpd2.serve_forever, daemon=True)
        t2.start()
        self.addCleanup(lambda: (httpd2.shutdown(), httpd2.server_close()))

        _, snap_topic = _http_json(f"http://127.0.0.1:{port2}/api/task")
        topic_db_id = snap_topic["project"]["db_id"]
        topic_token = snap_topic["token"]

        _run_git(repo, "checkout", "main")
        imp_main = json.loads(_run_cli(repo, "sync", "--json"))
        self.assertTrue(imp_main["instance_rotated"])
        self.assertEqual(_run_cli(repo, "add", "main 新节点二", "--body", "main 原始正文"), "N-02")

        code2, resp2 = _http_json(
            f"http://127.0.0.1:{port2}/api/nodes/update",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Inkloop": topic_token,
                "X-Inkloop-Db": topic_db_id,
            },
            body={"id": "N-02", "revision": 0, "body": "来自 topic 旧页的误写草稿"},
        )
        self.assertEqual(code2, 409)
        self.assertEqual(resp2["code"], "project_db_changed")

    def test_multifile_write_failure_keyboard_interrupt_and_sqlite_lock_timeout_rollback(self):
        proj = self.base / "fault-proj"
        proj.mkdir()
        _run_cli(proj, "init", "故障回滚测试", "--sync")
        _run_cli(proj, "requirement", "需求一")
        _run_cli(proj, "sync")

        store = proj / ".inkloop" / "store"

        def snapshot_dir(root: Path) -> dict:
            return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

        before_contents = snapshot_dir(store)
        _run_cli(proj, "stage", "N-01", "design", "--title", "待导出设计", "--body", "含边与节点")

        db = Database(proj / ".inkloop" / "task.db")
        real_replace = SyncManager._replace_file

        # 1. OSError mid-export rolls back all staged/replaced store files
        for exc_cls in (OSError, KeyboardInterrupt):
            call_count = {"n": 0}

            def flaky_replace(src, dst):
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise exc_cls("simulated failure on second file replace")
                return real_replace(src, dst)

            with mock.patch.object(SyncManager, "_replace_file", side_effect=flaky_replace):
                with self.assertRaises(exc_cls):
                    db.sync.export(db)

            self.assertEqual(snapshot_dir(store), before_contents)
            self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "local_ahead")

        def interrupt_after_replace(src, dst):
            real_replace(src, dst)
            raise KeyboardInterrupt()

        with mock.patch.object(SyncManager, "_replace_file", side_effect=interrupt_after_replace):
            with self.assertRaises(KeyboardInterrupt):
                db.sync.export(db)
        self.assertEqual(snapshot_dir(store), before_contents)

        # 2. SQLite commit() lock timeout during export also rolls back store files
        reader = sqlite3.connect(db.path, isolation_level=None)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM node").fetchall()

        writer_db = Database(db.path, connect_timeout=0.1)
        with self.assertRaises(sqlite3.OperationalError):
            writer_db.sync.export(writer_db)

        reader.execute("ROLLBACK")
        reader.close()

        self.assertEqual(snapshot_dir(store), before_contents)
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "local_ahead")

        # Clean export now succeeds
        self.assertEqual(json.loads(_run_cli(proj, "sync", "--json"))["action"], "exported")
        self.assertTrue(json.loads(_run_cli(proj, "sync", "status", "--json"))["in_sync"])

    def test_disable_sync_materializes_cold_clone_and_pulled_updates(self):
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

        # Case 2: Existing task.db pulls newer commit from A, then runs `sync disable` without running `sync` first
        _run_cli(dev_a, "add", "最新拉取的节点四")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add N-04")
        _run_git(dev_a, "push")

        dev_c = self.base / "device-c"
        _run_git(self.base, "clone", str(self.base / "remote.git"), str(dev_c))
        _run_git(dev_c, "checkout", "HEAD~1")
        _run_cli(dev_c, "sync")  # builds task.db with 3 nodes
        _run_git(dev_c, "checkout", "main")  # store now has 4 nodes, task.db still has 3
        dis_pull = json.loads(_run_cli(dev_c, "sync", "disable", "--json"))
        self.assertTrue(dis_pull["materialized_db"])
        snap_c = json.loads(_run_cli(dev_c, "show", "--json"))
        self.assertEqual(len(snap_c["nodes"]), 4)
        self.assertEqual(snap_c["nodes"][3]["title"], "最新拉取的节点四")

    def test_git_modify_delete_unmerged_conflict_detected(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        _run_cli(dev_a, "artifact", "remove", "A-01")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", "-A", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A removes global artifact A-01")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "global", "stale", "A-01", "--reason", "待同步")
        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B marks A-01 stale")

        merge_proc = _run_git(dev_b, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        st = json.loads(_run_cli(dev_b, "sync", "status", "--json"))
        self.assertEqual(st["state"], "conflict")
        self.assertTrue(any("未合并" in c["reason"] for c in st["conflicts"]))

        err_sync = _run_cli(dev_b, "sync", fail=True)
        self.assertIn("未合并", err_sync)

        # Resolve Git modify/delete conflict by keeping B's modified artifact and importing
        _run_git(dev_b, "add", ".inkloop")
        _run_cli(dev_b, "sync")
        snap = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(snap["artifacts"][0]["freshness"], "stale")

    def test_export_validation_store_missing_and_corrupt_uid_file_guards(self):
        # 1. Missing node file blocks normal `sync export`; `--force` recovers
        proj = self.base / "export-val-proj"
        proj.mkdir()
        _run_cli(proj, "init", "导出校验测试", "--sync")
        _run_cli(proj, "add", "节点一")
        _run_cli(proj, "comment", "N-01", "引用节点一的评论")
        _run_cli(proj, "sync")

        node_files = list((proj / ".inkloop" / "store" / "nodes").glob("*.md"))
        self.assertEqual(len(node_files), 1)
        node_files[0].unlink()

        err_exp = _run_cli(proj, "sync", "export", fail=True)
        self.assertIn("引用的节点不存在", err_exp)

        res_force = json.loads(_run_cli(proj, "sync", "export", "--force", "--json"))
        self.assertEqual(res_force["action"], "exported")
        self.assertTrue(json.loads(_run_cli(proj, "sync", "status", "--json"))["in_sync"])

        # 2. Corrupt UID-named blocking file refuses even `sync export --force`
        bad_file = proj / ".inkloop" / "store" / "nodes" / "n_1798643370487_1234abcd.md"
        bad_file.write_text("这是一份缺少 Frontmatter 的损坏文件\n", encoding="utf-8")
        err_corrupt = _run_cli(proj, "sync", "export", "--force", fail=True)
        self.assertIn("n_1798643370487_1234abcd.md", err_corrupt)
        self.assertTrue(bad_file.is_file())
        bad_file.unlink()
        self.assertEqual(json.loads(_run_cli(proj, "sync", "export", "--force", "--json"))["action"], "exported")

        # 3. sync.json without store/ reports store_missing, blocks normal sync/export/import, keeps DB intact
        miss = self.base / "missing-store-proj"
        miss.mkdir()
        _run_cli(miss, "init", "原有私密任务")
        _run_cli(miss, "add", "已有私有节点")
        (miss / ".inkloop" / "sync.json").write_text(
            json.dumps({"enabled": True, "format_version": 1, "store_dir": ".inkloop/store"}) + "\n",
            encoding="utf-8",
        )
        store_dir = miss / ".inkloop" / "store"
        self.assertEqual(json.loads(_run_cli(miss, "sync", "status", "--json"))["state"], "store_missing")
        _run_cli(miss, "sync", fail=True)
        _run_cli(miss, "sync", "export", fail=True)
        _run_cli(miss, "sync", "import", fail=True)
        self.assertFalse(store_dir.exists())

        res_init = json.loads(_run_cli(miss, "sync", "export", "--force", "--json"))
        self.assertEqual(res_init["action"], "exported")
        self.assertTrue((store_dir / "format.json").is_file())

    def test_dag_cycle_scc_exact_edges_and_custom_dir_gitignore_warning(self):
        # 1. Tarjan SCC reports only true cycle edges
        proj = self.base / "scc-cycle-proj"
        proj.mkdir()
        _run_cli(proj, "init", "SCC 精准环定位", "--sync")
        for title in ("A", "B", "C", "X"):
            _run_cli(proj, "add", title)
        _run_cli(proj, "sync")

        with sqlite3.connect(proj / ".inkloop" / "task.db") as conn:
            u_a, u_b, u_c, u_x = [r[0] for r in conn.execute("SELECT uid FROM node ORDER BY id").fetchall()]
        edges_dir = proj / ".inkloop" / "store" / "edges"
        for src, dst in ((u_a, u_b), (u_b, u_a), (u_b, u_c), (u_x, u_a)):
            (edges_dir / f"{src}__{dst}.json").write_text(
                json.dumps({"from_uid": src, "to_uid": dst, "relation": "depends"}) + "\n",
                encoding="utf-8",
            )

        st = json.loads(_run_cli(proj, "sync", "status", "--json"))
        self.assertEqual(
            {c["path"] for c in st["conflicts"]},
            {
                f".inkloop/store/edges/{u_a}__{u_b}.json",
                f".inkloop/store/edges/{u_b}__{u_a}.json",
            },
        )

        # 2. Custom --dir warns when root .gitignore ignores .inkloop/; clears with whitelist and clones cleanly
        remote = self.base / "gi-remote.git"
        _run_git(self.base, "init", "--bare", "--initial-branch=main", str(remote))
        dev_a = self.base / "gi-dev-a"
        _run_git(self.base, "clone", str(remote), str(dev_a))
        _run_git(dev_a, "checkout", "-b", "main")

        (dev_a / ".gitignore").write_text(".inkloop/\n", encoding="utf-8")
        _run_cli(dev_a, "init", "自定义目录测试")
        _run_cli(dev_a, "add", "节点一")
        en = json.loads(_run_cli(dev_a, "sync", "enable", "--dir", ".inkloop-sync", "--json"))
        self.assertIn(".inkloop/sync.json", en["gitignore_warning"])

        (dev_a / ".gitignore").write_text(".inkloop/*\n!.inkloop/.gitignore\n!.inkloop/sync.json\n", encoding="utf-8")
        self.assertEqual(json.loads(_run_cli(dev_a, "sync", "status", "--json"))["gitignore_warning"], "")

        _run_git(dev_a, "add", ".")
        _run_git(dev_a, "commit", "-m", "custom dir with whitelisted sync.json")
        _run_git(dev_a, "push", "-u", "origin", "main")

        dev_b = self.base / "gi-dev-b"
        _run_git(self.base, "clone", str(remote), str(dev_b))
        self.assertFalse((dev_b / ".inkloop" / "task.db").exists())
        _run_cli(dev_b, "sync")
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["title"] for n in snap_b["nodes"]], ["节点一"])

    def test_old_cli_direct_sqlite_edits_detected_via_db_content_digest(self):
        proj = self.base / "digest-proj"
        proj.mkdir()
        _run_cli(proj, "init", "摘要检测测试", "--sync")
        _run_cli(proj, "add", "既有共享节点", "--body", "原始正文")
        _run_cli(proj, "sync")
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "in_sync")

        db_path = proj / ".inkloop" / "task.db"
        # Direct SQLite UPDATE (simulating old CLI) -> detected as local_ahead
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE node SET body='旧版本CLI私自编辑的正文', revision=revision+1 WHERE id=1")
            conn.commit()
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "local_ahead")
        _run_cli(proj, "sync", "import", "--force")
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "in_sync")

        # Direct SQLite INSERT (empty uid) -> also detected as local_ahead
        with sqlite3.connect(db_path) as conn:
            conn.execute("INSERT INTO node(title, body, status) VALUES('旧版本CLI私有节点', '私有内容', 'todo')")
            conn.commit()
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "local_ahead")
        # Exporting fills missing UIDs cleanly
        self.assertEqual(json.loads(_run_cli(proj, "sync", "--json"))["action"], "exported")
        self.assertEqual(json.loads(_run_cli(proj, "sync", "status", "--json"))["state"], "in_sync")

    def test_normal_export_refuses_unimported_remote_and_mid_export_git_pull_cas_aborts(self):
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        # Device A adds N-04 and pushes; Device B pulls WITHOUT running sync
        self.assertEqual(_run_cli(dev_a, "add", "远端新增节点四"), "N-04")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A adds N-04")
        _run_git(dev_a, "push")

        _run_git(dev_b, "pull", "--ff-only", "origin", "main")

        # Normal `sync export` MUST refuse overwriting un-imported remote node!
        err_exp = _run_cli(dev_b, "sync", "export", fail=True)
        self.assertIn("尚未导入", err_exp)

        # Remote node is intact and imported on `inkloop sync`
        _run_cli(dev_b, "sync")
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b["nodes"]], ["N-01", "N-02", "N-03", "N-04"])

        # Mid-export out-of-band `git pull --ff-only` triggers CAS abort without deleting newly pulled N-05
        self.assertEqual(_run_cli(dev_a, "add", "远端并发拉取的节点五"), "N-05")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A adds N-05")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "update", "N-02", "--body", "B 本地修改")
        real_export = SyncManager.export_from_connection
        pulled_once = {"done": False}

        def pull_before_export(self_mgr, conn, store_dir, *, expected_store_fp=None):
            if not pulled_once["done"] and self_mgr.project_root == dev_b.resolve():
                pulled_once["done"] = True
                _run_git(dev_b, "pull", "--ff-only", "origin", "main")
            return real_export(self_mgr, conn, store_dir, expected_store_fp=expected_store_fp)

        db_b = Database(dev_b / ".inkloop" / "task.db")
        with mock.patch.object(SyncManager, "export_from_connection", autospec=True, side_effect=pull_before_export):
            with self.assertRaises(ConflictError) as ctx:
                db_b.sync.export(db_b)
        self.assertEqual(ctx.exception.code, "sync_store_changed")
        # Git working tree must stay clean — newly pulled N-05 MUST NOT be marked deleted!
        self.assertEqual(_run_git(dev_b, "status", "--porcelain").stdout.strip(), "")

    def test_pull_after_parse_and_after_export_render_preserves_remote_files(self):
        _, a, b = self._setup_synced_git_pair()
        db = Database(b / ".inkloop" / "task.db")

        def publish(title):
            _run_cli(a, "add", title)
            _run_cli(a, "sync")
            _run_git(a, "add", ".inkloop")
            _run_git(a, "commit", "-m", title)
            _run_git(a, "push")

        publish("拉取时新增")
        load = db.sync.load_and_validate_store

        def pull_after_parse(store_dir):
            parsed = load(store_dir)
            _run_git(b, "pull", "--ff-only", "origin", "main")
            return parsed

        with mock.patch.object(db.sync, "load_and_validate_store", side_effect=pull_after_parse):
            with self.assertRaises(ConflictError) as error:
                db.sync.sync(db)
        self.assertEqual(error.exception.code, "sync_store_changed")
        self.assertFalse(db.exists())
        self.assertEqual(db.sync.sync(db)["nodes"], 4)

        publish("导出时新增")
        _run_cli(b, "update", "N-01", "--title", "本机编辑")
        write = db.sync.write_store_files

        def pull_after_render(*args, **kwargs):
            _run_git(b, "pull", "--ff-only", "origin", "main")
            return write(*args, **kwargs)

        with mock.patch.object(db.sync, "write_store_files", side_effect=pull_after_render):
            with self.assertRaises(ConflictError) as error:
                db.sync.sync(db)
        self.assertEqual(error.exception.code, "sync_store_changed")
        self.assertEqual(_run_git(b, "status", "--porcelain").stdout, "")
        self.assertEqual(db.sync.status(db)["state"], "diverged")

    def test_export_does_not_rollback_an_external_edit_after_replace(self):
        _run_cli(self.base, "init", "并发写入", "--sync")
        _run_cli(self.base, "add", "原始内容")
        _run_cli(self.base, "sync")
        _run_cli(self.base, "update", "N-01", "--title", "本地更新")
        db = Database(self.base / ".inkloop" / "task.db")
        node = next((db.path.parent / "store" / "nodes").glob("*.md"))
        external = node.read_bytes().replace("原始内容".encode(), "外部更新".encode())
        replace = db.sync._replace_file

        def edit_after_replace(src, dst):
            replace(src, dst)
            dst.write_bytes(external)

        with mock.patch.object(db.sync, "_replace_file", side_effect=edit_after_replace):
            with self.assertRaises(ConflictError) as error:
                db.sync.export(db)
        self.assertEqual(error.exception.code, "sync_store_changed")
        self.assertEqual(node.read_bytes(), external)
        self.assertEqual(db.sync.status(db)["state"], "diverged")

    def test_local_edit_between_inspection_and_import_is_preserved(self):
        _run_cli(self.base, "init", "本地任务", "--sync")
        db = Database(self.base / ".inkloop" / "task.db")
        task = db.path.parent / "store" / "task.md"
        task.write_bytes(task.read_bytes().replace("本地任务".encode(), "远端任务".encode()))
        rebuild = db._rebuild_from_parsed

        def local_edit(*args):
            _run_cli(self.base, "add", "网页刚保存的节点")
            return rebuild(*args)

        with mock.patch.object(db, "_rebuild_from_parsed", side_effect=local_edit):
            with self.assertRaises(ConflictError) as error:
                db.sync.sync(db)
        self.assertEqual(error.exception.code, "sync_db_changed")
        self.assertEqual(db.sync.status(db)["state"], "diverged")
        self.assertIn("网页刚保存的节点", _run_cli(self.base, "show", "--json"))

    def test_status_does_not_migrate_legacy_database(self):
        _run_cli(self.base, "init", "旧库", "--sync")
        path = self.base / ".inkloop" / "task.db"
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version=11")
        conn.close()
        before = path.read_bytes()
        status = json.loads(_run_cli(self.base, "sync", "status", "--json"))
        self.assertIn("升级", status["reason"])
        self.assertEqual(before, path.read_bytes())

    def test_disable_preflight_and_interrupted_unlink_preserve_configuration_and_baseline(self):
        _run_cli(self.base, "init", "保留配置", "--sync")
        db = Database(self.base / ".inkloop" / "task.db")
        store = db.path.parent / "store"
        config = db.sync.repo_config_path
        original = {p: p.read_bytes() for p in (config, store / "format.json", store / "task.md")}
        for path in (store / "format.json", store / "task.md"):
            path.unlink()
        _run_cli(self.base, "sync", "disable", "--remove-store", fail=True)
        self.assertEqual(config.read_bytes(), original[config])
        for path in (store / "format.json", store / "task.md"):
            path.write_bytes(original[path])
        self.assertEqual(db.sync.status(db)["state"], "in_sync")

        unlink = Path.unlink

        def interrupt_after_unlink(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if path == config:
                raise KeyboardInterrupt()

        with mock.patch.object(Path, "unlink", interrupt_after_unlink):
            with self.assertRaises(KeyboardInterrupt):
                db.sync.disable(db, remove_store=True)
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        self.assertEqual(db.sync.status(db)["state"], "in_sync")

    def test_clean_git_merge_must_preserve_requirement_invariants(self):
        _, a, b = self._setup_synced_git_pair()
        changes = [("delete", "N-04"), ("reject", "N-06"), ("unbind", "N-08"), ("reject", "N-11")]
        roots = ["N-04", "N-06", "N-08", "N-10"]
        for ref in roots:
            _run_cli(a, "requirement", f"需求 {ref}")
            _run_cli(a, "stage", ref, "design")
            _run_cli(a, "bind", ref)
        _run_cli(a, "sync")
        _run_git(a, "add", ".inkloop")
        _run_git(a, "commit", "-m", "bound requirements")
        _run_git(a, "push")
        _run_git(b, "pull", "--ff-only", "origin", "main")
        _run_cli(b, "sync")
        for change, ref in zip(changes, roots):
            _run_cli(a, *change)
            _run_cli(b, "stage", ref, "implementation", "--title", f"实现 {ref}")
        for project in (a, b):
            _run_cli(project, "sync")
            self.assertEqual(json.loads(_run_cli(project, "sync", "status", "--json"))["state"], "in_sync")
            _run_git(project, "add", ".inkloop")
            _run_git(project, "commit", "-m", "independent changes")
        _run_git(a, "push")
        _run_git(b, "pull", "--no-rebase", "origin", "main")
        db = b / ".inkloop" / "task.db"
        before = db.read_bytes()
        status = json.loads(_run_cli(b, "sync", "status", "--json"))
        self.assertEqual(status["state"], "conflict")
        self.assertEqual({c["entity_label"] for c in status["conflicts"]}, {f"节点 实现 {ref}" for ref in roots})
        _run_cli(b, "sync", "import", "--force", fail=True)
        self.assertEqual(db.read_bytes(), before)

    def test_clean_git_merge_rejects_bound_request_without_live_design_or_rejected(self):
        _, a, b = self._setup_synced_git_pair()
        for ref, title in (("N-04", "需求 A"), ("N-06", "需求 B")):
            self.assertEqual(_run_cli(a, "requirement", title), ref)
            _run_cli(a, "stage", ref, "design", "--status", "done")
        _run_cli(a, "sync")
        _run_git(a, "add", ".inkloop")
        _run_git(a, "commit", "-m", "unbound requirements with done designs")
        _run_git(a, "push")
        _run_git(b, "pull", "--ff-only", "origin", "main")
        _run_cli(b, "sync")

        # Branch A binds both requirements; Branch B rejects N-05 (N-04's only design) and rejects N-06 itself
        _run_cli(a, "bind", "N-04")
        _run_cli(a, "bind", "N-06")
        _run_cli(b, "reject", "N-05", "--reason", "方案取消")
        _run_cli(b, "reject", "N-06", "--reason", "需求取消")
        for project in (a, b):
            _run_cli(project, "sync")
            _run_git(project, "add", ".inkloop")
            _run_git(project, "commit", "-m", "concurrent bind and reject")
        _run_git(a, "push")
        _run_git(b, "pull", "--no-rebase", "origin", "main")

        db = b / ".inkloop" / "task.db"
        before = db.read_bytes()
        status = json.loads(_run_cli(b, "sync", "status", "--json"))
        self.assertEqual(status["state"], "conflict")
        reasons = {c["entity_label"]: c["reason"] for c in status["conflicts"]}
        self.assertEqual(reasons, {
            "节点 需求 A": "已纳入当前任务的需求缺少有效设计",
            "节点 需求 B": "已否决的需求仍处于纳入当前任务状态",
        })
        _run_cli(b, "sync", "import", "--force", fail=True)
        self.assertEqual(db.read_bytes(), before)

    def test_git_merge_marker_example_and_literal_backslash_roundtrip(self):
        _, a, b = self._setup_synced_git_pair()
        middle = "\n一\n二\n三\n四\n五\n"
        marker = "<<<<<<< A\n左\n=======\n右\n>>>>>>> B"
        literal = r"\<<<<<<< 保留这个反斜杠"
        _run_cli(a, "update", "N-01", "--body", "开头" + middle + "结尾")
        _run_cli(a, "sync")
        _run_git(a, "commit", "-am", "common body")
        _run_git(a, "push")
        _run_git(b, "pull", "--ff-only", "origin", "main")
        _run_cli(b, "sync")
        for project, body in [(a, marker + middle + "结尾"), (b, "开头" + middle + literal)]:
            _run_cli(project, "update", "N-01", "--body", body)
            _run_cli(project, "sync")
            _run_git(project, "commit", "-am", "edit paragraph")
        _run_git(a, "push")
        _run_git(b, "pull", "--no-rebase", "origin", "main")
        _run_cli(b, "sync")
        snap = json.loads(_run_cli(b, "show", "--json"))
        self.assertEqual(snap["nodes"][0]["body"], marker + middle + literal)

    def test_external_git_worktree_subdir_and_switching_sync_dir_after_pull(self):
        # 1. Worktree root with .git refused; dedicated subdirectory succeeds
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

        err_root = _run_cli(proj, "sync", "enable", "--external-dir", str(worktree), fail=True)
        self.assertIn("非空", err_root)
        res = json.loads(_run_cli(proj, "sync", "enable", "--external-dir", str(worktree / "store"), "--json"))
        self.assertEqual(res["mode"], "external")
        self.assertTrue((worktree / "store" / "format.json").is_file())

        # 2. Switching sync dir after pull syncs pending remote updates first
        _, dev_a, dev_b = self._setup_synced_git_pair()
        _run_cli(dev_b, "sync")

        self.assertEqual(_run_cli(dev_a, "add", "拉取后待切换同步的新节点"), "N-04")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A adds N-04")
        _run_git(dev_a, "push")

        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        new_ext = self.base / "new-empty-external-store"
        res_sw = json.loads(_run_cli(dev_b, "sync", "enable", "--external-dir", str(new_ext), "--json"))
        self.assertEqual(res_sw["mode"], "external")
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual([n["id"] for n in snap_b["nodes"]], ["N-01", "N-02", "N-03", "N-04"])
        self.assertEqual(snap_b["nodes"][3]["title"], "拉取后待切换同步的新节点")
        self.assertEqual(len(list((new_ext / "nodes").glob("*.md"))), 4)

    def test_concurrent_replies_chronological_order_and_literal_conflict_example_roundtrip(self):
        # Part 1: Chronological replies & Comment.is_pending across edit + concurrent merge
        _, dev_a, dev_b = self._setup_synced_git_pair()
        self.assertEqual(_run_cli(dev_a, "comment", "N-01", "原始评论"), "C-01")
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "add shared C-01")
        _run_git(dev_a, "push")
        _run_git(dev_b, "pull", "--ff-only", "origin", "main")
        _run_cli(dev_b, "sync")

        _run_cli(dev_a, "reply", "C-01", "A 旧回复")
        time.sleep(0.02)
        _run_cli(dev_b, "reply", "C-01", "B 旧回复")
        time.sleep(0.02)
        _run_cli(dev_a, "edit", "C-01", "A 编辑后的评论")
        time.sleep(0.02)
        _run_cli(dev_a, "reply", "C-01", "A 编辑后的回复")

        self.assertEqual(json.loads(_run_cli(dev_a, "show", "--json"))["pending"], [])
        _run_cli(dev_a, "sync")
        _run_git(dev_a, "add", ".inkloop")
        _run_git(dev_a, "commit", "-m", "A replies, edits, replies")
        _run_git(dev_a, "push")

        _run_cli(dev_b, "sync")
        _run_git(dev_b, "add", ".inkloop")
        _run_git(dev_b, "commit", "-m", "B replies concurrently")
        _run_git(dev_b, "pull", "--no-rebase", "origin", "main")
        _run_git(dev_b, "push", "origin", "main")

        _run_cli(dev_b, "sync")
        snap_b = json.loads(_run_cli(dev_b, "show", "--json"))
        self.assertEqual(snap_b["pending"], [])
        c_b = snap_b["nodes"][0]["comments"][0]
        self.assertFalse(c_b["pending"])
        self.assertEqual([r["body"] for r in c_b["replies"]], ["A 旧回复", "B 旧回复", "A 编辑后的回复"])

        dev_c = self.base / "device-c-replies"
        _run_git(self.base, "clone", str(self.base / "remote.git"), str(dev_c))
        _run_cli(dev_c, "sync")
        snap_c = json.loads(_run_cli(dev_c, "show", "--json"))
        self.assertEqual(snap_c["pending"], [])
        c_c = snap_c["nodes"][0]["comments"][0]
        self.assertFalse(c_c["pending"])
        self.assertEqual([r["body"] for r in c_c["replies"]], ["A 旧回复", "B 旧回复", "A 编辑后的回复"])

        # Part 2: Literal Git conflict example in body round-trips losslessly AND real conflict still detected
        remote2 = self.base / "conflict-doc-remote.git"
        _run_git(self.base, "init", "--bare", "--initial-branch=main", str(remote2))
        da = self.base / "conflict-doc-a"
        _run_git(self.base, "clone", str(remote2), str(da))
        _run_git(da, "checkout", "-b", "main")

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
        _run_cli(da, "init", "文档含冲突示例", "--sync")
        _run_cli(da, "add", "冲突示例节点", "--body", example_body)
        _run_cli(da, "sync")

        st_da = json.loads(_run_cli(da, "sync", "status", "--json"))
        self.assertTrue(st_da["in_sync"])
        self.assertEqual(st_da["conflicts"], [])

        _run_git(da, "add", ".")
        _run_git(da, "commit", "-m", "add node containing conflict marker example")
        _run_git(da, "push", "-u", "origin", "main")

        db_clone = self.base / "conflict-doc-b"
        _run_git(self.base, "clone", str(remote2), str(db_clone))
        _run_cli(db_clone, "sync")
        snap_doc = json.loads(_run_cli(db_clone, "show", "--json"))
        self.assertEqual(snap_doc["nodes"][0]["body"], example_body.strip())

        _run_cli(da, "update", "N-01", "--body", example_body + "\nA 追加行")
        _run_cli(da, "sync")
        _run_git(da, "add", ".inkloop")
        _run_git(da, "commit", "-m", "A appends line")
        _run_git(da, "push")

        _run_cli(db_clone, "update", "N-01", "--body", example_body + "\nB 追加行")
        _run_cli(db_clone, "sync")
        _run_git(db_clone, "add", ".inkloop")
        _run_git(db_clone, "commit", "-m", "B appends conflicting line")
        merge_proc = _run_git(db_clone, "pull", "--no-rebase", "origin", "main", check=False)
        self.assertNotEqual(merge_proc.returncode, 0)

        st_conflict = json.loads(_run_cli(db_clone, "sync", "status", "--json"))
        self.assertEqual(st_conflict["state"], "conflict")
        self.assertEqual(len(st_conflict["conflicts"]), 1)
        self.assertEqual(st_conflict["conflicts"][0]["reason"], "检测到 Git 合并冲突标记")
        self.assertTrue(len(st_conflict["conflicts"][0]["lines"]) >= 1)


if __name__ == "__main__":
    unittest.main()
