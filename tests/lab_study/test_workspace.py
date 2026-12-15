"""workspace.py 的离线测试：安全边界、文件列表、读代码片段。"""

import os
import tempfile
import unittest
from pathlib import Path

from lab_study import workspace


def make_repo(files: dict[str, str]) -> tuple[tempfile.TemporaryDirectory, Path]:
    """在临时目录里造一个假仓库，返回 (临时目录对象, 已解析的根路径)。"""

    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name).resolve()
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp, root


class SafePathTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.root = make_repo(
            {
                "src/app.py": "print('hi')\n",
                ".env": "OPENAI_API_KEY=should-never-be-read\n",
                "keys/server.pem": "-----BEGIN-----\n",
                "data/train.sqlite": "",
                "notes.bin": "binary",
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_accepts_relative_file_inside_repo(self):
        path = workspace._safe_workspace_doc_path(self.root, "src/app.py")
        self.assertEqual(path, self.root / "src" / "app.py")

    def test_accepts_windows_separators(self):
        path = workspace._safe_workspace_doc_path(self.root, "src\\app.py")
        self.assertEqual(path, self.root / "src" / "app.py")

    def test_rejects_traversal_absolute_and_empty_paths(self):
        for bad in ("../outside.py", "src/../app.py", "./src/app.py", str(self.root / "src/app.py"), "", "   "):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                workspace._safe_workspace_doc_path(self.root, bad)

    def test_rejects_secrets_and_binary_like_files(self):
        for bad in (".env", "keys/server.pem", "data/train.sqlite", "notes.bin"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                workspace._safe_workspace_doc_path(self.root, bad)

    def test_rejects_missing_file(self):
        with self.assertRaises(ValueError):
            workspace._safe_workspace_doc_path(self.root, "src/missing.py")

    def test_rejects_unresolved_root(self):
        # 根目录必须是已解析的真实路径，防止调用方传入会“漂移”的路径。
        with self.assertRaises(ValueError):
            workspace._safe_workspace_doc_path(self.root / "src" / "..", "src/app.py")

    def test_rejects_symlink_escape(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "secret.py"
        target.write_text("TOKEN = 1\n", encoding="utf-8")
        try:
            os.symlink(target, self.root / "src" / "link.py")
        except (OSError, NotImplementedError):
            self.skipTest("当前系统不允许创建符号链接")
        with self.assertRaises(ValueError):
            workspace._safe_workspace_doc_path(self.root, "src/link.py")


class WorkspaceFilesTest(unittest.TestCase):
    def test_lists_source_files_and_skips_noise(self):
        tmp, root = make_repo(
            {
                ".gitignore": "/benchmark_out/\nlogs/\n*.tmp\n",
                "README.md": "# demo\n",
                "train.py": "def main():\n    pass\n",
                "pkg/model.py": "class Model:\n    pass\n",
                "pkg/logs/run.py": "x = 1\n",
                "benchmark_out/result.py": "x = 1\n",
                ".venv/lib/site.py": "x = 1\n",
                "node_modules/lib/index.js": "x = 1\n",
                "__pycache__/train.py": "x = 1\n",
                ".env.local": "KEY=1\n",
                "my_secret.txt": "1\n",
                "image.png": "",
            }
        )
        self.addCleanup(tmp.cleanup)
        listed = [relative for relative, _ in workspace._workspace_files(root)]
        # 广度优先：先列根目录的文件（按名字排序），再进子目录。
        self.assertEqual(listed, ["README.md", "train.py", "pkg/model.py"])

    def test_paths_point_to_real_files(self):
        tmp, root = make_repo({"a.py": "x = 1\n"})
        self.addCleanup(tmp.cleanup)
        ((relative, path),) = list(workspace._workspace_files(root))
        self.assertEqual(relative, "a.py")
        self.assertEqual(path.read_text(encoding="utf-8"), "x = 1\n")


class ReadSnippetTest(unittest.TestCase):
    def setUp(self):
        lines = "\n".join(f"line {number}" for number in range(1, 301))
        self.tmp, self.root = make_repo({"big.py": lines + "\n", "empty.py": ""})

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_requested_window(self):
        snippet = workspace.read_workspace_snippet(self.root, "big.py", start_line=3, end_line=5)
        self.assertEqual(snippet["content"], "line 3\nline 4\nline 5")
        self.assertEqual((snippet["start_line"], snippet["end_line"]), (3, 5))
        self.assertEqual(snippet["total_lines"], 300)
        self.assertFalse(snippet["truncated_window"])

    def test_caps_window_at_200_lines(self):
        snippet = workspace.read_workspace_snippet(self.root, "big.py", start_line=1, end_line=300)
        self.assertEqual(snippet["end_line"], 200)
        self.assertTrue(snippet["truncated_window"])

    def test_clamps_start_past_end_of_file(self):
        snippet = workspace.read_workspace_snippet(self.root, "big.py", start_line=999, end_line=1000)
        self.assertEqual((snippet["start_line"], snippet["end_line"]), (300, 300))

    def test_empty_file(self):
        snippet = workspace.read_workspace_snippet(self.root, "empty.py", start_line=1, end_line=10)
        self.assertEqual(snippet["content"], "")
        self.assertEqual(snippet["total_lines"], 0)

    def test_rejects_invalid_line_range(self):
        for start, end in ((0, 5), (5, 4), ("1", 5)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                workspace.read_workspace_snippet(self.root, "big.py", start_line=start, end_line=end)

    def test_read_text_goes_through_safe_path(self):
        self.assertTrue(workspace._read_workspace_text(self.root, "big.py", None).startswith("line 1\n"))
        with self.assertRaises(ValueError):
            workspace._read_workspace_text(self.root, "../big.py", None)


if __name__ == "__main__":
    unittest.main()
