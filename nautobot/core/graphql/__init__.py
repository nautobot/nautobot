from django.apps import apps
from graphene.types import BigInt
from graphene_django.settings import graphene_settings
from graphql import execute, ExecutionResult, parse, validate

from nautobot.core.graphql.validation import get_validation_rules
from nautobot.core.utils.requests import mock_wsgi_request


def execute_query(query, variables=None, request=None, user=None):
    """Execute a query from the ORM.

    Args:
        query (str): String with GraphQL query.
        variables (dict, optional): If the query has variables they need to be passed in as a dictionary.
        request (django.core.handlers.wsgi.WSGIRequest, optional): Used to authenticate.
        user (django.contrib.auth.models.User, optional): Used to authenticate.

    Returns:
        (ExecutionResult): Result for query. If the query fails validation, as when it exceeds the configured
            `GRAPHQL_MAX_DEPTH` or `GRAPHQL_MAX_ALIASES`, it is not executed, and the result has `data` of `None`
            and the validation errors in `errors`.

    Raises:
        GraphQLError: If the query cannot be parsed.
    """
    if not request and not user:
        raise ValueError("Either request or username should be provided")
    if not request:
        request = mock_wsgi_request(user=user, REQUEST_METHOD="POST", PATH_INFO="/graphql/")
    schema = graphene_settings.SCHEMA.graphql_schema
    document = parse(query)
    validation_errors = validate(schema, document, get_validation_rules())
    if validation_errors:
        return ExecutionResult(data=None, errors=validation_errors)
    if variables:
        return execute(schema=schema, document=document, context_value=request, variable_values=variables)
    return execute(schema=schema, document=document, context_value=request)


def execute_saved_query(saved_query_name, **kwargs):
    """Execute saved query from the ORM.

    Args:
        saved_query_name (str): Name of a saved GraphQL query.

    Keyword Args:
        variables (Optional[dict]): If the query has variables they need to be passed in as a dictionary.
        request (Optional[django.core.handlers.wsgi.WSGIRequest]): Used to authenticate.
        user (Optional[django.contrib.auth.models.User]): Used to authenticate.

    Returns:
        (GraphQLDocument): Result for query
    """
    query = apps.get_model("extras", "GraphQLQuery").objects.get(name=saved_query_name)
    return execute_query(query=query.query, **kwargs)


class BigInteger(BigInt):
    """For backwards compatibility only."""
