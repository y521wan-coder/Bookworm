from django.contrib import admin
from .models import Release

@admin.register(Release)
class ReleaseAdmin(admin.ModelAdmin):
    list_display = ("product_key", "version", "platform", "channel", "published", "created_at")
    list_filter = ("platform", "channel", "published")
    readonly_fields = ("sha256", "created_at")
