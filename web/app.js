const $ = sel => document.querySelector(sel);
const labels = {todo:"待开始", active:"进行中", done:"已完成", blocked:"受阻", rejected:"已否决"};
const kinds = {request:"需求",design:"设计",implementation:"实现"};
const stageOrder = ["node","request","design","implementation"];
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
function link(d, picked, arrow=false, muted=false) {
  const links = $("#links");
  const line = document.createElementNS(links.namespaceURI,"path");
  line.setAttribute("d", d);
  if (arrow) line.classList.add("arrow");
  if (muted) line.classList.add("muted");
  if (picked) {line.classList.add("picked"); links.append(line);}
  else links.prepend(line);
}
function place(card, left, top) {
  card.style.left = left+"px";
  card.style.top = top+"px";
}
function connectHorizontal(x1, y1, x2, y2, picked, muted) {
  const d = Math.abs(y1-y2) < 1
    ? `M${x1} ${y1} H${x2-5} m-5 -4 l5 4 -5 4`
    : `M${x1} ${y1} C${(x1+x2)/2} ${y1} ${(x1+x2)/2} ${y2} ${x2-5} ${y2} m-5 -4 l5 4 -5 4`;
  link(d, picked, true, muted);
}
function layout() {
  if (!task) return;
  const w = canvas.clientWidth, h = canvas.clientHeight - 56;
  const compact = w < 610;
  const root = $("#root"), items = [...$("#nodes").children];
  const unboundMap = new Map(), boundMap = new Map();
  for (const item of items) {
    const target = item.dataset.bound === "1" ? boundMap : unboundMap;
    const key = item.dataset.group;
    if (!target.has(key)) target.set(key, [[], [], []]);
    target.get(key)[Number(item.dataset.col)].push(item);
  }
  const unboundRows = [...unboundMap.entries()];
  const boundRows = [...boundMap.entries()];
  const hasBoundStages = boundRows.some(([, cols]) => cols[1].length || cols[2].length);
  const boundCols = boundRows.reduce((max, [, cols]) => Math.max(max, cols[2].length ? 3 : cols[1].length ? 2 : 1), 1);
  stage.classList.toggle("hasFlows", unboundRows.length > 0 || hasBoundStages);
  $("#links").replaceChildren();
  root.hidden = boundRows.length === 0;
  const selectedEl = $("#nodes [aria-pressed=true]");
  const selectedGroup = selectedEl?.dataset.group;
  const stackGap = 12;

  const layoutRow = (id, cols, originX, originY, colWidth, gutter) => {
    const picked = id === selectedGroup;
    for (const col of cols) for (const card of col) card.style.width = colWidth+"px";
    if (compact) {
      let yCur = originY;
      const ordered = [...cols[0], ...cols[1], ...cols[2]];
      for (const [idx, card] of ordered.entries()) {
        const indent = Number(card.dataset.col) > 0 ? 18 : 0;
        place(card, originX + indent, yCur);
        if (idx > 0) {
          const mid = originX + indent + colWidth / 2;
          link(`M${mid} ${yCur-gutter+3} V${yCur-5} m-4 -5 l4 5 4 -5`, picked, true, card.dataset.rejected === "1");
        }
        yCur += card.offsetHeight + gutter;
      }
      return {height: Math.max(0, yCur - originY - gutter), rootMid: originY + (ordered[0]?.offsetHeight || 0)/2};
    }
    const colHeights = cols.map(col => col.length ? col.reduce((s, c) => s + c.offsetHeight + stackGap, -stackGap) : 0);
    const rowHeight = Math.max(...colHeights, 0);
    const coords = [[], [], []];
    for (let c = 0; c < 3; c++) {
      let yCur = originY + (rowHeight - colHeights[c]) / 2;
      const xCol = originX + (colWidth + gutter) * c;
      for (const card of cols[c]) {
        place(card, xCol, yCur);
        coords[c].push({card, left: xCol, right: xCol + colWidth, mid: yCur + card.offsetHeight / 2});
        yCur += card.offsetHeight + stackGap;
      }
    }
    const rootPos = coords[0][0];
    if (rootPos) {
      for (const des of coords[1]) {
        connectHorizontal(rootPos.right + 3, rootPos.mid, des.left, des.mid, picked && des.card.dataset.rejected !== "1", des.card.dataset.rejected === "1");
      }
      const activeDes = coords[1].find(d => d.card.dataset.rejected !== "1") || coords[1][0];
      for (const imp of coords[2]) {
        const from = activeDes || rootPos;
        connectHorizontal(from.right + 3, from.mid, imp.left, imp.mid, picked, imp.card.dataset.rejected === "1");
      }
    }
    return {height: rowHeight, rootMid: rootPos ? rootPos.mid : originY + rowHeight / 2};
  };

  const baseWidth = compact ? Math.max(218, Math.min(305, w - 34)) : Math.min(w - 42, 850);
  const gutter = compact ? 22 : 38;
  let stageWidth = baseWidth;
  let top = 0;

  if (unboundRows.length) {
    const flowWidth = compact ? baseWidth - 18 : Math.min(258, (baseWidth - 2 * gutter) / 3);
    const unboundWidth = compact ? baseWidth : flowWidth * 3 + 2 * gutter;
    stageWidth = Math.max(stageWidth, unboundWidth);
    for (const [id, cols] of unboundRows) {
      const {height} = layoutRow(id, cols, 0, top, flowWidth, gutter);
      top += height + (compact ? 26 : 30);
    }
    top += boundRows.length ? 8 : 0;
  }

  if (boundRows.length) {
    const gap = compact ? 16 : 20;
    const rootWidth = compact ? baseWidth : (hasBoundStages ? 236 : Math.min(268, baseWidth * .4));
    const cardWidth = compact ? baseWidth - 44 : (hasBoundStages ? 232 : Math.min(278, baseWidth * .4));
    const treeGap = compact ? 26 : (hasBoundStages ? 76 : Math.max(64, baseWidth - rootWidth - cardWidth));
    const treeLeft = compact ? 26 : rootWidth + treeGap;
    const boundWidth = compact ? baseWidth : treeLeft + boundCols * cardWidth + (boundCols - 1) * gutter;
    stageWidth = Math.max(stageWidth, boundWidth);
    root.style.width = rootWidth+"px";
    const rh = root.offsetHeight;
    const rowTops = [];
    let colHeight = 0;
    for (const [id, cols] of boundRows) {
      for (const col of cols) for (const card of col) card.style.width = cardWidth+"px";
      let hRow;
      if (compact) {
        const ordered = [...cols[0], ...cols[1], ...cols[2]];
        hRow = ordered.reduce((s, c) => s + c.offsetHeight + gutter, -gutter);
      } else {
        const ch = cols.map(col => col.length ? col.reduce((s, c) => s + c.offsetHeight + stackGap, -stackGap) : 0);
        hRow = Math.max(...ch, 0);
      }
      rowTops.push({id, cols, height: hRow});
      colHeight += hRow + gap;
    }
    colHeight -= gap;
    const sectionHeight = compact ? rh + colHeight + 22 : Math.max(colHeight, rh);
    place(root, 0, compact ? top : top + (sectionHeight - rh) / 2);
    let itemTop = top + (compact ? rh + 22 : (sectionHeight - colHeight) / 2);
    for (const row of rowTops) {
      const {rootMid} = layoutRow(row.id, row.cols, treeLeft, itemTop, cardWidth, gutter);
      const center = (rootWidth + treeLeft) / 2;
      const d = compact
        ? `M10 ${top+rh} V${rootMid-12} Q10 ${rootMid} 22 ${rootMid} H${treeLeft}`
        : `M${rootWidth} ${top+sectionHeight/2} C${center} ${top+sectionHeight/2} ${center} ${rootMid} ${treeLeft} ${rootMid}`;
      link(d, row.id === selectedGroup);
      itemTop += row.height + gap;
    }
    top += sectionHeight;
  } else if (unboundRows.length) {
    top -= compact ? 26 : 30;
  }

  stage.style.width = stageWidth+"px";
  stage.style.height = Math.max(top, 120)+"px";
  if (!manual) {
    zoom = Math.max(.25, Math.min(compact ? 1 : 1.1, (w - 28) / stageWidth, (h - 28) / Math.max(top, 1)));
    x = (w - stageWidth * zoom) / 2;
    y = Math.max(14, (h - top * zoom) / 2);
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
  item.dataset.group = n.requirement_id || n.id;
  item.dataset.bound = n.bound ? "1" : "0";
  item.dataset.col = n.kind === "implementation" ? "2" : n.kind === "design" ? "1" : "0";
  item.dataset.rejected = n.status === "rejected" ? "1" : "0";
  const head = el("span","row");
  head.append(el("span","id",n.id),pill(n.status));
  const meta = el("span","meta");
  meta.append(icon("bubble"),n.comments.length+" 条评论");
  const pending = n.comments.filter(c => c.pending).length;
  if (pending) meta.append(el("span","waiting",pending+" 条待回复"));
  if (n.kind !== "node") {
    item.classList.add("flowCard");
    head.replaceChildren(el("span","stageLabel "+n.kind,kinds[n.kind]),pill(n.status));
    const tally = el("span","tally");
    tally.append(icon("bubble"),String(n.comments.length));
    if (pending) tally.append(el("span","waiting",pending+" 待回复"));
    meta.replaceChildren(el("span","id",n.id),tally);
    item.title = n.title;
  }
  if (!matches) item.classList.add("dim");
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
  const groups = new Map();
  for (const n of nodes) {
    const key = n.requirement_id || n.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(n);
  }
  for (const group of groups.values()) {
    group.sort((a,b) => {
      const diff = stageOrder.indexOf(a.kind) - stageOrder.indexOf(b.kind);
      if (diff) return diff;
      const rej = (a.status === "rejected" ? 1 : 0) - (b.status === "rejected" ? 1 : 0);
      return rej || a.id.localeCompare(b.id);
    });
  }
  const boundGroups = [...groups.values()].filter(g => g[0].bound && g[0].status !== "rejected");
  const done = boundGroups.filter(g => {
    const impl = g.find(n => n.kind === "implementation" && n.status !== "rejected");
    return (impl || g[0]).status === "done";
  }).length;
  $("#newReq").disabled = false;
  $("#title").textContent = task.title;
  $("#goal").textContent = task.goal;
  $("#fraction").textContent = done+" / "+boundGroups.length+" 完成";
  $("#bar").max = boundGroups.length || 1;
  $("#bar").value = done;
  const filter = $("#filter").value;
  const matches = n => filter === "all" || n.status === filter ||
    (filter === "pending" && n.comments.some(c => c.pending));
  const unbound = [...groups.values()].filter(g => !g[0].bound).reverse().filter(g => g.some(matches)).flat();
  const bound = [...groups.values()].filter(g => g[0].bound).filter(g => g.some(matches)).flat();
  const shown = [...unbound, ...bound];
  const current = shown.find(n => n.id === selected) ||
    shown.find(n => matches(n) && n.status === "active") || shown.find(matches);
  choose(current?.id);
  panel.hidden = !current || collapsed;
  $("#reveal").hidden = !current || !collapsed;
  const list = $("#nodes");
  list.replaceChildren(...shown.map(n => nodeButton(n, matches(n))));
  if (!current) {
    const hint = el("div","",nodes.length ? "没有符合条件的节点" : "点击顶部「新建需求」开始。");
    hint.id="noMatch";list.append(hint);
  }
  layout();
  if (!current) return;
  $("#name").textContent = current.title;
  $("#ref").textContent = current.id;
  $("#body").textContent = current.body || (hints[current.kind] ? "点击右上角的铅笔，"+hints[current.kind] : "");
  $("#kind").hidden = current.kind === "node";
  $("#kind").className = "stageLabel "+current.kind;
  $("#kind").textContent = kinds[current.kind] || "";
  const rootId = current.requirement_id || current.id;
  const group = groups.get(rootId) || [current];
  const rootNode = group[0];
  $("#context").hidden = rootNode === current;
  $("#context").textContent = rootNode ? "所属 · "+rootNode.id+" "+rootNode.title : "";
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
  if (current.status === "rejected") {
    addAction("重新打开", "stageBtn", () => reopenNode(current));
  } else if (rootNode.status !== "rejected") {
    if (!activeDesign) {
      addAction("+ 添加设计", "stageBtn", () => openNodeDialog({type:"stage", requirement:rootNode.id, kind:"design", parent:rootNode.id}));
    } else if (!rootNode.bound) {
      addAction("纳入当前任务", "stageBtn bindBtn", () => toggleBind(current, true));
    } else if (!activeImpl) {
      addAction("+ 添加实现", "stageBtn", () => openNodeDialog({type:"stage", requirement:rootNode.id, kind:"implementation", parent:activeDesign.id}));
    }
    if (rootNode.bound && rootNode.kind === "request" && !activeImpl) {
      addAction("移出任务", "stageBtn subtleBtn", () => toggleBind(current, false));
    }
    if (current.kind === "request") {
      addAction("否决需求", "stageBtn rejectBtn", () => openRejectDialog(current));
    } else if (current.kind === "design" && !activeImpl) {
      addAction("否决当前设计", "stageBtn rejectBtn", () => openRejectDialog(current));
    }
  }
  actions.hidden = actions.children.length === 0;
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
        if (editing || saving || $("#confirmDelete").open || $("#rejectDialog").open) {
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
    $("#nodeState").hidden = node.status === "rejected";
    $("#nodeStatus").value = node.status === "rejected" ? "todo" : node.status;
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
  const downstream = node.requirement_id && node.kind !== "implementation" && node.status !== "rejected"
    ? task.nodes.filter(n => n.requirement_id === node.requirement_id && n.id !== node.id &&
        (node.id === node.requirement_id || n.kind === "implementation"))
      .sort((a,b) => stageOrder.indexOf(a.kind)-stageOrder.indexOf(b.kind))
    : [];
  deleting = {type:"node",node};
  $("#deleteTitle").textContent = "删除这个节点？";
  $("#deleteText").textContent = downstream.length
    ? node.id+" 以及下游节点 "+downstream.map(n => n.id).join("、")+" 和它们的评论都会从任务中移除。需要恢复时可运行 ./inkloop restore "+node.id+"。"
    : node.id+"（"+node.title+"）及其评论都会从任务中移除。需要恢复时可运行 ./inkloop restore "+node.id+"。";
  $("#confirmDelete").showModal();
};
async function mutateNode(url, payload, errPrefix="操作失败。") {
  if (saving) return null;
  saving = true;
  syncButton();
  $("#error").textContent = "";
  try {
    const response = await fetch(url,{
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify(payload)
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || "请稍后重试");
    manual = false;
    previous = null;
    await loading;
    return result;
  } catch (error) {
    $("#error").textContent = errPrefix + error.message;
    return null;
  } finally {
    saving = false;
    syncButton();
  }
}
async function deleteNode(node) {
  const result = await mutateNode("/api/nodes/delete",{id:node.id,revision:node.revision},"未确认删除。");
  if (!result) return;
  for (const id of result.deleted || [node.id]) drafts.delete(id);
  if ((result.deleted || [node.id]).includes(selected)) choose(null);
  await load();
}
async function toggleBind(node, bind) {
  const result = await mutateNode(bind ? "/api/nodes/bind" : "/api/nodes/unbind",
    {id:node.id,revision:node.revision}, bind ? "纳入任务失败。" : "移出任务失败。");
  if (result) await load();
}
async function reopenNode(node) {
  const result = await mutateNode("/api/nodes/update",
    {id:node.id,revision:node.revision,status:"todo"}, "重新打开失败。");
  if (result) await load();
}
const rejectDialog = $("#rejectDialog");
let rejectingNode = null;
function openRejectDialog(node) {
  if (!task || saving || !leaveEditor()) return;
  rejectingNode = node;
  const isReq = node.kind === "request";
  $("#rejectTitle").textContent = isReq ? "否决这条需求？" : "否决当前设计？";
  $("#rejectText").textContent = isReq
    ? "否决后，"+node.id+" 及关联阶段都会标记为「已否决」并移出当前任务，不再计入任务进度。后续可随时重新打开。"
    : "仅否决 "+node.id+" 这套设计方案，需求本身保持有效，你可以随后点击「+ 添加设计」提出新方案。";
  $("#rejectReason").value = "";
  $("#rejectError").textContent = "";
  rejectDialog.showModal();
}
$("#cancelReject").onclick = () => rejectDialog.close();
rejectDialog.oncancel = e => {if (saving) e.preventDefault();};
shortcuts($("#rejectReason"),$("#rejectForm"));
$("#rejectForm").onsubmit = async e => {
  e.preventDefault();
  if (saving || !rejectingNode) return;
  const form = e.currentTarget;
  saving = true;
  for (const input of form.elements) input.disabled = true;
  $("#rejectError").textContent = "";
  try {
    const response = await fetch("/api/nodes/reject",{
      method:"POST",headers:{"Content-Type":"application/json","X-Inkloop":task.token},
      body:JSON.stringify({id:rejectingNode.id,revision:rejectingNode.revision,reason:$("#rejectReason").value.trim()})
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || "否决失败，请稍后重试");
    await loading;
    rejectDialog.close();
    manual = false;
    previous = null;
  } catch (error) {
    $("#rejectError").textContent = error.message;
    return;
  } finally {
    saving = false;
    for (const input of form.elements) input.disabled = false;
  }
  await load();
};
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
    const status = dialogMode.node.status === "rejected" ? "rejected" : $("#nodeStatus").value;
    Object.assign(values,{id:dialogMode.node.id,revision:dialogMode.node.revision,status});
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
