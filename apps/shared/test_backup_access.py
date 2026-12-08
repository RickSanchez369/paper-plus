"""Access-policy checks for the business backup UI on a Django test DB."""

from contextlib import closing
import io
import zipfile

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.shared.models import AuditLog


class BackupAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser(phone="09000000001")
        cls.staff = users.create_user(phone="09000000002", is_staff=True)
        cls.employee = users.create_user(phone="09000000003")
        cls.inactive_admin = users.create_superuser(phone="09000000004", is_active=False)

    def test_backup_is_not_available_to_signed_out_or_inactive_accounts(self):
        for account in (None, self.inactive_admin):
            with self.subTest(account=account):
                if account:
                    self.client.force_login(account)
                self.assertEqual(self.client.get(reverse("backup:index")).status_code, 302)
                self.assertEqual(self.client.post(reverse("backup:index")).status_code, 302)

    def test_backup_is_not_available_to_employees_or_staff_without_superuser_access(self):
        for account in (self.employee, self.staff):
            with self.subTest(account=account):
                self.client.force_login(account)
                menu = self.client.get(reverse("dashboard"))
                self.assertEqual(menu.status_code, 200)
                self.assertNotContains(menu, reverse("backup:index"))
                self.assertEqual(self.client.get(reverse("backup:index")).status_code, 403)
                self.assertEqual(self.client.post(reverse("backup:index")).status_code, 403)
        self.assertFalse(AuditLog.objects.filter(event_type=AuditLog.EventType.PREPARE_BACKUP_DOWNLOAD).exists())

    def test_admin_can_prepare_a_private_archive_and_activity_is_recorded(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("dashboard")), reverse("backup:index"))
        page = self.client.get(reverse("backup:index"))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Content-Disposition", page)
        self.assertFalse(AuditLog.objects.exists())

        with closing(self.client.post(reverse("backup:index"))) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/zip")
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn("private", response["Cache-Control"])
            content = b"".join(response.streaming_content)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("database.json", archive.namelist())
            self.assertIn("manifest.json", archive.namelist())
        event = AuditLog.objects.get(event_type=AuditLog.EventType.PREPARE_BACKUP_DOWNLOAD)
        self.assertEqual(event.actor, self.admin)
