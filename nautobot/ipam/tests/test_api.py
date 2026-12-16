from concurrent.futures.thread import ThreadPoolExecutor
import json
from random import shuffle
from unittest import skip
import uuid

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Count
from django.urls import reverse
from rest_framework import status

from nautobot.core.testing import APITestCase, APIViewTestCases, disable_warnings
from nautobot.core.testing.api import APITransactionTestCase
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
    VirtualDeviceContext,
)
from nautobot.extras.models import CustomField, Role, Status, Tag
from nautobot.ipam import choices
from nautobot.ipam.models import (
    IPAddress,
    IPAddressRange,
    IPAddressToInterface,
    Namespace,
    Prefix,
    PrefixLocationAssignment,
    RIR,
    RouteTarget,
    Service,
    VLAN,
    VLANGroup,
    VLANLocationAssignment,
    VRF,
    VRFDeviceAssignment,
    VRFPrefixAssignment,
)
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface


class AppTest(APITestCase):
    def test_root(self):
        url = reverse("ipam-api:api-root")
        response = self.client.get(f"{url}?format=api", **self.header)

        self.assertEqual(response.status_code, 200)


class NamespaceTest(APIViewTestCases.APIViewTestCase):
    model = Namespace

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.first()
        tenant = Tenant.objects.first()
        cls.create_data = [
            {
                "name": "Purple Monkey Namespace 1",
                "description": "A namespace with a tenant and location.",
                "location": location.pk,
                "tenant": tenant.pk,
            },
            {
                "name": "Purple Monkey Namespace 2",
                "description": "A namespace with a tenant and no location.",
                "tenant": tenant.pk,
            },
            {
                "name": "Purple Monkey Namespace 3",
                "description": "A namespace with no tenant but with a location.",
                "location": location.pk,
            },
            {
                "name": "Purple Monkey Namespace 4",
                "description": "A namespace with no tenant and no location.",
            },
        ]
        cls.bulk_update_data = {
            "description": "A perfectly new description.",
        }

    def get_deletable_object_pks(self):
        namespaces = [
            Namespace.objects.create(name="Deletable Namespace 1"),
            Namespace.objects.create(name="Deletable Namespace 2"),
            Namespace.objects.create(name="Deletable Namespace 3"),
        ]
        return [ns.pk for ns in namespaces]


class VRFTest(APIViewTestCases.APIViewTestCase):
    model = VRF

    @classmethod
    def setUpTestData(cls):
        namespace = Namespace.objects.first()
        vrf_statuses = Status.objects.get_for_model(VRF)

        cls.create_data = [
            {
                "namespace": namespace.pk,
                "name": "VRF 4",
                "rd": "65000:4",
                "status": vrf_statuses.first().pk,
            },
            {
                "namespace": namespace.pk,
                "name": "VRF 5",
                "rd": "65000:5",
            },
            {
                "name": "VRF 6",
                "rd": "65000:6",
                "status": vrf_statuses.last().pk,
            },
        ]
        cls.bulk_update_data = {
            "description": "New description",
            "status": vrf_statuses.last().pk,
        }


class VRFDeviceAssignmentTest(APIViewTestCases.APIViewTestCase):
    model = VRFDeviceAssignment

    @classmethod
    def setUpTestData(cls):
        cls.vrfs = (
            VRF.objects.create(name="Test VRF 1", rd="65000:1", namespace=Namespace.objects.first()),
            VRF.objects.create(name="Test VRF 2", rd="65000:2", namespace=Namespace.objects.first()),
            VRF.objects.create(name="Test VRF 3", rd="65000:3", namespace=Namespace.objects.first()),
            VRF.objects.create(name="Test VRF 4", rd="65000:4", namespace=Namespace.objects.first()),
            VRF.objects.create(name="Test VRF 5", rd="65000:5", namespace=Namespace.objects.first()),
        )
        cls.devices = Device.objects.all()
        cls.vdcs = VirtualDeviceContext.objects.all()
        locations = Location.objects.filter(location_type__name="Campus")
        cluster_type = ClusterType.objects.create(name="Test Cluster Type")
        clusters = (
            Cluster.objects.create(name="Cluster 1", cluster_type=cluster_type, location=locations[0]),
            Cluster.objects.create(name="Cluster 2", cluster_type=cluster_type, location=locations[1]),
            Cluster.objects.create(name="Cluster 3", cluster_type=cluster_type, location=locations[2]),
        )
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        vm_role = Role.objects.get_for_model(VirtualMachine).first()

        cls.test_vm = VirtualMachine.objects.create(
            cluster=clusters[0],
            name="VM 1",
            role=vm_role,
            status=vm_status,
        )
        VRFDeviceAssignment.objects.create(
            vrf=cls.vrfs[0],
            device=cls.devices[0],
            rd="65000:1",
        )
        VRFDeviceAssignment.objects.create(
            vrf=cls.vrfs[0],
            device=cls.devices[1],
            rd="65000:2",
        )
        VRFDeviceAssignment.objects.create(
            vrf=cls.vrfs[0],
            virtual_machine=cls.test_vm,
            rd="65000:3",
        )
        VRFDeviceAssignment.objects.create(
            vrf=cls.vrfs[1],
            virtual_machine=cls.test_vm,
            rd="65000:4",
        )

        cls.update_data = {
            "name": "VRFDeviceAssignment 2",
            "rd": "65000:7",
        }

        cls.create_data = [
            {
                "vrf": cls.vrfs[2].pk,
                "device": cls.devices[4].pk,
                "rd": "65000:7",
            },
            {
                "vrf": cls.vrfs[3].pk,
                "virtual_machine": cls.test_vm.pk,
                "rd": "65000:8",
            },
            {
                "vrf": cls.vrfs[4].pk,
                "device": cls.devices[6].pk,
                "name": "VRFDeviceAssignment 3",
                "rd": "65000:9",
            },
            {
                "vrf": cls.vrfs[4].pk,
                "virtual_device_context": cls.vdcs[1].pk,
            },
        ]
        cls.bulk_update_data = {
            "rd": "65000:7",
        }

    def test_creating_invalid_vrf_device_assignments(self):
        # Add object-level permission
        self.add_permissions(
            "ipam.add_vrfdeviceassignment",
            "dcim.view_device",
            "dcim.view_virtualdevicecontext",
            "ipam.view_vrf",
            "virtualization.view_virtualmachine",
        )
        existing_vrf_device = VRFDeviceAssignment.objects.filter(device__isnull=False).first()
        existing_vrf_vm = VRFDeviceAssignment.objects.filter(virtual_machine__isnull=False).first()
        existing_vrf_vdc = VRFDeviceAssignment.objects.filter(virtual_device_context__isnull=False).first()
        duplicate_create_data = [
            {
                "vrf": existing_vrf_device.vrf.pk,
                "device": existing_vrf_device.device.pk,
                "rd": "65000:6",
            },
            {
                "vrf": existing_vrf_vm.vrf.pk,
                "virtual_machine": existing_vrf_vm.virtual_machine.pk,
                "rd": "65000:6",
            },
            {
                "vrf": existing_vrf_vdc.vrf.pk,
                "virtual_device_context": existing_vrf_vdc.virtual_device_context.pk,
                "rd": "65000:6",
            },
        ]
        expected_responses = [
            "The fields device, vrf must make a unique set.",
            "The fields virtual_machine, vrf must make a unique set.",
            "The fields virtual_device_context, vrf must make a unique set.",
        ]
        for i, data in enumerate(duplicate_create_data):
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertContains(response, expected_responses[i], status_code=status.HTTP_400_BAD_REQUEST)

        # Test VRFDeviceAssignment model clean() code paths
        vrf = VRF.objects.create(name="New VRF ", namespace=Namespace.objects.first())
        invalid_create_data = [
            {
                "vrf": vrf.pk,
                "device": self.devices[6].pk,
                "virtual_machine": self.test_vm.pk,
            },
            {
                "vrf": vrf.pk,
                "device": self.devices[7].pk,
                "virtual_device_context": self.vdcs[2].pk,
            },
            {
                "vrf": vrf.pk,
                "virtual_machine": self.test_vm.pk,
                "virtual_device_context": self.vdcs[3].pk,
            },
            {
                "vrf": vrf.pk,
                "name": "VRFDeviceAssignment 5",
                "rd": "65000:6",
            },
        ]
        expected_responses = [
            "A VRFDeviceAssignment entry cannot be associated with both a device and a virtual machine.",
            "A VRFDeviceAssignment entry cannot be associated with both a device and a virtual device context.",
            "A VRFDeviceAssignment entry cannot be associated with both a virtual machine and a virtual device context.",
            "A VRFDeviceAssignment entry must be associated with a device, a virtual machine, or a virtual device context.",
        ]
        for i, data in enumerate(invalid_create_data):
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertContains(response, expected_responses[i], status_code=status.HTTP_400_BAD_REQUEST)


class VRFPrefixAssignmentTest(APIViewTestCases.APIViewTestCase):
    model = VRFPrefixAssignment

    @classmethod
    def setUpTestData(cls):
        cls.namespace = (
            Namespace.objects.annotate(prefixes_count=Count("prefixes")).filter(prefixes_count__gte=3).first()
        )
        cls.vrfs = (
            VRF.objects.create(name="TEST VRF 1", namespace=cls.namespace),
            VRF.objects.create(name="TEST VRF 2", namespace=cls.namespace),
        )
        cls.prefixes = Prefix.objects.filter(namespace=cls.namespace)

        cls.create_data = [
            {
                "vrf": cls.vrfs[0].pk,
                "prefix": cls.prefixes.first().pk,
            },
            {
                "vrf": cls.vrfs[0].pk,
                "prefix": cls.prefixes.last().pk,
            },
            {
                "vrf": cls.vrfs[1].pk,
                "prefix": cls.prefixes.first().pk,
            },
        ]

    def test_creating_invalid_vrf_prefix_assignments(self):
        duplicate_create_data = {
            "vrf": VRFPrefixAssignment.objects.first().vrf.pk,
            "prefix": VRFPrefixAssignment.objects.first().prefix.pk,
        }
        wrong_namespace_create_data = {
            "vrf": self.vrfs[0].pk,
            "prefix": Prefix.objects.exclude(namespace=self.namespace)[0].pk,
        }
        missing_field_create_data = {
            "vrf": self.vrfs[0].pk,
            "prefix": None,
        }
        self.add_permissions("ipam.add_vrfprefixassignment", "ipam.view_prefix", "ipam.view_vrf")
        response = self.client.post(self._get_list_url(), duplicate_create_data, format="json", **self.header)
        self.assertContains(
            response, "The fields vrf, prefix must make a unique set.", status_code=status.HTTP_400_BAD_REQUEST
        )
        response = self.client.post(self._get_list_url(), wrong_namespace_create_data, format="json", **self.header)
        self.assertContains(response, "must be in same namespace as", status_code=status.HTTP_400_BAD_REQUEST)
        response = self.client.post(self._get_list_url(), missing_field_create_data, format="json", **self.header)
        self.assertContains(response, "This field may not be null.", status_code=status.HTTP_400_BAD_REQUEST)


