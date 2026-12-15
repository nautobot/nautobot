import contextlib
import importlib
import pkgutil
from types import SimpleNamespace
from unittest import mock
import warnings

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import connection
from django.db.models import IntegerField, Value
from django.template.loader import get_template
from django.test import override_settings, RequestFactory, SimpleTestCase, tag, TestCase
from django.test.utils import CaptureQueriesContext
import django_tables2 as tables
from django_tables2.utils import Accessor

import nautobot
from nautobot.circuits.models import Circuit
from nautobot.circuits.tables import CircuitTable
from nautobot.core.models.querysets import count_related
from nautobot.core.tables import BaseTable, ButtonsColumn, ComputedFieldColumn, LinkedCountColumn, ToggleColumn
from nautobot.core.templatetags import helpers
from nautobot.core.testing import AssertNoRepeatedQueries, TestCase as NautobotTestCase
from nautobot.dcim.api.serializers import DeviceSerializer, ManufacturerSerializer
from nautobot.dcim.models import (
    Device,
    Interface,
    InterfaceRedundancyGroupAssociation,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
    Rack,
    RackGroup,
)
from nautobot.dcim.tables import (
    DeviceTable,
    InterfaceRedundancyGroupAssociationTable,
    InventoryItemTable,
    LocationTable,
    LocationTypeTable,
    ManufacturerTable,
    RackGroupTable,
)
from nautobot.extras.choices import (
    ComputedFieldTypeChoices,
    CustomFieldTypeChoices,
    RelationshipTypeChoices,
    TemplateContextSourceChoices,
)
from nautobot.extras.models import (
    ApprovalWorkflowStage,
    ComputedField,
    CustomField,
    JobLogEntry,
    Relationship,
    RelationshipAssociation,
    Role,
)
from nautobot.extras.tables import JobLogEntryTable, RoleTable
from nautobot.ipam.api.serializers import PrefixSerializer
from nautobot.ipam.models import IPAddress, Prefix, RIR
from nautobot.ipam.tables import PrefixTable, RIRTable
from nautobot.tenancy.tables import TenantGroupTable
from nautobot.users.models import User
from nautobot.wireless.models import WirelessNetwork
from nautobot.wireless.tables import WirelessNetworkTable


