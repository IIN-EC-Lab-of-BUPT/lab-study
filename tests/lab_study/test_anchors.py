"""anchors.py 的离线测试：符号门禁和三种漂移状态。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lab_study.anchors import (
    SmartAnchor,
    anchor_from_chunks,
    resolve_anchor_drift,
    validate_anchor,
)
from lab_study.symbols import chunk_text

STORE_SOURCE = (
    "# 文件用途：SQLite 状态存储层。\n"
    "import sqlite3\n\n"
    "class StateStore:\n"
    "    def save(self, name: str) -> str:\n"
    "        # PRAGMA journal_mode=WAL\n"
    "        return f'saved:{name}'\n"
)


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.write("store.py", STORE_SOURCE)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class SymbolGateTest(RepoTestCase):
    def test_rejects_hallucinated_or_unsafe_paths(self):
        for bad in ("non_existent_hallucinated.py", "../outside.py", ".env", ""):
            with self.subTest(path=bad):
                self.assertIsNone(validate_anchor(self.root, bad))

    def test_strict_symbol_must_exist(self):
        self.assertIsNone(validate_anchor(self.root, "store.py", "non_existent_symbol", strict_symbol=True))
        anchor = validate_anchor(self.root, "store.py", "StateStore.save", strict_symbol=True)
        self.assertEqual(
            (anchor.path, anchor.symbol, anchor.start_line, anchor.end_line),
            ("store.py", "StateStore.save", 5, 7),
        )
        self.assertEqual(len(anchor.content_hash), 16)

    def test_loose_symbol_matches_method_suffix(self):
        anchor = validate_anchor(self.root, "store.py", "save")
        self.assertEqual(anchor.symbol, "StateStore.save")

    def test_without_symbol_picks_first_named_block(self):
        anchor = validate_anchor(self.root, "store.py")
        self.assertEqual(anchor.symbol, "StateStore")

    def test_accepts_windows_separators(self):
        self.write("pkg/util.py", "def helper():\n    return 1\n")
        anchor = validate_anchor(self.root, "pkg\\util.py", "helper", strict_symbol=True)
        self.assertEqual(anchor.path, "pkg/util.py")

    def test_class_body_split_around_methods_becomes_one_anchor(self):
        source = "class Box:\n    a = 1\n\n    def get(self):\n        return self.a\n    b = 2\n"
        chunks = chunk_text("box.py", source)
        self.assertEqual([c.symbol for c in chunks], ["Box", "Box.get", "Box"])
        anchor = anchor_from_chunks("box.py", chunks, "Box", strict_symbol=True)
        self.assertEqual((anchor.start_line, anchor.end_line), (1, 6))

    def test_long_function_is_one_anchor(self):
        source = "def large():\n" + "\n".join(f"    v{i} = {i}" for i in range(180)) + "\n"
        chunks = chunk_text("large.py", source)
        anchor = anchor_from_chunks("large.py", chunks, "large", strict_symbol=True)
        self.assertEqual((anchor.start_line, anchor.end_line), (1, 181))


class DriftTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.anchor = validate_anchor(self.root, "store.py", "StateStore.save", strict_symbol=True)

    def test_exact_when_untouched(self):
        result = resolve_anchor_drift(self.root, self.anchor)
        self.assertEqual((result.status, result.drifted, result.relocated), ("exact", False, False))
        self.assertEqual(result.anchor, self.anchor)

    def test_relocated_when_lines_shift(self):
        self.write("store.py", "# header\n" * 5 + STORE_SOURCE)
        result = resolve_anchor_drift(self.root, self.anchor)
        self.assertEqual(result.status, "relocated")
        self.assertEqual(result.anchor.start_line, self.anchor.start_line + 5)
        self.assertEqual(result.anchor.content_hash, self.anchor.content_hash)

    def test_trailing_whitespace_does_not_count_as_change(self):
        self.write("store.py", STORE_SOURCE.replace("-> str:\n", "-> str:    \n"))
        self.assertEqual(resolve_anchor_drift(self.root, self.anchor).status, "exact")

    def test_drifted_when_body_changes_and_keeps_old_hash(self):
        self.write("store.py", "# header\n" * 2 + STORE_SOURCE.replace("saved:", "persisted:"))
        result = resolve_anchor_drift(self.root, self.anchor)
        self.assertEqual(result.status, "drifted")
        self.assertIn("变更", result.drift_reason)
        # 行号跟到符号的新位置，指纹保留旧值，下次检查仍会报 drifted。
        self.assertEqual(result.anchor.start_line, self.anchor.start_line + 2)
        self.assertEqual(result.anchor.content_hash, self.anchor.content_hash)
        self.assertEqual(resolve_anchor_drift(self.root, result.anchor).status, "drifted")

    def test_relocated_when_function_moves_under_new_name_unchanged(self):
        # 函数改名后内容（含 def 行）也变了，所以这里模拟“原样挪进另一个类”：块内容不变，符号名变了。
        moved = STORE_SOURCE.replace("class StateStore:", "class DiskStore:")
        self.write("store.py", moved)
        result = resolve_anchor_drift(self.root, self.anchor)
        self.assertEqual(result.status, "relocated")
        self.assertEqual(result.anchor.symbol, "DiskStore.save")

    def test_drifted_when_symbol_removed(self):
        self.write("store.py", "import sqlite3\n\ndef other():\n    return 0\n")
        result = resolve_anchor_drift(self.root, self.anchor)
        self.assertEqual(result.status, "drifted")
        self.assertIn("重构或移除", result.drift_reason)

    def test_drifted_when_file_deleted_or_empty(self):
        (self.root / "store.py").write_text("", encoding="utf-8")
        self.assertIn("为空", resolve_anchor_drift(self.root, self.anchor).drift_reason)
        (self.root / "store.py").unlink()
        self.assertIn("移除", resolve_anchor_drift(self.root, self.anchor).drift_reason)

    def test_to_dict_flattens_anchor_and_status(self):
        data = resolve_anchor_drift(self.root, self.anchor).to_dict()
        self.assertEqual(data["path"], "store.py")
        self.assertEqual(data["anchor_status"], "exact")


class SerializationTest(unittest.TestCase):
    def test_round_trip(self):
        anchor = SmartAnchor("train.py", "main", 12, 58, "9f2c4e1a7b3d5e60")
        self.assertEqual(SmartAnchor.from_dict(anchor.to_dict()), anchor)

    def test_fills_missing_lines_and_normalizes_path(self):
        anchor = SmartAnchor.from_dict({"path": "eval\\run.py", "symbol": "evaluate", "content_hash": "ab"})
        self.assertEqual((anchor.path, anchor.start_line, anchor.end_line), ("eval/run.py", 1, 1))

    def test_rejects_invalid_data(self):
        for bad in ({}, {"path": ""}, {"path": "a.py", "start_line": "x"}, {"path": "a.py", "start_line": 5, "end_line": 2}):
            with self.subTest(data=bad), self.assertRaises(ValueError):
                SmartAnchor.from_dict(bad)


if __name__ == "__main__":
    unittest.main()
