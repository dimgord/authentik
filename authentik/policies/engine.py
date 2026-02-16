"""authentik policy engine"""

from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor

from django.core.cache import cache
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest
from sentry_sdk import start_span
from sentry_sdk.tracing import Span
from structlog.stdlib import BoundLogger, get_logger

from authentik.core.models import User
from authentik.lib.utils.reflection import class_to_path
from authentik.policies.apps import HIST_POLICIES_ENGINE_TOTAL_TIME, HIST_POLICIES_EXECUTION_TIME
from authentik.policies.exceptions import PolicyEngineException
from authentik.policies.models import Policy, PolicyBinding, PolicyBindingModel, PolicyEngineMode
from authentik.policies.process import PolicyProcess, cache_key
from authentik.policies.types import PolicyRequest, PolicyResult

# Shared thread pool for policy evaluation. Threads are much cheaper than
# processes (~50us vs ~100ms to create) and share the Django DB connection pool.
# max_workers=None lets Python pick based on CPU count (typically 4*ncpu).
_POLICY_EXECUTOR = ThreadPoolExecutor(thread_name_prefix="authentik-policy")


class PolicyFutureInfo:
    """Holds a Future and its associated binding for result collection."""

    future: Future[PolicyResult]
    binding: PolicyBinding

    def __init__(self, future: Future[PolicyResult], binding: PolicyBinding):
        self.future = future
        self.binding = binding


