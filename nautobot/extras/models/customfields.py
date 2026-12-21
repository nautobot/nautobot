from collections import defaultdict, OrderedDict
from datetime import date, datetime, timezone as datetime_timezone
import json
import logging

from django import forms
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import ValidationError
from django.db import models
from django.db.models import Model
from django.forms.widgets import TextInput
from django.utils.html import format_html
from jinja2 import TemplateError, TemplateSyntaxError

from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.core.forms import (
    add_blank_choice,
    CommentField,
    CSVChoiceField,
    CSVMultipleChoiceField,
    DatePicker,
    DateTimePicker,
    JSONField,
    LaxURLField,
    MultiValueCharInput,
    NullableDateField,
    SmallTextarea,
    StaticSelect2,
    StaticSelect2Multiple,
)
from nautobot.core.models import BaseManager, BaseModel
from nautobot.core.models.fields import AutoSlugField, slugify_dashes_to_underscores
from nautobot.core.models.querysets import RestrictedQuerySet
from nautobot.core.models.validators import TimeLimitedRegexValidator, validate_regex
from nautobot.core.settings_funcs import is_truthy
from nautobot.core.templatetags.helpers import render_markdown
from nautobot.core.utils.cache import cache_get_or_set, construct_cache_key
from nautobot.core.utils.data import render_jinja2, validate_jinja2
from nautobot.core.utils.filtering import build_filter_dict_from_filterset
from nautobot.core.utils.lookup import get_filterset_for_model
from nautobot.core.utils.otel import traced_span
from nautobot.core.utils.regex import regex_search
from nautobot.extras.choices import (
    ComputedFieldTypeChoices,
    CustomFieldFilterLogicChoices,
    CustomFieldTypeChoices,
    TemplateContextSourceChoices,
)
from nautobot.extras.models import ChangeLoggedModel
from nautobot.extras.models.mixins import (
    ContactMixin,
    DynamicGroupsModelMixin,
    NotesMixin,
    SavedViewMixin,
    TemplateContextSourceMixin,
)
from nautobot.extras.utils import check_if_key_is_graphql_safe, extras_features, FeatureQuery

logger = logging.getLogger(__name__)


class ComputedFieldManager(BaseManager.from_queryset(RestrictedQuerySet)):
    use_in_migrations = True

    def get_for_model(self, model, get_queryset=True):
        """
        Return all ComputedFields assigned to the given model.

        Returns a queryset by default, or a list if `get_queryset` param is False.
        """
        concrete_model = model._meta.concrete_model
        cache_key = construct_cache_key(
            self, method_name="get_for_model", branch_aware=True, model=concrete_model._meta.label_lower
        )
        list_cache_key = construct_cache_key(
            self, method_name="get_for_model", branch_aware=True, model=concrete_model._meta.label_lower, listing=True
        )

        def compute_queryset():
            content_type = ContentType.objects.get_for_model(concrete_model)
            return self.get_queryset().filter(content_type=content_type)

        with traced_span(
            "nautobot.extras.customfields",
            "computed_field_cache.get",
            **{"nautobot.extras.computed_field_cache.model": concrete_model._meta.label_lower},
        ) as _span:

            def hit_callback(hit):
                _span.set_attribute("nautobot.extras.computed_field_cache.hit", hit)

            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_models_cache
            if not get_queryset:
                listing, _ = cache_get_or_set(
                    list_cache_key,
                    lambda: list(
                        cache_get_or_set(cache_key, compute_queryset, timeout=settings.PERSISTENT_CACHE_TIMEOUT)[0]
                    ),
                    timeout=settings.PERSISTENT_CACHE_TIMEOUT,
                    cache_hit_callback=hit_callback,
                )
                return listing
            queryset, _ = cache_get_or_set(
                cache_key,
                compute_queryset,
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
                cache_hit_callback=hit_callback,
            )
            return queryset

    def populate_list_caches(self):
        """Populate all caches for `get_for_model(..., get_queryset=False)` lookups."""
        queryset = self.all().select_related("content_type")
        listings = defaultdict(list)
        for cf in queryset:
            listings[f"{cf.content_type.app_label}.{cf.content_type.model}"].append(cf)
        for ct in ContentType.objects.all():
            label = f"{ct.app_label}.{ct.model}"
            cache_key = construct_cache_key(
                self, method_name="get_for_model", branch_aware=True, model=label, listing=True
            )
            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_models_cache
            cache.set(cache_key, listings[label], timeout=settings.PERSISTENT_CACHE_TIMEOUT)

    def bulk_create(self, objs, *args, **kwargs):
        """Validate templates before saving."""
        self._validate_templates_bulk(objs)
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        """Validate templates before updating if template field is being modified."""
        if "template" in fields:
            self._validate_templates_bulk(objs)

        return super().bulk_update(objs, fields, *args, **kwargs)

    def _validate_templates_bulk(self, objs):
        """Helper method to validate templates for multiple objects."""
        errors = []
        for obj in objs:
            try:
                obj.validate_template()
            except ValidationError as exc:
                message_list = [f"'{obj.label}': {x}" for x in exc.messages]
                errors.extend(message_list)

        if errors:
            raise ValidationError(f"Template validation failed - {'; '.join(errors)}")


