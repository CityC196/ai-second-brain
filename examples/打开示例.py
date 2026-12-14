"""不用安装，先看看用了一周是什么样：把框架和示例内容拼成一个临时的库，生成审批台的数据，打开审批台。

用法：python3 examples/打开示例.py [--不开服务]
临时库放在 ~/.ai-second-brain/示例库（每次重建），可以用 Obsidian 打开它看笔记和「我的思考」关系图。
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEST = Path.home() / ".ai-second-brain" / "示例库"


def main() -> int:
    if DEST.exists():
        shutil.rmtree(DEST)
    shutil.copytree(REPO / "vault", DEST, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", ".gitkeep"))
    shutil.copytree(REPO / "examples" / "示例库", DEST, dirs_exist_ok=True)
    (DEST / "README.md").rename(DEST / "_系统" / "示例说明.md")
    shutil.copy(DEST / "_系统" / "配置.模板.toml", DEST / "_系统" / "配置.toml")
    env = {**os.environ, "VAULT": str(DEST), "PYTHONUTF8": "1"}
    tools = DEST / "_系统" / "工具"
    for script in ["待审导出.py", "待办导出.py", "思考导出.py"]:
        r = subprocess.run([sys.executable, str(tools / script)], env=env, capture_output=True, text=True)
        print(f"{script}：{'好了' if r.returncode == 0 else '出错 ' + (r.stderr or r.stdout)[-300:]}")
    subprocess.run([sys.executable, str(tools / "决定.py"), "meta", "示例：小林用了一周"], env=env, capture_output=True)
    print(f"示例库在：{DEST}")
    if "--不开服务" in sys.argv:
        return 0
    print("审批台启动中，按 Ctrl+C 结束")
    return subprocess.call([sys.executable, str(DEST / "_系统" / "审批台" / "server.py"), "--open"], env=env, cwd=DEST)


if __name__ == "__main__":
    sys.exit(main())
