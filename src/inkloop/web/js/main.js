import { ApiClient } from "./api.js";
import { CanvasView } from "./canvas.js";
import { DialogManager } from "./dialogs.js";
import { GlobalInfoView } from "./global-view.js";
import { MarkdownRenderer } from "./markdown.js";
import { $, KIND_LABELS, NodePanelView, el, shortcuts } from "./panel.js";
import { PoolView } from "./pool-view.js";
import { TaskStore } from "./store.js";
import { FileViewerDialog, TextEditorDialog } from "./viewer.js";

export class InkloopApp {
  constructor() {
    this.phone = matchMedia("(max-width:620px)");
    this.graphViewEl = $("#graphView");
    this.canvasPaneEl = $(".canvas");
    this.poolPaneEl = $("#poolPane");
    this.globalViewEl = $("#globalView");
    this.panelEl = $("#panel");
    this.composerField = $("#composer textarea");

    const hash = location.hash.slice(1);
    const initialView = hash === "global" ? "global" : hash === "pool" ? "pool" : "graph";
    const initialId = hash && hash !== "global" && hash !== "pool" ? hash : "";
    this._pendingDeepLink = initialId;
    this.api = new ApiClient();
    this.store = new TaskStore({
      selectedId: initialId,
      collapsed: this.phone.matches && !initialId,
    });
    this.store.activeView = initialView;
    this.markdown = new MarkdownRenderer();
    this.viewer = new FileViewerDialog(this.store, this.api, this.markdown);
    this.textEditor = new TextEditorDialog(this.store, this.markdown, item => this.viewer.openArtifact(item));
    this.canvas = new CanvasView(() => this._lastGraphPlan);
    this._lastGraphPlan = null;

    this.dialogs = new DialogManager({
      store: this.store,
      api: this.api,
      markdown: this.markdown,
      viewer: this.viewer,
      actions: {
        load: () => this.load(),
        leaveEditor: () => this.panel.leaveEditor(),
        deleteNode: (node, expectedDeleted) => this.deleteNode(node, expectedDeleted),
        removeGlobalArtifact: item => this.removeGlobalArtifact(item),
        changeComment: (item, action, body) => this.changeComment(item, action, body),
        jumpToNode: nodeId => this.jumpToNode(nodeId),
        openGlobalView: () => this.setView("global"),
        onNodeSaved: (id, modeType, resetFilter) => {
          if (resetFilter) {
            this.store.filter = "all";
            $("#filter").value = $("#filter").dataset.last = "all";
            this.canvas.resetViewport();
          }
          if (modeType === "requirement") {
            this.setView("pool");
          } else {
            this._pendingDeepLink = id;
          }
          this.choose(id);
          this.store.collapsed = this.phone.matches && modeType !== "edit";
          this.store.invalidateCache();
        },
        onRejected: () => {
          this.canvas.resetViewport();
          this.store.invalidateCache();
        },
      },
    });

    this.globalView = new GlobalInfoView({
      store: this.store,
      viewer: this.viewer,
      actions: {
        openGlobalAdd: () => this.dialogs.openGlobalAdd(),
        openGlobalEdit: item => this.dialogs.openGlobalEdit(item),
        openGlobalSync: item => this.dialogs.openGlobalSync(item),
        openGlobalStale: item => this.dialogs.openGlobalStale(item),
        openGlobalHistory: item => this.dialogs.openGlobalHistory(item),
        removeGlobal: item => this.dialogs.openRemoveGlobal(item),
        jumpToNode: nodeId => this.jumpToNode(nodeId),
      },
    });

    this.panel = new NodePanelView({
      store: this.store,
      markdown: this.markdown,
      viewer: this.viewer,
      textEditor: this.textEditor,
      actions: {
        load: () => this.load(),
        changeComment: (item, action, body) => this.changeComment(item, action, body),
        toggleBind: (node, bind) => this.toggleBind(node, bind),
        reopenNode: node => this.reopenNode(node),
        openReject: node => this.dialogs.openReject(node),
        openDeleteComment: item => this.dialogs.openDeleteComment(item),
        openNodeReader: node =>
          this.viewer.openMarkdownDocument({
            title: node.title,
            subtitle: node.id + (KIND_LABELS[node.kind] ? " · " + KIND_LABELS[node.kind] : ""),
            badge: KIND_LABELS[node.kind] || "节点",
            markdown: node.body,
            onEdit: () => this.dialogs.openNode({ type: "edit", node }),
          }),
      },
    });

    this.poolView = new PoolView({
      store: this.store,
      panel: this.panel,
      actions: {
        render: () => this.render(),
        selectNode: id => {
          if (this.store.saving || !this.panel.leaveEditor()) return;
          this.choose(id);
          this.store.collapsed = false;
          this.render();
        },
        jumpToNode: (id, opts) => this.jumpToNode(id, opts),
        toggleHideDone: flag => {
          if (this.store.saving || !this.panel.leaveEditor()) return;
          this.store.setHideDone(flag);
          this.canvas.resetViewport();
          this.render();
        },
      },
    });

    this._bindGlobalEvents();
    this._syncViewDom();
  }

