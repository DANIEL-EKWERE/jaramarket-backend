from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models

from api.base import AllObjectsManager, TimestampedModel


SUSPENDED_ACCOUNT_MESSAGE = "This account has been suspended. Please contact support."


class Roles:
    ADMIN = "admin"; SUPER_ADMIN = "super_admin"; STATE_ADMIN = "state_admin"
    VENDOR_MANAGER = "vendor_manager"; ACCOUNTS = "accounts"; AUDIT = "audit"
    LOGISTICS = "logistics"; VENDOR = "vendor"; CUSTOMER = "customer"
    QA = "qa"; ACCOUNT = "account"; STATE_REPRESENTATIVE = "state_representative"
    # The person on the bike. Distinct from LOGISTICS, which is the
    # manager who dispatches them -- see ADMIN_ROLES below.
    RIDER = "rider"

    CHOICES = [
        (ADMIN, "Super Admin"), (SUPER_ADMIN, "Super Admin"), (STATE_ADMIN, "State Admin"),
        (VENDOR_MANAGER, "Vendor Manager"), (ACCOUNTS, "Accounts"), (AUDIT, "Audit"),
        (LOGISTICS, "Logistics"), (VENDOR, "Vendor"), (CUSTOMER, "Customer"),
        (QA, "Quality Assurance"), (ACCOUNT, "Account"), (RIDER, "Rider"),
        (STATE_REPRESENTATIVE, "State Representative"),
    ]
    # The only roles a person may choose for themselves when signing up. Every
    # other role is staff, and is only ever granted from the admin dashboard.
    SELF_SIGNUP_ROLES = [CUSTOMER, VENDOR]
    # RIDER is deliberately absent: a rider is the SUBJECT of dispatch, not
    # an operator of it. Including them here would hand every rider the admin
    # dashboard and, through LOGISTICS's own permissions, the ability to see
    # and modify every order in the system.
    ADMIN_ROLES = [SUPER_ADMIN, ADMIN, STATE_ADMIN, VENDOR_MANAGER, ACCOUNTS, AUDIT, LOGISTICS,
                   STATE_REPRESENTATIVE]

    ALL_PERMISSION_SLUGS = [
        "view_dashboard", "view_orders", "manage_orders", "view_users", "manage_users",
        "view_vendors", "manage_vendors", "view_transactions", "manage_transactions",
        "view_wallets", "manage_withdrawals", "view_reports", "view_logistics",
        # Reviewing rider applications. Its own slug rather than reusing
        # manage_users: a logistics manager must be able to approve the
        # riders they dispatch without also gaining the ability to edit
        # every customer account.
        "manage_riders",
        "manage_admins", "manage_roles", "manage_settings", "view_categories", "manage_categories",
        "view_products", "manage_products", "view_ingredients", "manage_ingredients",
        "view_commissions", "manage_commissions",
        "view_service_fees", "manage_service_fees",
        "view_franchises", "manage_franchises",
        "view_representatives", "manage_representatives",
        "view_markets", "manage_markets",
        "send_notifications",
        "view_support", "manage_support",
    ]
    DEFAULT_PERMISSIONS = {
        STATE_ADMIN: ["view_dashboard", "view_orders", "manage_orders", "view_users", "manage_users",
                      "view_vendors", "manage_vendors", "view_transactions", "view_reports",
                      "view_logistics", "manage_riders", "view_categories", "view_products", "view_ingredients",
                      "view_support", "manage_support"],
        VENDOR_MANAGER: ["view_dashboard", "view_vendors", "manage_vendors", "view_orders", "manage_orders",
                         "view_reports", "view_logistics", "view_categories", "view_products", "manage_products",
                         "view_ingredients", "view_markets", "manage_markets"],
        ACCOUNTS: ["view_dashboard", "view_transactions", "view_wallets", "manage_withdrawals", "view_reports"],
        AUDIT: ["view_transactions", "view_wallets", "view_reports", "view_orders"],
        # The logistics MANAGER: runs the dispatch desk.
        LOGISTICS: ["view_orders", "manage_orders", "view_logistics",
                    "manage_riders"],
        # The rider: no dashboard permissions at all. Everything they may do
        # is reachable only through the rider API, which checks the role
        # directly rather than consulting a permission slug.
        RIDER: [],
        # A state rep is a State Admin for their own state -- same abilities,
        # but every dashboard list is filtered to the state(s) they cover
        # (see User.scoped_state_ids / webadmin.scoping).
        STATE_REPRESENTATIVE: ["view_dashboard", "view_orders", "manage_orders", "view_users",
                               "manage_users", "view_vendors", "manage_vendors",
                               "view_reports", "view_logistics", "manage_riders",
                               "view_categories", "view_products", "view_ingredients",
                               "view_support", "manage_support"],
    }

    @classmethod
    def default_permissions(cls, role):
        if role in (cls.ADMIN, cls.SUPER_ADMIN):
            return cls.ALL_PERMISSION_SLUGS
        return cls.DEFAULT_PERMISSIONS.get(role, [])


