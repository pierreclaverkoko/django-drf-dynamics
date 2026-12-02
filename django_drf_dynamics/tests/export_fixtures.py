"""Viewset used by the export tests (list of auth users)."""

from django.contrib.auth import get_user_model
from rest_framework import serializers, viewsets
from rest_framework.permissions import BasePermission, IsAuthenticated

from django_drf_dynamics.exports.mixins import ExportableDynamicListMixin
from django_drf_dynamics.lists import DynamicListMixin
from django_drf_dynamics.serializers import CompositeCellField, COMPOSITE_LAYOUT_MEDIA_TWO_LINE

User = get_user_model()


class StaffOnly(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_staff)


class PrivateMethodField(serializers.SerializerMethodField):
    exportable = False  # class attribute: survives DRF's field deepcopy


class UserRowSerializer(serializers.ModelSerializer):
    identity = CompositeCellField(
        layout=COMPOSITE_LAYOUT_MEDIA_TWO_LINE, primary_path="username", secondary_path="email"
    )
    note = serializers.SerializerMethodField(label="Note")
    secret_token = serializers.SerializerMethodField()
    internal = PrivateMethodField()

    class Meta:
        model = User
        fields = ("id", "identity", "first_name", "is_active", "note", "password", "secret_token", "internal")

    def get_note(self, obj):
        return obj.first_name

    def get_secret_token(self, obj):
        return "TOPSECRET"

    def get_internal(self, obj):
        return "internal"



class UserListViewSet(ExportableDynamicListMixin, DynamicListMixin, viewsets.ReadOnlyModelViewSet):
    queryset = User.objects.all().order_by("username")
    serializer_class = UserRowSerializer
    permission_classes = [IsAuthenticated]
    search_fields = ["username"]
    ordering_fields = ["username", "date_joined"]
    export_source = "tests.users"
    list_configurations = {
        "compact": {
            "fields": ["identity", "is_active", "note", "secret_token", "internal"],
            "per_page": 20,
            "enable_search": True,
            "search_fields": ["email"],
            "enable_sorting": True,
            "sorting_fields": ["username", "date_joined"],
        },
        "detailed": {"fields": ["identity", "first_name", "is_active", "note"], "per_page": 10},
    }
    default_list_configuration = "compact"
    audited: list = []

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("only_active") == "1":
            qs = qs.filter(is_active=True)
        return qs

    def on_export_requested(self, request, job):
        self.audited.append(str(job.pk))


class StaffUserListViewSet(UserListViewSet):
    permission_classes = [StaffOnly]


class PlainListViewSet(ExportableDynamicListMixin, viewsets.ViewSet):
    """Hand-built ``list`` payload (no queryset / serializer), like the merchant portal viewsets."""

    permission_classes = [IsAuthenticated]
    export_via_list_response = True
    export_source = "tests.plain"

    def list(self, request):
        from rest_framework.response import Response

        page = int(request.query_params.get("page", 1))
        size = 2
        rows = [{"id": i, "name": f"row-{i}", "api_key": "SECRET", "note": "=BAD()"} for i in range(1, 6)]
        if request.query_params.get("flat"):
            return Response(rows)
        return Response({"count": 5, "page": page, "results": rows[(page - 1) * size : page * size]})
