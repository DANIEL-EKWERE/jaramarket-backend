"""Rider applications: submitting them, and reviewing them.

Kept out of RiderDispatchService because dispatch asks one question --
"may this rider take work?" -- and the answer stays `is_verified`. Nothing
in the delivery flow should have to learn what a half-finished application
looks like.

An application moves:

    draft ──submit──> submitted ──approve──> approved   (is_verified = True)
      ^                   │
      └──── reject ───────┘   (the rider fixes what was rejected and
                               resubmits; a rejection names the reason so
                               they can act on it without calling support)
"""
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Roles
from apps.orders.models import RiderDocument, RiderProfile

# Everything an application needs before a human should spend time on it.
REQUIRED_FIELDS = ("vehicle_type", "plate_number", "licence_number",
                   "licence_expiry", "state_id", "lga_id", "address",
                   "next_of_kin_name", "next_of_kin_phone")


class OnboardingError(ValueError):
    """Something the rider can fix, phrased for them to read."""


def can_review(user):
    """Admins and logistics managers review applications.

    Riders are excluded explicitly: Roles.RIDER sits outside ADMIN_ROLES,
    but saying so here means a future change to that tuple cannot quietly
    let riders approve themselves.
    """
    role = getattr(user, "role", None)
    return role in Roles.ADMIN_ROLES and role != Roles.RIDER


def profile_for(user):
    profile, _ = RiderProfile.objects.get_or_create(user=user)
    return profile


def missing_fields(profile):
    """Which required details are still blank."""
    missing = []
    for field in REQUIRED_FIELDS:
        if not getattr(profile, field, None):
            missing.append(field)
    return missing


def missing_documents(profile):
    """Which required documents have not been uploaded at all."""
    have = set(RiderDocument.objects
               .filter(rider=profile.user)
               .values_list("kind", flat=True))
    return [k for k in RiderDocument.REQUIRED_KINDS if k not in have]


def rejected_documents(profile):
    return list(RiderDocument.objects.filter(
        rider=profile.user, status=RiderDocument.REJECTED))


@transaction.atomic
def save_details(user, data):
    """Store the typed part of an application.

    Allowed while draft, rejected or submitted -- a rider who spots their
    own typo before review should not have to wait to be rejected for it.
    Once approved the details are frozen: changing a plate number after
    approval would silently put an unreviewed vehicle on the road.
    """
    profile = profile_for(user)
    if profile.onboarding_status == RiderProfile.APPROVED:
        raise OnboardingError(
            "Your application is already approved. Contact support to "
            "change your details.")
    if profile.onboarding_status == RiderProfile.SUSPENDED:
        raise OnboardingError(
            "Your account is suspended. Please contact support.")
    if profile.onboarding_status == RiderProfile.SUBMITTED:
        # Blocking resubmission is pointless if the application can still
        # be edited underneath the person reviewing it.
        raise OnboardingError(
            "Your application is being reviewed, so it cannot be changed "
            "right now.")

    # Everything below is typed by a rider on a phone. A value the model
    # cannot store has to come back as "fix this field", not as a 500 --
    # the app shows a server error as "we're having trouble on our end",
    # which tells them nothing and looks like our fault when it is a typo.
    data = dict(data)
    if data.get("licence_expiry"):
        data["licence_expiry"] = _as_date(data["licence_expiry"])
    if data.get("vehicle_type"):
        allowed = [c[0] for c in RiderProfile.VEHICLE_CHOICES]
        if data["vehicle_type"] not in allowed:
            raise OnboardingError(
                "Choose a vehicle type: %s." % ", ".join(allowed))

    editable = ("vehicle_type", "plate_number", "vehicle_model",
                "licence_number", "licence_expiry", "address",
                "next_of_kin_name", "next_of_kin_phone")
    for field in editable:
        if field in data:
            setattr(profile, field, data[field] or None)
    if "state_id" in data:
        profile.state_id = _as_reference("state", data["state_id"])
    if "lga_id" in data:
        profile.lga_id = _as_reference("lga", data["lga_id"])
    profile.save()
    return profile


def _as_date(value):
    """A date the model can store, or a message naming the field."""
    from datetime import date, datetime

    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    from django.utils.dateparse import parse_date, parse_datetime

    text = str(value).strip()
    parsed = parse_date(text)
    if parsed is None:
        stamp = parse_datetime(text)
        parsed = stamp.date() if stamp else None
    if parsed is None:
        raise OnboardingError(
            "Enter the licence expiry as a date, for example 2030-01-31.")
    return parsed


def _as_reference(kind, value):
    """A state or LGA id that exists, or None.

    An id that does not exist reaches the database as a foreign key
    violation, which is a 500. A rider whose app sent a stale geography
    list should be told to pick again.
    """
    if value in (None, "", 0, "0"):
        return None
    from apps.geo.models import Lga, State

    try:
        value = int(value)
    except (TypeError, ValueError):
        raise OnboardingError("Choose your %s from the list." % kind)
    model = State if kind == "state" else Lga
    if not model.objects.filter(id=value).exists():
        raise OnboardingError("Choose your %s from the list." % kind)
    return value


