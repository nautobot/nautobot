import dataclasses
import json
import logging
import math

from django.conf import settings
from django.utils.module_loading import import_string
from graphql import GraphQLList, GraphQLNonNull, parse, TypeInfo, TypeInfoVisitor, visit, Visitor
from graphql.language.ast import (
    ArgumentNode,
    FieldNode,
    FragmentDefinitionNode,
    InlineFragmentNode,
    IntValueNode,
    NameNode,
    OperationDefinitionNode,
    VariableNode,
)
from graphql_complexity import ComplexityEstimator
from graphql_complexity.config import Config
from graphql_complexity.evaluator.complexity import build_complexity_tree
from graphql_complexity.evaluator.nodes import ListField

from nautobot.core.rate_limiting.rest_calculator import INDEXABLE_LOOKUPS, UNINDEXABLE_LOOKUPS

stdlib_logger = logging.getLogger(__name__)

PAGE_ARGUMENT_NAME = "limit"

NON_FILTER_ARGUMENTS = frozenset(
    {
        "limit",
        "offset",
    }
)


class NautobotComplexityEstimator(ComplexityEstimator):
    def get_field_complexity(self, node, type_info, path):
        return 1


def get_graphql_schema():
    from graphene_django.settings import graphene_settings

    return graphene_settings.SCHEMA.graphql_schema


def get_custom_rate_limiting_graphql_complexity_cost_estimation_function():
    dotted_import_path = settings.RATE_LIMITING_GRAPHQL_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION

    if not dotted_import_path:
        return None

    return import_string(dotted_import_path)


def extract_graphql_document(request):
    if request.method == "GET":
        return request.GET.get("query"), None

    if request.method != "POST":
        return None, None

    try:
        body = request.body
    except Exception:
        return None, None

    content_type = request.content_type or ""

    if "application/graphql" in content_type:
        try:
            return body.decode("utf-8"), None
        except UnicodeDecodeError:
            return None, None

    if "application/json" not in content_type:
        return None, None

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None, None

    if not isinstance(payload, dict):
        return None, None

    query = payload.get("query")
    variables = payload.get("variables")

    if not isinstance(variables, dict):
        variables = None

    return query, variables


def collect_operation_variables(document, supplied_variables):
    variables = dict(supplied_variables or {})

    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        for variable_definition in definition.variable_definitions or ():
            name = variable_definition.variable.name.value
            if name in variables:
                continue
            if not isinstance(variable_definition.default_value, IntValueNode):
                continue
            variables[name] = int(variable_definition.default_value.value)

    return variables


def resolve_page_argument_value(argument, variables):
    if isinstance(argument.value, IntValueNode):
        return int(argument.value.value)

    if isinstance(argument.value, VariableNode):
        supplied_value = variables.get(argument.value.name.value)
        if isinstance(supplied_value, bool):
            return None
        if isinstance(supplied_value, int):
            return supplied_value

    return None


def iterate_field_nodes(document):
    pending = []

    for definition in document.definitions:
        if not isinstance(definition, (OperationDefinitionNode, FragmentDefinitionNode)):
            continue
        if definition.selection_set is not None:
            pending.append(definition.selection_set)

    while pending:
        selection_set = pending.pop()
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                yield selection
                if selection.selection_set is not None:
                    pending.append(selection.selection_set)
            elif isinstance(selection, InlineFragmentNode) and selection.selection_set is not None:
                pending.append(selection.selection_set)


def find_page_argument(field):
    for argument in field.arguments or ():
        if argument.name.value == PAGE_ARGUMENT_NAME:
            return argument

    return None


def set_page_argument(field, rows):
    page_argument = find_page_argument(field)

    if page_argument is not None:
        page_argument.value = IntValueNode(value=str(rows))
        return

    added_argument = ArgumentNode(
        name=NameNode(value=PAGE_ARGUMENT_NAME),
        value=IntValueNode(value=str(rows)),
    )
    field.arguments = (*(field.arguments or ()), added_argument)


class PageArgumentNormalizer(Visitor):
    def __init__(self, type_info, variables, unbounded_list_size, related_list_size):
        super().__init__()
        self.type_info = type_info
        self.variables = variables
        self.unbounded_list_size = unbounded_list_size
        self.related_list_size = related_list_size

    def enter_field(self, node, *args):
        field_type = self.type_info.get_type()

        while isinstance(field_type, GraphQLNonNull):
            field_type = field_type.of_type

        if not isinstance(field_type, GraphQLList):
            return

        field_definition = self.type_info.get_field_def()
        accepts_page_argument = field_definition is not None and PAGE_ARGUMENT_NAME in field_definition.args

        if not accepts_page_argument:
            set_page_argument(node, self.related_list_size)
            return

        page_argument = find_page_argument(node)

        if page_argument is None:
            return

        resolved_value = resolve_page_argument_value(page_argument, self.variables)

        if resolved_value is None or resolved_value > 0:
            return

        page_argument.value = IntValueNode(value=str(self.unbounded_list_size))


