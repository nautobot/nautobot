import time
from unittest import skip
from unittest.mock import patch
import uuid

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import override_settings, SimpleTestCase, tag
from django.test.utils import isolate_apps

from nautobot.core.models.utils import (
    array_to_string,
    construct_composite_key,
    construct_natural_slug,
    deconstruct_composite_key,
    m2m_through_data_fields,
)
from nautobot.core.testing import TestCase
from nautobot.dcim.models import (
    Cable,
    ControllerManagedDeviceGroup,
    Device,
    DeviceType,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.models import SecretsGroup, Status, Tag
from nautobot.extras.utils import get_explicit_m2m_through_side_field_names
from nautobot.ipam.models import VLAN, VRF

User = get_user_model()


class ModelUtilsTestCase(TestCase):
    def test_array_to_string(self):
        self.assertEqual(array_to_string([0, 1, 2, 10, 14, 15, 16]), "0-2, 10, 14-16")

    @skip("Composite keys aren't being supported at this time")
    def test_construct_deconstruct_composite_key(self):
        """Test that construct_composite_key() and deconstruct_composite_key() work and are symmetric."""
        for values, expected_composite_key in (
            (["alpha"], "alpha"),  # simplest case
            (["alpha", "beta"], "alpha;beta"),  # multiple inputs
            (["10.1.1.1/24", "fe80::1"], "10.1.1.1%2F24;fe80::1"),  # URL-safe ASCII characters, / is *not* path safe
            ([None, "Hello", None], "%00;Hello;%00"),  # Null values
            (["💩", "Everyone's favorite!"], "%F0%9F%92%A9;Everyone%27s+favorite%21"),  # Emojis and unsafe ASCII
        ):
            with self.subTest(values=values):
                composite_key = construct_composite_key(values)
                self.assertEqual(composite_key, expected_composite_key)
                self.assertEqual(deconstruct_composite_key(composite_key), values)

    def test_construct_natural_slug(self):
        """Test that `construct_natural_slug()` works as expected."""
        pk = uuid.uuid4()
        pk4 = str(pk)[:4]
        for values, expected_natural_slug in (
            (["Alpha"], "alpha"),  # simplest case
            (["alpha", "beta"], "alpha_beta"),  # multiple inputs
            (["Über Ålpha"], "uber-alpha"),  # accents/ligatures
            (["10.1.1.1/24", "fe80::1"], "10-1-1-1-24_fe80-1"),  # URL-safe ASCII characters, / is *not* path safe
            ([None, "Hello", None], "_hello_"),  # Null values
            (["💩", "Everyone's favorite!"], "pile-of-poo_everyone-s-favorite"),  # Emojis and unsafe ASCII
        ):
            with self.subTest(values=values):
                expected_natural_slug += f"_{pk4}"
                natural_slug = construct_natural_slug(values, pk=pk)
                self.assertEqual(natural_slug, expected_natural_slug)

    def test_validated_save_calls_full_clean(self):
        with patch.object(Manufacturer, "clean", side_effect=ValidationError("clean was called")):
            with self.assertRaisesRegex(ValidationError, "clean was called"):
                Manufacturer(name="Cisco").validated_save()


@tag("unit")
class M2MThroughDataFieldsTestCase(SimpleTestCase):
    """`m2m_through_data_fields` separates a join table from one that records data about each pairing."""

    def _fields(self, model, field_name):
        return m2m_through_data_fields(model._meta.get_field(field_name).remote_field.through)

    def test_auto_created_through_is_a_pure_join(self):
        """Django's own through table holds nothing but the pk and the two foreign keys."""
        self.assertEqual(self._fields(VRF, "import_targets"), [])

    def test_custom_through_carrying_only_the_foreign_keys(self):
        """An explicit through model is not automatically data-carrying; `VLANLocationAssignment` just joins."""
        self.assertEqual(self._fields(VLAN, "locations"), [])

    def test_custom_through_carrying_data(self):
        self.assertEqual(self._fields(SecretsGroup, "secrets"), ["access_type", "secret_type"])

    def test_foreign_key_that_is_not_a_side_is_data(self):
        """`ControllerManagedDeviceGroupWirelessNetworkAssignment.vlan` is data about the pairing, not a side of it."""
        self.assertEqual(self._fields(ControllerManagedDeviceGroup, "wireless_networks"), ["vlan"])

    def test_one_to_one_sides_belong_to_the_join(self):
        """`CableToCableTermination` reaches each termination through a `OneToOneField`; only its own columns are data."""
        self.assertEqual(self._fields(Cable, "interfaces"), ["cable_end", "connector"])

    def test_side_of_one_relation_is_not_data_on_another(self):
        """`VRFDeviceAssignment` serves three relations, and every side of any of them is part of the join."""
        for field_name in ("devices", "virtual_machines", "virtual_device_contexts"):
            with self.subTest(field_name=field_name):
                self.assertEqual(self._fields(VRF, field_name), ["name", "rd"])

    def test_generic_foreign_key_columns_belong_to_the_join(self):
        """`TaggedItem.object_id` identifies the member, so `tags` is a join rather than data-carrying."""
        self.assertEqual(self._fields(Device, "tags"), [])

    def test_bookkeeping_columns_are_not_data(self):
        """No through model reports its pk or its `created`/`last_updated` as data about the pairing."""
        for through in self._all_through_models():
            with self.subTest(through=through._meta.label):
                self.assertNotIn(through._meta.pk.name, m2m_through_data_fields(through))
                self.assertFalse({"created", "last_updated"} & set(m2m_through_data_fields(through)))

    def test_every_through_model_classifies(self):
        """A meta-test: whatever is added later must still be classifiable, and only by real columns."""
        side_field_names = get_explicit_m2m_through_side_field_names()
        for through in self._all_through_models():
            with self.subTest(through=through._meta.label):
                data_fields = m2m_through_data_fields(through)
                for field_name in data_fields:
                    field = through._meta.get_field(field_name)
                    self.assertTrue(field.concrete, f"{field_name} is not a database column")
                    self.assertTrue(field.editable, f"{field_name} is not user-editable")
                    self.assertNotIn(
                        field_name,
                        side_field_names.get(through, ()),
                        f"{field_name} is a side of the relation, not data about it",
                    )

    @staticmethod
    def _all_through_models():
        return {m2m_field.remote_field.through for model in apps.get_models() for m2m_field in model._meta.many_to_many}


class NaturalKeyTestCase(TestCase):
    """Test the various natural-key APIs for a few representative models."""

    def test_natural_key(self):
        """Test the natural_key() default implementation with some representative models."""
        # Simple case - single unique field becomes the natural key
        mfr = Manufacturer.objects.first()
        self.assertEqual(mfr.natural_key(), [mfr.name])
        # Derived case - unique_together plus a nested lookup
        dt = DeviceType.objects.first()
        self.assertEqual(dt.natural_key(), [dt.manufacturer.name, dt.model])

    @isolate_apps("nautobot.core.tests")
    def test_natural_key_with_proxy_model(self):
        """Test that natural_key_field_lookups function returns the same value as its base class."""

        class ProxyManufacturer(Manufacturer):
            class Meta:
                proxy = True

        self.assertEqual(ProxyManufacturer.natural_key_field_lookups, Manufacturer.natural_key_field_lookups)

    @skip("Composite keys aren't being supported at this time")
    def test_composite_key(self):
        """Test the composite_key default implementation with some representative models."""
        mfr = Manufacturer.objects.first()
        self.assertEqual(mfr.composite_key, construct_composite_key(mfr.natural_key()))
        dt = DeviceType.objects.first()
        self.assertEqual(dt.composite_key, construct_composite_key(dt.natural_key()))

    def test_natural_slug(self):
        """Test the natural_slug default implementation with some representative models."""
        mfr = Manufacturer.objects.first()
        self.assertEqual(mfr.natural_slug, construct_natural_slug(mfr.natural_key(), pk=mfr.pk))
        dt = DeviceType.objects.first()
        self.assertEqual(dt.natural_slug, construct_natural_slug(dt.natural_key(), pk=dt.pk))

    def test_natural_key_field_lookups(self):
        """Test the natural_key_field_lookups default implementation with some representative models."""
        self.assertEqual(Manufacturer.natural_key_field_lookups, ["name"])
        self.assertEqual(DeviceType.natural_key_field_lookups, ["manufacturer__name", "model"])

    def test_natural_key_args_to_kwargs(self):
        """Test the natural_key_args_to_kwargs() default implementation with some representative models."""
        self.assertEqual(Manufacturer.natural_key_args_to_kwargs(["myname"]), {"name": "myname"})
        self.assertEqual(
            DeviceType.natural_key_args_to_kwargs(["mymanufacturer", "mymodel"]),
            {"manufacturer__name": "mymanufacturer", "model": "mymodel"},
        )

    def test__content_type(self):
        """
        Verify that the ContentType of the object is cached.
        """
        self.assertEqual(Manufacturer._content_type, Manufacturer._content_type_cached)

    @override_settings(CONTENT_TYPE_CACHE_TIMEOUT=2)
    def test__content_type_caching_enabled(self):
        """
        Verify that the ContentType of the object is cached.
        """

        # Ensure the cache is empty from previous tests
        cache.delete(Manufacturer._content_type_cache_key)

        with patch.object(Manufacturer, "_content_type", return_value=True) as mock__content_type:
            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            self.assertEqual(mock__content_type.call_count, 1)

            time.sleep(3)  # Let the cache expire

            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            self.assertEqual(mock__content_type.call_count, 2)

        # Clean-up after ourselves
        cache.delete(Manufacturer._content_type_cache_key)

    @override_settings(CONTENT_TYPE_CACHE_TIMEOUT=0)
    def test__content_type_caching_disabled(self):
        """
        Verify that the ContentType of the object is not cached.
        """

        # Ensure the cache is empty from previous tests
        cache.delete(Manufacturer._content_type_cache_key)

        with patch.object(Manufacturer, "_content_type", return_value=True) as mock__content_type:
            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            Manufacturer._content_type_cached  # ruff: ignore[useless-expression]
            Manufacturer(mock__content_type.call_count, 2)


class TreeModelTestCase(TestCase):
    """Tests for the behavior of tree models, using Location as a representative model."""

    def test_values(self):
        """Test that `.values()` works properly (https://github.com/nautobot/nautobot/issues/4812)."""
        queryset = Location.objects.filter(name="Campus-01")
        instance = queryset.first()
        values_dict = queryset.values().first()
        model_dict = queryset.first().__dict__
        values_subset_dict = queryset.values("id", "name", "last_updated").first()

        for key, value in values_dict.items():
            with self.subTest(description="values()", key=key):
                self.assertEqual(value, getattr(instance, key))

        for key, value in model_dict.items():
            if key.startswith("_"):
                continue
            with self.subTest(description="__dict__", key=key):
                self.assertEqual(value, getattr(instance, key))

        for key, value in values_subset_dict.items():
            with self.subTest(description="values(key, key, key...)", key=key):
                self.assertEqual(value, getattr(instance, key))

    def test_tree_max_depth(self):
        """Test that tree_max_depth() and the max_depth cached property are calculated correctly."""
        max_tree_depth = max(loc.tree_depth for loc in Location.objects.all().with_tree_fields())
        self.assertEqual(max_tree_depth, Location.objects.all().max_tree_depth())
        self.assertEqual(max_tree_depth, Location.objects.max_depth)

        # Add a new tree so that the max depth increases
        location_type = LocationType.objects.get(name="Campus")  # root type and infinitely nestable
        status = Status.objects.get_for_model(Location).first()
        loc = None
        for i in range(max_tree_depth + 2):
            loc = Location.objects.create(
                name=f"Nested Campus {i}", parent=loc, location_type=location_type, status=status
            )
        self.assertEqual(max_tree_depth + 1, Location.objects.all().max_tree_depth())
        self.assertEqual(max_tree_depth + 1, Location.objects.max_depth)

        # Delete the most-nested location so that the max depth decreases
        loc.delete()
        self.assertEqual(max_tree_depth, Location.objects.all().max_tree_depth())
        self.assertEqual(max_tree_depth, Location.objects.max_depth)


class RestrictedQuerySetTestCase(TestCase):
    """Tests for RestrictedQuerySet.restrict() and check_perms()."""

    @classmethod
    def setUpTestData(cls):
        cls.location_type = LocationType.objects.get(name="Campus")
        cls.status = Status.objects.get_for_model(Location).first()
        cls.locations = [
            Location.objects.create(
                name=f"restrict-test-{i}",
                location_type=cls.location_type,
                status=cls.status,
            )
            for i in range(3)
        ]

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_superuser_returns_all(self):
        """Superusers should bypass all permission restrictions."""
        self.user.is_superuser = True
        self.user.save()
        qs = Location.objects.restrict(self.user, "view")
        self.assertTrue(qs.filter(pk=self.locations[0].pk).exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_unauthenticated_returns_none(self):
        """An unauthenticated/anonymous user should get an empty queryset."""

        anon = AnonymousUser()
        qs = Location.objects.restrict(anon, "view")
        self.assertEqual(qs.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_no_permission_returns_none(self):
        """A user with no relevant permissions should get an empty queryset."""
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(qs.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_unconstrained_permission(self):
        """An ObjectPermission with null constraints should return all objects of the model."""
        self.add_permissions("dcim.view_location")
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(qs.count(), Location.objects.count())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_with_simple_constraint(self):
        """An ObjectPermission with a name constraint should filter correctly."""
        self.add_permissions("dcim.view_location", constraints={"name": self.locations[0].name})
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(list(qs), [self.locations[0]])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_with_multiple_constraint_sets(self):
        """An ObjectPermission with a list of constraints (OR'd together) should return the union."""
        self.add_permissions(
            "dcim.view_location",
            constraints=[
                {"name": self.locations[0].name},
                {"name": self.locations[1].name},
            ],
        )
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(set(qs), {self.locations[0], self.locations[1]})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_with_tag_constraint_single_matching_tag(self):
        """A tag-based constraint should work when an object has a single matching tag."""
        location_ct = ContentType.objects.get_for_model(Location)
        tag_ = Tag.objects.create(name="PAN_site1")
        tag_.content_types.add(location_ct)

        self.locations[0].tags.add(tag_)

        self.add_permissions("dcim.view_location", constraints={"tags__name__regex": "^PAN_.+$"})
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(list(qs), [self.locations[0]])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_with_tag_constraint_multiple_matching_tags_no_duplicates(self):
        """
        A tag-based constraint should not return duplicate objects when an object has multiple
        tags that all match the constraint regex.

        Regression test for https://github.com/nautobot/nautobot/issues/8690
        """
        location_ct = ContentType.objects.get_for_model(Location)
        tag1 = Tag.objects.create(name="PAN_XXX")
        tag1.content_types.add(location_ct)
        tag2 = Tag.objects.create(name="OT_PAN_XXX")
        tag2.content_types.add(location_ct)

        # Tag one location with BOTH matching tags
        self.locations[0].tags.add(tag1, tag2)

        self.add_permissions("dcim.view_location", constraints={"tags__name__regex": "^(PAN_|OT_PAN_).+$"})
        qs = Location.objects.restrict(self.user, "view")

        # The queryset should contain the location exactly once, not once per matching tag
        self.assertEqual(qs.count(), 1)
        self.assertEqual(list(qs), [self.locations[0]])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_check_perms_with_tag_constraint_multiple_matching_tags(self):
        """
        check_perms() should return True (not raise MultipleObjectsReturned) when an object
        has multiple tags matching the permission constraint.

        Regression test for https://github.com/nautobot/nautobot/issues/8690
        """
        location_ct = ContentType.objects.get_for_model(Location)
        tag1 = Tag.objects.create(name="PAN_YYY")
        tag1.content_types.add(location_ct)
        tag2 = Tag.objects.create(name="OT_PAN_YYY")
        tag2.content_types.add(location_ct)

        self.locations[0].tags.add(tag1, tag2)

        self.add_permissions(
            "dcim.view_location",
            "dcim.change_location",
            constraints={"tags__name__regex": "^(PAN_|OT_PAN_).+$"},
        )

        # check_perms should work without error for both actions
        self.assertTrue(Location.objects.check_perms(self.user, instance=self.locations[0], action="view"))
        self.assertTrue(Location.objects.check_perms(self.user, instance=self.locations[0], action="change"))
        # An untagged location should not be permitted
        self.assertFalse(Location.objects.check_perms(self.user, instance=self.locations[1], action="view"))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_with_tag_constraint_mixed_matching_and_nonmatching(self):
        """Only objects whose tags match the constraint should be returned, regardless of other tags."""
        location_ct = ContentType.objects.get_for_model(Location)
        matching_tag = Tag.objects.create(name="PAN_match")
        matching_tag.content_types.add(location_ct)
        nonmatching_tag = Tag.objects.create(name="unrelated_tag")
        nonmatching_tag.content_types.add(location_ct)

        # Location 0: has a matching tag
        self.locations[0].tags.add(matching_tag)
        # Location 1: has only a non-matching tag
        self.locations[1].tags.add(nonmatching_tag)
        # Location 2: no tags

        self.add_permissions("dcim.view_location", constraints={"tags__name__regex": "^PAN_.+$"})
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(list(qs), [self.locations[0]])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["dcim.location"])
    def test_restrict_exempt_permission(self):
        """Exempt view permissions should bypass restriction."""
        qs = Location.objects.restrict(self.user, "view")
        self.assertEqual(qs.count(), Location.objects.count())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_restrict_action_scoping(self):
        """A permission for 'view' should not grant 'change' access."""
        self.add_permissions("dcim.view_location")
        view_qs = Location.objects.restrict(self.user, "view")
        change_qs = Location.objects.restrict(self.user, "change")
        self.assertGreater(view_qs.count(), 0)
        self.assertEqual(change_qs.count(), 0)
