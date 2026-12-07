# Rate Limiting

+++ 3.3.0

Nautobot can rate limit REST API requests for each API token, to protect the server from clients that send too much work.

Nautobot uses a _complexity cost_ model. For each request, Nautobot estimates how much work the request will take and charges that estimate to the token's budget, which is the number of cost points the token can consume in one time period. A cheap request consumes a little of the budget, and an expensive request consumes more.

Rate limiting is disabled by default.

!!! info "Intended use"
    Rate limiting is designed for well-meaning clients that cause too much load by mistake, such as a script that requests every record in a loop, or an integration that polls with `depth=10` every few seconds. Rate limiting tells those clients to slow down before they overload the server.

    Rate limiting is not a security control. It is not designed to stop a user who is deliberately trying to attack or overload your infrastructure, for example by creating many tokens or by sending requests without a token. Use your network, reverse proxy, or API gateway controls to protect against attacks.

## Requirements

Nautobot stores each token's consumed budget in Redis. See [Redis](redis.md) for setup instructions.

If Nautobot cannot reach Redis, Nautobot serves the request without charging the budget, and the response reports the full budget. Nautobot counts each failure in the `nautobot_rate_limiting_rest_backend_errors` Prometheus metric. See [Prometheus Metrics](../guides/prometheus-metrics.md#rate-limiting-metrics).

## Which Requests Are Rate Limited

When enforced, Nautobot rate limits every request to the REST API root, `/api/`, except requests to the GraphQL endpoint at `/api/graphql/` (see [GraphQL Rate Limiting](#graphql-rate-limiting)).

Each token has a budget, and Nautobot looks up that budget by the exact value of the request's `Authorization` header. Nautobot charges the budget before it authenticates the request, so this step uses the header value as sent and does not check whether the token is valid:

- Each token has its own budget. Two tokens of the same user have separate budgets.
- A request without an `Authorization` header is never charged. This includes requests authenticated by a browser session, such as the browsable API. These responses still have rate limiting headers, and the headers always report the full budget.
- Nautobot charges a request with an invalid token to a budget for that header value, then rejects the request when it authenticates it.

Nautobot does not rate limit UI pages.

!!! note
    Budgets are per token by design, so a reverse proxy can compute the same key from the `Authorization` header (see [Using Prometheus Metrics](#using-prometheus-metrics)). A user with several tokens gets several budgets, which is acceptable because rate limiting is meant for well-meaning clients.

## Budget and Window

[`RATE_LIMITING_REST_BUDGET`](settings.md#rate_limiting_rest_budget) sets how many cost points each token can consume in one window. The default is `1000`.

[`RATE_LIMITING_REST_BUDGET_WINDOW_IN_SECONDS`](settings.md#rate_limiting_rest_budget_window_in_seconds) sets the length of the window. The default is `60` seconds.

A token's window starts at its first charged request. When the window ends, Redis deletes the token's consumed budget, and Nautobot starts a new window at the token's next charged request. Requests made during a window do not make the window longer.

## REST Rate Limiting

### REST Rate Limiting Modes

[`RATE_LIMITING_REST_MODE`](settings.md#rate_limiting_rest_mode) sets the rate limiting mode.

| Mode      | Behavior |
|-----------|----------|
| `off`     | [DEFAULT] Nautobot does not rate limit requests. Responses have no rate limiting headers. |
| `report`  | Nautobot estimates each request's cost and adds it to the response headers. No budget is consumed and no request is denied. |
| `enforce` | Nautobot charges each request's cost to the token's budget, and denies requests after the budget is fully consumed. |

Start with `report` to see what your clients' requests cost, then switch to `enforce`.

!!! note
    In `report` mode the `RateLimit` header always reports the full budget. The `X-Nautobot-Cost` header shows each request's cost, but no header shows which requests `enforce` would have denied.

### Read and Write Requests

Nautobot estimates the cost of read requests and write requests differently.

- Read requests are `GET`, `HEAD`, and `OPTIONS`. Nautobot estimates their cost from the query parameters, as described in [REST Read Request Cost](#rest-read-request-cost).
- Write requests are `DELETE`, `PATCH`, `POST`, and `PUT`. Each one costs [`RATE_LIMITING_REST_WRITE_COST`](settings.md#rate_limiting_rest_write_cost), no matter how many objects it creates, changes, or deletes. A bulk `POST` of 500 objects costs the same as a `POST` of one object.

Requests that use any other HTTP method have no cost and are never denied.

Nautobot rounds every cost up to a whole number.

### REST Read Request Cost

Nautobot estimates the cost of a read request from its query parameters only. It does not run the query first, so the cost does not depend on how many records match.

The built-in estimate is a heuristic, and it can be wrong for your data. For example, a filter on a model with a few hundred records costs the same as the same filter on a model with millions of records. If the built-in estimate does not match the load your clients' requests cause, you can tune the cost settings, or replace the estimate with your own function (see [Custom Complexity Cost Function](#custom-complexity-cost-function)).

The built-in estimate for a read request is:

```no-highlight
cost = ceil(
    ((READ_COST + page_size * ROW_COST) * (1 + depth * DEPTH_MULTIPLIER_PER_LEVEL)
      + indexable_lookups * INDEXABLE_LOOKUP_COST
      + unindexable_lookups * UNINDEXABLE_LOOKUP_COST)
    * COMPUTED_FIELDS_MULTIPLIER   (only when include=computed_fields)
    * CSV_MULTIPLIER               (only when format=csv)
)
```

Each part of the formula:

- **`page_size`** is the number of records on the page the request asks for:
    - With no `limit` (or a `limit` that is negative or not a number), the page size is [`PAGINATE_COUNT`](settings.md#paginate_count).
    - With `limit=N`, the page size is `N`, but no more than [`MAX_PAGE_SIZE`](settings.md#max_page_size).
    - With `limit=0`, the page size is `MAX_PAGE_SIZE`. If `MAX_PAGE_SIZE` is also `0`, the request can return every record, and Nautobot estimates its cost as if it returned 100,000 rows.
    - A request for a single object, such as `/api/dcim/devices/<id>/`, costs the same as a full page of a list request.
- **`depth`** is the value of the `depth` query parameter. The depth multiplier applies only to the base cost and the row cost. Filter costs are added after it, so `depth` does not multiply them.
- **`indexable_lookups`** and **`unindexable_lookups`** count the filter parameters whose name ends in one of the lookups listed in [Filter Lookups](#filter-lookups). Nautobot counts each parameter name once, so `name=a&name=b` counts once.
- **`include=computed_fields`** multiplies the whole cost once, however many computed fields the model has. Other `include` values, such as `config_context`, add no cost.
- **`format=csv`** multiplies the whole cost. When a client requests CSV with an `Accept: text/csv` header and no `format` parameter, Nautobot does not apply the CSV multiplier.

#### Filter Lookups

The lookup is the part of a query parameter name after the last `__`. For example, the lookup of `name__ic` is `ic`. Nautobot uses the lookup to decide which filter cost to add.

| Kind | Lookups | Cost per filter |
|------|---------|-----------------|
| Indexable | `n`, `exact`, `iexact`, `in`, `gt`, `gte`, `lt`, `lte`, `isnull`, `startswith`, `istartswith`, `isw`, `nisw` | `RATE_LIMITING_REST_INDEXABLE_LOOKUP_COST` |
| Unindexable | `contains`, `icontains`, `ic`, `nic`, `ie`, `nie`, `endswith`, `iendswith`, `iew`, `niew`, `regex`, `iregex`, `re`, `nre`, `ire`, `nire` | `RATE_LIMITING_REST_UNINDEXABLE_LOOKUP_COST` |

!!! warning
    A filter without a lookup suffix, such as `name=core-01` or `location=hq`, is in neither list, so it adds no filter cost.

These query parameters are never counted as filters, so they add no filter cost: `limit`, `offset`, `depth`, `format`, `include`, `exclude`, `sort`, `api_version`, and `q`. The `q` search parameter searches several fields with `icontains`, but adds no costs.

#### Examples

The examples below use the default cost settings, `PAGINATE_COUNT=50`, and `MAX_PAGE_SIZE=1000`.

| Request | Cost | How it adds up |
|---------|------|----------------|
| `GET /api/dcim/devices/` | 10 | `5 + 50 * 0.1` |
| `GET /api/dcim/devices/?limit=1` | 6 | `5 + 1 * 0.1`, rounded up |
| `GET /api/dcim/devices/?location=hq&status=active` | 10 | Filters without a lookup suffix cost nothing |
| `GET /api/dcim/devices/?limit=200&depth=1&name__ic=core` | 53 | `(5 + 20) * 2 + 3` |
| `GET /api/dcim/devices/?limit=200&depth=1&name__ic=core&format=csv` | 159 | `53 * 3` |
| `GET /api/dcim/devices/?depth=2&include=computed_fields` | 90 | `(5 + 5) * 3 * 3` |
| `GET /api/dcim/devices/?limit=0` | 105 | `5 + 1000 * 0.1` |
| `POST /api/dcim/devices/` | 10 | Flat write cost |

### REST Complexity Cost Settings

| Setting | Default | Description |
|---------|---------|-------------|
| [`RATE_LIMITING_REST_MODE`](settings.md#rate_limiting_rest_mode) | `off` | `off`, `report`, or `enforce`. |
| [`RATE_LIMITING_REST_BUDGET`](settings.md#rate_limiting_rest_budget) | `1000` | Cost points each token can consume in one window. |
| [`RATE_LIMITING_REST_BUDGET_WINDOW_IN_SECONDS`](settings.md#rate_limiting_rest_budget_window_in_seconds) | `60` | Length of each token's window, in seconds. |
| [`RATE_LIMITING_REST_READ_COST`](settings.md#rate_limiting_rest_read_cost) | `5.0` | Base cost of every read request. |
| [`RATE_LIMITING_REST_WRITE_COST`](settings.md#rate_limiting_rest_write_cost) | `10.0` | Cost of every write request. |
| [`RATE_LIMITING_REST_ROW_COST`](settings.md#rate_limiting_rest_row_cost) | `0.1` | Cost of each row on the requested page. |
| [`RATE_LIMITING_REST_INDEXABLE_LOOKUP_COST`](settings.md#rate_limiting_rest_indexable_lookup_cost) | `3.0` | Cost of each filter with an indexable lookup. |
| [`RATE_LIMITING_REST_UNINDEXABLE_LOOKUP_COST`](settings.md#rate_limiting_rest_unindexable_lookup_cost) | `3.0` | Cost of each filter with an unindexable lookup. |
| [`RATE_LIMITING_REST_DEPTH_MULTIPLIER_PER_LEVEL`](settings.md#rate_limiting_rest_depth_multiplier_per_level) | `1.0` | Added to the depth multiplier for each level of `depth`. |
| [`RATE_LIMITING_REST_COMPUTED_FIELDS_MULTIPLIER`](settings.md#rate_limiting_rest_computed_fields_multiplier) | `3.0` | Multiplies the cost once when `include=computed_fields` is set. |
| [`RATE_LIMITING_REST_CSV_MULTIPLIER`](settings.md#rate_limiting_rest_csv_multiplier) | `3.0` | Multiplies the cost when `format=csv` is set. |
| [`RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION`](settings.md#rate_limiting_custom_complexity_cost_estimation_function) | `""` | Replaces the built-in cost estimate. |

See [Settings](settings.md) for the full reference on each setting.

### REST Response Headers

When `RATE_LIMITING_REST_MODE` is `report` or `enforce`, Nautobot adds these headers to the response of every REST API request it rate limits, including denied ones. The `RateLimit-Policy` and `RateLimit` headers use the format from the [IETF HTTP API RateLimit Headers draft specification](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-ratelimit-headers).

| Header             | Description |
|--------------------|-------------|
| `X-Nautobot-Cost`  | The estimated cost of this request. |
| `RateLimit-Policy` | The budget settings: `q` is the budget, and `w` is the window length in seconds. |
| `RateLimit`        | The budget state after this request: `r` is the budget remaining (never below `0`), and `t` is the seconds left in the window. |

Example for `GET /api/dcim/devices/` as the first request in a window:

```no-highlight
RateLimit-Policy: "rest-complexity-cost";q=1000;w=60
RateLimit: "rest-complexity-cost";r=990;t=60
X-Nautobot-Cost: 10
```

## Denied Requests

In `enforce` mode, Nautobot denies a request when the token's budget was already fully consumed before the request arrived. The request that consumes the last of the budget is still served, even when its cost is larger than what was left. For example, with 5 points left, a request that costs 50 is served, and the next request is denied.

Nautobot serves that last request because some requests cost more than the whole budget. If Nautobot denied every request that costs more than the remaining budget, a request like `GET /api/dcim/devices/?limit=0` with a large `MAX_PAGE_SIZE` could never be served. Under this rule, any request is served when the token starts a new window.

Nautobot returns `HTTP 429 Too Many Requests` for a denied request:

```json
{"detail": "Request denied. This token's rate limit budget is fully consumed until the window resets."}
```

The `Retry-After` header has the number of seconds left in the window.

!!! note
    Nautobot still charges the cost of a denied request to the token's budget, and adds it to the `nautobot_rate_limiting_rest_complexity_cost` metric. Charging a denied request has no other effect. The budget is already fully consumed, so the request does not change which later requests are denied, and it does not make the window longer. The client can send requests again when the window ends.

## GraphQL Rate Limiting

Nautobot does not rate limit GraphQL requests. This applies to the GraphQL endpoint at `/api/graphql/` and to the GraphiQL page at `/graphql/`. GraphQL requests do not consume any of a token's budget.

!!! note
    Rate limiting for GraphQL requests is planned for a future release.

## Custom Complexity Cost Function

[`RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION`](settings.md#rate_limiting_custom_complexity_cost_estimation_function) replaces Nautobot's built-in cost estimate with your own function.

When `RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION` is an empty string (the default), Nautobot uses the built-in estimate.

To override the estimate, set `RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION` to the dotted import path of a function, for example `my_package.my_module.my_function` or `nautobot_config.estimate_request_cost`. The function must be importable: define it in an installed Python package, in a Nautobot App, or in `nautobot_config.py` itself (referenced as `nautobot_config.<function_name>`).

Nautobot's system checks import the path at startup and report an error if the path cannot be imported (`nautobot.core.E012`) or is not callable (`nautobot.core.E013`).

The function accepts one argument, the `HttpRequest` to estimate, and returns a number that is `0` or higher. Nautobot rounds the number up and uses it as the request's cost.

!!! warning
    If the function raises an exception, or returns anything other than a number that is `0` or higher, Nautobot logs an error and uses a cost of `0` for the request. The request is still served, so a broken function does not break the REST API, but Nautobot does not rate limit any request until the function is fixed. Watch the Nautobot logs for errors that name `RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION`.

Nautobot calls the function for every read and write request to the REST API. Use `request.method` to give reads and writes different costs. The function replaces the built-in estimate for write requests too, so `RATE_LIMITING_REST_WRITE_COST` has no effect while a custom function is set.

### Custom Complexity Cost Function - Flat Example

This function makes every REST API request cost 1, so the budget becomes a plain request count: with the default settings, each token can make 1000 requests every 60 seconds.

```python
# nautobot_config.py

RATE_LIMITING_REST_MODE = "enforce"
RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION = "nautobot_config.estimate_request_cost"


def estimate_request_cost(request):
    """Charge a flat cost for every API request."""
    return 1
```

### Custom Complexity Cost Function - Using `RestReadRequestFeatures` Object

`classify_rest_read_request_features()` in [`nautobot/core/rate_limiting/rest_calculator.py`](https://github.com/nautobot/nautobot/blob/main/nautobot/core/rate_limiting/rest_calculator.py) reads a request's query parameters and returns a `RestReadRequestFeatures` object. The built-in estimate, `estimate_rest_read_request_cost()`, uses the same object. A custom function can call `classify_rest_read_request_features()` and use its own weights.

`RestReadRequestFeatures` has these attributes:

| Attribute | Description |
|-----------|-------------|
| `records_per_page` | The `limit` query parameter as an integer, or `None` when it is missing or not a number. |
| `depth` | The `depth` query parameter, from `0` to `1000`. |
| `opt_in_fields` | The values of the `include` query parameter. |
| `response_format` | The `format` query parameter. |
| `filter_count` | The number of filter parameters, including filters with no lookup suffix. |
| `indexable_lookups` | The number of filters with an indexable lookup. |
| `unindexable_lookups` | The number of filters with an unindexable lookup. |
| `includes_computed_fields` | `True` when `include=computed_fields` is set. |
| `is_csv` | `True` when `format=csv` is set. |

```python
# nautobot_config.py

from nautobot.core.rate_limiting.rest_calculator import (
    READ_METHODS,
    classify_rest_read_request_features,
)

RATE_LIMITING_REST_MODE = "enforce"
RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION = "nautobot_config.estimate_request_cost"


def estimate_request_cost(request):
    if request.method not in READ_METHODS:
        return 10

    rest_read_request_features = classify_rest_read_request_features(request)

    cost = 1
    cost += rest_read_request_features.depth * 2
    cost += rest_read_request_features.filter_count
    cost += rest_read_request_features.unindexable_lookups * 5

    if rest_read_request_features.includes_computed_fields:
        cost += 10
    if rest_read_request_features.is_csv:
        cost *= 3

    return cost
```

This example uses `filter_count`, so filters without a lookup suffix also cost something.

## Using Prometheus Metrics

Nautobot records the cost estimate of each REST API request as a Prometheus metric, labeled by token. Nautobot can also record how long each request takes, and how much of that time is spent in the database (see [Request Performance Measurements](request-performance-measurements.md)). See [Prometheus Metrics](../guides/prometheus-metrics.md#rate-limiting-metrics) for the metric names, and [Configuration](../guides/prometheus-metrics.md#configuration) for how to expose them with `METRICS_ENABLED`.

The token label is a hash of the request's `Authorization` header: the first 16 characters of its hexadecimal SHA-256 hash. Another system can compute the same hash from a request, so it can match requests to the metrics without storing token keys. The hash is secure for randomly generated tokens, which is how Nautobot creates them: the token key cannot be recovered from the hash.

These metrics not only support monitoring, but can enable two key use cases.

### Rate Limiting Outside Nautobot

You may already rate limit at a reverse proxy or API gateway, or you may want a time period or an action that Nautobot does not offer, such as slowing a client down or notifying its owner. A proxy on its own can only count requests. It cannot estimate what a request costs.

To rate limit outside Nautobot, run Nautobot in `report` mode (see [REST Rate Limiting Modes](#rest-rate-limiting-modes)). Nautobot estimates the cost of every request (see [REST Read Request Cost](#rest-read-request-cost)) and adds it to the `nautobot_rate_limiting_rest_complexity_cost` metric, but does not charge budgets or deny requests. Prometheus can then add up each token's cost over any period and send an alert for each token over your limit. For example, Alertmanager can call a webhook that adds the token's hash to a deny list in the proxy. The proxy computes the hash of each request's `Authorization` header and rejects requests whose hash is on the list.

Rate limiting through Prometheus denies requests later than `enforce` mode does, because Prometheus reads new counts only when it scrapes `/metrics`.

### Scaling Out

When API load grows, you can add Nautobot web servers, for example by adding pods in Kubernetes. Rate limits stay the same as you add servers, as long as every server uses the same Redis server, because Nautobot stores each token's consumed budget in Redis (see [Requirements](#requirements)).

The metrics show whether more web servers will help. Add up the metrics from all web servers in Prometheus (see [Multi Processing Notes](../guides/prometheus-metrics.md#multi-processing-notes)), then compare the total cost with the request durations:

- If requests get slower while the share of time spent in the database stays the same, the web servers are too busy, and more web servers will help.
- If the share of time spent in the database rises, the database is too busy, and more web servers will not help.

In Kubernetes, you can use these metrics to add and remove web server pods automatically, for example with a HorizontalPodAutoscaler and a Prometheus metrics adapter.

## Recommended Rollout

Turning on `enforce` mode with the default settings can deny requests from clients that work today. Follow these steps to choose settings that match your installation before you deny any requests.

1. **Turn on the metrics.** Set [`METRICS_ENABLED`](../guides/prometheus-metrics.md#configuration), [`REQUEST_TOTAL_DURATION_HEADER_ENABLED`](settings.md#request_total_duration_header_enabled), and [`REQUEST_DB_DURATION_HEADER_ENABLED`](settings.md#request_db_duration_header_enabled), and configure Prometheus to scrape every web server.
2. **Run in `report` mode.** Set `RATE_LIMITING_REST_MODE` to `report`. Nautobot records each request's cost without charging budgets or denying requests. Leave it on through your busiest periods, such as nightly jobs and scheduled syncs.
3. **Compare cost with time.** The cost and duration metrics have the same `hashed_token` label, so you can compare them for each token. Slow requests with a low cost usually use filters without a lookup suffix, or a very large model (see [REST Read Request Cost](#rest-read-request-cost)). Adjust the cost settings, or write a [custom function](#custom-complexity-cost-function), until a higher cost means a slower request.
4. **Work with the heaviest clients.** The tokens with the highest cost are usually well-meaning scripts that ask for more than they need. To find the token and user for a `hashed_token` label, run this with full admin access in the `nautobot-server nbshell`:

    ```python
    from nautobot.core.rate_limiting.budget_helpers import hash_user_identifier
    from nautobot.users.models import Token


    def find_token_by_hash(hashed_token):
        for token in Token.objects.with_sensitive_fields("key").select_related("user").iterator():
            if hash_user_identifier(f"Token {token.key}") == hashed_token:
                return token
        return None


    token = find_token_by_hash("<hashed_token label value>")
    print(token.user)
    ```

    Help them lower `depth`, replace `limit=0` with a smaller `limit`, filter for only the records they need, or move scheduled jobs to different times. Each fix lowers server load and allows a lower budget.
5. **Choose a budget.** Set [`RATE_LIMITING_REST_BUDGET`](settings.md#rate_limiting_rest_budget) above the highest cost per window of the tokens you accept. Each token gets the full budget, so make sure the server can handle all active tokens using it at once. Tell the owners of tokens still above the budget that `enforce` mode will deny their requests.
6. **Switch to `enforce` mode.** Set `RATE_LIMITING_REST_MODE` to `enforce`. Watch the count of `429` responses in the `django-prometheus` response code metrics, and raise the budget if clients you accept are being denied.
7. **Review regularly.** Clients, data, and Nautobot Apps change over time. Repeat steps 3 to 5 when request durations change, or when you add an integration.
