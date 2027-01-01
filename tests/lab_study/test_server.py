"""server.py 的离线测试：项目目录解析、一道题的完整流程，以及通过 MCP 协议真实调用工具。"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab_study.ledger import Ledger
from lab_study.server import StudyService, build_server, resolve_repo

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
CLEAN_ENV = {"LAB_STUDY_PROJECT_DIR": "", "CLAUDE_PROJECT_DIR": ""}


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "repo"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")
        (self.root / "service.py").write_text(SERVICE_SOURCE, encoding="utf-8")
        self.repo = str(self.root)
        self.svc = StudyService(Ledger(base / "home" / "ledger.sqlite"))
        env = mock.patch.dict(os.environ, CLEAN_ENV)
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()


class ResolveRepoTest(ServerTestCase):
    def test_subdirectory_resolves_to_git_root(self):
        (self.root / "pkg").mkdir()
        self.assertEqual(resolve_repo(str(self.root / "pkg")), self.root)

    def test_environment_fallback_ignores_unexpanded_variable(self):
        with mock.patch.dict(os.environ, {"LAB_STUDY_PROJECT_DIR": "${CLAUDE_PROJECT_DIR}", "CLAUDE_PROJECT_DIR": self.repo}):
            self.assertEqual(resolve_repo(""), self.root)

    def test_missing_or_relative_repo_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_repo("")
        self.assertIn("repo", str(ctx.exception))
        with self.assertRaises(ValueError):
            resolve_repo("repo")


class CheckFlowTest(ServerTestCase):
    def test_full_check_flow_updates_ledger(self):
        started = self.svc.start_check(2, self.repo, "store.py", "StateStore.save")
        self.assertEqual((started["tier"], started["question_type"]), (2, "explain_causality"))
        self.assertIn("must_cover_points", started["rubric"])

        self.assertEqual(self.svc.get_hint(started["check_id"])["level"], 1)
        probe = self.svc.record_attempt(started["check_id"], "好像是存名字",
                                        {"score": 3, "ambiguous": True, "probe_question": "存之前检查了什么？"})
        self.assertEqual((probe["kind"], probe["mastery"]), ("probe", None))

        result = self.svc.record_attempt(started["check_id"], "先拒绝空名字，再在锁里写入", {"score": 4})
        self.assertEqual(result["kind"], "evaluated")
        self.assertEqual((result["mastery"]["passed_tier"], result["diagnosis"]["suggest_next_tier"]), (2, 3))
        self.assertEqual(result["diagnosis"]["hints_used"], 1)  # 线索级数存进了账本，跨调用保留

        status = self.svc.study_status(self.repo)
        self.assertEqual(status["recent_checks"][0]["concept_key"], "store.py::StateStore.save")

    def test_revealed_answer_caps_score(self):
        check_id = self.svc.start_check(3, self.repo, "store.py", "StateStore.save", rubric=TRADEOFF_RUBRIC)["check_id"]
        self.assertIn("must_cover_points", self.svc.reveal_answer(check_id))
        result = self.svc.record_attempt(check_id, "照着要点复述", {"score": 5})
        self.assertEqual((result["diagnosis"]["score"], result["mastery"]["status"]), (3, "needs_review"))

    def test_check_from_route_step(self):
        saved = self.svc.save_route({"goal": "overview", "steps": [
            {"title": "加锁写入", "layer": "deep_dive", "path": "store.py", "symbol": "StateStore.save"},
        ]}, self.repo)
        step_id = saved["route"]["steps"][0]["step_id"]
        check_id = self.svc.start_check(1, self.repo, step_id=step_id)["check_id"]
        self.svc.record_attempt(check_id, "负责存名字，被 service 调用", {"score": 4})
        self.assertEqual(self.svc.list_routes(self.repo)["routes"][0]["completed"], 1)

    def test_symbol_gate_blocks_made_up_code(self):
        with self.assertRaises(ValueError):
            self.svc.start_check(2, self.repo, "store.py", "StateStore.delete")
        with self.assertRaises(ValueError) as ctx:
            self.svc.save_route({"goal": "overview", "steps": [
                {"title": "不存在", "layer": "overview", "path": "nope.py", "symbol": "main"},
            ]}, self.repo)
        self.assertIn("第 1 步", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.svc.start_check(2, self.repo)

    def test_override_without_record_is_explained(self):
        with self.assertRaises(ValueError) as ctx:
            self.svc.override_mastery("store.py::StateStore.save", "mastered", self.repo)
        self.assertIn("先检验一次", str(ctx.exception))

    def test_style_is_remembered_and_shown_at_start(self):
        self.assertEqual(self.svc.study_status(self.repo)["style"],
                         {"style": "mentor", "label": "带教导师", "chosen": False})
        self.assertEqual(self.svc.set_style("peer_review")["label"], "同事讨论")
        self.assertEqual(self.svc.set_style("pressure_interviewer")["mode"], "interview")  # 面试风格不影响学习
        status = self.svc.study_status(self.repo)
        self.assertEqual((status["style"]["style"], status["style"]["chosen"]), ("peer_review", True))
        self.assertIn("提问风格：同事讨论。", status["summary"])
        with self.assertRaises(ValueError):
            self.svc.set_style("rude")

    def test_status_mentions_update_only_when_newer(self):
        cache = self.svc.ledger.path.parent / "update-check.json"
        cache.write_text('{"checked_at": 0, "latest": "0.4.0"}', encoding="utf-8")
        with mock.patch("lab_study.server.package_version", return_value="0.3.0"):
            self.assertEqual(self.svc.study_status(self.repo)["update"]["latest"], "0.4.0")
        with mock.patch("lab_study.server.package_version", return_value="0.4.0"):
            self.assertNotIn("update", self.svc.study_status(self.repo))

    def test_resolve_anchors_reports_bad_input_per_item(self):
        good = self.svc.generate_route(self.repo)["overview"]["modules"][0]["anchor"]
        result = self.svc.resolve_anchors([good, {"symbol": "x"}], self.repo)["anchors"]
        self.assertEqual(result[0]["anchor_status"], "exact")
        self.assertIn("error", result[1])


class McpProtocolTest(ServerTestCase):
    """通过 fastmcp 的内存客户端调用，和宿主走的是同一套 MCP 协议。"""

    def run_client(self, body):
        from fastmcp import Client

        async def runner():
            async with Client(build_server(self.svc)) as client:
                return await body(client)

        return asyncio.run(runner())

    def test_tools_are_listed_with_read_only_hints(self):
        tools = self.run_client(lambda client: client.list_tools())
        hints = {tool.name: tool.annotations.read_only_hint for tool in tools}
        self.assertEqual(len(hints), 18)
        self.assertTrue(hints["study_status"] and hints["generate_route"] and hints["get_mastery"])
        self.assertFalse(hints["start_check"] or hints["record_attempt"] or hints["set_style"] or hints["start_interview"] or hints["show_tree"])
        self.assertNotIn("add_pitfall", hints)  # .study/ 已搁置

    def test_call_tools_end_to_end(self):
        async def body(client):
            started = (await client.call_tool("start_check", {
                "tier": 1, "repo": self.repo, "path": "store.py", "symbol": "StateStore.save"})).data
            result = (await client.call_tool("record_attempt", {
                "check_id": started["check_id"], "answer": "负责存名字", "verdict": {"score": 4}})).data
            return started, result

        started, result = self.run_client(body)
        self.assertEqual(started["question_type"], "locate_responsibility")
        self.assertEqual(result["mastery"]["recommended_tier"], 2)

    def test_business_errors_become_tool_errors(self):
        from fastmcp.exceptions import ToolError

        logging.disable(logging.CRITICAL)  # fastmcp 会把工具错误打到日志，这里是预期内的
        self.addCleanup(logging.disable, logging.NOTSET)

        async def body(client):
            await client.call_tool("start_check", {"tier": 3, "repo": self.repo, "path": "store.py",
                                                   "symbol": "StateStore.save"})

        with self.assertRaises(ToolError) as ctx:
            self.run_client(body)
        self.assertIn("第 3 档", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