@extras_features("graphql")
class ComputedField(
    ContactMixin,
    ChangeLoggedModel,
    DynamicGroupsModelMixin,
    NotesMixin,
    SavedViewMixin,
    TemplateContextSourceMixin,
    BaseModel,
):
    """
    Read-only rendered fields driven by a Jinja2 template that are applied to objects within a ContentType.
    """

    content_type = models.ForeignKey(
        to=ContentType,
        on_delete=models.CASCADE,
        limit_choices_to=FeatureQuery("custom_fields"),
        related_name="computed_fields",
    )
    key = AutoSlugField(
        populate_from="label",
        help_text="Internal field name. Please use underscores rather than dashes in this key.",
        slugify_function=slugify_dashes_to_underscores,
    )
    output_type = models.CharField(
        max_length=50,
        choices=ComputedFieldTypeChoices,
        default=ComputedFieldTypeChoices.TYPE_TEXT,
        help_text="How the rendered result is to be output, by default it is as Plain Text",
    )
    grouping = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
        help_text="Human-readable grouping that this computed field belongs to.",
    )
    label = models.CharField(max_length=CHARFIELD_MAX_LENGTH, help_text="Name of the field as displayed to users")
    description = models.CharField(max_length=CHARFIELD_MAX_LENGTH, blank=True)
    template = models.TextField(max_length=500, help_text="Jinja2 template code for field value")
    fallback_value = models.CharField(
        max_length=500,
        blank=True,
        help_text="Fallback value (if any) to be output for the field in the case of a template rendering error.",
    )
    weight = models.PositiveSmallIntegerField(default=100)
    advanced_ui = models.BooleanField(
        default=False,
        verbose_name="Move to Advanced tab",
        help_text="Hide this field from the object's primary information tab. "
        'It will appear in the "Advanced" tab instead.',
    )

    objects = ComputedFieldManager()

    clone_fields = [
        "content_type",
        "description",
        "template",
        "fallback_value",
        "weight",
        "context_source",
        "context_depth",
    ]
    natural_key_field_names = ["key"]

    class Meta:
        ordering = ["weight", "key"]
        unique_together = ("content_type", "label")

    def __str__(self):
        return self.label

    def render(self, context, user=None):
        """
        Render the template, or return the fallback value if rendering fails.

        Args:
            context (dict): The template context. Its `obj` is the object that the computed field is rendered for.
                Before rendering, this method replaces `obj` with the value that `get_template_context_data()` returns
                for this computed field's `context_source`.
            user (User): The user whom the value is rendered for. With the serialized context source, this user's
                permissions apply to related objects; if `None`, the permissions of an anonymous user apply.
        """
        try:
            if "obj" in context:
                context = {**context, "obj": self.get_template_context_data(context["obj"], user=user)}
            return render_jinja2(self.template, context)
        except Exception as exc:
            logger.warning("Failed to render computed field %s: %s", self.key, exc)
            return self.fallback_value

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()

        # Inline to avoid circular import: nautobot.core.api imports nautobot.extras.api imports nautobot.extras.models
        from nautobot.core.api.exceptions import SerializerNotFound
        from nautobot.core.api.utils import get_serializer_for_model

        if self.context_source == TemplateContextSourceChoices.SERIALIZED:
            model_class = self.content_type.model_class()
            if model_class is None:
                raise ValidationError(
                    {"context_source": "Could not resolve the model to serialize it. Is an app missing?"}
                )
            try:
                get_serializer_for_model(model_class)
            except SerializerNotFound as err:
                raise ValidationError(
                    {"context_source": "No REST API serializer found for this content-type, cannot serialize it."}
                ) from err

        self.validate_template()

        if self.key != "":
            check_if_key_is_graphql_safe(self.__class__.__name__, self.key)

    def validate_template(self):
        """
        Validate that the template contains valid Jinja2 syntax.
        """
        try:
            validate_jinja2(self.template)
        except TemplateSyntaxError as exc:
            raise ValidationError({"template": f"Template syntax error on line {exc.lineno}: {exc.message}"}) from exc
        except TemplateError as exc:
            raise ValidationError({"template": f"Template error: {exc}"}) from exc
        except Exception as exc:
            # System-level exceptions (very rare) - memory, recursion, encoding issues
            raise ValidationError(f"Template validation failed: {exc}") from exc


