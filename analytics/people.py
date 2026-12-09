"""Who came: people, bills and what each person left (US59).

Turnout is the other half of takings. A month can hold its sales on fewer
people spending more, and that reads as health until the regulars stop
coming; so people are compared with the **same weekdays a year earlier**
(364 days back, Monday against Monday), the way a restaurant's season runs.

Everything is read from :class:`sales.models.DailySummary`. Its money is
optional (the bill export carries people only), so spend per person is taken
over the days that know both, never people from one set of days divided into
takings from another.
"""
from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Max
from django.utils.dates import WEEKDAYS

from sales.models import DailySummary

YEAR = datetime.timedelta(days=364)
# The operating day runs 06:00 to 06:00: hours are listed in that order.
_HOUR_ORDER = list(range(6, 24)) + list(range(0, 6))
_LARGE_PARTY = 6  # 6 people and more share one bar


def latest_turnout_day(restaurant) -> datetime.date | None:
    return DailySummary.objects.filter(
        restaurant=restaurant, guests__gt=0
    ).aggregate(newest=Max("date"))["newest"]


def last_year(start: datetime.date, end: datetime.date) -> tuple[datetime.date, datetime.date]:
    return start - YEAR, end - YEAR


def _change(now, before) -> Decimal | None:
    if now is None or not before:
        return None
    return (Decimal(now) - Decimal(before)) / Decimal(before) * 100


@dataclass
class Turnout:
    days: int = 0
    people: int = 0
    bills: int = 0
    # Only over the days that know both people and takings.
    sales: Decimal = Decimal("0")
    people_with_sales: int = 0
    bills_with_sales: int = 0

    @property
    def per_bill(self) -> Decimal | None:
        return Decimal(self.people) / self.bills if self.bills else None

    @property
    def per_person(self) -> Decimal | None:
        return self.sales / self.people_with_sales if self.people_with_sales else None

    @property
    def per_check(self) -> Decimal | None:
        return self.sales / self.bills_with_sales if self.bills_with_sales else None

    @property
    def per_day(self) -> Decimal | None:
        return Decimal(self.people) / self.days if self.days else None

    def add(self, day: DailySummary) -> None:
        self.days += 1
        self.people += day.guests
        self.bills += day.accounts
        if day.sales is not None:
            self.sales += day.sales
            self.people_with_sales += day.guests
            self.bills_with_sales += day.accounts


def days_with_people(restaurant, start, end) -> list[DailySummary]:
    return list(
        DailySummary.objects.filter(
            restaurant=restaurant, date__range=(start, end), guests__gt=0
        ).order_by("date")
    )


def turnout(restaurant, start: datetime.date, end: datetime.date) -> Turnout:
    total = Turnout()
    for day in days_with_people(restaurant, start, end):
        total.add(day)
    return total


@dataclass
class Compared:
    """One figure now and a year earlier."""

    now: Turnout
    before: Turnout

    @property
    def people(self) -> Decimal | None:
        return _change(self.now.people, self.before.people)

    @property
    def bills(self) -> Decimal | None:
        return _change(self.now.bills, self.before.bills)

    @property
    def per_person(self) -> Decimal | None:
        return _change(self.now.per_person, self.before.per_person)

    @property
    def per_bill(self) -> Decimal | None:
        """Change in people per bill, in people (not %): 2.65 -> 2.05 is -0.6."""
        if self.now.per_bill is None or self.before.per_bill is None:
            return None
        return self.now.per_bill - self.before.per_bill


@dataclass
class Row:
    label: str
    people: int
    share: Decimal
    bills: int = 0
    before: int | None = None  # the same thing a year earlier


@dataclass
class MonthRow:
    month: datetime.date
    now: Turnout
    before: Turnout

    @property
    def change(self) -> Decimal | None:
        return _change(self.now.people, self.before.people)

    @property
    def per_person_change(self) -> Decimal | None:
        return _change(self.now.per_person, self.before.per_person)


def _share(part, whole) -> Decimal:
    return Decimal(part) / whole * 100 if whole else Decimal("0")


def _hours(days) -> list[Row]:
    people, bills = defaultdict(int), defaultdict(int)
    for day in days:
        for hour, (guests, count) in (day.by_hour or {}).items():
            people[int(hour)] += guests
            bills[int(hour)] += count
    whole = sum(people.values())
    return [
        Row(f"{h:02d}:00", people[h], _share(people[h], whole), bills[h])
        for h in _HOUR_ORDER
        if bills.get(h)
    ]


