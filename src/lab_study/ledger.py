"""掌握账本：跨会话记住学生学过什么、懂到第几档、哪些该复核。

账本是一个 SQLite 文件，默认放在 `~/.lab-study/ledger.sqlite`。
sqlite3 是 Python 自带的标准库，学生不用装数据库，也不用配置。
Claude Code 和 Codex 用的是同一份账本，因为都放在用户目录下。

五张表来自旧 `web_app.py` 的 `Registry`（`workspace_id` 换成 `repo_id`），另加一张偏好表：

| 表 | 一行是什么 |
|---|---|
| `repos` | 一个仓库。键是 `repo_identity` 算出的仓库标识 |
| `routes`、`route_steps` | 宿主模型挑好、学生确认过的个人路线，以及每一步的完成情况 |
| `checks` | 一道检验题，整道题（含隐藏评分标准）以 JSON 存在 `check_json` |
| `check_attempts` | 每次回答的原文和结果（追问或出结论） |
| `mastery_records` | 每个概念一条：最近一次的结果，以及**已通过的最高档** |
| `preferences` | 学生的个人偏好，目前只有提问风格（`style`），跨仓库通用 |

**为什么记“已通过的最高档”。** 第 2 档讲得清不代表扛得住第 3 档的追问。
账本记住最高档，下次就能推荐“该挑战第几档”，而不是从头问起。

**代码改了怎么办。** 每条记录都挂着锚点（见 `anchors.py`）。读记录时对照现在的代码：
只是挪了位置（`relocated`）就顺手把行号改对；内容变了（`drifted`）的“已掌握”显示为 `drifted_review`，提醒复核。

| 旧（`web_app.py` 的 `Registry`） | 新 |
|---|---|
| `workspaces` 按本地路径识别 | `repos` 按 git 远程地址识别（`repo_identity`） |
| `learning_plans`、`learning_steps` | `routes`、`route_steps`（去掉 Mermaid 等可重新生成的字段） |
| `practice_challenges` 拆成十几列 | `checks` 整道题存一份 JSON，靠 `Check.from_dict` 读回 |
| `practice_attempts` | `check_attempts` |
| `mastery_records` | 同名，新增 `tier`、`passed_tier`、`missing_json`，去掉 `title`、`rationale` |
| `finalize_challenge_and_upsert_mastery` | `record_answer` |
| `_format_mastery_row` | `_format_mastery` |
| `list_mastery_records`（行号自愈） | `list_mastery` |
| `override_mastery_record` 按 `record_id` | `override_mastery` 按 `concept_key` |
| 线程、问答记录、设置、面试表 | 删除，只服务旧工作台 |
| （无） | `study_status`、`record_feedback`、`export_stats`、`get_style`、`set_style` |
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from .anchors import SmartAnchor, resolve_anchor_drift, validate_anchor
from .checks import MASTERY_SCORE, TIERS, Check

DEFAULT_LEDGER_PATH = Path.home() / ".lab-study" / "ledger.sqlite"
SCHEMA_VERSION = 2  # 2：新增 preferences 表
ROUTE_LAYERS = ("overview", "deep_dive")
FEEDBACK_RATINGS = ("useful", "not_useful", "too_detailed")
FEEDBACK_EVERY = 3  # 每出结论 3 道题，提醒问一次题后反馈
FEEDBACK_LABELS = {"useful": "有用", "not_useful": "没用", "too_detailed": "太抠细节"}
FEEDBACK_WINDOW = 5  # 开场看最近几条反馈，从中挑出“没用 / 太抠细节”提醒宿主调整出题
STYLES = {  # 提问风格：只改说话方式，不改档位、评分、追问和线索的规则
    "mentor": "带教导师",
    "friendly_interviewer": "友善面试官",
    "pressure_interviewer": "压力面试官",
    "peer_review": "同事讨论",
}
DEFAULT_STYLE = "mentor"
STATUS_SUMMARY_LIMIT = 1500  # study_status 摘要的最大字数

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    repo_id TEXT PRIMARY KEY,
    last_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routes (
    route_id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    goal TEXT NOT NULL,
    focus TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS route_steps (
    step_id TEXT PRIMARY KEY,
    route_id TEXT NOT NULL REFERENCES routes(route_id) ON DELETE CASCADE,
    step_order INTEGER NOT NULL,
    layer TEXT NOT NULL,
    title TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    concept_key TEXT NOT NULL,
    path TEXT NOT NULL,
    symbol TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    check_id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    concept_key TEXT NOT NULL,
    route_id TEXT,
    step_id TEXT,
    tier INTEGER NOT NULL,
    question_type TEXT NOT NULL,
    status TEXT NOT NULL,
    score INTEGER,
    check_json TEXT NOT NULL,
    feedback_rating TEXT,
    feedback_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS check_attempts (
    attempt_id TEXT PRIMARY KEY,
    check_id TEXT NOT NULL REFERENCES checks(check_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    answer TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mastery_records (
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    concept_key TEXT NOT NULL,
    status TEXT NOT NULL,
    score INTEGER NOT NULL,
    tier INTEGER NOT NULL,
    passed_tier INTEGER NOT NULL DEFAULT 0,
    strengths_json TEXT NOT NULL DEFAULT '[]',
    missing_json TEXT NOT NULL DEFAULT '[]',
    confusions_json TEXT NOT NULL DEFAULT '[]',
    path TEXT NOT NULL,
    symbol TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    manual_override INTEGER NOT NULL DEFAULT 0,
    override_note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (repo_id, concept_key)
);
CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routes_repo ON routes(repo_id, active);
CREATE INDEX IF NOT EXISTS idx_steps_route ON route_steps(route_id, step_order);
CREATE INDEX IF NOT EXISTS idx_checks_repo ON checks(repo_id, created_at);
"""


