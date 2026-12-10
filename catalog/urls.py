from django.urls import path

from . import views

app_name = "catalog"
urlpatterns = [
    path("", views.product_list, name="product_list"),
    path("merge/", views.merge_products, name="merge_products"),
    path("duplicates/", views.duplicate_review, name="duplicates"),
    path("supplies/", views.supply_list, name="supplies"),
    path("supplies/sync/", views.supply_sync, name="supply_sync"),
    path("recipes/", views.soft_recipes, name="soft_recipes"),
    path("<int:pk>/recipe/", views.recipe_edit, name="recipe_edit"),
    path("duplicates/merge/", views.merge_pair, name="merge_pair"),
    path("alias/<int:alias_id>/", views.alias_action, name="alias_action"),
    path("<int:pk>/", views.product_detail, name="product_detail"),
    path(
        "<int:pk>/sales-series/",
        views.product_sales_series,
        name="product_sales_series",
    ),
]
