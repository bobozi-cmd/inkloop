import { fetchTask, postJson } from "./api.js";
import { initCanvas, layout, resetViewport } from "./canvas.js";
import { initDialogs } from "./dialogs.js";
import { $, el, isBound, kinds, leaveEditor, nodeButton, renderPanel, shortcuts, stageOrder, syncButton } from "./panel.js";
import { initViewer } from "./viewer.js";

const field = $("#composer textarea");
const panel = $("#panel");
const phone = matchMedia("(max-width:620px)");
const drafts = new Map();

const state = {
  task: null,
  selected: location.hash.slice(1),
  previous: null,
  loading: null,
  collapsed: phone.matches && !location.hash.slice(1),
  resolved: false,
  editing: null,
  saving: false,
};

function choose(id) {
  if (state.selected === id) return;
  if (state.selected) drafts.set(state.selected, field.value);
  state.selected = id;
  if (id) history.replaceState(null, "", "#" + id);
  field.value = drafts.get(id) || "";
  $("#error").textContent = "";
  state.resolved = false;
  $("#stream").scrollTop = 0;
  $(".detail").scrollTop = 0;
  syncButton(state, field);
}

async function load() {
  if (state.loading) return state.loading;
  state.loading = (async () => {
    try {
      const raw = await fetchTask();
      if (raw !== state.previous) {
        const next = JSON.parse(raw);
        if (state.editing || state.saving || dialogs.isModalBlocking() || viewer.isEditorOpen()) {
          if (state.task) state.task.token = next.token;
        } else {
          state.task = next;
          render();
          state.previous = raw;
        }
      }
      $("#live").textContent = "本地在线";
      $("#live").className = "on";
    } catch {
      $("#live").textContent = "重新连接中";
      $("#live").className = "";
    }
  })();
  await state.loading;
  state.loading = null;
}

async function changeComment(item, action, body) {
  if (state.saving) return;
  state.saving = true;
  syncButton(state, field);
  $("#error").textContent = "";
  const node = state.selected;
  try {
    await postJson(
      "/api/comments" + (action ? "/" + action : ""),
      state.task.token,
      item ? { id: item.id, revision: item.revision, body } : { node, body }
    );
    if (action === "edit") {
      state.editing.close();
      if (body.trim() !== item.body) state.resolved = false;
    }
    if (!item) {
      if (field.value === body) field.value = "";
      drafts.delete(node);
      state.resolved = false;
    }
    state.previous = null;
    await state.loading;
  } catch (error) {
    $("#error").textContent = "未确认保存。" + error.message;
    if (state.editing) $("#error").textContent += " 请先复制修改内容，再取消编辑以读取最新版。";
    return;
  } finally {
    state.saving = false;
    syncButton(state, field);
  }
  await load();
  if (!item) $("#stream").scrollTop = $("#stream").scrollHeight;
}

async function mutateNode(url, payload, errPrefix = "操作失败。") {
  if (state.saving) return null;
  state.saving = true;
  syncButton(state, field);
  $("#error").textContent = "";
  try {
    const result = await postJson(url, state.task.token, payload);
    resetViewport();
    state.previous = null;
    await state.loading;
    return result;
  } catch (error) {
    $("#error").textContent = errPrefix + error.message;
    return null;
  } finally {
    state.saving = false;
    syncButton(state, field);
  }
}

async function deleteNode(node) {
  const result = await mutateNode("/api/nodes/delete", { id: node.id, revision: node.revision }, "未确认删除。");
  if (!result) return;
  for (const id of result.deleted || [node.id]) drafts.delete(id);
  if ((result.deleted || [node.id]).includes(state.selected)) choose(null);
  await load();
}

async function toggleBind(node, bind) {
  const result = await mutateNode(
    bind ? "/api/nodes/bind" : "/api/nodes/unbind",
    { id: node.id, revision: node.revision },
    bind ? "纳入任务失败。" : "移出任务失败。"
  );
  if (result) await load();
}

async function reopenNode(node) {
  const result = await mutateNode(
    "/api/nodes/update",
    { id: node.id, revision: node.revision, status: "todo" },
    "重新打开失败。"
  );
  if (result) await load();
}

const viewer = initViewer(state);

const dialogs = initDialogs(state, {
  load,
  deleteNode,
  changeComment,
  openArtifact: viewer.openArtifact,
  onNodeSaved(id, modeType, resetFilter) {
    if (resetFilter) {
      $("#filter").value = $("#filter").dataset.last = "all";
      resetViewport();
    }
    choose(id);
    state.collapsed = phone.matches && modeType !== "edit";
    state.previous = null;
  },
  onRejected() {
    resetViewport();
    state.previous = null;
  },
});

const panelCallbacks = {
  load,
  changeComment,
  toggleBind,
  reopenNode,
  openRejectDialog: dialogs.openRejectDialog,
  openDeleteComment: dialogs.openDeleteComment,
  openArtifact: viewer.openArtifact,
  openMarkdownDocument: viewer.openMarkdownDocument,
  openTextEditor: viewer.openTextEditor,
  openNodeReader(node) {
    viewer.openMarkdownDocument({
      title: node.title,
      subtitle: node.id + (kinds[node.kind] ? " · " + kinds[node.kind] : ""),
      badge: kinds[node.kind] || "节点",
      markdown: node.body,
      onEdit: () => dialogs.openNodeDialog({ type: "edit", node }),
    });
  },
  syncButton: () => syncButton(state, field),
};