# How many sheets of vehicle paper one rider may upload. Generous enough
# for registration, roadworthiness, insurance and a hackney permit, with
# room to spare; a cap exists so a stuck retry loop cannot fill the bucket.
MAX_FILES_PER_KIND = 8


@transaction.atomic
def attach_document(user, kind, file_key):
    """Record an uploaded credential.

    For a single-file kind this REPLACES what was there: a re-upload must
    overwrite the rejected file and clear its reason, or the rider stays
    rejected for a document they have already replaced. For a bundle kind
    it adds another file instead.
    """
    if kind not in dict(RiderDocument.KIND_CHOICES):
        raise OnboardingError("Unknown document type.")
    profile = profile_for(user)
    if profile.onboarding_status == RiderProfile.SUSPENDED:
        raise OnboardingError(
            "Your account is suspended. Please contact support.")
    if profile.onboarding_status == RiderProfile.SUBMITTED:
        raise OnboardingError(
            "Your application is being reviewed, so it cannot be changed "
            "right now.")

    if RiderDocument.allows_multiple(kind):
        existing = RiderDocument.objects.filter(rider=user, kind=kind).count()
        if existing >= MAX_FILES_PER_KIND:
            raise OnboardingError(
                "You can upload up to %d of these. Remove one first."
                % MAX_FILES_PER_KIND)
        return RiderDocument.objects.create(
            rider=user, kind=kind, file_key=file_key,
            status=RiderDocument.PENDING)

    document, _ = RiderDocument.objects.update_or_create(
        rider=user, kind=kind,
        defaults={"file_key": file_key, "status": RiderDocument.PENDING,
                  "rejection_reason": None, "reviewed_by": None,
                  "reviewed_at": None},
    )
    return document


@transaction.atomic
def remove_document(user, document_id):
    """Drop one file from a bundle.

    Only for the kinds that allow several: removing the single licence
    would leave a gap the rider has to notice and re-fill, whereas a
    wrongly photographed third sheet of vehicle paper is just litter.
    """
    profile = profile_for(user)
    if profile.onboarding_status in (RiderProfile.SUBMITTED,
                                     RiderProfile.APPROVED,
                                     RiderProfile.SUSPENDED):
        raise OnboardingError(
            "Your application cannot be changed right now.")

    document = RiderDocument.objects.filter(rider=user,
                                            id=document_id).first()
    if document is None:
        raise OnboardingError("That document is not on your application.")
    if not RiderDocument.allows_multiple(document.kind):
        raise OnboardingError(
            "Upload a replacement instead of removing this one.")
    document.delete()
    return profile


@transaction.atomic
def submit(user):
    """Hand the application to the back office."""
    profile = profile_for(user)
    if profile.onboarding_status == RiderProfile.APPROVED:
        raise OnboardingError("Your application is already approved.")
    if profile.onboarding_status == RiderProfile.SUSPENDED:
        raise OnboardingError("Your account is suspended.")
    if profile.onboarding_status == RiderProfile.SUBMITTED:
        # Resubmitting reset submitted_at, which is the review queue's
        # ordering -- so it quietly sent the rider to the back of the
        # queue they were already in.
        raise OnboardingError(
            "Your application is already with our team. We will let you "
            "know as soon as it has been reviewed.")

    gaps = missing_fields(profile)
    if gaps:
        raise OnboardingError(
            "Please complete: %s." % ", ".join(
                f.replace("_id", "").replace("_", " ") for f in gaps))
    docs = missing_documents(profile)
    if docs:
        raise OnboardingError(
            "Please upload: %s." % ", ".join(
                dict(RiderDocument.KIND_CHOICES)[k] for k in docs))

    profile.onboarding_status = RiderProfile.SUBMITTED
    profile.submitted_at = timezone.now()
    profile.rejection_reason = None
    profile.save(update_fields=["onboarding_status", "submitted_at",
                                "rejection_reason", "updated_at"])
    return profile


@transaction.atomic
def review_document(reviewer, document_id, approve, reason=None):
    if not can_review(reviewer):
        raise OnboardingError("Only an admin or logistics manager can review.")
    document = RiderDocument.objects.filter(id=document_id).first()
    if not document:
        raise OnboardingError("Document not found.")
    if not approve and not (reason or "").strip():
        # A rejection the rider cannot act on wastes everyone's time.
        raise OnboardingError("Give a reason so the rider can fix it.")
    document.status = (RiderDocument.APPROVED if approve
                       else RiderDocument.REJECTED)
    document.rejection_reason = None if approve else reason.strip()[:255]
    document.reviewed_by = reviewer
    document.reviewed_at = timezone.now()
    document.save()
    return document


