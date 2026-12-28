import { $, STATUS_LABELS, el, icon, pill } from "./panel.js";
import { TaskStore } from "./store.js";

const BUCKET_LABELS = {
  bound_active: "任务图",
  bound_done: "任务图 · 已完成",
  pool_open: "需求池",
  pool_rejected: "需求池 · 已否决",
};

export class PoolView {
  constructor({ store, panel, actions }) {
    this.store = store;
    this.panel = panel;
    this.actions = actions;
    this.contentEl = $("#poolContent");
    this.toggleRejectedBtn = $("#poolToggleRejectedBtn");
    this.pendingBtn = $("#pendingJumpBtn");
    this.pendingBadge = $("#pendingTotalBadge");
    this.pendingMenu = $("#pendingMenu");
    this.menuOpen = false;
    this._bindEvents();
  }

  _bindEvents() {
    this.toggleRejectedBtn.onclick = () => {
      if (this.store.saving || !this.panel.leaveEditor()) return;
      this.store.togglePoolRejected();
      this.actions.render();
    };
    this.pendingBtn.onclick = e => {
      e.stopPropagation();
      this.setMenuOpen(!this.menuOpen);
    };
    document.addEventListener("click", e => {
      if (this.menuOpen && !e.target.closest(".pendingWrap")) {
        this.setMenuOpen(false);
      }
    });
    document.addEventListener("keydown", e => {
      if (e.key === "Escape" && this.menuOpen) this.setMenuOpen(false);
    });
  }

  setMenuOpen(open) {
    this.menuOpen = Boolean(open);
    this.pendingBtn.setAttribute("aria-expanded", String(this.menuOpen));
    this.pendingMenu.hidden = !this.menuOpen;
  }

  clear() {
    this.setMenuOpen(false);
    this.pendingBtn.hidden = true;
    this.pendingBadge.textContent = "0";
    this.pendingMenu.replaceChildren();
    this.contentEl.replaceChildren();
    this.toggleRejectedBtn.hidden = true;
    $("#poolCount").textContent = "";
  }

  renderPendingMenu(groups) {
    if (!this.store.isProjectReady()) {
      this.setMenuOpen(false);
      this.pendingBtn.hidden = true;
      this.pendingBadge.textContent = "0";
      this.pendingMenu.replaceChildren();
      return;
    }
    const items = this.store.getPendingItems(groups);
    const totalComments = items.reduce((sum, item) => sum + item.pendingComments.length, 0);
    this.pendingBtn.hidden = totalComments === 0;
    this.pendingBadge.textContent = String(totalComments);
    if (!totalComments) {
      this.setMenuOpen(false);
      this.pendingMenu.replaceChildren();
      return;
    }

    const head = el("div", "pendingMenuHead row");
    head.append(
      el("strong", "", `全部待回复评论 · ${totalComments} 条`),
      el("span", "pendingMenuHint", "点击直达原节点")
    );
    const list = el("div", "pendingMenuList");
    for (const item of items) {
      const btn = el("button", "pendingItem");
      btn.type = "button";
      const top = el("div", "row pendingItemTop");
      const left = el("span", "inline");
      left.append(
        el("span", "id", item.node.id),
        el("span", "pendingScope", BUCKET_LABELS[item.bucket] || "任务图")
      );
      const right = el("span", "inline");
      right.append(
        pill(item.node.status),
        el("span", "pendingMini", `${item.pendingComments.length} 待回复`)
      );
      top.append(left, right);

      const title = el("strong", "pendingItemTitle", item.node.title);
      const first = item.pendingComments[0];
      const firstLine = (first.body || "").split("\n").find(l => l.trim()) || first.body || "";
      const preview = el(
        "p",
        "pendingItemPreview",
        `${first.id}: ${firstLine.length > 72 ? firstLine.slice(0, 71).trimEnd() + "…" : firstLine}`
      );
      btn.append(top, title, preview);
      btn.onclick = () => {
        this.setMenuOpen(false);
        this.actions.jumpToNode(item.node.id, { scrollToPending: true });
      };
      list.append(btn);
    }
    this.pendingMenu.replaceChildren(head, list);
  }

