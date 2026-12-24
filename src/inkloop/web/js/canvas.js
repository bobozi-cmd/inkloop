import { $ } from "./panel.js";

const canvas = $(".canvas");
const stage = $("#stage");

let x = 0;
let y = 0;
let zoom = 1;
let manual = false;
let drag = null;

function position() {
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  x = Math.min(w - 55, Math.max(55 - stage.offsetWidth * zoom, x));
  y = Math.min(h - 55, Math.max(55 - stage.offsetHeight * zoom, y));
  stage.style.transform = "translate(" + x + "px," + y + "px) scale(" + zoom + ")";
  $("#scale").textContent = Math.round(zoom * 100) + "%";
}

function link(d, picked, arrow = false, muted = false) {
  const links = $("#links");
  const line = document.createElementNS(links.namespaceURI, "path");
  line.setAttribute("d", d);
  if (arrow) line.classList.add("arrow");
  if (muted) line.classList.add("muted");
  if (picked) {
    line.classList.add("picked");
    links.append(line);
  } else {
    links.prepend(line);
  }
}

function place(card, left, top) {
  card.style.left = left + "px";
  card.style.top = top + "px";
}

function connectHorizontal(x1, y1, x2, y2, picked, muted) {
  const d = Math.abs(y1 - y2) < 1
    ? `M${x1} ${y1} H${x2 - 5} m-5 -4 l5 4 -5 4`
    : `M${x1} ${y1} C${(x1 + x2) / 2} ${y1} ${(x1 + x2) / 2} ${y2} ${x2 - 5} ${y2} m-5 -4 l5 4 -5 4`;
  link(d, picked, true, muted);
}

export function resetViewport() {
  manual = false;
}

