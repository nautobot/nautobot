import contextvars
import heapq
import logging
import operator
from typing import Optional

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import MultipleObjectsReturned, ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils.functional import cached_property
import netaddr

from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.core.forms.utils import parse_numeric_range, parse_numeric_range_to_intervals
from nautobot.core.models import BaseManager, BaseModel
from nautobot.core.models.fields import JSONArrayField, PositiveRangeNumberTextField
from nautobot.core.models.generics import OrganizationalModel, PrimaryModel
from nautobot.core.models.utils import array_to_string
from nautobot.core.utils.data import UtilizationData
from nautobot.core.utils.deprecation import warn_deprecated_at_caller
from nautobot.dcim.models import Device, Interface, VirtualDeviceContext
from nautobot.dcim.utils import is_host_interface_ip
from nautobot.extras.models import RoleField, StatusField
from nautobot.extras.utils import extras_features
from nautobot.ipam import choices, constants
from nautobot.virtualization.models import VirtualMachine, VMInterface

from .fields import VarbinaryIPField
from .querysets import IPAddressQuerySet, IPAddressRangeQuerySet, PrefixQuerySet, RIRQuerySet, VLANQuerySet
from .validators import DNSValidator

__all__ = (
    "RIR",
    "VLAN",
    "VRF",
    "IPAddress",
    "IPAddressRange",
    "IPAddressToInterface",
    "Namespace",
    "Prefix",
    "PrefixLocationAssignment",
    "RouteTarget",
    "Service",
    "VLANGroup",
    "VLANLocationAssignment",
    "VRFDeviceAssignment",
    "VRFPrefixAssignment",
)


logger = logging.getLogger(__name__)


default_namespace_pk = contextvars.ContextVar("default_namespace_pk", default=None)


