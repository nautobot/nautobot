import datetime
from io import BytesIO
import logging
import urllib.parse

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import FieldError, ImproperlyConfigured, ValidationError
from django.db.models import ForeignKey
from django.http import QueryDict
from django.template import Template
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django_tables2 import RequestConfig
from prometheus_client import REGISTRY
from prometheus_client.utils import floatToGoString
from rest_framework import exceptions, serializers

from nautobot.core.api.fields import ChoiceField, ContentTypeField, TimeZoneSerializerField
from nautobot.core.api.parsers import NautobotCSVParser
from nautobot.core.models.utils import is_taggable
from nautobot.core.utils.data import is_uuid
from nautobot.core.utils.filtering import get_filter_field_label
from nautobot.core.utils.lookup import (
    get_created_and_last_updated_usernames_for_model,
    get_filterset_for_model,
    get_form_for_model,
    get_view_for_model,
)
from nautobot.core.utils.requests import mock_wsgi_request, normalize_querydict
from nautobot.core.views.paginator import EnhancedPaginator, get_paginate_count
from nautobot.extras.models import SavedView
from nautobot.extras.tables import AssociatedContactsTable, DynamicGroupTable, ObjectMetadataTable
from nautobot.extras.utils import get_saved_view_or_none

logger = logging.getLogger(__name__)

METRICS_CACHE_KEY = "nautobot_app_metrics_cache"
OVERVIEW_TEMPLATE = "components/htmx/overview.html"
# For each bulk action, the view type to pass to get_view_for_model() and the `action` value to set on
# that view before calling its alter_queryset(). For any other action, the model's list view is used
# ("List", "list").
BULK_VIEW_SCOPE_BY_ACTION = {
    "delete": ("BulkDelete", "bulk_destroy"),
    "change": ("BulkEdit", "bulk_update"),
}
always_generated_metrics = [
    "nautobot_app_metrics_processing_ms"  # Always generate this metric to track the processing time of Nautobot App metrics, improved with caching.
]


def check_filter_for_display(filters, field_name, values, prefix=None):
    """
    Return any additional context data for the template.

    Args:
        filters (dict): The filters of a desired FilterSet
        field_name (str): The name of the filter to get a label for and lookup values
        values (list[str]): List of strings that may be PKs to look up
        prefix (str): Prefix for the fields

    Returns:
        (dict): A dict containing:
            - name: (str) Field name
            - display: (str) Resolved field name, whether that's a field label or fallback to inputted `field_name` if label unavailable
            - values: (list) List of dictionaries with the same `name` and `display` keys
    """
    values = values if isinstance(values, (list, tuple)) else [values]
    values = [v if v != "null" else None for v in values]

    filters_field_name = field_name
    if prefix is not None:
        filters_field_name = field_name.removeprefix(f"{prefix}-")

    resolved_filter = {
        "name": field_name,
        "display": field_name,
        "values": [{"name": value, "display": value} for value in values],
    }

    if filters_field_name not in filters.keys():
        return resolved_filter

    filter_field = filters[filters_field_name]

    resolved_filter["display"] = get_filter_field_label(filter_field)

    if len(values) == 0 or not hasattr(filter_field, "queryset") or not is_uuid(values[0]):
        return resolved_filter
    else:
        try:
            new_values = []
            for value in filter_field.queryset.filter(pk__in=values):
                new_values.append({"name": str(value.pk), "display": getattr(value, "display", str(value))})
            resolved_filter["values"] = new_values
        except (FieldError, AttributeError):
            pass

    return resolved_filter


# 2.2 TODO: remove this method as it's no longer used in core.
def csv_format(data):
    """
    Convert the given list of data to a CSV row string.

    Encapsulate any data which contains a comma within double quotes.

    Obsolete, as CSV rendering in Nautobot core is now handled by nautobot.core.api.renderers.NautobotCSVRenderer.
    """
    csv = []
    for value in data:
        # Represent None or False with empty string
        if value is None or value is False:
            csv.append("")
            continue

        # Convert dates to ISO format
        if isinstance(value, (datetime.date, datetime.datetime)):
            value = value.isoformat()

        # Force conversion to string first so we can check for any commas
        if not isinstance(value, str):
            value = f"{value}"

        # Double-quote the value if it contains a comma or line break
        if "," in value or "\n" in value:
            value = value.replace('"', '""')  # Escape double-quotes
            csv.append(f'"{value}"')
        else:
            csv.append(f"{value}")

    return ",".join(csv)


def get_obj_from_context(context, key=None):
    """From the given context, return the `object` that is in the context.

    If a key is specified, return the value for that key.
    Otherwise return the value for either of the keys `"obj"` or `"object"` as default behavior.
    """
    if key is not None:
        return context.get(key)
    return context.get("obj") or context.get("object")


