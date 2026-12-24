const $ = sel => document.querySelector(sel);
const labels = {todo:"待开始", active:"进行中", done:"已完成", blocked:"受阻"};
const drafts = new Map();
const field = $("#composer textarea");
const canvas = $(".canvas"), stage = $("#stage"), panel = $("#panel");
const phone = matchMedia("(max-width:620px)");
let task, selected = location.hash.slice(1), previous, loading;
let collapsed = phone.matches && !selected, resolved = false, editing, deleting, saving = false;
let x = 0, y = 0, zoom = 1, manual = false, drag;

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
function pill(status) {
  const p = el("span","pill " + status,labels[status]);
  if (status === "done") p.prepend(icon("check"));
  return p;
}
function choose(id) {
  if (selected === id) return;
  if (selected) drafts.set(selected, field.value);
  selected = id;
  if (id) history.replaceState(null, "", "#" + id);
  field.value = drafts.get(id) || "";
  $("#error").textContent = "";
  resolved = false;
  $("#stream").scrollTop = 0;
  syncButton();
}
function position() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  x = Math.min(w-55, Math.max(55-stage.offsetWidth*zoom, x));
  y = Math.min(h-55, Math.max(55-stage.offsetHeight*zoom, y));
  stage.style.transform = "translate("+x+"px,"+y+"px) scale("+zoom+")";
  $("#scale").textContent = Math.round(zoom*100)+"%";
}
function layout() {
  if (!task) return;
  const w = canvas.clientWidth, h = canvas.clientHeight - 56;
  const compact = w < 610;
  const root = $("#root"), links = $("#links"), items = [...$("#nodes").children];
  const cardWidth = compact ? Math.max(205,Math.min(265,w-78)) : Math.min(278,w*.37);
  const rootWidth = compact ? cardWidth+30 : Math.min(268,w*.37);
  const gap = compact ? 16 : 26;
  root.style.width = rootWidth+"px";
  for (const item of items) item.style.width = cardWidth+"px";
  const rh = root.offsetHeight;
  const column = items.reduce((sum, item) => sum+item.offsetHeight+gap, -gap);
  const left = compact ? 30 : rootWidth+Math.min(148,w*.16);
  const height = compact ? rh+column+25 : Math.max(column,rh);
  root.style.top = (compact ? 0 : (height-rh)/2)+"px";
  stage.style.width = (left+cardWidth)+"px";
  stage.style.height = height+"px";
  links.replaceChildren();
  let top = compact ? rh+25 : (height-column)/2;
  for (const item of items) {
    item.style.left = left+"px";
    item.style.top = top+"px";
    const mid = top+item.offsetHeight/2, center = (rootWidth+left)/2;
    const line = document.createElementNS(links.namespaceURI,"path");
    const picked = item.getAttribute("aria-pressed") === "true";
    line.setAttribute("d",compact
      ? "M 10 "+rh+" V "+(mid-12)+" Q 10 "+mid+" 22 "+mid+" H "+left
      : "M "+rootWidth+" "+height/2+" C "+center+" "+height/2+" "+center+" "+mid+" "+left+" "+mid);
    if (picked) {line.classList.add("picked");links.append(line);}
    else links.prepend(line);
    top += item.offsetHeight+gap;
  }
  if (!manual) {
    zoom = Math.max(.25,Math.min(compact ? 1 : 1.15,(w-32)/stage.offsetWidth,(h-28)/height));
    x = (w-stage.offsetWidth*zoom)/2;
    y = Math.max(14,(h-height*zoom)/2);
  }
  position();
}
function scaleTo(value, cx=canvas.clientWidth/2, cy=canvas.clientHeight/2) {
  const next = Math.max(.25,Math.min(2,value));
  x = cx-(cx-x)*next/zoom;
  y = cy-(cy-y)*next/zoom;
  zoom = next;
  manual = true;
  position();
}
$("#plus").onclick = () => scaleTo(zoom*1.2);
$("#minus").onclick = () => scaleTo(zoom/1.2);
$("#scale").onclick = () => scaleTo(1);
$("#fitView").onclick = () => {manual=false;layout();};
canvas.onpointerdown = e => {
  if (e.target.closest("button") || e.button !== 0) return;
  canvas.setPointerCapture(e.pointerId);
  drag = [e.clientX-x,e.clientY-y];
  canvas.classList.add("drag");
};
canvas.onpointermove = e => {
  if (!drag) return;
  manual = true;
  x = e.clientX-drag[0]; y = e.clientY-drag[1];
  position();
};
canvas.onlostpointercapture = () => {drag=null;canvas.classList.remove("drag");};
canvas.addEventListener("wheel", e => {
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  scaleTo(zoom*Math.exp(-e.deltaY*.0015), e.clientX-rect.left,e.clientY-rect.top);
},{passive:false});
new ResizeObserver(() => {manual=false;layout();}).observe(canvas);

