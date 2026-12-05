"""跨包共用的作者引用标记：候选正文里的 ``[[p1]]``。"""

from __future__ import annotations

import re

CITATION = re.compile(r"\[\[(p\d+)\]\]")


def citations(text: str) -> list[str]:
    """正文里出现的作者引用，去重排序。"""
    return sorted(set(CITATION.findall(text)))


def with_refs(text: str, refs: dict) -> str:
    """作者引用换成对应的结果引用；没有对应的引用原样保留。"""
    return CITATION.sub(lambda m: f"[{refs.get(m.group(1), m.group(1))}]", text)


def readable_blocks(blocks: list[dict], products: list[str], usable) -> list[dict]:
    """当前仍可读的答复块，保持原顺序：所引产物都可用。

    没有引用的块无法证明与失效产物无关（模型会把表的数据行直接写进正文）：产物里有任何一个不可读时一并扣留。
    """
    affected = not all(usable(ref) for ref in products)
    return [block for block in blocks
            if all(usable(ref) for ref in block["refs"]) and (block["refs"] or not affected)]
