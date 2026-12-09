"""Event quotes built from the restaurant's own catalog.

A quote is what the client sees; a ``catalog.Product`` is what the POS sells.
They are not the same thing: the POS calls a dish ``CROQUETAS DE LOMO AHUMADO
*4U`` while the proposal has to read "Croquetas de lomo ahumado" with a line of
description under it. ``MenuItem`` is that presentation layer, and its link to a
product is what lets a quote know its own cost.
"""
from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

#: Impuesto al consumo. Menu and quote prices are quoted with it already inside;
#: the POS stores ``sale_price`` net of it.
TAX_RATE = Decimal("0.08")

#: Suggested tip, applied over the pre-tax base (not over the taxed price).
DEFAULT_TIP_RATE = Decimal("0.10")

ZERO = Decimal(0)


class Venue(models.TextChoices):
    """Where the event happens, which is what decides how it is quoted."""

    IN_HOUSE = "in_house", _("At the restaurant")
    OFF_SITE = "off_site", _("Event away from the restaurant")
    GRILL = "grill", _("Grill away from the restaurant")


class Availability(models.TextChoices):
    """Where a dish can be served.

    A grill taken to a client's finca cooks longaniza and morcilla; the dining
    room serves nigiris and carpaccio. Quoting one from the other's list is how
    a quote goes out wrong, so each item says where it belongs.
    """

    BOTH = "both", _("Anywhere")
    IN_HOUSE = "in_house", _("At the restaurant only")
    OFF_SITE = "off_site", _("Away from the restaurant only")


class Course(models.TextChoices):
    STARTERS = "starters", _("Starters")
    MAINS = "mains", _("Mains")
    SIDES = "sides", _("Sides")
    DESSERTS = "desserts", _("Desserts")
    ALCOHOL = "alcohol", _("Alcoholic drinks")
    SOFT = "soft", _("Soft drinks")
    #: Staff, rentals, transport. Never a dish, always billed on top.
    SERVICE = "service", _("Services")
    OTHER = "other", _("Other")


class Source(models.TextChoices):
    """Who wrote the quote: someone in Mesa, or the WhatsApp bot (US61)."""

    MANUAL = "manual", _("Made in Mesa")
    BOT = "bot", _("WhatsApp bot")


class PricingMode(models.TextChoices):
    CONSUMPTION = "consumption", _("By consumption")
    PER_GUEST = "per_guest", _("Price per guest")


