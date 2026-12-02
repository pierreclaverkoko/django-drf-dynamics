"""Celery tasks (autodiscovered). Optional: importing this module without Celery installed is harmless."""

from __future__ import annotations

try:
    from celery import shared_task
except ImportError:  # pragma: no cover - Celery is optional
    shared_task = None  # type: ignore[assignment]

if shared_task is not None:

    @shared_task(name="drf_dynamics.run_export_job", ignore_result=True, acks_late=True)
    def run_export_job(job_id: str) -> None:
        """Run one export job (see ``django_drf_dynamics.exports.runner.run_export``)."""
        from django_drf_dynamics.exports.runner import run_export

        run_export(job_id)

    @shared_task(name="drf_dynamics.cleanup_exports", ignore_result=True)
    def cleanup_exports() -> dict:
        """Delete expired export files/jobs and fail stale ones (schedule it with Celery beat)."""
        from django_drf_dynamics.exports.runner import cleanup_expired

        return cleanup_expired()
