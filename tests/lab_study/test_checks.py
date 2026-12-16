"""checks.py 的离线测试（迁移第一步：沿用旧版的出题函数和 LangGraph 状态图）。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from lab_study.checks import MAX_PRACTICE_PROBES, build_practice_turn_graph, generate_step_challenge

STORE_SOURCE = (
    "import sqlite3\n\n"
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        if not name:\n"
    "            raise ValueError('empty')\n"
    "        return self.write(name)\n"
)


class LegacyCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def challenge(self):
        step = {"path": "store.py", "symbol": "StateStore.save", "start_line": 4, "end_line": 7}
        return asyncio.run(generate_step_challenge(str(self.root), step))

    def test_baseline_challenge_locks_hidden_rubric(self):
        challenge = self.challenge()
        rubric = challenge["hidden_rubric"]
        self.assertIn("StateStore.save", challenge["prompt"])
        self.assertEqual(len(rubric["progressive_hints"]), 2)
        self.assertIn("write", rubric["key_terms"])

    def test_probe_cap_is_enforced(self):
        challenge = self.challenge()
        graph = build_practice_turn_graph()
        state = {"action": "answer", "question_prompt": challenge["prompt"], "hidden_rubric": challenge["hidden_rubric"]}
        for expected in range(1, MAX_PRACTICE_PROBES + 1):
            state = {**state, **asyncio.run(graph.ainvoke({**state, "user_answer": "不知道"}))}
            self.assertEqual((state["outcome_kind"], state["probe_count"]), ("probe", expected))
        final = asyncio.run(graph.ainvoke({**state, "user_answer": "不知道"}))
        self.assertEqual(final["outcome_kind"], "evaluated")
        self.assertEqual(final["diagnosis"]["mastery_status"], "needs_review")


if __name__ == "__main__":
    unittest.main()