function nodeButton(n) {
  const item = el("button","node "+n.status);
  item.setAttribute("aria-pressed",String(n.id === selected));
  const head = el("span","row");
  head.append(el("span","id",n.id),pill(n.status));
  const meta = el("span","meta");
  meta.append(icon("bubble"),n.comments.length+" 条评论");
  const pending = n.comments.filter(c => c.pending).length;
  if (pending) meta.append(el("span","waiting",pending+" 条待回复"));
  item.append(head,el("strong","",n.title),meta);
  item.onclick = () => {
    if (saving || !leaveEditor()) return;
    choose(n.id);
    collapsed = false;
    render();
    $("#nodes [aria-pressed=true]").focus({preventScroll:true});
  };
  return item;
}
function render() {
  const nodes = task.nodes;
  const done = nodes.filter(n => n.status === "done").length;
  $("#title").textContent = task.title;
  $("#goal").textContent = task.goal;
  $("#fraction").textContent = done+" / "+nodes.length+" 完成";
  $("#bar").max = nodes.length || 1;
  $("#bar").value = done;
  const filter = $("#filter").value;
  const shown = nodes.filter(n => filter === "all" || n.status === filter ||
    (filter === "pending" && n.comments.some(c => c.pending)));
  const current = shown.find(n => n.id === selected) || shown.find(n => n.status === "active") || shown[0];
  choose(current?.id);
  panel.hidden = !current || collapsed;
  $("#reveal").hidden = !current || !collapsed;
  const list = $("#nodes");
  list.replaceChildren(...shown.map(nodeButton));
  if (!current) {
    const hint = el("div","",nodes.length ? "没有符合条件的节点" : "运行 ./inkloop add 添加第一个节点。");
    hint.id="noMatch";list.append(hint);
  }
  layout();
  if (!current) return;
  $("#name").textContent = current.title;
  $("#ref").textContent = current.id;
  $("#body").textContent = current.body;
  $("#status").replaceChildren(pill(current.status));
  const open = current.comments.filter(c => !c.resolved).length;
  $("#count").textContent = open;
  $("#resolvedCount").textContent = current.comments.length-open;
  $("#openTab").setAttribute("aria-pressed",String(!resolved));
  $("#resolvedTab").setAttribute("aria-pressed",String(resolved));
  const comments = current.comments.filter(c => c.resolved === resolved);
  $("#threads").replaceChildren(...comments.map(c => message(c)));
  $("#empty").hidden = comments.length > 0;
  $("#empty strong").textContent = resolved ? "还没有已解决的讨论" : "暂无进行中的讨论";
  $("#empty p").textContent = resolved ? "标记为已解决的讨论会保留在这里。" : "AI 下次读取任务时，会看到你在这里的留言。";
  $("#example").textContent = "./inkloop update "+current.id+" --status done";
}

