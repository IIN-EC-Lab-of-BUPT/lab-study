"""MCP 服务：把前面几个模块接成宿主（Claude Code / Codex / Antigravity）能调用的工具。

MCP（Model Context Protocol）是宿主调用外部工具的标准接口。这个服务跑在学生自己的电脑上：
宿主用 stdio（标准输入输出）把它当子进程启动，不调用任何模型。唯一的联网是每天最多一次查新版本，见 `updates.py`。

分两层，方便测试，也方便读：

- `StudyService`：每个工具对应一个普通方法，收普通参数、返回 dict，测试直接调用它。
- `build_server`：用 fastmcp 把这些方法注册成 MCP 工具，补上只读标注，并把业务错误转成宿主看得懂的工具错误。

| 工具 | 读写 | 做什么 |
|---|---|---|
| `study_status` | 只读 | 开场读进度：当前路线和下一步、提问风格、最近的负面反馈、最近检验、待复核概念、一段摘要；有新版时多一项 `update` |
| `set_style` | 写 | 记下学生选的提问风格（带教导师、友善面试官、压力面试官、同事讨论），跨会话沿用 |
| `generate_route` | 只读 | 两层候选路线（全貌 + 深挖候选），只返回不保存 |
| `save_route`、`list_routes` | 写 / 只读 | 保存宿主挑好、学生认可的个人路线；列出路线和进度 |
| `resolve_anchors` | 只读 | 检查一批锚点在现在的代码里是 exact / relocated / drifted |
| `start_check` | 写 | 出题（过符号门禁），返回题目和隐藏评分标准 |
| `get_hint`、`reveal_answer` | 写 | 给下一级线索；学生坚持要答案时给要点，本题最高 3 分 |
| `record_attempt` | 写 | 记一次回答：还能追问就返回追问，否则出结论并更新账本 |
| `record_feedback` | 写 | 记题后反馈 |
| `get_mastery`、`override_mastery` | 只读 / 写 | 查掌握记录；学生认为记错了时手动纠正 |
| `export_stats` | 只读 | 匿名统计，不含代码和回答原文 |

**项目目录从哪来。** 每个工具都有 `repo` 参数（项目根目录的绝对路径），因为 Codex 没有文档说明 MCP 服务的工作目录。
Claude Code 会在启动配置里把 `${CLAUDE_PROJECT_DIR}` 换成项目目录，放进环境变量 `LAB_STUDY_PROJECT_DIR`，所以那边可以不传。
Codex 不认识这个变量，会原样留下 `${...}`，这里当作没设置。Antigravity 的配置（mcp_config.json）不设这个变量，同样靠 `repo` 参数。

`.study/` 相关的工具（共享路线、踩坑记录）已搁置，不在这里。
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from .anchors import SmartAnchor, resolve_anchor_drift, validate_anchor
from .checks import CheckClosedError, start_check as make_check
from .ledger import Ledger, default_ledger_path
from .routes import generate_route as make_route
from .updates import start_background_check, update_notice
from .workspace import checked_root, resolve_repo_root

MAX_ANCHORS_PER_CALL = 50

INSTRUCTIONS = """\
lab-study 是学习层工具，配合 study skill 使用：先让学生说，再讲，再检验。
- 开场先调用 study_status。按返回的 style 说话；recent_negative_feedback 里学生嫌“没用”或“太抠细节”的题型和角度，这次避开。
- 学生选了或换了提问风格就调用 set_style。风格只改说话方式，不改档位、评分、追问和线索的规则。
- study_status 返回 update 时，用一句话告诉学生有新版和你这个宿主的更新方式，一次会话只说一次；学生没同意就不要替他更新。
- 出题前让学生选档：1 说清是什么，2 说清怎么做，3 说清为什么。第 3 档必须传你读代码后写的 rubric。
- start_check 返回的 rubric 是隐藏评分标准，绝不展示给学生。
- 学生回答后，你按 rubric 打分，把 verdict 传给 record_attempt；追问次数和“要过答案最高 3 分”由服务端决定。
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
                    question_type: str = "", prompt: str = "",
                    rubric: Mapping[str, Any] | None = None) -> dict[str, Any]:
        root, repo_id = self._repo(repo)
        if step_id and not path:  # 按路线步骤出题：位置取自那一步
            step = self.ledger.get_step(repo_id, step_id)
            path, symbol = step["path"], step["symbol"]
        if not path or not symbol:
            raise ValueError("请给出 path 和 symbol，或者给出路线的 step_id。")
        check = make_check(root, path, symbol, tier, question_type or None, prompt=prompt, rubric=rubric)
        check_id = self.ledger.save_check(repo_id, check, step_id=step_id or None)
        return {
            "check_id": check_id,
            **check.public_view(),
            "rubric": dict(check.rubric),
            "rubric_note": "rubric 是隐藏评分标准，只用于你打分，绝不展示给学生。",
        }

    def get_hint(self, check_id: str) -> dict[str, Any]:
        check = self.ledger.load_check(check_id)
        hint = check.next_hint()
        self.ledger.update_check(check_id, check)
        return hint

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
        return {**outcome, **saved}

    def record_feedback(self, check_id: str, rating: str, note: str = "") -> dict[str, Any]:
        self.ledger.record_feedback(check_id, rating, note)
        return {"recorded": True}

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
        """开场读进度：当前路线和下一步、提问风格 style、最近的负面反馈 recent_negative_feedback、
        最近 3 次检验、最多 5 个待复核概念（含混淆点）、代码已变的概念数，外加一段摘要。有新版时才有 update：版本号和各宿主的更新方式。

        repo：项目根目录的绝对路径（Claude Code 里可省略）。
        """
        return svc.study_status(repo)

    @tool(WRITES)
    def set_style(style: Literal["mentor", "friendly_interviewer", "pressure_interviewer", "peer_review"],
                  ) -> dict[str, Any]:
        """记下学生选的提问风格，之后的会话沿用：mentor 带教导师（默认），friendly_interviewer 友善面试官，
        pressure_interviewer 压力面试官，peer_review 同事讨论。只改说话方式，不改档位、评分、追问和线索的规则。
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
    def start_check(tier: Literal[1, 2, 3], repo: str = "", path: str = "", symbol: str = "", step_id: str = "",
                    question_type: str = "", prompt: str = "",
                    rubric: dict[str, Any] | None = None) -> dict[str, Any]:
        """出一道费曼检验题。

        tier：学生选的档，1 说清是什么，2 说清怎么做，3 说清为什么。
        位置：给 path + symbol（如 trainer.py 和 Trainer.step），或给路线的 step_id。
        question_type：可省略，用这一档的默认题型。第 1 档 locate_responsibility / trace_flow；
        第 2 档 explain_causality / predict_next / trace_flow；第 3 档 design_tradeoff / change_impact / concept_in_project。
        prompt：你写的题干（可选）。
        rubric：你读代码后写的评分标准 {"must_cover_points", "key_terms", "common_misconceptions", "progressive_hints"}。
        第 3 档必填，且至少一条要点讲取舍或失效条件；要点不能只是变量名、行号或数值。
        返回的 rubric 绝不展示给学生。
        """
        return svc.start_check(tier, repo, path, symbol, step_id, question_type, prompt, rubric)

    @tool(WRITES)
    def get_hint(check_id: str) -> dict[str, Any]:
        """给下一级线索（每题最多 2 级），返回线索和剩余级数。"""
        return svc.get_hint(check_id)

    @tool(WRITES)
    def reveal_answer(check_id: str) -> dict[str, Any]:
        """两级线索用完、学生仍坚持要答案时调用：返回要点，本题之后最高 3 分，记为待复核。"""
        return svc.reveal_answer(check_id)

    @tool(WRITES)
    def record_attempt(check_id: str, answer: str, verdict: dict[str, Any] | None = None) -> dict[str, Any]:
        """记录学生的一次回答。

        answer：学生原话（说“不知道”也原样传入）。
        verdict：你按 rubric 的评分 {"score": 1–5 整数, "ambiguous", "probe_question", "strengths",
        "missing_points", "confused_concepts", "next_action"}；不给时用离线关键词兜底。
        返回 kind=probe 时把 probe_question 问学生；kind=evaluated 时给出诊断，
        suggest_next_tier 是建议下一档，feedback_due 为 true 时问题后反馈。
        """
        return svc.record_attempt(check_id, answer, verdict)

    @tool(WRITES)
    def record_feedback(check_id: str, rating: Literal["useful", "not_useful", "too_detailed"],
                        note: str = "") -> dict[str, Any]:
        """记录学生对这道题的反馈：useful 有用，not_useful 没用，too_detailed 太抠细节。"""
        return svc.record_feedback(check_id, rating, note)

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

    @tool(READ_ONLY)
    def export_stats(since: str = "") -> dict[str, Any]:
        """匿名统计：按周的检验次数、通过率、复检通过率、使用天数、好题比例。since 是 ISO 日期（可选）。"""
        return svc.export_stats(since)

    return mcp


def main() -> None:
    """用 stdio 启动 MCP 服务（`lab-study mcp` 会调用它）。"""

    start_background_check(default_ledger_path().parent)
    build_server().run(transport="stdio", show_banner=False)  # 横幅会混进宿主日志
