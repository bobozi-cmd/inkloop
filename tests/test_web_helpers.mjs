import assert from "node:assert/strict";
import test from "node:test";

import { ApiClient } from "../src/inkloop/web/js/api.js";
import {
  buildGlobalEditPayload,
  classifyRevisions,
  defaultGlobalTitle,
  isLocationChanged,
  normalizeLocalArtifactPath,
} from "../src/inkloop/web/js/global-view.js";
import { MarkdownRenderer } from "../src/inkloop/web/js/markdown.js";
import { TaskStore } from "../src/inkloop/web/js/store.js";
import { formatBytes, guessArtifactIcon, parseDelimited } from "../src/inkloop/web/js/viewer.js";

test("MarkdownRenderer.normalizePath resolves project-relative and basePath-relative paths safely", () => {
  assert.equal(MarkdownRenderer.normalizePath("docs/arch.svg"), "docs/arch.svg");
  assert.equal(MarkdownRenderer.normalizePath("./docs/arch.svg?v=1#top"), "docs/arch.svg");
  assert.equal(MarkdownRenderer.normalizePath("./img.png", "docs/design/spec.md"), "docs/design/img.png");
  assert.equal(
    MarkdownRenderer.normalizePath("../architecture/n01.svg", "docs/design/spec.md"),
    "docs/architecture/n01.svg"
  );
  assert.equal(MarkdownRenderer.normalizePath("../../etc/passwd", "docs/spec.md"), null);
  assert.equal(MarkdownRenderer.normalizePath("/etc/passwd"), null);
  assert.equal(MarkdownRenderer.normalizePath("https://example.com/a.png"), null);
  assert.equal(MarkdownRenderer.normalizePath("javascript:alert(1)"), null);
});

test("MarkdownRenderer.collectImageArtifacts indexes only attached image artifacts", () => {
  const task = {
    artifacts: [
      { id: "A-01", location: "docs/arch.svg" },
      { id: "A-02", location: "docs/design.md" },
      { id: "A-03", location: "https://example.com/pic.png" },
    ],
    nodes: [
      {
        id: "N-01",
        artifacts: [{ id: "A-04", location: "assets/screen.png" }],
      },
    ],
  };
  const map = MarkdownRenderer.collectImageArtifacts(task);
  assert.equal(map.get("docs/arch.svg")?.id, "A-01");
  assert.equal(map.get("assets/screen.png")?.id, "A-04");
  assert.equal(map.has("docs/design.md"), false);
  assert.equal(map.size, 2);
});

test("MarkdownRenderer.isSafeHref and isImagePath reject dangerous schemes", () => {
  assert.equal(MarkdownRenderer.isSafeHref("https://github.com/bobozi-cmd/inkloop"), true);
  assert.equal(MarkdownRenderer.isSafeHref("http://127.0.0.1:7842/"), true);
  assert.equal(MarkdownRenderer.isSafeHref("mailto:dev@example.com"), true);
  assert.equal(MarkdownRenderer.isSafeHref("#section-1"), true);
  assert.equal(MarkdownRenderer.isSafeHref("javascript:alert(1)"), false);
  assert.equal(MarkdownRenderer.isSafeHref("data:text/html,<script>alert(1)</script>"), false);
  assert.equal(MarkdownRenderer.isSafeHref("vbscript:msgbox(1)"), false);

  assert.equal(MarkdownRenderer.isImagePath("docs/diagram.SVG"), true);
  assert.equal(MarkdownRenderer.isImagePath("docs/notes.md"), false);
  assert.equal(MarkdownRenderer.isImagePath("https://example.com/a.png"), false);
});

test("TaskStore groups requirement chains, computes bound progress, and preserves drafts", () => {
  const store = new TaskStore({ selectedId: "N-01" });
  const task = {
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Base", status: "done", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-02", title: "Req", status: "active", kind: "request", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-03", title: "Des", status: "done", kind: "design", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-04", title: "Imp", status: "active", kind: "implementation", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-05", title: "Idea", status: "todo", kind: "request", requirement_id: "N-05", bound: false, comments: [] },
    ],
  };
  let notified = 0;
  store.subscribe(() => notified++);
  store.setTask(task);
  assert.equal(notified, 1);
  assert.equal(store.previousRaw, null);
  store.commitSnapshot(JSON.stringify(task));
  assert.equal(store.previousRaw, JSON.stringify(task));

  const groups = store.getGroups();
  assert.deepEqual(
    groups.get("N-02").map(n => n.id),
    ["N-02", "N-03", "N-04"]
  );
  assert.deepEqual(store.getBoundProgress(groups), { done: 1, total: 2 });

  assert.equal(store.selectNode("N-02", "draft for N-01"), true);
  assert.equal(store.getDraft("N-01"), "draft for N-01");
  assert.equal(store.selectNode("N-02"), false);
});

