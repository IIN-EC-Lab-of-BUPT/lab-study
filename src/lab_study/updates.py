"""新版本提醒：每天最多问一次 GitHub“最新的版本标签是什么”，有新版就让宿主告诉学生。

只提醒，不更新：插件会在学生电脑上运行代码，什么时候换新版由学生决定。

- **不拖慢**：`start_background_check` 在后台线程里联网，把结果写进缓存；`update_notice` 只读缓存。
  所以刚发的新版可能要到下一次开会话才提醒。
- **安静**：断网、超时、返回内容看不懂，都当作没有新版。失败也算查过，当天不再重试。
- **不发送数据**：只读取公开仓库的标签列表，请求里没有学习记录、项目信息或本机版本号。
- **可以关**：账本目录里有 `no-update-check` 这个文件，就既不联网也不提醒。
  用文件而不是环境变量，是因为有的宿主不把用户的环境变量传给 MCP 服务。

标签列表取自 git 自己的 HTTP 接口，和安装时用的是同一个地址；不用 GitHub API，因为它按出口 IP 限次数，校园网容易用光。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_URL = "https://github.com/IIN-EC-Lab-of-BUPT/lab-study"
TAGS_URL = f"{REPO_URL}.git/info/refs?service=git-upload-pack"
CACHE_NAME = "update-check.json"
OPT_OUT_NAME = "no-update-check"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 1_000_000

# 更新命令写死在这里：网上取回来的只有版本号，不会让宿主去跑远端给的命令。
UPDATE_HOWTO = {
    "claude_code": "先 claude plugin marketplace update lab-study，再 claude plugin update lab-study@lab-study",
    "codex": "codex plugin marketplace upgrade lab-study",
    "antigravity": f"agy plugin install {REPO_URL}",
    "dsh": "在 DSH 的插件页或 dsh-market 里更新 lab-study",
}

Version = tuple[int, int, int]


def parse_version(text: str) -> Version | None:
    """只认 `1.2.3` 这种正式版本；`dev`、预发布版本返回 None。"""

    match = re.fullmatch(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})", text, re.ASCII)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def latest_tag(refs: str) -> str | None:
    """从 git 的引用列表里找出最大的 `vX.Y.Z` 标签，返回不带 v 的版本号。"""

    names = re.findall(r"refs/tags/v([0-9.]+)(?=\^\{\}|\s|$)", refs)
    versions = [version for version in map(parse_version, names) if version]
    return ".".join(map(str, max(versions))) if versions else None


def fetch_latest() -> str | None:
    request = urllib.request.Request(TAGS_URL, headers={"User-Agent": "lab-study"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return latest_tag(response.read(MAX_RESPONSE_BYTES).decode("utf-8", "replace"))


def _read_cache(home: Path) -> dict[str, Any]:
    try:
        data = json.loads((home / CACHE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def refresh(home: Path, now: float | None = None) -> None:
    """离上次检查满一天才联网，并更新缓存；任何错误都不往外抛。"""

    try:
        now = time.time() if now is None else now
        cache = _read_cache(home)
        checked_at = cache.get("checked_at")
        if (home / OPT_OUT_NAME).exists():
            return
        if isinstance(checked_at, (int, float)) and 0 <= now - checked_at < CHECK_INTERVAL_SECONDS:
            return
        latest = cache.get("latest")
        try:
            latest = fetch_latest() or latest
        except Exception:  # noqa: BLE001 —— 断网、超时、代理出错都一样：沿用上次的结果
            pass
        home.mkdir(parents=True, exist_ok=True)
        temporary = home / f"{CACHE_NAME}.{os.getpid()}.tmp"  # 几个宿主可能同时写，先写临时文件再替换
        temporary.write_text(json.dumps({"checked_at": now, "latest": latest}), encoding="utf-8")
        temporary.replace(home / CACHE_NAME)
    except Exception:  # noqa: BLE001 —— 提醒是锦上添花，绝不能影响学习
        pass


def start_background_check(home: Path) -> None:
    threading.Thread(target=refresh, args=(home,), name="lab-study-update-check", daemon=True).start()


def update_notice(home: Path, current: str) -> dict[str, Any] | None:
    """有新版时返回版本号和各宿主的更新方式，否则返回 None。只读缓存，不联网。"""

    latest = _read_cache(home).get("latest")
    installed, newest = parse_version(current), parse_version(latest) if isinstance(latest, str) else None
    if not installed or not newest or newest <= installed or (home / OPT_OUT_NAME).exists():
        return None
    return {
        "current": current,
        "latest": latest,
        "how_to_update": UPDATE_HOWTO,
        "changes": f"{REPO_URL}/releases",
        "turn_off": f"新建空文件 {home / OPT_OUT_NAME}",
    }
