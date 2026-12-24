from collections import OrderedDict
import hashlib
import logging
import os
import platform
from uuid import uuid4

from django import __version__ as DJANGO_VERSION, forms
from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.db.models.fields.related import ForeignKey, ManyToManyField, RelatedField
from django.db.models.fields.reverse_related import ManyToManyRel, ManyToOneRel, OneToOneRel
from django.http.response import HttpResponseBadRequest, HttpResponseNotModified
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.utils.http import parse_etags
from django.views.decorators.gzip import gzip_page
from drf_spectacular.plumbing import get_relative_url, set_query_parameters
from drf_spectacular.renderers import OpenApiJsonRenderer
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from graphene_django.settings import graphene_settings
from graphene_django.views import GraphQLView, HttpError, instantiate_middleware
from graphql import execute, get_operation_ast, OperationType, parse, validate_schema
from graphql.execution import ExecutionResult
from graphql.execution.middleware import MiddlewareManager
from graphql.type.schema import GraphQLSchema
from graphql.validation import validate
import jinja2
import redis.exceptions
from rest_framework import routers, serializers as drf_serializers, status
from rest_framework.exceptions import APIException, ParseError, PermissionDenied
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.reverse import reverse
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet as ModelViewSet_, ReadOnlyModelViewSet as ReadOnlyModelViewSet_
import yaml

from nautobot.core.api import BulkOperationSerializer
from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.api.utils import get_serializer_for_model
from nautobot.core.celery import app as celery_app
from nautobot.core.constants import REST_API_MAX_DEPTH_DEFAULT
from nautobot.core.exceptions import FilterSetFieldNotFound
from nautobot.core.graphql.validation import get_validation_rules
from nautobot.core.models.fields import TagsField
from nautobot.core.utils.config import get_settings_or_config
from nautobot.core.utils.data import is_uuid, render_jinja2
from nautobot.core.utils.filtering import get_all_lookup_expr_for_field, get_filterset_parameter_form_field
from nautobot.core.utils.lookup import get_form_for_model
from nautobot.core.utils.querysets import maybe_prefetch_related, maybe_select_related
from nautobot.core.utils.requests import ensure_content_type_and_field_name_in_query_params
from nautobot.core.views.utils import get_csv_form_fields_from_serializer_class

from . import serializers

HTTP_ACTIONS = {
    "GET": "view",
    "OPTIONS": None,
    "HEAD": "view",
    "POST": "add",
    "PUT": "change",
    "PATCH": "change",
    "DELETE": "delete",
}


logger = logging.getLogger(__name__)


#
# Mixins
#


class NautobotAPIVersionMixin:
    """Add Nautobot-specific handling to the base APIView class."""

    def finalize_response(self, request, response, *args, **kwargs):
        """Returns the final response object."""
        response = super().finalize_response(request, response, *args, **kwargs)
        try:
            # Add the API version to the response, if available
            response["API-Version"] = request.version
        except AttributeError:
            pass
        return response


