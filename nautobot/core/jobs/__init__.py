import codecs
import contextlib
import io
from io import StringIO
import json
import tempfile
import textwrap

from django.apps import apps as global_apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import (
    FieldDoesNotExist,
    MultipleObjectsReturned,
    PermissionDenied,
    ValidationError as DjangoValidationError,
)
from django.db import DatabaseError, transaction
from django.db.models import Prefetch, Q
from django.db.models.constants import LOOKUP_SEP
from django.http import QueryDict
from django.urls import reverse
from rest_framework import exceptions as drf_exceptions
import yaml

from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.api.import_export import (
    build_document_records,
    build_import_metadata,
    expand_relation_paths,
    IMPORT_DOCUMENT_MODEL_KEY,
    IMPORT_DOCUMENT_RECORDS_KEY,
    natural_key_lookups_for,
    validate_field_paths,
)
from nautobot.core.api.parsers import (
    NautobotCSVParser,
    NautobotJSONImportParser,
    NautobotYAMLImportParser,
)
from nautobot.core.api.renderers import NautobotCSVRenderer
from nautobot.core.api.serializers import CSV_NATURAL_KEY_QUERY_CHUNK
from nautobot.core.api.utils import get_serializer_for_model
from nautobot.core.celery import app, register_jobs
from nautobot.core.choices import ImportModeChoices
from nautobot.core.exceptions import AbortTransaction
from nautobot.core.forms.fields import ExportFieldsChoiceField
from nautobot.core.forms.widgets import ExportFieldSelect
from nautobot.core.jobs import import_utils
from nautobot.core.jobs.archive import ArchiveOldRecords
from nautobot.core.jobs.bulk_actions import BulkDeleteObjects, BulkEditObjects
from nautobot.core.jobs.cleanup import LogsCleanup
from nautobot.core.jobs.customfields import (
    CleanupCustomFieldsData,
    DeleteCustomFieldData,
    ProvisionCustomField,
    UpdateCustomFieldChoiceData,
)
from nautobot.core.jobs.groups import RefreshDynamicGroupCacheJobButtonReceiver, RefreshDynamicGroupCaches
from nautobot.core.models.querysets import restrict_queryset
from nautobot.core.models.sensitive_fields import get_sensitive_field_names
from nautobot.core.models.utils import m2m_through_data_fields
from nautobot.core.utils.data import shallow_compare_dict
from nautobot.core.utils.lookup import get_filterset_for_model, get_view_for_model
from nautobot.core.utils.requests import NON_FILTER_PARAMS, resolve_filter_params
from nautobot.data_validation import models
from nautobot.data_validation.custom_validators import (
    BaseValidator,
    get_data_compliance_classes_from_git_repo,
    get_data_compliance_rules_map,
)
from nautobot.extras.datasources import (
    ensure_git_repository,
    git_repository_dry_run,
    refresh_datasource_content,
    refresh_job_code_from_repository,
)
from nautobot.extras.jobs import (
    BooleanVar,
    ChoiceVar,
    FileVar,
    Job,
    MultiChoiceVar,
    MultiObjectVar,
    ObjectVar,
    RunJobTaskFailed,
    StringVar,
    TextVar,
)
from nautobot.extras.models import ExportTemplate, GitRepository
from nautobot.extras.plugins import CustomValidator, ValidationError
from nautobot.extras.registry import registry
from nautobot.extras.utils import FeatureQuery, get_saved_view_or_none

name = "System Jobs"


class GitRepositorySync(Job):
    """
    System job to clone and/or pull a Git repository, then invoke `refresh_datasource_content()`.
    """

    repository = ObjectVar(
        description="Git Repository to pull and refresh",
        label="Git Repository",
        model=GitRepository,
    )

    class Meta:
        name = "Git Repository: Sync"
        description = "Clone and/or pull a Git repository, then refresh data sourced from this repository."
        has_sensitive_variables = False

    def run(self, repository):  # pylint:disable=arguments-differ
        job_result = self.job_result
        user = job_result.user

        self.logger.info(f'Creating/refreshing local copy of Git repository "{repository.name}"...')

        try:
            with transaction.atomic():
                ensure_git_repository(repository, logger=self.logger)
                refresh_datasource_content("extras.gitrepository", repository, user, job_result, delete=False)
                # Given that the above succeeded, tell all workers (including ourself) to call ensure_git_repository()
                app.control.broadcast(
                    "refresh_git_repository", repository_pk=repository.pk, head=repository.current_head
                )
                if job_result.duration:
                    self.logger.info("Repository synchronization completed in %s", job_result.duration)
        except Exception:
            job_result.log("Changes to database records have been reverted.")
            # Re-check-out previous commit if any
            repository.refresh_from_db()
            if repository.current_head:
                job_result.log(f"Attempting to revert local repository clone to commit {repository.current_head}")
                ensure_git_repository(repository, logger=self.logger, head=repository.current_head)
                refresh_job_code_from_repository(repository.slug, ignore_import_errors=True)
            raise


class GitRepositoryDryRun(Job):
    """System Job to perform a dry run on a Git repository."""

    repository = ObjectVar(
        description="Git Repository to dry-run",
        label="Git Repository",
        model=GitRepository,
    )

    class Meta:
        name = "Git Repository: Dry-Run"
        description = "Dry run of Git repository sync - will not update data sourced from this repository."
        has_sensitive_variables = False

    def run(self, repository):  # pylint:disable=arguments-differ
        job_result = self.job_result
        self.logger.info(f'Performing a Dry Run on Git repository "{repository.name}"...')

        try:
            git_repository_dry_run(repository, logger=self.logger)
        finally:
            self.logger.info(f"Repository dry run completed in {job_result.duration}")


class ExportFieldsStringVar(StringVar):
    """The `export_fields` variable of `ExportObjectList`, rendered as an orderable tree of field paths.

    A `StringVar` because its value *is* the comma-separated string the export takes, however it was
    chosen: that is what a caller sends, and it is what the REST API reports as this variable's type, the
    class name being all the API has to go on. Only the rendering is specialized, by
    `ExportFieldsChoiceField`; `min_length`, `max_length` and `regex` have no meaning here.

    Kept to this module rather than offered alongside `StringVar` and friends, since what it enumerates is
    the field graph of whatever content type a *sibling* variable names -- particular to this Job, rather
    than a general shape a Job variable might take.
    """

    form_field = ExportFieldsChoiceField

    def as_field(self):
        field = super().as_field()
        # `ScriptVariable.as_field()` adds Bootstrap's `form-control` to every non-checkbox widget, which
        # styles an input box; the widget renders a list of rows and brings its own classes.
        field.widget.attrs["class"] = field.widget.attrs.get("class", "").replace(" form-control", "")
        # The picker explains the default columns above the tree (`ExportFieldSelect._summary()`); the variable's
        # description, written for REST API and scheduled-Job callers, would only repeat it below.
        field.help_text = ""
        # A persistent HTMX swap target from `render_field`, rebuilt whenever the content type changes.
        # Select2 raises only jQuery events, so the UI bundle's `export-fields.js` re-dispatches a native
        # `change` for this trigger to hear. Set here rather than on the field class: the rebuild renders the field
        # through `render_field` too, and would otherwise nest a second wrapper inside the first.
        field.htmx_attrs = {
            "id": ExportFieldSelect.WRAPPER_ID,
            "hx-get": reverse("export_fields_picker"),
            "hx-trigger": f"change from:{ExportFieldSelect.content_type_selector}",
            "hx-include": ExportFieldSelect.content_type_selector,
            "hx-target": "this",
            "hx-swap": "innerHTML",
        }
        return field


