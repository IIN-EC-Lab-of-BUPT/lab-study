"""学习树和面试复盘共用的网页外壳：一个自带样式、不联网、不需要脚本的 HTML 文件。"""

from __future__ import annotations

import html
import unicodedata

BASE_CSS = """
:root{color-scheme:light dark;--bg:#fbfaf6;--ink:#26302a;--soft:#66706a;--line:#dcdfd6;--wood:#9a8468;
--pass:#4f8a35;--rev:#b86e00;--old:#f2bd3a;--old-ink:#8a5a00;--none:#a9b0a6;--next:#e9f1e2}
@media(prefers-color-scheme:dark){:root{--bg:#171b18;--ink:#e6eae4;--soft:#a0aaa2;--line:#323a34;--wood:#8b7860;
--pass:#7dbb5e;--rev:#f0a63c;--old:#d9a326;--old-ink:#f7d27a;--none:#667069;--next:#25331f}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.7 system-ui,"Microsoft YaHei","PingFang SC",sans-serif}
main{max-width:920px;margin:0 auto;padding:32px 20px 56px}
h1{font-size:22px;font-weight:600;margin:0;overflow-wrap:anywhere}
.soft{color:var(--soft);font-size:13px}
.canvas{overflow-x:auto}
svg text{fill:var(--ink);font-size:14px}
.wood{fill:none;stroke:var(--wood);stroke-linecap:round}
.legend{display:flex;flex-wrap:wrap;gap:4px 18px;margin:12px 0 28px}
.legend svg{vertical-align:-5px;margin-right:4px}
ul{list-style:none;margin:0;padding:0}
li{padding:12px 0;border-top:1px solid var(--line)}
code{font-size:13px;color:var(--soft);overflow-wrap:anywhere}
"""


def clip(text: str, limit: int) -> str:
    """按显示宽度截断（汉字算 2，英文算 1），避免图里相邻的标题叠在一起。"""

    width = 0
    for index, char in enumerate(text):
        width += 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if width > limit:
            return text[:index].rstrip() + "…"
    return text


def html_page(kind: str, heading: str, subtitle: str, body: str, css: str = "") -> str:
    """拼出完整网页。`heading`、`subtitle` 在这里转义；`body` 是拼好的 HTML，里面的文字由调用方转义。"""

    heading, subtitle = html.escape(heading), html.escape(subtitle)
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{kind} · {heading}</title><style>{BASE_CSS}{css}</style></head><body><main>'
        f'<h1>{heading}</h1><div class="soft">{kind} · {subtitle}</div>{body}</main></body></html>\n'
    )
