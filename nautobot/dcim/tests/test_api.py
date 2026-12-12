import datetime
import json
import tempfile
from unittest import mock, skip

from constance.test import override_config
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status

from nautobot.core.testing import APITestCase, APIViewTestCases, AssertNoRepeatedQueries, disable_warnings
from nautobot.core.testing.utils import generate_random_device_asset_tag_of_specified_size, get_deletable_objects
from nautobot.dcim.choices import (
    ConsolePortTypeChoices,
    DeviceUniquenessChoices,
    InterfaceDuplexChoices,
    InterfaceModeChoices,
    InterfaceSpeedChoices,
    InterfaceTypeChoices,
    PortTypeChoices,
    PowerFeedBreakerPoleChoices,
    PowerFeedTypeChoices,
    PowerOutletTypeChoices,
    PowerPanelTypeChoices,
    PowerPortTypeChoices,
    RackDimensionUnitChoices,
    SoftwareImageFileHashingAlgorithmChoices,
    SubdeviceRoleChoices,
    WeightUnitChoices,
)
from nautobot.dcim.constants import NONCONNECTABLE_IFACE_TYPES
from nautobot.dcim.models import (
    Cable,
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
    DeviceFamily,
    DeviceRedundancyGroup,
    DeviceType,
    DeviceTypeToSoftwareImageFile,
    FrontPort,
    FrontPortTemplate,
    Interface,
    InterfaceRedundancyGroup,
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
from nautobot.extras.models import ConfigContextSchema, ExternalIntegration, Role, SecretsGroup, Status
from nautobot.ipam.models import IPAddress, Namespace, Prefix, VLAN, VLANGroup
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine

# Use the proper swappable User model
User = get_user_model()


class AppTest(APITestCase):
    def test_root(self):
        url = reverse("dcim-api:api-root")
        response = self.client.get(f"{url}?format=api", **self.header)

        self.assertEqual(response.status_code, 200)


BRIEF_REPRESENTATION_KEYS = {"id", "object_type", "url", "display"}
"""Keys of the brief representation that a path object the user cannot view is downgraded to."""

VERBOTEN_TRACED_CABLE_FIELDS = (
    # Private fields, which `BaseModelSerializer.get_field_names()` filters out everywhere else.
    "_abs_length",
    "_custom_field_data",
    # Forward M2M accessors, which cost a query each and list every termination on the cable
    # without any lane structure. Compare `CableSerializer.Meta.exclude`.
    "circuit_terminations",
    "console_ports",
    "console_server_ports",
    "front_ports",
    "interfaces",
    "power_feeds",
    "power_outlets",
    "power_ports",
    "rear_ports",
)


class Mixins:
    class ComponentTraceMixin(APITestCase):
        """Mixin for `ComponentModel` classes that support `trace` tests."""

        peer_termination_type = None

        def _create_traced_cable(self):
            """Cable the first instance of `self.model` to a new peer termination on a new Device."""
            if self.model is Interface:
                obj = self.model.objects.exclude(type__in=NONCONNECTABLE_IFACE_TYPES).first()
            else:
                obj = self.model.objects.first()
            peer_device = Device.objects.create(
                location=Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first(),
                device_type=DeviceType.objects.first(),
                role=Role.objects.get_for_model(Device).first(),
                status=Status.objects.get_for_model(Device).first(),
                name="Peer Device",
            )
            if self.peer_termination_type is None:
                raise NotImplementedError("Test case must set peer_termination_type")
            if self.peer_termination_type is Interface:
                intf_status = Status.objects.get_for_model(Interface).first()
                peer_obj = self.peer_termination_type.objects.create(
                    device=peer_device, name="Peer Termination", status=intf_status
                )
            else:
                peer_obj = self.peer_termination_type.objects.create(device=peer_device, name="Peer Termination")
            cable_status = Status.objects.get_for_model(Cable).first()
            cable = Cable(termination_a=obj, termination_b=peer_obj, label="Cable 1", status=cable_status)
            cable.save()
            return obj, peer_obj, cable

        def _get_trace_url(self, obj):
            return reverse(f"dcim-api:{self.model._meta.model_name}-trace", kwargs={"pk": obj.pk})

        def _add_full_trace_permissions(self):
            """Grant `view` on the origin's model, the peer termination's model, and Cable."""
            self.add_permissions(
                f"{self.model._meta.app_label}.view_{self.model._meta.model_name}",
                f"{self.peer_termination_type._meta.app_label}.view_{self.peer_termination_type._meta.model_name}",
                "dcim.view_cable",
            )

        def _constrain_view_to_object(self, obj):
            """Grant `view` on `self.model`, constrained to `obj` alone.

            An ObjectPermission also satisfies the model-level view gate, so no separate add_permissions()
            call is needed. A constrained (rather than unconstrained) grant is used so that this covers peer
            terminations of the same model as the origin, e.g. Interface-to-Interface.
            """
            obj_perm = ObjectPermission(
                name="View trace origin only",
                constraints={"pk": str(obj.pk)},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        def test_trace(self):
            """
            Test tracing a device component's attached cable as a user permitted to view every path element.
            """
            obj, peer_obj, cable = self._create_traced_cable()

            self._add_full_trace_permissions()
            response = self.client.get(self._get_trace_url(obj), **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(len(response.data), 1)
            segment1 = response.data[0]
            self.assertEqual(segment1[0]["name"], obj.name)
            self.assertEqual(segment1[1]["label"], cable.label)
            self.assertEqual(segment1[2]["name"], peer_obj.name)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_trace_masks_objects_the_user_cannot_view(self):
            """
            Trace a cable path as a user permitted to view only the origin object.

            Path elements the user is not permitted to view (here, the Cable and the peer termination) must be
            downgraded to their brief representation rather than exposing full detail, being reported as null,
            being omitted, or truncating the path.
            """
            obj, peer_obj, cable = self._create_traced_cable()

            self._constrain_view_to_object(obj)
            response = self.client.get(self._get_trace_url(obj), **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            # The shape of the path does not depend on the requesting user's permissions.
            self.assertEqual(len(response.data), 1)
            segment1 = response.data[0]
            self.assertEqual(len(segment1), 3)
            # The origin is viewable, so it is still rendered in full.
            self.assertEqual(segment1[0]["name"], obj.name)
            # The Cable and the peer termination are not viewable, so they are masked.
            for element, masked_obj in ((segment1[1], cable), (segment1[2], peer_obj)):
                self.assertEqual(set(element.keys()), BRIEF_REPRESENTATION_KEYS)
                self.assertEqual(str(element["id"]), str(masked_obj.pk))
                self.assertEqual(element["object_type"], masked_obj._meta.label_lower)
                self.assertEqual(element["display"], getattr(masked_obj, "display", str(masked_obj)))
            self.assert_no_verboten_content(response)

        def test_trace_cable_omits_private_and_termination_list_fields(self):
            """
            The Cable representation returned by `trace` excludes private fields and per-model termination lists.
            """
            obj, _, cable = self._create_traced_cable()

            self._add_full_trace_permissions()
            response = self.client.get(self._get_trace_url(obj), **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            traced_cable = response.data[0][1]
            # The fields callers actually rely on are still present.
            self.assertEqual(traced_cable["label"], cable.label)
            for field_name in ("status", "type"):
                self.assertIn(field_name, traced_cable)
            # A cable the user may view is a strict superset of the brief form used when they may not,
            # so a client can read id/object_type/url/display without knowing which form it received.
            self.assertLessEqual(BRIEF_REPRESENTATION_KEYS, set(traced_cable))
            for field_name in VERBOTEN_TRACED_CABLE_FIELDS:
                self.assertNotIn(field_name, traced_cable)

    class PassThroughPortPathsMixin(APITestCase):
        """Mixin for `FrontPort`/`RearPort` classes that support the `paths` action."""

        def _create_pass_through_path(self):
            """Cable `interface_a - front_port | rear_port - interface_b` and return this model's port."""
            device_kwargs = {
                "location": Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first(),
                "device_type": DeviceType.objects.first(),
                "role": Role.objects.get_for_model(Device).first(),
                "status": Status.objects.get_for_model(Device).first(),
            }
            patch_panel = Device.objects.create(name="Paths Patch Panel", **device_kwargs)
            rear_port = RearPort.objects.create(device=patch_panel, name="Paths RP", positions=1)
            front_port = FrontPort.objects.create(
                device=patch_panel,
                name="Paths FP",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=rear_port,
                rear_port_position=1,
            )
            intf_status = Status.objects.get_for_model(Interface).first()
            interfaces = [
                Interface.objects.create(
                    device=Device.objects.create(name=f"Paths Device {suffix}", **device_kwargs),
                    name=f"Paths eth{index}",
                    type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                    status=intf_status,
                )
                for index, suffix in enumerate(("A", "B"))
            ]
            cable_status = Status.objects.get_for_model(Cable).first()
            Cable.objects.create(
                termination_a=interfaces[0], termination_b=front_port, label="Paths Cable 1", status=cable_status
            )
            Cable.objects.create(
                termination_a=rear_port, termination_b=interfaces[1], label="Paths Cable 2", status=cable_status
            )
            return front_port if self.model is FrontPort else rear_port

        def _get_paths_url(self, obj):
            return reverse(f"dcim-api:{self.model._meta.model_name}-paths", kwargs={"pk": obj.pk})

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_paths_masks_objects_the_user_cannot_view(self):
            """
            Retrieve a pass-through port's cable paths as a user permitted to view only that port.

            Every other node along the path, including the Cables, must be downgraded to its brief
            representation, and the path must not be shortened or have nodes omitted.
            """
            port = self._create_pass_through_path()

            obj_perm = ObjectPermission(
                name="View pass-through port only",
                constraints={"pk": str(port.pk)},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            response = self.client.get(self._get_paths_url(port), **self.header)

            self.assertHttpStatus(response, status.HTTP_200_OK)
            # A cable path is built from each end of the run, so both traverse this port.
            expected_paths = CablePath.objects.filter(path__contains=port)
            returned_paths = {str(returned["id"]): returned["path"] for returned in response.data}
            self.assertEqual(set(returned_paths), {str(cable_path.pk) for cable_path in expected_paths})
            self.assertNotEqual(len(returned_paths), 0)

            for cable_path in expected_paths:
                # Compare against the path as stored, so neither truncation nor omission can pass unnoticed.
                expected_nodes = cable_path.get_path()
                path = returned_paths[str(cable_path.pk)]
                self.assertEqual([str(node["id"]) for node in path], [str(node.pk) for node in expected_nodes])
                for node, expected_node in zip(path, expected_nodes, strict=True):
                    if expected_node == port:
                        # The port itself is viewable, so it is still rendered in full.
                        self.assertEqual(node["name"], port.name)
                    else:
                        self.assertEqual(set(node.keys()), BRIEF_REPRESENTATION_KEYS)
                        self.assertEqual(node["object_type"], expected_node._meta.label_lower)
            self.assert_no_verboten_content(response)

    class BaseComponentTestMixin(APIViewTestCases.APIViewTestCase):
        """Mixin class for all `ComponentModel` model class tests."""

        model = None
        bulk_update_data = {
            "description": "New description",
        }
        choices_fields = ["type"]

        @classmethod
        def setUpTestData(cls):
            super().setUpTestData()
            cls.device_type = DeviceType.objects.first()
            cls.manufacturer = cls.device_type.manufacturer
            cls.location = Location.objects.filter(location_type__name="Campus").first()
            cls.device_role = Role.objects.get_for_model(Device).first()
            cls.device_status = Status.objects.get_for_model(Device).first()
            cls.device = Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                name="Device 1",
                location=cls.location,
                status=cls.device_status,
            )
            cls.module = Module.objects.first()
            cls.module_type = cls.module.module_type

    class BasePortTestMixin(ComponentTraceMixin, BaseComponentTestMixin):
        """Mixin class for all `FooPort` tests."""

        peer_termination_type = None

    class BasePortTemplateTestMixin(BaseComponentTestMixin):
        """Mixin class for all `FooPortTemplate` tests."""

    class SoftwareImageFileRelatedModelMixin:
        """
        The SoftwareImageFile hashing_algorithm field includes some values (md5, sha1, etc.) that are
        considered indicators of sensitive data which cause APITestCase.assert_no_verboten_content() to fail.
        We remove those values from the VERBOTEN_STRINGS property to allow the test to pass for any models
        that could return a SoftwareImageFile representation in a depth > 0 API call.
        """

        VERBOTEN_STRINGS = tuple(
            [
                o
                for o in APITestCase.VERBOTEN_STRINGS
                if o not in SoftwareImageFileHashingAlgorithmChoices.as_dict().keys()
            ]
        )

    class ModularDeviceComponentMixin:
        modular_component_create_data = {}
        device_field = "device"  # field name for the parent device
        module_field = "module"  # field name for the parent module
        update_data = {"label": "updated label", "description": "updated description"}

        def test_module_device_validation(self):
            """Assert that a modular component can have a module or a device but not both."""

            self.add_permissions(
                f"{self.model._meta.app_label}.add_{self.model._meta.model_name}",
                "dcim.view_device",
                "dcim.view_module",
                "extras.view_status",
            )
            data = {
                self.module_field: self.module.pk,
                self.device_field: self.device.pk,
                "name": "test parent module validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": [f"{self.module_field} is installed in a different {self.device_field}"]},
            )

            data.pop(self.module_field)
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            data.pop(self.device_field)
            data[self.module_field] = self.module.pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            data.pop(self.module_field)
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"__all__": [f"Either {self.device_field} or {self.module_field} must be set"]},
            )

        def test_module_device_name_unique_validation(self):
            """Assert uniqueness constraint is enforced for (device,name) and (module,name) fields."""

            self.add_permissions(
                f"{self.model._meta.app_label}.add_{self.model._meta.model_name}",
                "dcim.view_device",
                "dcim.view_module",
                "extras.view_status",
            )
            modules = Module.objects.all()[:2]
            data = {
                self.module_field: modules[0].pk,
                "name": "test modular device component parent validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": [f"The fields {self.module_field}, name must make a unique set."]},
            )

            # same name, different module works
            data[self.module_field] = modules[1].pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            devices = Device.objects.all()[:2]
            data = {
                self.device_field: devices[0].pk,
                "name": "test modular device component parent validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": [f"The fields {self.device_field}, name must make a unique set."]},
            )

            # same name, different device works
            data[self.device_field] = devices[1].pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

    class ModularDeviceComponentTemplateMixin:
        modular_component_create_data = {}
        update_data = {"label": "updated label", "description": "updated description"}

        def test_module_type_device_type_validation(self):
            """Assert that a modular component template can have a module_type or a device_type but not both."""

            self.add_permissions(
                f"{self.model._meta.app_label}.add_{self.model._meta.model_name}",
                "dcim.view_devicetype",
                "dcim.view_moduletype",
            )
            data = {
                "module_type": self.module_type.pk,
                "device_type": self.device_type.pk,
                "name": "test parent module_type validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": ["Only one of device_type or module_type must be set"]},
            )

            data.pop("module_type")
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            data.pop("device_type")
            data["module_type"] = self.module_type.pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            data.pop("module_type")
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"__all__": ["Either device_type or module_type must be set"]},
            )

        def test_module_type_device_type_name_unique_validation(self):
            """Assert uniqueness constraint is enforced for (device_type,name) and (module_type,name) fields."""

            self.add_permissions(
                f"{self.model._meta.app_label}.add_{self.model._meta.model_name}",
                "dcim.view_devicetype",
                "dcim.view_moduletype",
            )
            module_types = ModuleType.objects.all()[:2]
            data = {
                "module_type": module_types[0].pk,
                "name": "test modular device component template parent validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": ["The fields module_type, name must make a unique set."]},
            )

            # same name, different module_type works
            data["module_type"] = module_types[1].pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

            device_types = DeviceType.objects.all()[:2]
            data = {
                "device_type": device_types[0].pk,
                "name": "test modular device component template parent validation",
                **self.modular_component_create_data,
            }
            url = self._get_list_url()
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.json(),
                {"non_field_errors": ["The fields device_type, name must make a unique set."]},
            )

            # same name, different device_type works
            data["device_type"] = device_types[1].pk
            self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)


class LocationTypeTest(APIViewTestCases.APIViewTestCase, APIViewTestCases.TreeModelAPIViewTestCaseMixin):
    model = LocationType
    bulk_update_data = {
        "description": "Some generic description of multiple types. Not very useful.",
        "nestable": True,
    }
    choices_fields = []  # TODO: what would we need to get ["content_types"] added as a choices field?

    @classmethod
    def setUpTestData(cls):
        lt1 = LocationType.objects.get(name="Building")
        lt2 = LocationType.objects.get(name="Floor")
        lt3 = LocationType.objects.get(name="Room")
        lt4 = LocationType.objects.get(name="Aisle")
        # Deletable Location Types
        LocationType.objects.create(name="Delete Me 1")
        LocationType.objects.create(name="Delete Me 2")
        LocationType.objects.create(name="Delete Me 3")
        for lt in [lt1, lt2, lt3, lt4]:
            lt.content_types.add(ContentType.objects.get_for_model(RackGroup))

        cls.create_data = [
            {
                "name": "Standalone",
                "nestable": True,
            },
            {
                "name": "Elevator Type",
                "parent": lt2.pk,
                "content_types": ["ipam.prefix", "ipam.vlangroup", "ipam.vlan"],
            },
            {
                "name": "Closet",
                "parent": lt3.pk,
                "content_types": ["dcim.device"],
                "description": "An enclosed space smaller than a room",
            },
        ]


class LocationTest(APIViewTestCases.APIViewTestCase, APIViewTestCases.TreeModelAPIViewTestCaseMixin):
    model = Location
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        cls.lt1 = LocationType.objects.get(name="Campus")
        cls.lt2 = LocationType.objects.get(name="Building")
        cls.lt3 = LocationType.objects.get(name="Floor")
        cls.lt4 = LocationType.objects.get(name="Room")

        cls.location_statuses = Status.objects.get_for_model(Location)
        tenant = Tenant.objects.first()

        cls.loc1 = Location.objects.create(name="RTP", location_type=cls.lt1, status=cls.location_statuses[0])
        cls.loc2 = Location.objects.create(
            name="RTP4E", location_type=cls.lt2, status=cls.location_statuses[0], parent=cls.loc1
        )
        cls.loc3 = Location.objects.create(
            name="RTP4E-3", location_type=cls.lt3, status=cls.location_statuses[0], parent=cls.loc2
        )
        cls.loc4 = Location.objects.create(
            name="RTP4E-3-0101", location_type=cls.lt4, status=cls.location_statuses[1], parent=cls.loc3, tenant=tenant
        )
        for loc in [cls.loc1, cls.loc2, cls.loc3, cls.loc4]:
            loc.validated_save()

        cls.create_data = [
            {
                "name": "Downtown Durham",
                "location_type": cls.lt1.pk,
                "status": cls.location_statuses[0].pk,
            },
            {
                "name": "RTP12",
                "location_type": cls.lt2.pk,
                "parent": cls.loc1.pk,
                "status": cls.location_statuses[0].pk,
            },
            {
                "name": "RTP4E-2",
                "location_type": cls.lt3.pk,
                "parent": cls.loc2.pk,
                "status": cls.location_statuses[0].pk,
                "description": "Second floor of RTP4E",
                "tenant": tenant.pk,
            },
        ]

        # Changing location_type of an existing instance is not permitted
        cls.update_data = {
            "name": "A revised location",
            "status": cls.location_statuses[1].pk,
        }
        cls.bulk_update_data = {
            "status": cls.location_statuses[1].pk,
        }

    def test_time_zone_field_post_null(self):
        """
        Test allow_null to time_zone field on locaton.
        """

        self.add_permissions("dcim.add_location", "dcim.view_locationtype", "extras.view_status")
        url = reverse("dcim-api:location-list")
        location = {
            "name": "foo",
            "status": self.location_statuses[0].pk,
            "time_zone": None,
            "location_type": self.lt1.pk,
        }

        # Attempt to create new location with null time_zone attr.
        response = self.client.post(url, **self.header, data=location, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.json()["time_zone"], None)

    def test_time_zone_field_post_blank(self):
        """
        Test disallowed blank time_zone field on location.
        """

        self.add_permissions("dcim.add_location", "dcim.view_locationtype", "extras.view_status")
        url = reverse("dcim-api:location-list")
        location = {
            "name": "foo",
            "status": self.location_statuses[0].pk,
            "time_zone": "",
            "location_type": self.lt1.pk,
        }

        # Attempt to create new location with blank time_zone attr.
        response = self.client.post(url, **self.header, data=location, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json()["time_zone"], ["This field may not be blank."])

    def test_time_zone_field_post_valid(self):
        """
        Test valid time_zone field on location.
        """

        self.add_permissions("dcim.add_location", "dcim.view_locationtype", "extras.view_status")
        url = reverse("dcim-api:location-list")
        time_zone = "UTC"
        location = {
            "name": "foo",
            "status": self.location_statuses[0].pk,
            "time_zone": time_zone,
            "location_type": self.lt1.pk,
        }

        # Attempt to create new location with valid time_zone attr.
        response = self.client.post(url, **self.header, data=location, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.json()["time_zone"], time_zone)

    def test_time_zone_field_post_invalid(self):
        """
        Test invalid time_zone field on location.
        """

        self.add_permissions("dcim.add_location", "dcim.view_locationtype", "extras.view_status")
        url = reverse("dcim-api:location-list")
        time_zone = "IDONOTEXIST"
        location = {
            "name": "foo",
            "status": self.location_statuses[0].pk,
            "time_zone": time_zone,
            "location_type": self.lt1.pk,
        }

        # Attempt to create new location with invalid time_zone attr.
        response = self.client.post(url, **self.header, data=location, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json()["time_zone"],
            ["A valid timezone is required."],
        )

    def test_time_zone_field_get_blank(self):
        """
        Test that a location's time_zone field defaults to null.
        """

        self.add_permissions("dcim.view_location")
        location = Location.objects.filter(time_zone="").first()
        url = reverse("dcim-api:location-detail", kwargs={"pk": location.pk})
        response = self.client.get(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["time_zone"], None)


