"""仓库文件的安全边界：只读仓库里该读的文件，绝不越界。

MCP 工具收到的路径都来自模型，可能是编造的、带 `..` 的，或者指向密钥文件。
本模块是所有读文件操作的唯一入口，负责三件事：

1. `safe_repo_path`：把“仓库内相对路径”变成真实文件路径，越界、密钥、二进制文件一律拒绝。
2. `iter_repo_files`：列出仓库里值得读的源码和文档，跳过虚拟环境、缓存、构建产物和被
   `.gitignore` 忽略的目录，以及仓库里的 git worktree（同一份代码的副本，见 `_is_git_worktree`）。
3. `read_repo_text` / `read_snippet`：经过安全检查后读文件全文或一段行号窗口。

另有 `resolve_repo_root`：从任意目录往上找到 git 仓库根目录。

来源：旧版 `project_docs.py`。新旧名字对照：

| 新名字 | 旧名字 |
|---|---|
| `checked_root` | `_fixed_workspace_root` |
| `safe_repo_path` | `_safe_workspace_doc_path` |
| `iter_repo_files` | `_workspace_files` |
| `read_repo_text` | `_read_workspace_text` |
| `read_snippet` | `read_workspace_snippet` |
| `query_terms` | `_workspace_terms` |
| `resolve_repo_root` | （新增） |

旧版里的 FastMCP 搜索/读取工具、`ALLOWED_DOCS` 白名单和证据预算只服务旧问答，没有迁移。
"""

from __future__ import annotations

import os
import re
from collections import deque
from pathlib import Path
from typing import Iterator

MAX_QUERY_LENGTH = 200
MAX_PROJECT_FILES = 1500  # 最多列出多少个文件，防止超大仓库拖慢工具
MAX_PROJECT_FILE_SIZE: int | None = None  # 单文件读取上限（字符数），None 表示不限
MAX_SNIPPET_WINDOW_LINES = 200  # read_snippet 一次最多返回多少行

# 白名单：只有这些后缀的文件才算“源码或文档”。
WORKSPACE_SUFFIXES = frozenset(
    {
        ".adoc", ".bat", ".c", ".cfg", ".cmd", ".conf", ".cpp", ".cs", ".css",
        ".dart", ".go", ".h", ".hpp", ".htm", ".html", ".ini", ".ipynb", ".java",
        ".js", ".json", ".jsx", ".kt", ".md", ".mdx", ".mjs", ".ps1", ".php",
        ".properties", ".py", ".pyi", ".rb", ".rst", ".rs", ".scss", ".sh", ".sql",
        ".svelte", ".swift", ".toml", ".ts", ".tsx", ".txt", ".vue", ".xml", ".yaml",
        ".yml",
    }
)
# 黑名单：这些目录不是项目代码（依赖、缓存、构建产物、凭据），整个跳过。
EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git", ".hg", ".svn", ".venv", "venv", "env", "virtualenv", "node_modules",
        "bower_components", "site-packages", "vendor", "models", "model_cache", "model-cache",
        "huggingface", ".huggingface", ".cache", "cache", "caches", "__pycache__",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "dist", "build", "target",
        "coverage", "htmlcov", ".next", ".nuxt", ".turbo", "out", "generated", "artifacts",
        ".ssh", ".aws", ".azure", ".gnupg", "__pypackages__", ".nox", ".gradle",
        ".dart_tool", "cmake-build-debug", "cmake-build-release", "secrets", "credentials",
        "benchmark_data", "benchmarks_data", "deliverables", ".metrics", ".test-tmp",
        ".vscode", ".idea",
    }
)
EXCLUDED_FILENAMES = frozenset(
    {
        ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_ed25519", "credentials", "credentials.json",
        "secrets", "secrets.json", "secret.txt",
    }
)
EXCLUDED_SUFFIXES = frozenset(
    {
        ".key", ".pem", ".p12", ".pfx", ".crt", ".cer", ".der", ".asc", ".gpg",
        ".jks", ".keystore", ".sqlite", ".sqlite3", ".db", ".wal", ".shm", ".pyc",
        ".pyo", ".pt", ".pth", ".safetensors", ".onnx", ".parquet",
    }
)
# 文件名里出现这些词，就当作可能含密钥，不读。
SECRET_NAME_MARKERS = (
    "secret", "credential", "private_key", "id_rsa", "id_ed25519",
    "password", "api_key", "apikey", "access_token",
)


