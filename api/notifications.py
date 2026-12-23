"""
Notification send-side — the dispatch half of the Laravel Notification / Mail /
Firebase stack.

  * notify()           writes a row to the `notifications` table (uuid PK, morphs
                       notifiable, JSON data) exactly like Laravel's database channel.
  * send_email()       uses Django's mail backend (console by default; SMTP via env).
  * FirebasePush.send  structured FCM HTTP v1 call (no-op without credentials).
  * Termii (in services.py) covers SMS.

These mirror App\\Notifications\\* (OrderStatusNotification, WalletNotification,
OtpNotification, ...) and App\\Services\\Firebase\\FirebaseNotificationService.
"""
import json
import uuid

import requests
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from apps.support.models import Notification

USER_TYPE = "App\\Models\\User"


def notify(user, type_name, data, channels=("database",)):
    """
    Create a notification for `user`. `type_name` mirrors the Laravel
    notification class name (stored in the `type` column); `data` is a dict
    serialised to the JSON `data` column.
    """
    results = {}
    if "database" in channels:
        results["notification"] = Notification.objects.create(
            id=uuid.uuid4(),
            type=f"App\\Notifications\\{type_name}",
            notifiable_type=USER_TYPE,
            notifiable_id=user.id,
            data=json.dumps(data),
            read_at=None,
        )
    if "mail" in channels and user.email:
        subject = data.get("title", "Jaramarket notification")
        body = data.get("message", "")
        results["mail"] = send_email(user.email, subject, body)
    if "fcm" in channels:
        # A push that goes nowhere used to leave no trace at all, which is
        # how a misconfigured server looked identical to a working one. Say
        # why it was dropped.
        if getattr(user, "fcm_token", None):
            results["fcm"] = FirebasePush().send(user.fcm_token, data.get("title", ""),
                                                 data.get("message", ""), data)
        else:
            import logging
            logging.getLogger(__name__).warning(
                "Push skipped for user %s (%s): no fcm_token registered on the "
                "account -- the app has not called /fcm-token since login.",
                user.id, user.email)
            results["fcm"] = {"skipped": True, "reason": "no fcm_token on user"}
    # Live WebSocket push (mirrors Laravel broadcast on the private user channel)
    results["broadcast"] = broadcast_to_user(user.id, data)
    return results


def send_email(to, subject, body, html=None):
    # EMAIL_TEST_REDIRECT reroutes every outbound mail to one inbox so
    # testing against real data can't spam real customers. Unset (the
    # production default) means normal delivery.
    redirect_to = getattr(settings, "EMAIL_TEST_REDIRECT", "")
    if redirect_to:
        subject = f"[to: {to}] {subject}"
        to = redirect_to
    try:
        send_mail(subject, body,
                  getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@jaraman.local"),
                  [to], html_message=html, fail_silently=False)
        return {"sent": True}
    except Exception as exc:
        import logging
        logging.getLogger(__name__).error("Email send failed to %s: %s", to, exc)
        return {"sent": False, "error": str(exc)}


# Customer-facing names for each stage.
#
# The raw status values are warehouse vocabulary and must never be shown as-is.
# "delivered" in particular means the VENDORS dropped the goods at our hub --
# to a customer that reads as "my food has arrived", which it has not. The
# stage an admin approves is the point shopping is finished, so that is what
# it says.
ORDER_STATUS_LABELS = {
    "pending": "Order placed",
    "processing": "Shopping started",
    "delivered": "Items at our hub",
    "completed": "Shopping completed",
    "in_transit": "Out for delivery",
    "received": "Order complete",
    "cancelled": "Order cancelled",
}


# ── Convenience builders mirroring the Laravel notification classes ──

