"""Two exact table inputs, joined with an inspectable row-pair receipt."""

from collections import defaultdict
from itertools import count

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import SAVE_PARAMS, column_id, save_options
from data_kratos.contracts.errors import Invalid

ID = "join.tables@1"
SIDES = ("left", "right")
HOW = ("inner", "left", "right", "outer")
EXAMPLE_INPUTS = (("orders", "source:orders_snapshot:v1"), ("partners", "source:partners:v1"))
EXAMPLE = {"left": "orders", "right": "partners", "how": "outer",
           "keys": [{"left": "partner_id", "right": "id"}],
           "save_as": "订单与合作方", "formats": ["csv", "xlsx", "json"]}
PARAMS = {
    **{side: {"type": "string", "required": True, "description": "本次 inputs 内的别名"} for side in SIDES},
    "how": {"type": "string", "required": True, "enum": list(HOW)},
    "keys": {"type": "array", "required": True, "minItems": 1,
             "description": "共同列 ID 字符串，或逐对 {left,right}。同一侧的键列各用一次。",
             "items": {"anyOf": [{"type": "string"}, {"type": "object", "required": list(SIDES),
                        "properties": {side: {"type": "string"} for side in SIDES}}]}},
    **SAVE_PARAMS,
}


def validate_roles(args, frames):
    if len(frames) != 2:
        raise Invalid("须指定两份可读表", ["inputs"])
    for side in SIDES:
        name = args.get(side)
        if not isinstance(name, str) or name not in frames or (side == "right" and name == args["left"]):
            raise Invalid("left、right 须指定两个不同的输入别名", ["args", side])


def validate(args, frames):
    if extra := sorted(set(args) - PARAMS.keys()):
        raise Invalid(f"连接不接收 {extra}。必填 left、right、how 和 keys 数组。列间计算在连接结果上另做。", ["args"])
    validate_roles(args, frames)
    if args.get("how") not in HOW:
        raise Invalid("how 须为 inner、left、right 或 outer", ["args", "how"])
    if not isinstance(args.get("keys"), list) or not args["keys"]:
        raise Invalid('keys 须为非空数组，如 ["共同列"] 或 [{"left":"左列","right":"右列"}]。'
                      "须使用真实对应键，不得按行序猜配。", ["args", "keys"])
    return {**args, "keys": validated_keys(args, frames), **save_options(args)}


def validated_keys(args, frames):
    keys = []
    for index, key in enumerate(args["keys"]):
        key = dict.fromkeys(SIDES, key) if isinstance(key, str) else key
        if not isinstance(key, dict) or set(key) != set(SIDES):
            raise Invalid("连接键须为共同列 ID 或一对左右列 ID", ["args", "keys", index])
        keys.append({side: column_id(key[side], frames[args[side]].columns, ["args", "keys", index, side])
                     for side in SIDES})
    if any(len({key[side] for key in keys}) != len(keys) for side in SIDES):
        raise Invalid("同一侧的键列不得重复", ["args", "keys"])
    return keys


def _keys(frame, names, side):
    columns, types = [], []
    for name in names:
        cells = _types.normalized_values(frame[name])
        typed = [_types.scalar_key(cell) if cell is not None else (None, None) for cell in cells]
        if any(kind is None and cell is not None for kind, cell in typed):
            raise Invalid(f"{side} 键列 {name} 含不支持的键值", ["args", "keys"])
        columns.append(typed)
        types.append(sorted({kind for kind, _ in typed if kind is not None}))
    return list(zip(*columns, strict=True)), types


def _pairs(left_keys, right_keys, how):
    if how == "right":
        return [(left, right) for right, left in _pairs(right_keys, left_keys, "left")]
    positions = defaultdict(list)
    for index, key in enumerate(right_keys, 1):
        positions[key].append(index)
    pairs, used = [], set()
    for li, key in enumerate(left_keys, 1):
        matches = positions.get(key)
        if matches:
            pairs.extend((li, ri) for ri in matches)
            used.update(matches)
        elif how != "inner":
            pairs.append((li, None))
    if how == "outer":
        pairs.extend((None, ri) for ri in range(1, len(right_keys) + 1) if ri not in used)
    return pairs


def _output_columns(left, right, keys):
    common = {key["left"] for key in keys if key["left"] == key["right"]}
    overlap = set(left.columns) & set(right.columns) - common
    reserved = set(left.columns) | set(right.columns)
    used, result = set(), {}
    for side, frame, suffix in (("left", left, "_x"), ("right", right, "_y")):
        for name in frame.columns:
            if side == "right" and name in common:
                result[name][side] = name
                continue
            label = name + suffix if name in overlap else name
            if name in overlap and (label in reserved or label in used):
                stem = label
                label = next(f"{stem}_{n}" for n in count(2) if f"{stem}_{n}" not in reserved | used)
            result[label] = {side: name}
            used.add(label)
    return result


