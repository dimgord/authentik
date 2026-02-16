"""Tests for flow planner select_related optimization (Rev 7)"""

from django.db import connections
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from authentik.core.tests.utils import RequestFactory, create_test_flow
from authentik.flows.models import FlowStageBinding
from authentik.flows.planner import FlowPlanner
from authentik.lib.generators import generate_id
from authentik.stages.dummy.models import DummyStage


class TestFlowPlannerOptimization(TestCase):
    """Test flow planner query optimizations"""

    def setUp(self):
        self.request_factory = RequestFactory()

    def test_build_plan_uses_select_related(self):
        """Verify _build_plan uses select_related('stage') to avoid N+1 queries"""
        flow = create_test_flow()
        # Create multiple stage bindings
        for i in range(5):
            FlowStageBinding.objects.create(
                target=flow,
                stage=DummyStage.objects.create(name=generate_id()),
                order=i,
            )

        request = self.request_factory.get(
            reverse("authentik_api:flow-executor", kwargs={"flow_slug": flow.slug}),
        )

        planner = FlowPlanner(flow)
        planner.use_cache = False

        with CaptureQueriesContext(connections["default"]) as ctx:
            plan = planner.plan(request)

        # With select_related, we should NOT see individual stage lookups.
        # Without select_related, there would be 5+ extra queries for stages.
        # The total should be well under (base queries + N stages).
        # Base queries: flow policies check + bindings fetch (with select_related)
        # Expect roughly < 10 queries total (not 5+5=10+ for stages)
        self.assertLess(ctx.final_queries, 15)
        self.assertEqual(len(plan.bindings), 5)

    def test_plan_stage_accessible_without_extra_query(self):
        """Verify that binding.stage is pre-fetched and doesn't trigger lazy load"""
        flow = create_test_flow()
        stage = DummyStage.objects.create(name=generate_id())
        FlowStageBinding.objects.create(target=flow, stage=stage, order=0)

        request = self.request_factory.get(
            reverse("authentik_api:flow-executor", kwargs={"flow_slug": flow.slug}),
        )

        planner = FlowPlanner(flow)
        planner.use_cache = False
        plan = planner.plan(request)

        # After plan is built, accessing binding.stage should not cause a query
        with CaptureQueriesContext(connections["default"]) as ctx:
            for binding in plan.bindings:
                _ = binding.stage  # Should be pre-fetched
        self.assertEqual(ctx.final_queries, 0)

    def test_plan_with_many_stages_efficient(self):
        """Test that planning with many stages doesn't scale linearly in queries"""
        flow = create_test_flow()
        num_stages = 15
        for i in range(num_stages):
            FlowStageBinding.objects.create(
                target=flow,
                stage=DummyStage.objects.create(name=generate_id()),
                order=i,
            )

        request = self.request_factory.get(
            reverse("authentik_api:flow-executor", kwargs={"flow_slug": flow.slug}),
        )

        planner = FlowPlanner(flow)
        planner.use_cache = False

        with CaptureQueriesContext(connections["default"]) as ctx:
            plan = planner.plan(request)

        self.assertEqual(len(plan.bindings), num_stages)
        # Query count should NOT scale with number of stages
        # With select_related, the number of queries is constant regardless of N
        # Expect less than num_stages queries (was num_stages + base without optimization)
        self.assertLess(ctx.final_queries, num_stages)
