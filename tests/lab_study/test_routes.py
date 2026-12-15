"""routes.py 的离线测试：依赖图、PageRank、架构概览和路线生成。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lab_study.routes import (
    build_architecture_overview,
    build_repo_graph,
    caller_first_order,
    compute_seed_weights,
    generate_route,
    route_anchor,
)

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

    def test_focus_on_isolated_file_keeps_others_ranked_by_structure(self):
        # 只有 billing 命中 focus，且它不依赖别人：其余文件仍要按核心程度排序，而不是全为 0。
        graph = build_repo_graph(self.root)
        seeds = compute_seed_weights(graph, "invoice")
        self.assertEqual(set(seeds), {"billing.py"})
        focused = graph.pagerank(seeds)
        self.assertEqual(max(focused, key=focused.get), "billing.py")
        self.assertAlmostEqual(sum(focused.values()), 1.0)
        self.assertTrue(all(score > 0 for score in focused.values()))
        self.assertGreater(focused["store.py"], focused["service.py"])
        self.assertGreater(focused["service.py"], focused["cli.py"])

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


class EdgeTest(RouteTestCase):
    def test_import_edges_follow_imports(self):
        graph = build_repo_graph(self.root)
        self.assertIn("service.py", graph.out_edges["cli.py"])
        self.assertIn("store.py", graph.out_edges["service.py"])
        self.assertIn("cli.py", graph.in_edges["service.py"])
        self.assertEqual(graph.out_edges["billing.py"], {})

    def test_relative_and_package_imports(self):
        self.write("pkg/__init__.py", "")
        self.write("pkg/model.py", "class Model:\n    pass\n")
        self.write("pkg/train.py", "from .model import Model\nfrom . import utils\n")
        self.write("pkg/utils.py", "def seed():\n    return 0\n")
        self.write("run.py", "import pkg.train\n")
        graph = build_repo_graph(self.root)
        self.assertIn("pkg/model.py", graph.out_edges["pkg/train.py"])
        self.assertIn("pkg/utils.py", graph.out_edges["pkg/train.py"])
        self.assertIn("pkg/train.py", graph.out_edges["run.py"])

    def test_name_reference_edges_skip_common_names(self):
        # `helper` 在 4 个文件里都有定义，名字引用不可信，不连边。
        for name in ("a.py", "b.py", "c.py", "d.py"):
            self.write(name, "def helper():\n    return 1\n")
        self.write("user.py", "x = helper\ny = compute_invoice_total\n")
        graph = build_repo_graph(self.root)
        self.assertEqual(set(graph.out_edges["user.py"]), {"billing.py"})

    def test_syntax_error_file_is_a_node_without_edges(self):
        self.write("broken.py", "def broken(:\n")
        graph = build_repo_graph(self.root)
        self.assertIn("broken.py", graph.files)
        self.assertEqual(graph.out_edges["broken.py"], {})

    def test_graph_is_cached_until_code_changes(self):
        first = build_repo_graph(self.root)
        self.assertIs(build_repo_graph(self.root), first)
        self.write("billing.py", FILES["billing.py"] + "\nTAX = 0.1\n")
        self.assertIsNot(build_repo_graph(self.root), first)

    def test_route_anchor_is_the_symbol_gate(self):
        graph = build_repo_graph(self.root)
        self.assertIsNone(route_anchor(graph, "missing.py"))
        self.assertIsNone(route_anchor(graph, "store.py", "nope", strict_symbol=True))
        self.assertEqual(route_anchor(graph, "store.py", "save").symbol, "StateStore.save")


class OrderTest(RouteTestCase):
    def test_callers_come_before_callees(self):
        graph = build_repo_graph(self.root)
        ranks = graph.pagerank()
        order = caller_first_order(["store.py", "service.py", "cli.py"], graph, ranks)
        self.assertEqual(order, ["cli.py", "service.py", "store.py"])

    def test_import_cycle_still_orders_every_file(self):
        self.write("x.py", "from y import fy\ndef fx():\n    return fy()\n")
        self.write("y.py", "from x import fx\ndef fy():\n    return fx()\n")
        graph = build_repo_graph(self.root)
        order = caller_first_order(["x.py", "y.py"], graph, graph.pagerank())
        self.assertEqual(sorted(order), ["x.py", "y.py"])


class GenerateRouteTest(RouteTestCase):
    def test_overview_route_for_beginner_starts_with_readme(self):
        self.write("README.md", "# Demo\nRun cli.py\n")
        self.write("tests/test_store.py", "from store import StateStore\n")
        route = generate_route(self.root, goal="overview", level="beginner")
        paths = [s["anchor"]["path"] for s in route["steps"]]
        self.assertEqual(paths[0], "README.md")
        self.assertIn("项目说明", route["steps"][0]["title"])
        self.assertLess(paths.index("cli.py"), paths.index("service.py"))
        self.assertLess(paths.index("service.py"), paths.index("store.py"))
        self.assertNotIn("tests/test_store.py", paths)
        self.assertEqual([s["id"] for s in route["steps"]], [f"step-{i}" for i in range(1, len(paths) + 1)])

    def test_steps_carry_valid_anchor_and_concept_key(self):
        route = generate_route(self.root, goal="overview", level="experienced")
        self.assertNotIn("README.md", [s["anchor"]["path"] for s in route["steps"]])
        for step in route["steps"]:
            anchor = step["anchor"]
            self.assertEqual(step["concept_key"], f"{anchor['path']}::{anchor['symbol']}")
            self.assertEqual(len(anchor["content_hash"]), 16)
            for key in ("title", "why", "read_guide", "summary"):
                self.assertTrue(step[key])
        self.assertTrue(route["mermaid"].startswith("flowchart TD"))

    def test_feature_route_follows_focus(self):
        # 假仓库只有 4 个文件，全部进路线；这里检查 focus 选中的符号，以及排序仍是调用方在前。
        route = generate_route(self.root, goal="feature", focus="compute_invoice_total")
        by_path = {s["anchor"]["path"]: s for s in route["steps"]}
        self.assertEqual(by_path["billing.py"]["anchor"]["symbol"], "compute_invoice_total")
        self.assertEqual(route["steps"][0]["anchor"]["path"], "cli.py")
        self.assertIn("focus", route["summary"])

    def test_route_is_deterministic(self):
        self.assertEqual(
            generate_route(self.root, goal="concept", focus="StateStore"),
            generate_route(self.root, goal="concept", focus="StateStore"),
        )

    def test_rejects_bad_arguments(self):
        for kwargs in ({"goal": "everything"}, {"level": "guru"}, {"goal": "feature", "focus": "  "}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                generate_route(self.root, **kwargs)

    def test_empty_repo_gives_empty_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            route = generate_route(Path(tmp).resolve())
        self.assertEqual(route["steps"], [])


class EntrypointAndSymbolTest(RouteTestCase):
    def test_string_mentioning_main_guard_is_not_an_entrypoint(self):
        self.write("detector.py", "PATTERN = \"__name__ == '__main__'\"\n")
        self.write("server.py", "from fastapi import FastAPI\napp = FastAPI()\n")
        self.write("cli2.py", "import argparse\nparser = argparse.ArgumentParser()\n")
        graph = build_repo_graph(self.root)
        self.assertFalse(graph.files["detector.py"].is_entrypoint)
        self.assertTrue(graph.files["server.py"].is_entrypoint)
        self.assertTrue(graph.files["cli2.py"].is_entrypoint)
        self.assertTrue(graph.files["cli.py"].is_entrypoint)

    def test_symbol_usage_counts_other_files(self):
        graph = build_repo_graph(self.root)
        self.assertEqual(graph.files["store.py"].symbol_usage["StateStore"], 1)
        self.assertEqual(graph.files["billing.py"].symbol_usage["compute_invoice_total"], 0)

    def test_step_prefers_main_then_most_used_public_symbol(self):
        self.write(
            "util.py",
            "def _private():\n    return 0\n\ndef rarely():\n    return 1\n\ndef popular():\n    return 2\n",
        )
        self.write("u1.py", "from util import popular\n")
        self.write("u2.py", "from util import popular, rarely\n")
        self.write("cli.py", "def helper():\n    return 0\n\ndef main():\n    helper()\n\nif __name__ == '__main__':\n    main()\n")
        graph = build_repo_graph(self.root)
        self.assertEqual(route_anchor(graph, "util.py", _pick("util.py", graph)).symbol, "popular")
        self.assertEqual(_pick("cli.py", graph), "main")


def _pick(path, graph):
    from lab_study.routes import _pick_symbol

    return _pick_symbol(graph.files[path], "")


if __name__ == "__main__":
    unittest.main()
