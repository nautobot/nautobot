import contextlib
from enum import Enum
import itertools
import logging

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db.models import Prefetch, Q, QuerySet
from django.db.models.fields.related import ForeignKey, RelatedField
from django.db.models.fields.reverse_related import ManyToOneRel
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.http import urlencode
from django.utils.safestring import mark_safe
from django.utils.text import Truncator
import django_tables2
from django_tables2.data import TableData, TableQuerysetData
from django_tables2.rows import BoundRows
from django_tables2.utils import Accessor

from nautobot.core.models.querysets import count_related
from nautobot.core.templatetags import helpers
from nautobot.core.utils.lookup import get_model_for_view_name, get_related_field_for_models, get_route_for_model
from nautobot.core.utils.querysets import maybe_prefetch_related, maybe_select_related
from nautobot.extras import choices, models

logger = logging.getLogger(__name__)


def _linked_count_to_attr(lookup):
    """Derive the `Prefetch(to_attr=...)` name used by `LinkedCountColumn` for a (possibly nested) lookup.

    Django forbids `__` in a `to_attr`, so a nested lookup like `"interfaces__device"` becomes
    `"interfaces_device_list"`. A non-nested lookup like `"interfaces"` becomes `"interfaces_list"`.
    """
    return lookup.replace("__", "_") + "_list"


