"""Tables for the vpn models."""

from django.db.models import F
from django.utils.html import format_html
import django_tables2 as tables

from nautobot.core.tables import BaseTable, BooleanColumn, ButtonsColumn, LinkedCountColumn, TagColumn, ToggleColumn
from nautobot.extras.tables import RoleTableMixin, StatusTableMixin
from nautobot.tenancy.tables import TenantColumn

from . import models

VPN_ID_OR_AVAILABLE_VPN_IDS = """
{% load helpers %}
{% if record.present_in_database %}
    {{ record.vpn_id|placeholder }}
{% elif perms.vpn.add_vpn %}
    <a href="{{ record.add_url }}" class="btn btn-xs btn-success">{{ record.available }} ID{{ record.available|pluralize }} available ({{ record.range }})</a>
{% else %}
    {{ record.available }} ID{{ record.available|pluralize }} available ({{ record.range }})
{% endif %}
"""


class VPNProfileTable(RoleTableMixin, BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNProfile list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    vpn_phase1_policy_count = LinkedCountColumn(
        viewname="vpn:vpnphase1policy_list",
        verbose_name="Phase 1 Policies",
        url_params={"vpn_profiles": "pk"},
    )
    vpn_phase2_policy_count = LinkedCountColumn(
        viewname="vpn:vpnphase2policy_list",
        verbose_name="Phase 2 Policies",
        url_params={"vpn_profiles": "pk"},
    )
    secrets_group = tables.Column(linkify=True)
    tenant = TenantColumn()
    actions = ButtonsColumn(models.VPNProfile)
    tags = TagColumn(url_name="vpn:vpnprofile_list")
    keepalive_enabled = BooleanColumn()
    nat_traversal = BooleanColumn()

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNProfile
        fields = (
            "pk",
            "name",
            "vpn_phase1_policy_count",
            "vpn_phase2_policy_count",
            "description",
            "keepalive_enabled",
            "keepalive_interval",
            "keepalive_retries",
            "nat_traversal",
            "secrets_group",
            "role",
            "tenant",
        )
        default_columns = (
            "pk",
            "name",
            "vpn_phase1_policy_count",
            "vpn_phase2_policy_count",
            "description",
            "keepalive_enabled",
            "keepalive_interval",
            "keepalive_retries",
            "nat_traversal",
            "secrets_group",
            "role",
            "tenant",
            "actions",
        )


def _render_multi_select(values):
    """Renders multiselect values as labels."""
    return format_html("<br>".join([f'<span class="label label-default">{v}</span>' for v in values]))


class VPNPhase1PolicyTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNPhase1Policy list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    actions = ButtonsColumn(models.VPNPhase1Policy)
    tenant = TenantColumn()
    tags = TagColumn(url_name="vpn:vpnphase1policy_list")

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNPhase1Policy
        fields = (
            "pk",
            "name",
            "description",
            "ike_version",
            "aggressive_mode",
            "encryption_algorithm",
            "integrity_algorithm",
            "dh_group",
            "lifetime_seconds",
            "lifetime_kb",
            "authentication_method",
            "tenant",
        )
        default_columns = (
            "pk",
            "name",
            "description",
            "ike_version",
            "aggressive_mode",
            "encryption_algorithm",
            "integrity_algorithm",
            "dh_group",
            "lifetime_seconds",
            "lifetime_kb",
            "authentication_method",
            "tenant",
            "actions",
        )

    def render_encryption_algorithm(self, value):
        return _render_multi_select(value)

    def render_integrity_algorithm(self, value):
        return _render_multi_select(value)

    def render_dh_group(self, value):
        return _render_multi_select(value)


class VPNPhase2PolicyTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNPhase2Policy list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    actions = ButtonsColumn(models.VPNPhase2Policy)
    tenant = TenantColumn()
    tags = TagColumn(url_name="vpn:vpnphase2policy_list")

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNPhase2Policy
        fields = (
            "pk",
            "name",
            "description",
            "encryption_algorithm",
            "integrity_algorithm",
            "pfs_group",
            "lifetime",
            "tenant",
        )
        default_columns = (
            "pk",
            "name",
            "description",
            "encryption_algorithm",
            "integrity_algorithm",
            "pfs_group",
            "lifetime",
            "tenant",
            "actions",
        )

    def render_encryption_algorithm(self, value):
        return _render_multi_select(value)

    def render_integrity_algorithm(self, value):
        return _render_multi_select(value)

    def render_pfs_group(self, value):
        return _render_multi_select(value)


class VPNProfilePhase1PolicyAssignmentTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNProfile list view."""

    pk = ToggleColumn()
    vpn_phase1_policy = tables.Column(linkify=True)
    actions = ButtonsColumn(models.VPNProfilePhase1PolicyAssignment)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNProfilePhase1PolicyAssignment
        fields = (
            "pk",
            "vpn_phase1_policy",
            "weight",
        )
        default_columns = (
            "pk",
            "vpn_phase1_policy",
            "weight",
        )


class VPNProfilePhase2PolicyAssignmentTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNProfile list view."""

    pk = ToggleColumn()
    vpn_phase2_policy = tables.Column(linkify=True)
    actions = ButtonsColumn(models.VPNProfilePhase2PolicyAssignment)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNProfilePhase2PolicyAssignment
        fields = (
            "pk",
            "vpn_phase2_policy",
            "weight",
        )
        default_columns = (
            "pk",
            "vpn_phase2_policy",
            "weight",
        )


class VPNGroupTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNGroup list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    location = tables.Column(linkify=True)
    vpn_count = LinkedCountColumn(viewname="vpn:vpn_list", url_params={"vpn_group": "pk"}, verbose_name="VPNs")
    tenant = TenantColumn()
    tags = TagColumn(url_name="vpn:vpngroup_list")
    actions = ButtonsColumn(models.VPNGroup)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNGroup
        fields = (
            "pk",
            "name",
            "description",
            "service_type",
            "range",
            "vpn_count",
            "location",
            "tenant",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "service_type",
            "range",
            "vpn_count",
            "location",
            "tenant",
            "description",
            "actions",
        )


class VPNTable(StatusTableMixin, RoleTableMixin, BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPN list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    tunnel_count = LinkedCountColumn(
        viewname="vpn:vpntunnel_list",
        verbose_name="VPN Tunnels",
        url_params={"vpn": "pk"},
    )
    termination_count = LinkedCountColumn(
        viewname="vpn:vpntermination_list",
        verbose_name="Terminations",
        url_params={"vpn": "pk"},
    )
    vpn_profile = tables.Column(linkify=True)
    vpn_group = tables.Column(linkify=True)
    tenant = TenantColumn()
    actions = ButtonsColumn(models.VPN)
    tags = TagColumn(url_name="vpn:vpn_list")

    def order_vpn_id(self, queryset, is_descending):
        """Sort numeric identifiers by value, followed by the others as text.

        Empty values of vpn_id_numeric are put last explicitly, because PostgreSQL and MySQL disagree on where NULLs go.
        """
        vpn_id_numeric = F("vpn_id_numeric")
        queryset = queryset.order_by(
            vpn_id_numeric.desc(nulls_last=True) if is_descending else vpn_id_numeric.asc(nulls_last=True),
            "-vpn_id" if is_descending else "vpn_id",
        )
        return (queryset, True)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPN
        fields = (
            "pk",
            "name",
            "description",
            "tunnel_count",
            "termination_count",
            "vpn_profile",
            "vpn_group",
            "vpn_id",
            "service_type",
            "status",
            "role",
            "tenant",
        )
        default_columns = (
            "pk",
            "vpn_profile",
            "name",
            "description",
            "tunnel_count",
            "termination_count",
            "vpn_group",
            "vpn_id",
            "service_type",
            "status",
            "role",
            "tenant",
            "actions",
        )
        order_by = ["name"]


class VPNGroupVPNTable(VPNTable):
    # pylint: disable=too-few-public-methods
    """Table of the VPNs in a VPN group, which may include a row for each block of available identifiers."""

    vpn_id = tables.TemplateColumn(template_code=VPN_ID_OR_AVAILABLE_VPN_IDS, verbose_name="Identifier")

    class Meta(VPNTable.Meta):
        """Meta attributes."""

        fields = (
            "vpn_id",
            "name",
            "service_type",
            "status",
            "role",
            "tenant",
            "vpn_profile",
            "tunnel_count",
            "termination_count",
            "description",
        )
        default_columns = (
            "vpn_id",
            "name",
            "service_type",
            "status",
            "role",
            "tenant",
            "description",
        )
        # Rows for available identifiers can't be selected, edited or sorted, and every VPN is in the same group.
        exclude = ("pk", "actions", "vpn_group")
        orderable = False
        row_attrs = {
            "class": lambda record: "" if isinstance(record, models.VPN) else "table-success",
        }


class VPNTunnelTable(StatusTableMixin, RoleTableMixin, BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNTunnel list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    vpn = tables.Column(linkify=True)
    vpn_profile = tables.Column(linkify=True)
    endpoint_a = tables.Column(linkify=True)
    endpoint_z = tables.Column(linkify=True)
    secrets_group = tables.Column(linkify=True)
    tenant = TenantColumn()
    actions = ButtonsColumn(models.VPNTunnel)
    tags = TagColumn(url_name="vpn:vpntunnel_list")

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNTunnel
        fields = (
            "pk",
            "name",
            "description",
            "vpn",
            "vpn_profile",
            "tunnel_id",
            "endpoint_a",
            "endpoint_z",
            "encapsulation",
            "role",
            "status",
            "secrets_group",
            "tenant",
        )
        default_columns = (
            "pk",
            "name",
            "description",
            "vpn",
            "vpn_profile",
            "tunnel_id",
            "endpoint_a",
            "endpoint_z",
            "encapsulation",
            "role",
            "status",
            "tenant",
            "actions",
        )
        order_by = ["name"]


class VPNTunnelEndpointTable(RoleTableMixin, BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNTunnelEndpoint list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    vpn_profile = tables.Column(linkify=True)
    device = tables.Column(linkify=True)
    source_interface = tables.Column(linkify=True)
    source_ipaddress = tables.Column(linkify=True)
    tunnel_interface = tables.Column(linkify=True)
    protected_prefixes_count = LinkedCountColumn(
        viewname="ipam:prefix_list",
        verbose_name="Protected Prefixes",
        url_params={"vpn_tunnel_endpoints": "pk"},
        reverse_lookup="vpn_tunnel_endpoints",
    )
    actions = ButtonsColumn(models.VPNTunnelEndpoint)
    tenant = TenantColumn()
    tags = TagColumn(url_name="vpn:vpntunnelendpoint_list")

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNTunnelEndpoint
        fields = (
            "pk",
            "name",
            "vpn_profile",
            "device",
            "source_interface",
            "source_ipaddress",
            "tunnel_interface",
            "source_fqdn",
            "protected_prefixes_count",
            "role",
            "tenant",
        )
        default_columns = (
            "pk",
            "name",
            "vpn_profile",
            "device",
            "source_interface",
            "source_ipaddress",
            "tunnel_interface",
            "source_fqdn",
            "protected_prefixes_count",
            "role",
            "tenant",
            "actions",
        )


class VPNTerminationTable(BaseTable):
    # pylint: disable=too-few-public-methods
    """Table for VPNTermination list view."""

    pk = ToggleColumn()
    vpn = tables.Column(linkify=True)
    assigned_object_type = tables.Column(verbose_name="Object Type", orderable=False)
    assigned_object = tables.Column(linkify=True, orderable=False, verbose_name="Object")
    assigned_object_parent = tables.Column(linkify=True, orderable=False, verbose_name="Parent")
    actions = ButtonsColumn(models.VPNTermination)
    tags = TagColumn(url_name="vpn:vpntermination_list")

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = models.VPNTermination
        fields = (
            "pk",
            "vpn",
            "assigned_object_type",
            "assigned_object_parent",
            "assigned_object",
            "tags",
        )
        default_columns = (
            "pk",
            "vpn",
            "assigned_object_type",
            "assigned_object_parent",
            "assigned_object",
            "actions",
        )
