"""单源转换与缺失处理，按列及输入行位置记录真实效果。"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import datetime

import pandas as pd

from data_kratos.analysis import _types
from data_kratos.analysis._table_args import column_ids, single_table
from data_kratos.contracts.errors import Invalid

STRATEGIES = ("keep", "drop", "fill_mean", "fill_median", "fill_mode", "fill_constant")
NUMBER_FORMAT_HINT = "数字、百分数和后缀数的 format 取字符串 " + " 或 ".join(_types.NUMBER_FORMATS)


def validate_diagnose(args, frames) -> dict:
    name, frame = single_table(args, frames, {"columns"})
    return {"input": name, "columns": column_ids(args.get("columns", list(frame.columns)), frame, ["args", "columns"])}


def validate_convert(args, frames) -> dict:
    name, frame = single_table(args, frames, {"auto", "columns", "conversions"})
    if args.get("auto") is True and "conversions" not in args:
        columns = column_ids(args.get("columns", list(frame.columns)), frame, ["args", "columns"])
        return {"input": name, "auto": True, "columns": columns}
    specs = args.get("conversions")
    if "conversions" in args and ("auto" in args or "columns" in args):
        raise Invalid("显式 conversions 已逐项选列，请移除 auto 和 columns",
                      ["args", "auto" if "auto" in args else "columns"])
    if not isinstance(specs, list) or not specs:
        raise Invalid("须显式提供 conversions，或选择 auto=true 自动转换", ["args"])
    for index, spec in enumerate(specs):
        path = ["args", "conversions", index]
        if not isinstance(spec, dict):
            raise Invalid("转换规则须为包含 column、target_type 和 on_error 的对象", path)
        for key in spec:
            if key not in {"column", "target_type", "on_error", "format", "sum_divisor"}:
                raise Invalid(f"转换规则不支持字段 {key}。{NUMBER_FORMAT_HINT}", path + [key])
        if spec.get("target_type") not in _types.TARGETS:
            raise Invalid("未知的转换目标类型", path + ["target_type"])
        if spec.get("on_error") not in _types.BAD_VALUES:
            raise Invalid("on_error 须为 keep（保留原值）或 null（记为缺失）", path + ["on_error"])
        target = spec["target_type"]
        if "sum_divisor" in spec and (target not in _types.NUMERIC_TARGETS
                                      or not _types.finite_number(spec["sum_divisor"]) or spec["sum_divisor"] <= 0):
            raise Invalid("数值合计换算除数须为有限正数", path + ["sum_divisor"])
        if target == "datetime":
            _types.validate_format(spec.get("format"), path + ["format"])
        elif "format" in spec and (target not in _types.NUMERIC_TARGETS or spec["format"] not in _types.NUMBER_FORMATS):
            raise Invalid(NUMBER_FORMAT_HINT, path + ["format"])
    column_ids([spec.get("column") for spec in specs], frame, ["args", "conversions"])
    return {"input": name, "conversions": specs}


def validate_missing(args, frames) -> dict:
    name, frame = single_table(args, frames, {"columns", "strategy", "value"})
    strategy = args.get("strategy")
    if strategy not in STRATEGIES:
        raise Invalid("须声明缺失值处理策略", ["args", "strategy"])
    params = {"input": name, "columns": column_ids(args.get("columns"), frame, ["args", "columns"]), "strategy": strategy}
    if strategy == "fill_constant":
        if _types.scalar_kind(args.get("value")) is None:
            raise Invalid("常量须为有限数值、布尔值或文本", ["args", "value"])
        params["value"] = args["value"]
    elif "value" in args:
        raise Invalid("value 由 fill_constant 使用", ["args", "value"])
    return params


def diagnose(args, frame) -> dict:
    declared = frame.attrs.get("column_types", {})
    return {"input_rows": len(frame), "output_rows": len(frame),
            "columns": [_types.diagnose(col, frame[col], declared.get(col),
                                        rate_scale=frame.attrs.get("rate_scales", {}).get(col),
                                        excluded=frame.attrs.get("rate_exclusions", {}).get(col, ()))
                        for col in args["columns"]], "limits": []}


def convert(args, frame) -> tuple[pd.DataFrame, dict, dict]:
    result = frame.copy()
    result.attrs["column_types"] = declared = dict(frame.attrs.get("column_types", {}))
    if args.get("auto"):
        diagnostics = diagnose(args, frame)["columns"]
        specs = [{"column": row["column"], "target_type": row["suggested_type"], "on_error": "keep",
                  **({"format": row["format"]} if "format" in row else {})} for row in diagnostics if row["eligible"]]
        skipped = [row for row in diagnostics if not row["eligible"]]
    else:
        specs, skipped = args["conversions"], []
    columns, rows = [], {}
    for spec in specs:
        col, target, policy = spec["column"], spec["target_type"], spec["on_error"]
        output, converted_rows, failed_rows, missing_rows = [], [], [], []
        ambiguous_rows = []
        format_choices = 0
        scale = frame.attrs.get("rate_scales", {}).get(col) if target == "percentage_to_float" else None
        excluded = set(frame.attrs.get("rate_exclusions", {}).get(col, ()))
        reused = []
        for index, value in enumerate(_types.normalized_values(frame[col]), 1):
            if value is None:
                missing_rows.append(index)
                output.append(None)
                continue
            if scale and index not in excluded and _types.finite_number(value):
                converted = value if scale == 1 else _types.numeric_total([value], scale)
                reused.append(index)
            else:
                converted = _types.convert_value(value, target, spec.get("format"))
                if ("format" in spec and converted is not _types.INVALID and _types.needs_number_format(value, target)
                        and _types.convert_value(value, target, "decimal_point") is not _types.INVALID):
                    format_choices += 1
            if converted is _types.INVALID:
                failed_rows.append(index)
                if "format" not in spec and _types.needs_number_format(value, target):
                    ambiguous_rows.append(index)
                    output.append(value)
                else:
                    output.append(value if policy == "keep" else None)
            else:
                converted_rows.append(index)
                output.append(converted)
        result[col] = pd.Series(output, index=result.index, dtype=object)
        new_missing_rows = [index for index in failed_rows if output[index - 1] is None]
        status = "applied" if converted_rows else "skipped"
        if failed_rows:
            status = "partial" if converted_rows else "failed"
        report = {**spec, "original_missing": len(missing_rows), "converted": len(converted_rows),
                  "failed": len(failed_rows), "new_missing": len(new_missing_rows),
                  "remaining_missing": len(missing_rows) + len(new_missing_rows),
                  "status": status}
        if reused:
            report.update(input_scale=scale, known_scale_rows=len(reused))
        if failed_rows:
            report["reason"] = ("含未声明数字格式的原值，已保留" if ambiguous_rows else "存在无法转换为目标类型的原值")
        if ambiguous_rows:
            report["format_required"] = len(ambiguous_rows)
        if format_choices:
            report["format_choices"] = format_choices
        if not converted_rows and not failed_rows:
            report["reason"] = "没有非缺失值"
        if converted_rows or new_missing_rows or not failed_rows:
            declared[col] = "mixed" if len(failed_rows) > len(new_missing_rows) else _logical_type(target)
        if target in _types.NUMERIC_TARGETS:
            # Only successfully converted cells contribute, even when bad input is retained.
            sample = [output[i - 1] for i in converted_rows]
            total = _types.numeric_total(sample)
            report["numeric"] = {"valid": len(sample), "zeros": sample.count(0), "sum": total,
                                 "min": min(sample, default=None), "max": max(sample, default=None)}
            if "sum_divisor" in spec:
                report["numeric"]["scaled_sum"] = _types.numeric_total([total], spec["sum_divisor"]) if total is not None else None
        if target == "category" and converted_rows:
            labels = dict.fromkeys(_types.scalar_key(output[index - 1]) for index in converted_rows)
            report["categories"] = [_types.preview_value(value) for _, value in labels]
        columns.append(report)
        rows[col] = {"original_missing_rows": missing_rows, "converted_rows": converted_rows,
                     **({"known_scale_rows": reused} if reused else {}),
                     "failed_rows": failed_rows, "new_missing_rows": new_missing_rows}
    limits = [f"{col['column']} 未全部转换，{col['reason']}" for col in columns if col["failed"]]
    stats = {"input_rows": len(frame), "output_rows": len(result), "auto": args.get("auto", False),
             "columns": columns, "skipped": skipped, "limits": limits}
    return result, stats, _positions(frame, rows)


def _logical_type(target: str) -> str:
    return {"percentage_to_float": "numeric", "numeric_with_suffix": "numeric",
            "date_int_to_datetime": "datetime"}.get(target, target)


def missing(args, frame) -> tuple[pd.DataFrame, dict, dict]:
    result = frame.copy()
    result.attrs["column_types"] = declared = dict(frame.attrs.get("column_types", {}))
    strategy = args["strategy"]
    columns, details, limits, removed_rows = [], {}, [], set()
    for col in args["columns"]:
        values = _types.normalized_values(frame[col])
        missing_rows = [index for index, value in enumerate(values, 1) if value is None]
        observed = [value for value in values if value is not None]
        filled_rows = []
        report = {"column": col, "original_missing": len(missing_rows), "new_missing": 0}
        if strategy == "drop":
            removed_rows.update(missing_rows)
        elif missing_rows and strategy != "keep":
            value, reason, used, excluded = _fill_value(strategy, observed, args.get("value"), declared.get(col))
            if value is _types.INVALID:
                report.update(status="skipped", reason=reason, used=used, excluded=excluded)
                limits.append(f"{col}：{reason}")
            else:
                result[col] = pd.Series([value if raw is None else raw for raw in values], index=result.index, dtype=object)
                filled_rows = missing_rows
                report.update(status="applied", fill_value=_types.preview_value(value), used=used, excluded=excluded)
                if not observed and not declared.get(col):
                    declared[col] = _types.scalar_kind(value)
        if strategy == "keep":
            report["status"] = "kept"
        elif strategy == "drop" and missing_rows:
            report["status"] = "applied"
        report.setdefault("status", "no_missing")
        report["filled"] = len(filled_rows)
        columns.append(report)
        details[col] = {"original_missing_rows": missing_rows, "filled_rows": filled_rows}
    if removed_rows:
        result = result.iloc[[index for index in range(len(frame)) if index + 1 not in removed_rows]].copy()
        _types.project_cell_rows(result, frame, {col: col for col in result.columns})
    for report in columns:
        col = report["column"]
        removed_missing = sum(index in removed_rows for index in details[col]["original_missing_rows"])
        report.update(removed_missing=removed_missing,
                      remaining_missing=report["original_missing"] - report["filled"] - removed_missing)
    stats = {"input_rows": len(frame), "output_rows": len(result), "strategy": strategy,
             "filled": sum(item["filled"] for item in columns), "deleted_rows": len(removed_rows),
             "columns": columns, "limits": limits}
    if strategy == "fill_mode":
        stats["tie_rule"] = "并列时取在原列最先出现的可用值"
    return result, stats, {**_positions(frame, details), "deleted_rows": sorted(removed_rows)}


def _fill_value(strategy, observed, value, declared):
    if strategy == "fill_constant":
        constant = _constant(value, observed, declared)
        return constant, "常量与列类型不符", 0, 0
    if strategy in ("fill_mean", "fill_median"):
        values = [value for value in observed if _types.finite_number(value)]
        if values:
            try:
                result = statistics.mean(values) if strategy == "fill_mean" else statistics.median(values)
            except (OverflowError, ValueError):
                result = _types.INVALID
            if _types.finite_number(result):
                return result, "", len(values), len(observed) - len(values)
            return _types.INVALID, "填补值超出有限数值范围", len(values), len(observed) - len(values)
        return _types.INVALID, "没有有限数值可用于填补", 0, len(observed)
    values = [value for value in observed if _types.scalar_kind(value) is not None]
    if not values:
        return _types.INVALID, "没有可用于填补的观测值", 0, len(observed)
    counts = Counter(map(_types.scalar_key, values))
    winner = max(counts, key=counts.get)
    return winner[1], "", len(values), len(observed) - len(values)


def _constant(value, observed, declared):
    kinds = {_types.scalar_kind(item) for item in observed}
    if declared == "datetime" or kinds == {"datetime"}:
        try:
            return datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return _types.INVALID
    kind = _types.scalar_kind(value)
    if declared in ("numeric", "bool", "text"):
        return value if kind == declared else _types.INVALID
    if kinds and kinds != {kind}:
        return _types.INVALID
    return value


def _positions(frame, rows) -> dict:
    return {"row_positions": "输入表按原行序从 1 起算", "columns": rows,
            **({"input_file_lines": frame.attrs["line_numbers"]} if "line_numbers" in frame.attrs else {})}
