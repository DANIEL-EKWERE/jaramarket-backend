"""Give every LGA a point, so the catalogue radius can measure to it.

The boundary allowance asks "how far is this LGA from one of our
markets?". Markets have coordinates; LGAs did not, so the distance was
measured from the customer's HANDSET instead -- and a customer standing
in Uyo is 0km from the Uyo market whichever delivery area they pick. That
is why the radius appeared to do nothing.

Looks each LGA up on Nominatim, whose usage policy caps callers at one
request per second; that is enforced here, so a full state takes about
half a minute.

    python manage.py backfill_lga_coordinates --state "Akwa Ibom"
    python manage.py backfill_lga_coordinates --all --dry-run
    python manage.py backfill_lga_coordinates --state "Akwa Ibom" --refresh
"""
import json
import time
import urllib.parse
import urllib.request

from django.core.management.base import BaseCommand

USER_AGENT = "JaraMarket/1.0 (+https://jaramarket.com.ng)"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
MIN_GAP_SECONDS = 1.1


class Command(BaseCommand):
    help = "Look up and store coordinates for LGAs."

    def add_arguments(self, parser):
        parser.add_argument("--state", help="Limit to one state by name.")
        parser.add_argument("--all", action="store_true",
                            help="Every state.")
        parser.add_argument("--refresh", action="store_true",
                            help="Re-look-up LGAs that already have a point.")
        parser.add_argument("--dry-run", action="store_true")

    def _lookup(self, lga_name, state_name):
        query = ", ".join(p for p in (lga_name, state_name, "Nigeria") if p)
        url = "%s?%s" % (NOMINATIM, urllib.parse.urlencode({
            "q": query, "format": "jsonv2", "limit": 1}))
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                rows = json.loads(response.read().decode())
        except Exception as exc:
            self.stdout.write(self.style.ERROR("    lookup failed: %s" % exc))
            return None
        if not rows:
            return None
        return float(rows[0]["lat"]), float(rows[0]["lon"])

    def handle(self, *args, **opts):
        from apps.geo.models import Lga, State

        if not opts["state"] and not opts["all"]:
            self.stdout.write(self.style.WARNING(
                "Pass --state \"Akwa Ibom\" or --all."))
            return

        lgas = Lga.objects.select_related("state").order_by("state__name",
                                                            "name")
        if opts["state"]:
            state = State.objects.filter(
                name__iexact=opts["state"].strip()).first()
            if not state:
                self.stdout.write(self.style.ERROR(
                    "No state named %r." % opts["state"]))
                return
            lgas = lgas.filter(state=state)
        if not opts["refresh"]:
            lgas = lgas.filter(latitude__isnull=True)

        total = lgas.count()
        if not total:
            self.stdout.write(self.style.SUCCESS(
                "Every LGA already has coordinates. Use --refresh to redo "
                "them."))
            return

        self.stdout.write("Looking up %d LGA(s), one per second...\n" % total)
        found = missed = 0
        for lga in lgas:
            state_name = lga.state.name if lga.state_id else None
            point = self._lookup(lga.name, state_name)
            time.sleep(MIN_GAP_SECONDS)
            if not point:
                self.stdout.write(self.style.WARNING(
                    "  %-24s not found" % lga.name))
                missed += 1
                continue
            lat, lng = point
            if opts["dry_run"]:
                self.stdout.write("  %-24s %.5f, %.5f  (dry run)"
                                  % (lga.name, lat, lng))
            else:
                lga.latitude, lga.longitude = lat, lng
                lga.save(update_fields=["latitude", "longitude"])
                self.stdout.write("  %-24s %.5f, %.5f" % (lga.name, lat, lng))
            found += 1

        verb = "would be set" if opts["dry_run"] else "set"
        self.stdout.write(self.style.SUCCESS(
            "\n%d %s, %d not found." % (found, verb, missed)))
        if missed:
            self.stdout.write(
                "Unfound LGAs keep falling back to the handset's position, "
                "which is the old behaviour -- not a regression.")
