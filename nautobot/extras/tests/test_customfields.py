from datetime import date
import io
import json
import logging
from unittest import mock
import uuid

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError, QuerySet
from django.db.models.signals import m2m_changed
from django.forms import ChoiceField, IntegerField, NumberInput
from django.test import tag
from django.urls import reverse
from rest_framework import status

from nautobot.circuits.models import Provider
from nautobot.core.forms.widgets import MultiValueCharInput, StaticSelect2
from nautobot.core.jobs import DeleteCustomFieldData, ProvisionCustomField, UpdateCustomFieldChoiceData
from nautobot.core.models.fields import slugify_dashes_to_underscores
from nautobot.core.tables import CustomFieldColumn
from nautobot.core.testing import APITestCase, TestCase, TransactionTestCase
from nautobot.core.testing.models import ModelTestCases
from nautobot.core.testing.utils import extract_page_body, post_data
from nautobot.core.utils.cache import construct_cache_key, request_cache
from nautobot.core.utils.lookup import get_changes_for_model
from nautobot.dcim.filters import LocationFilterSet
from nautobot.dcim.forms import RackFilterForm
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer, Rack
from nautobot.dcim.tables import LocationTable
from nautobot.extras.choices import CustomFieldFilterLogicChoices, CustomFieldTypeChoices
from nautobot.extras.context_managers import web_request_context
from nautobot.extras.customfields import (
    _count_and_display,
    _is_badtype,
    _pks_and_display,
    cleanup_custom_field_data,
    delete_custom_field_data,
    provision_field,
    update_custom_field_choice_data,
)
from nautobot.extras.models import ComputedField, CustomField, CustomFieldChoice, Role, Status
from nautobot.extras.signals import handle_cf_removed_obj_types
from nautobot.users.models import ObjectPermission
from nautobot.virtualization.models import VirtualMachine

SIMPLE_FIELDS_DATA = (
    {
        "field_type": CustomFieldTypeChoices.TYPE_TEXT,
        "field_value": "Foobar!",
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_INTEGER,
        "field_value": 0,
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_INTEGER,
        "field_value": 42,
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_BOOLEAN,
        "field_value": True,
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_BOOLEAN,
        "field_value": False,
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_DATE,
        "field_value": "2016-06-23",
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_DATETIME,
        "field_value": "2016-06-23T12:00:00Z",
        "empty_value": None,
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_URL,
        "field_value": "http://example.com/",
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_MARKDOWN,
        "field_value": "### Hello world!\n\n- Item 1\n- Item 2\n- Item 3",
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_JSON,
        "field_value": {"dict_key": "key value"},
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_JSON,
        "field_value": ["a", "list"],
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_JSON,
        "field_value": "A string",
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_JSON,
        "field_value": None,
        "empty_value": "",
    },
)

ALL_FIELDS_DATA = (
    *SIMPLE_FIELDS_DATA,
    {
        "field_type": CustomFieldTypeChoices.TYPE_SELECT,
        "field_value": "Select one",
        "empty_value": "",
    },
    {
        "field_type": CustomFieldTypeChoices.TYPE_MULTISELECT,
        "field_value": ["Select one", "Select two"],
        "empty_value": "",
    },
)


# A pattern that backtracks catastrophically, paired with a subject that can never match it. Wide
# alternation rather than a nested quantifier, because the `regex` module optimizes the classic
# `((((a*)*)*)*)*` form away. Short enough to satisfy the 500-character `validation_regex` limit and
# to compile under stdlib `re`, so the custom field saves normally and only matching is affected.
REDOS_PATTERN = "(a|a|a|a|a)+$"
REDOS_SUBJECT = "a" * 20 + "X"


