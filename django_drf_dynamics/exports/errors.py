"""Safe, machine-readable export error codes (never a raw exception message)."""

from __future__ import annotations

TOO_MANY_ROWS = "too_many_rows"
PERMISSION_DENIED = "permission_denied"
INVALID_FILTERS = "invalid_filters"
INVALID_COLUMNS = "invalid_columns"
INVALID_FORMAT = "invalid_format"
FORMAT_UNAVAILABLE = "format_unavailable"
TOO_MANY_EXPORTS = "too_many_exports"
EXPORT_FAILED = "export_failed"
TIMEOUT = "timeout"
QUEUE_UNAVAILABLE = "queue_unavailable"
STORAGE_FAILED = "storage_failed"
NOT_READY = "export_not_ready"
EXPIRED = "export_expired"
SOURCE_UNAVAILABLE = "source_unavailable"

SAFE_MESSAGES = {
    TOO_MANY_ROWS: "The export exceeds the maximum number of rows. Narrow the filters and try again.",
    PERMISSION_DENIED: "You are not allowed to export this list.",
    INVALID_FILTERS: "The filters of this export are invalid.",
    INVALID_COLUMNS: "One or more requested columns are not exportable.",
    INVALID_FORMAT: "Unsupported export format.",
    FORMAT_UNAVAILABLE: "This export format is not available on this server.",
    TOO_MANY_EXPORTS: "Too many exports are already running. Wait for one to finish and try again.",
    EXPORT_FAILED: "The export failed. Please try again later.",
    TIMEOUT: "The export took too long and was stopped.",
    QUEUE_UNAVAILABLE: "The export could not be queued. Please try again later.",
    STORAGE_FAILED: "The export file could not be stored.",
    NOT_READY: "The export file is not ready.",
    EXPIRED: "The export file has expired.",
    SOURCE_UNAVAILABLE: "The exported list is no longer available.",
}


class ExportError(Exception):
    """Raised inside the export pipeline; only ``code`` ever reaches the API."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def message_for(code: str) -> str:
    return SAFE_MESSAGES.get(code, SAFE_MESSAGES[EXPORT_FAILED])