def join(args, frames, inputs):
    left, right = (frames[args[side]] for side in SIDES)
    bound = {item["name"]: item for item in inputs}
    actual = [bound[args[side]] for side in SIDES]
    if actual[0]["ref"] == actual[1]["ref"]:
        raise Invalid("两侧须采用不同的确切源版或结果", ["inputs"])
    left_keys, left_types = _keys(left, [key["left"] for key in args["keys"]], "left")
    right_keys, right_types = _keys(right, [key["right"] for key in args["keys"]], "right")
    for index, (ltypes, rtypes) in enumerate(zip(left_types, right_types, strict=True)):
        if ltypes and rtypes and ltypes != rtypes:
            raise Invalid(f"连接键的实际类型不一致：{ltypes} 与 {rtypes}", ["args", "keys", index])
    pairs = _pairs(left_keys, right_keys, args["how"])
    lineage = _output_columns(left, right, args["keys"])
    copied = {side: {name: [None, *_types.normalized_values(frame[name])] for name in frame.columns}
              for side, frame in zip(SIDES, (left, right), strict=True)}
    rows = []
    for li, ri in pairs:
        rows.append([copied["left"][col["left"]][li or 0] if "left" in col and (li or "right" not in col)
                     else copied["right"][col["right"]][ri or 0] for col in lineage.values()])
    table = pd.DataFrame(rows, columns=list(lineage), dtype=object)
    units = dict(zip(SIDES, (_transform.units_for(frame, ref) for frame, ref in zip((left, right), actual, strict=True)), strict=True))
    scales = {side: frame.attrs.get("rate_scales", {}) for side, frame in zip(SIDES, (left, right), strict=True)}
    for key, metadata in (("column_units", units), ("rate_scales", scales)):
        table.attrs[key] = {label: known.pop() for label, columns in lineage.items()
                            if len(known := {metadata[side].get(col) for side, col in columns.items()}) == 1
                            and None not in known}
    exclusions = {}
    for side, frame in zip(SIDES, (left, right), strict=True):
        for original, positions in frame.attrs.get("rate_exclusions", {}).items():
            blocked = set(positions)
            for label, columns in lineage.items():
                if columns.get(side) == original:
                    rows = [n for n, (li, ri) in enumerate(pairs, 1)
                            if (li if side == "left" else ri) in blocked
                            and (side == "left" or "left" not in columns or li is None)]
                    if rows:
                        exclusions.setdefault(label, []).extend(rows)
    if exclusions:
        table.attrs["rate_exclusions"] = exclusions
    # Track only metric columns with a known grouping input. Keys can come from either side.
    inputs = {side: _transform.measure_sources(item) for side, item in zip(SIDES, actual, strict=True)}
    mapped = {label: inputs[side][col] for label, columns in lineage.items() if len(columns) == 1
              for side, col in columns.items() if col in inputs[side]}
    if mapped:
        table.attrs["metric_basis"] = {"column_sources": mapped}
    matched = [(li, ri) for li, ri in pairs if li is not None and ri is not None]
    coverage = {}
    for index, (side, item, keys) in enumerate(zip(SIDES, actual, (left_keys, right_keys), strict=True)):
        participating = {pair[index] for pair in pairs if pair[index] is not None}
        matched_rows = {pair[index] for pair in matched}
        coverage[side] = {"ref": item["ref"], "input_rows": len(keys), "matched_input_rows": len(matched_rows),
                          "unmatched_input_rows": len(keys) - len(matched_rows), "output_input_rows": len(participating),
                          "output_rows_with_side": sum(pair[index] is not None for pair in pairs),
                          "repeated_matches": len(matched) - len(matched_rows),
                          "null_key_rows": sum(any(kind is None for kind, _ in key) for key in keys)}
    sample = {"how": args["how"], "output_rows": len(pairs), "matched_rows": len(matched),
              "left_only_rows": sum(ri is None for _, ri in pairs), "right_only_rows": sum(li is None for li, _ in pairs),
              "null_keys": "相同键位均为空时匹配", "key_types": {"left": left_types, "right": right_types},
              "keys": args["keys"], **coverage, "limits": []}
    return table, sample, {"row_pairs": pairs, "column_lineage": lineage}
