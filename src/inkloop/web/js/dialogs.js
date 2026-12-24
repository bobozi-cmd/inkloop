import { MarkdownRenderer } from "./markdown.js";
import { $, KIND_LABELS, STAGE_HINTS, el, icon, shortcuts } from "./panel.js";
import { STAGE_ORDER } from "./store.js";
import { guessArtifactIcon } from "./viewer.js";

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
    this.rejectDialog = $("#rejectDialog");
    this.confirmDelete = $("#confirmDelete");

    this._nodeMode = null;
    this._artifactTarget = null;
    this._rejectingNode = null;
    this._deleting = null;

    this._bindEvents();
  }

  isBlocking() {
    return this.confirmDelete.open || this.rejectDialog.open || this.nodeDialog.open;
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
    if (!this.store.task || this.store.saving || !this.actions.leaveEditor()) return;
    this._nodeMode = mode;
    this._setNodeExpanded(false);
    this._setNodePreviewMode(false);
    const preview = $("#flowPreview");
    preview.replaceChildren();
    if (mode.type === "edit") {
      const node = mode.node;
      $("#nodeHeading").textContent = "编辑" + (KIND_LABELS[node.kind] || "节点");
      preview.hidden = true;
      $("#nodeTitle").value = node.title;
      this.nodeBody.value = node.body;
      this.nodeBody.maxLength = Math.max(8000, node.body.length);
      this.nodeBody.placeholder = STAGE_HINTS[node.kind] || "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = node.status === "rejected";
      $("#nodeStatus").value = node.status === "rejected" ? "todo" : node.status;
      $("#submitNode").textContent = "保存修改";
    } else {
      $("#nodeHeading").textContent = "新建需求";
      preview.hidden = false;
      preview.append(el("span", "stageLabel request", "需求"));
      $("#nodeTitle").value = "";
      this.nodeBody.value = "";
      this.nodeBody.maxLength = 8000;
      this.nodeBody.placeholder = "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = true;
      $("#submitNode").textContent = "创建需求";
    }
    $("#formError").textContent = "";
    this.nodeDialog.showModal();
  }

  openArtifacts(target) {
    if (!this.store.task || this.store.saving || !this.actions.leaveEditor()) return;
    this._artifactTarget = target;
    this.artifactInput.value = $("#artifactError").textContent = "";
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
      this._artifactTarget === "task" ? "任务产物" : this._artifactTarget + " · 节点产物";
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
    $("#artifactInfo").textContent = "点击本地文件在线预览，点击网络链接直接跳转；移除关联不会删除原文件。";
  }

  async _changeArtifact(url, data) {
    if (this.store.saving) return;
    this.store.saving = true;
    $("#artifactError").textContent = "";
    const controls = this.artifactDialog.querySelectorAll("button,input");
    for (const input of controls) input.disabled = true;
    try {
      await this.api.post(url, data, "更新失败");
      if (data.location) this.artifactInput.value = "";
      await this.store.loading;
      this.store.invalidateCache();
    } catch (err) {
      $("#artifactError").textContent = err.message;
      return;
    } finally {
      this.store.saving = false;
      for (const input of controls) input.disabled = false;
    }
    await this.actions.load();
    this.artifactInput.focus();
  }

  openReject(node) {
    if (!this.store.task || this.store.saving || !this.actions.leaveEditor()) return;
    this._rejectingNode = node;
    const isReq = node.kind === "request";
    $("#rejectTitle").textContent = isReq ? "否决这条需求？" : "否决当前设计？";
    $("#rejectText").textContent = isReq
      ? "否决后，" + node.id + " 及关联阶段都会标记为「已否决」并移出当前任务，不再计入任务进度。后续可随时重新打开。"
      : "仅否决 " + node.id + " 这套设计方案，需求本身保持有效，后续可重新给出新设计。";
    $("#rejectReason").value = "";
    $("#rejectError").textContent = "";
    this.rejectDialog.showModal();
  }

  openDeleteComment(item) {
    this._deleting = { type: "comment", item };
    $("#deleteTitle").textContent = "删除这条评论？";
    $("#deleteText").textContent =
      item.id + " 和它的所有回复都会从任务中移除。需要恢复时可运行 ./inkloop restore " + item.id + "。";
    this.confirmDelete.showModal();
  }

  openDeleteNode(node) {
    const downstream =
      node.requirement_id && node.kind !== "implementation" && node.status !== "rejected"
        ? this.store.task.nodes
            .filter(
              n =>
                n.requirement_id === node.requirement_id &&
                n.id !== node.id &&
                (node.id === node.requirement_id || n.kind === "implementation")
            )
            .sort((a, b) => STAGE_ORDER.indexOf(a.kind) - STAGE_ORDER.indexOf(b.kind))
        : [];
    this._deleting = { type: "node", node };
    $("#deleteTitle").textContent = "删除这个节点？";
    $("#deleteText").textContent = downstream.length
      ? node.id +
        " 以及下游节点 " +
        downstream.map(n => n.id).join("、") +
        " 和它们的评论都会从任务中移除。需要恢复时可运行 ./inkloop restore " +
        node.id +
        "。"
      : node.id + "（" + node.title + "）及其评论都会从任务中移除。需要恢复时可运行 ./inkloop restore " + node.id + "。";
    this.confirmDelete.showModal();
  }

  _bindEvents() {
    this.expandNodeBtn.onclick = () => this._setNodeExpanded(!this.nodeDialog.classList.contains("expanded"));
    this.nodeEditTab.onclick = () => this._setNodePreviewMode(false);
    this.nodePreviewTab.onclick = () => this._setNodePreviewMode(true);

    $("#taskArtifacts").onclick = () => this.openArtifacts("task");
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

    $("#cancelNode").onclick = () => this.nodeDialog.close();
    this.nodeDialog.oncancel = e => {
      if (this.store.saving) e.preventDefault();
    };
    shortcuts(this.nodeBody, $("#nodeForm"));
    $("#nodeForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._nodeMode) return;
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
        Object.assign(values, { id: this._nodeMode.node.id, revision: this._nodeMode.node.revision, status });
      }
      const form = e.currentTarget;
      this.store.saving = true;
      for (const input of form.elements) input.disabled = true;
      try {
        const result = await this.api.post(url, values, "保存失败，请稍后再试");
        await this.store.loading;
        this.nodeDialog.close();
        const resetFilter = this._nodeMode.type !== "edit" || this._nodeMode.node.status !== values.status;
        this.actions.onNodeSaved(result.id, this._nodeMode.type, resetFilter);
      } catch (error) {
        $("#formError").textContent = error.message;
        return;
      } finally {
        this.store.saving = false;
        for (const input of form.elements) input.disabled = false;
      }
      await this.actions.load();
    };

    $("#cancelReject").onclick = () => this.rejectDialog.close();
    this.rejectDialog.oncancel = e => {
      if (this.store.saving) e.preventDefault();
    };
    shortcuts($("#rejectReason"), $("#rejectForm"));
    $("#rejectForm").onsubmit = async e => {
      e.preventDefault();
      if (this.store.saving || !this._rejectingNode) return;
      const form = e.currentTarget;
      this.store.saving = true;
      for (const input of form.elements) input.disabled = true;
      $("#rejectError").textContent = "";
      try {
        await this.api.post(
          "/api/nodes/reject",
          {
            id: this._rejectingNode.id,
            revision: this._rejectingNode.revision,
            reason: $("#rejectReason").value.trim(),
          },
          "否决失败，请稍后重试"
        );
        await this.store.loading;
        this.rejectDialog.close();
        this.actions.onRejected();
      } catch (error) {
        $("#rejectError").textContent = error.message;
        return;
      } finally {
        this.store.saving = false;
        for (const input of form.elements) input.disabled = false;
      }
      await this.actions.load();
    };

    $("#guide").onclick = () => $("#help").showModal();
    $("#close").onclick = () => $("#help").close();
    $("#cancelDelete").onclick = () => this.confirmDelete.close();
    $("#deleteNow").onclick = () => {
      this.confirmDelete.close();
      if (!this._deleting) return;
      if (this._deleting.type === "node") this.actions.deleteNode(this._deleting.node);
      else this.actions.changeComment(this._deleting.item, "delete");
    };
  }
}
