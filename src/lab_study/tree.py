"""学习树：把路线和掌握记录画成一棵树。只做计算和排版，不碰数据库。

| 树上的东西 | 对应什么 |
|---|---|
| 树干 | 路线的第一层：全貌 |
| 树枝 | 路线的第二层：深挖点；不在路线里、但检验过的概念也长成树枝 |
| 每处三片叶子 | 三档难度：是什么、怎么做、为什么 |

**叶子只由检验结果决定**，听完讲解不会变绿，所以这棵树反映的是真实掌握情况。叶子有四种状态：

| 状态 | 意思 |
|---|---|
| `passed` | 这一档通过了 |
| `changed` | 通过之后代码改了，叶子变黄，要再确认一次 |
| `review` | 最近一次检验卡在这一档 |
| `none` | 还没检验 |

同一棵树有两种画法：`render_text` 给对话用，任何宿主都能显示；`render_html` 是一个自带样式、
不联网、不需要脚本的网页。八股不挂在树上：它是通用知识，没有对应的代码位置，也不分档。
"""

from __future__ import annotations

import html
import json
from typing import Any, Mapping, Sequence

from .checks import TIERS
from .page import clip, html_page

LEAF_LABELS = {"passed": "已通过", "review": "待复核", "changed": "代码改了", "none": "还没检验"}
LEAF_MARKS = {"passed": "●", "review": "◐", "changed": "◇", "none": "○"}  # 靠形状区分，不依赖颜色


# ---------------------------------------------------------------- 数据

def _leaves(record: Mapping[str, Any] | None) -> list[str]:
    """一个概念的三片叶子，按第 1、2、3 档排列。"""

    if record is None:
        return ["none"] * len(TIERS)
    leaves = []
    for tier in TIERS:
        if tier <= record["passed_tier"]:
            leaves.append("changed" if record["drifted"] else "passed")
        elif tier == record["tier"] and record["status"] != "mastered":
            leaves.append("review")
        else:
            leaves.append("none")
    return leaves


def _node(key: str, title: str, record: Mapping[str, Any] | None) -> dict[str, Any]:
    return {"concept_key": key, "title": title, "leaves": _leaves(record),
            "missing_points": list(record["missing_points"]) if record else []}


