import math

from django.test import override_settings, SimpleTestCase

from nautobot.core.constants import MAX_PAGE_SIZE_DEFAULT, PAGINATE_COUNT_DEFAULT
from nautobot.core.rate_limiting.rest_calculator import estimate_rest_read_request_cost, RestReadRequestFeatures


@override_settings(
    RATE_LIMITING_REST_READ_COST=5.0,
    RATE_LIMITING_REST_ROW_COST=0.1,
    MAX_PAGE_SIZE=MAX_PAGE_SIZE_DEFAULT,
    PAGINATE_COUNT=PAGINATE_COUNT_DEFAULT,
)
class EstimateRestReadRequestCostTestCase(SimpleTestCase):
    def cost_for_requested_records_per_page(self, requested_records_per_page):
        rest_read_request_features = RestReadRequestFeatures(records_per_page=requested_records_per_page)
        return estimate_rest_read_request_cost(rest_read_request_features)

    def test_documented_costs_for_default_weights(self):
        expected_costs = {1: 6, 10: 6, None: 10, 100: 15, 1000: 105}

        for requested_records_per_page, expected_cost in expected_costs.items():
            with self.subTest(limit=requested_records_per_page):
                actual_cost = self.cost_for_requested_records_per_page(requested_records_per_page)
                self.assertEqual(actual_cost, expected_cost)

    def test_ten_small_requests_cost_at_least_five_times_one_larger_request(self):
        ten_small_requests_cost = 10 * self.cost_for_requested_records_per_page(1)
        one_larger_request_cost = self.cost_for_requested_records_per_page(10)

        self.assertGreaterEqual(ten_small_requests_cost, 5 * one_larger_request_cost)

    def test_cost_never_decreases_as_requested_records_per_page_increases(self):
        requested_records_per_page_values = [1, 2, 5, 10, 25, 50, 100, 250, 500, 1000, 5000]
        costs = [self.cost_for_requested_records_per_page(value) for value in requested_records_per_page_values]

        self.assertEqual(costs, sorted(costs))

    def test_absent_limit_costs_the_same_as_the_server_default_page_size(self):
        absent_limit_cost = self.cost_for_requested_records_per_page(None)
        explicit_default_cost = self.cost_for_requested_records_per_page(PAGINATE_COUNT_DEFAULT)

        self.assertEqual(absent_limit_cost, explicit_default_cost)

    @override_settings(PAGINATE_COUNT=65000)
    def test_absent_limit_is_capped_when_server_default_exceeds_max_page_size(self):
        absent_limit_cost = self.cost_for_requested_records_per_page(None)
        capped_limit_cost = self.cost_for_requested_records_per_page(65000)

        self.assertEqual(absent_limit_cost, capped_limit_cost)
        self.assertEqual(absent_limit_cost, 105)

    @override_settings(MAX_PAGE_SIZE=0)
    def test_unbounded_page_size_is_finite_and_above_the_minimum(self):
        unbounded_cost = self.cost_for_requested_records_per_page(0)
        minimum_cost = self.cost_for_requested_records_per_page(1)

        self.assertLess(unbounded_cost, math.inf)
        self.assertGreater(unbounded_cost, minimum_cost)
