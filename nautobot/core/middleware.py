from abc import ABC, abstractmethod
from contextlib import ExitStack
import json
import logging
import math
import re
import time
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.middleware import RemoteUserMiddleware as RemoteUserMiddleware_
from django.db import connections, ProgrammingError
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import resolve_url
from django.urls import resolve, reverse
from django.urls.exceptions import Resolver404
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.deprecation import MiddlewareMixin
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.log import log_response
from django_structlog.middlewares import RequestMiddleware
from django_structlog.signals import bind_extra_request_failed_metadata
from opentelemetry import trace
from rest_framework import status
import structlog

from nautobot.core.api.utils import is_api_request, rest_api_server_error
from nautobot.core.authentication import (
    assign_groups_to_user,
    assign_permissions_to_user,
)
from nautobot.core.rate_limiting.budget_helpers import (
    charge_bucket,
    get_rate_limit_bucket_id,
    hash_user_identifier,
)
from nautobot.core.rate_limiting.graphql_calculator import (
    classify_graphql_request_features,
    estimate_graphql_request_cost,
    get_custom_rate_limiting_graphql_complexity_cost_estimation_function,
)
from nautobot.core.rate_limiting.metrics import (
    record_rate_limiting_rest_complexity_cost,
    record_rate_limiting_rest_request_backend_exception,
    record_request_db_duration,
    record_request_total_duration,
)
from nautobot.core.rate_limiting.rest_calculator import (
    classify_rest_read_request_features,
    estimate_rest_read_request_cost,
    get_custom_rate_limiting_complexity_cost_estimation_function,
    READ_METHODS,
    WRITE_METHODS,
)
from nautobot.core.settings_funcs import (
    ldap_auth_enabled,
    remote_auth_enabled,
    sso_auth_enabled,
)
from nautobot.core.utils.cache import request_cache
from nautobot.core.views import server_error
from nautobot.extras.choices import ObjectChangeEventContextChoices
from nautobot.extras.context_managers import web_request_context

# structlog logger for the django_structlog-coupled exception path below (only reached when
# django_structlog is enabled, so structlog is guaranteed to be configured there).
logger = structlog.get_logger(__name__)
# Plain stdlib logger for general use. Unlike structlog's, this routes through Django's LOGGING
# whether or not the operator opted into structlog via setup_structlog_logging(); when structlog
# is configured, its ProcessorFormatter picks these records up via foreign_pre_chain.
stdlib_logger = logging.getLogger(__name__)

_GRAPHQL_PATHS = frozenset({"/graphql", "/api/graphql"})
_GRAPHQL_OPERATION_RE = re.compile(r"^\s*(query|mutation|subscription)\b", re.IGNORECASE)


class RemoteUserMiddleware(RemoteUserMiddleware_):
    """
    Custom implementation of Django's RemoteUserMiddleware which allows for a user-configurable HTTP header name.
    """

    force_logout_if_no_header = False

    @property
    def header(self):
        return settings.REMOTE_AUTH_HEADER

    def process_request(self, request):
        # Bypass middleware if remote authentication is not enabled
        if not remote_auth_enabled(auth_backends=settings.AUTHENTICATION_BACKENDS):
            return None

        return super().process_request(request)


class ExternalAuthMiddleware(MiddlewareMixin):
    """
    Custom implementation of Django's AuthenticationMiddleware used to set permissions for
    remotely-authenticated users.

    This must inherit from `MiddlewareMixin` to support Django middleware magic.
    """

    def process_request(self, request):
        # Bypass middleware if external authentication is not enabled
        # Session middleware handles attaching the user to the request
        backends_enabled = (
            remote_auth_enabled(auth_backends=settings.AUTHENTICATION_BACKENDS),
            sso_auth_enabled(auth_backends=settings.AUTHENTICATION_BACKENDS),
            ldap_auth_enabled(auth_backends=settings.AUTHENTICATION_BACKENDS),
        )
        if not any(backends_enabled) or not request.user.is_authenticated:
            return

        if settings.EXTERNAL_AUTH_DEFAULT_GROUPS:
            # Assign default groups to the user
            assign_groups_to_user(request.user, settings.EXTERNAL_AUTH_DEFAULT_GROUPS)

        if settings.EXTERNAL_AUTH_DEFAULT_PERMISSIONS:
            # Assign default object permissions to the user
            assign_permissions_to_user(request.user, settings.EXTERNAL_AUTH_DEFAULT_PERMISSIONS)


