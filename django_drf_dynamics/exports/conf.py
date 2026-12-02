"""Settings accessors for the export feature (all ``DRF_DYNAMICS_EXPORT_*``)."""

from __future__ import annotations

from typing import Any, Callable

from django.conf import settings
from django.utils.module_loading import import_string

FORMAT_CSV = "csv"
FORMAT_XLSX = "xlsx"
FORMAT_PDF = "pdf"
ALL_FORMATS = (FORMAT_CSV, FORMAT_XLSX, FORMAT_PDF)

DEFAULT_DENY_FIELDS = (
    "password",
    "passwd",
    "secret",
    "client_secret",
    "webhook_secret",
    "secret_key",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "authorization",
    "credentials",
    "cvv",
    "pin",
    "otp",
    "hmac",
)

# Query parameters that only drive pagination and must never be stored as export filters.
IGNORED_QUERY_PARAMS = frozenset({"page", "page_size", "per_page", "limit", "offset", "cursor", "format"})


def _get(name: str, default: Any) -> Any:
    return getattr(settings, f"DRF_DYNAMICS_EXPORT_{name}", default)


def export_async() -> bool:
    """Whether jobs are handed to Celery (still falls back to sync when Celery is not configured)."""
    return bool(_get("ASYNC", True))


def max_rows() -> int:
    return int(_get("MAX_ROWS", 100_000))


def pdf_max_rows() -> int:
    return int(_get("PDF_MAX_ROWS", 5_000))


def chunk_size() -> int:
    return max(1, int(_get("CHUNK_SIZE", 500)))


def retention_hours() -> int:
    return int(_get("RETENTION_HOURS", 24))


def stale_minutes() -> int:
    """Pending/running jobs older than this are failed by the cleanup task (``timeout``)."""
    return int(_get("STALE_MINUTES", 120))


def max_concurrent_per_owner() -> int:
    return int(_get("MAX_CONCURRENT_PER_OWNER", 3))


def storage_path_prefix() -> str:
    return str(_get("PATH", "exports/private")).strip("/")


def celery_queue() -> str | None:
    return _get("QUEUE", None)


def deny_fields() -> tuple[str, ...]:
    return tuple(str(x).lower() for x in _get("DENY_FIELDS", DEFAULT_DENY_FIELDS))


def forwarded_headers() -> tuple[str, ...]:
    """``request.META`` keys copied to the job and replayed in the worker."""
    return tuple(_get("FORWARD_HEADERS", ("HTTP_ACCEPT_LANGUAGE",)))


def default_formats() -> tuple[str, ...]:
    return tuple(_get("FORMATS", ALL_FORMATS))


def _load(name: str) -> Callable[..., Any] | None:
    value = _get(name, None)
    if not value:
        return None
    return import_string(value) if isinstance(value, str) else value


def get_storage() -> Any:
    """Return the export storage (setting ``DRF_DYNAMICS_EXPORT_STORAGE`` or Django's default storage)."""
    value = _get("STORAGE", None)
    if not value:
        from django.core.files.storage import default_storage

        return default_storage
    obj = import_string(value) if isinstance(value, str) else value
    return obj() if isinstance(obj, type) else (obj() if callable(obj) and not hasattr(obj, "save") else obj)


def get_export_owner(request: Any) -> str:
    """Owner key of the request (hook: ``DRF_DYNAMICS_EXPORT_OWNER_RESOLVER``); defaults to the user pk."""
    resolver = _load("OWNER_RESOLVER")
    if resolver is not None:
        return str(resolver(request))
    user = getattr(request, "user", None)
    return str(user.pk) if user is not None and getattr(user, "is_authenticated", False) else ""


def capture_context(request: Any) -> dict[str, Any]:
    """JSON-serialisable request context replayed in the worker (hook ``..._CONTEXT_CAPTURE``)."""
    capture = _load("CONTEXT_CAPTURE")
    return dict(capture(request)) if capture else {}


def restore_context(request: Any, context: dict[str, Any]) -> None:
    """Re-apply captured context on the rebuilt request (hook ``..._CONTEXT_RESTORE``)."""
    restore = _load("CONTEXT_RESTORE")
    if restore:
        restore(request, context)


def permission_classes() -> list[Any]:
    value = _get("PERMISSION_CLASSES", None)
    if value is None:
        from rest_framework.permissions import IsAuthenticated

        return [IsAuthenticated]
    return [import_string(v) if isinstance(v, str) else v for v in value]
