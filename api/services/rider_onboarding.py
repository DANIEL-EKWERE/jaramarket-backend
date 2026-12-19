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

    editable = ("vehicle_type", "plate_number", "vehicle_model",
                "licence_number", "licence_expiry", "address",
                "next_of_kin_name", "next_of_kin_phone")
    for field in editable:
        if field in data:
            setattr(profile, field, data[field] or None)
    if "state_id" in data:
        profile.state_id = data["state_id"] or None
    if "lga_id" in data:
        profile.lga_id = data["lga_id"] or None
    profile.save()
    return profile


@transaction.atomic
def attach_document(user, kind, file_key):
    """Record an uploaded credential, replacing any previous one.

    update_or_create rather than create: a re-upload must overwrite the
    rejected file and clear its reason, or the rider stays rejected for a
    document they have already replaced.
    """
    if kind not in dict(RiderDocument.KIND_CHOICES):
        raise OnboardingError("Unknown document type.")
    profile = profile_for(user)
    if profile.onboarding_status == RiderProfile.SUSPENDED:
        raise OnboardingError(
            "Your account is suspended. Please contact support.")

    document, _ = RiderDocument.objects.update_or_create(
        rider=user, kind=kind,
        defaults={"file_key": file_key, "status": RiderDocument.PENDING,
                  "rejection_reason": None, "reviewed_by": None,
                  "reviewed_at": None},
    )
    return document


@transaction.atomic
def submit(user):
    """Hand the application to the back office."""
    profile = profile_for(user)
    if profile.onboarding_status == RiderProfile.APPROVED:
        raise OnboardingError("Your application is already approved.")
    if profile.onboarding_status == RiderProfile.SUSPENDED:
        raise OnboardingError("Your account is suspended.")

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
        docs = {d.kind: d for d in
                RiderDocument.objects.filter(rider=rider)}
        unapproved = [k for k in RiderDocument.REQUIRED_KINDS
                      if docs.get(k) is None
                      or docs[k].status != RiderDocument.APPROVED]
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
    return profile


def status_payload(user):
    """Everything the app needs to render the onboarding screen."""
    profile = profile_for(user)
    documents = list(RiderDocument.objects.filter(rider=user))
    by_kind = {d.kind: d for d in documents}
    return {
        "status": profile.onboarding_status,
        "is_verified": profile.is_verified,
        "rejection_reason": profile.rejection_reason,
        "submitted_at": profile.submitted_at,
        "missing_fields": missing_fields(profile),
        "missing_documents": missing_documents(profile),
        "can_submit": (not missing_fields(profile)
                       and not missing_documents(profile)
                       and profile.onboarding_status in
                       (RiderProfile.DRAFT, RiderProfile.REJECTED)),
        "documents": [
            {
                "kind": kind,
                "label": dict(RiderDocument.KIND_CHOICES)[kind],
                "uploaded": kind in by_kind,
                "status": by_kind[kind].status if kind in by_kind else None,
                "rejection_reason": (by_kind[kind].rejection_reason
                                     if kind in by_kind else None),
            }
            for kind in RiderDocument.REQUIRED_KINDS
        ],
    }
