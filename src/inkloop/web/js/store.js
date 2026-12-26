export const STAGE_ORDER = ["node", "request", "design", "implementation"];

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

  static isGroupBound(group) {
    return group[0].bound ?? group[0].kind === "node";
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
    const next = view === "global" ? "global" : "graph";
    if (this.activeView === next) return false;
    this.activeView = next;
    this.notify("view");
    return true;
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

  getBoundProgress(groups = this.getGroups()) {
    const boundGroups = [...groups.values()].filter(g => TaskStore.isGroupBound(g) && g[0].status !== "rejected");
    const done = boundGroups.filter(g => {
      const impl = g.find(n => n.kind === "implementation" && n.status !== "rejected");
      return (impl || g[0]).status === "done";
    }).length;
    return { done, total: boundGroups.length };
  }

  matchesFilter(node, filter = this.filter) {
    return (
      filter === "all" ||
      node.status === filter ||
      (filter === "pending" && node.comments.some(c => c.pending))
    );
  }

  getShownNodes(groups = this.getGroups(), filter = this.filter) {
    const match = n => this.matchesFilter(n, filter);
    const unbound = [...groups.values()]
      .filter(g => !TaskStore.isGroupBound(g))
      .reverse()
      .filter(g => g.some(match))
      .flat();
    const bound = [...groups.values()]
      .filter(g => TaskStore.isGroupBound(g))
      .filter(g => g.some(match))
      .flat();
    return [...unbound, ...bound];
  }

  resolveCurrentNode(shown, filter = this.filter) {
    const match = n => this.matchesFilter(n, filter);
    return (
      shown.find(n => n.id === this.selectedId) ||
      shown.find(n => match(n) && n.status === "active") ||
      shown.find(match) ||
      null
    );
  }
}
