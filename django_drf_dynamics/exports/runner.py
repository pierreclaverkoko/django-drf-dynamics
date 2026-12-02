"""Core export pipeline: rebuild the list view, stream rows through a writer, store the file."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from datetime import timedelta
from importlib import import_module
from collections.abc import Iterable, Iterator
from typing import Any
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.files import File
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied as DrfPermissionDenied
from rest_framework.exceptions import NotAuthenticated, ValidationError
from rest_framework.request import Request
from rest_framework.test import force_authenticate

from django_drf_dynamics.models import ExportJob

from . import conf
from .columns import Column, resolve_columns
from .errors import (
    EXPORT_FAILED,
    INVALID_COLUMNS,
    INVALID_FILTERS,
    PERMISSION_DENIED,
    SOURCE_UNAVAILABLE,
    STORAGE_FAILED,
    TIMEOUT,
    TOO_MANY_ROWS,
    ExportError,
)
from .values import to_cell
from .writers import CONTENT_TYPES, get_writer_class

logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def list_action_name(view_or_class: Any) -> str:
    """The action the list UI calls: ``dynamic_list`` for ``DynamicListMixin`` viewsets, else ``list``."""
    override = getattr(view_or_class, "export_list_action", None)
    if override:
        return str(override)
    return "dynamic_list" if hasattr(view_or_class, "dynamic_list") else "list"


def view_path_of(view: Any) -> str:
    cls = view.__class__
    return f"{cls.__module__}.{cls.__qualname__}"


def load_view_class(path: str) -> Any:
    module_path, _, name = path.rpartition(".")
    try:
        return getattr(import_module(module_path), name)
    except (ImportError, AttributeError, ValueError) as exc:
        raise ExportError(SOURCE_UNAVAILABLE) from exc


def extract_filters(query_params: Any) -> dict[str, Any]:
    """Query string -> ``{key: value | [values]}`` without pagination params."""
    filters: dict[str, Any] = {}
    for key in query_params.keys():
        if key in conf.IGNORED_QUERY_PARAMS:
            continue
        values = query_params.getlist(key)
        filters[key] = values[0] if len(values) == 1 else values
    return filters


def build_view(job: ExportJob, extra_params: dict[str, Any] | None = None) -> Any:
    """Recreate the viewset, authenticated as the job's user, with the captured context, acting as ``list``."""
    view_class = load_view_class(job.view_path)
    user = get_user_model().objects.filter(pk=job.user_id).first() if job.user_id else None
    if user is None or not getattr(user, "is_active", True):
        raise ExportError(PERMISSION_DENIED)

    path = job.request_path or "/"
    query = urlencode({**(job.filters or {}), **(extra_params or {})}, doseq=True)
    django_request = RequestFactory().get(path, data=None, QUERY_STRING=query)
    django_request.META["SERVER_NAME"] = "localhost"
    for key, value in (job.request_meta or {}).items():
        if key in conf.forwarded_headers():
            django_request.META[key] = value
    force_authenticate(django_request, user=user)
    view = view_class()
    view.action = list_action_name(view_class)
    view.action_map = {"get": view.action}
    view.args, view.kwargs = (), {}
    view.format_kwarg = None
    drf_request = Request(django_request)
    drf_request.user = user
    view.request = drf_request
    view.headers = {}
    conf.restore_context(drf_request, job.context or {})
    return view


def check_view_permissions(view: Any) -> None:
    """Re-run the list permissions (not throttling) for the rebuilt request."""
    try:
        view.check_permissions(view.request)
    except (DrfPermissionDenied, NotAuthenticated) as exc:
        raise ExportError(PERMISSION_DENIED) from exc


def list_serializer(view: Any) -> Any:
    return view.get_serializer_class()(context=view.get_serializer_context())


def build_queryset(view: Any, config_name: str | None = None) -> Any:
    """
    The rows the list shows, before pagination.

    For ``DynamicListMixin`` viewsets (ORM backend) this is the very pipeline of ``dynamic_list`` (filter backends +
    config search + config sorting); otherwise ``filter_queryset(get_queryset())``.
    """
    try:
        backend = view.get_list_backend() if hasattr(view, "get_list_backend") else None
        if backend is not None and hasattr(backend, "get_filtered_queryset") and getattr(view, "list_configurations", None):
            params = view.request.query_params
            config = view.get_list_configuration(config_name or None)
            return backend.get_filtered_queryset(
                view, view.request, config, search=params.get("search", ""), ordering=params.get("ordering", "")
            )
        return view.filter_queryset(view.get_queryset())
    except ValidationError as exc:
        raise ExportError(INVALID_FILTERS) from exc


