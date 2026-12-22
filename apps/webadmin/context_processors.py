"""Dashboard-wide template context.

The sidebar badge needs a count on every page, and threading it through each
view would mean touching every one of them (and forgetting some).
"""


def sidebar_counts(request):
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(user, "has_perm_slug", None)):
        return {}

    from .scoping import scope
    counts = {}

    if user.has_perm_slug("view_support"):
        from apps.support.models import HelpTicket
        counts["open_ticket_count"] = scope(
            HelpTicket.objects.filter(status="open"), request,
            "user__state_id").count()

    # Rider applications sit waiting on a person, so the sidebar has to say
    # so -- an application nobody is told about is one nobody reviews.
    if user.has_perm_slug("manage_riders"):
        from apps.orders.models import RiderProfile
        counts["pending_application_count"] = scope(
            RiderProfile.objects.filter(
                onboarding_status=RiderProfile.SUBMITTED),
            request, "state_id").count()

    return counts
