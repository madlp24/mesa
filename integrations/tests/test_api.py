"""The bot's way in: who gets through, what it reads, what it leaves behind."""
import json
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from catalog.models import Category, Product
from integrations.models import ApiKey, BotQuote
from quotes.models import Course, MenuItem, Package, Quote, QuoteRules, Source, Venue

CATALOG = "/api/v1/catalogo"


def quote_url(folio: str) -> str:
    return f"/api/v1/cotizaciones/{folio}"


@pytest.fixture
def key(restaurant):
    return ApiKey.issue(restaurant, "WhatsApp bot")


@pytest.fixture
def auth(key):
    return {"HTTP_AUTHORIZATION": f"Bearer {key[1]}"}


@pytest.fixture
def offer(restaurant):
    """The grill offer as the bot knows it: a package, the flete, two drinks."""
    Package.objects.create(
        restaurant=restaurant, code="clasico", name="Asado Clásico",
        price_per_guest=130000, minimum_guests=12, child_discount=30000,
    )
    MenuItem.objects.create(
        restaurant=restaurant, code="flete", name="Flete", course=Course.SERVICE,
        price=550000, open_price=True,
    )
    MenuItem.objects.create(
        restaurant=restaurant, code="mesero", name="Mesero", course=Course.SERVICE,
        price=300000, manual_cost=120000,
    )
    MenuItem.objects.create(
        restaurant=restaurant, code="club-colombia", name="Club Colombia",
        course=Course.ALCOHOL, price=8000,
    )
    MenuItem.objects.create(
        restaurant=restaurant, code="san-pellegrino", name="San Pellegrino",
        course=Course.SOFT, price=0, on_request=True,
    )
    # On the menu, but nobody gave it a code: it is not the bot's to see.
    MenuItem.objects.create(
        restaurant=restaurant, name="Carpaccio", course=Course.STARTERS, price=42000
    )
    QuoteRules.objects.create(
        restaurant=restaurant, event_minimum_per_guest=150000, payment_terms="A definir"
    )
    return restaurant


def grill(**changes) -> dict:
    """15 guests, 3 of them children, flete, one waiter, 24 beers: 2.902.000."""
    body = {
        "tipo": "asado",
        "cliente": {"nombre": "Laura Gómez", "telefono": "+573001234567",
                    "identificador": "CO.48213"},
        "fecha_evento": "2026-12-13",
        "lugar": "Chía",
        "personas": 15,
        "ninos": 3,
        "paquete": "clasico",
        "precio_por_persona": 130000,
        "lineas": [
            {"codigo": "flete", "cantidad": 1, "precio_unitario": 550000},
            {"codigo": "mesero", "cantidad": 1, "precio_unitario": 300000},
            {"codigo": "club-colombia", "cantidad": 24, "precio_unitario": 8000},
        ],
        "total": 2902000,
        "pdf_url": "https://drive.example/file/abc/view",
        "enviada_en": "2026-11-24T16:40:05-05:00",
    }
    body.update(changes)
    return body


def put(client, folio, body, auth):
    return client.put(quote_url(folio), json.dumps(body), content_type="application/json", **auth)


@pytest.mark.django_db
class TestKeys:
    def test_no_key_is_refused(self, client):
        response = client.get(CATALOG)
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == "Bearer"

    def test_a_session_is_not_a_key(self, logged_client):
        assert logged_client.get(CATALOG).status_code == 401

    def test_a_wrong_secret_on_a_real_prefix_is_refused(self, client, key):
        forged = f"mesa_{key[0].prefix}_{'x' * 43}"
        assert client.get(CATALOG, HTTP_AUTHORIZATION=f"Bearer {forged}").status_code == 401

    def test_garbage_is_refused(self, client):
        for header in ("Bearer nope", "Bearer mesa_only", "Basic abc", "Bearer "):
            assert client.get(CATALOG, HTTP_AUTHORIZATION=header).status_code == 401

    def test_a_live_key_gets_in(self, client, auth, offer):
        assert client.get(CATALOG, **auth).status_code == 200

    def test_a_revoked_key_stops_working(self, client, key, auth):
        key[0].revoke()
        assert client.get(CATALOG, **auth).status_code == 401

    def test_only_the_hash_is_stored(self, key):
        stored, raw = key
        stored.refresh_from_db()
        secret = raw.split("_", 2)[2]
        assert raw not in (stored.key_hash, stored.prefix)
        assert secret not in stored.key_hash
        assert len(stored.key_hash) == 64

    def test_use_is_noted(self, client, key, auth, offer):
        client.get(CATALOG, **auth)
        key[0].refresh_from_db()
        assert key[0].last_used_at is not None

    def test_the_command_prints_a_key_that_works(self, client, restaurant):
        out = StringIO()
        call_command("create_api_key", restaurant=restaurant.slug, stdout=out, stderr=StringIO())
        raw = out.getvalue().strip()
        assert client.get(CATALOG, HTTP_AUTHORIZATION=f"Bearer {raw}").status_code == 200
        assert ApiKey.objects.get().restaurant == restaurant


