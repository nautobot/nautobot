from decimal import Decimal
from unittest.mock import MagicMock, patch, PropertyMock
import warnings

from constance.test import override_config
from django.contrib.contenttypes.models import ContentType
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.test import TestCase
from django.test.utils import override_settings
import yaml

from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider, ProviderNetwork
from nautobot.core import settings
from nautobot.core.testing.models import ModelTestCases
from nautobot.dcim.choices import (
    CableLengthUnitChoices,
    CableStatusChoices,
    CableTypeChoices,
    ConsolePortTypeChoices,
    DeviceFaceChoices,
    DeviceUniquenessChoices,
    InterfaceDuplexChoices,
    InterfaceModeChoices,
    InterfaceSpeedChoices,
    InterfaceTypeChoices,
    PortTypeChoices,
    PowerFeedBreakerPoleChoices,
    PowerFeedPhaseChoices,
    PowerFeedSupplyChoices,
    PowerFeedTypeChoices,
    PowerOutletFeedLegChoices,
    PowerOutletTypeChoices,
    PowerPortTypeChoices,
    RackDimensionUnitChoices,
    SubdeviceRoleChoices,
    WeightUnitChoices,
)
from nautobot.dcim.constants import NONCONNECTABLE_IFACE_TYPES
from nautobot.dcim.models import (
    Cable,
    CableLane,
    CablePath,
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
    DeviceRedundancyGroup,
    DeviceType,
    DeviceTypeToSoftwareImageFile,
    FrontPort,
    FrontPortTemplate,
    Interface,
    InterfaceRedundancyGroup,
    InterfaceTemplate,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
    Module,
    ModuleBay,
    ModuleBayTemplate,
    ModuleFamily,
    ModuleType,
    Platform,
    PowerFeed,
    PowerOutlet,
    PowerOutletTemplate,
    PowerPanel,
    PowerPort,
    PowerPortTemplate,
    Rack,
    RackGroup,
    RearPort,
    RearPortTemplate,
    SoftwareImageFile,
    SoftwareVersion,
    VirtualDeviceContext,
)
from nautobot.dcim.models.device_component_templates import ModularComponentTemplateModel
from nautobot.dcim.utils import generate_cable_breakout_mapping
from nautobot.extras import context_managers
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Role, SecretsGroup, Status
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix, VLAN, VLANGroup
from nautobot.tenancy.models import Tenant
from nautobot.users.models import User
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine


class ModularDeviceComponentTestCaseMixin:
    """Generic test for modular device components. Also used for testing modular component templates."""

    # fields required to create instances of the model, with the exception of name, device_field and module_field
    modular_component_create_data = {}
    model: type[Model]
    device_field = "device"  # field name for the parent device
    module_field = "module"  # field name for the parent module

    @classmethod
    def setUpTestData(cls):
        cls.device = Device.objects.first()
        cls.module = Module.objects.first()

    def test_parent_validation_device_and_module(self):
        """Validate whether the current object's device reference is the same as the nested device reference in module/module_bay. Does not apply to TemplateTestCases"""
        if issubclass(self.model, ModularComponentTemplateModel):
            self.skipTest("Only applies to modular components - not modular templates.")

        module = (
            Module.objects.filter(parent_module_bay__parent_device__isnull=False)
            .exclude(parent_module_bay__parent_device=self.device)
            .first()
        )

        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **{self.device_field: self.device, self.module_field: module},
            **self.modular_component_create_data,
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_parent_validation_no_device_or_module(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **self.modular_component_create_data,
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_parent_validation_succeeds(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        with self.subTest(f"{self.model._meta.model_name} with a parent device"):
            instance = self.model(
                name=f"test {self.model._meta.model_name} 1",
                **{self.device_field: self.device},
                **self.modular_component_create_data,
            )

            instance.full_clean()
            instance.save()

        with self.subTest(f"{self.model._meta.model_name} with a parent module"):
            instance = self.model(
                name=f"test {self.model._meta.model_name} 1",
                **{self.module_field: self.module},
                **self.modular_component_create_data,
            )

            instance.full_clean()
            instance.save()

    def test_uniqueness_device(self):
        """Assert that the combination of device and name is unique."""
        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **{self.device_field: self.device},
            **self.modular_component_create_data,
        )

        instance.full_clean()
        instance.save()

        # same device, different name works
        instance = self.model(
            name=f"test {self.model._meta.model_name} 2",
            **{self.device_field: self.device},
            **self.modular_component_create_data,
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **{self.device_field: self.device},
            **self.modular_component_create_data,
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_uniqueness_module(self):
        """Assert that the combination of module and name is unique."""
        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **{self.module_field: self.module},
            **self.modular_component_create_data,
        )

        instance.full_clean()
        instance.save()

        # same module, different name works
        instance = self.model(
            name=f"test {self.model._meta.model_name} 2",
            **{self.module_field: self.module},
            **self.modular_component_create_data,
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            **{self.module_field: self.module},
            **self.modular_component_create_data,
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

        with self.assertRaises(IntegrityError):
            instance.save()


class ConsolePortTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ConsolePort
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}


class ConsoleServerPortTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ConsoleServerPort
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}


class PowerPortTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = PowerPort
    modular_component_create_data = {"type": PowerPortTypeChoices.TYPE_NEMA_1030P}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cls.feed_status = Status.objects.get_for_model(PowerFeed).first()
        cls.power_panel = PowerPanel.objects.create(location=cls.device.location, name="PowerDraw Panel")

    # `PowerPort.get_power_draw()` — four branches: manual draw cabled-to-feed / manual draw
    # uncabled / aggregated draw with single-phase peer / aggregated draw with three-phase peer.

    def _make_powerfeed(self, name, phase=PowerFeedPhaseChoices.PHASE_SINGLE, voltage=120, amperage=20):
        """Build a PowerFeed with explicit voltage/amperage so `available_power` is deterministic."""
        return PowerFeed.objects.create(
            name=name,
            power_panel=self.power_panel,
            status=self.feed_status,
            voltage=voltage,
            amperage=amperage,
            max_utilization=100,
            phase=phase,
        )

    def _build_outlets_with_remote_ports(self, power_port, draws, feed_leg=""):
        """Create a set of PowerOutlet/PowerPort pairs with the provided `draws` depending on the given `power_port`."""
        for index, (allocated_w, maximum_w) in enumerate(draws):
            outlet = PowerOutlet.objects.create(
                device=power_port.device,
                name=f"{power_port.name}-out{feed_leg or '_'}-{index}",
                power_port=power_port,
                feed_leg=feed_leg,
            )
            # Each remote PowerPort lives on its own device so names stay unique.
            remote_device = Device.objects.create(
                name=f"remote-{power_port.name}-{feed_leg or '_'}-{index}",
                device_type=power_port.device.device_type,
                role=power_port.device.role,
                location=power_port.device.location,
                status=power_port.device.status,
            )
            remote_port = PowerPort.objects.create(
                device=remote_device,
                name="psu",
                allocated_draw=allocated_w,
                maximum_draw=maximum_w,
            )
            Cable.objects.create(termination_a=outlet, termination_b=remote_port, status=self.cable_status)
        return len(draws)

    def test_get_power_draw_manual_connected_to_powerfeed(self):
        """With `allocated_draw`/`maximum_draw` set and a peer, the denominator is the feed's `available_power`."""
        port = PowerPort.objects.create(
            device=self.device, name="gpd-manual-cabled", allocated_draw=190, maximum_draw=380
        )
        feed = self._make_powerfeed("gpd-feed-manual")
        Cable.objects.create(termination_a=port, termination_b=feed, status=self.cable_status)
        port.refresh_from_db()

        result = port.get_power_draw()
        # recall that power_factor defaults to 0.95
        # allocated_va = int(190 / 0.95) = 200; maximum_va = int(380 / 0.95) = 400.
        self.assertEqual(result["allocated"], 200)
        self.assertEqual(result["maximum"], 400)
        self.assertEqual(result["outlet_count"], 0)
        self.assertEqual(result["legs"], [])
        self.assertEqual(result["utilization_data"].numerator, 200)
        self.assertEqual(result["utilization_data"].denominator, feed.available_power)
        self.assertGreater(result["utilization_data"].denominator, 0)

    def test_get_power_draw_manual_uncabled(self):
        """No peer (uncabled or peer without `available_power`) → denominator = 0."""
        port = PowerPort.objects.create(
            device=self.device, name="gpd-manual-uncabled", allocated_draw=100, maximum_draw=200
        )
        result = port.get_power_draw()
        self.assertEqual(result["utilization_data"].denominator, 0)
        self.assertEqual(result["legs"], [])
        self.assertEqual(result["outlet_count"], 0)

    def test_get_power_draw_aggregated_no_outlets(self):
        """Aggregated mode with no child PowerOutlets → all-zero result, no legs."""
        port = PowerPort.objects.create(device=self.device, name="gpd-agg-empty")
        result = port.get_power_draw()
        self.assertEqual(result["allocated"], 0)
        self.assertEqual(result["maximum"], 0)
        self.assertEqual(result["outlet_count"], 0)
        self.assertEqual(result["legs"], [])

    def test_get_power_draw_aggregated_single_phase_peer(self):
        """Aggregated mode with outlets cabled to remote PowerPorts; peer is single-phase."""
        port = PowerPort.objects.create(device=self.device, name="gpd-agg-single")
        feed = self._make_powerfeed("gpd-feed-single", phase=PowerFeedPhaseChoices.PHASE_SINGLE)
        Cable.objects.create(termination_a=port, termination_b=feed, status=self.cable_status)
        outlet_count = self._build_outlets_with_remote_ports(port, [(95, 190), (190, 285)])

        result = port.get_power_draw()
        # Allocated total 95+190=285 W → 300 VA; max total 190+285=475 → 500 VA.
        self.assertEqual(result["allocated"], 300)
        self.assertEqual(result["maximum"], 500)
        self.assertEqual(result["outlet_count"], outlet_count)
        self.assertEqual(result["legs"], [])

    def test_get_power_draw_aggregated_three_phase_peer(self):
        """Aggregated mode with outlets cabled to remote PowerPorts; peer is THREE-PHASE, so `legs` are calculated."""
        port = PowerPort.objects.create(device=self.device, name="gpd-agg-3ph")
        feed = self._make_powerfeed("gpd-feed-3ph", phase=PowerFeedPhaseChoices.PHASE_3PHASE)
        Cable.objects.create(termination_a=port, termination_b=feed, status=self.cable_status)
        # Leg A: one outlet 95W/190W; Leg B: two outlets (95W/95W and 190W/285W); Leg C: empty.
        self._build_outlets_with_remote_ports(port, [(95, 190)], feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A)
        self._build_outlets_with_remote_ports(
            port,
            [(95, 95), (190, 285)],
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_B,
        )

        result = port.get_power_draw()
        self.assertEqual(result["outlet_count"], 3)
        self.assertEqual(len(result["legs"]), 3)  # all 3 legs always rendered, even when empty.

        legs_by_name = {leg["name"]: leg for leg in result["legs"]}
        # Leg A: 95W → 100 VA allocated, 190W → 200 VA max, 1 outlet.
        self.assertEqual(legs_by_name["A"]["allocated"], 100)
        self.assertEqual(legs_by_name["A"]["maximum"], 200)
        self.assertEqual(legs_by_name["A"]["outlet_count"], 1)
        # Leg B: 95+190=285 W → 300 VA allocated, 95+285=380 W → 400 VA max, 2 outlets.
        self.assertEqual(legs_by_name["B"]["allocated"], 300)
        self.assertEqual(legs_by_name["B"]["maximum"], 400)
        self.assertEqual(legs_by_name["B"]["outlet_count"], 2)
        # Leg C: empty.
        self.assertEqual(legs_by_name["C"]["allocated"], 0)
        self.assertEqual(legs_by_name["C"]["maximum"], 0)
        self.assertEqual(legs_by_name["C"]["outlet_count"], 0)
        # Overall totals across legs: 95+95+190=380 W → 400 VA, 190+95+285=570 W → 600 VA.
        self.assertEqual(result["allocated"], 400)
        self.assertEqual(result["maximum"], 600)


class PowerOutletTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = PowerOutlet
    modular_component_create_data = {"type": PowerOutletTypeChoices.TYPE_IEC_C13}


class RearPortTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = RearPort
    modular_component_create_data = {"type": PortTypeChoices.TYPE_8P8C}


class FrontPortTestCase(ModelTestCases.BaseModelTestCase):
    model = FrontPort

    @classmethod
    def setUpTestData(cls):
        cls.module = Module.objects.filter(rear_ports__isnull=False, parent_module_bay__isnull=True).first()
        cls.module_rear_port = cls.module.rear_ports.first()
        module_used_positions = set(cls.module_rear_port.front_ports.values_list("rear_port_position", flat=True))
        cls.module_available_positions = set(range(1, cls.module_rear_port.positions + 1)).difference(
            module_used_positions
        )

        cls.device = Device.objects.filter(rear_ports__isnull=False).first()
        cls.device_rear_port = cls.device.rear_ports.first()
        device_used_positions = set(cls.device_rear_port.front_ports.values_list("rear_port_position", flat=True))
        cls.device_available_positions = set(range(1, cls.device_rear_port.positions + 1)).difference(
            device_used_positions
        )

    def test_parent_validation_no_device_or_module(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.module_rear_port,
            rear_port_position=self.module_available_positions.copy().pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_parent_validation_succeeds(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        with self.subTest(f"{self.model._meta.model_name} with a parent device"):
            instance = self.model(
                device=self.device,
                name=f"test {self.model._meta.model_name} 1",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=self.device_rear_port,
                rear_port_position=self.device_available_positions.copy().pop(),
            )

            instance.full_clean()
            instance.save()

        with self.subTest(f"{self.model._meta.model_name} with a parent module"):
            instance = self.model(
                module=self.module,
                name=f"test {self.model._meta.model_name} 1",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=self.module_rear_port,
                rear_port_position=self.module_available_positions.copy().pop(),
            )

            instance.full_clean()
            instance.save()

    def test_uniqueness_device(self):
        """Assert that the combination of device and name is unique."""
        device_available_positions = self.device_available_positions.copy()
        instance = self.model(
            device=self.device,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        # same device, different name works
        instance = self.model(
            device=self.device,
            name=f"test {self.model._meta.model_name} 2",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            device=self.device,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_uniqueness_module(self):
        """Assert that the combination of module and name is unique."""
        module_available_positions = self.module_available_positions.copy()
        instance = self.model(
            module=self.module,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        # same module, different name works
        instance = self.model(
            module=self.module,
            name=f"test {self.model._meta.model_name} 2",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            module=self.module,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

        with self.assertRaises(IntegrityError):
            instance.save()


class ModularDeviceComponentTemplateTestCaseMixin(ModularDeviceComponentTestCaseMixin):
    """Generic test for modular device component templates."""

    device_field = "device_type"  # field name for the parent device_type
    module_field = "module_type"  # field name for the parent module_type

    @classmethod
    def setUpTestData(cls):
        cls.device = DeviceType.objects.first()
        cls.module = ModuleType.objects.first()


class ConsolePortTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ConsolePortTemplate
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}


class ConsoleServerPortTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ConsoleServerPortTemplate
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}


class PowerPortTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = PowerPortTemplate
    modular_component_create_data = {"type": PowerPortTypeChoices.TYPE_NEMA_1030P}


class PowerOutletTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = PowerOutletTemplate
    modular_component_create_data = {"type": PowerOutletTypeChoices.TYPE_IEC_C13}


class RearPortTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = RearPortTemplate
    modular_component_create_data = {"type": PortTypeChoices.TYPE_8P8C}


class FrontPortTemplateTestCase(ModelTestCases.BaseModelTestCase):
    model = FrontPortTemplate

    def test_missing_rear_port_template(self):
        for parent_field in ("device_type", "module_type"):
            for clean_method in ("clean", "full_clean"):
                with self.subTest(parent_field=parent_field, clean_method=clean_method):
                    instance = self.model(
                        **{parent_field: getattr(self, parent_field)}, name="F1", type=PortTypeChoices.TYPE_LC_UPC
                    )
                    with self.assertRaises(ValidationError) as error:
                        getattr(instance, clean_method)()
                    self.assertIn("A rear port must be specified.", error.exception.message_dict["rear_port_template"])

    def test_rear_port_template_parent_mismatch(self):
        for parent_field in ("device_type", "module_type"):
            with self.subTest(parent_field=parent_field):
                parent = getattr(self, parent_field)
                other_parent = type(parent).objects.exclude(pk=parent.pk).first()
                rear_port = RearPortTemplate(
                    **{parent_field: other_parent}, name="R1", type=PortTypeChoices.TYPE_MPO, positions=12
                )
                instance = self.model(
                    **{parent_field: parent}, name="F1", type=PortTypeChoices.TYPE_LC_UPC, rear_port_template=rear_port
                )
                with self.assertRaisesRegex(
                    ValidationError, f"must belong to the same {parent_field.replace('_', ' ')}"
                ):
                    instance.clean()

    def test_unsaved_rear_port_template(self):
        rear_port = RearPortTemplate(
            device_type=self.device_type, name="R1", type=PortTypeChoices.TYPE_MPO, positions=12
        )
        instance = self.model(
            device_type=self.device_type, name="F1", type=PortTypeChoices.TYPE_LC_UPC, rear_port_template=rear_port
        )
        instance.clean()
        instance.rear_port_position = 13
        with self.assertRaisesRegex(ValidationError, "has only 12 positions"):
            instance.clean()

    def test_null_rear_port_position(self):
        instance = self.model(
            device_type=self.device_type,
            name="F1",
            type=PortTypeChoices.TYPE_LC_UPC,
            rear_port_template=self.device_rear_port,
            rear_port_position=None,
        )
        with self.assertRaises(ValidationError) as error:
            instance.full_clean()
        self.assertIn("rear_port_position", error.exception.message_dict)

    @classmethod
    def setUpTestData(cls):
        cls.module_type = ModuleType.objects.filter(rear_port_templates__isnull=False).first()
        cls.module_rear_port = cls.module_type.rear_port_templates.first()
        module_used_positions = set(
            cls.module_rear_port.front_port_templates.values_list("rear_port_position", flat=True)
        )
        cls.module_available_positions = set(range(1, cls.module_rear_port.positions + 1)).difference(
            module_used_positions
        )

        cls.device_type = DeviceType.objects.filter(rear_port_templates__isnull=False).first()
        cls.device_rear_port = cls.device_type.rear_port_templates.first()
        device_used_positions = set(
            cls.device_rear_port.front_port_templates.values_list("rear_port_position", flat=True)
        )
        cls.device_available_positions = set(range(1, cls.device_rear_port.positions + 1)).difference(
            device_used_positions
        )

    def test_parent_validation_no_device_or_module(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        instance = self.model(
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.module_rear_port,
            rear_port_position=self.module_available_positions.copy().pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_parent_validation_succeeds(self):
        """Assert that a modular component must have a parent device or parent module but not both."""
        with self.subTest(f"{self.model._meta.model_name} with a parent device"):
            instance = self.model(
                device_type=self.device_type,
                name=f"test {self.model._meta.model_name} 1",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port_template=self.device_rear_port,
                rear_port_position=self.device_available_positions.copy().pop(),
            )

            instance.full_clean()
            instance.save()

        with self.subTest(f"{self.model._meta.model_name} with a parent module"):
            instance = self.model(
                module_type=self.module_type,
                name=f"test {self.model._meta.model_name} 1",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port_template=self.module_rear_port,
                rear_port_position=self.module_available_positions.copy().pop(),
            )

            instance.full_clean()
            instance.save()

    def test_uniqueness_device(self):
        """Assert that the combination of device and name is unique."""
        device_available_positions = self.device_available_positions.copy()
        instance = self.model(
            device_type=self.device_type,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        # same device, different name works
        instance = self.model(
            device_type=self.device_type,
            name=f"test {self.model._meta.model_name} 2",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            device_type=self.device_type,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.device_rear_port,
            rear_port_position=device_available_positions.pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

    def test_uniqueness_module(self):
        """Assert that the combination of module and name is unique."""
        module_available_positions = self.module_available_positions.copy()
        instance = self.model(
            module_type=self.module_type,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        # same module, different name works
        instance = self.model(
            module_type=self.module_type,
            name=f"test {self.model._meta.model_name} 2",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        instance.full_clean()
        instance.save()

        instance = self.model(
            module_type=self.module_type,
            name=f"test {self.model._meta.model_name} 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=self.module_rear_port,
            rear_port_position=module_available_positions.pop(),
        )

        with self.assertRaises(ValidationError):
            instance.full_clean()

        with self.assertRaises(IntegrityError):
            instance.save()


class CableLengthTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        cls.manufacturer = Manufacturer.objects.first()
        cls.devicetype = DeviceType.objects.create(
            manufacturer=cls.manufacturer,
            model="Test Device Type 1",
        )
        cls.devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        cls.device1 = Device.objects.create(
            device_type=cls.devicetype,
            role=cls.devicerole,
            name="TestDevice1",
            location=cls.location,
            status=devicestatus,
        )
        cls.device2 = Device.objects.create(
            device_type=cls.devicetype,
            role=cls.devicerole,
            name="TestDevice2",
            location=cls.location,
            status=devicestatus,
        )
        cls.status = Status.objects.get_for_model(Cable).get(name="Connected")

    def test_cable_validated_save(self):
        interfacestatus = Status.objects.get_for_model(Interface).first()
        interface1 = Interface.objects.create(device=self.device1, name="eth0", status=interfacestatus)
        interface2 = Interface.objects.create(device=self.device2, name="eth0", status=interfacestatus)
        cable = Cable(
            termination_a=interface1,
            termination_b=interface2,
            length_unit="ft",
            length=1,
            status=self.status,
        )
        cable.validated_save()
        cable.validated_save()

    def test_cable_full_clean(self):
        interfacestatus = Status.objects.get_for_model(Interface).first()
        interface3 = Interface.objects.create(device=self.device1, name="eth1", status=interfacestatus)
        interface4 = Interface.objects.create(device=self.device2, name="eth1", status=interfacestatus)
        cable = Cable(
            termination_a=interface3,
            termination_b=interface4,
            length_unit="in",
            length=1,
            status=self.status,
        )
        cable.length = 2
        cable.save()
        cable.full_clean()

    def test_cable_length_unit_miles(self):
        """Miles is an offered CableLengthUnitChoices value, so saving a cable in miles must work."""
        interfacestatus = Status.objects.get_for_model(Interface).first()
        interface5 = Interface.objects.create(device=self.device1, name="eth2", status=interfacestatus)
        interface6 = Interface.objects.create(device=self.device2, name="eth2", status=interfacestatus)
        cable = Cable(
            termination_a=interface5,
            termination_b=interface6,
            length_unit=CableLengthUnitChoices.UNIT_MILE,
            length=2,
            status=self.status,
        )
        cable.validated_save()
        cable.refresh_from_db()
        self.assertEqual(cable._abs_length, Decimal("3218.6880"))


class InterfaceTemplateCustomFieldTestCase(TestCase):
    def test_instantiate_model(self):
        """
        Check that all _custom_field_data is present and all customfields are filled with the correct default values.
        """
        statuses = Status.objects.get_for_model(Device)
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_role = Role.objects.get_for_model(Device).first()
        custom_fields = [
            CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_TEXT, label="Field 1", default="value_1"),
            CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_TEXT, label="Field 2", default="value_2"),
            CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_TEXT, label="Field 3", default="value_3"),
        ]
        for custom_field in custom_fields:
            custom_field.content_types.set([ContentType.objects.get_for_model(Interface)])
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="FrameForwarder 2048")
        interface_template_1 = InterfaceTemplate.objects.create(
            device_type=device_type,
            name="Test_Template_1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            port_type=PortTypeChoices.TYPE_8P8C,
            mgmt_only=True,
        )
        interface_template_2 = InterfaceTemplate.objects.create(
            device_type=device_type,
            name="Test_Template_2",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )
        interface_templates = [interface_template_1, interface_template_2]
        device_type.interface_templates.set(interface_templates)
        # instantiate_model() is run when device is created
        device = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=statuses[0],
            name="Test Device",
            location=location,
        )
        interfaces = device.interfaces.all()
        self.assertEqual(Interface.objects.get(pk=interfaces[0].pk).cf["field_1"], "value_1")
        self.assertEqual(Interface.objects.get(pk=interfaces[0].pk).cf["field_2"], "value_2")
        self.assertEqual(Interface.objects.get(pk=interfaces[0].pk).cf["field_3"], "value_3")
        self.assertEqual(Interface.objects.get(pk=interfaces[1].pk).cf["field_1"], "value_1")
        self.assertEqual(Interface.objects.get(pk=interfaces[1].pk).cf["field_2"], "value_2")
        self.assertEqual(Interface.objects.get(pk=interfaces[1].pk).cf["field_3"], "value_3")


class InterfaceTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, TestCase):
    modular_component_create_data = {"type": InterfaceTypeChoices.TYPE_1GE_FIXED}
    model = InterfaceTemplate

    def test_interface_template_sets_interface_status(self):
        """
        When a device is created with a device type associated with the template,
        assert interface templates sets the interface status.
        """
        statuses = Status.objects.get_for_model(Device)
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_role = Role.objects.get_for_model(Device).first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="FrameForwarder 2048")
        InterfaceTemplate.objects.create(
            device_type=device_type,
            name="Test_Template_1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )
        device_1 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=statuses[0],
            name="Test Device 1",
            location=location,
        )

        status = Status.objects.get_for_model(Interface).get(name="Active")
        self.assertEqual(device_1.interfaces.get(name="Test_Template_1").status, status)

        # Assert that a different status is picked if active status is not found for interface
        interface_ct = ContentType.objects.get_for_model(Interface)
        status.content_types.remove(interface_ct)

        device_2 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=statuses[0],
            name="Test Device 2",
            location=location,
        )
        first_status = Status.objects.get_for_model(Interface).first()
        self.assertIsNotNone(device_2.interfaces.get(name="Test_Template_1").status, first_status)

    def test_speed_disallowed_for_lag_virtual_wireless(self):
        """speed must be None for LAG, virtual, and wireless templates."""
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="SpeedGuard 1000")

        for if_type in (
            InterfaceTypeChoices.TYPE_LAG,
            InterfaceTypeChoices.TYPE_VIRTUAL,
            InterfaceTypeChoices.TYPE_80211N,
        ):
            with self.subTest(if_type=if_type):
                with self.assertRaises(ValidationError) as cm:
                    InterfaceTemplate(
                        device_type=device_type,
                        name=f"bad-{if_type}",
                        type=if_type,
                        speed=InterfaceSpeedChoices.SPEED_1G,
                    ).full_clean()
                self.assertIn("Speed is not applicable to this interface type.", str(cm.exception))

    def test_duplex_disallowed_for_lag_virtual_wireless(self):
        """duplex must be blank for LAG, virtual, and wireless templates."""
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="DuplexGuard 1000")

        for itype in (
            InterfaceTypeChoices.TYPE_LAG,
            InterfaceTypeChoices.TYPE_VIRTUAL,
            InterfaceTypeChoices.TYPE_80211N,
        ):
            with self.assertRaises(ValidationError):
                InterfaceTemplate(
                    device_type=device_type,
                    name=f"bad-{itype}",
                    type=itype,
                    duplex=InterfaceDuplexChoices.DUPLEX_FULL,
                ).full_clean()

    def test_duplex_disallowed_for_non_base_t(self):
        """duplex must be blank for non-BASE-T physical types (e.g., SFP)."""
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="SfpGuard 1000")

        with self.assertRaises(ValidationError) as cm:
            InterfaceTemplate(
                device_type=device_type,
                name="sfp0",
                type=InterfaceTypeChoices.TYPE_1GE_SFP,
                duplex=InterfaceDuplexChoices.DUPLEX_FULL,
            ).full_clean()
        self.assertIn("Duplex is only applicable to copper twisted-pair interfaces.", str(cm.exception))

    def test_duplex_and_speed_allowed_for_base_t(self):
        """BASE-T physical types accept duplex and speed values."""
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="CopperOK 1000")

        tmpl = InterfaceTemplate(
            device_type=device_type,
            name="eth0",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            speed=InterfaceSpeedChoices.SPEED_1G,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
        )
        tmpl.full_clean()  # should not raise

    def test_instantiation_propagates_speed_and_duplex(self):
        """Interface created from template inherits speed and duplex."""
        statuses = Status.objects.get_for_model(Device)
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_role = Role.objects.get_for_model(Device).first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Propagate 2000")

        InterfaceTemplate.objects.create(
            device_type=device_type,
            name="EthX",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=False,
            speed=InterfaceSpeedChoices.SPEED_1G,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
        )

        device = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=statuses[0],
            name="Device-Prop",
            location=location,
        )

        iface = device.interfaces.get(name="EthX")
        self.assertEqual(iface.speed, InterfaceSpeedChoices.SPEED_1G)
        self.assertEqual(iface.duplex, InterfaceDuplexChoices.DUPLEX_FULL)

    def test_error_raised_when_adding_port_type_to_virtual_or_wireless_interface_template(self):
        """Test that virtual and wireless interfaces cannot have a port type"""
        device_type = DeviceType.objects.first()
        interface_template = InterfaceTemplate.objects.create(
            name="Test_Template_1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device_type=device_type,
        )

        interface_template.port_type = PortTypeChoices.TYPE_8P8C
        with self.assertRaises(ValidationError) as err:
            interface_template.validated_save()
        self.assertEqual(
            err.exception.message_dict["port_type"][0], "Virtual and wireless interfaces cannot have a port type."
        )


