"""把源码文件切成“块”，并给每块算内容指纹。

块（`CodeChunk`）是锚点、路线和出题共同的最小单位：一个函数、一个方法、
一段模块级代码、一个 Markdown 小节或一个 YAML 顶层键。每块记住自己所在的文件、
起止行号和符号名（例如 `Trainer.step`），所以能回答“这个符号在第几行”。

切法按文件类型选：

| 文件类型 | 切法 | 符号名 |
|---|---|---|
| `.py` / `.pyi` | 用 `ast` 按函数、类、方法切；类之间的模块级代码归为 `module` | `func`、`Class.method` |
| TS/JS/Go/Rust/Java/C++ 等 | 用正则找声明行，再数花括号找到结尾 | 函数或类名 |
| Markdown | 按标题切，子标题的块嵌在父标题的块里 | 标题文字 |
| YAML | 按顶层键切 | 键名 |
| 其他，或解析失败 | 按固定行数切 | `file` |

太长的块按 120 行（兜底切法 80 行）拆开，相邻两块重叠 12 行，避免一句话被从中间切断。

内容指纹（`compute_content_hash`）：去掉每行行尾空白后算 SHA-256，取前 16 位。
只改缩进以外的空白不会变，代码一改就变，用来判断锚点是否“代码已演进”。

来源：旧版 `repo_search.py`。新旧名字对照：

| 新名字 | 旧名字 |
|---|---|
| `CodeChunk`（字段 `chunk_id`） | `EvidenceChunk`（字段 `evidence_id`） |
| `iter_corpus` | `_eligible_corpus` |

旧版的三种检索类（基线、FTS5/BM25、BM25 × 向量混合检索）只服务旧问答，没有迁移。
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from lab_study.workspace import MAX_PROJECT_FILE_SIZE, iter_repo_files, read_repo_text

MAX_CHUNK_LINES = 120  # 函数、类、小节等“有结构”的块最长多少行
GENERIC_CHUNK_LINES = 80  # 兜底按行切时每块多少行
CHUNK_OVERLAP_LINES = 12  # 长块拆开时相邻两块重叠的行数
BRACE_CODE_SUFFIXES = frozenset(
    {
        ".ts", ".tsx", ".js", ".jsx", ".mjs",
        ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".hpp",
    }
)


def compute_content_hash(content: str) -> str:
    """内容指纹：去掉首尾空行和每行行尾空白后算 SHA-256，取前 16 位十六进制。"""

    normalized = "\n".join(line.rstrip() for line in content.strip("\n").splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class CodeChunk:
    """一个代码块。行号从 1 开始，含两端；`symbol` 是函数名、`Class.method`、标题或 `module`/`file`。"""

    chunk_id: str
    path: str
    start_line: int
    end_line: int
    symbol: str
    content: str

    @property
    def content_hash(self) -> str:
        return compute_content_hash(self.content)


def _chunk_id(path: str, start_line: int, end_line: int, symbol: str, content: str) -> str:
    """块编号：位置和内容都参与计算，同一块在同一份代码里编号永远相同。"""

    source = f"{path}\0{start_line}\0{end_line}\0{symbol}\0{content}"
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _make_chunk(path: str, start_line: int, end_line: int, symbol: str, content: str) -> CodeChunk:
    clean = content.strip("\n")
    return CodeChunk(
        chunk_id=_chunk_id(path, start_line, end_line, symbol, clean),
        path=path,
        start_line=start_line,
        end_line=end_line,
        symbol=symbol,
        content=clean,
    )


def _line_chunks(
    path: str,
    lines: list[str],
    start: int,
    end: int,
    symbol: str,
    *,
    max_lines: int,
    overlap: int,
) -> list[CodeChunk]:
    """把第 start..end 行按 max_lines 切成若干块，相邻两块重叠 overlap 行；空白块跳过。"""

    chunks = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + max_lines - 1)
        content = "\n".join(lines[cursor - 1:chunk_end])
        if content.strip():
            chunks.append(_make_chunk(path, cursor, chunk_end, symbol, content))
        if chunk_end == end:
            break
        cursor = chunk_end - overlap + 1
    return chunks


def _ast_start(node: ast.AST) -> int:
    """函数或类真正的起始行：有装饰器时从第一个装饰器算起。"""

    starts = [getattr(node, "lineno", 1)]
    starts.extend(getattr(item, "lineno", starts[0]) for item in getattr(node, "decorator_list", []))
    return min(starts)


class _PythonChunkBuilder:
    """按 AST 切 Python 文件：先切函数、类和方法，最后把没被覆盖的行收成 `module` 块。"""

    def __init__(self, path: str, lines: list[str]):
        self.path = path
        self.lines = lines
        self.chunks: list[CodeChunk] = []
        self.covered = [False] * len(lines)

    def add_range(self, start: int, end: int, symbol: str) -> None:
        start = max(1, start)
        end = min(len(self.lines), end)
        if start > end:
            return
        self.chunks.extend(
            _line_chunks(
                self.path, self.lines, start, end, symbol,
                max_lines=MAX_CHUNK_LINES,
                overlap=CHUNK_OVERLAP_LINES,
            )
        )
        for line_number in range(start, end + 1):
            self.covered[line_number - 1] = True

    def process_class(self, node: ast.ClassDef, parent: str = "") -> None:
        class_name = f"{parent}.{node.name}" if parent else node.name
        children = [
            child for child in node.body
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        class_end = getattr(node, "end_lineno", _ast_start(node))
        if not children:
            self.add_range(_ast_start(node), class_end, class_name)
            return

        cursor = _ast_start(node)
        for child in children:
            child_start = _ast_start(child)
            if cursor < child_start:
                self._add_nonempty_range(cursor, child_start - 1, class_name)
            child_end = getattr(child, "end_lineno", child_start)
            if isinstance(child, ast.ClassDef):
                self.process_class(child, class_name)
            else:
                self.add_range(child_start, child_end, f"{class_name}.{child.name}")
            cursor = child_end + 1
        self._add_nonempty_range(cursor, class_end, class_name)

    def _add_nonempty_range(self, start: int, end: int, symbol: str) -> None:
        if start <= end and "\n".join(self.lines[start - 1:end]).strip():
            self.add_range(start, end, symbol)

    def add_module_gaps(self) -> None:
        index = 0
        while index < len(self.lines):
            if self.covered[index] or not self.lines[index].strip():
                index += 1
                continue
            start = index + 1
            while index < len(self.lines) and not self.covered[index]:
                index += 1
            self.chunks.extend(
                _line_chunks(
                    self.path, self.lines, start, index, "module",
                    max_lines=GENERIC_CHUNK_LINES,
                    overlap=CHUNK_OVERLAP_LINES,
                )
            )

    def build(self, tree: ast.Module) -> list[CodeChunk]:
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                self.process_class(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.add_range(_ast_start(node), getattr(node, "end_lineno", node.lineno), node.name)
        self.add_module_gaps()
        return self.chunks


def _python_chunks(path: str, text: str) -> list[CodeChunk] | None:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError):
        return None
    lines = text.splitlines()
    if not lines:
        return []
    return _PythonChunkBuilder(path, lines).build(tree)


def _markdown_chunks(path: str, text: str) -> list[CodeChunk] | None:
    lines = text.splitlines()
    headings = []
    for index, line in enumerate(lines, start=1):
        match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))
    if not headings:
        return None
    chunks = []
    if headings[0][0] > 1:
        chunks.extend(_line_chunks(path, lines, 1, headings[0][0] - 1, "preamble", max_lines=MAX_CHUNK_LINES, overlap=CHUNK_OVERLAP_LINES))
    for heading_index, (start, level, title) in enumerate(headings):
        end = len(lines)
        for next_start, next_level, _ in headings[heading_index + 1:]:
            if next_level <= level:
                end = next_start - 1
                break
        chunks.extend(_line_chunks(path, lines, start, end, title, max_lines=MAX_CHUNK_LINES, overlap=CHUNK_OVERLAP_LINES))
    return chunks


def _yaml_chunks(path: str, text: str) -> list[CodeChunk] | None:
    lines = text.splitlines()
    keys = []
    for index, line in enumerate(lines, start=1):
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(?:#.*)?$", line)
        if match:
            keys.append((index, match.group(1)))
    if not keys:
        return None
    chunks = []
    if keys[0][0] > 1:
        chunks.extend(_line_chunks(path, lines, 1, keys[0][0] - 1, "preamble", max_lines=MAX_CHUNK_LINES, overlap=CHUNK_OVERLAP_LINES))
    for key_index, (start, key) in enumerate(keys):
        end = keys[key_index + 1][0] - 1 if key_index + 1 < len(keys) else len(lines)
        chunks.extend(_line_chunks(path, lines, start, end, key, max_lines=MAX_CHUNK_LINES, overlap=CHUNK_OVERLAP_LINES))
    return chunks


_BRACE_DECL_PATTERNS = (
    re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+|public\s+|private\s+|final\s+)*(?:class|interface|type|enum|struct|trait)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>"
    ),
    re.compile(
        r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\("
    ),
    re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\b"
    ),
)


def _strip_line_comments_and_strings(line: str) -> str:
    cleaned = re.sub(r"//.*$", "", line)
    cleaned = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`', '""', cleaned)
    return cleaned


def _brace_language_chunks(path: str, text: str) -> list[CodeChunk] | None:
    lines = text.splitlines()
    if not lines:
        return []
    declarations: list[tuple[int, int, str]] = []
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        matched_symbol = ""
        for pattern in _BRACE_DECL_PATTERNS:
            m = pattern.match(line)
            if m:
                matched_symbol = m.group(1)
                break
        if not matched_symbol:
            idx += 1
            continue

        start_line = idx + 1
        depth = 0
        opened = False
        scan = idx
        while scan < total:
            sanitized = _strip_line_comments_and_strings(lines[scan])
            opens = sanitized.count("{")
            closes = sanitized.count("}")
            if opens > 0:
                opened = True
            depth += opens - closes
            if opened and depth <= 0:
                break
            if not opened and ";" in sanitized and scan >= idx:
                break
            if not opened and scan - idx >= 6:
                break
            scan += 1

        end_line = min(total, scan + 1)
        declarations.append((start_line, end_line, matched_symbol))
        idx = max(idx + 1, end_line)

    if not declarations:
        return None

    covered = [False] * total
    chunks: list[CodeChunk] = []
    for start, end, symbol in declarations:
        chunks.extend(
            _line_chunks(
                path,
                lines,
                start,
                end,
                symbol,
                max_lines=MAX_CHUNK_LINES,
                overlap=CHUNK_OVERLAP_LINES,
            )
        )
        for ln in range(start, end + 1):
            covered[ln - 1] = True

    cursor = 0
    while cursor < total:
        if covered[cursor] or not lines[cursor].strip():
            cursor += 1
            continue
        gap_start = cursor + 1
        while cursor < total and not covered[cursor]:
            cursor += 1
        chunks.extend(
            _line_chunks(
                path,
                lines,
                gap_start,
                cursor,
                "module",
                max_lines=GENERIC_CHUNK_LINES,
                overlap=CHUNK_OVERLAP_LINES,
            )
        )

    chunks.sort(key=lambda item: (item.start_line, item.end_line))
    return chunks


def chunk_text(path: str, text: str) -> list[CodeChunk]:
    """按文件后缀选切法；专用切法解析失败（返回 None）时退回按行切。"""

    suffix = Path(path).suffix.casefold()
    if suffix in {".py", ".pyi"}:
        parsed = _python_chunks(path, text)
        if parsed is not None:
            return parsed
    elif suffix in BRACE_CODE_SUFFIXES:
        parsed = _brace_language_chunks(path, text)
        if parsed is not None:
            return parsed
    elif suffix in {".md", ".mdx", ".markdown"}:
        parsed = _markdown_chunks(path, text)
        if parsed is not None:
            return parsed
    elif suffix in {".yaml", ".yml"}:
        parsed = _yaml_chunks(path, text)
        if parsed is not None:
            return parsed
    lines = text.splitlines()
    return _line_chunks(
        path, lines, 1, len(lines), "file",
        max_lines=GENERIC_CHUNK_LINES,
        overlap=CHUNK_OVERLAP_LINES,
    )


def iter_corpus(root: str | Path) -> Iterator[tuple[str, str]]:
    """逐个产出仓库里可读文件的 (相对路径, 全文)；读不了的文件（编码错误等）直接跳过。"""

    for relative, _ in iter_repo_files(root):
        try:
            content = read_repo_text(root, relative, MAX_PROJECT_FILE_SIZE)
        except (OSError, UnicodeError, ValueError):
            continue
        yield relative, content
