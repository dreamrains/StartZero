"""Host checks for a small subset of direct Python emissions. Never execute author code here."""

import ast

from data_kratos.analysis import _worker


def _call(node, name, size):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
            and len(node.args) == size and not node.keywords)


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _value(expr, alias, frame, actual):
    if type(actual) is not int:
        return
    if _call(expr, "len", 1) and isinstance(expr.args[0], ast.Name) and expr.args[0].id == alias:
        if actual == len(frame):
            return {"operation": "row_count"}
        return
    if _call(expr, "int", 1):
        expr = expr.args[0]
    if not (isinstance(expr, ast.Call) and not expr.args and not expr.keywords
            and isinstance(expr.func, ast.Attribute) and expr.func.attr == "sum"):
        return
    sub = expr.func.value
    if not (isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) and sub.value.id == alias):
        return
    column = _literal(sub.slice)
    if column not in frame or not frame.columns.is_unique or not len(frame):
        return
    series = frame[column]
    if not _worker.pd.api.types.is_integer_dtype(series) or series.hasnans:
        return
    # Python integers avoid reproducing fixed-width overflow in the worker.
    if sum(map(int, series)) == actual:
        return {"operation": "sum", "column": column}


def checked_outputs(code, bound, frames, members):
    if len(bound) != 1 or not bound[0].get("source_id") or len(code) > 32768:
        return {}
    source = bound[0]
    frame = frames[source["name"]]
    if frame.size > 500_000:
        return {}
    try:
        statements = ast.parse(code).body
    except (ValueError, SyntaxError, RecursionError):
        return {}
    if not statements:
        return {}
    first = statements[0]
    if not (isinstance(first, ast.Assign) and len(first.targets) == 1 and isinstance(first.targets[0], ast.Name)
            and _call(first.value, "data", 1) and _literal(first.value.args[0]) == source["name"]):
        return {}
    alias = first.targets[0].id
    outputs = {m["name"]: m for m in members}
    checked = {}
    # Only the straight-line prefix before any transformation, mutation or unknown call.
    for statement in statements[1:]:
        if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
            break
        call = statement.value
        if not (isinstance(call.func, ast.Name) and call.func.id in ("emit_value", "emit_table")
                and len(call.args) == 2 and all(k.arg == "title" and _literal(k.value) is not None for k in call.keywords)):
            break
        name, expr = _literal(call.args[0]), call.args[1]
        member = outputs.get(name)
        if not member or member.get("reads") != [source["name"]] or name in checked:
            break
        check = None
        if call.func.id == "emit_table" and member["kind"] == "table" and isinstance(expr, ast.Name) and expr.id == alias:
            if (member["columns"], member["rows"]) == _worker.jsonable(frame):
                check = {"operation": "identity"}
        elif call.func.id == "emit_value" and member["kind"] == "value":
            check = _value(expr, alias, frame, member["value"])
        if not check:
            break
        checked[name] = {**check, "source": source["ref"], "rows": len(frame)}
    return checked
