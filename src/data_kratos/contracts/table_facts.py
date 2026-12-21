"""Bounded facts about the rows of one registered table, shared by author and reviewer."""
from __future__ import annotations

from datetime import date
from fractions import Fraction
from itertools import islice
import math
import re


def _period(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})(?:[-/](\d{1,2})(?:[T ]00:00:00(?:\.0+)?)?)?", value)
    if match is None:
        return None
    try:
        return (3 if match[3] else 2, date(int(match[1]), int(match[2]), int(match[3] or 1)))
    except ValueError:
        return None


def observed_means(values):
    nonzero = [value for value in values if value != 0]
    if not nonzero or len(nonzero) == len(values):
        return {}
    return _means(lambda: iter(nonzero), len(values), len(nonzero), max(map(abs, nonzero)))


def _means(values, count, nonzero, scale):
    # Zeros change only the divisor. Scaling first adds avoidable rounding
    # error on ordinary counts, but is necessary when the sum overflows.
    try:
        total = math.fsum(values())
        scale = 1
    except OverflowError:
        total = math.fsum(value / scale for value in values())
    return {name: {"n": n, "mean": scale * (total / n)}
            for name, n in (("all_observed", count), ("observed_nonzero", nonzero))}


_BATCH = 2048


def _series(rows, positions, axis, idx, order):
    """Keep only witnesses and accumulators, never split a comparison at a batch boundary."""
    lo = hi = prev = None
    minimum = maximum = ties_lo = ties_hi = valid = zeros = 0
    examples, deltas = [], {}
    up = down = equal = 0
    stream = iter(order or positions)
    while batch := list(islice(stream, _BATCH)):
        for i in batch:
            value = rows[i][idx]
            if value is None:
                prev = None
                continue
            if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
                return {}
            valid += 1
            if lo is None or value < lo:
                lo, minimum, ties_lo = value, i, 1
            elif value == lo:
                ties_lo += 1
                minimum = min(i, minimum)
            if hi is None or value > hi:
                hi, maximum, ties_hi = value, i, 1
            elif value == hi:
                ties_hi += 1
                maximum = min(i, maximum)
            if value == 0:
                zeros += 1
                if len(examples) < 8:
                    examples.append(rows[i][axis])
            if order and prev is not None:
                before = rows[prev][idx]
                if value == before:
                    equal += 1
                else:
                    up += int(value > before)
                    down += int(value < before)
                    key = "first_rise" if value > before else "first_fall"
                    if key not in deltas:
                        deltas[key] = [rows[prev][axis], before, rows[i][axis], value]
                        deltas[key + "_rows"] = [prev + 1, i + 1]
            prev = i
    if not valid:
        return {}
    metric = {"min": [rows[minimum][axis], lo], "max": [rows[maximum][axis], hi],
              "min_ties": ties_lo, "max_ties": ties_hi, "zeros": zeros,
              "min_row": minimum + 1, "max_row": maximum + 1,
              "valid": valid, "missing": len(positions) - valid}
    if 0 < zeros < valid:
        scale = max(abs(lo), abs(hi))
        def values():
            return (rows[i][idx] for i in positions if rows[i][idx] is not None)
        metric.update(zero_rows_sample=examples, **_means(values, valid, valid - zeros, scale))
    if order and valid < len(order) <= 14 and len(order) >= 2:
        # Preserve the distinction between a missing value on a recorded date
        # and a date absent from the table. Never bridge a gap for a daily rate.
        pairs = []
        previous = None
        for i in order:
            if rows[i][idx] is None:
                continue
            if previous is not None:
                a, b = rows[previous], rows[i]
                left, right = _period(a[axis]), _period(b[axis])
                if left and right and left[0] == right[0] == 3:
                    pairs.append([left[1].isoformat(), a[idx], right[1].isoformat(), b[idx],
                                  (right[1] - left[1]).days])
            previous = i
        if pairs:
            metric["observed_pairs"] = pairs
            metric["missing_values"] = [rows[i][axis] for i in order if rows[i][idx] is None]
    if order:
        metric.update(**deltas, rises=up, falls=down, equal=equal, comparable=up + down + equal,
                      first=[rows[order[0]][axis], rows[order[0]][idx]],
                      last=[rows[order[-1]][axis], rows[order[-1]][idx]])
    return metric


