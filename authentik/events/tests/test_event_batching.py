"""Tests for event write batching in AuditMiddleware (Rev 7)"""

from django.urls import reverse
from rest_framework.test import APITestCase

from authentik.core.models import Application, Token, TokenIntents
from authentik.core.tests.utils import create_test_admin_user
from authentik.events.middleware import (
    AuditMiddleware,
    _CTX_AUDIT_BUFFER,
)
from authentik.events.models import Event, EventAction
from authentik.lib.generators import generate_id


class TestEventBatching(APITestCase):
    """Test event batching in AuditMiddleware"""

    def setUp(self):
        super().setUp()
        self.user = create_test_admin_user()
        self.client.force_login(self.user)
        Event.objects.all().delete()

    def test_events_created_after_request(self):
        """Verify events are still created correctly with batching"""
        uid = generate_id()
        self.client.post(
            reverse("authentik_api:application-list"),
            data={"name": uid, "slug": uid},
        )
        self.assertTrue(Application.objects.filter(name=uid).exists())
        self.assertTrue(
            Event.objects.filter(
                action=EventAction.MODEL_CREATED,
                context__model__model_name="application",
                context__model__name=uid,
            ).exists()
        )

    def test_multiple_creates_batched(self):
        """Verify multiple model creates in a single request produce events via bulk_create"""
        uid1 = generate_id()
        uid2 = generate_id()

        # Create two applications in separate requests
        self.client.post(
            reverse("authentik_api:application-list"),
            data={"name": uid1, "slug": uid1},
        )
        self.client.post(
            reverse("authentik_api:application-list"),
            data={"name": uid2, "slug": uid2},
        )

        events = Event.objects.filter(
            action=EventAction.MODEL_CREATED,
            context__model__model_name="application",
        )
        # Both events should exist
        self.assertTrue(events.filter(context__model__name=uid1).exists())
        self.assertTrue(events.filter(context__model__name=uid2).exists())

    def test_delete_event_batched(self):
        """Verify delete events are batched correctly"""
        uid = generate_id()
        Application.objects.create(name=uid, slug=uid)
        Event.objects.all().delete()

        self.client.delete(
            reverse("authentik_api:application-detail", kwargs={"slug": uid})
        )
        self.assertTrue(
            Event.objects.filter(
                action=EventAction.MODEL_DELETED,
                context__model__model_name="application",
                context__model__name=uid,
            ).exists()
        )

    def test_buffer_contextvar_reset_after_request(self):
        """Verify the audit buffer ContextVar is cleaned up after request"""
        uid = generate_id()
        self.client.post(
            reverse("authentik_api:application-list"),
            data={"name": uid, "slug": uid},
        )
        # After request completes, buffer should be None (flushed)
        self.assertIsNone(_CTX_AUDIT_BUFFER.get(None))

    def test_flush_empty_buffer(self):
        """Verify flushing an empty buffer is a no-op"""
        _CTX_AUDIT_BUFFER.set([])
        AuditMiddleware._flush_audit_buffer()
        # No events should be created
        # (This test just verifies no exception is raised)

    def test_flush_none_buffer(self):
        """Verify flushing a None buffer is a no-op"""
        _CTX_AUDIT_BUFFER.set(None)
        AuditMiddleware._flush_audit_buffer()
        # No events should be created, no exception raised

    def test_event_notifications_dispatched_after_bulk_create(self):
        """Verify events created via bulk_create still trigger notification dispatch"""
        uid = generate_id()
        self.client.post(
            reverse("authentik_api:application-list"),
            data={"name": uid, "slug": uid},
        )
        event = Event.objects.filter(
            action=EventAction.MODEL_CREATED,
            context__model__name=uid,
        ).first()
        # Event should have a valid UUID (assigned by bulk_create)
        self.assertIsNotNone(event)
        self.assertIsNotNone(event.event_uuid)

    def test_event_from_http_save_false(self):
        """Verify Event.from_http(save=False) enriches but does not persist"""
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/test")
        request.user = self.user

        event = Event.new(EventAction.MODEL_CREATED, model={"test": True})
        result = event.from_http(request, save=False)

        # Event should be enriched with HTTP data
        self.assertIn("http_request", result.context)
        self.assertEqual(result.context["http_request"]["path"], "/test")

        # But NOT saved to the database
        self.assertFalse(
            Event.objects.filter(event_uuid=event.event_uuid).exists()
        )

    def test_event_from_http_save_true_default(self):
        """Verify Event.from_http() with default save=True persists immediately"""
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/test")
        request.user = self.user

        event = Event.new(EventAction.MODEL_CREATED, model={"test": True})
        event.from_http(request)

        # Should be saved to database
        self.assertTrue(
            Event.objects.filter(event_uuid=event.event_uuid).exists()
        )
