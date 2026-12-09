from django.db import models


class ImportBatch(models.Model):
    """One report import, kept so the owner can review history and undo it."""

    SOURCE_CHOICES = [("web", "Web upload"), ("cli", "Command line")]

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="import_batches"
    )
    filename = models.CharField(max_length=255)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default="web")
    created_at = models.DateTimeField(auto_now_add=True)
    sales_created = models.PositiveIntegerField(default=0)
    items_created = models.PositiveIntegerField(default=0)
    skipped_duplicate = models.PositiveIntegerField(default=0)
    # Stored sales this import rewrote with different figures (US48). They keep
    # their original batch, so undoing this one does not bring the old back.
    sales_corrected = models.PositiveIntegerField(default=0)
    # Stored sales left alone because this file looked like an older, partial
    # copy of the day (its total over them was lower than what was stored).
    skipped_older = models.PositiveIntegerField(default=0)
    skipped_rows = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.filename} ({self.created_at:%Y-%m-%d %H:%M})"


class Sale(models.Model):
    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="sales"
    )
    import_batch = models.ForeignKey(
        ImportBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales",
    )
    external_id = models.CharField(max_length=100)
    occurred_at = models.DateTimeField(db_index=True)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(max_length=50, blank=True)
    server_name = models.CharField(max_length=100, blank=True)
    table_number = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [models.Index(fields=["occurred_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "external_id"],
                name="unique_external_id_per_restaurant",
            )
        ]

    def __str__(self):
        return f"Sale {self.external_id} @ {self.occurred_at:%Y-%m-%d %H:%M}"


class SaleItem(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.PROTECT, related_name="sale_items"
    )
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    @property
    def line_revenue(self):
        return self.unit_price * self.quantity

    @property
    def line_cost(self):
        return self.unit_cost * self.quantity

    @property
    def line_margin(self):
        return self.line_revenue - self.line_cost

    def __str__(self):
        return f"{self.quantity} x {self.product.name}"


class DailySummary(models.Model):
    """What one operating day amounted to: who came, and what they left.

    The "Productos Vendidos" reports carry money and units but never say how
    many people came; that lives in the bill-level POS export. Average ticket
    needs both, so they sit together here.

    The money is optional because it has two sources: the current year is
    derived from the PDFs, while the years behind it come from the owner's
    sheet. A day can therefore know its turnout without knowing its takings,
    and saying so is better than reporting a wrong average.

    The day is the *operating* day: the POS runs 06:00 to 06:00, so a bill
    closed at 1am belongs to the night before.
    """

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="daily_covers"
    )
    date = models.DateField(db_index=True)
    guests = models.PositiveIntegerField(help_text="People served that day.")
    accounts = models.PositiveIntegerField(help_text="Bills closed that day.")
    bar_sales = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    bar_cost = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    kitchen_sales = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    kitchen_cost = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    # From the bill export only (US59): {"20": [people, bills]} by the hour
    # the bills closed, and {"2": [bills, subtotal]} by party size. Empty =
    # not known.
    by_hour = models.JSONField(default=dict, blank=True)
    by_party_size = models.JSONField(default=dict, blank=True)
    # Every bill: [folio, "HH:MM", people, subtotal, items] (US60).
    bills = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-date"]
        verbose_name_plural = "daily summaries"
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "date"], name="unique_covers_per_day"
            )
        ]

    @property
    def sales(self):
        """The day's takings, or None when no source has filled them in."""
        if self.bar_sales is None and self.kitchen_sales is None:
            return None
        return (self.bar_sales or 0) + (self.kitchen_sales or 0)

    @property
    def party_size(self):
        """Average people per bill; None when nothing was billed."""
        if not self.accounts:
            return None
        return self.guests / self.accounts

    def __str__(self):
        return f"{self.date}: {self.guests} guests / {self.accounts} accounts"
