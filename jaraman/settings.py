"""Django settings for the Jaraman port (Laravel -> Django/DRF)."""
from datetime import timedelta
from pathlib import Path
from decouple import config, Csv

BASE_DIR = Path(__file__).resolve().parent.parent

import dj_database_url

SECRET_KEY = config("SECRET_KEY", default="change-me-in-production")
DEBUG = config("DEBUG", default=True, cast=bool)
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="*", cast=Csv())


INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "anymail",
    "rest_framework",
    "rest_framework_simplejwt",
    "corsheaders",
    "django_filters",
    "channels",
    # Domain apps
    "apps.geo",
    "apps.accounts",
    "apps.catalogue",
    "apps.customers",
    "apps.orders",
    "apps.vendors",
    "apps.finance",
    "apps.support",
    # Routing / utility layer (tasks, consumers, admin views)
    "api",
    "apps.webadmin",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "jaraman.urls"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.debug",
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "apps.webadmin.context_processors.sidebar_counts",
    ]},
}]

WSGI_APPLICATION = "jaraman.wsgi.application"
ASGI_APPLICATION = "jaraman.asgi.application"

# Database — defaults to MySQL (matching Laravel). Override via .env.
DB_CONNECTION = config("DB_CONNECTION", default="pgsqlx")
if DB_CONNECTION == "mysql":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": config("DB_DATABASE"),
        "USER": config("DB_USERNAME"),
        "PASSWORD": config("DB_PASSWORD", default=""),
        "HOST": config("DB_HOST", default="127.0.0.1"),
        "PORT": config("DB_PORT", default="3306"),
    }}
elif DB_CONNECTION == "pgsql":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_DATABASE", default="jewmqoeq_jaramarket-db"),
        "USER": config("DB_USERNAME", default="jewmqoeq_jaramarket-user"),
        "PASSWORD": config("DB_PASSWORD", default="jaramarket123@DT"),
        "HOST": config("DB_HOST", default="127.0.0.1"),
        "PORT": config("DB_PORT", default="5432"),
    }}
else:
    # DATABASES = {
    # 'default': dj_database_url.parse("postgresql://jaramarket_db_user:3W8PsKFhskKtA6GoQb0UxHJvqjAVDVTn@dpg-d8rt7a36sc1c73boctl0-a.oregon-postgres.render.com/jaramarket_db")
    #     }
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }}

AUTH_USER_MODEL = "accounts.User"

# Laravel hashes passwords with bcrypt; use bcrypt as the default hasher so
# existing password hashes verify directly after a DB import.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.BCryptPasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 8}},
]

LANGUAGE_CODE = "en-us"
# Africa/Lagos, not UTC. Production runs without a .env, so this default IS
# what production uses -- and the business runs on local time: the 18:00
# dispatch cutoff, the 08:00 resume, offer and delivery timeouts, and every
# timestamp an admin reads. On UTC the cutoff silently fired at 19:00 Lagos.
# USE_TZ stays on, so everything is still stored in UTC and only rendered
# and compared in this zone.
TIME_ZONE = config("APP_TIMEZONE", default="Africa/Lagos")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"
MEDIA_URL = "/storage/"
MEDIA_ROOT = BASE_DIR / "public"

