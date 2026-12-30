import assert from "node:assert/strict";
import test from "node:test";

import { ApiClient } from "../src/inkloop/web/js/api.js";
import { computeTopologicalLayers } from "../src/inkloop/web/js/canvas.js";
import {
  buildGlobalEditPayload,
  classifyRevisions,
  defaultGlobalTitle,
  isLocationChanged,
  normalizeLocalArtifactPath,
} from "../src/inkloop/web/js/global-view.js";
import { MarkdownRenderer } from "../src/inkloop/web/js/markdown.js";
import { extractConclusionSummary, rejectedLabel } from "../src/inkloop/web/js/panel.js";
import { TaskStore, parseLocationState } from "../src/inkloop/web/js/store.js";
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

test("TaskStore classifies graph/pool buckets, folds with DAG reference-count visibility, and supports focus mode", () => {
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
      { id: "N-05", title: "DAG req", status: "active", kind: "request", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-08", title: "Des A", status: "done", kind: "design", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-09", title: "Des B", status: "done", kind: "design", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-10", title: "Impl A", status: "active", kind: "implementation", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-11", title: "Impl B", status: "active", kind: "implementation", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-12", title: "Merge", status: "todo", kind: "implementation", requirement_id: "N-05", bound: true, comments: [] },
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
    edges: [
      { from: "N-02", to: "N-03", relation: "flow" },
      { from: "N-03", to: "N-04", relation: "flow" },
      { from: "N-05", to: "N-08", relation: "flow" },
      { from: "N-05", to: "N-09", relation: "flow" },
      { from: "N-08", to: "N-10", relation: "flow" },
      { from: "N-09", to: "N-11", relation: "flow" },
      { from: "N-10", to: "N-12", relation: "flow" },
      { from: "N-11", to: "N-12", relation: "flow" },
      { from: "N-04", to: "N-12", relation: "depends" },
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

  // By default hideDone=true folds completed bound groups into foldedDoneGroups; DAG active nodes stay visible.
  const plan0 = store.getGraphPlan(groups, "all");
  assert.deepEqual(plan0.visibleNodes.map(n => n.id), ["N-05", "N-08", "N-09", "N-10", "N-11", "N-12"]);
  assert.deepEqual(plan0.foldedDoneGroups.map(g => g[0].id), ["N-02", "N-01"]);

  // Reference-count folding: collapsing Des A (N-08) hides exclusive Impl A (N-10),
  // keeps shared convergence Merge (N-12) visible, and attaches a fold-ref edge + collapsedSources!
  assert.equal(store.toggleNodeCollapse("N-08"), true);
  const planFoldA = store.getGraphPlan(groups, "all");
  assert.deepEqual(planFoldA.visibleNodes.map(n => n.id), ["N-05", "N-08", "N-09", "N-11", "N-12"]);
  assert.equal(planFoldA.foldMeta.get("N-08").hiddenCount, 1);
  assert.deepEqual(planFoldA.foldMeta.get("N-12").collapsedSources, ["N-08"]);
  assert.equal(
    planFoldA.visibleEdges.some(e => e.from === "N-08" && e.to === "N-12" && e.isFoldRef === true),
    true
  );

  // Collapsing BOTH Des A (N-08) and Des B (N-09) hides Impl A, Impl B, AND Merge (N-12).
  store.toggleNodeCollapse("N-09");
  const planFoldBoth = store.getGraphPlan(groups, "all");
  assert.deepEqual(planFoldBoth.visibleNodes.map(n => n.id), ["N-05", "N-08", "N-09"]);
  store.toggleNodeCollapse("N-08");
  store.toggleNodeCollapse("N-09");

  // Drill-down focus mode on N-05 includes its subgraph PLUS cross-requirement parent N-04 feeding into N-12.
  store.focusNode("N-05");
  const focusPlan = store.getGraphPlan(groups, "all");
  assert.equal(focusPlan.focusMode, true);
  assert.equal(focusPlan.visibleNodes.some(n => n.id === "N-04"), true);
  assert.equal(focusPlan.visibleNodes.some(n => n.id === "N-01"), false);
  store.exitFocus();

  // Topological layering places N-05(0) -> N-08/N-09(1) -> N-10/N-11(2) -> N-12(3).
  const { layer } = computeTopologicalLayers(
    ["N-05", "N-08", "N-09", "N-10", "N-11", "N-12"],
    store.getEdges(),
    ["N-05"]
  );
  assert.equal(layer.get("N-05"), 0);
  assert.equal(layer.get("N-08"), 1);
  assert.equal(layer.get("N-10"), 2);
  assert.equal(layer.get("N-12"), 3);

  // DAG-safe getDeleteCascade: deleting Des A (N-08) cascades to Impl A (N-10) but preserves shared Merge (N-12).
  assert.deepEqual(
    store.getDeleteCascade(store.getNode("N-08")).map(n => n.id),
    ["N-10"]
  );

  // Turning off hideDone reveals completed roots in compact in-place folded form (`N-02 (+2)`).
  store.setHideDone(false, groups);
  const donePlan = store.getGraphPlan(groups, "all");
  assert.equal(donePlan.visibleNodes.some(n => n.id === "N-02"), true);
  assert.equal(donePlan.visibleNodes.some(n => n.id === "N-04"), false);
  assert.equal(donePlan.foldMeta.get("N-02").hiddenCount, 2);
  assert.equal(donePlan.foldMeta.get("N-02").hasPendingHidden, true);

  // Cross-view pending items & expandForNode penetrate folded completed and rejected chains.
  const pending = store.getPendingItems(groups);
  assert.deepEqual(pending.map(p => [p.node.id, p.view, p.bucket]), [
    ["N-04", "graph", "bound_done"],
    ["N-07", "pool", "pool_rejected"],
  ]);
  store.setHideDone(true, groups);
  store.poolRejectedOpen = false;
  store.expandForNode("N-04", groups);
  store.expandForNode("N-07", groups);
  assert.equal(store.hideDone, false);
  assert.equal(store.collapsedNodes.has("N-02"), false);
  assert.equal(store.poolRejectedOpen, true);

  // Collapsing Impl A (N-10) when its only child Merge (N-12) stays visible via Impl B (N-11)
  // sets isCollapsed=true with hiddenCount=0 (no fake `+1` badge) and fold-ref chip on N-12.
  assert.equal(store.toggleNodeCollapse("N-10"), true);
  const planZeroHidden = store.getGraphPlan(groups, "all");
  assert.equal(planZeroHidden.foldMeta.get("N-10").isCollapsed, true);
  assert.equal(planZeroHidden.foldMeta.get("N-10").hiddenCount, 0);
  assert.deepEqual(planZeroHidden.foldMeta.get("N-12").collapsedSources, ["N-10"]);
  store.toggleNodeCollapse("N-10");

  // Binding from design D while graph filter is "blocked" and focus is on another root resets BOTH,
  // keeps selection handoff to choose(), preserves D's unsent draft, restores R's draft, updates hash,
  // and works in reverse for unbind too.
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
  bindStore.focusNode("N-01");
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
  assert.equal(bindStore.focusedRootId, "");
  assert.equal(bindStore.activeView, "graph");
  const shownAfterBind = bindStore.getGraphPlan(bindGroups, bindStore.filter).visibleNodes;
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

test("TaskStore rescues convergence node whose only remaining parent is in a hidden done group and tracks delivery flags", () => {
  const store = new TaskStore();
  store.setTask({
    title: "Demo",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Done external", status: "done", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-02", title: "Active req", status: "active", kind: "request", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-04", title: "Surviving merge", status: "done", kind: "implementation", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-05", title: "Done req with open branch", status: "done", kind: "request", requirement_id: "N-05", bound: true, comments: [] },
      { id: "N-06", title: "Still active impl", status: "active", kind: "implementation", requirement_id: "N-05", bound: true, comments: [] },
    ],
    edges: [
      // Same-req design N-03 was deleted; N-04 survives because external done node N-01 feeds into it.
      { from: "N-01", to: "N-04", relation: "depends" },
      { from: "N-05", to: "N-06", relation: "flow" },
    ],
  });

  const groups = store.getGroups();
  // Progress uses root status directly: N-01 (done) + N-05 (done) = 2 / 3 (N-02 stays active until explicitly closed).
  assert.deepEqual(store.getBoundProgress(groups), { done: 2, total: 3 });
  assert.deepEqual(store.getGroupDeliveryFlags(groups.get("N-02")), {
    readyToComplete: true,
    hasUnfinishedBranches: false,
  });
  assert.deepEqual(store.getGroupDeliveryFlags(groups.get("N-05")), {
    readyToComplete: false,
    hasUnfinishedBranches: true,
  });

  // With hideDone=true, N-01 is hidden, yet surviving convergence node N-04 MUST stay visible
  // and report N-01 in hiddenExternalSources (distinct from manual collapsedSources).
  const plan = store.getGraphPlan(groups, "all");
  assert.equal(plan.visibleNodes.some(n => n.id === "N-04"), true);
  assert.deepEqual(plan.foldMeta.get("N-04").hiddenExternalSources, ["N-01"]);
  assert.deepEqual(plan.foldMeta.get("N-04").collapsedSources, []);
  assert.deepEqual(store.revealNode("N-04", groups), { view: "graph", filterReset: false, targetId: "N-04" });

  // Strict readyToComplete: blocked root or blocked design suppresses readyToComplete until unblocked.
  const strictStore = new TaskStore();
  strictStore.setTask({
    title: "Strict",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Root blocked", status: "blocked", kind: "request", requirement_id: "N-01", bound: true, comments: [] },
      { id: "N-02", title: "Design done", status: "done", kind: "design", requirement_id: "N-01", bound: true, comments: [] },
      { id: "N-03", title: "Impl done", status: "done", kind: "implementation", requirement_id: "N-01", bound: true, comments: [] },
      { id: "N-04", title: "Root active", status: "active", kind: "request", requirement_id: "N-04", bound: true, comments: [] },
      { id: "N-05", title: "Design blocked", status: "blocked", kind: "design", requirement_id: "N-04", bound: true, comments: [] },
      { id: "N-06", title: "Impl done", status: "done", kind: "implementation", requirement_id: "N-04", bound: true, comments: [] },
    ],
  });
  const strictGroups = strictStore.getGroups();
  assert.equal(strictStore.getGroupDeliveryFlags(strictGroups.get("N-01")).readyToComplete, false);
  assert.equal(strictStore.getGroupDeliveryFlags(strictGroups.get("N-04")).readyToComplete, false);
  strictStore.getNode("N-05").status = "done";
  assert.equal(strictStore.getGroupDeliveryFlags(strictStore.getGroups().get("N-04")).readyToComplete, true);

  // Clicking an external hidden source under `pending` filter resets conflicting filter, reveals that specific source,
  // supports multiple external sources independently, and preserves M's selection and unsent draft.
  const extStore = new TaskStore({ selectedId: "N-04" });
  extStore.filter = "pending";
  extStore.saveDraft("N-04", "M 的未发送草稿");
  extStore.setTask({
    title: "Ext",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Done X1", status: "done", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-02", title: "Done X2", status: "done", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-03", title: "Active req", status: "active", kind: "request", requirement_id: "N-03", bound: true, comments: [] },
      {
        id: "N-04",
        title: "Merge M",
        status: "active",
        kind: "implementation",
        requirement_id: "N-03",
        bound: true,
        comments: [{ id: "C-01", body: "pending", pending: true, resolved: false }],
      },
    ],
    edges: [
      { from: "N-01", to: "N-04", relation: "depends" },
      { from: "N-02", to: "N-04", relation: "depends" },
    ],
  });
  const extGroups = extStore.getGroups();
  const pendingPlan = extStore.getGraphPlan(extGroups, extStore.filter);
  assert.equal(pendingPlan.visibleNodes.some(n => n.id === "N-04"), true);
  assert.deepEqual(pendingPlan.foldMeta.get("N-04").hiddenExternalSources, ["N-01", "N-02"]);
  const expRes = extStore.expandExternalSource("N-02", extGroups, "N-04");
  assert.deepEqual(expRes, { expanded: true, filterReset: true, navigatedToPool: false, targetId: "" });
  assert.equal(extStore.filter, "all");
  assert.equal(extStore.selectedId, "N-04");
  assert.equal(extStore.getDraft("N-04"), "M 的未发送草稿");
  const afterExtPlan = extStore.getGraphPlan(extGroups, extStore.filter);
  assert.equal(afterExtPlan.visibleNodes.some(n => n.id === "N-02"), true);
  assert.equal(afterExtPlan.visibleNodes.some(n => n.id === "N-04"), true);

  // Reverse combination: M belongs to a DONE group (hideDone=true) with pending comment, while external X is ACTIVE without pending.
  // Clicking X under `pending` filter MUST keep M visible, selected, and preserve M's draft after filter resets!
  const revStore = new TaskStore({ selectedId: "N-04" });
  revStore.filter = "pending";
  revStore.saveDraft("N-04", "已完成组 M 的草稿");
  revStore.setTask({
    title: "Rev",
    goal: "",
    artifacts: [],
    nodes: [
      { id: "N-01", title: "Active X", status: "active", kind: "node", requirement_id: null, bound: true, comments: [] },
      { id: "N-02", title: "Done req", status: "done", kind: "request", requirement_id: "N-02", bound: true, comments: [] },
      { id: "N-03", title: "Done des", status: "done", kind: "design", requirement_id: "N-02", bound: true, comments: [] },
      {
        id: "N-04",
        title: "Done M",
        status: "done",
        kind: "implementation",
        requirement_id: "N-02",
        bound: true,
        comments: [{ id: "C-01", body: "pending on done M", pending: true, resolved: false }],
      },
      { id: "N-05", title: "Pool X", status: "todo", kind: "request", requirement_id: "N-05", bound: false, comments: [] },
    ],
    edges: [
      { from: "N-02", to: "N-03", relation: "flow" },
      { from: "N-03", to: "N-04", relation: "flow" },
      { from: "N-01", to: "N-04", relation: "depends" },
      { from: "N-05", to: "N-04", relation: "depends" },
    ],
  });
  const revGroups = revStore.getGroups();
  assert.equal(revStore.hideDone, true);
  const revPendingPlan = revStore.getGraphPlan(revGroups, revStore.filter);
  assert.deepEqual(revPendingPlan.foldMeta.get("N-04").hiddenExternalSources, ["N-01", "N-05"]);
  const revRes = revStore.expandExternalSource("N-01", revGroups, "N-04");
  assert.deepEqual(revRes, { expanded: true, filterReset: true, navigatedToPool: false, targetId: "" });
  assert.equal(revStore.hideDone, false);
  const revAfterPlan = revStore.getGraphPlan(revGroups, revStore.filter);
  assert.equal(revAfterPlan.visibleNodes.some(n => n.id === "N-01"), true);
  assert.equal(revAfterPlan.visibleNodes.some(n => n.id === "N-04"), true);
  assert.equal(revStore.resolveCurrentNode(revAfterPlan.visibleNodes, revStore.filter)?.id, "N-04");
  assert.equal(revStore.getDraft("N-04"), "已完成组 M 的草稿");

  // Pool external source N-05 navigates cleanly to pool view and hands off selection to choose() so M's draft is preserved.
  const poolExtRes = revStore.expandExternalSource("N-05", revGroups, "N-04");
  assert.deepEqual(poolExtRes, { expanded: true, filterReset: false, navigatedToPool: true, targetId: "N-05" });
  assert.equal(revStore.activeView, "pool");
  assert.equal(revStore.selectedId, "N-04");
  assert.equal(revStore.getPoolVisibleNodes(revGroups).some(n => n.id === "N-05"), true);

  // TaskStore.isExactLinearChain only returns true when edges match the exact stage sequence.
  const chainNodes = [{ id: "N-01" }, { id: "N-02" }, { id: "N-03" }];
  assert.equal(
    TaskStore.isExactLinearChain(chainNodes, [
      { from: "N-01", to: "N-02" },
      { from: "N-02", to: "N-03" },
    ]),
    true
  );
  assert.equal(
    TaskStore.isExactLinearChain(chainNodes, [
      { from: "N-01", to: "N-02" },
      { from: "N-01", to: "N-03" },
    ]),
    false
  );
  assert.equal(TaskStore.isExactLinearChain([{ id: "N-01" }, { id: "N-02" }], []), false);
  assert.equal(
    TaskStore.isExactLinearChain(chainNodes, [
      { from: "N-01", to: "N-02" },
      { from: "N-02", to: "N-03" },
      { from: "N-01", to: "N-03" },
    ]),
    false
  );
});