@pytest.mark.django_db
class TestCatalog:
    def test_packages_and_their_rules(self, client, auth, offer):
        data = client.get(CATALOG, **auth).json()
        assert data["paquetes"] == [{
            "codigo": "clasico", "tipo": "asado", "nombre": "Asado Clásico",
            "precio_por_persona": 130000, "incluye": "", "minimo_personas": 12,
            "descuento_nino": 30000,
        }]
        assert data["impuesto"]["incluido_en_precios"] is True
        assert data["eventos"] == {"minimo_por_persona": 150000}
        assert data["forma_pago"] == "A definir"

    def test_only_coded_items_leave(self, client, auth, offer):
        data = client.get(CATALOG, **auth).json()
        assert [s["codigo"] for s in data["servicios"]] == ["flete", "mesero"]
        assert "Carpaccio" not in json.dumps(data)

    def test_the_flete_may_be_requoted_and_the_waiter_may_not(self, client, auth, offer):
        services = {s["codigo"]: s for s in client.get(CATALOG, **auth).json()["servicios"]}
        assert services["flete"]["precio_editable"] is True
        assert services["mesero"]["precio_editable"] is False

    def test_on_request_has_no_price_rather_than_a_free_one(self, client, auth, offer):
        bar = {b["codigo"]: b for b in client.get(CATALOG, **auth).json()["barra"]}
        assert bar["san-pellegrino"]["precio"] is None
        assert bar["san-pellegrino"]["solo_a_pedido"] is True
        assert bar["club-colombia"] == {
            "codigo": "club-colombia", "nombre": "Club Colombia", "precio": 8000,
            "solo_a_pedido": False, "con_alcohol": True,
        }

    def test_costs_never_leave(self, client, auth, offer):
        text = client.get(CATALOG, **auth).content.decode().lower()
        assert "120000" not in text
        for word in ("cost", "margen", "margin"):
            assert word not in text

    def test_another_restaurant_is_not_in_it(self, client, auth, offer, other_restaurant):
        Package.objects.create(
            restaurant=other_restaurant, code="ajeno", name="Ajeno", price_per_guest=1
        )
        assert "ajeno" not in client.get(CATALOG, **auth).content.decode()

    def test_unchanged_is_not_sent_again(self, client, auth, offer):
        first = client.get(CATALOG, **auth)
        again = client.get(CATALOG, HTTP_IF_NONE_MATCH=first["ETag"], **auth)
        assert again.status_code == 304
        assert again.content == b""

    def test_a_price_change_moves_the_version(self, client, auth, offer):
        before = client.get(CATALOG, **auth)
        Package.objects.filter(code="clasico").update(price_per_guest=135000)
        after = client.get(CATALOG, HTTP_IF_NONE_MATCH=before["ETag"], **auth)
        assert after.status_code == 200
        assert after.json()["version"] != before.json()["version"]

    def test_an_empty_restaurant_still_answers(self, client, auth):
        data = client.get(CATALOG, **auth).json()
        assert data["paquetes"] == []
        assert data["eventos"] == {"minimo_por_persona": None}

    def test_it_is_read_only(self, client, auth):
        assert client.post(CATALOG, **auth).status_code == 405


