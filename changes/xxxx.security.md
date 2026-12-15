Added the `GRAPHQL_MAX_DEPTH` and `GRAPHQL_MAX_ALIASES` configuration settings, which limit the nesting depth (default 10) and the number of aliased fields (default 50) permitted in a GraphQL query.
Fixed `execute_query()`, `execute_saved_query()`, and the saved GraphQL query `run` REST API endpoint running a query without validating it first.
