import { $ } from "./panel.js";
import { TaskStore } from "./store.js";

/**
 * Compute topological layers (longest incoming path depth) for a DAG.
 * Exported so Node.js unit tests can verify DAG layering deterministically.
 */
export function computeTopologicalLayers(nodeIds, edges, rootOrder = []) {
  const idSet = new Set(nodeIds);
  const incoming = new Map(nodeIds.map(id => [id, []]));
  const outgoing = new Map(nodeIds.map(id => [id, []]));
  const indeg = new Map(nodeIds.map(id => [id, 0]));

  for (const e of edges) {
    if (!idSet.has(e.from) || !idSet.has(e.to) || e.from === e.to) continue;
    outgoing.get(e.from).push(e.to);
    incoming.get(e.to).push(e.from);
    indeg.set(e.to, indeg.get(e.to) + 1);
  }

  const orderIndex = new Map(rootOrder.map((id, idx) => [id, idx]));
  const queue = nodeIds
    .filter(id => indeg.get(id) === 0)
    .sort((a, b) => (orderIndex.get(a) ?? 9999) - (orderIndex.get(b) ?? 9999));

  const layer = new Map(nodeIds.map(id => [id, 0]));
  const topo = [];
  while (queue.length) {
    const u = queue.shift();
    topo.push(u);
    const nextLayer = layer.get(u) + 1;
    for (const v of outgoing.get(u)) {
      if (nextLayer > layer.get(v)) layer.set(v, nextLayer);
      indeg.set(v, indeg.get(v) - 1);
      if (indeg.get(v) === 0) queue.push(v);
    }
  }
  // Fallback for any disconnected/cyclic edge safety
  for (const id of nodeIds) {
    if (!topo.includes(id)) topo.push(id);
  }
  return { layer, topo, incoming, outgoing };
}

