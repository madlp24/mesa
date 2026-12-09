from django.urls import path

from . import views

app_name = "analytics"
urlpatterns = [
    path("dashboard/", views.dashboard, name="dashboard"),
    path("margin/", views.margin_analysis, name="margin_analysis"),
    path("days/", views.days_view, name="days"),
    path("meat/", views.meat_view, name="meat"),
    path("people/", views.people_view, name="people"),
    path("margin/menu/", views.menu_engineering_view, name="menu_engineering"),
    path("margin/menu/families/", views.menu_families, name="menu_families"),
    path("margin/alerts/", views.margin_alerts_view, name="margin_alerts"),
    path("workbook/", views.workbook_update, name="workbook_update"),
    path("pnl/", views.pnl_summary, name="pnl_summary"),
    path("comparisons/", views.comparisons, name="comparisons"),
    path(
        "api/revenue-over-time/",
        views.revenue_over_time,
        name="revenue_over_time",
    ),
    path(
        "api/top-products/",
        views.top_products,
        name="top_products",
    ),
    path(
        "api/revenue-by-category/",
        views.revenue_by_category_api,
        name="revenue_by_category",
    ),
    path(
        "export/productos-vendidos.xlsx",
        views.export_productos_vendidos,
        name="export_productos_vendidos",
    ),
    path(
        "export/analisis.xlsx",
        views.export_analysis,
        name="export_analysis",
    ),
]
