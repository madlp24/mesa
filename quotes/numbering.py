"""Quote numbers: one CA- sequence for the house and the WhatsApp bot (US62).

Before the sequence starts, the bot keeps its own counter (CA-1001 on) and a
manual quote continues the manual series, skipping the bot's folios. Once it
starts, every number -- a manual quote, a block handed to the bot -- comes off
one counter that only ever goes up, under a row lock so two requests at the
same moment never get the same number.

Folios that are not numbers (``CA-PRUEBA``, the bot's ``CA-C<n>`` fallback
series for when its block runs out with Mesa down) are outside the sequence:
they neither move it nor are checked against it.
"""
from __future__ import annotations

from django.db import transaction
from django.db.models import Q

from .models import FolioBlock, FolioCounter, Quote, Source

PREFIX = "CA-"
#: The manual series' first number, from the quotes the house sent by hand.
FIRST_MANUAL = 119
#: Most numbers one block may take, so a bug cannot burn a thousand of them.
MAX_BLOCK = 100


class NotStarted(Exception):
    """Blocks only exist once the single sequence has started."""


class AlreadyStarted(Exception):
    pass


def number_of(folio: str) -> int | None:
    """The sequence number in ``folio``, or ``None`` if it is not one."""
    if not folio.startswith(PREFIX):
        return None
    tail = folio[len(PREFIX):]
    return int(tail) if tail.isdigit() else None


def _numbers(quotes) -> list[int]:
    return [n for n in map(number_of, quotes.values_list("number", flat=True)) if n is not None]


def next_number(restaurant) -> str:
    """The number for a new manual quote."""
    with transaction.atomic():
        counter = FolioCounter.objects.select_for_update().filter(restaurant=restaurant).first()
        if counter is not None:
            counter.last += 1
            counter.save(update_fields=["last"])
            return f"{PREFIX}{counter.last}"
    # Not started: continue the manual series. Counting the bot's folios here
    # would send the next manual quote onto the bot's range.
    manual = _numbers(Quote.objects.filter(restaurant=restaurant).exclude(source=Source.BOT))
    return f"{PREFIX}{max(manual) + 1}" if manual else f"{PREFIX}{FIRST_MANUAL}"


@transaction.atomic
def start(restaurant, bot_last: int) -> FolioCounter:
    """Start the single sequence past everything issued so far.

    ``bot_last`` is the last folio the bot numbered on its own. It may never
    have reached Mesa, so it is taken on trust and only ever pushes the start
    up, never down below a number Mesa already holds.
    """
    if FolioCounter.objects.filter(restaurant=restaurant).exists():
        raise AlreadyStarted(restaurant)
    held = _numbers(Quote.objects.filter(restaurant=restaurant))
    last = max([bot_last, *held])
    return FolioCounter.objects.create(restaurant=restaurant, last=last, started_after=last)


def reserve_block(restaurant, size: int, requested_by: str = "") -> FolioBlock:
    """Set aside ``size`` consecutive numbers for the bot."""
    with transaction.atomic():
        counter = FolioCounter.objects.select_for_update().filter(restaurant=restaurant).first()
        if counter is None:
            raise NotStarted(restaurant)
        first = counter.last + 1
        counter.last += size
        counter.save(update_fields=["last"])
        return FolioBlock.objects.create(
            restaurant=restaurant, first=first, last=counter.last, requested_by=requested_by
        )


def bot_folio_error(restaurant, folio: str) -> str | None:
    """Why the bot may not register ``folio``, or ``None`` when it may.

    Before the sequence starts the bot's own numbers are the rule. After, a
    number past the start must sit inside a block set aside for the bot: any
    other was issued to a manual quote, or never issued at all.
    """
    number = number_of(folio)
    if number is None:
        return None
    counter = FolioCounter.objects.filter(restaurant=restaurant).first()
    if counter is None or number <= counter.started_after:
        return None
    if FolioBlock.objects.filter(restaurant=restaurant, first__lte=number, last__gte=number).exists():
        return None
    return "Ese folio no esta en ningun bloque apartado para el bot."


def missing(restaurant, limit: int = 500) -> dict:
    """Bot folios Mesa never received, so a quote that got lost shows up.

    Two kinds, because they mean different things: a number in a block and
    not registered (set aside, maybe a PDF that never went out); and a gap in
    the bot's own series from before the switch.
    """
    registered = set(_numbers(Quote.objects.filter(restaurant=restaurant, source=Source.BOT)))
    counter = FolioCounter.objects.filter(restaurant=restaurant).first()

    blocks = []
    for block in FolioBlock.objects.filter(restaurant=restaurant):
        absent = [n for n in range(block.first, block.last + 1) if n not in registered]
        blocks.append({
            "desde": f"{PREFIX}{block.first}",
            "hasta": f"{PREFIX}{block.last}",
            "sin_registrar": [f"{PREFIX}{n}" for n in absent[:limit]],
            "cantidad_sin_registrar": len(absent),
        })

    own = sorted(
        n for n in registered if counter is None or n <= counter.started_after
    )
    gaps: list[int] = []
    if own:
        manual = set(_numbers(
            Quote.objects.filter(restaurant=restaurant).filter(~Q(source=Source.BOT))
        ))
        gaps = [n for n in range(own[0], own[-1] + 1) if n not in registered and n not in manual]
    return {
        "secuencia_unica": counter is not None,
        "inicio_secuencia": f"{PREFIX}{counter.started_after}" if counter else None,
        "bloques": blocks,
        "serie_propia_del_bot": {
            "desde": f"{PREFIX}{own[0]}" if own else None,
            "hasta": f"{PREFIX}{own[-1]}" if own else None,
            "sin_registrar": [f"{PREFIX}{n}" for n in gaps[:limit]],
            "cantidad_sin_registrar": len(gaps),
        },
    }