class HtmxLoginRedirectMiddleware:
    """
    Turn a login redirect into an `HX-Redirect` so that HTMX navigates the whole window to the login page.

    HTMX issues its requests through `XMLHttpRequest`, which follows a 302 transparently. Without this, HTMX sees a
    200 carrying the login page and swaps it into whatever `hx-target` was in play, dropping the login form into a
    modal body or a table region instead of replacing the page.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.headers.get("HX-Request") and self._redirects_to_login(response):
            login_url = response["Location"]
            return self._hx_redirect(request, login_url)
        return response

    def _hx_redirect(self, request, login_url):
        """Return a 204 telling HTMX to navigate the window to `login_url`."""
        hx_redirect = HttpResponse(status=204)
        hx_redirect["HX-Redirect"] = self._login_url_with_next(request, login_url)
        patch_vary_headers(hx_redirect, ["HX-Request"])
        return hx_redirect

    @staticmethod
    def _redirects_to_login(response):
        """Return whether `response` sends the client to the login page."""
        location = response.headers.get("Location")
        if not location or not 300 <= response.status_code < 400:
            return False
        login_path = urlsplit(resolve_url(settings.LOGIN_URL)).path
        return urlsplit(location).path == login_path

    @staticmethod
    def _login_url_with_next(request, login_url):
        """Return `login_url` with `next` pointing at the page the user was viewing rather than the HTMX endpoint."""
        browser_url = request.headers.get("HX-Current-URL")
        allowed_hosts = {request.get_host()}
        require_https = request.is_secure()
        if not (
            browser_url and url_has_allowed_host_and_scheme(browser_url, allowed_hosts, require_https=require_https)
        ):
            return login_url

        # `next` must be site-relative, so drop the scheme and host HTMX sent.
        browser_parts = urlsplit(browser_url)
        next_url = urlunsplit(("", "", browser_parts.path, browser_parts.query, ""))
        if not url_has_allowed_host_and_scheme(next_url, allowed_hosts, require_https=require_https):
            return login_url

        # Replace only `next`, so any query string already on `LOGIN_URL` survives.
        scheme, netloc, path, query, fragment = urlsplit(login_url)
        querystring = QueryDict(query, mutable=True)
        querystring[REDIRECT_FIELD_NAME] = next_url
        return urlunsplit((scheme, netloc, path, querystring.urlencode(safe="/"), fragment))


class RequestCacheMiddleware:
    """
    Wrap each request in a `request_cache()` scope.

    This provides a small in-process cache (see `nautobot.core.utils.cache.request_cache`) that certain
    frequently-repeated, rarely-changing model-metadata lookups (e.g. CustomField/Relationship/ComputedField
    definitions for a given model) use to avoid redundant Redis round-trips when the same lookup is performed many
    times while handling a single request - most notably when the REST API's `depth` query parameter causes the
    same small set of model metadata to be looked up once per serialized related object.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with request_cache():
            return self.get_response(request)


