"""Put already-approved orders into the rider pool.

mark_completed() only started creating a Delivery row when the rider system
was added. Any order approved before that is stranded: vendors were paid, the
goods are at the hub, but no rider can ever see it because the row the pool
reads from does not exist.

This creates the missing rows. Orders that have already moved past the hub
(in_transit, received) are skipped -- they were delivered some other way, and
inventing a pool entry for them would offer a rider a job that is done.

    python manage.py backfill_deliveries            # report only
    python manage.py backfill_deliveries --apply
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.orders.models import Delivery, Order


class Command(BaseCommand):
    help = "Create missing Delivery rows for approved orders."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="Actually create the rows.")

    def handle(self, *args, **opts):
        from api.services.rider import RiderDispatchService

        stranded = (Order.objects
                    .filter(status="completed", delivery__isnull=True)
                    .select_related("address", "address__lga")
                    .order_by("created_at"))

        total = stranded.count()
        self.stdout.write(f"Approved orders with no delivery row: {total}")
        if not total:
            self.stdout.write(self.style.SUCCESS("Nothing to backfill."))
            return

        for order in stranded[:20]:
            where = getattr(order.address, "lga", None)
            self.stdout.write(
                f"  {order.reference:<30} {order.created_at:%Y-%m-%d}  "
                f"{getattr(where, 'name', '-')}")
        if total > 20:
            self.stdout.write(f"  ... and {total - 20} more")

        if not opts["apply"]:
            self.stdout.write(self.style.WARNING(
                "\nDry run. Re-run with --apply to put these in the rider pool."))
            return

        service = RiderDispatchService()
        created = 0
        with transaction.atomic():
            for order in stranded:
                delivery = Delivery.objects.create(
                    order=order, status=Delivery.AVAILABLE)
                service.issue_code(delivery)
                service._record(delivery, "entered_pool")
                created += 1

        self.stdout.write(self.style.SUCCESS(
            f"\nAdded {created} delivery(s) to the rider pool."))
        self.stdout.write(
            "Each has a 4-digit code the customer reads out on handover.")
