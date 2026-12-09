"""One CA- sequence for the house and the bot, handed out in blocks (US62)."""
import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from integrations.models import ApiKey
from quotes import numbering
from quotes.models import FolioBlock, Package, Quote, Source

BLOCK = "/api/v1/folios/bloque"
MISSING = "/api/v1/folios/faltantes"


@pytest.fixture
def auth(restaurant):
    _, raw = ApiKey.issue(restaurant, "WhatsApp bot")
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


@pytest.fixture
def started(restaurant):
    """The house is at CA-125 by hand; the bot numbered itself up to CA-1166."""
    Quote.objects.create(restaurant=restaurant, number="CA-125")
    numbering.start(restaurant, bot_last=1166)
    return restaurant


@pytest.fixture
def clasico(restaurant):
    return Package.objects.create(
        restaurant=restaurant, code="clasico", name="Clásico",
        price_per_guest=130000, minimum_guests=12,
    )


def ask(client, auth, size=50):
    return client.post(BLOCK, json.dumps({"cantidad": size}),
                       content_type="application/json", **auth)


def register(client, auth, folio):
    body = {"tipo": "asado", "personas": 12, "paquete": "clasico", "total": 12 * 130000}
    return client.put(f"/api/v1/cotizaciones/{folio}", json.dumps(body),
                      content_type="application/json", **auth)


@pytest.mark.django_db
class TestBeforeTheSwitch:
    def test_blocks_wait_for_the_sequence(self, client, auth):
        response = ask(client, auth)
        assert response.status_code == 409
        assert not FolioBlock.objects.exists()

    def test_manual_numbering_is_unchanged(self, restaurant):
        assert numbering.next_number(restaurant) == "CA-119"
        Quote.objects.create(restaurant=restaurant, number="CA-130")
        Quote.objects.create(restaurant=restaurant, number="CA-1042", source=Source.BOT)
        assert numbering.next_number(restaurant) == "CA-131"

    def test_the_bot_registers_its_own_folios(self, client, auth, clasico):
        assert register(client, auth, "CA-1500").status_code == 201


@pytest.mark.django_db
class TestStart:
    def test_it_starts_past_the_bot(self, started):
        assert numbering.next_number(started) == "CA-1167"
        assert numbering.next_number(started) == "CA-1168"

    def test_a_number_mesa_holds_wins_over_a_low_guess(self, restaurant):
        Quote.objects.create(restaurant=restaurant, number="CA-1180", source=Source.BOT)
        numbering.start(restaurant, bot_last=1166)
        assert numbering.next_number(restaurant) == "CA-1181"

    def test_it_starts_only_once(self, started):
        with pytest.raises(numbering.AlreadyStarted):
            numbering.start(started, bot_last=2000)

    def test_the_command(self, restaurant):
        out = StringIO()
        call_command("start_folio_sequence", restaurant=restaurant.slug, bot_last=1166,
                     stdout=out)
        assert "CA-1167" in out.getvalue()
        with pytest.raises(CommandError):
            call_command("start_folio_sequence", restaurant=restaurant.slug, bot_last=1166,
                         stdout=StringIO())

    def test_the_command_dry_run_changes_nothing(self, restaurant):
        out = StringIO()
        call_command("start_folio_sequence", restaurant=restaurant.slug, bot_last=1166,
                     dry_run=True, stdout=out)
        assert "nothing was saved" in out.getvalue()
        assert numbering.next_number(restaurant) == "CA-119"


