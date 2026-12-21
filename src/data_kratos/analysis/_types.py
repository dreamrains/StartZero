"""V02-08 的标量转换和整列诊断。"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time
from decimal import Decimal, DecimalException, localcontext
from fractions import Fraction
from numbers import Real

import pandas as pd

from data_kratos.contracts.errors import Invalid
from data_kratos.contracts.numbers import (INVALID as INVALID, NUMBER as NUMBER,
                                           ambiguous_number, finite_number as finite_number, number as number)

TARGETS = ("datetime", "numeric", "percentage_to_float", "bool", "category", "date_int_to_datetime",
           "numeric_with_suffix")
BAD_VALUES = ("keep", "null")
BOOL_VALUES = {"true": True, "false": False, "yes": True, "no": False, "是": True, "否": False,
               "y": True, "n": False, "1": True, "0": False}
SUFFIX_SCALES = dict.fromkeys("人个次天元件台笔条", 1) | {"万": 10_000, "亿": 100_000_000}
NUMBER_FORMATS = ("decimal_point", "decimal_comma")
NUMERIC_TARGETS = ("numeric", "percentage_to_float", "numeric_with_suffix")
RATIO_SCOPES = ("full", "paired", "columns")
LEADING_ZERO = re.compile(r"[+-]?0[0-9]+")
DATE_CODE = re.compile(r"[0-9]{8}")
YEAR_FIRST_SLASH = re.compile(r"^([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})(?=$|[ T])")
DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M",
                "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%d-%m-%Y")


def point_change(after_scale, before_scale, after="left", before="right"):
    """Use the same factors to calculate and explain a percentage-point change."""
    a, b = 100 // after_scale, 100 // before_scale
    if a == b == 100:
        formula = f"({after} - {before}) × 100（两列为比例小数）"
    else:
        formula = (after if a == 1 else f"({after} × 100)") + " - " + (
            before if b == 1 else f"({before} × 100)")
    return formula, lambda x, y: x * a - y * b


def numeric_total(values, divisor=1):
    """Aggregate finite operands only. Empty samples and unrepresentable totals stay unknown."""
    if not values:
        return None
    try:
        if all(type(x) is int for x in values):
            total = sum(values)
            if divisor != 1:
                total /= divisor
        else:
            # Sum the decimal representations used by the registry before converting back.
            # Cover the full span of finite binary64 exponents, including cancellation.
            with localcontext() as ctx:
                ctx.prec = 650 + len(str(len(values)))
                total = float(sum(Decimal(str(x)) for x in values) / Decimal(str(divisor)))
        return total if finite_number(total) else None
    except (DecimalException, ValueError, OverflowError, ZeroDivisionError):
        return None


def ratio_of_sums(pairs, scope):
    """Give partial coverage from the same rows as the known ratio."""
    members = [(a, b) for a, b in pairs if a is not None and b is not None]
    numerator = numeric_total([a for a, _ in members])
    denominator = numeric_total([b for _, b in members])

    def divide(a, b):
        if a is None or not b:
            return None
        try:
            # Divide the same decimal operands shown in the registry, as in derive and emit_ratio.
            value = a / b if type(a) is type(b) is int else float(Fraction(str(a)) / Fraction(str(b)))
        except OverflowError:
            return None
        return value if finite_number(value) else None

    known = divide(numerator, denominator)
    complete = len(members) == len(pairs)
    details = {"ratio_scope": scope, "rows_total": len(pairs), "paired_rows": len(members), "known_ratio": known}
    if scope == "columns":
        # Keep the paired diagnostic separate from the operands that produced the value.
        details.update(paired_numerator_sum=numerator, paired_denominator_sum=denominator)
        if complete:
            details.update(numerator_valid=len(pairs), denominator_valid=len(pairs))
        else:
            top = [a for a, _ in pairs if a is not None]
            base = [b for _, b in pairs if b is not None]
            details.update(numerator_valid=len(top), denominator_valid=len(base))
            numerator, denominator = numeric_total(top), numeric_total(base)
        full_denominator = denominator if details["denominator_valid"] == len(pairs) else None
        value = known if complete else divide(numerator, denominator)
    else:
        full_denominator = denominator if complete else (
            numeric_total([b for _, b in pairs]) if all(b is not None for _, b in pairs) else None)
        value = None if scope == "full" and not complete else known
    return value, {**details, "numerator_sum": numerator, "denominator_sum": denominator,
                   "full_denominator_sum": full_denominator}


def needs_number_format(value, target: str) -> bool:
    if target not in NUMERIC_TARGETS or not isinstance(value, str):
        return False
    token = value.strip().replace("，", ",")
    suffixes = {"percentage_to_float": "%", "numeric_with_suffix": SUFFIX_SCALES}.get(target)
    if suffixes is not None:
        if not token or token[-1] not in suffixes:
            return False
        token = token[:-1].rstrip()
    return ambiguous_number(token)


def require_number_format(series, toc):
    if not pd.api.types.is_numeric_dtype(series) and any(ambiguous_number(v) for v in series):
        raise Invalid(f"列 {series.name!r} 的数字格式有歧义。请核实小数点与千位符，依据不足时请用户确认后再转换", toc)


def _scaled(value, suffixes, fmt):
    if not isinstance(value, str):
        return INVALID
    text = value.strip()
    if not text or text[-1] not in suffixes:
        return INVALID
    base = number(text[:-1], fmt)
    if base is INVALID:
        return INVALID
    scaled = base * suffixes[text[-1]]
    return scaled if finite_number(scaled) else INVALID


def _date_code(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if finite_number(value) and value == int(value):
        return str(int(value))
    return ""


def _datetime(value, fmt):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if isinstance(value, str):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            pass
    return INVALID


def calendar_timestamp(value):
    """Parse typed dates, ISO timestamps and unambiguous year-first slash dates."""
    if isinstance(value, (dict, list)) or pd.isna(value):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if not isinstance(value, str):
        return None
    text = value.strip()
    text = YEAR_FIRST_SLASH.sub(
        lambda matched: "-".join(part.zfill(width) for part, width in zip(matched.groups(), (4, 2, 2))),
        text, count=1,
    )
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    # Keep fractions smaller than a microsecond when present.
    if "." in text or "," in text:
        try:
            return pd.Timestamp(text.replace(",", "."))
        except (ValueError, OverflowError):
            pass
    return parsed


def scalar_kind(value) -> str | None:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, str):
        return "text"
    if finite_number(value):
        return "numeric"
    if isinstance(value, date):
        return "datetime"
    return None


def scalar_key(value) -> tuple:
    return scalar_kind(value), value


def convert_value(value, target: str, fmt: str | None = None):
    if target == "numeric":
        return number(value, fmt)
    if target == "percentage_to_float":
        parsed = _scaled(value, {"%": 1}, fmt)
        return float(Decimal(str(parsed)).scaleb(-2)) if parsed is not INVALID else INVALID
    if target == "numeric_with_suffix":
        return _scaled(value, SUFFIX_SCALES, fmt)
    if target == "bool":
        if finite_number(value) and value in (0, 1):
            return bool(value)
        return BOOL_VALUES.get(str(value).strip().lower(), INVALID)
    if target == "category":
        return value if scalar_kind(value) is not None else INVALID
    if target == "date_int_to_datetime":
        code = _date_code(value)
        return _datetime(code, "%Y%m%d") if DATE_CODE.fullmatch(code) else INVALID
    return _datetime(value, fmt)


def preview_value(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def diagnose(column: str, series: pd.Series, declared_type=None, *, rate_scale=None, excluded=()) -> dict:
    values = series.dropna().tolist()
    base = {"column": column, "current_type": declared_type or pd.api.types.infer_dtype(values, skipna=True),
            "original_missing": len(series) - len(values), "sample": [preview_value(value) for value in values[:8]]}

    def report(target, reason, *, apply=False, fmt=None, successes=None):
        return {**base, "suggested_type": target, "eligible": apply, "reason": reason,
                **({"format": fmt} if fmt is not None else {}),
                **({"matched": successes, "unmatched": len(values) - successes} if successes is not None else {})}

    if not values:
        return report("keep", "没有非缺失值")
    if declared_type == "category":
        return report("keep", "已登记为类别")
    if rate_scale:
        if not excluded:
            return report("keep", "已登记比例小数" if rate_scale == 1 else "已登记百分数")
        pending = series.iloc[[pos - 1 for pos in excluded]].dropna().tolist()
        unmatched = sum(convert_value(value, "percentage_to_float") is INVALID for value in pending)
        return report("percentage_to_float", "沿用已知尺度，仍有未确认值" if unmatched else "已知比例与带 % 文本",
                      apply=not unmatched, successes=len(values) - unmatched)
    if any(isinstance(value, str) and LEADING_ZERO.fullmatch(value.strip()) for value in values):
        return report("keep", "含前导零的数字文本，保留原编码")
    if any(scalar_kind(value) is None and not isinstance(value, Real) for value in values):
        return report("keep", "含结构值，需先显式提取或指定转换")
    if all(isinstance(value, bool) for value in values):
        return report("keep", "已经是布尔值")

    if any(needs_number_format(value, target) for value in values for target in NUMERIC_TARGETS):
        return report("keep", "数字分隔或小数格式有歧义，需显式声明")

    suffixes = {value.strip()[-1:] for value in values if isinstance(value, str)} & SUFFIX_SCALES.keys()
    if any(isinstance(value, str) and value.strip().endswith("%") for value in values):
        hits = sum(convert_value(value, "percentage_to_float") is not INVALID for value in values)
        return report("percentage_to_float", "显式百分数字面量" if hits == len(values) else "含无效或混合百分数",
                      apply=hits == len(values), successes=hits)
    if suffixes and any(convert_value(value, "numeric_with_suffix") is not INVALID for value in values):
        hits = sum(convert_value(value, "numeric_with_suffix") is not INVALID for value in values)
        compatible = len(suffixes) == 1 or suffixes <= {"万", "亿"}
        apply = compatible and hits == len(values)
        return report("numeric_with_suffix", "全列符合明确后缀倍率" if apply else "单位混杂或含无法转换的后缀",
                      apply=apply, successes=hits)

    boolean_tokens = {str(value).strip().lower() for value in values}
    if boolean_tokens <= BOOL_VALUES.keys() and boolean_tokens - {"0", "1"}:
        return report("bool", "全列符合布尔映射", apply=True, successes=len(values))
    if all(DATE_CODE.fullmatch(_date_code(value)) for value in values):
        hits = sum(convert_value(value, "date_int_to_datetime") is not INVALID for value in values)
        reason = "八位数字含无效日历日期" if hits < len(values) else "八位数字也可能是编码，需显式声明"
        return report("date_int_to_datetime", reason, successes=hits)
    if all(isinstance(value, str) for value in values) and any(re.search(r"[0-9][./年-][0-9]", value) for value in values):
        matching = [fmt for fmt in DATE_FORMATS if all(_datetime(value, fmt) is not INVALID for value in values)]
        if len(matching) == 1:
            return report("datetime", "全列符合单一日期格式", apply=True, fmt=matching[0], successes=len(values))
        if len(matching) > 1:
            return report("datetime", "日期格式有歧义，需显式声明")
    if all(finite_number(value) for value in values) or all(isinstance(value, date) for value in values):
        return report("keep", "已是数值或日期类型")
    hits = sum(number(value) is not INVALID for value in values)
    if hits:
        return report("numeric", "全列符合无歧义的数值格式" if hits == len(values) else "含原始坏值或混合类型",
                      apply=hits == len(values), successes=hits)
    return report("keep", "无可自动采用的转换")


def rate_view(frame):
    """Analysis sees gaps where a retained cell has no established scale."""
    excluded = frame.attrs.get("rate_exclusions", {})
    if not excluded:
        return frame
    result = frame.copy(deep=False)
    for col, positions in excluded.items():
        values = normalized_values(frame[col])
        for pos in positions:
            values[pos - 1] = None
        result[col] = pd.Series(values, index=frame.index, dtype=object)
    result.attrs.pop("rate_exclusions", None)
    return result


def project_cell_rows(result, frame, origins):
    """Remap cell metadata after filtering, reordering, or renaming."""
    for key in ("rate_exclusions", "date_only_rows"):
        marked = frame.attrs.get(key)
        if not marked:
            continue
        result.attrs[key] = {}
        for name, origin in origins.items():
            if origin in marked:
                positions = set(marked[origin])
                rows = [n for n, index in enumerate(result.index, 1) if index + 1 in positions]
                if rows:
                    result.attrs[key][name] = rows


def normalized_values(series: pd.Series) -> list:
    return series.astype(object).where(series.notna(), None).tolist()


def validate_format(fmt, toc: list) -> str:
    if not isinstance(fmt, str) or not fmt.strip():
        raise Invalid("datetime 转换须声明 format", toc)
    # strptime 的错误包含声明本身有误和样本不匹配。用其格式编译检查前者。
    import _strptime

    try:
        _strptime.TimeRE().compile(fmt)
    except (KeyError, ValueError, re.error, IndexError) as error:
        raise Invalid(f"日期格式无效：{fmt!r}", toc) from error
    return fmt
