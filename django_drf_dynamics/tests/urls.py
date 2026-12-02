from django.urls import include, path
from rest_framework.routers import SimpleRouter

from .export_fixtures import PlainListViewSet, StaffUserListViewSet, UserListViewSet

router = SimpleRouter()
router.register("users", UserListViewSet, basename="users")
router.register("plain", PlainListViewSet, basename="plain")
router.register("staff-users", StaffUserListViewSet, basename="staff-users")

urlpatterns = [
    path("exports/", include("django_drf_dynamics.exports.urls")),
    path("", include(router.urls)),
]