test("rejectedLabel and extractConclusionSummary distinguish dead-end stages cleanly", () => {
  assert.equal(rejectedLabel("request"), "已否决");
  assert.equal(rejectedLabel("design"), "未采纳");
  assert.equal(rejectedLabel("implementation"), "已终止");
  assert.equal(
    extractConclusionSummary("尝试方案 B\n\n终止原因：压测收益仅 0.8%，不值得增加复杂度"),
    "压测收益仅 0.8%，不值得增加复杂度"
  );
  assert.equal(
    extractConclusionSummary("否决原因：接口改动过大", 8),
    "接口改动过大"
  );
  assert.equal(extractConclusionSummary(""), "");
});

test("ApiClient scopes task, artifact, and POST requests with projectId", async () => {
  const calls = [];
  const client = new ApiClient(async (url, opts) => {
    calls.push({ url, opts });
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ title: "ok" }),
      json: async () => ({ id: "C-01" }),
    };
  });
  client.setToken("tok-1");
  client.setProjectId("api-3b7e1d");
  client.setDbId("db-aaaa1111");

  assert.equal(
    ApiClient.artifactUrl("A-01", "raw", { projectId: "api-3b7e1d", revId: 7, download: true }),
    "/api/artifacts/A-01/raw?project=api-3b7e1d&rev=7&download=1"
  );
  assert.equal(client.artifactUrl("A-01", "meta"), "/api/artifacts/A-01/meta?project=api-3b7e1d");

  await client.fetchTask();
  await client.post("/api/comments", { node: "N-01", body: "hi" });
  await client.post("/api/comments/edit", { id: "C-01", revision: 0, body: "x" }, "err", { dbId: "db-override" });
  await client.fetchArtifactMeta("A-01", 2);

  assert.equal(calls[0].url, "/api/task?project=api-3b7e1d");
  assert.equal(calls[1].url, "/api/comments");
  assert.equal(calls[1].opts.headers["X-Inkloop"], "tok-1");
  assert.equal(calls[1].opts.headers["X-Inkloop-Project"], "api-3b7e1d");
  assert.equal(calls[1].opts.headers["X-Inkloop-Db"], "db-aaaa1111");
  assert.equal(calls[2].opts.headers["X-Inkloop-Db"], "db-override");
  assert.equal(calls[3].url, "/api/artifacts/A-01/meta?project=api-3b7e1d&rev=2");
});

