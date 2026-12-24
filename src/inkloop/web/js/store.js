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
    this.editing = null;
    this.saving = false;
    this.drafts = new Map();
    this._listeners = new Set();
  }

  subscribe(listener) {
    this._listeners.add(listener);
    return () => this._listeners.delete(listener);
  }

  notify() {
    for (const listener of this._listeners) listener(this);
  }

  static isGroupBound(group) {
    return group[0].bound ?? group[0].kind === "node";
  }

  setTask(nextTask, rawText) {
    this.task = nextTask;
    this.previousRaw = rawText;
    this.notify();
  }

  invalidateCache() {
    this.previousRaw = null;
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
    return true;
  }

  getNode(id = this.selectedId) {
    return this.task?.nodes.find(n => n.id === id) || null;
  }

  getSelectedNode() {
    return this.getNode(this.selectedId);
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
