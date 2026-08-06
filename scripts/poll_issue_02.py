"""轮询监控 02 号工单完成状态。

完成认证标准（唯一依据）：
    .scratch/p0-foundation/issues/02-provider-abstraction-config-authority.md
    中的任务列表所有复选框均已勾选（``- [x]``）。

在全部勾选之前，脚本每 30 秒轮询一次并打印进度；全部勾选后以退出码 0 结束。
agent 不得以代码状态推断代替本认证。
"""

import re
import sys
import time
from pathlib import Path

ISSUE_PATH = Path(__file__).resolve().parents[1] / (
    ".scratch/p0-foundation/issues/02-provider-abstraction-config-authority.md"
)
POLL_INTERVAL_SECONDS = 30

CHECKBOX_PATTERN = re.compile(r"^- \[(.)\]", re.MULTILINE)


def check_progress() -> tuple[int, int]:
    """返回 (已勾选数, 复选框总数)。"""
    text = ISSUE_PATH.read_text(encoding="utf-8")
    boxes = CHECKBOX_PATTERN.findall(text)
    checked = sum(1 for mark in boxes if mark.lower() == "x")
    return checked, len(boxes)


def main() -> None:
    print(f"监控目标: {ISSUE_PATH}", flush=True)
    print(f"轮询间隔: {POLL_INTERVAL_SECONDS}s", flush=True)
    while True:
        try:
            checked, total = check_progress()
        except FileNotFoundError:
            print(
                f"[{time.strftime('%H:%M:%S')}] 工单文件不存在，{POLL_INTERVAL_SECONDS}s 后重试",
                flush=True,
            )
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        ts = time.strftime("%H:%M:%S")
        if total > 0 and checked == total:
            print(f"[{ts}] 02 工单任务列表已全部勾选 ({checked}/{total}) —— 完成认证通过", flush=True)
            sys.exit(0)
        print(
            f"[{ts}] 02 工单进度 {checked}/{total}，未通过完成认证，"
            f"{POLL_INTERVAL_SECONDS}s 后重试",
            flush=True,
        )
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
