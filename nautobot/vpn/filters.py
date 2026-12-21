"""Filtering for the vpn models."""

from nautobot.core.filters import BaseFilterSet, MultiValueCharFilter, NaturalKeyOrPKMultipleChoiceFilter, SearchFilter
from nautobot.core.utils.data import is_uuid
from nautobot.dcim.filter_mixins import LocatableModelFilterSetMixin
from nautobot.dcim.models import Device, Interface
from nautobot.extras.filter_mixins import RoleModelFilterSetMixin, StatusModelFilterSetMixin
from nautobot.extras.filters import NautobotFilterSet
from nautobot.ipam.models import IPAddress, VLAN
from nautobot.tenancy.filter_mixins import TenancyModelFilterSetMixin
from nautobot.virtualization.models import VMInterface

from . import models


class VPNProfileFilterSet(RoleModelFilterSetMixin, TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPNProfile."""

    q = SearchFilter(
        filter_predicates={
            "name": "icontains",
            "description": "icontains",
        }
    )
    vpn_phase1_policies = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNPhase1Policy.objects.all(),
        to_field_name="name",
        label="Phase 1 Policies (name or ID)",
    )
    vpn_phase2_policies = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNPhase2Policy.objects.all(),
        to_field_name="name",
        label="Phase 2 Policies (name or ID)",
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNProfile
        fields = "__all__"


class VPNPhase1PolicyFilterSet(TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPNPhase1Policy."""

    q = SearchFilter(
        filter_predicates={
            "name": "icontains",
            "description": "icontains",
        }
    )
    vpn_profiles = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profiles (name or ID)",
        to_field_name="name",
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNPhase1Policy
        fields = "__all__"


class VPNPhase2PolicyFilterSet(TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPNPhase2Policy."""

    q = SearchFilter(
        filter_predicates={
            "name": "icontains",
            "description": "icontains",
        }
    )
    vpn_profiles = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profiles (name or ID)",
        to_field_name="name",
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNPhase2Policy
        fields = "__all__"


class VPNProfilePhase1PolicyAssignmentFilterSet(BaseFilterSet):
    """Filterset for the VPNProfilePhase1PolicyAssignment through model."""

    q = SearchFilter(
        filter_predicates={
            "vpn_profile__name": "icontains",
            "vpn_phase1_policy__name": "icontains",
        },
    )

    vpn_profile = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profile (name or ID)",
        to_field_name="name",
    )
    vpn_phase1_policy = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNPhase1Policy.objects.all(),
        label="Phase 1 Policy (name or ID)",
        to_field_name="name",
    )

    class Meta:
        model = models.VPNProfilePhase1PolicyAssignment
        fields = "__all__"


class VPNProfilePhase2PolicyAssignmentFilterSet(BaseFilterSet):
    """Filterset for the VPNProfilePhase2PolicyAssignment through model."""

    q = SearchFilter(
        filter_predicates={
            "vpn_profile__name": "icontains",
            "vpn_phase2_policy__name": "icontains",
        },
    )

    vpn_profile = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profile (name or ID)",
        to_field_name="name",
    )
    vpn_phase2_policy = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNPhase2Policy.objects.all(),
        label="Phase 2 Policy (name or ID)",
        to_field_name="name",
    )

    class Meta:
        model = models.VPNProfilePhase2PolicyAssignment
        fields = "__all__"


class VPNGroupFilterSet(LocatableModelFilterSetMixin, TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPNGroup."""

    q = SearchFilter(
        filter_predicates={
            "name": "icontains",
            "description": "icontains",
        }
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNGroup
        fields = "__all__"


class VPNFilterSet(RoleModelFilterSetMixin, StatusModelFilterSetMixin, TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPN."""

    q = SearchFilter(
        filter_predicates={
            "name": "icontains",
            "description": "icontains",
            "vpn_id": "icontains",
        }
    )
    name = MultiValueCharFilter(
        label="Name",
    )
    vpn_id = MultiValueCharFilter(
        label="VPN ID",
    )
    vpn_profile = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profile (name or ID)",
        to_field_name="name",
    )
    vpn_group = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNGroup.objects.all(),
        label="VPN Group (name or ID)",
        to_field_name="name",
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPN
        fields = "__all__"


class VPNTunnelFilterSet(
    RoleModelFilterSetMixin, StatusModelFilterSetMixin, TenancyModelFilterSetMixin, NautobotFilterSet
):  # pylint: disable=too-many-ancestors
    """Filter for VPNTunnel."""

    q = SearchFilter(
        filter_predicates={
            "vpn__name": "icontains",
            "vpn_profile__name": "icontains",
            "description": "icontains",
            "tunnel_id": "icontains",
        }
    )
    vpn = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPN.objects.all(),
        label="VPN (name or ID)",
        to_field_name="name",
    )
    vpn_profile = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNProfile.objects.all(),
        label="VPN Profile (name or ID)",
        to_field_name="name",
    )

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNTunnel
        fields = "__all__"


class VPNTunnelEndpointFilterSet(RoleModelFilterSetMixin, TenancyModelFilterSetMixin, NautobotFilterSet):  # pylint: disable=too-many-ancestors
    """Filter for VPNTunnelEndpoint."""

    q = SearchFilter(
        filter_predicates={
            "device__name": "icontains",
            "source_interface__name": "icontains",
            "source_fqdn": "icontains",
        }
    )
    device = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=Device.objects.all(),
        to_field_name="name",
        label="Device (ID or name)",
    )
    source_interface = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=Interface.objects.all(),
        to_field_name="name",
        label="Source Interface (ID or name)",
    )
    source_ipaddress = MultiValueCharFilter(
        method="filter_source_ipaddress",
        label="Source IP Address (address or ID)",
    )
    tunnel_interface = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=Interface.objects.filter(type="tunnel"),
        to_field_name="name",
        label="Tunnel Interface (ID or name)",
    )
    endpoint_a_vpn_tunnels = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNTunnel.objects.all(),
        to_field_name="name",
        label="Endpoint A",
    )
    endpoint_z_vpn_tunnels = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPNTunnel.objects.all(),
        to_field_name="name",
        label="Endpoint Z",
    )

    def filter_source_ipaddress(self, queryset, name, value):
        pk_values = set(item for item in value if is_uuid(item))
        addresses = set(item for item in value if item not in pk_values)

        ip_queryset = IPAddress.objects.filter_address_or_pk_in(addresses, pk_values)
        return queryset.filter(source_ipaddress__in=ip_queryset).distinct()

    class Meta:
        """Meta attributes for filter."""

        model = models.VPNTunnelEndpoint
        fields = "__all__"


class VPNTerminationFilterSet(NautobotFilterSet):
    """Filter for VPNTermination."""

    q = SearchFilter(
        filter_predicates={
            "vpn__name": "icontains",
            "vlan__name": "icontains",
            "interface__name": "icontains",
            "vm_interface__name": "icontains",
        }
    )
    vpn = NaturalKeyOrPKMultipleChoiceFilter(
        queryset=models.VPN.objects.all(),
        to_field_name="name",
        label="VPN (name or ID)",
    )
    vlan = NaturalKeyOrPKMultipleChoiceFilter(
        prefers_id=True,
        to_field_name="vid",
        queryset=VLAN.objects.all(),
        label="VLAN (VID or ID)",
    )
    interface = NaturalKeyOrPKMultipleChoiceFilter(
        prefers_id=True,
        to_field_name="name",
        queryset=Interface.objects.all(),
        label="Interface (name or ID)",
    )
    vm_interface = NaturalKeyOrPKMultipleChoiceFilter(
        prefers_id=True,
        to_field_name="name",
        queryset=VMInterface.objects.all(),
        label="VM Interface (name or ID)",
    )

    class Meta:
        model = models.VPNTermination
        fields = "__all__"