def borrow_extras_fields(create_form, model_form):
    """Borrow a model form's "extras" fields onto a bulk-create form, in place.

    The form used for `name_pattern`/`label_pattern` bulk component creation is a plain form that does not
    declare the "extras" fields (custom fields, relationships, object note, dynamic groups); those are
    added dynamically to the per-instance model form. Copy them -- and the `custom_fields`/`relationships`
    grouping metadata that the extras template renders panels from -- onto the create form, so they render
    and validate on the single create form and flow through its `cleaned_data`.

    Shared by `nautobot.core.views.generic.ComponentCreateView` and
    `nautobot.dcim.views.ComponentCreateViewMixin`.
    """
    for attr in ("custom_fields", "relationships"):
        setattr(create_form, attr, list(getattr(model_form, attr, [])))
    extras_field_names = [
        *getattr(model_form, "custom_fields", []),
        *getattr(model_form, "relationships", []),
        "object_note",
        "dynamic_groups",
    ]
    for name in extras_field_names:
        # `name in model_form.fields` skips extras the model doesn't support (e.g. no object_note/dynamic_groups).
        if name in model_form.fields:
            create_form.fields[name] = model_form.fields[name]


def get_csv_form_fields_from_serializer_class(serializer_class):
    """From the given serializer class, build a list of field dicts suitable for rendering in the CSV import form."""
    serializer = serializer_class(context={"request": None, "depth": 0})
    fields = []
    # Every mark_safe() call in this function receives a string that we write ourselves and know to be safe,
    # so mark_safe() is used correctly here.
    for field_name, field in serializer.fields.items():
        if field.read_only:
            continue
        if field_name == "custom_fields":
            from nautobot.extras.choices import CustomFieldTypeChoices
            from nautobot.extras.models import CustomField

            cfs = CustomField.objects.get_for_model(serializer_class.Meta.model, get_queryset=False)
            for cf in cfs:
                cf_form_field = cf.to_form_field(set_initial=False)
                field_info = {
                    "name": cf.add_prefix_to_cf_key(),
                    "required": cf_form_field.required,
                    "foreign_key": False,
                    "label": cf_form_field.label,
                    "help_text": cf_form_field.help_text,
                }
                if cf.type == CustomFieldTypeChoices.TYPE_BOOLEAN:
                    field_info["format"] = mark_safe("<code>true</code> or <code>false</code>")
                elif cf.type == CustomFieldTypeChoices.TYPE_DATE:
                    field_info["format"] = mark_safe("<code>YYYY-MM-DD</code>")
                elif cf.type == CustomFieldTypeChoices.TYPE_DATETIME:
                    field_info["format"] = mark_safe("<code>YYYY-MM-DDThh:mm:ssZ</code>")
                elif cf.type == CustomFieldTypeChoices.TYPE_SELECT:
                    field_info["choices"] = {value: value for value in cf.choices}
                elif cf.type == CustomFieldTypeChoices.TYPE_MULTISELECT:
                    field_info["format"] = mark_safe('<code>"value,value"</code>')
                    field_info["choices"] = {value: value for value in cf.choices}
                fields.append(field_info)
            continue

        field_info = {
            "name": field_name,
            "required": field.required,
            "foreign_key": False,
            "label": field.label,
            "help_text": field.help_text,
        }
        if isinstance(field, serializers.BooleanField):
            field_info["format"] = mark_safe("<code>true</code> or <code>false</code>")
        elif isinstance(field, serializers.DateField):
            field_info["format"] = mark_safe("<code>YYYY-MM-DD</code>")
        elif isinstance(field, TimeZoneSerializerField):
            field_info["format"] = mark_safe(
                '<a href="https://en.wikipedia.org/wiki/List_of_tz_database_time_zones">available options</a>'
            )
        elif isinstance(field, serializers.ManyRelatedField):
            if field.field_name == "tags":
                field_info["format"] = mark_safe('<code>"name,name"</code> or <code>"UUID,UUID"</code>')
            elif isinstance(field.child_relation, ContentTypeField):
                field_info["format"] = mark_safe('<code>"app_label.model,app_label.model"</code>')
            else:
                field_info["foreign_key"] = field.child_relation.queryset.model._meta.label_lower
                field_info["format"] = mark_safe('<code>"UUID,UUID"</code> or combination of fields')
        elif isinstance(field, serializers.RelatedField):
            if isinstance(field, ContentTypeField):
                field_info["format"] = mark_safe("<code>app_label.model</code>")
            else:
                field_info["foreign_key"] = field.queryset.model._meta.label_lower
                field_info["format"] = mark_safe("<code>UUID</code> or combination of fields")
        elif isinstance(field, (serializers.ListField, serializers.MultipleChoiceField)):
            field_info["format"] = mark_safe('<code>"value,value"</code>')
        elif isinstance(field, (serializers.DictField, serializers.JSONField)):
            pass  # Not trivial to specify a format as it could be a JSON dict or a comma-separated string

        if isinstance(field, ChoiceField):
            field_info["choices"] = field.choices

        fields.append(field_info)

    # Move all required fields to the start of the list
    # TODO this ordering should be defined by the serializer instead...
    fields = sorted(fields, key=lambda info: 1 if info["required"] else 2)
    return fields


