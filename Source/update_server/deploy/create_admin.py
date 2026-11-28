"""One-time local administrator provisioning; no credentials in source or logs."""

import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "project.settings")
import django
django.setup()

from django.contrib.auth import get_user_model

User = get_user_model()
if not User.objects.filter(username="admin").exists():
    password = secrets.token_urlsafe(28)
    User.objects.create_superuser("admin", password=password)
    target = Path("/root/.feichuan-update-admin")
    target.write_text("username=admin\npassword=" + password + "\n", encoding="utf-8")
    target.chmod(0o600)
