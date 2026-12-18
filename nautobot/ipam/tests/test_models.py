from unittest import skipIf
from unittest.mock import patch

from constance.test import override_config
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import connection, IntegrityError, transaction
from django.db.models import ProtectedError
import netaddr

from nautobot.core.testing import TestCase
from nautobot.core.testing.models import ModelTestCases
from nautobot.dcim import choices as dcim_choices
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Module,
    ModuleBay,
    ModuleType,
    VirtualDeviceContext,
)
from nautobot.extras.models import Role, Status
from nautobot.ipam.choices import IPAddressTypeChoices, PrefixTypeChoices, ServiceProtocolChoices
from nautobot.ipam.models import (
    get_default_namespace,
    IPAddress,
    IPAddressRange,
    IPAddressToInterface,
    Namespace,
    Prefix,
    RIR,
    RouteTarget,
    Service,
    VLAN,
    VLANGroup,
    VRF,
    VRFDeviceAssignment,
)
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface


class IPAddressToInterfaceTest(TestCase):
    """Tests for `nautobot.ipam.models.IPAddressToInterface`."""

    @classmethod
    def setUpTestData(cls):
        cls.namespace = Namespace.objects.create(name="IPAM Models Test Namespace")
        cls.status = Status.objects.get(name="Active")
        cls.prefix = Prefix.objects.create(prefix="192.0.2.0/24", status=cls.status, namespace=cls.namespace)
        cls.test_device = Device.objects.create(
            name="device1",
            role=Role.objects.get_for_model(Device).first(),
            device_type=DeviceType.objects.first(),
            location=Location.objects.get_for_model(Device).first(),
            status=Status.objects.get_for_model(Device).first(),
        )
        int_status = Status.objects.get_for_model(Interface).first()
        int_role = Role.objects.get_for_model(Interface).first()
        cls.test_int1 = Interface.objects.create(
            device=cls.test_device,
            name="int1",
            status=int_status,
            role=int_role,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
        )
        cls.test_int2 = Interface.objects.create(
            device=cls.test_device,
            name="int2",
            status=int_status,
            role=int_role,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
        )
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(name="cluster1", cluster_type=cluster_type)
        vmint_status = Status.objects.get_for_model(VMInterface).first()
        vmint_role = Role.objects.get_for_model(VMInterface).first()
        cls.test_vm = VirtualMachine.objects.create(
            name="vm1",
            cluster=cluster,
            status=Status.objects.get_for_model(VirtualMachine).first(),
            role=Role.objects.get_for_model(VirtualMachine).first(),
        )
        cls.test_vmint1 = VMInterface.objects.create(
            name="vmint1",
            virtual_machine=cls.test_vm,
            status=vmint_status,
        )
        cls.test_vmint2 = VMInterface.objects.create(
            name="vmint2",
            virtual_machine=cls.test_vm,
            status=vmint_status,
            role=vmint_role,
        )

    def test_removing_ip_addresses_containing_host_device_primary_ip_nullifies_host_device_primary_ip(self):
        """
        Test that removing IPAddress from an Interface that is the host Device's primary ip nullifies the primary_ip field.
        """
        dev_ip_addr = IPAddress.objects.last()
        self.test_int1.add_ip_addresses(dev_ip_addr)
        self.test_int2.add_ip_addresses(dev_ip_addr)
        ip_to_interface_1 = IPAddressToInterface.objects.get(interface=self.test_int1, ip_address=dev_ip_addr)
        ip_to_interface_2 = IPAddressToInterface.objects.get(interface=self.test_int2, ip_address=dev_ip_addr)
        self.assertIsNotNone(ip_to_interface_1)
        self.assertIsNotNone(ip_to_interface_2)
        if dev_ip_addr.ip_version == 4:
            self.test_device.primary_ip4 = dev_ip_addr
        else:
            self.test_device.primary_ip6 = dev_ip_addr
        self.test_device.save()
        # You can delete IPAddress from the first Interface without nullifying primary_ip field
        # Since the second Interface still contains that IPAddress
        self.test_int1.remove_ip_addresses(dev_ip_addr)
        self.test_device.refresh_from_db()
        if dev_ip_addr.ip_version == 4:
            self.assertEqual(self.test_device.primary_ip4, dev_ip_addr)
        else:
            self.assertEqual(self.test_device.primary_ip6, dev_ip_addr)
        # This operation should nullify the device's primary_ip field since test_int2 is the only Interface
        # that contains the primary ip
        self.test_int2.remove_ip_addresses(dev_ip_addr)
        self.test_device.refresh_from_db()
        if dev_ip_addr.ip_version == 4:
            self.assertEqual(self.test_device.primary_ip4, None)
        else:
            self.assertEqual(self.test_device.primary_ip6, None)

    def test_removing_ip_addresses_containing_host_vm_primary_ip_nullifies_host_vm_primary_ip(self):
        """
        Test that removing IPAddress from an Interface that is the host Virtual Machine's primary ip nullifies the primary_ip field.
        """
        vm_ip_addr = IPAddress.objects.last()
        self.test_vmint1.add_ip_addresses(vm_ip_addr)
        self.test_vmint2.add_ip_addresses(vm_ip_addr)
        ip_to_vminterface_1 = IPAddressToInterface.objects.get(vm_interface=self.test_vmint1, ip_address=vm_ip_addr)
        ip_to_vminterface_2 = IPAddressToInterface.objects.get(vm_interface=self.test_vmint2, ip_address=vm_ip_addr)
        self.assertIsNotNone(ip_to_vminterface_1)
        self.assertIsNotNone(ip_to_vminterface_2)
        if vm_ip_addr.ip_version == 4:
            self.test_vm.primary_ip4 = vm_ip_addr
        else:
            self.test_vm.primary_ip6 = vm_ip_addr
        self.test_vm.save()
        # You can delete IPAddress from the first Interface without nullifying primary_ip field
        # Since the second Interface still contains that IPAddress
        self.test_vmint1.remove_ip_addresses(vm_ip_addr)
        self.test_vm.refresh_from_db()
        if vm_ip_addr.ip_version == 4:
            self.assertEqual(self.test_vm.primary_ip4, vm_ip_addr)
        else:
            self.assertEqual(self.test_vm.primary_ip6, vm_ip_addr)
        # This operation should nullify the device's primary_ip field since test_int2 is the only Interface
        # that contains the primary ip
        self.test_vmint2.remove_ip_addresses(vm_ip_addr)
        self.test_vm.refresh_from_db()
        if vm_ip_addr.ip_version == 4:
            self.assertEqual(self.test_vm.primary_ip4, None)
        else:
            self.assertEqual(self.test_vm.primary_ip6, None)

    def test_ip_address_to_interface_uniqueness_constraint(self):
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        IPAddressToInterface.objects.create(interface=self.test_int1, ip_address=ip_addr)
        with self.assertRaises(ValidationError):
            IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, interface=self.test_int1, ip_address=ip_addr
            )
        IPAddressToInterface.objects.create(vm_interface=self.test_vmint1, ip_address=ip_addr)
        with self.assertRaises(ValidationError):
            IPAddressToInterface.objects.create(vm_interface=self.test_vmint1, ip_address=ip_addr)

    def test_pre_save_signal_invoked_on_ip_address_to_interface_manual_creation(self):
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        with self.assertRaises(ValidationError) as cm:
            IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, interface=self.test_int1, ip_address=ip_addr
            )
        self.assertIn(
            "Cannot use a single instance to associate to both an Interface and a VMInterface.", str(cm.exception)
        )
        with self.assertRaises(ValidationError) as cm:
            IPAddressToInterface.objects.create(vm_interface=None, interface=None, ip_address=ip_addr)
        self.assertIn("Must associate to either an Interface or a VMInterface.", str(cm.exception))

    def test_m2m_save_signal_prevents_iface_ipaddress_and_vminterface_through_defaults(self):
        """Test that the m2m save signal prevents a VMInterface from using the same IPAddressToInterface instance as an Interface."""
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        with self.assertRaises(ValidationError) as cm:
            self.test_int1.ip_addresses.add(ip_addr, through_defaults={"vm_interface": self.test_vmint1})

        self.assertIn(
            "Cannot use a single instance to associate to both an Interface and a VMInterface.", str(cm.exception)
        )

    def test_m2m_save_signal_prevents_vminterface_ipaddress_and_interface_through_defaults(self):
        """Test that the m2m save signal prevents an Interface from using the same IPAddressToInterface instance as a VMInterface."""
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        with self.assertRaises(ValidationError) as cm:
            self.test_vmint1.ip_addresses.add(ip_addr, through_defaults={"interface": self.test_int1})

        self.assertIn(
            "Cannot use a single instance to associate to both an Interface and a VMInterface.", str(cm.exception)
        )

    def test_m2m_save_signal_prevents_ipaddress_interface_and_vminterface_through_defaults(self):
        """Test that the m2m save signal prevents an Interface being added to an IPAddress with a VMInterface through_defaults."""
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)

        with self.assertRaises(ValidationError) as cm:
            ip_addr.interfaces.add(self.test_int1, through_defaults={"vm_interface": self.test_vmint1})

        self.assertIn(
            "Cannot use a single instance to associate to both an Interface and a VMInterface.", str(cm.exception)
        )

    def test_m2m_save_signal_prevents_ipaddress_vminterface_and_interface_through_defaults(self):
        """Test that the m2m save signal prevents a VMInterface being added to an IPAddress with an Interface through_defaults."""
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)

        with self.assertRaises(ValidationError) as cm:
            ip_addr.vm_interfaces.add(self.test_vmint1, through_defaults={"interface": self.test_int1})

        self.assertIn(
            "Cannot use a single instance to associate to both an Interface and a VMInterface.", str(cm.exception)
        )

    def test_primary_ip_retained_when_deleted_from_device_or_module_interface(self):
        """Test primary_ip4 remains set when the same IP is assigned to multiple interfaces and deleted from one."""

        # Create a module bay on the existing device
        device_module_bay = ModuleBay.objects.create(parent_device=self.test_device, name="Test Bay")

        # Create a module with an interface and add it to the module bay on the device
        module = Module.objects.create(
            module_type=ModuleType.objects.first(),
            status=Status.objects.get_for_model(Module).first(),
            parent_module_bay=device_module_bay,
        )

        # Set status for the module interface
        int_status = Status.objects.get_for_model(Interface).first()

        # Create an interface on the module
        interface_module = Interface.objects.create(
            name="eth0_module",
            module=module,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
            status=int_status,
        )

        # Link the module to the device
        self.test_device.installed_device = interface_module
        self.test_device.save()

        # Create IP and assign it to multiple interfaces
        ip_address = IPAddress.objects.create(address="192.0.2.1/24", namespace=self.namespace, status=self.status)
        assignment_device_int1 = IPAddressToInterface.objects.create(interface=self.test_int1, ip_address=ip_address)
        assignment_module_int1 = IPAddressToInterface.objects.create(interface=interface_module, ip_address=ip_address)

        # Set the primary IP on the device
        self.test_device.primary_ip4 = assignment_device_int1.ip_address
        self.test_device.save()

        # Verify that the primary IP is set
        self.assertEqual(self.test_device.primary_ip4, ip_address)

        # Delete the IP assignment from one interface
        assignment_device_int1.delete()

        # Refresh and check that the primary IP is still assigned
        self.test_device.refresh_from_db()
        self.assertEqual(self.test_device.primary_ip4, ip_address)

        # Verify remaining IP assignments on the IP object
        remaining_assignments = ip_address.interface_assignments.all()
        self.assertEqual(remaining_assignments.count(), 1)
        self.assertIn(assignment_module_int1, remaining_assignments)

    def test_primary_ip_retained_when_deleted_from_device_interface_with_nested_module(self):
        """Test primary_ip4 remains set when the same IP is assigned to a device and nested module interfaces, and deleted from the device interface."""

        # Create a module bay on the existing device
        device_module_bay = ModuleBay.objects.create(parent_device=self.test_device, name="Primary Module Bay")

        # Create a primary module with an interface and add it to the module bay on the device
        primary_module = Module.objects.create(
            module_type=ModuleType.objects.first(),
            status=Status.objects.get_for_model(Module).first(),
            parent_module_bay=device_module_bay,
        )

        # Create a secondary module bay within the primary module for nested module creation
        nested_module_bay = ModuleBay.objects.create(parent_module=primary_module, name="Nested Module Bay")

        # Create a nested module within the primary module's module bay
        nested_module = Module.objects.create(
            module_type=ModuleType.objects.first(),
            status=Status.objects.get_for_model(Module).first(),
            parent_module_bay=nested_module_bay,
        )

        # Set status for the nested module interface
        int_status = Status.objects.get_for_model(Interface).first()

        # Create an interface on the nested module and assign an IP
        nested_interface = Interface.objects.create(
            name="eth0_nested",
            module=nested_module,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
            status=int_status,
        )

        # Create IP and assign it to both the device and the nested module interface
        ip_address = IPAddress.objects.create(address="192.0.2.1/24", namespace=self.namespace, status=self.status)
        assignment_device_int1 = IPAddressToInterface.objects.create(interface=self.test_int1, ip_address=ip_address)
        assignment_nested_module = IPAddressToInterface.objects.create(
            interface=nested_interface, ip_address=ip_address
        )

        # Set the primary IP on the device to the IP on the device interface
        self.test_device.primary_ip4 = assignment_nested_module.ip_address
        self.test_device.save()

        # Verify that the primary IP is correctly set
        self.assertEqual(self.test_device.primary_ip4, ip_address)

        # Delete the IP assignment from the device interface
        assignment_device_int1.delete()

        # Refresh and check that the primary IP is still assigned to the device
        self.test_device.refresh_from_db()
        self.assertEqual(self.test_device.primary_ip4, ip_address)

        # Confirm that the IP is still associated with the nested module interface
        remaining_assignments = ip_address.interface_assignments.all()
        self.assertEqual(remaining_assignments.count(), 1)
        self.assertIn(assignment_nested_module, remaining_assignments)

    def test_ip_address_to_interface_delete_signal_no_save_when_device_has_no_primary_ips(self):
        """
        Test that Device is not saved when removing an IP from an interface and the device
        has no primary IPs assigned.
        """
        # Create an IP address
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)

        # Assign IP to interface
        assignment_device_int1 = IPAddressToInterface.objects.create(interface=self.test_int1, ip_address=ip_addr)

        # Mock the device save method to verify it's not called
        with patch.object(self.test_device, "save") as mock_save:
            # Remove the IP assignment from interface - this should NOT trigger a device save
            assignment_device_int1.delete()

            # Assert save was not called since no primary IPs were affected
            mock_save.assert_not_called()

    def test_ip_address_to_interface_delete_signal_no_save_when_removing_non_primary_ip_from_device(self):
        """
        Test that Device is not saved when removing an IP from an interface and the IP
        is not the device's primary IP.
        """
        # Test removing non-primary IPv4 assignment
        with self.subTest("IPv4 non-primary IP removal"):
            # Create IPv4 addresses
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )
            other_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.2/24", status=self.status, namespace=self.namespace
            )

            # Assign primary IP to interface first (required before setting as primary)
            IPAddressToInterface.objects.create(interface=self.test_int2, ip_address=primary_ipv4_addr)

            # Set it as the device's primary IP
            self.test_device.primary_ip4 = primary_ipv4_addr
            self.test_device.save()

            # Assign the other IP to a different interface
            assignment_other_ipv4 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=other_ipv4_addr
            )

            with patch.object(self.test_device, "save") as mock_save:
                assignment_other_ipv4.delete()
                mock_save.assert_not_called()

        # Test removing non-primary IPv6 assignment
        with self.subTest("IPv6 non-primary IP removal"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create IPv6 addresses
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )
            other_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::2/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IP to interface first (required before setting as primary)
            IPAddressToInterface.objects.create(interface=self.test_int2, ip_address=primary_ipv6_addr)

            # Set it as the device's primary IP
            self.test_device.primary_ip6 = primary_ipv6_addr
            self.test_device.save()

            # Assign the other IP to a different interface
            assignment_other_ipv6 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=other_ipv6_addr
            )

            with patch.object(self.test_device, "save") as mock_save:
                assignment_other_ipv6.delete()
                mock_save.assert_not_called()

    def test_ip_address_to_interface_delete_signal_save_when_removing_primary_ip_from_device(self):
        """
        Test that Device is saved when removing an IP from an interface and the IP is the device's
        primary IP and no other assignments exist.
        """
        # Test removing primary IPv4 assignment
        with self.subTest("IPv4 primary IP removal"):
            # Create primary IPv4 address
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv4 to an interface first
            assignment_primary_ipv4 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=primary_ipv4_addr
            )

            # Set it as the device's primary IP
            self.test_device.primary_ip4 = primary_ipv4_addr
            self.test_device.save()

            # Mock the device save method to verify it's called
            with patch.object(self.test_device, "save") as mock_save:
                # Remove the primary IP assignment - this SHOULD trigger a device save
                assignment_primary_ipv4.delete()

                # Assert save was called to nullify primary_ip4
                mock_save.assert_called_once()

        # Test removing primary IPv6 assignment
        with self.subTest("IPv6 primary IP removal"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create primary IPv6 address
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv6 to an interface first
            assignment_primary_ipv6 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=primary_ipv6_addr
            )

            # Set it as the device's primary IP
            self.test_device.primary_ip6 = primary_ipv6_addr
            self.test_device.save()

            # Mock the device save method to verify it's called
            with patch.object(self.test_device, "save") as mock_save:
                # Remove the primary IP assignment - this SHOULD trigger a device save
                assignment_primary_ipv6.delete()

                # Assert save was called to nullify primary_ip6
                mock_save.assert_called_once()

    def test_ip_address_to_interface_delete_signal_no_save_when_device_primary_ip_has_multiple_assignments(self):
        """
        Test that Device is not saved when removing an IP from an interface and the IP is the device's
        primary IP but is assigned to other interfaces on that device.
        """
        # Test IPv4 primary IP with multiple assignments
        with self.subTest("IPv4 primary IP with multiple assignments"):
            # Create primary IPv4 address
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )
            # Assign primary IPv4 to multiple interfaces
            assignment_ipv4_int1 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=primary_ipv4_addr
            )
            IPAddressToInterface.objects.create(interface=self.test_int2, ip_address=primary_ipv4_addr)

            # Set it as the device's primary IP
            self.test_device.primary_ip4 = primary_ipv4_addr
            self.test_device.save()

            # Mock the device save method to verify it's not called
            with patch.object(self.test_device, "save") as mock_save:
                # Remove primary IP from one interface - should NOT trigger save since other assignment exists
                assignment_ipv4_int1.delete()

                # Assert save was not called since IP is still assigned to test_int2
                mock_save.assert_not_called()

        # Test IPv6 primary IP with multiple assignments
        with self.subTest("IPv6 primary IP with multiple assignments"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create primary IPv6 address
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv6 to multiple interfaces
            assignment_ipv6_int1 = IPAddressToInterface.objects.create(
                interface=self.test_int1, ip_address=primary_ipv6_addr
            )
            IPAddressToInterface.objects.create(interface=self.test_int2, ip_address=primary_ipv6_addr)

            # Set it as the device's primary IP
            self.test_device.primary_ip6 = primary_ipv6_addr
            self.test_device.save()

            # Mock the device save method to verify it's not called
            with patch.object(self.test_device, "save") as mock_save:
                # Remove primary IP from one interface - should NOT trigger save since other assignment exists
                assignment_ipv6_int1.delete()

                # Assert save was not called since IP is still assigned to test_int2
                mock_save.assert_not_called()

    def test_ip_address_to_interface_delete_signal_no_save_when_vm_has_no_primary_ips(self):
        """
        Test that VM is not saved when removing an IP from a VM interface and the VM
        has no primary IPs assigned.
        """
        # Create an IP address
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)

        # VM has no primary IPs by default (both are None)

        # Assign IP to VM interface
        assignment_vm_int1 = IPAddressToInterface.objects.create(vm_interface=self.test_vmint1, ip_address=ip_addr)

        # Mock the VM save method to verify it's not called
        with patch.object(self.test_vm, "save") as mock_save:
            # Remove the IP assignment from VM interface - this should NOT trigger a VM save
            assignment_vm_int1.delete()

            # Assert save was not called since no primary IPs were affected
            mock_save.assert_not_called()

    def test_ip_address_to_interface_delete_signal_no_save_when_removing_non_primary_ip_from_vm(self):
        """
        Test that VM is not saved when removing an IP from a VM interface and the IP
        is not the VM's primary IP.
        """
        # Test removing non-primary IPv4 assignment
        with self.subTest("IPv4 non-primary IP removal"):
            # Create IPv4 addresses
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )
            other_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.2/24", status=self.status, namespace=self.namespace
            )

            # Assign primary IP to VM interface first (required before setting as primary)
            IPAddressToInterface.objects.create(vm_interface=self.test_vmint2, ip_address=primary_ipv4_addr)

            # Set it as the VM's primary IP
            self.test_vm.primary_ip4 = primary_ipv4_addr
            self.test_vm.save()

            # Assign the other IP to a different VM interface
            assignment_vm_int1 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=other_ipv4_addr
            )

            with patch.object(self.test_vm, "save") as mock_save:
                assignment_vm_int1.delete()
                mock_save.assert_not_called()

        # Test removing non-primary IPv6 assignment
        with self.subTest("IPv6 non-primary IP removal"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create IPv6 addresses
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )
            other_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::2/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IP to VM interface first (required before setting as primary)
            IPAddressToInterface.objects.create(vm_interface=self.test_vmint2, ip_address=primary_ipv6_addr)

            # Set it as the VM's primary IP
            self.test_vm.primary_ip6 = primary_ipv6_addr
            self.test_vm.save()

            # Assign the other IP to a different VM interface
            assignment_vm_int1 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=other_ipv6_addr
            )

            with patch.object(self.test_vm, "save") as mock_save:
                assignment_vm_int1.delete()
                mock_save.assert_not_called()

    def test_ip_address_to_interface_delete_signal_save_when_removing_primary_ip_from_vm(self):
        """
        Test that VM is saved when removing an IP from a VM interface and the IP is the VM's
        primary IP and no other assignments exist.
        """
        # Test removing primary IPv4 assignment
        with self.subTest("IPv4 primary IP removal"):
            # Create primary IPv4 address
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv4 to VM interface first
            assignment_primary_ipv4 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=primary_ipv4_addr
            )

            # Set it as the VM's primary IP
            self.test_vm.primary_ip4 = primary_ipv4_addr
            self.test_vm.save()

            # Mock the VM save method to verify it's called
            with patch.object(self.test_vm, "save") as mock_save:
                # Remove the primary IP assignment - this SHOULD trigger a VM save
                assignment_primary_ipv4.delete()

                # Assert save was called to nullify primary_ip4
                mock_save.assert_called_once()

        # Test removing primary IPv6 assignment
        with self.subTest("IPv6 primary IP removal"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create primary IPv6 address
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv6 to VM interface first
            assignment_primary_ipv6 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=primary_ipv6_addr
            )

            # Set it as the VM's primary IP
            self.test_vm.primary_ip6 = primary_ipv6_addr
            self.test_vm.save()

            # Mock the VM save method to verify it's called
            with patch.object(self.test_vm, "save") as mock_save:
                # Remove the primary IP assignment - this SHOULD trigger a VM save
                assignment_primary_ipv6.delete()

                # Assert save was called to nullify primary_ip6
                mock_save.assert_called_once()

    def test_ip_address_to_interface_delete_signal_no_save_when_vm_primary_ip_has_multiple_assignments(self):
        """
        Test that VM is not saved when removing an IP from a VM interface and the IP is the VM's
        primary IP but is assigned to other VM interfaces on that VM.
        """
        # Test IPv4 primary IP with multiple assignments
        with self.subTest("IPv4 primary IP with multiple assignments"):
            # Create primary IPv4 address
            primary_ipv4_addr = IPAddress.objects.create(
                address="192.0.2.1/24", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv4 to multiple VM interfaces
            assignment_ipv4_vmint1 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=primary_ipv4_addr
            )
            IPAddressToInterface.objects.create(vm_interface=self.test_vmint2, ip_address=primary_ipv4_addr)

            # Set it as the VM's primary IP
            self.test_vm.primary_ip4 = primary_ipv4_addr
            self.test_vm.save()

            # Mock the VM save method to verify it's not called
            with patch.object(self.test_vm, "save") as mock_save:
                # Remove primary IP from one VM interface - should NOT trigger save since other assignment exists
                assignment_ipv4_vmint1.delete()

                # Assert save was not called since IP is still assigned to test_vmint2
                mock_save.assert_not_called()

        # Test IPv6 primary IP with multiple assignments
        with self.subTest("IPv6 primary IP with multiple assignments"):
            # Create IPv6 prefix first
            Prefix.objects.create(prefix="2001:db8::/64", status=self.status, namespace=self.namespace)

            # Create primary IPv6 address
            primary_ipv6_addr = IPAddress.objects.create(
                address="2001:db8::1/64", status=self.status, namespace=self.namespace
            )

            # Assign primary IPv6 to multiple VM interfaces
            assignment_ipv6_vmint1 = IPAddressToInterface.objects.create(
                vm_interface=self.test_vmint1, ip_address=primary_ipv6_addr
            )
            IPAddressToInterface.objects.create(vm_interface=self.test_vmint2, ip_address=primary_ipv6_addr)

            # Set it as the VM's primary IP
            self.test_vm.primary_ip6 = primary_ipv6_addr
            self.test_vm.save()

            # Mock the VM save method to verify it's not called
            with patch.object(self.test_vm, "save") as mock_save:
                # Remove primary IP from one VM interface - should NOT trigger save since other assignment exists
                assignment_ipv6_vmint1.delete()

                # Assert save was not called since IP is still assigned to test_vmint2
                mock_save.assert_not_called()

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_primary_ip_retained_when_last_assignment_removed_if_not_required(self):
        """A primary IP left unassigned to any interface remains valid, so it isn't cleared."""
        for host, interface in ((self.test_device, self.test_int1), (self.test_vm, self.test_vmint1)):
            with self.subTest(host=host):
                ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
                interface.add_ip_addresses(ip_addr)
                host.primary_ip4 = ip_addr
                host.validated_save()

                interface.remove_ip_addresses(ip_addr)
                host.refresh_from_db()
                self.assertEqual(host.primary_ip4, ip_addr)
                ip_addr.delete()

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_primary_ip_cleared_when_only_assigned_to_another_host(self):
        """A primary IP left assigned only to another device's interface is no longer valid, so it is cleared."""
        other_device = Device.objects.create(
            name="device2",
            role=self.test_device.role,
            device_type=self.test_device.device_type,
            location=self.test_device.location,
            status=self.test_device.status,
        )
        other_interface = Interface.objects.create(
            device=other_device,
            name="int1",
            status=self.test_int1.status,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
        )
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        self.test_int1.add_ip_addresses(ip_addr)
        other_interface.add_ip_addresses(ip_addr)
        self.test_device.primary_ip4 = ip_addr
        self.test_device.validated_save()

        self.test_int1.remove_ip_addresses(ip_addr)
        self.test_device.refresh_from_db()
        self.assertIsNone(self.test_device.primary_ip4)

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_unassigned_primary_ip_cannot_be_assigned_to_another_host_interface(self):
        """An IP address that is a host's primary IP without an interface can only be assigned to that host's interfaces."""
        other_device = Device.objects.create(
            name="device2",
            role=self.test_device.role,
            device_type=self.test_device.device_type,
            location=self.test_device.location,
            status=self.test_device.status,
        )
        other_interface = Interface.objects.create(
            device=other_device,
            name="int1",
            status=self.test_int1.status,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
        )
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        self.test_device.primary_ip4 = ip_addr
        self.test_device.validated_save()

        with self.assertRaisesMessage(ValidationError, f"{ip_addr} is the primary IP of {self.test_device}"):
            # m2m add() doesn't use a savepoint, so give it one to keep the test transaction usable afterward
            with transaction.atomic():
                other_interface.add_ip_addresses(ip_addr)
        self.assertFalse(ip_addr.interface_assignments.exists())

        self.test_int1.add_ip_addresses(ip_addr)
        self.assertTrue(ip_addr.interface_assignments.filter(interface=self.test_int1).exists())

    def test_assignment_foreign_keys_cannot_be_changed(self):
        ip_addr, other_ip_addr = (
            IPAddress.objects.create(address=address, status=self.status, namespace=self.namespace)
            for address in ("192.0.2.1/24", "192.0.2.2/24")
        )
        other_interface = Interface.objects.create(
            device=self.test_device,
            name="other_int",
            status=self.test_int1.status,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
        )
        assignment = IPAddressToInterface.objects.create(ip_address=ip_addr, interface=self.test_int1)

        for field, value in (("ip_address", other_ip_addr), ("interface", other_interface)):
            with self.subTest(field=field):
                assignment.refresh_from_db()
                setattr(assignment, field, value)
                with self.assertRaisesMessage(ValidationError, "Cannot be changed once created"):
                    assignment.validated_save()

        assignment.refresh_from_db()
        assignment.is_default = True
        assignment.validated_save()

    def test_vdc_primary_ip_cleared_when_removed_from_vdc_interface(self):
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        self.test_int1.add_ip_addresses(ip_addr)
        vdc = VirtualDeviceContext.objects.create(
            device=self.test_device,
            name="vdc1",
            status=Status.objects.get_for_model(VirtualDeviceContext).first(),
            primary_ip4=ip_addr,
        )
        vdc.interfaces.add(self.test_int1)

        self.test_int1.remove_ip_addresses(ip_addr)
        vdc.refresh_from_db()
        self.assertIsNone(vdc.primary_ip4)

    def test_vdc_primary_ip_cleared_when_interface_removed_from_vdc(self):
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        self.test_int1.add_ip_addresses(ip_addr)
        vdc = VirtualDeviceContext.objects.create(
            device=self.test_device,
            name="vdc1",
            status=Status.objects.get_for_model(VirtualDeviceContext).first(),
        )
        vdc.interfaces.add(self.test_int1)
        vdc.primary_ip4 = ip_addr
        vdc.validated_save()

        vdc.interfaces.remove(self.test_int1)
        vdc.refresh_from_db()
        self.assertIsNone(vdc.primary_ip4)
        self.assertTrue(ip_addr.interface_assignments.filter(interface=self.test_int1).exists())

    def test_ip_address_removed_from_uninstalled_module_interface(self):
        """Removing an IP address from an interface on a module not installed in any device succeeds."""
        module = Module.objects.create(
            module_type=ModuleType.objects.first(),
            status=Status.objects.get_for_model(Module).first(),
            location=Location.objects.get_for_model(Module).first(),
        )
        module_interface = Interface.objects.create(
            name="eth0_module",
            module=module,
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
            status=self.test_int1.status,
        )
        self.assertIsNone(module_interface.device)
        ip_addr = IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        module_interface.add_ip_addresses(ip_addr)

        module_interface.remove_ip_addresses(ip_addr)
        self.assertFalse(ip_addr.interface_assignments.exists())


