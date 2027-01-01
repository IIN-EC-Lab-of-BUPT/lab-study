"""一场面试：挑话题、汇总复盘。只做计算，不碰数据库（读写在 `ledger.py`）。

面试和学习的分工：学习是为了弄懂，面试是为了测出能讲到哪一步。两者共用出题、评分和掌握账本，
面试多出来的只有“场次”：一场面试有约定的话题数，结束后给一份复盘。

复盘分两部分，**不合成一个总分**：

| 部分 | 看什么 |
|---|---|
| 项目（`project`） | 每个话题（一段代码）一路问到第几档，停在哪一档 |
| 八股（`knowledge`） | 从项目里引出来的通用知识，每个知识点讲得怎么样 |

两部分都落到“要点”上：自己讲出、引导后讲出、没讲出。同样是 4 分，
“全靠自己讲出来”和“点了一下才讲出来”在真实面试里差别很大，只看分数看不出来。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping

from .checks import MASTERY_SCORE, POINT_RESULTS, QUESTION_TYPES, TIERS, Check

DEFAULT_TOPICS = 3  # 一场面试默认聊几个项目话题
MAX_TOPICS = 6
ANSWER_LIMIT = 300  # 复盘里每段回答原文最多留多少字


def rank_topics(steps: Iterable[Mapping[str, Any]], mastery: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """给面试挑候选话题：先考薄弱的，再考没考过的，最后是还能往深处问的。

    `steps` 是当前路线的步骤，`mastery` 是掌握记录。每个候选带 `start_tier`（建议从第几档问起）。
    """

    ranked: dict[str, tuple[int, dict[str, Any]]] = {}
    titles = {step["concept_key"]: step["title"] for step in steps}
    for item in mastery:
        tier = item["recommended_tier"]
        if item["drifted"]:
            order, reason = 0, "考过之后代码改了"
        elif item["effective_status"] != "mastered":
            order, reason = 0, f"第 {item['tier']} 档待复核"
        elif tier:
            order, reason = 2, f"已过第 {item['passed_tier']} 档，可以往深处问"
        else:
            order, reason = 3, "三档都过了，可以换个角度再问"
        ranked[item["concept_key"]] = (order, _topic(item, titles.get(item["concept_key"], ""), tier or max(TIERS), reason))
    for step in steps:
        ranked.setdefault(step["concept_key"], (1, _topic(step, step["title"], 1, "在路线里，还没考过")))
    return [topic for _, topic in sorted(ranked.values(), key=lambda pair: pair[0])]


def tier_gate(tier: int, record: Mapping[str, Any] | None) -> str:
    """面试里这个话题能不能问第 `tier` 档。能问返回空字符串，不能问返回原因。

    前一档没通过就往深处问，答不上来时分不清他是不懂细节，还是连这块是干什么的都不知道。
    `record` 是这段代码的掌握记录，没考过时为 None。
    """

    highest = (record["recommended_tier"] or max(TIERS)) if record else 1
    if tier <= highest:
        return ""
    return (f"这个话题现在最高只能问第 {highest} 档（{TIERS[highest]}），通过了才能往深处问；没通过就换八股或下一个话题。"
            "路线备注里的面试题只能用来决定追问什么，不能决定从第几档开始。"
            "只有学生主动要求直接问难的，才传 student_asked_harder=true。")


def _topic(item: Mapping[str, Any], title: str, start_tier: int, reason: str) -> dict[str, Any]:
    return {"concept_key": item["concept_key"], "title": title, "path": item["path"], "symbol": item["symbol"],
            "start_tier": start_tier, "reason": reason}


def _shorten(answer: str) -> str:
    return answer if len(answer) <= ANSWER_LIMIT else answer[:ANSWER_LIMIT] + "…"


def _question(check: Check) -> dict[str, Any]:
    diagnosis = check.diagnosis or {}
    return {
        "tier": check.tier,
        "tier_label": TIERS.get(check.tier, ""),
        "question_label": QUESTION_TYPES[check.question_type],
        "prompt": check.prompt,
        "score": diagnosis.get("score"),
        "passed": int(diagnosis.get("score") or 0) >= MASTERY_SCORE,
        "probes_used": check.probe_count,
        "hints_used": check.hint_level_used,
        "answers": [_shorten(turn["content"]) for turn in check.conversation if turn["role"] == "user"],
        "points": list(diagnosis.get("points") or []),
        "missing_points": list(diagnosis.get("missing_points") or []),
        "confused_concepts": list(diagnosis.get("confused_concepts") or []),
    }


def _count_points(questions: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts = Counter(point["result"] for question in questions for point in question["points"])
    return {key: counts[key] for key in POINT_RESULTS}


def build_recap(checks: Iterable[tuple[str, Check]], titles: Mapping[str, str] | None = None) -> dict[str, Any]:
    """把一场面试里已出结论的题（`(concept_key, Check)`，按提问顺序）汇总成复盘。

    `titles` 是路线里给概念起的名字；不在路线里的话题用符号名。
    """

    topics: dict[str, list[dict[str, Any]]] = {}
    knowledge: list[dict[str, Any]] = []
    for key, check in checks:
        question = _question(check)
        if check.knowledge:
            knowledge.append({"topic": check.knowledge, "from": f"{check.anchor.path}::{check.anchor.symbol}", **question})
        else:
            topics.setdefault(key, []).append(question)

    project = []
    for key, questions in topics.items():
        last = questions[-1]
        project.append({
            "concept_key": key,
            "title": (titles or {}).get(key) or key.split("::")[-1],
            "deepest_passed": max((q["tier"] for q in questions if q["passed"]), default=0),
            "stopped_at": None if last["passed"] else last["tier"],
            "questions": questions,
        })
    return {
        "project": project,
        "knowledge": knowledge,
        "points": {
            "project": _count_points(q for topic in project for q in topic["questions"]),
            "knowledge": _count_points(knowledge),
        },
        "point_labels": dict(POINT_RESULTS),
    }
