"""Tests for the CSV/JSON/YAML import/export format and the `ExportObjectList` / `ImportObjects` jobs.

Job-backed tests subclass `ImportExportJobTestCase`, which supplies `run_export()` and `run_import()`
plus helpers to read the produced file back (`export_text` / `export_lines` / `export_rows` /
`export_document`).

The serializer-level natural-key machinery this builds on is tested in `test_csv.py`; the job's
permission, saved-view and export-template behavior is in `test_jobs.ExportObjectListTest`.
"""

import codecs
import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest import mock
import uuid

from constance.test import override_config
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.core.files.base import ContentFile
from django.db import IntegrityError
from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, tag, TestCase
from django.urls import reverse
from django_celery_beat.models import PeriodicTask
from rest_framework import serializers
from rest_framework.exceptions import ParseError
import yaml

from nautobot.circuits.api.serializers import CircuitSerializer, CircuitTerminationSerializer
from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.api.import_export import (
    build_document_records,
    build_import_document,
    build_import_metadata,
    enumerate_field_paths,
    EXCLUDED_CSV_FIELDS,
    expand_relation_paths,
    EXPORT_FIELD_MAX_DEPTH,
    IMPORT_DOCUMENT_VERSION,
    nest_flat_dict,
    validate_field_paths,
)
from nautobot.core.api.parsers import (
    ImportDocumentParserMixin,
    NautobotCSVParser,
    NautobotJSONImportParser,
    NautobotYAMLImportParser,
    validate_import_version,
)
from nautobot.core.api.renderers import NautobotCSVRenderer
from nautobot.core.api.utils import get_serializer_for_model
from nautobot.core.choices import ImportModeChoices
from nautobot.core.constants import CSV_NO_OBJECT, CSV_NULL_TYPE
from nautobot.core.forms.widgets import ExportFieldSelect
from nautobot.core.jobs import ExportObjectList
from nautobot.core.jobs.import_utils import detect_import_format, natural_key_match_fields, validate_match_fields
from nautobot.core.testing import (
    create_job_result_and_run_job,
    get_job_class_and_model,
    TestCase as NautobotTestCase,
    TransactionTestCase,
)
from nautobot.core.testing.utils import temporarily_sensitive_fields
from nautobot.core.utils.lookup import get_filterset_for_model, get_view_for_model
from nautobot.core.utils.requests import NON_FILTER_PARAMS
from nautobot.dcim.api.serializers import (
    CableSerializer,
    DeviceSerializer,
    DeviceTypeSerializer,
    InterfaceSerializer,
    ManufacturerSerializer,
)
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import (
    Cable,
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
    Platform,
    Rack,
    RackReservation,
    SoftwareImageFile,
    SoftwareVersion,
)
from nautobot.extras.api.serializers import ObjectChangeSerializer, StatusSerializer
from nautobot.extras.choices import CustomFieldTypeChoices, JobResultStatusChoices, LogLevelChoices
from nautobot.extras.models import (
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    ApprovalWorkflowStageResponse,
    Contact,
    ContactAssociation,
    CustomField,
    ExportTemplate,
    FileProxy,
    JobLogEntry,
    Note,
    RelationshipAssociation,
    Role,
    SavedView,
    SecretsGroup,
    Status,
    Tag,
)
from nautobot.extras.utils import populate_model_features_registry
from nautobot.ipam.api.serializers import IPAddressSerializer, VLANSerializer
from nautobot.ipam.models import (
    IPAddress,
    IPAddressRange,
    Namespace,
    Prefix,
    RouteTarget,
    VLAN,
    VRF,
    VRFDeviceAssignment,
)
from nautobot.tenancy.models import Tenant
from nautobot.users.api.serializers import UserSerializer
from nautobot.users.models import ObjectPermission, Token

User = get_user_model()


@tag("unit")
class NestFlatDictTests(SimpleTestCase):
    """`nest_flat_dict` converts flat `a__b` keys to nested dicts (used by both export and import)."""

    def test_core_nest__flat_to_nested(self):
        result = nest_flat_dict({"name": "iface", "device__name": "dev", "device__tenant__name": "ten"})
        self.assertEqual(result, {"name": "iface", "device": {"name": "dev", "tenant": {"name": "ten"}}})

    def test_core_nest__nested_passthrough(self):
        self.assertEqual(nest_flat_dict({"name": "x", "color": "111111"}), {"name": "x", "color": "111111"})

    def test_core_nest__sentinels(self):
        result = nest_flat_dict(
            {"tenant__name": CSV_NO_OBJECT, "asset_tag": CSV_NULL_TYPE},
            null_sentinels=(CSV_NO_OBJECT, CSV_NULL_TYPE),
        )
        self.assertIsNone(result["tenant"]["name"])
        self.assertIsNone(result["asset_tag"])

    def test_core_nest__list_value_preserved(self):
        self.assertEqual(nest_flat_dict({"tags": ["a", "b"]}), {"tags": ["a", "b"]})


@tag("unit")
class OmitCoveredThroughFieldsTests(SimpleTestCase):
    """`_omit_covered_through_fields` decides whether an M2M column already carries its through data.

    Both branches that read a real relation are exercised end-to-end by the `test_adapter_export__m2m_*`
    tests below (`VRF.devices` renders the members, `SecretsGroup.secrets` renders the through rows). What
    only a stub reaches is a serializer field whose `source` is not a model field at all: no serializer in
    Nautobot spells an M2M field that way today, but `source="*"` is ordinary DRF, so an App's serializer
    can, and reporting the whole through model is the right answer when the column can't be identified.
    """

    def test_source_that_is_not_a_model_field(self):
        data_fields = ExportObjectList._omit_covered_through_fields(
            VRF, SimpleNamespace(source="*"), VRFDeviceAssignment, ["name", "rd"]
        )
        self.assertEqual(data_fields, ["name", "rd"])


class MatchFieldsTests(TestCase):
    """`ExportObjectList._get_match_fields` decides whether an export can carry import instructions.

    A file is only re-importable if it contains enough columns to identify each existing record, so an
    explicit field selection must stamp the match key only when the selection covers *every* natural-key
    lookup -- either the lookup itself (`manufacturer__name`) or the relation head that expands to it
    (`manufacturer`). Anything less and the file must not claim a key it cannot support.
    """

    def match_fields(self, model, export_field_paths=None):
        return ExportObjectList._get_match_fields(model, export_field_paths)

    def test_match__no_selection_uses_the_whole_natural_key(self):
        self.assertEqual(self.match_fields(Status), ["name"])
        self.assertEqual(self.match_fields(DeviceType), ["manufacturer", "model"])

    def test_match__selection_covering_the_key(self):
        self.assertEqual(self.match_fields(Status, ["name", "color"]), ["name"])

    def test_match__selection_omitting_the_key(self):
        self.assertIsNone(self.match_fields(Status, ["color"]))

    def test_match__composite_key_partially_covered(self):
        """All or nothing: `model` alone cannot identify a DeviceType without its manufacturer."""
        self.assertIsNone(self.match_fields(DeviceType, ["model"]))
        self.assertIsNone(self.match_fields(DeviceType, ["manufacturer"]))
        self.assertEqual(self.match_fields(DeviceType, ["model", "manufacturer__name"]), ["manufacturer", "model"])

    def test_match__relation_head_covers_its_lookups(self):
        """A bare relation expands to its own natural key, so selecting the head covers those lookups."""
        self.assertEqual(self.match_fields(DeviceType, ["model", "manufacturer"]), ["manufacturer", "model"])

    def test_match__nested_selection_that_is_not_the_natural_key(self):
        """A nested selection replaces the relation's default lookups, so this one covers nothing."""
        self.assertIsNone(self.match_fields(DeviceType, ["model", "manufacturer__description"]))

    def test_match__every_head_must_be_covered(self):
        """An Interface is keyed by its device *and* its module, so one of the two is not enough."""
        self.assertIn("module__pk", Interface.csv_natural_key_field_lookups())
        self.assertIsNone(self.match_fields(Interface, ["name", "device"]))
        self.assertEqual(self.match_fields(Interface, ["name", "device", "module"]), ["device", "module", "name"])

    # Locations nested two levels deep, whatever the test data holds, so that a Device's natural key is selected
    # partly through its location's "Natural key" option.
    @mock.patch.object(type(Location.objects), "max_depth", new_callable=mock.PropertyMock, return_value=2)
    def test_match__natural_key_rows_cover_the_key(self, _max_depth):
        """The rows the picker selects for a related object's natural key cover it as a match field.

        Expanded as the Job expands them, an Interface's `device` rows -- the device's own fields, and its location's
        "Natural key" option -- still stamp the match key, as selecting the bare `device` would.
        """
        device = next(
            entry for entry in enumerate_field_paths(InterfaceSerializer) if entry.path == "device"
        ).natural_key
        self.assertIn("device__location", device)
        export_field_paths = expand_relation_paths(Interface, ["name", *device, "module"])
        self.assertEqual(self.match_fields(Interface, export_field_paths), ["device", "module", "name"])

    def test_match__partial_lookup_of_a_relation_is_not_enough(self):
        """`device__name` is one of three `device__` lookups the key needs; naming it alone is not coverage."""
        self.assertIsNone(self.match_fields(Interface, ["name", "device__name"]))

    def test_match__model_without_a_natural_key(self):
        """No identifiable key means no directive, selection or not."""
        self.assertIsNone(self.match_fields(JobLogEntry))
        self.assertIsNone(self.match_fields(JobLogEntry, ["message"]))

    def test_match__every_natural_key_is_matchable(self):
        """Every model with a serializer and a natural key can be matched on that key, bar the few listed here.

        A model left out of default matching can still be matched on `id`, but can't be matched by a file from
        another instance, so one that joins this list should do so deliberately.
        """
        not_matchable = {
            "extras.fileproxy",  # Internal storage for Job file inputs, keyed on an automatic timestamp
            "extras.job",  # Discovered from code, and keyed on fields the serializer only reads
            "extras.note",  # Keyed on its author and creation time, both set automatically
            "extras.savedview",  # Unique only per owner, which the serializer takes from the request
        }
        for model in apps.get_models():
            try:
                serializer_class = get_serializer_for_model(model)
            except SerializerNotFound:
                continue
            try:
                model.csv_natural_key_field_lookups()
            except AttributeError:
                continue
            label = model._meta.label_lower
            with self.subTest(model=label):
                self.assertEqual(
                    natural_key_match_fields(model, serializer_class) is not None, label not in not_matchable
                )

    def test_match__pk_natural_key_matches_on_id(self):
        self.assertEqual(self.match_fields(VLAN), ["id"])
        self.assertEqual(self.match_fields(VLAN, ["id", "name"]), ["id"])
        self.assertIsNone(self.match_fields(VLAN, ["name"]))

    def test_match__serializer_declared_match_fields(self):
        """A serializer declares the match fields its model's natural key isn't spelled in."""
        # IPAddress natural-key is [parent__namespace, host] but its serializer has a custom `import_match_fields`
        self.assertEqual(self.match_fields(IPAddress), ["namespace", "address"])
        # Prefix natural-key is [namespace, network, prefix_length] but its serializer has custom `import_match_fields`
        self.assertEqual(self.match_fields(Prefix), ["prefix", "namespace"])
        # IPAddressRange natural-key is [parent__namespace, start_address] but its serializer has `import_match_fields`
        self.assertEqual(self.match_fields(IPAddressRange), ["namespace", "start_address"])

        # When explicitly providing `export_field_paths`, the serializer's `import_match_fields` still work as expected.
        # If the `export_field_paths` align with the `import_match_fields`, the `import_match_fields` are still used:
        self.assertEqual(self.match_fields(IPAddress, ["address", "namespace", "type"]), ["namespace", "address"])
        self.assertEqual(self.match_fields(IPAddress, ["address", "namespace__name"]), ["namespace", "address"])
        # If the `export_field_paths` don't cover the `import_match_fields`, None is returned, as usual.
        self.assertIsNone(self.match_fields(IPAddress, ["address"]))

    def test_match__serializer_only_field_needs_a_query_path(self):
        """A writable field that exists only on the serializer can't be matched on, unless mapped to a lookup."""

        class UnmappedNamespaceIPAddressSerializer(IPAddressSerializer):
            class Meta(IPAddressSerializer.Meta):
                related_field_query_paths = {}

        validate_match_fields(["address", "namespace"], IPAddressSerializer)
        with self.assertRaisesRegex(ValueError, r"Invalid match field\(s\): namespace\."):
            validate_match_fields(["address", "namespace"], UnmappedNamespaceIPAddressSerializer)


@tag("unit")
class BuildDocumentRecordsTests(SimpleTestCase):
    """`build_document_records` must collapse only genuinely-null relations.

    `CSV_NO_OBJECT` means "there is no related object at this hop"; `CSV_NULL_TYPE` means "the object
    exists, this one field of it is null". Only the former is a null reference.
    """

    def test_core_prune__null_relation(self):
        self.assertEqual(build_document_records([{"tenant__name": CSV_NO_OBJECT}]), [{"tenant": None}])

    def test_core_prune__null_nested_reference_kept(self):
        """A location that exists but has no parent keeps the location and nulls only the parent."""
        self.assertEqual(
            build_document_records([{"location__name": "Campus", "location__parent__name": CSV_NO_OBJECT}]),
            [{"location": {"name": "Campus", "parent": None}}],
        )

    def test_core_prune__nested_sentinel_does_not_null_its_parent(self):
        """A sentinel at `location__parent__name` reports `location__parent` as null, not `location`.

        Reachable when a field selection names only a nested path (`export_fields=["location__parent__name"]`),
        which today drops the relation's own natural-key lookups.
        """
        self.assertEqual(
            build_document_records([{"location__parent__name": CSV_NO_OBJECT}]),
            [{"location": {"parent": None}}],
        )

    def test_core_prune__all_null_field_values_kept(self):
        """A null for every selected field does not mean the related object is absent."""
        self.assertEqual(
            build_document_records([{"location__description": None}]),
            [{"location": {"description": None}}],
        )

    def test_core_prune__literal_null_string_survives(self):
        """`CSV_NULL_TYPE` is a CSV-only spelling; in a document it is just an ordinary string value."""
        self.assertEqual(
            build_document_records([{"location__description": CSV_NULL_TYPE}]),
            [{"location": {"description": CSV_NULL_TYPE}}],
        )

    def test_core_prune__empty_string_not_a_null_reference(self):
        self.assertEqual(build_document_records([{"location__name": ""}]), [{"location": {"name": ""}}])

    def test_core_prune__deeply_nested_reference(self):
        self.assertEqual(
            build_document_records(
                [
                    {
                        "location__name": "Campus",
                        "location__parent__name": "Region",
                        "location__parent__parent__name": CSV_NO_OBJECT,
                    }
                ]
            ),
            [{"location": {"name": "Campus", "parent": {"name": "Region", "parent": None}}}],
        )

    def test_core_prune__relation_itself_null_collapses_at_head(self):
        """A null relation sentinels its own natural key too, which is what nulls the head."""
        self.assertEqual(
            build_document_records([{"location__name": CSV_NO_OBJECT, "location__parent__name": CSV_NO_OBJECT}]),
            [{"location": None}],
        )

    def test_core_prune__composite_natural_key_relation_null(self):
        self.assertEqual(
            build_document_records(
                [{"device_type__model": CSV_NO_OBJECT, "device_type__manufacturer__name": CSV_NO_OBJECT}]
            ),
            [{"device_type": None}],
        )

    # `ApprovalWorkflowStage` is the only core model whose natural key has only nested lookups and that another
    # core model has a foreign key to.
    def stage_record(self, values=None):
        """Return a record with every lookup of the stage's natural key, set to `NoObject` unless `values` sets it."""
        return {
            f"approval_workflow_stage__{lookup}": (values or {}).get(lookup, CSV_NO_OBJECT)
            for lookup in ApprovalWorkflowStage.csv_natural_key_field_lookups()
        }

    def test_core_prune__relation_with_only_nested_lookups_null(self):
        """An empty relation with no lookup of its own becomes `None`, so the document imports."""
        self.assertEqual(
            build_document_records([self.stage_record()], model=ApprovalWorkflowStageResponse),
            [{"approval_workflow_stage": None}],
        )

    def test_core_prune__relation_with_only_nested_lookups_present(self):
        """A relation that exists stays a dict, and only the empty relations inside it become `None`."""
        record = self.stage_record({"approval_workflow_stage_definition__name": "Review"})
        stage = build_document_records([record], model=ApprovalWorkflowStageResponse)[0]["approval_workflow_stage"]
        self.assertEqual(stage["approval_workflow_stage_definition"]["name"], "Review")
        self.assertIsNone(stage["approval_workflow"])

    def test_core_prune__relation_with_partial_natural_key_kept(self):
        """A relation stays a dict when the record has only part of its natural key, such as one nested field."""
        record = {"approval_workflow_stage__approval_workflow_stage_definition__name": CSV_NO_OBJECT}
        self.assertEqual(
            build_document_records([record], model=ApprovalWorkflowStageResponse),
            [{"approval_workflow_stage": {"approval_workflow_stage_definition": None}}],
        )

    # -- custom fields have two spellings, chosen by the selection ---------------
    CF_RECORD = [{"name": "x", "custom_fields": {"a": 1, "b": 2}}]

    def test_core_cf__dict_kept_without_a_selection(self):
        self.assertEqual(build_document_records(self.CF_RECORD), self.CF_RECORD)

    def test_core_cf__dict_kept_when_named(self):
        """Naming `custom_fields` asks for the whole dict, as an unrestricted export produces."""
        self.assertEqual(build_document_records(self.CF_RECORD, field_order=["name", "custom_fields"]), self.CF_RECORD)

    def test_core_cf__selected_keys_become_top_level_entries(self):
        """A `cf_<key>` selection cannot be expressed inside the dict, so the dict gives way to flat keys."""
        self.assertEqual(
            build_document_records(self.CF_RECORD, field_order=["name", "cf_a"]),
            [{"name": "x", "cf_a": 1}],
        )

    def test_core_cf__unselected_key_is_dropped(self):
        """Only custom fields are filtered here; the serializer has already dropped unselected fields."""
        self.assertEqual(
            build_document_records([{"custom_fields": {"a": 1, "b": 2}}], field_order=["cf_b"]), [{"cf_b": 2}]
        )

    def test_core_cf__key_containing_the_separator_is_not_split(self):
        """A custom-field key may contain `__`; the flat entry must survive `nest_flat_dict` intact.

        Auto-slugification never produces a double underscore, but a key can be set explicitly.
        """
        self.assertEqual(
            build_document_records([{"custom_fields": {"my__field": "v"}}], field_order=["cf_my__field"]),
            [{"cf_my__field": "v"}],
        )

    def test_core_cf__selected_key_absent_from_the_record(self):
        """A selected key with no value for this object is present and null, not missing."""
        self.assertEqual(build_document_records([{"custom_fields": {"a": 1}}], field_order=["cf_b"]), [{"cf_b": None}])

    def test_core_prune__composite_natural_key_relation_present(self):
        self.assertEqual(
            build_document_records([{"device_type__model": "C9300", "device_type__manufacturer__name": "Cisco"}]),
            [{"device_type": {"model": "C9300", "manufacturer": {"name": "Cisco"}}}],
        )


@tag("unit")
class ImportMetadataTests(SimpleTestCase):
    """`build_import_metadata` is the single source of the self-describing metadata both formats stamp."""

    def test_core_metadata__version_is_an_integer(self):
        """The version is the integer 3, not a string; readers compare numerically."""
        self.assertIsInstance(IMPORT_DOCUMENT_VERSION, int)
        self.assertEqual(IMPORT_DOCUMENT_VERSION, 3)

    def test_core_metadata__keys_and_order(self):
        metadata = build_import_metadata("dcim.manufacturer", match_fields=["name"])
        self.assertEqual(list(metadata.keys()), ["nautobot_import_version", "model", "match_fields"])
        self.assertEqual(metadata["nautobot_import_version"], IMPORT_DOCUMENT_VERSION)
        self.assertEqual(metadata["model"], "dcim.manufacturer")
        self.assertEqual(metadata["match_fields"], ["name"])

    def test_core_metadata__omits_empty_match_fields(self):
        self.assertEqual(
            build_import_metadata("dcim.manufacturer"),
            {"nautobot_import_version": IMPORT_DOCUMENT_VERSION, "model": "dcim.manufacturer"},
        )

    def test_core_document__is_metadata_plus_records(self):
        """The JSON/YAML document is the shared metadata with `records` appended last."""
        records = [{"name": "Cisco"}]
        document = build_import_document("dcim.manufacturer", records, match_fields=["name"])
        self.assertEqual(list(document.keys()), ["nautobot_import_version", "model", "match_fields", "records"])
        self.assertEqual(document["records"], records)
        metadata = build_import_metadata("dcim.manufacturer", match_fields=["name"])
        self.assertEqual({key: document[key] for key in metadata}, metadata)

    def test_core_document__json_renders_version_unquoted(self):
        document = build_import_document("dcim.manufacturer", [{"name": "Cisco"}])
        self.assertIn('"nautobot_import_version": 3', json.dumps(document, indent=2, default=str))

    def test_core_document__yaml_renders_version_unquoted(self):
        document = build_import_document("dcim.manufacturer", [{"name": "Cisco"}])
        self.assertIn("nautobot_import_version: 3\n", yaml.safe_dump(document, sort_keys=False))


@tag("unit")
class DirectiveRowTests(SimpleTestCase):
    """The CSV counterpart of the document metadata: a leading `# key=value; ...` comment row."""

    def _first_line(self, match_fields=None):
        rendered = NautobotCSVRenderer().render(
            [{"name": "Cisco", "description": "x"}],
            renderer_context={"import_directives": build_import_metadata("dcim.manufacturer", match_fields)},
        )
        return rendered.splitlines()[0]

    def test_core_directive__row_contents(self):
        self.assertEqual(
            self._first_line(match_fields=["name"]),
            "# nautobot_import_version=3; model=dcim.manufacturer; match_fields=name",
        )

    def test_core_directive__written_even_without_match_fields(self):
        """Version and model are always present, so the row is never suppressed."""
        self.assertEqual(self._first_line(), "# nautobot_import_version=3; model=dcim.manufacturer")

    def test_core_directive__list_values_are_space_joined(self):
        line = self._first_line(match_fields=["name", "serial"])
        self.assertEqual(line, "# nautobot_import_version=3; model=dcim.manufacturer; match_fields=name serial")

    def test_core_directive__occupies_a_single_cell(self):
        """A one-cell directive survives a spreadsheet open-edit-save cycle; see render_directive_row."""
        rendered = NautobotCSVRenderer().render(
            [{"name": "Cisco"}],
            renderer_context={"import_directives": build_import_metadata("dcim.manufacturer", ["name", "serial"])},
        )
        self.assertEqual(len(next(csv.reader(StringIO(rendered)))), 1)

    def test_core_directive__precedes_the_header_row(self):
        rendered = NautobotCSVRenderer().render(
            [{"name": "Cisco", "description": "x"}],
            renderer_context={"import_directives": build_import_metadata("dcim.manufacturer", ["name"])},
        )
        lines = rendered.splitlines()
        self.assertTrue(lines[0].startswith("#"), lines[0])
        self.assertEqual(lines[1], "name,description")


