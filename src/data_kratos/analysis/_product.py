"""Exact two-period product attribution. Never allocate unexplained residuals."""
from fractions import Fraction
from itertools import combinations
import json
from math import prod

import pandas as pd

from data_kratos.analysis import _transform, _types, _worker
from data_kratos.analysis._observations import exact, number, numbers
from data_kratos.analysis._table_args import column_ids, single_table
from data_kratos.contracts.errors import Invalid

ID = "decompose.product@1"
PARAMS = {
    "input": {"type": "string", "description": "表别名。用户明示各分量时用 inputs=[] 并省略 input、rows"},
    "periods": {"type": "array", "required": True, "description": "基期、对比期两个不同标签，按后减前"},
    "rows": {"type": "array", "description": "有表时必填，两期对应的两条汇总行号，从 1 起"},
    "factors": {"type": "array", "required": True, "description":
                "至少两项。表输入用执行列名数组。无表用 [{name,before,after,unit?}]，未知值填 null，不能用 0 代替"},
    "method": {"enum": ["shapley", "ordered", "interactions"], "description": "默认 Shapley，逐项替换，或单列所有交互项"},
    "order": {"type": "array", "description": "仅 ordered，按业务指定先后列全因素名称"},
    "scale": {"type": "number", "description": "两期共同的单位换算乘数，正数，默认 1"},
    "unit": {"type": "string", "description": "目标总量单位，须与分量和换算一致"},
    "totals": {"type": "array", "description": "另有已知目标时给两期原总量用于核对，可含 null"},
    "comparable": {"type": "boolean", "description": "口径或单位不可比时传 false，不作分摊"},
}
COLUMNS = ["term", "factors", "contribution", "exact_value", "contribution_pct"]
RULES = {
    "shapley": "Shapley，等权平均全部替换顺序，每项交互由参与因素均分，不再另加。",
    "ordered": "按指定顺序由基期逐一换为对比期，归入每步替换前后总量差。",
    "interactions": "基期展开，每项取所列因素的变化量乘其余因素基期值，再乘共同系数。交互单列一次。",
}


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _pair(values, valid):
    return isinstance(values, list) and len(values) == 2 and all(valid(x) for x in values)