class TestVarbinaryIPField(TestCase):
    """Tests for `nautobot.ipam.fields.VarbinaryIPField`."""

    @classmethod
    def setUpTestData(cls):
        # Field is a VarbinaryIPField we'll use to test.
        cls.namespace = Namespace.objects.first()
        cls.status = Status.objects.get(name="Active")
        cls.prefix = Prefix.objects.create(prefix="10.0.0.0/24", status=cls.status, namespace=cls.namespace)
        cls.field = cls.prefix._meta.get_field("network")
        cls.network = cls.prefix.network
        cls.network_packed = bytes(cls.prefix.prefix.network)

    def test_db_type(self):
        """Test `VarbinaryIPField.db_type`."""
        # Mapping of vendor -> db_type
        db_types = {
            "postgresql": "bytea",
            "mysql": "varbinary(16)",
        }

        expected = db_types[connection.vendor]
        self.assertEqual(self.field.db_type(connection), expected)

    def test_value_to_string(self):
        """Test `VarbinaryIPField.value_to_string`."""
        # value_to_string calls _parse_address so no need for negative tests here.
        self.assertEqual(self.field.value_to_string(self.prefix), self.network)

    def test_parse_address_success(self):
        """Test `VarbinaryIPField._parse_address` PASS."""

        # str => netaddr.IPAddress
        obj = self.field._parse_address(self.prefix.network)
        self.assertEqual(obj, netaddr.IPAddress(self.network))

        # bytes => netaddr.IPAddress
        self.assertEqual(self.field._parse_address(bytes(obj)), obj)

        # int => netaddr.IPAddress
        self.assertEqual(self.field._parse_address(int(obj)), obj)

        # IPAddress => netaddr.IPAddress
        self.assertEqual(self.field._parse_address(obj), obj)

        # Special cases involving values that could be IPv4 or IPv6 if naively interpreted
        self.assertEqual(self.field._parse_address(bytes(netaddr.IPAddress("0.0.0.1"))), netaddr.IPAddress("0.0.0.1"))
        self.assertEqual(self.field._parse_address(bytes(netaddr.IPAddress("::1"))), netaddr.IPAddress("::1"))
        self.assertEqual(
            self.field._parse_address(bytes(netaddr.IPAddress("::192.0.2.15"))), netaddr.IPAddress("::192.0.2.15")
        )

    def test_parse_address_failure(self):
        """Test `VarbinaryIPField._parse_address` FAIL."""

        bad_inputs = (
            None,
            -42,
            "10.10.10.10/32",  # Prefixes not allowed here
            "310.10.10.10",  # Bad IP
        )
        for bad in bad_inputs:
            self.assertRaises(ValidationError, self.field._parse_address, bad)

    def test_to_python(self):
        """Test `VarbinaryIPField.to_python`."""

        # to_python calls _parse_address so no need for negative tests here.

        # str => str
        self.assertEqual(self.field.to_python(self.prefix.network), self.network)

        # netaddr.IPAddress => str
        self.assertEqual(self.field.to_python(self.prefix.prefix.ip), self.network)

    @skipIf(
        connection.vendor != "postgresql",
        "postgres is not the database driver",
    )
    def test_get_db_prep_value_postgres(self):
        """Test `VarbinaryIPField.get_db_prep_value`."""

        # PostgreSQL escapes `bytes` in `::bytea` and you must call
        # `getquoted()` to extract the value.
        prepped = self.field.get_db_prep_value(self.network, connection)
        manual = connection.Database.Binary(self.network_packed)
        self.assertEqual(prepped.getquoted(), manual.getquoted())

    @skipIf(
        connection.vendor != "mysql",
        "mysql is not the database driver",
    )
    def test_get_db_prep_value_mysql(self):
        """Test `VarbinaryIPField.get_db_prep_value` for MySQL."""

        # MySQL uses raw `bytes`
        prepped = self.field.get_db_prep_value(self.network, connection)
        manual = bytes(self.network_packed)
        self.assertEqual(prepped, manual)