def order_status_notification(user, order, status):
    from .email_templates import order_status_email, order_cancelled_refund_email
    # Named by its contents rather than its reference -- see _order_label.
    # Upper-case only the first letter: str.capitalize() would lower-case the
    # rest and turn "Egusi Soup" into "egusi soup".
    raw_label = _order_label(order)
    label = raw_label[:1].upper() + raw_label[1:]
    messages = {
        "pending":    f"{label} has been placed successfully.",
        "processing": f"{label} is being shopped for now.",
        "delivered":  f"{label} has been shopped and is at our hub for checks.",
        "completed":  f"{label}: shopping is complete and approved. We're "
                      f"preparing it for delivery.",
        "in_transit": f"{label} is out for delivery.",
        "received":   f"{label} is complete. Enjoy!",
        "cancelled":  f"{label} has been cancelled.",
    }
    msg = messages.get(status, f"{label} is now {status}.")
    title = ORDER_STATUS_LABELS.get(status, f"Order {status.title()}")
    result = notify(user, "OrderStatusNotification", {
        "type": "order_status", "title": title,
        "message": msg, "order_id": str(order.id), "status": status,
    }, channels=("database", "fcm"))
    if status == "cancelled":
        html = order_cancelled_refund_email(user.firstname or user.email, order.reference, order.total)
        send_email(user.email,
                   f"Your {_order_title(order)} was cancelled — refund processed",
                   msg, html=html)
    else:
        html = order_status_email(user.firstname or user.email, order.reference, status, msg)
        send_email(user.email, f"Your {_order_title(order)} — {title}",
                   msg, html=html)
    return result


def order_item_status_notification(user, order_item, status):
    """One line of an order moved on.

    "An item in your order is now processing" told the customer nothing --
    not which item, and not what it means for them. Name the item, and say
    what happened in plain words.
    """
    name = _order_item_label(order_item)
    dish = (order_item.product.name
            if order_item.product_id and order_item.product else None)
    # A food order explodes into ingredient rows, so an ingredient on its own
    # is confusing -- anchor it to the dish it belongs to.
    subject = f"{name} for your {dish}" if dish and dish != name else name

    wording = {
        "processing": (f"{subject} is being shopped for now.", "Shopping started"),
        "delivered": (f"{subject} has been shopped and is at our hub.",
                      "Shopping done"),
        "completed": (f"{subject} is confirmed and on its way.", "Item confirmed"),
        "cancelled": (f"{subject} was removed from your order.", "Item removed"),
    }
    msg, title = wording.get(
        status, (f"{subject} is now {status}.", "Item update"))

    return notify(user, "OrderItemStatusNotification", {
        "type": "order_item_status", "title": title,
        "message": msg, "order_item_id": str(order_item.id),
        "order_id": str(order_item.order_id), "item_name": name,
        "status": status,
    }, channels=("database", "fcm"))


def _order_contents(order, max_names=2):
    """Just the food in an order: "Egusi Soup", "Egusi Soup and Rice",
    "Egusi Soup, Rice and 2 more".

    No possessive, so the same phrase works for a customer ("your X order")
    and a vendor ("a new X order"). None when nothing is nameable.
    """
    names = []
    for item in order.items.all():
        if item.status == "cancelled":
            continue
        name = (item.product.name if item.product_id and item.product
                else (item.ingredient.name if item.ingredient_id and item.ingredient
                      else None))
        if name and name not in names:
            names.append(name)
    if not names:
        return None
    if len(names) <= max_names:
        return " and ".join(names)
    return (f"{', '.join(names[:max_names])} and "
            f"{len(names) - max_names} more")


def _order_title(order, max_names=2):
    """How an order is named in an email SUBJECT: "Egusi Soup order".

    No possessive and no leading capital assumption, so it drops into a
    subject line cleanly. Subjects used to lead with the reference, which
    a customer has never seen before and cannot match to anything they
    did. The reference is still in every email body's details table, so
    support can still be given it.
    """
    contents = _order_contents(order, max_names)
    return f"{contents} order" if contents else f"order #{order.reference}"


def _order_label(order, max_names=2):
    """Name an order by what's in it.

    "Your order #ORD-8US4KQ..." means nothing to a customer -- they remember
    the food, not the reference. Falls back to the reference only when there
    is nothing nameable (and it still travels in the payload either way, so
    support can always look it up).
    """
    contents = _order_contents(order, max_names)
    return f"your {contents} order" if contents else f"order #{order.reference}"


def _order_item_label(order_item):
    if order_item.ingredient_id and order_item.ingredient:
        return order_item.ingredient.name
    if order_item.product_id and order_item.product:
        return order_item.product.name
    return "An item"


