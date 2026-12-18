import contextlib
import re

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.validators import UniqueTogetherValidator, UniqueValidator

from nautobot.core.api import (
    BaseModelSerializer,
    ChoiceField,
    ContentTypeField,
    NautobotModelSerializer,
    TimeZoneSerializerField,
    TreeModelSerializerMixin,
    ValidatedModelSerializer,
)
from nautobot.core.api.serializers import PolymorphicProxySerializer
from nautobot.core.api.utils import (
    get_nested_serializer_depth,
    nested_serializers_for_models,
    return_nested_serializer_data_based_on_depth,
    serialize_object_for_user,
    user_can_view_object,
)
from nautobot.core.models.utils import get_all_concrete_models
from nautobot.core.utils.config import get_settings_or_config
from nautobot.dcim.choices import (
    CableLengthUnitChoices,
    CableTypeChoices,
    ConsolePortTypeChoices,
    ControllerCapabilitiesChoices,
    DeviceFaceChoices,
    DeviceRedundancyGroupFailoverStrategyChoices,
    InterfaceDuplexChoices,
    InterfaceModeChoices,
    InterfaceRedundancyGroupProtocolChoices,
    InterfaceTypeChoices,
    PortTypeChoices,
    PowerFeedBreakerPoleChoices,
    PowerFeedPhaseChoices,
    PowerFeedSupplyChoices,
    PowerFeedTypeChoices,
    PowerOutletFeedLegChoices,
    PowerOutletTypeChoices,
    PowerPanelTypeChoices,
    PowerPathChoices,
    PowerPortTypeChoices,
    RackDimensionUnitChoices,
    RackElevationDetailRenderChoices,
    RackTypeChoices,
    RackWidthChoices,
    SubdeviceRoleChoices,
    WeightUnitChoices,
)
from nautobot.dcim.constants import (
    CABLE_TERMINATION_MODELS,
    CONTENT_TYPE_TO_TERMINATION_FK,
    RACK_ELEVATION_LEGEND_WIDTH_DEFAULT,
    TERMINATION_FK_FIELDS,
)
from nautobot.dcim.models import (
    Cable,
    CablePath,
    CableTermination,
    CableToCableTermination,
    CableType,
    ConsolePort,
    ConsolePortTemplate,
    ConsoleServerPort,
    ConsoleServerPortTemplate,
    Controller,
    ControllerManagedDeviceGroup,
    Device,
    DeviceBay,
    DeviceBayTemplate,
    DeviceClusterAssignment,
    DeviceFamily,
    DeviceRedundancyGroup,
    DeviceType,
    DeviceTypeToSoftwareImageFile,
    FrontPort,
    FrontPortTemplate,
    Interface,
    InterfaceRedundancyGroup,
    InterfaceRedundancyGroupAssociation,
    InterfaceTemplate,
    InterfaceVDCAssignment,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
    Module,
    ModuleBay,
    ModuleBayTemplate,
    ModuleFamily,
    ModuleType,
    PathEndpoint,
    Platform,
    PowerFeed,
    PowerOutlet,
    PowerOutletTemplate,
    PowerPanel,
    PowerPort,
    PowerPortTemplate,
    Rack,
    RackGroup,
    RackReservation,
    RearPort,
    RearPortTemplate,
    SoftwareImageFile,
    SoftwareVersion,
    VirtualChassis,
    VirtualDeviceContext,
)
from nautobot.extras.api.mixins import (
    TaggedModelSerializerMixin,
)
from nautobot.extras.utils import FeatureQuery


class CableTerminationModelSerializerMixin(serializers.ModelSerializer):
    cable = serializers.SerializerMethodField(read_only=True)
    cable_peer_type = serializers.SerializerMethodField(read_only=True)
    cable_peer = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field({"type": "object", "nullable": True})
    def get_cable(self, obj):
        """Return the connected Cable as a brief dict (or None)."""
        cable = obj.cable
        if cable is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, cable, "cable")

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_cable_peer_type(self, obj):
        peer = obj.get_cable_peer()
        if peer is not None:
            return f"{peer._meta.app_label}.{peer._meta.model_name}"
        return None

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="CableTermination",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(CableTermination)),
            allow_null=True,
        )
    )
    def get_cable_peer(self, obj):
        """
        Return the appropriate serializer for the cable termination model.

        For breakout/multi-termination cables, returns the first peer.
        """
        peer = obj.get_cable_peer()
        if peer is not None:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(self, depth, obj, peer, "cable_peer")
        return None


class PathEndpointModelSerializerMixin(ValidatedModelSerializer):
    connected_endpoint_type = serializers.SerializerMethodField(read_only=True)
    connected_endpoint = serializers.SerializerMethodField(read_only=True)
    connected_endpoint_reachable = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_connected_endpoint_type(self, obj):
        with contextlib.suppress(CablePath.DoesNotExist):
            path_obj = obj.cable_paths.first()
            if path_obj is not None and path_obj.destination is not None:
                return f"{path_obj.destination._meta.app_label}.{path_obj.destination._meta.model_name}"
        return None

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="PathEndpoint",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(PathEndpoint)),
            allow_null=True,
        )
    )
    def get_connected_endpoint(self, obj):
        """
        Return the appropriate serializer for the type of connected object.
        """
        with contextlib.suppress(CablePath.DoesNotExist):
            path_obj = obj.cable_paths.first()
            if path_obj is not None and path_obj.destination is not None:
                depth = get_nested_serializer_depth(self)
                return return_nested_serializer_data_based_on_depth(
                    self, depth, obj, path_obj.destination, "connected_endpoint"
                )
        return None

    @extend_schema_field(serializers.BooleanField(allow_null=True))
    def get_connected_endpoint_reachable(self, obj):
        with contextlib.suppress(CablePath.DoesNotExist):
            path_obj = obj.cable_paths.first()
            if path_obj is not None:
                return path_obj.is_active
        return None


