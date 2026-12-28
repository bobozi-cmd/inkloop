"""Standalone installer, PATH manager, and uninstaller for Inkloop."""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import stat
import sys
import tempfile
from typing import List, Optional, Sequence, Tuple

from .domain import ForbiddenError, ValidationError
from .server import ASSETS
from .skill_docs import SKILL_MARKER, SkillActionResult, SkillInstaller, default_cli_command, format_cli_command

__all__ = [
    "DEFAULT_BIN_REL",
    "DEFAULT_INSTALL_REL",
    "InstallResult",
    "LAUNCHER_MARKER",
    "MANIFEST_NAME",
    "PATH_BLOCK_END",
    "PATH_BLOCK_START",
    "StandaloneInstaller",
    "UninstallResult",
    "default_bin_dir",
    "default_install_home",
    "find_installed_manifest",
]

LAUNCHER_MARKER = "# inkloop:managed-launcher"
PATH_BLOCK_START = "# >>> inkloop >>>"
PATH_BLOCK_END = "# <<< inkloop <<<"
MANIFEST_NAME = "install-manifest.json"
DEFAULT_INSTALL_REL = Path(".local") / "share" / "inkloop"
DEFAULT_BIN_REL = Path(".local") / "bin"
INSTALL_HOME_ENV = "INKLOOP_HOME"
BIN_DIR_ENV = "INKLOOP_BIN_DIR"
SYSTEM_BIN_DIRS = ("/usr/local/bin", "/usr/bin", "/bin")

REQUIRED_CORE_FILES = (
    "__init__.py",
    "__main__.py",
    "cli.py",
    "db.py",
    "domain.py",
    "files.py",
    "installer.py",
    "models.py",
    "projects.py",
    "server.py",
    "skill_docs.py",
)

IGNORED_COPY_NAMES = {"__pycache__", ".DS_Store"}


def _package_version() -> str:
    from . import __version__

    return __version__


def default_install_home(home_dir: Optional[Path] = None) -> Path:
    if home_dir is None:
        env_val = os.environ.get(INSTALL_HOME_ENV, "").strip()
        if env_val:
            return Path(env_val).expanduser()
        base = Path.home().expanduser().resolve()
    else:
        base = Path(home_dir).expanduser().resolve()
    return base / DEFAULT_INSTALL_REL


def default_bin_dir(home_dir: Optional[Path] = None) -> Path:
    if home_dir is None:
        env_val = os.environ.get(BIN_DIR_ENV, "").strip()
        if env_val:
            return Path(env_val).expanduser()
        base = Path.home().expanduser().resolve()
    else:
        base = Path(home_dir).expanduser().resolve()
    return base / DEFAULT_BIN_REL


