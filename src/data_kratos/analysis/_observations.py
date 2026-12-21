"""Shared positional input and scope checks for registered analyses."""
from fractions import Fraction

from data_kratos.analysis import _aggregate, _explore, _transform, _types
from data_kratos.contracts.errors import Invalid


def numbers(frame, column, *, invalid_message=None):
    series = frame[column]
    _types.require_number_format(series, ["args", column])
    values, counts, compatible = _explore.numeric_rows(series, frame.attrs.get("column_types", {}).get(column))
    if not compatible:
        raise Invalid(f"{column} 不是数值列", ["args", column])
    if invalid_message and (counts["non_numeric"] or counts["nonfinite_excluded"]):
        raise Invalid(invalid_message, ["args", column])
    return values


def identities(frame, col):
    _aggregate._scalar_column(frame[col], ["args", col])
    return [_types.scalar_key(v) for v in _types.normalized_values(frame[col])]


def unit_evidence(frame, adopted, metric, column, positions):
    declared = _transform.units_for(frame, adopted).get(metric)
    if column is None:
        return declared, None
    labels = _types.normalized_values(frame[column])
    values = [labels[i] for i in positions]
    if not values or any(not isinstance(x, str) or not x.strip() for x in values):
        return None, "单位列未完整覆盖"
    if len(set(values)) > 1 or (declared and declared != values[0]):
        return None, "单位标签不一致"
    return values[0], None


def exact(x):
    return Fraction(str(x))


def number(x):
    if x is None:
        return None
    if type(x) is int:
        return x if _types.finite_number(x) else None
    try:
        out = int(x) if isinstance(x, Fraction) and x.denominator == 1 else float(x)
    except (ValueError, OverflowError):
        return None
    return out if _types.finite_number(out) else None
