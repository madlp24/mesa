"""The API the WhatsApp bot talks to. Contract: ``docs/integracion-bot.md``.

Plain JSON views, like the chart endpoints in ``analytics``: three of them do
not justify a framework.
"""
import json

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from quotes.models import Quote, Source

from . import registration
from .auth import error, require_api_key
from .catalog import build_catalog, pesos


@require_api_key
@require_http_methods(["GET"])
def catalog(request: HttpRequest) -> HttpResponse:
    data = build_catalog(request.restaurant)
    etag = f'"{data["version"]}"'
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponse(status=304)
    else:
        response = JsonResponse(data, json_dumps_params={"ensure_ascii": False})
    response["ETag"] = etag
    return response


def _summary(request, folio, quote, *, created, declared, mesa, differences, notices,
             dry_run=False) -> dict:
    return {
        "folio": folio,
        "creada": created,
        "prueba": dry_run,
        "origen": "bot",
        "url": request.build_absolute_uri(reverse("quotes:quote_detail", args=[quote.pk]))
        if quote is not None else None,
        "total_declarado": pesos(declared),
        "total_mesa": pesos(mesa),
        "coincide": not differences,
        "diferencias": differences,
        "avisos": notices,
    }


@require_api_key
@require_http_methods(["GET", "PUT"])
def quote(request: HttpRequest, folio: str) -> HttpResponse:
    if request.method == "GET":
        found = (
            Quote.objects.select_related("bot")
            .filter(restaurant=request.restaurant, number=folio, source=Source.BOT)
            .first()
        )
        if found is None or not hasattr(found, "bot"):
            return error(404, "No hay una cotizacion del bot con ese folio.")
        record = found.bot
        return JsonResponse(
            _summary(request, folio, found, created=False, declared=record.declared_total,
                     mesa=record.mesa_total, differences=record.differences,
                     notices=record.notices)
        )

    try:
        payload = json.loads(request.body or b"")
    except (ValueError, UnicodeDecodeError):
        return error(422, "El cuerpo no es JSON valido.")
    try:
        planned = registration.plan(request.restaurant, folio, payload)
    except registration.Invalid as exc:
        return error(422, "La cotizacion no se puede leer.", errores=exc.errors)

    saved, created = None, False
    if not planned.dry_run:
        try:
            saved, created = registration.save(request.restaurant, planned, payload)
        except registration.Conflict:
            return error(409, "Ese folio es de una cotizacion hecha en Mesa.")
    return JsonResponse(
        _summary(request, folio, saved, created=created, declared=planned.declared_total,
                 mesa=planned.mesa_total, differences=planned.differences,
                 notices=planned.notices, dry_run=planned.dry_run),
        status=201 if created else 200,
    )