def _parties(days):
    """(people at the table, bills, subtotal) for every party size seen."""
    for day in days:
        for size, value in (day.by_party_size or {}).items():
            bills, subtotal = value if isinstance(value, list) else (value, 0)
            yield int(size), bills, subtotal


def _size_counts(days) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for size, bills, _ in _parties(days):
        if size <= 0:
            continue
        key = f"{_LARGE_PARTY}+" if size >= _LARGE_PARTY else str(size)
        counts[key] += bills
    return counts


# A bill "for one" that costs this many times what one person spends at the
# other tables is a table whose people were never typed in.
_SUSPECT_FACTOR = Decimal("1.5")
_SUSPECT_SHARE = Decimal("20")  # % of the bills, before it is worth a warning


@dataclass
class Recording:
    """Whether the people on the bills look typed in, or left at the default.

    The POS opens every bill for one person; a waiter who does not change it
    turns a table of four into one. Bills for one that are worth what a whole
    table spends give it away. ``estimated`` re-counts those bills at what a
    person spends at the tables that were typed in -- an estimate, said so.
    """

    bills: int = 0
    singles: int = 0
    singles_value: Decimal = Decimal("0")
    table_people: int = 0
    table_value: Decimal = Decimal("0")
    people: int = 0

    @property
    def single_share(self) -> Decimal:
        return _share(self.singles, self.bills)

    @property
    def per_single(self) -> Decimal | None:
        return self.singles_value / self.singles if self.singles and self.singles_value else None

    @property
    def per_person_at_tables(self) -> Decimal | None:
        return self.table_value / self.table_people if self.table_people and self.table_value else None

    @property
    def suspect(self) -> bool:
        if self.per_single is None or self.per_person_at_tables is None:
            return False
        return (
            self.single_share >= _SUSPECT_SHARE
            and self.per_single >= self.per_person_at_tables * _SUSPECT_FACTOR
        )

    @property
    def estimated(self) -> int | None:
        if not self.suspect:
            return None
        recounted = self.singles_value / self.per_person_at_tables
        return self.people - self.singles + max(round(recounted), self.singles)


def recording(days) -> Recording:
    check = Recording()
    for size, bills, subtotal in _parties(days):
        check.bills += bills
        check.people += size * bills
        if size == 1:
            check.singles += bills
            check.singles_value += Decimal(subtotal)
        elif size > 1:
            check.table_people += size * bills
            check.table_value += Decimal(subtotal)
    return check


def _sizes(days, days_before) -> list[Row]:
    now, before = _size_counts(days), _size_counts(days_before)
    whole, whole_before = sum(now.values()), sum(before.values())
    labels = [str(n) for n in range(1, _LARGE_PARTY)] + [f"{_LARGE_PARTY}+"]
    return [
        Row(
            label, now.get(label, 0), _share(now.get(label, 0), whole), now.get(label, 0),
            before=round(_share(before.get(label, 0), whole_before)) if whole_before else None,
        )
        for label in labels
        if now.get(label) or before.get(label)
    ]


def _weekdays(days, days_before) -> list[Row]:
    def average(rows):
        total, count = defaultdict(int), defaultdict(int)
        for day in rows:
            total[day.date.weekday()] += day.guests
            count[day.date.weekday()] += 1
        return {w: round(total[w] / count[w]) for w in total}

    now, before = average(days), average(days_before)
    whole = sum(now.values())
    return [
        Row(str(WEEKDAYS[w]), now.get(w, 0), _share(now.get(w, 0), whole), before=before.get(w))
        for w in range(7)
        if w in now or w in before
    ]


def _months(restaurant, end: datetime.date, count: int = 12) -> list[MonthRow]:
    first = end.replace(day=1)
    for _ in range(count - 1):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    rows: dict[datetime.date, MonthRow] = {}
    for day in days_with_people(restaurant, first - YEAR - datetime.timedelta(days=31), end):
        month = day.date.replace(day=1)
        if month >= first:
            rows.setdefault(month, MonthRow(month, Turnout(), Turnout())).now.add(day)
    # A year earlier, by the same days of the month (364 days keeps weekdays,
    # so the month is read by calendar instead: November against November).
    for day in days_with_people(restaurant, first.replace(year=first.year - 1), end.replace(year=end.year - 1)):
        month = day.date.replace(year=day.date.year + 1, day=1)
        if month in rows and (month != end.replace(day=1) or day.date.day <= end.day):
            rows[month].before.add(day)
    return [rows[m] for m in sorted(rows, reverse=True)]


