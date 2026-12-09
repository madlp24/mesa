"""Recording a quote the bot has already sent to a client.

The bot computes its own total -- it has to keep quoting when Mesa is down --
so what arrives here is a fact, not a request. Mesa works the same quote out
again from its own prices and keeps both figures: when they disagree the quote
is still recorded, flagged, because the client already holds the bot's number
and a rejected request would leave a real quote with no record at all.

Two steps, on purpose: ``plan`` reads and computes without writing, which is
all a dry run needs; ``save`` is the only part that touches the database.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from quotes import numbering
from quotes.models import (
    Course,
    MenuItem,
    Package,
    PricingMode,
    Quote,
    QuoteLine,
    QuoteRules,
    Source,
    Venue,
)

from .models import BotQuote

ZERO = Decimal(0)
FOLIO = re.compile(r"^CA-[A-Z0-9]{1,20}$")
KINDS = {"asado": BotQuote.Kind.GRILL, "evento": BotQuote.Kind.EVENT,
         "evento_restaurante": BotQuote.Kind.EVENT}

#: Words in a menu section that say which course it is, first match wins.
SECTIONS = [
    (("postre",), Course.DESSERTS),
    (("entrada", "picar"), Course.STARTERS),
    (("fuerte", "corte", "principal", "plato"), Course.MAINS),
    (("acompa", "guarnic", "ensalada"), Course.SIDES),
    (("sin alcohol", "gaseosa", "jugo", "agua"), Course.SOFT),
    (("coctel", "cóctel", "vino", "cerveza", "licor", "bar"), Course.ALCOHOL),
    (("bebida",), Course.SOFT),
]


class Invalid(Exception):
    """The request cannot be read as a quote. Carries an error per field."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("invalid quote")
        self.errors = errors


class Conflict(Exception):
    """The folio belongs to a quote somebody made in Mesa."""


@dataclass
class Line:
    name: str
    quantity: Decimal
    unit_price: Decimal
    course: str
    add_on: bool
    menu_item: MenuItem | None = None
    description: str = ""

    @property
    def total(self) -> Decimal:
        return self.quantity * self.unit_price


@dataclass
class Plan:
    """A quote worked out and not yet written."""

    folio: str
    kind: str
    quote: dict
    record: dict
    lines: list[Line] = field(default_factory=list)
    differences: list[dict] = field(default_factory=list)
    notices: list[dict] = field(default_factory=list)
    declared_total: Decimal = ZERO
    mesa_total: Decimal = ZERO
    dry_run: bool = False

    @property
    def matches(self) -> bool:
        return not self.differences


class _Reader:
    """Pulls typed values out of the request, collecting what is wrong."""

    def __init__(self, data: dict):
        self.data = data
        self.errors: dict[str, str] = {}

    def text(self, key: str, source: dict | None = None, limit: int = 200) -> str:
        value = (self.data if source is None else source).get(key)
        if value is None:
            return ""
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            self.errors[key] = "Debe ser texto."
            return ""
        return str(value).strip()[:limit]

    def number(self, key: str, *, required=False, minimum=0, maximum=10**9,
               default=None, source: dict | None = None, label: str | None = None):
        label = label or key
        value = (self.data if source is None else source).get(key)
        if value is None or value == "":
            if required:
                self.errors[label] = "Falta."
            return default
        # A bool is an int in Python, and ``true`` guests is not a headcount.
        if isinstance(value, bool):
            self.errors[label] = "Debe ser un numero."
            return default
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            self.errors[label] = "Debe ser un numero."
            return default
        # The ceiling is what the columns hold: past it the database would
        # answer with an error of its own instead of this one.
        if not number.is_finite() or not minimum <= number <= maximum:
            self.errors[label] = f"Debe ser un numero entre {minimum} y {maximum}."
            return default
        return number

    def whole(self, key: str, **kwargs) -> int | None:
        number = self.number(key, **kwargs)
        if number is None or isinstance(number, int):
            return number  # absent, or the caller's own default
        if number != number.to_integral_value():
            self.errors[kwargs.get("label") or key] = "Debe ser un numero entero."
            return None
        return int(number)

    def flag(self, key: str) -> bool:
        return self.data.get(key) is True

    def day(self, key: str) -> date | None:
        value = self.data.get(key)
        if not value:
            return None
        try:
            parsed = parse_date(str(value))
        except ValueError:
            parsed = None
        if parsed is None:
            self.errors[key] = "Fecha invalida; se espera AAAA-MM-DD."
        return parsed

    def moment(self, key: str):
        value = self.data.get(key)
        if not value:
            return None
        try:
            parsed = parse_datetime(str(value))
        except ValueError:
            parsed = None
        if parsed is None:
            self.errors[key] = "Fecha y hora invalidas; se espera ISO 8601."
            return None
        return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed

    def url(self, key: str) -> str:
        value = self.text(key, limit=500)
        if value and not value.startswith(("https://", "http://")):
            self.errors[key] = "Debe ser un enlace http(s)."
            return ""
        return value

    def rows(self, key: str) -> list[dict]:
        value = self.data.get(key) or []
        if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
            self.errors[key] = "Debe ser una lista de objetos."
            return []
        return value


