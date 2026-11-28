from django.contrib import admin
from django.urls import path
from updates.views import check, download

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/updates/check", check, name="check"),
    path("api/v1/updates/download/<int:release_id>/<str:filename>", download, name="download"),
]
