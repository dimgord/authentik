"""Tests for per-request User.all_groups() ContextVar cache (Rev 2)"""

from django.test import TestCase

from authentik.core.models import Group, User, _get_groups_cache, clear_user_groups_cache
from authentik.lib.generators import generate_id


class TestUserGroupsCache(TestCase):
    """Test per-request ContextVar cache for User.all_groups()"""

    def setUp(self):
        clear_user_groups_cache()
        self.user = User.objects.create_user(username=generate_id())

    def tearDown(self):
        clear_user_groups_cache()

    def test_all_groups_returns_correct_groups(self):
        """Verify all_groups still returns the correct groups with caching enabled"""
        group_a = Group.objects.create(name=generate_id())
        group_b = Group.objects.create(name=generate_id())
        group_a.users.add(self.user)
        group_b.users.add(self.user)

        result = set(self.user.all_groups().values_list("pk", flat=True))
        expected = {group_a.pk, group_b.pk}
        self.assertEqual(result, expected)

    def test_cache_populated_on_first_call(self):
        """Verify cache is populated after first call to all_groups"""
        group = Group.objects.create(name=generate_id())
        group.users.add(self.user)

        # Cache should be empty before call
        cache = _get_groups_cache()
        self.assertNotIn(str(self.user.pk), cache)

        # First call populates cache
        self.user.all_groups()

        cache = _get_groups_cache()
        self.assertIn(str(self.user.pk), cache)
        self.assertEqual(cache[str(self.user.pk)], [group.pk])

    def test_cache_used_on_second_call(self):
        """Verify second call uses cached PKs instead of re-querying"""
        group = Group.objects.create(name=generate_id())
        group.users.add(self.user)

        # First call: populates cache
        result1 = list(self.user.all_groups().values_list("pk", flat=True))

        # Add another group (but cache won't know about it)
        group_b = Group.objects.create(name=generate_id())
        group_b.users.add(self.user)

        # Second call: returns cached result (no group_b)
        result2 = list(self.user.all_groups().values_list("pk", flat=True))

        self.assertEqual(result1, result2)
        self.assertNotIn(group_b.pk, result2)

    def test_clear_cache_resets(self):
        """Verify clear_user_groups_cache() resets the cache"""
        group = Group.objects.create(name=generate_id())
        group.users.add(self.user)

        self.user.all_groups()
        cache = _get_groups_cache()
        self.assertIn(str(self.user.pk), cache)

        clear_user_groups_cache()

        # After clear, cache should be empty again
        cache = _get_groups_cache()
        self.assertNotIn(str(self.user.pk), cache)

    def test_cache_after_clear_reflects_new_groups(self):
        """Verify that after clearing cache, new groups are visible"""
        group_a = Group.objects.create(name=generate_id())
        group_a.users.add(self.user)

        # First call
        result1 = set(self.user.all_groups().values_list("pk", flat=True))
        self.assertEqual(result1, {group_a.pk})

        # Add new group
        group_b = Group.objects.create(name=generate_id())
        group_b.users.add(self.user)

        # Clear and re-fetch
        clear_user_groups_cache()
        result2 = set(self.user.all_groups().values_list("pk", flat=True))
        self.assertEqual(result2, {group_a.pk, group_b.pk})

    def test_cache_isolated_per_user(self):
        """Verify cache entries are isolated per user PK"""
        user_b = User.objects.create_user(username=generate_id())
        group_a = Group.objects.create(name=generate_id())
        group_b = Group.objects.create(name=generate_id())
        group_a.users.add(self.user)
        group_b.users.add(user_b)

        self.user.all_groups()
        user_b.all_groups()

        cache = _get_groups_cache()
        self.assertNotEqual(cache[str(self.user.pk)], cache[str(user_b.pk)])

    def test_all_groups_empty_membership(self):
        """Test that all_groups on user with no group membership returns empty queryset"""
        user = User.objects.create_user(username=generate_id())
        result = user.all_groups()
        self.assertEqual(result.count(), 0)
        # Should also populate cache with empty list
        cache = _get_groups_cache()
        self.assertEqual(cache[str(user.pk)], [])

    def test_recursive_groups_cached(self):
        """Verify that recursive (parent) groups are included in cache"""
        parent = Group.objects.create(name=generate_id())
        child = Group.objects.create(name=generate_id())
        child.parents.add(parent)
        child.users.add(self.user)

        result = set(self.user.all_groups().values_list("pk", flat=True))
        # Should include both child (direct) and parent (via ancestor)
        self.assertIn(child.pk, result)
        self.assertIn(parent.pk, result)

        # Verify cache stores both
        cache = _get_groups_cache()
        self.assertIn(parent.pk, cache[str(self.user.pk)])
        self.assertIn(child.pk, cache[str(self.user.pk)])