class TableTestCase(TestCase):
    maxDiff = None

    def _validate_sorted_tree_queryset_same_with_table_queryset(self, queryset, table_class, field_name):
        with self.subTest(f"Assert sorting {table_class.__name__} on '{field_name}'"):
            table = table_class(queryset.with_tree_fields(), order_by=field_name)
            table_queryset_data = table.data.data.values_list(field_name, flat=True)
            sorted_queryset = queryset.with_tree_fields().order_by(field_name).values_list(field_name, flat=True)
            self.assertEqual(list(table_queryset_data), list(sorted_queryset))

        with self.subTest(f"Assert sorting {table_class.__name__} on '-{field_name}'"):
            table = table_class(queryset.with_tree_fields(), order_by=f"-{field_name}")
            table_queryset_data = table.data.data.values_list(field_name, flat=True)
            sorted_queryset = queryset.with_tree_fields().order_by(f"-{field_name}").values_list(field_name, flat=True)
            self.assertEqual(list(table_queryset_data), list(sorted_queryset))

    @tag("example_app")
    def test_tree_model_table_orderable(self):
        """Assert TreeNode model table are orderable."""
        location_type = LocationType.objects.get(name="Campus")
        locations = Location.objects.filter(location_type=location_type)
        devices = Device.objects.all()

        for i in range(3):
            RackGroup.objects.create(name=f"Rack Group {i}", location=locations[i])
            InventoryItem.objects.create(
                device=devices[i], name=f"Inventory Item {i}", manufacturer=devices[i].device_type.manufacturer
            )

        RackGroup.objects.create(
            name="Rack Group 3",
            location=locations[2],
            parent=RackGroup.objects.last(),
        )
        InventoryItem.objects.create(
            name="Inventory Item 3",
            device=devices[3],
            manufacturer=devices[3].device_type.manufacturer,
            parent=InventoryItem.objects.last(),
        )

        tree_node_model_tables = [
            LocationTable,
            LocationTypeTable,
            RackGroupTable,
            InventoryItemTable,
            TenantGroupTable,
        ]

        # Each of the table has at-least two sortable field_names in the field_names
        model_field_names = ["name", "location", "parent", "location_type", "manufacturer"]
        for table_class in tree_node_model_tables:
            queryset = table_class.Meta.model.objects.all()
            table_avail_fields = set(model_field_names) & set(table_class.Meta.fields)
            for table_field_name in table_avail_fields:
                self._validate_sorted_tree_queryset_same_with_table_queryset(queryset, table_class, table_field_name)

        # Test for `rack_count`
        queryset = RackGroupTable.Meta.model.objects.annotate(rack_count=count_related(Rack, "rack_group")).all()
        self._validate_sorted_tree_queryset_same_with_table_queryset(queryset, RackGroupTable, "rack_count")

        # https://github.com/nautobot/nautobot/issues/7330 - sorting by custom field
        l1 = Location.objects.first()
        l1._custom_field_data["example_app_auto_custom_field"] = "alpha"
        l1.validated_save()
        l2 = Location.objects.last()
        l2._custom_field_data["example_app_auto_custom_field"] = "omega"
        l2.validated_save()
        table = LocationTable(
            Location.objects.exclude(_custom_field_data__example_app_auto_custom_field="Default value")
        )

        table.order_by = ["cf_example_app_auto_custom_field"]
        table_queryset_data = table.data.data.values_list("pk", flat=True)
        sorted_queryset = (
            Location.objects.with_tree_fields()
            .exclude(_custom_field_data__example_app_auto_custom_field="Default value")
            .order_by("_custom_field_data__example_app_auto_custom_field")
            .values_list("pk", flat=True)
        )
        self.assertEqual(list(table_queryset_data), list(sorted_queryset))

        table.order_by = ["-cf_example_app_auto_custom_field"]
        table_queryset_data = table.data.data.values_list("pk", flat=True)
        sorted_queryset = (
            Location.objects.with_tree_fields()
            .exclude(_custom_field_data__example_app_auto_custom_field="Default value")
            .order_by("-_custom_field_data__example_app_auto_custom_field")
            .values_list("pk", flat=True)
        )
        self.assertEqual(list(table_queryset_data), list(sorted_queryset))

    @tag("example_app")
    def test_base_table_apis(self):
        """
        Test BaseTable APIs, specifically visible_columns and configurable_columns.
        Assert that they gave the correct results.
        """
        # Wireless Network Table
        wn_table = WirelessNetworkTable(WirelessNetwork.objects.all(), exclude=["enabled", "hidden"])
        wn_table.columns.hide("description")
        expected_visible_columns = [
            "name",
            "ssid",
            "mode",
            "authentication",
            "actions",
        ]
        expected_configurable_columns = [
            ("name", "Name"),
            ("ssid", "SSID"),
            ("mode", "Mode"),
            ("authentication", "Authentication"),
            ("secrets_group", "Secrets group"),
            ("description", "Description"),
            ("tags", "Tags"),
            ("dynamic_group_count", "Dynamic Groups"),
        ]
        self.assertEqual(wn_table.visible_columns, expected_visible_columns)
        self.assertEqual(wn_table.configurable_columns, expected_configurable_columns)

        # Location Table
        location_table = LocationTable(Location.objects.all(), exclude=["parent", "tenant"])
        location_table.columns.hide("description")
        location_table.columns.hide("tags")
        expected_visible_columns = ["name", "status", "actions"]
        expected_configurable_columns = [
            ("name", "Name"),
            ("status", "Status"),
            ("location_type", "Location type"),
            ("description", "Description"),
            ("facility", "Facility"),
            ("asn", "ASN"),
            ("time_zone", "Time zone"),
            ("physical_address", "Physical address"),
            ("shipping_address", "Shipping address"),
            ("latitude", "Latitude"),
            ("longitude", "Longitude"),
            ("contact_name", "Contact name"),
            ("contact_phone", "Contact phone"),
            ("contact_email", "Contact E-mail"),
            ("tags", "Tags"),
            ("dynamic_group_count", "Dynamic Groups"),
            ("cf_example_app_auto_custom_field", "Example App Automatically Added Custom Field"),
        ]
        self.assertEqual(location_table.visible_columns, expected_visible_columns)
        self.assertEqual(location_table.configurable_columns, expected_configurable_columns)

        # Circuit Table
        circuit_table = CircuitTable(Circuit.objects.all(), exclude=["provider", "circuit_termination_a"])
        circuit_table.columns.hide("tags")
        expected_visible_columns = [
            "cid",
            "circuit_type",
            "status",
            "circuit_termination_z",
            "description",
            "example_app_provider_asn",
            "actions",
        ]
        expected_configurable_columns = [
            ("cid", "ID"),
            ("circuit_type", "Circuit type"),
            ("status", "Status"),
            ("tenant", "Tenant"),
            ("circuit_termination_z", "Side Z"),
            ("install_date", "Date installed"),
            ("commit_rate", "Commit rate (Kbps)"),
            ("description", "Description"),
            ("tags", "Tags"),
            ("example_app_provider_asn", "Provider ASN"),
            ("dynamic_group_count", "Dynamic Groups"),
        ]
        self.assertEqual(circuit_table.visible_columns, expected_visible_columns)
        self.assertEqual(circuit_table.configurable_columns, expected_configurable_columns)

        # Job Log Entry Table (Job Log Entry is not Dynamic Group associable)
        job_log_entry_table = JobLogEntryTable(JobLogEntry.objects.all(), exclude=["created", "message"])
        job_log_entry_table.columns.hide("log_level")
        expected_visible_columns = ["grouping", "log_object"]
        expected_configurable_columns = [
            ("grouping", "Grouping"),
            ("log_level", "Level"),
            ("log_object", "Object"),
        ]
        self.assertEqual(job_log_entry_table.visible_columns, expected_visible_columns)
        self.assertEqual(job_log_entry_table.configurable_columns, expected_configurable_columns)


