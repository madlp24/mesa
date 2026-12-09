from django.urls import path

from . import views

app_name = "integrations"
urlpatterns = [
    path("catalogo", views.catalog, name="catalog"),
    path("cotizaciones/<str:folio>", views.quote, name="quote"),
    path("folios/bloque", views.folio_block, name="folio_block"),
    path("folios/faltantes", views.missing_folios, name="missing_folios"),
]
