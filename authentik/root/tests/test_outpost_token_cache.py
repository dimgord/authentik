"""Tests for outpost token cache in ClientIPMiddleware (Rev 5)"""

from django.core.cache import cache as django_cache
from django.test import RequestFactory, TestCase

from authentik.blueprints.tests import reconcile_app
from authentik.core.models import Token, TokenIntents, UserTypes
from authentik.core.tests.utils import create_test_admin_user, dummy_get_response
from authentik.outposts.apps import MANAGED_OUTPOST
from authentik.outposts.models import Outpost
from authentik.root.middleware import (
    ClientIPMiddleware,
    _OUTPOST_TOKEN_CACHE_PREFIX,
    _OUTPOST_TOKEN_CACHE_TTL,
)


class TestOutpostTokenCache(TestCase):
    """Test outpost token caching in ClientIPMiddleware"""

    def setUp(self):
        # Clear outpost token cache
        for key in django_cache.keys(f"{_OUTPOST_TOKEN_CACHE_PREFIX}*"):
            django_cache.delete(key)
        self.factory = RequestFactory()

    def tearDown(self):
        for key in django_cache.keys(f"{_OUTPOST_TOKEN_CACHE_PREFIX}*"):
            django_cache.delete(key)

    @reconcile_app("authentik_outposts")
    def test_outpost_token_cached_after_first_request(self):
        """Verify outpost token user PK is cached after successful lookup"""
        outpost = Outpost.objects.filter(managed=MANAGED_OUTPOST).first()
        self.assertIsNotNone(outpost)

        token_key = outpost.token.key
        cache_key = f"{_OUTPOST_TOKEN_CACHE_PREFIX}{token_key[:16]}"

        # Cache should be empty initially
        self.assertIsNone(django_cache.get(cache_key))

        # Make request with outpost headers
        request = self.factory.get(
            "/",
            HTTP_X_AUTHENTIK_OUTPOST_TOKEN=token_key,
            HTTP_X_AUTHENTIK_REMOTE_IP="1.2.3.4",
        )
        middleware = ClientIPMiddleware(dummy_get_response)
        middleware(request)

        # Cache should now contain the outpost user's PK
        cached_pk = django_cache.get(cache_key)
        self.assertIsNotNone(cached_pk)
        self.assertEqual(cached_pk, outpost.user.pk)

    @reconcile_app("authentik_outposts")
    def test_cached_token_used_on_second_request(self):
        """Verify second request uses cached token instead of DB lookup"""
        outpost = Outpost.objects.filter(managed=MANAGED_OUTPOST).first()
        token_key = outpost.token.key

        # First request populates cache
        request1 = self.factory.get(
            "/",
            HTTP_X_AUTHENTIK_OUTPOST_TOKEN=token_key,
            HTTP_X_AUTHENTIK_REMOTE_IP="1.2.3.4",
        )
        middleware = ClientIPMiddleware(dummy_get_response)
        middleware(request1)

        # Verify cache is populated
        cache_key = f"{_OUTPOST_TOKEN_CACHE_PREFIX}{token_key[:16]}"
        self.assertIsNotNone(django_cache.get(cache_key))

        # Second request should use cache
        request2 = self.factory.get(
            "/",
            HTTP_X_AUTHENTIK_OUTPOST_TOKEN=token_key,
            HTTP_X_AUTHENTIK_REMOTE_IP="5.6.7.8",
        )
        middleware(request2)

        # The IP should be overridden to the delegated IP
        client_ip = getattr(request2, ClientIPMiddleware.request_attr_client_ip, None)
        self.assertEqual(client_ip, "5.6.7.8")

    @reconcile_app("authentik_outposts")
    def test_invalid_token_not_cached(self):
        """Verify invalid tokens are not cached"""
        fake_key = "invalidtokenkey12345"
        cache_key = f"{_OUTPOST_TOKEN_CACHE_PREFIX}{fake_key[:16]}"

        request = self.factory.get(
            "/",
            HTTP_X_AUTHENTIK_OUTPOST_TOKEN=fake_key,
            HTTP_X_AUTHENTIK_REMOTE_IP="1.2.3.4",
        )
        middleware = ClientIPMiddleware(dummy_get_response)
        middleware(request)

        # Invalid token should not be cached
        self.assertIsNone(django_cache.get(cache_key))
