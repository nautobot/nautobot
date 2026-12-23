from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from django.urls import reverse
from netaddr import EUI

from nautobot.core.testing import extract_page_body, post_data, ViewTestCases
from nautobot.dcim.choices import InterfaceModeChoices
from nautobot.dcim.models import Device, Location, LocationType, Platform, SoftwareVersion
from nautobot.extras.choices import CustomFieldTypeChoices, DynamicGroupTypeChoices, RelationshipTypeChoices
from nautobot.extras.models import (
    ConfigContextSchema,
    CustomField,
    DynamicGroup,
    Relationship,
    RelationshipAssociation,
    Role,
    Status,
    Tag,
)
from nautobot.ipam.models import IPAddress, Namespace, Prefix, VLAN, VLANGroup, VRF
from nautobot.virtualization.factory import ClusterGroupFactory, ClusterTypeFactory
from nautobot.virtualization.models import (
    Cluster,
    ClusterGroup,
    ClusterType,
    VirtualMachine,
    VMInterface,
)


class ClusterGroupTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = ClusterGroup

    @classmethod
    def setUpTestData(cls):
        ClusterGroupFactory.create_batch(4)

        cls.form_data = {
            "name": "Cluster Group X",
            "description": "A new cluster group",
        }

        cls.bulk_edit_data = {
            "description": "New description",
        }


class ClusterTypeTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = ClusterType

    @classmethod
    def setUpTestData(cls):
        ClusterType.objects.create(name="Cluster Type 1")
        ClusterType.objects.create(name="Cluster Type 2")
        ClusterType.objects.create(name="Cluster Type 3")
        ClusterType.objects.create(name="Cluster Type 8")

        cls.form_data = {
            "name": "Cluster Type X",
            "description": "A new cluster type",
        }

        cls.bulk_edit_data = {
            "description": "New description",
        }


class ClusterTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Cluster

    @classmethod
    def setUpTestData(cls):
        location_type = LocationType.objects.get(name="Campus")
        locations = list(Location.objects.filter(location_type=location_type)[:2])

        clustergroups = ClusterGroupFactory.create_batch(2)

        clustertypes = ClusterTypeFactory.create_batch(2)

        Cluster.objects.create(
            name="Cluster 1",
            cluster_group=clustergroups[0],
            cluster_type=clustertypes[0],
            location=locations[0],
        )
        Cluster.objects.create(
            name="Cluster 2",
            cluster_group=clustergroups[0],
            cluster_type=clustertypes[0],
            location=locations[0],
        )
        Cluster.objects.create(
            name="Cluster 3",
            cluster_group=clustergroups[0],
            cluster_type=clustertypes[0],
            location=locations[0],
        )

        cls.form_data = {
            "name": "Cluster X",
            "cluster_group": clustergroups[1].pk,
            "cluster_type": clustertypes[1].pk,
            "tenant": None,
            "location": locations[1].pk,
            "devices": list(Device.objects.filter(location=locations[1]).values_list("pk", flat=True)[:3]),
            "comments": "Some comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(Cluster)],
        }

        cls.bulk_edit_data = {
            "cluster_group": clustergroups[1].pk,
            "cluster_type": clustertypes[1].pk,
            "tenant": None,
            "location": locations[1].pk,
            "add_devices": list(Device.objects.filter(location=locations[1]).values_list("pk", flat=True)[:3]),
            "comments": "New comments",
        }


class VirtualMachineTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = VirtualMachine

    @classmethod
    def setUpTestData(cls):
        vmroles = Role.objects.get_for_model(VirtualMachine)[:2]
        location_type = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        locations = (
            Location.objects.create(name="Location 1", location_type=location_type, status=location_status),
            Location.objects.create(name="Location 2", location_type=location_type, status=location_status),
        )

        platforms = Platform.objects.all()[:2]

        clustertype = ClusterType.objects.create(name="Cluster Type 1")

        clusters = (
            Cluster.objects.create(name="Cluster 1", cluster_type=clustertype, location=locations[0]),
            Cluster.objects.create(name="Cluster 2", cluster_type=clustertype, location=locations[0]),
        )

        software_versions = SoftwareVersion.objects.filter(software_image_files__isnull=False)[:3]
        statuses = Status.objects.get_for_model(VirtualMachine)
        status_staged = statuses[0]

        VirtualMachine.objects.create(
            name="Virtual Machine 1",
            cluster=clusters[0],
            role=vmroles[0],
            platform=platforms[0],
            status=statuses[0],
            software_version=software_versions[0],
        )
        VirtualMachine.objects.create(
            name="Virtual Machine 2",
            cluster=clusters[0],
            role=vmroles[0],
            platform=platforms[0],
            status=statuses[0],
            software_version=software_versions[1],
        )
        VirtualMachine.objects.create(
            name="Virtual Machine 3",
            cluster=clusters[0],
            role=vmroles[0],
            platform=platforms[0],
            status=statuses[0],
            software_version=software_versions[2],
        )

        cls.form_data = {
            "cluster": clusters[1].pk,
            "tenant": None,
            "platform": platforms[1].pk,
            "name": "Virtual Machine X",
            "status": status_staged.pk,
            "role": vmroles[1].pk,
            "primary_ip4": None,
            "primary_ip6": None,
            "vcpus": 4,
            "memory": 32768,
            "disk": 4000,
            "comments": "Some comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(VirtualMachine)],
            "local_config_context_data": None,
            "software_version": software_versions[0].pk,
        }

        cls.bulk_edit_data = {
            "cluster": clusters[1].pk,
            "tenant": None,
            "platform": platforms[1].pk,
            "status": status_staged.pk,
            "role": vmroles[1].pk,
            "vcpus": 8,
            "memory": 65535,
            "disk": 8000,
            "comments": "New comments",
            "software_version": software_versions[0].pk,
        }

    def test_interfaces_panel_has_bulk_action_buttons(self):
        """The Interfaces panel on the detail view exposes bulk rename/edit/delete buttons (#3146)."""
        virtual_machine = VirtualMachine.objects.get(name="Virtual Machine 1")
        VMInterface.objects.create(
            virtual_machine=virtual_machine,
            name="Interface 1",
            status=Status.objects.get_for_model(VMInterface).first(),
        )
        bulk_urls = [
            reverse("virtualization:vminterface_bulk_rename"),
            reverse("virtualization:vminterface_bulk_edit"),
            reverse("virtualization:vminterface_bulk_delete"),
        ]

        # With only view permissions, the bulk-selection checkbox column is not rendered
        self.add_permissions("virtualization.view_virtualmachine", "virtualization.view_vminterface")
        response = self.client.get(virtual_machine.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertNotIn('title="Toggle all"', response.content.decode(response.charset))

        # With change/delete permissions, the selection checkboxes and bulk action buttons appear
        self.add_permissions("virtualization.change_vminterface", "virtualization.delete_vminterface")
        response = self.client.get(virtual_machine.get_absolute_url())
        self.assertBodyContains(response, 'title="Toggle all"')
        for url in bulk_urls:
            self.assertBodyContains(response, url)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_local_config_context_schema_validation_pass(self):
        """
        Given a config context schema
        And a vm with local context that conforms to that schema
        Assert that the local context passes schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "string"}}}
        )
        self.add_permissions("virtualization.add_virtualmachine")

        form_data = self.form_data.copy()
        form_data["local_config_context_schema"] = schema.pk
        form_data["local_config_context_data"] = '{"foo": "bar"}'

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(self._get_queryset().get(name="Virtual Machine X").local_config_context_schema.pk, schema.pk)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_local_config_context_schema_validation_fails(self):
        """
        Given a config context schema
        And a vm with local context that *does not* conform to that schema
        Assert that the local context fails schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "integer"}}}
        )
        self.add_permissions("virtualization.add_virtualmachine")

        form_data = self.form_data.copy()
        form_data["local_config_context_schema"] = schema.pk
        form_data["local_config_context_data"] = '{"foo": "bar"}'

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 200)
        self.assertEqual(self._get_queryset().filter(name="Virtual Machine X").count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sort_by_ip_address(self):
        # Assert https://github.com/nautobot/nautobot/issues/3503 is fixed.
        self.add_permissions("virtualization.view_virtualmachine")
        url = self._get_url("list") + "?sort=primary_ip"
        response = self.client.get(url, headers={"HX-Request": "true"})
        self.assertBodyContains(response, "Virtual Machine 1")
        self.assertBodyContains(response, "Virtual Machine 2")
        self.assertBodyContains(response, "Virtual Machine 3")

    def test_virtual_machine_primary_ip_choices_exclude_ips_without_view_permission(self):
        """Only viewable interface and NAT IPs are offered as primary IP choices."""
        virtual_machine = VirtualMachine.objects.get(name="Virtual Machine 1")
        vm_interface = VMInterface.objects.create(
            virtual_machine=virtual_machine,
            name="Interface 1",
            status=Status.objects.get_for_model(VMInterface).first(),
        )
        namespace = Namespace.objects.create(name="Primary IP Permissions Namespace")
        prefix_status = Status.objects.get_for_model(Prefix).first()
        ip_status = Status.objects.get_for_model(IPAddress).first()
        Prefix.objects.create(prefix="10.0.0.0/24", namespace=namespace, status=prefix_status)
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=prefix_status)
        visible_ip4, hidden_ip4, visible_ip6, hidden_ip6 = (
            IPAddress.objects.create(address=address, namespace=namespace, status=ip_status)
            for address in ("10.0.0.1/24", "10.0.0.2/24", "2001:db8::1/64", "2001:db8::2/64")
        )
        vm_interface.add_ip_addresses([visible_ip4, hidden_ip4, visible_ip6, hidden_ip6])
        visible_nat = IPAddress.objects.create(
            address="10.0.0.3/24", namespace=namespace, status=ip_status, nat_inside=hidden_ip4
        )
        hidden_nat = IPAddress.objects.create(
            address="10.0.0.4/24", namespace=namespace, status=ip_status, nat_inside=visible_ip4
        )
        self.add_permissions("virtualization.change_virtualmachine")
        self.add_permissions(
            "ipam.view_ipaddress",
            constraints={"pk__in": [str(ip.pk) for ip in (visible_ip4, visible_ip6, visible_nat)]},
        )

        response = self.client.get(self._get_url("edit", virtual_machine))
        for ip in (visible_ip4, visible_ip6, visible_nat):
            self.assertBodyContains(response, f'value="{ip.pk}"')
        body = extract_page_body(response.content.decode(response.charset))
        for ip in (hidden_ip4, hidden_ip6, hidden_nat):
            self.assertNotIn(str(ip.pk), body)
            self.assertNotIn(str(ip.address), body)


class VMInterfaceTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = VMInterface

    @classmethod
    def setUpTestData(cls):
        location_type = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        location = Location.objects.create(name="Location 1", location_type=location_type, status=location_status)
        devicerole = Role.objects.get_for_model(VirtualMachine).first()
        clustertype = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(name="Cluster 1", cluster_type=clustertype, location=location)
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        VirtualMachine.objects.all().delete()
        virtualmachines = (
            VirtualMachine.objects.create(name="Virtual Machine 1", cluster=cluster, role=devicerole, status=vm_status),
            VirtualMachine.objects.create(name="Virtual Machine 2", cluster=cluster, role=devicerole, status=vm_status),
        )
        vrf = VRF.objects.first()
        vrf.virtual_machines.set([virtualmachines[0].pk, virtualmachines[1].pk])
        vrf.save()
        statuses = Status.objects.get_for_model(VMInterface)
        status = statuses.first()
        role = Role.objects.get_for_model(VMInterface).first()
        interfaces = (
            VMInterface.objects.create(
                virtual_machine=virtualmachines[0], name="Interface 1", status=status, role=role
            ),
            VMInterface.objects.create(virtual_machine=virtualmachines[0], name="Interface 2", status=status),
            VMInterface.objects.create(
                virtual_machine=virtualmachines[0], name="Interface 3", status=status, role=role
            ),
            VMInterface.objects.create(virtual_machine=virtualmachines[1], name="BRIDGE", status=status),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = interfaces[:3]
        cls.selected_objects_parent_name = virtualmachines[0].name

        vlan_status = Status.objects.get_for_model(VLAN).first()
        vlan_group = VLANGroup.objects.create(name="Test VLAN Group", location=location)
        vlans = (
            VLAN.objects.create(vid=1, name="VLAN1", location=location, status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(vid=101, name="VLAN101", location=location, status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(vid=102, name="VLAN102", location=location, status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(vid=103, name="VLAN103", location=location, status=vlan_status, vlan_group=vlan_group),
        )

        obj_type = ContentType.objects.get_for_model(VMInterface)
        cf = CustomField.objects.create(label="Custom Field 1", type="text")
        cf.save()
        cf.content_types.set([obj_type])

        cls.form_data = {
            "virtual_machine": virtualmachines[0].pk,
            "name": "Interface X",
            "status": status.pk,
            "enabled": False,
            "bridge": interfaces[3].pk,
            "mac_address": EUI("01-02-03-04-05-06"),
            "mtu": 2000,
            "description": "New description",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "tagged_vlans": [v.pk for v in vlans[1:4]],
            "custom_field_1": "Custom Field Data",
            "tags": [t.pk for t in Tag.objects.get_for_model(VMInterface)],
            "vrf": vrf.pk,
        }

        cls.bulk_create_data = {
            "virtual_machine": virtualmachines[1].pk,
            "name_pattern": "Interface [4-6]",
            "enabled": False,
            "bridge": interfaces[3].pk,
            "status": status.pk,
            "mac_address": EUI("01-02-03-04-05-06"),
            "mtu": 2000,
            "description": "New description",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "tagged_vlans": [v.pk for v in vlans[1:4]],
            "custom_field_1": "Custom Field Data",
            "tags": [t.pk for t in Tag.objects.get_for_model(VMInterface)],
            "vrf": vrf.pk,
        }

        cls.bulk_add_data = {
            "virtual_machine": virtualmachines[1].pk,
            "name_pattern": "Interface [4-6]",
            "enabled": True,
            "status": status.pk,
            "mtu": 1500,
            "description": "New Description",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "custom_field_1": "Custom field data",
            "tags": [],
            "role": role.pk,
        }

        cls.bulk_edit_data = {
            "enabled": False,
            "mtu": 2000,
            "status": status.pk,
            "role": role.pk,
            "description": "New description",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "tagged_vlans": [v.pk for v in vlans[1:4]],
            "cf_custom_field_1": "New Custom Field Data",
            "vrf": vrf.pk,
        }

    def _edit_object_test_setup(self):
        test_instance = self._get_queryset().first()
        self.update_data = {
            "name": test_instance.name,
            "virtual_machine": test_instance.virtual_machine.pk,
            "status": test_instance.status.pk,
            "label": "new test label",
            "description": "new test description",
        }

    # VMInterfaceCreateForm has no `label_pattern` field, so the base label-pattern
    # scenarios do not apply. The invalid-create case is surfaced via mtu range
    # validation; the invalid-component case is surfaced via the unique-together
    # check by reusing an existing VMInterface name on the parent VM.
    expected_invalid_create_form_field = "mtu"
    expected_invalid_component_form_field = "__all__"
    expected_invalid_component_form_error = "VM interface with this Virtual machine and Name already exists"

    def get_invalid_bulk_create_data(self):
        data = self.bulk_create_data.copy()
        data["mtu"] = 100000
        return data

    def get_invalid_component_bulk_create_data(self):
        data = self.bulk_create_data.copy()
        data["name_pattern"] = "BRIDGE"
        return data

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_detail_view_includes_untagged_and_tagged_vlans_in_vlan_table(self):
        """
        Cover both branches of VMInterfaceUIViewSet.get_extra_context:
          - `if instance.untagged_vlan_id is not None:` body
          - `for vlan in instance.tagged_vlans.restrict(...)...:` body
        """
        interface = VMInterface.objects.filter(virtual_machine__name="Virtual Machine 1").first()

        # Use VLANs created in setUpTestData at "Location 1" so the
        # `tagged_vlans` location-match validation passes.
        location_vlans = VLAN.objects.filter(location__name="Location 1")
        untagged = location_vlans.get(name="VLAN1")
        tagged = location_vlans.get(name="VLAN101")

        interface.mode = InterfaceModeChoices.MODE_TAGGED
        interface.untagged_vlan = untagged
        interface.save()
        interface.tagged_vlans.set([tagged])

        response = self.client.get(interface.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, untagged.name)
        self.assertBodyContains(response, tagged.name)

    def test_detail_view_vlan_table_restricts_untagged_vlan(self):
        """The untagged VLAN is omitted from the VLAN table when the user lacks view permission on it."""
        interface = VMInterface.objects.filter(virtual_machine__name="Virtual Machine 1").first()
        location_vlans = VLAN.objects.filter(location__name="Location 1")
        untagged = location_vlans.get(name="VLAN1")
        tagged = location_vlans.get(name="VLAN101")

        interface.mode = InterfaceModeChoices.MODE_TAGGED
        interface.untagged_vlan = untagged
        interface.save()
        interface.tagged_vlans.set([tagged])

        self.add_permissions("virtualization.view_vminterface")
        self.add_permissions("ipam.view_vlan", constraints={"pk": str(tagged.pk)})

        response = self.client.get(interface.get_absolute_url())
        self.assertHttpStatus(response, 200)
        vlan_table_pks = [row.record.pk for row in response.context["vlan_table"].rows]
        self.assertEqual(vlan_table_pks, [tagged.pk])

    def test_bulk_create_propagates_multiselect_extras(self):
        """Multi-select "extras" set on the bulk-create form persist on every created component.

        `ComponentCreateViewMixin` borrows the extras fields onto the create form, so each per-instance
        model form is re-bound from `create_form.cleaned_data` (which holds model instances/QuerySets rather
        than raw POST strings). This verifies that round-trip for the tricky multi-select model fields --
        a many-to-many relationship and `dynamic_groups` (which uses `to_field_name="name"`) -- plus a
        single-value custom field.
        """
        self.add_permissions("virtualization.add_vminterface", "extras.add_staticgroupassociation")
        vm = VirtualMachine.objects.first()
        status = Status.objects.get_for_model(VMInterface).first()
        vmi_ct = ContentType.objects.get_for_model(VMInterface)

        custom_field = CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_TEXT, label="VMI Owner")
        custom_field.content_types.set([vmi_ct])
        dynamic_group = DynamicGroup.objects.create(
            content_type=vmi_ct, name="Static VMI Group", group_type=DynamicGroupTypeChoices.TYPE_STATIC
        )
        relationship = Relationship(
            label="VMI Peers",
            key="vmi_peers",
            type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
            source_type=vmi_ct,
            destination_type=vmi_ct,
        )
        relationship.validated_save()
        peer = VMInterface.objects.create(virtual_machine=vm, name="Peer Interface", status=status)

        data = {
            "virtual_machine": vm.pk,
            "name_pattern": "Extras Interface [1-2]",
            "status": status.pk,
            f"cf_{custom_field.key}": "netops",
            "dynamic_groups": [dynamic_group.name],  # DynamicModelMultipleChoiceField uses to_field_name="name"
            f"cr_{relationship.key}__destination": [peer.pk],
            "_create": True,
        }
        response = self.client.post(reverse("virtualization:vminterface_add"), data)
        self.assertIn(response.status_code, (302, 303))

        created = VMInterface.objects.filter(name__in=["Extras Interface 1", "Extras Interface 2"])
        self.assertEqual(created.count(), 2)
        for interface in created:
            self.assertEqual(interface._custom_field_data.get(custom_field.key), "netops")
            self.assertTrue(dynamic_group.members.filter(pk=interface.pk).exists())
            self.assertTrue(
                RelationshipAssociation.objects.filter(
                    relationship=relationship, source_id=interface.pk, destination_id=peer.pk
                ).exists()
            )
