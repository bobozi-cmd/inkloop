const $ = sel => document.querySelector(sel);
const labels = {todo:"待开始", active:"进行中", done:"已完成", blocked:"受阻"};
const kinds = {request:"需求",design:"设计",implementation:"实现"};
const stageOrder = ["request","design","implementation"];
const stageDefaults = {design:"设计方案",implementation:"功能实现"};
const hints = {design:"记录方案、取舍和验收条件…",implementation:"记录代码改动和验证结果…"};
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
  $(".detail").scrollTop = 0;
  syncButton();
}
function position() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  x = Math.min(w-55, Math.max(55-stage.offsetWidth*zoom, x));
  y = Math.min(h-55, Math.max(55-stage.offsetHeight*zoom, y));
  stage.style.transform = "translate("+x+"px,"+y+"px) scale("+zoom+")";
  $("#scale").textContent = Math.round(zoom*100)+"%";
}
function link(d, picked, arrow=false) {
  const links = $("#links");
  const line = document.createElementNS(links.namespaceURI,"path");
  line.setAttribute("d", d);
  if (arrow) line.classList.add("arrow");
  if (picked) {line.classList.add("picked"); links.append(line);}
  else links.prepend(line);
}
function place(card, left, top) {
  card.style.left = left+"px";
  card.style.top = top+"px";
}
function layout() {
  if (!task) return;
  const w = canvas.clientWidth, h = canvas.clientHeight - 56;
  const compact = w < 610;
  const root = $("#root"), items = [...$("#nodes").children];
  const ordinary = items.filter(item => !item.dataset.flow);
  const rows = new Map();
  for (const item of items) {
    const id = item.dataset.flow;
    if (!id) continue;
    if (!rows.has(id)) rows.set(id, []);
    rows.get(id).push(item);
  }
  stage.classList.toggle("hasFlows",rows.size>0);
  $("#links").replaceChildren();
  root.hidden = ordinary.length === 0;
  const width = compact ? Math.max(218,Math.min(305,w-34)) : Math.min(w-42,850);
  const gutter = compact ? 24 : Math.round(width*.055);
  const flowWidth = compact ? width : (width-2*gutter)/3;
  const selectedFlow = $("#nodes [aria-pressed=true]")?.dataset.flow;
  let top = 0;
  for (const [id,cards] of rows) {
    for (const card of cards) card.style.width = flowWidth+"px";
    const rowHeight = Math.max(...cards.map(card => card.offsetHeight));
    for (const [i,card] of cards.entries()) {
      const left = compact ? 0 : (flowWidth+gutter)*i;
      const cardTop = compact ? top : top+(rowHeight-card.offsetHeight)/2;
      place(card,left,cardTop);
      if (i>0) {
        const mid = compact ? width/2 : top+rowHeight/2;
        const arrow = compact
          ? `M${mid} ${top-gutter+3} V${top-5} m-4 -5 l4 5 4 -5`
          : `M${left-gutter+3} ${mid} H${left-5} m-5 -4 l5 4 -5 4`;
        link(arrow,id===selectedFlow,true);
      }
      if (compact) top += card.offsetHeight+gutter;
    }
    top += compact ? 18 : rowHeight+30;
  }
  if (ordinary.length) {
    const cardWidth = compact ? width-30 : Math.min(278,width*.4);
    const rootWidth = compact ? width : Math.min(268,width*.4);
    const gap = compact ? 14 : 20;
    root.style.width = rootWidth+"px";
    for (const item of ordinary) item.style.width = cardWidth+"px";
    const rh = root.offsetHeight;
    const column = ordinary.reduce((sum,item) => sum+item.offsetHeight+gap,-gap);
    const left = width-cardWidth;
    const height = compact ? rh+column+22 : Math.max(column,rh);
    place(root,0,compact ? top : top+(height-rh)/2);
    let itemTop = top+(compact ? rh+22 : (height-column)/2);
    for (const item of ordinary) {
      place(item,left,itemTop);
      const mid = itemTop+item.offsetHeight/2, center = (rootWidth+left)/2;
      const d = compact
        ? `M10 ${top+rh} V${mid-12} Q10 ${mid} 22 ${mid} H${left}`
        : `M${rootWidth} ${top+height/2} C${center} ${top+height/2} ${center} ${mid} ${left} ${mid}`;
      link(d,item.getAttribute("aria-pressed")==="true");
      itemTop += item.offsetHeight+gap;
    }
    top += height;
  } else top -= compact ? 42 : 30;
  stage.style.width = width+"px";
  stage.style.height = top+"px";
  if (!manual) {
    zoom = Math.max(.25,Math.min(compact ? 1 : 1.1,(w-28)/width,(h-28)/top));
    x = (w-width*zoom)/2;
    y = Math.max(14,(h-top*zoom)/2);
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

function nodeButton(n, matches) {
  const item = el("button","node "+n.status);
  item.setAttribute("aria-pressed",String(n.id === selected));
  const head = el("span","row");
  head.append(el("span","id",n.id),pill(n.status));
  const meta = el("span","meta");
  meta.append(icon("bubble"),n.comments.length+" 条评论");
  const pending = n.comments.filter(c => c.pending).length;
  if (pending) meta.append(el("span","waiting",pending+" 条待回复"));
  if (n.requirement_id) {
    item.dataset.flow = n.requirement_id;
    item.classList.add("flowCard");
    if (!matches) item.classList.add("dim");
    head.replaceChildren(el("span","stageLabel "+n.kind,kinds[n.kind]),pill(n.status));
    const tally = el("span","tally");
    tally.append(icon("bubble"),String(n.comments.length));
    if (pending) tally.append(el("span","waiting",pending+" 待回复"));
    meta.replaceChildren(el("span","id",n.id),tally);
    item.title = n.title;
  }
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
  const ordinary = nodes.filter(n => !n.requirement_id);
  const done = ordinary.filter(n => n.status === "done").length;
  $("#newReq").disabled = false;
  $("#title").textContent = task.title;
  $("#goal").textContent = task.goal;
  $("#fraction").textContent = done+" / "+ordinary.length+" 完成";
  $("#bar").max = ordinary.length || 1;
  $("#bar").value = done;
  const filter = $("#filter").value;
  const matches = n => filter === "all" || n.status === filter ||
    (filter === "pending" && n.comments.some(c => c.pending));
  // Retain context when just one stage matches. Never draw a shortcut
  // from a requirement to its implementation across a hidden design.
  const chains = new Map();
  for (const n of nodes) {
    if (!n.requirement_id) continue;
    if (!chains.has(n.requirement_id)) chains.set(n.requirement_id,[]);
    chains.get(n.requirement_id).push(n);
  }
  for (const group of chains.values()) group.sort((a,b) => stageOrder.indexOf(a.kind)-stageOrder.indexOf(b.kind));
  const flows = [...chains.values()].reverse().filter(group => group.some(matches)).flat();
  const shown = [...flows,...ordinary.filter(matches)];
  const current = shown.find(n => n.id === selected) ||
    shown.find(n => matches(n) && n.status === "active") || shown.find(matches);
  choose(current?.id);
  panel.hidden = !current || collapsed;
  $("#reveal").hidden = !current || !collapsed;
  const list = $("#nodes");
  list.replaceChildren(...shown.map(n => nodeButton(n,matches(n))));
  if (!current) {
    const hint = el("div","",nodes.length ? "没有符合条件的节点" : "点击顶部「新建需求」开始。");
    hint.id="noMatch";list.append(hint);
  }
  layout();
  if (!current) return;
  $("#name").textContent = current.title;
  $("#ref").textContent = current.id;
  $("#body").textContent = current.body || (hints[current.kind] ? "点击右上角的铅笔，"+hints[current.kind] : "");
  $("#kind").hidden = !current.requirement_id;
  $("#kind").className = "stageLabel "+current.kind;
  $("#kind").textContent = kinds[current.kind] || "";
  const source = nodes.find(n => n.id === current.requirement_id);
  $("#context").hidden = !source || source === current;
  $("#context").textContent = source ? "需求 · "+source.title : "";
  const group = current.requirement_id ? chains.get(current.requirement_id) || [] : [];
  const designNode = group.find(n => n.kind === "design");
  const implNode = group.find(n => n.kind === "implementation");
  let nextStage = null;
  if (current.requirement_id) {
    if (!designNode) nextStage = {requirement:current.requirement_id,kind:"design",parent:current.requirement_id};
    else if (!implNode) nextStage = {requirement:current.requirement_id,kind:"implementation",parent:designNode.id};
  }
  $("#nextStage").hidden = !nextStage;
  if (nextStage) {
    const btn = $("#addStage");
    btn.textContent = "+ 添加"+kinds[nextStage.kind];
    btn.onclick = () => openNodeDialog({type:"stage",...nextStage});
  }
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
      deleting = {type:"comment",item};
      $("#deleteTitle").textContent = "删除这条评论？";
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
const dialog = $("#nodeDialog");
let dialogMode = null;
function openNodeDialog(mode) {
  if (!task || saving || !leaveEditor()) return;
  dialogMode = mode;
  const preview = $("#flowPreview");
  preview.replaceChildren();
  if (mode.type === "edit") {
    const node = mode.node;
    $("#nodeHeading").textContent = "编辑"+(kinds[node.kind] || "节点");
    preview.hidden = true;
    $("#nodeTitle").value = node.title;
    $("#nodeBody").value = node.body;
    $("#nodeBody").maxLength = Math.max(8000,node.body.length);
    $("#nodeBody").placeholder = hints[node.kind] || "描述使用场景、目标或验收条件…";
    $("#nodeState").hidden = false;
    $("#nodeStatus").value = node.status;
    $("#submitNode").textContent = "保存修改";
  } else if (mode.type === "stage") {
    $("#nodeHeading").textContent = "添加"+kinds[mode.kind];
    preview.hidden = false;
    preview.append(el("span","stageLabel "+mode.kind,kinds[mode.kind]),"接续 "+mode.parent);
    $("#nodeTitle").value = stageDefaults[mode.kind];
    $("#nodeBody").value = "";
    $("#nodeBody").maxLength = 8000;
    $("#nodeBody").placeholder = hints[mode.kind];
    $("#nodeState").hidden = true;
    $("#submitNode").textContent = "添加"+kinds[mode.kind];
  } else {
    $("#nodeHeading").textContent = "新建需求";
    preview.hidden = false;
    preview.append(el("span","stageLabel request","需求"),"仅创建需求节点，后续可按需逐步添加设计与实现");
    $("#nodeTitle").value = "";
    $("#nodeBody").value = "";
    $("#nodeBody").maxLength = 8000;
    $("#nodeBody").placeholder = "描述使用场景、目标或验收条件…";
    $("#nodeState").hidden = true;
    $("#submitNode").textContent = "创建需求";
  }
  $("#formError").textContent = "";
  dialog.showModal();
}
$("#newReq").onclick = () => openNodeDialog({type:"create"});
$("#editNode").onclick = () => {
  const node = task.nodes.find(n => n.id === selected);
  if (node) openNodeDialog({type:"edit",node});
};
$("#deleteNode").onclick = () => {
  if (!task || saving || !leaveEditor()) return;
  const node = task.nodes.find(n => n.id === selected);
  if (!node) return;
  const downstream = node.requirement_id && node.kind !== "implementation"
    ? task.nodes.filter(n => n.requirement_id === node.requirement_id &&
        stageOrder.indexOf(n.kind) > stageOrder.indexOf(node.kind))
      .sort((a,b) => stageOrder.indexOf(a.kind)-stageOrder.indexOf(b.kind))
    : [];
  deleting = {type:"node",node};
  $("#deleteTitle").textContent = "删除这个节点？";
  $("#deleteText").textContent = downstream.length
    ? node.id+" 以及下游节点 "+downstream.map(n => n.id).join("、")+" 和它们的评论都会从任务中移除。需要恢复时可运行 ./inkloop restore "+node.id+"。"
    : node.id+"（"+node.title+"）及其评论都会从任务中移除。需要恢复时可运行 ./inkloop restore "+node.id+"。";
  $("#confirmDelete").showModal();
};
async function deleteNode(node) {
  if (saving) return;
  saving = true;
  syncButton();
  $("#error").textContent = "";
  try {
    const response = await fetch("/api/nodes/delete",{
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify({id:node.id,revision:node.revision})
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || "请稍后重试");
    for (const id of result.deleted || [node.id]) drafts.delete(id);
    if ((result.deleted || [node.id]).includes(selected)) choose(null);
    manual = false;
    previous = null;
    await loading;
  } catch (error) {
    $("#error").textContent = "未确认删除。"+error.message;
    return;
  } finally {
    saving = false;
    syncButton();
  }
  await load();
}
$("#cancelNode").onclick = () => dialog.close();
dialog.oncancel = e => {if (saving) e.preventDefault();};
shortcuts($("#nodeBody"),$("#nodeForm"));
$("#nodeForm").onsubmit = async e => {
  e.preventDefault();
  if (saving || !dialogMode) return;
  const values = {title:$("#nodeTitle").value.trim(),body:$("#nodeBody").value};
  if (!values.title) {
    $("#formError").textContent="请填写标题";
    $("#nodeTitle").focus();
    return;
  }
  let url = "/api/requirements";
  if (dialogMode.type === "edit") {
    url = "/api/nodes/update";
    Object.assign(values,{id:dialogMode.node.id,revision:dialogMode.node.revision,status:$("#nodeStatus").value});
  } else if (dialogMode.type === "stage") {
    url = "/api/requirements/stage";
    Object.assign(values,{requirement:dialogMode.requirement,kind:dialogMode.kind});
  }
  const form = e.currentTarget;
  saving = true;
  for (const input of form.elements) input.disabled = true;
  try {
    const response = await fetch(url,{
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify(values)
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || "保存失败，请稍后再试");
    await loading;
    dialog.close();
    const id = result.id;
    if (dialogMode.type !== "edit" || dialogMode.node.status !== values.status) {
      $("#filter").value = $("#filter").dataset.last = "all";
      manual = false;
    }
    choose(id);
    collapsed = phone.matches && dialogMode.type !== "edit";
    previous = null;
  } catch (error) {
    $("#formError").textContent = error.message;
    return;
  } finally {
    saving = false;
    for (const input of form.elements) input.disabled = false;
  }
  await load();
};

$("#filter").onchange = e => {
  if (!task || saving || !leaveEditor()) {e.target.value = e.target.dataset.last || "all";return;}
  e.target.dataset.last = e.target.value;
  // On a new filter, start on a matching stage, not a dimmed neighbour.
  const active = task.nodes.find(n => n.id === selected);
  if (active && e.target.value !== "all" && active.status !== e.target.value &&
      !(e.target.value === "pending" && active.comments.some(c => c.pending))) choose(null);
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
$("#deleteNow").onclick = () => {
  $("#confirmDelete").close();
  if (!deleting) return;
  if (deleting.type === "node") deleteNode(deleting.node);
  else change(deleting.item,"delete");
};
field.oninput = syncButton;
shortcuts(field,$("#composer"));
$("#composer").onsubmit = e => {
  e.preventDefault();
  if (!saving && !editing && field.value.trim()) change(null,"",field.value);
};
load();
setInterval(load,2500);
