"""checks.py 的离线测试：出题、评分标准校验、线索、追问上限、要答案的处理。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lab_study.checks import (
    MAX_POINTS,
    MAX_PROBES,
    QUESTION_TYPES,
    TIER_QUESTION_TYPES,
    Check,
    CheckClosedError,
    baseline_check,
    extract_code_signals,
    normalize_rubric,
    offline_verdict,
    start_check,
    trivial_point_reason,
)

STORE_SOURCE = (
    "import sqlite3\n\n"
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        if not name:\n"
    "            raise ValueError('empty')\n"
    "        with self.lock:\n"
    "            return self.write(name)\n"
)
SERVICE_SOURCE = "from store import StateStore\n\ndef run(name):\n    return StateStore().save(name)\n"

GOOD_RUBRIC = {
    "must_cover_points": ["空名字在写入前被拒绝，防止脏数据进库", "写入在锁里完成，避免并发写冲突"],
    "key_terms": ["锁", "校验"],
    "progressive_hints": ["看 save 开头的判断", "看 with 语句包住了什么"],
}


def verdict(score, ambiguous=False, probe=""):
    return {"score": score, "ambiguous": ambiguous, "probe_question": probe, "strengths": ["讲到了锁"]}


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")
        (self.root / "service.py").write_text(SERVICE_SOURCE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, **kwargs) -> Check:
        return start_check(self.root, "store.py", "StateStore.save", **kwargs)


class SignalTest(unittest.TestCase):
    def test_extracts_calls_and_guards_from_indented_snippet(self):
        snippet = "    def save(self, name):\n        with self.lock:\n            return self.write(name)\n"
        calls, guards = extract_code_signals(snippet, "StateStore.save")
        self.assertEqual(calls, ["write"])
        self.assertEqual(guards, ["上下文管理（锁、文件、连接）"])


class BaselineTest(RepoTestCase):
    def test_baseline_rubric_is_grounded_in_real_code(self):
        check = baseline_check(self.root, "store.py", "StateStore.save")
        rubric = check.rubric
        self.assertEqual(rubric["target_anchor"]["symbol"], "StateStore.save")
        self.assertEqual(len(rubric["progressive_hints"]), 2)
        self.assertIn("write", rubric["key_terms"])
        self.assertIn("第 4–8 行", check.prompt)
        self.assertEqual(check.status, "open")

    def test_every_tier_and_question_type_has_its_own_prompt(self):
        prompts = {
            (tier, qtype): baseline_check(self.root, "store.py", "StateStore.save", tier, qtype).prompt
            for tier, qtypes in TIER_QUESTION_TYPES.items()
            for qtype in qtypes
        }
        self.assertEqual(len(set(prompts.values())), len(prompts))
        self.assertEqual({q for _, q in prompts}, set(QUESTION_TYPES) - {"knowledge"})  # 除了不分档的八股，每种题型都分到了某一档
        self.assertIn("service.py", prompts[(3, "change_impact")])  # 调用方要不要跟着改
        self.assertNotIn("第 4–8 行", prompts[(1, "locate_responsibility")])  # 第 1 档不扣细节

    def test_symbol_gate_and_unknown_question_type(self):
        with self.assertRaises(ValueError):
            baseline_check(self.root, "store.py", "StateStore.delete")
        with self.assertRaises(ValueError):
            baseline_check(self.root, "missing.py", "main")
        with self.assertRaises(ValueError):
            baseline_check(self.root, "store.py", "StateStore.save", 2, "recall_variable_name")


class TierTest(RepoTestCase):
    def test_default_question_type_per_tier(self):
        self.assertEqual(baseline_check(self.root, "store.py", "StateStore.save", 1).question_type, "locate_responsibility")
        self.assertEqual(baseline_check(self.root, "store.py", "StateStore.save").question_type, "explain_causality")

    def test_question_type_must_match_tier(self):
        with self.assertRaises(ValueError) as ctx:
            baseline_check(self.root, "store.py", "StateStore.save", 1, "design_tradeoff")
        self.assertIn("第 1 档", str(ctx.exception))
        for bad_tier in (0, 4, "2"):
            with self.subTest(tier=bad_tier), self.assertRaises(ValueError):
                baseline_check(self.root, "store.py", "StateStore.save", bad_tier)

    def test_tier_one_rubric_asks_for_role_not_details(self):
        rubric = baseline_check(self.root, "store.py", "StateStore.save", 1).rubric
        self.assertIn("负责什么", rubric["must_cover_points"][0])
        self.assertIn("service.py", rubric["must_cover_points"][1])

    def test_tier_three_requires_host_rubric_about_tradeoffs(self):
        with self.assertRaises(ValueError) as ctx:
            self.check(tier=3)
        self.assertIn("没有确定性基线", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.check(tier=3, rubric=GOOD_RUBRIC)  # 只讲了做法，没讲取舍
        self.assertIn("设计取舍", str(ctx.exception))
        check = self.check(tier=3, rubric={
            **GOOD_RUBRIC,
            "must_cover_points": ["用锁而不是队列：实现简单，代价是高并发时写入排队变慢"],
        })
        self.assertEqual((check.tier, check.question_type), (3, "design_tradeoff"))

    def test_passing_a_tier_suggests_the_next(self):
        diagnosis = self.check(tier=1).submit("它负责把名字存进库，被 service 调用", verdict(4))["diagnosis"]
        self.assertEqual((diagnosis["tier"], diagnosis["suggest_next_tier"]), (1, 2))
        self.assertIn("第 2 档", diagnosis["next_action"])
        self.assertIsNone(self.check(tier=1).submit("不清楚", verdict(2))["diagnosis"]["suggest_next_tier"])
        top = self.check(tier=3, rubric={**GOOD_RUBRIC, "must_cover_points": ["加锁的代价是并发写入会排队"]})
        self.assertIsNone(top.submit("讲清了取舍", verdict(5))["diagnosis"]["suggest_next_tier"])


class RubricTest(RepoTestCase):
    def test_host_rubric_replaces_baseline_but_anchor_stays_server_side(self):
        check = self.check(rubric={**GOOD_RUBRIC, "target_anchor": {"path": "evil.py"}}, prompt="讲讲 save 为什么要加锁")
        self.assertEqual(check.rubric["must_cover_points"], GOOD_RUBRIC["must_cover_points"])
        self.assertEqual(check.rubric["target_anchor"]["path"], "store.py")
        self.assertEqual(check.prompt, "讲讲 save 为什么要加锁")

    def test_missing_hints_and_terms_fall_back_to_baseline(self):
        check = self.check(rubric={"must_cover_points": GOOD_RUBRIC["must_cover_points"], "progressive_hints": ["只有一条"]})
        self.assertEqual(len(check.rubric["progressive_hints"]), 2)
        self.assertTrue(check.rubric["key_terms"])

    def test_trivial_points_are_rejected_with_reasons(self):
        for point, reason in (("`self.lock`", "标识符"), ("第 37 行", "行号"), ("L12-L18", "行号"), ("0.85", "数值"), ("锁", "太短")):
            with self.subTest(point=point):
                self.assertIn(reason, trivial_point_reason(point))
        self.assertEqual(trivial_point_reason("写入在锁里完成，避免并发写冲突"), "")
        with self.assertRaises(ValueError) as ctx:
            normalize_rubric({"must_cover_points": ["说明加锁的原因", "write"]}, baseline_check(self.root, "store.py", "StateStore.save").rubric)
        self.assertIn("「write」只是一个标识符", str(ctx.exception))

    def test_rubric_needs_at_least_one_point(self):
        with self.assertRaises(ValueError):
            self.check(rubric={"must_cover_points": []})


class HintTest(RepoTestCase):
    def test_at_most_two_hints(self):
        check = self.check(rubric=GOOD_RUBRIC)
        self.assertEqual(check.next_hint(), {"hint": "看 save 开头的判断", "level": 1, "hints_left": 1})
        self.assertEqual(check.next_hint()["level"], 2)
        with self.assertRaises(ValueError) as ctx:
            check.next_hint()
        self.assertIn("reveal_answer", str(ctx.exception))


class ProbeTest(RepoTestCase):
    def test_ambiguous_answers_get_at_most_two_probes(self):
        check = self.check(rubric=GOOD_RUBRIC)
        for expected_left in range(MAX_PROBES - 1, -1, -1):
            outcome = check.submit("好像是存数据？", verdict(2, ambiguous=True, probe="存之前做了什么检查？"))
            self.assertEqual(outcome, {"kind": "probe", "probe_question": "存之前做了什么检查？", "probes_left": expected_left})
            self.assertEqual(check.status, "probing")
        # 第 3 次仍然含糊，但追问次数用完，必须出结论。
        outcome = check.submit("还是不确定", verdict(2, ambiguous=True, probe="再想想？"))
        self.assertEqual(outcome["kind"], "evaluated")
        self.assertEqual(outcome["diagnosis"]["probes_used"], MAX_PROBES)
        self.assertEqual(len(check.conversation), 2 * MAX_PROBES + 1)

    def test_clear_answer_is_evaluated_immediately(self):
        check = self.check(rubric=GOOD_RUBRIC)
        outcome = check.submit("先校验名字非空，再在锁里写入，防止并发冲突", verdict(4))
        diagnosis = outcome["diagnosis"]
        self.assertEqual((diagnosis["score"], diagnosis["mastery_status"]), (4, "mastered"))
        self.assertEqual(diagnosis["review_anchor"]["symbol"], "StateStore.save")

    def test_low_score_without_confusions_gets_rubric_misconception(self):
        check = self.check()
        diagnosis = check.submit("它会保存名字", verdict(2))["diagnosis"]
        self.assertEqual(diagnosis["mastery_status"], "needs_review")
        self.assertEqual(len(diagnosis["confused_concepts"]), 1)

    def test_confusions_in_a_wrong_format_are_rejected_not_dropped(self):
        for bad in (["报错 vs 走默认值"], "报错 vs 走默认值", [{"clarification": "没写 pair"}]):
            with self.subTest(bad=bad):
                check = self.check()
                with self.assertRaisesRegex(ValueError, "confused_concepts"):
                    check.submit("它会保存名字", {**verdict(2), "confused_concepts": bad})
                self.assertEqual(check.status, "open")
                with self.assertRaisesRegex(ValueError, "common_misconceptions"):
                    self.check(rubric={**GOOD_RUBRIC, "common_misconceptions": bad})

    def test_strengths_are_never_invented(self):
        diagnosis = self.check().submit("这个我还真不知道", {"score": 1})["diagnosis"]
        self.assertEqual(diagnosis["strengths"], [])

    def test_too_many_points_are_rejected_not_cut(self):
        points = [f"第 {i} 步要先校验再写入" for i in range(MAX_POINTS + 1)]
        with self.assertRaises(ValueError):
            self.check(rubric={"must_cover_points": points})
        self.assertEqual(len(self.check(rubric={"must_cover_points": points[1:]}).rubric["must_cover_points"]), MAX_POINTS)

    def test_evaluated_check_is_closed(self):
        check = self.check()
        check.submit("答案", verdict(5))
        for action in (check.next_hint, check.reveal_answer, lambda: check.submit("再答", verdict(5))):
            with self.assertRaises(CheckClosedError):
                action()

    def test_rejects_bad_verdict_and_empty_answer(self):
        check = self.check()
        for bad in ({"score": 6}, {"score": "4"}, {"score": True}, {}):
            with self.subTest(verdict=bad), self.assertRaises(ValueError):
                check.submit("答案", bad)
        with self.assertRaises(ValueError):
            check.submit("   ", verdict(4))


class RevealTest(RepoTestCase):
    def test_revealed_answer_caps_score_and_marks_review(self):
        check = self.check(rubric=GOOD_RUBRIC)
        self.assertEqual(check.reveal_answer()["must_cover_points"], GOOD_RUBRIC["must_cover_points"])
        diagnosis = check.submit("复述：先校验再加锁写入", verdict(5))["diagnosis"]
        self.assertEqual((diagnosis["score"], diagnosis["mastery_status"]), (3, "needs_review"))
        self.assertTrue(diagnosis["answer_revealed"])


class OfflineVerdictTest(RepoTestCase):
    def test_short_answer_is_ambiguous(self):
        result = offline_verdict(self.check().rubric, "不知道")
        self.assertEqual((result["ambiguous"], result["score"]), (True, 2))

    def test_keyword_rich_answer_scores_high(self):
        rubric = self.check().rubric
        answer = "save 先检查 name 是否为空，为空就抛异常；然后在锁里调用 write 写入存储，返回写入结果，保证并发安全。"
        result = offline_verdict(rubric, answer)
        self.assertFalse(result["ambiguous"])
        self.assertGreaterEqual(result["score"], 4)

    def test_submit_without_verdict_uses_offline_scoring_with_history(self):
        check = self.check()
        self.assertEqual(check.submit("不知道")["kind"], "probe")


class SerializationTest(RepoTestCase):
    def test_round_trip_keeps_progress(self):
        check = self.check(rubric=GOOD_RUBRIC)
        check.next_hint()
        check.submit("好像是存数据", verdict(2, ambiguous=True, probe="存之前呢？"))
        restored = Check.from_dict(check.to_dict())
        self.assertEqual(restored.tier, 2)
        self.assertEqual(restored.to_dict(), check.to_dict())
        self.assertEqual(restored.next_hint()["level"], 2)

    def test_public_view_hides_rubric(self):
        view = self.check(rubric=GOOD_RUBRIC).public_view()
        self.assertNotIn("rubric", view)
        self.assertNotIn("锁里完成", str(view))
        self.assertEqual(view["question_label"], "讲清因果")
        self.assertEqual((view["tier"], view["tier_label"]), (2, "说清怎么做"))


if __name__ == "__main__":
    unittest.main()