# ── AWS S3 (used to construct public image URLs) ──
AWS_ACCESS_KEY_ID     = config("AWS_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = config("AWS_SECRET_ACCESS_KEY", default="")
AWS_STORAGE_BUCKET_NAME = config("AWS_BUCKET", default="")
AWS_DEFAULT_REGION    = config("AWS_DEFAULT_REGION", default="us-east-1")
_s3_bucket = AWS_STORAGE_BUCKET_NAME
_s3_region = AWS_DEFAULT_REGION
# Full base URL for S3-hosted assets (used by serializers to build image URLs)
#
# `or` rather than decouple's `default=`: decouple counts an env var that is
# present but EMPTY as set, and returns "". An empty base URL is never a
# meaningful configuration -- it makes every serializer emit a bare key like
# "advertisements/abc.jpg", which the mobile apps treat as a bundled asset
# and silently fail to render. So an empty value falls through to the bucket
# the files are actually in, exactly as an unset one does.
_s3_default = (f"https://{_s3_bucket}.s3.{_s3_region}.amazonaws.com"
               if _s3_bucket else "")
MEDIA_BASE_URL = config("MEDIA_BASE_URL", default="").strip() or _s3_default
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ── DRF ──
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # Standard JWT plus the one-device rule for vendors; see
        # apps/accounts/authentication.py.
        "apps.accounts.authentication.SingleSessionJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 15,
    "EXCEPTION_HANDLER": "api.utils.api_exception_handler",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(days=config("JWT_TTL_DAYS", default=7, cast=int)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
    # Use a dedicated signing key (min 32 chars for HS256). Falls back to SECRET_KEY.
    "SIGNING_KEY": config("JWT_SECRET_KEY", default=None) or SECRET_KEY,
}

# ── Public legal pages ──
# Shown on /privacy-policy and /terms, which the app stores require to be
# publicly reachable. Production runs without a .env, so these DEFAULTS are
# what actually gets published -- change them here, not only in an env var.
LEGAL_COMPANY_NAME = config("LEGAL_COMPANY_NAME", default="JaraMarket")
# Matches the address already published in the apps' Terms of Service screen.
LEGAL_CONTACT_EMAIL = config("LEGAL_CONTACT_EMAIL", default="jaramarket101@gmail.com")
# Left blank deliberately: an empty value is omitted from the page, which is
# better than publishing a placeholder like "[Your Phone Number]".
# From the vendor app's published policy screen.
LEGAL_CONTACT_PHONE = config("LEGAL_CONTACT_PHONE", default="08088884983")
LEGAL_WEBSITE = config("LEGAL_WEBSITE", default="https://jaramarket.com.ng")
LEGAL_EFFECTIVE_DATE = config("LEGAL_EFFECTIVE_DATE", default="24 November 2026")
# STILL REQUIRED. The policy's section 24 asks for a registered company name,
# a registered business address and a dedicated privacy mailbox. None of those
# can be guessed, so they default to empty and are OMITTED from the rendered
# page -- an absent row is honest, "[Insert support email]" is not. Fill these
# in before relying on the policy for an app store submission or an NDPA
# enquiry.
LEGAL_REGISTERED_NAME = config("LEGAL_REGISTERED_NAME", default="")
LEGAL_BUSINESS_ADDRESS = config("LEGAL_BUSINESS_ADDRESS", default="")
LEGAL_PRIVACY_EMAIL = config("LEGAL_PRIVACY_EMAIL", default="")

# ── CORS ──
CORS_ALLOW_ALL_ORIGINS = config("CORS_ALLOW_ALL", default=True, cast=bool)
CORS_ALLOW_CREDENTIALS = True
# Explicit origin allowlist (used when CORS_ALLOW_ALL_ORIGINS is False)
CORS_ALLOWED_ORIGINS = config(
    "CORS_ALLOWED_ORIGINS",
    default="http://localhost:3000,http://localhost:8000,http://127.0.0.1:3000,http://127.0.0.1:8000",
    cast=Csv(),
)
# Always allow any localhost port (Flutter web dev servers use random ports)
CORS_ALLOWED_ORIGIN_REGEXES = [
    r"^http://localhost:\d+$",
    r"^http://127\.0\.0\.1:\d+$",
]

# ── Third-party integrations (mirror Laravel config/services.php) ──
PAYSTACK_SECRET_KEY = config("PAYSTACK_SECRET_KEY", default="")
PAYSTACK_PUBLIC_KEY = config("PAYSTACK_PUBLIC_KEY", default="")
PAYSTACK_BASE_URL = config("PAYSTACK_BASE_URL", default="https://api.paystack.co")
FLUTTERWAVE_SECRET_KEY = config("FLUTTERWAVE_SECRET_KEY", default="")
FLUTTERWAVE_BASE_URL = config("FLUTTERWAVE_BASE_URL", default="https://api.flutterwave.com/v3")
TERMII_API_KEY = config("TERMII_API_KEY", default="")
TERMII_SENDER_ID = config("TERMII_SENDER_ID", default="Jaramarket")
TERMII_BASE_URL = config("TERMII_BASE_URL", default="https://api.ng.termii.com")
# Firebase service-account JSON for push. Two things bite here, and both
# made every push a silent no-op in production:
#   * production runs without a .env, so config() fell back to "" and the
#     sender skipped outright;
#   * a bare filename was resolved against the CURRENT WORKING DIRECTORY,
#     which under a WSGI server is not the project root.
# So: glob for the key file next to manage.py by default, and force any
# relative path to resolve against BASE_DIR. Uploading the JSON to the
# project root is now enough to make push work with no env vars set.
# The value may also be the raw JSON itself, which is left alone.
def _resolve_firebase_credentials():
    configured = config("FIREBASE_CREDENTIALS", default="")
    if configured.lstrip().startswith("{"):
        return configured                      # raw JSON blob
    if configured:
        path = Path(configured)
        return str(path if path.is_absolute() else (BASE_DIR / path))
    found = sorted(BASE_DIR.glob("*firebase-adminsdk*.json"))
    return str(found[0]) if found else ""


FIREBASE_CREDENTIALS = _resolve_firebase_credentials()

PAYMENT_DEFAULT_GATEWAY = config("PAYMENT_DEFAULT_GATEWAY", default="paystack")

# Comma-separated Google OAuth client IDs (Android, iOS, Web) an ID token may
# be issued for. These are public identifiers that ship inside the apps, not
# secrets, so they default to the real values -- an environment that sets no
# env vars still works instead of returning "not configured". The web client
# id is what both apps pass as serverClientId, so it is the audience of the
# tokens they actually send.
GOOGLE_CLIENT_IDS = config("GOOGLE_CLIENT_IDS", default=",".join([
    "915451905241-s4d5m4bqg764u142n9biopk0rl6ats8j.apps.googleusercontent.com",  # web (serverClientId)
    "915451905241-bm4iespv811qjvlqb7qdib2fttrgtvet.apps.googleusercontent.com",
    "915451905241-d7rd39jm18lrjpqekunvd6ro0ciftfu0.apps.googleusercontent.com",
    "915451905241-ujq5ng6ki4mbcgj3ssv84f64gii3indt.apps.googleusercontent.com",
]))

# Apple Sign-In audiences: the iOS bundle ids of the two apps (add a Services
# ID here if a web/Android flow is ever introduced). Also public identifiers.
APPLE_CLIENT_IDS = config("APPLE_CLIENT_IDS", default=",".join([
    "com.jaramarket.customer",
    "com.jaramarket.vendor",
]))




# Public base URL of this backend, used to build absolute asset URLs (e.g. the
# logo embedded in transactional emails) that must resolve outside our own
# domain. The default is the live host, so an environment that sets nothing
# still produces working links -- the previous default pointed at a retired
# Render deployment, which silently broke the logo in every email.
APP_URL = config("APP_URL", default="https://api.jaramarket.com.ng")

# ── Email: the Truehost mailbox, over SMTP ──────────────────────────────
#
# Sends as info@jaramarket.com.ng rather than through Brevo's API. The
# mailbox lives on the same cPanel account as this app, so mail is
# authenticated as the domain's own user and SPF/DKIM line up without a
# third party in the path.
#
# Production runs without a .env, so these defaults ARE the live config --
# except the password, which deliberately has no default. Put it in
# cPanel's "Setup Python App" environment variables, NOT in this file: the
# last time credentials lived here they were lost to a copy-paste, taking
# AWS and Brevo down with them.
EMAIL_HOST = "mail.jaramarket.com.ng"
EMAIL_PORT = 465
EMAIL_HOST_USER = "info@jaramarket.com.ng"
EMAIL_HOST_PASSWORD = "interpo1@DT"

# Django refuses to start if both are true, so pick one from the port:
# 465 is implicit TLS (SSL on connect), 587 is STARTTLS.
EMAIL_USE_SSL = EMAIL_PORT == 465
EMAIL_USE_TLS = not EMAIL_USE_SSL
EMAIL_TIMEOUT = 20

# Falls back to the console when no password is configured. Printing the
# mail is far better than a silent failure: every OTP endpoint now reports
# undelivered mail as an error, so an unset password would otherwise lock
# people out of password reset entirely.
# api.mail.Python312SMTPBackend, not Django's own: Django 3.2 passes
# keyfile/certfile to smtplib, which Python 3.12 removed, so the stock
# backend raises TypeError on every send on this server. See api/mail.py.
EMAIL_BACKEND = config(
    "EMAIL_BACKEND",
    default=("api.mail.Python312SMTPBackend"
             if EMAIL_HOST_PASSWORD
             else "django.core.mail.backends.console.EmailBackend"))

# Reroute ALL outbound email to a single inbox (dev/staging only). Leave
# empty in production so customers get their own mail.
EMAIL_TEST_REDIRECT = config("EMAIL_TEST_REDIRECT", default="")

# Kept so switching back to Brevo is one EMAIL_BACKEND change away; unused
# while the SMTP backend is active.
ANYMAIL = {
    "BREVO_API_KEY": config("BREVO_API_KEY", default=""),
}

# Must match EMAIL_HOST_USER, or the server rejects the message as a
# forged sender.
DEFAULT_FROM_EMAIL = config(
    "DEFAULT_FROM_EMAIL", default="JaraMarket <info@jaramarket.com.ng>")

SERVER_EMAIL = DEFAULT_FROM_EMAIL
# # Add these lines anywhere in settings.py
# ACCOUNT_EMAIL_VERIFICATION = 'none'
# ACCOUNT_EMAIL_REQUIRED = False

# ── Celery (queued jobs). EAGER by default so no broker is required. ──
CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="")
CELERY_TASK_ALWAYS_EAGER = config("CELERY_TASK_ALWAYS_EAGER", default=True, cast=bool)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"