class MenuItem(models.Model):
    """A dish or drink as it appears on a quote, priced tax-inclusive.

    ``product`` is the POS product this item is served from — the only source of
    cost. ``product_units`` bridges the two when their units differ: a menu item
    sold by the kilo whose product is a 420 g portion consumes 1000/420 units.
    """

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="menu_items"
    )
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    course = models.CharField(max_length=20, choices=Course.choices, default=Course.STARTERS)
    price = models.DecimalField(
        max_digits=12, decimal_places=2, help_text=_("Quoted price, tax included")
    )
    servings = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal(1),
        help_text=_("How many guests one unit serves"),
    )
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="menu_items",
    )
    product_units = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal(1),
        help_text=_("Product units consumed by one unit of this item"),
    )
    #: For what the POS never sells: a cook's shift, a grill on loan, a dish
    #: cooked only at events. Without it these carry no cost, and every quote
    #: that uses them reports no margin at all.
    manual_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Cost of one unit, for what the POS does not sell"),
    )
    availability = models.CharField(
        max_length=20, choices=Availability.choices, default=Availability.BOTH
    )
    is_active = models.BooleanField(default=True)
    #: The name an outside system asks for this item by (US61). A name can be
    #: reworded; a code cannot, or the bot would stop finding its own flete.
    #: Only items carrying one are published through the API, so the dining
    #: room's whole menu does not leave with it.
    code = models.SlugField(max_length=60, blank=True)
    #: Named but never priced on the spot: the house quotes it case by case.
    #: A flag rather than a price of zero, which would read as free.
    on_request = models.BooleanField(default=False)
    #: The listed price is a starting point the team may move -- the flete to
    #: a finca outside the usual zone -- so a different figure is not an error.
    open_price = models.BooleanField(default=False)

    class Meta:
        ordering = ["course", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "name"], name="unique_menu_item_per_restaurant"
            ),
            models.UniqueConstraint(
                fields=["restaurant", "code"],
                condition=~models.Q(code=""),
                name="unique_menu_item_code_per_restaurant",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def unit_cost(self) -> Decimal | None:
        """Cost of one unit, or ``None`` when it is not known.

        The product is believed first -- its recipe, when it has one, else the
        cost the POS reported -- since that moves with what is actually being
        bought; a cost typed by hand covers what the POS never sells.
        Absent both, the cost is unknown -- not zero, which would quietly
        inflate the margin of every quote that used the item.
        """
        if self.product_id is not None:
            cost = self.product.effective_cost
            if cost is not None and cost > ZERO:
                return cost * self.product_units
        return self.manual_cost

    @property
    def is_mapped(self) -> bool:
        return self.product_id is not None

    @property
    def is_costed(self) -> bool:
        """Whether a quote using this item can report a margin."""
        return self.unit_cost is not None

    @classmethod
    def for_venue(cls, restaurant, off_site: bool):
        """The items that can be served at this kind of event."""
        allowed = [Availability.BOTH,
                   Availability.OFF_SITE if off_site else Availability.IN_HOUSE]
        return cls.objects.filter(
            restaurant=restaurant, is_active=True, availability__in=allowed
        )


class Package(models.Model):
    """A closed offer sold per guest: the grill packages the bot quotes (US61).

    Not a menu composed from a budget -- a fixed thing with a name, a price and
    its own rules. The price lives here and nowhere else: the bot reads it.
    """

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="packages"
    )
    code = models.SlugField(max_length=60)
    name = models.CharField(max_length=200)
    description = models.TextField(
        blank=True, help_text=_("What it includes, as the client reads it")
    )
    price_per_guest = models.DecimalField(
        max_digits=12, decimal_places=2, help_text=_("Per adult, tax included")
    )
    minimum_guests = models.PositiveIntegerField(
        default=1, help_text=_("Guests charged at least, whoever turns up")
    )
    child_discount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO,
        help_text=_("Taken off the adult price for each child"),
    )
    venue = models.CharField(max_length=20, choices=Venue.choices, default=Venue.GRILL)
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "price_per_guest"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "code"], name="unique_package_code_per_restaurant"
            )
        ]

    def __str__(self):
        return self.name


class QuoteRules(models.Model):
    """The house's quoting rules an outside system has to respect (US61)."""

    restaurant = models.OneToOneField(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="quote_rules"
    )
    #: The least an event at the restaurant is quoted at, per guest. Blank
    #: means there is no floor, not a floor of zero.
    event_minimum_per_guest = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    payment_terms = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name_plural = "quote rules"

    def __str__(self):
        return f"Quote rules - {self.restaurant}"


