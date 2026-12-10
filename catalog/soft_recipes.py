"""Soft Restaurant's recipes, uploaded from its ``recetas.xls`` export (US63).

Soft costs every sale with the dish's recipe: the cost the Venta-Costo report
prints is the recipe cost of that day. So the recipes do not give Mesa a new
cost -- it already has that one -- they explain it: what a dish is made of,
which supply moved when its cost moved, and which recipes look wrong.

That is why they never replace ``Product.cost_price`` nor win through
``Product.effective_cost``: a cut sold by the gram in the sales history can be
built by the piece in today's recipe, and one bad quantity typed in Soft would
otherwise rewrite a margin. They live as :class:`RecipeLine` rows on supplies
whose ``source`` is Soft, apart from the recipes built on AutoFacturas supplies.

The export is one sheet, a block per product::

    idproducto descripcionproducto idgrupo descripciongrupo precio margen ...
    07052      400 CONEJOS X BOTELLA 07   DESTILADOS X BOTELLA 324074 ...
                                       cantidad unidad idinsumo descripcioninsumo costoinsumo costototal
                                       0.75     LTS    008054   M. 400 CONEJOS   235018.92   176264.19
                                                                                             176264.19   <- total

Quantities come in kilos, litres or units and costs per kilo, litre or unit;
Mesa stores supplies per gram, millilitre or unit, like AutoFacturas does.
"""
from __future__ import annotations

import datetime
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from catalog.identity import normalize_name
from catalog.models import (
    Product,
    ProductAlias,
    RecipeImport,
    RecipeLine,
    Supply,
    SupplyPrice,
    SupplySource,
    SupplyUnit,
)

SUPPLIER = "Soft"

_HEADER = (
    "idproducto", "descripcionproducto", "descripciongrupo", "precio",
    "cantidad", "unidad", "idinsumo", "descripcioninsumo", "costoinsumo",
)

#: Soft's unit -> Mesa's unit, how many of Mesa's make one of Soft's, and the
#: word a kitchen uses for Soft's.
_UNITS = {
    "KGS": (SupplyUnit.G, 1000, "kg"),
    "KG": (SupplyUnit.G, 1000, "kg"),
    "GRS": (SupplyUnit.G, 1, "g"),
    "GR": (SupplyUnit.G, 1, "g"),
    "LTS": (SupplyUnit.ML, 1000, "L"),
    "LT": (SupplyUnit.ML, 1000, "L"),
    "ML": (SupplyUnit.ML, 1, "ml"),
    "UNID": (SupplyUnit.UNIT, 1, "und"),
    "UND": (SupplyUnit.UNIT, 1, "und"),
}

_FOUR = Decimal("0.0001")

#: A weight in the dish's name: "PICANHA PRIME *370GR", "NEW YORK NACIONAL *520 GR".
_NAMED_WEIGHT = re.compile(r"\*\s*(\d{2,4})\s*GR\b")
#: A dish sold by the gram ("PICANHA PRIME *GR"): its recipe is for one gram.
_PER_GRAM = re.compile(r"\*\s*GR\b")
#: The heaviest weighed line of a per-gram recipe: one gram, with room for two.
_ONE_GRAM_KG = Decimal("0.002")
#: Event and set menus are built for a party: their quantities follow the
#: party's size, so they are not compared with the plates of their group.
_SET_MENU = re.compile(r"^(EVENTO|MENU|MARIDAJE|DEGUSTACION|CATA)\b")

#: How far a quantity must sit from its group's usual one to be asked about.
_QUANTITY_FACTOR = 5
#: Fewer recipes than this using a supply in a group give no "usual" quantity.
_MIN_SAMPLE = 5
#: A recipe that holds less meat than its name by more than this is asked about.
_WEIGHT_SHORTFALL = Decimal("0.9")


class SoftRecipeError(Exception):
    """The file is not Soft's recipe export, or cannot be read."""


@dataclass
class SoftLine:
    supply_clave: str
    supply_name: str
    unit: str  # Soft's own, upper-cased: KGS, LTS, UNID
    quantity: Decimal  # in Soft's unit
    unit_cost: Decimal | None  # per Soft's unit; None when Soft has none

    @property
    def cost(self) -> Decimal | None:
        return None if self.unit_cost is None else self.quantity * self.unit_cost

    @property
    def measure(self) -> str:
        return _UNITS.get(self.unit, (None, 1, self.unit.lower()))[2]