test("TaskStore isolates drafts per project and resets transient view state on switchProject", () => {
  const store = new TaskStore({ projectId: "proj-a", selectedId: "N-01" });
  store.setTask({ title: "A", goal: "", project: { id: "proj-a" }, artifacts: [], nodes: [] });
  assert.equal(store.isProjectReady("proj-a"), true);
  assert.equal(store.isProjectReady("proj-b"), false);

  store.activeView = "pool";
  store.filter = "pending";
  store.hideDone = false;
  store.collapsedNodes.add("N-02");
  store.focusedRootId = "N-02";
  store.saveDraft("N-01", "项目 A 的草稿");

  // Switching to proj-b saves active composer draft under proj-a:N-01, resets transient state,
  // and marks project NOT ready until proj-b's snapshot arrives.
  store.switchProject("proj-b", { currentDraft: "项目 A 更新后的草稿" });
  assert.equal(store.projectId, "proj-b");
  assert.equal(store.loadedProjectId, "");
  assert.equal(store.isProjectReady(), false);
  assert.equal(store.isProjectReady("proj-a"), false);
  assert.equal(store.isProjectReady("proj-b"), false);
  assert.equal(store.activeView, "graph");
  assert.equal(store.filter, "all");
  assert.equal(store.hideDone, true);
  assert.equal(store.collapsedNodes.size, 0);
  assert.equal(store.focusedRootId, "");
  assert.equal(store.getDraft("N-01"), "");

  // Once proj-b finishes loading, writes for proj-b are allowed while stale proj-a targets remain blocked.
  store.setTask({ title: "B", goal: "", project: { id: "proj-b" }, artifacts: [], nodes: [] });
  assert.equal(store.isProjectReady("proj-b"), true);
  assert.equal(store.isProjectReady("proj-a"), false);

  // If current project enters an error state, writes are blocked again.
  store.projectError = "项目不可用";
  assert.equal(store.isProjectReady("proj-b"), false);
  store.projectError = "";

  store.selectedId = "N-01";
  store.saveDraft("N-01", "项目 B 的草稿");

  // Switching back to proj-a restores proj-a's draft without colliding with proj-b:N-01
  store.switchProject("proj-a", { currentDraft: "项目 B 最终草稿" });
  assert.equal(store.getDraft("N-01"), "项目 A 更新后的草稿");
  assert.equal(store.getDraft("N-01", "proj-b"), "项目 B 最终草稿");
});

