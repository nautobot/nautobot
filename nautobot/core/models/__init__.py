import logging
import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.urls import NoReverseMatch, reverse
from django.utils.encoding import is_protected_type
from django.utils.functional import classproperty

from nautobot.core.models.managers import BaseManager
from nautobot.core.models.querysets import (
    ClusterToClustersQuerySetMixin,
    CompositeKeyQuerySetMixin,
    LocationToLocationsQuerySetMixin,
    RestrictedQuerySet,
    SensitiveFieldsQuerySetMixin,
)
from nautobot.core.models.sensitive_fields import (
    get_sensitive_field_names,
    get_withheld_sensitive_field_names,
    sensitive_field_alias,
    strict_sensitive_fields_enabled,
)
from nautobot.core.models.utils import construct_composite_key, construct_natural_slug, deconstruct_composite_key
from nautobot.core.utils.cache import construct_cache_key
from nautobot.core.utils.lookup import get_route_for_model

logger = logging.getLogger(__name__)

__all__ = (
    "BaseManager",
    "BaseModel",
    "ClusterToClustersQuerySetMixin",
    "CompositeKeyQuerySetMixin",
    "ContentTypeRelatedQuerySet",
    "LocationToLocationsQuerySetMixin",
    "RestrictedQuerySet",
    "SensitiveFieldsQuerySetMixin",
    "construct_composite_key",
    "construct_natural_slug",
    "deconstruct_composite_key",
)