class PolicyEngine:
    """Orchestrate policy checking, launch tasks and return result"""

    use_cache: bool
    request: PolicyRequest

    logger: BoundLogger
    mode: PolicyEngineMode
    # Allow objects with no policies attached to pass
    empty_result: bool

    def __init__(self, pbm: PolicyBindingModel, user: User, request: HttpRequest = None):
        self.logger = get_logger().bind()
        self.mode = pbm.policy_engine_mode
        # For backwards compatibility, set empty_result to true
        # objects with no policies attached will pass.
        self.empty_result = True
        if not isinstance(pbm, PolicyBindingModel):  # pragma: no cover
            raise PolicyEngineException(f"{pbm} is not instance of PolicyBindingModel")
        if not user:
            raise PolicyEngineException("User must be set")
        self.__pbm = pbm
        self.request = PolicyRequest(user)
        self.request.obj = pbm
        if request:
            self.request.set_http_request(request)
        self.__cached_policies: list[PolicyResult] = []
        self.__futures: list[PolicyFutureInfo] = []
        self.use_cache = True
        self.__expected_result_count = 0
        self.__static_result: PolicyResult | None = None

    def bindings(self) -> QuerySet[PolicyBinding] | Iterable[PolicyBinding]:
        """Make sure all Policies are their respective classes.

        Note: we use select_related for group, user, and target (simple FKs)
        but NOT for policy, because Policy uses InheritanceManager and
        select_related would fetch the base Policy class instead of the actual
        subclass (DummyPolicy, ExpressionPolicy, etc.), breaking
        _check_policy_type.

        We DO include target here because threads in the policy executor may
        need it (e.g. for event creation / __str__) and lazy FK loading would
        fail when the thread has a separate DB connection that cannot see the
        test transaction."""
        return (
            PolicyBinding.objects.filter(target=self.__pbm, enabled=True)
            .select_related("group", "user", "target")
            .order_by("order")
        )

    def _check_policy_type(self, binding: PolicyBinding):
        """Check policy type, make sure it's not the root class as that has no logic implemented"""
        if binding.policy is not None and binding.policy.__class__ == Policy:
            raise PolicyEngineException(f"Policy '{binding.policy}' is root type")

    def _check_cache(self, binding: PolicyBinding):
        if not self.use_cache:
            return False
        # It's a bit silly to time this, but
        with HIST_POLICIES_EXECUTION_TIME.labels(
            binding_order=binding.order,
            binding_target_type=binding.target_type,
            binding_target_name=binding.target_name,
            object_type=class_to_path(self.request.obj.__class__),
            mode="cache_retrieve",
        ).time():
            key = cache_key(binding, self.request)
            cached_policy = cache.get(key, None)
            if not cached_policy:
                return False
        self.logger.debug(
            "P_ENG: Taking result from cache",
            binding=binding,
            cache_key=key,
            request=self.request,
        )
        self.__cached_policies.append(cached_policy)
        return True

    def compute_static_bindings(self, bindings: QuerySet[PolicyBinding]):
        """Check static bindings if possible"""
        aggrs = {
            "total": Count(
                "pk", filter=Q(Q(group__isnull=False) | Q(user__isnull=False), policy=None)
            ),
        }
        if self.request.user.pk:
            all_groups = self.request.user.all_groups()
            aggrs["passing"] = Count(
                "pk",
                filter=Q(
                    Q(
                        Q(user=self.request.user) | Q(group__in=all_groups),
                        negate=False,
                    )
                    | Q(
                        Q(~Q(user=self.request.user), user__isnull=False)
                        | Q(~Q(group__in=all_groups), group__isnull=False),
                        negate=True,
                    ),
                    enabled=True,
                ),
            )
        matched_bindings = bindings.aggregate(**aggrs)
        passing = False
        if matched_bindings["total"] == 0 and matched_bindings.get("passing", 0) == 0:
            # If we didn't find any static bindings, do nothing
            return
        self.logger.debug("P_ENG: Found static bindings", **matched_bindings)
        if matched_bindings.get("passing", 0) > 0:
            # Any passing static binding -> passing
            passing = True
        elif matched_bindings["total"] > 0 and matched_bindings.get("passing", 0) < 1:
            # No matching static bindings but at least one is configured -> not passing
            passing = False
        self.__static_result = PolicyResult(passing)

    @staticmethod
    def _eval_policy(binding: PolicyBinding, request: PolicyRequest) -> PolicyResult:
        """Evaluate a single policy in a thread. This is the callable submitted
        to the thread pool, replacing the old per-process fork."""
        proc = PolicyProcess(binding, request, connection=None)
        return proc.profiling_wrapper()

    def build(self) -> PolicyEngine:
        """Build wrapper which monitors performance"""
        with (
            start_span(
                op="authentik.policy.engine.build",
                name=self.__pbm,
            ) as span,
            HIST_POLICIES_ENGINE_TOTAL_TIME.labels(
                obj_type=class_to_path(self.__pbm.__class__),
                obj_pk=str(self.__pbm.pk),
            ).time(),
        ):
            span: Span
            span.set_data("pbm", self.__pbm)
            span.set_data("request", self.request)
            bindings = self.bindings()
            policy_bindings = bindings
            if isinstance(bindings, QuerySet):
                self.compute_static_bindings(bindings)
                policy_bindings = [x for x in bindings if x.policy]
            for binding in policy_bindings:
                self.__expected_result_count += 1

                self._check_policy_type(binding)
                if self._check_cache(binding):
                    continue
                self.logger.debug("P_ENG: Evaluating policy", binding=binding, request=self.request)
                # Submit policy evaluation to the shared thread pool
                future = _POLICY_EXECUTOR.submit(self._eval_policy, binding, self.request)
                self.__futures.append(PolicyFutureInfo(future=future, binding=binding))
            # Collect results from all futures, respecting per-binding timeouts
            for future_info in self.__futures:
                try:
                    result = future_info.future.result(timeout=future_info.binding.timeout)
                except TimeoutError:
                    self.logger.warning(
                        "P_ENG: Policy timed out",
                        binding=future_info.binding,
                        timeout=future_info.binding.timeout,
                    )
                    result = PolicyResult(future_info.binding.failure_result, "Policy timed out")
                    result.source_binding = future_info.binding
                except Exception as exc:
                    self.logger.warning(
                        "P_ENG: Policy raised exception",
                        binding=future_info.binding,
                        exc=exc,
                    )
                    result = PolicyResult(future_info.binding.failure_result, str(exc))
                    result.source_binding = future_info.binding
                future_info.result = result
            return self

    @property
    def result(self) -> PolicyResult:
        """Get policy-checking result"""
        self.__futures.sort(key=lambda x: x.binding.order)
        process_results: list[PolicyResult] = [x.result for x in self.__futures if x.result]
        all_results = list(process_results + self.__cached_policies)
        if len(all_results) < self.__expected_result_count:  # pragma: no cover
            raise AssertionError("Got less results than polices")
        if self.__static_result:
            all_results.append(self.__static_result)
        # No results, no policies attached -> passing
        if len(all_results) == 0:
            return PolicyResult(self.empty_result)
        passing = False
        if self.mode == PolicyEngineMode.MODE_ALL:
            passing = all(x.passing for x in all_results)
        if self.mode == PolicyEngineMode.MODE_ANY:
            passing = any(x.passing for x in all_results)
        result = PolicyResult(passing)
        result.source_results = all_results
        result.messages = tuple(y for x in all_results for y in x.messages)
        return result

    @property
    def passing(self) -> bool:
        """Only get true/false if user passes"""
        return self.result.passing