test("MarkdownRenderer attaches project query param to embedded artifact image URLs", () => {
  const md = new MarkdownRenderer();
  const task = {
    project: { id: "beta-123456" },
    artifacts: [{ id: "A-01", location: "docs/arch.svg" }],
    nodes: [],
  };
  const map = MarkdownRenderer.collectImageArtifacts(task);
  const html = md._createParser(map, "", task.project.id).parse("![架构图](docs/arch.svg)");
  assert.match(html, /src="\/api\/artifacts\/A-01\/raw\?project=beta-123456"/);
});

test("parseLocationState distinguishes omitted project param from empty, whitespace, or duplicate params", () => {
  assert.deepEqual(parseLocationState("", "#N-02"), {
    projectId: "",
    hasProjectParam: false,
    invalidProjectLink: false,
    invalidReason: "",
    view: "graph",
    selectedId: "N-02",
  });
  assert.deepEqual(parseLocationState("?project=inkloop-123", "#pool"), {
    projectId: "inkloop-123",
    hasProjectParam: true,
    invalidProjectLink: false,
    invalidReason: "",
    view: "pool",
    selectedId: "",
  });
  for (const badSearch of ["?project=", "?project=%20%20", "?project=a&project=b"]) {
    const parsed = parseLocationState(badSearch, "");
    assert.equal(parsed.hasProjectParam, true);
    assert.equal(parsed.invalidProjectLink, true);
    assert.equal(parsed.projectId, "");
    assert.ok(parsed.invalidReason.length > 0);
  }
});

