"""Upload Soft Restaurant's recipe export into Mesa (US63).

Stores Soft's supplies with their price history and attaches each recipe to the
product Mesa sold, then lists the recipes worth a second look. The POS cost is
not touched: Soft already costs every sale with these recipes.
"""
import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.soft_recipes import SoftRecipeError, import_recipes, parse_recipes
from tenants.utils import resolve_restaurant

_LABELS = {
    "uncosted": "Supply with no cost in Soft",
    "weight": "Less meat than the name says",
    "quantity": "Quantity far from its group's usual",
    "over_price": "Recipe costs more than the price",
}


class Command(BaseCommand):
    help = "Import Soft Restaurant's recipes (recetas.xls) and list the ones to review."

    def add_arguments(self, parser):
        parser.add_argument("--restaurant", required=True, help="Restaurant slug")
        parser.add_argument("--file", required=True, help="Soft's recetas.xls export")
        parser.add_argument(
            "--date", type=datetime.date.fromisoformat,
            help="Day the export was taken (YYYY-MM-DD, default: today)",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Report without writing anything"
        )

    def handle(self, *args, **options):
        restaurant = resolve_restaurant(options["restaurant"])
        path = Path(options["file"])
        if not path.is_file():
            raise CommandError(f"Not a file: {path}")
        try:
            recipes = parse_recipes(path)
        except SoftRecipeError as exc:
            raise CommandError(str(exc)) from exc

        with transaction.atomic():
            result = import_recipes(
                restaurant, recipes, date=options["date"], filename=path.name
            )
            if options["dry_run"]:
                transaction.set_rollback(True)

        self.stdout.write(
            f"{result.recipes} recipes read, {result.matched} attached to products Mesa sold "
            f"({result.recipes - result.matched} never sold, left out)."
        )
        self.stdout.write(
            f"{result.supplies} supplies ({result.supplies_new} new), "
            f"{result.prices_changed} price(s) changed since the last upload."
        )
        if result.checks:
            self.stdout.write(f"\nRecipes to review ({len(result.checks)}):")
        for check in result.checks:
            label = _LABELS[check["kind"]]
            sold = "" if check["sold"] else " [not sold in Mesa]"
            if check["kind"] == "uncosted":
                detail = f"{check['supply']}: {', '.join(check['products'])}"
            elif check["kind"] == "weight":
                detail = (f"{check['product']}: {check['recipe']:g} g of {check['supply']}, "
                          f"the name says {check['named']} g")
            elif check["kind"] == "quantity":
                detail = (f"{check['product']}: {check['quantity']:g} {check['measure']} of "
                          f"{check['supply']}, the group usually {check['usual']:g}")
            else:
                detail = (f"{check['product']}: cost {check['cost']:,.0f} for a price of "
                          f"{check['price']:,.0f} ({check['pct']:.0f}%)")
            self.stdout.write(f"  - {label}{sold}. {detail}")
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("\nDry run: nothing was written."))
