import { renderMarkdownInto } from "./markdown.js";

export const $ = sel => document.querySelector(sel);
export const labels = { todo: "待开始", active: "进行中", done: "已完成", blocked: "受阻", rejected: "已否决" };
export const kinds = { request: "需求", design: "设计", implementation: "实现" };
export const stageOrder = ["node", "request", "design", "implementation"];
export const hints = { design: "记录方案、取舍和验收条件…", implementation: "记录代码改动和验证结果…" };

export const isBound = group => group[0].bound ?? (group[0].kind === "node");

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

export function pill(status) {
  const p = el("span", "pill " + status, labels[status]);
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

export function leaveEditor(state) {
  if (!state.editing) return true;
  if (state.editing.area.value !== state.editing.item.body && !confirm("放弃未保存的评论修改？")) return false;
  state.editing.close();
  return true;
}

export function syncButton(state, field) {
  const submit = $("#composer button[type=submit]");
  if (submit) submit.disabled = !field.value.trim() || state.saving || !!state.editing;
  const expand = $("#expandComposer");
  if (expand) expand.disabled = state.saving || !!state.editing;
}

export function nodeButton(n, matches, bound, state, onSelect) {
  const item = el("button", "node " + n.status);
  item.setAttribute("aria-pressed", String(n.id === state.selected));
  item.dataset.group = n.requirement_id || n.id;
  item.dataset.bound = bound ? "1" : "0";
  item.dataset.col = n.kind === "implementation" ? "2" : n.kind === "design" ? "1" : "0";
  item.dataset.rejected = n.status === "rejected" ? "1" : "0";
  const head = el("span", "row");
  head.append(el("span", "id", n.id), pill(n.status));
  const meta = el("span", "meta");
  meta.append(icon("bubble"), n.comments.length + " 条评论");
  const pending = n.comments.filter(c => c.pending).length;
  if (pending) meta.append(el("span", "waiting", pending + " 条待回复"));
  if (n.kind !== "node") {
    item.classList.add("flowCard");
    head.replaceChildren(el("span", "stageLabel " + n.kind, kinds[n.kind]), pill(n.status));
    const tally = el("span", "tally");
    tally.append(icon("bubble"), String(n.comments.length));
    if (pending) tally.append(el("span", "waiting", pending + " 待回复"));
    meta.replaceChildren(el("span", "id", n.id), tally);
    item.title = n.title;
  }
  if (!matches) item.classList.add("dim");
  const artifacts = n.artifacts || [];
  if (artifacts.length) {
    const count = el("span", "artifactCount");
    count.append(icon("clip"), String(artifacts.length));
    count.title = artifacts.length + " 件产物";
    (meta.querySelector(".tally") || meta).append(count);
  }
  item.append(head, el("strong", "", n.title), meta);
  item.onclick = () => onSelect(n.id);
  return item;
}

function operation(c, name, symbol, state, callback) {
  const button = el("button", symbol === "trash" ? "remove" : "");
  button.type = "button";
  button.title = name;
  button.setAttribute("aria-label", name + (c.id ? " " + c.id : ""));
  button.append(icon(symbol));
  button.onclick = () => {
    if (!state.saving && leaveEditor(state)) callback();
  };
  return button;
}

function startEdit(item, text, ops, state, callbacks) {
  const form = el("form", "editor");
  const area = el("textarea");
  const buttons = el("div", "buttons");
  area.setAttribute("aria-label", "编辑评论 " + item.id);
  area.maxLength = 8000;
  area.required = true;
  area.value = item.body;
  const expand = el("button", "subtleIconBtn", "放大编辑");
  expand.type = "button";
  expand.prepend(icon("expand"));
  expand.onclick = () => {
    callbacks.openTextEditor({
      title: "编辑评论 · " + item.id,
      value: area.value,
      placeholder: "支持 Markdown 语法…",
      maxLength: 8000,
      submitLabel: "保存修改",
      onApply(val) {
        area.value = val;
        save.disabled = !area.value.trim();
        area.focus();
      },
      async onSubmit(val) {
        area.value = val;
        if (!state.saving && area.value.trim()) {
          save.disabled = cancel.disabled = area.readOnly = true;
          await callbacks.changeComment(item, "edit", area.value);
          save.disabled = cancel.disabled = area.readOnly = false;
        }
      },
    });
  };
  const cancel = el("button", "", "取消");
  const save = el("button", "primary", "保存");
  cancel.type = "button";
  buttons.append(expand, cancel, save);
  form.append(area, buttons);
  text.hidden = ops.hidden = true;
  text.after(form);
  state.editing = {
    area,
    item,
    close() {
      form.remove();
      text.hidden = ops.hidden = false;
      state.editing = null;
      callbacks.syncButton();
    },
  };
  callbacks.syncButton();
  cancel.onclick = () => {
    if (!state.saving) {
      state.editing.close();
      callbacks.load();
    }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    if (state.saving || !area.value.trim()) return;
    save.disabled = cancel.disabled = area.readOnly = true;
    await callbacks.changeComment(item, "edit", area.value);
    save.disabled = cancel.disabled = area.readOnly = false;
  };
  shortcuts(area, form);
  area.focus();
  area.setSelectionRange(area.value.length, area.value.length);
  area.oninput = () => {
    save.disabled = !area.value.trim();
  };
}

function message(item, state, callbacks, isAI = false, parentId = "") {
  const div = el("div", isAI ? "reply" : "thread");
  const by = el("div", "by");
  const avatar = el("span", "avatar");
  avatar.append(icon(isAI ? "ai" : "person"));
  const stamp = new Date(item.created);
  const time = el("time", "", stamp.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }));
  time.title = stamp.toLocaleString();
  by.append(avatar, el("b", "", isAI ? "AI" : "我"), time);

  const text = el("div", "md commentBody");
  renderMarkdownInto(text, item.body, { task: state.task, onOpenArtifact: callbacks.openArtifact });
  div.append(by, text);

  if (isAI) {
    const ops = el("div", "ops");
    const expandBtn = el("button", "", "");
    expandBtn.type = "button";
    expandBtn.title = "放大查看";
    expandBtn.setAttribute("aria-label", "放大查看 AI 回复");
    expandBtn.append(icon("expand"));
    expandBtn.onclick = () =>
      callbacks.openMarkdownDocument({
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
    operation(item, "放大查看", "expand", state, () =>
      callbacks.openMarkdownDocument({
        title: "评论 · " + item.id,
        subtitle: stamp.toLocaleString("zh-CN"),
        badge: "评论",
        markdown: item.body,
      })
    ),
    operation(item, "编辑", "edit", state, () => startEdit(item, text, ops, state, callbacks)),
    operation(
      item,
      item.resolved ? "重新打开" : "标记已解决",
      item.resolved ? "reopen" : "resolve",
      state,
      () => callbacks.changeComment(item, item.resolved ? "reopen" : "resolve")
    ),
    operation(item, "删除", "trash", state, () => callbacks.openDeleteComment(item))
  );
  by.append(ops);
  const statusText = item.resolved ? "已解决" : item.pending ? "待回复" : "已回复";
  const info = el("div", "info", item.id + " · " + statusText + (item.edited ? " · 已编辑" : ""));
  div.append(info, ...item.replies.map(r => message(r, state, callbacks, true, item.id)));
  return div;
}

export function renderPanel(current, group, state, callbacks) {
  $("#name").textContent = current.title;
  $("#ref").textContent = current.id;
  $("#nodeArtifacts span").textContent = (current.artifacts || []).length;

  const bodyEl = $("#body");
  if (current.body) {
    bodyEl.classList.remove("placeholder");
    renderMarkdownInto(bodyEl, current.body, { task: state.task, onOpenArtifact: callbacks.openArtifact });
  } else {
    bodyEl.classList.add("placeholder");
    bodyEl.textContent = hints[current.kind] ? "点击右上角的铅笔，" + hints[current.kind] : "";
  }
  const expandBody = $("#expandBody");
  if (expandBody) {
    expandBody.disabled = !current.body;
    expandBody.onclick = () => {
      if (current.body) callbacks.openNodeReader(current);
    };
  }

  $("#kind").hidden = current.kind === "node";
  $("#kind").className = "stageLabel " + current.kind;
  $("#kind").textContent = kinds[current.kind] || "";
  const rootNode = group[0];
  $("#context").hidden = rootNode === current;
  $("#context").textContent = rootNode ? "所属 · " + rootNode.id + " " + rootNode.title : "";

  const activeDesign = group.find(n => n.kind === "design" && n.status !== "rejected");
  const activeImpl = group.find(n => n.kind === "implementation" && n.status !== "rejected");
  const actions = $("#stageActions");
  actions.replaceChildren();
  const addAction = (text, cls, handler) => {
    const btn = el("button", cls, text);
    btn.type = "button";
    btn.onclick = handler;
    actions.append(btn);
  };
  const groupBound = isBound(group);
  if (current.status === "rejected") {
    addAction("重新打开", "stageBtn", () => callbacks.reopenNode(current));
  } else if (rootNode.status !== "rejected") {
    if (activeDesign && !groupBound) {
      addAction("纳入当前任务", "stageBtn bindBtn", () => callbacks.toggleBind(current, true));
    }
    if (groupBound && rootNode.kind === "request" && !activeImpl) {
      addAction("移出任务", "stageBtn subtleBtn", () => callbacks.toggleBind(current, false));
    }
    if (current.kind === "request") {
      addAction("否决需求", "stageBtn rejectBtn", () => callbacks.openRejectDialog(current));
    } else if (current.kind === "design" && !activeImpl) {
      addAction("否决当前设计", "stageBtn rejectBtn", () => callbacks.openRejectDialog(current));
    }
  }
  actions.hidden = actions.children.length === 0;
  $("#status").replaceChildren(pill(current.status));

  const open = current.comments.filter(c => !c.resolved).length;
  $("#count").textContent = open;
  $("#resolvedCount").textContent = current.comments.length - open;
  $("#openTab").setAttribute("aria-pressed", String(!state.resolved));
  $("#resolvedTab").setAttribute("aria-pressed", String(state.resolved));
  const comments = current.comments.filter(c => c.resolved === state.resolved);
  $("#threads").replaceChildren(...comments.map(c => message(c, state, callbacks)));
  $("#empty").hidden = comments.length > 0;
  $("#empty strong").textContent = state.resolved ? "还没有已解决的讨论" : "暂无进行中的讨论";
  $("#empty p").textContent = state.resolved
    ? "标记为已解决的讨论会保留在这里。"
    : "AI 下次读取任务时，会看到你在这里的留言。";
  $("#example").textContent = "./inkloop update " + current.id + " --status done";
}