test("TaskStore isolates formDrafts and commentEditDrafts with baseRevision and baseDbId per project across switches", () => {
  const store = new TaskStore({ projectId: "proj-b", selectedId: "N-01" });
  store.setTask({ title: "B", goal: "", project: { id: "proj-b", db_id: "db-b-1" }, artifacts: [], nodes: [] });
  assert.equal(store.loadedDbId, "db-b-1");

  store.saveFormDraft(
    "node:edit:N-01",
    {
      title: "旧标题",
      body: "我的正文草稿",
      status: "todo",
      baseRevision: 0,
      baseDbId: "db-b-1",
      baseTitle: "旧标题",
      baseBody: "旧正文",
      baseStatus: "todo",
      dirtyTitle: false,
      dirtyBody: true,
      dirtyStatus: false,
    },
    "proj-b"
  );
  store.saveFormDraft(
    "global:add",
    { location: "docs/spec.md", title: "规范", summary: "说明文本", baseDbId: "db-b-1" },
    "proj-b"
  );
  store.saveCommentEditDraft("C-01", "未保存评论修改", "proj-b", "N-01", 0, "db-b-1");

  store.switchProject("proj-a");
  assert.equal(store.loadedDbId, "");
  assert.equal(store.getFormDraft("node:edit:N-01"), null);
  assert.equal(store.getFormDraft("global:add"), null);
  assert.equal(store.getPendingCommentEdit("proj-a", "N-01"), null);

  store.switchProject("proj-b");
  assert.deepEqual(store.getFormDraft("node:edit:N-01"), {
    title: "旧标题",
    body: "我的正文草稿",
    status: "todo",
    baseRevision: 0,
    baseDbId: "db-b-1",
    baseTitle: "旧标题",
    baseBody: "旧正文",
    baseStatus: "todo",
    dirtyTitle: false,
    dirtyBody: true,
    dirtyStatus: false,
  });
  assert.deepEqual(store.getFormDraft("global:add"), {
    location: "docs/spec.md",
    title: "规范",
    summary: "说明文本",
    baseDbId: "db-b-1",
  });
  assert.deepEqual(store.getPendingCommentEdit("proj-b", "N-01"), {
    commentId: "C-01",
    body: "未保存评论修改",
    nodeId: "N-01",
    projectId: "proj-b",
    baseRevision: 0,
    baseDbId: "db-b-1",
  });

  store.clearFormDraft("node:edit:N-01", "proj-b");
  store.clearFormDraft("global:add", "proj-b");
  store.clearCommentEditDraft("C-01", "proj-b");
  assert.equal(store.getFormDraft("node:edit:N-01", "proj-b"), null);
  assert.equal(store.getFormDraft("global:add", "proj-b"), null);
  assert.equal(store.getPendingCommentEdit("proj-b", "N-01"), null);
});