function render() {
  const nodes = state.task.nodes;
  const groups = new Map();
  for (const n of nodes) {
    const key = n.requirement_id || n.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(n);
  }
  for (const group of groups.values()) {
    group.sort((a, b) => {
      const diff = stageOrder.indexOf(a.kind) - stageOrder.indexOf(b.kind);
      if (diff) return diff;
      const rej = (a.status === "rejected" ? 1 : 0) - (b.status === "rejected" ? 1 : 0);
      return rej || a.id.localeCompare(b.id);
    });
  }
  const boundGroups = [...groups.values()].filter(g => isBound(g) && g[0].status !== "rejected");
  const done = boundGroups.filter(g => {
    const impl = g.find(n => n.kind === "implementation" && n.status !== "rejected");
    return (impl || g[0]).status === "done";
  }).length;
  $("#newReq").disabled = $("#taskArtifacts").disabled = false;
  $("#taskTotal").textContent = (state.task.artifacts || []).length || "";
  dialogs.renderArtifacts();
  $("#title").textContent = state.task.title;
  $("#goal").textContent = state.task.goal;
  $("#fraction").textContent = done + " / " + boundGroups.length + " 完成";
  $("#bar").max = boundGroups.length || 1;
  $("#bar").value = done;

  const filter = $("#filter").value;
  const matches = n =>
    filter === "all" || n.status === filter || (filter === "pending" && n.comments.some(c => c.pending));
  const unbound = [...groups.values()].filter(g => !isBound(g)).reverse().filter(g => g.some(matches)).flat();
  const bound = [...groups.values()].filter(g => isBound(g)).filter(g => g.some(matches)).flat();
  const shown = [...unbound, ...bound];
  const current =
    shown.find(n => n.id === state.selected) ||
    shown.find(n => matches(n) && n.status === "active") ||
    shown.find(matches);
  choose(current?.id);
  panel.hidden = !current || state.collapsed;
  $("#reveal").hidden = !current || !state.collapsed;

  const list = $("#nodes");
  list.replaceChildren(
    ...shown.map(n =>
      nodeButton(n, matches(n), isBound(groups.get(n.requirement_id || n.id)), state, id => {
        if (state.saving || !leaveEditor(state)) return;
        choose(id);
        state.collapsed = false;
        render();
        $("#nodes [aria-pressed=true]").focus({ preventScroll: true });
      })
    )
  );
  if (!current) {
    const hint = el("div", "", nodes.length ? "没有符合条件的节点" : "点击顶部「新建需求」开始。");
    hint.id = "noMatch";
    list.append(hint);
  }
  layout(state.task);
  if (!current) return;
  const rootId = current.requirement_id || current.id;
  renderPanel(current, groups.get(rootId) || [current], state, panelCallbacks);
}

initCanvas(() => state.task);

$("#filter").onchange = e => {
  if (!state.task || state.saving || !leaveEditor(state)) {
    e.target.value = e.target.dataset.last || "all";
    return;
  }
  e.target.dataset.last = e.target.value;
  const active = state.task.nodes.find(n => n.id === state.selected);
  if (
    active &&
    e.target.value !== "all" &&
    active.status !== e.target.value &&
    !(e.target.value === "pending" && active.comments.some(c => c.pending))
  ) {
    choose(null);
  }
  resetViewport();
  render();
};

$("#collapse").onclick = () => {
  if (!state.saving && leaveEditor(state)) {
    state.collapsed = true;
    render();
  }
};
$("#reveal").onclick = () => {
  state.collapsed = false;
  render();
};
for (const button of [$("#openTab"), $("#resolvedTab")]) {
  button.onclick = () => {
    if (state.saving || !leaveEditor(state)) return;
    state.resolved = button === $("#resolvedTab");
    render();
    $("#stream").scrollTop = 0;
  };
}
field.oninput = () => syncButton(state, field);
shortcuts(field, $("#composer"));
$("#expandComposer").onclick = () => {
  if (state.saving || state.editing || !state.selected) return;
  viewer.openTextEditor({
    title: "发表评论 · " + state.selected,
    value: field.value,
    placeholder: "写下你的评论（支持 Markdown 语法）…",
    maxLength: 8000,
    submitLabel: "发送评论",
    onApply(val) {
      field.value = val;
      syncButton(state, field);
      field.focus();
    },
    onSubmit(val) {
      field.value = val;
      syncButton(state, field);
      if (!state.saving && !state.editing && val.trim()) changeComment(null, "", val);
    },
  });
};
$("#composer").onsubmit = e => {
  e.preventDefault();
  if (!state.saving && !state.editing && field.value.trim()) changeComment(null, "", field.value);
};

load();
setInterval(load, 2500);
