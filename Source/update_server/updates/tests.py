import hashlib
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .models import Release


class ReleaseTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = override_settings(MEDIA_ROOT=self.temp.name)
        self.settings.enable()

    def tearDown(self):
        self.settings.disable()
        self.temp.cleanup()

    def create_release(self, version, content):
        return Release.objects.create(
            product_key="feichuan-reader", platform="windows", channel="stable",
            version=version, published=True,
            installer=SimpleUploadedFile(f"飞船阅读-Setup-{version}.exe", content),
        )

    def test_check_download_hash_and_replacement(self):
        old = self.create_release("2026.2.7", b"old")
        old_name = old.installer.name
        new = self.create_release("2026.2.8", b"new installer")
        self.assertFalse(Release.objects.filter(pk=old.pk).exists())
        self.assertFalse((Path(self.temp.name) / old_name).exists())
        self.assertEqual(Release.objects.count(), 1)
        params = {"product_key": "feichuan-reader", "platform": "windows", "channel": "stable"}
        available = self.client.get("/api/v1/updates/check", {**params, "current_version": "2026.2.7"}).json()
        self.assertTrue(available["update_available"])
        self.assertEqual(available["sha256"], hashlib.sha256(b"new installer").hexdigest())
        self.assertTrue(available["download_url"].endswith(".exe"))
        download = self.client.get(f"/api/v1/updates/download/{new.pk}/{Path(new.installer.name).name}")
        self.assertEqual(b"".join(download.streaming_content), b"new installer")
        current = self.client.get("/api/v1/updates/check", {**params, "current_version": "2026.2.8"}).json()
        self.assertFalse(current["update_available"])