class BaseTable(django_tables2.Table):
    """
    Default table for object lists.
    """

    class RowOverviewsVisibility(Enum):
        """Whether a table renders the per-row button that expands the row to reveal the object's overview.

        Attributes:
            HIDE (str): Never render the button (value: "hide").
            SHOW (str): Always render the button (value: "show").
            TABLE_DEFAULT (str): Leave the decision to the table's `Meta.show_row_overviews` (value: "table_default").
        """

        HIDE = "hide"
        SHOW = "show"
        TABLE_DEFAULT = "table_default"

    class Meta:
        attrs = {
            "class": "table table-hover nb-table-headings",
        }
        default = helpers.HTML_NONE
        show_row_overviews = True

    def __init__(
        self,
        *args,
        table_changes_pending=False,
        saved_view=None,
        user=None,
        hide_hierarchy_ui=False,
        order_by=None,
        orderable=None,
        row_attrs=None,
        data_transform_callback=None,
        configurable=False,
        sticky_headers=False,
        is_object_embedded_search_results=False,
        row_overviews_visibility=RowOverviewsVisibility.HIDE,
        **kwargs,
    ):
        """
        Instantiate a BaseTable.

        Args:
            *args (list, optional): Passed through to django_tables2.Table
            table_changes_pending (bool): TODO
            saved_view (SavedView, optional): TODO
            user (User, optional): Personalize table display for the given user (optional)
            hide_hierarchy_ui (bool): Whether to display or hide hierarchy indentation of nested objects.
            order_by (list, optional): Field(s) to sort by
            orderable (bool, optional): Enable/disable column ordering on this table.
            row_attrs (dict, optional): Add custom html attributes to the table rows. Allows custom HTML attributes to
                be specified which will be added to the ``<tr>`` tag of the rendered table.
            data_transform_callback (function, optional): A function that takes the given `data` as an input and
                returns new data. Runs after all of the queryset auto-optimization performed by this class.
                Used for example in IPAM views to inject "fake" records for "available" Prefixes, IPAddresses, or VLANs.
            configurable (bool): Include cog wheel icon with "Table Configuration" form; this arg is ignored when
                `is_object_embedded_search_results` is set to `True`.
            sticky_headers (bool): Pin the table's column headers to the top of the page while the page is scrolled.
                This arg is ignored when `is_object_embedded_search_results` is set to `True`.
            is_object_embedded_search_results (bool): When set to `True` disable table configuration and sorting, render
                columns unaffected by any user configuration, with static order and visibility.
            row_overviews_visibility (RowOverviewsVisibility): Whether to include a per-row button that expands the
                row to reveal the object's overview. Defaults to `HIDE`, opting out regardless of `Meta`. Pass
                `TABLE_DEFAULT` to defer to the table's `Meta.show_row_overviews`, which tables that expand their
                rows to children instead set to `False`.
            **kwargs (dict, optional): Passed through to django_tables2.Table
        Warning:
            Do not modify/set the `base_columns` attribute after BaseTable class is instantiated.
            Do not modify/set the `base_columns` attribute after calling super().__init__() of BaseTable class.
        """
        # Add custom field columns
        model = self._meta.model

        if getattr(model, "is_dynamic_group_associable_model", False):
            self.base_columns["dynamic_group_count"] = LinkedCountColumn(
                viewname="extras:dynamicgroup_list",
                url_params={"member_id": "pk"},
                verbose_name="Dynamic Groups",
                reverse_lookup="static_group_associations__associated_object_id",
            )

        for cf in models.CustomField.objects.get_for_model(model, get_queryset=False):
            name = cf.add_prefix_to_cf_key()
            self.base_columns[name] = CustomFieldColumn(cf)

        for cpf in models.ComputedField.objects.get_for_model(model, get_queryset=False):
            self.base_columns[f"cpf_{cpf.key}"] = ComputedFieldColumn(cpf)

        for relationship in models.Relationship.objects.get_for_model_source(model, get_queryset=False):
            if not relationship.symmetric:
                self.base_columns[f"cr_{relationship.key}_src"] = RelationshipColumn(
                    relationship, side=choices.RelationshipSideChoices.SIDE_SOURCE
                )
            else:
                self.base_columns[f"cr_{relationship.key}_peer"] = RelationshipColumn(
                    relationship, side=choices.RelationshipSideChoices.SIDE_PEER
                )

        for relationship in models.Relationship.objects.get_for_model_destination(model, get_queryset=False):
            if not relationship.symmetric:
                self.base_columns[f"cr_{relationship.key}_dst"] = RelationshipColumn(
                    relationship, side=choices.RelationshipSideChoices.SIDE_DESTINATION
                )
            # symmetric relationships are already handled above in the source_type case

        if order_by is None and saved_view is not None:
            order_by = saved_view.config.get("sort_order", None)

        # Don't show hierarchy if we're sorted
        if order_by is not None and hide_hierarchy_ui is None:
            hide_hierarchy_ui = True

        self.hide_hierarchy_ui = hide_hierarchy_ui

        # Disable table configuration and sorting in object embedded search results, set `hx-get` to handle selection
        if is_object_embedded_search_results:
            configurable = False
            orderable = False
            sticky_headers = False
            if row_attrs is None:
                row_attrs = {}
            row_attrs["hx-get"] = lambda record: record.get_absolute_url(api=True)
            row_attrs["role"] = "button"
            row_attrs["tabindex"] = 0
            row_attrs["onkeydown"] = "if (event.key === 'Enter' || event.key === ' ') { event.currentTarget.click(); }"

        self.configurable = configurable
        self.is_object_embedded_search_results = is_object_embedded_search_results

        if row_overviews_visibility is self.RowOverviewsVisibility.TABLE_DEFAULT:
            show_row_overviews = getattr(self.Meta, "show_row_overviews", True)
        else:
            show_row_overviews = row_overviews_visibility is self.RowOverviewsVisibility.SHOW

        from nautobot.core.views.utils import has_overview  # Avoid circular import through nautobot.extras.tables

        # Overview toggles are relevant only for views with overview endpoints, and embedded search results tables are
        # a special case in which `show_row_overviews` must be disabled regardless of table configuration.
        self.show_row_overviews = show_row_overviews and not is_object_embedded_search_results and has_overview(model)
        if self.show_row_overviews:
            kwargs["extra_columns"] = [
                *kwargs.get("extra_columns", []),
                ("overview", OverviewColumn(url_name=get_route_for_model(model, "overview"))),
            ]

        # Init table
        super().__init__(*args, order_by=order_by, orderable=orderable, row_attrs=row_attrs, **kwargs)

        if sticky_headers:
            self.attrs["class"] = " ".join([self.attrs.get("class", ""), "nb-table-sticky-headers"]).strip()

        if not isinstance(self.data, TableQuerysetData):
            # LinkedCountColumns don't work properly if the data is a list of dicts instead of a queryset,
            # as they rely on a `queryset.annotate()` call to gather the data.
            self.exclude = [
                *self.exclude,
                *[column.name for column in self.columns if isinstance(column.column, LinkedCountColumn)],
            ]

        # Set default empty_text if none was provided
        if self.empty_text is None:
            self.empty_text = f"No {self._meta.model._meta.verbose_name_plural} found"

        # Hide non-default columns
        default_columns = list(getattr(self.Meta, "default_columns", []))
        extra_columns = [c[0] for c in kwargs.get("extra_columns", [])]  # extra_columns is a list of tuples
        if default_columns:
            for column in self.columns:
                if column.name not in default_columns and column.name not in extra_columns:
                    # Hide the column if it is non-default *and* not manually specified as an extra column
                    self.columns.hide(column.name)

        # Apply custom column ordering for SavedView if it is available
        # Takes precedence before user config
        columns = []
        pk = self.base_columns.pop("pk", None)
        actions = self.base_columns.pop("actions", None)
        if is_object_embedded_search_results:
            # Show only the first 3 columns (excluding "pk" and "actions") in their default order in object embedded search results
            static_columns = list(default_columns or self.base_columns)
            # "pk" and "actions" columns are already removed from `base_columns`, but could be present in `default_columns`
            if "pk" in static_columns:
                static_columns.remove("pk")
            if "actions" in static_columns:
                static_columns.remove("actions")
            columns = static_columns[:3]
        elif saved_view is not None and not table_changes_pending:
            view_table_config = saved_view.config.get("table_config", {}).get(f"{self.__class__.__name__}", None)
            if view_table_config is not None:
                columns = view_table_config.get("columns", [])
        else:
            if user is not None and not isinstance(user, AnonymousUser):
                columns = user.get_config(f"tables.{self.__class__.__name__}.columns")
        if columns:
            for name in self.base_columns.keys():
                if name in columns and name not in self.exclude:
                    self.columns.show(name)
                else:
                    self.columns.hide(name)
            self.sequence = [c for c in columns if c in self.base_columns]

        # Always include the overview column, if enabled on the table, right after the PK column
        if self.show_row_overviews:
            with contextlib.suppress(ValueError):
                self.sequence.remove("overview")
            self.sequence.insert(0, "overview")
        # Always include PK and actions columns, if defined on the table, as first and last columns respectively
        if pk:
            with contextlib.suppress(ValueError):
                self.sequence.remove("pk")
            self.base_columns["pk"] = pk
            if not is_object_embedded_search_results:
                # Do not show `"pk"` column in object embedded search results
                self.sequence.insert(0, "pk")
        if actions:
            with contextlib.suppress(ValueError):
                self.sequence.remove("actions")
            self.base_columns["actions"] = actions
            if not is_object_embedded_search_results:
                # Do not show `"actions"` column in object embedded search results
                self.sequence.append("actions")

        # Dynamically update the table's QuerySet to ensure related fields are pre-fetched
        if isinstance(self.data, TableQuerysetData):
            queryset = self.data.data

            if hasattr(queryset, "with_tree_fields") and not self.hide_hierarchy_ui:
                queryset = queryset.with_tree_fields()
            elif hasattr(queryset, "without_tree_fields") and self.hide_hierarchy_ui:
                queryset = queryset.without_tree_fields()

            select_fields = []
            prefetch_fields = []
            count_fields = []
            relationship_peer_lookups = None
            for column in self.columns:
                if not column.visible:
                    continue
                if isinstance(column.column, LinkedCountColumn):
                    column_model = get_model_for_view_name(column.column.viewname)
                    if column_model is None:
                        logger.error("Couldn't find model for %s", column.column.viewname)
                        continue
                    reverse_lookup = column.column.reverse_lookup or next(iter(column.column.url_params.keys()))
                    distinct = column.column.distinct
                    count_fields.append((column.name, column_model, reverse_lookup, distinct))
                    try:
                        lookup = column.column.lookup or get_related_field_for_models(model, column_model).name
                        # `lookup` may be a nested lookup like `"interfaces__device"`; only the first segment is a
                        # field on `model`. The remainder is followed on the related model via select_related below.
                        first_relation, _, remainder = lookup.partition("__")
                        # For some reason get_related_field_for_models(Tag, DynamicGroup) gives a M2M with the name
                        # `dynamicgroup`, which isn't actually a field on Tag. May be a django-taggit issue?
                        # Workaround for now: make sure the field actually exists on the model under this name:
                        getattr(model, first_relation)
                        intermediate_model = model._meta.get_field(first_relation).related_model
                    except (AttributeError, FieldDoesNotExist):
                        # Couldn't resolve the lookup field; skip the display prefetch (the count annotation
                        # below still applies, so the column degrades to a count badge).
                        pass
                    else:
                        # Also attempt to prefetch the first matching record for display - see LinkedCountColumn.
                        # Use order_by() because we don't care about ordering here and it's potentially expensive.
                        related_qs = intermediate_model.objects.order_by()
                        if remainder:
                            # Follow the trailing chain (e.g. `device`) via select_related so the render-time
                            # attribute walk is free.
                            related_qs = related_qs.select_related(remainder)
                        prefetch_fields.append(
                            Prefetch(first_relation, related_qs[:1], to_attr=_linked_count_to_attr(lookup))
                        )
                    continue

                if isinstance(column.column, RelationshipColumn):
                    # Prefetch the associations and their peers once for every relationship column. A peer
                    # prefetch raises on a stale ContentType (an uninstalled App), so then prefetch only the
                    # associations and let those peers resolve per row.
                    if relationship_peer_lookups is None:
                        model_ct = ContentType.objects.get_for_model(model)
                        relationship_peer_lookups = (
                            (
                                "source_for_associations__source",
                                "source_for_associations__destination",
                                "destination_for_associations__source",
                                "destination_for_associations__destination",
                            )
                            if all(
                                ContentType.objects.get_for_id(ct_id).model_class() is not None
                                for relationship in models.Relationship.objects.filter(
                                    Q(source_type=model_ct) | Q(destination_type=model_ct)
                                )
                                for ct_id in (relationship.source_type_id, relationship.destination_type_id)
                            )
                            else ("source_for_associations", "destination_for_associations")
                        )
                    for lookup in relationship_peer_lookups:
                        if lookup not in prefetch_fields:
                            prefetch_fields.append(lookup)
                    continue

                # Walk the accessor, joining leading ForeignKeys and prefetching from the first to-many hop on:
                #   "tenant__tenant_group"            -> select_related("tenant__tenant_group")
                #   "interfaces"                      -> prefetch_related("interfaces")
                #   "interface__ip_addresses"         -> select_related("interface"),
                #                                        prefetch_related("interface__ip_addresses")
                #   "interface__ip_addresses__parent" -> select_related("interface"),
                #                                        prefetch_related("interface__ip_addresses__parent")
                # A reverse many-to-many hop is not followed. BaseTableAccessorWalkTestCase covers each shape.
                column_model = model
                accessor = column.accessor
                select_path = []
                prefetch_path = []
                for field_name in accessor.split(accessor.SEPARATOR):
                    try:
                        field = column_model._meta.get_field(field_name)
                    except FieldDoesNotExist:
                        break
                    if isinstance(field, ForeignKey) and not prefetch_path:
                        # Follow ForeignKeys to the related model via select_related
                        select_path.append(field_name)
                        column_model = field.remote_field.model
                    elif isinstance(field, (RelatedField, ManyToOneRel)):
                        # Follow O2M and M2M relations via prefetch_related, after any ForeignKeys already walked
                        if select_path and not prefetch_path:
                            prefetch_path = [*select_path]
                        prefetch_path.append(field_name)
                        column_model = field.remote_field.model
                    elif isinstance(field, GenericForeignKey) and not select_path:
                        # Can't prefetch beyond a GenericForeignKey
                        prefetch_path.append(field_name)
                        break
                    else:
                        # Need to stop processing once field is not a RelatedField or GFK
                        # Ex: ["_custom_field_data", "tenant_id"] needs to exit
                        # the loop as "tenant_id" would be misidentified as a RelatedField.
                        break
                if select_path:
                    select_fields.append("__".join(select_path))
                if prefetch_path:
                    prefetch_fields.append("__".join(prefetch_path))

            if select_fields:
                queryset = maybe_select_related(queryset, select_fields)

            if prefetch_fields:
                queryset = maybe_prefetch_related(queryset, prefetch_fields)

            if count_fields:
                for column_name, column_model, lookup_name, distinct in count_fields:
                    # Keep the check lazy so the queryset is not evaluated here.
                    if column_name in queryset.query.annotations or hasattr(model, column_name):
                        continue
                    try:
                        logger.debug(
                            "Applying .annotate(%s=count_related(%s, %r, distinct=%s) to %s QuerySet",
                            column_name,
                            column_model.__name__,
                            lookup_name,
                            distinct,
                            model.__name__,
                        )
                        queryset = queryset.annotate(
                            **{column_name: count_related(column_model, lookup_name, distinct=distinct)}
                        )
                    except FieldError:
                        # No error message logged here as the above is *very much* best-effort
                        pass

            self.data.data = queryset

        # TODO: it would be better if we could apply this transformation and the above queryset optimizations
        #       **before** calling super().__init__(), but the current implementation works for now, though inelegant.
        if data_transform_callback is not None:
            self.data = TableData.from_data(data_transform_callback(self.data.data))
            self.data.set_table(self)
            self.rows = BoundRows(data=self.data, table=self, pinned_data=self.pinned_data)

    def get_row_url(self, record):
        """Return the destination for a clickable row, or None if navigation is unavailable."""
        return record.get_absolute_url()

    def before_render(self, request):
        # django-tables2's TemplateColumn replaces the template context's `request` with `table.request`, which is
        # only set by RequestConfig; ensure that column templates can always use `request.path` and the like.
        super().before_render(request)
        self.request = request

    @property
    def configurable_columns(self):
        selected_columns = [
            (name, column.verbose_name)
            for name, column in self.columns.items()
            if name in self.sequence and name not in ["pk", "actions", "overview"]
        ]
        available_columns = [
            (name, column.verbose_name)
            for name, column in self.columns.items()
            if name not in self.sequence and name not in ["pk", "actions", "overview"]
        ]
        return selected_columns + available_columns

    @property
    def visible_columns(self):
        return [name for name, column in self.columns.items() if column.visible and name not in self.exclude]

    # Optional per-table overrides mapping a column name to the serializer field path it exports as
    # (or to None to exclude the column from export field selections entirely).
    column_serializer_field_overrides = {}

    def serializer_paths_by_visible_column(self, serializer_class):
        """
        Map each of this table's visible data columns to its serializer field path, or to None if it has none.

        The mapping is heuristic: a column maps to `accessor.replace(".", "__")` if the head of that path
        is a field of the given serializer, and a custom-field column maps to its own `cf_<key>` name; a
        table may override individual columns via `column_serializer_field_overrides`. Columns with no
        serializer counterpart (buttons, computed fields, relationships, ...) map to None, so that a
        caller can report what it could not carry over; the non-data `pk` and `actions` columns are left
        out of the mapping entirely.

        A `LinkedCountColumn` never maps to its own name, even where the serializer declares a matching
        field, since such a field reads an annotation this table adds for display rather than anything
        stored on the record. It maps instead to the relation it counts, where the serializer exposes
        that relation and `LinkedCountColumn.counted_relation()` can identify it -- so `vrf_count`
        carries the VRFs themselves rather than dropping out. Otherwise it maps to None.

        Returns:
            (dict): `{column_name: serializer_field_path_or_None}`, in column display order.
        """
        # Instantiated the way an export instantiates it, as `validate_field_paths()` also takes care to
        # do: `for_import_export=True` is what makes the opt-in M2M fields readable (see
        # `OptInFieldsMixin._readable_m2m_sources`), and without it every column backed by one of them --
        # the VRFs behind `PrefixTable.vrf_count`, say -- looks unexportable.
        serializer = serializer_class(context={"request": None, "depth": 0}, for_import_export=True)
        serializer_fields = serializer.fields
        paths = {}
        for name in self.visible_columns:
            if name in ("pk", "actions"):
                continue
            if name in self.column_serializer_field_overrides:
                paths[name] = self.column_serializer_field_overrides[name] or None
                continue
            column = self.columns[name].column
            if isinstance(column, LinkedCountColumn):
                # The count itself is unexportable, so carry the relation it counts where there is one
                relation = column.counted_relation(self._meta.model)
                paths[name] = relation if relation in serializer_fields else None
                continue
            if isinstance(column, CustomFieldColumn):
                # A custom-field column renders from the model's `_custom_field_data`, so its accessor is
                # of no use here; an export names the custom field itself, which is the column's own name.
                paths[name] = name
                continue
            accessor = str(self.columns[name].accessor).replace(".", "__")
            head = accessor.split("__", 1)[0]
            paths[name] = accessor if head in serializer_fields else None
        return paths

    def serializer_paths_for_visible_columns(self, serializer_class):
        """
        The serializer field paths of this table's visible columns, for use as a default export field selection.

        Columns with no serializer counterpart are omitted; see `serializer_paths_by_visible_column()`,
        which additionally reports those. Duplicates are collapsed, two columns being able to map to the
        same path, since a field selection names each field once.
        """
        paths = self.serializer_paths_by_visible_column(serializer_class).values()
        return list(dict.fromkeys(path for path in paths if path))

    def add_conditional_prefetch(self, table_field, db_column=None, prefetch=None):
        """Conditionally prefetch the specified database column if the related table field is visible.

        Args:
            table_field (str): Name of the field on the table to check for visibility. Also used as the prefetch field
                               if neither db_column nor prefetch is specified.
            db_column (str): Optionally specify the db column to prefetch. Mutually exclusive with prefetch.
            prefetch (Prefetch): Optionally specify a prefetch object. Mutually exclusive with db_column.
        """
        if db_column and prefetch:
            raise ValueError(
                "BaseTable.add_conditional_prefetch called with both db_column and prefetch, this is not allowed."
            )
        if not db_column:
            db_column = table_field
        if table_field in self.columns and self.columns[table_field].visible and isinstance(self.data.data, QuerySet):
            if prefetch:
                self.data = TableData.from_data(self.data.data.prefetch_related(prefetch))
            else:
                self.data = TableData.from_data(self.data.data.prefetch_related(db_column))
            self.data.set_table(self)
            self.rows = BoundRows(data=self.data, table=self, pinned_data=self.pinned_data)


