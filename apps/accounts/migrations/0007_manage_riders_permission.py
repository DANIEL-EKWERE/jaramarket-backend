"""Create any Permission row the code knows about but the table lacks.

Permission rows are data -- imported from the Laravel database, never
seeded by code -- so adding a slug to ALL_PERMISSION_SLUGS alone leaves
has_perm_slug() checking against a row that does not exist, and the page
is invisible to everyone including admins.

Written to cover every missing slug rather than just manage_riders, so
the next permission added does not repeat this.
"""
from django.db import migrations


def create_missing(apps, schema_editor):
    from apps.accounts.models import Roles

    Permission = apps.get_model("accounts", "Permission")
    existing = set(Permission.objects.values_list("slug", flat=True))
    for slug in Roles.ALL_PERMISSION_SLUGS:
        if slug in existing:
            continue
        verb, _, rest = slug.partition("_")
        Permission.objects.create(
            slug=slug,
            name="%s %s" % (verb.title(), rest.replace("_", " ")),
            # Matches the GROUP_LABELS keys the picker renders under.
            group="logistics" if "rider" in slug else verb,
        )


def noop(apps, schema_editor):
    """Deliberately not deleted on reverse: a permission row may already
    be attached to accounts, and removing it would silently strip their
    access."""


class Migration(migrations.Migration):
    dependencies = [("accounts", "0006_rider_role")]
    operations = [migrations.RunPython(create_missing, noop)]