@pytest.mark.django_db
class TestRegisterGrill:
    def test_a_quote_is_recorded_as_the_bot_sent_it(self, client, auth, offer):
        response = put(client, "CA-1042", grill(), auth)

        assert response.status_code == 201
        data = response.json()
        assert data["creada"] is True
        assert data["coincide"] is True
        assert data["total_mesa"] == data["total_declarado"] == 2902000
        assert data["diferencias"] == []

        quote = Quote.objects.get(number="CA-1042")
        assert data["url"].endswith(reverse("quotes:quote_detail", args=[quote.pk]))
        assert quote.source == Source.BOT
        assert quote.restaurant == offer
        assert quote.venue == Venue.GRILL
        assert quote.client_name == "Laura Gómez"
        assert quote.guests == 15
        assert quote.concept == "Asado Clásico"
        assert quote.charges_tip is False
        assert quote.total == Decimal(2902000)
        assert quote.bot.client_ref == "CO.48213"
        assert quote.bot.client_phone == "+573001234567"
        assert quote.bot.place == "Chía"
        assert quote.bot.children == 3
        assert quote.bot.pdf_url == "https://drive.example/file/abc/view"
        assert quote.bot.package.code == "clasico"
        assert quote.bot.sent_at is not None
        assert quote.bot.payload["lugar"] == "Chía"

    def test_the_child_discount_is_a_line_of_its_own(self, client, auth, offer):
        put(client, "CA-1042", grill(), auth)
        line = Quote.objects.get(number="CA-1042").lines.get(name="Ninos")
        assert (line.quantity, line.unit_price) == (Decimal(3), Decimal(-30000))

    def test_fewer_than_the_minimum_are_charged_the_minimum(self, client, auth, offer):
        body = grill(personas=8, ninos=0, lineas=[], total=12 * 130000)
        data = put(client, "CA-1050", body, auth).json()

        assert data["coincide"] is True
        quote = Quote.objects.get(number="CA-1050")
        assert quote.guests == 8
        assert quote.bot.guests_charged == 12
        assert quote.total == Decimal(1560000)

    def test_sending_it_twice_leaves_one_quote(self, client, auth, offer):
        put(client, "CA-1042", grill(), auth)
        again = put(client, "CA-1042", grill(), auth)

        assert again.status_code == 200
        assert again.json()["creada"] is False
        assert Quote.objects.filter(number="CA-1042").count() == 1
        assert BotQuote.objects.count() == 1
        assert Quote.objects.get(number="CA-1042").lines.count() == 4

    def test_sending_it_again_changed_updates_it(self, client, auth, offer):
        put(client, "CA-1042", grill(), auth)
        body = grill(lineas=[], ninos=0, total=15 * 130000, pdf_url="https://drive.example/v2")
        put(client, "CA-1042", body, auth)

        quote = Quote.objects.get(number="CA-1042")
        assert quote.total == Decimal(1950000)
        assert quote.lines.count() == 0
        assert quote.bot.pdf_url == "https://drive.example/v2"

    def test_a_stale_price_is_recorded_and_flagged(self, client, auth, offer):
        # The bot still has last week's price. The client already got that PDF.
        body = grill(precio_por_persona=140000, total=2902000 + 15 * 10000)
        response = put(client, "CA-1043", body, auth)

        assert response.status_code == 201
        data = response.json()
        assert data["coincide"] is False
        assert data["total_declarado"] == 3052000
        assert data["total_mesa"] == 2902000
        assert {"campo": "precio_por_persona", "enviado": 140000, "mesa": 130000} in (
            data["diferencias"]
        )
        quote = Quote.objects.get(number="CA-1043")
        assert quote.total == Decimal(3052000)  # what the client holds
        assert quote.bot.matches is False

    def test_a_stale_drink_price_is_flagged(self, client, auth, offer):
        lines = [{"codigo": "club-colombia", "cantidad": 10, "precio_unitario": 7000}]
        body = grill(ninos=0, lineas=lines, total=15 * 130000 + 70000)
        data = put(client, "CA-1044", body, auth).json()

        assert data["coincide"] is False
        assert data["total_mesa"] == 15 * 130000 + 80000

    def test_a_requoted_flete_is_not_a_mismatch(self, client, auth, offer):
        lines = [{"codigo": "flete", "cantidad": 1, "precio_unitario": 900000}]
        body = grill(ninos=0, lineas=lines, total=15 * 130000 + 900000)
        assert put(client, "CA-1045", body, auth).json()["coincide"] is True

    def test_an_approved_special_price_is_the_price(self, client, auth, offer):
        body = grill(precio_por_persona=120000, precio_especial=True, ninos=0, lineas=[],
                     total=15 * 120000)
        data = put(client, "CA-1046", body, auth).json()

        assert data["coincide"] is True
        assert data["avisos"] == [
            {"aviso": "precio_especial", "precio_lista": 130000, "precio_aplicado": 120000}
        ]

    def test_bad_arithmetic_is_flagged(self, client, auth, offer):
        data = put(client, "CA-1047", grill(total=2900000), auth).json()
        assert data["coincide"] is False
        assert data["diferencias"][0]["campo"] == "total (suma de lo enviado)"

    def test_a_line_mesa_does_not_know_keeps_its_name(self, client, auth, offer):
        lines = [{"codigo": "vajilla", "nombre": "Vajilla", "cantidad": 15,
                  "precio_unitario": 5000}]
        body = grill(ninos=0, lineas=lines, total=15 * 130000 + 75000)
        data = put(client, "CA-1048", body, auth).json()

        assert data["coincide"] is True
        assert data["avisos"] == [{"aviso": "codigo_desconocido", "codigo": "vajilla"}]
        line = Quote.objects.get(number="CA-1048").lines.get(name="Vajilla")
        assert line.unit_cost is None

    def test_the_bot_can_send_what_it_could_not_break_down(self, client, auth, offer):
        # The PDF's total is the truth; what the bot cannot itemise rides as
        # one named line, and it may well be negative.
        lines = [{"nombre": "Diferencia sin desglosar", "cantidad": 1,
                  "precio_unitario": -50000}]
        body = grill(ninos=0, lineas=lines, total=15 * 130000 - 50000)
        data = put(client, "CA-1055", body, auth).json()
        assert (data["coincide"], data["avisos"]) == (True, [])
        assert Quote.objects.get(number="CA-1055").total == Decimal(1900000)

    def test_a_client_with_no_visible_phone_is_still_somebody(self, client, auth, offer):
        who = {"nombre": "Sin número", "telefono": None,
               "identificador_whatsapp": "CO.123456789"}
        body = grill(cliente=who, notas="Pidió menaje", conversacion_chatwoot=812)
        assert put(client, "CA-1056", body, auth).status_code == 201
        quote = Quote.objects.get(number="CA-1056")
        assert quote.bot.client_ref == "CO.123456789"
        assert quote.bot.client_phone == ""
        assert quote.notes == "Pidió menaje"
        assert quote.bot.payload["conversacion_chatwoot"] == 812

    def test_children_come_off_a_special_price_too(self, client, auth, offer):
        body = grill(personas=40, ninos=5, precio_por_persona=100000, precio_especial=True,
                     lineas=[], total=40 * 100000 - 5 * 30000)
        assert put(client, "CA-1057", body, auth).json()["coincide"] is True

    def test_the_trial_folio_can_be_saved_and_saved_again(self, client, auth, offer):
        assert put(client, "CA-PRUEBA", grill(), auth).status_code == 201
        assert put(client, "CA-PRUEBA", grill(), auth).status_code == 200
        assert Quote.objects.filter(number="CA-PRUEBA").count() == 1

    def test_an_unknown_line_with_no_name_is_refused(self, client, auth, offer):
        body = grill(lineas=[{"codigo": "vajilla", "cantidad": 1}])
        response = put(client, "CA-1049", body, auth)
        assert response.status_code == 422
        assert "lineas[0]" in response.json()["errores"]
        assert not Quote.objects.exists()

    def test_an_unknown_package_needs_a_price(self, client, auth, offer):
        body = grill(paquete="de-lujo")
        del body["precio_por_persona"]
        assert put(client, "CA-1051", body, auth).status_code == 422

    def test_a_line_cost_comes_from_mesa_never_from_the_bot(self, client, auth, offer):
        put(client, "CA-1042", grill(), auth)
        lines = Quote.objects.get(number="CA-1042").lines
        assert lines.get(name="Mesero").unit_cost == Decimal(120000)
        assert lines.get(name="Club Colombia").unit_cost is None

    def test_a_package_quote_reports_no_margin_rather_than_a_full_one(
        self, client, auth, offer
    ):
        put(client, "CA-1042", grill(), auth)
        quote = Quote.objects.get(number="CA-1042")
        assert quote.is_costed is False
        assert quote.current_margin_pct is None
        assert quote.is_below(Decimal(60)) is False

    def test_what_cannot_be_read_is_refused_field_by_field(self, client, auth, offer):
        body = grill(tipo="boda", personas=0, total="mucho", fecha_evento="13/12/2026",
                     pdf_url="javascript:alert(1)")
        response = put(client, "CA-1052", body, auth)
        assert response.status_code == 422
        errors = response.json()["errores"]
        assert {"tipo", "personas", "total"} <= set(errors)
        assert not Quote.objects.exists()

    def test_a_bad_date_and_link_are_refused(self, client, auth, offer):
        body = grill(fecha_evento="13/12/2026", pdf_url="javascript:alert(1)")
        errors = put(client, "CA-1052", body, auth).json()["errores"]
        assert {"fecha_evento", "pdf_url"} <= set(errors)

    def test_not_json_is_refused(self, client, auth):
        response = client.put(quote_url("CA-1"), "{nope", content_type="application/json", **auth)
        assert response.status_code == 422

    def test_a_folio_out_of_shape_is_refused(self, client, auth, offer):
        assert put(client, "1042", grill(), auth).status_code == 422

    def test_true_is_not_a_headcount(self, client, auth, offer):
        assert put(client, "CA-1053", grill(personas=True), auth).status_code == 422

    def test_a_number_too_big_to_store_is_refused_not_crashed_on(self, client, auth, offer):
        for body in (grill(total=10**15), grill(personas=10**9), grill(total="1e500"),
                     grill(total="NaN")):
            assert put(client, "CA-1054", body, auth).status_code == 422

    def test_a_folio_made_in_mesa_is_not_overwritten(self, client, auth, offer):
        Quote.objects.create(restaurant=offer, number="CA-119", client_name="A mano")
        response = put(client, "CA-119", grill(), auth)

        assert response.status_code == 409
        quote = Quote.objects.get(number="CA-119")
        assert quote.client_name == "A mano"
        assert quote.source == Source.MANUAL

    def test_a_dry_run_answers_and_saves_nothing(self, client, auth, offer):
        response = put(client, "CA-PRUEBA", grill(prueba=True), auth)

        assert response.status_code == 200
        data = response.json()
        assert data["prueba"] is True
        assert data["coincide"] is True
        assert data["url"] is None
        assert not Quote.objects.exists()

    def test_the_restaurant_comes_from_the_key(self, client, auth, offer, other_restaurant):
        put(client, "CA-1042", grill(restaurante=other_restaurant.slug), auth)
        assert Quote.objects.get(number="CA-1042").restaurant == offer

    def test_the_same_folio_in_two_restaurants_does_not_collide(
        self, client, auth, offer, other_restaurant
    ):
        Quote.objects.create(restaurant=other_restaurant, number="CA-1042")
        assert put(client, "CA-1042", grill(), auth).status_code == 201


