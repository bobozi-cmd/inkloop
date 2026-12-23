const $ = sel => document.querySelector(sel);
const labels = {todo:"待开始", active:"进行中", done:"已完成", blocked:"受阻"};
const drafts = new Map();
const field = $("textarea");
let task, selected = location.hash.slice(1), previous, loading, sending = false;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}
function choose(id) {
  if (selected) drafts.set(selected, field.value);
  selected = id;
  if (id) history.replaceState(null, "", "#" + id);
  field.value = drafts.get(id) || "";
  $("#error").textContent = "";
  syncButton();
}
function message(item, isAI) {
  const div = el("div", isAI ? "reply" : "thread");
  const by = el("div", "by");
  const stamp = new Date(item.created).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
  by.append(el("b", "", isAI ? "AI" : "我"), el("span", "", stamp));
  if (!isAI) {
    by.append(el("span", "id", item.id));
    if (!item.replies.length) by.append(el("span", "waiting", "待回复"));
  }
  div.append(by, el("p","",item.body));
  for (const reply of item.replies || []) div.append(message(reply, true));
  return div;
}
function render() {
  const nodes = task.nodes;
  const done = nodes.filter(n => n.status === "done").length;
  $("#title").textContent = task.title;
  $("#goal").textContent = task.goal;
  $("#fraction").textContent = done + " / " + nodes.length;
  $("#bar").max = nodes.length || 1;
  $("#bar").value = done;
  $("#total").textContent = nodes.length;
  const filter = $("#filter").value;
  const shown = nodes.filter(n => filter === "all" || n.status === filter ||
    (filter === "pending" && n.comments.some(c => !c.replies.length)));
  let current = shown.find(n => n.id === selected);
  if (!current) {
    current = shown.find(n => n.status === "active") || shown[0];
    choose(current?.id);
  }
  const list = $("#nodes");
  list.replaceChildren();
  $("#panel").hidden = !current;
  if (!current) {
    list.append(el("p","",nodes.length ? "没有符合条件的节点" : "运行 ./inkloop add 添加第一个节点。"));
    return;
  }
  for (const n of shown) {
    const item = el("button","item");
    item.setAttribute("aria-pressed", String(n === current));
    const mark = el("span","mark " + n.status);
    if (n.status === "done") mark.append(icon("check"));
    if (n.status === "blocked") mark.textContent = "!";
    const content = el("span","content");
    const head = el("span","between");
    head.append(el("span","id",n.id), el("span","tag " + n.status,labels[n.status]));
    const meta = el("span","meta");
    meta.append(icon("bubble"), n.comments.length + " 条评论");
    const pending = n.comments.filter(c => !c.replies.length).length;
    if (pending) meta.append(el("span","waiting", pending + " 条待回复"));
    content.append(head, el("strong","",n.title), meta);
    item.append(mark,content);
    item.onclick = () => {
      choose(n.id);
      render();
      if (matchMedia("(max-width:800px)").matches) $("#panel").scrollIntoView();
      else list.querySelector('[aria-pressed=true]').focus({preventScroll:true});
    };
    list.append(item);
  }
  $("#name").textContent = current.title;
  $("#ref").textContent = current.id;
  $("#body").textContent = current.body;
  $("#status").className = "tag " + current.status;
  $("#status").textContent = labels[current.status];
  $("#count").textContent = current.comments.length;
  $("#empty").hidden = current.comments.length > 0;
  $("#threads").replaceChildren(...current.comments.map(c => message(c,false)));
  $("#example").textContent = "./inkloop update " + current.id + " --status done";
}
function syncButton() {
  $("form button").disabled = !field.value.trim() || sending;
}
async function load() {
  if (loading) return loading;
  loading = (async () => {
    try {
      const response = await fetch("/api/task");
      if (!response.ok) throw Error();
      const raw = await response.text();
      if (raw !== previous) {
        task = JSON.parse(raw);
        render();
        previous = raw;
      }
      $("#live").textContent = "本地在线";
      $("#live").className = "on";
    } catch {
      $("#live").textContent = "重新连接中";
      $("#live").className = "";
    }
  })();
  await loading;
  loading = null;
}
$("#filter").onchange = () => { if (task) render(); };
$("#guide").onclick = () => $("dialog").showModal();
$("#close").onclick = () => $("dialog").close();
field.oninput = syncButton;
field.onkeydown = e => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) $("form").requestSubmit();
};
$("form").onsubmit = async e => {
  e.preventDefault();
  if (sending || !field.value.trim()) return;
  sending = true;
  syncButton();
  const node = selected, body = field.value;
  $("#error").textContent = "";
  try {
    const response = await fetch("/api/comments", {
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify({node,body})
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw Error(data.error || "请稍后重试");
    }
    if (drafts.get(node) === body) drafts.delete(node);
    if (node === selected && field.value === body) field.value = "";
    await loading;
    await load();
  } catch (error) {
    $("#error").textContent = node + " 评论未确认发送，草稿已保留。" + error.message;
  } finally {
    sending = false;
    syncButton();
  }
};
load();
setInterval(load, 2500);