def order_items_unavailable_notification(user, order, order_items):
    """Tell the customer which items can't be sourced so they can replace them.

    Deliberately ONE notification (and one email) covering every affected
    item in the order. Dispatch resolves items individually and recurses, so
    notifying per item meant a customer with a 9-item order got 9 pushes --
    several naming the same ingredient, because a food order repeats an
    ingredient across dishes.
    """
    from .email_templates import order_item_unavailable_email

    order_items = list(order_items)
    if not order_items:
        return None
    names = list(dict.fromkeys(_order_item_label(i) for i in order_items))

    if len(names) == 1:
        msg = f"{names[0]} is unavailable. Tap to choose a replacement."
    elif len(names) == 2:
        msg = f"{names[0]} and {names[1]} are unavailable. Tap to choose replacements."
    else:
        msg = (f"{names[0]}, {names[1]} and {len(names) - 2} more "
               f"{'item is' if len(names) - 2 == 1 else 'items are'} unavailable. "
               f"Tap to choose replacements.")

    result = notify(user, "OrderItemUnavailableNotification", {
        "type": "order_item_unavailable",
        "title": "Item Unavailable" if len(names) == 1 else "Items Unavailable",
        "message": msg, "order_id": str(order.id),
        # Kept for the single-item case so the app can deep-link straight to
        # the item; the app falls back to the order for a batch.
        "order_item_id": str(order_items[0].id) if len(order_items) == 1 else "",
        "order_item_ids": ",".join(str(i.id) for i in order_items),
        "item_count": str(len(names)),
        "status": "unavailable",
    }, channels=("database", "fcm"))

    if user.email:
        html = order_item_unavailable_email(user.firstname or user.email,
                                            order.reference, names)
        what = "an item" if len(names) == 1 else "items"
        send_email(user.email,
                   f"Action needed: {what} in your {_order_title(order)}",
                   msg, html=html)
    return result


def order_item_forgone_notification(user, order, order_item, refund,
                                    automatic=False):
    """An unavailable item left the order and the money went back.

    `automatic` means the replace window ran out rather than the customer
    choosing -- they need to be told WHY it happened, not congratulated on a
    decision they didn't make.
    """
    from .email_templates import order_item_forgone_email

    name = _order_item_label(order_item)
    label = _order_label(order)
    if automatic:
        title = "Item Removed Automatically"
        msg = (f"No replacement was chosen in time, so {name} was removed from "
               f"{label}. ₦{refund:,.2f} has been returned to your wallet.")
    else:
        title = "Item Removed"
        msg = (f"{name} was removed from {label}. "
               f"₦{refund:,.2f} has been returned to your wallet.")

    result = notify(user, "OrderItemForgoneNotification", {
        "type": "order_item_forgone", "title": title,
        "message": msg, "order_id": str(order.id),
        "order_item_id": str(order_item.id),
        "refund": str(refund), "status": "cancelled",
        "automatic": "1" if automatic else "",
    }, channels=("database", "fcm"))
    if user.email:
        html = order_item_forgone_email(user.firstname or user.email,
                                        order.reference, name, refund,
                                        order.total, automatic=automatic)
        send_email(user.email,
                   f"Item removed from your {_order_title(order)}",
                   msg, html=html)
    return result


def order_item_unavailable_notification(user, order_item):
    """Single-item convenience wrapper."""
    return order_items_unavailable_notification(user, order_item.order, [order_item])


def ticket_reply_notification(user, ticket, reply_text):
    """Support answered a ticket -- reach the customer wherever they are."""
    from .email_templates import ticket_reply_email

    preview = reply_text if len(reply_text) <= 120 else reply_text[:117] + "..."
    result = notify(user, "TicketReplyNotification", {
        "type": "ticket_reply", "title": "Support replied",
        "message": preview, "ticket_id": str(ticket.id),
        "subject": ticket.subject, "status": ticket.status,
    }, channels=("database", "fcm"))
    if user.email:
        html = ticket_reply_email(user.firstname or user.email, ticket.subject, reply_text)
        send_email(user.email, f"Re: {ticket.subject}", reply_text, html=html)
    return result


def wallet_notification(user, tx_type, amount, balance, reference, comment):
    from .email_templates import wallet_funded_email, wallet_debit_email, wallet_credit_email
    result = notify(user, "WalletNotification", {
        "type": f"wallet_{tx_type}", "title": "Wallet Update",
        "message": comment, "amount": str(amount), "balance": str(balance),
        "reference": reference,
    }, channels=("database", "fcm"))
    name = user.firstname or user.email
    if tx_type == "credit":
        subject = "Wallet Credited"
        html = wallet_credit_email(name, amount, balance, reference, comment)
    else:
        subject = "Wallet Debited"
        html = wallet_debit_email(name, amount, balance, reference, comment)
    send_email(user.email, subject, comment, html=html)
    return result


