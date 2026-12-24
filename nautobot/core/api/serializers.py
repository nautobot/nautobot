import contextlib
import logging
import uuid

from django.contrib.contenttypes.fields import GenericForeignKey, GenericRel
from django.core.exceptions import (
    FieldDoesNotExist,
    ObjectDoesNotExist,
    ValidationError as DjangoValidationError,
)
from django.db import models
from django.db.models.constants import LOOKUP_SEP
from django.db.models.fields.related_descriptors import ManyToManyDescriptor, ReverseManyToOneDescriptor
from django.db.models.functions import Cast
from django.urls import NoReverseMatch
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field, PolymorphicProxySerializer as _PolymorphicProxySerializer
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.fields import CreateOnlyDefault
from rest_framework.reverse import reverse
from rest_framework.serializers import SerializerMethodField
from rest_framework.utils.model_meta import _get_to_field, RelationInfo

from nautobot.core import constants
from nautobot.core.api.fields import LaxURLField, NautobotHyperlinkedRelatedField, ObjectTypeField
from nautobot.core.api.import_export import natural_key_lookups_for, nest_flat_dict
from nautobot.core.api.utils import (
    dict_to_filter_params,
    get_brief_representation,
    get_request_with_user,
    nested_serializer_factory,
    resolve_related_object,
    user_can_view_object,
)
from nautobot.core.models.fields import LaxURLField as LaxURLModelField
from nautobot.core.models.managers import TagsManager
from nautobot.core.models.querysets import LookupNotPermitted, restrict_queryset, restrict_related_lookups
from nautobot.core.models.utils import construct_composite_key, construct_natural_slug
from nautobot.core.settings_funcs import is_truthy
from nautobot.core.utils.deprecation import method_deprecated
from nautobot.core.utils.lookup import get_route_for_model
from nautobot.core.utils.requests import normalize_querydict
from nautobot.extras.api.customfields import CustomFieldDefaultValues, CustomFieldsDataField
from nautobot.extras.api.relationships import RelationshipsDataField
from nautobot.extras.choices import RelationshipSideChoices
from nautobot.extras.models import RelationshipAssociation, Tag
from nautobot.ipam.fields import VarbinaryIPField

logger = logging.getLogger(__name__)

# Maximum natural-key lookup paths to include in a single CSV-export annotate+values query.
# This is a workaround for the fact that MySQL caps a single statement to no more than 61 joined tables,
# which is a limit we can easily hit when annotating related objects involving a model like Device
# (whose natural key can be arbitrarily long depending on the Location tree depth).
# See also: https://github.com/nautobot/nautobot/issues/8454
CSV_NATURAL_KEY_QUERY_CHUNK = 20


def _get_meta_field_names(cls, attribute):
    """
    Return the field names that the `Meta` of `cls` and of each of its base classes declares in `attribute`.

    The names are collected from the `Meta` of each class in `cls.__mro__` in reverse order, so the names of a base
    class come before the names of its subclasses. Each class adds only the names that its own `Meta` declares, not
    the names that it inherits. If more than one class declares a name, the name appears only once, at the position
    where the class nearest to `cls` in the MRO adds it.
    """
    names = []
    for klass in reversed(cls.__mro__):
        meta = vars(klass).get("Meta")
        for name in vars(meta).get(attribute, ()) if meta is not None else ():
            if name in names:
                names.remove(name)
            names.append(name)
    return tuple(names)


class OptInFieldsMixin:
    """
    Serializer mixin that adjusts its fields based on the `include` and `exclude_m2m` query parameters in a request.

    The serializer's `Meta.opt_in_fields` lists the fields that are included only if the `include` query parameter
    lists them. A subclass's `Meta` lists only the subclass's own opt-in fields. When the class is defined, the opt-in
    fields of its base classes (including mixins) are combined with them, and the result is stored in
    `_resolved_opt_in_fields`.
    The serializer's `Meta.default_m2m_fields` extends the global `DEFAULT_M2M_FIELDS` set
    (which always includes `tags`, `content_types`, `object_types`) with additional ListSerializer /
    ManyRelatedField sources that should be visible when the request does not set `exclude_m2m`.
    """

    # The opt-in fields of this class and its base classes. `__init_subclass__` sets this for each subclass when the
    # subclass is defined.
    _resolved_opt_in_fields = ()

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._resolved_opt_in_fields = _get_meta_field_names(cls, "opt_in_fields")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__pruned_fields = None
        # Opt-in fields that the deprecated `BaseModelSerializer.extend_field_names(..., opt_in_only=True)` adds for
        # this instance only.
        self._instance_opt_in_fields = []

    def _include_all_m2m_by_default(self):
        """Whether an unspecified `exclude_m2m` should expose every M2M field, not just the default subset.

        False keeps this mixin's own behavior: the default subset, for performance and backwards
        compatibility. A subclass whose output has different needs overrides this to widen it.
        """
        return False

    def _readable_m2m_sources(self, sources, params):
        """Of the given M2M field `sources`, the ones that stay readable (visible) in this serializer's output.

        If explicitly specified, `exclude_m2m` (query parameter or context) wins: truthy hides
        every M2M field, falsy exposes them all. Otherwise, `self_include_all_m2m_by_default()` decides behavior.
        """
        exclude_m2m = params.get("exclude_m2m", self.context.get("exclude_m2m", None))
        if exclude_m2m is not None:  # explicitly specified, do as instructed
            return set() if is_truthy(exclude_m2m) else sources
        if self._include_all_m2m_by_default():  # subclass says keep 'em all!
            return sources
        # Default behavior - only include fields in DEFAULT_M2M_FIELDS or Meta.default_m2m_fields, omit others
        return sources & (set(constants.DEFAULT_M2M_FIELDS) | set(getattr(self.Meta, "default_m2m_fields", ())))

    @property
    def fields(self):
        """
        Dynamically adjust the dictionary of fields attributed to this serializer instance.

        - Removes all serializer fields specified in `_resolved_opt_in_fields` that aren't specified in the
          `include` query parameter. (applies to GET requests only)
        - Possibly also removes (or marks as write-only) some or all many-to-many serializer fields (in order to
          improve performance and reduce verbosity) -- see `_readable_m2m_sources`

        As an example, if the serializer specifies that `opt_in_fields = ["computed_fields"]`
        but `computed_fields` is not specified in the `?include` query parameter, `computed_fields` will be popped
        from the list of fields.
        """
        if self.__pruned_fields is None:
            fields = dict(super().fields)
            serializer_opt_in_fields = [*self._resolved_opt_in_fields, *self._instance_opt_in_fields]

            if not hasattr(self, "_context"):
                # We are being called before a request cycle
                return fields

            try:
                request = self.context["request"]
            except KeyError:
                # No available request?
                return fields

            # NOTE: drf test framework builds a request object where the query
            # parameters are found under the GET attribute.
            params = normalize_querydict(getattr(request, "query_params", getattr(request, "GET", None)))

            # opt-in fields only applies on GET requests, for other methods we support these fields regardless
            if request is None or request.method == "GET":
                try:
                    user_opt_in_fields = params.get("include", [])
                except AttributeError:
                    # include parameter was not specified
                    user_opt_in_fields = []

                # Drop any fields that are not specified in the users opt in fields
                for field in serializer_opt_in_fields:
                    if field not in user_opt_in_fields:
                        fields.pop(field, None)

            # An explicit export field selection (e.g. from ExportObjectList) restricts the field set
            # to exactly the selected heads. Applied here, after all get_field_names() customizations,
            # so that mixin-injected fields (tags, custom_fields, ...) are restricted as well.
            export_fields = self.context.get("export_fields")
            if export_fields and not getattr(self, "is_nested", False):
                selected_heads = {path.split(LOOKUP_SEP, 1)[0] for path in export_fields}
                if any(head.startswith("cf_") for head in selected_heads):
                    selected_heads.add("custom_fields")
                fields = {name: field for name, field in fields.items() if name in selected_heads}

            m2m_fields = {
                name: instance
                for name, instance in fields.items()
                if isinstance(instance, (serializers.ManyRelatedField, serializers.ListSerializer))
            }
            readable = self._readable_m2m_sources({instance.source for instance in m2m_fields.values()}, params)
            for name, instance in m2m_fields.items():
                if instance.source in readable:
                    continue
                if instance.read_only:
                    # A read-only M2M (the far side of a through table, e.g. `VRF.devices`) has no input to
                    # preserve, so drop it (instead of invalidly marking it as both read-only and write-only).
                    fields.pop(name)
                else:
                    # A writable M2M (e.g. `content_types`) must keep accepting input even when hidden from output.
                    instance.write_only = True

            self.__pruned_fields = fields

        return self.__pruned_fields