@dataclass
class SoftRecipe:
    clave: str
    name: str
    group: str
    price: Decimal  # without consumption tax, as Soft stores it
    lines: list[SoftLine] = field(default_factory=list)

    @property
    def cost(self) -> Decimal | None:
        """The recipe's cost, or ``None`` when one of its supplies has none."""
        costs = [line.cost for line in self.lines]
        if not costs or any(cost is None for cost in costs):
            return None
        return sum(costs, Decimal(0))

    @property
    def per_gram(self) -> bool:
        """A dish sold by the gram: its recipe is for one gram of the cut.

        Read from the recipe, not only the name: "TOMAHAWK MADURADO 45 DIAS"
        and "ENTRAÑA WAGYU *KG" carry no gram marker but weigh a gram.
        """
        if _PER_GRAM.search(self.name):
            return True
        weighed = [line.quantity for line in self.lines if line.unit in ("KGS", "KG")]
        return bool(weighed) and max(weighed) <= _ONE_GRAM_KG

    @property
    def set_menu(self) -> bool:
        return bool(_SET_MENU.match(self.name)) or "EVENTO" in self.group.upper()


# --- reading the file --------------------------------------------------------


def _decimal(value) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def _text(value) -> str:
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value or "").strip()


def parse_recipes(source) -> list[SoftRecipe]:
    """Read Soft's ``recetas.xls``: a path, or the bytes of an upload."""
    import xlrd

    try:
        if isinstance(source, (bytes, bytearray)):
            book = xlrd.open_workbook(file_contents=bytes(source), logfile=_Quiet())
        else:
            book = xlrd.open_workbook(str(Path(source)), logfile=_Quiet())
    except Exception as exc:  # xlrd raises a handful of unrelated types
        raise SoftRecipeError(f"Could not read the file as an Excel 97 workbook: {exc}") from exc

    sheet = book.sheet_by_index(0)
    return recipes_from_rows(sheet.row_values(index) for index in range(sheet.nrows))


def recipes_from_rows(rows) -> list[SoftRecipe]:
    """Build the recipes from the export's rows, header first."""
    rows = iter(rows)
    first = next(rows, None)
    if not first:
        raise SoftRecipeError("The file is empty.")
    header = [_text(cell).lower() for cell in first]
    missing = [name for name in _HEADER if name not in header]
    if missing:
        raise SoftRecipeError(
            "This is not Soft's recipe export: columns missing: " + ", ".join(missing)
        )
    col = {name: header.index(name) for name in header if name}

    recipes: list[SoftRecipe] = []
    current: SoftRecipe | None = None
    for row in rows:
        row = list(row) + [""] * (len(header) - len(row))
        product = _text(row[col["idproducto"]])
        supply = _text(row[col["idinsumo"]])
        if product and product != "0":
            current = SoftRecipe(
                clave=product,
                name=_text(row[col["descripcionproducto"]]),
                group=_text(row[col["descripciongrupo"]]),
                price=_decimal(row[col["precio"]]),
            )
            recipes.append(current)
        elif supply and supply != "0" and current is not None:
            cost = _decimal(row[col["costoinsumo"]])
            current.lines.append(
                SoftLine(
                    supply_clave=supply,
                    supply_name=_text(row[col["descripcioninsumo"]]),
                    unit=_text(row[col["unidad"]]).upper(),
                    quantity=_decimal(row[col["cantidad"]]),
                    unit_cost=cost if cost > 0 else None,
                )
            )
    if not recipes:
        raise SoftRecipeError("The file has no recipes.")
    return recipes


class _Quiet:
    """xlrd writes warnings about Soft's file layout to stdout; keep it quiet."""

    def write(self, *_):
        pass


# --- checks ------------------------------------------------------------------