# A gateway status is a word for our logs, not for a vendor's lock screen.
# "Payment of ₦5000.0 is otp." was a real notification sent to a real
# vendor, and it told them nothing they could act on.
_WITHDRAWAL_PHRASE = {
    "success": "has been sent to your bank account",
    "failed": "could not be completed, so the money is back in your wallet",
    "reversed": "was reversed, so the money is back in your wallet",
    "pending": "is being processed",
    "otp": "is being processed",
}


def payment_notification(user, amount, status, reference):
    from .email_templates import transfer_success_email, transfer_failed_email
    from .services._base import naira
    phrase = _WITHDRAWAL_PHRASE.get(str(status).lower(), "is being processed")
    msg = f"Your withdrawal of {naira(amount)} {phrase}."
    result = notify(user, "PaymentNotification", {
        "type": "payment", "title": "Withdrawal Update",
        "message": msg, "reference": reference, "status": status,
    }, channels=("database", "fcm"))
    name = user.firstname or user.email
    if status == "success":
        html = transfer_success_email(name, amount, reference)
        send_email(user.email, "Withdrawal Successful", msg, html=html)
    elif status == "failed":
        html = transfer_failed_email(name, amount, reference)
        send_email(user.email, "Withdrawal Failed — Refunded", msg, html=html)
    return result


def new_order_notification(vendor_user, order):
    from .email_templates import new_order_vendor_email
    items_count = order.items.count()
    # Named by its food, like every other notification. A vendor deciding
    # whether to accept cares what they would be shopping for; the
    # reference tells them nothing and still travels in the payload.
    contents = _order_contents(order)
    msg = (f"You have a new {contents} order waiting for you." if contents
           else f"You have a new order #{order.reference} waiting for you.")
    result = notify(vendor_user, "NewOrderNotification", {
        "type": "new_order", "title": "New Order!",
        "message": msg, "order_id": str(order.id),
    }, channels=("database", "fcm"))
    html = new_order_vendor_email(vendor_user.firstname or vendor_user.email,
                                  order.reference, items_count)
    send_email(vendor_user.email,
               f"New {_order_title(order)} available", msg, html=html)
    if vendor_user.phone_number:
        from .services.sms import Termii
        Termii().send(
            vendor_user.phone_number,
            f"Jaramarket: a new {contents} order is available. Open the app "
            f"to accept it." if contents else
            f"Jaramarket: New order #{order.reference} is available. Open "
            f"the app to accept it.")
    return result


def rider_job_available_notification(order):
    """Tell eligible riders an approved order is now claimable.

    Deliberately the ONLY push riders get for an order. They can watch it
    come down the pipeline in the app's incoming list, but a push at every
    stage would mean several alerts per order per rider, and on a busy day
    that trains them to ignore the one alert that actually means "there is
    work for you right now".

    Database channel only, plus FCM -- no email or SMS. A rider is by
    definition holding the app.
    """
    from apps.orders.models import RiderProfile

    area = "your area"
    address = getattr(order, "address", None)
    if address is not None:
        parts = [p.name for p in (getattr(address, "lga", None),
                                  getattr(address, "state", None)) if p]
        if parts:
            area = ", ".join(parts)

    riders = (RiderProfile.objects
              .filter(is_verified=True, is_online=True,
                      user__is_active=True)
              .select_related("user"))
    msg = f"A delivery to {area} is ready for pickup."
    sent = 0
    for profile in riders:
        notify(profile.user, "RiderJobAvailableNotification", {
            "type": "new_order", "title": "New delivery available",
            "message": msg, "order_id": str(order.id),
        }, channels=("database", "fcm"))
        sent += 1
    return sent


def rider_application_decided_notification(rider, approved, reason=None):
    """Tell a rider their application has been decided.

    Nothing told them before: the app's own banner promised "you will be
    told as soon as this is decided" and then the decision landed in the
    database in silence. An approved rider sat watching "Under review"
    until they happened to restart the app.

    Carries the new status so the app can route straight to the dashboard
    on receipt rather than waiting for the next poll.
    """
    if approved:
        title = "You're approved"
        msg = "You can go online and start taking deliveries."
    else:
        title = "Application not approved"
        msg = (reason or "").strip() or (
            "Please check your documents and send your application again.")
    return notify(rider, "RiderApplicationNotification", {
        "type": "rider_application",
        "title": title,
        "message": msg,
        "status": "approved" if approved else "rejected",
    }, channels=("database", "fcm"))


