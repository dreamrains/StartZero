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
