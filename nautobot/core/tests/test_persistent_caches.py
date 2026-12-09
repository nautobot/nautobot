import copy
from decimal import Decimal
import hashlib
from unittest.mock import patch

from constance.test import override_config
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from drf_spectacular.renderers import OpenApiJsonRenderer

from nautobot.core.api.views import NautobotSpectacularAPIView
from nautobot.core.testing import TestCase
from nautobot.core.utils.cache import construct_cache_key
from nautobot.data_validation.models import MinMaxValidationRule
from nautobot.dcim.models import Device, Location, Rack
from nautobot.extras.choices import (
    CustomFieldTypeChoices,
    MetadataTypeDataTypeChoices,
    RelationshipTypeChoices,
)
from nautobot.extras.models import (
    ComputedField,
    CustomField,
    CustomFieldChoice,
    GitRepository,
    MetadataType,
    Relationship,
)
from nautobot.tenancy.models import TenantGroup


class PersistentCacheTest(TestCase):
    """
    Validate the caches that never expire by default and are instead invalidated when their underlying data changes.

    A request that misses one of these caches while another request is still committing a change reads the old data
    from the database and re-caches it. Once the change commits, that stale entry must be discarded; otherwise, for
    example, the REST API would keep omitting a newly created custom field and silently dropping its values on write
    until the next custom field change.
    """

    def setUp(self):
        super().setUp()
        self.location_ct = ContentType.objects.get_for_model(Location)
        self.select_custom_field = CustomField(
            type=CustomFieldTypeChoices.TYPE_SELECT, label="Persistent Cache Select Field"
        )
        self.select_custom_field.validated_save()
        self.tenant_group = TenantGroup(name="Persistent Cache Root Group")
        self.tenant_group.validated_save()
        self.counter = 0

    def _next_name(self, prefix):
        self.counter += 1
        return f"{prefix} {self.counter}"

    # Changes to the underlying data of each cache

    def _create_custom_field(self):
        custom_field = CustomField(type=CustomFieldTypeChoices.TYPE_TEXT, label=self._next_name("Persistent Cache CF"))
        custom_field.validated_save()
        custom_field.content_types.set([self.location_ct])

    def _create_custom_field_choice(self):
        CustomFieldChoice(
            custom_field=self.select_custom_field, value=self._next_name("Persistent Cache Choice")
        ).validated_save()

    def _create_computed_field(self):
        label = self._next_name("Persistent Cache Computed Field")
        ComputedField(
            content_type=self.location_ct,
            key=label.lower().replace(" ", "_"),
            label=label,
            template="{{ obj.name }}",
        ).validated_save()

    def _create_metadata_type(self):
        metadata_type = MetadataType(
            name=self._next_name("Persistent Cache Metadata Type"), data_type=MetadataTypeDataTypeChoices.TYPE_TEXT
        )
        metadata_type.validated_save()
        metadata_type.content_types.set([self.location_ct])

    def _create_relationship(self):
        Relationship(
            label=self._next_name("Persistent Cache Relationship"),
            type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
            source_type=self.location_ct,
            destination_type=ContentType.objects.get_for_model(Rack),
        ).validated_save()

    def _create_reverse_relationship(self):
        Relationship(
            label=self._next_name("Persistent Cache Relationship"),
            type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
            source_type=ContentType.objects.get_for_model(Rack),
            destination_type=self.location_ct,
        ).validated_save()

    def _create_git_repository(self):
        GitRepository(
            name=self._next_name("Persistent Cache Repository"),
            remote_url="http://localhost/git.git",
            provided_contents=["extras.configcontext"],
        ).validated_save()

    def _create_validation_rule(self):
        # Only one MinMaxValidationRule is allowed per content type and field.
        unused_field = next(
            field
            for field in ("position", "vc_position", "vc_priority")
            if not MinMaxValidationRule.objects.filter(content_type__model="device", field=field).exists()
        )
        MinMaxValidationRule(
            name=self._next_name("Persistent Cache Rule"),
            content_type=ContentType.objects.get_for_model(Device),
            field=unused_field,
            min=1,
        ).validated_save()

    def _deepen_tenant_group_tree(self):
        """Hang a chain of only-children off a new root, one level deeper than the current tree."""
        parent = None
        for _ in range(TenantGroup.objects.max_tree_depth() + 2):
            parent = TenantGroup(name=self._next_name("Persistent Cache Group"), parent=parent)
            parent.validated_save()

    def _create_tenant_group_child(self):
        TenantGroup(name=self._next_name("Persistent Cache Child Group"), parent=self.tenant_group).validated_save()

    def _read_openapi_schema_epoch_id(self):
        """Request the OpenAPI schema, which starts an epoch if there is none, and return the id of that epoch."""
        with patch.object(NautobotSpectacularAPIView.generator_class, "get_schema", return_value={}):
            self._get_openapi_schema()
        return cache.get("openapi_schema_cache_epoch")

    # The caches themselves

    def get_cases(self):
        """
        Return one entry per persistent cache.

        Each entry gives the cache `keys` that `read()` populates, a `write()` that changes the cached data (or None if
        the cache is only populated in bulk), and whether the cache follows `PERSISTENT_CACHE_TIMEOUT`.
        """

        def pks(objects):
            return {obj.pk for obj in objects}

        def key(manager_or_instance, method_name, **params):
            return construct_cache_key(manager_or_instance, method_name=method_name, branch_aware=True, **params)

        location = "dcim.location"
        return [
            {
                "name": "CustomField.objects.get_for_model()",
                "keys": [key(CustomField.objects, "get_for_model", model=location, exclude_filter_disabled=False)],
                "read": lambda: pks(CustomField.objects.get_for_model(Location)),
                "write": self._create_custom_field,
                "ttl": True,
            },
            {
                "name": "CustomField.objects.get_for_model(get_queryset=False)",
                "keys": [
                    key(
                        CustomField.objects,
                        "get_for_model",
                        model=location,
                        exclude_filter_disabled=False,
                        listing=True,
                    )
                ],
                "read": lambda: pks(CustomField.objects.get_for_model(Location, get_queryset=False)),
                "write": self._create_custom_field,
                "ttl": True,
            },
            {
                "name": "CustomField.objects.keys_for_model()",
                "keys": [key(CustomField.objects, "keys_for_model", model=location)],
                "read": lambda: set(CustomField.objects.keys_for_model(Location)),
                "write": self._create_custom_field,
                "ttl": True,
            },
            {
                "name": "CustomField.objects.populate_list_caches()",
                "keys": [
                    key(
                        CustomField.objects,
                        "get_for_model",
                        model=location,
                        exclude_filter_disabled=False,
                        listing=True,
                    ),
                    key(CustomField.objects, "keys_for_model", model=location),
                ],
                "read": CustomField.objects.populate_list_caches,
                "write": None,
                "ttl": True,
            },
            {
                "name": "CustomField.choices",
                "keys": [key(self.select_custom_field, "choices")],
                "read": lambda: set(self.select_custom_field.choices),
                "write": self._create_custom_field_choice,
                "ttl": True,
            },
            {
                "name": "ComputedField.objects.get_for_model()",
                "keys": [key(ComputedField.objects, "get_for_model", model=location)],
                "read": lambda: pks(ComputedField.objects.get_for_model(Location)),
                "write": self._create_computed_field,
                "ttl": True,
            },
            {
                "name": "ComputedField.objects.get_for_model(get_queryset=False)",
                "keys": [key(ComputedField.objects, "get_for_model", model=location, listing=True)],
                "read": lambda: pks(ComputedField.objects.get_for_model(Location, get_queryset=False)),
                "write": self._create_computed_field,
                "ttl": True,
            },
            {
                "name": "ComputedField.objects.populate_list_caches()",
                "keys": [key(ComputedField.objects, "get_for_model", model=location, listing=True)],
                "read": ComputedField.objects.populate_list_caches,
                "write": None,
                "ttl": True,
            },
            {
                "name": "MetadataType.objects.get_for_model()",
                "keys": [key(MetadataType.objects, "get_for_model", model=location)],
                "read": lambda: pks(MetadataType.objects.get_for_model(Location)),
                "write": self._create_metadata_type,
                "ttl": True,
            },
            {
                "name": "Relationship.objects.get_for_model_source()",
                "keys": [key(Relationship.objects, "get_for_model_source", model=location, hidden=None)],
                "read": lambda: pks(Relationship.objects.get_for_model_source(Location)),
                "write": self._create_relationship,
                "ttl": True,
            },
            {
                "name": "Relationship.objects.get_for_model_source(get_queryset=False)",
                "keys": [key(Relationship.objects, "get_for_model_source", model=location, hidden=None, listing=True)],
                "read": lambda: pks(Relationship.objects.get_for_model_source(Location, get_queryset=False)),
                "write": self._create_relationship,
                "ttl": True,
            },
            {
                "name": "Relationship.objects.get_for_model_destination()",
                "keys": [key(Relationship.objects, "get_for_model_destination", model=location, hidden=None)],
                "read": lambda: pks(Relationship.objects.get_for_model_destination(Location)),
                "write": self._create_reverse_relationship,
                "ttl": True,
            },
            {
                "name": "Relationship.objects.get_for_model_destination(get_queryset=False)",
                "keys": [
                    key(Relationship.objects, "get_for_model_destination", model=location, hidden=None, listing=True)
                ],
                "read": lambda: pks(Relationship.objects.get_for_model_destination(Location, get_queryset=False)),
                "write": self._create_reverse_relationship,
                "ttl": True,
            },
            {
                "name": "Relationship.objects.populate_list_caches()",
                "keys": [
                    key(Relationship.objects, "get_for_model_source", model=location, hidden=None, listing=True),
                    key(Relationship.objects, "get_for_model_destination", model=location, hidden=None, listing=True),
                ],
                "read": Relationship.objects.populate_list_caches,
                "write": None,
                "ttl": True,
            },
            {
                "name": "GitRepository.objects.get_for_provided_contents()",
                "keys": [
                    key(
                        GitRepository.objects,
                        "get_for_provided_contents",
                        provided_contents_type="extras.configcontext",
                    )
                ],
                "read": lambda: pks(GitRepository.objects.get_for_provided_contents("extras.configcontext")),
                "write": self._create_git_repository,
                "ttl": True,
            },
            {
                "name": "MinMaxValidationRule.objects.get_for_model()",
                "keys": [key(MinMaxValidationRule.objects, "get_for_model", content_type="dcim.device")],
                "read": lambda: pks(MinMaxValidationRule.objects.get_for_model("dcim.device")),
                "write": self._create_validation_rule,
                "ttl": True,
            },
            {
                "name": "MinMaxValidationRule.objects.get_enabled_for_model()",
                "keys": [key(MinMaxValidationRule.objects, "get_enabled_for_model", content_type="dcim.device")],
                "read": lambda: pks(MinMaxValidationRule.objects.get_enabled_for_model("dcim.device")),
                "write": self._create_validation_rule,
                "ttl": True,
            },
            {
                "name": "TreeManager.max_depth",
                "keys": [TenantGroup.objects.max_depth_cache_key],
                "read": lambda: TenantGroup.objects.max_depth,
                "write": self._deepen_tenant_group_tree,
                "ttl": True,
            },
            {
                "name": "OpenAPI schema cache epoch",
                "keys": ["openapi_schema_cache_epoch"],
                "read": self._read_openapi_schema_epoch_id,
                "write": self._create_custom_field,
                "ttl": True,
            },
            {
                # Bounded by the default `CACHES` timeout instead, since it is a per-instance cache.
                "name": "TreeModel.cacheable_descendants_pks()",
                "keys": [
                    key(self.tenant_group, "cacheable_descendants_pks", restrict_to_user=None, include_self=False)
                ],
                "read": lambda: set(self.tenant_group.cacheable_descendants_pks()),
                "write": self._create_tenant_group_child,
                "ttl": False,
            },
        ]

    def test_stale_entries_cached_during_a_change_are_discarded_on_commit(self):
        for case in self.get_cases():
            if case["write"] is None:
                continue
            with self.subTest(case["name"]):
                value_before_change = case["read"]()
                stale_entries = {cache_key: cache.get(cache_key) for cache_key in case["keys"]}
                self.assertNotIn(None, stale_entries.values(), "read() did not populate the expected cache keys")

                with self.captureOnCommitCallbacks(execute=True):
                    case["write"]()
                    # A concurrent request that read the database before this transaction commits re-caches old data.
                    cache.set_many(stale_entries)
                    self.assertEqual(case["read"](), value_before_change)

                self.assertNotEqual(case["read"](), value_before_change)

    def test_openapi_schema_entries_cached_during_a_change_are_discarded_on_commit(self):
        schema_cache_key = f"openapi_schema_cache_v1_{settings.VERSION}"
        self.addCleanup(cache.delete, schema_cache_key)

        with self.captureOnCommitCallbacks(execute=True):
            self._create_custom_field()
            # A concurrent request that rendered the schema before this transaction commits re-caches the old schema.
            cache.set(schema_cache_key, "stale schema")

        self.assertIsNone(cache.get(schema_cache_key))

    # The cached OpenAPI schema and its ETag

    def _get_openapi_schema(self, accept="application/json", if_none_match=None):
        headers = {"HTTP_ACCEPT": accept}
        if if_none_match is not None:
            headers["HTTP_IF_NONE_MATCH"] = if_none_match
        return self.client.get(reverse("schema"), **headers)

    def _invalidate_openapi_schema(self):
        """Save a custom field, which makes the OpenAPI invalidation signal delete the cached schema."""
        with self.captureOnCommitCallbacks(execute=True):
            self._create_custom_field()

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_etag_is_the_digest_of_the_served_document(self, get_schema):
        """The ETag is the SHA-256 of the response body, so it does not depend on the process that answers."""
        get_schema.return_value = {"info": {"title": "Original schema"}}

        for accept, schema_format in (("application/json", "json"), ("application/yaml", "yaml")):
            with self.subTest(format=schema_format):
                response = self._get_openapi_schema(accept)
                self.assertEqual(response.status_code, 200)
                digest = hashlib.sha256(response.content).hexdigest()
                self.assertEqual(response["ETag"], f'W/"{digest}-{schema_format}"')

        # The schema was generated once and served in both formats.
        get_schema.assert_called_once()

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_matching_etag_gets_304_without_reading_the_schema(self, get_schema):
        """
        A request with a matching ETag gets 304.

        The view answers it from the small cache entries, without reading the schema.
        """
        schema = {"info": {"title": "Original schema"}}
        get_schema.return_value = schema
        initial = self._get_openapi_schema()
        self.assertEqual(initial.status_code, 200)
        schema_key = next(key for key in cache.keys("openapi_schema_cache_*") if cache.get(key) == schema)

        with patch.object(cache, "get", wraps=cache.get) as get_cached_value:
            revalidated = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(revalidated.status_code, 304)
        self.assertEqual(revalidated.content, b"")
        self.assertEqual(revalidated["ETag"], initial["ETag"])
        schema_reads = [
            call for call in get_cached_value.call_args_list if call.args[0].startswith("openapi_schema_cache_")
        ]
        self.assertTrue(schema_reads)
        self.assertNotIn(schema_key, [call.args[0] for call in schema_reads])
        get_schema.assert_called_once()

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_if_none_match_is_compared_weakly(self, get_schema):
        """`If-None-Match` matches the ETag with or without the `W/` prefix, inside a list, and as `*`."""
        get_schema.return_value = {"info": {"title": "Original schema"}}
        etag = self._get_openapi_schema()["ETag"]

        matching = {
            "weak": etag,
            "strong": etag.removeprefix("W/"),
            "list": f'"unrelated", {etag}',
            "any": "*",
        }
        for name, if_none_match in matching.items():
            with self.subTest(name):
                response = self._get_openapi_schema(if_none_match=if_none_match)
                self.assertEqual(response.status_code, 304)
                self.assertEqual(response["ETag"], etag)

        other = self._get_openapi_schema(if_none_match='"unrelated"')
        self.assertEqual(other.status_code, 200)
        self.assertEqual(other["ETag"], etag)

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_etag_of_one_format_does_not_match_another(self, get_schema):
        """The ETag of the JSON document does not match the YAML document, which has its own ETag."""
        get_schema.return_value = {"info": {"title": "Original schema"}}
        json_etag = self._get_openapi_schema("application/json")["ETag"]

        yaml_response = self._get_openapi_schema("application/yaml", if_none_match=json_etag)

        self.assertEqual(yaml_response.status_code, 200)
        self.assertNotEqual(yaml_response["ETag"], json_etag)
        get_schema.assert_called_once()

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_etag_follows_the_yaml_document_when_the_json_document_is_identical(self, get_schema):
        """
        The ETag of a YAML response is computed from the YAML document.

        Two schemas that are equal in JSON and differ in YAML therefore get different YAML ETags.
        """
        schemas = [{"default": Decimal("9007199254740992")}, {"default": Decimal("9007199254740993")}]
        # These two numbers are written the same way in JSON and differently in YAML.
        json_renderer = OpenApiJsonRenderer()
        self.assertEqual(json_renderer.render(schemas[0]), json_renderer.render(schemas[1]))
        get_schema.side_effect = schemas
        initial = self._get_openapi_schema("application/yaml")
        self.assertEqual(initial.status_code, 200)
        self._invalidate_openapi_schema()

        refreshed = self._get_openapi_schema("application/yaml", if_none_match=initial["ETag"])

        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(refreshed.content, initial.content)
        self.assertNotEqual(refreshed["ETag"], initial["ETag"])

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_etag_of_a_replaced_schema_gets_the_new_document(self, get_schema):
        """After the schema changes and is invalidated, the old ETag gets 200 with the new document and a new ETag."""
        original_schema = {"info": {"title": "Original schema"}}
        updated_schema = {"info": {"title": "Updated schema"}}
        get_schema.side_effect = [original_schema, updated_schema]
        initial = self._get_openapi_schema()
        self.assertEqual(initial.json(), original_schema)
        self._invalidate_openapi_schema()

        refreshed = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(refreshed.status_code, 200, "A stale ETag must not be answered with 304.")
        self.assertEqual(refreshed.json(), updated_schema)
        self.assertNotEqual(refreshed["ETag"], initial["ETag"])

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_etag_survives_an_invalidation_that_leaves_the_schema_unchanged(self, get_schema):
        """A schema that is generated again with the same content keeps its ETag, so clients keep their copy."""
        schema = {"info": {"title": "Original schema"}}
        # The second generation returns an equal schema in a new object.
        get_schema.side_effect = [schema, copy.deepcopy(schema)]
        initial = self._get_openapi_schema()
        self._invalidate_openapi_schema()

        revalidated = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(get_schema.call_count, 2, "The invalidation should have caused a regeneration.")
        self.assertEqual(revalidated.status_code, 304)
        self.assertEqual(revalidated["ETag"], initial["ETag"])

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_schema_stays_cached_until_the_cache_is_cleared(self, get_schema):
        """
        The cached schema is served until it is deleted, even when a new generation would return a different one.

        Changing a setting or installing an App does not replace the cached schema. The new schema is served only
        after the cache is cleared: `nautobot-server clear_cache` does that, and `post_upgrade` runs it. The exceptions
        are a new Nautobot version and a new value of `REST_API_MAX_DEPTH`, which each select a separate cached schema.
        """
        original_schema = {"info": {"title": "Original schema"}}
        updated_schema = {"info": {"title": "Updated schema"}}
        get_schema.side_effect = [original_schema, updated_schema]
        initial = self._get_openapi_schema()

        reused = self._get_openapi_schema()
        self.assertEqual(reused.json(), original_schema)
        self.assertEqual(reused["ETag"], initial["ETag"])
        self.assertEqual(self._get_openapi_schema(if_none_match=initial["ETag"]).status_code, 304)
        get_schema.assert_called_once()

        cache.clear()  # What `nautobot-server clear_cache` does.
        refreshed = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json(), updated_schema)
        self.assertNotEqual(refreshed["ETag"], initial["ETag"])

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_schema_is_cached_for_each_rest_api_max_depth(self, get_schema):
        """
        `REST_API_MAX_DEPTH` appears in the schema, so each value of it has its own cached schema.

        After the value changes, the schema is generated again and the old ETag no longer matches.
        """
        original_schema = {"info": {"title": "Original schema"}}
        updated_schema = {"info": {"title": "Updated schema"}}
        get_schema.side_effect = [original_schema, updated_schema]
        with override_config(REST_API_MAX_DEPTH=2):
            initial = self._get_openapi_schema()
        self.assertEqual(initial.json(), original_schema)

        with override_config(REST_API_MAX_DEPTH=3):
            refreshed = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json(), updated_schema)
        self.assertNotEqual(refreshed["ETag"], initial["ETag"])

        # The schema for the first value is still cached. With that value back, the first ETag matches again.
        with override_config(REST_API_MAX_DEPTH=2):
            restored = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(restored.status_code, 304)
        self.assertEqual(get_schema.call_count, 2)

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_rebuild_started_before_invalidation_cannot_restore_the_old_schema(self, get_schema):
        """
        A request that is still generating the schema when an invalidation happens returns that schema once.

        The schema does not become the cached one: the next request gets a newly generated schema.
        """
        original_schema = {"info": {"title": "Original schema"}}
        updated_schema = {"info": {"title": "Updated schema"}}

        def invalidate_during_rebuild(**kwargs):
            # The schema is invalidated while this request is still generating the old one.
            self._invalidate_openapi_schema()
            get_schema.side_effect = None
            get_schema.return_value = updated_schema
            return original_schema

        get_schema.side_effect = invalidate_during_rebuild
        initial = self._get_openapi_schema()
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), original_schema)

        refreshed = self._get_openapi_schema(if_none_match=initial["ETag"])

        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json(), updated_schema)
        self.assertNotEqual(refreshed["ETag"], initial["ETag"])

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_request_that_loses_the_race_to_start_an_epoch_uses_the_winning_epoch(self, get_schema):
        """
        Two requests can find no epoch at the same time, and only one of them can start it.

        The request whose `cache.add` fails uses the epoch that the other request started.
        """
        get_schema.return_value = {"info": {"title": "Original schema"}}
        epoch_key = "openapi_schema_cache_epoch"
        add_to_cache = cache.add

        def lose_the_race(key, value, **kwargs):
            if key != epoch_key:
                return add_to_cache(key, value, **kwargs)
            # Another request starts the epoch after this request looked for it and before its `add`.
            cache.set(epoch_key, "epoch id of the other request", timeout=None)
            return False

        with patch.object(cache, "add", side_effect=lose_the_race):
            initial = self._get_openapi_schema()

        self.assertEqual(initial.status_code, 200)
        self.assertEqual(cache.get(epoch_key), "epoch id of the other request")
        # The schema was cached under that epoch, so the next request is answered from it.
        revalidated = self._get_openapi_schema(if_none_match=initial["ETag"])
        self.assertEqual(revalidated.status_code, 304)
        get_schema.assert_called_once()

    @patch.object(NautobotSpectacularAPIView.generator_class, "get_schema")
    def test_openapi_request_that_finds_the_winning_epoch_ended_is_served_uncached(self, get_schema):
        """
        A request whose `cache.add` fails can find that an invalidation has already ended the new epoch.

        It then returns a schema without an ETag and caches nothing.
        """
        schema = {"info": {"title": "Original schema"}}
        get_schema.return_value = schema
        epoch_key = "openapi_schema_cache_epoch"
        add_to_cache = cache.add

        def lose_the_race_to_an_ended_epoch(key, value, **kwargs):
            # The `add` fails, and the id of the epoch is gone when this request reads it again.
            return False if key == epoch_key else add_to_cache(key, value, **kwargs)

        with patch.object(cache, "add", side_effect=lose_the_race_to_an_ended_epoch):
            response = self._get_openapi_schema()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), schema)
        self.assertFalse(response.has_header("ETag"))
        self.assertEqual(cache.keys("openapi_schema_cache_*"), [])
        # The next request starts an epoch and caches the schema as usual.
        cached = self._get_openapi_schema()
        self.assertTrue(cached.has_header("ETag"))
        self.assertEqual(get_schema.call_count, 2)

    def test_expiry_follows_persistent_cache_timeout(self):
        for case in self.get_cases():
            if not case["ttl"]:
                continue
            with self.subTest(case["name"], timeout=None):
                cache.delete_many(case["keys"])
                case["read"]()
                for cache_key in case["keys"]:
                    self.assertIsNone(cache.ttl(cache_key), cache_key)

            with self.subTest(case["name"], timeout=60), override_settings(PERSISTENT_CACHE_TIMEOUT=60):
                cache.delete_many(case["keys"])
                case["read"]()
                for cache_key in case["keys"]:
                    self.assertGreater(cache.ttl(cache_key), 0, cache_key)
                    self.assertLessEqual(cache.ttl(cache_key), 60, cache_key)
