from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models

from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.core.forms.utils import compress_range, format_numeric_range, parse_numeric_range_to_intervals
from nautobot.core.models import BaseManager, BaseModel
from nautobot.core.models.fields import JSONArrayField, PositiveRangeNumberTextField
from nautobot.core.models.generics import PrimaryModel
from nautobot.extras.models import RoleField, StatusField
from nautobot.extras.utils import extras_features
from nautobot.vpn import choices
from nautobot.vpn.querysets import VPNQuerySet, with_vpn_id_numeric


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class VPNProfile(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPNProfile model."""

    vpn_phase1_policies = models.ManyToManyField(
        to="vpn.VPNPhase1Policy",
        related_name="vpn_profiles",
        verbose_name="VPN Phase 1 Policy",
        through="vpn.VPNProfilePhase1PolicyAssignment",
        blank=True,
        help_text="Phase 1 Policy",
    )
    vpn_phase2_policies = models.ManyToManyField(
        to="vpn.VPNPhase2Policy",
        related_name="vpn_profiles",
        verbose_name="VPN Phase 2 Policy",
        through="vpn.VPNProfilePhase2PolicyAssignment",
        blank=True,
        help_text="Phase 2 Policy",
    )
    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    role = RoleField(blank=True, null=True)
    secrets_group = models.ForeignKey(
        to="extras.SecretsGroup",
        on_delete=models.SET_NULL,
        related_name="vpn_profiles",
        default=None,
        blank=True,
        null=True,
    )
    keepalive_enabled = models.BooleanField(default=False, verbose_name="Enable keepalive")
    keepalive_interval = models.PositiveIntegerField(blank=True, null=True)
    keepalive_retries = models.PositiveIntegerField(blank=True, null=True)
    nat_traversal = models.BooleanField(default=False, verbose_name="Enable NAT Traversal")
    extra_options = models.JSONField(
        blank=True, null=True, help_text="Additional options specific to the VPN technology and/or implementation"
    )

    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_profiles",
        blank=True,
        null=True,
    )

    clone_fields = [
        "description",
        "role",
        "secrets_group",
        "keepalive_enabled",
        "keepalive_interval",
        "keepalive_retries",
        "nat_traversal",
        "extra_options",
    ]

    class Meta:
        """Meta class for VPNProfile."""

        ordering = ("name",)
        verbose_name = "VPN Profile"

    def __str__(self):
        """Stringify instance."""
        return self.name


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class VPNPhase1Policy(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPNPhase1Policy model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    ike_version = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH, choices=choices.IkeVersionChoices, blank=True, verbose_name="IKE version"
    )
    aggressive_mode = models.BooleanField(
        default=False,
        help_text="Only applicable to IKEv1",
    )
    encryption_algorithm = JSONArrayField(
        base_field=models.CharField(choices=choices.EncryptionAlgorithmChoices),
        blank=True,
        null=True,
    )
    integrity_algorithm = JSONArrayField(
        base_field=models.CharField(choices=choices.IntegrityAlgorithmChoices),
        blank=True,
        null=True,
    )
    dh_group = JSONArrayField(
        base_field=models.CharField(choices=choices.DhGroupChoices),
        blank=True,
        null=True,
        verbose_name="Diffie-Hellman group",
    )
    lifetime_seconds = models.PositiveIntegerField(blank=True, null=True, verbose_name="Lifetime (seconds)")
    lifetime_kb = models.PositiveIntegerField(blank=True, null=True, verbose_name="Lifetime (kilobytes)")
    authentication_method = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        choices=choices.AuthenticationMethodChoices,
        blank=True,
        help_text="PSK, RSA, ECDSA, Certificate",
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_phase_1_policies",
        blank=True,
        null=True,
    )

    clone_fields = [
        "description",
        "ike_version",
        "aggressive_mode",
        "encryption_algorithm",
        "integrity_algorithm",
        "dh_group",
        "lifetime_seconds",
        "lifetime_kb",
        "authentication_method",
    ]

    class Meta:
        """Meta class for VPNPhase1Policy."""

        ordering = ("name",)
        verbose_name = "VPN Phase 1 Policy"
        verbose_name_plural = "VPN Phase 1 Policies"

    def __str__(self):
        """Stringify instance."""
        return self.name


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class VPNPhase2Policy(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPNPhase2Policy model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    encryption_algorithm = JSONArrayField(
        base_field=models.CharField(choices=choices.EncryptionAlgorithmChoices),
        blank=True,
        null=True,
    )
    integrity_algorithm = JSONArrayField(
        base_field=models.CharField(choices=choices.IntegrityAlgorithmChoices),
        blank=True,
        null=True,
    )
    pfs_group = JSONArrayField(
        base_field=models.CharField(choices=choices.DhGroupChoices),
        blank=True,
        null=True,
        verbose_name="PFS group",
    )
    lifetime = models.PositiveIntegerField(blank=True, null=True, verbose_name="Lifetime (seconds)")
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_phase_2_policies",
        blank=True,
        null=True,
    )

    clone_fields = [
        "description",
        "encryption_algorithm",
        "integrity_algorithm",
        "pfs_group",
        "lifetime",
    ]

    class Meta:
        """Meta class for VPNPhase2Policy."""

        ordering = ("name",)
        verbose_name = "VPN Phase 2 Policy"
        verbose_name_plural = "VPN Phase 2 Policies"

    def __str__(self):
        """Stringify instance."""
        return self.name


@extras_features("graphql")
class VPNProfilePhase1PolicyAssignment(BaseModel):
    vpn_profile = models.ForeignKey(
        "vpn.VPNProfile", on_delete=models.CASCADE, related_name="vpn_profile_phase1_policy_assignments"
    )
    vpn_phase1_policy = models.ForeignKey(
        "vpn.VPNPhase1Policy", on_delete=models.CASCADE, related_name="vpn_profile_phase1_policy_assignments"
    )
    weight = models.PositiveIntegerField(default=100, help_text="Higher weights appear later in the list")
    is_metadata_associable_model = False
    documentation_static_path = "docs/user-guide/core-data-model/vpn/vpnprofile.html"

    class Meta:
        unique_together = ["vpn_profile", "vpn_phase1_policy"]
        ordering = ["weight", "vpn_profile", "vpn_phase1_policy"]

    def __str__(self):
        return f"{self.vpn_profile}: {self.vpn_phase1_policy}"


@extras_features("graphql")
class VPNProfilePhase2PolicyAssignment(BaseModel):
    vpn_profile = models.ForeignKey(
        "vpn.VPNProfile", on_delete=models.CASCADE, related_name="vpn_profile_phase2_policy_assignments"
    )
    vpn_phase2_policy = models.ForeignKey(
        "vpn.VPNPhase2Policy", on_delete=models.CASCADE, related_name="vpn_profile_phase2_policy_assignments"
    )
    weight = models.PositiveIntegerField(default=100, help_text="Higher weights appear later in the list")
    is_metadata_associable_model = False
    documentation_static_path = "docs/user-guide/core-data-model/vpn/vpnprofile.html"

    class Meta:
        unique_together = ["vpn_profile", "vpn_phase2_policy"]
        ordering = ["weight", "vpn_profile", "vpn_phase2_policy"]

    def __str__(self):
        return f"{self.vpn_profile}: {self.vpn_phase2_policy}"


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "locations",
    "webhooks",
)
class VPNGroup(PrimaryModel):  # pylint: disable=too-many-ancestors
    """A pool of VPN identifiers, such as VXLAN VNIs, from which VPNs get their identifier."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        related_name="vpn_groups",
        blank=True,
        null=True,
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_groups",
        blank=True,
        null=True,
    )
    service_type = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        choices=choices.VPNServiceTypeChoices,
        blank=True,
        help_text="Optional service type of the VPNs in this group, for example VXLAN-EVPN.",
    )
    range = PositiveRangeNumberTextField(
        min_boundary=choices.VPNServiceTypeChoices.VXLAN_VNI_MIN,
        max_boundary=choices.VPNServiceTypeChoices.VXLAN_VNI_MAX,
        help_text="Permitted VPN ID range(s) as a comma-separated list, for example '10000-19999,30000'.",
    )

    clone_fields = ["description", "location", "tenant", "service_type", "range"]

    class Meta:
        ordering = ("name",)
        verbose_name = "VPN group"
        verbose_name_plural = "VPN groups"

    def __str__(self):
        return self.name

    @property
    def range_intervals(self):
        """The group's range as sorted, inclusive `(start, end)` intervals, without expanding it."""
        return parse_numeric_range_to_intervals(self.range)

    def free_vpn_id_intervals(self):
        """
        Return the identifiers in the group's range that no VPN in the group uses, as sorted, inclusive
        `(start, end)` intervals.

        This takes one query for the identifiers in use and never expands the range, so its cost grows with the number
        of VPNs in the group, not with the size of the range.
        """
        used_ids = iter(
            self.vpns.filter(vpn_id_numeric__isnull=False)
            .order_by("vpn_id_numeric")
            .values_list("vpn_id_numeric", flat=True)
        )
        used_id = next(used_ids, None)
        free_intervals = []
        for start, end in self.range_intervals:
            # Skip any identifiers in use below this interval, such as ones outside the range.
            while used_id is not None and used_id < start:
                used_id = next(used_ids, None)
            while used_id is not None and used_id <= end:
                if start < used_id:
                    free_intervals.append((start, used_id - 1))
                start = used_id + 1
                used_id = next(used_ids, None)
            if start <= end:
                free_intervals.append((start, end))
        return free_intervals

    def iter_available_vpn_ids(self):
        """Yield the identifiers in the group's range that no VPN in the group uses, lowest first, one at a time."""
        for start, end in self.free_vpn_id_intervals():
            yield from range(start, end + 1)

    def get_next_available_vpn_id(self):
        """Return the lowest identifier in the group's range that no VPN in the group uses, or None if all are used."""
        free_intervals = self.free_vpn_id_intervals()
        return free_intervals[0][0] if free_intervals else None

    def clean(self):
        super().clean()

        if self.location is not None:
            if ContentType.objects.get_for_model(self) not in self.location.location_type.content_types.all():
                raise ValidationError(
                    {"location": f'VPN groups may not associate to locations of type "{self.location.location_type}".'}
                )

        if self.present_in_database:
            self._validate_existing_vpns()

    def _validate_existing_vpns(self):
        """The range and service type must still allow every VPN already in this group."""
        try:
            range_intervals = self.range_intervals
        except (TypeError, ValueError):
            # The range itself is invalid; clean_fields() has already reported that on the "range" field.
            pass
        else:
            vpn_ids = self.vpns.filter(vpn_id_numeric__isnull=False).values_list("vpn_id_numeric", flat=True)
            out_of_range_ids = [
                vpn_id for vpn_id in vpn_ids if not any(start <= vpn_id <= end for start, end in range_intervals)
            ]
            if out_of_range_ids:
                raise ValidationError(
                    {
                        "range": "VPN group range may not be re-sized due to existing VPNs "
                        f"(IDs: {format_numeric_range(compress_range(out_of_range_ids))})."
                    }
                )

        if self.service_type and self.vpns.exclude(service_type=self.service_type).exists():
            raise ValidationError(
                {"service_type": "VPN group service type may not be changed due to existing VPNs of another type."}
            )


