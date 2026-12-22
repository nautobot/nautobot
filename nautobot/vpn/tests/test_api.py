"""Unit tests for vpn."""

from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from django.urls import reverse
from rest_framework import status

from nautobot.core.constants import MAX_PAGE_SIZE_DEFAULT
from nautobot.core.testing.api import APITestCase, APIViewTestCases
from nautobot.dcim.models import Interface
from nautobot.extras.models import Status
from nautobot.ipam.models import VLAN, VLANGroup
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import VMInterface
from nautobot.vpn import choices, models
from nautobot.vpn.api.views import VPNGroupViewSet


class VPNProfileAPITest(APIViewTestCases.APIViewTestCase):
    """VPNProfile API tests."""

    # Removes 'crypt' because of encryption_algorithm field.
    VERBOTEN_STRINGS = (
        "password",
        "argon2",
        "bcrypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )
    model = models.VPNProfile
    choices_fields = ()

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "name": "test 1",
                "description": "test value",
                "keepalive_enabled": True,
                "keepalive_interval": 3,
                "keepalive_retries": 5,
                "nat_traversal": False,
                "extra_options": None,
            },
            {
                "name": "test 2",
                "description": "test value",
                "keepalive_enabled": True,
                "keepalive_interval": 15,
                "keepalive_retries": 3,
                "nat_traversal": False,
                "extra_options": None,
            },
            {
                "name": "test 3",
                "description": "test value",
                "keepalive_enabled": True,
                "keepalive_interval": 30,
                "keepalive_retries": 3,
                "nat_traversal": True,
                "extra_options": None,
            },
        ]

        cls.update_data = {
            "name": "test 1",
            "description": "updated value",
            "keepalive_enabled": True,
            "keepalive_interval": 60,
            "keepalive_retries": 3,
            "nat_traversal": False,
            "extra_options": None,
        }


class VPNPhase1PolicyAPITest(APIViewTestCases.APIViewTestCase):
    """VPNPhase1Policy API tests."""

    # Removes 'crypt' because of encryption_algorithm field.
    VERBOTEN_STRINGS = (
        "password",
        "argon2",
        "bcrypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )
    model = models.VPNPhase1Policy
    choices_fields = (
        "ike_version",
        "encryption_algorithm",
        "integrity_algorithm",
        "dh_group",
        "authentication_method",
    )

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "name": "test 1",
                "description": "test value",
                "ike_version": choices.IkeVersionChoices.ike_v2,
                "aggressive_mode": False,
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_128_cbc],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha1],
                "dh_group": [choices.DhGroupChoices.group5],
                "lifetime_seconds": 10,
                "lifetime_kb": None,
                "authentication_method": choices.AuthenticationMethodChoices.rsa,
            },
            {
                "name": "test 2",
                "description": "test value",
                "ike_version": choices.IkeVersionChoices.ike_v2,
                "aggressive_mode": False,
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_256_gcm],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha256],
                "dh_group": [choices.DhGroupChoices.group14],
                "lifetime_seconds": 10,
                "lifetime_kb": None,
                "authentication_method": choices.AuthenticationMethodChoices.ecdsa,
            },
            {
                "name": "test 3",
                "description": "test value",
                "ike_version": choices.IkeVersionChoices.ike_v2,
                "aggressive_mode": False,
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_192_cbc],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha512],
                "dh_group": [choices.DhGroupChoices.group21],
                "lifetime_seconds": 10,
                "lifetime_kb": None,
                "authentication_method": choices.AuthenticationMethodChoices.certificate,
            },
        ]

        cls.update_data = {
            "name": "test 1",
            "description": "updated value",
            "ike_version": choices.IkeVersionChoices.ike_v1,
            "lifetime_seconds": 5,
            "authentication_method": choices.AuthenticationMethodChoices.ecdsa,
        }