@pytest.mark.django_db
class TestBlocks:
    def test_a_block_is_consecutive_and_past_everything(self, client, auth, started):
        response = ask(client, auth)
        assert response.status_code == 201
        assert response.json() == {"desde": "CA-1167", "hasta": "CA-1216", "cantidad": 50}

    def test_blocks_and_manual_quotes_never_share_a_number(
        self, client, auth, started, logged_client
    ):
        ask(client, auth, 50)
        logged_client.post(reverse("quotes:quote_create"))
        second = ask(client, auth, 50).json()

        assert Quote.objects.filter(source=Source.MANUAL).latest("pk").number == "CA-1217"
        assert second == {"desde": "CA-1218", "hasta": "CA-1267", "cantidad": 50}

    def test_the_default_is_fifty(self, client, auth, started):
        response = client.post(BLOCK, "{}", content_type="application/json", **auth)
        assert response.json()["cantidad"] == 50

    def test_a_silly_size_is_refused(self, client, auth, started):
        for size in (0, -5, 101, 10**6, "50", True, 2.5):
            assert ask(client, auth, size).status_code == 422
        assert not FolioBlock.objects.exists()

    def test_it_takes_a_key(self, client, started):
        assert client.post(BLOCK).status_code == 401

    def test_each_restaurant_has_its_own_sequence(self, client, auth, started, other_restaurant):
        numbering.start(other_restaurant, bot_last=5)
        ask(client, auth)
        assert numbering.next_number(other_restaurant) == "CA-6"


@pytest.mark.django_db
class TestRegisteringAfterTheSwitch:
    def test_a_folio_from_a_block(self, client, auth, started, clasico):
        ask(client, auth)
        assert register(client, auth, "CA-1180").status_code == 201

    def test_an_old_folio_of_the_bot(self, client, auth, started, clasico):
        assert register(client, auth, "CA-1100").status_code == 201

    def test_the_fallback_series(self, client, auth, started, clasico):
        assert register(client, auth, "CA-C1").status_code == 201
        assert numbering.next_number(started) == "CA-1167"  # it does not move the counter

    def test_a_folio_outside_every_block_is_refused(self, client, auth, started, clasico):
        ask(client, auth)
        response = register(client, auth, "CA-1300")
        assert response.status_code == 422
        assert "folio" in response.json()["errores"]
        assert not Quote.objects.filter(number="CA-1300").exists()

    def test_a_number_given_to_a_manual_quote_stays_its(
        self, client, auth, started, clasico, logged_client
    ):
        logged_client.post(reverse("quotes:quote_create"))  # CA-1167
        assert register(client, auth, "CA-1167").status_code == 422


@pytest.mark.django_db
class TestMissing:
    def test_unused_numbers_in_a_block(self, client, auth, started, clasico):
        ask(client, auth, 3)  # CA-1167..1169
        register(client, auth, "CA-1167")
        register(client, auth, "CA-1169")

        block = client.get(MISSING, **auth).json()["bloques"][0]
        assert block["desde"] == "CA-1167"
        assert block["sin_registrar"] == ["CA-1168"]
        assert block["cantidad_sin_registrar"] == 1

    def test_gaps_in_the_bots_own_series(self, client, auth, restaurant, clasico):
        for folio in ("CA-1001", "CA-1002", "CA-1005"):
            register(client, auth, folio)
        data = client.get(MISSING, **auth).json()

        assert data["secuencia_unica"] is False
        assert data["serie_propia_del_bot"]["sin_registrar"] == ["CA-1003", "CA-1004"]
        assert data["bloques"] == []

    def test_a_manual_quote_inside_the_range_is_not_missing(
        self, client, auth, restaurant, clasico
    ):
        register(client, auth, "CA-1001")
        Quote.objects.create(restaurant=restaurant, number="CA-1002")
        register(client, auth, "CA-1003")
        assert client.get(MISSING, **auth).json()["serie_propia_del_bot"]["sin_registrar"] == []

    def test_another_restaurant_is_not_counted(self, client, auth, restaurant, other_restaurant):
        Quote.objects.create(restaurant=other_restaurant, number="CA-1001", source=Source.BOT)
        Quote.objects.create(restaurant=other_restaurant, number="CA-1009", source=Source.BOT)
        data = client.get(MISSING, **auth).json()
        assert data["serie_propia_del_bot"]["cantidad_sin_registrar"] == 0
