import uuid

from constance.test import override_config
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from nautobot.core.testing.forms import FormTestCases
from nautobot.core.testing.mixins import NautobotTestCaseMixin
from nautobot.dcim.choices import (
    DeviceFaceChoices,
    InterfaceDuplexChoices,
    InterfaceModeChoices,
    InterfaceSpeedChoices,
    InterfaceTypeChoices,
    RackWidthChoices,
)
from nautobot.dcim.constants import RACK_U_HEIGHT_DEFAULT
from nautobot.dcim.forms import (
    DeviceFilterForm,
    DeviceForm,
    InterfaceBulkEditForm,
    InterfaceCreateForm,
    InterfaceForm,
    ModuleForm,
    RackForm,
)
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
    Module,
    ModuleBay,
    ModuleFamily,
    ModuleType,
    Platform,
    Rack,
    SoftwareImageFile,
    SoftwareVersion,
)
from nautobot.extras.models import Role, SecretsGroup, Status
from nautobot.ipam.models import IPAddress, Namespace, Prefix, VLAN
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster, ClusterGroup, ClusterType


class DeviceTestCase(FormTestCases.BaseFormTestCase):
    form_class = DeviceForm

    def setUp(self):
        self.device_status = Status.objects.get_for_model(Device).first()

    @classmethod
    def setUpTestData(cls):
        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        rack_status = Status.objects.get_for_model(Rack).first()
        cls.rack = Rack.objects.create(name="Rack 1", location=cls.location, status=rack_status)

        # Platforms that have a manufacturer.
        mfr_platforms = Platform.objects.filter(manufacturer__isnull=False)

        # Get a DeviceType that has a manufacturer in line with one of the platforms.
        cls.device_type = DeviceType.objects.filter(
            manufacturer__in=mfr_platforms.values("manufacturer"),
            u_height__gt=0,
            is_full_depth=True,
        ).first()
        cls.manufacturer = cls.device_type.manufacturer
        cls.platform = Platform.objects.filter(manufacturer=cls.device_type.manufacturer).first()
        cls.device_role = Role.objects.get_for_model(Device).first()
        cls.software_version_contains_no_valid_image_for_device_type = SoftwareVersion.objects.create(
            platform=cls.platform,
            version="New version 1.0.0",
            status=Status.objects.get_for_model(SoftwareVersion).first(),
        )
        cls.software_version = SoftwareVersion.objects.first()
        cls.software_image_files = SoftwareImageFile.objects.exclude(software_version=cls.software_version).exclude(
            default_image=True
        )

        Device.objects.create(
            name="Device 1",
            status=Status.objects.get_for_model(Device).first(),
            device_type=cls.device_type,
            role=cls.device_role,
            location=cls.location,
            rack=cls.rack,
            position=1,
        )
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster_group = ClusterGroup.objects.create(name="Cluster Group 1")
        Cluster.objects.create(name="Cluster 1", cluster_type=cluster_type, cluster_group=cluster_group)
        SecretsGroup.objects.create(name="Secrets Group 1")

    def test_racked_device(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": self.rack.pk,
                "face": DeviceFaceChoices.FACE_FRONT,
                "position": 1 + self.device_type.u_height,
                "platform": self.platform.pk,
                "status": self.device_status.pk,
            }
        )
        self.assertTrue(form.is_valid())
        self.assertTrue(form.save())

    def test_racked_device_occupied(self):
        form = DeviceForm(
            data={
                "name": "test",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": self.rack.pk,
                "face": DeviceFaceChoices.FACE_FRONT,
                "position": 1,
                "platform": self.platform.pk,
                "status": self.device_status.pk,
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("position", form.errors)

    def test_non_racked_device(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": None,
                "face": None,
                "position": None,
                "platform": self.platform.pk,
                "status": self.device_status.pk,
                "secrets_group": SecretsGroup.objects.first().pk,
            }
        )
        self.assertTrue(form.is_valid())
        self.assertTrue(form.save())

    def test_non_racked_device_with_face(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": None,
                "face": DeviceFaceChoices.FACE_REAR,
                "platform": None,
                "status": self.device_status.pk,
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("face", form.errors)

    def test_no_software_image_file_specified_is_valid(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": None,
                "face": None,
                "position": None,
                "platform": self.platform.pk,
                "status": self.device_status.pk,
                "secrets_group": SecretsGroup.objects.first().pk,
                "software_version": self.software_version_contains_no_valid_image_for_device_type.pk,
                "software_image_files": [],
            }
        )
        self.assertTrue(form.is_valid())

    def test_invalid_software_image_file_specified(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": None,
                "face": None,
                "position": None,
                "platform": self.platform.pk,
                "status": self.device_status.pk,
                "secrets_group": SecretsGroup.objects.first().pk,
                "software_version": self.software_version.pk,
                "software_image_files": list(self.software_image_files.values_list("pk", flat=True)),
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("software_image_files", form.errors)

    def test_non_racked_device_with_position(self):
        form = DeviceForm(
            data={
                "name": "New Device",
                "role": self.device_role.pk,
                "tenant": None,
                "manufacturer": self.manufacturer.pk,
                "device_type": self.device_type.pk,
                "location": self.location.pk,
                "rack": None,
                "position": 10,
                "platform": None,
                "status": self.device_status.pk,
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("position", form.errors)

    def test_filter_form_dg_priority_correct_value(self):
        """Validate the form allows a string separated by a comma for multiple values."""
        form = DeviceFilterForm(data={"device_redundancy_group_priority": "1,2"})
        self.assertTrue(form.is_valid())
        self.assertListEqual(form.cleaned_data["device_redundancy_group_priority"], [1, 2])

    def test_primary_ip_choices_queries_do_not_grow_with_ip_assignments(self):
        """Building the primary IP choices must not run queries per interface IP assignment."""
        query_counts = []
        for count in (1, 6):
            device = self._device_with_interface_ips(f"Device with {count} interfaces", count)
            # Warm any unrelated form caches before measuring query growth.
            DeviceForm(instance=device)
            with CaptureQueriesContext(connection) as queries:
                DeviceForm(instance=device)
            query_counts.append(len(queries))
        self.assertEqual(query_counts[0], query_counts[1])

    def test_primary_ip_choices(self):
        device = self._device_with_interface_ips("Device with IPs", 2)
        form = DeviceForm(instance=device)
        ipv4_choices = form.fields["primary_ip4"].choices
        self.assertEqual(ipv4_choices[0], (None, "---------"))
        self.assertEqual(ipv4_choices[1][0], "Interface IPs")
        self.assertCountEqual([label for _, label in ipv4_choices[1][1]], ["10.0.0.1/16 (eth1)", "10.0.0.2/16 (eth2)"])
        self.assertEqual(ipv4_choices[2][0], "NAT IPs")
        self.assertCountEqual([label for _, label in ipv4_choices[2][1]], ["10.0.1.1/16 (NAT)", "10.0.1.2/16 (NAT)"])
        ipv6_choices = form.fields["primary_ip6"].choices
        self.assertEqual(ipv6_choices[0], (None, "---------"))
        self.assertEqual(ipv6_choices[1][0], "Interface IPs")
        self.assertCountEqual(
            [label for _, label in ipv6_choices[1][1]], ["2001:db8::1/64 (eth1)", "2001:db8::2/64 (eth2)"]
        )
        self.assertEqual(ipv6_choices[2], ("NAT IPs", []))

    def _device_with_interface_ips(self, name, count):
        """Create a device with IPv4, IPv6, and NAT outside IPs on each interface."""
        device = Device.objects.create(
            name=name,
            status=self.device_status,
            device_type=self.device_type,
            role=self.device_role,
            location=self.location,
        )
        namespace = Namespace.objects.create(name=f"{name} namespace")
        prefix_status = Status.objects.get_for_model(Prefix).first()
        Prefix.objects.create(prefix="10.0.0.0/16", namespace=namespace, status=prefix_status)
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=prefix_status)
        ip_status = Status.objects.get_for_model(IPAddress).first()
        interface_status = Status.objects.get_for_model(Interface).first()
        for index in range(1, count + 1):
            interface = Interface.objects.create(
                device=device, name=f"eth{index}", type=InterfaceTypeChoices.TYPE_VIRTUAL, status=interface_status
            )
            inside = IPAddress.objects.create(address=f"10.0.0.{index}/16", namespace=namespace, status=ip_status)
            IPAddress.objects.create(
                address=f"10.0.1.{index}/16", namespace=namespace, status=ip_status, nat_inside=inside
            )
            ipv6 = IPAddress.objects.create(address=f"2001:db8::{index}/64", namespace=namespace, status=ip_status)
            interface.add_ip_addresses([inside, ipv6])
        return device


class LabelTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        device_type = DeviceType.objects.first()
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        cls.device = Device.objects.create(
            name="Device 2",
            device_type=device_type,
            role=device_role,
            location=location,
            status=device_status,
        )

    def test_interface_label_count_valid(self):
        """Test that a `label` can be generated for each generated `name` from `name_pattern` on InterfaceCreateForm"""
        status_active = Status.objects.get_for_model(Interface).first()
        interface_data = {
            "device": self.device.pk,
            "name_pattern": "eth[0-9]",
            "label_pattern": "Interface[0-9]",
            "type": InterfaceTypeChoices.TYPE_100ME_FIXED,
            "status": status_active.pk,
        }
        form = InterfaceCreateForm(interface_data)

        self.assertTrue(form.is_valid())

    def test_interface_label_count_mismatch(self):
        """Test that a `label` cannot be generated for each generated `name` from `name_pattern` due to invalid `label_pattern` on InterfaceCreateForm"""
        bad_interface_data = {
            "device": self.device.pk,
            "name_pattern": "eth[0-9]",
            "label_pattern": "Interface[0-1]",
            "type": InterfaceTypeChoices.TYPE_100ME_FIXED,
        }
        form = InterfaceCreateForm(bad_interface_data)

        self.assertFalse(form.is_valid())
        self.assertIn("label_pattern", form.errors)


class RackTestCase(TestCase):
    def test_update_rack_location(self):
        """Asset updating duplicate device caused by update to rack location is caught by rack clean"""
        # Rack post save signal tries updating rack devices if location is changed, which may result in an Exception
        # Asset this error is caught by RackForm.clean
        tenant = Tenant.objects.first()
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]
        manufacturer = Manufacturer.objects.create(name="Manufacturer 1")
        devicetype = DeviceType.objects.create(model="Device Type 1", manufacturer=manufacturer)
        devicerole = Role.objects.get_for_model(Device).first()
        status = Status.objects.get(name="Active")
        racks = (
            Rack.objects.create(name="Rack 1", location=locations[0], status=status),
            Rack.objects.create(name="Rack 2", location=locations[1], status=status),
        )

        Device.objects.create(
            name="device1",
            role=devicerole,
            device_type=devicetype,
            location=racks[0].location,
            rack=racks[0],
            tenant=tenant,
            status=status,
        )
        Device.objects.create(
            name="device1",
            role=devicerole,
            device_type=devicetype,
            location=racks[1].location,
            rack=racks[1],
            tenant=tenant,
            status=status,
        )
        data = {
            "name": racks[0].name,
            "location": racks[1].location.pk,
            "status": racks[0].status.pk,
            "u_height": 48,
            "width": RackWidthChoices.WIDTH_19IN,
        }
        form = RackForm(data=data, instance=racks[0])
        self.assertEqual(
            str(form.errors.as_data()["location"][0]),
            str(
                [
                    f"Device(s) ['device1'] already exist in location {locations[1]} and "
                    "would conflict with same-named devices in this rack."
                ]
            ),
        )

        # Check for https://github.com/nautobot/nautobot/issues/4149
        data = {
            "name": "New name",
            "location": racks[0].location.pk,
            "status": racks[0].status.pk,
            "u_height": 48,
            "width": RackWidthChoices.WIDTH_19IN,
        }
        form = RackForm(data=data, instance=racks[0])
        self.assertTrue(form.is_valid())

    def test_rack_form_initial_u_height_default(self):
        """Test that RackForm sets initial u_height from default Constance config (42)."""
        # Create a new form (not bound to an instance)
        form = RackForm()

        # The initial value should be 42 (default Constance config)
        self.assertEqual(form.fields["u_height"].initial, RACK_U_HEIGHT_DEFAULT)

    @override_config(RACK_DEFAULT_U_HEIGHT=48)
    def test_rack_form_initial_u_height_custom(self):
        """Test that RackForm sets initial u_height from custom Constance config."""
        # Create a new form (not bound to an instance)
        form = RackForm()

        # The initial value should be 48 (from Constance config)
        self.assertEqual(form.fields["u_height"].initial, 48)

    def test_rack_form_initial_u_height_not_set_on_edit(self):
        """Test that RackForm does NOT override u_height when editing an existing rack."""
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        status = Status.objects.get(name="Active")

        # Create a rack with u_height of 24
        rack = Rack.objects.create(name="Test Rack", location=location, status=status, u_height=24)

        # Create a form bound to the existing rack
        form = RackForm(instance=rack)

        # The initial value should NOT be overridden - it should use the rack's actual value
        # (The form will show the model instance's value, not the Constance config)
        self.assertEqual(form.initial["u_height"], 24)


class InterfaceTestCase(NautobotTestCaseMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.device = Device.objects.first()
        cls.status = Status.objects.get_for_model(Interface).first()
        cls.interface = Interface.objects.create(
            device=cls.device,
            name="test interface form 0.0",
            type=InterfaceTypeChoices.TYPE_2GFC_SFP,
            status=cls.status,
        )
        cls.vlan = VLAN.objects.first()
        cls.data = {
            "device": cls.device.pk,
            "name": "test interface form 0.0",
            "type": InterfaceTypeChoices.TYPE_2GFC_SFP,
            "status": cls.status.pk,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tagged_vlans": [cls.vlan.pk],
        }

        cls.module_type = ModuleType.objects.create(
            manufacturer=Manufacturer.objects.first(), model="Test Interface Form Module Type"
        )
        module_status = Status.objects.get_for_model(Module).first()
        # A Module installed directly at a Location has no parent Device, and neither do its components
        cls.module_location = Location.objects.get_for_model(Module).first()
        cls.location_module = Module.objects.create(
            module_type=cls.module_type,
            location=cls.module_location,
            status=module_status,
            serial="interface-form-location",
        )
        cls.location_module_interface = Interface.objects.create(
            module=cls.location_module,
            name="test module interface 0.0",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            status=cls.status,
        )
        # A Module installed in a ModuleBay does have a parent Device, whose Location scopes its VLANs
        cls.module_bay = ModuleBay.objects.create(
            parent_device=cls.device, name="test interface form bay", position="1"
        )
        cls.bay_module = Module.objects.create(
            module_type=cls.module_type,
            parent_module_bay=cls.module_bay,
            status=module_status,
            serial="interface-form-bay",
        )

    def test_interface_form_clean_vlan_location_success(self):
        """Assert that form validation succeeds when matching locations/parent locations are associated to tagged VLAN"""
        location = self.device.location
        location_ids = location.ancestors(include_self=True).values_list("id", flat=True)
        self.vlan.locations.set([location.id])
        self.data["tagged_vlans"] = [self.vlan]
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertTrue(form.is_valid())
        self.vlan.locations.set(location_ids[:2])
        self.data["tagged_vlans"] = [self.vlan]
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertTrue(form.is_valid())

    def test_interface_form_clean_vlan_location_fail(self):
        """Assert that form validation fails when no matching locations are associated to tagged VLAN"""
        location = self.device.location
        location_ids = location.ancestors(include_self=True).values_list("id", flat=True)
        self.vlan.locations.set(list(Location.objects.exclude(pk__in=location_ids))[:2])
        self.data["tagged_vlans"] = [self.vlan]
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertFalse(form.is_valid())

    def test_interface_vlan_location_clean_multiple_locations_pass(self):
        """Assert that form validation passes when multiple locations are associated to tagged VLAN with one matching"""
        self.vlan.locations.add(self.device.location)
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertTrue(form.is_valid())

    def test_interface_vlan_location_clean_single_location_pass(self):
        """Assert that form validation passes when a single location is associated to tagged VLAN"""
        self.vlan.locations.set([self.device.location])
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertTrue(form.is_valid())

    def test_interface_vlan_location_clean_no_locations_pass(self):
        """Assert that form validation passes when no locations are associated to tagged VLAN"""
        self.vlan.locations.clear()
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertTrue(form.is_valid())

    def test_interface_form_invalid_tagged_vlan_reports_field_error(self):
        """Assert that a tagged VLAN that fails field validation is reported instead of raising an exception."""
        self.data["tagged_vlans"] = [uuid.uuid4()]
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertFalse(form.is_valid())
        self.assertIn("tagged_vlans", form.errors)

    def test_interface_form_invalid_mode_reports_field_error(self):
        """Assert that a mode that fails field validation is reported instead of raising an exception."""
        self.data["mode"] = "not-a-mode"
        form = InterfaceForm(data=self.data, instance=self.interface)
        self.assertFalse(form.is_valid())
        self.assertIn("mode", form.errors)

    def test_bulk_interface_form_invalid_tagged_vlan_reports_field_error(self):
        """Assert that a tagged VLAN that fails field validation is reported instead of raising an exception."""
        form = InterfaceBulkEditForm(
            model=Interface,
            data={
                "pk": [self.interface.pk],
                "tagged_vlans": [uuid.uuid4()],
                "mode": InterfaceModeChoices.MODE_TAGGED,
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("tagged_vlans", form.errors)

    def test_interface_form_module_interface_tagged_mode_saves_without_parent_device(self):
        """Assert that an Interface on a Module with no parent Device can be saved in tagged mode (issue #9282)."""
        self.assertIsNone(self.location_module_interface.device)
        # Assign the VLAN while it is still global and locate it afterwards, which is how such data comes to exist
        self.vlan.locations.clear()
        self.location_module_interface.mode = InterfaceModeChoices.MODE_TAGGED
        self.location_module_interface.validated_save()
        self.location_module_interface.tagged_vlans.set([self.vlan])
        self.vlan.locations.set([self.module_location])

        data = {
            "name": self.location_module_interface.name,
            "type": self.location_module_interface.type,
            "status": self.status.pk,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tagged_vlans": [self.vlan.pk],
        }
        form = InterfaceForm(data=data, instance=self.location_module_interface)
        self.assertTrue(form.is_valid(), form.errors)
        interface = form.save()
        self.assertEqual(list(interface.tagged_vlans.all()), [self.vlan])

    def test_interface_form_module_interface_access_mode_rejects_tagged_vlans(self):
        """Assert that access mode still rejects tagged VLANs on an Interface with no parent Device."""
        data = {
            "name": self.location_module_interface.name,
            "type": self.location_module_interface.type,
            "status": self.status.pk,
            "mode": InterfaceModeChoices.MODE_ACCESS,
            "tagged_vlans": [self.vlan.pk],
        }
        form = InterfaceForm(data=data, instance=self.location_module_interface)
        self.assertFalse(form.is_valid())
        self.assertIn("mode", form.errors)
        self.assertNotIn("tagged_vlans", form.errors)

    def test_interface_create_form_module_in_bay_uses_parent_device_location(self):
        """Assert that a Module's parent Device location is used to validate tagged VLANs when device is blank."""
        self.vlan.locations.set([self.device.location])
        data = {
            "module": self.bay_module.pk,
            "name_pattern": "test module interface 1.0",
            "status": self.status.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tagged_vlans": [self.vlan.pk],
        }
        form = InterfaceCreateForm(data)
        self.assertTrue(form.is_valid(), form.errors)

    def test_interface_create_form_without_device_or_module_reports_error(self):
        """Assert that an interface belonging to neither a device nor a module is rejected."""
        data = {
            "name_pattern": "test module interface 1.0",
            "status": self.status.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tagged_vlans": [self.vlan.pk],
        }
        form = InterfaceCreateForm(data)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["__all__"], ["Either device or module must be set"])

    def test_interface_create_form_module_in_bay_rejects_vlan_in_other_location(self):
        """Assert that a tagged VLAN outside the Module's parent Device location is rejected when device is blank."""
        location_ids = self.device.location.ancestors(include_self=True).values_list("id", flat=True)
        self.vlan.locations.set(list(Location.objects.exclude(pk__in=location_ids))[:1])
        data = {
            "module": self.bay_module.pk,
            "name_pattern": "test module interface 1.0",
            "status": self.status.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tagged_vlans": [self.vlan.pk],
        }
        form = InterfaceCreateForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("tagged_vlans", form.errors)

    def test_untagged_vlans_dropdown_options_align_in_interface_edit_form_and_bulk_edit_form(self):
        """
        Assert that untagged_vlans field dropdown are populated correctly in InterfaceForm and InterfaceBulkEditForm,
        and that the queryset is the same for both forms.
        """
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        devices = Device.objects.all()[:3]
        for device in devices:
            device.location = location
            device.save()
        interfaces = (
            Interface.objects.create(
                device=devices[0],
                name="Test Interface 1",
                type=InterfaceTypeChoices.TYPE_2GFC_SFP,
                status=self.status,
            ),
            Interface.objects.create(
                device=devices[1],
                name="Test Interface 2",
                type=InterfaceTypeChoices.TYPE_LAG,
                status=self.status,
            ),
            Interface.objects.create(
                device=devices[2],
                name="Test Interface 3",
                type=InterfaceTypeChoices.TYPE_100ME_FIXED,
                status=self.status,
            ),
        )
        edit_form = InterfaceForm(data=self.data, instance=interfaces[0])
        bulk_edit_form = InterfaceBulkEditForm(
            model=Interface,
            data={"pks": [interface.pk for interface in interfaces]},
        )
        self.assertQuerysetEqualAndNotEmpty(
            edit_form.fields["untagged_vlan"].queryset,
            bulk_edit_form.fields["untagged_vlan"].queryset,
        )

    def test_interface_mode_tagged_vlans_interaction(self):
        """Assert that form validation correctly handles various combinations of mode and tagged_vlans."""
        data = {
            "device": self.device.pk,
            "name": "Interface Tester",
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "status": self.status.pk,
        }

        # Tagged mode + tagged VLANs - valid
        location = self.device.location
        self.vlan.locations.set([location.id])
        data.update({"mode": InterfaceModeChoices.MODE_TAGGED, "tagged_vlans": [self.vlan.pk]})
        form = InterfaceForm(data=data)
        self.assertTrue(form.is_valid())

        # Tagged-all mode + tagged VLANs - valid, VLANs will be auto-cleared.
        data.update({"mode": InterfaceModeChoices.MODE_TAGGED_ALL})
        form = InterfaceForm(data=data)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["tagged_vlans"], [])

        # Access mode + tagged VLANs - invalid
        data.update({"mode": InterfaceModeChoices.MODE_ACCESS})
        form = InterfaceForm(data=data)
        self.assertFalse(form.is_valid())

    def test_interface_form_fields_and_blank(self):
        data = {
            "device": self.device.pk,
            "name": self.interface.name,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "status": self.status.pk,
            "speed": "",  # blank should coerce to None
            "duplex": "",  # blank allowed
        }
        form = InterfaceForm(data=data, instance=self.interface)
        self.assertIn("speed", form.fields)
        self.assertIn("duplex", form.fields)
        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data["speed"])  # TypedChoiceField(empty->None)
        self.assertEqual(form.cleaned_data["duplex"], "")

    def test_interface_form_speed_choice_coerces_int(self):
        speed_choice = InterfaceSpeedChoices.SPEED_10G
        data = {
            "device": self.device.pk,
            "name": self.interface.name,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "status": self.status.pk,
            # Posted value is a string; TypedChoiceField should coerce to int
            "speed": str(speed_choice),
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
        }
        form = InterfaceForm(data=data, instance=self.interface)
        self.assertTrue(form.is_valid())
        self.assertIsInstance(form.cleaned_data["speed"], int)
        self.assertEqual(form.cleaned_data["speed"], speed_choice)
        self.assertEqual(form.cleaned_data["duplex"], InterfaceDuplexChoices.DUPLEX_FULL)

    def test_interface_create_form_blank_and_choice(self):
        # Blank speed
        data_blank = {
            "device": self.device.pk,
            "name_pattern": "eth1",
            "status": self.status.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "speed": "",
            "duplex": "",
        }
        form_blank = InterfaceCreateForm(data_blank)
        self.assertTrue(form_blank.is_valid())
        self.assertIsNone(form_blank.cleaned_data["speed"])  # TypedChoiceField(empty->None)

        # With a specific choice
        speed_choice = InterfaceSpeedChoices.SPEED_1G
        data_choice = {
            "device": self.device.pk,
            "name_pattern": "eth2",
            "status": self.status.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "speed": str(speed_choice),
            "duplex": InterfaceDuplexChoices.DUPLEX_AUTO,
        }
        form_choice = InterfaceCreateForm(data_choice)
        self.assertTrue(form_choice.is_valid())
        self.assertEqual(form_choice.cleaned_data["speed"], speed_choice)
        self.assertEqual(form_choice.cleaned_data["duplex"], InterfaceDuplexChoices.DUPLEX_AUTO)


class ModuleFormTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first() or Manufacturer.objects.create(name="Module Form Manufacturer")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Module Form DeviceType")
        device = Device.objects.create(
            name="Module Form Device",
            device_type=device_type,
            role=Role.objects.get_for_model(Device).first(),
            location=location,
            status=Status.objects.get_for_model(Device).first(),
        )
        cls.module_family = ModuleFamily.objects.create(name='<script>alert("XSS")</script>')
        cls.parent_module_bay = ModuleBay.objects.create(
            name="Module Form Bay", position="1", parent_device=device, module_family=cls.module_family
        )

    def test_module_family_help_text_escaped(self):
        """The parent module bay's family name is HTML-escaped before being used as form field help_text.

        Regression test for GHSA-56v6-2fhr-wxgq
        """
        form = ModuleForm(initial={"parent_module_bay": self.parent_module_bay.pk})
        help_text = form.fields["module_family"].help_text
        self.assertNotIn("<script>", help_text)
        self.assertIn("&lt;script&gt;", help_text)