  _syncViewDom() {
    const view = this.store.activeView;
    const isGlobal = view === "global";
    const isPool = view === "pool";
    const isGraph = view === "graph";
    $("#viewGraphBtn").setAttribute("aria-pressed", String(isGraph));
    $("#viewPoolBtn").setAttribute("aria-pressed", String(isPool));
    $("#viewGlobalBtn").setAttribute("aria-pressed", String(isGlobal));
    this.graphViewEl.hidden = isGlobal;
    this.canvasPaneEl.hidden = !isGraph;
    this.poolPaneEl.hidden = !isPool;
    this.globalViewEl.hidden = !isGlobal;
    $("#filter").hidden = !isGraph;
  }

  setView(view) {
    if (this.store.saving || !this.panel.leaveEditor()) return;
    if (!this.store.setActiveView(view)) return;
    this._syncViewDom();
    if (view === "global") {
      history.replaceState(null, "", "#global");
      this.globalView.render();
    } else if (view === "pool") {
      history.replaceState(null, "", "#pool");
      this.render();
    } else {
      history.replaceState(null, "", this.store.selectedId ? "#" + this.store.selectedId : "#");
      this.canvas.resetViewport();
      this.render();
    }
  }

  jumpToNode(nodeId, { scrollToPending = false } = {}) {
    if (!nodeId || !this.store.task) return;
    if (this.store.saving || !this.panel.leaveEditor()) return;
    const groups = this.store.getGroups();
    const revealed = this.store.revealNode(nodeId, groups);
    if (!revealed) return;
    if (revealed.filterReset) {
      $("#filter").value = $("#filter").dataset.last = "all";
    }
    this._syncViewDom();
    this.store.collapsed = false;
    this.choose(nodeId);
    if (scrollToPending) this.store.resolvedTab = false;
    history.replaceState(null, "", "#" + nodeId);
    this.canvas.resetViewport();
    this.render();
    if (scrollToPending) {
      const hot = $("#threads .pendingThread");
      if (hot) hot.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  choose(id) {
    if (!this.store.selectNode(id, this.composerField.value)) return;
    if (id && this.store.activeView !== "global") history.replaceState(null, "", "#" + id);
    this.composerField.value = this.store.getDraft(id);
    $("#error").textContent = "";
    $("#stream").scrollTop = 0;
    $(".detail").scrollTop = 0;
    this.panel.syncComposer();
  }

  async load() {
    if (this.store.loading) return this.store.loading;
    this.store.loading = (async () => {
      let raw;
      let next = null;
      try {
        raw = await this.api.fetchTask();
        if (raw !== this.store.previousRaw) {
          next = JSON.parse(raw);
        }
      } catch {
        $("#live").textContent = "重新连接中";
        $("#live").className = "";
        return;
      }
      $("#live").textContent = "本地在线";
      $("#live").className = "on";
      if (!next) return;
      this.api.setToken(next.token);
      if (this.store.isEditing || this.store.saving || this.dialogs.isBlocking() || this.textEditor.isOpen()) {
        if (this.store.task) this.store.task.token = next.token;
        return;
      }
      const renderErrorMsg = "界面渲染失败，下一次刷新将自动重试。";
      this.store.setTask(next);
      try {
        this.render();
        this.store.commitSnapshot(raw);
        if ($("#error").textContent === renderErrorMsg) $("#error").textContent = "";
      } catch (err) {
        this.store.invalidateCache();
        $("#error").textContent = renderErrorMsg;
        console.error(err);
      }
    })();
    await this.store.loading;
    this.store.loading = null;
  }

  async changeComment(item, action, body) {
    if (this.store.saving) return;
    this.store.setSaving(true);
    $("#error").textContent = "";
    const node = this.store.selectedId;
    try {
      await this.api.post(
        "/api/comments" + (action ? "/" + action : ""),
        item ? { id: item.id, revision: item.revision, body } : { node, body }
      );
      if (action === "edit") {
        this.panel.closeActiveEditor();
        if (body.trim() !== item.body) this.store.resolvedTab = false;
      }
      if (!item) {
        if (this.composerField.value === body) this.composerField.value = "";
        this.store.clearDraft(node);
        this.store.resolvedTab = false;
      }
      this.store.invalidateCache();
      await this.store.loading;
    } catch (error) {
      $("#error").textContent = "未确认保存。" + error.message;
      if (this.store.isEditing) $("#error").textContent += " 请先复制修改内容，再取消编辑以读取最新版。";
      return;
    } finally {
      this.store.setSaving(false);
    }
    await this.load();
    if (!item) $("#stream").scrollTop = $("#stream").scrollHeight;
  }

  async mutateNode(url, payload, errPrefix = "操作失败。") {
    if (this.store.saving) return null;
    this.store.setSaving(true);
    $("#error").textContent = "";
    try {
      const result = await this.api.post(url, payload);
      this.canvas.resetViewport();
      this.store.invalidateCache();
      await this.store.loading;
      return result;
    } catch (error) {
      $("#error").textContent = errPrefix + error.message;
      return null;
    } finally {
      this.store.setSaving(false);
    }
  }

  async removeGlobalArtifact(item) {
    const result = await this.mutateNode(
      "/api/artifacts/remove",
      { id: item.id, revision: item.revision },
      "移除失败。"
    );
    if (result) await this.load();
  }

  async deleteNode(node, expectedDeleted = null) {
    const payload = { id: node.id, revision: node.revision };
    if (Array.isArray(expectedDeleted) && expectedDeleted.length) {
      payload.expected_deleted = expectedDeleted;
    }
    const result = await this.mutateNode("/api/nodes/delete", payload, "未确认删除。");
    if (!result) {
      this.store.invalidateCache();
      await this.load();
      return;
    }
    for (const id of result.deleted || [node.id]) this.store.clearDraft(id);
    if ((result.deleted || [node.id]).includes(this.store.selectedId)) this.choose("");
    await this.load();
  }

  async toggleBind(node, bind) {
    const result = await this.mutateNode(
      bind ? "/api/nodes/bind" : "/api/nodes/unbind",
      { id: node.id, revision: node.revision },
      bind ? "纳入任务失败。" : "移出任务失败。"
    );
    if (result) {
      this._pendingDeepLink = result.id || node.id;
      await this.load();
    }
  }

  async reopenNode(node) {
    const result = await this.mutateNode(
      "/api/nodes/update",
      { id: node.id, revision: node.revision, status: "todo" },
      "重新打开失败。"
    );
    if (result) await this.load();
  }

  render() {
    const task = this.store.task;
    if (!task) return;
    const groups = this.store.getGroups();
    let preferredId = "";
    if (this._pendingDeepLink) {
      const deepId = this._pendingDeepLink;
      this._pendingDeepLink = "";
      const revealed = this.store.revealNode(deepId, groups);
      if (revealed) {
        preferredId = revealed.targetId;
        if (revealed.filterReset) {
          $("#filter").value = $("#filter").dataset.last = "all";
        }
        this._syncViewDom();
        this.canvas.resetViewport();
      }
    }
    const progress = this.store.getBoundProgress(groups);

    $("#newReq").disabled = false;
    const totalGlobal = (task.artifacts || []).length;
    const staleGlobal = this.store.getStaleGlobalCount();
    $("#globalCount").textContent = totalGlobal || "";
    $("#globalStaleBadge").hidden = staleGlobal === 0;
    $("#globalStaleBadge").textContent = staleGlobal ? staleGlobal + " 待更新" : "";

    this.poolView.renderPendingMenu(groups);
    this.dialogs.renderArtifacts();
    this.dialogs.renderHistory();
    this.globalView.render();

    $("#title").textContent = task.title;
    $("#goal").textContent = task.goal;
    $("#fraction").textContent = progress.done + " / " + progress.total + " 完成";
    $("#bar").max = progress.total || 1;
    $("#bar").value = progress.done;

    const graphPlan = this.store.getGraphPlan(groups);
    const poolVisible = this.store.getPoolVisibleNodes(groups);
    const viewNodes = this.store.activeView === "pool" ? poolVisible : graphPlan.visibleNodes;
    const viewFilter = this.store.activeView === "pool" ? "all" : this.store.filter;
    const current = this.store.resolveCurrentNode(viewNodes, viewFilter, preferredId);
    this.choose(current?.id || "");
    if (preferredId && current?.id === preferredId && this.store.activeView !== "global") {
      history.replaceState(null, "", "#" + current.id);
    }
    this.panelEl.hidden = !current || this.store.collapsed;
    $("#reveal").hidden = !current || !this.store.collapsed;

    this.poolView.renderPool(groups);

    // Canvas top bar: drill-down breadcrumb + semantic folding toggles
    const focusBar = $("#focusBar");
    if (this.store.activeView === "graph" && graphPlan.focusMode && graphPlan.focusedNode) {
      focusBar.hidden = false;
      $("#focusCrumb").textContent = `${task.title} / ${graphPlan.focusedNode.id} ${graphPlan.focusedNode.title}`;
    } else {
      focusBar.hidden = true;
    }

    const toggleDoneBtn = $("#toggleDoneBtn");
    if (this.store.activeView === "graph" && !graphPlan.focusMode && this.store.filter === "all" && graphPlan.allDoneGroups.length) {
      const doneWarnIds = graphPlan.allDoneGroups
        .filter(g => this.store.getGroupDeliveryFlags(g).hasUnfinishedBranches)
        .map(g => g[0].id);
      const warnText = doneWarnIds.length ? ` · ${doneWarnIds.length} 组含未完成分支` : "";
      toggleDoneBtn.hidden = false;
      toggleDoneBtn.setAttribute("aria-pressed", String(this.store.hideDone));
      toggleDoneBtn.textContent = (this.store.hideDone ? "✓ " : "") + `收起已完成（${graphPlan.allDoneGroups.length} 组${warnText}）`;
      toggleDoneBtn.title = doneWarnIds.length
        ? `已完成需求中仍有未完成分支：${doneWarnIds.join(", ")}`
        : "切换收起或展开已完成交付";
    } else {
      toggleDoneBtn.hidden = true;
    }

    const toggleRejBtn = $("#toggleRejectedBranchBtn");
    if (this.store.activeView === "graph" && this.store.filter === "all" && graphPlan.rejectedBranchCount) {
      toggleRejBtn.hidden = false;
      toggleRejBtn.setAttribute("aria-pressed", String(this.store.hideRejectedBranches));
      toggleRejBtn.textContent = this.store.hideRejectedBranches
        ? `✓ 折叠已终止分支（${graphPlan.rejectedBranchCount}）`
        : `折叠已终止分支（${graphPlan.rejectedBranchCount}）`;
    } else {
      toggleRejBtn.hidden = true;
    }

    const list = $("#nodes");
    const cards = graphPlan.visibleNodes.map(node => {
      const meta = graphPlan.foldMeta.get(node.id) || {};
      return this.panel.createNodeCard(
        node,
        this.store.matchesFilter(node),
        true,
        id => {
          if (this.store.saving || !this.panel.leaveEditor()) return;
          this.choose(id);
          this.store.collapsed = false;
          this.render();
          $("#nodes [aria-pressed=true]")?.focus({ preventScroll: true });
        },
        {
          ...meta,
          onToggleFold: id => {
            if (this.store.saving || !this.panel.leaveEditor()) return;
            this.store.toggleNodeCollapse(id);
            this.canvas.resetViewport();
            this.render();
          },
          onFocus: id => {
            if (this.store.saving || !this.panel.leaveEditor()) return;
            this.store.focusNode(id);
            this.choose(id);
            this.canvas.resetViewport();
            this.render();
          },
          onExpandSources: sourceIds => {
            if (this.store.saving || !this.panel.leaveEditor()) return;
            for (const sid of sourceIds) this.store.collapsedNodes.delete(sid);
            this.canvas.resetViewport();
            this.render();
          },
          onExpandExternal: (extId, anchorNodeId) => {
            if (this.store.saving || !this.panel.leaveEditor()) return;
            const res = this.store.expandExternalSource(extId, groups, anchorNodeId);
            if (res.filterReset) {
              $("#filter").value = $("#filter").dataset.last = "all";
            }
            if (res.navigatedToPool) {
              this._syncViewDom();
              this.store.collapsed = false;
              this.choose(res.targetId);
              if (res.targetId) history.replaceState(null, "", "#" + res.targetId);
            }
            this.canvas.resetViewport();
            this.render();
          },
        }
      );
    });
    if (!graphPlan.focusMode && this.store.filter === "all" && graphPlan.foldedDoneGroups.length) {
      cards.push(this.poolView.createDoneAnchorPill(graphPlan.foldedDoneGroups));
    }
    list.replaceChildren(...cards);
    if (!cards.length) {
      const { poolOpen } = this.store.classifyGroups(groups);
      const hintText =
        this.store.filter !== "all"
          ? "当前任务图中没有符合筛选条件的节点"
          : poolOpen.length
          ? `当前任务暂无已纳入节点，「需求池」中有 ${poolOpen.length} 组待讨论需求。`
          : "点击顶部「新建需求」开始。";
      const hint = el("div", "", hintText);
      hint.id = "noMatch";
      if (this.store.filter === "all" && poolOpen.length) {
        const goPool = el("button", "stageBtn bindBtn", `去需求池查看（${poolOpen.length}）`);
        goPool.type = "button";
        goPool.style.marginLeft = "10px";
        goPool.onclick = () => this.setView("pool");
        hint.append(goPool);
      }
      list.append(hint);
    }
    this._lastGraphPlan = { ...graphPlan, selectedId: current?.id || "" };
    if (this.store.activeView === "graph") {
      this.canvas.layout(this._lastGraphPlan);
    }
    if (!current) return;
    const rootId = current.requirement_id || current.id;
    this.panel.render(current, groups.get(rootId) || [current]);
  }

  _bindGlobalEvents() {
    $("#viewGraphBtn").onclick = () => this.setView("graph");
    $("#viewPoolBtn").onclick = () => this.setView("pool");
    $("#viewGlobalBtn").onclick = () => this.setView("global");
    $("#toggleDoneBtn").onclick = () => {
      if (this.store.saving || !this.panel.leaveEditor()) return;
      this.store.setHideDone(!this.store.hideDone);
      this.canvas.resetViewport();
      this.render();
    };
    $("#toggleRejectedBranchBtn").onclick = () => {
      if (this.store.saving || !this.panel.leaveEditor()) return;
      this.store.toggleHideRejectedBranches();
      this.canvas.resetViewport();
      this.render();
    };
    $("#exitFocusBtn").onclick = () => {
      if (this.store.saving || !this.panel.leaveEditor()) return;
      this.store.exitFocus();
      this.canvas.resetViewport();
      this.render();
    };

    $("#filter").onchange = e => {
      if (!this.store.task || this.store.saving || !this.panel.leaveEditor()) {
        e.target.value = e.target.dataset.last || "all";
        return;
      }
      e.target.dataset.last = e.target.value;
      this.store.filter = e.target.value;
      const active = this.store.getSelectedNode();
      if (active && !this.store.matchesFilter(active)) this.choose("");
      this.canvas.resetViewport();
      this.render();
    };

    $("#collapse").onclick = () => {
      if (!this.store.saving && this.panel.leaveEditor()) {
        this.store.collapsed = true;
        this.render();
      }
    };
    $("#reveal").onclick = () => {
      this.store.collapsed = false;
      this.render();
    };

    for (const button of [$("#openTab"), $("#resolvedTab")]) {
      button.onclick = () => {
        if (this.store.saving || !this.panel.leaveEditor()) return;
        this.store.resolvedTab = button === $("#resolvedTab");
        this.render();
        $("#stream").scrollTop = 0;
      };
    }

    this.composerField.oninput = () => this.panel.syncComposer();
    shortcuts(this.composerField, $("#composer"));
    $("#expandComposer").onclick = () => {
      if (this.store.saving || this.store.isEditing || !this.store.selectedId) return;
      this.textEditor.open({
        title: "发表评论 · " + this.store.selectedId,
        value: this.composerField.value,
        placeholder: "写下你的评论（支持 Markdown 语法）…",
        maxLength: 8000,
        submitLabel: "发送评论",
        onApply: val => {
          this.composerField.value = val;
          this.panel.syncComposer();
          this.composerField.focus();
        },
        onSubmit: val => {
          this.composerField.value = val;
          this.panel.syncComposer();
          if (!this.store.saving && !this.store.isEditing && val.trim()) this.changeComment(null, "", val);
        },
      });
    };

    $("#composer").onsubmit = e => {
      e.preventDefault();
      if (!this.store.saving && !this.store.isEditing && this.composerField.value.trim()) {
        this.changeComment(null, "", this.composerField.value);
      }
    };
  }

  start() {
    this.load();
    setInterval(() => this.load(), 2500);
  }
}

const app = new InkloopApp();
app.start();
