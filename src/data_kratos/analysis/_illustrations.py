"""V04-11. Explicitly labelled illustrations, never a forecast or a causal estimate."""
import re
from decimal import Decimal

import pandas as pd

from data_kratos.analysis import _types
from data_kratos.analysis._table_args import single_table, column_ids
from data_kratos.contracts.errors import Invalid

EXAMPLE = "illustrate.example@1"
MECHANISM = "illustrate.mechanism@1"
BASE = {"input": {"type": "string", "description": "输入表别名，合成点列时不传"},
        "x": {"type": "string", "description": "有序标签列"},
        "y": {"type": "string", "description": "观察值列"},
        "purpose": {"type": "string", "required": True, "description": "本图具体说明的内容"}}
EXAMPLE_PARAMS = {**BASE, "factor": {"type": "number", "description": "直接指定的倍数。若用户给百分比，改用 direction 和 percent"},
                  "direction": {"type": "string", "enum": ["increase", "decrease"], "description": "按用户原意选择增减方向"},
                  "percent": {"type": "number", "description": "原始百分数，如 10% 填 10，由程序换算倍数"},
                  "quote": {"type": "string", "description": "采用用户假设时逐字摘录假设，否则标合成"},
                  "points": {"type": "array", "description": "无表时的合成示例 [[标签,数字],...]，inputs=[]"},
                  "kind": {"type": "string", "enum": ["bar", "line"]}}
PATH_PARAMS = {**BASE, "path": {"type": "array", "description": "1 至 3 个不同的待证解释，分别连到同一观测指标"},
               "layout": {"type": "string", "enum": ["parallel", "chain"], "description": "默认并列，只有连续机制才用 chain"},
               "needs": {"type": "string", "description": "区分这些解释要补的数据和检验"}}


def _label(value, limit=120):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(s in value for s in ("\n", "\r", "<", ">", "[[", "![", "\x00")))


def _base(args, frames, allowed):
    name, frame = single_table(args, frames, set(allowed))
    column_ids([args.get("x"), args.get("y")], frame.columns, ["args"])
    if not _label(args.get("purpose")):
        raise Invalid("说明图的用途", ["args", "purpose"])
    return {**args, "input": name}


def validate_example(args, frames):
    if args.get("kind", "line") not in ("bar", "line"):
        raise Invalid("示例图用 line 或 bar", ["args", "kind"])
    if "quote" in args and not _label(args["quote"], 240):
        raise Invalid("请引用实际假设", ["args", "quote"])
    if "points" in args:
        points = args["points"]
        if (frames or set(args) - {"points", "purpose", "kind", "quote"} or not _label(args.get("purpose"))
                or not isinstance(points, list) or not 1 <= len(points) <= 200
                or any(not isinstance(p, list) or len(p) != 2 or not _label(p[0], 48)
                       or not _types.finite_number(p[1]) for p in points)):
            raise Invalid("独立示例需用途、空 inputs 和 1 至 200 对标签与有限数值", ["args", "points"])
        return {**args, "input": None}
    quote = args.get("quote", "")
    # Parse numeric literals only. The author supplies the business direction.
    numbers = re.findall(r"(?<![\d.,])([+-]?\d+(?:\.\d+)?)(?![\d.]?\d)\s*([%％]?)", quote)
    if "percent" in args or "direction" in args:
        pct, direction = args.get("percent"), args.get("direction")
        if ("factor" in args or direction not in ("increase", "decrease")
                or not _types.finite_number(pct) or pct < 0):
            raise Invalid("增减比例请提供 direction 和非负 percent，不另填 factor", ["args", "percent"])
        magnitude = Decimal(str(pct))
        if quote and [abs(Decimal(n)) for n, unit in numbers if unit] != [magnitude]:
            raise Invalid("请引用对应的一个原始百分数", ["args", "quote"])
        delta = magnitude / 100
        factor = 1 + delta if direction == "increase" else 1 - delta
        args = {**args, "factor": float(factor)}
    elif not _types.finite_number(args.get("factor")):
        raise Invalid("按实际基线演示需指定有限倍数或增减百分数", ["args", "factor"])
    elif quote and Decimal(str(args["factor"])) not in [Decimal(n) for n, unit in numbers if not unit]:
        raise Invalid("引用须含原始倍数。百分数请用 direction 和 percent", ["args", "factor"])
    return _base(args, frames, EXAMPLE_PARAMS)