class VPNPhase2PolicyAPITest(APIViewTestCases.APIViewTestCase):
    """VPNPhase2Policy API tests."""

    # Removes 'crypt' because of encryption_algorithm field.
    VERBOTEN_STRINGS = (
        "password",
        "argon2",
        "bcrypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )
    model = models.VPNPhase2Policy
    choices_fields = (
        "encryption_algorithm",
        "integrity_algorithm",
        "pfs_group",
    )

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "name": "test 1",
                "description": "test value",
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_128_cbc],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha1],
                "pfs_group": [choices.DhGroupChoices.group5],
                "lifetime": 10,
            },
            {
                "name": "test 2",
                "description": "test value",
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_256_gcm],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha256],
                "pfs_group": [choices.DhGroupChoices.group14],
                "lifetime": 10,
            },
            {
                "name": "test 3",
                "description": "test value",
                "encryption_algorithm": [choices.EncryptionAlgorithmChoices.aes_192_cbc],
                "integrity_algorithm": [choices.IntegrityAlgorithmChoices.sha512],
                "pfs_group": [choices.DhGroupChoices.group21],
                "lifetime": 10,
            },
        ]

        cls.update_data = {
            "name": "test 1",
            "description": "updated value",
            "lifetime_seconds": 5,
        }


