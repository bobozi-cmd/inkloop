#!/bin/sh
set -eu

INKLOOP_REPO="${INKLOOP_REPO:-bobozi-cmd/inkloop}"
INKLOOP_REF="${INKLOOP_REF:-main}"
INKLOOP_HOME="${INKLOOP_HOME:-}"
INKLOOP_BIN_DIR="${INKLOOP_BIN_DIR:-}"
INKLOOP_PYTHON="${INKLOOP_PYTHON:-}"
INKLOOP_SOURCE="${INKLOOP_SOURCE:-}"
INKLOOP_ARCHIVE_URL="${INKLOOP_ARCHIVE_URL:-}"

MODE="install"
SKIP_SKILL=0
KEEP_SKILL=0
NO_PATH=0
JSON_OUT=0
SKILL_CMD=""
EXPLICIT_REMOTE=0
if [ -n "$INKLOOP_ARCHIVE_URL" ]; then
  EXPLICIT_REMOTE=1
fi
TMP_DIR=""
SKILL_DIRS_FILE=""

usage() {
  cat <<'EOF'
Inkloop 一键安装脚本（CLI + Web 资源 + 用户级 Skill，脱离源码仓库运行）

用法：
  curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh
  sh scripts/install.sh [选项]

常用选项：
  --home DIR            应用安装目录（默认 ~/.local/share/inkloop，环境变量 INKLOOP_HOME）
  --bin-dir DIR         CLI 可执行文件目录（默认 ~/.local/bin，环境变量 INKLOOP_BIN_DIR）
  --skill-dir DIR       指定用户级 skills 根目录（可重复传入，默认 ~/.agents/skills）
  --cmd CMD             指定写入 Skill 的命令（默认使用已安装的 CLI 绝对路径）
  --skip-skill          仅安装 CLI 与 Web 资源，不安装用户级 Skill
  --no-path             不自动修改 shell 配置文件中的 PATH
  --python PATH         指定 Python 3.9+ 解释器路径（环境变量 INKLOOP_PYTHON）
  --source PATH         从本地源码目录或 .tar.gz 压缩包安装（离线可用）
  --archive-url URL     从指定归档 URL 下载安装
  --repo OWNER/REPO     指定 GitHub 仓库（默认 bobozi-cmd/inkloop）
  --ref REF             指定分支、标签或提交哈希（默认 main）
  --uninstall           卸载独立安装的 Inkloop CLI、运行文件、PATH 配置与托管 Skill
  --keep-skill          配合 --uninstall 使用，卸载 CLI 时保留用户级 Skill
  --json                输出 JSON 格式结果
  -h, --help            显示此帮助信息
EOF
}

cleanup() {
  if [ -n "${TMP_DIR:-}" ] && [ -d "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT INT TERM

ensure_tmp_dir() {
  if [ -z "$TMP_DIR" ]; then
    TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/inkloop-install.XXXXXX")"
  fi
}

die() {
  echo "inkloop install: $*" >&2
  exit 1
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --home)
      [ "$#" -ge 2 ] || die "--home 缺少目录参数"
      INKLOOP_HOME="$2"
      shift 2
      ;;
    --bin-dir)
      [ "$#" -ge 2 ] || die "--bin-dir 缺少目录参数"
      INKLOOP_BIN_DIR="$2"
      shift 2
      ;;
    --skill-dir)
      [ "$#" -ge 2 ] || die "--skill-dir 缺少目录参数"
      ensure_tmp_dir
      SKILL_DIRS_FILE="$TMP_DIR/skill_dirs.txt"
      printf '%s\n' "$2" >> "$SKILL_DIRS_FILE"
      shift 2
      ;;
    --cmd)
      [ "$#" -ge 2 ] || die "--cmd 缺少命令参数"
      SKILL_CMD="$2"
      shift 2
      ;;
    --skip-skill)
      SKIP_SKILL=1
      shift
      ;;
    --keep-skill)
      KEEP_SKILL=1
      shift
      ;;
    --no-path)
      NO_PATH=1
      shift
      ;;
    --python)
      [ "$#" -ge 2 ] || die "--python 缺少路径参数"
      INKLOOP_PYTHON="$2"
      shift 2
      ;;
    --source)
      [ "$#" -ge 2 ] || die "--source 缺少路径参数"
      INKLOOP_SOURCE="$2"
      shift 2
      ;;
    --archive-url)
      [ "$#" -ge 2 ] || die "--archive-url 缺少 URL 参数"
      INKLOOP_ARCHIVE_URL="$2"
      EXPLICIT_REMOTE=1
      shift 2
      ;;
    --repo)
      [ "$#" -ge 2 ] || die "--repo 缺少仓库参数"
      INKLOOP_REPO="$2"
      EXPLICIT_REMOTE=1
      shift 2
      ;;
    --ref)
      [ "$#" -ge 2 ] || die "--ref 缺少分支/标签参数"
      INKLOOP_REF="$2"
      EXPLICIT_REMOTE=1
      shift 2
      ;;
    --uninstall)
      MODE="uninstall"
      shift
      ;;
    --json)
      JSON_OUT=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "未知参数：$1（运行 --help 查看用法）"
      ;;
  esac