def _is_link(path: Path) -> bool:
    """符号链接或 Windows junction 都可能把路径带出仓库，统一当作链接拒绝。"""

    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _excluded_directory(name: str) -> bool:
    folded = name.casefold()
    return (
        folded in EXCLUDED_DIRECTORIES
        or folded.startswith((".venv", "venv", "virtualenv"))
        or "cache" in folded
        or folded.startswith(("env-", "env_", "env3"))
    )


def _excluded_relative_path(relative: Path) -> bool:
    """按目录名、文件名和后缀判断一个相对路径是否该跳过。"""

    parts = [part.casefold() for part in relative.parts]
    filename = parts[-1] if parts else ""
    if any(_excluded_directory(part) for part in parts[:-1]):
        return True
    if (
        filename.startswith(".env")
        or filename in EXCLUDED_FILENAMES
        or any(marker in filename for marker in SECRET_NAME_MARKERS)
    ):
        return True
    return Path(filename).suffix.casefold() in EXCLUDED_SUFFIXES


def resolve_repo_root(start: str | Path) -> Path:
    """从 `start` 往上找含 `.git` 的目录，返回它的真实路径。

    `.git` 可能是目录（普通克隆），也可能是文件（git worktree、子模块）。
    一直找不到时退回 `start` 本身，这样不在 git 里的项目也能用。
    """

    try:
        current = Path(start).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("项目目录不存在或不可访问。") from None
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return current


def checked_root(root: str | Path) -> Path:
    """确认根目录真实存在、不是链接，并且已经是解析后的真实路径。

    要求“已解析”是为了让后面的比较可靠：调用方先用 `resolve_repo_root`
    得到真实路径，再交给本模块的其他函数。
    """

    base = Path(root)
    if _is_link(base):
        raise ValueError("项目根目录不能是符号链接或 junction。")
    try:
        resolved = base.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("项目目录不存在或不可访问。") from None
    if os.path.normcase(str(resolved)) != os.path.normcase(str(base)):
        raise ValueError("项目根目录位置已发生变化。")
    return base


def safe_repo_path(root: str | Path, relative_path: str) -> Path:
    """把仓库内的相对路径解析成真实文件路径；任何越界或敏感的路径都抛 ValueError。"""

    if not isinstance(relative_path, str) or not relative_path.strip() or len(relative_path) > 500:
        raise ValueError("文件路径无效。")
    normalized = relative_path.replace("\\", "/")
    relative = Path(normalized)
    # 1. 只接受干净的相对路径：不能是绝对路径，不能有 ""、"."、".." 段。
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in normalized.split("/")):
        raise ValueError("文件路径必须是项目内的相对路径。")
    # 2. 黑名单和后缀白名单。
    if _excluded_relative_path(relative) or relative.suffix.casefold() not in WORKSPACE_SUFFIXES:
        raise ValueError("该文件类型或位置不在可读取范围内。")
    base = checked_root(root)
    # 3. 路径上的每一段都不能是链接。
    lexical = base
    for part in relative.parts:
        lexical = lexical / part
        if _is_link(lexical):
            raise ValueError("不允许通过符号链接读取文件。")
    # 4. 解析后仍在仓库内，并且是普通文件。
    try:
        candidate = (base / relative).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("指定的文件不存在或不可读取。") from None
    if not candidate.is_relative_to(base) or not candidate.is_file():
        raise ValueError("指定的文件不存在或不可读取。")
    if MAX_PROJECT_FILE_SIZE is not None and candidate.stat().st_size > MAX_PROJECT_FILE_SIZE:
        raise ValueError("该文件超过读取大小上限。")
    return candidate


