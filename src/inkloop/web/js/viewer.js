import { fetchArtifactMeta, fetchArtifactText } from "./api.js";
import { renderMarkdownInto } from "./markdown.js";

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

export function initViewer(state) {
  const dialog = $("#viewerDialog");
  const titleEl = $("#viewerTitle");
  const badgeEl = $("#viewerBadge");
  const subEl = $("#viewerSub");
  const actionsEl = $("#viewerActions");
  const bodyEl = $("#viewerBody");
  const footEl = $("#viewerFoot");
  const fullscreenBtn = $("#viewerFullscreen");
  const closeBtn = $("#viewerClose");

  const editorDialog = $("#textEditorDialog");
  const editorHeading = $("#textEditorHeading");
  const editorArea = $("#textEditorArea");
  const editorPreview = $("#textEditorPreview");
  const editorEditTab = $("#textEditorEditTab");
  const editorPreviewTab = $("#textEditorPreviewTab");
  const editorApplyBtn = $("#textEditorApply");
  const editorSubmitBtn = $("#textEditorSubmit");
  const editorCancelBtn = $("#textEditorCancel");
  const editorFullscreenBtn = $("#textEditorFullscreen");
  let editorSession = null;
  let viewerToken = 0;

  function setFullscreen(targetDialog, btn, full) {
    targetDialog.classList.toggle("fullscreen", full);
    btn.title = full ? "还原窗口" : "全屏放大";
    btn.setAttribute("aria-label", full ? "还原窗口" : "全屏放大");
    btn.replaceChildren(icon(full ? "shrink" : "expand"));
  }

  function flashButton(btn, label) {
    const prev = btn.textContent;
    btn.textContent = label;
    setTimeout(() => {
      btn.textContent = prev;
    }, 1400);
  }

  function makeToolBtn(label, cls, onClick, iconName = null) {
    const btn = el("button", cls || "viewerBtn", label);
    btn.type = "button";
    if (iconName) btn.prepend(icon(iconName));
    btn.onclick = onClick;
    return btn;
  }

  function makeDownloadLink(id, label = "下载") {
    const a = el("a", "viewerBtn", label);
    a.href = "/api/artifacts/" + encodeURIComponent(id) + "/raw?download=1";
    a.download = "";
    a.prepend(icon("download"));
    return a;
  }

  async function copyText(text, btn, okText = "已复制") {
    try {
      await navigator.clipboard.writeText(text);
      if (btn) flashButton(btn, okText);
    } catch {
      if (btn) flashButton(btn, "复制失败");
    }
  }

  function renderCodeView(text, wrapLines) {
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

  function renderCsvTable(text, isTsv) {
    const rows = parseDelimited(text, isTsv ? "\t" : ",");
    if (!rows.length) return el("div", "viewerState", "空表格文件");
    const wrap = el("div", "csvWrap");
    const table = el("table", "csvTable");
    const thead = el("thead");
    const headRow = el("tr");
    const colCount = Math.max(...rows.map(r => r.length));
    for (let c = 0; c < colCount; c++) {
      headRow.append(el("th", "", rows[0][c] ?? ""));
    }
    thead.append(headRow);
    const tbody = el("tbody");
    for (let r = 1; r < rows.length; r++) {
      const tr = el("tr");
      for (let c = 0; c < colCount; c++) {
        tr.append(el("td", "", rows[r][c] ?? ""));
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    wrap.append(table);
    return wrap;
  }

  function renderImageStage(meta) {
    const rawUrl = "/api/artifacts/" + encodeURIComponent(meta.id) + "/raw";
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
      if (e.button !== 0 || fitted) return;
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
    controls.append(
      makeToolBtn("−", "viewerBtn iconOnly", () => setZoom(zoom / 1.25)),
      zoomLabel,
      makeToolBtn("+", "viewerBtn iconOnly", () => setZoom(zoom * 1.25)),
      makeToolBtn("100%", "viewerBtn", () => {
        tx = 0;
        ty = 0;
        setZoom(1);
      }),
      makeToolBtn("适应", "viewerBtn", fit)
    );
    const bgBtn = makeToolBtn("浅色底", "viewerBtn", () => {
      const checker = stageWrap.classList.toggle("checker");
      bgBtn.textContent = checker ? "浅色底" : "网格底";
    });
    controls.append(bgBtn);
    stageWrap.append(controls);
    fit();

    img.onload = () => {
      const dims = img.naturalWidth && img.naturalHeight ? `${img.naturalWidth} × ${img.naturalHeight}` : "";
      footEl.textContent = [meta.location, dims, formatBytes(meta.size), meta.mime].filter(Boolean).join(" · ");
    };
    img.onerror = () => {
      stageWrap.replaceChildren(el("div", "viewerState", "图片加载失败，可尝试下载查看。"));
    };
    return stageWrap;
  }

  function renderFallback(title, desc, extraActions = []) {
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

  async function openArtifact(artifact) {
    if (!artifact) return;
    if (/^https?:\/\//i.test(artifact.location)) {
      window.open(artifact.location, "_blank", "noopener,noreferrer");
      return;
    }
    const token = ++viewerToken;
    setFullscreen(dialog, fullscreenBtn, false);
    titleEl.textContent = artifact.location.split("/").pop() || artifact.location;
    badgeEl.textContent = "加载中";
    badgeEl.hidden = false;
    subEl.textContent = artifact.location;
    actionsEl.replaceChildren();
    bodyEl.replaceChildren(el("div", "viewerState", "正在读取文件…"));
    footEl.textContent = artifact.id + " · " + artifact.location;
    if (!dialog.open) dialog.showModal();

    const copyPathBtn = makeToolBtn("复制路径", "viewerBtn", () => copyText(artifact.location, copyPathBtn), "copy");
    actionsEl.append(copyPathBtn);

    let meta;
    try {
      meta = await fetchArtifactMeta(artifact.id);
    } catch (err) {
      if (token !== viewerToken) return;
      badgeEl.textContent = err.status === 404 ? "文件缺失" : "无法读取";
      bodyEl.replaceChildren(renderFallback(err.message || "无法读取文件", artifact.location));
      return;
    }
    if (token !== viewerToken) return;

    badgeEl.textContent = KIND_LABELS[meta.kind] || "文件";
    footEl.textContent = [meta.id, meta.location, formatBytes(meta.size), meta.mime].filter(Boolean).join(" · ");
    const downloadLink = makeDownloadLink(meta.id);
    actionsEl.append(downloadLink);

    if (!meta.previewable) {
      bodyEl.replaceChildren(
        renderFallback(meta.reason || "暂不支持在线预览该类型文件", meta.location + " · " + formatBytes(meta.size), [
          makeDownloadLink(meta.id, "下载文件"),
        ])
      );
      return;
    }

    if (meta.kind === "image") {
      bodyEl.replaceChildren(renderImageStage(meta));
      return;
    }

    if (meta.kind === "pdf") {
      const rawUrl = "/api/artifacts/" + encodeURIComponent(meta.id) + "/raw";
      const openTab = el("a", "viewerBtn", "新标签打开");
      openTab.href = rawUrl;
      openTab.target = "_blank";
      openTab.rel = "noopener noreferrer";
      openTab.prepend(icon("external"));
      actionsEl.prepend(openTab);
      const frame = el("iframe", "viewerPdf");
      frame.src = rawUrl;
      frame.title = meta.name || meta.location;
      bodyEl.replaceChildren(frame);
      return;
    }

    let text;
    try {
      text = await fetchArtifactText(meta.id);
    } catch (err) {
      if (token !== viewerToken) return;
      bodyEl.replaceChildren(renderFallback(err.message || "读取失败", meta.location, [makeDownloadLink(meta.id, "下载文件")]));
      return;
    }
    if (token !== viewerToken) return;

    const copyContentBtn = makeToolBtn("复制内容", "viewerBtn", () => copyText(text, copyContentBtn), "copy");
    actionsEl.prepend(copyContentBtn);

    if (meta.kind === "markdown") {
      let rawMode = false;
      const renderDoc = () => {
        if (rawMode) {
          bodyEl.replaceChildren(renderCodeView(text, true));
        } else {
          const wrap = el("div", "mdReader md");
          renderMarkdownInto(wrap, text, { task: state.task, basePath: meta.location, onOpenArtifact: openArtifact });
          bodyEl.replaceChildren(wrap);
        }
      };
      const toggleBtn = makeToolBtn("源码", "viewerBtn", () => {
        rawMode = !rawMode;
        toggleBtn.textContent = rawMode ? "渲染" : "源码";
        renderDoc();
      });
      actionsEl.prepend(toggleBtn);
      renderDoc();
      return;
    }

    if (meta.kind === "csv") {
      const isTsv = meta.mime === "text/tab-separated-values" || meta.location.toLowerCase().endsWith(".tsv");
      let rawMode = false;
      const renderCsv = () => {
        bodyEl.replaceChildren(rawMode ? renderCodeView(text, false) : renderCsvTable(text, isTsv));
      };
      const toggleBtn = makeToolBtn("原文", "viewerBtn", () => {
        rawMode = !rawMode;
        toggleBtn.textContent = rawMode ? "表格" : "原文";
        renderCsv();
      });
      actionsEl.prepend(toggleBtn);
      renderCsv();
      return;
    }

    // Generic text / code / JSON viewer.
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
      bodyEl.replaceChildren(renderCodeView(prettyMode && formattedJson ? formattedJson : text, wrapLines));
    };
    const wrapBtn = makeToolBtn("自动换行", "viewerBtn", () => {
      wrapLines = !wrapLines;
      wrapBtn.classList.toggle("active", wrapLines);
      renderText();
    });
    actionsEl.prepend(wrapBtn);
    if (formattedJson) {
      const fmtBtn = makeToolBtn("格式化 JSON", "viewerBtn", () => {
        prettyMode = !prettyMode;
        fmtBtn.textContent = prettyMode ? "查看原文" : "格式化 JSON";
        fmtBtn.classList.toggle("active", prettyMode);
        renderText();
      });
      actionsEl.prepend(fmtBtn);
    }
    renderText();
  }

  function openMarkdownDocument({ title, subtitle = "", badge = "Markdown", markdown = "", onEdit = null }) {
    viewerToken++;
    setFullscreen(dialog, fullscreenBtn, false);
    titleEl.textContent = title || "详情阅读";
    badgeEl.textContent = badge;
    badgeEl.hidden = !badge;
    subEl.textContent = subtitle;
    actionsEl.replaceChildren();
    footEl.textContent = subtitle || title || "";

    let rawMode = false;
    const renderDoc = () => {
      if (rawMode) {
        bodyEl.replaceChildren(renderCodeView(markdown, true));
      } else {
        const wrap = el("div", "mdReader md");
        renderMarkdownInto(wrap, markdown, { task: state.task, onOpenArtifact: openArtifact });
        bodyEl.replaceChildren(wrap);
      }
    };
    const toggleBtn = makeToolBtn("原文", "viewerBtn", () => {
      rawMode = !rawMode;
      toggleBtn.textContent = rawMode ? "渲染" : "原文";
      renderDoc();
    });
    const copyBtn = makeToolBtn("复制内容", "viewerBtn", () => copyText(markdown, copyBtn), "copy");
    actionsEl.append(toggleBtn, copyBtn);
    if (onEdit) {
      actionsEl.append(
        makeToolBtn(
          "编辑",
          "viewerBtn",
          () => {
            dialog.close();
            onEdit();
          },
          "edit"
        )
      );
    }
    renderDoc();
    if (!dialog.open) dialog.showModal();
  }

  function setEditorMode(preview) {
    editorEditTab.setAttribute("aria-pressed", String(!preview));
    editorPreviewTab.setAttribute("aria-pressed", String(preview));
    editorArea.hidden = preview;
    editorPreview.hidden = !preview;
    if (preview) {
      if (editorArea.value.trim()) {
        renderMarkdownInto(editorPreview, editorArea.value, { task: state.task, onOpenArtifact: openArtifact });
      } else {
        editorPreview.replaceChildren(el("p", "mdEmpty", "暂无内容可预览"));
      }
    } else {
      editorArea.focus();
    }
  }

  function openTextEditor({ title, value = "", placeholder = "", maxLength = 8000, submitLabel = "", onApply, onSubmit }) {
    editorSession = { onApply, onSubmit };
    setFullscreen(editorDialog, editorFullscreenBtn, false);
    editorHeading.textContent = title || "放大编辑";
    editorArea.value = value;
    editorArea.placeholder = placeholder;
    editorArea.maxLength = maxLength;
    editorSubmitBtn.hidden = !onSubmit;
    if (submitLabel) editorSubmitBtn.textContent = submitLabel;
    editorSubmitBtn.disabled = !value.trim();
    setEditorMode(false);
    editorDialog.showModal();
    editorArea.focus();
    editorArea.setSelectionRange(editorArea.value.length, editorArea.value.length);
  }

  editorArea.oninput = () => {
    editorSubmitBtn.disabled = !editorArea.value.trim();
  };
  editorArea.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      if (editorSession?.onSubmit && editorArea.value.trim()) editorSubmitBtn.click();
      else editorApplyBtn.click();
    }
  };
  editorEditTab.onclick = () => setEditorMode(false);
  editorPreviewTab.onclick = () => setEditorMode(true);
  editorApplyBtn.onclick = () => {
    const val = editorArea.value;
    const fn = editorSession?.onApply;
    editorDialog.close();
    if (fn) fn(val);
  };
  editorSubmitBtn.onclick = () => {
    const val = editorArea.value;
    if (!val.trim()) return;
    const fn = editorSession?.onSubmit;
    editorDialog.close();
    if (fn) fn(val);
  };
  editorCancelBtn.onclick = () => editorDialog.close();
  editorDialog.onclose = () => {
    editorSession = null;
  };

  fullscreenBtn.onclick = () => setFullscreen(dialog, fullscreenBtn, !dialog.classList.contains("fullscreen"));
  editorFullscreenBtn.onclick = () =>
    setFullscreen(editorDialog, editorFullscreenBtn, !editorDialog.classList.contains("fullscreen"));
  closeBtn.onclick = () => dialog.close();
  dialog.onclose = () => {
    viewerToken++;
    bodyEl.replaceChildren();
  };

  return {
    openArtifact,
    openMarkdownDocument,
    openTextEditor,
    isEditorOpen: () => editorDialog.open,
  };
}