class Quote(models.Model):
    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="quotes"
    )
    number = models.CharField(max_length=30)
    #: The bot numbers its own quotes for now, so the manual series has to be
    #: able to tell the two apart or it would jump onto the bot's range.
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)
    client_name = models.CharField(max_length=200, blank=True)
    concept = models.CharField(max_length=200, blank=True)
    event_date = models.DateField(null=True, blank=True)
    guests = models.PositiveIntegerField(default=1)
    days = models.PositiveIntegerField(
        default=1, help_text=_("Dates the event runs over, each one served in full")
    )
    venue = models.CharField(max_length=20, choices=Venue.choices, default=Venue.IN_HOUSE)
    #: Events are agreed at a figure per head, not totted up dish by dish. Every
    #: quote the house has actually sent works that way, so a new one starts there.
    pricing_mode = models.CharField(
        max_length=20, choices=PricingMode.choices, default=PricingMode.PER_GUEST
    )
    price_per_guest = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    payment_terms = models.CharField(max_length=200, blank=True)
    #: Conditions the client has to read: what a package includes, what is
    #: contingent on accepting another quote, what the restaurant brings.
    notes = models.TextField(blank=True)
    #: Off, the menu prints as a list of dishes. A corporate client agreeing a
    #: price per head is buying the menu, not counting the portions behind it.
    show_quantities = models.BooleanField(default=True)
    tip_rate = models.DecimalField(max_digits=4, decimal_places=3, default=DEFAULT_TIP_RATE)
    charges_tip = models.BooleanField(default=True)
    #: Some clients negotiate a net ticket: the agreed figure is what the house
    #: keeps, and the tax rides on top of it instead of being carved out of it.
    prices_are_net = models.BooleanField(
        default=False, verbose_name=_("Prices do not include the consumption tax")
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "number"], name="unique_quote_number_per_restaurant"
            )
        ]

    def __str__(self):
        return f"{self.number} - {self.client_name or _('No client')}"

    # -- what the client pays -------------------------------------------------

    @property
    def is_off_site(self) -> bool:
        return self.venue in (Venue.OFF_SITE, Venue.GRILL)

    @property
    def food_lines(self):
        """What is served. Add-ons are charges, not dishes."""
        return [line for line in self.lines.all() if not line.add_on]

    @property
    def add_on_lines(self):
        return [line for line in self.lines.all() if line.add_on]

    @property
    def charged_add_ons(self):
        """Add-ons that move money, and so belong in the totals."""
        return [line for line in self.add_on_lines if line.line_total]

    @property
    def included_lines(self):
        """Add-ons priced at nothing: what the quote throws in.

        The house has always written these as a list -- "Personal: 5 cocineros,
        8 meseros" -- so they print with the menu, not with the money.
        """
        return [line for line in self.add_on_lines if not line.line_total]

    @property
    def lines_total(self) -> Decimal:
        return sum((line.line_total for line in self.food_lines), ZERO)

    @property
    def add_ons_total(self) -> Decimal:
        return sum((line.line_total for line in self.add_on_lines), ZERO)

    @property
    def subtotal(self) -> Decimal:
        """What the quote charges before the tip, tax already inside.

        A two-day event is served twice, so everything scales by ``days`` --
        the ``DÍAS`` column the spreadsheet used to carry.
        """
        base = (
            self.price_per_guest * self.guests
            if self.pricing_mode == PricingMode.PER_GUEST
            else self.lines_total
        )
        charged = base * self.days + self.add_ons_total
        # A net ticket is quoted before tax, so the tax is added on top of it
        # rather than carved out of it. Everything below still reads the
        # subtotal as tax-inclusive, and stays right.
        return charged * (Decimal(1) + TAX_RATE) if self.prices_are_net else charged

    @property
    def taxable_base(self) -> Decimal:
        return self.subtotal / (Decimal(1) + TAX_RATE)

    @property
    def tax_included(self) -> Decimal:
        """The IPO already contained in ``subtotal``. Shown, never added again."""
        return self.subtotal - self.taxable_base

    @property
    def tip(self) -> Decimal:
        return self.taxable_base * self.tip_rate if self.charges_tip else ZERO

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.tip

    # -- what it leaves -------------------------------------------------------

    @property
    def cost(self) -> Decimal:
        """Food cost of the event, from the mapped products.

        Add-ons carry no food cost: renting the room buys nothing off the menu.
        """
        food = sum((line.line_cost for line in self.food_lines), ZERO)
        return food * self.days + sum((line.line_cost for line in self.add_on_lines), ZERO)

    @property
    def is_costed(self) -> bool:
        """False when a dish is missing its product mapping."""
        food = self.food_lines
        return bool(food) and all(line.unit_cost is not None for line in food)

    # -- what it would cost today --------------------------------------------
    #
    # The line costs above are a snapshot, taken when the line was added, so a
    # quote already sent does not change under the client's feet. That is also
    # why a quote priced before the supply costs landed keeps reporting the old
    # margin. These read through to the menu instead, so the drift is visible.

    @property
    def current_cost(self) -> Decimal | None:
        """Food cost at today's menu costs, or ``None`` if any line is unknown."""
        costs = [line.current_unit_cost for line in self.food_lines]
        if not costs or any(cost is None for cost in costs):
            return None
        food = sum(
            (line.quantity * cost for line, cost in zip(self.food_lines, costs)), ZERO
        )
        return food * self.days + sum((line.line_cost for line in self.add_on_lines), ZERO)

    @property
    def current_margin_pct(self) -> Decimal | None:
        cost = self.current_cost
        base = self.taxable_base
        if cost is None or not base:
            return None
        return (base - cost) / base * 100

    @property
    def cost_drift(self) -> Decimal | None:
        """What the quote's own figure understates (or overstates) by, in pesos.

        Positive means the event costs more today than the quote says.
        """
        current = self.current_cost
        if current is None or not self.is_costed:
            return None
        return current - self.cost

    def is_below(self, minimum) -> bool:
        """Whether this quote's margin is under the house's floor.

        Judged on today's costs when they are known -- an old snapshot is not
        the number to approve a quote on -- and on the snapshot otherwise. A
        quote nobody can cost is not "below": it is unknown, and says so.
        """
        margin = self.current_margin_pct
        if margin is None:
            margin = self.margin_pct if self.is_costed else None
        return margin is not None and margin < minimum

    @property
    def profit(self) -> Decimal:
        """Revenue net of tax and tip, minus cost. The tip is not the house's."""
        return self.taxable_base - self.cost

    @property
    def margin_pct(self) -> Decimal:
        base = self.taxable_base
        return (self.profit / base * 100) if base else ZERO

    @property
    def covers(self) -> int:
        """Meals served across the whole event: guests on each of the days."""
        return self.guests * self.days

    @property
    def cost_per_guest(self) -> Decimal:
        return self.cost / self.covers if self.covers else ZERO

    @property
    def total_per_guest(self) -> Decimal:
        return self.total / self.covers if self.covers else ZERO