@pytest.mark.django_db
class TestRegisterEvent:
    @pytest.fixture
    def ribeye(self, offer):
        category = Category.objects.create(restaurant=offer, name="Cortes")
        product = Product.objects.create(
            restaurant=offer, name="RIBEYE", sku="R1", category=category,
            cost_price=Decimal(30000), sale_price=Decimal(90000),
        )
        return MenuItem.objects.create(
            restaurant=offer, name="Ribeye", course=Course.MAINS, price=98000, product=product
        )

    def event(self, **changes) -> dict:
        body = {
            "tipo": "evento",
            "cliente": {"nombre": "Andrés Ruiz", "identificador": "+573109876543"},
            "fecha_evento": "2026-12-18",
            "ocasion": "Cena de fin de año",
            "personas": 20,
            "formato": "sentados",
            "precio_por_persona": 180000,
            "menu": [{"seccion": "Fuertes", "nombre": "ribeye", "cantidad": 20}],
            "bebidas_pp": 2,
            "total": 3600000,
        }
        body.update(changes)
        return body

    def test_an_event_is_recorded_with_its_menu(self, client, auth, ribeye):
        response = put(client, "CA-1060", self.event(), auth)

        assert response.status_code == 201
        assert response.json()["coincide"] is True
        quote = Quote.objects.get(number="CA-1060")
        assert quote.venue == Venue.IN_HOUSE
        assert quote.concept == "Cena de fin de año"
        assert quote.total == Decimal(3600000)
        line = quote.lines.get()
        assert line.add_on is False
        assert line.menu_item == ribeye
        assert line.quantity == Decimal(20)
        assert quote.bot.payload["bebidas_pp"] == 2
        assert quote.bot.payload["formato"] == "sentados"

    def test_a_linked_dish_brings_its_cost(self, client, auth, ribeye):
        put(client, "CA-1060", self.event(), auth)
        quote = Quote.objects.get(number="CA-1060")
        assert quote.lines.get().unit_cost == Decimal(30000)
        assert quote.is_costed is True

    def test_a_dish_mesa_does_not_have_leaves_the_margin_unknown(self, client, auth, ribeye):
        menu = [{"seccion": "Fuertes", "nombre": "ribeye", "cantidad": 20},
                {"seccion": "Postres", "nombre": "Torta de la casa", "cantidad": 20}]
        data = put(client, "CA-1061", self.event(menu=menu), auth).json()

        assert data["coincide"] is True
        assert data["avisos"] == [{"aviso": "platos_sin_enlazar", "platos": ["Torta de la casa"]}]
        quote = Quote.objects.get(number="CA-1061")
        assert quote.lines.get(name="Torta de la casa").course == Course.DESSERTS
        assert quote.is_costed is False
        assert quote.current_margin_pct is None

    def test_under_the_house_minimum_is_flagged(self, client, auth, ribeye):
        body = self.event(precio_por_persona=120000, total=2400000)
        data = put(client, "CA-1062", body, auth).json()
        assert data["coincide"] is False
        assert data["diferencias"][0]["mesa"] == 150000

    def test_a_menu_the_team_dictated_is_not_held_to_the_minimum(self, client, auth, ribeye):
        body = self.event(precio_por_persona=120000, total=2400000, menu_fijo=True)
        assert put(client, "CA-1063", body, auth).json()["coincide"] is True

    def test_a_monday_surcharge_rides_on_top(self, client, auth, ribeye):
        lines = [{"nombre": "Apertura en lunes", "cantidad": 1, "precio_unitario": 800000}]
        body = self.event(lineas=lines, total=4400000)
        data = put(client, "CA-1064", body, auth).json()

        assert data["coincide"] is True
        assert Quote.objects.get(number="CA-1064").total == Decimal(4400000)

    def test_a_price_the_team_approved_is_not_held_to_the_minimum(self, client, auth, ribeye):
        body = self.event(precio_por_persona=120000, total=2400000,
                          precio_aprobado_equipo=True)
        assert put(client, "CA-1066", body, auth).json()["coincide"] is True

    def test_the_menu_arrives_without_prices(self, client, auth, ribeye):
        menu = [{"seccion": "Fuertes", "nombre": "Ribeye", "cantidad": 20,
                 "precio_unitario": None}]
        assert put(client, "CA-1067", self.event(menu=menu), auth).status_code == 201
        line = Quote.objects.get(number="CA-1067").lines.get()
        assert line.unit_price == Decimal(98000)

    def test_an_event_needs_its_price(self, client, auth, ribeye):
        body = self.event()
        del body["precio_por_persona"]
        assert put(client, "CA-1065", body, auth).status_code == 422


