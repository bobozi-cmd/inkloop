import { ApiClient } from "./api.js";
import { MarkdownRenderer } from "./markdown.js";
import { $, el, icon } from "./panel.js";
import { guessArtifactIcon } from "./viewer.js";

export const DEFAULT_GLOBAL_CATEGORIES = ["设计", "规范", "资料"];

const PRESET_TONE = {
  设计: "tone-design",
  规范: "tone-convention",
  资料: "tone-reference",
};

/**
 * Normalizes artifact_revision rows (newest -> oldest) using immutable
 * server-assigned `kind` ('version' | 'check') and `version` numbers so
 * reusing an old path or doing in-place checks never renumbers published versions.
 */
export function classifyRevisions(revisions = []) {
  const hasServerKind = revisions.some(rev => rev.kind === "version" || rev.kind === "check");
  if (hasServerKind) {
    let seenLatestVersion = false;
    const entries = revisions.map(rev => {
      const isSnapshot = rev.kind !== "check";
      const isCurrent = isSnapshot && !seenLatestVersion;
      if (isSnapshot) seenLatestVersion = true;
      return { rev, isCurrent, isSnapshot, versionNo: isSnapshot ? rev.version : null };
    });
    const snapshotCount = entries.filter(entry => entry.isSnapshot).length;
    return { entries, snapshotCount, totalCount: revisions.length };
  }
  // Fallback for legacy payloads without server-assigned kind/version
  const chrono = [...revisions].reverse();
  let prevLoc = null;
  let nextNo = 0;
  const annotated = chrono.map(rev => {
    const isSnapshot = prevLoc === null || rev.location !== prevLoc;
    prevLoc = rev.location;
    if (isSnapshot) nextNo += 1;
    return { rev, isCurrent: false, isSnapshot, versionNo: isSnapshot ? nextNo : null };
  });
  const entries = annotated.reverse();
  const latestSnap = entries.find(e => e.isSnapshot);
  if (latestSnap) latestSnap.isCurrent = true;
  return { entries, snapshotCount: nextNo, totalCount: revisions.length };
}

export function defaultGlobalTitle(location) {
  if (!location || MarkdownRenderer.isWebUrl(location)) return "";
  const base = location.split("/").pop() || "";
  const dot = base.lastIndexOf(".");
  return dot > 0 ? base.slice(0, dot) : base;
}

export function normalizeLocalArtifactPath(location) {
  const raw = (location || "").trim();
  if (!raw || MarkdownRenderer.isWebUrl(raw)) return raw;
  if (raw.startsWith("/") || raw.includes("\\")) return raw;
  const parts = [];
  for (const seg of raw.split("/")) {
    if (!seg || seg === ".") continue;
    if (seg === "..") return raw;
    parts.push(seg);
  }
  return parts.length ? parts.join("/") : raw;
}

export function isLocationChanged(origLocation, nextLocation) {
  const raw = (nextLocation || "").trim();
  if (!raw) return false;
  return normalizeLocalArtifactPath(raw) !== normalizeLocalArtifactPath(origLocation);
}