test("TaskStore binds composer drafts to dbId and exposes stale drafts when DB changes at same path", () => {
  const store = new TaskStore({ projectId: "proj-a", selectedId: "N-01" });
  store.setTask({ title: "Old DB", goal: "", project: { id: "proj-a", db_id: "db-old" }, artifacts: [], nodes: [] });
  store.saveDraft("N-01", "旧库新评论草稿");
  assert.equal(store.getDraft("N-01", "proj-a", "db-old"), "旧库新评论草稿");

  // Switch to proj-b, replace proj-a's DB with db-new, then switch back to proj-a.
  store.switchProject("proj-b", { currentDraft: "旧库新评论草稿", currentDraftDbId: "db-old" });
  store.setTask({ title: "B", goal: "", project: { id: "proj-b", db_id: "db-b" }, artifacts: [], nodes: [] });
  store.switchProject("proj-a");
  // Before snapshot loads (dbId empty), DB-scoped draft must NOT leak into composer.
  assert.equal(store.getDraft("N-01", "proj-a", ""), "");

  // After new DB snapshot loads, composer draft is empty while stale draft remains copyable.
  store.setTask({ title: "New DB", goal: "", project: { id: "proj-a", db_id: "db-new" }, artifacts: [], nodes: [] });
  assert.equal(store.getDraft("N-01", "proj-a", "db-new"), "");
  const stale = store.getStaleDraft("N-01", "proj-a", "db-new");
  assert.equal(stale?.text, "旧库新评论草稿");
  assert.equal(stale?.dbId, "db-old");

  // Typing or clearing a draft in db-new must NOT destroy the uncopied stale draft from db-old.
  store.saveDraft("N-01", "新库草稿", "proj-a", "db-new");
  assert.equal(store.getDraft("N-01", "proj-a", "db-new"), "新库草稿");
  assert.equal(store.getStaleDraft("N-01", "proj-a", "db-new")?.text, "旧库新评论草稿");
  store.saveDraft("N-01", "", "proj-a", "db-new");
  assert.equal(store.getStaleDraft("N-01", "proj-a", "db-new")?.text, "旧库新评论草稿");

  // Two consecutive DB swaps accumulate 2 stale drafts; clearDraftByKey removes ONLY the displayed one.
  store.saveDraft("N-01", "第二份库草稿", "proj-a", "db-new");
  const twoStale = store.getStaleDrafts("N-01", "proj-a", "db-third");
  assert.equal(twoStale.length, 2);
  assert.equal(twoStale[0].text, "第二份库草稿");
  assert.equal(twoStale[1].text, "旧库新评论草稿");
  store.clearDraftByKey(twoStale[0].key);
  const remaining = store.getStaleDrafts("N-01", "proj-a", "db-third");
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0].text, "旧库新评论草稿");
  store.clearDraftByKey(remaining[0].key);
  assert.equal(store.getStaleDraft("N-01", "proj-a", "db-third"), null);

  // Promote form draft preserves target and targetBaseRevision across switches.
  store.saveFormDraft(
    "global:promote:A-02",
    {
      target: "A-01",
      targetBaseRevision: 0,
      title: "FileA",
      baseTitle: "FileA",
      dirtyTitle: false,
      baseDbId: "db-new",
    },
    "proj-a"
  );
  store.switchProject("proj-b");
  assert.equal(store.getFormDraft("global:promote:A-02"), null);
  store.switchProject("proj-a");
  assert.equal(store.getFormDraft("global:promote:A-02")?.target, "A-01");
  assert.equal(store.getFormDraft("global:promote:A-02")?.targetBaseRevision, 0);
});

