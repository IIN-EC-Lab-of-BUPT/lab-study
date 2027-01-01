"""workspace.py 的离线测试：安全边界、文件列表、读代码片段。"""

import os
import shutil
import subprocess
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
        path = workspace.safe_repo_path(self.root, "src/app.py")
        self.assertEqual(path, self.root / "src" / "app.py")

    def test_accepts_windows_separators(self):
        path = workspace.safe_repo_path(self.root, "src\\app.py")
        self.assertEqual(path, self.root / "src" / "app.py")

    def test_rejects_traversal_absolute_and_empty_paths(self):
        for bad in ("../outside.py", "src/../app.py", "./src/app.py", str(self.root / "src/app.py"), "", "   "):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                workspace.safe_repo_path(self.root, bad)

    def test_rejects_secrets_and_binary_like_files(self):
        for bad in (".env", "keys/server.pem", "data/train.sqlite", "notes.bin"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                workspace.safe_repo_path(self.root, bad)

    def test_rejects_missing_file(self):
        with self.assertRaises(ValueError):
            workspace.safe_repo_path(self.root, "src/missing.py")

    def test_rejects_unresolved_root(self):
        # 根目录必须是已解析的真实路径，防止调用方传入会“漂移”的路径。
        with self.assertRaises(ValueError):
            workspace.safe_repo_path(self.root / "src" / "..", "src/app.py")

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
            workspace.safe_repo_path(self.root, "src/link.py")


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
        listed = [relative for relative, _ in workspace.iter_repo_files(root)]
        # 广度优先：先列根目录的文件（按名字排序），再进子目录。
        self.assertEqual(listed, ["README.md", "train.py", "pkg/model.py"])

    def test_paths_point_to_real_files(self):
        tmp, root = make_repo({"a.py": "x = 1\n"})
        self.addCleanup(tmp.cleanup)
        ((relative, path),) = list(workspace.iter_repo_files(root))
        self.assertEqual(relative, "a.py")
        self.assertEqual(path.read_text(encoding="utf-8"), "x = 1\n")


class GitWorktreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "repo"
        self.root.mkdir()
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")

    def listed(self, root=None):
        return [relative for relative, _ in workspace.iter_repo_files(root or self.root)]

    def test_only_worktree_copies_are_skipped(self):
        cases = {  # .git 文件的内容 -> 目录里的代码该不该列出来
            "gitdir: D:/repo/.git/worktrees/feature": False,
            "gitdir: D:\\repo\\.git\\worktrees\\feature\n": False,
            "gitdir: ../../.git/worktrees/feature\n": False,  # git 也支持相对路径
            "gitdir: ../.git/modules/copy\n": True,  # 子模块是项目的一部分
            "gitdir: ../.git/modules/worktrees/copy\n": True,  # 恰好放在 worktrees/ 下的子模块
            "not a git file": True,
            "": True,
        }
        (self.root / "copy").mkdir()
        (self.root / "copy" / "app.py").write_text("x = 1\n", encoding="utf-8")
        for content, kept in cases.items():
            with self.subTest(content=content):
                (self.root / "copy" / ".git").write_text(content, encoding="utf-8")
                self.assertEqual(self.listed(), ["app.py", "copy/app.py"] if kept else ["app.py"])

    @unittest.skipUnless(shutil.which("git"), "需要 git")
    def test_real_worktree_inside_the_repo(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                           check=True, capture_output=True)

        git("init", "-q")
        git("add", "app.py")
        git("commit", "-q", "-m", "init")
        git("worktree", "add", "-q", ".claude/worktrees/feature", "-b", "feature")
        self.assertEqual(self.listed(), ["app.py"])
        # 学生直接在 worktree 里开会话时，它就是项目本身，照常扫描
        self.assertEqual(self.listed(self.root / ".claude" / "worktrees" / "feature"), ["app.py"])


class ReadSnippetTest(unittest.TestCase):
    def setUp(self):
        lines = "\n".join(f"line {number}" for number in range(1, 301))
        self.tmp, self.root = make_repo({"big.py": lines + "\n", "empty.py": ""})

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_requested_window(self):
        snippet = workspace.read_snippet(self.root, "big.py", start_line=3, end_line=5)
        self.assertEqual(snippet["content"], "line 3\nline 4\nline 5")
        self.assertEqual((snippet["start_line"], snippet["end_line"]), (3, 5))
        self.assertEqual(snippet["total_lines"], 300)
        self.assertFalse(snippet["truncated_window"])

    def test_caps_window_at_200_lines(self):
        snippet = workspace.read_snippet(self.root, "big.py", start_line=1, end_line=300)
        self.assertEqual(snippet["end_line"], 200)
        self.assertTrue(snippet["truncated_window"])

    def test_clamps_start_past_end_of_file(self):
        snippet = workspace.read_snippet(self.root, "big.py", start_line=999, end_line=1000)
        self.assertEqual((snippet["start_line"], snippet["end_line"]), (300, 300))

    def test_empty_file(self):
        snippet = workspace.read_snippet(self.root, "empty.py", start_line=1, end_line=10)
        self.assertEqual(snippet["content"], "")
        self.assertEqual(snippet["total_lines"], 0)

    def test_rejects_invalid_line_range(self):
        for start, end in ((0, 5), (5, 4), ("1", 5)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                workspace.read_snippet(self.root, "big.py", start_line=start, end_line=end)

    def test_read_text_goes_through_safe_path(self):
        self.assertTrue(workspace.read_repo_text(self.root, "big.py", None).startswith("line 1\n"))
        with self.assertRaises(ValueError):
            workspace.read_repo_text(self.root, "../big.py", None)


class RepoRootTest(unittest.TestCase):
    def test_walks_up_to_git_directory(self):
        tmp, root = make_repo({"pkg/sub/mod.py": "x = 1\n"})
        self.addCleanup(tmp.cleanup)
        (root / ".git").mkdir()
        self.assertEqual(workspace.resolve_repo_root(root / "pkg" / "sub"), root)
        self.assertEqual(workspace.resolve_repo_root(root / "pkg" / "sub" / "mod.py"), root)

    def test_git_file_counts_as_repo_root(self):
        # git worktree 和子模块里，.git 是一个文件而不是目录。
        tmp, root = make_repo({".git": "gitdir: /elsewhere\n", "a/b.py": ""})
        self.addCleanup(tmp.cleanup)
        self.assertEqual(workspace.resolve_repo_root(root / "a"), root)

    def test_falls_back_to_start_without_git(self):
        tmp, root = make_repo({"a/b.py": ""})
        self.addCleanup(tmp.cleanup)
        # 临时目录的上层也可能恰好在某个 git 仓库里，所以只断言结果是 a 或它的上层。
        found = workspace.resolve_repo_root(root / "a")
        self.assertTrue((root / "a").is_relative_to(found))

    def test_result_is_accepted_by_checked_root(self):
        tmp, root = make_repo({"a.py": ""})
        self.addCleanup(tmp.cleanup)
        (root / ".git").mkdir()
        self.assertEqual(workspace.checked_root(workspace.resolve_repo_root(str(root))), root)

    def test_missing_directory(self):
        with self.assertRaises(ValueError):
            workspace.resolve_repo_root(Path(tempfile.gettempdir()) / "lab-study-does-not-exist-123")


class QueryTermsTest(unittest.TestCase):
    def test_splits_english_words_and_chinese_bigrams(self):
        self.assertEqual(workspace.query_terms("Load 数据加载"), ["load", "数据", "据加", "加载"])

    def test_single_chinese_char_and_limits(self):
        self.assertEqual(workspace.query_terms("图"), ["图"])
        with self.assertRaises(ValueError):
            workspace.query_terms("   ")
        with self.assertRaises(ValueError):
            workspace.query_terms("x" * 201)


if __name__ == "__main__":
    unittest.main()
