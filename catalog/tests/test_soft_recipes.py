"""Tests for Soft Restaurant's recipes uploaded into Mesa (US63)."""
import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from catalog.models import (
    Category,
    Product,
    ProductAlias,
    RecipeImport,
    RecipeLine,
    Supply,
    SupplyPrice,
    SupplySource,
)
from catalog.soft_recipes import (
    SoftRecipeError,
    import_recipes,
    parse_recipes,
    recipe_checks,
    recipes_from_rows,
)

FIXTURE = Path(__file__).parent / "fixtures" / "recetas_soft.xls"
HEADER = [
    "idproducto", "descripcionproducto", "idgrupo", "descripciongrupo", "precio",
    "margen", "utilidad", "cantidad", "unidad", "idinsumo", "descripcioninsumo",
    "costoinsumo", "costototal",
]
DAY = datetime.date(2026, 12, 9)


def _dish(clave, name, group, price, *lines):
    """Rows for one dish, laid out like Soft's export."""
    rows = [[clave, name, clave[:2], group, price, 0, 0, 0, "", "", "", 0, 0]]
    for quantity, unit, supply, supply_name, cost in lines:
        rows.append(["", "", "", "", 0, 0, 0, quantity, unit, supply, supply_name, cost, 0])
    rows.append(["", "", "", "", 0, 0, 0, 0, "", "", "", 0, 0])
    return rows


def _recipes(*dishes):
    rows = [HEADER]
    for dish in dishes:
        rows.extend(dish)
    return recipes_from_rows(rows)


NEGRONI = _dish(
    "11030", "NEGRONI", "COCTELES", 40000,
    (0.03, "LTS", "008110", "GIN TANQUERAY", 200000),
    (0.5, "UNID", "012011", "NARANJA", 1000),
)


@pytest.fixture
def negroni(restaurant):
    category = Category.objects.create(restaurant=restaurant, name="COCTELES")
    product = Product.objects.create(
        restaurant=restaurant, name="NEGRONI", sku="11030", category=category,
        cost_price=Decimal("6500.00"), sale_price=Decimal("40000.00"),
    )
    ProductAlias.objects.create(
        restaurant=restaurant, product=product, pos_clave="11030",
        raw_name="NEGRONI", normalized_name="negroni",
    )
    return product


# -- reading the file ----------------------------------------------------------


def test_reads_soft_recipe_export_from_a_real_xls():
    recipes = parse_recipes(FIXTURE)

    assert [(r.clave, r.name, r.group) for r in recipes] == [
        ("11030", "NEGRONI", "COCTELES"),
        ("33005", "PICANHA *300GR", "CORTES"),
    ]
    negroni = recipes[0]
    assert [(line.supply_clave, line.quantity, line.unit) for line in negroni.lines] == [
        ("008110", Decimal("0.03"), "LTS"), ("012011", Decimal("0.5"), "UNID"),
    ]
    assert negroni.cost == Decimal("6500")


def test_reads_the_bytes_of_an_upload():
    assert len(parse_recipes(FIXTURE.read_bytes())) == 2


def test_a_file_that_is_not_excel_is_refused():
    with pytest.raises(SoftRecipeError):
        parse_recipes(b"not a workbook")


def test_a_workbook_without_soft_columns_is_refused():
    with pytest.raises(SoftRecipeError, match="not Soft's recipe export"):
        recipes_from_rows([["fecha", "venta"], ["2026-12-01", 100]])


def test_a_supply_with_no_cost_leaves_the_recipe_without_cost():
    [recipe] = _recipes(_dish("12031", "CHELADA", "ADICIONES", 3241,
                              (0.23, "LTS", "009001", "ZUMO", 0)))

    assert recipe.lines[0].unit_cost is None
    assert recipe.cost is None


# -- storing -------------------------------------------------------------------


@pytest.mark.django_db
def test_supplies_are_stored_per_gram_millilitre_or_unit(restaurant, negroni):
    import_recipes(restaurant, _recipes(NEGRONI), date=DAY)

    gin = Supply.objects.get(restaurant=restaurant, source=SupplySource.SOFT, clave="008110")
    assert (gin.unit, gin.unit_cost, gin.cost_per_measure, gin.measure) == (
        "ml", Decimal("200.0000"), Decimal("200000.0000"), "L",
    )
    orange = Supply.objects.get(restaurant=restaurant, clave="012011")
    assert (orange.unit, orange.unit_cost) == ("unidad", Decimal("1000.0000"))


@pytest.mark.django_db
def test_the_recipe_is_attached_to_the_product_mesa_sold(restaurant, negroni):
    result = import_recipes(restaurant, _recipes(NEGRONI, _dish(
        "99001", "PLATO QUE NUNCA SE VENDIO", "FUERTES", 50000,
        (0.2, "KGS", "004001", "LOMO", 80000),
    )), date=DAY)

    lines = {line.supply.clave: line.quantity for line in negroni.recipe.all()}
    assert lines == {"008110": Decimal("30.0000"), "012011": Decimal("0.5000")}
    assert (result.recipes, result.matched, result.supplies) == (2, 1, 3)
    assert not Product.objects.filter(name="PLATO QUE NUNCA SE VENDIO").exists()


