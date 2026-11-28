"""Publish a locally staged installer after comparing it to the build hash."""

import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "project.settings")
import django
django.setup()

from django.core.files import File
from updates.models import Release

source = Path(sys.argv[1])
version = sys.argv[2]
expected = sys.argv[3].lower()
digest = hashlib.sha256()
with source.open("rb") as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
actual = digest.hexdigest()
if actual != expected or source.suffix.lower() != ".exe":
    raise SystemExit("Installer hash or extension mismatch")
release = Release(product_key="feichuan-reader", platform="windows",
                  channel="stable", version=version, published=True)
with source.open("rb") as stream:
    release.installer.save(source.name, File(stream), save=False)
    release.save()
if release.sha256 != expected:
    raise SystemExit("Stored installer hash mismatch")
print(f"published {release.version} sha256={release.sha256} id={release.pk}")