class BaseModel(models.Model):
    """
    Base model class that all models should inherit from.

    This abstract base provides globally common fields and functionality.

    Here we define the primary key to be a UUID field and set its default to
    automatically generate a random UUID value. Note however, this does not
    operate in the same way as a traditional auto incrementing field for which
    the value is issued by the database upon initial insert. In the case of
    the UUID field, Django creates the value upon object instantiation. This
    means the canonical pattern in Django of checking `self.pk is None` to tell
    if an object has been created in the actual database does not work because
    the object will always have the value populated prior to being saved to the
    database for the first time. An alternate pattern of checking `not self.present_in_database`
    can be used for the same purpose in most cases.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, unique=True, editable=False)

    objects = BaseManager.from_queryset(RestrictedQuerySet)()
    is_contact_associable_model = False  # ContactMixin overrides this to default True
    is_dynamic_group_associable_model = False  # DynamicGroupMixin overrides this to default True
    is_exportable_model = True  # whether the ExportObjectList system Job supports this model
    is_importable_model = True  # whether the ImportObjects system Job supports this model
    is_metadata_associable_model = True
    is_saved_view_model = False  # SavedViewMixin overrides this to default True
    is_cloud_resource_type_model = False  # CloudResourceTypeMixin overrides this to default True
    is_approval_workflow_model = False  # ApprovableModelMixin overrides this to default True

    # Names of concrete fields whose values should not be returned unless explicitly opted in.
    sensitive_fields = ()
    # For fields in `sensitive_fields` that framework internals read frequently (like password hashes),
    # retain them on loaded instances to avoid unnecessary re-fetching while still withholding them from templates/queries.
    sensitive_fields_kept_on_instance = ()

    associated_object_metadata = GenericRelation(
        "extras.ObjectMetadata",
        content_type_field="assigned_object_type",
        object_id_field="assigned_object_id",
        related_query_name="associated_object_metadata_%(app_label)s_%(class)s",  # e.g. 'associated_object_metadata_dcim_device'
    )
    associated_data_compliance = GenericRelation(
        "data_validation.DataCompliance",
        content_type_field="content_type",
        object_id_field="object_id",
        related_query_name="associated_data_compliance_%(app_label)s_%(class)s",  # e.g. 'associated_data_compliance_dcim_device'
    )

    class Meta:
        abstract = True

    def get_absolute_url(self, api=False):
        """
        Return the canonical URL for this object in either the UI or the REST API.
        """

        # Iterate the pk-like fields and try to get a URL, or return None.
        fields = ["pk"]
        actions = ["retrieve", "detail", ""]  # TODO: Eventually all retrieve

        for field in fields:
            if not hasattr(self, field):
                continue

            for action in actions:
                route = get_route_for_model(self, action, api=api)

                try:
                    return reverse(route, kwargs={field: getattr(self, field)})
                except NoReverseMatch:
                    continue

        raise AttributeError(f"Cannot find a URL for {self} ({self._meta.app_label}.{self._meta.model_name})")

    def get_sensitive_field(self, field_name):
        """Retrieve the value of one of this model's sensitive fields, issuing a query if necessary.

        The extra query is intentional: an opt-in to reading a withheld value should be visibly not free.
        Prefer `Model.objects.with_sensitive_fields(...)` when fetching more than one object.
        """
        if field_name not in get_sensitive_field_names(type(self)):
            raise ValueError(f"{field_name} is not declared in {self._meta.label}.sensitive_fields")
        field = self._meta.get_field(field_name)
        alias = sensitive_field_alias(field.attname)
        for key in (field.attname, alias):
            if key in self.__dict__:
                return self.__dict__[key]
        # `_default_manager` rather than `_base_manager`: Django's base manager is a plain
        # `django.db.models.Manager` unless `Meta.base_manager_name` says otherwise, so it does not carry
        # `SensitiveFieldsQuerySetMixin` and has no `with_sensitive_fields()`.
        value = (
            type(self)
            ._default_manager.filter(pk=self.pk)
            .with_sensitive_fields(field_name)
            .values_list(alias, flat=True)
            .first()
        )
        self.__dict__[alias] = value
        return value

    get_sensitive_field.do_not_call_in_templates = True

    @classmethod
    def from_db(cls, db, field_names, values):
        """Build an instance from a database row, withholding the values of any sensitive fields.

        Every database-to-instance path funnels through `Model.from_db()` (`ModelIterable`,
        `RawModelIterable`, and `RelatedPopulator` for `select_related`), so scrubbing here covers plain
        fetches, `only()`, `select_related()`, `prefetch_related()`, `in_bulk()`, `raw()`,
        `refresh_from_db()`, and the `_base_manager` paths, without any of them needing to know about it.

        Removing the value from `instance.__dict__` is what activates `SensitiveFieldDescriptor`: as a
        non-data descriptor it is only consulted when the attribute is absent. A value assigned in Python
        therefore stays readable, which is why `Model.objects.create()` and `save()` are unaffected.

        Gated on `settings.STRICT_SENSITIVE_FIELDS`; when that is disabled the value is left in place and
        reading it behaves exactly as it did before sensitive fields existed.
        """
        instance = super().from_db(db, field_names, values)
        withheld_field_names = get_withheld_sensitive_field_names(cls)
        if withheld_field_names and strict_sensitive_fields_enabled():
            for field_name in withheld_field_names:
                instance.__dict__.pop(field_name, None)
        return instance

    def refresh_from_db(self, using=None, fields=None, from_queryset=None):
        """Reload this instance from the database, discarding any previously opted-in sensitive values.

        The opt-in values are cached on the instance, so leaving them in place across a refresh would hand
        back a stale value from the earlier query. Dropping them means a subsequent read is blocked again
        and the caller has to opt in explicitly for the refreshed instance, which is the safer default.

        Naming a withheld sensitive field in `fields` logs a warning, because a refresh is the one case
        where the caller has asked for that specific value by name and will not get it. Every other route
        into a withheld field is an incidental read that would only be noise to log.
        """
        for field_name in get_sensitive_field_names(type(self)):
            if fields is None or field_name in fields:
                self.__dict__.pop(sensitive_field_alias(self._meta.get_field(field_name).attname), None)
        if fields and strict_sensitive_fields_enabled():
            requested_and_withheld = sorted(get_withheld_sensitive_field_names(type(self)).intersection(fields))
            if requested_and_withheld:
                logger.warning(
                    "refresh_from_db() on %s was asked to refresh the sensitive field(s) %s, whose values are "
                    "withheld and so will not be readable on the refreshed instance. Use "
                    "%s.objects.with_sensitive_fields(...) or get_sensitive_field() to read them deliberately.",
                    self._meta.label,
                    ", ".join(requested_and_withheld),
                    self._meta.object_name,
                )
        return super().refresh_from_db(using=using, fields=fields, from_queryset=from_queryset)

    def full_clean(self, exclude=None, *args, **kwargs):
        """Validate this instance, skipping any sensitive fields whose values were withheld on load.

        `Model.clean_fields()` and `Model._perform_unique_checks()` both read every field's value directly
        with `getattr()`, so a withheld sensitive field would raise there. Excluding it is the behavior
        Django's own `_get_unique_checks()` documents for a partially-loaded instance: a unique check
        cannot be performed on a field whose value is not present. A sensitive value that *was* assigned
        in Python is still validated normally.
        """
        withheld = [
            field_name
            for field_name in get_sensitive_field_names(type(self))
            if field_name not in self.__dict__
            and sensitive_field_alias(self._meta.get_field(field_name).attname) not in self.__dict__
        ]
        if withheld:
            exclude = set(exclude or ()) | set(withheld)
        return super().full_clean(exclude, *args, **kwargs)

    @property
    def page_title(self):
        """
        Property used by Title and Breadcrumbs to display link to the object or title at detail page.
        """
        if hasattr(self, "name"):
            return self.name
        if hasattr(self, "display"):
            return self.display
        return str(self)

    @property
    def present_in_database(self):
        """
        True if the record exists in the database, False if it does not.
        """
        return not self._state.adding

    @classproperty  # https://github.com/PyCQA/pylint-django/issues/240
    def _content_type(cls):  # pylint: disable=no-self-argument
        """
        Return the ContentType of the object, never cached.
        """
        return ContentType.objects.get_for_model(cls)

    @classproperty  # https://github.com/PyCQA/pylint-django/issues/240
    def _content_type_cache_key(cls):  # pylint: disable=no-self-argument
        """
        Return the cache key for the ContentType of the object.

        Necessary for use with _content_type_cached and management commands.
        """
        return construct_cache_key(cls, method_name="_content_type")

    @classproperty  # https://github.com/PyCQA/pylint-django/issues/240
    def _content_type_cached(cls):  # pylint: disable=no-self-argument
        """
        Return the ContentType of the object, cached.
        """

        return cache.get_or_set(cls._content_type_cache_key, cls._content_type, settings.CONTENT_TYPE_CACHE_TIMEOUT)

    def validated_save(self, *args, **kwargs):
        """
        Perform model validation during instance save.

        This is a convenience method that first calls `self.full_clean()` and then `self.save()`
        which in effect enforces model validation prior to saving the instance, without having
        to manually make these calls seperately. This is a slight departure from Django norms,
        but is intended to offer an optional, simplified interface for performing this common
        workflow. The intended use is for user defined Jobs run via the `nautobot-server nbshell`
        command.
        """
        self.full_clean()
        self.save(*args, **kwargs)

    validated_save.alters_data = True

    def natural_key(self) -> list:
        """
        Smarter default implementation of natural key construction.

        1. Handles nullable foreign keys (https://github.com/wq/django-natural-keys/issues/18)
        2. Handles variadic natural-keys (e.g. Location model - [name, parent__name, parent__parent__name, ...].)
        """
        vals = []
        for lookups in [lookup.split("__") for lookup in self.natural_key_field_lookups]:
            val = self
            for lookup in lookups:
                val = getattr(val, lookup)
                if val is None:
                    break
            if not is_protected_type(val):
                val = str(val)
            vals.append(val)
        # Strip trailing Nones from vals
        while vals and vals[-1] is None:
            vals.pop()
        return vals

    @property
    def composite_key(self) -> str:
        """
        Automatic "slug" string derived from this model's natural key, suitable for use in URLs etc.

        A less naïve implementation than django-natural-keys provides by default, based around URL percent-encoding.
        """
        return construct_composite_key(self.natural_key())

    @property
    def natural_slug(self) -> str:
        """
        Automatic "slug" string derived from this model's natural key. This differs from composite
        key in that it must be human-readable and comply with a very limited character set, and is therefore lossy.
        This value is not guaranteed to be
        unique although a best effort is made by appending a fragment of the primary key to the
        natural slug value.
        """
        return construct_natural_slug(self.natural_key(), pk=self.pk)

    @classmethod
    def _generate_field_lookups_from_natural_key_field_names(cls, natural_key_field_names):
        """Generate field lookups based on natural key field names."""
        natural_key_field_lookups = []
        for field_name in natural_key_field_names:
            # field_name could be a related field that has its own natural key fields (`parent`),
            # *or* it could be an explicit set of traversals (`parent__namespace__name`). Handle both.
            model = cls
            for field_component in field_name.split("__")[:-1]:
                model = model._meta.get_field(field_component).remote_field.model

            try:
                field = model._meta.get_field(field_name.split("__")[-1])
            except FieldDoesNotExist:
                # Not a database field, maybe it's a property instead?
                if hasattr(model, field_name) and isinstance(getattr(model, field_name), property):
                    natural_key_field_lookups.append(field_name)
                    continue
                raise

            if getattr(field, "remote_field", None) is None:
                # Not a related field, so the field name is the field lookup
                natural_key_field_lookups.append(field_name)
                continue

            related_model = field.remote_field.model
            related_natural_key_field_lookups = None
            if hasattr(related_model, "natural_key_field_lookups"):
                # TODO: generic handling for self-referential case, as seen in Location
                related_natural_key_field_lookups = related_model.natural_key_field_lookups
            else:
                # Related model isn't a Nautobot model and so doesn't have a `natural_key_field_lookups`.
                # The common case we've encountered so far is the contenttypes.ContentType model:
                if related_model._meta.app_label == "contenttypes" and related_model._meta.model_name == "contenttype":
                    related_natural_key_field_lookups = ["app_label", "model"]
                # Additional special cases can be added here

            if not related_natural_key_field_lookups:
                raise AttributeError(
                    f"Unable to determine the related natural-key fields for {related_model.__name__} "
                    f"(as referenced from {cls.__name__}.{field_name}). If the related model is a non-Nautobot "
                    "model (such as ContentType) then it may be appropriate to add special-case handling for this "
                    "model in BaseModel.natural_key_field_lookups; alternately you may be able to solve this for "
                    f"a single special case by explicitly defining {cls.__name__}.natural_key_field_lookups."
                )

            for field_lookup in related_natural_key_field_lookups:
                natural_key_field_lookups.append(f"{field_name}__{field_lookup}")

        return natural_key_field_lookups

    @classmethod
    def csv_natural_key_field_lookups(cls):
        """Override this method for models with Python `@property` as part of their `natural_key_field_names`.

        Since CSV export for `natural_key_field_names` relies on database fields, you can override this method
        to provide custom handling for models with property-based natural keys.
        """
        return cls.natural_key_field_lookups

    @classproperty  # https://github.com/PyCQA/pylint-django/issues/240
    def natural_key_field_lookups(cls):  # pylint: disable=no-self-argument
        """
        List of lookups (possibly including nested lookups for related models) that make up this model's natural key.

        BaseModel provides a "smart" implementation that tries to determine this automatically,
        but you can also explicitly set `natural_key_field_names` on a given model subclass if desired.

        This property is based on a consolidation of `django-natural-keys` `ForeignKeyModel.get_natural_key_info()`,
        `ForeignKeyModel.get_natural_key_def()`, and `ForeignKeyModel.get_natural_key_fields()`.

        Unlike `get_natural_key_def()`, this doesn't auto-exclude all AutoField and BigAutoField fields,
        but instead explicitly discounts the `id` field (only) as a candidate.
        """
        if cls != cls._meta.concrete_model:
            return cls._meta.concrete_model.natural_key_field_lookups
        # First, figure out which local fields comprise the natural key:
        natural_key_field_names = []
        if hasattr(cls, "natural_key_field_names"):
            natural_key_field_names = cls.natural_key_field_names
        else:
            # Does this model have any new-style UniqueConstraints? If so, pick the first one
            for constraint in cls._meta.constraints:
                if isinstance(constraint, models.UniqueConstraint):
                    natural_key_field_names = constraint.fields
                    break
            else:
                # Else, does this model have any old-style unique_together? If so, pick the first one.
                if cls._meta.unique_together:
                    natural_key_field_names = cls._meta.unique_together[0]
                else:
                    # Else, do we have any individual unique=True fields? If so, pick the first one.
                    # Also exclude sensitive fields when `STRICT_SENSITIVE_FIELDS` is enabled.
                    sensitive_field_names = (
                        get_sensitive_field_names(cls) if strict_sensitive_fields_enabled() else frozenset()
                    )
                    unique_fields = [
                        field
                        for field in cls._meta.fields
                        if field.unique and field.name != "id" and field.name not in sensitive_field_names
                    ]
                    if unique_fields:
                        natural_key_field_names = (unique_fields[0].name,)

        if not natural_key_field_names:
            raise AttributeError(
                f"Unable to identify an intrinsic natural-key definition for {cls.__name__}. "  # pylint: disable=no-member
                "If there isn't at least one UniqueConstraint, unique_together, or field with unique=True, "
                "you probably need to explicitly declare the 'natural_key_field_names' for this model, "
                "or potentially override the default 'natural_key_field_lookups' implementation for this model."
            )

        # Next, for any natural key fields that have related models, get the natural key for the related model if known
        return cls._generate_field_lookups_from_natural_key_field_names(natural_key_field_names)

    @classmethod
    def natural_key_args_to_kwargs(cls, args):
        """
        Helper function to map a list of natural key field values to actual kwargs suitable for lookup and filtering.

        Based on `django-natural-keys` `NaturalKeyQuerySet.natural_key_kwargs()` method.
        """
        args = list(args)
        natural_key_field_lookups = cls.natural_key_field_lookups
        # Because `natural_key` strips trailing `None` from the natural key to handle the variadic-natural-key case,
        # we may need to add trailing `None` back on to make the number of args match back up.
        while len(args) < len(natural_key_field_lookups):
            args.append(None)
        # However, if we have *too many* args, that's just incorrect usage:
        if len(args) > len(natural_key_field_lookups):
            raise ValueError(
                f"Wrong number of natural-key args for {cls.__name__}.natural_key_args_to_kwargs() -- "
                f"expected no more than {len(natural_key_field_lookups)} but got {len(args)}."
            )
        return dict(zip(natural_key_field_lookups, args, strict=True))


class ContentTypeRelatedQuerySet(RestrictedQuerySet):
    def get_for_model(self, model):
        """
        Return all `self.model` instances assigned to the given model.
        """
        content_type = ContentType.objects.get_for_model(model._meta.concrete_model)
        return self.filter(content_types=content_type)

    # TODO(timizuo): Merge into get_for_model; Cant do this now cause it would require alot
    #  of refactoring
    def get_for_models(self, models_):
        """
        Return all `self.model` instances assigned to the given `_models`.
        """
        q = models.Q()
        for model in models_:
            q |= models.Q(app_label=model._meta.app_label, model=model._meta.model_name)
        content_types = ContentType.objects.filter(q)
        return self.filter(content_types__in=content_types)
