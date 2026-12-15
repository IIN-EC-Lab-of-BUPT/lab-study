"""routes.py 的离线测试（迁移第一步：移植旧版依赖图和架构概览的用例）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lab_study.routes import build_architecture_overview, build_repo_graph, compute_seed_weights

FILES = {
    "cli.py": (
        "# 文件用途：命令行主入口。\n"
        "from service import run_workflow\n\n"
        "def main():\n"
        "    return run_workflow('demo')\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ),
    "service.py": (
        "# 文件用途：核心编排服务。\n"
        "import asyncio\n"
        "from store import StateStore\n\n"
        "def run_workflow(task_name: str) -> str:\n"
        "    lock = asyncio.Lock()\n"
        "    store = StateStore()\n"
        "    return store.save(task_name)\n"
    ),
    "store.py": (
        "# 文件用途：SQLite 状态存储层。\n"
        "import sqlite3\n\n"
        "class StateStore:\n"
        "    def save(self, name: str) -> str:\n"
        "        # PRAGMA journal_mode=WAL\n"
        "        return f'saved:{name}'\n"
    ),
    "billing.py": (
        "# 文件用途：独立计费计算器。\n"
        "def compute_invoice_total(cents: int) -> float:\n"
        "    return round(cents / 100.0, 2)\n"
    ),
}


class RouteTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        for name, text in FILES.items():
            self.write(name, text)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class GraphTest(RouteTestCase):
    def test_pagerank_is_deterministic_and_focus_shifts_top_module(self):
        graph = build_repo_graph(self.root)
        global_ranks = graph.pagerank()
        self.assertEqual(global_ranks, graph.pagerank())
        self.assertGreater(global_ranks["store.py"], global_ranks["cli.py"])
        focused = graph.pagerank(compute_seed_weights(graph, "compute_invoice_total billing"))
        self.assertEqual(max(focused, key=focused.get), "billing.py")

    def test_overview_lists_entrypoint_and_skips_noise(self):
        self.write(".gitignore", "/custom_dataset/\n")
        self.write("benchmark_data/foreign.py", "if __name__ == '__main__':\n    pass\n")
        self.write("custom_dataset/dump.py", "DUMP = True\n")
        self.write(
            "experiments/eval_runner.py",
            "from service import run_workflow\nif __name__ == '__main__':\n    run_workflow('eval')\n",
        )
        graph = build_repo_graph(self.root)
        self.assertNotIn("benchmark_data/foreign.py", graph.files)
        self.assertNotIn("custom_dataset/dump.py", graph.files)
        overview = build_architecture_overview(self.root)
        paths = [m["path"] for m in overview["modules"]]
        self.assertIn("cli.py", overview["entrypoints"])
        self.assertTrue({"cli.py", "service.py", "store.py"} <= set(paths))
        self.assertNotIn("experiments/eval_runner.py", paths)


if __name__ == "__main__":
    unittest.main()