test("TaskStore snapshot cache retries same payload if render fails before commitSnapshot", () => {
  const store = new TaskStore();
  const raw = JSON.stringify({ title: "Demo", goal: "", artifacts: [], nodes: [] });
  let attempts = 0;
  let rendered = false;

  const poll = shouldFail => {
    if (raw === store.previousRaw) return;
    const next = JSON.parse(raw);
    store.setTask(next);
    try {
      attempts++;
      if (shouldFail) throw new Error("boom");
      rendered = true;
      store.commitSnapshot(raw);
    } catch {
      store.invalidateCache();
    }
  };

  poll(true);
  assert.equal(attempts, 1);
  assert.equal(rendered, false);
  assert.equal(store.previousRaw, null);

  poll(false);
  assert.equal(attempts, 2);
  assert.equal(rendered, true);
  assert.equal(store.previousRaw, raw);

  // Subsequent poll with identical payload is skipped once committed.
  poll(false);
  assert.equal(attempts, 2);
});

test("TaskStore.getDeleteCascade matches backend cascade rules including rejected roots", () => {
  const store = new TaskStore();
  const req = { id: "N-01", kind: "request", status: "rejected", requirement_id: "N-01", bound: false, comments: [] };
  const des = { id: "N-02", kind: "design", status: "rejected", requirement_id: "N-01", bound: false, comments: [] };
  const imp = { id: "N-03", kind: "implementation", status: "rejected", requirement_id: "N-01", bound: false, comments: [] };
  const activeReq = { id: "N-04", kind: "request", status: "active", requirement_id: "N-04", bound: true, comments: [] };
  const activeDes = { id: "N-05", kind: "design", status: "done", requirement_id: "N-04", bound: true, comments: [] };
  const activeImp = { id: "N-06", kind: "implementation", status: "active", requirement_id: "N-04", bound: true, comments: [] };
  const plain = { id: "N-07", kind: "node", status: "todo", requirement_id: null, bound: true, comments: [] };
  store.setTask({ title: "Demo", goal: "", artifacts: [], nodes: [req, des, imp, activeReq, activeDes, activeImp, plain] });

  // Deleting a rejected root requirement cascades to ALL downstream stages.
  assert.deepEqual(
    store.getDeleteCascade(req).map(n => n.id),
    ["N-02", "N-03"]
  );
  // Deleting a rejected design does NOT cascade.
  assert.deepEqual(store.getDeleteCascade(des), []);
  // Deleting an active design cascades to its implementation.
  assert.deepEqual(
    store.getDeleteCascade(activeDes).map(n => n.id),
    ["N-06"]
  );
  // Deleting an implementation or plain node has no cascade.
  assert.deepEqual(store.getDeleteCascade(activeImp), []);
  assert.deepEqual(store.getDeleteCascade(plain), []);
});

test("TaskStore.setSaving and setEditing notify subscribers so composer controls stay synced", () => {
  const store = new TaskStore({ selectedId: "N-01" });
  const events = [];
  let expandDisabled = false;
  store.subscribe((s, reason) => {
    events.push(`${reason}:${s.saving}:${s.isEditing}`);
    expandDisabled = s.saving || s.isEditing;
  });

  store.setSaving(true);
  assert.equal(expandDisabled, true);
  store.selectNode("N-02");
  store.setSaving(false);
  assert.equal(expandDisabled, false);

  store.setEditing(true);
  assert.equal(expandDisabled, true);
  store.setEditing(false);
  assert.equal(expandDisabled, false);
  assert.deepEqual(events, [
    "saving:true:false",
    "selection:true:false",
    "saving:false:false",
    "editing:false:true",
    "editing:false:false",
  ]);
});

test("ApiClient attaches CSRF token header and parses errors", async () => {
  let captured = null;
  const client = new ApiClient(async (url, opts) => {
    captured = { url, opts };
    return {
      ok: true,
      async json() {
        return { id: "N-01" };
      },
    };
  });
  client.setToken("secret-token");
  const res = await client.post("/api/nodes/update", { id: "N-01" });
  assert.deepEqual(res, { id: "N-01" });
  assert.equal(captured.opts.headers["X-Inkloop"], "secret-token");

  const conflictClient = new ApiClient(async () => ({
    ok: false,
    status: 409,
    async json() {
      return { error: "待删除节点范围已变化" };
    },
  }));
  await assert.rejects(
    () => conflictClient.post("/api/nodes/delete", { id: "N-03", revision: 2, expected_deleted: ["N-03", "N-04"] }),
    err => err.status === 409 && err.message.includes("范围已变化")
  );
});

