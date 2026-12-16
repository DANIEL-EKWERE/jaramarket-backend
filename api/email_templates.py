"""HTML email builder for all transactional emails."""
from django.conf import settings

BRAND_COLOR = "#2E7D32"
BRAND_NAME = "Jaramarket"
# The email logo is a FLATTENED copy with a white plate baked in, not the
# transparent brand PNG. The wordmark is dark grey, so on a transparent
# background a dark-mode client darkens the header behind it and "Jara"
# disappears -- leaving only the orange "Market". Clients override CSS
# backgrounds; they can't override pixels.
LOGO_URL = f"{settings.APP_URL}/static/email/jaramarket_logo_email.png"


def _base(title, content_html):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<meta name="color-scheme" content="light"/>
<meta name="supported-color-schemes" content="light"/>
<title>{title}</title>
<style>
  /* Apple Mail and Outlook honour this and leave the light design alone.
     Gmail ignores it, which is why the logo carries its own white plate. */
  :root {{ color-scheme: light; supported-color-schemes: light; }}
</style>
</head>
<body style="margin:0;padding:0;background:#f4f4f4;font-family:Arial,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f4;padding:30px 0;">
  <tr><td align="center">
    <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:8px;overflow:hidden;max-width:600px;width:100%;">
      <!-- Header -->
      <tr>
        <td style="background:#ffffff;padding:24px 32px 16px;text-align:center;border-bottom:3px solid {BRAND_COLOR};">
          <img src="{LOGO_URL}" alt="{BRAND_NAME}" width="150"
               style="display:block;margin:0 auto;max-width:150px;height:auto;background:#ffffff;"/>
        </td>
      </tr>
      <!-- Body -->
      <tr>
        <td style="padding:32px;">
          {content_html}
        </td>
      </tr>
      <!-- Footer -->
      <tr>
        <td style="background:#f9f9f9;padding:16px 32px;text-align:center;border-top:1px solid #eeeeee;">
          <p style="color:#999999;font-size:12px;margin:0;">
            &copy; {BRAND_NAME}. You received this email because you have an account with us.<br/>
            If you did not request this, please ignore or contact support.
          </p>
        </td>
      </tr>
    </table>
  </td></tr>
</table>
</body>
</html>"""


def _h2(text):
    return f'<h2 style="color:#333333;margin:0 0 16px 0;font-size:20px;">{text}</h2>'


def _p(text):
    return f'<p style="color:#555555;font-size:15px;line-height:1.6;margin:0 0 12px 0;">{text}</p>'


def _box(content, color="#f0f7f0", border="#2E7D32"):
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:16px 0;">
  <tr>
    <td style="background:{color};border-left:4px solid {border};padding:16px 20px;border-radius:4px;">
      {content}
    </td>
  </tr>
</table>"""


def _button(text, url="#"):
    return f"""
<table cellpadding="0" cellspacing="0" style="margin:24px 0;">
  <tr>
    <td style="background:{BRAND_COLOR};border-radius:6px;padding:12px 28px;">
      <a href="{url}" style="color:#ffffff;text-decoration:none;font-size:15px;font-weight:bold;">{text}</a>
    </td>
  </tr>
</table>"""


def _row(label, value):
    return f"""
<tr>
  <td style="padding:8px 0;color:#888888;font-size:14px;width:40%;">{label}</td>
  <td style="padding:8px 0;color:#333333;font-size:14px;font-weight:bold;">{value}</td>
</tr>"""


def _table(*rows):
    inner = "".join(rows)
    return f'<table width="100%" cellpadding="0" cellspacing="0" style="margin:16px 0;border-top:1px solid #eeeeee;border-bottom:1px solid #eeeeee;">{inner}</table>'


# ── Welcome / Registration ────────────────────────────────────────────────────

def welcome_email(firstname):
    body = (
        _h2(f"Welcome to {BRAND_NAME}, {firstname}! 🎉")
        + _p("Your account has been created successfully. We're excited to have you on board.")
        + _p("You can now browse fresh ingredients, place orders, and enjoy seamless delivery right to your doorstep.")
        + _p("If you have any questions, our support team is always here to help.")
        + _p(f"Welcome to the {BRAND_NAME} family!")
    )
    return _base("Welcome to Jaramarket", body)


# ── OTP ───────────────────────────────────────────────────────────────────────

def otp_email(otp, purpose="verify your email", ttl_minutes=15):
    body = (
        _h2("Your One-Time Password")
        + _p(f"Use the OTP below to {purpose}. It expires in <strong>{ttl_minutes} minutes</strong>.")
        + _box(
            f'<p style="margin:0;font-size:36px;font-weight:bold;color:{BRAND_COLOR};letter-spacing:8px;text-align:center;">{otp}</p>',
            color="#f0f7f0", border=BRAND_COLOR
        )
        + _p("If you did not request this OTP, please ignore this email and secure your account.")
    )
    return _base("Your Jaramarket OTP", body)


# ── Orders ────────────────────────────────────────────────────────────────────