class CustomFieldModel(models.Model):
    """
    Abstract class for any model which may have custom fields associated with it.
    """

    # Whether custom fields may be defined on this model. A subclass sets this False to opt out of the
    # `custom_fields` model feature while keeping the `_custom_field_data` column.
    is_custom_field_model = True

    _custom_field_data = models.JSONField(encoder=DjangoJSONEncoder, blank=True, default=dict)

    class Meta:
        abstract = True

    @property
    def custom_field_data(self):
        """
        Legacy interface to raw custom field data

        TODO(John): remove this entirely when the cf property is enhanced
        """
        return self._custom_field_data

    @property
    def cf(self):
        """
        Convenience wrapper for custom field data.
        """
        return self._custom_field_data

    def get_custom_fields_basic(self):
        """
        This method exists to help call get_custom_fields() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictionary of custom fields for a single object in the form {<field>: value}
        which have advanced_ui set to False
        """
        return self.get_custom_fields(advanced_ui=False)

    def get_custom_fields_advanced(self):
        """
        This method exists to help call get_custom_fields() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictionary of custom fields for a single object in the form {<field>: value}
        which have advanced_ui set to True
        """
        return self.get_custom_fields(advanced_ui=True)

    def get_custom_fields(self, advanced_ui=None):
        """
        Return a dictionary of custom fields for a single object in the form {<field>: value}.
        """
        fields = CustomField.objects.get_for_model(self)
        if advanced_ui is not None:
            fields = fields.filter(advanced_ui=advanced_ui)
        return OrderedDict([(field, self.cf.get(field.key)) for field in fields])

    def get_custom_field_groupings_basic(self):
        """
        This method exists to help call get_custom_field_groupings() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictonary of custom fields grouped by the same grouping in the form
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        which have advanced_ui set to False
        """
        return self.get_custom_field_groupings(advanced_ui=False)

    def get_custom_field_groupings_advanced(self):
        """
        This method exists to help call get_custom_field_groupings() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictonary of custom fields grouped by the same grouping in the form
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        which have advanced_ui set to True
        """
        return self.get_custom_field_groupings(advanced_ui=True)

    def get_custom_field_groupings(self, advanced_ui=None):
        """
        Return a dictonary of custom fields grouped by the same grouping in the form except fields
        that shouldn't be rendered due to `scope_filter` set on given field.
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        """
        record = {}
        fields = CustomField.objects.get_for_model(self)
        if advanced_ui is not None:
            fields = fields.filter(advanced_ui=advanced_ui)

        for field in fields:
            if not field.should_render(instance=self):
                continue
            data = (field, self.cf.get(field.key))
            record.setdefault(field.grouping, []).append(data)
        record = dict(sorted(record.items()))
        return record

    def clean(self):
        super().clean()

        custom_fields = {cf.key: cf for cf in CustomField.objects.get_for_model(self)}

        # Validate all field values
        for field_key, value in self._custom_field_data.items():
            if field_key not in custom_fields:
                # log a warning instead of raising a ValidationError so as not to break the UI
                logger.warning(f"Unknown field key '{field_key}' in custom field data for {self} ({self.pk}).")
                continue
            try:
                self._custom_field_data[field_key] = custom_fields[field_key].validate(
                    value,
                )
            except ValidationError as e:
                raise ValidationError(f"Invalid value for custom field '{field_key}': {e.message}") from e

        # Check for missing values, erroring on required ones and populating non-required ones automatically
        for cf in custom_fields.values():
            if cf.key not in self._custom_field_data:
                if cf.default is not None:
                    self._custom_field_data[cf.key] = cf.default
                elif cf.required:
                    raise ValidationError(f"Missing required custom field '{cf.key}'.")

    clean.alters_data = True

    # Computed Field Methods
    def has_computed_fields(self, advanced_ui=None):
        """
        Return a boolean indicating whether or not this content type has computed fields associated with it.
        This can also check whether the advanced_ui attribute is True or False for UI display purposes.
        """
        computed_fields = ComputedField.objects.get_for_model(self)
        if advanced_ui is not None:
            computed_fields = computed_fields.filter(advanced_ui=advanced_ui)
        return computed_fields.exists()

    def has_computed_fields_basic(self):
        return self.has_computed_fields(advanced_ui=False)

    def has_computed_fields_advanced(self):
        return self.has_computed_fields(advanced_ui=True)

    def get_computed_field(self, key, render=True, user=None):
        """
        Get a computed field for this model, lookup via key.
        Returns the template of this field if render is False, otherwise returns the value rendered for `user`
        (see `ComputedField.render()`).
        """
        try:
            computed_field = ComputedField.objects.get_for_model(self).get(key=key)
        except ComputedField.DoesNotExist:
            logger.warning("Computed Field with key %s does not exist for model %s", key, self._meta.verbose_name)
            return None
        if render:
            return computed_field.render(context={"obj": self}, user=user)
        return computed_field.template

    def get_computed_fields_grouping_basic(self):
        """
        This method exists to help call get_computed_field_groupings() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictonary of computed fields grouped by the same grouping in the form
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        which have advanced_ui set to False
        """
        return self.get_computed_fields_grouping(advanced_ui=False)

    def get_computed_fields_grouping_advanced(self):
        """
        This method exists to help call get_computed_field_groupings() in templates where a function argument (advanced_ui) cannot be specified.
        Return a dictonary of computed fields grouped by the same grouping in the form
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        which have advanced_ui set to True
        """
        return self.get_computed_fields_grouping(advanced_ui=True)

    def get_computed_fields_grouping(self, advanced_ui=None, user=None):
        """
        Return a dictonary of computed fields grouped by the same grouping in the form
        {
            <grouping_1>: [(cf1, <value for cf1>), (cf2, <value for cf2>), ...],
            ...
            <grouping_5>: [(cf8, <value for cf8>), (cf9, <value for cf9>), ...],
            ...
        }
        Each value is rendered for `user` (see `ComputedField.render()`).
        """
        record = {}
        computed_fields = ComputedField.objects.get_for_model(self)
        if advanced_ui is not None:
            computed_fields = computed_fields.filter(advanced_ui=advanced_ui)

        for field in computed_fields:
            data = (field, field.render(context={"obj": self}, user=user))
            record.setdefault(field.grouping, []).append(data)
        record = dict(sorted(record.items()))
        return record

    def get_computed_fields(self, label_as_key=False, advanced_ui=None, user=None):
        """
        Return a dictionary of all computed fields and their values rendered for `user` (see `ComputedField.render()`).
        Keys are the `key` value of each field. If label_as_key is True, `label` values of each field are used as keys.
        """
        computed_fields_dict = {}
        computed_fields = ComputedField.objects.get_for_model(self)
        if advanced_ui is not None:
            computed_fields = computed_fields.filter(advanced_ui=advanced_ui)
        if not computed_fields:
            return {}
        for cf in computed_fields:
            computed_fields_dict[cf.label if label_as_key else cf.key] = cf.render(context={"obj": self}, user=user)
        return computed_fields_dict


