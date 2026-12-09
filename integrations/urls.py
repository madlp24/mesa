from django.urls import path

from . import views

app_name = "integrations"
urlpatterns = [
    path("catalogo", views.catalog, name="catalog"),
    path("cotizaciones/<str:folio>", views.quote, name="quote"),
]