class BaseTableLinkedCountColumnTestCase(TestCase):
    """Covers the `count_fields` annotation pathway in `BaseTable.__init__`."""

    def test_basetable_construction_is_lazy(self):
        """Constructing a BaseTable around a lazy queryset must not query the DB.

        Querysets are lazy; column setup, annotation chaining, and prefetch
        wiring are pure-Python operations. Any DB query issued here is a sign
        that something forced evaluation of the queryset.
        """
        with CaptureQueriesContext(connection) as ctx:
            RIRTable(RIR.objects.all())
        self.assertEqual(
            len(ctx.captured_queries),
            0,
            f"BaseTable.__init__ issued {len(ctx.captured_queries)} DB queries; "
            "expected 0 because the input queryset is lazy.\n" + "\n".join(q["sql"] for q in ctx.captured_queries),
        )

    def test_annotation_applied_when_missing(self):
        """A LinkedCountColumn's annotation is applied when neither the queryset nor the model has it."""
        table = RIRTable(RIR.objects.all())
        self.assertIn("assigned_prefix_count", table.data.data.query.annotations)

    def test_annotation_preserved_when_already_on_queryset(self):
        """A caller-supplied annotation with the same name as a LinkedCountColumn is preserved, not overwritten."""
        qs = RIR.objects.annotate(assigned_prefix_count=Value(42, output_field=IntegerField()))
        table = RIRTable(qs)
        self.assertIn("assigned_prefix_count", table.data.data.query.annotations)
        row = table.data.data.first()
        if row is not None:
            self.assertEqual(row.assigned_prefix_count, 42)

    def test_annotation_skipped_when_model_defines_attribute(self):
        """The annotation is not applied if the model class already exposes the attribute."""
        RIR.assigned_prefix_count = property(lambda self: 999)
        try:
            table = RIRTable(RIR.objects.all())
            self.assertNotIn("assigned_prefix_count", table.data.data.query.annotations)
        finally:
            del RIR.assigned_prefix_count


