import hashlib
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.text import get_valid_filename
from packaging.version import InvalidVersion, Version


def release_path(instance, filename):
    return "releases/" + get_valid_filename(filename)


class Release(models.Model):
    product_key = models.CharField(max_length=100)
    platform = models.CharField(max_length=30, default="windows")
    channel = models.CharField(max_length=30, default="stable")
    version = models.CharField(max_length=50)
    installer = models.FileField(upload_to=release_path)
    sha256 = models.CharField(max_length=64, editable=False)
    published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["product_key", "platform", "channel", "version"],
            name="unique_release_version")]
        ordering = ["-created_at"]

    def clean(self):
        valid_names = {
            f"飞船阅读-Setup-{self.version}.exe",
            f"飞船工具箱-Setup-{self.version}.exe",
        }
        if Path(self.installer.name).name not in valid_names:
            raise ValidationError("安装包文件名必须为飞船工具箱-Setup-版本号.exe。")

    def save(self, *args, **kwargs):
        self.full_clean(exclude=["sha256"])
        try:
            new_version = Version(self.version)
        except InvalidVersion as exc:
            raise ValidationError("版本号无效。") from exc
        digest = hashlib.sha256()
        for chunk in self.installer.chunks():
            digest.update(chunk)
        self.sha256 = digest.hexdigest()
        old_files = []
        with transaction.atomic():
            if self.published:
                previous = Release.objects.filter(
                    product_key=self.product_key, platform=self.platform,
                    channel=self.channel).exclude(pk=self.pk)
                if any(Version(item.version) >= new_version for item in previous):
                    raise ValidationError("只能发布比当前版本更新的安装包。")
                old_files = [(item.installer.storage, item.installer.name) for item in previous]
                previous.delete()
            super().save(*args, **kwargs)
        for storage, name in old_files:
            storage.delete(name)

    def __str__(self):
        return f"{self.product_key} {self.version} ({self.platform}/{self.channel})"