def build_tree(route: Mapping[str, Any] | None, mastery: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`route` 是当前路线（可以没有），`mastery` 是掌握记录（最近更新的在前）。"""

    records = {record["concept_key"]: record for record in mastery}
    groups: dict[str, list[dict[str, Any]]] = {"overview": [], "deep_dive": [], "extra": []}
    seen = set()
    for step in route["steps"] if route else []:
        key = step["concept_key"]
        if key not in seen:  # 同一个概念在路线里出现两次时只画一处
            seen.add(key)
            groups[step["layer"]].append(_node(key, step["title"], records.get(key)))
    groups["extra"] = [_node(key, record["symbol"], record) for key, record in records.items() if key not in seen]
    titles = {node["concept_key"]: node["title"] for nodes in groups.values() for node in nodes}
    return {**groups, "next": _next_move(route, mastery, titles)}


def _next_move(route: Mapping[str, Any] | None, mastery: Sequence[Mapping[str, Any]],
               titles: Mapping[str, str]) -> dict[str, str]:
    """只给一个下一步：先补代码改过的和没过的，再走路线，最后往深处挑战。"""

    def move(record: Mapping[str, Any], text: str) -> dict[str, str]:
        return {"concept_key": record["concept_key"], "text": text.format(titles[record["concept_key"]])}

    for record in mastery:
        if record["status"] != "mastered" or record["drifted"]:
            tier = record["recommended_tier"] or record["tier"]
            reason = f"“{{}}”的代码改了，先从第 {tier} 档再确认一次" if record["drifted"] else f"复检“{{}}”第 {tier} 档"
            return move(record, reason)
    step = route and route["next_step"]
    if step:
        return {"concept_key": step["concept_key"], "text": f"学“{step['title']}”"}
    deeper = [record for record in mastery if record["recommended_tier"]]
    if deeper:
        record = min(deeper, key=lambda item: item["recommended_tier"])
        return move(record, f"挑战“{{}}”第 {record['recommended_tier']} 档")
    return {"concept_key": "", "text": "都通过了，可以换个目标排一条新路线" if mastery else "先排一条阅读路线"}


def nodes_of(tree: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [*tree["overview"], *tree["deep_dive"], *tree["extra"]]


def fingerprint(tree: Mapping[str, Any]) -> str:
    """掌握情况的样子，用来判断“这次学习之后树有没有变化”。

    代码改动不算变化：叶子变黄不是学生这次学出来的。还没检验过的概念也不记，免得只排了路线就算有变化。
    """

    grown = {}
    for node in nodes_of(tree):
        leaves = ["passed" if leaf == "changed" else leaf for leaf in node["leaves"]]
        if set(leaves) != {"none"}:
            grown[node["concept_key"]] = leaves
    return json.dumps(grown, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------- 文字版

def render_text(tree: Mapping[str, Any]) -> str:
    """对话里显示的文字树。叶子放在标题前面，中英文混排也能对齐。"""

    lines = []
    for label, nodes in (("全貌", tree["overview"]), ("深挖", tree["deep_dive"]), ("路线之外", tree["extra"])):
        if not nodes:
            continue
        lines.append(label)
        for index, node in enumerate(nodes, start=1):
            branch = "└─" if index == len(nodes) else "├─"
            lines.append(f"{branch} {''.join(LEAF_MARKS[leaf] for leaf in node['leaves'])} {node['title']}")
    lines.append("")
    lines.append("  ".join(f"{mark} {LEAF_LABELS[state]}" for state, mark in LEAF_MARKS.items()))
    lines.append(f"三片叶子依次是：{'、'.join(label.removeprefix('说清') for label in TIERS.values())}")
    lines.append(f"下一步：{tree['next']['text']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 网页版

COLUMN = 132  # 相邻两根树枝的距离
FIRST_COLUMN = 88  # 离树干最近的树枝到树干的距离
PER_ROW = 6  # 每层最多几根树枝，再多就往上再长一层
ROW_HEIGHT = 196
TRUNK_STEP = 72  # 树干上每个全貌概念占的高度
LABEL_WIDTH = 17  # 标题最多显示多宽：汉字算 2，英文算 1

LEAF_PATH = "M0 0C12-7 12-21 0-31C-12-21-12-7 0 0Z"
LEAF_SPOTS = ((0, -12, -62), (0, -28, 62), (0, -46, 0))  # 第 1–3 片叶子在小枝上的位置和朝向，越往外档位越高

CSS = """
.next{margin:18px 0 8px;padding:10px 14px;border-radius:8px;background:var(--next)}
svg.tree{display:block;margin:0 auto;max-width:none}
svg text.target{font-weight:600;text-decoration:underline;text-underline-offset:5px}
.trunk{fill:var(--wood)}
.leaf{stroke-width:1.8;stroke-linejoin:round;fill:var(--bg)}
.passed{fill:var(--pass);stroke:var(--pass)}
.review{stroke:var(--rev);stroke-width:2.6}
.changed{fill:var(--old);stroke:var(--old-ink)}
.none{stroke:var(--none);stroke-dasharray:3 3}
"""


def _leaf(state: str) -> str:
    return f'<path class="leaf {state}" d="{LEAF_PATH}"/>'


def _sprig(node: Mapping[str, Any], x: float, y: float, angle: int = 0, root: int = 0) -> str:
    """一根带三片叶子的小枝，从 (x, y) 长出来，`angle` 是相对竖直方向的角度，`root` 是往回多画的一截，用来接上树干。"""

    leaves = "".join(
        f'<g transform="translate({lx} {ly}) rotate({turn})">{_leaf(state)}</g>'
        for (lx, ly, turn), state in zip(LEAF_SPOTS, node["leaves"])
    )
    return (f'<g transform="translate({x:g} {y:g}) rotate({angle})">'
            f'<path class="wood" stroke-width="3" d="M0 {root}V-46"/>{leaves}</g>')


def _label(node: Mapping[str, Any], x: float, y: float, anchor: str, target: str) -> str:
    css = ' class="target"' if node["concept_key"] == target else ""
    return (f'<text{css} x="{x:g}" y="{y:g}" text-anchor="{anchor}"><title>{html.escape(node["title"])}</title>'
            f'{html.escape(clip(node["title"], LABEL_WIDTH))}</text>')


def _offsets(count: int) -> list[int]:
    """树枝相对树干的横向位置，左右分开，中间留给树干。"""

    left = (count + 1) // 2
    return [-(FIRST_COLUMN + COLUMN * i) for i in reversed(range(left))] + [
        FIRST_COLUMN + COLUMN * i for i in range(count - left)]


def _render_svg(tree: Mapping[str, Any]) -> str:
    branches = [*tree["deep_dive"], *tree["extra"]]
    rows = [branches[i:i + PER_ROW] for i in range(0, len(branches), PER_ROW)]
    per_side = (max((len(row) for row in rows), default=0) + 1) // 2
    width = max(560, 2 * (FIRST_COLUMN + COLUMN * max(0, per_side - 1) + COLUMN // 2 + 8))
    trunk_height = 40 + TRUNK_STEP * max(1, len(tree["overview"]))
    ground = 20 + ROW_HEIGHT * len(rows) + trunk_height
    cx, target = width / 2, tree["next"]["concept_key"]
    top = ground - trunk_height - ROW_HEIGHT * max(0, len(rows) - 1)

    parts = [f'<path class="wood" stroke-width="2" d="M{cx - 150:g} {ground}H{cx + 150:g}"/>',
             f'<path class="trunk" d="M{cx - 8:g} {ground}L{cx - 3:g} {top}H{cx + 3:g}L{cx + 8:g} {ground}Z"/>']
    for index, node in enumerate(tree["overview"]):  # 从地面往上，路线里越靠前的越低；左右交替
        y, side = ground - 30 - TRUNK_STEP * index, 1 if index % 2 == 0 else -1
        parts.append(_sprig(node, cx + 16 * side, y - 8, 62 * side, root=16))  # 离开树干一点，免得叶子压在树干上
        parts.append(_label(node, cx + 102 * side, y - 40, "start" if side > 0 else "end", target))
    for index, row in enumerate(rows):
        joint = ground - trunk_height - ROW_HEIGHT * index
        for node, offset in zip(row, _offsets(len(row))):
            x, base = cx + offset, joint - 70
            parts.append(f'<path class="wood" stroke-width="3.5" '
                         f'd="M{cx:g} {joint + 6}C{cx:g} {joint - 34} {x:g} {joint - 14} {x:g} {base}"/>')
            parts.append(_sprig(node, x, base))
            parts.append(_label(node, x, base - 92, "middle", target))
    return (f'<svg class="tree" width="{width}" height="{ground + 8}" viewBox="0 0 {width} {ground + 8}" role="img" '
            f'aria-label="学习树，每个概念的状态见下方列表">{"".join(parts)}</svg>')


def _describe(node: Mapping[str, Any]) -> str:
    """一个概念的状态说明，例如“是什么：已通过 · 怎么做：待复核 · 为什么：还没检验”。"""

    return " · ".join(f"{label.removeprefix('说清')}：{LEAF_LABELS[leaf]}"
                      for label, leaf in zip(TIERS.values(), node["leaves"]))


def render_html(tree: Mapping[str, Any], repo_name: str, updated_at: str) -> str:
    """完整的网页。标题和要点来自模型，全部转义后再放进页面。"""

    escape = html.escape
    legend = "".join(f'<span><svg width="20" height="24" viewBox="-13 -33 26 35" aria-hidden="true">{_leaf(state)}</svg>'
                     f'{label}</span>' for state, label in LEAF_LABELS.items())
    items = []
    for node in nodes_of(tree):
        missing = f'<div class="soft">上次漏了：{escape("；".join(node["missing_points"]))}</div>' if node["missing_points"] else ""
        items.append(f'<li><div>{escape(node["title"])} <code>{escape(node["concept_key"])}</code></div>'
                     f'<div class="soft">{_describe(node)}</div>{missing}</li>')
    body = (
        f'<p class="next">下一步：{escape(tree["next"]["text"])}</p>'
        f'<div class="canvas">{_render_svg(tree)}</div>'
        f'<div class="legend soft">{legend}<span>每处三片叶子，由内到外：是什么、怎么做、为什么</span></div>'
        f'<ul>{"".join(items)}</ul>'
    )
    return html_page("学习树", repo_name, f"更新于 {updated_at}", body, CSS)