def _gitignored_directory_rules(base: Path) -> tuple[set[str], set[str]]:
    """只解析根目录 `.gitignore` 里最简单的目录规则，例如 `/benchmark_data/`、`dist/`。

    返回 (只匹配根目录下的目录, 任意层级都匹配的目录名)。带通配符和 `!` 的规则跳过：
    这里只是为了少扫无关目录，不追求完整实现 gitignore 语法。
    """

    root_dirs: set[str] = set()
    any_dirs: set[str] = set()
    gitignore = base / ".gitignore"
    try:
        if gitignore.is_symlink() or not gitignore.is_file():
            return root_dirs, any_dirs
        lines = gitignore.read_text(encoding="utf-8", errors="ignore").splitlines()[:400]
    except OSError:
        return root_dirs, any_dirs

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith(("#", "!")) or not line.endswith("/"):
            continue
        if any(ch in line for ch in ("*", "?", "[")):
            continue
        anchored = line.startswith("/")
        cleaned = line.strip("/").casefold()
        if not cleaned:
            continue
        if anchored or "/" in cleaned:
            root_dirs.add(cleaned)
        else:
            any_dirs.add(cleaned)
    return root_dirs, any_dirs


def _is_gitignored_relative(relative: Path, root_dirs: set[str], any_dirs: set[str]) -> bool:
    if not root_dirs and not any_dirs:
        return False
    folded_parts = [p.casefold() for p in relative.parts]
    if any_dirs and any(part in any_dirs for part in folded_parts):
        return True
    if root_dirs:
        rel_posix = "/".join(folded_parts)
        for prefix in root_dirs:
            if rel_posix == prefix or rel_posix.startswith(f"{prefix}/"):
                return True
    return False


def _is_git_worktree(directory: Path) -> bool:
    """这个目录是不是 git worktree，也就是同一个仓库在另一个分支上的副本。

    Agent 常把 worktree 建在仓库里面（比如 `.claude/worktrees/`）。把副本也扫进来，
    同一个文件会出现好几遍，重要性排序和路线候选都会被带偏。
    worktree 根目录的 `.git` 是一个文件，内容是 `gitdir: <主仓库>/.git/worktrees/<名字>`。
    子模块的 `.git` 也是文件，但指向 `.git/modules/<路径>`，它是项目的一部分，不跳过。
    """

    marker = directory / ".git"
    try:
        if not marker.is_file():
            return False
        with marker.open(encoding="utf-8", errors="ignore") as file:
            first_line = file.readline(2000)
    except OSError:
        return False
    key, _, target = first_line.partition(":")
    parts = target.strip().replace("\\", "/").rstrip("/").split("/")
    # 子模块放在 worktrees/ 目录下时，会指向 .git/modules/worktrees/<名字>，要排除掉。
    return key == "gitdir" and len(parts) >= 3 and parts[-2] == "worktrees" and parts[-3] != "modules"


def iter_repo_files(root: str | Path) -> Iterator[tuple[str, Path]]:
    """按广度优先列出仓库文件，产出 (相对路径, 真实路径)。

    顺序是确定的：先列当前目录的文件，再进子目录，同层按名字排序（忽略大小写）。
    顺序确定，路线和测试结果才可复现。最多列 `MAX_PROJECT_FILES` 个。
    """

    base = checked_root(root)
    root_ignored, any_ignored = _gitignored_directory_rules(base)
    count = 0
    queue: deque[Path] = deque([base])

    while queue:
        current_path = queue.popleft()
        try:
            with os.scandir(current_path) as it:
                entries = list(it)
        except OSError:
            continue

        dir_names: list[str] = []
        file_names: list[str] = []
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    dir_names.append(entry.name)
                elif entry.is_file(follow_symlinks=False):
                    file_names.append(entry.name)
            except OSError:
                continue

        dir_names.sort(key=str.casefold)
        file_names.sort(key=str.casefold)

        for filename in file_names:
            relative = (current_path / filename).relative_to(base)
            if (
                _excluded_relative_path(relative)
                or _is_gitignored_relative(relative.parent, root_ignored, any_ignored)
                or relative.suffix.casefold() not in WORKSPACE_SUFFIXES
            ):
                continue
            try:
                path = safe_repo_path(base, relative.as_posix())
            except (OSError, ValueError):
                continue
            yield relative.as_posix(), path
            count += 1
            if count >= MAX_PROJECT_FILES:
                return

        for name in dir_names:
            child = current_path / name
            relative = child.relative_to(base)
            if (
                _excluded_directory(name)
                or _excluded_relative_path(relative)
                or _is_gitignored_relative(relative, root_ignored, any_ignored)
            ):
                continue
            if _is_link(child) or _is_git_worktree(child):
                continue
            try:
                resolved = child.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if resolved.is_relative_to(base) and resolved.is_dir():
                queue.append(child)


