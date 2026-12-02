"""Cell value normalisation and spreadsheet formula-injection protection."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.utils.translation import gettext as _

from django_drf_dynamics.serializers.composite_cell import (
    AMOUNT_COMPOSITE_KIND,
    COMPOSITE_CELL_KIND,
    STACKED_CELL_KIND,
)

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
_NUMERIC_RE = re.compile(r"^[-+]?\d+(\.\d+)?$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def neutralize_formula(text: str) -> str:
    """Prefix text that a spreadsheet could interpret as a formula (OWASP CSV injection)."""
    if text and text.startswith(_FORMULA_PREFIXES) and not _NUMERIC_RE.match(text):
        return "'" + text
    return text


def clean_text(text: str) -> str:
    """Strip control characters (they break XLSX/XML) from a string."""
    return _CONTROL_RE.sub("", text)


def _join(parts: list[str], sep: str) -> str:
    return sep.join(p for p in parts if p)


def to_text(value: Any) -> str:
    """
    Convert a serialized list cell (as emitted by the list serializer) into the human value shown by the list.

    Handles composite / stacked / amount cells, ``ChoiceEnumField`` ``{value, title, css}`` dicts, booleans, lists.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return _("Yes") if value else _("No")
    if isinstance(value, Mapping):
        kind = value.get("kind")
        if kind == COMPOSITE_CELL_KIND:
            primary = to_text(value.get("primary"))
            secondary = to_text(value.get("secondary"))
            return f"{primary} ({secondary})" if primary and secondary else (primary or secondary)
        if kind == STACKED_CELL_KIND:
            return _join([to_text(value.get("top")), to_text(value.get("bottom"))], " / ")
        if kind == AMOUNT_COMPOSITE_KIND:
            return _join([to_text(value.get("amount")), to_text(value.get("currency"))], " ")
        for key in ("title", "label", "display", "name"):
            if key in value and not isinstance(value[key], (Mapping, list)):
                return to_text(value[key])
        return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True)
    if isinstance(value, (list, tuple, set)):
        return ", ".join(t for t in (to_text(v) for v in value) if t)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def to_cell(value: Any, *, numeric: bool = False) -> Any:
    """Return the final cell: safe text (formula-neutralised) or a number for numeric columns."""
    text = to_text(value)
    if numeric and text and _NUMERIC_RE.match(text):
        return Decimal(text)
    return neutralize_formula(clean_text(text))