class RackGroupTest(APIViewTestCases.APIViewTestCase, APIViewTestCases.TreeModelAPIViewTestCaseMixin):
    model = RackGroup
    bulk_update_data = {
        "description": "New description",
    }

    @classmethod
    def setUpTestData(cls):
        cls.status = Status.objects.get_for_model(Location).first()
        location_type = LocationType.objects.create(name="Location Type 1")
        location_type.content_types.add(ContentType.objects.get_for_model(RackGroup))

        cls.locations = (
            Location.objects.create(name="Location 1", location_type=location_type, status=cls.status),
            Location.objects.create(name="Location 2", location_type=location_type, status=cls.status),
        )
        cls.parent_rack_groups = (
            RackGroup.objects.create(location=cls.locations[0], name="Parent Rack Group 1"),
            RackGroup.objects.create(location=cls.locations[1], name="Parent Rack Group 2"),
        )

        RackGroup.objects.create(
            location=cls.locations[0],
            name="Rack Group 1",
            parent=cls.parent_rack_groups[0],
        )
        RackGroup.objects.create(
            location=cls.locations[0],
            name="Rack Group 2",
            parent=cls.parent_rack_groups[0],
        )
        RackGroup.objects.create(
            location=cls.locations[0],
            name="Rack Group 3",
            parent=cls.parent_rack_groups[0],
        )

        cls.create_data = [
            {
                "name": "Test Rack Group 4",
                "location": cls.locations[1].pk,
                "parent": cls.parent_rack_groups[1].pk,
            },
            {
                "name": "Test Rack Group 5",
                "location": cls.locations[1].pk,
                "parent": cls.parent_rack_groups[1].pk,
            },
            {
                "name": "Test Rack Group 6",
                "location": cls.locations[1].pk,
                "parent": cls.parent_rack_groups[1].pk,
            },
            {
                "name": "Test Rack Group 7",
                "location": cls.locations[1].pk,
                "parent": cls.parent_rack_groups[1].pk,
            },
        ]

    def test_child_group_location_valid(self):
        """A child group with a location may fall within the parent group's location."""
        self.add_permissions("dcim.add_rackgroup", "dcim.view_rackgroup", "dcim.view_location")
        url = reverse("dcim-api:rackgroup-list")

        parent_group = RackGroup.objects.filter(location=self.locations[0]).first()
        child_location_type = LocationType.objects.create(
            name="Child Location Type", parent=self.locations[0].location_type
        )
        child_location_type.content_types.add(ContentType.objects.get_for_model(RackGroup))
        child_location = Location.objects.create(
            name="Child Location", location_type=child_location_type, parent=self.locations[0], status=self.status
        )

        data = {
            "name": "Good Group",
            "parent": parent_group.pk,
            "location": child_location.pk,
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_child_group_location_invalid(self):
        """A child group with a location must not fall outside its parent group's location."""
        self.add_permissions("dcim.add_rackgroup", "dcim.view_location", "dcim.view_rackgroup")
        url = reverse("dcim-api:rackgroup-list")

        parent_group = RackGroup.objects.filter(location=self.locations[0]).first()
        # A sibling of locations[0], not a child of it.
        sibling_location = Location.objects.create(
            name="Location 1B", location_type=self.locations[0].location_type, status=self.status
        )

        data = {
            "name": "Good Group",
            "parent": parent_group.pk,
            "location": sibling_location.pk,
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json()["location"],
            [
                f'Location "Location 1B" is not descended from parent rack group "{parent_group.name}" location "Location 1".'
            ],
        )


# Minimal 1x1 pixel PNG used for testing rack and module-type images.
_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00"
    b"\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01"
    b"\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


class RackTest(APIViewTestCases.APIViewTestCase):
    model = Rack
    choices_fields = ["outer_unit", "type", "width"]

    @classmethod
    def setUpTestData(cls):
        locations = Location.objects.filter(devices__isnull=False)[:2]
        for location in locations:
            location.location_type.content_types.add(ContentType.objects.get_for_model(RackGroup))
            location.location_type.content_types.add(ContentType.objects.get_for_model(Rack))

        rack_groups = (
            RackGroup.objects.create(location=locations[0], name="Rack Group 1"),
            RackGroup.objects.create(location=locations[1], name="Rack Group 2"),
        )

        rack_roles = Role.objects.get_for_model(Rack)
        statuses = Status.objects.get_for_model(Rack)

        Rack.objects.create(
            location=locations[0],
            rack_group=rack_groups[0],
            role=rack_roles[0],
            name="Rack 1",
            status=statuses[0],
        )
        Rack.objects.create(
            location=locations[0],
            rack_group=rack_groups[0],
            role=rack_roles[0],
            name="Rack 2",
            status=statuses[0],
        )
        Rack.objects.create(
            location=locations[0],
            rack_group=rack_groups[0],
            role=rack_roles[0],
            name="Rack 3",
            status=statuses[0],
        )

        populated_rack = Rack.objects.create(
            location=locations[0],
            rack_group=rack_groups[0],
            role=rack_roles[0],
            name="Populated Rack",
            status=statuses[0],
        )
        # Place a device in Rack 4
        device = Device.objects.filter(location=populated_rack.location, rack__isnull=True).first()
        # Ensure the device height is non-zero, choosing 1 for simplicity
        device.device_type.u_height = 1
        device.device_type.save()
        device.rack = populated_rack
        device.face = "front"
        device.position = 10
        device.save()

        cls.create_data = [
            {
                "name": "Test Rack 4",
                "location": locations[1].pk,
                "rack_group": rack_groups[1].pk,
                "role": rack_roles[1].pk,
                "status": statuses[1].pk,
            },
            {
                "name": "Test Rack 5",
                "location": locations[1].pk,
                "rack_group": rack_groups[1].pk,
                "role": rack_roles[1].pk,
                "status": statuses[1].pk,
            },
            {
                "name": "Test Rack 6",
                "location": locations[1].pk,
                "rack_group": rack_groups[1].pk,
                "role": rack_roles[1].pk,
                "status": statuses[1].pk,
            },
            # Make sure rack_group is not interpreted as a required field
            {
                "name": "Test Rack 7",
                "location": locations[1].pk,
                "role": rack_roles[1].pk,
                "status": statuses[1].pk,
            },
        ]
        cls.bulk_update_data = {
            "status": statuses[1].pk,
        }

    def test_get_rack_elevation(self):
        """
        GET a single rack elevation.
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        # Retrieve all units
        response = self.client.get(url, **self.header)
        self.assertEqual(response.data["count"], 42)

        # Search for specific units
        response = self.client.get(f"{url}?q=3", **self.header)
        self.assertEqual(response.data["count"], 13)
        response = self.client.get(f"{url}?q=U3", **self.header)
        self.assertEqual(response.data["count"], 11)
        response = self.client.get(f"{url}?q=U10", **self.header)
        self.assertEqual(response.data["count"], 1)

    def test_filter_rack_elevation(self):
        """
        Test filtering the list of rack elevations.

        See: https://github.com/nautobot/nautobot/issues/81
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        params = {"face": "front", "exclude": "a85a31aa-094f-4de9-8ba6-16cb088a1b74"}
        response = self.client.get(url, params, **self.header)
        self.assertHttpStatus(response, 200)

    def test_filter_rack_elevation_is_occupied(self):
        """
        Test filtering the list of rack elevations by occupied status.
        """
        rack = Rack.objects.get(name="Populated Rack")
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        # Get all units first
        params = {"face": "front"}
        response = self.client.get(url, params, **self.header)
        all_units = response.data["results"]
        # Assert the count is equal to the number of units in the rack
        self.assertEqual(len(all_units), rack.u_height)

        # Next get only unoccupied units
        params = {"face": "front", "is_occupied": False}
        response = self.client.get(url, params, **self.header)
        unoccupied_units = response.data["results"]
        # Assert the count is more than 0
        self.assertGreater(len(unoccupied_units), 0)
        # Assert the unoccupied count is less than the total number of units
        self.assertLess(len(unoccupied_units), len(all_units))

        # Next get only occupied units
        params = {"face": "front", "is_occupied": True}
        response = self.client.get(url, params, **self.header)
        occupied_units = response.data["results"]
        # Assert the count is more than 0
        self.assertGreater(len(occupied_units), 0)
        # Assert the occupied count is less than the total number of units
        self.assertLess(len(occupied_units), len(all_units))

        # Assert that the sum of unoccupied and occupied units is equal to the total number of units
        self.assertEqual(len(unoccupied_units) + len(occupied_units), len(all_units))
        # Assert that the lists are mutually exclusive
        self.assertEqual(len([unit for unit in unoccupied_units if unit in occupied_units]), 0)
        self.assertEqual(len([unit for unit in occupied_units if unit in unoccupied_units]), 0)

    def test_get_rack_elevation_svg(self):
        """
        GET a single rack elevation in SVG format.
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        reverse_url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        url = f"{reverse_url}?render=svg"

        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'class="slot" height="22" width="230"', response.content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=27, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=255)
    @override_config(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=19, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=190)
    def test_get_rack_elevation_svg_settings_overridden(self):
        """
        GET a single rack elevation in SVG format, with Django settings specifying a non-standard unit size.
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        reverse_url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        url = f"{reverse_url}?render=svg"

        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'class="slot" height="27" width="255"', response.content)

    @override_config(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=19, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=190)
    def test_get_rack_elevation_svg_config_overridden(self):
        """
        GET a single rack elevation in SVG format, with Constance config specifying a non-standard unit size.
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        reverse_url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        url = f"{reverse_url}?render=svg"

        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'class="slot" height="19" width="190"', response.content)

    @override_settings(
        RACK_ELEVATION_UNIT_TWO_DIGIT_FORMAT=False,
        RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22,
        RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230,
    )
    @override_config(RACK_ELEVATION_UNIT_TWO_DIGIT_FORMAT=True)
    def test_get_rack_elevation_unit_svg_settings_overridden(self):
        """
        GET a single rack elevation in SVG format, with Django settings specifying the default RU display format
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        reverse_url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        url = f"{reverse_url}?render=svg"

        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'<text class="unit" x="15.0" y="915.0">1</text>', response.content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    @override_config(RACK_ELEVATION_UNIT_TWO_DIGIT_FORMAT=True)
    def test_get_rack_elevation_unit_svg_config_overridden(self):
        """
        GET a single rack elevation in SVG format, with Constance config specifying the 2-digit RU display format
        """
        rack = Rack.objects.first()
        self.add_permissions("dcim.view_rack")
        reverse_url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})
        url = f"{reverse_url}?render=svg"

        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'<text class="unit" x="15.0" y="915.0">01</text>', response.content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_front_face_device_rendering(self):
        """Test that a front-facing device is rendered with role color rect and status square on front face SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        content = response.content.decode()
        # Device link should be present
        self.assertIn(reverse("dcim:device", kwargs={"pk": device.pk}), content)
        # Role color fill should be present
        self.assertIn(f"fill: #{device.role.color}", content)
        # Status color fill should be present (status square only on front face)
        self.assertIn(f"fill: #{device.status.color}", content)
        # Device name text should be present
        self.assertIn(str(device), content)
        # Full name text element should be present
        self.assertIn("rack-device-fullname", content)
        self.assertIn("rack-device-shortname", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_rear_face_full_depth_device(self):
        """Test that a full-depth front-facing device renders as blocked on the rear face SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        # Make the device full depth so it appears on the rear face
        device.device_type.is_full_depth = True
        device.device_type.save()
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=rear", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # Device link should still be present on rear face
        self.assertIn(reverse("dcim:device", kwargs={"pk": device.pk}), content)
        # Rear face should show "slot blocked" class (not role color)
        self.assertIn("slot blocked", content)
        # Status color should NOT be present (no status square on rear face)
        self.assertNotIn(f"fill: #{device.status.color}", content)
        # Device name text should still be present
        self.assertIn(str(device), content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_rear_face_half_depth_device(self):
        """Test that a half-depth front-facing device renders as blocked_partial on the rear face SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        # Make the device half depth so it shows as blocked_partial on the rear
        device.device_type.is_full_depth = False
        device.device_type.save()
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=rear", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # Half-depth devices on opposite face should show blocked_partial
        self.assertIn("slot blocked_partial", content)
        # Should show "add device" text (it's treated as a partially-available slot)
        self.assertIn("add device", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_display_fullname_false(self):
        """Test that display_fullname=false toggles the hidden class on name elements."""
        rack = Rack.objects.get(name="Populated Rack")
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front&display_fullname=false", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # When display_fullname is false, fullname should have "hidden" class
        self.assertIn("rack-device-fullname hidden", content)
        # And shortname should NOT have "hidden" class
        self.assertRegex(content, r'class="rack-device-shortname"')

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_include_images_false(self):
        """Test that include_images=false prevents image embedding in SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front&include_images=false", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # No device-image elements should be present
        self.assertNotIn("device-image", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_include_images_front(self):
        """Test that a front device type image is embedded in the front face SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MEDIA_ROOT=temp_dir):
                device.device_type.front_image = SimpleUploadedFile(
                    name="front.png",
                    content=_MINIMAL_PNG,
                    content_type="image/png",
                )
                device.device_type.save()

                response = self.client.get(f"{url}?render=svg&face=front", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                content = response.content.decode()
                self.assertIn("device-image", content)
                self.assertIn("devicetype-images/", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_include_images_rear(self):
        """Test that a rear device type image is embedded in the rear face SVG for a full-depth device."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        device.device_type.is_full_depth = True
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MEDIA_ROOT=temp_dir):
                device.device_type.rear_image = SimpleUploadedFile(
                    name="rear.png",
                    content=_MINIMAL_PNG,
                    content_type="image/png",
                )
                device.device_type.save()

                response = self.client.get(f"{url}?render=svg&face=rear", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                content = response.content.decode()
                self.assertIn("device-image", content)
                self.assertIn("devicetype-images/", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_with_reservation(self):
        """Test that reserved units are rendered with the reserved class in SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        user = self.user
        RackReservation.objects.create(rack=rack, units=[1, 2, 3], user=user, description="Test Reservation")
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # Reserved units should have the "reserved" class
        self.assertIn("reserved", content)
        # Reservation description should be in the SVG
        self.assertIn("Test Reservation", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_device_with_bays(self):
        """Test that devices with device bays show bay count details in the SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        # Create a device bay on the device
        DeviceBay.objects.create(device=device, name="Bay 1")
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # Device bay count should appear in the device name text (0/1 since no child installed)
        self.assertIn("(0/1)", content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_unpermitted_device(self):
        """Test that devices a user cannot view are rendered as blocked (no link or details)."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        # Grant only rack view, NOT device view — device should render as blocked
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # Device should be rendered as blocked (no device link, just a blocked rect)
        device_url = reverse("dcim:device", kwargs={"pk": device.pk})
        self.assertNotIn(device_url, content)
        # Should have a blocked rect for the device's position
        self.assertIn('class="blocked"', content)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg_multi_u_device(self):
        """Test that multi-U devices span the correct height in the SVG."""
        rack = Rack.objects.get(name="Populated Rack")
        device = rack.devices.first()
        # Make the device 2U
        device.device_type.u_height = 2
        device.device_type.save()
        device.save()
        self.add_permissions("dcim.view_rack", "dcim.view_device")
        url = reverse("dcim-api:rack-elevation", kwargs={"pk": rack.pk})

        response = self.client.get(f"{url}?render=svg&face=front", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = response.content.decode()
        # The device rect should have height of 2 * unit_height = 44
        self.assertIn('height="44"', content)
        # Device name should still be present
        self.assertIn(str(device), content)


class RackReservationTest(APIViewTestCases.APIViewTestCase):
    model = RackReservation
    bulk_update_data = {
        "description": "New description",
    }

    @classmethod
    def setUpTestData(cls):
        user = User.objects.create(username="user1", is_active=True)
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        rack_status = Status.objects.get_for_model(Rack).first()

        cls.racks = (
            Rack.objects.create(location=location, name="Rack 1", status=rack_status),
            Rack.objects.create(location=location, name="Rack 2", status=rack_status),
        )

        RackReservation.objects.create(rack=cls.racks[0], units=[1, 2, 3], user=user, description="Reservation #1")
        RackReservation.objects.create(rack=cls.racks[0], units=[4, 5, 6], user=user, description="Reservation #2")
        RackReservation.objects.create(rack=cls.racks[0], units=[7, 8, 9], user=user, description="Reservation #3")

        cls.create_data = [
            {
                "rack": cls.racks[1].pk,
                "units": [10, 11, 12],
                "user": user.pk,
                "description": "Reservation #4",
            },
            {
                "rack": cls.racks[1].pk,
                "units": [13, 14, 15],
                "user": user.pk,
                "description": "Reservation #5",
            },
            {
                "rack": cls.racks[1].pk,
                "units": [16, 17, 18],
                "user": user.pk,
                "description": "Reservation #6",
            },
        ]

    # Each of these tests references a user, which `EXEMPT_VIEW_PERMISSIONS = ["*"]` does not make viewable.

    def test_create_object(self):
        self.add_permissions("users.view_user")
        super().test_create_object()

    def test_bulk_create_objects(self):
        self.add_permissions("users.view_user")
        super().test_bulk_create_objects()

    def test_update_object(self):
        self.add_permissions("users.view_user")
        super().test_update_object()

    def test_get_put_round_trip(self):
        self.add_permissions("users.view_user")
        super().test_get_put_round_trip()

    def test_recreate_object_csv(self):
        self.add_permissions("users.view_user")
        super().test_recreate_object_csv()

    def test_recreate_object_document(self):
        self.add_permissions("users.view_user")
        super().test_recreate_object_document()


class DeviceFamilyTest(APIViewTestCases.APIViewTestCase):
    model = DeviceFamily
    create_data = [
        {
            "name": "Device Family 4",
            "description": "Fourth Device Family",
        },
        {
            "name": "Device Family 5",
        },
        {
            "name": "Device Family 6",
            "description": "Sixth Device Family",
        },
        {
            "name": "Device Family 7",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }

    @classmethod
    def setUpTestData(cls):
        DeviceFamily.objects.create(name="Deletable Device Family 1")
        DeviceFamily.objects.create(name="Deletable Device Family 2", description="Delete this one")
        DeviceFamily.objects.create(name="Deletable Device Family 3")


class ManufacturerTest(APIViewTestCases.APIViewTestCase):
    model = Manufacturer
    create_data = [
        {
            "name": "Test Manufacturer 4",
        },
        {
            "name": "Test Manufacturer 5",
        },
        {
            "name": "Test Manufacturer 6",
        },
        {
            "name": "Test Manufacturer 7",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }

    def get_deletable_object(self):
        mf = Manufacturer.objects.create(name="Deletable Manufacturer")
        return mf

    def get_deletable_object_pks(self):
        mfs = [
            Manufacturer.objects.create(name="Deletable Manufacturer 1"),
            Manufacturer.objects.create(name="Deletable Manufacturer 2"),
            Manufacturer.objects.create(name="Deletable Manufacturer 3"),
        ]
        return [mf.pk for mf in mfs]


class DeviceTypeTest(Mixins.SoftwareImageFileRelatedModelMixin, APIViewTestCases.APIViewTestCase):
    model = DeviceType
    bulk_update_data = {
        "part_number": "ABC123",
    }
    choices_fields = ["depth_unit", "subdevice_role", "weight_unit"]

    @classmethod
    def setUpTestData(cls):
        manufacturer_id = Manufacturer.objects.first().pk
        device_family_id = DeviceFamily.objects.first().pk

        cls.create_data = [
            {
                "manufacturer": manufacturer_id,
                "model": "Device Type 4",
                "device_family": device_family_id,
                "depth": 600,
                "depth_unit": RackDimensionUnitChoices.UNIT_MILLIMETER,
                "weight": 12.5,
                "weight_unit": WeightUnitChoices.UNIT_KILOGRAM,
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Device Type 5",
                "device_family": device_family_id,
                "depth": 24,
                "depth_unit": RackDimensionUnitChoices.UNIT_INCH,
                "weight": 27.25,
                "weight_unit": WeightUnitChoices.UNIT_POUND,
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Device Type 6",
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Device Type 7",
            },
        ]

    def test_filter_subdevice_role(self):
        self.add_permissions("dcim.view_devicetype")
        manufacturer = Manufacturer.objects.first()
        device_family = DeviceFamily.objects.first()

        roles = [
            (SubdeviceRoleChoices.ROLE_PARENT_CHILD, "Device Type ParentChild API", 0),
            (SubdeviceRoleChoices.ROLE_PARENT, "Device Type Parent API", None),
            (SubdeviceRoleChoices.ROLE_CHILD, "Device Type Child API", 0),
        ]
        device_types = {}
        for role, model, u_height in roles:
            kwargs = {
                "manufacturer": manufacturer,
                "device_family": device_family,
                "model": model,
                "subdevice_role": role,
            }
            if u_height is not None:
                kwargs["u_height"] = u_height
            device_types[role] = DeviceType.objects.create(**kwargs)

        url = self._get_list_url()
        for role, _, _ in roles:
            with self.subTest(role=role):
                response = self.client.get(url, {"subdevice_role": role}, **self.header)

                self.assertHttpStatus(response, status.HTTP_200_OK)
                result_ids = {item["id"] for item in response.data["results"]}
                self.assertIn(str(device_types[role].pk), result_ids)
                for other_role, other_device_type in device_types.items():
                    if other_role != role:
                        self.assertNotIn(str(other_device_type.pk), result_ids)

    def test_multipart_image_upload(self):
        """DeviceTypeViewSet accepts a multipart front_image upload."""
        self.add_permissions("dcim.change_devicetype")
        device_type = self._get_queryset().first()
        url = self._get_detail_url(device_type)
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MEDIA_ROOT=temp_dir):
                image_file = SimpleUploadedFile(
                    name="front.png",
                    content=_MINIMAL_PNG,
                    content_type="image/png",
                )
                response = self.client.patch(
                    url,
                    {"front_image": image_file},
                    format="multipart",
                    **self.header,
                )
                self.assertHttpStatus(response, status.HTTP_200_OK)
                device_type.refresh_from_db()
                self.assertTrue(bool(device_type.front_image))


class ModuleTypeTest(APIViewTestCases.APIViewTestCase):
    model = ModuleType

    def test_multipart_image_upload(self):
        """Regression test for issue #9655: ModuleTypeViewSet supports multipart/form-data for image uploads."""
        self.add_permissions("dcim.change_moduletype")
        module_type = self._get_queryset().first()
        url = self._get_detail_url(module_type)
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MEDIA_ROOT=temp_dir):
                image_file = SimpleUploadedFile(
                    name="front.png",
                    content=_MINIMAL_PNG,
                    content_type="image/png",
                )
                response = self.client.patch(
                    url,
                    {"front_image": image_file},
                    format="multipart",
                    **self.header,
                )
                self.assertHttpStatus(response, status.HTTP_200_OK)
                module_type.refresh_from_db()
                self.assertTrue(bool(module_type.front_image))

    bulk_update_data = {
        "part_number": "ABC123",
        "comments": "changed comment",
    }
    choices_fields = ["weight_unit"]

    @classmethod
    def setUpTestData(cls):
        manufacturer_id = Manufacturer.objects.first().pk

        cls.create_data = [
            {
                "manufacturer": manufacturer_id,
                "model": "Module Type 1",
                "part_number": "123456",
                "comments": "test comment",
                "weight": 0.5,
                "weight_unit": WeightUnitChoices.UNIT_KILOGRAM,
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Module Type 2",
                "weight": 2.25,
                "weight_unit": WeightUnitChoices.UNIT_POUND,
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Module Type 3",
            },
            {
                "manufacturer": manufacturer_id,
                "model": "Module Type 4",
            },
        ]


class ConsolePortTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = ConsolePortTemplate
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Console Port Template 4",
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Console Port Template 5",
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Console Port Template 6",
            },
        ]


class ConsoleServerPortTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = ConsoleServerPortTemplate
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Console Server Port Template 4",
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Console Server Port Template 5",
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Console Server Port Template 6",
            },
        ]


class PowerPortTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = PowerPortTemplate
    modular_component_create_data = {"type": PowerPortTypeChoices.TYPE_NEMA_1030P}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Power Port Template 4",
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Power Port Template 5",
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Power Port Template 6",
            },
        ]


class PowerOutletTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = PowerOutletTemplate
    choices_fields = ["feed_leg", "type"]
    modular_component_create_data = {"type": PowerOutletTypeChoices.TYPE_IEC_C13}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Power Outlet Template 4",
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Power Outlet Template 5",
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Power Outlet Template 6",
            },
        ]


class InterfaceTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = InterfaceTemplate
    choices_fields = ["duplex", "type", "port_type"]
    modular_component_create_data = {"type": InterfaceTypeChoices.TYPE_1GE_FIXED}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Interface Template 4",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Interface Template 5",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "port_type": PortTypeChoices.TYPE_8P8C,
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Interface Template 6",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "port_type": PortTypeChoices.TYPE_8P8C,
            },
        ]

    def test_create_base_t_with_speed_and_duplex(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_interfacetemplate", "dcim.view_devicetype")
        url = self._get_list_url()
        payload = {
            "device_type": self.device_type.pk,
            "name": "Eth1",
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mgmt_only": False,
            "speed": InterfaceSpeedChoices.SPEED_1G,
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
        }
        response = self.client.post(url, data=payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        obj = InterfaceTemplate.objects.get(pk=response.data["id"])  # type: ignore[index]
        self.assertEqual(obj.speed, InterfaceSpeedChoices.SPEED_1G)
        self.assertEqual(obj.duplex, InterfaceDuplexChoices.DUPLEX_FULL)

    def test_create_sfp_with_duplex_rejected(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_interfacetemplate", "dcim.view_devicetype")
        url = self._get_list_url()
        payload = {
            "device_type": self.device_type.pk,
            "name": "SFP1",
            "type": InterfaceTypeChoices.TYPE_1GE_SFP,
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
        }
        response = self.client.post(url, data=payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("duplex", response.data)

    def test_create_lag_with_speed_rejected(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_interfacetemplate", "dcim.view_devicetype")
        url = self._get_list_url()
        payload = {
            "device_type": self.device_type.pk,
            "name": "Port-Channel1",
            "type": InterfaceTypeChoices.TYPE_LAG,
            "speed": InterfaceSpeedChoices.SPEED_1G,
        }
        response = self.client.post(url, data=payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("speed", response.data)

    def test_create_virtual_with_speed_rejected(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_interfacetemplate", "dcim.view_devicetype")
        url = self._get_list_url()
        payload = {
            "device_type": self.device_type.pk,
            "name": "V0",
            "type": InterfaceTypeChoices.TYPE_VIRTUAL,
            "speed": InterfaceSpeedChoices.SPEED_1G,
        }
        response = self.client.post(url, data=payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("speed", response.data)


class FrontPortTemplateTest(Mixins.BasePortTemplateTestMixin):
    model = FrontPortTemplate
    update_data = {"label": "updated label", "description": "updated description"}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.module_type = ModuleType.objects.first()
        cls.module_rear_port_templates = (
            RearPortTemplate.objects.create(module_type=cls.module_type, name="Test FrontPort RP1", positions=100),
            RearPortTemplate.objects.create(module_type=cls.module_type, name="Test FrontPort RP2", positions=100),
        )
        cls.device_type = DeviceType.objects.first()
        cls.device_rear_port_templates = (
            RearPortTemplate.objects.create(device_type=cls.device_type, name="Test FrontPort RP3", positions=100),
            RearPortTemplate.objects.create(device_type=cls.device_type, name="Test FrontPort RP4", positions=100),
        )

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Front Port Template 4",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port_template": cls.device_rear_port_templates[0].pk,
                "rear_port_position": 1,
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Front Port Template 5",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port_template": cls.device_rear_port_templates[1].pk,
                "rear_port_position": 1,
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Front Port Template 6",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port_template": cls.module_rear_port_templates[0].pk,
                "rear_port_position": 1,
            },
        ]

    def test_module_type_device_type_validation(self):
        """Assert that a modular component template can have a module_type or a device_type but not both."""

        self.add_permissions(
            "dcim.add_frontporttemplate", "dcim.view_rearporttemplate", "dcim.view_devicetype", "dcim.view_moduletype"
        )
        data = {
            "module_type": self.module_type.pk,
            "device_type": self.device_type.pk,
            "name": "test parent module_type validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": self.device_rear_port_templates[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["Only one of device_type or module_type must be set"]},
        )

        data.pop("module_type")
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data.pop("device_type")
        data["module_type"] = self.module_type.pk
        data["rear_port_template"] = self.module_rear_port_templates[0].pk
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

    def test_module_type_device_type_name_unique_validation(self):
        """Assert uniqueness constraint is enforced for (device_type,name) and (module_type,name) fields."""

        self.add_permissions(
            "dcim.add_frontporttemplate", "dcim.view_rearporttemplate", "dcim.view_moduletype", "dcim.view_devicetype"
        )
        data = {
            "module_type": self.module_type.pk,
            "name": "test modular device_type component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": self.module_rear_port_templates[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data = {
            "module_type": self.module_type.pk,
            "name": "test modular device_type component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": self.module_rear_port_templates[1].pk,
            "rear_port_position": 2,
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["The fields module_type, name must make a unique set."]},
        )

        data = {
            "device_type": self.device_type.pk,
            "name": "test modular device_type component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": self.device_rear_port_templates[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data = {
            "device_type": self.device_type.pk,
            "name": "test modular device_type component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": self.device_rear_port_templates[1].pk,
            "rear_port_position": 2,
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["The fields device_type, name must make a unique set."]},
        )


class RearPortTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BasePortTemplateTestMixin):
    model = RearPortTemplate
    modular_component_create_data = {"type": PortTypeChoices.TYPE_8P8C}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Rear Port Template 4",
                "type": PortTypeChoices.TYPE_8P8C,
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Rear Port Template 5",
                "type": PortTypeChoices.TYPE_8P8C,
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Rear Port Template 6",
                "type": PortTypeChoices.TYPE_8P8C,
            },
        ]


class DeviceBayTemplateTest(Mixins.BasePortTemplateTestMixin):
    model = DeviceBayTemplate
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        device_type = DeviceType.objects.filter(subdevice_role=SubdeviceRoleChoices.ROLE_PARENT).first()
        parent_child_device_type = DeviceType.objects.filter(
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD
        ).first()

        DeviceBayTemplate.objects.create(device_type=device_type, name="Device Bay Template 1")
        DeviceBayTemplate.objects.create(device_type=device_type, name="Device Bay Template 2")
        DeviceBayTemplate.objects.create(device_type=device_type, name="Device Bay Template 3")

        cls.create_data = [
            {
                "device_type": device_type.pk,
                "name": "Device Bay Template 4",
            },
            {
                "device_type": device_type.pk,
                "name": "Device Bay Template 5",
            },
            {
                "device_type": device_type.pk,
                "name": "Device Bay Template 6",
            },
            {
                "device_type": parent_child_device_type.pk,
                "name": "Device Bay Template 7",
            },
        ]


class ModuleBayTemplateTest(Mixins.ModularDeviceComponentTemplateMixin, Mixins.BaseComponentTestMixin):
    model = ModuleBayTemplate
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.module_family = ModuleFamily.objects.create(name="Test Module Family")

        cls.create_data = [
            {
                "device_type": cls.device_type.pk,
                "name": "Test1",
                "module_family": cls.module_family.pk,
            },
            {
                "module_type": cls.module_type.pk,
                "name": "Test2",
                "module_family": cls.module_family.pk,
            },
            {
                "device_type": cls.device_type.pk,
                "name": "Test3",
            },
        ]


class PlatformTest(APIViewTestCases.APIViewTestCase):
    model = Platform
    create_data = [
        {
            "name": "Test Platform 4",
            "network_driver": "cisco_ios",
        },
        {
            "name": "Test Platform 5",
        },
        {
            "name": "Test Platform 6",
        },
        {
            "name": "Test Platform 7",
        },
    ]
    bulk_update_data = {
        "description": "New description",
        "network_driver": "cisco_xe",
    }

    @classmethod
    def setUpTestData(cls):
        # Protected FK to SoftwareImageFile prevents deletion
        DeviceTypeToSoftwareImageFile.objects.all().delete()
        # Protected FK to SoftwareVersion prevents deletion
        Device.objects.all().update(software_version=None)
        InventoryItem.objects.all().update(software_version=None)
        VirtualMachine.objects.all().update(software_version=None)

    @override_settings(
        NETWORK_DRIVERS={
            "netmiko": {"cisco_ios": "custom_cisco_netmiko"},
            "custom_tool": {"custom_network_driver": "custom_tool_driver"},
        },
    )
    def test_network_driver_mappings(self):
        """
        Check that network_driver_mappings field is correctly exposed by the API
        """
        platform1 = Platform.objects.create(name="Test network driver mappings 1", network_driver="cisco_ios")
        platform2 = Platform.objects.create(
            name="Test network driver mappings 2", network_driver="custom_network_driver"
        )
        self.add_permissions("dcim.view_platform")

        with self.subTest("Test cisco_ios platform with overridden netmiko driver"):
            url = reverse("dcim-api:platform-detail", kwargs={"pk": platform1.pk})
            response = self.client.get(url, **self.header)
            self.assertDictEqual(platform1.network_driver_mappings, response.data["network_driver_mappings"])

        with self.subTest("Test platform with custom network_driver with custom mapped driver"):
            url = reverse("dcim-api:platform-detail", kwargs={"pk": platform2.pk})
            response = self.client.get(url, **self.header)
            self.assertDictEqual(platform2.network_driver_mappings, response.data["network_driver_mappings"])


class DeviceTest(APIViewTestCases.APIViewTestCase):
    model = Device
    choices_fields = ["face"]
    validation_excluded_fields = [
        "software_image_files",  # M2M field, excluded by default
    ]

    @classmethod
    def setUpTestData(cls):
        Controller.objects.filter(controller_device__isnull=False).delete()
        Device.objects.all().delete()
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]

        rack_status = Status.objects.get_for_model(Rack).first()
        racks = (
            Rack.objects.create(name="Rack 1", location=locations[0], status=rack_status),
            Rack.objects.create(name="Rack 2", location=locations[1], status=rack_status),
        )

        device_statuses = Status.objects.get_for_model(Device)

        cluster_type = ClusterType.objects.create(name="Cluster Type 1")

        clusters = (
            Cluster.objects.create(name="Cluster 1", cluster_type=cluster_type),
            Cluster.objects.create(name="Cluster 2", cluster_type=cluster_type),
            Cluster.objects.create(name="Cluster 3", cluster_type=cluster_type),
        )

        secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
        )

        device_type = DeviceType.objects.first()
        device_role = Role.objects.get_for_model(Device).first()

        software_version = SoftwareVersion.objects.first()
        software_image_files = (
            SoftwareImageFile.objects.create(
                status=Status.objects.get_for_model(SoftwareImageFile).first(),
                software_version=software_version,
                image_file_name="test_software_image_file_1.bin",
            ),
            SoftwareImageFile.objects.create(
                status=Status.objects.get_for_model(SoftwareImageFile).last(),
                software_version=software_version,
                image_file_name="test_software_image_file_2.bin",
            ),
        )
        for software_image_file in software_image_files:
            software_image_file.device_types.add(device_type)

        device1 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_statuses[0],
            name="Device 1",
            location=locations[0],
            rack=racks[0],
            cluster=clusters[0],
            secrets_group=secrets_groups[0],
            local_config_context_data={"A": 1},
            software_version=software_version,
        )
        device1.clusters.add(clusters[1])
        device2 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_statuses[0],
            name="Device 2",
            location=locations[0],
            rack=racks[0],
            cluster=clusters[0],
            secrets_group=secrets_groups[0],
            local_config_context_data={"B": 2},
            software_version=software_version,
        )
        device2.clusters.add(clusters[1])
        device3 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_statuses[0],
            name="Device 3",
            location=locations[0],
            rack=racks[0],
            cluster=clusters[0],
            secrets_group=secrets_groups[0],
            local_config_context_data={"C": 3},
        )
        device3.clusters.add(clusters[1])

        cls.create_data = [
            {
                "device_type": device_type.pk,
                "role": device_role.pk,
                "asset_tag": generate_random_device_asset_tag_of_specified_size(100),
                "status": device_statuses[1].pk,
                "name": "Test Device 4",
                "location": locations[1].pk,
                "rack": racks[1].pk,
                "secrets_group": secrets_groups[1].pk,
                "software_version": software_version.pk,
                "software_image_files": [software_image_files[0].pk, software_image_files[1].pk],
            },
            {
                "device_type": device_type.pk,
                "role": device_role.pk,
                "status": device_statuses[1].pk,
                "asset_tag": generate_random_device_asset_tag_of_specified_size(100),
                "name": "Test Device 5",
                "location": locations[1].pk,
                "rack": racks[1].pk,
                "secrets_group": secrets_groups[1].pk,
                "software_version": software_version.pk,
                "software_image_files": [software_image_files[0].pk],
            },
            {
                "device_type": device_type.pk,
                "role": device_role.pk,
                "status": device_statuses[1].pk,
                "asset_tag": generate_random_device_asset_tag_of_specified_size(100),
                "name": "Test Device 6",
                "location": locations[1].pk,
                "rack": racks[1].pk,
                "secrets_group": secrets_groups[1].pk,
            },
        ]
        cls.bulk_update_data = {
            "status": device_statuses[1].pk,
        }

    def test_config_context_excluded_by_default_in_list_view(self):
        """
        Check that config context data is excluded by default in the devices list.
        """
        self.add_permissions("dcim.view_device")
        url = reverse("dcim-api:device-list")
        response = self.client.get(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertNotIn("config_context", response.data["results"][0])

    def test_config_context_included(self):
        """
        Check that config context data can be included by passing ?include=config_context.
        """
        self.add_permissions("dcim.view_device")
        url = reverse("dcim-api:device-list") + "?include=config_context"
        response = self.client.get(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("config_context", response.data["results"][0])
        self.assertEqual(response.data["results"][0]["config_context"], {"A": 1})

    def test_unique_name_per_location_constraint(self):
        """
        Check that creating a device with a duplicate name within a location fails.
        """
        device = Device.objects.first()
        data = {
            "device_type": device.device_type.pk,
            "role": device.role.pk,
            "location": device.location.pk,
            "name": device.name,
        }

        self.add_permissions("dcim.add_device")
        url = reverse("dcim-api:device-list")
        response = self.client.post(url, data, format="json", **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_local_config_context_schema_validation_pass(self):
        """
        Given a config context schema
        And a device with local context that conforms to that schema
        Assert that the local context passes schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"A": {"type": "integer"}}}
        )
        self.add_permissions("dcim.change_device", "extras.view_configcontextschema")

        patch_data = {"local_config_context_schema": str(schema.pk)}

        response = self.client.patch(
            self._get_detail_url(Device.objects.get(name="Device 1")), patch_data, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(str(response.data["local_config_context_schema"]["url"]), self.absolute_api_url(schema))

    def test_local_config_context_schema_schema_validation_fails(self):
        """
        Given a config context schema
        And a device with local context that *does not* conform to that schema
        Assert that the local context fails schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 2", data_schema={"type": "object", "properties": {"B": {"type": "string"}}}
        )
        # Add object-level permission
        self.add_permissions("dcim.change_device")

        patch_data = {"local_config_context_schema": str(schema.pk)}

        response = self.client.patch(
            self._get_detail_url(Device.objects.get(name="Device 2")), patch_data, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_patching_primary_ip4_success(self):
        """
        Validate we can set primary_ip4 on a device using a PATCH.
        """
        # Add object-level permission
        self.add_permissions("dcim.change_device", "ipam.view_ipaddress")

        dev = Device.objects.get(name="Device 3")
        intf_status = Status.objects.get_for_model(Interface).first()
        dev_intf = Interface.objects.create(name="Ethernet1", device=dev, type="1000base-t", status=intf_status)
        ipaddr_status = Status.objects.get_for_model(IPAddress).first()
        prefix_status = Status.objects.get_for_model(Prefix).first()
        namespace = Namespace.objects.first()
        Prefix.objects.create(prefix="192.0.2.0/24", namespace=namespace, status=prefix_status)
        dev_ip_addr = IPAddress.objects.create(address="192.0.2.1/24", namespace=namespace, status=ipaddr_status)
        dev_intf.add_ip_addresses(dev_ip_addr)

        patch_data = {"primary_ip4": dev_ip_addr.pk}

        response = self.client.patch(
            self._get_detail_url(Device.objects.get(name="Device 3")), patch_data, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        dev.refresh_from_db()
        self.assertEqual(dev.primary_ip4, dev_ip_addr)

    def test_creating_device_with_unassigned_primary_ip4(self):
        """
        Validate we can create a device with a primary_ip4 not assigned to any interface, only if the config permits.
        """
        self.add_permissions(
            "dcim.add_device",
            "dcim.view_devicetype",
            "dcim.view_location",
            "extras.view_role",
            "extras.view_status",
            "ipam.view_ipaddress",
        )

        namespace = Namespace.objects.first()
        Prefix.objects.create(
            prefix="192.0.2.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_addr = IPAddress.objects.create(
            address="192.0.2.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        post_data = {key: self.create_data[0][key] for key in ("name", "device_type", "role", "status", "location")}
        post_data["primary_ip4"] = ip_addr.pk

        response = self.client.post(self._get_list_url(), post_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("primary_ip4", response.data)

        with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
            response = self.client.post(self._get_list_url(), post_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(Device.objects.get(pk=response.data["id"]).primary_ip4, ip_addr)

    def test_patching_device_redundancy_group(self):
        """
        Validate we can set device redundancy group on a device using a PATCH.
        """
        # Add object-level permission
        self.add_permissions("dcim.change_device", "dcim.view_deviceredundancygroup")

        device_redundancy_group = DeviceRedundancyGroup.objects.first()

        d3 = Device.objects.get(name="Device 3")

        # Validate set both redundancy group membership only
        patch_data = {"device_redundancy_group": device_redundancy_group.pk}

        response = self.client.patch(self._get_detail_url(d3), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        d3.refresh_from_db()

        self.assertEqual(
            d3.device_redundancy_group,
            device_redundancy_group,
        )
        # Validate set both redundancy group membership and priority
        patch_data = {"device_redundancy_group": device_redundancy_group.pk, "device_redundancy_group_priority": 1}

        response = self.client.patch(self._get_detail_url(d3), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        d3.refresh_from_db()

        self.assertEqual(
            d3.device_redundancy_group_priority,
            1,
        )

        # Validate error on priority patch only
        patch_data = {"device_redundancy_group_priority": 1}

        response = self.client.patch(
            self._get_detail_url(Device.objects.get(name="Device 2")), patch_data, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def _parent_device_test_data(self):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        device_status = Status.objects.get_for_model(Device).first()
        device_role = Role.objects.get_for_model(Device).first()
        device_type = DeviceType.objects.first()

        device_type_parent = DeviceType.objects.create(
            manufacturer=device_type.manufacturer,
            model=f"{device_type.model} Parent",
            u_height=device_type.u_height,
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT,
        )
        device_type_child = DeviceType.objects.create(
            manufacturer=device_type.manufacturer,
            model=f"{device_type.model} Child",
            u_height=device_type.u_height,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )

        parent_device = Device.objects.create(
            device_type=device_type_parent,
            role=device_role,
            status=device_status,
            name="Device Parent",
            location=location,
        )
        device_bay_1 = DeviceBay.objects.create(name="db1", device_id=parent_device.pk)
        device_bay_2 = DeviceBay.objects.create(name="db2", device_id=parent_device.pk)

        return parent_device, device_bay_1, device_bay_2, device_type_child

    def test_creating_device_with_parent_bay(self):
        # Create test data
        parent_device, device_bay_1, device_bay_2, device_type_child = self._parent_device_test_data()

        self.add_permissions(
            "dcim.add_device",
            "dcim.view_device",
            "dcim.view_devicetype",
            "extras.view_role",
            "extras.view_status",
            "dcim.view_location",
            "dcim.view_devicebay",
        )
        url = reverse("dcim-api:device-list")

        # Test creating device with parent bay by device bay data
        data = {
            "device_type": device_type_child.pk,
            "role": parent_device.role.pk,
            "location": parent_device.location.pk,
            "name": "Device parent bay test #1",
            "status": parent_device.status.pk,
            "parent_bay": {"device": {"name": parent_device.name}, "name": device_bay_1.name},
        }

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

        created_device = Device.objects.get(name="Device parent bay test #1")
        self.assertEqual(created_device.parent_bay.pk, device_bay_1.pk)

        # Test creating device with parent bay by device_bay.pk
        data = {
            "device_type": device_type_child.pk,
            "role": parent_device.role.pk,
            "location": parent_device.location.pk,
            "name": "Device parent bay test #2",
            "status": parent_device.status.pk,
            "parent_bay": device_bay_2.pk,
        }

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

        created_device = Device.objects.get(name="Device parent bay test #2")
        self.assertEqual(created_device.parent_bay.pk, device_bay_2.pk)

        # Test creating device with parent bay already taken
        data = {
            "device_type": device_type_child.pk,
            "role": parent_device.role.pk,
            "location": parent_device.location.pk,
            "name": "Device parent bay test #3",
            "status": parent_device.status.pk,
            "parent_bay": device_bay_1.pk,
        }

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Cannot install device; parent bay is already taken", response.content.decode(response.charset))

        # Assert that on the #1 device, parent bay stayed the same
        old_device = Device.objects.get(name="Device parent bay test #1")
        self.assertEqual(old_device.parent_bay.pk, device_bay_1.pk)

    def test_update_device_with_parent_bay(self):
        # Create test data
        parent_device, device_bay_1, device_bay_2, device_type_child = self._parent_device_test_data()

        self.add_permissions("dcim.change_device", "dcim.view_devicebay")

        child_device = Device.objects.create(
            device_type=device_type_child,
            role=parent_device.role,
            location=parent_device.location,
            name="Device parent bay test #4",
            status=parent_device.status,
        )
        # Test setting parent bay during the update
        patch_data = {"parent_bay": device_bay_1.pk}
        response = self.client.patch(self._get_detail_url(child_device), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        updated_device = Device.objects.get(name="Device parent bay test #4")
        self.assertEqual(updated_device.parent_bay.pk, device_bay_1.pk)

        # Changing the parent bay is not allowed without removing it first
        patch_data = {"parent_bay": device_bay_2.pk}
        response = self.client.patch(self._get_detail_url(child_device), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            f"Cannot install the specified device; device is already installed in {device_bay_1.name}",
            response.content.decode(response.charset),
        )

        # Assert that parent bay stayed the same
        updated_device = Device.objects.get(name="Device parent bay test #4")
        self.assertEqual(updated_device.parent_bay.pk, device_bay_1.pk)

    def test_reassign_device_to_parent_bay(self):
        # Create test data
        parent_device, device_bay_1, device_bay_2, device_type_child = self._parent_device_test_data()
        device_name = "Device parent bay test #5"
        child_device = Device.objects.create(
            device_type=device_type_child,
            role=parent_device.role,
            location=parent_device.location,
            name=device_name,
            status=parent_device.status,
        )
        device_bay_1.installed_device = child_device
        device_bay_1.save()

        self.add_permissions("dcim.change_device", "dcim.view_device", "dcim.change_devicebay", "dcim.view_devicebay")
        child_device_detail_url = self._get_detail_url(child_device)

        response = self.client.get(child_device_detail_url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.json()["parent_bay"]["id"], str(device_bay_1.pk))

        # Test unassigning parent bay
        patch_data = {"parent_bay": None}
        response = self.client.patch(child_device_detail_url, patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        child_device.refresh_from_db()
        with self.assertRaises(DeviceBay.DoesNotExist):
            _ = child_device.parent_bay

        # And assign it again
        patch_data = {"parent_bay": device_bay_2.pk}
        response = self.client.patch(child_device_detail_url, patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        child_device.refresh_from_db()
        self.assertEqual(child_device.parent_bay.pk, device_bay_2.pk)

        # Unassign it through device bay
        patch_data = {"installed_device": None}
        response = self.client.patch(self._get_detail_url(device_bay_2), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        child_device.refresh_from_db()
        self.assertFalse(hasattr(child_device, "parent_bay"))

        # And assign through device bay
        patch_data = {"installed_device": child_device.pk}
        response = self.client.patch(self._get_detail_url(device_bay_1), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        child_device.refresh_from_db()
        self.assertEqual(child_device.parent_bay.pk, device_bay_1.pk)

    def test_list_query_count_with_device_bays(self):
        """
        Listing devices must not run an extra query per device to resolve the reverse one-to-one `parent_bay`.
        """
        self.add_permissions("dcim.view_device", "dcim.view_devicebay")
        list_url = reverse("dcim-api:device-list")

        parent_device, device_bay_1, device_bay_2, device_type_child = self._parent_device_test_data()
        device_status = Status.objects.get_for_model(Device).first()
        device_role = Role.objects.get_for_model(Device).first()

        for name, device_bay in (("Child device in bay 1", device_bay_1), ("Child device in bay 2", device_bay_2)):
            child_device = Device.objects.create(
                device_type=device_type_child,
                role=device_role,
                status=device_status,
                name=name,
                location=parent_device.location,
            )
            device_bay.installed_device = child_device
            device_bay.save()

        with AssertNoRepeatedQueries(self):
            response = self.client.get(list_url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        # AssertNoRepeatedQueries allows up to 10 repeats, more than this test has devices, so check for the per-row query
        # directly. Without the join, the serializer looks up each Device's parent bay in a separate query that filters
        # on installed_device_id. The list query itself has no WHERE clause on that column, so any query that has one is
        # a per-row query. At depth 1 the API renders parent_bay as a nested DeviceBay rather than a reference.
        installed_device_column = (
            f"{connection.ops.quote_name(DeviceBay._meta.db_table)}.{connection.ops.quote_name('installed_device_id')}"
        )
        for depth in (0, 1):
            with self.subTest(depth=depth):
                with CaptureQueriesContext(connection) as ctx:
                    response = self.client.get(f"{list_url}?depth={depth}&limit=0", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(len([result for result in response.json()["results"] if result["parent_bay"]]), 2)
                self.assertEqual(
                    [q["sql"] for q in ctx.captured_queries if f"WHERE {installed_device_column} =" in q["sql"]], []
                )

    def test_parent_bay_location_and_rack_must_match_parent_device(self):
        """Installing a device in a device bay requires matching the parent's location/rack (#8497)."""
        parent_device, device_bay_1, device_bay_2, device_type_child = self._parent_device_test_data()
        rack = Rack.objects.create(
            name="Parent bay test rack",
            location=parent_device.location,
            status=Status.objects.get_for_model(Rack).first(),
        )
        parent_device.rack = rack
        parent_device.save()

        self.add_permissions(
            "dcim.add_device",
            "dcim.change_device",
            "dcim.view_device",
            "dcim.view_devicetype",
            "extras.view_role",
            "extras.view_status",
            "dcim.view_location",
            "dcim.view_rack",
            "dcim.view_devicebay",
        )
        url = reverse("dcim-api:device-list")

        # An unracked child cannot be installed in a bay of a racked parent device
        data = {
            "device_type": device_type_child.pk,
            "role": parent_device.role.pk,
            "location": parent_device.location.pk,
            "name": "Device parent bay test #7",
            "status": parent_device.status.pk,
            "parent_bay": device_bay_1.pk,
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            "must first be assigned to the location/rack of the parent device",
            response.content.decode(response.charset),
        )
        device_bay_1.refresh_from_db()
        self.assertIsNone(device_bay_1.installed_device)

        # A child assigned to the parent's location and rack installs successfully
        data["rack"] = rack.pk
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        created_device = Device.objects.get(name="Device parent bay test #7")
        self.assertEqual(created_device.parent_bay.pk, device_bay_1.pk)

        # An existing child in a different location cannot be installed via PATCH
        other_location = (
            Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))
            .exclude(pk=parent_device.location.pk)
            .first()
        )
        child_device = Device.objects.create(
            device_type=device_type_child,
            role=parent_device.role,
            location=other_location,
            name="Device parent bay test #8",
            status=parent_device.status,
        )
        patch_data = {"parent_bay": device_bay_2.pk}
        response = self.client.patch(self._get_detail_url(child_device), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        device_bay_2.refresh_from_db()
        self.assertIsNone(device_bay_2.installed_device)


class ModuleTestCase(APIViewTestCases.APIViewTestCase):
    model = Module

    @classmethod
    def setUpTestData(cls):
        cls.module_type = ModuleType.objects.first()
        cls.module_bay = ModuleBay.objects.filter(installed_module__isnull=True).first()
        cls.module_status = Status.objects.get_for_model(Module).first()
        cls.location = Location.objects.get_for_model(Module).first()
        cls.create_data = [
            {
                "module_type": cls.module_type.pk,
                "parent_module_bay": cls.module_bay.pk,
                "status": cls.module_status.pk,
            },
            {
                "module_type": cls.module_type.pk,
                "location": cls.location.pk,
                "status": cls.module_status.pk,
            },
            {
                "module_type": cls.module_type.pk,
                "location": cls.location.pk,
                "serial": "test module serial xyz",
                "asset_tag": "test module 2",
                "status": cls.module_status.pk,
            },
            {
                "module_type": cls.module_type.pk,
                "location": cls.location.pk,
                "asset_tag": "Test Module 3",
                "status": cls.module_status.pk,
            },
            {
                "module_type": cls.module_type.pk,
                "location": cls.location.pk,
                "serial": "test module serial abc",
                "status": cls.module_status.pk,
            },
        ]
        cls.bulk_update_data = {
            "tenant": Tenant.objects.first().pk,
        }

        cls.update_data = {
            "serial": "new serial 789",
            "asset_tag": "new asset tag 789",
            "status": Status.objects.get_for_model(Module).last().pk,
        }

    def get_deletable_object_pks(self):
        # Since Modules and ModuleBays are nestable, we need to delete Modules that don't have any child Modules
        return Module.objects.exclude(module_bays__installed_module__isnull=False).values_list("pk", flat=True)[:3]

    def test_parent_module_bay_location_validation(self):
        """Assert that a module can have a parent_module_bay or a location but not both."""

        self.add_permissions(
            "dcim.add_module", "dcim.view_moduletype", "dcim.view_location", "dcim.view_modulebay", "extras.view_status"
        )
        data = {
            "module_type": self.module_type.pk,
            "location": self.location.pk,
            "parent_module_bay": self.module_bay.pk,
            "status": self.module_status.pk,
        }
        url = self._get_list_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["Only one of parent_module_bay or location must be set"]},
        )

        data.pop("parent_module_bay")
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data.pop("location")
        data["parent_module_bay"] = self.module_bay.pk
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data.pop("parent_module_bay")
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"__all__": ["One of location or parent_module_bay must be set"]},
        )

    def test_serial_module_type_unique_validation(self):
        self.add_permissions("dcim.add_module", "dcim.view_location", "dcim.view_moduletype", "extras.view_status")
        data = {
            "module_type": self.module_type.pk,
            "location": self.location.pk,
            "status": self.module_status.pk,
        }
        url = self._get_list_url()
        # create multiple instances with null serial
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        data["serial"] = ""
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        data["serial"] = None
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data["serial"] = "xyz"
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["The fields module_type, serial must make a unique set."]},
        )

    def test_asset_tag_unique_validation(self):
        self.add_permissions("dcim.add_module", "dcim.view_location", "dcim.view_moduletype", "extras.view_status")
        data = {
            "module_type": self.module_type.pk,
            "location": self.location.pk,
            "status": self.module_status.pk,
            "asset_tag": "xyz123",
        }
        url = self._get_list_url()
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"asset_tag": ["module with this Asset tag already exists."]},
        )


class ConsolePortTest(Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = ConsolePort
    peer_termination_type = ConsoleServerPort
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Console Port 1",
            },
            {
                "module": cls.module.pk,
                "name": "Console Port 2",
            },
            {
                "device": cls.device.pk,
                "name": "Console Port 3",
            },
        ]


class ConsoleServerPortTest(Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = ConsoleServerPort
    peer_termination_type = ConsolePort
    modular_component_create_data = {"type": ConsolePortTypeChoices.TYPE_RJ45}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Console Server Port 1",
            },
            {
                "module": cls.module.pk,
                "name": "Console Server Port 2",
            },
            {
                "device": cls.device.pk,
                "name": "Console Server Port 3",
            },
        ]


class PowerPortTest(Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = PowerPort
    peer_termination_type = PowerOutlet
    modular_component_create_data = {"type": PowerPortTypeChoices.TYPE_NEMA_1030P}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Power Port 1",
            },
            {
                "module": cls.module.pk,
                "name": "Power Port 2",
            },
            {
                "device": cls.device.pk,
                "name": "Power Port 3",
            },
        ]


class PowerOutletTest(Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = PowerOutlet
    peer_termination_type = PowerPort
    choices_fields = ["feed_leg", "type"]
    modular_component_create_data = {"type": PowerOutletTypeChoices.TYPE_IEC_C13}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Power Outlet 1",
            },
            {
                "module": cls.module.pk,
                "name": "Power Outlet 2",
            },
            {
                "device": cls.device.pk,
                "name": "Power Outlet 3",
            },
        ]


class InterfaceTest(Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = Interface
    peer_termination_type = Interface
    choices_fields = ["duplex", "mode", "type", "port_type"]
    validation_excluded_fields = [
        "tagged_vlans",  # M2M field, excluded by default
    ]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        interface_status = Status.objects.get_for_model(Interface).first()
        cls.modular_component_create_data = {
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "status": interface_status.pk,
        }
        cls.devices = (
            cls.device,
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                status=cls.device_status,
                name="Device 2",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                status=cls.device_status,
                name="Device 3",
                location=cls.location,
            ),
        )

        cls.virtual_chassis = VirtualChassis.objects.create(
            name="Virtual Chassis 1", master=cls.devices[0], domain="domain-1"
        )
        Device.objects.filter(id=cls.devices[0].id).update(virtual_chassis=cls.virtual_chassis, vc_position=1)
        Device.objects.filter(id=cls.devices[1].id).update(virtual_chassis=cls.virtual_chassis, vc_position=2)

        # Interfaces have special handling around the "Active" status so let's set our interfaces to something else.
        non_default_status = Status.objects.get_for_model(Interface).exclude(name="Active").first()
        intf_role = Role.objects.get_for_model(Interface).first()
        cls.interfaces = (
            Interface.objects.create(
                device=cls.devices[0],
                name="Test Interface 1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                port_type=PortTypeChoices.TYPE_8P8C,
                status=non_default_status,
                role=intf_role,
            ),
            Interface.objects.create(
                device=cls.devices[0],
                name="Test Interface 2",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                port_type=PortTypeChoices.TYPE_8P8C,
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.devices[0],
                name="Test Interface 3",
                type=InterfaceTypeChoices.TYPE_BRIDGE,
                status=non_default_status,
                role=intf_role,
            ),
            Interface.objects.create(
                device=cls.devices[1],
                name="Test Interface 4",
                type=InterfaceTypeChoices.TYPE_1GE_GBIC,
                port_type=PortTypeChoices.TYPE_8P8C,
                status=non_default_status,
                role=intf_role,
            ),
            Interface.objects.create(
                device=cls.devices[1],
                name="Test Interface 5",
                type=InterfaceTypeChoices.TYPE_LAG,
                status=non_default_status,
            ),
            Interface.objects.create(
                device=cls.devices[2],
                name="Test Interface 6",
                type=InterfaceTypeChoices.TYPE_LAG,
                status=non_default_status,
                role=intf_role,
            ),
            Interface.objects.create(
                device=cls.devices[2],
                name="Test Interface 7",
                type=InterfaceTypeChoices.TYPE_1GE_GBIC,
                port_type=PortTypeChoices.TYPE_8P8C,
                status=non_default_status,
                role=intf_role,
            ),
            Interface.objects.create(
                device=cls.devices[2],
                name="Test Interface 8",
                type=InterfaceTypeChoices.TYPE_1GE_GBIC,
                port_type=PortTypeChoices.TYPE_8P8C,
                status=non_default_status,
                role=intf_role,
            ),
        )

        vlan_group = VLANGroup.objects.create(name="Test VLANGroup 1")
        vlan_status = Status.objects.get_for_model(VLAN).first()
        cls.vlans = (
            VLAN.objects.create(name="VLAN 1", vid=1, status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(name="VLAN 2", vid=2, status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(name="VLAN 3", vid=3, status=vlan_status, vlan_group=vlan_group),
        )

        cls.create_data = [
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 8",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "port_type": PortTypeChoices.TYPE_8P8C,
                "status": interface_status.pk,
                "role": intf_role.pk,
                "mode": InterfaceModeChoices.MODE_TAGGED,
                "tagged_vlans": [cls.vlans[0].pk, cls.vlans[1].pk],
                "untagged_vlan": cls.vlans[2].pk,
                "mac_address": "00-01-02-03-04-05",
            },
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 9",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "port_type": PortTypeChoices.TYPE_8P8C,
                "status": interface_status.pk,
                "role": intf_role.pk,
                "mode": InterfaceModeChoices.MODE_TAGGED,
                "bridge": cls.interfaces[3].pk,
                "tagged_vlans": [cls.vlans[0].pk, cls.vlans[1].pk],
                "untagged_vlan": cls.vlans[2].pk,
                "mac_address": None,
            },
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 10",
                "type": InterfaceTypeChoices.TYPE_VIRTUAL,
                "status": interface_status.pk,
                "mode": InterfaceModeChoices.MODE_TAGGED,
                "parent_interface": cls.interfaces[1].pk,
                "tagged_vlans": [cls.vlans[0].pk, cls.vlans[1].pk],
                "untagged_vlan": cls.vlans[2].pk,
            },
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 11",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "status": interface_status.pk,
                "speed": InterfaceSpeedChoices.SPEED_1G,
            },
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 12",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "status": interface_status.pk,
                "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            },
            {
                "device": cls.devices[0].pk,
                "name": "Test Interface 13",
                "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                "status": interface_status.pk,
                "speed": InterfaceSpeedChoices.SPEED_1G,
                "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            },
        ]

        cls.untagged_vlan_data = {
            "device": cls.devices[0].pk,
            "name": "expected-to-fail",
            "type": InterfaceTypeChoices.TYPE_VIRTUAL,
            "status": interface_status.pk,
            "untagged_vlan": cls.vlans[0].pk,
        }

        cls.common_device_or_vc_data = [
            {
                "device": cls.devices[0].pk,
                "name": "interface test 1",
                "type": InterfaceTypeChoices.TYPE_VIRTUAL,
                "status": interface_status.pk,
                "parent_interface": cls.interfaces[3].id,  # belongs to different device but same vc
                "bridge": cls.interfaces[2].id,  # belongs to different device but same vc
            },
            {
                "device": cls.devices[0].pk,
                "name": "interface test 2",
                "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
                "port_type": PortTypeChoices.TYPE_8P8C,
                "status": interface_status.pk,
                "lag": cls.interfaces[4].id,  # belongs to different device but same vc
            },
        ]

        cls.interfaces_not_belonging_to_same_device_data = [
            [
                "parent",
                {
                    "device": cls.devices[0].pk,
                    "name": "interface test 1",
                    "role": intf_role.pk,
                    "type": InterfaceTypeChoices.TYPE_VIRTUAL,
                    "status": interface_status.pk,
                    "parent_interface": cls.interfaces[6].id,  # do not belong to same device or vc
                },
            ],
            [
                "bridge",
                {
                    "device": cls.devices[0].pk,
                    "name": "interface test 2",
                    "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
                    "port_type": PortTypeChoices.TYPE_8P8C,
                    "role": intf_role.pk,
                    "status": interface_status.pk,
                    "bridge": cls.interfaces[6].id,  # does not belong to same device or vc
                },
            ],
            [
                "lag",
                {
                    "device": cls.devices[0].pk,
                    "name": "interface test 3",
                    "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
                    "port_type": PortTypeChoices.TYPE_8P8C,
                    "status": interface_status.pk,
                    "lag": cls.interfaces[6].id,  # does not belong to same device or vc
                },
            ],
        ]

    def test_interface_list_avoids_natural_key_n_plus_one(self):
        """Serializing the interfaces list must not issue one dcim_location query per interface.

        The always-present `natural_slug` field calls `natural_key()`, which traverses device -> location
        because Device's natural key includes location under DEVICE_UNIQUENESS=LOCATION_TENANT_NAME.
        `device.location` is a second-level relation, so without prefetching it is a query per row (N+1).
        """
        self.add_permissions("dcim.view_interface")
        interface_status = Status.objects.get_for_model(Interface).first()
        for i in range(15):  # enough rows to exceed the default threshold when the N+1 is present
            Interface.objects.create(
                device=self.devices[0],
                name=f"n-plus-one-{i}",
                status=interface_status,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            )
        url = reverse("dcim-api:interface-list")
        with override_config(DEVICE_UNIQUENESS=DeviceUniquenessChoices.LOCATION_TENANT_NAME):
            with AssertNoRepeatedQueries(self, threshold=10):
                response = self.client.get(f"{url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_interface_list_joins_the_nested_device_parent_bay_only_at_depth_1(self):
        """At depth 1, each interface includes its full nested Device.

        Device.parent_bay is a reverse one-to-one relation, so the list query must join it.
        """
        self.add_permissions("dcim.view_interface", "dcim.view_device")
        url = reverse("dcim-api:interface-list")
        bay_table = connection.ops.quote_name(DeviceBay._meta.db_table)

        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(f"{url}?depth=1&limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertGreater(
            len([result for result in response.json()["results"] if "parent_bay" in (result["device"] or {})]), 1
        )
        self.assertEqual([q["sql"] for q in ctx.captured_queries if f"FROM {bay_table}" in q["sql"]], [])

        # At depth 0 the API renders each device as a reference (id, object_type and url) without parent_bay, so the
        # query has no reason to join the device bay table.
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(f"{url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual([q["sql"] for q in ctx.captured_queries if bay_table in q["sql"]], [])

    def test_untagged_vlan_requires_mode(self):
        """Test that when an `untagged_vlan` is specified, `mode` is also required."""
        self.add_permissions("dcim.add_interface", "dcim.view_device", "extras.view_status", "ipam.view_vlan")

        # This will fail.
        url = self._get_list_url()
        self.assertHttpStatus(
            self.client.post(url, self.untagged_vlan_data, format="json", **self.header), status.HTTP_400_BAD_REQUEST
        )

        # Now let's add mode and it will work.
        self.untagged_vlan_data["mode"] = InterfaceModeChoices.MODE_ACCESS
        self.assertHttpStatus(
            self.client.post(url, self.untagged_vlan_data, format="json", **self.header), status.HTTP_201_CREATED
        )

    def test_tagged_vlan_must_be_in_the_location_or_parent_locations_of_the_parent_device(self):
        self.add_permissions(
            "dcim.add_interface", "dcim.view_interface", "dcim.view_device", "extras.view_status", "ipam.view_vlan"
        )

        interface_status = Status.objects.get_for_model(Interface).first()
        location = self.devices[0].location
        location_ids = [ancestor.id for ancestor in location.ancestors()]
        non_valid_locations = Location.objects.exclude(pk__in=location_ids)
        faulty_vlan = self.vlans[0]
        faulty_vlan.locations.set([non_valid_locations.first().pk])
        faulty_vlan.validated_save()
        faulty_data = {
            "device": self.devices[0].pk,
            "name": "Test Vlans Interface",
            "type": "virtual",
            "status": interface_status.pk,
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "parent_interface": self.interfaces[1].pk,
            "tagged_vlans": [faulty_vlan.pk, self.vlans[1].pk],
            "untagged_vlan": self.vlans[2].pk,
        }
        response = self.client.post(self._get_list_url(), data=faulty_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            b"must have the same location as the interface's parent device, or is in one of the parents of the interface's parent device's location, or "
            b"it must be global.",
            response.content,
        )

    def test_interface_belonging_to_common_device_or_vc_allowed(self):
        """Test parent, bridge, and LAG interfaces belonging to common device or VC is valid"""
        self.add_permissions("dcim.add_interface", "dcim.view_device", "dcim.view_interface", "extras.view_status")

        response = self.client.post(
            self._get_list_url(), data=self.common_device_or_vc_data[0], format="json", **self.header
        )

        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        queryset = Interface.objects.get(name="interface test 1", device=self.devices[0])
        self.assertEqual(queryset.parent_interface, self.interfaces[3])
        self.assertEqual(queryset.bridge, self.interfaces[2])

        # Assert LAG
        response = self.client.post(
            self._get_list_url(), data=self.common_device_or_vc_data[1], format="json", **self.header
        )

        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        queryset = Interface.objects.get(name="interface test 2", device=self.devices[0])
        self.assertEqual(queryset.lag, self.interfaces[4])

    def test_interface_not_belonging_to_common_device_or_vc_not_allowed(self):
        """Test parent, bridge, and LAG interfaces not belonging to common device or VC is invalid"""

        self.add_permissions(
            "dcim.add_interface", "dcim.view_device", "dcim.view_interface", "extras.view_status", "extras.view_role"
        )

        for name, payload in self.interfaces_not_belonging_to_same_device_data:
            response = self.client.post(self._get_list_url(), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

            field_name = name.upper() if name == "lag" else name
            error_field_name = f"{name}_interface" if name == "parent" else name

            interface = Interface.objects.get(id=payload[error_field_name])
            self.assertEqual(
                str(response.data[error_field_name][0]),
                f"The selected {field_name} interface ({interface}) belongs to {interface.parent}, which is "
                f"not part of virtual chassis {self.virtual_chassis}.",
            )

    def test_tagged_vlan_raise_error_if_mode_not_set_to_tagged(self):
        self.add_permissions(
            "dcim.add_interface", "dcim.change_interface", "dcim.view_device", "extras.view_status", "ipam.view_vlan"
        )
        with self.subTest("On create, assert 400 status."):
            payload = {
                "device": self.devices[0].pk,
                "name": "Tagged Interface",
                "type": "1000base-t",
                "status": Status.objects.get_for_model(Interface)[0].pk,
                "mode": InterfaceModeChoices.MODE_ACCESS,
                "tagged_vlans": [self.vlans[0].pk, self.vlans[1].pk],
                "untagged_vlan": self.vlans[2].pk,
            }
            response = self.client.post(self._get_list_url(), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.data["tagged_vlans"][0], "Mode must be set to tagged when specifying tagged_vlans"
            )

        with self.subTest("On update, assert 400 status."):
            # Error
            interface = Interface.objects.create(
                device=self.devices[0],
                name="Tagged Interface",
                mode=InterfaceModeChoices.MODE_TAGGED,
                type=InterfaceTypeChoices.TYPE_VIRTUAL,
                status=Status.objects.get_for_model(Interface).first(),
                role=Role.objects.get_for_model(Interface).first(),
            )
            interface.tagged_vlans.add(self.vlans[0])
            payload = {"mode": None, "tagged_vlans": [self.vlans[2].pk]}
            response = self.client.patch(self._get_detail_url(interface), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.data["tagged_vlans"][0], "Mode must be set to tagged when specifying tagged_vlans"
            )

    def test_change_mode_from_tagged_to_others(self):
        self.add_permissions("dcim.change_interface")
        interface = Interface.objects.first()
        interface.mode = InterfaceModeChoices.MODE_TAGGED
        interface.validated_save()
        interface.tagged_vlans.add(self.vlans[0])

        with self.subTest("Update Fail"):
            payload = {"mode": InterfaceModeChoices.MODE_ACCESS}
            response = self.client.patch(self._get_detail_url(interface), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(response.data["tagged_vlans"][0], "Clear tagged_vlans to set mode to access")

        with self.subTest("Update Successful"):
            payload = {"mode": InterfaceModeChoices.MODE_ACCESS, "tagged_vlans": []}
            response = self.client.patch(self._get_detail_url(interface), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_speed_duplex_invalid_by_type(self):
        """Test that API rejects speed/duplex for disallowed interface types."""
        self.add_permissions("dcim.add_interface", "dcim.view_interface", "dcim.view_device", "extras.view_status")

        # LAG disallows speed/duplex
        for field, value in (("speed", InterfaceSpeedChoices.SPEED_1G), ("duplex", InterfaceDuplexChoices.DUPLEX_FULL)):
            with self.subTest(if_type=InterfaceTypeChoices.TYPE_LAG, field=field):
                payload = {
                    "device": self.devices[0].pk,
                    "name": f"if-lag-{field}",
                    "type": InterfaceTypeChoices.TYPE_LAG,
                    "status": Status.objects.get_for_model(Interface).first().pk,
                    field: value,
                }
                response = self.client.post(self._get_list_url(), data=payload, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)

        # Virtual/wireless disallow speed/duplex
        for if_type in (InterfaceTypeChoices.TYPE_VIRTUAL, InterfaceTypeChoices.TYPE_80211AC):
            for field, value in (
                ("speed", InterfaceSpeedChoices.SPEED_1G),
                ("duplex", InterfaceDuplexChoices.DUPLEX_FULL),
            ):
                with self.subTest(if_type=if_type, field=field):
                    payload = {
                        "device": self.devices[0].pk,
                        "name": f"if-{if_type}-{field}",
                        "type": if_type,
                        "status": Status.objects.get_for_model(Interface).first().pk,
                        field: value,
                    }
                    response = self.client.post(self._get_list_url(), data=payload, format="json", **self.header)
                    self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                    self.assertIn(field, response.data)

        # Optical disallows duplex
        with self.subTest(if_type=InterfaceTypeChoices.TYPE_10GE_SFP_PLUS, field="duplex"):
            payload = {
                "device": self.devices[0].pk,
                "name": "if-opt-duplex",
                "type": InterfaceTypeChoices.TYPE_10GE_SFP_PLUS,
                "status": Status.objects.get_for_model(Interface).first().pk,
                "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            }
            response = self.client.post(self._get_list_url(), data=payload, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIn("duplex", response.data)

    def test_update_type_to_optical_fails_when_duplex_set(self):
        """Test that changing a copper interface with duplex set to an optical type fails."""
        self.add_permissions("dcim.change_interface")
        interface = self.interfaces[0]  # 1000base-t

        # Ensure duplex is set on copper via API
        response = self.client.patch(
            self._get_detail_url(interface),
            data={"duplex": InterfaceDuplexChoices.DUPLEX_FULL},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["duplex"]["value"], InterfaceDuplexChoices.DUPLEX_FULL)

        # Attempt to change type to optical while duplex remains set
        response = self.client.patch(
            self._get_detail_url(interface),
            data={"type": InterfaceTypeChoices.TYPE_10GE_SFP_PLUS},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("duplex", response.data)

    def test_update_type_to_optical_succeeds_when_unsetting_duplex(self):
        """Test that changing type with duplex set to optical while unsetting duplex in the same request succeeds."""
        self.add_permissions("dcim.change_interface")
        interface = self.interfaces[1]  # 1000base-t

        # Ensure duplex is set on copper first
        response = self.client.patch(
            self._get_detail_url(interface),
            data={"duplex": InterfaceDuplexChoices.DUPLEX_FULL},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["duplex"]["value"], InterfaceDuplexChoices.DUPLEX_FULL)

        # Change to optical and unset duplex in same call
        response = self.client.patch(
            self._get_detail_url(interface),
            data={"type": InterfaceTypeChoices.TYPE_10GE_SFP_PLUS, "duplex": ""},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIsNone(response.data["duplex"])

    def test_list_with_depth_reduces_redis_lookups(self):
        """
        Regression test: a `depth`-expanded list request should not perform one Redis round-trip per related
        object per model-metadata lookup (CustomField/Relationship/ComputedField definitions), since the
        RequestCacheMiddleware now memoizes such lookups for the duration of the request.
        """
        self.add_permissions("dcim.view_interface")
        url = reverse("dcim-api:interface-list") + f"?depth=2&device_id={self.devices[0].pk}"

        # Baseline: with request-scoped memoization disabled (simulating pre-fix behavior), every repeated
        # CustomField/Relationship/ComputedField lookup for the same model round-trips to Redis.
        with (
            mock.patch("nautobot.core.utils.cache.get_request_cache", return_value=None),
            mock.patch.object(cache, "get", wraps=cache.get) as mock_cache_get_without,
        ):
            response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertGreater(response.data["count"], 0)

        # With request-scoped memoization enabled (the fix, wired up via RequestCacheMiddleware), repeated lookups
        # for the same model within this one request should be served locally instead of hitting Redis again.
        with mock.patch.object(cache, "get", wraps=cache.get) as mock_cache_get_with:
            response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        self.assertLess(
            mock_cache_get_with.call_count,
            mock_cache_get_without.call_count,
            "Request-scoped memoization should reduce the number of Redis cache.get calls",
        )


class FrontPortTest(Mixins.PassThroughPortPathsMixin, Mixins.BasePortTestMixin):
    model = FrontPort
    peer_termination_type = Interface
    update_data = {"label": "updated label", "description": "updated description"}

    def test_trace(self):
        """FrontPorts don't support trace."""

    def test_trace_masks_objects_the_user_cannot_view(self):
        """FrontPorts don't support trace."""

    def test_trace_cable_omits_private_and_termination_list_fields(self):
        """FrontPorts don't support trace."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.device = Device.objects.first()
        cls.device_rear_ports = (
            RearPort.objects.create(device=cls.device, name="Test FrontPort RP3", positions=100),
            RearPort.objects.create(device=cls.device, name="Test FrontPort RP4", positions=100),
        )
        cls.module = (
            Module.objects.filter(parent_module_bay__isnull=False)
            .exclude(parent_module_bay__parent_device=cls.device)
            .first()
        )
        cls.module_rear_ports = (
            RearPort.objects.create(module=cls.module, name="Test FrontPort RP1", positions=100),
            RearPort.objects.create(module=cls.module, name="Test FrontPort RP2", positions=100),
        )

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Front Port 1",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port": cls.device_rear_ports[0].pk,
                "rear_port_position": 1,
            },
            {
                "device": cls.device.pk,
                "name": "Front Port 2",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port": cls.device_rear_ports[1].pk,
                "rear_port_position": 1,
            },
            {
                "module": cls.module.pk,
                "name": "Front Port 3",
                "type": PortTypeChoices.TYPE_8P8C,
                "rear_port": cls.module_rear_ports[0].pk,
                "rear_port_position": 1,
            },
        ]

    def test_module_device_validation(self):
        """Assert that a modular component can have a module or a device but not both."""

        self.add_permissions("dcim.add_frontport", "dcim.view_device", "dcim.view_module", "dcim.view_rearport")
        data = {
            "module": self.module.pk,
            "device": self.device.pk,
            "name": "test parent module validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": self.device_rear_ports[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        self.assertEqual(
            response.json(),
            {"non_field_errors": ["module is installed in a different device"]},
        )

        data.pop("module")
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data.pop("device")
        data["module"] = self.module.pk
        data["rear_port"] = self.module_rear_ports[0].pk
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data.pop("module")
        data["rear_port_position"] = 3
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"__all__": ["Either device or module must be set"]},
        )

    def test_module_device_name_unique_validation(self):
        """Assert uniqueness constraint is enforced for (device,name) and (module,name) fields."""

        self.add_permissions("dcim.add_frontport", "dcim.view_module", "dcim.view_rearport", "dcim.view_device")
        data = {
            "module": self.module.pk,
            "name": "test modular device component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": self.module_rear_ports[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data = {
            "module": self.module.pk,
            "name": "test modular device component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": self.module_rear_ports[1].pk,
            "rear_port_position": 2,
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["The fields module, name must make a unique set."]},
        )

        data = {
            "device": self.device.pk,
            "name": "test modular device component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": self.device_rear_ports[0].pk,
            "rear_port_position": 2,
        }
        url = self._get_list_url()
        self.assertHttpStatus(self.client.post(url, data, format="json", **self.header), status.HTTP_201_CREATED)

        data = {
            "device": self.device.pk,
            "name": "test modular device component parent validation",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": self.device_rear_ports[1].pk,
            "rear_port_position": 2,
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(),
            {"non_field_errors": ["The fields device, name must make a unique set."]},
        )

    def test_front_port_list_avoids_cable_peer_n_plus_one(self):
        """Serializing the front ports list must not read each port's cable termination separately."""
        self.add_permissions("dcim.view_frontport")
        rear_port = RearPort.objects.create(device=self.device, name="n-plus-one", positions=15)
        for position in range(1, 16):
            FrontPort.objects.create(
                device=self.device,
                name=f"n-plus-one-{position}",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=rear_port,
                rear_port_position=position,
            )
        url = reverse("dcim-api:frontport-list")
        with AssertNoRepeatedQueries(self, threshold=10):
            response = self.client.get(f"{url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)


class RearPortTest(Mixins.PassThroughPortPathsMixin, Mixins.ModularDeviceComponentMixin, Mixins.BasePortTestMixin):
    model = RearPort
    peer_termination_type = Interface
    modular_component_create_data = {"type": PortTypeChoices.TYPE_8P8C}

    def test_trace(self):
        """RearPorts don't support trace."""

    def test_trace_masks_objects_the_user_cannot_view(self):
        """RearPorts don't support trace."""

    def test_trace_cable_omits_private_and_termination_list_fields(self):
        """RearPorts don't support trace."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Rear Port 1",
                "type": PortTypeChoices.TYPE_8P8C,
            },
            {
                "module": cls.module.pk,
                "name": "Rear Port 2",
                "type": PortTypeChoices.TYPE_8P8C,
            },
            {
                "device": cls.device.pk,
                "name": "Rear Port 3",
                "type": PortTypeChoices.TYPE_8P8C,
            },
        ]

    def test_rear_port_list_avoids_cable_peer_n_plus_one(self):
        """Serializing the rear ports list must not read each port's cable termination separately."""
        self.add_permissions("dcim.view_rearport")
        device = Device.objects.first()
        for i in range(15):
            RearPort.objects.create(device=device, name=f"n-plus-one-{i}", type=PortTypeChoices.TYPE_8P8C)
        url = reverse("dcim-api:rearport-list")
        with AssertNoRepeatedQueries(self, threshold=10):
            response = self.client.get(f"{url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)


class DeviceBayTest(Mixins.BaseComponentTestMixin):
    model = DeviceBay
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        device_types = (
            DeviceType.objects.filter(subdevice_role=SubdeviceRoleChoices.ROLE_PARENT).first(),
            DeviceType.objects.filter(subdevice_role=SubdeviceRoleChoices.ROLE_CHILD).first(),
            DeviceType.objects.filter(subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD).first(),
        )

        devices = (
            # "Device 1" was already created in super().setUpTestData
            Device.objects.create(
                device_type=device_types[0],
                role=cls.device_role,
                status=cls.device_status,
                name="Device 2",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=device_types[1],
                role=cls.device_role,
                status=cls.device_status,
                name="Device 3",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=device_types[1],
                role=cls.device_role,
                status=cls.device_status,
                name="Device 4",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=device_types[1],
                role=cls.device_role,
                status=cls.device_status,
                name="Device 5",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=device_types[2],
                role=cls.device_role,
                status=cls.device_status,
                name="Device 6",
                location=cls.location,
            ),
        )

        DeviceBay.objects.create(device=devices[0], name="Device Bay 1")
        DeviceBay.objects.create(device=devices[0], name="Device Bay 2")
        DeviceBay.objects.create(device=devices[0], name="Device Bay 3")

        cls.create_data = [
            {
                "device": devices[0].pk,
                "name": "Device Bay 4",
                "installed_device": devices[1].pk,
            },
            {
                "device": devices[0].pk,
                "name": "Device Bay 5",
                "installed_device": devices[2].pk,
            },
            {
                "device": devices[0].pk,
                "name": "Device Bay 6",
                "installed_device": devices[3].pk,
            },
            {
                "device": devices[0].pk,
                "name": "Device Bay 7",
                "installed_device": devices[4].pk,
            },
        ]

    def test_device_bay_list_joins_the_nested_device_parent_bay_at_depth_1(self):
        """At depth 1, each device bay includes its full nested Device.

        Device.parent_bay is a reverse one-to-one relation, so the list query must join it.
        """
        self.add_permissions("dcim.view_devicebay", "dcim.view_device")
        url = reverse("dcim-api:devicebay-list")
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(f"{url}?depth=1&limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertGreater(
            len([result for result in response.json()["results"] if "parent_bay" in result["device"]]), 1
        )
        # Without the join, the serializer looks up each Device's parent bay in a separate query that filters on
        # installed_device_id. The list query itself has no WHERE clause on that column, so any query that has one
        # is a per-row query.
        installed_device_column = (
            f"{connection.ops.quote_name(DeviceBay._meta.db_table)}.{connection.ops.quote_name('installed_device_id')}"
        )
        self.assertEqual(
            [q["sql"] for q in ctx.captured_queries if f"WHERE {installed_device_column} =" in q["sql"]], []
        )


class InventoryItemTest(Mixins.BaseComponentTestMixin, APIViewTestCases.TreeModelAPIViewTestCaseMixin):
    model = InventoryItem
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        software_versions = SoftwareVersion.objects.all()[:3]

        InventoryItem.objects.create(device=cls.device, name="Inventory Item 1", manufacturer=cls.manufacturer)
        InventoryItem.objects.create(device=cls.device, name="Inventory Item 2", manufacturer=cls.manufacturer)
        InventoryItem.objects.create(device=cls.device, name="Inventory Item 3", manufacturer=cls.manufacturer)

        cls.create_data = [
            {
                "device": cls.device.pk,
                "name": "Inventory Item 4",
                "manufacturer": cls.manufacturer.pk,
                "software_version": software_versions[0].pk,
            },
            {
                "device": cls.device.pk,
                "name": "Inventory Item 5",
                "manufacturer": cls.manufacturer.pk,
                "software_version": software_versions[1].pk,
            },
            {
                "device": cls.device.pk,
                "name": "Inventory Item 6",
                "manufacturer": cls.manufacturer.pk,
            },
        ]

    # TODO: Unskip after resolving #2908, #2909
    @skip("DRF's built-in InventoryItem nautral_key is infinitely recursive")
    def test_list_objects_ascending_ordered(self):
        pass

    @skip("DRF's built-in InventoryItem nautral_key is infinitely recursive")
    def test_list_objects_descending_ordered(self):
        pass


class ModuleBayTest(Mixins.ModularDeviceComponentMixin, Mixins.BaseComponentTestMixin):
    model = ModuleBay
    choices_fields = []
    device_field = "parent_device"
    module_field = "parent_module"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "parent_device": cls.device.pk,
                "name": "Test1",
            },
            {
                "parent_module": cls.module.pk,
                "name": "Test2",
            },
            {
                "parent_device": cls.device.pk,
                "name": "Test3",
            },
        ]

    def get_deletable_object_pks(self):
        # Since Modules and ModuleBays are nestable, we need to delete ModuleBays that don't have any child ModuleBays
        return ModuleBay.objects.filter(installed_module__isnull=True).values_list("pk", flat=True)[:3]


class CableTypeTest(APIViewTestCases.APIViewTestCase):
    model = CableType
    bulk_update_data = {
        "description": "Updated description",
    }
    choices_fields = ["polarity_method"]

    @classmethod
    def setUpTestData(cls):
        CableType.objects.create(name="Test Cable Type 1")
        CableType.objects.create(name="Test Cable Type 1x2", a_connectors=1, b_connectors=2, total_lanes=2)
        CableType.objects.create(name="Test Cable Type 1x4", a_connectors=1, b_connectors=4, total_lanes=4)

        cls.create_data = [
            {"name": "Test Cable Type 4"},
            {"name": "Test Cable Type 5", "a_connectors": 1, "b_connectors": 4, "total_lanes": 4},
            {
                "name": "Test Cable Type 6",
                "a_connectors": 1,
                "b_connectors": 8,
                "total_lanes": 8,
                "description": "8-lane breakout",
            },
        ]


class CableTest(Mixins.BaseComponentTestMixin):
    model = Cable
    bulk_update_data = {
        "length": 100,
        "length_unit": "m",
    }
    choices_fields = ["termination_a_type", "termination_b_type", "type", "length_unit"]

    # TODO: Allow updating cable terminations
    test_update_object = None

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        devices = (
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                status=cls.device_status,
                name="Device 2",
                location=cls.location,
            ),
            Device.objects.create(
                device_type=cls.device_type,
                role=cls.device_role,
                status=cls.device_status,
                name="Device 3",
                location=cls.location,
            ),
        )

        interfaces = []
        interface_status = Status.objects.get_for_model(Interface).first()
        interface_role = Role.objects.get_for_model(Interface).first()
        for device in devices:
            for i in range(0, 10):
                interfaces.append(
                    Interface.objects.create(
                        device=device,
                        type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                        name=f"eth{i}",
                        status=interface_status,
                        role=interface_role,
                    )
                )

        statuses = Status.objects.get_for_model(Cable)

        Cable.objects.create(
            termination_a=interfaces[0],
            termination_b=interfaces[10],
            label="Cable 1",
            status=statuses[0],
        )
        Cable.objects.create(
            termination_a=interfaces[1],
            termination_b=interfaces[11],
            label="Cable 2",
            status=statuses[0],
        )
        Cable.objects.create(
            termination_a=interfaces[2],
            termination_b=interfaces[12],
            label="Cable 3",
            status=statuses[0],
        )
        # An un-terminated cable so the inherited serializer/CSV/list tests exercise the
        # `CableSerializer._get_termination` "termination is None" short-circuit.
        Cable.objects.create(label="Cable 4 (uncabled)", status=statuses[0])
        # A breakout cable with two B-side terminations so the inherited serializer/CSV/list
        # tests exercise the multi-lane representation path in `CableSerializer.to_representation`.
        breakout_type = CableType.objects.create(
            name="Cable API breakout 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        breakout_cable = Cable.objects.create(
            termination_a=interfaces[3],
            termination_b=interfaces[13],
            cable_type=breakout_type,
            label="Cable 5 (breakout)",
            status=statuses[0],
        )
        breakout_cable.add_termination(interfaces[19], "B", connector=2)

        cls.create_data = [
            {
                "termination_a_type": "dcim.interface",
                "termination_a_id": interfaces[4].pk,
                "termination_b_type": "dcim.interface",
                "termination_b_id": interfaces[14].pk,
                "status": statuses[1].pk,
                "label": "Cable 4",
            },
            {
                "termination_a_type": "dcim.interface",
                "termination_a_id": interfaces[5].pk,
                "termination_b_type": "dcim.interface",
                "termination_b_id": interfaces[15].pk,
                "status": statuses[1].pk,
                "label": "Cable 5",
            },
            {
                "termination_a_type": "dcim.interface",
                "termination_a_id": interfaces[6].pk,
                "termination_b_type": "dcim.interface",
                "termination_b_id": interfaces[16].pk,
                "status": statuses[1].pk,
                "label": "Cable 6",
            },
        ]

    def test_terminations_field_on_standard_cable(self):
        """A standard (non-breakout) cable's `terminations` field exposes side-keyed brief reps at default depth."""
        self.add_permissions("dcim.view_cable")
        cable = Cable.objects.get(label="Cable 1")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        terminations = response.json()["terminations"]
        # Side/connector keying — non-breakout cables have exactly one A- and one B-side connector.
        self.assertEqual(set(terminations), {"a1", "b1"})
        # Each slot at default depth is the brief rep of the termination (mirrors termination_a/b).
        a_slot = terminations["a1"]
        b_slot = terminations["b1"]
        self.assertEqual(a_slot["object_type"], "dcim.interface")
        self.assertEqual(b_slot["object_type"], "dcim.interface")
        for key in ("id", "url"):
            self.assertIn(key, a_slot)
            self.assertIn(key, b_slot)

    def test_terminations_field_on_breakout_cable(self):
        """A breakout cable's `terminations` field surfaces every connector slot, with `null` for uncabled ones."""
        self.add_permissions("dcim.view_cable")
        cable = Cable.objects.get(label="Cable 5 (breakout)")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        terminations = response.json()["terminations"]
        # 1 A-side connector + 2 B-side connectors (from setUpTestData) — all slots present, fully cabled.
        self.assertEqual(set(terminations), {"a1", "b1", "b2"})

        self.assertIsNotNone(terminations["a1"])
        self.assertIsInstance(terminations["a1"], dict)
        self.assertEqual(set(terminations["a1"]), {"object_type", "url", "id"})

        self.assertIsNotNone(terminations["b1"])
        self.assertIsInstance(terminations["b1"], dict)
        self.assertEqual(set(terminations["b1"]), {"object_type", "url", "id"})

        self.assertIsNotNone(terminations["b2"])
        self.assertIsInstance(terminations["b2"], dict)
        self.assertEqual(set(terminations["b2"]), {"object_type", "url", "id"})

    def test_terminations_field_uncabled_breakout_slot_is_null(self):
        """An uncabled connector on a breakout cable surfaces as an explicit `null` slot."""
        self.add_permissions("dcim.view_cable")
        breakout_type = CableType.objects.create(
            name="Cable API partial breakout 1x4", a_connectors=1, b_connectors=4, total_lanes=4
        )
        free_ifaces = list(
            Interface.objects.filter(cable_termination__isnull=True).exclude(type__in=NONCONNECTABLE_IFACE_TYPES)[:2]
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cable = Cable.objects.create(
            termination_a=free_ifaces[0],
            termination_b=free_ifaces[1],
            cable_type=breakout_type,
            status=cable_status,
        )
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        terminations = response.json()["terminations"]
        self.assertEqual(set(terminations), {"a1", "b1", "b2", "b3", "b4"})

        self.assertIsNotNone(terminations["a1"])
        self.assertIsInstance(terminations["a1"], dict)
        self.assertEqual(set(terminations["a1"]), {"id", "object_type", "url"})

        self.assertIsNotNone(terminations["b1"])
        self.assertIsInstance(terminations["b1"], dict)
        self.assertEqual(set(terminations["b1"]), {"id", "object_type", "url"})

        # Slots 2-4 weren't cabled — expect explicit nulls, not absent keys.
        self.assertIsNone(terminations["b2"])
        self.assertIsNone(terminations["b3"])
        self.assertIsNone(terminations["b4"])

    def test_terminations_field_respects_depth(self):
        """`?depth>=1` expands each slot from a brief rep into the full nested termination serializer."""
        self.add_permissions("dcim.view_cable")
        cable = Cable.objects.get(label="Cable 1")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk}) + "?depth=1"
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        terminations = response.json()["terminations"]
        self.assertEqual(set(terminations), {"a1", "b1"})
        # Without view_interface permission, we get the constrained representation even at depth=1:
        a_slot = terminations["a1"]
        self.assertIsInstance(a_slot, dict)
        self.assertIn("display", a_slot)
        self.assertNotIn("name", a_slot)

        self.add_permissions("dcim.view_interface")
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        terminations = response.json()["terminations"]
        self.assertEqual(set(terminations), {"a1", "b1"})
        # With view_interface, depth=1 expands the slot value from `{id, object_type, url}` into the full Interface
        # serializer payload (which carries fields like `name`).
        a_slot = terminations["a1"]
        self.assertIsInstance(a_slot, dict)
        self.assertIn("display", a_slot)
        self.assertIn("name", a_slot)

    def test_list_query_count_does_not_grow_with_cable_count(self):
        """Listing cables must not run an extra query per cable (or per termination row) for the `terminations` field."""
        self.add_permissions("dcim.view_cable")
        list_url = reverse("dcim-api:cable-list")

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get(list_url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            return len(ctx.captured_queries)

        baseline_queries = count_queries()

        # Add three more cables (one breakout with two B-side terminations) — six new join rows
        # in total. If the prefetch on `terminations` (and `select_related` on its per-type FKs)
        # is working, query count is constant; without it, count grows ~linearly with rows.
        interfaces = list(
            Interface.objects.filter(cable_termination__isnull=True).exclude(type__in=NONCONNECTABLE_IFACE_TYPES)[:8]
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        Cable.objects.create(termination_a=interfaces[0], termination_b=interfaces[1], status=cable_status)
        Cable.objects.create(termination_a=interfaces[2], termination_b=interfaces[3], status=cable_status)
        breakout_type = CableType.objects.create(
            name="Cable API query-count breakout 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        breakout_cable = Cable.objects.create(
            termination_a=interfaces[4],
            termination_b=interfaces[5],
            cable_type=breakout_type,
            status=cable_status,
        )
        breakout_cable.add_termination(interfaces[6], "B", connector=2)

        self.assertLessEqual(count_queries(), baseline_queries)

    def test_create_with_nonexistent_termination_id_returns_400(self):
        """Posting with a `termination_a_id` that doesn't reference any row returns 400, not 500."""
        # Same permission scope as the new `terminations` write path: legacy termination_a/b
        # fields now also flow through `_apply_terminations` → `CableToCableTerminationSerializer`,
        # which applies `.restrict()` on the per-type FKs.
        self.add_permissions(
            "dcim.add_cable",
            "dcim.view_cable",
            "dcim.view_interface",
            "extras.view_status",
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        url = reverse("dcim-api:cable-list")
        response = self.client.post(
            url,
            {
                "status": cable_status.pk,
                "termination_a_type": "dcim.interface",
                "termination_a_id": "00000000-0000-0000-0000-000000000000",
                "termination_b_type": "dcim.interface",
                "termination_b_id": "00000000-0000-0000-0000-000000000001",
                "label": "Cable with bogus terminations",
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        # Legacy fields route through `_apply_terminations`, so the error surfaces under
        # `terminations.<idx>.interface` rather than the legacy `termination_a_id` key.
        self.assertIn("terminations", response.json())

    def test_patch_with_legacy_termination_fields(self):
        """PATCH on an existing cable updates connector-1 terminations via the legacy `termination_a_type/_id` fields."""
        self.add_permissions(
            "dcim.change_cable",
            "dcim.add_cabletocabletermination",
            "dcim.change_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
        )
        cable = Cable.objects.get(label="Cable 1")
        free_iface = (
            Interface.objects.filter(cable_termination__isnull=True)
            .exclude(type__in=NONCONNECTABLE_IFACE_TYPES)
            .first()
        )
        existing_a_row = cable.terminations.get(cable_end="A", connector=1)
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.patch(
            url,
            {"termination_a_type": "dcim.interface", "termination_a_id": str(free_iface.pk)},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        existing_a_row.refresh_from_db()
        self.assertEqual(existing_a_row.interface_id, free_iface.pk)

    def test_create_cable_with_terminations_payload(self):
        """POST a cable with a `terminations` dict creates the cable and all listed connector slots in one request."""
        # `terminations` is applied via nested `CableToCableTerminationSerializer`, which
        # applies `.restrict()` on the per-type FK fields — so the test user needs view
        # permission on the related models in addition to add_cable.
        self.add_permissions(
            "dcim.add_cable",
            "dcim.add_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
            "extras.view_status",
        )
        free_ifaces = list(
            Interface.objects.filter(cable_termination__isnull=True).exclude(type__in=NONCONNECTABLE_IFACE_TYPES)[:2]
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        url = reverse("dcim-api:cable-list")
        payload = {
            "status": cable_status.pk,
            "label": "Cable via terminations",
            "terminations": {
                "a1": {"object_type": "dcim.interface", "id": str(free_ifaces[0].pk)},
                "b1": {"object_type": "dcim.interface", "id": str(free_ifaces[1].pk)},
            },
        }
        response = self.client.post(url, payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        cable = Cable.objects.get(pk=response.json()["id"])
        rows = list(cable.terminations.all().order_by("cable_end"))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r.cable_end for r in rows}, {"A", "B"})
        self.assertEqual({r.interface_id for r in rows}, {free_ifaces[0].pk, free_ifaces[1].pk})

    def test_patch_cable_terminations_add_replace_delete(self):
        """PATCH with `terminations` replaces specified slots, deletes those set to null, and leaves others alone."""
        self.add_permissions(
            "dcim.change_cable",
            "dcim.add_cabletocabletermination",
            "dcim.change_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
        )
        cable = Cable.objects.get(label="Cable 5 (breakout)")
        free_iface = (
            Interface.objects.filter(cable_termination__isnull=True)
            .exclude(type__in=NONCONNECTABLE_IFACE_TYPES)
            .first()
        )
        existing_b1_row = cable.terminations.get(cable_end="B", connector=1)
        existing_a1_row = cable.terminations.get(cable_end="A", connector=1)
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.patch(
            url,
            {
                "terminations": {
                    # Replace B-connector-1 with a different interface.
                    "b1": {"object_type": "dcim.interface", "id": str(free_iface.pk)},
                    # Delete B-connector-2 (already has a termination from setUpTestData).
                    "b2": None,
                },
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        # B-connector-1 row updated, points at the new interface.
        existing_b1_row.refresh_from_db()
        self.assertEqual(existing_b1_row.interface_id, free_iface.pk)
        # B-connector-2 row deleted.
        self.assertFalse(cable.terminations.filter(cable_end="B", connector=2).exists())
        # A-connector-1 (not in the patch) untouched.
        existing_a1_row.refresh_from_db()
        self.assertIsNotNone(existing_a1_row.interface_id)

    def test_patch_cable_terminations_rejects_malformed_payload(self):
        """Each shape-validation branch in `_parse_terminations_payload` returns 400, not 500."""
        self.add_permissions(
            "dcim.change_cable",
            "dcim.add_cabletocabletermination",
            "dcim.change_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
        )
        cable = Cable.objects.get(label="Cable 1")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        bogus_uuid = "00000000-0000-0000-0000-000000000000"
        cases = [
            (
                "top-level-not-a-dict",
                # Old (pre-rewrite) list shape — should be rejected with a clear shape message.
                [{"cable_end": "A", "connector": 1}],
            ),
            (
                "invalid-side-key",
                {"z": {"1": None}},
            ),
            (
                "side-value-not-a-dict",
                {"a": "not a dict"},
            ),
            (
                "non-integer-connector-key",
                {"a": {"first": None}},
            ),
            (
                "slot-value-not-null-or-dict",
                {"a": {"1": "not a dict either"}},
            ),
            (
                "missing-object-type",
                {"a": {"1": {"id": bogus_uuid}}},
            ),
            (
                "missing-id",
                {"a": {"1": {"object_type": "dcim.interface"}}},
            ),
            (
                "malformed-object-type-no-dot",
                {"a": {"1": {"object_type": "interface", "id": bogus_uuid}}},
            ),
            (
                "non-termination-model",
                {"a": {"1": {"object_type": "dcim.device", "id": bogus_uuid}}},
            ),
        ]
        for case_name, terminations_payload in cases:
            with self.subTest(case=case_name):
                response = self.client.patch(
                    url,
                    {"terminations": terminations_payload},
                    format="json",
                    **self.header,
                )
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertIn("terminations", response.json())

    def test_patch_cable_terminations_swap_termination_type(self):
        """Changing an existing connector's termination *type* (e.g. Interface -> RearPort) clears the old per-type FK and sets the new one on the same row."""
        self.add_permissions(
            "dcim.change_cable",
            "dcim.add_cabletocabletermination",
            "dcim.change_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
            "dcim.view_rearport",
        )
        cable = Cable.objects.get(label="Cable 1")
        existing_a_row = cable.terminations.get(cable_end="A", connector=1)
        original_interface_id = existing_a_row.interface_id
        self.assertIsNotNone(original_interface_id)
        # Create a free RearPort on the same device — different termination type, free to use.
        device = Interface.objects.get(pk=original_interface_id).device
        rear_port = RearPort.objects.create(
            device=device,
            name="Type-swap RP",
            type=PortTypeChoices.TYPE_8P8C,
            positions=1,
        )

        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.patch(
            url,
            {
                "terminations": {
                    "a1": {"object_type": "dcim.rearport", "id": str(rear_port.pk)},
                },
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        # The same row was updated, not replaced — verify by primary key.
        existing_a_row.refresh_from_db()
        self.assertIsNone(existing_a_row.interface_id, "Stale interface FK should have been cleared on type swap")
        self.assertEqual(existing_a_row.rear_port_id, rear_port.pk)
        # Cable still has exactly one A-side row at connector 1 (no orphan / duplicate created).
        self.assertEqual(cable.terminations.filter(cable_end="A", connector=1).count(), 1)

    def test_patch_cable_terminations_delegated_validation_returns_400(self):
        """Per-slot errors from `CableToCableTerminationSerializer` (e.g. nonexistent FK target) bubble as 400 with side/connector keying."""
        self.add_permissions(
            "dcim.change_cable",
            "dcim.add_cabletocabletermination",
            "dcim.change_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_interface",
        )
        cable = Cable.objects.get(label="Cable 1")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk})
        response = self.client.patch(
            url,
            {
                "terminations": {
                    "a": {"1": {"object_type": "dcim.interface", "id": "00000000-0000-0000-0000-000000000000"}},
                },
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        body = response.json()
        # Error path is keyed by side then connector — clients can map the error directly back to
        # the slot they sent.
        self.assertIn("terminations", body)
        self.assertIn("a", body["terminations"])
        self.assertIn("1", body["terminations"]["a"])

    def test_create_cable_multi_connector_type_rejects_ineligible_termination(self):
        """A multi-connector cable type with a non-breakout-eligible termination is rejected with a 400.

        The same `CableToCableTermination.clean()` rule enforced for the UI form is exercised here
        via the API's nested termination serializer — no separate API-side logic.
        """
        self.add_permissions(
            "dcim.add_cable",
            "dcim.add_cabletocabletermination",
            "dcim.view_cable",
            "dcim.view_cabletype",
            "dcim.view_consoleport",
            "extras.view_status",
        )
        breakout_type = CableType.objects.get(name="Cable API breakout 1x2")
        console_port = ConsolePort.objects.create(
            device=Device.objects.get(name="Device 2"), name="cp-api-reject", type=ConsolePortTypeChoices.TYPE_RJ45
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        url = reverse("dcim-api:cable-list")
        payload = {
            "status": cable_status.pk,
            "label": "Cable console breakout reject",
            "cable_type": breakout_type.pk,
            "terminations": {
                "a1": {"object_type": "dcim.consoleport", "id": str(console_port.pk)},
            },
        }
        response = self.client.post(url, payload, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("multi-connector cable type", str(response.json()))
        # The cable was not created (the create() transaction rolled back).
        self.assertFalse(Cable.objects.filter(label="Cable console breakout reject").exists())

    def test_typed_m2m_fields_absent_from_response(self):
        """The auto-generated typed M2M fields (`interfaces`, `front_ports`, etc.) must not appear in the GET response."""
        self.add_permissions("dcim.view_cable")
        cable = Cable.objects.get(label="Cable 1")
        url = reverse("dcim-api:cable-detail", kwargs={"pk": cable.pk}) + "?exclude_m2m=False"
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        data = response.json()
        for suppressed in (
            "circuit_terminations",
            "console_ports",
            "console_server_ports",
            "front_ports",
            "interfaces",
            "power_feeds",
            "power_outlets",
            "power_ports",
            "rear_ports",
        ):
            self.assertNotIn(suppressed, data, f"Suppressed M2M field `{suppressed}` leaked into response")


class CableToCableTerminationTest(APIViewTestCases.APIViewTestCase):
    """Tests for the `dcim.CableToCableTermination` REST endpoint."""

    model = CableToCableTermination
    # Join rows have no meaningful bulk-updatable fields: `cable`/`cable_end`/`connector` edits
    # collide with the unique constraint, and the per-type FKs each have an `update_or_create`
    # semantic better expressed via the Cable endpoint.
    bulk_update_data = None
    choices_fields = ["cable_end"]

    def test_update_object(self):
        self.skipTest(  # TODO: not sure I agree with this comment!
            "Join rows aren't meaningfully updatable via REST: changing `cable`/`cable_end`/"
            "`connector` collides with the unique constraint, and the per-type termination FKs "
            "are better managed through the Cable endpoint."
        )

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Cable Join API DT")
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        device = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_status,
            name="Cable Join API Device",
            location=location,
        )
        interface_status = Status.objects.get_for_model(Interface).first()
        interfaces = [
            Interface.objects.create(
                device=device, name=f"eth{i}", type=InterfaceTypeChoices.TYPE_1GE_FIXED, status=interface_status
            )
            for i in range(10)
        ]
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")

        # Three cables fully populated — yields 6 join rows for list/get/delete tests.
        for i in range(3):
            Cable.objects.create(termination_a=interfaces[i], termination_b=interfaces[i + 5], status=cable_status)

        # Three empty cables + three free interfaces — one new join row per cable for `create_data`.
        # (A non-breakout cable only allows one row per side at connector 1, so we use a separate
        # cable per create payload rather than trying to stack rows on one cable.)
        empty_cables = [Cable.objects.create(status=cable_status) for _ in range(3)]
        cls.create_data = [
            {
                "cable": empty_cables[0].pk,
                "cable_end": "A",
                "connector": 1,
                "interface": interfaces[3].pk,
            },
            {
                "cable": empty_cables[1].pk,
                "cable_end": "A",
                "connector": 1,
                "interface": interfaces[4].pk,
            },
            {
                "cable": empty_cables[2].pk,
                "cable_end": "A",
                "connector": 1,
                "interface": interfaces[8].pk,
            },
        ]


def create_connection_test_device(name):
    """Shared helper to create a Device for the connection tests."""
    return Device.objects.create(
        name=name,
        location=Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first(),
        device_type=DeviceType.objects.first(),
        role=Role.objects.get_for_model(Device).first(),
        status=Status.objects.get_for_model(Device).first(),
    )


class ConnectionEndpointTestMixin:
    """Shared assertions for the read-only console/power connection list endpoints."""

    def _get_ids(self, response):
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assert_no_verboten_content(response)
        return {str(entry["id"]) for entry in response.data["results"]}

    def _constrain_to_visible_device(self):
        """Grant `view` on this endpoint's model for the visible device's components only.

        An ObjectPermission also satisfies the model-level view gate, so no separate add_permissions() call
        is needed.
        """
        obj_perm = ObjectPermission(
            name="Visible components",
            constraints={"device__name": self.visible_device.name},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

    def test_list_requires_model_view_permission(self):
        with disable_warnings("django.request"):
            self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_403_FORBIDDEN)
        self.add_permissions(self.view_permission)
        self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_200_OK)

    def test_list_returns_only_connected_components(self):
        self.add_permissions(self.view_permission)
        returned = self._get_ids(self.client.get(f"{self.url}?limit=0", **self.header))
        self.assertIn(str(self.visible_port.pk), returned)
        self.assertIn(str(self.hidden_port.pk), returned)
        self.assertNotIn(str(self.unconnected_port.pk), returned)

    def test_object_permission_constrains_list(self):
        self._constrain_to_visible_device()
        response = self.client.get(f"{self.url}?limit=0", **self.header)
        returned = self._get_ids(response)
        self.assertEqual(returned, {str(self.visible_port.pk)})
        self.assertNotIn(str(self.hidden_port.pk), returned)
        # `count` reflects the restricted queryset, not merely the current page.
        self.assertEqual(response.data["count"], 1)

    def test_object_permission_matching_nothing_returns_empty_list(self):
        obj_perm = ObjectPermission(
            name="No components",
            constraints={"name": "Nonexistent Component"},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        response = self.client.get(f"{self.url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)

    def test_related_objects_rendered_brief(self):
        self._constrain_to_visible_device()
        response = self.client.get(f"{self.url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        row = response.data["results"][0]
        for field_name in ("device", "cable", "cable_peer", "connected_endpoint"):
            with self.subTest(field=field_name):
                self.assertEqual(set(row[field_name].keys()), {"id", "object_type", "url"})


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class ConsoleConnectionTest(ConnectionEndpointTestMixin, APITestCase):
    """Coverage for the read-only `/dcim/console-connections/` REST endpoint."""

    model = ConsolePort
    view_permission = "dcim.view_consoleport"

    @classmethod
    def setUpTestData(cls):
        connected = Status.objects.get_for_model(Cable).get(name="Connected")

        cls.visible_device = create_connection_test_device("Console Conn Visible")
        cls.hidden_device = create_connection_test_device("Console Conn Hidden")
        peer_device = create_connection_test_device("Console Conn Peer")

        cls.visible_port = ConsolePort.objects.create(device=cls.visible_device, name="Visible Console Port")
        cls.hidden_port = ConsolePort.objects.create(device=cls.hidden_device, name="Hidden Console Port")
        # Cabled to a pass-through RearPort, so it gets a CablePath but with no destination endpoint. It is
        # not a completed connection and must never be listed here, even though its device is granted below.
        cls.unconnected_port = ConsolePort.objects.create(device=cls.visible_device, name="Dangling Console Port")

        server_ports = [
            ConsoleServerPort.objects.create(device=peer_device, name=f"Conn Console Server Port {i}") for i in (1, 2)
        ]
        rear_port = RearPort.objects.create(
            device=peer_device, name="Conn Console Rear Port", type=PortTypeChoices.TYPE_8P8C
        )

        # Saving a Cable builds its CablePath rows via post_save signal; no explicit CablePath creation needed.
        Cable.objects.create(termination_a=cls.visible_port, termination_b=server_ports[0], status=connected)
        Cable.objects.create(termination_a=cls.hidden_port, termination_b=server_ports[1], status=connected)
        Cable.objects.create(termination_a=cls.unconnected_port, termination_b=rear_port, status=connected)

        cls.url = reverse("dcim-api:consoleconnections-list")


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class PowerConnectionTest(ConnectionEndpointTestMixin, APITestCase):
    """Coverage for the read-only `/dcim/power-connections/` REST endpoint."""

    model = PowerPort
    view_permission = "dcim.view_powerport"

    @classmethod
    def setUpTestData(cls):
        connected = Status.objects.get_for_model(Cable).get(name="Connected")

        cls.visible_device = create_connection_test_device("Power Conn Visible")
        cls.hidden_device = create_connection_test_device("Power Conn Hidden")
        peer_device = create_connection_test_device("Power Conn Peer")

        cls.visible_port = PowerPort.objects.create(device=cls.visible_device, name="Visible Power Port")
        cls.hidden_port = PowerPort.objects.create(device=cls.hidden_device, name="Hidden Power Port")
        # A PowerPort can only terminate on a PowerOutlet or PowerFeed, so an uncabled port stands in for the
        # "has no completed connection" case. Its device is granted below, so it also proves that the
        # connection filter still applies on top of the object-permission restriction.
        cls.unconnected_port = PowerPort.objects.create(device=cls.visible_device, name="Uncabled Power Port")

        outlets = [PowerOutlet.objects.create(device=peer_device, name=f"Conn Power Outlet {i}") for i in (1, 2)]

        Cable.objects.create(termination_a=cls.visible_port, termination_b=outlets[0], status=connected)
        Cable.objects.create(termination_a=cls.hidden_port, termination_b=outlets[1], status=connected)

        cls.url = reverse("dcim-api:powerconnections-list")


class InterfaceConnectionTest(APITestCase):
    """Coverage for the read-only `/dcim/interface-connections/` REST endpoint.

    Shares `CablePath.interface_connections()` with the UI list view: a breakout cable surfaces as one
    connection per lane with the trunk canonicalized onto the `interface_a` side, and the endpoint is
    gated on Interface (not CablePath) view permission with both endpoints restricted per object perms.
    """

    @classmethod
    def setUpTestData(cls):
        iface_status = Status.objects.get_for_model(Interface).first()
        connected = Status.objects.get_for_model(Cable).get(name="Connected")

        # Point-to-point connection.
        cls.p2p_a = Interface.objects.create(
            device=create_connection_test_device("API Conn A"), name="p2p-a", status=iface_status
        )
        cls.p2p_b = Interface.objects.create(
            device=create_connection_test_device("API Conn B"), name="p2p-b", status=iface_status
        )
        Cable(termination_a=cls.p2p_a, termination_b=cls.p2p_b, status=connected).save()

        # 1x4 breakout: trunk fanning out to four leaf interfaces.
        breakout_type = CableType.objects.create(name="API 1x4 breakout", a_connectors=1, b_connectors=4, total_lanes=4)
        cls.trunk = Interface.objects.create(
            device=create_connection_test_device("API Conn Trunk"),
            name="Trunk",
            type=InterfaceTypeChoices.TYPE_40GE_QSFP_PLUS,
            status=iface_status,
        )
        leaf_device = create_connection_test_device("API Conn Leaf")
        cls.leaves = [
            Interface.objects.create(device=leaf_device, name=f"Leaf {i}", status=iface_status) for i in range(1, 5)
        ]
        cable = Cable(termination_a=cls.trunk, termination_b=cls.leaves[0], cable_type=breakout_type, status=connected)
        cable.save()
        for connector, leaf in enumerate(cls.leaves[1:], start=2):
            cable.add_termination(leaf, "B", connector=connector)

        cls.url = reverse("dcim-api:interfaceconnections-list")

    @staticmethod
    def _ids_a(results):
        return {str(row["interface_a"]["id"]) for row in results}

    def test_list_gated_on_interface_view_permission(self):
        # No permissions -> denied.
        self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_403_FORBIDDEN)
        # The queryset-model-derived `view_cablepath` is not the relevant permission and grants nothing.
        self.add_permissions("dcim.view_cablepath")
        self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_403_FORBIDDEN)
        # `dcim.view_interface` (what the UI view requires) grants access.
        self.add_permissions("dcim.view_interface")
        self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_200_OK)

    def test_breakout_lanes_listed_with_trunk_on_side_a(self):
        self.add_permissions("dcim.view_interface")
        response = self.client.get(f"{self.url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        results = response.data["results"]

        # All four lanes present, trunk always on interface_a, each leaf as interface_b exactly once.
        trunk_rows = [row for row in results if str(row["interface_a"]["id"]) == str(self.trunk.pk)]
        self.assertEqual(len(trunk_rows), 4)
        self.assertEqual(
            {str(row["interface_b"]["id"]) for row in trunk_rows},
            {str(leaf.pk) for leaf in self.leaves},
        )
        # Reverse fan-out rows are dropped: no leaf appears on the interface_a side.
        self.assertFalse(self._ids_a(results) & {str(leaf.pk) for leaf in self.leaves})
        # The four breakout lanes are returned consecutively (shared canonical ordering).
        trunk_indexes = [i for i, row in enumerate(results) if str(row["interface_a"]["id"]) == str(self.trunk.pk)]
        self.assertEqual(trunk_indexes, list(range(trunk_indexes[0], trunk_indexes[0] + 4)))
        # Point-to-point connection surfaces exactly once, with reachability exposed.
        p2p_pks = {str(self.p2p_a.pk), str(self.p2p_b.pk)}
        p2p_rows = [row for row in results if {str(row["interface_a"]["id"]), str(row["interface_b"]["id"])} == p2p_pks]
        self.assertEqual(len(p2p_rows), 1)
        self.assertTrue(p2p_rows[0]["connected_endpoint_reachable"])

    def test_object_permission_restricts_both_endpoints(self):
        # Grant view for the trunk + three of its four leaves only. An ObjectPermission also satisfies
        # the model-level `view_interface` gate, so no separate add_permissions is needed.
        visible = [self.trunk, *self.leaves[:3]]
        obj_perm = ObjectPermission(
            name="Visible interfaces",
            constraints={"pk__in": [iface.pk for iface in visible]},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Interface))

        response = self.client.get(f"{self.url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        results = response.data["results"]

        # Only lanes whose far endpoint is visible survive; the lane to the hidden leaf is filtered out.
        trunk_rows = [row for row in results if str(row["interface_a"]["id"]) == str(self.trunk.pk)]
        self.assertEqual(len(trunk_rows), 3)
        self.assertEqual(
            {str(row["interface_b"]["id"]) for row in trunk_rows},
            {str(leaf.pk) for leaf in self.leaves[:3]},
        )
        self.assertNotIn(str(self.leaves[3].pk), {str(row["interface_b"]["id"]) for row in trunk_rows})
        # The point-to-point connection (neither endpoint granted) is entirely hidden.
        p2p_pks = {str(self.p2p_a.pk), str(self.p2p_b.pk)}
        self.assertFalse(
            any({str(row["interface_a"]["id"]), str(row["interface_b"]["id"])} == p2p_pks for row in results)
        )


class ConnectedDeviceTest(APITestCase):
    def setUp(self):
        super().setUp()

        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        device_type = DeviceType.objects.exclude(manufacturer__isnull=True).first()
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()

        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")

        self.device1 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_status,
            name="TestDevice1",
            location=location,
        )
        self.device2 = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_status,
            name="TestDevice2",
            location=location,
        )
        interface_status = Status.objects.get_for_model(Interface).first()
        interface1 = Interface.objects.create(
            device=self.device1,
            name="eth0",
            status=interface_status,
        )
        self.interface2 = Interface.objects.create(
            device=self.device2,
            name="eth0",
            status=interface_status,
        )

        cable = Cable(termination_a=interface1, termination_b=self.interface2, status=cable_status)
        cable.validated_save()

    def test_get_connected_device(self):
        url = reverse("dcim-api:connected-device-list")
        response = self.client.get(url + "?peer_device=TestDevice2&peer_interface=eth0", **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

        self.add_permissions("dcim.view_interface", "dcim.view_device")
        response = self.client.get(url + "?peer_device=TestDevice2&peer_interface=eth0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["name"], self.device1.name)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_connected_device_masks_device_the_user_cannot_view(self):
        """
        Look up a connected device as a user permitted to view the peer interface but not the connected device.

        The connected device must be downgraded to its brief representation rather than exposing full detail
        (including any requested `config_context`); it is rendered in full only once the user may view it.
        """
        url = reverse("dcim-api:connected-device-list") + "?peer_device=TestDevice2&peer_interface=eth0"
        self.add_permissions("dcim.view_interface", constraints={"id": str(self.interface2.id)})

        with self.subTest("no Device permission"):
            response = self.client.get(url + "&include=config_context", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(set(response.data.keys()), BRIEF_REPRESENTATION_KEYS)
            self.assertEqual(str(response.data["id"]), str(self.device1.pk))
            self.assertEqual(response.data["object_type"], "dcim.device")
            self.assertEqual(response.data["display"], self.device1.display)
            self.assert_no_verboten_content(response)

        with self.subTest("Device permission constrained to a different device"):
            self.add_permissions("dcim.view_device", constraints={"id": str(self.device2.id)})
            response = self.client.get(url + "&include=config_context", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(set(response.data.keys()), BRIEF_REPRESENTATION_KEYS)

        with self.subTest("Device permission constrained to the connected device"):
            # `add_permissions()` names the ObjectPermission after the permission string, which must be unique.
            self.remove_permissions("dcim.view_device", constraints={"id": str(self.device2.id)})
            self.add_permissions("dcim.view_device", constraints={"id": str(self.device1.id)})
            response = self.client.get(url + "&include=config_context", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["name"], self.device1.name)
            self.assertIn("config_context", response.data)


class VirtualChassisTest(APIViewTestCases.APIViewTestCase):
    model = VirtualChassis

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        device_type = DeviceType.objects.exclude(manufacturer__isnull=True).first()
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()

        devices = (
            Device.objects.create(
                name="Device 1",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 2",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 3",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 4",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 5",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 6",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 7",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 8",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 9",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 10",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 11",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
            Device.objects.create(
                name="Device 12",
                device_type=device_type,
                role=device_role,
                status=device_status,
                location=location,
            ),
        )

        # Create 12 interfaces per device
        interface_status = Status.objects.get_for_model(Interface).first()
        interface_role = Role.objects.get_for_model(Interface).first()
        interfaces = []
        for i, device in enumerate(devices):
            for j in range(0, 13):
                interfaces.append(
                    # Interface name starts with parent device's position in VC; e.g. 1/1, 1/2, 1/3...
                    Interface.objects.create(
                        device=device,
                        name=f"{i % 3 + 1}/{j}",
                        type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                        status=interface_status,
                        role=interface_role,
                    )
                )

        # Create three VirtualChassis with three members each
        virtual_chassis = (
            VirtualChassis.objects.create(name="Virtual Chassis 1", master=devices[0], domain="domain-1"),
            VirtualChassis.objects.create(name="Virtual Chassis 2", master=devices[3], domain="domain-2"),
            VirtualChassis.objects.create(name="Virtual Chassis 3", master=devices[6], domain="domain-3"),
        )
        Device.objects.filter(pk=devices[0].pk).update(virtual_chassis=virtual_chassis[0], vc_position=1)
        Device.objects.filter(pk=devices[1].pk).update(virtual_chassis=virtual_chassis[0], vc_position=2)
        Device.objects.filter(pk=devices[2].pk).update(virtual_chassis=virtual_chassis[0], vc_position=3)
        Device.objects.filter(pk=devices[3].pk).update(virtual_chassis=virtual_chassis[1], vc_position=1)
        Device.objects.filter(pk=devices[4].pk).update(virtual_chassis=virtual_chassis[1], vc_position=2)
        Device.objects.filter(pk=devices[5].pk).update(virtual_chassis=virtual_chassis[1], vc_position=3)
        Device.objects.filter(pk=devices[6].pk).update(virtual_chassis=virtual_chassis[2], vc_position=1)
        Device.objects.filter(pk=devices[7].pk).update(virtual_chassis=virtual_chassis[2], vc_position=2)
        Device.objects.filter(pk=devices[8].pk).update(virtual_chassis=virtual_chassis[2], vc_position=3)

        cls.update_data = {
            "name": "Virtual Chassis X",
            "domain": "domain-x",
            "master": devices[1].pk,
        }

        cls.create_data = [
            {
                "name": "Virtual Chassis 4",
                "domain": "domain-4",
            },
            {
                "name": "Virtual Chassis 5",
                "domain": "domain-5",
            },
            {
                "name": "Virtual Chassis 6",
                "domain": "domain-6",
            },
        ]

        cls.bulk_update_data = {
            "domain": "newdomain",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_null_master(self):
        """Test setting the virtual chassis master to null."""
        url = reverse("dcim-api:virtualchassis-list")
        response = self.client.get(url + "?name=Virtual Chassis 1", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        virtual_chassis_1 = response.json()["results"][0]

        # Make sure the master is set
        self.assertNotEqual(virtual_chassis_1["master"], None)

        # Set the master of Virtual Chassis 1 to null
        url = reverse("dcim-api:virtualchassis-detail", kwargs={"pk": virtual_chassis_1["id"]})
        payload = {"name": "Virtual Chassis 1", "master": None}
        self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")
        response = self.client.patch(url, data=json.dumps(payload), content_type="application/json", **self.header)

        # Make sure the master is now null
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.json()["master"], None)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_remove_chassis_from_master_device(self):
        """Test removing the virtual chassis from the master device."""
        url = reverse("dcim-api:virtualchassis-list")
        response = self.client.get(url + "?name=Virtual Chassis 1", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.json()["count"], 1)
        virtual_chassis_1 = response.json()["results"][0]

        # Make sure the master is set
        self.assertIsNotNone(virtual_chassis_1["master"])

        # The `master` key will be a URL now, but it contains the PK
        master_device = Device.objects.get(pk=virtual_chassis_1["master"]["url"].split("/")[-2])

        # Set the virtual_chassis of the master device to null
        url = reverse("dcim-api:device-detail", kwargs={"pk": master_device.id})
        payload = {
            "device_type": str(master_device.device_type.id),
            "role": str(master_device.role.id),
            "location": str(master_device.location.id),
            "status": "active",
            "virtual_chassis": None,
        }
        self.add_permissions("dcim.change_device")
        response = self.client.patch(url, data=json.dumps(payload), content_type="application/json", **self.header)

        # Make sure deletion attempt failed
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)


class PowerPanelTest(APIViewTestCases.APIViewTestCase):
    model = PowerPanel
    choices_fields = ["panel_type", "power_path"]

    @classmethod
    def setUpTestData(cls):
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]
        rack_groups = (
            RackGroup.objects.create(name="Rack Group 1", location=locations[0]),
            RackGroup.objects.create(name="Rack Group 2", location=locations[0]),
            RackGroup.objects.create(name="Rack Group 3", location=locations[0]),
            RackGroup.objects.create(name="Rack Group 4", location=locations[1]),
        )

        PowerPanel.objects.create(location=locations[0], rack_group=rack_groups[0], name="Power Panel 1")
        PowerPanel.objects.create(location=locations[0], rack_group=rack_groups[1], name="Power Panel 2")
        PowerPanel.objects.create(location=locations[0], rack_group=rack_groups[2], name="Power Panel 3")

        cls.create_data = [
            {
                "name": "Power Panel 4",
                "location": locations[0].pk,
                "rack_group": rack_groups[0].pk,
            },
            {
                "name": "Power Panel 5",
                "location": locations[0].pk,
                "rack_group": rack_groups[1].pk,
            },
            {
                "name": "Power Panel 6",
                "location": locations[0].pk,
                "rack_group": rack_groups[2].pk,
            },
        ]

        cls.bulk_update_data = {"location": locations[1].pk, "rack_group": rack_groups[3].pk}


class PowerFeedTest(APIViewTestCases.APIViewTestCase):
    model = PowerFeed
    choices_fields = ["phase", "supply", "type", "breaker_pole_count", "power_path"]

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        rackgroup = RackGroup.objects.create(location=location, name="Rack Group 1")
        rackrole = Role.objects.get_for_model(Rack).first()
        rackstatus = Status.objects.get_for_model(Rack).first()

        racks = (
            Rack.objects.create(
                location=location, rack_group=rackgroup, role=rackrole, name="Rack 1", status=rackstatus
            ),
            Rack.objects.create(
                location=location, rack_group=rackgroup, role=rackrole, name="Rack 2", status=rackstatus
            ),
            Rack.objects.create(
                location=location, rack_group=rackgroup, role=rackrole, name="Rack 3", status=rackstatus
            ),
            Rack.objects.create(
                location=location, rack_group=rackgroup, role=rackrole, name="Rack 4", status=rackstatus
            ),
        )

        power_panels = (
            PowerPanel.objects.create(
                location=location,
                rack_group=rackgroup,
                name="Power Panel 1",
                panel_type=PowerPanelTypeChoices.TYPE_UTILITY,
                breaker_position_count=42,
            ),
            PowerPanel.objects.create(
                location=location,
                rack_group=rackgroup,
                name="Power Panel 2",
                panel_type=PowerPanelTypeChoices.TYPE_RPP,
                breaker_position_count=24,
            ),
        )

        PRIMARY = PowerFeedTypeChoices.TYPE_PRIMARY
        REDUNDANT = PowerFeedTypeChoices.TYPE_REDUNDANT
        pf_status = Status.objects.get_for_model(PowerFeed).first()
        PowerFeed.objects.create(
            power_panel=power_panels[0],
            rack=racks[0],
            name="Power Feed 1A",
            status=pf_status,
            type=PRIMARY,
        )
        PowerFeed.objects.create(
            power_panel=power_panels[1],
            rack=racks[0],
            name="Power Feed 1B",
            status=pf_status,
            type=REDUNDANT,
        )
        PowerFeed.objects.create(
            power_panel=power_panels[0],
            rack=racks[1],
            name="Power Feed 2A",
            status=pf_status,
            type=PRIMARY,
        )
        PowerFeed.objects.create(
            power_panel=power_panels[1],
            rack=racks[1],
            name="Power Feed 2B",
            status=pf_status,
            type=REDUNDANT,
        )
        PowerFeed.objects.create(
            power_panel=power_panels[0],
            rack=racks[2],
            name="Power Feed 3A",
            status=pf_status,
            type=PRIMARY,
        )
        PowerFeed.objects.create(
            power_panel=power_panels[1],
            rack=racks[2],
            name="Power Feed 3B",
            status=pf_status,
            type=REDUNDANT,
        )

        statuses = Status.objects.get_for_model(PowerFeed)

        cls.create_data = [
            {
                "name": "Power Feed 4A",
                "power_panel": power_panels[0].pk,
                "destination_panel": power_panels[1].pk,
                "breaker_position": 5,
                "breaker_pole_count": PowerFeedBreakerPoleChoices.POLE_1,
                "rack": racks[3].pk,
                "status": statuses[0].pk,
                "type": PRIMARY,
            },
            {
                "name": "Power Feed 4B",
                "power_panel": power_panels[1].pk,
                "breaker_position": 10,
                "breaker_pole_count": PowerFeedBreakerPoleChoices.POLE_2,
                "rack": racks[3].pk,
                "status": statuses[0].pk,
                "type": REDUNDANT,
            },
        ]
        cls.bulk_update_data = {
            "status": statuses[1].pk,
        }


class DeviceRedundancyGroupTest(APIViewTestCases.APIViewTestCase):
    model = DeviceRedundancyGroup
    choices_fields = ["failover_strategy"]

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(DeviceRedundancyGroup)
        cls.create_data = [
            {
                "name": "Device Redundancy Group 4",
                "failover_strategy": "active-active",
                "status": statuses[0].pk,
            },
            {
                "name": "Device Redundancy Group 5",
                "failover_strategy": "active-passive",
                "status": statuses[0].pk,
            },
            {
                "name": "Device Redundancy Group 6",
                "failover_strategy": "active-active",
                "status": statuses[0].pk,
            },
        ]
        cls.bulk_update_data = {
            "failover_strategy": "active-passive",
            "status": statuses[1].pk,
        }


class InterfaceRedundancyGroupTestCase(APIViewTestCases.APIViewTestCase):
    model = InterfaceRedundancyGroup
    choices_fields = ["protocol"]

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(InterfaceRedundancyGroup)
        ips = IPAddress.objects.all()
        secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
            SecretsGroup.objects.create(name="Secrets Group 3"),
        )
        # Populating the data secrets_group and virtual_ip here.
        cls.create_data = [
            {
                "name": "Interface Redundancy Group 4",
                "protocol": "hsrp",
                "status": statuses[0].pk,
                "protocol_group_id": "1",
                "secrets_group": secrets_groups[0].pk,
                "virtual_ip": ips[0].pk,
            },
            {
                "name": "Interface Redundancy Group 5",
                "protocol": "vrrp",
                "status": statuses[1].pk,
                "protocol_group_id": "2",
                "secrets_group": secrets_groups[1].pk,
                "virtual_ip": None,
            },
            {
                "name": "Interface Redundancy Group 6",
                "protocol": "glbp",
                "status": statuses[3].pk,
                "protocol_group_id": "3",
                "secrets_group": None,
                "virtual_ip": ips[1].pk,
            },
            # Ensure protocol remains optional
            {
                "name": "Interface Redundancy Group 7",
                "status": statuses[0].pk,
                "protocol_group_id": "10",
                "secrets_group": None,
                "virtual_ip": None,
            },
            {
                "name": "Interface Redundancy Group 8",
                "protocol": "",
                "status": statuses[1].pk,
                "protocol_group_id": "11",
                "secrets_group": None,
                "virtual_ip": None,
            },
        ]
        cls.bulk_update_data = {
            "protocol": "carp",
            "status": statuses[2].pk,
            "virtual_ip": ips[0].pk,
        }

        interface_redundancy_groups = (
            InterfaceRedundancyGroup(
                name="Test Interface Redundancy Group 1",
                protocol="hsrp",
                status=statuses[0],
                virtual_ip=None,
                protocol_group_id="4",
                secrets_group=secrets_groups[0],
            ),
            InterfaceRedundancyGroup(
                name="Test Interface Redundancy Group 2",
                protocol="carp",
                status=statuses[1],
                virtual_ip=ips[1],
                protocol_group_id="5",
                secrets_group=secrets_groups[1],
            ),
            InterfaceRedundancyGroup(
                name="Test Interface Redundancy Group 3",
                protocol="vrrp",
                status=statuses[2],
                virtual_ip=ips[2],
                protocol_group_id="6",
                secrets_group=None,
            ),
        )

        for group in interface_redundancy_groups:
            group.validated_save()

        cls.device_status = Status.objects.get_for_model(Device).first()
        cls.device_type = DeviceType.objects.first()
        cls.device_role = Role.objects.get_for_model(Device).first()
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
        )
        for i, interface in enumerate(cls.interfaces):
            interface_redundancy_groups[0].add_interface(interface, i * 100)


class SoftwareImageFileTestCase(Mixins.SoftwareImageFileRelatedModelMixin, APIViewTestCases.APIViewTestCase):
    model = SoftwareImageFile
    choices_fields = ["hashing_algorithm"]

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(SoftwareImageFile)
        software_versions = SoftwareVersion.objects.all()
        external_integrations = ExternalIntegration.objects.all()

        cls.create_data = [
            {
                "software_version": software_versions[0].pk,
                "status": statuses[0].pk,
                "image_file_name": "software_image_file_test_case_1.bin",
                "external_integration": external_integrations[0].pk,
            },
            {
                "software_version": software_versions[1].pk,
                "status": statuses[1].pk,
                "image_file_name": "software_image_file_test_case_2.bin",
                "external_integration": external_integrations[1].pk,
            },
            {
                "software_version": software_versions[2].pk,
                "status": statuses[2].pk,
                "image_file_name": "software_image_file_test_case_3.bin",
                "external_integration": None,
            },
        ]
        cls.bulk_update_data = {
            "software_version": software_versions[0].pk,
            "status": statuses[0].pk,
            "image_file_checksum": "abcdef1234567890",
            "hashing_algorithm": SoftwareImageFileHashingAlgorithmChoices.SHA512,
            "image_file_size": 1234567890,
            "download_url": "https://example.com/software_image_file_test_case.bin",
            "external_integration": external_integrations[0].pk,
        }


class SoftwareVersionTestCase(Mixins.SoftwareImageFileRelatedModelMixin, APIViewTestCases.APIViewTestCase):
    model = SoftwareVersion

    @classmethod
    def setUpTestData(cls):
        DeviceTypeToSoftwareImageFile.objects.all().delete()  # Protected FK to SoftwareImageFile prevents deletion
        statuses = Status.objects.get_for_model(SoftwareVersion)
        platforms = Platform.objects.all()

        cls.create_data = [
            {
                "platform": platforms[0].pk,
                "status": statuses[0].pk,
                "version": "version 1.1.0",
            },
            {
                "platform": platforms[1].pk,
                "status": statuses[1].pk,
                "version": "version 1.2.0",
            },
            {
                "platform": platforms[2].pk,
                "status": statuses[2].pk,
                "version": "version 1.3.0",
            },
        ]
        cls.bulk_update_data = {
            "platform": platforms[0].pk,
            "status": statuses[0].pk,
            "alias": "Version x.y.z",
            "release_date": datetime.date(2001, 12, 31),
            "end_of_support_date": datetime.date(2005, 12, 31),
            "documentation_url": "https://example.com/software_version_test_case/docs2",
            "long_term_support": False,
            "pre_release": True,
        }


class DeviceTypeToSoftwareImageFileTestCase(
    Mixins.SoftwareImageFileRelatedModelMixin, APIViewTestCases.APIViewTestCase
):
    model = DeviceTypeToSoftwareImageFile

    @classmethod
    def setUpTestData(cls):
        DeviceTypeToSoftwareImageFile.objects.all().delete()
        device_types = DeviceType.objects.all()[:4]
        software_image_files = SoftwareImageFile.objects.all()[:3]

        # deletable objects
        DeviceTypeToSoftwareImageFile.objects.create(
            device_type=device_types[0],
            software_image_file=software_image_files[0],
        )
        DeviceTypeToSoftwareImageFile.objects.create(
            device_type=device_types[0],
            software_image_file=software_image_files[1],
        )
        DeviceTypeToSoftwareImageFile.objects.create(
            device_type=device_types[0],
            software_image_file=software_image_files[2],
        )

        cls.create_data = [
            {
                "software_image_file": software_image_files[0].pk,
                "device_type": device_types[1].pk,
            },
            {
                "software_image_file": software_image_files[1].pk,
                "device_type": device_types[2].pk,
            },
            {
                "software_image_file": software_image_files[2].pk,
                "device_type": device_types[3].pk,
            },
        ]


class ControllerTestCase(APIViewTestCases.APIViewTestCase):
    model = Controller
    choices_fields = ("capabilities",)

    def get_deletable_object(self):
        # This method is used in `test_recreate_object_csv`,
        # and the CSV export-import round-trip doesn't correctly distinguish between empty-list and null values presently,
        # so a `null` exported then re-imported will become a `[]` and cause the test to fail. Work around that for now:
        instance = get_deletable_objects(self.model, self._get_queryset().filter(capabilities__isnull=False)).first()
        if instance is None:
            self.fail("Couldn't find a single deletable object!")
        return instance

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(Controller)
        roles = Role.objects.get_for_model(Controller)
        platforms = Platform.objects.all()
        locations = Location.objects.get_for_model(Controller).all()

        cls.create_data = [
            {
                "name": "Controller 1",
                "platform": platforms[0].pk,
                "status": statuses[0].pk,
                "role": roles[0].pk,
                "location": locations[0].pk,
                "capabilities": [],
            },
            {
                "name": "Controller 2",
                "platform": platforms[1].pk,
                "status": statuses[1].pk,
                "role": roles[1].pk,
                "location": locations[1].pk,
            },
            {
                "name": "Controller 3",
                "platform": platforms[2].pk,
                "status": statuses[2].pk,
                "role": roles[2].pk,
                "location": locations[2].pk,
                "capabilities": ["wireless"],
            },
            {
                "name": "Controller 4",
                "platform": platforms[3].pk,
                "status": statuses[3].pk,
                "role": roles[3].pk,
                "location": locations[3].pk,
                "capabilities": None,
            },
        ]
        cls.bulk_update_data = {
            "platform": platforms[0].pk,
            "status": statuses[0].pk,
            "role": roles[0].pk,
        }


class ControllerManagedDeviceGroupTestCase(APIViewTestCases.APIViewTestCase):
    model = ControllerManagedDeviceGroup
    choices_fields = ("capabilities",)

    def get_deletable_object(self):
        # This method is used in `test_recreate_object_csv`,
        # and the CSV export-import round-trip doesn't correctly distinguish between empty-list and null values presently,
        # so a `null` exported then re-imported will become a `[]` and cause the test to fail. Work around that for now:
        instance = get_deletable_objects(self.model, self._get_queryset().filter(capabilities__isnull=False)).first()
        if instance is None:
            self.fail("Couldn't find a single deletable object!")
        return instance

    @classmethod
    def setUpTestData(cls):
        controllers = Controller.objects.all()

        cls.create_data = [
            {
                "name": "ControllerManagedDeviceGroup 1",
                "controller": controllers[0].pk,
                "weight": 100,
                "capabilities": [],
            },
            {
                "name": "ControllerManagedDeviceGroup 2",
                "controller": controllers[1].pk,
                "weight": 150,
            },
            {
                "name": "ControllerManagedDeviceGroup 3",
                "controller": controllers[2].pk,
                "weight": 200,
                "capabilities": ["wireless"],
            },
            {
                "name": "ControllerManagedDeviceGroup 4",
                "controller": controllers[3].pk,
                "weight": 200,
                "capabilities": None,
            },
        ]
        # changing controller is error-prone since a child group must have the same controller as its parent
        cls.update_data = {
            "weight": 300,
        }
        cls.bulk_update_data = {
            "weight": 300,
        }


class VirtualDeviceContextTestCase(APIViewTestCases.APIViewTestCase):
    model = VirtualDeviceContext

    @classmethod
    def setUpTestData(cls):
        devices = Device.objects.all()
        vdc_status = Status.objects.get_for_model(VirtualDeviceContext)[0]
        vdc_role = Role.objects.first()
        vdc_role.content_types.add(ContentType.objects.get_for_model(VirtualDeviceContext))
        tenants = Tenant.objects.all()
        controller_managed_device_group = ControllerManagedDeviceGroup.objects.first()

        cls.create_data = [
            {
                "name": "Virtual Device Context 1",
                "device": devices[0].pk,
                "identifier": 100,
                "status": vdc_status.pk,
                "role": vdc_role.pk,
            },
            {
                "name": "Virtual Device Context 2",
                "device": devices[1].pk,
                "identifier": 200,
                "status": vdc_status.pk,
                "tenant": tenants[1].pk,
            },
            {
                "name": "Virtual Device Context 3",
                "identifier": 300,
                "device": devices[2].pk,
                "status": vdc_status.pk,
                "tenant": tenants[2].pk,
                "role": vdc_role.pk,
                "controller_managed_device_group": controller_managed_device_group.pk,
            },
        ]
        cls.update_data = {
            "tenant": tenants[3].pk,
            "role": vdc_role.pk,
        }
        cls.bulk_update_data = {
            "tenant": tenants[4].pk,
        }

    def test_patching_primary_ip_success(self):
        """
        Validate we can set primary_ip on a Virtual Device Context using a PATCH.
        """
        # Add object-level permission
        self.add_permissions("dcim.change_virtualdevicecontext", "ipam.view_ipaddress")
        vdc = VirtualDeviceContext.objects.first()
        device = vdc.device
        intf_status = Status.objects.get_for_model(Interface).first()
        intf_role = Role.objects.get_for_model(Interface).first()
        interface = Interface.objects.create(
            name="Int1",
            device=device,
            status=intf_status,
            role=intf_role,
            type=InterfaceTypeChoices.TYPE_100GE_CFP,
        )
        ip_v4 = IPAddress.objects.filter(ip_version=4).first()
        ip_v6 = IPAddress.objects.filter(ip_version=6).first()
        interface.virtual_device_contexts.add(vdc)
        interface.add_ip_addresses([ip_v4, ip_v6])

        with self.subTest("Patch Primary ip4"):
            patch_data = {"primary_ip4": ip_v4.pk}

            response = self.client.patch(self._get_detail_url(vdc), patch_data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            vdc.refresh_from_db()
            self.assertEqual(vdc.primary_ip4, ip_v4)

        with self.subTest("Patch Primary ip6"):
            patch_data = {"primary_ip6": ip_v6.pk}

            response = self.client.patch(self._get_detail_url(vdc), patch_data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            vdc.refresh_from_db()
            self.assertEqual(vdc.primary_ip6, ip_v6)

    def test_changing_device_on_vdc_raise_validation_error(self):
        """
        Validate that changing device on the virutal device context is not allowed.
        """
        self.add_permissions("dcim.change_virtualdevicecontext", "dcim.view_device")
        vdc = VirtualDeviceContext.objects.first()
        old_device = vdc.device
        new_device = Device.objects.exclude(pk=old_device.pk).first()
        patch_data = {"device": new_device.pk}
        response = self.client.patch(self._get_detail_url(vdc), patch_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            "Changing the device of a VirtualDeviceContext is not allowed.", response.data["non_field_errors"][0]
        )


class InterfaceVDCAssignmentTestCase(APIViewTestCases.APIViewTestCase):
    model = InterfaceVDCAssignment

    @classmethod
    def setUpTestData(cls):
        device = Device.objects.first()
        vdc_status = Status.objects.get_for_model(VirtualDeviceContext)[0]
        interface_status = Status.objects.get_for_model(Interface)[0]
        interfaces = [
            Interface.objects.create(
                device=device,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                name=f"Interface 00{idx}",
                status=interface_status,
            )
            for idx in range(3)
        ]
        vdcs = [
            VirtualDeviceContext.objects.create(
                device=device,
                status=vdc_status,
                identifier=200 + idx,
                name=f"Test VDC {idx}",
            )
            for idx in range(3)
        ]
        # Create some deletable objects
        InterfaceVDCAssignment.objects.create(
            virtual_device_context=vdcs[0],
            interface=interfaces[1],
        )
        InterfaceVDCAssignment.objects.create(
            virtual_device_context=vdcs[0],
            interface=interfaces[2],
        )
        InterfaceVDCAssignment.objects.create(
            virtual_device_context=vdcs[1],
            interface=interfaces[2],
        )

        cls.create_data = [
            {
                "virtual_device_context": vdcs[0].pk,
                "interface": interfaces[0].pk,
            },
            {
                "virtual_device_context": vdcs[1].pk,
                "interface": interfaces[1].pk,
            },
            {
                "virtual_device_context": vdcs[2].pk,
                "interface": interfaces[2].pk,
            },
        ]

    def test_docs(self):
        """Skip: InterfaceVDCAssignment has no docs yet"""
        # TODO(timizuo): Add docs for Interface VDC Assignment


class ModuleFamilyTest(APIViewTestCases.APIViewTestCase):
    """Test the ModuleFamily API."""

    model = ModuleFamily
    brief_fields = ["display", "id", "name", "url"]
    create_data = [
        {
            "name": "Module Family 4",
            "description": "Fourth family",
        },
        {
            "name": "Module Family 5",
            "description": "Fifth family",
        },
        {
            "name": "Module Family 6",
            "description": "Sixth family",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }

    @classmethod
    def setUpTestData(cls):
        """Create test data for API tests."""
        ModuleFamily.objects.create(name="Module Family 1", description="First family")
        ModuleFamily.objects.create(name="Module Family 2", description="Second family")
        ModuleFamily.objects.create(name="Module Family 3", description="Third family")


class DeviceClusterAssignmentTestCase(APIViewTestCases.APIViewTestCase):
    model = DeviceClusterAssignment

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(
            manufacturer=manufacturer,
            model="Test Device Type 1",
        )
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        devices = (
            Device.objects.create(
                device_type=device_type,
                role=device_role,
                name="Test Device API 1",
                location=location,
                status=device_status,
            ),
            Device.objects.create(
                device_type=device_type,
                role=device_role,
                name="Test Device API 2",
                location=location,
                status=device_status,
            ),
            Device.objects.create(
                device_type=device_type,
                role=device_role,
                name="Test Device API 3",
                location=location,
                status=device_status,
            ),
        )
        cluster_type = ClusterType.objects.create(name="Test Cluster Type API")
        clusters = (
            Cluster.objects.create(name="Test Cluster API 1", cluster_type=cluster_type),
            Cluster.objects.create(name="Test Cluster API 2", cluster_type=cluster_type),
            Cluster.objects.create(name="Test Cluster API 3", cluster_type=cluster_type),
        )
        DeviceClusterAssignment.objects.create(
            device=devices[0],
            cluster=clusters[0],
        )
        DeviceClusterAssignment.objects.create(
            device=devices[0],
            cluster=clusters[1],
        )
        DeviceClusterAssignment.objects.create(
            device=devices[1],
            cluster=clusters[0],
        )
        cls.create_data = [
            {
                "device": devices[1].pk,
                "cluster": clusters[1].pk,
            },
            {
                "device": devices[1].pk,
                "cluster": clusters[2].pk,
            },
            {
                "device": devices[2].pk,
                "cluster": clusters[0].pk,
            },
        ]
