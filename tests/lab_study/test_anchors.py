"""anchors.py 的离线测试（迁移第一步：沿用旧版基于依赖图的用法）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lab_study.anchors import build_repo_graph, resolve_anchor_drift

STORE_SOURCE = (
    "# 文件用途：SQLite 状态存储层。\n"
    "import sqlite3\n\n"
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        # PRAGMA journal_mode=WAL\n"
    "        return f'saved:{name}'\n"
)


class AnchorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "store.py").write_text(STORE_SOURCE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_symbol_gate_rejects_hallucinated_paths_and_symbols(self):
        graph = build_repo_graph(self.root)
        self.assertIsNone(graph.validate_anchor("non_existent_hallucinated.py"))
        self.assertIsNone(graph.validate_anchor("../outside.py"))
        self.assertIsNone(graph.validate_anchor("store.py", "non_existent_symbol", strict_symbol=True))
        valid = graph.validate_anchor("store.py", "StateStore.save", strict_symbol=True)
        self.assertEqual((valid.path, valid.symbol, valid.start_line), ("store.py", "StateStore.save", 5))

    def test_heals_line_shift_and_flags_changed_code(self):
        anchor = build_repo_graph(self.root).validate_anchor("store.py", "StateStore.save", strict_symbol=True)
        self.assertEqual(resolve_anchor_drift(self.root, anchor).status, "exact")

        shifted = "\n".join(["# header line"] * 5) + "\n" + STORE_SOURCE
        (self.root / "store.py").write_text(shifted, encoding="utf-8")
        relocated = resolve_anchor_drift(self.root, anchor)
        self.assertEqual(relocated.status, "relocated")
        self.assertEqual(relocated.anchor.start_line, anchor.start_line + 5)

        (self.root / "store.py").write_text(shifted.replace("saved:", "persisted:"), encoding="utf-8")
        self.assertEqual(resolve_anchor_drift(self.root, anchor).status, "drifted")


if __name__ == "__main__":
    unittest.main()