def normalize_page_arguments(document, schema, variables, unbounded_list_size, related_list_size):
    type_info = TypeInfo(schema)
    normalizer = PageArgumentNormalizer(type_info, variables, unbounded_list_size, related_list_size)
    visit(document, TypeInfoVisitor(type_info, normalizer))


def count_filter_lookups(document):
    indexable_lookups = 0
    unindexable_lookups = 0

    for field in iterate_field_nodes(document):
        for argument in field.arguments or ():
            name = argument.name.value
            if name in NON_FILTER_ARGUMENTS:
                continue
            last_segment = name.split("__")[-1]
            if last_segment in INDEXABLE_LOOKUPS:
                indexable_lookups += 1
            if last_segment in UNINDEXABLE_LOOKUPS:
                unindexable_lookups += 1

    return indexable_lookups, unindexable_lookups


def measure_document_shape(document):
    field_count = 0
    max_depth = 0
    pending = []

    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode) and definition.selection_set is not None:
            pending.append((definition.selection_set, 1))

    while pending:
        selection_set, depth = pending.pop()
        max_depth = max(max_depth, depth)
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                field_count += 1
                if selection.selection_set is not None:
                    pending.append((selection.selection_set, depth + 1))
            elif isinstance(selection, InlineFragmentNode) and selection.selection_set is not None:
                pending.append((selection.selection_set, depth))

    return field_count, max_depth


def count_unbounded_lists(complexity_tree, unbounded_list_size):
    unbounded_lists = 0
    pending = [complexity_tree]

    while pending:
        node = pending.pop()
        if isinstance(node, ListField) and node.count >= unbounded_list_size:
            unbounded_lists += 1
        pending.extend(node.children)

    return unbounded_lists


def read_operation_type(document):
    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode):
            return definition.operation.value

    return ""


@dataclasses.dataclass
class GraphQLRequestFeatures:
    parse_ok: bool = False
    operation_type: str = ""
    field_count: int = 0
    max_depth: int = 0
    estimated_nodes: int = 0
    indexable_lookups: int = 0
    unindexable_lookups: int = 0
    unbounded_lists: int = 0


def classify_graphql_request_features(request):
    graphql_request_features = GraphQLRequestFeatures()

    query, supplied_variables = extract_graphql_document(request)

    if not query:
        return graphql_request_features

    try:
        document = parse(query)
    except Exception:
        return graphql_request_features

    try:
        variables = collect_operation_variables(document, supplied_variables)
        unbounded_list_size = int(settings.RATE_LIMITING_GRAPHQL_UNBOUNDED_LIST_SIZE)
        related_list_size = int(settings.RATE_LIMITING_GRAPHQL_RELATED_LIST_SIZE)
        max_multiplier = int(settings.RATE_LIMITING_GRAPHQL_MAX_MULTIPLIER)
        schema = get_graphql_schema()

        normalize_page_arguments(document, schema, variables, unbounded_list_size, related_list_size)

        indexable_lookups, unindexable_lookups = count_filter_lookups(document)
        field_count, max_depth = measure_document_shape(document)

        complexity_tree = build_complexity_tree(
            document,
            schema,
            NautobotComplexityEstimator(),
            Config(
                count_arg_name=PAGE_ARGUMENT_NAME,
                count_missing_arg_value=unbounded_list_size,
                max_multiplier=max_multiplier,
            ),
            variables,
        )
        estimated_nodes = complexity_tree.evaluate()
        unbounded_lists = count_unbounded_lists(complexity_tree, min(unbounded_list_size, max_multiplier))
    except Exception:
        stdlib_logger.exception("GraphQL complexity cost estimation failed; charging the base read cost")
        return graphql_request_features

    graphql_request_features.parse_ok = True
    graphql_request_features.operation_type = read_operation_type(document)
    graphql_request_features.field_count = field_count
    graphql_request_features.max_depth = max_depth
    graphql_request_features.estimated_nodes = estimated_nodes
    graphql_request_features.indexable_lookups = indexable_lookups
    graphql_request_features.unindexable_lookups = unindexable_lookups
    graphql_request_features.unbounded_lists = unbounded_lists

    return graphql_request_features


def estimate_graphql_request_cost(graphql_request_features):
    total_request_cost = settings.RATE_LIMITING_GRAPHQL_READ_COST

    if not graphql_request_features.parse_ok:
        return math.ceil(total_request_cost)

    node_cost = graphql_request_features.estimated_nodes * settings.RATE_LIMITING_GRAPHQL_NODE_COST
    total_request_cost += node_cost

    indexable_lookups_cost = (
        graphql_request_features.indexable_lookups * settings.RATE_LIMITING_REST_INDEXABLE_LOOKUP_COST
    )
    total_request_cost += indexable_lookups_cost

    unindexable_lookups_cost = (
        graphql_request_features.unindexable_lookups * settings.RATE_LIMITING_REST_UNINDEXABLE_LOOKUP_COST
    )
    total_request_cost += unindexable_lookups_cost

    return math.ceil(total_request_cost)
