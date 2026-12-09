from django.contrib import admin

from .models import Package, QuoteRules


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