done

check_python() {
  cand="$1"
  command -v "$cand" >/dev/null 2>&1 || [ -x "$cand" ] || return 1
  "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

resolve_python() {
  if [ -n "$INKLOOP_PYTHON" ]; then
    if ! check_python "$INKLOOP_PYTHON"; then
      die "指定的 Python 不可用或版本低于 3.9：$INKLOOP_PYTHON"
    fi
    "$INKLOOP_PYTHON" -c 'import sys; print(sys.executable)'
    return 0
  fi
  for cand in python3 python3.13 python3.12 python3.11 python3.10 python3.9; do
    if check_python "$cand"; then
      "$cand" -c 'import sys; print(sys.executable)'
      return 0
    fi
  done
  die "未找到 Python 3.9 或更高版本，请先安装 Python 3.9+ 后重试。"
}

PYTHON_BIN="$(resolve_python)"

LOCAL_REPO=""
if [ -f "$0" ]; then
  SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
  if [ -f "$SCRIPT_DIR/../src/inkloop/installer.py" ]; then
    LOCAL_REPO="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
  fi
fi

EFFECTIVE_HOME="${INKLOOP_HOME:-$HOME/.local/share/inkloop}"

if [ "$MODE" = "uninstall" ]; then
  UNINSTALL_PYTHONPATH=""
  if [ -f "$EFFECTIVE_HOME/app/inkloop/installer.py" ]; then
    UNINSTALL_PYTHONPATH="$EFFECTIVE_HOME/app"
  elif [ -n "$LOCAL_REPO" ]; then
    UNINSTALL_PYTHONPATH="$LOCAL_REPO/src"
  fi
  if [ -z "$UNINSTALL_PYTHONPATH" ]; then
    if [ "$JSON_OUT" -eq 1 ]; then
      "$PYTHON_BIN" -c 'import json, sys; print(json.dumps({"status": "not_installed", "install_home": sys.argv[1]}, ensure_ascii=False, indent=2))' "$EFFECTIVE_HOME"
    else
      echo "未检测到独立安装的 Inkloop（$EFFECTIVE_HOME）。"
    fi
    exit 0
  fi

  set -- uninstall
  if [ -n "$INKLOOP_HOME" ]; then
    set -- "$@" --home "$INKLOOP_HOME"
  fi
  if [ -n "$INKLOOP_BIN_DIR" ]; then
    set -- "$@" --bin-dir "$INKLOOP_BIN_DIR"
  fi
  if [ -n "$SKILL_DIRS_FILE" ]; then
    set -- "$@" --skill-dirs-file "$SKILL_DIRS_FILE"
  fi
  if [ "$KEEP_SKILL" -eq 1 ]; then
    set -- "$@" --keep-skill
  fi
  if [ "$JSON_OUT" -eq 1 ]; then
    set -- "$@" --json
  fi
  PYTHONPATH="$UNINSTALL_PYTHONPATH" "$PYTHON_BIN" -c 'import sys; from inkloop.installer import main; main(sys.argv[1:])' "$@"
  exit 0
fi

extract_archive_safely() {
  archive_path="$1"
  dest_dir="$2"
  "$PYTHON_BIN" - "$archive_path" "$dest_dir" <<'PY'
import os
from pathlib import Path
import sys
import tarfile

archive_path = Path(sys.argv[1])
dest_dir = Path(sys.argv[2]).resolve()
dest_dir.mkdir(parents=True, exist_ok=True)

with tarfile.open(archive_path, "r:*") as tf:
    members = tf.getmembers()
    safe_members = []
    for member in members:
        if member.issym() or member.islnk() or not (member.isreg() or member.isdir()):
            continue
        rel = Path(member.name)
        if rel.is_absolute() or ".." in rel.parts:
            raise SystemExit(f"inkloop install: 压缩包包含非法路径：{member.name}")
        target = (dest_dir / rel).resolve()
        try:
            target.relative_to(dest_dir)
        except ValueError:
            raise SystemExit(f"inkloop install: 压缩包路径越界：{member.name}")
        safe_members.append(member)
    for member in safe_members:
        target = dest_dir / member.name
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target, "wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)

for candidate in [dest_dir / "src", *sorted(dest_dir.glob("*/src"))]:
    if (candidate / "inkloop" / "installer.py").is_file():
        print(str(candidate.resolve()))
        raise SystemExit(0)

raise SystemExit("inkloop install: 归档中未找到 src/inkloop/installer.py")
PY
}

download_file() {
  url="$1"
  out_file="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$out_file"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$out_file" "$url"
  else
    "$PYTHON_BIN" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$url" "$out_file"
  fi
}

SRC_DIR=""
SOURCE_REF=""

if [ -n "$INKLOOP_SOURCE" ]; then
  if [ -d "$INKLOOP_SOURCE" ]; then
    if [ -f "$INKLOOP_SOURCE/src/inkloop/installer.py" ]; then
      SRC_DIR="$(CDPATH= cd -- "$INKLOOP_SOURCE/src" && pwd)"
    elif [ -f "$INKLOOP_SOURCE/inkloop/installer.py" ]; then
      SRC_DIR="$(CDPATH= cd -- "$INKLOOP_SOURCE" && pwd)"
    else
      die "--source 目录中未找到 Inkloop 源码：$INKLOOP_SOURCE"
    fi
    SOURCE_REF="local:$INKLOOP_SOURCE"
  elif [ -f "$INKLOOP_SOURCE" ]; then
    ensure_tmp_dir
    SRC_DIR="$(extract_archive_safely "$INKLOOP_SOURCE" "$TMP_DIR/extracted")"
    SOURCE_REF="archive:$INKLOOP_SOURCE"
  else
    die "--source 路径不存在：$INKLOOP_SOURCE"
  fi
elif [ "$EXPLICIT_REMOTE" -eq 0 ] && [ -n "$LOCAL_REPO" ]; then
  SRC_DIR="$LOCAL_REPO/src"
  SOURCE_REF="local:$LOCAL_REPO"
else
  ensure_tmp_dir
  ARCHIVE_URL="${INKLOOP_ARCHIVE_URL:-https://github.com/${INKLOOP_REPO}/archive/${INKLOOP_REF}.tar.gz}"
  ARCHIVE_FILE="$TMP_DIR/inkloop.tar.gz"
  download_file "$ARCHIVE_URL" "$ARCHIVE_FILE" || die "下载 Inkloop 安装包失败：$ARCHIVE_URL"
  SRC_DIR="$(extract_archive_safely "$ARCHIVE_FILE" "$TMP_DIR/extracted")"
  SOURCE_REF="$ARCHIVE_URL"
fi

set -- install \
  --source-pkg "$SRC_DIR/inkloop" \
  --python "$PYTHON_BIN" \
  --source-ref "$SOURCE_REF"

if [ -n "$INKLOOP_HOME" ]; then
  set -- "$@" --home "$INKLOOP_HOME"
fi
if [ -n "$INKLOOP_BIN_DIR" ]; then
  set -- "$@" --bin-dir "$INKLOOP_BIN_DIR"
fi
if [ -n "$SKILL_DIRS_FILE" ]; then
  set -- "$@" --skill-dirs-file "$SKILL_DIRS_FILE"
fi
if [ -n "$SKILL_CMD" ]; then
  set -- "$@" --cmd "$SKILL_CMD"
fi
if [ "$SKIP_SKILL" -eq 1 ]; then
  set -- "$@" --skip-skill
fi
if [ "$NO_PATH" -eq 1 ]; then
  set -- "$@" --no-path
fi
if [ "$JSON_OUT" -eq 1 ]; then
  set -- "$@" --json
fi

PYTHONPATH="$SRC_DIR" "$PYTHON_BIN" -c 'import sys; from inkloop.installer import main; main(sys.argv[1:])' "$@"