# ===========================================================================
# Shared base — the run/read/assert cadence for job-backed tests
# ===========================================================================
class ImportExportJobTestCase(TransactionTestCase):
    """Shared fixtures + the setup→run→assert cadence for the ExportObjectList and ImportObjects jobs."""

    databases = ("default", "job_logs")

    # -- scenario setup --------------------------------------------------------
    def create_saved_view(self, model_class=Status, config=None):
        return SavedView.objects.create(
            name="Global default View",
            owner=self.user,
            view=f"{model_class._meta.app_label}:{model_class._meta.model_name}_list",
            is_global_default=True,
            config=config or {},
        )

    def create_user_with_table_config(self, table_name, columns, username="table-config-user"):
        """A superuser whose own table configuration displays exactly `columns` for the named table.

        A view's columns are resolved for the requesting user, so a test that exercises "match the list
        view" must ask for the picker as this user (`matched_columns(user=...)`).
        """
        user = User.objects.create(username=username, is_superuser=True)
        user.set_config(f"tables.{table_name}.columns", columns, commit=True)
        return user

    def create_status(self, name="test_update_status", color="111111"):
        status = Status.objects.create(name=name, color=color)
        status.content_types.set([ContentType.objects.get_for_model(Device)])
        return status

    def create_status_with_custom_fields(self, name="Custom Field Status"):
        """A Status with two text custom fields set, so a selection can name one and omit the other."""
        content_type = ContentType.objects.get_for_model(Status)
        for key in ("export_cf_a", "export_cf_b"):
            custom_field = CustomField.objects.create(key=key, label=key, type=CustomFieldTypeChoices.TYPE_TEXT)
            custom_field.validated_save()
            custom_field.content_types.set([content_type])
        status = Status.objects.create(name=name, color="123456")
        status._custom_field_data = {"export_cf_a": "A value", "export_cf_b": "B value"}
        status.validated_save()
        return status

    def create_rack_reservation(self):
        """A RackReservation, whose `user` FK is a relation to a model with no natural-key overlap."""
        location_type = LocationType.objects.create(name="Perm Location Type")
        location_type.content_types.add(ContentType.objects.get_for_model(Rack))
        location = Location.objects.create(
            name="Perm Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        rack = Rack.objects.create(
            name="Perm Rack", location=location, status=Status.objects.get_for_model(Rack).first(), u_height=10
        )
        reservation_owner = User.objects.create(
            username="reservation-owner", email="owner@example.com", is_superuser=True
        )
        return RackReservation.objects.create(
            rack=rack, units=[1, 2], user=reservation_owner, description="Perm Reservation"
        )

    def create_rack_reservation_and_limited_user(self):
        """A RackReservation plus a non-superuser who may view reservations but *not* users.

        The reservation's `user` FK is the interesting relation: `UserSerializer` exposes fields such as
        `email` and `is_superuser` that a RackReservation viewer has no business seeing.
        """
        self.create_rack_reservation()
        limited_user = User.objects.create(username="limited-user", is_superuser=False)
        permission = ObjectPermission.objects.create(name="View rack reservations", actions=["view"])
        permission.users.add(limited_user)
        permission.object_types.add(ContentType.objects.get_for_model(RackReservation))
        self.assertFalse(limited_user.has_perm("users.view_user"))
        return limited_user

    def create_device_type_with_software_image_files(self):
        """A DeviceType whose `software_image_files` M2M members have a composite (3-part) natural key."""
        manufacturer = Manufacturer.objects.create(name="M2M Composite Mfr")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="M2M Composite DT", u_height=1)
        software_version = SoftwareVersion.objects.create(
            platform=Platform.objects.create(name="M2M Composite Platform", manufacturer=manufacturer),
            version="1.2.3",
            status=Status.objects.get_for_model(SoftwareVersion).first(),
        )
        for image_file_name in ("m2m-composite-a.bin", "m2m-composite-b.bin"):
            device_type.software_image_files.add(
                SoftwareImageFile.objects.create(
                    software_version=software_version,
                    image_file_name=image_file_name,
                    status=Status.objects.get_for_model(SoftwareImageFile).first(),
                )
            )
        return list(device_type.software_image_files.all())

    def create_cable(self):
        """A Cable terminated on two Interfaces, for the M2M fields `CableSerializer` excludes."""
        location_type = LocationType.objects.create(name="M2M Cable Location Type")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(
            name="M2M Cable Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        manufacturer = Manufacturer.objects.create(name="M2M Cable Mfr")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="M2M Cable DT", u_height=1)
        role = Role.objects.create(name="M2M Cable Role")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        device = Device.objects.create(
            name="M2M Cable Device",
            device_type=device_type,
            role=role,
            status=Status.objects.get_for_model(Device).first(),
            location=location,
        )
        interface_status = Status.objects.get_for_model(Interface).first()
        interfaces = [
            Interface.objects.create(
                device=device,
                name=f"eth{index}",
                type=InterfaceTypeChoices.TYPE_1GE_FIXED,
                status=interface_status,
            )
            for index in (0, 1)
        ]
        return Cable.objects.create(
            termination_a=interfaces[0],
            termination_b=interfaces[1],
            status=Status.objects.get_for_model(Cable).first(),
        )

    # -- run the job -----------------------------------------------------------
    def run_export(
        self,
        *,
        model=Status,
        expected_status=JobResultStatusChoices.STATUS_SUCCESS,
        allow_issues=False,
        **kwargs,
    ):
        """Run ExportObjectList and assert its status.

        A successful export is also expected to log nothing at WARNING or above, so a test that
        deliberately provokes a warning must pass `allow_issues=True`.
        """
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs",
            "ExportObjectList",
            content_type=ContentType.objects.get_for_model(model).pk,
            **kwargs,
        )
        self.assertJobResultStatus(job_result, expected_status)
        if expected_status == JobResultStatusChoices.STATUS_SUCCESS and not allow_issues:
            self.assertNoIssues(job_result)
        return job_result

    def run_import(
        self, csv_data=None, *, model=Status, expected_status=JobResultStatusChoices.STATUS_SUCCESS, **kwargs
    ):
        """Run ImportObjects and assert its status.

        Unlike `run_export`, this does *not* assert the absence of warnings: several import paths log a
        warning as part of their expected behavior (rollback, "no objects were created"), so a test that
        cares asserts `assertNoIssues()` itself.
        """
        if csv_data is not None:
            kwargs["csv_data"] = csv_data
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs",
            "ImportObjects",
            content_type=ContentType.objects.get_for_model(model).pk,
            **kwargs,
        )
        self.assertJobResultStatus(job_result, expected_status)
        return job_result

    # -- read the produced export file ----------------------------------------
    def export_filename(self, job_result):
        return Path(job_result.files.first().file.name).name

    def _export_bytes(self, job_result):
        with job_result.files.first().file.open("rb") as fh:
            return fh.read()

    def export_text(self, job_result):
        return self._export_bytes(job_result).decode("utf-8").lstrip("﻿")

    def export_lines(self, job_result):
        return self.export_text(job_result).splitlines()

    def export_rows(self, job_result):
        """Parsed CSV data rows (directive/comment lines skipped)."""
        lines = [line for line in self.export_lines(job_result) if not line.startswith("#")]
        return list(csv.DictReader(StringIO("\n".join(lines))))

    def export_header(self, job_result):
        """The CSV header row's column names, in order (the leading directive line skipped)."""
        return next(line for line in self.export_lines(job_result) if not line.startswith("#")).split(",")

    def export_document(self, job_result):
        """The JSON or YAML export parsed into Python (chosen by file extension)."""
        text = self._export_bytes(job_result).decode("utf-8")
        return json.loads(text) if self.export_filename(job_result).endswith(".json") else yaml.safe_load(text)

    # -- assert the outcome ----------------------------------------------------
    def assertImport(self, job_result, *, created=None, updated=None, unchanged=None, match_fields=None, source=None):
        """Assert the upsert summary counters/metadata on the JobResult.result."""
        for key, expected in (
            ("created", created),
            ("updated", updated),
            ("unchanged", unchanged),
            ("effective_match_fields", match_fields),
            ("match_fields_source", source),
        ):
            if expected is not None:
                self.assertEqual(job_result.result[key], expected, key)

    def assertNoIssues(self, job_result):
        issues = JobLogEntry.objects.filter(
            job_result=job_result, log_level__in=[LogLevelChoices.LOG_WARNING, LogLevelChoices.LOG_ERROR]
        ).values_list("log_level", "message")
        self.assertFalse(issues.exists(), [f"{level}: {message}" for level, message in issues])

    def assertJobLogEntry(self, job_result, contains, *, level=None):
        qs = JobLogEntry.objects.filter(job_result=job_result, message__icontains=contains)
        if level is not None:
            qs = qs.filter(log_level=level)
        self.assertTrue(qs.exists(), f"Expected a {level or 'any'}-level log entry containing {contains!r}")


