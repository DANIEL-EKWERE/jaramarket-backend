"""The manage_riders permission.

Its failure mode is silent: Permission rows are data with no seeder, so a
slug added to ALL_PERMISSION_SLUGS without a matching row leaves
has_perm_slug() testing something that does not exist. The page then
renders empty for everyone, including admins, with no error anywhere.
"""
from django.test import TestCase

from apps.accounts.models import Permission, Roles, User


class ManageRidersPermissionTests(TestCase):
    def test_the_permission_row_exists(self):
        """Created by migration 0007, not by any seeder."""
        self.assertTrue(Permission.objects.filter(slug="manage_riders")
                        .exists())

    def test_it_is_grouped_with_logistics_in_the_picker(self):
        row = Permission.objects.get(slug="manage_riders")
        self.assertEqual(row.group, "logistics")

    def test_a_logistics_manager_can_review_riders(self):
        self.assertIn("manage_riders",
                      Roles.default_permissions(Roles.LOGISTICS))

    def test_admins_get_it_through_the_full_list(self):
        for role in (Roles.ADMIN, Roles.SUPER_ADMIN):
            self.assertIn("manage_riders", Roles.default_permissions(role))

    def test_state_admin_and_rep_can_review_their_own_riders(self):
        for role in (Roles.STATE_ADMIN, Roles.STATE_REPRESENTATIVE):
            self.assertIn("manage_riders", Roles.default_permissions(role))

    def test_it_does_not_drag_in_customer_administration(self):
        """The whole point of a separate slug: a logistics manager
        approves riders without gaining the ability to edit every
        customer account."""
        perms = Roles.default_permissions(Roles.LOGISTICS)
        self.assertNotIn("manage_users", perms)

    def test_a_rider_gets_no_dashboard_permissions_at_all(self):
        self.assertEqual(Roles.default_permissions(Roles.RIDER), [])

    def test_every_declared_slug_has_a_row(self):
        """Guards the next permission someone adds, not just this one."""
        rows = set(Permission.objects.values_list("slug", flat=True))
        missing = [s for s in Roles.ALL_PERMISSION_SLUGS if s not in rows]
        self.assertEqual(missing, [],
                         "these slugs have no Permission row, so any page "
                         "gated on them is invisible to everyone")

    def test_a_logistics_user_actually_passes_the_check(self):
        user = User.objects.create(email="lm@example.com", firstname="L",
                                   lastname="M", role=Roles.LOGISTICS,
                                   is_active=True)
        user.sync_default_permissions()
        self.assertTrue(user.has_perm_slug("manage_riders"))