def order_placed_email(firstname, order_ref, total, items_count,
                       resume_text=None, closure_lead=None):
    """`resume_text` is set when the order fell outside the dispatch window --
    say when shopping actually starts rather than implying it's underway.

    `closure_lead` carries WHY it was deferred ("We're not open yet." before opening,
    "We've closed for the day." after the cutoff). The two are not
    interchangeable: an order placed at 06:44 waits about an hour, and
    telling that customer we have closed for the day describes an overnight
    wait that is not happening.
    """
    lead = (f"Hi {firstname}, we've received your order — thank you."
            if resume_text else
            f"Hi {firstname}, your order has been received and is being processed.")
    closure = closure_lead or "We've closed for the day."
    body = (
        _h2("Order Placed Successfully!")
        + _p(lead)
        + _table(
            _row("Order Reference", f"#{order_ref}"),
            _row("Total Amount", f"₦{total:,.2f}"),
            _row("Items", str(items_count)),
            _row("Status", "Scheduled" if resume_text else "Pending"),
        )
        + (_box(_p(f"<strong>{closure}</strong> Your order is "
                   f"safe with us — our vendors start shopping it "
                   f"<strong>{resume_text}</strong>. Nothing extra has been "
                   f"charged, and we'll let you know the moment a vendor "
                   f"picks it up."),
                color="#fff8e7", border="#e6a700")
           if resume_text else
           _p("You will receive a notification once a vendor picks up your order."))
    )
    return _base("Order Placed", body)


def order_status_email(firstname, order_ref, status, message=None):
    status_colors = {
        "processing": ("#1565C0", "#e3f2fd"),
        "completed":  (BRAND_COLOR, "#f0f7f0"),
        "cancelled":  ("#c62828", "#ffebee"),
        "pending":    ("#e65100", "#fff3e0"),
    }
    color, bg = status_colors.get(status, ("#333333", "#f9f9f9"))
    body = (
        _h2(f"Order {status.title()}")
        + _p(f"Hi {firstname}, your order status has been updated.")
        + _table(
            _row("Order Reference", f"#{order_ref}"),
            _row("New Status", f'<span style="color:{color};font-weight:bold;">{status.upper()}</span>'),
        )
        + (f'<p style="color:#555555;font-size:15px;margin:12px 0;">{message}</p>' if message else "")
        + _p("Open the Jaramarket app to view your order details.")
    )
    return _base(f"Order {status.title()}", body)


def order_cancelled_refund_email(firstname, order_ref, amount):
    body = (
        _h2("Order Cancelled — Refund Processed")
        + _p(f"Hi {firstname}, your order has been cancelled and a refund has been credited to your wallet.")
        + _table(
            _row("Order Reference", f"#{order_ref}"),
            _row("Refund Amount", f"₦{amount:,.2f}"),
            _row("Refund Destination", "Jaramarket Wallet"),
        )
        + _p("Your wallet balance has been updated. You can use it for future orders.")
    )
    return _base("Order Cancelled — Refund", body)


def order_item_unavailable_email(firstname, order_ref, item_names):
    """Sent when no market could source items in the customer's order, so they
    can pick replacements in the app rather than waiting indefinitely.

    Takes every affected item at once -- one order used to produce one email
    per item, which meant several near-identical mails landing together.
    """
    if isinstance(item_names, str):
        item_names = [item_names]
    names = list(dict.fromkeys(item_names))   # keep order, drop repeats

    if len(names) == 1:
        lead = _p(f"Unfortunately <strong>{names[0]}</strong> in your order "
                  f"<strong>#{order_ref}</strong> is currently unavailable — none "
                  f"of the markets near you can supply it right now.")
    else:
        listed = "".join(
            f'<li style="margin:4px 0;color:#555555;font-size:15px;">'
            f'<strong>{n}</strong></li>' for n in names)
        lead = (_p(f"Unfortunately these items in your order "
                   f"<strong>#{order_ref}</strong> are currently unavailable — none "
                   f"of the markets near you can supply them right now:")
                + f'<ul style="margin:0 0 12px 20px;padding:0;">{listed}</ul>')

    body = (
        _h2(f"Hi {firstname},")
        + lead
        + _p("Open the Jara Market app and tap <strong>Replace</strong> on "
             f"{'that item' if len(names) == 1 else 'each item'} to choose "
             "an alternative. Any price difference is settled with your wallet "
             "automatically, and the rest of your order continues as normal.")
    )
    return _base("Action Needed — Item Unavailable", body)


def ticket_reply_email(firstname, subject, reply_text):
    """Support's answer to a help ticket."""
    body = (
        _h2(f"Hi {firstname},")
        + _p(f"Our support team has replied to your ticket "
             f"<strong>{subject}</strong>:")
        + _box(_p(reply_text))
        + _p("You can reply from the Help &amp; Support screen in the Jara Market app, "
             "and we'll pick it up from there.")
    )
    return _base("Support Replied", body)


