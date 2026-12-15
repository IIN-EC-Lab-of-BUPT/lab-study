"""符号定位与内容指纹：找出每个函数、类、方法在第几行，并给这段代码算指纹。

锚点、路线和出题都要回答“这个符号在哪几行、代码变没变”。宿主模型数行号会出错、
也算不了 SHA-256，所以这件事必须由确定的程序来做，每次结果都一样。

做法是把文件切成“块”（`CodeChunk`），每块记住文件、起止行号和符号名：

| 文件类型 | 切法 | 符号名 |
|---|---|---|
| `.py` / `.pyi` | 用 `ast`（语法树）按函数、类、方法切；不属于任何函数和类的代码归为 `module` | `func`、`Class.method` |
| 其他文件，或 Python 语法错误 | 按固定行数切 | `file` |

实验室仓库大部分是 Python，所以只给 Python 做了符号级的切法；
其他语言的文件仍能挂锚点，只是按行数定位。

函数、类、方法不论多长都是完整的一块，不拆：锚点要指向整个符号，拆开反而要再拼回去。
只有按行切的部分（`module` 块和兜底切法）每块最多 80 行，相邻两块重叠 12 行。

内容指纹（`compute_content_hash`）：去掉首尾空行和每行行尾空白后算 SHA-256，取前 16 位。
行尾多几个空格不算改动；缩进或逻辑一改，指纹就变，用来判断锚点是否“代码已演进”。

来源：旧版 `repo_search.py`。新旧名字对照：

| 新名字 | 旧名字 |
|---|---|
| `CodeChunk`（字段 `chunk_id`） | `EvidenceChunk`（字段 `evidence_id`） |
| `iter_corpus` | `_eligible_corpus` |

没有迁移的部分：三种检索类（只服务旧问答），以及 Markdown、YAML 和花括号语言
（TS/JS/Go/Rust/Java/C++）的切法（实验室路线基本只指向 Python 代码）。
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from lab_study.workspace import MAX_PROJECT_FILE_SIZE, iter_repo_files, read_repo_text

GENERIC_CHUNK_LINES = 80  # 兜底按行切时每块多少行
CHUNK_OVERLAP_LINES = 12  # 长块拆开时相邻两块重叠的行数

def compute_content_hash(content: str) -> str:
    """内容指纹：去掉首尾空行和每行行尾空白后算 SHA-256，取前 16 位十六进制。"""

    normalized = "\n".join(line.rstrip() for line in content.strip("\n").splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class CodeChunk:
    """一个代码块。行号从 1 开始，含两端。

    `symbol` 是函数名、类名、`Class.method`，或兜底名：`module`（Python 里不属于任何函数和类的代码）、
    `file`（非 Python 文件或语法错误时按行切出的块）。
    """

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
        # 符号块不按行数拆：再长的函数也是一块。
        content = "\n".join(self.lines[start - 1:end])
        if content.strip():
            self.chunks.append(_make_chunk(self.path, start, end, symbol, content))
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


def chunk_text(path: str, text: str) -> list[CodeChunk]:
    """Python 文件按语法树切；其他文件或解析失败时按行切。"""

    if Path(path).suffix.casefold() in {".py", ".pyi"}:
        parsed = _python_chunks(path, text)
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
