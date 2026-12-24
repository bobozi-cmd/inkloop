"""Safe local artifact inspection and read-only preview helpers."""
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

TEXT_LIMIT = 2 * 1024 * 1024
MEDIA_LIMIT = 20 * 1024 * 1024
DOWNLOAD_LIMIT = 50 * 1024 * 1024
SNIFF_BYTES = 8192

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
}
MARKDOWN_EXTS = {".md", ".markdown"}
CSV_EXTS = {".csv", ".tsv"}
PDF_EXTS = {".pdf"}
TEXT_EXTS = {
    ".txt", ".log", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".env", ".xml", ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".ts",
    ".tsx", ".jsx", ".py", ".sh", ".bash", ".zsh", ".sql", ".go", ".rs",
    ".java", ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".hpp", ".rb",
    ".php", ".diff", ".patch", ".gitignore", ".editorconfig",
}
TEXT_NAMES = {"makefile", "dockerfile", "license", "readme", "changelog", ".gitignore", ".editorconfig"}

STRICT_RAW_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
PDF_RAW_CSP = "default-src 'none'; frame-ancestors 'self'; object-src 'self'"


class FilePreviewError(ValueError):
    """Structured error carrying an HTTP status code for artifact preview routes."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def is_web_url(location):
    return urlsplit(location).scheme in ("http", "https")


def _format_limit(limit_bytes):
    mb = limit_bytes // (1024 * 1024)
    return f"{mb} MB"


def _is_utf8_sample(chunk):
    if b"\x00" in chunk:
        return False
    for trim in range(4):
        part = chunk[: len(chunk) - trim] if trim else chunk
        try:
            part.decode("utf-8")
            return True
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data":
                return False
    return False


def resolve_artifact_path(project_root, location):
    if is_web_url(location):
        raise FilePreviewError("网络链接请直接跳转查看", 400)
    if any(ord(c) < 32 for c in location) or "\\" in location:
        raise FilePreviewError("无效的文件路径", 400)
    rel = Path(location)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts:
        raise FilePreviewError("文件路径超出项目目录范围", 403)
    root = Path(project_root).resolve()
    candidate = root / rel
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FilePreviewError("文件不存在或已移动", 404) from exc
    except OSError as exc:
        raise FilePreviewError("无法读取该文件", 403) from exc
    if not resolved.is_relative_to(root):
        raise FilePreviewError("文件路径超出项目目录范围", 403)
    if not resolved.is_file():
        raise FilePreviewError("该路径不是可读取的文件", 403)
    return resolved


def detect_kind_and_mime(resolved):
    ext = resolved.suffix.lower()
    name = resolved.name.lower()
    if ext in IMAGE_MIMES:
        return "image", IMAGE_MIMES[ext]
    if ext in MARKDOWN_EXTS:
        return "markdown", "text/markdown"
    if ext in CSV_EXTS:
        return "csv", "text/tab-separated-values" if ext == ".tsv" else "text/csv"
    if ext in PDF_EXTS:
        return "pdf", "application/pdf"
    if ext in TEXT_EXTS or name in TEXT_NAMES:
        if ext == ".json":
            return "text", "application/json"
        return "text", "text/plain"
    try:
        with resolved.open("rb") as handle:
            sample = handle.read(SNIFF_BYTES)
    except OSError as exc:
        raise FilePreviewError("无法读取该文件", 403) from exc
    if _is_utf8_sample(sample):
        return "text", "text/plain"
    return "binary", "application/octet-stream"


def preview_limit_for(kind):
    if kind in ("markdown", "text", "csv"):
        return TEXT_LIMIT
    if kind in ("image", "pdf"):
        return MEDIA_LIMIT
    return 0


def content_disposition_attachment(filename):
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename).strip()
    if not ascii_name:
        ascii_name = "download"
    quoted = quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'


def inspect_artifact(project_root, artifact):
    location = artifact["location"]
    base = {
        "id": artifact["id"],
        "location": location,
        "name": Path(location).name if not is_web_url(location) else location,
    }
    if is_web_url(location):
        return {
            **base,
            "kind": "url",
            "mime": None,
            "size": None,
            "mtime": None,
            "limit": None,
            "previewable": False,
            "reason": None,
        }
    resolved = resolve_artifact_path(project_root, location)
    stat = resolved.stat()
    size = stat.st_size
    mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
    kind, mime = detect_kind_and_mime(resolved)
    limit = preview_limit_for(kind)
    if kind == "binary":
        previewable = False
        reason = "暂不支持在线预览该类型文件"
    elif size > limit:
        previewable = False
        reason = f"文件过大，超出在线预览上限（{_format_limit(limit)}）"
    else:
        previewable = True
        reason = None
    return {
        **base,
        "kind": kind,
        "mime": mime,
        "size": size,
        "mtime": mtime,
        "limit": limit or None,
        "previewable": previewable,
        "reason": reason,
    }


def read_artifact_content(project_root, artifact, download=False):
    resolved = resolve_artifact_path(project_root, artifact["location"])
    stat = resolved.stat()
    size = stat.st_size
    kind, mime = detect_kind_and_mime(resolved)
    if download:
        if size > DOWNLOAD_LIMIT:
            raise FilePreviewError(f"文件过大，超出下载上限（{_format_limit(DOWNLOAD_LIMIT)}）", 413)
        data = resolved.read_bytes()
        return data, "application/octet-stream", STRICT_RAW_CSP, content_disposition_attachment(resolved.name)
    if kind == "binary":
        raise FilePreviewError("暂不支持在线预览该类型文件，请下载查看", 415)
    limit = preview_limit_for(kind)
    if size > limit:
        raise FilePreviewError(f"文件过大，超出在线预览上限（{_format_limit(limit)}）", 413)
    data = resolved.read_bytes()
    if kind in ("markdown", "text", "csv"):
        # Serve textual files as text/plain to prevent same-origin HTML/script interpretation.
        return data, "text/plain; charset=utf-8", STRICT_RAW_CSP, None
    if kind == "pdf":
        return data, "application/pdf", PDF_RAW_CSP, None
    return data, mime, STRICT_RAW_CSP, None