def _difference(field_name: str, sent, mesa) -> dict:
    return {"campo": field_name, "enviado": _plain(sent), "mesa": _plain(mesa)}


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _course_for(section: str) -> str:
    lowered = section.lower()
    for words, course in SECTIONS:
        if any(word in lowered for word in words):
            return course
    return Course.OTHER


def _charges(reader: _Reader, restaurant, plan: Plan) -> Decimal:
    """Read the lines billed on top, and return what Mesa's prices make them."""
    by_code = {
        item.code: item
        for item in MenuItem.objects.filter(restaurant=restaurant).exclude(code="")
    }
    mesa_sum = ZERO
    for index, row in enumerate(reader.rows("lineas")):
        label = f"lineas[{index}]"
        code = reader.text("codigo", row)
        item = by_code.get(code) if code else None
        quantity = reader.number(
            "cantidad", source=row, default=Decimal(1), minimum=0, maximum=10**6,
            label=f"{label}.cantidad"
        )
        sent = reader.number(
            "precio_unitario", source=row, minimum=-10**9, label=f"{label}.precio_unitario"
        )
        name = reader.text("nombre", row) or (item.name if item else "")

        if item is None:
            # Not ours to price, so the bot's figure stands -- but it has to
            # say what the line is, or the quote would carry a blank charge.
            if not name or sent is None:
                reader.errors[label] = (
                    "Codigo desconocido: la linea necesita nombre y precio_unitario."
                )
                continue
            if code:
                plan.notices.append({"aviso": "codigo_desconocido", "codigo": code})
            price = mesa_price = sent
        elif item.on_request or item.open_price:
            # No list price to hold the bot to: quoted case by case.
            if sent is None and item.on_request:
                reader.errors[label] = "Producto a pedido: falta precio_unitario."
                continue
            price = mesa_price = item.price if sent is None else sent
        else:
            mesa_price = item.price
            price = mesa_price if sent is None else sent
            if price != mesa_price:
                plan.differences.append(
                    _difference(f"{label}.precio_unitario ({item.code})", price, mesa_price)
                )

        mesa_sum += quantity * mesa_price
        plan.lines.append(
            Line(
                name=name, quantity=quantity, unit_price=price, add_on=True,
                course=item.course if item else Course.SERVICE, menu_item=item,
                description=item.description if item else "",
            )
        )
    return mesa_sum


