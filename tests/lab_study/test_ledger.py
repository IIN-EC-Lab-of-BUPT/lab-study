"""ledger.py 的离线测试：仓库标识、按档记录掌握情况、路线进度、漂移、手动纠正、反馈和统计。"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from lab_study.anchors import validate_anchor
from lab_study.checks import Check, start_check
from lab_study.ledger import Ledger, normalize_remote_url, repo_identity

STORE_SOURCE = (
    "import sqlite3\n\n"
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        if not name:\n"
    "            raise ValueError('empty')\n"
    "        with self.lock:\n"
    "            return self.write(name)\n"
)
SERVICE_SOURCE = "from store import StateStore\n\ndef handle(name):\n    return StateStore().save(name)\n"
TRADEOFF_RUBRIC = {"must_cover_points": ["用锁而不是队列：实现简单，代价是并发写入要排队"]}
KEY = "store.py::StateStore.save"


def verdict(score, ambiguous=False, probe=""):
    return {"score": score, "ambiguous": ambiguous, "probe_question": probe,
            "strengths": ["讲到了锁"], "missing_points": ["没讲空名字"]}


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "repo"
        self.root.mkdir()
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")
        (self.root / "service.py").write_text(SERVICE_SOURCE, encoding="utf-8")
        self.ledger = Ledger(base / "home" / "ledger.sqlite")
        self.repo_id = self.ledger.register_repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def answer(self, score, tier=2, step_id=None, **kwargs):
        """出一道题、存进账本、作答一次，返回 (check_id, record_answer 的结果)。"""

        if tier == 3:
            kwargs.setdefault("rubric", TRADEOFF_RUBRIC)
        check = start_check(self.root, "store.py", "StateStore.save", tier, **kwargs)
        check_id = self.ledger.save_check(self.repo_id, check, step_id=step_id)
        outcome = check.submit("我的回答", verdict(score))
        return check_id, self.ledger.record_answer(check_id, check, "我的回答", outcome)

    def mastery(self):
        return self.ledger.list_mastery(self.repo_id, self.root)[0]


class RepoIdentityTest(unittest.TestCase):
    def test_normalize_remote_url(self):
        cases = {
            "https://github.com/lab/foo.git": "github.com/lab/foo",
            "https://user:ghp_secret@GitHub.com/lab/foo.git/": "github.com/lab/foo",  # 令牌不能进账本
            "git@github.com:lab/foo.git": "github.com/lab/foo",
            "ssh://git@gitlab.lab.edu:2222/group/foo": "gitlab.lab.edu/group/foo",
            "D:/repos/foo": "",
            "/srv/git/foo.git": "",
            "file:///srv/git/foo.git": "",
            "": "",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(normalize_remote_url(url), expected)

    def test_plain_directory_falls_back_to_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(repo_identity(tmp), f"path:{Path(tmp).resolve().as_posix()}")

    @unittest.skipUnless(shutil.which("git"), "需要 git")
    def test_git_remote_wins_over_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "remote", "add", "origin", "git@github.com:lab/foo.git"], check=True)
            self.assertEqual(repo_identity(tmp), "github.com/lab/foo")


class RepoTest(LedgerTestCase):
    def test_register_is_idempotent(self):
        self.assertEqual(self.ledger.register_repo(self.root), self.repo_id)


class TierTest(LedgerTestCase):
    def test_passing_tier_one_recommends_tier_two(self):
        _, result = self.answer(4, tier=1)
        record = result["mastery"]
        self.assertEqual((record["status"], record["tier"], record["passed_tier"]), ("mastered", 1, 1))
        self.assertEqual(record["recommended_tier"], 2)
        self.assertEqual(record["missing_points"], ["没讲空名字"])

    def test_failing_a_higher_tier_keeps_lower_tiers(self):
        self.answer(4, tier=2)
        record = self.answer(2, tier=3)[1]["mastery"]
        self.assertEqual((record["status"], record["passed_tier"], record["recommended_tier"]), ("needs_review", 2, 3))

    def test_failing_a_passed_tier_lowers_it(self):
        self.answer(5, tier=3)
        record = self.answer(2, tier=2)[1]["mastery"]
        self.assertEqual((record["passed_tier"], record["recommended_tier"]), (1, 2))

    def test_all_tiers_passed_recommends_nothing(self):
        self.assertIsNone(self.answer(5, tier=3)[1]["mastery"]["recommended_tier"])


class CheckStorageTest(LedgerTestCase):
    def test_probe_is_recorded_without_touching_mastery(self):
        check = start_check(self.root, "store.py", "StateStore.save")
        check_id = self.ledger.save_check(self.repo_id, check)
        outcome = check.submit("好像是存东西", verdict(3, ambiguous=True, probe="存之前检查了什么？"))
        result = self.ledger.record_answer(check_id, check, "好像是存东西", outcome)
        self.assertEqual(result, {"mastery": None, "feedback_due": False})
        self.assertEqual(self.ledger.list_mastery(self.repo_id, self.root), [])
        self.assertEqual(self.ledger.load_check(check_id).status, "probing")

    def test_load_check_keeps_hidden_rubric_and_hints(self):
        check = start_check(self.root, "store.py", "StateStore.save", 3, rubric=TRADEOFF_RUBRIC)
        check_id = self.ledger.save_check(self.repo_id, check)
        check.next_hint()
        self.ledger.update_check(check_id, check)
        restored = self.ledger.load_check(check_id)
        self.assertIsInstance(restored, Check)
        self.assertEqual((restored.tier, restored.hint_level_used), (3, 1))
        self.assertEqual(restored.rubric["must_cover_points"], TRADEOFF_RUBRIC["must_cover_points"])
        with self.assertRaises(KeyError):
            self.ledger.load_check("missing")


class RouteTest(LedgerTestCase):
    def save_route(self):
        steps = [
            {"title": "入口", "layer": "overview", "anchor": validate_anchor(self.root, "service.py", "handle")},
            {"title": "加锁写入", "layer": "deep_dive", "note": "面试会问并发写",
             "anchor": validate_anchor(self.root, "store.py", "StateStore.save")},
        ]
        return self.ledger.save_route(self.repo_id, {"goal": "overview"}, steps)["route_id"]

    def test_passing_a_linked_check_completes_the_step(self):
        self.save_route()
        route = self.ledger.active_route(self.repo_id, self.root)
        self.assertEqual((route["completed"], route["next_step"]["title"]), (0, "入口"))
        self.answer(4, step_id=route["steps"][1]["step_id"])
        self.answer(4, step_id=route["steps"][0]["step_id"], tier=1)
        route = self.ledger.active_route(self.repo_id, self.root)
        self.assertEqual((route["completed"], route["next_step"]), (2, None))

    def test_passing_without_a_step_id_also_completes_the_step(self):
        self.save_route()
        self.answer(4, tier=1)  # 直接出的题，没有关联路线步骤
        route = self.ledger.active_route(self.repo_id, self.root)
        self.assertEqual([step["status"] for step in route["steps"]], ["pending", "completed"])
        self.assertEqual(self.ledger.list_routes(self.repo_id, self.root)[0]["completed"], 1)
        self.assertIn("已完成 1/2 步", self.ledger.study_status(self.repo_id, self.root)["summary"])

    def test_failed_check_leaves_step_open(self):
        self.save_route()
        step_id = self.ledger.active_route(self.repo_id, self.root)["steps"][1]["step_id"]
        self.answer(2, step_id=step_id)
        self.assertEqual(self.ledger.active_route(self.repo_id, self.root)["completed"], 0)

    def test_new_route_becomes_active(self):
        first = self.save_route()
        second = self.save_route()
        routes = self.ledger.list_routes(self.repo_id, self.root)
        self.assertEqual([(r["route_id"], r["active"]) for r in routes], [(second, True), (first, False)])
        self.assertNotIn("steps", routes[0])

    def test_invalid_routes_and_steps_are_rejected(self):
        anchor = validate_anchor(self.root, "store.py", "StateStore.save")
        for steps in ([], [{"layer": "chapter", "anchor": anchor}], [{"layer": "overview", "anchor": {"path": "x"}}]):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                self.ledger.save_route(self.repo_id, {"goal": "overview"}, steps)
        check = start_check(self.root, "store.py", "StateStore.save")
        with self.assertRaises(ValueError):
            self.ledger.save_check(self.repo_id, check, step_id="missing")


class DriftTest(LedgerTestCase):
    def test_changed_code_turns_mastered_into_review(self):
        self.answer(4, tier=2)
        (self.root / "store.py").write_text(STORE_SOURCE.replace("raise ValueError('empty')", "return ''"), encoding="utf-8")
        record = self.mastery()
        self.assertEqual((record["status"], record["effective_status"]), ("mastered", "drifted_review"))
        self.assertEqual(record["recommended_tier"], 2)  # 复核已通过的那一档

    def test_moved_code_is_healed_in_place(self):
        self.answer(4)
        (self.root / "store.py").write_text("# 新增注释\n\n" + STORE_SOURCE, encoding="utf-8")
        first = self.mastery()
        self.assertEqual((first["anchor_status"], first["effective_status"], first["start_line"]), ("relocated", "mastered", 6))
        self.assertEqual(self.mastery()["anchor_status"], "exact")  # 行号已经写回账本


class OverrideTest(LedgerTestCase):
    def test_override_to_mastered_reanchors_to_current_code(self):
        self.answer(4)
        (self.root / "store.py").write_text(STORE_SOURCE.replace("raise ValueError('empty')", "return ''"), encoding="utf-8")
        record = self.ledger.override_mastery(self.repo_id, KEY, "mastered", self.root, note="对照新代码看懂了")
        self.assertEqual((record["effective_status"], record["manual_override"]), ("mastered", True))
        self.assertEqual(record["override_note"], "对照新代码看懂了")

    def test_override_to_review_lowers_passed_tier(self):
        self.answer(5, tier=2)
        record = self.ledger.override_mastery(self.repo_id, KEY, "needs_review", self.root, tier=1)
        self.assertEqual((record["status"], record["score"], record["passed_tier"]), ("needs_review", 2, 0))

    def test_new_check_clears_manual_flag(self):
        self.answer(2)
        self.ledger.override_mastery(self.repo_id, KEY, "mastered", self.root)
        self.assertFalse(self.answer(4)[1]["mastery"]["manual_override"])

    def test_override_rejects_bad_input(self):
        self.assertIsNone(self.ledger.override_mastery(self.repo_id, KEY, "mastered", self.root))
        self.answer(4)
        with self.assertRaises(ValueError):
            self.ledger.override_mastery(self.repo_id, KEY, "known", self.root)
        with self.assertRaises(ValueError):
            self.ledger.override_mastery(self.repo_id, KEY, "mastered", self.root, tier=4)


class FeedbackTest(LedgerTestCase):
    def test_feedback_is_due_every_three_checks(self):
        due = [self.answer(4)[1]["feedback_due"] for _ in range(3)]
        self.assertEqual(due, [False, False, True])
        check_id, _ = self.answer(4)
        self.ledger.record_feedback(check_id, "useful", "问到点子上了")
        self.assertFalse(self.answer(4)[1]["feedback_due"])

    def test_negative_feedback_is_shown_at_start_until_it_scrolls_out(self):
        check_id, _ = self.answer(4)
        self.ledger.record_feedback(check_id, "too_detailed", "问行号没意义")
        status = self.ledger.study_status(self.repo_id, self.root)
        self.assertEqual(status["recent_negative_feedback"][0]["rating"], "too_detailed")
        self.assertIn("“太抠细节”，原话：问行号没意义", status["summary"])
        for _ in range(5):  # 之后连着 5 题都说有用：旧的不满滑出窗口，不再提
            check_id, _ = self.answer(4)
            self.ledger.record_feedback(check_id, "useful")
        status = self.ledger.study_status(self.repo_id, self.root)
        self.assertEqual(status["recent_negative_feedback"], [])
        self.assertNotIn("太抠细节", status["summary"])

    def test_style_defaults_to_mentor_and_is_shared_across_repos(self):
        self.assertEqual(self.ledger.get_style(), {"style": "mentor", "label": "带教导师", "chosen": False})
        self.ledger.set_style("peer_review")
        reopened = Ledger(self.ledger.path)  # 新会话重新打开账本
        self.assertEqual(reopened.get_style()["label"], "同事讨论")
        with self.assertRaises(ValueError):
            self.ledger.set_style("strict")

    def test_feedback_rejects_bad_input(self):
        check_id, _ = self.answer(4)
        with self.assertRaises(ValueError):
            self.ledger.record_feedback(check_id, "great")
        with self.assertRaises(KeyError):
            self.ledger.record_feedback("missing", "useful")


class SummaryTest(LedgerTestCase):
    def test_study_status_mentions_next_step_and_reviews(self):
        anchor = validate_anchor(self.root, "store.py", "StateStore.save")
        self.ledger.save_route(self.repo_id, {"goal": "concept", "focus": "并发"},
                               [{"title": "加锁写入", "layer": "deep_dive", "anchor": anchor}])
        self.answer(2, tier=1)
        status = self.ledger.study_status(self.repo_id, self.root)
        self.assertEqual(len(status["recent_checks"]), 1)
        self.assertEqual(status["needs_review"][0]["concept_key"], KEY)
        self.assertIn("下一步：加锁写入", status["summary"])
        self.assertIn("第 1 档待复核", status["summary"])
        self.assertLessEqual(len(status["summary"]), 1500)

    def test_empty_ledger(self):
        status = self.ledger.study_status(self.repo_id, self.root)
        self.assertEqual((status["route"], status["drifted_count"]), (None, 0))
        self.assertIn("还没有保存路线", status["summary"])

    def test_export_stats_has_rates_but_no_content(self):
        self.answer(2)
        check_id, _ = self.answer(4)  # 同一个概念第二次检验，算复检
        self.ledger.record_feedback(check_id, "useful")
        stats = self.ledger.export_stats()
        self.assertEqual((stats["checks"], stats["pass_rate"], stats["recheck_pass_rate"]), (2, 0.5, 1.0))
        self.assertEqual((stats["active_days"], stats["useful_ratio"]), (1, 1.0))
        self.assertNotIn("store.py", json.dumps(stats, ensure_ascii=False))
        self.assertEqual(self.ledger.export_stats(since="2999-01-01")["checks"], 0)


if __name__ == "__main__":
    unittest.main()
