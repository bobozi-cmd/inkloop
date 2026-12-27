export const STAGE_ORDER = ["node", "request", "design", "implementation"];
export const ACTIVE_STATUS_ORDER = { blocked: 0, active: 1, todo: 2, done: 3, rejected: 4 };

export class TaskStore {
  constructor({ selectedId = "", collapsed = false } = {}) {
    this.task = null;
    this.selectedId = selectedId;
    this.previousRaw = null;
    this.loading = null;
    this.collapsed = collapsed;
    this.resolvedTab = false;
    this.filter = "all";
    this.activeView = "graph";
    this.expandAllDone = false;
    this.expandedDoneGroups = new Set();
    this.poolRejectedOpen = false;
    this.globalCategory = "all";
    this.globalStaleOnly = false;
    this.saving = false;
    this.isEditing = false;
    this.drafts = new Map();
    this._listeners = new Set();
  }

  subscribe(listener) {
    this._listeners.add(listener);
    return () => this._listeners.delete(listener);
  }

  notify(reason = "change") {
    for (const listener of this._listeners) listener(this, reason);
  }

  static nodeNum(id) {
    const m = /^N-(\d+)$/.exec(id || "");
    return m ? Number(m[1]) : 0;
  }

  static isGroupBound(group) {
    return group[0].bound ?? group[0].kind === "node";
  }

  static isGroupRejected(group) {
    return group[0].status === "rejected";
  }

  static getGroupEffectiveNode(group) {
    const impl = group.find(n => n.kind === "implementation" && n.status !== "rejected");
    return impl || group[0];
  }

  static getGroupBucket(group) {
    if (TaskStore.isGroupRejected(group)) return "pool_rejected";
    if (!TaskStore.isGroupBound(group)) return "pool_open";
    const effective = TaskStore.getGroupEffectiveNode(group);
    const hasUnfinished = group.some(
      n => n.status !== "rejected" && (n.status === "blocked" || n.status === "active" || n.status === "todo")
    );
    return effective.status === "done" && !hasUnfinished ? "bound_done" : "bound_active";
  }

  setTask(nextTask) {
    this.task = nextTask;
    this.notify("task");
  }

  commitSnapshot(rawText) {
    this.previousRaw = rawText;
  }

  invalidateCache() {
    this.previousRaw = null;
  }

  setSaving(saving) {
    const next = Boolean(saving);
    if (this.saving === next) return;
    this.saving = next;
    this.notify("saving");
  }

  setEditing(editing) {
    const next = Boolean(editing);
    if (this.isEditing === next) return;
    this.isEditing = next;
    this.notify("editing");
  }

  setActiveView(view) {
    const next = view === "global" || view === "pool" ? view : "graph";
    if (this.activeView === next) return false;
    this.activeView = next;
    this.notify("view");
    return true;
  }

  toggleDoneGroup(rootId) {
    if (!rootId) return false;
    if (this.expandedDoneGroups.has(rootId)) {
      this.expandedDoneGroups.delete(rootId);
      return false;
    }
    this.expandedDoneGroups.add(rootId);
    return true;
  }

  setExpandAllDone(flag) {
    this.expandAllDone = Boolean(flag);
    if (!this.expandAllDone) this.expandedDoneGroups.clear();
  }

  togglePoolRejected() {
    this.poolRejectedOpen = !this.poolRejectedOpen;
    return this.poolRejectedOpen;
  }

  getGlobalArtifacts(category = this.globalCategory, staleOnly = this.globalStaleOnly) {
    const list = this.task?.artifacts || [];
    return list
      .filter(item => {
        if (staleOnly && item.freshness !== "stale") return false;
        if (category && category !== "all" && (item.category || "") !== category) return false;
        return true;
      })
      .sort((a, b) => (b.freshness === "stale" ? 1 : 0) - (a.freshness === "stale" ? 1 : 0));
  }

  findGlobalByLocation(location) {
    return (this.task?.artifacts || []).find(item => item.location === location) || null;
  }

  getStaleGlobalCount() {
    return (this.task?.artifacts || []).filter(item => item.freshness === "stale").length;
  }