#
# Table columns
#


class ToggleColumn(django_tables2.CheckBoxColumn):
    """
    Extend CheckBoxColumn to add a "toggle all" checkbox in the column header.
    """

    def __init__(self, *args, **kwargs):
        default = kwargs.pop("default", "")
        visible = kwargs.pop("visible", False)
        if "attrs" not in kwargs:
            kwargs["attrs"] = {
                "input": {
                    "class": "form-check-input nb-form-check-input-sm mt-2",
                    # Accessible name identifying which row this checkbox selects; without one a screen reader
                    # announces an unlabelled checkbox on every row. Resolved per record by `CheckBoxColumn.render`.
                    "aria-label": lambda record: f"Select {record}",
                },
                "td": {"class": "nb-w-0"},
            }
        super().__init__(*args, default=default, visible=visible, **kwargs)

    @property
    def header(self):
        # `title` alone is an unreliable accessible name, so pair it with an explicit `aria-label`.
        return mark_safe(
            '<input type="checkbox" class="toggle form-check-input nb-form-check-input-sm mt-2"'
            ' aria-label="Toggle all rows" title="Toggle all" />'
        )


class OverviewColumn(django_tables2.TemplateColumn):
    """Per-row button that expands the row to reveal the object's overview."""

    template_code = """
    <button
        aria-expanded="false"
        class="btn m-n2 nb-overview-toggle p-2 text-secondary"
        data-nb-overview-row-id="overview-{{ record.pk }}"
        data-nb-title-collapsed="Show details for {{ record }}"
        data-nb-title-expanded="Hide details for {{ record }}"
        hx-get="{% url overview_url_name pk=record.pk %}"
        hx-indicator="closest .table-responsive"
        hx-swap="afterend"
        hx-sync="this:drop"
        hx-target="closest tr"
        hx-trigger="click[this.getAttribute('aria-expanded') === 'false']"
        hx-vals='{"colspan_content": {{ colspan_content }}, "colspan_offset": {{ colspan_offset }}}'
        title="Show details for {{ record }}"
        type="button"
    >
        <span class="visually-hidden">Show details for {{ record }}</span>
        <span aria-hidden="true" class="mdi mdi-unfold-more-horizontal"></span>
    </button>
    """

    def __init__(self, url_name, *args, **kwargs):
        kwargs.setdefault("attrs", {"td": {"class": "nb-w-0"}})
        super().__init__(
            *args,
            template_code=self.template_code,
            extra_context={"overview_url_name": url_name},
            orderable=False,
            verbose_name="",
            **kwargs,
        )

    def get_context_data(self, *, record, table, value, bound_column, **kwargs):
        columns = table.visible_columns
        # `takewhile` stops at the first content column, so only the leading toggle and checkbox cells are counted
        colspan_offset = len(list(itertools.takewhile(lambda name: name in ("overview", "pk"), columns)))
        colspan_content = len(columns) - colspan_offset
        # A configurable table renders an extra cell for the config button, unless the last column is `actions` and
        # hosts the button itself, as in `inc/table.html`
        if table.configurable and columns[-1] != "actions":
            colspan_content += 1
        return {
            **super().get_context_data(record=record, table=table, value=value, bound_column=bound_column, **kwargs),
            "colspan_content": colspan_content,
            "colspan_offset": colspan_offset,
        }


