"""面试模式的离线测试：场次规则、八股题、要点怎么讲出来的、复盘，以及旧账本迁移。"""

from __future__ import annotations

import sqlite3
import unittest

from lab_study.interviews import rank_topics
from lab_study.ledger import Ledger
from tests.lab_study.test_server import TRADEOFF_RUBRIC, ServerTestCase

KEY = "store.py::StateStore.save"
RUBRIC = {"must_cover_points": ["先拒绝空名字再写入", "写入时加锁防止并发冲突"]}
KNOWLEDGE_RUBRIC = {
    "must_cover_points": ["乐观锁适合冲突少的场景", "悲观锁先占住再操作，冲突多时更稳"],
    "progressive_hints": ["想想冲突多不多", "一个先做再检查，一个先占再做"],
}


class InterviewTestCase(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.interview_id = self.svc.start_interview(self.repo, topics=1)["interview_id"]

    def ask(self, tier=1, symbol="StateStore.save", path="store.py", **kwargs):
        kwargs.setdefault("rubric", TRADEOFF_RUBRIC if tier == 3 else RUBRIC)
        kwargs.setdefault("interview_id", self.interview_id)
        return self.svc.start_check(tier, self.repo, path, symbol, **kwargs)["check_id"]

    def ask_knowledge(self, **kwargs):
        return self.ask(0, knowledge="乐观锁与悲观锁", prompt="这里用了锁，那乐观锁和悲观锁怎么选？",
                        rubric=KNOWLEDGE_RUBRIC, **kwargs)

    def answer(self, check_id, score, points, text="我的回答"):
        return self.svc.record_attempt(check_id, text, {"score": score, "point_results": points})


class InterviewRulesTest(InterviewTestCase):
    def test_answer_is_never_revealed(self):
        with self.assertRaisesRegex(ValueError, "面试中不给答案"):
            self.svc.reveal_answer(self.ask())

    def test_every_point_must_be_judged_before_closing_a_question(self):
        check_id = self.ask()
        for verdict in (None, {"score": 4}, {"score": 4, "point_results": ["self"]},
                        {"score": 4, "point_results": ["self", "nope"]}):
            with self.subTest(verdict=verdict), self.assertRaises(ValueError):
                self.svc.record_attempt(check_id, "回答", verdict)
        # 被拒绝的评分不能留下痕迹，同一题还能正常出结论
        self.assertEqual(self.answer(check_id, 4, ["self", "guided"])["kind"], "evaluated")

    def test_probe_does_not_need_point_results(self):
        result = self.svc.record_attempt(self.ask(), "加锁吧", {"score": 3, "ambiguous": True, "probe_question": "防什么？"})
        self.assertEqual(result["kind"], "probe")
        self.assertNotIn("note", result)

    def test_result_reminds_host_to_keep_the_score_private(self):
        self.assertIn("不要说出分数", self.answer(self.ask(), 4, ["self", "self"])["note"])

    def test_topic_limit_blocks_new_topics_but_not_deeper_questions(self):
        self.answer(self.ask(1), 4, ["self", "self"])
        self.ask(2)  # 同一个话题继续加深
        self.ask_knowledge()  # 八股不占话题数
        with self.assertRaisesRegex(ValueError, "finish_interview"):
            self.ask(1, symbol="handle", path="service.py")

    def test_finished_or_foreign_interview_cannot_take_questions(self):
        self.svc.finish_interview(self.interview_id, self.repo)
        with self.assertRaisesRegex(ValueError, "已经结束"):
            self.ask()
        with self.assertRaisesRegex(ValueError, "没有面试"):
            self.ask(interview_id="missing")

    def test_feedback_is_not_asked_during_interview(self):
        due = [self.answer(self.ask(), 4, ["self", "self"])["feedback_due"] for _ in range(4)]
        self.assertFalse(any(due))
        check_id = self.ask(interview_id="")  # 回到学习：面试里的题不计入“每 3 题问一次”
        self.assertFalse(self.svc.record_attempt(check_id, "回答", {"score": 4})["feedback_due"])

    def test_bad_arguments(self):
        for kwargs in ({"topics": 0}, {"topics": 7}, {"style": "mentor"}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                self.svc.start_interview(self.repo, **kwargs)
        self.assertIsNotNone(self.svc.study_status(self.repo)["active_interview"])  # 参数不对时不能弄丢正在进行的那场


class StartTierTest(InterviewTestCase):
    """起始档由服务端把关：不能因为路线备注写着难题，就跳过“是什么”。"""

    def test_deeper_tier_needs_the_previous_one(self):
        with self.assertRaisesRegex(ValueError, "最高只能问第 1 档"):
            self.ask(2)
        self.assertEqual(self.svc.study_status(self.repo)["active_interview"]["topics_started"], [])  # 被退回的题不留痕迹
        self.answer(self.ask(1), 4, ["self", "self"])
        with self.assertRaisesRegex(ValueError, "最高只能问第 2 档"):
            self.ask(3)
        self.answer(self.ask(2), 3, ["self", "missed"])
        with self.assertRaises(ValueError):  # 第 2 档没过，不能再往深处问
            self.ask(3)

    def test_student_can_ask_for_harder_questions(self):
        check_id = self.ask(2, student_asked_harder=True)
        self.answer(check_id, 2, ["self", "missed"])
        # 跳档没答好：下次从没通过的第 1 档补起，而不是又从第 2 档开始
        self.assertEqual(self.svc.get_mastery(self.repo)["records"][0]["recommended_tier"], 1)
        text = self.svc.finish_interview(self.interview_id, self.repo)["text"]
        self.assertIn("├─ 是什么  这场没问\n└─ 怎么做 ●○  2 分 ← 停在这里", text)

    def test_earlier_study_counts_and_study_itself_is_not_limited(self):
        check_id = self.ask(1, interview_id="")
        self.svc.record_attempt(check_id, "负责存名字", {"score": 4})
        self.ask(2)
        self.ask(3, interview_id="", symbol="handle", path="service.py")  # 学习时档位由学生自己选


class GuideBeforeVerdictTest(InterviewTestCase):
    def test_dont_know_gets_one_hint_then_a_verdict(self):
        check_id = self.ask_knowledge()
        first = self.answer(check_id, 1, ["missed", "missed"], text="这个我还真不知道")
        self.assertEqual((first["kind"], first["hint"], first["mastery"]), ("hint", "想想冲突多不多", None))
        self.assertIn("只传学生新说的原话", first["next_answer"])
        self.assertEqual(self.answer(check_id, 1, ["missed", "missed"], text="还是不会")["kind"], "evaluated")

    def test_no_extra_hint_when_skipped_or_already_hinted(self):
        skipped = self.svc.record_attempt(self.ask_knowledge(), "跳过", {"skipped": True})
        self.assertEqual(skipped["kind"], "evaluated")
        self.assertEqual([point["result"] for point in skipped["diagnosis"]["points"]], ["missed", "missed"])
        check_id = self.ask_knowledge()
        self.svc.get_hint(check_id, "不太确定")
        self.assertEqual(self.answer(check_id, 1, ["missed", "missed"])["kind"], "evaluated")

    def test_answer_before_a_hint_is_never_lost(self):
        check_id = self.ask_knowledge()
        for blank in ("", "  "):
            with self.subTest(blank=blank), self.assertRaisesRegex(ValueError, "要传 answer"):
                self.svc.get_hint(check_id, blank)
        first = self.svc.get_hint(check_id, "冲突少用乐观锁")
        self.assertEqual((first["level"], first["hints_left"]), (1, 1))  # 被退回的那两次不消耗线索
        self.assertIn("已经记下", first["next_answer"])
        self.svc.get_hint(check_id, "另一个想不起来")
        with self.assertRaisesRegex(ValueError, "照实记录"):  # 线索用完时，不能提示去要答案
            self.svc.get_hint(check_id, "还是不会")
        self.answer(check_id, 4, ["self", "guided"], text="悲观锁先占住")
        question = self.svc.finish_interview(self.interview_id, self.repo)["knowledge"][0]
        self.assertEqual(question["answers"], ["冲突少用乐观锁", "另一个想不起来", "悲观锁先占住"])
        self.assertEqual((question["hints_used"], question["probes_used"]), (2, 0))

    def test_one_point_says_one_thing(self):
        for tier, extra in ((1, {}), (0, {"knowledge": "锁", "prompt": "怎么选？"})):
            rubric = {**KNOWLEDGE_RUBRIC, "must_cover_points": ["不合法时带着原因重试，" * 6]}
            with self.subTest(tier=tier), self.assertRaisesRegex(ValueError, "只写一件事"):
                self.ask(tier, rubric=rubric, **extra)


class KnowledgeTest(InterviewTestCase):
    def test_knowledge_is_recorded_apart_from_code_mastery(self):
        result = self.answer(self.ask_knowledge(), 2, ["guided", "missed"])
        self.assertIsNone(result["mastery"])
        self.assertIsNone(result["diagnosis"]["suggest_next_tier"])
        self.assertEqual((result["knowledge"]["status"], result["knowledge"]["origin_key"]), ("needs_review", KEY))
        self.assertEqual(self.svc.get_mastery(self.repo)["records"], [])

        status = self.svc.study_status(self.repo)
        self.assertEqual(status["knowledge_review"][0]["topic"], "乐观锁与悲观锁")
        self.assertIn("最近检验：八股“乐观锁与悲观锁” 2 分。", status["summary"])

    def test_weak_knowledge_can_be_fixed_in_study_mode(self):
        self.answer(self.ask_knowledge(), 2, ["self", "missed"])
        check_id = self.ask_knowledge(interview_id="")
        self.svc.record_attempt(check_id, "讲清了", {"score": 5})  # 学习时 point_results 可以不给
        self.assertEqual(self.svc.study_status(self.repo)["knowledge_review"], [])

    def test_knowledge_needs_everything_written_in_advance(self):
        base = {"knowledge": "锁", "prompt": "怎么选？", "rubric": KNOWLEDGE_RUBRIC}
        for broken in ({"prompt": ""}, {"rubric": None}, {"rubric": RUBRIC}, {"symbol": "nope"}, {"knowledge": ""}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.ask(0, **{**base, **broken})
        with self.assertRaises(ValueError):
            self.ask(2, **base)  # 八股不分档


class RecapTest(InterviewTestCase):
    def test_recap_separates_project_and_knowledge(self):
        self.answer(self.ask(1), 5, ["self", "self"])
        second = self.ask(2)
        self.svc.get_hint(second, "先检查名字")
        self.answer(second, 4, ["self", "guided"])
        third = self.ask(3)
        self.assertEqual(self.answer(third, 1, ["missed"], text="不知道")["kind"], "hint")
        self.answer(third, 2, ["missed"], text="因为锁简单吧")
        self.answer(self.ask_knowledge(), 3, ["self", "missed"])
        self.ask(1)  # 没答完的题不算

        recap = self.svc.finish_interview(self.interview_id, self.repo)
        topic = recap["project"][0]
        self.assertEqual((topic["concept_key"], topic["deepest_passed"], topic["stopped_at"]), (KEY, 2, 3))
        self.assertEqual([q["tier"] for q in topic["questions"]], [1, 2, 3])
        self.assertEqual(topic["questions"][1]["hints_used"], 1)
        self.assertEqual(topic["questions"][1]["answers"], ["先检查名字", "我的回答"])
        self.assertEqual(topic["questions"][2]["answers"], ["不知道", "因为锁简单吧"])
        self.assertEqual(recap["knowledge"][0]["from"], KEY)
        self.assertEqual(recap["points"], {"project": {"self": 3, "guided": 1, "missed": 1},
                                           "knowledge": {"self": 1, "guided": 0, "missed": 1}})
        self.assertEqual(self.svc.finish_interview(self.interview_id, self.repo), recap)  # 重复结束没有副作用
        self.assertEqual(self.svc.interview_recap(self.repo), recap)
        self.assertEqual(self.svc.export_stats()["interviews"], 1)

    def test_recap_never_invents_a_confusion(self):
        self.answer(self.ask(1), 2, ["self", "missed"])  # 评分没说学生混淆了什么
        recap = self.svc.finish_interview(self.interview_id, self.repo)
        self.assertEqual(recap["project"][0]["questions"][0]["confused_concepts"], [])

    def test_recap_needs_a_finished_interview(self):
        for interview_id in ("", self.interview_id):
            with self.subTest(interview_id=interview_id), self.assertRaises(ValueError):
                self.svc.interview_recap(self.repo, interview_id)

    def test_interview_updates_the_shared_ledger(self):
        for tier in (1, 2):
            self.answer(self.ask(tier), 4, ["self", "self"])
        self.answer(self.ask(2), 2, ["self", "missed"])  # 已通过的档没答上来：退回待复核
        record = self.svc.get_mastery(self.repo)["records"][0]
        self.assertEqual((record["status"], record["passed_tier"]), ("needs_review", 1))

    def test_resume_info_and_restart(self):
        check_id = self.ask(1, prompt="它负责什么？")
        active = self.svc.study_status(self.repo)["active_interview"]
        self.assertEqual(active["pending_check"], {"check_id": check_id, "prompt": "它负责什么？"})
        self.assertEqual(active["topics_started"], [KEY])
        restarted = self.svc.start_interview(self.repo, "pressure_interviewer")
        self.assertTrue(restarted["abandoned_previous"])
        self.assertEqual(self.svc.start_interview(self.repo)["label"], "压力面试官")  # 沿用上次的面试风格


class RankTopicsTest(unittest.TestCase):
    def test_weak_first_then_new_then_deeper(self):
        def record(key, status, passed, recommended, drifted=False):
            return {"concept_key": key, "path": key, "symbol": "f", "effective_status": status, "tier": 2,
                    "passed_tier": passed, "recommended_tier": recommended, "drifted": drifted}

        steps = [{"concept_key": key, "title": key.upper(), "path": key, "symbol": "f"} for key in ("new", "done")]
        ranked = rank_topics(steps, [record("done", "mastered", 3, None), record("deeper", "mastered", 2, 3),
                                     record("weak", "needs_review", 1, 2)])
        self.assertEqual([(t["concept_key"], t["start_tier"]) for t in ranked],
                         [("weak", 2), ("new", 1), ("deeper", 3), ("done", 3)])
        self.assertEqual(ranked[3]["title"], "DONE")

        # 待复核的同时代码也改了：理由要说代码改了，才对得上回到低档重问
        changed = rank_topics([], [record("changed", "needs_review", 1, 1, drifted=True)])[0]
        self.assertEqual((changed["start_tier"], changed["reason"]), (1, "考过之后代码改了"))


class MigrationTest(ServerTestCase):
    def downgrade(self, style):
        """把账本改回 0.4.0 的样子：没有 interview_id 列，只有一个全局风格。"""

        path = self.svc.ledger.path
        db = sqlite3.connect(path)
        db.executescript(
            "DROP INDEX idx_checks_interview; ALTER TABLE checks DROP COLUMN interview_id;"
            "ALTER TABLE repos DROP COLUMN tree_shown; DROP TABLE interviews; DROP TABLE knowledge_records; DELETE FROM preferences;"
            f"INSERT INTO preferences VALUES ('style', '{style}', '2026-12-17'); PRAGMA user_version=2;")
        db.close()
        return path

    def test_old_ledger_keeps_records_and_moves_interviewer_style(self):
        check_id = self.svc.start_check(1, self.repo, "store.py", "StateStore.save")["check_id"]
        self.svc.record_attempt(check_id, "负责存名字", {"score": 4})
        ledger = Ledger(self.downgrade("friendly_interviewer"))
        Ledger(ledger.path)  # 再打开一次也没事
        self.assertEqual(ledger.get_style()["chosen"], False)
        self.assertEqual(ledger.get_style("interview"),
                         {"style": "friendly_interviewer", "label": "友善面试官", "chosen": True})
        repo_id = ledger.register_repo(self.root)
        self.assertEqual(ledger.list_mastery(repo_id, self.root)[0]["passed_tier"], 1)
        self.assertEqual(ledger.load_check(check_id).interview, False)

    def test_study_style_stays_in_study(self):
        ledger = Ledger(self.downgrade("peer_review"))
        self.assertEqual((ledger.get_style()["style"], ledger.get_style("interview")["chosen"]), ("peer_review", False))


if __name__ == "__main__":
    unittest.main()