  saveDraft(nodeId, value) {
    if (nodeId) this.drafts.set(nodeId, value);
  }

  getDraft(nodeId) {
    return (nodeId && this.drafts.get(nodeId)) || "";
  }

  clearDraft(nodeId) {
    if (nodeId) this.drafts.delete(nodeId);
  }

  selectNode(id, currentDraft = null) {
    if (this.selectedId === id) return false;
    if (this.selectedId && currentDraft != null) this.saveDraft(this.selectedId, currentDraft);
    this.selectedId = id || "";
    this.resolvedTab = false;
    this.notify("selection");
    return true;
  }

  getNode(id = this.selectedId) {
    return this.task?.nodes.find(n => n.id === id) || null;
  }

  getSelectedNode() {
    return this.getNode(this.selectedId);
  }

  getDeleteCascade(node) {
    if (!node || !node.requirement_id || !this.task?.nodes) return [];
    if (node.id === node.requirement_id) {
      return this.task.nodes
        .filter(n => n.requirement_id === node.requirement_id && n.id !== node.id)
        .sort((a, b) => STAGE_ORDER.indexOf(a.kind) - STAGE_ORDER.indexOf(b.kind));
    }
    if (node.kind === "design" && node.status !== "rejected") {
      return this.task.nodes
        .filter(n => n.requirement_id === node.requirement_id && n.id !== node.id && n.kind === "implementation")
        .sort((a, b) => STAGE_ORDER.indexOf(a.kind) - STAGE_ORDER.indexOf(b.kind));
    }
    return [];
  }

  getGroups() {
    const groups = new Map();
    for (const node of this.task?.nodes || []) {
      const key = node.requirement_id || node.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(node);
    }
    for (const group of groups.values()) {
      group.sort((a, b) => {
        const diff = STAGE_ORDER.indexOf(a.kind) - STAGE_ORDER.indexOf(b.kind);
        if (diff) return diff;
        const rej = (a.status === "rejected" ? 1 : 0) - (b.status === "rejected" ? 1 : 0);
        return rej || a.id.localeCompare(b.id);
      });
    }
    return groups;
  }

  classifyGroups(groups = this.getGroups()) {
    const buckets = {
      boundActive: [],
      boundDone: [],
      poolOpen: [],
      poolRejected: [],
    };
    for (const group of groups.values()) {
      const bucket = TaskStore.getGroupBucket(group);
      if (bucket === "bound_active") buckets.boundActive.push(group);
      else if (bucket === "bound_done") buckets.boundDone.push(group);
      else if (bucket === "pool_open") buckets.poolOpen.push(group);
      else buckets.poolRejected.push(group);
    }
    const activePriority = g => {
      const eff = TaskStore.getGroupEffectiveNode(g);
      let pri = ACTIVE_STATUS_ORDER[eff.status] ?? 9;
      for (const n of g) {
        if (n.status !== "rejected") {
          pri = Math.min(pri, ACTIVE_STATUS_ORDER[n.status] ?? 9);
        }
      }
      return pri;
    };
    const sortActive = (a, b) => activePriority(a) - activePriority(b) || TaskStore.nodeNum(b[0].id) - TaskStore.nodeNum(a[0].id);
    const sortNewest = (a, b) => TaskStore.nodeNum(b[0].id) - TaskStore.nodeNum(a[0].id);
    buckets.boundActive.sort(sortActive);
    buckets.poolOpen.sort(sortActive);
    buckets.boundDone.sort(sortNewest);
    buckets.poolRejected.sort(sortNewest);
    return buckets;
  }

  getBoundProgress(groups = this.getGroups()) {
    const boundGroups = [...groups.values()].filter(g => TaskStore.isGroupBound(g) && !TaskStore.isGroupRejected(g));
    const done = boundGroups.filter(g => TaskStore.getGroupEffectiveNode(g).status === "done").length;
    return { done, total: boundGroups.length };
  }

  getNodeView(nodeId, groups = this.getGroups()) {
    const node = this.getNode(nodeId);
    if (!node) return "graph";
    const group = groups.get(node.requirement_id || node.id) || [node];
    const bucket = TaskStore.getGroupBucket(group);
    return bucket === "pool_open" || bucket === "pool_rejected" ? "pool" : "graph";
  }

