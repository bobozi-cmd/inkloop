import { ApiClient } from "./api.js";

const $ = sel => document.querySelector(sel);

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

export function formatBytes(bytes) {
  if (bytes == null || Number.isNaN(bytes)) return "";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

export function guessArtifactIcon(location) {
  if (/^https?:\/\//i.test(location || "")) return "external";
  const lower = (location || "").toLowerCase();
  if (/\.(png|jpe?g|gif|webp|svg|bmp|ico|avif)$/.test(lower)) return "img";
  if (/\.(md|markdown)$/.test(lower)) return "doc";
  if (/\.(csv|tsv)$/.test(lower)) return "table";
  if (/\.(py|js|mjs|cjs|ts|tsx|jsx|json|ya?ml|toml|html?|css|xml|sql|sh|go|rs|java|c|cpp|h|diff|patch)$/.test(lower)) {
    return "code";
  }
  return "file";
}

export function parseDelimited(text, delimiter = ",") {
  const rows = [];
  let row = [];
  let cell = "";
  let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      row.push(cell);
      cell = "";
    } else if (ch === "\r" || ch === "\n") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }
  if (cell.length || row.length) {
    row.push(cell);
    rows.push(row);
  }
  while (rows.length && rows[rows.length - 1].every(v => v === "")) rows.pop();
  return rows;
}

const KIND_LABELS = {
  image: "图片",
  markdown: "Markdown",
  csv: "表格",
  text: "文本",
  pdf: "PDF",
  binary: "文件",
  url: "链接",
};

function setDialogFullscreen(targetDialog, btn, full) {
  targetDialog.classList.toggle("fullscreen", full);
  btn.title = full ? "还原窗口" : "全屏放大";
  btn.setAttribute("aria-label", full ? "还原窗口" : "全屏放大");
  btn.replaceChildren(icon(full ? "shrink" : "expand"));
}

export class FileViewerDialog {
  constructor(store, api, markdown) {
    this.store = store;
    this.api = api;
    this.markdown = markdown;
    this.dialog = $("#viewerDialog");
    this.titleEl = $("#viewerTitle");
    this.badgeEl = $("#viewerBadge");
    this.subEl = $("#viewerSub");
    this.actionsEl = $("#viewerActions");
    this.bannerEl = $("#viewerBanner");
    this.bodyEl = $("#viewerBody");
    this.footEl = $("#viewerFoot");
    this.fullscreenBtn = $("#viewerFullscreen");
    this.closeBtn = $("#viewerClose");
    this._token = 0;
    this._abort = null;

    this.fullscreenBtn.onclick = () =>
      setDialogFullscreen(this.dialog, this.fullscreenBtn, !this.dialog.classList.contains("fullscreen"));
    this.closeBtn.onclick = () => this.close();
    this.dialog.onclose = () => {
      this._token++;
      if (this._abort) {
        this._abort.abort();
        this._abort = null;
      }
      this.bannerEl.hidden = true;
      this.bannerEl.replaceChildren();
      this.bodyEl.replaceChildren();
    };
  }

  close() {
    this._token++;
    if (this._abort) {
      this._abort.abort();
      this._abort = null;
    }
    if (this.dialog.open) this.dialog.close();
  }

  static _flash(btn, label) {
    const prev = btn.textContent;
    btn.textContent = label;
    setTimeout(() => {
      btn.textContent = prev;
    }, 1400);
  }

  static _toolBtn(label, cls, onClick, iconName = null) {
    const btn = el("button", cls || "viewerBtn", label);
    btn.type = "button";
    if (iconName) btn.prepend(icon(iconName));
    btn.onclick = onClick;
    return btn;
  }

  static _downloadLink(id, label = "下载", revId = null, projectId = null) {
    const a = el("a", "viewerBtn", label);
    a.href = ApiClient.artifactUrl(id, "raw", { revId, download: true, projectId });
    a.download = "";
    a.prepend(icon("download"));
    return a;
  }

