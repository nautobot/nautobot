import json
from unittest.mock import patch

from django.http import HttpResponse
from django.test import override_settings, RequestFactory, SimpleTestCase
from django.urls import reverse

from nautobot.core.middleware import ComplexityCostRateLimitingMiddleware
from nautobot.core.tests.test_rate_limiting_graphql_calculator import TEST_SCHEMA

GRAPHQL_QUERY = "{ locations(limit: 10) { name } }"

rate_limit_policy_header_name = "RateLimit-Policy"
rate_limit_header_name = "RateLimit"
nautobot_cost_header_name = "X-Nautobot-Cost"


def always_ten(request):
    return 10


def always_raises(request):
    raise RuntimeError("boom")


@override_settings(
    RATE_LIMITING_GRAPHQL_READ_COST=5.0,
    RATE_LIMITING_GRAPHQL_NODE_COST=0.1,
    RATE_LIMITING_GRAPHQL_UNBOUNDED_LIST_SIZE=1000,
    RATE_LIMITING_GRAPHQL_MAX_MULTIPLIER=1000,
    RATE_LIMITING_GRAPHQL_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION="",
    RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION="",
    RATE_LIMITING_REST_READ_COST=5.0,
    RATE_LIMITING_REST_ROW_COST=0.1,
    MAX_PAGE_SIZE=1000,
    PAGINATE_COUNT=50,
)
class GraphQLComplexityCostRateLimitingMiddlewareTestCase(SimpleTestCase):
    def setUp(self):
        self.request_factory = RequestFactory()
        self.graphql_api_path = reverse("graphql-api")
        self.middleware = ComplexityCostRateLimitingMiddleware(lambda request: HttpResponse("OK"))
        schema_patcher = patch(
            "nautobot.core.rate_limiting.graphql_calculator.get_graphql_schema",
            return_value=TEST_SCHEMA.graphql_schema,
        )
        schema_patcher.start()
        self.addCleanup(schema_patcher.stop)

    def build_graphql_request(self, query=GRAPHQL_QUERY):
        return self.request_factory.post(
            self.graphql_api_path,
            data=json.dumps({"query": query}),
            content_type="application/json",
        )

    def build_rest_request(self):
        return self.request_factory.get("/api/dcim/devices/")

    def cost_of(self, response):
        return int(response.headers[nautobot_cost_header_name])

    def policy_name_of(self, response):
        return response.headers[rate_limit_policy_header_name].split(";")[0].strip('"')

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="off", RATE_LIMITING_REST_MODE="off")
    def test_graphql_request_has_no_headers_when_both_modes_are_off(self):
        response = self.middleware(self.build_graphql_request())

        self.assertNotIn(nautobot_cost_header_name, response.headers)
        self.assertNotIn(rate_limit_header_name, response.headers)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="off", RATE_LIMITING_REST_MODE="enforce")
    def test_graphql_request_is_not_charged_when_only_rest_rate_limiting_is_on(self):
        response = self.middleware(self.build_graphql_request())

        self.assertNotIn(nautobot_cost_header_name, response.headers)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report", RATE_LIMITING_REST_MODE="off")
    def test_graphql_request_is_charged_when_only_graphql_rate_limiting_is_on(self):
        response = self.middleware(self.build_graphql_request())

        self.assertIn(nautobot_cost_header_name, response.headers)
        self.assertGreater(self.cost_of(response), 0)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report", RATE_LIMITING_REST_MODE="off")
    def test_rest_request_is_not_charged_when_only_graphql_rate_limiting_is_on(self):
        response = self.middleware(self.build_rest_request())

        self.assertNotIn(nautobot_cost_header_name, response.headers)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="off", RATE_LIMITING_REST_MODE="off")
    def test_rest_request_has_no_headers_when_both_modes_are_off(self):
        response = self.middleware(self.build_rest_request())

        self.assertNotIn(nautobot_cost_header_name, response.headers)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report", RATE_LIMITING_REST_MODE="report")
    def test_graphql_response_uses_the_graphql_policy_name(self):
        response = self.middleware(self.build_graphql_request())

        self.assertEqual(self.policy_name_of(response), "graphql-complexity-cost")

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report", RATE_LIMITING_REST_MODE="report")
    def test_rest_response_still_uses_the_rest_policy_name(self):
        response = self.middleware(self.build_rest_request())

        self.assertEqual(self.policy_name_of(response), "rest-complexity-cost")

    @override_settings(
        RATE_LIMITING_GRAPHQL_MODE="report",
        RATE_LIMITING_REST_MODE="report",
        RATE_LIMITING_REST_WRITE_COST=10.0,
    )
    def test_graphql_post_is_not_charged_the_flat_rest_write_cost(self):
        expensive = self.middleware(self.build_graphql_request("{ locations { name } }"))

        self.assertGreater(self.cost_of(expensive), 10)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report", RATE_LIMITING_REST_MODE="report")
    def test_an_unbounded_query_costs_more_than_a_bounded_one(self):
        bounded = self.middleware(self.build_graphql_request("{ locations(limit: 10) { name } }"))
        unbounded = self.middleware(self.build_graphql_request("{ locations { name } }"))

        self.assertGreater(self.cost_of(unbounded), self.cost_of(bounded))

    @override_settings(
        RATE_LIMITING_GRAPHQL_MODE="report",
        RATE_LIMITING_GRAPHQL_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION=(
            "nautobot.core.tests.test_middleware_graphql_complexity_cost_rate_limiting.always_ten"
        ),
    )
    def test_custom_graphql_function_replaces_the_built_in_estimate(self):
        response = self.middleware(self.build_graphql_request())

        self.assertEqual(self.cost_of(response), 10)

    @override_settings(
        RATE_LIMITING_GRAPHQL_MODE="report",
        RATE_LIMITING_GRAPHQL_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION=(
            "nautobot.core.tests.test_middleware_graphql_complexity_cost_rate_limiting.always_raises"
        ),
    )
    def test_broken_custom_graphql_function_serves_the_request_at_no_cost(self):
        with self.assertLogs("nautobot.core.middleware", level="ERROR"):
            response = self.middleware(self.build_graphql_request())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.cost_of(response), 0)

    @override_settings(
        RATE_LIMITING_GRAPHQL_MODE="report",
        RATE_LIMITING_REST_MODE="report",
        RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION=(
            "nautobot.core.tests.test_middleware_graphql_complexity_cost_rate_limiting.always_ten"
        ),
    )
    def test_rest_custom_function_does_not_apply_to_graphql_requests(self):
        graphql_response = self.middleware(self.build_graphql_request())
        rest_response = self.middleware(self.build_rest_request())

        self.assertEqual(self.cost_of(rest_response), 10)
        self.assertNotEqual(self.cost_of(graphql_response), 10)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report")
    def test_unparseable_graphql_body_is_served_and_charged_the_base_read_cost(self):
        request = self.request_factory.post(
            self.graphql_api_path,
            data="not json",
            content_type="application/json",
        )
        response = self.middleware(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.cost_of(response), 5)

    @override_settings(RATE_LIMITING_GRAPHQL_MODE="report")
    def test_graphql_classification_failure_still_serves_the_request(self):
        with patch(
            "nautobot.core.rate_limiting.graphql_calculator.build_complexity_tree",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertLogs("nautobot.core.rate_limiting.graphql_calculator", level="ERROR"):
                response = self.middleware(self.build_graphql_request())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.cost_of(response), 5)
