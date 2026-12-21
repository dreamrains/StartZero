"""单表登记方法共用的输入与列 ID 解析。"""

from data_kratos.contracts.errors import Invalid


def single_table(args, frames, fields):
    unknown = sorted(set(args) - fields - {"input"})
    if unknown:
        raise Invalid(f"未知的参数：{', '.join(unknown)}", ["args", unknown[0]])
    name = args.get("input")
    if len(frames) != 1 or not isinstance(name, str) or name not in frames:
        raise Invalid("input 须为本次唯一的表输入别名", ["args", "input"])
    return name, frames[name]


def column_id(value, available, path: list) -> str:
    if not isinstance(value, str) or value not in available:
        raise Invalid(f"列不存在：{value!r}", path)
    return value


def column_ids(values, available, path: list) -> list[str]:
    if not isinstance(values, list) or not values or not all(isinstance(col, str) for col in values):
        raise Invalid("须提供一个或多个精确列 ID", path)
    if len(set(values)) != len(values):
        raise Invalid("列 ID 不得重复", path)
    for column in values:
        column_id(column, available, path + [column])
    return values


SAVE_PARAMS = {
    "save_as": {"type": "string", "description": "用户明确另存时提供目标名称"},
    "replace_ref": {"type": "string", "description": "仅明确替换时提供同名对象的当前确切结果引用"},
    "formats": {"type": "array", "items": {"enum": ["csv", "xlsx", "json"]}, "description": "需要的实际导出格式"},
}


def save_options(args):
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
    return {"formats": list(dict.fromkeys(formats)), **({"save_as": name.strip()} if name else {})}
