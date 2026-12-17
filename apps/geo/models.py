from django.db import models
from api.base import TimestampedModel


class Country(TimestampedModel):
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=10, null=True, blank=True)
    currency = models.CharField(max_length=50, null=True, blank=True)
    currency_sym = models.CharField(max_length=10, null=True, blank=True)
    vat = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    class Meta:
        db_table = "countries"

    def __str__(self):
        return self.name


class State(TimestampedModel):
    name = models.CharField(max_length=255)
    country = models.ForeignKey(Country, on_delete=models.CASCADE, db_column="country_id",
                                null=True, blank=True, related_name="states")

    class Meta:
        db_table = "states"

    def __str__(self):
        return self.name


class Lga(TimestampedModel):
    name = models.CharField(max_length=255)
    state = models.ForeignKey(State, on_delete=models.CASCADE, db_column="state_id",
                              null=True, blank=True, related_name="lgas")
    # Where this LGA is, so the catalogue's boundary allowance can measure
    # from the place the order is GOING rather than from wherever the
    # customer's phone happens to be. Without these the radius was measured
    # from the handset, so someone standing in Uyo saw food for every LGA
    # they picked -- they were always 0km from the Uyo market.
    #
    # Nullable: populated by `backfill_lga_coordinates`, and the radius
    # falls back to the phone when an LGA has no point yet.
    latitude = models.DecimalField(max_digits=10, decimal_places=7,
                                   null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7,
                                    null=True, blank=True)

    class Meta:
        db_table = "lgas"

    def __str__(self):
        return self.name


# NOTE: this file once declared ServiceArea and ExpansionRequest TWICE.
# Python kept whichever came last, so the first pair was dead code that
# Django still tried to register -- the source of the
# "Model 'geo.servicearea' was already registered" warnings in every
# management command. The discarded ExpansionRequest was not a harmless
# duplicate either: it had a `user` ForeignKey the surviving one does not,
# so any code written against it would have failed at runtime.
# The surviving definitions are the ones record_expansion_interest() uses.


class ServiceArea(TimestampedModel):
    """Where Jaramarket actually operates.

    Enforcement is deliberately OPT-IN: while this table is empty every
    location is treated as serviced, so adding the feature cannot silently
    lock out the whole customer base. The moment an admin adds the first
    row, ordering is restricted to what's listed.

    A row with no LGA covers the whole state; add LGA rows to narrow it.
    """
    state = models.ForeignKey(State, on_delete=models.CASCADE, db_column="state_id",
                              related_name="service_areas")
    lga = models.ForeignKey(Lga, on_delete=models.CASCADE, db_column="lga_id",
                            null=True, blank=True, related_name="service_areas")
    is_active = models.BooleanField(default=True)
    note = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        db_table = "service_areas"
        unique_together = (("state", "lga"),)
        ordering = ["state__name", "lga__name"]

    def __str__(self):
        where = f"{self.state.name} — {self.lga.name}" if self.lga_id else f"{self.state.name} (all LGAs)"
        return where if self.is_active else f"{where} (paused)"


class ExpansionRequest(TimestampedModel):
    """A customer who tried to order from somewhere we don't serve yet.

    Demand evidence for deciding where to open next: one row per location,
    with a counter rather than a row per attempt, so a single determined
    user can't look like a crowd.
    """
    state = models.ForeignKey(State, on_delete=models.SET_NULL, null=True, blank=True,
                              db_column="state_id", related_name="expansion_requests")
    lga = models.ForeignKey(Lga, on_delete=models.SET_NULL, null=True, blank=True,
                            db_column="lga_id", related_name="expansion_requests")
    # Free text from the address, for when the location isn't a known LGA.
    city = models.CharField(max_length=255, null=True, blank=True)
    request_count = models.PositiveIntegerField(default=1)
    unique_users = models.PositiveIntegerField(default=1)
    last_requested_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "expansion_requests"
        unique_together = (("state", "lga", "city"),)
        ordering = ["-request_count", "-last_requested_at"]

    def __str__(self):
        parts = [p for p in (self.lga.name if self.lga_id else None,
                             self.state.name if self.state_id else None,
                             self.city) if p]
        return f"{' — '.join(parts) or 'Unknown'} ({self.request_count} request(s))"


class ExpansionRequestUser(TimestampedModel):
    """Who asked, so the unique-user count is real rather than a guess."""
    request = models.ForeignKey(ExpansionRequest, on_delete=models.CASCADE,
                                db_column="request_id", related_name="requesters")
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE,
                             db_column="user_id", related_name="expansion_requests")

    class Meta:
        db_table = "expansion_request_users"
        unique_together = (("request", "user"),)

    def __str__(self):
        return f"{self.user} wants {self.request_id}"
