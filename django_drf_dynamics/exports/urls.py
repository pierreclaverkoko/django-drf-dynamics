"""
URL helper. Mount it where the API is mounted, e.g.::

    path("exports/", include(("django_drf_dynamics.exports.urls", "exports")))

and set ``DRF_DYNAMICS_EXPORT_DOWNLOAD_URL_NAME`` to the reversible name of ``exportjob-download``
(or ``DRF_DYNAMICS_EXPORT_BASE_URL`` to the mount path).
"""

from __future__ import annotations

from rest_framework.routers import SimpleRouter

from .viewsets import ExportJobViewSet

router = SimpleRouter()
router.register("", ExportJobViewSet, basename="exportjob")

urlpatterns = router.urls