class Permission(TimestampedModel):
    name = models.CharField(max_length=255, unique=True)
    slug = models.CharField(max_length=255, unique=True)
    group = models.CharField(max_length=255, default="general")
    description = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        db_table = "permissions"

    def __str__(self):
        return self.slug


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra):
        if not email:
            raise ValueError("Users must have an email address")
        user = self.model(email=self.normalize_email(email), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("role", Roles.SUPER_ADMIN)
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("is_active", True)
        extra.setdefault("firstname", "Super")
        extra.setdefault("lastname", "Admin")
        return self.create_user(email, password, **extra)

    def admins(self):    return self.filter(role__in=Roles.ADMIN_ROLES)
    def vendors(self):   return self.filter(role=Roles.VENDOR)
    def customers(self): return self.filter(role=Roles.CUSTOMER)


class User(AbstractBaseUser, PermissionsMixin):
    firstname = models.CharField(max_length=255)
    lastname = models.CharField(max_length=255)
    email = models.EmailField(max_length=255, unique=True)
    phone_number = models.CharField(max_length=255, null=True, blank=True)
    role = models.CharField(max_length=255, default=Roles.CUSTOMER, choices=Roles.CHOICES)
    profile_picture = models.CharField(max_length=255, null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    referral_code = models.CharField(max_length=255, null=True, blank=True)
    referrer = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True,
                                 db_column="referrer_id", related_name="referrals")
    referral_count = models.IntegerField(default=0)

    is_active = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    pin = models.CharField(max_length=191, null=True, blank=True)
    last_login = models.DateTimeField(null=True, blank=True)

    country = models.ForeignKey("geo.Country", on_delete=models.SET_NULL, null=True, blank=True,
                                db_column="country_id", db_constraint=False, related_name="users")
    state = models.ForeignKey("geo.State", on_delete=models.SET_NULL, null=True, blank=True,
                              db_column="state_id", related_name="users")
    lga = models.ForeignKey("geo.Lga", on_delete=models.SET_NULL, null=True, blank=True,
                            db_column="lga_id", related_name="users")
    business_name = models.CharField(max_length=255, null=True, blank=True)
    business_address = models.TextField(null=True, blank=True)
    shop_size = models.CharField(max_length=255, null=True, blank=True)
    payment_method = models.CharField(max_length=255, null=True, blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    bank_name = models.CharField(max_length=255, null=True, blank=True)
    bank_code = models.CharField(max_length=255, null=True, blank=True)
    recipient_code = models.CharField(max_length=255, null=True, blank=True)
    account_number = models.CharField(max_length=255, null=True, blank=True)
    account_name = models.CharField(max_length=255, null=True, blank=True)

    fcm_token = models.CharField(max_length=255, null=True, blank=True)

    # Identifies the one device a vendor is signed in on. Every login writes a
    # fresh value and stamps it into the tokens, so tokens held by a previous
    # phone stop matching and are refused. Vendors accept orders on behalf of
    # a shop, and two phones racing the same offer queue means items accepted
    # twice and no way to tell who actually has the goods.
    active_session_id = models.CharField(max_length=64, null=True, blank=True)

    is_staff = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    permissions_m2m = models.ManyToManyField(Permission, through="UserPermission",
                                             related_name="users", blank=True)

    objects = UserManager()
    all_objects = AllObjectsManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["firstname", "lastname"]

    class Meta:
        db_table = "users"

    def __str__(self):
        return self.name or self.email

    @property
    def name(self):
        return f"{self.firstname} {self.lastname}".strip()

    def is_admin(self):          return self.role in Roles.ADMIN_ROLES
    def is_super_admin(self):    return self.role in (Roles.SUPER_ADMIN, Roles.ADMIN)
    def is_state_admin(self):    return self.role == Roles.STATE_ADMIN
    def is_vendor_manager(self): return self.role == Roles.VENDOR_MANAGER
    def is_accounts(self):       return self.role == Roles.ACCOUNTS
    def is_audit(self):          return self.role == Roles.AUDIT
    def is_logistics(self):      return self.role == Roles.LOGISTICS
    def is_rider(self):          return self.role == Roles.RIDER
    def is_vendor(self):         return self.role == Roles.VENDOR
    def is_customer(self):       return self.role == Roles.CUSTOMER

    def is_suspended(self):
        """Switched off by an admin. Self-signup accounts only start inactive
        until the email is verified, so inactive *after* verification can only
        mean someone turned it off -- and no sign-in route may undo that."""
        return not self.is_active and self.email_verified_at is not None

    def sign_in_blocker(self):
        """Why this account may not sign in by any route, or None."""
        if self.deleted_at:
            return "This account has been deleted."
        if self.is_suspended():
            return SUSPENDED_ACCOUNT_MESSAGE
        return None

    def is_state_representative(self): return self.role == Roles.STATE_REPRESENTATIVE

    @property
    def scoped_state_ids(self):
        """State ids this user's dashboard view is limited to.

        Empty list means unrestricted (every other admin role). State reps
        only ever see data for the state(s) they represent.
        """
        if self.role != Roles.STATE_REPRESENTATIVE:
            return []
        ids = list(self.state_representative.values_list("state_id", flat=True))
        # A rep with no state row configured must not fall through to
        # "unrestricted" -- fall back to their own profile state, else -1
        # (matches nothing) so a misconfiguration can't leak the country.
        if not ids:
            ids = [self.state_id] if self.state_id else [-1]
        return ids

    def has_perm_slug(self, slug):
        if self.is_super_admin():
            return True
        return self.permissions_m2m.filter(slug=slug).exists()

    def has_any_permission(self, slugs):
        return any(self.has_perm_slug(s) for s in slugs)

    def has_all_permissions(self, slugs):
        return all(self.has_perm_slug(s) for s in slugs)

    def sync_default_permissions(self):
        slugs = Roles.default_permissions(self.role)
        self.permissions_m2m.set(Permission.objects.filter(slug__in=slugs))


class UserPermission(TimestampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, db_column="user_id")
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, db_column="permission_id")

    class Meta:
        db_table = "user_permissions"
        unique_together = (("user", "permission"),)

    def __str__(self):
        return f"{self.user} — {self.permission}"


class Admin(TimestampedModel):
    name = models.CharField(max_length=255)
    email = models.EmailField(max_length=255, unique=True)
    password = models.CharField(max_length=255)
    phone = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    remember_token = models.CharField(max_length=100, null=True, blank=True)
    permissions = models.ManyToManyField(Permission, through="AdminPermission", related_name="admins")

    class Meta:
        db_table = "admins"

    def __str__(self):
        return f"{self.name} ({self.email})"


class AdminPermission(TimestampedModel):
    admin = models.ForeignKey(Admin, on_delete=models.CASCADE, db_column="admin_id")
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, db_column="permission_id")

    class Meta:
        db_table = "admin_permissions"

    def __str__(self):
        return f"{self.admin} — {self.permission}"


class UserOtp(TimestampedModel):
    otp = models.CharField(max_length=255)
    email = models.CharField(max_length=255)

    class Meta:
        db_table = "user_otps"

    def __str__(self):
        return f"OTP for {self.email}"


class FCMDevice(User):
    """Proxy model for a dedicated FCM Devices admin section."""
    class Meta:
        proxy = True
        verbose_name = "FCM Device"
        verbose_name_plural = "FCM Devices"
