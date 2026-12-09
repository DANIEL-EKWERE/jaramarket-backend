"""Explain, for a given address, exactly why an order was or wasn't allowed.

Written because a real order reached a city we don't operate in, and the
cause could be any of five things -- enforcement switched off, a state-wide
row covering LGAs nobody meant to cover, a missing LGA on the address, the
radius allowance, or a genuinely correct rule. Guessing between them from
the outside is hopeless; this prints the decision and the reason for it.

    python manage.py why_serviced --list
    python manage.py why_serviced --address 42
    python manage.py why_serviced --state 3 --lga 11
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Explain the service-area decision for an address or state/LGA."

    def add_arguments(self, parser):
        parser.add_argument("--address", type=int,
                            help="Explain a saved address by id.")
        parser.add_argument("--state", type=int)
        parser.add_argument("--lga", type=int)
        parser.add_argument("--list", action="store_true",
                            help="Show every configured service area.")

    def handle(self, *args, **opts):
        from apps.customers.models import Address
        from apps.geo.models import Lga, ServiceArea, State
        from apps.geo.services import (catalogue_access, enforcement_enabled,
                                       is_serviced)

        rows = ServiceArea.objects.filter(is_active=True).select_related(
            "state", "lga")

        self.stdout.write(self.style.MIGRATE_HEADING("ENFORCEMENT"))
        if not enforcement_enabled():
            self.stdout.write(self.style.ERROR(
                "  OFF -- service_areas has no active rows, so EVERY\n"
                "  location is accepted. This alone would explain an order\n"
                "  reaching a city you do not operate in."))
        else:
            self.stdout.write(self.style.SUCCESS(
                "  ON -- %d active row(s)." % rows.count()))

        if opts["list"] or not (opts["address"] or opts["state"]):
            self.stdout.write(self.style.MIGRATE_HEADING("\nSERVICE AREAS"))
            if not rows:
                self.stdout.write("  (none)")
            for row in rows.order_by("state__name", "lga__name"):
                if row.lga_id is None:
                    self.stdout.write(self.style.WARNING(
                        "  %s: ENTIRE STATE -- covers every LGA in it, "
                        "including any you do not serve" % row.state.name))
                else:
                    self.stdout.write("  %s -> %s"
                                      % (row.state.name, row.lga.name))
            if not (opts["address"] or opts["state"]):
                self.stdout.write(
                    "\nPass --address <id>, or --state <id> --lga <id>, "
                    "to explain one decision.")
                return

        if opts["address"]:
            address = (Address.objects.select_related("state", "lga")
                       .filter(id=opts["address"]).first())
            if not address:
                self.stdout.write(self.style.ERROR("No such address."))
                return
            state_id, lga_id = address.state_id, address.lga_id
            lat, lng = address.latitude, address.longitude
            self.stdout.write(self.style.MIGRATE_HEADING("\nADDRESS"))
            self.stdout.write("  id          : %s" % address.id)
            self.stdout.write("  text        : %s" % address.contact_address)
            self.stdout.write("  state       : %s" % (
                address.state.name if address.state_id else "(none)"))
            self.stdout.write("  lga         : %s" % (
                address.lga.name if address.lga_id else "(none)"))
            if not address.lga_id:
                self.stdout.write(self.style.WARNING(
                    "    ^ no LGA. A state-wide row then covers this address\n"
                    "      even if its real LGA is one you do not serve."))
            self.stdout.write("  coordinates : %s, %s" % (lat, lng))
        else:
            state_id, lga_id = opts["state"], opts.get("lga")
            lat = lng = None

        state = State.objects.filter(id=state_id).first()
        lga = Lga.objects.filter(id=lga_id).first() if lga_id else None
        where = "%s%s" % ("%s, " % lga.name if lga else "",
                          state.name if state else state_id)

        self.stdout.write(self.style.MIGRATE_HEADING(
            "\nORDERING (is_serviced)"))
        allowed = is_serviced(state_id, lga_id)
        self.stdout.write(
            (self.style.SUCCESS if allowed else self.style.ERROR)(
                "  %s for %s" % ("ALLOWED" if allowed else "REFUSED", where)))
        if allowed and state_id:
            statewide = ServiceArea.objects.filter(
                is_active=True, state_id=state_id, lga__isnull=True).first()
            if statewide:
                self.stdout.write(self.style.WARNING(
                    "  Reason: a STATE-WIDE row for %s covers every LGA in\n"
                    "  it. If you only serve some, delete that row and add\n"
                    "  one row per LGA you actually cover."
                    % statewide.state.name))
            elif lga_id:
                self.stdout.write("  Reason: an exact LGA row exists.")

        self.stdout.write(self.style.MIGRATE_HEADING(
            "\nBROWSING (catalogue_access)"))
        access = catalogue_access(state_id=state_id, lga_id=lga_id,
                                  latitude=lat, longitude=lng)
        self.stdout.write("  visible : %s" % access["visible"])
        self.stdout.write("  reason  : %s" % access["reason"])
        if access.get("message"):
            self.stdout.write("  message : %s" % access["message"])

        if allowed != access["visible"]:
            self.stdout.write(self.style.ERROR(
                "\n  MISMATCH: ordering and browsing disagree here. A\n"
                "  customer can be shown an empty catalogue and still place\n"
                "  an order, or be shown items they cannot order."))