function operation(c, name, symbol, callback) {
  const button = el("button",symbol === "trash" ? "remove" : "");
  button.title = name;
  button.setAttribute("aria-label", name+" "+c.id);
  button.append(icon(symbol));
  button.onclick = () => {
    if (!saving && leaveEditor()) callback();
  };
  return button;
}
function message(item, isAI=false) {
  const div = el("div",isAI ? "reply" : "thread");
  const by = el("div","by"), avatar = el("span","avatar");
  avatar.append(icon(isAI ? "ai" : "person"));
  const stamp = new Date(item.created);
  const time = el("time","",stamp.toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
  time.title = stamp.toLocaleString();
  by.append(avatar,el("b","",isAI ? "AI" : "我"),time);
  const text = el("p","",item.body);
  div.append(by,text);
  if (isAI) return div;
  const ops = el("div","ops");
  ops.append(
    operation(item,"编辑","edit",() => startEdit(item,text,ops)),
    operation(item,item.resolved ? "重新打开" : "标记已解决",item.resolved ? "reopen" : "resolve",
              () => change(item,item.resolved ? "reopen" : "resolve")),
    operation(item,"删除","trash",() => {
      deleting = item;
      $("#deleteText").textContent = item.id+" 和它的所有回复都会从任务中移除。需要恢复时可运行 ./inkloop restore "+item.id+"。";
      $("#confirmDelete").showModal();
    })
  );
  by.append(ops);
  const state = item.resolved ? "已解决" : item.pending ? "待回复" : "已回复";
  const info = el("div","info",item.id+" · "+state+(item.edited ? " · 已编辑" : ""));
  div.append(info,...item.replies.map(r => message(r,true)));
  return div;
}
function leaveEditor() {
  if (!editing) return true;
  if (editing.area.value !== editing.item.body && !confirm("放弃未保存的评论修改？")) return false;
  editing.close();
  return true;
}
function shortcuts(area,form) {
  area.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  };
}
function startEdit(item,text,ops) {
  const form = el("form","editor"), area = el("textarea"), buttons = el("div","buttons");
  area.setAttribute("aria-label","编辑评论 "+item.id);
  area.maxLength = 8000;
  area.required = true;
  area.value = item.body;
  const cancel = el("button","","取消"), save = el("button","primary","保存");
  cancel.type = "button";
  buttons.append(cancel,save);
  form.append(area,buttons);
  text.hidden = ops.hidden = true;
  text.after(form);
  editing = {area,item,close() {
    form.remove();text.hidden = ops.hidden = false;
    editing = null;
    syncButton();
  }};
  syncButton();
  cancel.onclick = () => {if (!saving) {editing.close();load();}};
  form.onsubmit = async e => {
    e.preventDefault();
    if (saving || !area.value.trim()) return;
    save.disabled = cancel.disabled = area.readOnly = true;
    await change(item,"edit",area.value);
    save.disabled = cancel.disabled = area.readOnly = false;
  };
  shortcuts(area,form);
  area.focus();
  area.setSelectionRange(area.value.length,area.value.length);
  area.oninput = () => {save.disabled = !area.value.trim();};
}
function syncButton() {
  $("#composer button").disabled = !field.value.trim() || saving || !!editing;
}
async function load() {
  if (loading) return loading;
  loading = (async () => {
    try {
      const response = await fetch("/api/task");
      if (!response.ok) throw Error();
      const raw = await response.text();
      if (raw !== previous) {
        const next = JSON.parse(raw);
        if (editing || saving || $("#confirmDelete").open) {
          if (task) task.token = next.token;
        } else {
          task = next;
          render();
          previous = raw;
        }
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
async function change(item,action,body) {
  if (saving) return;
  saving = true;
  syncButton();
  $("#error").textContent = "";
  const node = selected;
  try {
    const response = await fetch("/api/comments"+(action ? "/"+action : ""), {
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify(item ? {id:item.id,revision:item.revision,body} : {node,body})
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw Error(data.error || "请稍后重试");
    }
    if (action === "edit") {
      editing.close();
      if (body.trim() !== item.body) resolved = false;
    }
    if (!item) {
      if (field.value === body) field.value = "";
      drafts.delete(node);
      resolved = false;
    }
    previous = null;
    await loading;
  } catch (error) {
    $("#error").textContent = "未确认保存。"+error.message;
    if (editing) $("#error").textContent += " 请先复制修改内容，再取消编辑以读取最新版。";
    return;
  } finally {
    saving = false;
    syncButton();
  }
  await load();
  if (!item) $("#stream").scrollTop = $("#stream").scrollHeight;
}
$("#filter").onchange = e => {
  if (saving || !leaveEditor()) {e.target.value = e.target.dataset.last || "all";return;}
  e.target.dataset.last = e.target.value;
  manual = false;render();
};
$("#collapse").onclick = () => {if (!saving && leaveEditor()) {collapsed=true;render();}};
$("#reveal").onclick = () => {collapsed=false;render();};
for (const button of [$("#openTab"),$("#resolvedTab")]) button.onclick = () => {
  if (saving || !leaveEditor()) return;
  resolved = button === $("#resolvedTab");
  render();
  $("#stream").scrollTop = 0;
};
$("#guide").onclick = () => $("#help").showModal();
$("#close").onclick = () => $("#help").close();
$("#cancelDelete").onclick = () => $("#confirmDelete").close();
$("#deleteNow").onclick = () => {$("#confirmDelete").close();change(deleting,"delete");};
field.oninput = syncButton;
shortcuts(field,$("#composer"));
$("#composer").onsubmit = e => {
  e.preventDefault();
  if (!saving && !editing && field.value.trim()) change(null,"",field.value);
};
load();
setInterval(load,2500);