def _require_feature_support(logger, model, feature):
    """Abort unless `model` supports `feature`, which is `"export"` or `"import"`.

    The `query_params` of the `content_type` variable only limit the choices that the UI form lists. Without this
    check, a caller using the REST API or a scheduled Job could pass any content-type, including one for a
    third-party library's model.
    """
    if not FeatureQuery(feature).includes(model):
        logger.error("%s objects do not support %s", model._meta.label_lower, feature)
        raise RunJobTaskFailed(f"The requested content-type does not support {feature}")


class ExportObjectList(Job):
    """System Job to export a list of objects to CSV/JSON/YAML or using an ExportTemplate."""

    content_type = ObjectVar(
        model=ContentType,
        description="Type of objects to export",
        label="Content Type",
        # The `has_serializer` filter is deliberately left out. A model without a serializer can still be exported
        # with an Export Template, because that path renders the template from the queryset and doesn't use a
        # serializer.
        query_params={"can_view": True, "feature": "export"},
    )
    query_string = StringVar(
        description='Filter parameters to apply, in URL query parameter format e.g. "name=test&status=Active"',
        label="Filter Parameters",
        default="",
        required=False,
    )
    export_format = ChoiceVar(
        choices=(
            ("csv", "CSV"),
            ("json", "JSON"),
            ("yaml", "YAML"),
            ("devicetype_library", "devicetype-library YAML"),
        ),
        description="Format to export to if not using an Export Template<br>"
        "(CSV, JSON and YAML are supported for every model; <code>devicetype-library YAML</code> is the "
        "nautobot/devicetype-library interchange format, supported for <code>dcim | device type</code> "
        "and <code>dcim | module type</code>)",
        default="csv",
        required=False,
    )
    export_template = ObjectVar(
        model=ExportTemplate,
        query_params={"content_type": "$content_type"},
        display_field="name",
        description="Export Template to use (if unspecified, will export in the format selected above)",
        label="Export Template",
        default=None,
        required=False,
    )
    export_fields = ExportFieldsStringVar(
        label="Fields to Export",
        default="",
        required=False,
        description="The fields to export, in the order the columns should appear, as a comma-separated "
        "list that may reach into related objects "
        "(e.g. <code>name,status__name,device_type__manufacturer__name</code>). "
        "A field naming a related object exports the fields that identify it. "
        "Leave it empty to export the default columns: each field of the object itself, with related objects "
        "given as the fields that identify them, and any custom fields, but no computed fields, relationships, or "
        "similar opt-in data. Not applicable to Export Templates or devicetype-library YAML exports, which "
        "render their own output.",
    )

    class Meta:
        name = "Export Object List"
        description = "Export a list of objects to CSV/JSON/YAML, or render a specified Export Template."
        has_sensitive_variables = False
        # Exporting large querysets may take substantial processing time
        soft_time_limit = 1800
        time_limit = 2000

    # How many records are serialized at a time; bounds the Job's memory use on a large export.
    export_chunk_size = 1000

    # ---- SHARED (resolved once, consulted by more than one phase below) ----

    def _get_saved_view(self, query_params):
        """The SavedView the launching list view was displaying, if it referenced one that still exists.

        Resolved once per run and passed to each phase that consults it, since a Saved View records the
        whole of a view's configuration: its filters, its sort order, and its table columns.
        """
        saved_view_pk = query_params.get("saved_view")
        if not saved_view_pk:
            return None
        saved_view = get_saved_view_or_none(saved_view_pk)
        if saved_view is None:
            self.logger.warning("Saved view %s not found; exporting without its saved configuration.", saved_view_pk)
        return saved_view

    # ---- RESOLVE QUERYSET (what to export) ----

    def _require_view_permission(self, content_type):
        """Abort unless the user may view the requested content-type."""
        if not self.user.has_perm(f"{content_type.app_label}.view_{content_type.model}"):
            self.logger.error('User "%s" does not have permission to view %s objects', self.user, content_type.model)
            raise PermissionDenied("User does not have view permissions on the requested content-type")

    def _filter_queryset(self, model, queryset, query_params, saved_view):
        """Narrow and order the queryset per `query_params`: the view's filters, then its sort order.

        These are always applied — they are how the launching list view describes what it is showing —
        so an export covers the same records, in the same order, as that view.
        """
        non_filter_params = self._get_non_filter_params(model)
        filterset_class = get_filterset_for_model(model)
        if filterset_class is None:
            # A few exportable models have no FilterSet at all -- `dcim.cablepath`, for one -- and so
            # cannot be narrowed. Sorting still applies, since that needs only the model's own fields.
            self.logger.debug("No filterset class found for `%s`", model._meta.label_lower)
            self._require_no_filters(model, query_params, non_filter_params, saved_view)
            return self._apply_sort(model, queryset, query_params, saved_view)
        self.logger.debug("Found filterset class: `%s`", filterset_class.__name__)
        filter_params = resolve_filter_params(
            query_params,
            non_filter_params,
            filterset_class(),
            # The SavedView is already in hand, so this never needs to look one up.
            lambda: saved_view.config.get("filter_params", {}) if saved_view is not None else {},
        )
        self.logger.debug("Filterset params: `%s`", filter_params)
        filterset = filterset_class(filter_params, queryset)
        if not filterset.is_valid():
            self.logger.error("Invalid filters were specified: %s", filterset.errors)
            raise RunJobTaskFailed("Invalid query_string value for this content_type")
        return self._apply_sort(model, filterset.qs, query_params, saved_view)

    def _get_non_filter_params(self, model):
        """The query parameters the launching list view uses for something other than filtering.

        Anything not on this list is handed to the filterset, so it has to account for the parameters
        that view reads for itself -- `expanded_subtree` on the Prefix and Device list views, say. Taken
        from the view's own declaration rather than assumed, since a Job is otherwise the only consumer
        of a query string that cannot see which view produced it.

        Unioned with `NON_FILTER_PARAMS` rather than replacing it: a view that declares a narrower list
        would otherwise have its `saved_view` parameter passed along as a filter, and unioning can only
        ever strip more parameters, never fewer.
        """
        view_class = get_view_for_model(model, "List")
        return {*NON_FILTER_PARAMS, *getattr(view_class, "non_filter_params", ())}

    def _require_no_filters(self, model, query_params, non_filter_params, saved_view):
        """Abort if filters were asked for that this model has no filterset to apply.

        Exporting everything instead would hand back records the user did not ask for, with only a log
        line to say so -- the same reason an invalid filter fails the Job rather than being dropped.
        """
        requested = [param for param in query_params if param not in non_filter_params and query_params[param]]
        if saved_view is not None and saved_view.config.get("filter_params"):
            requested.extend(saved_view.config["filter_params"])
        if requested:
            self.logger.error(
                "Filters %s were specified, but %s has no filterset to apply them",
                ", ".join(f"`{param}`" for param in sorted(set(requested))),
                model._meta.label_lower,
            )
            raise RunJobTaskFailed("Filters were specified but this content_type has no filterset")

    def _apply_sort(self, model, queryset, query_params, saved_view):
        """Apply the launching view's sort order (best effort).

        A `sort` parameter is the view's own sort; absent one, a saved view sorts by its stored
        `sort_order`, which is how the view itself resolves the two (see `BaseTable.__init__`).

        A sort key that `order_by()` cannot resolve is skipped with a warning rather than failing the
        export: the view's sort is incidental to what the user asked for, and its columns include
        table-only and computed ones that no query can order by.
        """
        sort_params = query_params.getlist("sort")
        if not any(sort_params) and saved_view is not None:
            sort_params = saved_view.config.get("sort_order", [])
        sortable = []
        for sort_param in (param for param in sort_params if param):
            if self._is_sortable(model, sort_param.lstrip("-")):
                sortable.append(sort_param)
            else:
                self.logger.warning("Ignoring sort on `%s`; not a sortable field for this model", sort_param)
        if sortable:
            queryset = queryset.order_by(*sortable)
        return queryset

    @staticmethod
    def _is_sortable(model, field_path):
        """Whether `order_by()` can resolve this field path, following any relations it traverses.

        Every segment is checked, not just the head: `order_by()` validates lazily, at query evaluation,
        so an unresolvable path would otherwise surface as a `FieldError` from deep inside serialization
        rather than as a skipped sort.
        """
        if field_path.startswith("cf_"):
            # Custom fields sort via a JSON-field lookup rather than a field of the model.
            return True
        for segment in field_path.split(LOOKUP_SEP):
            if model is None:
                return False  # a previous segment was not a relation, so there is nothing left to traverse
            if segment == "pk":
                model = None
                continue
            try:
                model = model._meta.get_field(segment).related_model
            except FieldDoesNotExist:
                return False
        return True

    # ---- RESOLVE FIELDS / MATCH (which columns, and the re-import match key) ----

    def _resolve_export_field_paths(self, model, export_fields):
        """Parse and validate the explicit field-selection string (None if no selection was given).

        A path ending at a related object through another is then spelled as that object's natural key, which
        is what it exports; see `expand_relation_paths()`.
        """
        export_field_paths = import_utils.parse_field_name_list(export_fields)
        if export_field_paths:
            try:
                validate_field_paths(get_serializer_for_model(model), export_field_paths, user=self.user)
            except ValueError as exc:
                self.logger.error("%s", exc)
                raise RunJobTaskFailed(str(exc)) from exc
            export_field_paths = expand_relation_paths(model, export_field_paths)
        return export_field_paths

    @staticmethod
    def _get_match_fields(model, export_field_paths=None):
        """
        The model's natural key as match fields, to stamp exports with their own import instructions.

        When an explicit field selection is in effect, the match key is only stamped if the selection
        covers every match field (otherwise a re-import couldn't resolve the key): a related match field is
        covered by selecting it whole, or by selecting every lookup of the related model's natural key.
        """
        serializer_class = get_serializer_for_model(model)
        match_fields = import_utils.natural_key_match_fields(model, serializer_class)
        if match_fields is None:
            return None
        if export_field_paths is not None:
            query_paths = getattr(serializer_class.Meta, "related_field_query_paths", {})
            for match_field in match_fields:
                if match_field in export_field_paths:
                    continue
                related_model = model
                try:
                    for part in query_paths.get(match_field, match_field).split(LOOKUP_SEP):
                        related_model = related_model._meta.get_field(part).related_model
                except (AttributeError, FieldDoesNotExist):
                    # The match field isn't a model field, or its query path passes through a non-relation field
                    return None
                related_lookups = natural_key_lookups_for(related_model)
                if related_lookups is None:
                    # Not a relation, or one to a model without an identifiable natural key
                    return None
                if any(f"{match_field}__{lookup}" not in export_field_paths for lookup in related_lookups):
                    return None
        return match_fields

    # ---- RENDER (normalize to the requested output, then write the file) ----

    @staticmethod
    def _export_filename(model):
        """The branded, extension-less base filename for the export."""
        return f"{settings.BRANDING_PREPENDED_FILENAME}{model._meta.verbose_name_plural.lower().replace(' ', '_')}"

    def _render_export_template(self, export_template, content_type, queryset, filename):
        if export_template.content_type != content_type:
            self.logger.error("ExportTemplate %s doesn't apply to %s", export_template, content_type)
            raise RunJobTaskFailed("ExportTemplate ContentType mismatch")
        self.logger.info(
            "Exporting %d objects via ExportTemplate. This may take some time.",
            queryset.count(),
            extra={"object": export_template},
        )
        try:
            # export_template.render() consumes the whole queryset, so we don't have any way to do a progress bar.
            output = export_template.render(queryset)
        except Exception as err:
            self.logger.error("Error when rendering ExportTemplate: %s", err)
            raise
        if export_template.file_extension:
            filename += f".{export_template.file_extension}"
        self.create_file(filename, output)

    def _render_devicetype_library_yaml(self, queryset, filename):
        # The nautobot/devicetype-library interchange format, via each model's own to_yaml(). Distinct from
        # the generic YAML document: this one is read back by the DeviceType/ModuleType import views rather
        # than by the ImportObjects job, so it is offered as its own export_format choice.
        self.logger.info("Exporting %d objects to devicetype-library YAML. This may take some time.", queryset.count())
        yaml_data = [obj.to_yaml() for obj in queryset]
        self.create_file(filename + ".yaml", "---\n".join(yaml_data))

    def _render_serialized(
        self, export_format, model, content_type, queryset, export_field_paths, match_fields, filename
    ):
        """Serialize the queryset in chunks, writing each as CSV or as part of a JSON/YAML document.

        `record_chunks` is the single normalized structure: lists of the flat, natural-key-flattened rows the
        CSV renderer consumes directly and the JSON/YAML document path reshapes into nested records. The
        queryset stops here — the format renderers only ever see `record_chunks`. Each chunk is written out
        to a temporary file before the next is serialized, so memory use is bounded by the chunk size rather
        than by the size of the export.
        """
        serializer_class = get_serializer_for_model(model)
        self.logger.debug("Found serializer class: `%s`", serializer_class.__name__)
        self.logger.info(
            "Exporting %d objects to %s. This may take some time.", queryset.count(), export_format.upper()
        )
        is_document = export_format in ("json", "yaml")
        record_chunks = self._get_serializer_data(
            model, serializer_class, queryset, for_csv=not is_document, export_field_paths=export_field_paths
        )
        with tempfile.TemporaryFile() as output:
            if not is_document:
                # Explicitly add UTF-8 BOM to the data so that Excel will understand non-ASCII characters correctly...
                output.write(codecs.BOM_UTF8)
            # newline="" so that the CSV writer's own "\r\n" line terminators are written as-is.
            stream = io.TextIOWrapper(output, encoding="utf-8", newline="")
            if is_document:
                extension = self._render_document(
                    stream, export_format, model, content_type, record_chunks, match_fields, export_field_paths
                )
            else:
                extension = self._render_csv(stream, content_type, record_chunks, match_fields, export_field_paths)
            stream.flush()
            # Hand the underlying file back so that closing the wrapper doesn't also close `output`.
            stream.detach()
            self.create_file(f"{filename}.{extension}", output)

    def _get_serializer_data(self, model, serializer_class, queryset, for_csv=True, export_field_paths=None):
        """Serialize the queryset with flat natural-key lookups for related fields, M2M included.

        Both output shapes want the natural-key flattening; only CSV wants values coerced to strings, so
        JSON/YAML asks for `natural_keys` instead and keeps real nulls and lists.

        Yields the serialized records one list of up to `export_chunk_size` at a time. Each chunk is
        serialized from its own `pk__in` queryset, so that the serializer's bulk natural-key lookup and the
        M2M prefetches below cover only that chunk; the chunks are cut from the queryset's own ordering, so
        they come out in that order.
        """
        # `dict.fromkeys` de-duplicates while keeping the order: a `.distinct()` queryset ordered by a related
        # field selects that field alongside the pk, and so may repeat a pk.
        pks = list(dict.fromkeys(queryset.values_list("pk", flat=True)))

        selected_heads = {path.split(LOOKUP_SEP, 1)[0] for path in export_field_paths} if export_field_paths else None

        # select_related the single-valued relations so serializer fields that traverse them (e.g. `display`)
        # don't issue a per-row lookup. Each one is a JOIN in a single statement, so the count is capped for
        # the same reason CSV_NATURAL_KEY_QUERY_CHUNK exists -- MySQL rejects a statement joining more than
        # 61 tables (#8454). Dropping the excess only costs a lazy load, since this is purely an optimization.
        fk_field_names = [
            field.name
            for field in model._meta.fields
            if field.is_relation and (selected_heads is None or field.name in selected_heads)
        ]
        fk_field_names.extend(
            query_path
            for name, query_path in getattr(serializer_class.Meta, "related_field_query_paths", {}).items()
            if selected_heads is None or name in selected_heads
        )
        if fk_field_names:
            queryset = queryset.select_related(*fk_field_names[:CSV_NATURAL_KEY_QUERY_CHUNK])

        # Include M2M fields (represented by member natural keys) and prefetch them so serialization
        # doesn't query per instance; select_related the members' own relations so composite-keyed
        # members (whose natural key spans an FK) don't trigger a nested per-member lookup. Each prefetch
        # is its own statement, so its joins are bounded separately -- but bounded all the same.
        m2m_prefetches = []
        for m2m_field in model._meta.many_to_many:
            if selected_heads is not None and m2m_field.name not in selected_heads:
                continue
            member_fks = [field.name for field in m2m_field.related_model._meta.fields if field.is_relation]
            if member_fks:
                member_queryset = m2m_field.related_model.objects.select_related(
                    *member_fks[:CSV_NATURAL_KEY_QUERY_CHUNK]
                )
                m2m_prefetches.append(Prefetch(m2m_field.name, queryset=member_queryset))
            else:
                m2m_prefetches.append(m2m_field.name)
        if m2m_prefetches:
            queryset = queryset.prefetch_related(*m2m_prefetches)

        # The force_csv=True attribute is a hack, but much easier than trying to construct a valid HttpRequest
        # object from scratch that passes all implicit and explicit assumptions in Django and DRF. `for_import_export`
        # is what makes every M2M field readable; see `OptInFieldsMixin._readable_m2m_sources`.
        context = {"request": None}
        if export_field_paths:
            context["export_fields"] = export_field_paths
        serializer_kwargs = {"context": context, "for_import_export": True, "force_csv": for_csv}
        self._log_lossy_m2m_fields(model, serializer_class(**serializer_kwargs).fields)
        for offset in range(0, len(pks), self.export_chunk_size):
            chunk_queryset = queryset.filter(pk__in=pks[offset : offset + self.export_chunk_size])
            yield serializer_class(chunk_queryset, many=True, **serializer_kwargs).data

    def _log_lossy_m2m_fields(self, model, serializer_fields):
        """Report each exported M2M field whose through model records data this file cannot represent.

        A column of member natural keys says which objects are related but not what the through row says
        about each pairing, so it is readable and diffable but not re-importable. Point at the through
        model, which is exportable and importable as a content type in its own right.
        """
        for m2m_field in model._meta.many_to_many:
            serializer_field = serializer_fields.get(m2m_field.name)
            if serializer_field is None:
                continue
            through = m2m_field.remote_field.through
            data_fields = m2m_through_data_fields(through)
            if not data_fields:
                continue
            data_fields = self._omit_covered_through_fields(model, serializer_field, through, data_fields)
            if data_fields:
                self.logger.info(
                    "`%s` is managed through `%s`, which also records %s. Those values are not part of this "
                    "export; export `%s` as well to capture them.",
                    m2m_field.name,
                    through._meta.label_lower,
                    ", ".join(f"`{field_name}`" for field_name in data_fields),
                    through._meta.label_lower,
                )

    @staticmethod
    def _omit_covered_through_fields(model, serializer_field, through, data_fields):
        """Drop the through fields this column already carries.

        Some serializers point an M2M field at the through model's own rows instead of at the far-side
        objects (`SecretsGroup.secrets` reads `secrets_group_associations`). Those rows render by *their*
        natural key, so any through field that key includes survives the export after all.
        """
        try:
            source_field = model._meta.get_field(serializer_field.source)
        except FieldDoesNotExist:
            return data_fields
        if getattr(source_field, "related_model", None) is not through:
            return data_fields
        covered = set(getattr(through, "natural_key_field_lookups", ()))
        return [field_name for field_name in data_fields if field_name not in covered]

    def _render_document(
        self, stream, export_format, model, content_type, record_chunks, match_fields, export_field_paths
    ):
        """Write the generic JSON/YAML export document to `stream`, one chunk of records at a time.

        The output is exactly what dumping the whole of `build_import_document()` at once would produce; it is
        assembled piecewise only so that no more than one chunk of records is in memory at a time. The
        document format itself lives in nautobot.core.api.import_export, shared with the parsers that read it
        back, so writer and reader stay in lock-step.

        Returns the file extension for `export_format`.
        """
        metadata = build_import_metadata(f"{content_type.app_label}.{content_type.model}", match_fields=match_fields)
        chunks = (
            build_document_records(records, field_order=export_field_paths, model=model) for records in record_chunks
        )
        if export_format == "json":
            # `json.dumps(document, indent=2)`, opened up after the metadata so the records can follow
            stream.write(json.dumps(metadata, indent=2).removesuffix("\n}"))
            stream.write(f',\n  "{IMPORT_DOCUMENT_RECORDS_KEY}": [')
            separator = "\n"
            for chunk in chunks:
                for record in chunk:
                    stream.write(separator + textwrap.indent(json.dumps(record, indent=2, default=str), "    "))
                    separator = ",\n"
            # `separator` is still "\n" only if there were no records at all, which JSON renders as "[]"
            stream.write("]\n}" if separator == "\n" else "\n  ]\n}")
            return "json"
        # PyYAML's block style doesn't indent a sequence nested under a mapping key, so the records list can
        # be dumped as top-level sequences of its own, chunk by chunk, after its key.
        stream.write(yaml.safe_dump(metadata, sort_keys=False))
        stream.write(f"{IMPORT_DOCUMENT_RECORDS_KEY}:")
        empty = True
        for chunk in chunks:
            if not chunk:
                continue
            if empty:
                stream.write("\n")
                empty = False
            # Round-trip through JSON first to reduce DRF's ReturnDict/OrderedDict and other
            # non-primitive values to plain types that yaml.safe_dump can represent.
            stream.write(yaml.safe_dump(json.loads(json.dumps(chunk, default=str)), sort_keys=False))
        if empty:
            stream.write(" []\n")
        return "yaml"

    def _render_csv(self, stream, content_type, record_chunks, match_fields, export_field_paths):
        """Write the generic CSV export to `stream`, one chunk of records at a time; returns the file extension."""
        renderer = NautobotCSVRenderer()
        renderer_context = {}
        if export_field_paths:
            renderer_context["field_order"] = export_field_paths
        # Same metadata the JSON/YAML document declares, rendered as the leading directive row.
        renderer_context["import_directives"] = build_import_metadata(
            f"{content_type.app_label}.{content_type.model}", match_fields=match_fields
        )
        renderer.render_to_stream(stream, record_chunks, renderer_context=renderer_context)
        return "csv"

    def run(
        self,
        *,
        content_type,
        query_string="",
        export_format="csv",
        export_template=None,
        export_fields="",
    ):  # pylint:disable=arguments-differ
        self._require_view_permission(content_type)
        model = content_type.model_class()
        if model is None:
            self.logger.error(
                'Could not find the "%s.%s" data model. Perhaps an app is uninstalled?',
                content_type.app_label,
                content_type.model,
            )
            raise RunJobTaskFailed("Model not found")
        _require_feature_support(self.logger, model, "export")
        query_params = QueryDict(query_string)
        self.logger.debug("Parsed query_params: `%s`", query_params.dict())
        saved_view = self._get_saved_view(query_params)

        # RESOLVE QUERYSET — which records, in what order: whatever the query string says the launching
        # list view was showing. An empty query string is therefore a full export in the model's own order.
        queryset = restrict_queryset(model.objects.all(), self.user, "view")
        queryset = self._filter_queryset(model, queryset, query_params, saved_view)

        filename = self._export_filename(model)

        # ExportTemplate and devicetype-library exports render straight from the queryset and bypass the
        # serializer, so they need no match key — handle them here and return.
        if export_template is not None:
            self._render_export_template(export_template, content_type, queryset, filename)
            return
        if export_format == "devicetype_library":
            # An explicit choice rather than something inferred from the model, so that asking for YAML
            # always gets the standard document and this format is never substituted for it silently.
            if not hasattr(model, "to_yaml"):
                self.logger.error(
                    "%s does not support the devicetype-library format; use YAML for the standard document",
                    content_type,
                )
                raise RunJobTaskFailed(f"{content_type} does not support the devicetype-library format")
            self._render_devicetype_library_yaml(queryset, filename)
            return

        # RESOLVE FIELDS / MATCH — which columns: an explicit selection, else the serializer's default columns.
        # Asking for "the columns of the list view" is a UI gesture rather than an input here: the export
        # field picker fills those in as a selection, so what arrives is always an explicit list.
        export_field_paths = self._resolve_export_field_paths(model, export_fields)
        if export_field_paths:
            self.logger.info("Exporting selected fields: %s", ", ".join(export_field_paths))
        match_fields = self._get_match_fields(model, export_field_paths)

        # RENDER — CSV and JSON/YAML share one normalized serialization, written per-format
        self._render_serialized(
            export_format, model, content_type, queryset, export_field_paths, match_fields, filename
        )