class NaturalKeyRepresentationMixin:
    """Serializer mixin holding the natural-key representation machinery.

    Relations are represented by their natural keys (rather than by URL or pk) whenever a caller needs a
    self-describing, re-importable rendering: the CSV/JSON/YAML export job, and any REST request that asks
    for `text/csv`. All of that special-case logic lives here so it stays out of the day-to-day JSON/REST
    code path: prefetching related objects' natural-key values in bulk (`_collect_natural_key_values` and
    its query-`Case` builders), flattening a single FK's natural key into `a__b__name` columns
    (`_get_natural_key_lookups_value_for_field`), and rendering M2M members by natural key
    (`_get_m2m_natural_key_values`).

    Two modes share that machinery, distinguished because CSV cannot express anything but strings:

    - `_use_natural_keys()` — represent relations by flattened natural keys. True for both modes.
    - `_is_csv_request()` — additionally coerce values to strings: `None` becomes `CSV_NULL_TYPE` and
      scalar-keyed M2M members are comma-joined. JSON/YAML skips this so it keeps real nulls and lists.

    `BaseModelSerializer` mixes this in and calls these helpers from its DRF override points
    (`__init__` priming, `get_field_names` field filtering, `to_representation`); the methods here assume
    the host serializer provides `Meta`, `context`, `instance`, `self._force_csv` and `self._for_import_export`.
    """

    natural_keys_values = None

    def _is_csv_request(self):
        """Return True if this a CSV export request"""
        if self._force_csv:
            return True
        request = self.context.get("request")
        return hasattr(request, "accepted_media_type") and "text/csv" in request.accepted_media_type

    def _use_natural_keys(self):
        """Return True if relations should be represented by flattened natural keys (CSV or JSON/YAML)."""
        return self._for_import_export or self._is_csv_request()

    def _get_fields_omitted_from_export(self):
        """Return the serializer fields that a default export (one with no "export_fields" selection) leaves out.

        This always returns an empty set when this serializer isn't being used for import/export, when it's a nested
        serializer, or when a specific set of "export_fields" (overriding the default) has been provided in the context.

        This also returns an empty set by default even when the above conditions are _not_ met; however,
        a serializer can declare `Meta.derived_fields_omitted_from_default_export` if it has fields that contain a
        writable value that can be derived from other fields and is not relevant to a default export.

        One example is the IPAddress serializer's `parent` field, which is computed from its `namespace` and `host`
        if not explicitly stated. Omitting this field from the default export is desirable because a change to the
        `namespace` (rather than an explicit change of `parent`) is the more common use case when updating an
        IPAddress via import/export.

        Returns:
            (set): Either an empty set or the set of field names in `Meta.derived_fields_omitted_from_default_export`.
        """
        omitted_fields = []
        # Are we a non-nested export serializer at all?
        if self._for_import_export and not self.is_nested:
            # Were no explicit export_fields specified, which would take precedence over the default?
            if not self.context.get("export_fields"):
                omitted_fields = getattr(self.Meta, "derived_fields_omitted_from_default_export", [])
        return set(omitted_fields)

    def _get_query_path_from_field_path(self, lookup_field):
        """Translate a serializer-field path to the equivalent ORM query path.

        By default these are identical, but if this serializer contains related-object fields that are derived in some
        way, it can declare a `Meta.related_field_query_paths` dict which provides a mapping of values to override
        the default behavior.

        One example is the IPAddress serializer's `namespace` field, which is a `property` rather than an actual
        foreign key on the IPAddress model, but corresponds to a database lookup through the model's `parent` foreign
        key.
        This serializer therefore declares `Meta.related_field_query_paths = {"namespace": "parent__namespace"}`.

        Examples:
            >>> IPAddressSerializer()._get_query_path_from_field_path("namespace__name")
            'parent__namespace__name'

        Args:
            lookup_field (str): A serializer field lookup, such as "name" or "namespace__name".

        Returns:
            (str): The equivalent ORM query path, such as "name" or "parent__namespace__name".
        """
        head, separator, rest = lookup_field.partition(LOOKUP_SEP)
        query_paths = getattr(self.Meta, "related_field_query_paths", {})
        if head in query_paths:
            return f"{query_paths[head]}{separator}{rest}"
        return lookup_field

    def _resolve_lookup_field(self, lookup_field):
        """Get the model field that a `__`-separated natural-key lookup ultimately refers to.

        Example:
            >>> self._resolve_lookup_field("device__location__name")
            <django.db.models.fields.CharField: name>
        """
        query_path = self._get_query_path_from_field_path(lookup_field)
        *field_names, lookup = query_path.split(LOOKUP_SEP)
        model = self.Meta.model
        for field_component in field_names:
            model = model._meta.get_field(field_component).remote_field.model

        return model._meta.get_field("id" if lookup == "pk" else lookup)

    def _get_lookup_field_name_and_output_field(self, lookup_field):
        """Get lookup field name and its corresponding output_field.

        Used in building this lookup Case in `_build_query_case_for_natural_key_field_lookup`.

        Example:
            >>> self._get_lookup_field_name_and_output_field("device__location__name")
            ("device__location", CharField)
            >>> self._get_lookup_field_name_and_output_field("ipaddress__parent__network")
            ("ipaddress__parent", VarbinaryIPField)
        """
        field = self._resolve_lookup_field(lookup_field)
        # VarbinaryIPField needs to be handled specially in `_build_query_case_for_natural_key_field_lookup`
        output_field = field.__class__ if field.__class__ is VarbinaryIPField else models.CharField

        query_path = self._get_query_path_from_field_path(lookup_field)
        *field_names, _lookup = query_path.split(LOOKUP_SEP)
        field_name = LOOKUP_SEP.join(field_names)
        return field_name, output_field

    def _build_query_case_for_natural_key_field_lookup(self, lookups):
        """
        Build a query using Case expressions to handle natural key field instances that do not exist.

        This function constructs a database query with Case expressions to handle natural key lookup fields
        that may have missing instances. In cases where the natural key field instance does not exist
        (i.e., is None), this function replaces it with the value 'NoObject'. This is particularly
        useful for CSV Export processes, as it allows fields with missing instances to be safely ignored.
        Such handling is essential for CSV Import processes, as attempting to import missing instances can
        lead to 'Object Not Found' errors, potentially causing the import to fail.

        Example:
            Consider a Device model with a related field 'tenant' and a 'name' attribute. In this case, the
            function can be used as follows:

            Device.objects.annotate(
                tenant__name=Case(
                    When(tenant__isnull=False, then=F("tenant__name")),
                    default="NoObject"
                )
            ).values("tenant__name")

        Explanation:
            - If `device.tenant` is None, the 'tenant__name' field is set to "NoObject".
            - If `device.tenant` is not None, the 'tenant__name' field is set to the actual tenant name.

        Args:
            lookups: List of natural key lookups
        """
        case_query = {}
        for lookup_field in lookups:
            field_name, output_field = self._get_lookup_field_name_and_output_field(lookup_field)

            # Since VarbinaryIPField cant be cast into CharField we would have to set the output_field as
            # `VarbinaryIPField`
            query_path = self._get_query_path_from_field_path(lookup_field)
            when_case = {
                f"{field_name}__isnull": False,
                "then": models.F(query_path)
                if output_field == VarbinaryIPField
                else Cast(models.F(query_path), models.CharField()),
            }
            case_query[lookup_field] = models.Case(
                models.When(**when_case),
                default=models.Value(constants.CSV_NO_OBJECT.encode("utf-8"))
                if output_field == VarbinaryIPField
                else models.Value(constants.CSV_NO_OBJECT),
                output_field=output_field(),
            )
        return case_query

    def _collect_natural_key_values(self, queryset, lookups):
        """
        Perform as many `.annotate().values()` queries as needed to prefetch related fields' natural-key values.

        Each query is limited in scope by `CSV_NATURAL_KEY_QUERY_CHUNK` to avoid exceeding MySQL's 61-table join limit.

        Returns a dict (empty if no `lookups`) of `{pk: {"pk": <uuid>, lookup1: value1, lookup2: value2, ...}}`.
        """
        natural_keys_values = {}
        if not lookups:
            return natural_keys_values

        # A UUID column is `char(32)` on MySQL but a native type on PostgreSQL, so casting it to a
        # CharField above yields the unhyphenated form on the former and the canonical one on the latter.
        # Normalize, so that a lookup such as `module__pk` reads the same on either backend and matches how
        # the object's own `id` is rendered.
        uuid_lookups = {
            lookup for lookup in lookups if isinstance(self._resolve_lookup_field(lookup), models.UUIDField)
        }

        for offset in range(0, len(lookups), CSV_NATURAL_KEY_QUERY_CHUNK):
            chunk = lookups[offset : offset + CSV_NATURAL_KEY_QUERY_CHUNK]
            case_query = self._build_query_case_for_natural_key_field_lookup(chunk)
            for item in queryset.annotate(**case_query).values(*chunk, "pk"):
                for lookup in uuid_lookups.intersection(chunk):
                    if (value := item[lookup]) != constants.CSV_NO_OBJECT:
                        item[lookup] = str(uuid.UUID(value))
                pk = item["pk"]
                if pk not in natural_keys_values:
                    natural_keys_values[pk] = {}
                natural_keys_values[pk].update(item)
        return natural_keys_values

    def _get_related_fields_natural_key_field_lookups(self):
        """Retrieve a list of field lookups for natural key fields of related models.

        This method iterates through the related fields of the Serializer model,
        retrieves the natural_key_field_lookups for each related model, and prepends the field name
        to create a list of field lookups.

        Returns:
            (list): ORM field lookups (query paths) for the natural keys of relevant related models.

        Examples:
            >>> DeviceSerializer()._get_related_fields_natural_key_field_lookups()
            [
                "parent_bay__device__name",
                "parent_bay__device__tenant__name",
                "parent_bay__device_location_name",
                ...
                "role__name",
                "tenant__name",
                "platform__name",
                "location__name",
                "location__parent__name",
                "location__parent__parent__name"
                ...
                "primary_ip4__parent__namespace__name",
                "primary_ip4__host",
                ...
            ]
        """
        model = self.Meta.model
        field_lookups = []
        export_fields = self.context.get("export_fields") if not self.is_nested else None
        selected_heads = {path.split(LOOKUP_SEP, 1)[0] for path in export_fields} if export_fields else None
        # NOTE: one-to-many fields field are ignored in csv export
        relations = [
            (field.name, field.related_model)
            for field in model._meta.get_fields()
            if field.is_relation
            and not field.many_to_many
            and not field.one_to_many
            # Ignore GenericRel since its `fk` and `content_type` would be used.
            and not isinstance(field, GenericRel)
        ]
        # Serializers can specify `Meta.related_field_query_paths` for serializer relation fields that require
        # a different ORM query path to resolve the releated model. Add those special cases to the relations list:
        relations.extend(
            (name, self._resolve_lookup_field(f"{name}__pk").model)
            for name in getattr(self.Meta, "related_field_query_paths", {})
        )
        # In some cases (see `_get_fields_omitted_from_export()`) we may want to omit some fields from the export,
        # even in the "default" case where `export_fields` is None.
        omitted_fields = self._get_fields_omitted_from_export()
        # Get each related field model's natural_key_fields and prepend field name
        for name, related_model in relations:
            if name in omitted_fields:
                # Implicitly excluded from the export
                continue
            if selected_heads is not None:
                # Explicit `export_fields` was supplied, so skip over fields that aren't included in that list.
                if name not in selected_heads:
                    continue
                # Nested paths (e.g. `device_type__manufacturer__name`) are exported as named; the relation's
                # natural key is added only if the bare relation is selected too.
                field_lookups.extend(path for path in export_fields if path.startswith(f"{name}__"))
                if name not in export_fields:
                    continue
            # A relation with no natural-key lookups (ContentType, Group) keeps its default representation.
            field_lookups.extend(f"{name}__{lookup}" for lookup in natural_key_lookups_for(related_model) or ())
        # A nested path may repeat one of the natural key's lookups.
        return list(dict.fromkeys(field_lookups))

    def _get_natural_key_lookups_value_for_field(self, field_name, natural_key_field_instance):
        """Extract natural key field lookups for a specific field name.

        Args:
            field_name (str): The field name to extract lookups for.
            natural_key_field_instance (dict): The dict containing natural key field values.

        Example:
            >>> natural_key_field_instance = Device.objects.values("tenant__name", "location__name", "location__parent__name", ...)
            >>> _get_natural_key_lookups_value_for_field("location", natural_key_field_instance)
            {
                "location__name": "Sample Location",
                "location__parent__name": "Sample Location Parent Name",
                "location__parent__parent__name": "NoObject"
                ...
            }

        """
        data = {}
        for key, value in natural_key_field_instance.items():
            if key.startswith(f"{field_name}__"):
                if isinstance(value, uuid.UUID):
                    data[key] = str(value)
                elif value == constants.VARBINARY_IP_FIELD_REPR_OF_CSV_NO_OBJECT:
                    data[key] = constants.CSV_NO_OBJECT
                elif value is None:
                    # CSV has no null; JSON/YAML does, so only CSV needs the sentinel here.
                    data[key] = constants.CSV_NULL_TYPE if self._is_csv_request() else None
                else:
                    data[key] = value
        return data

    def _get_m2m_natural_key_values(self, instance, field):
        """
        Represent a many-to-many field's members by their natural keys, for export.

        Always a list; squeezing it into one CSV cell is the renderer's job. A member with a single-valued
        natural key (e.g. a tag's name) is that scalar, otherwise it is a natural-key dict. Documents nest
        that dict's lookups (`{"manufacturer": {"name": ...}}`) as `build_document_records` does for the
        record's own relations; CSV keeps them flat (`{"manufacturer__name": ...}`), as its columns are.
        """
        members = getattr(instance, field.source or field.field_name).all()
        member_keys = []
        for member in members:
            member_model = type(member)
            try:
                member_keys.append(member_model.natural_key_args_to_kwargs(member.natural_key()))
            except (AttributeError, ValueError):
                # No well-defined natural key for this model; fall back to the primary key
                member_keys.append({"id": str(member.pk)})
        if member_keys and all(len(member_key) == 1 for member_key in member_keys):
            return [str(next(iter(member_key.values()))) for member_key in member_keys]
        if self._is_csv_request():
            return member_keys
        return [nest_flat_dict(member_key) for member_key in member_keys]