class InterfaceRedundancyGroupTestCase(ModelTestCases.BaseModelTestCase):
    model = InterfaceRedundancyGroup

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(InterfaceRedundancyGroup)
        cls.ips = IPAddress.objects.all()
        cls.secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
            SecretsGroup.objects.create(name="Secrets Group 3"),
        )

        cls.interface_redundancy_groups = (
            InterfaceRedundancyGroup(
                name="Interface Redundancy Group 1",
                protocol="hsrp",
                status=statuses[0],
                virtual_ip=None,
                secrets_group=cls.secrets_groups[0],
                protocol_group_id="1",
            ),
            InterfaceRedundancyGroup(
                name="Interface Redundancy Group 2",
                protocol="carp",
                status=statuses[1],
                virtual_ip=cls.ips[1],
                secrets_group=cls.secrets_groups[1],
                protocol_group_id="2",
            ),
            InterfaceRedundancyGroup(
                name="Interface Redundancy Group 3",
                protocol="vrrp",
                status=statuses[2],
                virtual_ip=cls.ips[2],
                secrets_group=None,
                protocol_group_id="3",
            ),
            InterfaceRedundancyGroup(
                name="Interface Redundancy Group 4",
                protocol="glbp",
                status=statuses[3],
                virtual_ip=cls.ips[3],
                secrets_group=cls.secrets_groups[2],
            ),
        )

        for group in cls.interface_redundancy_groups:
            group.validated_save()

        cls.device_type = DeviceType.objects.first()
        cls.device_role = Role.objects.get_for_model(Device).first()
        cls.device_status = Status.objects.get_for_model(Device).first()
        cls.location = Location.objects.filter(location_type__name="Campus").first()
        cls.device = Device.objects.create(
            device_type=cls.device_type,
            role=cls.device_role,
            name="Device 1",
            location=cls.location,
            status=cls.device_status,
        )
        non_default_status = Status.objects.get_for_model(Interface).exclude(name="Active").first()
        cls.interfaces = (
            Interface.objects.create(
                device=cls.device,
                name="Test Interface 1",
                type="1000base-t",
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.device,
                name="Test Interface 2",
                type="1000base-t",
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.device,
                name="Test Interface 3",
                type=InterfaceTypeChoices.TYPE_BRIDGE,
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.device,
                name="Test Interface 4",
                type=InterfaceTypeChoices.TYPE_1GE_GBIC,
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.device,
                name="Test Interface 5",
                type=InterfaceTypeChoices.TYPE_LAG,
                status=non_default_status,
            ),
        )

    def test_add_interface(self):
        interfaces = Interface.objects.all()
        interface_redundancy_group = self.interface_redundancy_groups[0]
        previous_count = interface_redundancy_group.interfaces.count()
        for i in range(3):
            interface_redundancy_group.add_interface(interfaces[i], i * 100)
        after_count = interface_redundancy_group.interfaces.count()
        self.assertEqual(previous_count + 3, after_count)

    def test_remove_interface(self):
        interfaces = Interface.objects.all()
        interface_redundancy_group = self.interface_redundancy_groups[0]
        for i in range(3):
            interface_redundancy_group.add_interface(interfaces[i], i * 100)
        previous_count = interface_redundancy_group.interfaces.count()
        self.assertEqual(previous_count, 3)
        for i in range(2):
            interface_redundancy_group.remove_interface(interfaces[i])
        after_count = interface_redundancy_group.interfaces.count()
        self.assertEqual(after_count, 1)


class RackGroupTestCase(ModelTestCases.BaseModelTestCase):
    model = RackGroup

    @classmethod
    def setUpTestData(cls):
        """
        Location A
          - RackGroup A1
            - RackGroup A2
              - Rack 2
            - Rack 1
            - PowerPanel 1
        """
        cls.location_type_a = LocationType.objects.get(name="Campus")
        cls.location_a = Location.objects.filter(location_type=cls.location_type_a).first()
        cls.location_status = Status.objects.get_for_model(Location).first()
        cls.rackgroup_a1 = RackGroup(location=cls.location_a, name="RackGroup A1")
        cls.rackgroup_a1.save()
        cls.rackgroup_a2 = RackGroup(location=cls.location_a, parent=cls.rackgroup_a1, name="RackGroup A2")
        cls.rackgroup_a2.save()

        rack_status = Status.objects.get_for_model(Rack).first()
        cls.rack1 = Rack.objects.create(
            location=cls.location_a, rack_group=cls.rackgroup_a1, name="Rack 1", status=rack_status
        )
        cls.rack2 = Rack.objects.create(
            location=cls.location_a, rack_group=cls.rackgroup_a2, name="Rack 2", status=rack_status
        )

        cls.powerpanel1 = PowerPanel.objects.create(
            location=cls.location_a, rack_group=cls.rackgroup_a1, name="Power Panel 1"
        )

    def test_rackgroup_location_validation(self):
        """Check that rack group locations are validated correctly."""
        # Group location, if specified, must permit RackGroups
        location_type_c = LocationType.objects.get(name="Elevator")
        location_c = Location.objects.create(
            name="Location C", location_type=location_type_c, status=self.location_status
        )
        child = RackGroup(parent=self.rackgroup_a1, location=location_c, name="Child Group")
        with self.assertRaises(ValidationError) as cm:
            child.validated_save()
        self.assertIn(f'Rack groups may not associate to locations of type "{location_type_c}"', str(cm.exception))

        # Child group location must descend from parent group location
        location_type_d = LocationType.objects.get(name="Room")
        location_type_d.content_types.add(ContentType.objects.get_for_model(RackGroup))
        location_d = Location.objects.create(
            name="Location D", location_type=location_type_d, parent=location_c, status=self.location_status
        )
        child = RackGroup(parent=self.rackgroup_a1, location=location_d, name="Child Group")
        with self.assertRaises(ValidationError) as cm:
            child.validated_save()
        self.assertIn(
            f'Location "Location D" is not descended from parent rack group "RackGroup A1" location "{self.location_a.name}"',
            str(cm.exception),
        )

    def test_change_rackgroup_location_children_permitted(self):
        """
        Check that all child RackGroups, Racks, and PowerPanels get updated when a RackGroup changes Locations.

        In this test, the new Location permits Racks and PowerPanels so the Location should match.
        """
        location_b = Location.objects.create(
            name="Location B", location_type=self.location_type_a, status=self.location_status
        )

        self.rackgroup_a1.location = location_b
        self.rackgroup_a1.save()

        self.assertEqual(RackGroup.objects.get(pk=self.rackgroup_a1.pk).location, location_b)
        self.assertEqual(RackGroup.objects.get(pk=self.rackgroup_a2.pk).location, location_b)
        self.assertEqual(Rack.objects.get(pk=self.rack1.pk).location, location_b)
        self.assertEqual(Rack.objects.get(pk=self.rack2.pk).location, location_b)
        self.assertEqual(PowerPanel.objects.get(pk=self.powerpanel1.pk).location, location_b)

    def test_change_rackgroup_location_children_not_permitted(self):
        """
        Check that all child RackGroups, Racks, and PowerPanels get updated when a RackGroup changes Locations.

        In this test, the new location does not permit Racks and PowerPanels so the Location should be nulled.
        """
        location_type_c = LocationType.objects.create(name="Location Type C", parent=self.location_type_a)
        location_type_c.content_types.add(ContentType.objects.get_for_model(RackGroup))
        location_c = Location.objects.create(
            name="Location C", location_type=location_type_c, parent=self.location_a, status=self.location_status
        )

        self.rackgroup_a1.location = location_c
        with self.assertRaises(ValidationError) as cm:
            self.rackgroup_a1.save()
        self.assertIn(f'Racks may not associate to locations of type "{location_type_c}"', str(cm.exception))
        self.assertEqual(RackGroup.objects.get(pk=self.rackgroup_a2.pk).location, self.location_a)
        self.assertEqual(Rack.objects.get(pk=self.rack1.pk).location, self.location_a)
        self.assertEqual(Rack.objects.get(pk=self.rack2.pk).location, self.location_a)
        self.assertEqual(PowerPanel.objects.get(pk=self.powerpanel1.pk).location, self.location_a)