class BulkUpdateModelMixin:
    """
    Support bulk modification of objects using the list endpoint for a model. Accepts a PATCH action with a list of one
    or more JSON objects, each specifying the UUID of an object to be updated as well as the attributes to be set.
    For example:

    PATCH /api/dcim/locations/
    [
        {
            "id": "1f554d07-d099-437d-8d48-7d6e35ec8fa3",
            "name": "New name"
        },
        {
            "id": "1f554d07-d099-437d-8d48-7d6e65ec8fa3",
            "status": "planned"
        }
    ]
    """

    bulk_operation_serializer_class = BulkOperationSerializer

    def bulk_update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        serializer = self.bulk_operation_serializer_class(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        qs = self.get_queryset().filter(pk__in=[o["id"] for o in serializer.data])

        # Map update data by object ID
        update_data = {obj.pop("id"): obj for obj in request.data}

        data = self.perform_bulk_update(qs, update_data, partial=partial)

        # 2.0 TODO: this should be wrapped with a paginator so as to match the same format as the list endpoint,
        # i.e. `{"results": [{instance}, {instance}, ...]}` instead of bare list `[{instance}, {instance}, ...]`
        return Response(data, status=status.HTTP_200_OK)

    def perform_bulk_update(self, objects, update_data, partial):
        with transaction.atomic():
            data_list = []
            for obj in objects:
                data = update_data.get(str(obj.id))
                serializer = self.get_serializer(obj, data=data, partial=partial)
                serializer.is_valid(raise_exception=True)
                self.perform_update(serializer)
                data_list.append(serializer.data)

            return data_list

    def bulk_partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.bulk_update(request, *args, **kwargs)


class BulkDestroyModelMixin:
    """
    Support bulk deletion of objects using the list endpoint for a model. Accepts a DELETE action with a list of one
    or more JSON objects, each specifying the UUID of an object to be deleted. For example:

    DELETE /api/dcim/locations/
    [
        {"id": "3f01f169-49b9-42d5-a526-df9118635d62"},
        {"id": "c27d6c5b-7ea8-41e7-b9dd-c065efd5d9cd"}
    ]
    """

    bulk_operation_serializer_class = BulkOperationSerializer

    @extend_schema(
        request=BulkOperationSerializer(many=True),
    )
    def bulk_destroy(self, request, *args, **kwargs):
        serializer = self.bulk_operation_serializer_class(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        qs = self.get_queryset().filter(pk__in=[o["id"] for o in serializer.data])

        self.perform_bulk_destroy(qs)

        return Response(status=status.HTTP_204_NO_CONTENT)

    def perform_bulk_destroy(self, objects):
        with transaction.atomic():
            for obj in objects:
                self.perform_destroy(obj)


#
# Viewsets
#


class ModelViewSetMixin:
    logger = logging.getLogger(__name__ + ".ModelViewSet")

    # TODO: can't set lookup_value_regex globally; some models/viewsets (ContentType, Group) have integer rather than
    #       UUID PKs and also do NOT support composite-keys.
    #       The impact of NOT setting this is that per the OpenAPI schema, only UUIDs are permitted for most ViewSets;
    #       however, "secretly" due to our custom get_object() implementation below, you can actually also specify a
    #       composite_key value instead of a UUID. We're not currently documenting/using this feature, so OK for now
    # lookup_value_regex = r"[^/]+"

    def get_object(self):
        """Extend rest_framework.generics.GenericAPIView.get_object to allow "pk" lookups to use a composite-key."""
        queryset = self.filter_queryset(self.get_queryset())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field

        if lookup_url_kwarg not in self.kwargs:
            raise RuntimeError(
                f"Expected view {self.__class__.__name__} to be called with a URL keyword argument named "
                f'"{lookup_url_kwarg}". Fix your URL conf, or set the `.lookup_field` attribute on the view correctly.'
            )

        if lookup_url_kwarg == "pk" and hasattr(queryset.model, "composite_key"):
            # Support lookup by either PK (UUID) or composite_key
            lookup_value = self.kwargs["pk"]
            if is_uuid(lookup_value):
                obj = get_object_or_404(queryset, pk=lookup_value)
            else:
                obj = get_object_or_404(queryset, composite_key=lookup_value)
        else:
            # Default DRF lookup behavior, just in case a viewset has overridden `lookup_url_kwarg` for its own needs
            obj = get_object_or_404(queryset, **{self.lookup_field: self.kwargs[lookup_url_kwarg]})

        self.check_object_permissions(self.request, obj)

        return obj

    def get_serializer(self, *args, **kwargs):
        # If a list of objects has been provided, initialize the serializer with many=True
        if isinstance(kwargs.get("data", {}), list):
            kwargs["many"] = True

        return super().get_serializer(*args, **kwargs)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if "text/csv" in self.request.accepted_media_type:
            # CSV rendering should always use depth 0
            context["depth"] = 0
        elif self.request.method == "GET":
            # Only allow the depth to be greater than 0 in GET requests
            depth = 0
            try:
                depth = int(self.request.query_params.get("depth", 0))
            except ValueError:
                self.logger.warning("The depth parameter must be an integer")

            max_depth = get_settings_or_config("REST_API_MAX_DEPTH", fallback=REST_API_MAX_DEPTH_DEFAULT)
            max_depth = max(max_depth, 0)
            max_depth = min(max_depth, 10)  # DRF enforced upper limit

            if depth < 0 or depth > max_depth:
                raise ParseError(f"The depth parameter must be an integer between 0 and {max_depth}")

            context["depth"] = depth
        else:
            # Use depth=0 in all write type requests.
            context["depth"] = 0

        return context

    def get_queryset(self):
        """
        Attempt to optimize the queryset based on the fields present in the associated serializer.

        See similar logic in nautobot.core.tables.BaseTable.
        """
        queryset = super().get_queryset()
        model = queryset.model
        serializer = self.get_serializer()

        select_fields = []
        prefetch_fields = []

        for field_instance in serializer.fields.values():
            if field_instance.write_only:
                continue
            if field_instance.source == "*":
                continue
            if "." in field_instance.source:
                # DRF uses `field.nested_field` instead of `field__nested_field`
                # TODO: We don't currently attempt to optimize nested lookups.
                continue
            if isinstance(field_instance, (drf_serializers.ManyRelatedField, drf_serializers.ListSerializer)):
                # ListSerializer with depth > 0, ManyRelatedField with depth 0
                try:
                    model_field = model._meta.get_field(field_instance.source)
                except FieldDoesNotExist:
                    continue
                if isinstance(model_field, (ManyToManyField, ManyToManyRel, RelatedField, ManyToOneRel, TagsField)):
                    prefetch_fields.append(field_instance.source)
            elif isinstance(field_instance, (drf_serializers.RelatedField, drf_serializers.Serializer)):
                # Serializer with depth > 0, RelatedField with depth 0
                try:
                    model_field = model._meta.get_field(field_instance.source)
                except FieldDoesNotExist:
                    continue
                # A reverse one-to-one (e.g. Device.parent_bay) is single-valued like a ForeignKey, and select_related()
                # can join it the same way.
                if isinstance(model_field, (ForeignKey, OneToOneRel)):
                    select_fields.append(field_instance.source)
                    if isinstance(field_instance, drf_serializers.ModelSerializer):
                        # A nested serializer renders every field of the related object, once for each row. If one of
                        # those fields is a reverse one-to-one relation (e.g. Device.parent_bay), the related row has no
                        # column for it, so the select_related() on the foreign key does not fetch it. Add that relation
                        # to select_fields so that the list query joins it too.
                        select_fields.extend(
                            f"{field_instance.source}__{lookup}"
                            for lookup in self._reverse_one_to_one_lookups(field_instance, model_field.related_model)
                        )

        # Prefetch deeper relations needed for this object's natural key (e.g. for `natural_slug`) to avoid N+1 queries.
        try:
            natural_key_field_lookups = model.natural_key_field_lookups
        except AttributeError:
            natural_key_field_lookups = []
        natural_key_prefetch_fields = set()
        for lookup in natural_key_field_lookups:
            if "__" in lookup:
                prefix, _ = lookup.rsplit("__", 1)
                # Single-level FKs are already covered by select_fields above.
                if prefix not in select_fields:
                    natural_key_prefetch_fields.add(prefix)
        # Add to prefetch_fields rather than select_fields to prevent unnecessary query expansion.
        prefetch_fields.extend(sorted(natural_key_prefetch_fields))

        if select_fields:
            queryset = maybe_select_related(queryset, select_fields)

        if prefetch_fields:
            queryset = maybe_prefetch_related(queryset, prefetch_fields)

        return queryset

    @staticmethod
    def _reverse_one_to_one_lookups(serializer, model):
        """Return the sources of the fields in `serializer` that are reverse one-to-one relations on `model`."""
        lookups = []
        for field_instance in serializer.fields.values():
            if field_instance.write_only or field_instance.source == "*" or "." in field_instance.source:
                continue
            try:
                model_field = model._meta.get_field(field_instance.source)
            except FieldDoesNotExist:
                continue
            if isinstance(model_field, OneToOneRel):
                lookups.append(field_instance.source)
        return lookups

    def restrict_queryset(self, request, *args, **kwargs):
        """
        Restrict the view's queryset to allow only the permitted objects for the given request.

        Subclasses (such as nautobot.extras.api.views.JobModelViewSet) may wish to override this.

        Called by initial(), below.
        """
        # Restrict the view's QuerySet to allow only the permitted objects for the given user, if applicable
        if request.user.is_authenticated:
            http_action = HTTP_ACTIONS[request.method]
            if http_action:
                self.queryset = self.queryset.restrict(request.user, http_action)

    def initial(self, request, *args, **kwargs):
        """
        Runs anything that needs to occur prior to calling the method handler.

        Override of internal Django Rest Framework API.
        """
        super().initial(request, *args, **kwargs)

        # Django Rest Framework stores the raw API version string e.g. "1.2" as request.version.
        # For convenience we split it out into integer major/minor versions as well.
        major, minor = request.version.split(".")
        request.major_version = int(major)
        request.minor_version = int(minor)

        self.restrict_queryset(request, *args, **kwargs)

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except ProtectedError as e:
            protected_objects = list(e.protected_objects)
            msg = f"Unable to delete object. {len(protected_objects)} dependent objects were found: "
            msg += ", ".join([f"{obj} ({obj.pk})" for obj in protected_objects])
            self.logger.warning(msg)
            return self.finalize_response(request, Response({"detail": msg}, status=409), *args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):
        # In the case of certain errors, we might not even get to the point of setting request.accepted_media_type
        if hasattr(request, "accepted_media_type") and "text/csv" in request.accepted_media_type:
            filename = f"{settings.BRANDING_PREPENDED_FILENAME}{self.queryset.model.__name__.lower()}_data.csv"
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return super().finalize_response(request, response, *args, **kwargs)


class ModelViewSet(
    NautobotAPIVersionMixin,
    BulkUpdateModelMixin,
    BulkDestroyModelMixin,
    ModelViewSetMixin,
    ModelViewSet_,
):
    """
    Extend DRF's ModelViewSet to support bulk update and delete functions.
    """

    logger = logging.getLogger(__name__ + ".ModelViewSet")

    def _validate_objects(self, instance):
        """
        Check that the provided instance or list of instances are matched by the current queryset. This confirms that
        any newly created or modified objects abide by the attributes granted by any applicable ObjectPermissions.
        """
        if isinstance(instance, list):
            # Check that all instances are still included in the view's queryset
            conforming_count = self.queryset.filter(pk__in=[obj.pk for obj in instance]).count()
            if conforming_count != len(instance):
                raise ObjectDoesNotExist
        else:
            # Check that the instance is matched by the view's queryset
            self.queryset.get(pk=instance.pk)

    def perform_create(self, serializer):
        model = self.queryset.model
        self.logger.info(f"Creating new {model._meta.verbose_name}")

        # Enforce object-level permissions on save()
        try:
            with transaction.atomic():
                instance = serializer.save()
                self._validate_objects(instance)
        except ObjectDoesNotExist as err:
            raise PermissionDenied() from err

    def perform_update(self, serializer):
        model = self.queryset.model
        self.logger.info(f"Updating {model._meta.verbose_name} {serializer.instance} (PK: {serializer.instance.pk})")

        # Enforce object-level permissions on save()
        try:
            with transaction.atomic():
                instance = serializer.save()
                self._validate_objects(instance)
        except ObjectDoesNotExist as err:
            raise PermissionDenied() from err

    def perform_destroy(self, instance):
        model = self.queryset.model
        self.logger.info(f"Deleting {model._meta.verbose_name} {instance} (PK: {instance.pk})")

        return super().perform_destroy(instance)


class ReadOnlyModelViewSet(NautobotAPIVersionMixin, ModelViewSetMixin, ReadOnlyModelViewSet_):
    """
    Extend DRF's ReadOnlyModelViewSet to support queryset restriction.
    """


#
# Views
#


class AuthenticatedAPIRootView(NautobotAPIVersionMixin, routers.APIRootView):
    """
    Extends DRF's base APIRootView class to enforce user authentication.
    """

    permission_classes = [IsAuthenticated]

    name = None
    description = None


class APIRootView(AuthenticatedAPIRootView):
    """
    This is the root of the REST API.

    API endpoints are arranged by app and model name; e.g. `/api/dcim/locations/`.
    """

    name = "API Root"

    @extend_schema(exclude=True)
    def get(self, request, *args, format=None, **kwargs):  # pylint: disable=redefined-builtin
        return Response(
            OrderedDict(
                (
                    (
                        "apps",
                        reverse("apps-api:api-root", request=request, format=format),
                    ),
                    (
                        "circuits",
                        reverse("circuits-api:api-root", request=request, format=format),
                    ),
                    (
                        "cloud",
                        reverse("cloud-api:api-root", request=request, format=format),
                    ),
                    (
                        "data-validation",
                        reverse("data_validation-api:api-root", request=request, format=format),
                    ),
                    (
                        "dcim",
                        reverse("dcim-api:api-root", request=request, format=format),
                    ),
                    (
                        "extras",
                        reverse("extras-api:api-root", request=request, format=format),
                    ),
                    ("graphql", reverse("graphql-api", request=request, format=format)),
                    (
                        "ipam",
                        reverse("ipam-api:api-root", request=request, format=format),
                    ),
                    (
                        "load-balancers",
                        reverse("load_balancers-api:api-root", request=request, format=format),
                    ),
                    (
                        "plugins",
                        reverse("plugins-api:api-root", request=request, format=format),
                    ),
                    ("status", reverse("api-status", request=request, format=format)),
                    (
                        "tenancy",
                        reverse("tenancy-api:api-root", request=request, format=format),
                    ),
                    (
                        "users",
                        reverse("users-api:api-root", request=request, format=format),
                    ),
                    (
                        "virtualization",
                        reverse(
                            "virtualization-api:api-root",
                            request=request,
                            format=format,
                        ),
                    ),
                    (
                        "vpn",
                        reverse(
                            "vpn-api:api-root",
                            request=request,
                            format=format,
                        ),
                    ),
                    (
                        "wireless",
                        reverse(
                            "wireless-api:api-root",
                            request=request,
                            format=format,
                        ),
                    ),
                )
            )
        )


class StatusView(NautobotAPIVersionMixin, APIView):
    """
    A lightweight read-only endpoint for conveying the current operational status.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={
            200: {
                "type": "object",
                "properties": {
                    "django-version": {"type": "string"},
                    "installed-apps": {"type": "object"},
                    "nautobot-version": {"type": "string"},
                    "nautobot-apps": {"type": "object"},
                    "plugins": {"type": "object"},  # 3.0 TODO: remove this
                    "python-version": {"type": "string"},
                    "celery-workers-running": {"type": "integer"},
                },
            }
        }
    )
    def get(self, request):
        # Gather the version numbers from all installed Django apps
        installed_apps = {}
        for app_config in apps.get_app_configs():
            app = app_config.module
            version = getattr(app, "VERSION", getattr(app, "__version__", None))
            if version:
                if isinstance(version, tuple):
                    version = ".".join(str(n) for n in version)
                else:
                    version = str(version)
            installed_apps[app_config.name] = version
        installed_apps = dict(sorted(installed_apps.items()))

        # Gather installed Apps
        nautobot_apps = {}
        for app_name in settings.PLUGINS:
            app_name = app_name.rsplit(".", 1)[-1]
            app_config = apps.get_app_config(app_name)
            nautobot_apps[app_name] = getattr(app_config, "version", None)
        nautobot_apps = dict(sorted(nautobot_apps.items()))

        # Gather Celery workers
        try:
            workers = celery_app.control.inspect().active()  # list or None
        except redis.exceptions.ConnectionError:
            # Celery seems to be not smart enough to auto-retry on intermittent failures, so let's do it ourselves:
            try:
                workers = celery_app.control.inspect().active()  # list or None
            except redis.exceptions.ConnectionError as err:
                logger.error("Repeated ConnectionError from Celery/Redis: %s", err)
                workers = None

        worker_count = len(workers) if workers is not None else 0

        return Response(
            {
                "django-version": DJANGO_VERSION,
                "installed-apps": installed_apps,
                "nautobot-version": settings.VERSION,
                "nautobot-apps": nautobot_apps,
                "plugins": nautobot_apps,  # 3.0 TODO: remove this
                "python-version": platform.python_version(),
                "celery-workers-running": worker_count,
            }
        )


class APIVersioningGetSchemaURLMixin:
    """Mixin to override the way that Swagger/Redoc views request the schema JSON from the server."""

    def _get_schema_url(self, request):
        schema_url = self.url or get_relative_url(reverse(self.url_name, request=request))
        return set_query_parameters(
            url=schema_url,
            lan=request.GET.get("lang"),
            # Default in drf-spectacular here is `version=request.GET.get("version")`, which assumes that the
            # query parameter to both views is called "version".
            # 1. We should use `request.version` instead of `request.GET.get("version") as that also allows
            # for accept-header versioning in the initial request, not just query-parameter versioning
            # 2. We need to pass `api_version` rather than `version` as the query parameter since that's what
            # Nautobot API versioning expects.
            api_version=request.version,
        )


class NautobotSpectacularSwaggerView(APIVersioningGetSchemaURLMixin, SpectacularSwaggerView):
    """
    Extend SpectacularSwaggerView to support Nautobot's ?api_version=<version> query parameter and page styling.
    """

    class FakeOpenAPIRenderer(OpenApiJsonRenderer):
        """For backwards-compatibility with drf-yasg, allow `?format=openapi` as a way to request the schema JSON."""

        format = "openapi"

    renderer_classes = [*SpectacularSwaggerView.renderer_classes, FakeOpenAPIRenderer]

    template_name = "swagger_ui.html"

    @extend_schema(exclude=True)
    def get(self, request, *args, **kwargs):
        """Fix up the rendering of the Swagger UI to work with Nautobot's UI."""
        # For backward compatibility wtih drf-yasg, `/api/docs/?format=openapi` is a redirect to the JSON schema.
        if request.GET.get("format") == "openapi":
            return redirect("schema_json", permanent=True)

        # drf-spectacular uses "settings" in the rendering context as a way to inject custom JavaScript if desired,
        # which of course conflicts with Nautobot's use of "settings" as a representation of django.settings.
        # So we need to intercept it and fix it up.
        response = super().get(request, *args, **kwargs)
        response.data["swagger_settings"] = response.data["settings"]
        del response.data["settings"]

        # Add additional data so drf-spectacular will use the Token keyword in authorization header.
        response.data["schema_auth_names"] = ["tokenAuth"]

        return response


class NautobotSpectacularRedocView(APIVersioningGetSchemaURLMixin, SpectacularRedocView):
    """Extend SpectacularRedocView to support Nautobot's ?api_version=<version> query parameter."""

    template_name = "redoc_ui.html"


@method_decorator(gzip_page, name="dispatch")
class NautobotSpectacularAPIView(SpectacularAPIView):
    # This class has no docstring on purpose: drf-spectacular would publish it in the schema as the description
    # of this endpoint.

    def _get_schema_response(self, request):
        """
        Return the OpenAPI schema from the cache, with an ETag that is computed from the schema itself.

        Generating the schema takes seconds, so it is generated once and cached for every Nautobot process that
        uses the same cache. The ETag is the SHA-256 of the schema as it is rendered in the requested format, JSON
        or YAML. Every process therefore returns the same ETag for the same schema, and the ETag changes only when
        the schema changes. A request with `If-None-Match` gets `304 Not Modified` only if its ETag matches the
        schema that is cached at that moment.

        A separate schema is cached for each API version, Nautobot version, and value of `REST_API_MAX_DEPTH`.
        A cached schema is kept for seven days unless it is deleted earlier:

        - The OpenAPI invalidation signal deletes it when a custom field or a relationship changes.
        - `nautobot-server clear_cache` deletes it, and `post_upgrade` runs that command.

        Nothing else replaces a cached schema. After another setting changes or an App is installed, the old
        schema is served until the cache is cleared.
        """
        # version specified as parameter to the view always takes precedence. after
        # that we try to source version through the schema view's own versioning_class.
        version = self.api_version or request.version or self._get_version_parameter(request)

        # What is stored in the cache. Each entry is listed under the variable that holds its key:
        #
        # - `epoch_key` holds `epoch_id`: a random value that names the current epoch (see below for the
        #   epoch definition).
        # - `current_schema_id_key` holds `schema_id`: the id of the schema that is served now. Each
        #   generated schema gets a new random id, so it can be associated with its content digests (JSON|YAML).
        # - `schema_key` holds `schema`: the schema that has this id.
        # - `digest_key` holds `digest`: the SHA-256 of that schema as it is rendered in one format, JSON
        #   or YAML. The ETag is made from it.
        #
        # `key_prefix` is a join of the API and Nautobot versions, `REST_API_MAX_DEPTH`, and `epoch_id`, so a
        # change in any of them selects a different cached schema.
        #
        # The schema and its digests are stored once and never overwritten, so a digest always belongs to
        # the schema that has the same id.

        # What is `epoch`: a time period between invalidations, identified by a unique `epoch_id`, which is
        # part of every other cache key (a `key_prefix` component).
        # Generating a schema takes seconds. If the cached schemas are invalidated while a request is
        # generating one (e.g., due to a custom field/relationship change), the request's generated schema
        # becomes outdated and, if cached, would keep being served to clients. Attaching schemas to their
        # associated epochs solves this problem - an invalidation deletes every `openapi_schema_cache_*` key,
        # including the `epoch_key`. The first request after that creates a new `epoch_id`, which is used for
        # its schema cache entries. Requests that generated a schema during the invalidation complete with
        # storing it under the keys of the old epoch, which will not be used to serve new requests and will
        # auto-expire.
        #
        # Concurrency: no locking is needed, because:
        # - `cache.add` is atomic (`SET NX` in Redis). If several requests find no epoch at the same
        #   time, one of them starts it and the others use that one.
        # - The id of an ended epoch is never used again, because a request never writes back an id
        #   that it read earlier.
        # - Entries stored under an ended epoch are never read. They expire after seven days.
        epoch_key = "openapi_schema_cache_epoch"
        epoch_id = cache.get(epoch_key)
        if epoch_id is None:
            candidate = uuid4().hex
            if cache.add(epoch_key, candidate, timeout=settings.PERSISTENT_CACHE_TIMEOUT):
                epoch_id = candidate
            else:
                # Another request started the epoch first.
                epoch_id = cache.get(epoch_key)
                if epoch_id is None:
                    # The id of that epoch is not there: an invalidation ended the epoch before this
                    # request could read the id, or a Redis replica that answered does not have it yet.
                    # Generate the schema for this request only, without caching it and without an ETag.
                    return super()._get_schema_response(request)

        # Invalidate cache on a change in API version, a change in Nautobot version, or a change in REST_API_MAX_DEPTH
        max_depth = get_settings_or_config("REST_API_MAX_DEPTH", fallback=REST_API_MAX_DEPTH_DEFAULT)
        key_prefix = f"openapi_schema_cache_v2_{version}_{settings.VERSION}_{max_depth}_{epoch_id}"
        current_schema_id_key = f"{key_prefix}_current_schema_id"
        schema_id = cache.get(current_schema_id_key)
        renderer = request.accepted_renderer
        # `If-None-Match` is compared weakly: `W/"x"` and `"x"` are the same ETag.
        validators = {tag.removeprefix("W/") for tag in parse_etags(request.headers.get("If-None-Match", ""))}
        headers = {
            "Cache-Control": f"max-age={3 * 24 * 60 * 60}, public",
            "Vary": "Accept, Accept-Encoding",
        }

        schema = digest = None
        if schema_id is not None:
            schema_key = f"{key_prefix}_{schema_id}"
            digest_key = f"{schema_key}_{renderer.format}_digest"
            digest = cache.get(digest_key)
            if digest is not None:
                etag = f'"{digest}-{renderer.format}"'
                # This check is defensive. An invalidation changes the epoch, which already makes this digest
                # unreachable. Corner case it covers: schema entry being gone while its digest and the epoch
                # remain - the request then regenerates the schema vs getting the 304 answer.
                # `has_key` checks that without fetching the schema from Redis, so, it's cheap.
                if (etag in validators or "*" in validators) and cache.has_key(schema_key):
                    return HttpResponseNotModified(headers={**headers, "ETag": f"W/{etag}"})
            schema = cache.get(schema_key)

        cache_values = {}
        if schema is None:
            generator = self.generator_class(urlconf=self.urlconf, api_version=version, patterns=self.patterns)
            schema = generator.get_schema(request=request, public=self.serve_public)
            schema_id = uuid4().hex
            schema_key = f"{key_prefix}_{schema_id}"
            digest_key = f"{schema_key}_{renderer.format}_digest"
            cache_values = {current_schema_id_key: schema_id, schema_key: schema}
            digest = None

        if digest is None:
            # The ETag is the SHA-256 of the schema as this renderer writes it with its default settings.
            # JSON and YAML each get their own digest, because two schemas can be equal in one format
            # and differ in the other. The ETag is weak (`W/`) because the response body is not always
            # these exact bytes: a client can ask for indented JSON, and the response can be compressed.
            digest = hashlib.sha256(renderer.render(schema)).hexdigest()
            cache_values[digest_key] = digest
            cache.set_many(cache_values, timeout=60 * 60 * 24 * 7)

        etag = f'"{digest}-{renderer.format}"'
        headers["ETag"] = f"W/{etag}"
        if etag in validators or "*" in validators:
            return HttpResponseNotModified(headers=headers)

        headers["Content-Disposition"] = f'inline; filename="{self._get_filename(request, version)}"'
        return Response(data=schema, headers=headers)


#
# GraphQL
#


class GraphQLDRFAPIView(NautobotAPIVersionMixin, APIView):
    """
    API View for GraphQL to integrate properly with DRF authentication mechanism.
    """

    # The code is a stripped down version of graphene-django default View
    # https://github.com/graphql-python/graphene-django/blob/main/graphene_django/views.py#L57

    permission_classes = [IsAuthenticated]
    execution_context_class = None
    middleware = None
    root_value = None
    validation_rules = None

    def __init__(
        self,
        schema=None,
        execution_context_class=None,
        middleware=None,
        root_value=None,
        validation_rules=None,
        **kwargs,
    ):
        self.schema = schema
        self.execution_context_class = execution_context_class
        self.middleware = middleware
        self.root_value = root_value
        # A view instance serves one request, so the configured query limits are read fresh for each request.
        self.validation_rules = validation_rules if validation_rules is not None else get_validation_rules()
        super().__init__(**kwargs)

    def get_root_value(self, request):
        return self.root_value

    def get_middleware(self, request):
        return self.middleware

    def get_context(self, request):
        return request

    @extend_schema(
        request=serializers.GraphQLAPISerializer,
        description="Query the database using a GraphQL query",
        responses={
            200: {"type": "object", "properties": {"data": {"type": "object"}}},
            400: {
                "type": "object",
                "properties": {"errors": {"type": "array", "items": {"type": "object"}}},
            },
        },
    )
    def post(self, request, *args, **kwargs):
        try:
            data = self.parse_body(request)
            result, status_code = self.get_response(request, data)

            return Response(
                result,
                status=status_code,
            )

        except HttpError as e:
            return Response(
                {"errors": [GraphQLView.format_error(e)]},
                status=status.HTTP_400_BAD_REQUEST,
            )

    def init_graphql(self):
        if not self.schema:
            self.schema = graphene_settings.SCHEMA

        if self.middleware is None:
            self.middleware = graphene_settings.MIDDLEWARE

        if self.middleware is not None and not isinstance(self.middleware, MiddlewareManager):
            self.middleware = list(instantiate_middleware(self.middleware))

        if not isinstance(self.schema.graphql_schema, GraphQLSchema):
            raise ValueError("A Schema is required to be provided to GraphQLAPIView.")

    def get_response(self, request, data):
        """Extract the information from the request, execute the GraphQL query and form the response.

        Args:
            request (HttpRequest): Request Object from Django
            data (dict): Parsed content of the body of the request.

        Returns:
            response (dict), status_code (int): Payload of the response to send and the status code.
        """
        query, variables, operation_name, _id = GraphQLView.get_graphql_params(request, data)

        execution_result = self.execute_graphql_request(request, data, query, variables, operation_name)

        status_code = 200
        if execution_result:
            response = {}

            if execution_result.errors:
                response["errors"] = [GraphQLView.format_error(e) for e in execution_result.errors]

            if execution_result.errors and any(not getattr(e, "path", None) for e in execution_result.errors):
                status_code = 400
            else:
                response["data"] = execution_result.data

            result = response
        else:
            result = None

        return result, status_code

    def parse_body(self, request):
        """Analyze the request and based on the content type,
        extract the query from the body as a string or as a JSON payload.

        Args:
            request (HttpRequest): Request object from Django

        Returns:
            (dict): GraphQL query
        """
        content_type = GraphQLView.get_content_type(request)

        if content_type == "application/graphql":
            return {"query": request.body.decode()}

        elif content_type == "application/json":
            try:
                return request.data
            except ParseError as err:
                raise HttpError(HttpResponseBadRequest("Request body contained Invalid JSON.")) from err

        return {}

    def execute_graphql_request(self, request, data, query, variables, operation_name):
        """Execute a GraphQL request and return the result

        Args:
            request (HttpRequest): Request object from Django
            data (dict): Parsed content of the body of the request.
            query (dict): GraphQL query
            variables (dict): Optional variables for the GraphQL query
            operation_name (str): GraphQL operation name: query, mutations etc..

        Returns:
            (ExecutionResult): Execution result object from GraphQL with response or error message.
        """

        self.init_graphql()
        if not query:
            raise HttpError(HttpResponseBadRequest("Must provide query string."))

        schema = self.schema.graphql_schema

        schema_validation_errors = validate_schema(schema)
        if schema_validation_errors:
            return ExecutionResult(data=None, errors=schema_validation_errors)

        try:
            document = parse(query)
        except Exception as e:
            return ExecutionResult(errors=[e])

        operation_ast = get_operation_ast(document, operation_name)

        if operation_ast is not None and operation_ast.operation != OperationType.QUERY:
            raise HttpError(
                HttpResponseBadRequest(
                    f"'{operation_ast.operation}' is not a supported operation, Only query are supported."
                )
            )

        validation_errors = validate(schema, document, self.validation_rules, graphene_settings.MAX_VALIDATION_ERRORS)
        if validation_errors:
            return ExecutionResult(data=None, errors=validation_errors)

        try:
            execute_options = {
                "root_value": self.get_root_value(request),
                "context_value": self.get_context(request),
                "variable_values": variables,
                "operation_name": operation_name,
                "middleware": self.get_middleware(request),
            }
            if self.execution_context_class:
                execute_options["execution_context_class"] = self.execution_context_class

            return execute(schema=schema, document=document, **execute_options)
        except Exception as e:
            return ExecutionResult(errors=[e])


#
# UI Views
#


class CSVImportFieldsForContentTypeAPIView(NautobotAPIVersionMixin, APIView):
    """Get information about CSV import fields for a given ContentType."""

    permission_classes = [IsAuthenticated]

    @extend_schema(exclude=True)
    def get(self, request):
        content_type_id = request.GET.get("content-type-id")
        try:
            content_type = ContentType.objects.get(pk=content_type_id)
        except ContentType.DoesNotExist:
            return Response({"detail": "Invalid content-type-id."}, status=404)
        model = content_type.model_class()
        if model is None:
            return Response(
                {
                    "detail": (
                        f"Model not found for {content_type.app_label}.{content_type.model}. Perhaps an app is missing?"
                    ),
                },
                status=404,
            )
        try:
            serializer_class = get_serializer_for_model(model)
        except SerializerNotFound:
            return Response(
                {"detail": f"Serializer not found for {content_type.app_label}.{content_type.model}."},
                status=404,
            )
        fields = get_csv_form_fields_from_serializer_class(serializer_class)
        fields.sort(key=lambda field: (not field["required"], field["name"]))
        return Response({"fields": fields})


#
# Lookup Expr
#


class GetFilterSetFieldLookupExpressionChoicesAPIView(NautobotAPIVersionMixin, APIView):
    """API View that gets all lookup expression choices for a FilterSet field."""

    permission_classes = [IsAuthenticated]

    @extend_schema(exclude=True)
    def get(self, request):
        try:
            field_name, model = ensure_content_type_and_field_name_in_query_params(request.GET)
            data = get_all_lookup_expr_for_field(model, field_name)
        except FilterSetFieldNotFound:
            return Response("field_name not found", status=404)
        except ValidationError as err:
            return Response(err.args[0], status=err.code)

        # Needs to be returned in this format because this endpoint is used by
        # DynamicModelChoiceField which requires the response of an api in this exact format
        return Response(
            {
                "count": len(data),
                "next": None,
                "previous": None,
                "results": data,
            }
        )


class GetFilterSetFieldDOMElementAPIView(NautobotAPIVersionMixin, APIView):
    """API View that gets the DOM element representation of a FilterSet field."""

    permission_classes = [IsAuthenticated]

    @extend_schema(exclude=True)
    def get(self, request):
        try:
            field_name, model = ensure_content_type_and_field_name_in_query_params(request.GET)
        except ValidationError as err:
            return Response(err.args[0], status=err.code)
        try:
            form_field = get_filterset_parameter_form_field(model, field_name)
        except FilterSetFieldNotFound:
            return Response("field_name not found", 404)

        try:
            model_form = get_form_for_model(model)
            model_form_instance = model_form(auto_id="id_for_%s")
        except Exception as err:
            # Cant determine the exceptions to handle because any exception could be raised,
            # e.g InterfaceForm would raise a ObjectDoesNotExist Error since no device was provided
            # While other forms might raise other errors, also if model_form is None a TypeError would be raised.
            logger.debug(f"Handled expected exception when generating filter field: {err}")

            # Create a temporary form and get a BoundField for the specified field
            # This is necessary to generate the HTML representation using as_widget()
            TempForm = type("TempForm", (forms.Form,), {field_name: form_field})
            model_form_instance = TempForm(auto_id="id_for_%s")

        bound_field = form_field.get_bound_field(model_form_instance, field_name)
        if request.META.get("HTTP_ACCEPT") == "application/json":
            data = {
                "field_type": form_field.__class__.__name__,
                "attrs": bound_field.field.widget.attrs,
                # `is_required` is redundant here as it's not used in filterset;
                # Just leaving it here because this would help when building create/edit form for new UI,
                # This logic(as_json representation) should be extracted into a helper function at that time
                "is_required": bound_field.field.widget.is_required,
            }
            if hasattr(bound_field.field.widget, "choices"):
                data["choices"] = list(bound_field.field.widget.choices)
        else:
            data = bound_field.as_widget()
        return Response(data)


class SettingsJSONSchemaView(NautobotAPIVersionMixin, APIView):
    """View that exposes the JSON Schema of the settings.yaml file in the REST API"""

    permission_classes = [IsAuthenticated]

    @extend_schema(exclude=True)
    def get(self, request):
        file_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/settings.yaml"
        with open(file_path, "r") as yamlfile:
            schema_data = yaml.safe_load(yamlfile)
        return Response(schema_data)


class RenderJinjaError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Failed to render Jinja template."
    default_code = "render_jinja_error"


class RenderJinjaView(NautobotAPIVersionMixin, GenericAPIView):
    """
    View to render a Jinja template.
    """

    name = "Render Jinja2 Template"
    permission_classes = [IsAuthenticated]
    serializer_class = serializers.RenderJinjaSerializer

    def post(self, request, *args, **kwargs):
        data = serializers.RenderJinjaSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        template_code = data.validated_data["template_code"]
        context = data.validated_data["context"]
        try:
            rendered_template = render_jinja2(template_code, context)
        except jinja2.TemplateError as exc:
            # Syntax errors, undefined variables and sandbox violations describe the user's own template.
            if exc.message:
                raise RenderJinjaError(f"Failed to render Jinja template: {exc.message}") from exc
            raise RenderJinjaError() from exc
        except Exception as exc:
            # Anything else was raised by a filter or other code that the template called into.
            logger.debug("Failed to render Jinja template", exc_info=True)
            raise RenderJinjaError() from exc
        return Response(
            {
                "rendered_template": rendered_template,
                "rendered_template_lines": rendered_template.split("\n"),
                "template_code": template_code,
                "context": context,
            }
        )
