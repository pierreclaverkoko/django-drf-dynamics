"""Resolution of exported columns from a viewset's dynamic list configuration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rest_framework import serializers

from . import conf
from .errors import INVALID_COLUMNS, ExportError

_NUMERIC_FIELDS = (serializers.DecimalField, serializers.IntegerField, serializers.FloatField)
MAX_LABEL_LENGTH = 100


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    numeric: bool = False


def is_denied(name: str) -> bool:
    """True when a field name matches the deny-list (token-wise, e.g. ``api_key`` but not ``monkey``)."""
    padded = f"_{name.lower()}_"
    return any(f"_{entry}_" in padded for entry in conf.deny_fields())


def _config_fields(view: Any, config_name: str | None) -> list[str]:
    configs = getattr(view, "list_configurations", None) or {}
    if not configs:
        return []
    config = view.get_list_configuration(config_name or None)
    return [f for f in config.get("fields", []) if isinstance(f, str)]


def _all_configured_fields(view: Any) -> list[str]:
    seen: list[str] = []
    for config in (getattr(view, "list_configurations", None) or {}).values():
        for f in config.get("fields", []):
            if isinstance(f, str) and f not in seen:
                seen.append(f)
    return seen


def _exportable(view: Any, serializer: Any, name: str) -> bool:
    field = serializer.fields.get(name)
    if field is None or getattr(field, "write_only", False):
        return False
    if getattr(field, "exportable", True) is False:
        return False
    if name in (getattr(view, "export_exclude_fields", None) or ()):
        return False
    if name in (getattr(getattr(serializer.__class__, "Meta", None), "export_exclude", None) or ()):
        return False
    return not is_denied(name)


def _label(view: Any, serializer: Any, name: str) -> str:
    overrides = getattr(view, "export_labels", None) or {}
    if name in overrides:
        return str(overrides[name])
    field = serializer.fields[name]
    return str(field.label or name.replace("_", " ").title())


def normalize_requested(raw: Any) -> list[tuple[str, str | None]]:
    """Accept ``["a", {"key": "b", "label": "B"}]`` and return ``[(key, label|None)]``."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)) or len(raw) > 200:
        raise ExportError(INVALID_COLUMNS)
    out: list[tuple[str, str | None]] = []
    for item in raw:
        if isinstance(item, str) and item:
            out.append((item, None))
        elif isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"]:
            label = item.get("label")
            if label is not None and not isinstance(label, str):
                raise ExportError(INVALID_COLUMNS)
            out.append((item["key"], label[:MAX_LABEL_LENGTH] if label else None))
        else:
            raise ExportError(INVALID_COLUMNS)
    return out


def resolve_columns(view: Any, serializer: Any, config_name: str | None, requested: Any = None) -> list[Column]:
    """
    Columns to export, in order.

    Default: the exportable fields of the list configuration (``config`` query param, like the list GET); without any
    ``list_configurations`` the serializer fields. ``requested`` may reorder/subset them and may use any field of any
    configuration of the viewset; anything else (or a denied / ``exportable=False`` field) is ``invalid_columns``.
    """
    default = _config_fields(view, config_name) or list(serializer.fields.keys())
    wanted = normalize_requested(requested)
    if wanted:
        allowed = set(default) | set(_all_configured_fields(view))
        if not allowed:
            allowed = set(serializer.fields.keys())
        pairs = wanted
        for key, _label_ in pairs:
            if key not in allowed or not _exportable(view, serializer, key):
                raise ExportError(INVALID_COLUMNS)
    else:
        pairs = [(k, None) for k in default if _exportable(view, serializer, k)]
    if not pairs:
        raise ExportError(INVALID_COLUMNS)
    seen: set[str] = set()
    columns: list[Column] = []
    for key, label in pairs:
        if key in seen:
            continue
        seen.add(key)
        columns.append(
            Column(key=key, label=label or _label(view, serializer, key), numeric=isinstance(serializer.fields[key], _NUMERIC_FIELDS))
        )
    return columns