class BaseModelSerializer(OptInFieldsMixin, NaturalKeyRepresentationMixin, serializers.HyperlinkedModelSerializer):
    """
    This base serializer implements common fields and logic for all ModelSerializers.

    Namely, it:

    - defines the `display` field which exposes a human friendly value for the given object.
    - ensures that `id` field is always present on the serializer as well.
    - ensures that `created` and `last_updated` fields are always present if applicable to this model and serializer.
    - ensures that `object_type` field is always present on the serializer which represents the content-type of this
      serializer's associated model (e.g. "dcim.device"). This is required as the OpenAPI schema, using the
      PolymorphicProxySerializer class defined below, relies upon this field as a way to identify to the client
      which of several possible serializers are in use for a given attribute.
    - supports `?depth` query parameter. It is passed in as `nested_depth` to the `build_nested_field()` function
      to enable the dynamic generation of nested serializers.
    - adds the fields that `Meta.additional_fields` lists after the fields that `Meta.fields` selects, or moves them
      there if `Meta.fields` already selects them. Use it for fields that `"__all__"` does not select, such as a
      reverse relation. A subclass's `Meta` lists only the subclass's own additional fields. When the class is
      defined, the additional fields of its base classes (including mixins) are placed before them, and the result
      is stored in `_resolved_additional_fields`.
    """

    # The additional fields of this class and its base classes. `__init_subclass__` sets this for each subclass when
    # the subclass is defined.
    _resolved_additional_fields = ()

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._resolved_additional_fields = _get_meta_field_names(cls, "additional_fields")

    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        LaxURLModelField: LaxURLField,
    }

    serializer_related_field = NautobotHyperlinkedRelatedField

    id = serializers.UUIDField(read_only=False, default=serializers.CreateOnlyDefault(uuid.uuid4))
    display = serializers.SerializerMethodField(read_only=True, help_text="Human friendly display value")
    object_type = ObjectTypeField()
    # composite_key = serializers.SerializerMethodField()  # TODO: Revisit if we reintroduce composite keys
    natural_slug = serializers.SerializerMethodField()

    def __init__(self, *args, force_csv=False, for_import_export=False, **kwargs):
        """
        Instantiate a BaseModelSerializer.

        The two kwargs below are independent; the `ExportObjectList` job sets both for CSV and only
        `for_import_export` for the JSON/YAML documents.

        The force_csv kwarg allows you to force _is_csv_request() to evaluate True without passing a Request object,
        which is necessary to be able to export appropriately structured CSV from a Job that doesn't have a Request.
        Because CSV can only carry strings, it also selects the coercions the documents skip (`None` becomes
        `CSV_NULL_TYPE`, scalar-keyed M2M members are comma-joined).

        The for_import_export kwarg marks this as the import/export file representation rather than a REST
        response, which is what makes every M2M field visible (see `_include_all_m2m_by_default()`) rather than
        just the default subset a REST response carries.
        """
        self._force_csv = force_csv
        self._for_import_export = for_import_export

        super().__init__(*args, **kwargs)
        # A root serializer takes its depth from its context. The depth is stored on a `Meta` subclass that is created
        # for this instance, where DRF and `get_nested_serializer_depth()` read it. It is never stored on the class's
        # own `Meta`, because every serializer of the same class uses that `Meta`, and each one can have a different
        # depth. (`nested_serializer_factory()` creates the class of a nested serializer with its depth already set.)
        if not self.is_nested:
            self.Meta = type("Meta", (type(self).Meta,), {"depth": self.context.get("depth", 0)})  # pylint: disable=no-member

        # Check if this is a natural-key export (CSV or JSON/YAML);
        if self._use_natural_keys() and self.instance:
            # Retrieve the natural key values of related fields in an optimized way.
            all_related_fields_natural_key_lookups = self._get_related_fields_natural_key_field_lookups()
            if isinstance(self.instance, models.QuerySet):
                queryset = self.instance
            else:
                # We would only need to run one additional query, making this a more efficient method of
                # obtaining all the natural key values for this instance;
                queryset = self.Meta.model.objects.filter(pk=self.instance.pk)
            self.natural_keys_values = self._collect_natural_key_values(
                queryset, all_related_fields_natural_key_lookups
            )

    def _include_all_m2m_by_default(self):
        """Widen `OptInFieldsMixin`'s default: an export file must carry every M2M field to be re-importable."""
        return self._for_import_export

    @property
    def is_nested(self):
        """Return whether this is a nested serializer."""
        return getattr(self.Meta, "is_nested", False)

    def translate_import_match_field_and_value_to_database_lookup(self, field_name, value):
        """For a given field and value, get the queryset filter that import can use to find a matching, existing record.

        By default, this method passes the field's source to `self._get_query_path_from_field_path()`, which replaces it
        with the database lookup that the serializer maps it to in `Meta.related_field_query_paths`, if there is one.
        The result is used as the filter lookup, which is sufficient in most cases:

            >>> IPAddressSerializer().translate_import_match_field_and_value_to_database_lookup("description", "Hello world")
            {'description': 'Hello world'}

        Because `IPAddressSerializer.Meta.related_field_query_paths = {"namespace": "parent__namespace"}`:

            >>> IPAddressSerializer().translate_import_match_field_and_value_to_database_lookup("namespace", global_namespace)
            {'parent__namespace': <Namespace: Global>}

        Override this method when the *value* needs to be transformed somehow to satisfy the queryset filter.
        One example override is in the IPAddress serializer, which is often given an `address` value as a match field,
        but ideally wants to match existing IPAddress records by the `host` portion alone. Thus, it overrides this
        method to behave as follows for this special case:

            >>> IPAddressSerializer().translate_import_match_field_and_value_to_database_lookup("address", netaddr.IPNetwork("10.0.0.1/24"))
            {'host': netaddr.IPAddress('10.0.0.1')}

        Important: any override *must* safely handle the possibility that `value` may be `None`, because this method
        is called with `None` when validating match fields, including when determining a model's default match fields
        during export and import.

        Args:
            field_name (str): The name of a match field of this serializer.
            value (Any): The record's value for the field, as returned by the field's `to_internal_value()`, or None.

        Returns:
            (dict): Filter parameter(s) and corresponding value(s) to filter the model's queryset on.
        """
        field_path = self.fields[field_name].source.replace(".", LOOKUP_SEP)
        query_path = self._get_query_path_from_field_path(field_path)
        return {query_path: value}

    @extend_schema_field(serializers.CharField)
    def get_display(self, instance):
        """
        Return either the `display` property of the instance or `str(instance)`
        """
        return getattr(instance, "display", str(instance))

    # TODO(jathan): Rip out composite key after natural key fields for import/export work has been
    # completed (See: https://github.com/nautobot/nautobot/issues/4367)
    @extend_schema_field(
        {
            "type": "string",
            "example": constants.COMPOSITE_KEY_SEPARATOR.join(["attribute1", "attribute2"]),
        }
    )
    def get_composite_key(self, instance):
        try:
            return getattr(instance, "composite_key", construct_composite_key(instance.natural_key()))
        except (AttributeError, NotImplementedError):
            return "unknown"

    @extend_schema_field(
        {
            "type": "string",
            "example": constants.NATURAL_SLUG_SEPARATOR.join(["attribute1", "attribute2"]),
        }
    )
    def get_natural_slug(self, instance):
        try:
            return getattr(instance, "natural_slug", construct_natural_slug(instance.natural_key(), pk=instance.pk))
        except (AttributeError, NotImplementedError):
            return "unknown"

    @staticmethod
    def _move_field_name(fields, field_name, at_start=False):
        """Move `field_name` to the start or the end of the list `fields`, adding it if `fields` does not contain it."""
        if field_name in fields:
            fields.remove(field_name)
        if at_start:
            fields.insert(0, field_name)
        else:
            fields.append(field_name)
        return fields

    @method_deprecated(
        "List the field in the serializer's `Meta.additional_fields` instead, "
        "and also in its `Meta.opt_in_fields` if it is opt-in."
    )
    def extend_field_names(self, fields, field_name, at_start=False, opt_in_only=False):
        """
        Prepend or append the given field_name to `fields`, and optionally make it an opt-in field of this serializer.

        Deprecated: list the field in `Meta.additional_fields`, and in `Meta.opt_in_fields` if it is opt-in.
        """
        self._move_field_name(fields, field_name, at_start=at_start)
        if opt_in_only and field_name not in self._instance_opt_in_fields:
            self._instance_opt_in_fields.append(field_name)
        return fields

    def get_field_names(self, declared_fields, info):
        """
        Override get_field_names() to add some custom logic.

        Assuming that we follow the pattern where `fields = "__all__" for the vast majority of serializers in Nautobot,
        we do not strictly need to use this method to protect against inadvertently omitting standard fields
        like `display`, `created`, and `last_updated`. However, we continue to do as a bit of redundant safety.

        The other purpose of this method now is to manipulate the set of fields that "__all__" actually means as a
        way of *excluding* fields that we *don't* want to include by default for performance or data exposure reasons.
        """
        fields = list(super().get_field_names(declared_fields, info))  # Meta.fields could be defined as a tuple

        # Add initial fields in "reverse" order since they're each inserted at the start of the list.
        self._move_field_name(fields, "display", at_start=True)
        self._move_field_name(fields, "object_type", at_start=True)
        # Since we use HyperlinkedModelSerializer as our base class, "url" is auto-included by "__all__" but "id" isn't.
        self._move_field_name(fields, "id", at_start=True)

        # Move these fields to the end
        fields_to_include = ["created", "last_updated"]
        for field in fields_to_include:
            if hasattr(self.Meta.model, field):
                self._move_field_name(fields, field)
        for field in self._resolved_additional_fields:
            self._move_field_name(fields, field)

        def filter_field(field):
            # Eliminate all field names that start with "_" as those fields are not user-facing
            # TODO 4.0: also eliminate fields in the model's `sensitive_fields`?
            if field.startswith("_"):
                return False
            # These are expensive to look up, so we have decided not to include them on nested serializers.
            # Applies to forward M2M (`ManyToManyDescriptor`) and to reverse one-to-many accessors
            # (`ReverseManyToOneDescriptor`, e.g. `Cable.terminations`) — the latter only surfaces when
            # explicitly declared on the serializer, but it warrants the same suppression when nested.
            if self.is_nested and isinstance(
                getattr(self.Meta.model, field, None), (ManyToManyDescriptor, ReverseManyToOneDescriptor)
            ):
                return False

            # In a natural-key rendering, skip reverse-FK (one-to-many) fields. They *could* be rendered
            # like M2M members, but the relation is owned by the child's FK, so an importer has no way to
            # set them from this side: they would be export-only, and unbounded in size (a Device has
            # arbitrarily many Interfaces). Export those child models as their own content-type instead.
            with contextlib.suppress(FieldDoesNotExist):
                if self._use_natural_keys() and self.Meta.model._meta.get_field(field).one_to_many:
                    return False
            return True

        return [field for field in fields if filter_field(field)]

    def build_field(self, field_name, info, model_class, nested_depth):
        """
        Return a two tuple of (cls, kwargs) to build a serializer field with.
        """
        request = self.context.get("request")
        # Make sure that PATCH/POST/PUT method response serializers are consistent
        # with depth of 0
        if request is not None and request.method != "GET":
            nested_depth = 0
        # For tags field, DRF does not recognize the relationship between tags and the model itself (?)
        # so instead of calling build_nested_field() it will call build_property_field() which
        # makes the field impervious to the `?depth` parameter.
        # So we intercept it here to call build_nested_field()
        # which will make the tags field be rendered with TagSerializer() and respect the `depth` parameter.
        if isinstance(getattr(model_class, field_name, None), TagsManager) and nested_depth > 0:
            tags_field = getattr(model_class, field_name)
            relation_info = RelationInfo(
                model_field=tags_field,
                related_model=Tag,
                to_many=True,
                has_through_model=True,
                to_field=_get_to_field(tags_field),
                reverse=False,
            )
            return self.build_nested_field(field_name, relation_info, nested_depth)

        return super().build_field(field_name, info, model_class, nested_depth)

    def to_representation(self, instance):
        # For nested (depth > 0) serializers, downgrade related objects that the requesting user is not
        # permitted to view to their brief {id, object_type, url, display} representation rather than leaking
        # full detail. The `display` value is included (unlike a depth-0 leaf brief) since this object would
        # otherwise have been fully serialized due to `?depth`; this gives parity with the UI, where a related
        # object's display value is visible without full view permission. Root serializers are already
        # permission-filtered by restrict() and are never nested.
        if self.is_nested:
            request = self.context.get("request")
            if not user_can_view_object(request, instance):
                return get_brief_representation(instance, request, include_display=True)

        data = super().to_representation(instance)
        altered_data = {}

        if self._use_natural_keys():
            # CSV can only carry strings, so it represents a null as the CSV_NULL_TYPE sentinel; JSON/YAML
            # keep the real None. Sentinels are in-band (indistinguishable from a value that happens to
            # equal them), so they are only emitted where the format leaves no alternative.
            def scalar(value):
                return constants.CSV_NULL_TYPE if (value is None and self._is_csv_request()) else value

            omitted_fields = self._get_fields_omitted_from_export()
            for key, value in data.items():
                if key in omitted_fields:
                    continue
                field = self.fields.get(key)
                if isinstance(field, serializers.ManyRelatedField) and isinstance(
                    field.child_relation, NautobotHyperlinkedRelatedField
                ):
                    # M2M field - represent members by their natural keys.
                    # (M2M fields with other child types, e.g. ContentTypeField or SerializedPKRelatedField,
                    # keep their existing representations, which already round-trip through the parser.)
                    altered_data[key] = self._get_m2m_natural_key_values(instance, field)
                    continue
                if cleaned_natural_key_field_instance := self.natural_keys_values.get(instance.pk):
                    # FK field with natural_field_lookups
                    if natural_key_field_lookups_for_field := self._get_natural_key_lookups_value_for_field(
                        key, cleaned_natural_key_field_instance
                    ):
                        altered_data.update(natural_key_field_lookups_for_field)
                    else:
                        # Not FK field
                        altered_data[key] = scalar(value)
                else:
                    altered_data[key] = scalar(value)
        else:
            altered_data = data

        return altered_data

    def build_relational_field(self, field_name, relation_info):
        """Override DRF's default relational-field construction to be app-aware."""
        field_class, field_kwargs = super().build_relational_field(field_name, relation_info)
        if "view_name" in field_kwargs:
            field_kwargs["view_name"] = get_route_for_model(relation_info.related_model, "detail", api=True)
        return field_class, field_kwargs

    def build_property_field(self, field_name, model_class):
        """
        Create a property field for model methods and properties.
        """
        if isinstance(getattr(model_class, field_name, None), TagsManager):
            field_class = NautobotHyperlinkedRelatedField
            field_kwargs = {
                "queryset": Tag.objects.get_for_model(model_class),
                "many": True,
                "required": False,
            }

            return field_class, field_kwargs
        return super().build_property_field(field_name, model_class)

    def build_nested_field(self, field_name, relation_info, nested_depth):
        return nested_serializer_factory(relation_info, nested_depth)

    def build_url_field(self, field_name, model_class):
        """Override DRF's default 'url' field construction to be app-aware."""
        field_class, field_kwargs = super().build_url_field(field_name, model_class)
        if "view_name" in field_kwargs:
            field_kwargs["view_name"] = get_route_for_model(model_class, "detail", api=True)
        return field_class, field_kwargs