# TODO: this needs to be both a BaseModelTestCase (as it tests the model class) and a (views) TestCase,
#       (due to the test_multi_select_field_value_after_bulk_update() test).
#       At some point we should probably split this into separate classes.
@tag("example_app")
class CustomFieldTest(ModelTestCases.BaseModelTestCase, TestCase):
    model = CustomField

    def setUp(self):
        super().setUp()
        location_status = Status.objects.get_for_model(Location).first()
        lt = LocationType.objects.get(name="Campus")
        Location.objects.create(name="Location A", status=location_status, location_type=lt)
        Location.objects.create(name="Location B", status=location_status, location_type=lt)
        Location.objects.create(name="Location C", status=location_status, location_type=lt)

    def test_immutable_fields(self):
        """Some fields may not be changed once set, due to the potential for complex downstream effects."""
        instance = CustomField(
            label="Custom Field",
            key="custom_field",
            type=CustomFieldTypeChoices.TYPE_TEXT,
        )
        instance.validated_save()

        instance.refresh_from_db()
        instance.key = "custom_field_2"
        with self.assertRaisesRegex(ValidationError, "Key cannot be changed once created"):
            instance.validated_save()

        instance.refresh_from_db()
        instance.type = CustomFieldTypeChoices.TYPE_SELECT
        with self.assertRaisesRegex(ValidationError, "Type cannot be changed once created"):
            instance.validated_save()

    def test_simple_fields(self):
        obj_type = ContentType.objects.get_for_model(Location)

        for data in SIMPLE_FIELDS_DATA:
            cf = CustomField(type=data["field_type"], label="My Field", required=False)
            cf.save()  # not validated_save this time, as we're testing backwards-compatibility
            cf.content_types.set([obj_type])
            # Assert that key was auto-populated correctly
            cf.refresh_from_db()
            self.assertEqual(cf.key, slugify_dashes_to_underscores(cf.label))

            # Assign a value to the first Location
            location = Location.objects.get(name="Location A")
            location.cf[cf.key] = data["field_value"]
            location.validated_save()

            # Retrieve the stored value
            location.refresh_from_db()
            self.assertEqual(location.cf[cf.key], data["field_value"])

            # Delete the stored value
            location.cf.pop(cf.key)
            location.save()
            location.refresh_from_db()
            self.assertIsNone(location.cf.get(cf.key))

            # Delete the custom field
            cf.delete()

    def test_select_field(self):
        obj_type = ContentType.objects.get_for_model(Location)

        # Create a custom field
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="My Field",
            required=False,
        )
        cf.save()
        cf.content_types.set([obj_type])

        CustomFieldChoice.objects.create(custom_field=cf, value="Option A", weight=100)
        self.assertEqual(["Option A"], cf.choices)
        CustomFieldChoice.objects.create(custom_field=cf, value="Option B", weight=200)
        self.assertEqual(["Option A", "Option B"], cf.choices)
        CustomFieldChoice.objects.create(custom_field=cf, value="Option C", weight=300)
        self.assertEqual(["Option A", "Option B", "Option C"], cf.choices)
        with self.assertNumQueries(0):  # verify caching
            self.assertEqual(["Option A", "Option B", "Option C"], cf.choices)

        # Assign a value to the first Location
        location = Location.objects.get(name="Location A")
        location.cf[cf.key] = "Option A"
        location.validated_save()

        # Retrieve the stored value
        location.refresh_from_db()
        self.assertEqual(location.cf[cf.key], "Option A")

        # Delete the stored value
        location.cf.pop(cf.key)
        location.save()
        location.refresh_from_db()
        self.assertIsNone(location.cf.get(cf.key))

        # Delete the custom field
        cf.delete()

    def test_multi_select_field(self):
        obj_type = ContentType.objects.get_for_model(Location)

        # Create a custom field
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            label="My Field",
            required=False,
        )
        cf.save()
        cf.content_types.set([obj_type])

        CustomFieldChoice.objects.create(custom_field=cf, value="Option A", weight=100)
        self.assertEqual(["Option A"], cf.choices)
        CustomFieldChoice.objects.create(custom_field=cf, value="Option B", weight=200)
        self.assertEqual(["Option A", "Option B"], cf.choices)
        CustomFieldChoice.objects.create(custom_field=cf, value="Option C", weight=300)
        self.assertEqual(["Option A", "Option B", "Option C"], cf.choices)
        with self.assertNumQueries(0):  # verify caching
            self.assertEqual(["Option A", "Option B", "Option C"], cf.choices)

        # Assign a value to the first Location
        location = Location.objects.get(name="Location A")
        location.cf[cf.key] = ["Option A", "Option B"]
        location.validated_save()

        # Retrieve the stored value
        location.refresh_from_db()
        self.assertEqual(location.cf[cf.key], ["Option A", "Option B"])

        # Delete the stored value
        location.cf.pop(cf.key)
        location.save()
        location.refresh_from_db()
        self.assertIsNone(location.cf.get(cf.key))

        # Delete the custom field
        cf.delete()

    def test_multi_select_field_value_after_bulk_update(self):
        obj_type = ContentType.objects.get_for_model(Location)

        # Create a custom field
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            label="My Field",
            required=False,
        )
        cf.save()
        cf.content_types.set([obj_type])
        CustomFieldChoice.objects.create(custom_field=cf, value="Option A")
        CustomFieldChoice.objects.create(custom_field=cf, value="Option B")
        CustomFieldChoice.objects.create(custom_field=cf, value="Option C")
        cf.validated_save()

        # Assign values to all locations
        locations = Location.objects.all()
        for location in locations:
            location.cf[cf.key] = ["Option A", "Option B", "Option C"]
            location.validated_save()

            # Retrieve the stored value
            location.refresh_from_db()
            self.assertEqual(location.cf[cf.key], ["Option A", "Option B", "Option C"])

        pk_list = list(Location.objects.values_list("pk", flat=True))
        data = {
            "pk": pk_list,
            "_apply": True,  # Form button
        }
        # set my_field to [] to emulate form submission when the user does not make any changes to the multiselect cf.
        bulk_edit_data = {
            cf.add_prefix_to_cf_key(): [],
        }
        # Append the form data to the request
        data.update(post_data(bulk_edit_data))
        # Assign model-level permission
        obj_perm = ObjectPermission(
            name="Test permission",
            actions=["view", "change"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Location))

        # Try POST with model-level permission
        bulk_edit_url = reverse("dcim:location_bulk_edit")
        self.assertHttpStatus(self.client.post(bulk_edit_url, data), 302)

        # Assert the values are unchanged after bulk edit
        for location in locations:
            location.refresh_from_db()
            self.assertEqual(location.cf[cf.key], ["Option A", "Option B", "Option C"])

        cf.delete()

    def test_text_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)

        # Create a custom field
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="My Text Field",
            required=False,
        )
        cf.save()
        cf.content_types.set([obj_type])

        # Assign a disallowed value (list) to the first Location
        location = Location.objects.get(name="Location A")
        location.cf[cf.key] = ["I", "am", "a", "list"]
        with self.assertRaisesRegex(ValidationError, "Value must be a string"):
            location.validated_save()

        # Assign another disallowed value (int) to the first Location
        location.cf[cf.key] = 2
        with self.assertRaisesRegex(ValidationError, "Value must be a string"):
            location.validated_save()

        # Assign another disallowed value (bool) to the first Location
        location.cf[cf.key] = True
        with self.assertRaisesRegex(ValidationError, "Value must be a string"):
            location.validated_save()

        # Delete the stored value
        location.cf.pop(cf.key)
        location.save()
        location.refresh_from_db()
        self.assertIsNone(location.cf.get(cf.key))

        # Delete the custom field
        cf.delete()

    def test_datetime_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)

        # Create a custom field
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_DATETIME,
            label="My Datetime Field",
            required=False,
        )
        cf.save()
        cf.content_types.set([obj_type])

        location = Location.objects.get(name="Location A")

        # Assign a disallowed value (invalid ISO 8601 string) to the Location
        location.cf[cf.key] = "2020/01/01 12:00:00"
        with self.assertRaisesRegex(ValidationError, "DateTime values must be in ISO 8601 format."):
            location.validated_save()

        # Test non-UTC timezone-aware value (should be normalized to UTC)
        location.cf[cf.key] = "2020-01-01T12:00:00+04:00"
        location.validated_save()
        location.refresh_from_db()
        self.assertEqual(location.cf[cf.key], "2020-01-01T08:00:00Z")

        # Delete the custom field
        cf.delete()

    def test_regex_validation(self):
        obj_type = ContentType.objects.get_for_model(Location)

        for cf_type in CustomFieldTypeChoices.REGEX_TYPES:
            # validation for select and multi-select are performed on the CustomFieldChoice model
            if "select" in cf_type:
                continue

            # Create a custom field
            cf = CustomField(
                type=cf_type,
                label=f"cf_test_{cf_type}",
                required=False,
                validation_regex="A.C[01]x?",
            )
            cf.save()
            cf.content_types.set([obj_type])

            # Assign values to the first Location
            location = Location.objects.first()

            non_matching_values = ["abc1", "AC1", "00AbC", "abc1x", "00abc1x00"]
            error_message = f"Value must match regex '{cf.validation_regex}'"
            for value in non_matching_values:
                with self.subTest(cf_type=cf_type, value=value):
                    with self.assertRaisesMessage(ValidationError, error_message):
                        location.cf[cf.key] = value
                        location.validated_save()

            matching_values = ["ABC1", "00AbC0", "00ABC0x00"]
            for value in matching_values:
                with self.subTest(cf_type=cf_type, value=value):
                    location.cf[cf.key] = value
                    location.validated_save()

            # Delete the custom field
            cf.delete()

    def test_regex_validation_is_time_bounded(self):
        """A `validation_regex` that backtracks catastrophically must reject the value, not hang."""
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="cf_test_redos",
            required=False,
            validation_regex=REDOS_PATTERN,
        )
        cf.save()
        cf.content_types.set([obj_type])

        location = Location.objects.first()
        location.cf[cf.key] = REDOS_SUBJECT
        with self.assertRaisesMessage(ValidationError, "catastrophic backtracking"):
            location.validated_save()

    def test_url_scheme_validation(self):
        """A URL custom field value must use a scheme in `ALLOWED_URL_SCHEMES` or be relative."""
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(type=CustomFieldTypeChoices.TYPE_URL, label="cf_test_url_scheme", required=False)
        cf.validated_save()
        cf.content_types.set([obj_type])
        location = Location.objects.first()

        for value in ["javascript:alert(1)", "  JavaScript:alert(1)", "data:text/html,hello"]:
            with self.subTest(value=value):
                location.cf[cf.key] = value
                with self.assertRaisesMessage(ValidationError, "URL scheme"):
                    location.validated_save()

        for value in ["https://example.com/", "ssh://host.example.com", "/dcim/locations/", "mailto:a@example.com"]:
            with self.subTest(value=value):
                location.cf[cf.key] = value
                location.validated_save()
                location.refresh_from_db()
                self.assertEqual(location.cf[cf.key], value)

    def test_url_scheme_validation_of_default(self):
        """A URL custom field cannot be given a default value with a disallowed scheme."""
        cf = CustomField(type=CustomFieldTypeChoices.TYPE_URL, label="cf_test_url_default", default="javascript:1")
        with self.assertRaisesMessage(ValidationError, "URL scheme"):
            cf.validated_save()

    def test_json_regex_validation_is_time_bounded(self):
        """The JSON branch serializes the value before matching, and must be bounded too."""
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_JSON,
            label="cf_test_redos_json",
            required=False,
            validation_regex=REDOS_PATTERN,
        )
        cf.save()
        cf.content_types.set([obj_type])

        location = Location.objects.first()
        location.cf[cf.key] = REDOS_SUBJECT
        with self.assertRaisesMessage(ValidationError, "catastrophic backtracking"):
            location.validated_save()

    def test_form_field_regex_validation_is_time_bounded(self):
        """The generated form field validates with the same pattern, via its own validator."""
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="cf_test_redos_form",
            required=False,
            validation_regex=REDOS_PATTERN,
        )
        cf.save()

        with self.assertRaisesMessage(ValidationError, "catastrophic backtracking"):
            cf.to_form_field().clean(REDOS_SUBJECT)

    def test_to_filter_field(self):
        with self.subTest("Assert CustomField Select Type renders the correct filter form field and widget"):
            # Assert a Select Choice Field
            ct = ContentType.objects.get_for_model(Device)
            custom_field_select = CustomField(
                type=CustomFieldTypeChoices.TYPE_SELECT,
                label="Select Field",
            )
            custom_field_select.save()
            custom_field_select.content_types.set([ct])
            CustomFieldChoice.objects.create(custom_field=custom_field_select, value="Foo")
            CustomFieldChoice.objects.create(custom_field=custom_field_select, value="Bar")
            CustomFieldChoice.objects.create(custom_field=custom_field_select, value="Baz")
            filter_field = custom_field_select.to_filter_form_field()
            self.assertIsInstance(filter_field, ChoiceField)
            self.assertIsInstance(filter_field.widget, StaticSelect2)
            self.assertEqual(filter_field.widget.choices, [("Bar", "Bar"), ("Baz", "Baz"), ("Foo", "Foo")])
            # Assert Choice Custom Field with lookup-expr other than exact returns a
            filter_field_with_lookup_expr = custom_field_select.to_filter_form_field(lookup_expr="icontains")
            self.assertIsInstance(filter_field_with_lookup_expr, ChoiceField)
            self.assertIsInstance(filter_field_with_lookup_expr.widget, MultiValueCharInput)

        with self.subTest("Assert CustomField Integer Type renders the correct filter form field and widget"):
            custom_field_integer = CustomField(
                type=CustomFieldTypeChoices.TYPE_INTEGER,
                label="integer_field",
            )
            custom_field_integer.save()
            custom_field_integer.content_types.set([ct])
            filter_field = custom_field_integer.to_filter_form_field()
            self.assertIsInstance(filter_field, IntegerField)
            self.assertIsInstance(filter_field.widget, NumberInput)

    def test_scope_filter(self):
        obj_type = ContentType.objects.get_for_model(Location)

        location_in_scope = Location.objects.get(name="Location A")
        location_out_of_scope = Location.objects.get(name="Location B")

        for data in ALL_FIELDS_DATA:
            cf = CustomField(
                type=data["field_type"],
                label=f"Location-Custom-Field-{data['field_type']!s}",
                required=False,
                scope_filter={"name": ["Location A"]},
            )
            cf.validated_save()
            cf.content_types.set([obj_type])

        self.add_permissions("dcim.view_location")
        url = reverse("dcim:location", kwargs={"pk": location_in_scope.pk})
        response = self.client.get(url)
        self.assertBodyContains(response, '<span title="">Location-Custom-Field', count=len(ALL_FIELDS_DATA))

        url = reverse("dcim:location", kwargs={"pk": location_out_of_scope.pk})
        response = self.client.get(url)
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn(
            '<span title="">Location-Custom-Field',
            response_raw_content,
        )

    def test_scope_filter_with_invalid_data_stored(self):
        obj_type = ContentType.objects.get_for_model(Location)
        location = Location.objects.get(name="Location A")
        expected_warning = "WARNING:nautobot.extras.models.customfields:Custom field Location-Custom-Field-Invalid-Scope-Filter has `scope_filter` set, but stored data is not valid: * asn\n  * Enter a whole number."

        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="Location-Custom-Field-Invalid-Scope-Filter",
            required=False,
            scope_filter={"asn": ["invalid value"]},
        )
        cf.validated_save()
        cf.content_types.set([obj_type])

        with self.assertLogs("nautobot.extras.models.customfields", level="WARNING") as cm:
            should_render = cf.should_render(location)

        self.assertTrue(should_render)
        self.assertEqual(cm.output, [expected_warning])

    @mock.patch("nautobot.extras.models.customfields.get_filterset_for_model", return_value=None)
    def test_scope_filter_for_model_without_filterset(self, _):
        obj_type = ContentType.objects.get_for_model(Location)
        location = Location.objects.get(name="Location A")
        expected_warning = "WARNING:nautobot.extras.models.customfields:Custom field Location-Custom-Field-Without-Filterset has `scope_filter` set, but there is no `filterset_class` for dcim.Location"

        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="Location-Custom-Field-Without-Filterset",
            required=False,
            scope_filter={"name": ["Location A"]},
        )
        cf.validated_save()
        cf.content_types.set([obj_type])

        with self.assertLogs("nautobot.extras.models.customfields", level="WARNING") as cm:
            should_render = cf.should_render(location)

        self.assertTrue(should_render)
        self.assertEqual(cm.output, [expected_warning])

    def test_set_scope_filter_invalid_form_raises_validation_error(self):
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(label="Test CF", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.validated_save()
        cf.content_types.set([obj_type])

        with self.assertRaises(ValidationError) as cm:
            cf.set_scope_filter({"asn": "invalid str"})

        self.assertEqual(cm.exception.message_dict, {"asn": ["Enter a whole number."]})

    def test_set_scope_filter_drops_empty_values(self):
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(label="Test CF", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.validated_save()
        cf.content_types.set([obj_type])

        cf.set_scope_filter(
            {
                "name": "",
                "asn": None,
                "tags": [],
                "contacts": (),
            }
        )

        self.assertEqual(cf.scope_filter, {})

    def test_set_scope_filter_model_choice_stores_pk(self):
        obj_type = ContentType.objects.get_for_model(Location)

        location_a = Location.objects.get(name="Location A")
        location_b = Location.objects.get(name="Location B")

        cf = CustomField(label="Test CF", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.validated_save()
        cf.content_types.set([obj_type])

        cf.set_scope_filter({"parent": [location_a, location_b]})

        self.assertEqual(cf.scope_filter, {"parent": ["Location A", "Location B"]})

    def test_set_scope_filter_content_types_scopes_field_to_matching_roles(self):
        device_ct = ContentType.objects.get_for_model(Device)
        rack_ct = ContentType.objects.get_for_model(Rack)
        device_role = Role.objects.create(name="Scope Filter Device Role")
        device_role.content_types.set([device_ct])
        rack_role = Role.objects.create(name="Scope Filter Rack Role")
        rack_role.content_types.set([rack_ct])

        cf = CustomField(label="Role Scoped CF", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.validated_save()
        cf.content_types.set([ContentType.objects.get_for_model(Role)])

        cf.set_scope_filter({"content_types": ["dcim.device"]})
        cf.validated_save()

        self.assertEqual(cf.scope_filter, {"content_types": ["dcim.device"]})
        self.assertTrue(cf.should_render(device_role))
        self.assertFalse(cf.should_render(rack_role))

    def test_set_scope_filter_overrides_previous_value(self):
        obj_type = ContentType.objects.get_for_model(Location)

        cf = CustomField(label="Test CF", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.validated_save()
        cf.content_types.set([obj_type])

        cf.scope_filter = {"name": ["Old Value"]}

        cf.set_scope_filter({"asn": [123]})

        self.assertEqual(cf.scope_filter, {"asn": [123]})

    def test_all_custom_field_types_are_tested(self):
        """Ensure every CustomFieldTypeChoices value is covered by field test data."""

        tested_fields = {entry["field_type"] for entry in ALL_FIELDS_DATA}
        defined_field_types = {choice for choice, _ in CustomFieldTypeChoices.CHOICES}

        missing = defined_field_types - tested_fields

        self.assertEqual(
            missing,
            set(),
            f"The following CustomFieldTypeChoices are missing test coverage: {sorted(missing)}",
        )

    def test_scope_filter_prefixed_return_prefixed_data(self):
        obj_type = ContentType.objects.get_for_model(Location)

        cf = CustomField(
            label="Test CF",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            scope_filter={"name": ["Test name"], "location": ["Test location"]},
        )
        cf.validated_save()
        cf.content_types.set([obj_type])

        expected_prefixed_data = {"scope-name": ["Test name"], "scope-location": ["Test location"]}
        prefixed = cf.scope_filter_prefixed
        self.assertEqual(prefixed, expected_prefixed_data)

    def test_validate_enforce_required(self):
        cf = CustomField(
            label="Test CF",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            required=True,
        )
        value = cf.validate("", enforce_required=False)
        self.assertEqual(value, "")

        with self.assertRaisesRegex(ValidationError, "Required field cannot be empty."):
            cf.validate("", enforce_required=True)

    def test_scope_filter_and_required_cant_be_set_both(self):
        """
        Test if validation works properly and setting both required=True and scope filter is blocked.
        """
        cf = CustomField(
            label="Test transitioning",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            required=True,
            scope_filter={"description__ic": "in-scope"},
        )

        with self.assertRaisesRegex(ValidationError, "Scope filter can't be set, if field is required."):
            cf.validated_save()

        cf.required = False
        cf.validated_save()

        self.assertEqual(cf.scope_filter, {"description__ic": "in-scope"})
        self.assertEqual(cf.required, False)

        cf.required = True
        cf.scope_filter = {}
        cf.validated_save()

        self.assertEqual(cf.scope_filter, {})
        self.assertEqual(cf.required, True)


@tag("example_app")
class CustomFieldManagerTest(TestCase):
    def setUp(self):
        self.content_type = ContentType.objects.get_for_model(Location)
        custom_field = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="Text Field",
            default="foo",
            filter_logic=CustomFieldFilterLogicChoices.FILTER_DISABLED,
        )
        custom_field.save()
        custom_field.content_types.set([self.content_type])

    def test_get_for_model(self):
        self.assertEqual(CustomField.objects.get_for_model(Location).count(), 2)
        self.assertEqual(CustomField.objects.get_for_model(VirtualMachine).count(), 0)
        self.assertEqual(len(CustomField.objects.get_for_model(Location, get_queryset=False)), 2)
        self.assertEqual(len(CustomField.objects.get_for_model(VirtualMachine, get_queryset=False)), 0)

    def test_get_for_model_caching_and_cache_invalidation(self):
        """Test that the cache is used and is properly invalidated when CustomFields are created or deleted."""
        # Assert that the cache is used when calling get_for_model a second time
        CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that different values of exclude_filter_disabled are cached separately
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(Location, exclude_filter_disabled=True)
        with self.assertNumQueries(0):
            qs = CustomField.objects.get_for_model(Location, exclude_filter_disabled=True)
        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, exclude_filter_disabled=True, get_queryset=False)
        with self.assertNumQueries(0):
            CustomField.objects.get_for_model(Location)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(1, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that different models are cached separately
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(VirtualMachine)
        with self.assertNumQueries(0):
            CustomField.objects.get_for_model(VirtualMachine)
        with self.assertNumQueries(0):
            CustomField.objects.get_for_model(Location)

        # Assert that the cache is invalidated on object save
        custom_field = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Test CF1", default="foo")
        custom_field.save()
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            CustomField.objects.get_for_model(Location)

        # Assert that the cache is invalidated when adding a CustomField.content_types m2m relationship
        custom_field.content_types.set([self.content_type])
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(3, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that the cache is invalidated when removing a CustomField.content_types m2m relationship
        custom_field.content_types.set([])
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(2, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that the cache is invalidated on object delete
        custom_field.delete()
        with self.assertNumQueries(1):
            CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = CustomField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(2, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

    def test_populate_list_caches(self):
        """
        `populate_list_caches()` should correctly pre-warm the `get_for_model(..., get_queryset=False)` cache for
        both `exclude_filter_disabled=False` (the default) and `exclude_filter_disabled=True`, so that a
        subsequent call for either variant is served entirely from cache with no additional queries.
        """
        CustomField.objects.populate_list_caches()

        with self.assertNumQueries(0):
            listing = CustomField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(listing, list)
        self.assertEqual(2, len(listing))

        with self.assertNumQueries(0):
            filtered_listing = CustomField.objects.get_for_model(
                Location, exclude_filter_disabled=True, get_queryset=False
            )
        self.assertIsInstance(filtered_listing, list)
        self.assertEqual(1, len(filtered_listing))

        with self.assertNumQueries(0):
            keys = CustomField.objects.keys_for_model(Location)
        self.assertEqual(2, len(keys))

    def test_get_for_model_and_keys_for_model_reduce_redis_lookups_within_request_cache(self):
        """
        Repeated calls to get_for_model()/keys_for_model() for the same model should not each round-trip to Redis
        when performed within a single `request_cache()` scope (e.g. a single API request), since the underlying
        data cannot change mid-request. This mirrors the real-world N+1 pattern seen when the REST API's `depth`
        parameter causes the same CustomField definitions to be looked up once per serialized related object.
        """
        # Warm the shared (Redis) cache outside of any request_cache() scope.
        CustomField.objects.get_for_model(Location)
        CustomField.objects.keys_for_model(Location)

        with mock.patch.object(cache, "get", wraps=cache.get) as mock_cache_get:
            with request_cache():
                for _ in range(10):
                    CustomField.objects.get_for_model(Location)
                    CustomField.objects.get_for_model(Location, get_queryset=False)
                    CustomField.objects.keys_for_model(Location)

        # Only the first lookup of each distinct cache key should need to hit Redis; the rest should be served
        # from the request-scoped local cache.
        self.assertLessEqual(mock_cache_get.call_count, 3)

    def test_request_cache_does_not_leak_between_requests(self):
        """A request_cache() scope should not serve stale data left over from a previous, now-closed scope."""
        with request_cache():
            CustomField.objects.get_for_model(Location)

        # Simulate a schema change performed by another request/process without going through this process's
        # own `request_cache()` scope (which would normally invalidate the shared cache, not the local one).
        custom_field = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Test CF Leak Check", default="foo")
        custom_field.save()
        custom_field.content_types.set([self.content_type])

        with request_cache():
            listing = list(CustomField.objects.get_for_model(Location, get_queryset=False))
        self.assertIn(custom_field.key, [cf.key for cf in listing])


class ComputedFieldManagerTestCase(TestCase):
    def setUp(self):
        self.content_type = ContentType.objects.get_for_model(Location)
        ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="computed_field_one",
            label="Computed Field One",
            template="{{ obj.name }} is the name of this location.",
            fallback_value="An error occurred while rendering this template.",
            weight=100,
        )

    def test_get_for_model(self):
        self.assertEqual(ComputedField.objects.get_for_model(Location).count(), 1)
        self.assertEqual(ComputedField.objects.get_for_model(VirtualMachine).count(), 0)
        self.assertEqual(len(ComputedField.objects.get_for_model(Location, get_queryset=False)), 1)
        self.assertEqual(len(ComputedField.objects.get_for_model(VirtualMachine, get_queryset=False)), 0)

    def test_get_for_model_caching_and_cache_invalidation(self):
        # Assert that the cache is used when calling get_for_model a second time
        ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = ComputedField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(1, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that different models are cached separately
        with self.assertNumQueries(1):
            ComputedField.objects.get_for_model(VirtualMachine)
        with self.assertNumQueries(0):
            ComputedField.objects.get_for_model(VirtualMachine)
        with self.assertNumQueries(0):
            ComputedField.objects.get_for_model(Location)

        # Assert that the cache is invalidated on object save
        computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="computed_field_two",
            label="Computed Field Two",
            template="{{ obj.name }} is still jthe name of this location.",
            fallback_value="An error occurred while rendering this template.",
            weight=200,
        )
        with self.assertNumQueries(1):
            ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = ComputedField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(2, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)

        # Assert that the cache is invalided on object delete
        computed_field.delete()
        with self.assertNumQueries(1):
            ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            qs = ComputedField.objects.get_for_model(Location)
        with self.assertNumQueries(0):
            listing = ComputedField.objects.get_for_model(Location, get_queryset=False)
        self.assertIsInstance(qs, QuerySet)
        self.assertIsInstance(listing, list)
        self.assertEqual(1, len(listing))
        self.assertQuerySetEqualAndNotEmpty(qs, listing)


@tag("example_app")
class CustomFieldDataAPITest(APITestCase):
    """
    Check that object representations in the REST API include their custom field data.

    For tests of the api/extras/custom-fields/ REST API endpoint itself, see test_api.py.
    """

    user_permissions = (
        "dcim.add_location",
        "dcim.change_location",
        "dcim.view_location",
        "dcim.view_locationtype",
        "extras.view_status",
        "extras.view_customfield",
    )

    def setUp(self):
        super().setUp()
        content_type = ContentType.objects.get_for_model(Location)

        # Text custom field
        self.cf_text = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT, label="Text Field", key="text_cf", default="FOO"
        )
        self.cf_text.validated_save()
        self.cf_text.content_types.set([content_type])

        # Integer custom field
        self.cf_integer = CustomField(
            type=CustomFieldTypeChoices.TYPE_INTEGER, label="Number Field", key="number_cf", default=12
        )
        self.cf_integer.validated_save()
        self.cf_integer.content_types.set([content_type])

        # Boolean custom field
        self.cf_boolean = CustomField(
            type=CustomFieldTypeChoices.TYPE_BOOLEAN,
            label="Boolean Field",
            key="boolean_cf",
            default=False,
        )
        self.cf_boolean.validated_save()
        self.cf_boolean.content_types.set([content_type])

        # Date custom field
        self.cf_date = CustomField(
            type=CustomFieldTypeChoices.TYPE_DATE,
            label="Date Field",
            key="date_cf",
            default="2020-01-01",
        )
        self.cf_date.validated_save()
        self.cf_date.content_types.set([content_type])

        # Datetime custom field
        self.cf_datetime = CustomField(
            type=CustomFieldTypeChoices.TYPE_DATETIME,
            label="Datetime Field",
            key="datetime_cf",
            default="2020-01-01T12:00:00Z",
        )
        self.cf_datetime.validated_save()
        self.cf_datetime.content_types.set([content_type])

        # URL custom field
        self.cf_url = CustomField(
            type=CustomFieldTypeChoices.TYPE_URL,
            label="URL Field",
            key="url_cf",
            default="http://example.com/1",
        )
        self.cf_url.validated_save()
        self.cf_url.content_types.set([content_type])

        # Select custom field
        self.cf_select = CustomField(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="Choice Field",
            key="choice_cf",
        )
        self.cf_select.validated_save()
        self.cf_select.content_types.set([content_type])
        CustomFieldChoice.objects.create(custom_field=self.cf_select, value="Foo")
        CustomFieldChoice.objects.create(custom_field=self.cf_select, value="Bar")
        CustomFieldChoice.objects.create(custom_field=self.cf_select, value="Baz")
        self.cf_select.default = "Foo"
        self.cf_select.validated_save()

        # Multi-select custom field
        self.cf_multi_select = CustomField(
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            label="Multiple Choice Field",
            key="multi_choice_cf",
        )
        self.cf_multi_select.validated_save()
        self.cf_multi_select.content_types.set([content_type])
        CustomFieldChoice.objects.create(custom_field=self.cf_multi_select, value="Foo")
        CustomFieldChoice.objects.create(custom_field=self.cf_multi_select, value="Bar")
        CustomFieldChoice.objects.create(custom_field=self.cf_multi_select, value="Baz")
        self.cf_multi_select.default = ["Foo", "Bar"]
        self.cf_multi_select.validated_save()

        # Markdown custom field
        self.cf_markdown = CustomField(
            type=CustomFieldTypeChoices.TYPE_MARKDOWN,
            label="Markdown Field",
            key="markdown_cf",
            default="# One\n\n## Two\n\n### Three",
        )
        self.cf_markdown.validated_save()
        self.cf_markdown.content_types.set([content_type])

        # JSON custom field
        self.cf_json = CustomField(
            type=CustomFieldTypeChoices.TYPE_JSON,
            label="JSON Field",
            key="json_cf",
            default={"dict": ["key1", "key2"]},
        )
        self.cf_json.validated_save()
        self.cf_json.content_types.set([content_type])

        self.all_cfs = [
            self.cf_text,
            self.cf_integer,
            self.cf_boolean,
            self.cf_date,
            self.cf_datetime,
            self.cf_url,
            self.cf_select,
            self.cf_multi_select,
            self.cf_markdown,
            self.cf_json,
        ]

        self.cf_plugin_field = CustomField.objects.get(key="example_app_auto_custom_field")
        self.all_cfs.append(self.cf_plugin_field)
        self.statuses = Status.objects.get_for_model(Location)

        # Create some locations
        self.lt = LocationType.objects.get(name="Campus")
        self.locations = (
            Location.objects.create(name="Location 1", status=self.statuses[0], location_type=self.lt),
            Location.objects.create(name="Location 2", status=self.statuses[0], location_type=self.lt),
        )

        # Assign custom field values for location 2
        self.locations[1]._custom_field_data = {
            self.cf_text.key: "bar",
            self.cf_integer.key: 456,
            self.cf_boolean.key: True,
            self.cf_date.key: "2020-01-02",
            self.cf_datetime.key: "2020-01-02T12:00:00Z",
            self.cf_url.key: "http://example.com/2",
            self.cf_select.key: "Bar",
            self.cf_multi_select.key: ["Bar", "Baz"],
            self.cf_markdown.key: "### Hello world!\n\n- Item 1\n- Item 2\n- Item 3",
            self.cf_json.key: {"hello": "world"},
        }
        self.locations[1]._custom_field_data[self.cf_plugin_field.key] = "Custom value"
        self.locations[1].validated_save()
        self.list_url = reverse("dcim-api:location-list")
        self.detail_url = reverse("dcim-api:location-detail", kwargs={"pk": self.locations[1].pk})

    def test_get_single_object_without_custom_field_data(self):
        """
        Validate that custom fields are present on an object even if it has no values defined.
        """
        url = reverse("dcim-api:location-detail", kwargs={"pk": self.locations[0].pk})

        response = self.client.get(url, **self.header)
        self.assertEqual(response.data["name"], self.locations[0].name)
        # A model directly instantiated via the ORM does NOT automatically receive custom field default values.
        # This is arguably a bug. See https://github.com/nautobot/nautobot/issues/3312 for details.
        expected_data = {cf.key: None for cf in self.all_cfs}
        self.assertEqual(response.data["custom_fields"], expected_data)

    def test_get_single_object_with_custom_field_data(self):
        """
        Validate that custom fields are present and correctly set for an object with values defined.
        """
        location2_cfvs = self.locations[1].cf
        response = self.client.get(self.detail_url, **self.header)
        self.assertEqual(response.data["name"], self.locations[1].name)
        for cf in self.all_cfs:
            self.assertIn(cf.key, response.data["custom_fields"])
            self.assertIn(cf.key, location2_cfvs)
            self.assertEqual(response.data["custom_fields"][cf.key], location2_cfvs[cf.key])

    def test_create_single_object_with_defaults(self):
        """
        Create a new location with no specified custom field values and check that it received the default values.
        """
        data = {
            "name": "Location 3",
            "location_type": self.lt.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

        # Validate response data
        response_cf = response.data["custom_fields"]
        for cf in self.all_cfs:
            self.assertIn(cf.key, response_cf)
            self.assertEqual(response_cf[cf.key], cf.default)

        # Validate database data
        location = Location.objects.get(pk=response.data["id"])
        for cf in self.all_cfs:
            self.assertIn(cf.key, location.cf)
            self.assertEqual(location.cf[cf.key], cf.default)

    def test_create_single_object_with_values(self):
        """
        Create a single new location with a value for each type of custom field.
        """
        data = {
            "name": "Location 3",
            "status": self.statuses[0].pk,
            "location_type": self.lt.pk,
            "custom_fields": {
                self.cf_text.key: "bar",
                self.cf_integer.key: 456,
                self.cf_boolean.key: True,
                self.cf_date.key: "2020-01-02",
                self.cf_datetime.key: "2020-01-02T12:00:00Z",
                self.cf_url.key: "http://example.com/2",
                self.cf_select.key: "Bar",
                self.cf_multi_select.key: ["Baz"],
                self.cf_markdown.key: "[hello](http://example.com)",
                self.cf_json.key: {"foo": "bar"},
            },
        }
        data["custom_fields"]["example_app_auto_custom_field"] = "Custom value"
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

        # Validate response data
        response_cf = response.data["custom_fields"]
        data_cf = data["custom_fields"]
        for cf in self.all_cfs:
            self.assertIn(cf.key, response_cf)
            self.assertIn(cf.key, data_cf)
            self.assertEqual(response_cf[cf.key], data_cf[cf.key])

        # Validate database data
        location = Location.objects.get(pk=response.data["id"])
        for cf in self.all_cfs:
            self.assertIn(cf.key, location.cf)
            self.assertEqual(location.cf[cf.key], data_cf[cf.key])

    def test_create_multiple_objects_with_defaults(self):
        """
        Create three news locations with no specified custom field values and check that each received
        the default custom field values.
        """
        data = (
            {
                "name": "Location 3",
                "location_type": self.lt.pk,
                "status": self.statuses[0].pk,
            },
            {
                "name": "Location 4",
                "location_type": self.lt.pk,
                "status": self.statuses[0].pk,
            },
            {
                "name": "Location 5",
                "location_type": self.lt.pk,
                "status": self.statuses[0].pk,
            },
        )
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), len(data))

        for i, _obj in enumerate(data):
            # Validate response data
            response_cf = response.data[i]["custom_fields"]
            for cf in self.all_cfs:
                self.assertIn(cf.key, response_cf)
                self.assertEqual(response_cf[cf.key], cf.default)

            # Validate database data
            location = Location.objects.get(pk=response.data[i]["id"])
            for cf in self.all_cfs:
                self.assertIn(cf.key, location.cf)
                self.assertEqual(location.cf[cf.key], cf.default)

    def test_create_multiple_objects_with_values(self):
        """
        Create a three new locations, each with custom fields defined.
        """
        custom_field_data = {
            self.cf_text.key: "bar",
            self.cf_integer.key: 456,
            self.cf_boolean.key: True,
            self.cf_date.key: "2020-01-02",
            self.cf_datetime.key: "2020-01-02T12:00:00Z",
            self.cf_url.key: "http://example.com/2",
            self.cf_select.key: "Bar",
            self.cf_multi_select.key: ["Foo", "Bar"],
            self.cf_markdown.key: "### Heading",
            self.cf_json.key: {"dict1": {"dict2": {}}},
        }
        self.cf_plugin_field = CustomField.objects.get(key="example_app_auto_custom_field")
        custom_field_data[self.cf_plugin_field.key] = "Custom Value"
        data = (
            {
                "name": "Location 3",
                "status": self.statuses.first().pk,
                "location_type": self.lt.pk,
                "custom_fields": custom_field_data,
            },
            {
                "name": "Location 4",
                "status": self.statuses.first().pk,
                "location_type": self.lt.pk,
                "custom_fields": custom_field_data,
            },
            {
                "name": "Location 5",
                "status": self.statuses.first().pk,
                "location_type": self.lt.pk,
                "custom_fields": custom_field_data,
            },
        )
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), len(data))

        for i, _obj in enumerate(data):
            # Validate response data
            response_cf = response.data[i]["custom_fields"]
            for cf in self.all_cfs:
                self.assertIn(cf.key, response_cf)
                self.assertIn(cf.key, custom_field_data)
                self.assertEqual(response_cf[cf.key], custom_field_data[cf.key])

            # Validate database data
            location = Location.objects.get(pk=response.data[i]["id"])
            for cf in self.all_cfs:
                self.assertIn(cf.key, location.cf)
                self.assertEqual(location.cf[cf.key], custom_field_data[cf.key])

    def test_update_single_object_with_values(self):
        """
        Update an object with existing custom field values. Ensure that only the updated custom field values are
        modified.
        """
        location = self.locations[1]
        original_cfvs = {**location.cf}
        data = {
            "custom_fields": {
                self.cf_text.key: "ABCD",
                self.cf_integer.key: 1234,
            },
        }
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        # Validate response data
        response_cf = response.data["custom_fields"]
        for cf in self.all_cfs:
            if cf.key in data["custom_fields"]:
                self.assertEqual(response_cf[cf.key], data["custom_fields"][cf.key])
            else:
                self.assertEqual(response_cf[cf.key], original_cfvs[cf.key])

        # Validate database data
        location.refresh_from_db()
        for cf in self.all_cfs:
            if cf.key in data["custom_fields"]:
                self.assertEqual(location.cf[cf.key], data["custom_fields"][cf.key])
            else:
                self.assertEqual(location.cf[cf.key], original_cfvs[cf.key])

    def test_url_with_disallowed_scheme_is_rejected(self):
        """The REST API applies the same URL scheme allow-list as the UI form."""
        data = {"custom_fields": {self.cf_url.key: "javascript:alert(1)"}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.locations[1].refresh_from_db()
        self.assertEqual(self.locations[1].cf[self.cf_url.key], "http://example.com/2")

    def test_integer_minimum_maximum_values_validation(self):
        self.cf_integer.validation_minimum = 10
        self.cf_integer.validation_maximum = 20
        self.cf_integer.save()

        data = {"custom_fields": {self.cf_integer.key: 9}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_fields": {self.cf_integer.key: 21}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_fields": {self.cf_integer.key: 15}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_integer_bigint_values_of_custom_field_maximum_attribute(self):
        self.cf_integer.validation_maximum = 5000000000
        self.cf_integer.save()

        data = {"custom_fields": {self.cf_integer.key: 4294967294}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        data = {"custom_fields": {self.cf_integer.key: 5000000001}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_integer_bigint_values_of_custom_field_minimum_attribute(self):
        self.cf_integer.validation_minimum = -5000000000
        self.cf_integer.save()

        data = {"custom_fields": {self.cf_integer.key: -4294967294}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        data = {"custom_fields": {self.cf_integer.key: -5000000001}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_text_minimum_maximum_length_validation(self):
        # No minimum or maximum length by default
        data = {
            "custom_fields": {
                self.cf_text.key: "",
                self.cf_url.key: "",
                self.cf_json.key: "",
                self.cf_markdown.key: "",
            }
        }
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        data = {
            "custom_fields": {
                self.cf_text.key: "a" * 500,
                self.cf_url.key: "b" * 500,
                self.cf_json.key: "c" * 500,
                self.cf_markdown.key: "d" * 500,
            }
        }
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        for cf in [self.cf_text, self.cf_url, self.cf_json, self.cf_markdown]:
            if cf != self.cf_json:
                cf.validation_minimum = len(cf.default)
                invalid_value = cf.default[:-1]
            else:
                cf.validation_minimum = len(json.dumps(cf.default))
                invalid_value = {}
            cf.validated_save()

            try:
                invalid_data = {"custom_fields": {cf.key: invalid_value}}
                response = self.client.patch(self.detail_url, invalid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

                valid_data = {"custom_fields": {cf.key: cf.default}}
                response = self.client.patch(self.detail_url, valid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
            finally:
                cf.validation_minimum = None
                cf.validated_save()

        for cf in [self.cf_text, self.cf_url, self.cf_json, self.cf_markdown]:
            if cf != self.cf_json:
                cf.validation_maximum = len(cf.default)
                invalid_value = cf.default + "1"
            else:
                cf.validation_maximum = len(json.dumps(cf.default))
                invalid_value = json.dumps(cf.default) + "1"
            cf.validated_save()

            try:
                invalid_data = {"custom_fields": {cf.key: invalid_value}}
                response = self.client.patch(self.detail_url, invalid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

                valid_data = {"custom_fields": {cf.key: cf.default}}
                response = self.client.patch(self.detail_url, valid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
            finally:
                cf.validation_maximum = None
                cf.validated_save()

    def test_regex_validation(self):
        self.cf_text.validation_regex = r"^[A-Z]{3}$"  # Three uppercase letters
        self.cf_text.save()

        data = {"custom_fields": {self.cf_text.key: "ABC123"}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_fields": {self.cf_text.key: "abc"}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_fields": {self.cf_text.key: "ABC"}}
        response = self.client.patch(self.detail_url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_select_regex_validation(self):
        url = reverse("extras-api:customfieldchoice-list")
        self.add_permissions("extras.add_customfieldchoice")

        self.cf_select.validation_regex = r"^[A-Z]{3}$"  # Three uppercase letters
        self.cf_select.save()

        data = {"custom_field": self.cf_select.id, "value": "1234", "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_field": self.cf_select.id, "value": "abc", "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_field": self.cf_select.id, "value": "ABC", "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_select_minimum_maximum_validation(self):
        url = reverse("extras-api:customfieldchoice-list")
        self.add_permissions("extras.add_customfieldchoice")

        self.cf_select.validation_minimum = len(self.cf_select.default)
        self.cf_select.validation_maximum = len(self.cf_select.default)
        self.cf_select.save()

        data = {"custom_field": self.cf_select.id, "value": self.cf_select.default[:-1], "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_field": self.cf_select.id, "value": self.cf_select.default + "A", "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {"custom_field": self.cf_select.id, "value": "q" * len(self.cf_select.default), "weight": 100}
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_text_type_with_invalid_values(self):
        """
        Try and create a new location with an invalid value for a text type.
        """
        data = {
            "name": "Location 4",
            "status": self.statuses[0].pk,
            "location_type": self.lt.pk,
            "custom_fields": {
                self.cf_text.key: ["I", "am", "a", "disallowed", "type"],
            },
        }
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertContains(response, "Value must be a string", status_code=status.HTTP_400_BAD_REQUEST)

        data["custom_fields"].update({self.cf_text.key: 2})
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertContains(response, "Value must be a string", status_code=status.HTTP_400_BAD_REQUEST)

        data["custom_fields"].update({self.cf_text.key: True})
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertContains(response, "Value must be a string", status_code=status.HTTP_400_BAD_REQUEST)

    def test_create_without_required_field(self):
        self.cf_text.default = None
        self.cf_text.required = True
        self.cf_text.save()

        data = {
            "name": "Location N",
            "location_type": self.lt.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertContains(response, "Required field cannot be empty", status_code=status.HTTP_400_BAD_REQUEST)

        # Try in CSV format too
        csvdata = "\n".join(
            [
                "name,location_type,status",
                f"Location N,{self.lt.composite_key},{self.statuses[0].name}",
            ]
        )
        response = self.client.post(self.list_url, csvdata, content_type="text/csv", **self.header)
        self.assertContains(response, "Required field cannot be empty", status_code=status.HTTP_400_BAD_REQUEST)

    def test_create_invalid_select_choice(self):
        data = {
            "name": "Location N",
            "location_type": self.lt.pk,
            "status": self.statuses[0].pk,
            "custom_fields": {
                self.cf_select.key: "Frobozz",
            },
        }
        response = self.client.post(self.list_url, data, format="json", **self.header)
        self.assertContains(response, "Invalid choice", status_code=status.HTTP_400_BAD_REQUEST)

        # Try in CSV format too
        csvdata = "\n".join(
            [
                "name,location_type,status,cf_choice_cf",
                f"Location N,{self.lt.composite_key},{self.statuses[0].name},Frobozz",
            ]
        )
        response = self.client.post(self.list_url, csvdata, content_type="text/csv", **self.header)
        self.assertContains(response, "Invalid choice", status_code=status.HTTP_400_BAD_REQUEST)


class CustomFieldMultipartAPITest(APITestCase):
    """Regression tests for custom_fields on multipart/form-data upload endpoints (issue #9645)."""

    @classmethod
    def setUpTestData(cls):
        device_type_ct = ContentType.objects.get_for_model(DeviceType)
        cls.cf_text = CustomField(
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label="Multipart Example",
            key="multipart_example",
        )
        cls.cf_text.validated_save()
        cls.cf_text.content_types.set([device_type_ct])

        cls.manufacturer, _ = Manufacturer.objects.get_or_create(name="Multipart Test Manufacturer")
        cls.list_url = reverse("dcim-api:devicetype-list")

    def setUp(self):
        super().setUp()
        self.add_permissions(
            "dcim.add_devicetype",
            "dcim.view_devicetype",
            "dcim.change_devicetype",
            "dcim.view_manufacturer",
        )
        self.manufacturer, _ = Manufacturer.objects.get_or_create(name="Multipart Test Manufacturer")

    def _unique_model_name(self):
        return f"Multipart CF {uuid.uuid4()}"

    def _post_device_type(self, extra_fields):
        data = {
            "manufacturer": str(self.manufacturer.pk),
            "model": self._unique_model_name(),
            **extra_fields,
        }
        return self.client.post(self.list_url, data, format="multipart", **self.header)

    def test_multipart_custom_fields_json_string(self):
        response = self._post_device_type(
            {"custom_fields": json.dumps({self.cf_text.key: "hello"})},
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["custom_fields"][self.cf_text.key], "hello")

    def test_multipart_custom_fields_cf_prefix(self):
        response = self._post_device_type({f"cf_{self.cf_text.key}": "from-cf-prefix"})
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["custom_fields"][self.cf_text.key], "from-cf-prefix")

    def test_multipart_custom_fields_dotted_and_bracket_keys(self):
        response = self._post_device_type(
            {
                f"custom_fields.{self.cf_text.key}": "dotted",
            },
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["custom_fields"][self.cf_text.key], "dotted")

        response = self._post_device_type(
            {
                f"custom_fields[{self.cf_text.key}]": "bracketed",
            },
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["custom_fields"][self.cf_text.key], "bracketed")

    def test_multipart_invalid_custom_fields_json_returns_400(self):
        response = self._post_device_type({"custom_fields": "not-valid-json"})
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_multipart_patch_custom_fields_json_string(self):
        create_response = self._post_device_type({})
        self.assertHttpStatus(create_response, status.HTTP_201_CREATED)
        detail_url = reverse("dcim-api:devicetype-detail", kwargs={"pk": create_response.data["id"]})

        response = self.client.patch(
            detail_url,
            {"custom_fields": json.dumps({self.cf_text.key: "patched"})},
            format="multipart",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["custom_fields"][self.cf_text.key], "patched")


@tag("example_app")
class CustomFieldImportTest(TestCase):
    """
    Test importing object custom field data along with the object itself.
    """

    user_permissions = (
        "dcim.add_location",
        "dcim.view_location",
        "dcim.change_location",
        "dcim.add_locationtype",
        "dcim.change_locationtype",
        "dcim.view_locationtype",
        "extras.view_status",
    )

    @classmethod
    def setUpTestData(cls):
        custom_fields = (
            CustomField(label="Text", type=CustomFieldTypeChoices.TYPE_TEXT),
            CustomField(label="Integer", type=CustomFieldTypeChoices.TYPE_INTEGER),
            CustomField(label="Boolean", type=CustomFieldTypeChoices.TYPE_BOOLEAN),
            CustomField(label="Date", type=CustomFieldTypeChoices.TYPE_DATE),
            CustomField(label="Datetime", type=CustomFieldTypeChoices.TYPE_DATETIME),
            CustomField(label="URL", type=CustomFieldTypeChoices.TYPE_URL),
            CustomField(
                label="Select",
                type=CustomFieldTypeChoices.TYPE_SELECT,
            ),
            CustomField(
                label="Multiselect",
                type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            ),
        )
        for cf in custom_fields:
            cf.validated_save()
            cf.content_types.set([ContentType.objects.get_for_model(Location)])

        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Select"), value="Choice A")
        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Select"), value="Choice B")
        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Select"), value="Choice C")
        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Multiselect"), value="Choice A")
        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Multiselect"), value="Choice B")
        CustomFieldChoice.objects.create(custom_field=CustomField.objects.get(label="Multiselect"), value="Choice C")

    def test_import(self):
        """
        Import a Location in CSV format, including a value for each CustomField.
        """
        LocationType.objects.create(name="Test Root")
        location_status = Status.objects.get_for_model(Location).first()
        data = (
            [
                "name",
                "location_type",
                "status",
                "cf_text",
                "cf_integer",
                "cf_boolean",
                "cf_date",
                "cf_datetime",
                "cf_url",
                "cf_select",
                "cf_multiselect",
                "cf_example_app_auto_custom_field",
            ],
            [
                "Location 1",
                "Test Root",
                location_status.name,
                "ABC",
                "123",
                "True",
                "2020-01-01",
                "2020-01-01T12:00:00Z",
                "http://example.com/1",
                "Choice A",
                "Choice A",
                "Custom value",
            ],
            [
                "Location 2",
                "Test Root",
                location_status.name,
                "DEF",
                "456",
                "False",
                "2020-01-02",
                "2020-01-02T12:00:00Z",
                "http://example.com/2",
                "Choice B",
                '"Choice A,Choice B"',
                "Another custom value",
            ],
            ["Location 3", "Test Root", location_status.name, "", "", "", "", "", "", "", "", ""],
        )
        csv_data = "\n".join(",".join(row) for row in data)
        response = self.client.post(reverse("dcim:location_import"), {"csv_data": csv_data})
        self.assertEqual(response.status_code, 200)

        # Validate data for location 1
        try:
            location1 = Location.objects.get(name="Location 1")
        except Location.DoesNotExist:
            self.fail(extract_page_body(response.content.decode(response.charset)))
        self.assertEqual(len(location1.cf), 9)
        self.assertEqual(location1.cf["text"], "ABC")
        self.assertEqual(location1.cf["integer"], 123)
        self.assertEqual(location1.cf["boolean"], True)
        self.assertEqual(location1.cf["date"], "2020-01-01")
        self.assertEqual(location1.cf["datetime"], "2020-01-01T12:00:00Z")
        self.assertEqual(location1.cf["url"], "http://example.com/1")
        self.assertEqual(location1.cf["select"], "Choice A")
        self.assertEqual(location1.cf["multiselect"], ["Choice A"])
        self.assertEqual(location1.cf["example_app_auto_custom_field"], "Custom value")

        # Validate data for location 2
        location2 = Location.objects.get(name="Location 2")
        self.assertEqual(len(location2.cf), 9)
        self.assertEqual(location2.cf["text"], "DEF")
        self.assertEqual(location2.cf["integer"], 456)
        self.assertEqual(location2.cf["boolean"], False)
        self.assertEqual(location2.cf["date"], "2020-01-02")
        self.assertEqual(location2.cf["datetime"], "2020-01-02T12:00:00Z")
        self.assertEqual(location2.cf["url"], "http://example.com/2")
        self.assertEqual(location2.cf["select"], "Choice B")
        self.assertEqual(location2.cf["multiselect"], ["Choice A", "Choice B"])
        self.assertEqual(location2.cf["example_app_auto_custom_field"], "Another custom value")

        # No custom field data should be set for location 3
        location3 = Location.objects.get(name="Location 3")
        self.assertFalse(any(location3.cf.values()))


class CustomFieldModelTest(TestCase):
    """
    Test behavior of models that inherit from CustomFieldModel.
    """

    @classmethod
    def setUpTestData(cls):
        cf1 = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Foo")
        cf1.save()
        cf1.content_types.set([ContentType.objects.get_for_model(Location)])

        cf2 = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Bar")
        cf2.save()
        cf2.content_types.set([ContentType.objects.get_for_model(Rack)])
        cls.lt = LocationType.objects.get(name="Campus")

        cls.location_status = Status.objects.get_for_model(Location).first()
        cls.location1 = Location.objects.create(name="NYC", location_type=cls.lt, status=cls.location_status)
        cls.computed_field_one = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="computed_field_one",
            label="Computed Field One",
            template="{{ obj.name }} is the name of this location.",
            fallback_value="An error occurred while rendering this template.",
            weight=100,
        )
        # Field whose template will raise a TemplateError
        cls.bad_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="bad_computed_field",
            label="Bad Computed Field",
            template="{{ something_that_throws_an_err | not_a_real_filter }} bad data",
            fallback_value="This template has errored",
            weight=100,
        )
        # Field whose template will raise a TypeError
        cls.worse_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="worse_computed_field",
            label="Worse Computed Field",
            template="{{ obj.images | list }}",
            fallback_value="Another template error",
            weight=200,
        )
        cls.non_location_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Device),
            key="device_computed_field",
            label="Device Computed Field",
            template="Hello, world.",
            fallback_value="This template has errored",
            weight=100,
        )
        # Field whose template will return None, with fallback_value defaulting to empty string
        cls.bad_attribute_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="bad_attribute_computed_field",
            label="Bad Attribute Computed Field",
            template="{{ obj.location }}",
            weight=200,
        )

        location_status = Status.objects.get_for_model(Location).first()
        cls.location_a = Location.objects.create(name="Location A", status=location_status, location_type=cls.lt)
        cls.location_b = Location.objects.create(name="Location B", status=location_status, location_type=cls.lt)

    def test_custom_field_dict_population(self):
        """Test that custom_field_data is properly populated when no data is passed in."""
        label = "Custom Field"
        custom_field = CustomField.objects.create(
            label=label,
            key="custom_field",
            default="Default Value",
            type=CustomFieldTypeChoices.TYPE_TEXT,
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Provider)])

        provider = Provider.objects.create(name="Test")
        provider.validated_save()

        self.assertIn(
            "custom_field",
            provider._custom_field_data.keys(),
            "Custom fields aren't being set properly on a model on save.",
        )

    def test_custom_field_dict_population_null(self):
        """Test that custom_field_data is not populated when the default value is None."""
        label = "Custom Field"
        custom_field = CustomField.objects.create(
            label=label,
            key="custom_field",
            default=None,
            type=CustomFieldTypeChoices.TYPE_TEXT,
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Provider)])

        provider = Provider.objects.create(name="Test")
        provider.validated_save()

        self.assertNotIn(
            "custom_field",
            provider._custom_field_data.keys(),
            "Custom fields aren't being set properly on a model on save.",
        )

    def test_custom_field_required(self):
        """Test that omitting required custom fields raises a ValidationError."""
        label = "Custom Field"
        custom_field = CustomField.objects.create(
            label=label,
            key="custom_field",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            required=True,
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Provider)])

        provider = Provider.objects.create(name="Test")
        with self.assertRaisesRegex(ValidationError, "Missing required custom field 'custom_field'"):
            provider.validated_save()

    def test_custom_field_required_on_update(self):
        """Test that removing required custom fields and then updating an object raises a ValidationError."""
        label = "Custom Field"
        custom_field = CustomField.objects.create(
            label=label,
            key="custom_field",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            required=True,
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Provider)])

        provider = Provider.objects.create(name="Test", _custom_field_data={"custom_field": "Value"})
        provider.validated_save()
        provider._custom_field_data.pop("custom_field")
        with self.assertRaisesRegex(ValidationError, "Missing required custom field 'custom_field'"):
            provider.validated_save()

    def test_update_removed_custom_field(self):
        """Test that missing custom field keys are added on save."""
        label = "Custom Field"
        custom_field = CustomField.objects.create(
            label=label,
            key="custom_field",
            default="Default Value",
            type=CustomFieldTypeChoices.TYPE_TEXT,
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Provider)])

        # Explicitly there is no `validated_save` so the custom field is not populated
        provider = Provider.objects.create(name="Test")

        self.assertEqual(
            {}, provider._custom_field_data, "Custom field data was not empty despite clean not being called."
        )

        provider.validated_save()

        self.assertIn("custom_field", provider._custom_field_data.keys())

    def test_cf_data(self):
        """
        Check that custom field data is present on the instance immediately after being set and after being fetched
        from the database.
        """
        location = Location(name="Test Location", status=self.location_status, location_type=self.lt)

        # Check custom field data on new instance
        location.cf["foo"] = "abc"
        self.assertEqual(location.cf["foo"], "abc")

        # Check custom field data from database
        location.validated_save()
        location = Location.objects.get(name="Test Location")
        self.assertEqual(location.cf["foo"], "abc")

    def test_invalid_data(self):
        """
        Setting custom field data for a non-applicable (or non-existent) CustomField should log a warning.
        """
        location = Location(name="Test Location", location_type=self.lt)

        # Set custom field data
        location.cf["foo"] = "abc"
        location.cf["bar"] = "def"
        with self.assertLogs(level=logging.WARNING):
            location.clean()

        del location.cf["bar"]
        location.clean()

    def test_missing_required_field(self):
        """
        Check that a ValidationError is raised if any required custom fields are not present.
        """
        cf3 = CustomField(key="baz", type=CustomFieldTypeChoices.TYPE_TEXT, label="Baz", required=True)
        cf3.save()
        cf3.content_types.set([ContentType.objects.get_for_model(Location)])

        location = Location(name="Test Location", location_type=self.lt)

        # Set custom field data with a required field omitted
        location.cf["foo"] = "abc"
        with self.assertRaisesRegex(ValidationError, "Missing required custom field 'baz'"):
            location.clean()

        location.cf["baz"] = "def"
        location.clean()

    def test_clean_with_deleted_custom_field_data(self):
        """
        clean() should skip leftover data for a deleted custom field and log a warning, not raise a ValidationError.
        Valid data for the remaining custom fields should still pass validation and save.
        """
        cf_integer = CustomField.objects.create(
            key="remaining_integer", type=CustomFieldTypeChoices.TYPE_INTEGER, label="Remaining Integer"
        )
        cf_integer.content_types.set([ContentType.objects.get_for_model(Location)])

        location = Location(name="Test Location", status=self.location_status, location_type=self.lt)
        # Simulate leftover data from a custom field that was deleted before DeleteCustomFieldData cleaned it up
        location._custom_field_data["deleted_custom_field"] = "leftover value"
        location._custom_field_data["foo"] = "abc"
        location._custom_field_data["remaining_integer"] = 42
        self.assertFalse(CustomField.objects.filter(key="deleted_custom_field").exists())

        # clean() logs a warning that includes the unknown key and skips it. The valid values of the other custom
        # fields pass validation.
        with self.assertLogs("nautobot.extras.models.customfields", level="WARNING") as cm:
            location.full_clean()
        self.assertIn("deleted_custom_field", location._custom_field_data)
        expected = f"Unknown field key 'deleted_custom_field' in custom field data for {location} ({location.pk})."
        self.assertIn(f"WARNING:nautobot.extras.models.customfields:{expected}", cm.output)

        location.save()
        location.refresh_from_db()
        self.assertEqual(location._custom_field_data["deleted_custom_field"], "leftover value")
        self.assertEqual(location.cf["foo"], "abc")
        self.assertEqual(location.cf["remaining_integer"], 42)

    def test_clean_validates_remaining_fields_after_deleted_custom_field_data(self):
        """Skipping leftover data for a deleted custom field does not stop validation of the fields after it."""
        cf_integer = CustomField.objects.create(
            key="remaining_integer", type=CustomFieldTypeChoices.TYPE_INTEGER, label="Remaining Integer"
        )
        cf_integer.content_types.set([ContentType.objects.get_for_model(Location)])
        location = Location(name="Test Location", status=self.location_status, location_type=self.lt)
        # Put the unknown key first, so that clean() skips it before it validates the invalid value.
        location._custom_field_data = {"deleted_custom_field": "leftover value", "remaining_integer": "not an integer"}
        with self.assertLogs("nautobot.extras.models.customfields", level="WARNING"):
            with self.assertRaisesRegex(ValidationError, "Invalid value for custom field 'remaining_integer'"):
                location.full_clean()

    #
    # test computed field components
    #

    def test_get_computed_field_method(self):
        self.assertEqual(
            self.location1.get_computed_field("computed_field_one"),
            f"{self.location1.name} is the name of this location.",
        )

    def test_get_computed_field_method_render_false(self):
        self.assertEqual(
            self.location1.get_computed_field("computed_field_one", render=False), self.computed_field_one.template
        )

    def test_get_computed_fields_method(self):
        expected_renderings = {
            "computed_field_one": f"{self.location1.name} is the name of this location.",
            "bad_computed_field": self.bad_computed_field.fallback_value,
            "worse_computed_field": self.worse_computed_field.fallback_value,
            "bad_attribute_computed_field": "",
        }
        self.assertDictEqual(self.location1.get_computed_fields(), expected_renderings)

    def test_get_computed_fields_method_label_as_key(self):
        expected_renderings = {
            "Computed Field One": f"{self.location1.name} is the name of this location.",
            "Bad Computed Field": self.bad_computed_field.fallback_value,
            "Worse Computed Field": self.worse_computed_field.fallback_value,
            "Bad Attribute Computed Field": "",
        }
        self.assertDictEqual(self.location1.get_computed_fields(label_as_key=True), expected_renderings)

    def test_get_computed_fields_only_returns_fields_for_content_type(self):
        self.assertTrue(self.non_location_computed_field.key not in self.location1.get_computed_fields())

    def test_check_if_key_is_graphql_safe(self):
        """
        Check the GraphQL validation method on CustomField Key Attribute.
        """
        cf1 = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Test 1")
        for invalid_key in [
            "12_test_1",  # Check if it catches the cf.key starting with a digit.
            "test 1",  # Check if it catches the cf.key with whitespace.
            "test-1-custom-field",  # Check if it catches the cf.key with hyphens.
            "test_1_custom_f)(&d",  # Check if it catches the cf.key with special characters
        ]:
            with self.assertRaisesRegex(
                ValidationError,
                "This key is not Python/GraphQL safe. "
                "Please do not start the key with a digit and do not use hyphens or whitespace",
            ):
                cf1.key = invalid_key
                cf1.validated_save()


