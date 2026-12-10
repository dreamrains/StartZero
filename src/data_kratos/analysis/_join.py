"""Two exact table inputs, joined with an inspectable row-pair receipt."""

from collections import defaultdict
from itertools import count

import pandas as pd

from data_kratos.analysis import _transform, _types
from data_kratos.analysis._table_args import column_id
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
    "save_as": {"type": "string", "description": "用户明确另存时提供目标名称"},
    "replace_ref": {"type": "string", "description": "仅明确替换时提供同名对象的当前确切结果引用"},
    "formats": {"type": "array", "items": {"enum": ["csv", "xlsx", "json"]}, "description": "需要的实际导出格式"},
}


def validate(args, frames):
    if set(args) - PARAMS.keys():
        raise Invalid("连接参数须按方法签名填写", ["args"])
    roles = [args.get(side) for side in SIDES]
    if len(frames) != 2 or any(not isinstance(role, str) or role not in frames for role in roles) or roles[0] == roles[1]:
        raise Invalid("连接须明确指定两个不同的输入别名", ["inputs"])
    if args.get("how") not in HOW:
        raise Invalid("how 须为 inner、left、right 或 outer", ["args", "how"])
    if not isinstance(args.get("keys"), list) or not args["keys"]:
        raise Invalid("请至少指定一组连接键", ["args", "keys"])
    keys = []
    for index, key in enumerate(args["keys"]):
        key = dict.fromkeys(SIDES, key) if isinstance(key, str) else key
        if not isinstance(key, dict) or set(key) != set(SIDES):
            raise Invalid("连接键须为共同列 ID 或一对左右列 ID", ["args", "keys", index])
        keys.append({side: column_id(key[side], frames[args[side]].columns, ["args", "keys", index, side])
                     for side in SIDES})
    if any(len({key[side] for key in keys}) != len(keys) for side in SIDES):
        raise Invalid("同一侧的键列不得重复", ["args", "keys"])
    name = args.get("save_as")
    if "save_as" in args and (not isinstance(name, str) or not name.strip() or len(name) > 128
                               or any(ord(char) < 32 or char in ':\\/?*"<>|' for char in name)):
        raise Invalid("另存名称须为 1—128 个合法字符", ["args", "save_as"])
    replacement = args.get("replace_ref")
    if "replace_ref" in args and (not name or not isinstance(replacement, str) or not replacement.startswith("result:")):
        raise Invalid("替换须给名称和当前确切结果引用", ["args", "replace_ref"])
    formats = args.get("formats", ["csv"])
    if not isinstance(formats, list) or not formats or any(fmt not in ("csv", "xlsx", "json") for fmt in formats):
        raise Invalid("formats 须选择 csv、xlsx、json", ["args", "formats"])
    return {**args, "keys": keys, "formats": list(dict.fromkeys(formats)), **({"save_as": name.strip()} if name else {})}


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
    table.attrs["column_units"] = {label: known.pop() for label, columns in lineage.items()
                                  if len(known := {units[side].get(col) for side, col in columns.items()}) == 1
                                  and None not in known}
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
