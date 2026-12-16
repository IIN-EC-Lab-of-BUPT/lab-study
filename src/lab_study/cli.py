"""命令入口 `lab-study`，宿主通过它启动插件的两部分：

    lab-study mcp                   启动 MCP 服务（stdio），由插件的 .mcp.json 调用
    lab-study hook session-start    会话开始时打印“学到哪了”，由插件的 hooks/hooks.json 调用

**hook 为什么要单独小心。** Claude Code 每次开新会话、恢复、`/clear` 和压缩上下文之后都会运行它，
把它打印的内容放进模型的上下文。所以它必须：

- **快**：不导入 fastmcp（光导入就要两三秒），只读账本。
- **安静**：不在 git 仓库里、还没有账本、没有任何记录、出了任何错，都什么也不打印，退出码为 0，
  绝不能因为插件的问题拖慢或打断会话启动。
- **只读**：没有账本时不创建账本，也不登记仓库。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, TextIO

HOOK_HEADER = "【lab-study 学习进度】"
HOOK_FOOTER = "按 study skill 继续：先用两三句话告诉学生上次学到哪、待复核什么，再问是接着路线走还是先复检。"


def _read_hook_input(stdin: TextIO) -> dict[str, Any]:
    """读 Claude Code 通过标准输入传来的 JSON（含 `cwd`、`source` 等）；手动运行或格式不对时返回空。"""

    if stdin is None or stdin.isatty():
        return {}
    try:
        data = json.loads(stdin.read() or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def session_start_text(cwd: str | Path) -> str:
    """生成会话开始时注入的进度；没什么可说时返回空字符串。"""

    from .ledger import Ledger, default_ledger_path, repo_identity
    from .workspace import resolve_repo_root

    ledger_path = default_ledger_path()
    if not ledger_path.exists():  # 还没用过插件：不创建账本
        return ""
    root = resolve_repo_root(cwd)
    if not (root / ".git").exists():  # 不在 git 仓库里
        return ""
    status = Ledger(ledger_path).study_status(repo_identity(root), root)
    if not (status["route"] or status["recent_checks"] or status["needs_review"]):
        return ""
    return "\n".join([HOOK_HEADER, status["summary"], HOOK_FOOTER])


def run_session_start_hook(stdin: TextIO, stdout: TextIO) -> int:
    """hook 入口：任何错误都吞掉，只在设置了 `LAB_STUDY_DEBUG` 时把错误打到标准错误。"""

    try:
        data = _read_hook_input(stdin)
        text = session_start_text(str(data.get("cwd") or os.getcwd()))
        if text:
            stdout.write(text + "\n")
    except Exception:  # noqa: BLE001 —— hook 绝不能打断会话启动
        if os.environ.get("LAB_STUDY_DEBUG"):
            traceback.print_exc(file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab-study", description="Claude Code / Codex 的学习插件。")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp", help="启动 MCP 服务（stdio）")
    hook = commands.add_parser("hook", help="宿主 hook 入口")
    hook.add_argument("event", choices=["session-start"])
    args = parser.parse_args(argv)

    if args.command == "mcp":
        from .server import main as run_server  # 只有这里才导入 fastmcp

        run_server()
        return 0
    # Windows 控制台默认编码可能是 GBK，宿主按 UTF-8 读 hook 的输出，中文会乱码。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    return run_session_start_hook(sys.stdin, sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