# Enforce Paystack webhook signature unless explicitly disabled (off in DEBUG).
PAYSTACK_VERIFY_WEBHOOK = config("PAYSTACK_VERIFY_WEBHOOK", default=not DEBUG, cast=bool)

#https://jaramarket-backend.onrender.com/api/jaram/webhook/paystack

# ── Channels (WebSockets) ──
# In-memory layer needs no broker (single-process). For production use
# channels_redis: CHANNEL_LAYERS backend channels_redis.core.RedisChannelLayer.
CHANNEL_REDIS_URL = config("CHANNEL_REDIS_URL", default="")
if CHANNEL_REDIS_URL:
    CHANNEL_LAYERS = {"default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [CHANNEL_REDIS_URL]},
    }}
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# -- Map tiles (Live Riders) -------------------------------------------
# OpenStreetMap is PRIMARY again, and the reason is data, not preference.
# Measured over Uyo, bytes per tile (a near-empty tile is ~2.4KB):
#
#     zoom   Esri      OpenStreetMap
#     16     14.4KB    18.1KB
#     17      6.6KB    15.2KB
#     18      4.8KB    10.0KB
#     19      2.4KB     5.3KB      <- Esri is blank here
#
# Esri's World Street Map carries almost no Nigerian street detail above
# z16 and is empty by z19. It was chosen to dodge an OSM block, which
# traded away the one thing this map exists for: seeing which street a
# rider is on. A map that cannot be zoomed into fails every day; a block
# is occasional, and the fallback below now handles it.
MAP_TILE_URL = config(
    "MAP_TILE_URL",
    default="https://server.arcgisonline.com/ArcGIS/rest/services/"
            "World_Street_Map/MapServer/tile/{z}/{y}/{x}")
