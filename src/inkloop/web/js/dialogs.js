import { postJson } from "./api.js";
import { $, el, hints, kinds, leaveEditor, shortcuts, stageOrder } from "./panel.js";

export function initDialogs(state, callbacks) {
  const nodeDialog = $("#nodeDialog");
  const rejectDialog = $("#rejectDialog");
  const confirmDelete = $("#confirmDelete");
  let dialogMode = null;
  let rejectingNode = null;
  let deleting = null;

  function openNodeDialog(mode) {
    if (!state.task || state.saving || !leaveEditor(state)) return;
    dialogMode = mode;
    const preview = $("#flowPreview");
    preview.replaceChildren();
    if (mode.type === "edit") {
      const node = mode.node;
      $("#nodeHeading").textContent = "编辑" + (kinds[node.kind] || "节点");
      preview.hidden = true;
      $("#nodeTitle").value = node.title;
      $("#nodeBody").value = node.body;
      $("#nodeBody").maxLength = Math.max(8000, node.body.length);
      $("#nodeBody").placeholder = hints[node.kind] || "描述使用场景、目标或验收条件…";
      $("#nodeState").hidden = node.status === "rejected";
      $("#nodeStatus").value = node.status === "rejected" ? "todo" : node.status;
      $("#submitNode").textContent = "保存修改";
    } else {
      $("#nodeHeading").textContent = "新建需求";
      preview.hidden = false;
      preview.append(el("span", "stageLabel request", "需求"));
      $("#nodeTitle").value = "";
      $("#nodeBody").value = "";
      $("#nodeBody").maxLength = 8000;
      $("#nodeBody").placeholder = "描述使用场景、目标或验收条件…";
      $("#nodeState").hidden = true;
      $("#submitNode").textContent = "创建需求";
    }
    $("#formError").textContent = "";
    nodeDialog.showModal();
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
  shortcuts($("#nodeBody"), $("#nodeForm"));
  $("#nodeForm").onsubmit = async e => {
    e.preventDefault();
    if (state.saving || !dialogMode) return;
    const values = { title: $("#nodeTitle").value.trim(), body: $("#nodeBody").value };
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
    openRejectDialog,
    openDeleteComment,
    isModalBlocking: () => confirmDelete.open || rejectDialog.open,
  };
}
