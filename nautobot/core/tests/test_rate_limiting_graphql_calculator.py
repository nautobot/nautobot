import json
from unittest.mock import patch

from django.test import override_settings, RequestFactory, SimpleTestCase
import graphene
from graphql_complexity.evaluator.nodes import Field, ListField, RootNode

from nautobot.core.rate_limiting.graphql_calculator import (
    classify_graphql_request_features,
    estimate_graphql_request_cost,
)


class TagType(graphene.ObjectType):
    id = graphene.ID()
    name = graphene.String()


class InterfaceType(graphene.ObjectType):
    id = graphene.ID()
    name = graphene.String()


class DeviceType(graphene.ObjectType):
    id = graphene.ID()
    name = graphene.String()
    interfaces = graphene.Field.mounted(
        graphene.List(InterfaceType, limit=graphene.Int(), offset=graphene.Int(), name__ic=graphene.String())
    )


class LocationType(graphene.ObjectType):
    id = graphene.ID()
    name = graphene.String()
    parent = graphene.Field(lambda: LocationType)
    tags = graphene.Field.mounted(graphene.List(TagType))
    devices = graphene.Field.mounted(
        graphene.List(DeviceType, limit=graphene.Int(), offset=graphene.Int(), name__ic=graphene.String())
    )


class Query(graphene.ObjectType):
    locations = graphene.List(
        LocationType,
        limit=graphene.Int(),
        offset=graphene.Int(),
        name__ic=graphene.String(),
        status=graphene.String(),
        name__n=graphene.String(),
    )
    location = graphene.Field(LocationType, id=graphene.ID())


TEST_SCHEMA = graphene.Schema(query=Query, auto_camelcase=False)