class TreeModelSerializerMixin(BaseModelSerializer):
    """Add a `tree_depth` field to non-nested model serializers based on django-tree-queries."""

    tree_depth = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_tree_depth(self, obj):
        """The `tree_depth` is not a database field, but an annotation automatically added by django-tree-queries."""
        return getattr(obj, "tree_depth", None)

    def get_field_names(self, declared_fields, info):
        """Ensure that "tree_depth" is included on root serializers only, as nested objects are not annotated."""
        fields = list(super().get_field_names(declared_fields, info))
        if self.is_nested and "tree_depth" in fields:
            fields.remove("tree_depth")
        return fields


class ValidatedModelSerializer(BaseModelSerializer):
    """
    Extends the built-in ModelSerializer to enforce calling full_clean() on a copy of the associated instance during
    validation. (DRF does not do this by default; see https://github.com/encode/django-rest-framework/issues/3144)
    """

    def validate(self, attrs):
        # Remove custom fields data and tags (if any) prior to model validation
        local_attrs = attrs.copy()
        local_attrs.pop("custom_fields", None)
        local_attrs.pop("relationships", None)
        local_attrs.pop("tags", None)

        for field in self.Meta.model._meta.get_fields():
            if isinstance(field, models.ManyToManyField):
                # Skip ManyToManyFields
                local_attrs.pop(field.name, None)
            elif isinstance(field, GenericForeignKey):
                # Only validate the GFK target if this request is actually assigning it. A partial
                # update that touches neither ct_field nor fk_field leaves the existing reference
                # untouched, and re-checking parent view permission would block legitimate edits to
                # unrelated fields.
                ct_provided = field.ct_field in local_attrs
                fk_provided = field.fk_field in local_attrs
                if not ct_provided and not fk_provided:
                    continue
                # For a partial update that changes only one side, fall back to the saved instance
                # for the unchanged side so we validate the resulting target.
                ct = local_attrs.get(field.ct_field)
                fk = local_attrs.get(field.fk_field)
                if self.instance is not None:
                    if ct is None:
                        ct = getattr(self.instance, field.ct_field, None)
                    if fk is None:
                        fk = getattr(self.instance, field.fk_field, None)
                if ct is None or fk is None:
                    # Creation with one side missing: required-field validation will flag it downstream.
                    continue
                ct_model = ct.model_class()
                if ct_model is None:
                    raise ValidationError({field.ct_field: "Invalid content-type"})
                qs = ct_model.objects
                # Layer view permission on top of the existence check when we have an authenticated
                # request; programmatic use without a request still gets the existence check.
                if request := get_request_with_user(self.context):
                    qs = restrict_queryset(qs, request.user)
                try:
                    qs.get(pk=fk)
                except ObjectDoesNotExist as e:
                    raise ValidationError({field.fk_field: "Object not found"}) from e

        # Run clean() on an instance of the model
        if self.instance is None:
            instance = self.Meta.model(**local_attrs)
        else:
            instance = self.instance
            for k, v in local_attrs.items():
                setattr(instance, k, v)
        instance.full_clean()
        return attrs


