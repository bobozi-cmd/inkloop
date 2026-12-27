import { $ } from "./panel.js";

export class CanvasView {
  constructor(getTask) {
    this.getTask = getTask;
    this.canvasEl = $(".canvas");
    this.stageEl = $("#stage");
    this.linksEl = $("#links");
    this.rootEl = $("#root");
    this.nodesEl = $("#nodes");
    this.scaleEl = $("#scale");
    this.x = 0;
    this.y = 0;
    this.zoom = 1;
    this.manual = false;
    this.drag = null;
    this.bindEvents();
  }

  resetViewport() {
    this.manual = false;
  }

  position() {
    const w = this.canvasEl.clientWidth;
    const h = this.canvasEl.clientHeight;
    this.x = Math.min(w - 55, Math.max(55 - this.stageEl.offsetWidth * this.zoom, this.x));
    this.y = Math.min(h - 55, Math.max(55 - this.stageEl.offsetHeight * this.zoom, this.y));
    this.stageEl.style.transform = `translate(${this.x}px,${this.y}px) scale(${this.zoom})`;
    this.scaleEl.textContent = Math.round(this.zoom * 100) + "%";
  }

  _drawLink(d, picked, arrow = false, muted = false) {
    const line = document.createElementNS(this.linksEl.namespaceURI, "path");
    line.setAttribute("d", d);
    if (arrow) line.classList.add("arrow");
    if (muted) line.classList.add("muted");
    if (picked) {
      line.classList.add("picked");
      this.linksEl.append(line);
    } else {
      this.linksEl.prepend(line);
    }
  }

  static _place(card, left, top) {
    card.style.left = left + "px";
    card.style.top = top + "px";
  }

  _connectHorizontal(x1, y1, x2, y2, picked, muted) {
    const d =
      Math.abs(y1 - y2) < 1
        ? `M${x1} ${y1} H${x2 - 5} m-5 -4 l5 4 -5 4`
        : `M${x1} ${y1} C${(x1 + x2) / 2} ${y1} ${(x1 + x2) / 2} ${y2} ${x2 - 5} ${y2} m-5 -4 l5 4 -5 4`;
    this._drawLink(d, picked, true, muted);
  }