def import_csv_helper(*, request, form, serializer_class):
    field_name = "csv_file" if request.FILES else "csv_data"
    csvtext = form.cleaned_data[field_name]
    try:
        data = NautobotCSVParser().parse(
            stream=BytesIO(csvtext.encode("utf-8")),
            parser_context={"request": request, "serializer_class": serializer_class},
        )
        new_objs = []
        validation_failed = False
        for row, entry in enumerate(data, start=1):
            serializer = serializer_class(data=entry, context={"request": request})
            if serializer.is_valid():
                new_objs.append(serializer.save())
            else:
                validation_failed = True
                for field, err in serializer.errors.items():
                    form.add_error(field_name, f"Row {row}: {field}: {err[0]}")
    except exceptions.ParseError as exc:
        validation_failed = True
        form.add_error(None, str(exc))

    if validation_failed:
        raise ValidationError("")

    return new_objs


def handle_protectederror(obj_list, request, e):
    """
    Generate a user-friendly error message in response to a ProtectedError exception.
    """
    protected_objects = list(e.protected_objects)
    protected_count = len(protected_objects) if len(protected_objects) <= 50 else "More than 50"
    err_message = format_html(
        str(e.args[0]) if e.args else "Unable to delete <strong>{}</strong>. {} dependent objects were found: ",
        ", ".join(str(obj) for obj in obj_list),
        protected_count,
    )

    # Format objects based on whether they have a detail view/absolute url
    objects_with_absolute_url = []
    objects_without_absolute_url = []
    # Append dependent objects to error message
    for dependent in protected_objects[:50]:
        try:
            dependent.get_absolute_url()
            objects_with_absolute_url.append(dependent)
        except AttributeError:
            objects_without_absolute_url.append(dependent)

    err_message += format_html_join(
        ", ",
        '<a href="{}">{}</a>',
        ((dependent.get_absolute_url(), dependent) for dependent in objects_with_absolute_url),
    )
    if objects_with_absolute_url and objects_without_absolute_url:
        err_message += format_html(", ")
    err_message += format_html_join(
        ", ",
        "<span>{}</span>",
        ((dependent,) for dependent in objects_without_absolute_url),
    )

    messages.error(request, err_message)


def prepare_cloned_fields(instance):
    """
    Compile an object's `clone_fields` list into a string of URL query parameters. Tags are automatically cloned where
    applicable.
    """
    form_class = get_form_for_model(instance)
    form = form_class(instance=instance) if form_class is not None else None
    params = []
    for field_name in getattr(instance, "clone_fields", []):
        field = instance._meta.get_field(field_name)
        field_value = field.value_from_object(instance)

        # For foreign-key fields, if the ModelForm's field has a defined `to_field_name`,
        # use that field from the related object instead of its PK.
        # Example: Location.parent, LocationForm().fields["parent"].to_field_name = "name", so use name rather than PK.
        if isinstance(field, ForeignKey):
            related_object = getattr(instance, field_name)
            if (
                related_object is not None
                and form is not None
                and field_name in form.fields
                and hasattr(form.fields[field_name], "to_field_name")
                and form.fields[field_name].to_field_name is not None
            ):
                field_value = getattr(related_object, form.fields[field_name].to_field_name)

        # Swap out False with URL-friendly value
        if field_value is False:
            field_value = ""

        # Handle M2M fields or lists
        if hasattr(field_value, "all") and callable(field_value.all):
            # This is a manager for a M2M relationship
            for related_obj in field_value.all():
                item_value = getattr(related_obj, "pk", str(related_obj))  # pk or str()
                params.append((field_name, item_value))
        # This is likely a list from another type of field
        elif isinstance(field_value, list):
            for fv in field_value:
                item_value = getattr(fv, "pk", str(fv))  # pk or str()
                params.append((field_name, item_value))
        # Omit empty values
        elif field_value not in (None, ""):
            params.append((field_name, field_value))

    # Copy tags
    if is_taggable(instance):
        for tag in instance.tags.all():
            params.append(("tags", tag.pk))

    # Encode the parameters into a URL query string
    param_string = urllib.parse.urlencode(params)

    return param_string


