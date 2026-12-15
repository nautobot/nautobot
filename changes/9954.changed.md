Changed `execute_query()` and `execute_saved_query()` to return the validation errors and no data for a query that fails validation; previously they ran the query regardless and could return partial data.
Changed creating or editing a saved GraphQL query, including through a Git repository sync, to fail if the query exceeds `GRAPHQL_MAX_DEPTH` or `GRAPHQL_MAX_ALIASES`.
Changed the `audit_graphql_queries` management command to also report saved GraphQL queries that exceed `GRAPHQL_MAX_DEPTH` or `GRAPHQL_MAX_ALIASES`.
