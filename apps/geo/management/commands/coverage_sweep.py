"""Show the catalogue verdict for every LGA in a state.

"No LGA is showing" and "every LGA is showing" look the same from the
outside -- a blank storefront -- so this prints what catalogue_access
actually decides, LGA by LGA, with the reason.

    python manage.py coverage_sweep --state "Akwa Ibom"
    python manage.py coverage_sweep --state "Akwa Ibom" --from-market
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Print the catalogue decision for every LGA in a state."

    def add_arguments(self, parser):
        parser.add_argument("--state", required=True,
                            help="State name, e.g. 'Akwa Ibom'.")
        parser.add_argument(
            "--from-market", action="store_true",
            help="Also evaluate as if the phone sat at your nearest market, "
                 "which is what a customer testing in town actually sends.")

    def handle(self, *args, **opts):
        from apps.geo.models import Lga, ServiceArea, State
        from apps.geo.services import (catalogue_access, enforcement_enabled,
                                       visibility_radius_km)
        from apps.vendors.models import Market

        state = State.objects.filter(name__iexact=opts["state"].strip()).first()
        if not state:
            self.stdout.write(self.style.ERROR(
                "No state named %r." % opts["state"]))
            return

        self.stdout.write(self.style.MIGRATE_HEADING("SETTINGS"))
        self.stdout.write("  enforcement : %s" % (
            "ON" if enforcement_enabled() else "OFF (everything is visible)"))
        self.stdout.write("  radius      : %s km" % visibility_radius_km())

        areas = (ServiceArea.objects.filter(is_active=True, state=state)
                 .select_related("lga"))
        self.stdout.write("  service areas in %s: %s" % (
            state.name,
            ", ".join(a.lga.name if a.lga_id else "ENTIRE STATE"
                      for a in areas) or "(none)"))

        markets = [m for m in Market.objects.filter(is_active=True, state=state)
                   if m.latitude is not None and m.longitude is not None]
        self.stdout.write("  markets with coordinates: %s" % (
            ", ".join(m.name for m in markets) or
            self.style.ERROR("NONE -- the radius can never match anything")))

        probe = (markets[0].latitude, markets[0].longitude) if markets else None

        self.stdout.write(self.style.MIGRATE_HEADING(
            "\nPER-LGA VERDICT (as the app asks it: state + lga, no coords)"))
        shown = 0
        for lga in Lga.objects.filter(state=state).order_by("name"):
            access = catalogue_access(state_id=state.id, lga_id=lga.id)
            ok = access["visible"]
            shown += ok
            line = "  %-22s %-8s %s" % (
                lga.name, "SHOWS" if ok else "hidden", access["reason"])
            self.stdout.write(self.style.SUCCESS(line) if ok else line)

            if opts["from_market"] and probe:
                at_market = catalogue_access(
                    state_id=state.id, lga_id=lga.id,
                    latitude=probe[0], longitude=probe[1])
                if at_market["visible"] != ok:
                    self.stdout.write(self.style.WARNING(
                        "      ^ DIFFERENT when the phone is at the market: "
                        "%s (%s)" % ("SHOWS" if at_market["visible"]
                                     else "hidden", at_market["reason"])))

        self.stdout.write("\n  %d of %d LGAs show the catalogue."
                          % (shown, Lga.objects.filter(state=state).count()))
        if shown == 0:
            self.stdout.write(self.style.ERROR(
                "\n  Nothing is visible anywhere in this state. Check that a\n"
                "  ServiceArea row exists for the LGAs you serve -- the\n"
                "  reason column above says which gate rejected each one."))