  static async _copy(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
      if (btn) FileViewerDialog._flash(btn, "已复制");
    } catch {
      if (btn) FileViewerDialog._flash(btn, "复制失败");
    }
  }

  _renderCode(text, wrapLines) {
    const pre = el("div", "codeView" + (wrapLines ? " wrap" : ""));
    const lines = text.split(/\r?\n/);
    const frag = document.createDocumentFragment();
    for (let i = 0; i < lines.length; i++) {
      const row = el("div", "codeLine");
      row.append(el("span", "lineNo", String(i + 1)), el("span", "lineText", lines[i] || " "));
      frag.append(row);
    }
    pre.append(frag);
    return pre;
  }

  _renderCsv(text, isTsv) {
    const rows = parseDelimited(text, isTsv ? "\t" : ",");
    if (!rows.length) return el("div", "viewerState", "空表格文件");
    const wrap = el("div", "csvWrap");
    const table = el("table", "csvTable");
    const thead = el("thead");
    const headRow = el("tr");
    const colCount = Math.max(...rows.map(r => r.length));
    for (let c = 0; c < colCount; c++) headRow.append(el("th", "", rows[0][c] ?? ""));
    thead.append(headRow);
    const tbody = el("tbody");
    for (let r = 1; r < rows.length; r++) {
      const tr = el("tr");
      for (let c = 0; c < colCount; c++) tr.append(el("td", "", rows[r][c] ?? ""));
      tbody.append(tr);
    }
    table.append(thead, tbody);
    wrap.append(table);
    return wrap;
  }

  _renderImage(meta, revId = null, projectId = null) {
    const rawUrl = ApiClient.artifactUrl(meta.id, "raw", { revId, projectId });
    const stageWrap = el("div", "imgStage checker");
    const img = el("img", "viewerImg");
    img.src = rawUrl;
    img.alt = meta.name || meta.location;
    img.draggable = false;
    stageWrap.append(img);

    let zoom = 1;
    let tx = 0;
    let ty = 0;
    let drag = null;
    let fitted = true;
    const zoomLabel = el("span", "imgZoomLabel", "适应");

    const applyTransform = () => {
      if (fitted) {
        img.classList.add("fit");
        img.style.transform = "";
        zoomLabel.textContent = "适应";
      } else {
        img.classList.remove("fit");
        img.style.transform = `translate(${tx}px, ${ty}px) scale(${zoom})`;
        zoomLabel.textContent = Math.round(zoom * 100) + "%";
      }
    };

    const setZoom = next => {
      fitted = false;
      zoom = Math.max(0.15, Math.min(8, next));
      applyTransform();
    };

    const fit = () => {
      fitted = true;
      zoom = 1;
      tx = 0;
      ty = 0;
      applyTransform();
    };

    stageWrap.addEventListener(
      "wheel",
      e => {
        e.preventDefault();
        if (fitted) {
          const rect = img.getBoundingClientRect();
          zoom = img.naturalWidth ? Math.max(0.2, rect.width / img.naturalWidth) : 1;
          tx = 0;
          ty = 0;
        }
        setZoom(zoom * Math.exp(-e.deltaY * 0.0015));
      },
      { passive: false }
    );

    stageWrap.onpointerdown = e => {
      if (e.button !== 0 || fitted || e.target.closest("button")) return;
      stageWrap.setPointerCapture(e.pointerId);
      drag = [e.clientX - tx, e.clientY - ty];
      stageWrap.classList.add("dragging");
    };
    stageWrap.onpointermove = e => {
      if (!drag) return;
      tx = e.clientX - drag[0];
      ty = e.clientY - drag[1];
      applyTransform();
    };
    stageWrap.onlostpointercapture = () => {
      drag = null;
      stageWrap.classList.remove("dragging");
    };

    const controls = el("div", "imgControls");
    const bgBtn = FileViewerDialog._toolBtn("浅色底", "viewerBtn", () => {
      const checker = stageWrap.classList.toggle("checker");
      bgBtn.textContent = checker ? "浅色底" : "网格底";
    });
    controls.append(
      FileViewerDialog._toolBtn("−", "viewerBtn iconOnly", () => setZoom(zoom / 1.25)),
      zoomLabel,
      FileViewerDialog._toolBtn("+", "viewerBtn iconOnly", () => setZoom(zoom * 1.25)),
      FileViewerDialog._toolBtn("100%", "viewerBtn", () => {
        tx = 0;
        ty = 0;
        setZoom(1);
      }),
      FileViewerDialog._toolBtn("适应", "viewerBtn", fit),
      bgBtn
    );
    stageWrap.append(controls);
    fit();

    img.onload = () => {
      const dims = img.naturalWidth && img.naturalHeight ? `${img.naturalWidth} × ${img.naturalHeight}` : "";
      this.footEl.textContent = [meta.location, dims, formatBytes(meta.size), meta.mime].filter(Boolean).join(" · ");
    };
    img.onerror = () => {
      stageWrap.replaceChildren(el("div", "viewerState", "图片加载失败，可尝试下载查看。"));
    };
    return stageWrap;
  }

  _renderFallback(title, desc, extraActions = []) {
    const box = el("div", "viewerState");
    box.append(el("strong", "", title));
    if (desc) box.append(el("p", "", desc));
    if (extraActions.length) {
      const row = el("div", "viewerStateActions");
      row.append(...extraActions);
      box.append(row);
    }
    return box;
  }

  async openArtifact(artifact, rev = null) {
    if (!artifact) return;
    const revId = rev?.id ?? null;
    const location = rev?.location || artifact.location;
    if (/^https?:\/\//i.test(location)) {
      window.open(location, "_blank", "noopener,noreferrer");
      return;
    }
    const token = ++this._token;
    if (this._abort) this._abort.abort();
    const controller = new AbortController();
    this._abort = controller;
    const projectId = this.store.projectId || this.store.task?.project?.id || null;
    setDialogFullscreen(this.dialog, this.fullscreenBtn, false);
    const baseName = artifact.title || location.split("/").pop() || location;
    const verSuffix = rev?.version ? `v${rev.version}` : "历史版本";
    this.titleEl.textContent = rev ? `${baseName}（${verSuffix}）` : baseName;
    this.badgeEl.textContent = "加载中";
    this.badgeEl.hidden = false;
    this.subEl.textContent = rev?.node_id ? `${location} · 同步于 ${rev.node_id}` : location;
    this.actionsEl.replaceChildren();
    this.bannerEl.hidden = true;
    this.bannerEl.replaceChildren();
    this.bodyEl.replaceChildren(el("div", "viewerState", "正在读取文件…"));
    this.footEl.textContent = artifact.id + " · " + location;
    if (!this.dialog.open) this.dialog.showModal();

    const copyPathBtn = FileViewerDialog._toolBtn(
      "复制路径",
      "viewerBtn",
      () => FileViewerDialog._copy(location, copyPathBtn),
      "copy"
    );
    this.actionsEl.append(copyPathBtn);

    let meta;
    try {
      meta = await this.api.fetchArtifactMeta(artifact.id, revId, { projectId, signal: controller.signal });
    } catch (err) {
      if (token !== this._token || err?.name === "AbortError") return;
      this.badgeEl.textContent = err.status === 404 ? "文件缺失" : "无法读取";
      const missingTitle = rev && err.status === 404 ? "历史版本原文件已缺失" : err.message || "无法读取文件";
      const missingDetail =
        rev && err.status === 404
          ? `${location} — 该路径文件已不存在或已被移动（Inkloop 仅记录路径，不保存文件副本）。`
          : location;
      this.bodyEl.replaceChildren(this._renderFallback(missingTitle, missingDetail));
      return;
    }
    if (token !== this._token) return;

    this.bannerEl.classList.remove("info");
    if (rev && (meta.content_status === "modified" || meta.content_changed)) {
      this.bannerEl.replaceChildren(
        icon("alert"),
        el("span", "", "原文件已修改：磁盘上该路径的内容与发布此版本时不一致，当前展示的是最新文件内容（Inkloop 仅记录路径，不保存副本）。")
      );
      this.bannerEl.hidden = false;
    } else if (rev && meta.content_status === "unverified") {
      this.bannerEl.classList.add("info");
      this.bannerEl.replaceChildren(
        icon("alert"),
        el("span", "", "无法核验此版本：该记录缺少发布时的内容摘要或校验失败，当前展示磁盘文件（Inkloop 仅记录路径，不保存副本）。")
      );
      this.bannerEl.hidden = false;
    }

    this.badgeEl.textContent = (rev ? `${verSuffix} · ` : "") + (KIND_LABELS[meta.kind] || "文件");
    this.footEl.textContent = [meta.id, meta.location, formatBytes(meta.size), meta.mime].filter(Boolean).join(" · ");
    this.actionsEl.append(FileViewerDialog._downloadLink(meta.id, "下载", revId, projectId));

    if (!meta.previewable) {
      this.bodyEl.replaceChildren(
        this._renderFallback(meta.reason || "暂不支持在线预览该类型文件", meta.location + " · " + formatBytes(meta.size), [
          FileViewerDialog._downloadLink(meta.id, "下载文件", revId, projectId),
        ])
      );
      return;
    }

    if (meta.kind === "image") {
      this.bodyEl.replaceChildren(this._renderImage(meta, revId, projectId));
      return;
    }

    if (meta.kind === "pdf") {
      const rawUrl = ApiClient.artifactUrl(meta.id, "raw", { revId, projectId });
      const openTab = el("a", "viewerBtn", "新标签打开");
      openTab.href = rawUrl;
      openTab.target = "_blank";
      openTab.rel = "noopener noreferrer";
      openTab.prepend(icon("external"));
      this.actionsEl.prepend(openTab);
      const frame = el("iframe", "viewerPdf");
      frame.src = rawUrl;
      frame.title = meta.name || meta.location;
      this.bodyEl.replaceChildren(frame);
      return;
    }

    let text;
    try {
      text = await this.api.fetchArtifactText(meta.id, revId, { projectId, signal: controller.signal });
    } catch (err) {
      if (token !== this._token || err?.name === "AbortError") return;
      this.bodyEl.replaceChildren(
        this._renderFallback(err.message || "读取失败", meta.location, [
          FileViewerDialog._downloadLink(meta.id, "下载文件", revId, projectId),
        ])
      );
      return;
    }
    if (token !== this._token) return;

    const copyContentBtn = FileViewerDialog._toolBtn(
      "复制内容",
      "viewerBtn",
      () => FileViewerDialog._copy(text, copyContentBtn),
      "copy"
    );
    this.actionsEl.prepend(copyContentBtn);

    if (meta.kind === "markdown") {
      let rawMode = false;
      const renderDoc = () => {
        if (rawMode) {
          this.bodyEl.replaceChildren(this._renderCode(text, true));
        } else {
          const wrap = el("div", "mdReader md");
          this.markdown.renderInto(wrap, text, {
            task: this.store.task,
            basePath: meta.location,
            onOpenArtifact: item => this.openArtifact(item),
          });
          this.bodyEl.replaceChildren(wrap);
        }
      };
      const toggleBtn = FileViewerDialog._toolBtn("源码", "viewerBtn", () => {
        rawMode = !rawMode;
        toggleBtn.textContent = rawMode ? "渲染" : "源码";
        renderDoc();
      });
      this.actionsEl.prepend(toggleBtn);
      renderDoc();
      return;
    }

    if (meta.kind === "csv") {
      const isTsv = meta.mime === "text/tab-separated-values" || meta.location.toLowerCase().endsWith(".tsv");
      let rawMode = false;
      const renderCsv = () => {
        this.bodyEl.replaceChildren(rawMode ? this._renderCode(text, false) : this._renderCsv(text, isTsv));
      };
      const toggleBtn = FileViewerDialog._toolBtn("原文", "viewerBtn", () => {
        rawMode = !rawMode;
        toggleBtn.textContent = rawMode ? "表格" : "原文";
        renderCsv();
      });
      this.actionsEl.prepend(toggleBtn);
      renderCsv();
      return;
    }

    let wrapLines = false;
    let formattedJson = null;
    let prettyMode = false;
    if (meta.mime === "application/json" || meta.location.toLowerCase().endsWith(".json")) {
      try {
        formattedJson = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        formattedJson = null;
      }
    }
    const renderText = () => {
      this.bodyEl.replaceChildren(this._renderCode(prettyMode && formattedJson ? formattedJson : text, wrapLines));
    };
    const wrapBtn = FileViewerDialog._toolBtn("自动换行", "viewerBtn", () => {
      wrapLines = !wrapLines;
      wrapBtn.classList.toggle("active", wrapLines);
      renderText();
    });
    this.actionsEl.prepend(wrapBtn);
    if (formattedJson) {
      const fmtBtn = FileViewerDialog._toolBtn("格式化 JSON", "viewerBtn", () => {
        prettyMode = !prettyMode;
        fmtBtn.textContent = prettyMode ? "查看原文" : "格式化 JSON";
        fmtBtn.classList.toggle("active", prettyMode);
        renderText();
      });
      this.actionsEl.prepend(fmtBtn);
    }
    renderText();
  }

  openMarkdownDocument({ title, subtitle = "", badge = "Markdown", markdown = "", onEdit = null }) {
    this._token++;
    setDialogFullscreen(this.dialog, this.fullscreenBtn, false);
    this.titleEl.textContent = title || "详情阅读";
    this.badgeEl.textContent = badge;
    this.badgeEl.hidden = !badge;
    this.subEl.textContent = subtitle;
    this.actionsEl.replaceChildren();
    this.bannerEl.hidden = true;
    this.bannerEl.replaceChildren();
    this.footEl.textContent = subtitle || title || "";

    let rawMode = false;
    const renderDoc = () => {
      if (rawMode) {
        this.bodyEl.replaceChildren(this._renderCode(markdown, true));
      } else {
        const wrap = el("div", "mdReader md");
        this.markdown.renderInto(wrap, markdown, {
          task: this.store.task,
          onOpenArtifact: item => this.openArtifact(item),
        });
        this.bodyEl.replaceChildren(wrap);
      }
    };
    const toggleBtn = FileViewerDialog._toolBtn("原文", "viewerBtn", () => {
      rawMode = !rawMode;
      toggleBtn.textContent = rawMode ? "渲染" : "原文";
      renderDoc();
    });
    const copyBtn = FileViewerDialog._toolBtn(
      "复制内容",
      "viewerBtn",
      () => FileViewerDialog._copy(markdown, copyBtn),
      "copy"
    );
    this.actionsEl.append(toggleBtn, copyBtn);
    if (onEdit) {
      this.actionsEl.append(
        FileViewerDialog._toolBtn(
          "编辑",
          "viewerBtn",
          () => {
            this.dialog.close();
            onEdit();
          },
          "edit"
        )
      );
    }
    renderDoc();
    if (!this.dialog.open) this.dialog.showModal();
  }
}

