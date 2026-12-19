"""Authentication and user registration services."""
import random
import string
from datetime import timedelta

from django.utils import timezone

from apps.accounts.models import Roles, User, UserOtp
from apps.finance.models import Wallet
from ._base import (OTP_TTL_MINUTES, RESET_OTP_TTL_MINUTES,
                    RESET_SET_PASSWORD_MINUTES, issue_tokens)


class UserRegistrationService:
    def register(self, data):
        email = data["email"].lower()
        if User.objects.filter(email=email).exists():
            raise ValueError("An account with this email already exists.")
        referrer = None
        if data.get("referral_code"):
            referrer = User.objects.filter(referral_code=data["referral_code"]).first()
        user = User(
            firstname=data["firstname"], lastname=data["lastname"],
            email=email, phone_number=data.get("phone_number"),
            role=data.get("role", Roles.CUSTOMER),
            country_id=data.get("country_id"),
            referral_code=self._generate_referral_code(), referrer=referrer,
            is_active=False)
        user.set_password(data["password"])
        user.save()
        if referrer:
            referrer.referral_count = (referrer.referral_count or 0) + 1
            referrer.save(update_fields=["referral_count"])
        Wallet.objects.get_or_create(user=user, defaults={"balance": 0})
        # Whether the code actually went anywhere. send_email swallows its
        # own failures, so without this a dead mailer is indistinguishable
        # from a working one and the caller cheerfully reports "check your
        # email" over a code that was never sent -- leaving an account
        # that can never be activated. Transient attribute, not a column.
        _, user.otp_delivered = self.send_otp(user.email, user=user)
        return user

    def _generate_referral_code(self):
        while True:
            code = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
            if not User.objects.filter(referral_code=code).exists():
                return code

    def send_otp(self, email, user=None, purpose="verify your email",
                 ttl_minutes=OTP_TTL_MINUTES):
        """Create an OTP and try to get it to the user.

        Returns (otp, delivered). `delivered` is False when NOTHING
        reached them -- send_email swallows its exceptions, so without
        this a misconfigured mailer looks identical to a working one and
        the caller cheerfully reports "an OTP has been sent".

        Vendors also get it by SMS, so either channel succeeding counts.
        """
        otp = f"{random.randint(0, 9999):04d}"
        UserOtp.objects.create(email=email, otp=otp)
        from api.notifications import otp_notification
        emailed = (otp_notification(email, otp, purpose, ttl_minutes)
                   or {}).get("sent", False)

        texted = False
        if user is None:
            user = User.objects.filter(email=email).first()
        if user and user.role == Roles.VENDOR and user.phone_number:
            from .sms import Termii
            try:
                Termii().send(
                    user.phone_number,
                    f"Your Jaramarket OTP is {otp}. It expires in {ttl_minutes} minutes.")
                texted = True
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "OTP SMS failed for %s", email)
        return otp, bool(emailed or texted)

    def validate_otp(self, email, otp, consume=True, ttl_minutes=OTP_TTL_MINUTES,
                     mark_checked=False):
        cutoff = timezone.now() - timedelta(minutes=ttl_minutes)
        rec = (UserOtp.objects.filter(email=email, otp=otp, created_at__gte=cutoff)
               .order_by("-created_at").first())
        if not rec:
            raise ValueError("Invalid or expired OTP")
        if mark_checked:
            # updated_at moving past created_at is the "accepted by
            # check-otp" marker reset_password looks for.
            rec.save(update_fields=["updated_at"])
        user = User.objects.filter(email=email).first()
        if not user:
            raise ValueError("User not found")
        if consume:
            rec.delete()
        return user

    def validate_email(self, user):
        # An OTP proves the email, but must not switch a suspended account on.
        blocker = user.sign_in_blocker()
        if blocker:
            raise ValueError(blocker)
        was_active = user.is_active
        user.email_verified_at = timezone.now()
        user.is_active = True
        user.save(update_fields=["email_verified_at", "is_active"])
        if not was_active:
            from api.notifications import welcome_notification
            welcome_notification(user)
        return user

    def _validate_reset_otp(self, email, otp):
        """A reset code is good if it is under RESET_OTP_TTL_MINUTES old, or
        if check-otp accepted it in time and that was under
        RESET_SET_PASSWORD_MINUTES ago."""
        now = timezone.now()
        fresh = now - timedelta(minutes=RESET_OTP_TTL_MINUTES)
        checked = now - timedelta(minutes=RESET_SET_PASSWORD_MINUTES)
        from django.db.models import F, Q
        rec = (UserOtp.objects.filter(email=email, otp=otp)
               .filter(Q(created_at__gte=fresh) |
                       Q(updated_at__gte=checked,
                         updated_at__gt=F("created_at") + timedelta(seconds=1)))
               .order_by("-created_at").first())
        if not rec:
            raise ValueError("Invalid or expired OTP")
        user = User.objects.filter(email=email).first()
        if not user:
            raise ValueError("User not found")
        rec.delete()
        return user

    def reset_password(self, email, otp, new_password):
        user = self._validate_reset_otp(email, otp)
        user.set_password(new_password)
        user.save(update_fields=["password"])
        return user

    def update_profile(self, user, data):
        editable = ["firstname", "lastname", "phone_number", "profile_picture",
                    "country_id", "state_id", "lga_id", "business_name",
                    "business_address", "shop_size", "payment_method", "latitude",
                    "longitude", "bank_name", "bank_code", "account_number", "account_name"]
        for f in editable:
            if f in data and data[f] is not None:
                setattr(user, f, data[f])
        user.save()
        if user.role == Roles.VENDOR and data.get("market_id") is not None:
            from apps.vendors.models import Vendor
            Vendor.objects.update_or_create(user=user, defaults={"market_id": data["market_id"]})
        return user


class LoginService:
    def login_user(self, email, password):
        user = User.objects.filter(email=email.lower()).first()
        if not user or not user.check_password(password):
            raise ValueError("Invalid credentials")
        blocker = user.sign_in_blocker()
        if blocker:
            raise ValueError(blocker)
        if not user.is_active:
            raise ValueError("Account is not active. Please verify your email.")
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        return {"user": user, **issue_tokens(user)}
