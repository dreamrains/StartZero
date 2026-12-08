"""Shared syntax for numbers imported or converted from text."""

import math
import re
from numbers import Real

NUMBER = re.compile(r"[+-]?(?:(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
MAX_SAFE_INTEGER = 2**53 - 1
SWAP_SEPARATORS = str.maketrans(",.", ".,")
INVALID = object()


def finite_number(value) -> bool:
    if not isinstance(value, Real) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _number_token(token: str):
    if not NUMBER.fullmatch(token):
        return INVALID
    token = token.replace(",", "")
    try:
        parsed = int(token) if not any(mark in token for mark in ".eE") else float(token)
    except (ValueError, OverflowError):
        return INVALID
    return parsed if finite_number(parsed) else INVALID


def ambiguous_number(value) -> bool:
    if not isinstance(value, str):
        return False
    token = value.strip().replace("，", ",")
    if "," not in token and "." not in token:
        return False
    point, comma = _number_token(token), _number_token(token.translate(SWAP_SEPARATORS))
    return comma is not INVALID and point != comma


def number(value, fmt: str | None = None):
    if finite_number(value):
        return value
    if not isinstance(value, str) or (fmt is None and ambiguous_number(value)):
        return INVALID
    token = value.strip().replace("，", ",")
    return _number_token(token.translate(SWAP_SEPARATORS) if fmt == "decimal_comma" else token)