test("parseDelimited parses CSV and TSV including quotes and multiline cells", () => {
  const csv = 'name,note,score\n"Alice","line1\nline2",98\n"Bob ""B""","a,b",100\n';
  const rows = parseDelimited(csv, ",");
  assert.deepEqual(rows, [
    ["name", "note", "score"],
    ["Alice", "line1\nline2", "98"],
    ['Bob "B"', "a,b", "100"],
  ]);

  const tsv = "k\tv\r\np50\t12ms\r\n";
  assert.deepEqual(parseDelimited(tsv, "\t"), [
    ["k", "v"],
    ["p50", "12ms"],
  ]);
});

test("formatBytes and guessArtifactIcon handle common file types", () => {
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatBytes(3 * 1024 * 1024), "3.00 MB");
  assert.equal(guessArtifactIcon("https://example.com"), "external");
  assert.equal(guessArtifactIcon("docs/arch.svg"), "img");
  assert.equal(guessArtifactIcon("docs/design.md"), "doc");
  assert.equal(guessArtifactIcon("data/bench.csv"), "table");
  assert.equal(guessArtifactIcon("src/app.py"), "code");
  assert.equal(guessArtifactIcon("archive.bin"), "file");
});

test("TaskStore manages dual views and filters global info by preset and custom categories", () => {
  const store = new TaskStore();
  const events = [];
  store.subscribe((_, reason) => events.push(reason));
  store.setTask({
    title: "Demo",
    goal: "",
    artifacts: [
      { id: "A-01", location: "docs/arch.svg", category: "设计", freshness: "current" },
      { id: "A-02", location: "docs/api.md", category: "接口", freshness: "stale", stale_reason: "新增字段" },
      { id: "A-03", location: "AGENTS.md", category: "规范", freshness: "stale", stale_reason: "更新命令" },
    ],
    nodes: [],
  });

  assert.equal(store.activeView, "graph");
  assert.equal(store.setActiveView("global"), true);
  assert.equal(store.setActiveView("global"), false);
  assert.equal(store.activeView, "global");
  assert.equal(store.setActiveView("unknown"), true);
  assert.equal(store.activeView, "graph");
  assert.deepEqual(events, ["task", "view", "view"]);

  assert.equal(store.getStaleGlobalCount(), 2);
  // Stale items sort first while preserving relative order
  assert.deepEqual(store.getGlobalArtifacts("all", false).map(a => a.id), ["A-02", "A-03", "A-01"]);
  assert.deepEqual(store.getGlobalArtifacts("接口", false).map(a => a.id), ["A-02"]);
  assert.deepEqual(store.getGlobalArtifacts("all", true).map(a => a.id), ["A-02", "A-03"]);
  assert.deepEqual(store.getGlobalArtifacts("设计", true), []);
  assert.equal(store.findGlobalByLocation("docs/arch.svg")?.id, "A-01");
  assert.equal(store.findGlobalByLocation("docs/other.svg"), null);
});

