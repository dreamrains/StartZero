"""Bind corrections to registered facts, exact excerpts and explicit arithmetic."""

from fractions import Fraction
from html import escape
import math
import re

from data_kratos.contracts.citations import replace_markers


def table_markdown(page, names, units, caption, cite):
    """Render literal data, never new citations, Markdown links or column separators."""
    def cell(value):
        text = "—" if value is None else str(value)
        text = " ".join(text.splitlines())
        return re.sub(r"([\\`*_{}\[\]()#!|~])", r"\\\1", escape(text, quote=False))

    def line(values):
        return "| " + " | ".join(map(cell, values)) + " |"

    positions = [page["columns"].index(n) for n in names]
    headings = [f"{n}（{units[n]}）" if units.get(n) else n for n in names]
    return "\n".join([f"{cell(caption)} [[{cite}]]", "", line(headings), line(["---"] * len(names)),
                      *(line(row[i] for i in positions) for row in page["rows"])])


def targets(evidence, blocks, views):
    """Only an already bound fact or a single scalar can replace a claim."""
    single = {b["id"]: b for b in blocks if len(set(b["refs"])) == 1 and "investigation" not in b}
    result = {}
    for entry in evidence:
        if entry.get("summary_only") or entry.get("omitted"):
            continue
        for key in entry.get("used_by", ()):
            block = single.get(key)
            if not block or entry.get("ref") != block["refs"][0]:
                continue
            bound = [name for name, ids in entry.get("expanded_facts", {}).items() if key in ids]
            if bound:
                if len(bound) != 1:
                    continue
                column = bound[0]
                text = views[entry["ref"]]["meta"].get("inline_facts", {}).get(column)
                if not text or "\n" in text:
                    continue
            else:
                if entry["kind"] == "value":
                    value = entry.get("value")
                    column = entry.get("label") or "value"
                elif (entry["kind"] == "table" and entry.get("row_count") == 1
                      and len(entry["columns"]) == len(entry["rows"]) == 1):
                    column = entry["columns"][0]
                    value = entry["rows"][0][column]
                else:
                    continue
                if type(value) not in (int, float) or not math.isfinite(value):
                    continue
                unit = (entry.get("column_units", {}).get(column) if entry["kind"] == "table"
                        else entry.get("unit")) or ""
                if not isinstance(column, str) or any(c in column + str(unit) for c in "\r\n[]|`<>"):
                    continue
                text = f"`{column}` = {value}{unit}"
            result[key] = {"cell": [entry["id"], 1, column], "text": f"{text} [[{block['cites'][0]}]]"}
    return result


def cited_fact(phrase, marker):
    caption, separator, table = phrase.partition("\n\n|")
    return f"{caption} {marker}{separator}{table}"


def display_once(blocks, uses, views):
    """Collapse only registered expansions that survived selection, in delivery order."""
    by_block = {}
    for (ref, name), ids in uses.items():
        if len(ids) > 1:
            for identity in ids:
                by_block.setdefault(identity, []).append((ref, name))
    if not by_block:
        return blocks
    displayed = set()
    result = []
    for block in blocks:
        text = block["text"]
        if "investigation" not in block:
            for ref, name in by_block.get(block["id"], ()):
                if ref not in block["refs"]:
                    continue
                cite = block["cites"][block["refs"].index(ref)]
                marker = f"[[{cite}]]"
                phrase = views[ref]["meta"]["inline_facts"][name]
                expanded = cited_fact(phrase, marker)
                if text.count(expanded) != 1:
                    continue
                if (ref, name) in displayed:
                    text = text.replace(expanded, marker, 1)
                displayed.add((ref, name))
        result.append(block if text == block["text"] else {**block, "text": text})
    return result


def retained_sentence(original, selection):
    """Only a contiguous extract of whole original sentences. No generated prose."""
    if not selection:
        return ""
    if original.strip() == selection:
        return selection
    start = original.find(selection)
    if start < 0 or original.find(selection, start + 1) >= 0:
        return ""
    end = start + len(selection)
    # Restore only the list prefix at this exact line, never a sign or prose.
    line = original.rfind("\n", 0, start) + 1
    if re.fullmatch(r"[ \t]*(?:[-+*]|[0-9]{1,9}[.)])[ \t]+", original[line:start]):
        start = line
        selection = original[start:end]
    before, after = original[:start].rstrip(), original[end:].lstrip()
    if before and before[-1] not in "。！？.!?":
        return ""
    if after and selection[-1] not in "。！？.!?":
        return ""
    # A decimal point inside a number is not a sentence boundary.
    if before.endswith(".") and original[start-1] == "." and selection[0].isdigit():
        return ""
    if after and selection.endswith(".") and original[end].isdigit():
        return ""
    return selection


_OPERAND = r"[+−-]?(?:[0-9]{1,3}(?:,[0-9]{3}){1,8}|[0-9]{1,26})(?:\.[0-9]{1,20})?"
_EQUAL_PRODUCT = re.compile(
    rf"(?<![\d.,+\-−*/×÷])({_OPERAND})\s*×\s*({_OPERAND})\s*=\s*({_OPERAND})(?![\d%％]|[.,]\d|\s*[+*/×÷−-])")


def calculation_conflict(text, stats):
    if not isinstance(stats, dict):
        return ""
    if "×" not in text or "=" not in text:
        return ""
    metrics = stats["metrics"] if isinstance(stats.get("metrics"), list) else [stats]
    products = [m["product_reconciliation"] for m in metrics
                if isinstance(m, dict) and m.get("product_reconciliation")]
    if not products:
        return ""
    conflicts = []

    def check(match):
        x, y, total = (Fraction(s.replace(",", "").replace("−", "-")) for s in match.groups())
        if x * y != total:
            for product in products:
                for period in ("period_a", "period_b"):
                    row = product[period]
                    if total == Fraction(str(row["amount"])) and Fraction(str(row["scale"])) in (x, y):
                        conflicts.append(match[0])
        return match[0]

    replace_markers(text, _EQUAL_PRODUCT, check)
    if conflicts:
        return (f"「{conflicts[0]}」等式不成立。请用所引摘要 inline_facts 的 product 标记，"
                "或用原分子和分母的分数重写精确乘积，不用显示小数反算。")
    return ""