def get_add_another_url(request, obj=None):
    """Return the URL of the current view, to redirect to after a "Create and Add Another" form submission.

    The URL is built by reversing the name of the URL pattern that the request resolved to, rather than copied from
    the request, so that the URL can only point to one of this server's own views. For that reason, the view must be
    served from a named URL pattern. The request's query string is kept, so that the parameters that the form was
    opened with, such as a parent object to add components to or a `return_url`, also applies to the next object.

    Args:
        request (HttpRequest): The form submission.
        obj (Model): The object just created. If it has `clone_fields`, their values replace any values for those
            fields in the query string, to pre-populate the next form. If a field is empty on `obj`, it is omitted
            entirely from the resulting query string, since an empty query parameter would have no effect.

    Returns:
        (str): The URL path and query string.

    Raises:
        NoReverseMatch: if the view is served from a URL pattern that has no name.
    """
    match = request.resolver_match
    url = reverse(match.view_name, args=match.args, kwargs=match.kwargs)
    params = request.GET.copy()
    if obj is not None and hasattr(obj, "clone_fields"):
        # `prepare_cloned_fields` omits empty values, so first remove from the query string every key that it can set.
        for key in [*obj.clone_fields, *(["tags"] if is_taggable(obj) else [])]:
            params.pop(key, None)
        cloned = QueryDict(prepare_cloned_fields(obj))
        for key in cloned:
            params.setlist(key, cloned.getlist(key))
    if params:
        url = f"{url}?{params.urlencode()}"
    return url


def view_changes_not_saved(request, view, current_saved_view):
    """
    Compare request.GET's query dict with the configuration stored on the current saved view
    If there is any configuration different, return True
    If every configuration is the same, return False
    """
    if current_saved_view is None:
        return True
    query_dict = request.GET.dict()

    if "table_changes_pending" in query_dict or "all_filters_removed" in query_dict:
        return True
    per_page = int(query_dict.get("per_page", 0))
    if per_page and per_page != current_saved_view.config.get("pagination_count"):
        return True
    sort = request.GET.getlist("sort", [])
    if sort and sort != current_saved_view.config.get("sort_order", []):
        return True
    query_dict_keys = sorted(list(query_dict.keys()))
    for param in view.non_filter_params:
        if param in query_dict_keys:
            query_dict_keys.remove(param)
    filter_params = current_saved_view.config.get("filter_params", {})

    if query_dict_keys:
        if set(query_dict_keys) != set(filter_params.keys()):
            return True
        for key, value in filter_params.items():
            if set(value) != set(request.GET.getlist(key)):
                return True
    return False


def get_overview(object_detail_content, overview_fields=None, overview_html=None, overview_template_name=None):
    """Determine what an object's overview should display, if anything.

    HTML and field data are resolved lazily by the `resolve_overview` template tag, so that they are given the
    context Django builds at render time rather than one assembled here.
    """
    declared = [kwarg for kwarg in (overview_fields, overview_html, overview_template_name) if kwarg is not None]
    if len(declared) > 1:
        raise ImproperlyConfigured(
            "Only one of overview_fields, overview_html, or overview_template_name can be given at a time"
        )

    if overview_template_name is not None:
        return {"template": OVERVIEW_TEMPLATE, "overview_template_name": overview_template_name}

    if overview_html is not None:

        def render_overview_html(context):
            return Template(overview_html).render(context)

        render_overview_html.do_not_call_in_templates = True

        return {"template": OVERVIEW_TEMPLATE, "overview_html": render_overview_html}

    def resolve_overview(context):
        from nautobot.core.ui.object_detail import get_overview_panel, ObjectFieldsPanel  # Avoid circular import

        if overview_fields is not None:
            # This panel is never displayed. It acts only as the field data and rendering engine, so that
            # explicitly declared fields render identically to the panel resolved below.
            panel = ObjectFieldsPanel(
                weight=100,
                fields=list(overview_fields),
                key_transforms={
                    field: spec["key_transform"]
                    for field, spec in overview_fields.items()
                    if (spec or {}).get("key_transform")
                },
                value_transforms={
                    field: spec["value_transforms"]
                    for field, spec in overview_fields.items()
                    if (spec or {}).get("value_transforms")
                },
            )
        else:
            panel = get_overview_panel(object_detail_content, context)

        if panel is None:
            return None

        overview = []
        for key, value in panel.get_data(context).items():
            if value_display := panel.render_value(key, value, context):
                overview.append((panel.render_key(key, value, context), value_display))

        return overview

    resolve_overview.do_not_call_in_templates = True

    return {"template": OVERVIEW_TEMPLATE, "overview": resolve_overview}


def has_overview(model):
    """Determine whether the given model's view can produce an overview, without resolving one."""
    from nautobot.core.ui.object_detail import get_overview_panel  # Avoid circular import
    from nautobot.core.views.mixins import ObjectOverviewViewMixin  # Avoid circular import

    view = get_view_for_model(model)
    if view is None or not issubclass(view, ObjectOverviewViewMixin):
        return False

    for overview_attribute in (view.overview_template_name, view.overview_html, view.overview_fields):
        if overview_attribute is not None:
            return bool(overview_attribute)

    return get_overview_panel(getattr(view, "object_detail_content", None)) is not None