class ModularDeviceComponentTemplateSerializerMixin:
    def validate(self, data):
        """Validate device_type and module_type field constraints for modular device component templates."""
        if data.get("device_type") and data.get("module_type"):
            raise serializers.ValidationError("Only one of device_type or module_type must be set")
        if data.get("device_type"):
            validator = UniqueTogetherValidator(queryset=self.Meta.model.objects.all(), fields=("device_type", "name"))
            validator(data, self)
        if data.get("module_type"):
            validator = UniqueTogetherValidator(queryset=self.Meta.model.objects.all(), fields=("module_type", "name"))
            validator(data, self)
        return super().validate(data)


class ModularDeviceComponentSerializerMixin:
    def validate(self, data):
        """Validate device and module field constraints for modular device components."""
        if data.get("device") and (data.get("module") and data["module"].device != data["device"]):
            raise serializers.ValidationError("module is installed in a different device")
        if data.get("device") and not data.get("module"):
            validator = UniqueTogetherValidator(
                queryset=self.Meta.model.objects.filter(module__isnull=True), fields=("device", "name")
            )
            validator(data, self)
        if data.get("module"):
            validator = UniqueTogetherValidator(queryset=self.Meta.model.objects.all(), fields=("module", "name"))
            validator(data, self)
        return super().validate(data)


#
# Locations
#


class LocationTypeSerializer(TreeModelSerializerMixin, NautobotModelSerializer):
    content_types = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("locations").get_query()),
        required=False,
        many=True,
    )

    class Meta:
        model = LocationType
        fields = "__all__"


class LocationSerializer(
    TaggedModelSerializerMixin,
    TreeModelSerializerMixin,
    NautobotModelSerializer,
):
    time_zone = TimeZoneSerializerField(required=False, allow_null=True)
    circuit_count = serializers.IntegerField(read_only=True)
    device_count = serializers.IntegerField(read_only=True)
    prefix_count = serializers.IntegerField(read_only=True)
    rack_count = serializers.IntegerField(read_only=True)
    virtual_machine_count = serializers.IntegerField(read_only=True)
    vlan_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Location
        fields = "__all__"
        # https://www.django-rest-framework.org/api-guide/validators/#optional-fields
        validators = []

    def validate(self, attrs):
        # Validate uniqueness of (parent, name) since we omitted the automatically created validator from Meta.
        if attrs.get("parent") and attrs.get("name"):
            validator = UniqueTogetherValidator(queryset=Location.objects.all(), fields=("parent", "name"))
            validator(attrs, self)

        super().validate(attrs)

        return attrs


#
# Racks
#


class RackGroupSerializer(TreeModelSerializerMixin, NautobotModelSerializer):
    rack_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = RackGroup
        fields = "__all__"


class RackSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=RackTypeChoices, allow_blank=True, required=False)
    width = ChoiceField(choices=RackWidthChoices, required=False, help_text="Rail-to-rail width (in inches)")
    outer_unit = ChoiceField(choices=RackDimensionUnitChoices, allow_blank=True, required=False)
    device_count = serializers.IntegerField(read_only=True)
    power_feed_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Rack
        fields = "__all__"
        # Omit the UniqueTogetherValidators that would be automatically added to validate (rack_group, facility_id) and (rack_group, name).
        # This prevents facility_id and rack_group from being interpreted as required fields.
        validators = []

    def validate(self, attrs):
        # Validate uniqueness of (rack_group, name) since we omitted the automatically-created validator above.
        if attrs.get("rack_group", None):
            validator = UniqueTogetherValidator(queryset=Rack.objects.all(), fields=("rack_group", "name"))
            validator(attrs, self)
        # Validate uniqueness of (rack_group, facility_id) since we omitted the automatically-created validator above.
        if attrs.get("facility_id", None) and attrs.get("rack_group", None):
            validator = UniqueTogetherValidator(queryset=Rack.objects.all(), fields=("rack_group", "facility_id"))
            validator(attrs, self)

        # Enforce model validation
        super().validate(attrs)

        return attrs


class RackUnitSerializer(serializers.Serializer):
    """
    A rack unit is an abstraction formed by the set (rack, position, face); it does not exist as a row in the database.
    """

    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    face = ChoiceField(choices=DeviceFaceChoices, read_only=True)
    occupied = serializers.BooleanField(read_only=True)


class RackReservationSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    units = serializers.ListField(
        child=serializers.IntegerField(),
        help_text="List of rack unit numbers to reserve",
    )

    class Meta:
        model = RackReservation
        fields = "__all__"
        extra_kwargs = {
            "user": {
                "help_text": "User to associate to reservations. If unspecified, the current user will be used.",
                "required": False,
            },
        }

    def to_internal_value(self, data):
        """Add the requesting user as the owner of the RackReservation if not otherwise specified."""
        if "user" not in data and not self.partial:
            data["user"] = self.context["request"].user.id
        return super().to_internal_value(data)


class RackElevationDetailFilterSerializer(serializers.Serializer):
    q = serializers.CharField(required=False, default=None)
    face = serializers.ChoiceField(choices=DeviceFaceChoices, default=DeviceFaceChoices.FACE_FRONT)
    render = serializers.ChoiceField(
        choices=RackElevationDetailRenderChoices,
        default=RackElevationDetailRenderChoices.RENDER_JSON,
    )
    unit_width = serializers.IntegerField(required=False)
    unit_height = serializers.IntegerField(required=False)
    legend_width = serializers.IntegerField(default=RACK_ELEVATION_LEGEND_WIDTH_DEFAULT)
    exclude = serializers.UUIDField(required=False, default=None)
    expand_devices = serializers.BooleanField(required=False, default=True)
    include_images = serializers.BooleanField(required=False, default=True)
    display_fullname = serializers.BooleanField(required=False, default=True)
    is_occupied = serializers.BooleanField(required=False, allow_null=True, default=None)

    def validate(self, attrs):
        attrs.setdefault("unit_width", get_settings_or_config("RACK_ELEVATION_DEFAULT_UNIT_WIDTH", fallback=230))
        attrs.setdefault("unit_height", get_settings_or_config("RACK_ELEVATION_DEFAULT_UNIT_HEIGHT", fallback=22))
        return attrs