export class TextEditorDialog {
  constructor(store, markdown, onOpenArtifact) {
    this.store = store;
    this.markdown = markdown;
    this.onOpenArtifact = onOpenArtifact;
    this.dialog = $("#textEditorDialog");
    this.headingEl = $("#textEditorHeading");
    this.areaEl = $("#textEditorArea");
    this.previewEl = $("#textEditorPreview");
    this.editTab = $("#textEditorEditTab");
    this.previewTab = $("#textEditorPreviewTab");
    this.applyBtn = $("#textEditorApply");
    this.submitBtn = $("#textEditorSubmit");
    this.cancelBtn = $("#textEditorCancel");
    this.fullscreenBtn = $("#textEditorFullscreen");
    this._session = null;

    this._bindEvents();
  }

  _bindEvents() {
    this.areaEl.oninput = () => {
      this._syncSubmitButton();
    };
    this.areaEl.onkeydown = e => {
      if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        if (this._session?.onSubmit && !this.submitBtn.disabled) this.submitBtn.click();
        else this.applyBtn.click();
      }
    };
    this.editTab.onclick = () => this.setPreviewMode(false);
    this.previewTab.onclick = () => this.setPreviewMode(true);
    this.applyBtn.onclick = () => {
      const val = this.areaEl.value;
      const session = this._session;
      this.dialog.close();
      if (!session) return;
      if (!this._isTargetActive(session)) {
        if (session.onSuspend) session.onSuspend(val);
        return;
      }
      if (session.onApply) session.onApply(val);
    };
    this.submitBtn.onclick = () => {
      const val = this.areaEl.value;
      const session = this._session;
      if (!val.trim() || !session) return;
      if (!this._isTargetActive(session) || !this.store.isProjectReady(session.projectId)) {
        if (session.onSuspend) session.onSuspend(val);
        if (!this._isTargetActive(session)) this.dialog.close();
        return;
      }
      this.dialog.close();
      if (session.onSubmit) session.onSubmit(val);
    };
    this.cancelBtn.onclick = () => {
      const session = this._session;
      if (session && (!this._isTargetActive(session) || !this.store.isProjectReady(session.projectId))) {
        if (session.onSuspend) session.onSuspend(this.areaEl.value);
      }
      this.dialog.close();
    };
    this.dialog.oncancel = () => {
      const session = this._session;
      if (session && (!this._isTargetActive(session) || !this.store.isProjectReady(session.projectId))) {
        if (session.onSuspend) session.onSuspend(this.areaEl.value);
      }
    };
    this.fullscreenBtn.onclick = () =>
      setDialogFullscreen(this.dialog, this.fullscreenBtn, !this.dialog.classList.contains("fullscreen"));
    this.dialog.onclose = () => {
      this._session = null;
    };
  }

  _isTargetActive(session = this._session) {
    if (!session) return false;
    if (session.projectId && this.store.projectId !== session.projectId) return false;
    if (session.nodeId && this.store.selectedId !== session.nodeId) return false;
    return true;
  }

  _syncSubmitButton() {
    const session = this._session;
    const ready =
      Boolean(session?.onSubmit) &&
      Boolean(this.areaEl.value.trim()) &&
      !this.store.saving &&
      this._isTargetActive(session) &&
      this.store.isProjectReady(session.projectId);
    this.submitBtn.disabled = !ready;
  }

  suspendForProjectUnavailable() {
    if (!this.dialog.open || !this._session) return;
    if (this._session.onSuspend) this._session.onSuspend(this.areaEl.value);
    this.submitBtn.disabled = true;
  }

  syncProjectAvailability() {
    if (!this.dialog.open || !this._session) return;
    this._syncSubmitButton();
  }

  closeForProjectSwitch() {
    if (!this.dialog.open) return;
    if (this._session?.onSuspend) this._session.onSuspend(this.areaEl.value);
    this.dialog.close();
  }

  setPreviewMode(preview) {
    this.editTab.setAttribute("aria-pressed", String(!preview));
    this.previewTab.setAttribute("aria-pressed", String(preview));
    this.areaEl.hidden = preview;
    this.previewEl.hidden = !preview;
    if (preview) {
      if (this.areaEl.value.trim()) {
        this.markdown.renderInto(this.previewEl, this.areaEl.value, {
          task: this.store.task,
          onOpenArtifact: this.onOpenArtifact,
        });
      } else {
        this.previewEl.replaceChildren(el("p", "mdEmpty", "暂无内容可预览"));
      }
    } else {
      this.areaEl.focus();
    }
  }

  open({
    title,
    value = "",
    placeholder = "",
    maxLength = 8000,
    submitLabel = "",
    projectId = "",
    dbId = "",
    nodeId = "",
    commentId = "",
    onApply,
    onSubmit,
    onSuspend = null,
  }) {
    const ownerProjectId = projectId || this.store.loadedProjectId || this.store.projectId;
    const ownerDbId = dbId || this.store.loadedDbId || "";
    this._session = {
      projectId: ownerProjectId,
      dbId: ownerDbId,
      nodeId: nodeId || "",
      commentId: commentId || "",
      onApply,
      onSubmit,
      onSuspend,
    };
    setDialogFullscreen(this.dialog, this.fullscreenBtn, false);
    this.headingEl.textContent = title || "放大编辑";
    this.areaEl.value = value;
    this.areaEl.placeholder = placeholder;
    this.areaEl.maxLength = maxLength;
    this.submitBtn.hidden = !onSubmit;
    if (submitLabel) this.submitBtn.textContent = submitLabel;
    this._syncSubmitButton();
    this.setPreviewMode(false);
    this.dialog.showModal();
    this.areaEl.focus();
    this.areaEl.setSelectionRange(this.areaEl.value.length, this.areaEl.value.length);
  }

  isOpen() {
    return this.dialog.open;
  }
}