class CustomFieldFilterTest(TestCase):
    """
    Test object filtering by custom field values.
    """

    queryset = Location.objects.all()
    filterset = LocationFilterSet

    @classmethod
    def setUpTestData(cls):
        obj_type = ContentType.objects.get_for_model(Location)

        # Integer filtering
        cf = CustomField(label="CF1", type=CustomFieldTypeChoices.TYPE_INTEGER)
        cf.save()
        cf.content_types.set([obj_type])

        # Boolean filtering
        cf = CustomField(label="CF2", type=CustomFieldTypeChoices.TYPE_BOOLEAN)
        cf.save()
        cf.content_types.set([obj_type])

        # Exact text filtering
        cf = CustomField(
            label="CF3",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            filter_logic=CustomFieldFilterLogicChoices.FILTER_EXACT,
        )
        cf.save()
        cf.content_types.set([obj_type])

        # Loose text filtering
        cf = CustomField(
            label="CF4",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            filter_logic=CustomFieldFilterLogicChoices.FILTER_LOOSE,
        )
        cf.save()
        cf.content_types.set([obj_type])

        # Date filtering
        cf = CustomField(label="CF5", type=CustomFieldTypeChoices.TYPE_DATE)
        cf.save()
        cf.content_types.set([obj_type])

        # Exact URL filtering
        cf = CustomField(
            label="CF6",
            type=CustomFieldTypeChoices.TYPE_URL,
            filter_logic=CustomFieldFilterLogicChoices.FILTER_EXACT,
        )
        cf.save()
        cf.content_types.set([obj_type])

        # Loose URL filtering
        cf = CustomField(
            label="CF7",
            type=CustomFieldTypeChoices.TYPE_URL,
            filter_logic=CustomFieldFilterLogicChoices.FILTER_LOOSE,
        )
        cf.save()
        cf.content_types.set([obj_type])

        # Selection filtering
        cf = CustomField(
            label="CF8",
            type=CustomFieldTypeChoices.TYPE_SELECT,
        )
        cf.save()
        cf.content_types.set([obj_type])

        cls.select_choices = (
            CustomFieldChoice.objects.create(custom_field=cf, value="Foo"),
            CustomFieldChoice.objects.create(custom_field=cf, value="Bar"),
        )

        # Multi-select filtering
        cf = CustomField(
            label="CF9",
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
        )
        cf.save()
        cf.content_types.set([obj_type])

        cls.multiselect_choices = (
            CustomFieldChoice.objects.create(custom_field=cf, value="Foo"),
            CustomFieldChoice.objects.create(custom_field=cf, value="Bar"),
        )

        # Datetime filtering
        cf = CustomField(label="CF10", type=CustomFieldTypeChoices.TYPE_DATETIME)
        cf.save()
        cf.content_types.set([obj_type])

        cls.location_type = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        Location.objects.create(
            name="Location 1",
            location_type=cls.location_type,
            status=location_status,
            _custom_field_data={
                "cf1": 100,
                "cf2": True,
                "cf3": "foo",
                "cf4": "foo",
                "cf5": "2016-06-26",
                "cf6": "http://foo.example.com/",
                "cf7": "http://foo.example.com/",
                "cf8": "Foo",
                "cf9": [],
                "cf10": "2016-06-26T12:00:00Z",
            },
        )
        Location.objects.create(
            name="Location 2",
            location_type=cls.location_type,
            status=location_status,
            _custom_field_data={
                "cf1": 200,
                "cf2": False,
                "cf3": "foobar",
                "cf4": "foobar",
                "cf5": "2016-06-27",
                "cf6": "http://bar.example.com/",
                "cf7": "http://bar.example.com/",
                "cf8": "Bar",
                "cf9": ["Foo"],
                "cf10": "2016-06-27T12:00:00Z",
            },
        )
        Location.objects.create(
            name="Location 3",
            location_type=cls.location_type,
            status=location_status,
            _custom_field_data={"cf9": ["Foo", "Bar"]},
        )
        Location.objects.create(
            name="Location 4",
            location_type=cls.location_type,
            status=location_status,
            _custom_field_data={},
        )

    def test_filterset_construction_does_not_repeatedly_look_up_choices_per_custom_field(self):
        """FilterSet construction should read a CustomField's cached `choices` at most once, not once per filter."""
        cf8 = CustomField.objects.get(label="CF8")  # TYPE_SELECT, has choices
        with mock.patch.object(cache, "get", wraps=cache.get) as mock_cache_get:
            self.filterset({}, self.queryset)
        choices_cache_key = construct_cache_key(cf8, method_name="choices", branch_aware=True)
        choices_lookups = [call for call in mock_cache_get.call_args_list if call.args[0] == choices_cache_key]
        self.assertLessEqual(
            len(choices_lookups),
            1,
            f"Expected at most 1 Redis lookup for {choices_cache_key}, got {len(choices_lookups)}",
        )

    def test_filter_integer(self):
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1": 100}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf1=100),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1__n": [100]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf1=100)
            | self.queryset.filter(_custom_field_data__cf1__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1__lte": [101]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf1__lte=100),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1__lt": [101]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf1__lt=101),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1__gte": [199]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf1__gte=199),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf1__gt": [199]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf1__gt=199),
        )

    def test_filter_boolean(self):
        self.assertQuerySetEqual(
            self.filterset({"cf_cf2": True}, self.queryset).qs, self.queryset.filter(_custom_field_data__cf2=True)
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf2": False}, self.queryset).qs, self.queryset.filter(_custom_field_data__cf2=False)
        )

    def test_filter_text(self):
        self.assertQuerySetEqual(
            self.filterset({"cf_cf3": "foo"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf3__contains="foo"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4": "foo"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__icontains="foo"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__n": ["foo"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4="foo")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__ic": ["OOB"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__icontains="OOB"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__nic": ["OOB"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__icontains="OOB")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__iew": ["Bar"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__iendswith="Bar"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__niew": ["Bar"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__iendswith="Bar")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__isw": ["Foob"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__istartswith="Foob"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__nisw": ["Foob"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__istartswith="Foob")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__ie": ["Foo"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__iexact="Foo"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__nie": ["Foo"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__iexact="Foo")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__re": ["f.*b"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__regex="f.*b"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__nre": ["f.*b"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__regex="f.*b")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__ire": ["F.*b"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf4__iregex="F.*b"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf4__nire": ["F.*b"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf4__iregex="F.*b")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )

    def test_filter_datetime(self):
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10": "2016-06-26T12:00:00Z"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10="2016-06-26T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__n": "2016-06-26T12:00:00Z"}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf10="2016-06-26T12:00:00Z")
            | self.queryset.filter(_custom_field_data__cf10__isnull=True),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__lte": ["2016-06-28T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__lte="2016-06-28T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__lte": ["2016-06-27T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__lte="2016-06-27T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__lte": ["2016-06-26T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__lte="2016-06-26T12:00:00Z"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf10__lte": ["2016-06-25T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__lte="2016-06-25T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__gte": ["2016-06-25T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__gte="2016-06-25T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__gte": ["2016-06-26T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__gte="2016-06-26T12:00:00Z"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf10__gte": ["2016-06-27T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__gte="2016-06-27T12:00:00Z"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf10__gte": ["2016-06-28T12:00:00Z"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf10__gte="2016-06-28T12:00:00Z"),
        )
        self.assertQuerySetEqual(
            self.filterset(
                {"cf_cf10__gte": ["2016-06-25T12:00:00Z"], "cf_cf10__lt": ["2016-06-27T12:00:00Z"]}, self.queryset
            ).qs,
            self.queryset.filter(
                _custom_field_data__cf10__gte="2016-06-25T12:00:00Z",
                _custom_field_data__cf10__lt="2016-06-27T12:00:00Z",
            ),
        )

    def test_filter_date(self):
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5": "2016-06-26"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5="2016-06-26"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__n": "2016-06-26"}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf5="2016-06-26")
            | self.queryset.filter(_custom_field_data__cf4__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__lte": ["2016-06-28"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__lte="2016-06-28"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__lte": ["2016-06-27"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__lte="2016-06-27"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__lte": ["2016-06-26"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__lte="2016-06-26"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__lte": ["2016-06-25"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__lte="2016-06-25"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__gte": ["2016-06-25"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__gte="2016-06-25"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__gte": ["2016-06-26"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__gte="2016-06-26"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__gte": ["2016-06-27"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__gte="2016-06-27"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf5__gte": ["2016-06-28"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__gte="2016-06-28"),
        )
        params = {"cf_cf5__gte": ["2016-06-25"], "cf_cf5__lt": ["2016-06-27"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf5__gte="2016-06-25", _custom_field_data__cf5__lt="2016-06-27"),
        )

    def test_filter_url(self):
        params = {"cf_cf6": "http://foo.example.com/"}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6="http://foo.example.com/"),
        )
        params = {"cf_cf6__n": ["http://foo.example.com/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6="http://foo.example.com/")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf7": "example.com"}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf7__icontains="example.com"),
        )
        params = {"cf_cf7__n": ["http://foo.example.com/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf7="http://foo.example.com/")
            | self.queryset.filter(_custom_field_data__cf7__isnull=True),
        )
        params = {"cf_cf6__ic": ["FOO.example.COM"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__icontains="FOO.example.COM"),
        )
        params = {"cf_cf6__nic": ["FOO.example.COM"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__icontains="FOO.example.COM")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf6__iew": ["FOO.example.COM/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__iendswith="FOO.example.COM/"),
        )
        params = {"cf_cf6__niew": ["FOO.example.COM/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__iendswith="FOO.example.COM/")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf6__isw": ["HTTP://FOO"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__istartswith="HTTP://FOO"),
        )
        params = {"cf_cf6__nisw": ["HTTP://FOO"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__istartswith="HTTP://FOO")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf6__ie": ["http://FOO.example.COM/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__iexact="http://FOO.example.COM/"),
        )
        params = {"cf_cf6__nie": ["http://FOO.example.COM/"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__iexact="http://FOO.example.COM/")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf6__re": ["foo.*com"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__regex="foo.*com"),
        )
        params = {"cf_cf6__nre": ["foo.*com"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__regex="foo.*com")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )
        params = {"cf_cf6__ire": ["FOO.*COM"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf6__iregex="FOO.*COM"),
        )
        params = {"cf_cf6__nire": ["FOO.*COM"]}
        self.assertQuerySetEqual(
            self.filterset(params, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf6__iregex="FOO.*COM")
            | self.queryset.filter(_custom_field_data__cf6__isnull=True),
        )

    def test_filter_select(self):
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8": ["Foo", "AR"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__in=["Foo", "AR"]),
        )
        self.assertQuerySetEqualAndNotEmpty(  # https://github.com/nautobot/nautobot/issues/5009
            self.filterset({"cf_cf8": [str(choice.pk) for choice in self.select_choices]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__in=[choice.value for choice in self.select_choices]),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__n": ["Foo"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8="Foo")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__ic": ["FOO"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__icontains="FOO"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__nic": ["FOO"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__icontains="FOO")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__iew": ["AR"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__iendswith="AR"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__niew": ["AR"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__iendswith="AR")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__isw": ["FO"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__istartswith="FO"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__nisw": ["FO"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__istartswith="FO")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__ie": ["foo"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__iexact="foo"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__nie": ["foo"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__istartswith="FO")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__re": ["F.o"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__regex="F.o"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__nre": ["F.o"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__regex="F.o")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__ire": ["F.O"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf8__iregex="F.o"),
        )
        self.assertQuerySetEqual(
            self.filterset({"cf_cf8__nire": ["F.O"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf8__iregex="F.o")
            | self.queryset.filter(_custom_field_data__cf8__isnull=True),
        )

    def test_filter_multi_select(self):
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9": "Foo"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf9__contains="Foo"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9": "Bar"}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf9__contains="Bar"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9": ["Foo"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf9__contains="Foo"),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9": ["Bar"]}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf9__contains="Bar"),
        )
        self.assertQuerySetEqualAndNotEmpty(  # https://github.com/nautobot/nautobot/issues/5009
            self.filterset({"cf_cf9": str(self.multiselect_choices[0].pk)}, self.queryset).qs,
            self.queryset.filter(_custom_field_data__cf9__contains=self.multiselect_choices[0].value),
        )
        # Negation excludes records containing the value (https://github.com/nautobot/nautobot/issues/9120)
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9__n": ["Foo"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf9__contains="Foo")
            | self.queryset.filter(_custom_field_data__cf9__isnull=True),
        )
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9__n": ["Bar"]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf9__contains="Bar")
            | self.queryset.filter(_custom_field_data__cf9__isnull=True),
        )
        # Negation by choice PK, mirroring the positive-filter case above
        self.assertQuerySetEqualAndNotEmpty(
            self.filterset({"cf_cf9__n": [str(self.multiselect_choices[0].pk)]}, self.queryset).qs,
            self.queryset.exclude(_custom_field_data__cf9__contains=self.multiselect_choices[0].value)
            | self.queryset.filter(_custom_field_data__cf9__isnull=True),
        )


@tag("example_app")
class CustomFieldChoiceTest(ModelTestCases.BaseModelTestCase):
    model = CustomFieldChoice

    def setUp(self):
        obj_type = ContentType.objects.get_for_model(Location)
        self.cf = CustomField(
            label="CF1",
            type=CustomFieldTypeChoices.TYPE_SELECT,
        )
        self.cf.save()
        self.cf.content_types.set([obj_type])
        self.assertEqual(self.cf.choices, [])

        self.choice = CustomFieldChoice(custom_field=self.cf, value="Foo")
        self.choice.save()
        self.assertEqual(self.cf.choices, ["Foo"])

        location_status = Status.objects.get_for_model(Location).first()
        self.location_type = LocationType.objects.get(name="Campus")
        self.location = Location(
            name="Location 1",
            location_type=self.location_type,
            _custom_field_data={
                "cf1": "Foo",
            },
            status=location_status,
        )
        self.location.validated_save()

    def test_default_value_must_be_valid_choice_sad_path(self):
        self.cf.default = "invalid value"
        with self.assertRaisesRegex(ValidationError, 'Invalid default value "invalid value"'):
            self.cf.full_clean()

    def test_default_value_must_be_valid_choice_happy_path(self):
        self.cf.default = "Foo"
        self.cf.full_clean()
        self.cf.save()
        self.assertEqual(self.cf.default, "Foo")

    def test_active_choice_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.choice.delete()

    def test_inactive_choice_can_be_deleted(self):
        self.location._custom_field_data.pop("cf1")
        self.location.validated_save()
        self.assertEqual(self.cf.choices, ["Foo"])
        self.choice.delete()
        self.assertEqual(self.cf.choices, [])

    def test_custom_choice_deleted_with_field(self):
        self.cf.delete()
        self.assertEqual(CustomField.objects.count(), 1)  # custom field automatically added by the Example App
        self.assertEqual(CustomFieldChoice.objects.count(), 0)

    def test_regex_validation(self):
        obj_type = ContentType.objects.get_for_model(Location)

        for cf_type in CustomFieldTypeChoices.REGEX_TYPES:
            # only validation for select and multi-select are performed on the CustomFieldChoice model
            if "select" not in cf_type:
                continue

            # Create a custom field
            cf = CustomField(
                type=cf_type,
                label=f"cf_test_{cf_type}",
                required=False,
                validation_regex="A.C[01]x?",
            )
            cf.save()
            cf.content_types.set([obj_type])

            non_matching_values = ["abc1", "AC1", "00AbC", "abc1x", "00abc1x00"]
            for value in non_matching_values:
                error_message = f"Value must match regex {cf.validation_regex} got {value}."
                with self.subTest(cf_type=cf_type, value=value):
                    with self.assertRaisesMessage(ValidationError, error_message):
                        cfc = CustomFieldChoice.objects.create(custom_field=cf, value=value)
                        cfc.validated_save()

            CustomFieldChoice.objects.all().delete()

            matching_values = ["ABC1", "00AbC0", "00ABC0x00"]
            for value in matching_values:
                with self.subTest(cf_type=cf_type, value=value):
                    cfc = CustomFieldChoice.objects.create(custom_field=cf, value=value)
                    cfc.validated_save()

    def test_regex_validation_is_time_bounded(self):
        """A `validation_regex` that backtracks catastrophically must reject the choice, not hang."""
        cf = CustomField(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="cf_test_redos_choice",
            required=False,
            validation_regex=REDOS_PATTERN,
        )
        cf.save()
        cf.content_types.set([ContentType.objects.get_for_model(Location)])

        cfc = CustomFieldChoice(custom_field=cf, value=REDOS_SUBJECT)
        with self.assertRaisesMessage(ValidationError, "catastrophic backtracking"):
            cfc.validated_save()

            # Delete the custom field
            cf.delete()


_ABSENT = object()  # sentinel: distinguishes "no initial value" from "initial value is None (JSON null)"


class CustomFieldBackgroundTasks(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.location_status = Status.objects.get_for_model(Location).first()
        self.obj_type = ContentType.objects.get_for_model(Location)
        self._log_buf = io.StringIO()
        self._log_handler = logging.StreamHandler(self._log_buf)
        self._log_handler.setLevel(logging.DEBUG)
        self._log_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        logging.getLogger("nautobot.extras.customfields").addHandler(self._log_handler)
        # Disconnect the m2m signal so content_types.set() doesn't enqueue jobs
        # during scenario setup. The signal path is tested separately by the
        # auto-trigger task tests below.
        m2m_changed.disconnect(handle_cf_removed_obj_types, sender=CustomField.content_types.through)

    def tearDown(self):
        m2m_changed.connect(handle_cf_removed_obj_types, sender=CustomField.content_types.through)
        logging.getLogger("nautobot.extras.customfields").removeHandler(self._log_handler)
        super().tearDown()

    @property
    def log_lines(self):
        """Return all log lines captured from nautobot.extras.customfields for this test."""
        return self._log_buf.getvalue().splitlines()

    def assertLogKey(self, key, msg=None):
        """Assert that at least one captured log line contains `key`."""
        self.assertTrue(
            any(key in line for line in self.log_lines),
            msg or f"Expected a log line containing {key!r}; got: {self.log_lines}",
        )

    def assertNoLogs(self, logger=None, level=None, msg=None):
        """Assert that no log lines were captured for this test."""
        self.assertEqual(self.log_lines, [], msg or f"Expected no log output; got: {self.log_lines}")

    def reset_logs(self):
        """Discard all log lines captured so far (e.g. to ignore setup-phase signal errors)."""
        self._log_buf.truncate(0)
        self._log_buf.seek(0)

    def _setup_cf_scenario(
        self,
        *,
        prev=None,
        scoped=True,
        required=False,
        has_default=False,
        default=None,
        field_type=CustomFieldTypeChoices.TYPE_TEXT,
        choices=None,
        initial_value=_ABSENT,
        scope_filter=None,
        exclude_from_scope=False,
        validation_regex=None,
        safe_change=False,
        verbose=False,
        dryrun=False,
    ):
        """
        Create a Location with a CustomField, run cleanup, and return (location, cf, obj_type).

        Parameters
        ----------
        prev:             Optional (location, cf) tuple. If provided, tears down the previous
                          scenario before creating new objects.
        scoped:           Assign the field to Location's ContentType (True) or not (False).
        required:         Set CustomField.required=True.
        has_default:      If True, set CustomField.default=`default`.
        default:          The default value to set (only used when has_default=True).
        field_type:       CustomField type choice string.
        choices:          List of choice values to create as CustomFieldChoice objects.
        initial_value:    If provided, seed _custom_field_data with this value (use None for JSON null).
        scope_filter:     If set, apply this dict as the field's scope_filter after CT assignment.
        exclude_from_scope: If True, create a second in-scope LocationType and set scope_filter so
                          the test location falls outside scope.
        validation_regex: If set, apply this regex string to the CustomField before saving.
        safe_change:      Passed through to cleanup_custom_field_data.
        verbose:          Passed through to cleanup_custom_field_data.
        dryrun:           Passed through to cleanup_custom_field_data.
        """
        if prev is not None:
            self._teardown_cf_scenario(prev[0], prev[1])
        location_type = LocationType.objects.create(name="LT 1")

        cf_kwargs = {
            "label": "Test CF",
            "key": "test_cf",
            "type": field_type,
            "required": required,
        }
        if validation_regex is not None:
            cf_kwargs["validation_regex"] = validation_regex
        cf = CustomField(**cf_kwargs)
        cf.validated_save()

        if choices:
            for v in choices:
                CustomFieldChoice.objects.create(custom_field=cf, value=v)

        # Set default after choices so CustomField.clean() can validate the default against them.
        if has_default:
            cf.default = default
            cf.validated_save()

        if exclude_from_scope and scope_filter is not None:
            raise ValueError("exclude_from_scope and scope_filter are mutually exclusive")
        if exclude_from_scope and not scoped:
            # Defensive programming check
            raise ValueError("exclude_from_scope=True requires scoped=True; no scope exists to exclude from otherwise.")

        if scoped:
            cf.content_types.set([self.obj_type])
            if exclude_from_scope:
                # Create a separate in-scope LT so the test object (which uses the other LT)
                # falls outside the scope_filter.
                lt_in_scope = LocationType.objects.create(name="LT In-Scope")
                cf.scope_filter = {"location_type": [str(lt_in_scope.pk)]}
                cf.save()
            elif scope_filter is not None:
                cf.scope_filter = scope_filter
                cf.save()

        initial_data = {} if initial_value is _ABSENT else {"test_cf": initial_value}
        location = Location.objects.create(
            name="Test Location",
            location_type=location_type,
            status=self.location_status,
            _custom_field_data=initial_data,
        )
        self.reset_logs()
        cleanup_custom_field_data(
            field_id=cf.pk,
            content_type_pk_set=[self.obj_type.pk],
            safe_change=safe_change,
            verbose=verbose,
            dryrun=dryrun,
        )
        location.refresh_from_db()
        return location, cf

    def _teardown_cf_scenario(self, location, cf):
        """Delete objects created by _setup_cf_scenario to allow a clean re-setup."""
        location_type = location.location_type  # save ref before deletion
        location.delete()
        cf.delete()
        location_type.delete()
        LocationType.objects.filter(name="LT In-Scope").delete()

    def _assert_idempotent(self, location, cf, expected_value, expected_log_keys=None):
        """Re-run cleanup and verify no further changes + same warnings."""
        snapshot = dict(location._custom_field_data)
        self.reset_logs()
        cleanup_custom_field_data(field_id=cf.pk, content_type_pk_set=[self.obj_type.pk])
        location.refresh_from_db()
        self.assertEqual(location._custom_field_data.get("test_cf"), expected_value, "Value changed on rerun")
        self.assertEqual(location._custom_field_data, snapshot, "Custom field data changed on rerun")
        for key in expected_log_keys or []:
            self.assertLogKey(key)
        if not expected_log_keys:
            self.assertNoLogs()

    # -------------------------------------------------------------------------
    # Matrix — naming: test_cf__<scope>__<required>__<default>__<key>__<value>__<outcome>
    #
    #  - scope: scoped / unscoped
    #  - required: required / optional
    #  - default: nodefault / defaulted
    #  - key: keyed / missing
    #  - value: na / empty / badtype / invalid / valid / partial
    #  - outcome: noop / toempty / todefault / log / delete # when unsafe change applied
    #
    # Outcome Types:
    #
    #  - noop: no change to the field value (e.g. valid, invalid value but not required, or bad type but not coercible)
    #  - toempty: set the field value to empty value (e.g. invalid value and required, or bad type with no coercion. Value is dependant on field type, e.g. empty string for text and null for nullable fields)
    #  - todefault: set the field value to the default (e.g. invalid value and required, or bad type with no coercion but field has a default)
    #  - log: no change to the field value but log that an issue was detected (e.g. invalid value but not required, or bad type but not coercible)
    #  - delete: delete the field value (e.g. invalid value and required, or bad type with no coercion but field is nullable)
    #
    #  Comment structure is:
    #  <scope> / <required> / <default> / <key> / <value> => (<safe_outcome>, <unsafe_outcome>)
    #
    # Note: (field type) is prepended if relevant such as select and multi-select types.
    #
    # -------------------------------------------------------------------------

    # -------------------------------------------------------------------------
    # scoped__required__defaulted tests
    # -------------------------------------------------------------------------

    # Yes / Yes / Yes / No / NA => (todefault, todefault)
    def test_cf__scoped__required__defaulted__missing__na__todefault(self):
        location, cf = self._setup_cf_scenario(required=True, has_default=True, default="d", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.provision")

        location, cf = self._setup_cf_scenario(prev=(location, cf), required=True, has_default=True, default="d")
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.provision")
        self._assert_idempotent(location, cf, "d")

    # Yes / Yes / Yes / Yes / empty => (noop, todefault)
    def test_cf__scoped__required__defaulted__keyed__empty__todefault(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            has_default=True,
            default="d",
            initial_value=None,
            safe_change=True,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            has_default=True,
            default="d",
            initial_value=None,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.default_applied")

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            has_default=True,
            default="d",
            initial_value="",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            has_default=True,
            default="d",
            initial_value="",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

    # Yes / Yes / Yes / Yes / valid => (noop, noop)
    def test_cf__scoped__required__defaulted__keyed__valid__noop(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            has_default=True,
            default="d",
            initial_value="hello",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            has_default=True,
            default="d",
            initial_value="hello",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

    # Yes / Yes / Yes / Yes / badtype => (log, todefault)
    def test_cf__scoped__required__defaulted__keyed__badtype__todefault(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            has_default=True,
            default="d",
            initial_value=123,  # int stored in a TEXT field
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 123)
        self.assertLogKey("cf_cleanup.type_reset")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            has_default=True,
            default="d",
            initial_value=123,  # int stored in a TEXT field
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.type_reset")

    # Yes / Yes / Yes / Yes / invalid => (log, log)
    def test_cf__scoped__required__defaulted__keyed__invalid__log(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_required")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",
            initial_value="no-prefix",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_required")

    # -------------------------------------------------------------------------
    # scoped__required__nodefault tests
    # -------------------------------------------------------------------------

    # Yes / Yes / No / No / NA => (toempty, toempty)
    def test_cf__scoped__required__nodefault__missing__na__toempty(self):
        location, cf = self._setup_cf_scenario(required=True, safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.provision")
        self.assertLogKey("cf_cleanup.validation_failed_required")

        location, cf = self._setup_cf_scenario(prev=(location, cf), required=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.provision")
        self.assertLogKey("cf_cleanup.validation_failed_required")
        # Idempotent: key already exists as JSONB null so provision doesn't fire again,
        # but the required-field warning still logs.
        self._assert_idempotent(location, cf, None, expected_log_keys=["cf_cleanup.validation_failed_required"])

    # Yes / Yes / No / Yes / empty => (log, log)
    def test_cf__scoped__required__nodefault__keyed__empty__log(self):
        location, cf = self._setup_cf_scenario(required=True, initial_value=None, safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.validation_failed_required")

        location, cf = self._setup_cf_scenario(prev=(location, cf), required=True, initial_value=None)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.validation_failed_required")

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(prev=(location, cf), required=True, initial_value="", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), required=True, initial_value="")
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

    # Yes / Yes / No / Yes / valid => (noop, noop)
    def test_cf__scoped__required__nodefault__keyed__valid__noop(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            initial_value="hello",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            initial_value="hello",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

    # Yes / Yes / No / Yes / badtype => (log, log)
    def test_cf__scoped__required__nodefault__keyed__badtype__log(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            initial_value=123,  # int stored in a TEXT field
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 123)
        self.assertLogKey("cf_cleanup.validation_failed_required")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            initial_value=123,  # int stored in a TEXT field
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 123)
        self.assertLogKey("cf_cleanup.validation_failed_required")

    # Yes / Yes / No / Yes / invalid => (log, log)
    def test_cf__scoped__required__nodefault__keyed__invalid__log(self):
        location, cf = self._setup_cf_scenario(
            required=True,
            validation_regex=r"^X-",
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_required")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            required=True,
            validation_regex=r"^X-",
            initial_value="no-prefix",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_required")

    # -------------------------------------------------------------------------
    # scoped__optional__defaulted tests
    # -------------------------------------------------------------------------

    # Yes / No / Yes / No / NA => (todefault, todefault)
    def test_cf__scoped__optional__defaulted__missing__na__todefault(self):
        # Key absent; _provision_field fills it with the default value.
        location, cf = self._setup_cf_scenario(has_default=True, default="d", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.provision")

        location, cf = self._setup_cf_scenario(prev=(location, cf), has_default=True, default="d")
        self.assertEqual(location._custom_field_data.get("test_cf"), "d")
        self.assertLogKey("cf_cleanup.provision")

    # Yes / No / Yes / Yes / empty => (noop, noop)
    def test_cf__scoped__optional__defaulted__keyed__empty__noop(self):
        location, cf = self._setup_cf_scenario(has_default=True, default="d", initial_value=None, safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), has_default=True, default="d", initial_value=None)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf), has_default=True, default="d", initial_value="", safe_change=True
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), has_default=True, default="d", initial_value="")
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

    # Yes / No / Yes / Yes / valid => (noop, noop)
    def test_cf__scoped__optional__defaulted__keyed__valid__noop(self):
        location, cf = self._setup_cf_scenario(has_default=True, default="d", initial_value="user", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "user")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), has_default=True, default="d", initial_value="user")
        self.assertEqual(location._custom_field_data.get("test_cf"), "user")
        self.assertNoLogs()

    # Yes / No / Yes / Yes / badtype => (log, todefault)
    def test_cf__scoped__optional__defaulted__keyed__badtype__todefault(self):
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_TEXT,
            has_default=True,
            default="default_val",
            initial_value=12345,  # int in a TEXT field → badtype
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 12345)
        self.assertLogKey("cf_cleanup.type_reset")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_TEXT,
            has_default=True,
            default="default_val",
            initial_value=12345,  # int in a TEXT field → badtype
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "default_val")
        self.assertLogKey("cf_cleanup.type_reset")

        # DATE sub-case: int in a DATE field triggers TypeError (not ValidationError)
        # from datetime.strptime, exercising the except (ValidationError, TypeError) fix.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_DATE,
            has_default=True,
            default="2024-01-01",
            initial_value=123,
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 123)
        self.assertLogKey("cf_cleanup.type_reset")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_DATE,
            has_default=True,
            default="2024-01-01",
            initial_value=123,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "2024-01-01")
        self.assertLogKey("cf_cleanup.type_reset")

    # Yes / No / Yes / Yes / invalid => (log, log)
    def test_cf__scoped__optional__defaulted__keyed__invalid__log(self):
        location, cf = self._setup_cf_scenario(
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_optional")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",
            initial_value="no-prefix",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_optional")

    # (select) Yes / No / Yes / Yes / invalid => (noop, todefault)
    def test_cf__select__scoped__optional__defaulted__keyed__invalid__todefault(self):
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["ValidA", "ValidB"],
            has_default=True,
            default="ValidA",
            initial_value="InvalidX",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "InvalidX")
        self.assertFalse(
            any("cf_cleanup.update_custom_field_choice_data: Updated" in line for line in self.log_lines),
            "safe_change=True should skip SELECT choice repair",
        )

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["ValidA", "ValidB"],
            has_default=True,
            default="ValidA",
            initial_value="InvalidX",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "ValidA")
        self.assertLogKey("cf_cleanup.update_custom_field_choice_data: Updated")

    # -------------------------------------------------------------------------
    # unscoped__required tests
    # -------------------------------------------------------------------------

    # No / Yes / NA / NA / NA => (noop, noop)
    def test_cf__unscoped__required__na__na__na__na(self):
        # The model enforces that required=True and scope_filter are mutually exclusive.
        cf = CustomField(label="Test CF", key="test_cf", type=CustomFieldTypeChoices.TYPE_TEXT, required=True)
        cf.save()
        cf.scope_filter = {"location_type": ["some-pk"]}
        with self.assertRaises(ValidationError):
            cf.clean()
        self.assertNoLogs()

        cf2 = CustomField(label="Test CF 2", key="test_cf2", type=CustomFieldTypeChoices.TYPE_TEXT, required=True)
        cf2.save()
        cf2.scope_filter = {"location_type": ["some-pk"]}
        with self.assertRaises(ValidationError):
            cf2.clean()
        self.assertNoLogs()

    # -------------------------------------------------------------------------
    # scoped__optional__nodefault tests
    # -------------------------------------------------------------------------

    # Yes / No / No / No / NA => (toempty, toempty)
    def test_cf__scoped__optional__nodefault__missing__na__toempty(self):
        location, cf = self._setup_cf_scenario(safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.provision")

        location, cf = self._setup_cf_scenario(prev=(location, cf))
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.provision")
        self._assert_idempotent(location, cf, None)

    # Yes / No / No / Yes / empty => (noop, noop)
    def test_cf__scoped__optional__nodefault__keyed__empty__noop(self):
        location, cf = self._setup_cf_scenario(initial_value=None, safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), initial_value=None)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(prev=(location, cf), initial_value="", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), initial_value="")
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

    # Yes / No / No / Yes / valid => (noop, noop)
    def test_cf__scoped__optional__nodefault__keyed__valid__noop(self):
        location, cf = self._setup_cf_scenario(initial_value="hello", safe_change=True)
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), initial_value="hello")
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()
        self._assert_idempotent(location, cf, "hello")

    # Yes / No / No / Yes / badtype => (log, toempty)
    def test_cf__scoped__optional__nodefault__keyed__badtype__toempty(self):
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_TEXT,
            initial_value=12345,  # int in a TEXT field → badtype
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 12345)
        self.assertLogKey("cf_cleanup.type_reset")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_TEXT,
            initial_value=12345,  # int in a TEXT field → badtype
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.type_reset")

        # DATE sub-case: int in a DATE field triggers TypeError (not ValidationError)
        # from datetime.strptime, exercising the except (ValidationError, TypeError) fix.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_DATE,
            initial_value=123,
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 123)
        self.assertLogKey("cf_cleanup.type_reset")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_DATE,
            initial_value=123,
        )
        self.assertIsNone(location._custom_field_data.get("test_cf"))
        self.assertLogKey("cf_cleanup.type_reset")

    # Yes / No / No / Yes / invalid => (log, log)
    def test_cf__scoped__optional__nodefault__keyed__invalid__log(self):
        location, cf = self._setup_cf_scenario(
            validation_regex=r"^X-",
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_optional")

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            validation_regex=r"^X-",
            initial_value="no-prefix",
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertLogKey("cf_cleanup.validation_failed_optional")

    # (multiselect) Yes / No / No / Yes / partial => (noop, delete)
    def test_cf__multiselect__scoped__optional__nodefault__keyed__partial__delete(self):
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            choices=["ValidA", "ValidB"],
            initial_value=["ValidA", "InvalidX"],
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), ["ValidA", "InvalidX"])
        self.assertFalse(
            any("cf_cleanup.update_custom_field_choice_data: Updated" in line for line in self.log_lines),
            f"safe_change=True should skip choice repair; got: {self.log_lines}",
        )

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            choices=["ValidA", "ValidB"],
            initial_value=["ValidA", "InvalidX"],
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), ["ValidA"])
        self.assertLogKey("cf_cleanup.update_custom_field_choice_data: Updated")

    # (select) Yes / No / No / Yes / empty => (noop, noop)
    def test_cf__select__scoped__optional__nodefault__keyed__empty__noop(self):
        # JSON-null value on an optional SELECT field with no default must be a noop.
        # Previously, JSONB null leaked through the __in exclude (JSONB null != SQL NULL for
        # the -> operator), triggering a spurious _update_custom_field_choice_data(id, None, None)
        # call that logged "from `None` to `None`". The guard prevents this.
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["A", "B"],
            initial_value=None,
            safe_change=True,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertFalse(
            any("from `None` to `None`" in line for line in self.log_lines),
            "Spurious None→None selection update should not be logged",
        )

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["A", "B"],
            initial_value=None,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertFalse(
            any("from `None` to `None`" in line for line in self.log_lines),
            "Spurious None→None selection update should not be logged",
        )

    # (select) Yes / No / No / Yes / invalid => (noop, toempty)
    def test_cf__select__scoped__optional__nodefault__keyed__invalid__toempty(self):
        location, cf = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["ValidA", "ValidB"],
            initial_value="InvalidX",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "InvalidX")
        self.assertFalse(
            any("cf_cleanup.update_custom_field_choice_data: Updated" in line for line in self.log_lines),
            "safe_change=True should skip SELECT choice repair",
        )

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            field_type=CustomFieldTypeChoices.TYPE_SELECT,
            choices=["ValidA", "ValidB"],
            initial_value="InvalidX",
        )
        self.assertIsNone(location._custom_field_data.get("test_cf"))
        self.assertLogKey("cf_cleanup.update_custom_field_choice_data: Updated")

    # -------------------------------------------------------------------------
    # unscoped__optional__defaulted tests
    # -------------------------------------------------------------------------

    # No / No / Yes / No / NA => (noop, toempty)
    def test_cf__unscoped__optional__defaulted__missing__na__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            safe_change=True,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / Yes / Yes / empty => (noop, toempty)
    def test_cf__unscoped__optional__defaulted__keyed__empty__noop(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value=None,
            safe_change=True,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value=None,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value="",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value="",
        )
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / Yes / Yes / valid => (noop, toempty)
    def test_cf__unscoped__optional__defaulted__keyed__valid__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value="hello",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "hello")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value="hello",
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / Yes / Yes / badtype => (noop, toempty)
    def test_cf__unscoped__optional__defaulted__keyed__badtype__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value=12345,
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 12345)
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            has_default=True,
            default="mydefault",
            initial_value=12345,
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / Yes / Yes / invalid => (noop, toempty)
    def test_cf__unscoped__optional__defaulted__keyed__invalid__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",  # must satisfy validation_regex
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            validation_regex=r"^X-",
            has_default=True,
            default="X-default",  # must satisfy validation_regex
            initial_value="no-prefix",
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # -------------------------------------------------------------------------
    # unscoped__optional__nodefault tests
    # -------------------------------------------------------------------------

    # No / No / No / No / NA => (noop, toempty)
    def test_cf__unscoped__optional__nodefault__missing__na__toempty(self):
        # Location.save() auto-populates the key as null; scope sweep re-nulls it in non-safe mode.
        location, cf = self._setup_cf_scenario(scoped=True, exclude_from_scope=True, safe_change=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(prev=(location, cf), scoped=True, exclude_from_scope=True)
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / No / Yes / empty => (noop, toempty)
    def test_cf__unscoped__optional__nodefault__keyed__empty__noop(self):
        # JSON null under the key; scope sweep sets key to null again in non-safe mode.
        location, cf = self._setup_cf_scenario(
            scoped=True, exclude_from_scope=True, initial_value=None, safe_change=True
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf), scoped=True, exclude_from_scope=True, initial_value=None
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

        # Retest with empty string, this is a different type of test but being explicit about expected outcome.
        location, cf = self._setup_cf_scenario(
            prev=(location, cf), scoped=True, exclude_from_scope=True, initial_value="", safe_change=True
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf), scoped=True, exclude_from_scope=True, initial_value=""
        )
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / No / Yes / valid => (noop, toempty)
    def test_cf__unscoped__optional__nodefault__keyed__valid__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            initial_value="some-value",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "some-value")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            initial_value="some-value",
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")
        # Idempotent: value is already null; scope sweep re-sets it to null (idempotent JSONSet).
        self._assert_idempotent(location, cf, None, expected_log_keys=["cf_cleanup.scope_sweep"])

    # No / No / No / Yes / badtype => (noop, toempty)
    def test_cf__unscoped__optional__nodefault__keyed__badtype__toempty(self):
        # Non-null value (int in a text field) => out-of-scope scope sweep sets key to null.
        location, cf = self._setup_cf_scenario(
            scoped=True, exclude_from_scope=True, initial_value=12345, safe_change=True
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), 12345)
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf), scoped=True, exclude_from_scope=True, initial_value=12345
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # No / No / No / Yes / invalid => (noop, toempty)
    def test_cf__unscoped__optional__nodefault__keyed__invalid__toempty(self):
        location, cf = self._setup_cf_scenario(
            scoped=True,
            exclude_from_scope=True,
            validation_regex=r"^X-",
            initial_value="no-prefix",
            safe_change=True,
        )
        self.assertEqual(location._custom_field_data.get("test_cf"), "no-prefix")
        self.assertNoLogs()

        location, cf = self._setup_cf_scenario(
            prev=(location, cf),
            scoped=True,
            exclude_from_scope=True,
            validation_regex=r"^X-",
            initial_value="no-prefix",
        )
        self.assertIn("test_cf", location._custom_field_data)
        self.assertIsNone(location._custom_field_data["test_cf"])
        self.assertLogKey("cf_cleanup.scope_sweep")

    # -------------------------------------------------------------------------
    # unscoped other tests
    # -------------------------------------------------------------------------

    # NA / NA / NA / Yes / NA => (noop, delete)
    def test_cf__orphan__optional__na__keyed__na__delete(self):
        # Cannot use _setup_cf_scenario: requires cf.delete() + direct function call.
        location_type = LocationType.objects.create(name="LT 1")
        location_status = Status.objects.get_for_model(Location).first()
        obj_type = ContentType.objects.get_for_model(Location)
        cf = CustomField(label="Test CF", key="test_cf", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf.save()
        cf.content_types.set([obj_type])
        location = Location.objects.create(
            name="Test Location",
            location_type=location_type,
            status=location_status,
            _custom_field_data={"test_cf": "some-value"},
        )
        self.assertIn("test_cf", location._custom_field_data)
        # Signal enqueues a job; delete and then call cleanup directly.
        cf.delete()
        initial_cf_data = dict(location._custom_field_data)
        # (Other active CFs like example_app_auto_custom_field may still log provision; that's fine.)
        self.reset_logs()
        cleanup_custom_field_data(safe_change=True)
        location.refresh_from_db()
        self.assertIn("test_cf", location._custom_field_data)
        self.assertEqual(location._custom_field_data["test_cf"], "some-value")

        # Reset to initial state for safe_change=False run.
        Location.objects.filter(pk=location.pk).update(_custom_field_data=initial_cf_data)
        location.refresh_from_db()
        self.reset_logs()
        delete_custom_field_data("test_cf", [obj_type.pk])
        location.refresh_from_db()
        self.assertNotIn("test_cf", location._custom_field_data)
        self.assertNoLogs()  # verbose=False → stderr only; no logger output

    def test_logging__provision__verbose_true__shows_object_name(self):
        """verbose=True: provision log includes the location name, not just a count."""
        location, _ = self._setup_cf_scenario(verbose=True)
        self.assertTrue(
            any("cf_cleanup.provision" in msg and location.name in msg for msg in self.log_lines),
            f"Expected provision log containing {location.name!r}; got: {self.log_lines}",
        )

    def test_logging__provision__verbose_false__count_only(self):
        """verbose=False (default): provision log shows aggregate count, not individual names."""
        location, _ = self._setup_cf_scenario(verbose=False)
        provision_msgs = [msg for msg in self.log_lines if "cf_cleanup.provision" in msg and "INFO" in msg]
        self.assertTrue(provision_msgs, "Expected at least one provision INFO log")
        self.assertFalse(
            any(location.name in msg for msg in provision_msgs),
            f"Non-verbose provision log should not contain object name {location.name!r}",
        )

    def test_logging__provision__zero_records__no_info_log(self):
        """When all objects are already provisioned, no INFO log is emitted for provision."""
        # Object already has a valid value — provision finds nothing to do.
        self._setup_cf_scenario(initial_value="already-set")
        provision_info = [
            line for line in self.log_lines if "INFO" in line and "cf_cleanup.provision" in line and "`test_cf`" in line
        ]
        self.assertFalse(
            provision_info,
            f"Expected no provision INFO log for `test_cf` when already provisioned; got: {provision_info}",
        )

    def test_logging__scope_sweep__verbose_true__shows_object_name(self):
        """verbose=True: scope sweep log includes the object name, not just a count."""
        location, _ = self._setup_cf_scenario(
            exclude_from_scope=True,
            initial_value="some-value",
            verbose=True,
        )
        self.assertTrue(
            any("cf_cleanup.scope_sweep" in msg and location.name in msg for msg in self.log_lines),
            f"Expected scope_sweep log containing {location.name!r}; got: {self.log_lines}",
        )

    def test_logging__scope_sweep__verbose_false__count_only(self):
        """verbose=False: scope sweep log shows aggregate count without object names."""
        location, _ = self._setup_cf_scenario(
            exclude_from_scope=True,
            initial_value="some-value",
            verbose=False,
        )
        sweep_msgs = [msg for msg in self.log_lines if "cf_cleanup.scope_sweep" in msg and "INFO" in msg]
        self.assertTrue(sweep_msgs, "Expected at least one scope_sweep INFO log")
        self.assertFalse(
            any(location.name in msg for msg in sweep_msgs),
            f"Non-verbose scope_sweep log should not contain object name {location.name!r}",
        )

    def test_logging__required_null_to_default__verbose_true__shows_object_name(self):
        """verbose=True: default_applied log includes the object name."""
        location, _ = self._setup_cf_scenario(
            required=True,
            has_default=True,
            default="fallback",
            initial_value=None,
            verbose=True,
        )
        self.assertTrue(
            any("cf_cleanup.default_applied" in msg and location.name in msg for msg in self.log_lines),
            f"Expected default_applied log containing {location.name!r}; got: {self.log_lines}",
        )

    def test_logging__required_null_to_default__verbose_false__count_only(self):
        """verbose=False: default_applied log shows aggregate count without object names."""
        location, _ = self._setup_cf_scenario(
            required=True,
            has_default=True,
            default="fallback",
            initial_value=None,
            verbose=False,
        )
        applied_msgs = [msg for msg in self.log_lines if "cf_cleanup.default_applied" in msg]
        self.assertTrue(applied_msgs, "Expected at least one default_applied log")
        self.assertFalse(
            any(location.name in msg for msg in applied_msgs),
            f"Non-verbose default_applied log should not contain object name {location.name!r}",
        )

    def test_logging__type_reset__always_shows_object_name(self):
        """Type-mismatch reset logs include the object name even without verbose=True,
        because the loop is per-object and can always embed the identifier at no extra cost."""
        # verbose deliberately omitted (defaults to False)
        location, _ = self._setup_cf_scenario(
            field_type=CustomFieldTypeChoices.TYPE_TEXT,
            initial_value=12345,  # int in a TEXT field → badtype → type_reset
        )
        self.assertTrue(
            any("cf_cleanup.type_reset" in msg and location.name in msg for msg in self.log_lines),
            f"Expected type_reset log containing {location.name!r}; got: {self.log_lines}",
        )

    def test_logging__dryrun__provision__shows_would_message_and_no_mutation(self):
        """dryrun=True: provision emits 'Would set' log and rolls back — data is unchanged."""
        location, _ = self._setup_cf_scenario(dryrun=True)
        self.assertTrue(
            any("Would set" in msg and "cf_cleanup.provision" in msg for msg in self.log_lines),
            f"Expected 'Would set' provision log; got: {self.log_lines}",
        )
        # Transaction was rolled back — key must still be absent.
        self.assertNotIn("test_cf", location._custom_field_data)

    def test_logging__dryrun__scope_sweep__shows_would_message_and_no_mutation(self):
        """dryrun=True: scope sweep emits 'Would set to null' log and rolls back — key is still present."""
        location, _ = self._setup_cf_scenario(
            exclude_from_scope=True,
            initial_value="some-value",
            dryrun=True,
        )
        self.assertTrue(
            any("Would set" in msg and "cf_cleanup.scope_sweep" in msg for msg in self.log_lines),
            f"Expected 'Would set to null' scope_sweep log; got: {self.log_lines}",
        )
        # Transaction was rolled back — key must still be present with original value.
        self.assertIn("test_cf", location._custom_field_data)

    def test_logging__corrupt_custom_field_data__warns(self):
        """Orphan sweep logs a WARNING and skips rows where _custom_field_data is not a dict."""
        location_type = LocationType.objects.create(name="LT 1")
        location_status = Status.objects.get_for_model(Location).first()
        location = Location.objects.create(
            name="Test Location",
            location_type=location_type,
            status=location_status,
        )
        # Forcibly corrupt _custom_field_data to a JSON array to simulate data corruption;
        # bypass model validation with a direct ORM update.
        Location.objects.filter(pk=location.pk).update(_custom_field_data=["corrupt"])
        location.refresh_from_db()
        self.assertEqual(location._custom_field_data, ["corrupt"])

        # Remove all active CFs so the provision loop is a no-op and only the orphan sweep runs.
        # (Signals enqueue jobs that don't execute in TransactionTestCase, so this is safe.)
        CustomField.objects.all().delete()

        self.reset_logs()
        cleanup_custom_field_data()  # is_all=True, safe_change=False → orphan sweep runs

        self.assertLogKey("data corruption")

    def test_provision_field_task(self):
        # Reconnect the m2m signal so content_types.set() triggers enqueue_custom_field_job.
        m2m_changed.connect(handle_cf_removed_obj_types, sender=CustomField.content_types.through)

        location_type = LocationType.objects.create(name="Root Type 1")
        location = Location(name="Location 1", location_type=location_type, status=self.location_status)
        location.save()

        # Outside web_request_context: user=None → signal handler logs error, job not enqueued.
        cf = CustomField(label="CF1", type=CustomFieldTypeChoices.TYPE_TEXT, default="Foo")
        cf.save()
        cf.content_types.set([self.obj_type])

        location.refresh_from_db()
        self.assertNotIn("cf1", location.cf)  # NOT provisioned — no user

        # Inside web_request_context: job enqueued → provisioned + ObjectChange.
        with web_request_context(self.user):
            cf2 = CustomField(label="CF2", type=CustomFieldTypeChoices.TYPE_TEXT, default="Bar")
            cf2.save()
            cf2.content_types.set([self.obj_type])

            location.refresh_from_db()
            self.assertEqual(location.cf["cf2"], "Bar")

        oc_list = get_changes_for_model(location).order_by("pk")
        self.assertEqual(len(oc_list), 1)
        self.assertEqual(oc_list[0].changed_object, location)
        self.assertEqual(oc_list[0].change_context_detail, ProvisionCustomField.class_path)
        self.assertEqual(oc_list[0].user, self.user)

        # Verify that provision_field initializes the key to null on out-of-scope objects.
        cf_scoped = CustomField(label="CF3", type=CustomFieldTypeChoices.TYPE_TEXT, default="Scoped")
        cf_scoped.save()
        cf_scoped.content_types.set([self.obj_type])
        # Restrict CF3 to location_type (Root Type 1); location_out is out-of-scope.
        location_type_out = LocationType.objects.create(name="LT Out")
        location_out = Location(name="Location Out", location_type=location_type_out, status=self.location_status)
        location_out.save()
        cf_scoped.scope_filter = {"location_type": [str(location_type.pk)]}
        cf_scoped.save()
        provision_field(cf_scoped.pk, [self.obj_type.pk])

        location.refresh_from_db()
        location_out.refresh_from_db()

        self.assertEqual(location.cf["cf3"], "Scoped")  # in-scope → default applied
        self.assertIn("cf3", location_out._custom_field_data)  # out-of-scope → key present
        self.assertIsNone(location_out._custom_field_data["cf3"])  # out-of-scope → value is null

    def test_delete_custom_field_data_task(self):
        cf_1 = CustomField(label="CF1", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf_1.save()
        cf_1.content_types.set([self.obj_type])
        cf_2 = CustomField(label="CF2", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf_2.save()
        cf_2.content_types.set([self.obj_type])
        location_type = LocationType.objects.create(name="Root Type 2")
        location = Location(
            name="Location 1",
            location_type=location_type,
            status=self.location_status,
            _custom_field_data={"cf1": "foo", "cf2": "bar"},
        )
        location.save()

        # Outside web_request_context: user=None → job not enqueued → data stays.
        self.reset_logs()
        cf_1.delete()
        location.refresh_from_db()
        self.assertIn("cf1", location._custom_field_data)  # NOT cleaned up
        self.assertLogKey("Cannot enqueue")  # enqueue_custom_field_job logged an error

        # Inside web_request_context: job enqueued → data cleaned + ObjectChange.
        with web_request_context(self.user):
            cf_2.delete()
            location.refresh_from_db()
            self.assertNotIn("cf2", location._custom_field_data)

        oc_list = get_changes_for_model(location).order_by("pk")
        self.assertEqual(len(oc_list), 1)
        self.assertEqual(oc_list[0].changed_object, location)
        self.assertEqual(oc_list[0].change_context_detail, DeleteCustomFieldData.class_path)
        self.assertEqual(oc_list[0].user, self.user)

    def test_clear_custom_field_data_task(self):
        # Reconnect the m2m signal so content_types.clear() triggers enqueue_custom_field_job.
        m2m_changed.connect(handle_cf_removed_obj_types, sender=CustomField.content_types.through)

        cf_1 = CustomField.objects.create(label="CF1", type=CustomFieldTypeChoices.TYPE_TEXT)
        cf_1.content_types.set([self.obj_type])
        location_type = LocationType.objects.create(name="Root Type 2")
        location = Location.objects.create(
            name="Location 1",
            location_type=location_type,
            status=self.location_status,
            _custom_field_data={"cf1": "foo"},
        )

        # Inside web_request_context: content_types.clear() fires m2m signal → job enqueued.
        with web_request_context(self.user):
            cf_1.content_types.clear()
            location.refresh_from_db()
            self.assertNotIn("cf1", location.cf)

        oc_list = get_changes_for_model(location)
        self.assertEqual(len(oc_list), 1)
        self.assertEqual(oc_list[0].changed_object, location)
        self.assertEqual(oc_list[0].change_context_detail, DeleteCustomFieldData.class_path)
        self.assertEqual(oc_list[0].user, self.user)

    def test_update_custom_field_choice_data_task(self):
        cf = CustomField(label="CF1", type=CustomFieldTypeChoices.TYPE_SELECT)
        cf.save()
        cf.content_types.set([self.obj_type])

        choice = CustomFieldChoice(custom_field=cf, value="Foo")
        choice.save()
        location_type = LocationType.objects.create(name="Root Type 3")
        location = Location(
            name="Location 1",
            location_type=location_type,
            status=self.location_status,
            _custom_field_data={"cf1": "Foo"},
        )
        location.save()

        # Inside web_request_context: choice.save() auto-triggers data migration.
        with web_request_context(self.user):
            choice.value = "Bar"
            choice.save()

            location.refresh_from_db()
            self.assertEqual(location.cf["cf1"], "Bar")

            choice.value = "FizzBuzz"
            choice.save()

            location.refresh_from_db()
            self.assertEqual(location.cf["cf1"], "FizzBuzz")

        oc_list = get_changes_for_model(location).order_by("pk")
        self.assertEqual(len(oc_list), 2)
        self.assertEqual(oc_list[0].change_context_detail, UpdateCustomFieldChoiceData.class_path)
        self.assertEqual(oc_list[0].user, self.user)
        self.assertEqual(oc_list[1].change_context_detail, UpdateCustomFieldChoiceData.class_path)
        self.assertEqual(oc_list[1].user, self.user)

    def test_update_custom_field_choice_data_task_multiselect(self):
        """update_custom_field_choice_data with TYPE_MULTISELECT + change_context creates ObjectChange records."""
        cf = CustomField(label="CF MS", type=CustomFieldTypeChoices.TYPE_MULTISELECT)
        cf.save()
        cf.content_types.set([self.obj_type])

        choice_foo = CustomFieldChoice(custom_field=cf, value="Foo")
        choice_foo.save()
        CustomFieldChoice(custom_field=cf, value="Bar").save()

        location_type = LocationType.objects.create(name="Root Type MS")
        location = Location(
            name="Location MS",
            location_type=location_type,
            status=self.location_status,
            _custom_field_data={"cf_ms": ["Foo", "Bar"]},
        )
        location.save()

        # Inside web_request_context: choice.save() auto-triggers MULTISELECT data migration + ObjectChange.
        with web_request_context(self.user):
            choice_foo.value = "Baz"
            choice_foo.save()

            location.refresh_from_db()
            self.assertEqual(sorted(location.cf["cf_ms"]), ["Bar", "Baz"])

            choice_foo.value = "Qux"
            choice_foo.save()

            location.refresh_from_db()
            self.assertEqual(sorted(location.cf["cf_ms"]), ["Bar", "Qux"])

        oc_list = get_changes_for_model(location).order_by("pk")
        self.assertEqual(len(oc_list), 2)
        self.assertEqual(oc_list[0].change_context_detail, UpdateCustomFieldChoiceData.class_path)
        self.assertEqual(oc_list[0].user, self.user)
        self.assertEqual(oc_list[1].change_context_detail, UpdateCustomFieldChoiceData.class_path)
        self.assertEqual(oc_list[1].user, self.user)


class CustomFieldDefensiveCoverage(TestCase):
    """
    Covers defensive / error-handling code paths in nautobot.extras.customfields
    that are not reached by the matrix scenario tests.

    Not covered here (require impractical setup):
      - model_class() returning None (orphaned ContentType for uninstalled app)
      - chunk-flush at >=1000 objects
      - dead branch: isinstance(new_value, list) when field.type == TYPE_SELECT
    """

    def setUp(self):
        self.content_type = ContentType.objects.get_for_model(Location)
        location_type = LocationType.objects.create(name="CF-Defensive-LT")
        location_status = Status.objects.get_for_model(Location).first()
        self.location = Location.objects.create(
            name="cf-defensive-loc", location_type=location_type, status=location_status
        )

    def test_is_badtype_date_multiselect_json(self):
        """_is_badtype: TYPE_DATE, TYPE_MULTISELECT, and TYPE_JSON (fallback) branches."""
        cf_date = CustomField(type=CustomFieldTypeChoices.TYPE_DATE, label="d", key="d")
        self.assertFalse(_is_badtype(cf_date, "2024-01-01"))
        self.assertFalse(_is_badtype(cf_date, date(2024, 1, 1)))
        self.assertTrue(_is_badtype(cf_date, 42))

        cf_multi = CustomField(type=CustomFieldTypeChoices.TYPE_MULTISELECT, label="m", key="m")
        self.assertFalse(_is_badtype(cf_multi, ["a", "b"]))
        self.assertTrue(_is_badtype(cf_multi, "a"))

        cf_json = CustomField(type=CustomFieldTypeChoices.TYPE_JSON, label="j", key="j")
        self.assertFalse(_is_badtype(cf_json, {"any": "thing"}))
        self.assertFalse(_is_badtype(cf_json, 42))

    def test_helpers_no_name_field(self):
        """_pks_and_display and _count_and_display fall back to str(pk) for models with no 'name' field."""

        qs = get_user_model().objects.all()
        pks, _ = _pks_and_display(qs)
        self.assertIsInstance(pks, list)
        count, _ = _count_and_display(qs)
        self.assertEqual(count, get_user_model().objects.count())

    def test_update_choice_data_field_not_found(self):
        """update_custom_field_choice_data raises DoesNotExist for an unknown field_id."""
        with self.assertRaises(CustomField.DoesNotExist):
            update_custom_field_choice_data(uuid.uuid4(), "old", "new")

    def test_update_choice_data_select_no_matches(self):
        """UPDATE SELECT: no objects have old_value — logs debug, returns True."""
        cf = CustomField.objects.create(
            label="sel-no-match",
            type=CustomFieldTypeChoices.TYPE_SELECT,
            key="sel_no_match_def",
        )
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidA")
        cf.default = "ValidA"
        cf.save()
        cf.content_types.set([self.content_type])

        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={cf.key: "ValidA"})

        with self.assertLogs("nautobot.extras.customfields", level="DEBUG") as cm:
            result = update_custom_field_choice_data(cf.pk, "NonExistentValue", "ValidA")
        self.assertTrue(result)
        self.assertTrue(
            any(
                f"No location objects had value 'NonExistentValue' for custom field `{cf.key}`." in msg
                for msg in cm.output
            )
        )

        self.location.refresh_from_db()
        self.assertEqual(self.location._custom_field_data[cf.key], "ValidA")

    def test_update_choice_data_select_same_value_skipped(self):
        """UPDATE SELECT: old_value == new_value guard skips the update call."""
        cf = CustomField.objects.create(
            label="sel-same-val",
            type=CustomFieldTypeChoices.TYPE_SELECT,
            key="sel_same_val_def",
            default=None,
        )
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidA")
        cf.content_types.set([self.content_type])
        # Put a value not in choices on the location; since default is None, new_value=None.
        # JSON null leaks through __in exclude, so old_value=None == new_value=None → skip.
        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={"sel_same_val_def": None})
        result = update_custom_field_choice_data(cf.pk, None, None)
        self.assertTrue(result)

    def test_update_choice_data_multiselect_null_old_value(self):
        """UPDATE MULTISELECT: old_value=None removes nulls from lists."""
        cf = CustomField.objects.create(
            label="multi-null-old",
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            key="multi_null_old_def",
        )
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidA")
        cf.content_types.set([self.content_type])
        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={"multi_null_old_def": [None, "ValidA"]})
        with self.assertLogs("nautobot.extras.customfields", level="INFO") as cm:
            result = update_custom_field_choice_data(cf.pk, None, "ValidA")
        self.assertTrue(result)
        self.assertTrue(any("Updated" in msg for msg in cm.output))

        self.location.refresh_from_db()
        self.assertEqual(self.location._custom_field_data["multi_null_old_def"], ["ValidA"])

    def test_update_choice_data_multiselect_non_list_skipped(self):
        """UPDATE MULTISELECT: objects whose stored value is not a list are skipped."""
        cf = CustomField.objects.create(
            label="multi-corrupt",
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            key="multi_corrupt_def",
        )
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidA")
        cf.content_types.set([self.content_type])
        # Corrupt the data: stored as a plain string instead of a list
        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={"multi_corrupt_def": "not-a-list"})
        with self.assertLogs("nautobot.extras.customfields", level="WARNING") as cm:
            result = update_custom_field_choice_data(cf.pk, "not-a-list", "ValidA")
        self.assertTrue(result)
        self.assertTrue(any("Skipping" in msg for msg in cm.output))

        self.location.refresh_from_db()
        self.assertEqual(self.location._custom_field_data["multi_corrupt_def"], "not-a-list")

    def test_update_choice_data_multiselect_list_default(self):
        """UPDATE MULTISELECT: new_value is extracted from list default."""
        cf = CustomField.objects.create(
            label="multi-list-default",
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            key="multi_list_default_def",
        )
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidA")
        CustomFieldChoice.objects.create(custom_field=cf, value="ValidB")
        cf.default = ["ValidA"]
        cf.save()
        cf.content_types.set([self.content_type])
        Location.objects.filter(pk=self.location.pk).update(
            _custom_field_data={"multi_list_default_def": ["ValidB", "StaleChoice"]}
        )
        result = update_custom_field_choice_data(cf.pk, "StaleChoice", "ValidA")
        self.assertTrue(result)

        self.location.refresh_from_db()
        self.assertEqual(self.location._custom_field_data["multi_list_default_def"], ["ValidB", "ValidA"])

    def test_update_choice_data_unknown_type_raises(self):
        """update_custom_field_choice_data raises ValueError for non-SELECT/MULTISELECT types."""
        cf = CustomField.objects.create(
            label="txt-def",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            key="txt_def_key",
        )
        cf.content_types.set([self.content_type])
        with self.assertRaises(ValueError):
            update_custom_field_choice_data(cf.pk, "old", "new")

    def test_delete_verbose_logs_deletions(self):
        """delete_custom_field_data verbose=True logs each deletion via INFO."""
        self.location._custom_field_data["verbose_del_key"] = "val"
        self.location.save()
        with self.assertLogs("nautobot.extras.customfields", level="INFO") as cm:
            delete_custom_field_data("verbose_del_key", [self.content_type.pk], verbose=True)
        self.assertTrue(any("cf_cleanup.orphan_sweep" in line for line in cm.output))

    def test_delete_no_objects_logs_debug(self):
        """delete_custom_field_data when no objects have the key logs a DEBUG message."""
        with self.assertLogs("nautobot.extras.customfields", level="DEBUG") as cm:
            delete_custom_field_data("nonexistent_key_abc", [self.content_type.pk])
        self.assertTrue(any("No objects had values" in line for line in cm.output))

    def test_provision_field_not_found(self):
        """provision_field raises CustomField.DoesNotExist for an unknown field_id."""
        with self.assertRaises(CustomField.DoesNotExist):
            provision_field(uuid.uuid4(), [self.content_type.pk])

    def test_orphaned_keys_removed(self):
        """cleanup_custom_field_data removes JSON keys with no matching CustomField."""
        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={"orphaned_xyz": "value"})
        self.location.refresh_from_db()
        self.assertIn("orphaned_xyz", self.location._custom_field_data)

        cleanup_custom_field_data()

        self.location.refresh_from_db()
        self.assertNotIn("orphaned_xyz", self.location._custom_field_data)

    def test_dryrun_required_null_to_default_logs_would_change(self):
        """cleanup_custom_field_data dryrun logs 'Would set' for required+default fields with JSON-null values."""
        cf = CustomField.objects.create(
            label="req-default-cf",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            key="req_default_def",
            required=True,
            default="fallback",
        )
        cf.content_types.set([self.content_type])
        # key present with JSON null — bypasses __isnull=True, caught by has_key + None filter
        Location.objects.filter(pk=self.location.pk).update(_custom_field_data={"req_default_def": None})
        with self.assertLogs("nautobot.extras.customfields", level="INFO") as cm:
            cleanup_custom_field_data(field_id=cf.pk, dryrun=True)
        self.assertTrue(any("Would set" in line for line in cm.output))