export function layout(task) {
  if (!task) return;
  const w = canvas.clientWidth;
  const h = canvas.clientHeight - 56;
  const compact = w < 610;
  const root = $("#root");
  const items = [...$("#nodes").children];
  const unboundMap = new Map();
  const boundMap = new Map();
  for (const item of items) {
    const target = item.dataset.bound === "1" ? boundMap : unboundMap;
    const key = item.dataset.group;
    if (!target.has(key)) target.set(key, [[], [], []]);
    target.get(key)[Number(item.dataset.col)].push(item);
  }
  const unboundRows = [...unboundMap.entries()];
  const boundRows = [...boundMap.entries()];
  const hasBoundStages = boundRows.some(([, cols]) => cols[1].length || cols[2].length);
  const boundCols = boundRows.reduce(
    (max, [, cols]) => Math.max(max, cols[2].length ? 3 : cols[1].length ? 2 : 1),
    1
  );
  stage.classList.toggle("hasFlows", unboundRows.length > 0 || hasBoundStages);
  $("#links").replaceChildren();
  root.hidden = boundRows.length === 0;
  const selectedEl = $("#nodes [aria-pressed=true]");
  const selectedGroup = selectedEl?.dataset.group;
  const stackGap = 12;

  const layoutRow = (id, cols, originX, originY, colWidth, gutter) => {
    const picked = id === selectedGroup;
    for (const col of cols) for (const card of col) card.style.width = colWidth + "px";
    if (compact) {
      let yCur = originY;
      const ordered = [...cols[0], ...cols[1], ...cols[2]];
      for (const [idx, card] of ordered.entries()) {
        const indent = Number(card.dataset.col) > 0 ? 18 : 0;
        place(card, originX + indent, yCur);
        if (idx > 0) {
          const mid = originX + indent + colWidth / 2;
          link(`M${mid} ${yCur - gutter + 3} V${yCur - 5} m-4 -5 l4 5 4 -5`, picked, true, card.dataset.rejected === "1");
        }
        yCur += card.offsetHeight + gutter;
      }
      return { height: Math.max(0, yCur - originY - gutter), rootMid: originY + (ordered[0]?.offsetHeight || 0) / 2 };
    }
    const colHeights = cols.map(col => (col.length ? col.reduce((s, c) => s + c.offsetHeight + stackGap, -stackGap) : 0));
    const rowHeight = Math.max(...colHeights, 0);
    const coords = [[], [], []];
    for (let c = 0; c < 3; c++) {
      let yCur = originY + (rowHeight - colHeights[c]) / 2;
      const xCol = originX + (colWidth + gutter) * c;
      for (const card of cols[c]) {
        place(card, xCol, yCur);
        coords[c].push({ card, left: xCol, right: xCol + colWidth, mid: yCur + card.offsetHeight / 2 });
        yCur += card.offsetHeight + stackGap;
      }
    }
    const rootPos = coords[0][0];
    if (rootPos) {
      for (const des of coords[1]) {
        connectHorizontal(
          rootPos.right + 3,
          rootPos.mid,
          des.left,
          des.mid,
          picked && des.card.dataset.rejected !== "1",
          des.card.dataset.rejected === "1"
        );
      }
      const activeDes = coords[1].find(d => d.card.dataset.rejected !== "1") || coords[1][0];
      for (const imp of coords[2]) {
        const from = activeDes || rootPos;
        connectHorizontal(from.right + 3, from.mid, imp.left, imp.mid, picked, imp.card.dataset.rejected === "1");
      }
    }
    return { height: rowHeight, rootMid: rootPos ? rootPos.mid : originY + rowHeight / 2 };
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
      const { height } = layoutRow(id, cols, 0, top, flowWidth, gutter);
      top += height + (compact ? 26 : 30);
    }
    top += boundRows.length ? 8 : 0;
  }

  if (boundRows.length) {
    const gap = compact ? 16 : 20;
    const rootWidth = compact ? baseWidth : (hasBoundStages ? 236 : Math.min(268, baseWidth * 0.4));
    const cardWidth = compact ? baseWidth - 44 : (hasBoundStages ? 232 : Math.min(278, baseWidth * 0.4));
    const treeGap = compact ? 26 : (hasBoundStages ? 76 : Math.max(64, baseWidth - rootWidth - cardWidth));
    const treeLeft = compact ? 26 : rootWidth + treeGap;
    const boundWidth = compact ? baseWidth : treeLeft + boundCols * cardWidth + (boundCols - 1) * gutter;
    stageWidth = Math.max(stageWidth, boundWidth);
    root.style.width = rootWidth + "px";
    const rh = root.offsetHeight;
    const rowTops = [];
    let colHeight = 0;
    for (const [id, cols] of boundRows) {
      for (const col of cols) for (const card of col) card.style.width = cardWidth + "px";
      let hRow;
      if (compact) {
        const ordered = [...cols[0], ...cols[1], ...cols[2]];
        hRow = ordered.reduce((s, c) => s + c.offsetHeight + gutter, -gutter);
      } else {
        const ch = cols.map(col => (col.length ? col.reduce((s, c) => s + c.offsetHeight + stackGap, -stackGap) : 0));
        hRow = Math.max(...ch, 0);
      }
      rowTops.push({ id, cols, height: hRow });
      colHeight += hRow + gap;
    }
    colHeight -= gap;
    const sectionHeight = compact ? rh + colHeight + 22 : Math.max(colHeight, rh);
    place(root, 0, compact ? top : top + (sectionHeight - rh) / 2);
    let itemTop = top + (compact ? rh + 22 : (sectionHeight - colHeight) / 2);
    for (const row of rowTops) {
      const { rootMid } = layoutRow(row.id, row.cols, treeLeft, itemTop, cardWidth, gutter);
      const center = (rootWidth + treeLeft) / 2;
      const d = compact
        ? `M10 ${top + rh} V${rootMid - 12} Q10 ${rootMid} 22 ${rootMid} H${treeLeft}`
        : `M${rootWidth} ${top + sectionHeight / 2} C${center} ${top + sectionHeight / 2} ${center} ${rootMid} ${treeLeft} ${rootMid}`;
      link(d, row.id === selectedGroup);
      itemTop += row.height + gap;
    }
    top += sectionHeight;
  } else if (unboundRows.length) {
    top -= compact ? 26 : 30;
  }

  stage.style.width = stageWidth + "px";
  stage.style.height = Math.max(top, 120) + "px";
  if (!manual) {
    zoom = Math.max(0.25, Math.min(compact ? 1 : 1.1, (w - 28) / stageWidth, (h - 28) / Math.max(top, 1)));
    x = (w - stageWidth * zoom) / 2;
    y = Math.max(14, (h - top * zoom) / 2);
  }
  position();
}

function scaleTo(value, cx = canvas.clientWidth / 2, cy = canvas.clientHeight / 2) {
  const next = Math.max(0.25, Math.min(2, value));
  x = cx - ((cx - x) * next) / zoom;
  y = cy - ((cy - y) * next) / zoom;
  zoom = next;
  manual = true;
  position();
}

export function initCanvas(getTask) {
  $("#plus").onclick = () => scaleTo(zoom * 1.2);
  $("#minus").onclick = () => scaleTo(zoom / 1.2);
  $("#scale").onclick = () => scaleTo(1);
  $("#fitView").onclick = () => {
    manual = false;
    layout(getTask());
  };
  canvas.onpointerdown = e => {
    if (e.target.closest("button") || e.button !== 0) return;
    canvas.setPointerCapture(e.pointerId);
    drag = [e.clientX - x, e.clientY - y];
    canvas.classList.add("drag");
  };
  canvas.onpointermove = e => {
    if (!drag) return;
    manual = true;
    x = e.clientX - drag[0];
    y = e.clientY - drag[1];
    position();
  };
  canvas.onlostpointercapture = () => {
    drag = null;
    canvas.classList.remove("drag");
  };
  canvas.addEventListener(
    "wheel",
    e => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      scaleTo(zoom * Math.exp(-e.deltaY * 0.0015), e.clientX - rect.left, e.clientY - rect.top);
    },
    { passive: false }
  );
  new ResizeObserver(() => {
    manual = false;
    layout(getTask());
  }).observe(canvas);
}