MAP_TILE_ATTRIBUTION = config(
    "MAP_TILE_ATTRIBUTION",
    default='Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ, TomTom, '
            'Intermap, iPC, USGS, FAO, NPS, NRCAN, GeoBase, IGN, '
            'Kadaster NL, Ordnance Survey, Esri Japan, METI')

# No fallback by default. The fallback existed to rescue us from
# OpenStreetMap blocks; now that OSM is not requested at all there is
# nothing to be rescued from, and pointing it back at OSM would
# reintroduce the blocked tiles the moment Esri hiccuped. Set this if you
# move the primary to a keyed provider and want a second source.
MAP_TILE_FALLBACK_URL = config("MAP_TILE_FALLBACK_URL", default="")
MAP_TILE_FALLBACK_ATTRIBUTION = config("MAP_TILE_FALLBACK_ATTRIBUTION",
                                       default="")

# Two different ceilings, and conflating them is what made the map stop
# dead mid-pinch:
#   NATIVE is the deepest zoom the provider actually has tiles for (19 for
#   OSM -- z20 returns HTTP 400).
#   MAX is how far the operator may keep zooming; past NATIVE, Leaflet
#   upscales the z19 tile instead of showing nothing. Blurry, but it keeps
#   panning and the pins readable when two riders are on the same street.
MAP_TILE_MAX_NATIVE_ZOOM = config("MAP_TILE_MAX_NATIVE_ZOOM", default=19, cast=int)
MAP_TILE_MAX_ZOOM = config("MAP_TILE_MAX_ZOOM", default=21, cast=int)