#
# Device types
#


class ManufacturerSerializer(NautobotModelSerializer):
    cloud_account_count = serializers.IntegerField(read_only=True)
    device_type_count = serializers.IntegerField(read_only=True)
    inventory_item_count = serializers.IntegerField(read_only=True)
    platform_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Manufacturer
        fields = "__all__"


class DeviceFamilySerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    device_type_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = DeviceFamily
        fields = "__all__"


class DeviceTypeSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    depth_unit = ChoiceField(choices=RackDimensionUnitChoices, allow_blank=True, required=False)
    weight_unit = ChoiceField(choices=WeightUnitChoices, allow_blank=True, required=False)
    subdevice_role = ChoiceField(choices=SubdeviceRoleChoices, allow_blank=True, required=False)
    front_image = serializers.ImageField(allow_null=True, required=False)
    rear_image = serializers.ImageField(allow_null=True, required=False)
    device_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = DeviceType
        fields = "__all__"

        extra_kwargs = {
            "device_family": {
                "required": False,
            },
        }


class ConsolePortTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=ConsolePortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = ConsolePortTemplate
        fields = "__all__"
        validators = []


class ConsoleServerPortTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=ConsolePortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = ConsoleServerPortTemplate
        fields = "__all__"
        validators = []


#
# Interface Redundancy group
#


class InterfaceRedundancyGroupAssociationSerializer(ValidatedModelSerializer):
    """InterfaceRedundancyGroupAssociation Serializer."""

    class Meta:
        """Meta attributes."""

        model = InterfaceRedundancyGroupAssociation
        fields = "__all__"


class InterfaceRedundancyGroupSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    """InterfaceRedundancyGroup Serializer."""

    protocol = ChoiceField(choices=InterfaceRedundancyGroupProtocolChoices, allow_blank=True, required=False)

    class Meta:
        """Meta attributes."""

        model = InterfaceRedundancyGroup
        fields = "__all__"
        extra_kwargs = {
            "interfaces": {"source": "interface_redundancy_group_associations", "many": True, "read_only": True},
        }


class PowerPortTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=PowerPortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = PowerPortTemplate
        fields = "__all__"
        validators = []


class PowerOutletTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=PowerOutletTypeChoices, allow_blank=True, required=False)
    feed_leg = ChoiceField(choices=PowerOutletFeedLegChoices, allow_blank=True, required=False)

    class Meta:
        model = PowerOutletTemplate
        fields = "__all__"
        validators = []


class InterfaceTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=InterfaceTypeChoices)
    port_type = ChoiceField(choices=PortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = InterfaceTemplate
        fields = "__all__"
        validators = []


class RearPortTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=PortTypeChoices)

    class Meta:
        model = RearPortTemplate
        fields = "__all__"
        validators = []


class FrontPortTemplateSerializer(ModularDeviceComponentTemplateSerializerMixin, NautobotModelSerializer):
    type = ChoiceField(choices=PortTypeChoices)

    class Meta:
        model = FrontPortTemplate
        fields = "__all__"
        validators = [
            UniqueTogetherValidator(
                queryset=FrontPortTemplate.objects.all(),
                fields=("rear_port_template", "rear_port_position"),
            ),
        ]


class DeviceBayTemplateSerializer(NautobotModelSerializer):
    class Meta:
        model = DeviceBayTemplate
        fields = "__all__"


#
# Devices
#


class PlatformSerializer(NautobotModelSerializer):
    network_driver_mappings = serializers.DictField(
        child=serializers.CharField(),
        read_only=True,
        help_text=(
            "Dictionary of library-specific network drivers, derived from network_driver by the "
            "netutils library mapping or the NETWORK_DRIVERS setting."
        ),
    )
    device_count = serializers.IntegerField(read_only=True)
    virtual_machine_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Platform
        fields = "__all__"


class DeviceBaySerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = DeviceBay
        fields = "__all__"


class DeviceSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    face = ChoiceField(choices=DeviceFaceChoices, allow_blank=True, required=False)
    config_context = serializers.SerializerMethodField()

    class Meta:
        model = Device
        fields = "__all__"
        validators = []
        extra_kwargs = {
            "parent_bay": {"required": False, "allow_null": True},
            "vc_position": {"label": "Virtual chassis position"},
            "vc_priority": {"label": "Virtual chassis priority"},
            "clusters": {"read_only": True},
        }

    def get_field_names(self, declared_fields, info):
        """
        Add a couple of special fields to the serializer.

        - As parent_bay is the reverse side of a OneToOneField, DRF can handle it but it isn't auto-included.
        - Config context is expensive to compute and so it's opt-in only.
        """
        fields = list(super().get_field_names(declared_fields, info))
        self.extend_field_names(fields, "parent_bay")
        self.extend_field_names(fields, "config_context", opt_in_only=True)
        return fields

    @extend_schema_field(serializers.DictField)
    def get_config_context(self, obj):
        return obj.get_config_context()

    def validate(self, attrs):
        # Validate uniqueness of (rack, position, face) since we omitted the automatically-created validator from Meta.
        if attrs.get("rack") and attrs.get("position") and attrs.get("face"):
            validator = UniqueTogetherValidator(
                queryset=Device.objects.all(),
                fields=("rack", "position", "face"),
                message=f"The position and face is already occupied on this rack. {UniqueTogetherValidator.message}",
            )
            validator(attrs, self)

        # Validate parent bay
        if parent_bay := attrs.get("parent_bay", None):
            if parent_bay.installed_device and parent_bay.installed_device != self.instance:
                raise ValidationError(
                    {
                        "installed_device": f"Cannot install device; parent bay is already taken ({parent_bay.installed_device})"
                    }
                )

            # Child devices must be assigned to the same location/rack as the parent device (mirrors the
            # PopulateDeviceBayForm queryset used by the UI).
            if "location" in attrs or self.instance is None:
                device_location = attrs.get("location")
            else:
                device_location = self.instance.location
            if "rack" in attrs or self.instance is None:
                device_rack = attrs.get("rack")
            else:
                device_rack = self.instance.rack
            if device_location != parent_bay.device.location or device_rack != parent_bay.device.rack:
                raise ValidationError(
                    {
                        "parent_bay": (
                            "Cannot install device; child devices must first be assigned to the location/rack "
                            f"of the parent device (location: {parent_bay.device.location}, "
                            f"rack: {parent_bay.device.rack})"
                        )
                    }
                )

            if self.instance:
                parent_bay.installed_device = self.instance
                parent_bay.full_clean()

        # Enforce model validation
        super().validate(self.base_data(attrs))

        return attrs

    def base_data(self, data):
        return {key: value for key, value in data.items() if key != "parent_bay"}

    def create(self, validated_data):
        instance = super().create(self.base_data(validated_data))
        self.update_parent_bay(validated_data, instance)
        return instance

    def update(self, instance, validated_data):
        instance = super().update(instance, self.base_data(validated_data))
        self.update_parent_bay(validated_data, instance)
        return instance

    def update_parent_bay(self, validated_data, instance):
        update_parent_bay = "parent_bay" in validated_data.keys()
        parent_bay = validated_data.get("parent_bay")
        if update_parent_bay:
            if parent_bay:
                parent_bay.installed_device = instance
                parent_bay.save()
            elif hasattr(instance, "parent_bay"):
                parent_bay = instance.parent_bay
                parent_bay.installed_device = None
                parent_bay.validated_save()


