from django.contrib import admin

from .models import ApiKey, BotQuote


@admin.register(ApiKey)
class ApiKeyAdmin(admin.ModelAdmin):
    """Keys are issued by ``create_api_key``, which is the only place one is
    ever readable. Here they can be seen and revoked, not created."""

    list_display = ("name", "restaurant", "prefix", "created_at", "last_used_at", "revoked_at")
    list_filter = ("restaurant",)
    readonly_fields = ("restaurant", "prefix", "created_at", "last_used_at")
    fields = ("name", "restaurant", "prefix", "created_at", "last_used_at", "revoked_at")

    def has_add_permission(self, request):
        return False


@admin.register(BotQuote)
class BotQuoteAdmin(admin.ModelAdmin):
    list_display = ("quote", "kind", "client_ref", "declared_total", "mesa_total", "matches")
    list_filter = ("kind", "matches")
    search_fields = ("quote__number", "client_ref", "client_phone")
    list_select_related = ("quote",)