def default_ledger_path() -> Path:
    """账本位置：环境变量 `LAB_STUDY_HOME` 指定的目录，否则 `~/.lab-study/`。"""

    home = os.environ.get("LAB_STUDY_HOME", "").strip()
    return Path(home).expanduser() / "ledger.sqlite" if home else DEFAULT_LEDGER_PATH


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def concept_key(anchor: SmartAnchor) -> str:
    """概念统一写成 `path::symbol`，例如 `train.py::main`。"""

    return f"{anchor.path}::{anchor.symbol}"


# ---------------------------------------------------------------- 仓库标识

def _git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def normalize_remote_url(url: str) -> str:
    """把 git 远程地址规范成 `主机/路径`，例如 `github.com/lab/foo`。

    https、ssh、`git@host:path` 三种写法得到同一个结果；地址里的账号和令牌会被丢掉，不会存进账本。
    本地路径形式的远程地址返回空字符串（不能用来跨机器识别仓库）。
    """

    text = url.strip()
    scheme = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text)
    if scheme:
        host, _, path = text[scheme.end():].partition("/")
    elif re.match(r"^[^/\\]+:", text) and not re.match(r"^[A-Za-z]:[\\/]", text):
        host, _, path = text.partition(":")  # scp 写法：git@github.com:lab/foo.git
    else:
        return ""
    host = host.rsplit("@", 1)[-1].split(":")[0].lower()  # 去掉账号、令牌和端口
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    return f"{host}/{path}" if host and path else ""


def repo_identity(root: str | Path) -> str:
    """仓库标识：优先 origin 远程地址；没有就用首个提交的哈希；再没有就用绝对路径。

    这样同一个仓库换了本地路径、或者在另一台电脑重新克隆，账本都能对上。
    """

    root = Path(root).resolve()
    remote = normalize_remote_url(_git(root, "config", "--get", "remote.origin.url"))
    if remote:
        return remote
    first_commits = sorted(_git(root, "rev-list", "--max-parents=0", "HEAD").split())
    if first_commits:
        return f"commit:{first_commits[0]}"
    return f"path:{root.as_posix()}"


# ---------------------------------------------------------------- 账本

def _anchor_from_row(row: Mapping[str, Any]) -> SmartAnchor:
    return SmartAnchor(
        path=row["path"],
        symbol=row["symbol"],
        start_line=int(row["start_line"]),
        end_line=int(row["end_line"]),
        content_hash=row["content_hash"],
    )