def _file_name(job: ExportJob, ext: str) -> str:
    base = _SAFE_NAME_RE.sub("-", job.source or "export").strip("-.") or "export"
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    return f"{base}-{stamp}.{ext}"[:200]


def _is_cancelled(job_id: Any) -> bool:
    status = ExportJob.objects.filter(pk=job_id).values_list("status", flat=True).first()
    return status != ExportJob.Status.RUNNING


def fail_job(job_id: Any, code: str) -> None:
    ExportJob.objects.filter(pk=job_id, status__in=ExportJob.ACTIVE_STATUSES).update(
        status=ExportJob.Status.FAILED, error_code=code, finished_at=timezone.now()
    )


def _queryset_rows(view: Any, queryset: Any) -> Iterator[dict[str, Any]]:
    """Serialised rows of the queryset (serializer of the list action), chunk by chunk."""
    size = conf.chunk_size()
    serializer_class = view.get_serializer_class()
    context = view.get_serializer_context()
    chunk: list[Any] = []
    for obj in queryset.iterator(chunk_size=size):
        chunk.append(obj)
        if len(chunk) >= size:
            yield from serializer_class(chunk, many=True, context=context).data
            chunk = []
    if chunk:
        yield from serializer_class(chunk, many=True, context=context).data


def _first_page(job: ExportJob) -> tuple[Any, dict[str, Any]]:
    view = build_view(job, {"page": 1, "page_size": 100})
    check_view_permissions(view)
    response = view.list(view.request)
    if response.status_code != 200:
        raise ExportError(SOURCE_UNAVAILABLE if response.status_code == 404 else PERMISSION_DENIED)
    return view, response.data


def _list_response_rows(job: ExportJob, first: Any) -> Iterator[dict[str, Any]]:
    """Rows of a viewset whose ``list`` returns a plain list or ``{"count", "results"}`` (page / page_size params)."""
    data = first
    page, seen = 1, 0
    while True:
        if isinstance(data, list):
            yield from data
            return
        results = data.get("results") or []
        yield from results
        seen += len(results)
        if not results or seen >= int(data.get("count", seen)):
            return
        page += 1
        view = build_view(job, {"page": page, "page_size": 100})
        check_view_permissions(view)
        response = view.list(view.request)
        if response.status_code != 200:
            raise ExportError(EXPORT_FAILED)
        data = response.data


def _write_all(job: ExportJob, columns: list[Column], writer: Any, rows: Iterable[dict[str, Any]]) -> bool:
    """Write all rows; return False when the job was cancelled meanwhile."""
    size = conf.chunk_size()
    processed = 0
    for item in rows:
        writer.write_row([to_cell(item.get(c.key), numeric=c.numeric) for c in columns])
        processed += 1
        if processed % size == 0:
            ExportJob.objects.filter(pk=job.pk, status=ExportJob.Status.RUNNING).update(processed_rows=processed)
            if _is_cancelled(job.pk):
                return False
    ExportJob.objects.filter(pk=job.pk, status=ExportJob.Status.RUNNING).update(processed_rows=processed)
    return not _is_cancelled(job.pk)


def _columns_from_rows(view: Any, job: ExportJob, first_row: dict[str, Any] | None) -> list[Column]:
    """Columns of a list-response viewset: requested keys, else ``export_columns``, else the keys of the first row."""
    from .columns import is_denied  # noqa: PLC0415

    available = list(first_row.keys()) if first_row else []
    declared = getattr(view, "export_columns", None)
    labels = dict(getattr(view, "export_labels", None) or {})
    if declared:
        pairs = [(k, None) if isinstance(k, str) else (k[0], k[1]) for k in declared]
    else:
        pairs = [(k, None) for k in available]
    if job.columns:
        pairs = [(c["key"], c.get("label")) for c in job.columns]
        known = {k for k, _l in pairs}
        if first_row is not None and not known <= set(available):
            raise ExportError(INVALID_COLUMNS)
    excluded = set(getattr(view, "export_exclude_fields", None) or ())
    columns = [
        Column(key=k, label=str(label or labels.get(k) or k.replace("_", " ").title()))
        for k, label in pairs
        if k not in excluded and not is_denied(k)
    ]
    if not columns and first_row is not None:
        raise ExportError(INVALID_COLUMNS)
    return columns