test("classifyRevisions preserves immutable server versions across A->B->A and in-place checks", () => {
  // Single-path Markdown edited in-place twice -> 1 version (v1), 1 check record
  const inPlace = classifyRevisions([
    { id: 2, location: "docs/conv.md", kind: "check", version: null, note: "确认已更新" },
    { id: 1, location: "docs/conv.md", kind: "version", version: 1, note: "初始登记" },
  ]);
  assert.equal(inPlace.snapshotCount, 1);
  assert.equal(inPlace.entries[0].isSnapshot, false);
  assert.equal(inPlace.entries[0].versionNo, null);
  assert.equal(inPlace.entries[1].isSnapshot, true);
  assert.equal(inPlace.entries[1].versionNo, 1);

  // A -> B -> A keeps B as v2 and assigns A as v3
  const aba = classifyRevisions([
    { id: 3, location: "docs/a.md", kind: "version", version: 3 },
    { id: 2, location: "docs/b.md", kind: "version", version: 2 },
    { id: 1, location: "docs/a.md", kind: "version", version: 1 },
  ]);
  assert.equal(aba.snapshotCount, 3);
  assert.deepEqual(
    aba.entries.map(e => [e.rev.location, e.isSnapshot, e.versionNo]),
    [
      ["docs/a.md", true, 3],
      ["docs/b.md", true, 2],
      ["docs/a.md", true, 1],
    ]
  );

  // A -> in-place check -> B keeps original A as v1, check as null, B as v2
  const mixed = classifyRevisions([
    { id: 3, location: "docs/arch-v2.svg", kind: "version", version: 2 },
    { id: 2, location: "docs/arch-v1.svg", kind: "check", version: null },
    { id: 1, location: "docs/arch-v1.svg", kind: "version", version: 1 },
  ]);
  assert.equal(mixed.snapshotCount, 2);
  assert.deepEqual(
    mixed.entries.map(e => [e.isSnapshot, e.versionNo]),
    [
      [true, 2],
      [false, null],
      [true, 1],
    ]
  );

  assert.equal(defaultGlobalTitle("docs/architecture/n13-backend-uml.svg"), "n13-backend-uml");
  assert.equal(defaultGlobalTitle("AGENTS.md"), "AGENTS");
  assert.equal(defaultGlobalTitle("https://example.com/spec"), "");
});

test("buildGlobalEditPayload sends final node on path change (blank, same node, other node) and stays dirty-only otherwise", () => {
  const item = {
    id: "A-01",
    revision: 2,
    location: "docs/i.md",
    title: "设计说明",
    category: "设计",
    summary: "",
    updated_by_node: "N-01",
  };

  // Unchanged form returns null (no-op); ./docs/i.md normalizes to same path
  assert.equal(isLocationChanged("docs/i.md", "./docs/i.md"), false);
  assert.equal(
    buildGlobalEditPayload(item, {
      location: "./docs/i.md",
      title: "设计说明",
      category: "设计",
      summary: "",
      node: "N-01",
    }),
    null
  );

  // Pure title edit sends ONLY title, never location or node
  assert.deepEqual(
    buildGlobalEditPayload(item, {
      location: "docs/i.md",
      title: "新标题",
      category: "设计",
      summary: "",
      node: "N-01",
    }),
    { id: "A-01", revision: 2, title: "新标题" }
  );

  // Path change + unselected node -> sends location AND node: ""
  assert.deepEqual(
    buildGlobalEditPayload(item, {
      location: "docs/j.md",
      title: "设计说明",
      category: "设计",
      summary: "",
      node: "",
    }),
    { id: "A-01", revision: 2, location: "docs/j.md", node: "" }
  );

  // Path change + explicitly re-selecting original N-01 -> MUST include node: "N-01"
  assert.deepEqual(
    buildGlobalEditPayload(item, {
      location: "docs/j.md",
      title: "设计说明",
      category: "设计",
      summary: "",
      node: "N-01",
    }),
    { id: "A-01", revision: 2, location: "docs/j.md", node: "N-01" }
  );

  // Path change + selecting another node N-02 -> includes node: "N-02"
  assert.deepEqual(
    buildGlobalEditPayload(item, {
      location: "docs/j.md",
      title: "设计说明",
      category: "设计",
      summary: "",
      node: "N-02",
    }),
    { id: "A-01", revision: 2, location: "docs/j.md", node: "N-02" }
  );

  // Special literal characters (#, ?, %20) match backend Path.as_posix() instead of Markdown URL parsing
  assert.equal(normalizeLocalArtifactPath("./C#开发规范.md"), "C#开发规范.md");
  assert.equal(normalizeLocalArtifactPath("docs//./a?v=1#top.md"), "docs/a?v=1#top.md");
  assert.equal(isLocationChanged("C#开发规范.md", "./C#开发规范.md"), false);
  assert.deepEqual(
    buildGlobalEditPayload(
      { ...item, location: "C#开发规范.md", updated_by_node: "N-01" },
      { location: "./C#开发规范.md", title: "新标题", category: "设计", summary: "", node: "N-01" }
    ),
    { id: "A-01", revision: 2, title: "新标题" }
  );

  assert.equal(isLocationChanged("图 1.md", "图%201.md"), true);
  assert.deepEqual(
    buildGlobalEditPayload(
      { ...item, location: "图 1.md", updated_by_node: "N-01" },
      { location: "图%201.md", title: "新标题", category: "设计", summary: "", node: "" }
    ),
    { id: "A-01", revision: 2, location: "图%201.md", node: "", title: "新标题" }
  );
});

