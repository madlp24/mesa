"""People, bills and what each person left, against a year earlier (US59)."""
import datetime
from decimal import Decimal

import pytest
from django.urls import reverse

from alerts.engine import build_report
from analytics.people import people_report, recording
from sales.models import DailySummary

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 11, 4)  # a Wednesday
LAST_YEAR = DAY - datetime.timedelta(days=364)  # the Wednesday a year earlier


def _day(restaurant, date, guests, bills, sales=None, sizes=None, hours=None):
    return DailySummary.objects.create(
        restaurant=restaurant, date=date, guests=guests, accounts=bills,
        bar_sales=sales, kitchen_sales=Decimal("0") if sales is not None else None,
        by_party_size=sizes or {}, by_hour=hours or {},
    )


def test_people_are_compared_with_the_same_weekday_a_year_earlier(restaurant):
    _day(restaurant, DAY, 40, 20, Decimal("8000000"), hours={"14": [30, 14], "21": [10, 6]})
    _day(restaurant, LAST_YEAR, 50, 20, Decimal("8000000"))
    _day(restaurant, LAST_YEAR - datetime.timedelta(days=1), 99, 30)  # outside

    report = people_report(restaurant, DAY, DAY)

    c = report.compared
    assert (c.now.people, c.before.people) == (40, 50)
    assert c.people == Decimal("-20")
    assert c.bills == 0
    assert c.per_person == Decimal("25")  # 200.000 against 160.000 a person
    assert c.per_bill == Decimal("-0.5")
    assert [(h.label, h.people, h.bills) for h in report.hours] == [("14:00", 30, 14), ("21:00", 10, 6)]
    assert report.peak_hour.label == "14:00"


def test_spend_per_person_only_counts_days_that_know_their_sales(restaurant):
    _day(restaurant, DAY, 40, 20, Decimal("8000000"))
    _day(restaurant, DAY + datetime.timedelta(days=1), 60, 25)  # people only

    report = people_report(restaurant, DAY, DAY + datetime.timedelta(days=1))

    assert report.compared.now.people == 100
    assert report.compared.now.per_person == Decimal("200000")


def test_bills_for_one_that_spend_like_a_table_are_flagged(restaurant):
    # 10 bills "for one" at 300.000 each, while people at the typed-in tables
    # spend 100.000: those were tables of about three.
    days = [_day(restaurant, DAY, 30, 20, sizes={
        "1": [10, 3000000], "2": [10, 2000000],
    })]

    check = recording(days)

    assert check.single_share == Decimal("50")
    assert check.per_single == Decimal("300000")
    assert check.per_person_at_tables == Decimal("100000")
    assert check.suspect
    assert check.estimated == 50  # 20 at the tables of two, 30 recounted


def test_real_parties_of_one_are_not_flagged(restaurant):
    days = [_day(restaurant, DAY, 30, 20, sizes={"1": [10, 1000000], "2": [10, 2000000]})]

    assert not recording(days).suspect


def test_the_page_ends_on_the_newest_day_with_people(logged_client, restaurant):
    _day(restaurant, DAY, 40, 20, Decimal("8000000"), sizes={"2": [20, 8000000]})
    _day(restaurant, LAST_YEAR, 50, 20, Decimal("8000000"))

    response = logged_client.get(reverse("analytics:people"))

    assert response.status_code == 200
    report = response.context["report"]
    assert report.end == DAY
    assert report.compared.now.people == 40
    assert [m.month for m in report.months][0] == DAY.replace(day=1)


def test_the_page_without_people_says_where_they_come_from(logged_client):
    response = logged_client.get(reverse("analytics:people"))

    assert response.status_code == 200
    assert response.context["report"] is None


def test_the_alert_flags_a_fall_in_people(restaurant):
    from catalog.models import Category, Product
    from sales.models import Sale, SaleItem

    product = Product.objects.create(
        restaurant=restaurant, sku="1", name="Picanha",
        category=Category.objects.create(restaurant=restaurant, name="Cortes"),
        cost_price=Decimal("30000"), sale_price=Decimal("90000"),
    )
    sale = Sale.objects.create(
        restaurant=restaurant, external_id="x", total=Decimal("90000"),
        occurred_at=datetime.datetime(2026, 11, 4, 12, tzinfo=datetime.timezone.utc),
    )
    SaleItem.objects.create(sale=sale, product=product, quantity=1,
                            unit_price=Decimal("90000"), unit_cost=Decimal("30000"))
    for offset in range(7):
        _day(restaurant, DAY - datetime.timedelta(days=offset), 20, 10)
        _day(restaurant, LAST_YEAR - datetime.timedelta(days=offset), 30, 11)

    report = build_report(restaurant, today=DAY + datetime.timedelta(days=1))

    t = report.turnout
    assert (t.compared.now.people, t.compared.before.people) == (140, 210)
    assert t.falling  # people -33%, past the 15% default
    assert report.count >= 1