def query_terms(query: str) -> list[str]:
    """把一句查询拆成匹配用的词：英文按单词，中文按相邻两个字。

    路线生成用它把学生的 `focus`（比如“数据加载”）和文件内容对上。
    """

    text = " ".join(query.split())
    if not text:
        raise ValueError("query 不能为空。")
    if len(text) > MAX_QUERY_LENGTH:
        raise ValueError(f"query 最长为 {MAX_QUERY_LENGTH} 个字符。")
    terms = [term.casefold() for term in re.findall(r"[A-Za-z0-9_]+", text)]
    for phrase in re.findall(r"[㐀-鿿]+", text):
        if len(phrase) == 1:
            # 旧版这里会把单个汉字加两次，迁移时顺手修正。
            terms.append(phrase)
        else:
            terms.extend(phrase[index:index + 2] for index in range(len(phrase) - 1))
    return terms


def read_repo_text(root: str | Path, relative_path: str, limit: int | None = None) -> str:
    """经过安全检查后读文件全文；`limit` 不为 None 时最多读 `limit + 1` 个字符。"""

    base = checked_root(root)
    path = safe_repo_path(base, relative_path)
    with path.open("r", encoding="utf-8") as document:
        # 打开之后再检查一遍：防止“检查完、打开前”这段时间里路径被换成链接。
        current_root = base.resolve(strict=True)
        current_path = path.resolve(strict=True)
        if (
            os.path.normcase(str(current_root)) != os.path.normcase(str(base))
            or not current_path.is_relative_to(current_root)
        ):
            raise ValueError("文件不能逃逸出项目目录。")
        cursor = current_root
        for part in path.relative_to(base).parts:
            cursor = cursor / part
            if _is_link(cursor):
                raise ValueError("不允许通过符号链接读取文件。")
        if not os.path.samestat(os.fstat(document.fileno()), os.stat(path)):
            raise ValueError("文件路径在读取期间发生变化。")
        content = document.read() if limit is None else document.read(limit + 1)
    return content


def read_snippet(
    root: str | Path,
    relative_path: str,
    *,
    start_line: int = 1,
    end_line: int = 80,
) -> dict[str, object]:
    """读一段行号窗口（行号从 1 开始，含两端），最多 `MAX_SNIPPET_WINDOW_LINES` 行。

    起始行超过文件末尾时，退到最后一行；窗口被截短时 `truncated_window` 为 True。
    """

    if type(start_line) is not int or type(end_line) is not int or start_line < 1 or end_line < start_line:
        raise ValueError("行号范围无效：start_line 和 end_line 必须是满足 1 <= start <= end 的正整数。")
    base = checked_root(root)
    normalized = relative_path.replace("\\", "/")
    lines = read_repo_text(base, normalized, MAX_PROJECT_FILE_SIZE).splitlines()
    total_lines = len(lines)
    if total_lines == 0:
        return {
            "path": normalized,
            "start_line": 1,
            "end_line": 1,
            "total_lines": 0,
            "content": "",
            "truncated_window": False,
        }
    actual_start = min(start_line, total_lines)
    capped_end = min(end_line, actual_start + MAX_SNIPPET_WINDOW_LINES - 1, total_lines)
    return {
        "path": normalized,
        "start_line": actual_start,
        "end_line": capped_end,
        "total_lines": total_lines,
        "content": "\n".join(lines[actual_start - 1 : capped_end]),
        "truncated_window": end_line > capped_end,
    }