def recipe_checks(recipes: list[SoftRecipe]) -> list[dict]:
    """Recipes worth a second look, phrased as questions for the owner.

    None of these is called an error: a bone-in cut weighs more raw than its
    name, an event serves a party. They are only the places where the recipe
    and the dish disagree with themselves.
    """
    checks: list[dict] = []

    # Supplies Soft has no cost for: every dish using them is costed short.
    uncosted: dict[str, list[str]] = defaultdict(list)
    for recipe in recipes:
        for line in recipe.lines:
            if line.unit_cost is None and recipe.name not in uncosted[line.supply_name]:
                uncosted[line.supply_name].append(recipe.name)
    for supply, products in sorted(uncosted.items()):
        checks.append({"kind": "uncosted", "supply": supply, "products": products})

    # A weight in the name the recipe does not reach.
    for recipe in recipes:
        match = _NAMED_WEIGHT.search(recipe.name)
        weighed = [line for line in recipe.lines if line.unit in ("KGS", "KG")]
        if not match or not weighed:
            continue
        named = Decimal(match.group(1)) / 1000
        main = max(weighed, key=lambda line: line.quantity)
        if main.quantity < named * _WEIGHT_SHORTFALL:
            checks.append({
                "kind": "weight", "product": recipe.name, "group": recipe.group,
                "supply": main.supply_name,
                "named": int(match.group(1)), "recipe": float(main.quantity * 1000),
            })

    # A quantity far from what the same supply takes in the rest of its group.
    usual: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    comparable = [r for r in recipes if not r.per_gram and not r.set_menu]
    for recipe in comparable:
        for line in recipe.lines:
            if line.quantity > 0:
                usual[(recipe.group, line.supply_clave)].append(line.quantity)
    for recipe in comparable:
        for line in recipe.lines:
            sample = usual[(recipe.group, line.supply_clave)]
            if len(sample) < _MIN_SAMPLE or line.quantity <= 0:
                continue
            median = Decimal(statistics.median(sample))
            if line.quantity >= median * _QUANTITY_FACTOR or line.quantity * _QUANTITY_FACTOR <= median:
                checks.append({
                    "kind": "quantity", "product": recipe.name, "group": recipe.group,
                    "supply": line.supply_name, "measure": line.measure,
                    "quantity": float(line.quantity), "usual": float(median),
                })

    # A recipe that costs more than the dish sells for.
    for recipe in recipes:
        cost = recipe.cost
        if cost and recipe.price > 0 and cost > recipe.price:
            checks.append({
                "kind": "over_price", "product": recipe.name, "group": recipe.group,
                "cost": float(round(cost)), "price": float(round(recipe.price)),
                "pct": float(round(cost / recipe.price * 100)),
            })
    return checks


# --- matching recipes to Mesa's products -------------------------------------


def match_products(restaurant, recipes: list[SoftRecipe]) -> dict[int, SoftRecipe]:
    """Mesa product id -> its Soft recipe, for the products Mesa has sold.

    By name, as everything in Mesa's identity is (the POS reassigns claves);
    the clave only settles which recipe wins when two Soft dishes Mesa fused
    into one product both claim it. A dish Mesa never sold has no product and
    is left out: the catalog is what was sold, not what Soft still lists.
    """
    exact: dict[tuple[str, str], int] = {}
    by_name: dict[str, set[int]] = defaultdict(set)
    for clave, name, product_id in ProductAlias.objects.filter(
        restaurant=restaurant
    ).values_list("pos_clave", "normalized_name", "product_id"):
        exact[(clave, name)] = product_id
        by_name[name].add(product_id)
    for product_id, name in Product.objects.filter(restaurant=restaurant).values_list("id", "name"):
        by_name[normalize_name(name)].add(product_id)

    matched: dict[int, SoftRecipe] = {}
    loose: list[tuple[int, SoftRecipe]] = []
    for recipe in recipes:
        name = normalize_name(recipe.name)
        product_id = exact.get((recipe.clave, name))
        if product_id is not None:
            matched[product_id] = recipe
            continue
        candidates = by_name.get(name, set())
        if len(candidates) == 1:
            loose.append((next(iter(candidates)), recipe))
    for product_id, recipe in loose:
        matched.setdefault(product_id, recipe)
    return matched


# --- storing -----------------------------------------------------------------


def _mesa_unit(unit: str) -> tuple[str, int]:
    mesa, factor, _ = _UNITS.get(unit, ("", 1, ""))
    return mesa, factor