class BooleanColumn(django_tables2.Column):
    """
    Custom implementation of BooleanColumn to render a nicely-formatted checkmark or X icon instead of a Unicode
    character.
    """

    def render(self, value):
        return helpers.render_boolean(value)


class ButtonsColumn(django_tables2.TemplateColumn):
    """
    Render detail, changelog, edit, and delete buttons for an object.

    Args:
        model (type(Model)): Model class to use for calculating URL view names
        prepend_template (Optional[str]): Additional template content to render in the column
        return_url_extra (Optional[str]): String to append to the return URL (e.g. for specifying a tab)
    """

    buttons = ("detail", "changelog", "edit", "delete")
    attrs = {
        "td": {"class": "d-print-none text-end text-nowrap nb-actions nb-w-0"},
        "tf": {"class": "nb-w-0"},
        "th": {"class": "nb-actionable nb-w-0"},
    }
    # Note that braces are escaped to allow for string formatting prior to template rendering
    template_code = """\
{{% if record.present_in_database %}}
    <div class="dropdown">
        <button class="btn dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false">
            <span class="mdi mdi-dots-vertical" aria-hidden="true"></span>
            <span class="visually-hidden">Toggle Dropdown</span>
        </button>
        <ul class="dropdown-menu dropdown-menu-end">
            {prepend_template}
            {{% if "detail" in buttons %}}
                <li>
                    <a href="{{% url '{detail_route}' {pk_field}=record.{pk_field} %}}" class="dropdown-item">
                        <span class="mdi mdi-information-outline" aria-hidden="true"></span>
                        View {verbose_name} details
                    </a>
                </li>
            {{% endif %}}
            {{% if "changelog" in buttons %}}
                <li>
                    <a href="{{% url '{changelog_route}' {pk_field}=record.{pk_field} %}}" class="dropdown-item">
                        <span class="mdi mdi-history me-4" aria-hidden="true"></span>View {verbose_name} change log
                    </a>
                </li>
            {{% endif %}}
            {{% with request.path|default:"" as request_path %}}
                {{% if "edit" in buttons and perms.{app_label}.change_{model_name} %}}
                    <li>
                        <a href="{{% url '{edit_route}' {pk_field}=record.{pk_field} %}}?return_url={{{{ return_url|default:request_path }}}}{{{{ return_url_extra }}}}" class="dropdown-item text-warning">
                            <span class="mdi mdi-pencil me-4" aria-hidden="true"></span>Edit {verbose_name}
                        </a>
                    </li>
                {{% endif %}}
                {{% if "delete" in buttons and perms.{app_label}.delete_{model_name} %}}
                    <li>
                        <a href="{{% url '{delete_route}' {pk_field}=record.{pk_field} %}}?return_url={{{{ return_url|default:request_path }}}}{{{{ return_url_extra }}}}" class="dropdown-item text-danger">
                            <span class="mdi mdi-trash-can-outline me-4" aria-hidden="true"></span>Delete {verbose_name}
                        </a>
                    </li>
                {{% endif %}}
            {{% endwith %}}
        </ul>
    </div>
{{% endif %}}
    """

    def __init__(
        self,
        model,
        *args,
        pk_field="pk",
        buttons=None,
        prepend_template="",
        return_url_extra="",
        **kwargs,
    ):
        if buttons is None:
            buttons = self.buttons
        app_label = model._meta.app_label
        changelog_route = get_route_for_model(model, "changelog")
        edit_route = get_route_for_model(model, "edit")
        delete_route = get_route_for_model(model, "delete")
        detail_route = get_route_for_model(model, "")

        template_code = self.template_code.format(
            app_label=app_label,
            model_name=model._meta.model_name,
            verbose_name=model._meta.verbose_name,
            changelog_route=changelog_route,
            edit_route=edit_route,
            delete_route=delete_route,
            detail_route=detail_route,
            pk_field=pk_field,
            buttons=buttons,
            prepend_template=prepend_template,
        )

        super().__init__(*args, template_code=template_code, **kwargs)

        self.extra_context.update(
            {
                "buttons": buttons,
                "return_url_extra": return_url_extra,
            }
        )

    def header(self):  # pylint: disable=invalid-overridden-method
        return ""


