"""命令入口 `lab-study`，宿主通过它启动插件的两部分：

    lab-study mcp                   启动 MCP 服务（stdio），由插件的 .mcp.json 调用
    lab-study hook session-start    会话开始时打印“学到哪了”，由插件的 hooks/hooks.json 调用
    lab-study hook session-start --format antigravity    同上，按 Antigravity 的 JSON 格式输出，由根目录的 hooks.json 调用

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
HOOK_INTERVIEW_FOOTER = ("按 interview skill 继续：如果这次会话正在面试，直接接着问；"
                         "如果是新开的会话，先问学生是继续这场面试，还是结束它看复盘。")


def _read_hook_input(stdin: TextIO) -> dict[str, Any]:
    """读宿主通过标准输入传来的 JSON（含 `cwd`、`source` 等）；手动运行或格式不对时返回空。"""

    if stdin is None or stdin.isatty():
        return {}
    try:
        data = json.loads(stdin.read() or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _hook_cwd(data: dict[str, Any]) -> str:
    """从 hook 输入里取项目目录：两个宿主都传 `cwd`；Antigravity 没给时用它的 `workspacePaths` 第一项。"""

    workspaces = data.get("workspacePaths")
    first = workspaces[0] if isinstance(workspaces, list) and workspaces else ""
    return str(data.get("cwd") or first or os.getcwd())


def _format_hook_output(text: str, output_format: str) -> str:
    """Claude Code 直接读纯文本；Antigravity 只认 JSON，进度要包成一条 `systemMessage`，没内容时给空对象。"""

    if output_format == "antigravity":
        result = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}
        return json.dumps(result, ensure_ascii=False) + "\n"
    return text + "\n" if text else ""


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
    interview = status["active_interview"]
    if not (interview or status["route"] or status["recent_checks"] or status["needs_review"]):
        return ""
    return "\n".join([HOOK_HEADER, status["summary"], HOOK_INTERVIEW_FOOTER if interview else HOOK_FOOTER])


def run_session_start_hook(stdin: TextIO, stdout: TextIO, output_format: str = "text") -> int:
    """hook 入口：任何错误都吞掉，只在设置了 `LAB_STUDY_DEBUG` 时把错误打到标准错误。"""

    text = ""
    try:
        text = session_start_text(_hook_cwd(_read_hook_input(stdin)))
    except Exception:  # noqa: BLE001 —— hook 绝不能打断会话启动
        if os.environ.get("LAB_STUDY_DEBUG"):
            traceback.print_exc(file=sys.stderr)
    stdout.write(_format_hook_output(text, output_format))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab-study", description="Claude Code / Codex / Antigravity 的学习插件。")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp", help="启动 MCP 服务（stdio）")
    hook = commands.add_parser("hook", help="宿主 hook 入口")
    hook.add_argument("event", choices=["session-start"])
    hook.add_argument("--format", choices=["text", "antigravity"], default="text", help="输出格式，默认 text（Claude Code）")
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
    return run_session_start_hook(sys.stdin, sys.stdout, args.format)


if __name__ == "__main__":
    raise SystemExit(main())
