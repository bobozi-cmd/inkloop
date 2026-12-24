import { postJson } from "./api.js";
import { isWebUrl, renderMarkdownInto } from "./markdown.js";
import { $, el, hints, icon, kinds, leaveEditor, shortcuts, stageOrder } from "./panel.js";
import { guessArtifactIcon } from "./viewer.js";

export function initDialogs(state, callbacks) {
  const nodeDialog = $("#nodeDialog");
  const expandNodeBtn = $("#expandNodeDialog");
  const nodeBody = $("#nodeBody");
  const nodeBodyPreview = $("#nodeBodyPreview");
  const nodeEditTab = $("#nodeBodyEditTab");
  const nodePreviewTab = $("#nodeBodyPreviewTab");

  const artifactDialog = $("#artifactDialog");
  const artifactInput = $("#artifactInput");
  const rejectDialog = $("#rejectDialog");
  const confirmDelete = $("#confirmDelete");
  let dialogMode = null;
  let artifactTarget = null;
  let rejectingNode = null;
  let deleting = null;

  function setNodeExpanded(expanded) {
    nodeDialog.classList.toggle("expanded", expanded);
    expandNodeBtn.title = expanded ? "还原窗口" : "放大编辑";
    expandNodeBtn.setAttribute("aria-label", expanded ? "还原窗口" : "放大编辑");
    expandNodeBtn.replaceChildren(icon(expanded ? "shrink" : "expand"));
  }

  function setNodePreviewMode(preview) {
    nodeEditTab.setAttribute("aria-pressed", String(!preview));
    nodePreviewTab.setAttribute("aria-pressed", String(preview));
    nodeBody.hidden = preview;
    nodeBodyPreview.hidden = !preview;
    if (preview) {
      if (nodeBody.value.trim()) {
        renderMarkdownInto(nodeBodyPreview, nodeBody.value, {
          task: state.task,
          onOpenArtifact: callbacks.openArtifact,
        });
      } else {
        nodeBodyPreview.replaceChildren(el("p", "mdEmpty", "暂无说明可预览"));
      }
    } else {
      nodeBody.focus();
    }
  }

  function openNodeDialog(mode) {
    if (!state.task || state.saving || !leaveEditor(state)) return;
    dialogMode = mode;
    setNodeExpanded(false);
    setNodePreviewMode(false);
    const preview = $("#flowPreview");
    preview.replaceChildren();
    if (mode.type === "edit") {
      const node = mode.node;
      $("#nodeHeading").textContent = "编辑" + (kinds[node.kind] || "节点");
      preview.hidden = true;
      $("#nodeTitle").value = node.title;
      nodeBody.value = node.body;
      nodeBody.maxLength = Math.max(8000, node.body.length);
      nodeBody.placeholder = hints[node.kind] || "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = node.status === "rejected";
      $("#nodeStatus").value = node.status === "rejected" ? "todo" : node.status;
      $("#submitNode").textContent = "保存修改";
    } else {
      $("#nodeHeading").textContent = "新建需求";
      preview.hidden = false;
      preview.append(el("span", "stageLabel request", "需求"));
      $("#nodeTitle").value = "";
      nodeBody.value = "";
      nodeBody.maxLength = 8000;
      nodeBody.placeholder = "描述使用场景、目标或验收条件（支持 Markdown）…";
      $("#nodeState").hidden = true;
      $("#submitNode").textContent = "创建需求";
    }
    $("#formError").textContent = "";
    nodeDialog.showModal();
  }

  function openArtifacts(target) {
    if (!state.task || state.saving || !leaveEditor(state)) return;
    artifactTarget = target;
    artifactInput.value = $("#artifactError").textContent = "";
    artifactDialog.showModal();
    renderArtifacts();
  }

  function renderArtifacts() {
    if (!artifactDialog.open || !state.task) return;
    const owner = artifactTarget === "task" ? state.task : state.task.nodes.find(n => n.id === artifactTarget);
    if (!owner) {
      artifactDialog.close();
      return;
    }
    $("#artifactTitle").textContent = artifactTarget === "task" ? "任务产物" : artifactTarget + " · 节点产物";
    $("#artifactOwner").textContent = owner.title;
    const list = $("#artifactList");
    list.replaceChildren();
    const items = owner.artifacts || [];
    if (!items.length) {
      list.append(el("div", "artifactEmpty", "尚未关联产物。可输入项目相对路径（如 docs/design.md）或 https:// 链接。"));
    }
    for (const item of items) {
      const row = el("div", "row artifactRow");
      const web = isWebUrl(item.location);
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
        link.onclick = () => callbacks.openArtifact(item);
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
      remove.onclick = () => changeArtifact("/api/artifacts/remove", { id: item.id });
      ops.append(remove);
      row.append(link, ops);
      list.append(row);
    }
    $("#artifactInfo").textContent = "点击本地文件在线预览，点击网络链接直接跳转；移除关联不会删除原文件。";
  }

  async function changeArtifact(url, data) {
    if (state.saving) return;
    state.saving = true;
    $("#artifactError").textContent = "";
    const controls = artifactDialog.querySelectorAll("button,input");
    for (const input of controls) input.disabled = true;
    try {
      await postJson(url, state.task.token, data, "更新失败");
      if (data.location) artifactInput.value = "";
      await state.loading;
      state.previous = null;
    } catch (err) {
      $("#artifactError").textContent = err.message;
      return;
    } finally {
      state.saving = false;
      for (const input of controls) input.disabled = false;
    }
    await callbacks.load();
    artifactInput.focus();
  }

  function openRejectDialog(node) {
    if (!state.task || state.saving || !leaveEditor(state)) return;
    rejectingNode = node;
    const isReq = node.kind === "request";
    $("#rejectTitle").textContent = isReq ? "否决这条需求？" : "否决当前设计？";
    $("#rejectText").textContent = isReq
      ? "否决后，" + node.id + " 及关联阶段都会标记为「已否决」并移出当前任务，不再计入任务进度。后续可随时重新打开。"
      : "仅否决 " + node.id + " 这套设计方案，需求本身保持有效，后续可重新给出新设计。";
    $("#rejectReason").value = "";
    $("#rejectError").textContent = "";
    rejectDialog.showModal();
  }

  function openDeleteComment(item) {
    deleting = { type: "comment", item };
    $("#deleteTitle").textContent = "删除这条评论？";
    $("#deleteText").textContent =
      item.id + " 和它的所有回复都会从任务中移除。需要恢复时可运行 ./inkloop restore " + item.id + "。";
    confirmDelete.showModal();
  }

  function openDeleteNode(node) {
    const downstream =
      node.requirement_id && node.kind !== "implementation" && node.status !== "rejected"
        ? state.task.nodes
            .filter(
              n =>
                n.requirement_id === node.requirement_id &&
                n.id !== node.id &&
                (node.id === node.requirement_id || n.kind === "implementation")
            )
            .sort((a, b) => stageOrder.indexOf(a.kind) - stageOrder.indexOf(b.kind))
        : [];
    deleting = { type: "node", node };
    $("#deleteTitle").textContent = "删除这个节点？";
    $("#deleteText").textContent = downstream.length
      ? node.id +
        " 以及下游节点 " +
        downstream.map(n => n.id).join("、") +
        " 和它们的评论都会从任务中移除。需要恢复时可运行 ./inkloop restore " +
        node.id +
        "。"
      : node.id + "（" + node.title + "）及其评论都会从任务中移除。需要恢复时可运行 ./inkloop restore " + node.id + "。";
    confirmDelete.showModal();
  }

  expandNodeBtn.onclick = () => setNodeExpanded(!nodeDialog.classList.contains("expanded"));
  nodeEditTab.onclick = () => setNodePreviewMode(false);
  nodePreviewTab.onclick = () => setNodePreviewMode(true);

  $("#taskArtifacts").onclick = () => openArtifacts("task");
  $("#nodeArtifacts").onclick = () => openArtifacts(state.selected);
  $("#closeArtifacts").onclick = () => artifactDialog.close();
  artifactDialog.oncancel = e => {
    if (state.saving) e.preventDefault();
  };
  $("#artifactForm").onsubmit = e => {
    e.preventDefault();
    changeArtifact("/api/artifacts", { target: artifactTarget, location: artifactInput.value.trim() });
  };

  $("#newReq").onclick = () => openNodeDialog({ type: "create" });
  $("#editNode").onclick = () => {
    const node = state.task?.nodes.find(n => n.id === state.selected);
    if (node) openNodeDialog({ type: "edit", node });
  };
  $("#deleteNode").onclick = () => {
    if (!state.task || state.saving || !leaveEditor(state)) return;
    const node = state.task.nodes.find(n => n.id === state.selected);
    if (node) openDeleteNode(node);
  };

  $("#cancelNode").onclick = () => nodeDialog.close();
  nodeDialog.oncancel = e => {
    if (state.saving) e.preventDefault();
  };
  shortcuts(nodeBody, $("#nodeForm"));
  $("#nodeForm").onsubmit = async e => {
    e.preventDefault();
    if (state.saving || !dialogMode) return;
    const values = { title: $("#nodeTitle").value.trim(), body: nodeBody.value };
    if (!values.title) {
      $("#formError").textContent = "请填写标题";
      $("#nodeTitle").focus();
      return;
    }
    let url = "/api/requirements";
    if (dialogMode.type === "edit") {
      url = "/api/nodes/update";
      const status = dialogMode.node.status === "rejected" ? "rejected" : $("#nodeStatus").value;
      Object.assign(values, { id: dialogMode.node.id, revision: dialogMode.node.revision, status });
    }
    const form = e.currentTarget;
    state.saving = true;
    for (const input of form.elements) input.disabled = true;
    try {
      const result = await postJson(url, state.task.token, values, "保存失败，请稍后再试");
      await state.loading;
      nodeDialog.close();
      const resetFilter = dialogMode.type !== "edit" || dialogMode.node.status !== values.status;
      callbacks.onNodeSaved(result.id, dialogMode.type, resetFilter);
    } catch (error) {
      $("#formError").textContent = error.message;
      return;
    } finally {
      state.saving = false;
      for (const input of form.elements) input.disabled = false;
    }
    await callbacks.load();
  };

  $("#cancelReject").onclick = () => rejectDialog.close();
  rejectDialog.oncancel = e => {
    if (state.saving) e.preventDefault();
  };
  shortcuts($("#rejectReason"), $("#rejectForm"));
  $("#rejectForm").onsubmit = async e => {
    e.preventDefault();
    if (state.saving || !rejectingNode) return;
    const form = e.currentTarget;
    state.saving = true;
    for (const input of form.elements) input.disabled = true;
    $("#rejectError").textContent = "";
    try {
      await postJson(
        "/api/nodes/reject",
        state.task.token,
        { id: rejectingNode.id, revision: rejectingNode.revision, reason: $("#rejectReason").value.trim() },
        "否决失败，请稍后重试"
      );
      await state.loading;
      rejectDialog.close();
      callbacks.onRejected();
    } catch (error) {
      $("#rejectError").textContent = error.message;
      return;
    } finally {
      state.saving = false;
      for (const input of form.elements) input.disabled = false;
    }
    await callbacks.load();
  };

  $("#guide").onclick = () => $("#help").showModal();
  $("#close").onclick = () => $("#help").close();
  $("#cancelDelete").onclick = () => confirmDelete.close();
  $("#deleteNow").onclick = () => {
    confirmDelete.close();
    if (!deleting) return;
    if (deleting.type === "node") callbacks.deleteNode(deleting.node);
    else callbacks.changeComment(deleting.item, "delete");
  };

  return {
    openNodeDialog,
    openArtifacts,
    renderArtifacts,
    openRejectDialog,
    openDeleteComment,
    isModalBlocking: () => confirmDelete.open || rejectDialog.open || nodeDialog.open,
  };
}