@pytest.mark.django_db
def test_soft_recipe_never_changes_the_cost_mesa_uses(restaurant, negroni):
    import_recipes(restaurant, _recipes(_dish(
        "11030", "NEGRONI", "COCTELES", 40000,
        (0.03, "LTS", "008110", "GIN TANQUERAY", 900000),
    )), date=DAY)
    negroni.refresh_from_db()

    assert negroni.recipe_cost is None
    assert negroni.effective_cost == Decimal("6500.00")
    assert [line.supply.name for line in negroni.soft_recipe] == ["GIN TANQUERAY"]


@pytest.mark.django_db
def test_a_new_upload_replaces_the_soft_recipe(restaurant, negroni):
    import_recipes(restaurant, _recipes(NEGRONI), date=DAY)
    import_recipes(restaurant, _recipes(_dish(
        "11030", "NEGRONI", "COCTELES", 40000,
        (0.045, "LTS", "008110", "GIN TANQUERAY", 200000),
    )), date=DAY + datetime.timedelta(days=7))

    assert [(line.supply.clave, line.quantity) for line in negroni.soft_recipe] == [
        ("008110", Decimal("45.0000")),
    ]
    # The orange is kept: its price history stays even with no recipe using it.
    assert Supply.objects.filter(restaurant=restaurant, clave="012011").exists()


@pytest.mark.django_db
def test_a_price_is_recorded_only_when_it_changes(restaurant, negroni):
    import_recipes(restaurant, _recipes(NEGRONI), date=DAY)
    same = import_recipes(restaurant, _recipes(NEGRONI), date=DAY + datetime.timedelta(days=1))
    moved = import_recipes(restaurant, _recipes(_dish(
        "11030", "NEGRONI", "COCTELES", 40000,
        (0.03, "LTS", "008110", "GIN TANQUERAY", 230000),
        (0.5, "UNID", "012011", "NARANJA", 1000),
    )), date=DAY + datetime.timedelta(days=7))

    gin = Supply.objects.get(restaurant=restaurant, clave="008110")
    assert [(p.date, p.unit_cost, p.supplier) for p in gin.prices.all()] == [
        (DAY, Decimal("200.0000"), "Soft"),
        (DAY + datetime.timedelta(days=7), Decimal("230.0000"), "Soft"),
    ]
    assert (same.prices_changed, moved.prices_changed) == (0, 1)


@pytest.mark.django_db
def test_soft_and_autofacturas_supplies_with_one_clave_stay_apart(restaurant, negroni):
    Supply.objects.create(restaurant=restaurant, clave="008110", name="GIN DE FACTURA", unit="ml")
    import_recipes(restaurant, _recipes(NEGRONI), date=DAY)

    assert Supply.objects.filter(restaurant=restaurant, clave="008110").count() == 2
    assert Supply.objects.get(
        restaurant=restaurant, clave="008110", source=SupplySource.AUTOFACTURAS
    ).name == "GIN DE FACTURA"


@pytest.mark.django_db
def test_recipes_stay_inside_their_restaurant(restaurant, other_restaurant, negroni):
    import_recipes(other_restaurant, _recipes(NEGRONI), date=DAY)

    assert not negroni.recipe.exists()
    assert not Supply.objects.filter(restaurant=restaurant).exists()


@pytest.mark.django_db
def test_the_alert_names_the_soft_supply_that_moved(restaurant, negroni):
    from alerts.engine import _recipe_moves

    import_recipes(restaurant, _recipes(NEGRONI), date=DAY)
    import_recipes(restaurant, _recipes(_dish(
        "11030", "NEGRONI", "COCTELES", 40000,
        (0.03, "LTS", "008110", "GIN TANQUERAY", 230000),
        (0.5, "UNID", "012011", "NARANJA", 1000),
    )), date=DAY + datetime.timedelta(days=7))

    [move] = _recipe_moves([negroni.pk], DAY + datetime.timedelta(days=1), DAY + datetime.timedelta(days=8))[negroni.pk]
    assert (move.name, move.shown_before, move.shown_after, move.measure, move.supplier) == (
        "GIN TANQUERAY", Decimal("200000.0000"), Decimal("230000.0000"), "L", "Soft",
    )


# -- checks --------------------------------------------------------------------


def test_checks_ask_about_a_supply_with_no_cost():
    [check] = recipe_checks(_recipes(
        _dish("11059", "HECHIZO", "COCTELES", 40000, (0.03, "LTS", "1", "ZUMO MANDARINO", 0)),
    ))
    assert check == {"kind": "uncosted", "supply": "ZUMO MANDARINO", "products": ["HECHIZO"]}


