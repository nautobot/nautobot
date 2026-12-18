import csv
from io import StringIO
import json
from typing import Optional, Sequence, Union

from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import connections, DEFAULT_DB_ALIAS
from django.db.models import ForeignKey, ManyToManyField, QuerySet
from django.http import QueryDict
from django.test import override_settings, tag
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.text import slugify
from rest_framework import serializers, status
from rest_framework.relations import ManyRelatedField
from rest_framework.test import APITransactionTestCase as _APITransactionTestCase

from nautobot.core import constants
from nautobot.core.api.import_export import build_document_records, build_import_document
from nautobot.core.api.parsers import NautobotJSONImportParser
from nautobot.core.api.utils import get_serializer_for_model
from nautobot.core.jobs.import_utils import import_serializer_context
from nautobot.core.models import fields as core_fields
from nautobot.core.models.tree_queries import TreeModel
from nautobot.core.testing import mixins, utils, views
from nautobot.core.utils import lookup
from nautobot.core.utils.data import is_uuid
from nautobot.extras import choices as extras_choices, models as extras_models, registry, utils as extras_utils
from nautobot.users import models as users_models

__all__ = (
    "APITestCase",
    "APIViewTestCases",
)


#
# REST API Tests
#


@tag("api")
class APITestCase(views.ModelTestCase):
    """
    Base test case for API requests.

    api_version: Specific API version to test. Leave unset to test the default behavior. Override with set_api_version()
    """

    api_version = None

    def setUp(self):
        """
        Create a token for API calls.
        """
        super().setUp()
        self.client.logout()
        self.token = users_models.Token.objects.create(user=self.user)
        self.header = {"HTTP_AUTHORIZATION": f"Token {self.token.key}"}
        if self.api_version:
            self.set_api_version(self.api_version)

    def set_api_version(self, api_version):
        """Set or unset a specific API version for requests in this test case."""
        if api_version is None:
            self.header["HTTP_ACCEPT"] = "application/json"
        else:
            self.header["HTTP_ACCEPT"] = f"application/json; version={api_version}"

    def _get_detail_url(self, instance):
        viewname = lookup.get_route_for_model(instance, "detail", api=True)
        return reverse(viewname, kwargs={"pk": instance.pk})

    def _get_list_url(self):
        viewname = lookup.get_route_for_model(self.model, "list", api=True)
        return reverse(viewname)

    VERBOTEN_STRINGS = (
        "password",
        # https://docs.djangoproject.com/en/3.2/topics/auth/passwords/#included-hashers
        "argon2",
        "bcrypt",
        "crypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )

    def assert_no_verboten_content(self, response):
        """
        Check an API response for content that should not be exposed in the API.

        If a specific API has a false failure here (maybe it has security-related strings as model flags or something?),
        its test case should overload self.VERBOTEN_STRINGS appropriately.
        """
        response_raw_content = response.content.decode(response.charset)
        for verboten in self.VERBOTEN_STRINGS:
            self.assertNotIn(verboten, response_raw_content)

    def get_m2m_fields(self):
        """Get serializer field names that are many-to-many or one-to-many and thus affected by ?exclude_m2m=true."""
        serializer_class = get_serializer_for_model(self.model)
        m2m_fields = []
        for field_name, field_instance in serializer_class().fields.items():
            if isinstance(field_instance, (serializers.ManyRelatedField, serializers.ListSerializer)):
                m2m_fields.append(field_name)
        return m2m_fields

    def get_default_m2m_fields(self):
        """M2M-like fields included in responses when `?exclude_m2m` is not set.

        Combines the global `DEFAULT_M2M_FIELDS` with the per-serializer `Meta.default_m2m_fields` extension.
        """
        serializer_class = get_serializer_for_model(self.model)
        result = set(constants.DEFAULT_M2M_FIELDS)
        result.update(getattr(serializer_class.Meta, "default_m2m_fields", ()))
        return result

    def get_depth_fields(self):
        """Get a list of model fields that could be tested with the ?depth query parameter"""
        depth_fields = []
        for field in self.model._meta.get_fields():
            if not field.name.startswith("_"):
                if isinstance(field, (ForeignKey, GenericForeignKey, ManyToManyField, core_fields.TagsField)) and (
                    # we represent content-types as "app_label.modelname" rather than as FKs
                    field.related_model not in [ContentType, Group]
                    # user is a model field on Token but not a field on TokenSerializer
                    and not (field.name == "user" and self.model == users_models.Token)
                ):
                    depth_fields.append(field.name)
        serializer_class = get_serializer_for_model(self.model)
        serializer = serializer_class()
        depth_fields = [field_name for field_name in depth_fields if field_name in serializer.fields]
        return depth_fields

    def get_change_logged_m2m_side_objects(self, instance):
        """If self.model is an explicit M2M through model, return the non-null, change-logged objects it associates."""
        side_field_names = extras_utils.get_change_logged_m2m_side_field_names(self.model)
        side_objects = []
        for field_name in side_field_names:
            side_object = getattr(instance, field_name, None)
            if side_object is not None and hasattr(side_object, "to_objectchange"):
                side_objects.append(side_object)
        return side_objects

    def assert_m2m_side_objects_change_logged(self, side_objects):
        """Assert that an ACTION_UPDATE ObjectChange exists for each of the given M2M through-model side objects."""
        for side_object in side_objects:
            objectchanges = lookup.get_changes_for_model(side_object).filter(
                action=extras_choices.ObjectChangeActionChoices.ACTION_UPDATE
            )
            self.assertTrue(
                objectchanges.exists(),
                f"No update ObjectChange was recorded for {side_object._meta.label} {side_object} "
                f"as a side of a {self.model._meta.label} change",
            )

    @staticmethod
    def add_query_params_to_url(url: str, query_dict: dict) -> str:
        query = QueryDict(mutable=True)
        query.update(query_dict)
        return f"{url}?{query.urlencode()}"


@tag("unit")
class APIViewTestCases:
    class GetObjectViewTestCase(APITestCase):
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_object_anonymous(self):
            """
            GET a single object as an unauthenticated user.
            """
            url = self._get_detail_url(self._get_queryset().first())
            if (
                self.model._meta.app_label,
                self.model._meta.model_name,
            ) in settings.EXEMPT_EXCLUDE_MODELS:
                # Models listed in EXEMPT_EXCLUDE_MODELS should not be accessible to anonymous users
                with utils.disable_warnings("django.request"):
                    self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_403_FORBIDDEN)
            else:
                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_without_permission(self):
            """
            GET a single object as an authenticated user without the required permission.
            """
            url = self._get_detail_url(self._get_queryset().first())

            # Try GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_403_FORBIDDEN)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object(self):
            """
            GET a single object as an authenticated user with permission to view the object.
            """
            self.assertGreaterEqual(
                self._get_queryset().count(),
                2,
                f"Test requires the creation of at least two {self.model} instances",
            )
            instance1, instance2 = self._get_queryset()[:2]

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": instance1.pk},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET to non-permitted object
            url = self._get_detail_url(instance2)
            self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_404_NOT_FOUND)

            # Try GET to permitted object
            url = self._get_detail_url(instance1)
            response = self.client.get(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            # Fields that should be present in *ALL* model serializers:
            self.assertIn("id", response.data)
            self.assertEqual(str(response.data["id"]), str(instance1.pk))  # coerce to str to handle both int and uuid
            self.assertIn("url", response.data)
            self.assertIn("display", response.data)
            self.assertIn("natural_slug", response.data)
            self.assertIsInstance(response.data["display"], str)
            # Fields that should be present in appropriate model serializers:
            if issubclass(self.model, extras_models.ChangeLoggedModel):
                self.assertIn("created", response.data)
                self.assertIn("last_updated", response.data)
            if hasattr(self.model, "notes") and isinstance(instance1.notes, QuerySet):
                self.assertIn("notes_url", response.data)
                self.assertIn(f"{url}notes/", str(response.data["notes_url"]))
                self.assertIn(instance1.get_notes_url(api=True), str(response.data["notes_url"]))
            # Fields that should be absent by default (opt-in fields):
            self.assertNotIn("computed_fields", response.data)
            self.assertNotIn("relationships", response.data)
            # Content that should never be present:
            self.assert_no_verboten_content(response)

            # If opt-in fields are supported on this model, make sure they can be opted into

            custom_fields_registry = registry.registry["model_features"]["custom_fields"]
            # computed fields and custom fields use the same registry
            cf_supported = self.model._meta.model_name in custom_fields_registry.get(self.model._meta.app_label, {})
            if cf_supported:  # custom_fields is not an opt-in field, it should always be present if supported
                self.assertIn("custom_fields", response.data)
                self.assertIsInstance(response.data["custom_fields"], dict)

            relationships_registry = registry.registry["model_features"]["relationships"]
            rel_supported = self.model._meta.model_name in relationships_registry.get(self.model._meta.app_label, {})
            if cf_supported or rel_supported:
                query_params = []
                if cf_supported:
                    query_params.append("include=computed_fields")
                if rel_supported:
                    query_params.append("include=relationships")
                query_string = "&".join(query_params)
                url = f"{url}?{query_string}"

                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertIsInstance(response.data, dict)
                if cf_supported:
                    self.assertIn("computed_fields", response.data)
                    self.assertIsInstance(response.data["computed_fields"], dict)
                else:
                    self.assertNotIn("computed_fields", response.data)
                if rel_supported:
                    self.assertIn("relationships", response.data)
                    self.assertIsInstance(response.data["relationships"], dict)
                else:
                    self.assertNotIn("relationships", response.data)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_depth_1_constrained_permission(self):
            """
            GET a single object at "?depth=1" as a user permitted to view only the primary object.

            Related objects that the user is NOT permitted to view must be downgraded to their brief
            {id, object_type, url, display} representation, rather than exposing full detail or being
            hidden/reported as null. The `display` value is included (unlike a depth-0 leaf brief) because
            these objects would otherwise have been fully serialized due to `?depth`.
            """
            depth_fields = self.get_depth_fields()
            if not depth_fields:
                self.skipTest("No depth fields to test")

            instance = self._get_queryset().first()
            # Grant unconstrained view permission on the primary model ONLY; no permission on related models.
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            root_object_type = self.model._meta.label_lower

            response = self.client.get(f"{self._get_detail_url(instance)}?depth=1", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

            for field in depth_fields:
                value = response.data.get(field)
                entries = value if isinstance(value, list) else [value]
                for entry in entries:
                    if entry is None:
                        continue
                    self.assertIsInstance(entry, dict)
                    # The user CAN view objects of the primary model (unconstrained), so same-model
                    # related objects may legitimately be rendered in full.
                    if entry.get("object_type") == root_object_type:
                        continue
                    # A top-level related object at depth=1 would be fully serialized, so when the user
                    # cannot view it, it must be downgraded to the brief form plus `display` - not full,
                    # and not null.
                    self.assertEqual(
                        set(entry.keys()),
                        {"id", "object_type", "url", "display"},
                        f"Related '{field}' object was not downgraded to brief+display form: {entry}",
                    )
            self.assert_no_verboten_content(response)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_options_object(self):
            """
            Make an OPTIONS request for a single object.
            """
            url = self._get_detail_url(self._get_queryset().first())
            response = self.client.options(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

    class ListObjectsViewTestCase(APITestCase):
        choices_fields = None
        filterset = None

        def get_filterset(self):
            return self.filterset or lookup.get_filterset_for_model(self.model)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_list_objects_anonymous(self):
            """
            GET a list of objects as an unauthenticated user.
            """
            url = self._get_list_url()
            if (
                self.model._meta.app_label,
                self.model._meta.model_name,
            ) in settings.EXEMPT_EXCLUDE_MODELS:
                # Models listed in EXEMPT_EXCLUDE_MODELS should not be accessible to anonymous users
                with utils.disable_warnings("django.request"):
                    self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_403_FORBIDDEN)
            else:
                # TODO(Glenn): if we're passing **self.header, we are *by definition* **NOT** anonymous!!
                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertIsInstance(response.data, dict)
                self.assertIn("results", response.data)
                self.assertEqual(len(response.data["results"]), self._get_queryset().count())

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_depth_0(self):
            """
            GET a list of objects using the "?depth=0" parameter.
            """
            depth_fields = self.get_depth_fields()
            m2m_fields = self.get_m2m_fields()
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            list_url = f"{self._get_list_url()}?depth=0"
            # With exclude_m2m query parameter set to False
            with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as cqc:
                response = self.client.get(list_url + "&exclude_m2m=false", **self.header)
            base_num_queries = len(cqc)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), self._get_queryset().count())
            self.assert_no_verboten_content(response)

            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertIn(field, response_data)
                    self.assertIsInstance(response_data[field], list)
                for field in depth_fields:
                    self.assertIn(field, response_data)
                    if isinstance(response_data[field], list):
                        for entry in response_data[field]:
                            self.assertIsInstance(entry, dict)
                            if entry["object_type"] in ["auth.group"]:
                                self.assertIsInstance(entry["id"], int)
                            else:
                                self.assertTrue(is_uuid(entry["id"]))
                            self.assertEqual(len(entry.keys()), 3)  # just id/object_type/url
                    else:
                        if response_data[field] is not None:
                            self.assertIsInstance(response_data[field], dict)
                            self.assertEqual(len(response_data[field].keys()), 3)  # just id/object_type/url
                            url = response_data[field]["url"]
                            pk = response_data[field]["id"]
                            object_type = response_data[field]["object_type"]
                            # The response should be a brief API object, containing an ID, object_type, and a
                            # URL ending in the UUID of the relevant object:
                            # http://nautobot.example.com/api/circuits/providers/<uuid>/
                            #                                                    ^^^^^^
                            if object_type in ["auth.group"]:
                                self.assertIsInstance(url.split("/")[-2], int)
                                self.assertIsInstance(pk, int)
                            else:
                                self.assertTrue(is_uuid(url.split("/")[-2]))
                                self.assertTrue(is_uuid(pk))

                            with self.subTest(f"Assert object_type {object_type} is valid"):
                                app_label, model_name = object_type.split(".")
                                ContentType.objects.get(app_label=app_label, model=model_name)

            # With exclude_m2m query parameter set to True
            with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as cqc:
                response = self.client.get(list_url + "&exclude_m2m=true", **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assert_no_verboten_content(response)

            if m2m_fields:
                if self.model._meta.app_label in [
                    "circuits",
                    "cloud",
                    "dcim",
                    "extras",
                    "ipam",
                    "tenancy",
                    "users",
                    "virtualization",
                    "wireless",
                ]:
                    self.assertLess(
                        len(cqc), base_num_queries, "Number of queries did not decrease with ?exclude_m2m=true"
                    )
                else:
                    # Less strict check for non-core APIs
                    self.assertLessEqual(
                        len(cqc), base_num_queries, "Number of queries increased with ?exclude_m2m=true"
                    )
            else:
                # No M2M fields to exclude
                self.assertLessEqual(len(cqc), base_num_queries, "Number of queries increased with ?exclude_m2m=true")

            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertNotIn(field, response_data)
                # TODO: we should assert that all other fields are still present, but there's a few corner cases...

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_depth_1(self):
            """
            GET a list of objects using the "?depth=1" parameter.
            """
            depth_fields = self.get_depth_fields()
            m2m_fields = self.get_m2m_fields()
            # Run as a superuser so that all related objects are viewable and rendered in full; the
            # permission-aware downgrade of unviewable related objects is covered by
            # test_list_objects_depth_1_constrained_permission below.
            self.user.is_superuser = True
            self.user.save()
            list_url = f"{self._get_list_url()}?depth=1"
            # With exclude_m2m query parameter set to False
            with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as cqc:
                response = self.client.get(list_url + "&exclude_m2m=false", **self.header)
            base_num_queries = len(cqc)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), self._get_queryset().count())
            self.assert_no_verboten_content(response)

            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertIn(field, response_data)
                    self.assertIsInstance(response_data[field], list)
                for field in depth_fields:
                    self.assertIn(field, response_data)
                    if isinstance(response_data[field], list):
                        for entry in response_data[field]:
                            self.assertIsInstance(entry, dict)
                            if entry["object_type"] in ["auth.group"]:
                                self.assertIsInstance(entry["id"], int)
                            else:
                                self.assertTrue(is_uuid(entry["id"]))
                            self.assertGreater(len(entry.keys()), 3, entry)  # not just id/object_type/url!
                    else:
                        if response_data[field] is not None:
                            self.assertIsInstance(response_data[field], dict)
                            if response_data[field]["object_type"] in ["auth.group"]:
                                self.assertIsInstance(response_data[field]["id"], int)
                            else:
                                self.assertTrue(is_uuid(response_data[field]["id"]))
                            self.assertGreater(len(response_data[field].keys()), 3, response_data[field])

            # With exclude_m2m query parameter set to True
            with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as cqc:
                response = self.client.get(list_url + "&exclude_m2m=true", **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assert_no_verboten_content(response)

            if m2m_fields:
                if self.model._meta.app_label in [
                    "circuits",
                    "cloud",
                    "dcim",
                    "extras",
                    "ipam",
                    "tenancy",
                    "users",
                    "virtualization",
                    "wireless",
                ]:
                    self.assertLess(
                        len(cqc), base_num_queries, "Number of queries did not decrease with ?exclude_m2m=true"
                    )
                else:
                    # Less strict check for non-core APIs
                    self.assertLessEqual(
                        len(cqc), base_num_queries, "Number of queries increased with ?exclude_m2m=true"
                    )
            else:
                # No M2M fields to exclude
                self.assertLessEqual(len(cqc), base_num_queries, "Number of queries increased with ?exclude_m2m=true")

            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertNotIn(field, response_data)
                # TODO: we should assert that all other fields are still present, but there's a few corner cases...

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_depth_1_constrained_permission(self):
            """
            GET a list of objects at "?depth=1" as a user permitted to view only the primary objects.

            Related objects that the user is NOT permitted to view must be downgraded to their brief
            {id, object_type, url, display} representation, rather than exposing full detail or being
            hidden/reported as null. The `display` value is included (unlike a depth-0 leaf brief) because
            these objects would otherwise have been fully serialized due to `?depth`.
            """
            depth_fields = self.get_depth_fields()
            if not depth_fields:
                self.skipTest("No depth fields to test")

            # Grant unconstrained view permission on the primary model ONLY; no permission on related models.
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            root_object_type = self.model._meta.label_lower
            # exclude_m2m=false so that many-to-many related objects are also serialized and checked.
            list_url = f"{self._get_list_url()}?depth=1&exclude_m2m=false"

            response = self.client.get(list_url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(len(response.data["results"]), self._get_queryset().count())
            self.assert_no_verboten_content(response)

            for response_data in response.data["results"]:
                for field in depth_fields:
                    value = response_data.get(field)
                    entries = value if isinstance(value, list) else [value]
                    for entry in entries:
                        if entry is None:
                            continue
                        self.assertIsInstance(entry, dict)
                        # The user CAN view objects of the primary model (unconstrained), so same-model
                        # related objects may legitimately be rendered in full.
                        if entry.get("object_type") == root_object_type:
                            continue
                        # A top-level related object at depth=1 would be fully serialized, so when the user
                        # cannot view it, it must be downgraded to the brief form plus `display` - not full,
                        # and not null.
                        self.assertEqual(
                            set(entry.keys()),
                            {"id", "object_type", "url", "display"},
                            f"Related '{field}' object was not downgraded to brief+display form: {entry}",
                        )

            # Note: efficiency (no per-object N+1 queries introduced by the permission check, including with
            # ?exclude_m2m=false) is verified by
            # nautobot.core.tests.test_api.DepthPermissionEnforcementTest.test_constrained_permission_check_is_memoized

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_exclude_m2m(self):
            """
            GET a list of objects with or without the "exclude_m2m" parameter.

            With exclude_m2m query parameter set to True, we should see no many-to-many fields.
            With exclude_m2m query parameter set to False, we should see all many-to-many fields.
            With exclude_m2m query parameter not set, we should only see the default many-to-many fields.
            """
            m2m_fields = self.get_m2m_fields()
            if not m2m_fields:
                self.skipTest("No many-to-many fields to test")
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            list_url = f"{self._get_list_url()}"

            # With exclude_m2m query parameter not set
            response = self.client.get(list_url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)

            default_m2m_fields = self.get_default_m2m_fields()
            for response_data in response.data["results"]:
                for field in m2m_fields:
                    if field in default_m2m_fields:
                        self.assertIn(field, response_data)
                        self.assertIsInstance(response_data[field], list)
                    else:
                        self.assertNotIn(field, response_data)

            # With exclude_m2m query parameter set to True
            response = self.client.get(list_url + "?exclude_m2m=true", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertNotIn(field, response_data)

            # With exclude_m2m query parameter set to False
            response = self.client.get(list_url + "?exclude_m2m=false", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            for response_data in response.data["results"]:
                for field in m2m_fields:
                    self.assertIn(field, response_data)
                    self.assertIsInstance(response_data[field], list)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_without_permission(self):
            """
            GET a list of objects as an authenticated user without the required permission.
            """
            url = self._get_list_url()

            # Try GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_403_FORBIDDEN)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects(self):
            """
            GET a list of objects as an authenticated user with permission to view the objects.
            """
            self.assertGreaterEqual(
                self._get_queryset().count(),
                3,
                f"Test requires the creation of at least three {self.model} instances",
            )
            instance1, instance2 = self._get_queryset()[:2]

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk__in": [instance1.pk, instance2.pk]},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET to permitted objects
            response = self.client.get(self._get_list_url(), **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), 2)
            self.assert_no_verboten_content(response)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_filtered(self):
            """
            GET a list of objects filtered by ID.
            """
            self.assertGreaterEqual(
                self._get_queryset().count(),
                3,
                f"Test requires the creation of at least three {self.model} instances",
            )
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            instance1, instance2 = self._get_queryset()[:2]
            response = self.client.get(f"{self._get_list_url()}?id={instance1.pk}&id={instance2.pk}", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), 2)
            for entry in response.data["results"]:
                self.assertIn(str(entry["id"]), [str(instance1.pk), str(instance2.pk)])

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_ascending_ordered(self):
            # Simple sorting check for models with a "name" field
            # TreeModels don't support sorting at this time (order_by is not supported by TreeQuerySet)
            #   They will pass api == queryset tests below but will fail the user expected sort test
            if hasattr(self.model, "name") and not issubclass(self.model, TreeModel):
                self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
                response = self.client.get(f"{self._get_list_url()}?sort=name&limit=3", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                result_list = list(map(lambda p: p["name"], response.data["results"]))
                self.assertEqual(
                    result_list,
                    list(self._get_queryset().order_by("name").values_list("name", flat=True)[:3]),
                    "API sort not identical to QuerySet.order_by",
                )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_descending_ordered(self):
            # Simple sorting check for models with a "name" field
            # TreeModels don't support sorting at this time (order_by is not supported by TreeQuerySet)
            #   They will pass api == queryset tests below but will fail the user expected sort test
            if hasattr(self.model, "name") and not issubclass(self.model, TreeModel):
                self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
                response = self.client.get(f"{self._get_list_url()}?sort=-name&limit=3", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                result_list = list(map(lambda p: p["name"], response.data["results"]))
                self.assertEqual(
                    result_list,
                    list(self._get_queryset().order_by("-name").values_list("name", flat=True)[:3]),
                    "API sort not identical to QuerySet.order_by",
                )

                response_ascending = self.client.get(f"{self._get_list_url()}?sort=name&limit=3", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                result_list_ascending = list(map(lambda p: p["name"], response_ascending.data["results"]))

                self.assertNotEqual(
                    result_list,
                    result_list_ascending,
                    "Same results obtained when sorting by name and by -name (QuerySet not ordering)",
                )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[], STRICT_FILTERING=True)
        def test_list_objects_unknown_filter_strict_filtering(self):
            """
            GET a list of objects with an unknown filter parameter and strict filtering, expect a 400 response.
            """
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            with utils.disable_warnings("django.request"):
                response = self.client.get(f"{self._get_list_url()}?ice_cream_flavor=rocky-road", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIsInstance(response.data, dict)
            self.assertIn("ice_cream_flavor", response.data)
            self.assertIsInstance(response.data["ice_cream_flavor"], list)
            self.assertEqual("Unknown filter field", str(response.data["ice_cream_flavor"][0]))

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[], STRICT_FILTERING=False)
        def test_list_objects_unknown_filter_no_strict_filtering(self):
            """
            GET a list of objects with an unknown filter parameter and no strict filtering, expect it to be ignored.
            """
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            with self.assertLogs("nautobot.core.filters") as cm:
                response = self.client.get(f"{self._get_list_url()}?ice_cream_flavor=rocky-road", **self.header)
            self.assertEqual(
                cm.output,
                [
                    f"WARNING:nautobot.core.filters:{self.get_filterset().__name__}: "
                    'Unknown filter field "ice_cream_flavor"',
                ],
            )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), self._get_queryset().count())

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_options_objects(self):
            """
            Make an OPTIONS request for a list endpoint.
            """
            response = self.client.options(self._get_list_url(), **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_csv(self):
            """
            GET a list of objects in CSV format as an authenticated user with permission to view some objects.
            """
            self.assertGreaterEqual(
                self._get_queryset().count(),
                3,
                f"Test requires the creation of at least three {self.model} instances",
            )
            instance1, instance2, instance3 = self._get_queryset()[:3]

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk__in": [instance1.pk, instance2.pk]},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try filtered GET to objects specifying CSV format as a query parameter
            response_1 = self.client.get(
                f"{self._get_list_url()}?format=csv&id={instance1.pk}&id={instance3.pk}", **self.header
            )
            self.assertHttpStatus(response_1, status.HTTP_200_OK)
            self.assertEqual(response_1.get("Content-Type"), "text/csv; charset=UTF-8")
            self.assertEqual(
                response_1.get("Content-Disposition"),
                f'attachment; filename="nautobot_{self.model.__name__.lower()}_data.csv"',
            )

            # Try same request specifying CSV format via the ACCEPT header
            response_2 = self.client.get(
                f"{self._get_list_url()}?id={instance1.pk}&id={instance3.pk}", **self.header, HTTP_ACCEPT="text/csv"
            )
            self.assertHttpStatus(response_2, status.HTTP_200_OK)
            self.assertEqual(response_2.get("Content-Type"), "text/csv; charset=UTF-8")
            self.assertEqual(
                response_2.get("Content-Disposition"),
                f'attachment; filename="nautobot_{self.model.__name__.lower()}_data.csv"',
            )

            self.maxDiff = None
            # This check is more useful than it might seem. Any related object that wasn't CSV-converted correctly
            # will likely be rendered incorrectly as an API URL, and that API URL *will* differ between the
            # two responses based on the inclusion or omission of the "?format=csv" parameter. If
            # you run into this, make sure all serializers have `Meta.fields = "__all__"` set.
            self.assertEqual(
                response_1.content.decode(response_1.charset), response_2.content.decode(response_2.charset)
            )

            # Load the csv data back into a list of object dicts
            reader = csv.DictReader(StringIO(response_1.content.decode(response_1.charset)))
            rows = list(reader)
            # Should only have one entry (instance1) since we filtered out instance2 and permissions block instance3
            self.assertEqual(1, len(rows))
            self.assertEqual(rows[0]["id"], str(instance1.pk))
            self.assertEqual(rows[0]["display"], getattr(instance1, "display", str(instance1)))
            if hasattr(self.model, "_custom_field_data"):
                custom_fields = extras_models.CustomField.objects.get_for_model(self.model)
                for cf in custom_fields:
                    self.assertIn(f"cf_{cf.key}", rows[0])
                    self.assertEqual(rows[0][f"cf_{cf.key}"], instance1._custom_field_data.get(cf.key) or "")
            # TODO what other generic tests should we run on the data?

    class CreateObjectViewTestCase(APITestCase):
        create_data = []
        validation_excluded_fields = []
        slug_source: Optional[Union[str, Sequence[str]]] = None
        slugify_function = staticmethod(slugify)

        def test_create_object_without_permission(self):
            """
            POST a single object without permission.
            """
            url = self._get_list_url()

            # Try POST without permission
            with utils.disable_warnings("django.request"):
                response = self.client.post(url, self.create_data[0], format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

        def check_expected_slug(self, obj):
            slug_source = self.slug_source if isinstance(self.slug_source, (list, tuple)) else [self.slug_source]
            expected_slug = ""
            for source_item in slug_source:
                # e.g. self.slug_source = ["parent__name", "name"]
                source_keys = source_item.split("__")
                try:
                    val = getattr(obj, source_keys[0])
                    for key in source_keys[1:]:
                        val = getattr(val, key)
                except AttributeError:
                    val = ""
                if val:
                    if expected_slug != "":
                        expected_slug += "-"
                    expected_slug += self.slugify_function(val)

            self.assertNotEqual(expected_slug, "")
            if hasattr(obj, "slug"):
                self.assertEqual(obj.slug, expected_slug)
            else:
                self.assertEqual(obj.key, expected_slug)

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_object(self):
            """
            POST a single object with permission.
            """
            # Add object-level permission
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            initial_count = self._get_queryset().count()
            for i, create_data in enumerate(self.create_data):
                if i == len(self.create_data) - 1:
                    # Test to see if depth parameter is ignored in POST request.
                    response = self.client.post(
                        self._get_list_url() + "?depth=3", create_data, format="json", **self.header
                    )
                else:
                    response = self.client.post(self._get_list_url(), create_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_201_CREATED)
                self.assertEqual(self._get_queryset().count(), initial_count + i + 1)
                instance = self._get_queryset().get(pk=response.data["id"])
                self.assertInstanceEqual(
                    instance,
                    create_data,
                    exclude=self.validation_excluded_fields,
                    api=True,
                )

                # Check if Slug field is automatically created
                if self.slug_source is not None and "slug" not in create_data:
                    self.check_expected_slug(self._get_queryset().get(pk=response.data["id"]))

                # Verify ObjectChange creation
                if hasattr(self.model, "to_objectchange"):
                    objectchanges = lookup.get_changes_for_model(instance)
                    # For models with ManyToMany relationships (like Device with clusters), the creation
                    # process may generate both CREATE and UPDATE records. We just need to ensure at least
                    # one ObjectChange record exists.
                    self.assertGreaterEqual(len(objectchanges), 1)
                    # Verify that at least one ObjectChange record is for this instance
                    self.assertTrue(any(oc.changed_object == instance for oc in objectchanges))

                if changed_m2m_side_objects := self.get_change_logged_m2m_side_objects(instance):
                    # This is an explicit M2M through model; creating this record must record
                    # an ObjectChange against both of the objects it associates between
                    self.assert_m2m_side_objects_change_logged(changed_m2m_side_objects)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_recreate_object_document(self):
            """Export an object to the JSON/YAML document format, delete it, and recreate it from the document.

            The counterpart to `test_recreate_object_csv`, but at the serializer layer rather than over
            HTTP: the document format is not a REST representation -- it is written by `ExportObjectList`
            and read by `ImportObjects` -- so there is no endpoint to round-trip it through.

            What this is really for is the field vocabulary. An export instantiates its serializer with
            `for_import_export=True`, which exposes M2M fields a REST response omits; if the reader's view
            of the model's fields differs from the writer's, strict mode rejects a file Nautobot itself
            produced. That mismatch is a property of each model's serializer, so it wants testing per
            model rather than on whichever one a hand-written test happened to pick.
            """
            for feature in ("export", "import"):
                if not extras_utils.FeatureQuery(feature).includes(self.model):
                    self.skipTest(f"{self.model._meta.label_lower} does not support {feature}")
            if hasattr(self, "get_deletable_object"):
                instance = self.get_deletable_object()
            else:
                instance = utils.get_deletable_objects(self.model, self._get_queryset()).first()
            if instance is None:
                self.fail("Couldn't find a single deletable object!")

            serializer_class = get_serializer_for_model(self.model)
            content_type = ContentType.objects.get_for_model(self.model)
            # Built exactly as `ExportObjectList._render_serialized` builds it, down to the `default=str`
            # encoding, so that what is parsed back is what a real export would have written.
            export_serializer = serializer_class(
                self._get_queryset().filter(pk=instance.pk),
                many=True,
                context={"request": None, "depth": 0},
                for_import_export=True,
            )
            document = build_import_document(
                f"{content_type.app_label}.{content_type.model}",
                build_document_records(export_serializer.data, model=self.model),
            )
            document_json = json.dumps(document, indent=2, default=str)

            old_data = serializer_class(instance, context={"request": None}).data
            # save the pk because .delete() will clear it, making the test below always pass
            orig_pk = instance.pk
            instance.delete()

            # `strict_fields` as the Job sets it: an unrecognized field is what this test is looking for
            data = NautobotJSONImportParser().parse(
                stream=StringIO(document_json),
                parser_context={"request": None, "serializer_class": serializer_class, "strict_fields": True},
            )
            self.assertEqual(len(data), 1)
            # Deserialized under the same context the Job uses, request and all
            new_serializer = serializer_class(data=data[0], context=import_serializer_context(self.user))
            self.assertTrue(new_serializer.is_valid(), new_serializer.errors)
            new_instance = new_serializer.save()
            if isinstance(orig_pk, int):
                self.assertNotEqual(new_instance.pk, orig_pk)
            else:
                # for our non-integer PKs, we're expecting the creation to respect the requested PK
                self.assertEqual(new_instance.pk, orig_pk)

            new_data = serializer_class(new_instance, context={"request": None}).data
            for field_name, field in new_serializer.fields.items():
                if isinstance(field, ManyRelatedField) and field_name != "tags":
                    # As in `test_recreate_object_csv`: comparing M2M membership is its own problem. The
                    # import of these fields is still exercised above, where a strict parse would reject
                    # any the reader does not know about.
                    continue
                if field.read_only or field.write_only:
                    continue
                if field_name in ["created", "last_updated"]:
                    self.assertNotEqual(
                        old_data[field_name],
                        new_data[field_name],
                        f"{field_name} should have been updated on delete/recreate but it didn't change!",
                    )
                else:
                    self.assertEqual(
                        old_data[field_name],
                        new_data[field_name],
                        f"{field_name} should have been unchanged on delete/recreate but it differs!",
                    )

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_recreate_object_csv(self):
            """CSV export an object, delete it, and recreate it via CSV import."""
            if hasattr(self, "get_deletable_object"):
                # provided by DeleteObjectViewTestCase mixin
                instance = self.get_deletable_object()
            else:
                # try to do it ourselves
                instance = utils.get_deletable_objects(self.model, self._get_queryset()).first()
            if instance is None:
                self.fail("Couldn't find a single deletable object!")

            # Add object-level permission
            self.add_permissions(
                f"{self.model._meta.app_label}.add_{self.model._meta.model_name}",
                f"{self.model._meta.app_label}.view_{self.model._meta.model_name}",
            )

            response = self.client.get(self._get_detail_url(instance) + "?format=csv", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(
                response.get("Content-Disposition"),
                f'attachment; filename="nautobot_{self.model.__name__.lower()}_data.csv"',
            )
            csv_data = response.content.decode(response.charset)

            serializer_class = get_serializer_for_model(self.model)
            old_serializer = serializer_class(instance, context={"request": None})
            old_data = old_serializer.data
            # save the pk because .delete() will clear it, making the test below always pass
            orig_pk = instance.pk
            instance.delete()

            response = self.client.post(self._get_list_url(), csv_data, content_type="text/csv", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED, csv_data)
            # Note that create via CSV is always treated as a bulk-create, and so the response is always a list of dicts
            new_instance = self._get_queryset().get(pk=response.data[0]["id"])
            if isinstance(orig_pk, int):
                self.assertNotEqual(new_instance.pk, orig_pk)
            else:
                # for our non-integer PKs, we're expecting the creation to respect the requested PK
                self.assertEqual(new_instance.pk, orig_pk)

            new_serializer = serializer_class(new_instance, context={"request": None})
            new_data = new_serializer.data
            for field_name, field in new_serializer.fields.items():
                # Skip M2M fields except for tags because M2M fields are not supported in CSV Export/Import;
                if isinstance(field, ManyRelatedField) and field_name != "tags":
                    continue
                if field.read_only or field.write_only:
                    continue
                if field_name in ["created", "last_updated"]:
                    self.assertNotEqual(
                        old_data[field_name],
                        new_data[field_name],
                        f"{field_name} should have been updated on delete/recreate but it didn't change!",
                    )
                else:
                    self.assertEqual(
                        old_data[field_name],
                        new_data[field_name],
                        f"{field_name} should have been unchanged on delete/recreate but it differs!",
                    )

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_create_objects(self):
            """
            POST a set of objects in a single request.
            """
            # Add object-level permission
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            initial_count = self._get_queryset().count()
            response = self.client.post(self._get_list_url(), self.create_data, format="json", **self.header)
            self.assertHttpStatus(
                response,
                status.HTTP_201_CREATED,
                msg=f"create_data: {self.create_data}\nexisting records: {list(self._get_queryset())}",
            )
            self.assertEqual(len(response.data), len(self.create_data))
            self.assertEqual(self._get_queryset().count(), initial_count + len(self.create_data))
            for i, obj in enumerate(response.data):
                for field in self.create_data[i]:
                    if field not in self.validation_excluded_fields:
                        self.assertIn(
                            field,
                            obj,
                            f"Bulk create field '{field}' missing from object {i} in response",
                        )
            for i, obj in enumerate(response.data):
                self.assertInstanceEqual(
                    self._get_queryset().get(pk=obj["id"]),
                    self.create_data[i],
                    exclude=self.validation_excluded_fields,
                    api=True,
                )
                if self.slug_source is not None and "slug" not in self.create_data[i]:
                    self.check_expected_slug(self._get_queryset().get(pk=obj["id"]))

    class UpdateObjectViewTestCase(APITestCase):
        update_data = {}
        bulk_update_data: Optional[dict] = None
        validation_excluded_fields = []
        choices_fields = None

        def test_update_object_without_permission(self):
            """
            PATCH a single object without permission.
            """
            url = self._get_detail_url(self._get_queryset().first())
            update_data = self.update_data or self.create_data[0]  # pylint: disable=no-member

            # Try PATCH without permission
            with utils.disable_warnings("django.request"):
                response = self.client.patch(url, update_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_update_object(self):
            """
            PATCH a single object identified by its ID.
            """

            def strip_serialized_object(this_object):
                """
                Work around acceptable differences in PATCH response vs GET response which are known behaviors.
                """
                # Work around for https://github.com/nautobot/nautobot/issues/3321
                this_object.pop("last_updated", None)
                # PATCH response always includes "opt-in" fields, but GET response does not.
                this_object.pop("computed_fields", None)
                this_object.pop("config_context", None)
                this_object.pop("relationships", None)

                serializer = get_serializer_for_model(self.model)()
                for field_name, field_instance in serializer.fields.items():
                    if field_instance.read_only:
                        # Likely a derived field, might change as a consequence of other data updates
                        this_object.pop(field_name, None)

                for value in this_object.values():
                    if isinstance(value, dict):
                        strip_serialized_object(value)
                    elif isinstance(value, list):
                        for list_dict in value:
                            if isinstance(list_dict, dict):
                                strip_serialized_object(list_dict)

            self.maxDiff = None
            instance = self._get_queryset().first()
            url = self._get_detail_url(instance)
            update_data = self.update_data or self.create_data[0]  # pylint: disable=no-member

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(name="Test permission", actions=["change"])
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Verify that an empty PATCH results in no change to the object.
            # This is to catch issues like https://github.com/nautobot/nautobot/issues/3533

            with override_settings(CHANGELOG_SKIP_UNCHANGED_SAVES=True):
                # Add object-level permission for GET
                obj_perm.actions = ["view"]
                obj_perm.save()
                # Get initial serialized object representation
                get_response = self.client.get(url, **self.header)
                self.assertHttpStatus(get_response, status.HTTP_200_OK)
                initial_serialized_object = get_response.json()
                strip_serialized_object(initial_serialized_object)

                # Redefine object-level permission for PATCH
                obj_perm.actions = ["change"]
                obj_perm.save()

                # Send empty PATCH request
                changes_before = lookup.get_changes_for_model(instance)
                changes_before_count = changes_before.count()
                changes_before = list(changes_before)
                response = self.client.patch(url, {}, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                serialized_object = response.json()
                strip_serialized_object(serialized_object)
                self.assertEqual(initial_serialized_object, serialized_object)

                # An empty PATCH changes nothing a reader would see, so it adds no ObjectChange.
                if hasattr(self.model, "to_objectchange"):
                    objectchanges = lookup.get_changes_for_model(instance)
                    self.assertQuerySetEqual(objectchanges, changes_before)
                    self.assertEqual(objectchanges.count(), changes_before_count)
                    objectchanges.delete()

            # Verify that a PATCH with some data updates that data correctly.
            response = self.client.patch(url, update_data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            serialized_object = response.json()
            strip_serialized_object(serialized_object)
            # Check for unexpected side effects on fields we DIDN'T intend to update
            for field in initial_serialized_object:
                if field not in update_data:
                    self.assertEqual(
                        initial_serialized_object[field],
                        serialized_object[field],
                        f"data changed unexpectedly for field '{field}'",
                    )
            instance.refresh_from_db()
            self.assertInstanceEqual(instance, update_data, exclude=self.validation_excluded_fields, api=True)

            # Verify ObjectChange creation
            if hasattr(self.model, "to_objectchange"):
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_UPDATE)

            # Verify that a PATCH with ?exclude_m2m=true correctly excludes many-to-many fields from the response
            # This also doubles as a test for idempotence of the PATCH request.
            response = self.client.patch(url + "?exclude_m2m=true", update_data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            m2m_fields = self.get_m2m_fields()
            serialized_object = response.json()
            strip_serialized_object(serialized_object)
            for field in m2m_fields:
                self.assertNotIn(field, serialized_object)
            # Check for unexpected side effects on fields we DIDN'T intend to update
            for field in initial_serialized_object:
                if field not in update_data and field not in m2m_fields:
                    self.assertEqual(
                        initial_serialized_object[field],
                        serialized_object[field],
                        f"data changed unexpectedly for field '{field}'",
                    )
            instance.refresh_from_db()
            self.assertInstanceEqual(instance, update_data, exclude=self.validation_excluded_fields, api=True)

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_put_round_trip(self):
            """GET and then PUT an object and verify that it's accepted and unchanged."""
            self.maxDiff = None
            # Add object-level permission
            self.add_permissions(
                f"{self.model._meta.app_label}.view_{self.model._meta.model_name}",
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
            )

            instance = self._get_queryset().first()
            url = self._get_detail_url(instance)

            # GET object representation
            opt_in_fields = getattr(get_serializer_for_model(self.model), "_resolved_opt_in_fields", None)
            if opt_in_fields:
                url += "?" + "&".join([f"include={field}" for field in opt_in_fields])
            get_response = self.client.get(url, **self.header)
            self.assertHttpStatus(get_response, status.HTTP_200_OK)
            initial_serialized_object = get_response.json()

            # PUT same object representation
            put_response = self.client.put(url, initial_serialized_object, format="json", **self.header)
            self.assertHttpStatus(put_response, status.HTTP_200_OK, initial_serialized_object)
            updated_serialized_object = put_response.json()

            # Work around for https://github.com/nautobot/nautobot/issues/3321
            initial_serialized_object.pop("last_updated", None)
            updated_serialized_object.pop("last_updated", None)
            self.assertEqual(initial_serialized_object, updated_serialized_object)

        # TODO: The override_settings here is a temporary workaround for not breaking any app tests
        # long term fix should be using appropriate object permissions instead of the blanket override
        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_update_objects(self):
            """
            PATCH a set of objects in a single request.
            """
            if self.bulk_update_data is None:
                self.skipTest("Bulk update data not set")

            # Add object-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            id_list = list(self._get_queryset().values_list("id", flat=True)[:3])
            self.assertEqual(len(id_list), 3, "Insufficient number of objects to test bulk update")
            data = [{"id": id, **self.bulk_update_data} for id in id_list]

            response = self.client.patch(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            for i, obj in enumerate(response.data):
                for field, _value in self.bulk_update_data.items():
                    self.assertIn(
                        field,
                        obj,
                        f"Bulk update field '{field}' missing from object {i} in response",
                    )
                    # TODO(Glenn): shouldn't we also check that obj[field] == value?
            for instance in self._get_queryset().filter(pk__in=id_list):
                self.assertInstanceEqual(
                    instance,
                    self.bulk_update_data,
                    exclude=self.validation_excluded_fields,
                    api=True,
                )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_options_returns_expected_choices(self):
            """
            Make an OPTIONS request for a list endpoint and validate choices match expected choices for serializer.
            """
            # Set self.choices_fields as empty set to compare classes that shouldn't have any choices on serializer.
            if not self.choices_fields:
                self.choices_fields = set()

            # Save self.user as superuser to be able to view available choices on list views.
            self.user.is_superuser = True
            self.user.save()

            response = self.client.options(self._get_list_url(), **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            data = response.json()

            self.assertIn("actions", data)

            # Grab any field that has choices defined (fields with enums including child fields with enums)
            field_choices = {}
            if "POST" in data["actions"]:
                field_choices = {
                    k
                    for k, v in data["actions"]["POST"].items()
                    if "choices" in v or ("child" in v and "choices" in v["child"])
                }
            elif "PUT" in data["actions"]:
                field_choices = {
                    k
                    for k, v in data["actions"]["PUT"].items()
                    if "choices" in v or ("child" in v and "choices" in v["child"])
                }
            else:
                self.fail(f"Neither PUT nor POST are available actions in: {data['actions']}")

            self.assertEqual(
                set(self.choices_fields),
                field_choices,
                "All field names of choice fields for a given model serializer need to be manually added to "
                "self.choices_fields. If this is already the case, perhaps the serializer is implemented incorrectly?",
            )

    class DeleteObjectViewTestCase(APITestCase):
        def get_deletable_object(self):
            """
            Get an instance that can be deleted.

            For some models this may just be any random object, but when we have FKs with `on_delete=models.PROTECT`
            (as is often the case) we need to find or create an instance that doesn't have such entanglements.
            """
            instance = utils.get_deletable_objects(self.model, self._get_queryset()).first()
            if instance is None:
                self.fail("Couldn't find a single deletable object!")
            return instance

        def get_deletable_object_pks(self):
            """
            Get a list of PKs corresponding to objects that can be safely bulk-deleted.

            For some models this may just be any random objects, but when we have FKs with `on_delete=models.PROTECT`
            (as is often the case) we need to find or create an instance that doesn't have such entanglements.
            """
            instances = utils.get_deletable_objects(self.model, self._get_queryset()).values_list("pk", flat=True)[:3]
            if len(instances) < 3:
                self.fail(f"Couldn't find 3 deletable objects, only found {len(instances)}!")
            return instances

        def test_delete_object_without_permission(self):
            """
            DELETE a single object without permission.
            """
            url = self._get_detail_url(self.get_deletable_object())

            # Try DELETE without permission
            with utils.disable_warnings("django.request"):
                response = self.client.delete(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

        def test_delete_object(self):
            """
            DELETE a single object identified by its primary key.
            """
            instance = self.get_deletable_object()
            url = self._get_detail_url(instance)
            # Capture the side objects of an explicit M2M through model before the record is deleted
            m2m_side_objects = self.get_change_logged_m2m_side_objects(instance)

            # Add object-level permission
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            response = self.client.delete(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
            self.assertFalse(self._get_queryset().filter(pk=instance.pk).exists())

            # Verify ObjectChange creation
            if hasattr(self.model, "to_objectchange"):
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_DELETE)

            # Deleting a record of an explicit M2M through model must record an ObjectChange
            # against both of the objects it associated
            self.assert_m2m_side_objects_change_logged(m2m_side_objects)

        def test_bulk_delete_objects(self):
            """
            DELETE a set of objects in a single request.
            """
            # Materialized to a list because MySQL doesn't support a LIMIT-ed queryset inside a `pk__in` filter
            id_list = list(self.get_deletable_object_pks())
            # Capture the side objects of an explicit M2M through model before the records are deleted
            m2m_side_objects = [
                side_object
                for record in self._get_queryset().filter(pk__in=id_list)
                for side_object in self.get_change_logged_m2m_side_objects(record)
            ]
            # Add object-level permission
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            data = [{"id": id} for id in id_list]

            initial_count = self._get_queryset().count()
            response = self.client.delete(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
            self.assertEqual(self._get_queryset().count(), initial_count - len(id_list))

            # Deleting records of an explicit M2M through model must record ObjectChanges
            # against the objects they associated
            self.assert_m2m_side_objects_change_logged(m2m_side_objects)

    class NotesURLViewTestCase(APITestCase):
        """Validate Notes URL on objects that have the Note model Mixin."""

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_notes_url_functionality(self):
            if not hasattr(self.model, "notes"):
                self.skipTest("Model doesn't appear to support Notes")
            instance = self._get_queryset().first()
            if not isinstance(instance.notes, QuerySet):
                self.skipTest("Model has a notes field but it doesn't appear to be Notes")

            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            self.add_permissions("extras.add_note", constraints={"note__startswith": "This is a note"})

            # Add note via REST API
            notes_url = instance.get_notes_url(api=True)
            response = self.client.post(notes_url, {"note": "Forbidden note"}, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
            self.assertFalse(extras_models.Note.objects.filter(note="Forbidden note").exists())

            response = self.client.post(
                notes_url,
                {"note": f"This is a note for {instance}"},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertIsInstance(response.data, dict)
            self.assertEqual(f"This is a note for {instance}", response.data["note"])
            self.assertEqual(str(self.user.pk), str(response.data["user"]["id"]))
            self.assertEqual(str(instance.pk), str(response.data["assigned_object_id"]))
            self.assertEqual(str(instance.pk), str(response.data["assigned_object"]["id"]))

            # Get note via REST API
            response = self.client.get(notes_url, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

            extras_models.Note.objects.create(
                note="Hidden note",
                assigned_object_type=ContentType.objects.get_for_model(instance),
                assigned_object_id=instance.pk,
            )
            self.add_permissions("extras.view_note", constraints={"note__startswith": "This is a note"})
            response = self.client.get(notes_url, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual([note["note"] for note in response.data["results"]], [f"This is a note for {instance}"])

    class TreeModelAPIViewTestCaseMixin:
        """Test `?depth=2` query parameter for TreeModel"""

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_depth_2(self):
            """
            GET a list of objects using the "?depth=2" parameter.
            TreeModel Only
            """
            field = "parent"

            # Run as a superuser so that all related objects are viewable and rendered in full; the
            # permission-aware downgrade of unviewable related objects is covered by
            # test_list_objects_depth_2_constrained_permission below.
            self.user.is_superuser = True
            self.user.save()
            url = f"{self._get_list_url()}?depth=2"
            response = self.client.get(url, **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIsInstance(response.data, dict)
            self.assertIn("results", response.data)
            self.assertEqual(len(response.data["results"]), self._get_queryset().count())

            response_data = response.data["results"]
            for data in response_data:
                # First Level Parent
                self.assertEqual(field in data, True)
                if data[field] is not None:
                    self.assertIsInstance(data[field], dict)
                    self.assertTrue(is_uuid(data[field]["id"]))
                    # Second Level Parent
                    self.assertIn(field, data[field])
                    if data[field][field] is not None:
                        self.assertIsInstance(data[field][field], dict)
                        self.assertTrue(is_uuid(data[field][field]["id"]))

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_depth_2_constrained_permission(self):
            """
            GET a list of objects at "?depth=2" as a user permitted to view only the primary (tree) model.

            The parent chain is the same model as the primary object, so it remains fully rendered; any
            OTHER related object the user cannot view (at either nesting level) must be downgraded to its
            brief {id, object_type, url} representation - plus `display` if it would otherwise have been
            fully serialized at that depth - rather than exposing full detail or being null.
            """
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
            root_object_type = self.model._meta.label_lower
            url = f"{self._get_list_url()}?depth=2"
            response = self.client.get(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

            def assert_brief_if_unviewable(value):
                if isinstance(value, list):
                    for item in value:
                        assert_brief_if_unviewable(item)
                    return
                if not isinstance(value, dict):
                    return
                object_type = value.get("object_type")
                if object_type is None or object_type == root_object_type:
                    # Not a related-object representation (e.g. custom_fields), or a same-model object the
                    # user is permitted to view - descend into any further nested related objects.
                    for nested_value in value.values():
                        assert_brief_if_unviewable(nested_value)
                    return
                # A related object of a different model that the user cannot view must be brief. Depending on
                # the nesting level it is either a depth-0 leaf brief ({id, object_type, url}) or a downgraded
                # would-be-full object that additionally carries `display`; either way it must not be full.
                self.assertLessEqual(
                    set(value.keys()),
                    {"id", "object_type", "url", "display"},
                    f"Related object was not downgraded to brief form: {value}",
                )
                self.assertGreaterEqual(
                    set(value.keys()),
                    {"id", "object_type", "url"},
                    f"Related object is missing brief fields: {value}",
                )

            for data in response.data["results"]:
                for value in data.values():
                    assert_brief_if_unviewable(value)

    class APIViewTestCase(
        GetObjectViewTestCase,
        ListObjectsViewTestCase,
        CreateObjectViewTestCase,
        UpdateObjectViewTestCase,
        DeleteObjectViewTestCase,
        NotesURLViewTestCase,
    ):
        pass


@tag("unit")
class APITransactionTestCase(_APITransactionTestCase, mixins.NautobotTestCaseMixin):
    def setUp(self):
        """
        Create a superuser and token for API calls.
        """
        super().setUpNautobot(populate_status=True)
        self.user.is_superuser = True
        self.user.save()
        self.token = users_models.Token.objects.create(user=self.user)
        self.header = {"HTTP_AUTHORIZATION": f"Token {self.token.key}"}