def numeric_vpn_id(vpn_id):
    """Return the integer value of a VPN identifier written with the digits 0-9 only, otherwise None.

    `int()` alone is too lenient here: it also accepts `"+100"`, `"1_000"`, surrounding whitespace and
    non-ASCII digits such as Arabic-Indic or fullwidth digits, none of which are a valid way to write an
    identifier such as a VNI.
    """
    if isinstance(vpn_id, str) and vpn_id.isascii() and vpn_id.isdigit():
        return int(vpn_id)
    return None


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "statuses",
    "webhooks",
)
class VPN(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPN model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    vpn_group = models.ForeignKey(
        to="vpn.VPNGroup",
        on_delete=models.PROTECT,
        related_name="vpns",
        blank=True,
        null=True,
        verbose_name="VPN group",
    )
    vpn_id = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True, verbose_name="Identifier")
    # Kept in sync with vpn_id by save() and by VPNQuerySet's bulk_create() and bulk_update(), for numeric filtering
    # and ordering, and for keeping identifiers unique within a VPN group. QuerySet.update() and raw SQL leave it stale.
    vpn_id_numeric = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        editable=False,
        db_index=True,
        verbose_name="Numeric identifier",
        help_text="Set automatically when the identifier is written with the digits 0-9 only.",
    )
    vpn_profile = models.ForeignKey(
        to="vpn.VPNProfile",
        on_delete=models.PROTECT,
        related_name="vpns",
        default=None,
        blank=True,
        null=True,
        verbose_name="VPN Profile",
    )
    role = RoleField(blank=True, null=True)
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpns",
        blank=True,
        null=True,
    )
    service_type = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        choices=choices.VPNServiceTypeChoices,
        blank=True,
        help_text="Optional classification of this VPN service, for example IPSec or VXLAN-EVPN.",
    )
    # Nullable to support backwards-compatible migration of pre-existing VPN rows.
    status = StatusField(
        blank=True,
        null=True,
    )
    extra_attributes = models.JSONField(
        blank=True,
        default=dict,
        help_text="Free-form scalar service metadata only; not for references to real Nautobot objects.",
    )

    clone_fields = [
        "description",
        "vpn_group",
        "vpn_id",
        "vpn_profile",
        "role",
        "tenant",
        "service_type",
        "status",
        "extra_attributes",
    ]

    # Without this, the natural key would come from the first unique constraint, (vpn_group, vpn_id_numeric).
    natural_key_field_names = ["name"]
    objects = BaseManager.from_queryset(VPNQuerySet)()

    class Meta:
        """Meta class for VPN."""

        ordering = ("name",)
        verbose_name = "VPN"
        constraints = [
            # No `condition`, because MySQL ignores conditions on constraints. NULLs never match each other, so VPNs
            # outside a group, or without a numeric identifier, are not affected.
            models.UniqueConstraint(
                fields=["vpn_group", "vpn_id_numeric"],
                name="vpn_vpn_unique_vpn_group_vpn_id_numeric",
                violation_error_message="A VPN with this identifier already exists in this VPN group.",
            ),
        ]

    def __str__(self):
        """Stringify instance."""
        return self.name

    @property
    def can_add_termination(self):
        """P2P VPN services are limited to two terminations."""
        if self.service_type in choices.VPNServiceTypeChoices.P2P:
            return self.vpn_terminations.count() < 2
        return True

    def clean(self):
        super().clean()

        # full_clean() checks the unique constraint on (vpn_group, vpn_id_numeric) after clean(), so set it here too.
        self.vpn_id_numeric = self._get_vpn_id_numeric()

        if self.service_type in choices.VPNServiceTypeChoices.VXLAN_TYPES:
            if not self.vpn_id:
                raise ValidationError({"vpn_id": "Identifier is required for VXLAN-based VPN services."})

            vni = numeric_vpn_id(self.vpn_id)
            if vni is None:
                raise ValidationError(
                    {
                        "vpn_id": "Identifier must be a numeric VNI using only the digits 0-9 for VXLAN-based VPN services."
                    }
                )

            if not (choices.VPNServiceTypeChoices.VXLAN_VNI_MIN <= vni <= choices.VPNServiceTypeChoices.VXLAN_VNI_MAX):
                raise ValidationError(
                    {
                        "vpn_id": (
                            f"VNI must be between {choices.VPNServiceTypeChoices.VXLAN_VNI_MIN} "
                            f"and {choices.VPNServiceTypeChoices.VXLAN_VNI_MAX}."
                        )
                    }
                )

        if self.vpn_group is not None:
            vpn_id = numeric_vpn_id(self.vpn_id)
            if vpn_id is None or str(vpn_id) != self.vpn_id:
                raise ValidationError(
                    {
                        "vpn_id": "Identifier must be a number using only the digits 0-9, without leading zeros, "
                        "for a VPN in a VPN group."
                    }
                )

            if not any(start <= vpn_id <= end for start, end in self.vpn_group.range_intervals):
                raise ValidationError(
                    {"vpn_id": f"Identifier is not contained in VPN group range ({self.vpn_group.range})."}
                )

            if self.vpn_group.service_type and self.service_type != self.vpn_group.service_type:
                raise ValidationError(
                    {
                        "service_type": f'Service type must be "{self.vpn_group.get_service_type_display()}" '
                        f'to match VPN group "{self.vpn_group}".'
                    }
                )

    def _get_vpn_id_numeric(self):
        """Return the value of vpn_id_numeric for the current vpn_id."""
        # Use vpn_id as the database stores it: code that skips validation may set it as a number, which is saved as text.
        vpn_id_numeric = numeric_vpn_id(str(self.vpn_id))
        if vpn_id_numeric is not None and vpn_id_numeric > models.BigIntegerField.MAX_BIGINT:
            # Non-VXLAN identifiers can be longer than the column allows; leave those out of numeric lookups.
            return None
        return vpn_id_numeric

    def save(self, *args, **kwargs):
        self.vpn_id_numeric = self._get_vpn_id_numeric()
        # With update_fields, Django saves only the fields listed, so save vpn_id_numeric along with vpn_id.
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = with_vpn_id_numeric(kwargs["update_fields"])
        super().save(*args, **kwargs)


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "statuses",
    "webhooks",
)
class VPNTunnel(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPNTunnel model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    tunnel_id = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True, verbose_name="Tunnel ID")
    vpn_profile = models.ForeignKey(
        to="vpn.VPNProfile",
        on_delete=models.PROTECT,
        related_name="vpn_tunnels",
        blank=True,
        null=True,
        verbose_name="VPN Profile",
    )
    vpn = models.ForeignKey(
        to="vpn.VPN",
        on_delete=models.CASCADE,
        related_name="vpn_tunnels",
        blank=True,
        null=True,
        verbose_name="VPN",
        help_text="VPN to which this tunnel belongs",
    )
    role = RoleField(blank=True, null=True)
    status = StatusField(blank=False, null=False)
    secrets_group = models.ForeignKey(
        to="extras.SecretsGroup",
        on_delete=models.SET_NULL,
        related_name="vpn_tunnels",
        default=None,
        blank=True,
        null=True,
    )
    encapsulation = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        choices=choices.EncapsulationChoices,
        blank=True,
    )
    endpoint_a = models.ForeignKey(
        to="vpn.VPNTunnelEndpoint",
        on_delete=models.SET_NULL,
        related_name="endpoint_a_vpn_tunnels",
        blank=True,
        null=True,
        verbose_name="Endpoint A",
        help_text="Tunnel termination A",
    )
    endpoint_z = models.ForeignKey(
        to="vpn.VPNTunnelEndpoint",
        on_delete=models.SET_NULL,
        related_name="endpoint_z_vpn_tunnels",
        blank=True,
        null=True,
        verbose_name="Endpoint Z",
        help_text="Tunnel termination Z",
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_tunnels",
        blank=True,
        null=True,
    )

    clone_fields = [
        "description",
        "vpn",
        "tunnel_id",
        "encapsulation",
        "endpoint_a",
        "endpoint_z",
        "status",
        "vpn_profile",
        "tenant",
        "role",
    ]

    class Meta:
        """Meta class for VPNTunnel."""

        ordering = ("name",)
        verbose_name = "VPN Tunnel"

    def __str__(self):
        """Stringify instance."""
        return self.name

    def clean(self):
        super().clean()
        if self.endpoint_a and self.endpoint_z and self.endpoint_a == self.endpoint_z:
            raise ValidationError("Endpoint A and Endpoint Z cannot be the same.")


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class VPNTunnelEndpoint(PrimaryModel):  # pylint: disable=too-many-ancestors
    """VPNTunnelEndpoint model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, editable=False)
    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.CASCADE,
        related_name="vpn_tunnel_endpoints",
        blank=True,
        null=True,
        verbose_name="Device",
    )
    source_interface = models.OneToOneField(
        to="dcim.Interface",
        on_delete=models.CASCADE,
        related_name="vpn_tunnel_endpoints_src_int",
        blank=True,
        null=True,
        verbose_name="Source Interface",
    )
    source_ipaddress = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.SET_NULL,
        related_name="vpn_tunnel_endpoints_src_ip",
        blank=True,
        null=True,
        verbose_name="Source IP Address",
        help_text="Mutually Exclusive with Source FQDN.",
    )
    source_fqdn = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
        verbose_name="Source FQDN",
        help_text="Mutually Exclusive with Source IP Address",
    )
    tunnel_interface = models.OneToOneField(
        to="dcim.Interface",
        on_delete=models.SET_NULL,
        related_name="vpn_tunnel_endpoints_tunnel",
        blank=True,
        null=True,
        verbose_name="Tunnel Interface",
    )
    vpn_profile = models.ForeignKey(
        to="vpn.VPNProfile",
        on_delete=models.PROTECT,
        related_name="vpn_tunnel_endpoints",
        blank=True,
        null=True,
        verbose_name="VPN Profile",
    )
    role = RoleField(blank=True, null=True)
    protected_prefixes = models.ManyToManyField(
        to="ipam.Prefix",
        related_name="vpn_tunnel_endpoints",
        blank=True,
        verbose_name="Protected Prefixes",
    )
    protected_prefixes_dg = models.ManyToManyField(
        to="extras.DynamicGroup",
        related_name="vpn_tunnel_endpoints",
        blank=True,
        verbose_name="Protected Prefixes Dynamic Group",
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.SET_NULL,
        related_name="vpn_tunnel_endpoints",
        blank=True,
        null=True,
    )

    clone_fields = [
        "vpn_profile",
        "device",
        "source_interface",
        "source_ipaddress",
        "source_fqdn",
        "protected_prefixes",
        "protected_prefixes_dg",
    ]

    natural_key_field_names = ["pk"]  # TODO: name is not unique, nor are there any uniqueness criteria on this model?

    class Meta:
        """Meta class for VPNTunnelEndpoint."""

        ordering = ("name",)
        verbose_name = "VPN Tunnel Endpoint"

    def _name(self):
        """Dynamic name field."""
        if self.source_interface:
            parent_intf = f"{self.source_interface.parent.name} {self.source_interface.name}"
            if self.source_ipaddress:
                return f"{parent_intf} ({self.source_ipaddress.address})"
            return parent_intf
        return self.source_fqdn

    def __str__(self):
        """Stringify instance."""
        return self.name

    def clean(self):
        super().clean()
        if self.source_ipaddress and self.source_fqdn:
            raise ValidationError("Source IP Address and Source FQDN are mutually exclusive fields. Select only one.")
        if not any([self.source_interface, self.source_ipaddress, self.source_fqdn]):
            raise ValidationError("Source Interface or Source IP Address or Source FQDN Is required.")
        if self.source_interface and not self.source_interface.parent:
            raise ValidationError("Source Interface must belong to a device.")
        if (
            self.source_ipaddress
            and self.source_interface
            and (self.source_ipaddress not in self.source_interface.ip_addresses.all())
        ):
            raise ValidationError("Source IP address must be assigned to Source Interface.")
        if (
            self.tunnel_interface
            and self.source_interface
            and (self.tunnel_interface not in self.source_interface.parent.all_interfaces)
        ):
            raise ValidationError("Tunnel Interface and Source Interface must be on the same device")

    def save(self, *args, **kwargs):
        if self.source_interface:
            self.device = self.source_interface.parent
        self.name = self._name()
        super().save(*args, **kwargs)


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class VPNTermination(PrimaryModel):
    """Bind a VPN service to exactly one VLAN, Interface, or VMInterface."""

    natural_key_field_names = ["pk"]

    vpn = models.ForeignKey(
        to="vpn.VPN",
        on_delete=models.CASCADE,
        related_name="vpn_terminations",
    )
    vlan = models.ForeignKey(
        to="ipam.VLAN",
        on_delete=models.CASCADE,
        related_name="vpn_terminations",
        blank=True,
        null=True,
    )
    interface = models.ForeignKey(
        to="dcim.Interface",
        on_delete=models.CASCADE,
        related_name="vpn_terminations",
        blank=True,
        null=True,
    )
    vm_interface = models.ForeignKey(
        to="virtualization.VMInterface",
        on_delete=models.CASCADE,
        related_name="vpn_terminations",
        blank=True,
        null=True,
    )

    clone_fields = ["vpn"]

    class Meta:
        ordering = ("vpn__name",)
        verbose_name = "VPN Termination"
        verbose_name_plural = "VPN Terminations"
        constraints = [
            models.UniqueConstraint(
                fields=["vlan"],
                name="vpn_vpntermination_unique_vlan",
            ),
            models.UniqueConstraint(
                fields=["interface"],
                name="vpn_vpntermination_unique_interface",
            ),
            models.UniqueConstraint(
                fields=["vm_interface"],
                name="vpn_vpntermination_unique_vm_interface",
            ),
        ]

    def __str__(self):
        if self.pk and self.assigned_object:
            return f"{self.assigned_object} <> {self.vpn}"
        return super().__str__()

    @property
    def assigned_object(self):
        return self.vlan or self.interface or self.vm_interface

    @property
    def assigned_object_type(self):
        if self.vlan:
            return "ipam.vlan"
        if self.interface:
            return "dcim.interface"
        if self.vm_interface:
            return "virtualization.vminterface"
        return None

    @property
    def assigned_object_parent(self):
        if self.interface:
            return self.interface.device
        if self.vm_interface:
            return self.vm_interface.virtual_machine
        if self.vlan:
            return self.vlan.vlan_group
        return None

    def clean(self):
        super().clean()

        selected = [obj for obj in (self.vlan, self.interface, self.vm_interface) if obj is not None]
        if len(selected) != 1:
            raise ValidationError("Exactly one of vlan, interface, or vm_interface must be set.")

        duplicate_fields = {
            "vlan": self.vlan,
            "interface": self.interface,
            "vm_interface": self.vm_interface,
        }
        for field_name, value in duplicate_fields.items():
            if value is None:
                continue
            if self.__class__.objects.exclude(pk=self.pk).filter(**{field_name: value}).exists():
                raise ValidationError({field_name: "This object is already assigned to another VPN termination."})

        if self.vpn_id is None:
            return

        if self.vpn.service_type in choices.VPNServiceTypeChoices.P2P:
            count = self.vpn.vpn_terminations.exclude(pk=self.pk).count()
            if count >= 2:
                raise ValidationError(
                    f"{self.vpn.get_service_type_display()} VPNs cannot have more than 2 terminations."
                )