class RackTestCase(ModelTestCases.BaseModelTestCase):
    model = Rack

    @classmethod
    def setUpTestData(cls):
        cls.status = Status.objects.get_for_model(Rack).first()
        cls.location_type_a = LocationType.objects.create(name="Location Type A")
        cls.location_type_a.content_types.add(
            ContentType.objects.get_for_model(RackGroup),
            ContentType.objects.get_for_model(Rack),
            ContentType.objects.get_for_model(Device),
        )

        cls.location_status = Status.objects.get_for_model(Location).first()
        cls.location1 = Location.objects.create(
            name="Location1", location_type=cls.location_type_a, status=cls.location_status
        )
        cls.location2 = Location.objects.create(
            name="Location2", location_type=cls.location_type_a, status=cls.location_status
        )
        cls.group1 = RackGroup.objects.create(name="TestGroup1", location=cls.location1)
        cls.group2 = RackGroup.objects.create(name="TestGroup2", location=cls.location2)
        cls.rack = Rack.objects.create(
            name="TestRack1",
            facility_id="A101",
            location=cls.location1,
            rack_group=cls.group1,
            status=cls.status,
            u_height=42,
        )
        cls.manufacturer = Manufacturer.objects.first()

        cls.device_type = {
            "ff2048": DeviceType.objects.create(
                manufacturer=cls.manufacturer,
                model="FrameForwarder 2048",
            ),
            "cc5000": DeviceType.objects.create(
                manufacturer=cls.manufacturer,
                model="CurrentCatapult 5000",
                u_height=0,
            ),
        }
        cls.roles = Role.objects.get_for_model(Rack)
        cls.device_roles = Role.objects.get_for_model(Device)
        cls.device_status = Status.objects.get_for_model(Device).first()

    def test_rack_device_outside_height(self):
        rack1 = Rack(
            name="TestRack2",
            facility_id="A102",
            location=self.location1,
            status=self.status,
            u_height=42,
        )
        rack1.save()

        device1 = Device(
            name="TestSwitch1",
            device_type=self.device_type["ff2048"],
            role=self.device_roles[0],
            status=self.device_status,
            location=self.location1,
            rack=rack1,
            position=43,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        device1.save()

        with self.assertRaises(ValidationError):
            rack1.clean()

    def test_mount_single_device(self):
        device1 = Device(
            name="TestSwitch1",
            device_type=self.device_type["ff2048"],
            role=self.device_roles[1],
            status=self.device_status,
            location=self.location1,
            rack=self.rack,
            position=10,
            face=DeviceFaceChoices.FACE_REAR,
        )
        device1.save()

        # Validate rack height
        self.assertEqual(list(self.rack.units), list(reversed(range(1, 43))))

        # Validate inventory (front face)
        rack1_inventory_front = self.rack.get_rack_units(face=DeviceFaceChoices.FACE_FRONT)
        self.assertEqual(rack1_inventory_front[-10]["device"], device1)
        del rack1_inventory_front[-10]
        for u in rack1_inventory_front:
            self.assertIsNone(u["device"])

        # Validate inventory (rear face)
        rack1_inventory_rear = self.rack.get_rack_units(face=DeviceFaceChoices.FACE_REAR)
        self.assertEqual(rack1_inventory_rear[-10]["device"], device1)
        del rack1_inventory_rear[-10]
        for u in rack1_inventory_rear:
            self.assertIsNone(u["device"])

    def test_mount_zero_ru(self):
        pdu = Device.objects.create(
            name="TestPDU",
            role=self.device_roles[3],
            status=self.device_status,
            device_type=self.device_type.get("cc5000"),
            location=self.location1,
            rack=self.rack,
            position=None,
            face="",
        )
        self.assertTrue(pdu)

    def test_change_rack_location_devices_permitted(self):
        """
        Check that changing a Rack's Location also affects child Devices.

        In this test, the new Location also permits Devices.
        """
        # Device1 is explicitly assigned to the same location as the Rack
        device1 = Device.objects.create(
            location=self.location1,
            rack=self.rack,
            device_type=self.device_type["cc5000"],
            role=self.device_roles[3],
            status=self.device_status,
        )
        # Device2 is explicitly assigned to the same location as the Rack
        device2 = Device.objects.create(
            location=self.location1,
            rack=self.rack,
            device_type=self.device_type["cc5000"],
            role=self.device_roles[3],
            status=self.device_status,
        )

        # Move self.rack to a new location
        self.rack.location = self.location2
        self.rack.save()

        self.assertEqual(Device.objects.get(pk=device1.pk).location, self.location2)
        self.assertEqual(Device.objects.get(pk=device2.pk).location, self.location2)

    def test_change_rack_location_devices_not_permitted(self):
        """
        Check that changing a Rack's Location also affects child Devices.

        In this test, the new Location does not permit Devices.
        """
        Device.objects.create(
            location=self.location1,
            rack=self.rack,
            device_type=self.device_type["cc5000"],
            role=self.device_roles[3],
            status=self.device_status,
        )

        # Move self.rack to a new location that permits Racks but not Devices
        location_type_b = LocationType.objects.create(name="Location Type B")
        location_type_b.content_types.add(ContentType.objects.get_for_model(Rack))
        location3 = Location.objects.create(
            name="Location3", location_type=location_type_b, status=self.location_status
        )
        self.rack.location = location3
        with self.assertRaises(ValidationError) as cm:
            self.rack.save()
        self.assertIn(f'Devices may not associate to locations of type "{location_type_b}"', str(cm.exception))

    def test_rack_location_validation(self):
        # Rack group location and rack location must relate
        rack = Rack(name="Rack", rack_group=self.group1, location=self.location2, status=self.status)
        with self.assertRaises(ValidationError) as cm:
            rack.validated_save()
        self.assertIn(
            'group "TestGroup1" belongs to a location ("Location1") that does not include location "Location2"',
            str(cm.exception),
        )

        # Location type must permit Racks
        location_type_b = LocationType.objects.create(name="Location Type B")
        locationb = Location.objects.create(
            name="Location3", location_type=location_type_b, status=self.location_status
        )
        rack = Rack(name="Rack", location=locationb, status=self.status)
        with self.assertRaises(ValidationError) as cm:
            rack.validated_save()
        self.assertIn('Racks may not associate to locations of type "Location Type B"', str(cm.exception))


class LocationTypeTestCase(TestCase):
    def test_reserved_names(self):
        """Confirm that certain names are reserved for now."""
        for candidate_name in (
            "RackGroup",
            "rack groups",
        ):
            with self.assertRaises(ValidationError) as cm:
                LocationType(name=candidate_name).clean()
            self.assertIn("This name is reserved", str(cm.exception))

    def test_changing_parent(self):
        """Validate clean logic around changing the parent of a LocationType."""
        parent = LocationType.objects.create(name="Parent LocationType")
        child = LocationType.objects.create(name="Child LocationType")

        # If there are no Locations using it yet, parent can be freely changed
        child.parent = None
        child.validated_save()
        child.parent = parent
        child.validated_save()

        # Once there are Locations using it, parent cannot be changed.
        parent_loc = Location.objects.create(
            name="Parent 1", location_type=parent, status=Status.objects.get_for_model(Location).first()
        )
        child_loc = Location.objects.create(
            name="Child 1", location_type=child, parent=parent_loc, status=Status.objects.get_for_model(Location).last()
        )
        child.parent = None
        with self.assertRaisesMessage(
            ValidationError,
            "This LocationType currently has Locations using it, therefore its parent cannot be changed at this time.",
        ):
            child.validated_save()

        # If the locations are deleted, it again becomes re-parent-able.
        child_loc.delete()
        child.validated_save()

    def test_removing_content_type(self):
        """Validation check to prevent removing an in-use content type from a LocationType."""

        location_type = LocationType.objects.get(name="Campus")
        device_ct = ContentType.objects.get_for_model(Device)

        with self.assertRaisesRegex(ValidationError, "at least one device is associated"), transaction.atomic():
            location_type.content_types.remove(device_ct)
        with self.assertRaisesRegex(ValidationError, "at least one device is associated"), transaction.atomic():
            device_ct.location_types.remove(location_type)

    def test_clearing_content_type(self):
        """Validation check to prevent clearing in-use content types from a LocationType."""
        location_type = LocationType.objects.get(name="Campus")

        with self.assertRaisesRegex(ValidationError, "Cannot remove the content type"), transaction.atomic():
            location_type.content_types.clear()
        with self.assertRaisesRegex(ValidationError, "Cannot remove the location type"), transaction.atomic():
            ContentType.objects.get_for_model(Device).location_types.clear()

    def test_clearing_content_type_handles_invalid_types(self):
        location_type = LocationType.objects.create(name="wrong content types")

        # Not a locatable model
        location_type.content_types.add(ContentType.objects.get_for_model(Status))
        # Not a resolvable model
        location_type.content_types.add(ContentType.objects.create(app_label="dcim", model="nosuchmodel"))
        # Locatable but lacking an actual `location` database field (it uses LocationToLocationsQuerySetMixin)
        location_type.content_types.add(ContentType.objects.get_for_model(Prefix))

        # Should succeed despite the above
        location_type.content_types.clear()


class LocationTestCase(ModelTestCases.BaseModelTestCase):
    model = Location

    def setUp(self):
        self.root_type = LocationType.objects.get(name="Campus")
        self.intermediate_type = LocationType.objects.get(name="Building")
        self.leaf_type = LocationType.objects.get(name="Floor")

        self.root_nestable_type = LocationType.objects.get(name="Root")
        self.leaf_nestable_type = LocationType.objects.create(
            name="Pseudo-RackGroup", parent=self.root_nestable_type, nestable=True
        )

        self.status = Status.objects.get_for_model(Location).first()

    def test_custom_natural_key_field_lookups(self):
        """Test that the custom implementation of Location.natural_key_field_lookups works as intended."""
        # We know that with current test data, the maximum tree depth is 5:
        # Campus-00 -> Campus-07 -> Building-29 -> Floor-32 -> Room-39
        # but let's try to make this a *bit* more robust!
        expected = [
            "name",
            "parent__name",
            "parent__parent__name",
            "parent__parent__parent__name",
            "parent__parent__parent__parent__name",
            "parent__parent__parent__parent__parent__name",
            "parent__parent__parent__parent__parent__parent__name",
            "parent__parent__parent__parent__parent__parent__parent__name",
        ][: Location.objects.max_depth + 1]
        self.assertEqual(len(expected), Location.objects.max_depth + 1, "Not enough expected entries, fix the test!")
        self.assertEqual(expected, Location.natural_key_field_lookups)
        # Grab an arbitrary leaf node
        location = Location.objects.filter(parent__isnull=False, children__isnull=True).first()
        # Since we trim trailing None from the natural key, it may not be as many as `expected`, but since it's a leaf
        # of some sort, it should definitely have more than just the single `name`.
        self.assertGreater(len(location.natural_key()), 1)
        self.assertLessEqual(len(location.natural_key()), len(expected))
        self.assertEqual(location, Location.objects.get_by_natural_key(location.natural_key()))

    @override_config(LOCATION_NAME_AS_NATURAL_KEY=True)
    def test_custom_natural_key_field_lookups_override(self):
        """Test that just name is used as the natural key when LOCATION_NAME_AS_NATURAL_KEY is set."""
        self.assertEqual(["name"], Location.natural_key_field_lookups)
        # Grab an arbitrary leaf node
        location = Location.objects.filter(parent__isnull=False, children__isnull=True).first()
        self.assertEqual([location.name], location.natural_key())
        # self.assertEqual(construct_composite_key([location.name]), location.composite_key)  # TODO: Revist this if we reintroduce composite keys
        self.assertEqual(location, Location.objects.get_by_natural_key([location.name]))
        # self.assertEqual(location, Location.objects.get(composite_key=location.composite_key))  # TODO: Revist this if we reintroduce composite keys

    def test_custom_natural_key_args_to_kwargs(self):
        """Test that the custom implementation of Location.natural_key_args_to_kwargs works as intended."""
        natural_key_field_lookups = Location.natural_key_field_lookups
        for args in [
            # fewer args than natural_key_field_lookups
            ("me",),
            ("me", "my_parent", "my_grandparent"),
            # more args than natural_key_field_lookups
            ("me", "my_parent", "my_grandparent", "my_g_gp", "my_g2_gp", "my_g3_gp", "my_g4_gp", "my_g5_gp"),
        ]:
            kwargs = Location.natural_key_args_to_kwargs(args)
            self.assertEqual(len(kwargs), max(len(args), len(natural_key_field_lookups)))
            for i, value in enumerate(kwargs.values()):
                if i < len(args):
                    self.assertEqual(args[i], value)
                else:
                    # not-specified args get set as None
                    self.assertIsNone(value)

    def test_latitude_or_longitude(self):
        """Test latitude and longitude is parsed to string."""
        status = Status.objects.get_for_model(Location).first()
        location = Location(
            location_type=self.root_type,
            name="Location A",
            status=status,
            longitude=55.1234567896,
            latitude=55.1234567896,
        )
        location.validated_save()

        self.assertEqual(location.longitude, Decimal("55.123457"))
        self.assertEqual(location.latitude, Decimal("55.123457"))

    def test_validate_unique(self):
        """Confirm that the uniqueness constraint on (parent, name) works when parent is None."""
        location_1 = Location(name="Campus 1", location_type=self.root_type, status=self.status)
        location_1.validated_save()

        location_2 = Location(name="Campus 1", location_type=self.root_type, status=self.status)
        with self.assertRaises(ValidationError):
            location_2.validated_save()

    def test_missing_location_type_reports_validation_error(self):
        """A Location with no location_type fails validation rather than raising RelatedObjectDoesNotExist."""
        location = Location(name="No Type", status=self.status)
        with self.assertRaises(ValidationError) as cm:
            location.validated_save()
        self.assertIn("location_type", cm.exception.message_dict)

    def test_changing_type_forbidden(self):
        """Once created, a location cannot change location_type."""
        location = Location(name="Campus 1", location_type=self.root_type, status=self.status)
        location.validated_save()
        location.location_type = self.root_nestable_type
        with self.assertRaises(ValidationError) as cm:
            location.validated_save()
        self.assertIn("location_type", str(cm.exception))
        self.assertIn("not permitted", str(cm.exception))

    def test_parent_type_must_match(self):
        """A location's parent's location_type must match its location_type's parent."""
        location_1 = Location(name="Building 1", location_type=self.root_type, status=self.status)
        location_1.validated_save()
        location_2 = Location(name="Room 1", location_type=self.leaf_type, parent=location_1, status=self.status)
        with self.assertRaises(ValidationError) as cm:
            location_2.validated_save()
        self.assertIn(
            "A Location of type Floor can only have a Location of type Building as its parent.", str(cm.exception)
        )

    def test_parent_type_nestable_logic(self):
        """A location of a nestable type may have a parent of the same type."""
        # A location using a root-level nestable type can have no parent
        location_1 = Location(name="Region 1", location_type=self.root_nestable_type, status=self.status)
        location_1.validated_save()
        # A location using a root-level nestable type can have no parent
        location_2 = Location(
            name="Region 1-A", location_type=self.root_nestable_type, parent=location_1, status=self.status
        )
        location_2.validated_save()
        # A location using a lower-level nestable type can be parented under the parent location type
        location_3 = Location(
            name="RackGroup 3", location_type=self.leaf_nestable_type, parent=location_2, status=self.status
        )
        location_3.validated_save()
        # A location using a lower-level nestable type can be parented under its own type
        location_4 = Location(
            name="RackGroup 3-B", location_type=self.leaf_nestable_type, parent=location_3, status=self.status
        )
        location_4.validated_save()
        # Can't mix and match location types though
        with self.assertRaises(ValidationError) as cm:
            location_5 = Location(
                name="Region 5", location_type=self.root_nestable_type, parent=location_4, status=self.status
            )
            location_5.validated_save()
        self.assertIn("only have a Location of the same type as its parent", str(cm.exception))
        location_6 = Location(name="Campus 1", location_type=self.root_type, status=self.status)
        location_6.validated_save()
        with self.assertRaises(ValidationError) as cm:
            location_7 = Location(
                name="RackGroup 7",
                location_type=self.leaf_nestable_type,
                parent=location_6,
                status=self.status,
            )
            location_7.validated_save()
        self.assertIn(
            f"only have a Location of the same type or of type {self.root_nestable_type} as its parent",
            str(cm.exception),
        )

    def test_default_treemodel_display(self):
        location_1 = Location(name="Building 1", location_type=self.root_type, status=self.status)
        location_1.validated_save()
        location_2 = Location(name="Room 1", location_type=self.leaf_type, parent=location_1, status=self.status)
        self.assertEqual(location_2.display, "Building 1 → Room 1")

    @override_settings(LOCATION_NAME_AS_NATURAL_KEY=True)
    def test_location_name_as_natural_key_display(self):
        location_1 = Location(name="Building 1", location_type=self.root_type, status=self.status)
        location_1.validated_save()
        location_2 = Location(name="Room 1", location_type=self.leaf_type, parent=location_1, status=self.status)
        self.assertEqual(location_2.display, "Room 1")


class PlatformTestCase(TestCase):
    def setUp(self):
        self.standard_platform = Platform(name="Cisco IOS", network_driver="cisco_ios")
        self.custom_platform = Platform(name="Private Platform", network_driver="secret_sauce")

    def test_network_driver_netutils_defaults(self):
        """Test that a network_driver setting derives related fields from netutils by default."""
        self.assertEqual(self.standard_platform.network_driver_mappings["ansible"], "cisco.ios.ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["hier_config"], "ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["netmiko"], "cisco_ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["netutils_parser"], "cisco_ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["ntc_templates"], "cisco_ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["pyats"], "iosxe")
        self.assertEqual(self.standard_platform.network_driver_mappings["pyntc"], "cisco_ios_ssh")
        self.assertEqual(self.standard_platform.network_driver_mappings["scrapli"], "cisco_iosxe")

    def test_network_driver_unknown(self):
        """Test that properties are not set if the network_driver setting is not known by netutils."""
        self.assertNotIn("ansible", self.custom_platform.network_driver_mappings)
        self.assertNotIn("hier_config", self.custom_platform.network_driver_mappings)
        self.assertNotIn("netmiko", self.custom_platform.network_driver_mappings)
        self.assertNotIn("netutils_parser", self.custom_platform.network_driver_mappings)
        self.assertNotIn("ntc_templates", self.custom_platform.network_driver_mappings)
        self.assertNotIn("pyats", self.custom_platform.network_driver_mappings)
        self.assertNotIn("pyntc", self.custom_platform.network_driver_mappings)
        self.assertNotIn("scrapli", self.custom_platform.network_driver_mappings)

    @override_settings(
        NETWORK_DRIVERS={
            "netmiko": {
                "secret_sauce": "secret_driver",
                "cisco_ios": "cisco_xe",
            },
            "scrapli": {
                "secret_sauce": "secret_scrapli",
            },
            "supercoolnewtool": {
                "cisco_ios": "cisco_xyz",
                "secret_sauce": "secret_xyz",
            },
        },
    )
    def test_network_driver_settings_override(self):
        """Test that settings.NETWORK_DRIVERS can extend and override the default behavior."""
        # Not overridden
        self.assertEqual(self.standard_platform.network_driver_mappings["ansible"], "cisco.ios.ios")
        self.assertEqual(self.standard_platform.network_driver_mappings["pyats"], "iosxe")
        self.assertEqual(self.standard_platform.network_driver_mappings["scrapli"], "cisco_iosxe")
        self.assertNotIn("ansible", self.custom_platform.network_driver_mappings)
        self.assertNotIn("pyats", self.custom_platform.network_driver_mappings)
        # Overridden
        self.assertEqual(self.standard_platform.network_driver_mappings["netmiko"], "cisco_xe")
        self.assertEqual(self.custom_platform.network_driver_mappings["netmiko"], "secret_driver")
        self.assertEqual(self.custom_platform.network_driver_mappings["scrapli"], "secret_scrapli")
        self.assertIn("supercoolnewtool", self.standard_platform.network_driver_mappings)
        self.assertEqual(self.standard_platform.network_driver_mappings["supercoolnewtool"], "cisco_xyz")
        self.assertIn("supercoolnewtool", self.custom_platform.network_driver_mappings)
        self.assertEqual(self.custom_platform.network_driver_mappings["supercoolnewtool"], "secret_xyz")


class DeviceTestCase(ModelTestCases.BaseModelTestCase):
    model = Device

    def setUp(self):
        # clear Constance cache
        cache = caches[settings.CONSTANCE_DATABASE_CACHE_BACKEND]
        cache.clear()

        manufacturer = Manufacturer.objects.first()
        self.device_type = DeviceType.objects.create(
            manufacturer=manufacturer,
            model="Test Device Type 1",
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT,
        )
        self.child_devicetype = DeviceType.objects.create(
            model="Child Device Type 1",
            manufacturer=manufacturer,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
            u_height=0,
        )
        self.parent_child_devicetype = DeviceType.objects.create(
            model="Parent-Child Device Type 1",
            manufacturer=manufacturer,
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD,
            u_height=0,
        )
        self.device_role = Role.objects.get_for_model(Device).first()
        self.device_status = Status.objects.get_for_model(Device).first()
        self.intf_role = Role.objects.get_for_model(Interface).first()
        self.location_type_1 = LocationType.objects.get(name="Building")
        self.location_type_2 = LocationType.objects.get(name="Floor")
        self.location_type_3 = LocationType.objects.get(name="Campus")
        self.location_type_2.content_types.add(ContentType.objects.get_for_model(Device))
        self.location_type_3.content_types.add(ContentType.objects.get_for_model(Device))
        self.location_1 = Location.objects.create(
            name="Root", status=self.device_status, location_type=self.location_type_1
        )
        self.location_2 = Location.objects.create(
            name="Leaf", status=self.device_status, location_type=self.location_type_2, parent=self.location_1
        )
        self.location_3 = Location.objects.create(
            name="Device Allowed Location",
            status=self.device_status,
            location_type=self.location_type_3,
        )
        self.device_redundancy_group = DeviceRedundancyGroup.objects.first()

        # Create DeviceType components
        ConsolePortTemplate(device_type=self.device_type, name="Console Port 1").save()

        ConsoleServerPortTemplate(device_type=self.device_type, name="Console Server Port 1").save()

        ppt = PowerPortTemplate(
            device_type=self.device_type,
            name="Power Port 1",
            maximum_draw=1000,
            allocated_draw=500,
        )
        ppt.save()

        PowerOutletTemplate(
            device_type=self.device_type,
            name="Power Outlet 1",
            power_port_template=ppt,
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A,
        ).save()

        InterfaceTemplate(
            device_type=self.device_type,
            name="Interface 1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        ).save()

        rpt = RearPortTemplate(
            device_type=self.device_type,
            name="Rear Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            positions=8,
        )
        rpt.save()

        FrontPortTemplate(
            device_type=self.device_type,
            name="Front Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rpt,
            rear_port_position=2,
        ).save()

        DeviceBayTemplate(device_type=self.device_type, name="Device Bay 1").save()
        ModuleBayTemplate.objects.create(device_type=self.device_type, position="1111")

        self.device = Device(
            location=self.location_3,
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            name="Test Device 1",
        )
        self.device.validated_save()

        self.cluster_type = ClusterType.objects.create(name="Test Cluster Type")
        self.cluster = Cluster.objects.create(
            name="Test Cluster", cluster_type=self.cluster_type, location=self.location_3
        )
        self.device.clusters.add(self.cluster)

    def test_natural_key_default(self):
        """Ensure that default natural-key for Device is (name, tenant, location)."""
        self.assertEqual([self.device.name, None, *self.device.location.natural_key()], self.device.natural_key())
        # self.assertEqual(
        #     construct_composite_key([self.device.name, None, *self.device.location.natural_key()]),
        #     self.device.composite_key,
        # )  # TODO: Revist this if we reintroduce composite keys
        self.assertEqual(
            self.device,
            Device.objects.get_by_natural_key([self.device.name, None, *self.device.location.natural_key()]),
        )
        # self.assertEqual(self.device, Device.objects.get(composite_key=self.device.composite_key))  # TODO: Revist this if we reintroduce composite keys

    def test_natural_key_overrides(self):
        """Ensure that the natural-key for Device is affected by settings/Constance."""
        with override_config(DEVICE_UNIQUENESS=DeviceUniquenessChoices.NAME):
            self.assertEqual([self.device.name], self.device.natural_key())
            # self.assertEqual(construct_composite_key([self.device.name]), self.device.composite_key)  # TODO: Revist this if we reintroduce composite keys
            self.assertEqual(self.device, Device.objects.get_by_natural_key([self.device.name]))
            # self.assertEqual(self.device, Device.objects.get(composite_key=self.device.composite_key))  # TODO: Revist this if we reintroduce composite keys

        with override_config(DEVICE_UNIQUENESS=DeviceUniquenessChoices.LOCATION_TENANT_NAME):
            self.assertEqual(
                [self.device.name, self.device.tenant, self.device.location.name], self.device.natural_key()
            )
            self.assertEqual(
                self.device,
                Device.objects.get_by_natural_key([self.device.name, self.device.tenant, self.device.location]),
            )

        with override_config(DEVICE_UNIQUENESS=DeviceUniquenessChoices.NONE):
            self.assertEqual([str(self.device.pk)], self.device.natural_key())
            self.assertEqual(self.device, Device.objects.get_by_natural_key([self.device.pk]))

        with override_config(LOCATION_NAME_AS_NATURAL_KEY=True):
            self.assertEqual([self.device.name, None, self.device.location.name], self.device.natural_key())
            # self.assertEqual(
            #     construct_composite_key([self.device.name, None, self.device.location.name]),
            #     self.device.composite_key,
            # )  # TODO: Revist this if we reintroduce composite keys
            self.assertEqual(
                self.device, Device.objects.get_by_natural_key([self.device.name, None, self.device.location.name])
            )
            # self.assertEqual(self.device, Device.objects.get(composite_key=self.device.composite_key))  # TODO: Revist this if we reintroduce composite keys

    def test_create_parent_child_and_child_devices(self):
        """Ensure parent, parent-child, and child device roles are set correctly."""
        parent_device = Device.objects.create(
            name="Test Parent Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )
        parent_child_device = Device.objects.create(
            name="Test Parent-Child Device",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )
        child_device = Device.objects.create(
            name="Test Child Device",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )

        self.assertTrue(parent_device.device_type.is_parent_device)
        self.assertFalse(parent_device.device_type.is_child_device)

        self.assertTrue(parent_child_device.device_type.is_parent_device)
        self.assertTrue(parent_child_device.device_type.is_child_device)

        self.assertFalse(child_device.device_type.is_parent_device)
        self.assertTrue(child_device.device_type.is_child_device)

    def test_device_creation(self):
        """
        Ensure that all Device components are copied automatically from the DeviceType.
        """
        ConsolePort.objects.get(device=self.device, name="Console Port 1")

        ConsoleServerPort.objects.get(device=self.device, name="Console Server Port 1")

        pp = PowerPort.objects.get(device=self.device, name="Power Port 1", maximum_draw=1000, allocated_draw=500)

        PowerOutlet.objects.get(
            device=self.device,
            name="Power Outlet 1",
            power_port=pp,
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A,
        )

        Interface.objects.get(
            device=self.device,
            name="Interface 1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )

        rp = RearPort.objects.get(device=self.device, name="Rear Port 1", type=PortTypeChoices.TYPE_8P8C, positions=8)

        FrontPort.objects.get(
            device=self.device,
            name="Front Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=rp,
            rear_port_position=2,
        )

        DeviceBay.objects.get(device=self.device, name="Device Bay 1")
        ModuleBay.objects.get(parent_device=self.device, position="1111")

    def test_multiple_unnamed_devices(self):
        device1 = Device(
            location=self.location_3,
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            name="",
        )
        device1.save()

        device2 = Device(
            location=device1.location,
            device_type=device1.device_type,
            role=device1.role,
            status=self.device_status,
            name="",
        )
        device2.full_clean()
        device2.save()

        self.assertEqual(Device.objects.filter(name="").count(), 2)

    def test_device_duplicate_names(self):
        device2 = Device(
            location=self.device.location,
            device_type=self.device.device_type,
            role=self.device.role,
            status=self.device_status,
            name=self.device.name,
        )

        # Two devices assigned to the same Location and no Tenant should fail validation
        with self.assertRaises(ValidationError):
            device2.full_clean()

        tenant = Tenant.objects.first()
        self.device.tenant = tenant
        self.device.save()
        device2.tenant = tenant

        # Two devices assigned to the same Location and the same Tenant should fail validation
        with self.assertRaises(ValidationError):
            device2.full_clean()

        device2.tenant = None

        # Two devices assigned to the same Location and different Tenants should pass validation
        device2.full_clean()
        device2.save()

    def test_device_location_content_type_not_allowed(self):
        location_type = LocationType.objects.create(name="Sub-floor", parent=self.location_type_2)
        location = Location.objects.create(
            name="Sub-floor Leaf", status=self.device_status, location_type=location_type, parent=self.location_2
        )
        device = Device(
            name="Device 3",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=location,
        )
        with self.assertRaises(ValidationError) as cm:
            device.validated_save()
        self.assertIn(f'Devices may not associate to locations of type "{location_type.name}"', str(cm.exception))

    def test_device_cluster_location_mismatch(self):
        with self.subTest("Invalid cluster assignment at creation time"):
            device = Device(
                name="Device in different location from cluster",
                device_type=self.device_type,
                role=self.device_role,
                status=self.device_status,
                location=self.location_2,
                cluster=self.cluster,  # belongs to self.location_3
            )
            with self.assertRaises(ValidationError) as cm:
                device.validated_save()
            self.assertIn("does not include", str(cm.exception))

        new_cluster = Cluster.objects.create(
            name="New Cluster", cluster_type=self.cluster_type, location=self.location_2
        )
        with self.subTest("Invalid cluster assignment via Device.clusters m2m manager"):
            with self.assertRaises(ValidationError) as cm:
                self.device.clusters.add(new_cluster)  # self.device belongs to self.location_3
            self.assertIn("does not include", str(cm.exception))

    def test_device_redundancy_group_validation(self):
        d2 = Device(
            name="Test Device 2",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )
        d2.validated_save()

        # Validate we can set a redundancy group without any priority set
        self.device.device_redundancy_group = self.device_redundancy_group
        self.device.validated_save()

        # Validate two devices can be a part of the same redundancy group without any priority set
        d2.device_redundancy_group = self.device_redundancy_group
        d2.validated_save()

        # Validate we can assign a priority to at least one device in the group
        self.device.device_redundancy_group_priority = 1
        self.device.validated_save()

        # Validate both devices in the same group can have the same priority
        d2.device_redundancy_group_priority = 1
        d2.validated_save()

        # Validate devices in the same group can have different priority
        d2.device_redundancy_group_priority = 2
        d2.validated_save()

        # Validate devices cannot have an assigned priority without an assigned group
        self.device.device_redundancy_group = None
        with self.assertRaisesMessage(
            ValidationError, "Must assign a redundancy group when defining a redundancy group priority."
        ):
            self.device.validated_save()

    def test_primary_ip_validation_logic(self):
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )
        device.validated_save()
        interface = Interface.objects.create(name="Int1", device=device, status=self.device_status, role=self.intf_role)
        ips = list(IPAddress.objects.filter(ip_version=4)[:5]) + list(IPAddress.objects.filter(ip_version=6)[:5])
        interface.add_ip_addresses(ips)
        device.primary_ip4 = interface.ip_addresses.all().filter(ip_version=6).first()
        self.assertIsNotNone(device.primary_ip4)
        with self.assertRaises(ValidationError) as cm:
            device.validated_save()
        self.assertIn(
            f"{interface.ip_addresses.all().filter(ip_version=6).first()} is not an IPv4 address",
            str(cm.exception),
        )
        device.primary_ip4 = None
        device.primary_ip6 = interface.ip_addresses.all().filter(ip_version=4).first()
        self.assertIsNotNone(device.primary_ip6)
        with self.assertRaises(ValidationError) as cm:
            device.validated_save()
        self.assertIn(
            f"{interface.ip_addresses.all().filter(ip_version=4).first()} is not an IPv6 address",
            str(cm.exception),
        )
        device.primary_ip4 = interface.ip_addresses.all().filter(ip_version=4).first()
        device.primary_ip6 = interface.ip_addresses.all().filter(ip_version=6).first()
        device.validated_save()

    def test_primary_ip_validation_logic_modules(self):
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
        )
        device.validated_save()
        manufacturer = Manufacturer.objects.first()
        module_type = ModuleType.objects.create(manufacturer=manufacturer, model="module model tests")

        status = Status.objects.get_for_model(Module).first()
        module_bay = ModuleBay.objects.create(
            parent_device=device,
            name="1111",
            position="1111",
        )

        module = Module.objects.create(
            module_type=module_type,
            parent_module_bay=module_bay,
            status=status,
        )

        interface = Interface.objects.create(name="Int1", module=module, status=self.device_status, role=self.intf_role)
        ips = list(IPAddress.objects.filter(ip_version=4)[:5]) + list(IPAddress.objects.filter(ip_version=6)[:5])
        interface.add_ip_addresses(ips)
        device.primary_ip4 = interface.ip_addresses.all().filter(ip_version=4).first()
        self.assertIsNotNone(device.primary_ip4)
        device.primary_ip6 = interface.ip_addresses.all().filter(ip_version=6).first()
        self.assertIsNotNone(device.primary_ip6)

        device.validated_save()

    def _create_unassigned_ipv4_addresses(self, count):
        namespace = Namespace.objects.create(name="Primary IP Test Namespace")
        Prefix.objects.create(
            prefix="198.51.100.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_status = Status.objects.get_for_model(IPAddress).first()
        return [
            IPAddress.objects.create(address=f"198.51.100.{i}/24", namespace=namespace, status=ip_status)
            for i in range(1, count + 1)
        ]

    def test_primary_ip_not_assigned_to_any_interface(self):
        """An IP address not assigned to any interface is a valid primary IP only if the configuration permits it."""
        (ip,) = self._create_unassigned_ipv4_addresses(1)
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            primary_ip4=ip,
        )
        with self.assertRaisesMessage(
            ValidationError, f"The specified IP address ({ip}) is not assigned to this device."
        ):
            device.validated_save()

        with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
            device.validated_save()
        device.refresh_from_db()
        self.assertEqual(device.primary_ip4, ip)

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_primary_ip_assigned_to_another_device_interface(self):
        """An IP address assigned to another device's interface is never a valid primary IP."""
        (ip,) = self._create_unassigned_ipv4_addresses(1)
        other_interface = Interface.objects.create(
            name="Primary IP Test Interface",
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=self.intf_role,
        )
        other_interface.add_ip_addresses(ip)
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            primary_ip4=ip,
        )
        with self.assertRaisesMessage(
            ValidationError,
            f"The specified IP address ({ip}) is assigned to an interface that does not belong to this device.",
        ):
            device.validated_save()

    @override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False)
    def test_primary_ip_nat_outside_of_another_device_interface_ip(self):
        """The NAT outside address of an IP address assigned to another device's interface is never a valid primary IP."""
        inside_ip, outside_ip = self._create_unassigned_ipv4_addresses(2)
        outside_ip.nat_inside = inside_ip
        outside_ip.validated_save()
        other_interface = Interface.objects.create(
            name="Primary IP Test Interface",
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=self.intf_role,
        )
        other_interface.add_ip_addresses(inside_ip)
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            primary_ip4=outside_ip,
        )
        with self.assertRaisesMessage(
            ValidationError,
            f"The specified IP address ({outside_ip}) is the NAT outside address of {inside_ip}, which is assigned to "
            "an interface that does not belong to this device.",
        ):
            device.validated_save()

    def test_unchanged_primary_ip_not_revalidated(self):
        """A device whose primary IP isn't assigned to an interface remains editable after the configuration changes."""
        ip_1, ip_2 = self._create_unassigned_ipv4_addresses(2)
        device = Device(
            name="Test IP Device",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            primary_ip4=ip_1,
        )
        with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
            device.validated_save()

        device.serial = "abc123"
        device.validated_save()

        device.primary_ip4 = ip_2
        with self.assertRaisesMessage(
            ValidationError, f"The specified IP address ({ip_2}) is not assigned to this device."
        ):
            device.validated_save()

    def test_software_version_device_type_validation(self):
        """
        Assert that device's software version contains a software image file that matches the device's device type or a default image.
        """

        software_version = SoftwareVersion.objects.filter(software_image_files__isnull=False).first()
        software_version.software_image_files.all().update(default_image=False)
        self.device_type.software_image_files.set([])
        self.device.software_version = software_version
        invalid_software_image_file = SoftwareImageFile.objects.filter(default_image=False).first()
        invalid_software_image_file.device_types.set([])
        self.device.software_image_files.set([invalid_software_image_file])

        # There is an invalid non-default software_image_file specified for the software version
        # It is not a default image and it does not match any device type
        with self.assertRaises(ValidationError):
            self.device.validated_save()

        # user should be able to specify any software version without specifying software_image_files
        self.device.software_image_files.set([])
        self.device.validated_save()

        # Default image matches
        software_image_file = software_version.software_image_files.first()
        software_image_file.default_image = True
        software_image_file.save()
        self.device.validated_save()

        # Device type matches
        software_image_file.default_image = False
        software_image_file.save()
        self.device_type.software_image_files.add(software_image_file)
        self.device.validated_save()

    def test_all_x_properties(self):
        self.assertTrue(self.device.has_module_bays)
        self.assertEqual(self.device.all_modules.count(), 0)
        self.assertEqual(self.device.all_module_bays.count(), 1)
        self.assertEqual(self.device.all_console_server_ports.count(), 1)
        self.assertEqual(self.device.all_console_ports.count(), 1)
        self.assertEqual(self.device.all_front_ports.count(), 1)
        self.assertEqual(self.device.all_interfaces.count(), 1)
        self.assertEqual(self.device.all_rear_ports.count(), 1)
        self.assertEqual(self.device.all_power_ports.count(), 1)
        self.assertEqual(self.device.all_power_outlets.count(), 1)

        parent_module_bay = self.device.all_module_bays.first()

        manufacturer = Manufacturer.objects.first()
        module_type = ModuleType.objects.create(manufacturer=manufacturer, model="module model tests")
        status = Status.objects.get_for_model(Module).first()

        # Create ModuleType components
        ConsolePortTemplate.objects.create(module_type=module_type, name="Console Port 1")
        ConsoleServerPortTemplate.objects.create(module_type=module_type, name="Console Server Port 1")

        ppt = PowerPortTemplate.objects.create(
            module_type=module_type,
            name="Power Port 1",
            maximum_draw=1000,
            allocated_draw=500,
        )

        PowerOutletTemplate.objects.create(
            module_type=module_type,
            name="Power Outlet 1",
            power_port_template=ppt,
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A,
        )

        InterfaceTemplate.objects.create(
            module_type=module_type,
            name="Interface {module.parent.parent}/{module.parent}/{module}",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )

        rpt = RearPortTemplate.objects.create(
            module_type=module_type,
            name="Rear Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            positions=8,
        )

        FrontPortTemplate.objects.create(
            module_type=module_type,
            name="Front Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rpt,
            rear_port_position=2,
        )

        ModuleBayTemplate.objects.create(
            module_type=module_type,
            position="1111",
        )

        module = Module.objects.create(
            module_type=module_type,
            status=status,
            parent_module_bay=parent_module_bay,
        )

        self.assertEqual(self.device.all_modules.count(), 1)
        self.assertEqual(self.device.all_module_bays.count(), 2)
        self.assertEqual(self.device.all_console_server_ports.count(), 2)
        self.assertEqual(self.device.all_console_ports.count(), 2)
        self.assertEqual(self.device.all_front_ports.count(), 2)
        self.assertEqual(self.device.all_interfaces.count(), 2)
        self.assertEqual(self.device.all_rear_ports.count(), 2)
        self.assertEqual(self.device.all_power_ports.count(), 2)
        self.assertEqual(self.device.all_power_outlets.count(), 2)

        child_module_bay = module.module_bays.first()
        Module.objects.create(
            module_type=module_type,
            status=status,
            parent_module_bay=child_module_bay,
        )

        self.assertEqual(self.device.all_modules.count(), 2)
        self.assertEqual(self.device.all_module_bays.count(), 3)
        self.assertEqual(self.device.all_console_server_ports.count(), 3)
        self.assertEqual(self.device.all_console_ports.count(), 3)
        self.assertEqual(self.device.all_front_ports.count(), 3)
        self.assertEqual(self.device.all_interfaces.count(), 3)
        self.assertEqual(self.device.all_rear_ports.count(), 3)
        self.assertEqual(self.device.all_power_ports.count(), 3)
        self.assertEqual(self.device.all_power_outlets.count(), 3)

    def test_child_devices_are_not_saved_when_unnecessary(self):
        parent_device = Device.objects.create(
            name="Parent Device 1",
            location=self.location_3,
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
        )
        parent_device.validated_save()

        child_device = Device.objects.create(
            name="Child Device 1",
            location=parent_device.location,
            device_type=self.child_devicetype,
            role=parent_device.role,
            status=self.device_status,
        )
        child_device.validated_save()
        child_mtime_before_parent_saved = child_device.last_updated

        parent_devicebay = DeviceBay.objects.get(device=parent_device, name="Device Bay 1")
        parent_devicebay.installed_device = child_device
        parent_devicebay.validated_save()

        #
        # Tests
        #

        #
        # On a NOOP save, the child device shouldn't be updated
        parent_device.save()

        child_mtime_after_parent_noop_save = Device.objects.get(name="Child Device 1").last_updated

        self.assertEqual(child_mtime_before_parent_saved, child_mtime_after_parent_noop_save)

        #
        # On a serial number update, the child device shouldn't be updated
        parent_device.serial = "12345"
        parent_device.save()

        child_mtime_after_parent_serial_update_save = Device.objects.get(name="Child Device 1").last_updated

        self.assertEqual(child_mtime_before_parent_saved, child_mtime_after_parent_serial_update_save)

        #
        # If the parent rack updates, the child mtime should update.
        rack = Rack.objects.create(name="Rack 1", location=parent_device.location, status=self.device_status)
        parent_device.rack = rack
        parent_device.save()

        # Test assigning a rack in the child location of the parent device location
        location_status = Status.objects.get_for_model(Location).first()
        child_location = Location.objects.create(
            name="Child Location 1",
            location_type=self.location_type_3,
            status=location_status,
            parent=parent_device.location,
        )
        child_rack = Rack.objects.create(name="Rack 2", location=child_location, status=self.device_status)
        parent_device.rack = child_rack
        parent_device.validated_save()

        # Test assigning a rack outside the child locations of the parent device location
        new_location = Location.objects.create(
            name="New Location 1",
            status=location_status,
            location_type=self.location_type_3,
        )
        invalid_rack = Rack.objects.create(name="Rack 3", location=new_location, status=self.device_status)
        parent_device.rack = invalid_rack
        with self.assertRaises(ValidationError) as cm:
            parent_device.validated_save()
        self.assertIn(
            f'Rack "{invalid_rack}" does not belong to location "{parent_device.location}" and its descendants.',
            str(cm.exception),
        )

        child_mtime_after_parent_rack_update_save = Device.objects.get(name="Child Device 1").last_updated

        self.assertNotEqual(child_mtime_after_parent_noop_save, child_mtime_after_parent_rack_update_save)

        #
        # If the parent site updates, the child mtime should update
        location = Location.objects.create(
            name="New Site 1", status=self.device_status, location_type=self.location_type_3
        )
        parent_device.location = location
        parent_device.save()

        child_mtime_after_parent_site_update_save = Device.objects.get(name="Child Device 1").last_updated

        self.assertNotEqual(child_mtime_after_parent_rack_update_save, child_mtime_after_parent_site_update_save)

    def test_multi_level_child_devices_are_only_saved_when_necessary(self):
        parent_device = Device.objects.create(
            name="Parent Device 2",
            location=self.location_3,
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
        )
        parent_device.validated_save()

        DeviceBayTemplate(device_type=self.parent_child_devicetype, name="Device Bay 1").save()
        parent_child_device = Device.objects.create(
            name="Parent-Child Device 1",
            location=parent_device.location,
            device_type=self.parent_child_devicetype,
            role=parent_device.role,
            status=self.device_status,
        )
        parent_child_device.validated_save()

        parent_devicebay = DeviceBay.objects.get(device=parent_device, name="Device Bay 1")
        parent_devicebay.installed_device = parent_child_device
        parent_devicebay.validated_save()
        parent_child_device_bay = DeviceBay.objects.get(device=parent_child_device, name="Device Bay 1")

        child_device = Device.objects.create(
            name="Child Device 2",
            location=parent_device.location,
            device_type=self.child_devicetype,
            role=parent_device.role,
            status=self.device_status,
        )
        child_device.validated_save()
        parent_child_device_bay.installed_device = child_device
        parent_child_device_bay.validated_save()

        parent_child_mtime_before_parent_saved = parent_child_device.last_updated
        child_mtime_before_parent_saved = child_device.last_updated

        #
        # Tests
        #

        #
        # On a NOOP save, the child devices shouldn't be updated
        parent_device.save()

        parent_child_mtime_after_parent_noop_save = Device.objects.get(name="Parent-Child Device 1").last_updated
        child_mtime_after_parent_noop_save = Device.objects.get(name="Child Device 2").last_updated

        self.assertEqual(parent_child_mtime_before_parent_saved, parent_child_mtime_after_parent_noop_save)
        self.assertEqual(child_mtime_before_parent_saved, child_mtime_after_parent_noop_save)

        #
        # On a serial number update, the child devices shouldn't be updated
        parent_device.serial = "12345"
        parent_device.save()

        parent_child_mtime_after_parent_serial_update_save = Device.objects.get(
            name="Parent-Child Device 1"
        ).last_updated
        child_mtime_after_parent_serial_update_save = Device.objects.get(name="Child Device 2").last_updated

        self.assertEqual(parent_child_mtime_before_parent_saved, parent_child_mtime_after_parent_serial_update_save)
        self.assertEqual(child_mtime_before_parent_saved, child_mtime_after_parent_serial_update_save)

        #
        # If the parent rack updates, the child mtimes should update.
        rack = Rack.objects.create(name="Rack 1", location=parent_device.location, status=self.device_status)
        parent_device.rack = rack
        parent_device.save()

        parent_child_mtime_after_parent_rack_update_save = Device.objects.get(name="Parent-Child Device 1").last_updated
        child_mtime_after_parent_rack_update_save = Device.objects.get(name="Child Device 2").last_updated

        self.assertNotEqual(parent_child_mtime_after_parent_noop_save, parent_child_mtime_after_parent_rack_update_save)
        self.assertNotEqual(child_mtime_after_parent_noop_save, child_mtime_after_parent_rack_update_save)

        #
        # If the parent site updates, the child mtimes should update
        location = Location.objects.create(
            name="New Site 2", status=self.device_status, location_type=self.location_type_3
        )
        parent_device.location = location
        parent_device.save()

        parent_child_mtime_after_parent_site_update_save = Device.objects.get(name="Parent-Child Device 1").last_updated
        child_mtime_after_parent_site_update_save = Device.objects.get(name="Child Device 2").last_updated

        self.assertNotEqual(
            parent_child_mtime_after_parent_rack_update_save, parent_child_mtime_after_parent_site_update_save
        )
        self.assertNotEqual(child_mtime_after_parent_rack_update_save, child_mtime_after_parent_site_update_save)

    def test_cluster_queries(self):
        with self.subTest("Assert filtering and excluding `cluster`"):
            self.assertQuerySetEqualAndNotEmpty(
                Device.objects.filter(cluster=self.cluster),
                Device.objects.filter(clusters__in=[self.cluster]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Device.objects.exclude(cluster=self.cluster),
                Device.objects.exclude(clusters__in=[self.cluster]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Device.objects.filter(cluster__in=[self.cluster]),
                Device.objects.filter(clusters__in=[self.cluster]),
            )
            self.assertQuerySetEqualAndNotEmpty(
                Device.objects.exclude(cluster__in=[self.cluster]),
                Device.objects.exclude(clusters__in=[self.cluster]),
            )

        # We use `assertQuerySetEqualAndNotEmpty` for test validation. Including a nullable field could lead
        # to flaky tests where querysets might return None, causing tests to fail. Therefore, we select
        # fields that consistently contain values to ensure reliable filtering.
        query_params = ["name", "cluster_type", "location"]

        for field_name in query_params:
            with self.subTest(f"Assert cluster__{field_name} query."):
                value = getattr(self.cluster, field_name)
                self.assertQuerySetEqualAndNotEmpty(
                    Device.objects.filter(**{f"cluster__{field_name}": value}),
                    Device.objects.filter(**{f"clusters__{field_name}": value}),
                )
                self.assertQuerySetEqualAndNotEmpty(
                    Device.objects.exclude(**{f"cluster__{field_name}": value}),
                    Device.objects.exclude(**{f"clusters__{field_name}": value}),
                )

    def test_create_two_level_hierarchy(self):
        """Test creating a two-level hierarchy: Parent → Child."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Hierarchy Rack 1", location=self.location_3, status=rack_status, u_height=42)
        parent_device = Device.objects.create(
            name="Hierarchy Parent 1",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        parent_device_bay = DeviceBay.objects.create(device=parent_device, name="Bay1")

        child_device = Device.objects.create(
            name="Hierarchy Child 1",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay.installed_device = child_device
        parent_device_bay.validated_save()

        parent_device.save()
        child_device.refresh_from_db()

        self.assertEqual(parent_device_bay, child_device.parent_bay)
        self.assertIsNone(child_device.position)
        self.assertEqual(parent_device.location, child_device.location)
        self.assertEqual(parent_device.rack, child_device.rack)

    def test_create_three_level_hierarchy(self):
        """Test creating a three-level hierarchy: Parent → Parent-Child → Child."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Hierarchy Rack 2", location=self.location_3, status=rack_status, u_height=42)
        parent_device = Device.objects.create(
            name="Hierarchy Parent 2",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        parent_device_bay = DeviceBay.objects.create(device=parent_device, name="Bay1")

        parent_child_device = Device.objects.create(
            name="Hierarchy Parent-Child 1",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay.installed_device = parent_child_device
        parent_device_bay.validated_save()
        parent_child_device_bay = DeviceBay.objects.create(device=parent_child_device, name="BayA")

        child_device = Device.objects.create(
            name="Hierarchy Child 2",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_child_device_bay.installed_device = child_device
        parent_child_device_bay.validated_save()

        parent_device.save()
        parent_child_device.refresh_from_db()
        child_device.refresh_from_db()

        self.assertEqual(parent_device_bay, parent_child_device.parent_bay)
        self.assertEqual(parent_child_device_bay, child_device.parent_bay)
        self.assertIsNone(parent_child_device.position)
        self.assertIsNone(child_device.position)
        self.assertEqual(parent_device.location, parent_child_device.location)
        self.assertEqual(parent_device.location, child_device.location)
        self.assertEqual(parent_device.rack, parent_child_device.rack)
        self.assertEqual(parent_device.rack, child_device.rack)

    def test_create_four_level_hierarchy(self):
        """Test creating maximum nesting depth (4 levels)."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Hierarchy Rack 3", location=self.location_3, status=rack_status, u_height=42)
        level1_device = Device.objects.create(
            name="Hierarchy Level1",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        level1_device_bay = DeviceBay.objects.create(device=level1_device, name="Bay1")

        level2_device = Device.objects.create(
            name="Hierarchy Level2",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=level1_device.location,
            rack=level1_device.rack,
        )
        level1_device_bay.installed_device = level2_device
        level1_device_bay.validated_save()
        level2_device_bay = DeviceBay.objects.create(device=level2_device, name="Bay2")

        level3_device = Device.objects.create(
            name="Hierarchy Level3",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=level1_device.location,
            rack=level1_device.rack,
        )
        level2_device_bay.installed_device = level3_device
        level2_device_bay.validated_save()
        level3_device_bay = DeviceBay.objects.create(device=level3_device, name="Bay3")

        level4_device = Device.objects.create(
            name="Hierarchy Level4",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=level1_device.location,
            rack=level1_device.rack,
        )
        level3_device_bay.installed_device = level4_device
        level3_device_bay.validated_save()

        level1_device.save()
        level2_device.refresh_from_db()
        level3_device.refresh_from_db()
        level4_device.refresh_from_db()

        self.assertEqual(level3_device_bay, level4_device.parent_bay)
        self.assertEqual(level2_device_bay, level3_device.parent_bay)
        self.assertEqual(level1_device_bay, level2_device.parent_bay)

    def test_multi_level_cascade_updates_descendants(self):
        """Test multi-level cascade updates descendants by field."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Cascade Rack 5", location=self.location_3, status=rack_status, u_height=42)
        parent_device = Device.objects.create(
            name="Cascade Parent 4",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        parent_device_bay = DeviceBay.objects.create(device=parent_device, name="Bay1")

        parent_child = Device.objects.create(
            name="Cascade Parent-Child 3",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay.installed_device = parent_child
        parent_device_bay.validated_save()
        parent_child_bay = DeviceBay.objects.create(device=parent_child, name="Bay2")

        child = Device.objects.create(
            name="Cascade Child 4",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_child_bay.installed_device = child
        parent_child_bay.validated_save()

        new_location = Location.objects.create(
            name="Cascade Location 4",
            location_type=self.location_type_3,
            status=self.device_status,
        )
        new_rack = Rack.objects.create(name="Cascade Rack 6", location=self.location_3, u_height=42, status=rack_status)

        for field_name, new_value in (("location", new_location), ("rack", new_rack)):
            with self.subTest(field_name=field_name):
                setattr(parent_device, field_name, new_value)
                if field_name == "rack":
                    parent_device.position = 2
                parent_device.save()

                parent_child.refresh_from_db()
                child.refresh_from_db()

                self.assertEqual(getattr(parent_child, field_name), new_value)
                self.assertEqual(getattr(child, field_name), new_value)

    def test_all_nested_devices_single_level(self):
        """Test all_nested_devices query with single-level children."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Nested Rack 1", location=self.location_3, status=rack_status, u_height=42)
        parent_device = Device.objects.create(
            name="Nested Parent 1",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        parent_device_bay1 = DeviceBay.objects.create(device=parent_device, name="Bay1")
        parent_device_bay2 = DeviceBay.objects.create(device=parent_device, name="Bay2")

        child_device1 = Device.objects.create(
            name="Nested Child 1",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay1.installed_device = child_device1
        parent_device_bay1.validated_save()

        child_device2 = Device.objects.create(
            name="Nested Child 2",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay2.installed_device = child_device2
        parent_device_bay2.validated_save()

        nested = parent_device.all_nested_devices
        self.assertEqual(nested.count(), 2)
        self.assertIn(child_device1, nested)
        self.assertIn(child_device2, nested)

    def test_all_nested_devices_multi_level(self):
        """Test all_nested_devices query with multi-level nesting."""
        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Nested Rack 2", location=self.location_3, status=rack_status, u_height=42)
        parent_device = Device.objects.create(
            name="Nested Parent 2",
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            location=self.location_3,
            rack=rack,
            position=1,
            face=DeviceFaceChoices.FACE_FRONT,
        )
        parent_device_bay = DeviceBay.objects.create(device=parent_device, name="Bay1")

        parent_child_device = Device.objects.create(
            name="Nested Parent-Child 1",
            device_type=self.parent_child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_device_bay.installed_device = parent_child_device
        parent_device_bay.validated_save()
        parent_child_device_bay = DeviceBay.objects.create(device=parent_child_device, name="Bay2")

        child_device = Device.objects.create(
            name="Nested Child 3",
            device_type=self.child_devicetype,
            role=self.device_role,
            status=self.device_status,
            location=parent_device.location,
            rack=parent_device.rack,
        )
        parent_child_device_bay.installed_device = child_device
        parent_child_device_bay.validated_save()

        nested_devices = parent_device.all_nested_devices
        self.assertEqual(nested_devices.count(), 2)
        self.assertIn(parent_child_device, nested_devices)
        self.assertIn(child_device, nested_devices)

    def test_device_get_cables(self):
        """Test Device.get_cables() returns the Cables connected to the device's components."""
        interface_status = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        peer_device = Device.objects.create(
            location=self.location_3,
            device_type=self.device_type,
            role=self.device_role,
            status=self.device_status,
            name="Cable Peer Device",
        )
        cables = []
        for i in range(2):
            local_interface = Interface.objects.create(
                device=self.device,
                name=f"eth{i}",
                status=interface_status,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
            peer_interface = Interface.objects.create(
                device=peer_device,
                name=f"eth{i}",
                status=interface_status,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
            cable = Cable(status=cable_status)
            cable.validated_save()
            cable.add_termination(local_interface, "A")
            cable.add_termination(peer_interface, "B")
            cables.append(cable)
        Interface.objects.create(
            device=self.device,
            name="eth-uncabled",
            status=interface_status,
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
        )

        self.assertQuerysetEqualAndNotEmpty(self.device.get_cables(), cables, ordered=False)
        self.assertEqual(set(self.device.get_cables(pk_list=True)), {cable.pk for cable in cables})


class DeviceBayTestCase(ModelTestCases.BaseModelTestCase):
    model = DeviceBay

    def setUp(self):
        self.parent_devices = Device.objects.filter(device_type__subdevice_role=SubdeviceRoleChoices.ROLE_PARENT)
        devicetype = DeviceType.objects.create(
            manufacturer=self.parent_devices[0].device_type.manufacturer,
            model="TestDeviceType1",
            u_height=0,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )
        self.parent_child_devicetype = DeviceType.objects.create(
            manufacturer=self.parent_devices[0].device_type.manufacturer,
            model="TestDeviceTypeParentChild",
            u_height=0,
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD,
        )
        child_device = Device.objects.create(
            device_type=devicetype,
            role=self.parent_devices[0].role,
            name="TestDevice1",
            status=self.parent_devices[0].status,
            location=self.parent_devices[0].location,
        )
        DeviceBay.objects.create(device=self.parent_devices[0], name="Device Bay 1", installed_device=child_device)

    def test_assigning_installed_device_rejects_parent_role(self):
        parent_server = Device.objects.filter(device_type__subdevice_role=SubdeviceRoleChoices.ROLE_PARENT).last()
        bay = DeviceBay(device=self.parent_devices[1], name="Device Bay Err", installed_device=parent_server)
        with self.assertRaises(ValidationError) as err:
            bay.validated_save()
        self.assertIn(
            f'Cannot install device "{parent_server}"; device-type "{parent_server.device_type}" subdevice_role is not "child" or "parent-child".',
            str(err.exception),
        )

    def test_assigning_installed_device_allows_child_roles(self):
        for role in (SubdeviceRoleChoices.ROLE_CHILD, SubdeviceRoleChoices.ROLE_PARENT_CHILD):
            with self.subTest(role=role):
                device_type = DeviceType.objects.create(
                    manufacturer=self.parent_devices[0].device_type.manufacturer,
                    model=f"TestDeviceType-{role}",
                    u_height=0,
                    subdevice_role=role,
                )
                child_device = Device.objects.create(
                    device_type=device_type,
                    role=self.parent_devices[0].role,
                    name=f"TestDevice-{role}",
                    status=self.parent_devices[0].status,
                    location=self.parent_devices[0].location,
                )
                bay = DeviceBay(
                    device=self.parent_devices[1], name=f"Device Bay OK {role}", installed_device=child_device
                )
                bay.validated_save()

    def test_devicetype_requires_removing_device_bay_templates(self):
        """Ensure device bay templates must be removed before declassifying a parent device type."""
        for role in (SubdeviceRoleChoices.ROLE_PARENT, SubdeviceRoleChoices.ROLE_PARENT_CHILD):
            with self.subTest(role=role):
                parent_device_type = DeviceType.objects.create(
                    manufacturer=self.parent_devices[0].device_type.manufacturer,
                    model=f"TestDeviceTypeTemplateCheck-{role}",
                    u_height=0,
                    subdevice_role=role,
                )
                DeviceBayTemplate.objects.create(device_type=parent_device_type, name="Device Bay Template 1")

                parent_device_type.subdevice_role = SubdeviceRoleChoices.ROLE_CHILD
                with self.assertRaises(ValidationError) as err:
                    parent_device_type.full_clean()
                self.assertIn(
                    "Must delete all device bay templates associated with this device type before declassifying it as a parent device.",
                    str(err.exception),
                )

    def test_devicetype_child_role_requires_zero_u_height(self):
        """Ensure child device types must be 0U."""
        for role in (SubdeviceRoleChoices.ROLE_CHILD, SubdeviceRoleChoices.ROLE_PARENT_CHILD):
            with self.subTest(role=role):
                child_device_type = DeviceType.objects.create(
                    manufacturer=self.parent_devices[0].device_type.manufacturer,
                    model=f"TestDeviceTypeUHeightCheck-{role}",
                    u_height=1,
                    subdevice_role=role,
                )
                with self.assertRaises(ValidationError) as err:
                    child_device_type.full_clean()
                self.assertIn("Child device types must be 0U.", str(err.exception))

    def test_cannot_create_self_referential_parent_bay(self):
        """Test that a device bay cannot install its own device."""
        device = Device.objects.create(
            name="DeviceBay Loop 1",
            device_type=self.parent_child_devicetype,
            role=self.parent_devices[0].role,
            status=self.parent_devices[0].status,
            location=self.parent_devices[0].location,
        )
        device_bay = DeviceBay.objects.create(device=device, name="Bay1")
        device_bay.installed_device = device
        with self.assertRaises(ValidationError) as err:
            device_bay.validated_save()
        self.assertIn("Cannot install a device into itself.", str(err.exception))

    def test_cannot_create_circular_reference(self):
        """Test that circular references via device bays are prevented."""
        role = self.parent_devices[0].role
        status = self.parent_devices[0].status
        location = self.parent_devices[0].location

        devices = [
            Device.objects.create(
                name=f"DeviceBay Loop {index}",
                device_type=self.parent_child_devicetype,
                role=role,
                status=status,
                location=location,
            )
            for index in range(2, 5)
        ]

        bays = [DeviceBay.objects.create(device=device, name=f"Bay{index}") for index, device in enumerate(devices, 1)]
        bays[0].installed_device = devices[1]
        bays[0].validated_save()

        # 2-node loop: device1 -> device2 -> device1
        with self.subTest(node_count=2):
            bays[1].installed_device = devices[0]
            with self.assertRaises(ValidationError) as err:
                bays[1].validated_save()
            self.assertIn(
                "Installing this device would create a loop; it is already an ancestor of this bay's device.",
                str(err.exception),
            )

        bays[1].installed_device = devices[2]
        bays[1].validated_save()

        # 3-node loop: device1 -> device2 -> device3 -> device1
        with self.subTest(node_count=3):
            bays[2].installed_device = devices[0]
            with self.assertRaises(ValidationError) as err:
                bays[2].validated_save()
            self.assertIn(
                "Installing this device would create a loop; it is already an ancestor of this bay's device.",
                str(err.exception),
            )


class DeviceBayTemplateTestCase(ModelTestCases.BaseModelTestCase):
    model = DeviceBayTemplate

    @classmethod
    def setUpTestData(cls):
        parent_device_type = DeviceType.objects.filter(subdevice_role=SubdeviceRoleChoices.ROLE_PARENT).first()
        DeviceBayTemplate.objects.create(device_type=parent_device_type, name="Device Bay Template Base")

    def test_clean_rejects_non_parent_role(self):
        """Ensure non-parent device types cannot have device bay templates."""
        devicetype = DeviceType.objects.create(
            manufacturer=Manufacturer.objects.first(),
            model="TestDeviceBayTemplateChild",
            u_height=0,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )
        template = DeviceBayTemplate(device_type=devicetype, name="Device Bay Template Err")
        with self.assertRaises(ValidationError) as err:
            template.full_clean()
        self.assertIn(
            f'Subdevice role of device type ({devicetype}) must be set to "parent" or "parent-child" to allow device bays.',
            str(err.exception),
        )

    def test_clean_allows_parent_roles(self):
        """Ensure parent and parent-child device types can have device bay templates."""
        for role in (SubdeviceRoleChoices.ROLE_PARENT, SubdeviceRoleChoices.ROLE_PARENT_CHILD):
            with self.subTest(role=role):
                devicetype = DeviceType.objects.create(
                    manufacturer=Manufacturer.objects.first(),
                    model=f"TestDeviceBayTemplateParent-{role}",
                    u_height=0,
                    subdevice_role=role,
                )
                template = DeviceBayTemplate(device_type=devicetype, name="Device Bay Template OK")
                template.full_clean()


class DeviceTypeTestCase(ModelTestCases.BaseModelTestCase):
    model = DeviceType

    @classmethod
    def setUpTestData(cls):
        cls.manufacturer = Manufacturer.objects.first()

    def test_depth_and_weight_require_unit(self):
        """A depth or weight set without a unit is rejected."""
        for field, value in (("depth", 600), ("weight", Decimal("12.50"))):
            with self.subTest(field=field):
                device_type = DeviceType(manufacturer=self.manufacturer, model=f"No {field} unit", **{field: value})
                with self.assertRaises(ValidationError) as cm:
                    device_type.full_clean()
                self.assertIn(f"{field}_unit", cm.exception.message_dict)

    def test_unit_without_value_is_cleared(self):
        """A depth or weight unit set without a value is discarded."""
        device_type = DeviceType(
            manufacturer=self.manufacturer,
            model="Units only",
            depth_unit=RackDimensionUnitChoices.UNIT_INCH,
            weight_unit=WeightUnitChoices.UNIT_POUND,
        )
        device_type.validated_save()
        self.assertEqual(device_type.depth_unit, "")
        self.assertEqual(device_type.weight_unit, "")

    def test_float_weight_is_accepted(self):
        """A weight assigned as a float, as when loaded from YAML or JSON, is stored as the equivalent decimal."""
        device_type = DeviceType(
            manufacturer=self.manufacturer,
            model="Float weight",
            weight=33.33,
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        device_type.validated_save()
        device_type.refresh_from_db()
        self.assertEqual(device_type.weight, Decimal("33.33"))

    def test_to_yaml_depth_and_weight(self):
        """The devicetype-library YAML export includes the depth and weight with their units when they are set."""
        device_type = DeviceType.objects.create(
            manufacturer=self.manufacturer,
            model="Weighed",
            depth=600,
            depth_unit=RackDimensionUnitChoices.UNIT_MILLIMETER,
            weight=Decimal("12.50"),
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        data = yaml.safe_load(device_type.to_yaml())
        self.assertEqual(data["depth"], 600)
        self.assertEqual(data["depth_unit"], RackDimensionUnitChoices.UNIT_MILLIMETER)
        self.assertEqual(data["weight"], 12.5)
        self.assertEqual(data["weight_unit"], WeightUnitChoices.UNIT_KILOGRAM)

        device_type.depth = None
        device_type.weight = None
        device_type.validated_save()
        data = yaml.safe_load(device_type.to_yaml())
        for key in ("depth", "depth_unit", "weight", "weight_unit"):
            self.assertNotIn(key, data)


class DeviceTypeToSoftwareImageFileTestCase(ModelTestCases.BaseModelTestCase):
    model = DeviceTypeToSoftwareImageFile

    def test_get_docs_url(self):
        """No docs for this through table model."""


class CableTypeTestCase(ModelTestCases.BaseModelTestCase):
    model = CableType

    def test_derived_properties(self):
        breakout = CableType(
            name="Test 1-to-4",
            a_connectors=1,
            b_connectors=4,
            total_lanes=8,
            strands_per_lane=2,
        )
        self.assertEqual(breakout.a_positions, 8)
        self.assertEqual(breakout.b_positions, 2)
        self.assertEqual(breakout.total_strands, 16)
        self.assertTrue(breakout.is_breakout)

        straight = CableType(
            name="Test straight",
            a_connectors=2,
            b_connectors=2,
            total_lanes=4,
            strands_per_lane=1,
        )
        self.assertEqual(straight.a_positions, 2)
        self.assertEqual(straight.b_positions, 2)
        self.assertEqual(straight.total_strands, 4)
        self.assertFalse(straight.is_breakout)

    def test_positions_with_zero_connectors(self):
        """Guard against ZeroDivisionError when connector counts are zero (e.g. unsaved instance)."""
        breakout = CableType(a_connectors=0, b_connectors=0, total_lanes=4)
        self.assertEqual(breakout.a_positions, 0)
        self.assertEqual(breakout.b_positions, 0)

    def test_clean_wrong_direction(self):
        """a_connectors must not exceed b_connectors."""
        breakout = CableType(
            name="Wrong direction",
            a_connectors=4,
            b_connectors=1,
            total_lanes=4,
        )
        with self.assertRaisesRegex(ValidationError, "Wrong breakout direction"):
            breakout.clean()

    def test_clean_total_lanes_not_divisible_by_a(self):
        breakout = CableType(
            name="Bad a divisor",
            a_connectors=3,
            b_connectors=4,
            total_lanes=8,
        )
        with self.assertRaisesRegex(ValidationError, "evenly divisible by a_connectors"):
            breakout.clean()

    def test_clean_total_lanes_not_divisible_by_b(self):
        breakout = CableType(
            name="Bad b divisor",
            a_connectors=2,
            b_connectors=6,
            total_lanes=8,
        )
        with self.assertRaisesRegex(ValidationError, "evenly divisible by b_connectors"):
            breakout.clean()

    def test_clean_autogenerates_mapping_when_missing(self):
        breakout = CableType(
            name="Auto map",
            a_connectors=1,
            b_connectors=2,
            total_lanes=4,
            mapping=None,
        )
        breakout.clean()
        self.assertEqual(len(breakout.mapping), 4)
        self.assertEqual(
            breakout.mapping, generate_cable_breakout_mapping(a_connectors=1, b_connectors=2, total_lanes=4)
        )

    def test_validate_mapping_not_a_list(self):
        breakout = CableType(
            name="Bad mapping type",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping={"not": "a list"},
        )
        with self.assertRaisesRegex(ValidationError, "Mapping must be a JSON array"):
            breakout.clean()

    def test_validate_mapping_wrong_length(self):
        breakout = CableType(
            name="Bad mapping length",
            a_connectors=1,
            b_connectors=1,
            total_lanes=2,
            mapping=[{"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1}],
        )
        with self.assertRaisesRegex(ValidationError, "Expected 2 lane definitions, but got 1"):
            breakout.clean()

    def test_validate_mapping_entry_not_dict(self):
        breakout = CableType(
            name="Bad entry type",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping=["not a dict"],
        )
        with self.assertRaisesRegex(ValidationError, "Entry 0 must be a JSON object"):
            breakout.clean()

    def test_validate_mapping_missing_keys(self):
        breakout = CableType(
            name="Missing keys",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping=[{"a_connector": 1, "a_position": 1}],
        )
        with self.assertRaisesRegex(ValidationError, "missing required keys.*b_connector, b_position"):
            breakout.clean()

    def test_validate_mapping_unknown_keys(self):
        breakout = CableType(
            name="Unknown keys",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping=[
                {
                    "a_connector": 1,
                    "a_position": 1,
                    "b_connector": 1,
                    "b_position": 1,
                    "bogus": "value",
                }
            ],
        )
        with self.assertRaisesRegex(ValidationError, "unknown keys: bogus"):
            breakout.clean()

    def test_validate_mapping_non_integer_value(self):
        breakout = CableType(
            name="Non-int",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping=[{"a_connector": "1", "a_position": 1, "b_connector": 1, "b_position": 1}],
        )
        with self.assertRaisesRegex(ValidationError, "key 'a_connector' must be a positive integer"):
            breakout.clean()

    def test_validate_mapping_out_of_range(self):
        cases = [
            ({"a_connector": 2, "a_position": 1, "b_connector": 1, "b_position": 1}, "a_connector 2 out of range"),
            ({"a_connector": 1, "a_position": 3, "b_connector": 1, "b_position": 1}, "a_position 3 out of range"),
            ({"a_connector": 1, "a_position": 1, "b_connector": 2, "b_position": 1}, "b_connector 2 out of range"),
            ({"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 3}, "b_position 3 out of range"),
        ]
        for entry, expected_message in cases:
            with self.subTest(expected_message=expected_message):
                # Pad mapping to the expected size so validate_mapping reaches the range checks.
                mapping = [
                    entry,
                    {"a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 2},
                ]
                breakout = CableType(
                    name=f"OOR {expected_message}",
                    a_connectors=1,
                    b_connectors=1,
                    total_lanes=2,
                    mapping=mapping,
                )
                with self.assertRaisesRegex(ValidationError, expected_message):
                    breakout.clean()

    def test_validate_mapping_duplicate_a_pair(self):
        breakout = CableType(
            name="Dup A",
            a_connectors=1,
            b_connectors=1,
            total_lanes=2,
            mapping=[
                {"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1},
                {"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 2},
            ],
        )
        with self.assertRaisesRegex(ValidationError, r"Duplicate A-side .*: \(1, 1\)"):
            breakout.clean()

    def test_validate_mapping_duplicate_b_pair(self):
        breakout = CableType(
            name="Dup B",
            a_connectors=1,
            b_connectors=1,
            total_lanes=2,
            mapping=[
                {"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1},
                {"a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 1},
            ],
        )
        with self.assertRaisesRegex(ValidationError, r"Duplicate B-side .*: \(1, 1\)"):
            breakout.clean()

    def test_validate_mapping_non_string_label(self):
        breakout = CableType(
            name="Non-string label",
            a_connectors=1,
            b_connectors=1,
            total_lanes=1,
            mapping=[{"label": 1, "a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1}],
        )
        with self.assertRaisesRegex(ValidationError, "Label 1 must be a string"):
            breakout.clean()

    def test_validate_mapping_duplicate_label(self):
        breakout = CableType(
            name="Dup label",
            a_connectors=1,
            b_connectors=1,
            total_lanes=2,
            mapping=[
                {"label": "same", "a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1},
                {"label": "same", "a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 2},
            ],
        )
        with self.assertRaisesRegex(ValidationError, "Duplicate label: same"):
            breakout.clean()

    def test_validate_mapping_assigns_default_label(self):
        mapping = [
            {"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1},
            {"a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 2},
        ]
        breakout = CableType(
            name="Default labels",
            a_connectors=1,
            b_connectors=1,
            total_lanes=2,
            mapping=mapping,
        )
        breakout.clean()
        # validate_mapping fills in missing labels (using the entry index as string).
        self.assertEqual(breakout.mapping[0]["label"], "0")
        self.assertEqual(breakout.mapping[1]["label"], "1")

    def test_autogenerate_mapping_does_nothing_on_invalid_data_bypassing_clean(self):
        breakout = CableType(
            name="Wrong total_lanes",
            a_connectors=3,
            b_connectors=4,
            total_lanes=7,
        )
        breakout.save()
        self.assertFalse(breakout.mapping)
        with self.assertRaises(ValidationError):
            breakout.clean()

    def test_immutable_fields_when_referenced_by_cables(self):
        """Fields defining physical structure may not change once Cables reference this CableType."""
        ct = CableType.objects.create(name="Lock me", a_connectors=1, b_connectors=2, total_lanes=2)
        cable_status = Status.objects.get_for_model(Cable).first()
        Cable.objects.create(status=cable_status, cable_type=ct)

        # Direct ORM save must reject changes to immutable fields.
        ct.a_connectors = 1
        ct.b_connectors = 4
        ct.total_lanes = 4
        ct.mapping = []  # would otherwise regenerate to the 1x4 mapping
        with self.assertRaises(ValidationError) as cm:
            ct.save()
        self.assertIn("b_connectors", cm.exception.message_dict)
        self.assertIn("total_lanes", cm.exception.message_dict)
        self.assertIn("mapping", cm.exception.message_dict)

        # `clean()` (used by validated_save, forms, serializers) must reject the same.
        ct.refresh_from_db()
        ct.strands_per_lane = 4
        with self.assertRaises(ValidationError) as cm:
            ct.clean()
        self.assertIn("strands_per_lane", cm.exception.message_dict)

    def test_mutable_fields_still_editable_when_referenced(self):
        """Metadata/informational fields remain editable even when Cables reference the CableType."""
        ct = CableType.objects.create(name="Edit metadata")
        cable_status = Status.objects.get_for_model(Cable).first()
        Cable.objects.create(status=cable_status, cable_type=ct)

        ct.description = "Updated description"
        ct.part_number = "P/N-123"
        ct.is_shuffle = True
        ct.polarity_method = "straight-through"
        ct.save()  # Should not raise
        ct.refresh_from_db()
        self.assertEqual(ct.description, "Updated description")
        self.assertEqual(ct.part_number, "P/N-123")
        self.assertTrue(ct.is_shuffle)
        self.assertEqual(ct.polarity_method, "straight-through")

    def test_immutable_fields_editable_when_no_cables_reference(self):
        """Without any referencing Cables, the immutable-when-referenced fields are freely editable."""
        ct = CableType.objects.create(name="Free to edit", a_connectors=1, b_connectors=2, total_lanes=2)
        ct.a_connectors = 1
        ct.b_connectors = 4
        ct.total_lanes = 4
        ct.strands_per_lane = 2
        ct.mapping = []
        ct.save()  # Should not raise
        ct.refresh_from_db()
        self.assertEqual(ct.b_connectors, 4)
        self.assertEqual(ct.total_lanes, 4)
        self.assertEqual(ct.strands_per_lane, 2)
        self.assertEqual(len(ct.mapping), 4)  # auto-regenerated

    def test_save_tolerates_stale_instance(self):
        """If the underlying row has been deleted out from under a stale in-memory instance, `save()` still succeeds."""
        ct = CableType.objects.create(name="Stale", a_connectors=1, b_connectors=2, total_lanes=2)
        # Delete the row directly via the queryset, leaving `ct` in-memory with `_state.adding=False`
        # (so `present_in_database` still returns True) but no matching DB row.
        CableType.objects.filter(pk=ct.pk).delete()
        ct.save()  # Should not raise (immutability check hits the `DoesNotExist` branch and skips)
        self.assertTrue(CableType.objects.filter(pk=ct.pk).exists())


class CableTestCase(ModelTestCases.BaseModelTestCase):
    model = Cable

    @classmethod
    def setUpTestData(cls):
        cls.interface_choices = {section[0]: dict(section[1]) for section in InterfaceTypeChoices.CHOICES}

        location = Location.objects.first()
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(
            manufacturer=manufacturer,
            model="Test Device Type 1",
        )
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        cls.user = User.objects.create(username="Test User", is_active=True)
        cls.device1 = Device.objects.create(
            device_type=devicetype,
            role=devicerole,
            name="TestDevice1",
            location=location,
            status=devicestatus,
        )
        cls.device2 = Device.objects.create(
            device_type=devicetype,
            role=devicerole,
            name="TestDevice2",
            location=location,
            status=devicestatus,
        )
        interfacestatus = Status.objects.get_for_model(Interface).first()
        cls.interface1 = Interface.objects.create(device=cls.device1, name="eth0", status=interfacestatus)
        cls.interface2 = Interface.objects.create(device=cls.device2, name="eth0", status=interfacestatus)
        cls.interface3 = Interface.objects.create(device=cls.device2, name="eth1", status=interfacestatus)
        cls.status = Status.objects.get_for_model(Cable).get(name="Connected")
        cls.cable = Cable(
            termination_a=cls.interface1,
            termination_b=cls.interface2,
            status=cls.status,
        )
        cls.cable.save()

        cls.power_port1 = PowerPort.objects.create(device=cls.device2, name="psu1")
        cls.patch_panel = Device.objects.create(
            device_type=devicetype,
            role=devicerole,
            name="TestPatchPanel",
            location=location,
            status=devicestatus,
        )
        cls.rear_port1 = RearPort.objects.create(device=cls.patch_panel, name="RP1", type="8p8c")
        cls.front_port1 = FrontPort.objects.create(
            device=cls.patch_panel,
            name="FP1",
            type="8p8c",
            rear_port=cls.rear_port1,
            rear_port_position=1,
        )
        cls.rear_port2 = RearPort.objects.create(device=cls.patch_panel, name="RP2", type="8p8c", positions=2)
        cls.front_port2 = FrontPort.objects.create(
            device=cls.patch_panel,
            name="FP2",
            type="8p8c",
            rear_port=cls.rear_port2,
            rear_port_position=1,
        )
        cls.rear_port3 = RearPort.objects.create(device=cls.patch_panel, name="RP3", type="8p8c", positions=3)
        cls.front_port3 = FrontPort.objects.create(
            device=cls.patch_panel,
            name="FP3",
            type="8p8c",
            rear_port=cls.rear_port3,
            rear_port_position=1,
        )
        cls.rear_port4 = RearPort.objects.create(device=cls.patch_panel, name="RP4", type="8p8c", positions=3)
        cls.front_port4 = FrontPort.objects.create(
            device=cls.patch_panel,
            name="FP4",
            type="8p8c",
            rear_port=cls.rear_port4,
            rear_port_position=1,
        )
        cls.provider = Provider.objects.first()
        provider_network = ProviderNetwork.objects.create(name="Provider Network 1", provider=cls.provider)
        cls.circuittype = CircuitType.objects.first()
        circuit_status = Status.objects.get_for_model(Circuit).first()
        cls.circuit1 = Circuit.objects.create(
            provider=cls.provider, circuit_type=cls.circuittype, cid="1", status=circuit_status
        )
        cls.circuit2 = Circuit.objects.create(
            provider=cls.provider, circuit_type=cls.circuittype, cid="2", status=circuit_status
        )
        cls.circuittermination1 = CircuitTermination.objects.create(
            circuit=cls.circuit1, location=location, term_side="A"
        )
        cls.circuittermination2 = CircuitTermination.objects.create(
            circuit=cls.circuit1, location=location, term_side="Z"
        )
        cls.circuittermination3 = CircuitTermination.objects.create(
            circuit=cls.circuit2, provider_network=provider_network, term_side="Z"
        )

    def test_cable_creation(self):
        """
        When a new Cable is created, each termination should resolve its peer via the CableToCableTermination table.
        """
        interface1 = Interface.objects.get(pk=self.interface1.pk)
        interface2 = Interface.objects.get(pk=self.interface2.pk)
        self.assertEqual(self.cable.termination_a, interface1)
        self.assertEqual(interface1.get_cable_peer(), interface2)
        self.assertEqual(interface1.get_cable_peers(), [interface2])
        self.assertEqual(self.cable.termination_b, interface2)
        self.assertEqual(interface2.get_cable_peer(), interface1)
        self.assertEqual(interface2.get_cable_peers(), [interface1])
        # Behaviors of a non-breakout cable:
        self.assertEqual(1, self.cable.total_lanes)
        self.assertEqual(1, self.cable.connected_lanes)
        self.assertEqual("", self.cable.get_mapping_diagram_svg())
        self.assertEqual(
            [
                CableLane(
                    lane=1,
                    label=None,
                    a_connector=1,
                    a_position=1,
                    b_connector=1,
                    b_position=1,
                    a_termination=interface1,
                    b_termination=interface2,
                ),
            ],
            self.cable.get_lanes(),
        )

    def test_termination_backward_compat_properties(self):
        """
        Test property getters/setters for `termination_[ab]`, `termination_[ab]_type`, and `termination_[ab]_id`.

        These resolve through the CableToCableTermination join table once endpoints exist, and fall back to the
        `_initial_*` cache before save.
        """
        interface_ct = ContentType.objects.get_for_model(Interface)
        rear_port_ct = ContentType.objects.get_for_model(RearPort)

        # Getters on a saved cable resolve through the first endpoint on each side.
        self.assertEqual(self.cable.termination_a_type, interface_ct)
        self.assertEqual(self.cable.termination_a_type_id, interface_ct.pk)
        self.assertEqual(self.cable.termination_a_id, self.interface1.pk)
        self.assertEqual(self.cable.termination_b_type, interface_ct)
        self.assertEqual(self.cable.termination_b_type_id, interface_ct.pk)
        self.assertEqual(self.cable.termination_b_id, self.interface2.pk)

        def assert_round_trip(cable):
            """Save `cable` and confirm join rows + post-save getter resolution; then tear down."""
            cable.save()
            try:
                rows = list(CableToCableTermination.objects.filter(cable=cable).order_by("cable_end"))
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0].cable_end, "A")
                self.assertEqual(rows[0].termination, self.interface3)
                self.assertEqual(rows[1].cable_end, "B")
                self.assertEqual(rows[1].termination, self.rear_port1)
                # Re-fetch so we're reading through the join table, not any cached `_initial_*`.
                refetched = Cable.objects.get(pk=cable.pk)
                self.assertEqual(refetched.termination_a, self.interface3)
                self.assertEqual(refetched.termination_a_type, interface_ct)
                self.assertEqual(refetched.termination_a_id, self.interface3.pk)
                self.assertEqual(refetched.termination_b, self.rear_port1)
                self.assertEqual(refetched.termination_b_type, rear_port_ct)
                self.assertEqual(refetched.termination_b_id, self.rear_port1.pk)
            finally:
                # `interface3` + `rear_port1` are reused across variants; clear the cable so the
                # next save can claim them again.
                cable.delete()

        # Variant 1: legacy object-form kwargs flowing into `_initial_termination_[ab]`.
        via_objects = Cable(termination_a=self.interface3, termination_b=self.rear_port1, status=self.status)
        self.assertEqual(via_objects.termination_a, self.interface3)
        self.assertEqual(via_objects.termination_b, self.rear_port1)
        assert_round_trip(via_objects)

        # Variant 2: serializer-style type/id kwargs flowing into `_initial_termination_[ab]_[type|id]`.
        via_type_id = Cable(
            termination_a_type=interface_ct,
            termination_a_id=self.interface3.pk,
            termination_b_type=rear_port_ct,
            termination_b_id=self.rear_port1.pk,
            status=self.status,
        )
        self.assertEqual(via_type_id.termination_a_type, interface_ct)
        self.assertEqual(via_type_id.termination_a_id, self.interface3.pk)
        self.assertEqual(via_type_id.termination_b_type, rear_port_ct)
        self.assertEqual(via_type_id.termination_b_id, self.rear_port1.pk)
        assert_round_trip(via_type_id)

        # Variant 3a: direct attribute assignment via the object-form `@*.setter` decorators.
        via_object_setters = Cable(status=self.status)
        via_object_setters.termination_a = self.interface3
        via_object_setters.termination_b = self.rear_port1
        self.assertEqual(via_object_setters.termination_a, self.interface3)
        self.assertEqual(via_object_setters.termination_b, self.rear_port1)
        assert_round_trip(via_object_setters)

        # Variant 3b: direct attribute assignment via the type/id `@*.setter` decorators.
        via_type_id_setters = Cable(status=self.status)
        via_type_id_setters.termination_a_type = interface_ct
        via_type_id_setters.termination_a_id = self.interface3.pk
        via_type_id_setters.termination_b_type = rear_port_ct
        via_type_id_setters.termination_b_id = self.rear_port1.pk
        self.assertEqual(via_type_id_setters.termination_a_type, interface_ct)
        self.assertEqual(via_type_id_setters.termination_a_id, self.interface3.pk)
        self.assertEqual(via_type_id_setters.termination_b_type, rear_port_ct)
        self.assertEqual(via_type_id_setters.termination_b_id, self.rear_port1.pk)
        assert_round_trip(via_type_id_setters)

        # Variant 4: `*_type_id` (integer ContentType PK) kwargs -- the Django `<gfk>_id` convention.
        via_type_pk = Cable(
            termination_a_type_id=interface_ct.pk,
            termination_a_id=self.interface3.pk,
            termination_b_type_id=rear_port_ct.pk,
            termination_b_id=self.rear_port1.pk,
            status=self.status,
        )
        # The `*_type_id` getter reports the PK, and `*_type` stays None until save resolves the join rows.
        self.assertEqual(via_type_pk.termination_a_type_id, interface_ct.pk)
        self.assertEqual(via_type_pk.termination_a_id, self.interface3.pk)
        self.assertEqual(via_type_pk.termination_b_type_id, rear_port_ct.pk)
        self.assertEqual(via_type_pk.termination_b_id, self.rear_port1.pk)
        assert_round_trip(via_type_pk)

        # Variant 5: direct attribute assignment via the `*_type_id` setters.
        via_type_pk_setters = Cable(status=self.status)
        via_type_pk_setters.termination_a_type_id = interface_ct.pk
        via_type_pk_setters.termination_a_id = self.interface3.pk
        via_type_pk_setters.termination_b_type_id = rear_port_ct.pk
        via_type_pk_setters.termination_b_id = self.rear_port1.pk
        self.assertEqual(via_type_pk_setters.termination_a_type_id, interface_ct.pk)
        self.assertEqual(via_type_pk_setters.termination_b_type_id, rear_port_ct.pk)
        assert_round_trip(via_type_pk_setters)

    def test_termination_backward_compat_queryset_lookups(self):
        """`Cable.objects` translates legacy `termination_[ab]_type`/`_id` lookups to `terminations__...`."""
        interface_ct = ContentType.objects.get_for_model(Interface)
        power_port_ct = ContentType.objects.get_for_model(PowerPort)

        # type + id form (the shape serializers/Jobs use), on each side.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(
                Cable.objects.get(termination_a_type=interface_ct, termination_a_id=self.interface1.pk),
                self.cable,
            )
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(
                Cable.objects.get(termination_b_type=interface_ct, termination_b_id=self.interface2.pk),
                self.cable,
            )

        # Both ends together (separate joins so A and B don't collide on one row).
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(
                list(
                    Cable.objects.filter(
                        termination_a_type=interface_ct,
                        termination_a_id=self.interface1.pk,
                        termination_b_type=interface_ct,
                        termination_b_id=self.interface2.pk,
                    )
                ),
                [self.cable],
            )

        # `*_type_id` (integer ContentType PK) is accepted as an alternative to `*_type`.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(
                Cable.objects.get(termination_a_type_id=interface_ct.pk, termination_a_id=self.interface1.pk),
                self.cable,
            )
        # `*_type_id` alone (no id) matches any cable whose named side terminates on that type.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(Cable.objects.get(termination_b_type_id=interface_ct.pk), self.cable)
        # A `*_type` and `*_type_id` that agree are accepted; conflicting values raise.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(
                Cable.objects.get(
                    termination_a_type=interface_ct,
                    termination_a_type_id=interface_ct.pk,
                    termination_a_id=self.interface1.pk,
                ),
                self.cable,
            )
        with self.assertRaises(TypeError):
            Cable.objects.filter(termination_a_type=interface_ct, termination_a_type_id=power_port_ct.pk).first()
        # A non-matching `*_type_id` finds nothing.
        with self.assertWarns(DeprecationWarning):
            self.assertFalse(Cable.objects.filter(termination_a_type_id=power_port_ct.pk).exists())

        # Bare id (no type) is matched across every per-type FK.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(Cable.objects.get(termination_a_id=self.interface1.pk), self.cable)

        # Type alone (no id) matches any cable whose named side terminates on that type.
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(Cable.objects.get(termination_a_type=interface_ct), self.cable)
        with self.assertWarns(DeprecationWarning):
            self.assertFalse(Cable.objects.filter(termination_a_type=power_port_ct).exists())

        # Non-matching lookups return nothing.
        with self.assertWarns(DeprecationWarning):
            self.assertFalse(
                Cable.objects.filter(termination_a_type=power_port_ct, termination_a_id=self.power_port1.pk).exists()
            )

        # exclude() drops the matching cable.
        with self.assertWarns(DeprecationWarning):
            self.assertNotIn(
                self.cable,
                Cable.objects.exclude(termination_a_type=interface_ct, termination_a_id=self.interface1.pk),
            )

        # get_or_create: legacy lookup finds the existing cable (no create), and the create branch
        # materializes join rows for a new one.
        with self.assertWarns(DeprecationWarning):
            found, created = Cable.objects.get_or_create(
                termination_a_type=interface_ct,
                termination_a_id=self.interface1.pk,
                termination_b_type=interface_ct,
                termination_b_id=self.interface2.pk,
                defaults={"status": self.status},
            )
        self.assertFalse(created)
        self.assertEqual(found, self.cable)

        rear_port_ct = ContentType.objects.get_for_model(RearPort)
        with self.assertWarns(DeprecationWarning):
            made, created = Cable.objects.get_or_create(
                termination_a_type=interface_ct,
                termination_a_id=self.interface3.pk,
                termination_b_type=rear_port_ct,
                termination_b_id=self.rear_port1.pk,
                defaults={"status": self.status},
            )
        self.assertTrue(created)
        self.assertEqual(made.termination_a, self.interface3)
        self.assertEqual(made.termination_b, self.rear_port1)

    def test_termination_backward_compat_queryset_none_matches_nothing(self):
        """A referenced side with any explicit `None` legacy kwarg matches nothing (old non-nullable columns).

        The kwarg must be popped rather than passed through -- `termination_a_type` / `termination_a_id`
        are no longer real fields, so leaking one to the underlying queryset would raise `FieldError`, and
        dropping it silently would widen `filter()` to every Cable. Instead we mirror the old
        `... IS NULL`-on-a-non-nullable-column behavior: empty result, and `DoesNotExist` from `.get()`.
        A `None` on one key empties the side even alongside a real value on the other key
        (`type IS NULL AND id = <pk>` matched nothing).
        """
        interface_ct = ContentType.objects.get_for_model(Interface)
        self.assertTrue(Cable.objects.exists())  # there is something to (fail to) match
        empty_lookups = (
            {"termination_a_type": None},
            {"termination_a_type_id": None},
            {"termination_a_id": None},
            {"termination_b_id": None},
            {"termination_a_type": None, "termination_a_id": self.interface1.pk},  # None alongside a real id
            {"termination_a_type": interface_ct, "termination_a_id": None},  # None alongside a real type
            {"termination_a_type_id": None, "termination_a_id": self.interface1.pk},  # None type_id alongside real id
        )
        for kwargs in empty_lookups:
            with self.subTest(kwargs=kwargs):
                self.assertFalse(Cable.objects.filter(**kwargs).exists())
                with self.assertRaises(Cable.DoesNotExist):
                    Cable.objects.get(**kwargs)
        # `exclude()` inverts to the full set, matching `exclude(<col> IS NULL)` over non-nullable columns.
        self.assertQuerySetEqual(Cable.objects.exclude(termination_a_type=None), Cable.objects.all())

    def test_cable_deletion(self):
        """
        When a Cable is deleted, the `cable` field on its termination points must be nullified. The str() method
        should still return the PK of the string even after being nullified.
        """
        self.cable.delete()
        self.assertIsNone(self.cable.pk)
        self.assertNotEqual(str(self.cable), "#None")
        interface1 = Interface.objects.get(pk=self.interface1.pk)
        self.assertIsNone(interface1.cable)
        self.assertIsNone(interface1.get_cable_peer())
        self.assertEqual(interface1.get_cable_peers(), [])
        interface2 = Interface.objects.get(pk=self.interface2.pk)
        self.assertIsNone(interface2.cable)
        self.assertIsNone(interface2.get_cable_peer())
        self.assertEqual(interface2.get_cable_peers(), [])

    def test_cabletermination_deletion(self):
        """
        When a CableTermination object is deleted, its CableToCableTermination row is removed but the
        Cable itself survives.
        """

        interface1_pk = self.interface1.pk
        self.interface1.delete()
        cable = Cable.objects.filter(pk=self.cable.pk).first()
        self.assertIsNotNone(cable)
        self.assertFalse(CableToCableTermination.objects.filter(cable=cable, interface_id=interface1_pk).exists())
        # The other end is still attached to the cable
        interface2 = Interface.objects.get(pk=self.interface2.pk)
        self.assertEqual(interface2.cable, cable)

    def test_cable_validates_compatible_types(self):
        """
        The clean method should have a check to ensure only compatible port types can be connected by a cable
        """
        # An interface cannot be connected to a power port
        cable = Cable(termination_a=self.interface1, termination_b=self.power_port1)
        with self.assertRaises(ValidationError):
            cable.clean()

    def test_cable_cannot_have_the_same_terminination_on_both_ends(self):
        """
        A cable cannot be made with the same A and B side terminations
        """
        cable = Cable(termination_a=self.interface1, termination_b=self.interface1)
        with self.assertRaises(ValidationError):
            cable.clean()

    def test_cable_front_port_cannot_connect_to_corresponding_rear_port(self):
        """
        A cable cannot connect a front port to its corresponding rear port
        """
        cable = Cable(termination_a=self.front_port1, termination_b=self.rear_port1)
        with self.assertRaises(ValidationError):
            cable.clean()

    def test_cable_cannot_terminate_to_an_existing_connection(self):
        """
        Either side of a cable cannot be terminated when that side already has a connection
        """
        # Try to create a cable with the same interface terminations
        cable = Cable(termination_a=self.interface2, termination_b=self.interface1)
        with self.assertRaises(ValidationError):
            cable.clean()

    def test_cable_cannot_terminate_to_a_provider_network_circuittermination(self):
        """
        Neither side of a cable can be terminated to a CircuitTermination which is attached to a Provider Network
        """
        cable = Cable(termination_a=self.interface3, termination_b=self.circuittermination3)
        with self.assertRaises(ValidationError):
            cable.clean()

    def test_rearport_connections(self):
        """
        Test various combinations of RearPort connections.
        """
        # Connecting a single-position RearPort to a multi-position RearPort is ok
        Cable(
            termination_a=self.rear_port1,
            termination_b=self.rear_port2,
            status=self.status,
        ).full_clean()

        # Connecting a single-position RearPort to an Interface is ok
        Cable(
            termination_a=self.rear_port1,
            termination_b=self.interface3,
            status=self.status,
        ).full_clean()

        # Connecting a single-position RearPort to a CircuitTermination is ok
        Cable(
            termination_a=self.rear_port1,
            termination_b=self.circuittermination1,
            status=self.status,
        ).full_clean()

        # Connecting a multi-position RearPort to another RearPort with the same number of positions is ok
        Cable(
            termination_a=self.rear_port3,
            termination_b=self.rear_port4,
            status=self.status,
        ).full_clean()

        # Connecting a multi-position RearPort to an Interface is ok
        Cable(
            termination_a=self.rear_port2,
            termination_b=self.interface3,
            status=self.status,
        ).full_clean()

        # Connecting a multi-position RearPort to a CircuitTermination is ok
        Cable(
            termination_a=self.rear_port2,
            termination_b=self.circuittermination1,
            status=self.status,
        ).full_clean()

        # Connecting a two-position RearPort to a three-position RearPort is NOT ok
        with self.assertRaises(
            ValidationError,
            msg="Connecting a 2-position RearPort to a 3-position RearPort should fail",
        ):
            Cable(termination_a=self.rear_port2, termination_b=self.rear_port3).full_clean()

    def test_cable_cannot_terminate_to_a_virtual_interface(self):
        """
        A cable cannot terminate to a virtual interface
        """
        virtual_interface_choices = self.interface_choices["Virtual interfaces"]

        self.cable.delete()
        interface_status = Status.objects.get_for_model(Interface).first()

        for virtual_interface_type in virtual_interface_choices:
            virtual_interface = Interface.objects.create(
                device=self.device1,
                name=f"V-{virtual_interface_type}",
                type=virtual_interface_type,
                status=interface_status,
            )
            with self.assertRaises(
                ValidationError,
                msg=f"Virtual interface type '{virtual_interface_choices[virtual_interface_type]}' should not accept a cable.",
            ) as cm:
                Cable(
                    termination_a=self.interface2,
                    termination_b=virtual_interface,
                ).clean()

            self.assertIn(
                f"Cables cannot be terminated to {virtual_interface_choices[virtual_interface_type]} interfaces",
                str(cm.exception),
            )

    def test_cable_cannot_terminate_to_a_wireless_interface(self):
        """
        A cable cannot terminate to a wireless interface
        """
        wireless_interface_choices = self.interface_choices["Wireless"]

        self.cable.delete()
        interface_status = Status.objects.get_for_model(Interface).first()

        for wireless_interface_type in wireless_interface_choices:
            wireless_interface = Interface.objects.create(
                device=self.device1,
                name=f"W-{wireless_interface_type}",
                type=wireless_interface_type,
                status=interface_status,
            )

            with self.assertRaises(
                ValidationError,
                msg=f"Wireless interface type '{wireless_interface_choices[wireless_interface_type]}' should not accept a cable.",
            ) as cm:
                Cable(termination_a=self.interface2, termination_b=wireless_interface).clean()

            self.assertIn(
                f"Cables cannot be terminated to {wireless_interface_choices[wireless_interface_type]} interfaces",
                str(cm.exception),
            )

    def test_create_cable_with_missing_status_connected(self):
        """Test for https://github.com/nautobot/nautobot/issues/2081"""
        # Delete all cables because some cables has connected status.
        Cable.objects.all().delete()
        connected_status_name = CableStatusChoices.as_dict()[CableStatusChoices.STATUS_CONNECTED]
        Status.objects.get(name=connected_status_name).delete()
        device = Device.objects.first()

        interface_status = Status.objects.get_for_model(Interface).first()
        interfaces = (
            Interface.objects.create(
                device=device,
                name="eth-0",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=device,
                name="eth-1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
        )

        cable = Cable.objects.create(
            termination_a=interfaces[0],
            termination_b=interfaces[1],
            type=CableTypeChoices.TYPE_CAT6,
            status=Status.objects.get_for_model(Cable).first(),
        )

        self.assertTrue(Cable.objects.filter(id=cable.pk).exists())

    def test_deleting_device_with_multiple_types_of_connected_interfaces_successful(self):
        """
        This is a test to make sure that the bug described in https://github.com/nautobot/nautobot/issues/4416 does not occur again.
        We enabled change logging on device.delete() because the bug is derived from constructing
        ObjectChange objects when we are deleting the device and its associated objects.
        """

        Cable.objects.all().delete()
        interface_status = Status.objects.get_for_model(Interface).first()
        Interface.objects.all().update(status=interface_status)
        self.interface4 = Interface.objects.create(device=self.device2, name="eth4", status=interface_status)
        device1_power_ports = [
            PowerPort.objects.create(device=self.device1, name="Power Port 1"),
            PowerPort.objects.create(device=self.device1, name="Power Port 2"),
        ]
        device2_power_outlets = [
            PowerOutlet.objects.create(name="Power Outlet 1", device=self.device2),
            PowerOutlet.objects.create(name="Power Outlet 2", device=self.device2),
        ]

        cable_0 = Cable.objects.create(
            termination_a=self.interface1,
            termination_b=self.interface2,
            length_unit="in",
            length=1,
            status=self.status,
        )
        cable_0.validated_save()
        cable_1 = Cable.objects.create(
            termination_a=self.interface3,
            termination_b=self.interface4,
            length_unit="in",
            length=1,
            status=self.status,
        )
        cable_1.validated_save()
        cable_2 = Cable.objects.create(
            termination_a=device2_power_outlets[0],
            termination_b=device1_power_ports[0],
            length_unit="in",
            length=1,
            status=self.status,
        )
        cable_2.validated_save()
        cable_3 = Cable.objects.create(
            termination_a=device2_power_outlets[1],
            termination_b=device1_power_ports[1],
            length_unit="in",
            length=1,
            status=self.status,
        )
        cable_3.validated_save()

        self.device1.validated_save()
        self.device2.validated_save()

        # Enable change logging
        with context_managers.web_request_context(self.user):
            self.device1.delete()

    def test_multilane_cable_pair_validation_via_cabletocabletermination_clean(self):
        """Per-lane `CableToCableTermination.clean()` catches pair-wise violations on non-primary lanes.

        Constructs a 2x2 cable where lane 1 (interface↔interface) is valid but lane 2 wires a
        FrontPort to its corresponding RearPort, then to itself. `Cable.clean()` only validates the
        first A/B pair, so both violations are surfaced via the per-row `full_clean()` on the
        lane-2 join row.
        """
        Cable.objects.all().delete()

        cable_type = CableType(
            name="Test 2-to-2 multi-lane",
            a_connectors=2,
            b_connectors=2,
            total_lanes=2,
        )
        cable_type.validated_save()  # populates mapping
        cable = Cable.objects.create(
            termination_a=self.interface1,
            termination_b=self.interface2,
            cable_type=cable_type,
            status=self.status,
        )

        # Connector 2 A-side: FrontPort. Its peer (B-side connector 2) will be validated below.
        CableToCableTermination.objects.create(
            cable=cable,
            cable_end="A",
            front_port=self.front_port1,
            connector=2,
        )

        # B-side connector 2 = the FrontPort's corresponding RearPort → pair-rule violation.
        term2 = CableToCableTermination(cable=cable, cable_end="B", rear_port=self.rear_port1, connector=2)
        with self.assertRaisesRegex(ValidationError, "front port cannot be connected to its corresponding rear port"):
            term2.full_clean()

        # B-side connector 2 = the same FrontPort → self-connection violation.
        term2 = CableToCableTermination(cable=cable, cable_end="B", front_port=self.front_port1, connector=2)
        with self.assertRaisesRegex(ValidationError, "Cannot connect front port to itself"):
            term2.full_clean()

    def test_cabletocabletermination_connector_defaults_to_one(self):
        """For a standard (non-breakout) cable, the join row's `connector` field defaults to 1."""
        row = CableToCableTermination.objects.filter(cable=self.cable, cable_end="A").first()
        self.assertEqual(row.connector, 1)
        row = CableToCableTermination.objects.filter(cable=self.cable, cable_end="B").first()
        self.assertEqual(row.connector, 1)

    def test_cabletocabletermination_connector_rejected_for_standard_cable_above_one(self):
        """For a cable without a CableType, `connector` must be 1 — values above 1 fail validation."""
        cable = Cable.objects.create(status=self.status)
        row = CableToCableTermination(cable=cable, cable_end="A", interface=self.interface3, connector=2)
        with self.assertRaisesRegex(ValidationError, "outside the valid range \\(1..1\\)"):
            row.full_clean()

    def test_cabletocabletermination_connector_within_cable_type_range_accepted(self):
        """For a breakout cable, `connector` may range from 1..a_connectors / 1..b_connectors."""
        ct = CableType.objects.create(name="Test 1x4 OK", a_connectors=1, b_connectors=4, total_lanes=4)
        cable = Cable.objects.create(status=self.status, cable_type=ct)
        for b_connector in (1, 2, 3, 4):
            row = CableToCableTermination(
                cable=cable,
                cable_end="B",
                interface=Interface.objects.create(
                    device=self.device2, name=f"breakout-ok-{b_connector}", status=self.interface2.status
                ),
                connector=b_connector,
            )
            row.full_clean()  # Should not raise

    def test_cabletocabletermination_connector_above_cable_type_range_rejected(self):
        """For a 1x4 breakout cable, connector=5 on the B side is out of range."""
        ct = CableType.objects.create(name="Test 1x4 bad", a_connectors=1, b_connectors=4, total_lanes=4)
        cable = Cable.objects.create(status=self.status, cable_type=ct)
        row = CableToCableTermination(cable=cable, cable_end="B", interface=self.interface3, connector=5)
        with self.assertRaisesRegex(ValidationError, "outside the valid range \\(1..4\\)"):
            row.full_clean()

    def test_cabletocabletermination_connector_zero_rejected(self):
        """A connector value of 0 is not a valid 1-indexed connector number."""
        cable = Cable.objects.create(status=self.status)
        row = CableToCableTermination(cable=cable, cable_end="A", interface=self.interface3, connector=0)
        with self.assertRaisesRegex(ValidationError, "outside the valid range \\(1..1\\)"):
            row.full_clean()

    def test_cabletocabletermination_rejects_incompatible_peer_on_standard_cable(self):
        """For a standard cable, the second-added row must be compatible with the first row's termination."""
        cable = Cable.objects.create(status=self.status)
        CableToCableTermination.objects.create(cable=cable, cable_end="A", interface=self.interface3, connector=1)
        # PowerPort is not in COMPATIBLE_TERMINATION_TYPES["interface"], so this peer-pair check must fail.
        incompatible_row = CableToCableTermination(cable=cable, cable_end="B", power_port=self.power_port1, connector=1)
        with self.assertRaisesRegex(ValidationError, "Incompatible termination types"):
            incompatible_row.full_clean()

    def test_cabletocabletermination_rejects_incompatible_peer_on_breakout_lane(self):
        """On a 1x2 breakout, each B-side row peers with A-connector 1 — incompatible pairs fail clean."""
        ct = CableType.objects.create(name="Test 1x2 mixed", a_connectors=1, b_connectors=2, total_lanes=2)
        cable = Cable.objects.create(status=self.status, cable_type=ct)
        # Both rear ports are breakout-eligible, but their position counts differ (3 vs 2), so the
        # peer-pair check across lane 2 must fail. (A non-eligible type would instead be rejected
        # outright by the multi-connector eligibility check before the pair check runs.)
        CableToCableTermination.objects.create(cable=cable, cable_end="A", rear_port=self.rear_port3, connector=1)
        incompatible_row = CableToCableTermination(cable=cable, cable_end="B", rear_port=self.rear_port2, connector=2)
        with self.assertRaisesRegex(ValidationError, "same number of positions"):
            incompatible_row.full_clean()

    def test_cabletocabletermination_compatible_peer_on_breakout_lane_accepted(self):
        """Two compatible terminations across a breakout lane pair pass clean."""
        ct = CableType.objects.create(name="Test 1x2 compat", a_connectors=1, b_connectors=2, total_lanes=2)
        cable = Cable.objects.create(status=self.status, cable_type=ct)
        CableToCableTermination.objects.create(cable=cable, cable_end="A", interface=self.interface3, connector=1)
        peer_interface = Interface.objects.create(
            device=self.device2, name="peer-lane-2", status=self.interface3.status
        )
        compatible_row = CableToCableTermination(cable=cable, cable_end="B", interface=peer_interface, connector=2)
        compatible_row.full_clean()  # Should not raise

    def test_orm_cable_create_rejects_incompatible_initial_terminations(self):
        """`Cable.objects.create(termination_a=..., termination_b=...)` must reject incompatible pairs."""
        with self.assertRaisesRegex(ValidationError, "Incompatible termination types"):
            Cable.objects.create(termination_a=self.interface3, termination_b=self.power_port1, status=self.status)
        # The atomic block in Cable.save rolls the cable back too; no orphan row.
        self.assertFalse(Cable.objects.filter(terminations__interface=self.interface3).exists())

    def test_cabletocabletermination_skips_self_when_updating(self):
        """An existing row being re-cleaned must not peer-pair-check against itself."""
        cable = Cable.objects.create(status=self.status)
        row = CableToCableTermination.objects.create(cable=cable, cable_end="A", interface=self.interface3, connector=1)
        # Re-clean the saved row; without the `present_in_database` exclusion this would self-compare.
        row.full_clean()  # Should not raise

    def test_cabletocabletermination_peer_pair_skips_termination_less_peer(self):
        """Peer rows with no termination FK set are skipped during pair validation."""
        cable = Cable.objects.create(status=self.status)
        # Bypass clean() to persist a B-side ghost row with no termination FK — only the DB
        # "at most one" constraint is enforced here, so a zero-termination row is accepted.
        CableToCableTermination.objects.create(cable=cable, cable_end="B", connector=1)
        new_row = CableToCableTermination(cable=cable, cable_end="A", interface=self.interface3, connector=1)
        # Peer iteration finds the ghost row; `peer_term is None` triggers `continue`, so pair
        # validation neither crashes nor reports an incompatibility.
        new_row.full_clean()

    # Backward-compatibility query translation for `cable=`/`select_related("cable")` patterns.
    # The `cable` FK was replaced by the `CableToCableTermination` join; old queries are
    # translated with a `DeprecationWarning` to the new `cable_termination__cable[...]` form.

    def _expected_interfaces_on_cable(self):
        return set(
            Interface.objects.filter(cable_termination__cable=self.cable).values_list("pk", flat=True),
        )

    def test_filter_cable_deprecation_warns_and_translates(self):
        """`Interface.objects.filter(cable=cable)` warns and returns same results as the new path."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable=self.cable).values_list("pk", flat=True))
        self.assertEqual(actual, self._expected_interfaces_on_cable())
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_filter_cable_id_deprecation_warns_and_translates(self):
        """`filter(cable_id=<pk>)` warns and translates to `cable_termination__cable_id=<pk>`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable_id=self.cable.pk).values_list("pk", flat=True))
        self.assertEqual(actual, self._expected_interfaces_on_cable())
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_filter_cable_isnull_deprecation_warns_and_translates(self):
        """`filter(cable__isnull=False)` warns and matches `cable_termination__isnull=False`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable__isnull=False).values_list("pk", flat=True))
        expected = set(
            Interface.objects.filter(cable_termination__isnull=False).values_list("pk", flat=True),
        )
        self.assertEqual(actual, expected)
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_filter_cable_double_underscore_lookup_deprecation_warns_and_translates(self):
        """`filter(cable__status=...)` warns and translates to `cable_termination__cable__status=...`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable__status=self.status).values_list("pk", flat=True))
        expected = set(
            Interface.objects.filter(cable_termination__cable__status=self.status).values_list("pk", flat=True),
        )
        self.assertEqual(actual, expected)
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_exclude_cable_deprecation_warns_and_translates(self):
        """`exclude(cable=cable)` warns and produces the inverse of `filter(cable=cable)`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.exclude(cable=self.cable).values_list("pk", flat=True))
        on_cable = self._expected_interfaces_on_cable()
        all_interfaces = set(Interface.objects.values_list("pk", flat=True))
        self.assertEqual(actual, all_interfaces - on_cable)
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_select_related_cable_deprecation_warns_and_translates(self):
        """`select_related("cable")` warns; iterating the queryset succeeds (no FieldError)."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            qs = Interface.objects.select_related("cable")
            list(qs[:1])  # force evaluation
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_select_related_cable_double_underscore_deprecation_warns_and_translates(self):
        """`select_related("cable__status")` warns; the query compiles."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            qs = Interface.objects.select_related("cable__status")
            list(qs[:1])
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_select_related_none_clears_without_warning(self):
        """`select_related(None)` passes through untouched and does not warn.

        Regression test: the translation previously called `field.startswith(...)` on every field,
        which raised `AttributeError` for the `None` sentinel that Django passes to clear
        select_related.
        """
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            qs = Interface.objects.select_related("device").select_related(None)
            list(qs[:1])  # force evaluation
        self.assertEqual(qs.query.select_related, False)
        self.assertFalse(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_filter_cable_none_translates_to_isnull_true(self):
        """`filter(cable=None)` is treated as "uncabled" — translates to `cable_termination__isnull=True`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable=None).values_list("pk", flat=True))
        expected = set(Interface.objects.filter(cable_termination__isnull=True).values_list("pk", flat=True))
        self.assertEqual(actual, expected)
        self.assertTrue(
            any(issubclass(w.category, DeprecationWarning) and "cable=None" in str(w.message) for w in caught)
        )

    def test_filter_cable_id_none_translates_to_isnull_true(self):
        """`filter(cable_id=None)` is treated as "uncabled" — translates to `cable_termination__isnull=True`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable_id=None).values_list("pk", flat=True))
        expected = set(Interface.objects.filter(cable_termination__isnull=True).values_list("pk", flat=True))
        self.assertEqual(actual, expected)
        self.assertTrue(
            any(issubclass(w.category, DeprecationWarning) and "cable_id=None" in str(w.message) for w in caught)
        )

    def test_filter_cable_id_lookup_suffix_translates(self):
        """`filter(cable_id__<suffix>=[...])` translates to `cable_termination__cable_id__<suffix>`."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = set(Interface.objects.filter(cable_id__in=[self.cable.pk]).values_list("pk", flat=True))
        self.assertEqual(actual, self._expected_interfaces_on_cable())
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_get_cable_deprecation_warns_and_translates(self):
        """`.get(cable=...)` goes through the same translation as `.filter()`."""
        # Use one of the actual interfaces on `self.cable` so the `.get()` returns exactly one row.
        on_cable_pks = self._expected_interfaces_on_cable()
        self.assertGreaterEqual(len(on_cable_pks), 1)
        target_pk = next(iter(on_cable_pks))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            obj = Interface.objects.get(cable=self.cable, pk=target_pk)
        self.assertEqual(obj.pk, target_pk)
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

    def test_filter_passthrough_kwargs_unchanged(self):
        """Lookup keys unrelated to `cable*` flow through unchanged with no deprecation warning."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            list(Interface.objects.filter(name=self.interface1.name).values_list("pk", flat=True))
        self.assertFalse(any(issubclass(w.category, DeprecationWarning) for w in caught))

    # `CableTermination.cable` setter + `_pending_cable_disconnect` flag — assigning
    # `termination.cable = None` defers the actual disconnect until the next save() so the
    # caller can also update other fields on the termination in the same transaction.

    def test_setting_cable_to_none_marks_pending_disconnect_and_shadows_property(self):
        """`termination.cable = None` sets pending flag and the property returns None immediately, join row persists."""
        interface = Interface.objects.get(pk=self.interface1.pk)
        self.assertEqual(interface.cable, self.cable)  # baseline: cabled

        interface.cable = None
        self.assertTrue(interface._pending_cable_disconnect)
        self.assertIsNone(interface.cable)  # property short-circuits on the flag
        self.assertIsNone(interface.cable_id)  # cable_id property also short-circuits on the flag
        # Join row is still in the DB until save() runs.
        self.assertTrue(CableToCableTermination.objects.filter(cable=self.cable, interface=interface).exists())

    def test_save_after_setting_cable_none_performs_disconnect(self):
        """Saving a termination with `_pending_cable_disconnect=True` removes the `CableToCableTermination` row."""
        interface = Interface.objects.get(pk=self.interface1.pk)
        interface.cable = None
        interface.save()

        self.assertFalse(interface._pending_cable_disconnect)  # flag cleared on save
        refetched = Interface.objects.get(pk=interface.pk)
        self.assertIsNone(refetched.cable)
        self.assertFalse(CableToCableTermination.objects.filter(cable=self.cable, interface=refetched).exists())
        # The cable itself survives the disconnect (only one side detached).
        self.assertTrue(Cable.objects.filter(pk=self.cable.pk).exists())

    def test_save_with_pending_disconnect_on_uncabled_termination_is_noop(self):
        """Setting `cable=None` then saving on a termination that has no `CableToCableTermination` row is a no-op."""
        # interface3 is part of setUpTestData and is not cabled.
        self.assertIsNone(self.interface3.cable)
        self.interface3.cable = None
        self.interface3.save()  # must not raise
        self.assertFalse(self.interface3._pending_cable_disconnect)
        # Still uncabled.
        self.assertIsNone(Interface.objects.get(pk=self.interface3.pk).cable)

    def test_setting_cable_to_value_raises(self):
        """Connecting a termination via `termination.cable = <cable>` is intentionally unsupported."""
        interface = Interface.objects.get(pk=self.interface3.pk)  # uncabled
        with self.assertRaisesRegex(NotImplementedError, "is not supported"):
            interface.cable = self.cable

    # `Cable.add_termination()` — public helper for attaching a CableTermination to a saved cable.

    def test_add_termination_creates_join_row_and_returns_it(self):
        """`add_termination` creates a `CableToCableTermination` row and returns it."""
        breakout_type = CableType.objects.create(
            name="add_termination 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        cable = Cable.objects.create(status=self.status, cable_type=breakout_type)
        row = cable.add_termination(self.interface3, "B", connector=2)
        self.assertIsInstance(row, CableToCableTermination)
        self.assertEqual(row.cable, cable)
        self.assertEqual(row.cable_end, "B")
        self.assertEqual(row.connector, 2)
        self.assertEqual(row.termination, self.interface3)
        self.assertTrue(
            CableToCableTermination.objects.filter(
                cable=cable, cable_end="B", connector=2, interface=self.interface3
            ).exists()
        )

    def test_add_termination_defaults_connector_to_one(self):
        """`connector` defaults to 1 — the only valid value on a standard (non-breakout) cable."""
        new_interface = Interface.objects.create(
            device=self.device1, name="addterm-default", status=self.interface1.status
        )
        cable = Cable.objects.create(status=self.status)
        row = cable.add_termination(new_interface, "A")
        self.assertEqual(row.connector, 1)

    def test_add_termination_triggers_rebuild_paths(self):
        """Adding a new lane termination to a breakout cable should make a CablePath traceable for that lane."""
        breakout_type = CableType.objects.create(
            name="add_termination rebuild 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        trunk = Interface.objects.create(device=self.device1, name="addterm-trunk", status=self.interface1.status)
        lane2 = Interface.objects.create(device=self.device2, name="addterm-lane2", status=self.interface2.status)
        # Build the cable with only connector 1 wired (trunk → some interface), then add lane 2.
        cable = Cable(
            termination_a=trunk,
            termination_b=self.interface3,
            cable_type=breakout_type,
            status=self.status,
        )
        cable.save()

        trunk_paths_pre = CablePath.objects.filter(
            origin_type=ContentType.objects.get_for_model(Interface), origin_id=trunk.pk
        )
        # Lane 2 has no termination on the fanout side yet, so its path is partial.
        self.assertTrue(trunk_paths_pre.get(peer_connector=2).is_split)

        cable.add_termination(lane2, "B", connector=2)

        trunk_paths_post = CablePath.objects.filter(
            origin_type=ContentType.objects.get_for_model(Interface), origin_id=trunk.pk
        )
        self.assertEqual(trunk_paths_post.get(peer_connector=2).destination, lane2)

    def test_add_termination_rejects_invalid_termination_type(self):
        """Passing something that isn't a recognized cable-termination type raises `TypeError`."""
        cable = Cable.objects.create(status=self.status)
        with self.assertRaisesRegex(TypeError, "is not a known CableTermination subclass"):
            cable.add_termination(self.device1, "A")  # Device is not a CableTermination

    def test_add_termination_rejects_out_of_range_connector(self):
        """`add_termination` validates `connector` against the parent cable's CableType, rejecting
        values outside the per-side range and the field's MinValueValidator/MaxValueValidator."""
        # Standard (non-breakout) cable: only connector=1 is valid.
        standard_cable = Cable.objects.create(status=self.status)
        with self.assertRaises(ValidationError):
            standard_cable.add_termination(self.interface3, "A", connector=2)
        self.assertFalse(CableToCableTermination.objects.filter(cable=standard_cable).exists())

        # Breakout cable: connector must be in 1..a_connectors on the A side and 1..b_connectors
        # on the B side. A 1x2 cable accepts B-side connector 1 or 2, but not 3.
        breakout_type = CableType.objects.create(
            name="add_termination range 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        breakout_cable = Cable.objects.create(status=self.status, cable_type=breakout_type)
        with self.assertRaises(ValidationError):
            breakout_cable.add_termination(self.interface3, "B", connector=3)
        # And the A side only has one connector on this CableType.
        with self.assertRaises(ValidationError):
            breakout_cable.add_termination(self.interface3, "A", connector=2)

        # Connector below the field minimum is rejected by the field-level validator.
        with self.assertRaises(ValidationError):
            standard_cable.add_termination(self.interface3, "A", connector=0)

    def test_multi_connector_cable_type_requires_breakout_eligible_termination(self):
        """A multi-connector cable type only accepts breakout-eligible termination types."""
        breakout_type = CableType.objects.create(name="Eligibility 1x4", a_connectors=1, b_connectors=4, total_lanes=4)
        cable = Cable.objects.create(status=self.status, cable_type=breakout_type)
        # A PowerPort is not breakout-eligible, so it cannot terminate a multi-connector cable.
        with self.assertRaisesRegex(ValidationError, "cannot terminate a multi-connector cable type"):
            cable.add_termination(self.power_port1, cable_end="A", connector=1)
        self.assertFalse(CableToCableTermination.objects.filter(cable=cable).exists())

    def test_symmetric_multi_connector_cable_type_requires_breakout_eligible_termination(self):
        """A symmetric multi-connector type (is_breakout False) still requires eligible terminations."""
        shuffle_type = CableType.objects.create(name="Eligibility 2x2", a_connectors=2, b_connectors=2, total_lanes=8)
        self.assertFalse(shuffle_type.is_breakout)
        self.assertTrue(shuffle_type.is_multi_connector)
        cable = Cable.objects.create(status=self.status, cable_type=shuffle_type)
        with self.assertRaisesRegex(ValidationError, "cannot terminate a multi-connector cable type"):
            cable.add_termination(self.power_port1, cable_end="A", connector=1)

    def test_single_connector_cable_type_allows_any_termination(self):
        """A single-connector cable type imposes no breakout-eligibility restriction."""
        simple_type = CableType.objects.create(name="Eligibility 1x1", a_connectors=1, b_connectors=1, total_lanes=1)
        cable = Cable.objects.create(status=self.status, cable_type=simple_type)
        # A PowerPort on a single-connector cable type must not raise the breakout-eligibility error.
        cable.add_termination(self.power_port1, cable_end="A", connector=1)
        self.assertEqual(cable.terminations.count(), 1)

    def test_get_cable_peer_symmetric_multi_connector_follows_lane_mapping(self):
        """On a polarity-shuffled 2x2 cable, get_cable_peer() returns the peer that the lane mapping assigns.

        The 2x2 cable type is multi-connector but not a breakout.
        """
        shuffle_type = CableType(
            name="Peer resolution polarity-shuffled 2x2",
            a_connectors=2,
            b_connectors=2,
            total_lanes=2,
            mapping=[
                {"label": "1", "a_position": 1, "b_position": 1, "a_connector": 1, "b_connector": 2},
                {"label": "2", "a_position": 1, "b_position": 1, "a_connector": 2, "b_connector": 1},
            ],
        )
        shuffle_type.validated_save()
        self.assertFalse(shuffle_type.is_breakout)
        self.assertTrue(shuffle_type.is_multi_connector)

        interface_status = self.interface1.status
        a1 = Interface.objects.create(device=self.device1, name="shuffle-a1", status=interface_status)
        a2 = Interface.objects.create(device=self.device1, name="shuffle-a2", status=interface_status)
        b1 = Interface.objects.create(device=self.device2, name="shuffle-b1", status=interface_status)
        b2 = Interface.objects.create(device=self.device2, name="shuffle-b2", status=interface_status)

        # Cable.save() places termination_a/b on the connectors in mapping[0]: A1 and B2.
        cable = Cable(termination_a=a1, termination_b=b2, cable_type=shuffle_type, status=self.status)
        cable.save()
        cable.add_termination(a2, "A", connector=2)
        cable.add_termination(b1, "B", connector=1)

        expected_peers = {a1: b2, a2: b1, b1: a2, b2: a1}
        for termination, expected_peer in expected_peers.items():
            with self.subTest(termination=termination.name):
                termination.refresh_from_db()
                self.assertEqual(termination.get_cable_peer(), expected_peer)
                self.assertEqual(termination.get_cable_peers(), [expected_peer])
                # Each connector maps to exactly one far connector, so breakout_fans_out() returns False.
                self.assertFalse(termination.breakout_fans_out())

        # The CablePath traced from each termination ends at the peer the lane mapping assigns and is not split.
        for origin, expected_destination in expected_peers.items():
            with self.subTest(origin=origin.name):
                path = CablePath.objects.get(
                    origin_type=ContentType.objects.get_for_model(Interface), origin_id=origin.pk
                )
                self.assertEqual(path.destination, expected_destination)
                self.assertFalse(path.is_split)

    def test_get_cable_peers_symmetric_identity_multi_connector_one_peer_per_connector(self):
        """On a 3x3 identity-mapped cable (not a breakout), get_cable_peers() returns one peer per connector."""
        trunk_type = CableType(name="Peer resolution identity 3x3", a_connectors=3, b_connectors=3, total_lanes=3)
        trunk_type.validated_save()
        self.assertFalse(trunk_type.is_breakout)

        rears_a = [
            RearPort.objects.create(device=self.device1, name=f"identity-a{i}", type="lc", positions=1)
            for i in (1, 2, 3)
        ]
        rears_b = [
            RearPort.objects.create(device=self.device2, name=f"identity-b{i}", type="lc", positions=1)
            for i in (1, 2, 3)
        ]
        cable = Cable(termination_a=rears_a[0], termination_b=rears_b[0], cable_type=trunk_type, status=self.status)
        cable.save()
        for connector in (2, 3):
            cable.add_termination(rears_a[connector - 1], "A", connector=connector)
            cable.add_termination(rears_b[connector - 1], "B", connector=connector)

        for connector, (rear_a, rear_b) in enumerate(zip(rears_a, rears_b, strict=True), start=1):
            with self.subTest(connector=connector):
                rear_a.refresh_from_db()
                rear_b.refresh_from_db()
                self.assertEqual(rear_a.get_cable_peers(), [rear_b])
                self.assertEqual(rear_b.get_cable_peers(), [rear_a])
                self.assertEqual(rear_a.get_cable_peer(peer_connector=connector), rear_b)
                # Requesting a B-side connector that this lane does not map to returns None.
                self.assertIsNone(rear_a.get_cable_peer(peer_connector=connector % 3 + 1))


class CableToCableTerminationTestCase(ModelTestCases.BaseModelTestCase):
    model = CableToCableTermination

    @classmethod
    def setUpTestData(cls):
        cls.status = Status.objects.get(name="Connected")
        Cable.objects.create(
            termination_a=Interface.objects.exclude(type__in=NONCONNECTABLE_IFACE_TYPES).first(),
            termination_b=Interface.objects.exclude(type__in=NONCONNECTABLE_IFACE_TYPES).last(),
            status=cls.status,
        )

    def test_properties_handle_invalid_data(self):
        """The database permits a null `termination` (no FK set), make sure it doesn't error out various cases."""
        c_to_ct = CableToCableTermination.objects.create(cable=Cable.objects.create(status=self.status), cable_end="A")
        self.assertIsNone(c_to_ct.termination)
        self.assertIsNone(c_to_ct.termination_type)
        self.assertIsNone(c_to_ct.termination_id)
        with self.assertRaisesRegex(ValidationError, "Exactly one termination foreign key must be set"):
            c_to_ct.clean()

        c_to_ct.rear_port = RearPort.objects.first()
        c_to_ct.front_port = FrontPort.objects.first()
        with self.assertRaisesRegex(ValidationError, "Exactly one termination foreign key must be set"):
            c_to_ct.clean()


class PowerFeedTestCase(ModelTestCases.BaseModelTestCase):
    model = PowerFeed

    @classmethod
    def setUpTestData(cls):
        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        cls.status = Status.objects.get_for_model(PowerFeed).first()
        cls.rack_status = Status.objects.get_for_model(Rack).first()

        cls.source_panel = PowerPanel.objects.create(location=cls.location, name="Source Panel 1")
        cls.destination_panel = PowerPanel.objects.create(location=cls.location, name="Destination Panel 1")

        # Create location in different hierarchy for rack validation test
        cls.other_location = Location.objects.create(
            name="Other Location",
            location_type=LocationType.objects.get(name="Campus"),
            status=Status.objects.get_for_model(Location).first(),
        )

        cls.rack = Rack.objects.create(location=cls.location, name="Test Rack", status=cls.rack_status)
        cls.other_rack = Rack.objects.create(location=cls.other_location, name="Other Rack", status=cls.rack_status)

        PowerFeed.objects.create(
            name="Test Power Feed 1",
            power_panel=cls.source_panel,
            rack=cls.rack,
            status=cls.status,
        )
        PowerFeed.objects.create(
            name="Test Power Feed 2",
            power_panel=cls.source_panel,
            status=cls.status,
        )
        PowerFeed.objects.create(
            name="Test Power Feed 3",
            power_panel=cls.destination_panel,
            status=cls.status,
        )

    def test_destination_panel_self_reference_validation(self):
        """Test that a power feed cannot reference itself."""
        feed = PowerFeed(
            name="Self Reference",
            power_panel=self.source_panel,
            destination_panel=self.source_panel,
            status=self.status,
        )

        with self.assertRaises(ValidationError) as cm:
            feed.full_clean()
        self.assertIn("destination_panel", cm.exception.message_dict)

    def test_circuit_breaker_position_conflict_validation(self):
        """Test that overlapping circuit breaker positions raise validation errors."""
        # Create first feed at position 1 with 2 poles (occupies 1,3)
        PowerFeed.objects.create(
            name="Feed 1",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=1,
            breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_2,
        )

        # Try to create conflicting feed at position 3
        conflicting_feed = PowerFeed(
            name="Feed 2",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=3,
            breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_1,
        )

        with self.assertRaises(ValidationError) as cm:
            conflicting_feed.full_clean()
        self.assertIn("breaker_position", cm.exception.message_dict)

    def test_rack_location_hierarchy_validation(self):
        """Test that rack must belong to same location hierarchy as power panel."""
        feed = PowerFeed(
            name="Invalid Rack Location",
            power_panel=self.source_panel,
            rack=self.other_rack,  # Different location hierarchy
            status=self.status,
        )

        with self.assertRaises(ValidationError) as cm:
            feed.full_clean()
        self.assertIn("rack", cm.exception.message_dict)

    def test_ac_voltage_negative_validation(self):
        """Test that AC supply cannot have negative voltage."""
        feed = PowerFeed(
            name="Negative Voltage",
            power_panel=self.source_panel,
            status=self.status,
            voltage=-120,
            supply=PowerFeedSupplyChoices.SUPPLY_AC,
        )

        with self.assertRaises(ValidationError) as cm:
            feed.full_clean()
        self.assertIn("voltage", cm.exception.message_dict)

    def test_phase_designation_single_pole(self):
        """Test phase designation calculation for single-pole breakers."""
        # Pattern: positions 1,2=A, 3,4=B, 5,6=C, 7,8=A, etc.
        test_cases = [
            (1, "A"),
            (2, "A"),
            (3, "B"),
            (4, "B"),
            (5, "C"),
            (6, "C"),
            (7, "A"),
            (8, "A"),
            (9, "B"),
            (10, "B"),
        ]

        for position, expected_phase in test_cases:
            with self.subTest(position=position):
                feed = PowerFeed.objects.create(
                    name=f"1P Test {position}",
                    power_panel=self.source_panel,
                    status=self.status,
                    breaker_position=position,
                    breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_1,
                    # phase defaults to PHASE_SINGLE which is correct for all single-pole feeds
                )
                self.assertEqual(feed.phase_designation, expected_phase)

    def test_phase_designation_two_pole_single_phase(self):
        """Test phase designation for 2-pole breakers delivering single-phase power."""
        # Common datacenter scenario: 2P breaker for 208V single-phase to rack PDU
        # Uses two phase conductors but delivers single-phase power
        test_cases = [
            (1, "A-B"),  # occupies 1,3 → A,B → 208V single-phase
            (2, "A-B"),  # occupies 2,4 → A,B → 208V single-phase
            (3, "B-C"),  # occupies 3,5 → B,C → 208V single-phase
            (4, "B-C"),  # occupies 4,6 → B,C → 208V single-phase
            (5, "A-C"),  # occupies 5,7 → C,A → sorted to A-C → 208V single-phase
            (6, "A-C"),  # occupies 6,8 → C,A → sorted to A-C → 208V single-phase
            (7, "A-B"),  # occupies 7,9 → A,B → 208V single-phase (cycle continues)
        ]

        for position, expected_designation in test_cases:
            with self.subTest(position=position):
                feed = PowerFeed.objects.create(
                    name=f"2P Single-Phase Test {position}",
                    power_panel=self.source_panel,
                    status=self.status,
                    breaker_position=position,
                    breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_2,
                    # phase defaults to PHASE_SINGLE - correct for 208V single-phase feeds
                )
                self.assertEqual(feed.phase_designation, expected_designation)
                # Verify it's still marked as single-phase power
                self.assertEqual(feed.phase, PowerFeedPhaseChoices.PHASE_SINGLE)

    def test_phase_designation_three_pole_three_phase(self):
        """Test phase designation for 3-pole breakers delivering three-phase power."""
        # True three-phase power using all three phases
        test_cases = [1, 2, 3, 4, 5]

        for position in test_cases:
            with self.subTest(position=position):
                feed = PowerFeed.objects.create(
                    name=f"3P Three-Phase Test {position}",
                    power_panel=self.source_panel,
                    status=self.status,
                    breaker_position=position,
                    breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_3,
                    phase=PowerFeedPhaseChoices.PHASE_3PHASE,  # Explicitly set to three-phase
                )
                self.assertEqual(feed.phase_designation, "A-B-C")
                # Verify it's marked as three-phase power
                self.assertEqual(feed.phase, PowerFeedPhaseChoices.PHASE_3PHASE)

    def test_phase_designation_edge_cases(self):
        """Test phase designation calculation for edge cases and None values."""
        # Test missing breaker_position
        feed = PowerFeed.objects.create(
            name="No Position",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=None,
            breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_1,
        )
        self.assertIsNone(feed.phase_designation)

        # Test missing breaker_pole_count (should default to single pole)
        feed = PowerFeed.objects.create(
            name="No Pole Count",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=1,
            breaker_pole_count=None,
        )
        # Should default to single pole and have phase designation
        self.assertEqual(feed.breaker_pole_count, PowerFeedBreakerPoleChoices.POLE_1)
        self.assertEqual(feed.phase_designation, "A")

        # Test both missing
        feed = PowerFeed.objects.create(
            name="No Position or Pole Count",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=None,
            breaker_pole_count=None,
        )
        self.assertIsNone(feed.phase_designation)

    def test_phase_field_defaults(self):
        """Test that phase field defaults correctly and type field defaults to primary."""
        feed = PowerFeed.objects.create(
            name="Default Fields Test",
            power_panel=self.source_panel,
            status=self.status,
        )

        # Verify defaults
        self.assertEqual(feed.phase, PowerFeedPhaseChoices.PHASE_SINGLE)
        self.assertEqual(feed.type, PowerFeedTypeChoices.TYPE_PRIMARY)

    def test_occupied_positions(self):
        """Test occupied positions calculation."""
        feed = PowerFeed.objects.create(
            name="Test Feed",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=5,
            breaker_pole_count=PowerFeedBreakerPoleChoices.POLE_2,
        )

        self.assertEqual(feed.get_occupied_positions(), {5, 7})
        self.assertEqual(feed.occupied_positions, "5, 7")

    def test_breaker_pole_count_enforcement_in_save(self):
        """Test that breaker_pole_count defaults to POLE_1 when breaker_position is set during save."""
        # Create feed with breaker_position but no breaker_pole_count
        feed = PowerFeed(
            name="Test Save Enforcement",
            power_panel=self.source_panel,
            status=self.status,
            breaker_position=10,
        )

        # Verify breaker_pole_count is None before save
        self.assertIsNone(feed.breaker_pole_count)

        # Save without calling clean() to bypass form validation
        feed.save()

        # Verify breaker_pole_count was set to POLE_1 during save
        self.assertEqual(feed.breaker_pole_count, PowerFeedBreakerPoleChoices.POLE_1)


class PowerPanelTestCase(TestCase):  # TODO: change to BaseModelTestCase once we have a PowerPanelFactory
    def test_power_panel_validation(self):
        status = Status.objects.get_for_model(Location).first()
        location_type_1 = LocationType.objects.create(name="Location Type 1")
        location_1 = Location.objects.create(name="Location 1", location_type=location_type_1, status=status)
        power_panel = PowerPanel(name="Power Panel 1", location=location_1)
        with self.assertRaises(ValidationError) as cm:
            power_panel.validated_save()
        self.assertIn(f'Power panels may not associate to locations of type "{location_type_1}"', str(cm.exception))

        location_type_1.content_types.add(ContentType.objects.get_for_model(PowerPanel))
        rack_group = RackGroup.objects.create(name="Rack Group 1", location=location_1)
        power_panel.rack_group = rack_group
        location_2 = Location.objects.create(name="Location 2", location_type=location_type_1, status=status)
        rack_group.location = location_2
        rack_group.save()
        with self.assertRaises(ValidationError) as cm:
            power_panel.validated_save()
        self.assertIn(
            f'Rack group "Rack Group 1" belongs to a location ("{location_2.name}") that does not contain "{location_1.name}"',
            str(cm.exception),
        )


class InterfaceTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = Interface

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.modular_component_create_data = {
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "status": Status.objects.get_for_model(Interface).first(),
        }
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        vlan_status = Status.objects.get_for_model(VLAN).first()
        vlan_group = VLANGroup.objects.filter(location=location).first()
        cls.vlan = VLAN.objects.create(
            name="VLAN 1", vid=100, location=location, status=vlan_status, vlan_group=vlan_group
        )
        status = Status.objects.get_for_model(Device).first()
        cls.intf_status = Status.objects.get_for_model(Interface).first()
        cls.intf_role = Role.objects.get_for_model(Interface).first()
        cls.device = Device.objects.create(
            name="Device 1",
            device_type=devicetype,
            role=devicerole,
            location=location,
            status=status,
        )
        location_2 = Location.objects.create(
            name="Other Location",
            location_type=LocationType.objects.get(name="Campus"),
            status=Status.objects.get_for_model(Location).first(),
        )
        cls.other_location_vlan = VLAN.objects.create(
            name="Other Location VLAN",
            vid=100,
            location=location_2,
            status=vlan_status,
        )
        cls.parent_interface = Interface.objects.create(
            name="test_parent_if",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            device=cls.device,
            status=cls.intf_status,
            role=cls.intf_role,
        )
        cls.lag_interface = Interface.objects.create(
            name="test_lag_if",
            type=InterfaceTypeChoices.TYPE_LAG,
            device=cls.device,
            status=cls.intf_status,
            role=cls.intf_role,
        )

        cls.namespace = Namespace.objects.create(name="dcim_test_interface_ip_addresses")
        prefix_status = Status.objects.get_for_model(Prefix).first()
        ip_address_status = Status.objects.get_for_model(IPAddress).first()
        Prefix.objects.create(prefix="1.1.1.0/24", status=prefix_status, namespace=cls.namespace)
        for last_octet in range(1, 11):
            IPAddress.objects.create(
                address=f"1.1.1.{last_octet}/32", status=ip_address_status, namespace=cls.namespace
            )

    def test_vdcs_validation_logic(self):
        """Assert Interface raises error when adding virtual_device_contexts that do not belong to same device as the Interface device."""
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        vdc = VirtualDeviceContext.objects.create(
            name="Sample VDC",
            device=Device.objects.exclude(pk=self.device.pk).first(),
            identifier=100,
            status=Status.objects.get_for_model(VirtualDeviceContext).first(),
        )

        with self.assertRaises(ValidationError) as err:
            interface.virtual_device_contexts.add(vdc)
        self.assertEqual(
            err.exception.message_dict["virtual_device_contexts"][0],
            f"Virtual Device Context with names {[vdc.name]} must all belong to the "
            f"same device as the interface's device.",
        )

    def test_tagged_vlan_raise_error_if_mode_not_set_to_tagged(self):
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        with self.assertRaises(ValidationError) as err:
            interface.tagged_vlans.add(self.vlan)
        self.assertEqual(
            err.exception.message_dict["tagged_vlans"][0], "Mode must be set to tagged when specifying tagged_vlans"
        )

    def test_error_raised_when_adding_tagged_vlan_with_different_location_from_interface_parent_location(self):
        intf_status = Status.objects.get_for_model(Interface).first()
        intf_role = Role.objects.get_for_model(Interface).first()
        location_type = LocationType.objects.get(name="Campus")
        child_location = Location.objects.filter(parent__isnull=False, location_type=location_type).first()
        self.device.location = child_location
        self.device.validated_save()
        # Same location as the device
        interface = Interface.objects.create(
            name="Test Interface 2",
            mode=InterfaceModeChoices.MODE_TAGGED,
            device=self.device,
            status=intf_status,
            role=intf_role,
        )
        self.other_location_vlan.locations.set([self.device.location.pk])
        interface.tagged_vlans.set([self.other_location_vlan.pk])

        # One of the parent locations of the device's location
        interface = Interface.objects.create(
            name="Test Interface 3",
            mode=InterfaceModeChoices.MODE_TAGGED,
            device=self.device,
            status=intf_status,
            role=intf_role,
        )
        self.other_location_vlan.locations.set([self.device.location.ancestors().first().pk])
        interface.tagged_vlans.set([self.other_location_vlan.pk])

        with self.assertRaises(ValidationError) as err:
            interface = Interface.objects.create(
                name="Test Interface 1",
                mode=InterfaceModeChoices.MODE_TAGGED,
                device=self.device,
                status=intf_status,
                role=intf_role,
            )
            location_3 = Location.objects.create(
                name="Invalid VLAN Location",
                location_type=LocationType.objects.get(name="Campus"),
                status=Status.objects.get_for_model(Location).first(),
            )
            # clear the valid locations
            self.other_location_vlan.locations.set([])
            # assign the invalid location
            self.other_location_vlan.location = location_3
            self.other_location_vlan.validated_save()
            interface.tagged_vlans.add(self.other_location_vlan)
        self.assertEqual(
            err.exception.message_dict["tagged_vlans"][0],
            f"Tagged VLAN with names {[self.other_location_vlan.name]} must all belong to the "
            f"same location as the interface's parent device, one of the parent locations of the interface's parent device's location, or it must be global.",
        )

    def test_add_ip_addresses(self):
        """Test the `add_ip_addresses` helper method on `Interface`"""
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        ips = list(IPAddress.objects.filter(parent__namespace=self.namespace))

        # baseline (no interface to ip address relationships exists)
        self.assertFalse(IPAddressToInterface.objects.filter(interface=interface).exists())

        # add single instance
        count = interface.add_ip_addresses(ips[-1])
        self.assertEqual(count, 1)
        self.assertEqual(IPAddressToInterface.objects.filter(ip_address=ips[-1], interface=interface).count(), 1)

        # add a single instance which is already there
        count = interface.add_ip_addresses(ips[-1])
        self.assertEqual(count, 0)
        self.assertEqual(IPAddressToInterface.objects.filter(ip_address=ips[-1], interface=interface).count(), 1)

        # add multiple instances
        count = interface.add_ip_addresses(ips[:5])
        self.assertEqual(count, 5)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 6)
        for ip in ips[:5]:
            self.assertEqual(IPAddressToInterface.objects.filter(ip_address=ip, interface=interface).count(), 1)

        # add multiple instances all of which are already there
        count = interface.add_ip_addresses(ips[:5])
        self.assertEqual(count, 0)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 6)
        for ip in ips[:5]:
            self.assertEqual(IPAddressToInterface.objects.filter(ip_address=ip, interface=interface).count(), 1)

        # add multiple IPs some of which are there
        count = interface.add_ip_addresses(ips[3:7])
        self.assertEqual(count, 2)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 8)
        for ip in ips[3:7]:
            self.assertEqual(IPAddressToInterface.objects.filter(ip_address=ip, interface=interface).count(), 1)

    def test_remove_ip_addresses(self):
        """Test the `remove_ip_addresses` helper method on `Interface`"""
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        ips = list(IPAddress.objects.filter(parent__namespace=self.namespace))

        # baseline (no interface to ip address relationships exists)
        self.assertFalse(IPAddressToInterface.objects.filter(interface=interface).exists())

        interface.add_ip_addresses(ips)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 10)

        # remove single instance
        count = interface.remove_ip_addresses(ips[-1])
        self.assertEqual(count, 1)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 9)

        # remove a single instance which has already been removed
        count = interface.remove_ip_addresses(ips[-1])
        self.assertEqual(count, 0)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 9)

        # remove multiple instances
        count = interface.remove_ip_addresses(ips[:5])
        self.assertEqual(count, 5)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 4)

        # remove multiple instances all which have already been removed
        count = interface.remove_ip_addresses(ips[:5])
        self.assertEqual(count, 0)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 4)

        # remove multiple instances some of which have already been removed
        count = interface.remove_ip_addresses(ips[3:7])
        self.assertEqual(count, 2)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 2)

        count = interface.remove_ip_addresses(ips)
        self.assertEqual(count, 2)
        self.assertEqual(IPAddressToInterface.objects.filter(interface=interface).count(), 0)

        # Test the pre_delete signal for IPAddressToInterface instances
        interface.add_ip_addresses(ips)
        self.device.primary_ip4 = interface.ip_addresses.all().filter(ip_version=4).first()
        self.device.primary_ip6 = interface.ip_addresses.all().filter(ip_version=6).first()
        self.device.save()

        count = interface.remove_ip_addresses(self.device.primary_ip4)
        self.assertEqual(count, 1)
        self.device.refresh_from_db()
        self.assertEqual(self.device.primary_ip4, None)
        # NOTE: This effectively tests what happens when you pass remove_ip_addresses None; it
        # NOTE: does not remove a v6 address, because there are no v6 IPs created in this test
        # NOTE: class.
        count = interface.remove_ip_addresses(self.device.primary_ip6)
        self.assertEqual(count, 0)
        self.device.refresh_from_db()
        self.assertEqual(self.device.primary_ip6, None)

    def _assert_invalid_speed_duplex(self, if_type, speed=None, duplex="", expected_error=""):
        iface = Interface(
            device=self.device,
            name=f"test-{if_type}",
            type=if_type,
            status=self.intf_status,
            speed=speed,
            duplex=duplex,
        )
        with self.assertRaises(ValidationError) as cm:
            iface.full_clean()
        self.assertIn(expected_error, str(cm.exception))

    def test_disallowed_speed_and_duplex_matrix(self):
        """Test that interface types with no speed or duplex disallow those settings."""
        test_cases = [
            # LAG
            (
                InterfaceTypeChoices.TYPE_LAG,
                InterfaceSpeedChoices.SPEED_1M,
                None,
                "Speed is not applicable to this interface type.",
            ),
            (
                InterfaceTypeChoices.TYPE_LAG,
                None,
                InterfaceDuplexChoices.DUPLEX_FULL,
                "Duplex is not applicable to this interface type.",
            ),
            # Virtual
            (
                InterfaceTypeChoices.TYPE_VIRTUAL,
                InterfaceSpeedChoices.SPEED_1M,
                None,
                "Speed is not applicable to this interface type.",
            ),
            (
                InterfaceTypeChoices.TYPE_VIRTUAL,
                None,
                InterfaceDuplexChoices.DUPLEX_FULL,
                "Duplex is not applicable to this interface type.",
            ),
            # Wireless
            (
                InterfaceTypeChoices.TYPE_80211AC,
                InterfaceSpeedChoices.SPEED_1M,
                None,
                "Speed is not applicable to this interface type.",
            ),
            (
                InterfaceTypeChoices.TYPE_80211AC,
                None,
                InterfaceDuplexChoices.DUPLEX_FULL,
                "Duplex is not applicable to this interface type.",
            ),
            # Copper (negative speed is invalid)
            (InterfaceTypeChoices.TYPE_1GE_FIXED, -100, None, "Ensure this value is greater than or equal to 0."),
            # Copper (speed as a string is invalid)
            (InterfaceTypeChoices.TYPE_1GE_FIXED, "100 Mbps", None, "value must be an integer."),
            # Copper (invalid duplex is invalid)
            (
                InterfaceTypeChoices.TYPE_1GE_FIXED,
                InterfaceSpeedChoices.SPEED_1M,
                "invalid",
                "Value 'invalid' is not a valid choice.",
            ),
            # Optical (no duplex allowed)
            (
                InterfaceTypeChoices.TYPE_10GE_SFP_PLUS,
                InterfaceSpeedChoices.SPEED_1M,
                InterfaceDuplexChoices.DUPLEX_FULL,
                "Duplex is only applicable to copper twisted-pair interfaces.",
            ),
        ]
        for if_type, speed, duplex, expected_error in test_cases:
            with self.subTest(f"{if_type} with speed={speed} and duplex={duplex}"):
                self._assert_invalid_speed_duplex(if_type, speed, duplex, expected_error)

    def test_copper_allows_duplex_and_non_negative_speed(self):
        """Test that copper interfaces allow duplex and non-negative speed."""
        iface = Interface(
            device=self.device,
            name="eth1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,  # 1000BASE-T
            status=self.intf_status,
            speed=InterfaceSpeedChoices.SPEED_1G,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
        )
        # Should not raise
        iface.full_clean()

        iface.speed = 0
        iface.full_clean()

    def test_lag_allows_no_speed_or_duplex(self):
        """Test that LAG interfaces pass validation when speed and duplex are not set."""
        iface = Interface(
            device=self.device,
            name="Port-Channel1",
            type=InterfaceTypeChoices.TYPE_LAG,
            status=self.intf_status,
        )
        # Should not raise when speed and duplex are not set
        iface.full_clean()

    def test_optical_disallows_duplex_allows_speed(self):
        """Test that optical interfaces do not allow duplex and allow positive speed."""
        # Duplex set should error
        iface_bad = Interface(
            device=self.device,
            name="xe0",
            type=InterfaceTypeChoices.TYPE_10GE_SFP_PLUS,
            status=self.intf_status,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
        )
        with self.assertRaises(ValidationError) as cm:
            iface_bad.full_clean()
        self.assertIn("Duplex is only applicable to copper twisted-pair interfaces.", str(cm.exception))

        # Speed positive should pass
        iface_ok = Interface(
            device=self.device,
            name="xe1",
            type=InterfaceTypeChoices.TYPE_10GE_SFP_PLUS,
            status=self.intf_status,
            speed=InterfaceSpeedChoices.SPEED_10G,
        )
        iface_ok.full_clean()

    def test_changing_copper_interface_with_speed_and_duplex_to_optical_fails(self):
        """Test that changing a copper interface with speed and duplex to an optical interface fails."""

        with self.subTest("speed"):
            iface = Interface(
                device=self.device,
                name="eth3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=self.intf_status,
                speed=InterfaceSpeedChoices.SPEED_1G,
            )
            iface.full_clean()

            iface.type = InterfaceTypeChoices.TYPE_LAG
            with self.assertRaises(ValidationError) as cm:
                iface.full_clean()
            self.assertIn("Speed is not applicable to this interface type.", str(cm.exception))

        with self.subTest("duplex"):
            iface = Interface(
                device=self.device,
                name="eth3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=self.intf_status,
                duplex=InterfaceDuplexChoices.DUPLEX_FULL,
            )
            iface.full_clean()

            iface.type = InterfaceTypeChoices.TYPE_10GE_SFP_PLUS
            with self.assertRaises(ValidationError) as cm:
                iface.full_clean()
            self.assertIn("Duplex is only applicable to copper twisted-pair interfaces.", str(cm.exception))

        iface.type = InterfaceTypeChoices.TYPE_10GE_SFP_PLUS
        with self.assertRaises(ValidationError) as cm:
            iface.full_clean()
        self.assertIn("Duplex is only applicable to copper twisted-pair interfaces.", str(cm.exception))

    def test_error_raised_when_adding_port_type_to_virtual_or_wireless_interface(self):
        """Test that an error is raised when adding a port type to a virtual interface"""
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        interface.port_type = PortTypeChoices.TYPE_8P8C
        with self.assertRaises(ValidationError) as err:
            interface.validated_save()
        self.assertEqual(
            err.exception.message_dict["port_type"][0], "Virtual and wireless interfaces cannot have a port type."
        )

    def test_error_raised_when_adding_lag_to_virtual_interface(self):
        """Test that an error is raised when adding a lag to a virtual interface that is not a breakout subinterface"""
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=self.intf_status,
            role=self.intf_role,
        )
        interface.lag = self.lag_interface
        for parent_if, br_pos in [(None, None), (self.parent_interface, None), (None, 1)]:
            interface.parent_interface = parent_if
            interface.breakout_position = br_pos
            with self.assertRaises(ValidationError) as err:
                interface.validated_save()
            self.assertEqual(
                err.exception.message_dict["lag"][0],
                "Virtual interfaces other than breakout child interfaces cannot have a parent LAG interface.",
            )

    def test_adding_lag_for_virtual_breakout_interface(self):
        "Test that adding a lag to a virtual breakout subinterface is possible"
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=self.device,
            status=self.intf_status,
            role=self.intf_role,
            lag=self.lag_interface,
            parent_interface=self.parent_interface,
            breakout_position=1,
        )
        interface.full_clean()


class SoftwareImageFileTestCase(ModelTestCases.BaseModelTestCase):
    model = SoftwareImageFile

    def test_download_url_validation_behaviour(self):
        """
        Test that the `download_url` property behaves as expected in relation to laxURLField validation and
        the ALLOWED_URL_SCHEMES setting.
        """
        # Prepare prerequisite objects
        platform = Platform.objects.first()
        software_version_status = Status.objects.get_for_model(SoftwareVersion).first()
        software_image_file_status = Status.objects.get_for_model(SoftwareImageFile).first()
        software_version = SoftwareVersion.objects.create(
            platform=platform, version="Test version 1.0.0", status=software_version_status
        )

        # Test that the download_url field is correctly validated with the default ALLOWED_URL_SCHEMES setting
        for scheme in settings.ALLOWED_URL_SCHEMES:
            software_image = SoftwareImageFile(
                software_version=software_version,
                image_file_name=f"software_image_file_qs_test_{scheme}.bin",
                status=software_image_file_status,
                download_url=f"{scheme}://example.com/software_image_file_qs_test_1.bin",
            )
            try:
                software_image.validated_save()
            except ValidationError as e:
                self.fail(f"download_url Scheme {scheme} ValidationError: {e}")

        INVALID_SCHEMES = ["httpx", "rdp", "cryptoboi"]
        OVERRIDE_VALID_SCHEMES = ["sftp", "tftp", "https", "http", "newfs", "customfs"]
        # Invalid schemes should raise a ValidationError
        for scheme in INVALID_SCHEMES:
            software_image = SoftwareImageFile(
                software_version=software_version,
                image_file_name=f"software_image_file_qs_test_{scheme}2.bin",
                status=software_image_file_status,
                download_url=f"{scheme}://example.com/software_image_file_qs_test_2.bin",
            )
            with self.assertRaises(ValidationError) as err:
                software_image.validated_save()
            self.assertEqual(err.exception.message_dict["download_url"][0], "Enter a valid URL.")

        with override_settings(ALLOWED_URL_SCHEMES=OVERRIDE_VALID_SCHEMES):
            for scheme in OVERRIDE_VALID_SCHEMES:
                software_image = SoftwareImageFile(
                    software_version=software_version,
                    image_file_name=f"software_image_file_qs_test_{scheme}3.bin",
                    status=software_image_file_status,
                    download_url=f"{scheme}://example.com/software_image_file_qs_test_3.bin",
                )
                try:
                    software_image.validated_save()
                except ValidationError as e:
                    self.fail(f"download_url Scheme {scheme} ValidationError: {e}")

            for scheme in INVALID_SCHEMES:
                software_image = SoftwareImageFile(
                    software_version=software_version,
                    image_file_name=f"software_image_file_qs_test_{scheme}4.bin",
                    status=software_image_file_status,
                    download_url=f"{scheme}://example.com/software_image_file_qs_test_4.bin",
                )
                with self.assertRaises(ValidationError) as err:
                    software_image.validated_save()
                self.assertEqual(err.exception.message_dict["download_url"][0], "Enter a valid URL.")

    def test_queryset_get_for_object(self):
        """
        Test that the queryset get_for_object method returns the expected results for Device, DeviceType, InventoryItem and VirtualMachine
        """
        qs = SoftwareImageFile.objects.all()
        location = Location.objects.first()
        manufacturer = Manufacturer.objects.first()
        platform = Platform.objects.first()
        role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        software_version_status = Status.objects.get_for_model(SoftwareVersion).first()
        software_image_file_status = Status.objects.get_for_model(SoftwareImageFile).first()
        virtual_machine_status = Status.objects.get_for_model(VirtualMachine).first()

        software_versions = (
            SoftwareVersion.objects.create(
                platform=platform, version="Test version 1.0.0", status=software_version_status
            ),
            SoftwareVersion.objects.create(
                platform=platform, version="Test version 2.0.0", status=software_version_status
            ),
        )
        software_image_files = (
            SoftwareImageFile.objects.create(
                software_version=software_versions[0],
                image_file_name="software_image_file_qs_test_1.bin",
                status=software_image_file_status,
            ),
            SoftwareImageFile.objects.create(
                software_version=software_versions[0],
                image_file_name="software_image_file_qs_test_2.bin",
                status=software_image_file_status,
                default_image=True,
            ),
            SoftwareImageFile.objects.create(
                software_version=software_versions[1],
                image_file_name="software_image_file_qs_test_3.bin",
                status=software_image_file_status,
            ),
            SoftwareImageFile.objects.create(
                software_version=software_versions[1],
                image_file_name="software_image_file_qs_test_4.bin",
                status=software_image_file_status,
            ),
        )

        device_types = (
            DeviceType.objects.create(
                manufacturer=manufacturer,
                model="Test SoftwareImageFileQs Device Type 1",
            ),
            DeviceType.objects.create(
                manufacturer=manufacturer,
                model="Test SoftwareImageFileQs Device Type 2",
            ),
        )
        device_types[0].software_image_files.set(software_image_files[0:2])
        device_types[1].software_image_files.set(software_image_files[2:4])

        # This should only return the device types with a direct m2m relationship to the software image files
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(device_types[0]), software_image_files[0:2])
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(device_types[1]), software_image_files[2:4])

        devices = (
            Device.objects.create(
                device_type=device_types[0],
                role=role,
                name="Test SoftwareImageFileQs Device1",
                location=location,
                status=device_status,
                software_version=software_versions[0],
            ),
            Device.objects.create(
                device_type=device_types[1],
                role=role,
                name="Test SoftwareImageFileQs Device2",
                location=location,
                status=device_status,
                software_version=software_versions[0],
            ),
        )

        # Only return the software image files associated with the device's software version and device type
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(devices[0]), software_image_files[0:2])

        # When the device's software image files are overridden with the direct m2m relationship, return those
        devices[1].software_image_files.set(software_image_files[1:3])
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(devices[1]), software_image_files[1:3])

        # If no device types are associated with the software image files, return the default software image file
        device_types[0].software_image_files.clear()
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(devices[0]), [software_image_files[1]])

        inventory_items = (
            InventoryItem.objects.create(
                device=devices[0],
                name="Test SoftwareImageFileQs Inventory Item 1",
                software_version=software_versions[0],
            ),
            InventoryItem.objects.create(
                device=devices[1],
                name="Test SoftwareImageFileQs Inventory Item 2",
                software_version=software_versions[1],
            ),
        )

        # Only return the software image files associated with the inventory item's software version
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(inventory_items[0]), software_image_files[0:2])

        # When the inventory item's software image files are overridden with the direct m2m relationship, return those
        inventory_items[1].software_image_files.set(software_image_files[1:3])
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(inventory_items[1]), software_image_files[1:3])

        cluster_type = ClusterType.objects.create(name="Test SoftwareImageFileQs Cluster Type 1")
        cluster = Cluster.objects.create(name="Test SoftwareImageFileQs Cluster 1", cluster_type=cluster_type)
        virtual_machines = (
            VirtualMachine.objects.create(
                cluster=cluster,
                name="Test SoftwareImageFileQs Virtual Machine 1",
                status=virtual_machine_status,
                software_version=software_versions[0],
            ),
            VirtualMachine.objects.create(
                cluster=cluster,
                name="Test SoftwareImageFileQs Virtual Machine 2",
                status=virtual_machine_status,
                software_version=software_versions[1],
            ),
        )

        # Only return the software image files associated with the virtual machine's software version
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(virtual_machines[0]), software_image_files[0:2])

        # When the virtual machine's software image files are overridden with the direct m2m relationship, return those
        virtual_machines[1].software_image_files.set(software_image_files[1:3])
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(virtual_machines[1]), software_image_files[1:3])

        with self.assertRaises(TypeError):
            qs.get_for_object(Circuit)


