from constance.test import override_config
from django.db import connection
from django.test.utils import CaptureQueriesContext

from nautobot.core.testing import TestCase
from nautobot.extras.models import Status
from nautobot.ipam.models import IPAddress, Namespace, Prefix
from nautobot.virtualization.forms import VirtualMachineForm
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface


class VirtualMachineFormTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cls.cluster = Cluster.objects.create(name="Cluster 1", cluster_type=cluster_type)
        cls.vm_status = Status.objects.get_for_model(VirtualMachine).first()

    def _virtual_machine_with_interface_ips(self, name, count):
        """Create a VM with `count` interfaces, each with an IPv4 address that has a NAT outside IP."""
        virtual_machine = VirtualMachine.objects.create(name=name, cluster=self.cluster, status=self.vm_status)
        namespace = Namespace.objects.create(name=f"{name} namespace")
        ip_status = Status.objects.get_for_model(IPAddress).first()
        Prefix.objects.create(prefix="10.0.0.0/16", namespace=namespace, status=ip_status)
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=ip_status)
        interface_status = Status.objects.get_for_model(VMInterface).first()
        for index in range(1, count + 1):
            interface = VMInterface.objects.create(
                virtual_machine=virtual_machine, name=f"eth{index}", status=interface_status
            )
            inside = IPAddress.objects.create(address=f"10.0.0.{index}/16", namespace=namespace, status=ip_status)
            IPAddress.objects.create(
                address=f"10.0.1.{index}/16", namespace=namespace, status=ip_status, nat_inside=inside
            )
            ipv6 = IPAddress.objects.create(address=f"2001:db8::{index}/64", namespace=namespace, status=ip_status)
            interface.add_ip_addresses([inside, ipv6])
        return virtual_machine

    def test_primary_ip_choices_queries_do_not_grow_with_ip_assignments(self):
        """Building the primary IP choices must not run queries per interface IP assignment."""
        query_counts = []
        for name, count in (("VM few IPs", 1), ("VM many IPs", 6)):
            virtual_machine = self._virtual_machine_with_interface_ips(name, count)
            # Build the form once first so that cached lookups (custom fields, relationships, etc.) are warm
            VirtualMachineForm(instance=virtual_machine)
            with CaptureQueriesContext(connection) as queries:
                VirtualMachineForm(instance=virtual_machine)
            query_counts.append(len(queries))
        self.assertEqual(query_counts[0], query_counts[1])

    def test_primary_ip_choices(self):
        virtual_machine = self._virtual_machine_with_interface_ips("VM with IPs", 2)
        form = VirtualMachineForm(instance=virtual_machine)
        ipv4_choices = form.fields["primary_ip4"].choices
        self.assertEqual(ipv4_choices[0], (None, "---------"))
        self.assertEqual(ipv4_choices[1][0], "Interface IPs")
        self.assertCountEqual([label for _, label in ipv4_choices[1][1]], ["10.0.0.1/16 (eth1)", "10.0.0.2/16 (eth2)"])
        self.assertEqual(ipv4_choices[2][0], "NAT IPs")
        self.assertCountEqual([label for _, label in ipv4_choices[2][1]], ["10.0.1.1/16 (NAT)", "10.0.1.2/16 (NAT)"])
        ipv6_choices = form.fields["primary_ip6"].choices
        self.assertCountEqual(
            [label for _, label in ipv6_choices[1][1]], ["2001:db8::1/64 (eth1)", "2001:db8::2/64 (eth2)"]
        )
        self.assertEqual(ipv6_choices[2], ("NAT IPs", []))

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_create_virtual_machine_with_unassigned_primary_ip(self):
        namespace = Namespace.objects.create(name="Primary IP Test Namespace")
        Prefix.objects.create(
            prefix="198.51.100.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip = IPAddress.objects.create(
            address="198.51.100.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        cluster = Cluster.objects.create(
            name="Primary IP Test Cluster", cluster_type=ClusterType.objects.create(name="Primary IP Test Type")
        )
        form = VirtualMachineForm(
            data={
                "name": "Primary IP Test VM",
                "status": Status.objects.get_for_model(VirtualMachine).first().pk,
                "cluster": cluster.pk,
                "unassigned_primary_ip4": ip.pk,
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        virtual_machine = form.save()
        virtual_machine.refresh_from_db()
        self.assertEqual(virtual_machine.primary_ip4, ip)
