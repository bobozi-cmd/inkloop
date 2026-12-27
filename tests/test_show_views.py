import json

from helpers import InkloopTestCase


class ShowTieredViewTests(InkloopTestCase):
    def test_brief_json_folds_history_keeps_only_pending_bodies_and_preserves_full_compat(self):
        # N-01 (active) & N-02 (todo) exist from base setUp. Mark N-01 done so it lands in bound_done.
        self.cli("update", "N-01", "--status", "done", "--body", "已完成的历史普通节点长正文" * 20)

        # Bound done requirement chain: N-03 -> N-04 (design) -> N-05 (impl done), then explicitly complete N-03
        self.cli("requirement", "历史已交付需求", "--body", "很长的已完成需求说明" * 20)  # N-03
        self.cli("stage", "N-03", "design", "--body", "旧设计")  # N-04
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation", "--status", "done", "--body", "已合入 main")  # N-05
        pre_brief = json.loads(self.cli("show", "--brief", "--json"))
        pre_n03 = next(g for g in pre_brief["groups"] if g["id"] == "N-03")
        self.assertEqual(pre_n03["bucket"], "bound_active")
        self.assertTrue(pre_n03.get("ready_to_complete"))
        self.cli("update", "N-03", "--status", "done")
        # Add both a replied-but-unresolved comment (C-01) and a fresh pending comment (C-02) on done N-05
        self.cli("comment", "N-05", "这条已回复但未点解决的历史评论原文不应出现在 brief")  # C-01
        self.cli("reply", "C-01", "已回复")
        long_pending = "已完成实现上的新待回复评论：" + ("细节" * 80)
        self.cli("comment", "N-05", long_pending)  # C-02

        # Unbound open requirement in pool: N-06 -> N-07
        self.cli("requirement", "需求池待讨论需求", "--body", "池中需求说明")  # N-06
        self.cli("stage", "N-06", "design", "--status", "active", "--body", "池中设计")  # N-07

        # Unbound rejected requirement in pool with a pending comment: N-08
        self.cli("requirement", "已否决的想法")  # N-08
        self.cli("reject", "N-08", "--reason", "超出定位")
        self.cli("comment", "N-08", "已否决节点上的待回复评论")  # C-03

        # Global artifacts with revisions
        docs = self.project / "docs"
        docs.mkdir()
        (docs / "arch-v1.svg").write_text("<svg/>", encoding="utf-8")
        (docs / "arch-v2.svg").write_text("<svg/>", encoding="utf-8")
        self.cli("global", "add", "docs/arch-v1.svg", "--title", "架构图", "--category", "设计")
        self.cli("global", "sync", "A-01", "--location", "docs/arch-v2.svg", "--note", "v2")
        self.cli("global", "stale", "A-01", "--reason", "待补新模块")

        # 1. Default `show --json` and `show --all --json` keep full backward compatibility.
        full = json.loads(self.cli("show", "--json"))
        full_all = json.loads(self.cli("show", "--all", "--json"))
        self.assertEqual(full, full_all)
        self.assertEqual(len(full["nodes"]), 8)
        self.assertEqual(len(full["artifacts"][0]["revisions"]), 2)
        self.assertEqual(full["pending"], ["C-02", "C-03"])

        # 2. `show --brief --json` compacts history and keeps ONLY pending=True full comment bodies.
        brief = json.loads(self.cli("show", "--brief", "--json"))
        self.assertEqual(brief["view"], "brief")
        self.assertNotIn("nodes", brief)
        self.assertEqual(brief["progress"], {"done": 2, "total": 3})
        self.assertEqual(brief["pending"], ["C-02", "C-03"])
        self.assertEqual(brief["stale_artifacts"], ["A-01"])
        self.assertNotIn("revisions", brief["artifacts"][0])
        self.assertEqual(brief["artifacts"][0]["stale_reason"], "待补新模块")

        by_group = {g["id"]: g for g in brief["groups"]}
        self.assertEqual(by_group["N-02"]["bucket"], "bound_active")
        self.assertIn("stages", by_group["N-02"])
        self.assertEqual(by_group["N-06"]["bucket"], "pool_open")
        self.assertEqual([s["id"] for s in by_group["N-06"]["stages"]], ["N-06", "N-07"])
        self.assertEqual(by_group["N-03"]["bucket"], "bound_done")
        self.assertNotIn("stages", by_group["N-03"])
        self.assertEqual(by_group["N-03"]["open_count"], 2)
        self.assertEqual(by_group["N-03"]["pending_count"], 1)
        self.assertEqual(by_group["N-08"]["bucket"], "pool_rejected")
        self.assertNotIn("stages", by_group["N-08"])
        self.assertEqual(by_group["N-08"]["pending_count"], 1)

        # Only pending comments appear in pending_comments, with full untruncated bodies.
        pending_map = {c["id"]: c for c in brief["pending_comments"]}
        self.assertEqual(set(pending_map.keys()), {"C-02", "C-03"})
        self.assertEqual(pending_map["C-02"]["body"], long_pending)
        self.assertEqual(pending_map["C-02"]["node_id"], "N-05")
        self.assertEqual(pending_map["C-02"]["group_id"], "N-03")
        self.assertEqual(pending_map["C-02"]["bucket"], "bound_done")
        self.assertEqual(pending_map["C-03"]["bucket"], "pool_rejected")
        self.assertNotIn("这条已回复但未点解决的历史评论原文", json.dumps(brief, ensure_ascii=False))

    def test_chain_view_resolves_any_stage_and_rejects_deleted_invalid_or_conflicting_flags(self):
        self.cli("requirement", "导出报告", "--body", "需求正文")  # N-03
        self.cli("stage", "N-03", "design", "--body", "设计正文")  # N-04
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation", "--status", "active", "--body", "实现正文")  # N-05
        self.cli("comment", "N-05", "实现好了吗？")
        self.cli("reply", "C-01", "正在验证")

        # Querying request, design, or implementation returns the exact same complete group.
        c_req = json.loads(self.cli("show", "N-03", "--json"))
        c_des = json.loads(self.cli("show", "N-04", "--json"))
        c_imp = json.loads(self.cli("show", "N-05", "--json"))
        for payload in (c_req, c_des, c_imp):
            self.assertEqual(payload["view"], "chain")
            self.assertEqual(payload["group_id"], "N-03")
            self.assertEqual([n["id"] for n in payload["nodes"]], ["N-03", "N-04", "N-05"])
            self.assertEqual(payload["nodes"][2]["comments"][0]["replies"][0]["body"], "正在验证")

        # Standalone plain node returns only itself.
        c_plain = json.loads(self.cli("show", "N-01", "--json"))
        self.assertEqual(c_plain["group_id"], "N-01")
        self.assertEqual([n["id"] for n in c_plain["nodes"]], ["N-01"])

        # Text chain view includes replies and stage context.
        chain_text = self.cli("show", "N-05")
        self.assertIn("N-03", chain_text)
        self.assertIn("正在验证", chain_text)

        # Brief text omits old history bodies while showing active work and pending preview.
        short_text = self.cli("show")
        self.assertIn("任务进度", short_text)
        self.assertIn("N-03", short_text)
        self.assertEqual(short_text, self.cli("show", "--brief"))
        full_text = self.cli("show", "--all")
        self.assertIn("正在验证", full_text)

        # Soft-deleted, missing, malformed, and conflicting flags all exit non-zero.
        self.cli("delete", "N-02")
        self.cli("show", "N-02", "--json", fail=True)
        self.cli("show", "N-99", "--json", fail=True)
        self.cli("show", "bad-id", "--json", fail=True)
        self.cli("show", "N-03", "--brief", fail=True)
        self.cli("show", "N-03", "--all", fail=True)
        self.cli("show", "--brief", "--all", fail=True)


if __name__ == "__main__":
    import unittest

    unittest.main()