class DeviceNAPALMSerializer(serializers.Serializer):
    method = serializers.DictField()


class ConsoleServerPortSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=ConsolePortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = ConsoleServerPort
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []


class ConsolePortSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=ConsolePortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = ConsolePort
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []


class PowerOutletSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=PowerOutletTypeChoices, allow_blank=True, required=False)
    feed_leg = ChoiceField(choices=PowerOutletFeedLegChoices, allow_blank=True, required=False)

    class Meta:
        model = PowerOutlet
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []


class PowerPortSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=PowerPortTypeChoices, allow_blank=True, required=False)

    class Meta:
        model = PowerPort
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []


class InterfaceCommonSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    def validate(self, attrs):
        # Validate many-to-many VLAN assignments
        mode = attrs.get("mode", getattr(self.instance, "mode", None))

        if mode != InterfaceModeChoices.MODE_TAGGED:
            if attrs.get("tagged_vlans"):
                raise serializers.ValidationError(
                    {
                        "tagged_vlans": f"Mode must be set to {InterfaceModeChoices.MODE_TAGGED} when specifying tagged_vlans"
                    }
                )

            if attrs.get("tagged_vlans") != [] and self.instance and self.instance.tagged_vlans.exists():
                raise serializers.ValidationError({"tagged_vlans": f"Clear tagged_vlans to set mode to {mode}"})

        return super().validate(attrs)


class InterfaceSerializer(
    ModularDeviceComponentSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    InterfaceCommonSerializer,
):
    type = ChoiceField(choices=InterfaceTypeChoices)
    port_type = ChoiceField(choices=PortTypeChoices, allow_blank=True, required=False)
    mode = ChoiceField(choices=InterfaceModeChoices, allow_blank=True, required=False)
    mac_address = serializers.CharField(allow_blank=True, allow_null=True, required=False)
    ip_address_count = serializers.IntegerField(read_only=True, source="_ip_address_count")
    speed = serializers.IntegerField(required=False, allow_null=True)
    duplex = ChoiceField(choices=InterfaceDuplexChoices, allow_blank=True, required=False)

    class Meta:
        model = Interface
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []

    def validate(self, data):
        # Validate many-to-many VLAN assignments
        device = self.instance.device if self.instance else data.get("device")
        location = None
        if device:
            location = device.location
        if location:
            location_ids = location.ancestors(include_self=True).values_list("id", flat=True)
        else:
            location_ids = []
        for vlan in data.get("tagged_vlans", []):
            if vlan.locations.exists() and not vlan.locations.filter(pk__in=location_ids).exists():
                raise serializers.ValidationError(
                    {
                        "tagged_vlans": f"VLAN {vlan} must have the same location as the interface's parent device, "
                        f"or is in one of the parents of the interface's parent device's location, or it must be global."
                    }
                )

        return super().validate(data)


class RearPortSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=PortTypeChoices)

    class Meta:
        model = RearPort
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = []


class FrontPortSerializer(
    ModularDeviceComponentSerializerMixin,
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=PortTypeChoices)

    class Meta:
        model = FrontPort
        fields = "__all__"
        # `cable` is no longer a model field; the SerializerMethodField on the mixin handles it.
        validators = [
            UniqueTogetherValidator(
                queryset=FrontPort.objects.all(),
                fields=("rear_port", "rear_port_position"),
            ),
        ]


class DeviceRedundancyGroupSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    failover_strategy = ChoiceField(
        choices=DeviceRedundancyGroupFailoverStrategyChoices,
        allow_blank=True,
        default=DeviceRedundancyGroupFailoverStrategyChoices.FAILOVER_UNSPECIFIED,
    )

    class Meta:
        model = DeviceRedundancyGroup
        fields = "__all__"


#
# Inventory items
#


