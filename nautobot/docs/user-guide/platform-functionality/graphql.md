# GraphQL

Nautobot supports a Read-Only GraphQL interface that can be used to query most information present in the database. The GraphQL interface is available at the endpoint `graphql/` for a human to explore and GraphQL can be queried as an API via the endpoint `api/graphql/`. Currently the support for GraphQL is limited to `query`, other operation type like `mutations` and `subscriptions` are not supported. Additionally, GraphQL variables are supported.

The GraphQL implementation is leveraging the `graphene-django` library and supports the [standard GraphQL language](https://graphql.org/learn/queries/).

## How to use the GraphQL interface

The GraphQL interface can be used to query multiple tables at once in a single request. In GraphQL, only the information requested will be returned which can be contrasted to REST APIs. In the example below, this query will return the name of all `interfaces` attached to the device `nyc-sw01` along with all `ip_addresses` attached to those interfaces.

```graphql
query {
  devices(name: "nyc-sw01") {
    name
    interfaces {
      name
      ip_addresses {
        address
      }
    }
  }
}
```

Result

```json
{
  "data": {
    "devices": [
      {
        "name": "nyc-sw01",
        "interfaces": [
          {
            "name": "xe-0/0/0",
            "ip_addresses": [
              {
                "address": "10.52.0.1/30"
              }
            ]
          },
          {
            "name": "xe-0/0/1",
            "ip_addresses": []
          }
        ]
      }
    ]
  }
}
```

It is possible to explore the Graph and create some queries in a human friendly UI at the endpoint `graphql/`. This interface (called `graphqli`) provides a great playground to build new queries as it provides full autocompletion and type validation.

## Querying the GraphQL interface over the REST API

It is possible to query the GraphQL interface via the REST API as well, the endpoint is available at `api/graphql/` and supports the same Token based authentication as all other Nautobot APIs.

A GraphQL Query must be encapsulated in a JSON payload with the `query` key and sent with a POST request. Optionally it is possible to provide a list of `variables` in the same payload as presented below.

```json
{
  "query": "query ($id: Int!) { device(id: $id) { name }}",
  "variables": { "id": 3}
}
```

## Working with Custom Fields

GraphQL custom fields data data is provided in two formats, a "greedy" and a "prefixed" format. The greedy format provides all custom field data associated with this record under a single "custom_field_data" key. This is helpful in situations where custom fields are likely to be added at a later date, the data will simply be added to the same root key and immediately accessible without the need to adjust the query.

```graphql
query {
  locations {
    name
    custom_field_data
  }
}
```

Result

```json
{
  "data": {
    "locations": [
      {
        "name": "nyc-location-01",
        "custom_field_data": {
          "location_size": "large"
        }
      },
      {
        "name": "nyc-location-02",
        "custom_field_data": {
          "location_size": "small"
        }
      }
    ]
  }
}
```

Additionally, by default, all custom fields in GraphQL will be prefixed with `cf_`. A custom field with a `key` of `location_size` will appear in GraphQL as `cf_location_size` as an example. The prefix can be changed by setting the value of [`GRAPHQL_CUSTOM_FIELD_PREFIX`](../administration/configuration/settings.md#graphql_custom_field_prefix).

```graphql
query {
  locations {
    name
    cf_location_size
  }
}
```

Result

```json
{
  "data": {
    "locations": [
      {
        "name": "nyc-location-01",
        "cf_location_size": "large"
      },
      {
        "name": "nyc-location-02",
        "cf_location_size": "small"
      }
    ]
  }
}
```

!!! important
    Custom Fields with the prefixed `cf_` are only available in GraphQL **after** the custom field is created **and** the web service is restarted.

## Working with Relationships

Defined [relationships](./relationship.md) are available in GraphQL as well. In most cases, the associated objects for a given relationship will be available under the key `rel_<relationship_key>`. The one exception is for relationships between objects of the same type that are not defined as symmetric; for these relationships it's important to be able to distinguish between the two "sides" of the relationship, and so the associated objects will be available under `rel_<relationship_key>_source` and/or `rel_<relationship_key>_destination` as appropriate.

!!! important
    Relationships are only available in GraphQL **after** the relationship is created **and** the web service is restarted.

```graphql
query {
  ip_addresses {
    address
    rel_peer_address {
      address
    }
    rel_parent_child_source {
      address
    }
    rel_parent_child_destination {
      address
    }
  }
}
```

Result

```json
{
  "data": {
    "ip_addresses": [
      {
        "address": "10.1.1.1/24",
        "rel_peer_address": {
          "address": "10.1.1.2/24"
        },
        "rel_parent_child_source": null,
        "rel_parent_child_destination": [
          {
            "address": "10.1.1.1/30"
          },
          {
            "address": "10.1.1.1/32"
          }
        ]
      },
      {
        "address": "10.1.1.1/30",
        "rel_peer_address": null,
        "rel_parent_child_source": {
          "address": "10.1.1.1/24"
        },
        "rel_parent_child_destination": []
      },
      {
        "address": "10.1.1.1/32",
        "rel_peer_address": null,
        "rel_parent_child_source": {
          "address": "10.1.1.1/24"
        },
        "rel_parent_child_destination": []
      },
      {
        "address": "10.1.1.2/24",
        "rel_peer_address": {
          "address": "10.1.1.1/24"
        },
        "rel_parent_child_source": null,
        "rel_parent_child_destination": []
      }
    ]
  }
}
```

## Working with Computed Fields

By default, all custom fields in GraphQL will be prefixed with `cpf_`. A computed field name `ip_ptr_record` will appear in GraphQL as `cpf_ip_ptr_record` as an example. The prefix can be changed by setting the value of [`GRAPHQL_COMPUTED_FIELD_PREFIX`](../administration/configuration/settings.md#graphql_computed_field_prefix).

```graphql
{
  ip_addresses {
    address
    dns_name
    cpf_ip_ptr_record
  }
}
```

Result

```json
{
  "data": {
    "ip_addresses": [
      {
        "address": "10.0.0.0/32",
        "dns_name": "ip-10-0-0-0.server.atl01.atc.nautobot.com",
        "cpf_ip_ptr_record": "0.0.0.10.in-addr.arpa"
      },
      {
        "address": "10.0.1.0/32",
        "dns_name": "ip-10-0-1-0.server.atl01.atc.nautobot.com",
        "cpf_ip_ptr_record": "0.1.0.10.in-addr.arpa"
      }
    ]
  }
}
```

!!! important
    Computed Fields with the prefixed `cpf_` are only available in GraphQL **after** the computed field is created **and** the web service is restarted.

## Query Limits

+++ 3.3.1

A single GraphQL query can request a very large amount of data, so Nautobot checks every query against two limits before running it. An administrator can configure both:

- [`GRAPHQL_MAX_DEPTH`](../administration/configuration/settings.md#graphql_max_depth) (default `10`) limits how deeply fields may be nested. Depth counts the levels of nested fields below the top-level field, including fields reached through fragments. For example, this query has a depth of 3:

    ```graphql
    query {
      devices {             # top-level field
        interfaces {        # depth 1
          ip_addresses {    # depth 2
            address         # depth 3
          }
        }
      }
    }
    ```

- [`GRAPHQL_MAX_ALIASES`](../administration/configuration/settings.md#graphql_max_aliases) (default `50`) limits how many aliased fields (such as `first: devices { name }`) a query may contain. Each alias can repeat an expensive field, so aliases inside a fragment are counted every time the fragment is used.

Setting either limit to `0` disables it. The depth limit does not include the fields of GraphQL's built-in introspection queries, which GraphiQL uses to load the schema. Instead, an introspection query is rejected if it nests the `fields`, `interfaces`, `possibleTypes`, or `inputFields` lists of a type three or more levels deep, as each such level multiplies the size of the response. This limit is fixed, and the introspection query that GraphiQL uses stays well within it.

The limits apply to queries sent to GraphiQL and to the `api/graphql/` REST API endpoint, to saved queries run through the REST API, and to queries that Jobs and Apps run with `execute_query()` or `execute_saved_query()`. A query that exceeds a limit is not run, and the response contains only an error:

```json
{
  "errors": [
    {
      "message": "Query has a depth of 12, exceeding the maximum of 10.",
      "locations": [{"line": 1, "column": 1}]
    }
  ]
}
```

To stay within the limits, request only the nested data you need, or split one large query into several smaller ones.

## Saved Queries

Queries can now be stored inside of Nautobot, allowing the user to easily rerun previously defined queries.

Inside of **Extensibility -> Data Management -> GraphQL Queries**, there are views to create and manage GraphQL queries.

Saved queries can be executed from the detailed query view or via a REST API request. The queries can also be populated from the detailed query view into GraphiQL by using the "Open in GraphiQL" button. Additionally, in the GraphiQL UI, there is now a menu item, "Queries", which can be used to populate GraphiQL with any previously saved query.

To execute a stored query via the REST API, a POST request can be sent to `/api/extras/graphql-queries/[uuid]/run/`. Any GraphQL variables required by the query can be passed in as JSON data within the request body.

+++ 3.3.1
    A saved query that exceeds the configured [query limits](#query-limits) can no longer be created or edited. Saved queries that already exceed the limits are kept, but return an error when run. When a [Git repository](../feature-guides/git-data-source.md) sync finds a query file that exceeds a limit, it logs an error, and either does not create the saved query or keeps the previous version of it. To find saved queries that exceed the limits, run [`nautobot-server audit_graphql_queries`](../administration/tools/nautobot-server.md#audit_graphql_queries).

## Permissions Enforcement

Nautobot enforces object "view" [permissions](../administration/guides/permissions.md) on GraphQL queries. As a general pattern, if a portion of the query resolves to:

- **a single related object** (such as via a database foreign key) - if you do not have permissions to `view` that object, the query will return `null`, as if that related object did not exist at all.
- **a list of objects** (such as the root of a GraphQL query, a reverse foreign key relation, or a many-to-many relation) - the list will only contain the objects you have permissions to `view`, and other objects will simply be omitted from the list as if they did not exist at all.

Examples:

```graphql
query {
  devices {
    name
    location {
      name
    }
    interfaces {
      name
    }
  }
}
```

A user with full unrestricted `view` permissions on all Device, Location, and Interface records might get a response like:

```json
{
  "data": {
    "devices": [
      {
        "name": "device1",
        "location": {
          "name": "AMER",
        },
        "interfaces": [
          {
            "name": "Ethernet1",
          },
          {
            "name": "Ethernet2",
          },
          {
            "name": "Ethernet3",
          }
        ]
      },
      ...
    ]
  }
}
```

By contrast, a user with `view` permission on Devices but no permissions to view Locations or Interfaces might get, for the same data and same query:

```json
{
  "data": {
    "devices": [
      {
        "name": "device1",
        "location": null,
        "interfaces": []
      },
      ...
    ]
  }
}
```

and a user with _limited_ `view` permission on Devices and Interfaces might get:

```json
{
  "data": {
    "devices": [
      {
        "name": "device1",
        "location": null,
        "interfaces": [
          {
            "name": "Ethernet3"
          }
        ]
      }
    ]
  }
}
```
