import { ApiClient } from "./api.js";
import { CanvasView } from "./canvas.js";
import { DialogManager } from "./dialogs.js";
import { GlobalInfoView } from "./global-view.js";
import { MarkdownRenderer } from "./markdown.js";
import { $, KIND_LABELS, NodePanelView, el, icon, shortcuts } from "./panel.js";
import { PoolView } from "./pool-view.js";
import { TaskStore, parseLocationState } from "./store.js";
import { FileViewerDialog, TextEditorDialog } from "./viewer.js";

function buildAppUrl(projectId, hash = "") {
  const qs = projectId ? "?project=" + encodeURIComponent(projectId) : "";
  const cleanHash = hash ? (hash.startsWith("#") ? hash : "#" + hash) : "";
  return "/" + qs + cleanHash;
}

export class InkloopApp {
  constructor() {
    this.phone = matchMedia("(max-width:620px)");
    this.graphViewEl = $("#graphView");
    this.canvasPaneEl = $(".canvas");
    this.poolPaneEl = $("#poolPane");
    this.globalViewEl = $("#globalView");
    this.panelEl = $("#panel");
    this.composerField = $("#composer textarea");
    this.projectSwitchWrap = $("#projectSwitchWrap");
    this.projectSwitchBtn = $("#projectSwitchBtn");
    this.projectSwitchLabel = $("#projectSwitchLabel");
    this.projectSwitchChev = $("#projectSwitchChev");
    this.registryWarnBtn = $("#registryWarnBtn");
    this.projectMenu = $("#projectMenu");
    this.projectAlert = $("#projectAlert");
    this.projectAlertText = $("#projectAlertText");
    this.projectAlertSwitch = $("#projectAlertSwitch");

    const initial = parseLocationState(location.search, location.hash);
    const { projectId: initialProjectId, view: initialView, selectedId: initialId } = initial;
    this._invalidProjectLink = Boolean(initial.invalidProjectLink);
    this._pendingDeepLink = initial.invalidProjectLink ? "" : initialId;
    this._projectEpoch = 0;
    this._loadAbort = null;
    this._projectMenuOpen = false;
    this._projectSearch = "";
    this._projectsRefreshTimer = 0;
    this._composerOwner = { projectId: "", dbId: "", nodeId: "" };

    this.api = new ApiClient();
    if (initialProjectId) this.api.setProjectId(initialProjectId);
    this.store = new TaskStore({
      projectId: initialProjectId,
      selectedId: initial.invalidProjectLink ? "" : initialId,
      collapsed: this.phone.matches && !initialId,
    });
    if (initial.invalidProjectLink) {
      this.store.projectError = initial.invalidReason;
    }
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
        deleteNode: (node, expectedDeleted, projectId, dbId) => this.deleteNode(node, expectedDeleted, projectId, dbId),
        removeGlobalArtifact: (item, projectId, dbId) => this.removeGlobalArtifact(item, projectId, dbId),
        changeComment: (item, action, body, projectId, dbId) => this.changeComment(item, action, body, projectId, dbId),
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
        openGlobalAdd: projectId => this.dialogs.openGlobalAdd(projectId),
        openGlobalEdit: (item, projectId) => this.dialogs.openGlobalEdit(item, projectId),
        openGlobalSync: (item, projectId) => this.dialogs.openGlobalSync(item, projectId),
        openGlobalStale: (item, projectId) => this.dialogs.openGlobalStale(item, projectId),
        openGlobalHistory: item => this.dialogs.openGlobalHistory(item),
        removeGlobal: (item, projectId) => this.dialogs.openRemoveGlobal(item, projectId),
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
        changeComment: (item, action, body, projectId, dbId) => this.changeComment(item, action, body, projectId, dbId),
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

  _replaceUrl(hash = "") {
    if (this._invalidProjectLink) return;
    history.replaceState(null, "", buildAppUrl(this.store.projectId, hash));
  }

  _syncDocumentTitle(statusLabel = "") {
    if (this.store.task && this.store.isProjectReady()) {
      const projName = this.store.task.project?.display_name || "";
      document.title = projName ? `${projName} · ${this.store.task.title} — Inkloop` : `${this.store.task.title} — Inkloop`;
      return;
    }
    const info = this._currentProjectInfo();
    const projName = info?.display_name || "";
    const label = statusLabel || (this.store.projectError ? "项目不可用" : "正在加载…");
    document.title = projName ? `${projName} · ${label} — Inkloop` : `${label} — Inkloop`;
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
      this._replaceUrl("global");
      this.globalView.render();
    } else if (view === "pool") {
      this._replaceUrl("pool");
      this.render();
    } else {
      this._replaceUrl(this.store.selectedId || "");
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
    this._replaceUrl(nodeId);
    this.canvas.resetViewport();
    this.render();
    if (scrollToPending) {
      const hot = $("#threads .pendingThread");
      if (hot) hot.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  _clearComposerOwner() {
    this._composerOwner = { projectId: "", dbId: "", nodeId: "" };
  }

  _resetComposerOwner(nodeId = this.store.selectedId) {
    if (!this.composerField.value) {
      this._clearComposerOwner();
      return;
    }
    this._composerOwner = {
      projectId: this.store.loadedProjectId || this.store.projectId || "",
      dbId: this.store.loadedDbId || "",
      nodeId: nodeId || "",
    };
  }

  choose(id) {
    const prevDbId = this._composerOwner.dbId || this.store.loadedDbId;
    if (!this.store.selectNode(id, this.composerField.value, prevDbId)) return;
    if (id && this.store.activeView !== "global") this._replaceUrl(id);
    this.composerField.value = this.store.getDraft(
      id,
      this.store.loadedProjectId || this.store.projectId,
      this.store.loadedDbId
    );
    this._resetComposerOwner(id);
    $("#error").textContent = "";
    $("#stream").scrollTop = 0;
    $(".detail").scrollTop = 0;
    this.panel.syncComposer();
  }

  setProjectMenuOpen(open) {
    const canOpen = this._canOpenProjectMenu();
    this._projectMenuOpen = Boolean(open && canOpen);
    this.projectSwitchBtn.setAttribute("aria-expanded", String(this._projectMenuOpen));
    this.projectMenu.hidden = !this._projectMenuOpen;
    if (this._projectMenuOpen) {
      this.poolView.setMenuOpen(false);
      this._projectSearch = "";
      this._renderProjectMenu();
      this.refreshProjects();
    }
  }

  _canOpenProjectMenu() {
    const items = this.store.projects || [];
    if (items.length > 1) return true;
    if ((this.store.projectError || this.store.registryError) && items.length >= 1) return true;
    return false;
  }

  _currentProjectInfo() {
    if (this._invalidProjectLink) return null;
    const currentId = this.store.projectId || this.store.task?.project?.id || this.store.defaultProjectId || "";
    const fromList = (this.store.projects || []).find(p => p.id === currentId);
    if (fromList) return fromList;
    if (this.store.task?.project) return this.store.task.project;
    if (currentId) {
      return { id: currentId, display_name: currentId, path: "", short_path: "" };
    }
    return null;
  }

  _renderProjectSwitcher() {
    const info = this._currentProjectInfo();
    const canOpen = this._canOpenProjectMenu();
    if (!info && !canOpen) {
      this.projectSwitchWrap.hidden = true;
      return;
    }
    this.projectSwitchWrap.hidden = false;
    this.projectSwitchLabel.textContent = info?.display_name || "选择项目";
    this.projectSwitchBtn.title = info?.path || info?.short_path || "切换项目";
    this.projectSwitchChev.hidden = !canOpen;
    this.projectSwitchBtn.classList.toggle("staticOnly", !canOpen);
    this.projectSwitchBtn.classList.toggle("isError", Boolean(this.store.projectError));
    this.projectSwitchBtn.disabled = !canOpen && !this.store.projectError;
    if (this.registryWarnBtn) {
      const regErr = this.store.registryError || "";
      this.registryWarnBtn.hidden = !regErr;
      this.registryWarnBtn.title = regErr ? `${regErr}（不影响当前项目读写）` : "";
    }

    const helpLead = $("#helpLead");
    if (helpLead) {
      helpLead.textContent = info?.short_path
        ? `当前项目：${info.short_path}。在项目目录运行命令，评论保存在本机，AI 需主动读取任务。`
        : "在项目目录运行。评论保存在本机，AI 需主动读取任务。";
    }

    if (this._projectMenuOpen) {
      if (!canOpen) this.setProjectMenuOpen(false);
      else this._renderProjectMenu();
    }
  }

  _renderProjectMenu() {
    const items = this.store.projects || [];
    const currentId = this.store.projectId || this.store.task?.project?.id || "";
    const query = this._projectSearch.trim().toLowerCase();
    const filtered = query
      ? items.filter(p =>
          [p.display_name, p.name, p.alias, p.task_title, p.short_path, p.path]
            .filter(Boolean)
            .some(v => String(v).toLowerCase().includes(query))
        )
      : items;

    const head = el("div", "projectMenuHead", `切换项目（${items.length}）`);
    const regWarn = this.store.registryError
      ? (() => {
          const box = el("div", "projectRegistryWarn");
          box.setAttribute("role", "status");
          box.append(icon("alert"), el("span", "", `登记册损坏（不影响当前项目读写）：${this.store.registryError}`));
          return box;
        })()
      : null;
    const list = el("div", "projectMenuList");
    if (!filtered.length) {
      list.append(el("div", "projectMenuEmpty", query ? "没有匹配的项目" : "暂无可切换项目"));
    } else {
      for (const item of filtered) {
        const isActive = item.id === currentId;
        if (item.available) {
          const link = el("a", "projectItem" + (isActive ? " active" : ""));
          link.href = buildAppUrl(item.id);
          link.title = item.path || item.short_path || item.display_name;
          const top = el("div", "projectItemTop");
          if (isActive) {
            const chk = icon("check");
            chk.classList.add("projectItemCheck");
            top.append(chk);
          }
          top.append(el("span", "projectItemName", item.display_name));
          if (item.disambiguated) {
            top.append(el("span", "projectDisambig", "同名已区分"));
          }
          const subText = [item.task_title, item.short_path].filter(Boolean).join(" · ");
          link.append(top, el("span", "projectItemSub", subText));
          link.onclick = e => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) {
              this.setProjectMenuOpen(false);
              return;
            }
            e.preventDefault();
            this.switchProject(item.id);
          };
          list.append(link);
        } else {
          const row = el("div", "projectItem unavailable");
          row.setAttribute("aria-disabled", "true");
          row.title = item.path || item.short_path || item.display_name;
          const top = el("div", "projectItemTop");
          top.append(el("span", "projectItemName", item.display_name));
          const subText = [item.error || "项目不可用", item.short_path].filter(Boolean).join(" · ");
          row.append(top, el("span", "projectItemSub", subText));
          list.append(row);
        }
      }
    }

    const existingSearch = this.projectMenu.querySelector(".projectSearchInput");
    if (items.length > 5 && existingSearch) {
      if (existingSearch.value !== this._projectSearch) {
        existingSearch.value = this._projectSearch;
      }
      const oldHead = this.projectMenu.querySelector(".projectMenuHead");
      if (oldHead) oldHead.replaceWith(head);
      const oldWarn = this.projectMenu.querySelector(".projectRegistryWarn");
      if (regWarn) {
        if (oldWarn) oldWarn.replaceWith(regWarn);
        else head.after(regWarn);
      } else if (oldWarn) {
        oldWarn.remove();
      }
      const oldList = this.projectMenu.querySelector(".projectMenuList");
      if (oldList) oldList.replaceWith(list);
      else this.projectMenu.append(list);
      return;
    }

    const parts = [head];
    if (regWarn) parts.push(regWarn);
    if (items.length > 5) {
      const searchWrap = el("div", "projectSearchWrap");
      const input = el("input", "projectSearchInput");
      input.type = "search";
      input.placeholder = "筛选项目…";
      input.setAttribute("aria-label", "筛选项目");
      input.value = this._projectSearch;
      input.oninput = e => {
        this._projectSearch = e.target.value;
        this._renderProjectMenu();
      };
      searchWrap.append(input);
      parts.push(searchWrap);
    }
    parts.push(list);
    this.projectMenu.replaceChildren(...parts);
  }

  _syncProjectAlert() {
    if (!this.store.projectError) {
      this.projectAlert.hidden = true;
      return;
    }
    this.projectAlert.hidden = false;
    this.projectAlertText.textContent = this.store.projectError;
    const hasAlt = (this.store.projects || []).some(p => p.available && p.id !== this.store.projectId);
    this.projectAlertSwitch.hidden = !hasAlt;
  }

  _clearProjectUi(loadingTitle = "正在切换项目…") {
    this._lastGraphPlan = null;
    $("#newReq").disabled = true;
    $("#globalCount").textContent = "";
    $("#globalStaleBadge").hidden = true;
    $("#globalStaleBadge").textContent = "";
    $("#title").textContent = loadingTitle;
    $("#goal").textContent = "";
    $("#fraction").textContent = "";
    $("#bar").max = 1;
    $("#bar").value = 0;
    $("#focusBar").hidden = true;
    $("#toggleDoneBtn").hidden = true;
    $("#toggleRejectedBranchBtn").hidden = true;
    $("#nodes").replaceChildren();
    $("#links").replaceChildren();
    this.panelEl.hidden = true;
    $("#reveal").hidden = true;
    this.poolView.clear();
    this.globalView.render();
    this.panel.syncComposer();
    this._syncDocumentTitle(loadingTitle);
  }

  _enterInvalidProjectLink(reason) {
    this._invalidProjectLink = true;
    this._projectEpoch++;
    if (this._loadAbort) {
      this._loadAbort.abort();
      this._loadAbort = null;
    }
    this.store.loading = null;
    this.textEditor.closeForProjectSwitch();
    this.panel.suspendActiveEditor();
    this.viewer.close();
    this.dialogs.closeAllForProjectSwitch({ preserveDrafts: true });
    this.store.switchProject("", {
      currentDraft: this.composerField.value,
      currentDraftDbId: this._composerOwner.dbId || this.store.loadedDbId,
      view: this.store.activeView,
    });
    this.composerField.value = "";
    this._composerOwner = { projectId: "", dbId: "", nodeId: "" };
    this.store.projectError = reason || "无效的项目链接，请从顶栏选择有效项目。";
    this.api.setProjectId(null);
    this.api.setDbId(null);
    this._clearProjectUi("无效的项目链接");
    this._renderProjectSwitcher();
    this._syncProjectAlert();
    this.refreshProjects();
  }

  switchProject(nextProjectId, { pushHistory = true, hash = "" } = {}) {
    const targetId = (nextProjectId || "").trim();
    if (!targetId || (!this._invalidProjectLink && targetId === this.store.projectId)) {
      this.setProjectMenuOpen(false);
      return true;
    }
    const allowSwitchFromUnavailable = Boolean(this.store.projectError);
    if (this.store.saving) return false;
    if (!allowSwitchFromUnavailable && (this.dialogs.isBlocking() || this.textEditor.isOpen() || !this.panel.leaveEditor())) {
      return false;
    }
    if (allowSwitchFromUnavailable) {
      this.textEditor.closeForProjectSwitch();
      this.panel.suspendActiveEditor();
    }
    this._invalidProjectLink = false;
    this.setProjectMenuOpen(false);
    this.poolView.setMenuOpen(false);
    this.textEditor.closeForProjectSwitch();
    this.viewer.close();
    this.dialogs.closeAllForProjectSwitch({ preserveDrafts: allowSwitchFromUnavailable });

    this._projectEpoch++;
    if (this._loadAbort) {
      this._loadAbort.abort();
      this._loadAbort = null;
    }
    this.store.loading = null;

    const cleanHash = (hash || "").replace(/^#/, "");
    const nextView = cleanHash === "global" ? "global" : cleanHash === "pool" ? "pool" : "graph";
    const nextSelected = cleanHash && cleanHash !== "global" && cleanHash !== "pool" ? cleanHash : "";
    this._pendingDeepLink = nextSelected;

    this.store.switchProject(targetId, {
      currentDraft: this.composerField.value,
      currentDraftDbId: this._composerOwner.dbId || this.store.loadedDbId,
      view: nextView,
      selectedId: nextSelected,
    });
    this.api.setProjectId(targetId);
    this.api.setDbId(null);

    $("#filter").value = $("#filter").dataset.last = "all";
    this.composerField.value = "";
    this._composerOwner = { projectId: targetId, dbId: "", nodeId: nextSelected };
    this.panel.syncComposer();
    $("#error").textContent = "";
    this.canvas.resetViewport();
    this._syncViewDom();
    this._clearProjectUi("正在切换项目…");
    this._syncProjectAlert();
    this._renderProjectSwitcher();
    this._syncDocumentTitle("正在切换项目…");

    if (pushHistory) {
      history.pushState({ projectId: targetId }, "", buildAppUrl(targetId, cleanHash));
    }
    this.load();
    return true;
  }

  async refreshProjects() {
    try {
      const data = await this.api.fetchProjects();
      if (data.token && !this.api.token) this.api.setToken(data.token);
      this.store.setProjects(data);
      this._renderProjectSwitcher();
      this._syncProjectAlert();
      if (this._invalidProjectLink) {
        $("#live").textContent = "本地在线";
        $("#live").className = "on";
      }
    } catch {
      // Non-fatal: task polling continues to drive online status.
    }
  }

  async load() {
    if (this._invalidProjectLink) return;
    if (this.store.loading) return this.store.loading;
    const epoch = this._projectEpoch;
    const reqProjectId = this.store.projectId;
    const controller = new AbortController();
    this._loadAbort = controller;

    const promise = (async () => {
      let raw;
      let next = null;
      try {
        raw = await this.api.fetchTask({ projectId: reqProjectId || null, signal: controller.signal });
        if (epoch !== this._projectEpoch || reqProjectId !== this.store.projectId || this._invalidProjectLink) return;
        if (raw !== this.store.previousRaw) {
          next = JSON.parse(raw);
        }
      } catch (err) {
        if (
          err?.name === "AbortError" ||
          epoch !== this._projectEpoch ||
          reqProjectId !== this.store.projectId ||
          this._invalidProjectLink
        ) {
          return;
        }
        if (err?.status === 404 || (err?.status === 409 && err?.code === "sync_conflict")) {
          const isConflict = err?.status === 409 && err?.code === "sync_conflict";
          const statusTitle = isConflict ? "存在同步冲突" : "项目不可用";
          $("#live").textContent = "本地在线";
          $("#live").className = "on";
          if (this.store.selectedId && this.composerField.value) {
            this.store.saveDraft(
              this._composerOwner.nodeId || this.store.selectedId,
              this.composerField.value,
              this._composerOwner.projectId || this.store.projectId,
              this._composerOwner.dbId || this.store.loadedDbId
            );
          }
          this.composerField.value = "";
          this._composerOwner = { projectId: this.store.projectId, dbId: "", nodeId: this.store.selectedId };
          this.textEditor.suspendForProjectUnavailable();
          this.panel.suspendActiveEditor();
          this.store.projectError = err.message || (isConflict ? "检测到文本持久化层冲突，请解决冲突后刷新" : "该项目不存在或已不可用");
          this.store.task = null;
          this.store.loadedProjectId = "";
          this.store.loadedDbId = "";
          this.api.setDbId(null);
          this.store.previousRaw = null;
          this.viewer.close();
          this.dialogs.suspendForProjectUnavailable();
          this._clearProjectUi(statusTitle);
          this._renderProjectSwitcher();
          this._syncProjectAlert();
          this._syncDocumentTitle(statusTitle);
          this.refreshProjects();
          return;
        }
        $("#live").textContent = "重新连接中";
        $("#live").className = "";
        return;
      }
      if (epoch !== this._projectEpoch || reqProjectId !== this.store.projectId || this._invalidProjectLink) return;
      $("#live").textContent = "本地在线";
      $("#live").className = "on";
      if (this.store.projectError) {
        this.store.projectError = "";
        this._syncProjectAlert();
      }
      if (!next) return;
      this.api.setToken(next.token);
      if (next.project?.id && !this.store.projectId) {
        this.store.projectId = next.project.id;
        this.api.setProjectId(next.project.id);
        this._replaceUrl(location.hash.slice(1));
      }
      const recoveringFromEmpty = !this.store.task;
      const prevProjectId = this.store.loadedProjectId || this.store.projectId;
      const prevDbId = this.store.loadedDbId;
      const prevNodeId = this.store.selectedId;
      const nextDbId = next.project?.db_id || "";
      if (
        !recoveringFromEmpty &&
        (this.store.isEditing || this.store.saving || this.dialogs.isBlocking() || this.textEditor.isOpen())
      ) {
        if (this.store.task) this.store.task.token = next.token;
        this.panel.syncActiveEditorWithSnapshot(next);
        this.dialogs.syncWithIncomingSnapshot(next);
        if (nextDbId && prevDbId && nextDbId !== prevDbId) {
          $("#error").textContent = "目标项目的任务库已被替换，已保留当前草稿并拒绝写入新库，请先复制草稿再取消编辑。";
        }
        return;
      }
      if (this.composerField.value) {
        const compDbId = this._composerOwner.dbId || prevDbId;
        const compProjId = this._composerOwner.projectId || prevProjectId;
        const compNodeId = this._composerOwner.nodeId || prevNodeId;
        if (compDbId && nextDbId && compDbId !== nextDbId) {
          if (compNodeId) {
            this.store.saveDraft(compNodeId, this.composerField.value, compProjId, compDbId);
          }
          this.composerField.value = "";
          this._clearComposerOwner();
        }
      } else {
        this._clearComposerOwner();
      }
      const renderErrorMsg = "界面渲染失败，下一次刷新将自动重试。";
      this.store.setTask(next);
      this.api.setDbId(nextDbId || null);
      this.dialogs.syncProjectAvailability();
      this.textEditor.syncProjectAvailability();
      try {
        this.render();
        if (recoveringFromEmpty || (prevDbId && nextDbId && prevDbId !== nextDbId)) {
          const curId = this.store.selectedId;
          if (!this.composerField.value && curId) {
            const matched = this.store.getDraft(curId, this.store.loadedProjectId, this.store.loadedDbId);
            if (matched) {
              this.composerField.value = matched;
            }
          }
          this._resetComposerOwner(curId);
          this.panel.syncComposer();
        }
        this.store.commitSnapshot(raw);
        if ($("#error").textContent === renderErrorMsg) $("#error").textContent = "";
      } catch (err) {
        this.store.invalidateCache();
        $("#error").textContent = renderErrorMsg;
        console.error(err);
      }
    })();

    this.store.loading = promise;
    await promise;
    if (this.store.loading === promise) this.store.loading = null;
    if (this._loadAbort === controller) this._loadAbort = null;
  }

  async changeComment(
    item,
    action,
    body,
    expectedProjectId = this.store.loadedProjectId,
    expectedDbId = this.store.loadedDbId
  ) {
    if (this.store.saving) return;
    if (!this.store.isProjectReady(expectedProjectId)) {
      $("#error").textContent = "当前项目尚未就绪或已切换，已取消操作。";
      return;
    }
    this.store.setSaving(true);
    $("#error").textContent = "";
    const node = this.store.selectedId;
    const projectId = expectedProjectId || this.store.loadedProjectId;
    const dbId = expectedDbId || this.store.loadedDbId;
    try {
      await this.api.post(
        "/api/comments" + (action ? "/" + action : ""),
        item ? { id: item.id, revision: item.revision, body } : { node, body },
        "请稍后重试",
        { projectId, dbId }
      );
      if (action === "edit") {
        this.store.clearCommentEditDraft(item.id, projectId);
        this.panel.closeActiveEditor();
        if (body.trim() !== item.body) this.store.resolvedTab = false;
      }
      if (!item) {
        if (this.composerField.value === body) {
          this.composerField.value = "";
          this._resetComposerOwner(node);
        }
        this.store.clearDraft(node, projectId, dbId);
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

  async mutateNode(
    url,
    payload,
    errPrefix = "操作失败。",
    expectedProjectId = this.store.loadedProjectId,
    expectedDbId = this.store.loadedDbId
  ) {
    if (this.store.saving) return null;
    if (!this.store.isProjectReady(expectedProjectId)) {
      $("#error").textContent = errPrefix + "当前项目尚未就绪或已切换。";
      return null;
    }
    this.store.setSaving(true);
    $("#error").textContent = "";
    try {
      const result = await this.api.post(url, payload, "请稍后重试", {
        projectId: expectedProjectId,
        dbId: expectedDbId || this.store.loadedDbId,
      });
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

  async removeGlobalArtifact(
    item,
    expectedProjectId = this.store.loadedProjectId,
    expectedDbId = this.store.loadedDbId
  ) {
    const result = await this.mutateNode(
      "/api/artifacts/remove",
      { id: item.id, revision: item.revision },
      "移除失败。",
      expectedProjectId,
      expectedDbId
    );
    if (result) await this.load();
  }

  async deleteNode(
    node,
    expectedDeleted = null,
    expectedProjectId = this.store.loadedProjectId,
    expectedDbId = this.store.loadedDbId
  ) {
    const payload = { id: node.id, revision: node.revision };
    if (Array.isArray(expectedDeleted) && expectedDeleted.length) {
      payload.expected_deleted = expectedDeleted;
    }
    const projectId = expectedProjectId || this.store.loadedProjectId;
    const result = await this.mutateNode("/api/nodes/delete", payload, "未确认删除。", projectId, expectedDbId);
    if (!result) {
      this.store.invalidateCache();
      await this.load();
      return;
    }
    for (const id of result.deleted || [node.id]) this.store.clearDraft(id, projectId);
    if ((result.deleted || [node.id]).includes(this.store.selectedId)) this.choose("");
    await this.load();
  }

  async toggleBind(node, bind) {
    const projectId = this.store.loadedProjectId;
    const result = await this.mutateNode(
      bind ? "/api/nodes/bind" : "/api/nodes/unbind",
      { id: node.id, revision: node.revision },
      bind ? "纳入任务失败。" : "移出任务失败。",
      projectId
    );
    if (result) {
      this._pendingDeepLink = result.id || node.id;
      await this.load();
    }
  }

  async reopenNode(node) {
    const projectId = this.store.loadedProjectId;
    const result = await this.mutateNode(
      "/api/nodes/update",
      { id: node.id, revision: node.revision, status: "todo" },
      "重新打开失败。",
      projectId
    );
    if (result) await this.load();
  }

  render() {
    const task = this.store.task;
    if (!task) return;
    this._syncDocumentTitle();
    this._renderProjectSwitcher();
    this._syncProjectAlert();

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
      this._replaceUrl(current.id);
    }
    this.panelEl.hidden = !current || this.store.collapsed;
    $("#reveal").hidden = !current || !this.store.collapsed;

    this.poolView.renderPool(groups);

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
              if (res.targetId) this._replaceUrl(res.targetId);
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
    this.projectSwitchBtn.onclick = e => {
      e.stopPropagation();
      if (!this._canOpenProjectMenu()) return;
      this.setProjectMenuOpen(!this._projectMenuOpen);
    };
    if (this.registryWarnBtn) {
      this.registryWarnBtn.onclick = e => {
        e.stopPropagation();
        if (!this._canOpenProjectMenu()) return;
        this.setProjectMenuOpen(!this._projectMenuOpen);
      };
    }
    this.projectAlertSwitch.onclick = e => {
      e.stopPropagation();
      if (this._canOpenProjectMenu()) {
        this.setProjectMenuOpen(true);
      }
    };
    document.addEventListener("click", e => {
      if (this._projectMenuOpen && !e.target.closest("#projectSwitchWrap")) {
        this.setProjectMenuOpen(false);
      }
    });
    document.addEventListener("keydown", e => {
      if (e.key === "Escape" && this._projectMenuOpen) {
        this.setProjectMenuOpen(false);
      }
    });
    window.addEventListener("popstate", () => {
      const next = parseLocationState(location.search, location.hash);
      if (next.invalidProjectLink) {
        this._enterInvalidProjectLink(next.invalidReason);
        return;
      }
      if (next.projectId && (this._invalidProjectLink || next.projectId !== this.store.projectId)) {
        const ok = this.switchProject(next.projectId, { pushHistory: false, hash: location.hash });
        if (!ok) {
          history.pushState({ projectId: this.store.projectId }, "", buildAppUrl(this.store.projectId, this.store.selectedId));
        }
        return;
      }
      if (next.selectedId) {
        this.jumpToNode(next.selectedId);
      } else {
        this.setView(next.view);
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        this.refreshProjects();
        this.load();
      }
    });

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

    this.composerField.oninput = () => {
      if (this.composerField.value) {
        if (!this._composerOwner.dbId || !this._composerOwner.projectId || !this._composerOwner.nodeId) {
          this._resetComposerOwner();
        }
      } else {
        this._clearComposerOwner();
      }
      this.panel.syncComposer();
    };
    shortcuts(this.composerField, $("#composer"));
    $("#expandComposer").onclick = () => {
      if (!this.store.isProjectReady() || this.store.saving || this.store.isEditing || !this.store.selectedId) return;
      const hasText = Boolean(this.composerField.value);
      const ownerProjectId = (hasText && this._composerOwner.projectId) || this.store.loadedProjectId || this.store.projectId;
      const ownerDbId = (hasText && this._composerOwner.dbId) || this.store.loadedDbId || "";
      const ownerNodeId = (hasText && this._composerOwner.nodeId) || this.store.selectedId;
      this.textEditor.open({
        title: "发表评论 · " + ownerNodeId,
        value: this.composerField.value,
        placeholder: "写下你的评论（支持 Markdown 语法）…",
        maxLength: 8000,
        submitLabel: "发送评论",
        projectId: ownerProjectId,
        dbId: ownerDbId,
        nodeId: ownerNodeId,
        onSuspend: val => {
          const sameDb = !ownerDbId || !this.store.loadedDbId || ownerDbId === this.store.loadedDbId;
          if (sameDb && this.store.projectId === ownerProjectId && this.store.selectedId === ownerNodeId) {
            this.composerField.value = val;
            this._composerOwner = { projectId: ownerProjectId, dbId: ownerDbId, nodeId: ownerNodeId };
          }
          this.store.saveDraft(ownerNodeId, val, ownerProjectId, ownerDbId);
          this.panel.syncComposer();
        },
        onApply: val => {
          const sameDb = !ownerDbId || !this.store.loadedDbId || ownerDbId === this.store.loadedDbId;
          if (!sameDb || this.store.projectId !== ownerProjectId || this.store.selectedId !== ownerNodeId) {
            this.store.saveDraft(ownerNodeId, val, ownerProjectId, ownerDbId);
            this.panel.syncComposer();
            return;
          }
          this.composerField.value = val;
          this._composerOwner = { projectId: ownerProjectId, dbId: ownerDbId, nodeId: ownerNodeId };
          this.panel.syncComposer();
          this.composerField.focus();
        },
        onSubmit: val => {
          const sameDb = !ownerDbId || !this.store.loadedDbId || ownerDbId === this.store.loadedDbId;
          if (!this.store.isProjectReady(ownerProjectId) || this.store.selectedId !== ownerNodeId) {
            this.store.saveDraft(ownerNodeId, val, ownerProjectId, ownerDbId);
            this.panel.syncComposer();
            return;
          }
          if (sameDb) {
            this.composerField.value = val;
            this._composerOwner = { projectId: ownerProjectId, dbId: ownerDbId, nodeId: ownerNodeId };
            this.panel.syncComposer();
          } else {
            this.store.saveDraft(ownerNodeId, val, ownerProjectId, ownerDbId);
            this.panel.syncComposer();
          }
          if (!this.store.saving && !this.store.isEditing && val.trim()) {
            this.changeComment(null, "", val, ownerProjectId, ownerDbId);
          }
        },
      });
    };

    $("#composer").onsubmit = e => {
      e.preventDefault();
      if (!this.store.saving && !this.store.isEditing && this.composerField.value.trim()) {
        const ownerProjectId = this._composerOwner.projectId || this.store.loadedProjectId;
        const ownerDbId = this._composerOwner.dbId || this.store.loadedDbId;
        this.changeComment(null, "", this.composerField.value, ownerProjectId, ownerDbId);
      }
    };
  }

  start() {
    if (this._invalidProjectLink) {
      this._clearProjectUi("无效的项目链接");
      this._renderProjectSwitcher();
      this._syncProjectAlert();
      this.refreshProjects();
    } else {
      this.refreshProjects();
      this.load();
    }
    setInterval(() => this.load(), 2500);
    this._projectsRefreshTimer = setInterval(() => {
      if (!document.hidden) this.refreshProjects();
    }, 15000);
  }
}

const app = new InkloopApp();
app.start();
