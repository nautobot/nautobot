import html
import json
import os
from pathlib import Path
import re
import tempfile
from unittest import mock
import urllib.parse
import uuid

from django.apps import apps
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings, RequestFactory, tag
from django.test.utils import CaptureQueriesContext, override_script_prefix
from django.urls import get_script_prefix, reverse
from prometheus_client.parser import text_string_to_metric_families

from nautobot.circuits.models import Circuit, CircuitType, Provider
from nautobot.circuits.tables import ProviderTable
from nautobot.circuits.views import ProviderUIViewSet
from nautobot.core.constants import GLOBAL_SEARCH_EXCLUDE_LIST, SEARCH_MAX_RESULTS
from nautobot.core.forms.forms import TableConfigForm
from nautobot.core.templatetags.buttons import job_export_url
from nautobot.core.testing import get_job_class_and_model, TestCase
from nautobot.core.testing.api import APITestCase
from nautobot.core.testing.context import load_event_broker_override_settings
from nautobot.core.testing.utils import extract_page_body
from nautobot.core.ui.object_detail import get_overview_panel
from nautobot.core.utils.lookup import (
    get_filterset_for_model,
    get_model_from_name,
    get_url_for_url_pattern,
    get_url_patterns,
)
from nautobot.core.utils.permissions import get_permission_for_model
from nautobot.core.views import MessagesView, NautobotMetricsView
from nautobot.core.views.mixins import GetReturnURLMixin
from nautobot.core.views.utils import METRICS_CACHE_KEY
from nautobot.dcim.forms import LocationFilterForm
from nautobot.dcim.models.locations import Location, LocationType
from nautobot.dcim.views import LocationUIViewSet
from nautobot.extras.choices import (
    CustomFieldTypeChoices,
    ObjectChangeActionChoices,
    ObjectChangeEventContextChoices,
)
from nautobot.extras.models import ExportTemplate, FileProxy, Job, ObjectChange, SavedView, Status
from nautobot.extras.models.customfields import CustomField, CustomFieldChoice
from nautobot.extras.registry import registry
from nautobot.extras.utils import populate_model_features_registry
from nautobot.users.models import ObjectPermission
from nautobot.users.utils import serialize_user_without_config_and_views


class GetReturnURLMixinTestCase(TestCase):
    """Tests for the API of GetReturnURLMixin."""

    @classmethod
    def setUpTestData(cls):
        cls.factory = RequestFactory(SERVER_NAME="nautobot.example.com")
        cls.mixin = GetReturnURLMixin()

    def test_get_return_url_explicit(self):
        request = self.factory.get("/", {"return_url": "/dcim/devices/"})
        self.assertEqual(self.mixin.get_return_url(request=request, obj=None), "/dcim/devices/")
        self.assertEqual(self.mixin.get_return_url(request=request, obj=Location.objects.first()), "/dcim/devices/")

        request = self.factory.get("/", {"return_url": "/dcim/devices/?status=Active"})
        self.assertEqual(self.mixin.get_return_url(request=request, obj=None), "/dcim/devices/?status=Active")

    def test_get_return_url_explicit_unsafe(self):
        request = self.factory.get("/", {"return_url": "http://example.com"})
        self.assertEqual(self.mixin.get_return_url(request=request, obj=None), reverse("home"))

    def test_get_return_url_explicit_punycode(self):
        """
        Replace the 'i' in '/dcim/' with a unicode dotless 'ı' and make sure we're not fooled by it.
        """  # ruff: ignore[ambiguous-unicode-character-docstring]  # fully intentional here!
        request = self.factory.get("/", {"return_url": "/dcım/devices/"})  # ruff: ignore[ambiguous-unicode-character-string]  # fully intentional here!
        self.assertEqual(self.mixin.get_return_url(request=request, obj=None), "/dc%C4%B1m/devices/")

    def test_get_return_url_default_with_obj(self):
        request = self.factory.get("/")
        location = Location.objects.first()
        self.assertEqual(self.mixin.get_return_url(request=request, obj=location), location.get_absolute_url())


