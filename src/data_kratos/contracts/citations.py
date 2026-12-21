"""跨包共用的作者引用标记：候选正文里的 ``[[p1]]``。"""

from __future__ import annotations

import re

CITATION = re.compile(r"\[\[(p\d+)\]\]")
# Both bracket spellings carry the same exact stored identity.
RESULT_REFERENCE = re.compile(r"(?<!\[)(?=\[{1,2}(result:[^\[\]\s]+)\])(?:\[\[\1\]\]|\[\1\])(?!\])")
RESULT_FILE_REFERENCE = re.compile(r"(?<!\[)\[(file:result:[^\[\]\s]+)\](?!\])")
INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)[^\r\n]*?(?<!`)\1(?!`)")


def replace_markers(text: str, pattern: re.Pattern, substitute, *, positioned=False) -> str:
    """Apply a fixed reference protocol only to prose outside Markdown code."""
    def replace(segment, offset):
        if positioned:
            return pattern.sub(lambda m: substitute(m, offset + m.start()), segment)
        return pattern.sub(substitute, segment)

    fenced = False
    offset = 0
    lines = []
    for line in text.splitlines(keepends=True):
        size = len(line)
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            start = 0
            for code in INLINE_CODE.finditer(line):
                lines.append(replace(line[start:code.start()], offset + start))
                lines.append(code.group())
                start = code.end()
            line = replace(line[start:], offset + start)
        lines.append(line)
        offset += size
    return "".join(lines)


def replace_citations(text: str, substitute) -> str:
    return replace_markers(text, CITATION, substitute)


def marker_values(text: str, pattern: re.Pattern) -> list[str]:
    """Collect distinct prose references in their order of appearance."""
    found = {}

    def collect(match):
        found[match.group(1)] = None
        return match.group(0)

    replace_markers(text, pattern, collect)
    return list(found)


def citations(text: str) -> list[str]:
    """正文里出现的作者引用，去重排序。"""
    return sorted(marker_values(text, CITATION))


def with_refs(text: str, refs: dict) -> str:
    """作者引用换成对应的结果引用；没有对应的引用原样保留。"""
    return replace_citations(text, lambda m: f"[{refs.get(m.group(1), m.group(1))}]")
