"""Small layout clues from the parsed table. Nothing is dropped on import."""

from decimal import Decimal, DecimalException
import re


def hints(frame, *, header=None, sheet=None):
    header = list(header if header is not None else frame.columns)
    size = len(frame)
    clues = {}
    if sheet and re.fullmatch(r"(?:\d{4}[-年./])?(?:0?[1-9]|1[012])月?", sheet.strip()):
        clues["possible_month_sheet"] = sheet
    blanks = [i for i, col in enumerate(header, 1) if not col or str(col).startswith("Unnamed: ")]
    if blanks:
        clues["incomplete_header"] = blanks[:12]
    for i in sorted(set(range(min(6, size))) | set(range(max(0, size - 6), size))):
        row = frame.iloc[i, :12].tolist()
        texts = [v.strip() for v in row if isinstance(v, str) and v.strip()]
        if not texts:
            continue
        occupied = [v for v in row if v is not None and str(v).strip()]
        if len(occupied) == 1 and len(row) > 1:
            clues.setdefault("single_cell_rows", []).append(i + 1)
        elif (blanks and i < 3 and len(texts) >= 2
              and all(any(c.isalpha() for c in v) for v in texts)):
            clues.setdefault("possible_header_rows", []).append(i + 1)
    # Check arithmetic only in the inspected boundary samples. A match is
    # a reason to inspect that row, never a decision to exclude it.
    for start in {0, max(0, size - 6)}:
        totals = {}
        for i in range(start, min(start + 6, size)):
            for j, value in enumerate(frame.iloc[i, :12].tolist()):
                try:
                    number = Decimal(str(value))
                    if not number.is_finite():
                        totals.pop(j, None)
                        continue
                    prior, count = totals.get(j, (0, 0))
                    totals[j] = (prior + number, count + 1)
                except DecimalException:
                    totals.pop(j, None)
                    continue
                if count >= 2 and prior == number and number:
                    matches = clues.setdefault("sum_matches", [])
                    if [i + 1, j + 1] not in matches:
                        matches.append([i + 1, j + 1])
    if not clues:
        return {}
    return {"layout": {**clues, "scope": "仅查首尾各至多6条、前12列。行号从导入表头下第1条起，样本数值相加恰好相等不证明是合计行，不自动排除。"}}
