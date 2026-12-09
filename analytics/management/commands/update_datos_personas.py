"""Fill people and bills in the master workbook's "Datos totales" (US58).

Reads the POS bill-level export (the "VENTAS ... .XLS" file) and writes, for
each operating day, the number of people (column F) and bills (column G).
Writes a copy "<name> (Mesa Personas).xlsx"; the original is never touched.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from analytics.unified_excel import UnifiedUpdateError, update_datos_personas
from sales.importers.tickets import TicketExportError, read_daily_covers


class Command(BaseCommand):
    help = "Fill 'Datos totales' people (F) and bills (G) from the POS bill export."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Path to the master .xlsx")
        parser.add_argument("--covers", required=True, help="The POS bill-level export")

    def handle(self, *args, **options):
        try:
            covers = read_daily_covers(Path(options["covers"]))
            summary = update_datos_personas(Path(options["file"]), covers)
        except (TicketExportError, UnifiedUpdateError) as exc:
            raise CommandError(str(exc)) from exc
        for warning in summary["warnings"]:
            self.stdout.write(self.style.WARNING(f"WARNING: {warning}"))
        for day in summary["missing"]:
            self.stdout.write(self.style.WARNING(f"  no row for {day}"))
        self.stdout.write(self.style.SUCCESS(
            f"{summary['filled']} days filled. Copy written to {summary['copy']}"
        ))
