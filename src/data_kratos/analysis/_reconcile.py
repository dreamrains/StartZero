"""Compare two authorized tables without expanding a many-to-many join."""
from collections import Counter, defaultdict
from fractions import Fraction
import re

import pandas as pd

from data_kratos.analysis import _join, _reshape, _types
from data_kratos.analysis._observations import exact, identities, number, numbers, unit_evidence
from data_kratos.analysis._table_args import SAVE_PARAMS, column_id, save_options
from data_kratos.contracts.errors import Invalid

ID = "reconcile.tables@1"
SIDES = _join.SIDES
PARAMS = {
    **{k: _join.PARAMS[k] for k in ("left", "right")},
    "keys": {"type": "array", "required": True, "description": "共同键列名或 {left,right} 数组。仅合计对照填 []"},
    "left_value": {"type": "string", "required": True},
    "right_value": {"type": "string", "required": True},
    "left_unit": {"type": "string", "description": "左侧单位列名，不是单位值"},
    "right_unit": {"type": "string", "description": "右侧单位列名"},
    "direction": {"enum": ["left-right", "right-left"]},
    "scope": {"enum": ["all", "matched"], "description": "默认全表，matched 仅双方共同非空键"},
    "confirmed": {"type": "object", "description": "只给总额时允许另给 {net:已解释的带符号净额,quote:本问含此金额的逐字依据}"},
    **SAVE_PARAMS,
}
EXAMPLE = {"left": "orders", "right": "partners", "keys": ["order_id"],
           "left_value": "amount", "right_value": "paid", "direction": "left-right"}


