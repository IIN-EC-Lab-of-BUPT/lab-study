"""面试复盘图：把 `interviews.build_recap` 的结果画出来。只排版，不算数据。

学习树往上长，复盘往下看：**每个话题是一条根，扎得越深，说明越经得起追问。**

| 图上的东西 | 对应什么 |
|---|---|
| 三层土 | 三档难度：是什么、怎么做、为什么 |
| 实心节点、空心节点 | 这一档通过了、停在这一档 |
| 节点旁的小圆点 | 每个要点：● 自己讲出，◐ 引导后讲出，○ 没讲出 |

八股单独列在图下面，不和项目混在一起，也不合成总分。和学习树一样有文字版和网页版两种画法。
"""

from __future__ import annotations

import html
from typing import Any, Iterable, Mapping

from .checks import POINT_RESULTS, TIERS
from .page import clip, html_page

POINT_MARKS = {"self": "●", "guided": "◐", "missed": "○"}
TIER_NAMES = {tier: label.removeprefix("说清") for tier, label in TIERS.items()}


def has_questions(recap: Mapping[str, Any]) -> bool:
    return bool(recap["project"] or recap["knowledge"])


def _marks(question: Mapping[str, Any]) -> str:
    return "".join(POINT_MARKS[point["result"]] for point in question["points"])