class _RowFailed(Exception):
    """A row of an import failed, its error already logged; the import goes on to the next row."""


class ImportObjects(Job):
    """System Job to import CSV/JSON/YAML data to create and/or update a set of objects."""

    # Custom HTMX job-modal template: the import fields laid out as on the full-page form, plus a link to that
    # form's field reference.
    htmx_template_name = "system_jobs/import_job_form_modal.html"

    content_type = ObjectVar(
        model=ContentType,
        description="Type of objects to import; defaults to the model the data declares for itself, if any.",
        query_params={"can_import": True, "has_serializer": True, "feature": "import"},
        required=False,
    )
    # These variables retain their historical "csv_" names for API and scheduled-job compatibility,
    # but accept CSV, JSON, or YAML data (see import_format).
    csv_data = TextVar(label="Import Data", required=False)
    csv_file = FileVar(label="Import File", required=False)
    import_format = ChoiceVar(
        choices=(("auto", "Auto-detect"), ("csv", "CSV"), ("json", "JSON"), ("yaml", "YAML")),
        label="Format",
        default="auto",
        required=False,
        description="Format of the import data; auto-detected from the file extension or content if not specified.",
    )
    import_mode = ChoiceVar(
        choices=ImportModeChoices.CHOICES,
        label="Import Mode",
        default=ImportModeChoices.CREATE_UPDATE,
        required=False,
        description="<strong>Create/Update</strong> updates the records that match existing ones and creates the "
        "rest. <strong>Create Only</strong> reports an error for each record that matches an existing record, and "
        "<strong>Update Only</strong> reports an error for each record that matches no existing record.",
    )
    match_fields = StringVar(
        label="Match Existing Records On",
        default="",
        required=False,
        description="Optional field name(s), separated by commas or spaces, used to match records in the "
        "import data to existing records (e.g. <code>name serial</code>). Matched records are updated in "
        "place and unmatched records are created, if permitted by the Import Mode. Overrides any "
        "<code>match_fields</code> directive present in the data itself. If neither is specified, records are "
        "matched on the <code>id</code> column if present, otherwise on the model's natural key; rows missing "
        "values for that default match key are treated as unmatched.",
    )
    roll_back_if_error = BooleanVar(
        label="Rollback Changes on Failure",
        required=False,
        default=True,
        description="If an error is encountered when processing any row of data, rollback the entire import such that no data is imported.",
    )
    template_name = "system_jobs/import_objects.html"

    class Meta:
        name = "Import Objects"
        description = "Import (create/update) objects from CSV, JSON, or YAML data."
        has_sensitive_variables = False
        # Importing large files may take substantial processing time
        soft_time_limit = 1800
        time_limit = 2000

    IMPORT_PARSERS = {
        "csv": NautobotCSVParser,
        "json": NautobotJSONImportParser,
        "yaml": NautobotYAMLImportParser,
    }

    def _perform_import_operation(
        self, data, serializer_class, add_queryset, change_queryset, match, *, atomic, import_mode
    ):
        """Run the upsert, optionally wrapped in an atomic transaction.

        When `atomic` is True the whole import runs inside `transaction.atomic()`, and any validation
        failure aborts the transaction so every row is rolled back — the returned lists are empty because
        nothing was committed. When `atomic` is False a `nullcontext` is used instead, so rows that
        imported cleanly persist even if a later row fails validation.
        """
        created_objs = []
        updated_objs = []
        unchanged_objs = []
        validation_failed = False
        rolled_back = False
        transaction_ctx = transaction.atomic() if atomic else contextlib.nullcontext()
        with contextlib.suppress(AbortTransaction):
            with transaction_ctx:
                created_objs, updated_objs, unchanged_objs, validation_failed = self._perform_operation(
                    data, serializer_class, add_queryset, change_queryset, match, import_mode
                )
                if validation_failed and atomic:
                    rolled_back = True
                    raise AbortTransaction
        if rolled_back:
            # All objects created/updated were rolled back, so return empty lists.
            self.logger.warning("Rolling back all %s records.", len(created_objs) + len(updated_objs))
            return [], [], [], validation_failed
        return created_objs, updated_objs, unchanged_objs, validation_failed

    def _perform_operation(self, data, serializer_class, add_queryset, change_queryset, match, import_mode):
        """Import each row in turn, returning `(created_objs, updated_objs, unchanged_objs, validation_failed)`."""
        match_fields, _ = match
        outcomes = {outcome: [] for outcome in import_utils.ImportRowOutcome}
        validation_failed = False
        context = import_utils.import_serializer_context(self.user)
        # Resolves each row's match-field values, as the serializer that saves the row will resolve them
        match_serializer = serializer_class(context=context)
        write_only_fields = import_utils.write_only_field_names(serializer_class)
        if import_mode == ImportModeChoices.CREATE:
            # Collisions are found among the objects the user can see, as they may have no change permission at all
            match_queryset = restrict_queryset(serializer_class.Meta.model.objects.all(), self.user, "view")
        else:
            match_queryset = change_queryset
        for row, entry in enumerate(data, start=1):
            try:
                instance = self._match_row(row, entry, match, match_serializer, match_queryset, import_mode)
                # Taken before validating the row, which sets its values on the instance
                before = import_utils.change_snapshot(serializer_class, instance) if instance is not None else None
                serializer = self._validated_row_serializer(
                    row, entry, instance, match_fields, serializer_class, context
                )
                outcome, obj, diff, write_only_changes = self._save_row(
                    row, serializer, instance, before, add_queryset, change_queryset, match_fields, write_only_fields
                )
            except _RowFailed:
                validation_failed = True
                continue
            self._report_row(row, outcome, obj, before, diff, write_only_changes)
            outcomes[outcome].append(obj)
        return (
            outcomes[import_utils.ImportRowOutcome.CREATED],
            outcomes[import_utils.ImportRowOutcome.UPDATED],
            outcomes[import_utils.ImportRowOutcome.UNCHANGED],
            validation_failed,
        )

    def _match_row(self, row, entry, match, match_serializer, match_queryset, import_mode):
        """The existing object that a row updates, or None if the row is to create one.

        Only objects in `match_queryset` are matched.

        In Update Only or Create/Update mode, that's the existing objects the user may change. In Create/Update mode, a
        row matching an object outside `match_queryset` is created instead, and so might fail on the object's
        uniqueness constraints, if any. In Update Only mode, such a row is reported as matching no existing object.

        In Create Only mode, the objects the user may view are matched, so that a row colliding with one is refused
        even when no uniqueness constraint would refuse it.

        Raises:
            _RowFailed: if the row matches several objects, or can't be matched on match fields the user gave;
                in Create Only mode, if it matches any object; in Update Only mode, if it matches none.
        """
        match_fields, match_fields_source = match
        if not match_fields:
            return None
        try:
            filter_params = import_utils.build_match_filter(entry, match_fields, match_serializer)
            instance = import_utils.find_existing_object(match_queryset, filter_params)
        except MultipleObjectsReturned as exc:
            self.logger.error(
                "Row %d: Multiple existing records match on (%s)%s",
                row,
                ", ".join(match_fields),
                "" if import_mode == ImportModeChoices.CREATE else "; cannot determine which to update",
            )
            raise _RowFailed from exc
        except ValueError as exc:
            if match_fields_source == "default" and import_mode != ImportModeChoices.UPDATE:
                # The default match key isn't fully present in this data; treat the row as a create.
                return None
            self.logger.error("Row %d: `%s`", row, exc)
            raise _RowFailed from exc
        if import_mode == ImportModeChoices.CREATE and instance is not None:
            self.logger.error(
                'Row %d: Existing record "%s" matches on (%s); not creating a new one in Create Only mode',
                row,
                instance,
                ", ".join(match_fields),
                extra={"object": instance},
            )
            raise _RowFailed
        if import_mode == ImportModeChoices.UPDATE and instance is None:
            self.logger.error(
                "Row %d: No existing record matches on (%s); not creating a new one in Update Only mode",
                row,
                ", ".join(match_fields),
            )
            raise _RowFailed
        return instance

    def _validated_row_serializer(self, row, entry, instance, match_fields, serializer_class, context):
        """A validated serializer for the row: updating `instance` if the row matched one, else creating an object.

        Raises:
            _RowFailed: if the row isn't valid.
        """
        if instance is None:
            serializer = serializer_class(data=entry, context=context)
        else:
            if "id" not in match_fields and "pk" not in match_fields:
                # Matched on other fields, such as the natural key of an export from another Nautobot, whose
                # objects have different ids. Saving the row's `id` onto the instance wouldn't change its pk:
                # Django would insert a copy under the new pk, or refuse it as a duplicate.
                entry = {key: value for key, value in entry.items() if key != "id"}
            serializer = serializer_class(instance, data=entry, partial=True, context=context)
        if not serializer.is_valid():
            for field, errs in serializer.errors.items():
                for err in errs:
                    self.logger.error("Row %d: `%s`: `%s`", row, field, err)
            raise _RowFailed
        return serializer

    def _save_row(
        self, row, serializer, instance, before, add_queryset, change_queryset, match_fields, write_only_fields
    ):
        """Save a validated row in a savepoint of its own, returning `(outcome, obj, diff, write_only_changes)`.

        A save that changed nothing is rolled back, as it would still bump `last_updated` and log a change.

        Raises:
            _RowFailed: if the saved object is outside the user's permissions, or the database refuses it.
        """
        permission_queryset = change_queryset if instance is not None else add_queryset
        write_only_changes = (
            import_utils.write_only_changes(serializer, match_fields, write_only_fields) if instance is not None else {}
        )
        outcome, diff, denied = None, {}, False
        try:
            with transaction.atomic():
                obj = serializer.save()
                if not permission_queryset.filter(pk=obj.pk).exists():
                    denied = True
                    raise AbortTransaction()
                if instance is None:
                    outcome = import_utils.ImportRowOutcome.CREATED
                else:
                    diff = {
                        **shallow_compare_dict(before, import_utils.change_snapshot(type(serializer), obj)),
                        **write_only_changes,
                    }
                    if not diff:
                        outcome = import_utils.ImportRowOutcome.UNCHANGED
                        raise AbortTransaction()
                    outcome = import_utils.ImportRowOutcome.UPDATED
        except AbortTransaction:
            pass
        except (DatabaseError, DjangoValidationError) as exc:
            # A constraint/validation error not surfaced by the serializer (e.g. a database uniqueness
            # violation) is reported as a row-level failure instead of crashing the whole job; the
            # savepoint is already rolled back, so remaining rows still process.
            self.logger.error("Row %d: %s", row, exc, extra={"object": instance} if instance else {})
            raise _RowFailed from exc
        except drf_exceptions.ValidationError as exc:
            # A serializer's `create()` or `update()` may reject a row that passed `is_valid()`, for example on a
            # permission check that needs the saved object. Report it the same way as `is_valid()` errors.
            errors = exc.detail if isinstance(exc.detail, dict) else {"non_field_errors": exc.detail}
            for field, errs in errors.items():
                for err in errs if isinstance(errs, list) else [errs]:
                    self.logger.error(
                        "Row %d: `%s`: `%s`", row, field, err, extra={"object": instance} if instance else {}
                    )
            raise _RowFailed from exc
        if denied:
            self.logger.error(
                'Row %d: User "%s" does not have permission to %s an object with these attributes',
                row,
                self.user,
                "update" if instance is not None else "create",
            )
            raise _RowFailed
        return outcome, obj, diff, write_only_changes

    def _report_row(self, row, outcome, obj, before, diff, write_only_changes):
        """Log what importing a row did."""
        if outcome == import_utils.ImportRowOutcome.CREATED:
            self.logger.info('Row %d: Created record "%s"', row, obj, extra={"object": obj})
        elif outcome == import_utils.ImportRowOutcome.UPDATED:
            self.logger.info(
                'Row %d: Updated record "%s" (%s)',
                row,
                obj,
                import_utils.format_change_diff(
                    before, diff, get_sensitive_field_names(type(obj)), write_only_fields=write_only_changes
                ),
                extra={"object": obj},
            )
        else:
            # Recorded at DEBUG only (a debug run logs every row, changes or not); the INFO summary
            # reports the unchanged count.
            self.logger.debug('Row %d: No changes for record "%s"', row, obj, extra={"object": obj})

    # ---- PREPARE (resolve target, read input, pick parser) ----

    def _resolve_model_and_serializer(self, content_type):
        """The model and its serializer for the requested content-type; hard-fail if either is missing."""
        model = content_type.model_class()
        if model is None:
            self.logger.error(
                'Could not find the "%s.%s" data model. Perhaps an app is uninstalled?',
                content_type.app_label,
                content_type.model,
            )
            raise RunJobTaskFailed("Model not found")
        _require_feature_support(self.logger, model, "import")
        try:
            serializer_class = get_serializer_for_model(model)
        except SerializerNotFound:
            self.logger.error(
                'Could not find the "%s.%s" data serializer. Unable to process import data for this model.',
                content_type.app_label,
                content_type.model,
            )
            raise
        return model, serializer_class

    def _read_import_text(self, csv_data, csv_file):
        """The import payload as text plus a filename (for format auto-detection), from data or an uploaded file."""
        if not csv_data and not csv_file:
            raise RunJobTaskFailed("Either csv_data or csv_file must be provided")
        if csv_file:
            raw = csv_file.read()
            filename = getattr(csv_file, "name", "")
            try:
                text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
            except UnicodeDecodeError as exc:
                self.logger.error("Unable to decode `%s` as UTF-8: `%s`", filename or "the uploaded file", exc)
                raise RunJobTaskFailed("Import file is not valid UTF-8") from exc
        else:
            text = csv_data
            filename = ""

        return text, filename

    def _select_parser(self, import_format, filename, text):
        """Resolve the effective import format (auto-detecting if requested) and its parser class."""
        if not import_format or import_format == "auto":
            import_format = import_utils.detect_import_format(filename, text)
        parser_class = self.IMPORT_PARSERS.get(import_format)
        if parser_class is None:
            raise RunJobTaskFailed(f'Unsupported import format "{import_format}"')
        self.logger.info("Importing data as %s", import_format.upper())
        return parser_class, import_format

    # ---- PARSE (bytes -> records) ----

    def _parse(self, parser_class, serializer_class, content_type, text):
        """Parse the payload into records, returning `(data, directive_match_fields)`.

        Verifies that a model declaration carried in the file (if any) agrees with the requested
        content-type, and surfaces the file's `match_fields` directive (if any) for match-key resolution.
        """
        parser_context = {"request": None, "serializer_class": serializer_class, "strict_fields": True}
        data = parser_class().parse(stream=StringIO(text), parser_context=parser_context)

        # A file-carried model declaration must agree with the requested content-type
        import_model = parser_context.get("import_directives", {}).get(IMPORT_DOCUMENT_MODEL_KEY)
        if import_model and import_model.lower() != f"{content_type.app_label}.{content_type.model}":
            self.logger.error(
                'The file declares model "%s" but this import was requested for "%s.%s"',
                import_model,
                content_type.app_label,
                content_type.model,
            )
            raise RunJobTaskFailed("Import file model does not match the requested content-type")

        return data, parser_context.get("import_directives", {}).get("match_fields")

    # ---- RESOLVE MATCH (which records to update vs create) ----

    def _require_import_permissions(self, model, content_type, import_mode):
        """The add/change-restricted querysets for this import; hard-fail if the user lacks what the mode needs.

        Create Only mode needs add permission and Update Only needs change. Create/Update needs either one, as
        each row is checked against the permission for what it does. The queryset for an action the mode never
        performs is empty.
        """
        can_add = self.user.has_perm(f"{content_type.app_label}.add_{content_type.model}")
        can_change = self.user.has_perm(f"{content_type.app_label}.change_{content_type.model}")
        if import_mode == ImportModeChoices.CREATE:
            permitted, verbs = can_add, "create"
            can_change = False
        elif import_mode == ImportModeChoices.UPDATE:
            permitted, verbs = can_change, "update"
            can_add = False
        else:
            permitted, verbs = can_add or can_change, "create or update"
        if not permitted:
            self.logger.error(
                'User "%s" does not have permission to %s %s objects', self.user, verbs, content_type.model
            )
            raise PermissionDenied(f"User does not have {verbs} permissions on the requested content-type")
        return (
            restrict_queryset(model.objects.all(), self.user, "add") if can_add else model.objects.none(),
            restrict_queryset(model.objects.all(), self.user, "change") if can_change else model.objects.none(),
        )

    def _validate_match(self, data, effective_match_fields, match_fields_source, serializer_class, import_mode):
        """Log the effective match key and validate it (field names + within-file uniqueness).

        No-op if unset, except in Update Only mode, which can't update anything without one.
        """
        if not effective_match_fields:
            if import_mode == ImportModeChoices.UPDATE:
                message = "Update Only mode requires match fields, and none were given or could be determined"
                self.logger.error(message)
                raise RunJobTaskFailed(message)
            return
        self.logger.info(
            "Matching existing records on (%s), from the %s; %s",
            ", ".join(effective_match_fields),
            match_fields_source,
            {
                ImportModeChoices.CREATE_UPDATE: "matched records are updated in place and unmatched rows become "
                "new records",
                ImportModeChoices.CREATE: "unmatched rows become new records and matched rows are refused",
                ImportModeChoices.UPDATE: "matched records are updated in place and unmatched rows are refused",
            }[import_mode],
        )
        try:
            if match_fields_source != "default":
                import_utils.validate_match_fields(effective_match_fields, serializer_class)
            import_utils.validate_match_uniqueness_within_file(data, effective_match_fields)
        except ValueError as exc:
            self.logger.error("%s", exc)
            raise RunJobTaskFailed(str(exc)) from exc

    # ---- SUMMARIZE ----

    def _log_import_summary(self, content_type, data, created_objs, updated_objs, unchanged_objs):
        """Log the created/updated/unchanged counts (or a warning when nothing was imported)."""
        if created_objs:
            self.logger.info(
                "Created %d %s object(s) from %d row(s) of data", len(created_objs), content_type.model, len(data)
            )
        if updated_objs:
            self.logger.info(
                "Updated %d %s object(s) from %d row(s) of data", len(updated_objs), content_type.model, len(data)
            )
        if unchanged_objs:
            self.logger.info(
                "Left %d %s object(s) unchanged (identical data, skipped)", len(unchanged_objs), content_type.model
            )
        if not created_objs and not updated_objs and not unchanged_objs:
            self.logger.warning("No %s objects were created or updated", content_type.model)

    def run(  # pylint:disable=arguments-differ
        self,
        *,
        content_type=None,
        csv_data=None,
        csv_file=None,
        roll_back_if_error=True,
        import_format="auto",
        match_fields="",
        import_mode=ImportModeChoices.CREATE_UPDATE,
    ):
        # Empty when submitted blank, as it isn't required
        import_mode = import_mode or ImportModeChoices.CREATE_UPDATE
        # PREPARE — resolve target, read input, pick parser (guard clauses hard-fail on bad input)
        text, filename = self._read_import_text(csv_data, csv_file)
        parser_class, import_format = self._select_parser(import_format, filename, text)

        if content_type is None:
            try:
                declared_model = import_utils.peek_import_model(text, import_format) or ""
            except Exception as exc:
                # This read happens before the parser's, so its errors are not yet ParseErrors
                self.logger.error("Unable to read the data to determine its content-type: `%s`", exc)
                raise RunJobTaskFailed("Import data could not be read") from exc
            app_label, _, model_name = declared_model.lower().partition(".")
            content_type = ContentType.objects.filter(app_label=app_label, model=model_name).first()
            if content_type is None:
                self.logger.error('No content-type given, and the data declares no usable model ("%s")', declared_model)
                raise RunJobTaskFailed("Unable to determine the content-type to import this data as")

        model, serializer_class = self._resolve_model_and_serializer(content_type)
        # Before parsing: a user who can neither add nor change these objects needn't wait for the file to be read
        add_queryset, change_queryset = self._require_import_permissions(model, content_type, import_mode)

        data = []
        created_objs, updated_objs, unchanged_objs = [], [], []
        effective_match_fields = match_fields_source = None
        validation_failed = False
        try:
            # PARSE — bytes -> records; verify any file-declared model matches the requested content-type
            data, directive_match_fields = self._parse(parser_class, serializer_class, content_type, text)

            # RESOLVE MATCH — run parameter > file directive > model default
            effective_match_fields, match_fields_source = import_utils.resolve_match_fields(
                model, serializer_class, data, match_fields, directive_match_fields
            )
            self._validate_match(data, effective_match_fields, match_fields_source, serializer_class, import_mode)

            # UPSERT
            self.logger.info("Processing %d rows of data", len(data))
            match = (effective_match_fields, match_fields_source)
            created_objs, updated_objs, unchanged_objs, validation_failed = self._perform_import_operation(
                data,
                serializer_class,
                add_queryset,
                change_queryset,
                match,
                atomic=roll_back_if_error,
                import_mode=import_mode,
            )
        except drf_exceptions.ParseError as exc:
            validation_failed = True
            self.logger.error("`%s`", exc)

        # SUMMARIZE — count logs, then raise-or-return
        self._log_import_summary(content_type, data, created_objs, updated_objs, unchanged_objs)
        if validation_failed:
            if roll_back_if_error:
                raise RunJobTaskFailed("Import not successful, all imports were rolled back, see logs")
            raise RunJobTaskFailed("Import not fully successful, see logs")

        return {
            "created": len(created_objs),
            "updated": len(updated_objs),
            "unchanged": len(unchanged_objs),
            "effective_match_fields": effective_match_fields,
            "match_fields_source": match_fields_source,
        }


