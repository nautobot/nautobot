import datetime
from decimal import Decimal
import json
import signal
import unittest
import urllib.parse
import zoneinfo

from constance.test import override_config
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Q
from django.test import override_settings, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_spaces_between_tags
from netaddr import EUI
import yaml

from nautobot.circuits.choices import CircuitTerminationSideChoices
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from nautobot.core.templatetags.buttons import job_export_url
from nautobot.core.testing import (
    extract_page_body,
    ModelViewTestCase,
    post_data,
    ViewTestCases,
)
from nautobot.core.testing.utils import (
    generate_random_device_asset_tag_of_specified_size,
)
from nautobot.data_validation.models import DataCompliance
from nautobot.dcim.choices import (
    CableLengthUnitChoices,
    CableTypeChoices,
    ConsolePortTypeChoices,
    DeviceFaceChoices,
    DeviceRedundancyGroupFailoverStrategyChoices,
    InterfaceDuplexChoices,
    InterfaceModeChoices,
    InterfaceRedundancyGroupProtocolChoices,
    InterfaceTypeChoices,
    LocationDataToContactActionChoices,
    PortTypeChoices,
    PowerFeedPhaseChoices,
    PowerFeedSupplyChoices,
    PowerFeedTypeChoices,
    PowerOutletFeedLegChoices,
    PowerOutletTypeChoices,
    PowerPortTypeChoices,
    RackDimensionUnitChoices,
    RackTypeChoices,
    RackWidthChoices,
    SoftwareImageFileHashingAlgorithmChoices,
    SubdeviceRoleChoices,
    WeightUnitChoices,
)
from nautobot.dcim.constants import DEVICE_RECURSION_DEPTH_LIMIT, NONCONNECTABLE_IFACE_TYPES
from nautobot.dcim.filters import (
    ConsoleConnectionFilterSet,
    ControllerFilterSet,
    ControllerManagedDeviceGroupFilterSet,
    InterfaceConnectionFilterSet,
    PowerConnectionFilterSet,
    SoftwareImageFileFilterSet,
    SoftwareVersionFilterSet,
    VirtualDeviceContextFilterSet,
)
from nautobot.dcim.models import (
    Cable,
    CablePath,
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
from nautobot.dcim.tables import DeviceModuleBayTable
from nautobot.dcim.utils import cable_status_color_css
from nautobot.dcim.views import (
    CableCreateView,
    ConsoleConnectionsListView,
    ConsolePortUIViewSet,
    DeviceBayUIViewSet,
    DeviceUIViewSet,
    FrontPortUIViewSet,
    InterfaceConnectionsListView,
    ModuleTypeComponentAddButton,
    PowerConnectionsListView,
)
from nautobot.extras.choices import CustomFieldTypeChoices, RelationshipTypeChoices
from nautobot.extras.models import (
    ConfigContextSchema,
    Contact,
    ContactAssociation,
    CustomField,
    CustomFieldChoice,
    ExternalIntegration,
    Job,
    JobResult,
    Relationship,
    RelationshipAssociation,
    Role,
    SecretsGroup,
    Status,
    Tag,
    Team,
)
from nautobot.ipam.choices import IPAddressTypeChoices
from nautobot.ipam.models import IPAddress, Namespace, Prefix, VLAN, VLANGroup, VRF
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine

# Use the proper swappable User model
User = get_user_model()


def create_test_device(name):
    """
    Convenience method for creating a Device (e.g. for component testing).
    """
    device_ct = ContentType.objects.get_for_model(Device)
    location_type, created = LocationType.objects.get_or_create(name="Campus")
    if created:
        location_type.content_types.add(device_ct)
    location_status = Status.objects.get_for_model(Location).first()
    location, _ = Location.objects.get_or_create(
        name="Test Location 1", location_type=location_type, status=location_status
    )
    manufacturer, _ = Manufacturer.objects.get_or_create(name="Manufacturer 1")
    devicetype, _ = DeviceType.objects.get_or_create(model="Device Type 1", manufacturer=manufacturer)
    devicerole, _ = Role.objects.get_or_create(name="Device Role")
    devicerole.content_types.add(device_ct)
    devicestatus = Status.objects.get_for_model(Device).first()
    device = Device.objects.create(
        name=name,
        location=location,
        device_type=devicetype,
        role=devicerole,
        status=devicestatus,
    )

    return device


def create_test_module_type_component_templates(module_type):
    """
    Convenience method for creating one of each component template on a ModuleType, so that its views
    (and those of any Module of this type created afterward) render component tables with rows.
    """
    ConsolePortTemplate.objects.create(module_type=module_type, name="Console Port Template 1")
    ConsoleServerPortTemplate.objects.create(module_type=module_type, name="Console Server Port Template 1")
    power_port_template = PowerPortTemplate.objects.create(module_type=module_type, name="Power Port Template 1")
    PowerOutletTemplate.objects.create(
        module_type=module_type, name="Power Outlet Template 1", power_port_template=power_port_template
    )
    InterfaceTemplate.objects.create(
        module_type=module_type, name="Interface Template 1", type=InterfaceTypeChoices.TYPE_1GE_FIXED
    )
    rear_port_template = RearPortTemplate.objects.create(
        module_type=module_type, name="Rear Port Template 1", type=PortTypeChoices.TYPE_8P8C, positions=1
    )
    FrontPortTemplate.objects.create(
        module_type=module_type,
        name="Front Port Template 1",
        type=PortTypeChoices.TYPE_8P8C,
        rear_port_template=rear_port_template,
        rear_port_position=1,
    )
    ModuleBayTemplate.objects.create(module_type=module_type, name="Module Bay Template 1", position="1")


class LocationTypeTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = LocationType
    sort_on_field = "nestable"

    @classmethod
    def setUpTestData(cls):
        # note that we need two root objects because the DeleteObjectViewTestCase expects to be able to delete either
        # of the first two objects in the queryset independently; if lt2 were a child of lt1, then deleting lt1 would
        # cascade-delete lt2, resulting in a test failure.
        lt1 = LocationType.objects.get(name="Root")
        lt2 = LocationType.objects.get(name="Campus")
        lt3 = LocationType.objects.get(name="Building")
        lt4 = LocationType.objects.get(name="Floor")
        for lt in [lt1, lt2, lt3, lt4]:
            lt.content_types.add(ContentType.objects.get_for_model(RackGroup))
        # Deletable Location Types
        LocationType.objects.create(name="Delete Me 1")
        LocationType.objects.create(name="Delete Me 2")
        LocationType.objects.create(name="Delete Me 3")

        # Similarly, EditObjectViewTestCase expects to be able to change lt1 with the below form_data,
        # so we need to make sure we're not trying to introduce a reference loop to the LocationType tree...
        cls.form_data = {
            "name": "Intermediate 2",
            "parent": lt1.pk,
            "description": "Another intermediate type",
            "content_types": [
                ContentType.objects.get_for_model(Rack).pk,
                ContentType.objects.get_for_model(Device).pk,
            ],
            "nestable": True,
        }

        cls.bulk_edit_data = {
            "description": "A generic description",
            "add_content_types": [
                ContentType.objects.get_for_model(CircuitTermination).pk,
            ],
        }

    def _get_queryset(self):
        return super()._get_queryset().order_by("-last_updated")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_object_add_another(self):
        """With `_addanother`, creating an object redirects back to the create form, keeping its query string and
        pre-populating the new object's `clone_fields`."""
        self.add_permissions("dcim.add_locationtype")
        url = reverse("dcim:locationtype_add")
        response = self.client.post(
            f"{url}?return_url=/foo/",
            data=post_data({"name": "Add Another Location Type", "nestable": True, "_addanother": ""}),
        )
        self.assertHttpStatus(response, 302)
        path, query = response.url.split("?")
        self.assertEqual(path, url)
        self.assertEqual(urllib.parse.parse_qs(query), {"return_url": ["/foo/"], "nestable": ["True"]})


class LocationTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Location
    # One query for the max_tree_depth to calculate the natural slug, one for the RackGroup filtering.
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 2}

    @classmethod
    def setUpTestData(cls):
        cls.contact_statuses = Status.objects.get_for_model(ContactAssociation)
        cls.contact_roles = Role.objects.get_for_model(ContactAssociation)
        lt1 = LocationType.objects.get(name="Campus")
        lt2 = LocationType.objects.get(name="Building")
        lt3 = LocationType.objects.get(name="Floor")

        status = Status.objects.get_for_model(Location).first()
        tenant = Tenant.objects.first()

        loc1 = Location.objects.create(name="Root 1", location_type=lt1, status=status)
        loc2 = Location.objects.create(name="Root 2", location_type=lt1, status=status, tenant=tenant)
        loc3 = Location.objects.create(name="Intermediate 1", location_type=lt2, parent=loc2, status=status)
        loc4 = Location.objects.create(
            name="Leaf 1",
            location_type=lt3,
            parent=loc3,
            status=status,
            description="Hi!",
        )
        loc5 = Location.objects.create(
            name="Leaf 2",
            location_type=lt3,
            parent=loc3,
            status=status,
            description="Hi!",
        )
        for loc in [loc1, loc2, loc3, loc4, loc5]:
            loc.validated_save()

        cls.form_data = {
            "location_type": lt1.pk,
            "parent": None,
            "name": "Root 3",
            "status": status.pk,
            "tenant": tenant.pk,
            "facility": "Facility X",
            "asn": 65001,
            "time_zone": zoneinfo.ZoneInfo("UTC"),
            "physical_address": "742 Evergreen Terrace, Springfield, USA",
            "shipping_address": "742 Evergreen Terrace, Springfield, USA",
            "latitude": Decimal("35.780000"),
            "longitude": Decimal("-78.642000"),
            "contact_name": "Hank Hill",
            "contact_phone": "123-555-9999",
            "contact_email": "hank@stricklandpropane.com",
            "comments": "Test Location",
            "tags": [t.pk for t in Tag.objects.get_for_model(Location)],
            "description": "A new root location",
        }

        cls.bulk_edit_data = {
            "description": "A generic description",
            # Because we have a mix of root and non-root LocationTypes,
            # we can't bulk-edit the parent in this generic test
            "tenant": tenant.pk,
            "status": Status.objects.get_for_model(Location).last().pk,
            "asn": 65009,
            "time_zone": zoneinfo.ZoneInfo("US/Eastern"),
        }

    def _get_queryset(self):
        return super()._get_queryset().filter(location_type__name="Campus")

    @override_settings(PAGINATE_COUNT=1000)
    def test_list_objects_default_filters(self):
        """Test the LOCATION_LIST_DEFAULT_MAX_DEPTH setting/Constance config."""
        self.add_permissions("dcim.view_location")
        list_url = self.get_list_url()

        # Hide the 'parent' column so it doesn't cause test failures due to unexpected PKs appearing
        self.user.set_config("tables.LocationTable.columns", ["name", "status"], commit=True)

        with self.subTest("By default, all locations are listed"):
            response = self.client.get(list_url, headers={"HX-Request": True})
            for location in self._get_queryset().all():
                self.assertBodyContains(response, str(location.pk))
            # Indentation should be present in table rendering
            self.assertBodyContains(response, '<span class="nb-subtree"></span>', html=True)

        with self.subTest("With LOCATION_LIST_DEFAULT_MAX_DEPTH, only locations to a maximum depth are listed"):
            with override_settings(LOCATION_LIST_DEFAULT_MAX_DEPTH=2):
                # Check for filtered location list and message in HTMX response
                response = self.client.get(list_url, headers={"HX-Request": True}, follow=True)
                self.assertRedirects(response, list_url + "?max_depth=2")
                for loc in self._get_queryset().all():
                    if loc.parent is None or loc.parent.parent is None:
                        self.assertBodyContains(response, str(loc.pk))
                    else:
                        self.assertBodyContains(response, str(loc.pk), count=0)
                # Indentation should still be present in table rendering
                self.assertBodyContains(response, '<span class="nb-subtree"></span>', html=True)

            with override_config(LOCATION_LIST_DEFAULT_MAX_DEPTH=3):
                # Check for filtered location list and message in HTMX response
                response = self.client.get(list_url, headers={"HX-Request": True}, follow=True)
                self.assertRedirects(response, list_url + "?max_depth=3")
                for loc in self._get_queryset().all():
                    if loc.parent is None or loc.parent.parent is None or loc.parent.parent.parent is None:
                        self.assertBodyContains(response, str(loc.pk))
                    else:
                        self.assertBodyContains(response, str(loc.pk), count=0)
                # Indentation should still be present in table rendering
                self.assertBodyContains(response, '<span class="nb-subtree"></span>', html=True)

        with self.subTest("Settings do not apply when explicit filters are present that flatten hierarchy"):
            with override_settings(LOCATION_LIST_DEFAULT_MAX_DEPTH=1):
                loc_status = Status.objects.get_for_model(Location).first()
                # Check for filtered location list and no message in HTMX response
                response = self.client.get(list_url + f"?status={loc_status.name}", headers={"HX-Request": True})
                self.assertBodyContains(response, "LOCATION_LIST_DEFAULT_MAX_DEPTH", count=0)
                for loc in self._get_queryset().all():
                    if loc.status == loc_status:
                        self.assertBodyContains(response, str(loc.pk))
                    else:
                        self.assertBodyContains(response, str(loc.pk), count=0)
                # Indentation should NOT be present in table rendering due to an applied filter that alters hierarchy
                self.assertBodyContains(response, '<span class="nb-subtree"></span>', html=True, count=0)

        with self.subTest("Subtree is still rendered when explicit filters are present that preserve hierarchy"):
            root = Location.objects.filter(parent__isnull=True).first()
            # Check for filtered location list and message in HTMX response
            response = self.client.get(list_url + f"?subtree={root.pk}&max_depth=2", headers={"HX-Request": True})
            for loc in self._get_queryset().all():
                if loc in root.descendants(include_self=True) and (loc.parent is None or loc.parent.parent is None):
                    self.assertBodyContains(response, str(loc.pk))
                else:
                    self.assertBodyContains(response, str(loc.pk), count=0)
            # Indentation should still be present in table rendering as the applied filter doesn't alter hierarchy
            self.assertBodyContains(response, '<span class="nb-subtree"></span>', html=True)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_child_location_under_a_non_globally_unique_named_parent_location(
        self,
    ):
        self.add_permissions("dcim.add_location")
        status = Status.objects.get_for_model(Location).first()
        region_type = LocationType.objects.create(name="Region")
        site_type = LocationType.objects.create(name="Site", parent=region_type)
        building_type = LocationType.objects.create(name="Building Type", parent=site_type)
        region_1 = Location.objects.create(name="Region 1", location_type=region_type, status=status)
        region_2 = Location.objects.create(name="Region 2", location_type=region_type, status=status)
        site_1 = Location.objects.create(name="Generic Site", location_type=site_type, parent=region_1, status=status)
        Location.objects.create(name="Generic Site", location_type=site_type, parent=region_2, status=status)
        test_form_data = {
            "location_type": building_type.pk,
            "parent": "Generic Site",
            "name": "Root 3",
            "status": status.pk,
            "tags": [t.pk for t in Tag.objects.get_for_model(Location)],
        }
        request = {
            "path": self._get_url("add"),
            "data": post_data(test_form_data),
        }
        response = self.client.post(**request)
        self.assertBodyContains(response, "“Generic Site” is not a valid UUID.")
        test_form_data["parent"] = site_1.pk
        request["data"] = post_data(test_form_data)
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(Location.objects.get(name="Root 3").parent.pk, site_1.pk)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_migrate_location_data_from_location_assign(self):
        self.add_permissions("dcim.change_location")
        location = Location.objects.first()
        location.contact_name = "Should be unique Contact Name"
        location.contact_phone = "123123123"
        location.contact_email = "helloword@example.com"
        location.physical_address = "418 Brown Locks Barrettchester, NM 85792"
        location.shipping_address = "53 blue Locks manchester, NY 12124"
        similar_contact = Contact.objects.first()
        role = self.contact_roles.first().pk
        status = self.contact_statuses.first().pk
        form_data = {
            "action": LocationDataToContactActionChoices.ASSOCIATE_EXISTING_CONTACT,
            "contact": similar_contact.pk,
            "role": role,
            "status": status,
        }
        request = {
            "path": reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk}),
            "data": post_data(form_data),
        }
        # Assert permission checks are triggered
        self.assertHttpStatus(self.client.post(**request), 200)
        self.add_permissions("extras.add_contactassociation")
        self.assertHttpStatus(self.client.post(**request), 302)
        # assert ContactAssociation is created correctly
        created_contact_association = ContactAssociation.objects.order_by("created").last()
        self.assertEqual(created_contact_association.associated_object_id, location.pk)
        self.assertEqual(created_contact_association.contact.pk, similar_contact.pk)
        self.assertEqual(created_contact_association.role.pk, role)
        self.assertEqual(created_contact_association.status.pk, status)

        # assert location data is cleared out
        location.refresh_from_db()
        self.assertEqual(location.contact_name, "")
        self.assertEqual(location.contact_phone, "")
        self.assertEqual(location.contact_email, "")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_migrate_location_data_from_location_new_contact(self):
        self.add_permissions("dcim.change_location")
        location = Location.objects.first()
        location.contact_name = "Should be unique Contact Name"
        location.contact_phone = "123123123"
        location.contact_email = "helloword@example.com"
        location.physical_address = "418 Brown Locks Barrettchester, NM 85792"
        location.shipping_address = "53 blue Locks manchester, NY 12124"
        role = self.contact_roles.first().pk
        status = self.contact_statuses.first().pk
        form_data = {
            "action": LocationDataToContactActionChoices.CREATE_AND_ASSIGN_NEW_CONTACT,
            "name": "Should be unique Contact Name",
            "phone": "123123123",
            "email": "helloword@example.com",
            "role": role,
            "status": status,
        }
        request = {
            "path": reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk}),
            "data": post_data(form_data),
        }
        # Assert permission checks are triggered
        self.assertHttpStatus(self.client.post(**request), 200)
        self.add_permissions("extras.add_contactassociation")
        self.add_permissions("extras.add_contact")
        self.assertHttpStatus(self.client.post(**request), 302)
        # assert a new contact is created successfully
        contact = Contact.objects.get(name="Should be unique Contact Name")
        self.assertEqual(contact.name, form_data["name"])
        self.assertEqual(contact.phone, form_data["phone"])
        self.assertEqual(contact.email, form_data["email"])
        # assert ContactAssociation is created correctly
        created_contact_association = ContactAssociation.objects.order_by("created").last()
        self.assertEqual(created_contact_association.associated_object_id, location.pk)
        self.assertEqual(created_contact_association.contact.pk, contact.pk)
        self.assertEqual(created_contact_association.role.pk, role)
        self.assertEqual(created_contact_association.status.pk, status)

        # assert location data is cleared out
        location.refresh_from_db()
        self.assertEqual(location.contact_name, "")
        self.assertEqual(location.contact_phone, "")
        self.assertEqual(location.contact_email, "")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_migrate_location_data_from_location_new_team(self):
        self.add_permissions("dcim.change_location")
        location = Location.objects.first()
        location.contact_name = "Should be unique Team Name"
        location.contact_phone = "123123123"
        location.contact_email = "helloword@example.com"
        location.physical_address = "418 Brown Locks Barrettchester, NM 85792"
        location.shipping_address = "53 blue Locks manchester, NY 12124"
        role = self.contact_roles.first().pk
        status = self.contact_statuses.first().pk
        form_data = {
            "action": LocationDataToContactActionChoices.CREATE_AND_ASSIGN_NEW_TEAM,
            "name": "Should be unique Team Name",
            "phone": "123123123",
            "email": "helloword@example.com",
            "role": role,
            "status": status,
        }
        request = {
            "path": reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk}),
            "data": post_data(form_data),
        }
        # Assert permission checks are triggered
        self.assertHttpStatus(self.client.post(**request), 200)
        self.add_permissions("extras.add_contactassociation")
        self.add_permissions("extras.add_team")
        self.assertHttpStatus(self.client.post(**request), 302)
        # assert a new team is created successfully
        team = Team.objects.get(name="Should be unique Team Name")
        self.assertEqual(team.name, form_data["name"])
        self.assertEqual(team.phone, form_data["phone"])
        self.assertEqual(team.email, form_data["email"])
        # assert ContactAssociation is created correctly
        created_contact_association = ContactAssociation.objects.order_by("created").last()
        self.assertEqual(created_contact_association.associated_object_id, location.pk)
        self.assertEqual(created_contact_association.team.pk, team.pk)
        self.assertEqual(created_contact_association.role.pk, role)
        self.assertEqual(created_contact_association.status.pk, status)

        # assert location data is cleared out
        location.refresh_from_db()
        self.assertEqual(location.contact_name, "")
        self.assertEqual(location.contact_phone, "")
        self.assertEqual(location.contact_email, "")

    def test_migrate_location_data_to_contact_rejects_status_and_role_without_view_permission(self):
        location = Location.objects.first()
        contact = Contact.objects.create(name="Migrate Location Data Contact")
        contact_association_ct = ContentType.objects.get_for_model(ContactAssociation)
        permitted_status = self.contact_statuses.first()
        permitted_role = self.contact_roles.first()
        forbidden_status = Status.objects.create(name="Forbidden Contact Status")
        forbidden_status.content_types.add(contact_association_ct)
        forbidden_role = Role.objects.create(name="Forbidden Contact Role")
        forbidden_role.content_types.add(contact_association_ct)
        self.add_permissions("dcim.change_location", "extras.view_contact", "extras.add_contactassociation")
        self.add_permissions("extras.view_status", constraints={"pk": str(permitted_status.pk)})
        self.add_permissions("extras.view_role", constraints={"pk": str(permitted_role.pk)})
        url = reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk})
        associations = ContactAssociation.objects.filter(associated_object_id=location.pk, contact=contact)
        form_data = {"action": LocationDataToContactActionChoices.ASSOCIATE_EXISTING_CONTACT, "contact": contact.pk}

        for status, role, expected_status in (
            (forbidden_status, permitted_role, 200),
            (permitted_status, forbidden_role, 200),
            (permitted_status, permitted_role, 302),
        ):
            with self.subTest(status=status.name, role=role.name):
                response = self.client.post(url, data=post_data({**form_data, "status": status.pk, "role": role.pk}))
                self.assertHttpStatus(response, expected_status)
                self.assertEqual(associations.exists(), expected_status == 302)

    def test_migrate_location_data_to_new_contact_enforces_add_contact_constraints(self):
        location = Location.objects.first()
        self.add_permissions(
            "dcim.change_location",
            "extras.view_contact",
            "extras.view_status",
            "extras.view_role",
            "extras.add_contactassociation",
            "extras.view_contactassociation",
        )
        self.add_permissions("extras.add_contact", constraints={"name": "Permitted Migrated Contact"})
        url = reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk})
        form_data = {
            "action": LocationDataToContactActionChoices.CREATE_AND_ASSIGN_NEW_CONTACT,
            "phone": "123123123",
            "email": "migrated@example.com",
            "status": self.contact_statuses.first().pk,
            "role": self.contact_roles.first().pk,
        }

        for name, expected_status in (("Forbidden Migrated Contact", 200), ("Permitted Migrated Contact", 302)):
            with self.subTest(name=name):
                response = self.client.post(url, data=post_data({**form_data, "name": name}))
                self.assertHttpStatus(response, expected_status)
                self.assertEqual(Contact.objects.filter(name=name).exists(), expected_status == 302)

    def test_migrate_location_data_to_contact_enforces_add_contactassociation_constraints(self):
        location = Location.objects.first()
        contact = Contact.objects.create(name="Constrained Association Contact")
        permitted_role = self.contact_roles.first()
        other_role = Role.objects.create(name="Unpermitted Contact Role")
        other_role.content_types.add(ContentType.objects.get_for_model(ContactAssociation))
        self.add_permissions(
            "dcim.change_location",
            "extras.view_contact",
            "extras.view_status",
            "extras.view_role",
            "extras.view_contactassociation",
        )
        self.add_permissions("extras.add_contactassociation", constraints={"role": str(permitted_role.pk)})
        url = reverse("dcim:location_migrate_data_to_contact", kwargs={"pk": location.pk})
        associations = ContactAssociation.objects.filter(associated_object_id=location.pk, contact=contact)
        form_data = {
            "action": LocationDataToContactActionChoices.ASSOCIATE_EXISTING_CONTACT,
            "contact": contact.pk,
            "status": self.contact_statuses.first().pk,
        }

        for role, expected_status in ((other_role, 200), (permitted_role, 302)):
            with self.subTest(role=role.name):
                response = self.client.post(url, data=post_data({**form_data, "role": role.pk}))
                self.assertHttpStatus(response, expected_status)
                self.assertEqual(associations.filter(role=role).exists(), expected_status == 302)

    def test_add_image_requires_view_permission_on_location(self):
        permitted_location, forbidden_location = Location.objects.all()[:2]
        # `ObjectEditView` requires the change permission whenever the URL has kwargs, as this add-image URL does.
        self.add_permissions("extras.change_imageattachment")
        self.add_permissions("dcim.view_location", constraints={"pk": str(permitted_location.pk)})

        for location, expected_status in ((forbidden_location, 404), (permitted_location, 200)):
            with self.subTest(location=location.name):
                url = reverse("dcim:location_add_image", kwargs={"object_id": location.pk})
                self.assertHttpStatus(self.client.get(url), expected_status)

    def test_location_children_action(self):
        self.add_permissions("dcim.view_location")
        location_with_children = Location.objects.filter(children__isnull=False).first()
        self.assertIsNotNone(location_with_children)
        url = reverse("dcim:location_children", kwargs={"pk": location_with_children.pk})
        response = self.client.get(url)
        self.assertTemplateUsed(response, "components/htmx/subtree_children.html")
        for child in location_with_children.children.all():
            self.assertBodyContains(response, str(child.pk))

    def test_table_with_indentation_is_removed_on_filter_or_sort(self):
        """Override base ListObjectsViewTestCase implementation for Location tree view."""
        self.user.is_superuser = True
        self.user.save()

        with self.subTest("Assert indentation is present"):
            response = self.client.get(f"{self._get_url('list')}", headers={"HX-Request": "true"})
            self.assertBodyContains(response, "nb-subtree")

        with self.subTest("Assert indentation is removed on most filters"):
            queryset = (
                self._get_queryset().filter(parent__isnull=False).values_list(self.filter_on_field, flat=True)[:5]
            )
            filter_values = "&".join([f"{self.filter_on_field}={instance_value}" for instance_value in queryset])
            response = self.client.get(f"{self._get_url('list')}?{filter_values}", headers={"HX-Request": "true"})
            response_body = response.content.decode(response.charset)
            self.assertNotIn("nb-subtree", response_body)

        with self.subTest("Assert indentation is removed on sort"):
            response = self.client.get(
                f"{self._get_url('list')}?sort={self.sort_on_field}", headers={"HX-Request": "true"}
            )
            response_body = response.content.decode(response.charset)
            self.assertNotIn("nb-subtree", response_body)

        with self.subTest("Assert indentation is present on hierarchy-preserving filter alone"):
            response = self.client.get(
                f"{self._get_url('list')}?subtree={Location.objects.first().pk}", headers={"HX-Request": "true"}
            )
            self.assertBodyContains(response, "nb-subtree")

        with self.subTest("Assert indentation is not present on mixed filtering"):
            response = self.client.get(
                f"{self._get_url('list')}?subtree={Location.objects.first().pk}&status=Active",
                headers={"HX-Request": "true"},
            )
            response_body = response.content.decode(response.charset)
            self.assertNotIn("nb-subtree", response_body)


class RackGroupTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = RackGroup
    sort_on_field = "name"
    # One for max_depth lookup, one for retrieving descendants in order to find all related Racks
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 2}

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        rack_groups = (
            RackGroup.objects.create(name="Rack Group 1", location=location),
            RackGroup.objects.create(name="Rack Group 2", location=location),
            RackGroup.objects.create(name="Rack Group 3", location=location),
            RackGroup.objects.create(name="Rack Group 8", location=location),
        )
        RackGroup.objects.create(name="Rack Group Child 1", location=location, parent=rack_groups[0])
        RackGroup.objects.create(name="Rack Group Child 2", location=location, parent=rack_groups[0])

        cls.form_data = {
            "name": "Rack Group X",
            "location": location.pk,
            "description": "A new rack group",
        }
        cls.bulk_edit_data = {
            "description": "Updated description",
            "location": location.pk,
        }

    def setUp(self):
        super().setUp()
        # Ensure that the related-racks table is renderable in the detail view.
        self.add_permissions("dcim.view_rack")


class RackReservationTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = RackReservation
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        user2 = User.objects.create_user(username="testuser2")

        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        rack_group = RackGroup.objects.create(name="Rack Group 1", location=location)

        rack_status = Status.objects.get_for_model(Rack).first()
        rack = Rack.objects.create(name="Rack 1", location=location, rack_group=rack_group, status=rack_status)
        cls.rack = rack

        RackReservation.objects.create(rack=rack, user=user2, units=[1, 2, 3], description="Reservation 1")
        RackReservation.objects.create(rack=rack, user=user2, units=[4, 5, 6], description="Reservation 2")
        RackReservation.objects.create(rack=rack, user=user2, units=[7, 8, 9], description="Reservation 3")

        cls.form_data = {
            "rack": rack.pk,
            "units": "10,11,12",
            "tenant": None,
            "description": "Rack reservation",
            "tags": [t.pk for t in Tag.objects.get_for_model(RackReservation)],
        }

        cls.bulk_edit_data = {
            "tenant": None,
            "description": "New description",
        }

    def setUp(self):
        super().setUp()
        # Reserved for the test user, whom a user may always view, as `EXEMPT_VIEW_PERMISSIONS = ["*"]` does not make
        # other users viewable. `user` must remain the first field of `bulk_edit_data`, which is the one
        # `test_bulk_edit_objects_with_constrained_permission` edits.
        self.form_data = {**self.form_data, "user": self.user.pk}
        self.bulk_edit_data = {"user": self.user.pk, **self.bulk_edit_data}

    def test_create_with_rack_query_parameter_requires_view_permission_on_rack(self):
        self.add_permissions("dcim.add_rackreservation")
        url = f"{self._get_url('add')}?rack={self.rack.pk}"

        self.assertHttpStatus(self.client.get(url), 404)
        self.add_permissions("dcim.view_rack")
        self.assertHttpStatus(self.client.get(url), 200)


class RackTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Rack
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        cls.locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]

        powerpanels = (
            PowerPanel.objects.create(location=cls.locations[0], name="Power Panel 1"),
            PowerPanel.objects.create(location=cls.locations[0], name="Power Panel 2"),
        )

        # Assign power panels generated to the class object for use later.
        cls.powerpanels = powerpanels
        rackgroups = (
            RackGroup.objects.create(name="Rack Group 1", location=cls.locations[0]),
            RackGroup.objects.create(name="Rack Group 2", location=cls.locations[1]),
        )

        rackroles = Role.objects.get_for_model(Rack)[:2]

        statuses = Status.objects.get_for_model(Rack)
        cls.status = statuses[0]

        cable_statuses = Status.objects.get_for_model(Cable)
        cls.cable_connected = cable_statuses.get(name="Connected")

        cls.custom_fields = (
            CustomField.objects.create(
                type=CustomFieldTypeChoices.TYPE_MULTISELECT,
                label="Rack Colors",
                default=[],
            ),
        )

        CustomFieldChoice.objects.create(custom_field=cls.custom_fields[0], value="red")
        CustomFieldChoice.objects.create(custom_field=cls.custom_fields[0], value="green")
        CustomFieldChoice.objects.create(custom_field=cls.custom_fields[0], value="blue")
        for custom_field in cls.custom_fields:
            custom_field.content_types.set([ContentType.objects.get_for_model(Rack)])

        racks = (
            Rack.objects.create(
                name="Rack 1",
                location=cls.locations[0],
                status=cls.status,
                _custom_field_data={"rack_colors": ["red"]},
            ),
            Rack.objects.create(
                name="Rack 2",
                location=cls.locations[0],
                status=cls.status,
                _custom_field_data={"rack_colors": ["green"]},
            ),
            Rack.objects.create(
                name="Rack 3",
                location=cls.locations[0],
                status=cls.status,
                _custom_field_data={"rack_colors": ["blue"]},
            ),
        )

        # Create a class racks variable
        cls.racks = racks

        cls.relationships = (
            Relationship(
                label="Backup Locations",
                key="backup_locations",
                type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
                source_type=ContentType.objects.get_for_model(Rack),
                source_label="Backup Location(s)",
                destination_type=ContentType.objects.get_for_model(Location),
                destination_label="Racks using this location as a backup",
            ),
        )
        for relationship in cls.relationships:
            relationship.validated_save()

        for rack in racks:
            RelationshipAssociation(
                relationship=cls.relationships[0],
                source=rack,
                destination=cls.locations[1],
            ).validated_save()

        cls.form_data = {
            "name": "Rack X",
            "facility_id": "Facility X",
            "location": cls.locations[1].pk,
            "rack_group": rackgroups[1].pk,
            "tenant": None,
            "status": statuses[2].pk,
            "role": rackroles[1].pk,
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX",
            "asset_tag": "ABCDEF",
            "type": RackTypeChoices.TYPE_CABINET,
            "width": RackWidthChoices.WIDTH_19IN,
            "u_height": 48,
            "desc_units": False,
            "outer_width": 500,
            "outer_depth": 500,
            "outer_unit": RackDimensionUnitChoices.UNIT_MILLIMETER,
            "comments": "Some comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(Rack)],
            "cf_rack_colors": ["red", "green", "blue"],
            "cr_backup_locations__destination": [cls.locations[0].pk],
        }

        cls.bulk_edit_data = {
            "location": cls.locations[1].pk,
            "rack_group": rackgroups[1].pk,
            "tenant": None,
            "status": statuses[3].pk,
            "role": rackroles[1].pk,
            "serial": "654321-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX",
            "type": RackTypeChoices.TYPE_4POST,
            "width": RackWidthChoices.WIDTH_23IN,
            "u_height": 49,
            "desc_units": True,
            "outer_width": 30,
            "outer_depth": 30,
            "outer_unit": RackDimensionUnitChoices.UNIT_INCH,
            "comments": "New comments",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_list_rack_elevations(self):
        """
        Test viewing the list of rack elevations.
        """
        response = self.client.get(reverse("dcim:rack_elevation_list"))
        self.assertHttpStatus(response, 200)

    @override_settings(RACK_ELEVATION_DEFAULT_UNIT_HEIGHT=22, RACK_ELEVATION_DEFAULT_UNIT_WIDTH=230)
    def test_get_rack_elevation_svg(self):
        """
        GET a single rack elevation as SVG for the UI.

        The various alternate SVG rendering options are exercised more thoroughly in `nautobot.dcim.tests.test_api`.
        """
        rack = self.racks[0]
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim:rack_elevation", kwargs={"pk": rack.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertEqual(response.get("Content-Type"), "image/svg+xml")
        self.assertIn(b'class="slot" height="22" width="230"', response.content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_powerports(self):
        # Create Devices
        manufacturer = Manufacturer.objects.first()

        device_types = (DeviceType.objects.create(model="Device Type 1", manufacturer=manufacturer),)

        device_roles = Role.objects.get_for_model(Device)[:1]

        platforms = Platform.objects.all()[:1]

        devices = (
            Device.objects.create(
                name="Power Panel 1",
                location=self.locations[0],
                rack=self.racks[0],
                device_type=device_types[0],
                role=device_roles[0],
                platform=platforms[0],
                status=self.status,
            ),
            Device.objects.create(
                name="Dev 1",
                location=self.locations[0],
                rack=self.racks[0],
                device_type=device_types[0],
                role=device_roles[0],
                platform=platforms[0],
                status=self.status,
            ),
        )

        # Create Power Port for device
        powerport1 = PowerPort.objects.create(device=devices[0], name="Power Port 11")
        pf_status = Status.objects.get_for_model(PowerFeed).first()
        powerfeed1 = PowerFeed.objects.create(
            power_panel=self.powerpanels[0],
            name="Power Feed 11",
            phase="single-phase",
            voltage=240,
            amperage=20,
            rack=self.racks[0],
            status=pf_status,
        )
        powerfeed2 = PowerFeed.objects.create(
            power_panel=self.powerpanels[0],
            name="Power Feed 12",
            phase="single-phase",
            voltage=240,
            amperage=20,
            rack=self.racks[0],
            status=pf_status,
        )

        # Create power outlet to the power port
        poweroutlet1 = PowerOutlet.objects.create(device=devices[0], name="Power Outlet 11", power_port=powerport1)

        # connect power port to power feed (single-phase)
        cable1 = Cable(
            termination_a=powerfeed1,
            termination_b=powerport1,
            status=self.cable_connected,
        )
        cable1.save()

        # Create power port for 2nd device
        powerport2 = PowerPort.objects.create(device=devices[1], name="Power Port 12", allocated_draw=1200)

        # Connect power port to power outlet (dev1)
        cable2 = Cable(
            termination_a=powerport2,
            termination_b=poweroutlet1,
            status=self.cable_connected,
        )
        cable2.save()

        # Create another power port for 2nd device and directly connect to the second PowerFeed.
        powerport3 = PowerPort.objects.create(device=devices[1], name="Power Port 13", allocated_draw=2400)
        cable3 = Cable(
            termination_a=powerfeed2,
            termination_b=powerport3,
            status=self.cable_connected,
        )
        cable3.save()

        # Test the view
        response = self.client.get(reverse("dcim:rack", args=[self.racks[0].pk]))
        self.assertHttpStatus(response, 200)

        # Validate Power Utilization for PowerFeed 11 is displaying correctly on Rack View.
        power_feed_11_html = """
        <td><div title="Used: 1263&#13;Count: 3840" class="progress text-center">
            <span>32%</span>
            <div class="progress-bar bg-success"
                role="progressbar" aria-valuenow="32" aria-valuemin="0" aria-valuemax="100" style="position: relative; width: 32%">
                <span aria-hidden="true" style="left: 0; transform: none; width: calc(10000% / 32)">32%</span>
            </div>
        </div></td>
        """
        self.assertContains(response, power_feed_11_html, html=True)
        # Validate Power Utilization for PowerFeed12 is displaying correctly on Rack View.
        power_feed_12_html = """
        <td><div title="Used: 2526&#13;Count: 3840" class="progress text-center">
            <span>65%</span>
            <div class="progress-bar bg-success"
                role="progressbar" aria-valuenow="65" aria-valuemin="0" aria-valuemax="100" style="position: relative; width: 65%">
                <span aria-hidden="true" style="left: 0; transform: none; width: calc(10000% / 65)">65%</span>
            </div>
        </div></td>
        """
        self.assertContains(response, power_feed_12_html, html=True)
        # Validate Rack Power Utilization for Combined powerfeeds is displaying correctly on the Rack View
        total_utilization_html = """
        <div title="Used: 3789&#13;Count: 7680" class="progress text-center">
            <span>49%</span>
            <div class="progress-bar bg-success"
                role="progressbar" aria-valuenow="49" aria-valuemin="0" aria-valuemax="100" style="position: relative; width: 49%">
                <span aria-hidden="true" style="left: 0; transform: none; width: calc(10000% / 49)">49%</span>
            </div>
        </div>
        """
        self.assertContains(response, total_utilization_html, html=True)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_nonracked_devices_table_respects_object_permissions(self):
        rack = self.racks[0]
        device_type = DeviceType.objects.first()
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        visible_device = Device.objects.create(
            name="Visible Non-Racked Device",
            location=rack.location,
            rack=rack,
            position=None,
            device_type=device_type,
            role=device_role,
            status=device_status,
        )
        hidden_device = Device.objects.create(
            name="Hidden Non-Racked Device",
            location=rack.location,
            rack=rack,
            position=None,
            device_type=device_type,
            role=device_role,
            status=device_status,
        )

        self.add_permissions("dcim.view_rack")
        self.add_permissions("dcim.view_device", constraints={"pk": str(visible_device.pk)})

        response = self.client.get(reverse("dcim:rack", args=[rack.pk]))
        self.assertHttpStatus(response, 200)
        self.assertContains(response, visible_device.get_absolute_url())
        self.assertNotContains(response, hidden_device.get_absolute_url())


class DeviceFamilyTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = DeviceFamily

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "New Device Family",
            "description": "A new device family",
            "tags": [t.pk for t in Tag.objects.get_for_model(DeviceFamily)],
        }
        cls.bulk_edit_data = {
            "description": "A new device family",
        }
        DeviceFamily.objects.create(name="Deletable Device Family 1")
        DeviceFamily.objects.create(name="Deletable Device Family 2", description="Delete this one")
        DeviceFamily.objects.create(name="Deletable Device Family 3")


class ManufacturerTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = Manufacturer

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "Manufacturer X",
            "description": "A new manufacturer",
        }
        cls.bulk_edit_data = {
            "description": "Updated manufacturer description",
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


class FrontPortTemplateImportTestMixin:
    """Exercise front port validation and rollback through the YAML import views."""

    def _front_port_import_data(self):
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Repro")
        return {
            "manufacturer": manufacturer.name,
            "model": "repro-front-no-rear",
            "rear-ports": [{"name": "R1", "type": "mpo", "positions": 12}],
            "front-ports": [{"name": "F1", "type": "lc-upc"}],
        }

    def _add_front_port_import_permissions(self):
        self.add_permissions(
            "dcim.view_manufacturer",
            f"dcim.view_{self.model._meta.model_name}",
            f"dcim.add_{self.model._meta.model_name}",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_devicebaytemplate",
            "dcim.add_modulebaytemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_frontporttemplate",
        )

    def _post_front_port_import(self, data):
        return self.client.post(
            reverse(f"dcim:{self.model._meta.model_name}_import"),
            data={"data": yaml.safe_dump(data), "format": "yaml"},
        )

    def _assert_front_port_import_failure(self, data, error):
        models = (self.model, RearPortTemplate, FrontPortTemplate)
        counts = [model.objects.count() for model in models]
        response = self._post_front_port_import(data)
        self.assertHttpStatus(response, 200)
        self.assertIn(error, response.context["form"].non_field_errors())
        self.assertContains(response, error)
        self.assertEqual([model.objects.count() for model in models], counts)
        self.assertFalse(self.model.objects.filter(model=data["model"]).exists())

    def test_import_front_port_without_rear_port(self):
        self.user.is_superuser = True
        self.user.save()
        for value in ({}, {"rear_port": None}, {"rear_port_template": ""}):
            with self.subTest(value=value):
                data = self._front_port_import_data()
                data["front-ports"][0].update(value)
                self._assert_front_port_import_failure(
                    data, "front-ports[0] rear_port_template: A rear port must be specified."
                )

    def test_import_front_port_rear_port_aliases(self):
        self._add_front_port_import_permissions()
        for field in ("rear_port", "rear_port_template"):
            for position in (None, 12):
                with self.subTest(field=field, position=position):
                    data = self._front_port_import_data()
                    data["model"] = f"repro-{field}-{position}"
                    data["front-ports"][0][field] = "R1"
                    if position is not None:
                        data["front-ports"][0]["rear_port_position"] = position
                    response = self._post_front_port_import(data)
                    self.assertHttpStatus(response, 302)
                    parent = self.model.objects.get(model=data["model"])
                    front_port = parent.front_port_templates.get(name="F1")
                    self.assertEqual(front_port.rear_port_template, parent.rear_port_templates.get(name="R1"))
                    self.assertEqual(front_port.rear_port_position, position or 1)

    def test_import_front_port_invalid_position(self):
        self._add_front_port_import_permissions()
        data = self._front_port_import_data()
        data["front-ports"][0].update(rear_port="R1", rear_port_position=13)
        self._assert_front_port_import_failure(
            data, "front-ports[0] __all__: Invalid rear port position (13); rear port R1 has only 12 positions"
        )

    def test_import_front_port_from_other_type(self):
        self._add_front_port_import_permissions()
        data = self._front_port_import_data()
        other_parent = self.model.objects.exclude(model=data["model"]).first()
        RearPortTemplate.objects.create(
            **{self.model._meta.verbose_name.replace(" ", "_"): other_parent},
            name="Foreign rear port",
            type=PortTypeChoices.TYPE_MPO,
        )
        for field in ("rear_port", "rear_port_template"):
            with self.subTest(field=field):
                data["front-ports"] = [{"name": "F1", "type": "lc-upc", field: "Foreign rear port"}]
                self._assert_front_port_import_failure(
                    data,
                    "front-ports[0] rear_port_template: Select a valid choice. That choice is not one of the available choices.",
                )

    def test_import_front_port_failure_rolls_back_previous_components(self):
        self._add_front_port_import_permissions()
        data = self._front_port_import_data()
        data["front-ports"] = [
            {"name": "F1", "type": "lc-upc", "rear_port": "R1"},
            {"name": "F2", "type": "lc-upc"},
        ]
        self._assert_front_port_import_failure(
            data, "front-ports[1] rear_port_template: A rear port must be specified."
        )

    def test_import_front_port_without_permission(self):
        self._add_front_port_import_permissions()
        self.remove_permissions("dcim.add_frontporttemplate")
        data = self._front_port_import_data()
        data["front-ports"][0]["rear_port"] = "R1"
        models = (self.model, RearPortTemplate, FrontPortTemplate)
        counts = [model.objects.count() for model in models]
        response = self._post_front_port_import(data)
        self.assertHttpStatus(response, 403)
        self.assertContains(response, "You do not have permission to access this page.", status_code=403)
        self.assertEqual([model.objects.count() for model in models], counts)


# TODO: Change base class to PrimaryObjectViewTestCase
# Blocked by absence of bulk import view for DeviceTypes
class DeviceTypeTestCase(
    FrontPortTemplateImportTestMixin,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = DeviceType

    def test_import_front_port_permission_violation(self):
        self._add_front_port_import_permissions()
        self.remove_permissions("dcim.add_devicetype")
        self.add_permissions("dcim.add_devicetype", constraints={"model": "permitted"})
        data = self._front_port_import_data()
        data["front-ports"][0]["rear_port"] = "R1"
        self._assert_front_port_import_failure(data, "Object creation failed due to object-level permissions violation")

    @classmethod
    def setUpTestData(cls):
        Controller.objects.filter(controller_device__isnull=False).delete()
        Device.objects.all().delete()
        manufacturers = Manufacturer.objects.all()[:2]

        DeviceType.objects.create(model="Test Device Type 1", manufacturer=manufacturers[0])
        DeviceType.objects.create(model="Test Device Type 2", manufacturer=manufacturers[0])
        DeviceType.objects.create(model="Test Device Type 3", manufacturer=manufacturers[0])
        DeviceType.objects.create(model="Test Device Type 4", manufacturer=manufacturers[1])

        cls.form_data = {
            "manufacturer": manufacturers[1].pk,
            "device_family": None,
            "model": "Device Type X",
            "part_number": "123ABC",
            "u_height": 2,
            "is_full_depth": True,
            "depth": 600,
            "depth_unit": RackDimensionUnitChoices.UNIT_MILLIMETER,
            "weight": Decimal("12.50"),
            "weight_unit": WeightUnitChoices.UNIT_KILOGRAM,
            "subdevice_role": "",  # CharField
            "comments": "Some comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(DeviceType)],
        }

        cls.bulk_edit_data = {
            "u_height": 0,
            "is_full_depth": False,
            "depth": 24,
            "depth_unit": RackDimensionUnitChoices.UNIT_INCH,
            "weight": Decimal("27.60"),
            "weight_unit": WeightUnitChoices.UNIT_POUND,
            "comments": "changed comment",
        }

    def test_detail_view_renders_units(self):
        """The detail view shows the depth and weight together with their units."""
        device_type = DeviceType.objects.create(
            manufacturer=Manufacturer.objects.first(),
            model="Measured Device Type",
            depth=600,
            depth_unit=RackDimensionUnitChoices.UNIT_MILLIMETER,
            weight=Decimal("12.50"),
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        self.add_permissions("dcim.view_devicetype")
        response = self.client.get(device_type.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn("600 Millimeters", content)
        self.assertIn("12.50 Kilograms", content)

    def test_list_has_correct_links(self):
        """Assert that the DeviceType list view has both import options (single-record YAML/JSON link, multi-record
        import job modal) and the export trigger."""
        self.add_permissions("dcim.add_devicetype", "dcim.view_devicetype", "extras.run_job")
        # The import and export triggers reuse the job-modal framework's gate (view permission + enabled Job), so
        # enable the system Jobs for the buttons to render enabled (as they are in production).
        for class_path in ("nautobot.core.jobs.ExportObjectList", "nautobot.core.jobs.ImportObjects"):
            job_model = Job.objects.get_for_class_path(class_path)
            job_model.enabled = True
            job_model.save()
        response = self.client.get(reverse("dcim:devicetype_list"))
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))

        yaml_import_url = reverse("dcim:devicetype_import")
        # Dropdown provides both single-record YAML/JSON import and the multi-record import job as options
        self.assertInHTML(
            f'<a class="dropdown-item" href="{yaml_import_url}"><span class="mdi mdi-database-import text-secondary" aria-hidden="true"></span> Import from JSON/YAML (single record)</a>',
            content,
        )
        import_url = reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ImportObjects"})
        self.assertIn('id="import-button"', content)
        self.assertIn(f'hx-post="{import_url}"', content)

        export_url = job_export_url()
        # Export now opens the ExportObjectList job form in the shared generic modal via HTMX.
        self.assertIn(f'hx-post="{export_url}"', content)
        self.assertIn('data-bs-target="#nautobot-generic-modal"', content)
        # hx-vals JSON is HTML-escaped in the attribute (Django auto-escaping), so match the escaped form.
        self.assertIn(
            f"content_type&quot;: &quot;{ContentType.objects.get_for_model(self.model).pk}",
            content,
        )
        self.assertIn("Export to file", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_import_objects(self):
        """
        Custom import test for YAML-based imports (versus CSV)
        """
        # Note use of "power-outlets.power_port" (not "power_port_template") and "front-ports.rear_port"
        # (not "rear_port_template"). Note also inclusion of "slug" even though we removed DeviceType.slug in 2.0.
        # This is intentional as we are testing backwards compatibility with the netbox/devicetype-library repository.
        manufacturer = Manufacturer.objects.first()
        IMPORT_DATA = f"""
manufacturer: {manufacturer.name}
model: TEST-1000
slug: test-1000
u_height: 2
depth: 600
depth_unit: mm
weight: 33.33
weight_unit: kg
subdevice_role: parent
comments: test comment
console-ports:
  - name: Console Port 1
    type: de-9
  - name: Console Port 2
    type: de-9
  - name: Console Port 3
    type: de-9
console-server-ports:
  - name: Console Server Port 1
    type: rj-45
  - name: Console Server Port 2
    type: rj-45
  - name: Console Server Port 3
    type: rj-45
power-ports:
  - name: Power Port 1
    type: iec-60320-c14
  - name: Power Port 2
    type: iec-60320-c14
  - name: Power Port 3
    type: iec-60320-c14
power-outlets:
  - name: Power Outlet 1
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
  - name: Power Outlet 2
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
  - name: Power Outlet 3
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
interfaces:
  - name: Interface 1
    type: 1000base-t
    port_type: 8p8c
    mgmt_only: true
  - name: Interface 2
    type: 1000base-t
  - name: Interface 3
    type: 1000base-t
rear-ports:
  - name: Rear Port 1
    type: 8p8c
  - name: Rear Port 2
    type: 8p8c
  - name: Rear Port 3
    type: 8p8c
front-ports:
  - name: Front Port 1
    type: 8p8c
    rear_port: Rear Port 1
  - name: Front Port 2
    type: 8p8c
    rear_port: Rear Port 2
  - name: Front Port 3
    type: 8p8c
    rear_port: Rear Port 3
device-bays:
  - name: Device Bay 1
  - name: Device Bay 2
  - name: Device Bay 3
module-bays:
  - name: Module Bay 1
    position: 1
  - name: Module Bay 2
    position: 2
  - name: Module Bay 3
    position: 3
"""

        # Add all required permissions to the test user
        self.add_permissions(
            "dcim.view_devicetype",
            "dcim.add_devicetype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_devicebaytemplate",
            "dcim.add_modulebaytemplate",
        )

        form_data = {"data": IMPORT_DATA, "format": "yaml"}
        response = self.client.post(reverse("dcim:devicetype_import"), data=form_data, follow=True)
        self.assertHttpStatus(response, 200)
        dt = DeviceType.objects.get(model="TEST-1000")
        self.assertEqual(dt.comments, "test comment")
        self.assertEqual(dt.depth, 600)
        self.assertEqual(dt.depth_unit, RackDimensionUnitChoices.UNIT_MILLIMETER)
        self.assertEqual(dt.weight, Decimal("33.33"))
        self.assertEqual(dt.weight_unit, WeightUnitChoices.UNIT_KILOGRAM)

        # Verify all of the components were created
        self.assertEqual(dt.console_port_templates.count(), 3)
        cp1 = dt.console_port_templates.first()
        self.assertEqual(cp1.name, "Console Port 1")
        self.assertEqual(cp1.type, ConsolePortTypeChoices.TYPE_DE9)

        self.assertEqual(dt.console_server_port_templates.count(), 3)
        csp1 = dt.console_server_port_templates.first()
        self.assertEqual(csp1.name, "Console Server Port 1")
        self.assertEqual(csp1.type, ConsolePortTypeChoices.TYPE_RJ45)

        self.assertEqual(dt.power_port_templates.count(), 3)
        pp1 = dt.power_port_templates.first()
        self.assertEqual(pp1.name, "Power Port 1")
        self.assertEqual(pp1.type, PowerPortTypeChoices.TYPE_IEC_C14)

        self.assertEqual(dt.power_outlet_templates.count(), 3)
        po1 = dt.power_outlet_templates.first()
        self.assertEqual(po1.name, "Power Outlet 1")
        self.assertEqual(po1.type, PowerOutletTypeChoices.TYPE_IEC_C13)
        self.assertEqual(po1.power_port_template, pp1)
        self.assertEqual(po1.feed_leg, PowerOutletFeedLegChoices.FEED_LEG_A)

        self.assertEqual(dt.interface_templates.count(), 3)
        iface1 = dt.interface_templates.first()
        self.assertEqual(iface1.name, "Interface 1")
        self.assertEqual(iface1.type, InterfaceTypeChoices.TYPE_1GE_FIXED)
        self.assertEqual(iface1.port_type, PortTypeChoices.TYPE_8P8C)
        self.assertTrue(iface1.mgmt_only)

        self.assertEqual(dt.rear_port_templates.count(), 3)
        rp1 = dt.rear_port_templates.first()
        self.assertEqual(rp1.name, "Rear Port 1")

        self.assertEqual(dt.front_port_templates.count(), 3)
        fp1 = dt.front_port_templates.first()
        self.assertEqual(fp1.name, "Front Port 1")
        self.assertEqual(fp1.rear_port_template, rp1)
        self.assertEqual(fp1.rear_port_position, 1)

        self.assertEqual(dt.device_bay_templates.count(), 3)
        db1 = dt.device_bay_templates.first()
        self.assertEqual(db1.name, "Device Bay 1")

        self.assertEqual(dt.module_bay_templates.count(), 3)
        mb1 = dt.module_bay_templates.first()
        self.assertEqual(mb1.name, "Module Bay 1")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_import_objects_add_another(self):
        """With `_addanother`, a successful YAML import redirects back to the import form, keeping its query string."""
        self.add_permissions(
            "dcim.view_devicetype",
            "dcim.add_devicetype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_devicebaytemplate",
            "dcim.add_modulebaytemplate",
        )
        form_data = {
            "data": f"manufacturer: {Manufacturer.objects.first().name}\nmodel: TEST-ADD-ANOTHER\n",
            "format": "yaml",
            "_addanother": "",
        }
        url = reverse("dcim:devicetype_import")
        response = self.client.post(f"{url}?return_url=/foo/", data=form_data)
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, f"{url}?return_url=%2Ffoo%2F")
        self.assertTrue(DeviceType.objects.filter(model="TEST-ADD-ANOTHER").exists())

    def test_import_objects_unknown_type_enums(self):
        """
        YAML import of data with `type` values that we don't recognize should remap those to "other" rather than fail.
        """
        manufacturer = Manufacturer.objects.first()
        IMPORT_DATA = f"""
manufacturer: {manufacturer.name}
model: TEST-2000
u_height: 0
subdevice_role: parent
comments: "test comment"
console-ports:
  - name: Console Port Alpha-Beta
    type: alpha-beta
console-server-ports:
  - name: Console Server Port Pineapple
    type: pineapple
power-ports:
  - name: Power Port Fred
    type: frederick
power-outlets:
  - name: Power Outlet Rick
    type: frederick
    power_port_template: Power Port Fred
interfaces:
  - name: Interface North
    type: northern
rear-ports:
  - name: Rear Port Foosball
    type: foosball
front-ports:
  - name: Front Port Pickleball
    type: pickleball
    rear_port_template: Rear Port Foosball
device-bays:
  - name: Device Bay of Uncertain Type
    type: unknown  # should be ignored
  - name: Device Bay of Unspecified Type
module-bays:
  - name: Module Bay 1
    position: 1
  - name: Module Bay 2
    position: 2
  - name: Module Bay 3
    position: 3
"""
        # Add all required permissions to the test user
        self.add_permissions(
            "dcim.view_devicetype",
            "dcim.view_manufacturer",
            "dcim.add_devicetype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_devicebaytemplate",
            "dcim.add_modulebaytemplate",
        )

        form_data = {"data": IMPORT_DATA, "format": "yaml"}
        response = self.client.post(reverse("dcim:devicetype_import"), data=form_data, follow=True)
        self.assertHttpStatus(response, 200)
        dt = DeviceType.objects.get(model="TEST-2000")
        self.assertEqual(dt.comments, "test comment")

        # Verify all of the components were created with appropriate "other" types
        self.assertEqual(dt.console_port_templates.count(), 1)
        cpt = ConsolePortTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(cpt.name, "Console Port Alpha-Beta")
        self.assertEqual(cpt.type, ConsolePortTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.console_server_port_templates.count(), 1)
        cspt = ConsoleServerPortTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(cspt.name, "Console Server Port Pineapple")
        self.assertEqual(cspt.type, ConsolePortTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.power_port_templates.count(), 1)
        ppt = PowerPortTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(ppt.name, "Power Port Fred")
        self.assertEqual(ppt.type, PowerPortTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.power_outlet_templates.count(), 1)
        pot = PowerOutletTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(pot.name, "Power Outlet Rick")
        self.assertEqual(pot.type, PowerOutletTypeChoices.TYPE_OTHER)
        self.assertEqual(pot.power_port_template, ppt)

        self.assertEqual(dt.interface_templates.count(), 1)
        it = InterfaceTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(it.name, "Interface North")
        self.assertEqual(it.type, InterfaceTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.rear_port_templates.count(), 1)
        rpt = RearPortTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(rpt.name, "Rear Port Foosball")
        self.assertEqual(rpt.type, PortTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.front_port_templates.count(), 1)
        fpt = FrontPortTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(fpt.name, "Front Port Pickleball")
        self.assertEqual(fpt.type, PortTypeChoices.TYPE_OTHER)

        self.assertEqual(dt.device_bay_templates.count(), 2)
        # DeviceBayTemplate doesn't have a type field.

        self.assertEqual(dt.module_bay_templates.count(), 3)
        # ModuleBayTemplate doesn't have a type field.
        mbt = ModuleBayTemplate.objects.filter(device_type=dt).first()
        self.assertEqual(mbt.position, "1")
        self.assertEqual(mbt.name, "Module Bay 1")

    def test_devicetype_export(self):
        url = reverse("dcim:devicetype_list")
        self.add_permissions("dcim.view_devicetype")

        response = self.client.get(f"{url}?export")
        self.assertEqual(response.status_code, 200)
        data = list(yaml.load_all(response.content, Loader=yaml.SafeLoader))
        device_types = DeviceType.objects.all()
        device_type = device_types.first()

        self.assertEqual(len(data), device_types.count())
        self.assertEqual(data[0]["manufacturer"], device_type.manufacturer.name)
        self.assertEqual(data[0]["model"], device_type.model)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_rack_height_bulk_edit_set_zero(self):
        """Test that rack height can be set to "0" in bulk_edit."""
        self.add_permissions("dcim.change_devicetype")
        url = self._get_url("bulk_edit")
        pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])

        data = {
            "u_height": 0,
            "pk": pk_list,
            "_apply": True,  # Form button
        }

        response = self.client.post(url, data)
        job_result = JobResult.objects.filter(name="Bulk Edit Objects").first()
        # Assert successfull redirect to Job Results; whcih means no form validation error was raised
        self.assertRedirects(
            response,
            reverse("extras:jobresult", args=[job_result.pk]),
            status_code=302,
            target_status_code=200,
        )
        self.assertHttpStatus(response, 302)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_rack_height_bulk_edit_invalid(self):
        """Test that a rack height cannot be set to an invalid value in bulk_edit."""
        self.add_permissions("dcim.change_devicetype")
        url = self._get_url("bulk_edit")
        pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])

        data = {
            "u_height": -1,  # Invalid rack height
            "pk": pk_list,
            "_apply": True,  # Form button
        }

        response = self.client.post(url, data)
        response_content = response.content.decode(response.charset)
        self.assertHttpStatus(response, 200)
        self.assertInHTML(
            '<strong>U height</strong>: <ul class="errorlist" id="id_u_height_error"><li>Ensure this value is greater than or equal to 0.</li></ul>',
            response_content,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_embedded_create_form_invalid_returns_modal_partial(self):
        """
        An invalid HTMX (embedded modal) submission returns the modal partial, not the full create page.

        Regression test for https://github.com/nautobot/nautobot/issues/9062.
        """
        self.add_permissions("dcim.add_devicetype")
        url = self._get_url("add")
        response = self.client.post(
            url,
            post_data(
                {
                    "manufacturer": Manufacturer.objects.first().pk,
                    "model": "Device Type Y",
                    "u_height": -1,  # invalid
                }
            ),
            headers={"HX-Request": "true"},
        )

        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn('data-nb-obj-type="device type"', content)
        self.assertIn("embedded_id_", content)
        self.assertNotIn('id="nb-create-form"', content)
        self.assertNotIn("<!DOCTYPE", content)


class ModuleTypeTestCase(
    FrontPortTemplateImportTestMixin,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = ModuleType

    @classmethod
    def setUpTestData(cls):
        manufacturers = Manufacturer.objects.all()[:2]
        Module.objects.all().delete()
        ModuleType.objects.all().delete()

        module_type = ModuleType.objects.create(
            model="Test Module Type 1",
            manufacturer=manufacturers[0],
            comments="test comment",
        )
        create_test_module_type_component_templates(module_type)
        ModuleType.objects.create(
            model="Test Module Type 2",
            manufacturer=manufacturers[0],
        )
        ModuleType.objects.create(
            model="Test Module Type 3",
            manufacturer=manufacturers[0],
        )
        ModuleType.objects.create(
            model="Test Module Type 4",
            manufacturer=manufacturers[1],
        )

        cls.form_data = {
            "manufacturer": manufacturers[0].pk,
            "model": "Test Module Type X",
            "part_number": "123ABC",
            "weight": Decimal("0.45"),
            "weight_unit": WeightUnitChoices.UNIT_KILOGRAM,
            "tags": [t.pk for t in Tag.objects.get_for_model(ModuleType)],
            "comments": "test comment",
        }

        cls.bulk_edit_data = {
            "manufacturer": manufacturers[1].pk,
            "weight": Decimal("2.20"),
            "weight_unit": WeightUnitChoices.UNIT_POUND,
            "comments": "changed comment",
        }

    def test_detail_view_renders_weight_unit(self):
        """The detail view shows the weight together with its unit."""
        module_type = ModuleType.objects.create(
            manufacturer=Manufacturer.objects.first(),
            model="Weighed Module Type",
            weight=Decimal("0.45"),
            weight_unit=WeightUnitChoices.UNIT_KILOGRAM,
        )
        self.add_permissions("dcim.view_moduletype")
        response = self.client.get(module_type.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn("0.45 Kilograms", content)

    def test_detail_component_table_action_buttons_have_correct_return_url(self):
        """Assert that a component template's edit/delete buttons return to the correct tab of the ModuleType view."""
        self.add_permissions(
            "dcim.view_moduletype",
            "dcim.view_interfacetemplate",
            "dcim.change_interfacetemplate",
            "dcim.delete_interfacetemplate",
        )
        interface_template = InterfaceTemplate.objects.get(module_type__model="Test Module Type 1")
        module_type = interface_template.module_type
        response = self.client.get(module_type.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))

        return_url = f"{module_type.get_absolute_url()}%3Ftab=interfaces"
        for action in ("edit", "delete"):
            action_url = reverse(f"dcim:interfacetemplate_{action}", kwargs={"pk": interface_template.pk})
            self.assertIn(f'href="{action_url}?return_url={return_url}"', content)

    def test_list_has_correct_links(self):
        """Assert that the ModuleType list view has both import options (single-record YAML/JSON link, multi-record
        import job modal) and the export trigger."""
        self.add_permissions("dcim.add_moduletype", "dcim.view_moduletype", "extras.run_job")
        # The import and export triggers reuse the job-modal framework's gate (view permission + enabled Job), so
        # enable the system Jobs for the buttons to render enabled (as they are in production).
        for class_path in ("nautobot.core.jobs.ExportObjectList", "nautobot.core.jobs.ImportObjects"):
            job_model = Job.objects.get_for_class_path(class_path)
            job_model.enabled = True
            job_model.save()
        response = self.client.get(reverse("dcim:moduletype_list"))
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))

        yaml_import_url = reverse("dcim:moduletype_import")
        # Dropdown provides both single-record YAML/JSON import and the multi-record import job as options
        self.assertInHTML(
            f'<a class="dropdown-item" href="{yaml_import_url}"><span class="mdi mdi-database-import text-secondary" aria-hidden="true"></span> Import from JSON/YAML (single record)</a>',
            content,
        )
        import_url = reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ImportObjects"})
        self.assertIn('id="import-button"', content)
        self.assertIn(f'hx-post="{import_url}"', content)

        export_url = job_export_url()
        # Export now opens the ExportObjectList job form in the shared generic modal via HTMX.
        self.assertIn(f'hx-post="{export_url}"', content)
        self.assertIn('data-bs-target="#nautobot-generic-modal"', content)
        # hx-vals JSON is HTML-escaped in the attribute (Django auto-escaping), so match the escaped form.
        self.assertIn(
            f"content_type&quot;: &quot;{ContentType.objects.get_for_model(self.model).pk}",
            content,
        )
        self.assertIn("Export to file", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_import_objects(self):
        """
        Custom import test for YAML-based imports (versus CSV)
        """
        # Note use of "power-outlets.power_port" (not "power_port_template") and "front-ports.rear_port"
        # (not "rear_port_template"). Note also inclusion of "slug" even though we removed DeviceType.slug in 2.0.
        # This is intentional as we are testing backwards compatibility with the netbox/devicetype-library repository.
        manufacturer = Manufacturer.objects.first()
        IMPORT_DATA = f"""
manufacturer: {manufacturer.name}
model: TEST-1000
slug: test-1000
weight: 33.33
weight_unit: g
console-ports:
  - name: Console Port 1
    type: de-9
  - name: Console Port 2
    type: de-9
  - name: Console Port 3
    type: de-9
console-server-ports:
  - name: Console Server Port 1
    type: rj-45
  - name: Console Server Port 2
    type: rj-45
  - name: Console Server Port 3
    type: rj-45
power-ports:
  - name: Power Port 1
    type: iec-60320-c14
  - name: Power Port 2
    type: iec-60320-c14
  - name: Power Port 3
    type: iec-60320-c14
power-outlets:
  - name: Power Outlet 1
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
  - name: Power Outlet 2
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
  - name: Power Outlet 3
    type: iec-60320-c13
    power_port: Power Port 1
    feed_leg: A
interfaces:
  - name: Interface 1
    type: 1000base-t
    port_type: 8p8c
    mgmt_only: true
  - name: Interface 2
    type: 1000base-t
  - name: Interface 3
    type: 1000base-t
rear-ports:
  - name: Rear Port 1
    type: 8p8c
  - name: Rear Port 2
    type: 8p8c
  - name: Rear Port 3
    type: 8p8c
front-ports:
  - name: Front Port 1
    type: 8p8c
    rear_port: Rear Port 1
  - name: Front Port 2
    type: 8p8c
    rear_port: Rear Port 2
  - name: Front Port 3
    type: 8p8c
    rear_port: Rear Port 3
module-bays:
  - name: Module Bay 1
    position: 1
  - name: Module Bay 2
    position: 2
  - name: Module Bay 3
    position: 3
"""

        # Add all required permissions to the test user
        self.add_permissions(
            "dcim.view_moduletype",
            "dcim.add_moduletype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_modulebaytemplate",
        )

        form_data = {"data": IMPORT_DATA, "format": "yaml"}
        response = self.client.post(reverse("dcim:moduletype_import"), data=form_data, follow=True)
        self.assertHttpStatus(response, 200)
        mt = ModuleType.objects.get(model="TEST-1000")
        self.assertEqual(mt.weight, Decimal("33.33"))
        self.assertEqual(mt.weight_unit, WeightUnitChoices.UNIT_GRAM)

        # Verify all of the components were created
        self.assertEqual(mt.console_port_templates.count(), 3)
        cp1 = mt.console_port_templates.first()
        self.assertEqual(cp1.name, "Console Port 1")
        self.assertEqual(cp1.type, ConsolePortTypeChoices.TYPE_DE9)

        self.assertEqual(mt.console_server_port_templates.count(), 3)
        csp1 = mt.console_server_port_templates.first()
        self.assertEqual(csp1.name, "Console Server Port 1")
        self.assertEqual(csp1.type, ConsolePortTypeChoices.TYPE_RJ45)

        self.assertEqual(mt.power_port_templates.count(), 3)
        pp1 = mt.power_port_templates.first()
        self.assertEqual(pp1.name, "Power Port 1")
        self.assertEqual(pp1.type, PowerPortTypeChoices.TYPE_IEC_C14)

        self.assertEqual(mt.power_outlet_templates.count(), 3)
        po1 = mt.power_outlet_templates.first()
        self.assertEqual(po1.name, "Power Outlet 1")
        self.assertEqual(po1.type, PowerOutletTypeChoices.TYPE_IEC_C13)
        self.assertEqual(po1.power_port_template, pp1)
        self.assertEqual(po1.feed_leg, PowerOutletFeedLegChoices.FEED_LEG_A)

        self.assertEqual(mt.interface_templates.count(), 3)
        iface1 = mt.interface_templates.first()
        self.assertEqual(iface1.name, "Interface 1")
        self.assertEqual(iface1.type, InterfaceTypeChoices.TYPE_1GE_FIXED)
        self.assertEqual(iface1.port_type, PortTypeChoices.TYPE_8P8C)
        self.assertTrue(iface1.mgmt_only)

        self.assertEqual(mt.rear_port_templates.count(), 3)
        rp1 = mt.rear_port_templates.first()
        self.assertEqual(rp1.name, "Rear Port 1")

        self.assertEqual(mt.front_port_templates.count(), 3)
        fp1 = mt.front_port_templates.first()
        self.assertEqual(fp1.name, "Front Port 1")
        self.assertEqual(fp1.rear_port_template, rp1)
        self.assertEqual(fp1.rear_port_position, 1)

        self.assertEqual(mt.module_bay_templates.count(), 3)
        mb1 = mt.module_bay_templates.first()
        self.assertEqual(mb1.name, "Module Bay 1")
        self.assertEqual(mb1.position, "1")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_import_objects_add_another(self):
        """With `_addanother`, a successful YAML import redirects back to the import form, keeping its query string."""
        self.add_permissions(
            "dcim.view_moduletype",
            "dcim.add_moduletype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_modulebaytemplate",
        )
        form_data = {
            "data": f"manufacturer: {Manufacturer.objects.first().name}\nmodel: TEST-ADD-ANOTHER\n",
            "format": "yaml",
            "_addanother": "",
        }
        url = reverse("dcim:moduletype_import")
        response = self.client.post(f"{url}?return_url=/foo/", data=form_data)
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, f"{url}?return_url=%2Ffoo%2F")
        self.assertTrue(ModuleType.objects.filter(model="TEST-ADD-ANOTHER").exists())

    def test_import_objects_unknown_type_enums(self):
        """
        YAML import of data with `type` values that we don't recognize should remap those to "other" rather than fail.
        """
        manufacturer = Manufacturer.objects.first()
        IMPORT_DATA = f"""
manufacturer: {manufacturer.name}
model: TEST-2000
console-ports:
  - name: Console Port Alpha-Beta
    type: alpha-beta
console-server-ports:
  - name: Console Server Port Pineapple
    type: pineapple
power-ports:
  - name: Power Port Fred
    type: frederick
power-outlets:
  - name: Power Outlet Rick
    type: frederick
    power_port_template: Power Port Fred
interfaces:
  - name: Interface North
    type: northern
rear-ports:
  - name: Rear Port Foosball
    type: foosball
front-ports:
  - name: Front Port Pickleball
    type: pickleball
    rear_port_template: Rear Port Foosball
module-bays:
  - name: Module Bay 1
    position: 1
  - name: Module Bay 2
    position: 2
  - name: Module Bay 3
    position: 3
"""
        # Add all required permissions to the test user
        self.add_permissions(
            "dcim.view_moduletype",
            "dcim.view_manufacturer",
            "dcim.add_moduletype",
            "dcim.add_consoleporttemplate",
            "dcim.add_consoleserverporttemplate",
            "dcim.add_powerporttemplate",
            "dcim.add_poweroutlettemplate",
            "dcim.add_interfacetemplate",
            "dcim.add_frontporttemplate",
            "dcim.add_rearporttemplate",
            "dcim.add_modulebaytemplate",
        )

        form_data = {"data": IMPORT_DATA, "format": "yaml"}
        response = self.client.post(reverse("dcim:moduletype_import"), data=form_data, follow=True)
        self.assertHttpStatus(response, 200)
        mt = ModuleType.objects.get(model="TEST-2000")

        # Verify all of the components were created with appropriate "other" types
        self.assertEqual(mt.console_port_templates.count(), 1)
        cpt = ConsolePortTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(cpt.name, "Console Port Alpha-Beta")
        self.assertEqual(cpt.type, ConsolePortTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.console_server_port_templates.count(), 1)
        cspt = ConsoleServerPortTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(cspt.name, "Console Server Port Pineapple")
        self.assertEqual(cspt.type, ConsolePortTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.power_port_templates.count(), 1)
        ppt = PowerPortTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(ppt.name, "Power Port Fred")
        self.assertEqual(ppt.type, PowerPortTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.power_outlet_templates.count(), 1)
        pot = PowerOutletTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(pot.name, "Power Outlet Rick")
        self.assertEqual(pot.type, PowerOutletTypeChoices.TYPE_OTHER)
        self.assertEqual(pot.power_port_template, ppt)

        self.assertEqual(mt.interface_templates.count(), 1)
        it = InterfaceTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(it.name, "Interface North")
        self.assertEqual(it.type, InterfaceTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.rear_port_templates.count(), 1)
        rpt = RearPortTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(rpt.name, "Rear Port Foosball")
        self.assertEqual(rpt.type, PortTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.front_port_templates.count(), 1)
        fpt = FrontPortTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(fpt.name, "Front Port Pickleball")
        self.assertEqual(fpt.type, PortTypeChoices.TYPE_OTHER)

        self.assertEqual(mt.module_bay_templates.count(), 3)
        # ModuleBayTemplate doesn't have a type field.
        mbt = ModuleBayTemplate.objects.filter(module_type=mt).first()
        self.assertEqual(mbt.position, "1")
        self.assertEqual(mbt.name, "Module Bay 1")

    def test_moduletype_export(self):
        url = reverse("dcim:moduletype_list")
        self.add_permissions("dcim.view_moduletype")

        response = self.client.get(f"{url}?export")
        self.assertEqual(response.status_code, 200)
        data = list(yaml.load_all(response.content, Loader=yaml.SafeLoader))
        module_types = ModuleType.objects.all()
        module_type = module_types.first()

        self.assertEqual(len(data), module_types.count())
        self.assertEqual(data[0]["manufacturer"], module_type.manufacturer.name)
        self.assertEqual(data[0]["model"], module_type.model)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_detail_view_renders_front_image(self):
        """Assert that the detail view renders front_image as an <img> tag when set."""
        module_type = ModuleType.objects.first()
        ModuleType.objects.filter(pk=module_type.pk).update(front_image="moduletype-images/test-front.jpg")
        module_type.refresh_from_db()
        response = self.client.get(module_type.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertIn("img-responsive mw-100", response.content.decode(response.charset))

    def test_component_add_button_get_link_no_obj(self):
        """Assert that ModuleTypeComponentAddButton.get_link() returns None when no object is in context."""
        btn = ModuleTypeComponentAddButton(
            tab="main",
            label="Test",
            link_name="dcim:consoleporttemplate_add",
            weight=100,
        )
        self.assertIsNone(btn.get_link({}))


#
# DeviceType components
#


class ConsolePortTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = ConsolePortTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1"),
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 2"),
        )

        ConsolePortTemplate.objects.create(device_type=devicetypes[0], name="Console Port Template 1")
        ConsolePortTemplate.objects.create(device_type=devicetypes[0], name="Console Port Template 2")
        ConsolePortTemplate.objects.create(device_type=devicetypes[0], name="Console Port Template 3")

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Console Port Template X",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Console Port Template [4-6]",
            "description": "View Test Bulk Create Console Ports",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        cls.bulk_edit_data = {
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "label": "new test label",
            "description": "new test description",
        }


class ConsoleServerPortTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = ConsoleServerPortTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1"),
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 2"),
        )

        ConsoleServerPortTemplate.objects.create(device_type=devicetypes[0], name="Console Server Port Template 1")
        ConsoleServerPortTemplate.objects.create(device_type=devicetypes[0], name="Console Server Port Template 2")
        ConsoleServerPortTemplate.objects.create(device_type=devicetypes[0], name="Console Server Port Template 3")

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Console Server Port Template X",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Console Server Port Template [4-6]",
            "description": "View Test Bulk Create Console Server Ports",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        cls.bulk_edit_data = {
            "type": ConsolePortTypeChoices.TYPE_RJ45,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "label": "new test label",
            "description": "new test description",
        }


class PowerPortTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = PowerPortTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1"),
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 2"),
        )

        PowerPortTemplate.objects.create(device_type=devicetypes[0], name="Power Port Template 1")
        PowerPortTemplate.objects.create(device_type=devicetypes[0], name="Power Port Template 2")
        PowerPortTemplate.objects.create(device_type=devicetypes[0], name="Power Port Template 3")

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Power Port Template X",
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
            "power_factor": Decimal("0.95"),
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Power Port Template [4-6]",
            "description": "View Test Bulk Create Power Ports",
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
            "power_factor": Decimal("0.95"),
        }

        cls.bulk_edit_data = {
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "power_factor": Decimal("0.95"),
            "label": "new test label",
            "description": "new test description",
        }


class PowerOutletTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = PowerOutletTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")

        PowerOutletTemplate.objects.create(device_type=devicetype, name="Power Outlet Template 1")
        PowerOutletTemplate.objects.create(device_type=devicetype, name="Power Outlet Template 2")
        PowerOutletTemplate.objects.create(device_type=devicetype, name="Power Outlet Template 3")

        powerports = (PowerPortTemplate.objects.create(device_type=devicetype, name="Power Port Template 1"),)

        cls.form_data = {
            "device_type": devicetype.pk,
            "name": "Power Outlet Template X",
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "power_port_template": powerports[0].pk,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
        }

        cls.bulk_create_data = {
            "device_type": devicetype.pk,
            "name_pattern": "Power Outlet Template [4-6]",
            "description": "View Test Bulk Create Power Outlets",
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "power_port_template": powerports[0].pk,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
        }

        cls.bulk_edit_data = {
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            # power_port_template must match the parent device/module type
            "power_port_template": getattr(test_instance.power_port_template, "pk", None),
            "label": "new test label",
            "description": "new test description",
        }


class InterfaceTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = InterfaceTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1"),
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 2"),
        )

        InterfaceTemplate.objects.create(
            device_type=devicetypes[0],
            type=InterfaceTypeChoices.TYPE_100GE_QSFP_DD,
            name="Interface Template 1",
        )
        InterfaceTemplate.objects.create(
            device_type=devicetypes[0],
            type=InterfaceTypeChoices.TYPE_100GE_QSFP_DD,
            name="Interface Template 2",
        )
        InterfaceTemplate.objects.create(
            device_type=devicetypes[0],
            type=InterfaceTypeChoices.TYPE_100GE_QSFP_DD,
            name="Interface Template 3",
        )

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Interface Template X",
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_8P8C,
            "mgmt_only": True,
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Interface Template [4-6]",
            # Test that a label can be applied to each generated interface templates
            "label_pattern": "Interface Template Label [3-5]",
            "description": "View Test Bulk Create Interfaces",
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_8P8C,
            "mgmt_only": True,
        }

        cls.bulk_edit_data = {
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_LC_APC,
            "mgmt_only": True,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "type": test_instance.type,
            "port_type": test_instance.port_type,
            "label": "new test label",
            "description": "new test description",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_base_t_with_speed_and_duplex(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_devicetype")
        url = reverse("dcim:interfacetemplate_add")
        dt = DeviceType.objects.first()
        data = {
            "device_type": dt.pk,
            "name_pattern": "Eth-View-1",
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mgmt_only": False,
            "speed": 1_000_000,
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            "_create": True,
        }
        response = self.client.post(url, data)

        # Successful create redirects (JobResult or object list)
        self.assertIn(response.status_code, (302, 303))
        interface_template = InterfaceTemplate.objects.get(name="Eth-View-1")
        self.assertEqual(interface_template.speed, 1_000_000)
        self.assertEqual(interface_template.duplex, InterfaceDuplexChoices.DUPLEX_FULL)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_sfp_with_duplex_rejected(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_devicetype")
        url = reverse("dcim:interfacetemplate_add")
        dt = DeviceType.objects.first()
        data = {
            "device_type": dt.pk,
            "name_pattern": "SFP-View-1",
            "type": InterfaceTypeChoices.TYPE_1GE_SFP,
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            "_create": True,
        }
        response = self.client.post(url, data)
        # Form error returns 200 with field error displayed
        self.assertEqual(response.status_code, 200)
        content = response.content.decode(response.charset)
        self.assertIn("Duplex is only applicable to copper twisted-pair interfaces.", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_bulk_create_with_speed_and_duplex(self):
        self.add_permissions("dcim.add_interfacetemplate", "dcim.view_devicetype")
        url = reverse("dcim:interfacetemplate_add")
        dt = DeviceType.objects.first()
        data = {
            "device_type": dt.pk,
            "name_pattern": "Et[1-2]",
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "mgmt_only": False,
            "speed": 1_000_000,
            "duplex": InterfaceDuplexChoices.DUPLEX_FULL,
            "_apply": True,
        }
        response = self.client.post(url, data)
        self.assertIn(response.status_code, (302, 303))
        objs = InterfaceTemplate.objects.filter(name__in=["Et1", "Et2"]).order_by("name")
        self.assertEqual(objs.count(), 2)
        for obj in objs:
            self.assertEqual(obj.speed, 1_000_000)
            self.assertEqual(obj.duplex, InterfaceDuplexChoices.DUPLEX_FULL)


class FrontPortTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = FrontPortTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")

        rearports = (
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 1",
            ),
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 2",
            ),
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 3",
            ),
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 4",
            ),
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 5",
            ),
            RearPortTemplate.objects.create(
                device_type=devicetype,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port Template 6",
            ),
        )

        FrontPortTemplate.objects.create(
            device_type=devicetype,
            name="View Test Front Port Template 1",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rearports[0],
            rear_port_position=1,
        )
        FrontPortTemplate.objects.create(
            device_type=devicetype,
            name="View Test Front Port Template 2",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rearports[1],
            rear_port_position=1,
        )
        FrontPortTemplate.objects.create(
            device_type=devicetype,
            name="View Test Front Port Template 3",
            type=PortTypeChoices.TYPE_8P8C,
            rear_port_template=rearports[2],
            rear_port_position=1,
        )

        cls.form_data = {
            "device_type": devicetype.pk,
            "name": "Front Port X",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template": rearports[3].pk,
            "rear_port_position": 1,
        }

        cls.bulk_create_data = {
            "device_type": devicetype.pk,
            "name_pattern": "View Test Front Port [4-6]",
            "description": "View Test Bulk Create Front Ports",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_template_set": [f"{rp.pk}:1" for rp in rearports[3:6]],
        }

        cls.bulk_edit_data = {
            "type": PortTypeChoices.TYPE_4P4C,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "rear_port_template": test_instance.rear_port_template.pk,
            "rear_port_position": test_instance.rear_port_position,
            "type": test_instance.type,
            "label": "new test label",
            "description": "new test description",
        }


class RearPortTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = RearPortTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1"),
            DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 2"),
        )

        RearPortTemplate.objects.create(
            device_type=devicetypes[0],
            type=PortTypeChoices.TYPE_8P8C,
            positions=24,
            name="Rear Port Template 1",
        )
        RearPortTemplate.objects.create(
            device_type=devicetypes[0],
            type=PortTypeChoices.TYPE_8P8C,
            positions=24,
            name="Rear Port Template 2",
        )
        RearPortTemplate.objects.create(
            device_type=devicetypes[0],
            type=PortTypeChoices.TYPE_8P8C,
            positions=24,
            name="Rear Port Template 3",
        )

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Rear Port Template X",
            "type": PortTypeChoices.TYPE_8P8C,
            "positions": 2,
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Rear Port Template [4-6]",
            "description": "View Test Bulk Create Rear Ports",
            "type": PortTypeChoices.TYPE_8P8C,
            "positions": 2,
        }

        cls.bulk_edit_data = {
            "type": PortTypeChoices.TYPE_8P8C,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "positions": test_instance.positions,
            "type": test_instance.type,
            "label": "new test label",
            "description": "new test description",
        }


class DeviceBayTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = DeviceBayTemplate

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()
        devicetypes = (
            DeviceType.objects.create(
                manufacturer=manufacturer,
                model="Device Type 1",
                subdevice_role=SubdeviceRoleChoices.ROLE_PARENT,
            ),
            DeviceType.objects.create(
                manufacturer=manufacturer,
                model="Device Type 2",
                subdevice_role=SubdeviceRoleChoices.ROLE_PARENT,
            ),
        )

        DeviceBayTemplate.objects.create(device_type=devicetypes[0], name="Device Bay Template 1")
        DeviceBayTemplate.objects.create(device_type=devicetypes[0], name="Device Bay Template 2")
        DeviceBayTemplate.objects.create(device_type=devicetypes[0], name="Device Bay Template 3")

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "name": "Device Bay Template X",
        }

        cls.bulk_create_data = {
            "device_type": devicetypes[1].pk,
            "name_pattern": "Device Bay Template [4-6]",
            "description": "View Test Bulk Create Device Bays",
        }

        cls.bulk_edit_data = {
            "description": "Foo bar",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": test_instance.device_type.pk,
            "label": "new test label",
            "description": "new test description",
        }


class ModuleBayTemplateTestCase(ViewTestCases.DeviceComponentTemplateViewTestCase):
    model = ModuleBayTemplate

    @classmethod
    def setUpTestData(cls):
        device_type = DeviceType.objects.first()
        module_type = ModuleType.objects.first()
        module_family = ModuleFamily.objects.create(name="Test Module Family")

        cls.form_data = {
            "device_type": device_type.pk,
            "module_type": None,
            "name": "Module Bay Template X",
            "position": "Test modulebaytemplate position",
            "description": "Test modulebaytemplate description",
            "label": "Test modulebaytemplate label",
            "module_family": module_family.pk,
        }

        cls.bulk_create_data = {
            "module_type": module_type.pk,
            "name_pattern": "Test Module Bay Template [5-7]",
            "position_pattern": "Test Module Bay Template Position [10-12]",
            "label_pattern": "Test modulebaytemplate label [1-3]",
            "description": "Test modulebaytemplate description",
            "module_family": module_family.pk,
        }

        cls.bulk_edit_data = {
            "description": "Description changed",
            "module_family": module_family.pk,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "position": "new test position",
            "label": "new test label",
            "description": "new test description",
            "module_family": module_family.pk,
        }


class PlatformTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = Platform

    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.first()

        # Protected FK to SoftwareImageFile prevents deletion
        DeviceTypeToSoftwareImageFile.objects.all().delete()
        # Protected FK to SoftwareVersion prevents deletion
        Device.objects.all().update(software_version=None)
        InventoryItem.objects.all().update(software_version=None)
        VirtualMachine.objects.all().update(software_version=None)

        cls.form_data = {
            "name": "Platform X",
            "manufacturer": manufacturer.pk,
            "napalm_driver": "junos",
            "napalm_args": None,
            "network_driver": "juniper_junos",
            "description": "A new platform",
        }
        cls.bulk_edit_data = {
            "manufacturer": manufacturer.pk,
            "napalm_driver": "iosxr",
            "napalm_args": '{"timeout": 30, "retries": 3}',
            "network_driver": "cisco_ios",
            "description": "Updated platform description",
        }


class DeviceTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Device
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        Controller.objects.filter(controller_device__isnull=False).delete()
        Device.objects.all().delete()
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]

        rack_group = RackGroup.objects.create(location=locations[0], name="Rack Group 1")

        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(name="Cluster 1", cluster_type=cluster_type)

        rack_status = Status.objects.get_for_model(Rack).first()
        racks = (
            Rack.objects.create(
                name="Rack 1",
                location=locations[0],
                rack_group=rack_group,
                status=rack_status,
            ),
            Rack.objects.create(name="Rack 2", location=locations[1], status=rack_status),
        )

        manufacturer = Manufacturer.objects.first()

        devicetypes = (
            DeviceType.objects.create(model="Device Type 1", manufacturer=manufacturer),
            DeviceType.objects.create(model="Device Type 2", manufacturer=manufacturer),
        )

        deviceroles = Role.objects.get_for_model(Device)[:2]

        platforms = Platform.objects.all()[:2]
        for platform in platforms:
            platform.manufacturer = manufacturer
            platform.save()

        secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
        )

        statuses = Status.objects.get_for_model(Device)
        status_active = statuses[0]

        # We want unique sets of software image files for each device type
        software_image_files = list(SoftwareImageFile.objects.filter(default_image=False)[:4])
        software_versions = list(SoftwareVersion.objects.filter(software_image_files__isnull=False)[:2])
        software_image_files[0].software_version = software_versions[0]
        software_image_files[1].software_version = software_versions[0]
        software_image_files[2].software_version = software_versions[1]
        software_image_files[3].software_version = software_versions[1]
        for software_image_file in software_image_files:
            software_image_file.save()
        devicetypes[0].software_image_files.set(software_image_files[:2])
        devicetypes[1].software_image_files.set(software_image_files[2:])
        # Only valid software image files are those that belong to the device type or default images
        valid_software_image_files = [
            *software_image_files[2:],
            SoftwareImageFile.objects.filter(default_image=True).first(),
        ]

        cls.custom_fields = (
            CustomField.objects.create(
                type=CustomFieldTypeChoices.TYPE_INTEGER,
                label="Crash Counter",
                default=0,
            ),
        )
        cls.custom_fields[0].content_types.set([ContentType.objects.get_for_model(Device)])

        cls.devices = (
            Device.objects.create(
                name="Device 1",
                location=locations[0],
                rack=racks[0],
                device_type=devicetypes[0],
                role=deviceroles[0],
                platform=platforms[0],
                status=status_active,
                software_version=software_versions[0],
                _custom_field_data={"crash_counter": 5},
            ),
            Device.objects.create(
                name="Device 2",
                location=locations[0],
                rack=racks[0],
                device_type=devicetypes[0],
                role=deviceroles[0],
                platform=platforms[0],
                status=status_active,
                software_version=software_versions[0],
                _custom_field_data={"crash_counter": 10},
            ),
            Device.objects.create(
                name="Device 3",
                location=locations[0],
                rack=racks[0],
                device_type=devicetypes[0],
                role=deviceroles[0],
                platform=platforms[0],
                status=status_active,
                secrets_group=secrets_groups[0],
                _custom_field_data={"crash_counter": 15},
            ),
        )

        cls.relationships = (
            Relationship(
                label="BGP Router-ID",
                key="router_id",
                type=RelationshipTypeChoices.TYPE_ONE_TO_ONE,
                source_type=ContentType.objects.get_for_model(Device),
                source_label="BGP Router ID",
                destination_type=ContentType.objects.get_for_model(IPAddress),
                destination_label="Device using this as BGP router-ID",
            ),
        )
        for relationship in cls.relationships:
            relationship.validated_save()

        cls.ipaddr_status = Status.objects.get_for_model(IPAddress).first()
        cls.prefix_status = Status.objects.get_for_model(Prefix).first()
        namespace = Namespace.objects.first()
        Prefix.objects.create(prefix="1.1.1.1/24", namespace=namespace, status=cls.prefix_status)
        Prefix.objects.create(prefix="2.2.2.2/24", namespace=namespace, status=cls.prefix_status)
        Prefix.objects.create(prefix="3.3.3.3/24", namespace=namespace, status=cls.prefix_status)
        cls.ipaddresses = (
            IPAddress.objects.create(address="1.1.1.1/32", namespace=namespace, status=cls.ipaddr_status),
            IPAddress.objects.create(address="2.2.2.2/32", namespace=namespace, status=cls.ipaddr_status),
            IPAddress.objects.create(address="3.3.3.3/32", namespace=namespace, status=cls.ipaddr_status),
        )

        intf_status = Status.objects.get_for_model(Interface).first()
        intf_role = Role.objects.get_for_model(Interface).first()
        cls.interfaces = (
            Interface.objects.create(device=cls.devices[0], name="Interface A1", status=intf_status, role=intf_role),
            Interface.objects.create(device=cls.devices[0], name="Interface A2", status=intf_status),
            Interface.objects.create(device=cls.devices[0], name="Interface A3", status=intf_status, role=intf_role),
        )

        for device, ipaddress in zip(cls.devices, cls.ipaddresses, strict=False):
            RelationshipAssociation(
                relationship=cls.relationships[0], source=device, destination=ipaddress
            ).validated_save()

        powerports = (
            PowerPort.objects.create(device=cls.devices[0], name="Power Port 1"),
            PowerPort.objects.create(device=cls.devices[0], name="Power Port 2"),
            PowerPort.objects.create(device=cls.devices[0], name="Power Port 3"),
        )
        PowerOutlet.objects.create(device=cls.devices[0], name="Power Outlet A")

        powerpanel = PowerPanel.objects.create(location=locations[0], name="Power Panel 1")
        pf_status = Status.objects.get_for_model(PowerFeed).first()
        powerfeed = PowerFeed.objects.create(
            power_panel=powerpanel,
            name="Power Feed 1",
            status=pf_status,
            available_power=1000,
            phase=PowerFeedPhaseChoices.PHASE_3PHASE,
        )

        status_connected = Status.objects.get(name="Connected")

        Cable.objects.create(termination_a=powerports[0], termination_b=powerfeed, status=status_connected)

        poweroutlet = PowerOutlet.objects.create(device=cls.devices[1], name="Power Outlet 1")
        Cable.objects.create(termination_a=powerports[1], termination_b=poweroutlet, status=status_connected)

        cls.form_data = {
            "device_type": devicetypes[1].pk,
            "role": deviceroles[1].pk,
            "tenant": None,
            "platform": platforms[1].pk,
            "name": "Device X",
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX",
            "asset_tag": generate_random_device_asset_tag_of_specified_size(100),
            "location": locations[1].pk,
            "rack": racks[1].pk,
            "position": 1,
            "face": DeviceFaceChoices.FACE_FRONT,
            "status": statuses[1].pk,
            "primary_ip4": None,
            "primary_ip6": None,
            "clusters": [cluster.pk],
            "secrets_group": secrets_groups[1].pk,
            "virtual_chassis": None,
            "vc_position": None,
            "vc_priority": None,
            "comments": "A new device",
            "tags": [t.pk for t in Tag.objects.get_for_model(Device)],
            "local_config_context_data": None,
            "cf_crash_counter": -1,
            "cr_router_id__destination": None,
            "software_version": software_versions[1].pk,
            "software_image_files": [f.pk for f in valid_software_image_files],
        }

        cls.bulk_edit_data = {
            "device_type": devicetypes[1].pk,
            "role": deviceroles[1].pk,
            "tenant": None,
            "platform": platforms[1].pk,
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX",
            "status": statuses[2].pk,
            "location": locations[1].pk,
            "rack": racks[1].pk,
            "add_clusters": [cluster.pk],
            "comments": "An older device",
            "position": None,
            "face": DeviceFaceChoices.FACE_FRONT,
            "secrets_group": secrets_groups[1].pk,
            "software_version": software_versions[1].pk,
            "controller_managed_device_group": ControllerManagedDeviceGroup.objects.first().pk,
        }

    def test_primary_ip_queries_do_not_grow_with_device_count(self):
        """Rendering the default primary IP column must not add queries per device."""
        self.add_permissions("dcim.view_device")
        namespace = self.ipaddresses[0].parent.namespace
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=self.prefix_status)
        for index, (device, ipaddress) in enumerate(zip(self.devices, self.ipaddresses, strict=False), start=1):
            interface = Interface.objects.create(
                device=device,
                name="Loopback0",
                type=InterfaceTypeChoices.TYPE_VIRTUAL,
                status=self.interfaces[0].status,
            )
            device.primary_ip4 = ipaddress
            device.primary_ip6 = IPAddress.objects.create(
                address=f"2001:db8::{index}/128", namespace=namespace, status=self.ipaddr_status
            )
            interface.ip_addresses.add(device.primary_ip4, device.primary_ip6)
            device.validated_save()

        url = self._get_url("list")
        for prefer_ipv4 in (True, False):
            with self.subTest(prefer_ipv4=prefer_ipv4), override_config(PREFER_IPV4=prefer_ipv4):
                # Warm shared caches before comparing fully rendered HTMX requests.
                self.client.get(url, {"per_page": 1}, headers={"HX-Request": "true"})
                query_counts = []
                for count in range(1, len(self.devices) + 1):
                    with CaptureQueriesContext(connection) as queries:
                        response = self.client.get(url, {"per_page": count}, headers={"HX-Request": "true"})
                    query_counts.append(len(queries))
                    self.assertHttpStatus(response, 200)
                    self.assertTemplateUsed(response, "components/htmx/list_view_table.html")
                    self.assertEqual(len(response.context["table"].page), count)
                    for row in response.context["table"].page.object_list:
                        address = row.record.primary_ip
                        self.assertContains(
                            response, f'<a href="{address.get_absolute_url()}">{address}</a>', html=True
                        )

                self.assertEqual(max(query_counts), min(query_counts), msg=query_counts)

    def _build_device_bay_chain(self, parent_count):
        """Create a parent->child DeviceBay chain and return (devices, bays)."""
        device_type = DeviceType.objects.create(
            model=f"Breadcrumb Chain Type {parent_count}",
            manufacturer=Manufacturer.objects.first(),
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD,
            u_height=0,
        )
        status = Status.objects.get_for_model(Device).first()
        role = Role.objects.get_for_model(Device).first()
        location = Location.objects.first()

        devices = [
            Device.objects.create(
                name=f"breadcrumb-chain-device-{parent_count}-{idx}",
                device_type=device_type,
                location=location,
                status=status,
                role=role,
            )
            for idx in range(parent_count + 1)
        ]

        bays = []
        for idx in range(parent_count):
            bays.append(
                DeviceBay.objects.create(
                    name=f"breadcrumb-chain-bay-{parent_count}-{idx}",
                    device=devices[idx],
                    installed_device=devices[idx + 1],
                )
            )

        return devices, bays

    def test_get_breadcrumb_objects_no_parent_returns_empty_list(self):
        device = Device.objects.first()

        breadcrumb_objects = DeviceUIViewSet.DeviceFieldsPanel._get_breadcrumb_objects(device)

        self.assertEqual(breadcrumb_objects, [])

    def test_get_breadcrumb_objects_at_depth_limit_returns_full_breadcrumb(self):
        parent_count = DEVICE_RECURSION_DEPTH_LIMIT
        devices, bays = self._build_device_bay_chain(parent_count=parent_count)
        leaf = devices[-1]

        breadcrumb_objects = DeviceUIViewSet.DeviceFieldsPanel._get_breadcrumb_objects(leaf)
        expected_objects = []
        for idx in range(parent_count):
            expected_objects.extend([devices[idx], bays[idx]])

        self.assertEqual(breadcrumb_objects, expected_objects)

    def test_get_breadcrumb_objects_over_depth_limit_truncates(self):
        parent_count = DEVICE_RECURSION_DEPTH_LIMIT + 1
        devices, bays = self._build_device_bay_chain(parent_count=parent_count)
        leaf = devices[-1]

        breadcrumb_objects = DeviceUIViewSet.DeviceFieldsPanel._get_breadcrumb_objects(leaf)

        # Multiply by 2 because both device and bay are included in the breadcrumb.
        self.assertEqual(len(breadcrumb_objects), DEVICE_RECURSION_DEPTH_LIMIT * 2)

        # Verify the top-most device is not in the truncated chain
        self.assertNotIn(devices[0], breadcrumb_objects)
        self.assertNotIn(bays[0], breadcrumb_objects)

        # Verify immediate parent device and bay are the last two breadcrumb elements.
        self.assertEqual(breadcrumb_objects[-2], devices[-2])
        self.assertEqual(breadcrumb_objects[-1], bays[-1])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_vdc_panel_includes_add_vdc_btn(self):
        """Assert Add Virtual device Contexts button is in Device detail view: Issue from #6348"""
        device = Device.objects.first()
        self.add_permissions("dcim.add_virtualdevicecontext")
        url = reverse("dcim:device", kwargs={"pk": device.pk})
        response = self.client.get(url)
        response_body = extract_page_body(response.content.decode(response.charset))

        add_vdc_url = reverse("dcim:virtualdevicecontext_add")
        return_url = device.get_absolute_url()
        expected_add_vdc_button_html = f"""
        <a href="{add_vdc_url}?device={device.id}&amp;return_url={return_url}" class="btn btn-primary btn-sm">
            <span class="mdi mdi-plus-thick" aria-hidden="true"></span> Add virtual device context
        </a>
        """
        self.assertInHTML(expected_add_vdc_button_html, response_body)
        self.assertIn("Add virtual device context", response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_embedded_action_button_icons_are_aria_hidden(self):
        """Check that the embedded action icons are `aria-hidden`, so each button's accessible name is its label."""
        self.add_permissions("dcim.add_device", "tenancy.add_tenant")
        response = self.client.get(reverse("dcim:device_add"))
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertInHTML(
            '<span class="mdi mdi-plus-thick" aria-hidden="true"></span>'
            '<span class="visually-hidden">Add a new tenant</span>',
            content,
        )
        self.assertInHTML(
            '<span class="mdi mdi-filter" aria-hidden="true"></span>'
            '<span class="visually-hidden">Search tenants</span>',
            content,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_detail_with_parent_bay(self):
        parent_device = Device.objects.first()
        parent_device.subdevice_role = "parent"
        parent_device.validated_save()
        child_device = Device.objects.last()
        child_device.location = parent_device.location
        child_device.subdevice_role = "child"
        child_device.validated_save()
        device_bay = DeviceBay.objects.create(
            name="test device bay", device=parent_device, installed_device=child_device
        )

        url = reverse("dcim:device", kwargs={"pk": child_device.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(parent_device.display, response_body)
        self.assertInHTML(str(device_bay), response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_detail_view_handles_parent_bay_loop(self):
        """Ensure the device detail view does not hang on parent bay loops."""

        def alarm_handler(_signum, _frame):
            raise AssertionError("Timed out rendering device detail view")

        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(
            model="Device Type Loop Guard",
            manufacturer=manufacturer,
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT_CHILD,
            u_height=0,
        )
        status = Status.objects.get_for_model(Device).first()
        role = Role.objects.get_for_model(Device).first()
        location = Location.objects.first()

        device = Device.objects.create(
            name="LoopDevice",
            device_type=device_type,
            location=location,
            status=status,
            role=role,
        )
        device_bay = DeviceBay.objects.create(device=device, name="Bay1")

        # Bypass validation to create a loop in the database
        DeviceBay.objects.filter(pk=device_bay.pk).update(installed_device=device)

        previous_handler = signal.signal(signal.SIGALRM, alarm_handler)
        try:
            signal.alarm(10)
            url = reverse("dcim:device", kwargs={"pk": device.pk})
            response = self.client.get(url)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)

        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_detail_with_rack(self):
        device = Device.objects.filter(device_type__u_height__gt=0).first()
        self.assertIsNotNone(device)
        device.rack = Rack.objects.filter(u_height__gt=device.device_type.u_height).first()
        self.assertIsNotNone(device.rack)
        device.position = 1
        device.face = "front"
        device.validated_save()
        url = reverse("dcim:device", kwargs={"pk": device.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(f"U{device.position} / {device.get_face_display()}", response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_modulebays(self):
        device = Device.objects.filter(module_bays__isnull=True).first()
        mtype = ModuleType.objects.create(manufacturer=device.device_type.manufacturer, model="DUMMY VENDOR")
        module = Module.objects.create(module_type=mtype, status=Status.objects.get(name="Active"))

        # Module Bays installed in root device
        nested_parent_bay = ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 1")
        ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 2")
        ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 3")

        # Module that's installed in an existing module bay in the root device
        ModuleBay.objects.create(parent_module=module, name="Test View Nested Module Bay 1")
        module.parent_module_bay = nested_parent_bay
        module.validated_save()

        url = reverse("dcim:device_modulebays", kwargs={"pk": device.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

        # Custom badge - module count / module-bay count
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML("1/4", response_body)

        # Only the device's top-level bays render initially; nested bays load on demand via HTMX.
        self.assertIn("Test View Module Bay 1", response_body)
        self.assertNotIn("Test View Nested Module Bay 1", response_body)
        # The bay with an installed module exposes an expand button targeting the `children` action.
        children_url = reverse("dcim:modulebay_nestedbays", kwargs={"pk": nested_parent_bay.pk})
        self.assertIn(children_url, response_body)

        # The panel header badge reports the full count of module bays at all levels (4), not just the
        # three top-level rows rendered before expansion.
        self.assertRegex(response_body, r'badge bg-(?:primary|secondary)">\s*4\s*<')

        # The `children` action returns the nested module bay(s) of the bay's installed module.
        children_response = self.client.get(children_url)
        self.assertHttpStatus(children_response, 200)
        children_body = extract_page_body(children_response.content.decode(children_response.charset))
        self.assertIn("Test View Nested Module Bay 1", children_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_devicemodulebaystablepanel_expanded_module_bay_traversal_method(self):
        device = Device.objects.filter(module_bays__isnull=True).first()
        mtype = ModuleType.objects.create(manufacturer=device.device_type.manufacturer, model="EXPAND VENDOR")
        module = Module.objects.create(module_type=mtype, status=Status.objects.get(name="Active"))

        root1 = ModuleBay.objects.create(parent_device=device, name="Expand Root Bay 1")
        root2 = ModuleBay.objects.create(parent_device=device, name="Expand Root Bay 2")
        nested1 = ModuleBay.objects.create(parent_module=module, name="Expand Nested Bay 1")
        module.parent_module_bay = root1
        module.validated_save()

        panel = DeviceUIViewSet.DeviceModuleBaysTablePanel(weight=100, table_class=DeviceModuleBayTable)
        request = RequestFactory().get(reverse("dcim:device_modulebays", kwargs={"pk": device.pk}))
        request.user = self.user

        ordered_pks, depth_by_pk = panel._expanded_module_bay_traversal(device, request)

        self.assertIsInstance(depth_by_pk, dict)
        self.assertEqual(ordered_pks, [root1.pk, nested1.pk, root2.pk])
        self.assertEqual(depth_by_pk, {root1.pk: 0, nested1.pk: 1, root2.pk: 0})

        cache_attr = f"_expanded_module_bay_traversal_{device.pk}"
        self.assertEqual(getattr(request, cache_attr), (ordered_pks, depth_by_pk))

        with CaptureQueriesContext(connection) as ctx:
            cached_ordered_pks, cached_depth_by_pk = panel._expanded_module_bay_traversal(device, request)
        self.assertIs(cached_ordered_pks, ordered_pks)
        self.assertIs(cached_depth_by_pk, depth_by_pk)
        self.assertEqual(len(ctx.captured_queries), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_modulebays_expand_all(self):
        device = Device.objects.filter(module_bays__isnull=True).first()
        mtype = ModuleType.objects.create(manufacturer=device.device_type.manufacturer, model="EXPAND VENDOR")
        module = Module.objects.create(module_type=mtype, status=Status.objects.get(name="Active"))

        # Two root bays; the first has an installed module containing a nested bay.
        # Pre-order (depth-first) traversal is therefore: Root 1, Nested 1, Root 2.
        root1 = ModuleBay.objects.create(parent_device=device, name="Expand Root Bay 1")
        ModuleBay.objects.create(parent_device=device, name="Expand Root Bay 2")
        ModuleBay.objects.create(parent_module=module, name="Expand Nested Bay 1")
        module.parent_module_bay = root1
        module.validated_save()

        url = reverse("dcim:device_modulebays", kwargs={"pk": device.pk})

        with self.subTest("Collapsed (default) view shows only root bays and an Expand All control"):
            response = self.client.get(url)
            body = extract_page_body(response.content.decode(response.charset))
            self.assertIn("Expand Root Bay 1", body)
            self.assertIn("Expand Root Bay 2", body)
            self.assertNotIn("Expand Nested Bay 1", body)
            self.assertIn("Expand All", body)
            # The toggle must target the module-bays distinct-view URL (the tab's panels only render
            # when the request path matches it) and swap just this panel component in place.
            self.assertIn(f'hx-get="{url}?expand_all=true"', body)
            self.assertRegex(body, r'hx-select="#component-[^"]+"')

        with self.subTest("Expand all paginates the flattened tree depth-first"):
            # per_page=2 -> page 1 is the first root and its descendant, before the second root.
            response = self.client.get(url, {"expand_all": "true", "per_page": 2})
            page1_body = extract_page_body(response.content.decode(response.charset))
            self.assertIn("Expand Root Bay 1", page1_body)
            self.assertIn("Expand Nested Bay 1", page1_body)
            self.assertNotIn("Expand Root Bay 2", page1_body)
            self.assertIn("Collapse All", page1_body)

            # Page 2 continues the traversal with the next root.
            response = self.client.get(url, {"expand_all": "true", "per_page": 2, "page": 2})
            page2_body = extract_page_body(response.content.decode(response.charset))
            self.assertIn("Expand Root Bay 2", page2_body)
            self.assertNotIn("Expand Nested Bay 1", page2_body)

            # With page size set to 2, the first page should display a root + 1 level of nesting.
            #   Page 2 should contain no nesting as only a single root device is left
            self.assertEqual(page1_body.count('class="nb-subtree"'), 1)
            self.assertEqual(page2_body.count('class="nb-subtree"'), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_consoleports(self):
        device = Device.objects.first()

        ConsolePort.objects.create(device=device, name="Console Port 1")
        ConsolePort.objects.create(device=device, name="Console Port 2")
        ConsolePort.objects.create(device=device, name="Console Port 3")

        url = reverse("dcim:device_consoleports", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_consoleserverports(self):
        device = Device.objects.first()

        ConsoleServerPort.objects.create(device=device, name="Console Server Port 1")
        ConsoleServerPort.objects.create(device=device, name="Console Server Port 2")
        ConsoleServerPort.objects.create(device=device, name="Console Server Port 3")

        url = reverse("dcim:device_consoleserverports", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_powerports(self):
        device = self.devices[0]

        url = reverse("dcim:device_powerports", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_poweroutlets(self):
        device = Device.objects.first()

        PowerOutlet.objects.create(device=device, name="Power Outlet 1")
        PowerOutlet.objects.create(device=device, name="Power Outlet 2")
        PowerOutlet.objects.create(device=device, name="Power Outlet 3")

        url = reverse("dcim:device_poweroutlets", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_interfaces(self):
        device = Device.objects.filter(interfaces__isnull=False).first()
        self.add_permissions("ipam.add_ipaddress", "dcim.change_interface")

        url = reverse("dcim:device_interfaces", kwargs={"pk": device.pk})
        response = self.client.get(url)
        # Assert that "Add IP address" appears for each of the three interfaces
        self.assertBodyContains(response, "Add IP address", count=3)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_component_tab_action_return_url(self):
        """Edit/delete actions in a device component tab return to the tab's path-based URL, not a legacy `?tab=` URL (#9115)."""
        device = self.devices[0]
        self.add_permissions(
            "dcim.change_interface",
            "dcim.delete_interface",
            "dcim.change_powerport",
            "dcim.delete_powerport",
        )
        device_url = device.get_absolute_url()

        with self.subTest("interfaces tab"):
            response = self.client.get(reverse("dcim:device_interfaces", kwargs={"pk": device.pk}))
            body = extract_page_body(response.content.decode(response.charset))
            self.assertIn(f"return_url={device_url}interfaces/", body)
            self.assertNotIn(f"return_url={device_url}?tab=interfaces", body)

        with self.subTest("power-ports tab where tab_id differs from url_path"):
            response = self.client.get(reverse("dcim:device_powerports", kwargs={"pk": device.pk}))
            body = extract_page_body(response.content.decode(response.charset))
            self.assertIn(f"return_url={device_url}power-ports/", body)
            self.assertNotIn(f"return_url={device_url}?tab=power_ports", body)

    def test_device_interface_assign_ipaddress(self):
        device = Device.objects.first()
        self.add_permissions(
            "ipam.add_ipaddress",
            "extras.view_status",
            "ipam.view_namespace",
            "dcim.view_device",
            "dcim.view_interface",
        )
        device_list_url = reverse("dcim:device_interfaces", args=(device.pk,))
        namespace = Namespace.objects.first()
        ipaddresses = [str(ipadress) for ipadress in IPAddress.objects.values_list("pk", flat=True)[:3]]
        add_new_ip_form_data = {
            "namespace": namespace.pk,
            "address": "1.1.1.7/24",
            "tenant": None,
            "status": Status.objects.get_for_model(IPAddress).first().pk,
            "type": IPAddressTypeChoices.TYPE_DHCP,
            "role": None,
            "nat_inside": None,
            "dns_name": None,
            "description": None,
            "tags": [],
            "interface": self.interfaces[0].id,
        }
        add_new_ip_request = {
            "path": reverse("ipam:ipaddress_add") + f"?interface={self.interfaces[0].id}&return_url={device_list_url}",
            "data": post_data(add_new_ip_form_data),
        }
        assign_ip_form_data = {"pk": ipaddresses}
        assign_ip_request = {
            "path": reverse("ipam:ipaddress_assign")
            + f"?interface={self.interfaces[1].id}&return_url={device_list_url}",
            "data": post_data(assign_ip_form_data),
        }

        with self.subTest("Assert Cannot assign IPAddress('Add New') without permission"):
            # Assert Add new IPAddress
            response = self.client.post(**add_new_ip_request, follow=True)
            self.assertBodyContains(response, f"Interface with id &quot;{self.interfaces[0].pk}&quot; not found")
            self.interfaces[0].refresh_from_db()
            self.assertEqual(self.interfaces[0].ip_addresses.all().count(), 0)

        with self.subTest("Assert Cannot assign IPAddress(Existing IP) without permission"):
            # Assert Assign Existing IPAddress
            response = self.client.post(**assign_ip_request, follow=True)
            self.assertBodyContains(response, f"Interface with id &quot;{self.interfaces[1].pk}&quot; not found")
            self.interfaces[1].refresh_from_db()
            self.assertEqual(self.interfaces[1].ip_addresses.all().count(), 0)

        self.add_permissions("dcim.change_interface", "ipam.view_ipaddress")

        with self.subTest("Assert Create and Assign IPAddress"):
            self.assertHttpStatus(self.client.post(**add_new_ip_request), 302)
            self.interfaces[0].refresh_from_db()
            self.assertEqual(
                str(self.interfaces[0].ip_addresses.all().first().address),
                add_new_ip_form_data["address"],
            )

        with self.subTest("Assert Assign IPAddress"):
            response = self.client.post(**assign_ip_request)
            self.assertHttpStatus(response, 302)
            self.interfaces[1].refresh_from_db()
            self.assertEqual(self.interfaces[1].ip_addresses.count(), 3)
            interface_ips = [str(ip) for ip in self.interfaces[1].ip_addresses.values_list("pk", flat=True)]
            self.assertEqual(
                sorted(ipaddresses),
                sorted(interface_ips),
            )

        with self.subTest("Assert Assigning IPAddress Without Selecting Any IPAddress Raises Exception"):
            assign_ip_form_data["pk"] = []
            assign_ip_request = {
                "path": reverse("ipam:ipaddress_assign")
                + f"?interface={self.interfaces[1].id}&return_url={device_list_url}",
                "data": post_data(assign_ip_form_data),
            }
            response = self.client.post(**assign_ip_request, follow=True)
            self.assertBodyContains(response, "Please select at least one IP Address from the table.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_rearports(self):
        device = Device.objects.first()

        RearPort.objects.create(device=device, name="Rear Port 1")
        RearPort.objects.create(device=device, name="Rear Port 2")
        RearPort.objects.create(device=device, name="Rear Port 3")

        url = reverse("dcim:device_rearports", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_frontports(self):
        device = Device.objects.first()
        rear_ports = (
            RearPort.objects.create(device=device, name="Rear Port 1"),
            RearPort.objects.create(device=device, name="Rear Port 2"),
            RearPort.objects.create(device=device, name="Rear Port 3"),
        )

        FrontPort.objects.create(
            device=device,
            name="Front Port 1",
            rear_port=rear_ports[0],
            rear_port_position=1,
        )
        FrontPort.objects.create(
            device=device,
            name="Front Port 2",
            rear_port=rear_ports[1],
            rear_port_position=1,
        )
        FrontPort.objects.create(
            device=device,
            name="Front Port 3",
            rear_port=rear_ports[2],
            rear_port_position=1,
        )

        url = reverse("dcim:device_frontports", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_devicebays(self):
        device = Device.objects.first()

        # Device Bay 1 was already created in setUpTestData()
        DeviceBay.objects.create(device=device, name="Device Bay 2")
        DeviceBay.objects.create(device=device, name="Device Bay 3")

        url = reverse("dcim:device_devicebays", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_inventory(self):
        device = Device.objects.first()

        InventoryItem.objects.create(device=device, name="Inventory Item 1")
        InventoryItem.objects.create(device=device, name="Inventory Item 2")
        InventoryItem.objects.create(device=device, name="Inventory Item 3")

        url = reverse("dcim:device_inventory", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_wireless(self):
        self.add_permissions("dcim.view_controllermanageddevicegroup")
        device = Device.objects.first()
        device.controller_managed_device_group = ControllerManagedDeviceGroup.objects.first()
        device.validated_save()
        device.controller_managed_device_group.capabilities = ["wireless"]
        device.controller_managed_device_group.validated_save()

        url = reverse("dcim:device_wireless", kwargs={"pk": device.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_vpnendpoints(self):
        self.add_permissions("vpn.view_vpntunnelendpoint")
        device = Device.objects.first()

        url = reverse("dcim:device_vpnendpoints", kwargs={"pk": device.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_napalm_tabs(self):
        self.add_permissions("dcim.napalm_read_device")
        device = Device.objects.first()
        # TODO set NAPALM args, mock NAPALM APIs?

        url = reverse("dcim:device_status", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)
        url = reverse("dcim:device_lldp_neighbors", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)
        url = reverse("dcim:device_config", kwargs={"pk": device.pk})
        self.assertHttpStatus(self.client.get(url), 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_lldp_neighbors_queries_do_not_grow_with_cabled_interfaces(self):
        """The LLDP neighbors tab should not query each cabled interface's connected endpoint separately,
        whether the endpoint is an interface on a virtual chassis member or a circuit termination."""
        self.add_permissions("dcim.napalm_read_device")
        device, peer = self.devices[2], self.devices[1]
        virtual_chassis = VirtualChassis.objects.create(name="LLDP Peer Stack", master=peer)
        Device.objects.filter(pk=peer.pk).update(virtual_chassis=virtual_chassis, vc_position=1)
        provider = Provider.objects.create(name="LLDP Provider")
        circuit_type = CircuitType.objects.create(name="LLDP Circuit Type")
        circuit_status = Status.objects.get_for_model(Circuit).first()
        interface_status = self.interfaces[0].status
        cable_status = Status.objects.get(name="Connected")
        url = reverse("dcim:device_lldp_neighbors", kwargs={"pk": device.pk})

        def create_interface(parent, name):
            return Interface.objects.create(
                device=parent, name=name, type=InterfaceTypeChoices.TYPE_1GE_FIXED, status=interface_status
            )

        query_counts = []
        for i in range(1, 4):
            Cable.objects.create(
                termination_a=create_interface(device, f"LLDP {i}"),
                termination_b=create_interface(peer, f"LLDP Peer {i}"),
                status=cable_status,
            )
            circuit = Circuit.objects.create(
                provider=provider, circuit_type=circuit_type, cid=f"LLDP Circuit {i}", status=circuit_status
            )
            Cable.objects.create(
                termination_a=create_interface(device, f"LLDP Circuit {i}"),
                termination_b=CircuitTermination.objects.create(
                    circuit=circuit, term_side=CircuitTerminationSideChoices.SIDE_A, location=device.location
                ),
                status=cable_status,
            )
            # Warm shared caches before counting.
            self.client.get(url)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertHttpStatus(response, 200)
            self.assertContains(response, f"LLDP Peer {i}")
            self.assertContains(response, 'data-chassis="LLDP Peer Stack"', count=i)
            self.assertContains(response, f"LLDP Provider LLDP Circuit {i}")
            query_counts.append(len(queries))

        self.assertEqual(max(query_counts), min(query_counts), msg=query_counts)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_device_primary_ips(self):
        """Test assigning a primary IP to a device."""
        self.add_permissions("dcim.change_device")

        # Create an interface and assign an IP to it.
        device = Device.objects.filter(interfaces__isnull=False).first()
        interface = device.interfaces.first()
        namespace = Namespace.objects.first()
        Prefix.objects.create(prefix="1.2.3.0/24", namespace=namespace, status=self.prefix_status)
        ip_address = IPAddress.objects.create(address="1.2.3.4/32", namespace=namespace, status=self.ipaddr_status)
        interface.ip_addresses.add(ip_address)

        # Dupe the form data and populated primary_ip4 w/ ip_address
        form_data = self.form_data.copy()
        form_data["primary_ip4"] = ip_address.pk
        # Assert that update succeeds.
        request = {
            "path": self._get_url("edit", device),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertInstanceEqual(self._get_queryset().order_by("last_updated").last(), form_data)

    def test_device_primary_ip_choices_exclude_ips_without_view_permission(self):
        """Only viewable interface and NAT IPs are offered as primary IP choices."""
        device = Device.objects.filter(interfaces__isnull=False).first()
        interface = device.interfaces.first()
        namespace = Namespace.objects.create(name="Primary IP Permissions Namespace")
        Prefix.objects.create(prefix="10.0.0.0/24", namespace=namespace, status=self.prefix_status)
        Prefix.objects.create(prefix="2001:db8::/64", namespace=namespace, status=self.prefix_status)
        visible_ip4, hidden_ip4, visible_ip6, hidden_ip6 = (
            IPAddress.objects.create(address=address, namespace=namespace, status=self.ipaddr_status)
            for address in ("10.0.0.1/24", "10.0.0.2/24", "2001:db8::1/64", "2001:db8::2/64")
        )
        interface.add_ip_addresses([visible_ip4, hidden_ip4, visible_ip6, hidden_ip6])
        visible_nat = IPAddress.objects.create(
            address="10.0.0.3/24", namespace=namespace, status=self.ipaddr_status, nat_inside=hidden_ip4
        )
        hidden_nat = IPAddress.objects.create(
            address="10.0.0.4/24", namespace=namespace, status=self.ipaddr_status, nat_inside=visible_ip4
        )
        self.add_permissions("dcim.change_device")
        self.add_permissions(
            "ipam.view_ipaddress",
            constraints={"pk__in": [str(ip.pk) for ip in (visible_ip4, visible_ip6, visible_nat)]},
        )

        response = self.client.get(self._get_url("edit", device))
        for ip in (visible_ip4, visible_ip6, visible_nat):
            self.assertBodyContains(response, f'value="{ip.pk}"')
        body = extract_page_body(response.content.decode(response.charset))
        for ip in (hidden_ip4, hidden_ip6, hidden_nat):
            self.assertNotIn(str(ip.pk), body)
            self.assertNotIn(str(ip.address), body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_local_config_context_schema_validation_pass(self):
        """
        Given a config context schema
        And a device with local context that conforms to that schema
        Assert that the local context passes schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1",
            data_schema={"type": "object", "properties": {"foo": {"type": "string"}}},
        )
        self.add_permissions("dcim.add_device")

        form_data = self.form_data.copy()
        form_data["local_config_context_schema"] = schema.pk
        form_data["local_config_context_data"] = '{"foo": "bar"}'

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(
            self._get_queryset().get(name="Device X").local_config_context_schema.pk,
            schema.pk,
        )

        url = reverse("dcim:device_configcontext", kwargs={"pk": self._get_queryset().get(name="Device X").pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("foo", response_body)
        self.assertIn("bar", response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_local_config_context_schema_validation_fails(self):
        """
        Given a config context schema
        And a device with local context that *does not* conform to that schema
        Assert that the local context fails schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1",
            data_schema={"type": "object", "properties": {"foo": {"type": "integer"}}},
        )
        self.add_permissions("dcim.add_device")

        form_data = self.form_data.copy()
        form_data["local_config_context_schema"] = schema.pk
        form_data["local_config_context_data"] = '{"foo": "bar"}'

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 200)
        self.assertEqual(self._get_queryset().filter(name="Device X").count(), 0)


class ModuleTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Module
    custom_action_required_permissions = {
        "dcim:module_consoleports": ["dcim.view_module", "dcim.view_consoleport"],
        "dcim:module_consoleserverports": ["dcim.view_module", "dcim.view_consoleserverport"],
        "dcim:module_powerports": ["dcim.view_module", "dcim.view_powerport"],
        "dcim:module_poweroutlets": ["dcim.view_module", "dcim.view_poweroutlet"],
        "dcim:module_interfaces": ["dcim.view_module", "dcim.view_interface"],
        "dcim:module_rearports": ["dcim.view_module", "dcim.view_rearport"],
        "dcim:module_frontports": ["dcim.view_module", "dcim.view_frontport"],
        "dcim:module_modulebays": ["dcim.view_module", "dcim.view_modulebay"],
    }

    @classmethod
    def setUpTestData(cls):
        Module.objects.all().delete()
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]
        manufacturer = Manufacturer.objects.first()

        moduletypes = (
            ModuleType.objects.create(model="Module Type 1", manufacturer=manufacturer),
            ModuleType.objects.create(model="Module Type 2", manufacturer=manufacturer),
        )
        create_test_module_type_component_templates(moduletypes[0])

        moduleroles = Role.objects.get_for_model(Module)[:2]

        statuses = Status.objects.get_for_model(Module)
        status_active = statuses[0]

        cls.custom_fields = (
            CustomField.objects.create(
                type=CustomFieldTypeChoices.TYPE_INTEGER,
                label="Crash Counter",
                default=0,
            ),
        )
        cls.custom_fields[0].content_types.set([ContentType.objects.get_for_model(Module)])

        modules = (
            Module.objects.create(
                location=locations[0],
                module_type=moduletypes[0],
                role=moduleroles[0],
                status=status_active,
                _custom_field_data={"crash_counter": 5},
            ),
            Module.objects.create(
                location=locations[0],
                module_type=moduletypes[0],
                role=moduleroles[0],
                status=status_active,
                _custom_field_data={"crash_counter": 10},
            ),
            Module.objects.create(
                location=locations[0],
                module_type=moduletypes[0],
                role=moduleroles[0],
                status=status_active,
                _custom_field_data={"crash_counter": 15},
            ),
        )

        cls.relationships = (
            Relationship(
                label="BGP Router-ID",
                key="router_id",
                type=RelationshipTypeChoices.TYPE_ONE_TO_ONE,
                source_type=ContentType.objects.get_for_model(Module),
                source_label="BGP Router ID",
                destination_type=ContentType.objects.get_for_model(IPAddress),
                destination_label="Module using this as BGP router-ID",
            ),
        )
        for relationship in cls.relationships:
            relationship.validated_save()

        cls.ipaddr_status = Status.objects.get_for_model(IPAddress).first()
        cls.prefix_status = Status.objects.get_for_model(Prefix).first()
        namespace = Namespace.objects.first()
        Prefix.objects.create(prefix="1.1.1.1/24", namespace=namespace, status=cls.prefix_status)
        Prefix.objects.create(prefix="2.2.2.2/24", namespace=namespace, status=cls.prefix_status)
        Prefix.objects.create(prefix="3.3.3.3/24", namespace=namespace, status=cls.prefix_status)
        ipaddresses = (
            IPAddress.objects.create(address="1.1.1.1/32", namespace=namespace, status=cls.ipaddr_status),
            IPAddress.objects.create(address="2.2.2.2/32", namespace=namespace, status=cls.ipaddr_status),
            IPAddress.objects.create(address="3.3.3.3/32", namespace=namespace, status=cls.ipaddr_status),
        )

        intf_status = Status.objects.get_for_model(Interface).first()
        intf_role = Role.objects.get_for_model(Interface).first()
        cls.interfaces = (
            Interface.objects.create(module=modules[0], name="Interface A1", status=intf_status, role=intf_role),
            Interface.objects.create(module=modules[0], name="Interface A2", status=intf_status),
            Interface.objects.create(module=modules[0], name="Interface A3", status=intf_status, role=intf_role),
        )

        for module, ipaddress in zip(modules, ipaddresses, strict=False):
            RelationshipAssociation(
                relationship=cls.relationships[0], source=module, destination=ipaddress
            ).validated_save()

        cls.form_data = {
            "module_type": moduletypes[1].pk,
            "role": moduleroles[1].pk,
            "tenant": None,
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX",
            "asset_tag": generate_random_device_asset_tag_of_specified_size(100),
            "location": locations[1].pk,
            "status": statuses[1].pk,
            "tags": [t.pk for t in Tag.objects.get_for_model(Module)],
            "cf_crash_counter": -1,
            "cr_router_id__destination": None,
        }

        cls.bulk_edit_data = {
            "role": moduleroles[1].pk,
            "tenant": None,
            "status": statuses[2].pk,
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_module_interfaces(self):
        module = Module.objects.filter(interfaces__isnull=False).first()
        self.add_permissions("ipam.add_ipaddress", "dcim.change_interface")

        url = reverse("dcim:module_interfaces", kwargs={"pk": module.pk})
        response = self.client.get(url)
        # Assert that "Add IP address" appears for each of the module's interfaces
        self.assertBodyContains(response, "Add IP address", count=module.interfaces.count())

    def test_module_interface_assign_ipaddress(self):
        module = Module.objects.first()
        self.add_permissions(
            "ipam.add_ipaddress",
            "extras.view_status",
            "ipam.view_namespace",
            "dcim.view_module",
            "dcim.view_interface",
        )
        module_list_url = reverse("dcim:module_interfaces", args=(module.pk,))
        namespace = Namespace.objects.first()
        ipaddresses = [str(ipadress) for ipadress in IPAddress.objects.values_list("pk", flat=True)[:3]]
        add_new_ip_form_data = {
            "namespace": namespace.pk,
            "address": "1.1.1.7/24",
            "tenant": None,
            "status": Status.objects.get_for_model(IPAddress).first().pk,
            "type": IPAddressTypeChoices.TYPE_DHCP,
            "role": None,
            "nat_inside": None,
            "dns_name": None,
            "description": None,
            "tags": [],
            "interface": self.interfaces[0].id,
        }
        add_new_ip_request = {
            "path": reverse("ipam:ipaddress_add") + f"?interface={self.interfaces[0].id}&return_url={module_list_url}",
            "data": post_data(add_new_ip_form_data),
        }
        assign_ip_form_data = {"pk": ipaddresses}
        assign_ip_request = {
            "path": reverse("ipam:ipaddress_assign")
            + f"?interface={self.interfaces[1].id}&return_url={module_list_url}",
            "data": post_data(assign_ip_form_data),
        }

        with self.subTest("Assert Cannot assign IPAddress('Add New') without permission"):
            # Assert Add new IPAddress
            response = self.client.post(**add_new_ip_request, follow=True)
            self.assertBodyContains(response, f"Interface with id &quot;{self.interfaces[0].pk}&quot; not found")
            self.interfaces[0].refresh_from_db()
            self.assertEqual(self.interfaces[0].ip_addresses.all().count(), 0)

        with self.subTest("Assert Cannot assign IPAddress(Existing IP) without permission"):
            # Assert Assign Existing IPAddress
            response = self.client.post(**assign_ip_request, follow=True)
            self.assertBodyContains(response, f"Interface with id &quot;{self.interfaces[1].pk}&quot; not found")
            self.interfaces[1].refresh_from_db()
            self.assertEqual(self.interfaces[1].ip_addresses.all().count(), 0)

        self.add_permissions("dcim.change_interface", "ipam.view_ipaddress")

        with self.subTest("Assert Create and Assign IPAddress"):
            self.assertHttpStatus(self.client.post(**add_new_ip_request), 302)
            self.interfaces[0].refresh_from_db()
            self.assertEqual(
                str(self.interfaces[0].ip_addresses.all().first().address),
                add_new_ip_form_data["address"],
            )

        with self.subTest("Assert Assign IPAddress"):
            response = self.client.post(**assign_ip_request)
            self.assertHttpStatus(response, 302)
            self.interfaces[1].refresh_from_db()
            self.assertEqual(self.interfaces[1].ip_addresses.count(), 3)
            interface_ips = [str(ip) for ip in self.interfaces[1].ip_addresses.values_list("pk", flat=True)]
            self.assertEqual(
                sorted(ipaddresses),
                sorted(interface_ips),
            )

    def test_data_compliance_tab(self):
        """A Module with compliance results gets a Data Compliance tab that lists them, rather than the main tab content."""
        self.add_permissions("dcim.view_module", "data_validation.view_datacompliance")
        module = Module.objects.first()
        DataCompliance.objects.create(
            compliance_class_name="ModuleSerialRule",
            content_type=ContentType.objects.get_for_model(Module),
            object_id=module.pk,
            validated_object_str=str(module),
            validated_attribute="serial",
            message="Module serial is not compliant.",
            valid=False,
        )
        data_compliance_url = module.get_data_compliance_url()

        response = self.client.get(module.get_absolute_url())
        self.assertBodyContains(response, f'href="{data_compliance_url}"')
        self.assertBodyContains(response, "<td>Installed in</td>", html=True)

        response = self.client.get(data_compliance_url)
        self.assertBodyContains(response, "Module serial is not compliant.")
        # The main tab's attribute panel is not rendered on this tab
        self.assertNotContains(response, "<td>Installed in</td>", html=True)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_module_modulebays(self):
        status_active = Status.objects.get_for_model(Module).first()
        # The seeded modules get bays from their type's templates; this one's type has none, so it starts with no bays.
        module = Module.objects.create(
            module_type=ModuleType.objects.get(model="Module Type 2"),
            location=Module.objects.first().location,
            status=status_active,
        )

        # A bay on this module, containing a submodule that itself has a nested bay.
        bay = ModuleBay.objects.create(parent_module=module, name="Module View Bay A")
        ModuleBay.objects.create(parent_module=module, name="Module View Bay B")
        submodule = Module.objects.create(module_type=module.module_type, status=status_active, parent_module_bay=bay)
        ModuleBay.objects.create(parent_module=submodule, name="Module View Nested Bay")

        url = reverse("dcim:module_modulebays", kwargs={"pk": module.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))

        # Only the module's own bays render initially; nested bays load on demand via HTMX.
        self.assertIn("Module View Bay A", response_body)
        self.assertNotIn("Module View Nested Bay", response_body)
        # The bay with an installed submodule exposes an expand button targeting the `children` action.
        children_url = reverse("dcim:modulebay_nestedbays", kwargs={"pk": bay.pk})
        self.assertIn(children_url, response_body)

        # The `children` action returns the submodule's nested module bay.
        children_response = self.client.get(children_url)
        self.assertHttpStatus(children_response, 200)
        children_body = extract_page_body(children_response.content.decode(children_response.charset))
        self.assertIn("Module View Nested Bay", children_body)


class ConsolePortTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = ConsolePort
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")

        console_ports = (
            ConsolePort.objects.create(device=device, name="Console Port 1"),
            ConsolePort.objects.create(device=device, name="Console Port 2"),
            ConsolePort.objects.create(device=device, name="Console Port 3"),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = console_ports
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cabled_a = ConsolePort.objects.create(device=device, name="Console Port Cabled A")
        cabled_b = ConsolePort.objects.create(device=device, name="Console Port Cabled B")
        peer_a = ConsoleServerPort.objects.create(device=device, name="CSP Peer A")
        peer_b = ConsoleServerPort.objects.create(device=device, name="CSP Peer B")
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = console_ports[0]

        cls.form_data = {
            "device": device.pk,
            "name": "Console Port X",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
            "description": "A console port",
            "tags": sorted([t.pk for t in Tag.objects.get_for_model(ConsolePort)]),
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Console Port [4-6]",
            # Test that a label can be applied to each generated console ports
            "label_pattern": "Serial[3-5]",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
            "description": "A console port",
            "tags": sorted([t.pk for t in Tag.objects.get_for_model(ConsolePort)]),
        }

        cls.bulk_edit_data = {
            "type": ConsolePortTypeChoices.TYPE_RJ45,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "label": "new test label",
            "description": "new test description",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_multiple_objects_add_another(self):
        """With `_addanother`, a pattern-based create redirects back to the create form, keeping its query string."""
        self.add_permissions("dcim.add_consoleport")
        data = {**self.bulk_create_data, "_addanother": ""}
        url = f"{reverse('dcim:consoleport_add')}?device={data['device']}"
        response = self.client.post(url, data=post_data(data))
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, url)
        self.assertEqual(
            ConsolePort.objects.filter(
                device=data["device"], name__in=["Console Port 4", "Console Port 5", "Console Port 6"]
            ).count(),
            3,
        )

    def test_get_selected_objects_parents_name_empty(self):
        """Covers the empty-queryset branch (`return ""`) in get_selected_objects_parents_name."""
        viewset = ConsolePortUIViewSet()
        self.assertEqual(viewset.get_selected_objects_parents_name(ConsolePort.objects.none()), "")


class ConsoleServerPortTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = ConsoleServerPort
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")

        console_server_ports = (
            ConsoleServerPort.objects.create(device=device, name="Console Server Port 1"),
            ConsoleServerPort.objects.create(device=device, name="Console Server Port 2"),
            ConsoleServerPort.objects.create(device=device, name="Console Server Port 3"),
        )

        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = console_server_ports
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cabled_a = ConsoleServerPort.objects.create(device=device, name="Console Server Port Cabled A")
        cabled_b = ConsoleServerPort.objects.create(device=device, name="Console Server Port Cabled B")
        peer_a = ConsolePort.objects.create(device=device, name="CP Peer for CSP A")
        peer_b = ConsolePort.objects.create(device=device, name="CP Peer for CSP B")
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = console_server_ports[0]

        cls.form_data = {
            "device": device.pk,
            "name": "Console Server Port X",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
            "description": "A console server port",
            "tags": [t.pk for t in Tag.objects.get_for_model(ConsoleServerPort)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Console Server Port [4-6]",
            "type": ConsolePortTypeChoices.TYPE_RJ45,
            "description": "A console server port",
            "tags": [t.pk for t in Tag.objects.get_for_model(ConsoleServerPort)],
        }

        cls.bulk_edit_data = {
            "type": ConsolePortTypeChoices.TYPE_RJ11,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "label": "new test label",
            "description": "new test description",
        }


class PowerPortTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = PowerPort
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")

        power_ports = (
            PowerPort.objects.create(device=device, name="Power Port 1"),
            PowerPort.objects.create(device=device, name="Power Port 2"),
            PowerPort.objects.create(device=device, name="Power Port 3"),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = power_ports
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        peer_device = create_test_device("PP Peer Device")
        cabled_a = PowerPort.objects.create(device=device, name="Power Port Cabled A")
        cabled_b = PowerPort.objects.create(device=device, name="Power Port Cabled B")
        peer_pp_a = PowerPort.objects.create(device=peer_device, name="Upstream PP A")
        peer_pp_b = PowerPort.objects.create(device=peer_device, name="Upstream PP B")
        peer_a = PowerOutlet.objects.create(device=peer_device, name="Upstream Outlet A", power_port=peer_pp_a)
        peer_b = PowerOutlet.objects.create(device=peer_device, name="Upstream Outlet B", power_port=peer_pp_b)
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = power_ports[0]

        cls.form_data = {
            "device": device.pk,
            "name": "Power Port X",
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
            "power_factor": Decimal("0.95"),
            "description": "A power port",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerPort)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Power Port [4-6]",
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
            "power_factor": Decimal("0.95"),
            "description": "A power port",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerPort)],
        }

        cls.bulk_edit_data = {
            "type": PowerPortTypeChoices.TYPE_IEC_C14,
            "maximum_draw": 100,
            "allocated_draw": 50,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "power_factor": Decimal("0.95"),
            "label": "new test label",
            "description": "new test description",
        }


class PowerOutletTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = PowerOutlet
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        PowerOutlet.objects.all().delete()
        device = create_test_device("Device 1")

        powerports = (
            PowerPort.objects.create(device=device, name="Power Port 1"),
            PowerPort.objects.create(device=device, name="Power Port 2"),
        )

        poweroutlets = (
            PowerOutlet.objects.create(device=device, name="Power Outlet 1", power_port=powerports[0]),
            PowerOutlet.objects.create(device=device, name="Power Outlet 2", power_port=powerports[0]),
            PowerOutlet.objects.create(device=device, name="Power Outlet 3", power_port=powerports[0]),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = poweroutlets
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        peer_device = create_test_device("PO Peer Device")
        cabled_a = PowerOutlet.objects.create(device=device, name="Power Outlet Cabled A", power_port=powerports[0])
        cabled_b = PowerOutlet.objects.create(device=device, name="Power Outlet Cabled B", power_port=powerports[0])
        peer_a = PowerPort.objects.create(device=peer_device, name="Downstream PP A")
        peer_b = PowerPort.objects.create(device=peer_device, name="Downstream PP B")
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = poweroutlets[0]

        cls.form_data = {
            "device": device.pk,
            "name": "Power Outlet X",
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "power_port": powerports[1].pk,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
            "description": "A power outlet",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerOutlet)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Power Outlet [4-6]",
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "power_port": powerports[1].pk,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
            "description": "A power outlet",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerOutlet)],
        }

        cls.bulk_add_data = {
            "device": device.pk,
            "name_pattern": "Power Outlet [4-6]",
            "type": PowerOutletTypeChoices.TYPE_IEC_C13,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
            "description": "A power outlet",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerOutlet)],
        }

        cls.bulk_edit_data = {
            "type": PowerOutletTypeChoices.TYPE_IEC_C15,
            "power_port": powerports[1].pk,
            "feed_leg": PowerOutletFeedLegChoices.FEED_LEG_B,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device_type": getattr(getattr(test_instance, "device_type", None), "pk", None),
            "module_type": getattr(getattr(test_instance, "module_type", None), "pk", None),
            "power_port": getattr(test_instance.power_port, "pk", None),  # power_port must match parent device/module
            "label": "new test label",
            "description": "new test description",
        }


class InterfaceTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = Interface
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        Interface.objects.all().delete()
        device = create_test_device("Device 1")
        vrfs = list(VRF.objects.all()[:3])
        for vrf in vrfs:
            vrf.add_device(device)

        statuses = Status.objects.get_for_model(Interface)
        status_active = statuses[0]
        role = Role.objects.get_for_model(Interface).first()
        interfaces = (
            Interface.objects.create(
                device=device,
                name="Interface A1",
                status=status_active,
                role=role,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            ),
            Interface.objects.create(
                device=device,
                name="Interface A2",
                status=status_active,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            ),
            Interface.objects.create(
                device=device,
                name="Interface A3",
                status=status_active,
                role=role,
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            ),
            Interface.objects.create(
                device=device,
                name="LAG",
                status=status_active,
                type=InterfaceTypeChoices.TYPE_LAG,
                role=role,
            ),
            Interface.objects.create(
                device=device,
                name="BRIDGE",
                status=status_active,
                type=InterfaceTypeChoices.TYPE_BRIDGE,
                role=role,
            ),
        )
        cls.lag_interface = interfaces[3]
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = interfaces
        cls.selected_objects_parent_name = device.name

        # Regression test for #8970
        interface_redundancy_group = InterfaceRedundancyGroup(
            name="Interface Redundancy Group 1",
            protocol=InterfaceRedundancyGroupProtocolChoices.HSRP,
            status=Status.objects.get_for_model(InterfaceRedundancyGroup).first(),
            protocol_group_id="1",
        )
        interface_redundancy_group.validated_save()
        for priority, interface in enumerate(interfaces, start=1):
            interface_redundancy_group.add_interface(interface, priority=priority * 10)

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cabled_a = Interface.objects.create(device=device, name="Interface Cabled A", status=status_active)
        cabled_b = Interface.objects.create(device=device, name="Interface Cabled B", status=status_active)
        peer_a = Interface.objects.create(device=device, name="Interface Peer A", status=status_active)
        peer_b = Interface.objects.create(device=device, name="Interface Peer B", status=status_active)
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = interfaces[1]

        vlan_status = Status.objects.get_for_model(VLAN).first()
        vlan_group = VLANGroup.objects.first()
        vlans = (
            VLAN.objects.create(
                vid=1,
                name="VLAN1",
                location=device.location,
                status=vlan_status,
                vlan_group=vlan_group,
            ),
            VLAN.objects.create(
                vid=101,
                name="VLAN101",
                location=device.location,
                status=vlan_status,
                vlan_group=vlan_group,
            ),
            VLAN.objects.create(
                vid=102,
                name="VLAN102",
                location=device.location,
                status=vlan_status,
                vlan_group=vlan_group,
            ),
            VLAN.objects.create(
                vid=103,
                name="VLAN103",
                location=device.location,
                status=vlan_status,
                vlan_group=vlan_group,
            ),
        )
        vdcs = [
            VirtualDeviceContext.objects.create(
                name=f"Interface VirtualDeviceContext {i}",
                device=device,
                status=Status.objects.get_for_model(VirtualDeviceContext).first(),
                identifier=100 + i,
            )
            for i in range(2)
        ]

        cls.form_data = {
            "device": device.pk,
            "name": "Interface X",
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_8P8C,
            "enabled": False,
            "status": status_active.pk,
            "role": role.pk,
            "lag": interfaces[3].pk,
            "mac_address": EUI("01:02:03:04:05:06"),
            "mtu": 2000,
            "mgmt_only": True,
            "description": "A front port",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "tagged_vlans": [v.pk for v in vlans[1:4]],
            "virtual_device_contexts": [v.pk for v in vdcs],
            "tags": [t.pk for t in Tag.objects.get_for_model(Interface)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Interface [4-6]",
            "label_pattern": "Interface Number [4-6]",
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_8P8C,
            "enabled": False,
            "bridge": interfaces[4].pk,
            "lag": interfaces[3].pk,
            "mac_address": EUI("01:02:03:04:05:06"),
            "mtu": 2000,
            "mgmt_only": True,
            "description": "An Interface",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "add_tagged_vlans": [v.pk for v in vlans[1:4]],
            "tags": [t.pk for t in Tag.objects.get_for_model(Interface)],
            "status": status_active.pk,
            "role": role.pk,
            "vrf": vrfs[0].pk,
            "virtual_device_contexts": [v.pk for v in vdcs],
        }

        cls.bulk_add_data = {
            "device": device.pk,
            "name_pattern": "Interface [4-6]",
            "label_pattern": "Interface Number [4-6]",
            "status": status_active.pk,
            "role": role.pk,
            "type": InterfaceTypeChoices.TYPE_1GE_GBIC,
            "port_type": PortTypeChoices.TYPE_8P8C,
            "enabled": True,
            "mtu": 1500,
            "mgmt_only": False,
            "description": "An Interface",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "tags": [],
            "vrf": vrfs[1].pk,
        }

        cls.bulk_edit_data = {
            "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
            "port_type": PortTypeChoices.TYPE_LC_APC,
            "enabled": True,
            "lag": interfaces[3].pk,
            "mac_address": EUI("01:02:03:04:05:06"),
            "mtu": 2000,
            "mgmt_only": True,
            "description": "New description",
            "mode": InterfaceModeChoices.MODE_TAGGED,
            "untagged_vlan": vlans[0].pk,
            "add_tagged_vlans": [v.pk for v in vlans[1:4]],
            "status": status_active.pk,
            "role": role.pk,
            "vrf": vrfs[2].pk,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "status": test_instance.status.pk,
            "type": test_instance.type,
            "port_type": test_instance.port_type,
            "label": "new test label",
            "description": "new test description",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_virtual_interface_with_parent_lag(self):
        """https://github.com/nautobot/nautobot/issues/4436."""
        self.add_permissions("dcim.add_interface")
        form_data = self.form_data.copy()
        del form_data["name"]
        del form_data["port_type"]  # Virtual (LAG) interfaces cannot have a port type
        form_data["name_pattern"] = "LAG.0"
        form_data["type"] = InterfaceTypeChoices.TYPE_VIRTUAL
        form_data["parent_interface"] = self.lag_interface
        del form_data["lag"]
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        instance = self._get_queryset().order_by("last_updated").last()
        self.assertEqual(instance.type, InterfaceTypeChoices.TYPE_VIRTUAL)
        self.assertEqual(instance.parent_interface, self.lag_interface)

    def _create_location_module(self, module_type_model):
        """Create a Module installed directly at a Location, which therefore has no parent Device."""
        return Module.objects.create(
            module_type=ModuleType.objects.create(manufacturer=Manufacturer.objects.first(), model=module_type_model),
            location=Location.objects.get_for_model(Module).first(),
            status=Status.objects.get_for_model(Module).first(),
        )

    def _create_vlan(self, vid, name):
        return VLAN.objects.create(
            vid=vid,
            name=name,
            status=Status.objects.get_for_model(VLAN).first(),
            vlan_group=VLANGroup.objects.first(),
        )

    def test_edit_interface_on_module_without_parent_device(self):
        """https://github.com/nautobot/nautobot/issues/9282."""
        self.add_permissions("dcim.change_interface", "dcim.view_module", "extras.view_status", "ipam.view_vlan")
        module = self._create_location_module("Issue 9282 Module Type")
        module_location = module.location
        interface = Interface.objects.create(
            module=module,
            name="Module Interface 1",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mode=InterfaceModeChoices.MODE_TAGGED,
            status=Status.objects.get_for_model(Interface).first(),
        )
        # A Module installed at a Location has no parent Device, so neither does its interface
        self.assertIsNone(interface.device)
        vlan = self._create_vlan(920, "Issue 9282 VLAN")
        # Assign the VLAN while it is still global and locate it afterwards, which is how such data comes to exist
        interface.tagged_vlans.set([vlan])
        vlan.locations.set([module_location])

        request = {
            "path": self._get_url("edit", interface),
            "data": post_data(
                {
                    "name": interface.name,
                    "status": interface.status.pk,
                    "type": interface.type,
                    "mode": InterfaceModeChoices.MODE_TAGGED,
                    "tagged_vlans": [vlan.pk],
                    "description": "Edited via the UI",
                }
            ),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        interface.refresh_from_db()
        self.assertEqual(interface.description, "Edited via the UI")
        self.assertEqual(list(interface.tagged_vlans.all()), [vlan])

    def test_create_interface_on_module_without_parent_device(self):
        """A tagged interface can be created on a Module that has no parent Device."""
        self.add_permissions("dcim.add_interface", "dcim.view_module", "extras.view_status", "ipam.view_vlan")
        module = self._create_location_module("Module Interface Create Module Type")
        # Only global VLANs can be tagged when there is no parent device to scope them by
        vlan = self._create_vlan(921, "Module Interface Create VLAN")

        request = {
            "path": self._get_url("add"),
            "data": post_data(
                {
                    "module": module.pk,
                    "name_pattern": "Module Interface Create 1",
                    "status": Status.objects.get_for_model(Interface).first().pk,
                    "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                    "mode": InterfaceModeChoices.MODE_TAGGED,
                    "tagged_vlans": [vlan.pk],
                }
            ),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        interface = Interface.objects.get(module=module, name="Module Interface Create 1")
        self.assertIsNone(interface.device)
        self.assertEqual(list(interface.tagged_vlans.all()), [vlan])

    def test_create_interface_on_module_in_module_bay(self):
        """A tagged interface created on a Module in a ModuleBay is scoped by that bay's parent Device."""
        self.add_permissions("dcim.add_interface", "dcim.view_module", "extras.view_status", "ipam.view_vlan")
        device = Device.objects.first()
        module_bay = ModuleBay.objects.create(parent_device=device, name="Module Interface Create Bay", position="1")
        module = Module.objects.create(
            module_type=ModuleType.objects.create(
                manufacturer=Manufacturer.objects.first(), model="Module Interface Create Bay Module Type"
            ),
            parent_module_bay=module_bay,
            status=Status.objects.get_for_model(Module).first(),
        )
        vlan = self._create_vlan(922, "Module Bay Interface Create VLAN")
        vlan.locations.set([device.location])

        request = {
            "path": self._get_url("add"),
            "data": post_data(
                {
                    "module": module.pk,
                    "name_pattern": "Module Bay Interface Create 1",
                    "status": Status.objects.get_for_model(Interface).first().pk,
                    "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                    "mode": InterfaceModeChoices.MODE_TAGGED,
                    "tagged_vlans": [vlan.pk],
                }
            ),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        interface = Interface.objects.get(module=module, name="Module Bay Interface Create 1")
        # `ModularComponentModel.save()` backfills the device from the module's parent module bay
        self.assertEqual(interface.device, device)
        self.assertEqual(list(interface.tagged_vlans.all()), [vlan])

    def test_create_interface_without_device_or_module_reports_error(self):
        """An interface belonging to neither a device nor a module is rejected rather than raising an exception."""
        self.add_permissions("dcim.add_interface", "dcim.view_module", "extras.view_status", "ipam.view_vlan")
        vlan = self._create_vlan(923, "Ownerless Interface Create VLAN")

        request = {
            "path": self._get_url("add"),
            "data": post_data(
                {
                    "name_pattern": "Ownerless Interface Create 1",
                    "status": Status.objects.get_for_model(Interface).first().pk,
                    "type": InterfaceTypeChoices.TYPE_1GE_FIXED,
                    "mode": InterfaceModeChoices.MODE_TAGGED,
                    "tagged_vlans": [vlan.pk],
                }
            ),
        }
        response = self.client.post(**request)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Either device or module must be set")
        self.assertFalse(Interface.objects.filter(name="Ownerless Interface Create 1").exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_valid_ipaddress_link_of_ipaddress_table_in_interface_detail(self):
        """Assert bug https://github.com/nautobot/nautobot/issues/4685 Invalid link in IPAddress Table in an
        Interface Detail View"""
        interface = Interface.objects.first()
        ipaddress = IPAddress.objects.first()
        interface.ip_addresses.add(ipaddress)

        self.add_permissions("dcim.view_interface", "ipam.view_ipaddress")
        invalid_ipaddress_link = reverse("ipam:ipaddress_edit", args=(ipaddress.pk,))
        valid_ipaddress_link = ipaddress.get_absolute_url()
        response = self.client.get(interface.get_absolute_url() + "?tab=main")
        self.assertBodyContains(response, valid_ipaddress_link)
        response_content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn(invalid_ipaddress_link, response_content)

    def test_interface_detail_shows_assigned_vlans(self):
        """The detail view's VLAN table lists both the untagged and tagged VLANs assigned to the interface."""
        interface = Interface.objects.first()
        vlan_status = Status.objects.get_for_model(VLAN).first()
        vlan_group = VLANGroup.objects.first()
        untagged_vlan = VLAN.objects.create(
            vid=200,
            name="Untagged VLAN",
            location=interface.device.location,
            status=vlan_status,
            vlan_group=vlan_group,
        )
        tagged_vlans = [
            VLAN.objects.create(
                vid=201 + i,
                name=f"Tagged VLAN {i}",
                location=interface.device.location,
                status=vlan_status,
                vlan_group=vlan_group,
            )
            for i in range(2)
        ]
        interface.mode = InterfaceModeChoices.MODE_TAGGED
        interface.untagged_vlan = untagged_vlan
        interface.validated_save()
        interface.tagged_vlans.set(tagged_vlans)

        self.add_permissions("dcim.view_interface", "ipam.view_vlan")
        response = self.client.get(interface.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, untagged_vlan.get_absolute_url())
        for tagged_vlan in tagged_vlans:
            self.assertBodyContains(response, tagged_vlan.get_absolute_url())

    def test_interface_detail_renders_mac_address_as_monospace(self):
        """A set MAC address is rendered wrapped in a monospace span in the detail view."""
        interface = Interface.objects.first()
        interface.mac_address = "01:02:03:04:05:06"
        interface.validated_save()

        self.add_permissions("dcim.view_interface")
        response = self.client.get(interface.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, f'<span class="font-monospace">{interface.mac_address}</span>')

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_interface_detail_shows_all_breakout_cable_peers(self):
        """All far-end terminations of a multi-termination (breakout) cable must appear on the detail view.

        Regression guard against the prior behavior of rendering only the first peer
        (`connected_endpoint`/`get_cable_peer`) on the "Connection" panel.
        """
        device = create_test_device("Breakout Device")
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        trunk = Interface.objects.create(device=device, name="Breakout Trunk", status=status_active)
        lane1 = Interface.objects.create(device=device, name="Breakout Lane 1", status=status_active)
        lane2 = Interface.objects.create(device=device, name="Breakout Lane 2", status=status_active)
        breakout_type = CableType.objects.create(
            name="1x2 breakout (interface detail)", a_connectors=1, b_connectors=2, total_lanes=2
        )
        cable = Cable(termination_a=trunk, termination_b=lane1, cable_type=breakout_type, status=cable_status)
        cable.save()
        cable.add_termination(lane2, "B", connector=2)

        # Sanity check the underlying model returns both lanes before asserting the rendered output.
        self.assertEqual(set(trunk.get_cable_peers()), {lane1, lane2})

        self.add_permissions("dcim.view_interface")
        response = self.client.get(trunk.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        # Both far-end lanes appear (Connection panel peer/endpoint lists + "Interface Endpoints" table),
        # not just the first one.
        self.assertIn(lane1.get_absolute_url(), content)
        self.assertIn(lane2.get_absolute_url(), content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_interface_detail_shows_breakout_trunk_child_interface(self):
        """A fan-out-side interface's Connection panel annotates its trunk peer with the mapped child interface.

        Reverse of the trunk-side breakout view: when an interface terminates the fan-out side of a
        breakout cable and the trunk peer has a child (sub)interface for that lane, the child is shown
        in brackets next to the trunk peer (mirrors the interface table's `_breakout_child_brackets`).
        """
        device = create_test_device("Breakout Child Device")
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        trunk = Interface.objects.create(device=device, name="Trunk", status=status_active)
        child = Interface.objects.create(
            device=device,
            name="Trunk.1",
            status=status_active,
            parent_interface=trunk,
            breakout_position=1,
        )
        fanout = Interface.objects.create(device=device, name="Fanout", status=status_active)
        breakout_type = CableType.objects.create(
            name="1x2 breakout (child annotation)", a_connectors=1, b_connectors=2, total_lanes=2
        )
        Cable(termination_a=trunk, termination_b=fanout, cable_type=breakout_type, status=cable_status).save()

        self.add_permissions("dcim.view_interface")
        response = self.client.get(fanout.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        # Trunk peer is shown, annotated with its trunk-side child interface for this lane.
        self.assertIn(trunk.get_absolute_url(), content)
        self.assertIn(child.get_absolute_url(), content)

    def test_breakout_subinterface_connected_endpoint_parent_is_prefetched(self):
        """Resolving a breakout child (sub)interface's connected endpoint and its `parent` (the
        `connection` column on the device Interfaces tab) must be query-free once the cable-column
        prefetch chain is applied — guarding the per-row N+1 that the chain is meant to eliminate.
        """
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        local = create_test_device("Breakout Subiface Local")
        remote = create_test_device("Breakout Subiface Remote")
        breakout_type = CableType.objects.create(
            name="1x4 breakout (device-iface N+1)", a_connectors=1, b_connectors=4, total_lanes=4
        )
        trunk = Interface.objects.create(
            device=local, name="Trunk", type=InterfaceTypeChoices.TYPE_40GE_QSFP_PLUS, status=status_active
        )
        leaves = [Interface.objects.create(device=remote, name=f"Leaf {i}", status=status_active) for i in range(1, 5)]
        cable = Cable(termination_a=trunk, termination_b=leaves[0], cable_type=breakout_type, status=cable_status)
        cable.save()
        for connector, leaf in enumerate(leaves[1:], start=2):
            cable.add_termination(leaf, "B", connector=connector)
        for position in range(1, 5):
            Interface.objects.create(
                device=local,
                name=f"Trunk.{position}",
                type=InterfaceTypeChoices.TYPE_VIRTUAL,
                status=status_active,
                parent_interface=trunk,
                breakout_position=position,
            )

        # Mirror what a table does when the `connection` column is visible: the cheap select_related,
        # the unconditional (row-coloring / breakout-lane) prefetch, and the conditional `connection`
        # prefetch. Force the prefetches to run up front.
        queryset = (
            Interface.objects.filter(device=local)
            .select_related(*Interface.cable_columns_select_related_fields())
            .prefetch_related(
                *Interface.cable_columns_prefetch_related_fields(),
                *Interface.connection_prefetch_related_fields(),
            )
        )
        subinterfaces = [iface for iface in queryset if iface.breakout_position is not None]
        self.assertEqual(len(subinterfaces), 4)

        # Resolving each subinterface's n-hop connected endpoint and its parent device must not
        # trigger any further query (the destination's `device` is select_related in the prefetch).
        with self.assertNumQueries(0):
            for subinterface in subinterfaces:
                endpoint = subinterface.get_breakout_connected_endpoint()
                self.assertIsNotNone(endpoint)
                self.assertEqual(endpoint.parent, remote)

    def test_interface_cabled_to_circuit_termination_columns_are_prefetched(self):
        """Rendering an interface cabled to a CircuitTermination must be query-free: the cable-status
        row coloring (`cable.status`), the circuit-termination display (`location` / `provider_network`
        / `cloud_network`), and the parent `circuit` all come from the cable-column prefetch chain.
        """
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        local = create_test_device("Circuit Peer Local")
        iface = Interface.objects.create(device=local, name="Eth-circuit", status=status_active)
        circuit = Circuit.objects.create(
            provider=Provider.objects.first(),
            circuit_type=CircuitType.objects.first(),
            cid="N+1 Probe Circuit",
            status=Status.objects.get_for_model(Circuit).first(),
        )
        circuit_termination = CircuitTermination.objects.create(
            circuit=circuit, term_side=CircuitTerminationSideChoices.SIDE_A, location=local.location
        )
        Cable.objects.create(termination_a=iface, termination_b=circuit_termination, status=cable_status)

        # Mirror what a table does when the `cable_peer` and `connection` columns are visible: the
        # cheap select_related, the unconditional prefetch, and both columns' conditional prefetches.
        queryset = (
            Interface.objects.filter(device=local)
            .select_related(*Interface.cable_columns_select_related_fields())
            .prefetch_related(
                *Interface.cable_columns_prefetch_related_fields(),
                *Interface.cable_peer_prefetch_related_fields(),
                *Interface.connection_prefetch_related_fields(),
            )
        )
        record = next(iface for iface in queryset if iface.name == "Eth-circuit")

        # Reproduce what the table render touches per row: cable-status coloring, the `cable_peer`
        # column (`get_cable_peers` → peer + its parent), and the `connection` column
        # (`get_connected_endpoints` → endpoint + its parent). None may issue a further query.
        with self.assertNumQueries(0):
            cable_status_color_css(record)
            for peer in record.get_cable_peers():
                self.assertEqual(str(peer.parent), str(circuit))
                str(peer)  # CircuitTermination.__str__ reads location / provider_network / cloud_network
            for endpoint in record.get_connected_endpoints():
                self.assertEqual(endpoint.parent, circuit)
                str(endpoint)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_interface_detail_shows_breakout_trunk_child_interface_through_patch_panel(self):
        """A leaf cabled to a breakout trunk through a patch panel still shows the trunk child as its connection.

        The breakout cable is several hops away (behind a front/rear pass-through), so only the
        fully-traced connection endpoint — not the immediate cable peer — resolves the child interface.
        """
        device = create_test_device("Breakout Patch Device")
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        trunk = Interface.objects.create(device=device, name="Ethernet11/1", status=status_active)
        child = Interface.objects.create(
            device=device,
            name="Ethernet11/1.1",
            status=status_active,
            parent_interface=trunk,
            breakout_position=1,
        )
        rearport = RearPort.objects.create(device=device, name="PP Rear", positions=1)
        frontport = FrontPort.objects.create(device=device, name="PP Front", rear_port=rearport, rear_port_position=1)
        leaf = Interface.objects.create(device=device, name="Ethernet7/1", status=status_active)
        breakout_type = CableType.objects.create(
            name="1x4 breakout (patch panel)", a_connectors=1, b_connectors=4, total_lanes=4
        )
        # trunk --breakout(B1)--> front port; rear port --cable--> leaf
        Cable(termination_a=trunk, termination_b=frontport, cable_type=breakout_type, status=cable_status).save()
        Cable(termination_a=rearport, termination_b=leaf, status=cable_status).save()

        self.add_permissions("dcim.view_interface")
        response = self.client.get(leaf.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        # The connection endpoint is the trunk, annotated with the trunk's child interface for this lane.
        self.assertIn(trunk.get_absolute_url(), content)
        self.assertIn(child.get_absolute_url(), content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_subinterface_detail_shows_connection_via_parent_with_trace_button(self):
        """A breakout child (sub)interface has no cable of its own, so its detail view shows a
        scoped Connections panel for the parent trunk's lane — the parent's cable, the lane's peer,
        and a Trace button pointing at the parent trunk's trace with the lane's cablepath_id."""
        device = create_test_device("Subinterface Conn Device")
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()
        trunk = Interface.objects.create(device=device, name="Et1", status=status_active)
        child = Interface.objects.create(
            device=device,
            name="Et1.1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            status=status_active,
            parent_interface=trunk,
            breakout_position=1,
        )
        leaf = Interface.objects.create(device=device, name="Leaf", status=status_active)
        breakout_type = CableType.objects.create(
            name="1x2 breakout (subif panel)", a_connectors=1, b_connectors=2, total_lanes=2
        )
        Cable(termination_a=trunk, termination_b=leaf, cable_type=breakout_type, status=cable_status).save()

        path = child.get_breakout_lane_cable_path()
        self.assertIsNotNone(path)

        response = self.client.get(child.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        # The parent's cable and the lane's far peer are shown (the connection is via the parent).
        self.assertIn(trunk.get_absolute_url(), content)
        self.assertIn(leaf.get_absolute_url(), content)
        # The Trace button targets the parent trunk's trace, scoped to this lane via cablepath_id.
        trace_href = reverse("dcim:interface_trace", args=[trunk.pk]) + f"?cablepath_id={path.pk}"
        self.assertIn(trace_href, content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_component_with_required_relationship_does_not_crash(self):
        """A required relationship the create form can't render yields a graceful error, not a 500 ValueError (#9047).

        The custom-field happy path is covered generically by
        ViewTestCases.DeviceComponentViewTestCase.test_create_components_with_required_custom_field; this case
        exercises the error-attribution guard for a field that exists only on the per-component model form.
        """
        relationship = Relationship(
            label="Interface requires a device relationship",
            key="test_interface_required_device",
            type=RelationshipTypeChoices.TYPE_ONE_TO_MANY,
            source_type=ContentType.objects.get_for_model(Interface),
            destination_type=ContentType.objects.get_for_model(Device),
            required_on="source",
        )
        relationship.validated_save()

        self.add_permissions("dcim.add_interface")

        # Single-component add (ComponentCreateView): the required `cr_*` field exists only on the
        # model form, so leaving it empty previously raised ValueError from form.add_error.
        response = self.client.post(self._get_url("add"), data=post_data(self.bulk_create_data.copy()))
        self.assertHttpStatus(response, 200)

        # Bulk-add to devices (BulkComponentCreateView): same guard.
        bulk_data = self.bulk_create_data.copy()
        bulk_data["pk"] = bulk_data.pop("device")
        bulk_data["_create"] = ""
        response = self.client.post(reverse("dcim:device_bulk_add_interface"), data=post_data(bulk_data))
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_virtual_interface_with_port_type_fails(self):
        """Test that a virtual interface cannot have a port type"""
        self.add_permissions("dcim.add_interface")
        form_data = self.form_data.copy()
        del form_data["name"]
        del form_data["lag"]
        form_data["name_pattern"] = "VIRTUAL.0"
        form_data["type"] = InterfaceTypeChoices.TYPE_VIRTUAL
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        response = self.client.post(**request)
        response_content = extract_page_body(response.content.decode(response.charset))
        self.assertHttpStatus(response, 200)
        self.assertIn("Virtual and wireless interfaces cannot have a port type.", response_content)

    def test_create_with_breakout_position_pattern_but_no_parent_interface_fails_gracefully(self):
        """A breakout_position_pattern without a parent_interface must surface as a form error, not a
        traceback (the per-component `breakout_position` error has no field on the create form, so it
        is remapped onto `breakout_position_pattern`)."""
        self.add_permissions("dcim.add_interface")
        form_data = self.form_data.copy()
        del form_data["name"]
        del form_data["lag"]
        form_data["name_pattern"] = "Breakout [1-2]"
        # Matching counts so validation reaches per-component creation rather than failing earlier on a
        # name/position count mismatch. No parent_interface is supplied.
        form_data["breakout_position_pattern"] = "[1-2]"
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        response = self.client.post(**request)
        self.assertHttpStatus(response, 200)
        response_content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(
            "A breakout position can only be set on an interface that has a parent interface.", response_content
        )
        # Nothing was created.
        self.assertFalse(Interface.objects.filter(name__startswith="Breakout ").exists())


class BulkDisconnectViewTestCase(ModelViewTestCase):
    """Behavioral tests for `BulkDisconnectView` via its `InterfaceBulkDisconnectView` subclass.

    The view is generic across cable termination types, so per-subclass coverage isn't needed —
    the interface variant exercises every branch (initial render, confirmation flow, cabled-vs-
    uncabled handling, permission gating, and the aggregated survivor-cable info message).
    """

    model = Interface

    @classmethod
    def setUpTestData(cls):
        device_a = create_test_device("Disconnect Device A")
        device_b = create_test_device("Disconnect Device B")
        iface_status = Status.objects.get_for_model(Interface).first()
        cls.cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cls.iface_a1 = Interface.objects.create(device=device_a, name="a1", status=iface_status, type="1000base-t")
        cls.iface_a2 = Interface.objects.create(device=device_a, name="a2", status=iface_status, type="1000base-t")
        cls.iface_b1 = Interface.objects.create(device=device_b, name="b1", status=iface_status, type="1000base-t")
        cls.iface_b2 = Interface.objects.create(device=device_b, name="b2", status=iface_status, type="1000base-t")
        cls.iface_uncabled = Interface.objects.create(
            device=device_a, name="uncabled", status=iface_status, type="1000base-t"
        )
        cls.cable1 = Cable.objects.create(
            termination_a=cls.iface_a1, termination_b=cls.iface_b1, status=cls.cable_status
        )
        cls.cable2 = Cable.objects.create(
            termination_a=cls.iface_a2, termination_b=cls.iface_b2, status=cls.cable_status
        )

    def _disconnect_url(self):
        return reverse("dcim:interface_bulk_disconnect")

    def test_initial_render_shows_selected_objects(self):
        """A POST with `pk` values but no `_confirm` flag re-renders the page with the selection list."""
        self.add_permissions("dcim.change_interface", "dcim.change_cable")
        response = self.client.post(self._disconnect_url(), data={"pk": [str(self.iface_a1.pk), str(self.iface_a2.pk)]})
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        # Both selected interfaces are listed by name on the confirmation page.
        self.assertIn(self.iface_a1.name, body)
        self.assertIn(self.iface_a2.name, body)
        # Cables are still intact — no side effects from the initial render.
        self.cable1.refresh_from_db()
        self.cable2.refresh_from_db()

    def test_confirm_disconnects_selected_cables(self):
        """Confirming the bulk-disconnect form deletes the join rows for *each selected* termination ONLY."""
        self.add_permissions("dcim.change_interface", "dcim.view_interface", "dcim.change_cable")
        response = self.client.post(
            self._disconnect_url(),
            data={"pk": [str(self.iface_a1.pk), str(self.iface_a2.pk)], "_confirm": "yes", "confirm": "true"},
        )
        self.assertHttpStatus(response, 302)
        # Re-fetch from DB; `refresh_from_db` doesn't clear the cached `cable_termination` reverse
        # OneToOne accessor that `.cable` reads through.
        a1 = Interface.objects.get(pk=self.iface_a1.pk)
        a2 = Interface.objects.get(pk=self.iface_a2.pk)
        b1 = Interface.objects.get(pk=self.iface_b1.pk)
        b2 = Interface.objects.get(pk=self.iface_b2.pk)
        # Selected (A-side) interfaces are disconnected.
        self.assertIsNone(a1.cable)
        self.assertIsNone(a2.cable)
        # Peers are *not* disconnected — only the A-side join rows were removed. The cable now
        # has a single termination (B-side) and is awaiting user cleanup.
        self.assertEqual(b1.cable, self.cable1)
        self.assertEqual(b2.cable, self.cable2)
        # The cables themselves still exist (the message tells the user to delete them).
        self.assertTrue(Cable.objects.filter(pk__in=[self.cable1.pk, self.cable2.pk]).exists())

    def test_confirm_aggregates_survivor_cable_message_with_bullet_list(self):
        """The post-disconnect "cable still exists" notice is a *single* info message containing a bullet list."""
        self.add_permissions("dcim.change_interface", "dcim.view_interface", "dcim.change_cable")
        response = self.client.post(
            self._disconnect_url(),
            data={"pk": [str(self.iface_a1.pk), str(self.iface_a2.pk)], "_confirm": "yes", "confirm": "true"},
            follow=True,
        )
        self.assertHttpStatus(response, 200)
        info_messages = [m for m in response.context["messages"] if m.level_tag == "info"]
        self.assertEqual(len(info_messages), 1, msg=[str(m) for m in info_messages])
        body = info_messages[0].message
        # The aggregated message is an HTML <ul> with one <li> per surviving cable.
        self.assertIn("<ul>", body)
        self.assertEqual(body.count("<li>"), 2)
        self.assertIn(str(self.cable1), body)
        self.assertIn(str(self.cable2), body)

    def test_confirm_skips_uncabled_selections(self):
        """Selecting an uncabled termination alongside cabled ones is harmless — the view silently skips it."""
        self.add_permissions("dcim.change_interface", "dcim.view_interface", "dcim.change_cable")
        response = self.client.post(
            self._disconnect_url(),
            data={
                "pk": [str(self.iface_a1.pk), str(self.iface_uncabled.pk)],
                "_confirm": "yes",
                "confirm": "true",
            },
            follow=True,
        )
        self.assertHttpStatus(response, 200)
        # Only one cable should be disconnected; the success message reflects that.
        success_messages = [m for m in response.context["messages"] if m.level_tag == "success"]
        self.assertEqual(len(success_messages), 1)
        self.assertIn("Disconnected 1 interfaces", success_messages[0].message)
        # And only one cable appears in the survivor-cable info message (just iface_a1's cable).
        info_messages = [m for m in response.context["messages"] if m.level_tag == "info"]
        self.assertEqual(len(info_messages), 1)
        self.assertEqual(info_messages[0].message.count("<li>"), 1)

    def test_requires_change_permission(self):
        """A user without `change_interface` is rejected by `ObjectPermissionRequiredMixin`."""
        # The default test user has no permissions assigned.
        response = self.client.post(self._disconnect_url(), data={"pk": [str(self.iface_a1.pk)]})
        self.assertHttpStatus(response, 403)
        # Cable was not touched.
        self.iface_a1.refresh_from_db()
        self.assertIsNotNone(self.iface_a1.cable)

    def test_confirm_redirects_to_return_url(self):
        """When `return_url` is supplied (e.g. by the panel-footer JS), the view redirects there."""
        self.add_permissions("dcim.change_interface", "dcim.view_interface", "dcim.change_cable")
        device_tab_url = reverse("dcim:device_interfaces", kwargs={"pk": self.iface_a1.device.pk})
        response = self.client.post(
            self._disconnect_url() + f"?return_url={device_tab_url}",
            data={"pk": [str(self.iface_a1.pk)], "_confirm": "yes", "confirm": "true"},
        )
        self.assertRedirects(response, device_tab_url, fetch_redirect_response=False)


class FrontPortTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = FrontPort
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")
        cls.device = device

        rearports = (
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 1",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 2",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 3",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 4",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 5",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 6",
            ),
        )

        frontports = (
            FrontPort.objects.create(
                device=device,
                name="Front Port 1",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=rearports[0],
                rear_port_position=12,
            ),
            FrontPort.objects.create(
                device=device,
                name="Front Port 2",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=rearports[1],
                rear_port_position=12,
            ),
            FrontPort.objects.create(
                device=device,
                name="Front Port 3",
                type=PortTypeChoices.TYPE_8P8C,
                rear_port=rearports[2],
                rear_port_position=12,
            ),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = frontports
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        # The first three rearports are already occupied by frontports above; use rearports 4-5 as peers.
        Cable.objects.create(termination_a=frontports[0], termination_b=rearports[3], status=cable_status)
        Cable.objects.create(termination_a=frontports[1], termination_b=rearports[4], status=cable_status)
        frontports[0].refresh_from_db()
        frontports[1].refresh_from_db()
        cls.cabled_objects = [frontports[0], frontports[1]]
        cls.uncabled_object = frontports[2]

        cls.form_data = {
            "device": device.pk,
            "name": "Front Port X",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port": rearports[3].pk,
            "rear_port_position": 1,
            "description": "New description",
            "tags": [t.pk for t in Tag.objects.get_for_model(FrontPort)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Front Port [4-6]",
            "type": PortTypeChoices.TYPE_8P8C,
            "rear_port_set": [f"{rp.pk}:1" for rp in rearports[3:6]],
            "description": "New description",
            "tags": [t.pk for t in Tag.objects.get_for_model(FrontPort)],
        }

        cls.bulk_edit_data = {
            "type": PortTypeChoices.TYPE_8P8C,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "rear_port": test_instance.rear_port.pk,  # rear_port must match the parent device/module
            "rear_port_position": test_instance.rear_port_position,
            "type": test_instance.type,
            "label": "new test label",
            "description": "new test description",
        }

    @unittest.skip("No DeviceBulkAddFrontPortView exists at present")
    def test_bulk_add_component(self):
        pass

    def test_get_selected_objects_parents_name_empty(self):
        """Covers the empty-queryset branch (`return ""`) in get_selected_objects_parents_name."""
        viewset = FrontPortUIViewSet()
        self.assertEqual(viewset.get_selected_objects_parents_name(FrontPort.objects.none()), "")


class RearPortTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = RearPort
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")

        rearports = (
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 1",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 2",
            ),
            RearPort.objects.create(
                device=device,
                type=PortTypeChoices.TYPE_8P8C,
                positions=24,
                name="Rear Port 3",
            ),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = rearports
        cls.selected_objects_parent_name = device.name

        # Fixtures for ViewTestCases.DeviceComponentViewTestCase.test_bulk_disconnect_*
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        cabled_a = RearPort.objects.create(
            device=device, type=PortTypeChoices.TYPE_8P8C, positions=24, name="Rear Port Cabled A"
        )
        cabled_b = RearPort.objects.create(
            device=device, type=PortTypeChoices.TYPE_8P8C, positions=24, name="Rear Port Cabled B"
        )
        peer_a = RearPort.objects.create(
            device=device, type=PortTypeChoices.TYPE_8P8C, positions=24, name="Rear Port Peer A"
        )
        peer_b = RearPort.objects.create(
            device=device, type=PortTypeChoices.TYPE_8P8C, positions=24, name="Rear Port Peer B"
        )
        Cable.objects.create(termination_a=cabled_a, termination_b=peer_a, status=cable_status)
        Cable.objects.create(termination_a=cabled_b, termination_b=peer_b, status=cable_status)
        cabled_a.refresh_from_db()
        cabled_b.refresh_from_db()
        cls.cabled_objects = [cabled_a, cabled_b]
        cls.uncabled_object = rearports[0]

        cls.form_data = {
            "device": device.pk,
            "name": "Rear Port X",
            "type": PortTypeChoices.TYPE_8P8C,
            "positions": 3,
            "description": "A rear port",
            "tags": [t.pk for t in Tag.objects.get_for_model(RearPort)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Rear Port [4-6]",
            "type": PortTypeChoices.TYPE_8P8C,
            "positions": 3,
            "description": "A rear port",
            "tags": [t.pk for t in Tag.objects.get_for_model(RearPort)],
        }

        cls.bulk_edit_data = {
            "type": PortTypeChoices.TYPE_8P8C,
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": getattr(getattr(test_instance, "device", None), "pk", None),
            "module": getattr(getattr(test_instance, "module", None), "pk", None),
            "positions": test_instance.positions,
            "type": test_instance.type,
            "label": "new test label",
            "description": "new test description",
        }


class DeviceBayTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = DeviceBay
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        device = create_test_device("Device 1")

        # Update the DeviceType subdevice role to allow adding DeviceBays
        DeviceType.objects.update(subdevice_role=SubdeviceRoleChoices.ROLE_PARENT)

        devicebays = (
            DeviceBay.objects.create(device=device, name="Device Bay 1"),
            DeviceBay.objects.create(device=device, name="Device Bay 2"),
            DeviceBay.objects.create(device=device, name="Device Bay 3"),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = devicebays
        cls.selected_objects_parent_name = device.name

        cls.form_data = {
            "device": device.pk,
            "name": "Device Bay X",
            "description": "A device bay",
            "tags": [t.pk for t in Tag.objects.get_for_model(DeviceBay)],
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Device Bay [4-6]",
            "description": "A device bay",
            "tags": [t.pk for t in Tag.objects.get_for_model(DeviceBay)],
        }

        cls.bulk_edit_data = {
            "description": "New description",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": test_instance.device.pk,
            "label": "new test label",
            "description": "new test description",
        }

    def test_parents_name_empty_selection(self):
        """`get_selected_objects_parents_name` returns an empty string when no objects are selected."""
        viewset = DeviceBayUIViewSet()
        self.assertEqual(viewset.get_selected_objects_parents_name(DeviceBay.objects.none()), "")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_populate_device_bay(self):
        """Populating a device bay installs the selected child device (UIViewSet `populate` action)."""
        self.add_permissions("dcim.change_devicebay")

        parent_device = Device.objects.get(name="Device 1")
        device_bay = DeviceBay.objects.create(device=parent_device, name="Populate Bay")

        # A child device is only eligible if its device type has u_height=0 and a child subdevice role.
        child_device_type = DeviceType.objects.create(
            manufacturer=parent_device.device_type.manufacturer,
            model="Child Device Type",
            u_height=0,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )
        child_device = Device.objects.create(
            name="Child Device 1",
            device_type=child_device_type,
            role=parent_device.role,
            status=parent_device.status,
            location=parent_device.location,
        )

        url = reverse("dcim:devicebay_populate", kwargs={"pk": device_bay.pk})

        # GET renders the populate form.
        self.assertHttpStatus(self.client.get(url), 200)

        # POST installs the child device and redirects back to the device's device bays tab.
        response = self.client.post(url, data={"installed_device": child_device.pk})
        self.assertHttpStatus(response, 302)
        device_bay.refresh_from_db()
        self.assertEqual(device_bay.installed_device, child_device)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_depopulate_device_bay(self):
        """Depopulating a device bay removes the installed child device (UIViewSet `depopulate` action)."""
        self.add_permissions("dcim.change_devicebay")

        parent_device = Device.objects.get(name="Device 1")
        child_device_type = DeviceType.objects.create(
            manufacturer=parent_device.device_type.manufacturer,
            model="Child Device Type",
            u_height=0,
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )
        child_device = Device.objects.create(
            name="Child Device 1",
            device_type=child_device_type,
            role=parent_device.role,
            status=parent_device.status,
            location=parent_device.location,
        )
        device_bay = DeviceBay.objects.create(
            device=parent_device, name="Depopulate Bay", installed_device=child_device
        )

        url = reverse("dcim:devicebay_depopulate", kwargs={"pk": device_bay.pk})

        # GET renders the depopulate confirmation form.
        self.assertHttpStatus(self.client.get(url), 200)

        # POST removes the installed device and redirects back to the device's device bays tab.
        response = self.client.post(url, data={"confirm": True})
        self.assertHttpStatus(response, 302)
        device_bay.refresh_from_db()
        self.assertIsNone(device_bay.installed_device)


class ModuleBayTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = ModuleBay

    @classmethod
    def setUpTestData(cls):
        device = Device.objects.first()
        module = Module.objects.first()

        module_bays = (
            ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 1"),
            ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 2"),
            ModuleBay.objects.create(parent_device=device, name="Test View Module Bay 3"),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = module_bays
        cls.selected_objects_parent_name = device.name

        cls.form_data = {
            "parent_device": device.pk,
            "name": "Test ModuleBay 1",
            "position": 1,
            "description": "Test modulebay description",
            "label": "Test modulebay label",
            "tags": sorted([t.pk for t in Tag.objects.get_for_model(ModuleBay)]),
        }

        cls.bulk_create_data = {
            "parent_module": module.pk,
            "name_pattern": "Test ModuleBay [0-2]",
            "position_pattern": "[1-3]",
            # Test that a label can be applied to each generated module bay
            "label_pattern": "Slot[1-3]",
            "description": "Test modulebay description",
            "tags": sorted([t.pk for t in Tag.objects.get_for_model(ModuleBay)]),
        }

        cls.bulk_edit_data = {
            "position": "new position",
            "description": "New description",
            "label": "New label",
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "parent_device": getattr(getattr(test_instance, "parent_device", None), "pk", None),
            "parent_module": getattr(getattr(test_instance, "parent_module", None), "pk", None),
            "position": "new test position",
            "label": "new test label",
            "description": "new test description",
        }

    def get_deletable_object_pks(self):
        # Since Modules and ModuleBays are nestable, we need to delete ModuleBays that don't have any child ModuleBays
        return ModuleBay.objects.filter(installed_module__isnull=True).values_list("pk", flat=True)[:3]

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_bulk_add_component(self):
        """Test bulk-adding this component to modules."""
        obj_perm = ObjectPermission(name="Test permission", actions=["add"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        initial_count = self._get_queryset().count()

        data = self.bulk_create_data.copy()

        # Load the module-bulk-add form
        module_perm = ObjectPermission(name="Module permission", actions=["change"])
        module_perm.save()
        module_perm.users.add(self.user)
        module_perm.object_types.add(ContentType.objects.get_for_model(Module))
        url = reverse(f"dcim:module_bulk_add_{self.model._meta.model_name}")
        request = {
            "path": url,
            "data": post_data({"pk": data["parent_module"]}),
        }
        self.assertHttpStatus(self.client.post(**request), 200)

        # Post to the module-bulk-add form to create records
        data["pk"] = data.pop("parent_module")
        data["_create"] = ""
        request["data"] = post_data(data)
        self.assertHttpStatus(self.client.post(**request), 302)

        updated_count = self._get_queryset().count()
        self.assertEqual(updated_count, initial_count + self.bulk_create_count)

        matching_count = 0
        for instance in self._get_queryset().all():
            try:
                self.assertInstanceEqual(instance, self.bulk_create_data)
                matching_count += 1
            except AssertionError:
                pass
        self.assertEqual(matching_count, self.bulk_create_count)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_multiple_objects_add_another(self):
        """With `_addanother`, a pattern-based create redirects back to the create form, keeping its query string."""
        self.add_permissions("dcim.add_modulebay")
        data = {**self.bulk_create_data, "_addanother": ""}
        url = f"{reverse('dcim:modulebay_add')}?parent_module={data['parent_module']}"
        response = self.client.post(url, data=post_data(data))
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, url)
        self.assertEqual(
            ModuleBay.objects.filter(parent_module=data["parent_module"], name__startswith="Test ModuleBay ").count(),
            self.bulk_create_count,
        )


class InventoryItemTestCase(ViewTestCases.DeviceComponentViewTestCase):
    model = InventoryItem

    @classmethod
    def setUpTestData(cls):
        software_versions = SoftwareVersion.objects.all()[:3]
        device = create_test_device("Device 1")
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Manufacturer 1")

        inventory_items = (
            InventoryItem.objects.create(device=device, name="Inventory Item 1"),
            InventoryItem.objects.create(device=device, name="Inventory Item 2"),
            InventoryItem.objects.create(device=device, name="Inventory Item 3"),
        )
        # Required by ViewTestCases.DeviceComponentViewTestCase.test_bulk_rename
        cls.selected_objects = inventory_items
        cls.selected_objects_parent_name = device.name

        cls.form_data = {
            "device": device.pk,
            "manufacturer": manufacturer.pk,
            "name": "Inventory Item X",
            "parent": None,
            "discovered": False,
            "part_id": "123456",
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX ABC",
            "asset_tag": "ABC123",
            "description": "An inventory item",
            "tags": [t.pk for t in Tag.objects.get_for_model(InventoryItem)],
            "software_version": software_versions[0].pk,
        }

        cls.bulk_create_data = {
            "device": device.pk,
            "name_pattern": "Inventory Item [4-6]",
            "manufacturer": manufacturer.pk,
            "parent": None,
            "discovered": False,
            "part_id": "123456",
            "serial": "VMWARE-XX XX XX XX XX XX XX XX-XX XX XX XX XX XX XX XX ABC",
            "description": "An inventory item",
            "tags": [t.pk for t in Tag.objects.get_for_model(InventoryItem)],
            "software_version": software_versions[1].pk,
        }

        cls.bulk_edit_data = {
            "part_id": "123456",
            "description": "New description",
            "software_version": software_versions[2].pk,
        }

        test_instance = cls.model.objects.first()
        cls.update_data = {
            "name": test_instance.name,
            "device": test_instance.device.pk,
            "label": "new test label",
            "description": "new test description",
        }

    def test_table_with_indentation_is_removed_on_filter_or_sort(self):
        self.skipTest("InventoryItem table has no implementation of indentation.")


class CableTypeTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = CableType

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        manufacturer = Manufacturer.objects.first()
        cls.form_data = {
            "name": "New Breakout Type",
            "description": "A brand new type",
            "manufacturer": manufacturer.pk,
            "part_number": "ABC-123",
            "a_connectors": 2,
            "b_connectors": 3,
            "total_lanes": 6,
            "mapping": json.dumps(
                [
                    {"a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1, "label": "A1"},
                    {"a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 2, "label": "A2"},
                    {"a_connector": 1, "a_position": 3, "b_connector": 2, "b_position": 1, "label": "A3"},
                    {"a_connector": 2, "a_position": 1, "b_connector": 2, "b_position": 2, "label": "B1"},
                    {"a_connector": 2, "a_position": 2, "b_connector": 3, "b_position": 1, "label": "B2"},
                    {"a_connector": 2, "a_position": 3, "b_connector": 3, "b_position": 2, "label": "B3"},
                ]
            ),
            "has_embedded_transceivers": True,
            "is_shuffle": False,
            "strands_per_lane": 1,
            "polarity_method": "",
        }
        cls.bulk_edit_data = {
            "description": "Something generic",
            "manufacturer": manufacturer.pk,
            "has_embedded_transceivers": True,
            "is_shuffle": True,
            "strands_per_lane": 2,
            "polarity_method": "other",
        }

    def test_mapping_editor_requires_view_permission(self):
        """Unauthorized users should be denied the mapping_editor action."""
        self.client.logout()
        self.client.force_login(self.user)  # user starts with no perms
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"), {"a_connectors": 1, "b_connectors": 2, "total_lanes": 2}
        )
        self.assertEqual(response.status_code, 403)

    def test_mapping_editor_autogenerates_mapping_from_valid_params(self):
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"), {"a_connectors": 1, "b_connectors": 2, "total_lanes": 2}
        )
        self.assertEqual(response.status_code, 200)
        ctx = response.context
        mapping = ctx["mapping"]
        self.assertEqual(len(mapping), 2)
        self.assertEqual(mapping[0]["a_connector"], 1)
        self.assertEqual(mapping[0]["a_position"], 1)
        self.assertEqual(mapping[0]["b_connector"], 1)
        self.assertEqual(mapping[1]["a_connector"], 1)
        self.assertEqual(mapping[1]["a_position"], 2)
        self.assertEqual(mapping[1]["b_connector"], 2)
        # Position ranges are derived from total_lanes // connectors
        self.assertEqual(list(ctx["a_connector_range"]), [1])
        self.assertEqual(list(ctx["a_position_range"]), [1, 2])
        self.assertEqual(list(ctx["b_connector_range"]), [1, 2])
        self.assertEqual(list(ctx["b_position_range"]), [1])

    def test_mapping_editor_uses_explicit_mapping_when_provided(self):
        self.add_permissions("dcim.view_cabletype")
        explicit_mapping = [
            {"label": "X", "a_connector": 1, "a_position": 1, "b_connector": 2, "b_position": 1},
            {"label": "Y", "a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 1},
        ]
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {
                "a_connectors": 1,
                "b_connectors": 2,
                "total_lanes": 2,
                "mapping": json.dumps(explicit_mapping),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["mapping"], explicit_mapping)

    def test_mapping_editor_falls_back_to_autogen_on_invalid_mapping_json(self):
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {"a_connectors": 1, "b_connectors": 2, "total_lanes": 2, "mapping": "not-valid-json"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["mapping"]), 2)

    def test_mapping_editor_falls_back_to_autogen_when_mapping_is_not_a_list(self):
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {
                "a_connectors": 1,
                "b_connectors": 2,
                "total_lanes": 2,
                "mapping": json.dumps({"not": "a list"}),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["mapping"]), 2)

    def test_mapping_editor_missing_params_returns_no_mapping(self):
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(reverse("dcim:cabletype_mapping_editor"))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["mapping"])

    def test_mapping_editor_non_divisible_total_lanes_returns_no_mapping(self):
        """If total_lanes is not evenly divisible by a_connectors (or b_connectors), autogen is skipped."""
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"), {"a_connectors": 2, "b_connectors": 3, "total_lanes": 7}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["mapping"])

    def test_mapping_editor_regenerates_when_posted_mapping_does_not_match_dimensions(self):
        """If user changes dimensions on an existing CableType, the stale mapping is replaced, not rendered."""
        self.add_permissions("dcim.view_cabletype")
        # A 2-lane mapping posted alongside total_lanes=4 — stale and must be regenerated.
        stale_mapping = [
            {"label": "old-1", "a_connector": 1, "a_position": 1, "b_connector": 1, "b_position": 1},
            {"label": "old-2", "a_connector": 1, "a_position": 2, "b_connector": 1, "b_position": 2},
        ]
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {
                "a_connectors": 1,
                "b_connectors": 1,
                "total_lanes": 4,
                "mapping": json.dumps(stale_mapping),
            },
        )
        self.assertEqual(response.status_code, 200)
        mapping = response.context["mapping"]
        self.assertEqual(len(mapping), 4)
        # Labels from the matching A/B-keyed entries are carried over; new entries get default labels.
        self.assertEqual(mapping[0]["label"], "old-1")
        self.assertEqual(mapping[1]["label"], "old-2")
        self.assertEqual(mapping[2]["label"], "3")
        self.assertEqual(mapping[3]["label"], "4")

    def test_mapping_editor_regenerates_when_posted_mapping_has_out_of_range_values(self):
        """A mapping referencing connector/position values outside the posted dimensions is also regenerated."""
        self.add_permissions("dcim.view_cabletype")
        # b_connector=4 is out of range for b_connectors=2; the second entry's key matches the regenerated lane.
        bad_mapping = [
            {"label": "X", "a_connector": 1, "a_position": 1, "b_connector": 4, "b_position": 1},
            {"label": "Y", "a_connector": 1, "a_position": 2, "b_connector": 2, "b_position": 1},
        ]
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {
                "a_connectors": 1,
                "b_connectors": 2,
                "total_lanes": 2,
                "mapping": json.dumps(bad_mapping),
            },
        )
        self.assertEqual(response.status_code, 200)
        mapping = response.context["mapping"]
        self.assertEqual(len(mapping), 2)
        # "Y" has key (1, 2, 2, 1) which matches the regenerated entry at index 1; "X" is dropped (no key match).
        self.assertEqual(mapping[0]["label"], "1")
        self.assertEqual(mapping[1]["label"], "Y")

    def test_mapping_editor_blank_param_values_do_not_crash(self):
        """Empty-string params from HTMX on initial load should be treated as zero, not trigger ValueError."""
        self.add_permissions("dcim.view_cabletype")
        response = self.client.post(
            reverse("dcim:cabletype_mapping_editor"),
            {"a_connectors": "", "b_connectors": "", "total_lanes": "", "mapping": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["mapping"])

    def test_cabletype_cables_tab_renders(self):
        """The `cabletype_cables` detail tab returns 200 and lists cables of that CableType."""
        self.add_permissions("dcim.view_cabletype", "dcim.view_cable")
        cable_type = CableType.objects.create(name="cables-tab-test", a_connectors=1, b_connectors=1, total_lanes=1)
        device = create_test_device("cables-tab-device")
        interface_status = Status.objects.get_for_model(Interface).first()
        if_a = Interface.objects.create(device=device, name="ct-a", status=interface_status)
        if_b = Interface.objects.create(device=device, name="ct-b", status=interface_status)
        cable = Cable(
            termination_a=if_a,
            termination_b=if_b,
            cable_type=cable_type,
            status=Status.objects.get_for_model(Cable).first(),
            label="cables-tab-label",
        )
        cable.save()
        # A cable of a different type shouldn't appear in this tab.
        other_type = CableType.objects.create(name="cables-tab-other", a_connectors=1, b_connectors=1, total_lanes=1)
        other_device = create_test_device("cables-tab-other-device")
        other_a = Interface.objects.create(device=other_device, name="other-a", status=interface_status)
        other_b = Interface.objects.create(device=other_device, name="other-b", status=interface_status)
        Cable(
            termination_a=other_a,
            termination_b=other_b,
            cable_type=other_type,
            status=Status.objects.get_for_model(Cable).first(),
            label="other-type-label",
        ).save()

        response = self.client.get(reverse("dcim:cabletype_cables", kwargs={"pk": cable_type.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cables-tab-label")
        self.assertNotContains(response, "other-type-label")


class CableTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Cable

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(model="Device Type 1", manufacturer=manufacturer)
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
            Device.objects.create(
                name="Device 3",
                location=location,
                device_type=devicetype,
                role=devicerole,
                status=devicestatus,
            ),
            Device.objects.create(
                name="Device 4",
                location=location,
                device_type=devicetype,
                role=devicerole,
                status=devicestatus,
            ),
        )

        interface_status = Status.objects.get_for_model(Interface).first()
        interfaces = (
            Interface.objects.create(
                device=devices[0],
                name="Interface A1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[0],
                name="Interface A2",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[0],
                name="Interface A3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[1],
                name="Interface A1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[1],
                name="Interface A2",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[1],
                name="Interface A3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[2],
                name="Interface A1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[2],
                name="Interface A2",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[2],
                name="Interface A3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[3],
                name="Interface A1",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[3],
                name="Interface A2",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
            Interface.objects.create(
                device=devices[3],
                name="Interface A3",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            ),
        )

        statuses = Status.objects.get_for_model(Cable)

        # Two standard (non-breakout) cables and one 1x2 breakout, so as to exercise alternate code paths.
        Cable.objects.create(
            termination_a=interfaces[0],
            termination_b=interfaces[3],
            type=CableTypeChoices.TYPE_CAT6,
            status=statuses[0],
        )
        Cable.objects.create(
            termination_a=interfaces[1],
            termination_b=interfaces[4],
            type=CableTypeChoices.TYPE_CAT6,
            status=statuses[0],
        )
        cls.breakout_cable_type = CableType.objects.create(
            name="Cable View 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        Cable.objects.create(
            termination_a=interfaces[2],
            termination_b=interfaces[5],
            cable_type=cls.breakout_cable_type,
            type=CableTypeChoices.TYPE_CAT6,
            status=statuses[0],
        )

        cls.form_data = {
            # Lane fields point at two uncabled interfaces from the fixture so the create-test path
            # of `PrimaryObjectViewTestCase` can POST a valid cable. The CableTerminationFieldSet
            # `_parent` field is also required since it scopes the termination dropdown.
            "a_conn_1_type": "interface",
            "a_conn_1_parent": interfaces[6].device.pk,
            "a_conn_1_termination": interfaces[6].pk,
            "b_conn_1_type": "interface",
            "b_conn_1_parent": interfaces[9].device.pk,
            "b_conn_1_termination": interfaces[9].pk,
            "type": CableTypeChoices.TYPE_CAT6,
            "status": statuses[1].pk,
            "label": "Label",
            "color": "c0c0c0",
            "length": 100,
            "length_unit": CableLengthUnitChoices.UNIT_FOOT,
            "tags": [t.pk for t in Tag.objects.get_for_model(Cable)],
        }

        cls.bulk_edit_data = {
            "type": CableTypeChoices.TYPE_CAT5E,
            "status": statuses[0].pk,
            "label": "New label",
            "color": "00ff00",
            "length": 50,
            "length_unit": CableLengthUnitChoices.UNIT_METER,
        }

    def test_list_view_query_count_does_not_grow_with_cable_count(self):
        """Rendering the Cable list view must not run an extra query per cable (or per termination row).

        Covers the `*_parent` columns too: the list queryset extends each per-type termination FK
        through to its parent (`TERMINATION_PARENT_FK_FIELDS`), so `termination.parent` rendering
        stays query-free per row.
        """
        self.add_permissions("dcim.view_cable")
        list_url = self._get_url("list")

        def count_queries():
            # The table body is fetched via HTMX after the page shell loads; only the HTMX
            # request actually iterates the queryset, so the regular GET wouldn't exercise the
            # per-row termination rendering we're trying to stress here.
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get(list_url, headers={"HX-Request": True})
            self.assertEqual(response.status_code, 200)
            content = response.content.decode("utf-8")
            self.assertIn("A-Side Terminations", content)
            self.assertIn("B-Side Terminations", content)
            return len(ctx.captured_queries)

        baseline = count_queries()

        # Add more cables (one of them a breakout with two B-side terminations) — seven new
        # join rows in total. If the list view's queryset doesn't fully eliminate the per-row
        # N+1, the count grows ~linearly with rows.
        free_ifaces = list(
            Interface.objects.filter(cable_termination__isnull=True).exclude(type__in=NONCONNECTABLE_IFACE_TYPES)[:8]
        )
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        Cable.objects.create(termination_a=free_ifaces[0], termination_b=free_ifaces[1], status=cable_status)
        Cable.objects.create(termination_a=free_ifaces[2], termination_b=free_ifaces[3], status=cable_status)
        breakout_cable = Cable.objects.create(
            termination_a=free_ifaces[4],
            termination_b=free_ifaces[5],
            cable_type=self.breakout_cable_type,
            status=cable_status,
        )
        breakout_cable.add_termination(free_ifaces[6], "B", connector=2)

        post = count_queries()
        self.assertLessEqual(post, baseline, msg=f"baseline={baseline} post={post}")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_breakout_cable_detail_renders_mapping_diagram_links(self):
        """A breakout cable's detail view renders its lane mapping diagram, linking each connected
        termination and its parent to their detail pages."""
        cable = Cable.objects.filter(cable_type=self.breakout_cable_type).first()
        response = self.client.get(cable.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        for endpoint in cable.terminations.all():
            termination = endpoint.termination
            self.assertIn(f'xlink:href="{termination.get_absolute_url()}"', content)
            self.assertIn(f'xlink:href="{termination.parent.get_absolute_url()}"', content)

    def test_delete_a_cable_which_has_a_peer_connection(self):
        """Test for https://github.com/nautobot/nautobot/issues/1694."""
        self.add_permissions("dcim.delete_cable")

        location = Location.objects.first()
        device = Device.objects.first()

        interface_status = Status.objects.get_for_model(Interface).first()
        interfaces = [
            Interface.objects.create(device=device, name="eth0", status=interface_status),
            Interface.objects.create(device=device, name="eth1", status=interface_status),
        ]

        provider = Provider.objects.first()
        circuittype = CircuitType.objects.first()
        circuit_status = Status.objects.get_for_model(Circuit).first()
        circuit = Circuit.objects.create(
            cid="Circuit 1",
            provider=provider,
            circuit_type=circuittype,
            status=circuit_status,
        )

        circuit_terminations = [
            CircuitTermination.objects.create(
                circuit=circuit,
                term_side=CircuitTerminationSideChoices.SIDE_A,
                location=location,
            ),
            CircuitTermination.objects.create(
                circuit=circuit,
                term_side=CircuitTerminationSideChoices.SIDE_Z,
                location=location,
            ),
        ]

        status = Status.objects.get_for_model(Cable).get(name="Connected")
        cables = [
            Cable.objects.create(
                termination_a=circuit_terminations[0],
                termination_b=interfaces[0],
                status=status,
            ),
            Cable.objects.create(
                termination_a=circuit_terminations[1],
                termination_b=interfaces[1],
                status=status,
            ),
        ]

        request = {
            "path": self._get_url("delete", cables[0]),
            "data": post_data({"confirm": True}),
        }

        termination_ct = ContentType.objects.get_for_model(CircuitTermination)
        interface_ct = ContentType.objects.get_for_model(Interface)

        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertFalse(Cable.objects.filter(pk=cables[0].pk).exists())

        # Assert the wrong CablePath did not get deleted
        # TODO: Remove pylint disable after issue is resolved (see: https://github.com/PyCQA/pylint/issues/7381)
        # pylint: disable=unsupported-binary-operation
        cable_path_1 = CablePath.objects.filter(
            Q(origin_type=termination_ct, origin_id=circuit_terminations[0].pk)
            | Q(origin_type=interface_ct, origin_id=interfaces[0].pk)
            | Q(
                destination_type=termination_ct,
                destination_id=circuit_terminations[0].pk,
            )
            | Q(destination_type=interface_ct, destination_id=interfaces[0].pk)
        )
        # pylint: enable=unsupported-binary-operation
        self.assertFalse(cable_path_1.exists())

        # TODO: Remove pylint disable after issue is resolved (see: https://github.com/PyCQA/pylint/issues/7381)
        # pylint: disable=unsupported-binary-operation
        cable_path_2 = CablePath.objects.filter(
            Q(origin_type=termination_ct, origin_id=circuit_terminations[1].pk)
            | Q(origin_type=interface_ct, origin_id=interfaces[1].pk)
            | Q(
                destination_type=termination_ct,
                destination_id=circuit_terminations[1].pk,
            )
            | Q(destination_type=interface_ct, destination_id=interfaces[1].pk)
        )
        # pylint: enable=unsupported-binary-operation
        self.assertTrue(cable_path_2.exists())

    def test_cable_detail_view_breakout_vs_standard_branches(self):
        """Cable detail template branches on `object.cable_type` (and `.is_breakout`) - verify both cases."""
        self.add_permissions("dcim.view_cable")

        standard_cable = Cable.objects.filter(cable_type__isnull=True).first()
        breakout_cable = Cable.objects.filter(cable_type__isnull=False).first()
        self.assertIsNotNone(standard_cable)
        self.assertIsNotNone(breakout_cable)

        # Markers that should appear only on a breakout cable's detail page.
        breakout_only_markers = (
            self.breakout_cable_type.name,  # The cable_type field is shown only when present.
            "Lane Mapping",  # The lane-mapping diagram card is only rendered for breakouts.
            ">A1<",  # Connector labels (e.g. "A1") are added only in the breakout branch.
        )

        standard_body = self.client.get(standard_cable.get_absolute_url()).content.decode()
        for marker in breakout_only_markers:
            self.assertNotIn(marker, standard_body, msg=f"Standard cable detail unexpectedly contained {marker!r}")

        breakout_body = self.client.get(breakout_cable.get_absolute_url()).content.decode()
        for marker in breakout_only_markers:
            self.assertIn(marker, breakout_body, msg=f"Breakout cable detail missing expected {marker!r}")

    def test_cable_detail_view_shows_connectors_for_symmetric_multi_connector_cable(self):
        """A 2x2 cable (multi-connector, not a breakout) shows connector labels on its detail page."""
        self.add_permissions("dcim.view_cable")
        symmetric_type = CableType.objects.create(name="Cable View 2x2", a_connectors=2, b_connectors=2, total_lanes=2)
        self.assertFalse(symmetric_type.is_breakout)
        interface_a, interface_b = Interface.objects.filter(cable_termination__isnull=True).exclude(
            type__in=NONCONNECTABLE_IFACE_TYPES
        )[:2]
        cable = Cable.objects.create(
            termination_a=interface_a,
            termination_b=interface_b,
            cable_type=symmetric_type,
            status=Status.objects.get_for_model(Cable).first(),
        )

        body = self.client.get(cable.get_absolute_url()).content.decode()

        for marker in (">A1<", ">B1<", "2A &rarr; 2B"):
            self.assertIn(marker, body, msg=f"Symmetric cable detail missing expected {marker!r}")

    def test_cable_list_renders_multi_termination_columns_for_breakout_cable(self):
        """For a breakout cable, the `terminations_a`/`terminations_b` columns render every termination on each side."""
        self.add_permissions("dcim.view_cable")
        location = Location.objects.first()
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(model="multi-term-device-type", manufacturer=manufacturer)
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        interface_status = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).first()

        device = Device.objects.create(
            name="multi-term-device",
            location=location,
            device_type=devicetype,
            role=devicerole,
            status=devicestatus,
        )
        trunk = Interface.objects.create(device=device, name="multitrunk-iface", status=interface_status)
        lane1 = Interface.objects.create(device=device, name="multilane-1-iface", status=interface_status)
        lane2 = Interface.objects.create(device=device, name="multilane-2-iface", status=interface_status)

        breakout_type = CableType.objects.create(
            name="multi-term breakout 1x4", a_connectors=1, b_connectors=4, total_lanes=4
        )
        cable = Cable(
            termination_a=trunk,
            termination_b=lane1,
            cable_type=breakout_type,
            status=cable_status,
        )
        cable.save()
        cable.add_termination(lane2, "B", connector=2)

        # The list view defers table rendering to a follow-up HTMX request (`hx-trigger="load"`);
        # the initial response contains just the shell. Fetch the HTMX-table partial directly.
        response = self.client.get(reverse("dcim:cable_list"), headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        # Trunk side renders the (single) A-side termination.
        self.assertIn("multitrunk-iface", body)
        # Both fan-out lane interfaces render in the B-side multi-termination column.
        self.assertIn("multilane-1-iface", body)
        self.assertIn("multilane-2-iface", body)

    # `dcim:<port>_connect` URL redirects → `cable_add` with the A-side identity and optional
    # B-side type pre-selection.

    def test_interface_connect_redirect_includes_termination_b_type(self):
        """The connect URL should redirect to cable_add with termination_b_type in the query string."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        url = reverse(
            "dcim:interface_connect",
            kwargs={"termination_a_id": iface.pk, "termination_b_type": "console-server-port"},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("termination_b_type=dcim.consoleserverport", response["Location"])
        self.assertIn(f"termination_a_id={iface.pk}", response["Location"])
        self.assertIn("termination_a_type=dcim.interface", response["Location"])

    def test_interface_connect_redirect_circuit_termination_b_type(self):
        """B-side type lookup must handle non-`dcim` apps (e.g. circuits.CircuitTermination)."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        url = reverse(
            "dcim:interface_connect",
            kwargs={"termination_a_id": iface.pk, "termination_b_type": "circuit-termination"},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("termination_b_type=circuits.circuittermination", response["Location"])

    def test_interface_connect_unknown_b_type_returns_400(self):
        """An unrecognized `termination_b_type` returns 400 rather than silently falling through."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        url = reverse(
            "dcim:interface_connect",
            kwargs={"termination_a_id": iface.pk, "termination_b_type": "totally-bogus"},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Unknown termination_b_type", response.content)

    def test_interface_connect_redirect_forwards_safe_return_url(self):
        """`?return_url=<safe>` in the request is forwarded into the redirect's query string so
        the cable_add form can route the user back after save."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        url = reverse(
            "dcim:interface_connect",
            kwargs={"termination_a_id": iface.pk, "termination_b_type": "console-server-port"},
        )
        response = self.client.get(url, {"return_url": "/dcim/devices/"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("return_url=", response["Location"])
        self.assertIn("dcim%2Fdevices%2F", response["Location"])

    def test_interface_connect_redirect_drops_unsafe_return_url(self):
        """An unsafe `return_url` (different host) is silently dropped — only same-host URLs
        survive the `url_has_allowed_host_and_scheme` check."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        url = reverse(
            "dcim:interface_connect",
            kwargs={"termination_a_id": iface.pk, "termination_b_type": "console-server-port"},
        )
        response = self.client.get(url, {"return_url": "https://evil.example.com/"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("return_url=", response["Location"])

    def test_cable_create_view_missing_kwargs_returns_400(self):
        """Direct invocation with missing `termination_a_type`/`termination_a_id` returns 400.
        The URL patterns always supply both, so this only fires for programmatic misuse."""
        request = RequestFactory().get("/")
        request.user = self.user
        response = CableCreateView.as_view()(request)  # no kwargs
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"termination_a_type and termination_a_id must be provided", response.content)

    def test_cable_add_preselects_b_side_type_from_termination_b_type_param(self):
        """The cable add form should preselect the B-side type dropdown when `termination_b_type` is provided."""
        self.user.is_superuser = True
        self.user.save()
        iface = Interface.objects.first()
        response = self.client.get(
            reverse("dcim:cable_add"),
            {
                "termination_a_type": "dcim.interface",
                "termination_a_id": str(iface.pk),
                "termination_b_type": "dcim.consoleserverport",
            },
        )
        self.assertEqual(response.status_code, 200)
        # Form's first B-side connector should default to consoleserverport.
        form = response.context["form"]
        self.assertEqual(form.initial.get("b_conn_1_type"), "consoleserverport")

    # HTMX endpoint `dcim:cable_lane_side_fields` — re-renders the parent + termination fields
    # for a single lane side when the type dropdown changes. Depends only on the URL query
    # string; no cable instance is involved.

    def _lane_side_fields_url(self):
        return reverse("dcim:cable_lane_side_fields")

    def test_lane_side_fields_defaults_to_a_side_connector_1_interface(self):
        """No query params → A-side connector-1 fields for the default 'interface' type."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_side_fields_url())
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIn("a_conn_1_parent", form.fields)
        self.assertIn("a_conn_1_termination", form.fields)
        self.assertEqual(response.context["parent_field"], "a_conn_1_parent")
        self.assertEqual(response.context["term_field"], "a_conn_1_termination")
        # The interface termination type uses a Device parent.
        self.assertEqual(form.fields["a_conn_1_parent"].label, "Device")

    def test_lane_side_fields_honors_side_and_connector_query_params(self):
        """`side=b&connector=3` switches the field-name prefix to `b_conn_3_*`."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_side_fields_url(), {"side": "b", "connector": "3"})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIn("b_conn_3_parent", form.fields)
        self.assertIn("b_conn_3_termination", form.fields)
        self.assertEqual(response.context["parent_field"], "b_conn_3_parent")
        self.assertEqual(response.context["term_field"], "b_conn_3_termination")

    def test_lane_side_fields_uses_prefixed_type_param_to_pick_termination_type(self):
        """`<prefix>_type=powerport` selects the PowerPort termination config (label "Power Port")."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(
            self._lane_side_fields_url(),
            {"side": "b", "connector": "1", "b_conn_1_type": "powerport"},
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.fields["b_conn_1_termination"].label, "Power Port")

    def test_lane_side_fields_non_device_termination_type_uses_correct_parent_model(self):
        """`circuittermination` swaps the parent type from Device to Circuit."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_side_fields_url(), {"a_conn_1_type": "circuittermination"})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.fields["a_conn_1_parent"].label, "Circuit")
        self.assertEqual(form.fields["a_conn_1_termination"].label, "Termination")

    def test_lane_side_fields_unknown_termination_type_raises(self):
        """An unknown `<prefix>_type` reaches `CableTerminationFieldSet.get_fields`, which raises
        ValueError (500). Documents the current behavior."""
        self.add_permissions("dcim.view_cable")
        with self.assertRaises(ValueError):
            self.client.get(self._lane_side_fields_url(), {"a_conn_1_type": "bogus"})

    def test_lane_side_fields_requires_view_permission(self):
        """Unauthenticated/unauthorized users get 403."""
        response = self.client.get(self._lane_side_fields_url())
        self.assertEqual(response.status_code, 403)

    # HTMX endpoints `dcim:cable_lane_form_new` (no cable yet) and `dcim:cable_lane_form`
    # (existing cable) — both delegate to `_render_lane_form`, feeding GET parameters into a
    # `CableForm` and rendering the lane partial.

    def _lane_form_new_url(self):
        return reverse("dcim:cable_lane_form_new")

    def _lane_form_detail_url(self, cable):
        return reverse("dcim:cable_lane_form", kwargs={"pk": cable.pk})

    def test_lane_form_new_defaults_to_1x1_layout(self):
        """With no GET params, the rendered form is a standard non-breakout 1x1 layout."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_form_new_url())
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIsNone(form.connection_info["cable_type"])
        self.assertEqual(len(form.connection_info["a_side"]), 1)
        self.assertEqual(len(form.connection_info["b_side"]), 1)

    def test_lane_form_new_with_cable_type_renders_breakout_layout(self):
        """`?cable_type=<pk>` shapes the lane layout per the referenced CableType."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_form_new_url(), {"cable_type": str(self.breakout_cable_type.pk)})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIsNotNone(form.connection_info["cable_type"])
        # The fixture's `breakout_cable_type` is 1x2.
        self.assertEqual(len(form.connection_info["a_side"]), 1)
        self.assertEqual(len(form.connection_info["b_side"]), 2)

    def test_lane_form_new_with_termination_a_prefills_a_side(self):
        """`?termination_a_type=...&termination_a_id=...` pre-fills the A-side connector."""
        self.add_permissions("dcim.view_cable")
        iface = Interface.objects.first()
        response = self.client.get(
            self._lane_form_new_url(),
            {"termination_a_type": "dcim.interface", "termination_a_id": str(iface.pk)},
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.initial.get("a_conn_1_type"), "interface")
        self.assertEqual(form.initial.get("a_conn_1_termination"), iface.pk)

    def test_lane_form_new_with_termination_b_type_sets_b_side_default(self):
        """`?termination_b_type=dcim.consoleserverport` pre-selects the B-side type dropdown."""
        self.add_permissions("dcim.view_cable")
        response = self.client.get(self._lane_form_new_url(), {"termination_b_type": "dcim.consoleserverport"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].initial.get("b_conn_1_type"), "consoleserverport")

    def test_lane_form_new_requires_view_permission(self):
        response = self.client.get(self._lane_form_new_url())
        self.assertEqual(response.status_code, 403)

    def test_lane_form_detail_uses_instance_cable_type(self):
        """Existing cable with no live-preview override in the query string: the saved `cable_type` drives layout."""
        self.add_permissions("dcim.view_cable")
        breakout_cable = Cable.objects.filter(cable_type__isnull=False).first()
        response = self.client.get(self._lane_form_detail_url(breakout_cable))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIsNotNone(form.connection_info["cable_type"])
        # Fixture's breakout is 1x2 → 2 B-side connectors.
        self.assertEqual(len(form.connection_info["b_side"]), 2)
        self.assertEqual(form.instance.pk, breakout_cable.pk)

    def test_lane_form_detail_cable_type_override_via_get_param(self):
        """GET cable_type=... in the HTMX request wins out over the saved value on the instance."""
        self.add_permissions("dcim.view_cable")
        breakout_cable = Cable.objects.filter(cable_type__isnull=False).first()  # saved 1x2
        override_type = CableType.objects.create(
            name="Cable View 1x4 override", a_connectors=1, b_connectors=4, total_lanes=4
        )
        response = self.client.get(self._lane_form_detail_url(breakout_cable), {"cable_type": str(override_type.pk)})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        # Override (1x4) wins over saved (1x2) — 4 B-side connectors rendered.
        self.assertEqual(len(form.connection_info["b_side"]), 4)

    def test_lane_form_detail_cable_type_cleared_via_get_param_renders_non_breakout(self):
        """GET cable_type= (empty, cleared select menu) also wins out in HTMX request."""
        self.add_permissions("dcim.view_cable")
        breakout_cable = Cable.objects.filter(cable_type__isnull=False).first()
        response = self.client.get(self._lane_form_detail_url(breakout_cable), {"cable_type": ""})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIsNone(form.connection_info["cable_type"])
        self.assertEqual(len(form.connection_info["b_side"]), 1)

    def test_lane_form_detail_requires_view_permission(self):
        breakout_cable = Cable.objects.filter(cable_type__isnull=False).first()
        response = self.client.get(self._lane_form_detail_url(breakout_cable))
        self.assertEqual(response.status_code, 403)


class ConsoleConnectionsTestCase(ViewTestCases.ListObjectsViewTestCase):
    """
    Test the ConsoleConnectionsListView.
    """

    def _get_base_url(self):
        return "dcim:console_connections_{}"

    def _get_queryset(self):
        # Reuse the view's own definition so the base tests operate on exactly what the table renders.
        return ConsoleConnectionsListView.queryset

    def get_instance_display_strings(self, instance):
        # Assert the peer-side (B) columns actually render, not just that the view returns 200.
        # Guards nautobot#9341, where they silently degraded to the em-dash placeholder.
        strings = super().get_instance_display_strings(instance)
        peer = instance.connected_endpoint
        if peer is not None:  # a path dead-ending on a rear port has no destination
            strings.append(peer.get_absolute_url())
        return strings

    def get_list_url(self):
        return "/dcim/console-connections/"

    def get_title(self):
        return "Console Connections"

    def get_list_view(self):
        return ConsoleConnectionsListView

    model = ConsolePort
    filterset = ConsoleConnectionFilterSet

    @classmethod
    def setUpTestData(cls):
        device_1 = create_test_device("Device 1")
        device_2 = create_test_device("Device 2")

        serverports = (
            ConsoleServerPort.objects.create(device=device_2, name="Console Server Port 1"),
            ConsoleServerPort.objects.create(device=device_2, name="Console Server Port 2"),
        )
        rearport = RearPort.objects.create(device=device_2, type=PortTypeChoices.TYPE_8P8C)

        consoleports = (
            ConsolePort.objects.create(device=device_1, name="Console Port 1"),
            ConsolePort.objects.create(device=device_1, name="Console Port 2"),
            ConsolePort.objects.create(device=device_1, name="Console Port 3"),
        )
        status_connected = Status.objects.get(name="Connected")

        Cable.objects.create(
            termination_a=consoleports[0],
            termination_b=serverports[0],
            status=status_connected,
        )
        Cable.objects.create(
            termination_a=consoleports[1],
            termination_b=serverports[1],
            status=status_connected,
        )
        Cable.objects.create(
            termination_a=consoleports[2],
            termination_b=rearport,
            status=status_connected,
        )


class PowerConnectionsTestCase(ViewTestCases.ListObjectsViewTestCase):
    """
    Test the PowerConnectionsListView.
    """

    def _get_base_url(self):
        return "dcim:power_connections_{}"

    def _get_queryset(self):
        # Reuse the view's own definition so the base tests operate on exactly what the table renders.
        return PowerConnectionsListView.queryset

    def get_instance_display_strings(self, instance):
        # Assert the peer-side (B) columns actually render, not just that the view returns 200.
        # Guards nautobot#9341, where they silently degraded to the em-dash placeholder.
        strings = super().get_instance_display_strings(instance)
        peer = instance.connected_endpoint
        if peer is not None:  # a path dead-ending on a rear port has no destination
            strings.append(peer.get_absolute_url())
        return strings

    def get_list_url(self):
        return "/dcim/power-connections/"

    def get_title(self):
        return "Power Connections"

    def get_list_view(self):
        return PowerConnectionsListView

    model = PowerPort
    filterset = PowerConnectionFilterSet

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        device_1 = create_test_device("Device 1")
        device_2 = create_test_device("Device 2")

        powerports = (
            PowerPort.objects.create(device=device_1, name="Power Port 1"),
            PowerPort.objects.create(device=device_1, name="Power Port 2"),
            PowerPort.objects.create(device=device_1, name="Power Port 3"),
        )

        poweroutlets = (
            PowerOutlet.objects.create(device=device_2, name="Power Outlet 1"),
            PowerOutlet.objects.create(device=device_2, name="Power Outlet 2"),
        )

        powerpanel = PowerPanel.objects.create(location=location, name="Power Panel 1")
        pf_status = Status.objects.get_for_model(PowerFeed).first()
        powerfeed = PowerFeed.objects.create(power_panel=powerpanel, name="Power Feed 1", status=pf_status)

        status_connected = Status.objects.get(name="Connected")

        Cable.objects.create(
            termination_a=powerports[2],
            termination_b=powerfeed,
            status=status_connected,
        )
        # Creating a PowerOutlet with a PowerPort via the ORM does *not* automatically cable the two together. Bug?
        Cable.objects.create(
            termination_a=powerports[0],
            termination_b=poweroutlets[0],
            status=status_connected,
        )
        Cable.objects.create(
            termination_a=powerports[1],
            termination_b=poweroutlets[1],
            status=status_connected,
        )


class InterfaceConnectionsTestCase(ViewTestCases.ListObjectsViewTestCase):
    """
    Test the InterfaceConnectionsListView, which is backed by a CablePath queryset internally but
    presents Interface-to-Interface connections as table rows.
    """

    def _get_base_url(self):
        return "dcim:interface_connections_{}"

    def _get_queryset(self):
        # The list view returns canonical CablePath rows; reuse the view's own definition so
        # count/index-based base assertions align with what the table renders.
        return InterfaceConnectionsListView.base_queryset()

    def get_list_url(self):
        return "/dcim/interface-connections/"

    def get_title(self):
        return "Interface Connections"

    def get_list_view(self):
        return InterfaceConnectionsListView

    # `model` drives permission/title in base tests; the view gates on dcim.view_interface.
    model = Interface
    filterset = InterfaceConnectionFilterSet

    def get_display_verbose_name_plural(self):
        # The list view's underlying queryset is over CablePath; the rendered banner / empty
        # state reflect that even though `self.model` is Interface.
        return CablePath._meta.verbose_name_plural

    def get_instance_display_text_content(self, instance):
        # The table renders the origin/destination interface names as linkified text.
        return [instance.origin.name, instance.destination.name]

    def get_instance_display_strings(self, instance):
        # The table also links to the origin/destination interface detail URLs.
        return [instance.origin.get_absolute_url(), instance.destination.get_absolute_url()]

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.first()

        cls.device_1 = create_test_device("Device 1")
        cls.device_2 = create_test_device("Device 2")
        cls.device_3 = create_test_device("Device 3")

        interface_status = Status.objects.get_for_model(Interface).first()
        interface_role = Role.objects.get_for_model(Interface).first()
        cls.interfaces = (
            Interface.objects.create(
                device=cls.device_1,
                name="Interface A1",
                type=InterfaceTypeChoices.TYPE_1GE_SFP,
                status=interface_status,
                role=interface_role,
            ),
            Interface.objects.create(
                device=cls.device_1,
                name="Interface A2",
                type=InterfaceTypeChoices.TYPE_1GE_SFP,
                status=interface_status,
                role=interface_role,
            ),
            Interface.objects.create(
                device=cls.device_1,
                name="Interface A3",
                type=InterfaceTypeChoices.TYPE_1GE_SFP,
                status=interface_status,
            ),
        )

        cls.device_2_interface = Interface.objects.create(
            device=cls.device_2,
            name="Interface A1",
            type=InterfaceTypeChoices.TYPE_1GE_SFP,
            status=interface_status,
            role=interface_role,
        )
        cls.device_3_interface = Interface.objects.create(
            device=cls.device_3,
            name="Interface A1",
            type=InterfaceTypeChoices.TYPE_1GE_SFP,
            status=interface_status,
            role=interface_role,
        )
        rearport = RearPort.objects.create(device=cls.device_2, type=PortTypeChoices.TYPE_8P8C)

        provider = Provider.objects.first()
        circuittype = CircuitType.objects.first()
        circuit_status = Status.objects.get_for_model(Circuit).first()
        circuit = Circuit.objects.create(
            cid="Circuit 1",
            provider=provider,
            circuit_type=circuittype,
            status=circuit_status,
        )
        circuittermination = CircuitTermination.objects.create(
            circuit=circuit,
            term_side=CircuitTerminationSideChoices.SIDE_A,
            location=location,
        )

        connected = Status.objects.get(name="Connected")

        # iface↔iface connections (these show in the connection list)
        Cable.objects.create(
            termination_a=cls.interfaces[0],
            termination_b=cls.device_2_interface,
            status=connected,
        )
        Cable.objects.create(
            termination_a=cls.interfaces[1],
            termination_b=cls.device_3_interface,
            status=connected,
        )
        # Non-iface↔iface connection (does not show in the iface connection list)
        Cable.objects.create(
            termination_a=cls.interfaces[2],
            termination_b=circuittermination,
            status=connected,
        )
        # Reference the rearport so the var stays used (and to exercise non-iface termination creation).
        cls.rearport = rearport

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_list_objects_filtered(self):
        """Filter by device_id; the connection surfaces whether the matching device is on the A or B side."""
        response = self.client.get(
            f"{self._get_url('list')}?device_id={self.device_2.pk}", headers={"HX-Request": "true"}
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        # Exactly one iface↔iface connection involves device_2.
        self.assertEqual(content.count("<tr "), 1)
        self.assertIn(self.device_2_interface.get_absolute_url(), content, msg=content)
        # The other iface↔iface connection (device_1 ↔ device_3) should be absent.
        self.assertNotIn(self.device_3_interface.get_absolute_url(), content, msg=content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_list_objects_with_constrained_permission(self):
        """
        Constrained-permission test rewritten for the CablePath-backed list view.

        The base test grants Interface object-permission for `instance1.pk` only; the connection
        view filters out connections where the user can't see EITHER endpoint, so we grant view
        permission for both endpoint interfaces of one connection and assert that connection's
        peer interface URL appears in the rendered table while the other connection's does not.
        """
        connection1, connection2 = self._get_queryset().all()[:2]
        visible_origin = connection1.origin
        visible_destination = connection1.destination
        hidden_origin = connection2.origin
        hidden_destination = connection2.destination

        obj_perm = ObjectPermission(
            name="Visible-connection test permission",
            constraints={"pk__in": [visible_origin.pk, visible_destination.pk]},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Interface))

        # HTMX request for table content: only the visible connection should render.
        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn(visible_origin.get_absolute_url(), content, msg=content)
        self.assertIn(visible_destination.get_absolute_url(), content, msg=content)
        self.assertNotIn(hidden_origin.get_absolute_url(), content, msg=content)
        self.assertNotIn(hidden_destination.get_absolute_url(), content, msg=content)

        # Non-HTMX request for the page structure should also succeed.
        response = self.client.get(self._get_url("list"))
        self.assertHttpStatus(response, 200)
        # Connections list view has no import action.
        page_content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn('id="import-button"', page_content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_breakout_cable_lanes_are_grouped(self):
        """A breakout cable's lanes are canonicalized onto the A side and clustered.

        The trunk interface becomes the origin of all N lanes (shown once, blanked on continuation
        rows), each fan-out endpoint appears on its own consecutive row on the B side, and the reverse
        (leaf-origin) CablePaths are dropped from the list.
        """
        status_active = Status.objects.get_for_model(Interface).first()
        cable_status = Status.objects.get_for_model(Cable).get(name="Connected")
        local = create_test_device("Breakout Trunk Device")
        remote = create_test_device("Breakout Leaf Device")
        breakout_type = CableType.objects.create(
            name="1x4 breakout (connections list)", a_connectors=1, b_connectors=4, total_lanes=4
        )
        trunk = Interface.objects.create(
            device=local, name="Trunk", type=InterfaceTypeChoices.TYPE_40GE_QSFP_PLUS, status=status_active
        )
        leaves = [Interface.objects.create(device=remote, name=f"Leaf {i}", status=status_active) for i in range(1, 5)]
        cable = Cable(termination_a=trunk, termination_b=leaves[0], cable_type=breakout_type, status=cable_status)
        cable.save()
        for connector, leaf in enumerate(leaves[1:], start=2):
            cable.add_termination(leaf, "B", connector=connector)

        iface_ct = ContentType.objects.get_for_model(Interface)
        leaf_pks = [leaf.pk for leaf in leaves]

        # Stored flags: the four trunk-origin lanes fan out; the reverse leaf-origin rows do not (but
        # their destination -- the trunk -- does).
        trunk_paths = CablePath.objects.filter(origin_type=iface_ct, origin_id=trunk.pk)
        self.assertEqual(trunk_paths.count(), 4)
        self.assertTrue(all(p.origin_fans_out and not p.destination_fans_out for p in trunk_paths))
        for leaf in leaves:
            leaf_path = CablePath.objects.get(origin_type=iface_ct, origin_id=leaf.pk)
            self.assertFalse(leaf_path.origin_fans_out)
            self.assertTrue(leaf_path.destination_fans_out)

        # Canonical queryset keeps exactly the four trunk-origin lanes for this breakout, ordered and
        # numbered by peer_connector; no canonical row has a leaf interface on the A side.
        breakout_rows = list(InterfaceConnectionsListView.base_queryset().filter(origin_id=trunk.pk))
        self.assertEqual(len(breakout_rows), 4)
        self.assertEqual([row.group_row for row in breakout_rows], [1, 2, 3, 4])
        self.assertFalse(InterfaceConnectionsListView.base_queryset().filter(origin_id__in=leaf_pks).exists())

        # Rendered table: the trunk interface link appears once (A side, blanked on continuation rows),
        # while all four fan-out endpoints appear (B side).
        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertEqual(content.count(trunk.get_absolute_url()), 1, msg=content)
        for leaf in leaves:
            self.assertIn(leaf.get_absolute_url(), content, msg=content)


class VirtualChassisTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = VirtualChassis

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()

        cls.devices = [
            Device.objects.create(
                device_type=device_type,
                role=device_role,
                status=device_status,
                name=f"Device {num}",
                location=location,
            )
            for num in range(1, 13)
        ]

        # Create three VirtualChassis with three members each
        vc1 = VirtualChassis.objects.create(name="VC1", master=cls.devices[0], domain="domain-1")
        Device.objects.filter(pk=cls.devices[0].pk).update(virtual_chassis=vc1, vc_position=1)
        Device.objects.filter(pk=cls.devices[1].pk).update(virtual_chassis=vc1, vc_position=2)
        Device.objects.filter(pk=cls.devices[2].pk).update(virtual_chassis=vc1, vc_position=3)
        vc2 = VirtualChassis.objects.create(name="VC2", master=cls.devices[3], domain="domain-2")
        Device.objects.filter(pk=cls.devices[3].pk).update(virtual_chassis=vc2, vc_position=1)
        Device.objects.filter(pk=cls.devices[4].pk).update(virtual_chassis=vc2, vc_position=2)
        Device.objects.filter(pk=cls.devices[5].pk).update(virtual_chassis=vc2, vc_position=3)
        vc3 = VirtualChassis.objects.create(name="VC3", master=cls.devices[6], domain="domain-3")
        Device.objects.filter(pk=cls.devices[6].pk).update(virtual_chassis=vc3, vc_position=1)
        Device.objects.filter(pk=cls.devices[7].pk).update(virtual_chassis=vc3, vc_position=2)
        Device.objects.filter(pk=cls.devices[8].pk).update(virtual_chassis=vc3, vc_position=3)

        cls.form_data = {
            "name": "VC4",
            "domain": "domain-4",
            # Management form data for VC members
            "form-TOTAL_FORMS": 0,
            "form-INITIAL_FORMS": 3,
            "form-MIN_NUM_FORMS": 0,
            "form-MAX_NUM_FORMS": 1000,
        }

        cls.bulk_edit_data = {
            "domain": "domain-x",
        }

    def test_device_interfaces_count_correct(self):
        """
        This checks whether the other memebers' interfaces are included in the
        interfaces tab of the master device and whether the interface count on the tab header is
        rendered correctly.
        """
        self.user.is_superuser = True
        self.user.save()
        interface_status = Status.objects.get_for_model(Interface).first()
        Interface.objects.create(device=self.devices[0], name="eth0", status=interface_status)
        Interface.objects.create(device=self.devices[0], name="eth1", status=interface_status)
        Interface.objects.create(device=self.devices[1], name="device 1 interface 1", status=interface_status)
        Interface.objects.create(device=self.devices[1], name="device 1 interface 2", status=interface_status)
        Interface.objects.create(device=self.devices[2], name="device 2 interface 1", status=interface_status)
        Interface.objects.create(device=self.devices[2], name="device 2 interface 2", status=interface_status)
        response = self.client.get(reverse("dcim:device_interfaces", kwargs={"pk": self.devices[0].pk}))
        self.assertBodyContains(response, 'Interfaces <span class="badge bg-primary">6</span>')
        self.assertBodyContains(response, "device 1 interface 1")
        self.assertBodyContains(response, "device 1 interface 2")
        self.assertBodyContains(response, "device 2 interface 1")
        self.assertBodyContains(response, "device 2 interface 2")

    def test_device_column_visible(self):
        """
        This checks whether the device column on a device's interfaces
        list is visible if the device is the master in a virtual chassis
        """
        self.user.is_superuser = True
        self.user.save()
        interface_status = Status.objects.get_for_model(Interface).first()
        Interface.objects.create(device=self.devices[0], name="eth0", status=interface_status)
        Interface.objects.create(device=self.devices[0], name="eth1", status=interface_status)
        response = self.client.get(reverse("dcim:device_interfaces", kwargs={"pk": self.devices[0].pk}))
        self.assertBodyContains(
            response,
            '<th aria-sort="none" scope="col" class="orderable"><a href="?sort=device">Device<span class="visually-hidden">activate to sort ascending</span></a></th>',
            html=True,
        )

    def test_device_column_not_visible(self):
        """
        This checks whether the device column on a device's interfaces
        list isn't visible if the device is not the master in a virtual chassis
        """
        self.user.is_superuser = True
        self.user.save()
        interface_status = Status.objects.get_for_model(Interface).first()
        Interface.objects.create(device=self.devices[1], name="eth2", status=interface_status)
        Interface.objects.create(device=self.devices[1], name="eth3", status=interface_status)
        response = self.client.get(reverse("dcim:device_interfaces", kwargs={"pk": self.devices[1].pk}))
        self.assertNotIn(
            '<th aria-sort="none" scope="col" class="orderable"><a href="?sort=device">Device<span class="visually-hidden">activate to sort ascending</span></a></th>',
            strip_spaces_between_tags(extract_page_body(response.content.decode(response.charset))),
        )
        # Sanity check:
        self.assertBodyContains(
            response,
            '<th aria-sort="ascending" scope="col" class="asc orderable"><a href="?sort=-name">Name<span aria-hidden="true" class="mdi mdi-arrow-up-thin"></span><span class="visually-hidden">activate to sort descending</span></a></th>',
            html=True,
        )

    def test_set_master_after_adding_member(self):
        """Ensure master can be set for a member that was added via the Add Member flow."""
        self.add_permissions(
            "dcim.view_device",
            "dcim.view_virtualchassis",
            "dcim.change_virtualchassis",
            "dcim.change_device",
        )

        # Create VC
        vc = VirtualChassis.objects.create(name="VC-test", domain="domain-test")

        # Simulate adding a member via the separate "add-member" flow by creating the device with virtual_chassis
        member = Device.objects.create(
            device_type=self.devices[0].device_type,
            role=self.devices[0].role,
            status=self.devices[0].status,
            name="separately-added-device",
            location=self.devices[0].location,
            virtual_chassis=vc,
            vc_position=1,
        )

        # Now edit the VC and set the master to the existing member
        payload_data = {
            "name": vc.name,
            "domain": vc.domain,
            "master": str(member.pk),
            # no members formset rows are required because the member already exists
            "form-TOTAL_FORMS": "0",
            "form-INITIAL_FORMS": "0",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
        }

        url = reverse("dcim:virtualchassis_edit", kwargs={"pk": vc.pk})
        self.client.post(url, data=payload_data, follow=True)

        vc.refresh_from_db()
        self.assertEqual(vc.master, member)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_add_member_add_another(self):
        """With `_addanother`, adding a member redirects back to the add-member form, keeping its query string."""
        self.add_permissions("dcim.change_virtualchassis", "dcim.change_device")
        vc = VirtualChassis.objects.get(name="VC1")
        device = self.devices[9]
        url = f"{reverse('dcim:virtualchassis_add_member', kwargs={'pk': vc.pk})}?location={device.location.pk}"
        response = self.client.post(
            url, data={"device": device.pk, "vc_position": 4, "vc_priority": "", "_addanother": ""}
        )
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, url)
        device.refresh_from_db()
        self.assertEqual(device.virtual_chassis, vc)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_add_member_requires_change_permission_on_device(self):
        vc = VirtualChassis.objects.get(name="VC1")
        permitted_device, forbidden_device = self.devices[9], self.devices[10]
        self.add_permissions("dcim.change_virtualchassis", "dcim.view_virtualchassis", "dcim.view_device")
        url = reverse("dcim:virtualchassis_add_member", kwargs={"pk": vc.pk})
        self.assertNotContains(self.client.get(vc.get_absolute_url()), url)
        self.assertHttpStatus(self.client.get(url), 403)

        self.add_permissions("dcim.change_device", constraints={"pk": str(permitted_device.pk)})
        self.assertContains(self.client.get(vc.get_absolute_url()), url)

        for device, vc_position, expected_status in ((forbidden_device, 5, 200), (permitted_device, 4, 302)):
            with self.subTest(device=device.name):
                response = self.client.post(
                    url, data={"device": device.pk, "vc_position": vc_position, "vc_priority": ""}
                )
                self.assertHttpStatus(response, expected_status)
                device.refresh_from_db()
                self.assertEqual(device.virtual_chassis == vc, expected_status == 302)


class PowerPanelTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = PowerPanel
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]
        rackgroups = (
            RackGroup.objects.create(name="Rack Group 1", location=locations[0]),
            RackGroup.objects.create(name="Rack Group 2", location=locations[1]),
        )

        PowerPanel.objects.create(location=locations[0], rack_group=rackgroups[0], name="Power Panel 1")
        PowerPanel.objects.create(location=locations[0], rack_group=rackgroups[0], name="Power Panel 2")
        PowerPanel.objects.create(location=locations[0], rack_group=rackgroups[0], name="Power Panel 3")

        cls.form_data = {
            "location": locations[1].pk,
            "rack_group": rackgroups[1].pk,
            "name": "Power Panel X",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerPanel)],
        }

        cls.bulk_edit_data = {
            "location": locations[1].pk,
            "rack_group": rackgroups[1].pk,
        }


class PowerFeedTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = PowerFeed
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        # Assign location generated to the class object for use later.
        cls.location = location

        powerpanels = (
            PowerPanel.objects.create(location=location, name="Power Panel 1"),
            PowerPanel.objects.create(location=location, name="Power Panel 2"),
        )

        # Assign power panels generated to the class object for use later.
        cls.powerpanels = powerpanels

        rack_status = Status.objects.get_for_model(Rack).first()
        racks = (
            Rack.objects.create(location=location, name="Rack 1", status=rack_status),
            Rack.objects.create(location=location, name="Rack 2", status=rack_status),
        )

        statuses = Status.objects.get_for_model(PowerFeed)
        cls.status = statuses
        status_planned = statuses[0]

        powerfeed_1 = PowerFeed.objects.create(
            name="Power Feed 1",
            power_panel=powerpanels[0],
            rack=racks[0],
            status=status_planned,
        )
        powerfeed_2 = PowerFeed.objects.create(
            name="Power Feed 2",
            power_panel=powerpanels[0],
            rack=racks[0],
            status=status_planned,
        )
        PowerFeed.objects.create(
            name="Power Feed 3",
            power_panel=powerpanels[0],
            rack=racks[0],
            status=status_planned,
        )

        # Assign power feeds for the tests later
        cls.powerfeeds = (powerfeed_1, powerfeed_2)

        cls.form_data = {
            "name": "Power Feed X",
            "power_panel": powerpanels[1].pk,
            "rack": racks[1].pk,
            "status": status_planned.pk,
            "type": PowerFeedTypeChoices.TYPE_REDUNDANT,
            "supply": PowerFeedSupplyChoices.SUPPLY_DC,
            "phase": PowerFeedPhaseChoices.PHASE_3PHASE,
            "voltage": 100,
            "amperage": 100,
            "max_utilization": 50,
            "comments": "New comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(PowerFeed)],
        }

        cls.bulk_edit_data = {
            "power_panel": powerpanels[1].pk,
            "rack": racks[1].pk,
            "status": status_planned.pk,
            "type": PowerFeedTypeChoices.TYPE_REDUNDANT,
            "supply": PowerFeedSupplyChoices.SUPPLY_DC,
            "phase": PowerFeedPhaseChoices.PHASE_3PHASE,
            "voltage": 100,
            "amperage": 100,
            "max_utilization": 50,
            "comments": "New comments",
        }

    def test_power_feed_detail(self):
        self.add_permissions("dcim.view_powerfeed")
        # Setup base device info
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        device = Device.objects.create(
            device_type=device_type,
            role=device_role,
            status=device_status,
            name="Device1",
            location=self.location,
        )

        powerport = PowerPort.objects.create(device=device, name="Power Port 1")

        powerfeed = self.powerfeeds[0]

        Cable.objects.create(
            termination_a=powerport,
            termination_b=powerfeed,
            status=Status.objects.get(name="Connected"),
        )

        url = reverse("dcim:powerfeed", kwargs={"pk": powerfeed.pk})
        self.assertHttpStatus(self.client.get(url), 200)


class PathTraceViewTestCase(ModelViewTestCase):
    def test_get_cable_path_trace_do_not_throw_error(self):
        """
        Assert selecting a related path in cable trace view loads successfully.

        (https://github.com/nautobot/nautobot/issues/1741)
        """
        self.add_permissions("dcim.view_cable", "dcim.view_rearport")
        active = Status.objects.get(name="Active")
        connected = Status.objects.get(name="Connected")
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        location_type = LocationType.objects.get(name="Campus")
        location = Location.objects.create(location_type=location_type, name="Location 1", status=active)
        device = Device.objects.create(
            device_type=devicetype,
            role=devicerole,
            name="Device 1",
            location=location,
            status=active,
        )
        obj = RearPort.objects.create(device=device, name="Rear Port 1", type=PortTypeChoices.TYPE_8P8C)
        peer_obj = Interface.objects.create(device=device, name="eth0", status=active)
        Cable.objects.create(termination_a=obj, termination_b=peer_obj, label="Cable 1", status=connected)

        url = reverse("dcim:rearport_trace", args=[obj.pk])
        cablepath_id = CablePath.objects.first().id
        response = self.client.get(url + f"?cablepath_id={cablepath_id}")
        self.assertBodyContains(response, "Rear Port 1")
        self.assertBodyContains(response, "eth0")

    def _path_endpoint_setup(self):
        """Build a Device with an interface, returned as `(device, status_active, status_connected)`."""
        active = Status.objects.get(name="Active")
        connected = Status.objects.get(name="Connected")
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="PathTrace DT")
        devicerole = Role.objects.get_for_model(Device).first()
        location_type = LocationType.objects.get(name="Campus")
        location = Location.objects.create(location_type=location_type, name="PathTrace Location", status=active)
        device = Device.objects.create(
            device_type=devicetype, role=devicerole, name="PathTrace Device", location=location, status=active
        )
        return device, active, connected

    def test_pathendpoint_trace_uncabled(self):
        """An uncabled PathEndpoint has no CablePath; `path` is None and `related_paths` is empty."""
        self.add_permissions("dcim.view_cable", "dcim.view_interface")
        device, active, _ = self._path_endpoint_setup()
        interface = Interface.objects.create(device=device, name="uncabled-eth", status=active)

        response = self.client.get(reverse("dcim:interface_trace", args=[interface.pk]))
        self.assertHttpStatus(response, 200)
        self.assertIsNone(response.context["path"])
        self.assertEqual(list(response.context["related_paths"]), [])

    def test_pathendpoint_trace_standard_cable(self):
        """PathEndpoint on a non-breakout cable: `path` resolved via `cable_paths.first()`, no related paths."""
        self.add_permissions("dcim.view_cable", "dcim.view_interface")
        device, active, connected = self._path_endpoint_setup()
        iface_a = Interface.objects.create(device=device, name="standard-a", status=active)
        iface_b = Interface.objects.create(device=device, name="standard-b", status=active)
        Cable.objects.create(termination_a=iface_a, termination_b=iface_b, status=connected)

        response = self.client.get(reverse("dcim:interface_trace", args=[iface_a.pk]))
        self.assertHttpStatus(response, 200)
        path = response.context["path"]
        self.assertIsNotNone(path)
        self.assertEqual(path.origin, iface_a)
        self.assertEqual(list(response.context["related_paths"]), [])

    def test_pathendpoint_trace_breakout_fanout(self):
        """Trunk/lane sides of a breakout cable: validate `related_paths` correctness."""
        self.add_permissions("dcim.view_cable", "dcim.view_interface")
        device, active, connected = self._path_endpoint_setup()
        breakout = CableType.objects.create(name="PathTrace 1x2", a_connectors=1, b_connectors=2, total_lanes=2)
        trunk = Interface.objects.create(device=device, name="trunk", status=active)
        lane1 = Interface.objects.create(device=device, name="lane1", status=active)
        lane2 = Interface.objects.create(device=device, name="lane2", status=active)
        cable = Cable(termination_a=trunk, termination_b=lane1, cable_type=breakout, status=connected)
        cable.save()
        cable.add_termination(lane2, "B", connector=2)

        # Trace from trunk side: both lane paths are surfaced for the fanout selector.
        response = self.client.get(reverse("dcim:interface_trace", args=[trunk.pk]))
        self.assertHttpStatus(response, 200)
        self.assertEqual(len(response.context["related_paths"]), 2)
        self.assertQuerySetEqualAndNotEmpty(
            response.context["related_paths"], CablePath.objects.filter(origin_id=trunk.pk)
        )

        # Trace from lane side
        response = self.client.get(reverse("dcim:interface_trace", args=[lane1.pk]))
        self.assertHttpStatus(response, 200)
        self.assertEqual(list(response.context["related_paths"]), [])
        # The single path on lane1 goes back to the trunk.
        self.assertEqual(response.context["path"].origin, lane1)

    def test_pathendpoint_trace_breakout_subinterface_via_cablepath_id(self):
        """Selecting one lane of a breakout trunk (parent PK + `?cablepath_id=`) traces that lane
        only and renders the trunk's mapped child (sub)interface as the trace origin."""
        self.add_permissions("dcim.view_cable", "dcim.view_interface")
        device, active, connected = self._path_endpoint_setup()
        breakout = CableType.objects.create(name="PathTrace sub 1x2", a_connectors=1, b_connectors=2, total_lanes=2)
        trunk = Interface.objects.create(device=device, name="sub-trunk", status=active)
        child = Interface.objects.create(
            device=device,
            name="sub-trunk.1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            status=active,
            parent_interface=trunk,
            breakout_position=1,
        )
        leaf = Interface.objects.create(device=device, name="sub-leaf", status=active)
        Cable(termination_a=trunk, termination_b=leaf, cable_type=breakout, status=connected).save()

        # The lane's CablePath is one of the trunk's; select it explicitly via cablepath_id.
        lane = child.get_breakout_lane()
        path = next(p for p in trunk.cable_paths.all() if p.peer_connector == lane.far_connector)

        url = reverse("dcim:interface_trace", args=[trunk.pk])
        response = self.client.get(url + f"?cablepath_id={path.pk}")
        self.assertHttpStatus(response, 200)
        # The selected lane is the active path, and the trunk's lane paths are listed to switch between.
        self.assertEqual(response.context["path"], path)
        self.assertIn(path, list(response.context["related_paths"]))
        self.assertBodyContains(response, str(child))
        self.assertBodyContains(response, str(leaf))
        # The page is titled for the subinterface being traced, not the parent trunk in the URL.
        self.assertEqual(response.context["title"], f"Cable Trace for {child}")

    def test_pathendpoint_trace_breakout_subinterface_lists_sibling_paths(self):
        """Tracing one lane of a breakout trunk still lists the trunk's *other* lane paths in
        Related Paths, so a user can switch between subinterfaces from the trace view."""
        self.add_permissions("dcim.view_cable", "dcim.view_interface")
        device, active, connected = self._path_endpoint_setup()
        breakout = CableType.objects.create(
            name="PathTrace siblings 1x2", a_connectors=1, b_connectors=2, total_lanes=2
        )
        trunk = Interface.objects.create(device=device, name="sib-trunk", status=active)
        child1 = Interface.objects.create(
            device=device,
            name="sib-trunk.1",
            type=InterfaceTypeChoices.TYPE_VIRTUAL,
            status=active,
            parent_interface=trunk,
            breakout_position=1,
        )
        leaf1 = Interface.objects.create(device=device, name="sib-leaf1", status=active)
        leaf2 = Interface.objects.create(device=device, name="sib-leaf2", status=active)
        cable = Cable(termination_a=trunk, termination_b=leaf1, cable_type=breakout, status=connected)
        cable.save()
        cable.add_termination(leaf2, "B", connector=2)

        path = child1.get_breakout_lane_cable_path()
        trunk_url = reverse("dcim:interface_trace", args=[trunk.pk])
        response = self.client.get(trunk_url + f"?cablepath_id={path.pk}")
        self.assertHttpStatus(response, 200)
        # Both of the trunk's lane paths are listed even though a single lane is selected.
        self.assertEqual(len(response.context["related_paths"]), 2)
        self.assertQuerySetEqualAndNotEmpty(
            response.context["related_paths"], CablePath.objects.filter(origin_id=trunk.pk)
        )
        self.assertEqual(response.context["path"], path)
        # A link back to the parent trunk's full (all-lanes) trace is offered when a lane is selected.
        self.assertBodyContains(response, "View full trace")

        # On the full trace itself (no cablepath_id), that back-link is not shown.
        response = self.client.get(trunk_url)
        self.assertHttpStatus(response, 200)
        self.assertNotIn("View full trace", extract_page_body(response.content.decode(response.charset)))


class DeviceRedundancyGroupTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = DeviceRedundancyGroup

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(DeviceRedundancyGroup)

        cls.form_data = {
            "name": "DRG χ",
            "failover_strategy": DeviceRedundancyGroupFailoverStrategyChoices.FAILOVER_ACTIVE_PASSIVE,
            "status": statuses[3].pk,
            "local_config_context_data": None,
        }

        cls.bulk_edit_data = {
            "failover_strategy": DeviceRedundancyGroupFailoverStrategyChoices.FAILOVER_ACTIVE_PASSIVE,
            "status": statuses[0].pk,
        }


class InterfaceRedundancyGroupTestCase(ViewTestCases.PrimaryObjectViewTestCase):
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

        locations = Location.objects.filter(location_type=LocationType.objects.get(name="Campus"))[:2]

        devicetypes = DeviceType.objects.all()[:2]

        deviceroles = Role.objects.get_for_model(Device)[:2]

        device_statuses = Status.objects.get_for_model(Device)
        status_active = device_statuses[0]
        device = Device.objects.create(
            name="Device 1",
            location=locations[0],
            device_type=devicetypes[0],
            role=deviceroles[0],
            status=status_active,
        )
        intf_status = Status.objects.get_for_model(Interface).first()
        intf_role = Role.objects.get_for_model(Interface).first()
        cls.interfaces = (
            Interface.objects.create(device=device, name="Interface A1", status=intf_status, role=intf_role),
            Interface.objects.create(device=device, name="Interface A2", status=intf_status),
            Interface.objects.create(device=device, name="Interface A3", status=intf_status, role=intf_role),
        )

        # Regression test for #8970
        cls.interface_redundancy_groups[0].add_interface(cls.interfaces[2], priority=100)

        cls.form_data = {
            "name": "IRG χ",
            "protocol": InterfaceRedundancyGroupProtocolChoices.GLBP,
            "status": statuses[3].pk,
        }
        cls.interface_add_form_data = {
            "interface_redundancy_group": cls.interface_redundancy_groups[0].pk,
            "interface": cls.interfaces[0].pk,
            "priority": 100,
        }

        cls.bulk_edit_data = {
            "protocol": InterfaceRedundancyGroupProtocolChoices.HSRP,
            "status": statuses[0].pk,
            "virtual_ip": cls.ips[0].pk,
            "secrets_group": cls.secrets_groups[1].pk,
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_adding_interfaces_to_group(self):
        initial_count = InterfaceRedundancyGroupAssociation.objects.all().count()

        # Assign unconstrained permission
        self.add_permissions("dcim.add_interfaceredundancygroupassociation")
        return_url = reverse(
            "dcim:interfaceredundancygroup",
            kwargs={"pk": self.interface_redundancy_groups[0].pk},
        )
        url = reverse("dcim:interfaceredundancygroupassociation_add")
        url = url + f"?interface_redundancy_group={self.interface_redundancy_groups[0].pk}&return_url={return_url}"
        self.assertHttpStatus(self.client.get(url), 200)

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data(self.interface_add_form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_count + 1, InterfaceRedundancyGroupAssociation.objects.all().count())
        self.interface_add_form_data["interface"] = self.interfaces[1]
        request = {
            "path": url,
            "data": post_data(self.interface_add_form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_count + 2, InterfaceRedundancyGroupAssociation.objects.all().count())


class SoftwareImageFileTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = SoftwareImageFile
    filterset = SoftwareImageFileFilterSet
    custom_action_required_permissions = {
        "dcim:softwareimagefile_devices": ["dcim.view_softwareimagefile", "dcim.view_device"],
        "dcim:softwareimagefile_device_types": ["dcim.view_softwareimagefile", "dcim.view_devicetype"],
        "dcim:softwareimagefile_virtual_machines": [
            "dcim.view_softwareimagefile",
            "virtualization.view_virtualmachine",
        ],
        "dcim:softwareimagefile_inventory_items": ["dcim.view_softwareimagefile", "dcim.view_inventoryitem"],
    }

    @classmethod
    def setUpTestData(cls):
        device_types = DeviceType.objects.all()[:2]
        statuses = Status.objects.get_for_model(SoftwareImageFile)
        software_versions = SoftwareVersion.objects.all()
        external_integration = ExternalIntegration.objects.first()

        cls.form_data = {
            "software_version": software_versions[0].pk,
            "image_file_name": "software_image_file_test_case.bin",
            "status": statuses[0].pk,
            "image_file_checksum": "abcdef1234567890",
            "image_file_size": 1234567890,
            "hashing_algorithm": SoftwareImageFileHashingAlgorithmChoices.SHA512,
            "download_url": "https://example.com/software_image_file_test_case.bin",
            "external_integration": external_integration.pk,
            "device_types": [device_types[0].pk, device_types[1].pk],
        }

        cls.bulk_edit_data = {
            "software_version": software_versions[0].pk,
            "status": statuses[0].pk,
            "image_file_checksum": "abcdef1234567890",
            "hashing_algorithm": SoftwareImageFileHashingAlgorithmChoices.SHA512,
            "image_file_size": 1234567890,
            "download_url": "https://example.com/software_image_file_test_case.bin",
            "external_integration": external_integration.pk,
        }


class SoftwareVersionTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = SoftwareVersion
    filterset = SoftwareVersionFilterSet

    @classmethod
    def setUpTestData(cls):
        statuses = Status.objects.get_for_model(SoftwareVersion)
        platforms = Platform.objects.all()

        # Protected FK to SoftwareImageFile prevents deletion
        DeviceTypeToSoftwareImageFile.objects.all().delete()
        # Protected FK to SoftwareVersion prevents deletion
        Device.objects.all().update(software_version=None)
        InventoryItem.objects.all().update(software_version=None)
        VirtualMachine.objects.all().update(software_version=None)

        cls.form_data = {
            "platform": platforms[0].pk,
            "version": "1.0.0",
            "status": statuses[0].pk,
            "alias": "Version 1.0.0",
            "release_date": datetime.date(2001, 1, 1),
            "end_of_support_date": datetime.date(2005, 1, 1),
            "documentation_url": "https://example.com/software_version_test_case",
            "long_term_support": True,
            "pre_release": False,
        }

        cls.bulk_edit_data = {
            "platform": platforms[0].pk,
            "status": statuses[0].pk,
            "alias": "Version x.y.z",
            "release_date": datetime.date(2001, 12, 31),
            "end_of_support_date": datetime.date(2005, 12, 31),
            "documentation_url": "https://example.com/software_version_test_case/docs2",
            "long_term_support": False,
            "pre_release": True,
        }


class ControllerTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Controller
    filterset = ControllerFilterSet
    custom_action_required_permissions = {
        "dcim:controller_wireless_networks": [
            "dcim.view_controller",
            "wireless.view_controllermanageddevicegroupwirelessnetworkassignment",
        ],
    }

    @classmethod
    def setUpTestData(cls):
        device = Device.objects.first()
        external_integration = ExternalIntegration.objects.first()
        location = Location.objects.get_for_model(Controller).first()
        platform = Platform.objects.first()
        role = Role.objects.get_for_model(Controller).first()
        status = Status.objects.get_for_model(Controller).first()
        tenant = Tenant.objects.first()

        cls.form_data = {
            "controller_device": device.pk,
            "description": "Controller 1 description",
            "external_integration": external_integration.pk,
            "location": location.pk,
            "name": "Controller 1",
            "platform": platform.pk,
            "role": role.pk,
            "status": status.pk,
            "tenant": tenant.pk,
        }

        cls.bulk_edit_data = {
            "external_integration": external_integration.pk,
            "location": location.pk,
            "platform": platform.pk,
            "role": role.pk,
            "status": status.pk,
            "tenant": tenant.pk,
        }


class ControllerManagedDeviceGroupTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = ControllerManagedDeviceGroup
    filterset = ControllerManagedDeviceGroupFilterSet
    custom_action_required_permissions = {
        "dcim:controllermanageddevicegroup_wireless_networks": [
            "dcim.view_controllermanageddevicegroup",
            "wireless.view_controllermanageddevicegroupwirelessnetworkassignment",
        ],
        "dcim:controllermanageddevicegroup_radio_profiles": [
            "dcim.view_controllermanageddevicegroup",
            "wireless.view_radioprofile",
        ],
    }

    @classmethod
    def setUpTestData(cls):
        controllers = Controller.objects.all()

        cls.form_data = {
            "name": "Managed Device Group 10",
            "controller": controllers[0].pk,
            "weight": 100,
            "devices": [item.pk for item in Device.objects.all()[:2]],
            # Management form fields required for the dynamic Wireless Network formset
            "wireless_network_assignments-TOTAL_FORMS": "0",
            "wireless_network_assignments-INITIAL_FORMS": "1",
            "wireless_network_assignments-MIN_NUM_FORMS": "0",
            "wireless_network_assignments-MAX_NUM_FORMS": "1000",
        }

        cls.bulk_edit_data = {
            "weight": 300,
        }


class VirtualDeviceContextTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = VirtualDeviceContext
    filterset = VirtualDeviceContextFilterSet
    allowed_number_of_tree_queries_per_view_type = {"retrieve": 1}

    @classmethod
    def setUpTestData(cls):
        devices = Device.objects.filter(interfaces__isnull=False)
        vdc_status = Status.objects.get_for_model(VirtualDeviceContext)[0]
        tenants = Tenant.objects.all()

        cls.form_data = {
            "name": "Virtual Device Context 1",
            "device": devices[0].pk,
            "identifier": 100,
            "status": vdc_status.pk,
            "tenant": tenants[0].pk,
            "interfaces": [interface.pk for interface in devices[0].all_interfaces[:3]],
            "description": "Sample Description",
        }

        cls.update_data = {
            "name": "Virtual Device Context 3",
            "tenant": tenants[3].pk,
            "status": vdc_status.pk,
        }

        cls.bulk_edit_data = {
            "tenant": tenants[1].pk,
            "controller_managed_device_group": ControllerManagedDeviceGroup.objects.first().pk,
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_update_vdc_primary_ips(self):
        """Test assigning a primary IP to a virtual device context."""
        self.add_permissions("dcim.change_virtualdevicecontext")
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

        form_data = self.form_data.copy()
        form_data["device"] = vdc.device
        form_data["interfaces"] = [interface.pk]
        form_data["primary_ip4"] = ip_v4.pk
        form_data["primary_ip6"] = ip_v6.pk
        # Assert that update succeeds.
        request = {
            "path": self._get_url("edit", vdc),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        vdc.refresh_from_db()
        self.assertEqual(vdc.primary_ip6, ip_v6)
        self.assertEqual(vdc.primary_ip4, ip_v4)


class ModuleFamilyTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    """Test cases for ModuleFamily views."""

    model = ModuleFamily

    @classmethod
    def setUpTestData(cls):
        """Create test data for ModuleFamily views."""
        ModuleFamily.objects.create(name="Module Family 1", description="First Module Family")
        ModuleFamily.objects.create(name="Module Family 2", description="Second Module Family")
        ModuleFamily.objects.create(name="Module Family 3", description="Third Module Family")

        cls.form_data = {
            "name": "Module Family X",
            "description": "A new module family",
        }

        cls.csv_data = (
            "name,description",
            "Module Family 4,Fourth Module Family",
            "Module Family 5,Fifth Module Family",
            "Module Family 6,Sixth Module Family",
        )

        cls.bulk_edit_data = {
            "description": "Modified description",
        }
