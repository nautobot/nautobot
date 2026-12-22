"""Test vpn models."""

from itertools import islice

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import connection, IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from nautobot.core.testing.models import ModelTestCases
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.factory import DeviceFactory
from nautobot.dcim.models import Device, Interface, Location, LocationType, Module
from nautobot.extras.models import Status
from nautobot.ipam.models import IPAddress, VLAN, VLANGroup
from nautobot.tenancy.factory import TenantFactory
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.factory import ClusterFactory, ClusterTypeFactory, VirtualMachineFactory
from nautobot.virtualization.models import VMInterface
from nautobot.vpn import choices, models


class VPNTerminationFixtureMixin:
    """Helpers for creating deterministic termination-related fixtures."""

    @classmethod
    def _get_status_for_model(cls, model):
        ct = ContentType.objects.get_for_model(model)
        status = Status.objects.filter(content_types=ct).first()
        if not status:
            status = Status.objects.get(name="Active")
            status.content_types.add(ct)
        return status

    @classmethod
    def _available_interfaces(cls):
        used = models.VPNTermination.objects.exclude(interface__isnull=True).values_list("interface_id", flat=True)
        return Interface.objects.exclude(pk__in=used).filter(device__isnull=False)

    @classmethod
    def _ensure_available_interfaces(cls, count):
        interfaces = list(cls._available_interfaces()[:count])
        while len(interfaces) < count:
            device = DeviceFactory.create()
            Interface.objects.create(
                device=device,
                name=f"{cls.__name__}-if-{Interface.objects.count()}",
                status=cls._get_status_for_model(Interface),
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
            interfaces = list(cls._available_interfaces()[:count])
        return interfaces

    @classmethod
    def _available_vlans(cls):
        used = models.VPNTermination.objects.exclude(vlan__isnull=True).values_list("vlan_id", flat=True)
        return VLAN.objects.exclude(pk__in=used)

    @classmethod
    def _ensure_available_vlans(cls, count):
        vlans = list(cls._available_vlans()[:count])
        while len(vlans) < count:
            vlan_group, _ = VLANGroup.objects.get_or_create(name=f"{cls.__name__} VLAN Group")
            next_vid = max(VLAN.objects.values_list("vid", flat=True), default=4095) + 1
            VLAN.objects.create(
                vid=next_vid,
                name=f"{cls.__name__} VLAN {next_vid}",
                status=cls._get_status_for_model(VLAN),
                vlan_group=vlan_group,
            )
            vlans = list(cls._available_vlans()[:count])
        return vlans

    @classmethod
    def _available_vm_interfaces(cls):
        used = models.VPNTermination.objects.exclude(vm_interface__isnull=True).values_list(
            "vm_interface_id", flat=True
        )
        return VMInterface.objects.exclude(pk__in=used)

    @classmethod
    def _ensure_available_vm_interfaces(cls, count):
        vm_interfaces = list(cls._available_vm_interfaces()[:count])
        while len(vm_interfaces) < count:
            cluster_type = ClusterTypeFactory.create()
            cluster = ClusterFactory.create(cluster_type=cluster_type)
            virtual_machine = VirtualMachineFactory.create(cluster=cluster)
            VMInterface.objects.create(
                virtual_machine=virtual_machine,
                name=f"{cls.__name__}-vmif-{VMInterface.objects.count()}",
                status=cls._get_status_for_model(VMInterface),
            )
            vm_interfaces = list(cls._available_vm_interfaces()[:count])
        return vm_interfaces

    @classmethod
    def _ensure_tenant(cls):
        return Tenant.objects.first() or TenantFactory.create()


class TestVPNProfileModel(ModelTestCases.BaseModelTestCase):
    """Test VPNProfile model."""

    model = models.VPNProfile


class TestVPNPhase1PolicyModel(ModelTestCases.BaseModelTestCase):
    """Test VPNPhase1Policy model."""

    model = models.VPNPhase1Policy


class TestVPNPhase2PolicyModel(ModelTestCases.BaseModelTestCase):
    """Test VPNPhase2Policy model."""

    model = models.VPNPhase2Policy


class VPNProfilePhase1PolicyAssignmentModel(ModelTestCases.BaseModelTestCase):
    """Test VPNPhase1Policy model."""

    model = models.VPNProfilePhase1PolicyAssignment


class VPNProfilePhase2PolicyAssignmentModel(ModelTestCases.BaseModelTestCase):
    """Test VPNPhase1Policy model."""

    model = models.VPNProfilePhase2PolicyAssignment


class TestVPNModel(ModelTestCases.BaseModelTestCase):
    """Test VPN model."""

    model = models.VPN


class TestVPNTunnelModel(ModelTestCases.BaseModelTestCase):
    """Test VPNTunnel model."""

    model = models.VPNTunnel

    def test_clean(self):
        """Test custom clean method."""
        endpoint = models.VPNTunnelEndpoint.objects.first()
        tunnel = models.VPNTunnel(
            endpoint_a=endpoint,
            endpoint_z=endpoint,
        )
        with self.assertRaises(ValidationError):
            tunnel.clean()


class TestVPNTunnelEndpointModel(ModelTestCases.BaseModelTestCase):
    """Test VPNTunnelEndpoint model."""

    model = models.VPNTunnelEndpoint

    def test_clean(self):
        """Test model constraints."""
        with self.subTest("Test source_ipaddress conflicts with source_fqdn"):
            endpoint = models.VPNTunnelEndpoint(source_ipaddress=IPAddress.objects.first(), source_fqdn="cloud.com")
            with self.assertRaises(ValidationError):
                endpoint.clean()

        with self.subTest("Test at least one required field is missing"):
            endpoint = models.VPNTunnelEndpoint()
            with self.assertRaises(ValidationError):
                endpoint.clean()

        with self.subTest("Test Interface without device"):
            endpoint = models.VPNTunnelEndpoint(
                source_interface=Interface(
                    name="Ethernet",
                    module=Module(),
                ),
            )
            with self.assertRaises(ValidationError):
                endpoint.clean()

        with self.subTest("Test source_ipaddress is assigned to source_interface"):
            endpoint = models.VPNTunnelEndpoint(
                source_interface=Interface.objects.filter(device__isnull=False).first(),
                source_ipaddress=IPAddress.objects.filter(interfaces__isnull=True).first(),
            )
            with self.assertRaises(ValidationError):
                endpoint.clean()

        with self.subTest("Test source_interface and tunnel_interface are assigned to the same device"):
            source_int = Interface.objects.filter(device__isnull=False).first()
            tunnel_int = Interface(
                name="Tunnel0",
                device=Device.objects.exclude(id=source_int.device.id).first(),
                status=source_int.status,
                type="tunnel",
            )
            endpoint = models.VPNTunnelEndpoint(
                device=source_int.device, source_interface=source_int, tunnel_interface=tunnel_int
            )
            with self.assertRaises(ValidationError):
                endpoint.clean()

    def test_name(self):
        """Test dynamic name property."""
        endpoint = models.VPNTunnelEndpoint.objects.filter(source_interface__isnull=False).first()
        ip = IPAddress.objects.filter(interface_assignments__isnull=True).last()
        ip.interfaces.add(endpoint.source_interface)
        endpoint.source_ipaddress = ip
        endpoint.save()

        with self.subTest("Test name contains interface name, device name and IP address"):
            self.assertIn(endpoint.source_interface.name, endpoint.name)
            self.assertIn(endpoint.source_interface.device.name, endpoint.name)
            self.assertIn(endpoint.source_ipaddress.host, endpoint.name)

        with self.subTest("Test name contains interface name and device name"):
            endpoint = models.VPNTunnelEndpoint.objects.filter(
                source_interface__isnull=False, source_ipaddress__isnull=True
            ).first()
            self.assertIn(endpoint.source_interface.name, endpoint.name)
            self.assertIn(endpoint.source_interface.device.name, endpoint.name)

        with self.subTest("Test name is fqdn"):
            endpoint = (
                models.VPNTunnelEndpoint.objects.filter(source_fqdn__isnull=False).exclude(source_fqdn="").first()
            )
            self.assertEqual(endpoint.source_fqdn, endpoint.name)

    def test_save(self):
        """Test save adds dynamic fields."""
        interface = Interface.objects.filter(vpn_tunnel_endpoints_src_int__isnull=True, device__isnull=False).first()
        new_endpoint = models.VPNTunnelEndpoint.objects.create(source_interface=interface)

        with self.subTest("Test device field is saved"):
            self.assertEqual(new_endpoint.device, interface.device)

        with self.subTest("Test name field is saved"):
            self.assertEqual(new_endpoint.name, new_endpoint._name())


class VPNOverlayModelTestCase(VPNTerminationFixtureMixin, TestCase):
    """Behavioral tests for overlay-related VPN fields."""

    @classmethod
    def _get_vpn_status(cls):
        """Get or create an Active status for the VPN model."""
        return cls._get_status_for_model(models.VPN)

    @classmethod
    def setUpTestData(cls):
        cls.status = cls._get_vpn_status()

    def test_can_add_termination_non_p2p(self):
        vpn = models.VPN.objects.create(
            name="VXLAN Service",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="10001",
        )
        self.assertTrue(vpn.can_add_termination)

    def test_can_add_termination_p2p_under_limit(self):
        vpn = models.VPN.objects.create(
            name="VPWS Service",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPWS,
            status=self.status,
        )
        self.assertTrue(vpn.can_add_termination)

    def test_can_add_termination_p2p_at_limit(self):
        vpn = models.VPN.objects.create(
            name="VPWS Limited Service",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPWS,
            status=self.status,
        )
        interfaces = self._ensure_available_interfaces(2)
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[0])
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[1])
        self.assertFalse(vpn.can_add_termination)

    def test_can_add_termination_eplan_not_limited_to_two(self):
        vpn = models.VPN.objects.create(
            name="EPLAN Service",
            service_type=choices.VPNServiceTypeChoices.TYPE_EPLAN,
            status=self.status,
        )
        vlans = self._ensure_available_vlans(3)
        models.VPNTermination.objects.create(vpn=vpn, vlan=vlans[0])
        models.VPNTermination.objects.create(vpn=vpn, vlan=vlans[1])
        self.assertTrue(vpn.can_add_termination)

        termination = models.VPNTermination(vpn=vpn, vlan=vlans[2])
        termination.clean()

    def test_can_add_termination_evpn_vpws_at_limit(self):
        vpn = models.VPN.objects.create(
            name="EVPN VPWS Service",
            service_type=choices.VPNServiceTypeChoices.TYPE_EVPN_VPWS,
            status=self.status,
        )
        interfaces = self._ensure_available_interfaces(2)
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[0])
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[1])
        self.assertFalse(vpn.can_add_termination)

    def test_vpn_id_valid_vxlan_vni(self):
        vpn = models.VPN(
            name="Valid VNI Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="10000",
        )
        vpn.full_clean()

    def test_vpn_id_required_for_vxlan_service(self):
        vpn = models.VPN(
            name="Missing VNI Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
        )
        with self.assertRaises(ValidationError) as context:
            vpn.full_clean()
        self.assertIn("vpn_id", context.exception.message_dict)

    def test_vpn_id_vxlan_vni_too_high(self):
        vpn = models.VPN(
            name="High VNI Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="16777215",
        )
        with self.assertRaises(ValidationError) as context:
            vpn.full_clean()
        self.assertIn("vpn_id", context.exception.message_dict)

    def test_vpn_id_vxlan_boundary_values(self):
        for vpn_id in (
            choices.VPNServiceTypeChoices.VXLAN_VNI_MIN,
            choices.VPNServiceTypeChoices.VXLAN_VNI_MAX,
        ):
            with self.subTest(vpn_id=vpn_id):
                vpn = models.VPN(
                    name=f"Boundary VNI {vpn_id}",
                    service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
                    status=self.status,
                    vpn_id=str(vpn_id),
                )
                vpn.full_clean()

    def test_vpn_id_negative_rejected(self):
        vpn = models.VPN(
            name="Negative ID Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="-1",
        )
        with self.assertRaises(ValidationError) as context:
            vpn.full_clean()
        self.assertIn("vpn_id", context.exception.message_dict)

    def test_vpn_id_vxlan_requires_plain_digits(self):
        """int() accepts all of these as 100 or 1000, but a VNI must be written with the digits 0-9 only."""
        for vpn_id in (
            "+100",
            "1_000",
            "\u0661\u0660\u0660",  # 100 in Arabic-Indic digits
            "\uff11\uff10\uff10",  # 100 in fullwidth digits
        ):
            with self.subTest(vpn_id=vpn_id):
                vpn = models.VPN(
                    name=f"Non-plain VNI {vpn_id}",
                    service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
                    status=self.status,
                    vpn_id=vpn_id,
                )
                with self.assertRaises(ValidationError) as context:
                    vpn.full_clean()
                self.assertIn("vpn_id", context.exception.message_dict)

    def test_vpn_id_vxlan_leading_zeros_allowed(self):
        vpn = models.VPN(
            name="Leading Zeros VNI Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="0100",
        )
        vpn.full_clean()

    def test_vpn_id_non_vxlan_type_allows_large_value(self):
        vpn = models.VPN(
            name="Large VPLS ID Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPLS,
            status=self.status,
            vpn_id="99999999",
        )
        vpn.full_clean()

    # (vpn_id, the vpn_id_numeric derived from it)
    VPN_ID_NUMERIC_CASES = (
        ("100", 100),
        ("0100", 100),
        ("", None),
        ("abc", None),
        ("+100", None),
        ("65000:100", None),
        ("9223372036854775807", 9223372036854775807),  # the largest value the column can hold
        ("9223372036854775808", None),  # too large for the column
        (100, 100),  # set as a number in code; the database stores it as "100"
    )

    def test_vpn_id_numeric_is_derived_on_save(self):
        """vpn_id_numeric holds the number when vpn_id is written with the digits 0-9 only, otherwise None."""
        for vpn_id, expected in self.VPN_ID_NUMERIC_CASES:
            with self.subTest(vpn_id=vpn_id):
                vpn = models.VPN.objects.create(name=f"Numeric {vpn_id!r}", status=self.status, vpn_id=vpn_id)
                vpn.refresh_from_db()
                self.assertEqual(vpn.vpn_id_numeric, expected)

    def test_vpn_id_numeric_is_derived_on_bulk_create(self):
        """bulk_create() doesn't call save(), but VPN.objects.bulk_create() derives vpn_id_numeric in the same way."""
        vpns = models.VPN.objects.bulk_create(
            # A generator, which can be iterated only once.
            models.VPN(name=f"Numeric {vpn_id!r}", status=self.status, vpn_id=vpn_id)
            for vpn_id, _ in self.VPN_ID_NUMERIC_CASES
        )
        for vpn, (vpn_id, expected) in zip(vpns, self.VPN_ID_NUMERIC_CASES, strict=True):
            with self.subTest(vpn_id=vpn_id):
                vpn.refresh_from_db()
                self.assertEqual(vpn.vpn_id_numeric, expected)

    def test_vpn_id_numeric_follows_vpn_id_changes(self):
        vpn = models.VPN.objects.create(name="Numeric Follows Test", status=self.status, vpn_id="100")
        vpn.vpn_id = "abc"
        vpn.save()
        vpn.refresh_from_db()
        self.assertIsNone(vpn.vpn_id_numeric)

        vpn.vpn_id = "200"
        vpn.save(update_fields=["vpn_id"])
        vpn.refresh_from_db()
        self.assertEqual(vpn.vpn_id_numeric, 200)

        vpn.vpn_id = "300"
        models.VPN.objects.bulk_update([vpn], ["vpn_id"])
        vpn.refresh_from_db()
        self.assertEqual(vpn.vpn_id_numeric, 300)

        # A bulk_create() that updates the existing VPN with the same name, rather than adding one
        models.VPN.objects.bulk_create(
            [models.VPN(name=vpn.name, status=self.status, vpn_id="400")],
            update_conflicts=True,
            # PostgreSQL needs the fields whose conflict triggers the update; MySQL uses every unique field.
            unique_fields=["name"] if connection.features.supports_update_conflicts_with_target else None,
            update_fields=["vpn_id"],
        )
        vpn.refresh_from_db()
        self.assertEqual(vpn.vpn_id_numeric, 400)

    def test_vpn_id_numeric_orders_numerically(self):
        """Ordering by vpn_id puts "10" before "9"; ordering by vpn_id_numeric does not."""
        for vpn_id in ("10", "9", "100"):
            models.VPN.objects.create(name=f"Ordering {vpn_id}", status=self.status, vpn_id=vpn_id)
        vpns = models.VPN.objects.filter(name__startswith="Ordering ")
        self.assertEqual(list(vpns.order_by("vpn_id").values_list("vpn_id", flat=True)), ["10", "100", "9"])
        self.assertEqual(list(vpns.order_by("vpn_id_numeric").values_list("vpn_id", flat=True)), ["9", "10", "100"])

    def test_tenant_relationship(self):
        tenant = self._ensure_tenant()
        vpn = models.VPN.objects.create(
            name="VPN Tenant Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="11000",
            tenant=tenant,
        )
        self.assertEqual(vpn.tenant, tenant)
        self.assertIn(vpn, tenant.vpns.all())


