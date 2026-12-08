"""受信格式化与实际文件的登记。"""

import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal

from data_kratos.contracts.codec import TABLE_JSON_FORMAT, encode
from data_kratos.contracts.errors import KratosError
from data_kratos.storage.api import get_artifact, put_artifact

MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "json": "application/json; charset=utf-8",
}


def filename(title, extension):
    safe = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", title).strip(" .")[:80] or "result"
    return f"{safe}.{extension}"


def csv_bytes(table, *, lineterminator="\n"):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator=lineterminator)
    writer.writerow(table["columns"])
    for row in table["rows"]:
        writer.writerow(["" if value is None else value for value in row])
    return buffer.getvalue().encode("utf-8-sig")


def _excel_value(value, kind):
    if isinstance(value, str) and kind == "date":
        return date.fromisoformat(value)
    if isinstance(value, str) and kind == "datetime":
        parsed = datetime.fromisoformat(value)
        fraction = re.search(r":\d{2}[.,](\d+)", value)
        exact_millis = not fraction or not fraction.group(1)[3:].strip("0")
        # Keep ISO text when Excel cannot preserve the instant or its precision.
        return parsed if parsed.utcoffset() is None and exact_millis else value
    if isinstance(value, (list, dict)):
        raise ValueError("Excel 单元格无法保留结构化值，请使用 JSON")
    if isinstance(value, str) and (len(value) > 32_767 or not value):
        raise ValueError("Excel 单元格无法原样保留超长文本或零长度文本，请使用 JSON")
    if type(value) in (int, float) and Decimal(format(value, ".16g")) != (value if type(value) is int else Decimal(str(value))):
        raise ValueError("Excel 单元格无法原样保留该数值精度，请使用 JSON")
    return value


def _xlsx_bytes(table):
    from openpyxl import Workbook

    columns, rows = table["columns"], table["rows"]
    if len(columns) > 16_384 or len(rows) + 1 > 1_048_576:
        raise ValueError("数据超出一个 Excel 工作表的行列范围")
    kinds = table.get("column_types", {})
    book = Workbook(iso_dates=True)
    sheet = book.active
    sheet.title = "数据"
    for index, row in enumerate((columns, *rows), 1):
        for position, (column, value) in enumerate(zip(columns, row, strict=True), 1):
            value = _excel_value(value, kinds.get(column) if index > 1 else None)
            cell = sheet.cell(index, position, value)
            if isinstance(value, str):
                cell.data_type = "s"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def render(fmt, table):
    if fmt == "csv":
        return csv_bytes(table, lineterminator="\r\n")
    if fmt == "xlsx":
        return _xlsx_bytes(table)
    return encode({"format": TABLE_JSON_FORMAT, **{key: table[key] for key in ("columns", "rows")},
                   "scope": table.get("scope", "")})


def register_formats(store, table, formats, parent_ref, title):
    files = {}
    for fmt in formats:
        file = {"format": fmt, "filename": filename(title, fmt), "media_type": MEDIA_TYPES[fmt],
                "parent_ref": parent_ref}
        try:
            data = render(fmt, table)
        except Exception as error:
            detail = str(error) if isinstance(error, ValueError) and str(error) else type(error).__name__
            files[fmt] = {**file, "status": "failed", "error": f"生成 {fmt.upper()} 失败（{detail}）"}
            continue
        try:
            digest = put_artifact(store, data)
            get_artifact(store, digest)  # Same digest check used for any registered original.
        except (OSError, KratosError) as error:
            files[fmt] = {**file, "status": "failed", "error": f"保存或校验 {fmt.upper()} 失败（{type(error).__name__}）"}
            continue
        files[fmt] = {**file, "status": "available", "sha256": digest}
    return files
