from __future__ import annotations

from typing import Any

from django.conf import settings
from django.urls import NoReverseMatch, reverse
from rest_framework import serializers

from django_drf_dynamics.models import ExportJob

from . import conf


class ExportRequestSerializer(serializers.Serializer):
    """Body of ``POST <list>/export/``."""

    format = serializers.ChoiceField(choices=conf.ALL_FORMATS)
    columns = serializers.ListField(child=serializers.JSONField(), required=False, allow_empty=True, max_length=200)


def build_download_url(job_id: Any) -> str:
    name = getattr(settings, "DRF_DYNAMICS_EXPORT_DOWNLOAD_URL_NAME", None)
    if name:
        try:
            return reverse(name, kwargs={"pk": str(job_id)})
        except NoReverseMatch:
            pass
    base = getattr(settings, "DRF_DYNAMICS_EXPORT_BASE_URL", "/api/v1/exports/")
    return f"{base.rstrip('/')}/{job_id}/download/"


class ExportJobSerializer(serializers.ModelSerializer):
    progress = serializers.IntegerField(read_only=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = ExportJob
        fields = (
            "id",
            "status",
            "format",
            "source",
            "filters",
            "total_rows",
            "processed_rows",
            "progress",
            "file_name",
            "file_size",
            "download_url",
            "error_code",
            "created_at",
            "finished_at",
            "expires_at",
        )
        read_only_fields = fields

    def get_download_url(self, obj: ExportJob) -> str | None:
        if obj.status == ExportJob.Status.SUCCESS and not obj.is_expired:
            return build_download_url(obj.pk)
        return None