class InventoryItemSerializer(TaggedModelSerializerMixin, TreeModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = InventoryItem
        fields = "__all__"
        # https://www.django-rest-framework.org/api-guide/validators/#optional-fields
        validators = []

    def validate(self, attrs):
        # Validate uniqueness of (device, parent, name) since we omitted the automatically created validator from Meta.
        if attrs.get("device") and attrs.get("parent") and attrs.get("name"):
            validator = UniqueTogetherValidator(
                queryset=InventoryItem.objects.all(),
                fields=("device", "parent", "name"),
            )
            validator(attrs, self)

        super().validate(attrs)

        return attrs


#
# Cables
#


@extend_schema_field(
    {
        "type": "array",
        "description": (
            "A-to-B lane mapping. Each entry represents one logical lane, giving its label and "
            "its (connector, position) coordinates on each side. If empty on write, it is "
            "auto-populated from a_connectors / b_connectors / total_lanes."
        ),
        "items": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "a_connector": {"type": "integer"},
                "a_position": {"type": "integer"},
                "b_connector": {"type": "integer"},
                "b_position": {"type": "integer"},
            },
            "required": ["label", "a_connector", "a_position", "b_connector", "b_position"],
        },
    }
)
class CableTypeMappingField(serializers.JSONField):
    """JSONField carrying the OpenAPI schema for the CableType `mapping` field.

    The `extend_schema_field` annotation must live on this class rather than on a field instance:
    DRF's `Field.__deepcopy__` re-instantiates declared fields from their original constructor
    arguments when a serializer binds its fields, discarding instance attributes such as the
    schema override (see `CableTerminationsPayloadField` below for the same pattern).
    """


class CableTypeSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    mapping = CableTypeMappingField(required=False)

    class Meta:
        model = CableType
        fields = "__all__"


class CableToCableTerminationSerializer(ValidatedModelSerializer):
    class Meta:
        model = CableToCableTermination
        fields = "__all__"


class CableSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    termination_a_type = ContentTypeField(
        queryset=ContentType.objects.filter(CABLE_TERMINATION_MODELS), required=False, allow_null=True
    )
    termination_b_type = ContentTypeField(
        queryset=ContentType.objects.filter(CABLE_TERMINATION_MODELS), required=False, allow_null=True
    )
    termination_a = serializers.SerializerMethodField(read_only=True)
    termination_b = serializers.SerializerMethodField(read_only=True)
    termination_a_id = serializers.UUIDField(required=False, allow_null=True)
    termination_b_id = serializers.UUIDField(required=False, allow_null=True)
    length_unit = ChoiceField(choices=CableLengthUnitChoices, allow_blank=True, required=False)
    type = ChoiceField(choices=CableTypeChoices, allow_blank=True, required=False)
    total_lanes = serializers.IntegerField(read_only=True)
    connected_lanes = serializers.IntegerField(read_only=True)
    # `SerializerMethodField` (rather than a declared nested field) so the per-request `?depth=N`
    # context drives the brief-vs-nested rendering of each slot. Writes are handled separately by
    # peeking at `self.initial_data` in `validate()` and applying via `_apply_terminations()`; see
    # those methods below. The on-wire shape is a flat dict keyed by side plus 1-indexed connector
    # number (e.g. "a1", "b1"), one key per physical connector on the cable.
    terminations = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Cable
        # Suppress the typed M2M reverse accessors (`interfaces`, `front_ports`, etc.) from the
        # serializer output — they list terminations without `cable_end`/`connector`, so they can't
        # convey breakout-lane structure. The `terminations` field below replaces them with the
        # through-row view that carries lane info.
        exclude = [
            "circuit_terminations",
            "console_ports",
            "console_server_ports",
            "front_ports",
            "interfaces",
            "power_feeds",
            "power_outlets",
            "power_ports",
            "rear_ports",
        ]
        # Include `terminations` in the default response (without `?exclude_m2m=False`); without this
        # opt-in, `OptInFieldsMixin` would mark the nested ListSerializer write-only by default.
        default_m2m_fields = ["terminations"]
        extra_kwargs = {
            "color": {"help_text": "RGB color in hexadecimal (e.g. 00ff00)"},
        }

    @extend_schema_field(
        {
            "type": "object",
            "description": (
                "Terminations on this cable, keyed by side ('a'/'b') plus 1-indexed connector "
                "number. A standard cable has one connector per side ('a1', 'b1'); higher "
                "connector numbers ('a2', 'b2', ...) appear only on breakout cables with "
                "multiple connectors per side. Each value is a brief representation (default "
                "depth) or the full nested serializer (`?depth>=1`) of the termination at that "
                "connector; polymorphic across Interface / CircuitTermination / ConsolePort / "
                "FrontPort / RearPort / PowerPort / PowerOutlet / PowerFeed. Uncabled connectors "
                "on breakout cables are represented as `null`."
            ),
            "additionalProperties": {
                "allOf": [{"$ref": "#/components/schemas/CableTermination"}],
                "nullable": True,
            },
        }
    )
    def get_terminations(self, obj):
        depth = get_nested_serializer_depth(self)
        rows_by_slot = {(row.cable_end, row.connector): row for row in obj.terminations.all()}
        if obj.cable_type_id:
            a_connectors = obj.cable_type.a_connectors
            b_connectors = obj.cable_type.b_connectors
        else:
            a_connectors = 1
            b_connectors = 1
        result = {}
        for side, count in (("A", a_connectors), ("B", b_connectors)):
            for connector in range(1, count + 1):
                key = f"{side.lower()}{connector}"
                row = rows_by_slot.get((side, connector))
                if row is None:
                    result[key] = None
                    continue
                termination = row.termination
                if termination is None:
                    result[key] = None
                    continue
                result[key] = return_nested_serializer_data_based_on_depth(
                    self, depth, obj, termination, f"termination_{side.lower()}"
                )
        return result

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if user_can_view_object(self.context.get("request"), instance) or not self.is_nested:
            # Populate termination fields from model properties for read
            content_type_a = instance.termination_a_type
            content_type_b = instance.termination_b_type
            data["termination_a_type"] = (
                f"{content_type_a.app_label}.{content_type_a.model}" if content_type_a else None
            )
            data["termination_b_type"] = (
                f"{content_type_b.app_label}.{content_type_b.model}" if content_type_b else None
            )
            data["termination_a_id"] = str(instance.termination_a_id) if instance.termination_a_id else None
            data["termination_b_id"] = str(instance.termination_b_id) if instance.termination_b_id else None

        return data

    def _get_termination(self, obj, side):
        termination = getattr(obj, f"termination_{side.lower()}")
        if termination is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(
            self, depth, obj, termination, f"termination_{side.lower()}"
        )

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="CableTermination",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(CableTermination)),
            allow_null=True,
        )
    )
    def get_termination_a(self, obj):
        return self._get_termination(obj, "a")

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="CableTermination",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(CableTermination)),
            allow_null=True,
        )
    )
    def get_termination_b(self, obj):
        return self._get_termination(obj, "b")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # Both the legacy `termination_<side>_type`/`_id` fields and the new `terminations` payload
        # describe the same underlying CableToCableTermination rows; normalize both into a single
        # `_terminations_payload` list here so `create()` / `update()` have only one shape to apply.
        # `terminations` is declared read-only as a SerializerMethodField (so it appears in
        # responses and respects `?depth`), but it's also writable through this peek at
        # `initial_data`. Per-entry validation is deferred to `_apply_terminations` so it can be
        # delegated to `CableToCableTerminationSerializer` once we have the cable's pk.
        payload = self._legacy_termination_entries(attrs)
        if "terminations" in self.initial_data:
            # If both legacy fields and a `terminations` payload are present, the `terminations`
            # entries apply after the legacy ones — last writer wins on overlapping (side, connector).
            payload.extend(self._parse_terminations_payload(self.initial_data["terminations"]))
        if payload:
            attrs["_terminations_payload"] = payload
        return attrs

    def _parse_terminations_payload(self, raw):
        """Translate the dict-shape `terminations` input into internal `_apply_terminations` entries.

        Input shape:
            {"a1": null | {"object_type": "<app.model>", "id": "<uuid>"}, "b1": ...}

        Output: list of {"cable_end": "A"/"B", "connector": int, <fk>: id?} dicts. A slot whose
        value is `null` (or an empty dict) yields an entry with no FK set, signaling delete to
        `_apply_terminations`. Only sides/connectors present in the input are touched; absent
        slots are left alone (PATCH merge semantics, with explicit `null` as the delete sentinel).
        """
        if not isinstance(raw, dict):
            raise serializers.ValidationError(
                {"terminations": "Expected an object keyed by side and connector (e.g. 'a1', 'b2')."}
            )
        entries = []
        for side_connector_key, value in raw.items():
            match = re.fullmatch(r"(?P<side>[ab])(?P<connector>\d+)", side_connector_key)
            if not match:
                raise serializers.ValidationError(
                    {
                        "terminations": {
                            side_connector_key: "Key must be a side ('a'/'b') followed by a connector number, e.g. 'a1'."
                        }
                    }
                )
            side_key, connector = match.group("side"), int(match.group("connector"))
            entry = {"cable_end": side_key.upper(), "connector": connector}
            if value is None:
                entries.append(entry)
                continue
            if not isinstance(value, dict):
                raise serializers.ValidationError(
                    {"terminations": {side_connector_key: "Expected null or an {object_type, id} object."}}
                )
            object_type = value.get("object_type")
            term_id = value.get("id")
            if not object_type or not term_id:
                raise serializers.ValidationError(
                    {"terminations": {side_connector_key: "Required keys: 'object_type' and 'id'."}}
                )
            try:
                app_label, model = object_type.split(".")
            except (AttributeError, ValueError) as exc:
                raise serializers.ValidationError(
                    {
                        "terminations": {
                            side_connector_key: {"object_type": "Must be of the form 'app_label.modelname'."}
                        }
                    }
                ) from exc
            fk = CONTENT_TYPE_TO_TERMINATION_FK.get((app_label, model))
            if fk is None:
                raise serializers.ValidationError(
                    {
                        "terminations": {
                            side_connector_key: {"object_type": f"{object_type} is not a valid cable termination type."}
                        }
                    }
                )
            entry[fk] = term_id
            entries.append(entry)
        return entries

    def _apply_terminations(self, cable, raw_payload):
        """Apply `terminations` write payload to a saved Cable, delegating per-row validation.

        Each entry is matched on `(cable_end, connector)`. An entry with no per-type FK set is
        a delete signal: the existing row at that (side, connector) is removed if present. All
        other entries are handed to `CableToCableTerminationSerializer` for create/update.
        """
        for entry in raw_payload:
            cable_end = entry["cable_end"]
            connector = entry["connector"]
            error_key = {"terminations": {cable_end.lower(): {str(connector): None}}}
            existing = CableToCableTermination.objects.filter(
                cable=cable, cable_end=cable_end, connector=connector
            ).first()

            # If no per-type FK is set with a non-null value, treat the entry as a delete signal.
            if not any(entry.get(fk) is not None for fk in TERMINATION_FK_FIELDS):
                if existing is not None:
                    existing.delete()
                continue

            payload = {"cable": cable.pk, **{k: entry[k] for k in entry if k != "id"}}
            # When updating, clear any previously-set FK that the new payload doesn't mention,
            # so the row's "at most one FK" constraint stays satisfied across type changes.
            if existing is not None:
                for fk in TERMINATION_FK_FIELDS:
                    if fk not in entry and getattr(existing, f"{fk}_id", None) is not None:
                        payload[fk] = None

            row_serializer = CableToCableTerminationSerializer(instance=existing, data=payload, context=self.context)
            try:
                row_serializer.is_valid(raise_exception=True)
                row_serializer.save()
            except serializers.ValidationError as exc:
                error_key["terminations"][cable_end.lower()][str(connector)] = exc.detail
                raise serializers.ValidationError(error_key) from exc

    def _legacy_termination_entries(self, validated_data):
        """Pop and translate `termination_a/b_type/_id` into `_apply_terminations` entries (connector 1)."""
        term_a_type = validated_data.pop("termination_a_type", None)
        term_a_id = validated_data.pop("termination_a_id", None)
        term_b_type = validated_data.pop("termination_b_type", None)
        term_b_id = validated_data.pop("termination_b_id", None)
        entries = []
        for term_type, term_id, side in (
            (term_a_type, term_a_id, "a"),
            (term_b_type, term_b_id, "b"),
        ):
            if not (term_type and term_id):
                continue
            fk_name = CONTENT_TYPE_TO_TERMINATION_FK.get((term_type.app_label, term_type.model))
            if fk_name is None:
                raise serializers.ValidationError(
                    {
                        f"termination_{side}_type": (
                            f"{term_type.app_label}.{term_type.model} is not a valid cable termination type."
                        )
                    }
                )
            entries.append({"cable_end": side.upper(), "connector": 1, fk_name: term_id})
        return entries

    def create(self, validated_data):
        terminations_payload = validated_data.pop("_terminations_payload", None)
        with transaction.atomic():
            cable = Cable(**validated_data)
            cable.validated_save()
            if terminations_payload:
                self._apply_terminations(cable, terminations_payload)
        return cable

    def update(self, instance, validated_data):
        terminations_payload = validated_data.pop("_terminations_payload", None)
        with transaction.atomic():
            cable = super().update(instance, validated_data)
            if terminations_payload:
                self._apply_terminations(cable, terminations_payload)
        return cable


