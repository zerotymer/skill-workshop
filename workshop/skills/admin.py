from django.contrib import admin

from .models import PackageRevision, ReleaseEvent, Skill


@admin.register(Skill)
class SkillAdmin(admin.ModelAdmin):
    list_display = ["name", "workspace", "published_revision"]
    readonly_fields = ["published_revision"]

    def has_add_permission(self, request):
        return False  # create skills through services.create_skill so a draft exists


@admin.register(PackageRevision)
class PackageRevisionAdmin(admin.ModelAdmin):
    list_display = ["skill", "digest", "created_at"]

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ReleaseEvent)
class ReleaseEventAdmin(admin.ModelAdmin):
    list_display = ["skill", "action", "new_digest", "actor", "created_at"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
