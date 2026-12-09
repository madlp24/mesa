"""Turnout per operating day, read from the bill-level export (US41)."""
import datetime
from io import StringIO

import pytest
from django.core.management import call_command
from openpyxl import Workbook

from sales.importers.tickets import (
    TicketExportError,
    operating_day,
    parse_closed_at,
    read_daily_covers,
)
from sales.models import DailySummary


def _export(path, rows):
    """The POS export: a few title lines, then the header, then one row per bill."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=1, column=1, value="REPORTE DE VENTAS")
    for col, label in enumerate(
        ["FOLIO", "CIERRE", "NÚMERODEPERSONAS", "TOTALDEARTÍCULOS"], start=1
    ):
        ws.cell(row=5, column=col, value=label)
    for i, (closed, people) in enumerate(rows, start=6):
        ws.cell(row=i, column=1, value=f"FV{i}")
        ws.cell(row=i, column=2, value=closed)
        ws.cell(row=i, column=3, value=people)
    wb.save(path)
    return path


def test_a_bill_after_midnight_belongs_to_the_night_before():
    """The POS day runs 06:00 to 06:00."""
    late = parse_closed_at("3/01/2026 1:24:20 a. m.")
    early = parse_closed_at("2/01/2026 8:00:00 p. m.")

    assert operating_day(late) == datetime.date(2026, 1, 2)
    assert operating_day(early) == datetime.date(2026, 1, 2)


def test_six_in_the_morning_starts_the_new_day():
    assert operating_day(parse_closed_at("3/01/2026 6:30:00 a. m.")) == datetime.date(
        2026, 1, 3
    )


def test_bills_group_into_operating_days(tmp_path):
    path = _export(tmp_path / "ventas.xlsx", [
        ("2/01/2026 8:00:00 p. m.", 4),
        ("3/01/2026 1:30:00 a. m.", 2),   # still the 2nd
        ("3/01/2026 9:00:00 p. m.", 3),
    ])

    days = read_daily_covers(path)

    assert [(d.date, d.guests, d.accounts) for d in days] == [
        (datetime.date(2026, 1, 2), 6, 2),
        (datetime.date(2026, 1, 3), 3, 1),
    ]


def test_a_file_without_the_people_column_is_refused(tmp_path):
    wb = Workbook()
    wb.active.cell(row=1, column=1, value="otra cosa")
    path = tmp_path / "otro.xlsx"
    wb.save(path)

    with pytest.raises(TicketExportError, match="NÚMERODEPERSONAS"):
        read_daily_covers(path)


def test_it_reads_the_file_by_content_not_by_extension(tmp_path):
    """The POS names it .XLS though it is really an .xlsx."""
    real = _export(tmp_path / "real.xlsx", [("2/01/2026 8:00:00 p. m.", 4)])
    mislabelled = tmp_path / "VENTAS.XLS"
    mislabelled.write_bytes(real.read_bytes())

    assert read_daily_covers(mislabelled)[0].guests == 4


@pytest.mark.django_db
def test_importing_twice_updates_instead_of_duplicating(tmp_path, restaurant):
    path = _export(tmp_path / "ventas.xlsx", [("2/01/2026 8:00:00 p. m.", 4)])
    call_command("import_covers", "--file", str(path),
                 "--restaurant", restaurant.slug, stdout=StringIO())

    # A corrected export for the same day.
    _export(path, [("2/01/2026 8:00:00 p. m.", 4), ("2/01/2026 9:00:00 p. m.", 5)])
    call_command("import_covers", "--file", str(path),
                 "--restaurant", restaurant.slug, stdout=StringIO())

    covers = DailySummary.objects.get(restaurant=restaurant, date=datetime.date(2026, 1, 2))
    assert (covers.guests, covers.accounts) == (9, 2)
    assert DailySummary.objects.count() == 1


@pytest.mark.django_db
def test_party_size(restaurant):
    covers = DailySummary.objects.create(
        restaurant=restaurant, date=datetime.date(2026, 1, 2), guests=9, accounts=3
    )
    assert covers.party_size == 3

    empty = DailySummary.objects.create(
        restaurant=restaurant, date=datetime.date(2026, 1, 3), guests=0, accounts=0
    )
    assert empty.party_size is None


def _workbook(path, rows):
    """The owner's master workbook: turnout lives in "Datos totales"."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Datos totales "  # the real sheet carries a trailing space
    ws.cell(row=1, column=2, value="Fecha")
    for i, (when, guests, accounts) in enumerate(rows, start=2):
        ws.cell(row=i, column=2, value=when)
        ws.cell(row=i, column=6, value=guests)
        ws.cell(row=i, column=7, value=accounts)
    wb.save(path)
    return path


