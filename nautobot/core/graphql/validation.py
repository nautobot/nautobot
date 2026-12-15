"""Validation rules that limit how expensive a GraphQL query may be."""

from graphql import GraphQLError
from graphql.language import (
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    InlineFragmentNode,
    OperationDefinitionNode,
    SKIP,
)
from graphql.validation import specified_rules, ValidationRule

from nautobot.core.constants import GRAPHQL_MAX_ALIASES_DEFAULT, GRAPHQL_MAX_DEPTH_DEFAULT
from nautobot.core.utils.config import get_settings_or_config


class _QueryMeasurer:
    """Measures the nesting depth and the number of aliased fields of a query's selection sets.

    Each fragment is measured once, and the result is reused wherever the fragment is spread, so validation time grows
    linearly with the length of the query text. If every spread were walked instead, a short query could chain
    fragments that each spread the next fragment several times, and validating it would take exponential time.

    graphene's `depth_limit_validator` is not used for this reason, and because it raises `KeyError`, rather than
    reporting an error, on a spread of an undefined fragment.
    """

    def __init__(self, get_fragment):
        """Create a measurer that looks up fragment definitions by name with `get_fragment`."""
        self.get_fragment = get_fragment
        self._fragment_measures = {}

    def measure(self, selection_set):
        """Return `(depth, aliases)` for `selection_set`.

        A field with no subfields has depth 0, and a field with subfields is one deeper than its deepest subfield.
        Introspection fields (such as `__schema`) have depth 0, so GraphiQL can always load the schema; graphql-core's
        standard `MaxIntrospectionDepthRule` limits introspection queries instead (see `get_validation_rules()`).
        Aliases are counted everywhere, and a fragment's aliases are counted once per spread of it.
        """
        depth = 0
        aliases = 0
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                if selection.alias is not None:
                    aliases += 1
                if selection.selection_set is not None:
                    child_depth, child_aliases = self.measure(selection.selection_set)
                    aliases += child_aliases
                    if not selection.name.value.startswith("__"):
                        depth = max(depth, child_depth + 1)
            elif isinstance(selection, InlineFragmentNode):
                child_depth, child_aliases = self.measure(selection.selection_set)
                depth = max(depth, child_depth)
                aliases += child_aliases
            elif isinstance(selection, FragmentSpreadNode):
                child_depth, child_aliases = self._measure_fragment(selection.name.value)
                depth = max(depth, child_depth)
                aliases += child_aliases
        return depth, aliases

    def _measure_fragment(self, name):
        if name not in self._fragment_measures:
            fragment = self.get_fragment(name)
            if fragment is None:
                # graphql-core's `KnownFragmentNamesRule` reports the undefined fragment.
                return 0, 0
            # Store `(0, 0)` for the fragment before measuring it. A fragment that spreads itself (which
            # graphql-core's `NoFragmentCyclesRule` reports) then measures as `(0, 0)` instead of recursing forever.
            self._fragment_measures[name] = (0, 0)
            self._fragment_measures[name] = self.measure(fragment.selection_set)
        return self._fragment_measures[name]


def _get_configured_limits():
    """Return the configured `(GRAPHQL_MAX_DEPTH, GRAPHQL_MAX_ALIASES)`.

    Both values are read from the configuration on every call, so a configuration change applies to the next query.
    """
    return (
        get_settings_or_config("GRAPHQL_MAX_DEPTH", fallback=GRAPHQL_MAX_DEPTH_DEFAULT),
        get_settings_or_config("GRAPHQL_MAX_ALIASES", fallback=GRAPHQL_MAX_ALIASES_DEFAULT),
    )


def _limit_violations(depth, aliases, max_depth, max_aliases):
    """Return a message for each limit that an operation's measured `depth` and `aliases` exceed.

    A limit of 0 or less disables that check.
    """
    messages = []
    if max_depth > 0 and depth > max_depth:
        messages.append(f"Query has a depth of {depth}, exceeding the maximum of {max_depth}.")
    if max_aliases > 0 and aliases > max_aliases:
        messages.append(f"Query has {aliases} aliased fields, exceeding the maximum of {max_aliases}.")
    return messages


def query_limits_rule(max_depth, max_aliases):
    """Return a validation rule that rejects operations deeper than `max_depth` or with more than `max_aliases` aliases.

    A limit of 0 or less disables that check.
    """

    class QueryLimitsRule(ValidationRule):
        def __init__(self, context):
            super().__init__(context)
            self.measurer = _QueryMeasurer(context.get_fragment)

        def enter_operation_definition(self, node, *_args):
            depth, aliases = self.measurer.measure(node.selection_set)
            for message in _limit_violations(depth, aliases, max_depth, max_aliases):
                self.report_error(GraphQLError(message, [node]))
            return SKIP

    return QueryLimitsRule


def get_validation_rules():
    """Return the rules to validate a GraphQL query with: graphql-core's standard rules plus Nautobot's query limits.

    The limits are read from `GRAPHQL_MAX_DEPTH` and `GRAPHQL_MAX_ALIASES` on every call, so a change to either one
    applies to the next query.

    graphql-core's standard rules include `MaxIntrospectionDepthRule`, which rejects introspection queries that nest
    the list fields of `__Type` (such as `fields`) three or more levels deep. Each such level multiplies the size of
    the response, and `GRAPHQL_MAX_DEPTH` does not include introspection fields.
    """
    return [*specified_rules, query_limits_rule(*_get_configured_limits())]


def get_query_limit_violations(document):
    """Return a message for each way an operation in the parsed `document` exceeds the configured query limits.

    Checks only `GRAPHQL_MAX_DEPTH` and `GRAPHQL_MAX_ALIASES`, without the GraphQL schema, so it is cheap enough to
    run when a query is saved. Use `get_validation_rules()` to validate a query fully before executing it.
    """
    fragments = {
        definition.name.value: definition
        for definition in document.definitions
        if isinstance(definition, FragmentDefinitionNode)
    }
    measurer = _QueryMeasurer(fragments.get)
    max_depth, max_aliases = _get_configured_limits()
    messages = []
    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode):
            depth, aliases = measurer.measure(definition.selection_set)
            messages.extend(_limit_violations(depth, aliases, max_depth, max_aliases))
    return messages