class BaseTableOverviewColumnTestCase(TestCase):
    """Covers the `BaseTable` `overview` column."""

    class OverviewTable(BaseTable):
        pk = ToggleColumn()
        actions = ButtonsColumn(RIR)

        class Meta(BaseTable.Meta):
            model = RIR
            fields = ("pk", "name", "is_private", "actions")
            exclude = ("dynamic_group_count",)

    class OptedOutOverviewTable(OverviewTable):
        class Meta(BaseTable.Meta):
            model = RIR
            fields = ("pk", "name", "is_private", "actions")
            exclude = ("dynamic_group_count",)
            show_row_overviews = False

    class OverviewTableWithoutPk(BaseTable):
        class Meta(BaseTable.Meta):
            model = RIR
            fields = ("name", "is_private")
            exclude = ("dynamic_group_count",)

    def setUp(self):
        super().setUp()
        patcher = mock.patch("nautobot.core.views.utils.has_overview", return_value=True)
        self.mock_has_overview = patcher.start()
        self.addCleanup(patcher.stop)

    def get_overview_colspans(self, table):
        bound_column = table.columns["overview"]
        context = bound_column.column.get_context_data(
            record=RIR(),
            table=table,
            value=None,
            bound_column=bound_column,
            bound_row=SimpleNamespace(row_counter=0),
        )
        return {key: context[key] for key in ("colspan_offset", "colspan_content")}

    def test_meta_show_row_overviews(self):
        """`Meta.show_row_overviews` is on by default and a table can opt out of it."""
        self.assertTrue(self.OverviewTable.Meta.show_row_overviews)
        self.assertFalse(self.OptedOutOverviewTable.Meta.show_row_overviews)

    def test_argument_omitted(self):
        """Omitting the `row_overviews_visibility` argument leaves the column out."""
        table = self.OverviewTable(RIR.objects.none())
        self.assertEqual(table.visible_columns, ["name", "is_private", "actions"])

    def test_argument_show(self):
        """`RowOverviewsVisibility.SHOW` adds the column before the content columns."""
        table = self.OverviewTable(RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW)
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})

    def test_argument_table_default_defers_to_meta(self):
        """`RowOverviewsVisibility.TABLE_DEFAULT` defers to `Meta`, which opts in by default."""
        table = self.OverviewTable(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.TABLE_DEFAULT
        )
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})

    def test_argument_table_default_defers_to_meta_opting_out(self):
        """`RowOverviewsVisibility.TABLE_DEFAULT` defers to `Meta`, which opts out when explicitly set to False."""
        table = self.OptedOutOverviewTable(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.TABLE_DEFAULT
        )
        self.assertEqual(table.visible_columns, ["name", "is_private", "actions"])

    def test_argument_show_overrides_meta_opting_out(self):
        """An explicit `RowOverviewsVisibility.SHOW` overrides `Meta`, regardless of its value."""
        table = self.OptedOutOverviewTable(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW
        )
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})

    def test_model_without_overview(self):
        """No column is added for a model whose view cannot produce an overview."""
        self.mock_has_overview.return_value = False
        table = self.OverviewTable(RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW)
        self.assertEqual(table.visible_columns, ["name", "is_private", "actions"])

    def test_object_embedded_search_results(self):
        """Object-embedded search results never get the column, whatever was requested."""
        for visibility in (BaseTable.RowOverviewsVisibility.SHOW, BaseTable.RowOverviewsVisibility.TABLE_DEFAULT):
            with self.subTest(row_overviews_visibility=visibility):
                table = self.OverviewTable(
                    RIR.objects.none(),
                    row_overviews_visibility=visibility,
                    is_object_embedded_search_results=True,
                )
                self.assertEqual(table.visible_columns, ["name", "is_private"])

    def test_placed_after_visible_pk_column(self):
        """A visible `pk` column precedes the overview column and widens the colspan offset."""
        table = self.OverviewTable(RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW)
        table.columns.show("pk")
        self.assertEqual(table.visible_columns, ["pk", "overview", "name", "is_private", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 2, "colspan_content": 3})

    def test_placed_first_without_pk_column(self):
        """The column comes first on a table with no `pk` column."""
        table = self.OverviewTableWithoutPk(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW
        )
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 2})

    def test_user_column_configuration(self):
        """A user's saved column configuration reorders content columns without displacing the overview column."""
        user = User.objects.create_user(username="overview-column")
        user.set_config("tables.OverviewTable.columns", ["is_private", "name"], commit=True)
        table = self.OverviewTable(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW, user=user
        )
        self.assertEqual(table.visible_columns, ["overview", "is_private", "name", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})

    def test_extra_columns(self):
        """`extra_columns` count toward the content colspan."""
        table = self.OverviewTable(
            RIR.objects.none(),
            row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW,
            extra_columns=[("extra", tables.Column())],
        )
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private", "extra", "actions"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 4})

    def test_excluded_from_configurable_columns(self):
        """The column is not offered among the user-configurable columns."""
        table = self.OverviewTable(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW, configurable=True
        )
        self.assertNotIn("overview", [name for name, _ in table.configurable_columns])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})

    def test_configurable_table_without_actions_column(self):
        """A configurable table with no `actions` column spans the extra config button cell."""
        table = self.OverviewTableWithoutPk(
            RIR.objects.none(), row_overviews_visibility=BaseTable.RowOverviewsVisibility.SHOW, configurable=True
        )
        self.assertEqual(table.visible_columns, ["overview", "name", "is_private"])
        self.assertEqual(self.get_overview_colspans(table), {"colspan_offset": 1, "colspan_content": 3})


class BaseTableStickyHeadersTestCase(TestCase):
    """Covers how `BaseTable.__init__` applies `nb-table-sticky-headers` to the class string."""

    def test_argument_omitted(self):
        """The class string omits `nb-table-sticky-headers` when the `sticky_headers` kwarg is not passed and defaults to `False`."""
        table = RIRTable(RIR.objects.none())
        self.assertNotIn("nb-table-sticky-headers", table.attrs["class"].split())

    def test_argument_adds_marker_class(self):
        """`sticky_headers=True` appends `nb-table-sticky-headers` to the class string."""
        table = RIRTable(RIR.objects.none(), sticky_headers=True)
        self.assertIn("nb-table-sticky-headers", table.attrs["class"].split())

    def test_marker_class_joins_caller_supplied_classes(self):
        """An `attrs` dict supplied by the caller is preserved, with `nb-table-sticky-headers` appended to it when `sticky_headers=True`."""
        table = RIRTable(RIR.objects.none(), attrs={"class": "table"}, sticky_headers=True)
        self.assertEqual(table.attrs["class"].split(), ["table", "nb-table-sticky-headers"])

    def test_object_embedded_search_results(self):
        """`is_object_embedded_search_results=True` overrides `sticky_headers=True` and omits the class."""
        table = RIRTable(RIR.objects.none(), sticky_headers=True, is_object_embedded_search_results=True)
        self.assertNotIn("nb-table-sticky-headers", table.attrs["class"].split())


