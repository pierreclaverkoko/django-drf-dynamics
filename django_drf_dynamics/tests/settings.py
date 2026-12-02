"""Minimal settings to run the library test-suite: ``python -m django test django_drf_dynamics --settings=django_drf_dynamics.tests.settings``."""

import tempfile

SECRET_KEY = "tests"
DEBUG = False
USE_TZ = True
ROOT_URLCONF = "django_drf_dynamics.tests.urls"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "django_filters",
    "django_drf_dynamics",
]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
MEDIA_ROOT = tempfile.mkdtemp(prefix="drfdyn-media-")
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 2,
    "DEFAULT_FILTER_BACKENDS": ["rest_framework.filters.SearchFilter", "rest_framework.filters.OrderingFilter"],
}
DRF_DYNAMICS_EXPORT_ASYNC = False
DRF_DYNAMICS_EXPORT_DOWNLOAD_URL_NAME = "exportjob-download"