@extend_schema_field(
    {
        "type": "object",
        "description": (
            "Terminations to apply, keyed by side ('a'/'b') plus 1-indexed connector number. "
            "A standard cable has one connector per side ('a1', 'b1'); higher connector numbers "
            "('a2', 'b2', ...) apply only to breakout cables with multiple connectors per side. "
            "Each value is either `null` (delete the existing termination at this connector) or "
            'an `{"object_type": "<app.model>", "id": "<uuid>"}` reference to the termination '
            "to plug in. Connectors omitted from the payload are left untouched (PATCH-style "
            "merge semantics)."
        ),
        "additionalProperties": {
            "nullable": True,
            "type": "object",
            "properties": {
                "object_type": {"type": "string", "example": "dcim.interface"},
                "id": {"type": "string", "format": "uuid"},
            },
            "required": ["object_type", "id"],
        },
    }
)
class CableTerminationsPayloadField(serializers.JSONField):
    """JSONField carrying the OpenAPI schema for the writable Cable `terminations` payload.

    The `extend_schema_field` annotation must live on this class rather than on a field instance:
    DRF's `Field.__deepcopy__` re-instantiates declared fields from their original constructor
    arguments when a serializer binds its fields, discarding instance attributes such as the
    schema override (which would leave the field typed as a bare untyped object in the schema).
    """


class WritableCableSerializer(CableSerializer):
    """Schema-only variant of `CableSerializer` advertising the writable `terminations` payload.

    The runtime `CableSerializer.terminations` field is a `SerializerMethodField` (for depth-aware
    reads), so drf-spectacular marks it `readOnly: true` by default. This subclass overrides the
    field with a writable JSON field purely so the OpenAPI request body schema for POST/PUT/PATCH
    on `/api/dcim/cables/` advertises `terminations` as writable, and documents its accepted shape.

    Not used at runtime; referenced only from `@extend_schema_view` on `CableViewSet`.
    """

    terminations = CableTerminationsPayloadField(required=False)


class TracedCableSerializer(BaseModelSerializer):
    """
    Used only while tracing a cable path.
    """

    class Meta:
        model = Cable
        fields = "__all__"


class CablePathSerializer(serializers.ModelSerializer):
    origin_type = ContentTypeField(read_only=True)
    origin = serializers.SerializerMethodField(read_only=True)
    destination_type = ContentTypeField(read_only=True)
    destination = serializers.SerializerMethodField(read_only=True)
    path = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = CablePath
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="PathEndpoint",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(PathEndpoint)),
        )
    )
    def get_origin(self, obj):
        """
        Return the appropriate serializer for the origin.
        """
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.origin, "origin")

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="PathEndpoint",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(PathEndpoint)),
            allow_null=True,
        )
    )
    def get_destination(self, obj):
        """
        Return the appropriate serializer for the destination, if any.
        """
        if obj.destination_id is not None:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.destination, "destination")
        return None

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="CableTermination",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(CableTermination)),
            many=True,
        )
    )
    def get_path(self, obj):
        # Path nodes are loaded by `CablePath.get_path()` from each model's default manager with no user
        # context, so each node must be permission-checked before being serialized in full. Note this applies
        # regardless of `?depth`, unlike the `origin`/`destination` fields above.
        request = self.context["request"]
        return [serialize_object_for_user(node, request) for node in obj.get_path()]


#
# Interface connections
#


class InterfaceConnectionSerializer(ValidatedModelSerializer):
    """
    Read-only serializer for an interface-to-interface connection.

    Operates on `CablePath` rows internally (so each breakout lane is a distinct connection) but
    exposes the legacy `interface_a` / `interface_b` / `connected_endpoint_reachable` JSON shape
    that the `/dcim/interface-connections/` API has historically returned.
    """

    interface_a = InterfaceSerializer(source="origin")
    interface_b = InterfaceSerializer(source="destination")
    connected_endpoint_reachable = serializers.BooleanField(source="is_active", read_only=True, allow_null=True)

    class Meta:
        model = CablePath
        fields = ["interface_a", "interface_b", "connected_endpoint_reachable"]


#
# Virtual chassis
#


class VirtualChassisSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    member_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = VirtualChassis
        fields = "__all__"


#
# Power panels
#


class PowerPanelSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    panel_type = ChoiceField(choices=PowerPanelTypeChoices, allow_blank=True, required=False)
    power_path = ChoiceField(choices=PowerPathChoices, allow_blank=True, required=False)
    power_feed_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = PowerPanel
        fields = "__all__"