class CustomFieldManager(BaseManager.from_queryset(RestrictedQuerySet)):
    use_in_migrations = True

    def get_for_model(self, model, exclude_filter_disabled=False, get_queryset=True):
        """
        Return (and cache) all CustomFields assigned to the given model.

        Args:
            model (Model): The django model to which custom fields are registered
            exclude_filter_disabled (bool): Exclude any custom fields which have filter logic disabled
            get_queryset (bool): Whether to return a QuerySet or a list.
        """
        concrete_model = model._meta.concrete_model
        cache_key = construct_cache_key(
            self,
            method_name="get_for_model",
            branch_aware=True,
            model=concrete_model._meta.label_lower,
            exclude_filter_disabled=exclude_filter_disabled,
        )
        list_cache_key = construct_cache_key(
            self,
            method_name="get_for_model",
            branch_aware=True,
            model=concrete_model._meta.label_lower,
            exclude_filter_disabled=exclude_filter_disabled,
            listing=True,
        )

        def compute_queryset():
            content_type = ContentType.objects.get_for_model(concrete_model)
            queryset = self.get_queryset().filter(content_types=content_type)
            if exclude_filter_disabled:
                queryset = queryset.exclude(filter_logic=CustomFieldFilterLogicChoices.FILTER_DISABLED)
            return queryset

        with traced_span(
            "nautobot.extras.customfields",
            "custom_field_cache.get",
            **{
                "custom_field_cache.model": concrete_model._meta.label_lower,
                "custom_field_cache.exclude_filter_disabled": exclude_filter_disabled,
            },
        ) as _span:

            def hit_callback(hit):
                _span.set_attribute("nautobot.extras.custom_field_cache.hit", hit)

            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_models_cache
            if not get_queryset:
                listing, _ = cache_get_or_set(
                    list_cache_key,
                    lambda: list(
                        cache_get_or_set(cache_key, compute_queryset, timeout=settings.PERSISTENT_CACHE_TIMEOUT)[0]
                    ),
                    timeout=settings.PERSISTENT_CACHE_TIMEOUT,
                    cache_hit_callback=hit_callback,
                )
                return listing
            queryset, _ = cache_get_or_set(
                cache_key,
                compute_queryset,
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
                cache_hit_callback=hit_callback,
            )
            return queryset

    def keys_for_model(self, model):
        """Return list of all keys for CustomFields assigned to the given model."""
        concrete_model = model._meta.concrete_model
        cache_key = construct_cache_key(
            self, method_name="keys_for_model", branch_aware=True, model=concrete_model._meta.label_lower
        )
        with traced_span(
            "nautobot.extras.customfields",
            "custom_field_keys_cache.get",
            **{"nautobot.extras.custom_field_keys_cache.model": concrete_model._meta.label_lower},
        ) as _span:

            def hit_callback(hit):
                _span.set_attribute("nautobot.extras.custom_field_keys_cache.hit", hit)

            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_models_cache
            keys, _ = cache_get_or_set(
                cache_key,
                lambda: list(self.get_for_model(model).values_list("key", flat=True)),
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
                cache_hit_callback=hit_callback,
            )
            return keys

    def populate_list_caches(self):
        """Populate all caches for `get_for_model(..., get_queryset=False)` and `keys_for_model` lookups."""
        queryset = self.all().prefetch_related("content_types")
        cf_listings = defaultdict(lambda: defaultdict(list))
        key_listings = defaultdict(list)
        for cf in queryset:
            for ct in cf.content_types.all():
                label = f"{ct.app_label}.{ct.model}"
                cf_listings[label][False].append(cf)
                if cf.filter_logic != CustomFieldFilterLogicChoices.FILTER_DISABLED:
                    cf_listings[label][True].append(cf)
                key_listings[label].append(cf.key)
        for ct in ContentType.objects.all():
            label = f"{ct.app_label}.{ct.model}"
            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_models_cache
            cache.set(
                construct_cache_key(
                    self,
                    method_name="get_for_model",
                    branch_aware=True,
                    model=label,
                    exclude_filter_disabled=True,
                    listing=True,
                ),
                cf_listings[label][True],
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
            )
            cache.set(
                construct_cache_key(
                    self,
                    method_name="get_for_model",
                    branch_aware=True,
                    model=label,
                    exclude_filter_disabled=False,
                    listing=True,
                ),
                cf_listings[label][False],
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
            )
            cache.set(
                construct_cache_key(self, method_name="keys_for_model", branch_aware=True, model=label),
                key_listings[label],
                timeout=settings.PERSISTENT_CACHE_TIMEOUT,
            )