def find_installed_manifest(install_home: Optional[Path] = None, home_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate the standalone install manifest for the current installation if present."""
    candidates: List[Path] = []
    if install_home is not None:
        candidates.append(Path(install_home).expanduser() / MANIFEST_NAME)
    else:
        # Check whether the currently executing inkloop package lives inside `<home>/app/inkloop`.
        pkg_parent = Path(__file__).resolve().parent.parent
        if pkg_parent.name == "app":
            candidates.append(pkg_parent.parent / MANIFEST_NAME)
        candidates.append(default_install_home(home_dir=home_dir) / MANIFEST_NAME)

    for candidate in candidates:
        if not candidate.is_symlink() and candidate.is_file():
            return candidate
    return None


def _is_path_on_env(bin_dir: Path, path_env: Optional[str] = None) -> bool:
    raw = os.environ.get("PATH", "") if path_env is None else path_env
    target = str(bin_dir.resolve()) if bin_dir.exists() else os.path.normpath(str(bin_dir))
    for part in raw.split(os.pathsep):
        if not part:
            continue
        expanded = os.path.expanduser(part)
        candidate = str(Path(expanded).resolve()) if Path(expanded).exists() else os.path.normpath(expanded)
        if candidate == target:
            return True
    return False


def _validate_single_line_path(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label}不能为空")
    cleaned = value.strip()
    if len(cleaned) > 1024 or any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError(f"{label}必须是 1024 字以内的单行路径")
    return cleaned


def _normalize_target_path(path: Path) -> Path:
    """Resolve existing parent directories without following a symlink at the leaf itself."""
    expanded = Path(os.path.abspath(str(path.expanduser())))
    if expanded.parent.exists():
        return expanded.parent.resolve() / expanded.name
    return expanded


def _check_safe_dir_target(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ForbiddenError(f"{label}是软链接，已拒绝修改：{path}")
    if path.exists() and not path.is_dir():
        raise ValidationError(f"{label}不是目录：{path}")


def _check_safe_file_target(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ForbiddenError(f"{label}是软链接，已拒绝修改：{path}")
    if path.exists() and not path.is_file():
        raise ValidationError(f"{label}不是普通文件：{path}")


def _atomic_write_text(path: Path, content: str, mode: Optional[int] = None) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _validate_source_package(pkg_dir: Path) -> Path:
    resolved = Path(pkg_dir).expanduser().resolve()
    if not resolved.is_dir():
        raise ValidationError(f"源码包目录不存在：{resolved}")
    missing = []
    for rel in REQUIRED_CORE_FILES:
        if not (resolved / rel).is_file():
            missing.append(rel)
    web_dir = resolved / "web"
    for rel_asset, _ in ASSETS.values():
        if not (web_dir / rel_asset).is_file():
            missing.append(f"web/{rel_asset}")
    if missing:
        preview = ", ".join(missing[:6])
        raise ValidationError(f"Inkloop 安装源不完整，缺少必要文件：{preview}")
    return resolved


def _copy_package_tree(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in sorted(src_dir.iterdir()):
        if item.name in IGNORED_COPY_NAMES or item.name.endswith((".pyc", ".pyo")):
            continue
        if item.is_symlink():
            raise ForbiddenError(f"安装源包含软链接，已拒绝复制：{item}")
        target = dst_dir / item.name
        if item.is_dir():
            _copy_package_tree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _render_launcher_py() -> str:
    return (
        "#!/usr/bin/env python3\n"
        '"""Standalone launcher entrypoint for installed Inkloop CLI."""\n'
        "import os\n"
        "from pathlib import Path\n"
        "import sys\n"
        "\n"
        "APP_DIR = Path(__file__).resolve().parent\n"
        "if str(APP_DIR) not in sys.path:\n"
        "    sys.path.insert(0, str(APP_DIR))\n"
        "\n"
        '_managed_bin = os.environ.pop("INKLOOP_MANAGED_BIN", None)\n'
        "if _managed_bin:\n"
        "    from inkloop.skill_docs import set_runtime_cli_path\n"
        "\n"
        "    set_runtime_cli_path(_managed_bin)\n"
        "\n"
        "from inkloop.cli import main\n"
        "\n"
        'if __name__ == "__main__":\n'
        "    main()\n"
    )


def _render_bin_wrapper(bin_path: Path, launcher_py: Path, python_exe: str) -> str:
    q_py = shlex.quote(python_exe)
    q_bin = shlex.quote(str(bin_path))
    q_entry = shlex.quote(str(launcher_py))
    return (
        "#!/bin/sh\n"
        f"{LAUNCHER_MARKER}\n"
        "set -eu\n"
        'PY="${INKLOOP_PYTHON:-}"\n'
        'if [ -z "$PY" ]; then\n'
        f"  if [ -x {q_py} ]; then\n"
        f"    PY={q_py}\n"
        "  elif command -v python3 >/dev/null 2>&1; then\n"
        '    PY="python3"\n'
        "  else\n"
        '    echo "inkloop: 未找到可用的 Python 3.9+，请安装 python3 或设置 INKLOOP_PYTHON" >&2\n'
        "    exit 1\n"
        "  fi\n"
        "fi\n"
        f'INKLOOP_MANAGED_BIN={q_bin} exec "$PY" {q_entry} "$@"\n'
    )


def _render_path_block(bin_dir: Path, home_dir: Path, kind: str) -> str:
    default_local_bin = (home_dir / DEFAULT_BIN_REL).resolve()
    resolved_bin = bin_dir.resolve() if bin_dir.exists() else Path(os.path.normpath(str(bin_dir)))
    if kind == "fish":
        target = "$HOME/.local/bin" if resolved_bin == default_local_bin else shlex.quote(str(resolved_bin))
        return "\n".join(
            [
                PATH_BLOCK_START,
                f"fish_add_path --prepend {target}",
                PATH_BLOCK_END,
            ]
        )
    if resolved_bin == default_local_bin:
        return "\n".join(
            [
                PATH_BLOCK_START,
                'case ":$PATH:" in',
                '  *:"$HOME/.local/bin":*) ;;',
                '  *) export PATH="$HOME/.local/bin:$PATH" ;;',
                "esac",
                PATH_BLOCK_END,
            ]
        )
    quoted = shlex.quote(str(resolved_bin))
    return "\n".join(
        [
            PATH_BLOCK_START,
            'case ":$PATH:" in',
            f"  *:{quoted}:*) ;;",
            f'  *) export PATH={quoted}:"$PATH" ;;',
            "esac",
            PATH_BLOCK_END,
        ]
    )


def _detect_shell_targets(
    home_dir: Path,
    shell_path: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> List[Tuple[Path, str]]:
    shell_val = os.environ.get("SHELL", "") if shell_path is None else shell_path
    plat = sys.platform if platform_name is None else platform_name
    shell_name = Path(shell_val).name if shell_val else ""

    targets: List[Tuple[Path, str]] = []
    seen = set()

    def add(path: Path, kind: str) -> None:
        key = str(path)
        if key not in seen:
            seen.add(key)
            targets.append((path, kind))

    if shell_name == "zsh" or (home_dir / ".zshrc").exists():
        add(home_dir / ".zshrc", "posix")

    if shell_name == "bash" or (home_dir / ".bashrc").exists() or (home_dir / ".bash_profile").exists():
        if plat == "darwin":
            add(home_dir / ".bash_profile", "posix")
            if (home_dir / ".bashrc").exists():
                add(home_dir / ".bashrc", "posix")
        else:
            add(home_dir / ".bashrc", "posix")
            if (home_dir / ".profile").exists():
                add(home_dir / ".profile", "posix")

    if shell_name == "fish" or (home_dir / ".config" / "fish").is_dir():
        add(home_dir / ".config" / "fish" / "conf.d" / "inkloop.fish", "fish")

    if not targets:
        add(home_dir / ".profile", "posix")
    return targets


def _upsert_managed_block(existing: str, block: str) -> str:
    start_idx = existing.find(PATH_BLOCK_START)
    end_idx = existing.find(PATH_BLOCK_END, start_idx) if start_idx != -1 else -1
    if start_idx != -1 and end_idx != -1:
        end_line_end = end_idx + len(PATH_BLOCK_END)
        replaced = existing[:start_idx] + block + existing[end_line_end:]
        return replaced if replaced.endswith("\n") else replaced + "\n"
    if not existing:
        return block + "\n"
    sep = "" if existing.endswith("\n") else "\n"
    return f"{existing}{sep}\n{block}\n"


def _strip_managed_block(existing: str) -> Tuple[str, bool]:
    start_idx = existing.find(PATH_BLOCK_START)
    if start_idx == -1:
        return existing, False
    end_idx = existing.find(PATH_BLOCK_END, start_idx)
    if end_idx == -1:
        return existing, False
    end_after = end_idx + len(PATH_BLOCK_END)
    if end_after < len(existing) and existing[end_after] == "\n":
        end_after += 1
    before = existing[:start_idx]
    after = existing[end_after:]
    if before.endswith("\n\n") and (not after or after.startswith("\n")):
        before = before[:-1]
    combined = before + after
    if combined and not combined.endswith("\n"):
        combined += "\n"
    return combined, True


@dataclass(frozen=True)
class InstallResult:
    version: str
    install_home: str
    app_dir: str
    bin_path: str
    python: str
    bin_on_path: bool
    shell_files: List[str] = field(default_factory=list)
    skipped_shell_files: List[str] = field(default_factory=list)
    skills: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": "installed",
            "version": self.version,
            "install_home": self.install_home,
            "app_dir": self.app_dir,
            "bin_path": self.bin_path,
            "python": self.python,
            "bin_on_path": self.bin_on_path,
            "shell_files": list(self.shell_files),
            "skipped_shell_files": list(self.skipped_shell_files),
            "skills": list(self.skills),
        }

    def format_summary(self) -> str:
        lines = [
            f"已安装 Inkloop {self.version}",
            f"- CLI：{self.bin_path}",
            f"- 运行文件与 Web 资源：{self.app_dir}",
        ]
        if self.skills:
            status_labels = {"created": "已安装", "updated": "已更新", "unchanged": "已是最新"}
            for item in self.skills:
                label = status_labels.get(item.get("status", ""), item.get("status", ""))
                lines.append(f"- 用户级 Skill：{item['path']}（{label}）")
        else:
            lines.append("- 用户级 Skill：已跳过（可随时运行 `inkloop skill install` 安装）")

        if self.shell_files:
            rc_list = "、".join(self.shell_files)
            if self.bin_on_path:
                lines.append(f"- PATH 配置：已同步 {rc_list}（当前终端已可直接运行 `inkloop`）")
            else:
                bin_parent = str(Path(self.bin_path).parent)
                lines.append(
                    f"- PATH 配置：已更新 {rc_list}（新开终端生效；当前终端可先运行 `export PATH={shlex.quote(bin_parent)}:\"$PATH\"`）"
                )
        elif self.bin_on_path:
            lines.append("- PATH 配置：当前终端已包含安装目录，可直接运行 `inkloop`")
        else:
            bin_parent = str(Path(self.bin_path).parent)
            lines.append(
                f"- PATH 配置：未修改 shell 配置；请将 `export PATH={shlex.quote(bin_parent)}:\"$PATH\"` 加入你的 shell 配置"
            )

        if self.skipped_shell_files:
            lines.append(f"- 提示：已跳过软链接配置（{'、'.join(self.skipped_shell_files)}），请按需手动配置 PATH")

        lines.append("")
        lines.append('下一步：进入任意项目目录，按需运行 `inkloop init "任务名称"`、`inkloop show` 或 `inkloop serve`。')
        return "\n".join(lines)


@dataclass(frozen=True)
class UninstallResult:
    status: str
    install_home: str
    bin_path: Optional[str] = None
    removed_bin: bool = False
    removed_app: bool = False
    cleaned_shell_files: List[str] = field(default_factory=list)
    skills: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "install_home": self.install_home,
            "bin_path": self.bin_path,
            "removed_bin": self.removed_bin,
            "removed_app": self.removed_app,
            "cleaned_shell_files": list(self.cleaned_shell_files),
            "skills": list(self.skills),
            "warnings": list(self.warnings),
        }

    def format_summary(self) -> str:
        if self.status == "not_installed":
            return f"未检测到独立安装的 Inkloop（{self.install_home}）。"
        lines = ["已卸载 Inkloop 独立安装："]
        if self.removed_bin and self.bin_path:
            lines.append(f"- 已移除 CLI：{self.bin_path}")
        if self.removed_app:
            lines.append(f"- 已移除运行文件：{self.install_home}")
        if self.cleaned_shell_files:
            lines.append(f"- 已清理 PATH 配置：{'、'.join(self.cleaned_shell_files)}")
        for item in self.skills:
            if item.get("status") == "removed":
                lines.append(f"- 已卸载 Skill：{item['path']}")
        for warn in self.warnings:
            lines.append(f"- 注意：{warn}")
        lines.append("- 已保留各项目的 `.inkloop/task.db` 与用户级项目登记册 `~/.inkloop/projects.json`。")
        return "\n".join(lines)


class StandaloneInstaller:
    """Installs, inspects, and cleanly uninstalls standalone Inkloop CLI + Web assets + Skill."""

    def __init__(
        self,
        home_dir: Optional[Path] = None,
        shell_path: Optional[str] = None,
        platform_name: Optional[str] = None,
    ):
        self.home_dir = (Path.home() if home_dir is None else Path(home_dir)).expanduser().resolve()
        self.shell_path = shell_path
        self.platform_name = platform_name

    def resolve_install_home(self, custom_home: Optional[Path] = None) -> Path:
        if custom_home is not None:
            return _normalize_target_path(Path(custom_home))
        return _normalize_target_path(default_install_home(home_dir=self.home_dir))

    def resolve_bin_dir(self, custom_bin_dir: Optional[Path] = None) -> Path:
        if custom_bin_dir is not None:
            return _normalize_target_path(Path(custom_bin_dir))
        return _normalize_target_path(default_bin_dir(home_dir=self.home_dir))

    @staticmethod
    def _ensure_managed_bin_target(bin_path: Path) -> None:
        _check_safe_file_target(bin_path, "CLI 启动器")
        if bin_path.exists():
            existing = bin_path.read_text(encoding="utf-8", errors="replace")
            if LAUNCHER_MARKER not in existing:
                raise ValidationError(
                    f"{bin_path} 已存在且不是由 Inkloop 托管的启动器，已拒绝覆盖；请先手动检查或通过 --bin-dir 指定其他目录"
                )

    @staticmethod
    def _preflight_skills(
        skill_installer: SkillInstaller,
        skill_dirs: Sequence[Optional[Path]],
        effective_cmd: str,
    ) -> None:
        format_cli_command(effective_cmd)
        for custom_dir in skill_dirs:
            skills_root = skill_installer.resolve_root(custom_dir=custom_dir)
            _, skill_file = skill_installer._safe_skill_paths(skills_root)
            if skill_file.exists():
                existing = skill_file.read_text(encoding="utf-8")
                if SKILL_MARKER not in existing:
                    raise ValidationError(
                        f"{skill_file} 已存在且不是由 Inkloop 托管的 Skill，已拒绝覆盖；请先手动检查、移除或传 --skip-skill"
                    )

    def _update_shell_path(self, bin_dir: Path) -> Tuple[List[str], List[str]]:
        if str(bin_dir) in SYSTEM_BIN_DIRS:
            return [], []
        updated: List[str] = []
        skipped: List[str] = []
        for rc_path, kind in _detect_shell_targets(
            self.home_dir, shell_path=self.shell_path, platform_name=self.platform_name
        ):
            parent = rc_path.parent
            if parent.is_symlink() or rc_path.is_symlink():
                skipped.append(str(rc_path))
                continue
            if rc_path.exists() and not rc_path.is_file():
                skipped.append(str(rc_path))
                continue
            existing = rc_path.read_text(encoding="utf-8") if rc_path.exists() else ""
            block = _render_path_block(bin_dir, self.home_dir, kind)
            new_content = _upsert_managed_block(existing, block)
            mode = stat.S_IMODE(rc_path.stat().st_mode) if rc_path.exists() else None
            if new_content != existing or not rc_path.exists():
                _atomic_write_text(rc_path, new_content, mode=mode)
            updated.append(str(rc_path))
        return updated, skipped

    def _clean_shell_files(self, shell_files: Sequence[str]) -> Tuple[List[str], List[str]]:
        cleaned: List[str] = []
        warnings: List[str] = []
        for raw_path in shell_files:
            rc_path = Path(raw_path)
            if rc_path.is_symlink():
                warnings.append(f"已跳过软链接配置：{rc_path}")
                continue
            if not rc_path.exists() or not rc_path.is_file():
                continue
            existing = rc_path.read_text(encoding="utf-8")
            updated, changed = _strip_managed_block(existing)
            if not changed:
                continue
            if rc_path.name == "inkloop.fish" and not updated.strip():
                rc_path.unlink()
            else:
                mode = stat.S_IMODE(rc_path.stat().st_mode)
                _atomic_write_text(rc_path, updated, mode=mode)
            cleaned.append(str(rc_path))
        return cleaned, warnings

    def install(
        self,
        source_pkg_dir: Optional[Path] = None,
        *,
        install_home: Optional[Path] = None,
        bin_dir: Optional[Path] = None,
        python_exe: Optional[str] = None,
        install_skill: bool = True,
        skill_dirs: Optional[Sequence[Optional[Path]]] = None,
        skill_cmd: Optional[str] = None,
        update_path: bool = True,
        source_ref: str = "",
        path_env: Optional[str] = None,
    ) -> InstallResult:
        src_pkg = _validate_source_package(
            Path(__file__).resolve().parent if source_pkg_dir is None else Path(source_pkg_dir)
        )
        py_exec = _validate_single_line_path(python_exe or sys.executable, "Python 解释器路径")

        resolved_home = self.resolve_install_home(install_home)
        resolved_bin_dir = self.resolve_bin_dir(bin_dir)
        app_dir = resolved_home / "app"
        manifest_path = resolved_home / MANIFEST_NAME
        bin_path = resolved_bin_dir / "inkloop"

        _check_safe_dir_target(resolved_home, "安装目录")
        _check_safe_dir_target(app_dir, "应用目录")
        _check_safe_file_target(manifest_path, "安装清单")
        _check_safe_dir_target(resolved_bin_dir, "可执行文件目录")
        self._ensure_managed_bin_target(bin_path)
        prev_manifest = self._read_manifest(manifest_path) if manifest_path.exists() else {}

        skill_installer = SkillInstaller(home_dir=self.home_dir)
        target_skill_dirs: List[Optional[Path]] = []
        effective_cmd = str(bin_path) if skill_cmd is None else skill_cmd
        if install_skill:
            raw_dirs = list(skill_dirs) if skill_dirs else [None]
            target_skill_dirs = [Path(d).expanduser() if d is not None else None for d in raw_dirs]
            self._preflight_skills(skill_installer, target_skill_dirs, effective_cmd)

        resolved_home.mkdir(parents=True, exist_ok=True)
        resolved_bin_dir.mkdir(parents=True, exist_ok=True)

        token = secrets.token_hex(6)
        staging_dir = resolved_home / f".staging-{token}"
        backup_dir = resolved_home / f".backup-{token}"

        try:
            _copy_package_tree(src_pkg, staging_dir / "inkloop")
            _atomic_write_text(staging_dir / "launcher.py", _render_launcher_py(), mode=0o755)

            if app_dir.exists():
                os.replace(app_dir, backup_dir)
            try:
                os.replace(staging_dir, app_dir)
            except Exception:
                if backup_dir.exists() and not app_dir.exists():
                    os.replace(backup_dir, app_dir)
                raise
            finally:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
        except Exception:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        launcher_py = app_dir / "launcher.py"
        wrapper_text = _render_bin_wrapper(bin_path, launcher_py, py_exec)
        _atomic_write_text(bin_path, wrapper_text, mode=0o755)

        shell_files: List[str] = []
        skipped_shell_files: List[str] = []
        if update_path:
            shell_files, skipped_shell_files = self._update_shell_path(resolved_bin_dir)

        skill_results: List[SkillActionResult] = []
        resolved_skill_roots: List[str] = []
        if install_skill:
            for custom_dir in target_skill_dirs:
                root = skill_installer.resolve_root(custom_dir=custom_dir)
                res = skill_installer.install(cmd=effective_cmd, custom_dir=root)
                skill_results.append(res)
                resolved_skill_roots.append(str(root))

        # Preserve previously recorded shell_files / skill_dirs across reinstalls so uninstall stays complete.
        merged_shell_files = list(dict.fromkeys([*(prev_manifest.get("shell_files") or []), *shell_files]))
        merged_skill_dirs = list(dict.fromkeys([*(prev_manifest.get("skill_dirs") or []), *resolved_skill_roots]))

        version = _package_version()
        manifest = {
            "version": version,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "install_home": str(resolved_home),
            "app_dir": str(app_dir),
            "bin_path": str(bin_path),
            "python": py_exec,
            "source_ref": source_ref,
            "shell_files": merged_shell_files,
            "skill_dirs": merged_skill_dirs,
        }
        _atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", mode=0o644)

        return InstallResult(
            version=version,
            install_home=str(resolved_home),
            app_dir=str(app_dir),
            bin_path=str(bin_path),
            python=py_exec,
            bin_on_path=_is_path_on_env(resolved_bin_dir, path_env=path_env),
            shell_files=shell_files,
            skipped_shell_files=skipped_shell_files,
            skills=[item.to_dict() for item in skill_results],
        )

    @staticmethod
    def _read_manifest(manifest_path: Path) -> dict:
        if manifest_path.is_symlink():
            raise ForbiddenError(f"安装清单是软链接，已拒绝读取：{manifest_path}")
        if not manifest_path.is_file():
            return {}
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValidationError(f"安装清单格式损坏：{manifest_path}") from exc
        if not isinstance(data, dict):
            raise ValidationError(f"安装清单格式损坏：{manifest_path}")
        return data

    def status(
        self,
        *,
        install_home: Optional[Path] = None,
        bin_dir: Optional[Path] = None,
        path_env: Optional[str] = None,
    ) -> dict:
        manifest_path = find_installed_manifest(install_home=install_home, home_dir=self.home_dir)
        skill_installer = SkillInstaller(home_dir=self.home_dir)
        version = _package_version()

        if manifest_path is not None:
            manifest = self._read_manifest(manifest_path)
            resolved_home = Path(manifest.get("install_home") or manifest_path.parent)
            app_dir = Path(manifest.get("app_dir") or (resolved_home / "app"))
            bin_path = Path(manifest.get("bin_path") or (self.resolve_bin_dir(bin_dir) / "inkloop"))
            recorded_skill_dirs = manifest.get("skill_dirs") or [str(skill_installer.resolve_root(None))]
            skills = []
            for raw_dir in recorded_skill_dirs:
                root = Path(raw_dir)
                skill_file = root / "inkloop" / "SKILL.md"
                exists = skill_file.is_file() and not skill_file.is_symlink()
                managed = exists and SKILL_MARKER in skill_file.read_text(encoding="utf-8")
                skills.append({"path": str(skill_file), "exists": exists, "managed": managed})
            return {
                "installed": app_dir.is_dir() and bin_path.is_file(),
                "mode": "standalone",
                "version": manifest.get("version") or version,
                "install_home": str(resolved_home),
                "app_dir": str(app_dir),
                "bin_path": str(bin_path),
                "bin_on_path": _is_path_on_env(bin_path.parent, path_env=path_env),
                "python": manifest.get("python") or sys.executable,
                "shell_files": list(manifest.get("shell_files") or []),
                "skills": skills,
            }

        repo_launcher = Path(__file__).resolve().parents[2] / "inkloop"
        mode = "not_installed" if install_home is not None else ("source" if repo_launcher.is_file() else "package")
        default_skill = skill_installer.resolve_root(None) / "inkloop" / "SKILL.md"
        skill_exists = default_skill.is_file() and not default_skill.is_symlink()
        skill_managed = skill_exists and SKILL_MARKER in default_skill.read_text(encoding="utf-8")
        cli_cmd = default_cli_command()
        return {
            "installed": mode == "package",
            "mode": mode,
            "version": version,
            "install_home": str(self.resolve_install_home(install_home)),
            "app_dir": str(Path(__file__).resolve().parent),
            "bin_path": cli_cmd,
            "bin_on_path": bool(shutil.which("inkloop")),
            "python": sys.executable,
            "shell_files": [],
            "skills": [{"path": str(default_skill), "exists": skill_exists, "managed": skill_managed}],
        }

    def uninstall(
        self,
        *,
        install_home: Optional[Path] = None,
        bin_dir: Optional[Path] = None,
        skill_dirs: Optional[Sequence[Optional[Path]]] = None,
        keep_skill: bool = False,
    ) -> UninstallResult:
        detected_manifest = (
            find_installed_manifest(install_home=None, home_dir=self.home_dir) if install_home is None else None
        )
        resolved_home = (
            detected_manifest.parent.resolve()
            if detected_manifest is not None
            else self.resolve_install_home(install_home)
        )
        manifest_path = resolved_home / MANIFEST_NAME
        manifest = self._read_manifest(manifest_path) if manifest_path.exists() else {}

        app_dir = Path(manifest["app_dir"]) if manifest.get("app_dir") else (resolved_home / "app")
        bin_path = (
            Path(manifest["bin_path"])
            if (bin_dir is None and manifest.get("bin_path"))
            else (self.resolve_bin_dir(bin_dir) / "inkloop")
        )

        has_standalone_home = manifest_path.exists() or app_dir.exists()
        is_managed_bin = (
            not bin_path.is_symlink()
            and bin_path.is_file()
            and LAUNCHER_MARKER in bin_path.read_text(encoding="utf-8", errors="replace")
        )
        if not has_standalone_home and not is_managed_bin:
            warnings = []
            if bin_path.exists() or bin_path.is_symlink():
                warnings.append(f"{bin_path} 不是由 Inkloop 独立安装器托管的启动器，已跳过卸载")
            return UninstallResult(
                status="not_installed",
                install_home=str(resolved_home),
                bin_path=str(bin_path),
                warnings=warnings,
            )

        warnings: List[str] = []
        removed_bin = False
        if bin_path.exists() or bin_path.is_symlink():
            if bin_path.is_symlink():
                warnings.append(f"{bin_path} 是软链接，已跳过删除")
            elif bin_path.is_file():
                existing = bin_path.read_text(encoding="utf-8", errors="replace")
                if LAUNCHER_MARKER in existing:
                    bin_path.unlink()
                    removed_bin = True
                else:
                    warnings.append(f"{bin_path} 不是由 Inkloop 托管的启动器，已跳过删除")
            else:
                warnings.append(f"{bin_path} 不是普通文件，已跳过删除")

        shell_files = list(manifest.get("shell_files") or [])
        cleaned_shell_files, shell_warnings = self._clean_shell_files(shell_files)
        warnings.extend(shell_warnings)

        skill_results: List[dict] = []
        if not keep_skill:
            skill_installer = SkillInstaller(home_dir=self.home_dir)
            targets: List[Path] = []
            if skill_dirs:
                targets = [skill_installer.resolve_root(Path(d).expanduser() if d is not None else None) for d in skill_dirs]
            elif manifest.get("skill_dirs"):
                targets = [Path(d) for d in manifest["skill_dirs"]]
            else:
                targets = [skill_installer.resolve_root(None)]
            for root in dict.fromkeys(targets):
                try:
                    res = skill_installer.uninstall(custom_dir=root)
                    skill_results.append(res.to_dict())
                except (ValidationError, ForbiddenError) as exc:
                    warnings.append(str(exc))

        removed_app = False
        if app_dir.is_symlink():
            warnings.append(f"{app_dir} 是软链接，已跳过删除")
        elif app_dir.is_dir():
            shutil.rmtree(app_dir)
            removed_app = True

        if manifest_path.exists() and not manifest_path.is_symlink():
            manifest_path.unlink()
            removed_app = True

        if resolved_home.is_dir() and not resolved_home.is_symlink():
            try:
                if not any(resolved_home.iterdir()):
                    resolved_home.rmdir()
            except OSError:
                pass

        return UninstallResult(
            status="uninstalled",
            install_home=str(resolved_home),
            bin_path=str(bin_path),
            removed_bin=removed_bin,
            removed_app=removed_app,
            cleaned_shell_files=cleaned_shell_files,
            skills=skill_results,
            warnings=warnings,
        )


def _load_skill_dirs_arg(skill_dirs: Optional[List[Path]], skill_dirs_file: Optional[Path]) -> Optional[List[Path]]:
    items: List[Path] = list(skill_dirs or [])
    if skill_dirs_file is not None and skill_dirs_file.is_file():
        for line in skill_dirs_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(Path(line.strip()))
    return items or None


def _build_module_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m inkloop.installer", description="Inkloop 独立安装器")
    sub = parser.add_subparsers(dest="action", required=True)

    inst = sub.add_parser("install", help="安装独立版 Inkloop CLI、Web 资源与用户级 Skill")
    inst.add_argument("--source-pkg", type=Path, default=None, help="inkloop Python 包目录（默认当前包）")
    inst.add_argument("--home", dest="install_home", type=Path, default=None, help="应用安装目录（默认 ~/.local/share/inkloop）")
    inst.add_argument("--bin-dir", type=Path, default=None, help="CLI 启动器目录（默认 ~/.local/bin）")
    inst.add_argument("--python", dest="python_exe", default=None, help="记录到启动器的 Python 3.9+ 路径")
    inst.add_argument("--skill-dir", dest="skill_dirs", action="append", type=Path, help="用户级 skills 根目录（可重复指定）")
    inst.add_argument("--skill-dirs-file", type=Path, default=None, help=argparse.SUPPRESS)
    inst.add_argument("--cmd", dest="skill_cmd", default=None, help="写入 Skill 的 CLI 命令（默认已安装的 CLI 绝对路径）")
    inst.add_argument("--skip-skill", action="store_true", help="跳过安装用户级 Skill")
    inst.add_argument("--no-path", action="store_true", help="不修改 shell 配置文件中的 PATH")
    inst.add_argument("--source-ref", default="", help="记录安装来源标识（分支/标签/本地路径）")
    inst.add_argument("--json", action="store_true")

    uninst = sub.add_parser("uninstall", help="卸载独立安装的 Inkloop CLI 与托管 Skill")
    uninst.add_argument("--home", dest="install_home", type=Path, default=None)
    uninst.add_argument("--bin-dir", type=Path, default=None)
    uninst.add_argument("--skill-dir", dest="skill_dirs", action="append", type=Path)
    uninst.add_argument("--skill-dirs-file", type=Path, default=None, help=argparse.SUPPRESS)
    uninst.add_argument("--keep-skill", action="store_true")
    uninst.add_argument("--json", action="store_true")

    st = sub.add_parser("status", help="查看当前 Inkloop 安装状态")
    st.add_argument("--home", dest="install_home", type=Path, default=None)
    st.add_argument("--bin-dir", type=Path, default=None)
    st.add_argument("--json", action="store_true")
    return parser


def main(argv=None) -> None:
    parser = _build_module_parser()
    args = parser.parse_args(argv)
    installer = StandaloneInstaller()
    try:
        if args.action == "install":
            skill_dirs = _load_skill_dirs_arg(args.skill_dirs, args.skill_dirs_file)
            result = installer.install(
                source_pkg_dir=args.source_pkg,
                install_home=args.install_home,
                bin_dir=args.bin_dir,
                python_exe=args.python_exe,
                install_skill=not args.skip_skill,
                skill_dirs=skill_dirs,
                skill_cmd=args.skill_cmd,
                update_path=not args.no_path,
                source_ref=args.source_ref,
            )
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(result.format_summary())
        elif args.action == "uninstall":
            skill_dirs = _load_skill_dirs_arg(args.skill_dirs, args.skill_dirs_file)
            result = installer.uninstall(
                install_home=args.install_home,
                bin_dir=args.bin_dir,
                skill_dirs=skill_dirs,
                keep_skill=args.keep_skill,
            )
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(result.format_summary())
        else:
            info = installer.status(install_home=args.install_home, bin_dir=args.bin_dir)
            if args.json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                mode_labels = {
                    "standalone": "独立安装",
                    "package": "Python 包安装",
                    "source": "源码目录运行",
                }
                print(f"Inkloop {info['version']}（{mode_labels.get(info['mode'], info['mode'])}）")
                print(f"- CLI：{info['bin_path']}")
                print(f"- 运行目录：{info['app_dir']}")
                for skill in info["skills"]:
                    state = "已安装（托管）" if skill["managed"] else ("已存在（非托管）" if skill["exists"] else "未安装")
                    print(f"- Skill：{skill['path']}（{state}）")
    except (ValueError, OSError) as exc:
        print(f"inkloop installer error: {exc}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