class ObjectChangeMiddleware:
    """
    This middleware performs three functions in response to an object being created, updated, or deleted:

        1. Create an ObjectChange to reflect the modification to the object in the changelog.
        2. Enqueue any relevant webhooks.
        3. Increment the metric counter for the event type.

    The post_save and post_delete signals are employed to catch object modifications, however changes are recorded a bit
    differently for each. Objects being saved are cached into thread-local storage for action *after* the response has
    completed. This ensures that serialization of the object is performed only after any related objects (e.g. tags)
    have been created. Conversely, deletions are acted upon immediately, so that the serialized representation of the
    object is recorded before it (and any related objects) are actually deleted from the database.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Determine the resolved path of the request that initiated the change
        try:
            change_context_detail = resolve(request.path).view_name
        except Resolver404:
            change_context_detail = ""

        # Bypass change logging for health check requests to prevent database connection exhaustion
        if change_context_detail == "health_check:health_check_home":
            response = self.get_response(request)
            return response

        # Process the request with change logging enabled
        with web_request_context(
            request.user,
            context_detail=change_context_detail,
            context=ObjectChangeEventContextChoices.CONTEXT_WEB,
            request=request,
        ):
            response = self.get_response(request)

        return response


class ExceptionHandlingMiddleware:
    """
    Intercept certain exceptions which are likely indicative of installation issues and provide helpful instructions
    to the user.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        # Don't catch exceptions when in debug mode
        if settings.DEBUG:
            return None

        # Ignore Http404s (defer to Django's built-in 404 handling)
        if isinstance(exception, Http404):
            return None

        # Handle exceptions that occur from REST API requests
        if is_api_request(request):
            # Replicate django_structlog middleware behaviour for this middleware.
            # Without this, stack traces for HTTP 500s from the API are lost.
            # This is because returning something from the `process_exception` handler of a middleware causes
            # the middlewares that are above this middleware not to be called [0].
            # Re-ordering of the middlewares such that the django_structlog middleware is _below_ this middleware
            # also has no effect, this is likely because that middleware does _not_ use `process_exception` but
            # rather a mechanism based off of calling the middleware directly through `__call__`, which is in this
            # case seems to never be called.
            # [0] https://docs.djangoproject.com/en/4.2/topics/http/middleware/#process-exception
            if "django_structlog.middlewares.RequestMiddleware" in settings.MIDDLEWARE:
                log_kwargs = {
                    "code": 500,
                    "request": RequestMiddleware.format_request(request),
                }
                bind_extra_request_failed_metadata.send(
                    sender=self.__class__,
                    request=request,
                    logger=logger,
                    exception=exception,
                    log_kwargs=log_kwargs,
                )
                logger.exception(
                    "request_failed",
                    **log_kwargs,
                )
                return rest_api_server_error(request)

            # The response doesn't include the exception's message, so log the exception with its traceback, as
            # Django does when it handles an exception itself. Logging the response here also prevents Django from
            # logging it a second time without the traceback.
            response = rest_api_server_error(request)
            log_response(
                "Internal Server Error: %s", request.path, response=response, request=request, exception=exception
            )
            return response

        # Determine the type of exception. If it's a common issue, return a custom error page with instructions.
        custom_template = None
        if isinstance(exception, ProgrammingError):
            custom_template = "exceptions/programming_error.html"
        elif isinstance(exception, ImportError):
            custom_template = "exceptions/import_error.html"
        elif isinstance(exception, PermissionError):
            custom_template = "exceptions/permission_error.html"

        # Return a custom error message, or fall back to Django's default 500 error handling
        if custom_template:
            return server_error(request, template_name=custom_template)

        return None


class UserDefinedTimeZoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            if tzname := request.user.get_config("timezone"):
                timezone.activate(ZoneInfo(tzname))
            else:
                timezone.deactivate()
        return self.get_response(request)