def _series(days, days_before, start, end) -> dict:
    """People per day (short windows) or per week, now and a year earlier."""
    weekly = (end - start).days > 45

    def bucket(date: datetime.date) -> datetime.date:
        return date - datetime.timedelta(days=date.weekday()) if weekly else date

    now, before = defaultdict(int), defaultdict(int)
    for day in days:
        now[bucket(day.date)] += day.guests
    for day in days_before:
        before[bucket(day.date + YEAR)] += day.guests
    labels = []
    cursor = bucket(start)
    while cursor <= end:
        labels.append(cursor)
        cursor += datetime.timedelta(days=7 if weekly else 1)
    return {
        "grain": "week" if weekly else "day",
        "labels": [d.isoformat() for d in labels],
        "now": [now.get(d) for d in labels],
        "before": [before.get(d) for d in labels],
    }


# A bill whose people do not fit what it spent, measured against what one
# person spends at the tables of two or more in the same period (US60).
_UNDER_FACTOR = 3   # one person (or none) spending what three or more spend
_OVER_FACTOR = 4    # three or more people spending what a quarter of one does
UNDER, OVER = "under", "over"


@dataclass(frozen=True)
class OddBill:
    date: datetime.date
    folio: str
    time: str
    people: int
    subtotal: int
    kind: str      # UNDER: more people than typed; OVER: fewer
    suggested: int  # the people what it spent suggests

    @property
    def gap(self) -> int:
        return abs(self.suggested - self.people)


def spend_per_person(days) -> Decimal | None:
    """What one person usually spends: the median over the tables of two or more.

    The median, because the bills being judged must not move the yardstick.
    """
    values = sorted(
        Decimal(b[3]) / b[2]
        for day in days for b in (day.bills or [])
        if b[2] >= 2 and b[3] > 0
    )
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def odd_bills(days, per_person: Decimal | None = None) -> list[OddBill]:
    """Bills whose number of people looks wrong, biggest gap first.

    The POS keeps the number of people a waiter types; the money says how many
    actually ate. Items are no help: cuts sold by the gram count every gram.
    """
    bills = [(day.date, b) for day in days for b in (day.bills or [])]
    if per_person is None:
        per_person = spend_per_person(days)
    if not per_person:
        return []
    odd = []
    for date, (folio, time, people, subtotal, *_rest) in bills:
        suggested = max(1, round(Decimal(subtotal) / per_person))
        if people <= 1 and subtotal and subtotal >= per_person * _UNDER_FACTOR:
            odd.append(OddBill(date, folio, time, people, subtotal, UNDER, suggested))
        elif people >= 3 and subtotal / people <= per_person / _OVER_FACTOR:
            odd.append(OddBill(date, folio, time, people, subtotal, OVER, suggested))
    odd.sort(key=lambda b: (b.gap, b.subtotal), reverse=True)
    return odd


@dataclass
class PeopleReport:
    start: datetime.date
    end: datetime.date
    compared: Compared
    hours: list[Row] = field(default_factory=list)
    sizes: list[Row] = field(default_factory=list)
    weekdays: list[Row] = field(default_factory=list)
    months: list[MonthRow] = field(default_factory=list)
    series: dict = field(default_factory=dict)
    detail_days: int = 0  # days carrying hour/party detail
    recording: Recording = field(default_factory=Recording)
    odd: list[OddBill] = field(default_factory=list)

    @property
    def peak_hour(self) -> Row | None:
        return max(self.hours, key=lambda r: r.people, default=None)

    @property
    def busiest_day(self) -> Row | None:
        return max(self.weekdays, key=lambda r: r.people, default=None)


def people_report(restaurant, start: datetime.date, end: datetime.date) -> PeopleReport:
    days = days_with_people(restaurant, start, end)
    days_before = days_with_people(restaurant, *last_year(start, end))
    now, before = Turnout(), Turnout()
    for day in days:
        now.add(day)
    for day in days_before:
        before.add(day)
    detailed = [d for d in days if d.by_hour]
    return PeopleReport(
        start=start,
        end=end,
        compared=Compared(now, before),
        hours=_hours(detailed),
        sizes=_sizes(detailed, [d for d in days_before if d.by_party_size]),
        weekdays=_weekdays(days, days_before),
        months=_months(restaurant, end),
        series=_series(days, days_before, start, end),
        detail_days=len(detailed),
        recording=recording(detailed),
        odd=odd_bills(detailed),
    )