def order_item_offer_notification(vendor_user, order_item, market):
    msg = f"A new order item is available for pickup at {market.name}. First to accept gets it."
    result = notify(vendor_user, "MarketOfferNotification", {
        "type": "market_offer", "title": "New Order Available!",
        "message": msg, "order_item_id": str(order_item.id), "market_id": str(market.id),
    }, channels=("database", "fcm"))
    if vendor_user.phone_number:
        from .services.sms import Termii
        Termii().send(vendor_user.phone_number,
                      f"Jaramarket: a new order is available at {market.name}. Open the app to accept it.")
    return result


def otp_notification(user_email, otp, purpose="verify your email", ttl_minutes=15):
    from .email_templates import otp_email
    html = otp_email(otp, purpose, ttl_minutes)
    return send_email(user_email, "Your Jaramarket OTP",
                      f"Your OTP is {otp}. It expires in {ttl_minutes} minutes.", html=html)


def welcome_notification(user):
    from .email_templates import welcome_email
    html = welcome_email(user.firstname or user.email)
    send_email(user.email, f"Welcome to Jaramarket, {user.firstname or ''}!".strip(),
               "Your account has been created successfully.", html=html)


def order_placed_notification(user, order):
    """Confirm the order -- and say so plainly when it won't start tonight.

    Orders taken after the dispatch cutoff sit until markets reopen. Saying
    only "placed successfully" leaves the customer watching an order that
    never moves, with no idea why.
    """
    from django.utils import timezone
    from .email_templates import order_placed_email

    from .services.dispatch import BEFORE_OPEN, deferral_reason

    items_count = order.items.count()
    resumes_at = order.scheduled_dispatch_at
    if resumes_at:
        local = timezone.localtime(resumes_at)
        today = timezone.localtime(timezone.now()).date()
        when = "today" if local.date() == today else (
            "tomorrow" if (local.date() - today).days == 1
            else local.strftime("on %A"))
        resume_text = f"{when} at {local.strftime('%-I:%M %p').lower()}"

        # Which side of the window the order came from, judged from when it
        # was actually placed. An order at 06:44 is waiting for opening, not
        # sitting out an overnight closure, and telling that customer we have
        # "closed for the day" is both wrong and alarming -- it sounds like a
        # 24-hour wait when the real one is about an hour.
        placed = timezone.localtime(getattr(order, "created_at", None)
                                    or timezone.now())
        early = deferral_reason(placed) == BEFORE_OPEN
        lead = ("We're not open yet." if early else "We've closed for the day.")

        # Lead with the closure, not the order reference: the one thing the
        # customer needs from this message is when anything will happen.
        msg = (f"{lead} {_order_label(order).capitalize()} "
               f"will be shopped {resume_text} and delivered {when}.")
        title = f"Order Placed — arriving {when}"
    else:
        label = _order_label(order)
        msg = f"{label[:1].upper()}{label[1:]} has been placed successfully."
        title = "Order Placed"
        resume_text = None
        lead = None

    notify(user, "OrderPlacedNotification", {
        "type": "order_placed", "title": title,
        "message": msg, "order_id": str(order.id), "status": "pending",
        "scheduled": "1" if resumes_at else "",
    }, channels=("database", "fcm"))
    html = order_placed_email(user.firstname or user.email, order.reference,
                              float(order.total), items_count,
                              resume_text=resume_text, closure_lead=lead)
    subject = (f"Your {_order_title(order)} is in — "
               f"{lead.rstrip('.').lower()}"
               if resume_text
               else f"Your {_order_title(order)} has been placed")
    send_email(user.email, subject, msg, html=html)


# Android notification channels, as created by the vendor app in main.dart.
# They must match on both sides or the tone silently falls back to default.
# A channel's sound cannot be changed after Android creates it, so a new tone
# means a new id here AND in the app -- hence the version suffix.
ANDROID_ORDER_CHANNEL = "order_channel_v2"
ANDROID_GENERAL_CHANNEL = "high_importance_channel"
# Matches android/app/src/main/res/raw/order_alert.wav, without extension.
ANDROID_ORDER_SOUND = "order_alert"
# The notification types that mean "an order is waiting for you". Both are
# vendor-only: new_order_notification and order_item_offer_notification.
ANDROID_ORDER_ALERT_TYPES = frozenset({"new_order", "market_offer"})