@pytest.mark.django_db
class TestReadBack:
    def test_the_bot_can_read_its_quote_back(self, client, auth, offer):
        put(client, "CA-1042", grill(), auth)
        data = client.get(quote_url("CA-1042"), **auth).json()
        assert data["folio"] == "CA-1042"
        assert data["total_declarado"] == 2902000
        assert data["coincide"] is True

    def test_an_unknown_folio_is_not_found(self, client, auth):
        assert client.get(quote_url("CA-9999"), **auth).status_code == 404

    def test_a_quote_made_in_mesa_is_not_the_bots_to_read(self, client, auth, offer):
        Quote.objects.create(restaurant=offer, number="CA-119")
        assert client.get(quote_url("CA-119"), **auth).status_code == 404

    def test_another_restaurants_key_cannot_read_it(self, client, auth, offer, other_restaurant):
        put(client, "CA-1042", grill(), auth)
        _, theirs = ApiKey.issue(other_restaurant, "otro bot")
        response = client.get(quote_url("CA-1042"), HTTP_AUTHORIZATION=f"Bearer {theirs}")
        assert response.status_code == 404


@pytest.mark.django_db
class TestInsideMesa:
    def test_manual_numbering_ignores_the_bots_folios(self, client, auth, offer, logged_client):
        Quote.objects.create(restaurant=offer, number="CA-119")
        put(client, "CA-1042", grill(), auth)

        logged_client.post(reverse("quotes:quote_create"))

        numbers = set(Quote.objects.values_list("number", flat=True))
        assert numbers == {"CA-119", "CA-120", "CA-1042"}

    def test_the_list_says_which_quotes_came_from_the_bot(
        self, client, auth, offer, logged_client
    ):
        put(client, "CA-1043", grill(precio_por_persona=140000, total=3052000), auth)
        content = logged_client.get(reverse("quotes:quote_list")).content.decode()
        assert "WhatsApp bot" in content
        assert "total differs" in content

    def test_the_detail_links_the_pdf_the_client_got(self, client, auth, offer, logged_client):
        put(client, "CA-1042", grill(), auth)
        quote = Quote.objects.get(number="CA-1042")
        content = logged_client.get(reverse("quotes:quote_detail", args=[quote.pk])).content
        assert b"https://drive.example/file/abc/view" in content
        assert b"CO.48213" not in content  # the phone is shown when there is one
        assert b"+573001234567" in content