test("TaskStore tracks registry_error from /api/projects without blocking project readiness", () => {
  const store = new TaskStore({ projectId: "proj-a" });
  store.setTask({ title: "Task A", goal: "", nodes: [], artifacts: [], project: { id: "proj-a", db_id: "db-a" } });
  store.setProjects({
    default_project_id: "proj-a",
    projects: [{ id: "proj-a", display_name: "A", available: true }],
    registry_error: "项目登记册格式损坏，请检查或修复：~/.inkloop/projects.json",
  });
  assert.equal(store.registryError, "项目登记册格式损坏，请检查或修复：~/.inkloop/projects.json");
  assert.equal(store.isProjectReady("proj-a"), true);

  store.setProjects({
    default_project_id: "proj-a",
    projects: [{ id: "proj-a", display_name: "A", available: true }],
    registry_error: "",
  });
  assert.equal(store.registryError, "");
});

test("ApiClient.fetchTask surfaces sync_conflict code and conflicts list on HTTP 409", async () => {
  const client = new ApiClient(async () => ({
    ok: false,
    status: 409,
    json: async () => ({
      error: "检测到文本持久化层冲突",
      code: "sync_conflict",
      conflicts: [{ path: ".inkloop/store/nodes/n_1.md", entity_type: "node", lines: [[10, 14]] }],
    }),
  }));
  await assert.rejects(
    () => client.fetchTask({ projectId: "proj-a" }),
    err => {
      assert.equal(err.status, 409);
      assert.equal(err.code, "sync_conflict");
      assert.equal(err.conflicts.length, 1);
      assert.equal(err.conflicts[0].path, ".inkloop/store/nodes/n_1.md");
      return true;
    }
  );
});
