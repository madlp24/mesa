from django.contrib import admin

from .models import FolioBlock, FolioCounter, Package, QuoteRules


@admin.register(Package)
class PackageAdmin(admin.ModelAdmin):
    list_display = (
        "name", "restaurant", "code", "price_per_guest", "minimum_guests",
        "child_discount", "is_active",
    )
    list_filter = ("restaurant", "is_active")
    search_fields = ("name", "code")


@admin.register(QuoteRules)
class QuoteRulesAdmin(admin.ModelAdmin):
    list_display = ("restaurant", "event_minimum_per_guest", "payment_terms")


@admin.register(FolioCounter)
class FolioCounterAdmin(admin.ModelAdmin):
    """Read only: the counter moves under a row lock, never by hand."""

    list_display = ("restaurant", "last", "started_after", "started_at")
    readonly_fields = ("restaurant", "last", "started_after", "started_at")

    def has_add_permission(self, request):
        return False


@admin.register(FolioBlock)
class FolioBlockAdmin(admin.ModelAdmin):
    list_display = ("__str__", "restaurant", "requested_by", "created_at")
    list_filter = ("restaurant",)
    readonly_fields = ("restaurant", "first", "last", "requested_by", "created_at")

    def has_add_permission(self, request):
        return False