class QuoteLine(models.Model):
    """One line of a quote.

    Name, price and cost are copied in rather than read through the menu item:
    a quote sent to a client must not change when the catalog does.
    """

    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name="lines")
    menu_item = models.ForeignKey(
        MenuItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="quote_lines"
    )
    course = models.CharField(max_length=20, choices=Course.choices, default=Course.OTHER)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal(1))
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    #: A charge billed on top of the per-guest price -- the room, corkage, extra
    #: staff. It does not scale with the number of days: its own quantity says
    #: how many of it the event needs.
    add_on = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.name} x{self.quantity}"

    @property
    def line_total(self) -> Decimal:
        return self.quantity * self.unit_price

    @property
    def line_cost(self) -> Decimal:
        return self.quantity * (self.unit_cost or ZERO)

    @property
    def current_unit_cost(self) -> Decimal | None:
        """What this line's item costs now, read through the menu.

        A line typed by hand has no menu item behind it, so its own cost is the
        only one there is.
        """
        if self.menu_item_id is not None:
            return self.menu_item.unit_cost
        return self.unit_cost

    @property
    def cost_is_stale(self) -> bool:
        current = self.current_unit_cost
        return current is not None and current != self.unit_cost


class FolioCounter(models.Model):
    """The one quote sequence, once Mesa issues every number (US62).

    Until it exists the bot numbers its own quotes and the manual series
    continues from its own highest number. Starting it is an explicit step
    (``start_folio_sequence``): the counter jumps past the bot's last folio,
    and from then on a manual quote and a block for the bot both draw from it.
    """

    restaurant = models.OneToOneField(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="folio_counter"
    )
    #: The last number issued, to anyone.
    last = models.PositiveIntegerField()
    #: Where the sequence started. A bot folio at or below it was numbered by
    #: the bot itself before the switch and is accepted as such.
    started_after = models.PositiveIntegerField()
    started_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.restaurant}: CA-{self.last}"


class FolioBlock(models.Model):
    """Consecutive numbers set aside for the bot, so it can quote with Mesa down."""

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="folio_blocks"
    )
    first = models.PositiveIntegerField()
    last = models.PositiveIntegerField()
    requested_by = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["first"]

    def __str__(self):
        return f"CA-{self.first} a CA-{self.last}"