def get_data_compliance_rules():
    """Generate a list of Audit Ruleset classes that exist from the registry as well as from any Git Repositories."""
    validators = []
    for rule_sets in get_data_compliance_rules_map().values():
        validators.extend(rule_sets)

    # Get rules from Git Repositories
    for repo in GitRepository.objects.get_for_provided_contents("data_validation.data_compliance_rule"):
        validators.extend(get_data_compliance_classes_from_git_repo(repo))
    return validators


def get_data_compliance_choices():
    """Get data compliance choices from registry as well as from any Git Repositories."""
    choices = []
    for ruleset_class in get_data_compliance_rules():
        choices.append((ruleset_class.__name__, ruleset_class.__name__))

    choices.sort()
    return choices


def clean_compliance_rules_results_for_instance(instance, excluded_pks):
    """
    Delete data compliance results generated from runs of RunRegisteredDataComplianceRules job,
    which validates object against user-created rules.
    e.g. UniqueValidationRules, RegularExpressionValidationRules, MinMaxValidationRules, and RequiredValidationRules.

    The usage is that:
    If the instance is valid against all user-created rules, then the previous data compliance results of the instance are deleted.
    If the instance is invalid against any user-created rules, then this method deletes the existing data compliance results of the instance,
    and preserves only the data compliance result from the most recent job run by including the pk of the result in the `excluded_pks` list.

    Args:
        instance: The validated object to clean compliance results for.
        excluded_pks: List of primary keys of compliance results to exclude from deletion.
    """
    model_class = instance.__class__
    model_custom_validators = registry["plugin_custom_validators"][model_class._meta.label_lower]
    # Prep for compliance names to be deleted.
    compliance_class_names_to_be_deleted = []
    for cv in model_custom_validators:
        if issubclass(cv, BaseValidator):
            compliance_class_names_to_be_deleted.append(cv.__name__)

    excluded_pks = excluded_pks or []
    models.DataCompliance.objects.filter(
        object_id=instance.id,
        content_type=ContentType.objects.get_for_model(instance),
        compliance_class_name__in=compliance_class_names_to_be_deleted,
    ).exclude(pk__in=excluded_pks).delete()


