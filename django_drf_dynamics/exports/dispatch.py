"""Run a job on Celery when configured, otherwise synchronously in the request (no threads)."""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.db import transaction

from django_drf_dynamics.models import ExportJob

from . import conf
from .errors import QUEUE_UNAVAILABLE
from .runner import fail_job, run_export

logger = logging.getLogger(__name__)


def celery_configured() -> bool:
    """True when Celery is importable and an app/broker is configured."""
    try:
        from celery import current_app
    except ImportError:
        return False
    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        return True
    return bool(getattr(settings, "CELERY_BROKER_URL", None)) or current_app.main not in (None, "default")


def use_async() -> bool:
    return conf.export_async() and celery_configured()


def dispatch(job: ExportJob) -> None:
    """Hand the job to Celery (after commit) or run it inline. Never raises."""
    if not use_async():
        run_export(job.pk)
        return
    from django_drf_dynamics.tasks import run_export_job

    def _send() -> None:
        try:
            options: dict[str, Any] = {}
            queue = conf.celery_queue()
            if queue:
                options["queue"] = queue
            run_export_job.apply_async(args=[str(job.pk)], **options)
        except Exception:  # noqa: BLE001 - broker down etc.
            logger.exception("Could not enqueue export job %s", job.pk)
            fail_job(job.pk, QUEUE_UNAVAILABLE)

    transaction.on_commit(_send)
