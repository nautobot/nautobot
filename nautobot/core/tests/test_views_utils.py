from unittest import mock
import urllib.parse
import uuid

from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.db import ProgrammingError
from django.test import RequestFactory, tag
from django.urls import resolve, reverse

from nautobot.core.models.querysets import count_related
from nautobot.core.testing import TestCase
from nautobot.core.ui.choices import SectionChoices
from nautobot.core.ui.object_detail import ObjectDetailContent, ObjectFieldsPanel
from nautobot.core.views.mixins import ObjectOverviewViewMixin
from nautobot.core.views.utils import (
    check_filter_for_display,
    get_add_another_url,
    get_all_saved_views_for_user,
    get_bulk_queryset_from_view,
    get_saved_views_for_user,
    has_overview,
    prepare_cloned_fields,
)
from nautobot.dcim.filters import DeviceFilterSet
from nautobot.dcim.models import (
    Device,
    DeviceRedundancyGroup,
    DeviceType,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.models import Role, SavedView, Status
from nautobot.ipam.models import Namespace, VRF
from nautobot.users.models import ObjectPermission, User


class CheckFilterForDisplayTest(TestCase):
    def test_check_filter_for_display(self):
        """Validate the operation of check_filter_for_display()."""

        device_filter_set_filters = DeviceFilterSet().filters

        with self.subTest("Test invalid filter case (field_name not found)"):
            expected_output = {
                "name": "fake_field_name",
                "display": "fake_field_name",
                "values": [{"name": "example_field_value", "display": "example_field_value"}],
            }

            self.assertEqual(
                check_filter_for_display(device_filter_set_filters, "fake_field_name", ["example_field_value"]),
                expected_output,
            )

        with self.subTest("Test values are converted to list"):
            expected_output = {
                "name": "fake_field_name",
                "display": "fake_field_name",
                "values": [{"name": "example_field_value", "display": "example_field_value"}],
            }

            self.assertEqual(
                check_filter_for_display(device_filter_set_filters, "fake_field_name", "example_field_value"),
                expected_output,
            )

        with self.subTest("Test get field label, none exists (fallback)"):
            expected_output = {
                "name": "id",
                "display": "Id",
                "values": [{"name": "example_field_value", "display": "example_field_value"}],
            }

            self.assertEqual(
                check_filter_for_display(device_filter_set_filters, "id", ["example_field_value"]), expected_output
            )

        with self.subTest("Test get field label, exists"):
            expected_output = {
                "name": "has_interfaces",
                "display": "Has interfaces",
                "values": [{"name": "example_field_value", "display": "example_field_value"}],
            }

            self.assertEqual(
                check_filter_for_display(device_filter_set_filters, "has_interfaces", ["example_field_value"]),
                expected_output,
            )

        with self.subTest(
            "Test get value display, falls back to string representation (also NaturalKeyOrPKMultipleChoiceFilter)"
        ):
            example_obj = DeviceRedundancyGroup.objects.first()
            expected_output = {
                "name": "device_redundancy_group",
                "display": "Device Redundancy Group (name or ID)",
                "values": [{"name": str(example_obj.pk), "display": str(example_obj)}],
            }

            self.assertEqual(
                check_filter_for_display(device_filter_set_filters, "device_redundancy_group", [str(example_obj.pk)]),
                expected_output,
            )

        with self.subTest("Test prefixed field is still processed correctly"):
            expected_output = {
                "name": "scope-has_interfaces",
                "display": "Has interfaces",
                "values": [{"name": "example_field_value", "display": "example_field_value"}],
            }

            self.assertEqual(
                check_filter_for_display(
                    device_filter_set_filters,
                    "scope-has_interfaces",
                    ["example_field_value"],
                    prefix="scope",
                ),
                expected_output,
            )

        # TODO(glenn): We need some filters that *aren't* getting updated to the new pattern - maybe in example_app?
        # with self.subTest("Test get value display (also legacy filter ModelMultipleChoiceFilter)"):
        #     example_obj = DeviceType.objects.first()
        #     expected_output = {
        #         "name": "device_type_id",
        #         "display": "Device type (ID)",
        #         "values": [{"name": str(example_obj.pk), "display": example_obj.display}],
        #     }

        #     self.assertEqual(
        #         check_filter_for_display(device_filter_set_filters, "device_type_id", [str(example_obj.pk)]),
        #         expected_output,
        #     )

        # with self.subTest("Test skip non-UUID value display (legacy, ex: ModelMultipleChoiceFilter)"):
        #     expected_output = {
        #         "name": "manufacturer",
        #         "display": "Manufacturer (slug)",
        #         "values": [{"name": "fake_slug", "display": "fake_slug"}],
        #     }

        # with self.assertEqual(
        #     check_filter_for_display(device_filter_set_filters, "manufacturer", ["fake_slug"]), expected_output
        # )


class CheckCountRelatedSubquery(TestCase):
    def test_count_related(self):
        """Assert that InventoryItems with the same Manufacturers do not cause issues in count_related subquery."""
        location = Location.objects.filter(parent__isnull=False).first()
        self.manufacturers = Manufacturer.objects.all()[:3]
        devicetype = DeviceType.objects.first()
        devicerole = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        device1 = Device.objects.create(
            device_type=devicetype,
            role=devicerole,
            status=device_status,
            location=location,
        )
        self.parent_inventory_item_1 = InventoryItem.objects.create(
            device=device1, manufacturer=self.manufacturers[0], name="Parent Inv 1"
        )
        self.child_inventory_item_1 = InventoryItem.objects.create(
            device=device1,
            manufacturer=self.manufacturers[0],
            name="Child Inv 1",
            parent=self.parent_inventory_item_1,
        )
        self.inventory_item_2 = InventoryItem.objects.create(
            device=device1, manufacturer=self.manufacturers[1], name="Inv 2"
        )
        self.inventory_item_3 = InventoryItem.objects.create(
            device=device1, manufacturer=self.manufacturers[2], name="Inv 3"
        )
        self.inventory_item_4 = InventoryItem.objects.create(
            device=device1, manufacturer=self.manufacturers[2], name="Inv 4"
        )
        try:
            qs = Manufacturer.objects.annotate(inventory_item_count=count_related(InventoryItem, "manufacturer"))
            list(qs)
            self.assertEqual(qs.get(pk=self.manufacturers[0].pk).inventory_item_count, 2)
            self.assertEqual(qs.get(pk=self.manufacturers[1].pk).inventory_item_count, 1)
            self.assertEqual(qs.get(pk=self.manufacturers[2].pk).inventory_item_count, 2)
        except ProgrammingError:
            self.fail("count_related subquery failed with ProgrammingError")

        qs = Device.objects.annotate(
            manufacturer_count=count_related(Manufacturer, "inventory_items__device", distinct=True)
        )
        self.assertEqual(qs.get(pk=device1.pk).manufacturer_count, 3)


class CheckPrepareClonedFields(TestCase):
    name = "Building-02"
    descriptions = ["Complicated Name & Stuff", "Simple Name"]

    def testQueryParameterGeneration(self):
        """Assert that a clone field with a special character, &, is properly escaped"""
        instance = Location.objects.get(name=self.name)
        self.assertIsInstance(instance, Location)
        for description in self.descriptions:
            with self.subTest(f"Testing parameter generation for a model with the name '{description}'"):
                instance.description = description
                query_params = urllib.parse.parse_qs(prepare_cloned_fields(instance))
                self.assertTrue(isinstance(query_params, dict))
                self.assertTrue("description" in query_params.keys())
                self.assertTrue(isinstance(query_params["description"], list))
                self.assertTrue(len(query_params["description"]) == 1)
                self.assertTrue(query_params["description"][0] == description)


class GetAddAnotherURLTest(TestCase):
    def make_request(self, path, route):
        request = RequestFactory().post(path)
        request.resolver_match = resolve(route)
        return request

    def test_path_is_that_of_the_resolved_route(self):
        """The returned path is that of the route the request resolved to, regardless of the path in the request."""
        route = reverse("dcim:virtualchassis_add_member", kwargs={"pk": uuid.uuid4()})
        request = self.make_request("//evil.example.com/", route)
        self.assertEqual(get_add_another_url(request), route)

    def test_query_string_is_kept(self):
        route = reverse("dcim:consoleport_add")
        request = self.make_request(f"{route}?device=1234&return_url=/foo/", route)
        self.assertEqual(get_add_another_url(request), f"{route}?device=1234&return_url=%2Ffoo%2F")

    def test_clone_fields_apply_over_query_string(self):
        route = reverse("dcim:locationtype_add")
        request = self.make_request(f"{route}?nestable=&name=First&return_url=/foo/", route)
        instance = LocationType.objects.create(name="Add Another Location Type", nestable=True)

        url = get_add_another_url(request, instance)

        path, query = url.split("?")
        self.assertEqual(path, route)
        self.assertEqual(
            urllib.parse.parse_qs(query, keep_blank_values=True),
            {"nestable": ["True"], "name": ["First"], "return_url": ["/foo/"]},
        )

    def test_clone_fields_left_empty_are_removed_from_query_string(self):
        route = reverse("dcim:locationtype_add")
        parent = LocationType.objects.first()
        request = self.make_request(f"{route}?nestable=True&parent={parent.pk}&return_url=/foo/", route)
        instance = LocationType.objects.create(name="Add Another Location Type", nestable=False, parent=None)

        url = get_add_another_url(request, instance)

        self.assertEqual(url, f"{route}?return_url=%2Ffoo%2F")


class SavedViewsForUserTestCase(TestCase):
    """
    Class to test `get_all_saved_views_for_user` and `get_saved_views_for_user`.
    """

    def create_saved_view(self, name, owner=None, is_shared=False, view="dcim:device_list"):
        """Helper to create a SavedView."""
        return SavedView.objects.create(name=name, owner=owner or self.user, view=view, is_shared=is_shared)

    def setUp(self):
        super().setUp()
        # We want a clean slate for SavedViews
        SavedView.objects.all().delete()
        self.user2 = User.objects.create_user(username="second_user")
        self.create_saved_view(name="saved_view")
        self.create_saved_view(name="saved_view_shared", is_shared=True)
        self.create_saved_view(name="saved_view_different_owner", owner=self.user2)
        self.create_saved_view(name="saved_view_shared_different_owner", is_shared=True, owner=self.user2)
        # On a different list view, so these cases also cover results spanning more than one list view.
        self.create_saved_view(name="saved_view_locations", view="dcim:location_list")

    def test_user_with_permissions_get_all_saved_views(self):
        """Test if for user with permissions method will return all saved views."""
        self.add_permissions("extras.view_savedview")
        saved_views = get_all_saved_views_for_user(self.user)
        expected_names = [
            "saved_view",
            "saved_view_different_owner",
            "saved_view_locations",
            "saved_view_shared",
            "saved_view_shared_different_owner",
        ]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)

    def test_user_without_permissions_get_shared_views_and_own_views_only(self):
        """Test if user without permissions can see shared views and own views."""
        saved_views = get_all_saved_views_for_user(self.user)
        expected_names = [
            "saved_view",
            "saved_view_locations",
            "saved_view_shared",
            "saved_view_shared_different_owner",
        ]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)

    def test_anonymous_user_get_all_shared_views_only(self):
        """Test if method is working with anonymous users and return only shared views across all list views."""
        saved_views = get_all_saved_views_for_user(AnonymousUser())
        expected_names = ["saved_view_shared", "saved_view_shared_different_owner"]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)

    def test_anonymous_user_get_scoped_shared_views_only(self):
        """Test if method is working with anonymous users and return only shared views for the list view."""
        saved_views = get_saved_views_for_user(AnonymousUser(), "dcim:device_list")
        expected_names = ["saved_view_shared", "saved_view_shared_different_owner"]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)

    def test_saved_views_are_scoped_to_the_given_list_view(self):
        """Test that `get_saved_views_for_user` excludes saved views belonging to another list view."""
        self.add_permissions("extras.view_savedview")
        saved_views = get_saved_views_for_user(self.user, "dcim:device_list")
        expected_names = [
            "saved_view",
            "saved_view_different_owner",
            "saved_view_shared",
            "saved_view_shared_different_owner",
        ]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)

    def test_scoped_saved_views_still_apply_visibility_rules(self):
        """Test that scoping to a list view does not expose saved views the user may not see."""
        saved_views = get_saved_views_for_user(self.user, "dcim:device_list")
        expected_names = ["saved_view", "saved_view_shared", "saved_view_shared_different_owner"]
        self.assertEqual(list(saved_views.values_list("name", flat=True)), expected_names)


