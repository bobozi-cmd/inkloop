import json

from helpers import InkloopTestCase


class RequirementTests(InkloopTestCase):
    def test_independent_requirements(self):
        self.cli("comment", "N-02", "原讨论")
        self.cli("requirement", "  ", fail=True)
        self.cli("requirement", "太长", "--body", "x" * 8001, fail=True)
        first = json.loads(self.cli("requirement", "第一条需求", "--body", "第一条说明", "--json"))
        self.assertEqual(first, {"id": "N-03", "kind": "request", "requirement_id": "N-03", "bound": False})
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(len(view["nodes"]), 3)
        self.cli("bind", "N-03", fail=True)
        self.cli("stage", "N-03", "implementation", fail=True)
        design = json.loads(self.cli("stage", "N-03", "design", "--body", "设计正文", "--status", "active", "--json"))
        self.assertEqual(
            design,
            {
                "id": "N-04",
                "kind": "design",
                "requirement_id": "N-03",
                "parent_id": "N-03",
                "parents": ["N-03"],
                "bound": False,
            },
        )
        self.cli("stage", "N-04", "implementation", fail=True)
        self.assertEqual(self.cli("bind", "N-04"), "N-03")
        impl = json.loads(self.cli("stage", "N-04", "implementation", "--json"))
        self.assertEqual(
            impl,
            {
                "id": "N-05",
                "kind": "implementation",
                "requirement_id": "N-03",
                "parent_id": "N-04",
                "parents": ["N-04"],
                "bound": True,
            },
        )
        self.cli("unbind", "N-03", fail=True)
        n02_design = json.loads(self.cli("stage", "N-02", "design", "--title", "N-02 设计", "--json"))
        self.assertEqual(
            n02_design,
            {
                "id": "N-06",
                "kind": "design",
                "requirement_id": "N-02",
                "parent_id": "N-02",
                "parents": ["N-02"],
                "bound": True,
            },
        )
        self.assertEqual(self.cli("requirement", "第二条需求"), "N-07")
        self.cli("comment", "N-05", "验证了吗？")
        view = json.loads(self.cli("show", "--json"))
        nodes = view["nodes"]
        self.assertEqual(len(nodes), 7)
        self.assertEqual([n["kind"] for n in nodes], ["node", "node", "request", "design", "implementation", "design", "request"])
        self.assertEqual([n["parent_id"] for n in nodes], [None, None, None, "N-03", "N-04", "N-02", None])
        self.assertEqual([n["requirement_id"] for n in nodes], [None, "N-02", "N-03", "N-03", "N-03", "N-02", "N-07"])
        self.assertEqual([n["bound"] for n in nodes], [True, True, True, True, True, True, False])
        self.assertEqual(nodes[1]["comments"][0]["body"], "原讨论")
        self.assertEqual(nodes[2]["body"], "第一条说明")
        self.assertEqual(nodes[2]["status"], "active")
        self.assertEqual(nodes[3]["body"], "设计正文")
        self.assertEqual(nodes[3]["status"], "done")
        self.assertEqual(nodes[4]["comments"][0]["body"], "验证了吗？")
        self.assertEqual(nodes[6]["body"], "")
        self.assertEqual(nodes[6]["status"], "todo")
        self.assertIn("实现 ← N-04", self.cli("show", "--all"))
        self.assertIn("N-04 设计", self.cli("show"))

    def test_status_sync_across_requirement_lifecycle(self):
        self.cli("requirement", "联动测试")  # N-03 (todo)
        by_id = lambda: {n["id"]: n for n in json.loads(self.cli("show", "--json"))["nodes"]}
        self.assertEqual(by_id()["N-03"]["status"], "todo")
        # 1. stage design advances request todo -> active
        self.cli("stage", "N-03", "design", "--status", "active")  # N-04
        self.assertEqual(by_id()["N-03"]["status"], "active")
        self.assertEqual(by_id()["N-04"]["status"], "active")
        # Reset request to todo manually to verify bind also advances request -> active & design -> done
        self.cli("update", "N-03", "--status", "todo")
        self.cli("bind", "N-03")
        state = by_id()
        self.assertEqual(state["N-03"]["status"], "active")
        self.assertEqual(state["N-04"]["status"], "done")
        # Reset request to todo manually to verify stage implementation advances request -> active
        self.cli("update", "N-03", "--status", "todo")
        self.cli("stage", "N-03", "implementation", "--status", "active")  # N-05
        self.assertEqual(by_id()["N-03"]["status"], "active")
        # 4. implementation -> done does NOT implicitly close request root; explicit confirmation is required
        self.cli("update", "N-05", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "active")
        self.cli("update", "N-03", "--status", "done")
        self.assertEqual(by_id()["N-03"]["status"], "done")
        # Explicit blocked status on request is not clobbered by bind/stage
        self.cli("requirement", "受阻需求")  # N-06
        self.cli("update", "N-06", "--status", "blocked")
        self.cli("stage", "N-06", "design")  # N-07
        self.assertEqual(by_id()["N-06"]["status"], "blocked")
        self.cli("bind", "N-06")
        self.assertEqual(by_id()["N-06"]["status"], "blocked")
        self.assertEqual(by_id()["N-07"]["status"], "done")

    def test_reject_design_and_requirement(self):
        self.cli("requirement", "探索需求")
        self.cli("stage", "N-03", "design", "--title", "设计 A")
        self.assertEqual(self.cli("reject", "N-04", "--reason", "成本过高"), "N-04")
        self.cli("bind", "N-03", fail=True)
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "设计 B"), "N-05")
        self.cli("bind", "N-03")
        self.assertEqual(self.cli("reject", "N-03", "--reason", "需求取消"), "N-03 N-05")
        view = json.loads(self.cli("show", "--json"))
        by_id = {n["id"]: n for n in view["nodes"]}
        self.assertEqual(by_id["N-03"]["status"], "rejected")
        self.assertFalse(by_id["N-03"]["bound"])
        self.assertIn("需求取消", by_id["N-03"]["body"])
        self.assertEqual(by_id["N-05"]["status"], "rejected")
        self.assertFalse(by_id["N-05"]["bound"])
        self.assertIn("成本过高", by_id["N-04"]["body"])
        self.cli("stage", "N-03", "design", fail=True)
        self.cli("bind", "N-03", fail=True)
        self.assertEqual(self.cli("reopen", "N-03"), "N-03")
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "设计 C"), "N-06")

    def test_last_design_cannot_leave_shared_implementation_or_revive_under_rejected_root(self):
        self.cli("requirement", "共享实现")
        self.cli("stage", "N-03", "design")
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation", "--parent", "N-04", "--parent", "N-01")
        for action in ("delete", "reject"):
            self.assertIn("最后一个有效设计", self.cli(action, "N-04", fail=True))
        self.cli("delete", "N-05")
        self.cli("delete", "N-04")
        self.cli("reject", "N-03")
        self.assertIn("已否决", self.cli("restore", "N-04", fail=True))
        self.cli("reopen", "N-03")
        self.assertEqual(self.cli("restore", "N-04"), "N-04")

    def test_delete_and_restore_nodes(self):
        self.cli("requirement", "待删除需求")
        self.cli("stage", "N-03", "design")
        self.cli("bind", "N-03")
        self.cli("stage", "N-03", "implementation")
        self.cli("comment", "N-05", "实现评论")
        self.assertEqual(self.cli("delete", "N-04"), "N-04 N-05")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual([n["id"] for n in view["nodes"]], ["N-01", "N-02", "N-03"])
        self.assertFalse(view["nodes"][2]["bound"])
        self.assertEqual(view["pending"], [])
        self.cli("comment", "N-04", "不应写入", fail=True)
        self.cli("update", "N-04", "--status", "done", fail=True)
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.cli("restore", "N-05", fail=True)
        self.assertEqual(self.cli("restore", "N-04"), "N-04")
        self.cli("bind", "N-03")
        self.assertEqual(self.cli("restore", "N-05"), "N-05")
        self.assertEqual(json.loads(self.cli("show", "--json"))["pending"], ["C-01"])
        self.cli("delete", "N-04")
        self.assertEqual(self.cli("stage", "N-03", "design", "--title", "新设计"), "N-06")
        self.assertEqual(self.cli("delete", "N-03"), "N-03 N-06")
        self.assertEqual([n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]], ["N-01", "N-02"])
        self.assertEqual(self.cli("restore", "N-03"), "N-03")
        self.assertEqual(self.cli("delete", "N-02"), "N-02")
        self.assertEqual([n["id"] for n in json.loads(self.cli("show", "--json"))["nodes"]], ["N-01", "N-03"])
        self.assertEqual(self.cli("restore", "N-02"), "N-02")
