"""Tests for the list export feature (mixin, runner, writers, job API)."""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from django_drf_dynamics.exports import columns as columns_mod
from django_drf_dynamics.exports import errors
from django_drf_dynamics.exports.runner import cleanup_expired, run_export
from django_drf_dynamics.exports.values import neutralize_formula, to_cell, to_text
from django_drf_dynamics.models import ExportJob
from django_drf_dynamics.serializers.composite_cell import (
    AMOUNT_COMPOSITE_KIND,
    COMPOSITE_CELL_KIND,
    STACKED_CELL_KIND,
)
from django_drf_dynamics.tests.export_fixtures import UserListViewSet

User = get_user_model()


class ValueTests(TestCase):
    def test_formula_neutralised(self):
        for bad in ("=1+1", "+1+1", "-cmd", "@SUM(A1)", "\tx"):
            self.assertTrue(neutralize_formula(bad).startswith("'"))
        self.assertEqual(neutralize_formula("-12.50"), "-12.50")
        self.assertEqual(neutralize_formula("hello"), "hello")

    def test_cells(self):
        self.assertEqual(
            to_text({"kind": COMPOSITE_CELL_KIND, "layout": "media_two_line", "primary": "Acme", "secondary": "a@x.io"}),
            "Acme (a@x.io)",
        )
        self.assertEqual(to_text({"kind": STACKED_CELL_KIND, "top": "A", "bottom": "B"}), "A / B")
        self.assertEqual(to_text({"kind": AMOUNT_COMPOSITE_KIND, "amount": "10.00", "currency": "USD"}), "10.00 USD")
        self.assertEqual(to_text({"value": 1, "title": "Active", "css": "success"}), "Active")
        self.assertEqual(to_text([{"value": 1, "title": "A"}, {"value": 2, "title": "B"}]), "A, B")
        self.assertEqual(to_text(True), "Yes")
        self.assertEqual(to_text(None), "")

    def test_numeric_column(self):
        self.assertEqual(str(to_cell("12.50", numeric=True)), "12.50")
        self.assertEqual(to_cell("=1+1", numeric=True), "'=1+1")

    def test_deny_list(self):
        self.assertTrue(columns_mod.is_denied("api_key"))
        self.assertTrue(columns_mod.is_denied("secret_token"))
        self.assertTrue(columns_mod.is_denied("password"))
        self.assertFalse(columns_mod.is_denied("monkey"))
        self.assertFalse(columns_mod.is_denied("shipping"))


class ExportApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(username="alice", email="alice@x.io", first_name="=HYPERLINK(1)")
        User.objects.create(username="bob", email="bob@x.io", first_name="Bob")
        User.objects.create(username="carol", email="carol@x.io", first_name="Carol", is_active=False)
        self.other = User.objects.create(username="mallory", email="m@x.io")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        UserListViewSet.audited.clear()

    def post(self, query: str = "", **body):
        body.setdefault("format", "csv")
        return self.client.post(f"/users/export/{query}", body, format="json")

    def download(self, job_id):
        resp = self.client.get(f"/exports/{job_id}/download/")
        self.assertEqual(resp.status_code, 200)
        return b"".join(resp.streaming_content)

    def test_csv_matches_list_columns_and_ignores_pagination(self):
        resp = self.post("?page=2&page_size=1&ordering=username")
        self.assertEqual(resp.status_code, 202, resp.content)
        data = resp.json()
        self.assertEqual(data["status"], "success")  # sync fallback
        self.assertEqual(data["total_rows"], 4)
        self.assertEqual(data["progress"], 100)
        self.assertEqual(data["source"], "tests.users")
        self.assertTrue(data["download_url"].endswith(f"/exports/{data['id']}/download/"))
        self.assertEqual(len(UserListViewSet.audited), 1)
        raw = self.download(data["id"])
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        # list config "compact": identity, is_active, note; secret_token (deny-list) and internal (exportable=False) dropped
        self.assertEqual(rows[0], ["Identity", "Active", "Note"])
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[1][0], "alice (alice@x.io)")
        self.assertEqual(rows[1][1], "Yes")
        self.assertEqual(rows[1][2], "'=HYPERLINK(1)")  # formula injection neutralised
        self.assertNotIn(b"TOPSECRET", raw)

    def test_filters_and_ordering_from_query_string(self):
        data = self.post("?only_active=1&ordering=-username").json()
        self.assertEqual(data["total_rows"], 3)
        self.assertEqual(data["filters"], {"only_active": "1", "ordering": "-username"})
        rows = list(csv.reader(io.StringIO(self.download(data["id"]).decode("utf-8-sig"))))
        self.assertEqual(rows[1][0].split(" ")[0], "mallory")

    def test_export_matches_dynamic_list_rows(self):
        for query in ("", "?search=bob", "?only_active=1&ordering=-username"):
            listed = self.client.get(f"/users/dynamic_list/{query}{'&' if query else '?'}per_page=100").json()
            expected = [r["identity"]["primary"] for r in listed["data"]]
            data = self.post(query).json()
            rows = list(csv.reader(io.StringIO(self.download(data["id"]).decode("utf-8-sig"))))
            self.assertEqual([r[0].split(" ")[0] for r in rows[1:]], expected, query)
            self.assertEqual(data["total_rows"], listed["pagination"]["total_count"])

    def test_config_and_custom_columns_and_labels(self):
        data = self.post("?config=detailed", columns=[{"key": "first_name", "label": "Given name"}, "identity"]).json()
        rows = list(csv.reader(io.StringIO(self.download(data["id"]).decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Given name", "Identity"])

    def test_invalid_columns(self):
        for cols in (["password"], ["secret_token"], ["internal"], ["nope"], [123]):
            resp = self.post(columns=cols)
            self.assertEqual(resp.status_code, 400, cols)
            self.assertEqual(resp.json()["error_code"], errors.INVALID_COLUMNS)

    def test_view_level_exclusion(self):
        with mock.patch.object(UserListViewSet, "export_exclude_fields", ("note",)):
            data = self.post().json()
        rows = list(csv.reader(io.StringIO(self.download(data["id"]).decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Identity", "Active"])
        with mock.patch.object(UserListViewSet, "export_exclude_fields", ("note",)):
            self.assertEqual(self.post(columns=["note"]).status_code, 400)

    def test_invalid_format(self):
        resp = self.post(format="docx")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error_code"], errors.INVALID_FORMAT)

    def test_xlsx_and_pdf(self):
        import openpyxl

        x = self.post(format="xlsx").json()
        self.assertEqual(x["status"], "success")
        ws = openpyxl.load_workbook(io.BytesIO(self.download(x["id"]))).active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        self.assertEqual(values[0], ["Identity", "Active", "Note"])
        self.assertEqual(values[1][2], "'=HYPERLINK(1)")
        p = self.post(format="pdf").json()
        self.assertEqual(p["status"], "success")
        self.assertTrue(self.download(p["id"]).startswith(b"%PDF"))

    def test_format_unavailable(self):
        with mock.patch("django_drf_dynamics.exports.writers.PdfWriter.available", return_value=False):
            resp = self.post(format="pdf")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error_code"], errors.FORMAT_UNAVAILABLE)

    @override_settings(DRF_DYNAMICS_EXPORT_MAX_ROWS=2)
    def test_too_many_rows(self):
        data = self.post().json()
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["error_code"], errors.TOO_MANY_ROWS)
        self.assertIsNone(data["download_url"])
        self.assertEqual(self.client.get(f"/exports/{data['id']}/download/").status_code, 409)

    def test_internal_error_is_not_leaked(self):
        with mock.patch(
            "django_drf_dynamics.exports.runner.build_queryset", side_effect=RuntimeError("db password=hunter2")
        ):
            data = self.post().json()
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["error_code"], errors.EXPORT_FAILED)
        self.assertNotIn("hunter2", str(data))

    def test_owner_scoping(self):
        job = self.post().json()
        intruder = APIClient()
        intruder.force_authenticate(self.other)
        self.assertEqual(intruder.get(f"/exports/{job['id']}/").status_code, 404)
        self.assertEqual(intruder.get(f"/exports/{job['id']}/download/").status_code, 404)
        self.assertEqual(intruder.delete(f"/exports/{job['id']}/").status_code, 404)
        self.assertEqual(intruder.get("/exports/").json()["results"], [])
        mine = self.client.get("/exports/").json()["results"]
        self.assertEqual([j["id"] for j in mine], [job["id"]])
        self.assertEqual(self.client.get(f"/exports/{job['id']}/").json()["id"], job["id"])

    def test_anonymous_rejected(self):
        self.assertIn(APIClient().get("/exports/").status_code, (401, 403))
        self.assertIn(APIClient().post("/users/export/", {"format": "csv"}, format="json").status_code, (401, 403))

    def test_permissions_are_list_permissions(self):
        resp = self.client.post("/staff-users/export/", {"format": "csv"}, format="json")
        self.assertEqual(resp.status_code, 403)
        self.owner.is_staff = True
        self.owner.save()
        resp = self.client.post("/staff-users/export/", {"format": "csv"}, format="json")
        self.assertEqual(resp.status_code, 202)
        # permission lost before the worker runs -> job fails safely
        job = ExportJob.objects.create(
            owner_key=str(self.owner.pk),
            user_id=str(self.owner.pk),
            format="csv",
            source="x",
            view_path="django_drf_dynamics.tests.export_fixtures.StaffUserListViewSet",
            request_path="/staff-users/",
        )
        User.objects.filter(pk=self.owner.pk).update(is_staff=False)
        run_export(job.pk)
        job.refresh_from_db()
        self.assertEqual((job.status, job.error_code), ("failed", errors.PERMISSION_DENIED))

    @override_settings(DRF_DYNAMICS_EXPORT_MAX_CONCURRENT_PER_OWNER=2)
    def test_concurrent_cap(self):
        for _ in range(2):
            ExportJob.objects.create(
                owner_key=str(self.owner.pk), user_id=str(self.owner.pk), format="csv", status="running", view_path="x"
            )
        resp = self.post()
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["error_code"], errors.TOO_MANY_EXPORTS)

    def test_cancel_active_and_delete_finished(self):
        job = ExportJob.objects.create(
            owner_key=str(self.owner.pk), user_id=str(self.owner.pk), format="csv", status="running", view_path="x"
        )
        resp = self.client.delete(f"/exports/{job.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "cancelled")
        done = self.post().json()
        self.assertEqual(self.client.delete(f"/exports/{done['id']}/").status_code, 204)
        self.assertFalse(ExportJob.objects.filter(pk=done["id"]).exists())

    def test_cooperative_cancel_stops_run(self):
        job = ExportJob.objects.create(
            owner_key=str(self.owner.pk),
            user_id=str(self.owner.pk),
            format="csv",
            source="x",
            view_path="django_drf_dynamics.tests.export_fixtures.UserListViewSet",
            request_path="/users/",
        )
        with override_settings(DRF_DYNAMICS_EXPORT_CHUNK_SIZE=1):
            with mock.patch("django_drf_dynamics.exports.runner._is_cancelled", return_value=True):
                run_export(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "running")  # untouched by the runner: DELETE owns the transition
        self.assertEqual(job.storage_path, "")

    def test_expired_download_and_cleanup(self):
        data = self.post().json()
        job = ExportJob.objects.get(pk=data["id"])
        path = job.storage_path
        from django_drf_dynamics.exports.conf import get_storage

        self.assertTrue(get_storage().exists(path))
        ExportJob.objects.filter(pk=job.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get(f"/exports/{job.pk}/download/").status_code, 410)
        self.assertIsNone(self.client.get(f"/exports/{job.pk}/").json()["download_url"])
        stale = ExportJob.objects.create(
            owner_key="o", format="csv", status="pending", view_path="x", created_at=timezone.now() - timedelta(days=1)
        )
        result = cleanup_expired()
        self.assertEqual(result["expired"], 1)
        self.assertEqual(result["stale"], 1)
        self.assertFalse(get_storage().exists(path))
        stale.refresh_from_db()
        self.assertEqual(stale.error_code, errors.TIMEOUT)

    def test_opt_out(self):
        with mock.patch.object(UserListViewSet, "export_enabled", False):
            self.assertEqual(self.post().status_code, 404)

    @override_settings(DRF_DYNAMICS_EXPORT_ASYNC=True, CELERY_BROKER_URL="memory://")
    def test_async_enqueues_task(self):
        with mock.patch("django_drf_dynamics.tasks.run_export_job.apply_async") as apply_async:
            with self.captureOnCommitCallbacks(execute=True):
                data = self.post().json()
        apply_async.assert_called_once_with(args=[data["id"]])
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["progress"], 0)

    @override_settings(DRF_DYNAMICS_EXPORT_ASYNC=True, CELERY_BROKER_URL="memory://")
    def test_async_broker_down_fails_safely(self):
        with mock.patch("django_drf_dynamics.tasks.run_export_job.apply_async", side_effect=OSError("boom")):
            with self.captureOnCommitCallbacks(execute=True):
                data = self.post().json()
        job = ExportJob.objects.get(pk=data["id"])
        self.assertEqual((job.status, job.error_code), ("failed", errors.QUEUE_UNAVAILABLE))

    def test_run_is_idempotent(self):
        data = self.post().json()
        before = ExportJob.objects.get(pk=data["id"]).storage_path
        run_export(data["id"])
        self.assertEqual(ExportJob.objects.get(pk=data["id"]).storage_path, before)


class PlainViewsetExportTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="u"))

    def _rows(self, query=""):
        data = self.client.post(f"/plain/export/{query}", {"format": "csv"}, format="json").json()
        self.assertEqual(data["status"], "success", data)
        raw = b"".join(self.client.get(f"/exports/{data['id']}/download/").streaming_content)
        return data, list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))

    def test_paginated_list_response_is_walked_and_sanitised(self):
        data, rows = self._rows()
        self.assertEqual(data["total_rows"], 5)
        self.assertEqual(rows[0], ["Id", "Name", "Note"])  # api_key denied
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[1][2], "'=BAD()")

    def test_flat_list_response(self):
        data, rows = self._rows("?flat=1")
        self.assertEqual(len(rows), 6)

    def test_requested_columns(self):
        data = self.client.post(
            "/plain/export/", {"format": "csv", "columns": [{"key": "name", "label": "Nom"}]}, format="json"
        ).json()
        raw = b"".join(self.client.get(f"/exports/{data['id']}/download/").streaming_content)
        self.assertTrue(raw.decode("utf-8-sig").startswith("Nom\r\nrow-1"))
        bad = self.client.post("/plain/export/", {"format": "csv", "columns": ["api_key"]}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_export_enabled_meta(self):
        listed = APIClient()
        listed.force_authenticate(User.objects.get(username="u"))
        self.assertTrue(listed.get("/users/dynamic_list/").json()["meta"]["export_enabled"])

    def test_empty_plain_list_gives_empty_file(self):
        with mock.patch.object(
            __import__("django_drf_dynamics.tests.export_fixtures", fromlist=["x"]).PlainListViewSet,
            "list",
            lambda self, request: __import__("rest_framework.response", fromlist=["Response"]).Response([]),
        ):
            data = self.client.post("/plain/export/", {"format": "csv"}, format="json").json()
        self.assertEqual((data["status"], data["total_rows"]), ("success", 0))
