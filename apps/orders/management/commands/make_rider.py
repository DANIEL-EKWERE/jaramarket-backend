"""Create or convert a rider account for the ryda app.

Riders are never self-signup, so there has to be some way to make the first
one. The dashboard can do it too (People -> Admins, role "Rider"), but that
needs a rider to already exist to be worth opening, and this is the quicker
path when setting up.

    python manage.py make_rider ride1@jaramarket.com.ng --name "Emeka Okafor" \\
        --phone 08012345678 --password "..." --verify
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounts.models import Roles, User
from apps.orders.models import RiderProfile


class Command(BaseCommand):
    help = "Create a rider account, or convert an existing user into one."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--name", default="",
                            help='Full name, e.g. "Emeka Okafor".')
        parser.add_argument("--phone", default="")
        parser.add_argument("--password",
                            help="Required when creating a new account.")
        parser.add_argument("--vehicle", default=RiderProfile.MOTORCYCLE,
                            choices=[c[0] for c in RiderProfile.VEHICLE_CHOICES])
        parser.add_argument("--verify", action="store_true",
                            help="Verify immediately so they can go online.")

    @transaction.atomic
    def handle(self, *args, **opts):
        email = opts["email"].strip().lower()
        user = User.all_objects.filter(email__iexact=email).first()
        created = False

        if user is None:
            if not opts.get("password"):
                self.stderr.write(self.style.ERROR(
                    "No such user. Pass --password to create the account."))
                return
            first, _, last = (opts["name"] or email.split("@")[0]).partition(" ")
            user = User(email=email, firstname=first, lastname=last,
                        role=Roles.RIDER, is_active=True)
            user.set_password(opts["password"])
            created = True
        else:
            previous = user.role
            if previous != Roles.RIDER:
                self.stdout.write(
                    f"Converting {email} from '{previous}' to 'rider'.")
                if previous in Roles.ADMIN_ROLES:
                    # Worth saying out loud: this REMOVES dashboard access.
                    self.stdout.write(self.style.WARNING(
                        "  That role had admin access. As a rider they will "
                        "no longer be able to open the dashboard."))
            user.role = Roles.RIDER
            user.is_active = True
            if opts.get("password"):
                user.set_password(opts["password"])

        if opts["name"]:
            first, _, last = opts["name"].partition(" ")
            user.firstname, user.lastname = first, last
        if opts["phone"]:
            user.phone_number = opts["phone"]
        user.save()

        profile, _ = RiderProfile.objects.get_or_create(user=user)
        profile.vehicle_type = opts["vehicle"]
        if opts["verify"]:
            profile.is_verified = True
        profile.save()

        self.stdout.write(self.style.SUCCESS(
            f"\n{'Created' if created else 'Updated'} rider: {user.email}"))
        self.stdout.write(f"  name     : {user.name or '(not set)'}")
        self.stdout.write(f"  role     : {user.role}")
        self.stdout.write(f"  vehicle  : {profile.vehicle_type}")
        self.stdout.write(f"  verified : {profile.is_verified}")
        if not profile.is_verified:
            self.stdout.write(self.style.WARNING(
                "\n  Not verified, so they can sign in but cannot go online. "
                "Verify in the dashboard under Logistics -> Riders, or re-run "
                "with --verify."))