class RunRegisteredDataComplianceRules(Job):
    """Run the validate function on all registered DataComplianceRule classes and, optionally, the built-in data validation rules."""

    class Meta:
        name = "Run Registered Data Compliance Rules"
        description = "Runs selected Data Compliance rule classes."
        has_sensitive_variables = False

    selected_data_compliance_rules = MultiChoiceVar(
        choices=get_data_compliance_choices,
        label="Select Data Compliance Rules",
        required=False,
        description="Not selecting any rules will run all rules listed.",
    )

    run_user_created_rules_in_report = BooleanVar(
        label="Run user created validation rules?", description="Include user created data validation rules in report."
    )

    def run(self, *args, **kwargs):
        """Run the validate function on all given DataComplianceRule classes."""
        selected_data_compliance_rules = kwargs.get("selected_data_compliance_rules", None)

        compliance_classes = get_data_compliance_rules()

        for compliance_class in sorted(
            compliance_classes, key=lambda x: x.model.split(".")
        ):  # sort by model.app_label and model.model_name
            if selected_data_compliance_rules and compliance_class.__name__ not in selected_data_compliance_rules:
                continue
            self.logger.info(f"Running {compliance_class.__name__}")
            app_label, model = compliance_class.model.split(".")
            for obj in global_apps.get_model(app_label, model).objects.iterator():
                ins = compliance_class(obj)
                ins.enforce = False
                ins.clean()

        run_user_created_rules_in_report = kwargs.get("run_user_created_rules_in_report", False)
        if run_user_created_rules_in_report:
            self.logger.info("Running user created data validation rules")
            self.report_for_validation_rules()

        result_url = reverse("data_validation:datacompliance_list")
        self.logger.info(f"View Data Compliance results [here]({result_url})")

    @staticmethod
    def report_for_validation_rules():
        """Run built-in data validation rules and add to report."""
        query = (
            Q(uniquevalidationrule__isnull=False)  # pylint: disable=unsupported-binary-operation
            | Q(regularexpressionvalidationrule__isnull=False)
            | Q(minmaxvalidationrule__isnull=False)
            | Q(requiredvalidationrule__isnull=False)
        )

        # Gather model classes that have any of the user created rules:
        # UniqueValidationRules, RegularExpressionValidationRules, MinMaxValidationRules, and RequiredValidationRules.
        model_classes = [ct.model_class() for ct in ContentType.objects.filter(query).distinct()]

        # Gather custom validators of user created rules
        validator_dicts = []
        for model_class in model_classes:
            model_custom_validators = registry["plugin_custom_validators"][model_class._meta.label_lower]
            # Get only subclasses of BaseValidator
            # BaseValidator is the validator that enforces the user created rules:
            # UniqueValidationRules, RegularExpressionValidationRules, MinMaxValidationRules, and RequiredValidationRules.
            # otherwise, we would get all validators (more than those dynamically created)
            validator_dicts.extend(
                [{cv: model_class} for cv in model_custom_validators if issubclass(cv, BaseValidator)]
            )

        # Run validation on existing objects and add to report
        for validator_dict in validator_dicts:
            for validator, class_name in validator_dict.items():
                if validator.clean == CustomValidator.clean:
                    continue

                for validated_object in class_name.objects.iterator():
                    try:
                        validator(validated_object).clean(exclude_disabled_rules=False)
                        clean_compliance_rules_results_for_instance(instance=validated_object, excluded_pks=[])
                    except ValidationError as error:
                        result = validator.get_compliance_result(
                            validator,
                            instance=validated_object,
                            message=error.messages[0],
                            attribute=next(iter(error.message_dict.keys())),
                            valid=False,
                        )
                        clean_compliance_rules_results_for_instance(instance=validated_object, excluded_pks=[result.pk])