@transaction.atomic
def decide(reviewer, rider, approve, reason=None):
    """Approve or reject the whole application.

    Approval is refused unless every required document is approved --
    otherwise "approved" could mean a rider on the road whose licence was
    never actually looked at.
    """
    if not can_review(reviewer):
        raise OnboardingError("Only an admin or logistics manager can review.")
    profile = profile_for(rider)

    if approve:
        # Grouped into lists, not one row per kind: a kind can now hold
        # several files, and a dict comprehension kept only the last of
        # them -- so approving one sheet of vehicle paper would have
        # passed the whole bundle, unreviewed sheets included.
        by_kind = {}
        for document in RiderDocument.objects.filter(rider=rider):
            by_kind.setdefault(document.kind, []).append(document)
        unapproved = [
            k for k in RiderDocument.REQUIRED_KINDS
            if not by_kind.get(k)
            or any(d.status != RiderDocument.APPROVED for d in by_kind[k])]
        if unapproved:
            raise OnboardingError(
                "Approve every document first. Outstanding: %s." % ", ".join(
                    dict(RiderDocument.KIND_CHOICES)[k] for k in unapproved))
        gaps = missing_fields(profile)
        if gaps:
            raise OnboardingError(
                "The application is incomplete: %s." % ", ".join(gaps))
        profile.onboarding_status = RiderProfile.APPROVED
        profile.is_verified = True
        profile.rejection_reason = None
    else:
        if not (reason or "").strip():
            raise OnboardingError("Give a reason for the rejection.")
        profile.onboarding_status = RiderProfile.REJECTED
        # Pulled off the road immediately, and taken offline so a rejected
        # rider cannot still be sitting in the dispatch pool.
        profile.is_verified = False
        profile.is_online = False
        profile.rejection_reason = reason.strip()[:255]

    profile.reviewed_by = reviewer
    profile.reviewed_at = timezone.now()
    profile.save()

    # Outside the status change on purpose: a push that fails must not roll
    # back a decision a reviewer has already made.
    from api.notifications import rider_application_decided_notification
    transaction.on_commit(lambda: rider_application_decided_notification(
        rider, approve, profile.rejection_reason))
    return profile


def status_payload(user):
    """Everything the app needs to render the onboarding screen."""
    profile = profile_for(user)
    by_kind = {}
    for document in RiderDocument.objects.filter(rider=user):
        by_kind.setdefault(document.kind, []).append(document)
    return {
        "status": profile.onboarding_status,
        "is_verified": profile.is_verified,
        "rejection_reason": profile.rejection_reason,
        "submitted_at": profile.submitted_at,
        # The values themselves, so the app can show a returning rider
        # what they already entered. Without these the form comes up blank
        # every time -- and a rejected applicant cannot see which of their
        # own answers they are being asked to correct.
        "details": {
            "vehicle_type": profile.vehicle_type,
            "plate_number": profile.plate_number,
            "vehicle_model": profile.vehicle_model,
            "licence_number": profile.licence_number,
            "licence_expiry": profile.licence_expiry,
            "address": profile.address,
            "next_of_kin_name": profile.next_of_kin_name,
            "next_of_kin_phone": profile.next_of_kin_phone,
            "state_id": profile.state_id,
            "state": profile.state.name if profile.state else None,
            "lga_id": profile.lga_id,
            "lga": profile.lga.name if profile.lga else None,
        },
        "missing_fields": missing_fields(profile),
        "missing_documents": missing_documents(profile),
        "can_submit": (not missing_fields(profile)
                       and not missing_documents(profile)
                       and profile.onboarding_status in
                       (RiderProfile.DRAFT, RiderProfile.REJECTED)),
        "documents": [_document_group(kind, by_kind.get(kind, []))
                      for kind in RiderDocument.REQUIRED_KINDS],
    }


def _file_url(file_key):
    """Absolute URL for an uploaded document, so the app can show it."""
    if not file_key:
        return None
    if file_key.startswith(("http://", "https://")):
        return file_key
    from django.conf import settings

    base = (getattr(settings, "MEDIA_BASE_URL", "") or "").rstrip("/")
    return f"{base}/{file_key}" if base else file_key


def _document_group(kind, documents):
    """One row of the app's document list.

    The group keeps a single status so the existing UI still reads, and
    carries every file beneath it so a bundle can show them all. The
    group's status is the worst of its files: one rejected sheet makes
    the bundle rejected, because that is what the rider must act on.
    """
    order = {RiderDocument.REJECTED: 0, RiderDocument.PENDING: 1,
             RiderDocument.APPROVED: 2}
    worst = None
    for document in documents:
        if worst is None or order.get(document.status, 1) < order.get(worst.status, 1):
            worst = document
    return {
        "kind": kind,
        "label": dict(RiderDocument.KIND_CHOICES)[kind],
        "multiple": RiderDocument.allows_multiple(kind),
        "max_files": (MAX_FILES_PER_KIND
                      if RiderDocument.allows_multiple(kind) else 1),
        "uploaded": bool(documents),
        "status": worst.status if worst else None,
        "rejection_reason": worst.rejection_reason if worst else None,
        "files": [
            {
                "id": d.id,
                "url": _file_url(d.file_key),
                "status": d.status,
                "rejection_reason": d.rejection_reason,
            }
            for d in documents
        ],
    }