  layout(task) {
    if (!task) return;
    const w = this.canvasEl.clientWidth;
    const h = this.canvasEl.clientHeight - 56;
    const compact = w < 610;
    const items = [...this.nodesEl.children];
    const unboundMap = new Map();
    const boundMap = new Map();
    for (const item of items) {
      if (!item.dataset.group) continue;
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
    this.stageEl.classList.toggle("hasFlows", unboundRows.length > 0 || hasBoundStages);
    this.linksEl.replaceChildren();
    this.rootEl.hidden = boundRows.length === 0;
    const selectedEl = $("#nodes [aria-pressed=true]");
    const selectedGroup = selectedEl?.dataset.group;
    const stackGap = 12;

    const layoutRow = (id, cols, originX, originY, colWidth, gutter) => {
      const picked = id === selectedGroup;
      const isBucket = cols[0][0]?.dataset.bucket === "done";
      if (isBucket) {
        const bucketCard = cols[0][0];
        const bucketWidth = compact ? Math.max(220, colWidth) : Math.min(400, Math.max(320, colWidth * 1.48));
        bucketCard.style.width = bucketWidth + "px";
        CanvasView._place(bucketCard, originX, originY);
        const bh = bucketCard.offsetHeight;
        return { height: bh, rootMid: originY + bh / 2 };
      }
      for (const col of cols) for (const card of col) card.style.width = colWidth + "px";
      if (compact) {
        let yCur = originY;
        const ordered = [...cols[0], ...cols[1], ...cols[2]];
        for (const [idx, card] of ordered.entries()) {
          const indent = Number(card.dataset.col) > 0 ? 18 : 0;
          CanvasView._place(card, originX + indent, yCur);
          if (idx > 0) {
            const mid = originX + indent + colWidth / 2;
            this._drawLink(
              `M${mid} ${yCur - gutter + 3} V${yCur - 5} m-4 -5 l4 5 4 -5`,
              picked,
              true,
              card.dataset.rejected === "1"
            );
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
          CanvasView._place(card, xCol, yCur);
          coords[c].push({ card, left: xCol, right: xCol + colWidth, mid: yCur + card.offsetHeight / 2 });
          yCur += card.offsetHeight + stackGap;
        }
      }
      const rootPos = coords[0][0];
      if (rootPos) {
        for (const des of coords[1]) {
          this._connectHorizontal(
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
          this._connectHorizontal(from.right + 3, from.mid, imp.left, imp.mid, picked, imp.card.dataset.rejected === "1");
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
      const rootWidth = compact ? baseWidth : hasBoundStages ? 236 : Math.min(268, baseWidth * 0.4);
      const cardWidth = compact ? baseWidth - 44 : hasBoundStages ? 232 : Math.min(278, baseWidth * 0.4);
      const treeGap = compact ? 26 : hasBoundStages ? 76 : Math.max(64, baseWidth - rootWidth - cardWidth);
      const treeLeft = compact ? 26 : rootWidth + treeGap;
      const hasBucket = boundRows.some(([, cols]) => cols[0][0]?.dataset.bucket === "done");
      const bucketWidth = compact ? Math.max(220, cardWidth) : Math.min(400, Math.max(320, cardWidth * 1.48));
      const rightSpan = Math.max(
        boundCols * cardWidth + (boundCols - 1) * gutter,
        hasBucket ? bucketWidth : 0
      );
      const boundWidth = compact ? baseWidth : treeLeft + rightSpan;
      stageWidth = Math.max(stageWidth, boundWidth);
      this.rootEl.style.width = rootWidth + "px";
      const rh = this.rootEl.offsetHeight;
      const rowTops = [];
      let colHeight = 0;
      for (const [id, cols] of boundRows) {
        const isBucket = cols[0][0]?.dataset.bucket === "done";
        let hRow;
        if (isBucket) {
          cols[0][0].style.width = bucketWidth + "px";
          hRow = cols[0][0].offsetHeight;
        } else {
          for (const col of cols) for (const card of col) card.style.width = cardWidth + "px";
          if (compact) {
            const ordered = [...cols[0], ...cols[1], ...cols[2]];
            hRow = ordered.reduce((s, c) => s + c.offsetHeight + gutter, -gutter);
          } else {
            const ch = cols.map(col => (col.length ? col.reduce((s, c) => s + c.offsetHeight + stackGap, -stackGap) : 0));
            hRow = Math.max(...ch, 0);
          }
        }
        rowTops.push({ id, cols, height: hRow });
        colHeight += hRow + gap;
      }
      colHeight -= gap;
      const sectionHeight = compact ? rh + colHeight + 22 : Math.max(colHeight, rh);
      CanvasView._place(this.rootEl, 0, compact ? top : top + (sectionHeight - rh) / 2);
      let itemTop = top + (compact ? rh + 22 : (sectionHeight - colHeight) / 2);
      for (const row of rowTops) {
        const { rootMid } = layoutRow(row.id, row.cols, treeLeft, itemTop, cardWidth, gutter);
        const center = (rootWidth + treeLeft) / 2;
        const d = compact
          ? `M10 ${top + rh} V${rootMid - 12} Q10 ${rootMid} 22 ${rootMid} H${treeLeft}`
          : `M${rootWidth} ${top + sectionHeight / 2} C${center} ${top + sectionHeight / 2} ${center} ${rootMid} ${treeLeft} ${rootMid}`;
        this._drawLink(d, row.id === selectedGroup);
        itemTop += row.height + gap;
      }
      top += sectionHeight;
    } else if (unboundRows.length) {
      top -= compact ? 26 : 30;
    }

    this.stageEl.style.width = stageWidth + "px";
    this.stageEl.style.height = Math.max(top, 120) + "px";
    if (!this.manual) {
      this.zoom = Math.max(0.25, Math.min(compact ? 1 : 1.1, (w - 28) / stageWidth, (h - 28) / Math.max(top, 1)));
      this.x = (w - stageWidth * this.zoom) / 2;
      this.y = Math.max(14, (h - top * this.zoom) / 2);
    }
    this.position();
  }

  scaleTo(value, cx = this.canvasEl.clientWidth / 2, cy = this.canvasEl.clientHeight / 2) {
    const next = Math.max(0.25, Math.min(2, value));
    this.x = cx - ((cx - this.x) * next) / this.zoom;
    this.y = cy - ((cy - this.y) * next) / this.zoom;
    this.zoom = next;
    this.manual = true;
    this.position();
  }

  bindEvents() {
    $("#plus").onclick = () => this.scaleTo(this.zoom * 1.2);
    $("#minus").onclick = () => this.scaleTo(this.zoom / 1.2);
    $("#scale").onclick = () => this.scaleTo(1);
    $("#fitView").onclick = () => {
      this.manual = false;
      this.layout(this.getTask());
    };
    this.canvasEl.onpointerdown = e => {
      if (e.target.closest("button, .doneBucketList") || e.button !== 0) return;
      this.canvasEl.setPointerCapture(e.pointerId);
      this.drag = [e.clientX - this.x, e.clientY - this.y];
      this.canvasEl.classList.add("drag");
    };
    this.canvasEl.onpointermove = e => {
      if (!this.drag) return;
      this.manual = true;
      this.x = e.clientX - this.drag[0];
      this.y = e.clientY - this.drag[1];
      this.position();
    };
    this.canvasEl.onlostpointercapture = () => {
      this.drag = null;
      this.canvasEl.classList.remove("drag");
    };
    this.canvasEl.addEventListener(
      "wheel",
      e => {
        e.preventDefault();
        const rect = this.canvasEl.getBoundingClientRect();
        this.scaleTo(this.zoom * Math.exp(-e.deltaY * 0.0015), e.clientX - rect.left, e.clientY - rect.top);
      },
      { passive: false }
    );
    new ResizeObserver(() => {
      this.manual = false;
      this.layout(this.getTask());
    }).observe(this.canvasEl);
  }
}