class ApprovalButtonsColumn(django_tables2.TemplateColumn):
    """
    Render detail, changelog, approve, deny, and comment buttons for an approval workflow stage.

    Args:
        model (type(Model)): Model class to use for calculating URL view names
        return_url_extra (Optional[str]): String to append to the return URL (e.g. for specifying a tab)
    """

    buttons = ("detail", "changelog", "comment", "approve", "deny")
    attrs = {"td": {"class": "d-print-none text-end text-nowrap"}}
    template_name = "extras/inc/approval_buttons_column.html"

    def __init__(
        self,
        model,
        *args,
        buttons=None,
        return_url_extra="",
        **kwargs,
    ):
        app_label = model._meta.app_label
        changelog_route = get_route_for_model(model, "changelog")
        approval_route = "extras:approvalworkflowstage_approve"
        comment_route = "extras:approvalworkflowstage_comment"
        deny_route = "extras:approvalworkflowstage_deny"

        super().__init__(*args, template_name=self.template_name, **kwargs)

        self.extra_context.update(
            {
                "buttons": buttons or self.buttons,
                "return_url_extra": return_url_extra,
                "changelog_route": changelog_route,
                "approval_route": approval_route,
                "comment_route": comment_route,
                "deny_route": deny_route,
                "have_permission": f"perms.{app_label}.change_{model._meta.model_name}",
            }
        )

    def render(self, record, table, value, bound_column, **kwargs):
        active_buttons = self.extra_context.get("buttons", self.buttons)
        needs_approval_check = "approve" in active_buttons or "deny" in active_buttons

        can_approve = False

        request = table.context.get("request")
        if needs_approval_check and request and request.user:
            can_approve = (
                request.user.is_superuser
                or record.approval_workflow_stage_definition.approver_group.user_set.filter(id=request.user.id).exists()
            )

        self.extra_context["can_approve"] = can_approve
        return super().render(record, table, value, bound_column, **kwargs)

    def header(self):  # pylint: disable=invalid-overridden-method
        return ""