export class CanvasView {
  constructor(getPlan) {
    this.getPlan = getPlan;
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

  _drawLink(d, { picked = false, arrow = false, muted = false, depends = false, foldRef = false } = {}) {
    const line = document.createElementNS(this.linksEl.namespaceURI, "path");
    line.setAttribute("d", d);
    if (arrow) line.classList.add("arrow");
    if (muted) line.classList.add("muted");
    if (depends) line.classList.add("dependsEdge");
    if (foldRef) line.classList.add("foldRefEdge");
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

  _connectHorizontal(x1, y1, x2, y2, styleOpts) {
    const dx = Math.max(24, (x2 - x1) * 0.5);
    const d =
      Math.abs(y1 - y2) < 1
        ? `M${x1} ${y1} H${x2 - 5} m-5 -4 l5 4 -5 4`
        : `M${x1} ${y1} C${x1 + dx} ${y1} ${x2 - dx} ${y2} ${x2 - 5} ${y2} m-5 -4 l5 4 -5 4`;
    this._drawLink(d, { ...styleOpts, arrow: true });
  }

  layout(plan) {
    if (!plan) return;
    const w = this.canvasEl.clientWidth;
    const h = this.canvasEl.clientHeight - 56;
    const compact = w < 610;
    const cards = new Map();
    let doneAnchorEl = null;
    let noMatchEl = null;
    for (const item of [...this.nodesEl.children]) {
      if (item.id === "noMatch") {
        noMatchEl = item;
      } else if (item.dataset.anchor === "done") {
        doneAnchorEl = item;
      } else if (item.dataset.nodeId) {
        cards.set(item.dataset.nodeId, item);
      }
    }

    this.linksEl.replaceChildren();
    const showRoot = !plan.focusMode && (cards.size > 0 || Boolean(doneAnchorEl));
    this.rootEl.hidden = !showRoot;

    if (noMatchEl && !cards.size && !doneAnchorEl) {
      CanvasView._place(noMatchEl, 24, 72);
      this.stageEl.style.width = Math.max(320, noMatchEl.offsetWidth + 48) + "px";
      this.stageEl.style.height = "180px";
      if (!this.manual) {
        this.zoom = 1;
        this.x = Math.max(16, (w - this.stageEl.offsetWidth) / 2);
        this.y = 48;
      }
      this.position();
      return;
    }

    const nodeIds = [...cards.keys()];
    const { layer, incoming } = computeTopologicalLayers(nodeIds, plan.visibleEdges, plan.rootIds);

    // Align external cross-group parent nodes in focus mode neatly beside their target's sibling parents.
    if (plan.focusMode && plan.focusedNode) {
      const fId = plan.focusedNode.id;
      const outMap = new Map();
      for (const e of plan.visibleEdges) {
        if (!outMap.has(e.from)) outMap.set(e.from, []);
        outMap.get(e.from).push(e.to);
      }
      for (const id of nodeIds) {
        if (id !== fId && (incoming.get(id) || []).length === 0) {
          const targets = outMap.get(id) || [];
          const minTargetLayer = Math.min(...targets.map(t => layer.get(t) ?? 1));
          if (Number.isFinite(minTargetLayer) && minTargetLayer > 1) {
            layer.set(id, minTargetLayer - 1);
          }
        }
      }
    }

    const maxLayer = nodeIds.reduce((m, id) => Math.max(m, layer.get(id) ?? 0), 0);
    const columns = Array.from({ length: maxLayer + 1 }, () => []);
    for (const id of nodeIds) columns[layer.get(id) ?? 0].push(id);

    const rootRank = new Map(plan.rootIds.map((id, idx) => [id, idx]));
    columns[0].sort(
      (a, b) =>
        (rootRank.get(a) ?? 9999) - (rootRank.get(b) ?? 9999) ||
        TaskStore.nodeNum(b) - TaskStore.nodeNum(a)
    );

    const cardWidth = compact ? Math.max(210, Math.min(280, w - 70)) : 238;
    const rootWidth = compact ? Math.max(220, Math.min(290, w - 40)) : 226;
    const colGap = compact ? 38 : 64;
    const rowGap = 16;
    const topPad = 56;
    const treeGap = compact ? 26 : 68;
    const treeLeft = showRoot ? (compact ? 24 : rootWidth + treeGap) : 20;

    // Set card widths first so offsetHeight measurements are exact.
    for (const [id, elCard] of cards.entries()) {
      elCard.style.width = elCard.classList.contains("deadCapsule") ? "auto" : cardWidth + "px";
      elCard.style.maxWidth = cardWidth + "px";
    }
    if (showRoot) this.rootEl.style.width = rootWidth + "px";

    // Barycenter ordering & vertical placement column-by-column.
    const pos = new Map();
    let maxRight = treeLeft + cardWidth;
    let maxBottom = topPad + 120;

    for (let colIdx = 0; colIdx <= maxLayer; colIdx++) {
      const colIds = columns[colIdx];
      if (colIdx > 0) {
        colIds.sort((a, b) => {
          const avgY = id => {
            const ps = (incoming.get(id) || []).filter(p => pos.has(p));
            if (!ps.length) return 99999;
            return ps.reduce((s, p) => s + pos.get(p).mid, 0) / ps.length;
          };
          const da = avgY(a);
          const db = avgY(b);
          if (Math.abs(da - db) > 1) return da - db;
          const ra = cards.get(a)?.dataset.rejected === "1" ? 1 : 0;
          const rb = cards.get(b)?.dataset.rejected === "1" ? 1 : 0;
          return ra - rb || TaskStore.nodeNum(a) - TaskStore.nodeNum(b);
        });
      }

      const xCol = treeLeft + colIdx * (cardWidth + colGap);
      let cursorY = showRoot && compact ? topPad + this.rootEl.offsetHeight + 26 : topPad;

      for (const id of colIds) {
        const elCard = cards.get(id);
        const hCard = elCard.offsetHeight || 72;
        const wCard = elCard.offsetWidth || cardWidth;
        let targetY = cursorY;
        if (colIdx > 0) {
          const ps = (incoming.get(id) || []).filter(p => pos.has(p));
          if (ps.length) {
            const idealMid = ps.reduce((s, p) => s + pos.get(p).mid, 0) / ps.length;
            targetY = Math.max(cursorY, idealMid - hCard / 2);
          }
        }
        CanvasView._place(elCard, xCol, targetY);
        pos.set(id, { left: xCol, right: xCol + wCard, top: targetY, mid: targetY + hCard / 2, height: hCard });
        cursorY = targetY + hCard + rowGap;
        maxRight = Math.max(maxRight, xCol + wCard);
        maxBottom = Math.max(maxBottom, targetY + hCard);
      }
    }

    // Place compact folded "已完成交付 (+N 组)" anchor node at bottom of Layer 0.
    let doneAnchorPos = null;
    if (doneAnchorEl) {
      const col0Bottom = columns[0].reduce((m, id) => Math.max(m, pos.get(id)?.top + pos.get(id)?.height || 0), 0);
      const anchorY = col0Bottom ? col0Bottom + 24 : showRoot && compact ? topPad + this.rootEl.offsetHeight + 26 : topPad + 20;
      CanvasView._place(doneAnchorEl, treeLeft, anchorY);
      const ah = doneAnchorEl.offsetHeight || 38;
      const aw = doneAnchorEl.offsetWidth || 240;
      doneAnchorPos = { left: treeLeft, right: treeLeft + aw, mid: anchorY + ah / 2 };
      maxRight = Math.max(maxRight, treeLeft + aw);
      maxBottom = Math.max(maxBottom, anchorY + ah);
    }

    // Place #root centered vertically against Layer 0 entries (roots + doneAnchor).
    let rootPos = null;
    if (showRoot) {
      const rh = this.rootEl.offsetHeight || 110;
      const rootY = compact ? topPad : Math.max(topPad, (topPad + maxBottom - rh) / 2);
      CanvasView._place(this.rootEl, 16, rootY);
      rootPos = { right: 16 + rootWidth, mid: rootY + rh / 2, bottom: rootY + rh };
      maxBottom = Math.max(maxBottom, rootY + rh);
    }

    // Determine highlighted path (ancestors + descendants of selected node).
    const selectedId = plan.selectedId;
    const highlightIds = new Set();
    if (selectedId && pos.has(selectedId)) {
      highlightIds.add(selectedId);
      // Upstream ancestors
      const upQ = [selectedId];
      while (upQ.length) {
        const cur = upQ.shift();
        for (const e of plan.visibleEdges) {
          if (e.to === cur && !highlightIds.has(e.from)) {
            highlightIds.add(e.from);
            upQ.push(e.from);
          }
        }
      }
      // Downstream descendants
      const downQ = [selectedId];
      while (downQ.length) {
        const cur = downQ.shift();
        for (const e of plan.visibleEdges) {
          if (e.from === cur && !highlightIds.has(e.to)) {
            highlightIds.add(e.to);
            downQ.push(e.to);
          }
        }
      }
    }

    // Draw #root -> Layer 0 root links & doneAnchor link.
    if (rootPos) {
      for (const id of columns[0]) {
        const p = pos.get(id);
        if (!p) continue;
        const picked = highlightIds.has(id);
        if (compact) {
          this._drawLink(`M26 ${rootPos.bottom} V${p.mid - 10} Q26 ${p.mid} 36 ${p.mid} H${p.left}`, { picked });
        } else {
          const midX = (rootPos.right + p.left) / 2;
          this._drawLink(`M${rootPos.right} ${rootPos.mid} C${midX} ${rootPos.mid} ${midX} ${p.mid} ${p.left} ${p.mid}`, {
            picked,
          });
        }
      }
      if (doneAnchorPos) {
        if (compact) {
          this._drawLink(
            `M26 ${rootPos.bottom} V${doneAnchorPos.mid - 10} Q26 ${doneAnchorPos.mid} 36 ${doneAnchorPos.mid} H${doneAnchorPos.left}`,
            { muted: true }
          );
        } else {
          const midX = (rootPos.right + doneAnchorPos.left) / 2;
          this._drawLink(
            `M${rootPos.right} ${rootPos.mid} C${midX} ${rootPos.mid} ${midX} ${doneAnchorPos.mid} ${doneAnchorPos.left} ${doneAnchorPos.mid}`,
            { muted: true }
          );
        }
      }
    }

    // Draw all visible DAG edges (flow, cross-requirement depends, fold-reference, rejected).
    for (const e of plan.visibleEdges) {
      const fromPos = pos.get(e.from);
      const toPos = pos.get(e.to);
      if (!fromPos || !toPos) continue;
      const toEl = cards.get(e.to);
      const isRejected = toEl?.dataset.rejected === "1";
      const picked = Boolean(selectedId && highlightIds.has(e.from) && highlightIds.has(e.to) && !isRejected);
      this._connectHorizontal(fromPos.right + 4, fromPos.mid, toPos.left, toPos.mid, {
        picked,
        muted: isRejected,
        depends: e.relation === "depends",
        foldRef: Boolean(e.isFoldRef),
      });
    }

    const stageWidth = Math.max(360, maxRight + 36);
    const stageHeight = Math.max(220, maxBottom + 40);
    this.stageEl.style.width = stageWidth + "px";
    this.stageEl.style.height = stageHeight + "px";
    if (!this.manual) {
      this.zoom = Math.max(0.28, Math.min(compact ? 1 : 1.05, (w - 24) / stageWidth, (h - 24) / stageHeight));
      this.x = Math.max(12, (w - stageWidth * this.zoom) / 2);
      this.y = Math.max(12, (h - stageHeight * this.zoom) / 2);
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
      this.layout(this.getPlan());
    };
    this.canvasEl.onpointerdown = e => {
      if (e.target.closest("button, [role=button], .node, .canvasControls") || e.button !== 0) return;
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
      this.layout(this.getPlan());
    }).observe(this.canvasEl);
  }
}