class RouteTargetTest(APIViewTestCases.APIViewTestCase):
    model = RouteTarget
    create_data = [
        {
            "name": "65000:1004",
        },
        {
            "name": "65000:1005",
        },
        {
            "name": "65000:1006",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }


class RIRTest(APIViewTestCases.APIViewTestCase):
    model = RIR
    create_data = [
        {
            "name": "RIR 4",
        },
        {
            "name": "RIR 5",
        },
        {
            "name": "RIR 6",
        },
        {
            "name": "RIR 7",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }

    def get_deletable_object(self):
        return RIR.objects.create(name="DELETE ME")

    def get_deletable_object_pks(self):
        RIRs = [
            RIR.objects.create(name="Deletable RIR 1"),
            RIR.objects.create(name="Deletable RIR 2"),
            RIR.objects.create(name="Deletable RIR 3"),
        ]
        return [rir.pk for rir in RIRs]


class PrefixTest(APIViewTestCases.APIViewTestCase):
    model = Prefix
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        rir = RIR.objects.filter(is_private=False).first()
        cls.namespace = Namespace.objects.first()
        cls.statuses = Status.objects.get_for_model(Prefix)
        cls.status = cls.statuses[0]
        cls.locations = Location.objects.get_for_model(Prefix)
        cls.custom_field = CustomField.objects.create(key="prefixcf", label="Prefix Custom Field", type="text")
        cls.custom_field.content_types.add(ContentType.objects.get_for_model(Prefix))
        cls.create_data = [
            {
                "prefix": "192.168.4.0/24",
                "network": "192.168.4.0",  # not required, but possible to specify
                "broadcast": "192.168.4.255",  # not required, but possible to specify
                "status": cls.status.pk,
                "rir": rir.pk,
                "type": choices.PrefixTypeChoices.TYPE_POOL,
                "namespace": cls.namespace.pk,
            },
            {
                "prefix": "2001:db8:abcd:12::/80",
                "status": cls.status.pk,
                "rir": rir.pk,
                "type": choices.PrefixTypeChoices.TYPE_NETWORK,
                "namespace": cls.namespace.pk,
                "custom_fields": {"prefixcf": "hello world"},
            },
            {
                "prefix": "192.168.6.0/24",
                "status": cls.status.pk,
            },
        ]
        cls.bulk_update_data = {
            "description": "New description",
            "status": cls.statuses[0].pk,
        }
        cls.choices_fields = ["type"]

        # Generic `test_update_object()` will grab and update the first Prefix
        first_pfx = Prefix.objects.first()
        cls.update_data = cls.create_data[0].copy()
        cls.update_data["namespace"] = first_pfx.namespace.pk  # can't change network and namespace in the same update

    def test_legacy_api_behavior(self):
        """
        Tests for the 2.0/2.1 REST API of Prefixes.
        """
        self.add_permissions(
            "dcim.view_location",
            "ipam.view_prefix",
            "ipam.add_prefix",
            "ipam.change_prefix",
            "ipam.view_ipaddress",
            "ipam.view_namespace",
            "ipam.view_rir",
            "extras.view_status",
        )

        with self.subTest("valid GET"):
            prefix = Prefix.objects.annotate(location_count=Count("locations")).filter(location_count=1).first()
            self.assertIsNotNone(prefix)
            url = reverse("ipam-api:prefix-detail", kwargs={"pk": prefix.pk})
            response = self.client.get(f"{url}?api_version=2.1", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["location"]["id"], prefix.location.pk)

        with self.subTest("invalid GET"):
            prefix = Prefix.objects.annotate(location_count=Count("locations")).filter(location_count__gt=1).first()
            self.assertIsNotNone(prefix)
            url = reverse("ipam-api:prefix-detail", kwargs={"pk": prefix.pk})
            response = self.client.get(f"{url}?api_version=2.1", **self.header)
            self.assertHttpStatus(response, status.HTTP_412_PRECONDITION_FAILED)
            self.assertEqual(
                str(response.data["detail"]),
                "This object has multiple Locations and so cannot be represented in the 2.0 or 2.1 REST API. "
                "Please correct the data or use a later API version.",
            )

        with self.subTest("valid POST"):
            url = reverse("ipam-api:prefix-list")
            data = {**self.create_data[0]}
            data["location"] = self.locations[0].pk
            response = self.client.post(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertTrue(Prefix.objects.filter(pk=response.data["id"]).exists())

        with self.subTest("valid PATCH"):
            prefix = Prefix.objects.annotate(locations_count=Count("locations")).filter(locations_count=1).first()
            self.assertIsNotNone(prefix)
            url = reverse("ipam-api:prefix-detail", kwargs={"pk": prefix.pk})
            data = {"location": self.locations[0].pk}
            response = self.client.patch(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["location"]["id"], data["location"])

        with self.subTest("invalid PATCH"):
            prefix = Prefix.objects.annotate(locations_count=Count("locations")).filter(locations_count__gt=1).first()
            url = reverse("ipam-api:prefix-detail", kwargs={"pk": prefix.pk})
            data = {**self.create_data[0]}
            data["location"] = self.locations[0].pk
            response = self.client.patch(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_412_PRECONDITION_FAILED)
            self.assertEqual(
                str(response.data["detail"]),
                "This object has multiple Locations and so cannot be represented in the 2.0 or 2.1 REST API. "
                "Please correct the data or use a later API version.",
            )

    def test_list_available_prefixes(self):
        """
        Test retrieval of all available prefixes within a parent prefix.
        """
        prefix = (
            Prefix.objects.filter(ip_version=6)
            .filter(prefix_length__lt=128)
            .exclude(type=choices.PrefixTypeChoices.TYPE_CONTAINER)
            .first()
        )
        if prefix is None:
            self.fail("Suitable prefix fixture not found")
        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix")

        # Retrieve all available IPs
        response = self.client.get(url, **self.header)
        available_prefixes = prefix.get_available_prefixes().iter_cidrs()
        for i, p in enumerate(response.data):
            self.assertEqual(p["prefix"], str(available_prefixes[i]))

    def test_prefix_display_value(self):
        """
        Test that the `display` field is correctly populated.
        """
        url = reverse("ipam-api:prefix-list")
        # ipam.view_namespace is required in addition to ipam.view_prefix because the namespace is a
        # related object traversed at depth=1; without permission to view it, it would be downgraded to
        # its brief {id, object_type, url} representation (which lacks the "name" field checked below).
        self.add_permissions("ipam.view_prefix", "ipam.view_namespace")

        response = self.client.get(f"{url}?depth=1", **self.header)
        for p in response.data["results"]:
            self.assertEqual(p["display"], f"{p['prefix']}: {p['namespace']['name']}")

    def test_create_single_available_prefix(self):
        """
        Test retrieval of the first available prefix within a parent prefix.
        """
        # Find prefix with no child prefixes and large enough to create 4 child prefixes
        for instance in Prefix.objects.filter(children__isnull=True):
            if instance.prefix.size > 2:
                prefix = instance
                break
        else:
            self.fail("Suitable prefix fixture not found")
        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.add_prefix", "ipam.view_namespace", "extras.view_status", "extras.add_customfield")

        # Create four available prefixes with individual requests
        child_prefix_length = prefix.prefix_length + 2
        prefixes_to_be_created = list(prefix.prefix.subnet(child_prefix_length))
        for i in range(4):
            data = {
                "prefix_length": child_prefix_length,
                "status": self.status.pk,
                "description": f"Test Prefix {i + 1}",
                "custom_fields": {"prefixcf": f"value {i + 1}"},
            }
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertEqual(response.data["prefix"], str(prefixes_to_be_created[i]))
            self.assertEqual(str(response.data["namespace"]["url"]), self.absolute_api_url(prefix.namespace))
            self.assertEqual(response.data["description"], data["description"])
            self.assertIn("custom_fields", response.data)
            self.assertIn("prefixcf", response.data["custom_fields"])
            self.assertEqual(response.data["custom_fields"]["prefixcf"], data["custom_fields"]["prefixcf"])

        # Try to create one more prefix, and expect a HTTP 204 response.
        # This feels wrong to me (shouldn't it be a 4xx or 5xx?) but it's how the API has historically behaved.
        response = self.client.post(
            url, {"prefix_length": child_prefix_length, "status": self.status.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

        # Invalid data does trigger a HTTP 400 response.
        response = self.client.post(
            url, {"prefix_length": "hello", "status": self.status.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("prefix_length", response.data)
        self.assertEqual(response.data["prefix_length"], "This field must be an integer.")

    def test_create_multiple_available_prefixes(self):
        """
        Test the creation of available prefixes within a parent prefix.
        """
        # Find prefix with no child prefixes and large enough to create 4 child prefixes
        for instance in Prefix.objects.filter(children__isnull=True):
            if instance.prefix.size > 2:
                prefix = instance
                break
        else:
            self.fail("Suitable prefix fixture not found")

        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self.add_permissions(
            "ipam.view_prefix", "ipam.add_prefix", "extras.view_status", "extras.add_customfield", "ipam.view_namespace"
        )

        # Try to create five prefixes (only four are available)
        child_prefix_length = prefix.prefix_length + 2
        data = [
            {
                "prefix_length": child_prefix_length,
                "description": "Test Prefix 1",
                "status": self.status.pk,
                "custom_fields": {"prefixcf": "value 1"},
            },
            {
                "prefix_length": child_prefix_length,
                "description": "Test Prefix 2",
                "status": self.status.pk,
            },
            {
                "prefix_length": child_prefix_length,
                "description": "Test Prefix 3",
                "status": self.status.pk,
            },
            {
                "prefix_length": child_prefix_length,
                "description": "Test Prefix 4",
                "status": self.status.pk,
            },
            {
                "prefix_length": child_prefix_length,
                "description": "Test Prefix 5",
                "status": self.status.pk,
            },
        ]
        response = self.client.post(url, data, format="json", **self.header)
        # This feels wrong to me (shouldn't it be a 4xx or 5xx?) but it's how the API has historically behaved.
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

        # Verify that no prefixes were created (the entire prefix is still available)
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["prefix"], prefix.cidr_str)

        # Create four prefixes in a single request
        response = self.client.post(url, data[:4], format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 4)
        self.assertIn("custom_fields", response.data[0])
        self.assertIn("prefixcf", response.data[0]["custom_fields"])
        self.assertEqual("value 1", response.data[0]["custom_fields"]["prefixcf"])

    def test_create_available_prefixes_with_permissions_constraint(self):
        # Prepare prefix and permissions
        prefix = Prefix.objects.create(
            prefix="10.2.3.0/24",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
            description="This is the Prefix created for whole network.",
        )
        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_namespace", "extras.view_status")
        self.add_permissions(
            "ipam.add_prefix", constraints={"description__startswith": "This is the Prefix created for"}
        )

        # Test invalid request
        data = {
            "prefix_length": 26,
            "status": self.status.pk,
        }
        invalid_data_list = [
            data,
            {**data, "description": ""},
            {**data, "description": "Some description"},
            {**data, "description": "Some description. This is the IP created for"},
        ]

        for invalid_data in invalid_data_list:
            with self.subTest(case=invalid_data):
                response = self.client.post(url, invalid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn("detail", response.data)
                self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

                # Verify that no prefixes were created (the entire prefix is still available)
                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(len(response.data), 1)
                self.assertEqual(response.data[0]["prefix"], prefix.cidr_str)

        # Test valid request
        valid_data = {
            "prefix_length": 26,
            "status": self.status.pk,
            "description": "This is the Prefix created for my local network",
        }
        response = self.client.post(url, valid_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["prefix"], "10.2.3.0/26")

        # Verify that prefix is created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(response.data[0]["prefix"], "10.2.3.64/26")
        self.assertEqual(response.data[1]["prefix"], "10.2.3.128/25")

    def test_create_multiple_available_prefixes_with_permissions_constraint(self):
        # Prepare prefix and permissions
        prefix = Prefix.objects.create(
            prefix="10.2.3.0/24",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
            description="This is the Prefix created for whole network.",
        )
        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_namespace", "extras.view_status")
        self.add_permissions(
            "ipam.add_prefix",
            constraints={"description__startswith": "This is the Prefix created for"},
        )

        # Test invalid request
        data = [
            {
                "prefix_length": 26,
                "status": self.status.pk,
                "description": "This is the Prefix created for my local network",
            },
            {
                "prefix_length": 26,
                "status": self.status.pk,
            },
        ]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        self.assertIn("detail", response.data)
        self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

        # Verify that no prefixes were created (the entire prefix is still available)
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["prefix"], prefix.cidr_str)

        # Test valid request
        data = [
            {
                "prefix_length": 26,
                "status": self.status.pk,
                "description": "This is the Prefix created for my local network",
            },
            {
                "prefix_length": 26,
                "status": self.status.pk,
                "description": "This is the Prefix created for my guest house network",
            },
        ]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(response.data[0]["prefix"], "10.2.3.0/26")
        self.assertEqual(response.data[1]["prefix"], "10.2.3.64/26")

        # Verify that prefixes were created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["prefix"], "10.2.3.128/25")

    def test_list_available_ips(self):
        """
        Test retrieval of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")

        # Retrieve all available IPs
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 8)  # 8 because prefix.type = pool

        # Change the prefix to not be a pool and try again
        prefix.type = choices.PrefixTypeChoices.TYPE_NETWORK
        prefix.save()
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 6)  # 8 - 2 because prefix.type = network

    def test_ipv4_prefix_list_available_ips_with_limit(self):
        """
        Test retrieval with a limit of all available IP addresses within a parent IPv4 prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        limit = 2
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)

    def test_ipv6_prefix_list_available_ips_with_limit(self):
        """
        Test retrieval with a limit of all available IP addresses within a parent IPv6 prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        limit = 100
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)

    def test_range_parameters_validation(self):
        """
        Test detection of incorrect range_start or range_end parameters.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")

        range_start = "fdffZabcdZfffZfc01"  #  purposefully incorrect parameter
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start},
        )
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("detail", response.data)

        range_end = "fdffZabcdZfffZfcff"  #  purposefully incorrect parameter
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_end": range_end},
        )
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("detail", response.data)

    def test_list_available_ips_with_range_start(self):
        """
        Test retrieval with range_start parameter of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "192.0.3.2"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 6)  # because prefix type = pool
        self.assertIn("address", response.data[0])
        self.assertIn("192.0.3.2/29", response.data[0]["address"])

    def test_list_available_ips_with_range_start_ipv6(self):
        """
        Test retrieval with range_start parameter of all available IPv6 addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "fdff:abcd:ffff:ffff:ffff:ffff:ffff:fff0"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 16)
        self.assertIn("address", response.data[0])
        self.assertIn("fdff:abcd:ffff:ffff:ffff:ffff:ffff:fff0/54", response.data[0]["address"])

    def test_list_available_ips_with_range_end(self):
        """
        Test retrieval with range_end parameter of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_end = "192.0.3.5"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_end": range_end},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 6)  # because prefix type = pool
        self.assertIn("address", response.data[-1])
        self.assertIn("192.0.3.5/29", response.data[-1]["address"])

    def test_list_available_ips_with_range_end_ipv6(self):
        """
        Test retrieval with range_end parameter of all available IPv6 addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_end = "fdff:abcd:ffff:fc00::000f"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_end": range_end},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 16)  # because prefix type = pool
        self.assertIn("address", response.data[-1])
        self.assertIn("fdff:abcd:ffff:fc00::f/54", response.data[-1]["address"])

    def test_list_available_ips_with_range_start_and_end(self):
        """
        Test retrieval with range_end parameter of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "192.0.3.2"
        range_end = "192.0.3.5"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "range_end": range_end},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 4)
        self.assertIn("address", response.data[0])
        self.assertIn("address", response.data[-1])
        self.assertIn("192.0.3.2/29", response.data[0]["address"])
        self.assertIn("192.0.3.5/29", response.data[-1]["address"])

    def test_list_available_ips_with_range_start_and_end_ipv6(self):
        """
        Test retrieval with range_end parameter of all available IPv6 addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "fdff:abcd:ffff:fcff::"
        range_end = "fdff:abcd:ffff:fcff::f"
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "range_end": range_end},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 16)
        self.assertIn("address", response.data[0])
        self.assertIn("address", response.data[-1])
        self.assertIn("fdff:abcd:ffff:fcff::/54", response.data[0]["address"])
        self.assertIn("fdff:abcd:ffff:fcff::f/54", response.data[-1]["address"])

    def test_list_available_ips_with_range_start_and_limit(self):
        """
        Test retrieval with range_start and limit of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "192.0.3.2"
        limit = 2
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)
        self.assertIn("address", response.data[0])
        self.assertIn("192.0.3.2/29", response.data[0]["address"])

    def test_list_available_ips_with_range_start_and_limit_ipv6(self):
        """
        Test retrieval with range_start and limit of all available IPv6 addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "fdff:abcd:ffff:ffff:ffff:ffff:ffff:fff0"
        limit = 2
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)
        self.assertIn("fdff:abcd:ffff:ffff:ffff:ffff:ffff:fff0/54", response.data[0]["address"])

    def test_list_available_ips_with_range_start_range_end_and_limit(self):
        """
        Test retrieval with range_start, range_end and limit of all available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "192.0.3.2"
        range_end = "192.0.3.5"
        limit = 2
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "range_end": range_end, "limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)
        self.assertIn("address", response.data[0])
        self.assertIn("address", response.data[-1])
        self.assertIn("192.0.3.2/29", response.data[0]["address"])
        self.assertIn("192.0.3.3/29", response.data[-1]["address"])  # .3 is the next one

    def test_list_available_ips_with_range_start_range_end_and_limit_ipv6(self):
        """
        Test retrieval with range_start, range_end and limit of all available IPv6 addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="fdff:abcd:ffff:fc00::/54",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")
        range_start = "fdff:abcd:ffff:fcff::"
        range_end = "fdff:abcd:ffff:fcff::f"
        limit = 2
        url = self.add_query_params_to_url(
            url=reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            query_dict={"range_start": range_start, "range_end": range_end, "limit": limit},
        )
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), limit)
        self.assertIn("address", response.data[0])
        self.assertIn("address", response.data[-1])
        self.assertIn("fdff:abcd:ffff:fcff::/54", response.data[0]["address"])
        self.assertIn("fdff:abcd:ffff:fcff::1/54", response.data[-1]["address"])

    def test_list_available_ips_calculate_child_ips(self):
        """
        Test retrieval of all available IP addresses when child IP's exists.
        """
        ip_status = Status.objects.get_for_model(IPAddress).first()
        prefix = Prefix.objects.create(
            prefix="192.0.3.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        Prefix.objects.create(
            prefix="192.0.3.0/30",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        IPAddress.objects.create(
            address="192.0.3.1/30",
            status=ip_status,
            namespace=self.namespace,
        )

        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress")

        # Retrieve all available IPs
        response = self.client.get(url, **self.header)
        self.assertEqual(len(response.data), 7)  # 7 because prefix.type = pool got 8 IP's minus one children IP

    def test_create_single_available_ip_calculate_child_ips(self):
        """
        Test creating a single IP when child IP's exists.
        """
        ip_status = Status.objects.get_for_model(IPAddress).first()
        prefix = Prefix.objects.create(
            prefix="192.0.4.0/31",
            namespace=self.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            status=self.status,
        )
        Prefix.objects.create(
            prefix="192.0.4.0/32",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )
        IPAddress.objects.create(
            address="192.0.4.0/32",
            status=ip_status,
            namespace=self.namespace,
        )
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.add_ipaddress", "ipam.view_namespace", "extras.view_status")

        data = {
            "status": self.status.pk,
        }

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["parent"]["url"]), self.absolute_api_url(prefix))

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

    def test_create_single_available_ip(self):
        """
        Test creating single IP will return 204 No content when pool is fully filled.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            namespace=self.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            status=self.status,
        )
        cf = CustomField.objects.create(key="ipcf", label="IP Custom Field", type="text")
        cf.content_types.add(ContentType.objects.get_for_model(IPAddress))
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_namespace", "ipam.add_ipaddress", "extras.view_status")

        # Create all six available IPs with individual requests
        for i in range(1, 7):
            data = {
                "description": f"Test IP {i}",
                "status": self.status.pk,
                "custom_fields": {"ipcf": f"value {i}"},
            }
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertEqual(str(response.data["parent"]["url"]), self.absolute_api_url(prefix))
            self.assertEqual(response.data["description"], data["description"])
            self.assertIn("custom_fields", response.data)
            self.assertIn("ipcf", response.data["custom_fields"])
            self.assertEqual(f"value {i}", response.data["custom_fields"]["ipcf"])

        # Try to create one more IP
        response = self.client.post(url, {"status": self.status.pk}, format="json", **self.header)
        # This feels wrong to me (shouldn't it be a 4xx or 5xx?) but it's how the API has historically behaved.
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

    def test_create_single_available_ip_with_range_start(self):
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            namespace=self.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.view_namespace", "ipam.add_ipaddress", "extras.view_status")

        range_start = "192.0.2.3"
        url = self.add_query_params_to_url(
            reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            {"range_start": range_start},
        )
        # Create available IPs with range start
        for i in range(1, 5):
            data = {
                "description": f"Test IP {i}",
                "status": self.status.pk,
            }
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertEqual(str(response.data["parent"]["url"]), self.absolute_api_url(prefix))
            self.assertEqual(response.data["description"], data["description"])

        # Next creation request with range start should be denied
        response = self.client.post(url, {"status": self.status.pk}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

    def test_create_multiple_available_ips(self):
        """
        Test the creation of available IP addresses within a parent prefix.
        """
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            namespace=self.namespace,
            status=self.status,
        )
        cf = CustomField.objects.create(key="ipcf", label="IP Custom Field", type="text")
        cf.content_types.add(ContentType.objects.get_for_model(IPAddress))
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions(
            "ipam.view_prefix",
            "ipam.add_ipaddress",
            "ipam.view_namespace",
            "extras.view_customfield",
            "extras.view_status",
        )

        # Try to create seven IPs (only six are available)
        data = [
            {"description": f"Test IP {i}", "status": self.status.pk, "custom_fields": {"ipcf": str(i)}}
            for i in range(1, 8)
        ]  # 7 IPs
        response = self.client.post(url, data, format="json", **self.header)
        # This feels wrong to me (shouldn't it be a 4xx or 5xx?) but it's how the API has historically behaved.
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

        # Create all six available IPs in a single request
        data = data[:6]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 6)
        self.assertIn("custom_fields", response.data[0])
        self.assertIn("ipcf", response.data[0]["custom_fields"])
        self.assertEqual("1", response.data[0]["custom_fields"]["ipcf"])

    def test_create_multiple_available_ips_with_range_start(self):
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            namespace=self.namespace,
            status=self.status,
        )
        self.add_permissions("ipam.view_prefix", "ipam.add_ipaddress", "ipam.view_namespace", "extras.view_status")

        range_start = "192.0.2.3"
        url = self.add_query_params_to_url(
            reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk}),
            {"range_start": range_start},
        )
        # create all 5 available IPs in a single request
        data = [
            {"description": f"Test IP {i}", "status": self.status.pk, "custom_fields": {"ipcf": str(i)}}
            for i in range(1, 5)
        ]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 4)
        # next attempt with only one IP requested should fail (prefix space exhausted)
        data = data[0]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)

    def test_create_available_ips_with_permissions_constraint(self):
        # Prepare prefix and permissions
        prefix = Prefix.objects.create(
            prefix="192.168.0.0/30",
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            namespace=self.namespace,
            status=self.status,
            description="This is the Prefix created for whole network.",
        )
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress", "ipam.view_namespace", "extras.view_status")
        self.add_permissions(
            "ipam.add_ipaddress", constraints={"description__startswith": "This is the IP created for"}
        )

        # Test invalid request
        data = {
            "status": self.status.pk,
        }
        invalid_data_list = [
            data,
            {**data, "description": ""},
            {**data, "description": "Some description"},
            {**data, "description": "Some description. This is the IP created for"},
        ]

        for invalid_data in invalid_data_list:
            with self.subTest(case=invalid_data):
                response = self.client.post(url, invalid_data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn("detail", response.data)
                self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

                # Verify that no IPs were created (the entire prefix pool is still available)
                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(len(response.data), 2)

        # Test valid request
        valid_data = {
            "status": self.status.pk,
            "description": "This is the IP created for my private laptop",
        }
        response = self.client.post(url, valid_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["address"], "192.168.0.1/30")

        # Verify that IP is created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["address"], "192.168.0.2/30")

    def test_create_multiple_available_ips_with_permissions_constraint(self):
        # Prepare prefix and permissions
        prefix = Prefix.objects.create(
            prefix="192.168.0.0/30",
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
            namespace=self.namespace,
            status=self.status,
            description="This is a Prefix created for whole network.",
        )
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self.add_permissions("ipam.view_prefix", "ipam.view_ipaddress", "ipam.view_namespace", "extras.view_status")
        self.add_permissions(
            "ipam.add_ipaddress", constraints={"description__startswith": "This is the IP created for"}
        )

        # Test invalid request
        data = [
            {
                "status": self.status.pk,
            },
            {
                "status": self.status.pk,
                "description": "This is an IP created for my private laptop",
            },
        ]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        self.assertIn("detail", response.data)
        self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

        # Verify that no IPs were created (the entire prefix pool is still available)
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 2)

        # Test valid request
        valid_data = [
            {
                "status": self.status.pk,
                "description": "This is the IP created for my private laptop",
            },
            {
                "status": self.status.pk,
                "description": "This is the IP created for my gaming laptop",
            },
        ]
        response = self.client.post(url, valid_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(response.data[0]["address"], "192.168.0.1/30")
        self.assertEqual(response.data[1]["address"], "192.168.0.2/30")

        # Verify that IPs are created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 0)

    def test_prefix_type_filter(self):
        url = reverse("ipam-api:prefix-list")
        self.add_permissions("ipam.view_prefix")

        test_cases = {
            "ic": "WOR",
            "isw": "NET",
            "iew": "WORK",
            "ie": "NETWORK",
        }

        for type_filter_lookup, type_filter_value in test_cases.items():
            with self.subTest(render_as=type_filter_lookup):
                response = self.client.get(f"{url}?type__{type_filter_lookup}={type_filter_value}", **self.header)

                # Assert that the prefixes returned match the type filter
                self.assertEqual(response.status_code, 200)
                for result in response.data["results"]:
                    self.assertEqual(result["type"]["value"], "network")


class PrefixLocationAssignmentTest(APIViewTestCases.APIViewTestCase):
    model = PrefixLocationAssignment

    @classmethod
    def setUpTestData(cls):
        cls.prefixes = Prefix.objects.all()
        cls.locations = Location.objects.filter(location_type__content_types=ContentType.objects.get_for_model(Prefix))

        # Guarantees that at-least 3 locations do not have this prefix
        for location in cls.locations[:3]:
            location.prefixes.remove(cls.prefixes[0])
        for location in cls.locations[3:6]:
            location.prefixes.remove(cls.prefixes[1])
        locations_without_prefix_0 = cls.locations.exclude(prefixes__in=[cls.prefixes[0]])
        locations_without_prefix_1 = cls.locations.exclude(prefixes__in=[cls.prefixes[1]])

        cls.create_data = [
            {
                "prefix": cls.prefixes[0].pk,
                "location": locations_without_prefix_0[0].pk,
            },
            {
                "prefix": cls.prefixes[0].pk,
                "location": locations_without_prefix_0[1].pk,
            },
            {
                "prefix": cls.prefixes[1].pk,
                "location": locations_without_prefix_1[0].pk,
            },
            {
                "prefix": cls.prefixes[1].pk,
                "location": locations_without_prefix_1[1].pk,
            },
        ]


class ParallelPrefixTest(APITransactionTestCase):
    """
    Adapted from https://github.com/netbox-community/netbox/pull/3726
    """

    def setUp(self):
        super().setUp()
        self.namespace = Namespace.objects.create(name="Turtles", description="All the way down.")
        self.status = Status.objects.get_for_model(Prefix).first()

    def test_create_multiple_available_prefixes_parallel(self):
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/28",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )

        # 5 Prefixes
        requests = [
            {
                "prefix_length": 30,
                "description": f"Test Prefix {i}",
                "namespace": self.namespace.pk,
                "status": self.status.pk,
            }
            for i in range(1, 6)
        ]
        url = reverse("ipam-api:prefix-available-prefixes", kwargs={"pk": prefix.pk})
        self._do_parallel_requests(url, requests)

        prefixes = [str(o) for o in Prefix.objects.filter(prefix_length=30).all()]
        self.assertEqual(len(prefixes), len(set(prefixes)), "Duplicate prefixes should not exist")

    def test_create_multiple_available_ips_parallel(self):
        prefix = Prefix.objects.create(
            prefix="192.0.2.0/29",
            type=choices.PrefixTypeChoices.TYPE_POOL,
            namespace=self.namespace,
            status=self.status,
        )

        # 8 IPs
        requests = [
            {"description": f"Test IP {i}", "namespace": self.namespace.pk, "status": self.status.pk}
            for i in range(1, 9)
        ]
        url = reverse("ipam-api:prefix-available-ips", kwargs={"pk": prefix.pk})
        self._do_parallel_requests(url, requests)
        ips = [str(o) for o in IPAddress.objects.filter().all()]
        self.assertEqual(len(ips), len(set(ips)), "Duplicate IPs should not exist")

    def _do_parallel_requests(self, url, requests):
        # Randomize request order, such that test run more closely simulates
        # a real calling pattern.
        shuffle(requests)
        with ThreadPoolExecutor(max_workers=len(requests)) as executor:
            futures = []
            for req in requests:
                futures.append(executor.submit(self._threaded_post, url, req))

    def _threaded_post(self, url, data):
        try:
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        finally:
            # Django will use a separate DB connection for each thread, but will not
            # automatically close connections, it must be done here.
            connection.close()


class IPAddressTest(APIViewTestCases.APIViewTestCase):
    model = IPAddress

    choices_fields = ["type"]

    @classmethod
    def setUpTestData(cls):
        cls.statuses = Status.objects.get_for_model(IPAddress)
        cls.namespace = Namespace.objects.first()
        pfx_status = Status.objects.get_for_model(Prefix).first()
        parent4 = Prefix.objects.create(prefix="192.168.0.0/24", status=pfx_status, namespace=cls.namespace)
        parent6 = Prefix.objects.create(prefix="2001:db8:abcd:12::/64", status=pfx_status, namespace=cls.namespace)

        # Generic `test_update_object()` will grab the first object, so we're aligning this
        # update_data with that to make sure that it has a valid parent.
        first_ip = IPAddress.objects.first()
        cls.update_data = {
            "address": str(first_ip),
            "namespace": first_ip.namespace.pk,
            "status": cls.statuses[0].pk,
        }

        # Intermix `namespace` and `parent` arguments for create to assert either will work.
        cls.create_data = [
            {
                "address": "192.168.0.4/24",
                "namespace": cls.namespace.pk,
                "status": cls.statuses[0].pk,
            },
            {
                "address": "2001:db8:abcd:12::20/128",
                "parent": parent6.pk,
                "status": cls.statuses[0].pk,
            },
            {
                "address": "192.168.0.6/24",
                "parent": parent4.pk,
                "status": cls.statuses[0].pk,
            },
        ]
        cls.bulk_update_data = {
            "description": "New description",
            "status": cls.statuses[1].pk,
        }

    def test_create_requires_parent_or_namespace(self):
        """Test that missing parent/namespace fields result in an error."""
        self.add_permissions("ipam.add_ipaddress", "extras.view_status")
        data = {
            "address": "192.168.0.10/32",
            "status": self.statuses[0].pk,
        }
        response = self.client.post(
            self._get_list_url(),
            data,
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("__all__", response.data)

    def test_create_invalid_address(self):
        """Pass various invalid inputs and confirm they are rejected cleanly."""
        self.add_permissions("ipam.add_ipaddress")

        for bad_address in ("", "192.168.0.0.100/24", "192.168.0.0/35", "2001:db8:1:2:3:4:5:6:7:8/64"):
            response = self.client.post(
                self._get_list_url(),
                {"address": bad_address, "status": self.statuses[0].pk, "namespace": self.namespace.pk},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIn("address", response.data)

    def test_create_multiple_outside_nat_success(self):
        """Validate NAT inside address can tie to multiple NAT outside addresses."""
        # Create the two outside NAT IP Addresses tied back to the single inside NAT address
        self.add_permissions("ipam.add_ipaddress", "ipam.view_ipaddress", "ipam.view_namespace", "extras.view_status")
        nat_inside = IPAddress.objects.filter(nat_outside_list__isnull=True).first()
        # Create NAT outside with above address IP as inside NAT
        ip1 = self.client.post(
            self._get_list_url(),
            {
                "address": "192.168.0.19/24",
                "nat_inside": nat_inside.pk,
                "status": self.statuses[0].pk,
                "namespace": self.namespace.pk,
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(ip1, status.HTTP_201_CREATED)
        ip2 = self.client.post(
            self._get_list_url(),
            {
                "address": "192.168.0.20/24",
                "nat_inside": nat_inside.pk,
                "status": self.statuses[0].pk,
                "namespace": self.namespace.pk,
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(ip2, status.HTTP_201_CREATED)

        response = self.client.get(
            self._get_detail_url(nat_inside) + "?depth=1&exclude_m2m=false",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["nat_outside_list"][0]["address"], "192.168.0.19/24")
        self.assertEqual(response.data["nat_outside_list"][1]["address"], "192.168.0.20/24")

    def test_creating_ipaddress_with_an_invalid_parent(self):
        self.add_permissions(
            "ipam.add_ipaddress", "extras.view_status", "ipam.view_prefix", "ipam.view_ipaddress", "ipam.view_namespace"
        )
        prefixes = (
            Prefix.objects.create(prefix="10.0.0.0/8", status=self.statuses[0], namespace=self.namespace),
            Prefix.objects.create(prefix="192.168.0.0/25", status=self.statuses[0], namespace=self.namespace),
        )
        nat_inside = IPAddress.objects.filter(nat_outside_list__isnull=True).first()
        data = {
            "address": "192.168.0.10/32",
            "nat_inside": nat_inside.pk,
            "status": self.statuses[0].pk,
            "namespace": self.namespace.pk,
            "parent": prefixes[0].pk,
        }

        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        expected_err_msg = (
            f"{prefixes[0]} cannot be assigned as the parent of {data['address']}. "
            f" In namespace {self.namespace}, the expected parent would be {prefixes[1]}."
        )
        self.assertEqual(response.data["parent"], [expected_err_msg])

    def test_namespace_is_readable(self):
        self.add_permissions("ipam.view_ipaddress")
        ip_address = IPAddress.objects.first()

        response = self.client.get(self._get_detail_url(ip_address), **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["namespace"]["id"], ip_address.parent.namespace.pk)

    def test_update_namespace_moves_ip_address(self):
        self.add_permissions("ipam.change_ipaddress", "ipam.view_namespace")
        ip_address = IPAddress.objects.first()
        namespace = Namespace.objects.create(name="Destination Namespace")
        prefix = Prefix.objects.create(
            prefix=ip_address.parent.prefix, namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )

        response = self.client.patch(
            self._get_detail_url(ip_address), {"namespace": namespace.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["namespace"]["id"], namespace.pk)
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.parent, prefix)

    def test_update_namespace_rejects_parent_from_another_namespace(self):
        self.add_permissions("ipam.change_ipaddress", "ipam.view_namespace", "ipam.view_prefix")
        ip_address = IPAddress.objects.first()
        original_parent = ip_address.parent
        namespace = Namespace.objects.create(name="Destination Namespace")
        Prefix.objects.create(
            prefix=original_parent.prefix, namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )

        response = self.client.patch(
            self._get_detail_url(ip_address),
            {"namespace": namespace.pk, "parent": original_parent.pk},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("parent", response.data)
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.parent, original_parent)


class IPAddressToInterfaceTest(APIViewTestCases.APIViewTestCase):
    model = IPAddressToInterface
    update_data = {"is_destination": True, "is_preferred": True}
    bulk_update_data = {"is_default": True, "is_source": True}

    @classmethod
    def setUpTestData(cls):
        ip_addresses = list(IPAddress.objects.all()[:6])
        location = Location.objects.get_for_model(Device).first()
        devicetype = DeviceType.objects.first()
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        device = Device.objects.create(
            name="Device 1",
            location=location,
            device_type=devicetype,
            role=devicerole,
            status=devicestatus,
        )
        int_status = Status.objects.get_for_model(Interface).first()
        int_role = Role.objects.get_for_model(Interface).first()
        int_type = InterfaceTypeChoices.TYPE_1GE_FIXED
        interfaces = [
            Interface.objects.create(device=device, name="eth0", status=int_status, role=int_role, type=int_type),
            Interface.objects.create(device=device, name="eth1", status=int_status, type=int_type),
            Interface.objects.create(device=device, name="eth2", status=int_status, role=int_role, type=int_type),
            Interface.objects.create(device=device, name="eth3", status=int_status, type=int_type),
        ]

        clustertype = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(cluster_type=clustertype, name="Cluster 1")
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        virtual_machine = (VirtualMachine.objects.create(name="Virtual Machine 1", cluster=cluster, status=vm_status),)
        vm_int_status = Status.objects.get_for_model(VMInterface).first()
        vm_int_role = Role.objects.get_for_model(VMInterface).first()
        vm_interfaces = [
            VMInterface.objects.create(
                virtual_machine=virtual_machine[0], name="veth0", status=vm_int_status, role=vm_int_role
            ),
            VMInterface.objects.create(virtual_machine=virtual_machine[0], name="veth1", status=vm_int_status),
        ]

        IPAddressToInterface.objects.create(ip_address=ip_addresses[0], interface=interfaces[0], vm_interface=None)
        IPAddressToInterface.objects.create(ip_address=ip_addresses[1], interface=interfaces[1], vm_interface=None)
        IPAddressToInterface.objects.create(ip_address=ip_addresses[2], interface=None, vm_interface=vm_interfaces[0])

        cls.create_data = [
            {
                "ip_address": ip_addresses[3].pk,
                "interface": interfaces[2].pk,
                "vm_interface": None,
            },
            {
                "ip_address": ip_addresses[4].pk,
                "interface": interfaces[3].pk,
                "vm_interface": None,
            },
            {
                "ip_address": ip_addresses[5].pk,
                "interface": None,
                "vm_interface": vm_interfaces[1].pk,
            },
        ]

    def test_changing_interface_is_rejected(self):
        assignment = IPAddressToInterface.objects.filter(interface__isnull=False).first()
        other_interface = Interface.objects.exclude(pk=assignment.interface_id).filter(device__name="Device 1").first()
        self.add_permissions("ipam.change_ipaddresstointerface", "dcim.view_interface")
        url = reverse("ipam-api:ipaddresstointerface-detail", kwargs={"pk": assignment.pk})

        response = self.client.patch(url, {"interface": other_interface.pk}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("interface", response.data)
        assignment.refresh_from_db()
        self.assertNotEqual(assignment.interface, other_interface)


class IPAddressRangeTest(APIViewTestCases.APIViewTestCase):
    model = IPAddressRange

    @classmethod
    def setUpTestData(cls):
        cls.statuses = Status.objects.get_for_model(IPAddressRange)
        cls.roles = Role.objects.get_for_model(IPAddressRange)
        cls.namespace = Namespace.objects.first()
        pfx_status = Status.objects.get_for_model(Prefix).first()
        cls.parent4 = Prefix.objects.create(
            prefix="192.168.50.0/24",
            status=pfx_status,
            namespace=cls.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )
        cls.parent4_b = Prefix.objects.create(
            prefix="192.168.51.0/24",
            status=pfx_status,
            namespace=cls.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )
        cls.parent6 = Prefix.objects.create(
            prefix="2001:db8:abcd:50::/64",
            status=pfx_status,
            namespace=cls.namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )

        first_range = IPAddressRange.objects.first()
        cls.update_data = {
            "start_address": str(first_range.start_address),
            "end_address": str(first_range.end_address),
            "namespace": first_range.namespace.pk,
            "status": cls.statuses[0].pk,
        }

        cls.create_data = [
            {
                # IPv4, with role + tags
                "start_address": "192.168.50.10",
                "end_address": "192.168.50.20",
                "namespace": cls.namespace.pk,
                "status": cls.statuses[0].pk,
                "role": cls.roles[0].pk,
                "tags": [t.pk for t in Tag.objects.get_for_model(IPAddressRange)[:2]],
            },
            {
                # IPv4, no role
                "start_address": "192.168.50.30",
                "end_address": "192.168.50.40",
                "namespace": cls.namespace.pk,
                "status": cls.statuses[0].pk,
            },
            {
                # IPv6, with role
                "start_address": "2001:db8:abcd:50::10",
                "end_address": "2001:db8:abcd:50::20",
                "namespace": cls.namespace.pk,
                "status": cls.statuses[0].pk,
                "role": cls.roles[0].pk,
            },
            {
                # IPv6
                "start_address": "2001:db8:abcd:50::100",
                "end_address": "2001:db8:abcd:50::200",
                "namespace": cls.namespace.pk,
                "status": cls.statuses[0].pk,
            },
        ]
        cls.bulk_update_data = {
            "description": "New description",
            "status": cls.statuses[1].pk,
        }

    def test_create_ipv6_range(self):
        """An IPv6 range resolves its parent and reports ip_version 6."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_namespace")
        data = {
            "start_address": "2001:db8:abcd:50::1000",
            "end_address": "2001:db8:abcd:50::2000",
            "namespace": self.namespace.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["ip_version"], 6)
        self.assertEqual(response.data["start_address"], "2001:db8:abcd:50::1000")

    def test_create_requires_parent_or_namespace(self):
        """Missing both parent and namespace results in a validation error."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status")
        data = {
            "start_address": "192.168.50.100",
            "end_address": "192.168.50.110",
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("__all__", response.data)

    def test_create_start_after_end_is_invalid(self):
        """start_address greater than end_address is rejected (both IPv4 and IPv6)."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status")
        for start, end, ns_parent in (
            ("192.168.50.200", "192.168.50.100", {"namespace": self.namespace.pk}),
            ("2001:db8:abcd:50::ff", "2001:db8:abcd:50::10", {"namespace": self.namespace.pk}),
        ):
            data = {"start_address": start, "end_address": end, "status": self.statuses[0].pk, **ns_parent}
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_create_invalid_address(self):
        """Malformed or masked addresses are rejected on the address fields."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status")
        for bad_start in ("", "not-an-ip", "192.168.50.10/24", "999.999.999.999", "2001:db8::/64"):
            data = {
                "start_address": bad_start,
                "end_address": "192.168.50.20",
                "namespace": self.namespace.pk,
                "status": self.statuses[0].pk,
            }
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIn("start_address", response.data)

    def test_create_mixed_ip_version_is_invalid(self):
        """start IPv4 + end IPv6 (or vice versa) is rejected."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_namespace")
        data = {
            "start_address": "192.168.50.10",
            "end_address": "2001:db8:abcd:50::20",
            "namespace": self.namespace.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_create_with_parent_only(self):
        """A range can be created by specifying parent directly, without namespace."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_prefix")
        data = {
            "start_address": "192.168.50.60",
            "end_address": "192.168.50.70",
            "parent": self.parent4.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        created = IPAddressRange.objects.get(pk=response.data["id"])
        self.assertEqual(created.parent, self.parent4)

    def test_create_no_parent_prefix_is_invalid(self):
        """Addresses with no containing Prefix in the namespace are rejected."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_namespace")
        data = {
            "start_address": "10.250.0.10",
            "end_address": "10.250.0.20",
            "namespace": self.namespace.pk,
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_create_with_parent_and_namespace_agreeing(self):
        """Supplying both parent and namespace that agree (parent is in that namespace) succeeds."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_prefix", "ipam.view_namespace")
        data = {
            "start_address": "192.168.50.80",
            "end_address": "192.168.50.90",
            "parent": self.parent4.pk,
            "namespace": self.namespace.pk,  # parent4 lives in this namespace
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        created = IPAddressRange.objects.get(pk=response.data["id"])
        self.assertEqual(created.parent, self.parent4)

    def test_create_with_parent_and_namespace_conflicting(self):
        """Supplying a parent that doesn't belong to the supplied namespace is rejected."""
        self.add_permissions("ipam.add_ipaddressrange", "extras.view_status", "ipam.view_prefix", "ipam.view_namespace")
        other_namespace = Namespace.objects.create(name="Other NS for conflict test")
        data = {
            "start_address": "192.168.50.92",
            "end_address": "192.168.50.95",
            "parent": self.parent4.pk,  # in self.namespace
            "namespace": other_namespace.pk,  # different namespace
            "status": self.statuses[0].pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_update_namespace_moves_ip_address_range(self):
        self.add_permissions("ipam.change_ipaddressrange", "ipam.view_namespace")
        ip_address_range = IPAddressRange.objects.first()
        namespace = Namespace.objects.create(name="Destination Namespace")
        prefix = Prefix.objects.create(
            prefix=ip_address_range.parent.prefix,
            namespace=namespace,
            status=Status.objects.get_for_model(Prefix).first(),
        )

        response = self.client.patch(
            self._get_detail_url(ip_address_range), {"namespace": namespace.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["namespace"]["id"], namespace.pk)
        ip_address_range.refresh_from_db()
        self.assertEqual(ip_address_range.parent, prefix)

    def test_ipv4_size_is_correct_under_256_octet_range(self):
        """Confirm IPV4 Size Is Calculated Correctly Under Simple Prefix."""
        self.add_permissions(
            "ipam.add_ipaddressrange",
            "ipam.view_ipaddressrange",
            "ipam.view_namespace",
            "extras.view_status",
        )

        ip_range = {
            "start_address": "192.168.50.10",
            "end_address": "192.168.50.20",
            "namespace": self.namespace.pk,
            "status": self.statuses[0].pk,
        }

        creation_response = self.client.post(self._get_list_url(), ip_range, format="json", **self.header)
        self.assertHttpStatus(creation_response, status.HTTP_201_CREATED)
        ip_range_id = creation_response.data["id"]

        url = f"{self._get_list_url()}?id={ip_range_id}"
        list_response = self.client.get(url, **self.header)
        self.assertHttpStatus(list_response, status.HTTP_200_OK)
        self.assertEqual(list_response.data["count"], 1)

        result = list_response.data["results"][0]
        self.assertEqual(result["size"], 11)

    def test_ipv4_size_is_correct_over_256_octet_range(self):
        """Confirm IPV6 Size Is Calculated Correctly On A Large Prefix"""
        self.add_permissions(
            "ipam.add_ipaddressrange",
            "ipam.view_ipaddressrange",
            "ipam.view_namespace",
            "extras.view_status",
        )

        size_namespace = Namespace.objects.create(name="IPv4 Size Test Namespace")
        Prefix.objects.create(
            prefix="10.0.0.0/16",
            status=Status.objects.get_for_model(Prefix).first(),
            namespace=size_namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )

        # Size == 1024
        ip_range = {
            "start_address": "10.0.1.0",
            "end_address": "10.0.4.255",
            "namespace": size_namespace.pk,
            "status": self.statuses[0].pk,
        }

        creation_response = self.client.post(self._get_list_url(), ip_range, format="json", **self.header)
        self.assertHttpStatus(creation_response, status.HTTP_201_CREATED)
        ip_range_id = creation_response.data["id"]

        url = f"{self._get_list_url()}?id={ip_range_id}"
        list_response = self.client.get(url, **self.header)
        self.assertHttpStatus(list_response, status.HTTP_200_OK)
        self.assertEqual(list_response.data["count"], 1)

        result = list_response.data["results"][0]
        self.assertEqual(result["size"], 1024)

    def test_ipv6_size_is_correct_under_final_hextet_range(self):
        """Confirm IPV6 Size Is Calculated Correctly Under Simple Prefix."""
        self.add_permissions(
            "ipam.add_ipaddressrange",
            "ipam.view_ipaddressrange",
            "ipam.view_namespace",
            "extras.view_status",
        )

        # Size == 65535
        ip_range = {
            "start_address": "2001:db8:abcd:50:0:0:0:1",
            "end_address": "2001:db8:abcd:50:0:0:0:ffff",
            "namespace": self.namespace.pk,
            "status": self.statuses[0].pk,
        }

        creation_response = self.client.post(self._get_list_url(), ip_range, format="json", **self.header)
        self.assertHttpStatus(creation_response, status.HTTP_201_CREATED)
        ip_range_id = creation_response.data["id"]

        url = f"{self._get_list_url()}?id={ip_range_id}"
        list_response = self.client.get(url, **self.header)
        self.assertHttpStatus(list_response, status.HTTP_200_OK)
        self.assertEqual(list_response.data["count"], 1)

        result = list_response.data["results"][0]
        self.assertEqual(result["size"], 65535)

    def test_ipv6_size_is_correct_over_final_hextet_range(self):
        """Confirm IPV6 Size Is Calculated Correctly On A Large Prefix Without
        Compression Notation
        """
        self.add_permissions(
            "ipam.add_ipaddressrange",
            "ipam.view_ipaddressrange",
            "ipam.view_namespace",
            "extras.view_status",
        )

        size_namespace = Namespace.objects.create(name="IPv6 Size Test Namespace")
        Prefix.objects.create(
            prefix="2001:db8:abcd::/48",
            status=Status.objects.get_for_model(Prefix).first(),
            namespace=size_namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )

        # Size == 131072
        ip_range = {
            "start_address": "2001:db8:abcd:0:0:0:0:1",
            "end_address": "2001:db8:abcd:0:0:0:2:0",
            "namespace": size_namespace.pk,
            "status": self.statuses[0].pk,
        }

        creation_response = self.client.post(self._get_list_url(), ip_range, format="json", **self.header)
        self.assertHttpStatus(creation_response, status.HTTP_201_CREATED)
        ip_range_id = creation_response.data["id"]

        url = f"{self._get_list_url()}?id={ip_range_id}"
        list_response = self.client.get(url, **self.header)
        self.assertHttpStatus(list_response, status.HTTP_200_OK)
        self.assertEqual(list_response.data["count"], 1)

        result = list_response.data["results"][0]
        self.assertEqual(result["size"], 131072)

    def test_ipv6_size_is_calculated_correctly_with_compression_notation(self):
        """Confirm IPV6 Size Is Calculated Correctly On A Large Prefix With
        Compression Notation
        """
        self.add_permissions(
            "ipam.add_ipaddressrange",
            "ipam.view_ipaddressrange",
            "ipam.view_namespace",
            "extras.view_status",
        )

        size_namespace = Namespace.objects.create(name="IPv6 Size Test Namespace")
        Prefix.objects.create(
            prefix="2001:db8:abcd::/48",
            status=Status.objects.get_for_model(Prefix).first(),
            namespace=size_namespace,
            type=choices.PrefixTypeChoices.TYPE_NETWORK,
        )

        ip_range = {
            "start_address": "2001:db8:abcd::1",
            "end_address": "2001:db8:abcd::2:0",
            "namespace": size_namespace.pk,
            "status": self.statuses[0].pk,
        }

        creation_response = self.client.post(self._get_list_url(), ip_range, format="json", **self.header)
        self.assertHttpStatus(creation_response, status.HTTP_201_CREATED)
        ip_range_id = creation_response.data["id"]

        url = f"{self._get_list_url()}?id={ip_range_id}"
        list_response = self.client.get(url, **self.header)
        self.assertHttpStatus(list_response, status.HTTP_200_OK)
        self.assertEqual(list_response.data["count"], 1)

        result = list_response.data["results"][0]
        self.assertEqual(result["size"], 131072)


class VLANGroupTest(APIViewTestCases.APIViewTestCase):
    model = VLANGroup
    create_data = [
        {
            "name": "VLAN Group 4",
        },
        {
            "name": "VLAN Group 5",
        },
        {
            "name": "VLAN Group 6",
        },
        {
            "name": "VLAN Group 7",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }

    @classmethod
    def setUpTestData(cls):
        cls.vlan_group = VLANGroup.objects.create(name="Test", range="5-10,15-20")
        cls.default_status = Status.objects.first()
        VLAN.objects.create(name="vlan_5", vid=5, status=cls.default_status, vlan_group=cls.vlan_group)
        VLAN.objects.create(name="vlan_10", vid=10, status=cls.default_status, vlan_group=cls.vlan_group)
        VLAN.objects.create(name="vlan_17", vid=17, status=cls.default_status, vlan_group=cls.vlan_group)
        cls.unused_vids = [6, 7, 8, 9, 15, 16, 18, 19, 20]

    def get_deletable_object(self):
        return VLANGroup.objects.create(name="DELETE ME")

    def get_deletable_object_pks(self):
        vlangroups = [
            VLANGroup.objects.create(name="DELETE ME"),
            VLANGroup.objects.create(name="ME TOO"),
            VLANGroup.objects.create(name="AND ME"),
        ]
        return [vg.pk for vg in vlangroups]

    def test_update_invalid_range(self):
        """An invalid range is a 400 Bad Request with an error on "range", not a 500 Server Error."""
        self.add_permissions("ipam.change_vlangroup")
        url = self._get_detail_url(self.vlan_group)
        for value in ("5-", "-5", "abc", "1,,2"):
            with self.subTest(value=value):
                response = self.client.patch(url, {"range": value}, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertIn("range", response.data)

    def test_list_available_vlans(self):
        """
        Test retrieval of all available VLAN IDs within a VLANGroup.
        """
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions("ipam.view_vlangroup", "ipam.view_vlan")

        # Retrieve all available VLAN IDs
        response = self.client.get(url, **self.header)

        self.assertEqual(response.data["results"], self.unused_vids)
        self.assertEqual(response.data["count"], len(self.unused_vids))

    def test_create_single_available_vlan(self):
        """
        Test creation of the first available VLAN within a VLANGroup.
        """
        cf = CustomField.objects.create(key="sor", label="Source of Record Field", type="text")
        cf.content_types.add(ContentType.objects.get_for_model(VLAN))
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "ipam.add_vlan",
            "extras.view_status",
            "extras.view_customfield",
        )

        # Create all nine available VLANs with individual requests
        for unused_vid in self.unused_vids:
            data = {
                "name": f"VLAN_{unused_vid}",
                "description": f"Test VLAN {unused_vid}",
                "status": self.default_status.pk,
                "custom_fields": {"sor": "Nautobot"},
            }
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertEqual(response.data["results"]["name"], data["name"])
            self.assertEqual(response.data["results"]["vid"], unused_vid)
            self.assertEqual(response.data["results"]["description"], data["description"])
            self.assertEqual(response.data["results"]["vlan_group"]["id"], self.vlan_group.pk)
            self.assertIn("custom_fields", response.data["results"])
            self.assertIn("sor", response.data["results"]["custom_fields"])
            self.assertEqual("Nautobot", response.data["results"]["custom_fields"]["sor"])

        # Try to create one more VLAN
        response = self.client.post(
            url, {"name": "UTILIZED_VLAN_GROUP", "status": self.default_status.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)
        self.assertIn(
            f"An insufficient number of VLANs are available within the VLANGroup {self.vlan_group}",
            response.data["detail"],
        )

    def test_create_multiple_available_vlans(self):
        """
        Test the creation of available VLANS within a VLANGroup.
        """
        cf = CustomField.objects.create(key="sor", label="Source of Record Field", type="text")
        cf.content_types.add(ContentType.objects.get_for_model(VLAN))
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "ipam.add_vlan",
            "extras.view_status",
        )

        # Try to create ten VLANs (only nine are available)
        data = [  # First nine VLANs
            {
                "name": f"VLAN_{unused_vid}",
                "description": f"Test VLAN {unused_vid}",
                "status": self.default_status.pk,
                "custom_fields": {"sor": "Nautobot"},
            }
            for unused_vid in self.unused_vids
        ]
        additional_vlan = [
            {
                "name": "VLAN_10",  # Out of range VLAN
                "description": "Test VLAN 10",
                "status": self.default_status.pk,
                "custom_fields": {"sor": "Nautobot"},
            }
        ]
        response = self.client.post(url, data + additional_vlan, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)

        # Create all nine available VLANs in a single request
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["results"]), 9)

        for i, vlan_data in enumerate(data):
            self.assertEqual(response.data["results"][i]["name"], vlan_data["name"])
            self.assertEqual(response.data["results"][i]["vid"], int(vlan_data["name"].replace("VLAN_", "")))
            self.assertEqual(response.data["results"][i]["description"], vlan_data["description"])
            self.assertEqual(response.data["results"][i]["vlan_group"]["id"], self.vlan_group.pk)
            self.assertIn("custom_fields", response.data["results"][i])
            self.assertIn("sor", response.data["results"][i]["custom_fields"])
            self.assertEqual("Nautobot", response.data["results"][i]["custom_fields"]["sor"])

    def test_create_multiple_explicit_vlans(self):
        """
        Test the creation of available VLANS within a VLANGroup requesting explicit VLAN IDs.
        """
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "ipam.add_vlan",
            "extras.view_status",
        )

        # Try to create VLANs with specified VLAN IDs. Also, explicitly (and redundantly) specify a VLAN Group.
        data = [
            {"name": "VLAN_6", "status": self.default_status.pk, "vid": 6},
            {"name": "VLAN_7", "status": self.default_status.pk, "vid": 7},
            {"name": "VLAN_8", "status": self.default_status.pk},
            {"name": "VLAN_9", "status": self.default_status.pk, "vid": 9, "vlan_group": self.vlan_group.pk},
            {"name": "VLAN_15", "status": self.default_status.pk},
            {"name": "VLAN_16", "status": self.default_status.pk, "vid": 16, "vlan_group": self.vlan_group.pk},
        ]

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["results"]), 6)

        for i, vlan_data in enumerate(data):
            self.assertEqual(response.data["results"][i]["name"], vlan_data["name"])
            self.assertEqual(response.data["results"][i]["vid"], int(vlan_data["name"].replace("VLAN_", "")))
            self.assertEqual(response.data["results"][i]["vlan_group"]["id"], self.vlan_group.pk)

    def test_create_invalid_vlans(self):
        """
        Test the creation of VLANs using invalid requests.
        """
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "ipam.add_vlan",
        )

        # Try to create VLANs using same vid
        data = [
            {"name": "VLAN_6", "status": self.default_status.pk, "vid": 6},
            {"name": "VLAN_7", "status": self.default_status.pk, "vid": 6},
            {"name": "VLAN_8", "status": self.default_status.pk},
        ]

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)
        self.assertEqual("VLAN 6 is not available within the VLANGroup.", response.data["detail"])

        # Try to create VLANs specifying other VLAN Group
        some_other_vlan_group = VLANGroup.objects.create(name="VLAN Group 100-200", range="100-200")
        data = [{"name": "VLAN_7", "status": self.default_status.pk, "vlan_group": some_other_vlan_group.pk}]

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)
        self.assertEqual(
            f"Invalid VLAN Group requested: {some_other_vlan_group}. Only VLAN Group {self.vlan_group} is permitted.",
            response.data["detail"],
        )
        invalid_id = uuid.uuid4()
        data[0]["vlan_group"] = invalid_id  # Invalid UUID
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertIn("detail", response.data)
        self.assertEqual(
            f"VLAN Group with pk {invalid_id} does not exist.",
            response.data["detail"],
        )

    def test_create_available_vlans_with_unviewable_vlan_group(self):
        """A requested VLAN Group the user may not view is reported as nonexistent, revealing nothing about it."""
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions("ipam.view_vlan", "ipam.add_vlan")
        self.add_permissions("ipam.view_vlangroup", constraints={"pk": self.vlan_group.pk})
        hidden_vlan_group = VLANGroup.objects.create(name="Hidden VLAN Group", range="100-200")
        data = [{"name": "VLAN_7", "status": self.default_status.pk, "vlan_group": hidden_vlan_group.pk}]

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertEqual(f"VLAN Group with pk {hidden_vlan_group.pk} does not exist.", response.data["detail"])

    def test_create_available_vlans_with_permissions_constraint(self):
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "extras.view_status",
        )
        self.add_permissions("ipam.add_vlan", constraints={"description__startswith": "This is the VLAN created for"})

        data = {"name": "VLAN_6", "status": self.default_status.pk, "vid": 6}
        invalid_data_list = [
            data,
            {**data, "description": ""},
            {**data, "description": "Some description"},
            {**data, "description": "Some description. This is the VLAN created for"},
        ]

        # Test invalid request
        for invalid_data in invalid_data_list:
            with self.subTest(case=invalid_data):
                response = self.client.post(url, data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn("detail", response.data)
                self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

                # Verify that no VLANs were created (number of VLANs is the same as on the beginning of the test)
                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(len(response.data["results"]), len(self.unused_vids))

        # Test valid request
        valid_data = {
            "name": "VLAN_6",
            "status": self.default_status.pk,
            "vid": 6,
            "description": "This is the VLAN created for home automation.",
        }
        response = self.client.post(url, valid_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["results"]["name"], valid_data["name"])

        # Verify that VLAN is created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(
            len(response.data["results"]), len(self.unused_vids) - 1
        )  # initial unsued vids minus one created

    def test_create_multiple_available_vlans_with_permissions_constraint(self):
        url = reverse("ipam-api:vlangroup-available-vlans", kwargs={"pk": self.vlan_group.pk})
        self.add_permissions(
            "ipam.view_vlangroup",
            "ipam.view_vlan",
            "extras.view_status",
        )
        self.add_permissions("ipam.add_vlan", constraints={"description__startswith": "This is the VLAN created for"})

        # Test invalid request
        data = [
            {"name": "VLAN_6", "status": self.default_status.pk},
            {"name": "VLAN_7", "status": self.default_status.pk},
            {"name": "VLAN_8", "status": self.default_status.pk},
        ]
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        self.assertIn("detail", response.data)
        self.assertEqual(response.data["detail"], "You do not have permission to perform this action.")

        # Verify that no VLANs were created (number of VLANs is the same as on the beginning of the test)
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data["results"]), len(self.unused_vids))

        # Test valid request
        valid_data = [
            {
                "name": "VLAN_6",
                "status": self.default_status.pk,
                "description": "This is the VLAN created for home automation.",
            },
            {
                "name": "VLAN_7",
                "status": self.default_status.pk,
                "description": "This is the VLAN created for IP cameras.",
            },
            {"name": "VLAN_8", "status": self.default_status.pk, "description": "This is the VLAN created for guests."},
        ]
        response = self.client.post(url, valid_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["results"]), 3)
        for i, vlan_data in enumerate(data):
            self.assertEqual(response.data["results"][i]["name"], vlan_data["name"])

        # Verify that VLANs are created
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(
            len(response.data["results"]), len(self.unused_vids) - 3
        )  # initial unsued vids minus three created