class WritableNestedSerializer(BaseModelSerializer):
    """
    Returns a nested representation of an object on read, but accepts either the nested representation or the
    primary key value on write operations.

    Note that subclasses will always have a read-only `object_type` field, which represents the content-type of this
    serializer's associated model (e.g. "dcim.device"). This is required as the OpenAPI schema, using the
    PolymorphicProxySerializer class defined below, relies upon this field as a way to identify to the client
    which of several possible nested serializers are in use for a given attribute.
    """

    def get_queryset(self):
        """The objects that may be referenced, limited to those the requesting user (if any) may view."""
        queryset = self.Meta.model.objects
        if request := get_request_with_user(self.context):
            queryset = restrict_queryset(queryset, request.user)
        return queryset

    def to_internal_value(self, data):
        if data is None:
            return None

        # Dictionary of related object attributes
        if isinstance(data, dict):
            params = dict_to_filter_params(data)

            # Make output from a WritableNestedSerializer "round-trip" capable by automatically stripping from the
            # data any serializer fields that do not correspond to a specific model field
            for field_name, field_instance in self.fields.items():
                if field_name in params and field_instance.source == "*":
                    logger.debug("Discarding non-database field %s", field_name)
                    del params[field_name]

            queryset = self.get_queryset()
            if request := get_request_with_user(self.context):
                try:
                    queryset = restrict_related_lookups(queryset, params, request)
                except LookupNotPermitted as e:
                    raise ValidationError(e.args[0]) from e
            return resolve_related_object(queryset, params)

        queryset = self.get_queryset()
        pk = None

        if isinstance(self.Meta.model._meta.pk, models.AutoField):
            # PK is an int for this model. This is usually the Group or Content-Type model
            try:
                pk = int(data)
            except (TypeError, ValueError) as err:
                raise ValidationError(
                    "Related objects must be referenced by ID or by dictionary of attributes. Received an "
                    f"unrecognized value: {data}"
                ) from err

        else:
            # We assume a type of UUIDField for all other models

            # PK of related object
            try:
                # Ensure the pk is a valid UUID
                pk = uuid.UUID(str(data))
            except (TypeError, ValueError) as err:
                raise ValidationError(
                    "Related objects must be referenced by ID or by dictionary of attributes. Received an "
                    f"unrecognized value: {data}"
                ) from err

        try:
            return queryset.get(pk=pk)
        except ObjectDoesNotExist as err:
            raise ValidationError(f"Related object not found using the provided ID: {pk}") from err