def validate(args, frames):
    if set(args) - PARAMS.keys():
        raise Invalid("按签名指定双方、可加金额列和可比键，只有总额时 keys=[]", ["args"])
    _join.validate_roles(args, frames)
    if not isinstance(args.get("keys"), list):
        raise Invalid(PARAMS["keys"]["description"], ["args", "keys"])
    if args.get("direction", "left-right") not in ("left-right", "right-left") or args.get("scope", "all") not in ("all", "matched"):
        raise Invalid("请核对差额方向和比较范围", ["args"])
    if args.get("scope") == "matched" and not args["keys"]:
        raise Invalid("没有共同键无法确定交集", ["args", "keys"])
    keys = _join.validated_keys(args, frames)
    if keys:
        for key in keys:
            cells = [identities(frames[args[s]], key[s]) for s in SIDES]
            types = [{kind for kind, _ in column if kind} for column in cells]
            if all(types) and types[0] != types[1]:
                raise Invalid("两侧键类型不同，先核实映射或显式转换，避免误判为单边记录", ["args", "keys"])
            if types == [{"text"}, {"text"}]:
                a, b = [{v for _, v in col if v is not None} for col in cells]
                for labels, dates in ((a, b), (b, a)):
                    if (all(re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", x) for x in labels)
                            and all(_types.calendar_timestamp(x) is not None for x in dates)
                            and labels.intersection(x[:7] for x in dates)):
                        raise Invalid("月份标签和完整日期不能直接配对。先用 derive.features@1 提取 month，"
                                      "再按月份汇总后核对。", ["args", "keys"])
    for side in SIDES:
        cols = [k[side] for k in keys]
        for suffix in ("_value", "_unit"):
            field = side+suffix
            if suffix == "_unit" and field not in args:
                continue
            col = column_id(args.get(field), frames[args[side]], ["args", field])
            if col in cols:
                raise Invalid("对账键、金额和单位须分开", ["args", field])
            cols.append(col)
    if "confirmed" in args:
        item = args["confirmed"]
        if (keys or not isinstance(item, dict) or set(item) != {"net", "quote"} or not _types.finite_number(item["net"])
                or not isinstance(item["quote"], str) or not re.search(r"(?<![\d.+-])[+]?" + re.escape(str(item["net"])) +
                                                                    r"(?![\d.])", item["quote"])):
            raise Invalid("只对无键的合计差额登记有原话依据的净解释额", ["args", "confirmed"])
    return {"direction": "left-right", "scope": "all", **args, "keys": keys, **save_options(args)}


def _side(args, side, frames, inputs):
    name = args[side]
    frame = frames[name]
    value = args[side+"_value"]
    data = numbers(frame, value)
    unit, issue = unit_evidence(frame, inputs[name], value, args.get(side+"_unit"), range(len(frame)))
    columns = [identities(frame, key[side]) for key in args["keys"]]
    groups = defaultdict(list)
    for i in range(len(frame)):
        key = tuple(c[i] for c in columns)
        # A missing key is never a match, including with another missing key.
        if any(kind is None for kind, _ in key):
            key = (*key, (side, i))
        groups[key].append(i)
    values = [exact(v) if v is not None else None for v in data]

    def subtotal(positions):
        if issue or not positions or any(values[i] is None for i in positions):
            return None
        return sum(values[i] for i in positions)

    total = subtotal(range(len(frame)))
    stats = dict(ref=inputs[name]["ref"], column=value, unit=unit, unit_issue=issue, rows=len(data),
                 valid=sum(v is not None for v in data), original=number(total),
                 duplicate_keys=sum(len(g)>1 for g in groups.values()) if columns else None)
    return groups, subtotal, stats


def reconcile(args, frames, bound):
    inputs = {item["name"]: item for item in bound}
    if len({item["ref"] for item in bound}) != 2:
        raise Invalid("两侧须绑定不同表或版本", ["inputs"])
    left, ls, a = _side(args, "left", frames, inputs)
    right, rs, b = _side(args, "right", frames, inputs)
    sign = 1 if args["direction"] == "left-right" else -1
    comparable = not (a["unit_issue"] or b["unit_issue"]) and a["unit"] == b["unit"]
    keys = list(dict.fromkeys([*left, *right]))
    columns = [f"key_{i+1}" for i in range(len(args["keys"]))] + [
        "status", "left_rows", "right_rows", "left_value", "right_value", "selected", "difference", "join_pairs"]
    _reshape._limit(len(keys), len(columns))
    rows, members, lp, rp = [], [], [], []
    impacts, counts = defaultdict(Fraction), Counter()
    explained = exact(args["confirmed"]["net"]) if "confirmed" in args else Fraction()
    expansion = 0
    shared = len(left.keys() & right.keys()) if args["keys"] else None
    for key in keys:
        left_rows, right_rows = left.get(key, []), right.get(key, [])
        x, y = ls(left_rows), rs(right_rows)
        missing = len(key) > len(args["keys"])
        duplicate = len(left_rows) > 1 or len(right_rows) > 1
        selected = args["scope"] == "all" or bool(left_rows and right_rows)
        if selected:
            lp.extend(left_rows)
            rp.extend(right_rows)
        status = ("totals" if not key else "missing_key" if missing else "duplicate" if duplicate
                  else "left_only" if not right_rows else "right_only" if not left_rows else "unknown"
                  if not comparable or x is None or y is None else "equal" if x == y else "changed")
        pairs = len(left_rows)*len(right_rows) if key and not missing else None
        if pairs:
            expansion += max(0, pairs-max(len(left_rows), len(right_rows)))
        change = None
        if selected and comparable and (not left_rows or x is not None) and (not right_rows or y is not None):
            change = sign*((x or 0)-(y or 0))
            if shared and status not in ("totals", "missing_key", "duplicate"):
                explained += change
            impacts[status] += change
        counts[status] += 1
        labels = [_types.preview_value(v) for _, v in key[:len(args["keys"])]]
        rows.append([*labels, status, len(left_rows), len(right_rows), number(x), number(y), selected, number(change), pairs])
        members.append(dict(left=[i+1 for i in left_rows], right=[i+1 for i in right_rows]))
    x, y = ls(lp), rs(rp)
    delta = sign*(x-y) if comparable and x is not None and y is not None else None
    original_left, original_right = ls(range(a["rows"])), rs(range(b["rows"]))
    original_delta = (sign*(original_left-original_right) if comparable and
                      original_left is not None and original_right is not None else None)
    a["compared"], b["compared"] = number(x), number(y)
    residual = delta-explained if delta is not None else None
    direction = "左减右" if sign == 1 else "右减左"
    scope = f"{direction}，" + ("双方共同非空键。" if args["scope"] == "matched" else "两侧各自全表。")
    scope += ("逐键独立加总，缺侧未填零。重复或缺键不认定原因，净额抵消仍需核成员。"
              if args["keys"] else "仅合计层级，不能推断明细。")
    if shared == 0:
        scope += "没有共同非空键。先核两端粒度、日期表示及键映射，暂不把单边数值认定为已解释金额。"
    if not comparable:
        scope += "单位不一致或标签不全，不计算差额。"
    elif a["unit"] is None:
        scope += "按原数值对照，未从表内核实单位。"
    if delta is None:
        scope += "总差和余差未知。"
    scope += "算术差异不能单独判定业务归属。"
    calculations = [dict(label="对账方向与口径", formula=f"{direction}，左列 {a['column']}，右列 {b['column']}。{scope}")]
    if delta is not None:
        calculations.append(dict(label="净差核对", unit=a["unit"],
                                 formula=f"总差 {number(delta)} = 已定位净额 {number(explained)} + 未解释余额 {number(residual)}"))
    scope_change = delta-original_delta if delta is not None and original_delta is not None else None
    if args["scope"] == "matched" and scope_change is not None:
        calculations.append(dict(label="比较范围变化", unit=a["unit"],
                                 formula=f"共同键差额 {number(delta)} − 全表差额 {number(original_delta)} = {number(scope_change)}"))
    stats = dict(original_difference=number(original_delta), scope_change=number(scope_change),
                 input_rows=a["rows"]+b["rows"], output_rows=len(rows), left=a, right=b,
                 keys=args["keys"], direction=args["direction"], scope=args["scope"], difference=number(delta),
                 explained=number(explained) if comparable else None, unexplained=number(residual),
                 common_keys=shared, categories=dict(counts), category_impacts={k: number(v) for k, v in impacts.items()},
                 excess_many_to_many_pairs=expansion, limits=[scope], calculations=calculations)
    if args["scope"] == "matched" and scope_change is not None:
        stats["excluded_net"] = number(-scope_change)
    if "confirmed" in args:
        stats["confirmed"] = args["confirmed"]
    table = pd.DataFrame(rows, columns=columns, dtype=object)
    # A subtotal keeps its own unit even when a cross-table difference is unknown.
    units = {"left_value": a["unit"], "right_value": b["unit"]}
    if comparable:
        units["difference"] = a["unit"]
    table.attrs["column_units"] = {column: unit for column, unit in units.items() if unit}
    table.attrs["metric_basis"] = dict(left=a["ref"], right=b["ref"], keys=args["keys"], direction=args["direction"])
    return table, stats, dict(members=members)