class VLANTest(APIViewTestCases.APIViewTestCase):
    model = VLAN
    choices_fields = []
    validation_excluded_fields = ["location"]

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(VLAN)
        vlan_groups = VLANGroup.objects.filter(location__isnull=False)[:2]
        cls.locations = Location.objects.filter(location_type__content_types=ContentType.objects.get_for_model(VLAN))

        cls.create_data = [
            {
                "vid": 4,
                "name": "VLAN 4 with a name much longer than 64 characters to verify that we increased the limit",
                "vlan_group": vlan_groups[0].pk,
                "status": statuses[0].pk,
            },
            {
                "vid": 5,
                "name": "VLAN 5",
                "vlan_group": vlan_groups[0].pk,
                "status": statuses[0].pk,
            },
            {
                "vid": 6,
                "name": "VLAN 6",
                "vlan_group": vlan_groups[0].pk,
                "status": statuses[0].pk,
                "location": cls.locations[3].pk,
            },
        ]
        cls.bulk_update_data = {
            "description": "New description",
            "status": statuses[1].pk,
        }

    def test_delete_vlan_with_prefix(self):
        """
        Attempt and fail to delete a VLAN with a Prefix assigned to it.
        """
        vlan = VLAN.objects.filter(prefixes__isnull=False).first()

        self.add_permissions("ipam.delete_vlan")
        url = reverse("ipam-api:vlan-detail", kwargs={"pk": vlan.pk})
        with disable_warnings("django.request"):
            response = self.client.delete(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_409_CONFLICT)

        content = json.loads(response.content.decode("utf-8"))
        self.assertIn("detail", content)
        self.assertTrue(content["detail"].startswith("Unable to delete object."))

    def test_vlan_2_1_api_version_response(self):
        """Assert location can be used in VLAN API create/retrieve."""

        self.add_permissions(
            "dcim.view_location",
            "ipam.view_vlan",
            "ipam.add_vlan",
            "ipam.change_vlan",
            "ipam.view_vlangroup",
            "extras.view_status",
        )
        with self.subTest("Assert GET"):
            vlan = VLAN.objects.annotate(locations_count=Count("locations")).filter(locations_count=1).first()
            url = reverse("ipam-api:vlan-detail", kwargs={"pk": vlan.pk})
            response = self.client.get(f"{url}?api_version=2.1", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["location"]["id"], vlan.location.pk)

        with self.subTest("Assert GET with multiple location"):
            vlan = VLAN.objects.annotate(locations_count=Count("locations")).filter(locations_count__gt=1).first()
            url = reverse("ipam-api:vlan-detail", kwargs={"pk": vlan.pk})
            response = self.client.get(f"{url}?api_version=2.1", **self.header)
            self.assertHttpStatus(response, status.HTTP_412_PRECONDITION_FAILED)
            self.assertEqual(
                str(response.data["detail"]),
                "This object has multiple Locations and so cannot be represented in the 2.0 or 2.1 REST API. "
                "Please correct the data or use a later API version.",
            )

        with self.subTest("Assert CREATE"):
            url = reverse("ipam-api:vlan-list")
            data = {**self.create_data[0]}
            data["location"] = self.locations[0].pk
            response = self.client.post(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertTrue(VLAN.objects.filter(pk=response.data["id"]).exists())

        with self.subTest("Assert UPDATE on multiple locations ERROR"):
            vlan = VLAN.objects.annotate(locations_count=Count("locations")).filter(locations_count__gt=1).first()
            url = reverse("ipam-api:vlan-detail", kwargs={"pk": vlan.pk})
            data = {**self.create_data[0]}
            data["vid"] = 19
            data["location"] = self.locations[0].pk
            data.pop("vlan_group")
            response = self.client.patch(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_412_PRECONDITION_FAILED)
            self.assertEqual(
                str(response.data["detail"]),
                "This object has multiple Locations and so cannot be represented in the 2.0 or 2.1 REST API. "
                "Please correct the data or use a later API version.",
            )

        with self.subTest("Assert UPDATE on single location"):
            vlan = VLAN.objects.annotate(locations_count=Count("locations")).filter(locations_count=1).first()
            url = reverse("ipam-api:vlan-detail", kwargs={"pk": vlan.pk})
            data = {"location": self.locations[0].pk}
            response = self.client.patch(f"{url}?api_version=2.1", data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["location"]["id"], data["location"])


class VLANLocationAssignmentTest(APIViewTestCases.APIViewTestCase):
    model = VLANLocationAssignment

    @classmethod
    def setUpTestData(cls):
        cls.vlans = VLAN.objects.filter(locations__isnull=False)
        cls.locations = Location.objects.filter(location_type__content_types=ContentType.objects.get_for_model(VLAN))
        # make sure there are 4 locations without vlans 1 and 2 for the create_data below
        for i in range(4):
            cls.locations[i].vlans.set([])
        locations_without_vlans = cls.locations.filter(vlans__isnull=True)

        cls.create_data = [
            {
                "vlan": cls.vlans[0].pk,
                "location": locations_without_vlans[0].pk,
            },
            {
                "vlan": cls.vlans[0].pk,
                "location": locations_without_vlans[1].pk,
            },
            {
                "vlan": cls.vlans[1].pk,
                "location": locations_without_vlans[2].pk,
            },
            {
                "vlan": cls.vlans[1].pk,
                "location": locations_without_vlans[3].pk,
            },
        ]


class ServiceTest(APIViewTestCases.APIViewTestCase):
    model = Service
    bulk_update_data = {
        "description": "New description",
    }
    choices_fields = ["protocol"]

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()

        devices = (
            Device.objects.create(
                name="Device 1",
                location=location,
                device_type=devicetype,
                role=devicerole,
                status=devicestatus,
            ),
            Device.objects.create(
                name="Device 2",
                location=location,
                device_type=devicetype,
                role=devicerole,
                status=devicestatus,
            ),
        )
        cls.devices = devices

        Service.objects.create(
            device=devices[0],
            name="Service 1",
            protocol=choices.ServiceProtocolChoices.PROTOCOL_TCP,
            ports=[1],
        )
        Service.objects.create(
            device=devices[0],
            name="Service 2",
            protocol=choices.ServiceProtocolChoices.PROTOCOL_TCP,
            ports=[2],
        )
        Service.objects.create(
            device=devices[0],
            name="Service 3",
            protocol=choices.ServiceProtocolChoices.PROTOCOL_TCP,
            ports=[3],
        )

        cls.create_data = [
            {
                "device": devices[1].pk,
                "name": "Service 4",
                "protocol": choices.ServiceProtocolChoices.PROTOCOL_TCP,
                "ports": [4],
            },
            {
                "device": devices[1].pk,
                "name": "Service 5",
                "protocol": choices.ServiceProtocolChoices.PROTOCOL_TCP,
                "ports": [5],
            },
            {
                "device": devices[1].pk,
                "name": "Service 6",
                "protocol": choices.ServiceProtocolChoices.PROTOCOL_TCP,
                "ports": [6],
            },
        ]

    def test_ports_regression(self):
        """
        Test that ports can be provided as str or int.

        Ref: https://github.com/nautobot/nautobot/issues/265
        """
        self.add_permissions("ipam.add_service", "dcim.view_device")
        url = reverse("ipam-api:service-list")
        device = self.devices[0]

        data = {
            "name": "http",
            "protocol": "tcp",
            "device": str(device.id),
            "ports": ["80"],
        }
        expected = [80]  # We'll test w/ this

        # Ports as string should be good.
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.json()["ports"], expected)

        # And do it again, but with ports as int.
        data["name"] = "http-1"
        data["ports"] = expected
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.json()["ports"], expected)

    # TODO: Unskip after resolving #2908, #2909
    @skip("DRF's built-in OrderingFilter triggering natural key attribute error in our base")
    def test_list_objects_ascending_ordered(self):
        pass

    @skip("DRF's built-in OrderingFilter triggering natural key attribute error in our base")
    def test_list_objects_descending_ordered(self):
        pass
