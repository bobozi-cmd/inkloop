import { TaskStore } from "./store.js";

export const $ = sel => document.querySelector(sel);
export const STATUS_LABELS = { todo: "待开始", active: "进行中", done: "已完成", blocked: "受阻", rejected: "已否决" };
export const KIND_LABELS = { request: "需求", design: "设计", implementation: "实现" };
export const STAGE_HINTS = { design: "记录方案、取舍和验收条件…", implementation: "记录代码改动和验证结果…" };

export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

export function rejectedLabel(kind) {
  if (kind === "design") return "未采纳";
  if (kind === "implementation") return "已终止";
  return "已否决";
}

export function extractConclusionSummary(body, limit = 34) {
  const text = (body || "").trim();
  if (!text) return "";
  const lines = text.split("\n").map(l => l.trim()).filter(Boolean);
  const reasonLine = [...lines].reverse().find(l => /^(否决原因|终止原因|结论)[：:]/.test(l));
  const raw = (reasonLine || lines[lines.length - 1] || "").replace(/^(否决原因|终止原因|结论)[：:]\s*/, "");
  return raw.length > limit ? raw.slice(0, limit - 1).trimEnd() + "…" : raw;
}

export function pill(status, kind = "") {
  const label = status === "rejected" ? rejectedLabel(kind) : STATUS_LABELS[status];
  const p = el("span", "pill " + status, label);
  if (status === "done") p.prepend(icon("check"));
  return p;
}

export function shortcuts(area, form) {
  area.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  };
}

export class NodePanelView {
  constructor({ store, markdown, viewer, textEditor, actions }) {
    this.store = store;
    this.markdown = markdown;
    this.viewer = viewer;
    this.textEditor = textEditor;
    this.actions = actions;
    this.composerField = $("#composer textarea");
    this._activeEditor = null;
    this.store.subscribe((_store, reason) => {
      if (reason === "saving" || reason === "editing" || reason === "selection" || reason === "project" || reason === "task") {
        this.syncComposer();
      }
    });
  }

  leaveEditor() {
    if (!this._activeEditor) return true;
    const changed =
      this._activeEditor.area.value !== this._activeEditor.item.body ||
      Boolean(this._activeEditor.hasConflict);
    if (changed && !confirm("放弃未保存的评论修改？")) {
      return false;
    }
    this.store.clearCommentEditDraft(this._activeEditor.item.id, this._activeEditor.projectId);
    this._activeEditor.close();
    return true;
  }

  closeActiveEditor() {
    if (this._activeEditor) this._activeEditor.close();
  }

  suspendActiveEditor() {
    if (!this._activeEditor) return false;
    const { item, area, projectId, nodeId, baseRevision, baseDbId } = this._activeEditor;
    this.store.saveCommentEditDraft(item.id, area.value, projectId, nodeId, baseRevision, baseDbId);
    this._activeEditor.close();
    return true;
  }

  syncActiveEditorWithSnapshot(snapshot = this.store.task) {
    if (!this._activeEditor || !snapshot) return;
    const editor = this._activeEditor;
    const snapDbId = snapshot.project?.db_id || "";
    const dbReplaced = Boolean(editor.baseDbId && snapDbId && editor.baseDbId !== snapDbId);
    if (dbReplaced) {
      editor.hasConflict = true;
      editor.setNotice(
        "该项目目录的任务库已被替换，以下草稿来自旧任务库；直接保存将被拒绝以防覆盖新库，请先复制草稿再取消编辑。"
      );
      return;
    }
    const targetNode = (snapshot.nodes || []).find(n => n.id === editor.nodeId);
    const targetComment = targetNode?.comments?.find(c => c.id === editor.item.id);
    if (!targetComment) {
      editor.hasConflict = true;
      editor.setNotice("该评论已被删除或移动，以下保留你的草稿；直接保存将被拒绝，请先复制草稿再取消编辑。");
      return;
    }
    if (targetComment.revision !== editor.baseRevision) {
      editor.hasConflict = true;
      editor.showLatestBody(targetComment.body);
      editor.setNotice(
        `评论已更新（版本 ${editor.baseRevision} → ${targetComment.revision}），上方为当前最新正文；下方保留你的草稿，直接保存将被拒绝以防覆盖他人更新。`
      );
    }
  }

