"""The way in for other systems: API keys, and what the bot's quotes carry.

Mesa only had views behind a session. The WhatsApp bot has no session to log in
with, so it gets a key of its own, tied to one restaurant -- and everything it
reads or writes is scoped by that key, never by something the request says.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.db import models
from django.utils import timezone

KEY_PREFIX = "mesa"


def _digest(raw: str) -> str:
    # A fast hash is the right one here: the secret is 256 random bits, so
    # there is nothing to slow a guesser down from, unlike a human password.
    return hashlib.sha256(raw.encode()).hexdigest()


class ApiKey(models.Model):
    """A credential for one outside system acting for one restaurant.

    Only the hash is kept. The key itself is shown once, when it is issued,
    and cannot be recovered afterwards -- losing it means issuing another.
    """

    restaurant = models.ForeignKey(
        "tenants.Restaurant", on_delete=models.CASCADE, related_name="api_keys"
    )
    name = models.CharField(max_length=80, help_text="Who uses it, e.g. 'WhatsApp bot'")
    #: The visible part: enough to tell two keys apart in a list, and what the
    #: lookup goes by, so a request costs one indexed read before the compare.
    prefix = models.CharField(max_length=8, unique=True, editable=False)
    key_hash = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({KEY_PREFIX}_{self.prefix}_...) - {self.restaurant}"

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None

    @classmethod
    def issue(cls, restaurant, name: str) -> tuple[ApiKey, str]:
        """Create a key and return it with its one and only readable copy."""
        prefix = secrets.token_hex(4)
        raw = f"{KEY_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}"
        key = cls.objects.create(
            restaurant=restaurant, name=name, prefix=prefix, key_hash=_digest(raw)
        )
        return key, raw

    @classmethod
    def authenticate(cls, raw: str) -> ApiKey | None:
        """The live key ``raw`` is, or ``None``. Never says which part was wrong."""
        parts = raw.split("_", 2)
        if len(parts) != 3 or parts[0] != KEY_PREFIX:
            return None
        key = cls.objects.select_related("restaurant").filter(prefix=parts[1]).first()
        if key is None or not key.is_active:
            return None
        if not hmac.compare_digest(key.key_hash, _digest(raw)):
            return None
        return key

    def revoke(self) -> None:
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.save(update_fields=["revoked_at"])

    def touch(self) -> None:
        """Note the key was used, without a write on every single request."""
        now = timezone.now()
        if self.last_used_at is None or now - self.last_used_at > timedelta(minutes=1):
            self.last_used_at = now
            self.save(update_fields=["last_used_at"])


class BotQuote(models.Model):
    """What a quote sent by the bot carries that one made in Mesa does not.

    Kept beside the quote rather than on it: who the client is on WhatsApp,
    the PDF the bot already sent, and -- the point of registering at all --
    the total the client was told next to the total Mesa's own prices give.
    """

    class Kind(models.TextChoices):
        GRILL = "asado", "Asado"
        EVENT = "evento", "Evento"

    quote = models.OneToOneField(
        "quotes.Quote", on_delete=models.CASCADE, related_name="bot"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    #: The WhatsApp identifier. One client in three has no visible number,
    #: only an opaque id, so this -- not the phone -- is who the client is.
    client_ref = models.CharField(max_length=80, blank=True)
    client_phone = models.CharField(max_length=40, blank=True)
    place = models.CharField(max_length=200, blank=True)
    children = models.PositiveIntegerField(default=0)
    guests_charged = models.PositiveIntegerField(default=0)
    package = models.ForeignKey(
        "quotes.Package", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="bot_quotes",
    )
    pdf_url = models.URLField(max_length=500, blank=True)
    #: What the bot told the client, and what Mesa's prices come to. They are
    #: both kept because the client already holds the first one.
    declared_total = models.DecimalField(max_digits=14, decimal_places=2)
    mesa_total = models.DecimalField(max_digits=14, decimal_places=2)
    matches = models.BooleanField(default=True)
    differences = models.JSONField(default=list, blank=True)
    notices = models.JSONField(default=list, blank=True)
    #: The folio this one supersedes: the bot issues a new number every time a
    #: total changes. Text, because the earlier one may never have reached Mesa.
    replaces = models.CharField(max_length=30, blank=True)
    catalog_version = models.CharField(max_length=40, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    #: The request as it arrived, so nothing the bot sends is lost for want of
    #: a column (format, occasion, the client's budget, the Chatwoot thread).
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.quote.number} (bot)"
