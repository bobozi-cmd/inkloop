"""Object-oriented local artifact inspection and safe read-only preview service."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from .domain import (
    Artifact,
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
    UnsupportedMediaError,
    ValidationError,
)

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


@dataclass(frozen=True)
class ArtifactMeta:
    id: str
    location: str
    name: str
    kind: str
    mime: Optional[str]
    size: Optional[int]
    mtime: Optional[str]
    limit: Optional[int]
    previewable: bool
    reason: Optional[str]
    content_changed: bool = False
    content_status: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "location": self.location,
            "name": self.name,
            "kind": self.kind,
            "mime": self.mime,
            "size": self.size,
            "mtime": self.mtime,
            "limit": self.limit,
            "previewable": self.previewable,
            "reason": self.reason,
            "content_changed": self.content_changed,
            "content_status": self.content_status,
        }


@dataclass(frozen=True)
class ArtifactContent:
    data: bytes
    content_type: str
    csp: str
    disposition: Optional[str] = None


class ArtifactFileService:
    """Safely inspects and reads project-local files registered as Inkloop artifacts."""

    def __init__(
        self,
        project_root,
        text_limit: int = TEXT_LIMIT,
        media_limit: int = MEDIA_LIMIT,
        download_limit: int = DOWNLOAD_LIMIT,
    ):
        self.project_root = Path(project_root).resolve()
        self.text_limit = text_limit
        self.media_limit = media_limit
        self.download_limit = download_limit

    @staticmethod
    def _format_limit(limit_bytes: int) -> str:
        return f"{limit_bytes // (1024 * 1024)} MB"

    @staticmethod
    def _is_utf8_sample(chunk: bytes) -> bool:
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

    @staticmethod
    def _attachment_header(filename: str) -> str:
        ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename).strip()
        if not ascii_name:
            ascii_name = "download"
        quoted = quote(filename, safe="")
        return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'

    def preview_limit_for(self, kind: str) -> int:
        if kind in ("markdown", "text", "csv"):
            return self.text_limit
        if kind in ("image", "pdf"):
            return self.media_limit
        return 0

    def resolve_path(self, artifact: Artifact) -> Path:
        if artifact.is_web_url:
            raise ValidationError("网络链接请直接跳转查看")
        location = artifact.location
        if any(ord(c) < 32 for c in location) or "\\" in location:
            raise ValidationError("无效的文件路径")
        rel = Path(location)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            raise ForbiddenError("文件路径超出项目目录范围")
        candidate = self.project_root / rel
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError as exc:
            raise NotFoundError("文件不存在或已移动") from exc
        except OSError as exc:
            raise ForbiddenError("无法读取该文件") from exc
        if not resolved.is_relative_to(self.project_root):
            raise ForbiddenError("文件路径超出项目目录范围")
        if not resolved.is_file():
            raise ForbiddenError("该路径不是可读取的文件")
        return resolved

    def detect_type(self, resolved: Path) -> tuple:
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
            return ("text", "application/json") if ext == ".json" else ("text", "text/plain")
        try:
            with resolved.open("rb") as handle:
                sample = handle.read(SNIFF_BYTES)
        except OSError as exc:
            raise ForbiddenError("无法读取该文件") from exc
        if self._is_utf8_sample(sample):
            return "text", "text/plain"
        return "binary", "application/octet-stream"

    @staticmethod
    def compute_sha256(resolved: Path) -> str:
        digest = hashlib.sha256()
        with resolved.open("rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def inspect(self, artifact: Artifact) -> ArtifactMeta:
        if artifact.is_web_url:
            return ArtifactMeta(
                id=artifact.id,
                location=artifact.location,
                name=artifact.location,
                kind="url",
                mime=None,
                size=None,
                mtime=None,
                limit=None,
                previewable=False,
                reason=None,
                content_changed=False,
            )
        resolved = self.resolve_path(artifact)
        stat = resolved.stat()
        size = stat.st_size
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        kind, mime = self.detect_type(resolved)
        limit = self.preview_limit_for(kind)
        if kind == "binary":
            previewable = False
            reason = "暂不支持在线预览该类型文件"
        elif size > limit:
            previewable = False
            reason = f"文件过大，超出在线预览上限（{self._format_limit(limit)}）"
        else:
            previewable = True
            reason = None
        content_changed = False
        content_status = None
        if artifact.expected_sha256 is not None:
            if not artifact.expected_sha256:
                content_status = "unverified"
            else:
                try:
                    actual = self.compute_sha256(resolved)
                except OSError:
                    content_status = "unverified"
                else:
                    if actual == artifact.expected_sha256:
                        content_status = "verified"
                    else:
                        content_status = "modified"
                        content_changed = True
        return ArtifactMeta(
            id=artifact.id,
            location=artifact.location,
            name=Path(artifact.location).name,
            kind=kind,
            mime=mime,
            size=size,
            mtime=mtime,
            limit=limit or None,
            previewable=previewable,
            reason=reason,
            content_changed=content_changed,
            content_status=content_status,
        )

    def read(self, artifact: Artifact, download: bool = False) -> ArtifactContent:
        resolved = self.resolve_path(artifact)
        size = resolved.stat().st_size
        kind, mime = self.detect_type(resolved)
        if download:
            if size > self.download_limit:
                raise PayloadTooLargeError(f"文件过大，超出下载上限（{self._format_limit(self.download_limit)}）")
            return ArtifactContent(
                data=resolved.read_bytes(),
                content_type="application/octet-stream",
                csp=STRICT_RAW_CSP,
                disposition=self._attachment_header(resolved.name),
            )
        if kind == "binary":
            raise UnsupportedMediaError("暂不支持在线预览该类型文件，请下载查看")
        limit = self.preview_limit_for(kind)
        if size > limit:
            raise PayloadTooLargeError(f"文件过大，超出在线预览上限（{self._format_limit(limit)}）")
        data = resolved.read_bytes()
        if kind in ("markdown", "text", "csv"):
            return ArtifactContent(data=data, content_type="text/plain; charset=utf-8", csp=STRICT_RAW_CSP)
        if kind == "pdf":
            return ArtifactContent(data=data, content_type="application/pdf", csp=PDF_RAW_CSP)
        return ArtifactContent(data=data, content_type=mime, csp=STRICT_RAW_CSP)
