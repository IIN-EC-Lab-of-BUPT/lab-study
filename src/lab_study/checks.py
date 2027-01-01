"""费曼检验：出题、给线索、有界追问、得出结论。

一道检验题（`Check`）的生命周期：

```text
出题（锁定隐藏评分标准）
  → 学生卡住：next_hint，最多 2 级线索
  → 学生仍坚持要答案：reveal_answer，本题记为待复核
  → 学生回答：submit
       回答含糊且还有追问次数 → 返回追问问题（最多 2 轮）
       面试中一个要点都没讲出、也没给过线索 → 先返回一级线索，不急着下结论
       否则 → 得出结论：分数、讲对的点、遗漏的点、混淆的概念
```

**三档难度（`tier`）由浅入深**，对应面试官层层追问的顺序，学生自己选：

| 档 | 说给学生的话 | 考什么 | 题型 |
|---|---|---|---|
| 1 | 说清是什么 | 模块在项目里负责什么、谁用它、它把活交给谁 | 划分职责、全流程追踪（粗） |
| 2 | 说清怎么做 | 关键步骤、数据怎么流、边界怎么处理 | 讲清因果、预测下游、全流程追踪（细） |
| 3 | 说清为什么 | 考虑过哪些做法、各自代价、什么情况会出问题 | 设计取舍、改动影响、概念落地 |

第 3 档没有确定性基线：语法树看得出“这里加了锁”，看不出“为什么用锁不用队列”，
所以第 3 档必须由宿主模型读代码后写评分标准，而且至少一条要点要讲取舍或失效条件。

**评分由宿主模型做，规则由本模块守。** 宿主模型读学生的回答，对照评分标准给出
分数、是否含糊、追问问题等（`verdict`）。本模块不判断回答好坏，只强制执行四条规则：
追问最多 2 轮、线索最多 2 级、要过答案的题最高 3 分且记为待复核、面试中一点都没讲出来时先给一次线索。
这几条写在 skill 里模型也可能不遵守，所以放在服务端兜底。

**隐藏评分标准（`HiddenRubric`）在出题时就锁定**，之后不再改。这样评分标准来自
出题时看到的真实代码，而不是看了学生回答之后再编。评分标准有两个来源：

1. 宿主模型读代码后写的（`normalize_rubric` 校验后使用），这是主路径；
2. 没给时用确定性基线（`baseline_check`）：从语法树里提取调用和异常信号，结合依赖图的上下游模块生成。

宿主模型给的评分标准会过一道简单规则：“必须讲到的点”不能只是一个变量名、行号或数字，
因为这类题只考记忆，检验不出是否真懂。

宿主模型没给评分结果时，`offline_verdict` 按关键词命中和回答长度粗略打分，只作兜底。

**面试题（`interview`）和八股题（`knowledge`）** 复用同一个 `Check`，多几条规则：

- 面试题不给答案（`reveal_answer` 会拒绝），评分必须由宿主模型做，
  而且要给每个“必须讲到的点”标上 `point_results`：自己讲出、引导后讲出、没讲出。
- 八股题考通用知识（比如“BM25 和向量检索各自擅长什么”），不分档，`tier` 固定为 0。
  它的 `anchor` 只表示“从哪段代码引出来的”。没有代码可以核对答案，所以题干、评分标准和两级线索都必须在提问前写好。

来源：旧版 `learning_engine.py`。新旧对照：

| 新 | 旧 |
|---|---|
| `baseline_check` | `generate_step_challenge`（异步，内部调用模型润色题目） |
| `Check.next_hint` / `Check.submit` | `build_practice_turn_graph` 的两个 LangGraph 节点 |
| `offline_verdict` | 评分节点里“没有模型时”的分支 |
| `MAX_PROBES` | `MAX_PRACTICE_PROBES` |
| `Check.reveal_answer`、`normalize_rubric`、三档难度 `tier` | （新增） |

旧版的两次模型调用（出题润色、评分）删掉了，改由宿主模型完成；两个节点的 LangGraph 图
改成了 `Check` 上的普通方法，状态用 `to_dict` / `from_dict` 存进账本。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, TypedDict

from lab_study.anchors import SmartAnchor, validate_anchor
from lab_study.routes import build_repo_graph
from lab_study.workspace import read_snippet

MAX_PROBES = 2  # 每题最多追问几轮
MAX_HINTS = 2  # 每题最多几级线索
MAX_POINTS = 6  # 评分标准最多几条“必须讲到的点”
INTERVIEW_POINT_LENGTH = 50  # 面试题每条要点最多多少字，超过了多半是塞了好几件事
MASTERY_SCORE = 4  # 4 分及以上记为已掌握
REVEALED_SCORE_CAP = 3  # 要过答案的题最高几分

QUESTION_TYPES = {
    "explain_causality": "讲清因果",
    "predict_next": "预测下游",
    "locate_responsibility": "划分职责",
    "change_impact": "改动影响",
    "concept_in_project": "概念落地",
    "trace_flow": "全流程追踪",
    "design_tradeoff": "设计取舍",
    "knowledge": "八股",
}

TIERS = {1: "说清是什么", 2: "说清怎么做", 3: "说清为什么"}
KNOWLEDGE_TIER = 0  # 八股题不分档
# 每个“必须讲到的点”是怎么讲出来的
POINT_RESULTS = {"self": "自己讲出", "guided": "引导后讲出", "missed": "没讲出"}
# 每档可用的题型，第一个是默认题型。全流程追踪在第 1 档问粗粒度，在第 2 档问细粒度。
TIER_QUESTION_TYPES = {
    1: ("locate_responsibility", "trace_flow"),
    2: ("explain_causality", "predict_next", "trace_flow"),
    3: ("design_tradeoff", "change_impact", "concept_in_project"),
}
# 第 3 档的评分要点里至少一条要带这些词之一，保证考的是取舍，而不是换个说法的第 2 档。
TRADEOFF_MARKERS = ("为什么", "代价", "取舍", "权衡", "替代", "换成", "而不是", "如果", "失败", "风险", "瓶颈", "扩展", "缺点", "好处")

# 回答里出现这些词，说明学生自己也不确定。
VAGUE_MARKERS = ("不确定", "好像", "大概", "猜", "不知道")
# 这些调用太常见，不能当作“关键协作步骤”。
TRIVIAL_CALLS = frozenset({"str", "int", "len", "list", "dict", "set", "bool", "print", "isinstance", "super", "range"})


class HiddenRubric(TypedDict):
    """隐藏评分标准，学生看不到。"""

    target_anchor: dict[str, Any]
    must_cover_points: list[str]  # 必须讲到的点，1–4 条
    key_terms: list[str]  # 关键词，离线兜底评分用
    common_misconceptions: list[dict[str, str]]  # [{"pair": "A vs B", "clarification": "怎么区分"}]
    progressive_hints: list[str]  # 两级线索：先指方向，再指到具体几行


class CheckClosedError(ValueError):
    """题目已经得出结论，不能再给线索或作答。"""


# ---------------------------------------------------------------------------
# 出题
# ---------------------------------------------------------------------------


def extract_code_signals(snippet: str, symbol: str) -> tuple[list[str], list[str]]:
    """从代码片段里提取两类信号：调用了哪些函数（最多 5 个），有哪些保护机制（最多 3 个）。

    片段解析失败时（比如只截了函数的一半），退回用正则找 `名字(`。
    """

    calls: list[str] = []
    guards: list[str] = []
    try:
        tree = ast.parse(snippet)
    except SyntaxError:
        # 截出来的片段常常缩进不完整，先去掉公共缩进再试一次。
        try:
            tree = ast.parse(_dedent(snippet))
        except SyntaxError:
            tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    calls.append(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    calls.append(node.func.attr)
            elif isinstance(node, ast.Raise):
                guards.append("异常边界")
            elif isinstance(node, ast.Try):
                guards.append("异常捕获")
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                guards.append("上下文管理（锁、文件、连接）")
    else:
        for token in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]{3,})\s*\(", snippet):
            calls.append(token)

    own_name = symbol.split(".")[-1]
    filtered = [c for c in dict.fromkeys(calls) if c not in TRIVIAL_CALLS and c != own_name]
    return filtered[:5], list(dict.fromkeys(guards))[:3]


def _dedent(snippet: str) -> str:
    lines = snippet.splitlines()
    indents = [len(line) - len(line.lstrip()) for line in lines if line.strip()]
    cut = min(indents, default=0)
    return "\n".join(line[cut:] for line in lines)


def _baseline_prompt(tier: int, question_type: str, anchor: SmartAnchor, callers: list[str], callees: list[str],
                     calls: list[str], guards: list[str]) -> str:
    """宿主没写题干时的兜底题干。宿主应按学生选的提问风格自己写，这里尽量写成面试官会说的话。"""

    where = f"`{anchor.path}` 第 {anchor.start_line}–{anchor.end_line} 行的 `{anchor.symbol}`"
    name = f"`{anchor.path}` 里的 `{anchor.symbol}`"
    downstream = "、".join(callees[:2]) or "下游"
    upstream = "、".join(callers[:2]) or "调用方"
    if tier == 1:
        if question_type == "trace_flow":
            return f"粗略说说就行：一次运行里，从 {upstream} 到 {name}，再到 {downstream}，大概经过哪几块？"
        return f"先不聊细节，你用一两句话说说 {name} 在项目里是干什么的，谁会用到它，它又把活交给了谁，比如 {downstream}？"
    if question_type == "predict_next":
        return f"{where} 处理完以后，你觉得数据或状态接下来会去哪？要是进来的是异常输入，会发生什么？"
    if question_type == "trace_flow":
        return f"从 {upstream} 调用 {where} 开始，你带我走一遍：数据依次经过哪几步，每步做了什么，最后落到哪里？"
    if question_type == "change_impact":
        return f"假如现在要改 {where} 的行为，你会跟着改哪几处？{upstream} 那边要不要动？最容易漏的是哪一处？"
    if question_type == "concept_in_project":
        mechanism = "、".join(guards) or "、".join(calls[:2]) or "这些工程机制"
        return f"{where} 里用到了 {mechanism}，它们是在防什么问题？去掉或者换个做法会怎样？"
    if question_type == "design_tradeoff":
        return f"{where} 为什么要这么写？你能想到别的写法吗？两种各有什么代价，现在这种在什么情况下会出问题？"
    return f"不看代码，你给我讲讲 {where}：它接收什么，关键的那一步在做什么，为什么要这么做？"


def resolve_question_type(tier: int, question_type: str | None) -> str:
    """校验档位和题型是否匹配；没给题型时用这一档的默认题型。"""

    if tier not in TIERS:
        raise ValueError(f"tier 只能是 1（{TIERS[1]}）、2（{TIERS[2]}）或 3（{TIERS[3]}）。")
    allowed = TIER_QUESTION_TYPES[tier]
    if not question_type:
        return allowed[0]
    if question_type not in QUESTION_TYPES:
        raise ValueError(f"question_type 只能是 {', '.join(QUESTION_TYPES)}。")
    if question_type not in allowed:
        labels = "、".join(f"{t}（{QUESTION_TYPES[t]}）" for t in allowed)
        raise ValueError(f"第 {tier} 档（{TIERS[tier]}）只能用这些题型：{labels}。")
    return question_type


def baseline_check(
    root: str | Path,
    path: str,
    symbol: str,
    tier: int = 2,
    question_type: str | None = None,
) -> "Check":
    """用确定性规则出一道题：先过符号门禁，再读真实代码，生成题目和评分标准。

    第 3 档也会生成基线，但它的要点只是占位（线索和关键词可以拿来补缺），
    `start_check` 会要求宿主模型提供第 3 档的评分标准。
    """

    question_type = resolve_question_type(tier, question_type)
    anchor = validate_anchor(root, path, symbol, strict_symbol=True)
    if anchor is None:
        raise ValueError(f"符号门禁：仓库里找不到 `{path}` 中的 `{symbol}`。")

    snippet = str(read_snippet(root, anchor.path, start_line=anchor.start_line, end_line=anchor.end_line)["content"])
    graph = build_repo_graph(root)
    callees = sorted(graph.out_edges.get(anchor.path, {}))[:3]
    callers = sorted(graph.in_edges.get(anchor.path, {}))[:3]
    calls, guards = extract_code_signals(snippet, anchor.symbol)

    if tier == 1:
        must_cover = [f"一两句话说清 `{anchor.symbol}` 在项目里负责什么"]
        if callers or callees:
            must_cover.append(
                f"说出它和上下游的关系：谁用它（{', '.join(callers[:2]) or '调用方'}），"
                f"它交给谁（{', '.join(callees[:2]) or '下游'}）"
            )
    else:
        must_cover = [f"说明 `{anchor.symbol}` 的输入是什么、在 `{anchor.path}` 里负责什么"]
        if calls:
            must_cover.append(f"讲出关键的协作步骤（比如 {', '.join(calls[:3])}）分别起什么作用")
        if callees:
            must_cover.append(f"分清 `{anchor.path}` 自己做的事和交给 {', '.join(callees[:2])} 做的事")
        elif guards:
            must_cover.append(f"说明 {', '.join(guards)} 在这里防的是什么问题")

    preview = [line.strip() for line in snippet.splitlines() if line.strip()][:3]
    hint_target = f"它和 {', '.join(callees[:2])} 直接协作" if callees else f"留意其中的调用 {', '.join(calls[:2]) or '和返回值'}"
    rubric: HiddenRubric = {
        "target_anchor": anchor.to_dict(),
        "must_cover_points": must_cover,
        "key_terms": [t for t in dict.fromkeys([anchor.symbol.split(".")[-1], *calls[:4],
                                                *(Path(p).stem for p in callees[:2])]) if len(t) >= 2],
        "common_misconceptions": [
            {
                "pair": f"{anchor.path} 自己的职责 vs {' / '.join(callees[:2] or callers[:2]) or '调用方的职责'}",
                "clarification": f"`{anchor.symbol}` 只负责本层的处理和边界检查，不要把上下游模块的职责混进来。",
            }
        ],
        "progressive_hints": [
            f"线索 1：看 `{anchor.path}` 的 `{anchor.symbol}`，{hint_target}。",
            f"线索 2：回看第 {anchor.start_line}–{min(anchor.end_line, anchor.start_line + 12)} 行："
            f"`{' / '.join(preview)[:160]}`，想想它改了什么状态、返回了什么。",
        ],
    }
    return Check(
        question_type=question_type,
        prompt=_baseline_prompt(tier, question_type, anchor, callers, callees, calls, guards),
        anchor=anchor,
        rubric=rubric,
        tier=tier,
    )


_IDENTIFIER = re.compile(r"^[A-Za-z_][\w.]*(\(\))?$")
_LINE_REFERENCE = re.compile(r"^(第|L)?\s*\d+(\s*[-–~]\s*(第|L)?\s*\d+)?\s*行?$", re.IGNORECASE)
_NUMBER = re.compile(r"^[-+]?\d+(\.\d+)?%?$")


def trivial_point_reason(point: str) -> str:
    """判断一条“必须讲到的点”是不是细节题；是就返回原因，不是返回空字符串。"""

    core = point.strip().strip("`'\"“”‘’。.，, ")
    if len(core) < 4:
        return "太短，说不清要讲什么"
    if _IDENTIFIER.match(core):
        return "只是一个标识符"
    if _LINE_REFERENCE.match(core):
        return "只是行号"
    if _NUMBER.match(core):
        return "只是一个数值"
    return ""


def _clean_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()][:limit]


def _clean_pairs(value: Any, name: str, limit: int = 3) -> list[dict[str, str]]:
    """混淆的概念。格式不对就报错让宿主重填：悄悄丢掉的话，复盘里会少一条，而且谁也不知道。"""

    if not value:
        return []
    if not isinstance(value, list) or any(not isinstance(i, Mapping) or not str(i.get("pair") or "").strip() for i in value):
        raise ValueError(f'{name} 必须是列表，每一项写成 {{"pair": "A vs B", "clarification": "怎么区分"}}；没有就传空列表。')
    return [{"pair": str(item["pair"]).strip(), "clarification": str(item.get("clarification") or "").strip()}
            for item in value][:limit]


def normalize_rubric(raw: Mapping[str, Any], fallback: HiddenRubric, tier: int = 2) -> HiddenRubric:
    """校验宿主模型写的评分标准；缺的部分用基线补上，锚点永远以服务端为准。

    “必须讲到的点”只要有一条是细节题就整体拒绝，让模型重写，而不是悄悄删掉。
    第 3 档还要求至少一条要点讲取舍或失效条件。
    """

    points = _clean_list(raw.get("must_cover_points"), MAX_POINTS + 1)
    if not 1 <= len(points) <= MAX_POINTS:
        raise ValueError(f"评分标准要有 1–{MAX_POINTS} 条 must_cover_points，超出时只留最关键的。")
    rejected = [f"「{p}」{reason}" for p in points if (reason := trivial_point_reason(p))]
    if rejected:
        raise ValueError(
            "这些必须讲到的点只考记忆、检验不出是否真懂：" + "；".join(rejected)
            + "。请改写成职责、数据流向、设计原因或失败边界。"
        )
    if tier == 3 and not any(marker in point for point in points for marker in TRADEOFF_MARKERS):
        raise ValueError(
            "第 3 档（说清为什么）的必须讲到的点里，至少要有一条讲设计取舍：为什么这样做、"
            "其他做法的代价，或者什么情况下会出问题。"
        )
    hints = _clean_list(raw.get("progressive_hints"), MAX_HINTS)
    return {
        "target_anchor": fallback["target_anchor"],
        "must_cover_points": points,
        "key_terms": _clean_list(raw.get("key_terms"), 8) or fallback["key_terms"],
        "common_misconceptions": _clean_pairs(raw.get("common_misconceptions"), "common_misconceptions") or fallback["common_misconceptions"],
        "progressive_hints": hints if len(hints) == MAX_HINTS else fallback["progressive_hints"],
    }


# ---------------------------------------------------------------------------
# 评分结果
# ---------------------------------------------------------------------------


def parse_verdict(raw: Mapping[str, Any]) -> dict[str, Any]:
    """校验宿主模型给出的评分结果。分数必须是 1–5 的整数，其余字段缺省为空。

    学生说“跳过”时没有回答可评，不用写分数，按 1 分记。
    """

    skipped = bool(raw.get("skipped"))
    score = raw.get("score", 1 if skipped else None)
    if type(score) is not int or not 1 <= score <= 5:
        raise ValueError("verdict.score 必须是 1–5 的整数。")
    return {
        "score": score,
        "ambiguous": bool(raw.get("ambiguous")),
        "probe_question": str(raw.get("probe_question") or "").strip(),
        "strengths": _clean_list(raw.get("strengths"), 4),
        "missing_points": _clean_list(raw.get("missing_points"), MAX_POINTS),
        "confused_concepts": _clean_pairs(raw.get("confused_concepts"), "confused_concepts"),
        "next_action": str(raw.get("next_action") or "").strip(),
        "point_results": _parse_point_results(raw.get("point_results")),
        "skipped": skipped,  # 学生明确说“跳过”，不用再给线索
    }


def _parse_point_results(value: Any) -> list[str]:
    """每个要点的结果，顺序和评分标准的 `must_cover_points` 一致；没给时为空列表。"""

    if value is None:
        return []
    if not isinstance(value, list) or any(item not in POINT_RESULTS for item in value):
        labels = "、".join(f"{key}（{label}）" for key, label in POINT_RESULTS.items())
        raise ValueError(f"verdict.point_results 必须是列表，每一项只能是 {labels}。")
    return list(value)


def offline_verdict(rubric: HiddenRubric, answer_text: str) -> dict[str, Any]:
    """没有模型评分时的兜底：按关键词命中数和回答长度粗略打分。只能区分“答了”和“没答”，不能代替模型。"""

    anchor = rubric["target_anchor"]
    key_terms = rubric.get("key_terms") or []
    must_cover = rubric.get("must_cover_points") or []
    text = answer_text.strip()
    matched = [t for t in key_terms if t.casefold() in text.casefold()]
    vague = any(marker in text for marker in VAGUE_MARKERS)

    if len(text) < 18 or (not matched and len(text) < 45):
        ambiguous, score = True, 2
    elif vague and len(matched) < max(1, len(key_terms) // 2):
        ambiguous, score = True, 3
    else:
        ambiguous = False
        coverage = len(matched) / max(1, min(3, len(key_terms)))
        if coverage >= 0.66 and len(text) >= 35:
            score = 5 if len(text) >= 65 else 4
        elif coverage >= 0.33 or len(text) >= 35:
            score = 3
        else:
            score = 2

    return {
        "score": score,
        "ambiguous": ambiguous,
        "probe_question": (
            f"你提到了一部分方向，但还没讲清 `{anchor['symbol']}` 处理完输入之后，"
            "到底更新了哪一层数据，或者返回了什么？"
        ),
        "strengths": [f"提到了核心要素：{', '.join(matched[:3])}"] if matched else [],
        "missing_points": must_cover[1:] if score >= MASTERY_SCORE else list(must_cover),
        "confused_concepts": list(rubric.get("common_misconceptions") or []) if score < MASTERY_SCORE else [],
        "next_action": "",
        "point_results": [],
        "skipped": False,
    }


# ---------------------------------------------------------------------------
# 一道题的状态
# ---------------------------------------------------------------------------


@dataclass
class Check:
    """一道检验题和它的进行状态。`status`：`open` 待作答，`probing` 追问中，`evaluated` 已出结论。"""

    question_type: str
    prompt: str
    anchor: SmartAnchor
    rubric: HiddenRubric
    tier: int = 2  # 难度档：1 说清是什么，2 说清怎么做，3 说清为什么；八股题为 0
    knowledge: str = ""  # 八股题考的知识点；空字符串表示考的是项目代码
    interview: bool = False  # 是不是面试里的题
    hint_level_used: int = 0
    probe_count: int = 0
    answer_revealed: bool = False
    status: str = "open"
    conversation: list[dict[str, str]] = field(default_factory=list)
    diagnosis: dict[str, Any] | None = None

    def _ensure_open(self) -> None:
        if self.status == "evaluated":
            raise CheckClosedError("这道题已经得出结论，请出一道新题。")

    def next_hint(self, answer: str = "") -> dict[str, Any]:
        """给下一级线索。两级都用完后拒绝，提示改用 reveal_answer。

        `answer` 是学生要线索之前说的话，和线索一起记进对话。面试中必填：线索前讲出来的往往是
        学生自己想到的部分，漏记了，复盘就只剩线索之后的那一句。
        """

        self._ensure_open()
        answer = str(answer or "").strip()
        if self.interview and not answer:
            raise ValueError("面试中给线索时要传 answer：学生刚才说的原话（只说了“不会”也原样传）。")
        hints = self.rubric.get("progressive_hints") or []
        if self.hint_level_used >= min(MAX_HINTS, len(hints)):
            raise ValueError("两级线索已经用完。" + (
                "照实记录这次回答，然后换下一问。" if self.interview
                else "学生仍坚持要答案时调用 reveal_answer，本题会记为待复核。"))
        hint = hints[self.hint_level_used]
        self.hint_level_used += 1
        if answer:
            self.status = "probing"
            self.conversation += [{"role": "user", "content": answer}, {"role": "assistant", "content": hint}]
        return {
            "hint": hint,
            "level": self.hint_level_used,
            "hints_left": min(MAX_HINTS, len(hints)) - self.hint_level_used,
        }

    def reveal_answer(self) -> dict[str, Any]:
        """学生坚持要答案：返回必须讲到的点，并把本题标记为“要过答案”。"""

        self._ensure_open()
        if self.interview:
            raise ValueError("面试中不给答案。面试者答不上来就照实记录，换下一题，完整讲解留到复盘。")
        self.answer_revealed = True
        return {
            "must_cover_points": list(self.rubric["must_cover_points"]),
            "note": f"已给出答案要点。学生复述后仍会出结论，但最高 {REVEALED_SCORE_CAP} 分，记为待复核。",
        }

    def submit(self, answer: str, verdict: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """提交一次回答。`verdict` 是宿主模型的评分；不给就用离线兜底评分。

        返回 `{"kind": "probe", ...}`（还要追问）、`{"kind": "hint", ...}`（面试中先给一级线索，再等他答一次）
        或 `{"kind": "evaluated", "diagnosis": ...}`（出结论）。
        """

        self._ensure_open()
        answer = str(answer or "").strip()
        if not answer:
            raise ValueError("answer 不能为空。学生说“不知道”也请原样传入。")
        if verdict is None and (self.interview or self.knowledge):
            raise ValueError("面试题和八股题必须由你按 rubric 评分，请传 verdict。")
        if verdict is None:
            earlier = " ".join(turn["content"] for turn in self.conversation if turn["role"] == "user")
            result = offline_verdict(self.rubric, f"{earlier} {answer}")
        else:
            result = parse_verdict(verdict)

        # 规则 1：含糊就追问，但最多 MAX_PROBES 轮，满了必须出结论。
        if result["ambiguous"] and result["probe_question"] and self.probe_count < MAX_PROBES:
            self.probe_count += 1
            self.status = "probing"
            self.conversation += [
                {"role": "user", "content": answer},
                {"role": "assistant", "content": result["probe_question"]},
            ]
            return {"kind": "probe", "probe_question": result["probe_question"], "probes_left": MAX_PROBES - self.probe_count}

        if result["skipped"] and not result["point_results"]:
            result["point_results"] = ["missed"] * len(self.rubric["must_cover_points"])
        points = self._match_points(result["point_results"])
        # 规则 2：面试中一个要点都没讲出来时，先给一次线索再下结论。否则分不清是真不会，还是一时没想起来。
        nothing_told = bool(points) and all(point["result"] == "missed" for point in points)
        if self.interview and nothing_told and not self.hint_level_used and not result["skipped"]:
            return {"kind": "hint", **self.next_hint(answer)}

        # 规则 3：要过答案的题最高 REVEALED_SCORE_CAP 分。
        score = min(result["score"], REVEALED_SCORE_CAP) if self.answer_revealed else result["score"]
        mastered = score >= MASTERY_SCORE
        self.conversation.append({"role": "user", "content": answer})
        self.status = "evaluated"
        self.diagnosis = {
            "score": score,
            "max_score": 5,
            "mastery_status": "mastered" if mastered else "needs_review",
            "strengths": result["strengths"],  # 没有就空着，不替学生编优点
            "missing_points": result["missing_points"],
            # 学习时没指出混淆，就用评分标准里的常见混淆提醒一句；面试复盘只写学生真的混淆过的。
            "confused_concepts": result["confused_concepts"]
            or ([] if mastered or self.interview else list(self.rubric.get("common_misconceptions") or [])[:1]),
            "next_action": result["next_action"] or self._default_next_action(mastered),
            "review_anchor": self.anchor.to_dict(),
            "tier": self.tier,
            # 这一档通过了，就建议挑战下一档（面试按这个字段往上加深）。
            "suggest_next_tier": self.tier + 1 if mastered and not self.knowledge and self.tier < max(TIERS) else None,
            "probes_used": self.probe_count,
            "hints_used": self.hint_level_used,
            "answer_revealed": self.answer_revealed,
            "points": points,
        }
        return {"kind": "evaluated", "diagnosis": self.diagnosis}

    def _match_points(self, results: list[str]) -> list[dict[str, str]]:
        """把每个要点和它的结果配成对。面试题必须给全，复盘靠它区分“自己讲出”和“引导后讲出”。"""

        must_cover = self.rubric["must_cover_points"]
        if not results and not self.interview:
            return []
        if len(results) != len(must_cover):
            raise ValueError(
                f"verdict.point_results 要和 rubric 的 must_cover_points 一一对应："
                f"应有 {len(must_cover)} 项，收到 {len(results)} 项。"
            )
        return [{"point": point, "result": value} for point, value in zip(must_cover, results)]

    def _default_next_action(self, mastered: bool) -> str:
        a = self.anchor
        if self.knowledge:
            return f"“{self.knowledge}”已经能讲清。" if mastered else f"补一下“{self.knowledge}”，再结合 `{a.symbol}` 讲一遍。"
        if mastered and self.tier < max(TIERS):
            return f"第 {self.tier} 档（{TIERS[self.tier]}）已通过，可以挑战第 {self.tier + 1} 档（{TIERS[self.tier + 1]}）。"
        if mastered:
            return f"`{a.symbol}` 已经能讲清设计取舍，可以继续下一个深挖点。"
        return f"回看 `{a.path}` 第 {a.start_line}–{a.end_line} 行的 `{a.symbol}`，再复述一次。"

    def public_view(self) -> dict[str, Any]:
        """可以展示给学生的部分：题型、题目和代码位置，不含评分标准。"""

        return {
            "question_type": self.question_type,
            "question_label": QUESTION_TYPES[self.question_type],
            "tier": self.tier,
            "tier_label": TIERS.get(self.tier, "八股，不分档"),
            "knowledge": self.knowledge,
            "prompt": self.prompt,
            "anchor": self.anchor.to_dict(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_type": self.question_type,
            "prompt": self.prompt,
            "anchor": self.anchor.to_dict(),
            "rubric": dict(self.rubric),
            "tier": self.tier,
            "knowledge": self.knowledge,
            "interview": self.interview,
            "hint_level_used": self.hint_level_used,
            "probe_count": self.probe_count,
            "answer_revealed": self.answer_revealed,
            "status": self.status,
            "conversation": list(self.conversation),
            "diagnosis": self.diagnosis,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Check":
        return cls(
            question_type=str(data["question_type"]),
            prompt=str(data["prompt"]),
            anchor=SmartAnchor.from_dict(data["anchor"]),
            rubric=data["rubric"],  # type: ignore[arg-type]
            tier=int(data.get("tier", 2)),
            knowledge=str(data.get("knowledge") or ""),
            interview=bool(data.get("interview", False)),
            hint_level_used=int(data.get("hint_level_used", 0)),
            probe_count=int(data.get("probe_count", 0)),
            answer_revealed=bool(data.get("answer_revealed", False)),
            status=str(data.get("status", "open")),
            conversation=list(data.get("conversation") or []),
            diagnosis=data.get("diagnosis"),
        )


def start_check(
    root: str | Path,
    path: str,
    symbol: str,
    tier: int = 2,
    question_type: str | None = None,
    *,
    prompt: str = "",
    rubric: Mapping[str, Any] | None = None,
    knowledge: str = "",
    interview: bool = False,
) -> Check:
    """出一道题：先生成基线（顺带过符号门禁），宿主模型给了题目或评分标准时替换掉基线的对应部分。

    第 3 档必须提供 `rubric`：取舍只能由读懂代码的人判断，确定性基线给不出来。
    给了 `knowledge` 就是八股题，`tier` 必须是 0；`interview` 表示这是面试里的题。
    """

    knowledge = knowledge.strip()[:80]
    if bool(knowledge) != (tier == KNOWLEDGE_TIER):
        raise ValueError("八股题要同时给 knowledge（知识点名称）和 tier=0；项目题的 tier 是 1–3，不给 knowledge。")
    if knowledge:
        return _knowledge_check(root, path, symbol, knowledge, prompt, rubric, interview)
    if tier == 3 and rubric is None:
        raise ValueError("第 3 档（说清为什么）需要宿主模型读代码后写评分标准（rubric），没有确定性基线。")
    check = baseline_check(root, path, symbol, tier, question_type)
    if prompt.strip():
        check.prompt = prompt.strip()[:500]
    if rubric is not None:
        check.rubric = normalize_rubric(rubric, check.rubric, tier)
        if interview:
            _require_short_points(check.rubric["must_cover_points"])
    check.interview = interview
    return check


def _require_short_points(points: list[str]) -> None:
    """面试复盘逐条标“自己讲出、引导后讲出、没讲出”，一条里塞几件事就没法标。"""

    if too_long := [point for point in points if len(point) > INTERVIEW_POINT_LENGTH]:
        raise ValueError(
            f"面试题的每条 must_cover_points 只写一件事，不超过 {INTERVIEW_POINT_LENGTH} 个字；"
            "拆成几条，函数名、字段名放进 key_terms。太长的：" + "；".join(f"「{point[:30]}…」" for point in too_long))


def _knowledge_check(root: str | Path, path: str, symbol: str, knowledge: str, prompt: str,
                     rubric: Mapping[str, Any] | None, interview: bool) -> Check:
    """出一道八股题。没有代码基线可以兜底，题干、要点和两级线索缺一样都不行。"""

    anchor = validate_anchor(root, path, symbol, strict_symbol=True)
    if anchor is None:
        raise ValueError(f"八股要从项目代码引出来，但仓库里找不到 `{path}` 中的 `{symbol}`。")
    if not prompt.strip() or rubric is None:
        raise ValueError("八股题没有代码可以兜底：提问前就要写好 prompt 和 rubric。")
    if len(_clean_list(rubric.get("progressive_hints"), MAX_HINTS)) < MAX_HINTS:
        raise ValueError(f"八股题的 rubric 要写满 {MAX_HINTS} 级 progressive_hints。")
    if interview:
        _require_short_points(_clean_list(rubric.get("must_cover_points"), MAX_POINTS))
    empty: HiddenRubric = {"target_anchor": anchor.to_dict(), "must_cover_points": [], "key_terms": [],
                           "common_misconceptions": [], "progressive_hints": []}
    return Check(question_type="knowledge", prompt=prompt.strip()[:500], anchor=anchor,
                 rubric=normalize_rubric(rubric, empty), tier=KNOWLEDGE_TIER, knowledge=knowledge, interview=interview)