  createDoneAnchorPill(foldedDoneGroups) {
    const totalNodes = foldedDoneGroups.reduce((s, g) => s + g.length, 0);
    const pendingCount = foldedDoneGroups.reduce(
      (s, g) => s + g.reduce((ns, n) => ns + n.comments.filter(c => c.pending).length, 0),
      0
    );
    const warnIds = foldedDoneGroups
      .filter(g => this.store.getGroupDeliveryFlags(g).hasUnfinishedBranches)
      .map(g => g[0].id);
    const btn = el("button", "doneAnchorPill");
    btn.type = "button";
    btn.dataset.anchor = "done";
    btn.title = warnIds.length
      ? `已完成需求中仍有未完成分支：${warnIds.join(", ")}（点击展开查看）`
      : "点击以原位折叠卡片形式展开已完成交付";
    btn.append(
      el("span", "doneAnchorChev", "▸"),
      el("strong", "", "已完成交付"),
      el("span", "doneBucketCount", `+${foldedDoneGroups.length} 组 · ${totalNodes} 节点`)
    );
    if (warnIds.length) {
      btn.append(el("span", "doneWarnMini", `${warnIds.length} 组含未完成分支`));
    }
    if (pendingCount) {
      btn.append(el("span", "pendingMini", `${pendingCount} 待回复`));
    }
    btn.append(el("span", "doneBucketAction", "原位展开"));
    btn.onclick = e => {
      e.stopPropagation();
      this.actions.toggleHideDone(false);
    };
    return btn;
  }

  renderPool(groups) {
    const { poolOpen, poolRejected } = this.store.classifyGroups(groups);
    $("#poolCount").textContent = poolOpen.length ? String(poolOpen.length) : "";

    if (poolRejected.length) {
      this.toggleRejectedBtn.hidden = false;
      this.toggleRejectedBtn.textContent = this.store.poolRejectedOpen
        ? `收起已否决（${poolRejected.length}）`
        : `展开已否决（${poolRejected.length}）`;
    } else {
      this.toggleRejectedBtn.hidden = true;
    }

    if (this.store.activeView !== "pool") return;

    const frag = document.createDocumentFragment();

    const openSec = el("section", "poolSection");
    const openLabel = el("div", "poolSecLabel", `讨论中 / 待开始 · ${poolOpen.length} 组`);
    openSec.append(openLabel);
    if (!poolOpen.length) {
      const empty = el("div", "poolEmpty");
      empty.append(
        el("strong", "", "暂无待讨论的独立需求"),
        el("p", "", "点击顶部「新建需求」记录新想法，讨论并确认设计后再纳入当前任务。")
      );
      openSec.append(empty);
    } else {
      const list = el("div", "poolList");
      for (const group of poolOpen) {
        list.append(this._renderPoolGroup(group));
      }
      openSec.append(list);
    }
    frag.append(openSec);

    if (poolRejected.length) {
      const rejSec = el("section", "poolSection");
      const rejNodes = poolRejected.reduce((s, g) => s + g.length, 0);
      const rejPending = poolRejected.reduce(
        (s, g) => s + g.reduce((ns, n) => ns + n.comments.filter(c => c.pending).length, 0),
        0
      );
      const toggle = el("button", "poolFolderBtn");
      toggle.type = "button";
      toggle.setAttribute("aria-expanded", String(this.store.poolRejectedOpen));
      const left = el("span", "inline");
      left.append(
        el("span", "poolChev" + (this.store.poolRejectedOpen ? " open" : ""), "▸"),
        el("strong", "", `已否决需求 · ${poolRejected.length} 组`),
        el("span", "doneBucketCount", `${rejNodes} 节点`)
      );
      const right = el("span", "inline");
      if (rejPending) right.append(el("span", "pendingMini", `${rejPending} 待回复`));
      right.append(el("span", "doneBucketAction", this.store.poolRejectedOpen ? "收起" : "展开列表 ›"));
      toggle.append(left, right);
      toggle.onclick = () => {
        if (this.store.saving || !this.panel.leaveEditor()) return;
        this.store.togglePoolRejected();
        this.actions.render();
      };
      rejSec.append(toggle);

      if (this.store.poolRejectedOpen) {
        const rejList = el("div", "poolRejectedList");
        for (const group of poolRejected) {
          rejList.append(this._renderPoolGroup(group, true));
        }
        rejSec.append(rejList);
      }
      frag.append(rejSec);
    }

    this.contentEl.replaceChildren(frag);
  }

