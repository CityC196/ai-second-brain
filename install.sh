#!/usr/bin/env bash
# AI 第二大脑 · 安装（macOS / Linux）
#   一行装：curl -fsSL https://raw.githubusercontent.com/CityC196/ai-second-brain/main/install.sh | bash
#   装到指定文件夹：curl -fsSL …/install.sh | bash -s -- ~/我的知识库
#   已经下载了仓库：bash install.sh [目标文件夹]
# 只做三件事：装 uv（管 Python 的小工具）、把模板复制成你的知识库（已有的文件不覆盖）、检查一遍这台电脑。
# 个性化（怎么称呼你、用哪个 AI、要不要转写录音、几点整理）由你的 AI 带着做：用它打开知识库文件夹，说「开始安装」。
set -euo pipefail

TARGET="${1:-$HOME/第二大脑}"
HOME_DIR="$HOME/.ai-second-brain"
SRC="$HOME_DIR/框架"
REPOS=("https://github.com/CityC196/ai-second-brain.git")
say() { printf '\033[1m%s\033[0m\n' "$*"; }

# 1. uv：官方源装不上就走中科大镜像
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  say "装 uv …"
  if ! curl -fsSL --max-time 30 https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; then
    say "官方源连不上，改用国内镜像"
    curl -fsSL https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/LatestRelease/uv-installer.sh \
      | env UV_DOWNLOAD_URL=https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/LatestRelease sh >/dev/null
  fi
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null || { echo "uv 没装上，照 https://docs.astral.sh/uv/ 手动装好再运行一次"; exit 1; }

# 2. 拿框架：本脚本就在仓库里时直接用；否则从 GitHub git clone
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo "")"
if [[ -n "$HERE" && -d "$HERE/vault/_系统" ]]; then
  FRAME="$HERE"
else
  mkdir -p "$HOME_DIR"
  if [[ -d "$SRC/.git" ]]; then
    git -C "$SRC" pull -q --ff-only || true
  else
    for r in "${REPOS[@]}"; do git clone -q --depth 1 "$r" "$SRC" 2>/dev/null && break; done
  fi
  [[ -d "$SRC/vault" ]] || { echo "拿不到框架：GitHub 连不上。可以先在能上 GitHub 的网络里下载仓库压缩包，解压后运行里面的 install.sh"; exit 1; }
  FRAME="$SRC"
fi

# 3. 复制模板：已有的文件一个都不覆盖
say "知识库放在：$TARGET"
mkdir -p "$TARGET"
if command -v rsync >/dev/null; then
  rsync -a --ignore-existing --exclude '.DS_Store' "$FRAME/vault/" "$TARGET/"
else
  cp -Rn "$FRAME/vault/." "$TARGET/"
fi

# 4. 检查这台电脑
cd "$TARGET"
uv run --python 3.12 _系统/工具/安装.py 检查 || true

cat <<EOF

装好了第一步。接下来用你的 AI 工具打开这个文件夹：
    $TARGET
然后对它说「开始安装」。它会问你几个问题，帮你配好录音转写、每天自动整理和审批台。

还没有 AI 工具？看 README 里「选一个 AI 工具」那一节。
（正在替用户安装的 AI：接着照仓库里 INSTALL.md 的第 2 步做，不用让用户自己打开。）
EOF
