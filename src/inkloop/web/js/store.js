export const STAGE_ORDER = ["node", "request", "design", "implementation"];
export const ACTIVE_STATUS_ORDER = { blocked: 0, active: 1, todo: 2, done: 3, rejected: 4 };

export function parseLocationState(search = "", hashRaw = "") {
  const params = new URLSearchParams(search || "");
  const projectValues = params.getAll("project");
  const hasProjectParam = projectValues.length > 0;
  const hash = String(hashRaw || "").replace(/^#/, "");
  const view = hash === "global" ? "global" : hash === "pool" ? "pool" : "graph";
  const selectedId = hash && hash !== "global" && hash !== "pool" ? hash : "";

  if (!hasProjectParam) {
    return {
      projectId: "",
      hasProjectParam: false,
      invalidProjectLink: false,
      invalidReason: "",
      view,
      selectedId,
    };
  }
  if (projectValues.length > 1) {
    return {
      projectId: "",
      hasProjectParam: true,
      invalidProjectLink: true,
      invalidReason: "链接中包含重复的 project 参数，请从顶栏选择有效项目。",
      view,
      selectedId,
    };
  }
  const trimmed = projectValues[0].trim();
  if (!trimmed) {
    return {
      projectId: "",
      hasProjectParam: true,
      invalidProjectLink: true,
      invalidReason: "链接中的 project 参数为空，请从顶栏选择有效项目。",
      view,
      selectedId,
    };
  }
  return {
    projectId: trimmed,
    hasProjectParam: true,
    invalidProjectLink: false,
    invalidReason: "",
    view,
    selectedId,
  };
}

export class TaskStore {
  constructor({ selectedId = "", collapsed = false, projectId = "" } = {}) {
    this.projectId = projectId || "";
    this.loadedProjectId = "";
    this.loadedDbId = "";
    this.projects = [];
    this.defaultProjectId = "";
    this.projectError = "";
    this.registryError = "";
    this.task = null;
    this.selectedId = selectedId;
    this.previousRaw = null;
    this.loading = null;
    this.collapsed = collapsed;
    this.resolvedTab = false;
    this.filter = "all";
    this.activeView = "graph";
    this.hideDone = true;
    this.hideRejectedBranches = true;
    this.collapsedNodes = new Set();
    this.focusedRootId = "";
    this.poolRejectedOpen = false;
    this.globalCategory = "all";
    this.globalStaleOnly = false;
    this.saving = false;
    this.isEditing = false;
    this.drafts = new Map();
    this.formDrafts = new Map();
    this.commentEditDrafts = new Map();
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

  getEdges() {
    if (Array.isArray(this.task?.edges)) return this.task.edges;
    const derived = [];
    const byReq = new Map();
    for (const n of this.task?.nodes || []) {
      if (n.requirement_id) {
        if (!byReq.has(n.requirement_id)) byReq.set(n.requirement_id, []);
        byReq.get(n.requirement_id).push(n);
      }
    }
    for (const n of this.task?.nodes || []) {
      const parents = Array.isArray(n.parents) && n.parents.length ? n.parents : n.parent_id ? [n.parent_id] : [];
      if (parents.length) {
        for (const p of parents) derived.push({ from: p, to: n.id, relation: "flow" });
      } else if (n.requirement_id && n.id !== n.requirement_id) {
        if (n.kind === "design") {
          derived.push({ from: n.requirement_id, to: n.id, relation: "flow" });
        } else if (n.kind === "implementation") {
          const group = byReq.get(n.requirement_id) || [];
          const activeDes = group.find(g => g.kind === "design" && g.status !== "rejected");
          derived.push({ from: activeDes ? activeDes.id : n.requirement_id, to: n.id, relation: "flow" });
        }
      }
    }
    return derived;
  }

  static buildAdjacency(edges) {
    const children = new Map();
    const parents = new Map();
    for (const e of edges) {
      if (!children.has(e.from)) children.set(e.from, []);
      children.get(e.from).push(e);
      if (!parents.has(e.to)) parents.set(e.to, []);
      parents.get(e.to).push(e);
    }
    return { children, parents };
  }

  getGroupTerminalImpls(group, edges = this.getEdges()) {
    const liveIds = new Set(group.filter(n => n.status !== "rejected").map(n => n.id));
    const outgoingFlow = new Set(
      edges
        .filter(e => e.relation === "flow" && liveIds.has(e.from) && liveIds.has(e.to))
        .map(e => e.from)
    );
    const impls = group.filter(n => n.kind === "implementation" && n.status !== "rejected");
    if (!impls.length) return [];
    const terminals = impls.filter(n => !outgoingFlow.has(n.id));
    return terminals.length ? terminals : impls;
  }

  getGroupEffectiveStatus(group) {
    return group[0].status;
  }

  getGroupDeliveryFlags(group) {
    const root = group[0];
    const activeChildren = group.slice(1).filter(n => n.status !== "rejected");
    const activeImpls = activeChildren.filter(n => n.kind === "implementation");
    const readyToComplete =
      Boolean(TaskStore.isGroupBound(group)) &&
      root.status === "active" &&
      activeImpls.length > 0 &&
      activeChildren.every(n => n.status === "done");
    const hasUnfinishedBranches =
      root.status === "done" &&
      activeChildren.some(n => n.status === "blocked" || n.status === "active" || n.status === "todo");
    return { readyToComplete, hasUnfinishedBranches };
  }

  getGroupBucket(group) {
    if (TaskStore.isGroupRejected(group)) return "pool_rejected";
    if (!TaskStore.isGroupBound(group)) return "pool_open";
    return group[0].status === "done" ? "bound_done" : "bound_active";
  }

  setTask(nextTask) {
    this.task = nextTask;
    this.loadedProjectId = nextTask?.project?.id || this.projectId || "";
    this.loadedDbId = nextTask?.project?.db_id || "";
    this.notify("task");
  }

  isProjectReady(expectedProjectId = null) {
    if (!this.task || this.projectError) return false;
    if (this.projectId && this.loadedProjectId !== this.projectId) return false;
    if (expectedProjectId != null && expectedProjectId !== "" && expectedProjectId !== this.loadedProjectId) {
      return false;
    }
    return true;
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

  toggleNodeCollapse(nodeId) {
    if (!nodeId) return false;
    if (this.collapsedNodes.has(nodeId)) {
      this.collapsedNodes.delete(nodeId);
      return false;
    }
    this.collapsedNodes.add(nodeId);
    return true;
  }

  setHideDone(flag, groups = this.getGroups()) {
    const next = Boolean(flag);
    this.hideDone = next;
    if (!next) {
      // Reveal completed roots in compact in-place folded form (`N-18 (+2)`) first.
      const { boundDone } = this.classifyGroups(groups);
      for (const g of boundDone) {
        if (g.length > 1) this.collapsedNodes.add(g[0].id);
      }
    }
  }

  toggleHideRejectedBranches() {
    this.hideRejectedBranches = !this.hideRejectedBranches;
    return this.hideRejectedBranches;
  }

  focusNode(nodeId) {
    this.focusedRootId = nodeId || "";
    if (this.focusedRootId) {
      this.collapsedNodes.delete(this.focusedRootId);
    }
  }

  exitFocus() {
    this.focusedRootId = "";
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

  setProjects(listing) {
    this.projects = Array.isArray(listing?.projects) ? listing.projects : [];
    this.defaultProjectId = listing?.default_project_id || "";
    this.registryError = typeof listing?.registry_error === "string" ? listing.registry_error : "";
    this.notify("projects");
  }

  _draftKey(nodeId, projectId = this.projectId, dbId = "") {
    if (!nodeId) return "";
    const parts = [];
    if (projectId) parts.push(projectId);
    if (dbId) parts.push(dbId);
    parts.push(nodeId);
    return parts.join(":");
  }

  saveDraft(nodeId, value, projectId = this.projectId, dbId = this.loadedDbId) {
    const key = this._draftKey(nodeId, projectId, dbId);
    if (!key) return;
    if (!value) {
      this.drafts.delete(key);
      return;
    }
    this.drafts.set(key, {
      text: String(value),
      nodeId: nodeId || "",
      projectId: projectId || "",
      dbId: dbId || "",
    });
  }

  getDraft(nodeId, projectId = this.projectId, dbId = this.loadedDbId) {
    if (!nodeId) return "";
    const key = this._draftKey(nodeId, projectId, dbId);
    const hit = key ? this.drafts.get(key) : null;
    if (hit) return typeof hit === "string" ? hit : hit.text || "";
    // Legacy/unit-test drafts saved without dbId still match when no dbId is bound on either side.
    if (!dbId) {
      const fallbackKey = this._draftKey(nodeId, projectId, "");
      const fallback = fallbackKey ? this.drafts.get(fallbackKey) : null;
      if (fallback && (typeof fallback === "string" || !fallback.dbId)) {
        return typeof fallback === "string" ? fallback : fallback.text || "";
      }
    }
    return "";
  }

  getStaleDrafts(nodeId, projectId = this.projectId, currentDbId = this.loadedDbId) {
    if (!nodeId || !currentDbId) return [];
    const targetProject = projectId || "";
    const list = [];
    for (const [key, entry] of this.drafts.entries()) {
      if (!entry || typeof entry === "string") continue;
      if (entry.projectId !== targetProject || entry.nodeId !== nodeId) continue;
      if (entry.dbId && entry.dbId !== currentDbId && entry.text) {
        list.push({ key, ...entry });
      }
    }
    return list.reverse();
  }

  getStaleDraft(nodeId, projectId = this.projectId, currentDbId = this.loadedDbId) {
    return this.getStaleDrafts(nodeId, projectId, currentDbId)[0] || null;
  }

  clearDraftByKey(key) {
    if (key) this.drafts.delete(key);
  }

  clearStaleDrafts(nodeId, projectId = this.projectId, currentDbId = this.loadedDbId) {
    for (const item of this.getStaleDrafts(nodeId, projectId, currentDbId)) {
      this.drafts.delete(item.key);
    }
  }

  clearDraft(nodeId, projectId = this.projectId, dbId = this.loadedDbId) {
    const key = this._draftKey(nodeId, projectId, dbId);
    if (key) this.drafts.delete(key);
  }

  saveFormDraft(formKey, value, projectId = this.projectId) {
    const key = this._draftKey(formKey, projectId);
    if (key) this.formDrafts.set(key, { ...value });
  }

  getFormDraft(formKey, projectId = this.projectId) {
    const key = this._draftKey(formKey, projectId);
    return (key && this.formDrafts.get(key)) || null;
  }

  clearFormDraft(formKey, projectId = this.projectId) {
    const key = this._draftKey(formKey, projectId);
    if (key) this.formDrafts.delete(key);
  }

  saveCommentEditDraft(
    commentId,
    body,
    projectId = this.projectId,
    nodeId = this.selectedId,
    baseRevision = null,
    baseDbId = ""
  ) {
    const key = this._draftKey(commentId, projectId);
    if (key) {
      this.commentEditDrafts.set(key, {
        commentId,
        body,
        nodeId: nodeId || "",
        projectId: projectId || "",
        baseRevision: typeof baseRevision === "number" ? baseRevision : null,
        baseDbId: baseDbId || "",
      });
    }
  }

  getCommentEditDraft(commentId, projectId = this.projectId) {
    const key = this._draftKey(commentId, projectId);
    return (key && this.commentEditDrafts.get(key)) || null;
  }

  clearCommentEditDraft(commentId, projectId = this.projectId) {
    const key = this._draftKey(commentId, projectId);
    if (key) this.commentEditDrafts.delete(key);
  }

  getPendingCommentEdit(projectId = this.projectId, nodeId = null) {
    const targetProject = projectId || "";
    for (const draft of this.commentEditDrafts.values()) {
      if (draft.projectId !== targetProject) continue;
      if (nodeId && draft.nodeId && draft.nodeId !== nodeId) continue;
      return draft;
    }
    return null;
  }

  switchProject(nextProjectId, { currentDraft = null, currentDraftDbId = this.loadedDbId, view = "graph", selectedId = "" } = {}) {
    if (this.selectedId && currentDraft != null) {
      this.saveDraft(this.selectedId, currentDraft, this.projectId, currentDraftDbId);
    }
    this.projectId = nextProjectId || "";
    this.loadedProjectId = "";
    this.loadedDbId = "";
    this.projectError = "";
    this.task = null;
    this.previousRaw = null;
    this.selectedId = selectedId || "";
    this.resolvedTab = false;
    this.filter = "all";
    this.activeView = view === "global" || view === "pool" ? view : "graph";
    this.hideDone = true;
    this.hideRejectedBranches = true;
    this.collapsedNodes = new Set();
    this.focusedRootId = "";
    this.poolRejectedOpen = false;
    this.globalCategory = "all";
    this.globalStaleOnly = false;
    this.notify("project");
  }

  selectNode(id, currentDraft = null, currentDraftDbId = this.loadedDbId) {
    if (this.selectedId === id) return false;
    if (this.selectedId && currentDraft != null) {
      this.saveDraft(this.selectedId, currentDraft, this.projectId, currentDraftDbId);
    }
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
    const reqId = node.requirement_id;
    const reqNodes = this.task.nodes.filter(n => n.requirement_id === reqId);
    const reqIds = new Set(reqNodes.map(n => n.id));
    const edges = this.getEdges();
    const incoming = new Map();
    for (const e of edges) {
      if (reqIds.has(e.to)) {
        if (!incoming.has(e.to)) incoming.set(e.to, new Set());
        incoming.get(e.to).add(e.from);
      }
    }
    const deleted = new Set([node.id]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const n of reqNodes) {
        if (deleted.has(n.id) || n.id === reqId) continue;
        const ps = incoming.get(n.id);
        if (ps && ps.size > 0 && [...ps].every(p => deleted.has(p))) {
          deleted.add(n.id);
          changed = true;
        }
      }
    }
    deleted.delete(node.id);
    return reqNodes
      .filter(n => deleted.has(n.id))
      .sort((a, b) => STAGE_ORDER.indexOf(a.kind) - STAGE_ORDER.indexOf(b.kind) || a.id.localeCompare(b.id));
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
    const edges = this.getEdges();
    const buckets = {
      boundActive: [],
      boundDone: [],
      poolOpen: [],
      poolRejected: [],
    };
    for (const group of groups.values()) {
      const bucket = this.getGroupBucket(group, edges);
      if (bucket === "bound_active") buckets.boundActive.push(group);
      else if (bucket === "bound_done") buckets.boundDone.push(group);
      else if (bucket === "pool_open") buckets.poolOpen.push(group);
      else buckets.poolRejected.push(group);
    }
    const activePriority = g => {
      const effStatus = this.getGroupEffectiveStatus(g, edges);
      let pri = ACTIVE_STATUS_ORDER[effStatus] ?? 9;
      for (const n of g) {
        if (n.status !== "rejected") pri = Math.min(pri, ACTIVE_STATUS_ORDER[n.status] ?? 9);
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
    const done = boundGroups.filter(g => g[0].status === "done").length;
    return { done, total: boundGroups.length };
  }

  getNodeView(nodeId, groups = this.getGroups()) {
    const node = this.getNode(nodeId);
    if (!node) return "graph";
    const group = groups.get(node.requirement_id || node.id) || [node];
    const bucket = this.getGroupBucket(group);
    return bucket === "pool_open" || bucket === "pool_rejected" ? "pool" : "graph";
  }

  getAncestors(nodeId, edges = this.getEdges()) {
    const { parents } = TaskStore.buildAdjacency(edges);
    const seen = new Set();
    const queue = [nodeId];
    while (queue.length) {
      const cur = queue.shift();
      for (const e of parents.get(cur) || []) {
        if (!seen.has(e.from)) {
          seen.add(e.from);
          queue.push(e.from);
        }
      }
    }
    return seen;
  }

  getDescendants(nodeId, edges = this.getEdges(), allowedIds = null) {
    const { children } = TaskStore.buildAdjacency(edges);
    const seen = new Set();
    const queue = [nodeId];
    while (queue.length) {
      const cur = queue.shift();
      for (const e of children.get(cur) || []) {
        if (allowedIds && !allowedIds.has(e.to)) continue;
        if (!seen.has(e.to)) {
          seen.add(e.to);
          queue.push(e.to);
        }
      }
    }
    return seen;
  }

  expandForNode(nodeId, groups = this.getGroups()) {
    const node = this.getNode(nodeId);
    if (!node) return;
    const rootId = node.requirement_id || node.id;
    const group = groups.get(rootId) || [node];
    const edges = this.getEdges();
    const bucket = this.getGroupBucket(group, edges);
    if (bucket === "bound_done" && this.hideDone) {
      this.setHideDone(false, groups);
    } else if (bucket === "pool_rejected") {
      this.poolRejectedOpen = true;
    }
    if (this.focusedRootId) {
      const sub = this.getDescendants(this.focusedRootId, edges);
      if (nodeId !== this.focusedRootId && !sub.has(nodeId)) {
        this.focusedRootId = "";
      }
    }
    if (node.status === "rejected" && node.id !== rootId) {
      this.hideRejectedBranches = false;
    }
    for (const anc of this.getAncestors(nodeId, edges)) {
      this.collapsedNodes.delete(anc);
    }
    this.collapsedNodes.delete(rootId);
  }

  static isExactLinearChain(nodes, edges) {
    if (!Array.isArray(nodes) || nodes.length <= 1) return true;
    const idSet = new Set(nodes.map(n => n.id));
    const internal = (edges || []).filter(e => idSet.has(e.from) && idSet.has(e.to));
    if (internal.length !== nodes.length - 1) return false;
    const pairSet = new Set(internal.map(e => `${e.from}->${e.to}`));
    for (let i = 1; i < nodes.length; i++) {
      if (!pairSet.has(`${nodes[i - 1].id}->${nodes[i].id}`)) return false;
    }
    return true;
  }

  expandExternalSource(extId, groups = this.getGroups(), anchorNodeId = this.selectedId) {
    const extNode = this.getNode(extId);
    if (!extNode) return { expanded: false, filterReset: false, navigatedToPool: false, targetId: "" };
    const extView = this.getNodeView(extId, groups);
    if (extView === "pool") {
      const revealed = this.revealNode(extId, groups);
      return {
        expanded: Boolean(revealed),
        filterReset: false,
        navigatedToPool: Boolean(revealed),
        targetId: revealed?.targetId || "",
      };
    }
    const extGroup = groups.get(extNode.requirement_id || extNode.id) || [extNode];
    let filterReset = false;
    if (this.filter !== "all" && !extGroup.some(n => this.matchesFilter(n))) {
      this.filter = "all";
      filterReset = true;
    }
    this.expandForNode(extId, groups);
    for (const keepId of new Set([anchorNodeId, this.selectedId].filter(Boolean))) {
      if (this.getNode(keepId) && this.getNodeView(keepId, groups) === "graph") {
        this.expandForNode(keepId, groups);
      }
    }
    return { expanded: true, filterReset, navigatedToPool: false, targetId: "" };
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
            items.push({ node, group, rootId, bucket, view, pendingComments });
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

  /**
   * Compute graph-native visibility using DAG reference-count folding:
   * A node is visible iff it is an entry root OR has at least one visible, uncollapsed parent.
   */
  getGraphPlan(groups = this.getGroups(), filter = this.filter) {
    const edges = this.getEdges();
    const { boundActive, boundDone } = this.classifyGroups(groups);
    const byId = new Map((this.task?.nodes || []).map(n => [n.id, n]));
    const { children, parents } = TaskStore.buildAdjacency(edges);

    // Clear stale focus if target disappeared.
    if (this.focusedRootId && !byId.has(this.focusedRootId)) {
      this.focusedRootId = "";
    }

    let scopeNodes = [];
    let rootIds = [];
    let foldedDoneGroups = [];
    const focusMode = Boolean(this.focusedRootId);

    if (focusMode) {
      const fNode = byId.get(this.focusedRootId);
      const desc = this.getDescendants(this.focusedRootId, edges);
      const subIds = new Set([this.focusedRootId, ...desc]);
      // Include direct cross-group parents feeding into the focused subgraph so convergence edges stay visible.
      const externalParentIds = new Set();
      for (const sid of subIds) {
        for (const e of parents.get(sid) || []) {
          if (!subIds.has(e.from) && byId.has(e.from)) {
            externalParentIds.add(e.from);
          }
        }
      }
      const allIds = new Set([...subIds, ...externalParentIds]);
      scopeNodes = [...allIds].map(id => byId.get(id)).filter(Boolean);
      rootIds = [this.focusedRootId, ...externalParentIds];
      if (!fNode) rootIds = [];
    } else {
      const match = n => this.matchesFilter(n, filter);
      if (filter !== "all") {
        const matchedGroups = [...boundActive, ...boundDone].filter(g => g.some(match));
        scopeNodes = matchedGroups.flat();
        rootIds = matchedGroups.map(g => g[0].id);
      } else {
        const activeGroups = boundActive;
        const doneShown = this.hideDone ? [] : boundDone;
        foldedDoneGroups = this.hideDone ? boundDone : [];
        const shownGroups = [...activeGroups, ...doneShown];
        scopeNodes = shownGroups.flat();
        rootIds = shownGroups.map(g => g[0].id);
      }
    }

    const scopeIds = new Set(scopeNodes.map(n => n.id));
    const scopeEdges = edges.filter(e => scopeIds.has(e.from) && scopeIds.has(e.to));
    const scopeAdj = TaskStore.buildAdjacency(scopeEdges);

    // Rescue any live node in scope that lost all in-scope parents (e.g., convergence node whose same-req design
    // was deleted while its cross-requirement parent lives in a hidden completed group).
    const rootSet = new Set(rootIds);
    for (const n of scopeNodes) {
      if (!rootSet.has(n.id) && (scopeAdj.parents.get(n.id) || []).length === 0) {
        rootIds.push(n.id);
        rootSet.add(n.id);
      }
    }

    // Count non-root rejected branches inside scope for the semantic toggle pill.
    const rejectedBranchCount = scopeNodes.filter(n => !rootSet.has(n.id) && n.status === "rejected").length;

    // Reference-count visibility pass over scopeEdges.
    const visibleSet = new Set(rootIds.filter(id => scopeIds.has(id)));
    const collapsed = filter !== "all" ? new Set() : this.collapsedNodes;
    let changed = true;
    while (changed) {
      changed = false;
      for (const e of scopeEdges) {
        if (visibleSet.has(e.from) && !collapsed.has(e.from) && !visibleSet.has(e.to)) {
          visibleSet.add(e.to);
          changed = true;
        }
      }
    }

    const visibleNodes = scopeNodes.filter(n => visibleSet.has(n.id));
    const visibleEdges = scopeEdges
      .filter(e => visibleSet.has(e.from) && visibleSet.has(e.to) && !collapsed.has(e.from))
      .map(e => ({ ...e, isFoldRef: false }));

    // Compute per-node fold metadata & collapsed-source reference edges to shared convergence nodes.
    const foldMeta = new Map();
    const foldRefKeys = new Set();
    const collapsedSourcesByTarget = new Map();

    for (const node of visibleNodes) {
      const outs = scopeAdj.children.get(node.id) || [];
      const hasOutgoing = outs.length > 0;
      const isCollapsed = hasOutgoing && collapsed.has(node.id);
      let hiddenIds = new Set();
      let hasPendingHidden = false;

      if (isCollapsed) {
        const desc = this.getDescendants(node.id, scopeEdges, scopeIds);
        hiddenIds = new Set([...desc].filter(id => !visibleSet.has(id)));
        for (const hid of hiddenIds) {
          if ((byId.get(hid)?.comments || []).some(c => c.pending)) {
            hasPendingHidden = true;
            break;
          }
        }
        // Any visible node reachable from this collapsed node (directly or via hidden nodes) gets a fold-ref edge!
        const reachableVisible = new Set();
        const q = [node.id];
        const visited = new Set([node.id]);
        while (q.length) {
          const cur = q.shift();
          for (const e of scopeAdj.children.get(cur) || []) {
            if (visibleSet.has(e.to) && e.to !== node.id) {
              reachableVisible.add(e.to);
            } else if (!visited.has(e.to)) {
              visited.add(e.to);
              q.push(e.to);
            }
          }
        }
        for (const targetId of reachableVisible) {
          const key = `${node.id}->${targetId}`;
          if (!foldRefKeys.has(key)) {
            foldRefKeys.add(key);
            visibleEdges.push({ from: node.id, to: targetId, relation: "flow", isFoldRef: true });
          }
          if (!collapsedSourcesByTarget.has(targetId)) collapsedSourcesByTarget.set(targetId, []);
          collapsedSourcesByTarget.get(targetId).push(node.id);
        }
      }

      const isDeadCapsule =
        this.hideRejectedBranches && filter === "all" && !rootSet.has(node.id) && node.status === "rejected";
      const hiddenExternalSources = (parents.get(node.id) || [])
        .map(e => e.from)
        .filter(pid => !scopeIds.has(pid) && byId.has(pid));

      foldMeta.set(node.id, {
        hasOutgoing,
        isCollapsed,
        hiddenCount: hiddenIds.size,
        hasPendingHidden,
        canFocus: hasOutgoing && (!focusMode || node.id !== this.focusedRootId),
        isDeadCapsule,
        collapsedSources: [],
        hiddenExternalSources,
      });
    }

    for (const [targetId, sources] of collapsedSourcesByTarget.entries()) {
      const meta = foldMeta.get(targetId);
      if (meta) meta.collapsedSources = sources;
    }

    return {
      focusMode,
      focusedNode: focusMode ? byId.get(this.focusedRootId) || null : null,
      rootIds,
      visibleNodes,
      visibleEdges,
      foldMeta,
      foldedDoneGroups,
      allDoneGroups: boundDone,
      rejectedBranchCount,
    };
  }

  getShownNodes(groups = this.getGroups(), filter = this.filter) {
    return this.getGraphPlan(groups, filter).visibleNodes;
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