def _plan_grill(reader: _Reader, restaurant, plan: Plan, guests: int, children: int):
    code = reader.text("paquete")
    package = Package.objects.filter(restaurant=restaurant, code=code).first() if code else None
    sent_price = reader.number("precio_por_persona", minimum=0)
    special = reader.flag("precio_especial")

    if package is None:
        if sent_price is None:
            reader.errors["paquete"] = (
                "Paquete desconocido: sin el, hace falta precio_por_persona."
            )
            return
        plan.notices.append({"aviso": "paquete_desconocido", "paquete": code})
        price = mesa_price = sent_price
        minimum, discount = 1, ZERO
        plan.quote["concept"] = reader.text("concepto") or code
    else:
        price = package.price_per_guest if sent_price is None else sent_price
        mesa_price = package.price_per_guest
        if price != mesa_price:
            if special:
                # A price the team approved in the chat: it is the price.
                plan.notices.append(
                    {"aviso": "precio_especial", "precio_lista": _plain(mesa_price),
                     "precio_aplicado": _plain(price)}
                )
                mesa_price = price
            else:
                plan.differences.append(
                    _difference("precio_por_persona", price, mesa_price)
                )
        minimum, discount = package.minimum_guests, package.child_discount
        plan.quote["concept"] = reader.text("concepto") or package.name
        plan.record["package"] = package

    mesa_charged = max(guests, minimum)
    charged = reader.whole(
        "personas_cobradas", minimum=guests, maximum=10**5, default=mesa_charged
    )
    if charged is None:
        return
    if charged != mesa_charged:
        plan.differences.append(_difference("personas_cobradas", charged, mesa_charged))
    plan.record["guests_charged"] = charged

    if charged > guests:
        plan.lines.append(
            Line(name=f"Minimo de {charged} personas", quantity=Decimal(charged - guests),
                 unit_price=price, course=Course.SERVICE, add_on=True)
        )
    if children and discount:
        plan.lines.append(
            Line(name="Ninos", quantity=Decimal(children), unit_price=-discount,
                 course=Course.SERVICE, add_on=True)
        )

    plan.quote.update(venue=Venue.GRILL, price_per_guest=price)
    plan.mesa_total = mesa_charged * mesa_price - children * discount


def _plan_event(reader: _Reader, restaurant, plan: Plan, guests: int):
    price = reader.number("precio_por_persona", required=True, minimum=0)
    if price is None:
        return
    rules = QuoteRules.objects.filter(restaurant=restaurant).first()
    minimum = rules.event_minimum_per_guest if rules else None
    # A menu the team dictated, or a price it approved, is not held to the floor.
    approved = (
        reader.flag("precio_especial")
        or reader.flag("precio_aprobado_equipo")
        or bool(reader.data.get("menu_fijo"))
    )
    if minimum is not None and price < minimum and not approved:
        plan.differences.append(_difference("precio_por_persona (minimo)", price, minimum))

    by_name = {
        item.name.casefold(): item for item in MenuItem.objects.filter(restaurant=restaurant)
    }
    unlinked = []
    for index, row in enumerate(reader.rows("menu")):
        label = f"menu[{index}]"
        name = reader.text("nombre", row)
        if not name:
            reader.errors[label] = "Falta nombre."
            continue
        item = by_name.get(name.casefold())
        if item is None:
            unlinked.append(name)
        quantity = reader.number(
            "cantidad", source=row, default=Decimal(1), minimum=0, maximum=10**6,
            label=f"{label}.cantidad"
        )
        sent = reader.number(
            "precio_unitario", source=row, minimum=0, label=f"{label}.precio_unitario"
        )
        plan.lines.append(
            Line(
                name=name, quantity=quantity, add_on=False, menu_item=item,
                unit_price=sent if sent is not None else (item.price if item else ZERO),
                course=item.course if item else _course_for(reader.text("seccion", row)),
                description=item.description if item else "",
            )
        )
    if unlinked:
        # Their cost is unknown, so this quote will report no margin at all.
        plan.notices.append({"aviso": "platos_sin_enlazar", "platos": unlinked})

    plan.record["guests_charged"] = guests
    plan.quote.update(
        venue=Venue.IN_HOUSE, price_per_guest=price,
        concept=reader.text("concepto") or reader.text("ocasion") or "Evento",
    )
    plan.mesa_total = guests * price


