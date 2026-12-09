"""Load the packages and extras the WhatsApp bot quotes with (US61).

The figures come from a reviewed data file, not from this code: prices are the
owner's to set, and a number typed into a command would be one more place for
them to go stale. Run it again after editing the file -- everything is matched
by code, so nothing is doubled.
"""
import json
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from quotes.models import Availability, Course, MenuItem, Package, QuoteRules
from tenants.utils import resolve_restaurant

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "data" / "bot_catalog_345.json"


class Command(BaseCommand):
    help = "Load the bot's packages, extras and quoting rules from a JSON file."

    def add_arguments(self, parser):
        parser.add_argument("--restaurant", help="Restaurant slug")
        parser.add_argument("--file", default=str(DEFAULT_FILE))
        parser.add_argument("--dry-run", action="store_true", help="Show, change nothing")

    def handle(self, *args, **options):
        restaurant = resolve_restaurant(options["restaurant"])
        try:
            data = json.loads(Path(options["file"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Cannot read {options['file']}: {exc}") from exc

        with transaction.atomic():
            for position, row in enumerate(data.get("packages", [])):
                _, created = Package.objects.update_or_create(
                    restaurant=restaurant, code=row["code"],
                    defaults=dict(
                        name=row["name"], description=row.get("description", ""),
                        price_per_guest=Decimal(row["price_per_guest"]),
                        minimum_guests=row.get("minimum_guests", 1),
                        child_discount=Decimal(row.get("child_discount", 0)),
                        position=position, is_active=True,
                    ),
                )
                self._say(created, f"package {row['code']}: {row['price_per_guest']}")

            for row in data.get("items", []):
                self._item(restaurant, row)

            rules = data.get("rules")
            if rules:
                minimum = rules.get("event_minimum_per_guest")
                QuoteRules.objects.update_or_create(
                    restaurant=restaurant,
                    defaults=dict(
                        event_minimum_per_guest=None if minimum is None else Decimal(minimum),
                        payment_terms=rules.get("payment_terms", ""),
                    ),
                )
                self.stdout.write(f"rules: event minimum {minimum}")

            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write("Dry run: nothing was saved.")

    def _item(self, restaurant, row) -> None:
        if row["course"] not in Course.values:
            raise CommandError(f"Unknown course '{row['course']}' on {row['code']}")
        on_request = bool(row.get("on_request"))
        values = dict(
            course=row["course"],
            # On request means no price at all. Zero keeps it out of anything
            # that picks dishes by price; the flag is what says why.
            price=Decimal(0) if on_request else Decimal(row["price"]),
            on_request=on_request, open_price=bool(row.get("open_price")),
            is_active=True,
        )
        item = MenuItem.objects.filter(restaurant=restaurant, code=row["code"]).first()
        if item is not None:
            for name, value in values.items():
                setattr(item, name, value)
            item.save()
            self._say(False, f"item {row['code']}")
            return

        # The dining room may already list the same drink at its own price.
        # That one is left alone: these are the prices for a grill away.
        name = row["name"]
        if MenuItem.objects.filter(restaurant=restaurant, name=name).exists():
            name = f"{name} (asado)"
        MenuItem.objects.create(
            restaurant=restaurant, code=row["code"], name=name,
            availability=Availability.OFF_SITE, **values,
        )
        self._say(True, f"item {row['code']}: {name}")

    def _say(self, created: bool, text: str) -> None:
        self.stdout.write(f"{'created' if created else 'updated'} {text}")