class GetBulkQuerysetFromViewTestCase(TestCase):
    """Class to test get_bulk_queryset_from_view with VRF."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="testuser", password="testpass", is_superuser=True)
        self.vrfs = []
        namespace = Namespace.objects.create(name="test-namespace")
        for i in range(10):
            vrf = VRF.objects.create(
                name=f"VRF {i}",
                description=f"desc-{i % 3}",  # 3 unique descriptions, repeated
                namespace=namespace,
            )
            self.vrfs.append(vrf)
        # SavedView filters by name of VRF 5
        self.saved_view = SavedView.objects.create(
            name="VRF 5 Only",
            owner=self.user,
            view="ipam:vrf_list",
            config={"filter_params": {"name": self.vrfs[5].name}},
        )
        self.saved_view_empty = SavedView.objects.create(
            name="NO Filter Params", owner=self.user, view="ipam:vrf_list", config={"per_page": 50, "sort_order": []}
        )
        self.content_type = ContentType.objects.get_for_model(VRF)

    def test_not_is_all_and_pk_list(self):
        """!is_all and pk_list: Return queryset filtered by pk_list"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=False,
            filter_query_params={},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, [self.vrfs[2], self.vrfs[4]], ordered=False)

    def test_not_is_all_and_no_pk_list(self):
        """!is_all and !pk_list: Return empty queryset. This should not normally happen in practice."""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=False,
            filter_query_params={},
            pk_list=[],
            saved_view_id=None,
            action="change",
        )
        self.assertEqual(qs.count(), 0)

    def test_is_all_and_no_saved_view_and_no_filter_query_params(self):
        """is_all and !saved_view_id and !filter_query_params: Return all objects"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.all(), ordered=False)

    def test_all_filters_removed_flag_ignores_saved_view(self):
        """
        If filter_query_params contains 'all_filters_removed', the saved view is ignored and all objects are returned.
        """
        # Pass the all_filters_removed flag in filter_query_params
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            filter_query_params={"all_filters_removed": [True], "saved_view": [self.saved_view.id]},
            pk_list=[],
            saved_view_id=self.saved_view.id,
            action="change",
            edit_all=True,
        )
        # Should return all VRFs, not just the one from the saved view
        self.assertQuerySetEqual(qs, VRF.objects.all(), ordered=False)

    def test_is_all_and_filter_query_params(self):
        """is_all and filter_query_params: Return queryset filtered by filter_query_params (description)"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={"description": ["desc-1"]},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.filter(description="desc-1"), ordered=False)

    def test_is_all_and_saved_view_id(self):
        """is_all and saved_view_id: Return queryset filtered by saved_view_filter_params (name)"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=self.saved_view.id,
            action="change",
        )
        self.assertQuerySetEqual(qs, [self.vrfs[5]], ordered=False)

    def test_is_all_and_not_saved_view_id_but_saved_view_filter_params(self):
        """is_all and not saved_view_id: Return queryset filtered by filter_query_params (name)"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={"name": [self.vrfs[7].name]},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, [self.vrfs[7]], ordered=False)

    def test_queryset_respects_permissions(self):
        """is_all and not saved_view_id: Return queryset filtered by filter_query_params (name)"""
        # Create a non-superuser with no permissions
        limited_permissions_user = User.objects.create_user(
            username="user_no_perms",
            password="testpass",
            is_superuser=False,
        )
        # Assign object permission
        obj_perm = ObjectPermission.objects.create(
            name="Test permission",
            constraints={"name": self.vrfs[2].name},
            actions=["view", "change", "delete", "add"],
        )
        obj_perm.users.add(limited_permissions_user)
        obj_perm.object_types.add(self.content_type)

        qs = get_bulk_queryset_from_view(
            user=limited_permissions_user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[self.vrfs[3].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.filter(name=self.vrfs[2].name), ordered=False)

    def test_action_other_than_delete_or_change(self):
        """An action with no bulk view uses the list view's alter_queryset() and restricts by its own permission."""
        vrf = self.vrfs[2]
        self.user.is_superuser = False
        self.user.save()
        self.add_permissions("ipam.view_vrf", constraints={"name": vrf.name})

        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            filter_query_params={},
            pk_list=[],
            saved_view_id=None,
            action="view",
            is_all=True,
        )
        self.assertQuerySetEqual(qs, [vrf], ordered=False)

    def test_is_all_false_and_no_pk_list(self):
        """For an action that has no bulk view, return no objects when `is_all` is False and `pk_list` is empty."""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            filter_query_params={},
            pk_list=[],
            saved_view_id=None,
            action="view",
            is_all=False,
        )
        self.assertEqual(qs.count(), 0)

    def test_is_all_takes_precedence_over_edit_all(self):
        """Given both `edit_all` and `is_all`, `is_all` is the flag the function acts on."""
        vrf = self.vrfs[2]
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            is_all=False,
            filter_query_params={},
            pk_list=[vrf.pk],
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, [vrf], ordered=False)

    def test_querydict_ignores(self):
        """is_all and not saved_view_id: Return queryset filtered by filter_query_params (name)"""
        filter_query_params = {"name": [self.vrfs[7].name], "per_page": [10]}
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params=filter_query_params,
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.filter(name=self.vrfs[7].name), ordered=False)

    def test_no_valid_operation_found_raises(self):
        """If no valid operation is found, raise RuntimeError."""
        # Simulate a situation where all logic branches are skipped
        with self.assertRaises(RuntimeError):
            get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                filter_query_params=None,
                pk_list=[],
                saved_view_id=None,
                action="change",
                edit_all=None,  # Not True, so not valid for 'change'
            )

    def test_runtime_error_when_all_param_missing(self):
        """Raise RuntimeError if required *_all param is not provided for the action."""
        with self.assertRaises(RuntimeError):
            get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                filter_query_params={},
                pk_list=[],
                saved_view_id=None,
                action="delete",  # delete_all is missing
            )
        with self.assertRaises(RuntimeError):
            get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                filter_query_params={},
                pk_list=[],
                saved_view_id=None,
                action="change",  # edit_all is missing
            )

    def test_runtime_error_when_scope_missing_for_other_action(self):
        """Raise RuntimeError when `is_all` is not passed for an action that has no `*_all` parameter."""
        with self.assertRaises(RuntimeError):
            get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                filter_query_params={},
                pk_list=[],
                saved_view_id=None,
                action="view",
            )

    def test_is_all_and_saved_view__with_no_filter_params(self):
        """is_all and saved_view_id with no filter_params in saved view: Return all objects"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id=self.saved_view_empty.id,
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.all(), ordered=False)

    def test_bad_saved_view(self):
        """Test with a saved view ID that does not exist: Return no objects"""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[self.vrfs[2].pk, self.vrfs[4].pk],  # should be ignored but is sent anyway by form
            saved_view_id="00000000-0000-4000-8000-000000000000",  # valid UUID but does not exist
            action="change",
        )
        self.assertQuerySetEqual(qs, VRF.objects.none(), ordered=False)


@tag("example_app")
class GetBulkQuerysetFromViewScopingTestCase(TestCase):
    """Test that get_bulk_queryset_from_view respects a view's implicit `alter_queryset()` scoping.

    ExampleModelUIViewSet overrides `alter_queryset()` to hide "archived" records
    (negative `number`) from its default list view unless the user explicitly filters on `number`.
    Bulk operations ("Select All") must apply that same scoping rather than targeting records the
    user cannot see (NTC-6326).
    """

    def setUp(self):
        super().setUp()
        from example_app.models import ExampleModel

        self.model = ExampleModel
        self.user = User.objects.create_user(username="scopinguser", is_superuser=True)
        self.content_type = ContentType.objects.get_for_model(ExampleModel)
        self.visible = [ExampleModel.objects.create(name=f"visible-{i}", number=100) for i in range(5)]
        self.archived = [ExampleModel.objects.create(name=f"archived-{i}", number=-1) for i in range(3)]

    def test_bulk_delete_respects_alter_queryset(self):
        """delete_all should target only the visible (non-archived) records the list view shows."""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            delete_all=True,
            filter_query_params={},
            pk_list=[],
            saved_view_id=None,
            action="delete",
        )
        self.assertQuerySetEqual(qs, self.visible, ordered=False)

    def test_bulk_edit_respects_alter_queryset(self):
        """edit_all should likewise exclude records hidden by the view's alter_queryset()."""
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            edit_all=True,
            filter_query_params={},
            pk_list=[],
            saved_view_id=None,
            action="change",
        )
        self.assertQuerySetEqual(qs, self.visible, ordered=False)

    def test_explicit_filter_relaxes_scoping(self):
        """Filtering explicitly on `number` relaxes the implicit scoping and applies the view's filterset.

        This exercises the synthetic request's GET reaching alter_queryset()/get_filter_params() and
        confirms the view's own filterset_class is used for the bulk queryset.
        """
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            delete_all=True,
            filter_query_params={"number": ["-1"]},
            pk_list=[],
            saved_view_id=None,
            action="delete",
        )
        self.assertQuerySetEqual(qs, self.archived, ordered=False)

    def test_explicit_filter_lookup_expression_relaxes_scoping(self):
        """A `number` lookup expression (e.g. number__lt) also relaxes the implicit scoping.

        The view's alter_queryset() must recognize any `number` lookup, not just the exact `number` key,
        so that filtering on the scoped field surfaces the otherwise-hidden records.
        """
        qs = get_bulk_queryset_from_view(
            user=self.user,
            content_type=self.content_type,
            delete_all=True,
            filter_query_params={"number__lt": ["0"]},
            pk_list=[],
            saved_view_id=None,
            action="delete",
        )
        self.assertQuerySetEqual(qs, self.archived, ordered=False)

    def test_pk_list_honored_when_no_filterset(self):
        """A PK-list bulk op targets only the selected PKs even when no filterset is available.

        Regression test: the "no filterset" short-circuit must not preempt the explicit pk_list handling,
        which would otherwise cause the operation to fall through and target all (scoped) objects.
        """
        from example_app.models import ExampleModel

        class FakeViewNoFilterset:  # UIViewSet-like, but no filterset_class declared
            queryset = ExampleModel.objects.all()

            def alter_queryset(self, request):
                return self.queryset.all()

        with (
            mock.patch("nautobot.core.views.utils.get_view_for_model", return_value=FakeViewNoFilterset),
            mock.patch("nautobot.core.views.utils.get_filterset_for_model", return_value=None),
        ):
            qs = get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                delete_all=False,
                filter_query_params={},
                pk_list=[self.visible[0].pk, self.visible[1].pk],
                saved_view_id=None,
                action="delete",
            )
        self.assertQuerySetEqual(qs, [self.visible[0], self.visible[1]], ordered=False)

    def test_legacy_bulk_view_falls_back_to_list_view_scoping(self):
        """When the resolved bulk view lacks alter_queryset (legacy views), the list view's scoping is used.

        Legacy `BulkDeleteView`/`BulkEditView` don't define alter_queryset(); the scoping lives on the
        separate `ObjectListView`. get_bulk_queryset_from_view should look that up and honor it.
        """
        from example_app.models import ExampleModel

        class FakeLegacyBulkDeleteView:  # no alter_queryset(), mirrors legacy BulkDeleteView
            queryset = ExampleModel.objects.all()

        class FakeLegacyListView:  # scopes rows the way a legacy ObjectListView.alter_queryset() would
            queryset = ExampleModel.objects.all()

            def alter_queryset(self, request):
                return self.queryset.exclude(number__lt=0)

        def fake_get_view_for_model(_model, view_type=""):
            return FakeLegacyListView if view_type == "List" else FakeLegacyBulkDeleteView

        with mock.patch("nautobot.core.views.utils.get_view_for_model", side_effect=fake_get_view_for_model):
            qs = get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                delete_all=True,
                filter_query_params={},
                pk_list=[],
                saved_view_id=None,
                action="delete",
            )
        self.assertQuerySetEqual(qs, self.visible, ordered=False)

    def test_view_type_and_view_action_override_the_defaults(self):
        """Explicit `view_type` and `view_action` override what would be otherwise selected from `action`."""
        from example_app.models import ExampleModel

        scoped_with = {}

        class FakeScopingView:
            queryset = ExampleModel.objects.all()
            action = None  # set by get_bulk_queryset_from_view() before scoping

            def alter_queryset(self, request):
                scoped_with["view_action"] = self.action
                return self.queryset

        def fake_get_view_for_model(_model, view_type=""):
            scoped_with["view_type"] = view_type
            return FakeScopingView

        with mock.patch("nautobot.core.views.utils.get_view_for_model", side_effect=fake_get_view_for_model):
            get_bulk_queryset_from_view(
                user=self.user,
                content_type=self.content_type,
                filter_query_params={},
                pk_list=[],
                saved_view_id=None,
                action="delete",
                is_all=True,
                view_type="List",
                view_action="list",
            )

        self.assertEqual(scoped_with, {"view_type": "List", "view_action": "list"})