def table_facts(columns, rows, basis=None, *, selection=None, row_basis=None, excluded=None):
    """Only selected measures are scanned for typed groups. A table reference selects no hidden axes."""
    if len(rows) < 2 or len(columns) < 2:
        return {}
    basis = basis or {}
    # Derivations describe their operands separately from the inherited group identity.
    grain = row_basis or basis
    keys = grain.get("group_by") or []
    calendar = grain.get("calendar") or {}
    if selection:
        keys = [selection["x"]] + ([selection["group"]] if selection["group"] else [])
    key = calendar.get("column") or (keys[0] if keys else columns[0])
    if key not in columns or any(k not in columns for k in keys):
        return {}
    axis = columns.index(key)
    measures = basis.get("measures") or grain.get("measures") or []
    if not keys and not selection and basis.get("column_sources"):
        return {"rows": len(rows), "scope": "未保留完整分组键，不能从列来源还原序列"}
    if not basis and not selection and not row_basis:
        # A numeric first column is not evidence of an axis. Without a selected
        # operation, avoid turning every other numeric column into an extra result.
        if len(columns) > 32 or all(type(row[axis]) in (int, float) for row in rows):
            return {"rows": len(rows), "scope": "未指定目标列或可识别的序列键，未生成全表序列结论"}
    targets = {s["name"] for s in measures} if measures or row_basis else set(columns) - {key}
    if selection and (len(columns) > 32 or len(keys) > 1):
        targets = set(selection["y"])
    if excluded:
        targets.difference_update(excluded)
    positions = range(len(rows))
    if len(keys) > 1:
        if not calendar and not selection:
            return {"rows": len(rows), "keys": keys, "scope": "多维分组未指定时间轴"}
        by = [columns.index(k) for k in keys if k != key]
        groups = {}
        for i, row in enumerate(rows):
            if any(isinstance(row[j], (dict, list)) for j in by):
                return {"rows": len(rows), "keys": keys, "scope": "分组键非标量"}
            groups.setdefault(tuple((type(row[j]), row[j]) for j in by), []).append(i)
        return {"key": key, "rows": len(rows), "series": [
            {"group": {columns[j]: rows[pos[0]][j] for j in by},
             **_partition(columns, rows, axis, targets, pos, calendar, True)}
            for pos in groups.values()]}
    facts = _partition(columns, rows, axis, targets, positions, calendar, bool(keys))
    if not facts:
        return {}
    coverage = grain.get("coverage") or {}
    if grain.get("subset") or coverage.get("partial_returned") or coverage.get("rank_omitted"):
        facts["subset"] = True
    labels = [r[axis] for r in rows]
    total = next((m["name"] for m in measures if m.get("op") == "SIZE" and m["name"] in columns), None)
    if total:
        ratios = {}
        for m in measures:
            other = m["name"]
            if m.get("op") != "COUNT_EQ" or other not in columns:
                continue
            n, d = columns.index(other), columns.index(total)
            ranked = [(Fraction(row[n], row[d]), i) for i, row in enumerate(rows)
                      if type(row[n]) is int and type(row[d]) is int and row[d] > 0]
            if ranked:
                top = max(rate for rate, _ in ranked)
                winners = [i for rate, i in ranked if rate == top]
                pos = winners[0]
                ratios[other] = {"denominator": total, "max": [labels[pos], rows[pos][n], rows[pos][d]],
                                 "ties": len(winners)}
        if ratios:
            facts["conditional_shares"] = ratios
    return facts


def _partition(columns, rows, axis, targets, positions, calendar, declared):
    labels = [rows[i][axis] for i in positions]
    if not all(isinstance(v, (str, int, float)) and len(str(v)) <= 80 for v in labels):
        return {"rows": len(labels), "scope": "键缺失或无可用顺序"} if declared else {}
    periods = [_period(v) for v in labels]
    temporal = all(periods) and len({v[0] for v in periods}) == 1
    duplicates = len(labels) - len(set(periods if temporal else labels))
    if duplicates and not declared:
        return {}
    facts = {"key": columns[axis], "rows": len(labels)}
    order = []
    if duplicates:
        facts["duplicate_keys"] = duplicates
    elif temporal:
        order = [i for _, i in sorted(zip(periods, positions))]
        first, last = min(periods)[1], max(periods)[1]
        grain = calendar.get("period", "day" if periods[0][0] == 3 else "month")
        months = {"month": 1, "quarter": 3, "year": 12}.get(grain)
        span = (((last.year - first.year) * 12 + last.month - first.month) // months if months
                else (last - first).days // (7 if grain == "week" else 1))
        facts["calendar"] = {"first_row_date": rows[order[0]][axis], "last_row_date": rows[order[-1]][axis],
                             "ordered": all(a == b for a, b in zip(order, positions)),
                             "unrepresented_days" if grain == "day" else "unrepresented_periods": span + 1 - len(order)}
    metrics = {}
    for idx, col in enumerate(columns):
        if col in targets and (metric := _series(rows, positions, axis, idx, order)):
            metrics[col] = metric
    return {**facts, "columns": metrics} if metrics or declared else {}
