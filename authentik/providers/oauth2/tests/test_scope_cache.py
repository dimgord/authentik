"""Tests for ScopeMapping.get_scope_names_cached() (Rev 8)"""

from django.core.cache import cache
from django.test import TestCase

from authentik.core.tests.utils import create_test_flow
from authentik.lib.generators import generate_id
from authentik.providers.oauth2.models import OAuth2Provider, ScopeMapping


class TestScopeNameCache(TestCase):
    """Test OAuth2 scope name caching"""

    def setUp(self):
        self.provider = OAuth2Provider.objects.create(
            name=generate_id(),
            client_id=generate_id(),
            authorization_flow=create_test_flow(),
        )
        # Clear any existing scope cache
        cache_key = f"goauthentik.io/oauth2/scope-names/{self.provider.pk}"
        cache.delete(cache_key)

    def tearDown(self):
        cache_key = f"goauthentik.io/oauth2/scope-names/{self.provider.pk}"
        cache.delete(cache_key)

    def _create_scope(self, scope_name, provider=None):
        """Helper to create a ScopeMapping and add it to the provider"""
        if provider is None:
            provider = self.provider
        scope = ScopeMapping.objects.create(
            name=generate_id(),
            scope_name=scope_name,
            expression='return {"sub": "test"}',
        )
        provider.property_mappings.add(scope)
        return scope

    def test_returns_correct_scope_names(self):
        """Verify get_scope_names_cached returns correct scope names"""
        self._create_scope("openid")
        self._create_scope("profile")

        result = ScopeMapping.get_scope_names_cached(self.provider.pk)
        self.assertEqual(result, {"openid", "profile"})

    def test_cache_populated_after_first_call(self):
        """Verify cache is populated after first call"""
        self._create_scope("email")

        cache_key = f"goauthentik.io/oauth2/scope-names/{self.provider.pk}"
        self.assertIsNone(cache.get(cache_key))

        ScopeMapping.get_scope_names_cached(self.provider.pk)

        cached = cache.get(cache_key)
        self.assertIsNotNone(cached)
        self.assertIn("email", cached)

    def test_second_call_uses_cache(self):
        """Verify second call returns cached data even after DB change"""
        self._create_scope("openid")

        # First call populates cache
        result1 = ScopeMapping.get_scope_names_cached(self.provider.pk)
        self.assertEqual(result1, {"openid"})

        # Add new scope (cache won't know about it)
        self._create_scope("profile")

        # Second call returns cached result
        result2 = ScopeMapping.get_scope_names_cached(self.provider.pk)
        self.assertEqual(result2, {"openid"})
        self.assertNotIn("profile", result2)

    def test_returns_set(self):
        """Verify return type is set"""
        self._create_scope("openid")
        result = ScopeMapping.get_scope_names_cached(self.provider.pk)
        self.assertIsInstance(result, set)

    def test_empty_scopes(self):
        """Verify empty scope list is cached correctly"""
        result = ScopeMapping.get_scope_names_cached(self.provider.pk)
        self.assertEqual(result, set())

        # Cache should store empty list
        cache_key = f"goauthentik.io/oauth2/scope-names/{self.provider.pk}"
        cached = cache.get(cache_key)
        self.assertIsNotNone(cached)
        self.assertEqual(cached, [])

    def test_different_providers_different_caches(self):
        """Verify each provider has its own cache entry"""
        provider2 = OAuth2Provider.objects.create(
            name=generate_id(),
            client_id=generate_id(),
            authorization_flow=create_test_flow(),
        )

        self._create_scope("openid", provider=self.provider)
        self._create_scope("profile", provider=provider2)

        result1 = ScopeMapping.get_scope_names_cached(self.provider.pk)
        result2 = ScopeMapping.get_scope_names_cached(provider2.pk)

        self.assertEqual(result1, {"openid"})
        self.assertEqual(result2, {"profile"})