def run_export(job_id: Any) -> None:
    """Execute a job end to end. Idempotent: only a ``pending`` job is claimed."""
    claimed = ExportJob.objects.filter(pk=job_id, status=ExportJob.Status.PENDING).update(
        status=ExportJob.Status.RUNNING, started_at=timezone.now()
    )
    if not claimed:
        return
    job = ExportJob.objects.get(pk=job_id)
    tmp_path = ""
    try:
        view = build_view(job)
        check_view_permissions(view)
        limit = min(conf.pdf_max_rows() if job.format == conf.FORMAT_PDF else conf.max_rows(), conf.max_rows())
        if getattr(view, "export_via_list_response", False):
            _, first = _first_page(job)
            total = len(first) if isinstance(first, list) else int(first.get("count", len(first.get("results") or [])))
            rows: Iterable[dict[str, Any]] = _list_response_rows(job, first)
            first_rows = first if isinstance(first, list) else (first.get("results") or [])
            columns = _columns_from_rows(view, job, first_rows[0] if first_rows else None)
        else:
            serializer = list_serializer(view)
            columns = resolve_columns(view, serializer, job.config_name, job.columns)
            queryset = build_queryset(view, job.config_name)
            total = queryset.count()
            rows = _queryset_rows(view, queryset)
        if total > limit:
            raise ExportError(TOO_MANY_ROWS)
        ExportJob.objects.filter(pk=job.pk).update(total_rows=total)
        writer_class = get_writer_class(job.format)
        fd, tmp_path = tempfile.mkstemp(prefix="drfdyn-export-", suffix=f".{writer_class.extension}")
        with os.fdopen(fd, "wb") as fh:
            writer = writer_class(fh, [c.label for c in columns], title=job.source)
            completed = _write_all(job, columns, writer, rows)
            if completed:
                writer.close()
        if not completed:
            logger.info("Export job %s cancelled", job.pk)
            return
        _store(job, tmp_path, writer_class.extension, total)
    except ExportError as exc:
        fail_job(job.pk, exc.code)
    except Exception:  # noqa: BLE001 - never leak the message; log server-side
        logger.exception("Export job %s failed", job.pk)
        fail_job(job.pk, EXPORT_FAILED)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _store(job: ExportJob, tmp_path: str, ext: str, total: int) -> None:
    storage = conf.get_storage()
    name = _file_name(job, ext)
    target = f"{conf.storage_path_prefix()}/{job.pk}/{job.pk.hex}.{ext}"
    try:
        with open(tmp_path, "rb") as fh:
            saved = storage.save(target, File(fh))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Export job %s storage failure", job.pk)
        raise ExportError(STORAGE_FAILED) from exc
    now = timezone.now()
    updated = ExportJob.objects.filter(pk=job.pk, status=ExportJob.Status.RUNNING).update(
        status=ExportJob.Status.SUCCESS,
        storage_path=saved,
        file_name=name,
        file_size=os.path.getsize(tmp_path),
        processed_rows=total,
        finished_at=now,
        expires_at=now + timedelta(hours=conf.retention_hours()),
    )
    if not updated:  # cancelled while storing
        storage.delete(saved)


def delete_job_file(job: ExportJob) -> None:
    if not job.storage_path:
        return
    try:
        conf.get_storage().delete(job.storage_path)
    except Exception:  # noqa: BLE001
        logger.warning("Could not delete export file for job %s", job.pk)


def cleanup_expired(now: Any = None) -> dict[str, int]:
    """Delete expired files/rows and fail stale active jobs. Returns counters."""
    now = now or timezone.now()
    expired = list(ExportJob.objects.filter(expires_at__lte=now))
    for job in expired:
        delete_job_file(job)
    deleted = len(expired)
    ExportJob.objects.filter(pk__in=[j.pk for j in expired]).delete()
    stale_before = now - timedelta(minutes=conf.stale_minutes())
    stale = ExportJob.objects.filter(status__in=ExportJob.ACTIVE_STATUSES, created_at__lt=stale_before).update(
        status=ExportJob.Status.FAILED, error_code=TIMEOUT, finished_at=now
    )
    # failed / cancelled jobs have no expiry: drop them after the retention window as well
    old = ExportJob.objects.filter(
        status__in=(ExportJob.Status.FAILED, ExportJob.Status.CANCELLED),
        finished_at__lt=now - timedelta(hours=conf.retention_hours()),
    )
    purged = old.count()
    old.delete()
    return {"expired": deleted, "stale": stale, "purged": purged}
