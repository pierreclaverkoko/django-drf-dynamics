"""Full-list export (CSV / XLSX / PDF) for dynamic list viewsets. See the README "Exports" section."""

from typing import Any


def __getattr__(name: str) -> Any:  # lazy: importing the models needs the app registry
    if name == "ExportableDynamicListMixin":
        from .mixins import ExportableDynamicListMixin

        return ExportableDynamicListMixin
    raise AttributeError(name)
