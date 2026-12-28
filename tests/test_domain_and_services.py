import unittest

from helpers import InkloopTestCase
from inkloop import ArtifactFileService, Database, TaskService
from inkloop.domain import (
    Artifact,
    Comment,
    CommentAction,
    ConflictError,
    EntityRef,
    ForbiddenError,
    Node,
    NodeKind,
    NodeStatus,
    NotFoundError,
    Reply,
    ValidationError,
)


class DomainObjectTests(unittest.TestCase):
    def test_enums_labels_and_entity_refs(self):
        self.assertEqual(NodeStatus.TODO.label, "待开始")
        self.assertEqual(NodeStatus.ACTIVE.label, "进行中")
        self.assertEqual(NodeStatus.DONE.label, "已完成")
        self.assertEqual(NodeStatus.BLOCKED.label, "受阻")
        self.assertEqual(NodeStatus.REJECTED.label, "已否决")
        self.assertEqual(NodeKind.REQUEST.label, "需求")
        self.assertEqual(NodeKind.DESIGN.label, "设计")
        self.assertEqual(NodeKind.IMPLEMENTATION.label, "实现")
        self.assertEqual(NodeKind.DESIGN.default_title, "设计方案")
        self.assertEqual(CommentAction.EDIT.label, "编辑评论")

        ref = EntityRef.parse("N-07", "N")
        self.assertEqual(ref.number, 7)
        self.assertEqual(ref.format(), "N-07")
        self.assertEqual(str(ref), "N-07")
        with self.assertRaises(ValidationError):
            EntityRef.parse("X-01", "N")

    def test_entities_behavior_and_serialization(self):
        self.assertEqual(Artifact.normalize_location("./docs/a.md"), "docs/a.md")
        self.assertTrue(Artifact(id="A-01", location="https://example.com").is_web_url)
        self.assertFalse(Artifact(id="A-02", location="docs/a.md").is_web_url)
        with self.assertRaises(ValidationError):
            Artifact.normalize_location("../escape.md")

        comment = Comment(
            id="C-01",
            body="check",
            created="2026-01-01T00:00:00+00:00",
            replies=[Reply(body="ok", created="2026-01-01T01:00:00+00:00")],
            edited="2026-01-01T02:00:00+00:00",
        )
        self.assertTrue(comment.is_pending)
        self.assertEqual(comment.state_label, "待回复 · 已编辑")
        self.assertEqual(comment.to_dict()["pending"], True)

        node = Node(id="N-01", title="T", body="B", status=NodeStatus.ACTIVE, revision=2)
        node.check_revision(2, "stale")
        with self.assertRaises(ConflictError):
            node.check_revision(1, "stale")


class ServiceLayerTests(InkloopTestCase):
    def test_task_service_and_file_service_classes(self):
        db = Database(self.project / ".inkloop/task.db")
        service = TaskService(db)
        files = ArtifactFileService(self.project)

        req = service.requirements.create_requirement("OOP 重构", "类结构清晰")
        self.assertEqual(req["id"], "N-03")
        des = service.requirements.add_stage("N-03", "design", "设计方案", "UML")
        self.assertEqual(des["id"], "N-04")
        service.requirements.bind("N-04", True, revision=0)
        imp = service.requirements.add_stage("N-03", "implementation", "实现", "完成", status="done")
        self.assertEqual(imp["id"], "N-05")

        snap = service.snapshot()
        n03 = next(n for n in snap.nodes if n.id == "N-03")
        n04 = next(n for n in snap.nodes if n.id == "N-04")
        self.assertEqual(n03.status, NodeStatus.ACTIVE)
        self.assertEqual(n04.status, NodeStatus.DONE)
        service.update_node("N-03", {"status": "done"})
        self.assertEqual(next(n for n in service.snapshot().nodes if n.id == "N-03").status, NodeStatus.DONE)

        with self.assertRaises(NotFoundError):
            service.update_node("N-99", {"title": "missing"})

        sample = self.project / "README.md"
        sample.write_text("# Inkloop\n", encoding="utf-8")
        art_id = service.artifacts.attach("N-03", "README.md")
        artifact = service.artifacts.get(art_id)
        self.assertIsNotNone(artifact)
        meta = files.inspect(artifact)
        self.assertEqual(meta.kind, "markdown")
        self.assertTrue(meta.previewable)
        content = files.read(artifact)
        self.assertIn("text/plain", content.content_type)

        with self.assertRaises(ForbiddenError):
            files.resolve_path(Artifact(id="A-99", location="../outside.txt"))

        # Rejecting a root requirement and then deleting it cascades to all downstream stages,
        # while restore_node restores each stage individually.
        service.requirements.reject("N-03", reason="不再需要")
        deleted = service.delete_node("N-03")
        self.assertEqual(deleted, ["N-03", "N-04", "N-05"])
        self.assertEqual([n.id for n in service.snapshot().nodes], ["N-01", "N-02"])
        service.restore_node("N-03")
        self.assertEqual([n.id for n in service.snapshot().nodes], ["N-01", "N-02", "N-03"])
        service.restore_node("N-04")
        service.restore_node("N-05")
        self.assertEqual([n.id for n in service.snapshot().nodes], ["N-01", "N-02", "N-03", "N-04", "N-05"])
