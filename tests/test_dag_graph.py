import json

from helpers import InkloopTestCase


class DagGraphTests(InkloopTestCase):
    def test_parallel_designs_1_to_1_impls_dead_end_branch_and_n_to_1_cross_req_convergence(self):
        # Root requirement N-03 with 1 -> N parallel designs + 1 dead-end exploration branch.
        self.assertEqual(self.cli("requirement", "性能优化"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "设计 A：索引优化"), "N-04")
        self.assertEqual(self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "设计 B：缓存预热"), "N-05")
        self.assertEqual(self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "设计 C：减少序列化"), "N-06")

        # Bind N-03 -> marks all 3 active designs done and keeps N-03 active.
        self.assertEqual(self.cli("bind", "N-03"), "N-03")

        # Rejecting one parallel branch (N-05) does NOT unbind N-03 because N-04 & N-06 remain active.
        self.assertEqual(self.cli("reject", "N-05", "--reason", "压测收益 < 1%"), "N-05")
        by_id = lambda: {n["id"]: n for n in json.loads(self.cli("show", "--json"))["nodes"]}
        self.assertTrue(by_id()["N-03"]["bound"])
        self.assertEqual(by_id()["N-05"]["status"], "rejected")

        # 1 -> 1 implementations under N-04 and N-06.
        imp_a = json.loads(
            self.cli("stage", "N-03", "implementation", "--parent", "N-04", "--title", "实现 A", "--json")
        )  # N-07
        imp_c = json.loads(
            self.cli("stage", "N-03", "implementation", "--parent", "N-06", "--title", "实现 C", "--json")
        )  # N-08
        self.assertEqual(imp_a["parents"], ["N-04"])
        self.assertEqual(imp_c["parents"], ["N-06"])

        # Completing only N-07 does NOT prematurely mark root N-03 done (N-08 is still todo).
        self.cli("update", "N-07", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "active")

        # N -> 1 convergence node N-09 joining N-07, N-08 (flow) and cross-requirement N-01 (depends).
        merge = json.loads(
            self.cli(
                "stage",
                "N-03",
                "implementation",
                "--parent",
                "N-07",
                "--parent",
                "N-08",
                "--parent",
                "N-01",
                "--title",
                "汇聚上线验证",
                "--json",
            )
        )
        self.assertEqual(merge["id"], "N-09")
        self.assertEqual(merge["parents"], ["N-07", "N-08", "N-01"])

        # Marking N-08 done still keeps N-03 active because terminal node N-09 is not done yet.
        self.cli("update", "N-08", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "active")

        # Chain view for N-03 exposes internal flow edges and cross-requirement external depends edge.
        chain = json.loads(self.cli("show", "N-09", "--json"))
        self.assertEqual(chain["group_id"], "N-03")
        self.assertEqual(len(chain["external_edges"]), 1)
        self.assertEqual(chain["external_edges"][0]["from"], "N-01")
        self.assertEqual(chain["external_edges"][0]["to"], "N-09")
        self.assertEqual(chain["external_edges"][0]["relation"], "depends")
        self.assertEqual(chain["external_edges"][0]["peer"]["id"], "N-01")

        # Marking terminal convergence node N-09 done keeps root N-03 active until explicitly confirmed,
        # while surfacing ready_to_complete in brief JSON and non-misleading DAG summary in brief text.
        self.cli("update", "N-09", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "active")
        brief_ready = json.loads(self.cli("show", "--brief", "--json"))
        self.assertEqual(brief_ready["progress"], {"done": 0, "total": 3})
        g03_ready = next(g for g in brief_ready["groups"] if g["id"] == "N-03")
        self.assertEqual(g03_ready["bucket"], "bound_active")
        self.assertEqual(g03_ready["status"], "active")
        self.assertTrue(g03_ready["ready_to_complete"])

        brief_text = self.cli("show")
        self.assertIn("设计（并行）", brief_text)
        self.assertIn("汇聚点", brief_text)
        self.assertIn("跨需求依赖", brief_text)
        self.assertIn("[可确认交付]", brief_text)
        self.assertNotIn("N-04 → N-06", brief_text)

        # Explicit root confirmation marks N-03 done consistently across full JSON, brief JSON, and progress.
        self.cli("update", "N-03", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "done")
        brief_done = json.loads(self.cli("show", "--brief", "--json"))
        self.assertEqual(brief_done["progress"], {"done": 1, "total": 3})
        g03_done = next(g for g in brief_done["groups"] if g["id"] == "N-03")
        self.assertEqual(g03_done["bucket"], "bound_done")
        self.assertNotIn("has_unfinished_branches", g03_done)

        # If a branch is reopened while root stays done, full & brief stay consistent and surface warning flag
        # AND default CLI `show` history summary surfaces the anomalous completed group count + ID.
        self.cli("update", "N-08", "--status", "active")
        self.assertEqual(by_id()["N-03"]["status"], "done")
        brief_warn = json.loads(self.cli("show", "--brief", "--json"))
        self.assertEqual(brief_warn["progress"], {"done": 1, "total": 3})
        g03_warn = next(g for g in brief_warn["groups"] if g["id"] == "N-03")
        self.assertEqual(g03_warn["bucket"], "bound_done")
        self.assertTrue(g03_warn["has_unfinished_branches"])
        warn_text = self.cli("show")
        self.assertIn("已完成 1 组（其中 1 组仍有未完成分支：N-03）", warn_text)

    def test_cycle_detection_edge_commands_and_dag_safe_exclusive_delete(self):
        self.cli("requirement", "DAG 测试")  # N-03
        self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "设计 1")  # N-04
        self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "设计 2")  # N-05
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation", "--parent", "N-04", "--title", "实现 1")  # N-06
        self.cli("stage", "N-03", "implementation", "--parent", "N-05", "--title", "实现 2")  # N-07
        self.cli("stage", "N-03", "implementation", "--parent", "N-06", "--parent", "N-07", "--title", "汇聚节点")  # N-08

        # Cycle detection blocks self-loop and back-edges.
        self.cli("edge", "add", "N-08", "N-08", fail=True)
        self.cli("edge", "add", "N-08", "N-03", fail=True)
        self.cli("edge", "add", "N-06", "N-04", fail=True)

        # Explicit cross-requirement edge add & remove.
        added = json.loads(self.cli("edge", "add", "N-02", "N-08", "--relation", "depends", "--json"))
        self.assertEqual(added, {"from": "N-02", "to": "N-08", "relation": "depends"})
        self.cli("edge", "remove", "N-02", "N-08")
        self.cli("edge", "remove", "N-02", "N-08", fail=True)

        # Cannot reject N-04 while N-06 exclusively depends on it; CAN reject N-06 once N-08 has other parent N-07!
        self.cli("reject", "N-04", fail=True)

        # Deleting N-04 cascades ONLY to exclusive child N-06, preserving shared convergence node N-08!
        deleted = self.cli("delete", "N-04")
        self.assertEqual(deleted, "N-04 N-06")
        ids = [n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]]
        self.assertIn("N-08", ids)
        self.assertNotIn("N-04", ids)
        self.assertNotIn("N-06", ids)
        # N-03 stays bound because N-05 & N-07 & N-08 are still live.
        n03 = next(n for n in json.loads(self.cli("show", "--json"))["nodes"] if n["id"] == "N-03")
        self.assertTrue(n03["bound"])

    def test_restore_cycle_guard_and_root_delete_cross_requirement_guard(self):
        # 1. Restore cycle guard: A (N-01) -> B (N-02) -> C (N-03)
        self.assertEqual(self.cli("add", "节点 C"), "N-03")
        self.cli("edge", "add", "N-01", "N-02")
        self.cli("edge", "add", "N-02", "N-03")
        self.cli("delete", "N-02")
        # While N-02 is deleted, adding N-03 -> N-01 is acyclic among live nodes.
        self.cli("edge", "add", "N-03", "N-01")
        # Restoring N-02 would close N-01 -> N-02 -> N-03 -> N-01, so restore MUST fail and keep N-02 deleted.
        err = self.cli("restore", "N-02", fail=True)
        self.assertIn("循环依赖", err)
        live_ids = [n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]]
        self.assertNotIn("N-02", live_ids)
        # Removing the conflicting back-edge lets N-02 restore cleanly.
        self.cli("edge", "remove", "N-03", "N-01")
        self.assertEqual(self.cli("restore", "N-02"), "N-02")
        live_ids = [n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]]
        self.assertIn("N-02", live_ids)

        # 2. Root delete cross-requirement guard: N-04 -> N-05 -> N-06 with external incoming edge N-01 -> N-06
        self.assertEqual(self.cli("requirement", "带外部汇聚的需求"), "N-04")
        self.assertEqual(self.cli("stage", "N-04", "design"), "N-05")
        self.cli("bind", "N-04")
        self.assertEqual(
            self.cli("stage", "N-04", "implementation", "--parent", "N-05", "--parent", "N-01"),
            "N-06",
        )
        block_err = self.cli("delete", "N-04", fail=True)
        self.assertIn("N-01 -> N-06", block_err)
        self.assertIn("N-06", [n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]])
        # After explicitly removing the cross-requirement edge, root deletion succeeds cleanly.
        self.cli("edge", "remove", "N-01", "N-06")
        self.assertEqual(self.cli("delete", "N-04"), "N-04 N-05 N-06")

    def test_stage_multi_parent_deterministic_order(self):
        self.assertEqual(self.cli("requirement", "父节点顺序测试"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design"), "N-04")
        self.cli("bind", "N-03")
        # Pass external depends parent (N-01) BEFORE internal flow parent (N-04).
        staged = json.loads(
            self.cli(
                "stage",
                "N-03",
                "implementation",
                "--parent",
                "N-01",
                "--parent",
                "N-04",
                "--json",
            )
        )
        # Flow parent (N-04) always sorts before cross-req depends parent (N-01) in BOTH stage and snapshot!
        self.assertEqual(staged["parent_id"], "N-04")
        self.assertEqual(staged["parents"], ["N-04", "N-01"])
        snap_node = next(n for n in json.loads(self.cli("show", "--json"))["nodes"] if n["id"] == staged["id"])
        self.assertEqual(snap_node["parent_id"], staged["parent_id"])
        self.assertEqual(snap_node["parents"], staged["parents"])

    def test_ready_to_complete_respects_blocked_root_or_design_and_serial_vs_parallel_designs(self):
        # 1. Serial multi-design refinement (R -> A -> B) MUST NOT be labeled parallel in default `show`,
        # even after adding a shortcut edge `R -> B (depends)` because A is still an ancestor of B.
        self.assertEqual(self.cli("requirement", "串行细化需求"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design", "--parent", "N-03", "--title", "初稿设计 A"), "N-04")
        self.assertEqual(self.cli("stage", "N-03", "design", "--parent", "N-04", "--title", "细化设计 B"), "N-05")
        serial_show = self.cli("show")
        self.assertIn("2 个设计", serial_show)
        self.assertNotIn("2 个设计（并行）", serial_show)
        self.cli("edge", "add", "N-03", "N-05", "--relation", "depends")
        shortcut_show = self.cli("show")
        self.assertIn("2 个设计", shortcut_show)
        self.assertNotIn("2 个设计（并行）", shortcut_show)

        # 2. True parallel fork (R2 -> C, R2 -> D) IS labeled parallel in default `show`.
        self.assertEqual(self.cli("requirement", "并行探索需求"), "N-06")
        self.assertEqual(self.cli("stage", "N-06", "design", "--parent", "N-06", "--title", "方案 C"), "N-07")
        self.assertEqual(self.cli("stage", "N-06", "design", "--parent", "N-06", "--title", "方案 D"), "N-08")
        parallel_show = self.cli("show")
        self.assertIn("2 个设计（并行）", parallel_show)

        # 3. ready_to_complete requires root active AND all non-rejected designs & impls done.
        self.cli("bind", "N-03")
        self.assertEqual(self.cli("stage", "N-03", "implementation", "--status", "done", "--title", "实现"), "N-09")
        # Append a blocked design and mark root blocked -> NOT ready_to_complete!
        self.assertEqual(
            self.cli("stage", "N-03", "design", "--parent", "N-03", "--status", "blocked", "--title", "补充设计"),
            "N-10",
        )
        self.cli("update", "N-03", "--status", "blocked")
        brief_root_blocked = json.loads(self.cli("show", "--brief", "--json"))
        g03 = next(g for g in brief_root_blocked["groups"] if g["id"] == "N-03")
        self.assertFalse(g03.get("ready_to_complete", False))
        self.assertNotIn("可确认交付", self.cli("show"))

        # Unblock root (active) while design N-10 is still blocked -> still NOT ready_to_complete!
        self.cli("update", "N-03", "--status", "active")
        brief_des_blocked = json.loads(self.cli("show", "--brief", "--json"))
        g03 = next(g for g in brief_des_blocked["groups"] if g["id"] == "N-03")
        self.assertFalse(g03.get("ready_to_complete", False))
        self.assertNotIn("可确认交付", self.cli("show"))

        # Finish design N-10 -> now root active and all non-rejected stages done -> ready_to_complete = True!
        self.cli("update", "N-10", "--status", "done")
        brief_ready = json.loads(self.cli("show", "--brief", "--json"))
        g03 = next(g for g in brief_ready["groups"] if g["id"] == "N-03")
        self.assertTrue(g03.get("ready_to_complete"))
        self.assertIn("[可确认交付]", self.cli("show"))

        # 4. Non-linear R -> D, R -> I fork AND edge-removed R, D MUST NOT print fake `→` chain arrows.
        self.assertEqual(self.cli("requirement", "同父分叉需求"), "N-11")
        self.assertEqual(self.cli("stage", "N-11", "design", "--title", "设计 D"), "N-12")
        self.cli("bind", "N-11")
        self.assertEqual(self.cli("stage", "N-11", "implementation", "--parent", "N-11", "--title", "实现 I"), "N-13")
        fork_show = self.cli("show")
        fork_line = next(line for line in fork_show.splitlines() if "N-11" in line)
        self.assertIn("（1 个设计 · 1 个实现）", fork_line)
        self.assertNotIn("→ N-12", fork_line)
        self.assertNotIn("→ N-13", fork_line)

        self.assertEqual(self.cli("requirement", "断边独立需求"), "N-14")
        self.assertEqual(self.cli("stage", "N-14", "design", "--title", "断边设计"), "N-15")
        self.cli("edge", "remove", "N-14", "N-15")
        detached_show = self.cli("show")
        detached_line = next(line for line in detached_show.splitlines() if "N-14" in line)
        self.assertIn("（1 个设计）", detached_line)
        self.assertNotIn("→ N-15", detached_line)

        # 5. Cross-requirement transitive dependency A -> X -> B suppresses fake parallel label;
        # removing X -> B restores true parallel fork label.
        self.assertEqual(self.cli("requirement", "跨需求传递依赖 R"), "N-16")
        self.assertEqual(self.cli("stage", "N-16", "design", "--parent", "N-16", "--title", "设计 A"), "N-17")
        self.assertEqual(self.cli("stage", "N-16", "design", "--parent", "N-16", "--title", "设计 B"), "N-18")
        self.cli("bind", "N-16")
        self.assertEqual(self.cli("requirement", "中间需求 S"), "N-19")
        self.assertEqual(self.cli("stage", "N-19", "design", "--parent", "N-19", "--title", "中转设计 X"), "N-20")
        self.cli("bind", "N-19")
        self.cli("edge", "add", "N-17", "N-20", "--relation", "depends")
        self.cli("edge", "add", "N-20", "N-18", "--relation", "depends")
        cross_show = self.cli("show")
        cross_line = next(line for line in cross_show.splitlines() if "N-16" in line)
        self.assertIn("2 个设计", cross_line)
        self.assertNotIn("2 个设计（并行）", cross_line)

        self.cli("edge", "remove", "N-20", "N-18")
        unlinked_show = self.cli("show")
        unlinked_line = next(line for line in unlinked_show.splitlines() if "N-16" in line)
        self.assertIn("2 个设计（并行）", unlinked_line)

    def test_format_brief_text_skips_reachability_on_large_single_design_chain(self):
        import tracemalloc
        from inkloop.cli import TaskFormatter
        from inkloop.domain import EdgeRelation, Node, NodeEdge, NodeKind, NodeStatus, TaskSnapshot

        nodes = [
            Node(id="N-01", title="大需求", body="", status=NodeStatus.ACTIVE, kind=NodeKind.REQUEST, requirement_id="N-01", bound=True),
            Node(id="N-02", title="唯一设计", body="", status=NodeStatus.DONE, kind=NodeKind.DESIGN, requirement_id="N-01", bound=True, parent_id="N-01", parents=["N-01"]),
        ]
        edges = [NodeEdge(from_id="N-01", to_id="N-02", relation=EdgeRelation.FLOW)]
        prev = "N-02"
        for i in range(3, 1501):
            nid = f"N-{i:04d}"
            nodes.append(
                Node(
                    id=nid,
                    title=f"串行实现 {i}",
                    body="",
                    status=NodeStatus.ACTIVE,
                    kind=NodeKind.IMPLEMENTATION,
                    requirement_id="N-01",
                    bound=True,
                    parent_id=prev,
                    parents=[prev],
                )
            )
            edges.append(NodeEdge(from_id=prev, to_id=nid, relation=EdgeRelation.FLOW))
            prev = nid
        snap = TaskSnapshot(title="性能测试", goal="", nodes=nodes, edges=edges)
        fmt = TaskFormatter()
        tracemalloc.start()
        try:
            text = fmt.format_brief_text(snap)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertIn("1 个设计 · 1498 个实现", text)
        # Should stay well below 5 MiB (previously ~66 MiB from O(N^2) descendant sets).
        self.assertLess(peak, 5 * 1024 * 1024)


if __name__ == "__main__":
    import unittest

    unittest.main()