class NamespaceParentedModelMixin:
    """
    Shared behavior for models that live inside a Namespace and whose parent Prefix
    is auto-resolved from one or more bare host values (IPAddress, IPAddressRange).

    Handles namespace resolution, closest-parent lookup, and change-tracking
    snapshots of parent_id plus the host fields declared by the subclass.
    """

    #: VarbinaryIP field names to snapshot for change detection. parent_id is always tracked.
    _change_tracked_host_fields = ()

    def __init__(self, *args, namespace=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._parent_id = None
        self._closest_parent_cache = {}
        for field_name in self._change_tracked_host_fields:
            setattr(self, f"_{field_name}", None)
        if namespace is not None and not self.present_in_database:
            self._provided_namespace = namespace

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # Cache original values so clean()/save() can detect edits to immutable fields.
        tracked = set(cls._change_tracked_host_fields)
        for field_name, value in zip(field_names, values, strict=True):
            if field_name == "parent_id":
                instance._parent_id = value
            elif field_name in tracked:
                setattr(instance, f"_{field_name}", value)
        return instance

    def save(self, *args, **kwargs):
        self.clean()  # MUST do data fixup (parent resolution, normalization) before saving
        super().save(*args, **kwargs)
        self._snapshot_tracked_fields()

    def _snapshot_tracked_fields(self):
        """Re-cache field values after save so later edits to immutable fields are detectable."""
        self._parent_id = self.parent_id
        for field_name in self._change_tracked_host_fields:
            setattr(self, f"_{field_name}", getattr(self, field_name))

    @property
    def namespace(self):
        """The Namespace this object belongs to, which is its parent Prefix's Namespace once saved.

        Setting a Namespace clears `parent`, so that `clean()` re-resolves it within that Namespace.
        """
        # if a namespace was explicitly set, use it
        if getattr(self, "_provided_namespace", None):
            return self._provided_namespace
        if self.parent_id is not None:
            return self.parent.namespace
        return get_default_namespace()

    @namespace.setter
    def namespace(self, namespace):
        if namespace:
            self.parent = None
        self._provided_namespace = namespace

    @property
    def _namespace(self):
        """Deprecated alias of `namespace`."""
        warn_deprecated_at_caller(
            "`_namespace` is deprecated, and will be removed in a future Nautobot release. Use `namespace` instead."
        )
        return self.namespace

    @_namespace.setter
    def _namespace(self, namespace):
        warn_deprecated_at_caller(
            "`_namespace` is deprecated, and will be removed in a future Nautobot release. Use `namespace` instead."
        )
        self.namespace = namespace

    def _get_closest_parent(self, host):
        """
        Return the narrowest Prefix in this object's namespace containing `host`.
        Returns None for an empty host; raises ValidationError when no containing
        Prefix exists in the namespace. Memoized per (namespace, host).
        """
        empty_values = [None, b"", ""]
        if host in empty_values:
            return None
        namespace = self.namespace
        cache_key = (namespace.pk, host)
        if cache_key in self._closest_parent_cache:
            return self._closest_parent_cache[cache_key]
        try:
            parent = Prefix.objects.filter(namespace=namespace).get_closest_parent(host, include_self=True)
        except Prefix.DoesNotExist as e:
            raise ValidationError(
                {"namespace": f"No suitable parent Prefix for {host} exists in Namespace {namespace}"}
            ) from e
        self._closest_parent_cache[cache_key] = parent
        return parent


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "locations",
    "webhooks",
)
class Namespace(PrimaryModel):
    """Container for unique IPAM objects."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True, db_index=True)
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        related_name="namespaces",
        blank=True,
        null=True,
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="namespaces",
        blank=True,
        null=True,
    )

    @property
    def ip_addresses(self):
        """Return all IPAddresses associated to this Namespace through their parent Prefix."""
        return IPAddress.objects.filter(parent__namespace=self).distinct()

    @property
    def ip_address_ranges(self):
        """Return all IPAddressRanges associated to this Namespace through their parent Prefix."""
        return IPAddressRange.objects.filter(parent__namespace=self).distinct()

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        if self.name == "Global":
            default_namespace_pk.set(None)
        super().delete(*args, **kwargs)


def get_default_namespace():
    """Return the Global namespace.

    Because this has no access to historical models, this MUST NOT be called during migrations.
    """
    obj, _ = Namespace.objects.get_or_create(
        name="Global", defaults={"description": "Default Global namespace. Created by Nautobot."}
    )
    return obj


def get_default_namespace_pk():
    """Return the PK of the Global namespace for use in default value for foreign keys."""
    pk = default_namespace_pk.get()
    if pk is None:
        # MUST NEVER HAPPEN DURING MIGRATIONS, because get_default_namespace() doesn't use historical models.
        # This is accommodated in migration ipam__0030 to directly set default_namespace_pk *from* the historical model
        # but any other migrations using this function may need to implement similar workarounds.
        pk = get_default_namespace().pk
        default_namespace_pk.set(pk)

    return pk


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "statuses",
    "webhooks",
)
class VRF(PrimaryModel):
    """
    A virtual routing and forwarding (VRF) table represents a discrete layer three forwarding domain (e.g. a routing
    table). Prefixes and IPAddresses can optionally be assigned to VRFs. (Prefixes and IPAddresses not assigned to a VRF
    are said to exist in the "global" table.)
    """

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, db_index=True)
    rd = models.CharField(  # ruff: ignore[django-nullable-model-string-field]  # see below
        max_length=constants.VRF_RD_MAX_LENGTH,
        blank=True,
        null=True,  # because rd is optional but part of a uniqueness constraint
        verbose_name="Route distinguisher",
        help_text="Unique route distinguisher (as defined in RFC 4364)",
    )
    status = StatusField(blank=True, null=True)
    namespace = models.ForeignKey(
        "ipam.Namespace",
        on_delete=models.PROTECT,
        related_name="vrfs",
        default=get_default_namespace_pk,
    )
    devices = models.ManyToManyField(
        to="dcim.Device",
        related_name="vrfs",
        through="ipam.VRFDeviceAssignment",
        through_fields=("vrf", "device"),
    )
    virtual_machines = models.ManyToManyField(
        to="virtualization.VirtualMachine",
        related_name="vrfs",
        through="ipam.VRFDeviceAssignment",
        through_fields=("vrf", "virtual_machine"),
    )
    virtual_device_contexts = models.ManyToManyField(
        to="dcim.VirtualDeviceContext",
        related_name="vrfs",
        through="ipam.VRFDeviceAssignment",
        through_fields=("vrf", "virtual_device_context"),
    )
    prefixes = models.ManyToManyField(
        to="ipam.Prefix",
        related_name="vrfs",
        through="ipam.VRFPrefixAssignment",
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="vrfs",
        blank=True,
        null=True,
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    import_targets = models.ManyToManyField(to="ipam.RouteTarget", related_name="importing_vrfs", blank=True)
    export_targets = models.ManyToManyField(to="ipam.RouteTarget", related_name="exporting_vrfs", blank=True)

    clone_fields = [
        "tenant",
        "description",
    ]

    class Meta:
        ordering = ("namespace", "name", "rd")  # (name, rd) may be non-unique
        unique_together = [
            ["namespace", "rd"],
            # TODO: desirable in the future, but too-strict for 1.x-to-2.0 data migrations,
            #       where multiple different-RD VRFs with the same name may already exist.
            # ["namespace", "name"],
        ]
        indexes = [
            models.Index(fields=("namespace", "name", "rd")),
        ]
        verbose_name = "VRF"
        verbose_name_plural = "VRFs"

    def __str__(self):
        return self.display or super().__str__()

    @property
    def display(self):
        if self.namespace:
            return f"{self.namespace}: ({self.name})"
        return self.name

    def add_device(self, device, rd="", name=""):
        """
        Add a `device` to this VRF, optionally overloading `rd` and `name`.

        If `rd` or `name` are not provided, the values from this VRF will be inherited.

        Args:
            device (Device): Device instance
            rd (str): (Optional) RD of the VRF when associated with this Device
            name (str): (Optional) Name of the VRF when associated with this Device

        Returns:
            VRFDeviceAssignment instance
        """
        instance = self.devices.through(vrf=self, device=device, rd=rd, name=name)
        instance.validated_save()
        return instance

    add_device.alters_data = True

    def remove_device(self, device):
        """
        Remove a `device` from this VRF.

        Args:
            device (Device): Device instance

        Returns:
            tuple (int, dict): Number of objects deleted and a dict with number of deletions.
        """
        instance = self.devices.through.objects.get(vrf=self, device=device)
        return instance.delete()

    remove_device.alters_data = True

    def add_virtual_machine(self, virtual_machine, rd="", name=""):
        """
        Add a `virtual_machine` to this VRF, optionally overloading `rd` and `name`.

        If `rd` or `name` are not provided, the values from this VRF will be inherited.

        Args:
            virtual_machine (VirtualMachine): VirtualMachine instance
            rd (str): (Optional) RD of the VRF when associated with this VirtualMachine
            name (str): (Optional) Name of the VRF when associated with this VirtualMachine

        Returns:
            VRFDeviceAssignment instance
        """
        instance = self.virtual_machines.through(vrf=self, virtual_machine=virtual_machine, rd=rd, name=name)
        instance.validated_save()
        return instance

    add_virtual_machine.alters_data = True

    def remove_virtual_machine(self, virtual_machine):
        """
        Remove a `virtual_machine` from this VRF.

        Args:
            virtual_machine (VirtualMachine): VirtualMachine instance

        Returns:
            tuple (int, dict): Number of objects deleted and a dict with number of deletions.
        """
        instance = self.virtual_machines.through.objects.get(vrf=self, virtual_machine=virtual_machine)
        return instance.delete()

    remove_virtual_machine.alters_data = True

    def add_virtual_device_context(self, virtual_device_context, rd="", name=""):
        """
        Add a `virtual_device_context` to this VRF, optionally overloading `rd` and `name`.

        If `rd` or `name` are not provided, the values from this VRF will be inherited.

        Args:
            virtual_device_context (VirtualDeviceContext): VirtualDeviceContext instance
            rd (str): (Optional) RD of the VRF when associated with this VirtualDeviceContext
            name (str): (Optional) Name of the VRF when associated with this VirtualDeviceContext

        Returns:
            VRFDeviceAssignment instance
        """
        instance = self.virtual_device_contexts.through(
            vrf=self, virtual_device_context=virtual_device_context, rd=rd, name=name
        )
        instance.validated_save()
        return instance

    add_virtual_device_context.alters_data = True

    def remove_virtual_device_context(self, virtual_device_context):
        """
        Remove a `virtual_device_context` from this VRF.

        Args:
            virtual_device_context (VirtualDeviceContext): VirtualDeviceContext instance

        Returns:
            tuple (int, dict): Number of objects deleted and a dict with number of deletions.
        """
        instance = self.virtual_device_contexts.through.objects.get(
            vrf=self, virtual_device_context=virtual_device_context
        )
        return instance.delete()

    remove_virtual_device_context.alters_data = True

    def add_prefix(self, prefix):
        """
        Add a `prefix` to this VRF. Each object must be in the same Namespace.

        Args:
            prefix (Prefix): Prefix instance

        Returns:
            VRFPrefixAssignment instance
        """
        instance = self.prefixes.through(vrf=self, prefix=prefix)
        instance.validated_save()
        return instance

    add_prefix.alters_data = True

    def remove_prefix(self, prefix):
        """
        Remove a `prefix` from this VRF.

        Args:
            prefix (Prefix): Prefix instance

        Returns:
            tuple (int, dict): Number of objects deleted and a dict with number of deletions.
        """
        instance = self.prefixes.through.objects.get(vrf=self, prefix=prefix)
        return instance.delete()

    remove_prefix.alters_data = True


def interfaces_assigned_to_vrf(vrf, parent):
    """Return the interfaces on `parent` (Device or VirtualMachine) that still reference `vrf`."""
    if isinstance(parent, Device):
        return parent.all_interfaces.filter(vrf=vrf)
    if isinstance(parent, (VirtualMachine, VirtualDeviceContext)):
        return parent.interfaces.filter(vrf=vrf)
    return Interface.objects.none()


@extras_features("graphql")
class VRFDeviceAssignment(BaseModel):
    vrf = models.ForeignKey("ipam.VRF", on_delete=models.CASCADE, related_name="device_assignments")
    device = models.ForeignKey(
        "dcim.Device", null=True, blank=True, on_delete=models.CASCADE, related_name="vrf_assignments"
    )
    virtual_machine = models.ForeignKey(
        "virtualization.VirtualMachine", null=True, blank=True, on_delete=models.CASCADE, related_name="vrf_assignments"
    )
    virtual_device_context = models.ForeignKey(
        "dcim.VirtualDeviceContext", null=True, blank=True, on_delete=models.CASCADE, related_name="vrf_assignments"
    )
    rd = models.CharField(  # ruff: ignore[django-nullable-model-string-field]  # see below
        max_length=constants.VRF_RD_MAX_LENGTH,
        blank=True,
        null=True,  # because rd is optional but (will be) part of a uniqueness constraint
        verbose_name="Route distinguisher",
        help_text="Unique route distinguisher (as defined in RFC 4364)",
    )
    name = models.CharField(blank=True, max_length=CHARFIELD_MAX_LENGTH)
    is_metadata_associable_model = False

    class Meta:
        verbose_name = "VRF-device assignment"
        # Use the local FK columns so the default ordering does not join into
        # the vrf/device/vm/vdc tables to evaluate their own orderings.
        ordering = ["vrf_id", "device_id", "virtual_machine_id", "virtual_device_context_id"]
        unique_together = [
            ["vrf", "device"],
            ["vrf", "virtual_machine"],
            ["vrf", "virtual_device_context"],
            # TODO: desirable in the future, but too strict for 1.x-to-2.0 data migrations,
            #       as multiple "cleanup" VRFs in different cleanup namespaces might be assigned to a single device/VM.
            # ["device", "rd", "name"],
            # ["virtual_machine", "rd", "name"],
            # ["virtual_device_context", "rd", "name"],
        ]

    def __str__(self):
        return f"{self.vrf} [{self.parent}] (rd: {self.rd}, name: {self.name})"

    @property
    def parent(self):
        return self.device or self.virtual_machine or self.virtual_device_context

    def clean(self):
        super().clean()

        # If RD is not set, inherit it from `vrf.rd`.
        if not self.rd:
            self.rd = self.vrf.rd

        # If name is not set, inherit it from `vrf.name`.
        if not self.name:
            self.name = self.vrf.name

        # A VRF must belong to a Device *or* to a VirtualMachine *or* to a Virtual Device Context.
        if all([self.device, self.virtual_machine]):
            raise ValidationError(
                "A VRFDeviceAssignment entry cannot be associated with both a device and a virtual machine."
            )
        if all([self.device, self.virtual_device_context]):
            raise ValidationError(
                "A VRFDeviceAssignment entry cannot be associated with both a device and a virtual device context."
            )
        if all([self.virtual_machine, self.virtual_device_context]):
            raise ValidationError(
                "A VRFDeviceAssignment entry cannot be associated with both a virtual machine and a virtual device context."
            )
        if not any([self.device, self.virtual_machine, self.virtual_device_context]):
            raise ValidationError(
                "A VRFDeviceAssignment entry must be associated with a device, a virtual machine, or a virtual device context."
            )

    clean.alters_data = True

    def delete(self, *args, **kwargs):
        """Block removing a VRF from a Device, VirtualMachine, or VDC while its interfaces still use the VRF."""
        interfaces = interfaces_assigned_to_vrf(self.vrf, self.parent)
        if interfaces.exists():
            raise models.ProtectedError(
                msg=(
                    f"Cannot remove VRF {self.vrf} from {self.parent} because it is still assigned to one or more "
                    "of its interfaces. Remove the VRF from those interfaces first."
                ),
                protected_objects=set(interfaces),
            )
        return super().delete(*args, **kwargs)


@extras_features("graphql")
class VRFPrefixAssignment(BaseModel):
    vrf = models.ForeignKey("ipam.VRF", on_delete=models.CASCADE, related_name="+")
    prefix = models.ForeignKey("ipam.Prefix", on_delete=models.CASCADE, related_name="vrf_assignments")
    is_metadata_associable_model = False

    class Meta:
        verbose_name = "VRF-prefix assignment"
        # Use the local FK columns so the default ordering does not join into
        # the vrf/prefix/namespace tables to evaluate their own orderings.
        ordering = ["vrf_id", "prefix_id"]
        unique_together = ["vrf", "prefix"]

    def __str__(self):
        return f"{self.vrf}: {self.prefix}"

    def clean(self):
        super().clean()

        if self.prefix.namespace != self.vrf.namespace:
            raise ValidationError(
                {
                    "prefix": f"Prefix (namespace {self.prefix.namespace}) must be in same namespace as "
                    f"VRF (namespace {self.vrf.namespace})"
                }
            )


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class RouteTarget(PrimaryModel):
    """
    A BGP extended community used to control the redistribution of routes among VRFs, as defined in RFC 4364.
    """

    name = models.CharField(
        max_length=constants.VRF_RD_MAX_LENGTH,  # Same format options as VRF RD (RFC 4360 section 4)
        unique=True,
        help_text="Route target value (formatted in accordance with RFC 4360)",
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="route_targets",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


@extras_features(
    "custom_validators",
    "graphql",
)
class RIR(OrganizationalModel):
    """
    A Regional Internet Registry (RIR) is responsible for the allocation of a large portion of the global IP address
    space. This can be an organization like ARIN or RIPE, or a governing standard such as RFC 1918.
    """

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    is_private = models.BooleanField(
        default=False,
        verbose_name="Private",
        help_text="IP space managed by this RIR is considered private",
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    objects = BaseManager.from_queryset(RIRQuerySet)()

    class Meta:
        ordering = ["name"]
        verbose_name = "RIR"
        verbose_name_plural = "RIRs"

    def __str__(self):
        return self.name


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "locations",
    "statuses",
    "webhooks",
)
class Prefix(PrimaryModel):
    """
    A Prefix represents an IPv4 or IPv6 network, including mask length.
    Prefixes can optionally be assigned to Locations and VRFs.
    A Prefix must be assigned a status and may optionally be assigned a user-defined Role.
    A Prefix can also be assigned to a VLAN where appropriate.
    Prefixes are always ordered by `namespace` and `ip_version`, then by `network` and `prefix_length`.
    """

    network = VarbinaryIPField(
        null=False,
        db_index=True,
        help_text="IPv4 or IPv6 network address",
    )
    broadcast = VarbinaryIPField(null=False, db_index=True, help_text="IPv4 or IPv6 broadcast address")
    prefix_length = models.IntegerField(null=False, db_index=True, help_text="Length of the Network prefix, in bits.")
    type = models.CharField(
        max_length=50,
        choices=choices.PrefixTypeChoices,
        default=choices.PrefixTypeChoices.TYPE_NETWORK,
    )
    status = StatusField(blank=False, null=False)
    role = RoleField(blank=True, null=True)
    parent = models.ForeignKey(
        "self",
        blank=True,
        null=True,
        related_name="children",  # `IPAddress` to use `related_name="ip_addresses"`
        on_delete=models.PROTECT,
        help_text="The parent Prefix of this Prefix.",
    )
    # ip_version is set internally just like network, broadcast, and prefix_length.
    ip_version = models.IntegerField(
        choices=choices.IPAddressVersionChoices,
        editable=False,
        db_index=True,
        verbose_name="IP Version",
    )
    locations = models.ManyToManyField(
        to="dcim.Location",
        related_name="prefixes",
        through="ipam.PrefixLocationAssignment",
        blank=True,
    )
    namespace = models.ForeignKey(
        to="ipam.Namespace",
        on_delete=models.PROTECT,
        related_name="prefixes",
        default=get_default_namespace_pk,
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="prefixes",
        blank=True,
        null=True,
    )
    vlan = models.ForeignKey(
        to="ipam.VLAN",
        on_delete=models.PROTECT,
        related_name="prefixes",
        blank=True,
        null=True,
        verbose_name="VLAN",
    )
    rir = models.ForeignKey(
        to="ipam.RIR",
        on_delete=models.PROTECT,
        related_name="prefixes",
        blank=True,
        null=True,
        verbose_name="RIR",
        help_text="Regional Internet Registry responsible for this prefix",
    )
    date_allocated = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Date this prefix was allocated to an RIR, reserved in IPAM, etc.",
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    objects = BaseManager.from_queryset(PrefixQuerySet)()

    clone_fields = [
        "date_allocated",
        "description",
        "locations",
        "namespace",
        "rir",
        "role",
        "status",
        "tenant",
        "type",
        "vlan",
    ]

    class Meta:
        ordering = (
            "namespace",
            "ip_version",
            "network",
            "prefix_length",
        )
        indexes = [
            models.Index(fields=("network", "broadcast", "prefix_length")),
            models.Index(fields=("namespace", "network", "broadcast", "prefix_length")),
            models.Index(fields=("namespace", "ip_version", "network", "prefix_length")),
        ]
        unique_together = ["namespace", "network", "prefix_length"]
        verbose_name_plural = "prefixes"

    def __init__(self, *args, **kwargs):
        prefix = kwargs.pop("prefix", None)
        self._location = kwargs.pop("location", None)
        super().__init__(*args, **kwargs)

        # Initialize cached fields
        self._parent_id = None
        self._network = None
        self._broadcast = None
        self._prefix_length = None
        self._namespace_id = None
        self._ip_version = None
        self._cleaned = False

        self._deconstruct_prefix(prefix)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # These cached values are used to detect changes during save,
        # avoiding unnecessary re-parenting of subnets and IPs if these fields have not been updated.
        for field_name, value in zip(field_names, values, strict=True):
            if field_name == "broadcast":
                instance._broadcast = value
            elif field_name == "ip_version":
                instance._ip_version = value
            elif field_name == "namespace_id":
                instance._namespace_id = value
            elif field_name == "network":
                instance._network = value
            elif field_name == "parent_id":
                instance._parent_id = value
            elif field_name == "prefix_length":
                instance._prefix_length = value
        return instance

    def __str__(self):
        return str(self.prefix)

    @property
    def display(self):
        return f"{self.prefix}: {self.namespace}"

    def _deconstruct_prefix(self, prefix):
        if prefix:
            if isinstance(prefix, str):
                prefix = netaddr.IPNetwork(prefix)
            # Note that our "broadcast" field is actually the last IP address in this prefix.
            # This is different from the more accurate technical meaning of a network's broadcast address in 2 cases:
            # 1. For a point-to-point prefix (IPv4 /31 or IPv6 /127), there are two addresses in the prefix,
            #    and neither one is considered a broadcast address. We store the second address as our "broadcast".
            # 2. For a host prefix (IPv6 /32 or IPv6 /128) there's only one address in the prefix.
            #    We store this address as both the network and the "broadcast".
            # This variance is intentional in both cases as we use the "broadcast" primarily for filtering and grouping
            # of addresses and prefixes, not for packet forwarding. :-)
            broadcast = prefix.broadcast if prefix.broadcast else prefix[-1]
            self.network = str(prefix.network)
            self.broadcast = str(broadcast)
            self.prefix_length = prefix.prefixlen
            self.ip_version = prefix.version

    _deconstruct_prefix.alters_data = True

    def delete(self, *args, **kwargs):
        """
        As a part of deleting this Prefix, reparent any child Prefixes or IPAddresses to this Prefix's parent if any.
        """

        with transaction.atomic():
            if self.parent is None and self.ip_addresses.exists():
                raise models.ProtectedError(
                    msg=(
                        f"Cannot delete Prefix {self} because it has child IP Address objects that "
                        "would no longer have a valid parent: "
                    ),
                    protected_objects=self.ip_addresses.all(),
                )

            if self.parent is None and self.ip_address_ranges.exists():
                raise models.ProtectedError(
                    msg=(
                        f"Cannot delete Prefix {self} because it has child IP Address Range objects that "
                        "would no longer have a valid parent: "
                    ),
                    protected_objects=self.ip_address_ranges.all(),
                )

            self.children.update(parent=self.parent)
            self.ip_addresses.update(parent=self.parent)
            self.ip_address_ranges.update(parent=self.parent)
            return super().delete(*args, **kwargs)

    def get_parent(self):
        """
        Identify the prefix in this namespace that should serve as the parent of this Prefix.

        Note that for historical reasons this does not directly set `self.parent`, but just returns the candidate.
        """
        # Closest ancestor by `prefix_length`.
        if supernets := self.supernets():
            return max(supernets, key=operator.attrgetter("prefix_length"))
        return None

    @property
    def _networking_values_changed(self) -> bool:
        """
        Check if the networking fields of this Prefix have changed compared to their database values.

        Returns:
            bool: True if any of (network, broadcast, prefix_length, ip_version) have changed.
        """
        if not self.present_in_database:
            return False
        return (
            self._network != self.network
            or self._broadcast != self.broadcast
            or self._prefix_length != self.prefix_length
            or self._ip_version != self.ip_version
        )

    def clean(self):
        """
        Perform various data sanitization and validation.

        - Prevent simultaneously changing network fields and namespace (too complex to handle)
        - Ensure that `network`/`broadcast`/`prefix_length`/`ip_version` are set and self-consistent.
          This includes clearing any host bits from the `prefix` or `network` based on the `prefix_length`.
        - (Re)calculate `self.parent` if any networking fields have changed or if this is a new record.
        - Raise a `ValidationError` if changes would orphan any existing child IPAddresses.
        """
        if self.prefix is not None:  # skip if missing a network/prefix_length; that will be caught by super().clean()
            self._deconstruct_prefix(self.prefix)

            # Determine correct `parent` from `namespace`/`prefix` if needed
            if (
                self._networking_values_changed
                or self._namespace_id != self.namespace_id
                or not self.present_in_database
            ):
                self.parent = self.get_parent()

        super().clean()

        if self._networking_values_changed and self._namespace_id != self.namespace_id:
            raise ValidationError(
                {
                    "__all__": "Cannot change network and namespace in the same update. "
                    "Consider creating a new Prefix instead."
                }
            )

        if self._networking_values_changed and self._parent_id is None:
            orphaned_ips = self.ip_addresses.exclude(
                ip_version=self.ip_version,
                host__gte=self.network,
                host__lte=self.broadcast,
            )
            if orphaned_ips_count := orphaned_ips.count():
                raise ValidationError(
                    {
                        "__all__": f"{orphaned_ips_count} existing IP addresses (including "
                        f"{orphaned_ips.first().host}) would no longer have a valid parent Prefix after this change."
                    }
                )

        if self._networking_values_changed:
            # Prefix edit must not push any contained IPAddressRange outside the new span.
            orphaned_ranges = self.ip_address_ranges.exclude(
                ip_version=self.ip_version,
                start_host__gte=self.network,
                end_host__lte=self.broadcast,
            )
            if orphaned_ranges.exists():
                orphaned_range = orphaned_ranges.first()
                raise ValidationError(
                    {
                        "__all__": (
                            f"Cannot modify Prefix: IP Address Range "
                            f"'{orphaned_range.start_address} - {orphaned_range.end_address}' "
                            "would no longer be fully contained within this Prefix. "
                            "Modify or delete the IP Address Range first."
                        )
                    }
                )

        if self.present_in_database and self._namespace_id != self.namespace_id:
            if self.vrfs.exists():
                raise ValidationError(
                    {
                        "namespace": "Cannot move to a different Namespace while associated to VRFs in the current "
                        "Namespace. Remove all VRFs from this Prefix and descendants before making this change."
                    }
                )
            if VRFPrefixAssignment.objects.filter(
                prefix__ip_version=self.ip_version,
                prefix__network__gte=self.network,
                prefix__broadcast__lte=self.broadcast,
                prefix__prefix_length__gt=self.prefix_length,
                prefix__namespace_id=self._namespace_id,
            ).exists():
                raise ValidationError(
                    {
                        "namespace": "Cannot move to a different Namespace with descendant Prefixes associated to VRFs "
                        "in the current Namespace. Remove all VRFs from all descendants before making this change."
                    }
                )

        self._cleaned = True

    clean.alters_data = True

    def save(self, *args, **kwargs):
        """
        If not already cleaned, clean automatically before saving, and after saving, update related IPs and Prefixes.
        """
        if not self._cleaned:
            self.clean()

        # cache the value of present_in_database; because after `super().save()`
        # `self.present_in_database` would always return True`
        present_in_database = self.present_in_database

        with transaction.atomic():
            super().save(*args, **kwargs)

            # Backward-compatibility: if this was initialized with a `location`, update the `locations` M2M now.
            if self._location is not None:
                self.location = self._location

            if self._namespace_id != self.namespace_id and present_in_database:
                # Namespace changed, move *all* descendants to the new namespace as well.
                subnets = Prefix.objects.filter(
                    ip_version=self.ip_version,
                    network__gte=self.network,
                    broadcast__lte=self.broadcast,
                    prefix_length__gt=self.prefix_length,
                    namespace_id=self._namespace_id,  # important!
                )
                # Is this a "merge" case where there are existing prefixes in the target namespace?
                if (
                    Prefix.objects.filter(
                        ip_version=self.ip_version,
                        network__gte=self.network,
                        broadcast__lte=self.broadcast,
                        prefix_length__gt=self.prefix_length,
                        namespace_id=self.namespace_id,  # important!
                    ).exists()
                    or IPAddress.objects.filter(
                        ip_version=self.ip_version,
                        host__gte=self.network,
                        host__lte=self.broadcast,
                        parent__namespace_id=self.namespace_id,
                    ).exists()
                ):
                    for subnet in subnets.iterator():
                        # We don't use `subnets.update()` here because we need to have each subnet call its own
                        # reparent_ips() and reparent_subnets()
                        subnet.namespace_id = self.namespace_id
                        subnet.save()
                else:
                    # Nothing to merge, much more efficient:
                    subnets.update(namespace_id=self.namespace_id)

            if self._networking_values_changed or self._namespace_id != self.namespace_id or not present_in_database:
                # Claim and/or un-claim child prefixes and IPs
                self.reparent_subnets()
                self.reparent_ips()
                self.reparent_ip_address_ranges()

        self._network = self.network
        self._broadcast = self.broadcast
        self._prefix_length = self.prefix_length
        self._ip_version = self.ip_version
        self._namespace_id = self.namespace_id
        self._parent_id = self.parent_id
        self._cleaned = False

    @property
    def cidr_str(self) -> Optional[str]:
        if self.network is not None and self.prefix_length is not None:
            return f"{self.network}/{self.prefix_length}"
        return None

    @property
    def prefix(self) -> Optional[netaddr.IPNetwork]:
        if self.cidr_str:
            return netaddr.IPNetwork(self.cidr_str)
        return None

    @prefix.setter
    def prefix(self, prefix):
        self._deconstruct_prefix(prefix)
        self._cleaned = False

    @property
    def location(self):
        if self.locations.count() > 1:
            raise self.locations.model.MultipleObjectsReturned(
                "Multiple Location objects returned. Please refer to locations."
            )
        return self.locations.first()

    @location.setter
    def location(self, value):
        if self.locations.count() > 1:
            raise self.locations.model.MultipleObjectsReturned(
                "Multiple Location objects returned. Please refer to locations."
            )
        self.locations.set([value])

    @property
    def default_ancestors(self):
        """
        Return this prefix's ancestors in default order.

        This is equivalent to calling `ancestors()` with default
        arguments: ordered from larger to smaller prefix lengths,
        excluding the prefix itself.
        """
        return self.ancestors()

    @property
    def default_descendants(self):
        """
        Return this prefix's descendants in default order.

        This is equivalent to calling `descendants()` with
        default arguments: all subnets, excluding the prefix itself.
        """
        return self.descendants()

    @property
    def all_ips(self):
        """
        All IP addresses contained within this prefix, including
        those in descendant prefixes.

        This is a property alias for `get_all_ips()` and may be
        preferred in new code for readability.
        """
        return self.get_all_ips()

    @property
    def all_ip_address_ranges(self):
        """
        All IP address ranges contained within this prefix, including
        those in descendant prefixes.

        This is a property alias for `get_all_ip_address_ranges()` and may be
        used as `related_object_attribute` in `object_detail.DistinctViewTab`.
        """
        return self.get_all_ip_address_ranges()

    def reparent_subnets(self):
        """
        Handle changes to the parentage of other Prefixes as a consequence of this Prefix's creation or update.

        - Former child Prefixes of ours that are no longer our descendants can be reparented to our former parent.
        - Subnets that we are now the closest parent of can be reparented to us.
        - Former children that we are no longer the closest parent of can be reparented to one of our new descendants.

        Called automatically by save(); generally not intended for use outside of that context.
        """
        if self._networking_values_changed:
            # Former child Prefixes of ours that are no longer our descendants can be reparented to our former parent.
            self.children.exclude(
                ip_version=self.ip_version,
                network__gte=self.network,
                broadcast__lte=self.broadcast,
                prefix_length__gt=self.prefix_length,
                namespace_id=self.namespace_id,
            ).update(parent_id=self._parent_id)

        # Subnets that we are now the closest parent of can be reparented to us.
        self.subnets().filter(
            models.Q(parent__isnull=True)  # No parent
            | models.Q(parent__prefix_length__lt=self.prefix_length)  # We're closer than the current parent
        ).update(parent=self)

        if self._networking_values_changed:
            # Former children that we are no longer the closest parent can be reparented to one of our new descendants.
            children_to_reparent = []
            for child in self.children.filter(prefix_length__gt=self.prefix_length + 1):
                try:
                    closest_parent = self.children.get_closest_parent(child.prefix)  # pylint: disable=no-member
                except Prefix.DoesNotExist:
                    closest_parent = self
                if closest_parent != self:
                    child.parent = closest_parent
                    children_to_reparent.append(child)

            Prefix.objects.bulk_update(children_to_reparent, ["parent"], batch_size=1000)

    reparent_subnets.alters_data = True

    def reparent_ips(self):
        """
        Handle changes to the parentage of IPAddresses as a consequence of this Prefix's creation or update.

        - Former child IPs of ours that are no longer our descendants can be reparented to our former parent.
        - Former child IPs that we are no longer the closest parent of can be reparented to one of our new descendants.
        - IPs that we are now the closest parent of can be reparented to us.

        Called automatically by save(); generally not intended for use outside of that context.
        """
        if self._networking_values_changed:
            # Former child IPs of ours that are no longer our descendants can be reparented to our former parent.
            reparentable_ips = self.ip_addresses.exclude(
                ip_version=self.ip_version,
                host__gte=self.network,
                host__lte=self.broadcast,
            )
            if self._parent_id is None and reparentable_ips.exists():
                raise ValidationError(
                    {
                        "__all__": f"{reparentable_ips.count()} existing IP addresses would no longer have "
                        "a valid parent Prefix after this change."
                    }
                )
            reparentable_ips.update(parent_id=self._parent_id)

            # Former child IPs that we are no longer closest parent of can be reparented to one of our new descendants.
            ips_to_reparent = []
            for ip in self.ip_addresses.all():
                try:
                    closest_parent = self.children.get_closest_parent(ip.host, include_self=True)  # pylint: disable=no-member
                except Prefix.DoesNotExist:
                    closest_parent = self
                if closest_parent != self:
                    ip.parent = closest_parent
                    ips_to_reparent.append(ip)

            IPAddress.objects.bulk_update(ips_to_reparent, ["parent"], batch_size=1000)

        # IPs that we are now the closest parent of can be reparented to us.
        self.get_all_ips().select_for_update().filter(parent__prefix_length__lt=self.prefix_length).update(parent=self)

    reparent_ips.alters_data = True

    def reparent_ip_address_ranges(self):
        """
        Handle changes to the parentage of IPAddressRanges as a consequence of this Prefix's
        creation or update (analogous to reparent_ips()). Unlike an IP, which is a single host,
        a range spans two endpoints, so when picking a new parent we only reparent a range to a
        Prefix that wholly contains its span (both endpoints), never one that covers just part of it.

        - Former child ranges of ours that no longer fit our new network can be reparented to our former parent.
        - Former child ranges that we are no longer the closest parent of can be reparented to one of our new descendants.
        - Ranges that we are now the closest parent of can be reparented to us.

        Called automatically by save(); generally not intended for use outside of that context.
        """
        if self._networking_values_changed:
            # Ranges that no longer fit our new network move up to our former parent, which is
            # guaranteed to contain them (they were inside our old network, which was inside that
            # parent). The only failure is having no former parent — Prefix.clean() rejects that
            # case first, so this raise is just a safety net.
            reparentable_ranges = self.ip_address_ranges.exclude(
                ip_version=self.ip_version,
                start_host__gte=self.network,
                end_host__lte=self.broadcast,
            )
            if self._parent_id is None and reparentable_ranges.exists():
                raise ValidationError(
                    {
                        "__all__": f"{reparentable_ranges.count()} existing IP Address Ranges would no longer "
                        "have a valid parent Prefix after this change."
                    }
                )
            reparentable_ranges.update(parent_id=self._parent_id)

            # Former child ranges that we are no longer closest parent of can be reparented to one of our new descendants.
            ranges_to_reparent = []
            for ip_range in self.ip_address_ranges.all():
                # A child fully contains the range iff it's the closest parent of BOTH endpoints.
                try:
                    closest_start = self.children.get_closest_parent(ip_range.start_host, include_self=True)  # pylint: disable=no-member
                    closest_end = self.children.get_closest_parent(ip_range.end_host, include_self=True)  # pylint: disable=no-member
                    closest = closest_start if closest_start == closest_end else self
                except Prefix.DoesNotExist:
                    closest = self
                if closest != self:
                    ip_range.parent = closest
                    ranges_to_reparent.append(ip_range)

            IPAddressRange.objects.bulk_update(ranges_to_reparent, ["parent"], batch_size=1000)

        # Ranges that we are now the closest parent of can be reparented to us.
        IPAddressRange.objects.filter(
            parent__namespace_id=self.namespace_id,
            ip_version=self.ip_version,
            start_host__gte=self.network,
            end_host__lte=self.broadcast,
            parent__prefix_length__lt=self.prefix_length,
        ).select_for_update().update(parent=self)

    reparent_ip_address_ranges.alters_data = True

    def supernets(self, direct=False, include_self=False, for_update=False):
        """
        Return supernets of this Prefix.

        Args:
            direct (bool): Whether to only return the direct ancestor.
            include_self (bool): Whether to include this Prefix in the list of supernets.
            for_update (bool): Lock rows until the end of any subsequent transactions.

        Returns:
            QuerySet
        """

        query = Prefix.objects.all()

        if for_update:
            query = query.select_for_update()

        if direct:
            return query.filter(id=self.parent_id)

        if not include_self:
            query = query.exclude(id=self.id)

        supernets = query.filter(
            ip_version=self.ip_version,
            prefix_length__lte=self.prefix_length,
            network__lte=self.network,
            broadcast__gte=self.broadcast,
            namespace_id=self.namespace_id,
        )

        return supernets

    def subnets(self, direct=False, include_self=False, for_update=False):
        """
        Return subnets of this Prefix.

        Args:
            direct (bool): Whether to only return direct descendants.
            include_self (bool): Whether to include this Prefix in the list of subnets.
            for_update (bool): Lock rows until the end of any subsequent transactions.

        Returns:
            QuerySet
        """
        query = Prefix.objects.all()

        if for_update:
            query = query.select_for_update()

        if direct:
            return query.filter(parent_id=self.id)

        if not include_self:
            query = query.exclude(id=self.id)

        return query.filter(
            ip_version=self.ip_version,
            network__gte=self.network,
            broadcast__lte=self.broadcast,
            namespace_id=self.namespace_id,
        )

    def is_child_node(self):
        """
        Returns whether I am a child node.
        """
        return self.parent is not None

    def is_leaf_node(self):
        """
        Returns whether I am leaf node (no children).
        """
        return not self.children.exists()

    def is_root_node(self):
        """
        Returns whether I am a root node (no parent).
        """
        return self.parent is None

    def ancestors(self, ascending=False, include_self=False):
        """
        Return my ancestors descending from larger to smaller prefix lengths.

        Args:
            ascending (bool): If set, reverses the return order.
            include_self (bool): Whether to include this Prefix in the list of subnets.
        """
        query = self.supernets(include_self=include_self)
        if ascending:
            query = query.reverse()
        return query

    def descendants(self, include_self=False):
        """
        Return all of my children!

        Args:
            include_self (bool): Whether to include this Prefix in the list of subnets.
        """
        return self.subnets(include_self=include_self)

    @cached_property
    def descendants_count(self):
        """Display count of descendants."""
        return self.descendants().count()

    def root(self):
        """
        Returns the root node (the parent of all of my ancestors).
        """
        return self.ancestors().first()

    def siblings(self, include_self=False):
        """
        Return my siblings. Root nodes are siblings to other root nodes.

        Args:
            include_self (bool): Whether to include this Prefix in the list of subnets.
        """
        query = Prefix.objects.filter(parent=self.parent)
        if not include_self:
            query = query.exclude(id=self.id)

        return query

    @property
    def default_siblings(self):
        return self.siblings(include_self=False)

    @property
    def next_sibling(self):
        return self.siblings().filter(network__gt=self.network).first()

    def get_available_prefixes(self):
        """
        Return all available Prefixes within this prefix as an IPSet.
        """
        prefix = netaddr.IPSet(self.prefix)
        child_prefixes = netaddr.IPSet([child.prefix for child in self.descendants()])
        available_prefixes = prefix - child_prefixes

        return available_prefixes

    def get_available_ips(self):
        """
        Return all available IPs within this prefix as an IPSet.

        Addresses inside exclusive IP Address Ranges are excluded (IPAddress
        creation there is forbidden); non-exclusive ranges are NOT excluded,
        consistent with IPAddress validation.
        """
        available_ips = netaddr.IPSet(self.prefix)
        child_ips = netaddr.IPSet([ip.address.ip for ip in self.get_all_ips()])
        available_ips -= child_ips

        # Subtract all exclusive ranges as a single IPSet operation; per-range
        # subtraction in a loop rebuilds the set on every iteration.
        range_cidrs = []
        qs = self.get_all_ip_address_ranges().filter(is_exclusive=True)
        for start_host, end_host in qs.values_list("start_host", "end_host"):
            range_cidrs.extend(netaddr.IPRange(start_host, end_host).cidrs())
        if range_cidrs:
            available_ips -= netaddr.IPSet(range_cidrs)

        # IPv6, pool, or IPv4 /31-32 sets are fully usable
        if any(
            [
                self.ip_version == choices.IPAddressVersionChoices.VERSION_6,
                self.type == choices.PrefixTypeChoices.TYPE_POOL,
                self.ip_version == choices.IPAddressVersionChoices.VERSION_4 and self.prefix_length >= 31,
            ]
        ):
            return available_ips

        # Omit first and last IP address from the available set
        # For "normal" IPv4 prefixes, omit first and last addresses
        available_ips -= netaddr.IPSet(
            [
                netaddr.IPAddress(self.prefix.first),
                netaddr.IPAddress(self.prefix.last),
            ]
        )
        return available_ips

    def get_child_ips(self):
        """
        Return IP addresses with this prefix as their *direct* parent.

        Does *not* include IPs that descend from a descendant prefix; if those are desired, use get_all_ips() instead.

        ```
        Prefix 10.0.0.0/16
            IPAddress 10.0.0.1/24
            Prefix 10.0.1.0/24
                IPAddress 10.0.1.1/24
        ```

        In the above example, `<Prefix 10.0.0.0/16>.get_child_ips()` will *only* return 10.0.0.1/24,
        while `<Prefix 10.0.0.0/16>.get_all_ips()` will return *both* 10.0.0.1.24 and 10.0.1.1/24.
        """
        return self.ip_addresses.all()

    def get_all_ips(self):
        """
        Return all IP addresses contained within this prefix, including child prefixes' IP addresses.

        This is distinct from the behavior of `get_child_ips()` and in *most* cases is probably preferred.

        ```
        Prefix 10.0.0.0/16
            IPAddress 10.0.0.1/24
            Prefix 10.0.1.0/24
                IPAddress 10.0.1.1/24
        ```

        In the above example, `<Prefix 10.0.0.0/16>.get_child_ips()` will *only* return 10.0.0.1/24,
        while `<Prefix 10.0.0.0/16>.get_all_ips()` will return *both* 10.0.0.1.24 and 10.0.1.1/24.
        """
        return IPAddress.objects.filter(
            parent__namespace=self.namespace,
            ip_version=self.ip_version,
            host__gte=self.network,
            host__lte=self.broadcast,
        )

    def get_all_ip_address_ranges(self):
        """
        All IP Address Ranges within this prefix's span in the same namespace,
        including ranges parented to descendant prefixes (analogous to get_all_ips).
        """
        return IPAddressRange.objects.filter(
            parent__namespace_id=self.namespace_id,
            ip_version=self.ip_version,
            start_host__gte=self.network,
            end_host__lte=self.broadcast,
        )

    def get_first_available_prefix(self):
        """
        Return the first available child prefix within the prefix (or None).
        """
        available_prefixes = self.get_available_prefixes()
        if not available_prefixes:
            return None
        return available_prefixes.iter_cidrs()[0]

    def get_first_available_ip(self):
        """
        Return the first available IP within the prefix (or None).
        """
        first = self._first_available_host(exclude_child_ips=True)
        if first is None:
            return None
        return f"{first}/{self.prefix_length}"

    def get_first_available_ip_for_range(self):
        """
        Return the first available IP for pre-filling a new IP Address Range,
        as a bare address string (no mask), or None.

        Unlike get_first_available_ip(), this ignores existing IP Addresses,
        since a non-exclusive Range may contain them.
        """
        first = self._first_available_host(exclude_child_ips=False)
        if first is None:
            return None
        return str(first)

    def _first_available_host(self, exclude_child_ips=True):
        """
        Find the first host address in this prefix not covered by any blocker,
        without materializing the full availability set.

        Blockers are contained IPAddressRanges and (optionally) IPAddresses,
        streamed from the DB in ascending order and merged lazily; the scan
        stops at the first gap.

        All contained IPAddressRanges are treated as blockers, regardless of
        their `count_as_utilized` or `is_exclusive` flags:

        - When pre-filling a new IPAddressRange (exclude_child_ips=False), any
        overlap with an existing range is rejected by validation
        (`IPAddressRange._validate_no_range_overlap`), so every existing range
        must be skipped no matter its flags.
        - The flags have narrower, unrelated roles: `count_as_utilized` only
        affects utilization statistics, and `is_exclusive` only affects
        validation of creating individual IPAddresses inside the range.
        Neither defines availability in the sense of this method.

        Returns:
            netaddr.IPAddress or None
        """
        fully_usable = any(
            [
                self.ip_version == choices.IPAddressVersionChoices.VERSION_6,
                self.type == choices.PrefixTypeChoices.TYPE_POOL,
                self.ip_version == choices.IPAddressVersionChoices.VERSION_4 and self.prefix_length >= 31,
            ]
        )
        candidate = self.prefix.first
        last_usable = self.prefix.last
        if not fully_usable:
            # Omit the prefix's own network and broadcast addresses.
            candidate += 1
            last_usable -= 1
        if candidate > last_usable:
            return None

        def range_intervals():
            qs = self.get_all_ip_address_ranges().order_by("start_host").values_list("start_host", "end_host")
            for start_host, end_host in qs.iterator(chunk_size=1000):
                yield (int(netaddr.IPAddress(start_host)), int(netaddr.IPAddress(end_host)))

        def ip_intervals():
            qs = self.get_all_ips().order_by("host").values_list("host", flat=True)
            for host in qs.iterator(chunk_size=1000):
                value = int(netaddr.IPAddress(host))
                yield (value, value)

        if exclude_child_ips:
            # Both streams are sorted ascending by their first element (VarbinaryIPField
            # byte ordering == numeric ordering within a single ip_version, and both
            # querysets are already filtered to self.ip_version). heapq.merge keeps the
            # combined stream sorted while consuming both lazily.
            blockers = heapq.merge(range_intervals(), ip_intervals())
        else:
            blockers = range_intervals()

        for start, end in blockers:
            if candidate < start:
                # Found a gap before this blocker.
                break
            # This blocker starts at/before the candidate; skip past it if it covers it.
            # (end may be < candidate for stale/overtaken blockers - just ignore those.)
            if end >= candidate:
                candidate = end + 1
                if candidate > last_usable:
                    return None

        return netaddr.IPAddress(candidate, version=self.ip_version)

    def get_utilization(self):
        """Return the utilization of this prefix as a UtilizationData object.

        For CONTAINER and NETWORK prefixes, all child prefixes are considered fully utilized.

        For NETWORK and POOL prefixes, individual IP addresses not already covered by a child prefix are also counted.

        It is recommended that when using this method you add the following prefetch to the queryset when dealing with
        multiple prefixes to ensure good performance:

        ```
        prefetch_related(
            Prefetch(
                "children", queryset=Prefix.objects.only("network", "prefix_length", "parent_id").order_by()
            )
        )
        ```

        Returns:
            UtilizationData (namedtuple): (numerator, denominator)
        """
        denominator = self.prefix.size
        child_ips = netaddr.IPSet()
        child_prefixes = netaddr.IPSet()

        # NETWORK and POOL prefixes, but not CONTAINER prefixes, count contained IPAddresses towards utilization.
        if self.type != choices.PrefixTypeChoices.TYPE_CONTAINER:
            pool_ips = IPAddress.objects.filter(
                parent__namespace_id=self.namespace_id,
                ip_version=self.ip_version,
                host__gte=self.network,
                host__lte=self.broadcast,
            ).values_list("host", flat=True)
            child_ips = netaddr.IPSet(pool_ips)

        # CONTAINER and NETWORK prefixes, but not POOL prefixes, count contained Prefixes towards utilization.
        if self.type != choices.PrefixTypeChoices.TYPE_POOL:
            # Using self.children.all over self.children.iterator (with chunk_size given or not) consistently shaves
            # off around 200 extra SQL queries and shows better performance.
            # Also note that this is meant to be used in conjunction with a Prefetch on an only query. This query is
            # performed in nautobot.ipam.tables.PrefixDetailTable.
            child_prefixes = netaddr.IPSet(p.prefix for p in self.children.all())

        numerator_set = child_ips | child_prefixes

        # Add count_as_utilized IP Ranges to the numerator (each range counts as fully utilized)
        for ip_range in self.ip_address_ranges.filter(count_as_utilized=True):
            start = netaddr.IPAddress(ip_range.start_address)
            end = netaddr.IPAddress(ip_range.end_address)
            numerator_set |= netaddr.IPSet(netaddr.IPRange(start, end))

        # Exclude network and broadcast IPs from the denominator unless they're assigned to an IPAddress or child pool.
        # Only applies to IPv4 network prefixes with a prefix length of /30 or shorter
        if all(
            [
                denominator > 2,
                self.type == choices.PrefixTypeChoices.TYPE_NETWORK,
                self.ip_version == choices.IPAddressVersionChoices.VERSION_4,
            ]
        ):
            if not any([self.network in numerator_set, self.broadcast in numerator_set]):
                denominator -= 2

        return UtilizationData(numerator=numerator_set.size, denominator=denominator)


@extras_features("graphql")
class PrefixLocationAssignment(BaseModel):
    prefix = models.ForeignKey("ipam.Prefix", on_delete=models.CASCADE, related_name="location_assignments")
    location = models.ForeignKey("dcim.Location", on_delete=models.CASCADE, related_name="prefix_assignments")
    is_metadata_associable_model = False

    class Meta:
        unique_together = ["prefix", "location"]
        ordering = ["prefix", "location"]

    def __str__(self):
        return f"{self.prefix}: {self.location}"


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "statuses",
    "webhooks",
)
class IPAddress(NamespaceParentedModelMixin, PrimaryModel):
    """
    An IPAddress represents an individual IPv4 or IPv6 address and its mask. The mask length should match what is
    configured in the real world. (Typically, only loopback interfaces are configured with /32 or /128 masks.) Like
    Prefixes, IPAddresses can optionally be assigned to a VRF. An IPAddress can optionally be assigned to an Interface.
    Interfaces can have zero or more IPAddresses assigned to them.

    An IPAddress can also optionally point to a NAT inside IP, designating itself as a NAT outside IP. This is useful,
    for example, when mapping public addresses to private addresses. When an Interface has been assigned an IPAddress
    which has a NAT outside IP, that Interface's Device can use either the inside or outside IP as its primary IP.
    """

    host = VarbinaryIPField(
        null=False,
        db_index=True,
        help_text="IPv4 or IPv6 host address",
    )
    mask_length = models.IntegerField(null=False, db_index=True, help_text="Length of the network mask, in bits.")
    type = models.CharField(
        max_length=50,
        choices=choices.IPAddressTypeChoices,
        default=choices.IPAddressTypeChoices.TYPE_HOST,
    )
    status = StatusField(blank=False, null=False)
    role = RoleField(blank=True, null=True)
    parent = models.ForeignKey(
        "ipam.Prefix",
        blank=True,
        null=True,  # TODO remove this, it shouldn't be permitted for the database!
        related_name="ip_addresses",  # `IPAddress` to use `related_name="ip_addresses"`
        on_delete=models.PROTECT,
        help_text="The parent Prefix of this IPAddress.",
    )
    # ip_version is set internally just like network, and mask_length.
    ip_version = models.IntegerField(
        choices=choices.IPAddressVersionChoices,
        editable=False,
        db_index=True,
        verbose_name="IP Version",
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="ip_addresses",
        blank=True,
        null=True,
    )
    nat_inside = models.ForeignKey(
        to="self",
        on_delete=models.SET_NULL,
        related_name="nat_outside_list",
        blank=True,
        null=True,
        verbose_name="NAT (Inside)",
        help_text='The IP Addresses for which this address is the "outside" IP',
    )
    dns_name = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
        validators=[DNSValidator],
        verbose_name="DNS Name",
        help_text="Hostname or FQDN (not case-sensitive)",
        db_index=True,
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    clone_fields = [
        "tenant",
        "status",
        "role",
        "description",
    ]
    dynamic_group_skip_missing_fields = True  # Problematic form labels for `vminterface` and `interface`

    objects = BaseManager.from_queryset(IPAddressQuerySet)()

    _change_tracked_host_fields = ("host",)

    class Meta:
        ordering = ("ip_version", "host", "mask_length")  # address may be non-unique
        verbose_name = "IP address"
        verbose_name_plural = "IP addresses"
        unique_together = ["parent", "host"]
        indexes = [
            models.Index(fields=("ip_version", "host", "mask_length")),
        ]

    def __init__(self, *args, address=None, namespace=None, **kwargs):
        super().__init__(*args, namespace=namespace, **kwargs)
        if address is not None and not self.present_in_database:
            self._deconstruct_address(address)

    def __str__(self):
        return str(self.address)

    def _deconstruct_address(self, address):
        if address:
            if isinstance(address, str):
                address = netaddr.IPNetwork(address)
            self.host = str(address.ip)
            self.mask_length = address.prefixlen
            self.ip_version = address.version

    _deconstruct_address.alters_data = True

    natural_key_field_names = ["parent__namespace", "host"]

    def clean(self):
        self._deconstruct_address(self.address)

        if self.present_in_database and self._host != self.host:  # pylint: disable=no-member
            raise ValidationError({"__all__": "Host address cannot be changed once created"})

        # Validate IP status selection
        if (
            self.type == choices.IPAddressTypeChoices.TYPE_SLAAC
            and self.ip_version != choices.IPAddressVersionChoices.VERSION_6
        ):
            raise ValidationError({"type": "Only IPv6 addresses can be assigned SLAAC type"})

        if self.host and self.ip_version:
            exclusive_range = IPAddressRange.objects.filter(
                parent__namespace=self.namespace,
                ip_version=self.ip_version,
                is_exclusive=True,
                start_host__lte=self.host,
                end_host__gte=self.host,
            ).first()
            if exclusive_range:
                raise ValidationError(
                    {
                        "__all__": (
                            f"IP address {self.host} falls within exclusive IP Address Range "
                            f'"{exclusive_range}". Creating an IP Address within an '
                            "exclusive range is not permitted."
                        )
                    }
                )

        closest_parent = self._get_closest_parent(self.host)
        if closest_parent is not None:
            # If `parent` was explicitly set or changed, validate it and reject if invalid.
            if self.parent is not None and self.parent != closest_parent:
                raise ValidationError(
                    {
                        "parent": (
                            f"{self.parent} cannot be assigned as the parent of {self}. "
                            f" In namespace {self.namespace}, the expected parent would be {closest_parent}."
                        )
                    }
                )
            # Otherwise, it was *implicitly* changed (e.g. by changing `namespace`), so just update it as appropriate.
            self.parent = closest_parent
            self.namespace = None

        if self.host and self.parent_id:
            duplicate = IPAddress.objects.filter(parent_id=self.parent_id, host=self.host).exclude(pk=self.pk)
            if duplicate.exists():
                raise ValidationError({"__all__": f"IP address {self.address} already exists in {self.parent}."})

        # Force dns_name to lowercase
        if not self.dns_name.islower():
            self.dns_name = self.dns_name.lower()

        super().clean()

    clean.alters_data = True

    # Reverse relations from IPAddress to the Devices, VirtualMachines, and VirtualDeviceContexts using it as primary IP
    primary_ip_for_relations = (
        "primary_ip4_for",
        "primary_ip6_for",
        "primary_ip4_for_virtual_machines",
        "primary_ip6_for_virtual_machines",
        "ip4_vdcs",
        "ip6_vdcs",
    )

    @property
    def address(self):
        if self.host is not None and self.mask_length is not None:
            cidr = f"{self.host}/{self.mask_length}"
            return netaddr.IPNetwork(cidr)
        return None

    @address.setter
    def address(self, address):
        self._deconstruct_address(address)

    def ancestors(self, ascending=False):
        """
        Return my ancestors descending from larger to smaller prefix lengths.

        Args:
            ascending (bool): If set, reverses the return order.
        """
        if self.parent is None:  # invalid, but possible currently
            return Prefix.objects.none()
        return self.parent.ancestors(include_self=True, ascending=ascending)

    @cached_property
    def ancestors_count(self):
        """Display count of ancestors."""
        return self.ancestors().count()

    def root(self):
        """
        Returns the root node (the parent of all of my ancestors).
        """
        return self.ancestors().first()

    def siblings(self, include_self=False):
        """
        Return my siblings that share the same parent Prefix.

        Args:
            include_self (bool): Whether to include this IPAddress in the list of siblings.
        """
        query = IPAddress.objects.filter(parent=self.parent)
        if not include_self:
            query = query.exclude(id=self.id)

        return query

    # 2.0 TODO: Remove exception, getter, setter below when we can safely deprecate previous properties
    class NATOutsideMultipleObjectsReturned(MultipleObjectsReturned):
        """
        An exception class is used to expose in API the object that cannot safely support the legacy getter, setter methods.
        """

        def __init__(self, obj):
            self.obj = obj

        def __str__(self):
            return f"Multiple IPAddress objects specify this object (pk: {self.obj.pk}) as nat_inside. Please refer to nat_outside_list."


@extras_features("graphql")
class IPAddressToInterface(BaseModel):
    ip_address = models.ForeignKey("ipam.IPAddress", on_delete=models.CASCADE, related_name="interface_assignments")
    interface = models.ForeignKey(
        "dcim.Interface", blank=True, null=True, on_delete=models.CASCADE, related_name="ip_address_assignments"
    )
    vm_interface = models.ForeignKey(
        "virtualization.VMInterface",
        blank=True,
        null=True,
        on_delete=models.CASCADE,
        related_name="ip_address_assignments",
    )
    is_source = models.BooleanField(default=False, help_text="Is source address on interface")
    is_destination = models.BooleanField(default=False, help_text="Is destination address on interface")
    is_default = models.BooleanField(default=False, help_text="Is default address on interface")
    is_preferred = models.BooleanField(default=False, help_text="Is preferred address on interface")
    is_primary = models.BooleanField(default=False, help_text="Is primary address on interface")
    is_secondary = models.BooleanField(default=False, help_text="Is secondary address on interface")
    is_standby = models.BooleanField(default=False, help_text="Is standby address on interface")
    is_metadata_associable_model = False

    class Meta:
        unique_together = [
            ["ip_address", "interface"],
            ["ip_address", "vm_interface"],
        ]
        verbose_name = "IP Address Assignment"
        verbose_name_plural = "IP Address Assignments"

    def clean(self):
        super().clean()

        if self.interface is not None and self.vm_interface is not None:
            raise ValidationError(
                {"interface": "Cannot use a single instance to associate to both an Interface and a VMInterface."}
            )

        if self.interface is None and self.vm_interface is None:
            raise ValidationError({"interface": "Must associate to either an Interface or a VMInterface."})

        if self.present_in_database:
            saved = IPAddressToInterface.objects.values("ip_address", "interface", "vm_interface").get(pk=self.pk)
            changed_fields = [field for field, value in saved.items() if getattr(self, f"{field}_id") != value]
            if changed_fields:
                raise ValidationError(
                    {
                        field: "Cannot be changed once created; delete this assignment and create a new one instead."
                        for field in changed_fields
                    }
                )

        self._validate_primary_ip_hosts()

    def _validate_primary_ip_hosts(self):
        """
        Prevent invalidating a primary IP designation that relies on the IP address not being assigned to any interface.

        Such a designation (permitted when `PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT` is disabled) would be rendered
        invalid by assigning the IP address to an interface belonging to a different host.
        """
        if self.ip_address_id is None:
            return
        ip_address = self.ip_address
        if ip_address.interface_assignments.exclude(pk=self.pk).exists():
            # Any host using an already-assigned IP address as its primary IP doesn't rely on it being unassigned
            return

        is_primary_ip = Q(primary_ip4=ip_address) | Q(primary_ip6=ip_address)
        devices = Device.objects.filter(is_primary_ip)
        vdcs = VirtualDeviceContext.objects.filter(is_primary_ip)
        virtual_machines = VirtualMachine.objects.filter(is_primary_ip)
        if self.interface is not None:
            vdcs = vdcs.exclude(interfaces=self.interface)
            if self.interface.device_id is not None:
                devices = devices.exclude(pk=self.interface.device_id)
        if self.vm_interface is not None:
            virtual_machines = virtual_machines.exclude(pk=self.vm_interface.virtual_machine_id)

        affected_hosts = [
            host for host in (*devices, *vdcs, *virtual_machines) if not is_host_interface_ip(host, ip_address)
        ]
        if affected_hosts:
            raise ValidationError(
                {
                    "ip_address": f"{ip_address} is the primary IP of {', '.join(str(host) for host in affected_hosts)} "
                    "without being assigned to any of its interfaces, "
                    "so it cannot be assigned to an interface that does not belong to it."
                }
            )

    def __str__(self):
        if self.interface:
            parent_name = self.interface.parent.name if self.interface.parent else "No Parent"
            return f"{self.ip_address!s} {parent_name} {self.interface.name}"
        else:
            return f"{self.ip_address!s} {self.vm_interface.virtual_machine.name} {self.vm_interface.name}"


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "statuses",
    "webhooks",
)
class IPAddressRange(NamespaceParentedModelMixin, PrimaryModel):
    """
    An IPAddressRange represents a contiguous span of IP addresses defined by a start host and an end host,
    both contained within the same parent Prefix. Unlike a Prefix or IPAddress, a range is not a network and
    has no mask — it is simply two bare addresses marking an inclusive span.

    IP Address Ranges can optionally be marked as fully utilized (counting toward parent prefix utilization) or
    exclusive (blocking creation of individual IPAddress objects within the range).
    """

    name = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
        db_index=True,
        help_text="Name of the IP Address Range",
    )
    start_host = VarbinaryIPField(
        null=False,
        db_index=True,
        help_text="First IP host address in the range (inclusive)",
    )
    end_host = VarbinaryIPField(
        null=False,
        db_index=True,
        help_text="Last IP host address in the range (inclusive)",
    )
    ip_version = models.IntegerField(
        choices=choices.IPAddressVersionChoices,
        editable=False,
        db_index=True,
        verbose_name="IP Version",
    )
    # blank=True (despite null=False): parent isn't supplied on input, it's auto-resolved
    # in clean(). full_clean() runs before clean(), so without this it'd be rejected as required.
    parent = models.ForeignKey(
        "ipam.Prefix",
        blank=True,
        null=False,
        related_name="ip_address_ranges",
        on_delete=models.PROTECT,
        help_text="The parent Prefix of this IP Address Range. Auto-resolved from the start/end host.",
    )
    status = StatusField(blank=False, null=False)
    role = RoleField(
        blank=True, null=True
    )  # starter choices: DHCP, Firewall Object, NAT Pool, Load Balancer Pool, Reserved
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="ip_address_ranges",
        blank=True,
        null=True,
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    count_as_utilized = models.BooleanField(
        default=False,
        verbose_name="Mark as fully utilized",
        help_text="Forces this range to count as fully utilized in prefix utilization calculations.",
    )
    is_exclusive = models.BooleanField(
        default=False,
        verbose_name="Exclusive (block IPs)",
        help_text="Prevent individual IP Address objects from being created within this range.",
    )

    objects = BaseManager.from_queryset(IPAddressRangeQuerySet)()

    clone_fields = [
        "parent",
        "status",
        "role",
        "tenant",
        "description",
        "count_as_utilized",
        "is_exclusive",
    ]

    _change_tracked_host_fields = ("start_host", "end_host")

    class Meta:
        ordering = ("parent__namespace", "ip_version", "start_host")
        verbose_name = "IP address range"
        verbose_name_plural = "IP address ranges"
        indexes = [
            models.Index(fields=("parent", "ip_version", "start_host", "end_host")),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["parent", "start_host"],
                name="unique_iprange_parent_start",
            ),
        ]

    natural_key_field_names = ["parent__namespace", "start_host"]

    def __init__(self, *args, start_address=None, end_address=None, namespace=None, **kwargs):
        super().__init__(*args, namespace=namespace, **kwargs)
        if start_address is not None and not self.present_in_database:
            self._deconstruct_start_address(start_address)
        if end_address is not None and not self.present_in_database:
            self._deconstruct_end_address(end_address)

    def __str__(self):
        if self.name:
            return f"{self.name}: {self.start_address} - {self.end_address}"
        else:
            return f"{self.start_address} - {self.end_address}"

    def _deconstruct_start_address(self, address):
        if address:
            self.start_host = str(netaddr.IPAddress(address))

    _deconstruct_start_address.alters_data = True

    def _deconstruct_end_address(self, address):
        if address:
            self.end_host = str(netaddr.IPAddress(address))

    _deconstruct_end_address.alters_data = True

    def _deconstruct_addresses(self):
        """
        Derive and validate ip_version from both endpoints. A range must have both
        endpoints in the same IP version; ip_version is set from that shared version.
        """
        if self.start_host and self.end_host:
            start_version = netaddr.IPAddress(self.start_host).version
            end_version = netaddr.IPAddress(self.end_host).version
            if start_version != end_version:
                raise ValidationError(
                    {
                        "__all__": (
                            f"start_address (IPv{start_version}) and end_address "
                            f"(IPv{end_version}) must be of the same IP version"
                        )
                    }
                )
            self.ip_version = start_version

    _deconstruct_addresses.alters_data = True

    def clean(self):
        self._deconstruct_addresses()
        # Skip range-level checks if either endpoint is missing (e.g. a form field failed
        # validation), so we don't TypeError comparing None to an IPAddress. The missing
        # value is already reported elsewhere (field error, or null=False in clean_fields).
        if self.start_address is None or self.end_address is None:
            super().clean()
            return
        self._validate_start_not_after_end()
        self._resolve_and_validate_parent()
        self._validate_no_range_overlap()
        self._validate_no_exclusive_ip_conflict()
        self._validate_no_child_prefix_overlap()
        super().clean()

    clean.alters_data = True

    def _validate_start_not_after_end(self):
        """start_address must be <= end_address."""
        if self.start_address > self.end_address:
            raise ValidationError({"start_address": "start_address must be less than or equal to end_address"})

    def _resolve_and_validate_parent(self):
        """Both endpoints must resolve to the same single parent Prefix.

        Sets self.parent to the resolved parent, or raises if endpoints resolve to
        different parents / an explicitly-set parent disagrees with the resolved one.
        """
        closest_start = self._get_closest_parent(self.start_host)
        closest_end = self._get_closest_parent(self.end_host)

        if closest_start is None or closest_end is None:
            return

        if closest_start != closest_end:
            raise ValidationError(
                {
                    "__all__": (
                        "IP Address Range must be fully contained within a single parent Prefix. "
                        "No single Prefix in namespace contains both start_address and end_address. "
                        "Consider creating a wider parent Prefix that covers the entire range."
                    )
                }
            )

        if self.parent_id is not None and self.parent_id != closest_start.pk:
            raise ValidationError(
                {
                    "parent": (
                        f"{self.parent} cannot be assigned as the parent of {self}. "
                        f"In namespace {self.namespace}, the expected parent would be {closest_start}."
                    )
                }
            )
        self.parent = closest_start
        self.namespace = None

    def _validate_no_range_overlap(self):
        """Must not intersect any other IP Address Range in the same namespace."""
        overlapping_range = (
            IPAddressRange.objects.filter(
                parent=self.parent,
                ip_version=self.ip_version,
                start_host__lte=self.end_host,
                end_host__gte=self.start_host,
            )
            .exclude(pk=self.pk)
            .first()
        )
        if overlapping_range:
            raise ValidationError(
                {
                    "__all__": (
                        f"IP Address Range intersects with existing range "
                        f"'{overlapping_range.start_address} - {overlapping_range.end_address}'"
                    )
                }
            )

    def _validate_no_exclusive_ip_conflict(self):
        """An exclusive range may not contain any existing IPAddress."""
        if not self.is_exclusive:
            return
        conflicting_ips = IPAddress.objects.filter(
            parent=self.parent,
            ip_version=self.ip_version,
            host__gte=self.start_host,
            host__lte=self.end_host,
        )
        if conflicting_ips.exists():
            hosts = ", ".join(str(ip.address.ip) for ip in conflicting_ips[:5])
            raise ValidationError(
                {
                    "is_exclusive": (
                        f"Cannot make this IP Address Range exclusive: existing IP address(es) fall within the range: {hosts}"
                    )
                }
            )

    def _validate_no_child_prefix_overlap(self):
        """Must not overlap any child Prefix of the parent."""
        range_set = netaddr.IPSet(netaddr.IPRange(self.start_host, self.end_host))
        for child in self.parent.children.all():
            if range_set & netaddr.IPSet([child.prefix]):
                raise ValidationError(
                    {
                        "__all__": (
                            f"IP Address Range overlaps with child Prefix '{child.prefix}' of the assigned parent Prefix"
                        )
                    }
                )

    @property
    def start_address(self):
        if self.start_host is not None:
            return netaddr.IPAddress(self.start_host)
        return None

    @start_address.setter
    def start_address(self, address):
        self._deconstruct_start_address(address)

    @property
    def end_address(self):
        if self.end_host is not None:
            return netaddr.IPAddress(self.end_host)
        return None

    @end_address.setter
    def end_address(self, address):
        self._deconstruct_end_address(address)

    @property
    def size(self):
        if self.start_host is None or self.end_host is None:
            return None
        return netaddr.IPRange(self.start_host, self.end_host).size

    @property
    def ip_addresses(self):
        """IPAddresses whose host falls within this range (same namespace)."""
        return IPAddress.objects.filter(
            parent__namespace_id=self.parent.namespace_id,
            ip_version=self.ip_version,
            host__gte=self.start_host,
            host__lte=self.end_host,
        )

    def get_utilization(self):
        """Utilization of this range as a UtilizationData object (numerator, denominator)."""
        size = netaddr.IPRange(self.start_host, self.end_host).size
        count = self.ip_addresses.count()
        return UtilizationData(numerator=count, denominator=size)


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "locations",
    "webhooks",
)
class VLANGroup(PrimaryModel):
    """
    A VLAN group is an arbitrary collection of VLANs within which VLAN IDs and names must be unique.
    """

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, db_index=True, unique=True)
    location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        related_name="vlan_groups",
        blank=True,
        null=True,
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    range = PositiveRangeNumberTextField(
        blank=False,
        default="1-4094",
        help_text="Permitted VID range(s) as comma-separated list, default '1-4094' if left blank.",
        min_boundary=constants.VLAN_VID_MIN,
        max_boundary=constants.VLAN_VID_MAX,
    )

    class Meta:
        ordering = ("name",)
        verbose_name = "VLAN group"
        verbose_name_plural = "VLAN groups"

    @property
    def expanded_range(self):
        """
        Expand VLAN's range into a list of integers (VLAN IDs).
        """
        return parse_numeric_range(self.range)

    @property
    def available_vids(self):
        """
        Return all available VLAN IDs within this VLANGroup as a list.
        """
        used_ids = self.vlans.all().values_list("vid", flat=True)
        available = sorted([vid for vid in self.expanded_range if vid not in used_ids])

        return available

    def clean(self):
        super().clean()
        # Validate location
        if self.location is not None:
            if ContentType.objects.get_for_model(self) not in self.location.location_type.content_types.all():
                raise ValidationError(
                    {"location": f'VLAN groups may not associate to locations of type "{self.location.location_type}".'}
                )

        # Validate ranges for related VLANs.
        try:
            range_intervals = parse_numeric_range_to_intervals(self.range)
        except (TypeError, ValueError):
            # The range itself is invalid; clean_fields() has already reported that on the "range" field.
            pass
        else:
            out_of_range_vids = [
                _vlan.vid
                for _vlan in self.vlans.all()
                if not any(start <= _vlan.vid <= end for start, end in range_intervals)
            ]
            if out_of_range_vids:
                raise ValidationError(
                    {
                        "range": f"VLAN group range may not be re-sized due to existing VLANs (IDs: {','.join(map(str, out_of_range_vids))})."
                    }
                )

    def __str__(self):
        return self.name

    def get_next_available_vid(self):
        """
        Return the first available VLAN ID in the group's range.
        """
        _available_vids = self.available_vids
        return _available_vids[0] if _available_vids else None


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "locations",
    "statuses",
    "webhooks",
)
class VLAN(PrimaryModel):
    """
    A VLAN is a distinct layer two forwarding domain identified by a 12-bit integer (1-4094).
    Each VLAN must be assigned to a Location, however VLAN IDs need not be unique within a Location.
    A VLAN may optionally be assigned to a VLANGroup, within which all VLAN IDs and names but be unique.

    Like Prefixes, each VLAN is assigned an operational status and optionally a user-defined Role. A VLAN can have zero
    or more Prefixes assigned to it.
    """

    locations = models.ManyToManyField(
        to="dcim.Location",
        related_name="vlans",
        through="ipam.VLANLocationAssignment",
        blank=True,
    )
    vlan_group = models.ForeignKey(
        to="ipam.VLANGroup",
        on_delete=models.PROTECT,
        related_name="vlans",
        blank=True,
        null=True,
    )
    vid = models.PositiveSmallIntegerField(
        verbose_name="ID", validators=[MinValueValidator(1), MaxValueValidator(4094)]
    )
    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, db_index=True)
    status = StatusField(blank=False, null=False)
    role = RoleField(blank=True, null=True)
    tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        related_name="vlans",
        blank=True,
        null=True,
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    clone_fields = [
        "locations",
        "vlan_group",
        "tenant",
        "status",
        "role",
        "description",
    ]

    natural_key_field_names = ["pk"]
    objects = BaseManager.from_queryset(VLANQuerySet)()

    class Meta:
        ordering = (
            "vlan_group",
            "vid",
        )  # (location, group, vid) may be non-unique
        unique_together = [
            # 2.0 TODO: since group is nullable and NULL != NULL, we can have multiple non-group VLANs with
            # the same vid and name. We should probably fix this with a custom validate_unique() function.
            ["vlan_group", "vid"],
            ["vlan_group", "name"],
        ]
        verbose_name = "VLAN"
        verbose_name_plural = "VLANs"

    def __str__(self):
        return self.display or super().__str__()

    def __init__(self, *args, **kwargs):
        # TODO: Remove self._location, location @property once legacy `location` field is no longer supported
        self._location = kwargs.pop("location", None)
        super().__init__(*args, **kwargs)

    def save(self, *args, **kwargs):
        # Using atomic here cause legacy `location` is inserted into `locations`() which might result in an error.
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self._location:
                self.location = self._location

    @property
    def location(self):
        if self.locations.count() > 1:
            raise self.locations.model.MultipleObjectsReturned(
                "Multiple Location objects returned. Please refer to locations."
            )
        return self.locations.first()

    @location.setter
    def location(self, value):
        if self.locations.count() > 1:
            raise self.locations.model.MultipleObjectsReturned(
                "Multiple Location objects returned. Please refer to locations."
            )
        self.locations.set([value])

    @property
    def display(self):
        return f"{self.name} ({self.vid})"

    def get_interfaces(self):
        # Return all device interfaces assigned to this VLAN
        return Interface.objects.filter(Q(untagged_vlan_id=self.pk) | Q(tagged_vlans=self.pk)).distinct()

    def get_vminterfaces(self):
        # Return all VM interfaces assigned to this VLAN
        return VMInterface.objects.filter(Q(untagged_vlan_id=self.pk) | Q(tagged_vlans=self.pk)).distinct()

    @property
    def interfaces(self):
        return self.get_interfaces()

    @property
    def vminterfaces(self):
        return self.get_vminterfaces()

    def clean(self):
        super().clean()

        # Validate Vlan Group Range
        if self.vlan_group and self.vid not in self.vlan_group.expanded_range:
            raise ValidationError({"vid": f"VLAN ID is not contained in VLAN Group range ({self.vlan_group.range})"})


@extras_features("graphql")
class VLANLocationAssignment(BaseModel):
    vlan = models.ForeignKey("ipam.VLAN", on_delete=models.CASCADE, related_name="location_assignments")
    location = models.ForeignKey("dcim.Location", on_delete=models.CASCADE, related_name="vlan_assignments")
    is_metadata_associable_model = False

    class Meta:
        unique_together = ["vlan", "location"]
        ordering = ["vlan", "location"]

    def __str__(self):
        return f"{self.vlan}: {self.location}"


@extras_features(
    "custom_links",
    "custom_validators",
    "export_templates",
    "graphql",
    "webhooks",
)
class Service(PrimaryModel):
    """
    A Service represents a layer-four service (e.g. HTTP or SSH) running on a Device or VirtualMachine. A Service may
    optionally be tied to one or more specific IPAddresses belonging to its parent.
    """

    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.CASCADE,
        related_name="services",
        verbose_name="device",
        null=True,
        blank=True,
    )
    virtual_machine = models.ForeignKey(
        to="virtualization.VirtualMachine",
        on_delete=models.CASCADE,
        related_name="services",
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, db_index=True)
    protocol = models.CharField(max_length=50, choices=choices.ServiceProtocolChoices)
    ports = JSONArrayField(
        base_field=models.PositiveIntegerField(
            validators=[
                MinValueValidator(constants.SERVICE_PORT_MIN),
                MaxValueValidator(constants.SERVICE_PORT_MAX),
            ]
        ),
        verbose_name="Port numbers",
    )
    ip_addresses = models.ManyToManyField(
        to="ipam.IPAddress",
        related_name="services",
        blank=True,
        verbose_name="IP addresses",
    )
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)

    class Meta:
        ordering = (
            "protocol",
            "ports",
        )  # (protocol, port) may be non-unique
        constraints = [
            models.UniqueConstraint(fields=["name", "device"], name="unique_device_service_name"),
            models.UniqueConstraint(fields=["name", "virtual_machine"], name="unique_virtual_machine_service_name"),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_protocol_display()}/{self.port_list})"

    @property
    def parent(self):
        return self.device or self.virtual_machine

    natural_key_field_names = ["name", "virtual_machine", "device"]

    def clean(self):
        super().clean()

        # A Service must belong to a Device *or* to a VirtualMachine
        if self.device and self.virtual_machine:
            raise ValidationError("A service cannot be associated with both a device and a virtual machine.")
        if not self.device and not self.virtual_machine:
            raise ValidationError("A service must be associated with either a device or a virtual machine.")

    @property
    def port_list(self):
        return array_to_string(self.ports)
