"""阅读路线：先给全貌，再给深挖候选。

新人学一个陌生仓库，顺序应该是自顶向下：先看清有哪几个模块、各管什么、谁调用谁，
再挑值得学的技术细节深挖。所以路线分两层，两层由不同的角色负责：

| 层 | 回答什么 | 谁负责 |
|---|---|---|
| 第一层：全貌 | 有哪些模块、各自职责、调用关系 | 本模块，确定性算法 |
| 第二层：深挖 | 哪些技术细节值得学、面试可能怎么问 | 宿主模型读代码后判断，从本模块给的候选里挑 |

“结构上核心”可以计算，“值得学”是判断题：一个被所有文件导入的 `config.py` PageRank 很高，
但读它学不到什么；一段带退避的重试逻辑可能只被调用一次，却是面试常问的点。
所以第二层不让 PageRank 直接拍板，只让它圈出候选范围，免得模型在几百个文件里大海捞针。

实现分四步：

1. **建依赖图**（`build_repo_graph`）：每个文件是一个节点。A 导入 B，就连一条 A → B 的边；
   A 用到了 B 里定义的名字，再连一条较弱的边。只解析 Python，其他文件只做节点、没有边。
2. **算重要性**（`RepoGraph.pagerank`）：被很多文件依赖的文件更核心。给了 `focus` 时，
   先按关键词给相关文件加权（Personalized PageRank），结果偏向主题相关的那片代码。
3. **全貌**（`generate_route` 的 `overview`）：选出入口和核心模块，按“调用方在前、
   被调用方在后”排序，附 Mermaid 图和每个模块的调用关系。
4. **深挖候选**（`generate_route` 的 `deep_dive_candidates`）：按 PageRank 取前几个文件，
   每个文件列出几个公开符号和它们被多少文件用到。每个候选都带锚点，已经过符号门禁。

MCP 只返回候选，不保存。标题和说明文字是模板，宿主模型可以改写。

来源：旧版 `repo_map.py`。新旧对照：

| 新 | 旧 |
|---|---|
| `generate_route`（同步，全貌 + 深挖候选两层） | `generate_learning_plan`（异步，一串步骤，内部调用模型润色） |
| `route_anchor` | `RepoGraph.validate_anchor` |
| 锚点相关 | 移到 `anchors.py` |

没有迁移的部分：模型润色、`build_compact_symbol_map_hint`（只服务旧问答）、
`TRAIT_PATTERNS` 仓库特征识别（只服务面试演练，用的是本项目自己的标识符），
以及 TS/JS 导入解析、Markdown 链接边和前端 `fetch` 边（实验室仓库大部分是 Python）。
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lab_study.anchors import GENERIC_SYMBOLS, SmartAnchor, anchor_from_chunks
from lab_study.symbols import CodeChunk, chunk_text, compute_content_hash, iter_corpus
from lab_study.workspace import query_terms

CODE_SUFFIXES = frozenset({".py", ".pyi"})
DOC_SUFFIXES = frozenset({".md", ".mdx", ".markdown", ".rst", ".txt"})
GOALS = ("overview", "feature", "concept")  # 了解全貌 / 追一个功能 / 弄懂一个概念
LEVELS = ("beginner", "intermediate", "experienced")

# 边的权重：直接导入模块最强，用到对方定义的名字较弱。
IMPORT_EDGE_WEIGHT = 2.5
FROM_IMPORT_EDGE_WEIGHT = 3.0
NAME_REFERENCE_EDGE_WEIGHT = 0.6

# 给了 focus 时，PageRank 先验里主题相关度占的比例，其余按默认先验。
FOCUS_PRIOR_SHARE = 0.8

# 这些目录下的代码默认不进路线，除非学生的 focus 明确提到它们。
AUXILIARY_DIRECTORIES = frozenset({"experiments", "benchmarks", "benchmark", "examples", "demos", "migrations"})
AUXILIARY_FOCUS_KEYWORDS = ("experiment", "benchmark", "example", "实验", "评测", "示例")
DATA_BOUNDARY_TOKENS = ("db", "store", "sqlite", "storage", "database", "dataset", "cache")


@dataclass
class FileNode:
    """依赖图里的一个文件。"""

    path: str
    line_count: int
    file_hash: str
    defined_symbols: list[str]
    chunks: list[CodeChunk]
    is_entrypoint: bool = False
    summary_hint: str = ""
    # 符号 → 有多少个别的文件用到了它。挑重点符号和深挖候选时用。
    symbol_usage: dict[str, int] = field(default_factory=dict)


def is_test_path(path: str) -> bool:
    parts = [p.casefold() for p in path.split("/")]
    name = parts[-1] if parts else ""
    return (
        "tests" in parts
        or "test" in parts
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def is_auxiliary_path(path: str) -> bool:
    parts = [p.casefold() for p in path.split("/")[:-1]]
    return any(seg in AUXILIARY_DIRECTORIES for seg in parts)


class RepoGraph:
    """仓库的依赖图。`out_edges[a][b]` 是 a → b 的边权，`in_edges` 是反向索引。"""

    def __init__(
        self,
        root: Path,
        merkle_hash: str,
        files: dict[str, FileNode],
        out_edges: dict[str, dict[str, float]],
        in_edges: dict[str, dict[str, float]],
    ):
        self.root = root
        self.merkle_hash = merkle_hash
        self.files = files
        self.out_edges = out_edges
        self.in_edges = in_edges

    def has_path(self, path: str) -> bool:
        return path.replace("\\", "/").strip() in self.files

    def pagerank(
        self,
        personalization: dict[str, float] | None = None,
        *,
        damping: float = 0.85,
        max_iter: int = 60,
        tol: float = 1e-7,
    ) -> dict[str, float]:
        """确定性的 (Personalized) PageRank，返回每个文件的分数，总和为 1。

        每一轮，每个文件把自己的分数按边权分给它依赖的文件；
        另有 `1 - damping` 的分数按“先验”重新分配。先验默认偏向源码、偏离测试，
        给了 `personalization` 时，先验改为“80% 按主题相关度 + 20% 按默认先验”：
        结果偏向主题相关的文件，其余文件仍按核心程度排序，不会全部变成 0。
        没有出边的文件（不依赖别人）把分数按先验均摊，避免分数“漏掉”。
        """

        nodes = sorted(self.files.keys())
        if not nodes:
            return {}
        prior = self._default_prior(nodes)
        if personalization:
            raw = {node: max(0.0, float(personalization.get(node, 0.0))) for node in nodes}
            total = sum(raw.values())
            if total > 0:
                # 旧版直接用相关度替换先验：只有一个文件命中、它又不依赖别人时，其余文件分数全是 0，
                # 路线后几步只能按文件名凑数。混入一部分默认先验来避免这个问题。
                prior = {
                    node: FOCUS_PRIOR_SHARE * raw[node] / total + (1 - FOCUS_PRIOR_SHARE) * prior[node]
                    for node in nodes
                }

        ranks = dict(prior)
        out_totals = {node: sum(self.out_edges.get(node, {}).values()) for node in nodes}

        for _ in range(max_iter):
            dangling_mass = sum(ranks[node] for node in nodes if out_totals[node] <= 0.0)
            next_ranks: dict[str, float] = {}
            for target in nodes:
                inbound = 0.0
                for src, weight in self.in_edges.get(target, {}).items():
                    denom = out_totals.get(src, 0.0)
                    if denom > 0:
                        inbound += ranks[src] * (weight / denom)
                next_ranks[target] = (1.0 - damping) * prior[target] + damping * (
                    inbound + dangling_mass * prior[target]
                )
            diff = sum(abs(next_ranks[node] - ranks[node]) for node in nodes)
            ranks = next_ranks
            if diff < tol:
                break
        return ranks

    @staticmethod
    def _default_prior(nodes: list[str]) -> dict[str, float]:
        """默认先验：根目录源码 > 子目录源码 > 其他文件 > 文档 > 实验代码 > 测试。"""

        weights: dict[str, float] = {}
        for path in nodes:
            suffix = Path(path).suffix.casefold()
            if is_test_path(path):
                weights[path] = 0.15
            elif is_auxiliary_path(path):
                weights[path] = 0.25
            elif suffix in CODE_SUFFIXES:
                weights[path] = 1.25 if "/" not in path else 1.0
            elif suffix in DOC_SUFFIXES:
                weights[path] = 0.35
            else:
                weights[path] = 0.4
        total = sum(weights.values()) or 1.0
        return {node: weights[node] / total for node in nodes}


_GRAPH_CACHE: dict[tuple[str, str], RepoGraph] = {}
MERKLE_SCHEMA_VERSION = "v3"


def compute_workspace_merkle(corpus: list[tuple[str, str]]) -> str:
    """整个仓库的指纹：所有 (路径, 内容指纹) 排序后再算一次哈希。任何文件变了它就变。"""

    hasher = hashlib.sha256(f"{MERKLE_SCHEMA_VERSION}\n".encode("utf-8"))
    for path, content in sorted(corpus, key=lambda item: item[0]):
        file_digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        hasher.update(f"{path}:{file_digest}\n".encode("utf-8"))
    return hasher.hexdigest()[:24]


def _extract_summary_hint(path: str, content: str) -> str:
    """一句话描述文件：优先取 `# 文件用途：` 注释，其次是模块 docstring 首行，再次是开头的 `#` 注释。"""

    lines = content.splitlines()
    for line in lines[:12]:
        stripped = line.strip()
        if stripped.startswith("# 文件用途："):
            return stripped.removeprefix("# 文件用途：").strip()[:100]
    if Path(path).suffix.casefold() in CODE_SUFFIXES:
        try:
            doc = ast.get_docstring(ast.parse(content))
            if doc:
                return " ".join(doc.splitlines()[0].split())[:100]
        except SyntaxError:
            pass
    for line in lines[:15]:
        stripped = line.strip()
        if stripped.startswith("# ") and len(stripped) > 2:
            return stripped[2:].strip()[:100]
    return ""


def _resolve_python_module(module_name: str, current_path: str, level: int, known_paths: set[str]) -> str | None:
    """把 `import a.b` 或 `from ..a import b` 解析成仓库里的文件路径；第三方库返回 None。

    `level` 是相对导入的点数：`from . import x` 为 1，`from .. import x` 为 2。
    """

    current_parts = current_path.split("/")[:-1]
    if level > 0:
        base_parts = current_parts[: max(0, len(current_parts) - (level - 1))]
        target_parts = [*base_parts, *[p for p in module_name.split(".") if p]]
    else:
        target_parts = [p for p in module_name.split(".") if p]
    if not target_parts:
        return None
    joined = "/".join(target_parts)
    for candidate in (f"{joined}.py", f"{joined}.pyi", f"{joined}/__init__.py"):
        if candidate in known_paths:
            return candidate
    return None


ENTRYPOINT_CALLS = frozenset({"ArgumentParser", "FastAPI"})


def _is_main_guard(stmt: ast.stmt) -> bool:
    """是不是顶层的 `if __name__ == "__main__":`。"""

    if not isinstance(stmt, ast.If) or not isinstance(stmt.test, ast.Compare):
        return False
    sides = [stmt.test.left, *stmt.test.comparators]
    has_name = any(isinstance(x, ast.Name) and x.id == "__name__" for x in sides)
    has_main = any(isinstance(x, ast.Constant) and x.value == "__main__" for x in sides)
    return has_name and has_main


def _is_entrypoint(tree: ast.Module) -> bool:
    """入口文件：有顶层 main 守卫，或者调用了 ArgumentParser / FastAPI。

    用语法树判断，不按子串匹配：旧版会把源码里写着 `"__name__ == '__main__'"` 这个字符串的文件误判成入口。
    """

    if any(_is_main_guard(stmt) for stmt in tree.body):
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in ENTRYPOINT_CALLS:
                return True
    return False


def build_repo_graph(root: str | Path) -> RepoGraph:
    """扫描仓库建依赖图。仓库内容没变时直接返回缓存（MCP 服务是常驻进程，缓存能省掉重复解析）。"""

    canonical_root = Path(root).resolve()
    corpus = list(iter_corpus(canonical_root))
    merkle = compute_workspace_merkle(corpus)
    cache_key = (os.path.normcase(str(canonical_root)), merkle)
    cached = _GRAPH_CACHE.get(cache_key)
    if cached is not None:
        return cached

    known_paths = {path for path, _ in corpus}
    files: dict[str, FileNode] = {}
    symbol_owners: dict[str, list[str]] = {}  # 顶层函数/类名 → 定义它的文件
    out_edges: dict[str, dict[str, float]] = {path: {} for path in known_paths}
    in_edges: dict[str, dict[str, float]] = {path: {} for path in known_paths}
    parsed_py: dict[str, ast.Module] = {}

    # 第一遍：建节点，记下每个文件定义了哪些顶层名字。
    for path, content in corpus:
        chunks = chunk_text(path, content)
        defined_symbols = list(dict.fromkeys(c.symbol for c in chunks if c.symbol not in GENERIC_SYMBOLS))
        is_python = Path(path).suffix.casefold() in CODE_SUFFIXES
        if is_python:
            try:
                tree = ast.parse(content)
            except (SyntaxError, ValueError):
                tree = None
            if tree is not None:
                parsed_py[path] = tree
                for stmt in tree.body:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        symbol_owners.setdefault(stmt.name, []).append(path)
        files[path] = FileNode(
            path=path,
            line_count=len(content.splitlines()),
            file_hash=compute_content_hash(content),
            defined_symbols=defined_symbols[:40],
            chunks=chunks,
            is_entrypoint=path in parsed_py and _is_entrypoint(parsed_py[path]),
            summary_hint=_extract_summary_hint(path, content),
        )

    def add_edge(src: str, dst: str, weight: float) -> None:
        if src == dst or src not in files or dst not in files:
            return
        out_edges[src][dst] = out_edges[src].get(dst, 0.0) + weight
        in_edges[dst][src] = in_edges[dst].get(src, 0.0) + weight

    # 第二遍：按导入语句和名字引用连边。
    names_used_by: dict[str, set[str]] = {}
    for path, tree in parsed_py.items():
        referenced_names: set[str] = set()
        names_used_by[path] = referenced_names
        imported_names: set[str] = set()  # `from x import name` 明确给出了来源的名字
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    resolved = _resolve_python_module(alias.name, path, 0, known_paths)
                    if resolved:
                        add_edge(path, resolved, IMPORT_EDGE_WEIGHT)
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_python_module(node.module or "", path, node.level or 0, known_paths)
                if resolved:
                    add_edge(path, resolved, FROM_IMPORT_EDGE_WEIGHT)
                for alias in node.names:
                    # `from pkg import mod` 里的 mod 可能本身是一个模块文件。
                    sub_mod = f"{node.module}.{alias.name}" if node.module else alias.name
                    sub_resolved = _resolve_python_module(sub_mod, path, node.level or 0, known_paths)
                    if sub_resolved:
                        add_edge(path, sub_resolved, FROM_IMPORT_EDGE_WEIGHT)
                    referenced_names.add(alias.name)
                    imported_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.Name):
                referenced_names.add(node.id)
            elif isinstance(node, ast.Attribute):
                referenced_names.add(node.attr)

        # 用到的名字只在 1–3 个文件里定义过才连边；`run`、`main` 这种到处都有的名字不可信。
        # 文件自己定义了这个名字，或者已经用 `from x import 名字` 写明了来源，就不再按名字猜。
        for sym_name in referenced_names:
            owners = symbol_owners.get(sym_name, [])
            if path in owners or sym_name in imported_names:
                continue
            if 1 <= len(owners) <= 3:
                for owner in owners:
                    add_edge(path, owner, NAME_REFERENCE_EDGE_WEIGHT)

    # 统计每个符号被多少个别的文件用到。
    # 方法 `StateStore.save` 要求那个文件同时用到了类名 `StateStore` 和方法名 `save`，
    # 否则 `close`、`to_dict` 这种很多类都有的方法名会被到处算上。
    for path, node in files.items():
        for symbol in node.defined_symbols:
            parts = symbol.split(".")
            node.symbol_usage[symbol] = sum(
                1
                for other, names in names_used_by.items()
                if other != path and parts[-1] in names and parts[0] in names
            )

    graph = RepoGraph(canonical_root, merkle, files, out_edges, in_edges)
    if len(_GRAPH_CACHE) > 16:
        _GRAPH_CACHE.clear()
    _GRAPH_CACHE[cache_key] = graph
    return graph


def route_anchor(graph: RepoGraph, path: str, symbol: str = "", *, strict_symbol: bool = False) -> SmartAnchor | None:
    """符号门禁：路径必须是图里的文件，符号必须在文件里找得到。复用图里已有的分块，不重新读文件。"""

    node = graph.files.get(str(path or "").replace("\\", "/").strip())
    if node is None:
        return None
    return anchor_from_chunks(node.path, node.chunks, symbol, strict_symbol=strict_symbol)


ROLE_LABELS = {
    "entrypoint": "入口",
    "core_hub": "核心枢纽",
    "data_boundary": "数据与存储",
    "domain_module": "支撑模块",
    "docs": "项目说明",
}


def classify_module_role(graph: RepoGraph, path: str) -> str:
    """按位置给模块贴一个角色标签，用于路线标题和架构图。"""

    if Path(path).suffix.casefold() in DOC_SUFFIXES:
        return "docs"
    node = graph.files[path]
    in_deg = len(graph.in_edges.get(path, {}))
    out_deg = len(graph.out_edges.get(path, {}))
    if node.is_entrypoint or (in_deg == 0 and out_deg > 0 and Path(path).suffix.casefold() in CODE_SUFFIXES):
        return "entrypoint"
    name_parts = re.split(r"[/_.\-]", path.casefold())
    if any(tok in name_parts for tok in DATA_BOUNDARY_TOKENS):
        return "data_boundary"
    if in_deg >= 2:
        return "core_hub"
    return "domain_module"


def build_mermaid(paths: list[str], graph: RepoGraph) -> str:
    """画一张只含选中文件的 Mermaid 流程图，最多 14 条最重的边。"""

    id_map = {path: f"M{i + 1}" for i, path in enumerate(paths)}
    lines = ["flowchart TD"]
    for path in paths:
        label = f"{path} · {ROLE_LABELS[classify_module_role(graph, path)]}".replace('"', "'")
        lines.append(f'    {id_map[path]}["{label}"]')
    selected = set(paths)
    edges = sorted(
        (
            (weight, src, dst)
            for src in paths
            for dst, weight in graph.out_edges.get(src, {}).items()
            if dst in selected
        ),
        key=lambda item: (-item[0], item[1], item[2]),
    )
    for _, src, dst in edges[:14]:
        lines.append(f"    {id_map[src]} --> {id_map[dst]}")
    return "\n".join(lines)


def _code_candidates(graph: RepoGraph, *, include_auxiliary: bool) -> list[str]:
    """候选文件：非测试的 Python 源码；主代码少于 3 个时放宽到实验目录，再不行就全部文件。"""

    primary = [
        p for p in graph.files
        if not is_test_path(p) and not is_auxiliary_path(p) and Path(p).suffix.casefold() in CODE_SUFFIXES
    ]
    if len(primary) >= 3 and not include_auxiliary:
        return primary
    all_code = [p for p in graph.files if not is_test_path(p) and Path(p).suffix.casefold() in CODE_SUFFIXES]
    return all_code or primary or list(graph.files)


def build_architecture_overview(root: str | Path, *, max_modules: int = 8) -> dict[str, Any]:
    """仓库全貌：最多 3 个入口，再按 PageRank 补足核心模块，附 Mermaid 图。"""

    graph = build_repo_graph(root)
    ranks = graph.pagerank()
    candidates = _code_candidates(graph, include_auxiliary=False)
    roles = {path: classify_module_role(graph, path) for path in candidates}

    entrypoints = sorted(
        (p for p in candidates if roles[p] == "entrypoint"),
        key=lambda p: (-len(graph.out_edges.get(p, {})), -ranks.get(p, 0.0), p),
    )
    hubs = sorted(
        (p for p in candidates if roles[p] != "entrypoint"),
        key=lambda p: (-ranks.get(p, 0.0), -len(graph.in_edges.get(p, {})), p),
    )
    selected = (entrypoints[:3] + hubs)[:max_modules]

    modules: list[dict[str, Any]] = []
    for path in selected:
        anchor = route_anchor(graph, path)
        if anchor is None:
            continue
        node = graph.files[path]
        modules.append(
            {
                "path": path,
                "role": roles[path],
                "role_label": ROLE_LABELS[roles[path]],
                "pagerank": round(ranks.get(path, 0.0), 4),
                "in_degree": len(graph.in_edges.get(path, {})),
                "out_degree": len(graph.out_edges.get(path, {})),
                "line_count": node.line_count,
                "key_symbols": node.defined_symbols[:6],
                "summary": node.summary_hint or f"包含 {', '.join(node.defined_symbols[:3]) or '模块逻辑'}",
                "anchor": anchor.to_dict(),
            }
        )

    return {
        "merkle_hash": graph.merkle_hash,
        "total_files": len(graph.files),
        "entrypoints": [m["path"] for m in modules if m["role"] == "entrypoint"],
        "modules": modules,
        "mermaid": build_mermaid([m["path"] for m in modules], graph),
    }


def compute_seed_weights(graph: RepoGraph, focus: str) -> dict[str, float]:
    """把学生的 focus 变成 Personalized PageRank 的初始权重。

    路径、符号名、文件描述里命中关键词，每次计 2.5 分；都没命中时，再看文件前几块代码，每次 1 分。
    """

    clean = " ".join(str(focus or "").split())
    if not clean:
        return {}
    try:
        terms = query_terms(clean[:200])
    except ValueError:
        return {}

    weights: dict[str, float] = {}
    for path, node in graph.files.items():
        if is_test_path(path):
            continue
        haystack = f"{path} {' '.join(node.defined_symbols)} {node.summary_hint}".casefold()
        score = sum(haystack.count(term) * 2.5 for term in terms)
        if score == 0:
            body_sample = "\n".join(c.content[:400] for c in node.chunks[:4]).casefold()
            score = sum(body_sample.count(term) * 1.0 for term in terms)
        if score > 0:
            weights[path] = score
    return weights


def caller_first_order(paths: list[str], graph: RepoGraph, ranks: dict[str, float]) -> list[str]:
    """拓扑排序：调用方在前、被调用方在后。

    每轮从“没有被剩余文件依赖”的文件里挑一个：入口优先，其次依赖别人多的，再次 PageRank 高的。
    遇到循环导入（大家都被依赖）时，就在剩余文件里按同样规则挑一个，打破循环。
    """

    subset = set(paths)
    in_deg = {p: 0 for p in paths}
    adj: dict[str, list[str]] = {p: [] for p in paths}
    for src in paths:
        for dst in graph.out_edges.get(src, {}):
            if dst in subset and src != dst:
                adj[src].append(dst)
                in_deg[dst] += 1

    ordered: list[str] = []
    remaining = set(paths)
    while remaining:
        ready = [p for p in remaining if in_deg[p] == 0] or list(remaining)
        ready.sort(key=lambda p: (0 if graph.files[p].is_entrypoint else 1, -len(adj[p]), -ranks.get(p, 0.0), p))
        chosen = ready[0]
        ordered.append(chosen)
        remaining.remove(chosen)
        for nxt in adj[chosen]:
            if nxt in remaining:
                in_deg[nxt] = max(0, in_deg[nxt] - 1)
    return ordered


def _pick_symbol(node: FileNode, focus: str) -> str:
    """一步里重点读哪个符号，按顺序选：

    1. 和 focus 互相包含的符号（学生点名要学的）；
    2. 入口文件里的 `main`；
    3. 被别的文件用得最多的公开符号（不以 `_` 开头）；
    4. 文件里第一个公开符号，再不行就第一个符号。
    """

    symbols = node.defined_symbols
    if not symbols:
        return ""
    lowered = focus.casefold().strip()
    if lowered:
        for symbol in symbols:
            if symbol.casefold() in lowered or lowered in symbol.casefold():
                return symbol
    if node.is_entrypoint and "main" in symbols:
        return "main"
    public = [sym for sym in symbols if not sym.split(".")[-1].startswith("_")]
    used = [sym for sym in public if node.symbol_usage.get(sym, 0) > 0]
    if used:
        # max 遇到并列时取第一个，也就是文件里靠前的那个，结果是确定的。
        return max(used, key=lambda sym: node.symbol_usage[sym])
    return (public or symbols)[0]


MAX_DEEP_DIVE_FILES = 8  # 深挖候选最多几个文件
MAX_SYMBOLS_PER_FILE = 3  # 每个候选文件最多列几个符号


def _module_entry(graph: RepoGraph, path: str, in_view: set[str], focus: str) -> dict[str, Any] | None:
    """全貌里的一个模块：职责描述、重点符号的锚点、在本视图内调用了谁、被谁调用。"""

    node = graph.files[path]
    anchor = route_anchor(graph, path, _pick_symbol(node, focus))
    if anchor is None:
        return None
    return {
        "path": path,
        "role_label": ROLE_LABELS[classify_module_role(graph, path)],
        "summary": node.summary_hint or f"核心符号：{', '.join(node.defined_symbols[:4]) or anchor.symbol}",
        "key_symbols": node.defined_symbols[:6],
        "calls": sorted(dst for dst in graph.out_edges.get(path, {}) if dst in in_view),
        "called_by": sorted(src for src in graph.in_edges.get(path, {}) if src in in_view),
        "anchor": anchor.to_dict(),
    }


def _symbol_candidates(graph: RepoGraph, path: str, focus: str) -> list[dict[str, Any]]:
    """一个文件里值得深挖的符号候选：公开符号，focus 命中的在前，其次被别的文件用得多的，再按行号。"""

    node = graph.files[path]
    lowered = focus.casefold().strip()
    public = [sym for sym in node.defined_symbols if not sym.split(".")[-1].startswith("_")]

    def sort_key(sym: str) -> tuple[int, int, int]:
        hit = bool(lowered) and (sym.casefold() in lowered or lowered in sym.casefold())
        anchor_line = next((c.start_line for c in node.chunks if c.symbol == sym), 0)
        return (0 if hit else 1, -node.symbol_usage.get(sym, 0), anchor_line)

    picked: list[dict[str, Any]] = []
    for symbol in sorted(public, key=sort_key):
        anchor = route_anchor(graph, path, symbol, strict_symbol=True)
        if anchor is None:
            continue
        picked.append({"symbol": symbol, "used_by_files": node.symbol_usage.get(symbol, 0), "anchor": anchor.to_dict()})
        if len(picked) >= MAX_SYMBOLS_PER_FILE:
            break
    return picked


def generate_route(
    root: str | Path,
    *,
    goal: str = "overview",
    focus: str = "",
    level: str = "beginner",
) -> dict[str, Any]:
    """生成两层候选路线（只返回，不保存）。

    第一层 `overview`（全貌）：
    - `goal="overview"`：入口和核心模块（最多 8 个，来自架构概览）。初学者且仓库有 README 时，
      `read_first` 给出 README，建议先读。
    - `goal="feature"` / `"concept"`：按 focus 加权的 PageRank 取前 5 个文件，也就是这个功能涉及的那片代码。
    模块按“调用方在前”排序，附 Mermaid 图。

    第二层 `deep_dive_candidates`（深挖候选）：按同一份 PageRank 取前 `MAX_DEEP_DIVE_FILES` 个
    源码文件，每个列出至多 `MAX_SYMBOLS_PER_FILE` 个公开符号。宿主模型从中挑 3–5 个值得学的点。
    """

    if goal not in GOALS:
        raise ValueError(f"goal 只能是 {', '.join(GOALS)}。")
    if level not in LEVELS:
        raise ValueError(f"level 只能是 {', '.join(LEVELS)}。")
    focus = str(focus or "").strip()
    if goal != "overview" and not focus:
        raise ValueError("goal 为 feature 或 concept 时必须提供 focus。")

    graph = build_repo_graph(root)
    seed_weights = compute_seed_weights(graph, focus)
    ranks = graph.pagerank(seed_weights or None)
    wants_auxiliary = any(kw in focus.casefold() for kw in AUXILIARY_FOCUS_KEYWORDS)
    candidates = _code_candidates(graph, include_auxiliary=wants_auxiliary)
    by_rank = sorted(candidates, key=lambda p: (-ranks.get(p, 0.0), -seed_weights.get(p, 0.0), p))

    # 第一层：全貌。
    if goal == "overview":
        overview_paths = [m["path"] for m in build_architecture_overview(root, max_modules=8)["modules"]]
    else:
        overview_paths = by_rank[:5]
    flow = caller_first_order(overview_paths, graph, ranks)
    in_view = set(flow)
    modules = [m for m in (_module_entry(graph, p, in_view, focus) for p in flow) if m is not None]
    read_first = "README.md" if level == "beginner" and "README.md" in graph.files else ""

    # 第二层：深挖候选。
    deep_dive: list[dict[str, Any]] = []
    for path in by_rank[:MAX_DEEP_DIVE_FILES]:
        symbols = _symbol_candidates(graph, path, focus)
        if not symbols:
            continue
        deep_dive.append(
            {
                "path": path,
                "role_label": ROLE_LABELS[classify_module_role(graph, path)],
                "pagerank": round(ranks.get(path, 0.0), 4),
                "summary": graph.files[path].summary_hint,
                "symbols": symbols,
            }
        )

    ranking = "按 focus 加权的 PageRank" if seed_weights else "全局 PageRank"
    return {
        "goal": goal,
        "focus": focus,
        "level": level,
        "merkle_hash": graph.merkle_hash,
        "summary": (
            f"全貌：{len(modules)} 个模块，调用方在前、被调用方在后。"
            f"深挖候选：按{ranking}选出的 {len(deep_dive)} 个文件，请从中挑 3–5 个值得学的点。"
        ),
        "overview": {
            "read_first": read_first,
            "mermaid": build_mermaid([m["path"] for m in modules], graph),
            "modules": modules,
        },
        "deep_dive_candidates": deep_dive,
    }
