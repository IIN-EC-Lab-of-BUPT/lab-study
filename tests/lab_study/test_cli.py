"""cli.py 的离线测试：SessionStart hook 要快、要安静、只读；mcp 命令转到 server。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab_study.cli import HOOK_HEADER, main, run_session_start_hook
from lab_study.ledger import Ledger
from lab_study.server import StudyService

STORE_SOURCE = (
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        if not name:\n"
    "            raise ValueError('empty')\n"
    "        return name\n"
)
SRC = Path(__file__).resolve().parents[2] / "src"


class FakeStdin(io.StringIO):
    def isatty(self):
        return False


class HookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.home = base / "home"
        self.root = base / "repo"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")
        env = mock.patch.dict(os.environ, {"LAB_STUDY_HOME": str(self.home), "LAB_STUDY_PROJECT_DIR": "",
                                           "CLAUDE_PROJECT_DIR": "", "LAB_STUDY_DEBUG": ""})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, payload, output_format="text") -> tuple[int, str]:
        stdin = FakeStdin(payload if isinstance(payload, str) else json.dumps(payload))
        stdout = io.StringIO()
        return run_session_start_hook(stdin, stdout, output_format), stdout.getvalue()

    def study_once(self):
        svc = StudyService(Ledger(self.home / "ledger.sqlite"))
        check_id = svc.start_check(1, str(self.root), "store.py", "StateStore.save")["check_id"]
        svc.record_attempt(check_id, "不太清楚", {"score": 2})

    def test_prints_progress_for_a_studied_repo(self):
        self.study_once()
        code, out = self.hook({"cwd": str(self.root), "source": "startup"})
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(HOOK_HEADER))
        self.assertIn("store.py::StateStore.save", out)
        self.assertIn("第 1 档待复核", out)
        self.assertLessEqual(len(out), 1700)

    def test_unfinished_interview_points_to_the_interview_skill(self):
        svc = StudyService(Ledger(self.home / "ledger.sqlite"))
        started = svc.start_interview(str(self.root))
        out = self.hook({"cwd": str(self.root), "source": "compact"})[1]
        self.assertIn(started["interview_id"], out)  # 上下文压缩后要靠它接着记录
        self.assertIn("按 interview skill 继续", out)

    def test_subdirectory_cwd_finds_the_repo(self):
        self.study_once()
        (self.root / "pkg").mkdir()
        self.assertIn(HOOK_HEADER, self.hook({"cwd": str(self.root / "pkg")})[1])

    def test_silent_without_ledger_and_does_not_create_one(self):
        self.assertEqual(self.hook({"cwd": str(self.root)}), (0, ""))
        self.assertFalse(self.home.exists())

    def test_silent_for_repo_without_records(self):
        Ledger(self.home / "ledger.sqlite")
        self.assertEqual(self.hook({"cwd": str(self.root)}), (0, ""))

    def test_silent_outside_git(self):
        self.study_once()
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(self.hook({"cwd": other}), (0, ""))

    def test_silent_on_bad_input_or_errors(self):
        self.study_once()
        self.assertEqual(self.hook("not json")[0], 0)
        self.assertEqual(self.hook({"cwd": str(self.root / "missing")}), (0, ""))
        with mock.patch("lab_study.ledger.Ledger.study_status", side_effect=RuntimeError("boom")):
            self.assertEqual(self.hook({"cwd": str(self.root)}), (0, ""))

    def test_antigravity_format_injects_one_system_message(self):
        self.study_once()
        for payload in ({"cwd": str(self.root)}, {"workspacePaths": [str(self.root)]}):
            code, out = self.hook(payload, "antigravity")
            self.assertEqual(code, 0)
            result = json.loads(out)
            self.assertEqual(list(result), ["injectSteps"])  # 它严格解析，多一个键就整条作废
            [step] = result["injectSteps"]
            self.assertTrue(step["systemMessage"]["systemMessage"].startswith(HOOK_HEADER))

    def test_antigravity_format_is_empty_object_when_nothing_to_say(self):
        self.assertEqual(self.hook({"cwd": str(self.root)}, "antigravity"), (0, "{}\n"))
        self.study_once()
        with mock.patch("lab_study.ledger.Ledger.study_status", side_effect=RuntimeError("boom")):
            self.assertEqual(self.hook({"cwd": str(self.root)}, "antigravity"), (0, "{}\n"))


class CommandTest(unittest.TestCase):
    def test_mcp_command_starts_server(self):
        with mock.patch("lab_study.server.main") as run_server:
            self.assertEqual(main(["mcp"]), 0)
        run_server.assert_called_once()

    def test_unknown_command_is_rejected(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            main(["serve"])

    def test_hook_process_is_fast_and_never_imports_fastmcp(self):
        """在全新的进程里跑 hook，和宿主一样从标准输入传 JSON。"""

        with tempfile.TemporaryDirectory() as home:
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]); from lab_study.cli import main; main(['hook', 'session-start']);"
                "print('FASTMCP_LOADED' if 'fastmcp' in sys.modules else 'FASTMCP_NOT_LOADED')"
            )
            env = {**os.environ, "LAB_STUDY_HOME": home}
            result = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], input=json.dumps({"cwd": home}),
                                    capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "FASTMCP_NOT_LOADED")


if __name__ == "__main__":
    unittest.main()