class VPNProfilePhase1PolicyAssignmentAPITest(APIViewTestCases.APIViewTestCase):
    """VPNProfilePhase1PolicyAssignment API tests."""

    # Removes 'crypt' because of encryption_algorithm field on referenced policy.
    VERBOTEN_STRINGS = (
        "password",
        "argon2",
        "bcrypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )
    model = models.VPNProfilePhase1PolicyAssignment

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        profiles = [models.VPNProfile.objects.create(name=f"Assignment P1 Profile {i}") for i in range(1, 7)]
        policies = [models.VPNPhase1Policy.objects.create(name=f"Assignment P1 Policy {i}") for i in range(1, 7)]

        models.VPNProfilePhase1PolicyAssignment.objects.create(
            vpn_profile=profiles[0],
            vpn_phase1_policy=policies[0],
            weight=100,
        )
        models.VPNProfilePhase1PolicyAssignment.objects.create(
            vpn_profile=profiles[1],
            vpn_phase1_policy=policies[1],
            weight=200,
        )
        models.VPNProfilePhase1PolicyAssignment.objects.create(
            vpn_profile=profiles[2],
            vpn_phase1_policy=policies[2],
            weight=300,
        )

        cls.create_data = [
            {
                "vpn_profile": profiles[3].pk,
                "vpn_phase1_policy": policies[3].pk,
                "weight": 150,
            },
            {
                "vpn_profile": profiles[4].pk,
                "vpn_phase1_policy": policies[4].pk,
                "weight": 250,
            },
            {
                "vpn_profile": profiles[5].pk,
                "vpn_phase1_policy": policies[5].pk,
                "weight": 350,
            },
        ]

        cls.update_data = {
            "weight": 500,
        }


class VPNProfilePhase2PolicyAssignmentAPITest(APIViewTestCases.APIViewTestCase):
    """VPNProfilePhase2PolicyAssignment API tests."""

    # Removes 'crypt' because of encryption_algorithm field on referenced policy.
    VERBOTEN_STRINGS = (
        "password",
        "argon2",
        "bcrypt",
        "md5",
        "pbkdf2",
        "scrypt",
        "sha1",
        "sha256",
        "sha512",
    )
    model = models.VPNProfilePhase2PolicyAssignment

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        profiles = [models.VPNProfile.objects.create(name=f"Assignment P2 Profile {i}") for i in range(1, 7)]
        policies = [models.VPNPhase2Policy.objects.create(name=f"Assignment P2 Policy {i}") for i in range(1, 7)]

        models.VPNProfilePhase2PolicyAssignment.objects.create(
            vpn_profile=profiles[0],
            vpn_phase2_policy=policies[0],
            weight=100,
        )
        models.VPNProfilePhase2PolicyAssignment.objects.create(
            vpn_profile=profiles[1],
            vpn_phase2_policy=policies[1],
            weight=200,
        )
        models.VPNProfilePhase2PolicyAssignment.objects.create(
            vpn_profile=profiles[2],
            vpn_phase2_policy=policies[2],
            weight=300,
        )

        cls.create_data = [
            {
                "vpn_profile": profiles[3].pk,
                "vpn_phase2_policy": policies[3].pk,
                "weight": 150,
            },
            {
                "vpn_profile": profiles[4].pk,
                "vpn_phase2_policy": policies[4].pk,
                "weight": 250,
            },
            {
                "vpn_profile": profiles[5].pk,
                "vpn_phase2_policy": policies[5].pk,
                "weight": 350,
            },
        ]

        cls.update_data = {
            "weight": 500,
        }


class VPNGroupAPITest(APIViewTestCases.APIViewTestCase):
    """VPNGroup API tests."""

    model = models.VPNGroup
    choices_fields = ("service_type",)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "name": "VPN Group API Test 1",
                "service_type": choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN,
                "range": "10000-10999",
            },
            {
                "name": "VPN Group API Test 2",
                "description": "Fabric B",
                "range": "20000-20999,30000",
                "tenant": Tenant.objects.first().pk,
            },
            {
                "name": "VPN Group API Test 3",
                "range": "1-16777214",
            },
        ]
        cls.bulk_update_data = {
            "description": "Bulk updated",
            "service_type": choices.VPNServiceTypeChoices.TYPE_VXLAN,
        }

    def test_range_is_required_and_within_vni_bounds(self):
        self.add_permissions("vpn.add_vpngroup")
        for data in ({"name": "No Range"}, {"name": "Out Of Bounds", "range": "0-10"}):
            with self.subTest(data=data):
                response = self.client.post(self._get_list_url(), data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertIn("range", response.data)


class VPNGroupAvailableVPNIdsAPITest(APITestCase):
    """Listing the free VPN IDs of a VPN group, and creating VPNs that use them."""

    @classmethod
    def setUpTestData(cls):
        cls.vpn_group = models.VPNGroup.objects.create(
            name="Allocation Group",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN,
            range="10000-10004,10010-10012",
        )
        for vpn_id in ("10001", "10011"):
            models.VPN.objects.create(
                name=f"Allocation Group VPN {vpn_id}",
                service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN,
                vpn_group=cls.vpn_group,
                vpn_id=vpn_id,
            )
        cls.unused_vpn_ids = [10000, 10002, 10003, 10004, 10010, 10012]
        cls.url = reverse("vpn-api:vpngroup-available-vpn-ids", kwargs={"pk": cls.vpn_group.pk})

    def test_list_available_vpn_ids(self):
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn")
        response = self.client.get(self.url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["results"], self.unused_vpn_ids)
        self.assertEqual(response.data["count"], len(self.unused_vpn_ids))

    @override_settings(PAGINATE_COUNT=2, MAX_PAGE_SIZE=4)
    def test_list_available_vpn_ids_with_limit(self):
        """`limit` works as on list endpoints: PAGINATE_COUNT if missing or invalid, and at most MAX_PAGE_SIZE."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn")
        for query, expected_count in (
            ({}, 2),
            ({"limit": 3}, 3),
            ({"limit": 10}, 4),
            ({"limit": 0}, 4),
            ({"limit": -1}, 2),
            ({"limit": "abc"}, 2),
        ):
            with self.subTest(query=query):
                response = self.client.get(self.url, query, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(response.data["results"], self.unused_vpn_ids[:expected_count])

    @override_settings(MAX_PAGE_SIZE=0)
    def test_list_available_vpn_ids_is_capped_without_a_max_page_size(self):
        """List endpoints have no cap without a MAX_PAGE_SIZE, but a range can hold millions of free IDs."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn")
        vpn_group = models.VPNGroup.objects.create(name="Full Range Group", range="1-16777214")
        url = reverse("vpn-api:vpngroup-available-vpn-ids", kwargs={"pk": vpn_group.pk})
        for limit in (0, 16777214):
            with self.subTest(limit=limit):
                response = self.client.get(url, {"limit": limit}, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(response.data["results"], list(range(1, MAX_PAGE_SIZE_DEFAULT + 1)))

    def test_available_vpn_ids_permissions(self):
        """Listing free IDs needs permission to view VPNs, and creating VPNs also needs permission to add them."""
        self.add_permissions("vpn.view_vpngroup")
        response = self.client.get(self.url, **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

        self.add_permissions("vpn.view_vpn")
        response = self.client.post(self.url, {"name": "Unpermitted VPN"}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    def test_available_vpn_ids_of_a_vpn_group_the_user_cannot_view(self):
        self.add_permissions("vpn.view_vpn", "vpn.add_vpn")
        self.add_permissions("vpn.view_vpngroup", constraints={"name": "Some Other VPN Group"})
        response = self.client.get(self.url, **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

        response = self.client.post(self.url, {"name": "Hidden Group VPN"}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        self.assertFalse(models.VPN.objects.filter(name="Hidden Group VPN").exists())

    def test_create_single_available_vpn(self):
        """A VPN posted without a `vpn_id` gets the lowest free ID, and the group's service type."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn")
        for vpn_id in self.unused_vpn_ids:
            response = self.client.post(self.url, {"name": f"Single VPN {vpn_id}"}, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_201_CREATED)
            self.assertEqual(response.data["count"], 1)
            vpn = response.data["results"][0]
            self.assertEqual(vpn["name"], f"Single VPN {vpn_id}")
            self.assertEqual(vpn["vpn_id"], str(vpn_id))
            self.assertEqual(vpn["vpn_group"]["id"], self.vpn_group.pk)
            self.assertEqual(vpn["service_type"], self.vpn_group.service_type)

        response = self.client.post(self.url, {"name": "One VPN Too Many"}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            f"An insufficient number of VPN IDs are available within the VPN group {self.vpn_group} "
            "(1 requested, 0 available).",
        )

    def test_create_multiple_available_vpns(self):
        """A list of VPNs gets the lowest free IDs in order, or nothing is created if there aren't enough."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn")
        data = [{"name": f"Multiple VPN {i}"} for i in range(len(self.unused_vpn_ids) + 1)]

        response = self.client.post(self.url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            f"An insufficient number of VPN IDs are available within the VPN group {self.vpn_group} "
            "(7 requested, 6 available).",
        )
        self.assertFalse(models.VPN.objects.filter(name__startswith="Multiple VPN").exists())

        response = self.client.post(self.url, data[:-1], format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["count"], len(self.unused_vpn_ids))
        self.assertEqual(
            [(vpn["name"], vpn["vpn_id"]) for vpn in response.data["results"]],
            [(f"Multiple VPN {i}", str(vpn_id)) for i, vpn_id in enumerate(self.unused_vpn_ids)],
        )

    def test_create_vpns_with_explicit_vpn_ids(self):
        """Explicit IDs are kept, and the other VPNs get the lowest free IDs that weren't requested explicitly."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn")
        data = [
            {"name": "Explicit VPN 10002", "vpn_id": "10002"},
            {"name": "Automatic VPN 1"},
            # Naming the VPN group again is redundant, but allowed.
            {"name": "Explicit VPN 10000", "vpn_id": "10000", "vpn_group": self.vpn_group.pk},
            {"name": "Automatic VPN 2"},
        ]
        response = self.client.post(self.url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual([vpn["vpn_id"] for vpn in response.data["results"]], ["10002", "10003", "10000", "10004"])

    def test_create_invalid_vpns(self):
        """Invalid requests create nothing."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn")
        other_vpn_group = models.VPNGroup.objects.create(name="Other Allocation Group", range="10000-10004")
        for data, expected_status, expected_detail in (
            (
                [{"name": "Duplicate VPN 1", "vpn_id": "10002"}, {"name": "Duplicate VPN 2", "vpn_id": "10002"}],
                status.HTTP_400_BAD_REQUEST,
                "VPN IDs requested more than once: 10002.",
            ),
            (
                [{"name": "Same Name VPN"}, {"name": "Other VPN"}, {"name": "Same Name VPN"}],
                status.HTTP_400_BAD_REQUEST,
                "VPN names requested more than once: Same Name VPN.",
            ),
            (
                [{"name": "Used ID VPN", "vpn_id": "10001"}, {"name": "Automatic VPN"}],
                status.HTTP_409_CONFLICT,
                f"VPN IDs already in use in VPN group {self.vpn_group}: 10001.",
            ),
            (
                {"name": "Other Group VPN", "vpn_group": other_vpn_group.pk},
                status.HTTP_400_BAD_REQUEST,
                f"Only VPN group {self.vpn_group} is permitted.",
            ),
            (["10002"], status.HTTP_400_BAD_REQUEST, "Expected a VPN or a list of VPNs."),
        ):
            with self.subTest(data=data):
                response = self.client.post(self.url, data, format="json", **self.header)
                self.assertHttpStatus(response, expected_status)
                self.assertEqual(response.data["detail"], expected_detail)
                self.assertEqual(self.vpn_group.vpns.count(), 2)

        # Each VPN is also validated as usual, for example its ID must be in the group's range.
        data = [{"name": "Automatic VPN"}, {"name": "Out Of Range VPN", "vpn_id": "20000"}]
        response = self.client.post(self.url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vpn_id", response.data[1])
        self.assertEqual(self.vpn_group.vpns.count(), 2)

    def test_create_available_vpns_conflicting_with_another_request(self):
        """If another request saves a conflicting VPN after these were validated, none of them are created."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn")
        perform_create = VPNGroupViewSet.perform_create

        def perform_create_after_another_request(viewset, serializer):
            models.VPN.objects.create(name="Contested VPN")
            perform_create(viewset, serializer)

        data = [{"name": "Uncontested VPN"}, {"name": "Contested VPN"}]
        with mock.patch.object(
            VPNGroupViewSet, "perform_create", autospec=True, side_effect=perform_create_after_another_request
        ):
            response = self.client.post(self.url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            "The VPNs conflict with a change saved by another request at the same time, so none were created. "
            "Please try again.",
        )
        self.assertFalse(models.VPN.objects.filter(name="Uncontested VPN").exists())

    def test_create_available_vpns_with_permissions_constraint(self):
        """If any VPN is outside the user's permission constraints, none are created."""
        self.add_permissions("vpn.view_vpngroup", "vpn.view_vpn")
        self.add_permissions("vpn.add_vpn", constraints={"description__startswith": "Allowed"})
        data = [
            {"name": "Allowed VPN", "description": "Allowed by the constraint"},
            {"name": "Forbidden VPN", "description": "Not allowed by the constraint"},
        ]
        response = self.client.post(self.url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.vpn_group.vpns.count(), 2)

        response = self.client.post(self.url, data[:1], format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["results"][0]["vpn_id"], "10000")


class VPNAPITest(APIViewTestCases.APIViewTestCase):
    """VPN API tests."""

    model = models.VPN
    choices_fields = ("service_type",)

    @classmethod
    def _get_vpn_status(cls):
        """Get or create an Active status for VPN."""
        ct = ContentType.objects.get_for_model(models.VPN)
        vpn_status = Status.objects.filter(content_types=ct).first()
        if not vpn_status:
            vpn_status = Status.objects.get(name="Active")
            vpn_status.content_types.add(ct)
        return vpn_status

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        profiles = models.VPNProfile.objects.all()
        vpn_status = cls._get_vpn_status()

        models.VPN.objects.create(
            name="Existing VXLAN VPN API Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=vpn_status,
            vpn_id="19001",
        )
        models.VPN.objects.create(
            name="Existing VPLS VPN API Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPLS,
            status=vpn_status,
            vpn_id="19002",
        )
        models.VPN.objects.create(
            name="Existing IPSec VPN API Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_IPSEC,
            status=vpn_status,
        )

        cls.create_data = [
            {
                "name": "test 1",
                "description": "test value",
                "vpn_profile": profiles[1].pk,
                "service_type": choices.VPNServiceTypeChoices.TYPE_VXLAN,
                "status": vpn_status.pk,
                "vpn_id": "12001",
                "extra_attributes": {"flooding_mode": "ingress-replication"},
            },
            {
                "name": "test 2",
                "description": "test value",
                "vpn_id": "12002",
                "vpn_profile": profiles[2].pk,
                "service_type": choices.VPNServiceTypeChoices.TYPE_VPLS,
                "status": vpn_status.pk,
            },
            {
                "name": "test 3",
                "description": "test value",
                "vpn_id": "test value",
                "vpn_profile": profiles[3].pk,
                "service_type": choices.VPNServiceTypeChoices.TYPE_IPSEC,
                "status": vpn_status.pk,
            },
        ]

        cls.update_data = {
            "name": "test 3",
            "vpn_profile": profiles[4].pk,
            "service_type": choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN,
            "vpn_id": "13001",
        }

    def test_filter_by_service_type(self):
        """Test filtering VPNs by service type via API."""
        self.add_permissions("vpn.view_vpn")
        url = self._get_list_url()
        response = self.client.get(f"{url}?service_type={choices.VPNServiceTypeChoices.TYPE_VXLAN}", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_filter_by_vpn_id(self):
        """Test filtering VPNs by VPN ID via API."""
        self.add_permissions("vpn.view_vpn")
        vpn = models.VPN.objects.exclude(vpn_id="").first()
        self.assertIsNotNone(vpn)
        url = self._get_list_url()
        response = self.client.get(f"{url}?vpn_id={vpn.vpn_id}", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_partial_update_overlay_fields(self):
        """Test updating overlay-specific VPN fields via PATCH."""
        self.add_permissions("vpn.change_vpn")
        vpn = models.VPN.objects.first()
        url = self._get_detail_url(vpn)
        data = {
            "service_type": choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN,
            "vpn_id": "14001",
            "description": "Updated via PATCH",
        }
        response = self.client.patch(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        vpn.refresh_from_db()
        self.assertEqual(vpn.vpn_id, "14001")
        self.assertEqual(vpn.service_type, choices.VPNServiceTypeChoices.TYPE_VXLAN_EVPN)

    def test_vpn_id_numeric_is_read_only(self):
        """The API returns vpn_id_numeric, set from vpn_id; a value sent for it is ignored."""
        self.add_permissions("vpn.add_vpn")
        data = {"name": "Numeric ID API Test", "vpn_id": "0100", "vpn_id_numeric": 5}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["vpn_id_numeric"], 100)

    def test_vpn_id_must_be_unique_in_vpn_group(self):
        self.add_permissions("vpn.add_vpn")
        vpn_group = models.VPNGroup.objects.create(name="API Test Group", range="10000-10999")
        models.VPN.objects.create(name="API Test Member", vpn_group=vpn_group, vpn_id="10000")
        data = {"name": "API Test Duplicate", "vpn_group": vpn_group.pk, "vpn_id": "10000"}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(models.VPN.objects.filter(name="API Test Duplicate").exists())


class VPNTunnelAPITest(APIViewTestCases.APIViewTestCase):
    """VPNTunnel API tests."""

    model = models.VPNTunnel
    choices_fields = ("encapsulation",)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        endpoints = models.VPNTunnelEndpoint.objects.all()

        cls.create_data = [
            {
                "name": "test 1",
                "description": "test value",
                "vpn_profile": models.VPNProfile.objects.first().pk,
                "vpn": models.VPN.objects.first().pk,
                "tunnel_id": "test value",
                "status": Status.objects.get(name="Active").pk,
                "encapsulation": choices.EncapsulationChoices.ipsec_tunnel,
                "endpoint_a": endpoints[1].pk,
                "endpoint_z": endpoints[2].pk,
            },
            {
                "name": "test 2",
                "description": "test value",
                "vpn_profile": models.VPNProfile.objects.first().pk,
                "vpn": models.VPN.objects.first().pk,
                "tunnel_id": "test value",
                "status": Status.objects.get(name="Active").pk,
                "encapsulation": choices.EncapsulationChoices.l2tp,
                "endpoint_a": endpoints[3].pk,
                "endpoint_z": endpoints[4].pk,
            },
            {
                "name": "test 3",
                "description": "test value",
                "vpn_profile": models.VPNProfile.objects.first().pk,
                "vpn": models.VPN.objects.first().pk,
                "tunnel_id": "test value",
                "status": Status.objects.get(name="Active").pk,
                "encapsulation": choices.EncapsulationChoices.ipsec_transport,
                "endpoint_a": endpoints[5].pk,
                "endpoint_z": endpoints[6].pk,
            },
        ]

        cls.update_data = {
            "name": "test 4",
            "encapsulation": choices.EncapsulationChoices.ipsec_transport,
            "endpoint_a": endpoints[7].pk,
            "endpoint_z": endpoints[8].pk,
        }

    def get_deletable_object(self):
        """Return VPNTunnel where both endpoints are attached to a device."""
        return models.VPNTunnel.objects.create(name="Deletable VPN Tunnel", status=Status.objects.get(name="Active"))


class VPNTunnelEndpointAPITest(APIViewTestCases.APIViewTestCase):
    """VPNTunnelEndpoint API tests."""

    model = models.VPNTunnelEndpoint
    choices_fields = ()

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        interfaces = Interface.objects.filter(device__isnull=False, vpn_tunnel_endpoints_src_int__isnull=True)

        cls.create_data = [
            {
                "source_interface": interfaces[0].pk,
                "vpn_profile": models.VPNProfile.objects.first().pk,
            },
            {
                "source_interface": interfaces[1].pk,
                "vpn_profile": models.VPNProfile.objects.first().pk,
            },
            {
                "source_interface": interfaces[2].pk,
                "vpn_profile": models.VPNProfile.objects.first().pk,
            },
        ]

        cls.update_data = {
            "vpn_profile": models.VPNProfile.objects.last().pk,
        }


class VPNTerminationAPITest(APIViewTestCases.APIViewTestCase):
    """VPNTermination API tests."""

    model = models.VPNTermination
    choices_fields = ()

    @classmethod
    def _get_vpn_status(cls):
        ct = ContentType.objects.get_for_model(models.VPN)
        vpn_status = Status.objects.filter(content_types=ct).first()
        if not vpn_status:
            vpn_status = Status.objects.get(name="Active")
            vpn_status.content_types.add(ct)
        return vpn_status

    @classmethod
    def _get_available_interfaces(cls):
        used_interface_ids = models.VPNTermination.objects.exclude(interface__isnull=True).values_list(
            "interface_id", flat=True
        )
        return Interface.objects.exclude(pk__in=used_interface_ids).filter(device__isnull=False)

    @classmethod
    def _get_available_vlans(cls):
        used_vlan_ids = models.VPNTermination.objects.exclude(vlan__isnull=True).values_list("vlan_id", flat=True)
        return VLAN.objects.exclude(pk__in=used_vlan_ids)

    @classmethod
    def _get_available_vm_interfaces(cls):
        used_vm_interface_ids = models.VPNTermination.objects.exclude(vm_interface__isnull=True).values_list(
            "vm_interface_id", flat=True
        )
        return VMInterface.objects.exclude(pk__in=used_vm_interface_ids)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        vpn_status = cls._get_vpn_status()
        cls.vpn = models.VPN.objects.create(
            name="VPN For Termination API Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=vpn_status,
            vpn_id="20001",
        )
        cls.vpn2 = models.VPN.objects.create(
            name="VPN For Termination API Update Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPLS,
            status=vpn_status,
            vpn_id="20002",
        )

        vlans = list(cls._get_available_vlans()[:6])
        if len(vlans) < 6:
            vlan_group = VLANGroup.objects.first()
            if vlan_group is None:
                vlan_group = VLANGroup.objects.create(name="VPN Termination API VLAN Group")
            active = Status.objects.get(name="Active")
            vlan_ct = ContentType.objects.get_for_model(VLAN)
            active.content_types.add(vlan_ct)
            for i in range(6 - len(vlans)):
                vlans.append(
                    VLAN.objects.create(
                        vid=4500 + i,
                        name=f"VPN Termination API VLAN {i}",
                        status=active,
                        vlan_group=vlan_group,
                    )
                )

        for vlan in vlans[:3]:
            models.VPNTermination.objects.create(vpn=cls.vpn, vlan=vlan)

        cls.create_data = [
            {"vpn": cls.vpn.pk, "vlan": vlans[3].pk},
            {"vpn": cls.vpn.pk, "vlan": vlans[4].pk},
            {"vpn": cls.vpn.pk, "vlan": vlans[5].pk},
        ]
        cls.update_data = {"vpn": cls.vpn2.pk}
        cls.bulk_update_data = {"vpn": cls.vpn2.pk}

    def test_filter_by_vpn(self):
        """Test filtering terminations by VPN via API."""
        self.add_permissions("vpn.view_vpntermination")
        url = self._get_list_url()
        response = self.client.get(f"{url}?vpn={self.vpn.pk}", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_create_termination_with_interface(self):
        """Test creating a termination to an interface via API."""
        interface = self._get_available_interfaces().first()
        if interface is None:
            self.skipTest("No unused interface available.")

        self.add_permissions(
            "vpn.add_vpntermination",
            "vpn.view_vpn",
            "vpn.view_vpntermination",
            "dcim.view_interface",
        )
        url = self._get_list_url()
        response = self.client.post(url, {"vpn": self.vpn.pk, "interface": interface.pk}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_create_termination_with_vm_interface(self):
        """Test creating a termination to a VM interface via API."""
        vm_interface = self._get_available_vm_interfaces().first()
        if vm_interface is None:
            self.skipTest("No unused VM interface available.")

        self.add_permissions(
            "vpn.add_vpntermination",
            "vpn.view_vpn",
            "vpn.view_vpntermination",
            "virtualization.view_vminterface",
        )
        url = self._get_list_url()
        response = self.client.post(
            url, {"vpn": self.vpn.pk, "vm_interface": vm_interface.pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_p2p_termination_limit_via_api(self):
        """Test that P2P VPNs cannot have more than 2 terminations via API."""
        vpn_status = self._get_vpn_status()
        p2p_vpn = models.VPN.objects.create(
            name="P2P VPN API Limit Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VPWS,
            status=vpn_status,
        )
        interfaces = list(self._get_available_interfaces()[:3])
        if len(interfaces) < 3:
            self.skipTest("Need at least three unused interfaces.")

        models.VPNTermination.objects.create(vpn=p2p_vpn, interface=interfaces[0])
        models.VPNTermination.objects.create(vpn=p2p_vpn, interface=interfaces[1])

        self.add_permissions(
            "vpn.add_vpntermination",
            "vpn.view_vpn",
            "vpn.view_vpntermination",
            "dcim.view_interface",
        )
        url = self._get_list_url()
        response = self.client.post(
            url, {"vpn": p2p_vpn.pk, "interface": interfaces[2].pk}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_duplicate_termination_fails_via_api(self):
        """Test that reusing the same object on another VPN termination fails."""
        interface = self._get_available_interfaces().first()
        if interface is None:
            self.skipTest("No unused interface available.")

        other_vpn = models.VPN.objects.create(
            name="VPN Duplicate Termination Test",
            service_type=choices.VPNServiceTypeChoices.TYPE_VXLAN,
            status=self._get_vpn_status(),
            vpn_id="21000",
        )
        models.VPNTermination.objects.create(vpn=self.vpn, interface=interface)

        self.add_permissions(
            "vpn.add_vpntermination",
            "vpn.view_vpn",
            "vpn.view_vpntermination",
            "dcim.view_interface",
        )
        url = self._get_list_url()
        response = self.client.post(url, {"vpn": other_vpn.pk, "interface": interface.pk}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
