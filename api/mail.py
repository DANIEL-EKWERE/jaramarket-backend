"""An SMTP backend that works on Python 3.12.

Django 3.2's SMTP backend hands `keyfile`/`certfile` to smtplib. Python
3.12 removed those arguments from both `SMTP_SSL.__init__` and
`SMTP.starttls`, so on a Django 3.2 + Python 3.12 server -- which is what
production is -- every send dies with:

    TypeError: SMTP_SSL.__init__() got an unexpected keyword argument 'keyfile'

It fails on port 587 too, because starttls lost the same arguments, so
switching ports is not a way out.

Django 4.0 replaced them with an `ssl.SSLContext`; this does the same
thing for the version actually deployed. It subclasses rather than
reimplements, so everything else -- connection reuse, fail_silently,
message conversion -- stays Django's.

Harmless once the server is upgraded: newer Django builds its own context
and this override simply does the equivalent. The real fix is still to
run the Django version in requirements.txt.
"""
import smtplib
import ssl

from django.core.mail.backends.smtp import EmailBackend as _DjangoSMTPBackend


class Python312SMTPBackend(_DjangoSMTPBackend):
    def open(self):
        if self.connection:
            # Already open, and Django's contract is to report that it did
            # not open a new one.
            return False

        params = {}
        if self.timeout is not None:
            params["timeout"] = self.timeout

        context = None
        if self.use_ssl or self.use_tls:
            # Honour explicitly configured certs if they are set; otherwise
            # the system trust store, which is what a cPanel mailbox with a
            # real certificate needs.
            context = ssl.create_default_context()
            if self.ssl_certfile:
                context.load_cert_chain(self.ssl_certfile, self.ssl_keyfile)

        if self.use_ssl:
            params["context"] = context

        try:
            self.connection = self.connection_class(
                self.host, self.port, **params)
            if not self.use_ssl and self.use_tls:
                self.connection.starttls(context=context)
            if self.username and self.password:
                self.connection.login(self.username, self.password)
            return True
        except OSError:
            if not self.fail_silently:
                raise
            return False

    @property
    def connection_class(self):
        return smtplib.SMTP_SSL if self.use_ssl else smtplib.SMTP