class TestNamespace(ModelTestCases.BaseModelTestCase):
    model = Namespace


class TestPrefix(ModelTestCases.BaseModelTestCase):
    model = Prefix

    def setUp(self):
        super().setUp()
        # With advent of `Prefix.parent`, Prefixes can't just be bulk deleted without clearing their
        # `parent` first in an `update()` query which doesn't call `save()` or `fire `(pre|post)_save` signals.
        IPAddress.objects.update(parent=None)
        IPAddress.objects.all().delete()
        IPAddressRange.objects.all().delete()
        Prefix.objects.update(parent=None)
        Prefix.objects.all().delete()
        self.namespace = Namespace.objects.first()
        self.statuses = Status.objects.get_for_model(Prefix)
        self.status = self.statuses.first()
        self.status.content_types.add(ContentType.objects.get_for_model(IPAddress))
        self.root = Prefix.objects.create(
            prefix="101.102.0.0/16", status=self.status, namespace=self.namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        self.parent = Prefix.objects.create(
            prefix="101.102.103.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_CONTAINER,
        )
        self.child1 = Prefix.objects.create(prefix="101.102.103.0/26", status=self.status, namespace=self.namespace)
        self.child2 = Prefix.objects.create(prefix="101.102.103.104/32", status=self.status, namespace=self.namespace)

    def test_parent_exists_after_model_clean(self):
        prefix = Prefix(
            prefix="101.102.1.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_CONTAINER,
        )
        prefix.clean()
        self.assertEqual(prefix.parent, self.root)

    def test_reparent_subnets_and_reparent_ips_call(self):
        """Assert reparent_subnets and reparent_ips are only called if there is an update to either of network, namespace or prefix_length"""
        prefix_ip = "101.102.0.0/28"
        with self.subTest("Assert reparent_subnets"):
            with patch.object(Prefix, "reparent_subnets", return_value=None) as mock_reparent_subnets:
                Prefix.objects.create(prefix=prefix_ip, status=self.status, namespace=self.namespace)
                mock_reparent_subnets.assert_called_once()

            with patch.object(Prefix, "reparent_subnets", return_value=None) as mock_reparent_subnets:
                prefix = Prefix.objects.get(prefix=prefix_ip)
                prefix.description = "Sample Description"
                prefix.save()
                mock_reparent_subnets.assert_not_called()
                prefix.delete()

        with self.subTest("Assert reparent_ips"):
            with patch.object(Prefix, "reparent_ips", return_value=None) as reparent_ips:
                Prefix.objects.create(prefix=prefix_ip, status=self.status, namespace=self.namespace)
                reparent_ips.assert_called_once()

            with patch.object(Prefix, "reparent_ips", return_value=None) as reparent_ips:
                prefix = Prefix.objects.get(prefix=prefix_ip)
                prefix.description = "Sample Description"
                prefix.save()
                reparent_ips.assert_not_called()
                prefix.delete()

        with self.subTest("Assert reparent_ip_address_ranges"):
            with patch.object(Prefix, "reparent_ip_address_ranges", return_value=None) as reparent_ranges:
                Prefix.objects.create(prefix=prefix_ip, status=self.status, namespace=self.namespace)
                reparent_ranges.assert_called_once()

            with patch.object(Prefix, "reparent_ip_address_ranges", return_value=None) as reparent_ranges:
                prefix = Prefix.objects.get(prefix=prefix_ip)
                prefix.description = "Sample Description"
                prefix.save()
                reparent_ranges.assert_not_called()
                prefix.delete()

    def test_location_queries(self):
        locations = Location.objects.all()[:4]
        for location in locations:
            location.location_type.content_types.add(ContentType.objects.get_for_model(Prefix))
        for i in range(10):
            pfx = Prefix.objects.create(prefix=f"1.1.1.{4 * i}/30", status=self.status, namespace=self.namespace)
            if i > 4:
                pfx.locations.set(locations)

        with self.subTest("Assert filtering and excluding `location`"):
            self.assertQuerySetEqualAndNotEmpty(
                Prefix.objects.filter(location=locations[0]),
                Prefix.objects.filter(locations__in=[locations[0]]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Prefix.objects.exclude(location=locations[0]),
                Prefix.objects.exclude(locations__in=[locations[0]]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Prefix.objects.filter(location__in=[locations[0]]),
                Prefix.objects.filter(locations__in=[locations[0]]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Prefix.objects.exclude(location__in=[locations[0]]),
                Prefix.objects.exclude(locations__in=[locations[0]]),
            )

        # We use `assertQuerySetEqualAndNotEmpty` for test validation. Including a nullable field could lead
        # to flaky tests where querysets might return None, causing tests to fail. Therefore, we select
        # fields that consistently contain values to ensure reliable filtering.
        query_params = ["name", "location_type", "status"]

        for field_name in query_params:
            with self.subTest(f"Assert location__{field_name} query."):
                value = getattr(locations[0], field_name)
                self.assertQuerySetEqualAndNotEmpty(
                    Prefix.objects.filter(**{f"location__{field_name}": value}),
                    Prefix.objects.filter(**{f"locations__{field_name}": value}),
                )
                self.assertQuerySetEqualAndNotEmpty(
                    Prefix.objects.exclude(**{f"location__{field_name}": value}),
                    Prefix.objects.exclude(**{f"locations__{field_name}": value}),
                )

    def test_prefix_validation(self):
        location_type = LocationType.objects.get(name="Room")
        location = Location.objects.filter(location_type=location_type).first()
        prefix = Prefix(prefix="192.0.2.0/24", location=location, status=self.statuses[0])
        with self.assertRaises(ValidationError) as cm:
            prefix.validated_save()
        self.assertIn(f"Prefixes may not associate to Locations of types {[location_type.name]}", str(cm.exception))

    def test_location_validation(self):
        location_type = LocationType.objects.get(name="Room")
        location = Location.objects.filter(location_type=location_type).first()
        with self.assertRaises(ValidationError) as cm:
            location.prefixes.add(self.root)
        self.assertIn(f"{location} is a Room and may not have Prefixes associated to it.", str(cm.exception))

    def test_create_field_population(self):
        """Test the various ways of creating a Prefix all result in correctly populated fields."""
        with self.subTest("Creation with a prefix and status"):
            prefix = Prefix(prefix="192.0.3.0/24", status=self.status)
            for method in [prefix.clean, prefix.save, prefix.refresh_from_db]:
                method()
                self.assertEqual(prefix.network, "192.0.3.0")
                self.assertEqual(prefix.broadcast, "192.0.3.255")
                self.assertEqual(prefix.prefix_length, 24)
                self.assertEqual(prefix.type, PrefixTypeChoices.TYPE_NETWORK)  # default value
                # parent field is tested exhaustively below
                self.assertEqual(prefix.ip_version, 4)
                self.assertEqual(prefix.namespace, get_default_namespace())  # default value

        with self.subTest("Creation with a network and prefix_length"):
            prefix = Prefix(network="192.0.4.0", prefix_length=24, status=self.status)
            for method in [prefix.clean, prefix.save, prefix.refresh_from_db]:
                method()
                self.assertEqual(prefix.network, "192.0.4.0")
                self.assertEqual(prefix.broadcast, "192.0.4.255")
                self.assertEqual(prefix.prefix_length, 24)
                self.assertEqual(prefix.type, PrefixTypeChoices.TYPE_NETWORK)  # default value
                # parent field is tested exhaustively below
                self.assertEqual(prefix.ip_version, 4)
                self.assertEqual(prefix.namespace, get_default_namespace())  # default value
                self.assertEqual(prefix.prefix, netaddr.IPNetwork("192.0.4.0/24"))

        with self.subTest("Creation with a network, broadcast, and prefix_length"):
            prefix = Prefix(network="192.0.5.0", broadcast="192.0.5.255", prefix_length=24, status=self.status)
            for method in [prefix.clean, prefix.save, prefix.refresh_from_db]:
                method()
                self.assertEqual(prefix.network, "192.0.5.0")
                self.assertEqual(prefix.broadcast, "192.0.5.255")
                self.assertEqual(prefix.prefix_length, 24)
                self.assertEqual(prefix.type, PrefixTypeChoices.TYPE_NETWORK)  # default value
                # parent field is tested exhaustively below
                self.assertEqual(prefix.ip_version, 4)
                self.assertEqual(prefix.namespace, get_default_namespace())  # default value
                self.assertEqual(prefix.prefix, netaddr.IPNetwork("192.0.5.0/24"))

        with self.subTest("With conflicting values - prefix overrules network/broadcast/prefix_length/ip_version"):
            prefix = Prefix(
                prefix="192.0.6.0/24",
                status=self.status,
                network="1.1.1.1",
                broadcast="2.2.2.2",
                prefix_length=27,
                ip_version=6,
            )
            for method in [prefix.clean, prefix.save, prefix.refresh_from_db]:
                method()
                self.assertEqual(prefix.network, "192.0.6.0")
                self.assertEqual(prefix.broadcast, "192.0.6.255")
                self.assertEqual(prefix.prefix_length, 24)
                self.assertEqual(prefix.ip_version, 4)

        with self.subTest("With conflicting values - network/prefix_length overrule broadcast/ip_version"):
            prefix = Prefix(
                status=self.status, network="192.0.7.0", prefix_length=24, broadcast="192.0.7.127", ip_version=6
            )
            for method in [prefix.clean, prefix.save, prefix.refresh_from_db]:
                method()
                self.assertEqual(prefix.network, "192.0.7.0")
                self.assertEqual(prefix.broadcast, "192.0.7.255")
                self.assertEqual(prefix.prefix_length, 24)
                self.assertEqual(prefix.ip_version, 4)

    def test_tree_methods(self):
        """Test the various tree methods work as expected."""

        # supernets()
        self.assertEqual(list(self.root.supernets()), [])
        self.assertEqual(list(self.child1.supernets()), [self.root, self.parent])
        self.assertEqual(list(self.child1.supernets(include_self=True)), [self.root, self.parent, self.child1])
        self.assertEqual(list(self.child1.supernets(direct=True)), [self.parent])

        # subnets()
        self.assertEqual(list(self.root.subnets()), [self.parent, self.child1, self.child2])
        self.assertEqual(list(self.root.subnets(direct=True)), [self.parent])
        self.assertEqual(list(self.root.subnets(include_self=True)), [self.root, self.parent, self.child1, self.child2])

        # is_child_node()
        self.assertFalse(self.root.is_child_node())
        self.assertTrue(self.parent.is_child_node())
        self.assertTrue(self.child1.is_child_node())

        # is_leaf_node()
        self.assertFalse(self.root.is_leaf_node())
        self.assertFalse(self.parent.is_leaf_node())
        self.assertTrue(self.child1.is_leaf_node())

        # is_root_node()
        self.assertTrue(self.root.is_root_node())
        self.assertFalse(self.parent.is_leaf_node())
        self.assertFalse(self.child1.is_root_node())

        # ancestors()
        self.assertEqual(list(self.child1.ancestors()), [self.root, self.parent])
        self.assertEqual(list(self.child1.ancestors(ascending=True)), [self.parent, self.root])
        self.assertEqual(list(self.child1.ancestors(include_self=True)), [self.root, self.parent, self.child1])

        # children.all()
        self.assertEqual(list(self.parent.children.all()), [self.child1, self.child2])

        # descendants()
        self.assertEqual(list(self.root.descendants()), [self.parent, self.child1, self.child2])
        self.assertEqual(
            list(self.root.descendants(include_self=True)), [self.root, self.parent, self.child1, self.child2]
        )

        # root()
        self.assertEqual(self.child1.root(), self.root)
        self.assertIsNone(self.root.root())

        # siblings()
        self.assertEqual(list(self.child1.siblings()), [self.child2])
        self.assertEqual(list(self.child1.siblings(include_self=True)), [self.child1, self.child2])
        parent2 = Prefix.objects.create(prefix="101.102.128.0/24", status=self.status, namespace=self.namespace)
        self.assertEqual(list(self.parent.siblings()), [parent2])
        self.assertEqual(list(self.parent.siblings(include_self=True)), [self.parent, parent2])

    def test_reparenting_on_create_and_delete(self):
        """Test that reparenting algorithm works in its most basic form."""
        # tree hierarchy
        self.assertIsNone(self.root.parent)
        self.assertEqual(self.parent.parent, self.root)
        self.assertEqual(self.child1.parent, self.parent)

        # Delete the parent (/24); child1/child2 now have root (/16) as their parent.
        num_deleted, _ = self.parent.delete()
        self.assertEqual(num_deleted, 1)

        self.assertEqual(list(self.root.children.all()), [self.child1, self.child2])
        self.child1.refresh_from_db()
        self.child2.refresh_from_db()
        self.assertEqual(self.child1.parent, self.root)
        self.assertEqual(self.child2.parent, self.root)
        self.assertEqual(list(self.child1.ancestors()), [self.root])

        # Add /24 back in as a parent and assert that child1/child2 now have it as their parent, and
        # /16 is its parent.
        self.parent = Prefix.objects.create(
            prefix="101.102.103.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_CONTAINER,
        )
        self.child1.refresh_from_db()
        self.child2.refresh_from_db()
        self.assertEqual(self.child1.parent, self.parent)
        self.assertEqual(self.child2.parent, self.parent)
        self.assertEqual(list(self.child1.ancestors()), [self.root, self.parent])

        # Now let's create some duplicates in another Namespace and perform the same tests.

        namespace = Namespace.objects.exclude(id=self.namespace.id).first()
        root = Prefix.objects.create(
            prefix="101.102.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        parent = Prefix.objects.create(
            prefix="101.102.0.0/25", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        child1 = Prefix.objects.create(prefix="101.102.0.0/26", status=self.status, namespace=namespace)
        child2 = Prefix.objects.create(prefix="101.102.0.64/26", status=self.status, namespace=namespace)

        # tree hierarchy
        self.assertIsNone(root.parent)
        self.assertEqual(parent.parent, root)
        self.assertEqual(child1.parent, parent)

        # Delete the parent (/25); child1/child2 now have root (/24) as their parent.
        num_deleted, _ = parent.delete()
        self.assertEqual(num_deleted, 1)

        self.assertEqual(list(root.children.all()), [child1, child2])
        child1.refresh_from_db()
        child2.refresh_from_db()
        self.assertEqual(child1.parent, root)
        self.assertEqual(child2.parent, root)
        self.assertEqual(list(child1.ancestors()), [root])

        # Add /25 back in as a parent and assert that child1/child2 now have it as their parent, and
        # /24 is its parent.
        parent = Prefix.objects.create(
            prefix="101.102.0.0/25", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        child1.refresh_from_db()
        child2.refresh_from_db()
        self.assertEqual(child1.parent, parent)
        self.assertEqual(child2.parent, parent)
        self.assertEqual(list(child1.ancestors()), [root, parent])

    def test_reparenting_on_field_updates(self):
        """Test that reparenting occurs when network, prefix_length, etc. are updated."""
        self.assertIsNone(self.root.parent)
        self.assertEqual(self.parent.parent, self.root)
        self.assertEqual(self.child1.parent, self.parent)
        self.assertEqual(self.child2.parent, self.parent)

        ip1 = IPAddress.objects.create(address="101.102.103.127/32", status=self.status, namespace=self.namespace)
        ip2 = IPAddress.objects.create(address="101.102.103.128/32", status=self.status, namespace=self.namespace)
        self.assertEqual(ip1.parent, self.parent)
        self.assertEqual(ip2.parent, self.parent)

        with self.subTest("Decrease prefix_length, gaining children"):
            self.child1.prefix_length = 25
            self.child1.save()
            self.child1.refresh_from_db()
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.child1)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.child1)

        with self.subTest("Increase prefix_length, losing children"):
            self.child1.prefix_length = 26
            self.child1.save()
            self.child1.refresh_from_db()
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.parent)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.parent)

        with self.subTest("Broaden prefix, becoming parent of former parent"):
            self.parent.prefix = "101.0.0.0/8"
            self.parent.save()
            self.assertIsNone(self.parent.parent)
            # Former root is now a child of parent
            self.root.refresh_from_db()
            self.assertEqual(self.root.parent, self.parent)
            # Former children are now children of former root
            self.child1.refresh_from_db()
            self.assertEqual(self.child1.parent, self.root)
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.root)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.root)
            ip2.refresh_from_db()
            self.assertEqual(ip2.parent, self.root)

        with self.subTest("Narrow prefix, becoming child of former child"):
            self.parent.prefix = "101.102.103.0/24"
            self.parent.save()
            self.assertEqual(self.parent.parent, self.root)
            # Former root is now again root
            self.root.refresh_from_db()
            self.assertIsNone(self.root.parent)
            # Former children are again children of parent
            self.child1.refresh_from_db()
            self.assertEqual(self.child1.parent, self.parent)
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.parent)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.parent)
            ip2.refresh_from_db()
            self.assertEqual(ip2.parent, self.parent)

        with self.subTest("Change former root on multiple dimensions"):
            self.root.network = "101.102.103.0"
            self.root.prefix_length = 25
            self.root.save()
            self.assertEqual(self.root.parent, self.parent)
            self.parent.refresh_from_db()
            self.assertEqual(self.parent.parent, None)
            self.child1.refresh_from_db()
            self.assertEqual(self.child1.parent, self.root)
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.root)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.root)
            ip2.refresh_from_db()
            self.assertEqual(ip2.parent, self.parent)

        with self.subTest("Reclaim root position"):
            self.root.network = "101.0.0.0"
            self.root.prefix_length = 8
            self.root.save()
            self.assertIsNone(self.root.parent)
            self.parent.refresh_from_db()
            self.assertEqual(self.parent.parent, self.root)
            self.child1.refresh_from_db()
            self.assertEqual(self.child1.parent, self.parent)
            self.child2.refresh_from_db()
            self.assertEqual(self.child2.parent, self.parent)
            ip1.refresh_from_db()
            self.assertEqual(ip1.parent, self.parent)
            ip2.refresh_from_db()
            self.assertEqual(ip2.parent, self.parent)

    def test_clean_fails_if_would_orphan_ips(self):
        """Test that clean() fails if reparenting would orphan IPs."""
        self.ip = IPAddress.objects.create(address="101.102.1.1/32", status=self.status, namespace=self.namespace)
        self.assertEqual(self.ip.parent, self.root)
        with self.assertRaises(ValidationError) as cm:
            self.root.prefix = "102.103.0.0/16"
            self.root.clean()
        self.assertIn(
            f"1 existing IP addresses (including {self.ip.host}) would no longer have a valid parent", str(cm.exception)
        )
        self.root.refresh_from_db()
        self.ip2 = IPAddress.objects.create(address="101.102.1.2/32", status=self.status, namespace=self.namespace)
        self.assertEqual(self.ip2.parent, self.root)
        with self.assertRaises(ValidationError) as cm:
            self.root.prefix = "102.103.0.0/16"
            self.root.clean()
        self.assertIn(
            f"2 existing IP addresses (including {self.ip.host}) would no longer have a valid parent",
            str(cm.exception),
        )

    def test_clean_fails_if_namespace_changed_and_vrfs_involved(self):
        vrf = VRF.objects.create(name="VRF Red", namespace=self.namespace)
        vrf.add_prefix(self.root)

        new_namespace = Namespace.objects.exclude(id=self.namespace.id).first()

        self.root.namespace = new_namespace
        with self.assertRaises(ValidationError) as cm:
            self.root.clean()
        self.assertIn("Cannot move to a different Namespace while associated to VRFs", str(cm.exception))

        vrf.remove_prefix(self.root)
        self.root.clean()

        vrf.add_prefix(self.parent)
        with self.assertRaises(ValidationError) as cm:
            self.root.clean()
        self.assertIn(
            "Cannot move to a different Namespace with descendant Prefixes associated to VRFs", str(cm.exception)
        )

    def test_namespace_change_success_updates_descendants_and_claims_new_children(self):
        new_namespace = Namespace.objects.exclude(id=self.namespace.id).first()
        new_catchall = Prefix.objects.create(prefix="0.0.0.0/0", status=self.status, namespace=new_namespace)
        new_parent = Prefix.objects.create(prefix="101.102.200.0/24", status=self.status, namespace=new_namespace)
        new_child = Prefix.objects.create(prefix="101.102.103.64/26", status=self.status, namespace=new_namespace)
        new_grandchild = Prefix.objects.create(prefix="101.102.103.0/27", status=self.status, namespace=new_namespace)
        new_ip = IPAddress.objects.create(address="101.102.150.200/32", status=self.status, namespace=new_namespace)

        # Before:
        # self.namespace
        #   self.root        101.102.0.0/16
        #     self.parent    101.102.103.0/24
        #       self.child1  101.102.103.0/26
        #       self.child2  101.102.103.104/32
        # new_namespace
        #   new_catchall      0.0.0.0/0
        #     new_grandchild  101.102.103.0/27
        #     new_child       101.102.103.64/26
        #     new_ip          101.102.150.200/32
        #     new_parent      101.102.200.0/24
        #
        # After:
        # new_namespace
        #   new_catchall            0.0.0.0/0
        #     self.root             101.102.0.0/16
        #       self.parent         101.102.103.0/24
        #         self.child1       101.102.103.0/26
        #           new_grandchild  101.102.103.0/27
        #         new_child         101.102.103.64/26
        #           self.child2     101.102.103.104/32
        #       new_ip              101.102.150.200/32
        #       new_parent          101.102.200.0/24

        self.root.namespace = new_namespace
        self.root.save()
        self.assertEqual(self.root.namespace, new_namespace)
        self.assertEqual(self.root.parent, new_catchall)  # automatically updated
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.namespace, new_namespace)  # automatically updated
        self.assertEqual(self.parent.parent, self.root)  # unchanged
        self.child1.refresh_from_db()
        self.assertEqual(self.child1.namespace, new_namespace)  # automatically updated
        self.assertEqual(self.child1.parent, self.parent)  # unchanged
        self.child2.refresh_from_db()
        self.assertEqual(self.child2.namespace, new_namespace)  # automatically updated
        self.assertEqual(self.child2.parent, new_child)  # automatically updated
        new_parent.refresh_from_db()
        self.assertEqual(new_parent.namespace, new_namespace)  # unchanged
        self.assertEqual(new_parent.parent, self.root)  # automatically updated
        new_child.refresh_from_db()
        self.assertEqual(new_child.namespace, new_namespace)  # unchanged
        self.assertEqual(new_child.parent, self.parent)  # automatically updated
        new_grandchild.refresh_from_db()
        self.assertEqual(new_grandchild.namespace, new_namespace)  # unchanged
        self.assertEqual(new_grandchild.parent, self.child1)  # automatically updated
        new_ip.refresh_from_db()
        self.assertEqual(new_ip.parent, self.root)

    def test_namespace_change_results_in_merge_collisions(self):
        new_namespace = Namespace.objects.exclude(id=self.namespace.id).first()
        new_root = Prefix.objects.create(prefix="101.102.0.0/16", status=self.status, namespace=new_namespace)

        self.root.namespace = new_namespace
        with self.assertRaises(IntegrityError):
            self.root.save()
        self.root.refresh_from_db()
        self.assertEqual(self.root.namespace, self.namespace)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.namespace, self.namespace)
        self.child1.refresh_from_db()
        self.assertEqual(self.child1.namespace, self.namespace)
        self.child2.refresh_from_db()
        self.assertEqual(self.child2.namespace, self.namespace)

        new_root.delete()
        new_parent = Prefix.objects.create(prefix="101.102.103.0/24", status=self.status, namespace=new_namespace)

        self.root.namespace = new_namespace
        with self.assertRaises(IntegrityError):
            self.root.save()
        self.root.refresh_from_db()
        self.assertEqual(self.root.namespace, self.namespace)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.namespace, self.namespace)
        self.child1.refresh_from_db()
        self.assertEqual(self.child1.namespace, self.namespace)
        self.child2.refresh_from_db()
        self.assertEqual(self.child2.namespace, self.namespace)

        new_parent.delete()

        existing_ip = IPAddress.objects.create(address="101.102.103.1/32", status=self.status, namespace=self.namespace)
        new_prefix = Prefix.objects.create(prefix="0.0.0.0/0", status=self.status, namespace=new_namespace)
        new_ip = IPAddress.objects.create(address="101.102.103.1/32", status=self.status, namespace=new_namespace)
        self.assertEqual(new_ip.parent, new_prefix)

        self.root.namespace = new_namespace
        with self.assertRaises(IntegrityError):
            self.root.save()
        self.root.refresh_from_db()
        self.assertIsNone(self.root.parent)
        self.assertEqual(self.root.namespace, self.namespace)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.namespace, self.namespace)
        self.child1.refresh_from_db()
        self.assertEqual(self.child1.namespace, self.namespace)
        self.child2.refresh_from_db()
        self.assertEqual(self.child2.namespace, self.namespace)
        existing_ip.refresh_from_db()
        self.assertEqual(existing_ip.parent, self.child1)
        new_ip.refresh_from_db()
        self.assertEqual(new_ip.parent, new_prefix)

    def test_descendants(self):
        prefixes = (
            Prefix.objects.create(
                prefix="10.0.0.0/16",
                type=PrefixTypeChoices.TYPE_CONTAINER,
                status=self.status,
                namespace=self.namespace,
            ),
            Prefix.objects.create(prefix="10.0.0.0/24", status=self.status, namespace=self.namespace),
            Prefix.objects.create(prefix="10.0.1.0/24", status=self.status, namespace=self.namespace),
            Prefix.objects.create(prefix="10.0.2.0/24", status=self.status, namespace=self.namespace),
            Prefix.objects.create(prefix="10.0.3.0/24", status=self.status, namespace=self.namespace),
        )
        prefix_pks = {p.pk for p in prefixes[1:]}
        child_prefix_pks = {p.pk for p in prefixes[0].descendants()}

        # Global container should return all children
        self.assertSetEqual(child_prefix_pks, prefix_pks)

    def test_child_ip_addresses(self):
        parent_prefix = Prefix.objects.create(prefix="10.0.0.0/16", status=self.status, namespace=self.namespace)
        ips = (
            IPAddress.objects.create(address="10.0.0.1/24", status=self.status, namespace=self.namespace),
            IPAddress.objects.create(address="10.0.1.1/24", status=self.status, namespace=self.namespace),
            IPAddress.objects.create(address="10.0.2.1/24", status=self.status, namespace=self.namespace),
            IPAddress.objects.create(address="10.0.3.1/24", status=self.status, namespace=self.namespace),
        )
        self.assertQuerySetEqualAndNotEmpty(parent_prefix.ip_addresses.all(), parent_prefix.get_child_ips())
        self.assertQuerySetEqualAndNotEmpty(parent_prefix.ip_addresses.all(), parent_prefix.get_all_ips())
        child_ip_pks = {p.pk for p in parent_prefix.ip_addresses.all()}
        # Global container should return all children
        self.assertSetEqual(child_ip_pks, {ips[0].pk, ips[1].pk, ips[2].pk, ips[3].pk})

        # Make sure /31 is handled correctly
        parent_prefix_31 = Prefix.objects.create(prefix="20.0.4.0/31", status=self.status, namespace=self.namespace)
        ips_31 = (
            IPAddress.objects.create(address="20.0.4.0/31", status=self.status, namespace=self.namespace),
            IPAddress.objects.create(address="20.0.4.1/31", status=self.status, namespace=self.namespace),
        )
        self.assertQuerySetEqualAndNotEmpty(parent_prefix_31.ip_addresses.all(), parent_prefix_31.get_child_ips())
        self.assertQuerySetEqualAndNotEmpty(parent_prefix_31.ip_addresses.all(), parent_prefix_31.get_all_ips())
        child_ip_pks = {p.pk for p in parent_prefix_31.ip_addresses.all()}
        self.assertSetEqual(child_ip_pks, {ips_31[0].pk, ips_31[1].pk})

    def test_get_available_prefixes(self):
        prefixes = [
            Prefix(
                prefix="10.0.0.0/16",
                status=self.status,
                namespace=self.namespace,
                type=PrefixTypeChoices.TYPE_CONTAINER,
            ),  # Parent prefix
            Prefix(prefix="10.0.0.0/20", status=self.status, namespace=self.namespace),
            Prefix(prefix="10.0.32.0/20", status=self.status, namespace=self.namespace),
            Prefix(prefix="10.0.128.0/18", status=self.status, namespace=self.namespace),
        ]
        [p.save() for p in prefixes]  # pylint: disable=expression-not-assigned
        missing_prefixes = netaddr.IPSet(
            [
                "10.0.16.0/20",
                "10.0.48.0/20",
                "10.0.64.0/18",
                "10.0.192.0/18",
            ]
        )
        available_prefixes = prefixes[0].get_available_prefixes()

        self.assertEqual(available_prefixes, missing_prefixes)

    def test_get_available_ips(self):
        parent_prefix = Prefix.objects.create(prefix="10.0.0.0/28", status=self.status, namespace=self.namespace)
        ip_list = [
            IPAddress(address="10.0.0.1/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.3/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.5/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.7/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.9/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.11/26", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.13/26", status=self.status, namespace=self.namespace),
        ]
        [i.save() for i in ip_list]  # pylint: disable=expression-not-assigned
        missing_ips = netaddr.IPSet(
            [
                "10.0.0.2/32",
                "10.0.0.4/32",
                "10.0.0.6/32",
                "10.0.0.8/32",
                "10.0.0.10/32",
                "10.0.0.12/32",
                "10.0.0.14/32",
            ]
        )
        available_ips = parent_prefix.get_available_ips()
        self.assertEqual(available_ips, missing_ips)

    def test_get_first_available_prefix(self):
        prefixes = [
            Prefix(
                prefix="10.0.0.0/16",
                status=self.status,
                namespace=self.namespace,
                type=PrefixTypeChoices.TYPE_CONTAINER,
            ),  # Parent prefix
            Prefix(prefix="10.0.0.0/24", status=self.status, namespace=self.namespace),
            Prefix(prefix="10.0.1.0/24", status=self.status, namespace=self.namespace),
            Prefix(prefix="10.0.2.0/24", status=self.status, namespace=self.namespace),
        ]
        [p.save() for p in prefixes]  # pylint: disable=expression-not-assigned
        self.assertEqual(prefixes[0].get_first_available_prefix(), netaddr.IPNetwork("10.0.3.0/24"))

        Prefix.objects.create(prefix="10.0.3.0/24", status=self.status, namespace=self.namespace)
        self.assertEqual(prefixes[0].get_first_available_prefix(), netaddr.IPNetwork("10.0.4.0/22"))

    def test_get_first_available_ip(self):
        parent_prefix = Prefix.objects.create(prefix="10.0.0.0/24", status=self.status, namespace=self.namespace)
        ip_list = [
            IPAddress(address="10.0.0.1/24", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.2/24", status=self.status, namespace=self.namespace),
            IPAddress(address="10.0.0.3/24", status=self.status, namespace=self.namespace),
        ]
        [i.save() for i in ip_list]  # pylint: disable=expression-not-assigned
        self.assertEqual(parent_prefix.get_first_available_ip(), "10.0.0.4/24")

        IPAddress.objects.create(address="10.0.0.4/24", status=self.status, namespace=self.namespace)
        self.assertEqual(parent_prefix.get_first_available_ip(), "10.0.0.5/24")

    def test_get_first_available_ip_calculate_child_ips(self):
        parent_prefix = Prefix.objects.create(prefix="10.0.3.0/29", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="10.0.3.0/30", status=self.status, namespace=self.namespace)
        IPAddress(address="10.0.3.1/30", status=self.status, namespace=self.namespace).save()

        self.assertEqual(parent_prefix.get_first_available_ip(), "10.0.3.2/29")

    def test_get_all_ips_issue_3319(self):
        # https://github.com/nautobot/nautobot/issues/3319
        # Confirm that IPv4 addresses aren't caught up in the IPv6 ::/96 subnet by accident, and vice versa.
        prefix_v6 = Prefix.objects.create(
            prefix="::/0", type=PrefixTypeChoices.TYPE_CONTAINER, status=self.status, namespace=self.namespace
        )
        prefix_v4 = Prefix.objects.create(
            prefix="0.0.0.0/0", type=PrefixTypeChoices.TYPE_CONTAINER, status=self.status, namespace=self.namespace
        )
        IPAddress.objects.create(address="::0102:0304/128", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="1.2.3.4/32", status=self.status, namespace=self.namespace)
        self.assertQuerySetEqualAndNotEmpty(
            prefix_v6.get_all_ips(), IPAddress.objects.filter(ip_version=6, parent__namespace=self.namespace)
        )
        self.assertQuerySetEqualAndNotEmpty(
            prefix_v4.get_all_ips(), IPAddress.objects.filter(ip_version=4, parent__namespace=self.namespace)
        )

    def test_get_utilization(self):
        # Container Prefix
        prefix = Prefix.objects.create(
            prefix="10.0.0.0/24", type=PrefixTypeChoices.TYPE_CONTAINER, status=self.status, namespace=self.namespace
        )
        slash26 = Prefix.objects.create(prefix="10.0.0.0/26", status=self.status, namespace=self.namespace)
        slash25 = Prefix.objects.create(prefix="10.0.0.128/25", status=self.status, namespace=self.namespace)
        self.assertEqual(prefix.get_utilization(), (192, 256))

        # Create 32 IPAddresses within the /26 Prefix
        for i in range(1, 33):
            IPAddress.objects.create(address=f"10.0.0.{i}/32", status=self.status, namespace=self.namespace)

        # Assert differing behavior of get_all_ips() versus get_child_ips() for the /24 and /26 prefixes
        self.assertQuerySetEqual(prefix.get_child_ips(), IPAddress.objects.none())
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )

        # The parent prefix utilization does not change because the ip addresses are parented to the child /26 prefix.
        self.assertEqual(prefix.get_utilization(), (192, 256))

        # The /26 will have 32 IPs
        self.assertEqual(slash26.get_utilization(), (32, 62))

        # Create IPAddress objects for network and broadcast addresses
        IPAddress.objects.create(address="10.0.0.0/32", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="10.0.0.63/32", status=self.status, namespace=self.namespace)

        self.assertQuerySetEqual(prefix.get_child_ips(), IPAddress.objects.none())
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )

        # The /26 denominator will change to 64
        self.assertEqual(slash26.get_utilization(), (34, 64))

        # Add a pool, entire pool will count toward numerator in utilization
        pool = Prefix.objects.create(
            prefix="10.0.0.128/30", type=PrefixTypeChoices.TYPE_POOL, status=self.status, namespace=self.namespace
        )
        self.assertEqual(slash25.get_utilization(), (4, 128))
        pool.delete()

        # When the pool does not overlap with broadcast or network address, the denominator decrements by 2
        Prefix.objects.create(
            prefix="10.0.0.132/30", type=PrefixTypeChoices.TYPE_POOL, status=self.status, namespace=self.namespace
        )
        self.assertEqual(slash25.get_utilization(), (4, 126))

        # Further distinguishing between get_child_ips() and get_all_ips():
        IPAddress.objects.create(address="10.0.0.64/32", status=self.status, namespace=self.namespace)
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.64/26")
        )
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )

        slash27 = Prefix.objects.create(prefix="10.0.0.0/27", status=self.status, namespace=self.namespace)
        self.assertEqual(slash27.get_utilization(), (32, 32))
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.64/26")
        )
        self.assertQuerySetEqualAndNotEmpty(
            prefix.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/24")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.32/27")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash26.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/26")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash27.get_child_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/27")
        )
        self.assertQuerySetEqualAndNotEmpty(
            slash27.get_all_ips(), IPAddress.objects.filter(host__net_host_contained="10.0.0.0/27")
        )

        # IPv4 Non-container Prefix /31, network and broadcast addresses count toward utilization
        slash31 = Prefix.objects.create(prefix="10.0.1.0/31", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="10.0.1.0/32", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="10.0.1.1/32", status=self.status, namespace=self.namespace)
        self.assertEqual(slash31.get_utilization(), (2, 2))

        # IPv6 Non-container Prefix, first and last addresses count toward utilization
        slash124_1 = Prefix.objects.create(prefix="aaab::/124", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="aaab::1/128", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="aaab::2/128", status=self.status, namespace=self.namespace)
        self.assertEqual(slash124_1.get_utilization(), (2, 16))

        slash124_2 = Prefix.objects.create(prefix="aaaa::/124", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="aaaa::0/128", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="aaaa::f/128", status=self.status, namespace=self.namespace)
        self.assertEqual(slash124_2.get_utilization(), (2, 16))

        # single address prefixes
        slash128 = Prefix.objects.create(prefix="cccc::1/128", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="cccc::1/128", status=self.status, namespace=self.namespace)
        self.assertEqual(slash128.get_utilization(), (1, 1))
        slash32 = Prefix.objects.create(prefix="1.1.1.1/32", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="1.1.1.1/32", status=self.status, namespace=self.namespace)
        self.assertEqual(slash32.get_utilization(), (1, 1))

        # Large Prefix
        large_prefix = Prefix.objects.create(
            prefix="22.0.0.0/8", type=PrefixTypeChoices.TYPE_CONTAINER, status=self.status, namespace=self.namespace
        )

        # 25% utilization
        Prefix.objects.create(prefix="22.0.0.0/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="22.16.0.0/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="22.32.0.0/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="22.48.0.0/12", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix.get_utilization(), (4194304, 16777216))

        # 50% utilization
        Prefix.objects.create(prefix="22.64.0.0/10", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix.get_utilization(), (8388608, 16777216))

        # 100% utilization
        Prefix.objects.create(prefix="22.128.0.0/9", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix.get_utilization(), (16777216, 16777216))

        # IPv6 Large Prefix
        large_prefix_v6 = Prefix.objects.create(
            prefix="ab00::/8", type=PrefixTypeChoices.TYPE_CONTAINER, status=self.status, namespace=self.namespace
        )

        # 25% utilization
        Prefix.objects.create(prefix="ab00::/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="ab10::/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="ab20::/12", status=self.status, namespace=self.namespace)
        Prefix.objects.create(prefix="ab30::/12", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix_v6.get_utilization(), (2**118, 2**120))

        # 50% utilization
        Prefix.objects.create(prefix="ab40::/10", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix_v6.get_utilization(), (2**119, 2**120))

        # 100% utilization
        Prefix.objects.create(prefix="ab80::/9", status=self.status, namespace=self.namespace)
        self.assertEqual(large_prefix_v6.get_utilization(), (2**120, 2**120))

        # https://github.com/nautobot/nautobot/issues/3319
        v4_10dot_address_space_in_v6 = Prefix.objects.create(
            prefix="0a00::/8", type=PrefixTypeChoices.TYPE_NETWORK, status=self.status, namespace=self.namespace
        )
        self.assertSequenceEqual(v4_10dot_address_space_in_v6.get_utilization(), (0, 2**120))

    def test_get_utilization_count_as_utilized_range(self):
        namespace = Namespace.objects.create(name="get_utilization_test")
        prefix = Prefix.objects.create(
            prefix="10.88.0.0/28",
            namespace=namespace,
            status=self.status,
        )
        with self.subTest("counts_as_full"):
            """A range with count_as_utilized=True adds its entire span to the numerator."""
            ip_range = IPAddressRange.objects.create(
                start_address="10.88.0.1",
                end_address="10.88.0.5",  # 5 addresses
                namespace=namespace,
                status=self.status,
                count_as_utilized=True,
            )
            utilization = prefix.get_utilization()
            # 5 addresses from the count_as_utilized range out of 14 usable host addresses
            self.assertEqual(utilization.numerator, 5)
            self.assertEqual(utilization.denominator, 14)
            ip_range.delete()

        with self.subTest("counts_as_full"):
            """A range without count_as_utilized does not inflate the numerator."""
            ip_range = IPAddressRange.objects.create(
                start_address="10.88.0.1",
                end_address="10.88.0.5",
                namespace=namespace,
                status=self.status,
                count_as_utilized=False,
            )
            utilization = prefix.get_utilization()
            self.assertEqual(utilization.numerator, 0)
            ip_range.delete()

    #
    # Uniqueness enforcement tests
    #

    def test_duplicate_global_unique(self):
        """Test that duplicate Prefixes in the same Namespace raises an error."""
        Prefix.objects.create(prefix="192.0.2.0/24", status=self.status, namespace=self.namespace)
        duplicate_prefix = Prefix(prefix="192.0.2.0/24", status=self.status, namespace=self.namespace)
        self.assertRaises(ValidationError, duplicate_prefix.full_clean)

    def test_parenting_constraints_on_save(self):
        """Test that Prefix parenting correctly raises validation errors when saving a prefix would create an invalid parent/child relationship."""

        namespace = Namespace.objects.create(name="test_parenting_constraints")
        Prefix.objects.create(
            prefix="10.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        Prefix.objects.create(
            prefix="11.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        Prefix.objects.create(
            prefix="12.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_POOL
        )

        with self.subTest("Test that valid parents can be created"):
            Prefix.objects.create(
                prefix="12.0.0.0/16", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
            )
            Prefix.objects.create(
                prefix="12.0.0.0/8", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
            )
            Prefix.objects.create(
                prefix="12.0.0.0/7", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
            )

        with self.subTest("Test that valid children can be created"):
            Prefix.objects.create(
                prefix="10.0.0.0/25", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
            )
            Prefix.objects.create(
                prefix="10.0.0.0/26", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
            )

        with self.subTest(
            "Test that modifying a prefix's type is allowed if it does not create an invalid relationship"
        ):
            child = Prefix.objects.create(
                prefix="10.0.0.0/28", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
            )
            child.type = PrefixTypeChoices.TYPE_CONTAINER
            child.validated_save()

    def test_parenting_constraints_on_delete(self):
        """Test that Prefix parenting correctly raises validation errors when deleting a prefix would create an invalid parent/child relationship."""

        namespace = Namespace.objects.create(name="test_parenting_constraints")
        root = Prefix.objects.create(
            prefix="10.0.0.0/8", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        container = Prefix.objects.create(
            prefix="10.0.0.0/16", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        network = Prefix.objects.create(
            prefix="10.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        pool = Prefix.objects.create(
            prefix="10.0.0.0/26", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_POOL
        )

        with self.subTest("Test that deleting a parent prefix properly reparents the child prefixes"):
            container.delete()
            root.refresh_from_db()
            network.refresh_from_db()
            pool.refresh_from_db()
            self.assertIsNone(root.parent)
            self.assertEqual(network.parent, root)
            self.assertEqual(pool.parent, network)

        ip = IPAddress.objects.create(address="10.0.0.1/32", status=self.status, namespace=namespace)

        with self.subTest("Test that deleting a pool prefix containing IPs succeeds"):
            self.assertEqual(ip.parent, pool)
            pool.delete()
            ip.refresh_from_db()
            self.assertEqual(ip.parent, network)

        with self.subTest("Test that deleting the root prefix succeeds"):
            root.delete()
            network.refresh_from_db()
            self.assertIsNone(network.parent)

        with self.assertRaises(
            ProtectedError,
            msg="Test that deleting a network prefix that would orphan an IP raises a ProtectedError",
        ):
            network.delete()

        with self.subTest("Test that deleting all child IPs of a network prefix allows the prefix to be deleted"):
            ip.delete()
            network.delete()

    def test_narrowing_prefix_that_would_orphan_range_is_rejected(self):
        prefix = Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.200",
            status=self.status,
            namespace=self.namespace,
        )
        prefix.prefix = "10.0.0.0/26"  # range .50-.200 no longer fits (/26 ends at .63)
        with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
            prefix.validated_save()

    def test_narrowing_prefix_that_would_partially_orphan_range_is_rejected(self):
        """Range partially overlaps the narrowed prefix (start inside, end outside).
        Reparenting to the former parent would be wrong, so the edit must be rejected."""
        Prefix.objects.create(
            prefix="10.0.0.0/8",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_CONTAINER,
        )
        mid = Prefix.objects.create(
            prefix="10.1.0.0/16",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.1.1.0",
            end_address="10.1.10.0",  # fits in /16, not in /24
            status=self.status,
            namespace=self.namespace,
        )
        # Narrow /16 to /24 — range start (10.1.1.0) is inside /24 but end (10.1.10.0) is outside.
        mid.prefix = "10.1.1.0/24"
        with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
            mid.validated_save()

    def test_narrowing_prefix_that_would_orphan_range_is_rejected_on_bare_save(self):
        prefix = Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.200",
            status=self.status,
            namespace=self.namespace,
        )
        prefix.prefix = "10.0.0.0/26"
        with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
            prefix.save()

    def test_deleting_parentless_prefix_with_ranges_is_protected(self):
        """A top-level Prefix (parent=None) containing IP Address Ranges cannot be deleted."""
        # self.root is 101.102.0.0/16, parent=None (top-level container)
        IPAddressRange.objects.create(
            start_address="101.102.50.10",
            end_address="101.102.50.20",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaises(ProtectedError):
            self.root.delete()

    def test_range_reparented_to_closer_child_prefix(self):
        """When a narrower Prefix that fully contains a range is created, the range reparents to it."""
        wide = Prefix.objects.create(
            prefix="60.0.0.0/16",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        ip_range = IPAddressRange.objects.create(
            start_address="60.0.1.10",
            end_address="60.0.1.20",
            status=self.status,
            namespace=self.namespace,
        )
        self.assertEqual(ip_range.parent, wide)
        narrow = Prefix.objects.create(
            prefix="60.0.1.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        ip_range.refresh_from_db()
        self.assertEqual(ip_range.parent, narrow)

    def test_widening_prefix_reparents_range_down_to_swallowed_prefix(self):
        """Widening a Prefix so that it swallows a previously-wider Prefix must push a range
        that is attached directly to this Prefix down into the newly-claimed child, which is
        now the closest parent fully containing the range.

        Exercises the `if closest != self:` branch in reparent_ip_address_ranges().
        """
        # A /24 as a top-level prefix...
        swallowed = Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        # ...with a narrower /26 nested inside it.
        inner = Prefix.objects.create(
            prefix="10.0.0.0/26",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        self.assertEqual(inner.parent, swallowed)

        # The range fits inside the /26, so its closest parent is the /26.
        ip_range = IPAddressRange.objects.create(
            start_address="10.0.0.10",
            end_address="10.0.0.20",
            status=self.status,
            namespace=self.namespace,
        )
        self.assertEqual(ip_range.parent, inner)

        # Widen the /26 to a /23. The /23 now contains the /24, so the /24 becomes a child of
        # `inner`, and that /24 is now the closest parent of the range.
        inner.prefix = "10.0.0.0/23"
        inner.validated_save()

        swallowed.refresh_from_db()
        self.assertEqual(swallowed.parent, inner)  # the tree has flipped

        ip_range.refresh_from_db()
        self.assertEqual(ip_range.parent, swallowed)  # range pushed down to the closest child

    def test_range_straddling_two_children_stays_at_parent(self):
        """When a range's endpoints fall into two different children, closest_start != closest_end,
        so closest = self and the range is NOT reparented downward — it stays on the parent.

        Exercises the `else` (closest = self) path in reparent_ip_address_ranges().
        """
        parent = Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        # Create the range before any children exist; the child-overlap validator would reject it otherwise.
        ip_range = IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.70",
            status=self.status,
            namespace=self.namespace,
        )
        self.assertEqual(ip_range.parent, parent)

        # Two /26s — the range .50-.70 straddles both (.50 in the first, .70 in the second).
        Prefix.objects.create(
            prefix="10.0.0.0/26",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        Prefix.objects.create(
            prefix="10.0.0.64/26",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        ip_range.refresh_from_db()
        self.assertEqual(ip_range.parent, parent)  # no single child contains the whole range

        # Changing the parent's network (/24 -> /23) triggers the _networking_values_changed branch.
        parent.prefix = "10.0.0.0/23"
        parent.validated_save()

        ip_range.refresh_from_db()
        self.assertEqual(ip_range.parent, parent)  # still on the parent

    def test_get_available_ips_excludes_exclusive_range(self):
        """Addresses within an exclusive IP Address Range are removed from available IPs."""
        prefix = Prefix.objects.create(
            prefix="70.0.0.0/28",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="70.0.0.4",
            end_address="70.0.0.8",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=True,
        )
        available = prefix.get_available_ips()
        for addr in ("70.0.0.4", "70.0.0.5", "70.0.0.6", "70.0.0.7", "70.0.0.8"):
            self.assertNotIn(netaddr.IPAddress(addr), available)
        # an address outside the exclusive range is still available
        self.assertIn(netaddr.IPAddress("70.0.0.10"), available)

    def test_clean_rejects_all_network_edits_that_would_orphan_a_range(self):
        """The orphaned-range guard in clean() must fire for every kind of networking change that
        pushes a contained range outside the new span."""
        parent = Prefix.objects.create(
            prefix="40.0.0.0/16",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="40.0.50.0",
            end_address="40.0.60.0",
            status=self.status,
            namespace=self.namespace,
        )

        with self.subTest("Narrowing prefix_length pushes the range out"):
            parent.refresh_from_db()
            parent.prefix = "40.0.0.0/24"
            with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
                parent.validated_save()

        with self.subTest("Changing network pushes the range out"):
            parent.refresh_from_db()
            parent.prefix = "41.0.0.0/16"
            with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
                parent.validated_save()

        with self.subTest("Partial overlap (start inside, end outside) is also rejected"):
            parent.refresh_from_db()
            parent.prefix = "40.0.50.0/24"
            with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
                parent.validated_save()

    def test_clean_blocks_orphaning_edit_before_reparent_runs(self):
        """A network edit that would orphan a contained range is rejected by clean() before
        reparent_ip_address_ranges() ever runs"""
        # top-level prefix (parent=None) with a contained range
        top = Prefix.objects.create(
            prefix="50.0.0.0/16",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        self.assertIsNone(top.parent)
        IPAddressRange.objects.create(
            start_address="50.0.50.0",
            end_address="50.0.60.0",
            status=self.status,
            namespace=self.namespace,
        )

        with patch.object(Prefix, "reparent_ip_address_ranges", return_value=None) as mock_reparent:
            top.refresh_from_db()
            top.prefix = "50.0.0.0/24"
            with self.assertRaisesRegex(ValidationError, "would no longer be fully contained"):
                top.validated_save()
            # clean() raised, so save() and therefore reparent never ran.
            mock_reparent.assert_not_called()


class TestIPAddress(ModelTestCases.BaseModelTestCase):
    model = IPAddress

    def setUp(self):
        super().setUp()
        self.namespace = Namespace.objects.first()
        self.status = Status.objects.get(name="Active")
        self.prefix = Prefix.objects.create(prefix="192.0.2.0/24", status=self.status, namespace=self.namespace)

    def test_get_or_create(self):
        """Assert `get_or_create` method to permit specifying a namespace as an alternative to a parent prefix."""
        default_namespace = get_default_namespace()
        namespace = Namespace.objects.create(name="Test Namespace")

        ipaddr_status = Status.objects.get_for_model(IPAddress).first()
        prefix_status = Status.objects.get_for_model(Prefix).first()

        parent = Prefix.objects.create(prefix="10.1.1.0/24", namespace=namespace, status=prefix_status)
        default_namespace_parent = Prefix.objects.create(
            prefix="10.0.0.0/24", namespace=default_namespace, status=prefix_status
        )

        ipaddress = IPAddress.objects.create(address="10.1.1.1/24", namespace=namespace, status=ipaddr_status)
        default_namespace_ipaddress = IPAddress.objects.create(
            address="10.0.0.1/24", namespace=default_namespace, status=ipaddr_status
        )
        mask_length = 24

        with self.subTest("Assert retrieve"):
            ip_obj, created = IPAddress.objects.get_or_create(
                host=ipaddress.host,
                mask_length=mask_length,
                namespace=namespace,
                status=ipaddr_status,
            )
            self.assertEqual(ip_obj, ipaddress)
            self.assertFalse(created)

            ip_obj, created = IPAddress.objects.get_or_create(host=ipaddress.host, status=ipaddr_status)
            self.assertEqual(ip_obj.status, ipaddr_status)
            self.assertFalse(created)

        with self.subTest(
            "Assert get_or_create utilizes default namespace when retrieving parent if no namespace is provided"
        ):
            ip_obj, created = IPAddress.objects.get_or_create(
                host=default_namespace_ipaddress.host,
                mask_length=default_namespace_ipaddress.mask_length,
                status=ipaddr_status,
            )
            self.assertEqual(ip_obj, default_namespace_ipaddress)
            self.assertFalse(created)

        with self.subTest("Assert create"):
            new_host = "10.0.0.2"
            ip_obj, created = IPAddress.objects.get_or_create(
                host=new_host,
                mask_length=mask_length,
                status=ipaddr_status,
            )
            self.assertEqual(ip_obj.host, new_host)
            self.assertEqual(ip_obj.mask_length, mask_length)
            self.assertEqual(ip_obj.parent, default_namespace_parent)
            self.assertEqual(ip_obj.parent.namespace, default_namespace)
            self.assertTrue(created)

        with self.subTest("Assert create explicitly defining a non default namespace"):
            new_host = "10.1.1.2"
            ip_obj, created = IPAddress.objects.get_or_create(
                host=new_host, mask_length=mask_length, status=ipaddr_status, namespace=namespace
            )
            self.assertEqual(ip_obj.host, new_host)
            self.assertEqual(ip_obj.mask_length, mask_length)
            self.assertEqual(ip_obj.parent, parent)
            self.assertEqual(ip_obj.parent.namespace, namespace)
            self.assertTrue(created)

        with self.subTest("Assert passing invalid host/mask_length"):
            with self.assertRaises(ValidationError) as err:
                IPAddress.objects.get_or_create(
                    host="0.000.0", mask_length=mask_length, status=ipaddr_status, namespace=namespace
                )
            self.assertIn(
                "Enter a valid IPv4 or IPv6 address.",
                str(err.exception),
            )
            with self.assertRaises(ValidationError) as err:
                IPAddress.objects.get_or_create(
                    host=ipaddress.host, mask_length=5712, status=ipaddr_status, namespace=namespace
                )
            self.assertIn(
                f"{ipaddress.host}/5712 does not appear to be an IPv4 or IPv6 network.",
                str(err.exception),
            )

    def test_get_or_create_address_kwarg(self):
        status = Status.objects.get(name="Active")
        namespace = Namespace.objects.create(name="Test IPAddress get_or_create with address kwarg")
        Prefix.objects.create(prefix="10.0.0.0/24", namespace=namespace, status=status)
        ip_address, created = IPAddress.objects.get_or_create(
            address="10.0.0.40/32", namespace=namespace, defaults={"status": status}
        )
        self.assertEqual(ip_address.host, "10.0.0.40")
        self.assertEqual(ip_address.mask_length, 32)
        self.assertTrue(created)
        _, created = IPAddress.objects.get_or_create(
            address="10.0.0.40/32", namespace=namespace, defaults={"status": status}
        )
        self.assertFalse(created)
        self.assertTrue(IPAddress.objects.filter(address="10.0.0.40/32", parent__namespace=namespace).exists())

    def test_create_field_population(self):
        """Test that the various ways of creating an IPAddress result in correctly populated fields."""
        if self.namespace != get_default_namespace():
            prefix = Prefix.objects.create(prefix="192.0.2.0/24", status=self.status, namespace=get_default_namespace())
        else:
            prefix = self.prefix

        with self.subTest("Creation with an address"):
            ip = IPAddress(address="192.0.2.1/24", status=self.status)
            ip.save()
            self.assertEqual(ip.host, "192.0.2.1")
            self.assertEqual(ip.mask_length, 24)
            self.assertEqual(ip.type, IPAddressTypeChoices.TYPE_HOST)  # default value
            self.assertEqual(ip.parent, prefix)
            self.assertEqual(ip.ip_version, 4)

        with self.subTest("Creation with a host and mask_length"):
            ip = IPAddress(host="192.0.2.2", mask_length=24, status=self.status)
            ip.save()
            self.assertEqual(ip.host, "192.0.2.2")
            self.assertEqual(ip.mask_length, 24)
            self.assertEqual(ip.type, IPAddressTypeChoices.TYPE_HOST)  # default value
            self.assertEqual(ip.parent, prefix)
            self.assertEqual(ip.ip_version, 4)

        with self.subTest("Creation with conflicting values - address takes precedence"):
            ip = IPAddress(address="192.0.2.3/24", host="1.1.1.1", mask_length=32, ip_version=6, status=self.status)
            ip.save()
            self.assertEqual(ip.host, "192.0.2.3")
            self.assertEqual(ip.mask_length, 24)
            self.assertEqual(ip.type, IPAddressTypeChoices.TYPE_HOST)  # default value
            self.assertEqual(ip.parent, prefix)
            self.assertEqual(ip.ip_version, 4)

    #
    # Uniqueness enforcement tests
    #

    def test_duplicate_global_unique(self):
        """Test that duplicate IPs in the same Namespace raises an error."""
        IPAddress.objects.create(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        duplicate_ip = IPAddress(address="192.0.2.1/24", status=self.status, namespace=self.namespace)
        with self.assertRaises(ValidationError):
            duplicate_ip.full_clean()

    def test_multiple_nat_outside_list(self):
        """
        Test suite to test supporting nat_outside_list.
        """
        Prefix.objects.create(prefix="192.168.0.0/24", status=self.status, namespace=self.namespace)
        nat_inside = IPAddress.objects.create(address="192.168.0.1/24", status=self.status, namespace=self.namespace)
        nat_outside1 = IPAddress.objects.create(
            address="192.0.2.1/24", nat_inside=nat_inside, status=self.status, namespace=self.namespace
        )
        nat_outside2 = IPAddress.objects.create(
            address="192.0.2.2/24", nat_inside=nat_inside, status=self.status, namespace=self.namespace
        )
        nat_outside3 = IPAddress.objects.create(
            address="192.0.2.3/24", nat_inside=nat_inside, status=self.status, namespace=self.namespace
        )
        nat_inside.refresh_from_db()
        self.assertEqual(nat_inside.nat_outside_list.count(), 3)
        self.assertEqual(nat_inside.nat_outside_list.all()[0], nat_outside1)
        self.assertEqual(nat_inside.nat_outside_list.all()[1], nat_outside2)
        self.assertEqual(nat_inside.nat_outside_list.all()[2], nat_outside3)

    def test_create_ip_address_with_slaac_type(self):
        """Assert that SLAAC can only be set on IPv6 addresses."""
        # IPv6 be cool.
        Prefix.objects.create(prefix="1976:2023::/40", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(
            address="1976:2023::1/128",
            status=self.status,
            type=IPAddressTypeChoices.TYPE_SLAAC,
            namespace=self.namespace,
        )
        self.assertTrue(IPAddress.objects.filter(address="1976:2023::1/128").exists())

        # IPv4 be uncool.
        with self.assertRaises(ValidationError):
            ip = IPAddress(
                address="192.0.2.17/32",
                status=self.status,
                namespace=self.namespace,
                type=IPAddressTypeChoices.TYPE_SLAAC,
            )
            ip.validated_save()

    def test_get_closest_parent(self):
        for ip in IPAddress.objects.all():
            with self.subTest(ip=ip):
                ip.save()
                ip.refresh_from_db()
                self.assertIsNotNone(ip.parent)
                self.assertEqual(
                    ip.parent,
                    Prefix.objects.filter(network__lte=ip.host, broadcast__gte=ip.host)
                    .order_by("-prefix_length")
                    .first(),
                )

    def test_parenting_constraints(self):
        """Test that IPAddress parenting correctly raises validation errors when unable to assign a valid parent prefix."""

        namespace = Namespace.objects.create(name="test_parenting_constraints")

        Prefix.objects.create(
            prefix="10.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_CONTAINER
        )
        Prefix.objects.create(
            prefix="11.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        Prefix.objects.create(
            prefix="12.0.0.0/24", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_POOL
        )

        with self.assertRaises(ValidationError) as err:
            IPAddress.objects.create(address="13.0.0.1/32", status=self.status, namespace=namespace)
        self.assertEqual(
            err.exception.message_dict["namespace"][0],
            "No suitable parent Prefix for 13.0.0.1 exists in Namespace test_parenting_constraints",
        )

        with self.subTest("Test that IP address can be assigned to a valid parent"):
            IPAddress.objects.create(address="11.0.0.1/32", status=self.status, namespace=namespace)

        with self.subTest("Test that IP address can be assigned to a pool that is a child of a network"):
            Prefix.objects.create(
                prefix="11.0.0.8/29", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_POOL
            )
            IPAddress.objects.create(address="11.0.0.9/32", status=self.status, namespace=namespace)

    def test_creating_ipaddress_with_an_invalid_parent(self):
        namespace = Namespace.objects.create(name="test_parenting_constraints")
        prefixes = (
            Prefix.objects.create(
                prefix="10.0.0.0/8", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
            ),
            Prefix.objects.create(
                prefix="192.168.0.0/16", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
            ),
        )

        with self.assertRaises(ValidationError) as err:
            ipaddress = IPAddress(address="192.168.0.1/16", parent=prefixes[0], status=self.status)
            ipaddress.validated_save()
        expected_err_msg = (
            f"{prefixes[0]} cannot be assigned as the parent of {ipaddress}. "
            f" In namespace {namespace}, the expected parent would be {prefixes[1]}."
        )
        self.assertEqual(expected_err_msg, err.exception.message_dict["parent"][0])

    def test_creating_an_ipaddress_without_namespace_or_parent(self):
        # No namespace, and no appropriate parent in the default namespace --> error
        with self.assertRaises(ValidationError) as err:
            ip = IPAddress(address="1976:2023::1/128", status=self.status)
            ip.validated_save()
        self.assertIn("namespace", err.exception.message_dict)
        self.assertEqual(
            err.exception.message_dict["namespace"][0],
            "No suitable parent Prefix for 1976:2023::1 exists in Namespace Global",
        )

        # Appropriate parent exists in the default namespace --> no error
        Prefix.objects.create(
            prefix="1976:2023::/32",
            status=self.status,
            namespace=get_default_namespace(),
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        ip.validated_save()

    def test_change_parent_and_namespace(self):
        namespaces = (
            Namespace.objects.create(name="test_change_parent 1"),
            Namespace.objects.create(name="test_change_parent 2"),
        )
        prefixes = (
            Prefix.objects.create(
                prefix="10.0.0.0/8", status=self.status, namespace=namespaces[0], type=PrefixTypeChoices.TYPE_NETWORK
            ),
            Prefix.objects.create(
                prefix="10.0.0.0/16", status=self.status, namespace=namespaces[1], type=PrefixTypeChoices.TYPE_NETWORK
            ),
        )

        ip = IPAddress(address="10.0.0.1", status=self.status, namespace=namespaces[0])
        ip.validated_save()
        ip.refresh_from_db()
        self.assertEqual(ip.parent, prefixes[0])

        ip.parent = prefixes[1]
        ip.validated_save()
        ip.refresh_from_db()
        self.assertEqual(ip.parent, prefixes[1])

        ip.namespace = namespaces[0]
        ip.validated_save()
        self.assertEqual(ip.parent, prefixes[0])

    def test_deprecated_namespace_alias(self):
        namespace = Namespace.objects.create(name="test_deprecated_namespace_alias")
        prefix = Prefix.objects.create(prefix="192.0.2.0/24", status=self.status, namespace=namespace)
        ip = IPAddress.objects.create(address="192.0.2.1/32", status=self.status, namespace=self.namespace)

        with self.assertWarns(DeprecationWarning):
            ip._namespace = namespace
        ip.validated_save()
        self.assertEqual(ip.parent, prefix)
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(ip._namespace, namespace)

    def test_change_host(self):
        ip = IPAddress.objects.create(address="192.0.2.1/32", status=self.status, namespace=self.namespace)
        self.assertEqual(ip.parent, self.prefix)

        ip.host = "192.168.1.1"
        with self.assertRaises(ValidationError) as cm:
            ip.validated_save()
        self.assertIn("Host address cannot be changed once created", str(cm.exception))

    def test_varbinary_ip_fields_with_empty_values_do_not_violate_not_null_constrains(self):
        # Assert that an error is triggered when the host is not provided.
        # Initially, VarbinaryIPField fields with None values are stored as the binary representation of b'',
        # thereby bypassing the Not Null Constraint check.
        with self.assertRaises(IntegrityError):
            IPAddress.objects.create(mask_length=32, status=self.status)

            self.parent = Prefix.objects.create(
                prefix="10.0.0.0/24",
                status=self.status,
                namespace=self.namespace,
                type=PrefixTypeChoices.TYPE_NETWORK,
            )

    def test_creating_ip_inside_exclusive_range_is_blocked(self):
        Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=True,
        )
        ip = IPAddress(address="10.0.0.75/24", status=self.status, namespace=self.namespace)
        with self.assertRaises(ValidationError) as cm:
            ip.validated_save()
        self.assertIn("falls within exclusive IP Address Range", str(cm.exception))

    def test_creating_ip_inside_non_exclusive_range_is_allowed(self):
        Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=False,
        )
        ip = IPAddress(address="10.0.0.75/24", status=self.status, namespace=self.namespace)
        ip.validated_save()
        self.assertTrue(IPAddress.objects.filter(host="10.0.0.75").exists())


class TestIPAddressRange(ModelTestCases.BaseModelTestCase):
    model = IPAddressRange

    @classmethod
    def setUpTestData(cls):
        namespace = Namespace.objects.first()
        status = Status.objects.get(name="Active")
        Prefix.objects.create(  # parent
            prefix="10.99.0.0/24",
            status=status,
            namespace=namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )
        IPAddressRange.objects.create(
            start_address="10.99.0.10",
            end_address="10.99.0.20",
            status=status,
            namespace=namespace,
        )

    def setUp(self):
        super().setUp()
        self.namespace = Namespace.objects.first()
        self.status = Status.objects.get(name="Active")
        self.parent = Prefix.objects.create(
            prefix="10.0.0.0/24",
            status=self.status,
            namespace=self.namespace,
            type=PrefixTypeChoices.TYPE_NETWORK,
        )

    def test_create_field_population(self):
        """Test that creating an IPAddressRange populates derived fields correctly."""
        ip_range = IPAddressRange(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
        )
        ip_range.save()
        ip_range.refresh_from_db()
        self.assertEqual(ip_range.start_host, "10.0.0.50")
        self.assertEqual(ip_range.end_host, "10.0.0.100")
        self.assertEqual(ip_range.ip_version, 4)
        self.assertEqual(ip_range.parent, self.parent)  # auto-resolved
        self.assertFalse(ip_range.is_exclusive)
        self.assertFalse(ip_range.count_as_utilized)

    def test_start_end_must_be_same_ip_version(self):
        """start_address and end_address must be of the same IP version."""
        Prefix.objects.create(
            prefix="::/0", status=self.status, namespace=self.namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        ip_range = IPAddressRange(
            start_address="10.0.0.1",
            end_address="::1",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaisesRegex(ValidationError, "must be of the same IP version"):
            ip_range.validated_save()

    def test_start_must_not_be_greater_than_end(self):
        """start_address must be <= end_address."""
        ip_range = IPAddressRange(
            start_address="10.0.0.100",
            end_address="10.0.0.50",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaisesRegex(ValidationError, "start_address must be less than or equal to end_address"):
            ip_range.validated_save()

    def test_endpoints_must_resolve_to_same_parent(self):
        """start and end resolving to different parents is rejected."""
        namespace = Namespace.objects.create(name="test_iprange_two_parents")
        Prefix.objects.create(
            prefix="10.0.0.0/8", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        Prefix.objects.create(
            prefix="11.0.0.0/8", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        ip_range = IPAddressRange(
            start_address="10.0.0.1",
            end_address="11.0.0.255",
            status=self.status,
            namespace=namespace,
        )
        with self.assertRaisesRegex(ValidationError, "must be fully contained within a single parent Prefix"):
            ip_range.validated_save()

    def test_no_suitable_parent_raises(self):
        """A range whose endpoints have no parent Prefix is rejected."""
        namespace = Namespace.objects.create(name="test_iprange_no_parent")
        Prefix.objects.create(
            prefix="192.168.0.0/16", status=self.status, namespace=namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        ip_range = IPAddressRange(
            start_address="10.0.0.1",
            end_address="10.0.0.100",
            status=self.status,
            namespace=namespace,
        )
        with self.assertRaisesRegex(
            ValidationError, "No suitable parent Prefix for 10.0.0.1 exists in Namespace test_iprange_no_parent"
        ):
            ip_range.validated_save()

    def test_no_overlap_with_other_range(self):
        """Two intersecting ranges in the same namespace are rejected."""
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
        )
        overlapping = IPAddressRange(
            start_address="10.0.0.80",
            end_address="10.0.0.150",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaisesRegex(ValidationError, "intersects with existing range"):
            overlapping.validated_save()

    def test_adjacent_ranges_do_not_overlap(self):
        """Touching-but-not-overlapping ranges are allowed (boundary check)."""
        IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
        )
        adjacent = IPAddressRange(
            start_address="10.0.0.101",
            end_address="10.0.0.150",
            status=self.status,
            namespace=self.namespace,
        )
        adjacent.validated_save()  # should not raise
        self.assertTrue(IPAddressRange.objects.filter(start_host="10.0.0.101").exists())

    def test_exclusive_range_rejects_existing_ip(self):
        """Creating an exclusive range over an existing IPAddress is rejected."""
        IPAddress.objects.create(address="10.0.0.75/24", status=self.status, namespace=self.namespace)
        ip_range = IPAddressRange(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=True,
        )
        with self.assertRaisesRegex(ValidationError, "10.0.0.75"):
            ip_range.validated_save()

    def test_non_exclusive_range_allows_existing_ip(self):
        """A non-exclusive range over an existing IPAddress is allowed."""
        IPAddress.objects.create(address="10.0.0.75/24", status=self.status, namespace=self.namespace)
        ip_range = IPAddressRange(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=False,
        )
        ip_range.validated_save()  # should not raise
        self.assertTrue(IPAddressRange.objects.filter(start_host="10.0.0.50").exists())

    def test_enabling_is_exclusive_rejects_existing_ip(self):
        """Editing an existing range to is_exclusive=True with contained IPs is rejected."""
        ip_range = IPAddressRange.objects.create(
            start_address="10.0.0.50",
            end_address="10.0.0.100",
            status=self.status,
            namespace=self.namespace,
            is_exclusive=False,
        )
        IPAddress.objects.create(address="10.0.0.75/24", status=self.status, namespace=self.namespace)
        ip_range.is_exclusive = True
        with self.assertRaisesRegex(ValidationError, "10.0.0.75"):
            ip_range.validated_save()

    def test_child_prefix_at_range_boundary_caught_by_parent_check(self):
        """A child prefix overlapping the range edge makes endpoints resolve to different
        parents, so rule #3 (single parent) catches it before #6 — verifying the two rules
        are complementary (per Glenn's note)."""
        Prefix.objects.create(
            prefix="10.0.0.128/25", status=self.status, namespace=self.namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        ip_range = IPAddressRange(
            start_address="10.0.0.100",
            end_address="10.0.0.200",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaisesRegex(ValidationError, "must be fully contained within a single parent Prefix"):
            ip_range.validated_save()

    def test_child_prefix_fully_inside_range_is_rejected(self):
        """Rule #6 catches a child prefix mid-range that #3 would not (per Glenn's note)."""
        # parent /24, child /26 in the middle; both endpoints still resolve to /24.
        Prefix.objects.create(
            prefix="10.0.0.64/26", status=self.status, namespace=self.namespace, type=PrefixTypeChoices.TYPE_NETWORK
        )
        ip_range = IPAddressRange(
            start_address="10.0.0.10",
            end_address="10.0.0.200",
            status=self.status,
            namespace=self.namespace,
        )
        with self.assertRaisesRegex(ValidationError, "overlaps with child Prefix"):
            ip_range.validated_save()

    def test_size_is_readonly(self):
        """Check ipv4 inner octet size is correct."""
        ip_range = IPAddressRange(start_address="10.0.0.10", end_address="10.0.0.20")
        self.assertRaises(AttributeError, lambda: setattr(ip_range, "size", 100))

    def test_size_ipv4_inner_octect_range(self):
        """Check ipv4 inner octet size is correct."""
        ip_range = IPAddressRange(start_address="10.0.0.10", end_address="10.0.0.20")
        self.assertEqual(ip_range.size, 11)

    def test_size_ipv4_single_address_range(self):
        """Check single ip address range is possible."""
        ip_range = IPAddressRange(start_address="10.0.0.50", end_address="10.0.0.50")
        self.assertEqual(ip_range.size, 1)

    def test_size_ipv4_range_crossing_octet_boundary(self):
        """Check ipv4 calculates correctly across octet boundary."""
        ip_range = IPAddressRange(start_address="10.0.1.0", end_address="10.0.4.255")
        self.assertEqual(ip_range.size, 1024)

    def test_size_ipv6_inner_hextet_range(self):
        """Check ipv6  inner octect size is correct"""
        ip_range = IPAddressRange(start_address="2001:db8:abcd:50:0:0:0:1", end_address="2001:db8:abcd:50:0:0:0:ffff")
        self.assertEqual(ip_range.size, 65535)

    def test_size_ipv6_compressed_notation(self):
        """Check ipv6 size is calculated correctly when compression notation is used."""
        compressed = IPAddressRange(start_address="2001:db8:abcd::1", end_address="2001:db8:abcd::2:0")
        uncompressed = IPAddressRange(start_address="2001:db8:abcd:0:0:0:0:1", end_address="2001:db8:abcd:0:0:0:2:0")
        self.assertEqual(compressed.size, 131072)
        self.assertEqual(compressed.size, uncompressed.size)

    def test_size_none_when_endpoints_unset(self):
        """size returns None when either host is missing (guard clause in the property)."""
        self.assertIsNone(IPAddressRange().size)
        self.assertIsNone(IPAddressRange(start_address="10.0.0.10").size)
        self.assertIsNone(IPAddressRange(end_address="10.0.0.10").size)

    def test_get_utilization_no_ips(self):
        """Empty range: no addresses occupied."""
        ip_range = IPAddressRange.objects.create(
            start_address="10.99.0.200",
            end_address="10.99.0.209",  # 10 addresses
            namespace=self.namespace,
            status=self.status,
        )
        self.assertEqual(ip_range.get_utilization(), (0, 10))

    def test_get_utilization_partial(self):
        """Range with some addresses occupied by IPAddress objects."""
        ip_range = IPAddressRange.objects.create(
            start_address="10.99.0.100",
            end_address="10.99.0.109",  # 10 addresses
            namespace=self.namespace,
            status=self.status,
        )
        IPAddress.objects.create(
            address="10.99.0.100/24",
            namespace=self.namespace,
            status=self.status,
        )
        self.assertEqual(ip_range.get_utilization(), (1, 10))

    def test_get_utilization_full(self):
        """Range where every address has an IPAddress object."""
        ip_range = IPAddressRange.objects.create(
            start_address="10.99.0.110",
            end_address="10.99.0.112",  # 3 addresses
            namespace=self.namespace,
            status=self.status,
        )
        for i in range(110, 113):
            IPAddress.objects.create(
                address=f"10.99.0.{i}/24",
                namespace=self.namespace,
                status=self.status,
            )
        self.assertEqual(ip_range.get_utilization(), (3, 3))


class TestRIR(ModelTestCases.BaseModelTestCase):
    model = RIR


class TestRouteTarget(ModelTestCases.BaseModelTestCase):
    model = RouteTarget


class TestService(ModelTestCases.BaseModelTestCase):
    model = Service

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        devicetype = DeviceType.objects.first()
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        device = Device.objects.create(
            name="Device 1", location=location, device_type=devicetype, role=devicerole, status=devicestatus
        )
        Service.objects.create(
            device=device,
            name="Service 1",
            protocol=ServiceProtocolChoices.PROTOCOL_TCP,
            ports=[101],
        )


class TestVLANGroup(ModelTestCases.BaseModelTestCase):
    model = VLANGroup

    def test_vlan_group_validation(self):
        location_type = LocationType.objects.get(name="Elevator")
        location = Location.objects.filter(location_type=location_type).first()
        group = VLANGroup(name="Group 1", location=location)
        with self.assertRaises(ValidationError) as cm:
            group.validated_save()
        self.assertIn(f'VLAN groups may not associate to locations of type "{location_type.name}"', str(cm.exception))

    def test_invalid_range(self):
        """An invalid range is a ValidationError on "range", not an unhandled TypeError/ValueError."""
        for value in ("5-", "-5", "abc", "1,,2"):
            with self.subTest(value=value):
                group = VLANGroup(name="Group 1", range=value)
                with self.assertRaises(ValidationError) as cm:
                    group.full_clean()
                self.assertIn("range", cm.exception.message_dict)

    def test_reversed_range_is_rejected(self):
        """A reversed item is an error; "20-10,5" used to be saved as just "5"."""
        group = VLANGroup(name="Group 1", range="20-10,5")
        with self.assertRaises(ValidationError) as cm:
            group.full_clean()
        self.assertIn("did you mean '10-20'?", cm.exception.message_dict["range"][0])

    def test_get_next_available_vid(self):
        vlangroup = VLANGroup.objects.create(name="VLAN Group 1", range="1-6")
        status = Status.objects.get_for_model(VLAN).first()
        VLAN.objects.bulk_create(
            (
                VLAN(name="VLAN 1", vid=1, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 2", vid=2, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 3", vid=3, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 5", vid=5, vlan_group=vlangroup, status=status),
            )
        )
        self.assertEqual(vlangroup.get_next_available_vid(), 4)

        VLAN.objects.bulk_create((VLAN(name="VLAN 4", vid=4, vlan_group=vlangroup, status=status),))
        self.assertEqual(vlangroup.get_next_available_vid(), 6)
        # Next out of range.
        VLAN.objects.bulk_create((VLAN(name="VLAN 6", vid=6, vlan_group=vlangroup, status=status),))
        self.assertEqual(vlangroup.get_next_available_vid(), None)

    def test_range_resize(self):
        vlangroup = VLANGroup.objects.create(name="VLAN Group 1", range="1-3")
        status = Status.objects.get_for_model(VLAN).first()
        VLAN.objects.bulk_create(
            (
                VLAN(name="VLAN 1", vid=1, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 2", vid=2, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 3", vid=3, vlan_group=vlangroup, status=status),
            )
        )
        with self.assertRaises(ValidationError) as exc:
            vlangroup.range = "1-2"
            vlangroup.validated_save()
        self.assertEqual(
            str(exc.exception), "{'range': ['VLAN group range may not be re-sized due to existing VLANs (IDs: 3).']}"
        )

    def test_assign_vlan_out_of_range(self):
        vlangroup = VLANGroup.objects.create(name="VLAN Group 1", range="1-2")
        status = Status.objects.get_for_model(VLAN).first()
        VLAN.objects.bulk_create(
            (
                VLAN(name="VLAN 1", vid=1, vlan_group=vlangroup, status=status),
                VLAN(name="VLAN 2", vid=2, vlan_group=vlangroup, status=status),
            )
        )
        with self.assertRaises(ValidationError) as exc:
            vlan = VLAN(name="VLAN 3", vid=3, vlan_group=vlangroup, status=status)
            vlan.validated_save()
        self.assertEqual(str(exc.exception), "{'vid': ['VLAN ID is not contained in VLAN Group range (1-2)']}")


class TestVLAN(ModelTestCases.BaseModelTestCase):
    model = VLAN

    def test_vlan_validation(self):
        location_type = LocationType.objects.get(name="Floor")  # Floors may not have VLANs according to our factory
        location = Location.objects.filter(location_type=location_type).first()
        vlan = VLAN(name="Group 1", vid=1, location=location)
        vlan.status = Status.objects.get_for_model(VLAN).first()
        with self.assertRaises(ValidationError) as cm:
            vlan.validated_save()
        self.assertIn(f"VLANs may not associate to Locations of types {[location_type.name]}", str(cm.exception))

    def test_location_validation(self):
        location_type = LocationType.objects.get(name="Floor")  # Floors may not have VLANs according to our factory
        location = Location.objects.filter(location_type=location_type).first()
        vlan = VLAN.objects.first()
        with self.assertRaises(ValidationError) as cm:
            location.vlans.add(vlan)
        self.assertIn(f"{location} is a Floor and may not have VLANs associated to it.", str(cm.exception))

    def test_location_queries(self):
        location = VLAN.objects.filter(locations__isnull=False).first().locations.first()

        with self.subTest("Assert filtering and excluding `location`"):
            self.assertQuerySetEqualAndNotEmpty(
                VLAN.objects.filter(location=location),
                VLAN.objects.filter(locations__in=[location]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                VLAN.objects.exclude(location=location),
                VLAN.objects.exclude(locations__in=[location]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                VLAN.objects.filter(location__in=[location]),
                VLAN.objects.filter(locations__in=[location]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                VLAN.objects.exclude(location__in=[location]),
                VLAN.objects.exclude(locations__in=[location]),
            )

        # We use `assertQuerySetEqualAndNotEmpty` for test validation. Including a nullable field could lead
        # to flaky tests where querysets might return None, causing tests to fail. Therefore, we select
        # fields that consistently contain values to ensure reliable filtering.
        query_params = ["name", "location_type", "status"]

        for field_name in query_params:
            with self.subTest(f"Assert location__{field_name} query."):
                value = getattr(location, field_name)
                self.assertQuerySetEqualAndNotEmpty(
                    VLAN.objects.filter(**{f"location__{field_name}": value}),
                    VLAN.objects.filter(**{f"locations__{field_name}": value}),
                )
                self.assertQuerySetEqualAndNotEmpty(
                    VLAN.objects.exclude(**{f"location__{field_name}": value}),
                    VLAN.objects.exclude(**{f"locations__{field_name}": value}),
                )


class VRFDeviceAssignmentSignalTest(TestCase):
    """Tests for the vrf_device_associated and vrf_device_disassociated signal handlers."""

    @classmethod
    def setUpTestData(cls):
        cls.namespace = Namespace.objects.first()
        cls.vrf1 = VRF.objects.create(name="VRF Signal Test 1", rd="65000:100", namespace=cls.namespace)
        cls.vrf2 = VRF.objects.create(name="VRF Signal Test 2", rd="65000:200", namespace=cls.namespace)
        cls.device1 = Device.objects.create(
            name="signal-test-device1",
            role=Role.objects.get_for_model(Device).first(),
            device_type=DeviceType.objects.first(),
            location=Location.objects.get_for_model(Device).first(),
            status=Status.objects.get_for_model(Device).first(),
        )
        cls.device2 = Device.objects.create(
            name="signal-test-device2",
            role=Role.objects.get_for_model(Device).first(),
            device_type=DeviceType.objects.first(),
            location=Location.objects.get_for_model(Device).first(),
            status=Status.objects.get_for_model(Device).first(),
        )
        cluster_type = ClusterType.objects.create(name="VRF Signal Test Cluster Type")
        cluster = Cluster.objects.create(name="VRF Signal Test Cluster", cluster_type=cluster_type)
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        vm_role = Role.objects.get_for_model(VirtualMachine).first()
        cls.vm1 = VirtualMachine.objects.create(name="signal-test-vm1", cluster=cluster, status=vm_status, role=vm_role)
        cls.vm2 = VirtualMachine.objects.create(name="signal-test-vm2", cluster=cluster, status=vm_status, role=vm_role)
        vdc_status = Status.objects.get_for_model(VirtualDeviceContext).first()
        cls.vdc1 = VirtualDeviceContext.objects.create(
            device=cls.device1, name="signal-test-vdc1", status=vdc_status, identifier=100
        )
        cls.vdc2 = VirtualDeviceContext.objects.create(
            device=cls.device2, name="signal-test-vdc2", status=vdc_status, identifier=200
        )

    def test_vrf_device_associated_signal_only_validates_new_assignments(self):
        """Adding a device to a VRF should only validate the new assignment, not all existing ones."""
        self.vrf1.devices.add(self.device1)
        self.assertEqual(self.vrf1.device_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.vrf1.devices.add(self.device2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_device_vrf_associated_signal_only_validates_new_assignments(self):
        """Adding a VRF to a device should only validate the new assignment, not all existing ones."""
        self.device1.vrfs.add(self.vrf1)
        self.assertEqual(self.device1.vrf_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.device1.vrfs.add(self.vrf2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_vrf_vm_associated_signal_only_validates_new_assignments(self):
        """Adding a VM to a VRF should only validate the new assignment, not all existing ones."""
        self.vrf1.virtual_machines.add(self.vm1)
        self.assertEqual(self.vrf1.device_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.vrf1.virtual_machines.add(self.vm2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_vm_vrf_associated_signal_only_validates_new_assignments(self):
        """Adding a VRF to a VM should only validate the new assignment, not all existing ones."""
        self.vm1.vrfs.add(self.vrf1)
        self.assertEqual(self.vm1.vrf_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.vm1.vrfs.add(self.vrf2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_vrf_vdc_associated_signal_only_validates_new_assignments(self):
        """Adding a VDC to a VRF should only validate the new assignment, not all existing ones."""
        self.vrf1.virtual_device_contexts.add(self.vdc1)
        self.assertEqual(self.vrf1.device_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.vrf1.virtual_device_contexts.add(self.vdc2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_vdc_vrf_associated_signal_only_validates_new_assignments(self):
        """Adding a VRF to a VDC should only validate the new assignment, not all existing ones."""
        self.vdc1.vrfs.add(self.vrf1)
        self.assertEqual(self.vdc1.vrf_assignments.count(), 1)

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            self.vdc1.vrfs.add(self.vrf2)
            self.assertEqual(mock_validated_save.call_count, 1)

    def test_vrf_device_associated_signal_ignores_unknown_model(self):
        """Signal should return early when model is not Device, VirtualMachine, or VirtualDeviceContext."""
        from nautobot.ipam.signals import vrf_device_associated

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            vrf_device_associated(
                sender=VRFDeviceAssignment,
                instance=self.vrf1,
                action="post_add",
                reverse=False,
                model=VRF,  # unexpected model type
                pk_set={self.device1.pk},
            )
            mock_validated_save.assert_not_called()

    def test_vrf_device_associated_signal_ignores_unknown_instance(self):
        """Signal should return early when instance is not VRF, Device, VirtualMachine, or VirtualDeviceContext."""
        from nautobot.ipam.signals import vrf_device_associated

        with patch.object(VRFDeviceAssignment, "validated_save", autospec=True) as mock_validated_save:
            vrf_device_associated(
                sender=VRFDeviceAssignment,
                instance=Namespace.objects.first(),  # unexpected instance type
                action="post_add",
                reverse=False,
                model=VRF,
                pk_set={self.vrf1.pk},
            )
            mock_validated_save.assert_not_called()

    def _device_interface_with_vrf(self, device, vrf):
        """Assign `vrf` to `device` and create an interface on `device` using that VRF."""
        device.vrfs.add(vrf)
        return Interface.objects.create(
            device=device,
            name="GigabitEthernet0/0",
            status=Status.objects.get_for_model(Interface).first(),
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
            vrf=vrf,
        )

    def _vm_interface_with_vrf(self, virtual_machine, vrf):
        """Assign `vrf` to `virtual_machine` and create a VM interface using that VRF."""
        virtual_machine.vrfs.add(vrf)
        return VMInterface.objects.create(
            virtual_machine=virtual_machine,
            name="eth0",
            status=Status.objects.get_for_model(VMInterface).first(),
            vrf=vrf,
        )

    def _vdc_interface_with_vrf(self, vdc, vrf):
        """Assign `vrf` to `vdc` and create an interface using that VRF."""
        vdc.device.vrfs.add(vrf)
        vdc.vrfs.add(vrf)
        intf = Interface(
            device=vdc.device,
            name="GigabitEthernet0/1",
            status=Status.objects.get_for_model(Interface).first(),
            type=dcim_choices.InterfaceTypeChoices.TYPE_1GE_FIXED,
            vrf=vrf,
        )
        intf.validated_save()
        intf.virtual_device_contexts.add(vdc)  # pylint: disable=no-member
        return intf

    def test_cannot_remove_vrf_from_device_with_interface(self):
        """Removing a VRF from a device is blocked while one of its interfaces still uses the VRF."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.device1.vrfs.remove(self.vrf1)
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_unset_vrfs_from_device_with_interface(self):
        """Unsetting a device's VRFs via set([]) is blocked while one of its interfaces still uses a VRF."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.device1.vrfs.set([])
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_device_forward_direction(self):
        """The block also applies when removing from the VRF side (vrf.devices.remove)."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vrf1.devices.remove(self.device1)
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_device_clear(self):
        """The block also applies to `device.vrfs.clear()`."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.device1.vrfs.clear()
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_device_forward_clear(self):
        """The block also applies to `vrf.devices.clear()`."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vrf1.devices.clear()
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vdc_with_interface(self):
        """Removing a VRF from a vdc is blocked while one of its interfaces still uses the VRF."""
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vdc1.vrfs.remove(self.vrf1)
        self.assertTrue(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_unset_vrfs_from_vdc_with_interface(self):
        """Unsetting a vdc's VRFs via set([]) is blocked while one of its interfaces still uses a VRF."""
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vdc1.vrfs.set([])
        self.assertTrue(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vdc_forward_direction(self):
        """The block also applies when removing from the VRF side (vrf.virtual_device_contexts.remove)."""
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vrf1.virtual_device_contexts.remove(self.vdc1)
        self.assertTrue(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vdc_clear(self):
        """The block also applies to `vdc.vrfs.clear()`."""
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vdc1.vrfs.clear()
        self.assertTrue(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vdc_forward_clear(self):
        """The block also applies to `vrf.virtual_device_contexts.clear()`."""
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vrf1.virtual_device_contexts.clear()
        self.assertTrue(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vm_with_interface(self):
        """Removing a VRF from a virtual machine is blocked while one of its interfaces still uses the VRF."""
        self._vm_interface_with_vrf(self.vm1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vm1.vrfs.remove(self.vrf1)
        self.assertTrue(self.vm1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vm_clear(self):
        """The block also applies to `virtual_machine.vrfs.clear()`."""
        self._vm_interface_with_vrf(self.vm1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vm1.vrfs.clear()
        self.assertTrue(self.vm1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_cannot_remove_vrf_from_vm_forward_clear(self):
        """The block also applies to `vrf.virtual_machines.clear()`."""
        self._vm_interface_with_vrf(self.vm1, self.vrf1)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.vrf1.virtual_machines.clear()
        self.assertTrue(self.vm1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_remove_device_helper_raises_protected_error(self):
        """The programmatic VRF.remove_device() helper is also blocked via a ProtectedError."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.vrf1.remove_device(self.device1)
        self.assertTrue(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_can_remove_vrf_from_device_after_clearing_interface(self):
        """Removal from a device succeeds once the VRF is cleared from the interface."""
        interface = self._device_interface_with_vrf(self.device1, self.vrf1)
        interface.vrf = None
        interface.save()
        self.device1.vrfs.remove(self.vrf1)
        self.assertFalse(self.device1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_can_remove_vrf_from_vdc_after_clearing_interface(self):
        """Removal from a virtual device context succeeds once the VRF is cleared from the interface."""
        interface = self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        interface.vrf = None
        interface.save()
        self.vdc1.vrfs.remove(self.vrf1)
        self.assertFalse(self.vdc1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_can_remove_vrf_from_vm_after_clearing_interface(self):
        """Removal from a virtual machine succeeds once the VRF is cleared from the interface."""
        interface = self._vm_interface_with_vrf(self.vm1, self.vrf1)
        interface.vrf = None
        interface.save()
        self.vm1.vrfs.remove(self.vrf1)
        self.assertFalse(self.vm1.vrf_assignments.filter(vrf=self.vrf1).exists())

    def test_deleting_device_not_blocked_by_interface_vrf(self):
        """Cascade deletion of the parent Device is not blocked, even when an interface uses the VRF."""
        self._device_interface_with_vrf(self.device2, self.vrf1)
        self.device2.delete()
        self.assertFalse(Device.objects.filter(pk=self.device2.pk).exists())

    def test_deleting_vrf_not_blocked_by_interface_vrf(self):
        """Cascade deletion of the VRF itself is not blocked, even when an interface uses it."""
        self._device_interface_with_vrf(self.device1, self.vrf1)
        self._vdc_interface_with_vrf(self.vdc1, self.vrf1)
        self._vm_interface_with_vrf(self.vm1, self.vrf1)
        self.vrf1.delete()
        self.assertFalse(VRF.objects.filter(pk=self.vrf1.pk).exists())

    def test_deleting_vdc_not_blocked_by_interface_vrf(self):
        """Cascade deletion of the parent VDC is not blocked, even when an interface uses the VRF."""
        self._vdc_interface_with_vrf(self.vdc2, self.vrf1)
        self.vdc2.delete()
        self.assertFalse(VirtualDeviceContext.objects.filter(pk=self.vdc2.pk).exists())

    def test_deleting_vm_not_blocked_by_interface_vrf(self):
        """Cascade deletion of the parent VM is not blocked, even when an interface uses the VRF."""
        self._vm_interface_with_vrf(self.vm2, self.vrf1)
        self.vm2.delete()
        self.assertFalse(VirtualMachine.objects.filter(pk=self.vm2.pk).exists())


class TestVRF(ModelTestCases.BaseModelTestCase):
    model = VRF
    # TODO(jathan): Add VRF model tests.
