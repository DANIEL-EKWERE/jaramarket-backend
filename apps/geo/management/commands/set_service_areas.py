"""Declare where JaraMarket operates.

Until this table has an active row, enforcement is OFF and every location
is accepted -- customers in cities you do not serve can browse food and
place orders. That is deliberate (an empty table must not blank the
storefront on deploy) but it means the coverage rules do nothing at all
until you run this.

    python manage.py set_service_areas --list
    python manage.py set_service_areas --state "Akwa Ibom" --lga Uyo --lga Eket
    python manage.py set_service_areas --state "Akwa Ibom" --whole-state
    python manage.py set_service_areas --state "Akwa Ibom" --lga Oron --remove
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Add, list or remove the LGAs JaraMarket delivers to."

    def add_arguments(self, parser):
        parser.add_argument("--state", help="State name, e.g. 'Akwa Ibom'.")
        parser.add_argument("--lga", action="append", default=[],
                            help="LGA name. Repeat for several.")
        parser.add_argument("--whole-state", action="store_true",
                            help="Cover EVERY LGA in the state.")
        parser.add_argument("--remove", action="store_true",
                            help="Deactivate instead of adding.")
        parser.add_argument("--list", action="store_true")

    def handle(self, *args, **opts):
        from apps.geo.models import Lga, ServiceArea, State

        if opts["list"] or not opts["state"]:
            rows = (ServiceArea.objects.filter(is_active=True)
                    .select_related("state", "lga")
                    .order_by("state__name", "lga__name"))
            if not rows:
                self.stdout.write(self.style.ERROR(
                    "No active service areas. Enforcement is OFF: every\n"
                    "location can browse and order."))
            else:
                self.stdout.write(self.style.SUCCESS(
                    "Enforcement is ON. Delivering to:"))
                for row in rows:
                    self.stdout.write(
                        "  %s%s" % (row.state.name,
                                    " -> %s" % row.lga.name if row.lga_id
                                    else "  (ENTIRE STATE)"))
            if not opts["state"]:
                self.stdout.write("\nAdd one with:\n  python manage.py "
                                  "set_service_areas --state \"Akwa Ibom\" "
                                  "--lga Uyo")
            return

        state = State.objects.filter(name__iexact=opts["state"].strip()).first()
        if not state:
            self.stdout.write(self.style.ERROR(
                "No state named %r." % opts["state"]))
            near = State.objects.filter(
                name__icontains=opts["state"].strip()[:4])[:5]
            if near:
                self.stdout.write("Did you mean: %s"
                                  % ", ".join(s.name for s in near))
            return

        targets = []
        if opts["whole_state"]:
            targets.append(None)
        for name in opts["lga"]:
            found = Lga.objects.filter(state=state,
                                       name__iexact=name.strip()).first()
            if not found:
                self.stdout.write(self.style.ERROR(
                    "  %s has no LGA named %r -- skipped." % (state.name, name)))
                near = Lga.objects.filter(
                    state=state, name__icontains=name.strip()[:4])[:5]
                if near:
                    self.stdout.write("    Did you mean: %s"
                                      % ", ".join(l.name for l in near))
                continue
            targets.append(found)

        if not targets:
            self.stdout.write(self.style.WARNING(
                "Nothing to do. Pass --lga NAME or --whole-state."))
            return

        for lga in targets:
            where = "%s -> %s" % (state.name, lga.name) if lga \
                else "%s (entire state)" % state.name
            if opts["remove"]:
                count = ServiceArea.objects.filter(
                    state=state, lga=lga).update(is_active=False)
                self.stdout.write(self.style.WARNING(
                    "  removed %s" % where) if count
                    else "  %s was not listed" % where)
                continue
            row, created = ServiceArea.objects.get_or_create(
                state=state, lga=lga, defaults={"is_active": True})
            if not created and not row.is_active:
                row.is_active = True
                row.save(update_fields=["is_active"])
                created = True
            self.stdout.write(self.style.SUCCESS("  added %s" % where)
                              if created else "  %s already listed" % where)

        if opts["whole_state"] and not opts["remove"]:
            self.stdout.write(self.style.WARNING(
                "\nA whole-state row covers EVERY LGA in %s, including any\n"
                "you do not actually serve. Prefer one --lga per LGA."
                % state.name))

        self.stdout.write(self.style.MIGRATE_HEADING("\nNow active:"))
        for row in (ServiceArea.objects.filter(is_active=True)
                    .select_related("state", "lga")
                    .order_by("state__name", "lga__name")):
            self.stdout.write("  %s%s" % (
                row.state.name,
                " -> %s" % row.lga.name if row.lga_id else "  (ENTIRE STATE)"))
