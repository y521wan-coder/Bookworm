from pathlib import Path

from django.http import FileResponse, Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET
from packaging.version import InvalidVersion, Version

from .models import Release


@require_GET
def check(request):
    required = ("product_key", "platform", "channel", "current_version")
    if any(not request.GET.get(key) for key in required):
        return JsonResponse({"error": "Missing required query parameter"}, status=400)
    release = Release.objects.filter(
        product_key=request.GET["product_key"], platform=request.GET["platform"],
        channel=request.GET["channel"], published=True).first()
    if release is None:
        return JsonResponse({"update_available": False})
    try:
        newer = Version(release.version) > Version(request.GET["current_version"])
    except InvalidVersion:
        return JsonResponse({"error": "Invalid version"}, status=400)
    if not newer:
        return JsonResponse({"update_available": False})
    return JsonResponse({
        "update_available": True,
        "version": release.version,
        "download_url": request.build_absolute_uri(reverse(
            "download", args=[release.pk, Path(release.installer.name).name])),
        "sha256": release.sha256,
    })


@require_GET
def download(request, release_id, filename):
    release = Release.objects.filter(pk=release_id, published=True).first()
    if (release is None or filename != Path(release.installer.name).name
            or not release.installer.storage.exists(release.installer.name)):
        raise Http404
    return FileResponse(release.installer.open("rb"), as_attachment=True,
                        filename=Path(release.installer.name).name,
                        content_type="application/octet-stream")
