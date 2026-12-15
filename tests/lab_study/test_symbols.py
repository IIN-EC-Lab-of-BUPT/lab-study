"""symbols.py 的离线测试：Python 符号定位和内容指纹。

Python 分块用例迁自旧版 tests/shared/test_repo_search.py。
"""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

from lab_study.symbols import (
    CodeChunk,
    _PythonChunkBuilder,
    _ast_start,
    iter_corpus,
    chunk_text,
    compute_content_hash,
)


class ChunkTextTest(unittest.TestCase):
    def test_python_chunks_keep_symbol_names_and_source_lines(self):
        source = """import asyncio

class Client:
    def connect(self, endpoint):
        return endpoint

    async def close(self):
        await asyncio.sleep(0)

def create_client(endpoint):
    return Client().connect(endpoint)
"""

        chunks = chunk_text("client.py", source)

        self.assertTrue(any(chunk.symbol == "Client" and "class Client" in chunk.content for chunk in chunks))
        self.assertTrue(any(chunk.symbol == "Client.connect" and chunk.start_line == 4 for chunk in chunks))
        self.assertTrue(any(chunk.symbol == "Client.close" and chunk.start_line == 7 for chunk in chunks))
        self.assertTrue(any(chunk.symbol == "create_client" and "return Client()" in chunk.content for chunk in chunks))

    def test_python_chunking_preserves_class_prefixes_and_module_level_code(self):
        source = """class Outer:
    class Inner:
        def run(self):
            return 1

if __name__ == "__main__":
    Outer.Inner().run()
"""

        chunks = chunk_text("nested.py", source)

        self.assertIn("Outer.Inner.run", {chunk.symbol for chunk in chunks})
        self.assertTrue(any(chunk.symbol == "module" and '__name__' in chunk.content for chunk in chunks))

    def test_python_chunks_include_decorators_and_class_member_gaps(self):
        source = """class Store:
    marker = "before"

    @property
    def value(self):
        return self.marker
    label = "after"

    class Nested:
        value = 1
"""
        decorated = "@cache\ndef load():\n    return 1\n"

        chunks = chunk_text("store.py", source)
        decorated_chunks = chunk_text("decorated.py", decorated)
        store_chunks = [chunk for chunk in chunks if chunk.symbol == "Store"]

        self.assertEqual([(chunk.start_line, chunk.end_line) for chunk in store_chunks], [(1, 3), (7, 8)])
        self.assertTrue(any(chunk.symbol == "Store.value" and chunk.start_line == 4 for chunk in chunks))
        self.assertTrue(any(chunk.symbol == "Store.Nested" and "value = 1" in chunk.content for chunk in chunks))
        self.assertEqual(decorated_chunks[0].start_line, 1)
        self.assertIn("@cache", decorated_chunks[0].content)

    def test_ast_and_chunk_builder_default_to_one_based_source_lines(self):
        builder = _PythonChunkBuilder("source.py", ["value = 1"])
        builder.add_range(0, 1, "module")

        self.assertEqual(_ast_start(ast.AST()), 1)
        self.assertEqual(builder.chunks[0].start_line, 1)

    def test_python_chunking_keeps_module_code_before_and_after_classes(self):
        source = """# module preamble
VALUE = 1

class Store:
    def read(self):
        return VALUE
# module footer
DONE = 2
"""

        chunks = chunk_text("module.py", source)
        module_chunks = [chunk for chunk in chunks if chunk.symbol == "module"]

        self.assertEqual([(chunk.start_line, chunk.end_line) for chunk in module_chunks], [(1, 3), (7, 8)])
        self.assertIn("# module preamble", module_chunks[0].content)
        self.assertIn("DONE = 2", module_chunks[1].content)

    def test_python_chunking_handles_empty_and_invalid_source(self):
        self.assertEqual(chunk_text("empty.py", ""), [])
        invalid = chunk_text("invalid.py", "def broken(:\n")
        self.assertEqual(len(invalid), 1)
        self.assertEqual(invalid[0].symbol, "file")

    def test_long_function_stays_one_chunk(self):
        source = "def large():\n" + "\n".join(f"    value_{index} = {index}" for index in range(300))

        chunks = chunk_text("large.py", source)

        self.assertEqual([(c.symbol, c.start_line, c.end_line) for c in chunks], [("large", 1, 301)])

    def test_long_module_code_is_still_split_by_lines(self):
        source = "\n".join(f"value_{index} = {index}" for index in range(169))

        chunks = chunk_text("settings.py", source)

        self.assertEqual(
            [(c.symbol, c.start_line, c.end_line) for c in chunks],
            [("module", 1, 80), ("module", 69, 148), ("module", 137, 169)],
        )

    def test_plain_text_fallback_keeps_exact_chunk_boundaries(self):
        source = "\n".join(f"line_{index}" for index in range(1, 170))

        chunks = chunk_text("notes.txt", source)

        self.assertEqual(
            [(chunk.start_line, chunk.end_line) for chunk in chunks],
            [(1, 80), (69, 148), (137, 169)],
        )

    def test_non_python_files_fall_back_to_line_chunks(self):
        for path, text, last_line in (
            ("README.md", "# Guide\nRead here\n", 2),
            ("config.yml", "database:\n  pool_size: 8\n", 2),
            ("app.ts", "export function load() {\n  return 1;\n}\n", 3),
        ):
            with self.subTest(path=path):
                (chunk,) = chunk_text(path, text)
                self.assertEqual((chunk.symbol, chunk.start_line, chunk.end_line), ("file", 1, last_line))


class ContentHashTest(unittest.TestCase):
    def test_ignores_trailing_whitespace_and_outer_blank_lines(self):
        self.assertEqual(
            compute_content_hash("def f():\n    return 1\n"),
            compute_content_hash("\ndef f():   \n    return 1\t\n\n"),
        )
        self.assertEqual(len(compute_content_hash("x")), 16)

    def test_changes_when_code_or_indentation_changes(self):
        base = compute_content_hash("def f():\n    return 1")
        self.assertNotEqual(base, compute_content_hash("def f():\n    return 2"))
        self.assertNotEqual(base, compute_content_hash("def f():\n  return 1"))

    def test_chunk_exposes_hash_of_its_content(self):
        (chunk,) = chunk_text("a.py", "def f():\n    return 1\n")
        self.assertIsInstance(chunk, CodeChunk)
        self.assertEqual(chunk.content_hash, compute_content_hash("def f():\n    return 1"))

    def test_chunk_id_is_stable_across_runs(self):
        source = "def f():\n    return 1\n"
        self.assertEqual(chunk_text("a.py", source)[0].chunk_id, chunk_text("a.py", source)[0].chunk_id)
        self.assertNotEqual(chunk_text("a.py", source)[0].chunk_id, chunk_text("b.py", source)[0].chunk_id)


class CorpusTest(unittest.TestCase):
    def test_yields_readable_files_through_workspace_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / ".env").write_text("KEY=1\n", encoding="utf-8")
            (root / "bad.py").write_bytes(b"\xff\xfe not utf-8")
            self.assertEqual(list(iter_corpus(root)), [("a.py", "x = 1\n")])


if __name__ == "__main__":
    unittest.main()