def order_item_forgone_email(firstname, order_ref, item_name, refund, new_total,
                             automatic=False):
    lead = (f"No replacement was chosen in time, so <strong>{item_name}</strong> "
            f"was removed from your order <strong>#{order_ref}</strong> and "
            f"refunded."
            if automatic else
            f"You removed <strong>{item_name}</strong> from your order "
            f"<strong>#{order_ref}</strong> because it could not be sourced.")
    body = (
        _h2(f"Hi {firstname},")
        + _p(lead)
        + _table(
            _row("Refunded to Wallet", f"₦{float(refund):,.2f}"),
            _row("New Order Total", f"₦{float(new_total):,.2f}"),
        )
        + _p("The rest of your order continues as normal — we'll keep you posted "
             "as vendors pick up the remaining items.")
    )
    return _base("Item Removed", body)


def new_order_vendor_email(vendor_name, order_ref, items_count):
    body = (
        _h2("You Have a New Order!")
        + _p(f"Hi {vendor_name}, a customer just placed an order that matches your categories.")
        + _table(
            _row("Order Reference", f"#{order_ref}"),
            _row("Items", str(items_count)),
        )
        + _p("Open the Jaramarket vendor app to view and accept the order before another vendor picks it up.")
    )
    return _base("New Order Available", body)


# ── Wallet ────────────────────────────────────────────────────────────────────

def wallet_funded_email(firstname, amount, balance, reference,
                        gross=None, fee=0):
    """`amount` is what landed in the wallet.

    When the payment processor took a cut, `gross`/`fee` itemise it. Showing
    only the credited figure against a larger amount on the customer's bank
    statement reads as a shortfall, so the deduction is spelled out.
    """
    rows = []
    if fee and float(fee) > 0:
        rows.append(_row("Amount Paid", f"₦{float(gross or amount):,.2f}"))
        rows.append(_row("Payment Charge", f"−₦{float(fee):,.2f}"))
    rows.append(_row("Amount Credited", f"₦{float(amount):,.2f}"))
    rows.append(_row("New Balance", f"₦{float(balance):,.2f}"))
    rows.append(_row("Reference", str(reference)))

    body = (
        _h2("Wallet Funded Successfully")
        + _p(f"Hi {firstname}, your Jaramarket wallet has been credited.")
        + _table(*rows)
        + (_p("The payment charge is what your bank/card processor deducts "
              "for the transfer. It is not a Jaramarket fee.")
           if fee and float(fee) > 0 else "")
        + _p("You can now use your wallet balance to place orders on Jaramarket.")
    )
    return _base("Wallet Funded", body)


def wallet_debit_email(firstname, amount, balance, reference, reason):
    body = (
        _h2("Wallet Debited")
        + _p(f"Hi {firstname}, your Jaramarket wallet has been debited.")
        + _table(
            _row("Amount Debited", f"₦{float(amount):,.2f}"),
            _row("New Balance", f"₦{float(balance):,.2f}"),
            _row("Reason", reason),
            _row("Reference", str(reference)),
        )
        + _p("If you did not authorise this transaction, please contact support immediately.")
    )
    return _base("Wallet Debited", body)


def wallet_credit_email(firstname, amount, balance, reference, reason):
    body = (
        _h2("Wallet Credited")
        + _p(f"Hi {firstname}, your Jaramarket wallet has been credited.")
        + _table(
            _row("Amount Credited", f"₦{float(amount):,.2f}"),
            _row("New Balance", f"₦{float(balance):,.2f}"),
            _row("Reason", reason),
            _row("Reference", str(reference)),
        )
    )
    return _base("Wallet Credited", body)


# ── Payments / Transfers ──────────────────────────────────────────────────────

def transfer_initiated_email(firstname, amount, bank_name, account_number):
    body = (
        _h2("Withdrawal Initiated")
        + _p(f"Hi {firstname}, your withdrawal request is being processed.")
        + _table(
            _row("Amount", f"₦{float(amount):,.2f}"),
            _row("Bank", str(bank_name or "—")),
            _row("Account Number", str(account_number)),
            _row("Status", "Pending"),
        )
        + _p("You will be notified once the transfer is completed.")
    )
    return _base("Withdrawal Initiated", body)


def transfer_success_email(firstname, amount, reference):
    body = (
        _h2("Withdrawal Successful ✓")
        + _p(f"Hi {firstname}, your withdrawal has been completed successfully.")
        + _table(
            _row("Amount", f"₦{float(amount):,.2f}"),
            _row("Reference", str(reference)),
            _row("Status", '<span style="color:#2E7D32;font-weight:bold;">SUCCESS</span>'),
        )
    )
    return _base("Withdrawal Successful", body)


def transfer_failed_email(firstname, amount, reference):
    body = (
        _h2("Withdrawal Failed")
        + _p(f"Hi {firstname}, your withdrawal could not be completed. Your wallet has been refunded.")
        + _table(
            _row("Amount", f"₦{float(amount):,.2f}"),
            _row("Reference", str(reference)),
            _row("Status", '<span style="color:#c62828;font-weight:bold;">FAILED</span>'),
        )
        + _p("The amount has been returned to your Jaramarket wallet. Please try again or contact support.")
    )
    return _base("Withdrawal Failed — Refunded", body)
