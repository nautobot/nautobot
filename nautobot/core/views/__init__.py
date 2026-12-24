import contextlib
import datetime
from importlib import resources
from itertools import groupby
import logging
import mimetypes
import os
import platform
import posixpath
import re
import sys
import time

from db_file_storage.views import get_file
from django.apps import apps
from django.conf import settings
from django.contrib.auth.decorators import permission_required
from django.contrib.auth.mixins import AccessMixin, LoginRequiredMixin, UserPassesTestMixin
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.http import (
    FileResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseServerError,
    JsonResponse,
    QueryDict,
)
from django.shortcuts import get_object_or_404, render
from django.template import loader, RequestContext, Template
from django.template.exceptions import TemplateDoesNotExist
from django.urls import NoReverseMatch, resolve, Resolver404, reverse
from django.utils.encoding import smart_str
from django.views.csrf import csrf_failure as _csrf_failure
from django.views.decorators.csrf import requires_csrf_token
from django.views.defaults import ERROR_500_TEMPLATE_NAME, page_not_found
from django.views.generic import TemplateView, View
from django.views.static import serve
from graphene_django.views import GraphQLView
from packaging import version
from prometheus_client import (
    CollectorRegistry,
    CONTENT_TYPE_LATEST,
    generate_latest,
    multiprocess,
    REGISTRY,
)
from prometheus_client.metrics_core import GaugeMetricFamily
from prometheus_client.registry import Collector
import redis.exceptions
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.renderers import BaseRenderer
from rest_framework.response import Response
from rest_framework.versioning import AcceptHeaderVersioning
from rest_framework.views import APIView

from nautobot.core.celery import app
from nautobot.core.choices import NautobotEditionChoices
from nautobot.core.constants import (
    HOMEPAGE_PANELS_LAYOUT_COLUMNS,
    LIVE_SEARCH_MAX_RESULTS,
    NAUTOBOT_EDITION_URLS,
    SEARCH_MAX_RESULTS,
)
from nautobot.core.graphql.validation import get_validation_rules
from nautobot.core.releases import get_latest_release
from nautobot.core.templatetags.helpers import has_one_or_more_perms, slugify
from nautobot.core.ui.breadcrumbs import Breadcrumbs, ViewNameBreadcrumbItem
from nautobot.core.ui.titles import Titles
from nautobot.core.utils.config import ExposedSettings, get_nautobot_edition, get_settings_or_config
from nautobot.core.utils.lookup import (
    get_filterset_for_model,
    get_model_for_view_name,
    get_model_from_name,
    get_related_class_for_model,
    get_route_for_model,
    get_table_for_model,
)
from nautobot.core.utils.permissions import get_permission_for_model
from nautobot.core.utils.requests import normalize_querydict
from nautobot.core.views.mixins import UIComponentsMixin
from nautobot.core.views.utils import (
    generate_latest_with_cache,
    is_metrics_experimental_caching_enabled,
    METRICS_CACHE_KEY,
)
from nautobot.extras.forms import GraphQLQueryForm
from nautobot.extras.models import FileProxy, GraphQLQuery, Status
from nautobot.extras.plugins.urls import BASE_URL_TO_APP_LABEL
from nautobot.extras.registry import registry
from nautobot.extras.tables import StatusTable

logger = logging.getLogger(__name__)


