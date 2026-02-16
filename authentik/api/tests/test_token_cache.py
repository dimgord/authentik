"""Tests for API token authentication cache (Rev 5)"""

from django.core.cache import cache
from django.test import TestCase
from rest_framework.exceptions import AuthenticationFailed

from authentik.api.authentication import (
    TokenAuthentication,
    _TOKEN_CACHE_PREFIX,
    _TOKEN_CACHE_TTL,
)
from authentik.core.models import Token, TokenIntents
from authentik.core.tests.utils import create_test_admin_user
from authentik.lib.generators import generate_id


class TestTokenAuthCache(TestCase):
    """Test API token authentication caching"""

    def setUp(self):
        # Clear any cached tokens
        for key in cache.keys(f"{_TOKEN_CACHE_PREFIX}*"):
            cache.delete(key)
        self.user = create_test_admin_user()
        self.token = Token.objects.create(
            intent=TokenIntents.INTENT_API, user=self.user, identifier=generate_id()
        )
        self.auth = TokenAuthentication()

    def tearDown(self):
        for key in cache.keys(f"{_TOKEN_CACHE_PREFIX}*"):
            cache.delete(key)

    def test_cache_populated_after_successful_auth(self):
        """Verify cache is populated after first successful authentication"""
        cache_key = f"{_TOKEN_CACHE_PREFIX}{self.token.key[:16]}"
        self.assertIsNone(cache.get(cache_key))

        # First auth hits DB
        user, _ = self.auth.bearer_auth(f"Bearer {self.token.key}".encode())
        self.assertEqual(user.pk, self.user.pk)

        # Cache should now be populated
        cached = cache.get(cache_key)
        self.assertIsNotNone(cached)
        user_pk, auth_via = cached
        self.assertEqual(user_pk, self.user.pk)
        self.assertEqual(auth_via, "api_token")

    def test_cache_hit_returns_user(self):
        """Verify second auth uses cache instead of DB"""
        # First call populates cache
        user1, _ = self.auth.bearer_auth(f"Bearer {self.token.key}".encode())

        # Delete the actual token from DB
        self.token.delete()

        # Second call should still succeed via cache
        user2, _ = self.auth.bearer_auth(f"Bearer {self.token.key}".encode())
        self.assertEqual(user1.pk, user2.pk)

    def test_cache_invalidated_when_user_deactivated(self):
        """Verify deactivated user causes cache miss and re-auth"""
        # Populate cache
        self.auth.bearer_auth(f"Bearer {self.token.key}".encode())

        # Deactivate user
        self.user.is_active = False
        self.user.save()

        # Cache hit finds deactivated user, falls through to DB lookup
        # which also fails -> AuthenticationFailed
        with self.assertRaises(AuthenticationFailed):
            self.auth.bearer_auth(f"Bearer {self.token.key}".encode())

    def test_invalid_token_not_cached(self):
        """Verify invalid tokens are not cached"""
        fake_key = generate_id()
        cache_key = f"{_TOKEN_CACHE_PREFIX}{fake_key[:16]}"

        with self.assertRaises(AuthenticationFailed):
            self.auth.bearer_auth(f"Bearer {fake_key}".encode())

        self.assertIsNone(cache.get(cache_key))

    def test_different_tokens_different_cache_keys(self):
        """Verify different tokens get different cache entries"""
        user2 = create_test_admin_user()
        token2 = Token.objects.create(
            intent=TokenIntents.INTENT_API, user=user2, identifier=generate_id()
        )

        self.auth.bearer_auth(f"Bearer {self.token.key}".encode())
        self.auth.bearer_auth(f"Bearer {token2.key}".encode())

        key1 = f"{_TOKEN_CACHE_PREFIX}{self.token.key[:16]}"
        key2 = f"{_TOKEN_CACHE_PREFIX}{token2.key[:16]}"

        cached1 = cache.get(key1)
        cached2 = cache.get(key2)
        self.assertIsNotNone(cached1)
        self.assertIsNotNone(cached2)
        self.assertNotEqual(cached1[0], cached2[0])  # Different user PKs