@dataclass
class _SupplyRow:
    name: str
    unit: str
    factor: int
    unit_cost: Decimal | None  # per Mesa's unit


def _supply_rows(recipes: list[SoftRecipe]) -> dict[str, _SupplyRow]:
    rows: dict[str, _SupplyRow] = {}
    for recipe in recipes:
        for line in recipe.lines:
            unit, factor = _mesa_unit(line.unit)
            cost = None if line.unit_cost is None else (line.unit_cost / factor).quantize(_FOUR)
            rows[line.supply_clave] = _SupplyRow(line.supply_name[:200], unit, factor, cost)
    return rows


@transaction.atomic
def import_recipes(
    restaurant,
    recipes: list[SoftRecipe],
    *,
    date: datetime.date | None = None,
    filename: str = "",
) -> RecipeImport:
    """Store Soft's supplies, their prices and the recipes of the dishes Mesa sold.

    The upload is the whole of Soft's recipe book, so it replaces every Soft
    recipe line; supplies are kept even when no recipe uses them any more, for
    their price history. A supply's price is recorded, dated ``date``, only
    when it differs from the last one on record.
    """
    date = date or timezone.localdate()
    now = timezone.now()
    rows = _supply_rows(recipes)

    existing = {
        supply.clave: supply
        for supply in Supply.objects.filter(restaurant=restaurant, source=SupplySource.SOFT)
    }
    last_price = {
        price.supply_id: price
        for price in SupplyPrice.objects.filter(
            supply__restaurant=restaurant, supply__source=SupplySource.SOFT
        ).order_by("supply_id", "date", "recorded_at")
    }
    new = changed = 0
    supplies: dict[str, Supply] = {}
    for clave, row in rows.items():
        supply = existing.get(clave)
        if supply is None:
            supply = Supply.objects.create(
                restaurant=restaurant, source=SupplySource.SOFT, clave=clave,
                name=row.name, unit=row.unit, unit_cost=row.unit_cost, synced_at=now,
            )
            new += 1
        else:
            supply.name, supply.unit, supply.unit_cost, supply.synced_at = (
                row.name, row.unit, row.unit_cost, now,
            )
            supply.save(update_fields=["name", "unit", "unit_cost", "synced_at"])
        supplies[clave] = supply

        if row.unit_cost is None:
            continue
        last = last_price.get(supply.pk)
        if last is not None and last.unit_cost == row.unit_cost:
            continue
        if last is not None and last.date == date:
            last.unit_cost = row.unit_cost
            last.save(update_fields=["unit_cost"])
            continue
        if last is not None:
            changed += 1
        SupplyPrice.objects.create(
            supply=supply, date=date, unit_cost=row.unit_cost, supplier=SUPPLIER
        )

    matched = match_products(restaurant, recipes)
    RecipeLine.objects.filter(
        product__restaurant=restaurant, supply__source=SupplySource.SOFT
    ).delete()
    lines = []
    for product_id, recipe in matched.items():
        quantities: dict[str, Decimal] = defaultdict(Decimal)
        for line in recipe.lines:
            _, factor = _mesa_unit(line.unit)
            quantities[line.supply_clave] += line.quantity * factor
        for clave, quantity in quantities.items():
            if quantity <= 0:
                continue
            lines.append(RecipeLine(
                product_id=product_id, supply=supplies[clave],
                quantity=quantity.quantize(_FOUR), note=f"Soft {recipe.clave}",
            ))
    RecipeLine.objects.bulk_create(lines)

    sold = {recipe.name for recipe in matched.values()}
    product_of = {recipe.name: product_id for product_id, recipe in matched.items()}
    checks = recipe_checks(recipes)
    for check in checks:
        if "product" in check:
            check["product_id"] = product_of.get(check["product"])
            check["sold"] = check["product"] in sold
        else:
            check["sold"] = any(name in sold for name in check["products"])
    checks.sort(key=lambda c: (not c["sold"],))

    return RecipeImport.objects.create(
        restaurant=restaurant, date=date, filename=filename[:255],
        recipes=len(recipes), matched=len(matched), supplies=len(rows),
        supplies_new=new, prices_changed=changed, checks=checks,
    )
