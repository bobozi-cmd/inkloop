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

        # Marking terminal convergence node N-09 done auto-completes root N-03.
        self.cli("update", "N-09", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "done")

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


if __name__ == "__main__":
    import unittest

    unittest.main()