def test_checks_ask_about_less_meat_than_the_name():
    checks = recipe_checks(_recipes(
        _dish("1", "PICANHA PRIME *370GR", "CARNE PRIME", 130000, (0.205, "KGS", "P", "PICANHA", 91426)),
        _dish("2", "PICANHA PRIME *300GR", "CARNE PRIME", 110000, (0.3, "KGS", "P", "PICANHA", 91426)),
    ))
    assert [(c["kind"], c["product"], c["recipe"], c["named"]) for c in checks] == [
        ("weight", "PICANHA PRIME *370GR", 205.0, 370),
    ]


def test_checks_ask_about_a_quantity_far_from_its_group():
    usual = [
        _dish(str(n), f"PICANHA WAGYU *{n}GR", "CARNE PRIME", 200000,
              (0.025, "KGS", "CH", "CHIMICHURRI", 38666), (n / 1000, "KGS", "W", "WAGYU", 215300))
        for n in (300, 320, 345, 375, 400)
    ]
    odd = _dish("490", "PICANHA WAGYU *490GR", "CARNE PRIME", 230000,
                (0.25, "KGS", "CH", "CHIMICHURRI", 38666), (0.49, "KGS", "W", "WAGYU", 215300))
    # Per-gram dishes and events take their own scale: never compared.
    per_gram = _dish("9", "TOMAHAWK MADURADO 45 DIAS", "CARNE PRIME", 400,
                     (0.0001, "KGS", "CH", "CHIMICHURRI", 38666), (0.001, "KGS", "T", "TOMAHAWK", 120000))
    event = _dish("8", "EVENTO SOPHOS", "CARNE PRIME", 9000000, (3, "KGS", "CH", "CHIMICHURRI", 38666))

    checks = recipe_checks(_recipes(*usual, odd, per_gram, event))

    assert [(c["kind"], c["product"], c["quantity"], c["usual"]) for c in checks] == [
        ("quantity", "PICANHA WAGYU *490GR", 0.25, 0.025),
    ]


def test_checks_ask_about_a_recipe_costing_more_than_its_price():
    [check] = recipe_checks(_recipes(
        _dish("09", "EL ENEMIGO CHENIN", "VINOS", 287037, (3, "Unid", "E", "EL ENEMIGO", 143700)),
    ))
    assert (check["kind"], check["cost"], check["price"], check["pct"]) == (
        "over_price", 431100.0, 287037.0, 150.0,
    )


@pytest.mark.django_db
def test_checks_are_kept_with_the_upload_sold_dishes_first(restaurant, negroni):
    result = import_recipes(restaurant, _recipes(
        _dish("1", "COPA TINTO REY", "VINOS", 20000, (0.15, "LTS", "T", "TINTO REY", 0)),
        _dish("11030", "NEGRONI", "COCTELES", 40000, (0.03, "LTS", "Z", "ZUMO", 0)),
    ), date=DAY)

    assert [(c["supply"], c["sold"]) for c in result.checks] == [("ZUMO", True), ("TINTO REY", False)]


# -- command and page ----------------------------------------------------------


@pytest.mark.django_db
def test_command_dry_run_writes_nothing(restaurant):
    out = StringIO()
    call_command("import_soft_recipes", "--restaurant", restaurant.slug,
                 "--file", str(FIXTURE), "--dry-run", stdout=out)

    assert "2 recipes read" in out.getvalue()
    assert not Supply.objects.exists() and not RecipeImport.objects.exists()


@pytest.mark.django_db
def test_command_imports_with_the_given_date(restaurant, negroni):
    call_command("import_soft_recipes", "--restaurant", restaurant.slug,
                 "--file", str(FIXTURE), "--date", "2026-12-09", stdout=StringIO())

    assert RecipeImport.objects.get().date == DAY
    assert SupplyPrice.objects.filter(date=DAY).count() == 3
    assert RecipeLine.objects.filter(product=negroni).count() == 2


def test_recipes_page_requires_login(client):
    response = client.get(reverse("catalog:soft_recipes"))
    assert response.status_code == 302


@pytest.mark.django_db
def test_uploading_the_file_on_the_page(logged_client, restaurant, negroni):
    upload = SimpleUploadedFile("recetas.xls", FIXTURE.read_bytes())
    response = logged_client.post(reverse("catalog:soft_recipes"), {"file": upload}, follow=True)

    assert response.status_code == 200
    assert RecipeImport.objects.filter(restaurant=restaurant, matched=1).exists()
    page = logged_client.get(reverse("catalog:soft_recipes")).content.decode()
    assert "GIN TANQUERAY" in page
    detail = logged_client.get(reverse("catalog:product_detail", args=[negroni.pk])).content.decode()
    assert "GIN TANQUERAY" in detail


@pytest.mark.django_db
def test_a_wrong_file_on_the_page_is_reported(logged_client):
    upload = SimpleUploadedFile("ventas.xls", b"nope")
    response = logged_client.post(reverse("catalog:soft_recipes"), {"file": upload}, follow=True)

    assert response.status_code == 200
    assert not RecipeImport.objects.exists()
    assert list(response.context["messages"])