class PolymorphicProxySerializer(_PolymorphicProxySerializer):
    """
    Like the base class from drf-spectacular, this is a pseudo-serializer used to represent multiple possibilities.

    Use with `@extend_schema_field` on the method associated with a SerializerMethodField that can return one of
    several different possible nested serializers. For example:

        @extend_schema_field(
            PolymorphicProxySerializer(
                component_name="some_field",   # must be the same as the serializer field being decorated
                serializers=[
                    NestedSomeModelSerializer,
                    NestedAnotherModelSerializer,
                ],
                allow_null=True,  # optional!
            )
        )
        def get_some_field(self, obj):
            ...

    This enhances the base class with:

    1. Supports `allow_null` as an init parameter, similar to real serializers.
    """

    def __init__(self, *args, allow_null=False, **kwargs):
        """Intercept the `allow_null` parameter that's not understood by the base class."""
        super().__init__(*args, **kwargs)
        self.allow_null = allow_null


class BulkOperationSerializer(serializers.Serializer):
    """
    Representation of bulk-DELETE request for most models; also used to validate required ID field for bulk-PATCH/PUT.
    """

    id = serializers.UUIDField()


class BulkOperationIntegerIDSerializer(serializers.Serializer):
    """As BulkOperationSerializer, but for models such as users.Group that have an integer ID field."""

    id = serializers.IntegerField()