def test_the_workbook_carries_the_history():
    """Four years of turnout live in the sheet, not in the POS export."""
    import tempfile

    from sales.importers.tickets import read_covers_from_workbook

    with tempfile.TemporaryDirectory() as tmp:
        path = _workbook(f"{tmp}/master.xlsx", [
            (datetime.datetime(2022, 1, 6), 25, 7),
            (datetime.datetime(2026, 9, 27), 48, 17),
        ])
        days = read_covers_from_workbook(path)

    assert [(d.date, d.guests, d.accounts) for d in days] == [
        (datetime.date(2022, 1, 6), 25, 7),
        (datetime.date(2026, 9, 27), 48, 17),
    ]


def test_a_day_with_no_turnout_stays_unknown():
    """An empty cell must not become "nobody came"."""
    import tempfile

    from sales.importers.tickets import read_covers_from_workbook

    with tempfile.TemporaryDirectory() as tmp:
        path = _workbook(f"{tmp}/master.xlsx", [
            (datetime.datetime(2022, 1, 6), None, None),
            (datetime.datetime(2022, 1, 7), 0, 0),
            (datetime.datetime(2022, 1, 8), 10, 4),
        ])
        days = read_covers_from_workbook(path)

    assert [d.date for d in days] == [datetime.date(2022, 1, 8)]


# -- US58 ----------------------------------------------------------------------


@pytest.mark.django_db
def test_people_from_the_bill_export_keep_the_days_sales(tmp_path, restaurant):
    from decimal import Decimal

    DailySummary.objects.create(
        restaurant=restaurant, date=datetime.date(2026, 1, 2), guests=3, accounts=1,
        bar_sales=Decimal("500000"), bar_cost=Decimal("150000"),
        kitchen_sales=Decimal("900000"), kitchen_cost=Decimal("270000"),
    )
    path = _export(tmp_path / "ventas.xlsx", [("2/01/2026 8:00:00 p. m.", 4)])

    call_command("import_covers", "--file", str(path),
                 "--restaurant", restaurant.slug, stdout=StringIO())

    day = DailySummary.objects.get(restaurant=restaurant, date=datetime.date(2026, 1, 2))
    assert (day.guests, day.accounts) == (4, 1)
    assert (day.bar_sales, day.kitchen_cost) == (Decimal("500000.00"), Decimal("270000.00"))


def test_people_and_bills_are_written_into_datos_totales(tmp_path):
    from openpyxl import load_workbook

    from analytics.unified_excel import update_datos_personas

    master = Workbook()
    ws = master.active
    ws.title = "Datos totales "
    ws.cell(row=1, column=2, value="Fecha")
    ws.cell(row=2, column=2, value=datetime.datetime(2026, 1, 2))
    ws.cell(row=2, column=14, value=500000)
    master.save(tmp_path / "master.xlsx")
    export = _export(tmp_path / "ventas.xlsx", [
        ("2/01/2026 8:00:00 p. m.", 4), ("2/01/2026 9:00:00 p. m.", 2),
        ("3/01/2026 8:00:00 p. m.", 5),
    ])

    summary = update_datos_personas(tmp_path / "master.xlsx", read_daily_covers(export))

    copy = load_workbook(summary["copy"])["Datos totales "]
    assert (copy.cell(row=2, column=6).value, copy.cell(row=2, column=7).value) == (6, 2)
    assert copy.cell(row=2, column=14).value == 500000  # the sales are untouched
    assert summary["missing"] == ["2026-01-03"]


def test_the_export_keeps_the_hour_and_the_party_size(tmp_path):
    path = _export(tmp_path / "ventas.xlsx", [
        ("2/01/2026 2:10:00 p. m.", 2), ("2/01/2026 2:50:00 p. m.", 4),
        ("3/01/2026 1:05:00 a. m.", 2),  # after midnight: the night of the 2nd
    ])

    (day,) = read_daily_covers(path)

    assert day.by_hour == {"14": [6, 2], "1": [2, 1]}
    assert day.by_party_size == {"2": [2, 0], "4": [1, 0]}  # no SUBTOTAL column here


def test_the_export_keeps_every_bill(tmp_path):
    path = _export(tmp_path / "ventas.xlsx", [("2/01/2026 9:15:00 p. m.", 3)])

    (day,) = read_daily_covers(path)

    assert day.bills == [["FV6", "21:15", 3, 0, None]]