class SoftwareVersionTestCase(ModelTestCases.BaseModelTestCase):
    model = SoftwareVersion

    def test_queryset_get_for_object(self):
        """
        Test that the queryset get_for_object method returns the expected results for Device, DeviceType, InventoryItem and VirtualMachine
        """
        qs = SoftwareVersion.objects.all()

        # Only return the device types with a direct m2m relationship to the version's software image files
        device_type = DeviceType.objects.filter(software_image_files__isnull=False).first()
        self.assertIsNotNone(device_type)
        self.assertQuerySetEqualAndNotEmpty(
            qs.get_for_object(device_type), qs.filter(software_image_files__device_types=device_type)
        )

        # Only return the software version set on the device's software_version foreign key
        device = Device.objects.filter(software_version__isnull=False).first()
        self.assertIsNotNone(device)
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(device), [device.software_version])

        # Only return the software version set on the inventory item's software_version foreign key
        software_version = SoftwareVersion.objects.first()
        inventory_item = InventoryItem.objects.create(
            device=device,
            name="Test SoftwareVersionQs Inventory Item 1",
            software_version=software_version,
        )
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(inventory_item), [inventory_item.software_version])

        # Only return the software version set on the virtual machine's software_version foreign key
        cluster_type = ClusterType.objects.create(name="Test SoftwareImageFileQs Cluster Type 1")
        cluster = Cluster.objects.create(name="Test SoftwareImageFileQs Cluster 1", cluster_type=cluster_type)
        virtual_machine = VirtualMachine.objects.create(
            cluster=cluster,
            name="Test SoftwareImageFileQs Virtual Machine",
            status=Status.objects.get_for_model(VirtualMachine).first(),
            software_version=software_version,
        )
        self.assertQuerySetEqualAndNotEmpty(qs.get_for_object(virtual_machine), [virtual_machine.software_version])

        with self.assertRaises(TypeError):
            qs.get_for_object(Circuit)