class VPNTerminationModelTestCase(VPNTerminationFixtureMixin, ModelTestCases.BaseModelTestCase):
    """Behavioral tests for VPNTermination."""

    model = models.VPNTermination

    @classmethod
    def _get_vpn_status(cls):
        return cls._get_status_for_model(models.VPN)

    @classmethod
    def setUpTestData(cls):
        cls.status = cls._get_vpn_status()
        cls.vpn = models.VPN.objects.create(
            name="VPN For Termination Tests",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=cls.status,
            vpn_id="12000",
        )
        cls.seed_termination = models.VPNTermination.objects.create(vpn=cls.vpn, vlan=cls._ensure_available_vlans(1)[0])

    def test_str_with_assigned_object(self):
        vlan = self._ensure_available_vlans(1)[0]
        termination = models.VPNTermination.objects.create(vpn=self.vpn, vlan=vlan)
        self.assertEqual(str(termination), f"{vlan} <> {self.vpn}")

    def test_clean_requires_exactly_one_object(self):
        termination = models.VPNTermination(vpn=self.vpn)
        with self.assertRaises(ValidationError):
            termination.clean()

    def test_clean_rejects_multiple_objects(self):
        vlan = self._ensure_available_vlans(1)[0]
        interface = self._ensure_available_interfaces(1)[0]
        termination = models.VPNTermination(vpn=self.vpn, vlan=vlan, interface=interface)
        with self.assertRaises(ValidationError):
            termination.clean()

    def test_clean_p2p_limit_exceeded(self):
        vpn = models.VPN.objects.create(
            name="P2P Termination Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPWS,
            status=self.status,
        )
        interfaces = self._ensure_available_interfaces(3)
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[0])
        models.VPNTermination.objects.create(vpn=vpn, interface=interfaces[1])

        termination = models.VPNTermination(vpn=vpn, interface=interfaces[2])
        with self.assertRaises(ValidationError):
            termination.clean()

    def test_duplicate_termination_rejected_by_validation(self):
        interface = self._ensure_available_interfaces(1)[0]
        models.VPNTermination.objects.create(vpn=self.vpn, interface=interface)
        with self.assertRaises(ValidationError):
            models.VPNTermination(vpn=self.vpn, interface=interface).validated_save()

    def test_termination_with_interface(self):
        interface = self._ensure_available_interfaces(1)[0]
        termination = models.VPNTermination.objects.create(vpn=self.vpn, interface=interface)
        self.assertEqual(termination.assigned_object, interface)
        self.assertEqual(termination.assigned_object_type, "dcim.interface")
        self.assertEqual(termination.assigned_object_parent, interface.device)

    def test_termination_with_vlan(self):
        vlan = self._ensure_available_vlans(1)[0]
        termination = models.VPNTermination.objects.create(vpn=self.vpn, vlan=vlan)
        self.assertEqual(termination.assigned_object, vlan)
        self.assertEqual(termination.assigned_object_type, "ipam.vlan")

    def test_termination_with_vm_interface(self):
        vm_interface = self._ensure_available_vm_interfaces(1)[0]
        termination = models.VPNTermination.objects.create(vpn=self.vpn, vm_interface=vm_interface)
        self.assertEqual(termination.assigned_object, vm_interface)
        self.assertEqual(termination.assigned_object_type, "virtualization.vminterface")

    def test_cascade_delete_on_vpn_delete(self):
        interface = self._ensure_available_interfaces(1)[0]
        vpn = models.VPN.objects.create(
            name="Cascade Delete Termination Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self.status,
            vpn_id="13000",
        )
        termination = models.VPNTermination.objects.create(vpn=vpn, interface=interface)
        termination_pk = termination.pk

        vpn.delete()
        self.assertFalse(models.VPNTermination.objects.filter(pk=termination_pk).exists())