def common_detail_view_context(request, instance):
    """Additional template context for object detail views, shared by both ObjectView and NautobotHTMLRenderer."""
    context = {}

    created_by, last_updated_by = get_created_and_last_updated_usernames_for_model(instance)
    context["created_by"] = created_by
    context["last_updated_by"] = last_updated_by
    context["detail"] = True

    if getattr(instance, "is_contact_associable_model", False):
        paginate = {"paginator_class": EnhancedPaginator, "per_page": get_paginate_count(request)}
        associations = instance.associated_contacts.restrict(request.user, "view").order_by("role__name")
        associations_table = AssociatedContactsTable(associations, orderable=False)
        RequestConfig(request, paginate).configure(associations_table)
        associations_table.columns.show("pk")
        context["associated_contacts_table"] = associations_table
    else:
        context["associated_contacts_table"] = None

    if getattr(instance, "is_dynamic_group_associable_model", False):
        paginate = {"paginator_class": EnhancedPaginator, "per_page": get_paginate_count(request)}
        dynamic_groups = instance.dynamic_groups.restrict(request.user, "view")
        dynamic_groups_table = DynamicGroupTable(dynamic_groups, orderable=False)
        dynamic_groups_table.columns.hide("content_type")
        RequestConfig(request, paginate).configure(dynamic_groups_table)
        # dynamic_groups_table.columns.show("pk")  # we don't have any supported bulk ops here presently
        context["associated_dynamic_groups_table"] = dynamic_groups_table
    else:
        context["associated_dynamic_groups_table"] = None

    if getattr(instance, "is_metadata_associable_model", False):
        paginate = {"paginator_class": EnhancedPaginator, "per_page": get_paginate_count(request)}
        object_metadata = instance.associated_object_metadata.restrict(request.user, "view").order_by(
            "metadata_type", "scoped_fields"
        )
        object_metadata_table = ObjectMetadataTable(object_metadata, orderable=False)
        object_metadata_table.columns.hide("assigned_object")
        RequestConfig(request, paginate).configure(object_metadata_table)
        context["associated_object_metadata_table"] = object_metadata_table
    else:
        context["associated_object_metadata_table"] = None

    return context


def get_all_saved_views_for_user(user):
    """
    Get the SavedViews across all list views that the user is permitted to see.

    Users with the `extras.view_savedview` permission can see all SavedViews; other users can see
    only shared SavedViews and SavedViews they own.

    Args:
        user (User): The user to retrieve SavedViews for; may be an `AnonymousUser`.

    Returns:
        (QuerySet[SavedView]): The permitted SavedViews, ordered by name, deferred to `pk`, `name` and `view`.
    """
    # We are not using .restrict(request.user, "view") here
    # User should be able to see any saved view that he has the list view access to.
    saved_views = SavedView.objects.order_by("name").only("pk", "name", "view")
    if user.has_perms(["extras.view_savedview"]):
        return saved_views

    shared_saved_views = saved_views.filter(is_shared=True)
    if user.is_authenticated:
        return shared_saved_views | saved_views.filter(owner=user)

    return shared_saved_views


def get_saved_views_for_user(user, list_url):
    """
    Get the SavedViews for the given list view that the user is permitted to see.

    Users with the `extras.view_savedview` permission can see all SavedViews for the list view.
    Other users can see only shared SavedViews and SavedViews they own.

    Args:
        user (User): The user to retrieve SavedViews for; may be an `AnonymousUser`.
        list_url (str): The list view name, for example `"dcim:device_list"`.

    Returns:
        (QuerySet[SavedView]): The permitted SavedViews, ordered by name, deferred to `pk` and `name`.
    """
    return get_all_saved_views_for_user(user).filter(view=list_url).only("pk", "name")


def is_metrics_experimental_caching_enabled():
    """Return True if METRICS_EXPERIMENTAL_CACHING_DURATION is set to a positive integer."""
    return settings.METRICS_EXPERIMENTAL_CACHING_DURATION > 0


