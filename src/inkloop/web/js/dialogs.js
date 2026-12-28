import {
  DEFAULT_GLOBAL_CATEGORIES,
  buildGlobalEditPayload,
  classifyRevisions,
  defaultGlobalTitle,
  isLocationChanged,
} from "./global-view.js";
import { MarkdownRenderer } from "./markdown.js";
import { $, KIND_LABELS, STAGE_HINTS, el, icon, shortcuts } from "./panel.js";
import { guessArtifactIcon } from "./viewer.js";

function formatStamp(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("zh-CN", { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export class DialogManager {
  constructor({ store, api, markdown, viewer, actions }) {
    this.store = store;
    this.api = api;
    this.markdown = markdown;
    this.viewer = viewer;
    this.actions = actions;

    this.nodeDialog = $("#nodeDialog");
    this.expandNodeBtn = $("#expandNodeDialog");
    this.nodeBody = $("#nodeBody");
    this.nodeBodyPreview = $("#nodeBodyPreview");
    this.nodeEditTab = $("#nodeBodyEditTab");
    this.nodePreviewTab = $("#nodeBodyPreviewTab");

    this.artifactDialog = $("#artifactDialog");
    this.artifactInput = $("#artifactInput");
    this.globalDialog = $("#globalDialog");
    this.staleDialog = $("#staleDialog");
    this.historyDialog = $("#historyDialog");
    this.rejectDialog = $("#rejectDialog");
    this.confirmDelete = $("#confirmDelete");

    this._nodeMode = null;
    this._artifactTarget = null;
    this._artifactProjectId = "";
    this._globalMode = null;
    this._staleItem = null;
    this._staleProjectId = "";
    this._historyArtifactId = null;
    this._rejectingNode = null;
    this._rejectingProjectId = "";
    this._deleting = null;

    this._bindEvents();
  }

  isBlocking() {
    return (
      this.confirmDelete.open ||
      this.rejectDialog.open ||
      this.nodeDialog.open ||
      this.globalDialog.open ||
      this.staleDialog.open
    );
  }

  closeTransient() {
    if (this.artifactDialog.open) this.artifactDialog.close();
    if (this.historyDialog.open) this.historyDialog.close();
    this._artifactTarget = null;
    this._artifactProjectId = "";
    this._historyArtifactId = null;
  }

  _nodeDraftKey(mode = this._nodeMode) {
    if (!mode) return "";
    return mode.type === "edit" && mode.node?.id ? `node:edit:${mode.node.id}` : "node:create";
  }

  _globalDraftKey(mode = this._globalMode) {
    if (!mode) return "";
    if (mode.type === "add") return "global:add";
    if (mode.item?.id) return `global:${mode.type}:${mode.item.id}`;
    return "";
  }

  _staleDraftKey(item = this._staleItem) {
    return item?.id ? `stale:${item.id}` : "";
  }

  _rejectDraftKey(node = this._rejectingNode) {
    return node?.id ? `reject:${node.id}` : "";
  }

  _stashNodeDraft(mode = this._nodeMode) {
    const key = this._nodeDraftKey(mode);
    if (!key) return;
    const title = $("#nodeTitle").value;
    const body = this.nodeBody.value;
    const status = $("#nodeStatus").value;
    const baseDbId = mode.baseDbId || this.store.loadedDbId || "";
    if (mode.type === "edit") {
      const baseTitle = mode.baseTitle ?? mode.node?.title ?? "";
      const baseBody = mode.baseBody ?? mode.node?.body ?? "";
      const baseStatus = mode.baseStatus ?? (mode.node?.status === "rejected" ? "todo" : mode.node?.status ?? "todo");
      const lastSyncedTitle = mode.lastSyncedTitle ?? baseTitle;
      const lastSyncedBody = mode.lastSyncedBody ?? baseBody;
      const lastSyncedStatus = mode.lastSyncedStatus ?? baseStatus;
      const baseRevision = typeof mode.baseRevision === "number" ? mode.baseRevision : mode.node?.revision ?? null;
      const dirtyTitle = Boolean(mode.dirtyTitle || title !== lastSyncedTitle);
      const dirtyBody = Boolean(mode.dirtyBody || body !== lastSyncedBody);
      const dirtyStatus = Boolean(mode.dirtyStatus || status !== lastSyncedStatus);
      if (dirtyTitle || dirtyBody || dirtyStatus) {
        this.store.saveFormDraft(
          key,
          {
            title,
            body,
            status,
            baseRevision,
            baseDbId,
            baseTitle,
            baseBody,
            baseStatus,
            dirtyTitle,
            dirtyBody,
            dirtyStatus,
          },
          mode.projectId || this.store.projectId
        );
      }
    } else if (title || body) {
      this.store.saveFormDraft(key, { title, body, status, baseDbId }, mode.projectId || this.store.projectId);
    }
  }

  _stashGlobalDraft(mode = this._globalMode) {
    const key = this._globalDraftKey(mode);
    if (!key) return;
    const location = $("#globalLocation").value;
    const title = $("#globalTitle").value;
    const category = $("#globalCategory").value;
    const summary = $("#globalSummary").value;
    const node = $("#globalNode").value;
    const note = $("#globalNote").value;
    const target = $("#globalTarget").value;
    const submode = mode.submode || "check";
    const baseDbId = mode.baseDbId || this.store.loadedDbId || "";
    const projectId = mode.projectId || this.store.projectId;
    if (mode.type === "add") {
      if (location || title || category || summary || node || note) {
        this.store.saveFormDraft(
          key,
          { location, title, category, summary, node, note, baseDbId },
          projectId
        );
      }
    } else if (mode.type === "edit") {
      const baseLocation = mode.baseLocation ?? mode.item?.location ?? "";
      const baseTitle = mode.baseTitle ?? mode.item?.title ?? "";
      const baseCategory = mode.baseCategory ?? mode.item?.category ?? "";
      const baseSummary = mode.baseSummary ?? mode.item?.summary ?? "";
      const baseNode = mode.baseNode ?? mode.item?.updated_by_node ?? "";
      const baseRevision = typeof mode.baseRevision === "number" ? mode.baseRevision : mode.item?.revision ?? null;
      const dirtyLocation = Boolean(mode.dirtyLocation || location !== (mode.lastSyncedLocation ?? baseLocation));
      const dirtyTitle = Boolean(mode.dirtyTitle || title !== (mode.lastSyncedTitle ?? baseTitle));
      const dirtyCategory = Boolean(mode.dirtyCategory || category !== (mode.lastSyncedCategory ?? baseCategory));
      const dirtySummary = Boolean(mode.dirtySummary || summary !== (mode.lastSyncedSummary ?? baseSummary));
      const dirtyNode = Boolean(mode.dirtyNode || node !== (mode.lastSyncedNode ?? baseNode));
      if (dirtyLocation || dirtyTitle || dirtyCategory || dirtySummary || dirtyNode) {
        this.store.saveFormDraft(
          key,
          {
            location,
            title,
            category,
            summary,
            node,
            baseRevision,
            baseDbId,
            baseLocation,
            baseTitle,
            baseCategory,
            baseSummary,
            baseNode,
            dirtyLocation,
            dirtyTitle,
            dirtyCategory,
            dirtySummary,
            dirtyNode,
            wasPathChanged: Boolean(mode.wasPathChanged),
            nodeTouched: Boolean(mode.nodeTouched),
          },
          projectId
        );
      }
    } else if (mode.type === "sync") {
      const baseLocation = mode.baseLocation ?? mode.item?.location ?? "";
      const baseRevision = typeof mode.baseRevision === "number" ? mode.baseRevision : mode.item?.revision ?? null;
      if (note || node || submode === "version" || location !== baseLocation) {
        this.store.saveFormDraft(
          key,
          { location, node, note, submode, baseRevision, baseDbId },
          projectId
        );
      }
    } else if (mode.type === "promote") {
      const targetId = target || "";
      const targetBaseRevision =
        targetId && mode.targetId === targetId && typeof mode.targetBaseRevision === "number"
          ? mode.targetBaseRevision
          : null;
      const baseTitle = mode.baseTitle ?? "";
      const baseCategory = mode.baseCategory ?? "";
      const baseSummary = mode.baseSummary ?? "";
      const dirtyTitle = Boolean(mode.dirtyTitle || (targetId && title !== (mode.lastSyncedTitle ?? baseTitle)));
      const dirtyCategory = Boolean(mode.dirtyCategory || (targetId && category !== (mode.lastSyncedCategory ?? baseCategory)));
      const dirtySummary = Boolean(mode.dirtySummary || (targetId && summary !== (mode.lastSyncedSummary ?? baseSummary)));
      if (title || category || summary || note || targetId) {
        this.store.saveFormDraft(
          key,
          {
            location,
            title,
            category,
            summary,
            note,
            target: targetId,
            targetBaseRevision,
            baseTitle,
            baseCategory,
            baseSummary,
            dirtyTitle,
            dirtyCategory,
            dirtySummary,
            baseDbId,
          },
          projectId
        );
      }
    }
  }

  _stashStaleDraft() {
    const key = this._staleDraftKey(this._staleItem);
    if (!key) return;
    const reason = $("#staleReason").value;
    if (reason !== (this._staleItem?.stale_reason || "") || reason) {
      this.store.saveFormDraft(
        key,
        {
          reason,
          baseRevision: this._staleBaseRevision ?? this._staleItem?.revision ?? null,
          baseDbId: this._staleDbId || this.store.loadedDbId || "",
        },
        this._staleProjectId || this.store.projectId
      );
    }
  }

  _stashRejectDraft() {
    const key = this._rejectDraftKey(this._rejectingNode);
    if (!key) return;
    const reason = $("#rejectReason").value;
    if (reason) {
      this.store.saveFormDraft(
        key,
        {
          reason,
          baseRevision: this._rejectBaseRevision ?? this._rejectingNode?.revision ?? null,
          baseDbId: this._rejectingDbId || this.store.loadedDbId || "",
        },
        this._rejectingProjectId || this.store.projectId
      );
    }
  }

  _renderNodeConflictBanner(latestNode, baseRevision, dbReplaced = false) {
    const preview = $("#flowPreview");
    preview.replaceChildren();
    if (dbReplaced) {
      preview.hidden = false;
      preview.append(
        el(
          "div",
          "warning",
          "目标项目的任务库已被替换，以下草稿来自旧任务库；直接保存将被拒绝以防覆盖新库，请先复制草稿再取消编辑。"
        )
      );
      return;
    }
    if (!latestNode) {
      preview.hidden = false;
      preview.append(
        el(
          "div",
          "warning",
          "该节点已被删除，已保留你的草稿；直接保存将被拒绝，请先复制草稿再取消编辑。"
        )
      );
      return;
    }
    if (typeof baseRevision === "number" && baseRevision !== latestNode.revision) {
      preview.hidden = false;
      const statusLabels = { todo: "待开始", active: "进行中", blocked: "受阻", done: "已完成", rejected: "已否决" };
      const diffSummary = [
        `最新版本 v${latestNode.revision}`,
        `标题「${latestNode.title}」`,
        `状态「${statusLabels[latestNode.status] || latestNode.status}」`,
      ].join(" · ");
      preview.append(
        el(
          "div",
          "warning",
          `节点已被其他操作更新（v${baseRevision} → v${latestNode.revision}）：${diffSummary}。未改动字段已对齐最新版，已保留你的草稿；直接保存将被拒绝以防覆盖他人更新。`
        )
      );
      return;
    }
    preview.hidden = true;
  }

  syncWithIncomingSnapshot(snapshot = this.store.task) {
    if (!snapshot) return;
    const snapDbId = snapshot.project?.db_id || "";
    const snapProjectId = snapshot.project?.id || this.store.loadedProjectId;
    if (this.nodeDialog.open && this._nodeMode && this._nodeMode.projectId === snapProjectId) {
      const mode = this._nodeMode;
      const dbReplaced = Boolean(mode.baseDbId && snapDbId && mode.baseDbId !== snapDbId);
      if (mode.type === "edit") {
        if (dbReplaced) {
          mode.hasConflict = true;
          this._renderNodeConflictBanner(null, mode.baseRevision, true);
        } else {
          const latestNode = (snapshot.nodes || []).find(n => n.id === mode.node.id) || null;
          if (!latestNode) {
            mode.hasConflict = true;
            this._renderNodeConflictBanner(null, mode.baseRevision, false);
          } else if (latestNode.revision !== mode.baseRevision) {
            const latestStatus = latestNode.status === "rejected" ? "todo" : latestNode.status;
            const curTitle = $("#nodeTitle").value;
            const curBody = this.nodeBody.value;
            const curStatus = $("#nodeStatus").value;
            if (curTitle !== (mode.lastSyncedTitle ?? mode.baseTitle)) mode.dirtyTitle = true;
            if (curBody !== (mode.lastSyncedBody ?? mode.baseBody)) mode.dirtyBody = true;
            if (curStatus !== (mode.lastSyncedStatus ?? mode.baseStatus)) mode.dirtyStatus = true;

            if (!mode.dirtyTitle) {
              $("#nodeTitle").value = latestNode.title;
              mode.lastSyncedTitle = latestNode.title;
            }
            if (!mode.dirtyBody) {
              this.nodeBody.value = latestNode.body;
              mode.lastSyncedBody = latestNode.body;
            }
            if (!mode.dirtyStatus) {
              $("#nodeStatus").value = latestStatus;
              mode.lastSyncedStatus = latestStatus;
            }
            $("#nodeState").hidden = latestNode.status === "rejected";
            mode.hasConflict = true;
            this._renderNodeConflictBanner(latestNode, mode.baseRevision, false);
          }
        }
      } else if (dbReplaced) {
        $("#formError").textContent = "目标项目的任务库已被替换，请先复制草稿并取消后重新打开。";
      }
    }

    if (this.globalDialog.open && this._globalMode && this._globalMode.projectId === snapProjectId) {
      const mode = this._globalMode;
      const dbReplaced = Boolean(mode.baseDbId && snapDbId && mode.baseDbId !== snapDbId);
      if (dbReplaced) {
        $("#globalError").textContent = "目标项目的任务库已被替换，直接保存将被拒绝，请先复制草稿再取消。";
      } else if (mode.type === "edit" && mode.item?.id) {
        const latest = (snapshot.artifacts || []).find(a => a.id === mode.item.id) || null;
        if (latest && latest.revision !== mode.baseRevision) {
          if ($("#globalLocation").value !== (mode.lastSyncedLocation ?? mode.baseLocation)) mode.dirtyLocation = true;
          if ($("#globalTitle").value !== (mode.lastSyncedTitle ?? mode.baseTitle)) mode.dirtyTitle = true;
          if ($("#globalCategory").value !== (mode.lastSyncedCategory ?? mode.baseCategory)) mode.dirtyCategory = true;
          if ($("#globalSummary").value !== (mode.lastSyncedSummary ?? mode.baseSummary)) mode.dirtySummary = true;
          if ($("#globalNode").value !== (mode.lastSyncedNode ?? mode.baseNode)) mode.dirtyNode = true;
          if (!mode.dirtyLocation) {
            $("#globalLocation").value = latest.location;
            mode.lastSyncedLocation = latest.location;
          }
          if (!mode.dirtyTitle) {
            $("#globalTitle").value = latest.title || "";
            mode.lastSyncedTitle = latest.title || "";
          }
          if (!mode.dirtyCategory) {
            $("#globalCategory").value = latest.category || "";
            mode.lastSyncedCategory = latest.category || "";
          }
          if (!mode.dirtySummary) {
            $("#globalSummary").value = latest.summary || "";
            mode.lastSyncedSummary = latest.summary || "";
          }
          if (!mode.dirtyNode) {
            $("#globalNode").value = latest.updated_by_node || "";
            mode.lastSyncedNode = latest.updated_by_node || "";
          }
          $("#globalError").textContent = `该全局信息已被其他操作更新（v${mode.baseRevision} → v${latest.revision}），未改动字段已对齐最新版，直接保存将被拒绝。`;
        }
      } else if (mode.type === "sync" && mode.item?.id) {
        const latest = (snapshot.artifacts || []).find(a => a.id === mode.item.id) || null;
        if (!latest) {
          $("#globalError").textContent = "该全局信息已被移除，直接保存将被拒绝，请先复制内容再取消。";
        } else if (typeof mode.baseRevision === "number" && latest.revision !== mode.baseRevision) {
          $("#globalError").textContent = `该全局信息已被其他操作更新（v${mode.baseRevision} → v${latest.revision}），直接保存将被拒绝。`;
        }
      } else if (mode.type === "promote") {
        const selectedTarget = $("#globalTarget").value || "";
        const targetId = mode.targetId || selectedTarget;
        if (targetId) {
          const latestTarget = (snapshot.artifacts || []).find(a => a.id === targetId) || null;
          const ctxEl = $("#globalSyncContext");
          if (typeof mode.targetBaseRevision !== "number" || mode.targetId !== targetId) {
            const msg = `目标全局信息 ${targetId} 缺少原始版本基线，请重新选择目标后再确认。`;
            ctxEl.replaceChildren(el("div", "warning", msg));
            ctxEl.hidden = false;
            $("#globalError").textContent = msg;
          } else if (!latestTarget) {
            const msg = `目标全局信息 ${targetId} 已被移除，已保留你的草稿；直接确认将被拒绝，请先复制内容再取消。`;
            ctxEl.replaceChildren(el("div", "warning", msg));
            ctxEl.hidden = false;
            $("#globalError").textContent = msg;
          } else if (latestTarget.revision !== mode.targetBaseRevision) {
            if ($("#globalTitle").value !== (mode.lastSyncedTitle ?? mode.baseTitle)) mode.dirtyTitle = true;
            if ($("#globalCategory").value !== (mode.lastSyncedCategory ?? mode.baseCategory)) mode.dirtyCategory = true;
            if ($("#globalSummary").value !== (mode.lastSyncedSummary ?? mode.baseSummary)) mode.dirtySummary = true;
            if (!mode.dirtyTitle) {
              $("#globalTitle").value = latestTarget.title || "";
              mode.lastSyncedTitle = latestTarget.title || "";
            }
            if (!mode.dirtyCategory) {
              $("#globalCategory").value = latestTarget.category || "";
              mode.lastSyncedCategory = latestTarget.category || "";
            }
            if (!mode.dirtySummary) {
              $("#globalSummary").value = latestTarget.summary || "";
              mode.lastSyncedSummary = latestTarget.summary || "";
            }
            this._syncCategoryPresetSelection();
            const msg = `目标全局信息 ${targetId} 已被其他会话更新（v${mode.targetBaseRevision} → v${latestTarget.revision}，当前标题「${latestTarget.title || latestTarget.location}」），未改动字段已对齐最新版；直接确认将被拒绝以防覆盖他人更新。`;
            ctxEl.replaceChildren(el("div", "warning", msg));
            ctxEl.hidden = false;
            $("#globalError").textContent = msg;
          }
        }
      }
    }

    if (this.staleDialog.open && this._staleItem && this._staleProjectId === snapProjectId) {
      const dbReplaced = Boolean(this._staleDbId && snapDbId && this._staleDbId !== snapDbId);
      if (dbReplaced) {
        $("#staleError").textContent = "目标项目的任务库已被替换，直接确认将被拒绝，请先复制内容再取消。";
      } else {
        const latest = (snapshot.artifacts || []).find(a => a.id === this._staleItem.id) || null;
        if (!latest) {
          $("#staleError").textContent = "该全局信息已被移除，直接确认将被拒绝。";
        } else if (typeof this._staleBaseRevision === "number" && latest.revision !== this._staleBaseRevision) {
          $("#staleError").textContent = `该全局信息已被其他操作更新（v${this._staleBaseRevision} → v${latest.revision}），直接确认将被拒绝。`;
        }
      }
    }

    if (this.rejectDialog.open && this._rejectingNode && this._rejectingProjectId === snapProjectId) {
      const dbReplaced = Boolean(this._rejectingDbId && snapDbId && this._rejectingDbId !== snapDbId);
      if (dbReplaced) {
        $("#rejectError").textContent = "目标项目的任务库已被替换，直接确认将被拒绝，请先复制内容再取消。";
      } else {
        const latestNode = (snapshot.nodes || []).find(n => n.id === this._rejectingNode.id) || null;
        if (!latestNode) {
          $("#rejectError").textContent = "该节点已被删除，直接确认将被拒绝。";
        } else if (typeof this._rejectBaseRevision === "number" && latestNode.revision !== this._rejectBaseRevision) {
          $("#rejectError").textContent = `该节点已被其他操作更新（v${this._rejectBaseRevision} → v${latestNode.revision}），直接确认将被拒绝。`;
        }
      }
    }
  }

  suspendForProjectUnavailable() {
    this.closeTransient();
    if (this.confirmDelete.open) this.confirmDelete.close();
    this._deleting = null;
    const warn = "当前项目暂时不可用，已暂停提交并保留已输入内容。";
    if (this.nodeDialog.open && this._nodeMode) {
      this._stashNodeDraft(this._nodeMode);
      $("#submitNode").disabled = true;
      $("#formError").textContent = warn;
    }
    if (this.globalDialog.open && this._globalMode) {
      this._stashGlobalDraft(this._globalMode);
      $("#submitGlobal").disabled = true;
      $("#globalTarget").disabled = true;
      $("#globalError").textContent = warn;
    }
    if (this.staleDialog.open && this._staleItem) {
      this._stashStaleDraft();
      $("#confirmStale").disabled = true;
      $("#staleError").textContent = warn;
    }
    if (this.rejectDialog.open && this._rejectingNode) {
      this._stashRejectDraft();
      $("#confirmReject").disabled = true;
      $("#rejectError").textContent = warn;
    }
  }

  syncProjectAvailability() {
    const warn = "当前项目暂时不可用，已暂停提交并保留已输入内容。";
    if (this.nodeDialog.open && this._nodeMode && this.store.isProjectReady(this._nodeMode.projectId)) {
      $("#submitNode").disabled = false;
      if ($("#formError").textContent === warn) $("#formError").textContent = "";
    }
    if (this.globalDialog.open && this._globalMode && this.store.isProjectReady(this._globalMode.projectId)) {
      $("#submitGlobal").disabled = false;
      $("#globalTarget").disabled = false;
      if ($("#globalError").textContent === warn) $("#globalError").textContent = "";
    }
    if (this.staleDialog.open && this._staleItem && this.store.isProjectReady(this._staleProjectId)) {
      $("#confirmStale").disabled = false;
      if ($("#staleError").textContent === warn) $("#staleError").textContent = "";
    }
    if (this.rejectDialog.open && this._rejectingNode && this.store.isProjectReady(this._rejectingProjectId)) {
      $("#confirmReject").disabled = false;
      if ($("#rejectError").textContent === warn) $("#rejectError").textContent = "";
    }
    this.syncWithIncomingSnapshot(this.store.task);
  }

  closeAllForProjectSwitch({ preserveDrafts = false } = {}) {
    if (preserveDrafts) {
      if (this.nodeDialog.open && this._nodeMode) this._stashNodeDraft(this._nodeMode);
      if (this.globalDialog.open && this._globalMode) this._stashGlobalDraft(this._globalMode);
      if (this.staleDialog.open && this._staleItem) this._stashStaleDraft();
      if (this.rejectDialog.open && this._rejectingNode) this._stashRejectDraft();
    }
    this.closeTransient();
    for (const dlg of [this.confirmDelete, this.rejectDialog, this.nodeDialog, this.globalDialog, this.staleDialog]) {
      if (dlg.open) dlg.close();
    }
    this._nodeMode = null;
    this._globalMode = null;
    this._staleItem = null;
    this._staleProjectId = "";
    this._staleDbId = "";
    this._staleBaseRevision = null;
    this._rejectingNode = null;
    this._rejectingProjectId = "";
    this._rejectingDbId = "";
    this._rejectBaseRevision = null;
    this._deleting = null;
  }

  _populateNodeOptions(selectEl, selectedId = "") {
    selectEl.replaceChildren(el("option", "", "不关联节点"));
    selectEl.firstChild.value = "";
    for (const node of this.store.task?.nodes || []) {
      const opt = el("option", "", `${node.id} · ${node.title}`);
      opt.value = node.id;
      selectEl.append(opt);
    }
    selectEl.value = selectedId || "";
  }

  _setNodeExpanded(expanded) {
    this.nodeDialog.classList.toggle("expanded", expanded);
    this.expandNodeBtn.title = expanded ? "还原窗口" : "放大编辑";
    this.expandNodeBtn.setAttribute("aria-label", expanded ? "还原窗口" : "放大编辑");
    this.expandNodeBtn.replaceChildren(icon(expanded ? "shrink" : "expand"));
  }

  _setNodePreviewMode(preview) {
    this.nodeEditTab.setAttribute("aria-pressed", String(!preview));
    this.nodePreviewTab.setAttribute("aria-pressed", String(preview));
    this.nodeBody.hidden = preview;
    this.nodeBodyPreview.hidden = !preview;
    if (preview) {
      if (this.nodeBody.value.trim()) {
        this.markdown.renderInto(this.nodeBodyPreview, this.nodeBody.value, {
          task: this.store.task,
          onOpenArtifact: item => this.viewer.openArtifact(item),
        });
      } else {
        this.nodeBodyPreview.replaceChildren(el("p", "mdEmpty", "暂无说明可预览"));
      }
    } else {
      this.nodeBody.focus();
    }
  }

  openNode(mode) {
    if (!this.store.isProjectReady() || this.store.saving || !this.actions.leaveEditor()) return;
    const ownerProjectId = this.store.loadedProjectId;
    const currentDbId = this.store.loadedDbId || "";
    const baseMode = { ...mode, projectId: ownerProjectId };
    const draft = this.store.getFormDraft(this._nodeDraftKey(baseMode), ownerProjectId);
    const ownerDbId = draft?.baseDbId || currentDbId;
    const dbReplaced = Boolean(draft?.baseDbId && currentDbId && draft.baseDbId !== currentDbId);
    if (mode.type === "edit") {
      const node = mode.node;
      const latestStatus = node.status === "rejected" ? "todo" : node.status;
      const baseRevision = typeof draft?.baseRevision === "number" ? draft.baseRevision : node.revision;
      const hasConflict = Boolean(draft && (dbReplaced || baseRevision !== node.revision));
      const baseTitle = draft?.baseTitle ?? node.title;
      const baseBody = draft?.baseBody ?? node.body;
      const baseStatus = draft?.baseStatus ?? latestStatus;
      this._nodeMode = {
        ...baseMode,
        baseRevision,
        baseDbId: ownerDbId,
        baseTitle,
        baseBody,
        baseStatus,
        lastSyncedTitle: draft ? (draft.dirtyTitle ? baseTitle : node.title) : node.title,
        lastSyncedBody: draft ? (draft.dirtyBody ? baseBody : node.body) : node.body,
        lastSyncedStatus: draft ? (draft.dirtyStatus ? baseStatus : latestStatus) : latestStatus,
        dirtyTitle: Boolean(draft?.dirtyTitle),
        dirtyBody: Boolean(draft?.dirtyBody),
        dirtyStatus: Boolean(draft?.dirtyStatus),
        hasConflict,
      };
    } else {
      this._nodeMode = { ...baseMode, baseDbId: ownerDbId };
    }
    this._setNodeExpanded(false);
    this._setNodePreviewMode(false);
    const preview = $("#flowPreview");
    preview.replaceChildren();
    if (mode.type === "edit") {
      const node = mode.node;
      const latestStatus = node.status === "rejected" ? "todo" : node.status;
      $("#nodeHeading").textContent = "编辑" + (KIND_LABELS[node.kind] || "节点");
      if (this._nodeMode.hasConflict) {
        this._renderNodeConflictBanner(node, this._nodeMode.baseRevision, dbReplaced);
      } else {
        preview.hidden = true;
      }
      $("#nodeTitle").value = draft ? (draft.dirtyTitle ? draft.title : node.title) : node.title;
      this.nodeBody.value = draft ? (draft.dirtyBody ? draft.body : node.body) : node.body;
      this.nodeBody.maxLength = Math.max(8000, this.nodeBody.value.length);
      this.nodeBody.placeholder = STAGE_HINTS[node.kind] || "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = node.status === "rejected";
      $("#nodeStatus").value = draft ? (draft.dirtyStatus ? draft.status : latestStatus) : latestStatus;
      $("#submitNode").textContent = "保存修改";
    } else {
      $("#nodeHeading").textContent = "新建需求";
      preview.hidden = false;
      preview.append(el("span", "stageLabel request", "需求"));
      $("#nodeTitle").value = draft ? draft.title : "";
      this.nodeBody.value = draft ? draft.body : "";
      this.nodeBody.maxLength = 8000;
      this.nodeBody.placeholder = "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = true;
      $("#submitNode").textContent = "创建需求";
    }
    $("#submitNode").disabled = this.store.saving || !this.store.isProjectReady(ownerProjectId);
    $("#formError").textContent = dbReplaced && mode.type !== "edit"
      ? "目标项目的任务库已被替换，以下草稿来自旧任务库；直接保存将被拒绝以防写入新库，请先复制草稿再取消。"
      : "";
    this.nodeDialog.showModal();
  }

  openArtifacts(target) {
    if (!this.store.isProjectReady() || this.store.saving || !this.actions.leaveEditor()) return;
    this._artifactTarget = target;
    this._artifactProjectId = this.store.loadedProjectId;
    this._artifactDbId = this.store.loadedDbId || "";
    this.artifactInput.value = $("#artifactError").textContent = "";
    for (const ctrl of this.artifactDialog.querySelectorAll("button,input")) ctrl.disabled = false;
    this.artifactDialog.showModal();
    this.renderArtifacts();
  }

  renderArtifacts() {
    if (!this.artifactDialog.open || !this.store.task) return;
    const owner =
      this._artifactTarget === "task"
        ? this.store.task
        : this.store.getNode(this._artifactTarget);
    if (!owner) {
      this.artifactDialog.close();
      return;
    }
    $("#artifactTitle").textContent =
      this._artifactTarget === "task" ? "全局产物" : this._artifactTarget + " · 节点产物";
    $("#artifactOwner").textContent = owner.title;
    const list = $("#artifactList");
    list.replaceChildren();
    const items = owner.artifacts || [];
    if (!items.length) {
      list.append(el("div", "artifactEmpty", "尚未关联产物。可输入项目相对路径（如 docs/design.md）或 https:// 链接。"));
    }
    for (const item of items) {
      const row = el("div", "row artifactRow");
      const web = MarkdownRenderer.isWebUrl(item.location);
      const link = el(web ? "a" : "button", "location");
      link.append(icon(guessArtifactIcon(item.location)), el("span", "locationText", item.location));
      if (web) {
        link.href = item.location;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.title = "在新标签页打开链接";
      } else {
        link.type = "button";
        link.title = "在线预览文件";
        link.onclick = () => this.viewer.openArtifact(item);
      }
      const ops = el("div", "artifactOps");
      if (this._artifactTarget !== "task") {
        const existingGlobal = this.store.findGlobalByLocation(item.location);
        if (existingGlobal) {
          const inGlobal = el("button", "artifactPill inGlobalBtn", "已在全局 · 查看");
          inGlobal.type = "button";
          inGlobal.title = `已登记为 ${existingGlobal.id}，点击前往全局信息查看`;
          inGlobal.onclick = () => {
            this.artifactDialog.close();
            this.actions.openGlobalView();
          };
          ops.append(inGlobal);
        } else {
          const promote = el("button", "artifactPill addGlobalBtn", "添加到全局");
          promote.type = "button";
          promote.title = "添加到全局信息（新建或作为已有信息的新版本）";
          promote.onclick = () => this.openGlobalPromote(item, this._artifactTarget);
          ops.append(promote);
        }
      }
      if (!web) {
        const copy = el("button", "artifactAction", "");
        copy.type = "button";
        copy.title = "复制路径";
        copy.setAttribute("aria-label", "复制路径 " + item.location);
        copy.append(icon("copy"));
        copy.onclick = async () => {
          try {
            await navigator.clipboard.writeText(item.location);
            $("#artifactInfo").textContent = "已复制路径：" + item.location;
          } catch {
            $("#artifactInfo").textContent = "请选中路径手动复制";
          }
        };
        ops.append(copy);
      }
      const remove = el("button", "unlink", "移除");
      remove.type = "button";
      remove.setAttribute("aria-label", "移除关联 " + item.location);
      remove.onclick = () => this._changeArtifact("/api/artifacts/remove", { id: item.id });
      ops.append(remove);
      row.append(link, ops);
      list.append(row);
    }
    $("#artifactInfo").textContent = "点击本地文件在线预览，可一键「添加到全局」；移除关联不会删除原文件。";
  }

  async _changeArtifact(url, data) {
    if (this.store.saving) return;
    const ownerProjectId = this._artifactProjectId;
    if (!this.store.isProjectReady(ownerProjectId)) {
      $("#artifactError").textContent = "当前项目已切换或不可用，请关闭后重试";
      return;
    }
    this.store.setSaving(true);
    $("#artifactError").textContent = "";
    const controls = this.artifactDialog.querySelectorAll("button,input");
    for (const input of controls) input.disabled = true;
    try {
      await this.api.post(url, data, "更新失败", { projectId: ownerProjectId, dbId: this._artifactDbId || this.store.loadedDbId });
      if (data.location) this.artifactInput.value = "";
      await this.store.loading;
      this.store.invalidateCache();
    } catch (err) {
      $("#artifactError").textContent = err.message;
      return;
    } finally {
      this.store.setSaving(false);
      for (const input of controls) input.disabled = false;
    }
    await this.actions.load();
    this.artifactInput.focus();
  }

  _setSyncSubmode(submode) {
    if (!this._globalMode || this._globalMode.type !== "sync") return;
    const isVersion = submode === "version";
    this._globalMode.submode = isVersion ? "version" : "check";
    $("#syncModeCheckBtn").setAttribute("aria-pressed", String(!isVersion));
    $("#syncModeVersionBtn").setAttribute("aria-pressed", String(isVersion));
    const locInput = $("#globalLocation");
    if (isVersion) {
      locInput.readOnly = false;
      $("#globalLocationHint").textContent = "填写新版本文件路径；Inkloop 仅记录旧路径，请保留原文件并避免覆盖。";
      $("#submitGlobal").textContent = "发布新版本";
      locInput.focus();
      locInput.select();
    } else {
      locInput.value = this._globalMode.item.location;
      locInput.readOnly = true;
      $("#globalLocationHint").textContent = "保持原路径不变，记录一次更新确认（历史正文由 Git 管理）。";
      $("#submitGlobal").textContent = "确认已更新";
    }
    $("#globalError").textContent = "";
  }

  _openGlobalModal(mode) {
    const ownerProjectId = mode.projectId || this.store.loadedProjectId;
    if (!this.store.isProjectReady(ownerProjectId) || this.store.saving || !this.actions.leaveEditor()) return;
    const currentDbId = this.store.loadedDbId || "";
    const baseMode = { ...mode, projectId: ownerProjectId };
    const draft = this.store.getFormDraft(this._globalDraftKey(baseMode), ownerProjectId);
    const ownerDbId = draft?.baseDbId || currentDbId;
    const dbReplaced = Boolean(draft?.baseDbId && currentDbId && draft.baseDbId !== currentDbId);

    const isAdd = mode.type === "add";
    const isEdit = mode.type === "edit";
    const isSync = mode.type === "sync";
    const isPromote = mode.type === "promote";

    if (isEdit) {
      const item = mode.item;
      const baseRevision = typeof draft?.baseRevision === "number" ? draft.baseRevision : item.revision;
      const baseLocation = draft?.baseLocation ?? item.location;
      const baseTitle = draft?.baseTitle ?? (item.title || "");
      const baseCategory = draft?.baseCategory ?? (item.category || "");
      const baseSummary = draft?.baseSummary ?? (item.summary || "");
      const baseNode = draft?.baseNode ?? (item.updated_by_node || "");
      this._globalMode = {
        ...baseMode,
        baseRevision,
        baseDbId: ownerDbId,
        baseLocation,
        baseTitle,
        baseCategory,
        baseSummary,
        baseNode,
        lastSyncedLocation: draft ? (draft.dirtyLocation ? baseLocation : item.location) : item.location,
        lastSyncedTitle: draft ? (draft.dirtyTitle ? baseTitle : item.title || "") : item.title || "",
        lastSyncedCategory: draft ? (draft.dirtyCategory ? baseCategory : item.category || "") : item.category || "",
        lastSyncedSummary: draft ? (draft.dirtySummary ? baseSummary : item.summary || "") : item.summary || "",
        lastSyncedNode: draft ? (draft.dirtyNode ? baseNode : item.updated_by_node || "") : item.updated_by_node || "",
        dirtyLocation: Boolean(draft?.dirtyLocation),
        dirtyTitle: Boolean(draft?.dirtyTitle),
        dirtyCategory: Boolean(draft?.dirtyCategory),
        dirtySummary: Boolean(draft?.dirtySummary),
        dirtyNode: Boolean(draft?.dirtyNode),
        wasPathChanged: Boolean(draft?.wasPathChanged ?? mode.wasPathChanged),
        nodeTouched: Boolean(draft?.nodeTouched ?? mode.nodeTouched),
      };
    } else if (isSync) {
      const item = mode.item;
      const baseRevision = typeof draft?.baseRevision === "number" ? draft.baseRevision : item.revision;
      this._globalMode = {
        ...baseMode,
        baseRevision,
        baseDbId: ownerDbId,
        baseLocation: item.location,
      };
    } else {
      this._globalMode = { ...baseMode, baseDbId: ownerDbId };
    }

    const ctxEl = $("#globalSyncContext");
    ctxEl.replaceChildren();
    ctxEl.hidden = true;

    $("#globalSyncModeWrap").hidden = !isSync;
    $("#globalTargetWrap").hidden = !isPromote;
    $("#globalTitleWrap").hidden = isSync;
    const moreDetails = $("#globalMoreDetails");
    moreDetails.hidden = isSync;
    moreDetails.classList.toggle("flatDetails", !isPromote);
    moreDetails.open = !isPromote;
    $("#globalNodeWrap").hidden = isPromote;
    $("#globalNoteWrap").hidden = isEdit;
    $("#globalLocation").readOnly = isPromote;

    this._populateNodeOptions($("#globalNode"), draft && "node" in draft ? draft.node : mode.nodeId || "");
    $("#globalError").textContent = "";

    if (isAdd) {
      $("#globalDialogTitle").textContent = "添加全局信息";
      $("#globalLocation").value = draft ? draft.location || "" : "";
      $("#globalTitle").value = draft ? draft.title || "" : "";
      $("#globalCategory").value = draft ? draft.category || "" : "";
      $("#globalSummary").value = draft ? draft.summary || "" : "";
      $("#globalNote").value = draft ? draft.note || "" : "";
      $("#globalLocationHint").textContent = "仅登记文件路径或链接，正文保留在本地文件。";
      $("#submitGlobal").textContent = "添加全局信息";
    } else if (isEdit) {
      const item = mode.item;
      $("#globalDialogTitle").textContent = "编辑属性 · " + item.id;
      $("#globalLocation").value = draft ? (draft.dirtyLocation ? draft.location : item.location) : item.location;
      $("#globalTitle").value = draft ? (draft.dirtyTitle ? draft.title : item.title || "") : item.title || "";
      $("#globalCategory").value = draft ? (draft.dirtyCategory ? draft.category : item.category || "") : item.category || "";
      $("#globalSummary").value = draft ? (draft.dirtySummary ? draft.summary : item.summary || "") : item.summary || "";
      $("#globalNode").value = draft ? (draft.dirtyNode ? draft.node : item.updated_by_node || "") : item.updated_by_node || "";
      $("#globalNote").value = "";
      $("#globalLocationHint").textContent = "仅修改标题/分类/说明不会改动同步时间或文件版本；修改路径时 Inkloop 仅记录旧路径，请保留原文件并避免覆盖。";
      $("#submitGlobal").textContent = "保存修改";
      if (!dbReplaced && draft && this._globalMode.baseRevision !== item.revision) {
        $("#globalError").textContent = `该全局信息已被其他操作更新（v${this._globalMode.baseRevision} → v${item.revision}），未改动字段已对齐最新版，直接保存将被拒绝。`;
      }
    } else if (isSync) {
      const item = mode.item;
      $("#globalDialogTitle").textContent = `更新全局信息 · ${item.title || item.id}`;
      if (item.freshness === "stale" && item.stale_reason) {
        const reasonRow = el("div", "syncContextStale");
        reasonRow.append(icon("alert"), el("span", "", "待更新原因：" + item.stale_reason));
        ctxEl.append(reasonRow);
      }
      if (item.updated_by_node) {
        const nodeObj = this.store.getNode(item.updated_by_node);
        const refLabel = nodeObj ? `${item.updated_by_node} · ${nodeObj.title}` : item.updated_by_node;
        ctxEl.append(el("div", "syncContextRef", "上次同步节点：" + refLabel));
      }
      ctxEl.hidden = !ctxEl.children.length;
      $("#globalLocation").value = draft ? draft.location || item.location : item.location;
      $("#globalNote").value = draft ? draft.note || "" : "";
      this._setSyncSubmode(draft?.submode === "version" ? "version" : "check");
      if (draft?.submode === "version" && draft.location) {
        $("#globalLocation").value = draft.location;
      }
      if (!dbReplaced && draft && this._globalMode.baseRevision !== item.revision) {
        $("#globalError").textContent = `该全局信息已被其他操作更新（v${this._globalMode.baseRevision} → v${item.revision}），直接保存将被拒绝。`;
      }
    } else if (isPromote) {
      const item = mode.item;
      const targetSel = $("#globalTarget");
      targetSel.replaceChildren(el("option", "", "新建全局信息"));
      targetSel.firstChild.value = "";
      const artifacts = this.store.task.artifacts || [];
      for (const g of artifacts) {
        const label = `作为已有信息的新版本 · ${g.id} ${g.title || g.location}`;
        const opt = el("option", "", label);
        opt.value = g.id;
        targetSel.append(opt);
      }
      const restoredTargetId = draft ? draft.target || "" : "";
      const latestTarget = restoredTargetId ? artifacts.find(a => a.id === restoredTargetId) || null : null;
      if (restoredTargetId && !latestTarget) {
        const missingOpt = el("option", "", `目标已移除 · ${restoredTargetId}`);
        missingOpt.value = restoredTargetId;
        targetSel.append(missingOpt);
      }
      targetSel.value = restoredTargetId;
      const targetBaseRevision = restoredTargetId
        ? typeof draft?.targetBaseRevision === "number"
          ? draft.targetBaseRevision
          : null
        : null;
      const baseTitle = restoredTargetId ? draft?.baseTitle ?? (latestTarget?.title || "") : "";
      const baseCategory = restoredTargetId ? draft?.baseCategory ?? (latestTarget?.category || "") : "";
      const baseSummary = restoredTargetId ? draft?.baseSummary ?? (latestTarget?.summary || "") : "";
      const dirtyTitle = Boolean(draft?.dirtyTitle);
      const dirtyCategory = Boolean(draft?.dirtyCategory);
      const dirtySummary = Boolean(draft?.dirtySummary);
      this._globalMode = {
        ...this._globalMode,
        targetId: restoredTargetId,
        targetBaseRevision,
        baseTitle,
        baseCategory,
        baseSummary,
        lastSyncedTitle: restoredTargetId ? (dirtyTitle ? baseTitle : latestTarget?.title || baseTitle) : "",
        lastSyncedCategory: restoredTargetId ? (dirtyCategory ? baseCategory : latestTarget?.category || baseCategory) : "",
        lastSyncedSummary: restoredTargetId ? (dirtySummary ? baseSummary : latestTarget?.summary || baseSummary) : "",
        dirtyTitle,
        dirtyCategory,
        dirtySummary,
      };
      $("#globalDialogTitle").textContent = "添加到全局信息";
      $("#globalLocation").value = item.location;
      if (restoredTargetId && latestTarget) {
        $("#globalTitle").value = draft ? (dirtyTitle ? draft.title || "" : latestTarget.title || "") : latestTarget.title || "";
        $("#globalCategory").value = draft
          ? dirtyCategory
            ? draft.category || ""
            : latestTarget.category || ""
          : latestTarget.category || "";
        $("#globalSummary").value = draft
          ? dirtySummary
            ? draft.summary || ""
            : latestTarget.summary || ""
          : latestTarget.summary || "";
      } else {
        $("#globalTitle").value = draft ? draft.title || "" : defaultGlobalTitle(item.location);
        $("#globalCategory").value = draft ? draft.category || "" : "";
        $("#globalSummary").value = draft ? draft.summary || "" : "";
      }
      $("#globalNote").value = draft ? draft.note || "" : mode.sourceNodeId ? "来自 " + mode.sourceNodeId : "";
      $("#globalLocationHint").textContent = "原节点产物将作为历史快照保留不变。";
      $("#submitGlobal").textContent = "确认添加";
      if (!dbReplaced && restoredTargetId) {
        if (typeof targetBaseRevision !== "number") {
          const msg = `目标全局信息 ${restoredTargetId} 缺少原始版本基线，请重新选择目标后再确认。`;
          ctxEl.replaceChildren(el("div", "warning", msg));
          ctxEl.hidden = false;
          $("#globalError").textContent = msg;
        } else if (!latestTarget) {
          const msg = `目标全局信息 ${restoredTargetId} 已被移除，已保留你的草稿；直接确认将被拒绝，请先复制内容再取消。`;
          ctxEl.replaceChildren(el("div", "warning", msg));
          ctxEl.hidden = false;
          $("#globalError").textContent = msg;
        } else if (latestTarget.revision !== targetBaseRevision) {
          const msg = `目标全局信息 ${restoredTargetId} 已被其他会话更新（v${targetBaseRevision} → v${latestTarget.revision}，当前标题「${latestTarget.title || latestTarget.location}」），未改动字段已对齐最新版；直接确认将被拒绝以防覆盖他人更新。`;
          ctxEl.replaceChildren(el("div", "warning", msg));
          ctxEl.hidden = false;
          $("#globalError").textContent = msg;
        }
      }
    }

    if (dbReplaced) {
      $("#globalError").textContent = "目标项目的任务库已被替换，以下草稿来自旧任务库；直接保存将被拒绝以防写入新库，请先复制草稿再取消。";
    }

    this._renderCategoryPresets();
    const canInteract = !this.store.saving && this.store.isProjectReady(ownerProjectId);
    $("#submitGlobal").disabled = !canInteract;
    $("#globalTarget").disabled = !canInteract;
    this.globalDialog.showModal();
    if (isSync) {
      $("#globalNote").focus();
    } else if (isPromote) {
      $("#globalTitle").focus();
      $("#globalTitle").select();
    } else {
      $("#globalLocation").focus();
    }
  }

  _renderCategoryPresets() {
    const wrap = $("#globalCatPresets");
    const input = $("#globalCategory");
    const existing = [];
    for (const item of this.store.task?.artifacts || []) {
      const cat = (item.category || "").trim();
      if (cat && !DEFAULT_GLOBAL_CATEGORIES.includes(cat) && !existing.includes(cat)) {
        existing.push(cat);
      }
    }
    const choices = [...DEFAULT_GLOBAL_CATEGORIES, ...existing];
    const current = input.value.trim();
    wrap.replaceChildren();
    for (const label of choices) {
      const btn = el("button", "catPresetBtn", label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(current === label));
      btn.onclick = () => {
        input.value = input.value.trim() === label ? "" : label;
        this._syncCategoryPresetSelection();
        input.focus();
      };
      wrap.append(btn);
    }
  }

  _syncCategoryPresetSelection() {
    const current = $("#globalCategory").value.trim();
    for (const btn of $("#globalCatPresets").querySelectorAll(".catPresetBtn")) {
      btn.setAttribute("aria-pressed", String(btn.textContent === current));
    }
  }

  openGlobalAdd(projectId = "") {
    this._openGlobalModal({ type: "add", nodeId: "", projectId });
  }

  openGlobalEdit(item, projectId = "") {
    this._openGlobalModal({
      type: "edit",
      item,
      nodeId: item.updated_by_node || "",
      projectId,
      wasPathChanged: false,
      nodeTouched: false,
    });
  }

  openGlobalSync(item, projectId = "") {
    this._openGlobalModal({ type: "sync", item, nodeId: "", projectId });
  }

  openGlobalPromote(item, sourceNodeId) {
    this._openGlobalModal({ type: "promote", item, sourceNodeId, projectId: this._artifactProjectId });
  }

  openGlobalStale(item, projectId = "") {
    const ownerProjectId = projectId || this.store.loadedProjectId;
    if (!this.store.isProjectReady(ownerProjectId) || this.store.saving || !this.actions.leaveEditor()) return;
    const draft = this.store.getFormDraft(this._staleDraftKey(item), ownerProjectId);
    const currentDbId = this.store.loadedDbId || "";
    this._staleItem = item;
    this._staleProjectId = ownerProjectId;
    this._staleDbId = draft?.baseDbId || currentDbId;
    this._staleBaseRevision = typeof draft?.baseRevision === "number" ? draft.baseRevision : item.revision;
    $("#staleHeading").textContent = "标记待更新 · " + item.id;
    $("#staleText").textContent = `「${item.title || item.location}」将显示待更新提醒，便于后续迭代同步文档或重画图表。`;
    $("#staleReason").value = draft ? draft.reason || "" : item.stale_reason || "";
    $("#staleError").textContent =
      draft?.baseDbId && currentDbId && draft.baseDbId !== currentDbId
        ? "目标项目的任务库已被替换，请先复制内容再取消。"
        : "";
    $("#confirmStale").disabled = this.store.saving || !this.store.isProjectReady(ownerProjectId);
    this.staleDialog.showModal();
    $("#staleReason").focus();
  }

  openGlobalHistory(item) {
    if (!item) return;
    this._historyArtifactId = item.id;
    this.historyDialog.showModal();
    this.renderHistory();
  }

  renderHistory() {
    if (!this.historyDialog.open || !this.store.task || !this._historyArtifactId) return;
    const item = (this.store.task.artifacts || []).find(a => a.id === this._historyArtifactId);
    if (!item) {
      this.historyDialog.close();
      return;
    }
    const { entries, snapshotCount } = classifyRevisions(item.revisions || []);
    $("#historyTitle").textContent = `${snapshotCount > 1 ? "历史版本" : "更新记录"} · ${item.title || item.id}`;
    $("#historySub").textContent = `${item.id} · 当前路径：${item.location}`;
    const list = $("#historyList");
    list.replaceChildren();
    if (!entries.length) {
      list.append(el("div", "artifactEmpty", "暂无历史记录。"));
      return;
    }
    for (const { rev, isCurrent, isSnapshot, versionNo } of entries) {
      const row = el("div", "historyRow" + (isCurrent ? " current" : isSnapshot ? "" : " checkRecord"));
      const top = el("div", "row");
      const left = el("div", "inline");
      if (isSnapshot) {
        left.append(el("span", "verBadge" + (isCurrent ? " current" : ""), `v${versionNo}`));
        left.append(el("span", isCurrent ? "curLabel" : "snapLabel", isCurrent ? "当前版本" : "历史版本"));
      } else {
        left.append(el("span", "verBadge checkBadge", "更新记录"));
      }
      if (rev.node_id) {
        const jump = el("button", "nodeJumpBtn", "同步于 " + rev.node_id);
        jump.type = "button";
        jump.onclick = () => {
          this.historyDialog.close();
          this.actions.jumpToNode(rev.node_id);
        };
        left.append(jump);
      }
      const right = el("div", "inline");
      if (rev.created) right.append(el("span", "globalTime", formatStamp(rev.created)));
      if (isSnapshot) {
        const viewBtn = el("button", "viewerBtn", MarkdownRenderer.isWebUrl(rev.location) ? "打开链接" : "查看该版本");
        viewBtn.type = "button";
        viewBtn.onclick = () => this.viewer.openArtifact(item, rev);
        right.append(viewBtn);
      }
      top.append(left, right);
      row.append(top);
      row.append(el("div", "historyPath", rev.location));
      if (rev.note) row.append(el("div", "historyNote", rev.note));
      if (!isSnapshot) {
        row.append(el("div", "historyHint", "原文件维护记录（历史正文由 Git 管理）"));
      }
      list.append(row);
    }
  }

  openRemoveGlobal(item, projectId = "") {
    const ownerProjectId = projectId || this.store.loadedProjectId;
    if (!this.store.isProjectReady(ownerProjectId) || this.store.saving || !this.actions.leaveEditor()) return;
    this._deleting = { type: "global", item, projectId: ownerProjectId, dbId: this.store.loadedDbId || "" };
    $("#deleteTitle").textContent = "移除这条全局信息？";
    $("#deleteText").textContent = `${item.id}（${item.title || item.location}）及其演进记录将从全局信息列表移除。不会删除磁盘上的原文件。`;
    this.confirmDelete.showModal();
  }

  openReject(node) {
    if (!this.store.isProjectReady() || this.store.saving || !this.actions.leaveEditor()) return;
    const ownerProjectId = this.store.loadedProjectId;
    const draft = this.store.getFormDraft(this._rejectDraftKey(node), ownerProjectId);
    const currentDbId = this.store.loadedDbId || "";
    this._rejectingNode = node;
    this._rejectingProjectId = ownerProjectId;
    this._rejectingDbId = draft?.baseDbId || currentDbId;
    this._rejectBaseRevision = typeof draft?.baseRevision === "number" ? draft.baseRevision : node.revision;
    const labelEl = $("#rejectForm label[for=rejectReason]");
    if (node.kind === "request") {
      $("#rejectTitle").textContent = "否决这条需求？";
      $("#rejectText").textContent =
        "否决后，" + node.id + " 及关联阶段都会标记为「已否决」并移出当前任务，不再计入任务进度。后续可随时重新打开。";
      $("#confirmReject").textContent = "确认否决";
      if (labelEl) labelEl.textContent = "否决原因（选填）";
      $("#rejectReason").placeholder = "记录不采纳的原因或背景…";
    } else if (node.kind === "implementation") {
      $("#rejectTitle").textContent = "终止此实现分支？";
      $("#rejectText").textContent =
        "仅将 " +
        node.id +
        "（" +
        node.title +
        "）标记为「已终止」，不影响同需求下的兄弟分支；记录的验证结论会保留供后续参考。";
      $("#confirmReject").textContent = "确认终止";
      if (labelEl) labelEl.textContent = "验证结果与终止原因（建议填写）";
      $("#rejectReason").placeholder = "例如：压测显示收益不足 1%，决定终止该方向…";
    } else {
      $("#rejectTitle").textContent = "标记此设计分支未采纳？";
      $("#rejectText").textContent =
        "仅将 " +
        node.id +
        "（" +
        node.title +
        "）标记为「未采纳」，兄弟设计分支与需求本身保持有效；若为最后一个有效设计，需求会退回需求池。";
      $("#confirmReject").textContent = "确认未采纳";
      if (labelEl) labelEl.textContent = "验证结论或未采纳原因（选填）";
      $("#rejectReason").placeholder = "记录不采纳此方案的原因或取舍…";
    }
    $("#rejectReason").value = draft ? draft.reason || "" : "";
    $("#rejectError").textContent =
      draft?.baseDbId && currentDbId && draft.baseDbId !== currentDbId
        ? "目标项目的任务库已被替换，请先复制内容再取消。"
        : "";
    $("#confirmReject").disabled = this.store.saving || !this.store.isProjectReady(this._rejectingProjectId);
    this.rejectDialog.showModal();
  }

  openDeleteComment(item) {
    if (!this.store.isProjectReady()) return;
    this._deleting = { type: "comment", item, projectId: this.store.loadedProjectId, dbId: this.store.loadedDbId || "" };
    $("#deleteTitle").textContent = "删除这条评论？";
    $("#deleteText").textContent =
      item.id + " 和它的所有回复都会从任务中移除。需要恢复时可运行 ./inkloop restore " + item.id + "。";
    this.confirmDelete.showModal();
  }

  openDeleteNode(node) {
    if (!this.store.isProjectReady()) return;
    const downstream = this.store.getDeleteCascade(node);
    const expectedDeleted = [node.id, ...downstream.map(n => n.id)];
    this._deleting = { type: "node", node, expectedDeleted, projectId: this.store.loadedProjectId, dbId: this.store.loadedDbId || "" };
    $("#deleteTitle").textContent = "删除这个节点？";
    $("#deleteText").textContent = downstream.length
      ? node.id +
        " 以及下游节点 " +
        downstream.map(n => n.id).join("、") +
        " 和它们的评论都会从任务中移除。需要恢复时请先运行 ./inkloop restore " +
        node.id +
        "，再按需分别恢复 " +
        downstream.map(n => n.id).join("、") +
        "。"
      : node.id + "（" + node.title + "）及其评论都会从任务中移除。需要恢复时可运行 ./inkloop restore " + node.id + "。";
    this.confirmDelete.showModal();
  }

  _bindEvents() {
    this.expandNodeBtn.onclick = () => this._setNodeExpanded(!this.nodeDialog.classList.contains("expanded"));
    this.nodeEditTab.onclick = () => this._setNodePreviewMode(false);
    this.nodePreviewTab.onclick = () => this._setNodePreviewMode(true);

    $("#nodeArtifacts").onclick = () => this.openArtifacts(this.store.selectedId);
    $("#closeArtifacts").onclick = () => this.artifactDialog.close();
    this.artifactDialog.oncancel = e => {
      if (this.store.saving) e.preventDefault();
    };
    $("#artifactForm").onsubmit = e => {
      e.preventDefault();
      this._changeArtifact("/api/artifacts", {
        target: this._artifactTarget,
        location: this.artifactInput.value.trim(),
      });
    };

    // Global artifact modal
    $("#syncModeCheckBtn").onclick = () => this._setSyncSubmode("check");
    $("#syncModeVersionBtn").onclick = () => this._setSyncSubmode("version");
    $("#globalNode").onchange = () => {
      if (this._globalMode?.type === "edit") this._globalMode.nodeTouched = true;
    };
    $("#globalLocation").oninput = () => {
      const mode = this._globalMode;
      if (!mode || mode.type !== "edit") return;
      const changed = isLocationChanged(mode.item.location, $("#globalLocation").value);
      if (changed && !mode.wasPathChanged && !mode.nodeTouched) {
        $("#globalNode").value = "";
      } else if (!changed && mode.wasPathChanged && !mode.nodeTouched) {
        $("#globalNode").value = mode.item.updated_by_node || "";
      }
      mode.wasPathChanged = changed;
    };
    $("#globalCategory").oninput = () => this._syncCategoryPresetSelection();
    $("#globalTarget").onchange = e => {
      const mode = this._globalMode;
      const selectedVal = e.target.value;
      if (!mode || mode.type !== "promote") return;
      if (!this.store.isProjectReady(mode.projectId)) {
        e.target.value = mode.targetId || "";
        return;
      }
      const chosen = selectedVal ? (this.store.task?.artifacts || []).find(a => a.id === selectedVal) : null;
      const ctxEl = $("#globalSyncContext");
      ctxEl.replaceChildren();
      ctxEl.hidden = true;
      $("#globalError").textContent = "";
      if (chosen) {
        mode.targetId = chosen.id;
        mode.targetBaseRevision = chosen.revision;
        mode.baseTitle = chosen.title || "";
        mode.baseCategory = chosen.category || "";
        mode.baseSummary = chosen.summary || "";
        mode.lastSyncedTitle = chosen.title || "";
        mode.lastSyncedCategory = chosen.category || "";
        mode.lastSyncedSummary = chosen.summary || "";
        mode.dirtyTitle = false;
        mode.dirtyCategory = false;
        mode.dirtySummary = false;
        $("#globalTitle").value = chosen.title || "";
        $("#globalCategory").value = chosen.category || "";
        $("#globalSummary").value = chosen.summary || "";
        this._syncCategoryPresetSelection();
      } else if (selectedVal) {
        mode.targetId = selectedVal;
        mode.targetBaseRevision = null;
        const msg = `目标全局信息 ${selectedVal} 不可用或缺少版本信息，请重新选择目标后再确认。`;
        ctxEl.replaceChildren(el("div", "warning", msg));
        ctxEl.hidden = false;
        $("#globalError").textContent = msg;
      } else {
        mode.targetId = "";
        mode.targetBaseRevision = null;
        mode.baseTitle = "";
        mode.baseCategory = "";
        mode.baseSummary = "";
        mode.lastSyncedTitle = "";
        mode.lastSyncedCategory = "";
        mode.lastSyncedSummary = "";
        mode.dirtyTitle = false;
        mode.dirtyCategory = false;
        mode.dirtySummary = false;
        $("#globalTitle").value = defaultGlobalTitle(mode.item.location);
        $("#globalCategory").value = "";
        $("#globalSummary").value = "";
        this._syncCategoryPresetSelection();
      }
    };
    $("#cancelGlobal").onclick = () => {
      if (this._globalMode) {
        if (this.store.isProjectReady(this._globalMode.projectId)) {
          this.store.clearFormDraft(this._globalDraftKey(this._globalMode), this._globalMode.projectId);
        } else {
          this._stashGlobalDraft(this._globalMode);
        }
      }
      this.globalDialog.close();
    };
    this.globalDialog.oncancel = e => {
      if (this.store.saving) {
        e.preventDefault();
        return;
      }
      if (this._globalMode) {
        if (this.store.isProjectReady(this._globalMode.projectId)) {
          this.store.clearFormDraft(this._globalDraftKey(this._globalMode), this._globalMode.projectId);
        } else {
          this._stashGlobalDraft(this._globalMode);
        }
      }
    };
    $("#globalForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._globalMode) return;
      const mode = this._globalMode;
      const ownerProjectId = mode.projectId;
      const ownerDbId = mode.baseDbId || this.store.loadedDbId || "";
      if (!this.store.isProjectReady(ownerProjectId)) {
        $("#globalError").textContent = "当前项目已切换或不可用，已取消保存";
        return;
      }
      const form = e.currentTarget;
      let url = "/api/artifacts";
      let payload = {};
      if (mode.type === "add") {
        payload = {
          target: "task",
          location: $("#globalLocation").value.trim(),
          title: $("#globalTitle").value.trim(),
          category: $("#globalCategory").value.trim(),
          summary: $("#globalSummary").value.trim(),
          node: $("#globalNode").value || null,
          note: $("#globalNote").value.trim(),
        };
      } else if (mode.type === "edit") {
        url = "/api/artifacts/update";
        const baseItem =
          typeof mode.baseRevision === "number" ? { ...mode.item, revision: mode.baseRevision } : mode.item;
        payload = buildGlobalEditPayload(baseItem, {
          location: $("#globalLocation").value,
          title: $("#globalTitle").value,
          category: $("#globalCategory").value,
          summary: $("#globalSummary").value,
          node: $("#globalNode").value,
        });
        if (!payload) {
          this.store.clearFormDraft(this._globalDraftKey(mode), ownerProjectId);
          this.globalDialog.close();
          return;
        }
      } else if (mode.type === "sync") {
        const item = mode.item;
        const nextLoc = $("#globalLocation").value.trim();
        url = "/api/artifacts/freshness";
        payload = {
          id: item.id,
          revision: typeof mode.baseRevision === "number" ? mode.baseRevision : item.revision,
          freshness: "current",
          mode: mode.submode || "check",
          node: $("#globalNode").value || "",
          note: $("#globalNote").value.trim(),
        };
        if (mode.submode === "version") {
          payload.location = nextLoc;
        }
      } else if (mode.type === "promote") {
        url = "/api/artifacts/promote";
        const targetId = $("#globalTarget").value || null;
        payload = {
          id: mode.item.id,
          target: targetId,
          title: $("#globalTitle").value.trim(),
          category: $("#globalCategory").value.trim(),
          summary: $("#globalSummary").value.trim(),
          note: $("#globalNote").value.trim(),
        };
        if (targetId) {
          if (mode.targetId !== targetId || typeof mode.targetBaseRevision !== "number") {
            $("#globalError").textContent = "目标全局信息缺少原始版本基线，已取消提交；请重新选择目标后再试。";
            return;
          }
          payload.revision = mode.targetBaseRevision;
        }
      }
      this.store.setSaving(true);
      $("#globalError").textContent = "";
      for (const input of form.elements) input.disabled = true;
      try {
        await this.api.post(url, payload, "保存失败，请稍后重试", { projectId: ownerProjectId, dbId: ownerDbId });
        this.store.clearFormDraft(this._globalDraftKey(mode), ownerProjectId);
        await this.store.loading;
        this.globalDialog.close();
        this.store.invalidateCache();
      } catch (err) {
        $("#globalError").textContent = err.message;
        return;
      } finally {
        this.store.setSaving(false);
        for (const input of form.elements) input.disabled = false;
      }
      await this.actions.load();
    };

    // Stale dialog
    $("#cancelStale").onclick = () => {
      if (this._staleItem) {
        if (this.store.isProjectReady(this._staleProjectId)) {
          this.store.clearFormDraft(this._staleDraftKey(this._staleItem), this._staleProjectId);
        } else {
          this._stashStaleDraft();
        }
      }
      this.staleDialog.close();
    };
    this.staleDialog.oncancel = e => {
      if (this.store.saving) {
        e.preventDefault();
        return;
      }
      if (this._staleItem) {
        if (this.store.isProjectReady(this._staleProjectId)) {
          this.store.clearFormDraft(this._staleDraftKey(this._staleItem), this._staleProjectId);
        } else {
          this._stashStaleDraft();
        }
      }
    };
    shortcuts($("#staleReason"), $("#staleForm"));
    $("#staleForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._staleItem) return;
      const ownerProjectId = this._staleProjectId;
      const ownerDbId = this._staleDbId || this.store.loadedDbId || "";
      if (!this.store.isProjectReady(ownerProjectId)) {
        $("#staleError").textContent = "当前项目已切换或不可用，已取消操作";
        return;
      }
      const form = e.currentTarget;
      this.store.setSaving(true);
      $("#staleError").textContent = "";
      for (const input of form.elements) input.disabled = true;
      try {
        await this.api.post(
          "/api/artifacts/freshness",
          {
            id: this._staleItem.id,
            revision: typeof this._staleBaseRevision === "number" ? this._staleBaseRevision : this._staleItem.revision,
            freshness: "stale",
            reason: $("#staleReason").value.trim(),
          },
          "标记失败，请稍后重试",
          { projectId: ownerProjectId, dbId: ownerDbId }
        );
        this.store.clearFormDraft(this._staleDraftKey(this._staleItem), ownerProjectId);
        await this.store.loading;
        this.staleDialog.close();
        this.store.invalidateCache();
      } catch (err) {
        $("#staleError").textContent = err.message;
        return;
      } finally {
        this.store.setSaving(false);
        for (const input of form.elements) input.disabled = false;
      }
      await this.actions.load();
    };

    // History dialog
    $("#closeHistory").onclick = () => this.historyDialog.close();

    $("#newReq").onclick = () => this.openNode({ type: "create" });
    $("#editNode").onclick = () => {
      const node = this.store.getSelectedNode();
      if (node) this.openNode({ type: "edit", node });
    };
    $("#deleteNode").onclick = () => {
      if (!this.store.task || this.store.saving || !this.actions.leaveEditor()) return;
      const node = this.store.getSelectedNode();
      if (node) this.openDeleteNode(node);
    };

    $("#cancelNode").onclick = () => {
      if (this._nodeMode) {
        if (this.store.isProjectReady(this._nodeMode.projectId)) {
          this.store.clearFormDraft(this._nodeDraftKey(this._nodeMode), this._nodeMode.projectId);
        } else {
          this._stashNodeDraft(this._nodeMode);
        }
      }
      this.nodeDialog.close();
    };
    this.nodeDialog.oncancel = e => {
      if (this.store.saving) {
        e.preventDefault();
        return;
      }
      if (this._nodeMode) {
        if (this.store.isProjectReady(this._nodeMode.projectId)) {
          this.store.clearFormDraft(this._nodeDraftKey(this._nodeMode), this._nodeMode.projectId);
        } else {
          this._stashNodeDraft(this._nodeMode);
        }
      }
    };
    shortcuts(this.nodeBody, $("#nodeForm"));
    $("#nodeForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._nodeMode) return;
      const ownerProjectId = this._nodeMode.projectId;
      if (!this.store.isProjectReady(ownerProjectId)) {
        $("#formError").textContent = "当前项目已切换或不可用，已取消保存";
        return;
      }
      const values = { title: $("#nodeTitle").value.trim(), body: this.nodeBody.value };
      if (!values.title) {
        $("#formError").textContent = "请填写标题";
        $("#nodeTitle").focus();
        return;
      }
      let url = "/api/requirements";
      if (this._nodeMode.type === "edit") {
        url = "/api/nodes/update";
        const status = this._nodeMode.node.status === "rejected" ? "rejected" : $("#nodeStatus").value;
        const submitRevision =
          typeof this._nodeMode.baseRevision === "number" ? this._nodeMode.baseRevision : this._nodeMode.node.revision;
        Object.assign(values, { id: this._nodeMode.node.id, revision: submitRevision, status });
      }
      const form = e.currentTarget;
      const mode = this._nodeMode;
      this.store.setSaving(true);
      for (const input of form.elements) input.disabled = true;
      let saved = null;
      try {
        const result = await this.api.post(url, values, "保存失败，请稍后再试", {
          projectId: ownerProjectId,
          dbId: mode.baseDbId || this.store.loadedDbId || "",
        });
        this.store.clearFormDraft(this._nodeDraftKey(mode), ownerProjectId);
        await this.store.loading;
        this.nodeDialog.close();
        const resetFilter = mode.type !== "edit" || mode.node.status !== values.status;
        saved = { id: result.id, modeType: mode.type, resetFilter };
      } catch (error) {
        $("#formError").textContent = error.message;
        return;
      } finally {
        this.store.setSaving(false);
        for (const input of form.elements) input.disabled = false;
      }
      this.actions.onNodeSaved(saved.id, saved.modeType, saved.resetFilter);
      await this.actions.load();
    };

    $("#cancelReject").onclick = () => {
      if (this._rejectingNode) {
        if (this.store.isProjectReady(this._rejectingProjectId)) {
          this.store.clearFormDraft(this._rejectDraftKey(this._rejectingNode), this._rejectingProjectId);
        } else {
          this._stashRejectDraft();
        }
      }
      this.rejectDialog.close();
    };
    this.rejectDialog.oncancel = e => {
      if (this.store.saving) {
        e.preventDefault();
        return;
      }
      if (this._rejectingNode) {
        if (this.store.isProjectReady(this._rejectingProjectId)) {
          this.store.clearFormDraft(this._rejectDraftKey(this._rejectingNode), this._rejectingProjectId);
        } else {
          this._stashRejectDraft();
        }
      }
    };
    shortcuts($("#rejectReason"), $("#rejectForm"));
    $("#rejectForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._rejectingNode) return;
      const ownerProjectId = this._rejectingProjectId;
      const ownerDbId = this._rejectingDbId || this.store.loadedDbId || "";
      if (!this.store.isProjectReady(ownerProjectId)) {
        $("#rejectError").textContent = "当前项目已切换或不可用，已取消操作";
        return;
      }
      const form = e.currentTarget;
      this.store.setSaving(true);
      for (const input of form.elements) input.disabled = true;
      $("#rejectError").textContent = "";
      try {
        await this.api.post(
          "/api/nodes/reject",
          {
            id: this._rejectingNode.id,
            revision: typeof this._rejectBaseRevision === "number" ? this._rejectBaseRevision : this._rejectingNode.revision,
            reason: $("#rejectReason").value.trim(),
          },
          "否决失败，请稍后重试",
          { projectId: ownerProjectId, dbId: ownerDbId }
        );
        this.store.clearFormDraft(this._rejectDraftKey(this._rejectingNode), ownerProjectId);
        await this.store.loading;
        this.rejectDialog.close();
      } catch (error) {
        $("#rejectError").textContent = error.message;
        return;
      } finally {
        this.store.setSaving(false);
        for (const input of form.elements) input.disabled = false;
      }
      this.actions.onRejected();
      await this.actions.load();
    };

    $("#guide").onclick = () => $("#help").showModal();
    $("#close").onclick = () => $("#help").close();
    $("#cancelDelete").onclick = () => this.confirmDelete.close();
    $("#deleteNow").onclick = () => {
      this.confirmDelete.close();
      const target = this._deleting;
      this._deleting = null;
      if (!target || !this.store.isProjectReady(target.projectId)) return;
      if (target.type === "node") {
        this.actions.deleteNode(target.node, target.expectedDeleted, target.projectId, target.dbId);
      } else if (target.type === "global") {
        this.actions.removeGlobalArtifact(target.item, target.projectId, target.dbId);
      } else {
        this.actions.changeComment(target.item, "delete", undefined, target.projectId, target.dbId);
      }
    };
  }
}