class GraphQLOpenTelemetryMiddleware:
    """
    Django middleware that creates an OpenTelemetry span and emits a structured INFO log
    for every request to the /graphql and /api/graphql endpoints.

    Opt-in: this is a no-op pass-through unless `OTEL_PYTHON_DJANGO_INSTRUMENT` is enabled,
    matching the rest of the OpenTelemetry feature (disabled by default). This prevents the
    GraphQL query/variables from being logged in deployments that never enabled OTel.

    Span attributes set:
    - `enduser.id`                          - authenticated username
    - `http.client_ip`                      - originating IP (X-Forwarded-For -> X-Real-IP -> REMOTE_ADDR)
    - `graphql.document`                    - full query / mutation / subscription text
    - `graphql.variables`                   - JSON-serialised variables (when present)
    - `graphql.operation.type`              - `query`, `mutation`, or `subscription`
    - `http.status_code`                    - HTTP response status code

    The INFO log additionally includes `duration_ms`.

    Must be placed after `ExternalAuthMiddleware` in MIDDLEWARE so that `request.user`
    is fully resolved (including remote-auth and SSO/LDAP users) before this runs.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.rstrip("/") not in _GRAPHQL_PATHS:
            return self.get_response(request)

        # Opt-in only: when OpenTelemetry is disabled (the default) this middleware is a pass-through.
        # Without this guard it would span and log every GraphQL request, leaking the query and variables
        # into INFO logs in deployments that never enabled OTel.
        if not settings.OTEL_PYTHON_DJANGO_INSTRUMENT:
            return self.get_response(request)

        client_ip = self._get_client_ip(request)
        query, variables = self._parse_graphql_body(request)
        operation_type = self._get_operation_type(query)

        tracer = trace.get_tracer("nautobot.graphql")
        span_name = f"graphql {operation_type}" if operation_type else "graphql"

        with tracer.start_as_current_span(span_name) as span:
            span.set_attribute("http.client_ip", client_ip)
            # `graphql.document` and `graphql.operation.type` are OpenTelemetry GraphQL
            # semantic-convention attributes; `graphql.variables` is Nautobot-specific but kept
            # under the same namespace. See https://opentelemetry.io/docs/specs/semconv/graphql/graphql-spans/
            if query:
                span.set_attribute("graphql.document", query)
            if variables:
                span.set_attribute("graphql.variables", json.dumps(variables))
            if operation_type:
                span.set_attribute("graphql.operation.type", operation_type)

            start = time.monotonic()
            response = self.get_response(request)
            duration_ms = round((time.monotonic() - start) * 1000, 2)

            # Resolve the user *after* get_response so token-authenticated API requests are
            # attributed correctly. For /api/graphql the DRF view resolves request.user lazily
            # during dispatch (after all Django middleware), so reading it before get_response
            # would report "anonymous" for a valid API token. By now dispatch has run.
            username = request.user.username if request.user.is_authenticated else "anonymous"
            span.set_attribute("enduser.id", username)
            span.set_attribute("http.status_code", response.status_code)

            # Use the stdlib logger so this is emitted through Django's LOGGING config
            # regardless of whether the operator opted into structlog. Structured fields go
            # via `extra` (surfaced by structlog's ProcessorFormatter when it is configured).
            stdlib_logger.info(
                "graphql.request",
                extra={
                    "username": username,
                    "client_ip": client_ip,
                    "query": query,
                    "variables": variables,
                    "duration_ms": duration_ms,
                    "http_status": response.status_code,
                },
            )

        return response

    @staticmethod
    def _get_client_ip(request):
        """Return the originating client IP, respecting reverse-proxy headers."""
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if xff:
            # X-Forwarded-For may be a comma-separated list; the leftmost IP is the client.
            return xff.split(",")[0].strip()
        return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")

    @staticmethod
    def _parse_graphql_body(request):
        """Return `(query_string, variables_dict)` extracted from the POST body."""
        if request.method != "POST":
            return None, None
        try:
            body = request.body
        except Exception:
            return None, None
        content_type = request.content_type or ""
        if "application/json" in content_type:
            try:
                payload = json.loads(body)
                return payload.get("query"), payload.get("variables")
            except (json.JSONDecodeError, ValueError):
                return None, None
        if "application/graphql" in content_type:
            try:
                return body.decode("utf-8"), None
            except UnicodeDecodeError:
                return None, None
        return None, None

    @staticmethod
    def _get_operation_type(query):
        """Return `query`, `mutation`, or `subscription` from the document, or `None`.

        GraphQL documents may begin with `#` line comments (comments run to end of line) and
        blank lines before the operation keyword. Strip those so a leading comment does not
        defeat detection; then match the operation keyword on the first meaningful line.
        """
        if not query:
            return None
        for line in query.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            match = _GRAPHQL_OPERATION_RE.match(stripped)
            return match.group(1).lower() if match else None
        return None


class BaseRequestPerformanceMeasurement(ABC):
    """An abstract class used to track a performance measurement for a request.

    Attributes:
        name                          - The name of the performance measurement
        duration_in_milliseconds      - The duration detected for this performance measurement
        description                   - The description of the performance measurement

    This follows a general contract established by
    https://www.w3.org/TR/server-timing/
    """

    duration_in_milliseconds = 0.0

    @property
    @abstractmethod
    def name(self):
        """The performance measurement name."""

    @property
    @abstractmethod
    def description(self):
        """A description of the performance measurement."""

    @abstractmethod
    def __enter__(self):
        pass

    @abstractmethod
    def __exit__(self, *exception_info):
        pass


class TotalDurationRequestPerformanceMeasurement(BaseRequestPerformanceMeasurement):
    """Wall-clock duration of the entire request."""

    @property
    def name(self):
        return "total"

    @property
    def description(self):
        return "Total request duration"

    def __enter__(self):
        self.start_time = time.perf_counter_ns()
        return self

    def __exit__(self, *exception_info):
        self.duration_in_milliseconds = (time.perf_counter_ns() - self.start_time) / 1_000_000
        return False


class DatabaseDurationRequestPerformanceMeasurement(BaseRequestPerformanceMeasurement):
    """Time spent executing database queries, measured via Django's `execute_wrapper` hook."""

    @property
    def name(self):
        return "db"

    @property
    def description(self):
        return f"{self.query_count} database queries"

    def __init__(self):
        self.query_count = 0

    def __enter__(self):
        # Create a stack for guaranteed cleanup management with respect to each database configuration
        self.exit_stack = ExitStack()
        for alias in connections:
            # connections[alias] is the Database Connection, configured in `settings.py` as `DATABASES = { ... }`
            # Example: connections[alias] == <DatabaseWrapper vendor='postgresql' alias='default'>
            # https://docs.djangoproject.com/en/stable/topics/db/instrumentation/#connection-execute-wrapper
            # Create a new context and wrap existing database queries for measurement
            self.exit_stack.enter_context(connections[alias].execute_wrapper(self))
        return self

    def __exit__(self, *exception_info):
        self.exit_stack.close()
        return False

    def __call__(self, execute, sql, params, many, context):
        self.start_time = time.perf_counter_ns()
        try:
            return execute(sql, params, many, context)
        finally:
            self.query_count += 1
            self.duration_in_milliseconds += (time.perf_counter_ns() - self.start_time) / 1_000_000


