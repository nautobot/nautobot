import inspect
import sys
from unittest import mock

from django import forms as django_forms
from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.http import QueryDict
from django.test import override_settings, tag
from django.urls import reverse
from django_filters.filterset import FilterSet
from netaddr import IPNetwork

from nautobot.circuits import models as circuits_models
from nautobot.core import filters, forms, testing
from nautobot.core.utils import requests
from nautobot.core.utils.filtering import get_filterset_parameter_form_field
from nautobot.dcim import filters as dcim_filters, forms as dcim_forms, models as dcim_models
from nautobot.dcim.tests import test_views
from nautobot.extras import filters as extras_filters, models as extras_models
from nautobot.ipam import forms as ipam_forms, models as ipam_models
from nautobot.tenancy import models as tenancy_models


class ExpandIPAddress(testing.TestCase):
    """
    Validate the operation of expand_ipaddress_pattern().
    """

    def test_ipv4_range(self):
        input_ = "1.2.3.[9-10]/32"
        output = sorted(
            [
                "1.2.3.9/32",
                "1.2.3.10/32",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 4)), output)

    def test_ipv4_set(self):
        input_ = "1.2.3.[4,44]/32"
        output = sorted(
            [
                "1.2.3.4/32",
                "1.2.3.44/32",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 4)), output)

    def test_ipv4_multiple_ranges(self):
        input_ = "1.[9-10].3.[9-11]/32"
        output = sorted(
            [
                "1.9.3.9/32",
                "1.9.3.10/32",
                "1.9.3.11/32",
                "1.10.3.9/32",
                "1.10.3.10/32",
                "1.10.3.11/32",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 4)), output)

    def test_ipv4_multiple_sets(self):
        input_ = "1.[2,22].3.[4,44]/32"
        output = sorted(
            [
                "1.2.3.4/32",
                "1.2.3.44/32",
                "1.22.3.4/32",
                "1.22.3.44/32",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 4)), output)

    def test_ipv4_set_and_range(self):
        input_ = "1.[2,22].3.[9-11]/32"
        output = sorted(
            [
                "1.2.3.9/32",
                "1.2.3.10/32",
                "1.2.3.11/32",
                "1.22.3.9/32",
                "1.22.3.10/32",
                "1.22.3.11/32",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 4)), output)

    def test_ipv6_range(self):
        input_ = "fec::abcd:[9-b]/64"
        output = sorted(
            [
                "fec::abcd:9/64",
                "fec::abcd:a/64",
                "fec::abcd:b/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_ipv6_range_multichar_field(self):
        input_ = "fec::abcd:[f-11]/64"
        output = sorted(
            [
                "fec::abcd:f/64",
                "fec::abcd:10/64",
                "fec::abcd:11/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_ipv6_set(self):
        input_ = "fec::abcd:[9,ab]/64"
        output = sorted(
            [
                "fec::abcd:9/64",
                "fec::abcd:ab/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_ipv6_multiple_ranges(self):
        input_ = "fec::[1-2]bcd:[9-b]/64"
        output = sorted(
            [
                "fec::1bcd:9/64",
                "fec::1bcd:a/64",
                "fec::1bcd:b/64",
                "fec::2bcd:9/64",
                "fec::2bcd:a/64",
                "fec::2bcd:b/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_ipv6_multiple_sets(self):
        input_ = "fec::[a,f]bcd:[9,ab]/64"
        output = sorted(
            [
                "fec::abcd:9/64",
                "fec::abcd:ab/64",
                "fec::fbcd:9/64",
                "fec::fbcd:ab/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_ipv6_set_and_range(self):
        input_ = "fec::[dead,beaf]:[9-b]/64"
        output = sorted(
            [
                "fec::dead:9/64",
                "fec::dead:a/64",
                "fec::dead:b/64",
                "fec::beaf:9/64",
                "fec::beaf:a/64",
                "fec::beaf:b/64",
            ]
        )

        self.assertEqual(sorted(forms.expand_ipaddress_pattern(input_, 6)), output)

    def test_invalid_address_version(self):
        with self.assertRaisesRegex(Exception, "Invalid IP address version: 5"):
            sorted(forms.expand_ipaddress_pattern(None, 5))

    def test_invalid_non_pattern(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.4/32", 4))

    def test_invalid_range(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[4-]/32", 4))

        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[-4]/32", 4))

        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[4--5]/32", 4))

    def test_invalid_range_bounds(self):
        self.assertEqual(sorted(forms.expand_ipaddress_pattern("1.2.3.[4-3]/32", 6)), [])

    def test_invalid_set(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[4]/32", 4))

        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[4,]/32", 4))

        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[,4]/32", 4))

        with self.assertRaises(ValueError):
            sorted(forms.expand_ipaddress_pattern("1.2.3.[4,,5]/32", 4))


class ExpandAlphanumeric(testing.TestCase):
    """
    Validate the operation of expand_alphanumeric_pattern().
    """

    def test_range_numberic(self):
        input_ = "r[9-11]a"
        output = sorted(
            [
                "r9a",
                "r10a",
                "r11a",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_range_numeric_leading_zeros(self):
        input_ = "r[01-03]a"
        output = sorted(
            [
                "r01a",
                "r02a",
                "r03a",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_range_numeric_leading_zeros_wider_end(self):
        """Test that leading zeros are preserved when the end value is wider than the start."""
        input_ = "r[01-100]a"
        output = [f"r{str(i).zfill(3)}a" for i in range(1, 101)]

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), sorted(output))

    def test_range_numeric_leading_zeros_multiple_ranges(self):
        """Test that leading zeros work with multiple alphanumeric ranges."""
        input_ = "[A-C][01-03]"
        output = sorted(
            [
                "A01",
                "A02",
                "A03",
                "B01",
                "B02",
                "B03",
                "C01",
                "C02",
                "C03",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_range_alpha(self):
        input_ = "[r-t]1a"
        output = sorted(
            [
                "r1a",
                "s1a",
                "t1a",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_set(self):
        input_ = "[r,t]1a"
        output = sorted(
            [
                "r1a",
                "t1a",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_set_multichar(self):
        input_ = "[ra,tb]1a"
        output = sorted(
            [
                "ra1a",
                "tb1a",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_multiple_ranges(self):
        input_ = "[r-t]1[a-b]"
        output = sorted(
            [
                "r1a",
                "r1b",
                "s1a",
                "s1b",
                "t1a",
                "t1b",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_multiple_sets(self):
        input_ = "[ra,tb]1[ax,by]"
        output = sorted(
            [
                "ra1ax",
                "ra1by",
                "tb1ax",
                "tb1by",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_set_and_range(self):
        input_ = "[ra,tb]1[a-c]"
        output = sorted(
            [
                "ra1a",
                "ra1b",
                "ra1c",
                "tb1a",
                "tb1b",
                "tb1c",
            ]
        )

        self.assertEqual(sorted(forms.expand_alphanumeric_pattern(input_)), output)

    def test_invalid_non_pattern(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r9a"))

    def test_invalid_range(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[8-]a"))

        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[-8]a"))

        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[8--9]a"))

    def test_invalid_range_alphanumeric(self):
        self.assertEqual(sorted(forms.expand_alphanumeric_pattern("r[9-a]a")), [])
        self.assertEqual(sorted(forms.expand_alphanumeric_pattern("r[a-9]a")), [])

    def test_invalid_range_bounds(self):
        self.assertEqual(sorted(forms.expand_alphanumeric_pattern("r[9-8]a")), [])
        self.assertEqual(sorted(forms.expand_alphanumeric_pattern("r[b-a]a")), [])

    def test_invalid_range_len(self):
        with self.assertRaises(django_forms.ValidationError):
            sorted(forms.expand_alphanumeric_pattern("r[a-bb]a"))

    def test_invalid_set(self):
        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[a]a"))

        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[a,]a"))

        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[,a]a"))

        with self.assertRaises(ValueError):
            sorted(forms.expand_alphanumeric_pattern("r[a,,b]a"))


class AddFieldToFormClassTest(testing.TestCase):
    def test_field_added(self):
        """
        Test adding of a new field to an existing form.
        """
        new_form_field = django_forms.CharField(required=False, label="Added Field Description")
        new_form_field_name = "added_form_field_name"
        self.assertNotIn(new_form_field_name, ipam_forms.ServiceFilterForm().fields.keys())
        forms.add_field_to_filter_form_class(ipam_forms.ServiceFilterForm, new_form_field_name, new_form_field)
        try:
            self.assertIn(new_form_field_name, ipam_forms.ServiceFilterForm().fields.keys())
        finally:
            # Avoid test leakage
            del ipam_forms.ServiceFilterForm.base_fields[new_form_field_name]  # pylint: disable=no-member

    def test_field_validation(self):
        """
        Test that the helper function performs validation on field to be added:
            - Name collission not permitted
            - Field must be inheriting from django.forms.Field
        """
        with self.assertRaises(TypeError):
            forms.add_field_to_filter_form_class(
                ipam_forms.ServiceFilterForm, "my_custom_field_name", ipam_models.IPAddress
            )
        with self.assertRaises(AttributeError):
            forms.add_field_to_filter_form_class(
                ipam_forms.ServiceFilterForm,
                "ports",
                django_forms.CharField(required=False, label="Added Field Description"),
            )


class RestrictFormFieldsTest(testing.TestCase):
    """`restrict_form_fields()` limits every field's choices to the objects the user may view."""

    class TestForm(django_forms.Form):
        status = django_forms.ModelChoiceField(queryset=extras_models.Status.objects.all())
        user = django_forms.ModelChoiceField(queryset=get_user_model().objects.all())
        group = django_forms.ModelChoiceField(queryset=Group.objects.all())
        content_type = django_forms.ModelChoiceField(queryset=ContentType.objects.all())

    def setUp(self):
        super().setUp()
        self.visible_group = Group.objects.create(name="Visible Group")
        self.hidden_group = Group.objects.create(name="Hidden Group")
        self.other_user = get_user_model().objects.create(username="other-user")
        self.add_permissions("auth.view_group", constraints={"name": "Visible Group"})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_form_fields(self):
        form = self.TestForm()
        forms.restrict_form_fields(form, self.user)
        self.assertFalse(form.fields["status"].queryset.exists())  # No permission to view statuses at all
        self.assertQuerySetEqual(form.fields["user"].queryset, [self.user])  # A user may always view themselves
        self.assertQuerySetEqual(
            form.fields["group"].queryset.filter(pk__in=[self.visible_group.pk, self.hidden_group.pk]),
            [self.visible_group],
        )
        # Any user may view content types
        self.assertEqual(form.fields["content_type"].queryset.count(), ContentType.objects.count())


class DynamicModelChoiceFieldTest(testing.TestCase):
    """Tests for DynamicModelChoiceField."""

    def setUp(self):
        self.field = forms.DynamicModelChoiceField(queryset=ipam_models.IPAddress.objects.all())
        self.field_with_to_field_name = forms.DynamicModelChoiceField(
            queryset=ipam_models.IPAddress.objects.all(), to_field_name="address"
        )

    def test_prepare_value_invalid_uuid(self):
        """A nonexistent UUID PK value should be handled gracefully."""
        value = "c671a001-4c17-4ca1-80fd-fe1609bcadec"
        self.assertEqual(self.field.prepare_value(value), value)
        self.assertEqual(self.field_with_to_field_name.prepare_value(value), value)

    def test_prepare_value_valid_uuid(self):
        """A UUID PK referring to an actual object should be handled correctly."""
        ipaddr_status = extras_models.Status.objects.get_for_model(ipam_models.IPAddress).first()
        prefix_status = extras_models.Status.objects.get_for_model(ipam_models.Prefix).first()
        namespace = ipam_models.Namespace.objects.first()
        ipam_models.Prefix.objects.create(prefix="10.1.1.0/24", namespace=namespace, status=prefix_status)
        address = ipam_models.IPAddress.objects.create(address="10.1.1.1/24", namespace=namespace, status=ipaddr_status)
        self.assertEqual(self.field.prepare_value(address.pk), address.pk)
        self.assertEqual(self.field_with_to_field_name.prepare_value(address.pk), address.address)

    def test_prepare_value_valid_object(self):
        """An object reference should be handled correctly."""
        ipaddr_status = extras_models.Status.objects.get_for_model(ipam_models.IPAddress).first()
        prefix_status = extras_models.Status.objects.get_for_model(ipam_models.Prefix).first()
        namespace = ipam_models.Namespace.objects.first()
        ipam_models.Prefix.objects.create(prefix="10.1.1.0/24", namespace=namespace, status=prefix_status)
        address = ipam_models.IPAddress.objects.create(address="10.1.1.1/24", namespace=namespace, status=ipaddr_status)
        self.assertEqual(self.field.prepare_value(address), address.pk)
        self.assertEqual(self.field_with_to_field_name.prepare_value(address), address.address)

    def test_dropdown_sorted_by_name_by_default(self):
        """Models whose default ordering groups by a parent object are sorted by name in dropdowns."""
        for model in (
            tenancy_models.Tenant,
            dcim_models.PowerPanel,
            circuits_models.ProviderNetwork,
            extras_models.Job,
            extras_models.DynamicGroup,
        ):
            for field_class in (forms.DynamicModelChoiceField, forms.DynamicModelMultipleChoiceField):
                with self.subTest(model=model.__name__, field_class=field_class.__name__):
                    field = field_class(queryset=model.objects.all())
                    self.assertEqual(field.widget.attrs.get("data-query-param-sort"), '["name"]')

    def test_dropdown_keeps_model_ordering(self):
        """Models without a name, already ordered by name, or with deliberate ordering keep their own ordering."""
        for model in (
            ipam_models.IPAddress,  # no name field
            extras_models.Status,  # already ordered by name
            extras_models.Role,  # ordered by user-defined weight
            dcim_models.Location,  # tree model
            dcim_models.Device,  # natural ordering on name
            dcim_models.Interface,  # natural ordering on name
        ):
            with self.subTest(model=model.__name__):
                field = forms.DynamicModelChoiceField(queryset=model.objects.all())
                self.assertNotIn("data-query-param-sort", field.widget.attrs)

    def test_dropdown_explicit_sort_overrides_default(self):
        """An explicit sort in query_params takes precedence over the default name sort."""
        field = forms.DynamicModelChoiceField(
            queryset=tenancy_models.Tenant.objects.all(), query_params={"sort": "-name"}
        )
        self.assertEqual(field.widget.attrs.get("data-query-param-sort"), '["-name"]')


class DynamicModelMultipleChoiceFieldTest(testing.TestCase):
    """Tests for DynamicModelMultipleChoiceField."""

    def setUp(self):
        self.field = forms.DynamicModelMultipleChoiceField(queryset=ipam_models.IPAddress.objects.all())
        self.field_with_to_field_name = forms.DynamicModelMultipleChoiceField(
            queryset=ipam_models.IPAddress.objects.all(), to_field_name="address"
        )

    def test_prepare_value_multiple_str(self):
        """A list of string (UUID) values should be handled as-is."""
        values = ["c671a001-4c17-4ca1-80fd-fe1609bcadec", "097581e8-1fd5-444f-bbf4-46324e924826"]
        self.assertEqual(self.field.prepare_value(values), values)
        self.assertEqual(self.field_with_to_field_name.prepare_value(values), values)

    def test_prepare_value_multiple_object(self):
        """A list of object values should be translated to a list of PKs."""
        ipaddr_status = extras_models.Status.objects.get_for_model(ipam_models.IPAddress).first()
        prefix_status = extras_models.Status.objects.get_for_model(ipam_models.Prefix).first()
        namespace = ipam_models.Namespace.objects.first()
        ipam_models.Prefix.objects.create(prefix="10.1.1.0/24", namespace=namespace, status=prefix_status)
        address_1 = ipam_models.IPAddress.objects.create(
            address="10.1.1.1/24", namespace=namespace, status=ipaddr_status
        )
        address_2 = ipam_models.IPAddress.objects.create(
            address="10.1.1.2/24", namespace=namespace, status=ipaddr_status
        )
        self.assertEqual(
            self.field.prepare_value([address_1, address_2]),
            [address_1.pk, address_2.pk],
        )
        self.assertEqual(
            self.field_with_to_field_name.prepare_value([address_1, address_2]),
            [address_1.address, address_2.address],
        )


class MultiValueCharFieldTest(testing.TestCase):
    def setUp(self):
        self.filter = filters.MultiValueCharFilter()
        self.field = forms.MultiValueCharField()

    def test_field_class(self):
        """
        A MultiValueCharFilter should have a MultiValueCharField field_class attribute.
        """
        self.assertEqual(
            self.filter.field_class,
            forms.MultiValueCharField,
        )

    def test_to_python_single_str(self):
        """
        A single str value should be converted to a list containing a single str value.
        """
        self.assertEqual(
            self.field.to_python("device-1"),
            ["device-1"],
        )

    def test_to_python_multiple_str(self):
        """
        Multiple str values in a list should be handled as is.
        """
        self.assertEqual(
            self.field.to_python(["device-1", "device-2", "rack-1"]),
            ["device-1", "device-2", "rack-1"],
        )

    def test_get_bound_field_with_string_value(self):
        """A bare string value must render as a single choice, not be iterated character by character."""

        class TestForm(django_forms.Form):
            test_field = forms.MultiValueCharField(required=False)

        form = TestForm(data={"test_field": "192.168.0.0/16"})
        bound_field = form["test_field"]
        self.assertEqual(
            bound_field.field.widget.choices,
            [("192.168.0.0/16", "192.168.0.0/16")],
        )


class NumericArrayFieldTest(testing.TestCase):
    def setUp(self):
        super().setUp()
        # We need to use a field with required=False so we can test empty/None inputs
        self.field = dcim_forms.DeviceFilterForm().fields["device_redundancy_group_priority"]

    def test_valid_input(self):
        #  List of (input, expected output) tuples
        tests = [
            (None, []),
            ("", []),
            ("80,443-444", [80, 443, 444]),
            ("1024-1028,31337", [1024, 1025, 1026, 1027, 1028, 31337]),
            (["47-49", "103"], [47, 48, 49, 103]),
            ([231, 432, 313], [231, 313, 432]),
        ]
        for test, expected in tests:
            self.assertEqual(self.field.clean(test), expected)

    def test_invalid_input(self):
        tests = [
            "pizza",
            "-41",
            "[84,52,33]",
        ]
        for test in tests:
            with self.assertRaises(django_forms.ValidationError):
                self.field.clean(test)


class AddressFieldMixinTest(testing.TestCase):
    """Test cases for the AddressFieldMixin."""

    def setUp(self):
        """Setting up shared variables for the AddressFieldMixin."""
        ipaddr_status = extras_models.Status.objects.get_for_model(ipam_models.IPAddress).first()
        prefix_status = extras_models.Status.objects.get_for_model(ipam_models.Prefix).first()
        self.namespace = ipam_models.Namespace.objects.first()
        self.prefix, _ = ipam_models.Prefix.objects.get_or_create(
            prefix="10.0.0.0/24", namespace=self.namespace, defaults={"status": prefix_status}
        )
        self.ip, _ = ipam_models.IPAddress.objects.get_or_create(
            address="10.0.0.1/32", parent=self.prefix, defaults={"status": ipaddr_status}
        )
        self.initial = {"address": self.ip.address}

        with mock.patch("nautobot.core.forms.forms.forms.ModelForm.__init__") as mock_init:
            ip_none = ipam_models.IPAddress()
            forms.AddressFieldMixin(initial=self.initial, instance=ip_none)
            mock_init.assert_called_with(initial=self.initial, instance=ip_none)

    def test_address_instance(self):
        """Ensure override with computed field when initial kwargs for address is not passed in."""

        # Mock the django.forms.ModelForm __init__ function used in nautobot.core.forms.forms
        with mock.patch("nautobot.core.forms.forms.forms.ModelForm.__init__") as mock_init:
            forms.AddressFieldMixin(instance=self.ip)
            mock_init.assert_called_with(initial=self.initial, instance=self.ip)


class PrefixFieldMixinTest(testing.TestCase):
    """Test cases for the PrefixFieldMixin."""

    def setUp(self):
        """Setting up shared variables for the PrefixFieldMixin."""
        status = extras_models.Status.objects.get_for_model(ipam_models.Prefix).first()
        self.prefix = ipam_models.Prefix.objects.create(prefix=IPNetwork("10.0.0.0/24"), status=status)
        self.initial = {"prefix": self.prefix.prefix}

    def test_prefix_initial(self):
        """Ensure initial kwargs for prefix is passed through."""
        with mock.patch("nautobot.core.forms.forms.forms.ModelForm.__init__") as mock_init:
            prefix_none = ipam_models.Prefix()
            forms.PrefixFieldMixin(initial=self.initial, instance=prefix_none)
            mock_init.assert_called_with(initial=self.initial, instance=prefix_none)

    def test_prefix_instance(self):
        """Ensure override with computed field when initial kwargs for prefix is not passed in."""

        # Mock the django.forms.ModelForm __init__ function used in nautobot.core.forms.forms
        with mock.patch("nautobot.core.forms.forms.forms.ModelForm.__init__") as mock_init:
            forms.PrefixFieldMixin(instance=self.prefix)
            mock_init.assert_called_with(initial=self.initial, instance=self.prefix)


class MACAddressFieldTest(testing.TestCase):
    def test_valid_input(self):
        field = forms.MACAddressField()
        field.to_python("11:22:33:44:55:66")

    def test_invalid_input(self):
        field = forms.MACAddressField()
        with self.assertRaises(django_forms.ValidationError):
            field.to_python("11:22:33:44:55:66:77")


class JSONFieldTest(testing.TestCase):
    def test_no_exception_raised(self):
        """
        Demonstrate that custom fields with JSON type handle None values correctly
        """
        self.user.is_superuser = True
        self.user.save()
        test_views.create_test_device("Foo Device")
        custom_field = extras_models.CustomField(
            type="json",
            label="JSON Field",
            required=False,
        )
        custom_field.save()
        device_content_type = ContentType.objects.get_for_model(dcim_models.Device)
        custom_field.content_types.set([device_content_type])
        # Fetch URL with filter parameter
        response = self.client.get(f"{reverse('dcim:device_list')}?name=Foo%20Device")
        self.assertIn("Foo Device", str(response.content))

    def test_prepare_value_with_utf8(self):
        self.assertEqual('"I am UTF-8! 😀"', forms.JSONField().prepare_value("I am UTF-8! 😀"))


class JSONArrayFormFieldTest(testing.TestCase):
    def test_valid_input(self):
        field = forms.JSONArrayFormField(base_field=django_forms.CharField())
        self.assertEqual(field.to_python("hello,world"), ["hello", "world"])

    def test_invalid_input(self):
        field = forms.JSONArrayFormField(base_field=django_forms.CharField())
        with self.assertRaises(django_forms.ValidationError):
            field.to_python(1)


class MultiMatchModelMultipleChoiceFieldTest(testing.TestCase):
    def test_clean(self):
        field = forms.MultiMatchModelMultipleChoiceField(
            queryset=ipam_models.VLANGroup.objects.all(), to_field_name="name"
        )
        vlan_groups = (
            ipam_models.VLANGroup.objects.create(name="VLAN Group 1"),
            ipam_models.VLANGroup.objects.create(name="VLAN Group 2"),
            ipam_models.VLANGroup.objects.create(name="VLAN Group 3"),
        )
        input_ = [vlan_groups[0].pk, vlan_groups[1].name]
        qs = field.clean(input_)
        expected_output = [vlan_groups[0].pk, vlan_groups[1].pk]
        self.assertQuerySetEqual(qs, values=expected_output, transform=lambda x: x.pk)

        invalid_values = [
            "",
            [["test"]],
            ["test"],
            [vlan_groups[0].pk, "test"],
            [None],
            vlan_groups[0].pk,
        ]
        for value in invalid_values:
            with self.assertRaises(django_forms.ValidationError):
                field.clean(value)


class CSVContentTypeFieldTest(testing.TestCase):
    def test_valid_inputs(self):
        field = forms.CSVContentTypeField(queryset=ContentType.objects.all())
        device_ct = ContentType.objects.get_for_model(dcim_models.Device)
        rack_ct = ContentType.objects.get_for_model(dcim_models.Rack)
        for value, expected in (("dcim.device", device_ct), (rack_ct.pk, rack_ct), (str(rack_ct.pk), rack_ct)):
            with self.subTest(value=value):
                self.assertEqual(field.to_python(value), expected)

    def test_invalid_inputs(self):
        field = forms.CSVContentTypeField(queryset=ContentType.objects.all())
        for value in ("device", "dcim.nonexistentmodel"):
            with self.subTest(value=value):
                with self.assertRaises(django_forms.ValidationError):
                    field.to_python(value)


class MultipleContentTypeFieldTest(testing.TestCase):
    def test_clean_choices_as_strings_returns_content_types(self):
        field = forms.MultipleContentTypeField(choices_as_strings=True, required=False)
        device_ct = ContentType.objects.get_for_model(dcim_models.Device)
        rack_ct = ContentType.objects.get_for_model(dcim_models.Rack)

        for value, expected in (
            (["dcim.device"], [device_ct]),
            (["dcim.device", "dcim.rack"], [device_ct, rack_ct]),
            ([device_ct], [device_ct]),
            ([], []),
            (None, []),
        ):
            with self.subTest(value=value):
                self.assertQuerySetEqual(field.clean(value), expected, ordered=False)

        for value in (["dcim.nonexistent"], ["dcim.device", "not-a-content-type"], "dcim.device"):
            with self.subTest(value=value), self.assertRaises(django_forms.ValidationError):
                field.clean(value)

    def test_clean_choices_as_strings_required(self):
        field = forms.MultipleContentTypeField(choices_as_strings=True, required=True)

        with self.assertRaises(django_forms.ValidationError):
            field.clean([])

    def test_prepare_value_choices_as_strings_renders_app_label_model(self):
        field = forms.MultipleContentTypeField(choices_as_strings=True, required=False)
        device_ct = ContentType.objects.get_for_model(dcim_models.Device)

        self.assertEqual(field.prepare_value([device_ct]), ["dcim.device"])
        self.assertEqual(field.prepare_value(["dcim.device"]), ["dcim.device"])


class CSVMultipleContentTypeFieldTest(testing.TestCase):
    def test_valid_inputs(self):
        field = forms.CSVMultipleContentTypeField()
        device_ct = ContentType.objects.get_for_model(dcim_models.Device)
        rack_ct = ContentType.objects.get_for_model(dcim_models.Rack)
        for value, expected in (
            ("dcim.device,dcim.rack", [device_ct.pk, rack_ct.pk]),
            (["dcim.device", "dcim.rack"], [device_ct.pk, rack_ct.pk]),
            (("dcim.rack", "dcim.device"), [rack_ct.pk, device_ct.pk]),
        ):
            with self.subTest(value=value):
                self.assertEqual(field.prepare_value(value), expected)

    def test_invalid_inputs(self):
        field = forms.CSVMultipleContentTypeField()
        for value in ("nosuchapp", "nosuchapp.nosuchmodel", "dcim.nosuchmodel"):
            with self.subTest(value=value):
                with self.assertRaises(django_forms.ValidationError):
                    field.prepare_value([value])


class WidgetsTest(testing.TestCase):
    def test_api_select_add_query_param_with_utf8(self):
        widget = forms.APISelect()
        widget.add_query_param("utf8", "I am UTF-8! 😀")
        self.assertEqual('["I am UTF-8! 😀"]', widget.attrs["data-query-param-utf8"])


class DynamicFilterFormTest(testing.TestCase):
    def test_get_filterset_parameter_form_field_all_filters(self):
        """
        Test every FilterSet to validate that Plural names are correctly mapped in get_filterset_parameter_form_field.
        """
        filterset_classes = set()
        for app_config in django_apps.get_app_configs():
            try:
                filters_mod = sys.modules.get(f"{app_config.name}.filters")
                if not filters_mod:
                    continue
                for _name, obj in inspect.getmembers(filters_mod):
                    if (
                        inspect.isclass(obj)  # Check if obj is a class
                        and issubclass(obj, FilterSet)  # Check if obj is a subclass of FilterSet
                        and obj is not FilterSet  # Exclude the base FilterSet class itself
                        and getattr(getattr(obj, "_meta", None), "model", None)
                        is not None  # Ensure the FilterSet has a model defined
                    ):
                        filterset_classes.add(obj)
            except Exception as e:
                # This test might start failing if an app's filters.py gets a design change.
                self.fail(f"Error processing app '{app_config.name}': {e}")
        for filterset_class in filterset_classes:
            filterset = filterset_class()
            model = filterset._meta.model
            for filter_name in filterset.filters.keys():
                try:
                    field = get_filterset_parameter_form_field(model, filter_name, filterset=filterset)
                    self.assertIsNotNone(field, "Field was unexpectedly None")
                except KeyError as e:
                    self.fail(
                        f"A filter failed to operate due to mismatched plural name:"
                        f" Check MODEL_VERBOSE_NAME_PLURAL_TO_FEATURE_NAME_MAPPING:"
                        f" FilterClass: {filterset_class.__name__} name: {filter_name}: {e}"
                    )

    # TODO(timizuo): investigate why test fails on CI
    # def test_dynamic_filter_form_with_missing_attr(self):
    #     with self.assertRaises(AttributeError) as err:
    #         DynamicFilterForm()
    #     self.assertEqual("'DynamicFilterForm' object requires `filterset_class` attribute", str(err.exception))

    @tag("example_app")
    def test_dynamic_filter_form(self):
        form = forms.DynamicFilterForm(filterset=extras_filters.StatusFilterSet())
        location_form = forms.DynamicFilterForm(filterset=dcim_filters.LocationFilterSet())
        self.maxDiff = None

        with self.subTest("Assert get_lookup_field_choices"):
            self.assertEqual(
                set(
                    [
                        ("color", "Color"),
                        ("contacts", "Contacts (name or ID)"),
                        ("content_types", "Content type(s)"),
                        ("created", "Created"),
                        ("dynamic_groups", "Dynamic groups (name or ID)"),
                        ("id", "Id"),
                        ("last_updated", "Last updated"),
                        ("name", "Name"),
                        ("teams", "Teams (name or ID)"),
                    ]
                ),
                set(form._get_lookup_field_choices()),
            )
            self.assertEqual(
                set(
                    [
                        ("asn", "ASN"),
                        ("child_location_type", "Child location type (name or ID)"),
                        ("circuit_terminations", "Circuit terminations (ID)"),
                        ("clusters", "Clusters (name or ID)"),
                        ("comments", "Comments"),
                        ("contact_email", "Contact E-mail"),
                        ("contact_name", "Contact name"),
                        ("contact_phone", "Contact phone"),
                        ("contacts", "Contacts (name or ID)"),
                        ("created", "Created"),
                        ("description", "Description"),
                        ("devices", "Devices (name or ID)"),
                        ("dynamic_groups", "Dynamic groups (name or ID)"),
                        ("cf_example_app_auto_custom_field", "Example App Automatically Added Custom Field"),
                        ("facility", "Facility"),
                        ("has_vlan_groups", "Has VLAN groups"),
                        ("has_vlans", "Has VLANs"),
                        ("has_circuit_terminations", "Has circuit terminations"),
                        ("has_clusters", "Has clusters"),
                        ("has_devices", "Has devices"),
                        ("has_power_panels", "Has power panels"),
                        ("has_prefixes", "Has prefixes"),
                        ("has_rack_groups", "Has rack groups"),
                        ("has_racks", "Has racks"),
                        ("id", "Id"),
                        ("last_updated", "Last updated"),
                        ("latitude", "Latitude"),
                        ("location_type", "Location type (name or ID)"),
                        ("subtree", "Location(s) and descendants thereof (name or ID)"),
                        ("longitude", "Longitude"),
                        ("max_depth", "Maximum nesting depth within parent Locations"),
                        ("name", "Name"),
                        ("content_type", "Object types allowed to be associated with this Location Type"),
                        ("parent", "Parent location (name or ID)"),
                        ("physical_address", "Physical address"),
                        ("power_panels", "Power panels (name or ID)"),
                        ("prefixes", "Prefixes (ID)"),
                        ("rack_groups", "Rack groups (name or ID)"),
                        ("racks", "Racks (name or ID)"),
                        ("shipping_address", "Shipping address"),
                        ("status", "Status (name or ID)"),
                        ("vlans", "Tagged VLANs (VID or ID)"),
                        ("tags", "Tags"),
                        ("teams", "Teams (name or ID)"),
                        ("tenant_id", 'Tenant (ID) (deprecated, use "tenant" filter instead)'),
                        ("tenant", "Tenant (name or ID)"),
                        ("tenant_group", "Tenant Group (name or ID)"),
                        ("time_zone", "Time zone"),
                        ("vlan_groups", "VLAN groups (name or ID)"),
                    ]
                ),
                set(location_form._get_lookup_field_choices()),
            )

        with self.subTest(
            "Assert that the `filterset_filters` property of DynamicFilterForm instance "
            "gets the accurate `filterset_class` filters"
        ):

            def get_dict_of_field_and_value_class_from_filters(filters_dict):
                """return a dict of the filters' field and field value class.

                This is required because instantiated classes of the same type are not equal.
                For Example `Location()` != `Location()` but `Location().__class__` == `Location().__class__`
                """
                return {field: value.__class__ for field, value in filters_dict.items()}

            self.assertEqual(
                get_dict_of_field_and_value_class_from_filters(form.filterset_filters),
                get_dict_of_field_and_value_class_from_filters(extras_filters.StatusFilterSet().filters),
            )
            self.assertEqual(
                get_dict_of_field_and_value_class_from_filters(location_form.filterset_filters),
                get_dict_of_field_and_value_class_from_filters(dcim_filters.LocationFilterSet().filters),
            )

        with self.subTest("Assert lookup_field, lookup_value & lookup_type fields has accurate attributes"):
            self.assertEqual(
                form.fields["lookup_field"]._choices,
                [
                    (None, "—"),
                    ("color", "Color"),
                    ("contacts", "Contacts (name or ID)"),
                    ("content_types", "Content type(s)"),
                    ("created", "Created"),
                    ("dynamic_groups", "Dynamic groups (name or ID)"),
                    ("id", "Id"),
                    ("last_updated", "Last updated"),
                    ("name", "Name"),
                    ("teams", "Teams (name or ID)"),
                ],
            )
            self.assertEqual(
                form.fields["lookup_field"].widget.attrs,
                {"class": "nautobot-select2-static lookup_field-select"},
            )

            self.assertEqual(
                form.fields["lookup_type"].widget.attrs,
                {
                    "class": "nautobot-select2-api lookup_type-select",
                    "data-query-param-field_name": '["$lookup_field"]',
                    "data-contenttype": "extras.status",
                    "data-url": reverse("core-api:filtersetfield-list-lookupchoices"),
                },
            )

            self.assertEqual(
                form.fields["lookup_value"].widget.attrs,
                {"class": "form-control lookup_value-input form-control"},
            )

    def test_dynamic_filter_form_with_data_and_prefix(self):
        """Assert that lookup value implements the right field (CharField, ChoiceField etc.) and widget."""

        request_querydict = QueryDict(mutable=True)
        request_querydict.setlistdefault("name__ic", ["Location"])
        request_querydict.setlistdefault("status", ["active"])
        request_querydict.setlistdefault("has_vlans", ["True"])
        request_querydict.setlistdefault("created__gte", ["2022-09-05 11:22:33"])
        request_querydict.setlistdefault("asn", ["4"])

        location_filterset = dcim_filters.LocationFilterSet()

        with self.subTest("Test for lookup_value with a CharField"):
            # If `lookup_field` value is a CharField and or `lookup_type` lookup expr is not `exact` or `in` then,
            # `lookup_value` field should be a CharField
            data = requests.convert_querydict_to_factory_formset_acceptable_querydict(
                request_querydict, location_filterset
            )
            form = forms.DynamicFilterForm(filterset=location_filterset, data=data, prefix="form-0")
            self.assertEqual(form.fields["lookup_type"]._choices, [("name__ic", "contains (ic)")])
            # Assert lookup_value is a CharField
            self.assertIsInstance(form.fields["lookup_value"], django_forms.CharField)

        with self.subTest("Test for lookup_value with a ChoiceField and APISelectMultiple widget"):
            # If `lookup_field` value is a relational field(ManyToMany, ForeignKey etc.) and `lookup_type` lookup expr is `exact` or `in` then,
            # `lookup_value` field should be a ChoiceField with APISelectMultiple widget
            form = forms.DynamicFilterForm(filterset=location_filterset, data=data, prefix="form-1")
            self.assertEqual(
                form.fields["lookup_type"].widget.attrs,
                {
                    "class": "nautobot-select2-api lookup_type-select",
                    "data-query-param-field_name": '["$lookup_field"]',
                    "data-contenttype": "dcim.location",
                    "data-url": reverse("core-api:filtersetfield-list-lookupchoices"),
                },
            )
            self.assertIsInstance(form.fields["lookup_value"], django_forms.ChoiceField)
            self.assertIsInstance(form.fields["lookup_value"].widget, forms.APISelectMultiple)
            self.assertEqual(
                form.fields["lookup_value"].widget.attrs,
                {
                    "class": "form-control nautobot-select2-api lookup_value-input form-control",
                    "data-depth": 0,
                    "data-multiple": 1,
                    "data-query-param-content_types": '["dcim.location"]',
                    "data-query-param-exclude_m2m": '["true"]',
                    "display-field": "display",
                    "value-field": "name",
                },
            )

        with self.subTest("Test for lookup_value with a ChoiceField and StaticSelect2 widget"):
            # If `lookup_field` value is a boolean filter and `lookup_type` lookup expr is `exact`, then
            # `lookup_value` field should be a ChoiceField with StaticSelect2 widget
            form = forms.DynamicFilterForm(filterset=location_filterset, data=data, prefix="form-2")
            self.assertEqual(
                form.fields["lookup_type"].widget.attrs,
                {
                    "class": "nautobot-select2-api lookup_type-select",
                    "data-contenttype": "dcim.location",
                    "data-query-param-field_name": '["$lookup_field"]',
                    "data-url": reverse("core-api:filtersetfield-list-lookupchoices"),
                },
            )
            self.assertIsInstance(form.fields["lookup_value"], django_forms.ChoiceField)
            self.assertEqual(
                form.fields["lookup_value"].widget.attrs,
                {"class": "form-control nautobot-select2-static lookup_value-input form-control"},
            )
            self.assertIsInstance(form.fields["lookup_value"].widget, forms.StaticSelect2)
            self.assertEqual(form.fields["lookup_value"].widget.choices, [("True", "Yes"), ("False", "No")])

        with self.subTest("Test for lookup_value with a DateTimeField"):
            form = forms.DynamicFilterForm(filterset=location_filterset, data=data, prefix="form-3")
            self.assertEqual(
                form.fields["lookup_type"].widget.attrs,
                {
                    "class": "nautobot-select2-api lookup_type-select",
                    "data-contenttype": "dcim.location",
                    "data-query-param-field_name": '["$lookup_field"]',
                    "data-url": reverse("core-api:filtersetfield-list-lookupchoices"),
                },
            )
            self.assertIsInstance(form.fields["lookup_value"].widget, forms.DateTimePicker)

        with self.subTest("Test for lookup_value with an IntegerField"):
            form = forms.DynamicFilterForm(filterset=location_filterset, data=data, prefix="form-4")
            self.assertEqual(
                form.fields["lookup_type"].widget.attrs,
                {
                    "class": "nautobot-select2-api lookup_type-select",
                    "data-contenttype": "dcim.location",
                    "data-query-param-field_name": '["$lookup_field"]',
                    "data-url": reverse("core-api:filtersetfield-list-lookupchoices"),
                },
            )
            self.assertIsInstance(form.fields["lookup_value"], django_forms.IntegerField)


class EmbeddedActionsFormMixinTestCase(testing.TestCase):
    """Tests for EmbeddedActionsFormMixin auto-enable guard behavior."""

    def test_embedded_actions_disabled_for_content_type_and_models_without_ui_add_route(self):
        """Embedded create/search are disabled for ContentType and models without a UI add URL or FilterSet/Form."""

        class _TestForm(forms.EmbeddedActionsFormMixin):
            content_type = forms.DynamicModelChoiceField(queryset=ContentType.objects.all())
            device = forms.DynamicModelChoiceField(queryset=dcim_models.Device.objects.all())

        form = _TestForm()
        self.assertFalse(form.fields["content_type"].embedded_create)
        self.assertFalse(form.fields["content_type"].embedded_search)
        self.assertTrue(form.fields["device"].embedded_create)
        self.assertTrue(form.fields["device"].embedded_search)


class ImportFormTest(testing.TestCase):
    def test_valid_inputs(self):
        form = forms.ImportForm({"data": '{"key": "value"}', "format": "json"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["data"], {"key": "value"})

        form = forms.ImportForm({"data": "key: value", "format": "yaml"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["data"], {"key": "value"})

    def test_invalid_inputs(self):
        form = forms.ImportForm({"data": '{"key": ', "format": "json"})
        self.assertFalse(form.is_valid())

        form = forms.ImportForm({"data": "key: key:", "format": "yaml"})
        self.assertFalse(form.is_valid())