@override_settings(
    RATE_LIMITING_GRAPHQL_READ_COST=5.0,
    RATE_LIMITING_GRAPHQL_NODE_COST=0.1,
    RATE_LIMITING_GRAPHQL_UNBOUNDED_LIST_SIZE=1000,
    RATE_LIMITING_GRAPHQL_RELATED_LIST_SIZE=10,
    RATE_LIMITING_GRAPHQL_MAX_MULTIPLIER=1000,
    RATE_LIMITING_REST_INDEXABLE_LOOKUP_COST=3.0,
    RATE_LIMITING_REST_UNINDEXABLE_LOOKUP_COST=3.0,
)
class GraphQLCalculatorTestCase(SimpleTestCase):
    def setUp(self):
        self.request_factory = RequestFactory()
        schema_patcher = patch(
            "nautobot.core.rate_limiting.graphql_calculator.get_graphql_schema",
            return_value=TEST_SCHEMA.graphql_schema,
        )
        schema_patcher.start()
        self.addCleanup(schema_patcher.stop)

    def build_request(self, query, variables=None):
        payload = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        return self.request_factory.post(
            "/api/graphql/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    def features_for(self, query, variables=None):
        return classify_graphql_request_features(self.build_request(query, variables))

    def cost_for(self, query, variables=None):
        return estimate_graphql_request_cost(self.features_for(query, variables))

    def test_bounded_list_charges_the_base_cost_plus_one_node_per_row(self):
        features = self.features_for("{ locations(limit: 10) { name } }")

        self.assertTrue(features.parse_ok)
        self.assertEqual(features.estimated_nodes, 11)
        self.assertEqual(estimate_graphql_request_cost(features), 7)

    def test_nested_lists_multiply(self):
        features = self.features_for("{ locations(limit: 10) { name devices(limit: 5) { name } } }")

        self.assertEqual(features.estimated_nodes, 71)
        self.assertEqual(estimate_graphql_request_cost(features), 13)

    def test_three_levels_of_nesting_multiply(self):
        features = self.features_for("{ locations(limit: 10) { devices(limit: 5) { interfaces(limit: 2) { name } } } }")

        self.assertEqual(features.estimated_nodes, 161)

    def test_to_one_relation_is_not_multiplied(self):
        features = self.features_for("{ locations(limit: 10) { parent { name } } }")

        self.assertEqual(features.estimated_nodes, 21)

    def test_singular_lookup_is_not_a_list(self):
        features = self.features_for('{ location(id: "abc") { name } }')

        self.assertEqual(features.estimated_nodes, 2)
        self.assertEqual(features.unbounded_lists, 0)

    def test_absent_limit_is_charged_as_an_unbounded_list(self):
        features = self.features_for("{ locations { name } }")

        self.assertEqual(features.estimated_nodes, 1001)
        self.assertEqual(features.unbounded_lists, 1)

    def test_limit_zero_is_charged_as_an_unbounded_list(self):
        absent_limit_cost = self.cost_for("{ locations { name } }")
        zero_limit_cost = self.cost_for("{ locations(limit: 0) { name } }")

        self.assertEqual(zero_limit_cost, absent_limit_cost)

    def test_negative_limit_is_charged_as_an_unbounded_list(self):
        absent_limit_cost = self.cost_for("{ locations { name } }")
        negative_limit_cost = self.cost_for("{ locations(limit: -5) { name } }")

        self.assertEqual(negative_limit_cost, absent_limit_cost)

    def test_nested_limit_zero_is_charged_as_an_unbounded_list(self):
        features = self.features_for("{ locations(limit: 10) { devices(limit: 0) { name } } }")

        self.assertEqual(features.estimated_nodes, 10011)
        self.assertEqual(features.unbounded_lists, 1)

    def test_related_list_without_a_limit_argument_is_not_charged_as_unbounded(self):
        features = self.features_for("{ locations(limit: 10) { tags { name } } }")

        self.assertEqual(features.estimated_nodes, 111)
        self.assertEqual(features.unbounded_lists, 0)

    def test_related_list_costs_far_less_than_an_unbounded_filterable_list(self):
        related_cost = self.cost_for("{ locations(limit: 10) { tags { name } } }")
        unbounded_cost = self.cost_for("{ locations(limit: 10) { devices { name } } }")

        self.assertLess(related_cost, unbounded_cost)

    @override_settings(RATE_LIMITING_GRAPHQL_RELATED_LIST_SIZE=3)
    def test_related_list_size_setting_is_applied(self):
        features = self.features_for("{ locations(limit: 10) { tags { name } } }")

        self.assertEqual(features.estimated_nodes, 41)

    def test_related_list_at_the_root_of_a_bounded_query_is_cheap(self):
        features = self.features_for("{ locations(limit: 50) { name tags { name } } }")

        self.assertLess(estimate_graphql_request_cost(features), 100)

    def test_limit_supplied_by_variable_is_resolved(self):
        features = self.features_for("query ($page: Int) { locations(limit: $page) { name } }", {"page": 7})

        self.assertEqual(features.estimated_nodes, 8)

    def test_limit_zero_supplied_by_variable_is_charged_as_an_unbounded_list(self):
        features = self.features_for("query ($page: Int) { locations(limit: $page) { name } }", {"page": 0})

        self.assertEqual(features.estimated_nodes, 1001)
        self.assertEqual(features.unbounded_lists, 1)

    def test_limit_variable_default_is_resolved(self):
        features = self.features_for("query ($page: Int = 4) { locations(limit: $page) { name } }")

        self.assertEqual(features.estimated_nodes, 5)

    def test_unsupplied_limit_variable_is_charged_as_an_unbounded_list(self):
        features = self.features_for("query ($page: Int) { locations(limit: $page) { name } }")

        self.assertEqual(features.estimated_nodes, 1001)

    def test_limit_is_capped_by_the_max_multiplier(self):
        features = self.features_for("{ locations(limit: 999999) { name } }")

        self.assertEqual(features.estimated_nodes, 1001)

    def test_typename_is_free(self):
        with_typename = self.features_for("{ locations(limit: 10) { __typename name } }")
        without_typename = self.features_for("{ locations(limit: 10) { name } }")

        self.assertEqual(with_typename.estimated_nodes, without_typename.estimated_nodes)

    def test_fragments_are_counted(self):
        fragment_nodes = self.features_for(
            "{ locations(limit: 10) { ...LocationFields } } fragment LocationFields on LocationType { name }"
        ).estimated_nodes
        inline_nodes = self.features_for("{ locations(limit: 10) { name } }").estimated_nodes

        self.assertEqual(fragment_nodes, inline_nodes)

    def test_several_root_fields_are_summed(self):
        features = self.features_for('{ locations(limit: 10) { name } location(id: "abc") { name } }')

        self.assertEqual(features.estimated_nodes, 13)

    def test_indexable_lookup_adds_its_cost(self):
        without_filter = self.cost_for("{ locations(limit: 10) { name } }")
        with_filter = self.cost_for('{ locations(limit: 10, name__n: "core") { name } }')

        self.assertEqual(with_filter - without_filter, 3)

    def test_unindexable_lookup_adds_its_cost(self):
        features = self.features_for('{ locations(limit: 10, name__ic: "core") { name } }')

        self.assertEqual(features.unindexable_lookups, 1)
        self.assertEqual(features.indexable_lookups, 0)
        self.assertEqual(estimate_graphql_request_cost(features), 10)

    def test_filter_without_a_lookup_suffix_adds_no_cost(self):
        without_filter = self.cost_for("{ locations(limit: 10) { name } }")
        with_filter = self.cost_for('{ locations(limit: 10, status: "active") { name } }')

        self.assertEqual(with_filter, without_filter)

    def test_pagination_arguments_are_not_filters(self):
        features = self.features_for("{ locations(limit: 10, offset: 20) { name } }")

        self.assertEqual(features.indexable_lookups, 0)
        self.assertEqual(features.unindexable_lookups, 0)

    def test_nested_filter_lookups_are_counted(self):
        features = self.features_for(
            '{ locations(limit: 10, name__ic: "a") { devices(limit: 5, name__ic: "b") { name } } }'
        )

        self.assertEqual(features.unindexable_lookups, 2)

    def test_document_shape_is_measured(self):
        features = self.features_for("{ locations(limit: 10) { name devices(limit: 5) { name } } }")

        self.assertEqual(features.field_count, 4)
        self.assertEqual(features.max_depth, 3)
        self.assertEqual(features.operation_type, "query")

    def test_unparseable_query_is_charged_the_base_read_cost(self):
        features = self.features_for("{ locations(limit: 10) { name }")

        self.assertFalse(features.parse_ok)
        self.assertEqual(estimate_graphql_request_cost(features), 5)

    def test_empty_body_is_charged_the_base_read_cost(self):
        request = self.request_factory.post("/api/graphql/", data="", content_type="application/json")
        features = classify_graphql_request_features(request)

        self.assertFalse(features.parse_ok)
        self.assertEqual(estimate_graphql_request_cost(features), 5)

    def test_field_missing_from_the_schema_is_not_charged_as_a_list(self):
        features = self.features_for("{ nonexistent(limit: 10) { name } }")

        self.assertTrue(features.parse_ok)
        self.assertEqual(features.estimated_nodes, 2)
        self.assertEqual(estimate_graphql_request_cost(features), 6)

    def test_get_request_query_parameter_is_read(self):
        request = self.request_factory.get("/api/graphql/", {"query": "{ locations(limit: 10) { name } }"})
        features = classify_graphql_request_features(request)

        self.assertTrue(features.parse_ok)
        self.assertEqual(features.estimated_nodes, 11)

    @override_settings(RATE_LIMITING_GRAPHQL_NODE_COST=0.0, RATE_LIMITING_GRAPHQL_READ_COST=0.0)
    def test_zeroed_weights_make_every_query_free(self):
        self.assertEqual(self.cost_for("{ locations { name } }"), 0)

    def test_cost_never_decreases_as_the_requested_limit_increases(self):
        costs = [self.cost_for("{ locations(limit: %d) { name } }" % limit) for limit in [1, 2, 5, 10, 50, 100, 500]]

        self.assertEqual(costs, sorted(costs))


class GraphQLComplexityLibraryContractTestCase(SimpleTestCase):
    def test_list_fields_fan_out_and_plain_fields_do_not(self):
        leaf = Field(name="name", complexity=1)
        to_one = Field(name="parent", complexity=1)
        to_one.add_child(Field(name="name", complexity=1))

        to_many = ListField(name="devices", complexity=1, count=10)
        to_many.add_child(Field(name="name", complexity=1))

        root = RootNode(name="root")
        root.add_child(leaf)
        root.add_child(to_one)
        root.add_child(to_many)

        self.assertEqual(leaf.evaluate(), 1)
        self.assertEqual(to_one.evaluate(), 2)
        self.assertEqual(to_many.evaluate(), 11)
        self.assertEqual(root.evaluate(), 14)
