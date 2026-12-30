"""Object-oriented command-line interface and snapshot formatter for Inkloop."""
import argparse
import json
from pathlib import Path
import sqlite3

from .db import Database
from .domain import CommentAction, EdgeRelation, NodeKind, NodeStatus, TaskSnapshot, ValidationError
from .installer import StandaloneInstaller
from .models import TaskService
from .projects import ProjectManager, ProjectRegistry
from .server import InkloopServer
from .skill_docs import SkillInstaller


class TaskFormatter:
    """Formats a TaskSnapshot for human terminal output or structured JSON."""

    @staticmethod
    def _artifact_lines(artifacts: list) -> list:
        lines = []
        for item in artifacts:
            if item.is_global:
                tags = []
                if item.category_label:
                    tags.append(item.category_label)
                if item.is_stale:
                    tags.append("待更新" + (f" · {item.stale_reason}" if item.stale_reason else ""))
                if item.updated_by_node:
                    tags.append(f"同步于 {item.updated_by_node}")
                tag_str = f" [{' | '.join(tags)}]" if tags else ""
                title_str = f" {item.title}" if item.title else ""
                lines.append(f"  全局信息 {item.id}{tag_str}{title_str} {item.location}")
                if item.summary:
                    lines.append(f"    说明: {item.summary}")
            else:
                lines.append(f"  产物 {item.id} {item.location}")
        return lines

    @staticmethod
    def _comment_preview(body: str, limit: int = 120) -> str:
        first_line = next((line.strip() for line in (body or "").splitlines() if line.strip()), "")
        has_more_lines = sum(1 for line in (body or "").splitlines() if line.strip()) > 1
        if len(first_line) > limit:
            return first_line[: limit - 1].rstrip() + "…"
        return f"{first_line}…" if has_more_lines else first_line

    @staticmethod
    def _format_node_block(node) -> list:
        lines = []
        stage = node.kind.label
        if node.parents:
            stage += " ← " + ", ".join(node.parents)
        elif node.parent_id:
            stage += f" ← {node.parent_id}"
        elif node.kind == NodeKind.REQUEST and node.bound:
            stage += " · 已纳入任务"
        prefix = f" {stage}" if stage else ""
        lines.append(f"\n{node.id}{prefix} [{node.status.label}] {node.title}")
        if node.body:
            lines.append("  " + node.body)
        lines.extend(TaskFormatter._artifact_lines(node.artifacts))
        for comment in node.comments:
            lines.append(f"  {comment.id} [{comment.state_label}] 用户评论 {comment.created}: {comment.body}")
            for reply in comment.replies:
                lines.append(f"    AI 回复 {reply.created}: {reply.body}")
        return lines

    def format_text(self, snap: TaskSnapshot) -> str:
        lines = [
            f"{snap.title} \n{snap.goal}",
            "待回复: " + (", ".join(snap.pending) or "无"),
        ]
        if snap.stale_artifacts:
            lines.append("待更新全局信息: " + ", ".join(snap.stale_artifacts))
        lines.extend(self._artifact_lines(snap.artifacts))
        for node in snap.nodes:
            lines.extend(self._format_node_block(node))
        return "\n".join(lines)

    def format_brief_text(self, snap: TaskSnapshot) -> str:
        groups = snap.grouped_nodes()
        buckets = snap.classify_groups(groups)
        progress = snap.bound_progress(groups)
        lines = [
            f"{snap.title}    任务进度 {progress['done']}/{progress['total']}    待回复 {len(snap.pending)}    待更新 {len(snap.stale_artifacts)}",
        ]
        if snap.goal:
            lines.append(snap.goal)
        lines.append("待回复: " + (", ".join(snap.pending) or "无"))
        if snap.stale_artifacts:
            lines.append("待更新全局信息: " + ", ".join(snap.stale_artifacts))
        if snap.artifacts:
            lines.extend(self._artifact_lines(snap.artifacts))

        global_adj = {}
        for edge in snap.edges:
            global_adj.setdefault(edge.from_id, []).append(edge.to_id)

        def can_reach(adj_map: dict, start_id: str, target_id: str) -> bool:
            if start_id == target_id:
                return True
            seen = {start_id}
            stack = [start_id]
            while stack:
                cur = stack.pop()
                for nxt in adj_map.get(cur, ()):
                    if nxt == target_id:
                        return True
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            return False

        def format_group_line(group: list) -> str:
            root = group[0]
            eff_status = snap.group_effective_status(group)
            ready, has_unfinished = snap.group_delivery_flags(group)
            extra_stages = [n for n in group[1:] if n.status != NodeStatus.REJECTED]
            id_set = {n.id for n in group}
            active_chain = [root, *extra_stages]
            active_ids = {n.id for n in active_chain}
            internal_edges = [e for e in snap.edges if e.from_id in active_ids and e.to_id in active_ids]
            internal_pairs = {(e.from_id, e.to_id) for e in internal_edges}
            active_designs = [n for n in extra_stages if n.kind == NodeKind.DESIGN]
            has_parallel_designs = False
            if len(active_designs) >= 2:
                internal_rev = {}
                for edge in internal_edges:
                    internal_rev.setdefault(edge.to_id, []).append(edge.from_id)

                def group_ancestors(start_id: str) -> set:
                    seen = set()
                    stack = list(internal_rev.get(start_id, ()))
                    while stack:
                        cur = stack.pop()
                        if cur not in seen:
                            seen.add(cur)
                            stack.extend(internal_rev.get(cur, ()))
                    return seen

                anc_by_design = {des.id: group_ancestors(des.id) for des in active_designs}
                for idx_a, des_a in enumerate(active_designs):
                    for des_b in active_designs[idx_a + 1 :]:
                        # Confirmed parallel designs: share a group ancestor AND mutually unreachable in full DAG.
                        if (anc_by_design[des_a.id] & anc_by_design[des_b.id]) and not can_reach(
                            global_adj, des_a.id, des_b.id
                        ) and not can_reach(global_adj, des_b.id, des_a.id):
                            has_parallel_designs = True
                            break
                    if has_parallel_designs:
                        break

            design_cnt = len(active_designs)
            impl_cnt = sum(1 for n in extra_stages if n.kind == NodeKind.IMPLEMENTATION)
            conv_cnt = sum(1 for n in extra_stages if len(n.parents) > 1)
            ext_cnt = sum(1 for e in snap.edges if (e.from_id in id_set) != (e.to_id in id_set))
            is_exact_linear = (
                design_cnt <= 1
                and impl_cnt <= 1
                and conv_cnt == 0
                and ext_cnt == 0
                and len(internal_edges) == len(active_chain) - 1
                and all((active_chain[i - 1].id, active_chain[i].id) in internal_pairs for i in range(1, len(active_chain)))
            )
            stage_tail = ""
            if extra_stages:
                if not is_exact_linear:
                    summary_parts = []
                    if design_cnt:
                        summary_parts.append(f"{design_cnt} 个设计" + ("（并行）" if has_parallel_designs else ""))
                    if impl_cnt:
                        summary_parts.append(f"{impl_cnt} 个实现")
                    if conv_cnt:
                        summary_parts.append(f"{conv_cnt} 个汇聚点")
                    if ext_cnt:
                        summary_parts.append(f"{ext_cnt} 条跨需求依赖")
                    stage_tail = "（" + " · ".join(summary_parts) + "）"
                else:
                    parts = [f"{n.id} {n.kind.label}[{n.status.label}]" for n in extra_stages]
                    stage_tail = "  → " + " → ".join(parts)
            hints = []
            if ready:
                hints.append("可确认交付")
            if has_unfinished:
                hints.append("仍有未完成分支")
            hint_tail = f"  [{' · '.join(hints)}]" if hints else ""
            return f"  {root.id} [{eff_status.label}] {root.title}{stage_tail}{hint_tail}"

        if buckets["bound_active"]:
            lines.append(f"\n当前任务（已纳入 · {len(buckets['bound_active'])} 组）")
            lines.extend(format_group_line(g) for g in buckets["bound_active"])

        if buckets["pool_open"]:
            lines.append(f"\n需求池（未纳入 · {len(buckets['pool_open'])} 组）")
            lines.extend(format_group_line(g) for g in buckets["pool_open"])

        if buckets["bound_done"] or buckets["pool_rejected"]:
            history_parts = []
            if buckets["bound_done"]:
                done_warn = [g[0].id for g in buckets["bound_done"] if snap.group_delivery_flags(g)[1]]
                done_text = f"已完成 {len(buckets['bound_done'])} 组"
                if done_warn:
                    done_text += f"（其中 {len(done_warn)} 组仍有未完成分支：{', '.join(done_warn)}）"
                history_parts.append(done_text)
            if buckets["pool_rejected"]:
                history_parts.append(f"已否决 {len(buckets['pool_rejected'])} 组")
            lines.append("\n历史摘要：" + " · ".join(history_parts))

        pending_rows = []
        for bucket_name in ("bound_active", "pool_open", "bound_done", "pool_rejected"):
            for group in buckets[bucket_name]:
                for node in group:
                    for comment in node.comments:
                        if comment.is_pending:
                            preview = self._comment_preview(comment.body)
                            pending_rows.append(f"  {comment.id}  {node.id} [{node.status.label}]  {preview}")
        if pending_rows:
            lines.append("\n待回复详情")
            lines.extend(pending_rows)

        if not snap.nodes:
            lines.append("\n暂无节点")
        else:
            sample_id = (
                (buckets["bound_active"] or buckets["pool_open"] or buckets["bound_done"] or buckets["pool_rejected"])[0][0].id
            )
            lines.append(f"\n提示：查看整组 `inkloop show {sample_id}` · 查看全部 `inkloop show --all`")
        return "\n".join(lines)

    def format_chain_text(self, snap: TaskSnapshot, node_ref: str) -> str:
        group_id, _, group = snap.resolve_chain(node_ref)
        scope = "已纳入任务" if group[0].bound else "需求池"
        pending_ids = [c.id for n in group for c in n.comments if c.is_pending]
        lines = [
            f"{snap.title} · {group_id}（{scope} · {len(group)} 节点）",
            "组内待回复: " + (", ".join(pending_ids) or "无"),
        ]
        for node in group:
            lines.extend(self._format_node_block(node))
        return "\n".join(lines)

    def format_json(self, snap: TaskSnapshot) -> str:
        return json.dumps(snap.to_dict(), ensure_ascii=False, indent=2)