class ObjectListViewActionButtonsTestCase(TestCase):
    """Tests for rendering of the add/import/export action buttons on object list views."""

    def setUp(self):
        super().setUp()
        self.add_permissions("circuits.view_provider", "circuits.add_provider")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_actions_dropdown_rendered_with_default_action_buttons(self):
        """With the default `("add", "import", "export")` action buttons, the dropdown caret is rendered."""
        response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn('id="add-button"', response_body)
        self.assertIn('id="actions-dropdown"', response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_actions_dropdown_not_rendered_when_add_only(self):
        """With `action_buttons = ("add",)`, there are no dropdown menu entries, so no caret should render."""
        with mock.patch.object(ProviderUIViewSet, "action_buttons", ("add",)):
            response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn('id="add-button"', response_body)
        self.assertNotIn('id="actions-dropdown"', response_body)

    def _provider_list_body(self):
        response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        return extract_page_body(response.content.decode(response.charset))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_export_template_gets_an_action_of_its_own(self):
        """Each Export Template is offered as an action that exports with it, without opening the dialog.

        An Export Template renders its own output, so there is nothing for the dialog to ask about. The
        trigger therefore carries every input the Job needs and must *omit* `render_job_form`: the run
        view tests that key for truthiness, where the string "False" would be as true as any other and
        would open the form instead of running the export.
        """
        self.add_permissions("extras.view_exporttemplate", "extras.run_job")
        ExportTemplate.objects.create(
            content_type=ContentType.objects.get_for_model(Provider),
            name="Provider inventory",
            description="One line per provider",
            template_code="{% for provider in queryset %}{{ provider.name }}\n{% endfor %}",
        )
        body = self._provider_list_body()

        self.assertIn("Export Templates", body)
        self.assertIn("Provider inventory", body)
        self.assertIn("One line per provider", body)  # the description becomes the entry's tooltip
        # `job_form_modal` is what marks a trigger that runs the Job rather than opening its form; the
        # dialog's own trigger mentions `export_template` too, that being one of its advanced fields.
        direct_run = [hx_vals for hx_vals in re.findall(r"hx-vals='([^']+)'", body) if "job_form_modal" in hx_vals]
        self.assertEqual(len(direct_run), 1, f"expected exactly one per-template trigger: {body}")
        self.assertIn("export_template", direct_run[0])
        self.assertIn("immediately", direct_run[0])
        self.assertNotIn("render_job_form", direct_run[0])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_export_templates_the_user_cannot_view_are_not_offered(self):
        """The templates offered are the ones the user may view, the menu being built for them."""
        self.add_permissions("extras.run_job")
        ExportTemplate.objects.create(
            content_type=ContentType.objects.get_for_model(Provider),
            name="Provider inventory",
            template_code="{% for provider in queryset %}{{ provider.name }}\n{% endfor %}",
        )
        body = self._provider_list_body()

        self.assertIn("Export to file", body)  # the dialog is still offered
        self.assertNotIn("Export Templates", body)
        self.assertNotIn("Provider inventory", body)

    def _import_button_tag(self):
        match = re.search(r'<button[^>]*id="import-button"[^>]*>', self._provider_list_body())
        self.assertIsNotNone(match, "import button not rendered")
        return match.group(0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_import_opens_job_modal(self):
        """The Import action opens the ImportObjects job form in the modal, prefilled with the list's content type."""
        get_job_class_and_model("nautobot.core.jobs", "ImportObjects")  # ensure the job model is enabled
        self.add_permissions("extras.run_job")
        button = self._import_button_tag()

        run_url = reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ImportObjects"})
        self.assertIn(f'hx-post="{run_url}"', button)
        hx_vals = json.loads(html.unescape(re.search(r"hx-vals='([^']+)'", button).group(1)))
        self.assertEqual(hx_vals["job_modal_button"], "core.import_objects")
        self.assertEqual(hx_vals["content_type"], str(ContentType.objects.get_for_model(Provider).pk))
        self.assertTrue(hx_vals["render_job_form"])
        self.assertTrue(hx_vals["refresh_on_close_if_done"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_import_disabled_without_run_job_permission(self):
        """A user who may add objects but not run the ImportObjects job sees the Import action, disabled."""
        get_job_class_and_model("nautobot.core.jobs", "ImportObjects")  # ensure the job model is enabled
        button = self._import_button_tag()

        self.assertIn("disabled", button)
        self.assertIn('title="You do not have permission to run this Job."', button)
        self.assertNotIn("hx-post", button)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_import_and_export_each_omitted_for_model_without_that_support(self):
        """A model that sets `is_importable_model` or `is_exportable_model` to `False` has only the matching action
        omitted from its list view."""
        get_job_class_and_model("nautobot.core.jobs", "ImportObjects")  # ensure the job model is enabled
        self.addCleanup(populate_model_features_registry, refresh=True)
        for attribute, omitted, offered in (
            ("is_importable_model", 'id="import-button"', "Export to file"),
            ("is_exportable_model", "Export to file", 'id="import-button"'),
        ):
            with self.subTest(attribute=attribute):
                with mock.patch.object(Provider, attribute, False):
                    populate_model_features_registry(refresh=True)
                body = self._provider_list_body()
                self.assertIn('id="add-button"', body)
                self.assertNotIn(omitted, body)
                self.assertIn(offered, body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_import_and_export_omitted_for_model_without_either_support(self):
        """For a model that supports neither import nor export, the list view still displays the "Add" button but
        doesn't render the dropdown caret."""
        self.addCleanup(populate_model_features_registry, refresh=True)
        with mock.patch.multiple(Provider, is_exportable_model=False, is_importable_model=False):
            populate_model_features_registry(refresh=True)
        body = self._provider_list_body()

        self.assertIn('id="add-button"', body)
        self.assertNotIn('id="actions-dropdown"', body)
        self.assertNotIn('id="import-button"', body)
        self.assertNotIn("Export to file", body)


class ObjectListViewStickyHeadersTestCase(TestCase):
    """Covers whether the `sticky_headers` argument adds `nb-table-sticky-headers` to the rendered `<table>` in list views."""

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_list_view_tables_mark_headers_sticky(self):
        """Both list view implementations render a `<table>` that has the `nb-table-sticky-headers` class.

        `NautobotHTMLRenderer.construct_table` builds the table for `circuits:provider_list`, and
        `ObjectListView.get` builds the table for `dcim:console_connections_list`. The two methods create
        their tables independently, so their output can diverge.
        """
        self.add_permissions("circuits.view_provider", "dcim.view_consoleport")
        for url_name in ("circuits:provider_list", "dcim:console_connections_list"):
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertHttpStatus(response, 200)
                body = extract_page_body(response.content.decode(response.charset))
                self.assertRegex(body, r"<table[^>]*nb-table-sticky-headers")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_htmx_table_fragment_marks_headers_sticky(self):
        """The HTMX table fragment renders a `<table>` that has the `nb-table-sticky-headers` class.

        `components/htmx/list_view_table.html` includes `panel_table.html` independently of the initial
        response, so the two can diverge.
        """
        self.add_permissions("circuits.view_provider", "dcim.view_consoleport")
        for url_name in ("circuits:provider_list", "dcim:console_connections_list"):
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name), headers={"HX-Request": "true"})
                self.assertHttpStatus(response, 200)
                self.assertRegex(response.content.decode(response.charset), r"<table[^>]*nb-table-sticky-headers")


class ObjectListViewActionButtonsWithoutAddPermissionTestCase(TestCase):
    """Tests for the action buttons on object list views when the user lacks the `add` permission."""

    def setUp(self):
        super().setUp()
        # Grant only the view permission; intentionally not covered in `ObjectListViewActionButtonsTestCase`.
        self.add_permissions("circuits.view_provider")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_export_rendered_but_import_not_without_add_or_change_permission(self):
        """
        Without the `add` permission but with the default action buttons, `export` (which does not require `add`)
        renders inside the dropdown, while `import` (which requires `add` or `change`) does not.
        """
        response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn('id="add-button"', response_body)
        self.assertIn('id="actions-dropdown"', response_body)
        self.assertIn("Export to file", response_body)
        self.assertNotIn('id="import-button"', response_body)
        # The export trigger opens the `ExportObjectList` Job's modal, so it renders disabled -- but still
        # renders -- for a user who cannot view that Job, as this one cannot. Disabled means no HTMX wiring.
        self.assertNotIn(f'hx-post="{job_export_url()}"', response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_actions_dropdown_not_rendered_when_import_only_without_add_or_change_permission(self):
        """
        With `action_buttons = ("import",)` and no `add` permission, `import` cannot render (it requires `add` or
        `change`) and there is no `export`, so no dropdown caret should render.
        """
        with mock.patch.object(ProviderUIViewSet, "action_buttons", ("import",)):
            response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn('id="add-button"', response_body)
        self.assertNotIn('id="actions-dropdown"', response_body)
        self.assertNotIn('id="import-button"', response_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_import_rendered_with_change_permission(self):
        """With `change` but not `add` permission, `import` renders in the dropdown, as Update Only can be run."""
        self.add_permissions("circuits.change_provider")
        with mock.patch.object(ProviderUIViewSet, "action_buttons", ("import",)):
            response = self.client.get(reverse("circuits:provider_list"))
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn('id="add-button"', response_body)
        self.assertIn('id="actions-dropdown"', response_body)
        self.assertIn('id="import-button"', response_body)


class HomeViewTestCase(TestCase):
    def test_changelog_panel_does_not_query_once_per_row(self):
        """The home page changelog panel must not run a query for each row.

        The panel displays each row's `changed_object_type.name` and `changed_object`. `changed_object` is a
        GenericForeignKey. The panel must load the content types in its main query, and the changed objects with one
        query for each content type.
        """
        # Without this permission, the panel shows "No permission" and does not display the rows created below.
        self.add_permissions("extras.view_objectchange")

        location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        locations = [
            Location.objects.create(name=f"changelog-panel-{i}", location_type=location_type, status=status)
            for i in range(12)
        ]
        location_ct = ContentType.objects.get_for_model(Location)

        # Each row points to a different Location. Without the prefetch, the panel runs one Location query for each of
        # the twelve rows. With the prefetch, it runs one Location query for all of them.
        for location in locations:
            ObjectChange.objects.create(
                user_name="changelog-panel-test",
                request_id=uuid.uuid4(),
                action=ObjectChangeActionChoices.ACTION_UPDATE,
                change_context=ObjectChangeEventContextChoices.CONTEXT_ORM,
                changed_object_type=location_ct,
                changed_object_id=location.pk,
                object_repr=str(location),
                object_data={},
            )

        # The first request fills the ContentType cache, which runs content type queries that do not depend on the
        # number of rows. Count the queries of the second request only.
        self.client.get(reverse("home"))
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(reverse("home"))
        self.assertHttpStatus(response, 200)
        content = response.content.decode()

        # Make sure that the panel displays these rows. If it does not, the query count below does not test the panel.
        self.assertNotIn("No permission", content, "the changelog panel did not render")
        self.assertIn("changelog-panel-test", content, "the changelog panel rendered none of these rows")

        location_table = connection.ops.quote_name(Location._meta.db_table)
        location_queries = len([q for q in ctx.captured_queries if f"FROM {location_table}" in q["sql"]])
        self.assertLessEqual(
            location_queries,
            2,
            f"the changelog panel issued {location_queries} dcim_location queries for twelve rows; "
            "changed_object has lost its prefetch_related",
        )

        content_type_table = connection.ops.quote_name(ContentType._meta.db_table)
        content_type_queries = len([q for q in ctx.captured_queries if f"FROM {content_type_table}" in q["sql"]])
        self.assertLessEqual(
            content_type_queries,
            2,
            f"the changelog panel issued {content_type_queries} django_content_type queries for twelve rows; "
            "changed_object_type has lost its select_related",
        )

    def test_home(self):
        url = reverse("home")

        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    def test_search(self):
        url = reverse("search")
        params = {
            "q": "foo",
        }

        response = self.client.get(f"{url}?{urllib.parse.urlencode(params)}")
        self.assertHttpStatus(response, 200)

    def test_appropriate_models_included_in_global_search(self):
        # Gather core app configs
        existing_models = []
        global_searchable_models = []
        for app_name in ["circuits", "dcim", "extras", "ipam", "tenancy", "virtualization"]:
            app_config = apps.get_app_config(app_name)
            existing_models += [model._meta.model_name for model in app_config.get_models()]
            global_searchable_models += app_config.searchable_models

        # Remove those models that are not searchable
        existing_models = [model for model in existing_models if model not in GLOBAL_SEARCH_EXCLUDE_LIST]
        existing_models.sort()

        # See if there are any models that are missing from global search
        difference = [model for model in existing_models if model not in global_searchable_models]
        if difference:
            self.fail(
                f"Existing model/models {','.join(difference)} are not included in the searchable_models attribute of the app config.\n"
                "If you do not want the models to be searchable, please include them in the GLOBAL_SEARCH_EXCLUDE_LIST constant in nautobot.core.constants."
            )

    def make_request(self):
        url = reverse("home")
        response = self.client.get(url)

        # Search bar in header
        header_search_bar_pattern = re.compile(
            '<header.*<form action="/search/" class="col-4 text-center" data-nb-live-search-path="/live-search/" id="header_search" method="get" role="search">.*</form>.*</header>'
        )
        header_search_bar_result = header_search_bar_pattern.search(
            response.content.decode(response.charset).replace("\n", "")
        )

        return header_search_bar_result

    def test_search_bar_not_visible_if_user_not_authenticated(self):
        self.client.logout()

        header_search_bar_result = self.make_request()

        self.assertIsNone(header_search_bar_result)

    def test_search_bar_visible_if_user_authenticated(self):
        header_search_bar_result = self.make_request()

        self.assertIsNotNone(header_search_bar_result)

    @override_settings(VERSION="1.2.3")
    def test_footer_version_visible_authenticated_users_only(self):
        url = reverse("home")
        response = self.client.get(url)
        response_content = response.content.decode(response.charset).replace("\n", "")

        footer_hostname_version_pattern = re.compile(r"<span>\s+\S+\s+\(v1\.2\.3\)\s+</span>")
        self.assertRegex(response_content, footer_hostname_version_pattern)

        self.client.logout()
        response = self.client.get(url)
        response_content = response.content.decode(response.charset).replace("\n", "")
        self.assertNotRegex(response_content, footer_hostname_version_pattern)

    def test_banners_markdown(self):
        url = reverse("home")
        with override_settings(
            BANNER_TOP="# Hello world",
            BANNER_BOTTOM="[info](https://nautobot.com)",
        ):
            response = self.client.get(url)
        self.assertBodyContains(response, "<h1>Hello world</h1>", html=True)
        self.assertBodyContains(
            response, '<a href="https://nautobot.com" rel="noopener noreferrer">info</a>', html=True
        )

        with override_settings(BANNER_LOGIN="_Welcome to Nautobot!_"):
            self.client.logout()
            response = self.client.get(reverse("login"))
        self.assertBodyContains(response, "<em>Welcome to Nautobot!</em>", html=True)

    def test_banners_no_xss(self):
        url = reverse("home")
        with override_settings(
            BANNER_TOP='<script>alert("Hello from above!");</script>',
            BANNER_BOTTOM='<script>alert("Hello from below!");</script>',
        ):
            response = self.client.get(url)
        self.assertNotIn("Hello from above", response.content.decode(response.charset))
        self.assertNotIn("Hello from below", response.content.decode(response.charset))

        with override_settings(BANNER_LOGIN='<script>alert("Welcome to Nautobot!");</script>'):
            self.client.logout()
            response = self.client.get(reverse("login"))
        self.assertNotIn("Welcome to Nautobot!", response.content.decode(response.charset))

    def test_homepage_layout_panels_empty(self):
        """
        Validate that homepage layout panels render empty when user has no required permissions.
        """
        url = reverse("home")
        response = self.client.get(url)
        self.assertBodyContains(
            response,
            """
                <div
                    id="draggable-homepage-panels"
                    class="row nb-draggable-container"
                    data-nb-draggable-flow="column"
                    hx-ext="json-enc"
                    hx-swap="none"
                    hx-vals="javascript:{homepage_layout:{panels:window.nb.homepage.serializePanels()}}"
                >
                    <div class="col-md-6 col-xl-4 col-xxl-3 ms-auto nb-panel-group order-md-0 order-xl-0"></div>
                    <div class="col-md-6 col-xl-4 col-xxl-3 ms-auto nb-panel-group order-md-1 order-xl-0"></div>
                    <div class="col-md-6 col-xl-4 col-xxl-3 ms-auto nb-panel-group order-md-0 order-xl-0"></div>
                    <div class="col-md-6 col-xl-4 col-xxl-3 ms-auto nb-panel-group order-md-1 order-xl-0"></div>
                </div>
            """,
            html=True,
        )

    def test_homepage_layout_panels_filtered_by_user_permissions(self):
        """
        Validate that homepage layout panels render only those panels which user is permitted to view.
        """
        self.add_permissions("dcim.view_device", "dcim.view_location", "ipam.view_prefix", "ipam.view_ipaddress")

        url = reverse("home")
        response = self.client.get(url)

        self.assertBodyContains(
            response, """<h2 class="d-inline fs-4 fw-bold nb-text-none text-body">Organization</h2>""", html=True
        )
        self.assertBodyContains(
            response, """<h3 class="fw-normal fs-4 lh-base"><a href="/dcim/locations/">Locations</a></h3>""", html=True
        )
        self.assertBodyContains(
            response, """<h2 class="d-inline fs-4 fw-bold nb-text-none text-body">DCIM</h2>""", html=True
        )
        self.assertBodyContains(
            response, """<h3 class="fw-normal fs-4 lh-base"><a href="/dcim/devices/">Devices</a></h3>""", html=True
        )
        self.assertBodyContains(
            response, """<h2 class="d-inline fs-4 fw-bold nb-text-none text-body">IPAM</h2>""", html=True
        )
        self.assertBodyContains(
            response, """<h3 class="fw-normal fs-4 lh-base"><a href="/ipam/prefixes/">Prefixes</a></h3>""", html=True
        )
        self.assertBodyContains(
            response,
            """<h3 class="fw-normal fs-4 lh-base"><a href="/ipam/ip-addresses/">IP Addresses</a></h3>""",
            html=True,
        )


class AppDocsViewTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.test_app_label = "test_app"
        self.test_base_url = "test-app"

        # Create temp docs dir
        # I use tearDown to clean up, so this is save
        self.temp_dir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.docs_path = Path(self.temp_dir.name) / "docs"
        self.docs_path.mkdir(parents=True)
        (self.docs_path / "index.html").write_text("<html>Test Index</html>")
        (self.docs_path / "css/style.css").parent.mkdir(parents=True, exist_ok=True)
        (self.docs_path / "css/style.css").write_text("body { background: #fff; }")

    def tearDown(self):
        self.temp_dir.cleanup()
        super().tearDown()

    def test_docs_index_redirect(self):
        """Ensure /docs/<base_url>/ redirects to /docs/<base_url>/index.html."""
        url = reverse("docs_index_redirect", kwargs={"app_base_url": self.test_base_url})
        response = self.client.get(url, follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"/docs/{self.test_base_url}/index.html")

    def test_docs_index_redirect_if_not_logged_in(self):
        self.client.logout()
        url = reverse("docs_index_redirect", kwargs={"app_base_url": self.test_base_url})
        response = self.client.get(url, follow=False)

        # First, the redirect to /docs/<base_url>/index.html
        self.assertEqual(response.status_code, 302)
        redirect_url = f"/docs/{self.test_base_url}/index.html"
        self.assertEqual(response["Location"], redirect_url)

        # Follow the redirect to AppDocsView, which should require login
        response = self.client.get(redirect_url)
        self.assertRedirects(
            response,
            expected_url=f"{reverse('login')}?next={redirect_url}",
            status_code=302,
            target_status_code=200,
        )

    def test_docs_file_redirect_if_not_logged_in(self):
        self.client.logout()
        url = reverse("docs_file", kwargs={"app_base_url": self.test_base_url, "path": "css/style.css"})
        response = self.client.get(url)
        # LoginRequiredMixin redirects to /accounts/login/
        self.assertRedirects(
            response,
            expected_url=f"{reverse('login')}?next={url}",
            status_code=302,
            target_status_code=200,
        )

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_access_denied_path_traversal_attempts(self, mock_resources_files):
        """Ensure ../ or similar traversal patterns are rejected."""
        mock_resources_files.return_value = Path(self.temp_dir.name)

        malicious_paths = [
            "../settings.py",
            "../../etc/passwd",
            "docs/../../secret.txt",
        ]

        for path in malicious_paths:
            with self.subTest(path=path):
                url = reverse("docs_file", kwargs={"app_base_url": self.test_base_url, "path": path})
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_serve_index_html_logged_in(self, mock_resources_files):
        mock_resources_files.return_value = Path(self.temp_dir.name)
        url = reverse("docs_index_redirect", kwargs={"app_base_url": self.test_base_url, "path": "index.html"})
        response = self.client.get(url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test Index")
        self.assertEqual(response["Content-Type"], "text/html")

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_serve_css_logged_in(self, mock_resources_files):
        mock_resources_files.return_value = Path(self.temp_dir.name)
        url = reverse("docs_file", kwargs={"app_base_url": self.test_base_url, "path": "css/style.css"})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "background: #fff;")
        self.assertEqual(response["Content-Type"], "text/css")

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_docs_index_nonexistent_app(self, mock_resources_files):
        mock_resources_files.return_value = Path(self.temp_dir.name)
        url = reverse("docs_index_redirect", kwargs={"app_base_url": "nonexistent-app"})
        response = self.client.get(url, follow=True)
        self.assertEqual(response.status_code, 404)
        self.assertJSONEqual(response.content, {"detail": "Unknown base_url 'nonexistent-app'."})

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_docs_file_nonexistent_app(self, mock_resources_files):
        mock_resources_files.return_value = Path(self.temp_dir.name)
        url = reverse("docs_file", kwargs={"app_base_url": "nonexistent-app", "path": "css/style.css"})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)
        self.assertJSONEqual(response.content, {"detail": "Unknown base_url 'nonexistent-app'."})

    @mock.patch.dict("nautobot.core.views.BASE_URL_TO_APP_LABEL", {"test-app": "test_app"})
    @mock.patch("nautobot.core.views.resources.files")
    def test_nonexistent_file(self, mock_resources_files):
        mock_resources_files.return_value = Path(self.temp_dir.name)
        test_cases = ["/../missing.html", "//../missing.html", "missing.html", "missing_dir/missing.html"]
        for path in test_cases:
            with self.subTest(path=path):
                url = reverse("docs_file", kwargs={"app_base_url": self.test_base_url, "path": path})
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertIn("File", response.json()["detail"])


class MediaViewTestCase(TestCase):
    def test_media_unauthenticated(self):
        """
        Test that unauthenticated users are redirected to login when accessing media files whether they exist or not.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(
                MEDIA_ROOT=temp_dir,
                BRANDING_FILEPATHS={"logo": os.path.join("branding", "logo.txt")},
            ):
                file_path = os.path.join(temp_dir, "foo.txt")
                url = reverse("media", kwargs={"path": "foo.txt"})
                self.client.logout()

                # Unauthenticated request to nonexistent media file should redirect to login page
                response = self.client.get(url)
                self.assertRedirects(
                    response, expected_url=f"{reverse('login')}?next={url}", status_code=302, target_status_code=200
                )

                # Unauthenticated request to existent media file should redirect to login page as well
                with open(file_path, "w") as f:
                    f.write("Hello, world!")
                response = self.client.get(url)
                self.assertRedirects(
                    response, expected_url=f"{reverse('login')}?next={url}", status_code=302, target_status_code=200
                )

    def test_branding_media(self):
        """
        Test that users can access branding files listed in `settings.BRANDING_FILEPATHS` regardless of authentication.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(
                MEDIA_ROOT=temp_dir,
                BRANDING_FILEPATHS={"logo": os.path.join("branding", "logo.txt")},
            ):
                os.makedirs(os.path.join(temp_dir, "branding"))
                file_path = os.path.join(temp_dir, "branding", "logo.txt")
                with open(file_path, "w") as f:
                    f.write("Hello, world!")

                url = reverse("media", kwargs={"path": "branding/logo.txt"})

                # Authenticated request succeeds
                response = self.client.get(url)
                self.assertHttpStatus(response, 200)
                self.assertIn("Hello, world!", b"".join(response).decode(response.charset))

                # Unauthenticated request also succeeds
                self.client.logout()
                response = self.client.get(url)
                self.assertHttpStatus(response, 200)
                self.assertIn("Hello, world!", b"".join(response).decode(response.charset))

    def test_media_authenticated(self):
        """
        Test that authenticated users can access regular media files stored in the `MEDIA_ROOT`.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(MEDIA_ROOT=temp_dir):
                file_path = os.path.join(temp_dir, "foo.txt")
                with open(file_path, "w") as f:
                    f.write("Hello, world!")

                url = reverse("media", kwargs={"path": "foo.txt"})
                response = self.client.get(url)
                self.assertHttpStatus(response, 200)
                self.assertIn("Hello, world!", b"".join(response).decode(response.charset))


class SearchContentTypeView(TestCase):
    def setUp(self):
        super().setUp()
        self.add_permissions("dcim.view_location")

    def test_search_content_type(self):
        response = self.client.get(
            reverse("search_content_type", kwargs={"content_type": "dcim.location"}), headers={"HX-Request": "true"}
        )
        self.assertBodyContains(
            response, '<h2 class="modal-title" id="embedded-action-modal-title">Search locations</h2>', html=True
        )
        # Asserting that the field label is present is much simpler and almost equally as reliable as asserting the field itself.
        self.assertBodyContains(response, '<label for="embedded_id_location_type">Location type:</label>', html=True)
        self.assertBodyContains(response, '<label for="embedded_id_q">Search:</label>', html=True)
        self.assertBodyContains(response, '<div class="nb-embedded-search-results">', html=True)

    def test_search_content_type_renders_q_field_last(self):
        response = self.client.get(
            reverse("search_content_type", kwargs={"content_type": "dcim.location"}), headers={"HX-Request": "true"}
        )
        self.assertHttpStatus(response, 200)
        rendered_fields = re.findall(r'id="embedded_id_([^"]+)"', response.content.decode(response.charset))
        self.assertIn("q", rendered_fields)
        self.assertEqual(rendered_fields[-1], "q")

    def test_search_content_type_renders_no_q_field_when_filter_form_has_none(self):
        base_fields = LocationFilterForm.base_fields  # pylint: disable=no-member
        base_fields_without_q = {name: field for name, field in base_fields.items() if name != "q"}
        with mock.patch.object(LocationFilterForm, "base_fields", base_fields_without_q):
            response = self.client.get(
                reverse("search_content_type", kwargs={"content_type": "dcim.location"}),
                headers={"HX-Request": "true"},
            )
        self.assertHttpStatus(response, 200)
        rendered_fields = re.findall(r'id="embedded_id_([^"]+)"', response.content.decode(response.charset))
        self.assertIn("location_type", rendered_fields)
        self.assertNotIn("q", rendered_fields)

    def test_search_content_type_with_initial_value(self):
        location_type = LocationType.objects.create(name="Test Location Type")
        response = self.client.get(
            reverse("search_content_type", kwargs={"content_type": "dcim.location"})
            + f"?location_type={location_type.name}",
            headers={"HX-Request": "true"},
        )
        self.assertBodyContains(
            response, f'<option selected value="{location_type.name}">{location_type.name}</option>', html=True
        )

    def test_search_content_type_bad_request_when_no_htmx(self):
        response = self.client.get(reverse("search_content_type", kwargs={"content_type": "dcim.location"}))
        self.assertEqual(response.status_code, 400)


class LiveSearchViewTestCase(TestCase):
    """Unit tests for the LiveSearchView."""

    @classmethod
    def setUpTestData(cls):
        location_type = LocationType.objects.first()
        status = Status.objects.first()
        cls.locations = [
            Location.objects.create(name=f"Location #{i}", location_type=location_type, status=status)
            for i in range(0, 20)
        ]

    def setUp(self):
        super().setUp()
        self.add_permissions("dcim.view_location")

    def test_get_unauthenticated_redirects(self):
        """Unauthenticated access redirects to the login page."""
        self.client.logout()
        url = reverse("live_search", kwargs={"path": reverse("dcim:location_list")[1:]}, query={"q": "test"})
        response = self.client.get(url)
        expected_params = urllib.parse.urlencode({"next": url})
        self.assertRedirects(response, f"{reverse('login')}?{expected_params}")

    def test_live_search_results(self):
        """GET with ?q renders table with no more than 10 matching search results, with "More..." button."""
        response = self.client.get(
            reverse("live_search", kwargs={"path": reverse("dcim:location_list")[1:]}, query={"q": "location #"}),
            headers={"HX-Request": "true"},
        )
        self.assertBodyContains(response, '<table class="table nb-table-headings">')  # Confirm that table is rendered.
        # Expect only the first 10 matching results to be displayed.
        for location in self.locations[:10]:
            self.assertContains(response, f'<a href="{location.get_absolute_url()}">{location.name}</a>', html=True)
        # Even when there are more matches, there should no more than 10 results displayed at once.
        for location in self.locations[10:]:
            self.assertNotContains(response, f'<a href="{location.get_absolute_url()}">{location.name}</a>', html=True)
        # In case when there are more results than just the 10 displayed, expect "More..." button to be rendered.
        self.assertContains(
            response,
            '<a class="nb-search-list-group-item text-secondary" href="/dcim/locations/?q=location+%23">More...</a>',
            html=True,
        )

    def test_live_search_single_result(self):
        """GET with a very specific ?q renders table with a single matching result, without "More..." button."""
        response = self.client.get(
            reverse("live_search", kwargs={"path": reverse("dcim:location_list")[1:]}, query={"q": "location #0"}),
            headers={"HX-Request": "true"},
        )
        self.assertBodyContains(response, '<table class="table nb-table-headings">')  # Confirm that table is rendered.
        # Expect only the single matching result to be displayed.
        for location in self.locations[:1]:
            self.assertContains(response, f'<a href="{location.get_absolute_url()}">{location.name}</a>', html=True)
        # Make sure all other non-matching results are not displayed.
        for location in self.locations[1:]:
            self.assertNotContains(response, f'<a href="{location.get_absolute_url()}">{location.name}</a>', html=True)
        # In case when there are no more results than those displayed, expect "More..." button not to be rendered.
        self.assertNotContains(
            response,
            '<a class="nb-search-list-group-item text-secondary" href="/dcim/locations/?q=location+%230">More...</a>',
            html=True,
        )

    def test_live_search_job_row_links_to_run(self):
        """The Job row and its play link should lead to the same Run/Schedule page."""
        self.add_permissions("extras.view_job", "extras.run_job")
        job = Job.objects.get(name="Export Object List")
        Job.objects.filter(pk=job.pk).update(enabled=True, installed=True)
        response = self.client.get(
            reverse("live_search", kwargs={"path": reverse("extras:job_list")[1:]}, query={"q": job.name}),
            headers={"HX-Request": "true"},
        )
        run_url = reverse("extras:job_run", kwargs={"pk": job.pk})
        self.assertContains(response, f'href="{run_url}"')
        self.assertContains(response, f'onclick="window.location.href = &quot;{run_url}&quot;;"')

    def test_live_search_disables_unrunnable_job_rows(self):
        """Neither the name link nor the row can open a Job the user cannot run."""
        self.add_permissions("extras.view_job")
        job = Job.objects.get(name="Export Object List")
        search_url = reverse("live_search", kwargs={"path": reverse("extras:job_list")[1:]}, query={"q": job.name})
        run_url = reverse("extras:job_run", kwargs={"pk": job.pk})

        for enabled, installed, can_run in ((True, True, False), (False, True, True), (True, False, True)):
            with self.subTest(enabled=enabled, installed=installed, can_run=can_run):
                Job.objects.filter(pk=job.pk).update(enabled=enabled, installed=installed)
                if can_run:
                    self.add_permissions("extras.run_job")
                response = self.client.get(search_url, headers={"HX-Request": "true"})
                self.assertContains(response, job.name)
                self.assertContains(response, 'aria-disabled="true"')
                self.assertNotContains(response, run_url)

    def test_live_search_empty(self):
        """GET with ?q with no matches response is empty."""
        response = self.client.get(
            reverse(
                "live_search", kwargs={"path": reverse("dcim:location_list")[1:]}, query={"q": "non existent location"}
            ),
            headers={"HX-Request": "true"},
        )
        self.assertContains(response, "No locations found")

    def test_live_search_bad_request_when_no_htmx(self):
        """Non-HTMX requests are not supported."""
        response = self.client.get(
            reverse("live_search", kwargs={"path": reverse("dcim:location_list")[1:]}, query={"q": "test"})
        )
        self.assertEqual(response.text, "Endpoint in question supports only HTMX-made requests.")
        self.assertEqual(response.status_code, 400)

    def test_live_search_bad_request_when_no_path(self):
        """List view `path` is required."""
        response = self.client.get(reverse("live_search"))
        self.assertEqual(response.text, "List view `path` is missing in the requested URL.")
        self.assertEqual(response.status_code, 400)


class ViewportMetaTestCase(TestCase):
    """
    The viewport meta tag must not disable zooming (WCAG 1.4.4 Resize Text).

    This is asserted here, rather than left to the axe-core integration tests, because it is a single-line regression
    that is easy to reintroduce -- `user-scalable=no` is a common workaround for iOS Safari auto-zooming focused inputs --
    and because a unit test runs on every suite rather than only when Selenium is available.
    """

    def test_viewport_permits_zoom(self):
        response = self.client.get(reverse("home"))
        self.assertHttpStatus(response, 200)
        body = response.content.decode(response.charset)

        match = re.search(r'<meta name="viewport" content="([^"]*)"', body)
        self.assertIsNotNone(match, "No viewport meta tag found")
        content = match.group(1)

        self.assertNotIn("user-scalable=no", content.replace(" ", ""))
        self.assertNotIn("maximum-scale", content, "maximum-scale caps zoom and fails WCAG 1.4.4")


class MessagesViewTestCase(TestCase):
    def test_get_unauthenticated_redirects(self):
        """Unauthenticated access navigates the browser to the login page."""
        self.client.logout()
        response = self.client.get(reverse("messages"), headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        redirect = urllib.parse.urlsplit(response.headers["HX-Redirect"])
        self.assertEqual(redirect.path, reverse("login"))
        self.assertEqual(urllib.parse.parse_qs(redirect.query)["next"], [reverse("messages")])

    def test_signed_out_pages_do_not_watch_for_messages(self):
        """The login page does not poll for messages, which would only redirect it back to the login view."""
        self.client.logout()
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, "watchMessages")

    def test_signed_in_pages_watch_for_messages(self):
        """A page rendered for an authenticated user starts polling for new messages."""
        response = self.client.get(reverse("home"))
        self.assertContains(response, f"window.nb.messages.watchMessages('{reverse('messages')}');")

    def build_request(self):
        request = RequestFactory().get("/messages/", headers={"HX-Request": "true"})
        # Use `CookieStorage` for test simplicity, `SessionStorage` which is actually in use would require additionally mocking session middleware.
        request._messages = messages.storage.cookie.CookieStorage(request)
        request.user = self.user
        return request

    def test_empty(self):
        """When there are no messages queued, response contains an empty header_messages container."""
        response = self.client.get(reverse("messages"), headers={"HX-Request": "true"})
        self.assertBodyContains(
            response, '<div aria-atomic="false" aria-live="polite" id="header_messages"></div>', html=True
        )

    def test_messages(self):
        """When there are messages queued, response contains them as ephemeral toasts."""
        request = self.build_request()
        messages.info(request, "Test info message")
        messages.success(request, "Test success message")
        response = MessagesView.as_view()(request)
        self.assertBodyContains(
            response, '<div aria-atomic="false" aria-live="polite" id="header_messages"></div>', html=True
        )
        self.assertBodyContains(response, "nb-toast-info")
        self.assertBodyContains(response, "Test info message")
        self.assertBodyContains(response, "nb-toast-success")
        self.assertBodyContains(response, "Test success message")
        self.assertNotContains(response, 'data-bs-autohide="false"')

    def test_header_messages(self):
        """Messages tagged `header_message` are rendered in the header_messages container instead of as toasts."""
        request = self.build_request()
        messages.warning(request, "Test header message", extra_tags="header_message")
        response = MessagesView.as_view()(request)
        self.assertBodyContains(
            response,
            """
                <div aria-atomic="false" aria-live="polite" id="header_messages">
                    <div class="alert alert-warning alert-dismissable" role="alert">
                        <button type="button" class="btn-close float-end" data-bs-dismiss="alert" aria-label="Close"></button>
                        Test header message
                    </div>
                </div>
            """,
            html=True,
        )
        self.assertNotContains(response, "nb-toast")

    def test_indefinite_messages(self):
        """Messages tagged `indefinite` are rendered as toasts that do not dismiss themselves."""
        request = self.build_request()
        messages.error(request, "Test indefinite message", extra_tags="indefinite")
        response = MessagesView.as_view()(request)
        self.assertBodyContains(
            response, '<div aria-atomic="false" aria-live="polite" id="header_messages"></div>', html=True
        )
        self.assertBodyContains(response, "nb-toast-danger")
        self.assertBodyContains(response, "Test indefinite message")
        self.assertBodyContains(response, 'data-bs-autohide="false"')

    def test_header_message_indefinite_messages(self):
        """Messages tagged both `header_message` and `indefinite` are rendered as alerts, ignoring the `indefinite` tag."""
        request = self.build_request()
        messages.warning(request, "Test indefinite header message", extra_tags="header_message indefinite")
        response = MessagesView.as_view()(request)
        self.assertBodyContains(
            response,
            """
                <div aria-atomic="false" aria-live="polite" id="header_messages">
                    <div class="alert alert-warning alert-dismissable" role="alert">
                        <button type="button" class="btn-close float-end" data-bs-dismiss="alert" aria-label="Close"></button>
                        Test indefinite header message
                    </div>
                </div>
            """,
            html=True,
        )
        self.assertNotContains(response, "nb-toast")

    def test_search_content_type_bad_request_when_no_htmx(self):
        """Request made from a client other than HTMX results in HTTP 400 response."""
        response = self.client.get(reverse("search_content_type", kwargs={"content_type": "dcim.location"}))
        self.assertEqual(response.status_code, 400)


@override_settings(BRANDING_TITLE="Nautobot")
class SearchFieldsTestCase(TestCase):
    def test_search_bar_redirect_to_login(self):
        self.client.logout()
        response = self.client.get(reverse("search") + "?q=prefix")
        # Assert that if the user is not logged in
        # SearchForm will redirect the user to the login Page
        self.assertEqual(response.status_code, 302)

    def test_global_search_bar_scoped_to_model(self):
        self.add_permissions("dcim.view_location", "dcim.view_device")

        # Assert model search bar present in list UI
        response = self.client.get(reverse("dcim:location_list"))
        self.assertBodyContains(
            response,
            '<input aria-label="Search" aria-placeholder="Press Ctrl+K to search" autocomplete="off" class="form-control nb-text-transparent" name="q" type="search" role="searchbox" value="">',
            html=True,
        )
        self.assertBodyContains(
            response,
            """
                <span class="badge border" data-nb-link="/dcim/locations/"><!--
                    -->in: Locations<!--
                    --><button tabindex="-1" type="button">
                    <span aria-hidden="true" class="mdi mdi-close"></span>
                    <span class="visually-hidden">Remove</span>
                </button>
            """,
            html=True,
        )

        response = self.client.get(reverse("dcim:device_list"))
        self.assertBodyContains(
            response,
            '<input aria-label="Search" aria-placeholder="Press Ctrl+K to search" autocomplete="off" class="form-control nb-text-transparent" name="q" type="search" role="searchbox" value="">',
            html=True,
        )
        self.assertBodyContains(
            response,
            """
                <span class="badge border" data-nb-link="/dcim/devices/"><!--
                    -->in: Devices<!--
                    --><button tabindex="-1" type="button">
                    <span aria-hidden="true" class="mdi mdi-close"></span>
                    <span class="visually-hidden">Remove</span>
                </button>
            """,
            html=True,
        )


class SearchViewTestCase(TestCase):
    """Unit tests for the SearchView."""

    @classmethod
    def setUpTestData(cls):
        location_type = LocationType.objects.get(name="Campus")
        active_status = Status.objects.get(name="Active")
        cls.location = Location.objects.create(
            name="SearchViewTestUniqueLocation",
            location_type=location_type,
            status=active_status,
        )

    def test_get_unauthenticated_redirects(self):
        """Unauthenticated access redirects to the login page."""
        self.client.logout()
        response = self.client.get(reverse("search"), {"q": "test"})
        expected_params = urllib.parse.urlencode({"next": reverse("search") + "?q=test"})
        self.assertRedirects(response, f"{reverse('login')}?{expected_params}")

    def test_get_unauthenticated_redirects_htmx(self):
        """Unauthenticated HTMX access navigates the browser to the login page."""
        self.client.logout()
        response = self.client.get(reverse("search"), {"q": "test"}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        redirect = urllib.parse.urlsplit(response.headers["HX-Redirect"])
        self.assertEqual(redirect.path, reverse("login"))
        self.assertEqual(urllib.parse.parse_qs(redirect.query)["next"], [reverse("search") + "?q=test"])

    def test_get_no_query_renders_search_form(self):
        """GET without ?q renders the search page, not the results page."""
        response = self.client.get(reverse("search"))
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "search.html")
        # The search form should be present
        self.assertBodyContains(response, "Please enter your desired search in the above search box.")
        # The results container should NOT be present when there is no query
        self.assertNotContains(response, "nb-search-results-tables")

    def test_get_with_query_non_htmx(self):
        """GET with ?q but without an HTMX header renders search.html with all searchable models."""
        response = self.client.get(reverse("search"), {"q": "test"})
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "search.html")
        # search.html renders the results container with an HTMX trigger for each model in parallel
        self.assertIn("searchable_models", response.context)
        self.assertContains(response, "nb-search-results-tables")
        # Assert no duplicate entries in searchable_models context
        self.assertEqual(len(response.context["searchable_models"]), len(set(response.context["searchable_models"])))
        # Assert special-case ordering of searchable_models
        self.assertEqual(
            ["dcim.device", "dcim.location", "ipam.prefix", "ipam.ipaddress"],
            response.context["searchable_models"][:4],
        )
        # Others are ordered alphabetically by app label then by model name - spot check a few
        self.assertLess(
            response.context["searchable_models"].index("dcim.devicefamily"),
            response.context["searchable_models"].index("dcim.devicetype"),
        )
        self.assertLess(
            response.context["searchable_models"].index("dcim.rack"),
            response.context["searchable_models"].index("dcim.rackgroup"),
        )
        self.assertLess(
            response.context["searchable_models"].index("dcim.virtualdevicecontext"),
            response.context["searchable_models"].index("extras.contact"),
        )
        # Apps come after core models - spot check
        self.assertLess(
            response.context["searchable_models"].index("virtualization.virtualmachine"),
            response.context["searchable_models"].index("example_app.examplemodel"),
        )

    def test_htmx_with_matching_results(self):
        """HTMX request for dcim.location with a matching query returns a populated table."""
        self.add_permissions("dcim.view_location")
        response = self.client.get(
            reverse("search"),
            {"q": "SearchViewTestUniqueLocation", "model": "dcim.location"},
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
        self.assertIsNotNone(response.context["table"])
        self.assertContains(response, str(self.location.pk))

    def test_htmx_with_no_matching_results(self):
        """HTMX request for dcim.location with a non-matching query returns table=None."""
        self.add_permissions("dcim.view_location")
        response = self.client.get(
            reverse("search"),
            {"q": "zzz_no_match_xyzzy_abc123", "model": "dcim.location"},
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
        self.assertIsNone(response.context["table"])
        self.assertNotContains(response, str(self.location.pk))

    def test_htmx_invalid_model_falls_back_gracefully(self):
        """HTMX request with an unrecognised model parameter falls back without error."""
        response = self.client.get(
            reverse("search"),
            {"q": "test", "model": "notanapp.notamodel"},
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
        self.assertIsNone(response.context["table"])
        self.assertNotContains(response, str(self.location.pk))

    def test_htmx_all_searchable_models_return_valid_responses(self):
        """HTMX request for each model in the searchable_models list returns a valid response."""
        searchable_models = []
        for app_config in apps.get_app_configs():
            if hasattr(app_config, "searchable_models"):
                searchable_models += [
                    f"{app_config.label.lower()}.{modelname}" for modelname in app_config.searchable_models
                ]
        for label in searchable_models:
            with self.subTest(label=label):
                self.add_permissions(f"{label.split('.')[0]}.view_{label.split('.')[1]}")
                model = get_model_from_name(label)
                filterset_class = get_filterset_for_model(model)
                if filterset_class is not None:
                    response = self.client.get(
                        reverse("search"),
                        {"q": "1", "model": label},
                        headers={"HX-Request": "true"},
                    )
                    self.assertHttpStatus(response, 200)
                    self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
                    qs = filterset_class({"q": "1"}, model.objects.all()).qs
                    if qs.exists():
                        self.assertIsNotNone(response.context["table"])
                        for pk in qs.values_list("pk", flat=True)[:SEARCH_MAX_RESULTS]:
                            self.assertContains(response, str(pk))
                    else:
                        self.assertIsNone(response.context["table"])

                    response = self.client.get(
                        reverse("search"),
                        {"q": "a", "model": label},
                        headers={"HX-Request": "true"},
                    )
                    self.assertHttpStatus(response, 200)
                    self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
                    qs = filterset_class({"q": "a"}, model.objects.all()).qs
                    if qs.exists():
                        self.assertIsNotNone(response.context["table"])
                        for pk in qs.values_list("pk", flat=True)[:SEARCH_MAX_RESULTS]:
                            self.assertContains(response, str(pk))
                    else:
                        self.assertIsNone(response.context["table"])
                else:
                    response = self.client.get(
                        reverse("search"),
                        {"q": "1", "model": label},
                        headers={"HX-Request": "true"},
                    )
                    self.assertHttpStatus(response, 200)
                    self.assertTemplateUsed(response, "components/htmx/global_search_one_model.html")
                    self.assertIsNone(response.context["table"])


class FilterFormsTestCase(TestCase):
    def test_support_for_both_default_and_dynamic_filter_form_in_ui(self):
        self.add_permissions("dcim.view_location", "circuits.view_circuit")

        filter_tabs = """
        <ul class="nav nav-tabs" id="filter-tabs">
            <li class="nav-item" role="presentation">
                <a class="active nav-link" data-bs-toggle="tab" href="#default-filter" role="tab">
                    Basic
                </a>
            </li>
            <li class="nav-item" role="presentation">
                <a class="nav-link position-relative" data-bs-toggle="tab" href="#advanced-filter" role="tab">
                    Advanced
                </a>
            </li>
        </ul>
        """

        response = self.client.get(reverse("dcim:location_list"))
        self.assertBodyContains(response, filter_tabs, html=True)

        response = self.client.get(reverse("circuits:circuit_list"))
        self.assertBodyContains(response, filter_tabs, html=True)

    def test_filter_form_drawer_does_not_render_q_field(self):
        """Assert the filter form drawer omits the `q` field, which only the object embedded search form renders."""
        self.add_permissions("dcim.view_location")
        response = self.client.get(reverse("dcim:location_list"))
        self.assertHttpStatus(response, 200)
        rendered_fields = re.findall(r'id="id_([^"]+)"', extract_page_body(response.content.decode(response.charset)))
        self.assertIn("location_type", rendered_fields)
        self.assertNotIn("q", rendered_fields)

    def test_filtering_on_custom_select_filter_field(self):
        """Assert CustomField select and multiple select fields can be filtered using multiple entries"""
        self.add_permissions("dcim.view_location")

        multi_select_cf = CustomField.objects.create(
            type=CustomFieldTypeChoices.TYPE_MULTISELECT, label="Multiple Choice"
        )
        select_cf = CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_SELECT, label="choice")
        choices = ["Foo", "Bar", "FooBar"]
        for cf in [multi_select_cf, select_cf]:
            cf.content_types.set([ContentType.objects.get_for_model(Location)])
            CustomFieldChoice.objects.create(custom_field=cf, value=choices[0])
            CustomFieldChoice.objects.create(custom_field=cf, value=choices[1])
            CustomFieldChoice.objects.create(custom_field=cf, value=choices[2])

        locations = Location.objects.all()[:3]
        for idx, location in enumerate(locations):
            location.cf[multi_select_cf.key] = choices[:2]
            location.cf[select_cf.key] = choices[idx]
            location.save()

        query_param = (
            f"?cf_{multi_select_cf.key}={choices[0]}&cf_{multi_select_cf.key}={choices[1]}"
            f"&cf_{select_cf.key}={choices[0]}&cf_{select_cf.key}={choices[1]}"
        )
        url = reverse("dcim:location_list") + query_param
        response = self.client.get(url, headers={"HX-Request": "true"})
        self.assertBodyContains(response, locations[0].name, html=True)
        self.assertBodyContains(response, locations[1].name, html=True)

    def test_filtering_crafted_query_params(self):
        """Test for reflected-XSS vulnerability GHSA-jxgr-gcj5-cqqg."""
        self.add_permissions("dcim.view_location")
        query_param = "?location_type=1 onmouseover=alert('hi') foo=bar"
        url = reverse("dcim:location_list") + query_param
        response = self.client.get(url)
        # The important thing here is that the data-nb-value and value are correctly quoted
        self.assertBodyContains(
            response,
            """
            <span class="badge" data-nb-value="1 onmouseover=alert(&#x27;hi&#x27;) foo=bar"><!--
                --><button class="nb-dynamic-filter-remove" type="button">
                    <span aria-hidden="true" class="mdi mdi-close"></span>
                    <span class="visually-hidden">Remove</span>
                </button><!--
                -->1 onmouseover=alert(&#x27;hi&#x27;) foo=bar<!--
                --><input name="location_type" type="hidden" value="1 onmouseover=alert(&#x27;hi&#x27;) foo=bar">
            </span>
            """,
            html=True,
        )


class ForceScriptNameTestcase(TestCase):
    """Basic test to assert that `settings.FORCE_SCRIPT_NAME` works as intended."""

    @override_settings(
        FORCE_SCRIPT_NAME="/nautobot/",
    )
    @override_script_prefix("/nautobot/")
    def test_subdirectory_routes(self):
        # We must call `set_script_prefix()` to set the URL resolver script prefix outside of the
        # request/response cycle (e.g. in scripts/tests) to generate correct URLs when `SCRIPT_NAME`
        # is not `/`.
        #
        # We must then call it again to reset the script pefix after we're done because
        # the state is stored in the thread-local scope and will "infect" other tests.
        prefix = get_script_prefix()
        self.assertEqual(prefix, "/nautobot/")

        # And that routes will start w/ the prefix vs. just "/" (the default).
        routes = ("home", "login", "search", "api-root")
        for route in routes:
            url = reverse(route)
            self.assertTrue(url.startswith(prefix))


class TableConfigDrawerTestCase(TestCase):
    """Test TableConfigForm logic for column order."""

    def setUp(self):
        super().setUp()
        self.add_permissions("circuits.view_provider", "extras.view_savedview")
        self.request = RequestFactory().get("/circuits/providers/")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

        table = ProviderTable(Provider.objects.all(), user=self.user)
        table.request = self.request
        self.form = TableConfigForm(table)
        self.default_order = [col[0] for col in self.form.fields["columns"].choices]
        self.default_visible_columns = table.visible_columns.copy()

        custom_order = self.default_order.copy()
        custom_order[0], custom_order[-1] = custom_order[-1], custom_order[0]
        self.saved_order = custom_order.copy()

        self.custom_visible_columns = table.visible_columns.copy()
        self.custom_visible_columns.remove("asn")

        saved_view_config = {
            "filter_params": {},
            "pagination_count": 50,
            "sort_order": [],
            "table_config": {
                "ProviderTable": {
                    "columns": self.custom_visible_columns,
                    "columns_order": self.saved_order,
                }
            },
        }

        self.saved_view = SavedView.objects.create(
            name="Saved View 1",
            owner=self.user,
            view="circuits:provider_list",
            is_global_default=False,
            config=saved_view_config,
        )

    def test_intitial_order_matches_table_columns(self):
        """Assert that the initial columns in the table match the default form."""
        fields_columns = list(ProviderTable.base_columns.keys())
        # Note:, this adjusts for the pk that is not considered in filter form. If more columns
        # change in future you may need to update this logic to account for these differences.
        fields_columns.remove("pk")
        self.assertEqual(fields_columns, self.default_order)

    def test_filter_column_default(self):
        """Assert that the default order is used when no user preference is set."""
        table = ProviderTable(Provider.objects.all(), user=self.user)
        table.request = self.request
        form = TableConfigForm(table)
        new_order = [col[0] for col in form.fields["columns"].choices]
        self.assertEqual(new_order, self.default_order)
        self.assertEqual(table.visible_columns, self.default_visible_columns)

    def test_filter_column_change_order(self):
        """Assert that a custom user order is used when set."""
        custom_order = list(reversed(self.default_order))
        self.user.set_config(f"tables.{self.form.table_name}.columns_order", custom_order, commit=True)
        selected_columns = custom_order[0:2]
        self.user.set_config(f"tables.{self.form.table_name}.columns", selected_columns, commit=True)
        table = ProviderTable(Provider.objects.all(), user=self.user)
        table.request = self.request
        form = TableConfigForm(table)
        new_order = [col[0] for col in form.fields["columns"].choices]
        self.assertNotEqual(new_order, self.default_order)
        self.assertEqual(new_order, custom_order)
        self.assertEqual(selected_columns, table.visible_columns)

    def test_filter_column_saved_view(self):
        """Assert that a custom user order is used when a saved view is set."""
        table = ProviderTable(Provider.objects.all(), user=self.user, saved_view=self.saved_view)
        request = RequestFactory().get("/circuits/providers/", data={"saved_view": self.saved_view.pk})
        request.id = uuid.uuid4()
        request.user = self.user
        table.request = request

        form = TableConfigForm(table)
        new_order = [col[0] for col in form.fields["columns"].choices]
        self.assertNotEqual(new_order, self.default_order)
        self.assertEqual(new_order, self.saved_order)
        self.assertEqual(self.custom_visible_columns, table.visible_columns)

    def test_filter_column_saved_view_but_revert(self):
        """Assert that when a saved view is set but overwritten, the local custom order is used."""
        custom_order = list(reversed(self.default_order))
        self.user.set_config(f"tables.{self.form.table_name}.columns_order", custom_order, commit=True)
        selected_columns = custom_order[0:2]
        self.user.set_config(f"tables.{self.form.table_name}.columns", selected_columns, commit=True)

        table = ProviderTable(
            Provider.objects.all(), user=self.user, saved_view=self.saved_view, table_changes_pending=True
        )
        request = RequestFactory().get(
            "/circuits/providers/", data={"saved_view": self.saved_view.pk, "table_changes_pending": "true"}
        )
        request.id = uuid.uuid4()
        request.user = self.user
        table.request = request

        form = TableConfigForm(table)
        new_order = [col[0] for col in form.fields["columns"].choices]
        self.assertNotEqual(new_order, self.default_order)
        self.assertNotEqual(new_order, self.saved_order)
        self.assertEqual(new_order, custom_order)
        self.assertEqual(selected_columns, table.visible_columns)

    def test_filter_column_saved_view_as_other_user(self):
        """
        Assert that a Saved View's column order applies to a user who does not own it and has no permissions.

        A Saved View is resolved from `?saved_view=` by UUID alone everywhere else, including the columns and
        column order of the rendered table, so the table config form must resolve it the same way.
        """
        other_user = get_user_model().objects.create_user(username="table-config-other-user")
        table = ProviderTable(Provider.objects.all(), user=other_user, saved_view=self.saved_view)
        request = RequestFactory().get("/circuits/providers/", data={"saved_view": self.saved_view.pk})
        request.id = uuid.uuid4()
        request.user = other_user
        table.request = request

        form = TableConfigForm(table)
        new_order = [col[0] for col in form.fields["columns"].choices]
        self.assertNotEqual(new_order, self.default_order)
        self.assertEqual(new_order, self.saved_order)
        self.assertEqual(self.custom_visible_columns, table.visible_columns)


class NavAppsUITestCase(TestCase):
    def setUp(self):
        super().setUp()

        self.apps_marketplace_url = reverse("apps:apps_marketplace")
        self.apps_marketplace_item_weight = (
            100  # TODO: not easy to introspect from the nav menu struct, so hard-code it here for now
        )

        self.apps_list_url = reverse("apps:apps_list")
        self.apps_list_item_weight = (
            200  # TODO: not easy to introspect from the nav menu struct, so hard-code it here for now
        )

    def test_apps_marketplace_visible(self):
        """The "Apps Marketplace" menu item should be available to an authenticated user regardless of permissions."""
        response = self.client.get(reverse("home"))
        self.assertContains(
            response,
            f"""
            <a class="nb-sidenav-link"
                data-item-weight="{self.apps_marketplace_item_weight}"
                href="{self.apps_marketplace_url}">
                Apps Marketplace
            </a>
            """,
            html=True,
        )

    def test_installed_apps_visible(self):
        """The "Installed Apps" menu item should be available to an authenticated user regardless of permissions."""
        response = self.client.get(reverse("home"))
        self.assertContains(
            response,
            f"""
            <a class="nb-sidenav-link"
                data-item-weight="{self.apps_list_item_weight}"
                href="{self.apps_list_url}">
                Installed Apps
            </a>
            """,
            html=True,
        )


class LoginUITestCase(TestCase):
    def setUp(self):
        super().setUp()

        self.footer_elements = [
            '<a href="#theme_modal" data-toggle="modal" data-target="#theme_modal" id="btn-theme-modal"><i class="mdi mdi-theme-light-dark text-primary"></i>Theme</a>',
            '<a href="/static/docs/index.html">Docs</a>',
            '<i class="mdi mdi-cloud-braces text-primary"></i> <a href="/api/docs/">API</a>',
            '<i class="mdi mdi-graphql text-primary"></i> <a href="/graphql/">GraphQL</a>',
            '<i class="mdi mdi-xml text-primary"></i> <a href="https://github.com/nautobot/nautobot">Code</a>',
            '<i class="mdi mdi-lifebuoy text-primary"></i> <a href="https://github.com/nautobot/nautobot/wiki">Help</a>',
        ]

    def make_request(self):
        response = self.client.get(reverse("login"))
        sso_login_pattern = re.compile(r'<button type="submit"[^>]*>\s*Continue with SSO\s*</button>')
        return sso_login_pattern.search(extract_page_body(response.content.decode(response.charset)))

    def test_sso_login_button_not_visible(self):
        """Test Continue with SSO button not visible if SSO is enabled"""
        self.client.logout()

        sso_login_search_result = self.make_request()
        self.assertIsNone(sso_login_search_result)

    @override_settings(
        AUTHENTICATION_BACKENDS=[
            "social_core.backends.google.GoogleOAuth2",
            "nautobot.core.authentication.ObjectPermissionBackend",
        ]
    )
    def test_sso_login_button_visible(self):
        self.client.logout()
        sso_login_search_result = self.make_request()
        self.assertIsNotNone(sso_login_search_result)

    def test_graphql_redirects_back_to_login_unauthenticated(self):
        """Assert that graphql redirects to login page if user is unauthenticated."""
        self.client.logout()
        headers = {"HTTP_ACCEPT": "text/html"}
        url = reverse("graphql")
        response = self.client.get(url, follow=True, **headers)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")
        response_content = response.content.decode(response.charset).replace("\n", "")
        for footer_text in self.footer_elements:
            self.assertNotIn(footer_text, response_content)

    def test_api_docs_403_unauthenticated(self):
        """Assert that api docs return a 403 Forbidden if user is unauthenticated."""
        self.client.logout()
        urls = [
            reverse("api_docs"),
            reverse("api_redocs"),
            reverse("schema"),
            reverse("schema_json"),
            reverse("schema_yaml"),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertHttpStatus(response, 403)

    @load_event_broker_override_settings(
        EVENT_BROKERS={
            "SyslogEventBroker": {
                "CLASS": "nautobot.core.events.SyslogEventBroker",
                "TOPICS": {
                    "INCLUDE": ["*"],
                },
            }
        }
    )
    def test_login_logout(self):
        self.client.logout()
        self.user.set_password("pass")
        self.user.save()

        with self.assertLogs("nautobot.events") as cm:
            self.client.post(
                reverse("login"),
                data={
                    "username": self.user.username,
                    "password": "pass",
                },
            )
        self.user.refresh_from_db()
        payload = serialize_user_without_config_and_views(self.user)
        self.assertEqual(
            cm.output,
            [f"INFO:nautobot.events.nautobot.users.user.login:{json.dumps(payload, indent=4)}"],
        )
        self.assertTrue(self.user.is_authenticated)
        self.assertNotIn("password", cm.output)
        self.assertNotIn("pass", cm.output)

        with self.assertLogs("nautobot.events") as cm:
            self.client.get(
                reverse("logout"),
            )
        self.user.refresh_from_db()
        payload = serialize_user_without_config_and_views(self.user)
        self.assertEqual(
            cm.output,
            [f"INFO:nautobot.events.nautobot.users.user.logout:{json.dumps(payload, indent=4)}"],
        )
        self.assertNotIn("password", cm.output)
        self.assertNotIn("pass", cm.output)


class AuthenticationEnforcedTestCase(TestCase):
    r"""
    Test that all\* registered views require authentication to access.

    \* with a very small number of known exceptions such as login and logout views.
    """

    def test_all_views_require_authentication(self):
        self.client.logout()
        url_patterns = get_url_patterns(ignore_redirects=True)

        for url_pattern in url_patterns:
            with self.subTest(url_pattern=url_pattern):
                url = get_url_for_url_pattern(url_pattern)

                if "/plugins/example-app/" in url and not url.startswith("/plugins/example-app/docs/"):
                    # We're generally not interested in whether the example-app enforces authentication
                    continue

                response = self.client.get(url, follow=True)

                if response.status_code == 405:  # Method not allowed
                    response = self.client.post(url, follow=True)

                # Is a view that *should* be open to unauthenticated users?
                if url in [
                    "/admin/login/",
                    "/health/",
                    "/login/",
                    "/media-failure/",
                    "/robots.txt",
                    "/template.css",
                ]:
                    self.assertHttpStatus(response, 200, msg=url)
                elif response.status_code == 200:
                    # UI views generally should redirect unauthenticated users to the appropriate login page
                    if url.startswith("/admin"):
                        if "logout" in url:
                            # /admin/logout/ sets next=/admin/ because having login redirect to logout would be silly
                            redirect_url = "/admin/login/?next=/admin/"
                        else:
                            redirect_url = f"/admin/login/?next={url}"
                    else:
                        if "logout" in url:
                            # /logout/ sets next=/ because having login redirect back to logout would be silly
                            redirect_url = "/login/?next=/"
                        else:
                            redirect_url = f"/login/?next={url}"
                    self.assertRedirects(response, redirect_url)
                elif response.status_code != 403:
                    if any(
                        url.startswith(path)
                        for path in [
                            "/app-launch/",  # social auth
                            "/complete/",  # social auth
                            "/health/string/",  # health-check
                            "/idp-launch/",  # social auth
                            "/login/",  # social auth
                            "/media/",  # MEDIA_ROOT
                            "/plugins/example-app/docs/",  # STATIC_ROOT
                        ]
                    ):
                        self.assertEqual(response.status_code, 404)
                    else:
                        self.fail(
                            f"Unexpected {response.status_code} response at {url}: "
                            + response.content.decode(response.charset)
                        )


class MetricsViewTestCase(TestCase):
    def query_and_parse_metrics(self):
        response = self.client.get(reverse("metrics"))
        self.assertHttpStatus(response, 200, msg="/metrics should return a 200 HTTP status code.")
        page_content = response.content.decode(response.charset)
        return text_string_to_metric_families(page_content)

    @tag("example_app")
    def test_metrics_extensibility(self):
        """Assert that the example metric from the Example App shows up _exactly_ when the app is enabled."""
        test_metric_name = "nautobot_example_metric_count"
        metrics_with_app = self.query_and_parse_metrics()
        metric_names_with_app = {metric.name for metric in metrics_with_app}
        self.assertIn(test_metric_name, metric_names_with_app)
        with override_settings(PLUGINS=[]):
            # Clear out the app metric registry because it is not updated when settings are changed but Nautobot is not
            # restarted.
            registry["app_metrics"].clear()
            metrics_without_app = self.query_and_parse_metrics()
            metric_names_without_app = {metric.name for metric in metrics_without_app}
            self.assertNotIn(test_metric_name, metric_names_without_app)
        metric_names_with_app.remove(test_metric_name)
        self.assertSetEqual(metric_names_with_app, metric_names_without_app)

    def test_enabled_metrics_cache_disabled(self):
        """Assert that when cache is disabled the cache enabled function doesn't get called."""
        with mock.patch("nautobot.core.views.utils.generate_latest_with_cache") as mock_generate_latest_with_cache:
            self.query_and_parse_metrics()
            self.assertTrue(mock_generate_latest_with_cache.call_count == 0)

    @tag("example_app")
    @override_settings(METRICS_EXPERIMENTAL_CACHING_DURATION=30)
    def test_enabled_metrics_cache_enabled(self):
        """Assert that multiple calls to metrics with caching returns expected response."""
        test_metric_name = "nautobot_example_metric_count"
        metrics_with_app = self.query_and_parse_metrics()
        metrics_with_app_cached = self.query_and_parse_metrics()
        metric_names_with_app = {metric.name for metric in metrics_with_app}
        metric_names_with_app_cached = {metric.name for metric in metrics_with_app_cached}
        self.assertIn(test_metric_name, metric_names_with_app)
        self.assertIn(test_metric_name, metric_names_with_app_cached)

        # In some circumstances (e.g. if this test is run first) metrics_with_app may not have
        # metrics from Django like total view counts. Since metrics_with_app_cached is called
        # second, it should have everything that metrics_with_app has (plus potentially more).
        # We at least want to ensure the cached version has everything the non-cached version has.
        self.assertTrue(
            metric_names_with_app.issubset(metric_names_with_app_cached),
            msg="Cached metrics should be a superset of non-cached metrics.",
        )
        with mock.patch("nautobot.core.views.generate_latest_with_cache") as mock_generate_latest_with_cache:
            self.query_and_parse_metrics()
            self.query_and_parse_metrics()
            self.assertEqual(mock_generate_latest_with_cache.call_count, 2)

        from example_app.metrics import metric_example

        cache.delete(METRICS_CACHE_KEY)  # Ensure we start with a clean cache for the next part of the test
        # Assert that the metric function only gets called once even though we scrape metrics twice

        mock_metric_function = mock.Mock(name="mock_metric_function", side_effect=metric_example)
        with mock.patch.dict("nautobot.core.views.registry", app_metrics=[mock_metric_function]):
            self.query_and_parse_metrics()
            first_call_count = mock_metric_function.call_count
            self.query_and_parse_metrics()
            second_call_count = mock_metric_function.call_count
            self.assertEqual(first_call_count, second_call_count)


class AuthenticateMetricsTestCase(APITestCase):
    def test_metrics_authentication(self):
        """Assert that if metrics require authentication, a user not logged in gets a 403."""
        self.client.logout()
        headers = {}
        response = self.client.get(reverse("metrics"), **headers)
        self.assertHttpStatus(response, 403, msg="/metrics should return a 403 HTTP status code.")

    def test_metrics(self):
        """Assert that if metrics don't require authentication, a user not logged in gets a 200."""
        self.factory = RequestFactory()
        self.client.logout()

        request = self.factory.get("/")
        response = NautobotMetricsView.as_view()(request)
        self.assertHttpStatus(response, 200, msg="/metrics should return a 200 HTTP status code.")


class ErrorPagesTestCase(TestCase):
    """Tests for 4xx and 5xx error page rendering."""

    @override_settings(DEBUG=False)
    def test_404_default_support_message(self):
        """Nautobot's custom 404 page should be used and should include a default support message."""
        with self.assertTemplateUsed("404.html"):
            response = self.client.get("/foo/bar")
        self.assertBodyContains(
            response,
            "If further assistance is required, please join the <code>#nautobot</code> channel on "
            '<a href="https://slack.networktocode.com/" rel="noopener noreferrer">Network to Code\'s '
            "Slack community</a> and post your question.",
            html=True,
            status_code=404,
        )

    @override_settings(DEBUG=False, SUPPORT_MESSAGE="Hello world!")
    def test_404_custom_support_message(self):
        """Nautobot's custom 404 page should be used and should include a custom support message if defined."""
        with self.assertTemplateUsed("404.html"):
            response = self.client.get("/foo/bar")
        self.assertNotContains(response, "Network to Code", status_code=404)
        self.assertBodyContains(response, "Hello world!", status_code=404)

    @override_settings(DEBUG=False)
    @mock.patch("nautobot.core.views.HomeView.get", side_effect=Exception)
    def test_500_default_support_message(self, mock_get):
        """Nautobot's custom 500 page should be used and should include a default support message."""
        url = reverse("home")
        self.client.raise_request_exception = False
        response = self.client.get(url)
        self.assertTemplateUsed(response, "500.html")
        self.assertBodyContains(
            response,
            "If further assistance is required, please join the <code>#nautobot</code> channel on "
            '<a href="https://slack.networktocode.com/" rel="noopener noreferrer">Network to Code\'s '
            "Slack community</a> and post your question.",
            html=True,
            status_code=500,
        )

    @override_settings(DEBUG=False, SUPPORT_MESSAGE="Hello world!")
    @mock.patch("nautobot.core.views.HomeView.get", side_effect=Exception)
    def test_500_custom_support_message(self, mock_get):
        """Nautobot's custom 500 page should be used and should include a custom support message if defined."""
        url = reverse("home")
        self.client.raise_request_exception = False
        response = self.client.get(url)
        self.assertTemplateUsed(response, "500.html")
        self.assertNotContains(response, "Network to Code", status_code=500)
        self.assertBodyContains(response, "Hello world!", status_code=500)

    @override_settings(DEBUG=False)
    def test_500_api_response(self):
        """A REST API request that fails with an unhandled exception gets a JSON 500 response that includes the
        exception's type but not its message, whatever arguments the exception was raised with."""
        self.client.raise_request_exception = False
        for exception in (RuntimeError(), RuntimeError("internal detail"), OSError(2, "No such file")):
            with self.subTest(exception=repr(exception)):
                with mock.patch("nautobot.core.api.views.APIRootView.get", side_effect=exception):
                    response = self.client.get(reverse("api-root"))
                self.assertHttpStatus(response, 500)
                data = response.json()
                self.assertEqual(data["error"], "Internal server error")
                self.assertEqual(data["exception"], type(exception).__name__)
                self.assertNotIn("internal detail", response.content.decode())


class DBFileStorageViewTestCase(TestCase):
    """Test authentication/permission enforcement for django_db_file_storage views."""

    def setUp(self):
        super().setUp()
        self.test_file_1 = SimpleUploadedFile(name="test_file_1.txt", content=b"I am content.\n")
        self.file_proxy_1 = FileProxy.objects.create(name=self.test_file_1.name, file=self.test_file_1)
        self.test_file_2 = SimpleUploadedFile(name="test_file_2.txt", content=b"I am content.\n")
        self.file_proxy_2 = FileProxy.objects.create(name=self.test_file_2.name, file=self.test_file_2)
        self.url = f"{reverse('db_file_storage.download_file')}?name={self.file_proxy_1.file.name}"

    def test_get_file_anonymous(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 403)

    def test_get_file_without_permission(self):
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 403)

    def test_get_object_with_permission(self):
        self.add_permissions(get_permission_for_model(FileProxy, "view"))
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)

    def test_get_object_with_constrained_permission(self):
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": self.file_proxy_1.pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(FileProxy))
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        url = f"{reverse('db_file_storage.download_file')}?name={self.file_proxy_2.file.name}"
        response = self.client.get(url)
        self.assertHttpStatus(response, 404)


class SilkUIAccessTestCase(TestCase):
    """Test access control related to the django-silk UI"""

    def test_access_for_non_superuser(self):
        # Login as non-superuser
        self.user.is_superuser = False
        self.user.save()
        self.client.force_login(self.user)

        # Attempt to access the view
        response = self.client.get(reverse("silk:summary"))

        # Check for redirect or forbidden status code (302 or 403)
        self.assertIn(response.status_code, [302, 403])

    def test_access_for_superuser(self):
        # Login as superuser
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)

        # Attempt to access the view
        response = self.client.get(reverse("silk:summary"))

        # Check for success status code (e.g., 200)
        self.assertEqual(response.status_code, 200)


class ExampleViewWithCustomPermissionsTest(TestCase):
    @tag("example_app")
    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_permission_classes_attribute_is_enforced(self):
        """
        If example app is installed, check if the ViewWithCustomPermissions
        is enforcing the permissions specified in its `permission_classes` attribute.
        """
        # Test IsAuthenticated permission
        self.add_permissions("example_app.view_examplemodel")
        self.client.logout()
        url = reverse("plugins:example_app:view_with_custom_permissions")
        response = self.client.get(url, follow=True)
        # check if the user is redirected to the login page
        self.assertBodyContains(response, f'<input type="hidden" name="next" value="{url}" />', html=True)

        # Test IsAdmin permission
        self.client.force_login(self.user)
        response = self.client.get(url, follow=True)
        # check if the users have to have the permission to access the page
        self.assertBodyContains(response, "You do not have permission to access this page", status_code=403)

        # View should be successfully accessed
        self.user.is_staff = True
        self.user.save()
        response = self.client.get(url)
        self.assertBodyContains(response, "You are viewing a table of example models")


class TestObjectDetailView(TestCase):
    def setUp(self):
        super().setUp()
        self.provider = Provider.objects.create(name="A Test Provider 1")
        circuit_type = CircuitType.objects.create(name="A Test Circuit Type")
        circuit_status = Status.objects.get_for_model(Circuit).first()

        circuits = [
            Circuit(
                provider=self.provider,
                cid=f"00121{x}",
                circuit_type=circuit_type,
                status=circuit_status,
            )
            for x in range(10)
        ]
        Circuit.objects.bulk_create(circuits)

        self.add_permissions("circuits.view_provider", "circuits.view_circuit")
        self.url = reverse("circuits:provider", args=(self.provider.pk,))

    def test_detail_view_table_panels_are_not_sticky(self):
        """A detail view renders its object table panel without `nb-table-sticky-headers`."""
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertRegex(body, r"<table")
        self.assertNotIn("nb-table-sticky-headers", body)

    @override_settings(PAGINATE_COUNT=5)
    def test_object_table_panel(self):
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        response_data = extract_page_body(response.content.decode(response.charset))
        view_move_url = reverse("circuits:circuit_list") + f"?provider={self.provider.id}"

        # Assert Badge Count in table panel header
        panel_header = f"""<strong>Circuits</strong> <a href="{view_move_url}" class="badge bg-primary">10</a>"""
        self.assertInHTML(panel_header, response_data)

        # Assert view X more btn
        view_more_btn = f"""<a href="{view_move_url}"><span class="mdi mdi-dots-horizontal" aria-hidden="true"></span>View 5 more circuits</a>"""
        self.assertInHTML(view_more_btn, response_data)

        # Validate Copy btn on all rows excluding empty rows
        name_copy = f"""
        <span>
            <span id="_value_name">{self.provider.name}</span>
            <button type="button" class="btn btn-secondary nb-btn-inline-hover" data-clipboard-target="#_value_name">
                <span aria-hidden="true" class="mdi mdi-content-copy"></span>
                <span class="visually-hidden">Copy</span>
            </button>
        </span>"""
        self.assertInHTML(name_copy, response_data)
        # ASN do not have a value, therefore no copy btn
        self.assertNotIn("#asn_copy", response_data)

    def test_get_component_via_htmx(self):
        panels = ProviderUIViewSet.object_detail_content.tabs[0].panels
        for panel in panels:
            if panel.__class__.__name__.startswith("_"):
                # automagical panel like `_CustomFieldsPanel`, which may not always render unconditionally, skip it.
                continue
            with self.subTest(panel=panel):
                response = self.client.get(
                    self.url + f"?component_id={panel.component_id}", headers={"HX-Request": "true"}
                )
                self.assertHttpStatus(response, 200)
                response_data = response.content.decode(response.charset)
                self.assertIn(panel.component_id, response_data)
                for other_panel in [other_panel for other_panel in panels if other_panel != panel]:
                    self.assertNotIn(other_panel.component_id, response_data)


class SearchRobotsTestCase(TestCase):
    def test_robots_disallowed(self):
        """
        Test that the robots.txt file is accessible to all users and defaults to disallowing all bots.
        """
        url = reverse("robots_txt")
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "User-Agent: *")
        self.assertBodyContains(response, "Disallow: /")

        url = reverse("home")
        response = self.client.get(url)
        self.assertContains(response, '<meta name="robots" content="noindex, nofollow">', html=True)

    @override_settings(PUBLISH_ROBOTS_TXT=False)
    def test_robots_allowed(self):
        """
        Test that the robots.txt file is not published if PUBLISH_ROBOTS_TXT is set to False.
        """
        url = reverse("robots_txt")
        response = self.client.get(url)
        self.assertHttpStatus(response, 404)

        url = reverse("home")
        response = self.client.get(url)
        self.assertNotContains(response, '<meta name="robots" content="noindex, nofollow">', html=True)


@tag("example_app")
class ViewSetCustomActionsTestCase(TestCase):
    """Tests for NautobotUIViewSet custom actions."""

    def test_custom_view_base_action(self):
        """Assert that all of the permissions in a custom action's custom_view_base_action are enforced."""
        from example_app.models import AnotherExampleModel

        self.add_permissions("example_app.view_anotherexamplemodel", "dcim.view_location")
        self.remove_permissions("dcim.add_location", "dcim.change_location")

        example_model = AnotherExampleModel.objects.create(name="test")
        url = reverse(
            "plugins:example_app:anotherexamplemodel_custom-action-permissions-test",
            kwargs={"pk": example_model.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

        self.add_permissions("dcim.add_location", "dcim.change_location")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)


class ObjectOverviewViewTestCase(TestCase):
    """Tests for the object overview endpoint rendering an object's overview row."""

    def setUp(self):
        super().setUp()
        self.location = Location.objects.first()
        self.url = reverse("dcim:location_overview", kwargs={"pk": self.location.pk})
        self.add_permissions("dcim.view_location")

    def test_default_overview(self):
        """With no overview options set, the overview is built from the object detail view's fields panel."""
        response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        keys = re.findall(r"<dt>(.*?)</dt>", response.content.decode(response.charset))
        self.assertEqual(
            keys,
            ["Location Type", "Status", "Parent", "Tenant", "Facility", "AS Number", "Time Zone", "Description"],
        )

    def test_overview_fields(self):
        """`overview_fields` renders the named fields with their key and value transforms applied."""
        overview_fields = {"name": {"key_transform": "Label", "value_transforms": [lambda value: "VALUE"]}}
        with mock.patch.object(LocationUIViewSet, "overview_fields", overview_fields):
            response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}"><td class="p-0" colspan="100">'
            '<dl class="nb-overview-fields" style="--nb-overview-rows: 1;">'
            '<div class="nb-overview-field nb-overview-field-column-end"><dt>Label</dt><dd>VALUE</dd></div>'
            "</dl></td></tr>",
        )

    def test_overview_html(self):
        """`overview_html` is rendered as an inline template against the object."""
        with mock.patch.object(LocationUIViewSet, "overview_html", "<b>{{ object.name }}</b>"):
            response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}">'
            f'<td class="p-0" colspan="100"><b>{self.location.name}</b></td></tr>',
        )

    def test_overview_template_name(self):
        """`overview_template_name` is rendered as the named template against the object."""
        template_name = "components/panel/body_wrapper_generic_table.html"
        with mock.patch.object(LocationUIViewSet, "overview_template_name", template_name):
            response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}"><td class="p-0" colspan="100">'
            '<table class="collapse show table table-hover"></table></td></tr>',
        )

    def test_overview_colspans(self):
        """The requested colspans are rendered as an offset cell and a content cell."""
        with mock.patch.object(LocationUIViewSet, "overview_html", "<b>{{ object.name }}</b>"):
            response = self.client.get(
                self.url, {"colspan_content": 3, "colspan_offset": 2}, headers={"HX-Request": "true"}
            )
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}"><td colspan="2"></td>'
            f'<td class="p-0" colspan="3"><b>{self.location.name}</b></td></tr>',
        )

    def test_overview_colspan_offset_zero(self):
        """A zero `colspan_offset` renders no offset cell at all."""
        with mock.patch.object(LocationUIViewSet, "overview_html", "<b>{{ object.name }}</b>"):
            response = self.client.get(
                self.url, {"colspan_content": 4, "colspan_offset": 0}, headers={"HX-Request": "true"}
            )
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}">'
            f'<td class="p-0" colspan="4"><b>{self.location.name}</b></td></tr>',
        )

    def test_overview_colspans_fall_back_to_defaults(self):
        """Invalid colspans fall back to no offset and a full-width content cell."""
        for colspans in (
            {"colspan_content": "three", "colspan_offset": "two"},
            {"colspan_content": -3, "colspan_offset": -2},
            {"colspan_content": "", "colspan_offset": ""},
        ):
            with (
                self.subTest(colspans=colspans),
                mock.patch.object(LocationUIViewSet, "overview_html", "<b>{{ object.name }}</b>"),
            ):
                response = self.client.get(self.url, colspans, headers={"HX-Request": "true"})
                self.assertHttpStatus(response, 200)
                self.assertHTMLEqual(
                    response.content.decode(response.charset),
                    f'<tr class="nb-overview-row" id="overview-{self.location.pk}">'
                    f'<td class="p-0" colspan="100"><b>{self.location.name}</b></td></tr>',
                )

    def test_overview_placeholder_when_panel_declines_to_render(self):
        """A panel whose `should_render()` is False yields the placeholder row instead."""
        panel = get_overview_panel(LocationUIViewSet.object_detail_content)
        with mock.patch.object(panel, "should_render", return_value=False):
            response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        self.assertHTMLEqual(
            response.content.decode(response.charset),
            f'<tr class="nb-overview-row" id="overview-{self.location.pk}"><td class="p-0" colspan="100">'
            '<p class="mb-0 px-10 py-4 text-secondary">— No details to display —</p></td></tr>',
        )

    def test_overview_arguments_are_mutually_exclusive(self):
        """Setting more than one overview option is a misconfiguration."""
        self.client.raise_request_exception = False
        with (
            mock.patch.object(LocationUIViewSet, "overview_html", "<b>{{ object.name }}</b>"),
            mock.patch.object(LocationUIViewSet, "overview_template_name", "components/htmx/overview.html"),
        ):
            response = self.client.get(self.url, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 500)
        self.assertIsInstance(response.exc_info[1], ImproperlyConfigured)

    def test_overview_bad_request_when_no_htmx(self):
        """A non-HTMX request to the overview endpoint is rejected."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)


class ObjectOverviewViewWithoutPermissionTestCase(TestCase):
    def test_overview_requires_view_permission(self):
        location = Location.objects.first()
        url = reverse("dcim:location_overview", kwargs={"pk": location.pk})
        self.assertHttpStatus(self.client.get(url), 403)
