from django.db import connection
from django.db.models import Q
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

    def test_primary_ip_choices_queries_do_not_grow_with_ip_assignments(self):
        """Rendering the primary IP choices must not run queries per interface IP assignment."""
        query_counts = []
        for count in (1, 6):
            virtual_machine = self._virtual_machine_with_interface_ips(f"VM with {count} interfaces", count)
            # Warm any unrelated form caches before measuring query growth.
            VirtualMachineForm(instance=virtual_machine)
            with CaptureQueriesContext(connection) as queries:
                form = VirtualMachineForm(instance=virtual_machine)
                form["primary_ip4"].as_widget()
                form["primary_ip6"].as_widget()
            query_counts.append(len(queries))
        self.assertEqual(query_counts[0], query_counts[1])

    def test_primary_ip_queryset(self):
        virtual_machine = self._virtual_machine_with_interface_ips("VM with IPs", 2)
        form = VirtualMachineForm(instance=virtual_machine)
        ipv4_queryset = form.fields["primary_ip4"].queryset
        self.assertQuerySetEqual(
            ipv4_queryset,
            IPAddress.objects.filter(ip_version=4).filter(
                Q(vm_interfaces__in=virtual_machine.interfaces.all())
                | Q(nat_inside__vm_interfaces__in=virtual_machine.interfaces.all())
            ),
        )
        ipv6_queryset = form.fields["primary_ip6"].queryset
        self.assertQuerySetEqual(
            ipv6_queryset,
            IPAddress.objects.filter(ip_version=6).filter(
                Q(vm_interfaces__in=virtual_machine.interfaces.all())
                | Q(nat_inside__vm_interfaces__in=virtual_machine.interfaces.all())
            ),
        )

    def _virtual_machine_with_interface_ips(self, name, count):
        """Create a VM with IPv4, IPv6, and NAT outside IPs on each interface."""
        virtual_machine = VirtualMachine.objects.create(name=name, cluster=self.cluster, status=self.vm_status)
        namespace = Namespace.objects.create(name=f"{name} namespace")
        prefix_status = Status.objects.get_for_model(Prefix).first()
        Prefix.objects.create(prefix="10.0.0.0/16", namespace=namespace, status=prefix_status)
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=prefix_status)
        ip_status = Status.objects.get_for_model(IPAddress).first()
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
