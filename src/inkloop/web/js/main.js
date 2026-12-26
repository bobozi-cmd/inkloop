import { ApiClient } from "./api.js";
import { CanvasView } from "./canvas.js";
import { DialogManager } from "./dialogs.js";
import { GlobalInfoView } from "./global-view.js";
import { MarkdownRenderer } from "./markdown.js";
import { $, KIND_LABELS, NodePanelView, el, shortcuts } from "./panel.js";
import { TaskStore } from "./store.js";
import { FileViewerDialog, TextEditorDialog } from "./viewer.js";

export class InkloopApp {
  constructor() {
    this.phone = matchMedia("(max-width:620px)");
    this.graphViewEl = $("#graphView");
    this.globalViewEl = $("#globalView");
    this.panelEl = $("#panel");
    this.composerField = $("#composer textarea");

    const hash = location.hash.slice(1);
    const initialView = hash === "global" ? "global" : "graph";
    const initialId = hash && hash !== "global" ? hash : "";
    this.api = new ApiClient();
    this.store = new TaskStore({
      selectedId: initialId,
      collapsed: this.phone.matches && !initialId,
    });
    this.store.activeView = initialView;
    this.markdown = new MarkdownRenderer();
    this.viewer = new FileViewerDialog(this.store, this.api, this.markdown);
    this.textEditor = new TextEditorDialog(this.store, this.markdown, item => this.viewer.openArtifact(item));
    this.canvas = new CanvasView(() => this.store.task);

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
          this.setView("graph");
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

    this._bindGlobalEvents();
    this._syncViewDom();
  }

  _syncViewDom() {
    const isGlobal = this.store.activeView === "global";
    $("#viewGraphBtn").setAttribute("aria-pressed", String(!isGlobal));
    $("#viewGlobalBtn").setAttribute("aria-pressed", String(isGlobal));
    this.graphViewEl.hidden = isGlobal;
    this.globalViewEl.hidden = !isGlobal;
    $("#filter").hidden = isGlobal;
  }

  setView(view) {
    if (this.store.saving || !this.panel.leaveEditor()) return;
    if (!this.store.setActiveView(view)) return;
    this._syncViewDom();
    if (view === "global") {
      history.replaceState(null, "", "#global");
      this.globalView.render();
    } else {
      if (this.store.selectedId) history.replaceState(null, "", "#" + this.store.selectedId);
      this.render();
    }
  }

  jumpToNode(nodeId) {
    if (!nodeId || !this.store.task) return;
    const exists = this.store.getNode(nodeId);
    if (!exists) return;
    if (this.store.filter !== "all" && !this.store.matchesFilter(exists)) {
      this.store.filter = "all";
      $("#filter").value = $("#filter").dataset.last = "all";
    }
    this.store.setActiveView("graph");
    this._syncViewDom();
    this.store.collapsed = false;
    this.choose(nodeId);
    history.replaceState(null, "", "#" + nodeId);
    this.canvas.resetViewport();
    this.render();
  }

  choose(id) {
    if (!this.store.selectNode(id, this.composerField.value)) return;
    if (id && this.store.activeView === "graph") history.replaceState(null, "", "#" + id);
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
    if (result) await this.load();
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
    const progress = this.store.getBoundProgress(groups);

    $("#newReq").disabled = false;
    const totalGlobal = (task.artifacts || []).length;
    const staleGlobal = this.store.getStaleGlobalCount();
    $("#globalCount").textContent = totalGlobal || "";
    $("#globalStaleBadge").hidden = staleGlobal === 0;
    $("#globalStaleBadge").textContent = staleGlobal ? staleGlobal + " 待更新" : "";

    this.dialogs.renderArtifacts();
    this.dialogs.renderHistory();
    this.globalView.render();

    $("#title").textContent = task.title;
    $("#goal").textContent = task.goal;
    $("#fraction").textContent = progress.done + " / " + progress.total + " 完成";
    $("#bar").max = progress.total || 1;
    $("#bar").value = progress.done;

    const shown = this.store.getShownNodes(groups);
    const current = this.store.resolveCurrentNode(shown);
    this.choose(current?.id || "");
    this.panelEl.hidden = !current || this.store.collapsed;
    $("#reveal").hidden = !current || !this.store.collapsed;

    const list = $("#nodes");
    list.replaceChildren(
      ...shown.map(node =>
        this.panel.createNodeCard(
          node,
          this.store.matchesFilter(node),
          TaskStore.isGroupBound(groups.get(node.requirement_id || node.id)),
          id => {
            if (this.store.saving || !this.panel.leaveEditor()) return;
            this.choose(id);
            this.store.collapsed = false;
            this.render();
            $("#nodes [aria-pressed=true]").focus({ preventScroll: true });
          }
        )
      )
    );
    if (!current) {
      const hint = el("div", "", task.nodes.length ? "没有符合条件的节点" : "点击顶部「新建需求」开始。");
      hint.id = "noMatch";
      list.append(hint);
    }
    if (this.store.activeView === "graph") {
      this.canvas.layout(task);
    }
    if (!current) return;
    const rootId = current.requirement_id || current.id;
    this.panel.render(current, groups.get(rootId) || [current]);
  }

  _bindGlobalEvents() {
    $("#viewGraphBtn").onclick = () => this.setView("graph");
    $("#viewGlobalBtn").onclick = () => this.setView("global");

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