class LinkedCountColumnRenderTestCase(TestCase):
    def test_nested_lookup_with_none_mid_chain_falls_back_to_count(self):
        """A None partway through a nested `lookup` chain breaks the walk and falls back to the count badge."""
        column = LinkedCountColumn(
            viewname="dcim:device_list",
            url_params={"ip_addresses": "pk"},
            lookup="interfaces__device__name",
        )
        record = SimpleNamespace(
            pk="00000000-0000-0000-0000-000000000000",
            interfaces_device_name_list=[SimpleNamespace(device=None)],
        )
        rendered = column.render(bound_column=None, record=record, value=1)
        self.assertIn("badge", rendered)


class BaseTablePrefetchTestCase(TestCase):
    def test_content_types_column_uses_the_prefetch(self):
        content_type = ContentType.objects.get_for_model(Device)
        for i in range(12):
            Role.objects.create(name=f"Prefetch Test Role {i}").content_types.add(content_type)

        with AssertNoRepeatedQueries(self):
            table = RoleTable(Role.objects.filter(name__startswith="Prefetch Test Role"))
            for row in table.rows:
                row.get_cell("content_types")

    def test_to_many_accessor_after_a_foreign_key_is_prefetched(self):
        user = get_user_model().objects.create_user(username="BaseTablePrefetchTestCase")
        user.set_config(
            "tables.InterfaceRedundancyGroupAssociationTable.columns",
            ["interface", "interface__ip_addresses"],
            commit=True,
        )

        table = InterfaceRedundancyGroupAssociationTable(InterfaceRedundancyGroupAssociation.objects.all(), user=user)

        self.assertIn("interface__ip_addresses", table.data.data._prefetch_related_lookups)

    def test_relationship_column_uses_the_prefetch(self):
        location_type = ContentType.objects.get_for_model(Location)
        relationship = Relationship.objects.create(
            label="Prefetch Test",
            key="prefetch_test",
            source_type=location_type,
            destination_type=location_type,
            type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
        )
        # BaseTable adds relationship columns to the class's base_columns, and the rollback skips the cache invalidation.
        self.addCleanup(relationship.delete)
        self.addCleanup(LocationTable.base_columns.pop, "cr_prefetch_test_src", None)
        self.addCleanup(LocationTable.base_columns.pop, "cr_prefetch_test_dst", None)
        destination, *sources = Location.objects.all()[:13]
        self.assertEqual(len(sources), 12)
        for source in sources:
            RelationshipAssociation.objects.create(relationship=relationship, source=source, destination=destination)
        user = get_user_model().objects.create_user(username="BaseTablePrefetchTestCase")
        user.set_config("tables.LocationTable.columns", ["name", "cr_prefetch_test_src"], commit=True)

        with AssertNoRepeatedQueries(self):
            table = LocationTable(Location.objects.filter(pk__in=[source.pk for source in sources]), user=user)
            for row in table.rows:
                row.get_cell("cr_prefetch_test_src")


class BaseTableAccessorWalkTestCase(TestCase):
    """Records how BaseTable loads the related objects along each shape of column accessor."""

    def _optimized_queryset(self, table_model, column_accessor):
        class AccessorTable(BaseTable):
            accessed = tables.Column(accessor=column_accessor)

            class Meta(BaseTable.Meta):
                model = table_model
                default_columns = ("accessed",)

        return AccessorTable(table_model.objects.all()).data.data

    def test_accessor_shapes(self):
        cases = (
            # ForeignKeys only: one join.
            (Device, "tenant__tenant_group", {"tenant": {"tenant_group": {}}}, ()),
            # The walk stops at the first non-relation field.
            (Device, "tenant__name", {"tenant": {}}, ()),
            # A to-many hop with no ForeignKey before it.
            (Device, "interfaces", False, ("interfaces",)),
            # A ForeignKey after a to-many hop joins the prefetch.
            (Interface, "ip_addresses__parent", False, ("ip_addresses__parent",)),
            # A to-many hop after a ForeignKey: the ForeignKey is joined, and the prefetch runs through it.
            (
                InterfaceRedundancyGroupAssociation,
                "interface__ip_addresses",
                {"interface": {}},
                ("interface__ip_addresses",),
            ),
            (
                InterfaceRedundancyGroupAssociation,
                "interface__ip_addresses__parent",
                {"interface": {}},
                ("interface__ip_addresses__parent",),
            ),
            # A GenericForeignKey is prefetched only when no ForeignKey comes before it.
            (RelationshipAssociation, "source", False, ("source",)),
            (ApprovalWorkflowStage, "approval_workflow__object_under_review", {"approval_workflow": {}}, ()),
            # A reverse many-to-many hop is not followed.
            (IPAddress, "interfaces", False, ()),
        )
        for model, accessor, select_related, prefetch_related in cases:
            with self.subTest(model=model.__name__, accessor=accessor):
                queryset = self._optimized_queryset(model, accessor)
                self.assertEqual(queryset.query.select_related, select_related)
                self.assertEqual(queryset._prefetch_related_lookups, prefetch_related)


