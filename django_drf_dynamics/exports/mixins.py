"""``ExportableDynamicListMixin``: adds ``POST <list>/export/`` to a dynamic list viewset."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, Iterator

from django.http import Http404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from django_drf_dynamics.models import ExportJob

from . import conf
from .columns import Column, is_denied, normalize_requested, resolve_columns
from .dispatch import dispatch
from .errors import (
    INVALID_COLUMNS,
    INVALID_FORMAT,
    TOO_MANY_EXPORTS,
    ExportError,
    message_for,
)
from .runner import build_queryset, extract_filters, list_action_name, list_serializer, view_path_of
from .serializers import ExportJobSerializer, ExportRequestSerializer
from .writers import get_writer_class

logger = logging.getLogger(__name__)


class ExportableDynamicListMixin:
    """
    Full-filtered-list export for any dynamic list viewset.

    Add it **before** the other list mixins::

        class DepositViewSet(ExportableDynamicListMixin, DynamicListMixin, ..., viewsets.ModelViewSet): ...

    ``POST <list>/export/`` (body ``{"format": "csv|xlsx|pdf", "columns": [...]}``, same query string as the list GET;
    pagination params are ignored) creates an :class:`~django_drf_dynamics.models.ExportJob` and answers ``202`` with
    the job JSON. The worker rebuilds this viewset as the ``list`` action, so ``get_queryset``, filter backends,
    permissions, ``list_configurations`` columns and the list serializer (composite cells, enums, choices) are reused.

    Class attributes:
        export_enabled: set ``False`` to opt out (the route then answers 404).
        export_formats: allowed formats for this viewset.
        export_source: stable label of the list (default: model ``app_label.model``).
        export_exclude_fields: serializer field names never exported (in addition to the deny-list and to
            ``exportable = False`` on a serializer field).
        export_labels: ``{field: label}`` header overrides.
        export_via_list_response: for viewsets without queryset/serializer (hand-built ``list`` payloads): the worker
            calls ``list`` page by page (``page`` / ``page_size`` params) and exports the rows; ``export_columns``
            optionally fixes the columns.
        export_list_action: action the export impersonates (permissions / serializer / queryset hooks that look at
            ``self.action``); default ``dynamic_list`` for ``DynamicListMixin`` viewsets, otherwise ``list``.
    """

    export_enabled: bool = True
    export_formats: tuple[str, ...] | None = None
    export_source: str | None = None
    export_exclude_fields: tuple[str, ...] = ()
    export_labels: dict[str, str] = {}
    export_via_list_response: bool = False  # plain viewsets: export what ``list`` returns (list / {"count","results"})
    export_columns: tuple = ()  # list-response mode: keys or (key, label) pairs; default = keys of the first row
    export_list_action: str | None = None  # default: ``dynamic_list`` (DynamicListMixin) else ``list``

    # --- list-action emulation -------------------------------------------------------------------------------
    @contextmanager
    def _acting_as_list(self) -> Iterator[None]:
        original = getattr(self, "action", None)
        self.action = list_action_name(self)
        try:
            yield
        finally:
            self.action = original

    def initial(self, request: Any, *args: Any, **kwargs: Any) -> None:
        """Permissions of ``export`` are the permissions of the list action."""
        if getattr(self, "action", None) == "export":
            with self._acting_as_list():
                super().initial(request, *args, **kwargs)  # type: ignore[misc]
        else:
            super().initial(request, *args, **kwargs)  # type: ignore[misc]

    # --- hooks -----------------------------------------------------------------------------------------------
    def get_export_owner(self, request: Any) -> str:
        """Owner key of the export (default: ``DRF_DYNAMICS_EXPORT_OWNER_RESOLVER`` or the user pk)."""
        return conf.get_export_owner(request)

    def get_export_source(self) -> str:
        if self.export_source:
            return self.export_source
        model = getattr(getattr(self, "queryset", None), "model", None)
        return model._meta.label_lower if model is not None else self.__class__.__name__

    def on_export_requested(self, request: Any, job: ExportJob) -> None:
        """Called once the job exists (before it runs). Override to audit the request."""

    # --- action ----------------------------------------------------------------------------------------------
    @staticmethod
    def _error(code: str, http_status: int) -> Response:
        return Response({"error_code": code, "detail": message_for(code)}, status=http_status)

    def _validated_columns(self, requested: Any, config_name: str) -> list[Column]:
        """Validate the requested columns and the filters (fail fast); the queryset stays lazy."""
        if self.export_via_list_response:
            columns = [
                Column(key=k, label=lbl or k.replace("_", " ").title())
                for k, lbl in normalize_requested(requested)
                if not is_denied(k) and k not in self.export_exclude_fields
            ]
            if requested and not columns:
                raise ExportError(INVALID_COLUMNS)
            return columns
        try:
            columns = resolve_columns(self, list_serializer(self), config_name, requested)
        except ValidationError:
            raise ExportError(INVALID_COLUMNS)
        build_queryset(self, config_name)
        return columns

    @action(detail=False, methods=["post"], url_path="export")
    def export(self, request: Any) -> Response:
        if not self.export_enabled:
            raise Http404
        request_serializer = ExportRequestSerializer(data=request.data)
        if not request_serializer.is_valid():
            if "format" in request_serializer.errors:
                return self._error(INVALID_FORMAT, status.HTTP_400_BAD_REQUEST)
            return self._error(INVALID_COLUMNS, status.HTTP_400_BAD_REQUEST)
        fmt = request_serializer.validated_data["format"]
        if fmt not in (self.export_formats or conf.default_formats()):
            return self._error(INVALID_FORMAT, status.HTTP_400_BAD_REQUEST)

        owner = self.get_export_owner(request)
        if not owner:
            return self._error("permission_denied", status.HTTP_403_FORBIDDEN)

        try:
            get_writer_class(fmt)
            config_name = request.query_params.get("config") or ""
            with self._acting_as_list():
                columns = self._validated_columns(request_serializer.validated_data.get("columns"), config_name)
        except ExportError as exc:
            return self._error(exc.code, status.HTTP_400_BAD_REQUEST)

        window = timezone.now() - timedelta(minutes=conf.stale_minutes())
        active = ExportJob.objects.filter(owner_key=owner, status__in=ExportJob.ACTIVE_STATUSES, created_at__gte=window)
        if active.count() >= conf.max_concurrent_per_owner():
            response = self._error(TOO_MANY_EXPORTS, status.HTTP_429_TOO_MANY_REQUESTS)
            response["Retry-After"] = "30"
            return response

        path = request.path
        if path.endswith("export/"):
            path = path[: -len("export/")]
        job = ExportJob.objects.create(
            owner_key=owner,
            user_id=str(request.user.pk),
            format=fmt,
            source=self.get_export_source(),
            view_path=view_path_of(self),
            request_path=path,
            config_name=config_name,
            filters=extract_filters(request.query_params),
            columns=[{"key": c.key, "label": c.label} for c in columns],
            request_meta={k: request.META[k] for k in conf.forwarded_headers() if k in request.META},
            context=conf.capture_context(request),
        )
        self.on_export_requested(request, job)
        dispatch(job)
        job.refresh_from_db()
        return Response(ExportJobSerializer(job, context={"request": request}).data, status=status.HTTP_202_ACCEPTED)