class ExportAdapterTests(ImportExportJobTestCase):
    """Per-format export behavior. The CSV/export-template/device-type-YAML basics live in
    `test_jobs.ExportObjectListTest`; these cover what the document format adds."""

    def test_adapter_export__json_nested(self):
        """JSON wraps records in the metadata document, with related fields nested under their parent key."""
        mfr = Manufacturer.objects.create(name="Document Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Document DT", u_height=1)
        doc = self.export_document(
            self.run_export(model=DeviceType, query_string="model=Document+DT", export_format="json")
        )
        self.assertEqual(doc["nautobot_import_version"], IMPORT_DOCUMENT_VERSION)
        self.assertEqual(doc["model"], "dcim.devicetype")
        self.assertIn("match_fields", doc)
        self.assertEqual(len(doc["records"]), 1)
        self.assertEqual(doc["records"][0]["model"], "Document DT")
        self.assertEqual(doc["records"][0]["manufacturer"], {"name": "Document Mfr"})  # nested, not flattened
        self.assertNotIn("url", doc["records"][0])

    def test_adapter_export__csv_stamps_directive(self):
        """CSV exports carry their own import instructions as the leading directive row."""
        self.assertEqual(
            self.export_lines(self.run_export())[0],
            f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=extras.status; match_fields=name",
        )

    def test_adapter_export__yaml_is_the_document_even_for_devicetype(self):
        """YAML always means the standard document, including for models that also have a to_yaml()."""
        mfr = Manufacturer.objects.create(name="Standard YAML Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Standard YAML DT", u_height=1)
        job_result = self.run_export(model=DeviceType, query_string="model=Standard+YAML+DT", export_format="yaml")
        self.assertEqual(self.export_filename(job_result), "nautobot_device_types.yaml")
        doc = self.export_document(job_result)
        self.assertEqual(doc["nautobot_import_version"], IMPORT_DOCUMENT_VERSION)
        self.assertEqual(doc["model"], "dcim.devicetype")
        self.assertEqual(doc["records"][0]["model"], "Standard YAML DT")
        self.assertEqual(doc["records"][0]["manufacturer"], {"name": "Standard YAML Mfr"})

    def test_adapter_export__devicetype_library_rejects_unsupported_model(self):
        """The devicetype-library format is only meaningful for models that implement to_yaml()."""
        job_result = self.run_export(
            export_format="devicetype_library", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(
            job_result, "does not support the devicetype-library format", level=LogLevelChoices.LOG_ERROR
        )
        self.assertFalse(job_result.files.exists())

    def test_adapter_export__generic_yaml(self):
        """A model without to_yaml() exports as the same document as JSON, dumped in declaration order."""
        self.create_status(name="test_yaml_export_status", color="112233")
        job_result = self.run_export(query_string="name=test_yaml_export_status", export_format="yaml")
        self.assertEqual(self.export_filename(job_result), "nautobot_statuses.yaml")

        doc = self.export_document(job_result)
        self.assertEqual(doc["nautobot_import_version"], IMPORT_DOCUMENT_VERSION)
        self.assertEqual(doc["model"], "extras.status")
        self.assertEqual(doc["match_fields"], ["name"])
        self.assertEqual(len(doc["records"]), 1)
        self.assertEqual(doc["records"][0]["name"], "test_yaml_export_status")
        self.assertEqual(doc["records"][0]["color"], "112233")

        # Dumped with sort_keys=False, so the version leads rather than the keys going alphabetical
        self.assertTrue(self.export_text(job_result).startswith("nautobot_import_version:"))

    def test_adapter_export__chunked_output_matches_unchunked(self):
        """An export serialized over many chunks writes exactly the file a single chunk would, in order."""
        self.assertGreater(Status.objects.count(), 4)
        for export_format in ("csv", "json", "yaml"):
            with self.subTest(export_format=export_format):
                single_chunk = self._export_bytes(
                    self.run_export(
                        query_string="sort=name",
                        export_format=export_format,
                        # content_types M2M doesn't have a guaranteed order so it may differ from export to export
                        export_fields="name,color",
                    )
                )
                with mock.patch.object(ExportObjectList, "export_chunk_size", 2):
                    many_chunks = self._export_bytes(
                        self.run_export(
                            query_string="sort=name", export_format=export_format, export_fields="name,color"
                        )
                    )
                self.assertEqual(many_chunks, single_chunk)

    def test_adapter_export__uuid_valued_lookup_is_canonically_formatted(self):
        """A UUID reached through a relation is hyphenated, as the object's own `id` is.

        The natural-key lookups are cast to a CharField in SQL, where a UUID column is `char(32)` on MySQL
        but a native type on PostgreSQL. Also reached by unrestricted exports, via `module__pk` and kin.
        """
        reservation = self.create_rack_reservation()
        row = self.export_rows(self.run_export(model=RackReservation, export_fields="description,user__id"))[0]
        self.assertEqual(row["user__id"], str(reservation.user.pk))
        self.assertIn("-", row["user__id"])

    def test_adapter_export__includes_non_default_m2m_columns(self):
        """The Job exports every M2M field, so the file can be re-imported in full.

        A REST `?format=csv` response for the same model has neither column -- see
        `test_csv.ExportingWidensM2MFieldsTest` for that contrast and the reasoning behind it.
        """
        namespace, _ = Namespace.objects.get_or_create(name="M2M Columns Namespace")
        VRF.objects.create(name="M2M Columns VRF", namespace=namespace)

        # Line 0 is the import directive, line 1 the header row
        headers = self.export_lines(self.run_export(model=VRF))[1].split(",")
        self.assertIn("import_targets", headers)
        self.assertIn("export_targets", headers)

    def test_adapter_export__m2m_through_data_is_reported_as_missing(self):
        """A relation whose through model records data about each pairing exports only the membership.

        `VRF.devices` is joined by `VRFDeviceAssignment`, which also records `rd` and `name`; the column
        of member natural keys can't carry those, so the Job says so and names where to find them.
        """
        namespace, _ = Namespace.objects.get_or_create(name="M2M Through Namespace")
        VRF.objects.create(name="M2M Through VRF", namespace=namespace)

        job_result = self.run_export(model=VRF)
        self.assertJobLogEntry(
            job_result,
            "`devices` is managed through `ipam.vrfdeviceassignment`, which also records `name`, `rd`",
            level=LogLevelChoices.LOG_INFO,
        )
        # Reported at INFO, not WARNING: the export is doing the right thing, just not the whole thing
        self.assertNoIssues(job_result)

    def test_adapter_export__m2m_field_absent_from_the_serializer_is_not_reported(self):
        """An M2M field the serializer omits has no column in the file, so there is nothing to report on.

        `CableSerializer` excludes the typed termination accessors (`interfaces`, `front_ports`, ...) in
        favor of its own `terminations` field. Their through model, `CableToCableTermination`, does record
        data about each pairing (`cable_end`, `connector`), so a report would be produced if the Job went
        looking for a column that isn't there.
        """
        self.create_cable()

        job_result = self.run_export(model=Cable)
        self.assertFalse(
            JobLogEntry.objects.filter(job_result=job_result, message__icontains="cabletocabletermination").exists()
        )
        headers = self.export_lines(job_result)[1].split(",")
        self.assertNotIn("interfaces", headers)

    def test_adapter_export__m2m_through_data_kept_by_the_member_key_is_not_reported(self):
        """No notice when the column already carries the through data.

        `SecretsGroup.secrets` is sourced from the association rows rather than the secrets, and their
        natural key spans `access_type`/`secret_type`, so nothing is lost and there is nothing to say.
        """
        SecretsGroup.objects.create(name="M2M Through Secrets Group")
        job_result = self.run_export(model=SecretsGroup)
        self.assertFalse(
            JobLogEntry.objects.filter(job_result=job_result, message__icontains="secretsgroupassociation").exists()
        )

    def test_adapter_export__m2m_scalar_members(self):
        """A scalar-keyed M2M is comma-joined for CSV but stays a list in either document format."""
        namespace, _ = Namespace.objects.get_or_create(name="M2M Export Namespace")
        vrf = VRF.objects.create(name="M2M Export VRF", namespace=namespace)
        for name in ("65000:1", "65000:2"):
            vrf.import_targets.add(RouteTarget.objects.create(name=name))

        row = next(r for r in self.export_rows(self.run_export(model=VRF)) if r["name"] == "M2M Export VRF")
        self.assertEqual(sorted(row["import_targets"].split(",")), ["65000:1", "65000:2"])

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(self.run_export(model=VRF, export_format=export_format))
                record = next(r for r in doc["records"] if r["name"] == "M2M Export VRF")
                self.assertEqual(sorted(record["import_targets"]), ["65000:1", "65000:2"])

    def test_adapter_export__m2m_scalar_member_containing_the_separator(self):
        """A member containing a comma is quoted inside the cell, so CSV still reads back two members."""
        namespace, _ = Namespace.objects.get_or_create(name="M2M Comma Namespace")
        vrf = VRF.objects.create(name="M2M Comma VRF", namespace=namespace)
        for name in ("65000:1", "65000:2,65000:3"):
            vrf.import_targets.add(RouteTarget.objects.create(name=name))

        row = next(r for r in self.export_rows(self.run_export(model=VRF)) if r["name"] == "M2M Comma VRF")
        self.assertEqual(
            sorted(NautobotCSVParser.split_list_cell(row["import_targets"])), ["65000:1", "65000:2,65000:3"]
        )

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(self.run_export(model=VRF, export_format=export_format))
                record = next(r for r in doc["records"] if r["name"] == "M2M Comma VRF")
                self.assertEqual(sorted(record["import_targets"]), ["65000:1", "65000:2,65000:3"])

    def test_adapter_export__m2m_tags(self):
        """`tags` is a TagsManager rather than a concrete M2M, but exports like any other scalar-keyed one."""
        namespace, _ = Namespace.objects.get_or_create(name="M2M Tags Namespace")
        vrf = VRF.objects.create(name="M2M Tags VRF", namespace=namespace)
        for name in ("m2m-export-tag-a", "m2m-export-tag-b"):
            tag_ = Tag.objects.create(name=name)
            tag_.content_types.add(ContentType.objects.get_for_model(VRF))
            vrf.tags.add(tag_)

        row = next(r for r in self.export_rows(self.run_export(model=VRF)) if r["name"] == "M2M Tags VRF")
        self.assertEqual(sorted(row["tags"].split(",")), ["m2m-export-tag-a", "m2m-export-tag-b"])

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(self.run_export(model=VRF, export_format=export_format))
                record = next(r for r in doc["records"] if r["name"] == "M2M Tags VRF")
                self.assertEqual(sorted(record["tags"]), ["m2m-export-tag-a", "m2m-export-tag-b"])

    def test_adapter_export__m2m_content_type_members(self):
        """An M2M to ContentType uses the scalar `<app_label>.<model>` key rather than a natural-key dict."""
        status = self.create_status(name="M2M CT Status")  # already carries dcim.device
        status.content_types.add(ContentType.objects.get_for_model(Rack))

        row = self.export_rows(self.run_export(query_string="name=M2M+CT+Status"))[0]
        self.assertEqual(sorted(row["content_types"].split(",")), ["dcim.device", "dcim.rack"])

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(
                    self.run_export(query_string="name=M2M+CT+Status", export_format=export_format)
                )
                self.assertEqual(sorted(doc["records"][0]["content_types"]), ["dcim.device", "dcim.rack"])

    def test_adapter_export__m2m_composite_members(self):
        """A composite-natural-key M2M renders each member by that key: a JSON cell in CSV, a nested dict
        in a document (where the member's own multi-hop lookups nest, just as the record's relations do).
        """
        software_image_files = self.create_device_type_with_software_image_files()
        expected_flat = [
            {
                "image_file_name": image_file.image_file_name,
                "software_version__platform__name": image_file.software_version.platform.name,
                "software_version__version": image_file.software_version.version,
            }
            for image_file in software_image_files
        ]
        expected_nested = [
            {
                "image_file_name": image_file.image_file_name,
                "software_version": {
                    "platform": {"name": image_file.software_version.platform.name},
                    "version": image_file.software_version.version,
                },
            }
            for image_file in software_image_files
        ]

        row = self.export_rows(self.run_export(model=DeviceType, query_string="model=M2M+Composite+DT"))[0]
        self.assertEqual(json.loads(row["software_image_files"]), expected_flat)

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(
                    self.run_export(
                        model=DeviceType, query_string="model=M2M+Composite+DT", export_format=export_format
                    )
                )
                self.assertEqual(doc["records"][0]["software_image_files"], expected_nested)

    def test_adapter_export__m2m_empty(self):
        """An M2M with no members is an empty cell in CSV and an empty list in either document format."""
        namespace, _ = Namespace.objects.get_or_create(name="M2M Empty Namespace")
        VRF.objects.create(name="M2M Empty VRF", namespace=namespace)

        row = next(r for r in self.export_rows(self.run_export(model=VRF)) if r["name"] == "M2M Empty VRF")
        self.assertEqual(row["import_targets"], "")

        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(self.run_export(model=VRF, export_format=export_format))
                record = next(r for r in doc["records"] if r["name"] == "M2M Empty VRF")
                self.assertEqual(record["import_targets"], [])


class ValidateFieldPathsTests(NautobotTestCase):
    """`validate_field_paths` vets an export field selection against the serializer field graph.

    DB-backed rather than `SimpleTestCase` because instantiating a serializer resolves ContentTypes (the
    `tags` field's queryset is built by `Tag.objects.get_for_model`), and because a `cf_<key>` reference is
    checked against the model's actual custom fields.

    Otherwise the check is structural rather than about row data, which is what lets the `ExportObjectList`
    job reject a bad selection before it starts serializing.
    """

    @classmethod
    def setUpTestData(cls):
        """A superuser, so that the structural tests below are unaffected by the permission gate."""
        cls.superuser = User.objects.create(username="paths-superuser", is_superuser=True)

    def assertPathsValid(self, serializer_class, paths, **kwargs):
        """Assert the selection is accepted (the function returns None and raises nothing)."""
        kwargs.setdefault("user", self.superuser)
        self.assertIsNone(validate_field_paths(serializer_class, paths, **kwargs))  # pylint: disable=missing-kwoa

    def assertPathsInvalid(self, serializer_class, paths, *expected_fragments, **kwargs):
        """Assert the selection is rejected, and that the message contains each expected fragment."""
        kwargs.setdefault("user", self.superuser)
        with self.assertRaises(ValueError) as context:
            validate_field_paths(serializer_class, paths, **kwargs)
        message = str(context.exception)
        self.assertTrue(message.startswith("Invalid field selection: "), message)
        for fragment in expected_fragments:
            self.assertIn(fragment, message)
        return message

    # -- accepted selections ---------------------------------------------------
    def test_validate__plain_field(self):
        self.assertPathsValid(StatusSerializer, ["name", "color"])

    def test_validate__relation_head_with_no_expansion(self):
        """A bare relation is a legal selection; the serializer expands it to the relation's natural key."""
        self.assertPathsValid(DeviceTypeSerializer, ["manufacturer"])

    def test_validate__single_hop_traversal(self):
        self.assertPathsValid(DeviceTypeSerializer, ["model", "manufacturer__name"])

    def test_validate__multi_hop_traversal(self):
        """Each segment is resolved through the *related* model's serializer, not the root's."""
        self.assertPathsValid(DeviceSerializer, ["device_type__manufacturer__name"])

    def test_validate__traversal_through_a_read_only_fk(self):
        """A relation with no queryset is resolved from the model, so traversal past it still works.

        `Circuit.circuit_termination_a` is `editable=False`, so DRF gives its serializer field no queryset
        and the target comes from `NautobotHyperlinkedRelatedField._related_model` instead -- which must name
        `CircuitTermination` rather than the `Circuit` that declares the field (see
        `test_api.RelatedModelResolutionTest`). Getting that wrong is invisible until a path traverses it.
        """
        self.assertIsNone(
            CircuitSerializer(context={"request": None, "depth": 0}).fields["circuit_termination_a"].queryset
        )
        self.assertPathsValid(CircuitSerializer, ["cid", "circuit_termination_a__term_side"])
        # `cid` is a field of Circuit, not of CircuitTermination, so it must not validate past the hop
        self.assertNotIn("cid", CircuitTerminationSerializer(context={"request": None, "depth": 0}).fields)
        self.assertPathsInvalid(CircuitSerializer, ["circuit_termination_a__cid"], 'unknown field "cid"')

    def test_validate__at_the_maximum_depth(self):
        """`a__b__c__d` is three hops, which the default limit allows."""
        self.assertEqual(EXPORT_FIELD_MAX_DEPTH, 3)
        self.assertPathsValid(InterfaceSerializer, ["device__location__parent__name"])

    def test_validate__duplicate_paths_are_accepted(self):
        """Duplicates are not deduplicated here; the serializer/renderer tolerate a repeated selection."""
        self.assertPathsValid(StatusSerializer, ["name", "name"])

    def test_validate__export_only_m2m_field(self):
        """An opt-in M2M field is nameable, because validation instantiates the serializer as an export does.

        `software_image_files` is absent from a REST-mode `DeviceTypeSerializer` and only becomes readable
        under `for_import_export=True` -- but the export emits it by default (`test_adapter_export__m2m_composite_members`),
        so a selection has to be able to name it.
        """
        self.assertNotIn("software_image_files", DeviceTypeSerializer(context={"request": None, "depth": 0}).fields)
        self.assertPathsValid(DeviceTypeSerializer, ["model", "software_image_files"])

    def test_validate__field_that_export_mode_drops_is_rejected(self):
        """The converse: a field the export cannot emit is refused even though REST has it.

        `CableSerializer.terminations` is replaced by the typed accessors under `for_import_export=True`, so there
        would be no such column in the file.
        """
        self.assertIn("terminations", CableSerializer(context={"request": None, "depth": 0}).fields)
        self.assertPathsInvalid(CableSerializer, ["terminations"], 'unknown field "terminations"')

    # -- rejected selections ---------------------------------------------------
    def test_validate__unknown_head(self):
        self.assertPathsInvalid(StatusSerializer, ["no_such_field"], '"no_such_field": unknown field "no_such_field"')

    def test_validate__unknown_nested_segment(self):
        """The error names the offending segment as well as the whole path it came from."""
        self.assertPathsInvalid(
            DeviceSerializer,
            ["device_type__no_such_field"],
            '"device_type__no_such_field": unknown field "no_such_field"',
        )

    def test_validate__scalar_field_cannot_be_expanded(self):
        self.assertPathsInvalid(
            StatusSerializer, ["name__x"], '"name__x": "name" is not a related field and cannot be expanded'
        )

    def test_validate__non_relation_dict_field_cannot_be_expanded(self):
        """`custom_fields` is a dict-valued field, not a relation; `cf_<key>` is the way to name one."""
        self.assertPathsInvalid(
            DeviceSerializer,
            ["custom_fields__x"],
            '"custom_fields" is not a related field and cannot be expanded',
        )

    def test_validate__m2m_cannot_be_traversed(self):
        """Traversing a to-many relation is refused with a message specific to that reason.

        A current limitation of the mechanism rather than of the file format -- see
        `_traversable_relation_target`. Selecting `tags` itself is valid and yields the tag names.
        """
        self.assertPathsInvalid(
            DeviceSerializer, ["tags__name"], '"tags__name": cannot traverse into many-to-many field "tags"'
        )

    def test_validate__m2m_of_content_types_cannot_be_traversed(self):
        """Also refused when the M2M members are ContentTypes rather than Nautobot objects."""
        self.assertPathsInvalid(
            StatusSerializer, ["content_types__app_label"], 'cannot traverse into many-to-many field "content_types"'
        )

    def test_validate__beyond_the_maximum_depth(self):
        self.assertPathsInvalid(
            InterfaceSerializer,
            ["device__location__parent__parent__name"],
            '"device__location__parent__parent__name" traverses more than 3 relations',
        )

    def test_validate__maximum_depth_is_configurable(self):
        """`max_depth` is a parameter; the constant is only its default."""
        self.assertPathsInvalid(
            InterfaceSerializer,
            ["device__location__parent__name"],
            "traverses more than 2 relations",
            max_depth=2,
        )
        self.assertPathsInvalid(InterfaceSerializer, ["device__name"], "more than 0 relations", max_depth=0)

    def test_validate__depth_counts_the_path_not_its_expansion(self):
        """The limit bounds the relations a path *names*; the natural-key expansion is not counted.

        A path ending at a relation is emitted as that relation's natural-key lookups, which add hops.
        Those are not the user's choice and are not charged against the limit -- an unrestricted export of
        the same model already emits them, so counting them would make a selective export stricter than a
        full one, and would reject bare field names outright. See `EXPORT_FIELD_MAX_DEPTH`.
        """
        # `device` names no relation traversal at all, yet is emitted two hops deep
        emitted = [f"device__{lookup}" for lookup in Device.csv_natural_key_field_lookups()]
        self.assertIn("device__tenant__name", emitted)
        self.assertPathsValid(InterfaceSerializer, ["device"], max_depth=0)

        # ...and a relation named at the limit is accepted even though its expansion goes past it
        self.assertGreater(max(lookup.count("__") for lookup in emitted), 1)
        self.assertPathsValid(InterfaceSerializer, ["device__location__parent"], max_depth=2)

    def test_validate__depth_is_checked_before_the_field_names(self):
        """An over-deep path is reported as too deep even when none of its segments exist."""
        message = self.assertPathsInvalid(StatusSerializer, ["a__b__c__d__e"], "traverses more than")
        self.assertNotIn("unknown field", message)

    def test_validate__every_invalid_path_is_reported(self):
        """One call reports all the problems, so a user fixes their selection in one pass."""
        message = self.assertPathsInvalid(
            StatusSerializer,
            ["name", "no_such_field", "color", "also_bad"],
            'unknown field "no_such_field"',
            'unknown field "also_bad"',
        )
        self.assertEqual(message.count(";"), 1)  # the two errors, semicolon-joined

    def test_validate__trailing_separator(self):
        """A trailing `__` leaves an empty final segment, which is reported as an unknown field."""
        self.assertPathsInvalid(DeviceTypeSerializer, ["manufacturer__"], 'unknown field ""')

    def test_validate__empty_path(self):
        self.assertPathsInvalid(StatusSerializer, [""], 'unknown field ""')

    def test_validate__no_paths_is_not_an_error(self):
        """An empty selection means "export everything", which the caller represents as no paths at all."""
        self.assertPathsValid(StatusSerializer, [])

    # -- custom fields ---------------------------------------------------------
    def create_custom_field(self, key, model):
        custom_field = CustomField.objects.create(key=key, label=key, type=CustomFieldTypeChoices.TYPE_TEXT)
        custom_field.validated_save()
        custom_field.content_types.set([ContentType.objects.get_for_model(model)])
        return custom_field

    def test_validate__custom_field_reference(self):
        """`cf_<key>` names a custom field, which lives under the serializer's `custom_fields` dict."""
        self.create_custom_field("my_field", Device)
        self.assertPathsValid(DeviceSerializer, ["name", "cf_my_field"])

    def test_validate__unknown_custom_field_is_rejected(self):
        """A `cf_<key>` naming no custom field of this model is an error, not a silently empty column."""
        self.create_custom_field("my_field", Device)
        self.assertPathsInvalid(
            DeviceSerializer, ["name", "cf_no_such_field"], '"cf_no_such_field": unknown custom field "no_such_field"'
        )

    def test_validate__custom_field_of_another_model_is_rejected(self):
        """Custom fields are per content type, so one belonging to another model does not count."""
        self.create_custom_field("my_field", Device)
        self.assertPathsInvalid(StatusSerializer, ["cf_my_field"], 'unknown custom field "my_field"')

    def test_validate__custom_field_reference_on_a_model_without_any(self):
        self.assertPathsInvalid(DeviceSerializer, ["cf_anything"], 'unknown custom field "anything"')

    def test_validate__bare_custom_field_prefix(self):
        """`cf_` on its own names no key, so it is reported the same way as any other unknown one."""
        self.assertPathsInvalid(DeviceSerializer, ["cf_"], 'unknown custom field ""')

    def test_validate__custom_field_reference_cannot_be_expanded(self):
        """Reported as unexpandable rather than unknown: the shape of the path is wrong either way."""
        self.create_custom_field("my_field", Device)
        self.assertPathsInvalid(
            DeviceSerializer,
            ["cf_my_field__nested"],
            '"cf_my_field__nested": custom-field references cannot be expanded',
        )

    # -- what may be traversed -------------------------------------------------
    def test_validate__traversal_of_a_field_declaring_no_target(self):
        """A relation is resolved from the model, so a field that names no target is still traversable.

        `ObjectChangeSerializer.changed_object_type` is a `ContentTypeField`: no queryset, no
        `_related_model`. The model knows it is a foreign key to `ContentType` all the same, so the segment
        past it is checked against `ContentTypeSerializer` rather than waved through.
        """
        self.assertPathsValid(ObjectChangeSerializer, ["changed_object_type__app_label"])
        self.assertPathsInvalid(
            ObjectChangeSerializer, ["changed_object_type__utter_nonsense"], 'unknown field "utter_nonsense"'
        )

    def test_validate__identity_field_is_not_a_relation(self):
        """`url` is a `RelatedField` subclass but not a relation: it is the object's own address.

        Sourced from `"*"` rather than a model field, so there is nothing to traverse to -- and it is
        stripped from documents entirely (`EXCLUDED_DOCUMENT_FIELDS`), so nothing downstream would have
        objected either.
        """
        self.assertIsInstance(
            DeviceSerializer(context={"request": None, "depth": 0}).fields["url"], serializers.RelatedField
        )
        self.assertPathsInvalid(
            DeviceSerializer, ["url__anything"], '"url" is not a related field and cannot be expanded'
        )

    def test_validate__write_only_field_is_rejected(self):
        """A write-only field is in `fields` but never in the output, so naming it has to be an error.

        `UserSerializer.password` is the only write-only field in core whose name is also a model field.
        Accepted, it would produce a file with no `password` column and no warning that one was dropped --
        or, as the only selection, a file with no columns at all.
        """
        serializer = UserSerializer(context={"request": None, "depth": 0}, for_import_export=True)
        self.assertIn("password", serializer.fields)
        self.assertNotIn("password", [field.field_name for field in serializer._readable_fields])
        self.assertPathsInvalid(
            UserSerializer, ["password"], '"password": "password" is write-only and cannot be exported'
        )
        # ...and it is reported rather than quietly ignored when mixed with exportable fields
        self.assertPathsInvalid(UserSerializer, ["username", "password"], "is write-only")

    def test_validate__annotation_backed_field_is_rejected(self):
        """A field that only renders from a queryset annotation cannot be exported, so naming it errors.

        `ManufacturerSerializer.device_type_count` reads an attribute that `ManufacturerViewSet` and
        `ManufacturerTable` annotate onto their own querysets. An export annotates nothing, so DRF skips
        the field -- accepted, this would produce a file with no `device_type_count` column and no
        indication that one was dropped.
        """
        serializer = ManufacturerSerializer(context={"request": None, "depth": 0}, for_import_export=True)
        self.assertIn("device_type_count", serializer.fields)
        self.assertFalse(hasattr(Manufacturer, "device_type_count"))
        self.assertPathsInvalid(
            ManufacturerSerializer,
            ["device_type_count"],
            '"device_type_count": "device_type_count" is computed for display only and cannot be exported',
        )
        # ...and it is reported rather than quietly ignored when mixed with exportable fields
        self.assertPathsInvalid(ManufacturerSerializer, ["name", "device_type_count"], "computed for display only")

    def test_validate__serializer_computed_field_is_still_allowed(self):
        """A field sourced from the object itself renders with no annotation, so it stays selectable.

        The counterpart to the test above: `display` and friends have no model field behind them either,
        but they read the whole object rather than an attribute of it.
        """
        serializer = ManufacturerSerializer(context={"request": None, "depth": 0}, for_import_export=True)
        for field_name in ("display", "object_type", "natural_slug"):
            with self.subTest(field=field_name):
                self.assertEqual(serializer.fields[field_name].source, "*")
                self.assertPathsValid(ManufacturerSerializer, [field_name])

    def test_validate__write_only_relation_is_rejected(self):
        """The same for a write-only relation, which the remaining four in core all are."""
        self.assertTrue(VLANSerializer(context={"request": None, "depth": 0}).fields["location"].write_only)
        self.assertPathsInvalid(VLANSerializer, ["vid", "location"], '"location" is write-only')

    def test_validate__serializer_only_relation_is_not_traversable(self):
        """A relation the serializer invents has no model field to traverse, so it cannot be expanded.

        `CableSerializer.termination_a_type` is a readable `ContentTypeField` left over from the model's
        pre-`terminations` shape, and it *does* carry a queryset -- so resolving the target from the
        serializer field would happily validate `termination_a_type__app_label` against
        `ContentTypeSerializer`, even though the lookup the export emits for it has nothing to resolve.
        """
        field = CableSerializer(context={"request": None, "depth": 0}, for_import_export=True).fields[
            "termination_a_type"
        ]
        self.assertFalse(field.write_only)
        self.assertIsNotNone(field.queryset)  # a target is available, but not from the model
        with self.assertRaises(FieldDoesNotExist):
            Cable._meta.get_field("termination_a_type")
        self.assertPathsInvalid(
            CableSerializer,
            ["termination_a_type__app_label"],
            '"termination_a_type" is not a related field and cannot be expanded',
        )

    def test_validate__traversal_is_deferred_when_the_related_model_has_no_serializer(self):
        """The one remaining deferral: a related model with no serializer is left to the database.

        No core model has such a relation today, so this patches the lookup to prove the branch; an App
        that registers a model without a serializer is the real case.
        """
        with mock.patch(
            "nautobot.core.api.import_export.get_serializer_for_model",
            side_effect=SerializerNotFound("no serializer"),
        ):
            self.assertPathsValid(DeviceSerializer, ["device_type__anything_at_all"])

    # -- permission on traversed models ----------------------------------------
    def limited_user(self):
        """A user who may view Devices but nothing they relate to."""
        user = User.objects.create(username="paths-limited-user", is_superuser=False)
        permission = ObjectPermission.objects.create(name="View devices", actions=["view"])
        permission.users.add(user)
        permission.object_types.add(ContentType.objects.get_for_model(Device))
        return user

    def test_validate__user_is_required(self):
        """`user` is keyword-only and mandatory, so enforcement cannot be skipped by omission."""
        with self.assertRaises(TypeError):
            validate_field_paths(DeviceSerializer, ["device_type__model"])  # pylint: disable=missing-kwoa

    def test_validate__unviewable_relation_cannot_be_traversed(self):
        self.assertPathsInvalid(
            DeviceSerializer,
            ["device_type__u_height"],
            '"device_type__u_height": requires permission to view dcim.devicetype',
            'only "id" may be selected',
            user=self.limited_user(),
        )

    def test_validate__id_of_an_unviewable_relation_is_allowed(self):
        self.assertPathsValid(DeviceSerializer, ["name", "device_type__id"], user=self.limited_user())

    def test_validate__bare_relation_needs_no_permission_on_the_related_model(self):
        """A bare relation exports its natural key, as the default export does, whatever the user may view.

        Naming the same fields explicitly reaches into the related model, so needs permission to view it.
        """
        user = self.limited_user()
        self.assertPathsValid(DeviceSerializer, ["location", "device_type"], user=user)
        self.assertPathsInvalid(
            DeviceSerializer,
            ["location__name"],
            '"location__name": requires permission to view dcim.location',
            user=user,
        )

    def test_validate__unviewable_relation_cannot_end_a_nested_path(self):
        """A nested path ending at a related object exports its natural key, so needs permission to view it."""
        self.add_permissions("dcim.view_device")
        self.assertPathsInvalid(
            InterfaceSerializer,
            ["device__primary_ip4"],
            '"device__primary_ip4": requires permission to view ipam.ipaddress',
            user=self.user,
        )
        self.add_permissions("ipam.view_ipaddress")
        user = User.objects.get(pk=self.user.pk)  # Discard the permission cache
        self.assertPathsValid(InterfaceSerializer, ["device__primary_ip4"], user=user)

    def test_validate__viewable_relation_can_be_traversed(self):
        """A superuser holds every permission, so the gate never fires for one."""
        self.assertPathsValid(DeviceSerializer, ["device_type__manufacturer__name"], user=self.superuser)

    def test_validate__permission_is_checked_before_the_field_exists(self):
        """The error must not depend on whether the named field exists, or it becomes an oracle.

        A user who cannot view DeviceTypes learns nothing about which fields one has.
        """
        user = self.limited_user()
        real = self.assertPathsInvalid(DeviceSerializer, ["device_type__u_height"], user=user)
        bogus = self.assertPathsInvalid(DeviceSerializer, ["device_type__no_such_field"], user=user)
        self.assertNotIn("unknown field", bogus)
        self.assertEqual(real.replace("device_type__u_height", "X"), bogus.replace("device_type__no_such_field", "X"))


class ExpandRelationPathsTests(NautobotTestCase):
    """`expand_relation_paths` spells a nested path ending at a related object as that object's natural key."""

    def test_expand__nested_relation(self):
        self.assertEqual(
            expand_relation_paths(SoftwareImageFile, ["image_file_name", "software_version__platform"]),
            ["image_file_name", "software_version__platform__name"],
        )

    def test_expand__other_paths_are_unchanged(self):
        for model, path in (
            (Device, "location"),  # A bare relation, which the serializer expands itself
            (Device, "device_type__model"),  # Not a relation
            (Device, "device_type__software_image_files"),  # A to-many relation
            (RelationshipAssociation, "relationship__source_type"),  # A relation with no natural-key lookups
            (Device, "device_type__no_such_field"),  # Not a field at all
            (Device, "cf_some_field"),
        ):
            with self.subTest(path=path):
                self.assertEqual(expand_relation_paths(model, [path]), [path])

    def test_expand__order_is_kept_and_duplicates_dropped(self):
        self.assertEqual(
            expand_relation_paths(
                SoftwareImageFile,
                ["software_version__platform", "image_file_name", "software_version__platform__name"],
            ),
            ["software_version__platform__name", "image_file_name"],
        )

    def test_expand__deeper_relation(self):
        """However deep, the related object's own natural key is used -- here a Prefix's, through an IPAddress."""
        self.assertEqual(
            expand_relation_paths(Interface, ["device__primary_ip4__parent"]),
            [
                "device__primary_ip4__parent__namespace__name",
                "device__primary_ip4__parent__network",
                "device__primary_ip4__parent__prefix_length",
            ],
        )


class ExportRelatedObjectPermissionTests(ImportExportJobTestCase):
    """What a user who cannot view a related model can nonetheless learn about it from an export.

    A selection must not become a way to read a model the user has no permission to view. This is the
    export-path analogue of what [GHSA-h8rv-c7c8-cvmx] fixed for `?depth=N` in the REST API; that fix does
    not reach here, because an export flattens related objects into database lookups rather than going
    through `return_nested_serializer_data_based_on_depth`, and `user_can_view_object` returns True outright
    when there is no request -- which is exactly how an export serializes.
    """

    def test_perm__selection_cannot_name_fields_of_an_unviewable_relation(self):
        """Naming a field of a related model the user cannot view fails the Job.

        Without this, `export_fields` would be a way to read `users.User` with only
        `dcim.view_rackreservation`: a default export of a RackReservation emits `user__username` alone, so
        `email` and `is_superuser` are reachable only through a selection.
        """
        limited_user = self.create_rack_reservation_and_limited_user()
        job_result = self.run_export(
            model=RackReservation,
            username=limited_user.username,
            export_fields="description,user__email,user__is_superuser",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "requires permission to view users.user", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    def test_perm__default_export_identifies_an_unviewable_relation_by_its_natural_key_only(self):
        """With no selection, an unviewable related object is exported as its natural key and nothing more."""
        limited_user = self.create_rack_reservation_and_limited_user()
        for export_format in ("csv", "json"):
            with self.subTest(export_format=export_format):
                job_result = self.run_export(
                    model=RackReservation, username=limited_user.username, export_format=export_format
                )
                if export_format == "csv":
                    row = self.export_rows(job_result)[0]
                    user_columns = sorted(key for key in row if key.startswith("user__"))
                    self.assertEqual(user_columns, ["user__username"])
                    self.assertEqual(row["user__username"], "reservation-owner")
                else:
                    record = self.export_document(job_result)["records"][0]
                    self.assertEqual(record["user"], {"username": "reservation-owner"})

    def test_perm__id_of_an_unviewable_relation_is_allowed(self):
        """`id` stays available: it is what an unviewable relation is reduced to.

        `display` is meant to join it, but is not yet selectable through a relation for anyone -- see
        `test_select__non_column_field_cannot_be_selected_through_a_relation`.
        """
        limited_user = self.create_rack_reservation_and_limited_user()
        rows = self.export_rows(
            self.run_export(model=RackReservation, username=limited_user.username, export_fields="description,user__id")
        )
        self.assertEqual(list(rows[0].keys()), ["description", "user__id"])
        self.assertEqual(rows[0]["user__id"], str(User.objects.get(username="reservation-owner").pk))

    def test_perm__a_permitted_relation_may_be_traversed(self):
        """Granting `users.view_user` makes the very same selection succeed.

        A positive control for the test above, which would also pass if the gate simply refused every
        traversal; this pins that what it checks is the permission.
        """
        limited_user = self.create_rack_reservation_and_limited_user()
        permission = ObjectPermission.objects.create(name="View users", actions=["view"])
        permission.users.add(limited_user)
        permission.object_types.add(ContentType.objects.get_for_model(User))
        rows = self.export_rows(
            self.run_export(
                model=RackReservation, username=limited_user.username, export_fields="description,user__email"
            )
        )
        self.assertEqual(rows[0]["user__email"], "owner@example.com")


class ExportFieldSelectionTests(ImportExportJobTestCase):
    def test_select__csv(self):
        """An explicit field selection yields exactly those columns, in selection order."""
        mfr = Manufacturer.objects.create(name="Selection Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Selection DT", u_height=1)
        lines = self.export_lines(
            self.run_export(
                model=DeviceType,
                query_string="model=Selection+DT",
                export_fields="model,manufacturer__name",
            )
        )
        self.assertEqual(
            lines[0],
            f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=dcim.devicetype; "
            "match_fields=manufacturer model",
        )
        self.assertEqual(lines[1], "model,manufacturer__name")
        self.assertEqual(lines[2], "Selection DT,Selection Mfr")

    # -- the match_fields directive under a selection ---------------------------
    # A selection can leave the file unable to identify its own records, in which case the export must not
    # stamp a match key. `MatchFieldsTests` covers the rule; these check what reaches the file.

    def test_select__directive_drops_the_key_when_the_selection_omits_it(self):
        """Selecting only non-key fields still writes a directive row, but with no match key in it."""
        self.create_status(name="test_selection_status", color="445566")
        lines = self.export_lines(self.run_export(query_string="name=test_selection_status", export_fields="color"))
        self.assertEqual(lines[0], f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=extras.status")
        self.assertEqual(lines[1], "color")
        self.assertEqual(lines[2], "445566")

    def test_select__directive_dropped_when_a_composite_key_is_half_covered(self):
        """`model` identifies a DeviceType only together with its manufacturer."""
        mfr = Manufacturer.objects.create(name="Half Key Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Half Key DT", u_height=1)
        lines = self.export_lines(
            self.run_export(model=DeviceType, query_string="model=Half+Key+DT", export_fields="model")
        )
        self.assertEqual(lines[0], f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=dcim.devicetype")
        self.assertEqual(lines[1], "model")

    def test_select__relation_head_covers_the_key_it_expands_to(self):
        """Selecting the bare relation stamps the key, and the columns it expands to are really in the file."""
        mfr = Manufacturer.objects.create(name="Head Key Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Head Key DT", u_height=1)
        lines = self.export_lines(
            self.run_export(model=DeviceType, query_string="model=Head+Key+DT", export_fields="model,manufacturer")
        )
        self.assertEqual(
            lines[0],
            f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=dcim.devicetype; "
            "match_fields=manufacturer model",
        )
        self.assertEqual(lines[1], "model,manufacturer__name")  # the claimed column is present
        self.assertEqual(lines[2], "Head Key DT,Head Key Mfr")

    def test_select__relation_head_together_with_its_fields(self):
        """A bare relation exports its natural key alongside any of its fields selected with it, kept together."""
        mfr = Manufacturer.objects.create(name="Both Mfr", description="Both description")
        DeviceType.objects.create(manufacturer=mfr, model="Both DT", u_height=1)
        lines = self.export_lines(
            self.run_export(
                model=DeviceType,
                query_string="model=Both+DT",
                export_fields="manufacturer,model,manufacturer__description",
            )
        )
        self.assertIn("match_fields=manufacturer model", lines[0])
        self.assertEqual(lines[1], "manufacturer__name,manufacturer__description,model")
        self.assertEqual(lines[2], "Both Mfr,Both description,Both DT")

        document = self.export_document(
            self.run_export(
                model=DeviceType,
                query_string="model=Both+DT",
                export_format="json",
                export_fields="manufacturer,model,manufacturer__description",
            )
        )
        self.assertEqual(
            document["records"],
            [{"manufacturer": {"name": "Both Mfr", "description": "Both description"}, "model": "Both DT"}],
        )

    def test_select__nested_relation_exports_its_natural_key(self):
        """A path ending at a relation *through* another is its natural key, just as one at the root is."""
        image_file = self.create_device_type_with_software_image_files()[0]
        rows = self.export_rows(
            self.run_export(
                model=SoftwareImageFile,
                query_string=f"id={image_file.pk}",
                export_fields="image_file_name,software_version__platform",
            )
        )
        self.assertEqual(list(rows[0]), ["image_file_name", "software_version__platform__name"])
        self.assertEqual(rows[0]["software_version__platform__name"], "M2M Composite Platform")

    def test_select__nested_selection_that_misses_the_key(self):
        """A nested selection replaces the relation's natural-key columns, so the key is not covered."""
        mfr = Manufacturer.objects.create(name="Miss Key Mfr", description="a description")
        DeviceType.objects.create(manufacturer=mfr, model="Miss Key DT", u_height=1)
        lines = self.export_lines(
            self.run_export(
                model=DeviceType,
                query_string="model=Miss+Key+DT",
                export_fields="model,manufacturer__description",
            )
        )
        self.assertEqual(lines[0], f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=dcim.devicetype")
        self.assertEqual(lines[1], "model,manufacturer__description")
        self.assertNotIn("manufacturer__name", lines[1])

    def test_select__document_match_fields(self):
        """The document metadata follows the same rule as the CSV directive."""
        mfr = Manufacturer.objects.create(name="Doc Key Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Doc Key DT", u_height=1)
        covered = self.export_document(
            self.run_export(
                model=DeviceType,
                query_string="model=Doc+Key+DT",
                export_format="json",
                export_fields="model,manufacturer__name",
            )
        )
        self.assertEqual(covered["match_fields"], ["manufacturer", "model"])
        self.assertEqual(list(covered.keys()), ["nautobot_import_version", "model", "match_fields", "records"])

        uncovered = self.export_document(
            self.run_export(
                model=DeviceType,
                query_string="model=Doc+Key+DT",
                export_format="json",
                export_fields="model",
            )
        )
        # `match_fields` is the only thing missing; the rest of the metadata is unaffected
        self.assertEqual(list(uncovered.keys()), ["nautobot_import_version", "model", "records"])
        # ...and the records really do carry only the selected field, so the dropped key is not recoverable
        self.assertEqual(uncovered["records"], [{"model": "Doc Key DT"}])

    def test_select__json(self):
        """Field selection applies to JSON document exports as well, with nested related fields."""
        mfr = Manufacturer.objects.create(name="Selection JSON Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Selection JSON DT", u_height=1)
        doc = self.export_document(
            self.run_export(
                model=DeviceType,
                query_string="model=Selection+JSON+DT",
                export_format="json",
                export_fields="model,manufacturer__name",
            )
        )
        self.assertEqual(
            doc["records"], [{"model": "Selection JSON DT", "manufacturer": {"name": "Selection JSON Mfr"}}]
        )

    def test_select__export_only_m2m_column(self):
        """An opt-in M2M column can be named explicitly, not just inherited from the default field set.

        `software_image_files` is only readable under `for_import_export=True`, which is why validation has to
        instantiate the serializer the same way the export does.
        """
        software_image_files = self.create_device_type_with_software_image_files()
        rows = self.export_rows(
            self.run_export(
                model=DeviceType,
                query_string="model=M2M+Composite+DT",
                export_fields="model,software_image_files",
            )
        )
        self.assertEqual(list(rows[0].keys()), ["model", "software_image_files"])
        self.assertEqual(rows[0]["model"], "M2M Composite DT")
        self.assertEqual(
            json.loads(rows[0]["software_image_files"]),
            [
                {
                    "image_file_name": image_file.image_file_name,
                    "software_version__platform__name": image_file.software_version.platform.name,
                    "software_version__version": image_file.software_version.version,
                }
                for image_file in software_image_files
            ],
        )

    def test_select__invalid(self):
        """An invalid field selection fails with a clear error naming the bad path."""
        job_result = self.run_export(
            export_fields="name,no_such_field", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result, message__contains="no_such_field", log_level=LogLevelChoices.LOG_ERROR
            ).exists()
        )

    def test_select__related_object_count_fails_rather_than_exporting_nothing(self):
        """Selecting a related-object count fails the Job instead of writing a file without that column.

        The count is a `queryset.annotate()` that the API viewset and the list table each make for
        themselves; an export makes none, so DRF skips the field and the column would just be absent.
        """
        Manufacturer.objects.create(name="Counted Mfr")
        job_result = self.run_export(
            model=Manufacturer,
            export_fields="name,device_type_count",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "computed for display only", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    # -- custom fields ---------------------------------------------------------
    # A `cf_<key>` entry is the only selection path that names something the serializer has no field for:
    # `OptInFieldsMixin` can only translate it into the `custom_fields` dict, which holds *every* custom
    # field of the object. CSV narrows that back down to the selected keys when it derives its `cf_*`
    # headers; the document formats do not, which is what `test_select__custom_field_in_a_document` pins.

    def test_select__custom_field_column(self):
        """A `cf_<key>` entry produces exactly that custom field's column, positioned by the selection."""
        self.create_status_with_custom_fields()
        lines = self.export_lines(
            self.run_export(query_string="name=Custom+Field+Status", export_fields="name,cf_export_cf_a")
        )
        self.assertEqual(lines[1], "name,cf_export_cf_a")  # cf_export_cf_b was not selected
        self.assertEqual(lines[2], "Custom Field Status,A value")

    def test_select__custom_field_ordering_is_honored(self):
        """A selected custom field takes its requested position, ahead of a concrete field."""
        self.create_status_with_custom_fields()
        lines = self.export_lines(
            self.run_export(query_string="name=Custom+Field+Status", export_fields="cf_export_cf_a,name")
        )
        self.assertEqual(lines[1], "cf_export_cf_a,name")
        self.assertEqual(lines[2], "A value,Custom Field Status")

    def test_select__custom_field_only_suppresses_the_match_directive(self):
        """Selecting only a custom field leaves the natural key uncovered, so no match key is stamped."""
        self.create_status_with_custom_fields()
        lines = self.export_lines(
            self.run_export(query_string="name=Custom+Field+Status", export_fields="cf_export_cf_a")
        )
        self.assertEqual(lines[0], f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=extras.status")
        self.assertNotIn("match_fields", lines[0])
        self.assertEqual(lines[1], "cf_export_cf_a")
        self.assertEqual(lines[2], "A value")

    def test_select__one_custom_field_of_several(self):
        """Only the named custom fields appear, whichever subset is asked for."""
        self.create_status_with_custom_fields()
        lines = self.export_lines(
            self.run_export(query_string="name=Custom+Field+Status", export_fields="cf_export_cf_b")
        )
        self.assertEqual(lines[1], "cf_export_cf_b")
        self.assertEqual(lines[2], "B value")

    def test_select__custom_field_in_a_document(self):
        """A named custom field becomes a top-level `cf_<key>` in a document, not a nested dict entry.

        One custom field cannot be named *inside* `custom_fields`, so a `cf_<key>` selection switches the
        document to the same flat spelling CSV uses.
        """
        self.create_status_with_custom_fields()
        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                doc = self.export_document(
                    self.run_export(
                        query_string="name=Custom+Field+Status",
                        export_format=export_format,
                        export_fields="name,cf_export_cf_a",
                    )
                )
                self.assertEqual(doc["records"], [{"name": "Custom Field Status", "cf_export_cf_a": "A value"}])

    def test_select__document_keys_follow_the_selection(self):
        """A selection lays a document's keys out in its own order, as it lays out CSV's columns."""
        self.create_status(name="zzz_key_order", color="123456")
        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                document = self.export_document(
                    self.run_export(
                        query_string="name=zzz_key_order",
                        export_format=export_format,
                        export_fields="color,name",
                    )
                )
                self.assertEqual(list(document["records"][0]), ["color", "name"])

    def test_select__document_keys_follow_the_selection_into_a_relation(self):
        """Down to the keys of a related object, a document nesting what CSV spells with `__`."""
        manufacturer = Manufacturer.objects.create(name="Key Order Mfr")
        DeviceType.objects.create(manufacturer=manufacturer, model="Key Order DT", u_height=1)
        document = self.export_document(
            self.run_export(
                model=DeviceType,
                query_string="model=Key+Order+DT",
                export_format="json",
                export_fields="model,manufacturer__description,manufacturer__name",
            )
        )
        record = document["records"][0]
        self.assertEqual(list(record), ["model", "manufacturer"])
        self.assertEqual(list(record["manufacturer"]), ["description", "name"])

    def test_select__custom_fields_dict_in_a_document(self):
        """Naming `custom_fields` keeps the nested dict, with every custom field in it."""
        self.create_status_with_custom_fields()
        doc = self.export_document(
            self.run_export(
                query_string="name=Custom+Field+Status",
                export_format="json",
                export_fields="name,custom_fields",
            )
        )
        self.assertEqual(
            doc["records"],
            [{"name": "Custom Field Status", "custom_fields": {"export_cf_a": "A value", "export_cf_b": "B value"}}],
        )

    def test_select__no_selection_keeps_the_custom_fields_dict_in_a_document(self):
        """With no selection the document is unchanged: custom fields stay nested."""
        self.create_status_with_custom_fields()
        doc = self.export_document(self.run_export(query_string="name=Custom+Field+Status", export_format="json"))
        self.assertEqual(doc["records"][0]["custom_fields"], {"export_cf_a": "A value", "export_cf_b": "B value"})

    def test_select__custom_fields_dict_may_be_named_directly(self):
        """Naming `custom_fields` asks for all of them, which is what both formats already produce."""
        self.create_status_with_custom_fields()
        lines = self.export_lines(
            self.run_export(query_string="name=Custom+Field+Status", export_fields="name,custom_fields")
        )
        self.assertEqual(lines[1], "name,cf_export_cf_a,cf_export_cf_b")
        self.assertEqual(lines[2], "Custom Field Status,A value,B value")

    def test_select__unknown_custom_field_fails(self):
        """A `cf_<key>` naming no custom field of the model fails the job rather than exporting nothing."""
        self.create_status_with_custom_fields()
        job_result = self.run_export(
            query_string="name=Custom+Field+Status",
            export_fields="name,cf_no_such_field",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, 'unknown custom field "no_such_field"', level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    def test_select__non_column_field_cannot_be_selected_through_a_relation(self):
        """A readable field that is not a database column fails cleanly when named through a relation.

        `display` is a model property and `url`/`object_type`/`natural_slug` are computed by the
        serializer, so none can be emitted as the database lookup a nested path becomes. Run as the default
        superuser to show this is a limit of the mechanism, not a permission check.
        """
        mfr = Manufacturer.objects.create(name="Non Column Mfr")
        DeviceType.objects.create(manufacturer=mfr, model="Non Column DT", u_height=1)
        for field_name in ("display", "url", "object_type", "natural_slug"):
            with self.subTest(field_name=field_name):
                job_result = self.run_export(
                    model=DeviceType,
                    query_string="model=Non+Column+DT",
                    export_fields=f"model,manufacturer__{field_name}",
                    expected_status=JobResultStatusChoices.STATUS_FAILURE,
                )
                self.assertJobLogEntry(
                    job_result,
                    f'"{field_name}" cannot yet be selected through a relation',
                    level=LogLevelChoices.LOG_ERROR,
                )

    def test_select__non_column_field_may_be_selected_on_the_object_itself(self):
        """The same fields are fine at the root, where they are rendered rather than looked up."""
        self.create_status(name="Non Column Status", color="123456")
        rows = self.export_rows(
            self.run_export(query_string="name=Non+Column+Status", export_fields="name,display,natural_slug")
        )
        self.assertEqual(rows[0]["display"], "Non Column Status")
        self.assertEqual(list(rows[0].keys()), ["name", "display", "natural_slug"])

    def test_select__write_only_field_fails_rather_than_exporting_nothing(self):
        """Selecting a write-only field fails the job instead of writing a file missing that column.

        `VLANSerializer.location` is write-only, so it is absent from `_readable_fields`; before this was
        validated, `export_fields="location"` produced a file with no columns and no rows at all.
        """
        job_result = self.run_export(
            model=VLAN, export_fields="vid,location", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(job_result, "is write-only and cannot be exported", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    def picker_field(self, model):
        """The Job's `export_fields` form field, configured for `model` as the rendered form configures it."""
        job_form = ExportObjectList.as_form(data={"content_type": str(ContentType.objects.get_for_model(model).pk)})
        return job_form.fields["export_fields"]

    def picker_paths(self, model):
        """The field paths the picker offers for a model, in the order it offers them."""
        field = self.picker_field(model)
        return field, [choice[0] for choice in field.choices]

    def test_select__form_expands_single_fk_relations(self):
        """The picker offers an orderable tree including single-FK relations expanded one level."""
        field, paths = self.picker_paths(Device)
        self.assertIn("name", paths)
        self.assertIn("device_type__manufacturer", paths)
        self.assertIn("status__name", paths)
        self.assertFalse([path for path in paths if path.startswith("tags__")])
        rendered = str(field.widget.render("export_fields", ["name"], attrs={"id": "id_export_fields"}))
        self.assertIn("nb-export-field-caret", rendered)
        self.assertIn("nb-export-nested", rendered)
        self.assertIn('id="id_export_fields_option_device_type__manufacturer"', rendered)
        self.assertIn('value="device_type__manufacturer__name"', rendered)

    def test_select__form_offers_what_an_export_emits(self):
        """The picker enumerates the *export's* field set: the read-only fields a default export emits are
        selectable, and the fields that have no flat spelling are not offered at all.

        Built from the import form's field list instead, as it once was, the picker could not offer any
        read-only field -- `id` and `display` among them -- so an untouched selection would have produced a
        narrower file than exporting with no selection at all.
        """
        _form, paths = self.picker_paths(Status)
        for field_name in ("id", "display", "object_type", "natural_slug", "created", "last_updated"):
            with self.subTest(field_name=field_name):
                self.assertIn(field_name, paths)
        for field_name in EXCLUDED_CSV_FIELDS:
            if field_name == "custom_fields":
                continue  # Offered at the root; see `test_select__form_offers_custom_fields_as_a_whole`
            with self.subTest(field_name=field_name):
                self.assertNotIn(field_name, paths)

    def test_select__form_offers_opt_in_m2m_fields(self):
        """A field readable only in export mode (`for_import_export=True`) is offered, being one an export emits."""
        _form, paths = self.picker_paths(DeviceType)
        self.assertIn("software_image_files", paths)

    def test_select__form_offers_each_custom_field(self):
        """Custom fields are offered one `cf_<key>` at a time, which is how a flat export spells them."""
        self.create_status_with_custom_fields()
        _form, paths = self.picker_paths(Status)
        self.assertIn("cf_export_cf_a", paths)
        self.assertIn("cf_export_cf_b", paths)

    def test_select__form_offers_custom_fields_as_a_whole(self):
        """`custom_fields` is offered too, being the only way to ask for all of them at once.

        A selection of individual `cf_<key>` entries goes stale as soon as a custom field is added;
        `custom_fields` does not, and it is what a document export spells the nested dict with. Offered at
        the root only -- through a relation the same name would be a lookup returning raw JSON.
        """
        self.create_status_with_custom_fields()
        field, paths = self.picker_paths(Status)
        self.assertIn("custom_fields", paths)
        # The individual fields nest under it, so the two spellings read as the whole and its parts.
        self.assertEqual(field.widget.parent_paths["cf_export_cf_a"], "custom_fields")

        _field, device_paths = self.picker_paths(Device)
        self.assertFalse([path for path in device_paths if path.endswith("__custom_fields")])

    def test_select__form_orders_fields_for_reading(self):
        """What identifies the object leads, then what an import requires, then the rest alphabetically.

        Serializer declaration order is not used: it is rarely arranged with intent. `custom_fields` goes
        last, being whatever this model happens to have been given rather than part of its shape.
        """
        field, paths = self.picker_paths(Status)
        parents = field.widget.parent_paths
        roots = [path for path in paths if parents.get(path) is None]
        self.assertEqual(roots[:3], ["name", "display", "id"])
        self.assertEqual(roots[-1], "custom_fields")

        required = {path for path, label in field.choices if label.endswith(" *")}
        middle = roots[3:-1]
        optional = [path for path in middle if path not in required]
        self.assertEqual(optional, sorted(optional))
        required_positions = [index for index, path in enumerate(middle) if path in required]
        if required_positions and optional:
            self.assertLess(max(required_positions), middle.index(optional[0]))

    @staticmethod
    def checkbox_for(rendered, path):
        """The `<input>` tag the rendered picker has for `path`."""
        match = re.search(rf'<input [^>]*id="id_export_fields_option_{re.escape(path)}"[^>]*>', rendered)
        return match.group(0) if match else None

    def render_picker(self, model, export_fields=""):
        """The picker as the Job's form renders it for `model`, with `export_fields` as the selection."""
        job_form = ExportObjectList.as_form(
            data={"content_type": str(ContentType.objects.get_for_model(model).pk), "export_fields": export_fields}
        )
        return job_form, str(job_form["export_fields"].as_widget())

    @staticmethod
    def bare_option_for(rendered, path):
        """The `<input>` tag of the option submitting `path` itself, such as its "Natural key"."""
        match = re.search(rf'<input [^>]*id="id_export_fields_bare_{re.escape(path)}"[^>]*>', rendered)
        return match.group(0) if match else None

    def test_select__relation_rows_control_what_is_under_them(self):
        """A related object's row controls the rows under it, submits nothing itself, and knows its natural key."""
        _form, rendered = self.render_picker(Device)

        device_type = self.checkbox_for(rendered, "device_type")
        self.assertIn("nb-export-field-parent", device_type)
        self.assertNotIn("name=", device_type)
        self.assertIn(
            'data-nb-natural-key="[&quot;device_type__manufacturer__name&quot;, &quot;device_type__model&quot;]"',
            device_type,
        )
        self.assertIsNone(self.bare_option_for(rendered, "device_type"))

        # A nested related object's row is a control too, with a natural key of its own.
        manufacturer = self.checkbox_for(rendered, "device_type__manufacturer")
        self.assertIn("nb-export-field-parent", manufacturer)
        self.assertIn('data-nb-natural-key="[&quot;device_type__manufacturer__name&quot;]"', manufacturer)
        self.assertIsNone(self.bare_option_for(rendered, "device_type__manufacturer"))

        name = self.checkbox_for(rendered, "name")
        self.assertIn("nb-export-field-leaf", name)
        self.assertIn('name="export_fields"', name)

    def test_select__natural_key_not_offered_as_rows_has_an_option_of_its_own(self):
        """Where the tree does not offer every field of a natural key, a "Natural key" option selects it.

        A Module's natural key is its primary key, `module__pk`, which the tree offers only as `module__id`.
        The option submits the bare relation, which exports the natural key, as its tooltip says.
        """
        _form, rendered = self.render_picker(Interface)
        # Its first click checks the option, there being no part of the natural key offered as a row.
        self.assertIn('data-nb-natural-key="[&quot;module&quot;]"', self.checkbox_for(rendered, "module"))
        natural_key = self.bare_option_for(rendered, "module")
        self.assertIn("nb-export-field-leaf", natural_key)
        self.assertIn('name="export_fields"', natural_key)
        self.assertIn('value="module"', natural_key)
        self.assertIn('data-nb-label="Natural key"', natural_key)
        self.assertRegex(rendered, r'for="id_export_fields_bare_module"[^>]*>Natural key<span class="mdi mdi-key-link ')
        # An HTML tooltip, escaped once more as the attribute's value.
        self.assertIn(
            'data-bs-toggle="tooltip" data-bs-html="true" '
            'title="The fields that identify this object by default:&lt;br&gt;&lt;code&gt;module__pk&lt;/code&gt;"',
            rendered,
        )

    def test_select__natural_key_rows_export_exactly_the_natural_key(self):
        """Whatever rows select a related object's natural key export exactly the columns of that natural key.

        So the first click on a related object exports what its bare path would -- no column fewer,
        and none more, such as an always-empty extra ancestor of a Location.
        """
        for model in (Device, Interface, Rack, RackReservation, IPAddress, Cable, SoftwareImageFile):
            for entry in enumerate_field_paths(get_serializer_for_model(model)):
                if not entry.natural_key:
                    continue
                with self.subTest(model=model._meta.label_lower, path=entry.path):
                    related_model = model
                    for segment in entry.path.split("__"):
                        related_model = related_model._meta.get_field(segment).related_model
                    natural_key = {
                        f"{entry.path}__{lookup}" for lookup in related_model.csv_natural_key_field_lookups()
                    }
                    columns = set()
                    for row in entry.natural_key:
                        if row == entry.path and "__" not in row:
                            # A top-level "Natural key" option, which the serializer exports as the natural key.
                            columns.update(natural_key)
                        else:
                            columns.update(expand_relation_paths(model, [row]))
                    self.assertEqual(columns, natural_key)

    # A Location tree two levels below its roots, whatever the test data holds, so that a Location's natural key
    # (`name`, `parent__name`, `parent__parent__name`) reaches deeper than the tree under any related Location goes.
    @mock.patch.object(type(Location.objects), "max_depth", new_callable=mock.PropertyMock, return_value=2)
    def test_select__nested_natural_key_option_stands_in_for_its_part(self, _max_depth):
        """A nested related object's "Natural key" option makes up its part of the natural key it is under.

        An Interface's `device` is identified partly by its Location, whose key the tree can't reach, so the
        device's natural key is its own fields plus `device__location`'s option (and `device__location__name`).
        A Location's parent can't stand in that way, as its own key goes an ancestor further, so `location` gets
        its own option.
        """
        _form, rendered = self.render_picker(Interface)
        device = self.checkbox_for(rendered, "device")
        self.assertIn("&quot;device__location&quot;", device)
        self.assertIn("&quot;device__location__name&quot;", device)
        self.assertIsNone(self.bare_option_for(rendered, "device"))
        self.assertIn('data-nb-label="Natural key"', self.bare_option_for(rendered, "device__location"))

        _form, rendered = self.render_picker(Device)
        self.assertIn(
            'data-nb-natural-key="[&quot;location&quot;, &quot;location__name&quot;, &quot;location__parent__name&quot;]"',
            self.checkbox_for(rendered, "location"),
        )
        self.assertIn('data-nb-label="Natural key"', self.bare_option_for(rendered, "location"))
        self.assertIn('data-nb-label="Natural key"', self.bare_option_for(rendered, "location__parent"))

    def test_select__relation_without_a_natural_key_of_lookups_is_a_field(self):
        """A top-level relation with no natural-key lookups, such as a `ContentType`, is a plain field."""
        _field, paths = self.picker_paths(ExportTemplate)
        self.assertIn("content_type", paths)
        self.assertFalse([path for path in paths if path.startswith("content_type__")])

    def test_select__rows_are_labeled_for_reading(self):
        """Each row reads as the field's own name, with its path alongside for anyone writing one by hand."""
        self.create_status_with_custom_fields()
        field, _paths = self.picker_paths(Status)
        labels = dict(field.choices)
        self.assertEqual(labels["name"], "Name *")
        self.assertEqual(labels["cf_export_cf_a"], CustomField.objects.get(key="export_cf_a").label)
        _form, rendered = self.render_picker(Device)
        self.assertRegex(rendered, r'for="id_export_fields_option_device_type">Device type \*<span[^>]*>device_type<')
        self.assertRegex(
            rendered,
            r'for="id_export_fields_option_device_type__manufacturer">Manufacturer'
            r"<span[^>]*>device_type__manufacturer<",
        )

    def test_select__selection_naming_a_relation_shows_as_its_natural_key(self):
        """A selection naming a top-level related object shows as its natural key: the rows, or else the option.

        The REST API, a scheduled Job, or a "match the list view" may name one; it is passed on as given.
        """
        job_form, rendered = self.render_picker(Device, export_fields="name,device_type")
        self.assertIn(" checked", self.checkbox_for(rendered, "name"))
        self.assertIn(" checked", self.checkbox_for(rendered, "device_type__manufacturer__name"))
        self.assertIn(" checked", self.checkbox_for(rendered, "device_type__model"))
        self.assertNotIn(" checked", self.checkbox_for(rendered, "device_type__u_height"))
        self.assertTrue(job_form.is_valid(), job_form.errors)
        self.assertEqual(job_form.cleaned_data["export_fields"], "name,device_type")

        _form, rendered = self.render_picker(Interface, export_fields="name,module")
        self.assertIn(" checked", self.bare_option_for(rendered, "module"))

    def test_select__selection_naming_a_nested_relation_shows_as_what_it_exports(self):
        """A selection naming a nested related object shows as its natural key's rows, and is passed on as given."""
        job_form, rendered = self.render_picker(Device, export_fields="name,device_type__manufacturer")
        self.assertIn(" checked", self.checkbox_for(rendered, "device_type__manufacturer__name"))
        self.assertTrue(job_form.is_valid(), job_form.errors)
        self.assertEqual(job_form.cleaned_data["export_fields"], "name,device_type__manufacturer")

    def test_select__selection_naming_a_relation_without_a_natural_key_shows_as_its_id(self):
        """A selection naming a nested related object with no natural key shows as that object's `id`, checked.

        A Relationship's `source_type` is a ContentType, which has no natural-key lookups, so naming it exports its
        primary key -- just as its `id` row does. Shown as nothing, it would be dropped on resubmission.
        """
        job_form, rendered = self.render_picker(RelationshipAssociation, export_fields="relationship__source_type")
        self.assertIn(" checked", self.checkbox_for(rendered, "relationship__source_type__id"))
        self.assertIsNone(self.bare_option_for(rendered, "relationship__source_type"))
        self.assertTrue(job_form.is_valid(), job_form.errors)
        self.assertEqual(job_form.cleaned_data["export_fields"], "relationship__source_type")

    def test_select__rows_start_collapsed_even_holding_a_selection(self):
        """Every row starts collapsed, a count saying what it holds, so a broad selection does not bury the tree."""
        _form, rendered = self.render_picker(Device, export_fields="name,device_type,location,status")
        self.assertNotRegex(rendered, r'<ul class="nb-export-nested(?![^"]*\bd-none\b)[^"]*"')
        self.assertNotIn('aria-expanded="true"', rendered)
        self.assertIn("nb-export-field-count", rendered)

    def test_select__summary_says_what_the_export_will_contain(self):
        """Above the tree, the picker says what an empty selection exports, or how much is selected.

        The field's help text, which would repeat it below, is dropped; the variable's description is kept.
        """
        job_form, rendered = self.render_picker(Device)
        self.assertRegex(rendered, r'<div class="nb-export-fields-summary-default"[^>]*>\s*<strong>No fields selected')
        self.assertIn("each field of the device itself", " ".join(rendered.split()))  # as a browser collapses it
        # Hidden by visibility, not display, so that it still holds the summary at its height.
        self.assertIn('class="nb-export-fields-summary-selected invisible"', rendered)
        self.assertIn('aria-live="polite">No fields selected</span>', rendered)
        self.assertEqual(job_form.fields["export_fields"].help_text, "")
        self.assertIn("default columns", ExportObjectList.export_fields.field_attrs["help_text"])

        _form, rendered = self.render_picker(Device, export_fields="name,status__name")
        self.assertIn('class="nb-export-fields-summary-default invisible"', rendered)
        self.assertIn('<span class="nb-export-fields-summary-count">2</span>', rendered)
        self.assertIn('aria-live="polite">2 selected</span>', rendered)
        self.assertIn("Export Templates and devicetype-library YAML exports ignore the selection", rendered)

    def test_select__custom_fields_has_an_option_for_every_custom_field(self):
        """`custom_fields` has an "All custom fields" option, asking for every one, those added later included."""
        self.create_status_with_custom_fields()
        job_form, rendered = self.render_picker(Status, export_fields="name,custom_fields")
        custom_fields = self.checkbox_for(rendered, "custom_fields")
        self.assertIn("nb-export-field-parent", custom_fields)
        self.assertNotIn("name=", custom_fields)
        all_custom_fields = self.bare_option_for(rendered, "custom_fields")
        self.assertIn('data-nb-label="All custom fields"', all_custom_fields)
        self.assertRegex(rendered, r'for="id_export_fields_bare_custom_fields"[^>]*>All custom fields<span class="font')
        self.assertIn('value="custom_fields"', all_custom_fields)
        self.assertIn(" checked", all_custom_fields)
        self.assertNotIn(" checked", self.checkbox_for(rendered, "cf_export_cf_a"))
        self.assertTrue(job_form.is_valid(), job_form.errors)
        self.assertEqual(job_form.cleaned_data["export_fields"], "name,custom_fields")

    def test_select__only_the_object_s_own_fields_are_marked_required(self):
        """The `*` marker is about creating a record, which is only ever the object the export is of.

        An import resolves a related object from what the file names of it and fails if there is no such
        object; it never creates one. So `manufacturer__name` being required of a *Manufacturer* says
        nothing about a file of Device Types, and marking it would tell the reader otherwise.
        """
        field, _paths = self.picker_paths(DeviceType)
        marked = {path for path, label in field.choices if label.endswith(" *")}
        self.assertIn("manufacturer", marked)  # the Device Type's own field, which a row must carry
        self.assertIn("model", marked)
        self.assertFalse({path for path in marked if "__" in path}, "no nested field should be marked")
        self.assertIn("manufacturer__name", [path for path, _label in field.choices])  # offered, just unmarked

    def test_select__form_accepts_a_comma_separated_selection(self):
        """A selection spelled the export's own way is read as the fields it names, and leads the rows.

        Everything but a browser sends it as one comma-separated string -- the list view's modal through
        `hx-vals`, a URL query through `normalize_querydict()`, the REST API and the management command
        directly -- and it arrives as a single-element list holding the whole string. Left unsplit it
        matched no field at all: the picker grew a row named after the entire selection, and checked none.
        """
        content_type = ContentType.objects.get_for_model(Status)
        form = ExportObjectList.as_form(data={"content_type": str(content_type.pk), "export_fields": "color,name"})
        field = form.fields["export_fields"]
        paths = [choice[0] for choice in field.choices]
        self.assertFalse([path for path in paths if "," in path])
        self.assertEqual(paths[:2], ["color", "name"])
        self.assertEqual(form["export_fields"].value(), ["color", "name"])
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["export_fields"], "color,name")

    def test_select__form_keeps_the_order_a_browser_posts(self):
        """When a posted form is re-rendered (after an error, say), every checked box keeps its dragged order."""
        data = QueryDict(mutable=True)
        data["content_type"] = str(ContentType.objects.get_for_model(Status).pk)
        data.setlist("export_fields", ["color", "name"])
        field = ExportObjectList.as_form(data=data).fields["export_fields"]
        self.assertEqual([choice[0] for choice in field.choices][:2], ["color", "name"])

    def test_select__form_keeps_a_path_deeper_than_the_picker_offers(self):
        """A hand-written path the enumeration never reaches survives the form, to be judged by the Job.

        The picker stops one relation shallower than a path may legally traverse, so a `MultipleChoiceField`
        left to itself would reject `rack__location__parent__name` as "not a valid choice" -- refusing a
        selection the export accepts. It is offered as a row of its own too, so it can be seen and undone.
        """
        deep_path = "rack__location__parent__name"
        form = ExportObjectList.as_form(
            data={
                "content_type": str(ContentType.objects.get_for_model(Device).pk),
                "export_fields": f"name,{deep_path}",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["export_fields"], f"name,{deep_path}")
        self.assertIn(deep_path, [choice[0] for choice in form.fields["export_fields"].choices])

    def test_select__picker_says_why_it_is_empty(self):
        """With nothing to choose from, the picker says which of the two reasons it is."""
        no_type = str(ExportObjectList.as_form(data={"content_type": ""})["export_fields"].as_widget())
        self.assertIn("Choose a content type", no_type)

        # `admin.logentry` is exportable only through an Export Template, having no serializer of its own.
        logentry = ContentType.objects.get(app_label="admin", model="logentry")
        unserializable = str(
            ExportObjectList.as_form(data={"content_type": str(logentry.pk)})["export_fields"].as_widget()
        )
        self.assertIn("no fields an export can select", unserializable)
        self.assertNotIn("Choose a content type", unserializable)

    def test_select__form_offers_only_valid_paths(self):
        """Every path the picker offers passes validation, so it can never propose an unexportable column.

        The invariant that makes the picker trustworthy: what `enumerate_field_paths()` offers is a subset
        of the path shapes `validate_field_paths()` accepts, asserted over a wide model rather than by
        inspection. Validated as a superuser, permissions being the one thing the enumeration leaves to
        validation rather than mirroring.
        """
        user = User.objects.create(username="export-picker-invariant-user", is_superuser=True)
        _field, paths = self.picker_paths(Device)
        validate_field_paths(DeviceSerializer, paths, user=user)  # raises ValueError if any path is invalid

    def test_select__form_enumeration_is_permission_blind(self):
        """The picker offers the whole field graph; a user's permissions are the run's business, not its.

        Gating here would make the picker render differently per user, and put the permission rule in a
        second place -- while `validate_field_paths()` refuses the same path at run time with a message
        naming the permission (`test_perm__selection_cannot_name_fields_of_an_unviewable_relation`).
        """
        limited_user = self.create_rack_reservation_and_limited_user()
        self.assertFalse(limited_user.has_perm("users.view_user"))
        _field, paths = self.picker_paths(RackReservation)
        self.assertIn("user", paths)
        self.assertIn("user__username", paths)

    def picker_view_response(self, model, **params):
        """GET the picker endpoint for a model, as the logged-in test user."""
        response = self.client.get(
            reverse("export_fields_picker"),
            data={"content_type": ContentType.objects.get_for_model(model).pk, **params},
        )
        self.assertHttpStatus(response, 200)
        return response.content.decode(response.charset)

    def test_select__picker_view_rebuilds_the_tree_for_a_content_type(self):
        """The picker endpoint re-renders the field for a content type, which is how changing type works.

        The tree is enumerated server-side from the serializer, so choosing a different content type in
        the form cannot be handled in the browser: the field is rendered again and swapped in. What comes
        back is the *contents* of the persistent wrapper `htmx_attrs` puts around the field -- the
        wrapper itself stays put, so a rebuild must not bring another one with it.
        """
        content = self.picker_view_response(Status)
        self.assertIn('id="id_export_fields-container"', content)
        self.assertNotIn(f'id="{ExportFieldSelect.WRAPPER_ID}"', content)
        self.assertIn('name="export_fields" type="checkbox" value="name"', content)
        self.assertNotRegex(content, r"<input [^>]* checked")  # nothing selected for a type just chosen

    # What "match the list view" resolves, and the order it comes back in, is `ExportViewColumnsTests`.

    def test_select__picker_view_requires_login(self):
        """It enumerates a model's fields, so it is for logged-in users only."""
        self.client.logout()
        response = self.client.get(
            reverse("export_fields_picker"),
            data={"content_type": ContentType.objects.get_for_model(Status).pk},
        )
        self.assertHttpStatus(response, 302)

    def test_select__modal_renders_selector(self):
        """The Job's own form renders the picker in the HTMX modal, no template of its own involved.

        The picker is the `export_fields` variable's form field, so it comes with the Job form wherever
        that is rendered; the checkboxes carry the variable's own name, and a browser submits them in
        document order, which is how a dragged order reaches the export.
        """
        get_job_class_and_model("nautobot.core.jobs", "ExportObjectList")  # ensure the job model is enabled
        self.add_permissions("extras.run_job")
        response = self.client.post(
            reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ExportObjectList"}),
            data={
                "render_job_form": True,
                "job_modal_button": "core.export_object_list",
                "content_type": ContentType.objects.get_for_model(Status).pk,
                "export_fields": "name,color",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn("nb-select-multiple-orderable-list", content)
        self.assertInHTML(
            '<input class="form-check-input my-6 nb-export-field-leaf" id="id_export_fields_option_name" '
            'name="export_fields" type="checkbox" value="name" checked>',
            content,
        )

    def test_select__full_page_job_form_renders_selector(self):
        """And in the full-page Job view, which is the same form rendered by a different view."""
        job_model = get_job_class_and_model("nautobot.core.jobs", "ExportObjectList")[1]
        self.add_permissions("extras.run_job", "extras.view_job")
        response = self.client.get(
            reverse("extras:job_run", kwargs={"pk": job_model.pk}),
            data={"content_type": ContentType.objects.get_for_model(Status).pk},
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn("nb-select-multiple-orderable-list", content)
        self.assertIn('name="export_fields" type="checkbox" value="name"', content)

    def content_type_select(self, content):
        """The rendered `content_type` field's opening tag."""
        match = re.search(r'<select[^>]*id="id_content_type"[^>]*>', content)
        self.assertIsNotNone(match, "content_type field not rendered")
        return match.group(0)

    def test_select__modal_fixes_the_content_type(self):
        """Which objects are exported is what the launching list view was showing, so the modal fixes it.

        Disabled rather than hidden, so it still says what is being exported. A disabled input submits
        nothing, so the value rides in the form's `hx-vals` -- as `_schedule_type` does when scheduling
        is off -- and the export still knows its content type when the form is submitted.
        """
        get_job_class_and_model("nautobot.core.jobs", "ExportObjectList")  # ensure the job model is enabled
        self.add_permissions("extras.run_job")
        content_type = ContentType.objects.get_for_model(Status)
        response = self.client.post(
            reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ExportObjectList"}),
            data={
                "render_job_form": True,
                "job_modal_button": "core.export_object_list",
                "content_type": content_type.pk,
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn("disabled", self.content_type_select(content))
        form_hx_vals = re.search(r"hx-vals='([^']*)'", content).group(1)
        self.assertIn("content_type", form_hx_vals)
        self.assertIn(str(content_type.pk), form_hx_vals)

    def test_select__full_page_job_form_leaves_the_content_type_editable(self):
        """The Job's own form has no launching context behind it, so the choice is the user's to make."""
        job_model = get_job_class_and_model("nautobot.core.jobs", "ExportObjectList")[1]
        self.add_permissions("extras.run_job", "extras.view_job")
        response = self.client.get(
            reverse("extras:job_run", kwargs={"pk": job_model.pk}),
            data={"content_type": ContentType.objects.get_for_model(Status).pk},
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertNotIn("disabled", self.content_type_select(content))


# ===========================================================================
# Export scope — the filters and sort order the query string describes
# ===========================================================================
class ExportScopeTests(ImportExportJobTestCase):
    """`query_string` is how the launching list view says what it is showing, and always applies.

    It carries the view's own filters, a reference to the Saved View in use (whose stored filters and
    sort order are part of the view just as much), and the column the user sorted by. None of that is
    conditional on any other input: an export of a view covers what that view covers.
    """

    def test_scope__no_query_string_exports_every_object(self):
        """With nothing to narrow it, an export is of the whole model in its own default order."""
        Status.objects.create(name="zzz_full_export", color="111111")
        rows = self.export_rows(self.run_export())
        self.assertEqual([row["name"] for row in rows], [status.name for status in Status.objects.all()])

    def test_scope__applies_filters(self):
        """A filter in the query string narrows the export to the matching records."""
        Status.objects.create(name="zzz_only_me", color="111111")
        rows = self.export_rows(self.run_export(query_string="name=zzz_only_me"))
        self.assertEqual([row["name"] for row in rows], ["zzz_only_me"])

    def test_scope__invalid_filter_fails_the_job(self):
        """A filter the filterset rejects fails the export rather than silently exporting everything."""
        job_result = self.run_export(
            query_string="created=not-a-date", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(job_result, "Invalid filters were specified", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    def test_scope__applies_sort(self):
        """A `sort` parameter orders the exported rows the way the view orders its own."""
        Status.objects.create(name="zzz_sort_a", color="111111")
        Status.objects.create(name="zzz_sort_b", color="222222")
        rows = self.export_rows(self.run_export(query_string="name=zzz_sort_a&name=zzz_sort_b&sort=-name"))
        self.assertEqual([row["name"] for row in rows], ["zzz_sort_b", "zzz_sort_a"])

    def test_scope__applies_sort_in_every_format(self):
        """The records come out in the view's order whichever file format is asked for.

        They are serialized once and handed to whichever renderer, so the order is the queryset's in
        both -- but only CSV was ever asserted, and CSV is the one format whose renderer reorders
        anything (`get_headers`), so the formats that do not were the ones worth pinning.
        """
        for name in ("zzz_fmt_1", "zzz_fmt_2", "zzz_fmt_3"):
            Status.objects.create(name=name, color="111111")
        query_string = "name=zzz_fmt_1&name=zzz_fmt_2&name=zzz_fmt_3&sort=-name"
        expected = ["zzz_fmt_3", "zzz_fmt_2", "zzz_fmt_1"]

        rows = self.export_rows(self.run_export(query_string=query_string))
        self.assertEqual([row["name"] for row in rows], expected)
        for export_format in ("json", "yaml"):
            with self.subTest(export_format=export_format):
                document = self.export_document(self.run_export(query_string=query_string, export_format=export_format))
                self.assertEqual([record["name"] for record in document["records"]], expected)

    def test_scope__applies_sort_to_devicetype_library_yaml(self):
        """Including the one format that renders its own output rather than the shared record set."""
        manufacturer = Manufacturer.objects.create(name="Fmt Order Mfr")
        for model in ("zzz_fmt_dt_1", "zzz_fmt_dt_2"):
            DeviceType.objects.create(manufacturer=manufacturer, model=model, u_height=1)
        text = self.export_text(
            self.run_export(
                model=DeviceType,
                query_string="manufacturer=Fmt+Order+Mfr&sort=-model",
                export_format="devicetype_library",
            )
        )
        documents = [yaml.safe_load(chunk) for chunk in text.split("---\n") if chunk.strip()]
        self.assertEqual([document["model"] for document in documents], ["zzz_fmt_dt_2", "zzz_fmt_dt_1"])

    def test_scope__applies_related_field_sort(self):
        """A sort that traverses a relation is passed through, being something `order_by` supports."""
        manufacturer = Manufacturer.objects.create(name="Sort Mfr")
        for model in ("zzz_sort_dt_a", "zzz_sort_dt_b"):
            DeviceType.objects.create(manufacturer=manufacturer, model=model, u_height=1)
        rows = self.export_rows(
            self.run_export(model=DeviceType, query_string="manufacturer=Sort+Mfr&sort=-manufacturer__name&sort=-model")
        )
        self.assertEqual([row["model"] for row in rows], ["zzz_sort_dt_b", "zzz_sort_dt_a"])

    def test_scope__bad_sort_key(self):
        """A sort on a non-sortable key is ignored with a warning; the export still succeeds."""
        job_result = self.run_export(query_string="sort=not_a_real_field", allow_issues=True)
        self.assertTrue(job_result.files.exists())
        self.assertJobLogEntry(job_result, "Ignoring sort", level=LogLevelChoices.LOG_WARNING)

    def test_scope__bad_sort_key_beyond_the_first_segment(self):
        """Every segment of a sort key is checked, `order_by()` validating only at query evaluation.

        Were only the head checked, this would raise `FieldError` from inside serialization, long after
        the sort was accepted, and fail the export.
        """
        job_result = self.run_export(model=DeviceType, query_string="sort=manufacturer__nope", allow_issues=True)
        self.assertTrue(job_result.files.exists())
        self.assertJobLogEntry(job_result, "Ignoring sort", level=LogLevelChoices.LOG_WARNING)

    def test_scope__model_that_is_not_an_ordinary_nautobot_model(self):
        """`auth.Group` and `contenttypes.ContentType` are exportable despite being plain Django models.

        Each is missing two things an export would otherwise take for granted, and needs both handled:
        a `FilterSet` (a query string always reaches one now, so its absence cannot raise) and a
        manager with `restrict()` (supplied by wrapping the model in a `RestrictedQuerySet`, so that
        object permissions still apply -- as `users.api.views.GroupViewSet` does for the same reason).
        """
        for model in (Group, ContentType):
            with self.subTest(model=model._meta.label_lower):
                self.assertIsNone(get_filterset_for_model(model))
                self.assertFalse(hasattr(model.objects.all(), "restrict"))
                rows = self.export_rows(self.run_export(model=model))
                self.assertEqual(len(rows), model.objects.count())

    def test_scope__filters_on_a_model_without_a_filterset_fail(self):
        """Filters that cannot possibly be applied fail the export rather than being ignored.

        Exporting everything instead would hand back records the user did not ask for.
        """
        job_result = self.run_export(
            model=Group,
            query_string="name=whatever",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "has no filterset to apply them", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(job_result.files.exists())

    def test_scope__is_sortable(self):
        """Which sort keys `_apply_sort()` will pass to `order_by()`."""
        test_cases = [
            ("model", True),
            ("pk", True),
            ("manufacturer", True),  # ordering by a relation uses the related model's own ordering
            ("manufacturer__name", True),
            ("cf_anything", True),  # custom fields sort via a JSON-field lookup, not a model field
            ("not_a_real_field", False),
            ("manufacturer__nope", False),
            ("model__nope", False),  # `model` is not a relation, so there is nothing to traverse
            ("manufacturer__name,-model", False),  # a comma-joined value is not a single field path
        ]
        for field_path, expected in test_cases:
            with self.subTest(field_path=field_path):
                self.assertEqual(ExportObjectList._is_sortable(DeviceType, field_path), expected)

    def test_scope__saved_view_filters(self):
        """A referenced saved view contributes the filters it has stored."""
        filter_name = Status.objects.first().name
        saved_view = self.create_saved_view(config={"filter_params": {"name": [filter_name]}})
        rows = self.export_rows(self.run_export(query_string=f"saved_view={saved_view.pk}"))
        self.assertEqual([row["name"] for row in rows], [filter_name])

    def test_scope__saved_view_without_filters(self):
        """A saved view that stores no filters narrows nothing."""
        saved_view = self.create_saved_view()
        rows = self.export_rows(self.run_export(query_string=f"saved_view={saved_view.pk}"))
        self.assertEqual(len(rows), Status.objects.count())

    def test_scope__saved_view_filters_survive_non_filter_params(self):
        """Sorting or paging a saved view does not discard the filters that view is showing through.

        These parameters are the view's own bookkeeping rather than filters, so their presence must not
        be read as the user having replaced the saved view's filters with something else.
        """
        filter_name = Status.objects.first().name
        saved_view = self.create_saved_view(config={"filter_params": {"name": [filter_name]}})
        rows = self.export_rows(
            self.run_export(query_string=f"saved_view={saved_view.pk}&sort=-name&page=1&per_page=50")
        )
        self.assertEqual([row["name"] for row in rows], [filter_name])

    def test_scope__query_string_filters_replace_saved_view_filters(self):
        """A filter in the query string means the user changed the view's filters, so it replaces them.

        The list view does not merge the two: whatever filters the request carries are the complete set,
        which is what lets a user narrow *or widen* a saved view. Mirrors
        `ObjectListView.get_filter_params()`.
        """
        manufacturer = Manufacturer.objects.create(name="Test Manufacturer")
        manufacturer2 = Manufacturer.objects.create(name="Test2 Manufacturer", description="test filter")
        saved_view = self.create_saved_view(
            model_class=Manufacturer, config={"filter_params": {"name": [manufacturer.name]}}
        )
        rows = self.export_rows(
            self.run_export(
                model=Manufacturer,
                query_string=f"saved_view={saved_view.pk}&description={manufacturer2.description}",
            )
        )
        self.assertEqual([row["name"] for row in rows], [manufacturer2.name])

    def test_scope__query_string_filters_can_widen_a_saved_view(self):
        """Re-stating a saved view's filter with more values exports all of them, not the intersection."""
        first_name = Status.objects.first().name
        last_name = Status.objects.last().name
        saved_view = self.create_saved_view(config={"filter_params": {"name": [first_name]}})
        rows = self.export_rows(
            self.run_export(query_string=f"saved_view={saved_view.pk}&name={first_name}&name={last_name}")
        )
        self.assertEqual(sorted(row["name"] for row in rows), sorted([first_name, last_name]))

    def test_scope__saved_view_after_removing_all_filters(self):
        """`all_filters_removed` says the user cleared the saved view's filters, so none apply."""
        saved_view = self.create_saved_view(config={"filter_params": {"name": [Status.objects.first().name]}})
        rows = self.export_rows(self.run_export(query_string=f"saved_view={saved_view.pk}&all_filters_removed=true"))
        self.assertEqual(len(rows), Status.objects.count())

    def test_scope__saved_view_sort_order(self):
        """Absent a `sort` parameter, a saved view sorts by the order it has stored."""
        Status.objects.create(name="zzz_sv_sort_a", color="111111")
        Status.objects.create(name="zzz_sv_sort_b", color="222222")
        saved_view = self.create_saved_view(
            config={"filter_params": {"name": ["zzz_sv_sort_a", "zzz_sv_sort_b"]}, "sort_order": ["-name"]}
        )
        rows = self.export_rows(self.run_export(query_string=f"saved_view={saved_view.pk}"))
        self.assertEqual([row["name"] for row in rows], ["zzz_sv_sort_b", "zzz_sv_sort_a"])

    def test_scope__sort_param_overrides_saved_view_sort_order(self):
        """A `sort` parameter is the user having re-sorted the saved view, and wins over its stored order."""
        Status.objects.create(name="zzz_sv_resort_a", color="111111")
        Status.objects.create(name="zzz_sv_resort_b", color="222222")
        saved_view = self.create_saved_view(
            config={"filter_params": {"name": ["zzz_sv_resort_a", "zzz_sv_resort_b"]}, "sort_order": ["-name"]}
        )
        rows = self.export_rows(self.run_export(query_string=f"saved_view={saved_view.pk}&sort=name"))
        self.assertEqual([row["name"] for row in rows], ["zzz_sv_resort_a", "zzz_sv_resort_b"])

    def test_scope__unresolvable_saved_view(self):
        """A saved_view reference that resolves to nothing warns and exports unfiltered, not erroring.

        The reference comes straight from a `?saved_view=` query parameter, so it may name a view that
        has since been deleted, or be malformed outright.
        """
        for saved_view_pk in ("00000000-0000-0000-0000-000000000000", "not-a-uuid"):
            with self.subTest(saved_view=saved_view_pk):
                job_result = self.run_export(query_string=f"saved_view={saved_view_pk}", allow_issues=True)
                self.assertEqual(len(self.export_rows(job_result)), Status.objects.count())
                self.assertJobLogEntry(job_result, "not found", level=LogLevelChoices.LOG_WARNING)

    def test_scope__view_specific_non_filter_params_are_not_filters(self):
        """A parameter the launching view reads for itself is not handed to the filterset as a filter.

        The Prefix list view adds `expanded_subtree` to its `non_filter_params`; a Job cannot see which
        view produced a query string, so it takes that list from the view rather than assuming the
        default. Were it assumed, `expanded_subtree` would count as a filter and would therefore be
        taken as having replaced the saved view's filters.
        """
        namespace, _ = Namespace.objects.get_or_create(name="Non Filter Params Namespace")
        status = Status.objects.get_for_model(Prefix).first()
        Prefix.objects.create(prefix="10.98.0.0/16", namespace=namespace, status=status)
        Prefix.objects.create(prefix="10.97.0.0/16", namespace=namespace, status=status)
        saved_view = self.create_saved_view(model_class=Prefix, config={"filter_params": {"prefix": ["10.98.0.0/16"]}})
        rows = self.export_rows(
            self.run_export(
                model=Prefix,
                query_string=f"saved_view={saved_view.pk}&expanded_subtree=true",
            )
        )
        self.assertEqual([row["prefix"] for row in rows], ["10.98.0.0/16"])

    def test_scope__non_filter_params_union_the_view_and_the_default(self):
        """A view's own list is unioned into the default, so a narrower one cannot admit a filter.

        Replacing the default outright would let a view that omits `saved_view` -- or an App's view that
        simply has not kept up -- hand that parameter to a filterset as though it were a filter.
        """
        job = ExportObjectList()
        self.assertEqual(job._get_non_filter_params(Status), set(NON_FILTER_PARAMS))
        self.assertEqual(job._get_non_filter_params(Prefix), {*NON_FILTER_PARAMS, "expanded_subtree"})
        # A through model is exportable as a content type of its own but has no list view to ask
        self.assertIsNone(get_view_for_model(VRFDeviceAssignment, "List"))
        self.assertEqual(job._get_non_filter_params(VRFDeviceAssignment), set(NON_FILTER_PARAMS))

        class NarrowView:
            non_filter_params = ("page",)

        with mock.patch("nautobot.core.jobs.get_view_for_model", return_value=NarrowView):
            self.assertEqual(job._get_non_filter_params(Status), set(NON_FILTER_PARAMS))


# ===========================================================================
# Export field defaults — "Match the list view"
# ===========================================================================
class ExportViewColumnsTests(ImportExportJobTestCase):
    """The picker's "Match the list view" button fills the selection from the view's displayed columns.

    An export takes an explicit field selection and nothing else, so this resolution happens while the
    picker is on screen rather than when the export runs: the button asks the `export_fields_picker`
    endpoint, which resolves the columns as the requesting user through `get_list_view_export_paths()`.
    What is then exported, and in what order, is the selection's business (`ExportFieldSelectionTests`).
    """

    # The exportable fields of `StatusTable`'s columns, in display order. `pk` and `actions` aren't
    # data, and the `dynamic_group_count` column `BaseTable` injects for a dynamic-group-associable
    # model is a display aggregate, so all three are absent -- see `test_columns__omits_a_count_column`.
    ALL_STATUS_COLUMNS = ["name", "color", "content_types", "description"]

    def matched_columns(self, model=Status, user=None, query_string=""):
        """Press "Match the list view" for a model, returning (selected paths in order, rendered picker).

        Resolved for `user` where one is given, the columns of a view being whatever that user has it
        configured to show.
        """
        if user is not None:
            self.client.force_login(user)
        response = self.client.get(
            reverse("export_fields_picker"),
            data={
                "content_type": ContentType.objects.get_for_model(model).pk,
                "use_current_view": "1",
                "query_string": query_string,
            },
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        return re.findall(r'value="([^"]+)" checked', content), content

    def test_columns__content_type_with_no_list_view_says_so(self):
        """Some content types have no list view at all, so the button has nothing to match.

        Without a word from the picker, pressing it just returns an unchecked list and looks broken.
        """
        selected, content = self.matched_columns(model=Token)
        self.assertEqual(selected, [])
        self.assertIn("This content type has no list view", content)

    def test_columns__content_type_with_a_list_view_says_nothing_of_the_sort(self):
        _selected, content = self.matched_columns()
        self.assertNotIn("This content type has no list view", content)

    def test_columns__from_user_table_config(self):
        """The user's own table configuration for the view supplies the fields, in its column order."""
        user = self.create_user_with_table_config("StatusTable", ["color", "name"])
        selected, _content = self.matched_columns(user=user)
        self.assertEqual(selected, ["color", "name"])

    def test_columns__from_saved_view_table_config(self):
        """A saved view's stored table configuration supplies the fields when that view is in use."""
        saved_view = self.create_saved_view(
            config={"table_config": {"StatusTable": {"columns": ["description", "name"]}}}
        )
        selected, _content = self.matched_columns(query_string=f"saved_view={saved_view.pk}")
        self.assertEqual(selected, ["description", "name"])

    def test_columns__saved_view_takes_precedence_over_user_config(self):
        """While a saved view is in use, it is what the view displays -- not the user's own configuration."""
        user = self.create_user_with_table_config("StatusTable", ["color"])
        saved_view = self.create_saved_view(config={"table_config": {"StatusTable": {"columns": ["description"]}}})
        selected, _content = self.matched_columns(user=user, query_string=f"saved_view={saved_view.pk}")
        self.assertEqual(selected, ["description"])

    def test_columns__user_config_wins_when_table_changes_pending(self):
        """Unsaved column changes are what the user is looking at, so they win over the saved view's."""
        user = self.create_user_with_table_config("StatusTable", ["color"])
        saved_view = self.create_saved_view(config={"table_config": {"StatusTable": {"columns": ["description"]}}})
        selected, _content = self.matched_columns(
            user=user, query_string=f"saved_view={saved_view.pk}&table_changes_pending=true"
        )
        self.assertEqual(selected, ["color"])

    def test_columns__default_columns_when_nothing_is_configured(self):
        """With neither a saved view nor a stored configuration, the view shows the table's defaults."""
        selected, _content = self.matched_columns()
        self.assertEqual(selected, self.ALL_STATUS_COLUMNS)

    def test_columns__omits_a_count_column(self):
        """A related-object count is an aggregate the table annotates for display, not a field.

        The serializer does declare `dynamic_group_count`, but it reads that annotation -- which an
        export does not add -- so selecting it would put a column in the file with nothing in it. Named
        in the picker rather than dropped in silence, since it is a column the view is showing.
        """
        selected, content = self.matched_columns()
        self.assertNotIn("dynamic_group_count", selected)
        self.assertIn("dynamic_group_count", content)
        self.assertIn("no direct equivalent", content)

    def test_columns__non_exportable_columns_are_omitted(self):
        """Displayed columns with no exportable equivalent are reported and left out of the selection.

        `ManufacturerTable` shows four related-object counts on top of the injected fifth; what remains
        is the data. Losing one of those is reported, not fatal -- unlike naming it explicitly, which
        fails (`test_select__related_object_count_fails_rather_than_exporting_nothing`).
        """
        Manufacturer.objects.create(name="Counted Mfr", description="has counts")
        selected, content = self.matched_columns(model=Manufacturer)
        self.assertEqual(selected, ["name", "description"])
        self.assertIn("device_type_count", content)
        self.assertIn("no direct equivalent", content)

    def test_columns__count_column_carries_the_relation_it_counts(self):
        """A count column is carried across as the relation it counts, where an export can emit it.

        A count is an aggregate no export can carry, but `PrefixTable.vrf_count` is *about* `Prefix.vrfs`,
        so the selection carries the VRFs themselves under that name instead of dropping the column.
        """
        namespace, _ = Namespace.objects.get_or_create(name="Counted Relation Namespace")
        vrf = VRF.objects.create(name="Counted VRF", rd="65000:99", namespace=namespace)
        prefix = Prefix.objects.create(
            prefix="10.99.0.0/16", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        prefix.vrfs.add(vrf)
        user = self.create_user_with_table_config("PrefixTable", ["prefix", "vrf_count"])
        selected, _content = self.matched_columns(model=Prefix, user=user)
        self.assertEqual(selected, ["prefix", "vrfs"])

    def test_columns__custom_field_column(self):
        """A custom-field column is exportable, and is carried across as its `cf_` reference."""
        self.create_status_with_custom_fields()
        user = self.create_user_with_table_config("StatusTable", ["name", "cf_export_cf_a"])
        selected, _content = self.matched_columns(user=user)
        self.assertEqual(selected, ["name", "cf_export_cf_a"])

    def test_columns__nothing_exportable_selects_nothing(self):
        """A view showing only non-exportable columns fills nothing in, which exports the default columns.

        An empty selection is what "export everything" means, so there is nothing further to say: the
        picker simply comes back with its columns named as unexportable and no box checked.
        """
        user = self.create_user_with_table_config("StatusTable", ["dynamic_group_count"])
        selected, content = self.matched_columns(user=user)
        self.assertEqual(selected, [])
        self.assertIn("dynamic_group_count", content)

    def test_columns__ignored_by_an_export_template(self):
        """An Export Template renders its own output, so a field selection is irrelevant to it."""
        export_template = ExportTemplate.objects.create(
            content_type=ContentType.objects.get_for_model(Status),
            name="Status template",
            template_code="{% for status in queryset %}{{ status.name }},{{ status.color }}\n{% endfor %}",
        )
        job_result = self.run_export(export_template=export_template.pk, export_fields="name")
        first_status = Status.objects.first()
        self.assertIn(f"{first_status.name},{first_status.color}", self.export_text(job_result))


# ===========================================================================
# Export result modal & download
# ===========================================================================
class ExportResultModalTests(ImportExportJobTestCase):
    def test_export_modal_button_get_redirect_button(self):
        """The registered export job-modal button offers a file download for a completed export, else nothing."""
        from nautobot.extras.registry import registry

        button = registry["job_modal_buttons"]["core.export_object_list"]
        job_result = self.run_export()
        redirect_button = button.get_redirect_button(job_result, RequestFactory().get("/"))
        self.assertTrue(redirect_button["url"])
        self.assertIn("Download", redirect_button["label"])
        self.assertEqual(redirect_button["color"], "success")
        self.assertEqual(redirect_button["attributes"]["download"], job_result.files.first().name)

        job_result.status = JobResultStatusChoices.STATUS_FAILURE
        job_result.save()
        self.assertEqual(button.get_redirect_button(job_result, RequestFactory().get("/")), {})

    def test_jobresult_modal_offers_export_download(self):
        """The job-result modal renders a Download button for the file a completed export produced."""
        job_result = self.run_export()
        self.add_permissions("extras.view_jobresult")
        response = self.client.post(
            reverse("extras:jobresult_modal", kwargs={"pk": job_result.pk}),
            data={"job_modal_button": "core.export_object_list"},
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn(f'download="{job_result.files.first().name}"', content)
        self.assertIn("Download", content)


# ===========================================================================
# Import job modal
# ===========================================================================
class ImportModalTests(ImportExportJobTestCase):
    def test_import__modal_links_to_full_form(self):
        """The ImportObjects job modal links to the full-page form for the selected content type."""
        get_job_class_and_model("nautobot.core.jobs", "ImportObjects")  # ensure the job model is enabled
        self.add_permissions("extras.run_job")
        url = reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ImportObjects"})
        content_type_pk = ContentType.objects.get_for_model(Status).pk
        response = self.client.post(
            url,
            data={
                "render_job_form": True,
                "job_modal_button": "core.import_objects",
                "content_type": content_type_pk,
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        # An unloadable htmx_template_name silently falls back to the generic job modal, so check it explicitly.
        self.assertTemplateUsed(response, "system_jobs/import_job_form_modal.html")
        content = response.content.decode(response.charset)
        self.assertIn(f'href="{url}?content_type={content_type_pk}"', content)
        self.assertNotIn('id="csv-fields-table"', content)
        # File and text inputs are alternatives, presented as tabs as on the full-page form.
        self.assertIn('id="csv-file"', content)
        self.assertIn('id="csv-text"', content)

    def test_jobresult_modal_accepts_import_button(self):
        """The job-result modal resolves the import button, offering no file download for a completed import."""
        job_result = self.run_import(STATUS_CSV_DATA)
        self.add_permissions("extras.view_jobresult")
        response = self.client.post(
            reverse("extras:jobresult_modal", kwargs={"pk": job_result.pk}),
            data={"job_modal_button": "core.import_objects"},
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        self.assertNotIn("redirect_button", response.context)


# ===========================================================================
# Layer 1b — core import resolution (per field type)
# ===========================================================================
class CoreImportResolveTests(ImportExportJobTestCase):
    def test_core_import__m2m_ct(self):
        """A CSV with a content_types (M2M to ContentType) column creates records with the relations set."""
        job_result = self.run_import(STATUS_CSV_DATA)
        self.assertNoIssues(job_result)
        self.assertEqual(4, Status.objects.filter(name__startswith="test_status").count())

    def test_core_import__cf(self):
        """A custom-field value round-trips: importable as cf_<key> and exportable as a cf_<key> column."""
        cf = CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_TEXT, key="test_ie_cf", label="Test IE CF")
        cf.content_types.set([ContentType.objects.get_for_model(Status)])
        status = self.create_status(name="test_cf_status", color="111111")

        self.run_import("name,cf_test_ie_cf\ntest_cf_status,hello-cf", match_fields="name")
        status.refresh_from_db()
        self.assertEqual(status.cf["test_ie_cf"], "hello-cf")

        text = self.export_text(self.run_export(query_string="name=test_cf_status", export_fields="name,cf_test_ie_cf"))
        self.assertIn("cf_test_ie_cf", text)
        self.assertIn("hello-cf", text)


# ===========================================================================
# Import — document wire format & format detection (pure)
# ===========================================================================
class ImportDocumentTests(SimpleTestCase):
    """`build_import_document` (writer) and `unwrap_document` (reader) share one wire format."""

    def test_core_document__build(self):
        doc = build_import_document("dcim.manufacturer", [{"name": "Cisco"}], match_fields=["name"])
        self.assertEqual(list(doc.keys()), ["nautobot_import_version", "model", "match_fields", "records"])
        self.assertEqual(doc["nautobot_import_version"], IMPORT_DOCUMENT_VERSION)
        self.assertEqual(doc["model"], "dcim.manufacturer")
        self.assertEqual(doc["match_fields"], ["name"])
        self.assertEqual(doc["records"], [{"name": "Cisco"}])

    def test_core_document__build_omits_empty_match_fields(self):
        self.assertNotIn("match_fields", build_import_document("dcim.manufacturer", [{"name": "Cisco"}]))

    def test_core_document__unwrap_envelope(self):
        doc = build_import_document("dcim.manufacturer", [{"name": "Cisco"}], match_fields=["name"])
        metadata, records = ImportDocumentParserMixin.unwrap_document(doc)
        self.assertEqual(metadata["model"], "dcim.manufacturer")
        self.assertEqual(metadata["match_fields"], ["name"])
        self.assertEqual(records, [{"name": "Cisco"}])

    def test_core_document__unwrap_bare_list(self):
        metadata, records = ImportDocumentParserMixin.unwrap_document([{"name": "Cisco"}])
        self.assertEqual(metadata, {})
        self.assertEqual(records, [{"name": "Cisco"}])

    def test_core_document__unwrap_bad_version(self):
        with self.assertRaises(ParseError):
            ImportDocumentParserMixin.unwrap_document({"nautobot_import_version": 999, "records": []})

    def test_core_document__unwrap_mapping_without_records(self):
        with self.assertRaises(ParseError):
            ImportDocumentParserMixin.unwrap_document({"model": "dcim.manufacturer"})

    def test_core_document__unwrap_records_not_a_list(self):
        with self.assertRaises(ParseError):
            ImportDocumentParserMixin.unwrap_document({"records": {"not": "a list"}})

    def test_core_document__syntax_error(self):
        """A document with a syntax error raises a ParseError saying what the error is and where."""
        for parser_class, content, message in (
            (
                NautobotJSONImportParser,
                b'{"records": [{"name": ',
                "Unable to parse the data as JSON: Expecting value at line 1, column 23",
            ),
            (
                NautobotYAMLImportParser,
                b"records: [{name: x\n",
                "Unable to parse the data as YAML: expected ',' or '}', but got '<stream end>' at line 2, column 1",
            ),
        ):
            with self.subTest(parser=parser_class.__name__):
                with self.assertRaises(ParseError) as cm:
                    parser_class().parse(BytesIO(content), parser_context={"serializer_class": StatusSerializer})
                self.assertEqual(str(cm.exception), message)
                self.assertIsNotNone(cm.exception.__cause__)

    def test_core_document__malformed_data(self):
        """A document that fails to load for a reason other than a syntax error raises a generic ParseError, rather
        than repeating the message of the underlying exception."""
        for parser_class in (NautobotJSONImportParser, NautobotYAMLImportParser):
            with self.subTest(parser=parser_class.__name__):
                with self.assertRaises(ParseError) as cm:
                    parser_class().parse(BytesIO(b"\xff\xfe\n"), parser_context={"serializer_class": StatusSerializer})
                self.assertEqual(str(cm.exception), "Unable to parse the data!")
                self.assertIsInstance(cm.exception.__cause__, UnicodeDecodeError)


class DetectImportFormatTests(SimpleTestCase):
    """`detect_import_format` sniffs by filename first, then content, else CSV."""

    def test_core_detect__by_extension(self):
        self.assertEqual(detect_import_format(filename="x.json"), "json")
        self.assertEqual(detect_import_format(filename="x.yaml"), "yaml")
        self.assertEqual(detect_import_format(filename="x.yml"), "yaml")
        self.assertEqual(detect_import_format(filename="x.csv"), "csv")

    def test_core_detect__by_content_json(self):
        self.assertEqual(detect_import_format(text='{"records": []}'), "json")
        self.assertEqual(detect_import_format(text="[{}]"), "json")

    def test_core_detect__by_content_yaml(self):
        self.assertEqual(detect_import_format(text="---\nname: x"), "yaml")
        self.assertEqual(detect_import_format(text="nautobot_import_version: 3\nrecords: []"), "yaml")

    def test_core_detect__bare_yaml_list(self):
        """A bare YAML sequence of records carries none of the document markers."""
        self.assertEqual(detect_import_format(text="- name: x\n  color: '111111'"), "yaml")

    def test_core_detect__yaml_mapping_without_a_version_key(self):
        self.assertEqual(detect_import_format(text="model: extras.status\nrecords:\n  - name: x"), "yaml")

    def test_core_detect__leading_comments_are_skipped(self):
        """A YAML comment doesn't hide the content behind it; a CSV directive row doesn't look like one."""
        self.assertEqual(detect_import_format(text="# a comment\n\n- name: x"), "yaml")
        self.assertEqual(
            detect_import_format(
                text=f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=extras.status\nname,color\nx,111111"
            ),
            "csv",
        )

    def test_core_detect__default_csv(self):
        self.assertEqual(detect_import_format(text="name,color\nx,111111"), "csv")
        self.assertEqual(detect_import_format(), "csv")


class ImportVersionTests(SimpleTestCase):
    """`validate_import_version` is the one place a declared version is coerced and checked."""

    def test_core_version__absent_is_accepted(self):
        """Files written before the version key existed declare none, and are read on faith."""
        self.assertIsNone(validate_import_version(None))

    def test_core_version__coerces_a_string(self):
        """YAML and JSON may quote the version; CSV always yields a string. All mean the same int."""
        self.assertEqual(validate_import_version(str(IMPORT_DOCUMENT_VERSION)), IMPORT_DOCUMENT_VERSION)
        self.assertEqual(validate_import_version(IMPORT_DOCUMENT_VERSION), IMPORT_DOCUMENT_VERSION)

    def test_core_version__rejects_unsupported(self):
        with self.assertRaisesRegex(ParseError, "Unsupported"):
            validate_import_version(999)

    def test_core_version__rejects_non_integer(self):
        with self.assertRaisesRegex(ParseError, "expected an integer"):
            validate_import_version("three")


class RecordToDataTests(TestCase):
    """`ImportDocumentParserMixin.record_to_data` normalizes one JSON/YAML record for the serializer."""

    def setUp(self):
        self.parser = NautobotJSONImportParser()
        # `my__key` is the point of one test below: a custom field's key may contain `__`, which the
        # auto-slugified default never produces but an explicitly-set key may.
        for key in ("my__key", "a", "b"):
            custom_field = CustomField.objects.create(
                type=CustomFieldTypeChoices.TYPE_TEXT, label=f"Record CF {key}", key=key
            )
            custom_field.content_types.set([ContentType.objects.get_for_model(Status)])
        self.serializer = StatusSerializer(context={"request": None, "depth": 0})

    def to_data(self, record, **kwargs):
        return self.parser.record_to_data(1, record, self.serializer, **kwargs)

    def test_record__flat_lookups_are_nested(self):
        data = self.to_data({"name": "x", "color": "111111"})
        self.assertEqual(data, {"name": "x", "color": "111111"})

    def test_record__csv_null_sentinels_are_left_alone(self):
        """JSON/YAML express null natively, so these are ordinary strings and must survive intact."""
        data = self.to_data({"name": CSV_NULL_TYPE, "color": CSV_NO_OBJECT})
        self.assertEqual(data["name"], CSV_NULL_TYPE)
        self.assertEqual(data["color"], CSV_NO_OBJECT)

    def test_record__explicit_null_is_preserved(self):
        self.assertIsNone(self.to_data({"name": None})["name"])

    def test_record__custom_field_key_containing_a_double_underscore(self):
        """A `cf_` key is lifted out before nesting, so a custom field whose key contains `__` survives."""
        data = self.to_data({"name": "x", "cf_my__key": "value"})
        self.assertEqual(data["custom_fields"], {"my__key": "value"})

    def test_record__cf_entries_apply_over_a_whole_custom_fields_dict(self):
        data = self.to_data({"name": "x", "custom_fields": {"a": 1, "b": 2}, "cf_b": 99})
        self.assertEqual(data["custom_fields"], {"a": 1, "b": 99})

    def test_record__unknown_field_is_rejected_when_strict(self):
        with self.assertRaisesRegex(ParseError, "no_such_field"):
            self.to_data({"name": "x", "no_such_field": 1})

    def test_record__unknown_field_is_logged_when_lenient(self):
        """Dropped silently would defeat the point; CSV logs an unrecognized column for the same reason."""
        with self.assertLogs("nautobot.core.api.parsers", level="DEBUG") as logs:
            data = self.to_data({"name": "x", "no_such_field": 1}, strict=False)
        self.assertNotIn("no_such_field", data)
        self.assertIn("no_such_field", "\n".join(logs.output))

    def test_record__unknown_custom_field_is_rejected_when_strict(self):
        """`CustomFieldsDataField` discards an undefined key silently, so strict mode has to catch it."""
        with self.assertRaisesRegex(ParseError, "cf_no_such_custom_field"):
            self.to_data({"name": "x", "cf_no_such_custom_field": 1})
        self.assertEqual(
            self.to_data({"name": "x", "cf_no_such_custom_field": 1}, strict=False).get("custom_fields", {}), {}
        )

    def test_record__read_only_fields_are_dropped(self):
        """Read-only fields are accepted and ignored, never an error - an export is full of them."""
        self.assertNotIn("display", self.to_data({"name": "x", "display": "ignored"}))


# ===========================================================================
# Layer 1b — core upsert (create / update / unchanged)
# ===========================================================================
class CoreUpsertTests(ImportExportJobTestCase):
    def test_core_upsert__scalar__update(self):
        """An update logs each changed field and its values as Markdown code, `` `field`: `old` → `new` ``."""
        self.create_status(color="111111")
        job_result = self.run_import("name,color\ntest_update_status,222222", match_fields="name")
        self.assertImport(job_result, updated=1)
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`color`: `111111` → `222222`", entry.message)

    def test_core_upsert__scalar__unchanged(self):
        """Re-importing identical data writes nothing: no save, no change-log, reported as unchanged."""
        status = self.create_status(color="111111")
        first = self.run_import("name,color\ntest_update_status,222222", match_fields="name")
        self.assertImport(first, updated=1)
        status.refresh_from_db()
        touched_at = status.last_updated

        second = self.run_import("name,color\ntest_update_status,222222", match_fields="name")
        self.assertImport(second, created=0, updated=0, unchanged=1)
        status.refresh_from_db()
        self.assertEqual(status.last_updated, touched_at)  # no write occurred
        self.assertFalse(
            JobLogEntry.objects.filter(
                job_result=second, message__icontains="No changes", log_level=LogLevelChoices.LOG_INFO
            ).exists()
        )  # not surfaced at info level
        self.assertJobLogEntry(second, "No changes", level=LogLevelChoices.LOG_DEBUG)  # but logged at debug level

    def test_core_upsert__mixed(self):
        """In a single run, matched rows update and unmatched rows create, with distinct counts reported."""
        status = self.create_status()
        csv_data = "\n".join(
            [
                "name,color,content_types",
                "test_update_status,555555,dcim.device",
                "test_upsert_new_status,666666,dcim.device",
            ]
        )
        job_result = self.run_import(csv_data, match_fields="name")
        status.refresh_from_db()
        self.assertEqual(status.color, "555555")
        self.assertTrue(Status.objects.filter(name="test_upsert_new_status", color="666666").exists())
        self.assertImport(job_result, updated=1, created=1)

    def test_core_upsert__relation__update(self):
        """A changed relation is logged by the natural key the file names it with, not by primary key."""
        old_manufacturer = Manufacturer.objects.create(name="Old Log Mfr")
        new_manufacturer = Manufacturer.objects.create(name="New Log Mfr")
        device_type = DeviceType.objects.create(manufacturer=old_manufacturer, model="Log DT", u_height=1)
        job_result = self.run_import(
            "model,manufacturer__name\nLog DT,New Log Mfr", model=DeviceType, match_fields="model"
        )
        self.assertImport(job_result, updated=1)
        device_type.refresh_from_db()
        self.assertEqual(device_type.manufacturer, new_manufacturer)
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`manufacturer__name`: `Old Log Mfr` → `New Log Mfr`", entry.message)
        self.assertNotIn(str(old_manufacturer.pk), entry.message)

    def test_core_upsert__m2m_only__update(self):
        """A row that changes only a many-to-many field is an update, not unchanged."""
        manufacturer = Manufacturer.objects.create(name="Tag Log Mfr")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Tag Log DT", u_height=1)
        new_tag = Tag.objects.create(name="Tag Log Tag")
        new_tag.content_types.add(ContentType.objects.get_for_model(DeviceType))
        job_result = self.run_import(
            "model,manufacturer__name,tags\nTag Log DT,Tag Log Mfr,Tag Log Tag", model=DeviceType, match_fields="model"
        )
        self.assertImport(job_result, updated=1, unchanged=0)
        self.assertQuerySetEqual(device_type.tags.all(), [new_tag])
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn('`tags`: `[]` → `["Tag Log Tag"]`', entry.message)

    def test_core_upsert__non_ascii__update(self):
        """Non-ASCII values are logged as written, in both scalar and list values."""
        manufacturer = Manufacturer.objects.create(name="Unicode Log Mfr")
        DeviceType.objects.create(manufacturer=manufacturer, model="Unicode Log DT", u_height=1)
        zurich = Tag.objects.create(name="Zürich")
        zurich.content_types.add(ContentType.objects.get_for_model(DeviceType))
        job_result = self.run_import(
            "model,manufacturer__name,comments,tags\nUnicode Log DT,Unicode Log Mfr,Café,Zürich",
            model=DeviceType,
            match_fields="model",
        )
        self.assertImport(job_result, updated=1)
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`comments`: ∅ → `Café`", entry.message)
        self.assertIn('`tags`: `[]` → `["Zürich"]`', entry.message)

    def test_core_upsert__sensitive_field__update(self):
        """A changed sensitive field is logged as changed, without either of its values."""
        old_value, new_value = "old sensitive value", "new sensitive value"
        status = self.create_status()
        status.description = old_value
        status.save()
        with temporarily_sensitive_fields(Status, "description"):
            job_result = self.run_import(f"id,description\n{status.pk},{new_value}")
            self.assertImport(job_result, updated=1)
            status.refresh_from_db()
            self.assertEqual(status.description, new_value)
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`description`: (redacted) → (redacted)", entry.message)
        self.assertNotIn(old_value, entry.message)
        self.assertNotIn(new_value, entry.message)

    def test_core_upsert__write_only_field__update(self):
        """A row that sets only a write-only field is an update, not unchanged, as its old value can't be compared."""
        user = User.objects.create(username="write-only-user")
        user.set_password("Old-Passw0rd-For-Import!")
        user.save()
        new_secret = "New-Passw0rd-For-Import!"
        job_result = self.run_import(
            f"username,password\nwrite-only-user,{new_secret}", model=User, match_fields="username"
        )
        self.assertImport(job_result, updated=1, unchanged=0)
        user.refresh_from_db()
        self.assertTrue(user.check_password(new_secret))
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`password`: (redacted) → (redacted)", entry.message)
        self.assertNotIn(new_secret, entry.message)

    def test_core_upsert__m2m_hidden_from_rest_output__unchanged(self):
        """An M2M field hidden from REST responses by default (`VRF.import_targets`) isn't taken for a write-only one.

        The REST serializer marks such a field write-only unless asked for all M2M fields, but the snapshot reads
        it, so an unchanged re-import of an export that includes it is unchanged.
        """
        vrf = VRF.objects.create(
            name="Hidden M2M VRF", rd="65000:9547", namespace=Namespace.objects.create(name="Hidden M2M Namespace")
        )
        vrf.import_targets.add(RouteTarget.objects.create(name="65000:9547"))
        exported = self.export_text(self.run_export(model=VRF, query_string=f"id={vrf.pk}", export_format="json"))
        self.assertIn('"import_targets"', exported)

        job_result = self.run_import(exported, model=VRF)

        self.assertImport(job_result, created=0, updated=0, unchanged=1)

    def test_core_upsert__write_only_field_with_read_only_effect__update(self):
        """A write-only field whose effect is on a read-only field (`Prefix.location` sets `locations`) is an update."""
        location_type = LocationType.objects.create(name="Write Only Location Type")
        location_type.content_types.add(ContentType.objects.get_for_model(Prefix))
        location_status = Status.objects.get_for_model(Location).first()
        old_location = Location.objects.create(
            name="Write Only Old", location_type=location_type, status=location_status
        )
        new_location = Location.objects.create(
            name="Write Only New", location_type=location_type, status=location_status
        )
        namespace = Namespace.objects.create(name="Write Only Namespace")
        prefix = Prefix.objects.create(
            prefix="10.97.0.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        prefix.locations.set([old_location])
        job_result = self.run_import(
            "prefix,namespace__name,location__name\n10.97.0.0/24,Write Only Namespace,Write Only New", model=Prefix
        )
        self.assertImport(job_result, updated=1, unchanged=0, match_fields=["prefix", "namespace"])
        self.assertQuerySetEqual(prefix.locations.all(), [new_location])
        entry = JobLogEntry.objects.get(job_result=job_result, message__icontains="Updated record")
        self.assertIn("`location`: (unknown) → `Write Only New`", entry.message)


# ===========================================================================
# Match key (source, uniqueness, failures)
# ===========================================================================
class ImportRowSaveErrorTests(ImportExportJobTestCase):
    def test_row_rejected_while_saving_is_reported_and_later_rows_still_import(self):
        self.add_permissions("extras.add_savedview", "extras.view_savedview")
        self.add_permissions("extras.change_savedview", constraints={"name__startswith": "Team"})
        csv_data = "\n".join(
            ["name,view,is_global_default", "Mine,dcim:location_list,true", "Team view,dcim:location_list,false"]
        )
        job_result = self.run_import(
            csv_data,
            model=SavedView,
            username=self.user.username,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Row 1: `is_global_default`", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(SavedView.objects.filter(name="Mine").exists())
        self.assertTrue(SavedView.objects.filter(name="Team view").exists())


class MatchKeyTests(ImportExportJobTestCase):
    def test_match__param(self):
        """An explicit match_fields parameter updates matching records in place."""
        status = self.create_status()
        job_result = self.run_import("name,color\ntest_update_status,222222", match_fields="name")
        status.refresh_from_db()
        self.assertEqual(status.color, "222222")
        self.assertEqual(Status.objects.filter(name="test_update_status").count(), 1)
        self.assertImport(job_result, created=0, updated=1, match_fields=["name"], source="run parameter")

    def test_match__directive_csv(self):
        """A `# nautobot_import_version:` directive row resolves the match key with no parameters supplied."""
        status = self.create_status()
        csv_data = "\n".join(
            ["# nautobot_import_version=3; match_fields=name", "name,color", "test_update_status,333333"]
        )
        job_result = self.run_import(csv_data)
        status.refresh_from_db()
        self.assertEqual(status.color, "333333")
        self.assertImport(job_result, updated=1, match_fields=["name"], source="file directive")

    def test_match__precedence_param_over_directive(self):
        """An explicit match_fields parameter takes precedence over the file's directive."""
        status = self.create_status()
        csv_data = "\n".join(
            ["# nautobot_import_version=3; match_fields=color", "name,color", "test_update_status,444444"]
        )
        job_result = self.run_import(csv_data, match_fields="name")
        status.refresh_from_db()
        self.assertEqual(status.color, "444444")
        self.assertImport(job_result, match_fields=["name"], source="run parameter")

    def test_match__default_natural_key(self):
        """With no parameter or directive, records match on the model's natural key by default."""
        status = self.create_status()
        csv_data = "\n".join(
            [
                "name,color,content_types",
                "test_update_status,777777,dcim.device",
                "test_default_new_status,888888,dcim.device",
            ]
        )
        job_result = self.run_import(csv_data)
        status.refresh_from_db()
        self.assertEqual(status.color, "777777")
        self.assertTrue(Status.objects.filter(name="test_default_new_status").exists())
        self.assertImport(job_result, updated=1, created=1, match_fields=["name"], source="default")

    def test_match__default_id(self):
        """With no parameter or directive, an `id` column matches records on primary key."""
        status = self.create_status()
        job_result = self.run_import(f"id,color\n{status.pk},999999")
        status.refresh_from_db()
        self.assertEqual(status.color, "999999")
        self.assertImport(job_result, updated=1, match_fields=["id"], source="default")

    def test_match__default_id_in_a_later_record(self):
        """Records that carry an `id` match on it even when the first doesn't; those without one are created."""
        status = self.create_status(color="111111")
        records = [
            {"name": "test_id_less_status", "color": "222222", "content_types": ["dcim.device"]},
            {"id": str(status.pk), "color": "333333"},
        ]
        job_result = self.run_import(json.dumps(records), import_format="json")
        self.assertImport(job_result, created=1, updated=1, match_fields=["id"], source="default")
        status.refresh_from_db()
        self.assertEqual(status.color, "333333")
        self.assertTrue(Status.objects.filter(name="test_id_less_status").exists())

    def test_match__composite(self):
        """A composite match key (name, color) resolves the record; a non-key field is updated."""
        status = self.create_status(name="test_composite", color="111111")
        job_result = self.run_import(
            "name,color,description\ntest_composite,111111,composite-updated", match_fields="name,color"
        )
        status.refresh_from_db()
        self.assertEqual(status.description, "composite-updated")
        self.assertImport(job_result, updated=1, match_fields=["name", "color"])

    def test_match__user_defined_unique_field(self):
        """Matching on a field with no DB uniqueness constraint (color) works when it is unique in the data."""
        status = self.create_status(name="test_userunique", color="abcabc")
        job_result = self.run_import("name,color\ntest_userunique_renamed,abcabc", match_fields="color")
        status.refresh_from_db()
        self.assertEqual(status.name, "test_userunique_renamed")
        self.assertImport(job_result, updated=1, match_fields=["color"])

    def test_match__nonunique_dupe_in_file(self):
        """A match key that doesn't uniquely identify rows within the file fails with a clear error."""
        self.create_status()
        csv_data = "\n".join(["name,color", "test_update_status,111111", "test_update_status,222222"])
        job_result = self.run_import(
            csv_data, match_fields="name", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(job_result, "do not uniquely identify each row", level=LogLevelChoices.LOG_ERROR)

    def test_match__matches_multiple_existing(self):
        """A row whose match key matches more than one existing record fails with a clear error."""
        self.create_status(name="test_multi_status1", color="555555")
        self.create_status(name="test_multi_status2", color="555555")
        job_result = self.run_import(
            "name,color\ntest_multi_status1,555555",
            match_fields="color",
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Multiple existing records match", level=LogLevelChoices.LOG_ERROR)

    def test_match__unknown_field(self):
        """An unrecognized match field fails with an error identifying the field."""
        self.create_status()
        job_result = self.run_import(
            "name,color\ntest_update_status,222222",
            match_fields="no_such_field",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Invalid match field(s): no_such_field", level=LogLevelChoices.LOG_ERROR)

    def test_match__lookup_into_a_relation(self):
        """A related field is matched as a whole, by the reference the row gives for it, not by a lookup into it."""
        job_result = self.run_import(
            "name,color\ntest_update_status,222222",
            match_fields="name,content_types__model",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, "Invalid match field(s): content_types__model", level=LogLevelChoices.LOG_ERROR
        )

    def test_match__sensitive_field(self):
        """A field that the model declares sensitive is rejected as a match field before any row is imported."""
        job_result = self.run_import(
            "username,password\nsensitive-match-user,guessed-password",
            model=User,
            match_fields="password",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Invalid match field(s): password.", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(JobLogEntry.objects.filter(job_result=job_result, message__startswith="Row ").exists())
        self.assertFalse(User.objects.filter(username="sensitive-match-user").exists())

    def test_match__serializer_only_field_with_a_query_path(self):
        """A serializer-only field that is mapped to a lookup, such as IP Address's `namespace`, can be matched on."""
        namespace = Namespace.objects.create(name="Serializer-only Match Namespace")
        Prefix.objects.create(
            prefix="10.98.0.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_address = IPAddress.objects.create(
            address="10.98.0.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )

        job_result = self.run_import(
            f"address,namespace__name,description\n10.98.0.1/24,{namespace.name},Matched",
            model=IPAddress,
            match_fields="address,namespace",
        )

        self.assertImport(
            job_result, created=0, updated=1, match_fields=["address", "namespace"], source="run parameter"
        )
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.description, "Matched")

    def test_match__specified_fields_must_be_matchable(self):
        """With match fields you specify, a record that can't be matched on them is an error, and isn't created."""
        Manufacturer.objects.create(name="Matchable Mfr")
        cases = {
            "missing": (
                "manufacturer__name,u_height\nMatchable Mfr,1",
                "Row 1: `Match field(s) not present in the import data: model`",
            ),
            "unresolved": ("manufacturer__name,model\nNo Such Mfr,Matchable DT", "Row 1: `Match field manufacturer:"),
        }
        for case, (csv_data, message) in cases.items():
            with self.subTest(case):
                job_result = self.run_import(
                    csv_data,
                    model=DeviceType,
                    match_fields="manufacturer,model",
                    roll_back_if_error=False,
                    expected_status=JobResultStatusChoices.STATUS_FAILURE,
                )
                self.assertJobLogEntry(job_result, message, level=LogLevelChoices.LOG_ERROR)
                # The only error for the row: a create would have added the record's own validation errors
                row_errors = JobLogEntry.objects.filter(
                    job_result=job_result, log_level=LogLevelChoices.LOG_ERROR, message__startswith="Row 1:"
                )
                self.assertEqual(row_errors.count(), 1)
                self.assertFalse(DeviceType.objects.filter(model="Matchable DT").exists())

    def test_match__default_fields_unmatched_record_is_a_create(self):
        """With the default match fields, a record whose related value doesn't resolve is treated as a new object."""
        job_result = self.run_import(
            "manufacturer__name,model\nNo Such Mfr,Unmatched DT",
            model=DeviceType,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        # Refused by the create's own validation of the record, not by matching
        self.assertJobLogEntry(job_result, "Row 1: `manufacturer`:", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(JobLogEntry.objects.filter(job_result=job_result, message__icontains="Match field").exists())
        self.assertFalse(DeviceType.objects.filter(model="Unmatched DT").exists())


# ===========================================================================
# Import mode (create only, update only)
# ===========================================================================
class ImportModeTests(ImportExportJobTestCase):
    def test_import_mode__create_only_refuses_matched_rows(self):
        """Create Only creates unmatched rows and refuses matched ones, even on match fields Nautobot doesn't keep unique."""
        status = self.create_status(color="111111")
        csv_data = "\n".join(
            ["name,color,content_types", "test_new_status,222222,dcim.device", "test_other_status,111111,dcim.device"]
        )
        job_result = self.run_import(
            csv_data,
            match_fields="color",
            import_mode=ImportModeChoices.CREATE,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, "Created 1 status object(s) from 2 row(s) of data", level=LogLevelChoices.LOG_INFO
        )
        self.assertTrue(Status.objects.filter(name="test_new_status").exists())
        self.assertJobLogEntry(
            job_result,
            'Row 2: Existing record "test_update_status" matches on (color); not creating a new one in Create Only mode',
            level=LogLevelChoices.LOG_ERROR,
        )
        self.assertFalse(Status.objects.filter(name="test_other_status").exists())
        status.refresh_from_db()
        self.assertEqual(status.name, "test_update_status")

    def test_import_mode__create_only_with_default_match_fields(self):
        """Create Only refuses a row matching on the natural key, rather than letting it update the record."""
        status = self.create_status(color="111111")
        job_result = self.run_import(
            "name,color\ntest_update_status,222222",
            import_mode=ImportModeChoices.CREATE,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, 'Row 1: Existing record "test_update_status"', level=LogLevelChoices.LOG_ERROR
        )
        status.refresh_from_db()
        self.assertEqual(status.color, "111111")

    def test_import_mode__update_only_refuses_unmatched_rows(self):
        """Update Only updates matched rows and refuses unmatched ones rather than creating them."""
        status = self.create_status(color="111111")
        csv_data = "\n".join(["name,color", "test_update_status,222222", "test_no_such_status,333333"])
        job_result = self.run_import(
            csv_data,
            match_fields="name",
            import_mode=ImportModeChoices.UPDATE,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, "Updated 1 status object(s) from 2 row(s) of data", level=LogLevelChoices.LOG_INFO
        )
        status.refresh_from_db()
        self.assertEqual(status.color, "222222")
        self.assertJobLogEntry(
            job_result,
            "Row 2: No existing record matches on (name); not creating a new one in Update Only mode",
            level=LogLevelChoices.LOG_ERROR,
        )
        self.assertFalse(Status.objects.filter(name="test_no_such_status").exists())

    def test_import_mode__update_only_requires_default_match_fields_in_every_row(self):
        """Update Only refuses a row lacking the default match key, which Create/Update would treat as a create."""
        status = self.create_status(color="111111")
        records = [
            {"name": "test_id_less_status", "color": "222222", "content_types": ["dcim.device"]},
            {"id": str(status.pk), "color": "333333"},
        ]
        job_result = self.run_import(
            json.dumps(records),
            import_format="json",
            import_mode=ImportModeChoices.UPDATE,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, "Updated 1 status object(s) from 2 row(s) of data", level=LogLevelChoices.LOG_INFO
        )
        self.assertJobLogEntry(
            job_result, "Row 1: `Match field(s) not present in the import data: id`", level=LogLevelChoices.LOG_ERROR
        )
        self.assertFalse(Status.objects.filter(name="test_id_less_status").exists())

    def test_import_mode__update_only_requires_match_fields(self):
        """Update Only refuses, before any row runs, a model that has no match fields to update records by."""
        job_result = self.run_import(
            "note\nA note",
            model=Note,
            import_mode=ImportModeChoices.UPDATE,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Update Only mode requires match fields", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(JobLogEntry.objects.filter(job_result=job_result, message__startswith="Row ").exists())


# ===========================================================================
# Layer 2 — import format adapters
# ===========================================================================
class ImportAdapterTests(ImportExportJobTestCase):
    def test_adapter_import__bom(self):
        """A .csv file with utf-8-with-BOM encoding imports successfully (#5812, #5985)."""
        status = Status.objects.get(name="Active").pk
        content = f"prefix,status\n192.168.1.1/32,{status}".encode("utf-8-sig")
        csv_file = FileProxy.objects.create(name="test.csv", file=ContentFile(content, name="test.csv"))
        job_result = self.run_import(model=Prefix, csv_file=csv_file.id)
        self.assertNoIssues(job_result)
        self.assertEqual(
            1, Prefix.objects.filter(status=Status.objects.get(name="Active"), prefix="192.168.1.1/32").count()
        )

    def test_adapter_import__bare_list_yaml(self):
        """A bare YAML list of records (no document) imports with the model supplied by the job form."""
        yaml_data = "\n".join(["- name: test_yaml_bare_status", "  color: '334455'", "  content_types: [dcim.device]"])
        self.run_import(yaml_data, import_format="yaml")
        self.assertTrue(Status.objects.filter(name="test_yaml_bare_status", color="334455").exists())

    def test_adapter_import__bom_with_related_objects(self):
        """A utf-8-with-BOM file whose columns include FK references imports successfully (#5812, #5985).

        The BOM has to be stripped before the *header* row is read, or `serial` comes back as
        `﻿serial` and every row silently loses its first column.
        """
        status = Status.objects.get(name="Active")
        manufacturer = Manufacturer.objects.create(name="BOM Cisco Manufacturer")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="BOM Cisco CSR1000v", u_height=0)
        location_type = LocationType.objects.create(name="BOM Location Type")
        location_type.content_types.set([ContentType.objects.get_for_model(Device)])
        location = Location.objects.create(
            name="BOM Device Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        role = Role.objects.create(name="BOM Device Role")
        role.content_types.set([ContentType.objects.get_for_model(Device)])
        content = "\n".join(
            [
                "serial,asset_tag,device_type,location,status,name,role",
                f"1021C4,CA211,{device_type.pk},{location.pk},{status.pk},Test-AC-01,{role}",
                f"1021C5,CA212,{device_type.pk},{location.pk},{status.pk},Test-AC-02,{role}",
            ]
        ).encode("utf-8-sig")
        csv_file = FileProxy.objects.create(name="test.csv", file=ContentFile(content, name="test.csv"))
        job_result = self.run_import(model=Device, csv_file=csv_file.id)
        self.assertNoIssues(job_result)
        self.assertEqual(Device.objects.get(name="Test-AC-01").serial, "1021C4")
        self.assertEqual(Device.objects.get(name="Test-AC-02").serial, "1021C5")

    def test_adapter_import__undecodable_file_is_reported(self):
        """A file that isn't UTF-8 fails the Job with a logged error, not an unhandled traceback."""
        content = "name,color\ncaf\xe9,111111".encode("latin-1")
        csv_file = FileProxy.objects.create(name="latin1.csv", file=ContentFile(content, name="latin1.csv"))
        job_result = self.run_import(csv_file=csv_file.id, expected_status=JobResultStatusChoices.STATUS_FAILURE)
        self.assertJobLogEntry(job_result, "Unable to decode", level=LogLevelChoices.LOG_ERROR)


class ImportPrimaryIPTests(ImportExportJobTestCase):
    """Importing a Device whose primary IP isn't assigned to any interface."""

    def setUp(self):
        super().setUp()
        manufacturer = Manufacturer.objects.create(name="Primary IP Mfr")
        self.device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Primary IP DT", u_height=1)
        location_type = LocationType.objects.create(name="Primary IP Location Type")
        location_type.content_types.set([ContentType.objects.get_for_model(Device)])
        self.location = Location.objects.create(
            name="Primary IP Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        self.role = Role.objects.create(name="Primary IP Device Role")
        self.role.content_types.set([ContentType.objects.get_for_model(Device)])
        self.status = Status.objects.get_for_model(Device).first()
        namespace = Namespace.objects.create(name="Primary IP Namespace")
        Prefix.objects.create(
            prefix="198.51.100.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_status = Status.objects.get_for_model(IPAddress).first()
        self.ips = [
            IPAddress.objects.create(address=f"198.51.100.{i}/24", namespace=namespace, status=ip_status)
            for i in range(1, 4)
        ]

    def _import_data(self, import_format, name, ip):
        record = {
            "name": name,
            "device_type": str(self.device_type.pk),
            "location": str(self.location.pk),
            "role": str(self.role.pk),
            "status": str(self.status.pk),
            "primary_ip4": str(ip.pk),
        }
        if import_format == "csv":
            return "\n".join([",".join(record.keys()), ",".join(record.values())])
        if import_format == "json":
            return json.dumps([record])
        return yaml.safe_dump([record])

    def test_import__unassigned_primary_ip_when_not_required(self):
        for import_format, ip in zip(("csv", "json", "yaml"), self.ips, strict=False):
            with self.subTest(import_format=import_format):
                name = f"Primary IP Device {import_format}"
                with override_config(PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT=False):
                    job_result = self.run_import(
                        self._import_data(import_format, name, ip), model=Device, import_format=import_format
                    )
                self.assertNoIssues(job_result)
                self.assertEqual(Device.objects.get(name=name).primary_ip4, ip)

    def test_import__unassigned_primary_ip_rejected_by_default(self):
        job_result = self.run_import(
            self._import_data("csv", "Primary IP Device", self.ips[0]),
            model=Device,
            import_format="csv",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "is not assigned to this device", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Device.objects.filter(name="Primary IP Device").exists())


class ImportDocumentRoundTripTests(ImportExportJobTestCase):
    """What an export writes, an import reads back.

    A `DeviceType` rather than a `Status`, so that the record carries a related object -- `manufacturer`
    is written nested (`{"manufacturer": {"name": ...}}`) and has to resolve back to the same object.
    """

    def setUp(self):
        super().setUp()
        self.manufacturer = Manufacturer.objects.create(name="Round Trip Mfr")
        self.device_type = DeviceType.objects.create(manufacturer=self.manufacturer, model="Round Trip DT", u_height=1)
        # Kept separately: `delete()` clears the pk on the in-memory instance
        self.original_pk = self.device_type.pk

    def _export_then_delete(self, export_format):
        """The exported document, with the object it describes removed so the import can restore it."""
        document = self.export_document(
            self.run_export(model=DeviceType, query_string="model=Round+Trip+DT", export_format=export_format)
        )
        self.device_type.delete()
        return document

    def assertRestored(self):
        """The object is back, with the identity and the relation the file carried."""
        restored = DeviceType.objects.get(model="Round Trip DT")
        self.assertEqual(restored.pk, self.original_pk)
        self.assertEqual(restored.manufacturer, self.manufacturer)
        self.assertEqual(restored.u_height, 1)

    def test_round_trip__json(self):
        """The content type is deliberately not given: the exported document declares it."""
        document = self._export_then_delete("json")
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs", "ImportObjects", csv_data=json.dumps(document), import_format="json"
        )
        self.assertJobResultStatus(job_result)
        self.assertRestored()

    def test_round_trip__yaml(self):
        document = self._export_then_delete("yaml")
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs", "ImportObjects", csv_data=yaml.safe_dump(document), import_format="yaml"
        )
        self.assertJobResultStatus(job_result)
        self.assertRestored()

    def test_round_trip__format_is_auto_detected(self):
        """An exported document re-imports without being told what it is."""
        document = self._export_then_delete("json")
        job_result = create_job_result_and_run_job("nautobot.core.jobs", "ImportObjects", csv_data=json.dumps(document))
        self.assertJobResultStatus(job_result)
        self.assertRestored()


class ImportDocumentRecordShapeTests(ImportExportJobTestCase):
    """The record spellings a document accepts, end to end through the Job."""

    def setUp(self):
        super().setUp()
        self.manufacturer = Manufacturer.objects.create(name="Shape Mfr")

    def test_shape__nested_related_object(self):
        self.run_import(
            json.dumps([{"model": "Shape Nested", "manufacturer": {"name": "Shape Mfr"}, "u_height": 1}]),
            model=DeviceType,
            import_format="json",
        )
        self.assertEqual(DeviceType.objects.get(model="Shape Nested").manufacturer, self.manufacturer)

    def test_shape__flat_lookup(self):
        """Documents also accept CSV's flattened spelling, which the docs offer as a convenience."""
        self.run_import(
            json.dumps([{"model": "Shape Flat", "manufacturer__name": "Shape Mfr", "u_height": 1}]),
            model=DeviceType,
            import_format="json",
        )
        self.assertEqual(DeviceType.objects.get(model="Shape Flat").manufacturer, self.manufacturer)

    def test_shape__bare_json_list(self):
        """A bare list of records, with no document wrapped around it."""
        self.run_import(
            json.dumps([{"name": "test_json_bare_status", "color": "445566", "content_types": ["dcim.device"]}]),
            import_format="json",
        )
        self.assertTrue(Status.objects.filter(name="test_json_bare_status", color="445566").exists())

    def test_shape__custom_fields(self):
        """`cf_<key>` entries and a whole `custom_fields` dict both reach the object."""
        custom_field = CustomField.objects.create(
            type=CustomFieldTypeChoices.TYPE_TEXT, label="Shape CF", key="shape_cf"
        )
        custom_field.content_types.set([ContentType.objects.get_for_model(DeviceType)])
        self.run_import(
            json.dumps(
                [
                    {"model": "Shape CF Flat", "manufacturer__name": "Shape Mfr", "u_height": 1, "cf_shape_cf": "a"},
                    {
                        "model": "Shape CF Dict",
                        "manufacturer__name": "Shape Mfr",
                        "u_height": 1,
                        "custom_fields": {"shape_cf": "b"},
                    },
                ]
            ),
            model=DeviceType,
            import_format="json",
        )
        self.assertEqual(DeviceType.objects.get(model="Shape CF Flat")._custom_field_data["shape_cf"], "a")
        self.assertEqual(DeviceType.objects.get(model="Shape CF Dict")._custom_field_data["shape_cf"], "b")


class ImportStrictFieldsTests(ImportExportJobTestCase):
    """The Job opts into strict field checking, so an unrecognized column or key fails the import.

    The parsers themselves default to lenient, which is what the REST API and the UI's bulk-import
    helper have always done; only `ImportObjects` asks for strictness.
    """

    def test_strict_fields__csv_unknown_column(self):
        job_result = self.run_import(
            "\n".join(["name,color,content_types,nonexistent", "test_strict_status,111111,dcim.device,x"]),
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "nonexistent", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_strict_status").exists())

    def test_strict_fields__yaml_unknown_key(self):
        job_result = self.run_import(
            "\n".join(
                [
                    "- name: test_strict_status",
                    "  color: '111111'",
                    "  content_types: [dcim.device]",
                    "  nonexistent: x",
                ]
            ),
            import_format="yaml",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "nonexistent", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_strict_status").exists())

    def test_strict_fields__csv_unknown_custom_field(self):
        """A typo'd `cf_` column is data loss rather than an error without this check."""
        job_result = self.run_import(
            "\n".join(["name,color,content_types,cf_nope", "test_strict_status,111111,dcim.device,x"]),
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "cf_nope", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_strict_status").exists())

    def test_strict_fields__read_only_columns_are_accepted(self):
        """An export carries `id`, `display`, `created`, ... so strict mode must not choke on them."""
        self.run_import(
            "\n".join(
                [
                    "name,color,content_types,display,created,last_updated,object_type,natural_slug",
                    "test_strict_status,111111,dcim.device,ignored,,,,",
                ]
            )
        )
        self.assertTrue(Status.objects.filter(name="test_strict_status").exists())


# ===========================================================================
# Import — the model directive, in both formats
# ===========================================================================
class ImportModelDirectiveTests(ImportExportJobTestCase):
    """A file declaring a `model` must agree with the content-type the import was requested for."""

    YAML_RECORDS = [
        "records:",
        "  - name: test_model_directive_status",
        "    color: '556677'",
        "    content_types: [dcim.device]",
    ]

    def test_model_directive__csv_mismatch_is_refused(self):
        job_result = self.run_import(
            "\n".join(
                [
                    f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=dcim.device",
                    "name,color",
                    "test_model_directive_status,556677",
                ]
            ),
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, 'declares model "dcim.device"', level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_model_directive_status").exists())

    def test_model_directive__csv_match_is_accepted(self):
        self.run_import(
            "\n".join(
                [
                    f"# nautobot_import_version={IMPORT_DOCUMENT_VERSION}; model=extras.status",
                    "name,color,content_types",
                    "test_model_directive_status,556677,dcim.device",
                ]
            )
        )
        self.assertTrue(Status.objects.filter(name="test_model_directive_status").exists())

    def test_model_directive__yaml_mismatch_is_refused(self):
        job_result = self.run_import(
            "\n".join(["model: dcim.device", *self.YAML_RECORDS]),
            import_format="yaml",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, 'declares model "dcim.device"', level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_model_directive_status").exists())

    def test_model_directive__yaml_match_is_accepted(self):
        self.run_import("\n".join(["model: extras.status", *self.YAML_RECORDS]), import_format="yaml")
        self.assertTrue(Status.objects.filter(name="test_model_directive_status").exists())

    def test_model_directive__supplies_an_omitted_content_type(self):
        """With no content-type given, the model the data declares is what it is imported as."""
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs",
            "ImportObjects",
            csv_data="\n".join(["model: extras.status", *self.YAML_RECORDS]),
            import_format="yaml",
        )
        self.assertJobResultStatus(job_result)
        self.assertTrue(Status.objects.filter(name="test_model_directive_status").exists())

    def test_model_directive__unsupported_document_key_is_refused(self):
        """A mistyped metadata key fails the file, as a mistyped CSV directive does.

        Accepting it would let `mdoel:` take the content-type cross-check down with it, silently.
        """
        job_result = self.run_import(
            "\n".join(["mdoel: extras.status", *self.YAML_RECORDS]),
            import_format="yaml",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "Unsupported import document key(s): mdoel", level=LogLevelChoices.LOG_ERROR)

    def test_model_directive__non_string_model_is_refused(self):
        """`model` given as a list used to raise an AttributeError rather than report anything."""
        job_result = self.run_import(
            "\n".join(["model: [a.b, c.d]", *self.YAML_RECORDS]),
            import_format="yaml",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "must be a string", level=LogLevelChoices.LOG_ERROR)

    def test_model_directive__unreadable_data_without_a_content_type_is_reported(self):
        """The content-type peek happens before the parser runs, so its errors need their own handling."""
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs",
            "ImportObjects",
            csv_data="{ not valid json",
            import_format="json",
        )
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertJobLogEntry(job_result, "Unable to read the data", level=LogLevelChoices.LOG_ERROR)

    def test_model_directive__absent_with_no_content_type_is_refused(self):
        """Neither side supplies one, so there is nothing to import the data as."""
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs",
            "ImportObjects",
            csv_data="\n".join(self.YAML_RECORDS),
            import_format="yaml",
        )
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertJobLogEntry(job_result, "declares no usable model", level=LogLevelChoices.LOG_ERROR)


# ===========================================================================
# Layer 3 — the ImportObjects job itself (input, permissions, rollback, relations)
# ===========================================================================
STATUS_CSV_DATA = "\n".join(
    [
        "name,color,content_types",
        "test_status1,111111,dcim.device",
        'test_status2,222222,"dcim.device,dcim.location"',
        "test_status3,333333,dcim.device",
        "test_status4,444444,dcim.device",
    ]
)


class ImportRollbackTests(ImportExportJobTestCase):
    """`roll_back_if_error` decides whether one bad row discards the whole import."""

    @property
    def csv_data_with_bad_row(self):
        """STATUS_CSV_DATA with an invalid-color row inserted as the first data row."""
        rows = STATUS_CSV_DATA.split("\n")
        rows.insert(1, "test_status0,notacolor,dcim.device")
        return "\n".join(rows)

    def test_import_rollback__enabled_discards_every_row(self):
        """With rollback on, rows that individually succeeded are still rolled back."""
        job_result = self.run_import(
            self.csv_data_with_bad_row,
            roll_back_if_error=True,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        log_info = JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, message__icontains="created"
        )
        for idx, status_name in enumerate(("test_status1", "test_status2", "test_status3", "test_status4")):
            self.assertIn(f'Created record "{status_name}"', log_info[idx].message)
            self.assertFalse(Status.objects.filter(name=status_name).exists())

        log_errors = JobLogEntry.objects.filter(job_result=job_result, log_level=LogLevelChoices.LOG_ERROR)
        self.assertEqual(log_errors[0].message, "Row 1: `color`: `Enter a valid hexadecimal RGB color code.`")

        log_warning = JobLogEntry.objects.filter(job_result=job_result, log_level=LogLevelChoices.LOG_WARNING)
        self.assertEqual(log_warning[0].message, "Rolling back all 4 records.")
        self.assertEqual(log_warning[1].message, "No status objects were created or updated")

    def test_import_rollback__enabled_reverts_updated_rows(self):
        """With rollback on, a record that a row updated is restored as well."""
        status = self.create_status(color="111111")
        csv_data = "\n".join(["name,color", "test_update_status,222222", "test_update_status_new,notacolor"])
        job_result = self.run_import(
            csv_data,
            match_fields="name",
            roll_back_if_error=True,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, 'Row 1: Updated record "test_update_status"', level=LogLevelChoices.LOG_INFO)
        self.assertJobLogEntry(job_result, "Rolling back all 1 records.", level=LogLevelChoices.LOG_WARNING)
        status.refresh_from_db()
        self.assertEqual(status.color, "111111")

    def test_import_rollback__disabled_keeps_the_good_rows(self):
        """With rollback off, the bad row is reported and every other row is still imported."""
        job_result = self.run_import(
            self.csv_data_with_bad_row,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        log_errors = JobLogEntry.objects.filter(job_result=job_result, log_level=LogLevelChoices.LOG_ERROR)
        self.assertEqual(log_errors[0].message, "Row 1: `color`: `Enter a valid hexadecimal RGB color code.`")
        self.assertFalse(Status.objects.filter(name="test_status0").exists())

        log_successes = JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, message__icontains="created"
        )
        for idx, status_name in enumerate(("test_status1", "test_status2", "test_status3", "test_status4")):
            self.assertEqual(log_successes[idx].message, f'Row {idx + 2}: Created record "{status_name}"')
            self.assertTrue(Status.objects.filter(name=status_name).exists())
        self.assertEqual(log_successes[4].message, "Created 4 status object(s) from 5 row(s) of data")


# ===========================================================================
# Layer 3 — end-to-end round-trips
# ===========================================================================
class RoundTripE2ETests(ImportExportJobTestCase):
    def _roundtrip(self, export_format, source):
        """Export one status, flip its color in the raw file, re-import, and assert the in-place update."""
        status = self.create_status(name=f"test_{export_format}_roundtrip", color="111111")
        export_kwargs = {"query_string": f"name=test_{export_format}_roundtrip"}
        if export_format != "csv":
            export_kwargs["export_format"] = export_format
        edited = self.export_text(self.run_export(**export_kwargs)).replace("111111", "222222")
        count_before = Status.objects.count()
        job_result = self.run_import(edited)  # format auto-detected from content
        status.refresh_from_db()
        self.assertEqual(status.color, "222222")
        self.assertEqual(Status.objects.count(), count_before)
        self.assertImport(job_result, created=0, updated=1, source=source)

    def test_e2e_roundtrip__csv(self):
        self._roundtrip("csv", source="file directive")

    def test_e2e_roundtrip__json(self):
        self._roundtrip("json", source="file directive")

    def test_e2e_roundtrip__yaml(self):
        self._roundtrip("yaml", source="file directive")

    def test_e2e_roundtrip__ids_from_another_instance(self):
        """An export whose ids differ from this Nautobot's, as another instance's would, still updates in place."""
        status = self.create_status(name="test_foreign_id_roundtrip", color="111111")
        exported = self.export_text(self.run_export(query_string="name=test_foreign_id_roundtrip"))
        foreign = exported.replace(str(status.pk), str(uuid.uuid4())).replace("111111", "222222")
        count_before = Status.objects.count()

        job_result = self.run_import(foreign)

        self.assertImport(job_result, created=0, updated=1, match_fields=["name"], source="file directive")
        self.assertEqual(Status.objects.count(), count_before)
        status.refresh_from_db()  # would raise DoesNotExist had the pk changed
        self.assertEqual(status.color, "222222")


class NaturalKeyRoundTripTests(ImportExportJobTestCase):
    """An export re-imports as an in-place update, matched on the natural key its own directive declares."""

    def assertRoundTripUpdatesInPlace(self, model, objects, match_fields, edited_field="description"):
        for export_format in ("csv", "json", "yaml"):
            with self.subTest(export_format=export_format):
                for obj in objects:
                    setattr(obj, edited_field, f"before {export_format}")
                    obj.validated_save()
                export_kwargs = {"query_string": "&".join(f"id={obj.pk}" for obj in objects)}
                if export_format != "csv":
                    export_kwargs["export_format"] = export_format
                exported = self.export_text(self.run_export(model=model, **export_kwargs))
                count_before = model.objects.count()

                job_result = self.run_import(
                    exported.replace(f"before {export_format}", f"after {export_format}"), model=model
                )

                self.assertImport(
                    job_result, created=0, updated=len(objects), match_fields=match_fields, source="file directive"
                )
                self.assertEqual(model.objects.count(), count_before)
                for obj in objects:
                    obj.refresh_from_db()
                    self.assertEqual(getattr(obj, edited_field), f"after {export_format}")

    def create_location_tree(self):
        """A top-level Location and a child of it."""
        parent_type = LocationType.objects.create(name="Round Trip Region")
        child_type = LocationType.objects.create(name="Round Trip Site", parent=parent_type)
        child_type.content_types.add(ContentType.objects.get_for_model(Device))
        status = Status.objects.get_for_model(Location).first()
        top = Location.objects.create(name="Round Trip Top", location_type=parent_type, status=status)
        child = Location.objects.create(name="Round Trip Child", location_type=child_type, parent=top, status=status)
        return top, child

    def test_roundtrip__null_relation_in_the_natural_key(self):
        """A Device with no tenant matches on `tenant` being null, alongside one that has a tenant."""
        _, location = self.create_location_tree()
        manufacturer = Manufacturer.objects.create(name="Round Trip Mfr")
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Round Trip DT", u_height=1)
        role = Role.objects.create(name="Round Trip Role")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        common = {
            "device_type": device_type,
            "role": role,
            "location": location,
            "status": Status.objects.get_for_model(Device).first(),
        }
        devices = [
            Device.objects.create(name="Round Trip No Tenant", **common),
            Device.objects.create(name="Round Trip Tenant", tenant=Tenant.objects.create(name="RT Tenant"), **common),
        ]
        self.assertRoundTripUpdatesInPlace(Device, devices, ["name", "tenant", "location"], edited_field="comments")

    def test_roundtrip__null_relation_in_a_related_natural_key(self):
        """A top-level Location has no parent, and a child's parent has none either."""
        self.assertRoundTripUpdatesInPlace(Location, self.create_location_tree(), ["name", "parent"])

    def test_roundtrip__pk_natural_key(self):
        vlan = VLAN.objects.create(vid=3999, name="Round Trip VLAN", status=Status.objects.get_for_model(VLAN).first())
        self.assertRoundTripUpdatesInPlace(VLAN, [vlan], ["id"])

    def test_roundtrip__serializer_declared_match_fields(self):
        namespace = Namespace.objects.create(name="Round Trip Namespace")
        prefix = Prefix.objects.create(
            prefix="10.99.0.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_address = IPAddress.objects.create(
            address="10.99.0.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        ip_address_range = IPAddressRange.objects.create(
            start_address="10.99.0.10",
            end_address="10.99.0.20",
            namespace=namespace,
            status=Status.objects.get_for_model(IPAddressRange).first(),
        )
        self.assertRoundTripUpdatesInPlace(Prefix, [prefix], ["prefix", "namespace"])
        self.assertRoundTripUpdatesInPlace(IPAddress, [ip_address], ["namespace", "address"])
        self.assertRoundTripUpdatesInPlace(IPAddressRange, [ip_address_range], ["namespace", "start_address"])

    def test_roundtrip__ip_address_matches_on_host_not_mask_length(self):
        """An IP address is matched on its host alone, as its natural key is, so a file can change its mask length."""
        namespace = Namespace.objects.create(name="Round Trip Namespace")
        Prefix.objects.create(
            prefix="10.99.0.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_address = IPAddress.objects.create(
            address="10.99.0.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        exported = self.export_text(self.run_export(model=IPAddress, query_string=f"id={ip_address.pk}"))

        job_result = self.run_import(exported.replace("10.99.0.1/24", "10.99.0.1/25"), model=IPAddress)

        self.assertImport(
            job_result, created=0, updated=1, match_fields=["namespace", "address"], source="file directive"
        )
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.mask_length, 25)

    def test_roundtrip__ip_address_matches_after_its_parent_changes(self):
        """An export leaves out the IP address's parent Prefix, and the import computes the parent again.

        As a result, the file still updates the IP address after a narrower Prefix becomes its parent.
        """
        namespace = Namespace.objects.create(name="Round Trip Namespace")
        prefix_status = Status.objects.get_for_model(Prefix).first()
        Prefix.objects.create(prefix="10.99.0.0/16", namespace=namespace, status=prefix_status)
        ip_address = IPAddress.objects.create(
            address="10.99.0.1/24",
            namespace=namespace,
            status=Status.objects.get_for_model(IPAddress).first(),
            description="before reparenting",
        )
        exported = self.export_text(self.run_export(model=IPAddress, query_string=f"id={ip_address.pk}"))
        new_parent = Prefix.objects.create(prefix="10.99.0.0/24", namespace=namespace, status=prefix_status)

        job_result = self.run_import(exported.replace("before reparenting", "after reparenting"), model=IPAddress)

        self.assertImport(
            job_result, created=0, updated=1, match_fields=["namespace", "address"], source="file directive"
        )
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.parent, new_parent)
        self.assertEqual(ip_address.description, "after reparenting")

    def test_export__derived_field_is_omitted_unless_selected(self):
        namespace = Namespace.objects.create(name="Derived Field Namespace")
        Prefix.objects.create(
            prefix="10.99.0.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        ip_address = IPAddress.objects.create(
            address="10.99.0.1/24", namespace=namespace, status=Status.objects.get_for_model(IPAddress).first()
        )
        query_string = f"id={ip_address.pk}"

        with self.subTest("No selection"):
            header = self.export_header(self.run_export(model=IPAddress, query_string=query_string))
            self.assertIn("namespace__name", header)
            self.assertFalse([column for column in header if column.startswith("parent")])

        with self.subTest("Selected"):
            header = self.export_header(
                self.run_export(model=IPAddress, query_string=query_string, export_fields="address,parent")
            )
            self.assertIn("parent__network", header)

    def test_roundtrip__exported_null_relation_clears_the_relation(self):
        """A relation the file gives as null is cleared on update, however the file spells that null."""
        _, location = self.create_location_tree()
        tenant = Tenant.objects.create(name="RT Clearing Tenant")
        for export_format in ("csv", "json", "yaml"):
            with self.subTest(export_format=export_format):
                location.tenant = None
                location.validated_save()
                export_kwargs = {"query_string": f"id={location.pk}"}
                if export_format != "csv":
                    export_kwargs["export_format"] = export_format
                exported = self.export_text(self.run_export(model=Location, **export_kwargs))
                location.tenant = tenant
                location.validated_save()

                job_result = self.run_import(exported, model=Location)

                self.assertImport(job_result, updated=1)
                location.refresh_from_db()
                self.assertIsNone(location.tenant)
                self.assertJobLogEntry(
                    job_result, "`tenant__name`: `RT Clearing Tenant` → ∅", level=LogLevelChoices.LOG_INFO
                )


# ===========================================================================
# Import errors, strictness & rollback
# ===========================================================================
class ImportErrorTests(ImportExportJobTestCase):
    def test_error__no_data_no_file(self):
        """Either csv_data or csv_file must be provided."""
        job_result = self.run_import(username=self.user.username, expected_status=JobResultStatusChoices.STATUS_FAILURE)
        self.assertIn("Either csv_data or csv_file must be provided", job_result.traceback or "")

    def test_error__unknown_field_json(self):
        """An import with an unrecognized field fails with an error identifying the field (#6464)."""
        payload = json.dumps([{"name": "test_bad_field_status", "color": "111111", "colour": "111111"}])
        job_result = self.run_import(
            payload, import_format="json", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(job_result, "unrecognized field(s): colour", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_bad_field_status").exists())

    def test_error__unknown_field_csv(self):
        """A CSV import with an unrecognized column fails with an error identifying the column (#6464)."""
        job_result = self.run_import(
            "name,colour\ntest_bad_column_status,111111", expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(job_result, "colour", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_bad_column_status").exists())

    def test_error__unsupported_format(self):
        """An unsupported import_format fails the job and imports nothing."""
        job_result = self.run_import(
            "name,color\ntest_bad_format,111111",
            import_format="xml",
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertFalse(Status.objects.filter(name="test_bad_format").exists())
        self.assertIn("Unsupported import format", job_result.traceback or "")

    def test_error__empty_data(self):
        """A file with a header but no data rows creates nothing and warns."""
        job_result = self.run_import("name,color\n")
        self.assertFalse(Status.objects.filter(name__startswith="test_status").exists())
        self.assertJobLogEntry(job_result, "created or updated", level=LogLevelChoices.LOG_WARNING)

    def test_error__database_error_on_one_row(self):
        """A database error saving one row is reported against that row, and the rows after it still import."""
        original_save = StatusSerializer.save
        saved = []

        def save_failing_first_row(serializer, **kwargs):
            saved.append(serializer)
            if len(saved) == 1:
                raise IntegrityError("simulated database error")
            return original_save(serializer, **kwargs)

        with mock.patch.object(StatusSerializer, "save", autospec=True, side_effect=save_failing_first_row):
            job_result = self.run_import(
                STATUS_CSV_DATA, roll_back_if_error=False, expected_status=JobResultStatusChoices.STATUS_FAILURE
            )

        self.assertJobLogEntry(job_result, "Row 1: simulated database error", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(Status.objects.filter(name="test_status1").exists())
        for name in ("test_status2", "test_status3", "test_status4"):
            self.assertTrue(Status.objects.filter(name=name).exists(), name)


class ImportRelatedObjectTests(ImportExportJobTestCase):
    """Imports that resolve foreign keys against objects created by an earlier import."""

    def test_import_related__contact_assignment_chain(self):
        """A LocationType → Location → Contact → Role → ContactAssociation chain imports end to end.

        ContactAssociation is the interesting one: it resolves a generic FK (`associated_object_type`
        plus `associated_object_id`) alongside three ordinary natural-key FKs.
        """
        self.run_import("\n".join(["name", "ContactAssignmentImportTestLocationType"]), model=LocationType)
        self.assertEqual(1, LocationType.objects.filter(name="ContactAssignmentImportTestLocationType").count())

        self.run_import(
            "\n".join(
                [
                    "location_type__name,name,status__name",
                    "ContactAssignmentImportTestLocationType,ContactAssignmentImportTestLocation1,Active",
                    "ContactAssignmentImportTestLocationType,ContactAssignmentImportTestLocation2,Active",
                ]
            ),
            model=Location,
        )
        locations = Location.objects.filter(location_type__name="ContactAssignmentImportTestLocationType")
        self.assertEqual(2, locations.count())

        self.run_import(
            "\n".join(["name,email", "Bob-ContactAssignmentImportTestLocation,bob@example.com"]), model=Contact
        )
        self.assertEqual(1, Contact.objects.filter(name="Bob-ContactAssignmentImportTestLocation").count())

        self.run_import(
            "\n".join(["name,content_types", "ContactAssignmentImportTestLocation-On Site,extras.contactassociation"]),
            model=Role,
        )
        self.assertEqual(1, Role.objects.filter(name="ContactAssignmentImportTestLocation-On Site").count())

        associations = ["associated_object_id,associated_object_type,status__name,role__name,contact__name"]
        associations.extend(
            f"{location.pk},dcim.location,Active,"
            f"ContactAssignmentImportTestLocation-On Site,Bob-ContactAssignmentImportTestLocation"
            for location in locations
        )
        self.run_import("\n".join(associations), model=ContactAssociation)
        self.assertEqual(
            2,
            ContactAssociation.objects.filter(contact__name="Bob-ContactAssignmentImportTestLocation").count(),
        )


# ===========================================================================
# Sentinels & value edge cases
# ===========================================================================
class SentinelValueTests(ImportExportJobTestCase):
    def test_value__special_chars(self):
        """A scalar value with commas/quotes/apostrophes survives CSV export and re-import unchanged."""
        tricky = 'St. John\'s, "HQ" site'
        status = self.create_status(name="test_special", color="111111")
        status.description = tricky
        status.save()
        csv_data = self.export_text(self.run_export(query_string="name=test_special"))
        self.run_import(csv_data)
        status.refresh_from_db()
        self.assertEqual(status.description, tricky)

    def test_sentinel__empty_cell_clears_a_string(self):
        """An empty cell clears a string field to "", which is how a non-nullable CharField spells empty."""
        status = self.create_status(name="test_empty_string", color="111111")
        status.description = "seed"
        status.validated_save()
        job_result = self.run_import("name,description\ntest_empty_string,\n", match_fields="name")
        self.assertImport(job_result, updated=1)
        status.refresh_from_db()
        self.assertEqual(status.description, "")


# ===========================================================================
# Permissions
# ===========================================================================
class PermissionTests(ImportExportJobTestCase):
    def test_perm__unsupported_content_type_is_rejected(self):
        """Each Job rejects content-types that its feature (`export`/`import`) doesn't include, even for a superuser."""
        with self.subTest("export"):
            job_result = self.run_export(model=PeriodicTask, expected_status=JobResultStatusChoices.STATUS_FAILURE)
            self.assertJobLogEntry(
                job_result,
                "django_celery_beat.periodictask objects do not support export",
                level=LogLevelChoices.LOG_ERROR,
            )
            self.assertFalse(job_result.files.exists())
        with self.subTest("import"):
            job_result = self.run_import(
                "name,task\ntest_task,nautobot.foo",
                model=PeriodicTask,
                expected_status=JobResultStatusChoices.STATUS_FAILURE,
            )
            self.assertJobLogEntry(
                job_result,
                "django_celery_beat.periodictask objects do not support import",
                level=LogLevelChoices.LOG_ERROR,
            )
            self.assertFalse(PeriodicTask.objects.filter(name="test_task").exists())
        with self.subTest("import, with the content-type declared by the data"):
            job_result = create_job_result_and_run_job(
                "nautobot.core.jobs",
                "ImportObjects",
                csv_data="model: django_celery_beat.periodictask\nrecords:\n  - name: test_task\n    task: nautobot.foo",
                import_format="yaml",
            )
            self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
            self.assertJobLogEntry(
                job_result,
                "django_celery_beat.periodictask objects do not support import",
                level=LogLevelChoices.LOG_ERROR,
            )
            self.assertFalse(PeriodicTask.objects.filter(name="test_task").exists())

    def test_perm__each_job_requires_only_its_own_feature(self):
        """A model that opts out of export can still be imported, and vice versa."""
        self.addCleanup(populate_model_features_registry, refresh=True)
        with self.subTest("is_exportable_model = False"):
            with mock.patch.object(Status, "is_exportable_model", False):
                populate_model_features_registry(refresh=True)
            job_result = self.run_export(expected_status=JobResultStatusChoices.STATUS_FAILURE)
            self.assertJobLogEntry(
                job_result, "extras.status objects do not support export", level=LogLevelChoices.LOG_ERROR
            )
            self.assertFalse(job_result.files.exists())
            self.run_import("name,color,content_types\ntest_status_importable,111111,dcim.device")
            self.assertTrue(Status.objects.filter(name="test_status_importable").exists())
        with self.subTest("is_importable_model = False"):
            with mock.patch.object(Status, "is_importable_model", False):
                populate_model_features_registry(refresh=True)
            job_result = self.run_import(
                "name,color,content_types\ntest_status_unimportable,111111,dcim.device",
                expected_status=JobResultStatusChoices.STATUS_FAILURE,
            )
            self.assertJobLogEntry(
                job_result, "extras.status objects do not support import", level=LogLevelChoices.LOG_ERROR
            )
            self.assertFalse(Status.objects.filter(name="test_status_unimportable").exists())
            self.assertTrue(self.run_export().files.exists())

    def test_perm__export_without_permission(self):
        """Job enforces view permission on the content-type being exported."""
        job_result = self.run_export(username=self.user.username, expected_status=JobResultStatusChoices.STATUS_FAILURE)
        self.assertJobLogEntry(
            job_result,
            f'User "{self.user}" does not have permission to view status objects',
            level=LogLevelChoices.LOG_ERROR,
        )
        self.assertFalse(job_result.files.exists())

    def test_perm__export_with_constrained_permission(self):
        """Job only exports objects the user has permission to view."""
        instance1, instance2 = Status.objects.all()[:2]
        obj_perm = ObjectPermission(name="Test permission", constraints={"pk": instance1.pk}, actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Status))
        job_result = self.run_export(username=self.user.username)
        csv_bytes = self._export_bytes(job_result)
        self.assertTrue(csv_bytes.startswith(codecs.BOM_UTF8), csv_bytes)
        csv_data = csv_bytes.decode("utf-8")
        self.assertIn(str(instance1.pk), csv_data)
        self.assertNotIn(str(instance2.pk), csv_data)

    def test_perm__import_without_permission(self):
        """Job enforces create/update permission on the content-type being imported."""
        job_result = self.run_import(
            STATUS_CSV_DATA, username=self.user.username, expected_status=JobResultStatusChoices.STATUS_FAILURE
        )
        self.assertJobLogEntry(
            job_result,
            f'User "{self.user}" does not have permission to create or update status objects',
            level=LogLevelChoices.LOG_ERROR,
        )
        self.assertFalse(Status.objects.filter(name__startswith="test_status").exists())

    def test_perm__import_without_permission_gets_no_feedback_on_the_data(self):
        """A user who can neither add nor change the objects gets only the permission error, nothing about the data.

        Validation feedback would otherwise tell them about the model, such as which custom-field keys it lacks.
        """
        job_result = self.run_import(
            "name,colour\ntest_status,111111",
            username=self.user.username,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result,
            f'User "{self.user}" does not have permission to create or update status objects',
            level=LogLevelChoices.LOG_ERROR,
        )
        self.assertFalse(JobLogEntry.objects.filter(job_result=job_result, message__icontains="colour").exists())

    def test_perm__import_mode_requires_its_own_permission(self):
        """Create Only needs add permission and Update Only needs change; the other one alone isn't enough."""
        self.create_status()
        cases = (
            (ImportModeChoices.CREATE, "extras.change_status", "create"),
            (ImportModeChoices.UPDATE, "extras.add_status", "update"),
        )
        for import_mode, permission, verb in cases:
            with self.subTest(import_mode=import_mode):
                self.add_permissions(permission)
                try:
                    job_result = self.run_import(
                        "name,color\ntest_update_status,999999",
                        match_fields="name",
                        import_mode=import_mode,
                        username=self.user.username,
                        expected_status=JobResultStatusChoices.STATUS_FAILURE,
                    )
                    self.assertJobLogEntry(
                        job_result,
                        f'User "{self.user}" does not have permission to {verb} status objects',
                        level=LogLevelChoices.LOG_ERROR,
                    )
                    self.assertFalse(
                        JobLogEntry.objects.filter(job_result=job_result, message__startswith="Row ").exists()
                    )
                finally:
                    self.remove_permissions(permission)

    def test_perm__create_only_does_not_report_unviewable_collisions(self):
        """Create Only names a colliding record only if the user may view it; otherwise the create itself fails."""
        self.add_permissions("extras.add_status")
        self.add_permissions("extras.view_status", constraints={"color": "ffffff"})
        status = self.create_status(color="111111")
        job_result = self.run_import(
            "name,color\ntest_update_status,222222",
            import_mode=ImportModeChoices.CREATE,
            username=self.user.username,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result, "Row 1: `name`: `status with this name already exists.`", level=LogLevelChoices.LOG_ERROR
        )
        self.assertFalse(
            JobLogEntry.objects.filter(job_result=job_result, message__contains="Existing record").exists()
        )
        status.refresh_from_db()
        self.assertEqual(status.color, "111111")

    def test_perm__import_constrained_add(self):
        """Job only creates objects the user has permission to add."""
        obj_perm = ObjectPermission(
            name="Test permission", constraints={"color__in": ["111111", "222222"]}, actions=["add"]
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Status))
        job_result = self.run_import(
            STATUS_CSV_DATA,
            username=self.user.username,
            # so that the rows the constraint permits survive the rows it rejects
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        log_successes = JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, message__icontains="created"
        )
        self.assertEqual(log_successes[0].message, 'Row 1: Created record "test_status1"')
        self.assertTrue(Status.objects.filter(name="test_status1").exists())
        self.assertEqual(log_successes[1].message, 'Row 2: Created record "test_status2"')
        self.assertTrue(Status.objects.filter(name="test_status2").exists())
        log_errors = JobLogEntry.objects.filter(job_result=job_result, log_level=LogLevelChoices.LOG_ERROR)
        self.assertEqual(
            log_errors[0].message,
            f'Row 3: User "{self.user}" does not have permission to create an object with these attributes',
        )
        self.assertFalse(Status.objects.filter(name="test_status3").exists())
        self.assertEqual(
            log_errors[1].message,
            f'Row 4: User "{self.user}" does not have permission to create an object with these attributes',
        )
        self.assertFalse(Status.objects.filter(name="test_status4").exists())
        self.assertEqual(log_successes[2].message, "Created 2 status object(s) from 4 row(s) of data")

    def test_perm__import_update_requires_change(self):
        """A user with only add permission cannot update matched records (treated as create → fails)."""
        obj_perm = ObjectPermission(name="Add only", actions=["add"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Status))
        status = self.create_status()
        job_result = self.run_import(
            "name,color\ntest_update_status,999999",
            match_fields="name",
            username=self.user.username,
            roll_back_if_error=False,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        # Unmatched (the record isn't in the user's change-permitted queryset), so the row is a create, which
        # the existing record's unique name refuses
        self.assertJobLogEntry(
            job_result, "Row 1: `name`: `status with this name already exists.`", level=LogLevelChoices.LOG_ERROR
        )
        status.refresh_from_db()
        self.assertEqual(status.color, "111111")

    def test_perm__import_update_constrained_change(self):
        """An update that would take a record outside the user's change constraint is refused."""
        obj_perm = ObjectPermission(name="Change 111111 only", constraints={"color": "111111"}, actions=["change"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Status))
        status = self.create_status(color="111111")
        job_result = self.run_import(
            "name,color\ntest_update_status,999999",
            match_fields="name",
            username=self.user.username,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(
            job_result,
            f'Row 1: User "{self.user}" does not have permission to update an object with these attributes',
            level=LogLevelChoices.LOG_ERROR,
        )
        status.refresh_from_db()
        self.assertEqual(status.color, "111111")


class ImportRelatedObjectPermissionTests(ImportExportJobTestCase):
    """An import may reference only related objects the importing user may view."""

    def setUp(self):
        super().setUp()
        self.rack = self.create_rack_reservation().rack
        self.own_tenant = Tenant.objects.create(name="Own Tenant")
        Tenant.objects.create(name="Hidden Tenant")
        self.add_permissions("dcim.add_rackreservation", "dcim.view_rack")
        self.add_permissions("tenancy.view_tenant", constraints={"name": "Own Tenant"})

    def import_reservation(self, csv_columns, expected_status):
        """Import a reservation of units on the rack for the test user, as them, with the given extra columns.

        The test user has no permission to view users, but may always reference themselves.
        """
        header = ",".join(["rack__id", "units", "user__username", "description", *csv_columns])
        values = ",".join([str(self.rack.pk), "9", self.user.username, "Imported Reservation", *csv_columns.values()])
        return self.run_import(
            f"{header}\n{values}",
            model=RackReservation,
            username=self.user.username,
            expected_status=expected_status,
        )

    def test_perm__unviewable_related_object_cannot_be_referenced(self):
        self.import_reservation({"tenant__name": "Hidden Tenant"}, JobResultStatusChoices.STATUS_FAILURE)
        self.assertFalse(RackReservation.objects.filter(description="Imported Reservation").exists())

    def test_perm__viewable_related_object_can_be_referenced(self):
        """A positive control for the test above, which would also pass if every reference were refused."""
        self.import_reservation({"tenant__name": "Own Tenant"}, JobResultStatusChoices.STATUS_SUCCESS)
        self.assertEqual(RackReservation.objects.get(description="Imported Reservation").tenant, self.own_tenant)

    def test_perm__unviewable_related_object_is_reported_as_nonexistent(self):
        """The error must not depend on whether the referenced object exists, or the import becomes an oracle."""

        def error_for(tenant_name):
            job_result = self.import_reservation({"tenant__name": tenant_name}, JobResultStatusChoices.STATUS_FAILURE)
            message = JobLogEntry.objects.get(
                job_result=job_result, log_level=LogLevelChoices.LOG_ERROR, message__startswith="Row 1"
            ).message
            return message.replace(tenant_name, "X")

        self.assertEqual(error_for("Hidden Tenant"), error_for("No Such Tenant"))

    def test_perm__location_may_be_identified_through_an_unviewable_parent(self):
        """A Location's natural key names its parent, which identifies it even where the parent may not be viewed.

        This is how an export identifies a Location, so a file exported by a user who may view only some Locations
        must still import.
        """
        parent_type = LocationType.objects.create(name="Perm Parent Type")
        child_type = LocationType.objects.create(name="Perm Child Type", parent=parent_type)
        child_type.content_types.add(ContentType.objects.get_for_model(Rack))
        location_status = Status.objects.get_for_model(Location).first()
        parent = Location.objects.create(name="Hidden Parent", location_type=parent_type, status=location_status)
        child = Location.objects.create(
            name="Visible Child", location_type=child_type, parent=parent, status=location_status
        )
        rack_status = Status.objects.get_for_model(Rack).first()
        self.add_permissions("dcim.add_rack", "extras.view_status")
        self.add_permissions("dcim.view_location", constraints={"name": "Visible Child"})

        self.run_import(
            f"name,status__name,location__name,location__parent__name\n"
            f"Imported Rack,{rack_status.name},{child.name},{parent.name}",
            model=Rack,
            username=self.user.username,
        )
        self.assertEqual(Rack.objects.get(name="Imported Rack").location, child)

    def test_perm__related_object_lookup_must_be_permitted(self):
        """A column naming a lookup such as `__startswith` is refused, as the REST API refuses it."""
        job_result = self.run_import(
            "rack__name__startswith,units,user__username,description\n"
            f"Perm,9,{self.user.username},Imported Reservation",
            model=RackReservation,
            username=self.user.username,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertJobLogEntry(job_result, "is not a permitted lookup", level=LogLevelChoices.LOG_ERROR)
        self.assertFalse(RackReservation.objects.filter(description="Imported Reservation").exists())

    def test_perm__unviewable_user_cannot_be_referenced(self):
        """`users.User` has no `restrict()`, which `WritableSerializerMixin` has relied on to apply permissions."""
        self.run_import(
            f"rack__id,units,user__username,description\n{self.rack.pk},9,reservation-owner,Imported Reservation",
            model=RackReservation,
            username=self.user.username,
            expected_status=JobResultStatusChoices.STATUS_FAILURE,
        )
        self.assertFalse(RackReservation.objects.filter(description="Imported Reservation").exists())

    def test_perm__unviewable_group_cannot_be_referenced(self):
        """`auth.Group` has no `restrict()`, and `GroupField` (here, an approver group) applies permissions itself."""
        workflow = ApprovalWorkflowDefinition.objects.create(
            name="Perm Workflow", model_content_type=ContentType.objects.get_for_model(Rack), weight=0
        )
        Group.objects.create(name="Visible Group")
        Group.objects.create(name="Hidden Group")
        self.add_permissions("extras.add_approvalworkflowstagedefinition", "extras.view_approvalworkflowdefinition")
        self.add_permissions("auth.view_group", constraints={"name": "Visible Group"})

        for group_name, expected_status in (
            ("Hidden Group", JobResultStatusChoices.STATUS_FAILURE),
            ("Visible Group", JobResultStatusChoices.STATUS_SUCCESS),
        ):
            with self.subTest(group_name=group_name):
                self.run_import(
                    "approval_workflow_definition,sequence,name,min_approvers,approver_group\n"
                    f"{workflow.pk},100,Stage for {group_name},1,{group_name}",
                    model=ApprovalWorkflowStageDefinition,
                    username=self.user.username,
                    expected_status=expected_status,
                )
                self.assertEqual(
                    ApprovalWorkflowStageDefinition.objects.filter(name=f"Stage for {group_name}").exists(),
                    expected_status == JobResultStatusChoices.STATUS_SUCCESS,
                )


# ===========================================================================
# REST API CSV backwards-compatibility (§16)
# ===========================================================================
class RestApiCsvTests(TransactionTestCase):
    """The default CSV keeps only the historical M2M subset and omits the newly-supported composite M2M;
    exclude_m2m=False opts every M2M in; exclude_m2m=True drops them all. Measured on output fields."""

    def _csv_output_fields(self, exclude_m2m):
        context = {"request": None, "depth": 0}
        if exclude_m2m is not None:
            context["exclude_m2m"] = exclude_m2m
        serializer = DeviceSerializer(context=context, force_csv=True)
        return {name for name, field in serializer.fields.items() if not field.write_only}

    def test_rest_csv__default_keeps_subset_omits_composite(self):
        fields = self._csv_output_fields(None)
        self.assertIn("tags", fields)
        self.assertNotIn("software_image_files", fields)

    def test_rest_csv__exclude_m2m_false_includes_composite(self):
        self.assertIn("software_image_files", self._csv_output_fields(False))

    def test_rest_csv__exclude_m2m_true_removes_all_m2m(self):
        fields = self._csv_output_fields(True)
        self.assertNotIn("tags", fields)
        self.assertNotIn("software_image_files", fields)
