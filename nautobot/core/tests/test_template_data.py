import datetime
from decimal import Decimal
from unittest import mock
import uuid

from django.contrib.sessions.models import Session
from django.test import override_settings
from django.utils.safestring import mark_safe
import netaddr

from nautobot.core.api.serializers import BaseModelSerializer
from nautobot.core.api.template_data import ALLOWED_VALUE_TYPES, get_template_safe_serialized_data
from nautobot.core.testing import TestCase
from nautobot.dcim.models import Location
from nautobot.ipam.models import IPAddress


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class GetTemplateSafeSerializedDataTestCase(TestCase):
    """Tests for `get_template_safe_serialized_data()`."""

    def setUp(self):
        super().setUp()
        self.ip_address = IPAddress.objects.filter(parent__isnull=False).first()

    def assertPlainData(self, value, path="data"):
        """Assert that `value` contains only exact dicts, lists and values of the allowed types."""
        # This method compares exact types instead of using `assertIsInstance()`, for two reasons. DRF's `ReturnDict`
        # and `ReturnList` are subclasses that store their serializer, through which a template could access the model
        # instance. Also, Jinja does not autoescape a `str` subclass that has `__html__()`, such as `SafeString`.
        if isinstance(value, dict):
            self.assertIs(type(value), dict, path)
            for key, item in value.items():
                self.assertIs(type(key), str, path)
                self.assertPlainData(item, f"{path}[{key!r}]")
        elif isinstance(value, list):
            self.assertIs(type(value), list, path)
            for index, item in enumerate(value):
                self.assertPlainData(item, f"{path}[{index}]")
        else:
            self.assertIn(type(value), ALLOWED_VALUE_TYPES, path)

    def test_data_contains_only_plain_data(self):
        # Permission to view the related objects up to depth 2, so that they are serialized in full.
        self.add_permissions("ipam.view_ipaddress", "ipam.view_prefix", "ipam.view_namespace", "extras.view_status")
        for depth in (0, 1, 2):
            with self.subTest(depth=depth):
                self.assertPlainData(get_template_safe_serialized_data(self.ip_address, user=self.user, depth=depth))

    def test_native_values_are_restored(self):
        self.add_permissions("dcim.view_location", "ipam.view_ipaddress", "ipam.view_prefix")
        location = Location.objects.first()
        Location.objects.filter(pk=location.pk).update(latitude=Decimal("12.345678"))
        location.refresh_from_db()

        location_data = get_template_safe_serialized_data(location, user=self.user)
        self.assertIs(type(location_data["id"]), uuid.UUID)
        self.assertEqual(location_data["id"], location.pk)
        self.assertIs(type(location_data["created"]), datetime.datetime)
        self.assertEqual(location_data["created"], location.created)
        self.assertIs(type(location_data["latitude"]), Decimal)
        self.assertEqual(location_data["latitude"], Decimal("12.345678"))

        ip_address_data = get_template_safe_serialized_data(self.ip_address, user=self.user, depth=1)
        self.assertIs(type(ip_address_data["address"]), netaddr.IPNetwork)
        self.assertEqual(ip_address_data["address"], self.ip_address.address)
        # Values of related objects are restored too.
        self.assertIs(type(ip_address_data["parent"]["prefix"]), netaddr.IPNetwork)
        self.assertEqual(ip_address_data["parent"]["prefix"], self.ip_address.parent.prefix)
        self.assertIs(type(ip_address_data["parent"]["created"]), datetime.datetime)

    def test_url_fields_are_removed(self):
        self.add_permissions("ipam.view_ipaddress", "ipam.view_prefix")
        with self.subTest(depth=0):
            data = get_template_safe_serialized_data(self.ip_address, user=self.user)
            self.assertNotIn("url", data)
            self.assertNotIn("notes_url", data)
            self.assertEqual(set(data["parent"].keys()), {"id", "object_type"})
            self.assertEqual(set(data["status"].keys()), {"id", "object_type"})

        with self.subTest(depth=1):
            data = get_template_safe_serialized_data(self.ip_address, user=self.user, depth=1)
            self.assertNotIn("url", data)
            self.assertNotIn("url", data["parent"])
            self.assertNotIn("notes_url", data["parent"])
            self.assertEqual(set(data["parent"]["namespace"].keys()), {"id", "object_type"})

    def test_opt_in_fields_are_not_included(self):
        self.add_permissions("dcim.view_location")
        data = get_template_safe_serialized_data(Location.objects.first(), user=self.user)
        self.assertNotIn("computed_fields", data)

    def test_queryset_returns_list_in_queryset_order(self):
        self.add_permissions("ipam.view_ipaddress")
        queryset = IPAddress.objects.order_by("-host")[:3]
        data = get_template_safe_serialized_data(queryset, user=self.user)
        self.assertPlainData(data)
        self.assertIs(type(data), list)
        self.assertEqual([item["id"] for item in data], list(queryset.values_list("pk", flat=True)))

    def test_related_objects_the_user_cannot_view_are_reduced(self):
        self.add_permissions("ipam.view_ipaddress")
        data = get_template_safe_serialized_data(self.ip_address, user=self.user, depth=1)
        self.assertEqual(set(data["parent"].keys()), {"id", "object_type", "display"})
        self.assertEqual(data["parent"]["display"], self.ip_address.parent.display)

    def test_related_objects_the_user_can_view_are_included(self):
        self.add_permissions("ipam.view_ipaddress", "ipam.view_prefix")
        data = get_template_safe_serialized_data(self.ip_address, user=self.user, depth=1)
        self.assertEqual(data["parent"]["prefix"], self.ip_address.parent.prefix)

    def test_no_user_applies_anonymous_permissions(self):
        data = get_template_safe_serialized_data(self.ip_address, depth=1)
        self.assertEqual(set(data["parent"].keys()), {"id", "object_type", "display"})

    def test_values_of_other_types_become_plain_strings(self):
        self.add_permissions("ipam.view_ipaddress")
        status = self.ip_address.status
        for value, expected in (
            (mark_safe("<b>unsafe</b>"), "<b>unsafe</b>"),
            (status, str(status)),
        ):
            with self.subTest(value_type=type(value).__name__):
                with mock.patch.object(BaseModelSerializer, "get_display", return_value=value):
                    data = get_template_safe_serialized_data(self.ip_address, user=self.user)
                self.assertIs(type(data["display"]), str)
                self.assertEqual(data["display"], expected)

    def test_serializer_not_found_returns_empty_data(self):
        self.assertEqual({}, get_template_safe_serialized_data(Session.objects.first(), user=self.user))
        self.assertEqual([], get_template_safe_serialized_data(Session.objects.all(), user=self.user))