def _by_tier(topic: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    """每一档对应的题；同一档问过两次时，以后一次为准。"""

    return {question["tier"]: question for question in topic["questions"]}


def _result(question: Mapping[str, Any]) -> str:
    """例如“4 分 · 追问 1 · 线索 2”。"""

    parts = [f"{question['score']} 分"]
    if question["probes_used"]:
        parts.append(f"追问 {question['probes_used']}")
    if question["hints_used"]:
        parts.append(f"线索 {question['hints_used']}")
    return " · ".join(parts)


def _points_summary(counts: Mapping[str, int]) -> str:
    return " · ".join(f"{label} {counts[key]}" for key, label in POINT_RESULTS.items())


# ---------------------------------------------------------------- 文字版

def render_text(recap: Mapping[str, Any]) -> str:
    """对话里显示的复盘。要点标记放在前面，中英文混排也看得清。"""

    lines = []
    for topic in recap["project"]:
        lines.append(topic["title"])
        asked = _by_tier(topic)
        for tier in range(1, max(asked) + 1):
            branch, question = "└─" if tier == max(asked) else "├─", asked.get(tier)
            if question is None:  # 从更深的档问起：写明前面没问，免得误以为问过了
                lines.append(f"{branch} {TIER_NAMES[tier]}  这场没问")
                continue
            stop = " ← 停在这里" if tier == topic["stopped_at"] else ""
            lines.append(f"{branch} {TIER_NAMES[tier]} {_marks(question)}  {_result(question)}{stop}")
    if recap["knowledge"]:
        lines.append("八股")
        for index, item in enumerate(recap["knowledge"], start=1):
            branch = "└─" if index == len(recap["knowledge"]) else "├─"
            lines.append(f"{branch} {item['topic']} {_marks(item)}  {_result(item)}")
    lines.append("")
    for key, label in (("project", "项目"), ("knowledge", "八股")):
        if recap[key]:
            lines.append(f"{label}要点：{_points_summary(recap['points'][key])}")
    lines.append("  ".join(f"{mark} {POINT_RESULTS[key]}" for key, mark in POINT_MARKS.items()))
    return "\n".join(lines)


# ---------------------------------------------------------------- 网页版

LEFT = 72  # 左边留给三层土的名字
COLUMN = 176  # 每个话题占的宽度
GROUND = 66  # 地面的高度，上面放话题名和小芽
BAND = 104  # 每层土的厚度
TITLE_WIDTH = 20  # 话题名最多显示多宽：汉字算 2，英文算 1
ROOT_WIDTHS = (9, 6.5, 4)  # 根越往下越细

CSS = """
h2{font-size:16px;font-weight:600;margin:32px 0 4px}
svg.roots{display:block;margin:20px auto 0;max-width:none}
svg text.small{font-size:12px;fill:var(--soft)}
svg text.stop{font-size:12px;fill:var(--rev)}
.layer{stroke:var(--line);stroke-width:1.5;stroke-dasharray:2 6}
.sprout{fill:var(--pass)}
.node{stroke-width:3;fill:var(--bg)}
.node.ok{fill:var(--pass);stroke:var(--bg)}
.node.stopped{stroke:var(--rev)}
.node.skipped{stroke:var(--none);stroke-width:1.8;stroke-dasharray:3 3}
.ring{fill:var(--bg);stroke-width:1.6}
.ring.self,.half.self{stroke:var(--pass);fill:var(--pass)}
.ring.guided{stroke:var(--rev)}
.half.guided{fill:var(--rev)}
.ring.missed{stroke:var(--none)}
.mark,.legend svg.mark{vertical-align:-2px;margin-right:3px}
.said{margin:6px 0;padding-left:12px;border-left:3px solid var(--line);overflow-wrap:anywhere;white-space:pre-wrap}
.row{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 16px}
"""


def _dot(result: str, x: float = 0, y: float = 0) -> str:
    half = f'<path class="half {result}" d="M{x:g} {y - 5:g}A5 5 0 0 0 {x:g} {y + 5:g}Z"/>' if result == "guided" else ""
    return f'<circle class="ring {result}" cx="{x:g}" cy="{y:g}" r="5"/>{half}'


def _mark(result: str) -> str:
    """正文里的小圆点，文字里已经写明含义，所以对读屏隐藏。"""

    return f'<svg class="mark" width="13" height="13" viewBox="-6.5 -6.5 13 13" aria-hidden="true">{_dot(result)}</svg>'


def _root(topic: Mapping[str, Any], x: float) -> str:
    """一个话题的根：从地面往下，扎到最后问到的那一档。"""

    asked = _by_tier(topic)
    deepest = max(asked)
    title = html.escape(clip(topic["title"], TITLE_WIDTH))
    parts = [f'<text x="{x - 16:g}" y="20"><title>{html.escape(topic["title"])}</title>{title}</text>',
             f'<path class="wood" stroke-width="3" d="M{x:g} {GROUND}V{GROUND - 16}"/>',
             f'<path class="sprout" d="M{x:g} {GROUND - 14}c-4-12-14-14-20-12c2 9 10 15 20 12zM{x:g} {GROUND - 14}c4-12 14-14 20-12c-2 9-10 15-20 12z"/>']
    top = GROUND
    for tier in range(1, deepest + 1):
        y, sway = _level(tier), 9 if tier % 2 else -9
        parts.append(f'<path class="wood" stroke-width="{ROOT_WIDTHS[tier - 1]}" '
                     f'd="M{x:g} {top}C{x + sway:g} {top + 34:g} {x - sway:g} {y - 34:g} {x:g} {y:g}"/>')
        top = y
    if deepest == max(TIERS) and asked[deepest]["passed"]:  # 三档都扛住了：根须继续往下散开
        parts.append(f'<path class="wood" stroke-width="2" d="M{x:g} {top}q-3 24-16 40M{x:g} {top}v44M{x:g} {top}q3 24 16 40"/>')
    for tier in TIERS:
        y, question = _level(tier), asked.get(tier)
        if question is None:
            parts.append(f'<circle class="node skipped" cx="{x:g}" cy="{y:g}" r="7"/>'
                         f'<text class="small" x="{x + 22:g}" y="{y + 4:g}">这场没问</text>')
            continue
        parts.append(f'<circle class="node {"ok" if question["passed"] else "stopped"}" cx="{x:g}" cy="{y:g}" r="12"/>')
        parts += [_dot(point["result"], x + 27 + 15 * i, y - 7) for i, point in enumerate(question["points"])]
        parts.append(f'<text class="small" x="{x + 22:g}" y="{y + 15:g}">{_result(question)}</text>')
        if tier == topic["stopped_at"]:
            parts.append(f'<text class="stop" x="{x + 22:g}" y="{y + 32:g}">停在这里</text>')
    return "".join(parts)


def _level(tier: int) -> float:
    return GROUND + BAND * (tier - 0.5)


def _render_svg(topics: list[Mapping[str, Any]]) -> str:
    width, height = LEFT + COLUMN * len(topics), GROUND + BAND * len(TIERS) + 8
    parts = [f'<path class="wood" stroke-width="2" d="M0 {GROUND}H{width}"/>']
    for tier, name in TIER_NAMES.items():
        parts.append(f'<text x="0" y="{_level(tier) + 5:g}">{name}</text>')
        if tier > 1:
            y = GROUND + BAND * (tier - 1)
            parts.append(f'<path class="layer" d="M0 {y}H{width}"/>')
    parts += [_root(topic, LEFT + COLUMN * index + 26) for index, topic in enumerate(topics)]
    return (f'<svg class="roots" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="每个话题问到第几档：{html.escape(_spoken(topics))}">{"".join(parts)}</svg>')


def _spoken(topics: Iterable[Mapping[str, Any]]) -> str:
    """给读屏软件的一句话概括。"""

    return "；".join(
        f"{topic['title']}，" + (f"停在“{TIER_NAMES[topic['stopped_at']]}”" if topic["stopped_at"]
                                else f"通过到“{TIER_NAMES[topic['deepest_passed']]}”")
        for topic in topics)


def _gap(where: str, question: Mapping[str, Any]) -> str:
    """一道没完全靠自己讲出来的题：问了什么、当时怎么说的、差在哪。都讲出来了就返回空字符串。"""

    escape = html.escape
    weak = [point for point in question["points"] if point["result"] != "self"]
    if not weak:
        return ""
    weak.sort(key=lambda point: point["result"] != "missed")  # 没讲出的排在前面
    said = "".join(f'<div class="said">{escape(answer)}</div>' for answer in question["answers"])
    points = "".join(f'<div>{_mark(point["result"])}{POINT_RESULTS[point["result"]]}：{escape(point["point"])}</div>' for point in weak)
    mixed = "".join(f'<div class="soft">容易混：{escape(pair["pair"])}。{escape(pair["clarification"])}</div>'
                    for pair in question["confused_concepts"])
    return (f'<li><div>{escape(where)}</div><div class="soft">问：{escape(question["prompt"])}</div>'
            f'<div class="soft">你说：</div>{said}{points}{mixed}</li>')


def render_html(recap: Mapping[str, Any], repo_name: str, held_at: str) -> str:
    """完整的网页。题目、要点和回答都来自模型或学生，全部转义后再放进页面。"""

    escape, body = html.escape, []
    legend = "".join(f"<span>{_mark(key)}{label}</span>" for key, label in POINT_RESULTS.items())
    if recap["project"]:
        body.append(f'<div class="canvas">{_render_svg(recap["project"])}</div>')
        body.append(f'<div class="legend soft"><span>根扎得越深，越经得起追问</span>{legend}</div>')
        body.append(f'<div>项目要点：{_points_summary(recap["points"]["project"])}</div>')
    if recap["knowledge"]:
        rows = "".join(
            f'<li class="row"><span>{escape(item["topic"])}</span><span class="soft">'
            f'{"".join(_mark(point["result"]) for point in item["points"])} {_result(item)}</span></li>'
            for item in recap["knowledge"])
        body.append(f'<h2>八股</h2><div class="soft">{_points_summary(recap["points"]["knowledge"])}</div><ul>{rows}</ul>')
    gaps = [_gap(f"{topic['title']} · {TIER_NAMES[question['tier']]}", question)
            for topic in recap["project"] for question in topic["questions"]]
    gaps += [_gap(f"八股 · {item['topic']}", item) for item in recap["knowledge"]]
    body.append(f'<h2>差在哪</h2><ul>{"".join(gaps) or "<li>每个要点都是自己讲出来的。</li>"}</ul>')
    return html_page("面试复盘", repo_name, f"{recap['label']} · {held_at}", "".join(body), CSS)
