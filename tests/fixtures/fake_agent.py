"""测试用的假智能体：照环境变量 FAKE_PLAN 指的 JSON 做事，最后打印一行结束标记。

FAKE_PLAN 格式：{"write": {"相对路径": "内容"}, "move": [["从", "到"]], "print": "DONE: ..."}
提示词（最后一个参数）原样存进 _系统/缓存/fake_prompt.txt，测试里可以检查。
"""
import json
import os
import shutil
import sys
from pathlib import Path

vault = Path(os.environ["VAULT"])
plan = json.loads(Path(os.environ["FAKE_PLAN"]).read_text(encoding="utf-8"))
(vault / "_系统/缓存").mkdir(parents=True, exist_ok=True)
(vault / "_系统/缓存/fake_prompt.txt").write_text(sys.argv[-1], encoding="utf-8")
for rel, text in plan.get("write", {}).items():
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
for a, b in plan.get("move", []):
    (vault / b).parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(vault / a), str(vault / b))
print("一些过程输出")
print(plan.get("print", "DONE: 好了"))
