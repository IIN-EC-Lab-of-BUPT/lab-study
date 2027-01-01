"""面试复盘图的离线测试：文字版、网页版，以及只在面试结束时出图。"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from lab_study.interviews import ANSWER_LIMIT
from lab_study.recap import render_html, render_text
from tests.lab_study.test_interviews import KEY, InterviewTestCase


def question(tier, score, results, **extra):
    return {"tier": tier, "prompt": "为什么？", "score": score, "passed": score >= 4, "probes_used": 0, "hints_used": 0,
            "answers": ["我的回答"], "points": [{"point": f"要点{i}", "result": r} for i, r in enumerate(results)],
            "confused_concepts": [], **extra}


def topic(title, *questions):
    last = questions[-1]
    return {"title": title, "concept_key": title, "questions": list(questions),
            "deepest_passed": max((q["tier"] for q in questions if q["passed"]), default=0),
            "stopped_at": None if last["passed"] else last["tier"]}


def recap(project=(), knowledge=()):
    zero = {"self": 0, "guided": 0, "missed": 0}
    return {"label": "友善面试官", "project": list(project), "knowledge": list(knowledge),
            "points": {"project": zero, "knowledge": zero}}


def svg_of(page: str) -> ET.Element:
    start = page.index('<svg class="roots"')
    end = page.index('</div><div class="legend', start)
    return ET.fromstring(page[start:end])


def nodes(svg: ET.Element) -> list[str]:
    return [c.get("class").split()[1] for c in svg.iter("circle") if c.get("class").startswith("node")]


class TextTest(unittest.TestCase):
    def test_depth_marks_and_stop(self):
        text = render_text(recap([topic("混合检索", question(1, 5, ["self", "self"]),
                                        question(2, 3, ["guided", "missed"], probes_used=1, hints_used=2))],
                                 [{"topic": "BM25", **question(0, 4, ["self"])}]))
        self.assertIn("混合检索\n├─ 是什么 ●●  5 分\n└─ 怎么做 ◐○  3 分 · 追问 1 · 线索 2 ← 停在这里\n八股\n└─ BM25 ●  4 分", text)

    def test_last_try_on_the_same_tier_wins(self):
        text = render_text(recap([topic("路由", question(1, 2, ["missed"]), question(1, 4, ["self"]))]))
        self.assertIn("└─ 是什么 ●  4 分", text)
        self.assertNotIn("停在这里", text)


class PageTest(unittest.TestCase):
    def test_root_shows_passed_stopped_and_skipped_tiers(self):
        cases = [
            ((question(1, 4, ["self"]), question(2, 2, ["missed"])), ["ok", "stopped", "skipped"]),
            ((question(2, 4, ["self"]), question(3, 5, ["self"])), ["skipped", "ok", "ok"]),  # 从第 2 档问起
        ]
        for questions, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(nodes(svg_of(render_html(recap([topic("t", *questions)]), "repo", "now"))), expected)

    def test_picture_holds_the_maximum_interview(self):
        full = [topic(f"很长很长很长很长的话题名{i}", *(question(t, 4, ["self", "guided", "missed"] * 2) for t in (1, 2, 3)))
                for i in range(6)]
        svg = svg_of(render_html(recap(full), "repo", "now"))
        width, height = float(svg.get("width")), float(svg.get("height"))
        for shape in svg.iter("circle"):
            self.assertTrue(0 < float(shape.get("cx")) < width and 0 < float(shape.get("cy")) < height)
        self.assertEqual(len(nodes(svg)), 18)

    def test_gaps_quote_the_answer_and_skip_fully_self_told_questions(self):
        page = render_html(recap([topic("路由", question(1, 5, ["self"], answers=["全讲对了"]),
                                        question(2, 2, ["guided", "missed"], answers=["因为简单吧"]))]), "repo", "now")
        self.assertIn("因为简单吧", page)
        self.assertNotIn("全讲对了", page)
        self.assertLess(page.index("没讲出：要点1"), page.index("引导后讲出：要点0"))  # 没讲出的在前
        self.assertIn("每个要点都是自己讲出来的", render_html(recap([topic("t", question(1, 5, ["self"]))]), "repo", "now"))

    def test_everything_from_model_or_student_is_escaped(self):
        bad = "<script>alert(1)</script>"
        q = question(1, 2, ["missed"], prompt=bad, answers=[bad], confused_concepts=[{"pair": bad, "clarification": bad}])
        q["points"][0]["point"] = bad
        page = render_html(recap([topic(bad, q)], [{"topic": bad, **q, "tier": 0}]), bad, bad)
        self.assertNotIn("<script", page)
        svg_of(page)

    def test_knowledge_only_interview(self):
        page = render_html(recap([], [{"topic": "事务隔离", **question(0, 3, ["missed"])}]), "repo", "now")
        self.assertNotIn('class="roots"', page)
        self.assertIn("事务隔离", page)


class DrawOnceTest(InterviewTestCase):
    def test_picture_comes_only_when_the_interview_ends(self):
        self.svc.save_route({"goal": "overview", "steps": [
            {"title": "加锁写入", "layer": "deep_dive", "path": "store.py", "symbol": "StateStore.save"}]}, self.repo)
        check_id = self.ask(1)
        result = self.answer(check_id, 2, ["self", "missed"], text="长" * (ANSWER_LIMIT + 1))
        self.assertFalse({"text", "html_path"} & set(result))
        self.assertFalse((self.svc.ledger.path.parent / "interviews").exists())

        done = self.svc.finish_interview(self.interview_id, self.repo)
        self.assertEqual((done["project"][0]["concept_key"], done["project"][0]["title"]), (KEY, "加锁写入"))
        self.assertIn("└─ 是什么 ●○  2 分 ← 停在这里", done["text"])
        self.assertTrue(done["project"][0]["questions"][0]["answers"][0].endswith("…"))
        page = Path(done["html_path"])
        self.assertIn("加锁写入", page.read_text(encoding="utf-8"))
        self.svc.interview_recap(self.repo)
        self.assertEqual(list(page.parent.iterdir()), [page])  # 重看时覆盖同一个文件

    def test_each_interview_keeps_its_own_page(self):
        paths = set()
        for _ in range(2):
            self.interview_id = self.svc.start_interview(self.repo)["interview_id"]
            self.answer(self.ask(1), 4, ["self", "self"])
            paths.add(self.svc.finish_interview(self.interview_id, self.repo)["html_path"])
        self.assertEqual(len(paths), 2)

    def test_empty_interview_and_unwritable_disk(self):
        empty = self.svc.finish_interview(self.interview_id, self.repo)
        self.assertEqual(empty["html_path"], None)
        self.assertIn("没有答完的题", empty["text"])
        self.interview_id = self.svc.start_interview(self.repo)["interview_id"]
        self.answer(self.ask(1), 4, ["self", "self"])
        with mock.patch.object(Path, "write_text", side_effect=PermissionError):
            done = self.svc.finish_interview(self.interview_id, self.repo)
        self.assertEqual((done["html_path"], "是什么" in done["text"]), (None, True))


if __name__ == "__main__":
    unittest.main()