class ChoiceFieldColumn(django_tables2.Column):
    """
    Render a ChoiceField value inside a <span> indicating a particular CSS class. This is useful for displaying colored
    choices. The CSS class is derived by calling .get_FOO_class() on the row record.
    """

    def render(self, *, record, bound_column, value):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        if value:
            name = bound_column.name
            css_class = getattr(record, f"get_{name}_class")()
            label = getattr(record, f"get_{name}_display")()
            return format_html('<span class="badge bg-{}">{}</span>', css_class, label)
        return self.default


class ColorColumn(django_tables2.Column):
    """
    Display a color (#RRGGBB).
    """

    def render(self, value):
        return format_html('<span class="label nb-color-block" style="background-color: #{}">&nbsp;</span>', value)


class ColoredLabelColumn(django_tables2.TemplateColumn):
    """
    Render a colored label (e.g. for DeviceRoles).
    """

    template_code = """
    {% load helpers %}
    {% if value %}
        <span class="badge" style="color: {{ value.color|fgcolor }}; background-color: #{{ value.color }}">
            {{ value }}
        </span>
    {% else %}
        <span class="text-secondary">&mdash;</span>
    {% endif %}
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, template_code=self.template_code, **kwargs)


class LinkedCountColumn(django_tables2.Column):
    """
    Render a count of related objects linked to a filtered URL, or if a single related object is present, the object.

    Args:
        viewname (str): The list view name to use for URL resolution, for example `"dcim:location_list"`
        url_params (dict, optional): Query parameters to apply to filter the list URL (e.g. `{"vlans": "pk"}` will add
            `?vlans=<record.pk>` to the linked list URL)
        view_kwargs (dict, optional): Additional kwargs to pass to `reverse()` for list URL resolution. Rarely used.
        lookup (str, optional): The field name on the base record that can be used to query the related objects.
            If not specified, `nautobot.core.utils.lookup.get_related_field_for_models()` will be called at render time
            to attempt to intelligently find the appropriate field.
            Nested lookups via `__` are supported (e.g. `"interfaces__device"`): the first segment is prefetched
            and the remaining segments are followed on the related object via `select_related`.
        reverse_lookup (str, optional): The reverse lookup parameter to use to derive the count.
            If not specified, the first key in `url_params` will be implicitly used as the `reverse_lookup` value.
        distinct (bool, optional): Parameter passed through to `count_related()`.
        display_field (str, optional): Name of the field to use when displaying an object rather than just a count.
            This will be passed to hyperlinked_object() as the `field` parameter
            If not specified, it will use the "display" field.
        **kwargs (dict, optional): As the parent Column class.

    Examples:
        ```py
        class VLANTable(..., BaseTable):
            ...
            location_count = LinkedCountColumn(
                # Link for N related locations will be reverse("dcim:location_list") + "?vlans=<record.pk>"
                viewname="dcim:location_list",
                url_params={"vlans": "pk"},
                verbose_name="Locations",
            )
        ```

        ```py
        class CloudNetworkTable(BaseTable):
            ...
            circuit_count = LinkedCountColumn(
                # Link for N related circuits will be reverse("circuits:circuit_list") + "?cloud_network=<record.name>"
                viewname="circuits:circuit_list",
                url_params={"cloud_network": "name"},
                # `reverse_lookup` is rooted on Circuit (the count model); it drives
                # .annotate(circuit_count=count_related(Circuit, "circuit_terminations__cloud_network", distinct=True))
                reverse_lookup="circuit_terminations__cloud_network",
                # `lookup` is the nested lookup rooted on CloudNetwork, used to display the single related circuit
                lookup="circuit_terminations__circuit",
                distinct=True,
                display_field="cid",
                verbose_name="Circuits",
            )
        ```
    """

    def __init__(
        self,
        viewname,
        *args,
        view_kwargs=None,
        url_params=None,
        lookup=None,
        reverse_lookup=None,
        distinct=False,
        default=None,
        display_field="display",
        **kwargs,
    ):
        self.viewname = viewname
        self.lookup = lookup
        self.view_kwargs = view_kwargs or {}
        self.url_params = url_params
        self.reverse_lookup = reverse_lookup or next(iter(url_params.keys()))
        self.distinct = distinct
        self.display_field = display_field
        self.model = get_model_for_view_name(self.viewname)
        super().__init__(*args, default=default, **kwargs)

    def counted_relation(self, model):
        """The name of `model`'s own relation to the objects this column counts, or None if it is not one field.

        A count column stands in for a relation: `PrefixTable.vrf_count` counts what `Prefix.vrfs` holds.
        That makes the relation the natural thing to carry in the column's place where a count itself
        cannot be carried -- an export, whose queryset has no `annotate()` behind the count.

        Returns None unless the relation is a single field of `model`, which rules out a count reached
        through an intermediate model (`CloudNetworkTable.circuit_count`, via circuit terminations) or
        through the static group association machinery (`dynamic_group_count`): there is then no one
        relation for a column to hold.
        """
        lookup = self.lookup or self._derived_lookup(model)
        if not lookup or "__" in lookup:
            return None
        try:
            # The far end of the relation, as the counted model names it: the reverse query name of a
            # forward field, or the field's own name where `lookup` is itself a reverse accessor.
            far_end = model._meta.get_field(lookup).remote_field.name
        except (FieldDoesNotExist, AttributeError):
            return None
        # The two ends must describe the *same* relation. Without this check, a coincidental relation to
        # the counted model gets mistaken for the counted one: `VpnTunnelEndpoint.dynamic_group_count`
        # counts through static group associations, and `get_related_field_for_models()` offers its
        # unrelated `protected_prefixes_dg` M2M, whose members are something else entirely.
        if self.reverse_lookup and self.reverse_lookup != far_end:
            return None
        return lookup

    def _derived_lookup(self, model):
        """The relation from `model` to the counted model, where `lookup` was not given explicitly."""
        if self.model is None:
            return None
        try:
            # Raises if the two models have more than one relation, i.e. if which one is counted is ambiguous
            related_field = get_related_field_for_models(model, self.model)
        except AttributeError:
            return None
        return related_field.name if related_field is not None else None

    def render(self, *, bound_column, record, value):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        related_record = None
        try:
            lookup = self.lookup or get_related_field_for_models(bound_column._table._meta.model, self.model).name
        except AttributeError:
            lookup = None
        if lookup:
            if related_records := getattr(record, _linked_count_to_attr(lookup), None):
                related_record = related_records[0]
                # For a nested lookup like `"interfaces__device"`, walk the trailing chain (`device`) on the
                # prefetched record. select_related (see BaseTable) makes this free; a None mid-chain falls
                # through to the count badge below rather than raising.
                _, _, remainder = lookup.partition("__")
                for part in filter(None, remainder.split("__")):
                    related_record = getattr(related_record, part, None)
                    if related_record is None:
                        break
        url = reverse(self.viewname, kwargs=self.view_kwargs)
        if self.url_params:
            url += "?" + urlencode(
                # Replace None values with `FILTERS_NULL_CHOICE_VALUE` to handle URL parameters correctly
                {k: (getattr(record, v) or settings.FILTERS_NULL_CHOICE_VALUE) for k, v in self.url_params.items()}
            )
        if value > 1:
            return format_html('<a href="{}" class="badge bg-primary">{}</a>', url, value)
        if related_record is not None:
            return helpers.hyperlinked_object(related_record, self.display_field)
        if value == 1:
            return format_html('<a href="{}" class="badge bg-primary">{}</a>', url, value)
        return helpers.placeholder(value)


class TagColumn(django_tables2.TemplateColumn):
    """
    Display a list of tags assigned to the object.
    """

    template_code = """
    {% for tag in value.all %}
        {% include 'utilities/templatetags/tag.html' %}
    {% empty %}
        <span class="text-secondary">&mdash;</span>
    {% endfor %}
    """

    def __init__(self, url_name=None):
        super().__init__(template_code=self.template_code, extra_context={"url_name": url_name})


class ContentTypesColumn(django_tables2.ManyToManyColumn):
    """
    Display a list of `content_types` m2m assigned to an object.

    Args:
        sort_items (bool): Whether to sort by `(app_label, name)`.
        truncate_words (Optional[int]): Number of words at which to truncate, or `None` to disable.
    """

    def __init__(self, sort_items=True, truncate_words=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sort_items = sort_items
        self.truncate_words = truncate_words

    def filter(self, qs):
        """Overload filter to optionally sort items.

        Sorts in Python, since `qs.order_by()` would discard the prefetched content types and query once per row.
        """
        if self.sort_items:
            return sorted(qs.all(), key=lambda content_type: (content_type.app_label, content_type.model))
        return qs.all()

    def render(self, value):
        """Overload render to optionally truncate words."""
        value = super().render(value)
        if self.truncate_words is not None:
            trunc = Truncator(value)
            value = trunc.words(self.truncate_words)
        return value


class ComputedFieldColumn(django_tables2.Column):
    """
    Display computed fields in the appropriate format.
    """

    def __init__(self, computedfield, *args, **kwargs):
        self.computedfield = computedfield
        kwargs["verbose_name"] = computedfield.label
        kwargs["empty_values"] = []
        kwargs["orderable"] = False

        super().__init__(*args, **kwargs)

    def render(self, *, record, table=None):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        model = self.computedfield.content_type.model_class()
        if not isinstance(record, model):
            # Interleaved tables (e.g. Prefix > IP Addresses) can contain rows of other types that this computed
            # field doesn't apply to. Render a placeholder instead of evaluating the template.
            return helpers.placeholder(None)
        # A table has a template context only while the `render_table` template tag renders the table. When code calls
        # this method in any other way, for example directly, the table has no context, and the column renders the
        # value without a user.
        request = getattr(table, "context", {}).get("request")
        value = self.computedfield.render({"obj": record}, user=getattr(request, "user", None))
        if self.computedfield.output_type == choices.ComputedFieldTypeChoices.TYPE_MARKDOWN:
            return helpers.render_markdown(value)
        return value


class CustomFieldColumn(django_tables2.Column):
    """
    Display custom fields in the appropriate format.
    """

    def __init__(self, customfield, *args, **kwargs):
        self.customfield = customfield
        kwargs["accessor"] = Accessor(f"_custom_field_data__{customfield.key}")
        kwargs["verbose_name"] = customfield.label
        if self.customfield.type == choices.CustomFieldTypeChoices.TYPE_MULTISELECT:
            # Add [] to empty_values so when there is no choice populated i.e. [], "—" is returned automatically.
            kwargs.setdefault("empty_values", (None, "", []))

        super().__init__(*args, **kwargs)

    def render(self, *, record, bound_column, value):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        # TODO: this logic could be unified with _ObjectCustomFieldsPanel.render_value
        if self.customfield.type == choices.CustomFieldTypeChoices.TYPE_BOOLEAN and value is not None:
            value = helpers.render_boolean(value)
        elif self.customfield.type == choices.CustomFieldTypeChoices.TYPE_JSON and value is not None:
            value = helpers.render_json(value, pretty_print=True)
        elif self.customfield.type == choices.CustomFieldTypeChoices.TYPE_MARKDOWN and value is not None:
            value = helpers.render_markdown(value)
        elif self.customfield.type == choices.CustomFieldTypeChoices.TYPE_MULTISELECT and value:
            value = format_html_join(" ", '<span class="badge bg-secondary">{}</span>', ((v,) for v in value))
        elif self.customfield.type == choices.CustomFieldTypeChoices.TYPE_SELECT and value is not None:
            value = format_html('<span class="badge bg-secondary">{}</span>', value)
        elif self.customfield.type == choices.CustomFieldTypeChoices.TYPE_URL and value:
            value = format_html('<a href="{}">{}</a>', value, value)
        # else (TEXT, INTEGER, DATE) or None value -- no need to do special rendering

        return value


class RelationshipColumn(django_tables2.Column):
    """
    Display relationship association instances in the appropriate format.
    """

    # Add [] to empty_values so when there is no relationship associations i.e. [], "—" is returned automatically.
    empty_values = (None, "", [])

    def __init__(self, relationship, side, *args, **kwargs):
        self.relationship = relationship
        self.side = side
        self.peer_side = choices.RelationshipSideChoices.OPPOSITE[side]
        kwargs.setdefault("verbose_name", relationship.get_label(side))
        kwargs.setdefault("accessor", Accessor("associations"))
        super().__init__(*args, orderable=False, **kwargs)

    def render(self, *, record, value):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        # Filter the relationship associations by the relationship instance.
        # Since associations accessor returns all the relationship associations regardless of the relationship.
        # Compare by id, since `v.relationship` would fetch the Relationship for each association.
        value = [v for v in value if v.relationship_id == self.relationship.pk]
        if not self.relationship.symmetric:
            if self.side == choices.RelationshipSideChoices.SIDE_SOURCE:
                value = [v for v in value if v.source_id == record.id]
            else:
                value = [v for v in value if v.destination_id == record.id]

        # Handle Symmetric Relationships
        # List `value` could be empty here [] after the filtering from above
        if len(value) < 1:
            return helpers.HTML_NONE

        v = value[0]
        peer = v.get_peer(record)

        # Handle Relationships on the many side.
        if self.relationship.has_many(self.peer_side):
            if peer is not None:
                meta = type(peer)._meta
                name = meta.verbose_name_plural if len(value) > 1 else meta.verbose_name
            else:  # Perhaps a relationship to an uninstalled App's models?
                peer_type = getattr(self.relationship, f"{self.peer_side}_type")
                name = f"{peer_type} object(s)"
            return format_html(
                '<a href="{}?relationship={}&{}_id={}">{} {}</a>',
                reverse("extras:relationshipassociation_list"),
                self.relationship.key,
                self.side,
                record.id,
                len(value),
                name,
            )
        # Handle Relationships on the one side.
        else:
            if peer is not None:
                return format_html('<a href="{}">{}</a>', peer.get_absolute_url(), peer)
            else:
                return format_html("(unknown)")
