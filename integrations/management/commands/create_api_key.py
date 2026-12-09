"""Issue an API key for a restaurant. The key is printed once and never again."""
from django.core.management.base import BaseCommand

from integrations.models import ApiKey
from tenants.utils import resolve_restaurant


class Command(BaseCommand):
    help = "Issue an API key for an outside system (the WhatsApp bot)."

    def add_arguments(self, parser):
        parser.add_argument("--restaurant", help="Restaurant slug")
        parser.add_argument("--name", default="WhatsApp bot", help="Who will use the key")

    def handle(self, *args, **options):
        restaurant = resolve_restaurant(options["restaurant"])
        key, raw = ApiKey.issue(restaurant, options["name"])
        self.stderr.write(
            f"Key '{key.name}' for {restaurant.name}. Only its hash is stored: "
            "copy it now, it cannot be shown again."
        )
        # Alone on stdout, so it can go straight into a credential store
        # without passing through a log or a chat.
        self.stdout.write(raw)
