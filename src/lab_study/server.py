"""MCP 服务：把前面几个模块接成宿主（Claude Code / Codex / Antigravity）能调用的工具。

MCP（Model Context Protocol）是宿主调用外部工具的标准接口。这个服务跑在学生自己的电脑上：
宿主用 stdio（标准输入输出）把它当子进程启动，不调用任何模型。唯一的联网是每天最多一次查新版本，见 `updates.py`。

分两层，方便测试，也方便读：

- `StudyService`：每个工具对应一个普通方法，收普通参数、返回 dict，测试直接调用它。
- `build_server`：用 fastmcp 把这些方法注册成 MCP 工具，补上只读标注，并把业务错误转成宿主看得懂的工具错误。

| 工具 | 读写 | 做什么 |
|---|---|---|
| `study_status` | 只读 | 开场读进度：没结束的面试、当前路线和下一步、提问风格、最近的负面反馈、最近检验、待复核的概念和八股、一段摘要；有新版时多一项 `update` |
| `set_style` | 写 | 记下提问风格，跨会话沿用。学习（带教导师、同事讨论）和面试（友善面试官、压力面试官）分开记 |
| `generate_route` | 只读 | 两层候选路线（全貌 + 深挖候选），只返回不保存 |
| `save_route`、`list_routes` | 写 / 只读 | 保存宿主挑好、学生认可的个人路线；列出路线和进度 |
| `resolve_anchors` | 只读 | 检查一批锚点在现在的代码里是 exact / relocated / drifted |
| `start_check` | 写 | 出题（过符号门禁），返回题目和隐藏评分标准；项目题、八股题、面试题都用它 |
| `get_hint`、`reveal_answer` | 写 | 给下一级线索；学生坚持要答案时给要点，本题最高 3 分 |
| `record_attempt` | 写 | 记一次回答：还能追问就返回追问，否则出结论并更新账本 |
| `record_feedback` | 写 | 记题后反馈 |
| `start_interview`、`finish_interview` | 写 | 开一场面试（返回候选话题）；结束并返回复盘和复盘图 |
| `interview_recap` | 写 | 再看一次某场面试的复盘，默认最近一场；会重新生成那场的网页 |
| `get_mastery`、`override_mastery` | 只读 / 写 | 查掌握记录；学生认为记错了时手动纠正 |
| `show_tree` | 写 | 学习树：返回文字版，并更新本地网页。出图的只有它和面试复盘，讲解、答题用的工具都不带图 |
| `export_stats` | 只读 | 匿名统计，不含代码和回答原文 |

**项目目录从哪来。** 每个工具都有 `repo` 参数（项目根目录的绝对路径），因为 Codex 没有文档说明 MCP 服务的工作目录。
Claude Code 会在启动配置里把 `${CLAUDE_PROJECT_DIR}` 换成项目目录，放进环境变量 `LAB_STUDY_PROJECT_DIR`，所以那边可以不传。
Codex 不认识这个变量，会原样留下 `${...}`，这里当作没设置。Antigravity 的配置（mcp_config.json）不设这个变量，同样靠 `repo` 参数。

`.study/` 相关的工具（共享路线、踩坑记录）已搁置，不在这里。
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from . import recap as recap_view, tree as tree_view
from .anchors import SmartAnchor, resolve_anchor_drift, validate_anchor
from .checks import CheckClosedError, start_check as make_check
from .interviews import DEFAULT_TOPICS, MAX_TOPICS, rank_topics, tier_gate
from .ledger import MODE_STYLES, Ledger, check_key, default_ledger_path
from .routes import generate_route as make_route
from .updates import start_background_check, update_notice
from .workspace import checked_root, resolve_repo_root

MAX_ANCHORS_PER_CALL = 50
NEXT_ANSWER_NOTE = "这次的回答已经记下。下一次的 answer 只传学生新说的原话，不要拼上前面的回答，也不要改错字。"

INSTRUCTIONS = """\
lab-study 是学习层工具，配合两个 skill 使用：study 帮学生弄懂（先让学生说，再讲，再检验），interview 模拟面试（边问边引导，衡量对项目和八股的了解，结束后给复盘）。两者共用一份掌握账本。
- 开场先调用 study_status。学习时按返回的 style 说话；recent_negative_feedback 里学生嫌“没用”或“太抠细节”的题型和角度，这次避开。
- 学生选了或换了提问风格就调用 set_style。风格只改说话方式，不改档位、评分、追问和线索的规则。
- 返回 active_interview 说明有一场面试没结束：正在面试就接着问；新开的会话先问学生是继续，还是 finish_interview 看复盘。
- study_status 返回 update 时，用一句话告诉学生有新版和你这个宿主的更新方式，一次会话只说一次；学生没同意就不要替他更新。
- 学习时出题前让学生选档：1 说清是什么，2 说清怎么做，3 说清为什么。第 3 档必须传你读代码后写的 rubric。
- 面试用 start_interview 开场，之后每道题的 start_check 都带上 interview_id；每个话题从建议的 start_tier 问起，通过了再加深；面试中不说分数和评分标准，也不给答案。
- start_check 返回的 rubric 是隐藏评分标准，绝不展示给学生。
- 学生回答后，你按 rubric 打分，把 verdict 传给 record_attempt；追问次数和“要过答案最高 3 分”由服务端决定。
- 默认不出图。只在学生说想看学习树时，或者一段学习收尾时（传 only_if_changed=true）调用 show_tree；面试结束时 finish_interview 会带一张复盘图。开场、讲解、答题和面试中都不出图。
- record_attempt 返回 feedback_due 为 true 时，问学生这道题问得好不好，再调用 record_feedback。
"""


def package_version() -> str:
    """插件自己的版本号（来自 pyproject.toml）；没安装、直接从源码运行时为 dev。"""

    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("lab-study")
    except PackageNotFoundError:
        return "dev"


def resolve_repo(repo: str = "") -> Path:
    """确定项目根目录：先用工具参数，再用启动时的环境变量；最后解析到 git 根目录并做安全检查。"""

    for candidate in (repo, os.environ.get("LAB_STUDY_PROJECT_DIR", ""), os.environ.get("CLAUDE_PROJECT_DIR", "")):
        candidate = (candidate or "").strip()
        if not candidate or "${" in candidate:  # Codex 不展开 ${CLAUDE_PROJECT_DIR}，当作没设置
            continue
        if not Path(candidate).expanduser().is_absolute():
            raise ValueError("repo 必须是项目根目录的绝对路径。")
        return checked_root(resolve_repo_root(candidate))
    raise ValueError("不知道项目在哪：请传入 repo（项目根目录的绝对路径）。")


class StudyService:
    """每个 MCP 工具对应这里的一个方法。"""

    def __init__(self, ledger: Ledger | None = None):
        self.ledger = ledger or Ledger(default_ledger_path())

    def _repo(self, repo: str) -> tuple[Path, str]:
        root = resolve_repo(repo)
        return root, self.ledger.register_repo(root)

    # ---------------------------------------------------------------- 进度与路线

    def study_status(self, repo: str = "") -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        status = self.ledger.study_status(repo_id, root)
        update = update_notice(self.ledger.path.parent, package_version())
        return {**status, "update": update} if update else status

    def set_style(self, style: str) -> dict[str, Any]:
        return self.ledger.set_style(style)

    def generate_route(self, repo: str = "", goal: str = "overview", focus: str = "",
                       level: str = "beginner") -> dict[str, Any]:
        return make_route(resolve_repo(repo), goal=goal, focus=focus, level=level)

    def save_route(self, route: Mapping[str, Any], repo: str = "") -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        steps = []
        for number, step in enumerate(route.get("steps") or [], start=1):
            path, symbol = str(step.get("path") or ""), str(step.get("symbol") or "")
            anchor = validate_anchor(root, path, symbol, strict_symbol=True)
            if anchor is None:  # 符号门禁：不让编造的路径或符号进路线
                raise ValueError(f"第 {number} 步：仓库里找不到 `{path}` 中的 `{symbol}`。")
            steps.append({**step, "anchor": anchor})
        saved = self.ledger.save_route(repo_id, route, steps)
        return {**saved, "route": self.ledger.active_route(repo_id, root)}

    def list_routes(self, repo: str = "") -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        return {"routes": self.ledger.list_routes(repo_id, root)}

    def resolve_anchors(self, anchors: list[Mapping[str, Any]], repo: str = "") -> dict[str, Any]:
        root = resolve_repo(repo)
        if len(anchors) > MAX_ANCHORS_PER_CALL:
            raise ValueError(f"一次最多检查 {MAX_ANCHORS_PER_CALL} 个锚点。")
        results = []
        for raw in anchors:
            try:
                results.append(resolve_anchor_drift(root, SmartAnchor.from_dict(raw)).to_dict())
            except ValueError as exc:  # 单个锚点格式不对不影响其他锚点
                results.append({"error": str(exc), "input": dict(raw)})
        return {"anchors": results}

    # ---------------------------------------------------------------- 检验

    def start_check(self, tier: int, repo: str = "", path: str = "", symbol: str = "", step_id: str = "",
                    question_type: str = "", prompt: str = "", rubric: Mapping[str, Any] | None = None,
                    knowledge: str = "", interview_id: str = "", student_asked_harder: bool = False) -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        if step_id and not path:  # 按路线步骤出题：位置取自那一步
            step = self.ledger.get_step(repo_id, step_id)
            path, symbol = step["path"], step["symbol"]
        if not path or not symbol:
            raise ValueError("请给出 path 和 symbol，或者给出路线的 step_id。")
        check = make_check(root, path, symbol, tier, question_type or None, prompt=prompt, rubric=rubric,
                           knowledge=knowledge, interview=bool(interview_id))
        if interview_id:
            key = "" if check.knowledge else check_key(check)
            self.ledger.check_interview_slot(repo_id, interview_id, key)
            if key and not student_asked_harder:
                records = self.ledger.list_mastery(repo_id, root, concept_keys=[key])
                if reason := tier_gate(check.tier, records[0] if records else None):
                    raise ValueError(reason)
        check_id = self.ledger.save_check(repo_id, check, step_id=step_id or None, interview_id=interview_id or None)
        return {
            "check_id": check_id,
            **check.public_view(),
            "rubric": dict(check.rubric),
            "rubric_note": "rubric 是隐藏评分标准，只用于你打分，绝不展示给学生。",
        }

    def get_hint(self, check_id: str, answer: str = "") -> dict[str, Any]:
        check = self.ledger.load_check(check_id)
        hint = check.next_hint(answer)
        if not answer.strip():
            self.ledger.update_check(check_id, check)
            return hint
        self.ledger.record_answer(check_id, check, answer.strip(), {"kind": "hint", **hint})
        return {**hint, "next_answer": NEXT_ANSWER_NOTE}

    def reveal_answer(self, check_id: str) -> dict[str, Any]:
        check = self.ledger.load_check(check_id)
        answer = check.reveal_answer()
        self.ledger.update_check(check_id, check)
        return answer

    def record_attempt(self, check_id: str, answer: str,
                       verdict: Mapping[str, Any] | None = None) -> dict[str, Any]:
        check = self.ledger.load_check(check_id)
        outcome = check.submit(answer, verdict)
        saved = self.ledger.record_answer(check_id, check, answer, outcome)
        result = {**outcome, **saved}
        if outcome["kind"] == "hint":
            result["note"] = ("先别下结论：把 hint 用面试官的口吻说给学生，等他再答一次，之后讲出来的要点记 guided。"
                              "学生还是不会，就照实记录并换下一问。")
        if outcome["kind"] != "evaluated":
            result["next_answer"] = NEXT_ANSWER_NOTE
        if check.interview and outcome["kind"] == "evaluated":
            result["note"] = "面试还在进行：不要说出分数和漏掉的要点，自然过渡到下一问，完整讲解留到复盘。"
        return result

    def record_feedback(self, check_id: str, rating: str, note: str = "") -> dict[str, Any]:
        self.ledger.record_feedback(check_id, rating, note)
        return {"recorded": True}

    # ---------------------------------------------------------------- 面试

    def start_interview(self, repo: str = "", style: str = "", topics: int = DEFAULT_TOPICS) -> dict[str, Any]:
        if not 1 <= topics <= MAX_TOPICS:
            raise ValueError(f"topics 只能是 1–{MAX_TOPICS}。")
        if style and style not in MODE_STYLES["interview"]:
            raise ValueError(f"面试的 style 只能是 {'、'.join(f'{k}（{v}）' for k, v in MODE_STYLES['interview'].items())}。")
        root, repo_id = self._repo(repo)
        chosen = self.ledger.set_style(style) if style else self.ledger.get_style("interview")
        started = self.ledger.start_interview(repo_id, chosen["style"], topics)
        route = self.ledger.active_route(repo_id, root)
        return {
            **started,
            "style": chosen["style"],
            "label": chosen["label"],
            "topic_count": topics,
            # 没学过也能面：没有候选时由宿主用 generate_route 的 deep_dive_candidates 挑话题。
            "candidates": rank_topics(route["steps"] if route else [], self.ledger.list_mastery(repo_id, root)),
            "weak_knowledge": self.ledger.list_knowledge(repo_id, needs_review_only=True),
        }

    def finish_interview(self, interview_id: str, repo: str = "") -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        return self._draw_recap(root, repo_id, self.ledger.finish_interview(repo_id, interview_id))

    def interview_recap(self, repo: str = "", interview_id: str = "") -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        return self._draw_recap(root, repo_id, self.ledger.interview_recap(repo_id, interview_id))

    def _draw_recap(self, root: Path, repo_id: str, recap: dict[str, Any]) -> dict[str, Any]:
        """给复盘配上文字版和网页。每场面试一个网页，重看时覆盖同一个文件。"""

        if not recap_view.has_questions(recap):
            return {**recap, "text": "这场没有答完的题，没有复盘可看。", "html_path": None}
        held_at = datetime.fromisoformat(recap["created_at"]).astimezone()  # 账本里是 UTC，给人看用本地时间
        page = recap_view.render_html(recap, root.name, held_at.strftime("%Y-%m-%d %H:%M"))
        suffix = f"-{held_at:%Y%m%d}-{recap['interview_id'][:8]}"
        return {**recap, "text": recap_view.render_text(recap),
                "html_path": self._write_page("interviews", repo_id, page, suffix)}

    # ---------------------------------------------------------------- 掌握记录与统计

    def get_mastery(self, repo: str = "", paths: list[str] | None = None,
                    concept_keys: list[str] | None = None) -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        return {"records": self.ledger.list_mastery(repo_id, root, concept_keys=concept_keys, paths=paths)}

    def override_mastery(self, concept_key: str, status: str, repo: str = "", note: str = "",
                         tier: int | None = None) -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        record = self.ledger.override_mastery(repo_id, concept_key, status, root, note=note, tier=tier)
        if record is None:
            raise ValueError(f"还没有 `{concept_key}` 的掌握记录，先检验一次再纠正。")
        return record

    def show_tree(self, repo: str = "", only_if_changed: bool = False) -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        tree = tree_view.build_tree(self.ledger.active_route(repo_id, root), self.ledger.list_mastery(repo_id, root))
        if not tree_view.nodes_of(tree):
            return {"shown": False, "reason": "还没有路线，也没有检验记录，暂时没有树可看。"}
        now = tree_view.fingerprint(tree)
        if only_if_changed and now == (self.ledger.tree_shown(repo_id) or "{}"):
            return {"shown": False, "reason": "掌握情况和上次看时一样，这次不用出图。"}
        page = tree_view.render_html(tree, root.name, datetime.now().strftime("%Y-%m-%d %H:%M"))
        path = self._write_page("trees", repo_id, page)
        self.ledger.mark_tree_shown(repo_id, now)
        return {"shown": True, "text": tree_view.render_text(tree), "html_path": path}

    def _write_page(self, folder: str, repo_id: str, page: str, suffix: str = "") -> str | None:
        """把网页写到账本旁边的 `folder` 里，同名就覆盖。写不进去（磁盘满、没权限）时返回 None，文字版照样能用。"""

        name = re.sub(r"[^A-Za-z0-9._-]+", "-", repo_id.rsplit("/", 1)[-1]).strip("-.")[:40] or "repo"
        digest = hashlib.sha256(repo_id.encode("utf-8")).hexdigest()[:8]  # 不同仓库可能重名
        path = self.ledger.path.parent / folder / f"{name}-{digest}{suffix}.html"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(page, encoding="utf-8")
        except OSError:
            return None
        return str(path)

    def export_stats(self, since: str = "") -> dict[str, Any]:
        return self.ledger.export_stats(since or None)


# ---------------------------------------------------------------- 注册成 MCP 工具

READ_ONLY = {"readOnlyHint": True}  # 宿主据此少弹确认框
WRITES = {"readOnlyHint": False, "destructiveHint": False}  # 只追加记录，不删改代码


def _as_tool_error(fn: Callable[..., Any]) -> Callable[..., Any]:
    """把业务错误（参数不对、找不到题、题已结束）转成工具错误，宿主会把原因转告模型。"""

    from fastmcp.exceptions import ToolError

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ValueError, KeyError, CheckClosedError) as exc:
            raise ToolError(str(exc.args[0] if exc.args else exc)) from exc

    return wrapper


def build_server(service: StudyService | None = None):
    """创建 MCP 服务并注册全部工具。fastmcp 只在这里导入，其他模块不依赖它。"""

    from fastmcp import FastMCP

    svc = service or StudyService()
    mcp = FastMCP("lab-study", instructions=INSTRUCTIONS, version=package_version())

    def tool(annotations: dict[str, Any]):
        return lambda fn: mcp.tool(annotations=annotations)(_as_tool_error(fn))

    @tool(READ_ONLY)
    def study_status(repo: str = "") -> dict[str, Any]:
        """开场读进度：没结束的面试 active_interview、当前路线和下一步、学习的提问风格 style、
        最近的负面反馈 recent_negative_feedback、最近 3 次检验、最多 5 个待复核概念（含混淆点）、待复核的八股 knowledge_review、
        代码已变的概念数，外加一段摘要。有新版时才有 update：版本号和各宿主的更新方式。

        repo：项目根目录的绝对路径（Claude Code 里可省略）。
        """
        return svc.study_status(repo)

    @tool(WRITES)
    def set_style(style: Literal["mentor", "friendly_interviewer", "pressure_interviewer", "peer_review"],
                  ) -> dict[str, Any]:
        """记下学生选的提问风格，之后的会话沿用。学习用：mentor 带教导师（默认）、peer_review 同事讨论；
        面试用：friendly_interviewer 友善面试官（默认）、pressure_interviewer 压力面试官。两边分开记，互不影响。
        只改说话方式，不改档位、评分、追问和线索的规则。
        """
        return svc.set_style(style)

    @tool(READ_ONLY)
    def generate_route(repo: str = "", goal: Literal["overview", "feature", "concept"] = "overview",
                       focus: str = "", level: Literal["beginner", "intermediate", "experienced"] = "beginner",
                       ) -> dict[str, Any]:
        """生成两层候选路线，只返回不保存。

        overview 是第一层全貌（README、Mermaid 图、按调用方在前排序的模块）；
        deep_dive_candidates 是第二层候选，由你读代码后挑 3–5 个值得学、面试会问的点。
        goal 为 feature / concept 时必须给 focus（功能或概念的关键词）。
        """
        return svc.generate_route(repo, goal, focus, level)

    @tool(WRITES)
    def save_route(route: dict[str, Any], repo: str = "") -> dict[str, Any]:
        """保存学生认可的个人路线，设为当前路线。

        route：{"goal", "focus", "level", "summary", "steps": [{"title", "layer", "path", "symbol", "note"}]}。
        layer 是 overview（全貌）或 deep_dive（深挖）；note 写学什么技术、为什么值得学、面试可能怎么问。
        每一步的 path 和 symbol 都要在仓库里真实存在。
        """
        return svc.save_route(route, repo)

    @tool(READ_ONLY)
    def list_routes(repo: str = "") -> dict[str, Any]:
        """列出个人路线（当前路线在前），各自的进度和代码已变的步数。"""
        return svc.list_routes(repo)

    @tool(READ_ONLY)
    def resolve_anchors(anchors: list[dict[str, Any]], repo: str = "") -> dict[str, Any]:
        """检查一批锚点（path、symbol、start_line、end_line、content_hash）在现在的代码里的状态：
        exact 没变，relocated 挪了位置（返回新行号），drifted 内容变了。一次最多 50 个。
        """
        return svc.resolve_anchors(anchors, repo)

    @tool(WRITES)
    def start_check(tier: Literal[0, 1, 2, 3], repo: str = "", path: str = "", symbol: str = "", step_id: str = "",
                    question_type: str = "", prompt: str = "", rubric: dict[str, Any] | None = None,
                    knowledge: str = "", interview_id: str = "", student_asked_harder: bool = False) -> dict[str, Any]:
        """出一道检验题。学习和面试都用它。

        tier：1 说清是什么，2 说清怎么做，3 说清为什么；0 只用于八股题。
        位置：给 path + symbol（如 trainer.py 和 Trainer.step），或给路线的 step_id。
        question_type：可省略，用这一档的默认题型。第 1 档 locate_responsibility / trace_flow；
        第 2 档 explain_causality / predict_next / trace_flow；第 3 档 design_tradeoff / change_impact / concept_in_project。
        prompt：你写的题干（可选）。
        rubric：你读代码后写的评分标准 {"must_cover_points", "key_terms", "common_misconceptions", "progressive_hints"}。
        第 3 档必填，且至少一条要点讲取舍或失效条件；要点不能只是变量名、行号或数值。
        must_cover_points 一般 2–4 条，最多 6 条，每条只写一件事，深度不超过这一档；面试题每条不超过 50 个字。
        common_misconceptions 每项写成 {"pair": "A vs B", "clarification": "怎么区分"}。
        knowledge：八股题考的知识点，如“BM25 与向量检索的区别”，同一知识点每次用同样的名称。此时 tier 传 0，
        path 和 symbol 写它是从哪段代码引出来的，prompt 和 rubric（含两级 progressive_hints）必填。
        interview_id：面试里的题必填，来自 start_interview。面试中前一档没通过时，不能问更深的档。
        student_asked_harder：只有学生自己要求直接问难的才传 true，你觉得该问难的不算。
        返回的 rubric 绝不展示给学生。
        """
        return svc.start_check(tier, repo, path, symbol, step_id, question_type, prompt, rubric, knowledge, interview_id,
                               student_asked_harder)

    @tool(WRITES)
    def get_hint(check_id: str, answer: str = "") -> dict[str, Any]:
        """给下一级线索（每题最多 2 级），返回线索和剩余级数。面试中给方向时也先调用它，再用面试官的口吻说出来。

        answer：学生刚才说的原话，会和线索一起记下。面试中必填，否则复盘里会缺掉这段回答。
        """
        return svc.get_hint(check_id, answer)

    @tool(WRITES)
    def reveal_answer(check_id: str) -> dict[str, Any]:
        """两级线索用完、学生仍坚持要答案时调用：返回要点，本题之后最高 3 分，记为待复核。面试中不可用。"""
        return svc.reveal_answer(check_id)

    @tool(WRITES)
    def record_attempt(check_id: str, answer: str, verdict: dict[str, Any] | None = None) -> dict[str, Any]:
        """记录学生的一次回答。

        answer：学生这一轮的原话（说“不知道”也原样传入）。前面几轮已经存着，不要拼进来，也不要改错字。
        verdict：你按 rubric 的评分 {"score": 1–5 整数, "ambiguous", "probe_question", "strengths",
        "missing_points", "confused_concepts", "next_action", "point_results", "skipped"}；不给时用离线关键词兜底。
        confused_concepts 每项写成 {"pair": "A vs B", "clarification": "怎么区分"}，没有就不传。
        skipped：学生明确说“跳过”时传 true，其他字段都可以不填；说“不会”不算跳过。
        point_results：和 rubric 的 must_cover_points 一一对应，每项是 self 自己讲出、guided 引导后讲出、missed 没讲出。
        面试题和八股题必须给 verdict，面试题出结论时还必须给全 point_results。
        返回 kind=probe 时把 probe_question 问学生；kind=hint（只在面试中）时把线索说给学生，等他再答一次；kind=evaluated 时给出诊断，
        suggest_next_tier 是建议下一档，feedback_due 为 true 时问题后反馈。
        """
        return svc.record_attempt(check_id, answer, verdict)

    @tool(WRITES)
    def record_feedback(check_id: str, rating: Literal["useful", "not_useful", "too_detailed"],
                        note: str = "") -> dict[str, Any]:
        """记录学生对这道题的反馈：useful 有用，not_useful 没用，too_detailed 太抠细节。"""
        return svc.record_feedback(check_id, rating, note)

    @tool(WRITES)
    def start_interview(repo: str = "", style: Literal["", "friendly_interviewer", "pressure_interviewer"] = "",
                        topics: int = DEFAULT_TOPICS) -> dict[str, Any]:
        """开一场模拟面试，返回 interview_id、风格、候选话题 candidates（薄弱的在前，带建议起始档 start_tier）
        和待复核的八股 weak_knowledge。之后每道题的 start_check 都要带 interview_id。

        style：不给时沿用上次的面试风格。topics：聊几个项目话题，1–6，默认 3；八股不占话题数。
        candidates 为空时，用 generate_route 的 deep_dive_candidates 挑话题。上一场没结束的面试会被标为放弃。
        """
        return svc.start_interview(repo, style, topics)

    @tool(WRITES)
    def finish_interview(interview_id: str, repo: str = "") -> dict[str, Any]:
        """结束面试并返回复盘：project 每个话题问到第几档、停在哪；knowledge 各个八股；
        points 分开统计自己讲出 self、引导后讲出 guided、没讲出 missed。没答完的题不算。
        把 text 原样放进代码块给学生看一次，再给出 html_path（完整的图，用浏览器打开；可能为空）。
        """
        return svc.finish_interview(interview_id, repo)

    @tool(WRITES)
    def interview_recap(repo: str = "", interview_id: str = "") -> dict[str, Any]:
        """学生想再看一次时调用：返回面试复盘和图，默认是最近结束的一场。返回内容和 finish_interview 一样。"""
        return svc.interview_recap(repo, interview_id)

    @tool(READ_ONLY)
    def get_mastery(repo: str = "", paths: list[str] | None = None,
                    concept_keys: list[str] | None = None) -> dict[str, Any]:
        """查掌握记录。每条带已通过的最高档 passed_tier、建议下一档 recommended_tier，
        以及 effective_status：代码在检验之后改过的“已掌握”显示为 drifted_review。
        """
        return svc.get_mastery(repo, paths, concept_keys)

    @tool(WRITES)
    def override_mastery(concept_key: str, status: Literal["mastered", "needs_review"], repo: str = "",
                         note: str = "", tier: Literal[1, 2, 3] | None = None) -> dict[str, Any]:
        """学生认为记录不对时手动纠正。concept_key 形如 trainer.py::Trainer.step；tier 默认是上次检验的档。"""
        return svc.override_mastery(concept_key, status, repo, note, tier)

    @tool(WRITES)
    def show_tree(repo: str = "", only_if_changed: bool = False) -> dict[str, Any]:
        """给学生看学习树：树干是全貌，树枝是深挖点，每处三片叶子对应三档。

        只在两种时机调用：学生说想看；或者一段学习收尾时，传 only_if_changed=true。其他时候都不要调用。
        shown 为 false 时不提图的事。为 true 时把 text 原样放进代码块，再给出 html_path（完整的图，用浏览器打开；可能为空）。
        """
        return svc.show_tree(repo, only_if_changed)

    @tool(READ_ONLY)
    def export_stats(since: str = "") -> dict[str, Any]:
        """匿名统计：按周的检验次数、通过率、复检通过率、使用天数、好题比例。since 是 ISO 日期（可选）。"""
        return svc.export_stats(since)

    return mcp


def main() -> None:
    """用 stdio 启动 MCP 服务（`lab-study mcp` 会调用它）。"""

    start_background_check(default_ledger_path().parent)
    build_server().run(transport="stdio", show_banner=False)  # 横幅会混进宿主日志