class PowerFeedSerializer(
    TaggedModelSerializerMixin,
    CableTerminationModelSerializerMixin,
    PathEndpointModelSerializerMixin,
    NautobotModelSerializer,
):
    type = ChoiceField(choices=PowerFeedTypeChoices, default=PowerFeedTypeChoices.TYPE_PRIMARY)
    power_path = ChoiceField(choices=PowerPathChoices, allow_blank=True, required=False)
    supply = ChoiceField(choices=PowerFeedSupplyChoices, default=PowerFeedSupplyChoices.SUPPLY_AC)
    phase = ChoiceField(choices=PowerFeedPhaseChoices, default=PowerFeedPhaseChoices.PHASE_SINGLE)
    breaker_pole_count = ChoiceField(
        choices=PowerFeedBreakerPoleChoices, allow_blank=True, allow_null=True, required=False
    )

    class Meta:
        model = PowerFeed
        fields = "__all__"


#
# Software image files
#


class SoftwareImageFileSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = SoftwareImageFile
        fields = "__all__"


class SoftwareVersionSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = SoftwareVersion
        fields = "__all__"


class DeviceTypeToSoftwareImageFileSerializer(ValidatedModelSerializer):
    class Meta:
        model = DeviceTypeToSoftwareImageFile
        fields = "__all__"


class ControllerSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    capabilities = serializers.ListField(
        child=ChoiceField(choices=ControllerCapabilitiesChoices, required=False),
        allow_empty=True,
        allow_null=True,
        required=False,
    )

    class Meta:
        model = Controller
        fields = "__all__"


class ControllerManagedDeviceGroupSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    capabilities = serializers.ListField(
        child=ChoiceField(choices=ControllerCapabilitiesChoices, required=False),
        allow_empty=True,
        allow_null=True,
        required=False,
    )

    class Meta:
        model = ControllerManagedDeviceGroup
        fields = "__all__"


#
# Modules
#


class ModuleBaySerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = ModuleBay
        fields = "__all__"
        validators = []
        extra_kwargs = {
            "installed_module": {"read_only": True},
        }

    def get_field_names(self, declared_fields, info):
        """
        As installed_module is the reverse side of a OneToOneField, DRF can handle it but it isn't auto-included.
        """
        fields = list(super().get_field_names(declared_fields, info))
        self.extend_field_names(fields, "installed_module")
        return fields

    def validate(self, attrs):
        """Validate device and module field constraints for module bay."""
        if attrs.get("parent_device") and attrs.get("parent_module"):
            if attrs["parent_device"] != attrs["parent_module"].device:
                raise serializers.ValidationError("parent_module is installed in a different parent_device")
        if attrs.get("parent_device"):
            validator = UniqueTogetherValidator(
                queryset=self.Meta.model.objects.filter(parent_module__isnull=True), fields=("parent_device", "name")
            )
            validator(attrs, self)
        if attrs.get("parent_module"):
            validator = UniqueTogetherValidator(
                queryset=self.Meta.model.objects.all(), fields=("parent_module", "name")
            )
            validator(attrs, self)
        return super().validate(attrs)


class ModuleBayTemplateSerializer(NautobotModelSerializer):
    class Meta:
        model = ModuleBayTemplate
        fields = "__all__"
        validators = []

    def validate(self, attrs):
        """Validate device_type and module_type field constraints for module bay template."""
        if attrs.get("device_type") and attrs.get("module_type"):
            raise serializers.ValidationError("Only one of device_type or module_type must be set")
        if attrs.get("device_type"):
            validator = UniqueTogetherValidator(queryset=self.Meta.model.objects.all(), fields=("device_type", "name"))
            validator(attrs, self)
        if attrs.get("module_type"):
            validator = UniqueTogetherValidator(queryset=self.Meta.model.objects.all(), fields=("module_type", "name"))
            validator(attrs, self)
        return super().validate(attrs)


class ModuleSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = Module
        fields = "__all__"

        validators = []

    def validate(self, attrs):
        """Validate asset_Tag, serial, parent_module_bay and location field constraints for module."""
        if attrs.get("parent_module_bay") and attrs.get("location"):
            raise serializers.ValidationError("Only one of parent_module_bay or location must be set")
        if attrs.get("serial"):
            validator = UniqueTogetherValidator(queryset=Module.objects.all(), fields=("module_type", "serial"))
            validator(attrs, self)
        if attrs.get("asset_tag"):
            validator = UniqueValidator(queryset=Module.objects.all())
            validator(attrs["asset_tag"], self.fields["asset_tag"])
        return super().validate(attrs)


class ModuleTypeSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    weight_unit = ChoiceField(choices=WeightUnitChoices, allow_blank=True, required=False)
    front_image = serializers.ImageField(allow_null=True, required=False)
    rear_image = serializers.ImageField(allow_null=True, required=False)

    class Meta:
        model = ModuleType
        fields = "__all__"


class VirtualDeviceContextSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = VirtualDeviceContext
        fields = "__all__"

    def validate(self, attrs):
        """Validate device cannot be changed for VirtualDeviceContext."""
        if attrs.get("device") and self.instance and self.instance.device != attrs.get("device"):
            raise serializers.ValidationError("Changing the device of a VirtualDeviceContext is not allowed.")
        return super().validate(attrs)


class InterfaceVDCAssignmentSerializer(ValidatedModelSerializer):
    class Meta:
        model = InterfaceVDCAssignment
        fields = "__all__"


class ModuleFamilySerializer(NautobotModelSerializer):
    """API serializer for ModuleFamily objects."""

    url = serializers.HyperlinkedIdentityField(view_name="dcim-api:modulefamily-detail")
    module_type_count = serializers.IntegerField(read_only=True)
    module_bay_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = ModuleFamily
        fields = "__all__"


class DeviceClusterAssignmentSerializer(ValidatedModelSerializer):
    """Serializer for DeviceClusterAssignment model."""

    class Meta:
        model = DeviceClusterAssignment
        fields = "__all__"
