import { Marked } from "../vendor/marked.esm.js";
import DOMPurify from "../vendor/purify.es.mjs";

const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"]);

export function isWebUrl(location) {
  return /^https?:\/\//i.test(location || "");
}

export function isImagePath(location) {
  if (!location || isWebUrl(location)) return false;
  const clean = location.split(/[?#]/, 1)[0].toLowerCase();
  const dot = clean.lastIndexOf(".");
  return dot >= 0 && IMAGE_EXTS.has(clean.slice(dot));
}

export function normalizeRelativePath(raw, basePath = "") {
  if (!raw || typeof raw !== "string") return null;
  let target = raw.trim();
  if (!target || target.startsWith("#") || /^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith("//")) {
    return null;
  }
  target = target.split(/[?#]/, 1)[0];
  try {
    target = decodeURIComponent(target);
  } catch {
    // Keep raw path if percent-decoding fails.
  }
  target = target.replace(/\\/g, "/");
  if (target.startsWith("/")) return null;
  const baseDir = basePath && !isWebUrl(basePath) ? basePath.replace(/\\/g, "/").split("/").slice(0, -1) : [];
  const stack = [...baseDir];
  for (const part of target.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (!stack.length) return null;
      stack.pop();
    } else {
      stack.push(part);
    }
  }
  return stack.length ? stack.join("/") : null;
}

export function collectImageArtifactMap(task) {
  const map = new Map();
  if (!task) return map;
  const addAll = list => {
    for (const item of list || []) {
      if (!isImagePath(item.location)) continue;
      const norm = normalizeRelativePath(item.location);
      if (norm && !map.has(norm)) map.set(norm, item);
    }
  };
  addAll(task.artifacts);
  for (const node of task.nodes || []) addAll(node.artifacts);
  return map;
}

export function isSafeHref(href) {
  if (!href || typeof href !== "string") return false;
  const trimmed = href.trim();
  if (trimmed.startsWith("#")) return true;
  return /^(https?:|mailto:)/i.test(trimmed);
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function createMarked(artifactMap, basePath) {
  const instance = new Marked({ gfm: true, breaks: true });
  instance.use({
    renderer: {
      image({ href, title, text }) {
        const alt = text || "";
        const norm = normalizeRelativePath(href, basePath);
        const matched = norm ? artifactMap.get(norm) : null;
        if (matched) {
          const titleAttr = title ? ` title="${escapeHtml(title)}"` : "";
          return `<span class="md-img-wrap"><img class="md-img" src="/api/artifacts/${encodeURIComponent(matched.id)}/raw" alt="${escapeHtml(alt)}" data-artifact-id="${escapeHtml(matched.id)}"${titleAttr}></span>`;
        }
        if (isWebUrl(href)) {
          const label = alt || href;
          return `<a class="md-img-fallback" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">[图片链接: ${escapeHtml(label)}]</a>`;
        }
        const label = alt || href || "图片";
        return `<span class="md-img-fallback" title="${escapeHtml(href || "")}">[未关联产物图片: ${escapeHtml(label)}]</span>`;
      },
      link({ href, title, tokens }) {
        const inner = this.parser.parseInline(tokens);
        if (!isSafeHref(href)) return inner;
        const external = isWebUrl(href);
        const attrs = [
          `href="${escapeHtml(href)}"`,
          title ? `title="${escapeHtml(title)}"` : "",
          external ? 'target="_blank" rel="noopener noreferrer"' : "",
        ].filter(Boolean);
        return `<a ${attrs.join(" ")}>${inner}</a>`;
      },
    },
  });
  return instance;
}

export function renderMarkdownToHtml(source, options = {}) {
  const { task = null, basePath = "" } = options;
  const artifactMap = collectImageArtifactMap(task);
  const parser = createMarked(artifactMap, basePath);
  const rawHtml = parser.parse(String(source || ""));
  return DOMPurify.sanitize(rawHtml, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: [
      "style",
      "iframe",
      "object",
      "embed",
      "form",
      "button",
      "textarea",
      "select",
      "script",
      "svg",
      "math",
      "video",
      "audio",
      "source",
    ],
    FORBID_ATTR: ["style", "srcset"],
    ADD_ATTR: ["target", "rel", "data-artifact-id"],
  });
}

export function renderMarkdownInto(container, source, options = {}) {
  const { task = null, basePath = "", onOpenArtifact = null } = options;
  const artifactMap = collectImageArtifactMap(task);
  const artifactById = new Map();
  for (const item of artifactMap.values()) artifactById.set(item.id, item);

  const parser = createMarked(artifactMap, basePath);
  const rawHtml = parser.parse(String(source || ""));
  const fragment = DOMPurify.sanitize(rawHtml, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: [
      "style",
      "iframe",
      "object",
      "embed",
      "form",
      "button",
      "textarea",
      "select",
      "script",
      "svg",
      "math",
      "video",
      "audio",
      "source",
    ],
    FORBID_ATTR: ["style", "srcset"],
    ADD_ATTR: ["target", "rel", "data-artifact-id"],
    RETURN_DOM_FRAGMENT: true,
  });

  // Harden any residual inputs (allow read-only GFM task checkboxes only).
  for (const input of [...fragment.querySelectorAll("input")]) {
    if (input.type !== "checkbox") {
      input.remove();
    } else {
      input.disabled = true;
    }
  }

  // Enforce safe link attributes after sanitization.
  for (const anchor of [...fragment.querySelectorAll("a")]) {
    const href = anchor.getAttribute("href") || "";
    if (!isSafeHref(href)) {
      const span = document.createElement("span");
      span.textContent = anchor.textContent;
      anchor.replaceWith(span);
    } else if (isWebUrl(href)) {
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    }
  }

  // Enforce attached-artifact-only images and attach preview clicks.
  for (const img of [...fragment.querySelectorAll("img")]) {
    const src = img.getAttribute("src") || "";
    const artId = img.getAttribute("data-artifact-id");
    if (!src.startsWith("/api/artifacts/") || !artId || !artifactById.has(artId)) {
      const fallback = document.createElement("span");
      fallback.className = "md-img-fallback";
      fallback.textContent = "[未关联产物图片: " + (img.getAttribute("alt") || src) + "]";
      img.replaceWith(fallback);
      continue;
    }
    const artifact = artifactById.get(artId);
    img.loading = "lazy";
    if (onOpenArtifact) {
      img.title = (img.title ? img.title + " · " : "") + "点击放大查看";
      img.onclick = () => onOpenArtifact(artifact);
    }
  }

  // Wrap tables for horizontal scroll in narrow containers.
  for (const table of [...fragment.querySelectorAll("table")]) {
    const wrap = document.createElement("div");
    wrap.className = "md-table-wrap";
    table.before(wrap);
    wrap.append(table);
  }

  // Enhance fenced code blocks with language badge and copy button.
  for (const pre of [...fragment.querySelectorAll("pre")]) {
    const code = pre.querySelector("code");
    const langMatch = code?.className.match(/\blanguage-([a-z0-9_+-]+)\b/i);
    const wrap = document.createElement("div");
    wrap.className = "md-code-wrap";
    const bar = document.createElement("div");
    bar.className = "md-code-bar";
    const lang = document.createElement("span");
    lang.className = "md-code-lang";
    lang.textContent = langMatch ? langMatch[1] : "code";
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "md-code-copy";
    copy.textContent = "复制";
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(code ? code.textContent : pre.textContent);
        copy.textContent = "已复制";
        setTimeout(() => {
          copy.textContent = "复制";
        }, 1400);
      } catch {
        copy.textContent = "复制失败";
      }
    };
    bar.append(lang, copy);
    pre.before(wrap);
    wrap.append(bar, pre);
  }

  container.replaceChildren(fragment);
}
