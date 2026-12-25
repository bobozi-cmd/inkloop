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
      this.store.globalStaleOnly = !this.store.globalStaleOnly;
      this.render();
    };
    this.addBtn.onclick = () => this.actions.openGlobalAdd();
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

  _buildCard(item) {
    const isStale = item.freshness === "stale";
    const isWeb = MarkdownRenderer.isWebUrl(item.location);
    const isImg = MarkdownRenderer.isImagePath(item.location);
    const title = item.title || (isWeb ? item.location : item.location.split("/").pop() || item.location);
    const revisions = item.revisions || [];

    const card = el("article", "globalCard" + (isStale ? " isStale" : ""));

    if (isImg) {
      const thumbBtn = el("button", "globalThumb");
      thumbBtn.type = "button";
      thumbBtn.title = "点击放大查看";
      const img = el("img");
      const latestRevId = revisions[0]?.id ?? null;
      img.src = ApiClient.artifactUrl(item.id, "raw", { revId: latestRevId });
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

    if (isStale && item.stale_reason) {
      const note = el("div", "staleNotice");
      note.append(icon("alert"), el("span", "", "待更新：" + item.stale_reason));
      body.append(note);
    }

    body.append(el("div", "globalPath", item.location));

    const prov = el("div", "globalProv");
    if (item.updated_by_node) {
      const nodeLink = el("button", "nodeJumpBtn", "同步于 " + item.updated_by_node);
      nodeLink.type = "button";
      nodeLink.onclick = () => this.actions.jumpToNode(item.updated_by_node);
      prov.append(nodeLink);
    }
    if (item.updated_at) {
      prov.append(el("span", "globalTime", formatTime(item.updated_at)));
    }
    if (revisions.length) {
      const histBtn = el("button", "historyLinkBtn", `演进历史 (${revisions.length})`);
      histBtn.type = "button";
      histBtn.prepend(icon("history"));
      histBtn.onclick = () => this.actions.openGlobalHistory(item);
      prov.append(histBtn);
    }
    if (prov.children.length) body.append(prov);

    const foot = el("div", "globalActions");
    const syncBtn = el("button", isStale ? "gBtn primaryBtn" : "gBtn", isStale ? "标记已同步" : "更新版本");
    syncBtn.type = "button";
    syncBtn.prepend(icon("refresh"));
    syncBtn.onclick = () => this.actions.openGlobalSync(item);
    foot.append(syncBtn);

    if (!isStale) {
      const staleBtn = el("button", "gBtn warnBtn", "标待更新");
      staleBtn.type = "button";
      staleBtn.onclick = () => this.actions.openGlobalStale(item);
      foot.append(staleBtn);
    }

    const editBtn = el("button", "gBtn iconBtn", "");
    editBtn.type = "button";
    editBtn.title = "编辑元信息";
    editBtn.setAttribute("aria-label", "编辑全局信息 " + item.id);
    editBtn.append(icon("edit"));
    editBtn.onclick = () => this.actions.openGlobalEdit(item);

    const copyBtn = el("button", "gBtn iconBtn", "");
    copyBtn.type = "button";
    copyBtn.title = "复制路径";
    copyBtn.setAttribute("aria-label", "复制路径 " + item.location);
    copyBtn.append(icon("copy"));
    copyBtn.onclick = async () => {
      try {
        await navigator.clipboard.writeText(item.location);
        this._flashToast("已复制：" + item.location);
      } catch {
        this._flashToast("请手动复制路径");
      }
    };

    const removeBtn = el("button", "gBtn iconBtn dangerBtn", "");
    removeBtn.type = "button";
    removeBtn.title = "移除全局关联（不删除文件）";
    removeBtn.setAttribute("aria-label", "移除全局信息 " + item.id);
    removeBtn.append(icon("trash"));
    removeBtn.onclick = () => this.actions.removeGlobal(item);

    foot.append(editBtn, copyBtn, removeBtn);
    body.append(foot);

    card.append(body);
    return card;
  }

  render() {
    if (!this.store.task) return;
    const allItems = this.store.task.artifacts || [];
    const staleCount = this.store.getStaleGlobalCount();
    this._renderCategoryPills(allItems);

    this.staleToggle.setAttribute("aria-pressed", String(this.store.globalStaleOnly));
    $("#globalStaleToggleCount").textContent = String(staleCount);
    this.staleToggle.classList.toggle("hasStale", staleCount > 0);

    const shown = this.store.getGlobalArtifacts();
    this.gridEl.replaceChildren(...shown.map(item => this._buildCard(item)));
    this.emptyEl.hidden = shown.length > 0;
    if (!shown.length) {
      $("#globalEmptyTitle").textContent = allItems.length ? "当前筛选条件下没有全局信息" : "尚未登记全局信息";
      $("#globalEmptyDesc").textContent = allItems.length
        ? "可切换分类或取消「仅看待更新」查看全部全局信息。"
        : "点击右上角「添加全局信息」，登记架构图、ER 图、代码目录约束等全局文档或图表。";
    }
  }
}
