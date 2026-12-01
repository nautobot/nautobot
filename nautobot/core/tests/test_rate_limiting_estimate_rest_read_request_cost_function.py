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
    """Test the cost that `estimate_rest_read_request_cost` returns for different `limit` values."""

    def cost_for_requested_records_per_page(self, requested_records_per_page):
        rest_read_request_features = RestReadRequestFeatures(records_per_page=requested_records_per_page)
        return estimate_rest_read_request_cost(rest_read_request_features)

    def test_documented_costs_for_default_weights(self):
        # This table lists the expected cost for each value of the `limit` query parameter.
        # Each value was chosen to test one specific behavior:
        # 1 -> 6 and 10 -> 6: each cost is the base read cost (5) plus the row cost (0.1 per record),
        #    rounded up with math.ceil. A one-record request is not meaningfully cheaper than a ten-record request.
        # None -> 10: omitting `limit` is not free. calculate_records_per_page converts None to PAGINATE_COUNT (50),
        #    so the client is charged for the page that the server will actually build.
        # 100 -> 15 and 1000 -> 105: at these sizes the row cost is larger than the base cost.
        #    1000 is the MAX_PAGE_SIZE ceiling, so 105 is the cost of the most expensive bounded read.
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
    def test_absent_limit_is_charged_for_the_full_server_default_page_size(self):
        absent_limit_cost = self.cost_for_requested_records_per_page(None)
        capped_limit_cost = self.cost_for_requested_records_per_page(65000)
        max_page_size_cost = self.cost_for_requested_records_per_page(MAX_PAGE_SIZE_DEFAULT)
        # 0 means get everything
        all_records_limit_cost = self.cost_for_requested_records_per_page(0)

        with override_settings(PAGINATE_COUNT=2000):
            smaller_overshooting_default_cost = self.cost_for_requested_records_per_page(None)

        self.assertGreater(absent_limit_cost, capped_limit_cost)
        self.assertGreater(absent_limit_cost, smaller_overshooting_default_cost)
        self.assertEqual(capped_limit_cost, max_page_size_cost)
        self.assertEqual(capped_limit_cost, all_records_limit_cost)
        self.assertEqual(capped_limit_cost, 105)
        self.assertEqual(smaller_overshooting_default_cost, 205)
        self.assertEqual(absent_limit_cost, 6505)

    @override_settings(MAX_PAGE_SIZE=0)
    def test_unbounded_page_size_is_finite_and_above_the_minimum(self):
        unbounded_cost = self.cost_for_requested_records_per_page(0)
        minimum_cost = self.cost_for_requested_records_per_page(1)

        self.assertLess(unbounded_cost, math.inf)
        self.assertGreater(unbounded_cost, minimum_cost)
        self.assertEqual(unbounded_cost, 10005)