class ControllerTestCase(ModelTestCases.BaseModelTestCase):
    model = Controller

    def test_device_or_device_redundancy_group_validation(self):
        """Ensure a controller cannot be linked to both a device and a device redundancy group."""
        controller = Controller(
            name="Controller testing Device and Device Redundancy Group exclusivity",
            status=Status.objects.get_for_model(Controller).first(),
            role=Role.objects.get_for_model(Controller).first(),
            location=Location.objects.first(),
            controller_device=Device.objects.first(),
            controller_device_redundancy_group=DeviceRedundancyGroup.objects.first(),
        )
        with self.assertRaises(ValidationError) as error:
            controller.validated_save()
        self.assertEqual(
            error.exception.message_dict["controller_device"][0],
            "Cannot assign both a device and a device redundancy group to a controller.",
        )

    def test_location_content_type_validation(self):
        """Ensure a controller cannot be linked to a location of the wrong type."""
        location_type = LocationType.objects.create(name="Location type without content type")
        location = Location.objects.create(
            name="Location testing Location content type",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        controller = Controller.objects.first()
        controller.location = location
        with self.assertRaises(ValidationError) as error:
            controller.validated_save()
        self.assertEqual(
            error.exception.message_dict["location"][0],
            f'Controllers may not associate to locations of type "{location_type}".',
        )


class ControllerManagedDeviceGroupTestCase(ModelTestCases.BaseModelTestCase):
    model = ControllerManagedDeviceGroup

    def test_controller_matches_parent(self):
        """Ensure a controller device group cannot be linked to a controller that does not match its parent."""
        controllers = iter(Controller.objects.all())
        parent_group = ControllerManagedDeviceGroup(
            name="Parent Group testing Controller match",
            controller=next(controllers),
        )
        parent_group.validated_save()

        child_group = ControllerManagedDeviceGroup(
            name="Child Group testing Controller match",
            controller=next(controllers),
            parent=parent_group,
        )
        self.assertNotEqual(parent_group.controller, child_group.controller, "Controllers should be different")

        with self.assertRaises(ValidationError) as error:
            child_group.validated_save()
        self.assertEqual(
            error.exception.message_dict["controller"][0],
            "Controller device group must have the same controller as the parent group.",
        )

    def test_parent_controller_change(self):
        """Ensure the controller of a parent group is updated in all descendant groups."""
        controller1, controller2 = Controller.objects.all()[:2]
        self.assertNotEqual(controller1, controller2, "Controllers should be different")

        parent_group = ControllerManagedDeviceGroup.objects.create(
            name="Parent Group testing Controller match",
            controller=controller1,
        )
        child_group1 = ControllerManagedDeviceGroup.objects.create(
            name="Child Group 1 testing Controller match",
            controller=controller1,
            parent=parent_group,
        )
        child_group2 = ControllerManagedDeviceGroup.objects.create(
            name="Child Group 2 testing Controller match",
            controller=controller1,
            parent=child_group1,
        )

        parent_group = ControllerManagedDeviceGroup.objects.get(pk=parent_group.pk)
        parent_group.controller = controller2
        parent_group.save()

        self.assertEqual(
            ControllerManagedDeviceGroup.objects.get(pk=parent_group.pk).controller,
            controller2,
            "Parent group controller should have been updated",
        )
        self.assertEqual(
            ControllerManagedDeviceGroup.objects.get(pk=child_group1.pk).controller,
            controller2,
            "Child group 1 controller should have been updated",
        )
        self.assertEqual(
            ControllerManagedDeviceGroup.objects.get(pk=child_group2.pk).controller,
            controller2,
            "Child group 2 controller should have been updated",
        )


class ModuleBayTestCase(ModularDeviceComponentTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ModuleBay
    device_field = "parent_device"  # field name for the parent device
    module_field = "parent_module"  # field name for the parent module

    @classmethod
    def setUpTestData(cls):
        cls.device = Device.objects.first()
        cls.device.module_bays.all().delete()
        cls.module = Module.objects.first()
        cls.module.module_bays.all().delete()

    def test_parent_property(self):
        """Assert that the parent property walks up the inheritance tree of Device -> ModuleBay -> Module -> ModuleBay."""
        module_type = ModuleType.objects.first()
        status = Status.objects.get_for_model(Module).first()

        parent_module_bay = ModuleBay.objects.create(
            parent_device=self.device,
            name="1111",
            position="1111",
        )
        module = Module.objects.create(
            module_type=module_type,
            parent_module_bay=parent_module_bay,
            status=status,
        )
        child_module_bay = ModuleBay.objects.create(
            parent_module=module,
            name="1111",
            position="1111",
        )
        child_module = Module.objects.create(
            module_type=module_type,
            parent_module_bay=child_module_bay,
            status=status,
        )
        grandchild_module_bay = ModuleBay.objects.create(
            parent_module=child_module,
            name="1111",
            position="1111",
        )

        self.assertEqual(parent_module_bay.parent, self.device)
        self.assertEqual(child_module_bay.parent, self.device)
        self.assertEqual(grandchild_module_bay.parent, self.device)

        # Remove the module from the module bay and put it in storage
        module.parent_module_bay = None
        module.location = Location.objects.get_for_model(Module).first()
        module.save()

        parent_module_bay.refresh_from_db()
        child_module_bay.refresh_from_db()
        grandchild_module_bay.refresh_from_db()

        self.assertEqual(parent_module_bay.parent, self.device)
        self.assertIsNone(child_module_bay.parent)
        self.assertIsNone(grandchild_module_bay.parent)

    def test_position_value_auto_population(self):
        """
        Assert that the value of the module bay position is auto-populated by its name if position is not provided by the user.
        """

        module_bay = ModuleBay.objects.create(
            parent_device=self.device,
            name="1111",
        )
        module_bay.validated_save()
        self.assertEqual(module_bay.position, module_bay.name)
        # Test the default value is overriden if the user provides a position value.
        module_bay.position = "1222"
        module_bay.validated_save()
        self.assertEqual(module_bay.position, "1222")


class ModuleBayTemplateTestCase(ModularDeviceComponentTemplateTestCaseMixin, ModelTestCases.BaseModelTestCase):
    model = ModuleBayTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        cls.device_type = cls.device = DeviceType.objects.create(
            manufacturer=manufacturer, model="Test ModuleBayTemplate DT1"
        )
        cls.module_type = cls.module = ModuleType.objects.create(
            manufacturer=manufacturer, model="Test ModuleBayTemplate MT1"
        )

        # Create some instances for the generic natural key tests to use
        ModuleBayTemplate.objects.create(
            device_type=cls.device_type,
            name="2222",
            position="2222",
        )
        ModuleBayTemplate.objects.create(
            device_type=cls.device_type,
            name="3333",
            position="3333",
        )
        ModuleBayTemplate.objects.create(
            module_type=cls.module_type,
            name="3333",
            position="3333",
        )
        ModuleBayTemplate.objects.create(
            module_type=cls.module_type,
            name="4444",
            position="4444",
        )

    def test_parent_property(self):
        module_bay_template = ModuleBayTemplate.objects.create(
            device_type=self.device_type,
            name="1111",
            position="1111",
        )
        self.assertEqual(module_bay_template.parent, self.device_type)

        module_bay_template = ModuleBayTemplate.objects.create(
            module_type=self.module_type,
            name="1111",
            position="1111",
        )
        self.assertEqual(module_bay_template.parent, self.module_type)


class ModuleTestCase(ModelTestCases.BaseModelTestCase):
    model = Module

    @classmethod
    def setUpTestData(cls):
        cls.device = Device.objects.filter(module_bays__isnull=True).first()
        manufacturer = Manufacturer.objects.first()
        cls.module_type = ModuleType.objects.create(manufacturer=manufacturer, model="module model tests")
        cls.location = Location.objects.get_for_model(Module).first()
        cls.status = Status.objects.get_for_model(Module).first()

        # Create ModuleType components
        ConsolePortTemplate.objects.create(module_type=cls.module_type, name="Console Port 1")
        ConsoleServerPortTemplate.objects.create(module_type=cls.module_type, name="Console Server Port 1")

        ppt = PowerPortTemplate.objects.create(
            module_type=cls.module_type,
            name="Power Port 1",
            maximum_draw=1000,
            allocated_draw=500,
        )

        PowerOutletTemplate.objects.create(
            module_type=cls.module_type,
            name="Power Outlet 1",
            power_port_template=ppt,
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A,
        )

        InterfaceTemplate.objects.create(
            module_type=cls.module_type,
            name="Interface {module.parent.parent}/{module.parent}/{module}",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )

        rpt = RearPortTemplate.objects.create(
            module_type=cls.module_type,
            name="Rear Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            positions=8,
        )

        FrontPortTemplate.objects.create(
            module_type=cls.module_type,
            name="Front Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rpt,
            rear_port_position=2,
        )

        ModuleBayTemplate.objects.create(module_type=cls.module_type, position="1111", name="slot 1")

        cls.module = Module.objects.create(
            module_type=cls.module_type,
            location=cls.location,
            status=cls.status,
        )
        cls.module_bay = cls.module.module_bays.first()

    def test_parent_validation_module_bay_and_location(self):
        """Assert that a module must have a parent module bay or location but not both."""
        module = Module(
            module_type=self.module_type,
            parent_module_bay=self.module_bay,
            location=self.location,
            status=self.status,
        )

        with self.assertRaises(ValidationError):
            module.full_clean()

    def test_parent_validation_no_module_bay_or_location(self):
        """Assert that a module must have a parent module bay or location but not both."""
        module = Module(
            module_type=self.module_type,
            status=self.status,
        )

        with self.assertRaises(ValidationError):
            module.full_clean()

    def test_parent_validation_succeeds(self):
        """Assert that a module must have a parent module bay or location but not both."""
        with self.subTest("Module with a parent module bay"):
            module = Module(
                module_type=self.module_type,
                parent_module_bay=self.module_bay,
                status=self.status,
            )

            module.full_clean()
            module.save()

        with self.subTest("Module with a parent location"):
            module = Module(
                module_type=self.module_type,
                location=self.location,
                status=self.status,
            )

            module.full_clean()
            module.save()

    def test_device_property(self):
        """Assert that the device property walks up the inheritance tree of Device -> ModuleBay -> Module -> ModuleBay."""
        parent_module_bay = ModuleBay.objects.create(
            parent_device=self.device,
            position="1111",
        )

        parent_module = Module.objects.create(
            module_type=self.module_type,
            parent_module_bay=parent_module_bay,
            status=self.status,
        )

        child_module_bay = parent_module.module_bays.first()
        child_module = Module.objects.create(
            module_type=self.module_type,
            parent_module_bay=child_module_bay,
            status=self.status,
        )
        grandchild_module_bay = child_module.module_bays.first()
        grandchild_module = Module.objects.create(
            module_type=self.module_type,
            parent_module_bay=grandchild_module_bay,
            status=self.status,
        )

        self.assertEqual(parent_module.device, self.device)
        self.assertEqual(child_module.device, self.device)
        self.assertEqual(grandchild_module.device, self.device)

        # Remove the module from the module bay and put it in storage
        parent_module.parent_module_bay = None
        parent_module.location = self.location
        parent_module.save()

        parent_module.refresh_from_db()
        child_module.refresh_from_db()
        grandchild_module.refresh_from_db()

        self.assertIsNone(parent_module.device)
        self.assertIsNone(child_module.device)
        self.assertIsNone(grandchild_module.device)

    def test_null_serial_asset_tag(self):
        """Assert that the serial and asset_tag fields are converted to None if a blank string is supplied."""
        module = Module.objects.create(
            module_type=self.module_type,
            status=self.status,
            parent_module_bay=self.module_bay,
            serial="",
            asset_tag="",
        )

        module.refresh_from_db()

        self.assertIsNone(module.serial)
        self.assertIsNone(module.asset_tag)

        module.delete()
        module = Module.objects.create(
            module_type=self.module_type,
            status=self.status,
            parent_module_bay=self.module_bay,
        )

        module.refresh_from_db()

        self.assertIsNone(module.serial)
        self.assertIsNone(module.asset_tag)

    def test_module_components_created(self):
        module = Module(
            location=self.location,
            module_type=self.module_type,
            status=self.status,
        )
        module.validated_save()
        self.assertEqual(module.console_ports.count(), self.module_type.console_port_templates.count())
        self.assertEqual(module.console_server_ports.count(), self.module_type.console_server_port_templates.count())
        self.assertEqual(module.power_ports.count(), self.module_type.power_port_templates.count())
        self.assertEqual(module.power_outlets.count(), self.module_type.power_outlet_templates.count())
        self.assertEqual(module.interfaces.count(), self.module_type.interface_templates.count())
        self.assertEqual(module.front_ports.count(), self.module_type.front_port_templates.count())
        self.assertEqual(module.rear_ports.count(), self.module_type.rear_port_templates.count())
        self.assertEqual(module.module_bays.count(), self.module_type.module_bay_templates.count())

        ConsolePort.objects.get(module=module, name="Console Port 1")

        ConsoleServerPort.objects.get(module=module, name="Console Server Port 1")

        pp = PowerPort.objects.get(module=module, name="Power Port 1", maximum_draw=1000, allocated_draw=500)

        PowerOutlet.objects.get(
            module=module,
            name="Power Outlet 1",
            power_port=pp,
            feed_leg=PowerOutletFeedLegChoices.FEED_LEG_A,
        )

        Interface.objects.get(
            module=module,
            name="Interface {module.parent.parent}/{module.parent}/{module}",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mgmt_only=True,
        )

        rp = RearPort.objects.get(module=module, name="Rear Port 1", type=PortTypeChoices.TYPE_8P8C, positions=8)

        FrontPort.objects.get(
            module=module,
            name="Front Port 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port=rp,
            rear_port_position=2,
        )

        ModuleBay.objects.get(parent_module=module, position="1111")

    def test_module_infinite_recursion_self_parent(self):
        """Assert that a module cannot be its own parent."""
        module = Module.objects.create(
            location=self.location,
            module_type=self.module_type,
            status=self.status,
        )
        module_bay = module.module_bays.first()
        module.parent_module_bay = module_bay

        with self.assertRaises(ValidationError) as context:
            module.save()
        self.assertEqual(context.exception.message, "Creating this instance would cause an infinite loop.")

    def test_module_infinite_recursion_ancestor(self):
        """Assert that a module cannot be its own ancestor."""
        parent_module = Module.objects.create(
            module_type=self.module_type,
            location=self.location,
            status=self.status,
        )
        parent_module_bay = parent_module.module_bays.first()
        child_module = Module.objects.create(
            module_type=self.module_type,
            parent_module_bay=parent_module_bay,
            status=self.status,
        )
        child_module_bay = child_module.module_bays.first()
        parent_module.parent_module_bay = child_module_bay
        parent_module.location = None

        with self.assertRaises(ValidationError) as context:
            parent_module.save()

        self.assertEqual(context.exception.message, "Creating this instance would cause an infinite loop.")

    def test_render_component_names(self):
        """Test that creating a Module with components properly renders the {module} and {module.parent} variables."""
        grandparent_module = Module.objects.create(
            module_type=self.module_type,
            location=self.location,
            status=self.status,
        )
        grandparent_module_bay = grandparent_module.module_bays.first()
        grandparent_module_bay.position = "3"
        grandparent_module_bay.save()
        parent_module = Module.objects.create(
            parent_module_bay=grandparent_module.module_bays.first(),
            module_type=self.module_type,
            status=self.status,
        )
        parent_module.clean()
        parent_module_bay = parent_module.module_bays.first()
        parent_module_bay.position = "2"
        parent_module_bay.save()
        child_module = Module.objects.create(
            parent_module_bay=parent_module.module_bays.first(),
            module_type=self.module_type,
            status=self.status,
        )
        child_module.clean()

        self.assertEqual(
            grandparent_module.interfaces.first().name, "Interface {module.parent.parent}/{module.parent}/{module}"
        )
        self.assertEqual(parent_module.interfaces.first().name, "Interface {module.parent.parent}/{module.parent}/3")
        self.assertEqual(child_module.interfaces.first().name, "Interface {module.parent.parent}/3/2")

        # Moving the grandparent module out of inventory populates the template variables on all descendant interfaces
        grandparent_module.parent_module_bay = self.module_bay
        grandparent_module.location = None
        grandparent_module.validated_save()
        module_bay_position = self.module_bay.position
        self.assertEqual(
            grandparent_module.interfaces.first().name,
            "Interface {module.parent.parent}/{module.parent}/" + module_bay_position,
        )
        self.assertEqual(
            parent_module.interfaces.first().name, "Interface {module.parent.parent}/" + module_bay_position + "/3"
        )
        self.assertEqual(child_module.interfaces.first().name, "Interface " + module_bay_position + "/3/2")

    def test_module_manufacturer_constraint_requires_first_party_false(self):
        """Test that modules are allowed when requires_first_party_modules is False, regardless of manufacturer."""
        manufacturer = Manufacturer.objects.create(name="Different Manufacturer")
        module_type = ModuleType.objects.create(manufacturer=manufacturer, model="Different Module")
        module_bay = ModuleBay.objects.create(
            parent_device=self.device, position="test1", requires_first_party_modules=False
        )
        module = Module(
            module_type=module_type,
            parent_module_bay=module_bay,
            status=self.status,
        )

        module.full_clean()
        module.save()

    def test_module_manufacturer_constraint_device_parent_same_manufacturer(self):
        """Test that modules are allowed when requires_first_party_modules is True and manufacturers match."""
        device_manufacturer = self.device.device_type.manufacturer
        module_type = ModuleType.objects.create(manufacturer=device_manufacturer, model="Same Manufacturer Module")
        module_bay = ModuleBay.objects.create(
            parent_device=self.device, position="test2", requires_first_party_modules=True
        )
        module = Module(
            module_type=module_type,
            parent_module_bay=module_bay,
            status=self.status,
        )

        module.full_clean()
        module.save()

    def test_module_manufacturer_constraint_device_parent_different_manufacturer(self):
        """Test that modules are rejected when requires_first_party_modules is True and manufacturers don't match."""
        manufacturer = Manufacturer.objects.create(name="Different Manufacturer")
        module_type = ModuleType.objects.create(manufacturer=manufacturer, model="Different Module")
        module_bay = ModuleBay.objects.create(
            parent_device=self.device, position="test3", requires_first_party_modules=True
        )
        module = Module(
            module_type=module_type,
            parent_module_bay=module_bay,
            status=self.status,
        )

        with self.assertRaises(ValidationError) as context:
            module.full_clean()

        self.assertIn("module_type", context.exception.message_dict)
        self.assertIn(
            "The selected module bay requires a module type from the same manufacturer as the parent device or module",
            context.exception.message_dict["module_type"],
        )

    def test_module_manufacturer_constraint_module_parent_same_manufacturer(self):
        """Test that modules are allowed when requires_first_party_modules is True and manufacturers match."""
        manufacturer = Manufacturer.objects.create(name="Parent Manufacturer")
        parent_module_type = ModuleType.objects.create(manufacturer=manufacturer, model="Parent Module")
        ModuleBayTemplate.objects.create(module_type=parent_module_type, position="child1")

        parent_module = Module.objects.create(
            module_type=parent_module_type,
            location=self.location,
            status=self.status,
        )
        child_module_type = ModuleType.objects.create(manufacturer=manufacturer, model="Child Module")
        parent_module_bay = parent_module.module_bays.first()
        parent_module_bay.requires_first_party_modules = True
        parent_module_bay.save()

        child_module = Module(
            module_type=child_module_type,
            parent_module_bay=parent_module_bay,
            status=self.status,
        )

        child_module.full_clean()
        child_module.save()

    def test_module_manufacturer_constraint_module_parent_different_manufacturer(self):
        """Test that modules are rejected when requires_first_party_modules is True and manufacturers don't match."""
        parent_manufacturer = Manufacturer.objects.create(name="Parent Manufacturer")
        parent_module_type = ModuleType.objects.create(manufacturer=parent_manufacturer, model="Parent Module")
        ModuleBayTemplate.objects.create(module_type=parent_module_type, position="child2")

        parent_module = Module.objects.create(
            module_type=parent_module_type,
            location=self.location,
            status=self.status,
        )
        child_manufacturer = Manufacturer.objects.create(name="Child Manufacturer")
        child_module_type = ModuleType.objects.create(manufacturer=child_manufacturer, model="Child Module")
        parent_module_bay = parent_module.module_bays.first()
        parent_module_bay.requires_first_party_modules = True
        parent_module_bay.save()

        child_module = Module(
            module_type=child_module_type,
            parent_module_bay=parent_module_bay,
            status=self.status,
        )

        with self.assertRaises(ValidationError) as context:
            child_module.full_clean()

        self.assertIn("module_type", context.exception.message_dict)
        self.assertIn(
            "The selected module bay requires a module type from the same manufacturer as the parent device or module",
            context.exception.message_dict["module_type"],
        )

    def test_module_manufacturer_constraint_no_parent_module_bay(self):
        """Test that manufacturer constraint validation is skipped when parent_module_bay is None."""
        manufacturer = Manufacturer.objects.create(name="Any Manufacturer")
        module_type = ModuleType.objects.create(manufacturer=manufacturer, model="Any Module")
        module = Module(
            module_type=module_type,
            location=self.location,
            status=self.status,
        )

        module.full_clean()
        module.save()

    def test_module_get_cables(self):
        """Test Module.get_cables() returns the Cables connected to the module's components."""
        interface_status = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        cables = []
        for i in range(2):
            module_interface = Interface.objects.create(
                module=self.module,
                name=f"Module Interface {i}",
                status=interface_status,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
            peer_interface = Interface.objects.create(
                device=self.device,
                name=f"Module cable peer {i}",
                status=interface_status,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
            cable = Cable(status=cable_status)
            cable.validated_save()
            cable.add_termination(module_interface, "A")
            cable.add_termination(peer_interface, "B")
            cables.append(cable)
        Interface.objects.create(
            module=self.module,
            name="Module Interface uncabled",
            status=interface_status,
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
        )

        self.assertQuerysetEqualAndNotEmpty(self.module.get_cables(), cables, ordered=False)
        self.assertEqual(set(self.module.get_cables(pk_list=True)), {cable.pk for cable in cables})


class ModuleTypeTestCase(ModelTestCases.BaseModelTestCase):
    model = ModuleType

    def test_image_replaced_on_save_deletes_old_file(self):
        """Replacing a front/rear image on a DB-loaded ModuleType should delete the old file."""
        manufacturer = Manufacturer.objects.first()
        ModuleType.objects.create(
            manufacturer=manufacturer,
            model="Image Replacement Test",
        )
        # Load from DB so from_db() populates _original_front_image/_original_rear_image.
        module_type = ModuleType.objects.get(model="Image Replacement Test")

        # Simulate previously-stored images by patching the tracked originals directly,
        # avoiding real filesystem I/O while still exercising the save() cleanup path.
        old_front = MagicMock()
        old_rear = MagicMock()
        module_type._original_front_image = old_front
        module_type._original_rear_image = old_rear

        # Save without changing images; the empty FieldFiles differ from the mocked originals,
        # so the cleanup logic should call delete() on both.
        module_type.save()

        old_front.delete.assert_called_once_with(save=False)
        old_rear.delete.assert_called_once_with(save=False)

        module_type.delete()

    def test_images_deleted_on_model_delete(self):
        """Deleting a ModuleType should delete any associated image files."""
        manufacturer = Manufacturer.objects.first()
        module_type = ModuleType.objects.create(
            manufacturer=manufacturer,
            model="Image Deletion Test",
        )
        mock_front = MagicMock()
        mock_rear = MagicMock()

        with (
            patch.object(type(module_type), "front_image", new_callable=PropertyMock, return_value=mock_front),
            patch.object(type(module_type), "rear_image", new_callable=PropertyMock, return_value=mock_rear),
        ):
            module_type.delete()
            mock_front.delete.assert_called_once_with(save=False)
            mock_rear.delete.assert_called_once_with(save=False)

    def test_weight_requires_unit(self):
        """A weight set without a unit is rejected."""
        module_type = ModuleType(
            manufacturer=Manufacturer.objects.first(), model="No weight unit", weight=Decimal("1.50")
        )
        with self.assertRaises(ValidationError) as cm:
            module_type.full_clean()
        self.assertIn("weight_unit", cm.exception.message_dict)

    def test_weight_unit_without_weight_is_cleared(self):
        """A weight unit set without a weight is discarded."""
        module_type = ModuleType(
            manufacturer=Manufacturer.objects.first(),
            model="Weight unit only",
            weight_unit=WeightUnitChoices.UNIT_GRAM,
        )
        module_type.validated_save()
        self.assertEqual(module_type.weight_unit, "")

    def test_float_weight_is_accepted(self):
        """A weight assigned as a float, as when loaded from YAML or JSON, is stored as the equivalent decimal."""
        module_type = ModuleType(
            manufacturer=Manufacturer.objects.first(),
            model="Float weight",
            weight=33.33,
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        module_type.validated_save()
        module_type.refresh_from_db()
        self.assertEqual(module_type.weight, Decimal("33.33"))

    def test_to_yaml_weight(self):
        """The devicetype-library YAML export includes the weight with its unit when it is set."""
        module_type = ModuleType.objects.create(
            manufacturer=Manufacturer.objects.first(),
            model="Weighed module",
            weight=Decimal("0.45"),
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        data = yaml.safe_load(module_type.to_yaml())
        self.assertEqual(data["weight"], 0.45)
        self.assertEqual(data["weight_unit"], WeightUnitChoices.UNIT_KILOGRAM)

        module_type.weight = None
        module_type.validated_save()
        data = yaml.safe_load(module_type.to_yaml())
        self.assertNotIn("weight", data)
        self.assertNotIn("weight_unit", data)


class VirtualDeviceContextTestCase(ModelTestCases.BaseModelTestCase):
    model = VirtualDeviceContext

    def test_assigning_primary_ip(self):
        device = Device.objects.first()
        vdc_status = Status.objects.get_for_model(VirtualDeviceContext).first()
        vdc = VirtualDeviceContext(
            device=device,
            status=vdc_status,
            identifier=100,
            name="Test VDC 1",
        )
        vdc.validated_save()

        ip_v4 = IPAddress.objects.filter(ip_version=4).first()
        ip_v6 = IPAddress.objects.filter(ip_version=6).first()

        vdc.primary_ip4 = ip_v6
        with self.assertRaises(ValidationError) as err:
            vdc.validated_save()
        self.assertIn(
            f"{ip_v6} is not an IPv4 address",
            str(err.exception),
        )

        vdc.primary_ip4 = None
        vdc.primary_ip6 = ip_v4
        with self.assertRaises(ValidationError) as err:
            vdc.validated_save()
        self.assertIn(
            f"{ip_v4} is not an IPv6 address",
            str(err.exception),
        )

        namespace = Namespace.objects.create(name="test_name_space")
        Prefix.objects.create(
            prefix="10.1.1.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        vdc.primary_ip6 = None
        vdc.primary_ip4 = IPAddress.objects.create(
            address="10.1.1.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        with self.assertRaises(ValidationError) as err:
            vdc.validated_save()
        self.assertIn(
            f"The specified IP address ({vdc.primary_ip4}) is not assigned to this virtual device context.",
            str(err.exception),
        )

        with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
            vdc.validated_save()

        # An IP address on one of the parent device's interfaces is only valid once that interface is in the VDC
        interface = Interface.objects.create(
            name="Primary IP Test Interface",
            device=device,
            status=Status.objects.get_for_model(Interface).first(),
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
        )
        vdc.primary_ip4 = IPAddress.objects.create(
            address="10.1.1.2/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        interface.add_ip_addresses(vdc.primary_ip4)
        with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
            with self.assertRaisesMessage(
                ValidationError,
                f"The specified IP address ({vdc.primary_ip4}) is assigned to an interface that does not belong to "
                "this virtual device context.",
            ):
                vdc.validated_save()

        vdc.interfaces.add(interface)
        vdc.validated_save()

    def test_interfaces_validation_logic(self):
        """Assert Virtual Device COntext raises error when adding interfaces that do not belong to same device as the VDC's device."""
        device = Device.objects.first()
        interface = Interface.objects.create(
            name="Int1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            device=device,
            status=Status.objects.get_for_model(Interface).first(),
            role=Role.objects.get_for_model(Interface).first(),
        )
        vdc = VirtualDeviceContext.objects.create(
            name="Sample VDC",
            device=Device.objects.exclude(pk=device.pk).first(),
            identifier=99,  # factory creates identifiers starting from 100
            status=Status.objects.get_for_model(VirtualDeviceContext).first(),
        )

        with self.assertRaises(ValidationError) as err:
            vdc.interfaces.add(interface)
        self.assertEqual(
            err.exception.message_dict["interfaces"][0],
            f"Interfaces with names {[interface.name]} must all belong to the "
            f"same device as the Virtual Device Context's device.",
        )

    def test_modifying_vdc_device_not_allowed(self):
        vdc = VirtualDeviceContext.objects.first()
        old_device = vdc.device
        new_device = Device.objects.exclude(pk=old_device.pk).first()
        with self.assertRaises(ValidationError) as err:
            vdc.device = new_device
            vdc.validated_save()

        self.assertIn("Virtual Device Context's device cannot be changed once created", str(err.exception))


class ModuleFamilyTestCase(ModelTestCases.BaseModelTestCase):
    """Test cases for the ModuleFamily model."""

    model = ModuleFamily

    def setUp(self):
        """Create a ModuleFamily for use in test methods."""
        self.module_family = ModuleFamily.objects.create(
            name="Test Module Family", description="A module family for testing"
        )

    def test_create_modulefamily(self):
        """Test the creation of a ModuleFamily instance."""
        self.assertEqual(self.module_family.name, "Test Module Family")
        self.assertEqual(self.module_family.description, "A module family for testing")

    def test_modulefamily_str(self):
        """Test string representation of ModuleFamily."""
        self.assertEqual(str(self.module_family), "Test Module Family")


class DeviceClusterAssignmentTestCase(ModelTestCases.BaseModelTestCase):
    model = DeviceClusterAssignment

    @classmethod
    def setUpTestData(cls):
        # Create necessary objects for testing
        cls.device_role = Role.objects.get_for_model(Device).first()
        cls.device_status = Status.objects.get_for_model(Device).first()
        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        cls.manufacturer = Manufacturer.objects.first()
        cls.device_type = DeviceType.objects.create(
            manufacturer=cls.manufacturer,
            model="Test Device Type 1",
        )
        cls.devices = (
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                name="Test Device 1",
                location=cls.location,
                status=cls.device_status,
            ),
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                name="Test Device 2",
                location=cls.location,
                status=cls.device_status,
            ),
        )
        cls.cluster_type = ClusterType.objects.create(name="Test Cluster Type")
        cls.clusters = (
            Cluster.objects.create(name="Test Cluster 1", cluster_type=cls.cluster_type),
            Cluster.objects.create(name="Test Cluster 2", cluster_type=cls.cluster_type),
        )
        cls.assignment = DeviceClusterAssignment.objects.create(
            device=cls.devices[0],
            cluster=cls.clusters[0],
        )

    def test_create_device_cluster_assignment(self):
        """Test creating a device-cluster assignment."""
        assignment = DeviceClusterAssignment(
            device=self.devices[1],
            cluster=self.clusters[0],
        )
        assignment.validated_save()
        self.assertTrue(
            DeviceClusterAssignment.objects.filter(
                device=self.devices[1],
                cluster=self.clusters[0],
            ).exists()
        )
        self.assertEqual(self.devices[1].clusters.count(), 1)
        self.assertEqual(self.devices[1].clusters.first(), self.clusters[0])
        self.assertEqual(self.clusters[0].devices.count(), 2)
        self.assertIn(self.devices[0], self.clusters[0].devices.all())
        self.assertIn(self.devices[1], self.clusters[0].devices.all())

    def test_uniqueness_constraint(self):
        """Test that a device can't be assigned to the same cluster twice."""
        duplicate_assignment = DeviceClusterAssignment(
            device=self.devices[0],
            cluster=self.clusters[0],
        )
        with self.assertRaises(ValidationError):
            duplicate_assignment.full_clean()
        with self.assertRaises(IntegrityError):
            duplicate_assignment.save()

    def test_cascade_on_delete(self):
        """Test that assignments are deleted when either the device or cluster is deleted."""
        new_assignment = DeviceClusterAssignment.objects.create(
            device=self.devices[1],
            cluster=self.clusters[1],
        )
        self.assertTrue(DeviceClusterAssignment.objects.filter(id=new_assignment.id).exists())
        self.devices[1].delete()
        self.assertFalse(DeviceClusterAssignment.objects.filter(id=new_assignment.id).exists())
        another_device = Device.objects.create(
            device_type=self.device_type,
            role=self.device_role,
            name="Test Device 3",
            location=self.location,
            status=self.device_status,
        )
        another_assignment = DeviceClusterAssignment.objects.create(
            device=another_device,
            cluster=self.clusters[1],
        )

        self.assertTrue(DeviceClusterAssignment.objects.filter(id=another_assignment.id).exists())

        self.clusters[1].delete()
        self.assertFalse(DeviceClusterAssignment.objects.filter(id=another_assignment.id).exists())

    def test_cluster_property_backward_compatibility(self):
        """Test the backward-compatible cluster property on Device."""
        self.assertEqual(self.devices[0].cluster, self.clusters[0])

        device_no_clusters = Device.objects.create(
            device_type=self.device_type,
            role=self.device_role,
            name="Test Device No Clusters",
            location=self.location,
            status=self.device_status,
        )
        self.assertIsNone(device_no_clusters.cluster)

        device_multi_clusters = Device.objects.create(
            device_type=self.device_type,
            role=self.device_role,
            name="Test Device Multi Clusters",
            location=self.location,
            status=self.device_status,
        )
        DeviceClusterAssignment.objects.create(device=device_multi_clusters, cluster=self.clusters[0])
        DeviceClusterAssignment.objects.create(device=device_multi_clusters, cluster=self.clusters[1])

        with self.assertRaises(Cluster.MultipleObjectsReturned):
            _ = device_multi_clusters.cluster
        self.assertEqual(device_multi_clusters.clusters.count(), 2)
        self.assertIn(self.clusters[0], device_multi_clusters.clusters.all())
        self.assertIn(self.clusters[1], device_multi_clusters.clusters.all())

    def test_cluster_setter_backward_compatibility(self):
        """Test the backward-compatible cluster setter on Device."""
        device = Device.objects.create(
            device_type=self.device_type,
            role=self.device_role,
            name="Test Device For Setter",
            location=self.location,
            status=self.device_status,
        )
        device.cluster = self.clusters[0]
        self.assertEqual(device.clusters.count(), 1)
        self.assertEqual(device.clusters.first(), self.clusters[0])
        device.cluster = self.clusters[1]
        self.assertEqual(device.clusters.count(), 1)
        self.assertEqual(device.clusters.first(), self.clusters[1])
        device.cluster = None
        self.assertEqual(device.clusters.count(), 0)