class ValidateModelData(Job):
    """Clean and validate data in all records of a given content type(s)."""

    class Meta:
        name = "Validate Model Data"
        description = "Run `full_clean()` against all records of a given type(s) to check for data validity."
        has_sensitive_variables = False
        read_only = True
        # Validating large amounts of data may take substantial processing time
        soft_time_limit = 1800
        time_limit = 2000

    content_types = MultiObjectVar(
        model=ContentType,
        description="Type(s) of objects to validate.",
        label="Content Types",
        query_params={"can_view": True},
        required=True,
    )
    verbose = BooleanVar(default=False, label="Verbose output?")

    def run(self, *, content_types, verbose=False):  # pylint:disable=arguments-differ
        for content_type in content_types:
            model = content_type.model_class()
            if model is None:
                self.fail(
                    "Couldn't locate Python model for content-type %s.%s",
                    content_type.app_label,
                    content_type.model,
                )
                continue

            try:
                records = model.objects.restrict(self.user, "view")
            except AttributeError:  # Not a RestrictedQuerySet?
                if self.user.is_superuser:  # i.e., permissions exempt
                    records = model.objects.all()
                else:
                    self.fail("Unable to apply access permissions to %s.%s", content_type.app_label, content_type.model)

            if not records.exists():
                self.logger.warning("No %s found", model._meta.verbose_name_plural)
                continue

            self.logger.info("Validating %d %s", records.count(), model._meta.verbose_name_plural)
            for record in records.iterator():
                try:
                    record.full_clean()
                    if verbose:
                        self.logger.success("Validated successfully", extra={"object": record})
                except ValidationError as err:
                    self.fail("Validation error: `%s`", err, extra={"object": record})


jobs = [
    ArchiveOldRecords,
    BulkDeleteObjects,
    BulkEditObjects,
    CleanupCustomFieldsData,
    DeleteCustomFieldData,
    ExportObjectList,
    GitRepositorySync,
    GitRepositoryDryRun,
    ImportObjects,
    LogsCleanup,
    ProvisionCustomField,
    RefreshDynamicGroupCaches,
    RefreshDynamicGroupCacheJobButtonReceiver,
    RunRegisteredDataComplianceRules,
    UpdateCustomFieldChoiceData,
    ValidateModelData,
]
register_jobs(*jobs)
