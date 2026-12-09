"""What the bot quotes with: the packages, the extras and the house rules.

Prices are the quoting prices (``Package.price_per_guest``, ``MenuItem.price``),
tax inside. Costs and margins are never in here: the bot talks to clients, and
what it is never handed it cannot repeat.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from quotes.models import TAX_RATE, Course, MenuItem, Package, QuoteRules, Venue

DRINKS = (Course.ALCOHOL, Course.SOFT)


def pesos(value: Decimal | None) -> int | None:
    return None if value is None else int(value)


def _package(package: Package) -> dict:
    return {
        "codigo": package.code,
        "tipo": "evento" if package.venue == Venue.IN_HOUSE else "asado",
        "nombre": package.name,
        "precio_por_persona": pesos(package.price_per_guest),
        "incluye": package.description,
        "minimo_personas": package.minimum_guests,
        "descuento_nino": pesos(package.child_discount),
    }


def _item(item: MenuItem) -> dict:
    data = {
        "codigo": item.code,
        "nombre": item.name,
        # Named but not priced: the bot may mention it, never quote it.
        "precio": None if item.on_request else pesos(item.price),
        "solo_a_pedido": item.on_request,
    }
    if item.course in DRINKS:
        data["con_alcohol"] = item.course == Course.ALCOHOL
    else:
        data["precio_editable"] = item.open_price
    return data


def build_catalog(restaurant) -> dict:
    items = list(
        MenuItem.objects.filter(restaurant=restaurant, is_active=True)
        .exclude(code="")
        .order_by("course", "name")
    )
    rules = QuoteRules.objects.filter(restaurant=restaurant).first()
    minimum = rules.event_minimum_per_guest if rules else None

    catalog = {
        "restaurante": restaurant.name,
        "moneda": "COP",
        "impuesto": {
            "nombre": "Impoconsumo",
            "tasa": float(TAX_RATE),
            "incluido_en_precios": True,
        },
        "propina": {"se_cobra": False, "texto": "voluntaria"},
        "forma_pago": rules.payment_terms if rules else "",
        "eventos": {"minimo_por_persona": pesos(minimum)},
        "paquetes": [
            _package(p)
            for p in Package.objects.filter(restaurant=restaurant, is_active=True)
        ],
        "servicios": [_item(i) for i in items if i.course == Course.SERVICE],
        "barra": [_item(i) for i in items if i.course in DRINKS],
        "adicionales": [
            _item(i) for i in items if i.course not in (*DRINKS, Course.SERVICE)
        ],
    }
    # The version is the content: it moves when a price does and only then,
    # so the bot can tell "nothing changed" from "read it again".
    body = json.dumps(catalog, sort_keys=True, ensure_ascii=False)
    return {"version": hashlib.sha256(body.encode()).hexdigest()[:12], **catalog}