class ButtonsColumnTestCase(TestCase):
    """Covers how ButtonsColumn resolves the `buttons` argument."""

    def test_default_buttons_when_arg_omitted(self):
        """Omitting `buttons` falls back to the class default set."""
        column = ButtonsColumn(RIR)
        self.assertEqual(column.extra_context["buttons"], ButtonsColumn.buttons)

    def test_default_buttons_when_arg_none(self):
        """Passing buttons=None explicitly also falls back to the class default set."""
        column = ButtonsColumn(RIR, buttons=None)
        self.assertEqual(column.extra_context["buttons"], ButtonsColumn.buttons)

    def test_default_buttons_when_buttons_arg_is_missing(self):
        """Missing buttons argument falls back to the class default set."""
        column = ButtonsColumn(RIR)
        self.assertEqual(column.extra_context["buttons"], ButtonsColumn.buttons)

    def test_empty_tuple_means_no_buttons(self):
        """An empty tuple means no buttons, and must not fall back to the defaults."""
        column = ButtonsColumn(RIR, buttons=())
        self.assertEqual(column.extra_context["buttons"], ())

    def test_explicit_subset_is_preserved(self):
        """An explicit non-empty subset is passed through unchanged."""
        column = ButtonsColumn(RIR, buttons=("delete",))
        self.assertEqual(column.extra_context["buttons"], ("delete",))


class BaseTableTemplateColumnRequestTestCase(TestCase):
    """Covers the `request` that a `BaseTable`'s `TemplateColumn` templates see when rendered."""

    class RequestPathTable(BaseTable):
        request_path = tables.TemplateColumn(template_code="{{ request.path }}")

        class Meta(BaseTable.Meta):
            model = RIR
            fields = ("name", "request_path")

    def test_template_column_sees_current_request_without_request_config(self):
        """A table rendered without `RequestConfig`, as on detail-view tabs, still gives column templates the request."""
        rir = RIR.objects.create(name="Template Column Request RIR")
        table = self.RequestPathTable(RIR.objects.filter(pk=rir.pk))
        request = RequestFactory().get("/some/detail/view/")
        request.user = AnonymousUser()

        rendered = get_template("responsive_table.html").render({"table": table}, request)

        self.assertInHTML("<td>/some/detail/view/</td>", rendered)


class ComputedFieldColumnRenderTestCase(TestCase):
    """Covers the content-type guard in `ComputedFieldColumn.render`."""

    @classmethod
    def setUpTestData(cls):
        location_ct = ContentType.objects.get_for_model(Location)
        cls.text_field = ComputedField.objects.create(
            key="cf_render_text",
            label="Computed Field Text",
            template="{{ obj.name }}",
            fallback_value="error",
            content_type=location_ct,
        )
        cls.markdown_field = ComputedField.objects.create(
            key="cf_render_markdown",
            label="Computed Field Markdown",
            template="**{{ obj.name }}**",
            fallback_value="error",
            content_type=location_ct,
        )

    def test_render_evaluates_template_for_matching_row_type(self):
        """A record matching the computed field's content type is rendered via the template."""
        column = ComputedFieldColumn(self.text_field)
        record = Location(name="Matching Location")
        self.assertEqual(column.render(record=record), "Matching Location")

    def test_render_returns_placeholder_for_foreign_row_type(self):
        """A foreign model instance yields the placeholder, not the template output or fallback."""
        column = ComputedFieldColumn(self.text_field)
        # If the guard were missing, the template would render this name instead of a placeholder.
        record = LocationType(name="Should Not Render")
        self.assertEqual(column.render(record=record), helpers.placeholder(None))

    def test_render_returns_placeholder_for_non_model_row(self):
        """`available`-style rows (not model instances at all) also skip template evaluation."""
        column = ComputedFieldColumn(self.text_field)
        record = SimpleNamespace(name="Should Not Render")
        self.assertEqual(column.render(record=record), helpers.placeholder(None))

    def test_render_applies_markdown_output_type_for_matching_row(self):
        """Markdown computed fields still pass through the markdown renderer for matching rows."""
        self.markdown_field.output_type = ComputedFieldTypeChoices.TYPE_MARKDOWN
        column = ComputedFieldColumn(self.markdown_field)
        record = Location(name="Bold")
        self.assertEqual(column.render(record=record), helpers.render_markdown("**Bold**"))


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class ComputedFieldColumnUserTestCase(NautobotTestCase):
    def test_render_table_renders_serialized_computed_field_for_requesting_user(self):
        location = Location.objects.first()
        computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="status_name",
            label="Status Name",
            template="{{ obj.status.name }}",
            context_source=TemplateContextSourceChoices.SERIALIZED,
            context_depth=1,
        )

        class StatusNameTable(tables.Table):
            status_name = ComputedFieldColumn(computed_field)

        expected_cell = f"<td>{location.status.name}</td>"
        for permission, expect_value in ((None, False), ("extras.view_status", True)):
            with self.subTest(permission=permission):
                if permission:
                    self.add_permissions(permission)
                request = RequestFactory().get("/dcim/locations/")
                # A new instance, as the permission backend caches each user's permissions on the instance.
                request.user = get_user_model().objects.get(pk=self.user.pk)
                table = StatusNameTable(Location.objects.filter(pk=location.pk))

                rendered = get_template("responsive_table.html").render({"table": table}, request)

                if expect_value:
                    self.assertInHTML(expected_cell, rendered)
                else:
                    self.assertInHTML("<td></td>", rendered)


