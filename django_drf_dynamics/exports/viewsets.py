"""``ExportJobViewSet``: list / retrieve / cancel / download the caller's export jobs."""

from __future__ import annotations

import logging

from django.http import FileResponse
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from django_drf_dynamics.models import ExportJob

from . import conf
from .errors import EXPIRED, NOT_READY, message_for
from .runner import delete_job_file
from .serializers import ExportJobSerializer
from .writers import CONTENT_TYPES

logger = logging.getLogger(__name__)


def error_response(code: str, http_status: int) -> Response:
    return Response({"error_code": code, "detail": message_for(code)}, status=http_status)


class ExportJobViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet
):
    """
    Owner-scoped export jobs.

    ``DELETE`` cancels a pending/running job (200 + job JSON); on a finished job it removes the job and its file (204).
    """

    serializer_class = ExportJobSerializer
    filter_backends: list = []
    queryset = ExportJob.objects.all()

    def get_permissions(self):
        return [p() for p in conf.permission_classes()]

    def get_queryset(self):
        owner = conf.get_export_owner(self.request)
        if not owner:
            return ExportJob.objects.none()
        qs = ExportJob.objects.filter(owner_key=owner)
        params = self.request.query_params
        for field in ("status", "format", "source"):
            if params.get(field):
                qs = qs.filter(**{field: params[field]})
        return qs.order_by("-created_at")

    def destroy(self, request, *args, **kwargs):
        job = self.get_object()
        if job.is_active:
            ExportJob.objects.filter(pk=job.pk, status__in=ExportJob.ACTIVE_STATUSES).update(
                status=ExportJob.Status.CANCELLED, finished_at=timezone.now()
            )
            job.refresh_from_db()
            return Response(self.get_serializer(job).data)
        delete_job_file(job)
        job.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], url_path="download")
    def download(self, request, pk=None):
        job = self.get_object()
        if job.status != ExportJob.Status.SUCCESS or not job.storage_path:
            return error_response(NOT_READY, status.HTTP_409_CONFLICT)
        if job.is_expired:
            return error_response(EXPIRED, status.HTTP_410_GONE)
        try:
            fh = conf.get_storage().open(job.storage_path, "rb")
        except Exception:  # noqa: BLE001 - missing file: never leak the reason
            logger.warning("Export file missing for job %s", job.pk)
            return error_response(EXPIRED, status.HTTP_410_GONE)
        response = FileResponse(
            fh, as_attachment=True, filename=job.file_name, content_type=CONTENT_TYPES.get(job.format, "application/octet-stream")
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response