  syncComposer() {
    const ready = this.store.isProjectReady();
    const submit = $("#composer button[type=submit]");
    if (submit) submit.disabled = !ready || !this.composerField.value.trim() || this.store.saving || this.store.isEditing;
    const expand = $("#expandComposer");
    if (expand) expand.disabled = !ready || this.store.saving || this.store.isEditing;
    this.syncStaleDraft();
  }

  syncStaleDraft() {
    const box = $("#staleDraftBox");
    if (!box) return;
    const projectId = this.store.loadedProjectId || this.store.projectId;
    const currentDbId = this.store.loadedDbId;
    const nodeId = this.store.selectedId;
    const staleList =
      this.store.isProjectReady() && nodeId && currentDbId
        ? this.store.getStaleDrafts(nodeId, projectId, currentDbId)
        : [];
    const stale = staleList[0] || null;
    if (!stale) {
      box.hidden = true;
      box.replaceChildren();
      delete box.dataset.staleKey;
      return;
    }
    const sig = `${stale.key}:${staleList.length}:${stale.text}`;
    if (!box.hidden && box.dataset.staleKey === sig) return;
    box.dataset.staleKey = sig;
    box.hidden = false;
    const head = el("div", "staleDraftHead");
    const msg = el(
      "span",
      "",
      staleList.length > 1
        ? `原任务库已被替换，以下为最近 1 份旧草稿（共 ${staleList.length} 份，已隔离保留不会发送到当前新库）：`
        : "原任务库已被替换，以下旧草稿已隔离保留（不会发送到当前新库）："
    );
    const actions = el("div", "staleDraftActions");
    const copyBtn = el("button", "", "复制");
    copyBtn.type = "button";
    copyBtn.onclick = async () => {
      try {
        await navigator.clipboard?.writeText(stale.text);
        copyBtn.textContent = "已复制";
      } catch {
        area.select();
      }
    };
    const clearBtn = el("button", "", "清除旧草稿");
    clearBtn.type = "button";
    clearBtn.onclick = () => {
      this.store.clearDraftByKey(stale.key);
      this.syncStaleDraft();
    };
    actions.append(copyBtn, clearBtn);
    head.append(msg, actions);
    const area = el("textarea", "staleDraftText");
    area.readOnly = true;
    area.value = stale.text;
    area.setAttribute("aria-label", "旧任务库评论草稿");
    box.replaceChildren(head, area);
  }