#
# GraphQL, used by the openapi doc, not by the view
#


class GraphQLAPISerializer(serializers.Serializer):
    query = serializers.CharField(required=True, help_text="GraphQL query")
    variables = serializers.JSONField(required=False, help_text="Variables in JSON Format")


class CustomFieldModelSerializerMixin(ValidatedModelSerializer):
    """
    Extends ModelSerializer to render any CustomFields and their values associated with an object.
    """

    computed_fields = SerializerMethodField(read_only=True)
    custom_fields = CustomFieldsDataField(
        source="_custom_field_data",
        default=CreateOnlyDefault(CustomFieldDefaultValues()),
    )

    class Meta:
        additional_fields = ["custom_fields", "computed_fields"]
        opt_in_fields = ["computed_fields"]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_computed_fields(self, obj):
        return obj.get_computed_fields()

    def get_field_names(self, declared_fields, info):
        """Remove "computed_fields" from nested serializers."""
        fields = list(super().get_field_names(declared_fields, info))
        # As computed fields are expensive, do not include them in nested serializers even if opted-in at the root
        if self.is_nested and "computed_fields" in fields:
            fields.remove("computed_fields")
        return fields


class RelationshipModelSerializerMixin(ValidatedModelSerializer):
    """Extend ValidatedModelSerializer with a `relationships` field."""

    # TODO # 3024 need to change this as well to show just pks in depth=0
    relationships = RelationshipsDataField(required=False, source="*")

    class Meta:
        additional_fields = ["relationships"]
        opt_in_fields = ["relationships"]

    def create(self, validated_data):
        relationships_data = validated_data.pop("relationships", {})
        required_relationships_errors = self.Meta().model.required_related_objects_errors(
            output_for="api", initial_data=relationships_data
        )
        if required_relationships_errors:
            raise ValidationError({"relationships": required_relationships_errors})
        instance = super().create(validated_data)
        if relationships_data:
            try:
                self._save_relationships(instance, relationships_data)
            except DjangoValidationError as error:
                raise ValidationError({"relationships": error.messages}) from error
        return instance

    def update(self, instance, validated_data):
        request = self.context.get("request")
        relationships_key_specified = "relationships" in getattr(request, "data", {})
        relationships_data = validated_data.pop("relationships", {})
        required_relationships_errors = self.Meta().model.required_related_objects_errors(
            output_for="api",
            initial_data=relationships_data,
            relationships_key_specified=relationships_key_specified,
            instance=instance,
        )
        if required_relationships_errors:
            raise ValidationError({"relationships": required_relationships_errors})

        instance = super().update(instance, validated_data)
        if relationships_data:
            try:
                self._save_relationships(instance, relationships_data)
            except DjangoValidationError as error:
                raise ValidationError({"relationships": error.messages}) from error
        return instance

    def _save_relationships(self, instance, relationships):
        """Create/update RelationshipAssociations corresponding to a model instance."""
        # relationships has already passed RelationshipsDataField.to_internal_value(), so we can skip some try/excepts
        logger.debug("_save_relationships: %s : %s", instance, relationships)
        for relationship, relationship_data in relationships.items():
            for other_side in ["source", "destination", "peer"]:
                if other_side not in relationship_data:
                    continue

                other_type = getattr(relationship, f"{other_side}_type")
                other_side_model = other_type.model_class()

                expected_objects_data = relationship_data[other_side]
                expected_objects = [
                    other_side_model.objects.get(**object_data) for object_data in expected_objects_data
                ]

                this_side = RelationshipSideChoices.OPPOSITE[other_side]

                if this_side != RelationshipSideChoices.SIDE_PEER:
                    existing_associations = relationship.relationship_associations.filter(
                        **{f"{this_side}_id": instance.pk}
                    )
                    existing_objects = [assoc.get_peer(instance) for assoc in existing_associations]
                else:
                    existing_associations_1 = relationship.relationship_associations.filter(source_id=instance.pk)
                    existing_objects_1 = [assoc.get_peer(instance) for assoc in existing_associations_1]
                    existing_associations_2 = relationship.relationship_associations.filter(destination_id=instance.pk)
                    existing_objects_2 = [assoc.get_peer(instance) for assoc in existing_associations_2]
                    existing_associations = list(existing_associations_1) + list(existing_associations_2)
                    existing_objects = existing_objects_1 + existing_objects_2

                add_objects = []
                remove_assocs = []

                for obj, assoc in zip(existing_objects, existing_associations, strict=True):
                    if obj not in expected_objects:
                        remove_assocs.append(assoc)
                for obj in expected_objects:
                    if obj not in existing_objects:
                        add_objects.append(obj)

                for add_object in add_objects:
                    if "request" in self.context and not self.context["request"].user.has_perm(
                        "extras.add_relationshipassociation"
                    ):
                        raise PermissionDenied("This user does not have permission to create RelationshipAssociations.")
                    if other_side != RelationshipSideChoices.SIDE_SOURCE:
                        assoc = RelationshipAssociation(
                            relationship=relationship,
                            source_type=relationship.source_type,
                            source_id=instance.id,
                            destination_type=relationship.destination_type,
                            destination_id=add_object.id,
                        )
                    else:
                        assoc = RelationshipAssociation(
                            relationship=relationship,
                            source_type=relationship.source_type,
                            source_id=add_object.id,
                            destination_type=relationship.destination_type,
                            destination_id=instance.id,
                        )
                    assoc.validated_save()  # enforce relationship filter logic, etc.
                    logger.debug("Created %s", assoc)

                for remove_assoc in remove_assocs:
                    if "request" in self.context and not self.context["request"].user.has_perm(
                        "extras.delete_relationshipassociation"
                    ):
                        raise PermissionDenied("This user does not have permission to delete RelationshipAssociations.")
                    logger.debug("Deleting %s", remove_assoc)
                    remove_assoc.delete()

    def get_field_names(self, declared_fields, info):
        """Remove "relationships" from nested serializers."""
        fields = list(super().get_field_names(declared_fields, info))
        # As relationships are expensive, do not include them on nested serializers even if opted in.
        if self.is_nested and "relationships" in fields:
            fields.remove("relationships")
        return fields