def generate_latest_with_cache(registry=REGISTRY):
    """A vendored version of prometheus_client.generate_latest that caches Nautobot App metrics."""

    def sample_line(line):
        if line.labels:
            labelstr = "{{{0}}}".format(
                ",".join(
                    [
                        '{}="{}"'.format(k, v.replace("\\", r"\\").replace("\n", r"\n").replace('"', r"\""))
                        for k, v in sorted(line.labels.items())
                    ]
                )
            )
        else:
            labelstr = ""
        timestamp = ""
        if line.timestamp is not None:
            # Convert to milliseconds.
            timestamp = f" {int(float(line.timestamp) * 1000):d}"
        return f"{line.name}{labelstr} {floatToGoString(line.value)}{timestamp}\n"

    cached_lines = []
    output = []
    # NOTE: In the original prometheus_client code the lines are written to output directly,
    # here we are going to cache some lines so we need to build each metric's output separately.
    # So instead of `output.append(line)` we do
    # `this_metric_output.append(line)` and then `output.extend(this_metric_output)`
    for metric in registry.collect():
        this_metric_output = []
        try:
            mname = metric.name
            mtype = metric.type
            # Munging from OpenMetrics into Prometheus format.
            if mtype == "counter":
                mname = mname + "_total"
            elif mtype == "info":
                mname = mname + "_info"
                mtype = "gauge"
            elif mtype == "stateset":
                mtype = "gauge"
            elif mtype == "gaugehistogram":
                # A gauge histogram is really a gauge,
                # but this captures the structure better.
                mtype = "histogram"
            elif mtype == "unknown":
                mtype = "untyped"

            this_metric_output.append(
                "# HELP {} {}\n".format(mname, metric.documentation.replace("\\", r"\\").replace("\n", r"\n"))
            )
            this_metric_output.append(f"# TYPE {mname} {mtype}\n")

            om_samples = {}
            for s in metric.samples:
                for suffix in ["_created", "_gsum", "_gcount"]:
                    if s.name == metric.name + suffix:
                        # OpenMetrics specific sample, put in a gauge at the end.
                        om_samples.setdefault(suffix, []).append(sample_line(s))
                        break
                else:
                    this_metric_output.append(sample_line(s))
        except Exception as exception:
            exception.args = (exception.args or ("",)) + (metric,)
            raise

        for suffix, lines in sorted(om_samples.items()):
            this_metric_output.append(
                "# HELP {}{} {}\n".format(
                    metric.name, suffix, metric.documentation.replace("\\", r"\\").replace("\n", r"\n")
                )
            )
            this_metric_output.append(f"# TYPE {metric.name}{suffix} gauge\n")
            this_metric_output.extend(lines)

        # BEGIN Nautobot-specific logic
        # If the metric name starts with nautobot_, we cache the lines
        if metric.name.startswith("nautobot_") and metric.name not in always_generated_metrics:
            cached_lines.extend(this_metric_output)
        # END Nautobot-specific logic

        # Always add the metric output to the final output
        output.extend(this_metric_output)

    # BEGIN Nautobot-specific logic
    # Add in any previously cached metrics.
    # Note that this is mutually-exclusive with the above block, that is to say,
    # either cached_lines will be populated OR collector.local_cache will be populated,
    # never both at the same time.
    for collector in registry._collector_to_names:
        # This is to avoid a race condition where between the time to collect the metrics and
        # the time to generate the output, the cache is expired and we miss some metrics.
        if hasattr(collector, "local_cache") and collector.local_cache:
            output.extend(collector.local_cache)
            del collector.local_cache  # avoid re-using stale data on next call

    # If we have any cached lines, and the cache is empty or expired, update the cache.
    if cached_lines and not cache.get(METRICS_CACHE_KEY):
        cache.set(METRICS_CACHE_KEY, cached_lines, timeout=settings.METRICS_EXPERIMENTAL_CACHING_DURATION)
    # END Nautobot-specific logic

    return "".join(output).encode("utf-8")