test("ApiClient.artifactUrl builds query params for revision previews and downloads", () => {
  assert.equal(ApiClient.artifactUrl("A-01", "meta"), "/api/artifacts/A-01/meta");
  assert.equal(ApiClient.artifactUrl("A-01", "raw", { revId: 3 }), "/api/artifacts/A-01/raw?rev=3");
  assert.equal(
    ApiClient.artifactUrl("A-01", "raw", { revId: 3, download: true }),
    "/api/artifacts/A-01/raw?rev=3&download=1"
  );
  assert.equal(ApiClient.artifactUrl("A-01", "raw", { download: true }), "/api/artifacts/A-01/raw?download=1");
});

test("TaskStore classifies graph/pool buckets, folds completed groups, and surfaces cross-view pending items", () => {
  const store = new TaskStore();
  store.setTask({
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Done plain", status: "done", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-02", title: "Done req", status: "done", kind: "request", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-03", title: "Done des", status: "done", kind: "design", requirement_id: "N-02", bound: true, comments: [] },
      {
        id: "N-04",
        title: "Done imp",
        status: "done",
        kind: "implementation",
        requirement_id: "N-02",
        bound: true,
        comments: [{ id: "C-01", body: "post-merge question", pending: true, resolved: false }],
      },
      { id: "N-05", title: "Active req", status: "active", kind: "request", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-06", title: "Pool idea", status: "todo", kind: "request", requirement_id: "N-06", bound: false, comments: [] },
      {
        id: "N-07",
        title: "Rejected idea",
        status: "rejected",
        kind: "request",
        requirement_id: "N-07",
        bound: false,
        comments: [{ id: "C-02", body: "review comment", pending: true, resolved: false }],
      },
    ],
  });

  // Supports all 3 views: graph, pool, global.
  assert.equal(store.setActiveView("pool"), true);
  assert.equal(store.activeView, "pool");
  assert.equal(store.setActiveView("global"), true);
  assert.equal(store.setActiveView("graph"), true);

  const groups = store.getGroups();
  const buckets = store.classifyGroups(groups);
  assert.deepEqual(buckets.boundActive.map(g => g[0].id), ["N-05"]);
  assert.deepEqual(buckets.boundDone.map(g => g[0].id), ["N-02", "N-01"]);
  assert.deepEqual(buckets.poolOpen.map(g => g[0].id), ["N-06"]);
  assert.deepEqual(buckets.poolRejected.map(g => g[0].id), ["N-07"]);
  assert.deepEqual(store.getBoundProgress(groups), { done: 2, total: 3 });

  // By default graph shows only boundActive and folds boundDone; unbound requirements stay in pool.
  const folded = store.getGraphDisplay(groups, "all");
  assert.deepEqual(folded.shownNodes.map(n => n.id), ["N-05"]);
  assert.deepEqual(folded.collapsedDoneGroups.map(g => g[0].id), ["N-02", "N-01"]);

  // Expanding a single done group reveals only that chain on the graph.
  assert.equal(store.toggleDoneGroup("N-02"), true);
  assert.deepEqual(store.getGraphDisplay(groups, "all").shownNodes.map(n => n.id), ["N-05", "N-02", "N-03", "N-04"]);

  // expandAllDone reveals all bound done groups; setExpandAllDone(false) collapses everything back.
  store.setExpandAllDone(true);
  assert.deepEqual(store.getGraphDisplay(groups, "all").collapsedDoneGroups, []);
  store.setExpandAllDone(false);
  assert.equal(store.getGraphDisplay(groups, "all").collapsedDoneGroups.length, 2);

  // Pool defaults to open ideas only; rejected ideas hidden until opened.
  assert.deepEqual(store.getPoolVisibleNodes(groups).map(n => n.id), ["N-06"]);
  assert.equal(store.togglePoolRejected(), true);
  assert.deepEqual(store.getPoolVisibleNodes(groups).map(n => n.id), ["N-06", "N-07"]);

  // Cross-view pending items surface comments from BOTH completed and rejected nodes.
  const pending = store.getPendingItems(groups);
  assert.deepEqual(pending.map(p => [p.node.id, p.view, p.bucket]), [
    ["N-04", "graph", "bound_done"],
    ["N-07", "pool", "pool_rejected"],
  ]);

  // expandForNode automatically expands collapsed buckets for deep links and pending jumps.
  store.poolRejectedOpen = false;
  assert.equal(store.getNodeView("N-04", groups), "graph");
  assert.equal(store.getNodeView("N-07", groups), "pool");
  store.expandForNode("N-04", groups);
  store.expandForNode("N-07", groups);
  assert.equal(store.expandedDoneGroups.has("N-02"), true);
  assert.equal(store.poolRejectedOpen, true);

  // Binding from design D while graph filter is "blocked" resets filter, keeps selection handoff to choose(),
  // preserves D's unsent draft, restores R's draft, updates URL hash, and works in reverse for unbind too.
  const bindStore = new TaskStore({ selectedId: "N-06" });
  let composerValue = "根需求 R 的草稿";
  let currentHash = "#N-06";
  const chooseLikeApp = id => {
    if (!bindStore.selectNode(id, composerValue)) return false;
    if (id && bindStore.activeView !== "global") currentHash = "#" + id;
    composerValue = bindStore.getDraft(id);
    return true;
  };
  bindStore.filter = "blocked";
  bindStore.setActiveView("pool");
  bindStore.setTask({
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Blocked node", status: "blocked", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-06", title: "Req R", status: "active", kind: "request", requirement_id: "N-06", bound: false, comments: [] },
      { id: "N-07", title: "Design D", status: "active", kind: "design", requirement_id: "N-06", bound: false, comments: [] },
    ],
  });
  // Switch to design D and type D's draft.
  assert.equal(chooseLikeApp("N-07"), true);
  assert.equal(currentHash, "#N-07");
  assert.equal(bindStore.getDraft("N-06"), "根需求 R 的草稿");
  composerValue = "设计 D 的草稿";

  // Server binds requirement (N-06 & N-07 become bound=true), API returns root N-06.
  bindStore.setTask({
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Blocked node", status: "blocked", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-06", title: "Req R", status: "active", kind: "request", requirement_id: "N-06", bound: true, comments: [] },
      { id: "N-07", title: "Design D", status: "done", kind: "design", requirement_id: "N-06", bound: true, comments: [] },
    ],
  });
  const bindGroups = bindStore.getGroups();
  const revealed = bindStore.revealNode("N-06", bindGroups);
  assert.deepEqual(revealed, { view: "graph", filterReset: true, targetId: "N-06" });
  // revealNode MUST NOT mutate selectedId so choose() still runs draft save/restore and URL sync!
  assert.equal(bindStore.selectedId, "N-07");
  assert.equal(bindStore.filter, "all");
  assert.equal(bindStore.activeView, "graph");
  const shownAfterBind = bindStore.getGraphDisplay(bindGroups, bindStore.filter).shownNodes;
  assert.equal(shownAfterBind.some(n => n.id === "N-06"), true);
  const resolvedBind = bindStore.resolveCurrentNode(shownAfterBind, bindStore.filter, revealed.targetId);
  assert.equal(resolvedBind?.id, "N-06");
  assert.equal(chooseLikeApp(resolvedBind.id), true);
  assert.equal(bindStore.selectedId, "N-06");
  assert.equal(currentHash, "#N-06");
  assert.equal(composerValue, "根需求 R 的草稿");
  assert.equal(bindStore.getDraft("N-07"), "设计 D 的草稿");

  // Reverse flow: switch to Design D on graph, edit D's draft, then unbind from D -> pool on R.
  assert.equal(chooseLikeApp("N-07"), true);
  assert.equal(composerValue, "设计 D 的草稿");
  composerValue = "设计 D 修改后的草稿";
  bindStore.setTask({
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Blocked node", status: "blocked", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-06", title: "Req R", status: "active", kind: "request", requirement_id: "N-06", bound: false, comments: [] },
      { id: "N-07", title: "Design D", status: "active", kind: "design", requirement_id: "N-06", bound: false, comments: [] },
    ],
  });
  const unbindGroups = bindStore.getGroups();
  const revealedUnbind = bindStore.revealNode("N-06", unbindGroups);
  assert.deepEqual(revealedUnbind, { view: "pool", filterReset: false, targetId: "N-06" });
  assert.equal(bindStore.selectedId, "N-07");
  const poolAfterUnbind = bindStore.getPoolVisibleNodes(unbindGroups);
  const resolvedUnbind = bindStore.resolveCurrentNode(poolAfterUnbind, "all", revealedUnbind.targetId);
  assert.equal(resolvedUnbind?.id, "N-06");
  assert.equal(chooseLikeApp(resolvedUnbind.id), true);
  assert.equal(bindStore.selectedId, "N-06");
  assert.equal(currentHash, "#N-06");
  assert.equal(composerValue, "根需求 R 的草稿");
  assert.equal(bindStore.getDraft("N-07"), "设计 D 修改后的草稿");
});