def validate(args, frames):
    unknown = args.keys() - PARAMS.keys()
    if unknown:
        raise Invalid(f"未知参数 {sorted(unknown)}", ["args"])
    if not _pair(args.get("periods"), _text) or len(set(args["periods"])) != 2:
        raise Invalid("periods 按基期、对比期给两个不同文本标签", ["args", "periods"])
    factors = args.get("factors")
    if not isinstance(factors, list) or len(factors) < 2:
        raise Invalid("至少两个乘积因素", ["args", "factors"])
    if len(factors) * len(COLUMNS) > _worker.MAX_CELLS:
        raise Invalid("因素贡献表超过单元格资源，未分摊。可先比较两期总量", ["args", "factors"])
    if frames:
        name, frame = single_table(args, frames, PARAMS.keys())
        names = column_ids(factors, frame, ["args", "factors"])
        if not _pair(args.get("rows"), lambda i: type(i) is int and 1 <= i <= len(frame)) or len(set(args["rows"])) != 2:
            raise Invalid("rows 需为两个不同的实际汇总行号，从 1 起", ["args", "rows"])
    else:
        name = None
        if "rows" in args or args.get("input") is not None:
            raise Invalid("按表取数需提供表输入", ["inputs"])
        names = []
        for i, f in enumerate(factors):
            if (not isinstance(f, dict) or f.keys() - {"name", "before", "after", "unit"}
                    or not _text(f.get("name")) or ("unit" in f and not _text(f["unit"]))
                    or any(k not in f or (f[k] is not None and not _types.finite_number(f[k])) for k in ("before", "after"))):
                raise Invalid("逐项给 name、before、after，未知数值用 null，单位用 unit", ["args", "factors", i])
            names.append(f["name"])
        if len(set(names)) != len(names):
            raise Invalid("因素名称不得重复", ["args", "factors"])
    mode = args.get("method", "ordered" if "order" in args else "shapley")
    if mode not in PARAMS["method"]["enum"]:
        raise Invalid("请选择 shapley、ordered 或 interactions", ["args", "method"])
    if mode == "ordered":
        order = args.get("order")
        if not isinstance(order, list) or not all(map(_text, order)) or len(names) != len(order) or set(names) != set(order):
            raise Invalid("order 须按指定顺序列全每个因素一次", ["args", "order"])
    elif "order" in args:
        raise Invalid("order 仅适用于 ordered", ["args", "order"])
    # 2**n - 1 rows. Compare bit lengths before expanding, even for a
    # request naming many factors.
    if mode == "interactions" and len(names) >= (_worker.MAX_CELLS // len(COLUMNS) + 1).bit_length():
        raise Invalid(f"完整交互展开需 2^{len(names)}−1 行，超出单元格资源，未生成。可单独用 shapley 或 ordered 分摊", ["args", "method"])
    if "unit" in args and not _text(args["unit"]):
        raise Invalid("unit 须为目标单位", ["args", "unit"])
    scale = args.get("scale", 1)
    if not _types.finite_number(scale) or scale <= 0:
        raise Invalid("scale 须为共同正换算系数", ["args", "scale"])
    if "totals" in args and not _pair(args["totals"], lambda x: x is None or _types.finite_number(x)):
        raise Invalid("totals 需为两个原总量，未知用 null", ["args", "totals"])
    if type(args.get("comparable", True)) is not bool:
        raise Invalid("comparable 须为布尔值", ["args", "comparable"])
    return {**args, "method": mode, "input": name, "scale": scale}


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("分摊已取消，未生成贡献表")


def _terms(mode, a, b, cancelled):
    n = len(a)
    d = [y-x for x, y in zip(a, b)]
    if mode == "ordered":
        suffix = [Fraction(1)] * (n+1)
        for i in reversed(range(n)):
            suffix[i] = a[i]*suffix[i+1]
        prefix = Fraction(1)
        for i in range(n):
            yield (i,), prefix*d[i]*suffix[i+1]
            prefix *= b[i]
    elif mode == "interactions":
        for size in range(1, n+1):
            for term in combinations(range(n), size):
                yield term, prod(d[j] if j in term else a[j] for j in range(n))
    elif any(x == y == 0 for x, y in zip(a, b)):
        for i in range(n):
            yield (i,), Fraction(0)
    else:
        # P(t) = product(a_i + t*d_i). Synthetic division recovers each
        # leave-one-out polynomial, integrated exactly over [0, 1].
        coeff = [Fraction(1)]
        for x, delta in zip(a, d):
            _check(cancelled)
            coeff.append(Fraction(0))
            for k in reversed(range(1, len(coeff))):
                coeff[k] = x*coeff[k] + delta*coeff[k-1]
            coeff[0] *= x
        for i, (x, delta) in enumerate(zip(a, d)):
            total = prev = Fraction(0)
            if delta:
                for k in range(n):
                    prev = (coeff[k]-delta*prev)/x if x else coeff[k+1]/delta
                    total += prev/(k+1)
            yield (i,), delta*total


def _value(x):
    value = number(x)
    if value is None or (value == 0 and x != 0):
        raise Invalid("乘积或贡献超出可表示范围，未生成完整结果，请按统一单位换算后再算", ["args", "scale"])
    return value


def decompose(args, frame, adopted, cancelled=None):
    _check(cancelled)
    factors = args["factors"]
    if frame is not None:
        units = _transform.units_for(frame, adopted)
        factors = []
        for name in args["factors"]:
            _check(cancelled)
            values = numbers(frame, name)
            x, y = (values[i-1] for i in args["rows"])
            factors.append(dict(name=name, before=x, after=y, unit=units.get(name)))
    if "order" in args:
        by_name = {f["name"]: f for f in factors}
        factors = [by_name[key] for key in args["order"]]
    mode, scale, unit = args["method"], exact(args["scale"]), args.get("unit")
    limits = [RULES[mode], "按所列同口径分量作算术拆分，不能证明因果。由总量反推的分量只能核内部一致性。"]
    stats = dict(method=mode, factors=factors, periods=args["periods"], unit=unit, scale=args["scale"],
                 rows=args.get("rows"), input_rows=len(frame) if frame is not None else 0, limits=limits,
                 reported=args.get("totals"), comparable=args.get("comparable", True))
    totals = []
    sides = []
    ok = stats["comparable"]
    if not ok:
        limits.append("两期口径或单位不可比，保留各期分量和可算乘积，不比较或分摊。")
    for i, side in enumerate(("before", "after")):
        values = [f[side] for f in factors]
        missing = [f["name"] for f in factors if f[side] is None]
        reported = args.get("totals", [None, None])[i]
        if missing:
            ok = False
            limits.append(f"{args['periods'][i]} 的 {missing} 未知，未按零处理，不能完整分摊。")
            totals.append(None)
        else:
            sides.append(list(map(exact, values)))
            total = scale*prod(sides[-1])
            totals.append(total)
            if reported is not None and total != exact(reported):
                ok = False
                limits.append(f"{args['periods'][i]} 乘积减报告值为 {total-exact(reported)}，未强行分配差额。")
    stats["products"] = [None if x is None else _value(x) for x in totals]

    def difference(pair):
        return pair[1]-pair[0] if stats["comparable"] and None not in pair else None

    delta = difference(totals)
    stats["product_change"] = _value(delta) if delta is not None else None
    if stats["reported"]:
        change = difference([None if x is None else exact(x) for x in stats["reported"]])
        stats["reported_change"] = _value(change) if change is not None else None
    formula = f"{args['scale']} × " + " × ".join(f["name"] for f in factors)
    stats["calculations"] = [dict(label="两期乘积及分摊", formula=formula+"。"+RULES[mode], unit=unit)]
    stats.update(output_rows=0, allocated=False)
    if not ok:
        return None, stats, None
    rows = []
    size = 0
    check = Fraction(0)
    for term, amount in _terms(mode, *sides, cancelled):
        _check(cancelled)
        amount *= scale
        check += amount
        names = [factors[j]["name"] for j in term]
        row = ["交互" if len(names) > 1 else "因素", json.dumps(names, ensure_ascii=False),
               _value(amount), str(amount), number(100*amount/delta) if delta else None]
        size += len(json.dumps(row, ensure_ascii=False).encode()) + 2
        if size > _worker.MAX_MEMBER_BYTES:
            raise Invalid("贡献表超过成员字节资源，未输出部分结果。可先核两期总量或改用简短因素名", ["args"])
        rows.append(row)
    if check != delta:
        raise ArithmeticError("分摊未闭合")
    if not delta:
        limits.append("净变化为零，贡献率无定义，仍保留绝对贡献。")
    stats.update(output_rows=len(rows), allocated=True, exact_sum=str(check), total_contribution=_value(check))
    table = pd.DataFrame(rows, columns=COLUMNS, dtype=object)
    if unit:
        table.attrs["column_units"] = {"contribution": unit, "exact_value": unit}
    return table, stats, None