def get_bulk_queryset_from_view(
    user,
    content_type,
    filter_query_params,
    pk_list,
    saved_view_id,
    action,
    delete_all=None,
    edit_all=None,
    log=None,
    is_all=None,
    view_type=None,
    view_action=None,
):
    """
    Return a queryset for bulk operations based on the provided parameters.

    Args:
        user: The user performing the bulk operation.
        content_type: The ContentType of the model on which the bulk operation is being performed.
        filter_query_params: A dictionary of filter parameters to apply to the queryset as produced by convert_querydict_to_dict(request.GET).
        pk_list: A list of primary keys to include, when not using a filter.
        saved_view_id: (Optional) UUID of a saved view to apply additional filters from.
        action: The permission that the user must have on the objects, such as "view", "change" or "delete".
        delete_all: Boolean indicating whether a "delete" action applies to all (filtered) objects rather than pk_list.
            Retained for backward compatibility. New callers should pass `is_all` instead.
        edit_all: Boolean indicating whether a "change" action applies to all (filtered) objects rather than pk_list.
            Retained for backward compatibility. New callers should pass `is_all` instead.
        log: (Optional) Logger to use; defaults to this module's logger.
        is_all: Boolean indicating whether the action applies to all (filtered) objects rather than pk_list. Takes
            precedence over `delete_all` and `edit_all`.
        view_type: (Optional) The view type to pass to `get_view_for_model`, for example "List" or
            "BulkEdit". If not given, the value for `action` in `BULK_VIEW_SCOPE_BY_ACTION` is used, or "List"
            for any other action.
        view_action: (Optional) The `action` value to set on that view before calling its `alter_queryset()`,
            for example "list" or "bulk_update". If not given, the value for `action` in
            `BULK_VIEW_SCOPE_BY_ACTION` is used, or "list" for any other action.

    Returns:
        A Django queryset representing the objects to be affected by the bulk operation.

    Notes:
        Start
        ├── !is_all and pk_list: Return queryset filtered by pk_list
        ├── !is_all and !pk_list: Return empty queryset
        ├── is_all and !saved_view_id and !filter_query_params: Return all objects
        ├── is_all and filter_query_params: Return queryset filtered by filter_query_params
        ├── is_all and saved_view_id: Return queryset filtered by saved_view_filter_params
        ├── is_all and not saved_view_id: Return queryset filtered by saved_view_filter_params
        └── else: raise RuntimeError
    """
    model = content_type.model_class()
    if not log:
        log = logger

    if is_all is None:
        if action == "delete":
            is_all = delete_all
        elif action == "change":
            is_all = edit_all
        if is_all is None:
            raise RuntimeError(
                f"No scope given for action {action}, got: delete_all={delete_all}, edit_all={edit_all}, is_all=None"
            )

    default_view_type, default_view_action = BULK_VIEW_SCOPE_BY_ACTION.get(action, ("List", "list"))
    if view_type is None:
        view_type = default_view_type
    if view_action is None:
        view_action = default_view_action

    # The view_class is determined from model on purpose, as view_class the view as a param, will not work
    # with a job. It is better to be consistent with each with sending the same params that will
    # always be available from to the confirmation page and to the job.
    view_class = get_view_for_model(model, view_type=view_type)

    if not view_class:
        raise RuntimeError(f"No view found for model {model} to determine base queryset.")

    # Reconstruct a job-safe synthetic request from the (already serializable) params so that the view's
    # alter_queryset() runs identically whether we're called from a UI view (request exists) or from a
    # background system Job (no request/view instance exists). This ensures implicit view scoping applied
    # by alter_queryset() is respected during bulk operations rather than silently dropped.
    get_params = QueryDict(mutable=True)
    for key, values in (filter_query_params or {}).items():
        values = values if isinstance(values, (list, tuple)) else [values]
        get_params.setlist(key, [str(value) for value in values])
    synthetic_request = mock_wsgi_request(user=user)
    synthetic_request.GET = get_params

    def scoped_queryset(scoping_view_class):
        """Instantiate the given view and return its alter_queryset() result using the synthetic request."""
        scoping_view = scoping_view_class()
        scoping_view.request = synthetic_request
        # Set the UI action that get_action() maps to the permission in `action` (for example "bulk_destroy"
        # maps to "delete"), so that the view's alter_queryset() restricts by the same permission.
        scoping_view.action = view_action
        scoping_view.kwargs = {}
        return scoping_view.alter_queryset(synthetic_request)

    if hasattr(view_class, "alter_queryset"):
        # Case: NautobotUIViewSet
        queryset = scoped_queryset(view_class)
    else:
        # Case: a view without alter_queryset(), such as a legacy BulkDeleteView/BulkEditView
        list_view_class = get_view_for_model(model, view_type="List")
        if list_view_class is not None and hasattr(list_view_class, "alter_queryset"):
            # Case: Legacy list view (ObjectListView) with alter_queryset
            queryset = scoped_queryset(list_view_class)
        else:
            # Case: Legacy list view (ObjectListView) without alter_queryset
            queryset = view_class.queryset
    queryset = queryset.restrict(user, action)

    # The form actually sends the pks and the "all" parameter, so seeing pk_list by itself is not
    # sufficient to determine if we are filtering by pk_list or by all. We need to see is_all=False.
    if not is_all and pk_list:
        log.debug("Filtering by PK list")
        return queryset.filter(pk__in=pk_list)

    # Should this ever happen?
    if not is_all and not pk_list:
        log.debug("Filtering by None, as no PKs provided for bulk operation, returning empty queryset")
        return queryset.none()

    filterset_class = get_filterset_for_model(model)

    if not filterset_class:
        log.debug(f"No filterset_class found for model {model}, returning all objects")
        return queryset

    filter_query_params = normalize_querydict(filter_query_params, filterset=filterset_class())
    log.debug(f"Normalized filter_query_params: {filter_query_params}")

    # The query params when you manually delete filters from the UI include on the saved view filter
    # set the flag all_filters_removed to true. If that is the case, we ignore the saved view below, by setting it
    # to None here
    if filter_query_params.get("all_filters_removed"):
        log.debug("The `all_filters_removed` flag is set, ignoring saved view")
        saved_view_id = None
        filter_query_params.pop("all_filters_removed")

    new_filter_query_params = {}

    filterset = filterset_class()
    for key, value in filter_query_params.items():
        if filterset.filters.get(key) is not None:
            new_filter_query_params[key] = value
        else:
            log.debug(f"Query parameter `{key}` not found in `{filterset_class}`, discarding it")
    filter_query_params = new_filter_query_params

    # short circuit if no filtering is needed
    if is_all and not saved_view_id and not filter_query_params:
        log.debug("No filters or saved view specified, returning all objects")
        return queryset

    # This covers if there is a filter and a saved view, as when you have both,
    # the saved view filters show up in the query params or the url.
    if is_all and filter_query_params:
        log.debug(f"Filtering by parameters: {filter_query_params}")
        inner_queryset = filterset_class(filter_query_params, queryset).qs.values("pk")
        # We take this approach because filterset.qs has already applied .distinct(),
        # and performing a .delete directly on a queryset with .distinct applied is not allowed.
        return queryset.filter(pk__in=inner_queryset)

    saved_view_filter_params = {}
    if saved_view_id:
        saved_view_obj = get_saved_view_or_none(saved_view_id)
        if saved_view_obj is None:
            # Fail closed: a bulk action scoped to a Saved View we cannot resolve should not act on anything.
            return queryset.none()
        saved_view_filter_params = saved_view_obj.config.get("filter_params", {})

    # This covers the case where there is a saved view but no additional filter parameters.
    if is_all and saved_view_filter_params:
        log.debug(f"Filtering by saved view parameters: {saved_view_filter_params}")
        inner_queryset = filterset_class(saved_view_filter_params, queryset).qs.values("pk")
        # We take this approach because filterset.qs has already applied .distinct(),
        # and performing a .delete directly on a queryset with .distinct applied is not allowed.
        return queryset.filter(pk__in=inner_queryset)

    # short circuit if no filtering is applied with a saved view
    if is_all and not saved_view_filter_params:
        log.debug("Saved view with no filters specified, returning all objects")
        return queryset

    # This should be unreachable code.
    log.debug("No valid operation found to generate bulk queryset.")
    raise RuntimeError("No valid operation found to generate bulk queryset.")


