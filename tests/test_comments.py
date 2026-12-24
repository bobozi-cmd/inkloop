import json

from helpers import InkloopTestCase


class CommentTests(InkloopTestCase):
    def test_thread_identity_and_persistence(self):
        self.cli("comment", "N-02", "记录峰值")
        self.cli("comment", "N-01", "记录负载")
        for _ in range(2):
            self.assertEqual(json.loads(self.cli("show", "--json"))["pending"], ["C-01", "C-02"])
        self.cli("reply", "C-02", "500 QPS")
        self.cli("reply", "C-02", "另测 1000 QPS")
        view = json.loads(self.cli("show", "--json"))
        self.assertEqual(view["pending"], ["C-01"])
        self.assertEqual(len(view["nodes"][0]["comments"][0]["replies"]), 2)
        self.assertIn("记录峰值", self.cli("show"))

    def test_invalid_writes(self):
        for args in [
            ("init", "覆盖"),
            ("reply", "C-99", "x"),
            ("comment", "N-99", "x"),
            ("comment", "N-01", "  "),
            ("update", "N-01", "--status", "other"),
            ("update", "N-01", "--title", " "),
        ]:
            self.cli(*args, fail=True)
        self.assertIn("性能分析", self.cli("show"))

    def test_edit_resolve_delete_restore(self):
        def view():
            return json.loads(self.cli("show", "--json"))

        self.cli("comment", "N-01", "初稿")
        self.cli("reply", "C-01", "答复一")
        self.cli("edit", "C-01", "  ", fail=True)
        self.cli("edit", "C-01", "初稿")
        self.assertEqual(view()["pending"], [])
        self.cli("edit", "C-01", "修正")
        self.assertEqual(view()["pending"], ["C-01"])
        self.cli("resolve", "C-01")
        self.assertEqual(view()["pending"], [])
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.cli("reopen", "C-01")
        self.assertEqual(view()["pending"], ["C-01"])
        self.cli("reply", "C-01", "答复二")
        self.assertEqual(view()["pending"], [])
        self.cli("delete", "C-01")
        self.assertEqual(view()["nodes"][0]["comments"], [])
        self.assertNotIn("答复", self.cli("show"))
        self.cli("reply", "C-01", "不应写入", fail=True)
        self.assertEqual(self.cli("comment", "N-02", "新评论"), "C-02")
        self.cli("restore", "C-01")
        old = view()["nodes"][0]["comments"][0]
        self.assertEqual(old["body"], "修正")
        self.assertTrue(old["edited"])
        self.assertEqual([r["body"] for r in old["replies"]], ["答复一", "答复二"])