class RequestPerformanceMeasurementsMiddleware:
    """A middleware to generate opt-in performance measurement detection for each request

    The `Server-Timing` header property is added. Its value is a comma-delimited(,) list of
    performance measurements. Each performance measurement is a semi-colon(;) delimited set of
    attributes that adhere to the `BaseRequestPerformanceMeasurement` standards

    Example:
    < Server-Timing: total;dur=42.71;desc="Total request duration", db;dur=9.59;desc="5 database queries"

    Implementation is derived from W3C - https://www.w3.org/TR/server-timing/
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        enabled_performance_measurements = self.get_enabled_performance_measurements()
        if not enabled_performance_measurements:
            return self.get_response(request)

        user_token = request.META.get("HTTP_AUTHORIZATION", None)
        hashed_user_token = hash_user_identifier(user_token) if user_token else "Anonymous"

        # ----------------------------------------------------------------------
        # Wrap Request Logic With Performance Measurements
        # ----------------------------------------------------------------------
        with ExitStack() as exit_stack:
            for performance_measurement in enabled_performance_measurements:
                exit_stack.enter_context(performance_measurement)
            response = self.get_response(request)

        # ----------------------------------------------------------------------
        # Process Performance Measurements
        # ----------------------------------------------------------------------
        server_timing_header_name = "Server-Timing"
        server_timing_millisecond_precision = 2

        header_performance_measurements = []
        for enabled_performance_measurement in enabled_performance_measurements:
            rounded_duration_in_milliseconds = round(
                enabled_performance_measurement.duration_in_milliseconds, server_timing_millisecond_precision
            )
            enabled_performance_measurement_string = (
                f"{enabled_performance_measurement.name};dur={rounded_duration_in_milliseconds};"
                f'desc="{enabled_performance_measurement.description}"'
            )
            header_performance_measurements.append(enabled_performance_measurement_string)
            # Record This Performance Measurement In Prometheus
            if isinstance(enabled_performance_measurement, DatabaseDurationRequestPerformanceMeasurement):
                record_request_db_duration(hashed_user_token, enabled_performance_measurement.duration_in_milliseconds)
            elif isinstance(enabled_performance_measurement, TotalDurationRequestPerformanceMeasurement):
                record_request_total_duration(
                    hashed_user_token, enabled_performance_measurement.duration_in_milliseconds
                )

        # ----------------------------------------------------------------------
        # Add Performance Measurements To Response Header
        # ----------------------------------------------------------------------
        # We make sure to grab existing header performance measurements just in case they
        # were previously generated, and then add our new ones to the header
        existing_performance_measurements = response.headers.get(server_timing_header_name, "")
        if existing_performance_measurements:
            header_performance_measurements.insert(0, existing_performance_measurements)

        server_timing_header_string = ", ".join(header_performance_measurements)
        response.headers[server_timing_header_name] = server_timing_header_string

        return response

    def get_enabled_performance_measurements(self):
        """Retrieves all enabled performance measurements"""
        enabled_performance_measurements = []
        if settings.REQUEST_TOTAL_DURATION_HEADER_ENABLED:
            enabled_performance_measurements.append(TotalDurationRequestPerformanceMeasurement())
        if settings.REQUEST_DB_DURATION_HEADER_ENABLED:
            enabled_performance_measurements.append(DatabaseDurationRequestPerformanceMeasurement())
        return enabled_performance_measurements


def _is_rest_api_request(request):
    """Return True if the request is being made via the REST API, excluding the GraphQL endpoint under it."""
    graphql_api_path = reverse("graphql-api")
    return is_api_request(request) and not request.path_info.startswith(graphql_api_path)


def _is_graphql_api_request(request):
    graphql_api_path = reverse("graphql-api")
    return request.path_info.startswith(graphql_api_path)


class ComplexityCostRateLimitingMiddleware:
    """A middleware to instrument a complexity cost estimation in the response header for api requests

    Implementation is derived from IETF HTTP API RateLimit Headers
    https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-ratelimit-headers

    When complexity cost rate limiting is enabled this middleware adds headers to the response to
    indicate estimated cost of performing the request
    `RateLimit-Policy` - The budget specification.
    `RateLimit`        - The current budget state.
    `X-Nautobot-Cost` - The estimated cost of the request
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        is_graphql_complexity_cost_calculation_enabled = (
            settings.RATE_LIMITING_GRAPHQL_MODE == "report" or settings.RATE_LIMITING_GRAPHQL_MODE == "enforce"
        )
        is_complexity_cost_calculation_enabled = (
            settings.RATE_LIMITING_REST_MODE == "report" or settings.RATE_LIMITING_REST_MODE == "enforce"
        )

        if is_graphql_complexity_cost_calculation_enabled is False and is_complexity_cost_calculation_enabled is False:
            return self.get_response(request)

        if is_graphql_complexity_cost_calculation_enabled is True and _is_graphql_api_request(request) is True:
            return self.perform_graphql_api_complexity_cost_rate_limiting(request)

        if is_complexity_cost_calculation_enabled is True and _is_rest_api_request(request) is True:
            return self.perform_rest_api_complexity_cost_rate_limiting(request)

        return self.get_response(request)

    @staticmethod
    def estimate_custom_complexity_cost(
        custom_function,
        request,
        setting_name="RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION",
    ):
        """Call the custom cost function, and return a cost of 0 if it raises or returns an invalid cost."""
        try:
            cost = custom_function(request)
        except Exception:
            stdlib_logger.exception(
                "%s raised an exception; using a cost of 0",
                setting_name,
            )
            return 0

        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
            stdlib_logger.error(
                "%s must return a non-negative number, but it returned %r; using a cost of 0",
                setting_name,
                cost,
            )
            return 0

        return cost

    def perform_graphql_api_complexity_cost_rate_limiting(self, request):
        should_complexity_cost_calculation_be_enforced = settings.RATE_LIMITING_GRAPHQL_MODE == "enforce"

        custom_rate_limiting_complexity_cost_estimation_function = (
            get_custom_rate_limiting_graphql_complexity_cost_estimation_function()
        )

        if custom_rate_limiting_complexity_cost_estimation_function is not None:
            request_complexity_cost_estimate = self.estimate_custom_complexity_cost(
                custom_rate_limiting_complexity_cost_estimation_function,
                request,
                "RATE_LIMITING_GRAPHQL_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION",
            )
        else:
            graphql_request_features = classify_graphql_request_features(request)
            request_complexity_cost_estimate = estimate_graphql_request_cost(graphql_request_features)

        return self.charge_budget_and_build_response(
            request,
            request_complexity_cost_estimate,
            "graphql-complexity-cost",
            should_complexity_cost_calculation_be_enforced,
        )

    def perform_rest_api_complexity_cost_rate_limiting(self, request):
        should_complexity_cost_calculation_be_enforced = settings.RATE_LIMITING_REST_MODE == "enforce"

        # ----------------------------------------------------------------------
        #  Calculate Cost
        # ----------------------------------------------------------------------
        if request.method not in READ_METHODS and request.method not in WRITE_METHODS:
            return self.get_response(request)

        custom_rate_limiting_complexity_cost_estimation_function = (
            get_custom_rate_limiting_complexity_cost_estimation_function()
        )

        if custom_rate_limiting_complexity_cost_estimation_function is not None:
            request_complexity_cost_estimate = self.estimate_custom_complexity_cost(
                custom_rate_limiting_complexity_cost_estimation_function, request
            )
        elif request.method in READ_METHODS:
            read_request_features = classify_rest_read_request_features(request)
            request_complexity_cost_estimate = estimate_rest_read_request_cost(read_request_features)
        else:
            request_complexity_cost_estimate = settings.RATE_LIMITING_REST_WRITE_COST

        return self.charge_budget_and_build_response(
            request,
            request_complexity_cost_estimate,
            "rest-complexity-cost",
            should_complexity_cost_calculation_be_enforced,
        )

    def charge_budget_and_build_response(
        self,
        request,
        request_complexity_cost_estimate,
        budget_policy_name,
        should_complexity_cost_calculation_be_enforced,
    ):
        # ----------------------------------------------------------------------
        #  Extract Token
        # ----------------------------------------------------------------------
        user_token = request.META.get("HTTP_AUTHORIZATION", None)
        hashed_user_token = hash_user_identifier(user_token) if user_token else "Anonymous"

        # Redis `INCRBY` rejects a non-integer amount, and the cost settings and a custom function can produce floats
        request_complexity_cost_estimate = math.ceil(request_complexity_cost_estimate)

        # ----------------------------------------------------------------------
        #  Charge The Token's Budget
        # ----------------------------------------------------------------------
        rate_limit_budget = settings.RATE_LIMITING_REST_BUDGET
        rate_limiting_window_in_seconds = settings.RATE_LIMITING_REST_BUDGET_WINDOW_IN_SECONDS

        consumed_budget = 0
        remaining_window_time_in_seconds = rate_limiting_window_in_seconds

        if user_token is not None and should_complexity_cost_calculation_be_enforced is True:
            rate_limit_bucket_id = get_rate_limit_bucket_id(user_token)
            try:
                consumed_budget, remaining_window_time_in_seconds = charge_bucket(
                    rate_limit_bucket_id,
                    request_complexity_cost_estimate,
                    rate_limiting_window_in_seconds,
                )
            except Exception as budget_charge_exception:
                record_rate_limiting_rest_request_backend_exception(
                    hashed_user_token,
                    budget_charge_exception,
                )

        # ----------------------------------------------------------------------
        #  Generate Header Data
        # ----------------------------------------------------------------------
        remaining_budget = rate_limit_budget - consumed_budget
        advertised_remaining_budget = max(0, remaining_budget)
        advertised_remaining_window_time_in_seconds = max(0, remaining_window_time_in_seconds)

        rate_limit_policy_data = [
            f'"{budget_policy_name}"',  # Connects RateLimitPolicy to RateLimit headers, states which cost rule is being applied
            f"q={rate_limit_budget}",  # Total budget granted per window
            f"w={rate_limiting_window_in_seconds}",  # Duration that budget applies
        ]
        rate_limit_data = [
            f'"{budget_policy_name}"',  # Connects RateLimitPolicy to RateLimit headers, states which cost rule is being applied
            f"r={advertised_remaining_budget}",  # Remaining budget
            f"t={advertised_remaining_window_time_in_seconds}",  # Remaining window of time
        ]

        rate_limit_policy_string = ";".join(rate_limit_policy_data)
        rate_limit_string = ";".join(rate_limit_data)

        rate_limit_headers = {
            "RateLimit-Policy": rate_limit_policy_string,
            "RateLimit": rate_limit_string,
            "X-Nautobot-Cost": str(request_complexity_cost_estimate),
        }

        # --------------------
        #  If The Budget Is Fully Consumed, Deny The Request
        # --------------------
        # Bucket was already charged, but need to know if we had available budget before charge
        # So we subtract the cost of this request from the consumed budget to see where we were
        # at the beginning of this request
        consumed_budget_before_this_request = consumed_budget - request_complexity_cost_estimate
        is_budget_fully_consumed = consumed_budget_before_this_request >= rate_limit_budget

        if should_complexity_cost_calculation_be_enforced is True and is_budget_fully_consumed is True:
            response = JsonResponse(
                {"detail": "Request denied. This token's rate limit budget is fully consumed until the window resets."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            response.headers["Retry-After"] = str(advertised_remaining_window_time_in_seconds)
        else:
            response = self.get_response(request)

        record_rate_limiting_rest_complexity_cost(
            hashed_user_token,
            request_complexity_cost_estimate,
        )

        # ----------------------------------------------------------------------
        #  Add To Header
        # ----------------------------------------------------------------------
        for header_name, header_value in rate_limit_headers.items():
            response.headers[header_name] = header_value

        return response