class CustomFieldTableTest(TestCase):
    """
    Test inclusion of custom fields in object table views.
    """

    def setUp(self):
        content_type = ContentType.objects.get_for_model(Location)

        # Text custom field
        cf_text = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label="Text Field", default="foo")
        cf_text.validated_save()
        cf_text.content_types.set([content_type])

        # Integer custom field
        cf_integer = CustomField(type=CustomFieldTypeChoices.TYPE_INTEGER, label="Number Field", default=123)
        cf_integer.validated_save()
        cf_integer.content_types.set([content_type])

        # Boolean custom field
        cf_boolean = CustomField(
            type=CustomFieldTypeChoices.TYPE_BOOLEAN,
            label="Boolean Field",
            default=False,
        )
        cf_boolean.validated_save()
        cf_boolean.content_types.set([content_type])

        # Date custom field
        cf_date = CustomField(
            type=CustomFieldTypeChoices.TYPE_DATE,
            label="Date Field",
            default="2020-01-01",
        )
        cf_date.validated_save()
        cf_date.content_types.set([content_type])

        # Datetime custom field
        cf_datetime = CustomField(
            type=CustomFieldTypeChoices.TYPE_DATETIME,
            label="Datetime Field",
            default="2020-01-01T12:00:00Z",
        )
        cf_datetime.validated_save()
        cf_datetime.content_types.set([content_type])

        # URL custom field
        cf_url = CustomField(
            type=CustomFieldTypeChoices.TYPE_URL,
            label="URL Field",
            default="http://example.com/1",
        )
        cf_url.validated_save()
        cf_url.content_types.set([content_type])

        # Select custom field
        cf_select = CustomField(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="Choice Field",
        )
        cf_select.validated_save()
        cf_select.content_types.set([content_type])
        CustomFieldChoice.objects.create(custom_field=cf_select, value="Foo")
        CustomFieldChoice.objects.create(custom_field=cf_select, value="Bar")
        CustomFieldChoice.objects.create(custom_field=cf_select, value="Baz")
        cf_select.default = "Foo"
        cf_select.validated_save()

        # Multi-select custom field
        cf_multi_select = CustomField(
            type=CustomFieldTypeChoices.TYPE_MULTISELECT,
            label="Multi Choice Field",
        )
        cf_multi_select.validated_save()
        cf_multi_select.content_types.set([content_type])
        CustomFieldChoice.objects.create(custom_field=cf_multi_select, value="Foo")
        CustomFieldChoice.objects.create(custom_field=cf_multi_select, value="Bar")
        CustomFieldChoice.objects.create(custom_field=cf_multi_select, value="Baz")
        cf_multi_select.default = ["Foo", "Bar"]
        cf_multi_select.validated_save()

        # JSON custom field
        cf_json = CustomField(
            type=CustomFieldTypeChoices.TYPE_JSON,
            label="JSON Field",
        )
        cf_json.validated_save()
        cf_json.content_types.set([content_type])

        # Markdown custom field
        cf_markdown = CustomField(
            type=CustomFieldTypeChoices.TYPE_MARKDOWN,
            label="Markdown Field",
        )
        cf_markdown.validated_save()
        cf_markdown.content_types.set([content_type])

        statuses = Status.objects.get_for_model(Location)

        # Create a location
        location_type = LocationType.objects.create(name="Root Type 4")
        self.location = Location.objects.create(
            name="Location Custom", status=statuses.first(), location_type=location_type
        )

        # Assign custom field values for location
        self.location._custom_field_data = {
            cf_text.key: "bar",
            cf_integer.key: 456,
            cf_boolean.key: True,
            cf_date.key: "2020-01-02",
            cf_datetime.key: "2020-01-02T12:00:00Z",
            cf_url.key: "http://example.com/2",
            cf_select.key: "Bar",
            cf_multi_select.key: ["Bar", "Baz"],
            cf_json.key: {"hello": "world"},
            cf_markdown.key: "## Heading",
        }
        self.location.validated_save()

        # Create a second location
        self.location_2 = Location.objects.create(
            name="Location Custom 2", status=statuses.first(), location_type=location_type
        )

        # Assign custom field values for location 2
        self.location_2._custom_field_data = {
            cf_text.key: "<script></script>",
            cf_integer.key: 0,
            cf_boolean.key: False,
            cf_date.key: None,
            cf_datetime.key: None,
            cf_url.key: "",
            cf_select.key: None,
            cf_multi_select.key: [],
            cf_json.key: {},
            cf_markdown.key: "",
        }
        self.location_2.validated_save()

        self.maxDiff = None

    def test_custom_field_table_render(self):
        queryset = Location.objects.filter(name__in=[self.location.name, self.location_2.name])
        location_table = LocationTable(queryset)

        custom_column_expected = {
            "text_field": "bar",
            "number_field": 456,
            "boolean_field": '<span class="text-success"><i class="mdi mdi-check-bold" title="Yes"></i></span>',
            "date_field": "2020-01-02",
            "datetime_field": "2020-01-02T12:00:00Z",
            "url_field": '<a href="http://example.com/2">http://example.com/2</a>',
            "choice_field": '<span class="badge bg-secondary">Bar</span>',
            "multi_choice_field": (
                '<span class="badge bg-secondary">Bar</span> <span class="badge bg-secondary">Baz</span>'
            ),
            "json_field": '<pre><code class="language-json">{\n&quot;hello&quot;: &quot;world&quot;\n}</code></pre>',
            "markdown_field": "<h2>Heading</h2>",
        }

        bound_row = location_table.rows[0]

        for col_name, col_expected_value in custom_column_expected.items():
            with self.subTest(col_name=col_name, col_expected_value=col_expected_value):
                internal_col_name = "cf_" + col_name
                custom_column = location_table.base_columns.get(internal_col_name)
                self.assertIsNotNone(custom_column, internal_col_name)
                self.assertIsInstance(custom_column, CustomFieldColumn)

                rendered_value = bound_row.get_cell(internal_col_name)  # pylint: disable=no-member
                self.assertHTMLEqual(str(rendered_value), str(col_expected_value))

        custom_column_expected_2 = {
            "text_field": "<script></script>",
            "number_field": 0,
            "boolean_field": '<span class="text-danger"><i class="mdi mdi-close-thick" title="No"></i></span>',
            "date_field": '<span class="text-secondary">&mdash;</span>',
            "datetime_field": '<span class="text-secondary">&mdash;</span>',
            "url_field": '<span class="text-secondary">&mdash;</span>',
            "choice_field": '<span class="text-secondary">&mdash;</span>',
            "multi_choice_field": '<span class="text-secondary">&mdash;</span>',
            "json_field": '<pre><code class="language-json">{}</code></pre>',
            "markdown_field": '<span class="text-secondary">&mdash;</span>',
        }

        bound_row = location_table.rows[1]

        for col_name, col_expected_value in custom_column_expected_2.items():
            with self.subTest(col_name=col_name, col_expected_value=col_expected_value):
                internal_col_name = "cf_" + col_name
                custom_column = location_table.base_columns.get(internal_col_name)
                self.assertIsNotNone(custom_column, internal_col_name)
                self.assertIsInstance(custom_column, CustomFieldColumn)

                rendered_value = bound_row.get_cell(internal_col_name)  # pylint: disable=no-member
                self.assertHTMLEqual(str(rendered_value), str(col_expected_value))

    def test_custom_field_table_render_url_with_disallowed_scheme(self):
        """A stored URL value whose scheme is not allowed (e.g. saved before validation existed) renders as text."""
        self.location._custom_field_data["url_field"] = "javascript:alert(1)"
        self.location.save()  # bypass validation to simulate a pre-existing value
        location_table = LocationTable(Location.objects.filter(pk=self.location.pk))
        rendered_value = str(location_table.rows[0].get_cell("cf_url_field"))  # pylint: disable=no-member
        self.assertNotIn("<a", rendered_value)
        self.assertEqual(rendered_value, "javascript:alert(1)")


class CustomFieldFilterFormTest(TestCase):
    def test_custom_filter_form(self):
        """Assert CustomField renders the appropriate filter form field"""
        rack_ct = ContentType.objects.get_for_model(Rack)
        ct_field = CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_SELECT, label="Select Field")
        ct_field.content_types.set([rack_ct])
        CustomFieldChoice.objects.create(custom_field=ct_field, value="Foo")
        CustomFieldChoice.objects.create(custom_field=ct_field, value="Bar")
        CustomFieldChoice.objects.create(custom_field=ct_field, value="Baz")
        filterform = RackFilterForm()
        self.assertIsInstance(filterform["cf_select_field"].field, ChoiceField)
        self.assertIsInstance(filterform["cf_select_field"].field.widget, StaticSelect2)