  expandForNode(nodeId, groups = this.getGroups()) {
    const node = this.getNode(nodeId);
    if (!node) return;
    const rootId = node.requirement_id || node.id;
    const group = groups.get(rootId) || [node];
    const bucket = TaskStore.getGroupBucket(group);
    if (bucket === "bound_done" && !this.expandAllDone) {
      this.expandedDoneGroups.add(rootId);
    } else if (bucket === "pool_rejected") {
      this.poolRejectedOpen = true;
    }
  }

  revealNode(nodeId, groups = this.getGroups()) {
    const node = this.getNode(nodeId);
    if (!node) return null;
    const targetView = this.getNodeView(nodeId, groups);
    let filterReset = false;
    if (targetView === "graph" && this.filter !== "all" && !this.matchesFilter(node)) {
      this.filter = "all";
      filterReset = true;
    }
    this.expandForNode(nodeId, groups);
    this.setActiveView(targetView);
    return { view: targetView, filterReset, targetId: nodeId };
  }

  getPendingItems(groups = this.getGroups()) {
    const buckets = this.classifyGroups(groups);
    const ordered = [
      ["bound_active", "graph", buckets.boundActive],
      ["pool_open", "pool", buckets.poolOpen],
      ["bound_done", "graph", buckets.boundDone],
      ["pool_rejected", "pool", buckets.poolRejected],
    ];
    const items = [];
    for (const [bucket, view, list] of ordered) {
      for (const group of list) {
        const rootId = group[0].id;
        for (const node of group) {
          const pendingComments = (node.comments || []).filter(c => c.pending);
          if (pendingComments.length) {
            items.push({
              node,
              group,
              rootId,
              bucket,
              view,
              pendingComments,
            });
          }
        }
      }
    }
    return items;
  }

  matchesFilter(node, filter = this.filter) {
    return (
      filter === "all" ||
      node.status === filter ||
      (filter === "pending" && node.comments.some(c => c.pending))
    );
  }

  getGraphDisplay(groups = this.getGroups(), filter = this.filter) {
    const { boundActive, boundDone } = this.classifyGroups(groups);
    const match = n => this.matchesFilter(n, filter);
    if (filter !== "all") {
      const visibleGroups = [...boundActive, ...boundDone].filter(g => g.some(match));
      return {
        visibleGroups,
        collapsedDoneGroups: [],
        allDoneGroups: boundDone,
        shownNodes: visibleGroups.flat(),
      };
    }
    const expandedDone = this.expandAllDone
      ? boundDone
      : boundDone.filter(g => this.expandedDoneGroups.has(g[0].id));
    const collapsedDoneGroups = this.expandAllDone
      ? []
      : boundDone.filter(g => !this.expandedDoneGroups.has(g[0].id));
    const visibleGroups = [...boundActive, ...expandedDone];
    return {
      visibleGroups,
      collapsedDoneGroups,
      allDoneGroups: boundDone,
      shownNodes: visibleGroups.flat(),
    };
  }

  getShownNodes(groups = this.getGroups(), filter = this.filter) {
    return this.getGraphDisplay(groups, filter).shownNodes;
  }

  getPoolVisibleNodes(groups = this.getGroups()) {
    const { poolOpen, poolRejected } = this.classifyGroups(groups);
    const visible = [...poolOpen];
    if (this.poolRejectedOpen) visible.push(...poolRejected);
    return visible.flat();
  }

  resolveCurrentNode(shown, filter = this.filter, preferredId = "") {
    const match = n => this.matchesFilter(n, filter);
    return (
      (preferredId ? shown.find(n => n.id === preferredId) : null) ||
      shown.find(n => n.id === this.selectedId) ||
      shown.find(n => match(n) && n.comments?.some(c => c.pending)) ||
      shown.find(n => match(n) && n.status === "blocked") ||
      shown.find(n => match(n) && n.status === "active") ||
      shown.find(match) ||
      null
    );
  }
}
