"""Start the single CA- sequence shared by Mesa and the WhatsApp bot (US62).

Run once, the day the bot switches to blocks. ``--bot-last`` is the last folio
the bot numbered on its own; the sequence starts past it, and past every
number Mesa already holds, whichever is higher. From then on manual quotes
leave the CA-1xx series and continue the common one.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from quotes import numbering
from tenants.utils import resolve_restaurant


class Command(BaseCommand):
    help = "Start the single quote sequence past the bot's last folio."

    def add_arguments(self, parser):
        parser.add_argument("--restaurant", help="Restaurant slug")
        parser.add_argument("--bot-last", type=int, required=True,
                            help="Last folio number the bot issued on its own, e.g. 1166")
        parser.add_argument("--dry-run", action="store_true", help="Show, change nothing")

    def handle(self, *args, **options):
        restaurant = resolve_restaurant(options["restaurant"])
        with transaction.atomic():
            try:
                counter = numbering.start(restaurant, options["bot_last"])
            except numbering.AlreadyStarted as exc:
                raise CommandError(f"{restaurant.name} already has a single sequence.") from exc
            self.stdout.write(
                f"{restaurant.name}: sequence starts after CA-{counter.started_after}; "
                f"the next manual quote or block begins at CA-{counter.last + 1}."
            )
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write("Dry run: nothing was saved.")