def plan(restaurant, folio: str, data) -> Plan:
    """Work a request out into a quote, or raise :class:`Invalid`."""
    if not isinstance(data, dict):
        raise Invalid({"cuerpo": "Se espera un objeto JSON."})
    reader = _Reader(data)
    dry_run = reader.flag("prueba")
    if not FOLIO.match(folio):
        reader.errors["folio"] = "Formato invalido; se espera CA-<numero>."
    elif reason := numbering.bot_folio_error(restaurant, folio):
        reader.errors["folio"] = reason

    kind = KINDS.get(reader.text("tipo"))
    if kind is None:
        reader.errors["tipo"] = "Debe ser 'asado' o 'evento'."
    client = data.get("cliente") if isinstance(data.get("cliente"), dict) else {}
    guests = reader.whole("personas", required=True, minimum=1, maximum=10**5)
    children = reader.whole("ninos", minimum=0, maximum=10**5, default=0)
    declared = reader.number("total", required=True, minimum=0)
    if guests is not None and children is not None and children > guests:
        reader.errors["ninos"] = "No puede haber mas ninos que personas."
    if reader.errors:
        raise Invalid(reader.errors)

    result = Plan(
        folio=folio, kind=kind, dry_run=dry_run, declared_total=declared,
        quote={
            "client_name": reader.text("nombre", client),
            "event_date": reader.day("fecha_evento"),
            "guests": guests,
            "payment_terms": reader.text("forma_pago"),
            "notes": reader.text("notas", limit=2000) or reader.text("nota", limit=2000),
        },
        record={
            "kind": kind,
            # The bot's own name for it is the long one; both mean the same.
            "client_ref": reader.text("identificador_whatsapp", client, limit=80)
            or reader.text("identificador", client, limit=80),
            "client_phone": reader.text("telefono", client, limit=40),
            "place": reader.text("lugar"),
            "children": children,
            "pdf_url": reader.url("pdf_url"),
            "replaces": reader.text("reemplaza_a", limit=30),
            "catalog_version": reader.text("version_catalogo", limit=40),
            "sent_at": reader.moment("enviada_en"),
        },
    )

    if kind == BotQuote.Kind.GRILL:
        _plan_grill(reader, restaurant, result, guests, children)
    else:
        _plan_event(reader, restaurant, result, guests)
    charges = _charges(reader, restaurant, result)
    if reader.errors:
        raise Invalid(reader.errors)
    result.mesa_total += charges

    # What the lines as sent add up to. If that is not the total the client
    # was told, the bot's own arithmetic slipped, whatever Mesa's prices say.
    sent_sum = guests * result.quote["price_per_guest"] + sum(
        (line.total for line in result.lines if line.add_on), ZERO
    )
    if sent_sum != declared:
        result.differences.append(_difference("total (suma de lo enviado)", declared, sent_sum))
    elif result.mesa_total != declared:
        result.differences.append(_difference("total", declared, result.mesa_total))
    return result


@transaction.atomic
def save(restaurant, planned: Plan, payload: dict) -> tuple[Quote, bool]:
    """Write a planned quote. The same folio again updates it, never doubles it."""
    quote = (
        Quote.objects.select_for_update()
        .filter(restaurant=restaurant, number=planned.folio)
        .first()
    )
    if quote is not None and quote.source != Source.BOT:
        raise Conflict(planned.folio)
    created = quote is None
    if created:
        quote = Quote(restaurant=restaurant, number=planned.folio, source=Source.BOT)

    for name, value in planned.quote.items():
        setattr(quote, name, value)
    quote.pricing_mode = PricingMode.PER_GUEST
    quote.charges_tip = False  # the tip is the client's call, never in the total
    quote.days = 1
    quote.prices_are_net = False
    quote.save()

    quote.lines.all().delete()
    QuoteLine.objects.bulk_create(
        QuoteLine(
            quote=quote, menu_item=line.menu_item, course=line.course, name=line.name,
            description=line.description, quantity=line.quantity,
            unit_price=line.unit_price,
            # Unknown stays unknown: a made-up zero would read as a free dish
            # and hand the quote a margin it has not earned.
            unit_cost=line.menu_item.unit_cost if line.menu_item else None,
            add_on=line.add_on, position=position,
        )
        for position, line in enumerate(planned.lines)
    )

    BotQuote.objects.update_or_create(
        quote=quote,
        defaults={
            **{"package": None, **planned.record},
            "declared_total": planned.declared_total,
            "mesa_total": planned.mesa_total,
            "matches": planned.matches,
            "differences": planned.differences,
            "notices": planned.notices,
            "payload": payload,
        },
    )
    return quote, created
