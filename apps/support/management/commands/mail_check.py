"""Prove outbound email works, before a customer discovers it doesn't.

Password reset is an emailed OTP, so a broken mailer locks people out of
their accounts. That has already happened once here: the Brevo API key was
lost in a copy-paste and nothing reported it, because send_email catches
its own exceptions.

    python manage.py mail_check                 # show config only
    python manage.py mail_check --to me@x.com   # actually send one
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Show the mail configuration and optionally send a test message."

    def add_arguments(self, parser):
        parser.add_argument("--to", help="Send a real test email here.")

    def handle(self, *args, **opts):
        from django.conf import settings

        backend = settings.EMAIL_BACKEND
        password_set = bool(getattr(settings, "EMAIL_HOST_PASSWORD", ""))

        self.stdout.write(self.style.MIGRATE_HEADING("CONFIGURATION"))
        for label, value in [
            ("backend", backend),
            ("host", getattr(settings, "EMAIL_HOST", "")),
            ("port", getattr(settings, "EMAIL_PORT", "")),
            ("user", getattr(settings, "EMAIL_HOST_USER", "")),
            ("password set", password_set),
            ("ssl / tls", "%s / %s" % (getattr(settings, "EMAIL_USE_SSL", ""),
                                       getattr(settings, "EMAIL_USE_TLS", ""))),
            ("from", getattr(settings, "DEFAULT_FROM_EMAIL", "")),
        ]:
            self.stdout.write("  %-14s %s" % (label, value))

        redirect = getattr(settings, "EMAIL_TEST_REDIRECT", "")
        if redirect:
            self.stdout.write(self.style.WARNING(
                "\n  EMAIL_TEST_REDIRECT is set to %s -- EVERY outbound mail\n"
                "  goes there instead of to the customer. Unset it in\n"
                "  production." % redirect))

        if "console" in backend:
            self.stdout.write(self.style.ERROR(
                "\n  Backend is the CONSOLE one: mail is printed, never sent.\n"
                "  That happens automatically when EMAIL_HOST_PASSWORD is\n"
                "  empty. Set it in cPanel > Setup Python App > Environment\n"
                "  variables, then restart the app."))
        elif not password_set:
            self.stdout.write(self.style.ERROR(
                "\n  SMTP backend with NO password -- authentication will "
                "fail."))

        # The sender must match the authenticated mailbox or the server
        # rejects it as a forged sender; a mismatch is easy to miss.
        sender = getattr(settings, "DEFAULT_FROM_EMAIL", "")
        user = getattr(settings, "EMAIL_HOST_USER", "")
        if user and user not in sender:
            self.stdout.write(self.style.WARNING(
                "\n  DEFAULT_FROM_EMAIL (%s) does not contain the SMTP user\n"
                "  (%s). Most servers reject that as a forged sender."
                % (sender, user)))

        if not opts["to"]:
            self.stdout.write(
                "\nPass --to you@example.com to send a real test message.")
            return

        self.stdout.write(self.style.MIGRATE_HEADING("\nSENDING"))
        from django.core.mail import send_mail
        try:
            sent = send_mail(
                "JaraMarket mail check",
                "If you are reading this, outbound email works.",
                sender, [opts["to"]], fail_silently=False)
        except Exception as exc:
            self.stdout.write(self.style.ERROR(
                "  FAILED: %s: %s" % (type(exc).__name__, exc)))
            self.stdout.write(
                "\n  Common causes:\n"
                "    535 auth failed  -> wrong mailbox password\n"
                "    Connection refused / timeout -> wrong host or port,\n"
                "       or the host blocks outbound SMTP\n"
                "    SSL error on 587 -> use 465, or set EMAIL_PORT=587 and\n"
                "       let STARTTLS apply")
            return

        if sent:
            self.stdout.write(self.style.SUCCESS(
                "  Accepted by the server. Check %s (and its spam folder)."
                % opts["to"]))
        else:
            self.stdout.write(self.style.ERROR(
                "  send_mail reported 0 messages sent."))