class NotesSerializerMixin(BaseModelSerializer):
    """Extend Serializer with a `notes` field."""

    notes_url = serializers.SerializerMethodField()

    class Meta:
        additional_fields = ["notes_url"]

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # "notes_url" is moved to the end only if the model has notes. Otherwise it stays where `Meta.fields` puts it.
        model = getattr(getattr(cls, "Meta", None), "model", None)
        if model is not None and not hasattr(model, "notes"):
            cls._resolved_additional_fields = tuple(
                name for name in cls._resolved_additional_fields if name != "notes_url"
            )

    @extend_schema_field(serializers.URLField())
    def get_notes_url(self, instance):
        try:
            notes_url = get_route_for_model(instance, "notes", api=True)
            return reverse(notes_url, args=[instance.id], request=self.context["request"])
        except NoReverseMatch:
            model_name = type(instance).__name__
            logger.warning(
                (
                    f"Notes feature is not available for model {model_name}. "
                    "Please make sure to: "
                    f"1. Include NotesMixin from nautobot.extras.model.mixins in the {model_name} class definition "
                    f"2. Include NotesViewSetMixin from nautobot.extras.api.views in the {model_name}ViewSet "
                    "before including NotesSerializerMixin in the model serializer"
                )
            )

            return None


class NautobotModelSerializer(
    RelationshipModelSerializerMixin, CustomFieldModelSerializerMixin, NotesSerializerMixin, ValidatedModelSerializer
):
    """Base class to use for serializers based on OrganizationalModel or PrimaryModel.

    Can also be used for models derived from BaseModel, so long as they support custom fields, notes, and relationships.
    """


#
# Tools
#


class RenderJinjaSerializer(serializers.Serializer):  # pylint: disable=abstract-method
    """Serializer for RenderJinjaView."""

    template_code = serializers.CharField(required=True)
    context = serializers.DictField(default=dict)
    rendered_template = serializers.CharField(read_only=True)
    rendered_template_lines = serializers.ListField(read_only=True, child=serializers.CharField())


class StatsSerializer(serializers.Serializer):
    """Serializer for rendering linkable statistics, e.g. related object counts for a Location."""

    title = serializers.CharField()
    count = serializers.IntegerField()
    ui_url = serializers.URLField()
    api_url = serializers.URLField()