def _is_exportable_path(serializer_class, path, *, user, logger=None):  # pylint: disable=redefined-outer-name
    """Whether an export can actually emit this field path, for this user.

    The same check an explicit selection gets, applied per path so that one unusable column is dropped
    rather than taking a whole derived selection down with it.
    """
    from nautobot.core.api.import_export import validate_field_paths

    try:
        validate_field_paths(serializer_class, [path], user=user)
    except ValueError as exc:
        if logger is not None:
            logger.debug("Cannot export `%s`: %s", path, exc)
        return False
    return True


def get_list_view_export_paths(model, *, user, saved_view=None, table_changes_pending=False, logger=None):  # pylint: disable=redefined-outer-name
    """The columns a model's list view is displaying, as export field paths.

    The table is built the way the list view builds it -- from the saved view in use, else the user's own
    stored table configuration, else the table's default columns -- so this is the same set of columns, in
    the same order, that the user is looking at.

    Not every column is exportable: row selection and action buttons are not data at all, and a computed
    field or related-object count is a displayed value with no serializer field behind it. Those are
    reported rather than silently dropped, since what was asked for is the view.

    Used by the export field picker's "match the list view" button; the export itself takes an explicit
    field selection, so this is resolved while someone is looking at it rather than at run time.

    Args:
        model: The model whose list view is in question.
        user: The user whose table configuration and permissions apply.
        saved_view (SavedView, optional): The saved view the list view is displaying, if any.
        table_changes_pending (bool): Whether the list view has unsaved table configuration changes.
        logger (Logger, optional): Where to record, at debug level, each path that cannot be exported.

    Returns:
        tuple: `(paths, omitted)` -- the exportable field paths in the order the view shows them, and the
            names of the columns with no exportable equivalent. `paths` is None if the model has no table
            class at all, and empty if none of its columns can be exported.
    """
    from nautobot.core.api.utils import get_serializer_for_model
    from nautobot.core.utils.lookup import get_table_for_model

    table_class = get_table_for_model(model)
    if table_class is None:
        return None, []

    table = table_class(
        model.objects.none(),
        user=user,
        saved_view=saved_view,
        table_changes_pending=table_changes_pending,
    )
    serializer_class = get_serializer_for_model(model)
    paths, omitted = [], []
    for column, path in table.serializer_paths_by_visible_column(serializer_class).items():
        if path is None or not _is_exportable_path(serializer_class, path, user=user, logger=logger):
            omitted.append(column)
        elif path not in paths:
            # Two columns can map to the same field; a selection names each field once.
            paths.append(path)
    return paths, omitted