@extras_features("webhooks")
class CustomField(
    ContactMixin,
    ChangeLoggedModel,
    DynamicGroupsModelMixin,
    NotesMixin,
    SavedViewMixin,
    BaseModel,
):
    content_types = models.ManyToManyField(
        to=ContentType,
        related_name="custom_fields",
        verbose_name="Object(s)",
        limit_choices_to=FeatureQuery("custom_fields"),
        help_text="The object(s) to which this field applies.",
    )
    grouping = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
        help_text="Human-readable grouping that this custom field belongs to.",
    )
    type = models.CharField(
        max_length=50,
        choices=CustomFieldTypeChoices,
        default=CustomFieldTypeChoices.TYPE_TEXT,
        help_text="The type of value(s) allowed for this field.",
    )
    label = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        help_text="Name of the field as displayed to users.",
        blank=False,
    )
    key = AutoSlugField(
        blank=True,
        max_length=CHARFIELD_MAX_LENGTH,
        separator="_",
        populate_from="label",
        help_text="Internal field name. Please use underscores rather than dashes in this key.",
        slugify_function=slugify_dashes_to_underscores,
    )
    description = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH, blank=True, help_text="A helpful description for this field."
    )
    required = models.BooleanField(
        default=False,
        help_text="If true, this field is required when creating new objects or editing an existing object.",
    )
    # todoindex:
    filter_logic = models.CharField(
        max_length=50,
        choices=CustomFieldFilterLogicChoices,
        default=CustomFieldFilterLogicChoices.FILTER_LOOSE,
        help_text="Loose matches any instance of a given string; Exact matches the entire field.",
    )
    default = models.JSONField(
        encoder=DjangoJSONEncoder,
        blank=True,
        null=True,
        help_text=(
            'Default value for the field (must be a JSON value). Encapsulate strings with double quotes (e.g. "Foo").'
        ),
    )
    weight = models.PositiveSmallIntegerField(
        default=100, help_text="Fields with higher weights appear lower in a form."
    )
    validation_minimum = models.BigIntegerField(
        blank=True,
        null=True,
        verbose_name="Minimum value",
        help_text="Minimum allowed value (for numeric fields) or length (for text fields).",
    )
    validation_maximum = models.BigIntegerField(
        blank=True,
        null=True,
        verbose_name="Maximum value",
        help_text="Maximum allowed value (for numeric fields) or length (for text fields).",
    )
    validation_regex = models.CharField(
        blank=True,
        validators=[validate_regex],
        max_length=500,
        verbose_name="Validation regex",
        help_text="Regular expression to enforce on text field values. Use ^ and $ to force matching of entire string. "
        "For example, <code>^[A-Z]{3}$</code> will limit values to exactly three uppercase letters. Regular "
        "expression on select and multi-select will be applied at <code>Custom Field Choices</code> definition.",
    )
    advanced_ui = models.BooleanField(
        default=False,
        verbose_name="Move to Advanced tab",
        help_text="Hide this field from the object's primary information tab. "
        'It will appear in the "Advanced" tab instead.',
    )

    scope_filter = models.JSONField(
        encoder=DjangoJSONEncoder,
        editable=False,
        default=dict,
        help_text="A JSON-encoded dictionary of filter parameters defining possible objects that can use this custom field.",
    )

    objects = CustomFieldManager()

    clone_fields = [
        "content_types",
        "grouping",
        "type",
        "description",
        "required",
        "filter_logic",
        "default",
        "weight",
        "validation_minimum",
        "validation_maximum",
        "validation_regex",
    ]
    natural_key_field_names = ["key"]

    class Meta:
        ordering = ["weight", "label"]

    def __str__(self):
        return self.label

    @property
    def choices(self) -> list[str]:
        """
        Cacheable shorthand for retrieving custom_field_choices values associated with this model.

        Returns:
            list[str]: List of choice values, ordered by weight.
        """
        if self.type not in CustomFieldTypeChoices.SELECTION_TYPES:
            return []
        cache_key = construct_cache_key(self, method_name="choices", branch_aware=True)
        choices = cache.get(cache_key)
        if choices is None:
            choices = list(self.custom_field_choices.order_by("weight", "value").values_list("value", flat=True))
            # cache is explicitly invalidated by nautobot.extras.signals.invalidate_choices_cache
            cache.set(cache_key, choices, timeout=settings.PERSISTENT_CACHE_TIMEOUT)
        return choices

    def get_in_scope_queryset(self, queryset, job_logger=logger):
        """
        Return a filtered version of `queryset` containing only objects in scope for this field.

        If `self.scope_filter` is empty, `queryset` is returned unchanged.  Falls back to returning
        `queryset` unchanged if no filterset class exists for the model or the stored filter is invalid,
        so that any pre-filtering applied by the caller is always preserved.
        """
        if not self.scope_filter:
            return queryset

        model = queryset.model
        filterset_class = get_filterset_for_model(model)
        if not filterset_class:
            job_logger.warning(
                "Custom field `%s` has scope_filter set but no filterset exists for %s; treating all objects as in-scope.",
                self.key,
                model._meta.label,
            )
            return queryset

        filterset = filterset_class(data=self.scope_filter, queryset=queryset)
        if not filterset.form.is_valid():
            job_logger.warning(
                "Custom field `%s` has an invalid scope_filter for %s: %s; treating all objects as in-scope.",
                self.key,
                model._meta.label,
                filterset.form.errors.as_text(),
            )
            return queryset

        return filterset.qs

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()

        if self.key != "":
            check_if_key_is_graphql_safe(self.__class__.__name__, self.key)

        if self.present_in_database:
            # Check immutable fields
            database_object = self.__class__.objects.get(pk=self.pk)

            if self.key != database_object.key:
                raise ValidationError({"key": "Key cannot be changed once created"})

            if self.type != database_object.type:
                raise ValidationError({"type": "Type cannot be changed once created"})

        # Validate the field's default value (if any)
        if self.default is not None:
            try:
                self.default = self.validate(self.default)
            except ValidationError as err:
                raise ValidationError({"default": f'Invalid default value "{self.default}": {err.message}'}) from err

        # Minimum/maximum values can be set only for fields that support them
        if self.validation_minimum is not None and self.type not in CustomFieldTypeChoices.MIN_MAX_TYPES:
            raise ValidationError({"validation_minimum": "A minimum value may not be set for fields of this type"})
        if self.validation_maximum is not None and self.type not in CustomFieldTypeChoices.MIN_MAX_TYPES:
            raise ValidationError({"validation_maximum": "A maximum value may not be set for fields of this type"})

        # Regex validation can be set only for text, url, select and multi-select fields
        if self.validation_regex and self.type not in CustomFieldTypeChoices.REGEX_TYPES:
            raise ValidationError(
                {"validation_regex": "Regular expression validation is not supported for fields of this type"}
            )

        # Choices can be set only on selection fields
        if self.custom_field_choices.exists() and self.type not in CustomFieldTypeChoices.SELECTION_TYPES:
            raise ValidationError("Choices may be set only for custom selection fields.")

        # A selection field's default (if any) must be present in its available choices
        if (
            self.type == CustomFieldTypeChoices.TYPE_SELECT
            and self.default
            and self.default not in self.custom_field_choices.values_list("value", flat=True)
        ):
            raise ValidationError(
                {"default": f"The specified default value ({self.default}) is not listed as an available choice."}
            )

        if self.required and self.scope_filter:
            raise ValidationError({"required": "Scope filter can't be set, if field is required."})

    def to_form_field(
        self,
        set_initial=True,
        enforce_required=True,
        for_csv_import=False,
        simple_json_filter=False,
        label=None,
        for_filter_form=False,
    ):
        """
        Return a form field suitable for setting a CustomField's value for an object.

        Args:
            set_initial: Set initial date for the field. This should be False when generating a field for bulk editing.
            enforce_required: Honor the value of CustomField.required. Set to False for filtering/bulk editing.
            for_csv_import: Return a form field suitable for bulk import of objects. Despite the parameter name,
                this is *not* used for CSV imports since 2.0, but it *is* used for JSON/YAML import of DeviceTypes.
            simple_json_filter: Return a TextInput widget for JSON filtering instead of the default TextArea widget.
            label: Set the input label manually (if required); otherwise, defaults to field's __str__() implementation.
            for_filter_form: If True return the relevant form field for filter form
        """
        initial = self.default if set_initial else None
        required = self.required if enforce_required else False

        # Integer
        if self.type == CustomFieldTypeChoices.TYPE_INTEGER:
            field = forms.IntegerField(
                required=required,
                initial=initial,
                min_value=self.validation_minimum,
                max_value=self.validation_maximum,
            )

        # Boolean
        elif self.type == CustomFieldTypeChoices.TYPE_BOOLEAN:
            choices = (
                (None, "—"),
                (True, "True"),
                (False, "False"),
            )
            field = forms.NullBooleanField(
                required=required,
                initial=initial,
                widget=StaticSelect2(choices=choices),
            )

        # Date
        elif self.type == CustomFieldTypeChoices.TYPE_DATE:
            field = NullableDateField(
                required=required,
                initial=initial,
                widget=DatePicker(),
            )

        # DateTime
        elif self.type == CustomFieldTypeChoices.TYPE_DATETIME:
            field = forms.DateTimeField(
                required=required,
                initial=initial,
                widget=DateTimePicker(),
            )

        # Text-like fields
        elif self.type in CustomFieldTypeChoices.TEXT_LIKE_TYPES:
            if self.type == CustomFieldTypeChoices.TYPE_URL:
                field = LaxURLField(
                    required=required,
                    initial=initial,
                    min_length=self.validation_minimum,
                    max_length=self.validation_maximum,
                )
            elif self.type == CustomFieldTypeChoices.TYPE_TEXT:
                field = forms.CharField(
                    required=required,
                    initial=initial,
                    min_length=self.validation_minimum,
                    max_length=self.validation_maximum,
                )
            elif self.type == CustomFieldTypeChoices.TYPE_MARKDOWN:
                field = CommentField(
                    required=required,
                    initial=initial,
                    widget=SmallTextarea,
                    label=None,
                    min_length=self.validation_minimum,
                    max_length=self.validation_maximum,
                )
            if self.validation_regex:
                field.validators = [
                    TimeLimitedRegexValidator(
                        regex=self.validation_regex,
                        message=format_html("Values must match this regex: <code>{}</code>", self.validation_regex),
                    )
                ]

        # JSON
        elif self.type == CustomFieldTypeChoices.TYPE_JSON:
            # Unlike the above cases, we don't apply min_length/max_length to the field,
            # nor do we add a RegexValidator to the field, as these all apply after parsing and validating the JSON
            if simple_json_filter:
                field = JSONField(encoder=DjangoJSONEncoder, required=required, initial=None, widget=TextInput)
            else:
                field = JSONField(encoder=DjangoJSONEncoder, required=required, initial=initial)

        # Select or Multi-select
        else:
            choices = [(value, value) for value in self.choices]

            # Set the initial value to the first available choice (if any)
            if self.type == CustomFieldTypeChoices.TYPE_SELECT and not for_filter_form:
                if not required or self.default not in self.choices:
                    choices = add_blank_choice(choices)
                field_class = CSVChoiceField if for_csv_import else forms.ChoiceField
                field = field_class(
                    choices=choices,
                    required=required,
                    initial=initial,
                    widget=StaticSelect2(),
                )
            else:
                field_class = CSVMultipleChoiceField if for_csv_import else forms.MultipleChoiceField
                field = field_class(choices=choices, required=required, initial=initial, widget=StaticSelect2Multiple())

        field.model = self
        if label is not None:
            field.label = label
        else:
            field.label = str(self)

        if self.description:
            # Avoid script injection and similar attacks! Output HTML but only accept Markdown as input
            field.help_text = render_markdown(self.description)

        return field

    def to_filter_form_field(self, lookup_expr="exact", *args, **kwargs):
        """Return a filter form field suitable for filtering a CustomField's value for an object."""
        form_field = self.to_form_field(*args, **kwargs, for_filter_form=True)
        # We would handle type selection differently because: If lookup_type is not the same as exact, use MultiValueCharInput
        if self.type == CustomFieldTypeChoices.TYPE_SELECT:
            if lookup_expr not in ["exact", "contains"]:
                form_field.widget = MultiValueCharInput()
        return form_field

    def validate(self, value, enforce_required=True):
        """
        Validate a value according to the field's type validation rules.

        Returns the value, possibly cleaned up
        """
        if value not in [None, "", []]:
            # Validate text field
            if self.type in CustomFieldTypeChoices.TEXT_LIKE_TYPES:
                if not isinstance(value, str):
                    raise ValidationError("Value must be a string")
                if self.validation_minimum is not None and len(value) < self.validation_minimum:
                    raise ValidationError(f"Value must be at least {self.validation_minimum} characters in length")
                if self.validation_maximum is not None and len(value) > self.validation_maximum:
                    raise ValidationError(f"Value must not exceed {self.validation_maximum} characters in length")
                if self.validation_regex and not regex_search(self.validation_regex, value):
                    raise ValidationError(f"Value must match regex '{self.validation_regex}'")

            # Validate JSON
            elif self.type == CustomFieldTypeChoices.TYPE_JSON:
                if self.validation_regex or self.validation_minimum is not None or self.validation_maximum is not None:
                    json_value = json.dumps(value)
                    if self.validation_minimum is not None and len(json_value) < self.validation_minimum:
                        raise ValidationError(f"Value must be at least {self.validation_minimum} characters in length")
                    if self.validation_maximum is not None and len(json_value) > self.validation_maximum:
                        raise ValidationError(f"Value must not exceed {self.validation_maximum} characters in length")
                    if self.validation_regex and not regex_search(self.validation_regex, json_value):
                        raise ValidationError(f"Value must match regex '{self.validation_regex}'")

            # Validate integer
            elif self.type == CustomFieldTypeChoices.TYPE_INTEGER:
                try:
                    value = int(value)
                except ValueError as err:
                    raise ValidationError("Value must be an integer.") from err
                if self.validation_minimum is not None and value < self.validation_minimum:
                    raise ValidationError(f"Value must be at least {self.validation_minimum}")
                if self.validation_maximum is not None and value > self.validation_maximum:
                    raise ValidationError(f"Value must not exceed {self.validation_maximum}")

            # Validate boolean
            elif self.type == CustomFieldTypeChoices.TYPE_BOOLEAN:
                try:
                    value = is_truthy(value)
                except ValueError as exc:
                    raise ValidationError("Value must be true or false.") from exc

            # Validate date
            elif self.type == CustomFieldTypeChoices.TYPE_DATE:
                if not isinstance(value, date):
                    try:
                        datetime.strptime(value, "%Y-%m-%d")
                    except ValueError as err:
                        raise ValidationError("Date values must be in the format YYYY-MM-DD.") from err

            # Validate datetime
            elif self.type == CustomFieldTypeChoices.TYPE_DATETIME:
                if not isinstance(value, datetime):
                    try:
                        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                    except ValueError as err:
                        raise ValidationError("DateTime values must be in ISO 8601 format.") from err
                if value.tzinfo:
                    value = value.astimezone(datetime_timezone.utc)
                else:
                    value = value.replace(tzinfo=datetime_timezone.utc)
                return value.strftime("%Y-%m-%dT%H:%M:%SZ")

            # Validate selected choice
            elif self.type == CustomFieldTypeChoices.TYPE_SELECT:
                if value not in self.choices:
                    raise ValidationError(f"Invalid choice ({value}). Available choices are: {', '.join(self.choices)}")

            elif self.type == CustomFieldTypeChoices.TYPE_MULTISELECT:
                if isinstance(value, str):
                    value = value.split(",")
                if not set(value).issubset(self.choices):
                    raise ValidationError(
                        f"Invalid choice(s) ({value}). Available choices are: {', '.join(self.choices)}"
                    )

        elif self.required and enforce_required:
            raise ValidationError("Required field cannot be empty.")

        return value

    def delete(self, *args, **kwargs):
        """
        Handle the cleanup of old custom field data when a CustomField is deleted.
        """
        content_types = set(self.content_types.values_list("pk", flat=True))

        super().delete(*args, **kwargs)

        if content_types:
            # Circular Import
            from nautobot.core.jobs import DeleteCustomFieldData
            from nautobot.extras.customfields import enqueue_custom_field_job

            enqueue_custom_field_job(
                DeleteCustomFieldData,
                field_key=self.key,
                content_types=list(content_types),
            )

    def add_prefix_to_cf_key(self):
        """
        Add `cf_` prefix to the key for forms and filters usage
        """
        return "cf_" + str(self.key)

    @property
    def scope_filter_model_class(self):
        """
        Property to fetch model class from first content types assigned to this field.
        """
        return self.content_types.all()[0].model_class()

    @property
    def scope_filter_prefixed(self):
        """
        Property to get the scope filter data with `scope-` prefix for forms usage.
        """
        if self.scope_filter:
            return {f"scope-{name}": value for name, value in self.scope_filter.items()}
        return {}

    def should_render(self, instance: Model) -> bool:
        """
        This method is responsible for checking if custom field should be visible on instance DetailView,
        according to the filters set in `self.scope_filter`.

        Show field if:
        - there is no `scope_filter` set
        - `scope_filter` fields match all values from `instance` field,
        checked by running queryset with PK and filterset based on `scope_filter`
        - there is no filterset class for this model
        - stored `scope_filter` data is invalid and will cause form errors

        Hide field if queryset with applied PK and `scope_filter` field won't be found.
        """
        if not self.scope_filter:
            return True

        model_class = instance.__class__
        filterset_class = get_filterset_for_model(model_class)
        if not filterset_class:
            logger.warning(
                f"Custom field {self} has `scope_filter` set, but there is no `filterset_class` for {model_class._meta.label}"
            )
            return True

        filterset = filterset_class(
            data=self.scope_filter,
            queryset=model_class.objects.filter(pk=instance.pk),
        )
        filterset_form = filterset.form

        if not filterset_form.is_valid():
            logger.warning(
                f"Custom field {self} has `scope_filter` set, but stored data is not valid: {filterset_form.errors.as_text()}"
            )
            return True

        return filterset.qs.exists()

    def set_scope_filter(self, form_data):
        """
        Set all desired fields from `form_data` into `scope_filter` dict.

        Args:
            form_data (dict): Dictionary of filter parameters, generally from a filter form's cleaned data.
        """
        model_class = self.scope_filter_model_class
        filterset_class = get_filterset_for_model(model_class)

        new_filter_dict = build_filter_dict_from_filterset(filterset_class, form_data)
        self.scope_filter = new_filter_dict


