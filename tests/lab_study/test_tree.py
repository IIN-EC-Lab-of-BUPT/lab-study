"""学习树的离线测试：叶子状态、下一步、有没有变化、文字版和网页版，以及 show_tree 的出图规则。"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from lab_study.page import clip
from lab_study.tree import LABEL_WIDTH, _offsets, build_tree, fingerprint, render_html, render_text
from tests.lab_study.test_server import STORE_SOURCE, ServerTestCase


def record(key, *, passed=0, tier=None, mastered=True, drifted=False, recommended=None, missing=()):
    return {"concept_key": key, "symbol": key.split("::")[-1], "status": "mastered" if mastered else "needs_review",
            "tier": tier or passed, "passed_tier": passed, "drifted": drifted, "recommended_tier": recommended,
            "missing_points": list(missing)}


def route(*steps):
    """`steps` 的每一项：(concept_key, 标题, layer, 是否完成)。"""

    rows = [{"concept_key": key, "title": title, "layer": layer, "status": "completed" if done else "pending"}
            for key, title, layer, done in steps]
    return {"steps": rows, "next_step": next((row for row in rows if row["status"] != "completed"), None)}


ROUTE = route(("a.py::main", "全流程", "overview", True), ("b.py::run", "重试", "deep_dive", False))


def svg_of(page: str) -> ET.Element:
    """取出网页里的大图。能被解析，说明标签都闭合、内容都转义了。"""

    start = page.index('<svg class="tree"')
    return ET.fromstring(page[start:page.index("</svg>", start) + len("</svg>")])


class LeavesTest(unittest.TestCase):
    def leaves(self, **kwargs):
        return build_tree(None, [record("a.py::f", **kwargs)])["extra"][0]["leaves"]

    def test_each_state(self):
        cases = [
            ({"passed": 2}, ["passed", "passed", "none"]),
            ({"passed": 1, "tier": 2, "mastered": False}, ["passed", "review", "none"]),
            ({"passed": 0, "tier": 3, "mastered": False}, ["none", "none", "review"]),
            ({"passed": 3, "drifted": True}, ["changed", "changed", "changed"]),
            ({"passed": 1, "tier": 2, "mastered": False, "drifted": True}, ["changed", "review", "none"]),
        ]
        for kwargs, expected in cases:
            with self.subTest(**kwargs):
                self.assertEqual(self.leaves(**kwargs), expected)

    def test_route_layers_and_concepts_outside_the_route(self):
        tree = build_tree(ROUTE, [record("a.py::main", passed=1), record("c.py::g", passed=1)])
        self.assertEqual([n["title"] for n in tree["overview"] + tree["deep_dive"] + tree["extra"]], ["全流程", "重试", "g"])
        self.assertEqual(tree["deep_dive"][0]["leaves"], ["none"] * 3)


class NextMoveTest(unittest.TestCase):
    def test_priority(self):
        weak = record("a.py::main", passed=1, tier=2, mastered=False, recommended=2)
        changed = record("a.py::main", passed=2, drifted=True, recommended=2)
        good = record("a.py::main", passed=1, recommended=2)
        done = route(("a.py::main", "全流程", "overview", True))
        cases = [
            (ROUTE, [weak], "复检“全流程”第 2 档"),
            (ROUTE, [changed], "“全流程”的代码改了，先从第 2 档再确认一次"),
            (ROUTE, [good], "学“重试”"),
            (done, [good], "挑战“全流程”第 2 档"),
            (done, [record("a.py::main", passed=3)], "都通过了，可以换个目标排一条新路线"),
        ]
        for r, mastery, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(build_tree(r, mastery)["next"]["text"], expected)


class FingerprintTest(unittest.TestCase):
    def test_only_learning_counts_as_change(self):
        before = fingerprint(build_tree(ROUTE, [record("a.py::main", passed=1)]))
        self.assertEqual(before, fingerprint(build_tree(ROUTE, [record("a.py::main", passed=1, drifted=True)])))
        self.assertNotEqual(before, fingerprint(build_tree(ROUTE, [record("a.py::main", passed=2)])))
        self.assertEqual(fingerprint(build_tree(ROUTE, [])), "{}")


class RenderTest(unittest.TestCase):
    def test_text(self):
        text = render_text(build_tree(ROUTE, [record("a.py::main", passed=1, tier=2, mastered=False, recommended=2)]))
        self.assertIn("全貌\n└─ ●◐○ 全流程\n深挖\n└─ ○○○ 重试", text)
        self.assertNotIn("路线之外", text)
        self.assertTrue(text.endswith("下一步：复检“全流程”第 2 档"))

    def test_html_escapes_model_text(self):
        bad = "<script>alert(1)</script>"
        tree = build_tree(route(("a.py::f", bad, "deep_dive", False)),
                          [record("a.py::f", tier=1, mastered=False, recommended=1, missing=[bad])])
        page = render_html(tree, bad, "2027-01-01")
        self.assertNotIn("<script", page)
        svg_of(page)

    def test_any_number_of_concepts_stays_inside_the_picture(self):
        for overview, deep in ((0, 1), (1, 0), (1, 4), (5, 7), (2, 15)):
            with self.subTest(overview=overview, deep=deep):
                steps = [(f"o{i}.py::f", f"全貌{i}", "overview", False) for i in range(overview)]
                steps += [(f"d{i}.py::f", f"深挖{i}", "deep_dive", False) for i in range(deep)]
                svg = svg_of(render_html(build_tree(route(*steps), []), "repo", "now"))
                width, height = float(svg.get("width")), float(svg.get("height"))
                texts = svg.findall(".//text")
                self.assertEqual(len(texts), overview + deep)
                spots = {(float(t.get("x")), float(t.get("y"))) for t in texts}
                self.assertEqual(len(spots), overview + deep)  # 没有两个标题叠在一起
                self.assertTrue(all(50 <= x <= width - 50 and 14 <= y <= height for x, y in spots))
                self.assertEqual(len([p for p in svg.iter("path") if "leaf" in p.get("class")]), 3 * (overview + deep))

    def test_branches_keep_clear_of_the_trunk(self):
        for count in range(1, 7):
            offsets = _offsets(count)
            self.assertEqual(len(offsets), count)
            self.assertTrue(all(abs(offset) >= 88 for offset in offsets))

    def test_long_titles_are_clipped_by_display_width(self):
        self.assertEqual(clip("会话与限流", LABEL_WIDTH), "会话与限流")
        self.assertEqual(clip("一二三四五六七八九十", LABEL_WIDTH), "一二三四五六七八…")
        self.assertEqual(clip("ChatService.chat", LABEL_WIDTH), "ChatService.chat")


class ShowTreeTest(ServerTestCase):
    def check(self, score, tier=1):
        check_id = self.svc.start_check(tier, self.repo, "store.py", "StateStore.save")["check_id"]
        self.svc.record_attempt(check_id, "回答", {"score": score})

    def save_route(self):
        self.svc.save_route({"goal": "overview", "steps": [
            {"title": "加锁写入", "layer": "deep_dive", "path": "store.py", "symbol": "StateStore.save"}]}, self.repo)

    def test_nothing_to_show_yet(self):
        self.assertFalse(self.svc.show_tree(self.repo)["shown"])
        self.assertFalse((self.svc.ledger.path.parent / "trees").exists())

    def test_closing_a_session_only_shows_a_changed_tree(self):
        self.save_route()
        self.assertFalse(self.svc.show_tree(self.repo, only_if_changed=True)["shown"])  # 只排了路线，还没学
        self.check(4)
        first = self.svc.show_tree(self.repo, only_if_changed=True)
        self.assertIn("●○○ 加锁写入", first["text"])
        self.assertFalse(self.svc.show_tree(self.repo, only_if_changed=True)["shown"])
        self.assertTrue(self.svc.show_tree(self.repo)["shown"])  # 学生主动要看，总是给
        self.check(2, tier=2)
        again = self.svc.show_tree(self.repo, only_if_changed=True)
        self.assertIn("●◐○ 加锁写入", again["text"])
        self.assertEqual(again["html_path"], first["html_path"])  # 始终是同一个文件
        self.assertEqual(len(list(Path(first["html_path"]).parent.iterdir())), 1)

    def test_code_change_turns_leaves_yellow(self):
        self.check(4)
        (self.root / "store.py").write_text(STORE_SOURCE.replace("empty", "name is empty"), encoding="utf-8")
        self.assertIn("◇○○", self.svc.show_tree(self.repo)["text"])

    def test_text_still_works_when_the_page_cannot_be_written(self):
        self.check(4)
        with mock.patch.object(Path, "write_text", side_effect=PermissionError):
            result = self.svc.show_tree(self.repo)
        self.assertEqual((result["shown"], result["html_path"]), (True, None))

    def test_answering_never_returns_a_picture(self):
        check_id = self.svc.start_check(1, self.repo, "store.py", "StateStore.save")["check_id"]
        result = self.svc.record_attempt(check_id, "回答", {"score": 5})
        self.assertFalse({"text", "html_path"} & set(result))


if __name__ == "__main__":
    unittest.main()
