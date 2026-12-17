"""How far every LGA is from the nearest market, and what radius serves it.

The boundary radius is a single number covering every neighbouring LGA at
once, so choosing it blind means either serving somewhere you cannot
reach or turning away somewhere you can. This prints the actual
distances, measured market-to-LGA exactly as catalogue_access measures
them, and marks where the current radius falls.

    python manage.py lga_distances --state "Akwa Ibom"
    python manage.py lga_distances --state "Akwa Ibom" --radius 60
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "List LGAs by distance from the nearest operating market."

    def add_arguments(self, parser):
        parser.add_argument("--state", required=True)
        parser.add_argument("--radius", type=float,
                            help="Try a different radius without saving it.")

    def handle(self, *args, **opts):
        from apps.geo.models import Lga, ServiceArea, State
        from apps.geo.services import (_haversine_km, is_serviced,
                                       visibility_radius_km)
        from apps.vendors.models import Market

        state = State.objects.filter(name__iexact=opts["state"].strip()).first()
        if not state:
            self.stdout.write(self.style.ERROR(
                "No state named %r." % opts["state"]))
            return

        radius = opts["radius"] or visibility_radius_km()

        markets = [m for m in (Market.objects.filter(is_active=True)
                               .select_related("state", "lga"))
                   if m.latitude is not None and m.longitude is not None
                   and is_serviced(m.state_id, m.lga_id)]
        if not markets:
            self.stdout.write(self.style.ERROR(
                "No active market inside a service area has coordinates, so\n"
                "the radius can never match anything. Set market coordinates\n"
                "first."))
            return

        self.stdout.write("Markets measured from: %s"
                          % ", ".join(m.name for m in markets))
        self.stdout.write("Radius: %g km%s\n"
                          % (radius, "  (trial, not saved)"
                             if opts["radius"] else ""))

        listed = {a.lga_id for a in
                  ServiceArea.objects.filter(is_active=True, state=state)}
        rows, unknown = [], []
        for lga in Lga.objects.filter(state=state):
            if lga.latitude is None or lga.longitude is None:
                unknown.append(lga.name)
                continue
            best, best_km = None, None
            for market in markets:
                km = _haversine_km(lga.latitude, lga.longitude,
                                   market.latitude, market.longitude)
                if best_km is None or km < best_km:
                    best, best_km = market, km
            rows.append((best_km, lga, best))

        rows.sort(key=lambda r: r[0])
        self.stdout.write("%-24s %8s  %-18s %s"
                          % ("LGA", "km", "nearest market", "status"))
        self.stdout.write("-" * 72)
        for km, lga, market in rows:
            if lga.id in listed:
                status, style = "SERVICE AREA", self.style.SUCCESS
            elif km <= radius:
                status, style = "served (within radius)", self.style.SUCCESS
            else:
                status, style = "hidden", lambda s: s
            self.stdout.write(style("%-24s %8.1f  %-18s %s"
                                    % (lga.name, km, market.name, status)))

        if unknown:
            self.stdout.write(self.style.WARNING(
                "\n%d LGA(s) have no coordinates and fall back to the "
                "handset: %s\nRun backfill_lga_coordinates."
                % (len(unknown), ", ".join(sorted(unknown)[:8]))))

        if rows:
            self.stdout.write(self.style.MIGRATE_HEADING(
                "\nWHAT EACH RADIUS WOULD COVER"))
            for trial in (10, 20, 30, 40, 50, 75, 100):
                covered = sum(1 for km, lga, _ in rows
                              if km <= trial or lga.id in listed)
                self.stdout.write("  %3d km -> %2d of %d LGAs"
                                  % (trial, covered, len(rows)))
            self.stdout.write(
                "\n  Distances are straight-line, as the radius measures "
                "them.\n  By road they are appreciably longer.")