def _all_subclasses(cls):
    """Every subclass of `cls`, recursively."""
    subclasses = set()
    for subclass in cls.__subclasses__():
        subclasses.add(subclass)
        subclasses |= _all_subclasses(subclass)
    return subclasses


def _import_all_table_modules():
    """Import every `tables` module under `nautobot` so all `BaseTable` subclasses are registered."""
    for module_info in pkgutil.walk_packages(nautobot.__path__, f"{nautobot.__name__}."):
        if ".tables" not in module_info.name and not module_info.name.endswith("tables"):
            continue
        with contextlib.suppress(Exception):
            # Some optional/app modules aren't importable in every configuration; skipping them
            # only narrows coverage, and the assertion below is about what *is* importable.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                importlib.import_module(module_info.name)


class TableAccessorAuditTestCase(SimpleTestCase):
    """Static audit of every table column accessor, whether declared or derived from the column name.

    Pure introspection, no database access.
    Regression test for nautobot#9341.
    """

    def test_no_accessor_traverses_a_to_many_relation(self):
        """No column accessor may traverse a to-many relation and then keep going.

        `Accessor.resolve()` walks Python attributes, so a to-many relation yields a related manager,
        which has none of the target model's attributes. Any further path segment therefore raises,
        and `BoundRow._get_and_render_with` swallows the exception and renders the column default.
        The column silently degrades to a placeholder at HTTP 200, which is exactly how nautobot#9341
        shipped undetected past the list-view test suite.
        """
        _import_all_table_modules()
        violations = []
        for table in _all_subclasses(BaseTable):
            model = getattr(table._meta, "model", None)
            if model is None:
                continue
            for name, column in table.base_columns.items():
                accessor = column.accessor if column.accessor is not None else name
                bits = str(accessor).split(Accessor.SEPARATOR)
                current = model
                for index, bit in enumerate(bits):
                    if current is None:
                        break
                    try:
                        field = current._meta.get_field(bit)
                    except (FieldDoesNotExist, AttributeError):
                        break  # a property or method: not statically decidable, so leave it alone
                    if field.one_to_many or field.many_to_many:
                        if index < len(bits) - 1:
                            violations.append(f"{table.__module__}.{table.__name__}.{name} -> {accessor}")
                        break
                    if isinstance(field, GenericForeignKey):
                        break  # resolves to a single object, but its model isn't knowable statically
                    current = getattr(getattr(field, "remote_field", None), "model", None)
        self.assertEqual(
            sorted(violations),
            [],
            "These accessors traverse a to-many relation (a manager) and will render as placeholders. "
            "Route them through a property that returns a single object instead.",
        )