class VPNGroupModelTestCase(ModelTestCases.BaseModelTestCase):
    """Generic and behavioral tests for VPNGroup."""

    model = models.VPNGroup

    def test_range_is_required(self):
        group = models.VPNGroup(name="No Range Group")
        with self.assertRaises(ValidationError) as context:
            group.full_clean()
        self.assertIn("range", context.exception.message_dict)

    def test_range_accepts_the_full_vni_range(self):
        models.VPNGroup(name="Full Range Group", range="1-16777214").full_clean()

    def test_range_outside_vni_bounds_is_rejected(self):
        for vpn_range in ("0-100", "16777000-16777215"):
            with self.subTest(range=vpn_range):
                group = models.VPNGroup(name=f"Out Of Bounds Group {vpn_range}", range=vpn_range)
                with self.assertRaises(ValidationError) as context:
                    group.full_clean()
                self.assertIn("range", context.exception.message_dict)

    def test_range_is_normalized(self):
        group = models.VPNGroup(name="Normalized Range Group", range="300-399, 100-199,200-299")
        group.full_clean()
        self.assertEqual(group.range, "100-399")

    def test_location_type_must_allow_vpn_groups(self):
        location_type = LocationType.objects.create(name="VPN Group Test Location Type")
        location = Location.objects.create(
            name="VPN Group Test Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        group = models.VPNGroup(name="Located Group", range="1-100", location=location)
        with self.assertRaises(ValidationError) as context:
            group.full_clean()
        self.assertIn("location", context.exception.message_dict)

        location_type.content_types.add(ContentType.objects.get_for_model(models.VPNGroup))
        group.full_clean()

    def test_str(self):
        self.assertEqual(str(models.VPNGroup(name="Group A", range="1-10")), "Group A")


class VPNGroupMembershipTestCase(TestCase):
    """Rules for VPNs in a VPN group."""

    @classmethod
    def setUpTestData(cls):
        cls.vpn_group = models.VPNGroup.objects.create(name="Membership Group", range="10000-10999,20000")
        for vpn_id in ("10000", "10001", "10002"):
            models.VPN.objects.create(name=f"Member {vpn_id}", vpn_group=cls.vpn_group, vpn_id=vpn_id)

    def new_vpn(self, vpn_id, **kwargs):
        return models.VPN(name=f"New VPN {vpn_id!r}", vpn_group=self.vpn_group, vpn_id=vpn_id, **kwargs)

    def assert_invalid(self, instance, field_name):
        """Assert that full_clean() rejects `instance` with an error on `field_name`, and return those errors."""
        with self.assertRaises(ValidationError) as context:
            instance.full_clean()
        self.assertIn(field_name, context.exception.message_dict)
        return context.exception.message_dict[field_name]

    def test_vpn_id_in_group_range_is_valid(self):
        for vpn_id in ("10003", "10999", "20000"):
            with self.subTest(vpn_id=vpn_id):
                vpn = self.new_vpn(vpn_id)
                vpn.full_clean()
                self.assertEqual(vpn.vpn_id_numeric, int(vpn_id))

    def test_vpn_id_must_be_digits_without_leading_zeros(self):
        for vpn_id in ("", "abc", "65000:100", "+10003", " 10003", "010003"):
            with self.subTest(vpn_id=vpn_id):
                self.assert_invalid(self.new_vpn(vpn_id), "vpn_id")

    def test_vpn_id_must_be_in_group_range(self):
        for vpn_id in ("0", "9999", "11000", "19999", "20001", "99999999999999999999"):
            with self.subTest(vpn_id=vpn_id):
                errors = self.assert_invalid(self.new_vpn(vpn_id), "vpn_id")
                self.assertEqual(errors, ["Identifier is not contained in VPN group range (10000-10999,20000)."])

    def test_vpn_id_must_be_unique_in_group(self):
        errors = self.assert_invalid(self.new_vpn("10000"), NON_FIELD_ERRORS)
        self.assertEqual(errors, ["A VPN with this identifier already exists in this VPN group."])

    def test_vpn_id_may_repeat_outside_the_group(self):
        other_group = models.VPNGroup.objects.create(name="Other Group", range="10000-10999")
        models.VPN(name="Other Group VPN", vpn_group=other_group, vpn_id="10000").full_clean()
        models.VPN(name="Ungrouped VPN", vpn_id="10000").full_clean()

    def test_database_rejects_duplicate_vpn_id_in_group(self):
        """The database enforces uniqueness by numeric value, even for code that skips validation or save()."""
        member = self.vpn_group.vpns.get(vpn_id="10002")
        for vpn_id in ("10000", "010000", 10000):
            with self.subTest(vpn_id=vpn_id):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    models.VPN.objects.create(name=f"Duplicate {vpn_id!r}", vpn_group=self.vpn_group, vpn_id=vpn_id)
                with self.assertRaises(IntegrityError), transaction.atomic():
                    models.VPN.objects.bulk_create([self.new_vpn(vpn_id)])
                member.vpn_id = vpn_id
                with self.assertRaises(IntegrityError), transaction.atomic():
                    models.VPN.objects.bulk_update([member], ["vpn_id"])

    def test_service_type_must_match_the_group(self):
        evpn = choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN
        evpn_group = models.VPNGroup.objects.create(name="EVPN Group", range="1-100", service_type=evpn)
        for service_type in ("", choices.VPNServiceTypeChoices.TYPE_VXLAN):
            with self.subTest(service_type=service_type):
                vpn = models.VPN(name="EVPN Member", vpn_group=evpn_group, vpn_id="1", service_type=service_type)
                self.assert_invalid(vpn, "service_type")
        models.VPN(name="EVPN Member", vpn_group=evpn_group, vpn_id="1", service_type=evpn).full_clean()

    def test_group_without_service_type_allows_any_service_type(self):
        for service_type in ("", choices.VPNServiceTypeChoices.TYPE_VXLAN, choices.VPNServiceTypeChoices.TYPE_VPLS):
            with self.subTest(service_type=service_type):
                self.new_vpn("10003", service_type=service_type).full_clean()

    def test_group_with_vpns_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.vpn_group.delete()

    def test_group_range_must_keep_its_vpn_ids(self):
        self.vpn_group.range = "10002-10999"
        errors = self.assert_invalid(self.vpn_group, "range")
        self.assertEqual(errors, ["VPN group range may not be re-sized due to existing VPNs (IDs: 10000-10001)."])

        self.vpn_group.range = "10000-10002"
        self.vpn_group.full_clean()

    def test_group_service_type_must_match_its_vpns(self):
        vxlan = choices.VPNServiceTypeChoices.TYPE_VXLAN
        self.vpn_group.service_type = vxlan
        self.assert_invalid(self.vpn_group, "service_type")

        self.vpn_group.vpns.update(service_type=vxlan)
        self.vpn_group.full_clean()


class VPNGroupAvailabilityTestCase(TestCase):
    """Finding the identifiers in a VPN group that no VPN uses."""

    def create_vpn_group(self, vpn_range, used_ids=()):
        vpn_group = models.VPNGroup.objects.create(name=f"Availability {vpn_range} {used_ids}", range=vpn_range)
        for vpn_id in used_ids:
            models.VPN.objects.create(name=f"{vpn_group.name} VPN {vpn_id}", vpn_group=vpn_group, vpn_id=str(vpn_id))
        return vpn_group

    def test_free_vpn_id_intervals(self):
        for vpn_range, used_ids, expected in (
            ("1-10", (), [(1, 10)]),
            ("1-10", (1, 5, 10), [(2, 4), (6, 9)]),
            ("1-3", (1, 2, 3), []),
            ("1-5,10-15", (5, 10), [(1, 4), (11, 15)]),
            ("1-16777214", (100,), [(1, 99), (101, 16777214)]),
        ):
            with self.subTest(range=vpn_range, used_ids=used_ids):
                vpn_group = self.create_vpn_group(vpn_range, used_ids)
                self.assertEqual(vpn_group.free_vpn_id_intervals(), expected)

    def test_free_vpn_id_intervals_ignore_ids_outside_the_range(self):
        """A VPN saved without validation may have an identifier outside the range; it doesn't change the result."""
        vpn_group = self.create_vpn_group("10-20", (5, 15, 25))
        self.assertEqual(vpn_group.free_vpn_id_intervals(), [(10, 14), (16, 20)])

    def test_free_vpn_id_intervals_take_one_query_whatever_the_range_size(self):
        vpn_group = self.create_vpn_group("1-16777214", (1,))
        with self.assertNumQueries(1):
            self.assertEqual(vpn_group.free_vpn_id_intervals(), [(2, 16777214)])

    def test_iter_available_vpn_ids(self):
        vpn_group = self.create_vpn_group("1-3,10-16777214", (2, 10))
        self.assertEqual(list(islice(vpn_group.iter_available_vpn_ids(), 4)), [1, 3, 11, 12])

    def test_get_next_available_vpn_id(self):
        vpn_group = self.create_vpn_group("5-6")
        self.assertEqual(vpn_group.get_next_available_vpn_id(), 5)
        models.VPN.objects.create(name="Next Available 5", vpn_group=vpn_group, vpn_id="5")
        self.assertEqual(vpn_group.get_next_available_vpn_id(), 6)
        models.VPN.objects.create(name="Next Available 6", vpn_group=vpn_group, vpn_id="6")
        self.assertIsNone(vpn_group.get_next_available_vpn_id())