def _anchor_info(row: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    """读出锚点；给了 root 就顺带做漂移检查。"""

    anchor = _anchor_from_row(row)
    if root is None:
        return {**anchor.to_dict(), "anchor_status": "exact", "drifted": False, "relocated": False, "drift_reason": ""}
    return resolve_anchor_drift(root, anchor).to_dict()


def _recommended_tier(status: str, tier: int, passed_tier: int, drifted: bool) -> int | None:
    """下次建议问第几档：代码变了就复核已通过的档；上次没过就重来这一档；否则挑战下一档。"""

    if drifted and passed_tier:
        return passed_tier
    if status != "mastered":
        return tier
    return passed_tier + 1 if passed_tier < max(TIERS) else None


def _format_mastery(row: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    info = _anchor_info(row, root)
    status = row["status"]
    passed_tier = int(row["passed_tier"])
    return {
        "concept_key": row["concept_key"],
        "status": status,
        # 已掌握、但代码在那之后改了：显示为待复核。
        "effective_status": "drifted_review" if info["drifted"] and status == "mastered" else status,
        "score": int(row["score"]),
        "tier": int(row["tier"]),
        "passed_tier": passed_tier,
        "recommended_tier": _recommended_tier(status, int(row["tier"]), passed_tier, info["drifted"]),
        "strengths": json.loads(row["strengths_json"]),
        "missing_points": json.loads(row["missing_json"]),
        "confusions": json.loads(row["confusions_json"]),
        "manual_override": bool(row["manual_override"]),
        "override_note": row["override_note"],
        **info,
        "updated_at": row["updated_at"],
    }


def _next_passed_tier(passed_tier: int, tier: int, mastered: bool) -> int:
    """这次在第 `tier` 档的结果，怎么改“已通过的最高档”。

    - 通过：最高档至少是这一档。
    - 没通过一个已经通过过的档：说明退步了，最高档降到这一档的下一级。
    - 没通过更高的档：之前通过的档不受影响。
    """

    if mastered:
        return max(passed_tier, tier)
    return min(passed_tier, tier - 1)


class Ledger:
    """账本的全部读写。每个方法自己开关连接，Claude Code 和 Codex 同时写也不会互相卡死。"""

    def __init__(self, path: str | Path = DEFAULT_LEDGER_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")  # 允许一边读一边写
            db.executescript(SCHEMA)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(str(self.path), timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    # ---------------------------------------------------------------- 仓库

    def register_repo(self, root: str | Path) -> str:
        """登记仓库（已有就更新最近使用的路径），返回 `repo_id`。"""

        root = Path(root).resolve()
        repo_id = repo_identity(root)
        now = utc_now()
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO repos(repo_id, last_path, created_at, last_used_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(repo_id) DO UPDATE SET last_path = excluded.last_path, last_used_at = excluded.last_used_at
                """,
                (repo_id, root.as_posix(), now, now),
            )
        return repo_id

    # ---------------------------------------------------------------- 路线

    def save_route(self, repo_id: str, route: Mapping[str, Any], steps: list[Mapping[str, Any]]) -> dict[str, Any]:
        """保存一条个人路线，并设为当前路线（旧路线保留，但不再是当前）。

        `steps` 的每一项：`title`、`layer`（`overview` 全貌 / `deep_dive` 深挖）、`note`（可选）、
        `anchor`（已经过符号门禁的 `SmartAnchor`）。
        """

        if not steps:
            raise ValueError("路线至少要有一步。")
        for step in steps:
            if step.get("layer") not in ROUTE_LAYERS:
                raise ValueError(f"layer 只能是 {'、'.join(ROUTE_LAYERS)}。")
            if not isinstance(step.get("anchor"), SmartAnchor):
                raise ValueError("每一步都要带通过符号门禁的锚点。")
        route_id = str(uuid.uuid4())
        now = utc_now()
        with self._connect() as db:
            db.execute("UPDATE routes SET active = 0 WHERE repo_id = ?", (repo_id,))
            db.execute(
                "INSERT INTO routes(route_id, repo_id, goal, focus, level, summary, active, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                (route_id, repo_id, str(route.get("goal") or "overview"), str(route.get("focus") or ""),
                 str(route.get("level") or ""), str(route.get("summary") or "")[:500], now),
            )
            for order, step in enumerate(steps, start=1):
                anchor: SmartAnchor = step["anchor"]
                db.execute(
                    """
                    INSERT INTO route_steps(step_id, route_id, step_order, layer, title, note, concept_key,
                        path, symbol, start_line, end_line, content_hash, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (str(uuid.uuid4()), route_id, order, step["layer"], str(step.get("title") or concept_key(anchor))[:200],
                     str(step.get("note") or "")[:500], concept_key(anchor), anchor.path, anchor.symbol,
                     anchor.start_line, anchor.end_line, anchor.content_hash, now),
                )
        return {"route_id": route_id, "steps": len(steps)}

    def _route_view(self, db: sqlite3.Connection, route: sqlite3.Row, root: Path) -> dict[str, Any]:
        rows = db.execute("SELECT * FROM route_steps WHERE route_id = ? ORDER BY step_order", (route["route_id"],)).fetchall()
        steps = []
        for row in rows:
            info = _anchor_info(row, root)
            if info["relocated"] and not info["drifted"]:  # 只是挪了位置：顺手把行号改对
                db.execute(
                    "UPDATE route_steps SET symbol = ?, start_line = ?, end_line = ? WHERE step_id = ?",
                    (info["symbol"], info["start_line"], info["end_line"], row["step_id"]),
                )
            steps.append({
                "step_id": row["step_id"],
                "order": row["step_order"],
                "layer": row["layer"],
                "title": row["title"],
                "note": row["note"],
                "concept_key": row["concept_key"],
                "status": row["status"],
                **info,
            })
        completed = sum(step["status"] == "completed" for step in steps)
        return {
            "route_id": route["route_id"],
            "goal": route["goal"],
            "focus": route["focus"],
            "level": route["level"],
            "summary": route["summary"],
            "active": bool(route["active"]),
            "created_at": route["created_at"],
            "completed": completed,
            "total": len(steps),
            "drifted_steps": sum(step["drifted"] for step in steps),
            "next_step": next((step for step in steps if step["status"] != "completed"), None),
            "steps": steps,
        }

    def active_route(self, repo_id: str, root: str | Path) -> dict[str, Any] | None:
        with self._connect() as db:
            route = db.execute("SELECT * FROM routes WHERE repo_id = ? AND active = 1", (repo_id,)).fetchone()
            return self._route_view(db, route, Path(root)) if route else None

    def get_step(self, repo_id: str, step_id: str) -> dict[str, Any]:
        """按 `step_id` 取路线的一步（只认这个仓库的路线），用于“按路线步骤出题”。"""

        with self._connect() as db:
            row = db.execute(
                "SELECT route_steps.* FROM route_steps JOIN routes USING (route_id) WHERE step_id = ? AND repo_id = ?",
                (step_id, repo_id),
            ).fetchone()
        if row is None:
            raise ValueError(f"这个仓库的路线里没有步骤 {step_id}。")
        return {"step_id": row["step_id"], "title": row["title"], "layer": row["layer"],
                "concept_key": row["concept_key"], **_anchor_from_row(row).to_dict()}

    def list_routes(self, repo_id: str, root: str | Path) -> list[dict[str, Any]]:
        """所有个人路线（当前路线在前），每条带进度和漂移步数，不带步骤明细。"""

        with self._connect() as db:
            routes = db.execute(
                "SELECT * FROM routes WHERE repo_id = ? ORDER BY active DESC, created_at DESC", (repo_id,)
            ).fetchall()
            views = [self._route_view(db, route, Path(root)) for route in routes]
        return [{k: v for k, v in view.items() if k not in ("steps", "next_step")} for view in views]

    # ---------------------------------------------------------------- 检验

    def save_check(self, repo_id: str, check: Check, *, step_id: str | None = None) -> str:
        """保存一道新出的题，返回 `check_id`。给了 `step_id` 时，这道题通过会把路线的这一步打勾。"""

        route_id = None
        with self._connect() as db:
            if step_id:
                found = db.execute(
                    "SELECT routes.route_id FROM route_steps JOIN routes USING (route_id)"
                    " WHERE step_id = ? AND repo_id = ?",
                    (step_id, repo_id),
                ).fetchone()
                if found is None:
                    raise ValueError(f"这个仓库的路线里没有步骤 {step_id}。")
                route_id = found["route_id"]
            check_id = str(uuid.uuid4())
            now = utc_now()
            db.execute(
                """
                INSERT INTO checks(check_id, repo_id, concept_key, route_id, step_id, tier, question_type,
                    status, check_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (check_id, repo_id, concept_key(check.anchor), route_id, step_id, check.tier, check.question_type,
                 check.status, json.dumps(check.to_dict(), ensure_ascii=False), now, now),
            )
        return check_id

    def load_check(self, check_id: str) -> Check:
        with self._connect() as db:
            row = db.execute("SELECT check_json FROM checks WHERE check_id = ?", (check_id,)).fetchone()
        if row is None:
            raise KeyError(f"找不到检验题 {check_id}。")
        return Check.from_dict(json.loads(row["check_json"]))

    def update_check(self, check_id: str, check: Check) -> None:
        """题目状态变了（比如用了一级线索）之后存回去。"""

        with self._connect() as db:
            db.execute(
                "UPDATE checks SET status = ?, check_json = ?, updated_at = ? WHERE check_id = ?",
                (check.status, json.dumps(check.to_dict(), ensure_ascii=False), utc_now(), check_id),
            )

    def record_answer(self, check_id: str, check: Check, answer: str, outcome: Mapping[str, Any]) -> dict[str, Any]:
        """记下一次回答。`outcome` 是 `Check.submit` 的返回值。

        出结论时：更新掌握记录（含已通过的最高档），通过了还会把对应的路线步骤打勾。
        返回更新后的掌握记录（追问时为 None）和 `feedback_due`（该不该问题后反馈）。
        """

        now = utc_now()
        evaluated = outcome.get("kind") == "evaluated"
        diagnosis = dict(outcome.get("diagnosis") or {}) if evaluated else {}
        with self._connect() as db:
            meta = db.execute("SELECT repo_id, step_id FROM checks WHERE check_id = ?", (check_id,)).fetchone()
            if meta is None:
                raise KeyError(f"找不到检验题 {check_id}。")
            db.execute(
                "INSERT INTO check_attempts(attempt_id, check_id, kind, answer, response_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), check_id, str(outcome.get("kind")), answer,
                 json.dumps(dict(outcome), ensure_ascii=False), now),
            )
            db.execute(
                "UPDATE checks SET status = ?, score = ?, check_json = ?, updated_at = ? WHERE check_id = ?",
                (check.status, diagnosis.get("score"), json.dumps(check.to_dict(), ensure_ascii=False), now, check_id),
            )
            if not evaluated:
                return {"mastery": None, "feedback_due": False}

            mastered = int(diagnosis["score"]) >= MASTERY_SCORE
            key = concept_key(check.anchor)
            old = db.execute(
                "SELECT passed_tier FROM mastery_records WHERE repo_id = ? AND concept_key = ?", (meta["repo_id"], key)
            ).fetchone()
            passed_tier = _next_passed_tier(int(old["passed_tier"]) if old else 0, check.tier, mastered)
            self._upsert_mastery(db, meta["repo_id"], key, check.anchor, {
                "status": "mastered" if mastered else "needs_review",
                "score": int(diagnosis["score"]),
                "tier": check.tier,
                "passed_tier": passed_tier,
                "strengths_json": json.dumps(diagnosis.get("strengths") or [], ensure_ascii=False),
                "missing_json": json.dumps(diagnosis.get("missing_points") or [], ensure_ascii=False),
                "confusions_json": json.dumps(diagnosis.get("confused_concepts") or [], ensure_ascii=False),
            }, now)
            if mastered and meta["step_id"]:
                db.execute(
                    "UPDATE route_steps SET status = 'completed', updated_at = ? WHERE step_id = ?",
                    (now, meta["step_id"]),
                )
            row = db.execute(
                "SELECT * FROM mastery_records WHERE repo_id = ? AND concept_key = ?", (meta["repo_id"], key)
            ).fetchone()
            due = self._feedback_due(db, meta["repo_id"])
        return {"mastery": _format_mastery(row, None), "feedback_due": due}

    @staticmethod
    def _upsert_mastery(db: sqlite3.Connection, repo_id: str, key: str, anchor: SmartAnchor,
                        fields: Mapping[str, Any], now: str) -> None:
        """写一条掌握记录。重新检验会清掉手动纠正的标记：以最新一次检验为准。"""

        db.execute(
            """
            INSERT INTO mastery_records(repo_id, concept_key, status, score, tier, passed_tier, strengths_json,
                missing_json, confusions_json, path, symbol, start_line, end_line, content_hash,
                manual_override, override_note, updated_at)
            VALUES (:repo_id, :key, :status, :score, :tier, :passed_tier, :strengths_json, :missing_json,
                :confusions_json, :path, :symbol, :start_line, :end_line, :content_hash, 0, '', :now)
            ON CONFLICT(repo_id, concept_key) DO UPDATE SET
                status = excluded.status, score = excluded.score, tier = excluded.tier,
                passed_tier = excluded.passed_tier, strengths_json = excluded.strengths_json,
                missing_json = excluded.missing_json, confusions_json = excluded.confusions_json,
                path = excluded.path, symbol = excluded.symbol, start_line = excluded.start_line,
                end_line = excluded.end_line, content_hash = excluded.content_hash,
                manual_override = 0, override_note = '', updated_at = excluded.updated_at
            """,
            {"repo_id": repo_id, "key": key, **fields, **anchor.to_dict(), "now": now},
        )

    # ---------------------------------------------------------------- 题后反馈

    @staticmethod
    def _feedback_due(db: sqlite3.Connection, repo_id: str) -> bool:
        """上一次反馈之后，又出结论了 FEEDBACK_EVERY 道题，就该问一次。"""

        rows = db.execute(
            "SELECT feedback_rating FROM checks WHERE repo_id = ? AND status = 'evaluated' ORDER BY rowid DESC",
            (repo_id,),
        ).fetchall()
        since_last = 0
        for row in rows:
            if row["feedback_rating"]:
                break
            since_last += 1
        return since_last >= FEEDBACK_EVERY

    def record_feedback(self, check_id: str, rating: str, note: str = "") -> None:
        if rating not in FEEDBACK_RATINGS:
            raise ValueError(f"rating 只能是 {'、'.join(FEEDBACK_RATINGS)}。")
        with self._connect() as db:
            updated = db.execute(
                "UPDATE checks SET feedback_rating = ?, feedback_note = ? WHERE check_id = ?",
                (rating, note.strip()[:300], check_id),
            ).rowcount
        if not updated:
            raise KeyError(f"找不到检验题 {check_id}。")

    def recent_negative_feedback(self, repo_id: str) -> list[dict[str, Any]]:
        """最近 FEEDBACK_WINDOW 条反馈里，学生说“没用”或“太抠细节”的那几条（新的在前）。

        只看最近几条：学生后来又说“有用”，说明出题已经调整过来，旧的不满就不再提。
        """

        with self._connect() as db:
            rows = db.execute(
                "SELECT concept_key, tier, question_type, feedback_rating, feedback_note FROM checks"
                " WHERE repo_id = ? AND feedback_rating IS NOT NULL ORDER BY rowid DESC LIMIT ?",
                (repo_id, FEEDBACK_WINDOW),
            ).fetchall()
        return [
            {"concept_key": row["concept_key"], "tier": int(row["tier"]), "question_type": row["question_type"],
             "rating": row["feedback_rating"], "note": row["feedback_note"]}
            for row in rows if row["feedback_rating"] != "useful"
        ]

    # ---------------------------------------------------------------- 提问风格

    def get_style(self) -> dict[str, Any]:
        """学生选的提问风格；没选过时是默认的带教导师。"""

        with self._connect() as db:
            row = db.execute("SELECT value FROM preferences WHERE key = 'style'").fetchone()
        style = row["value"] if row and row["value"] in STYLES else DEFAULT_STYLE
        return {"style": style, "label": STYLES[style], "chosen": bool(row)}

    def set_style(self, style: str) -> dict[str, Any]:
        if style not in STYLES:
            raise ValueError(f"style 只能是 {'、'.join(f'{k}（{v}）' for k, v in STYLES.items())}。")
        with self._connect() as db:
            db.execute(
                "INSERT INTO preferences(key, value, updated_at) VALUES ('style', ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (style, utc_now()),
            )
        return self.get_style()

    # ---------------------------------------------------------------- 掌握记录

    def list_mastery(self, repo_id: str, root: str | Path, *, concept_keys: list[str] | None = None,
                     paths: list[str] | None = None) -> list[dict[str, Any]]:
        """掌握记录（最近更新的在前），带漂移检查。只是挪了位置的记录，顺手把行号改对。"""

        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM mastery_records WHERE repo_id = ? ORDER BY updated_at DESC", (repo_id,)
            ).fetchall()
            items = []
            for row in rows:
                if concept_keys and row["concept_key"] not in concept_keys:
                    continue
                if paths and row["path"] not in paths:
                    continue
                item = _format_mastery(row, Path(root))
                if item["relocated"] and not item["drifted"]:
                    db.execute(
                        "UPDATE mastery_records SET symbol = ?, start_line = ?, end_line = ?"
                        " WHERE repo_id = ? AND concept_key = ?",
                        (item["symbol"], item["start_line"], item["end_line"], repo_id, row["concept_key"]),
                    )
                items.append(item)
        return items

    def override_mastery(self, repo_id: str, key: str, status: str, root: str | Path, *, note: str = "",
                         tier: int | None = None) -> dict[str, Any] | None:
        """学生手动纠正一条记录，比如“这个我其实懂”或“这个我其实没懂”。没有这条记录时返回 None。

        改成已掌握时，锚点按现在的代码重新定位：学生确认的是现在这版代码。
        `tier` 是纠正针对的档，默认是上次检验的那一档。
        """

        if status not in ("mastered", "needs_review"):
            raise ValueError("status 只能是 mastered 或 needs_review。")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM mastery_records WHERE repo_id = ? AND concept_key = ?", (repo_id, key)
            ).fetchone()
            if row is None:
                return None
            tier = int(row["tier"]) if tier is None else tier
            if tier not in TIERS:
                raise ValueError("tier 只能是 1、2 或 3。")
            mastered = status == "mastered"
            anchor = _anchor_from_row(row)
            if mastered:
                anchor = validate_anchor(root, row["path"], row["symbol"], strict_symbol=True) or anchor
            db.execute(
                """
                UPDATE mastery_records SET status = ?, score = ?, tier = ?, passed_tier = ?,
                    start_line = ?, end_line = ?, content_hash = ?,
                    manual_override = 1, override_note = ?, updated_at = ?
                WHERE repo_id = ? AND concept_key = ?
                """,
                (status, max(MASTERY_SCORE, int(row["score"])) if mastered else min(2, int(row["score"])), tier,
                 _next_passed_tier(int(row["passed_tier"]), tier, mastered), anchor.start_line, anchor.end_line,
                 anchor.content_hash, note.strip()[:300], utc_now(), repo_id, key),
            )
            row = db.execute(
                "SELECT * FROM mastery_records WHERE repo_id = ? AND concept_key = ?", (repo_id, key)
            ).fetchone()
        return _format_mastery(row, Path(root))

    # ---------------------------------------------------------------- 汇总

    def study_status(self, repo_id: str, root: str | Path) -> dict[str, Any]:
        """开场用的进度：当前路线和下一步、提问风格、最近的负面反馈、最近 3 次检验、
        最多 5 个待复核概念、代码已变的概念数，外加一段摘要。"""

        route = self.active_route(repo_id, root)
        mastery = self.list_mastery(repo_id, root)
        with self._connect() as db:
            recent = [dict(row) for row in db.execute(
                "SELECT concept_key, tier, question_type, score, created_at FROM checks"
                " WHERE repo_id = ? AND status = 'evaluated' ORDER BY rowid DESC LIMIT 3",
                (repo_id,),
            ).fetchall()]
        needs_review = [m for m in mastery if m["effective_status"] != "mastered"][:5]
        drifted = sum(m["effective_status"] == "drifted_review" for m in mastery)
        style = self.get_style()
        feedback = self.recent_negative_feedback(repo_id)

        lines = []
        if route:
            nxt = route["next_step"]
            lines.append(f"当前路线（{route['goal']}{'：' + route['focus'] if route['focus'] else ''}）"
                         f"已完成 {route['completed']}/{route['total']} 步。")
            lines.append(f"下一步：{nxt['title']}（{nxt['concept_key']}）。" if nxt else "路线已全部完成。")
        else:
            lines.append("还没有保存路线。")
        lines.append(f"提问风格：{style['label']}{'' if style['chosen'] else '（默认，学生还没选过）'}。")
        for item in feedback:
            note = f"，原话：{item['note']}" if item["note"] else ""
            lines.append(f"题后反馈：{item['concept_key']} 第 {item['tier']} 档那题"
                         f"“{FEEDBACK_LABELS[item['rating']]}”{note}。这次出题要避开。")
        for item in recent:
            lines.append(f"最近检验：{item['concept_key']} 第 {item['tier']} 档 {item['score']} 分。")
        for item in needs_review:
            reason = "代码已演进" if item["effective_status"] == "drifted_review" else f"第 {item['tier']} 档待复核"
            confusion = "；".join(str(c.get("pair", "")) for c in item["confusions"] if isinstance(c, dict))
            lines.append(f"待复核：{item['concept_key']}（{reason}{'，混淆：' + confusion if confusion else ''}）。")
        if drifted:
            lines.append(f"有 {drifted} 个已掌握的概念，代码在检验之后改过。")
        return {
            "route": route and {k: v for k, v in route.items() if k != "steps"},
            "style": style,
            "recent_negative_feedback": feedback,
            "recent_checks": recent,
            "needs_review": needs_review,
            "drifted_count": drifted,
            "summary": "\n".join(lines)[:STATUS_SUMMARY_LIMIT],
        }

    def export_stats(self, since: str | None = None) -> dict[str, Any]:
        """匿名统计，用来判断这个工具有没有用。只有次数和比例，不含代码、概念名和回答原文。"""

        with self._connect() as db:
            rows = db.execute(
                "SELECT repo_id, concept_key, score, feedback_rating, created_at FROM checks"
                " WHERE status = 'evaluated' AND created_at >= ? ORDER BY rowid",
                (since or "",),
            ).fetchall()
        weekly: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        seen: set[tuple[str, str]] = set()
        recheck = [0, 0]  # [通过数, 总数]：同一个概念第二次及以后的检验
        for row in rows:
            passed = int(row["score"]) >= MASTERY_SCORE
            week = datetime.fromisoformat(row["created_at"]).strftime("%G-W%V")
            weekly[week][0] += 1
            weekly[week][1] += passed
            key = (row["repo_id"], row["concept_key"])
            if key in seen:
                recheck[0] += passed
                recheck[1] += 1
            seen.add(key)
        feedback = Counter(row["feedback_rating"] for row in rows if row["feedback_rating"])
        total = len(rows)
        return {
            "checks": total,
            "pass_rate": round(sum(w[1] for w in weekly.values()) / total, 3) if total else None,
            "recheck_pass_rate": round(recheck[0] / recheck[1], 3) if recheck[1] else None,
            "active_days": len({row["created_at"][:10] for row in rows}),
            "weekly": [{"week": w, "checks": c, "passed": p} for w, (c, p) in sorted(weekly.items())],
            "feedback": dict(feedback),
            "useful_ratio": round(feedback["useful"] / sum(feedback.values()), 3) if feedback else None,
        }