@pytest.mark.django_db
class TestLoadCatalog:
    def run(self, restaurant, **options):
        out = StringIO()
        call_command("load_bot_catalog", restaurant=restaurant.slug, stdout=out, **options)
        return out.getvalue()

    def test_it_loads_the_packages_the_extras_and_the_rules(self, restaurant):
        self.run(restaurant)
        assert set(Package.objects.values_list("code", flat=True)) == {
            "clasico", "premium", "experiencia"
        }
        assert MenuItem.objects.get(code="flete").open_price is True
        water = MenuItem.objects.get(code="san-pellegrino")
        assert (water.on_request, water.price) == (True, Decimal(0))
        assert restaurant.quote_rules.event_minimum_per_guest == Decimal(150000)

    def test_running_it_twice_doubles_nothing(self, restaurant):
        self.run(restaurant)
        items = MenuItem.objects.count()
        self.run(restaurant)
        assert MenuItem.objects.count() == items
        assert Package.objects.count() == 3

    def test_a_dining_room_drink_of_the_same_name_keeps_its_price(self, restaurant):
        carta = MenuItem.objects.create(
            restaurant=restaurant, name="Mojito", course=Course.ALCOHOL, price=44000
        )
        self.run(restaurant)
        carta.refresh_from_db()
        assert (carta.price, carta.code) == (Decimal(44000), "")
        assert MenuItem.objects.get(code="mojito").name == "Mojito (asado)"

    def test_a_dry_run_saves_nothing(self, restaurant):
        assert "nothing was saved" in self.run(restaurant, dry_run=True)
        assert not Package.objects.exists()
        assert not MenuItem.objects.exists()