def validate_mechanism(args, frames):
    path = args.get("path")
    if (args.get("layout", "parallel") not in ("parallel", "chain") or not _label(args.get("needs"), 240) or not isinstance(path, list)
            or not 1 <= len(path) <= 3 or not all(_label(p, 32) for p in path)):
        raise Invalid("提供 1 至 3 个简短待证节点和所需验证数据", ["args", "path"])
    if len({p.strip() for p in path}) != len(path):
        raise Invalid("请分别列出不同的待证节点", ["args", "path"])
    return _base(args, frames, PATH_PARAMS)


def _observed(args, frame):
    xs, ys = (_types.normalized_values(frame[args[k]]) for k in ("x", "y"))
    _types.require_number_format(frame[args["y"]], ["args", "y"])
    numbers = [_types.number(y) for y in ys]
    valid = [i for i, n in enumerate(numbers) if n is not _types.INVALID]
    if not valid or any(x is None or not str(x).strip() for x in xs):
        raise Invalid("检查标签、观察值和缺失范围，至少一个有效值", ["args", "y"])
    return xs, [n if n is not _types.INVALID else None for n in numbers], valid


def example(args, frame):
    origin = "用户假设" if "quote" in args else "合成输入"
    title = f"假设数据示例图 · {origin} · {args['purpose']}"
    quote = f"假设原文「{args['quote']}」。" if "quote" in args else ""
    if "points" in args:
        xs, values = zip(*args["points"], strict=True)
        table = pd.DataFrame({"标签": xs, "假设值": values}, dtype=object)
        formula = "直接使用所列合成示例点，不代表实际观测"
        valid, unknown = [], []
    else:
        xs, ys, valid = _observed(args, frame)
        factor = Decimal(str(args["factor"]))
        values = [float(Decimal(str(y)) * factor) if y is not None else None for y in ys]
        if any(n is not None and not _types.finite_number(n) for n in values):
            raise Invalid("示例超出数值范围", ["args", "factor"])
        unknown = [i + 1 for i, n in enumerate(values) if n is None]
        table = pd.DataFrame({"标签": xs, "观察值": ys, "假设值": values}, dtype=object)
        formula = f"假设值 = {args['y']} × {args['factor']}，按 {args['x']} 原顺序，缺失不补"
        unit = (frame.attrs.get("column_units") or {}).get(args["y"])
        if unit:
            table.attrs["column_units"] = {"观察值": unit, "假设值": unit}
    scope = f"假设数据 · {origin}。{quote}{formula}。用途为{args['purpose']}。仅作演示，不能当作实测或预测。"
    chart = dict(kind=args.get("kind", "line"), x="标签", y="假设值", illustration="example",
                 purpose=args["purpose"], origin=origin, formula=formula)
    if "points" not in args:
        chart["baseline"] = "观察值"
        scope += "图中对照观察值与假设值，假设值不是新增观测。"
    return table, title, scope, chart, {"valid_input_rows": [i+1 for i in valid], "unknown_input_rows": unknown}


def mechanism(args, frame):
    xs, ys, valid = _observed(args, frame)
    if len(valid) < 2:
        raise Invalid("请提供至少两个有效观测点再展示变化", ["args", "y"])
    i, j = valid[0], valid[-1]
    observation = f"{args['y']} · {xs[i]} 为 {ys[i]}，{xs[j]} 为 {ys[j]}"
    table = pd.DataFrame({"标签": xs, "观察值": ys}, dtype=object)
    title = f"机制示意图 · {args['purpose']}"
    layout = args.get("layout", "parallel")
    paths = (" → ".join([*args["path"], args["y"]]) if layout == "chain" else
             "、".join(f"{p} → {args['y']}" for p in args["path"]))
    scope = (f"机制示意图 · {args['purpose']}。按输入顺序首末有效记录，{observation}。"
             f"待验证路径为{paths}。需补充或核对{args['needs']}。"
             "箭头表示待检验关系，不能证明因果。")
    chart = dict(kind="mechanism", illustration="mechanism", x="标签", y="观察值", metric=args["y"],
                 path=args["path"], layout=layout, show_points=True, needs=args["needs"], purpose=args["purpose"], observed=observation)
    return table, title, scope, chart, {"valid_input_rows": [k+1 for k in valid], "endpoints": [i+1, j+1]}