class SerializerPathsForVisibleColumnsTestCase(TestCase):
    """Tests for BaseTable.serializer_paths_(by|for)_visible_columns() (export field-selection defaults)."""

    def test_paths_by_column_reports_columns_it_cannot_place(self):
        """The mapping keeps a `None` entry per unplaceable column, which the list form drops."""
        computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Device),
            key="export_probe",
            label="Export Probe",
            template="{{ obj.name }}",
        )
        table = DeviceTable(Device.objects.all())
        # `DeviceTable` hides its non-default columns, and only what the view displays is exported
        table.columns.show(f"cpf_{computed_field.key}")
        mapping = table.serializer_paths_by_visible_column(DeviceSerializer)
        self.assertEqual(mapping["name"], "name")
        self.assertIsNone(mapping[f"cpf_{computed_field.key}"])  # rendered from a template, not a field
        # Non-data columns are not in the mapping at all, there being nothing to report about them
        self.assertNotIn("pk", mapping)
        self.assertNotIn("actions", mapping)
        self.assertNotIn(None, table.serializer_paths_for_visible_columns(DeviceSerializer))

    def test_count_column_becomes_the_relation_it_counts(self):
        """A count column carries the relation it counts, the count itself being unexportable.

        `PrefixTable.vrf_count` counts what `Prefix.vrfs` holds, and `PrefixSerializer` exposes that M2M
        to an export, so the export carries the VRFs themselves in the column's place. `vrfs` is one of
        the opt-in M2M fields, readable only when the serializer is instantiated the way an export
        instantiates it -- which is why the mapping has to build it that way.
        """
        table = PrefixTable(Prefix.objects.all())
        table.columns.show("vrf_count")
        self.assertIsInstance(table.columns["vrf_count"].column, LinkedCountColumn)
        self.assertNotIn("vrfs", PrefixSerializer(context={"request": None, "depth": 0}).fields)
        self.assertEqual(table.serializer_paths_by_visible_column(PrefixSerializer)["vrf_count"], "vrfs")

    def test_count_column_is_not_a_field_even_when_the_serializer_has_one(self):
        """Where the counted relation is not exposed, the column maps to nothing at all.

        `ManufacturerSerializer` declares `device_type_count`, but that field reads an annotation made
        for display; selecting it would put a column in an export with nothing in it. The relation the
        count stands for is identified, but `device_types` is not a field an export can emit either.
        """
        table = ManufacturerTable(Manufacturer.objects.all())
        column = table.columns["device_type_count"].column
        self.assertIsInstance(column, LinkedCountColumn)
        self.assertEqual(column.counted_relation(Manufacturer), "device_types")
        serializer_fields = ManufacturerSerializer(context={"request": None, "depth": 0}, for_import_export=True).fields
        self.assertIn("device_type_count", serializer_fields)
        self.assertNotIn("device_types", serializer_fields)
        self.assertIsNone(table.serializer_paths_by_visible_column(ManufacturerSerializer)["device_type_count"])

    def test_counted_relation_requires_the_two_ends_to_agree(self):
        """A coincidental relation to the counted model is not the relation being counted.

        This is what keeps a column counting through some other mechanism -- `dynamic_group_count`, via
        the static group associations -- from being mistaken for an unrelated M2M to the same model.
        """
        counted = LinkedCountColumn(viewname="ipam:vrf_list", url_params={"prefixes": "pk"})
        self.assertEqual(counted.counted_relation(Prefix), "vrfs")
        mismatched = LinkedCountColumn(
            viewname="ipam:vrf_list", url_params={"prefixes": "pk"}, reverse_lookup="through_something_else"
        )
        self.assertIsNone(mismatched.counted_relation(Prefix))

    def test_counted_relation_of_a_count_through_an_intermediate_model(self):
        """A count reached through an intermediate model has no one relation for a column to hold."""
        nested = LinkedCountColumn(
            viewname="circuits:circuit_list",
            url_params={"cloud_network": "name"},
            reverse_lookup="circuit_terminations__cloud_network",
            lookup="circuit_terminations__circuit",
        )
        self.assertIsNone(nested.counted_relation(Prefix))

    def test_custom_field_column_maps_to_its_own_name(self):
        """A custom-field column exports as `cf_<key>`, not as its `_custom_field_data` accessor."""
        custom_field = CustomField.objects.create(
            key="export_probe", label="Export Probe", type=CustomFieldTypeChoices.TYPE_TEXT
        )
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(Device)])
        table = DeviceTable(Device.objects.all())
        column_name = f"cf_{custom_field.key}"
        table.columns.show(column_name)  # `DeviceTable` hides its non-default columns
        self.assertEqual(str(table.columns[column_name].accessor), f"_custom_field_data__{custom_field.key}")
        self.assertEqual(table.serializer_paths_by_visible_column(DeviceSerializer)[column_name], column_name)

    def test_device_table_columns_map_to_serializer_paths(self):
        table = DeviceTable(Device.objects.all())
        paths = table.serializer_paths_for_visible_columns(DeviceSerializer)
        self.assertIn("name", paths)
        # Non-data columns are omitted
        self.assertNotIn("pk", paths)
        self.assertNotIn("actions", paths)
        # Every returned head is a serializer field or a custom-field reference
        serializer = DeviceSerializer(context={"request": None, "depth": 0})
        for path in paths:
            head = path.split("__", 1)[0]
            self.assertTrue(
                head in serializer.fields or head.startswith("cf_"),
                f"{path} does not correspond to a serializer field",
            )

    def test_column_override(self):
        class OverriddenDeviceTable(DeviceTable):
            column_serializer_field_overrides = {"name": "display", "status": None}

            class Meta(DeviceTable.Meta):
                pass

        table = OverriddenDeviceTable(Device.objects.all())
        paths = table.serializer_paths_for_visible_columns(DeviceSerializer)
        self.assertIn("display", paths)
        self.assertNotIn("name", paths)
        self.assertNotIn("status", paths)
