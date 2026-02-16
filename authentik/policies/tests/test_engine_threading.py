"""Tests for ThreadPoolExecutor-based policy engine (Rev 3) and select_related bindings (Rev 5)"""

from django.db import connections
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from authentik.core.models import Group
from authentik.core.tests.utils import create_test_user
from authentik.lib.generators import generate_id
from authentik.policies.dummy.models import DummyPolicy
from authentik.policies.engine import PolicyEngine
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.models import PolicyBinding, PolicyBindingModel, PolicyEngineMode
from authentik.policies.tests.test_process import clear_policy_cache


class TestPolicyEngineThreading(TestCase):
    """Test policy engine with ThreadPoolExecutor (replaced multiprocessing.Process)"""

    def setUp(self):
        clear_policy_cache()
        self.user = create_test_user()

    def test_concurrent_policies_all_true(self):
        """Test multiple concurrent true policies with ThreadPoolExecutor"""
        pbm = PolicyBindingModel.objects.create(
            policy_engine_mode=PolicyEngineMode.MODE_ALL
        )
        for i in range(5):
            policy = DummyPolicy.objects.create(
                name=generate_id(), result=True, wait_min=0, wait_max=1
            )
            PolicyBinding.objects.create(target=pbm, policy=policy, order=i)

        engine = PolicyEngine(pbm, self.user)
        result = engine.build().result
        self.assertTrue(result.passing)

    def test_concurrent_policies_mixed(self):
        """Test concurrent policies with mixed results"""
        pbm = PolicyBindingModel.objects.create(
            policy_engine_mode=PolicyEngineMode.MODE_ALL
        )
        true_policy = DummyPolicy.objects.create(
            name=generate_id(), result=True, wait_min=0, wait_max=1
        )
        false_policy = DummyPolicy.objects.create(
            name=generate_id(), result=False, wait_min=0, wait_max=1
        )
        PolicyBinding.objects.create(target=pbm, policy=true_policy, order=0)
        PolicyBinding.objects.create(target=pbm, policy=false_policy, order=1)

        engine = PolicyEngine(pbm, self.user)
        result = engine.build().result
        self.assertFalse(result.passing)

    def test_concurrent_policies_any_mode(self):
        """Test ANY mode with ThreadPoolExecutor — one true is enough"""
        pbm = PolicyBindingModel.objects.create(
            policy_engine_mode=PolicyEngineMode.MODE_ANY
        )
        false_policy = DummyPolicy.objects.create(
            name=generate_id(), result=False, wait_min=0, wait_max=1
        )
        true_policy = DummyPolicy.objects.create(
            name=generate_id(), result=True, wait_min=0, wait_max=1
        )
        PolicyBinding.objects.create(target=pbm, policy=false_policy, order=0)
        PolicyBinding.objects.create(target=pbm, policy=true_policy, order=1)

        engine = PolicyEngine(pbm, self.user)
        result = engine.build().result
        self.assertTrue(result.passing)

    def test_policy_failure_handled_in_thread(self):
        """Test that failing policies return correct result in threads"""
        pbm = PolicyBindingModel.objects.create()
        false_policy = DummyPolicy.objects.create(
            name=generate_id(), result=False, wait_min=0, wait_max=1
        )
        PolicyBinding.objects.create(target=pbm, policy=false_policy, order=0)

        engine = PolicyEngine(pbm, self.user)
        result = engine.build().result
        self.assertFalse(result.passing)
        self.assertEqual(result.messages, ("dummy",))

    def test_bindings_select_related(self):
        """Verify bindings query uses select_related to avoid N+1 queries"""
        pbm = PolicyBindingModel.objects.create()
        group = Group.objects.create(name=generate_id())
        group.users.add(self.user)

        # Create many bindings with different types
        for i in range(10):
            PolicyBinding.objects.create(target=pbm, group=group, order=i)

        engine = PolicyEngine(pbm, self.user)
        engine.use_cache = False

        # With select_related on bindings, accessing binding.group should not
        # cause additional queries. We expect far fewer than 10 extra queries.
        with CaptureQueriesContext(connections["default"]) as ctx:
            engine.build()

        # Without select_related this would be 10+ queries (1 per binding.group access)
        # With select_related it should be significantly fewer
        self.assertLess(ctx.final_queries, 10)

    def test_many_policies_complete(self):
        """Test that many concurrent policies all complete without deadlock"""
        pbm = PolicyBindingModel.objects.create(
            policy_engine_mode=PolicyEngineMode.MODE_ALL
        )
        for i in range(20):
            policy = DummyPolicy.objects.create(
                name=generate_id(), result=True, wait_min=0, wait_max=1
            )
            PolicyBinding.objects.create(target=pbm, policy=policy, order=i)

        engine = PolicyEngine(pbm, self.user)
        result = engine.build().result
        self.assertTrue(result.passing)
        # All 20 messages should be present
        self.assertEqual(len(result.messages), 20)