class FirebasePush:
    """FCM sender using Firebase Admin SDK. No-op if FIREBASE_CREDENTIALS is not set."""
    _app = None

    @classmethod
    def _get_app(cls):
        if cls._app is not None:
            return cls._app
        creds_value = getattr(settings, "FIREBASE_CREDENTIALS", "")
        if not creds_value:
            return None
        try:
            import firebase_admin
            from firebase_admin import credentials as fb_creds
            import json, os
            # Accept either a file path or raw JSON string
            if os.path.isfile(creds_value):
                cred = fb_creds.Certificate(creds_value)
            else:
                cred = fb_creds.Certificate(json.loads(creds_value))
            try:
                cls._app = firebase_admin.get_app()
            except ValueError:
                cls._app = firebase_admin.initialize_app(cred)
            return cls._app
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error("Firebase init failed: %s", exc)
            return None

    def send(self, token, title, body, data=None):
        if not token:
            return {"skipped": True}
        app = self._get_app()
        if app is None:
            import logging
            logging.getLogger(__name__).warning(
                "Push dropped: Firebase is not initialised (FIREBASE_CREDENTIALS "
                "= %r). Every notification is a no-op until this is fixed.",
                getattr(settings, "FIREBASE_CREDENTIALS", ""))
            return {"skipped": True, "reason": "FIREBASE_CREDENTIALS not configured"}
        try:
            from firebase_admin import messaging

            # Which Android channel plays this, and with what tone.
            #
            # When the app is backgrounded, ANDROID draws the notification --
            # not the app -- so the tone comes from the channel named here.
            # Sending every push to the general channel is why the custom
            # order alert never played: the app had the sound, but nothing
            # ever routed an order to the channel that owns it.
            #
            # These ids must match the ones the vendor app creates in
            # main.dart. The _v2 suffix is deliberate: an Android channel's
            # sound is immutable once created, so changing the tone means a
            # new id on both sides.
            # Only the two "an order has arrived for you" types are loud,
            # and both go exclusively to vendors. Customer-facing progress
            # updates stay on the general channel -- an alarm tone for "your
            # order was delivered" is alarming for no reason.
            notif_type = str((data or {}).get("type") or "")
            is_order_alert = notif_type in ANDROID_ORDER_ALERT_TYPES

            # default_sound and a custom sound are mutually exclusive --
            # setting both leaves the tone to FCM's discretion.
            tone = ({"sound": ANDROID_ORDER_SOUND} if is_order_alert
                    else {"default_sound": True})

            message = messaging.Message(
                notification=messaging.Notification(title=title, body=body),
                data={k: str(v) for k, v in (data or {}).items()},
                android=messaging.AndroidConfig(
                    priority="high",
                    notification=messaging.AndroidNotification(
                        channel_id=(ANDROID_ORDER_CHANNEL if is_order_alert
                                    else ANDROID_GENERAL_CHANNEL),
                        priority="max",
                        default_vibrate_timings=True,
                        **tone,
                    ),
                ),
                apns=messaging.APNSConfig(
                    payload=messaging.APNSPayload(
                        # iOS stays on the system tone. A custom one needs the
                        # audio file bundled in the iOS app, and naming a file
                        # that isn't there plays silence, not a fallback.
                        aps=messaging.Aps(sound="default", badge=1),
                    ),
                ),
                token=token,
            )
            result = messaging.send(message)
            return {"sent": True, "message_id": result}
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error("FCM send failed: %s", exc)
            return {"sent": False, "error": str(exc)}

    def send_to_many(self, users, title, body, data=None):
        return [self.send(u.fcm_token, title, body, data) for u in users if getattr(u, "fcm_token", None)]


def broadcast_to_user(user_id, payload):
    """Push a payload to a user's private WS channel (user.{id}). No-op if the
    channel layer isn't configured/running, so it never breaks the request flow."""
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        layer = get_channel_layer()
        if layer is None:
            return {"skipped": True}
        async_to_sync(layer.group_send)(f"user.{user_id}", {"type": "notify", "payload": payload})
        return {"sent": True}
    except Exception as exc:  # pragma: no cover
        return {"sent": False, "error": str(exc)}