class InkloopCLI:
    """Parses CLI commands and dispatches them to Inkloop domain services."""

    def __init__(self, formatter: TaskFormatter = None):
        self.formatter = formatter or TaskFormatter()
        self.parser = self.build_parser()
        self._commands = {
            "show": self._cmd_show,
            "artifact": self._cmd_artifact,
            "global": self._cmd_global,
            "add": self._cmd_add,
            "requirement": self._cmd_requirement,
            "stage": self._cmd_stage,
            "edge": self._cmd_edge,
            "bind": self._cmd_bind,
            "unbind": self._cmd_unbind,
            "reject": self._cmd_reject,
            "update": self._cmd_update,
            "comment": self._cmd_comment,
            "reply": self._cmd_reply,
        }
        for action in CommentAction:
            self._commands[action.value] = self._cmd_action

    def build_parser(self) -> argparse.ArgumentParser:
        from . import __version__

        p = argparse.ArgumentParser(prog="inkloop", description="Inkloop · 回笺")
        p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
        p.add_argument("--project", type=Path, default=None, help="项目目录，默认当前目录")
        sub = p.add_subparsers(dest="command", required=True)

        init = sub.add_parser("init", help="初始化当前任务")
        init.add_argument("title")
        init.add_argument("--goal", default="")
        init.add_argument("--sync", action="store_true", help="同时启用面向 Git 协作的可合并文本持久化层")
        init.add_argument("--register", action="store_true", help="初始化后顺带登记到用户级项目列表")
        init.add_argument("--alias", default="", help="配合 --register 设置项目别名")
        init.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径（默认 ~/.inkloop/projects.json）")

        add = sub.add_parser("add", help="添加任务节点")
        add.add_argument("title")
        add.add_argument("--body", default="")
        add.add_argument("--status", choices=NodeStatus.choices(), default=NodeStatus.TODO.value)

        req = sub.add_parser("requirement", help="新建独立需求节点")
        req.add_argument("title")
        req.add_argument("--body", default="")
        req.add_argument("--json", action="store_true")

        stage = sub.add_parser("stage", help="为需求或任务节点添加设计或实现阶段（支持并行分支与多父汇聚）")
        stage.add_argument("requirement", metavar="N-01")
        stage.add_argument("kind", choices=NodeKind.stage_choices())
        stage.add_argument("--title")
        stage.add_argument("--body", default="")
        stage.add_argument("--status", choices=NodeStatus.stage_choices(), default=NodeStatus.TODO.value)
        stage.add_argument("--parent", action="append", metavar="N-01", help="上游父节点编号，可重复传入形成多父汇聚")
        stage.add_argument("--json", action="store_true")

        edges = sub.add_parser("edge", help="增删节点之间的有向依赖边（自动环检测）").add_subparsers(
            dest="action", required=True
        )
        e_add = edges.add_parser("add", help="添加从上游到下游的有向边")
        e_add.add_argument("source", metavar="N-01")
        e_add.add_argument("target", metavar="N-02")
        e_add.add_argument("--relation", choices=EdgeRelation.choices(), default=EdgeRelation.FLOW.value)
        e_add.add_argument("--json", action="store_true")
        e_rm = edges.add_parser("remove", help="移除两个节点之间的有向边")
        e_rm.add_argument("source", metavar="N-01")
        e_rm.add_argument("target", metavar="N-02")

        sub.add_parser("bind", help="将已有设计的需求纳入当前任务").add_argument("node", metavar="N-01")
        sub.add_parser("unbind", help="将需求移出当前任务").add_argument("node", metavar="N-01")

        rej = sub.add_parser("reject", help="否决需求或当前设计")
        rej.add_argument("node", metavar="N-01")
        rej.add_argument("--reason", default="")

        update = sub.add_parser("update", help="更新节点")
        update.add_argument("node")
        update.add_argument("--title")
        update.add_argument("--body")
        update.add_argument("--status", choices=NodeStatus.choices())

        show = sub.add_parser("show", help="读取任务、评论和回复（默认简洁概览，--brief --json 适合助手，--all 查看全部）")
        show.add_argument("node", nargs="?", metavar="N-01", help="按节点编号查看整条需求链完整详情")
        show.add_argument("--brief", action="store_true", help="输出精简工作视图（保留全部待回复原文，折叠已完成与已否决历史）")
        show.add_argument("--all", action="store_true", help="输出完整任务、全部历史节点与评论")
        show.add_argument("--json", action="store_true")

        for name, help_text in [("comment", "给节点写评论"), ("reply", "回复评论")]:
            cmd = sub.add_parser(name, help=help_text)
            cmd.add_argument("ref", metavar="N-01" if name == "comment" else "C-01")
            cmd.add_argument("body")

        for action in CommentAction:
            cmd = sub.add_parser(action.value, help=action.label)
            cmd.add_argument(
                "ref",
                metavar="C-01|N-01" if action in (CommentAction.DELETE, CommentAction.RESTORE, CommentAction.REOPEN) else "C-01",
            )
            if action == CommentAction.EDIT:
                cmd.add_argument("body")

        serve = sub.add_parser("serve", help="启动本地 Web UI（默认支持切换已登记项目）")
        serve.add_argument("--port", type=int, default=7842)
        serve.add_argument("--single", action="store_true", help="仅服务当前单个项目，不加载用户级项目登记册")
        serve.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径（默认 ~/.inkloop/projects.json）")

        proj = sub.add_parser("project", help="管理用户级多项目登记册（默认 ~/.inkloop/projects.json）").add_subparsers(
            dest="action", required=True
        )
        p_add = proj.add_parser("add", help="登记已初始化的项目目录（支持单入口切换）")
        p_add.add_argument("path", nargs="?", type=Path, help="项目目录（省略时使用 --project 或当前目录）")
        p_add.add_argument("--alias", default=None, help="自定义显示名称（64 字以内单行文本）")
        p_add.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径")
        p_add.add_argument("--json", action="store_true")

        p_list = proj.add_parser("list", help="列出已登记项目")
        p_list.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径")
        p_list.add_argument("--json", action="store_true")

        p_rm = proj.add_parser("remove", help="从登记册移除项目（不删除磁盘文件）")
        p_rm.add_argument("ref", metavar="ID|PATH", help="项目编号或目录路径")
        p_rm.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径")
        p_rm.add_argument("--json", action="store_true")

        p_prune = proj.add_parser("prune", help="清理目录或 task.db 已缺失的失效登记项")
        p_prune.add_argument("--dry-run", action="store_true", help="仅预览待清理项，不写入变更")
        p_prune.add_argument("--registry", type=Path, default=None, help="自定义项目登记册路径")
        p_prune.add_argument("--json", action="store_true")

        artifacts = sub.add_parser("artifact", help="关联或移除任务、节点的产物").add_subparsers(
            dest="action", required=True
        )
        link = artifacts.add_parser("add", help="关联文件路径或网址")
        link.add_argument("target", metavar="task|N-01")
        link.add_argument("location", help="项目相对路径或 HTTP(S) 链接")
        artifacts.add_parser("remove", help="仅解除关联").add_argument("ref", metavar="A-01")

        glob = sub.add_parser("global", help="管理全局信息（架构图、ER 图、代码约束等）").add_subparsers(
            dest="action", required=True
        )
        g_list = glob.add_parser("list", help="列出全局信息")
        g_list.add_argument("--stale", action="store_true", help="仅显示待更新项")
        g_list.add_argument("--json", action="store_true")

        cat_help = "分类标签（常用：设计/规范/资料，也支持任意 32 字内自定义短标签）"
        g_add = glob.add_parser("add", help="登记全局信息")
        g_add.add_argument("location", help="项目相对路径或 HTTP(S) 链接")
        g_add.add_argument("--title", default="")
        g_add.add_argument("--category", default="", help=cat_help)
        g_add.add_argument("--summary", default="")
        g_add.add_argument("--node", dest="node_ref")
        g_add.add_argument("--note", default="")

        g_upd = glob.add_parser("update", help="编辑全局信息元信息或路径")
        g_upd.add_argument("ref", metavar="A-01")
        g_upd.add_argument("--title")
        g_upd.add_argument("--category", help=cat_help)
        g_upd.add_argument("--summary")
        g_upd.add_argument("--location")
        g_upd.add_argument("--node", dest="node_ref")
        g_upd.add_argument("--note", default="")

        g_stale = glob.add_parser("stale", help="将全局信息标记为待更新")
        g_stale.add_argument("ref", metavar="A-01")
        g_stale.add_argument("--reason", default="")

        g_sync = glob.add_parser("sync", help="确认全局信息已同步（可选切换新版本路径）")
        g_sync.add_argument("ref", metavar="A-01")
        g_sync.add_argument("--location")
        g_sync.add_argument("--node", dest="node_ref")
        g_sync.add_argument("--note", default="")

        g_pro = glob.add_parser("promote", help="将节点产物沉淀为全局信息（新建或更新为新版本）")
        g_pro.add_argument("source", metavar="A-01")
        g_pro.add_argument("--target", metavar="A-02", help="已有全局信息编号；留空则新建")
        g_pro.add_argument("--title", default="")
        g_pro.add_argument("--category", default="", help=cat_help)
        g_pro.add_argument("--summary", default="")
        g_pro.add_argument("--note", default="")

        skill = sub.add_parser("skill", help="安装、更新或卸载用户级 Inkloop Skill（不修改任何项目文件）").add_subparsers(
            dest="action", required=True
        )
        s_inst = skill.add_parser("install", help="安装或更新用户级 Inkloop Skill")
        s_inst.add_argument(
            "--dir",
            dest="skill_dir",
            type=Path,
            help="自定义用户级 skills 根目录（默认 ~/.agents/skills）",
        )
        s_inst.add_argument("--cmd", help="写入 Skill 的 inkloop 命令路径（默认使用本机当前可执行文件路径；相对路径会转为绝对路径）")
        s_inst.add_argument("--json", action="store_true")

        s_uninst = skill.add_parser("uninstall", help="卸载用户级 Inkloop Skill")
        s_uninst.add_argument(
            "--dir",
            dest="skill_dir",
            type=Path,
            help="自定义用户级 skills 根目录（需与安装时传入的 --dir 一致，默认 ~/.agents/skills）",
        )
        s_uninst.add_argument("--json", action="store_true")

        self_cmd = sub.add_parser("self", help="查看独立安装状态或卸载本机 Inkloop CLI").add_subparsers(
            dest="action", required=True
        )
        self_status = self_cmd.add_parser("status", help="查看当前 Inkloop CLI、运行目录与 Skill 安装状态")
        self_status.add_argument("--home", dest="install_home", type=Path, default=None, help="自定义应用安装目录")
        self_status.add_argument("--bin-dir", type=Path, default=None, help="自定义 CLI 目录")
        self_status.add_argument("--json", action="store_true")

        self_uninst = self_cmd.add_parser("uninstall", help="卸载独立安装的 Inkloop CLI、运行文件、PATH 配置与托管 Skill")
        self_uninst.add_argument("--home", dest="install_home", type=Path, default=None, help="自定义应用安装目录")
        self_uninst.add_argument("--bin-dir", type=Path, default=None, help="自定义 CLI 目录")
        self_uninst.add_argument("--skill-dir", dest="skill_dirs", action="append", type=Path, help="指定要卸载的 skills 根目录")
        self_uninst.add_argument("--keep-skill", action="store_true", help="卸载 CLI 时保留用户级 Skill")
        self_uninst.add_argument("--json", action="store_true")

        sync_parser = sub.add_parser(
            "sync",
            help="手动同步本地任务库与面向 Git 协作的可合并文本持久化层（无子命令时自动按方向同步）",
        )
        sync_parser.add_argument("--json", action="store_true", help="以 JSON 格式输出同步结果")
        sync_cmd = sync_parser.add_subparsers(dest="action", required=False)

        sy_en = sync_cmd.add_parser("enable", help="启用文本持久化层（默认写入 .inkloop/store 并配置 .inkloop/.gitignore）")
        sy_en.add_argument("--dir", dest="store_dir", default=None, help="仓库内文本持久化相对路径（默认 .inkloop/store）")
        sy_en.add_argument(
            "--external-dir",
            dest="external_dir",
            type=Path,
            default=None,
            help="本地独享的外部同步目录（如独立 Git worktree，写入 gitignored 的 .inkloop/sync.local.json）",
        )
        sy_en.add_argument(
            "--source",
            choices=("store", "db"),
            default=None,
            help="当本地库与已有文本层内容不一致时，显式指定以哪一侧为准（store 或 db）",
        )
        sy_en.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

        sy_dis = sync_cmd.add_parser("disable", help="关闭文本持久化层，切回纯本地 .inkloop/task.db 模式")
        sy_dis.add_argument("--remove-store", action="store_true", help="同时仅删除 Inkloop 托管的文本持久化文件")
        sy_dis.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

        sy_st = sync_cmd.add_parser("status", help="查看文本持久化配置、双向同步状态与冲突列表")
        sy_st.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

        sy_im = sync_cmd.add_parser("import", help="校验文本持久化层并将远端变更导入本地 .inkloop/task.db")
        sy_im.add_argument("--force", action="store_true", help="显式以文本层覆盖本地未导出修改或分歧状态（仍校验文本层完整性）")
        sy_im.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

        sy_ex = sync_cmd.add_parser("export", help="将当前本地 .inkloop/task.db 导出到文本持久化层")
        sy_ex.add_argument("--force", action="store_true", help="显式以本地库覆盖已分歧或缺失的文本层（仍拦截未解决的 Git 冲突）")
        sy_ex.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        return p

    def _cmd_show(self, service: TaskService, args) -> None:
        modes = sum(bool(x) for x in (args.node, args.brief, args.all))
        if modes > 1:
            raise ValidationError("节点编号、--brief 和 --all 不能同时使用")
        snap = service.snapshot()
        if args.node:
            if args.json:
                print(json.dumps(snap.to_chain_dict(args.node), ensure_ascii=False, indent=2))
            else:
                print(self.formatter.format_chain_text(snap, args.node))
            return
        if args.brief:
            if args.json:
                print(json.dumps(snap.to_brief_dict(), ensure_ascii=False, indent=2))
            else:
                print(self.formatter.format_brief_text(snap))
            return
        if args.all:
            print(self.formatter.format_json(snap) if args.json else self.formatter.format_text(snap))
            return
        print(self.formatter.format_json(snap) if args.json else self.formatter.format_brief_text(snap))

    def _cmd_artifact(self, service: TaskService, args) -> None:
        if args.action == "add":
            print(service.artifacts.attach(args.target, args.location))
        else:
            print(service.artifacts.detach(args.ref))

    def _cmd_global(self, service: TaskService, args) -> None:
        if args.action == "list":
            items = service.snapshot().artifacts
            if args.stale:
                items = [item for item in items if item.is_stale]
            if args.json:
                print(json.dumps([item.to_dict() for item in items], ensure_ascii=False, indent=2))
            else:
                lines = self.formatter._artifact_lines(items)
                print("\n".join(lines) if lines else "暂无全局信息")
        elif args.action == "add":
            print(
                service.artifacts.attach(
                    "task",
                    args.location,
                    title=args.title,
                    category=args.category,
                    summary=args.summary,
                    node_ref=args.node_ref,
                    note=args.note,
                    allow_existing=False,
                )
            )
        elif args.action == "update":
            print(
                service.artifacts.update(
                    args.ref,
                    title=args.title,
                    category=args.category,
                    summary=args.summary,
                    location=args.location,
                    node_ref=args.node_ref,
                    note=args.note,
                )
            )
        elif args.action == "stale":
            print(service.artifacts.mark_stale(args.ref, args.reason))
        elif args.action == "sync":
            print(service.artifacts.mark_synced(args.ref, args.location, args.node_ref, args.note))
        elif args.action == "promote":
            print(
                service.artifacts.promote(
                    args.source,
                    target_ref=args.target,
                    title=args.title,
                    category=args.category,
                    summary=args.summary,
                    note=args.note,
                )
            )

    def _cmd_add(self, service: TaskService, args) -> None:
        print(service.add_node(args.title, args.body, args.status))

    def _cmd_requirement(self, service: TaskService, args) -> None:
        result = service.requirements.create_requirement(args.title, args.body)
        print(json.dumps(result, ensure_ascii=False) if args.json else result["id"])

    def _cmd_stage(self, service: TaskService, args) -> None:
        result = service.requirements.add_stage(
            args.requirement,
            args.kind,
            args.title,
            args.body,
            args.status,
            parents=args.parent,
        )
        print(json.dumps(result, ensure_ascii=False) if args.json else result["id"])

    def _cmd_edge(self, service: TaskService, args) -> None:
        if args.action == "add":
            result = service.requirements.add_edge(args.source, args.target, args.relation)
            print(json.dumps(result, ensure_ascii=False) if args.json else f"{result['from']} -> {result['to']}")
        else:
            result = service.requirements.remove_edge(args.source, args.target)
            print(f"{result['from']} -x- {result['to']}")

    def _cmd_bind(self, service: TaskService, args) -> None:
        print(service.requirements.bind(args.node, True)["id"])

    def _cmd_unbind(self, service: TaskService, args) -> None:
        print(service.requirements.bind(args.node, False)["id"])

    def _cmd_reject(self, service: TaskService, args) -> None:
        print(" ".join(service.requirements.reject(args.node, args.reason)))

    def _cmd_update(self, service: TaskService, args) -> None:
        fields = {k: v for k, v in vars(args).items() if k in ("title", "body", "status") and v is not None}
        service.update_node(args.node, fields)
        print(args.node)

    def _cmd_comment(self, service: TaskService, args) -> None:
        print(service.comments.post_comment(args.ref, args.body))

    def _cmd_reply(self, service: TaskService, args) -> None:
        print(service.comments.post_reply(args.ref, args.body))

    def _cmd_action(self, service: TaskService, args) -> None:
        if args.ref.startswith("N-"):
            if args.command == CommentAction.REOPEN.value:
                service.update_node(args.ref, {"status": NodeStatus.TODO.value})
                print(args.ref)
                return
            if args.command == CommentAction.DELETE.value:
                print(" ".join(service.delete_node(args.ref)))
                return
            if args.command == CommentAction.RESTORE.value:
                print(service.restore_node(args.ref))
                return
        service.comments.apply_action(args.command, args.ref, getattr(args, "body", None))
        print(args.ref)

    def _cmd_skill(self, args) -> None:
        installer = SkillInstaller()
        if args.action == "install":
            result = installer.install(cmd=args.cmd, custom_dir=args.skill_dir)
        else:
            result = installer.uninstall(custom_dir=args.skill_dir)
        if args.json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(result.format_line())

    def _cmd_self(self, args) -> None:
        installer = StandaloneInstaller()
        if args.action == "status":
            info = installer.status(install_home=args.install_home, bin_dir=args.bin_dir)
            if args.json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                mode_labels = {
                    "standalone": "独立安装",
                    "package": "Python 包安装",
                    "source": "源码目录运行",
                }
                print(f"Inkloop {info['version']}（{mode_labels.get(info['mode'], info['mode'])}）")
                print(f"- CLI：{info['bin_path']}")
                print(f"- 运行目录：{info['app_dir']}")
                for skill in info["skills"]:
                    state = "已安装（托管）" if skill["managed"] else ("已存在（非托管）" if skill["exists"] else "未安装")
                    print(f"- Skill：{skill['path']}（{state}）")
        else:
            result = installer.uninstall(
                install_home=args.install_home,
                bin_dir=args.bin_dir,
                skill_dirs=args.skill_dirs,
                keep_skill=args.keep_skill,
            )
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(result.format_summary())

    def _cmd_project(self, args, project_arg: Path) -> None:
        registry = ProjectRegistry(path=args.registry)
        if args.action == "add":
            target_dir = args.path if args.path is not None else project_arg
            entry, status = registry.add(target_dir, alias=args.alias)
            payload = {
                "status": status,
                "id": entry.id,
                "name": entry.name,
                "alias": entry.alias,
                "path": str(entry.path),
                "registry": str(registry.path),
            }
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                labels = {"added": "已登记项目：", "updated": "已更新项目别名：", "unchanged": "项目已在登记册中："}
                alias_str = f"（别名：{entry.alias}）" if entry.alias else ""
                print(f"{labels.get(status, status)}{entry.id}  {entry.path}{alias_str}")
        elif args.action == "list":
            registry.load()
            manager = ProjectManager(registry=registry)
            listing = manager.list_projects()
            if args.json:
                print(json.dumps(listing, ensure_ascii=False, indent=2))
            else:
                items = listing["projects"]
                if not items:
                    print("暂无已登记项目。可运行 inkloop project add [项目目录] 登记。")
                    return
                for item in items:
                    state = item["task_title"] if item["available"] else f"不可用（{item['error']}）"
                    print(f"  {item['id']}  {item['display_name']}  {state}  {item['short_path']}")
        elif args.action == "remove":
            removed = registry.remove(args.ref)
            payload = {"status": "removed", "id": removed.id, "path": str(removed.path), "registry": str(registry.path)}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"已移出项目登记册：{removed.id}  {removed.path}")
        elif args.action == "prune":
            removed = registry.prune(dry_run=args.dry_run)
            payload = {
                "dry_run": bool(args.dry_run),
                "removed": [{"id": e.id, "path": str(e.path)} for e in removed],
                "registry": str(registry.path),
            }
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                if not removed:
                    print("没有需要清理的失效项目。")
                    return
                prefix = "待清理失效项目（dry-run）：" if args.dry_run else "已清理失效项目："
                print(prefix)
                for entry in removed:
                    print(f"  {entry.id}  {entry.path}")

    @staticmethod
    def _require_local_db(db: Database) -> None:
        if db.exists():
            return
        if db.sync.has_initialized_source():
            raise ValidationError(
                "检测到已配置的文本持久化层但尚未生成本地任务库，请先运行 inkloop sync（或 inkloop sync import）导入"
            )
        raise ValidationError("请先运行 inkloop init 任务名称")

    def _cmd_sync(self, db: Database, args) -> None:
        as_json = bool(getattr(args, "json", False))
        if args.action is None:
            result = db.sync.sync(db)
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            elif result["action"] == "noop":
                print(f"已是最新，无需同步（{result['store_dir']}）")
            elif result["action"] == "imported":
                print(
                    f"已从 {result['store_dir']} 导入本地索引（节点 {result['nodes']} · 边 {result['edges']} · "
                    f"评论 {result['comments']} · 回复 {result['replies']} · 产物 {result['artifacts']}）"
                )
            else:
                print(
                    f"已导出到 {result['store_dir']}（写入 {result['written']} 个，清理 {result['removed']} 个，共 {result['total']} 个文件）"
                )
            return
        if args.action == "enable":
            result = db.sync.enable(
                db,
                store_dir=args.store_dir,
                external_dir=args.external_dir,
                source=args.source,
            )
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                mode_label = "外部独立目录" if result["mode"] == "external" else "仓库文本层"
                action_label = {
                    "exported": "已导出文本持久化层",
                    "imported": "已从文本层导入本地索引",
                    "unchanged": "已启用且与文本层一致",
                }.get(result["action"], result["action"])
                print(f"{action_label}（{mode_label}：{result['store_dir']}）")
                if result.get("gitignore_warning"):
                    print(f"提示：{result['gitignore_warning']}")
        elif args.action == "disable":
            result = db.sync.disable(db, remove_store=args.remove_store)
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                if result["removed_store"]:
                    extra = "并已删除托管文本持久化目录"
                elif result.get("removed_files"):
                    extra = f"并已清理 {result['removed_files']} 个托管文件（保留目录中非托管内容）"
                else:
                    extra = "（保留已有文本文件与本地 task.db）"
                synced_note = "已将最新文本层同步至本地 task.db，" if result.get("materialized_db") else ""
                print(f"{synced_note}已关闭文本持久化层{extra}")
        elif args.action == "status":
            info = db.sync.status(db)
            if as_json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                if not info["enabled"]:
                    print("文本持久化层：未启用（纯本地 .inkloop/task.db 模式）")
                    return
                mode_label = {"repo": "仓库文本层", "external": "外部独立目录", "conflict": "配置冲突"}.get(
                    info["mode"], info["mode"]
                )
                print(f"文本持久化层：已启用（{mode_label} · {info['store_dir'] or '未解析'}）")
                state_labels = {
                    "in_sync": "已同步",
                    "local_ahead": "本地有未导出修改（可运行 inkloop sync 或 inkloop sync export）",
                    "store_ahead": "文本层有未导入更新（可运行 inkloop sync 或 inkloop sync import）",
                    "cold_clone": "尚未生成本地索引（可运行 inkloop sync 或 inkloop sync import）",
                    "diverged": "本地与文本层已分歧（请显式运行 inkloop sync import --force 或 inkloop sync export --force）",
                    "store_missing": "同步目录缺少有效文本文件",
                    "conflict": "文本层存在冲突或校验错误（请解决后运行 inkloop sync）",
                }
                if info["conflicts"]:
                    print(f"状态：{state_labels.get(info['state'], '存在异常')}（共 {len(info['conflicts'])} 项）：")
                    for item in info["conflicts"]:
                        loc = ""
                        if item.get("lines"):
                            spans = [
                                f"第 {s} 行" if s == e else f"第 {s}-{e} 行" for s, e in item["lines"]
                            ]
                            loc = "，" + "、".join(spans)
                        label = item.get("entity_label") or ""
                        meta = f"（{label}{loc}）" if (label or loc) else ""
                        print(f"  - {item['path']}{meta}：{item['reason']}")
                else:
                    print(f"状态：{state_labels.get(info['state'], info['state'])}")
                    counts = info.get("counts") or {}
                    if counts:
                        print(
                            f"实体：节点 {counts.get('nodes', 0)} · 边 {counts.get('edges', 0)} · "
                            f"评论 {counts.get('comments', 0)} · 回复 {counts.get('replies', 0)} · "
                            f"产物 {counts.get('artifacts', 0)}"
                        )
                if info.get("gitignore_warning"):
                    print(f"提示：{info['gitignore_warning']}")
        elif args.action == "import":
            result = db.sync.import_store(db, force=args.force)
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            elif result["action"] == "noop":
                print(f"本地索引已与 {result['store_dir']} 一致，无需导入")
            else:
                print(
                    f"已从 {result['store_dir']} 导入本地索引（节点 {result['nodes']} · 边 {result['edges']} · "
                    f"评论 {result['comments']} · 回复 {result['replies']} · 产物 {result['artifacts']}）"
                )
        elif args.action == "export":
            result = db.sync.export(db, force=args.force)
            if as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"已导出到 {result['store_dir']}（写入 {result['written']} 个，清理 {result['removed']} 个，共 {result['total']} 个文件）"
                )

    def run(self, argv=None) -> None:
        args = self.parser.parse_args(argv)
        explicit_project = args.project is not None
        project_dir = (args.project if explicit_project else Path.cwd()).resolve()
        db = Database(project_dir / ".inkloop" / "task.db")
        try:
            if args.command == "init":
                db.initialize(args.title, args.goal)
                print("已创建任务", args.title)
                if args.sync:
                    sync_res = db.sync.enable(db)
                    print(f"已启用文本持久化层：{sync_res['store_dir']}")
                    if sync_res.get("gitignore_warning"):
                        print(f"提示：{sync_res['gitignore_warning']}")
                if args.register:
                    entry, _ = ProjectRegistry(path=args.registry).add(project_dir, alias=args.alias or None)
                    print(f"已登记项目：{entry.id}  {entry.path}")
                return
            if args.command == "sync":
                self._cmd_sync(db, args)
                return
            if args.command == "skill":
                self._cmd_skill(args)
                return
            if args.command == "self":
                self._cmd_self(args)
                return
            if args.command == "project":
                self._cmd_project(args, project_dir)
                return
            if args.command == "serve":
                if not 0 <= args.port <= 65535:
                    raise ValidationError("端口无效")
                if args.single:
                    self._require_local_db(db)
                    InkloopServer(db.path, args.port).serve_forever()
                    return
                registry = ProjectRegistry(path=args.registry)
                if explicit_project:
                    self._require_local_db(db)
                    InkloopServer(db.path, args.port, registry=registry).serve_forever()
                    return
                if db.exists():
                    InkloopServer(db.path, args.port, registry=registry).serve_forever()
                    return
                if not registry.load():
                    if db.sync.has_initialized_source():
                        raise ValidationError(
                            "检测到已配置的文本持久化层但尚未生成本地任务库，请先运行 inkloop sync（或 inkloop sync import）导入"
                        )
                    raise ValidationError("当前目录尚未初始化任务且暂无已登记项目；请运行 inkloop init 任务名称 或 inkloop project add <目录>")
                InkloopServer(None, args.port, registry=registry).serve_forever()
                return
            self._require_local_db(db)
            service = TaskService(db)
            self._commands[args.command](service, args)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.parser.error(str(exc))
        except KeyboardInterrupt:
            pass


def main(argv=None) -> None:
    InkloopCLI().run(argv)