export function buildGlobalEditPayload(item, { location, title, category, summary, node }) {
  const nextLoc = (location || "").trim();
  const nextTitle = (title || "").trim();
  const nextCat = (category || "").trim();
  const nextSummary = (summary || "").trim();
  const nextNode = node || "";
  const locChanged = isLocationChanged(item.location, nextLoc);

  const payload = { id: item.id, revision: item.revision };
  if (locChanged) {
    payload.location = nextLoc;
    payload.node = nextNode;
  } else if (nextNode !== (item.updated_by_node || "")) {
    payload.node = nextNode;
  }
  if (nextTitle !== (item.title || "")) payload.title = nextTitle;
  if (nextCat !== (item.category || "")) payload.category = nextCat;
  if (nextSummary !== (item.summary || "")) payload.summary = nextSummary;
  return Object.keys(payload).length > 2 ? payload : null;
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export class GlobalInfoView {
  constructor({ store, viewer, actions }) {
    this.store = store;
    this.viewer = viewer;
    this.actions = actions;

    this.rootEl = $("#globalView");
    this.catsEl = $("#globalCategories");
    this.staleToggle = $("#globalStaleToggle");
    this.addBtn = $("#addGlobalBtn");
    this.gridEl = $("#globalGrid");
    this.emptyEl = $("#globalEmpty");
    this.toastEl = $("#globalToast");

    this._bindEvents();
  }

  _bindEvents() {
    this.staleToggle.onclick = () => {
      if (!this.store.isProjectReady()) return;
      this.store.globalStaleOnly = !this.store.globalStaleOnly;
      this.render();
    };
    this.addBtn.onclick = () => {
      if (!this.store.isProjectReady()) return;
      this.actions.openGlobalAdd(this.store.loadedProjectId);
    };
    document.addEventListener("click", e => {
      for (const menu of this.gridEl.querySelectorAll(".cardMore[open]")) {
        if (!menu.contains(e.target)) menu.open = false;
      }
    });
  }

  _flashToast(msg) {
    this.toastEl.textContent = msg;
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      if (this.toastEl.textContent === msg) this.toastEl.textContent = "";
    }, 2200);
  }

  _renderCategoryPills(allItems) {
    const counts = new Map();
    for (const item of allItems) {
      const cat = (item.category || "").trim();
      if (cat) counts.set(cat, (counts.get(cat) || 0) + 1);
    }
    if (this.store.globalCategory !== "all" && !counts.has(this.store.globalCategory)) {
      this.store.globalCategory = "all";
    }
    const orderedCats = [
      ...DEFAULT_GLOBAL_CATEGORIES.filter(cat => counts.has(cat)),
      ...[...counts.keys()].filter(cat => !DEFAULT_GLOBAL_CATEGORIES.includes(cat)),
    ];
    this.catsEl.replaceChildren();
    const entries = [["all", "全部", allItems.length], ...orderedCats.map(cat => [cat, cat, counts.get(cat)])];
    for (const [key, label, count] of entries) {
      const btn = el("button", "catPill");
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(this.store.globalCategory === key));
      btn.append(document.createTextNode(label), el("span", "catCount", String(count)));
      btn.onclick = () => {
        this.store.globalCategory = key;
        this.render();
      };
      this.catsEl.append(btn);
    }
  }

  _buildMoreMenu(item, ownerProjectId) {
    const details = el("details", "cardMore");
    const summary = el("summary", "gBtn iconBtn");
    summary.title = "更多操作";
    summary.setAttribute("aria-label", "更多操作 " + item.id);
    summary.append(icon("more"));
    details.append(summary);

    const menu = el("div", "cardMoreMenu", "");
    menu.setAttribute("role", "menu");

    const pathEl = el("div", "cardMorePath", item.location);
    pathEl.title = item.location;
    menu.append(pathEl);

    const editBtn = el("button", "moreMenuItem", "编辑属性");
    editBtn.type = "button";
    editBtn.prepend(icon("edit"));
    editBtn.onclick = () => {
      details.open = false;
      if (!this.store.isProjectReady(ownerProjectId)) return;
      this.actions.openGlobalEdit(item, ownerProjectId);
    };

    const copyBtn = el("button", "moreMenuItem", "复制路径");
    copyBtn.type = "button";
    copyBtn.prepend(icon("copy"));
    copyBtn.onclick = async () => {
      details.open = false;
      try {
        await navigator.clipboard.writeText(item.location);
        this._flashToast("已复制：" + item.location);
      } catch {
        this._flashToast("请手动复制路径");
      }
    };

    const removeBtn = el("button", "moreMenuItem dangerItem", "移除关联");
    removeBtn.type = "button";
    removeBtn.prepend(icon("trash"));
    removeBtn.onclick = () => {
      details.open = false;
      if (!this.store.isProjectReady(ownerProjectId)) return;
      this.actions.removeGlobal(item, ownerProjectId);
    };

    menu.append(editBtn, copyBtn, removeBtn);
    details.append(menu);
    return details;
  }

  _buildCard(item, ownerProjectId) {
    const isStale = item.freshness === "stale";
    const isWeb = MarkdownRenderer.isWebUrl(item.location);
    const isImg = MarkdownRenderer.isImagePath(item.location);
    const title = item.title || (isWeb ? item.location : item.location.split("/").pop() || item.location);
    const revisions = item.revisions || [];
    const { snapshotCount, totalCount } = classifyRevisions(revisions);

    const card = el("article", "globalCard" + (isStale ? " isStale" : ""));

    if (isImg) {
      const thumbBtn = el("button", "globalThumb");
      thumbBtn.type = "button";
      thumbBtn.title = "点击放大查看 · " + item.location;
      const img = el("img");
      const latestRevId = revisions[0]?.id ?? null;
      const projectId = this.store.projectId || this.store.task?.project?.id || null;
      img.src = ApiClient.artifactUrl(item.id, "raw", { revId: latestRevId, projectId });
      img.alt = title;
      img.loading = "lazy";
      img.onerror = () => {
        thumbBtn.replaceChildren(el("span", "globalThumbMissing", "图片暂不可预览或文件缺失"));
      };
      thumbBtn.append(img);
      thumbBtn.onclick = () => this.viewer.openArtifact(item);
      card.append(thumbBtn);
    }

    const body = el("div", "globalCardBody");

    const topRow = el("div", "row globalMetaRow");
    const badges = el("div", "inline globalBadges");
    badges.append(el("span", "id", item.id));
    if (item.category) {
      const tone = PRESET_TONE[item.category] || "tone-custom";
      badges.append(el("span", "catBadge " + tone, item.category));
    }
    const fresh = el("span", "freshBadge " + (isStale ? "stale" : "current"), isStale ? "待更新" : "已同步");
    topRow.append(badges, fresh);
    body.append(topRow);

    const headBtn = el(isWeb ? "a" : "button", "globalTitle");
    headBtn.title = item.location;
    headBtn.append(icon(guessArtifactIcon(item.location)), el("span", "", title));
    if (isWeb) {
      headBtn.href = item.location;
      headBtn.target = "_blank";
      headBtn.rel = "noopener noreferrer";
    } else {
      headBtn.type = "button";
      headBtn.onclick = () => this.viewer.openArtifact(item);
    }
    body.append(headBtn);

    if (item.summary) {
      body.append(el("p", "globalSummary", item.summary));
    }

    const prov = el("div", "globalProv");
    if (item.updated_by_node) {
      const nodeObj = this.store.getNode(item.updated_by_node);
      const nodeLabel = nodeObj ? `${item.updated_by_node} · ${nodeObj.title}` : item.updated_by_node;
      const nodeLink = el("button", "nodeJumpBtn", "上次同步 " + nodeLabel);
      nodeLink.type = "button";
      nodeLink.onclick = () => this.actions.jumpToNode(item.updated_by_node);
      prov.append(nodeLink);
    }
    if (item.updated_at) {
      const prefix = isStale ? "标记待更新 " : item.updated_by_node ? "" : "上次同步 ";
      prov.append(el("span", "globalTime", prefix + formatTime(item.updated_at)));
    }
    if (prov.children.length) body.append(prov);

    if (isStale && item.stale_reason) {
      const note = el("div", "staleNotice");
      note.append(icon("alert"), el("span", "", "待更新原因：" + item.stale_reason));
      body.append(note);
    }

    const foot = el("div", "globalActions");
    const syncBtn = el("button", isStale ? "gBtn primaryBtn" : "gBtn", isStale ? "确认更新" : "更新");
    syncBtn.type = "button";
    syncBtn.prepend(icon("refresh"));
    syncBtn.onclick = () => {
      if (!this.store.isProjectReady(ownerProjectId)) return;
      this.actions.openGlobalSync(item, ownerProjectId);
    };
    foot.append(syncBtn);

    if (!isStale) {
      const staleBtn = el("button", "gBtn warnBtn", "标记待更新");
      staleBtn.type = "button";
      staleBtn.onclick = () => {
        if (!this.store.isProjectReady(ownerProjectId)) return;
        this.actions.openGlobalStale(item, ownerProjectId);
      };
      foot.append(staleBtn);
    }

    if (totalCount) {
      const histLabel = snapshotCount > 1 ? `历史版本 (${snapshotCount})` : `更新记录 (${totalCount})`;
      const histBtn = el("button", "gBtn", histLabel);
      histBtn.type = "button";
      histBtn.prepend(icon("history"));
      histBtn.onclick = () => {
        if (!this.store.isProjectReady(ownerProjectId)) return;
        this.actions.openGlobalHistory(item);
      };
      foot.append(histBtn);
    }

    foot.append(this._buildMoreMenu(item, ownerProjectId));
    body.append(foot);

    card.append(body);
    return card;
  }

  render() {
    if (!this.store.isProjectReady()) {
      this.addBtn.disabled = true;
      this.staleToggle.disabled = true;
      this.staleToggle.setAttribute("aria-pressed", "false");
      this.staleToggle.classList.remove("hasStale");
      $("#globalStaleToggleCount").textContent = "0";
      this.catsEl.replaceChildren();
      this.gridEl.replaceChildren();
      this.emptyEl.hidden = false;
      $("#globalEmptyTitle").textContent = this.store.projectError ? "当前项目不可用" : "正在加载全局信息…";
      $("#globalEmptyDesc").textContent = this.store.projectError || "新项目数据加载完成后将显示全局信息。";
      return;
    }
    this.addBtn.disabled = false;
    this.staleToggle.disabled = false;
    const ownerProjectId = this.store.loadedProjectId;
    const allItems = this.store.task.artifacts || [];
    const staleCount = this.store.getStaleGlobalCount();
    this._renderCategoryPills(allItems);

    this.staleToggle.setAttribute("aria-pressed", String(this.store.globalStaleOnly));
    $("#globalStaleToggleCount").textContent = String(staleCount);
    this.staleToggle.classList.toggle("hasStale", staleCount > 0);

    const shown = this.store.getGlobalArtifacts();
    this.gridEl.replaceChildren(...shown.map(item => this._buildCard(item, ownerProjectId)));
    this.emptyEl.hidden = shown.length > 0;
    if (!shown.length) {
      $("#globalEmptyTitle").textContent = allItems.length ? "当前筛选条件下没有全局信息" : "尚未登记全局信息";
      $("#globalEmptyDesc").textContent = allItems.length
        ? "可切换分类或取消「仅看待更新」查看全部全局信息。"
        : "点击右上角「添加全局信息」，登记架构图、ER 图、代码目录约束等全局文档或图表。";
    }
  }
}