class HomeView(AccessMixin, TemplateView):
    template_name = "home.html"

    def render_additional_content(self, request, context, details):
        # Collect all custom data using callback functions.
        for key, data in details.get("custom_data", {}).items():
            if callable(data):
                context[key] = data(request)
            else:
                context[key] = data

        # Create standalone template
        path = f"{details['template_path']}{details['custom_template']}"
        if os.path.isfile(path):
            with open(path, "r") as f:
                html = f.read()
        else:
            raise TemplateDoesNotExist(path)

        template = Template(html)

        additional_context = RequestContext(request, context)
        return template.render(additional_context)

    def get(self, request, *args, **kwargs):
        # Redirect user to login page if not authenticated
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        # Check whether a new release is available. (Only for staff/superusers.)
        new_release = None
        if request.user.is_staff or request.user.is_superuser:
            latest_release, release_url = get_latest_release()
            if isinstance(latest_release, version.Version):
                current_version = version.parse(settings.VERSION)
                if latest_release > current_version:
                    new_release = {
                        "version": str(latest_release),
                        "url": release_url,
                    }

        context = self.get_context_data()
        context.update(
            {
                "title": "Home",
                "new_release": new_release,
            }
        )

        # Loop over homepage layout to collect all additional data and create custom panels.
        for panel_details in registry["homepage_layout"]["panels"].values():
            if panel_details.get("custom_template"):
                panel_details["rendered_html"] = self.render_additional_content(request, context, panel_details)

            else:
                for item_details in panel_details["items"].values():
                    if item_details.get("custom_template"):
                        item_details["rendered_html"] = self.render_additional_content(request, context, item_details)

                    elif item_details.get("model"):
                        # If there is a model attached collect object count.
                        item_details["count"] = item_details["model"].objects.restrict(request.user, "view").count()

                    elif item_details.get("items"):
                        # Collect count for grouped objects.
                        for group_item_details in item_details["items"].values():
                            if group_item_details.get("custom_template"):
                                group_item_details["rendered_html"] = self.render_additional_content(
                                    request, context, group_item_details
                                )
                            elif group_item_details.get("model"):
                                group_item_details["count"] = (
                                    group_item_details["model"].objects.restrict(request.user, "view").count()
                                )

        # Filter panels by user permissions.
        user_panels = [
            kv_pair
            for kv_pair in registry["homepage_layout"]["panels"].items()
            if has_one_or_more_perms(request.user, kv_pair[1].get("permissions", []))
        ]
        user_config = request.user.get_config("homepage_layout.panels")
        # Validate that user config is a list of fixed length, containing lists of objects with at least `id` property.
        is_user_config_valid = (
            isinstance(user_config, list)
            and len(user_config) == HOMEPAGE_PANELS_LAYOUT_COLUMNS
            and all(isinstance(panel.get("id"), str) for panel_group in user_config for panel in panel_group)
        )

        if is_user_config_valid:
            # If `user_config` is found and valid, use it to group and order the panels according to user preferences.
            # Create a list of nested empty lists representing panel layout columns.
            panel_layout = [[] for i in range(0, HOMEPAGE_PANELS_LAYOUT_COLUMNS)]
            for panel_group_index, panel_group in enumerate(user_config):
                for panel in panel_group:
                    # Find `(panel_name, panel_details)` key-value pair corresponding to the `panel` from user config.
                    try:
                        kv_pair = next(kv_pair for kv_pair in user_panels if slugify(kv_pair[0]) == panel.get("id"))
                    except StopIteration:
                        kv_pair = None
                    if kv_pair:
                        # If panel with given `id` exists and is available, append it to the current column layout and
                        # enrich it with `collapsed` property from user config.
                        panel_layout[panel_group_index].append(
                            (kv_pair[0], {**kv_pair[1], "collapsed": panel.get("collapsed", False)})
                        )
            # Identify panels that should be displayed but are missing from `user_config`, and add them at the end.
            used_panel_names = [kv_pair[0] for panel_group in panel_layout for kv_pair in panel_group]
            missing_panels = [kv_pair for kv_pair in user_panels if kv_pair[0] not in used_panel_names]
            panel_layout[-1] += missing_panels
            # Convert panel key-value pairs to `dict`.
            panel_layout = [dict(panel_group) for panel_group in panel_layout]
            # Update user config to always keep it up to date with the latest homepage panel layout structure.
            request.user.set_config(
                "homepage_layout.panels",
                [
                    [
                        {"id": slugify(kv_pair[0]), "collapsed": kv_pair[1].get("collapsed", False)}
                        for kv_pair in panel_group.items()
                    ]
                    for panel_group in panel_layout
                ],
                commit=True,
            )
        else:
            # If `user_config` is not found or is invalid, create a default panel layout.
            request.user.clear_config("homepage_layout.panels", commit=True)
            # Using an upside-down floor division here. Source: from https://stackoverflow.com/a/17511341.
            panel_layout_rows = -(len(user_panels) // -HOMEPAGE_PANELS_LAYOUT_COLUMNS)
            # Lambda key function is responsible by grouping the panels into equal chunks representing rows per column.
            panel_layout = [
                dict(panel_group)
                for key, panel_group in groupby(
                    user_panels, lambda panel: user_panels.index(panel) // panel_layout_rows
                )
            ]
            # Make sure that there always is the exact expected number of columns in the `panel_layout`.
            panel_layout.extend([{}] * (HOMEPAGE_PANELS_LAYOUT_COLUMNS - len(panel_layout)))

        context.update({"homepage_layout_panels": panel_layout})

        return self.render_to_response(context)


class AppDocsView(LoginRequiredMixin, View):
    """
    Serve documentation files for any pip-installed app from inside the package,
    only for authenticated users.
    """

    def get(self, request, app_base_url, path="index.html"):
        app_label = BASE_URL_TO_APP_LABEL.get(app_base_url)
        if not app_label:
            return JsonResponse({"detail": f"Unknown base_url '{app_base_url}'."}, status=404)
        try:
            base_dir = resources.files(app_label)
        except ModuleNotFoundError:
            return JsonResponse({"detail": f"App {app_label} not found."}, status=404)

        # Dir to documentation inside the package
        docs_dir = base_dir / "docs"
        # Normalize path to avoid (../) etc.
        normalized_path = posixpath.normpath(path).lstrip("/")
        file_path = docs_dir / normalized_path

        # Additional check to ensure the resolved path is still within docs_dir
        if not file_path.resolve().is_relative_to(docs_dir.resolve()):
            return JsonResponse({"detail": "Access denied."}, status=403)

        if not file_path.is_file():
            return JsonResponse({"detail": f"File {file_path} not found."}, status=404)

        # Determine the MIME type based on the file extension and return the file as an HTTP response.
        # This ensures that browsers interpret the file correctly (e.g., HTML, CSS, JS, images).
        content_type, _ = mimetypes.guess_type(str(file_path))
        return FileResponse(open(file_path, "rb"), content_type=content_type)


class MediaView(AccessMixin, View):
    """
    Serves media files while enforcing login restrictions.

    This view wraps Django's `serve()` function to ensure that access to media files (with the exception of
    branding files defined in `settings.BRANDING_FILEPATHS`) is restricted to authenticated users.
    """

    def get(self, request, path):
        if request.user.is_authenticated:
            return serve(request, path, document_root=settings.MEDIA_ROOT)

        # Unauthenticated users can access BRANDING_FILEPATHS only
        if posixpath.normpath(path).lstrip("/") in settings.BRANDING_FILEPATHS.values():
            return serve(request, path, document_root=settings.MEDIA_ROOT)

        return self.handle_no_permission()


class WorkerStatusView(UserPassesTestMixin, UIComponentsMixin, TemplateView):
    template_name = "utilities/worker_status.html"
    view_titles = Titles(titles={"*": "Nautobot Worker Status"})

    def test_func(self):
        return self.request.user.is_staff

    def get(self, request, *args, **kwargs):
        from nautobot.extras.models import JobResult
        from nautobot.extras.tables import JobResultTable

        # Sort queues but move the default queue to the front so that it appears first
        def sort_queues(queue):
            return (queue != settings.CELERY_TASK_DEFAULT_QUEUE, queue)  # False sorts before true in Python sorted

        # Sort workers on hostname first, then worker name -- celery worker names are in the form name@hostname (celery@worker.example.com)
        def sort_workers(worker):
            return list(reversed(worker.split("@")))

        # Use a long timeout to retrieve the initial list of workers
        max_timeout = 60
        timeout = request.GET.get("timeout", "5")
        if not timeout.isdigit():
            timeout = 5
        elif int(timeout) > max_timeout:
            timeout = max_timeout
        else:
            timeout = int(timeout)

        celery_inspect = app.control.inspect(timeout=timeout)

        try:
            # stats() returns a dict of {worker_name: stats_dict}
            worker_stats = celery_inspect.stats()
        except redis.exceptions.ConnectionError:
            # Celery seems to be not smart enough to auto-retry on intermittent failures, so let's do it ourselves:
            try:
                worker_stats = celery_inspect.stats()
            except redis.exceptions.ConnectionError as err:
                logger.error("Repeated ConnectionError from Celery/Redis: %s", err)
                worker_stats = None

        active_tasks = reserved_tasks = active_queues = {}
        if worker_stats:
            # Set explicit list of workers to speed up subsequent queries
            celery_inspect = app.control.inspect(list(worker_stats.keys()), timeout=5.0)

            with contextlib.suppress(redis.exceptions.ConnectionError):
                # active() returns a dict of {worker_name: [task_dict, task_dict, ...]}
                active_tasks = celery_inspect.active() or {}

                # reserved() returns a dict of {worker_name: [task_dict, task_dict, ...]}
                reserved_tasks = celery_inspect.reserved() or {}

                # active_queues() returns a dict of {worker_name: [queue_dict, queue_dict, ...]}
                active_queues = celery_inspect.active_queues() or {}
        else:
            # No workers were found
            worker_stats = {}

        workers = []
        for worker_name in sorted(worker_stats, key=sort_workers):
            worker_details = worker_stats[worker_name]
            active_task_job_results = JobResult.objects.filter(
                id__in=[task["id"] for task in active_tasks.get(worker_name, [])]
            ).only("name", "date_created")
            reserved_task_job_results = JobResult.objects.filter(
                id__in=[task["id"] for task in reserved_tasks.get(worker_name, [])]
            ).only("name", "date_created")
            running_tasks_table = JobResultTable(
                active_task_job_results, exclude=["actions", "job_model", "summary", "user", "status"]
            )
            pending_tasks_table = JobResultTable(
                reserved_task_job_results, exclude=["actions", "job_model", "summary", "user", "status"]
            )

            # Sort the worker's queue list
            queues = sorted([queue["name"] for queue in active_queues.get(worker_name, [])], key=sort_queues)

            workers.append(
                {
                    "hostname": worker_name,
                    "running_tasks_table": running_tasks_table,
                    "pending_tasks_table": pending_tasks_table,
                    "queues": queues,
                    "uptime": worker_details["uptime"],
                }
            )

        # Count the number of workers per queue
        queue_worker_count = {
            settings.CELERY_TASK_DEFAULT_QUEUE: set(),
        }
        for worker_name, task_queue_list in active_queues.items():
            distinct_queues = {q["name"] for q in task_queue_list}
            for queue in distinct_queues:
                queue_worker_count.setdefault(queue, set())
                queue_worker_count[queue].add(worker_name)

        # Sort the queue_worker_count dictionary by queue name, then by worker hostname/name
        # Then make the default queue the first entry
        queue_worker_count = {
            queue_name: sorted(queue_worker_count[queue_name], key=sort_workers)
            for queue_name in sorted(queue_worker_count, key=sort_queues)
        }

        context = {
            "worker_status": {
                "max_timeout": max_timeout,
                "queue_worker_count": queue_worker_count,
                "timeout": timeout,
                "workers": workers,
            },
            "breadcrumbs": self.get_breadcrumbs(),
            "view_titles": self.get_view_titles(),
        }

        return self.render_to_response(context)


class ThemePreviewView(LoginRequiredMixin, UIComponentsMixin, TemplateView):
    template_name = "utilities/theme_preview.html"
    view_titles = Titles(titles={"*": "Nautobot Theme Preview"})
    breadcrumbs = Breadcrumbs(
        items={
            "generic": [
                ViewNameBreadcrumbItem(view_name="home", label="Nautobot"),
                ViewNameBreadcrumbItem(view_name="theme_preview", label="Theme Preview"),
            ],
        },
    )

    def get_context_data(self, **kwargs):
        return {
            "content_type": ContentType.objects.get_for_model(Status),
            "object": Status.objects.first(),
            "verbose_name": Status.objects.all().model._meta.verbose_name,
            "verbose_name_plural": Status.objects.all().model._meta.verbose_name_plural,
            "table": StatusTable(Status.objects.all()[:3]),
            "view_titles": self.get_view_titles(),
            "breadcrumbs": self.get_breadcrumbs(),
            "view_action": "generic",
        }


class SearchView(AccessMixin, View):
    def get(self, request):
        # if user is not authenticated, redirect to login page
        # when attempting to search
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        # No query
        if "q" not in request.GET:
            return render(request, "search.html", {})

        # Build the set of "app_label.modelname" strings, representing all models included in the global search,
        # based on the `app_config.searchable_models` list (if any) defined by each app
        searchable_models_set = set()
        for app_config in apps.get_app_configs():
            if hasattr(app_config, "searchable_models"):
                searchable_models_set.update(
                    f"{app_config.label.lower()}.{modelname}" for modelname in app_config.searchable_models
                )

        # Sort the searchable_models set into the below "logical" order:
        # - Device
        # - Location
        # - Prefix
        # - IPAddress
        # - core models in alphabetical order by app_label.modelname
        # - app models in alphabetical order by app_label.modelname
        searchable_models = []
        for initial_entry in ["dcim.device", "dcim.location", "ipam.prefix", "ipam.ipaddress"]:
            if initial_entry in searchable_models_set:  # should always be true, but just in case
                searchable_models.append(initial_entry)
                searchable_models_set.remove(initial_entry)
        # Remaining core models
        for remaining_entry in sorted(searchable_models_set):
            if remaining_entry.split(".", 1)[0] in settings.PLUGINS:
                continue
            searchable_models.append(remaining_entry)
            searchable_models_set.remove(remaining_entry)
        # Remaining app models
        searchable_models += sorted(searchable_models_set)

        if not request.headers.get("HX-Request", False):
            # Initial page-load request
            return render(
                request,
                "search.html",
                {"searchable_models": searchable_models},
            )

        # HTMX request for searching a specific model class
        label_lower = request.GET.get("model", searchable_models[0])
        context = {
            "name": None,
            "model": label_lower,
            "table": None,
            "url": None,
        }
        if label_lower in searchable_models:
            # Based on the label, reverse-lookup the list URL, then the view or UIViewSet
            # corresponding to that URL, and finally the queryset, filterset, and table classes needed
            # to find and display the model search results.
            url = get_route_for_model(label_lower, "list")
            try:
                view_func = resolve(reverse(url)).func
                context["url"] = f"{reverse(url)}?q={request.GET.get('q')}"
                # For UIViewSet, view_func.cls gets what we need; for an ObjectListView, view_func.view_class is it.
                view_or_viewset = getattr(view_func, "cls", getattr(view_func, "view_class", None))
                queryset = view_or_viewset.queryset.restrict(request.user, "view")
                context["name"] = queryset.model._meta.verbose_name_plural
                # For a UIViewSet, .filterset_class, for an ObjectListView, .filterset.
                filterset = getattr(view_or_viewset, "filterset_class", getattr(view_or_viewset, "filterset", None))
                # For a UIViewSet, .table_class, for an ObjectListView, .table.
                table = getattr(view_or_viewset, "table_class", getattr(view_or_viewset, "table", None))

                # Construct the results table for this object type
                if filterset is not None and table is not None:
                    filtered_queryset = filterset({"q": request.GET.get("q")}, queryset=queryset).qs
                    table = table(filtered_queryset, hide_hierarchy_ui=True, orderable=False)
                    table.paginate(per_page=SEARCH_MAX_RESULTS)

                    if table.page:
                        context["table"] = table

            except NoReverseMatch:
                logger.error('Missing URL "%s" - unable to show search results for %s.', url, label_lower)

        return render(request, "components/htmx/global_search_one_model.html", context)


class SearchContentTypeView(AccessMixin, View):
    def get(self, request, content_type):
        # if user is not authenticated, redirect to login page
        # when attempting to search
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if request.headers.get("HX-Request", False):
            model = get_model_from_name(content_type)
            filterset_class = get_filterset_for_model(model)
            filterset_form = get_related_class_for_model(model, module_name="forms", object_suffix="FilterForm")
            filter_form = filterset_form(
                auto_id="embedded_id_%s", initial=normalize_querydict(request.GET, filterset=filterset_class())
            )
            return render(
                request,
                "components/htmx/object_embedded_search.html",
                {"filter_form": filter_form, "model": model},
            )

        return HttpResponseBadRequest("Endpoint in question supports only HTMX-made requests.")


class LiveSearchView(AccessMixin, View):
    def get(self, request, path):
        # if user is not authenticated, redirect to login page
        # when attempting to search
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if path is None:
            return HttpResponseBadRequest("List view `path` is missing in the requested URL.")

        if request.headers.get("HX-Request", False):
            restricted_queryset = None
            table = None

            try:
                view_name = resolve(f"/{path}").view_name
                model = get_model_for_view_name(view_name)
                filterset = get_filterset_for_model(model)
                table_class = get_table_for_model(model)
            except (Resolver404, TypeError, ValueError):
                filterset = None
                table_class = None

            if filterset and table_class:
                filtered_queryset = filterset(request.GET).qs
                restricted_queryset = (
                    filtered_queryset.restrict(request.user, "view")
                    if hasattr(filtered_queryset, "restrict")
                    else filtered_queryset
                )[: LIVE_SEARCH_MAX_RESULTS + 1]

                def row_onclick(record):
                    url = table.get_row_url(record)
                    return f'window.location.href = "{url}";' if url else None

                table = table_class(
                    restricted_queryset,
                    user=request.user,
                    # Omit `table-hover` class, and defer item focus and selection to `search.js` script.
                    attrs={"class": "table nb-table-headings"},
                    hide_hierarchy_ui=True,
                    configurable=False,
                    orderable=False,
                    row_attrs={
                        # Event handlers and attributes below are defined in order to imitate anchor link behavior.
                        "role": lambda record: "link" if table.get_row_url(record) else None,
                        "tabindex": lambda record: 0 if table.get_row_url(record) else None,
                        "onclick": row_onclick,
                        "onkeydown": lambda record: (
                            "if (event.key === 'Enter' || event.key === ' ') { event.currentTarget.click(); }"
                            if table.get_row_url(record)
                            else None
                        ),
                    },
                )
                # Hide unnecessary "pk" and "actions" columns, if they would otherwise be displayed.
                for column in ["pk", "actions"]:
                    if column in table.columns:
                        table.columns.hide(column)
                table.paginate(per_page=LIVE_SEARCH_MAX_RESULTS)
            return render(
                request,
                "components/htmx/live_search_results.html",
                {"href": f"/{path}?{request.GET.urlencode()}", "table": table},
            )

        return HttpResponseBadRequest("Endpoint in question supports only HTMX-made requests.")


class ExportFieldsPickerView(LoginRequiredMixin, View):
    """Re-render the `ExportObjectList` Job's field picker for a content type.

    The picker is a form field (`ExportFieldsChoiceField`), so the Job's own form renders it wherever that
    form appears. This view is for the two things that change it after the form is on screen: choosing a
    different content type, whose field graph has to be rebuilt, and the "use the columns of the list view
    I came from" button.

    That button is why this is a view rather than something the form could do for itself: resolving what a
    list view is displaying takes the *requesting user*, whose own table configuration decides it, and a
    Django form is never given one -- `BaseJob.as_form()` receives only data, files and initial. A view
    has the request.

    Enumerating a content type's field names needs no permission of its own (they are in the REST API
    schema, and `validate_field_paths()` gates what may actually be exported at run time), but resolving a
    view's columns is done as the requesting user, so it reflects their configuration and no one else's.
    """

    def get(self, request):
        from nautobot.core.jobs import ExportObjectList
        from nautobot.core.views.utils import get_list_view_export_paths
        from nautobot.extras.utils import get_saved_view_or_none

        content_type_pk = request.GET.get("content_type") or ""
        content_type = ContentType.objects.filter(pk=content_type_pk).first() if content_type_pk else None
        model = content_type.model_class() if content_type is not None else None

        selection = request.GET.get("export_fields", "")
        omitted = []
        no_list_view = False
        if model is not None and request.GET.get("use_current_view"):
            query_params = QueryDict(request.GET.get("query_string", ""))
            saved_view = get_saved_view_or_none(query_params["saved_view"]) if "saved_view" in query_params else None
            paths, omitted = get_list_view_export_paths(
                model,
                user=request.user,
                saved_view=saved_view,
                table_changes_pending=query_params.get("table_changes_pending", False),
            )
            if paths:
                selection = ",".join(paths)
            no_list_view = paths is None

        # Rendered from the Job's own form, so that the label, the help text, the offered fields and the
        # order the selection puts them in are all the ones that form would have produced -- this replaces
        # its rendering of the field in place.
        job_form = ExportObjectList.as_form(data={"content_type": content_type_pk, "export_fields": selection})
        field = job_form.fields["export_fields"]
        # The wrapper `htmx_attrs` asks for is the element being swapped into, and it persists; emitting
        # another one here would nest a second copy inside it on every rebuild.
        field.htmx_attrs = None
        field.widget.omitted_columns = omitted
        field.widget.no_list_view = no_list_view
        return render(request, "inc/htmx_form_field.html", {"field": job_form["export_fields"]})


class MessagesView(AccessMixin, View):
    def get(self, request):
        # if user is not authenticated, redirect to login page
        # when attempting to search
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if request.headers.get("HX-Request", False):
            return render(request, "components/htmx/messages.html")

        return HttpResponseBadRequest("Endpoint in question supports only HTMX-made requests.")


class StaticMediaFailureView(View):  # NOT using LoginRequiredMixin here as this may happen even on the login page
    """
    Display a user-friendly error message with troubleshooting tips when a static media file fails to load.
    """

    def get(self, request):
        return render(request, "media_failure.html", {"filename": request.GET.get("filename")})


def resource_not_found(request, exception):
    if request.path.startswith("/api/"):
        return JsonResponse({"detail": "Not found."}, status=404)
    else:
        return page_not_found(request, exception, "404.html")


@requires_csrf_token
def server_error(request, template_name=ERROR_500_TEMPLATE_NAME):
    """
    Custom 500 handler to provide additional context when rendering 500.html.
    """
    try:
        template = loader.get_template(template_name)
    except TemplateDoesNotExist:
        return HttpResponseServerError("<h1>Server Error (500)</h1>", content_type="text/html")
    type_, error, _traceback = sys.exc_info()
    context = {
        "error": error,
        "exception": str(type_),
        "nautobot_version": settings.VERSION,
        "python_version": platform.python_version(),
    }

    return HttpResponseServerError(template.render(context, request))


def csrf_failure(request, reason="", template_name="403_csrf_failure.html"):
    """Custom 403 CSRF failure handler to account for additional context.

    If Nautobot is set to DEBUG the default view for csrf_failure.
    `403_csrf_failure.html` template name is used over `403_csrf.html` to account for
    additional context that is required to render the inherited templates.
    """
    if settings.DEBUG:
        return _csrf_failure(request, reason=reason)
    t = loader.get_template(template_name)
    context = {
        "reason": reason,
        "settings": ExposedSettings(),
        "nautobot_version": settings.VERSION,
        "python_version": platform.python_version(),
    }
    return HttpResponseForbidden(t.render(context), content_type="text/html")


class CustomGraphQLView(LoginRequiredMixin, UIComponentsMixin, GraphQLView):
    view_titles = Titles(titles={"*": "GraphiQL"})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A view instance serves one request, so the configured query limits are read fresh for each request.
        if self.validation_rules is None:
            self.validation_rules = get_validation_rules()

    def render_graphiql(self, request, **data):
        query_name = request.GET.get("name")
        if query_name:
            data["obj"] = GraphQLQuery.objects.get(name=query_name)
            data["editing"] = True
        data["saved_graphiql_queries"] = GraphQLQuery.objects.all()
        data["form"] = GraphQLQueryForm
        data["breadcrumbs"] = self.get_breadcrumbs()
        data["view_titles"] = self.get_view_titles()
        return render(request, self.graphiql_template, data)


class NautobotAppMetricsCollector(Collector):
    """Custom Nautobot metrics collector.

    Metric collector that reads from registry["plugin_metrics"] and yields any metrics registered there."""

    def collect(self):
        """Collect metrics from plugins."""
        start = time.time()
        cached_lines = cache.get(METRICS_CACHE_KEY)
        if not is_metrics_experimental_caching_enabled() or not cached_lines:
            # If caching is disabled or no cache is found, generate metrics
            for metric_generator in registry["app_metrics"]:
                yield from metric_generator()
        else:
            # We stash the cached lines on the instance of the collector so that we can
            # avoid a potential race condition where the cache expires between
            # the time we check for it and the time we go to use it
            # in generate_latest_with_cache()
            self.local_cache = cached_lines
        gauge = GaugeMetricFamily("nautobot_app_metrics_processing_ms", "Time in ms to generate the app metrics")
        duration = time.time() - start
        gauge.add_metric([], format(duration * 1000, ".5f"))
        yield gauge


class PrometheusVersioning(AcceptHeaderVersioning):
    """Overwrite the Nautobot API Version with the prometheus API version. Otherwise Telegraf/Prometheus won't be able to poll due to a version mismatch."""

    default_version = re.findall("version=(.+);", CONTENT_TYPE_LATEST)[0]


class PlainTextRenderer(BaseRenderer):
    """Render API as plain text instead of JSON."""

    media_type = "text/plain"
    format = "txt"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        """Render the data."""
        return smart_str(data, encoding=self.charset)


class NautobotMetricsView(APIView):
    renderer_classes = [PlainTextRenderer]
    versioning_class = PrometheusVersioning
    permission_classes = [AllowAny]
    serializer_class = None

    def get(self, request):
        """Exports /metrics.
        This overwrites the default django_prometheus view to inject metrics from Nautobot apps.
        Note that we cannot use `prometheus_django.ExportToDjangoView`, as that is a simple function, and we need access to
        the `prometheus_registry` variable that is defined inside of it."""
        if "PROMETHEUS_MULTIPROC_DIR" in os.environ or "prometheus_multiproc_dir" in os.environ:
            prometheus_registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(prometheus_registry)
        else:
            prometheus_registry = REGISTRY
        # Instantiate and register the collector. Note that this has to be done every time this view is accessed, because
        # the registry for multiprocess metrics is also instantiated every time this view is accessed. As a result, the
        # same goes for the registration of the collector to the registry.
        try:
            nb_app_collector = NautobotAppMetricsCollector()
            prometheus_registry.register(nb_app_collector)
        except ValueError:
            # Collector already registered, we are running without multiprocessing
            pass

        if is_metrics_experimental_caching_enabled():
            # Use the vendored version of generate_latest with Caching support
            metrics_page = generate_latest_with_cache(prometheus_registry)
        else:
            # Use the original version of generate_latest to generate the metrics
            metrics_page = generate_latest(prometheus_registry)
        return Response(metrics_page, content_type=CONTENT_TYPE_LATEST)


class NautobotMetricsViewAuth(NautobotMetricsView):
    permission_classes = [IsAuthenticated]


@permission_required(get_permission_for_model(FileProxy, "view"), raise_exception=True)
def get_file_with_authorization(request, *args, **kwargs):
    """Patch db_file_storage view with authentication."""
    # Make sure user has permissions
    queryset = FileProxy.objects.restrict(request.user, "view")
    get_object_or_404(queryset, file=request.GET.get("name"))

    return get_file(request, *args, **kwargs)


class AboutView(AccessMixin, UIComponentsMixin, TemplateView):
    """
    Nautobot About View which displays general information about Nautobot and contact details
    for Network to Code.
    """

    template_name = "about.html"
    view_titles = Titles(titles={"*": "About Nautobot"})

    def get(self, request, *args, **kwargs):
        # Redirect user to login page if not authenticated
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        # Check whether a new release is available. (Only for staff/superusers.)
        new_release = None
        if request.user.is_staff or request.user.is_superuser:
            latest_release, release_url = get_latest_release()
            if isinstance(latest_release, version.Version):
                current_version = version.parse(settings.VERSION)
                if latest_release > current_version:
                    new_release = {
                        "version": str(latest_release),
                        "url": release_url,
                    }

        # Support contract state
        support_expiration_date = get_settings_or_config("NTC_SUPPORT_CONTRACT_EXPIRATION_DATE")
        support_contract_active = support_expiration_date and support_expiration_date >= datetime.date.today()

        # Installed edition
        nautobot_edition = get_nautobot_edition()
        nautobot_edition_display = NautobotEditionChoices.as_dict().get(nautobot_edition, nautobot_edition)
        edition_url = NAUTOBOT_EDITION_URLS.get(nautobot_edition, "https://nautobot.com")

        context = self.get_context_data()
        context.update(
            {
                "new_release": new_release,
                "nautobot_edition": nautobot_edition_display,
                "edition_url": edition_url,
                "support_contract_active": support_contract_active,
                "support_expiration_date": support_expiration_date,
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            }
        )

        return self.render_to_response(context)


class RenderJinjaView(LoginRequiredMixin, TemplateView):
    """Render a Jinja template with context data."""

    template_name = "utilities/render_jinja2.html"
    extra_context = {"view_titles": Titles(titles={"*": "Jinja Template Renderer"})}