class HasOverviewTestCase(TestCase):
    """Class to test `has_overview` deciding whether a model's view can produce an overview."""

    class FakeViewWithoutOverviewMixin:
        object_detail_content = ObjectDetailContent(
            panels=[ObjectFieldsPanel(section=SectionChoices.LEFT_HALF, weight=100, fields="__all__")]
        )

    class FakeOverviewViewSet(ObjectOverviewViewMixin):
        object_detail_content = ObjectDetailContent(
            panels=[ObjectFieldsPanel(section=SectionChoices.LEFT_HALF, weight=100, fields="__all__")]
        )

    def setUp(self):
        super().setUp()
        patcher = mock.patch("nautobot.core.views.utils.get_view_for_model", return_value=self.FakeOverviewViewSet)
        self.mock_get_view_for_model = patcher.start()
        self.addCleanup(patcher.stop)

    def test_view_without_overview_mixin(self):
        """A view that does not inherit from `ObjectOverviewViewMixin` has no overview."""
        self.mock_get_view_for_model.return_value = self.FakeViewWithoutOverviewMixin
        self.assertFalse(has_overview(Location))

    def test_object_fields_panel_in_main_tab_left_half(self):
        """The first `ObjectFieldsPanel` in the left half of the main tab is enough for an overview."""
        self.assertTrue(has_overview(Location))

    def test_object_fields_panel_outside_main_tab_left_half(self):
        """The first `ObjectFieldsPanel` elsewhere, not in the left half of the main tab, does not count."""
        object_detail_content = ObjectDetailContent(
            panels=[ObjectFieldsPanel(section=SectionChoices.RIGHT_HALF, weight=100, fields="__all__")]
        )
        with mock.patch.object(self.FakeOverviewViewSet, "object_detail_content", object_detail_content):
            self.assertFalse(has_overview(Location))

    def test_main_tab_missing(self):
        """Detail content without a main tab has no panel to build an overview from."""
        object_detail_content = ObjectDetailContent(
            panels=[ObjectFieldsPanel(section=SectionChoices.LEFT_HALF, weight=100, fields="__all__")]
        )
        object_detail_content.tabs = [tab for tab in object_detail_content.tabs if tab.tab_id != "main"]
        with mock.patch.object(self.FakeOverviewViewSet, "object_detail_content", object_detail_content):
            self.assertFalse(has_overview(Location))

    def test_overview_options_set(self):
        """Any of the explicit overview options short circuits the panel lookup."""
        for attribute, value in (
            ("overview_fields", {"name": {"key_transform": "Label"}}),
            ("overview_html", "<b>{{ object.name }}</b>"),
            ("overview_template_name", "components/htmx/overview.html"),
        ):
            with self.subTest(attribute=attribute), mock.patch.object(self.FakeOverviewViewSet, attribute, value):
                self.assertTrue(has_overview(Location))

    def test_overview_options_set_to_empty_value(self):
        """An explicit but empty overview option opts the view out of overviews."""
        for attribute, value in (
            ("overview_fields", {}),
            ("overview_html", ""),
            ("overview_template_name", ""),
        ):
            with self.subTest(attribute=attribute), mock.patch.object(self.FakeOverviewViewSet, attribute, value):
                self.assertFalse(has_overview(Location))