@extras_features(
    "graphql",
    "webhooks",
)
class CustomFieldChoice(BaseModel, ChangeLoggedModel):
    """
    The custom field choice is used to store the possible set of values for a selection type custom field
    """

    custom_field = models.ForeignKey(
        to="extras.CustomField",
        on_delete=models.CASCADE,
        related_name="custom_field_choices",
        limit_choices_to=models.Q(type__in=list(CustomFieldTypeChoices.SELECTION_TYPES)),
    )
    value = models.CharField(max_length=CHARFIELD_MAX_LENGTH)
    weight = models.PositiveSmallIntegerField(default=100, help_text="Higher weights appear later in the list")

    documentation_static_path = "docs/user-guide/platform-functionality/customfield.html"
    is_metadata_associable_model = False

    class Meta:
        ordering = ["custom_field", "weight", "value"]
        unique_together = ["custom_field", "value"]

    def __str__(self):
        return self.value

    def clean(self):
        if self.custom_field.type not in CustomFieldTypeChoices.SELECTION_TYPES:
            raise ValidationError("Custom field choices can only be assigned to selection fields.")

        if self.custom_field.validation_minimum is not None and len(self.value) < self.custom_field.validation_minimum:
            raise ValidationError(f"Value must be at least {self.custom_field.validation_minimum} characters long.")
        if self.custom_field.validation_maximum is not None and len(self.value) > self.custom_field.validation_maximum:
            raise ValidationError(f"Value must not exceed {self.custom_field.validation_maximum} characters long.")

        if self.custom_field.validation_regex and not regex_search(self.custom_field.validation_regex, self.value):
            raise ValidationError(f"Value must match regex {self.custom_field.validation_regex} got {self.value}.")

    def save(self, *args, **kwargs):
        """
        When a custom field choice is saved, perform logic that will update data across all custom field data.
        """
        if self.present_in_database:
            database_object = self.__class__.objects.get(pk=self.pk)
        else:
            database_object = self

        super().save(*args, **kwargs)

        if self.value != database_object.value:
            # Circular Import
            from nautobot.core.jobs import UpdateCustomFieldChoiceData
            from nautobot.extras.customfields import enqueue_custom_field_job

            enqueue_custom_field_job(
                UpdateCustomFieldChoiceData,
                field=str(self.custom_field.pk),
                old_value=database_object.value,
                new_value=self.value,
            )

    def delete(self, *args, **kwargs):
        """
        When a custom field choice is deleted, remove references to in custom field data
        """
        if self.custom_field.default:
            # Cannot delete the choice if it is the default value.
            if self.custom_field.type == CustomFieldTypeChoices.TYPE_SELECT and self.custom_field.default == self.value:
                raise models.ProtectedError(
                    msg="Cannot delete this choice because it is the default value for the field.",
                    protected_objects=[self],  # TODO: should this be self.field instead?
                )
            elif self.value in self.custom_field.default:
                raise models.ProtectedError(
                    msg="Cannot delete this choice because it is one of the default values for the field.",
                    protected_objects=[self],  # TODO: should this be self.field instead?
                )

        if self.custom_field.type == CustomFieldTypeChoices.TYPE_SELECT:
            # Check if this value is in active use in a select field
            for ct in self.custom_field.content_types.all():
                model = ct.model_class()
                if model.objects.filter(**{f"_custom_field_data__{self.custom_field.key}": self.value}).exists():
                    raise models.ProtectedError(
                        msg="Cannot delete this choice because it is in active use.",
                        protected_objects=[self],  # TODO should this be model.objects.filter(...) instead?
                    )

        else:
            # Check if this value is in active use in a multi-select field
            for ct in self.custom_field.content_types.all():
                model = ct.model_class()
                if model.objects.filter(
                    **{f"_custom_field_data__{self.custom_field.key}__contains": self.value}
                ).exists():
                    raise models.ProtectedError(
                        msg="Cannot delete this choice because it is in active use.",
                        protected_objects=[self],  # TODO should this be model.objects.filter(...) instead?
                    )

        super().delete(*args, **kwargs)

    def to_objectchange(self, action, related_object=None, **kwargs):
        # Annotate the parent field
        try:
            field = self.custom_field
        except ObjectDoesNotExist:
            # The parent field has already been deleted
            field = None

        return super().to_objectchange(action, related_object=field, **kwargs)
