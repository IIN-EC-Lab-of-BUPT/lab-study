"""智能锚点：记住“哪个文件、哪个符号、第几行、内容指纹”，代码变了也能找回来。

路线的每一步、每条掌握记录、每条踩坑记录都挂一个锚点（`SmartAnchor`）。
本模块做两件事：

1. **符号门禁**（`validate_anchor`）：模型说“去看 `store.py` 的 `StateStore.save`”，
   先确认这个文件和符号真的存在，再生成锚点。编造的路径和符号一律返回 None。
2. **漂移检查**（`resolve_anchor_drift`）：拿旧锚点去对照现在的代码，结论有三种：

   | 状态 | 含义 | 例子 |
   |---|---|---|
   | `exact` | 原样：位置和内容都没变 | 没人动过这段代码 |
   | `relocated` | 行号挪了，内容没变，自动更新行号 | 上面加了 5 行注释 |
   | `drifted` | 代码已演进：内容变了或找不到了，提示复核 | 函数体被改了、被删了 |

   判断靠内容指纹（见 `chunking.compute_content_hash`），不靠行号：行号只是“上次在哪”，
   指纹才说明“还是不是同一段代码”。

本模块只依赖单个文件的分块结果，不需要整个仓库的依赖图，所以检查一个锚点只读一个文件。

来源：旧版 `repo_map.py`。新旧对照：

| 新 | 旧 |
|---|---|
| `validate_anchor(root, path, symbol)` | `RepoGraph.validate_anchor(path, symbol)`（依赖图的方法） |
| `anchor_from_chunks` | `RepoGraph.validate_anchor` 的核心逻辑 |
| `SmartAnchor.from_dict` | （新增，读 `.study/` 和账本时用） |

依赖图、PageRank 和路线生成留给 `routes.py`。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from lab_study.chunking import CodeChunk, chunk_text, compute_content_hash
from lab_study.workspace import MAX_PROJECT_FILE_SIZE, read_repo_text

# 这些是“没有具体符号”时的兜底块名，选默认锚点时尽量避开。
GENERIC_SYMBOLS = frozenset({"module", "file", "preamble"})


@dataclass(frozen=True)
class SmartAnchor:
    """指向一段代码的锚点。`path` 是仓库内相对路径，行号从 1 开始、含两端。"""

    path: str
    symbol: str
    start_line: int
    end_line: int
    content_hash: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SmartAnchor":
        """从 YAML / JSON / 数据库读回锚点；缺字段或类型不对时抛 ValueError。"""

        try:
            anchor = cls(
                path=str(data["path"]).replace("\\", "/").strip(),
                symbol=str(data.get("symbol") or "").strip(),
                start_line=int(data.get("start_line") or 1),
                end_line=int(data.get("end_line") or data.get("start_line") or 1),
                content_hash=str(data.get("content_hash") or "").strip(),
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError("锚点至少需要 path，行号必须是整数。") from None
        if not anchor.path or anchor.start_line < 1 or anchor.end_line < anchor.start_line:
            raise ValueError("锚点的 path 不能为空，行号必须满足 1 <= start_line <= end_line。")
        return anchor


@dataclass(frozen=True)
class AnchorResolution:
    """一次漂移检查的结果。`anchor` 是检查后的锚点：`relocated` 时已更新为新行号。"""

    anchor: SmartAnchor
    status: str  # "exact" | "relocated" | "drifted"
    drifted: bool
    relocated: bool
    drift_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.anchor.to_dict(),
            "anchor_status": self.status,
            "drifted": self.drifted,
            "relocated": self.relocated,
            "drift_reason": self.drift_reason,
        }


def _normalize_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip()


def _read_chunks(root: str | Path, path: str) -> list[CodeChunk] | None:
    """经过 workspace 安全边界读文件并分块；文件不存在、越界或读不了时返回 None。"""

    try:
        content = read_repo_text(Path(root).resolve(), path, MAX_PROJECT_FILE_SIZE)
    except (OSError, UnicodeError, ValueError):
        return None
    return chunk_text(path, content)


def anchor_from_chunks(
    path: str,
    chunks: Sequence[CodeChunk],
    symbol: str = "",
    *,
    strict_symbol: bool = False,
) -> SmartAnchor | None:
    """在一个文件的分块里找符号，生成锚点。

    查找顺序：
    1. 精确匹配符号名。一个长函数可能被拆成几块，合并成一个锚点（首块起、末块止）。
    2. `strict_symbol=False` 时允许模糊匹配：`save` 能找到 `StateStore.save`。
    3. 没给符号时，取文件里第一个有名字的块（跳过 `module` 等兜底块）。

    `strict_symbol=True` 且找不到符号时返回 None：这就是“符号门禁”。
    """

    normalized = _normalize_path(path)
    if not chunks:
        return None
    clean_symbol = str(symbol or "").strip()
    if clean_symbol:
        exact = [c for c in chunks if c.symbol == clean_symbol]
        if exact:
            first, last = exact[0], exact[-1]
            return SmartAnchor(
                path=normalized,
                symbol=clean_symbol,
                start_line=first.start_line,
                end_line=last.end_line,
                content_hash=compute_content_hash("\n".join(c.content for c in exact)),
            )
        if strict_symbol:
            return None
        lower_target = clean_symbol.casefold()
        partial = [
            c for c in chunks
            if c.symbol.casefold().endswith(f".{lower_target}") or lower_target in c.symbol.casefold()
        ]
        if partial:
            chosen = partial[0]
            return SmartAnchor(
                path=normalized,
                symbol=chosen.symbol,
                start_line=chosen.start_line,
                end_line=chosen.end_line,
                content_hash=chosen.content_hash,
            )

    primary = next((c for c in chunks if c.symbol not in GENERIC_SYMBOLS), chunks[0])
    return SmartAnchor(
        path=normalized,
        symbol=primary.symbol,
        start_line=primary.start_line,
        end_line=primary.end_line,
        content_hash=primary.content_hash,
    )


def validate_anchor(
    root: str | Path,
    path: str,
    symbol: str = "",
    *,
    strict_symbol: bool = False,
) -> SmartAnchor | None:
    """符号门禁：文件必须真实存在且在安全范围内，符号必须能在文件里找到，否则返回 None。"""

    normalized = _normalize_path(path)
    chunks = _read_chunks(root, normalized)
    if not chunks:
        return None
    return anchor_from_chunks(normalized, chunks, symbol, strict_symbol=strict_symbol)


def _relocated(anchor: SmartAnchor, reason: str) -> AnchorResolution:
    return AnchorResolution(anchor=anchor, status="relocated", drifted=False, relocated=True, drift_reason=reason)


def _drifted(anchor: SmartAnchor, reason: str) -> AnchorResolution:
    return AnchorResolution(anchor=anchor, status="drifted", drifted=True, relocated=False, drift_reason=reason)


def resolve_anchor_drift(root: str | Path, anchor: SmartAnchor) -> AnchorResolution:
    """拿旧锚点对照现在的代码，返回 exact / relocated / drifted。

    按以下顺序判断：
    1. 文件读不了或为空 → drifted。
    2. 同名符号还在：
       a. 它所有块合起来的指纹等于旧指纹 → 行号也没变就是 exact，否则 relocated；
       b. 它其中某一块的指纹等于旧指纹（旧锚点只指向长函数的一段）→ 同上；
       c. 指纹都对不上 → drifted。行号更新到符号现在的位置，但指纹保留旧值，
          这样下次检查仍是 drifted，直到有人重新确认并生成新锚点。
    3. 同名符号没了，但同一文件里有块的指纹等于旧指纹（函数被改名或挪进类里）→ relocated。
    4. 都找不到 → drifted。
    """

    chunks = _read_chunks(root, anchor.path)
    if chunks is None:
        return _drifted(anchor, "关联源码文件已移除或当前不可读取，建议刷新路线。")
    if not chunks:
        return _drifted(anchor, "关联源码文件已为空，建议复核。")

    symbol_chunks = [c for c in chunks if c.symbol == anchor.symbol] if anchor.symbol else []
    if symbol_chunks:
        first, last = symbol_chunks[0], symbol_chunks[-1]
        combined_hash = compute_content_hash("\n".join(c.content for c in symbol_chunks))
        if combined_hash == anchor.content_hash:
            if first.start_line == anchor.start_line and last.end_line == anchor.end_line:
                return AnchorResolution(anchor=anchor, status="exact", drifted=False, relocated=False)
            healed = SmartAnchor(anchor.path, anchor.symbol, first.start_line, last.end_line, combined_hash)
            return _relocated(healed, f"行号已自动重定位至 L{healed.start_line}–L{healed.end_line}")

        for c in symbol_chunks:
            if c.content_hash == anchor.content_hash:
                if c.start_line == anchor.start_line and c.end_line == anchor.end_line:
                    return AnchorResolution(anchor=anchor, status="exact", drifted=False, relocated=False)
                healed = SmartAnchor(anchor.path, anchor.symbol, c.start_line, c.end_line, c.content_hash)
                return _relocated(healed, f"行号已自动重定位至 L{healed.start_line}–L{healed.end_line}")

        moved = SmartAnchor(anchor.path, anchor.symbol, first.start_line, last.end_line, anchor.content_hash)
        return _drifted(moved, "关联符号的源码实现已变更，建议重新核对逻辑。")

    for c in chunks:
        if c.content_hash == anchor.content_hash:
            healed = SmartAnchor(anchor.path, c.symbol, c.start_line, c.end_line, c.content_hash)
            return _relocated(healed, f"代码块已重定位至 {c.symbol} (L{c.start_line}–L{c.end_line})")

    return _drifted(anchor, "原关联符号已在源码中重构或移除，建议复核。")