  _renderPoolGroup(group, isRejectedRoot = false) {
    const wrap = el("div", "poolGroup" + (isRejectedRoot ? " rejectedGroup" : ""));
    const primaryStages = isRejectedRoot
      ? group
      : group.filter(n => n === group[0] || n.status !== "rejected");
    const oldDesigns = isRejectedRoot
      ? []
      : group.filter(n => n !== group[0] && n.status === "rejected");

    const rootNode = primaryStages[0];
    const designs = primaryStages.slice(1).filter(n => n.kind === "design");
    const impls = primaryStages.slice(1).filter(n => n.kind === "implementation");
    const others = primaryStages.slice(1).filter(n => n.kind !== "design" && n.kind !== "implementation");
    const linearStages = [rootNode, ...designs, ...impls].filter(Boolean);
    const isSimpleLinear =
      designs.length <= 1 &&
      impls.length <= 1 &&
      others.length === 0 &&
      TaskStore.isExactLinearChain(linearStages, this.store.getEdges());

    if (isSimpleLinear) {
      const flow = el("div", "poolFlow");
      linearStages.forEach((node, idx) => {
        if (idx > 0) flow.append(el("span", "poolArrow", "→"));
        const card = this.panel.createNodeCard(node, true, false, id => this.actions.selectNode(id));
        card.classList.add("poolCard");
        flow.append(card);
      });
      wrap.append(flow);
    } else {
      // Neutral grouped sections without misleading arrows when a pool group has multiple designs/branches.
      const board = el("div", "poolStageGroups");
      if (rootNode) {
        const rootCard = this.panel.createNodeCard(rootNode, true, false, id => this.actions.selectNode(id));
        rootCard.classList.add("poolCard");
        board.append(rootCard);
      }
      const sections = [
        ["设计", designs],
        ["实现", impls],
        ["其他", others],
      ].filter(([, list]) => list.length > 0);
      for (const [label, list] of sections) {
        const sec = el("div", "poolStageGroup");
        sec.append(el("div", "poolStageGroupHead", `${label}（${list.length}）`));
        const row = el("div", "poolStageGroupRow");
        for (const node of list) {
          const card = this.panel.createNodeCard(node, true, false, id => this.actions.selectNode(id));
          card.classList.add("poolCard");
          const ps = Array.isArray(node.parents) && node.parents.length ? node.parents : node.parent_id ? [node.parent_id] : [];
          if (ps.length) {
            card.append(el("div", "poolParentHint", `上游：${ps.join(", ")}`));
          }
          row.append(card);
        }
        sec.append(row);
        board.append(sec);
      }
      wrap.append(board);
    }

    if (oldDesigns.length) {
      const details = el("details", "poolOldDesigns");
      if (oldDesigns.some(n => n.id === this.store.selectedId || n.comments.some(c => c.pending))) {
        details.open = true;
      }
      const pendingOld = oldDesigns.reduce((s, n) => s + n.comments.filter(c => c.pending).length, 0);
      const summary = el("summary", "", `历史已否决方案（${oldDesigns.length}）`);
      if (pendingOld) summary.append(" ", el("span", "pendingMini", `${pendingOld} 待回复`));
      details.append(summary);
      const subRow = el("div", "poolOldRow");
      for (const node of oldDesigns) {
        const card = this.panel.createNodeCard(node, true, false, id => this.actions.selectNode(id));
        card.classList.add("poolCard");
        subRow.append(card);
      }
      details.append(subRow);
      wrap.append(details);
    }
    return wrap;
  }
}