  createNodeCard(node, matches, bound, onSelect, foldOptions = null) {
    const fold = foldOptions || {};
    if (fold.isDeadCapsule) {
      const cap = el("button", "node deadCapsule rejected");
      cap.type = "button";
      cap.setAttribute("aria-pressed", String(node.id === this.store.selectedId));
      cap.dataset.nodeId = node.id;
      cap.dataset.group = node.requirement_id || node.id;
      cap.dataset.rejected = "1";
      const conclusion = extractConclusionSummary(node.body);
      cap.title = `${node.id} ${node.title}（${rejectedLabel(node.kind)}${conclusion ? " · " + conclusion : ""}）`;
      cap.append(el("span", "deadX", "✕"), el("span", "id", node.id), el("span", "deadTitle", node.title));
      if (conclusion) cap.append(el("span", "deadSummary", conclusion));
      const pending = node.comments.filter(c => c.pending).length;
      if (pending) cap.append(el("span", "pendingMini", `${pending} 待回复`));
      cap.onclick = () => onSelect(node.id);
      return cap;
    }

    const item = el("div", "node " + node.status + (fold.isCollapsed ? " isCollapsed" : ""));
    item.setAttribute("role", "button");
    item.tabIndex = 0;
    item.setAttribute("aria-pressed", String(node.id === this.store.selectedId));
    item.dataset.nodeId = node.id;
    item.dataset.group = node.requirement_id || node.id;
    item.dataset.bound = bound ? "1" : "0";
    item.dataset.rejected = node.status === "rejected" ? "1" : "0";
    const head = el("span", "row");
    head.append(el("span", "id", node.id), pill(node.status, node.kind));
    const meta = el("span", "meta");
    meta.append(icon("bubble"), node.comments.length + " 条评论");
    const pending = node.comments.filter(c => c.pending).length;
    if (pending) meta.append(el("span", "waiting", pending + " 条待回复"));
    if (node.kind !== "node") {
      item.classList.add("flowCard");
      const leftHead = el("span", "inline cardKindWrap");
      leftHead.append(el("span", "stageLabel " + node.kind, KIND_LABELS[node.kind]));
      const rightHead = el("span", "inline cardRightWrap");
      if (fold.canFocus && fold.onFocus) {
        const focusBtn = el("button", "cardFocusBtn");
        focusBtn.type = "button";
        focusBtn.title = "下钻聚焦此分支子图";
        focusBtn.setAttribute("aria-label", "下钻聚焦 " + node.id);
        focusBtn.append(icon("focus"));
        focusBtn.onclick = e => {
          e.stopPropagation();
          fold.onFocus(node.id);
        };
        rightHead.append(focusBtn);
      }
      rightHead.append(pill(node.status, node.kind));
      head.replaceChildren(leftHead, rightHead);
      const tally = el("span", "tally");
      tally.append(icon("bubble"), String(node.comments.length));
      if (pending) tally.append(el("span", "waiting", pending + " 待回复"));
      meta.replaceChildren(el("span", "id", node.id), tally);
      item.title = node.title;
    } else if (fold.canFocus && fold.onFocus) {
      const rightHead = el("span", "inline cardRightWrap");
      const focusBtn = el("button", "cardFocusBtn");
      focusBtn.type = "button";
      focusBtn.title = "下钻聚焦此分支子图";
      focusBtn.setAttribute("aria-label", "下钻聚焦 " + node.id);
      focusBtn.append(icon("focus"));
      focusBtn.onclick = e => {
        e.stopPropagation();
        fold.onFocus(node.id);
      };
      rightHead.append(focusBtn, pill(node.status, node.kind));
      head.replaceChildren(el("span", "id", node.id), rightHead);
    }
    if (!matches) item.classList.add("dim");
    const artifacts = node.artifacts || [];
    if (artifacts.length) {
      const count = el("span", "artifactCount");
      count.append(icon("clip"), String(artifacts.length));
      count.title = artifacts.length + " 件产物";
      (meta.querySelector(".tally") || meta).append(count);
    }
    item.append(head, el("strong", "", node.title), meta);

    if (Array.isArray(fold.collapsedSources) && fold.collapsedSources.length && fold.onExpandSources) {
      const srcBtn = el(
        "button",
        "foldSourceChip",
        `← +${fold.collapsedSources.length} 折叠来源（${fold.collapsedSources.join(", ")}）`
      );
      srcBtn.type = "button";
      srcBtn.title = "点击展开被折叠的上游分支";
      srcBtn.onclick = e => {
        e.stopPropagation();
        fold.onExpandSources(fold.collapsedSources);
      };
      item.append(srcBtn);
    }

    if (Array.isArray(fold.hiddenExternalSources) && fold.hiddenExternalSources.length && fold.onExpandExternal) {
      const extRow = el("div", "hiddenExtRow");
      const extEntries = fold.hiddenExternalSources.map(extId => ({
        id: extId,
        isPool: this.store.getNodeView(extId) === "pool",
      }));
      const allPool = extEntries.every(e => e.isPool);
      const anyPool = extEntries.some(e => e.isPool);
      const labelText = allPool ? "← 需求池上游" : anyPool ? "← 外部来源" : "← 外部来源已收起";
      extRow.append(el("span", "hiddenExtLabel", labelText));
      for (const entry of extEntries) {
        const extBtn = el("button", "hiddenExtChip", entry.isPool ? `${entry.id} · 需求池 ↗` : entry.id);
        extBtn.type = "button";
        extBtn.title = entry.isPool
          ? `外部上游 ${entry.id} 位于需求池，点击前往需求池查看`
          : `点击在任务图展开外部上游节点 ${entry.id}`;
        extBtn.onclick = e => {
          e.stopPropagation();
          fold.onExpandExternal(entry.id, node.id);
        };
        extRow.append(extBtn);
      }
      item.append(extRow);
    }

    if (fold.hasOutgoing && fold.onToggleFold) {
      const hasHidden = fold.hiddenCount > 0;
      const badgeLabel = fold.isCollapsed ? (hasHidden ? `+${fold.hiddenCount}` : "›") : "−";
      const badge = el(
        "button",
        "nodeFoldBadge" + (fold.isCollapsed ? " collapsed" : "") + (fold.hasPendingHidden ? " hasPending" : ""),
        badgeLabel
      );
      badge.type = "button";
      badge.setAttribute("aria-expanded", String(!fold.isCollapsed));
      badge.title = fold.isCollapsed
        ? hasHidden
          ? `原位展开下游（隐藏 ${fold.hiddenCount} 个节点${fold.hasPendingHidden ? " · 含待回复" : ""}）`
          : "展开此分支连线（下游汇聚节点仍由其他分支保持可见）"
        : "原位收起下游分支";
      badge.onclick = e => {
        e.stopPropagation();
        fold.onToggleFold(node.id);
      };
      item.append(badge);
    }

    item.onclick = e => {
      if (e.target.closest("button")) return;
      onSelect(node.id);
    };
    item.onkeydown = e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        onSelect(node.id);
      }
    };
    if (fold.canFocus && fold.onFocus) {
      item.ondblclick = e => {
        if (e.target.closest("button")) return;
        fold.onFocus(node.id);
      };
    }
    return item;
  }

  _operationBtn(comment, name, symbol, callback) {
    const button = el("button", symbol === "trash" ? "remove" : "");
    button.type = "button";
    button.title = name;
    button.setAttribute("aria-label", name + (comment.id ? " " + comment.id : ""));
    button.append(icon(symbol));
    button.onclick = () => {
      if (!this.store.saving && this.leaveEditor()) callback();
    };
    return button;
  }

  _startInlineEdit(item, textEl, opsEl, { initialBody = null, baseRevision = null, baseDbId = "" } = {}) {
    const ownerProjectId = this.store.loadedProjectId || this.store.projectId;
    const currentDbId = this.store.loadedDbId || "";
    const ownerDbId = baseDbId || currentDbId;
    const ownerNodeId = this.store.selectedId;
    const effectiveRevision = typeof baseRevision === "number" ? baseRevision : item.revision;
    const dbReplaced = Boolean(ownerDbId && currentDbId && ownerDbId !== currentDbId);
    const hasConflict = dbReplaced || effectiveRevision !== item.revision;
    const submitItem = { ...item, revision: effectiveRevision };

    const form = el("form", "editor");
    const area = el("textarea");
    const buttons = el("div", "buttons");
    area.setAttribute("aria-label", "编辑评论 " + item.id);
    area.maxLength = 8000;
    area.required = true;
    area.value = initialBody != null ? initialBody : item.body;
    const expand = el("button", "subtleIconBtn", "放大编辑");
    expand.type = "button";
    expand.prepend(icon("expand"));
    expand.onclick = () => {
      this.textEditor.open({
        title: "编辑评论 · " + item.id,
        value: area.value,
        placeholder: "支持 Markdown 语法…",
        maxLength: 8000,
        submitLabel: "保存修改",
        projectId: ownerProjectId,
        dbId: ownerDbId,
        nodeId: ownerNodeId,
        commentId: item.id,
        onSuspend: val => {
          if (this._activeEditor?.item.id === item.id) {
            this._activeEditor.area.value = val;
          } else {
            area.value = val;
          }
          this.store.saveCommentEditDraft(item.id, val, ownerProjectId, ownerNodeId, effectiveRevision, ownerDbId);
        },
        onApply: val => {
          if (
            this.store.projectId !== ownerProjectId ||
            !this._activeEditor ||
            this._activeEditor.item.id !== item.id
          ) {
            this.store.saveCommentEditDraft(item.id, val, ownerProjectId, ownerNodeId, effectiveRevision, ownerDbId);
            return;
          }
          const activeArea = this._activeEditor.area;
          activeArea.value = val;
          activeArea.dispatchEvent(new Event("input"));
          activeArea.focus();
        },
        onSubmit: async val => {
          if (
            !this.store.isProjectReady(ownerProjectId) ||
            !this._activeEditor ||
            this._activeEditor.item.id !== item.id
          ) {
            this.store.saveCommentEditDraft(item.id, val, ownerProjectId, ownerNodeId, effectiveRevision, ownerDbId);
            return;
          }
          const activeArea = this._activeEditor.area;
          activeArea.value = val;
          activeArea.dispatchEvent(new Event("input"));
          if (!this.store.saving && val.trim()) {
            const activeSave = activeArea.closest("form")?.querySelector("button.primary");
            const activeCancel = activeArea.closest("form")?.querySelector("button:not(.primary):not(.ghost)");
            if (activeSave) activeSave.disabled = true;
            if (activeCancel) activeCancel.disabled = true;
            activeArea.readOnly = true;
            await this.actions.changeComment(submitItem, "edit", val, ownerProjectId, ownerDbId);
            if (activeSave) activeSave.disabled = !activeArea.value.trim() || !this.store.isProjectReady(ownerProjectId);
            if (activeCancel) activeCancel.disabled = false;
            activeArea.readOnly = false;
          }
        },
      });
    };
    const cancel = el("button", "", "取消");
    const save = el("button", "primary", "保存");
    cancel.type = "button";
    save.disabled = !area.value.trim() || !this.store.isProjectReady(ownerProjectId);
    buttons.append(expand, cancel, save);
    let noticeEl = null;
    const setNotice = msg => {
      if (!noticeEl) {
        noticeEl = el("div", "warning", msg);
        noticeEl.setAttribute("role", "alert");
        form.prepend(noticeEl);
      } else {
        noticeEl.textContent = msg;
      }
    };
    const showLatestBody = latestBody => {
      this.markdown.renderInto(textEl, latestBody, {
        task: this.store.task,
        onOpenArtifact: art => this.viewer.openArtifact(art),
      });
      textEl.hidden = false;
    };
    form.append(area, buttons);
    if (dbReplaced) {
      setNotice("该项目目录的任务库已被替换，以下草稿来自旧任务库；直接保存将被拒绝以防覆盖新库，请先复制草稿再取消编辑。");
    } else if (effectiveRevision !== item.revision) {
      setNotice(
        `评论已更新（版本 ${effectiveRevision} → ${item.revision}），上方为当前最新正文；下方保留你的草稿，直接保存将被拒绝以防覆盖他人更新。`
      );
    }
    textEl.hidden = !hasConflict;
    opsEl.hidden = true;
    textEl.after(form);
    this._activeEditor = {
      area,
      item,
      projectId: ownerProjectId,
      nodeId: ownerNodeId,
      baseRevision: effectiveRevision,
      baseDbId: ownerDbId,
      hasConflict,
      setNotice,
      showLatestBody,
      close: () => {
        form.remove();
        textEl.hidden = opsEl.hidden = false;
        this._activeEditor = null;
        this.store.setEditing(false);
      },
    };
    this.store.setEditing(true);
    cancel.onclick = () => {
      if (!this.store.saving) {
        this.store.clearCommentEditDraft(item.id, ownerProjectId);
        this._activeEditor?.close();
        this.actions.load();
      }
    };
    form.onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !area.value.trim()) return;
      save.disabled = cancel.disabled = area.readOnly = true;
      await this.actions.changeComment(submitItem, "edit", area.value, ownerProjectId, ownerDbId);
      save.disabled = cancel.disabled = area.readOnly = false;
    };
    shortcuts(area, form);
    area.focus();
    area.setSelectionRange(area.value.length, area.value.length);
    area.oninput = () => {
      save.disabled = !area.value.trim() || !this.store.isProjectReady(ownerProjectId);
    };
  }

  _renderMessage(item, isAI = false, parentId = "") {
    const div = el("div", isAI ? "reply" : "thread");
    if (!isAI && item.id) div.dataset.commentId = item.id;
    const by = el("div", "by");
    const avatar = el("span", "avatar");
    avatar.append(icon(isAI ? "ai" : "person"));
    const stamp = new Date(item.created);
    const time = el(
      "time",
      "",
      stamp.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })
    );
    time.title = stamp.toLocaleString();
    by.append(avatar, el("b", "", isAI ? "AI" : "我"), time);

    const textEl = el("div", "md commentBody");
    this.markdown.renderInto(textEl, item.body, {
      task: this.store.task,
      onOpenArtifact: art => this.viewer.openArtifact(art),
    });
    div.append(by, textEl);

    if (isAI) {
      const ops = el("div", "ops");
      const expandBtn = el("button", "", "");
      expandBtn.type = "button";
      expandBtn.title = "放大查看";
      expandBtn.setAttribute("aria-label", "放大查看 AI 回复");
      expandBtn.append(icon("expand"));
      expandBtn.onclick = () =>
        this.viewer.openMarkdownDocument({
          title: (parentId ? parentId + " · " : "") + "AI 回复",
          subtitle: stamp.toLocaleString("zh-CN"),
          badge: "AI 回复",
          markdown: item.body,
        });
      ops.append(expandBtn);
      by.append(ops);
      return div;
    }

    const ops = el("div", "ops");
    ops.append(
      this._operationBtn(item, "放大查看", "expand", () =>
        this.viewer.openMarkdownDocument({
          title: "评论 · " + item.id,
          subtitle: stamp.toLocaleString("zh-CN"),
          badge: "评论",
          markdown: item.body,
        })
      ),
      this._operationBtn(item, "编辑", "edit", () => this._startInlineEdit(item, textEl, ops)),
      this._operationBtn(
        item,
        item.resolved ? "重新打开" : "标记已解决",
        item.resolved ? "reopen" : "resolve",
        () => this.actions.changeComment(item, item.resolved ? "reopen" : "resolve")
      ),
      this._operationBtn(item, "删除", "trash", () => this.actions.openDeleteComment(item))
    );
    by.append(ops);
    const statusText = item.resolved ? "已解决" : item.pending ? "待回复" : "已回复";
    if (item.pending) div.classList.add("pendingThread");
    const info = el("div", "info", item.id + " · " + statusText + (item.edited ? " · 已编辑" : ""));
    div.append(info, ...item.replies.map(r => this._renderMessage(r, true, item.id)));
    return div;
  }

  render(current, group) {
    $("#name").textContent = current.title;
    $("#ref").textContent = current.id;
    $("#nodeArtifacts span").textContent = (current.artifacts || []).length;

    const bodyEl = $("#body");
    if (current.body) {
      bodyEl.classList.remove("placeholder");
      this.markdown.renderInto(bodyEl, current.body, {
        task: this.store.task,
        onOpenArtifact: art => this.viewer.openArtifact(art),
      });
    } else {
      bodyEl.classList.add("placeholder");
      bodyEl.textContent = STAGE_HINTS[current.kind] ? "点击右上角的铅笔，" + STAGE_HINTS[current.kind] : "";
    }

    const expandBody = $("#expandBody");
    if (expandBody) {
      expandBody.disabled = !current.body;
      expandBody.onclick = () => {
        if (current.body) this.actions.openNodeReader(current);
      };
    }

    $("#kind").hidden = current.kind === "node";
    $("#kind").className = "stageLabel " + current.kind;
    $("#kind").textContent = KIND_LABELS[current.kind] || "";

    const rootNode = group[0];
    const parents = Array.isArray(current.parents) && current.parents.length
      ? current.parents
      : current.parent_id
      ? [current.parent_id]
      : [];
    const ctxParts = [];
    if (rootNode && rootNode !== current) ctxParts.push("所属 · " + rootNode.id + " " + rootNode.title);
    if (parents.length) ctxParts.push("上游 · " + parents.join(", "));
    $("#context").hidden = ctxParts.length === 0;
    $("#context").textContent = ctxParts.join(" ｜ ");

    const activeDesign = group.find(n => n.kind === "design" && n.status !== "rejected");
    const activeImpl = group.find(n => n.kind === "implementation" && n.status !== "rejected");
    const actionsEl = $("#stageActions");
    actionsEl.replaceChildren();
    const addAction = (text, cls, handler) => {
      const btn = el("button", cls, text);
      btn.type = "button";
      btn.onclick = handler;
      actionsEl.append(btn);
    };
    const groupBound = TaskStore.isGroupBound(group);
    if (current.status === "rejected") {
      addAction("重新打开", "stageBtn", () => this.actions.reopenNode(current));
    } else if (rootNode.status !== "rejected") {
      if (activeDesign && !groupBound) {
        addAction("纳入当前任务", "stageBtn bindBtn", () => this.actions.toggleBind(current, true));
      }
      if (groupBound && rootNode.kind === "request" && !activeImpl) {
        addAction("移出任务", "stageBtn subtleBtn", () => this.actions.toggleBind(current, false));
      }
      if (current.kind === "request") {
        addAction("否决需求", "stageBtn rejectBtn", () => this.actions.openReject(current));
      } else if (current.kind === "design") {
        addAction("标记未采纳", "stageBtn rejectBtn", () => this.actions.openReject(current));
      } else if (current.kind === "implementation") {
        addAction("终止此实现分支", "stageBtn rejectBtn", () => this.actions.openReject(current));
      }
    }
    const { readyToComplete, hasUnfinishedBranches } = this.store.getGroupDeliveryFlags(group);
    if (current === rootNode && readyToComplete) {
      actionsEl.append(el("span", "deliveryHint ready", "全部实现已完成，可显式确认交付"));
    } else if (current === rootNode && hasUnfinishedBranches) {
      actionsEl.append(el("span", "deliveryHint warn", "仍有未完成分支，请核对"));
    }
    actionsEl.hidden = actionsEl.children.length === 0;
    $("#status").replaceChildren(pill(current.status, current.kind));

    const open = current.comments.filter(c => !c.resolved).length;
    $("#count").textContent = open;
    $("#resolvedCount").textContent = current.comments.length - open;
    $("#openTab").setAttribute("aria-pressed", String(!this.store.resolvedTab));
    $("#resolvedTab").setAttribute("aria-pressed", String(this.store.resolvedTab));
    const comments = current.comments.filter(c => c.resolved === this.store.resolvedTab);
    $("#threads").replaceChildren(...comments.map(c => this._renderMessage(c)));
    if (!this._activeEditor) {
      const pendingEdit = this.store.getPendingCommentEdit(this.store.loadedProjectId || this.store.projectId, current.id);
      if (pendingEdit) {
        const targetComment = comments.find(c => c.id === pendingEdit.commentId);
        if (targetComment) {
          const threadEl = [...$("#threads").children].find(node => node.dataset.commentId === targetComment.id);
          const textEl = threadEl?.querySelector(":scope > .commentBody");
          const opsEl = threadEl?.querySelector(":scope > .by > .ops");
          if (textEl && opsEl) {
            this._startInlineEdit(targetComment, textEl, opsEl, {
              initialBody: pendingEdit.body,
              baseRevision: pendingEdit.baseRevision,
              baseDbId: pendingEdit.baseDbId || "",
            });
          }
        }
      }
    }
    $("#empty").hidden = comments.length > 0;
    $("#empty strong").textContent = this.store.resolvedTab ? "还没有已解决的讨论" : "暂无进行中的讨论";
    $("#empty p").textContent = this.store.resolvedTab
      ? "标记为已解决的讨论会保留在这里。"
      : "AI 下次读取任务时，会看到你在这里的留言。";
    $("#example").textContent = "./inkloop update " + current.id + " --status done";
  }
}
