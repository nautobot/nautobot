import contextlib
import html
import re
import signal
import traceback
from typing import Optional, Sequence
from unittest import mock, skipIf
from urllib.parse import parse_qs, urlsplit
import uuid

from django import forms as django_forms
from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import URLValidator
from django.db import connection
from django.db.models import ManyToManyField, Model, QuerySet
from django.template.defaultfilters import date
from django.template.loader import render_to_string
from django.test import override_settings, tag, TestCase as _TestCase
from django.test.testcases import assert_and_parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, resolve, reverse
from django.utils.html import escape, format_html
from django.utils.http import urlencode
from django.utils.text import slugify
from tree_queries.models import TreeNode

from nautobot.core.filters import MACAddressFilter, MultiValueMACAddressFilter
from nautobot.core.forms import (
    DynamicModelMultipleChoiceField,
    MultiValueCharField,
    NullableDateField,
    NumericArrayField,
    TagFilterField,
)
from nautobot.core.jobs.bulk_actions import BulkDeleteObjects, BulkEditObjects
from nautobot.core.models.generics import PrimaryModel
from nautobot.core.models.tree_queries import TreeModel
from nautobot.core.templatetags import buttons, helpers
from nautobot.core.testing import mixins, utils
from nautobot.core.testing.utils import extract_page_title
from nautobot.core.ui.object_detail import ObjectsTablePanel
from nautobot.core.utils import lookup
from nautobot.core.views.mixins import (
    NautobotViewSetMixin,
    ObjectBulkRenameViewMixin,
    ObjectOverviewViewMixin,
    PERMISSIONS_ACTION_MAP,
)
from nautobot.dcim.models.device_components import ModularComponentModel
from nautobot.dcim.views import ComponentBulkDisconnectViewMixin
from nautobot.extras import (
    choices as extras_choices,
    models as extras_models,
    querysets as extras_querysets,
    utils as extras_utils,
)
from nautobot.extras.forms import CustomFieldModelFormMixin, RelationshipModelFormMixin
from nautobot.extras.models import CustomFieldModel, RelationshipModel
from nautobot.extras.models.jobs import JobResult
from nautobot.extras.models.mixins import NotesMixin
from nautobot.users import models as users_models

__all__ = (
    "ModelTestCase",
    "ModelViewTestCase",
    "TestCase",
    "ViewTestCases",
)


@tag("unit")
@override_settings(PAGINATE_COUNT=65000)
class TestCase(mixins.NautobotTestCaseMixin, _TestCase):
    """Base class for all Nautobot-specific unit tests."""

    def setUp(self):
        """Initialize user and client."""
        super().setUpNautobot()


class ModelTestCase(TestCase):
    """
    Parent class for TestCases which deal with models.
    """

    model = None
    # Optional, list of Relationships populated in setUpTestData for testing with this model
    # Be sure to also create RelationshipAssociations using these Relationships!
    relationships: Optional[Sequence[extras_models.Relationship]] = None
    # Optional, list of CustomFields populated in setUpTestData for testing with this model
    # Be sure to also populate these fields on your test data!
    custom_fields: Optional[Sequence[extras_models.CustomField]] = None

    def _get_queryset(self):
        """
        Return a base queryset suitable for use in test methods.
        """
        return self.model.objects.all()


#
# UI Tests
#


@tag("performance")
class ModelViewTestCase(ModelTestCase):
    """
    Base TestCase for model views. Subclass to test individual views.
    """

    reverse_url_attribute = None
    """
    Name of instance field to pass as a kwarg when looking up URLs for creating/editing/deleting a model instance.

    If unspecified, "pk" and "slug" will be tried, in that order.
    """

    def _get_base_url(self):
        """
        Return the base format string for a view URL for the test.

        Examples: "dcim:device_{}", "plugins:example_app:example_model_{}"

        Override this if needed for testing of views that don't correspond directly to self.model,
        for example the DCIM "interface-connections" and "console-connections" view tests.
        """
        app_name = apps.get_app_config(app_label=self.model._meta.app_label).name
        # AppConfig.name accounts for NautobotApps that are not built at the root of the package
        if app_name in settings.PLUGINS:
            return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"
        return f"{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def _get_url(self, action, instance=None):
        """
        Return the URL string for a specific action and optionally a specific model instance.

        Override this if needed for testing of views whose names don't follow
        the [plugins]:<app_label>:<model_name>_<action> naming convention.
        """
        url_format = self._get_base_url()

        # If no instance was provided, assume we don't need a unique identifier
        if instance is None:
            return reverse(url_format.format(action))

        if self.reverse_url_attribute:
            return reverse(
                url_format.format(action),
                kwargs={self.reverse_url_attribute: getattr(instance, self.reverse_url_attribute)},
            )

        try:
            # Default to using the PK to retrieve the URL for an object
            return reverse(url_format.format(action), kwargs={"pk": instance.pk})
        except NoReverseMatch:
            # Attempt to resolve using slug as the unique identifier if one exists
            if hasattr(self.model, "slug"):
                return reverse(url_format.format(action), kwargs={"slug": instance.slug})
            raise


@tag("unit")
class ViewTestCases:
    """
    We keep any TestCases with test_* methods inside a class to prevent unittest from trying to run them.
    """

    class GetObjectViewTestCase(ModelViewTestCase):
        """
        Retrieve a single instance.
        """

        custom_action_required_permissions = {}
        # TODO: Expand to other relevant view types, e.g. 'list'.
        allowed_number_of_tree_queries_per_view_type = {
            "retrieve": 0,
        }

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_object_anonymous(self):
            # Make the request as an unauthenticated user
            self.client.logout()
            response = self.client.get(self._get_queryset().first().get_absolute_url())
            self.assertHttpStatus(response, 200)
            # TODO: all this is doing is checking that a login link appears somewhere on the page (i.e. in the nav).
            response_body = response.content.decode(response.charset)
            self.assertIn(
                "/login/?next=" + self._get_queryset().first().get_absolute_url(), response_body, msg=response_body
            )

            # The "Change Log" tab should appear in the response since we have all exempt permissions
            if issubclass(self.model, extras_models.ChangeLoggedModel):
                self.assertBodyContains(response, "Change Log")

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_without_permission(self):
            instance = self._get_queryset().first()

            # Try GET without permission
            with utils.disable_warnings("django.request"):
                response = self.client.get(instance.get_absolute_url())
                self.assertHttpStatus(response, [403, 404])
                response_body = response.content.decode(response.charset)
                self.assertNotIn("/login/", response_body, msg=response_body)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_with_permission(self):
            instance = self._get_queryset().first()

            # Add model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")

            # Try GET with model-level permission
            with CaptureQueriesContext(connection) as capture_queries_context:
                response = self.client.get(instance.get_absolute_url())

            # The object's display name or string representation should appear in the header
            expected_title = escape(getattr(instance, "page_title", str(instance)))
            self.assertInHTML(expected_title, extract_page_title(response.content.decode(response.charset)))

            # If any Relationships are defined, they should appear in the response
            if self.relationships is not None:
                for relationship in self.relationships:  # false positive pylint: disable=not-an-iterable
                    content_type = ContentType.objects.get_for_model(instance)
                    if content_type == relationship.source_type:
                        self.assertBodyContains(
                            response,
                            escape(relationship.get_label(extras_choices.RelationshipSideChoices.SIDE_SOURCE)),
                        )
                    if content_type == relationship.destination_type:
                        self.assertBodyContains(
                            response,
                            escape(relationship.get_label(extras_choices.RelationshipSideChoices.SIDE_DESTINATION)),
                        )

            # If any Custom Fields are defined, they should appear in the response
            if self.custom_fields is not None:
                for custom_field in self.custom_fields:  # false positive pylint: disable=not-an-iterable
                    self.assertBodyContains(response, escape(str(custom_field)))
                    if custom_field.type == extras_choices.CustomFieldTypeChoices.TYPE_MULTISELECT:
                        for value in instance.cf.get(custom_field.key):
                            self.assertBodyContains(response, escape(str(value)))
                    else:
                        self.assertBodyContains(response, escape(str(instance.cf.get(custom_field.key) or "")))

            # Check that no more than the appropriate number of tree CTE queries have been run.
            captured_tree_cte_queries = [
                query["sql"] for query in capture_queries_context.captured_queries if "WITH RECURSIVE" in query["sql"]
            ]
            _query_separator = "\n" + ("-" * 10) + "\n" + "NEXT QUERY" + "\n" + ("-" * 10)
            self.assertEqual(
                len(captured_tree_cte_queries),
                self.allowed_number_of_tree_queries_per_view_type["retrieve"],
                f"This view was expected to execute {self.allowed_number_of_tree_queries_per_view_type['retrieve']}"
                f" recursive database queries but {len(captured_tree_cte_queries)} were executed."
                f" If this is expected, please update the {self.__class__.__name__}.allowed_number_of_tree_queries_per_view_type['retrieve']"
                " property. Care should be taken to only increase these numbers where necessary - recursive queries can become really"
                " slow with bigger datasets."
                f" The following queries were used:\n{_query_separator.join(captured_tree_cte_queries)}",
            )

            return response  # for consumption by child test cases if desired

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_with_constrained_permission(self):
            instance1, instance2 = self._get_queryset().all()[:2]

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": instance1.pk},
                # To get a different rendering flow than the `test_get_object_with_permission` test above,
                # enable additional permissions for this object so that add/edit/delete buttons are rendered.
                actions=["view", "add", "change", "delete"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET to permitted object
            response = self.client.get(instance1.get_absolute_url())
            self.assertHttpStatus(response, 200)

            # Try GET to non-permitted object
            self.assertHttpStatus(self.client.get(instance2.get_absolute_url()), 404)

            return response  # for consumption by child test cases if desired

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_has_timestamps_and_buttons(self):
            instance = self._get_queryset().first()

            # Add model-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission", actions=["view", "add", "change", "delete"]
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            response = self.client.get(instance.get_absolute_url())

            if hasattr(instance, "created") and hasattr(instance, "last_updated"):
                self.assertBodyContains(response, date(instance.created, settings.DATETIME_FORMAT), html=True)
                # We don't assert the rendering of `last_updated` because it's relative time ("10 minutes ago") and
                # therefore is subject to off-by-one timing failures.

            object_edit_url = buttons.edit_button(instance)["url"]
            object_delete_url = buttons.delete_button(instance)["url"]
            object_clone_url = buttons.clone_button(instance)["url"]
            render_edit_button = bool(object_edit_url)
            render_delete_button = bool(object_delete_url and getattr(instance, "_is_deletable", True))
            render_clone_button = bool(hasattr(instance, "clone_fields") and object_clone_url)
            action_buttons = []
            if render_edit_button:
                action_buttons.append(
                    format_html(
                        """
                            <a id="edit-button" class="btn btn-warning" href="{}">
                                <span class="mdi mdi-pencil" aria-hidden="true"></span> Edit {}
                            </a>
                        """,
                        object_edit_url,
                        helpers.bettertitle(self.model._meta.verbose_name),
                    )
                )
            if render_delete_button:
                action_buttons.append(
                    format_html(
                        """
                            <a id="delete-button" class="dropdown-item text-danger" href="{}">
                                <span class="mdi mdi-trash-can-outline" aria-hidden="true"></span> Delete {}
                            </a>
                        """,
                        object_delete_url,
                        helpers.bettertitle(self.model._meta.verbose_name),
                    )
                )
            if render_clone_button:
                action_buttons.append(
                    format_html(
                        """
                            <a id="clone-button" class="dropdown-item" href="{}">
                                <span class="mdi mdi-plus-thick text-secondary" aria-hidden="true"></span> Clone {}
                            </a>
                        """,
                        object_clone_url,
                        helpers.bettertitle(self.model._meta.verbose_name),
                    )
                )

            # Because we are looking for a hypothetical use of legacy button templates on the page here, we need some
            # additional logic to know if this assertion should be made in the first place, and be handled in the `if`
            # below, or fall back to standard button presence check in the `else` case otherwise.
            content = assert_and_parse_html(
                self,
                utils.extract_page_body(response.content.decode(response.charset)),
                None,
                "Response's content is not valid HTML:",
            )
            for button in action_buttons:
                button_parsed = assert_and_parse_html(self, button, None, "Button is not valid HTML:")
                button_id_attribute = re.search(r"id=\"([A-Za-z]+[\w\-\:\.]*)\"", button).group(0)
                real_count = content.count(button_parsed)
                if (real_count is None or real_count == 0) and button_id_attribute in str(content):
                    self.fail(
                        f"Couldn't find {button} in response, but an element with `{button_id_attribute}` has been found. Is the page using legacy button template?\n{content}",
                    )
                else:
                    # If it wasn't for the legacy button template check above, this would be the only thing needed here.
                    self.assertBodyContains(response, button, html=True)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_action_links_have_valid_return_url(self):
            """Links on the detail view and its tabs that carry a `return_url` must point back to a path."""
            # As a superuser, every permission-gated button on every related-object table is rendered
            self.user.is_superuser = True
            self.user.save()
            instance = self._get_queryset().first()
            detail_url = instance.get_absolute_url()
            url_info = [
                {"url": detail_url, "htmx_only": False},
                *self._get_detail_extra_action_urls(detail_url).values(),
            ]

            for info in url_info:
                with self.subTest(url=info["url"]):
                    headers = {"HX-Request": "true"} if info["htmx_only"] else {}
                    response = self.client.get(info["url"], headers=headers)
                    if info["url"] == detail_url:
                        self.assertHttpStatus(response, 200)
                    elif response.status_code != 200:
                        continue
                    invalid_links = []
                    for href in re.findall(r'href="([^"]*)"', response.content.decode(response.charset)):
                        query = parse_qs(urlsplit(html.unescape(href)).query, keep_blank_values=True)
                        if any(not return_url.startswith("/") for return_url in query.get("return_url", [])):
                            invalid_links.append(href)
                    self.assertEqual(invalid_links, [], f"Links on {info['url']} have a return_url without a path")

        @staticmethod
        def _get_detail_extra_action_urls(detail_url):
            """
            For the viewset for `detail_url`, map each GET detail extra action name to the action's `url` and `htmx_only`.
            """
            match = resolve(detail_url)
            view_class = getattr(match.func, "cls", None)
            if view_class is None or not hasattr(view_class, "get_extra_actions"):
                return {}
            route_prefix = f"{match.namespace}:{match.url_name}"
            return {
                extra_action.__name__: {
                    "url": reverse(f"{route_prefix}_{extra_action.url_name}", kwargs=match.kwargs),
                    "htmx_only": extra_action.kwargs.get("htmx_only", False),
                }
                for extra_action in view_class.get_extra_actions()
                if extra_action.detail and "get" in extra_action.mapping
            }

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_get_object_extra_actions_do_not_render_legacy_detail_template(self):
            """
            Tabs of a detail view without `object_detail_content` must not fall back to the model's custom detail template.

            That template only knows about the `retrieve` action, so on any other tab it renders the main tab's content
            with whatever context `retrieve` would have provided missing, instead of the tab's own content.
            """
            self.user.is_superuser = True
            self.user.save()
            instance = self._get_queryset().first()
            detail_url = instance.get_absolute_url()
            if self.client.get(detail_url).context.get("object_detail_content") is not None:
                self.skipTest("Tabs are rendered by `object_detail_content`")

            app_label, model_name = self.model._meta.app_label, self.model._meta.model_name
            detail_templates = {f"{app_label}/{model_name}_retrieve.html", f"{app_label}/{model_name}.html"}
            for action_name, info in self._get_detail_extra_action_urls(detail_url).items():
                with self.subTest(action=action_name):
                    headers = {"HX-Request": "true"} if info["htmx_only"] else {}
                    response = self.client.get(info["url"], headers=headers)
                    if response.status_code != 200:
                        continue
                    # Only the top-level template matters; e.g. `generic/object_notes.html` extends the detail template
                    # as its base on purpose and overrides the content block.
                    self.assertNotIn(
                        response.templates[0].name, detail_templates, f"{info['url']} renders the `retrieve` template"
                    )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_has_advanced_tab(self):
            instance = self._get_queryset().first()

            # Add model-level permission
            obj_perm = users_models.ObjectPermission(name="Test permission", actions=["view"])
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            response = self.client.get(instance.get_absolute_url())
            self.assertBodyContains(response, f"{instance.get_absolute_url()}#advanced")
            self.assertBodyContains(response, "Advanced")

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_custom_actions(self):
            base_view = lookup.get_view_for_model(self.model)
            if not issubclass(base_view, NautobotViewSetMixin):
                self.skipTest(f"View {base_view} is not using NautobotUIViewSet")

            instance = self._get_queryset().first()
            for action_func in base_view.get_extra_actions():
                if not action_func.detail:
                    continue
                if "get" not in action_func.mapping:
                    continue
                if action_func.url_name == "data-compliance":
                    if not getattr(self.model, "is_data_compliance_model", False):
                        continue
                    if not getattr(base_view, "object_detail_content", None):
                        continue
                with self.subTest(action=action_func.url_name):
                    if action_func.url_name in self.custom_action_required_permissions:
                        required_permissions = self.custom_action_required_permissions[action_func.url_name]
                    else:
                        base_action = action_func.kwargs.get("custom_view_base_action")
                        if base_action is None:
                            if action_func.__name__ not in PERMISSIONS_ACTION_MAP:
                                self.fail(f"Missing custom_view_base_action for action {action_func.__name__}")
                            base_action = PERMISSIONS_ACTION_MAP[action_func.__name__]

                        required_permissions = [
                            f"{self.model._meta.app_label}.{base_action}_{self.model._meta.model_name}"
                        ]
                        required_permissions += action_func.kwargs.get("custom_view_additional_permissions", [])

                    headers = {"HX-Request": "true"} if action_func.kwargs.get("htmx_only", False) else {}

                    try:
                        url = self._get_url(action_func.url_name, instance)
                        self.assertHttpStatus(self.client.get(url, headers=headers), [403, 404])
                        for permission in required_permissions[:-1]:
                            self.add_permissions(permission)
                            self.assertHttpStatus(self.client.get(url, headers=headers), [403, 404])

                        self.add_permissions(required_permissions[-1])
                        self.assertHttpStatus(self.client.get(url, follow=True, headers=headers), 200)
                    finally:
                        # delete the permissions here so that we start from a clean slate on the next loop
                        self.remove_permissions(*required_permissions)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_body_content_table_list_url(self):
            """
            Testing that the badge links on related object panels are working as expected.
            """
            self.user.is_superuser = True
            self.user.save()
            instance = self._get_queryset().first()
            if not instance:
                # We should have a better mechanism to test against an empty instance, but this will remove blocker for now.
                self.skipTest("No instances to test against.")
            errors = []
            model_name = self.model._meta.model_name

            response = self.client.get(instance.get_absolute_url())
            self.assertHttpStatus(response, 200)
            context = response.context
            if not context.get("object_detail_content"):
                self.skipTest("Model is not using UIViewSet")
            for tab in context["object_detail_content"].tabs:
                if not tab.should_render(context):
                    continue
                tab_label = f"'{tab.label}'" if tab.label else "main"
                for panel in tab.panels:
                    if not isinstance(panel, ObjectsTablePanel) or panel.context_table_key:
                        continue
                    extra_context = panel.get_extra_context(context)
                    list_url = extra_context.get("body_content_table_list_url")
                    table_title = panel.label or extra_context.get("body_content_table_verbose_name_plural")
                    if not list_url:
                        # If `header_extra_content_template_path` is not set,
                        # we don't render the badge in the header nor the link
                        if not panel.header_extra_content_template_path or not panel.enable_related_link:
                            continue
                        errors.append(
                            (
                                f"Error on {model_name} {tab_label} tab: panel '{table_title}' badge link does not exist."
                                " Please ensure the related model has a list view, or override with a custom list URL via 'related_list_url_name=app:model_list'."
                                " If the link should not be enabled, you must explicitly set 'enable_related_link=False' on the ObjectsTablePanel."
                            )
                        )
                        continue
                    try:
                        list_response = self.client.get(list_url)
                    except Exception as e:
                        errors.append(
                            f"Error on {model_name} {tab_label} tab: panel '{table_title}' badge link '{list_url}': {e}"
                        )
                    else:
                        self.assertHttpStatus(list_response, 200)
                        for error in list_response.context["errors"]:
                            errors.append(
                                (
                                    f"Error on {model_name} {tab_label} tab: panel '{table_title}' badge link '{list_url}': {error}."
                                )
                            )
            if errors:
                self.fail("\n".join(errors))

    class GetObjectChangelogViewTestCase(ModelViewTestCase):
        """
        View the changelog for an instance.
        """

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_object_changelog(self):
            obj = self._get_queryset().first()
            url = self._get_url("changelog", obj)
            response = self.client.get(url)
            self.assertHttpStatus(response, 200)

            # Test for https://github.com/nautobot/nautobot/issues/5214
            if getattr(obj, "is_contact_associable_model", False):
                self.assertBodyContains(
                    response,
                    f'<a aria-controls="contacts" class="nav-link" data-bs-toggle="tab" href="{obj.get_absolute_url()}#contacts" onclick="switch_tab(this.href)" role="tab">Contacts<span class="badge bg-primary">{obj.associated_contacts.count()}</span></a>',
                    html=True,
                )
            else:
                self.assertNotContains(response, f"{obj.get_absolute_url()}#contacts")

    class GetObjectNotesViewTestCase(ModelViewTestCase):
        """
        View the notes for an instance.
        """

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_object_notes(self):
            if hasattr(self.model, "notes"):
                obj = self._get_queryset().first()
                url = self._get_url("notes", obj)
                response = self.client.get(url)
                self.assertHttpStatus(response, 200)

                # Test for https://github.com/nautobot/nautobot/issues/5214
                if getattr(obj, "is_contact_associable_model", False):
                    self.assertBodyContains(
                        response,
                        f'<a aria-controls="contacts" class="nav-link" data-bs-toggle="tab" href="{obj.get_absolute_url()}#contacts" onclick="switch_tab(this.href)" role="tab">Contacts<span class="badge bg-primary">{obj.associated_contacts.count()}</span></a>',
                        html=True,
                    )
                else:
                    self.assertNotContains(response, f"{obj.get_absolute_url()}#contacts")

    class GetObjectOverviewViewTestCase(ModelViewTestCase):
        """
        View the overview for an instance.
        """

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_get_object_overview(self):
            base_view = lookup.get_view_for_model(self.model)
            if not issubclass(base_view, ObjectOverviewViewMixin):
                self.skipTest(f"View {base_view} does not provide an overview")

            instance = self._get_queryset().first()
            if not instance:
                # We should have a better mechanism to test against an empty instance, but this will remove blocker for now.
                self.skipTest("No instances to test against.")

            url = self._get_url("overview", instance)
            response = self.client.get(url, headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            self.assertContains(response, f'id="overview-{instance.pk}"')

    class CreateObjectViewTestCase(ModelViewTestCase):
        """
        Create a single new instance.

        :form_data: Data to be used when creating a new object.
        """

        form_data = {}
        slug_source = None
        slugify_function = staticmethod(slugify)
        slug_test_object = ""
        expected_create_form_buttons = [
            '<button type="submit" name="_create" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create</button>',
            '<button type="submit" name="_addanother" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create and Add Another</button>',
        ]
        expected_edit_form_buttons = [
            '<button type="submit" name="_update" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Update</button>'
        ]

        def test_create_object_without_permission(self):
            # Try GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("add")), 403)

            # Try POST without permission
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.form_data),
            }
            response = self.client.post(**request)
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(response, 403)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_object_with_permission(self):
            initial_count = self._get_queryset().count()

            # Assign unconstrained permission
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            # Try GET with model-level permission
            response = self.client.get(self._get_url("add"))
            self.assertHttpStatus(response, 200)
            # The response content should contain the expected form buttons
            for button in self.expected_create_form_buttons:
                self.assertBodyContains(response, button, html=True)
            # The response content should not contain the expected form buttons
            for button in self.expected_edit_form_buttons:
                self.assertNotContains(response, button, html=True)

            # Try POST with model-level permission
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.form_data),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertEqual(initial_count + 1, self._get_queryset().count())
            # order_by() is no supported by django TreeNode,
            # So we directly retrieve the instance by "slug" or "name".
            if isinstance(self._get_queryset().first(), TreeNode):
                filter_by = self.slug_source if getattr(self, "slug_source", None) else "name"
                instance = self._get_queryset().get(**{filter_by: self.form_data.get(filter_by)})
                self.assertInstanceEqual(instance, self.form_data)
            else:
                if hasattr(self.model, "last_updated"):
                    instance = self._get_queryset().order_by("last_updated").last()
                    self.assertInstanceEqual(instance, self.form_data)
                else:
                    instance = self._get_queryset().last()
                    self.assertInstanceEqual(instance, self.form_data)

            if hasattr(self.model, "to_objectchange"):
                # Verify ObjectChange creation
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(len(objectchanges), 1)
                # Assert that Created By table row is updated with the user that created the object
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_CREATE)
                # Validate if detail view exists
                validate = URLValidator()
                try:
                    detail_url = instance.get_absolute_url()
                    validate(detail_url)
                    response = self.client.get(detail_url)
                    self.assertBodyContains(response, f"{detail_url}#advanced")
                    self.assertBodyContains(response, "<td>Created By</td>", html=True)
                    self.assertBodyContains(response, f"<td>{self.user.username}</td>", html=True)
                except (AttributeError, ValidationError):
                    # Instance does not have a valid detail view, do nothing here.
                    pass

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_create_object_as_superuser(self):
            """Superuser loads the create view without crashing."""
            self.user.is_superuser = True
            self.user.save()
            self.assertHttpStatus(self.client.get(self._get_url("add")), 200)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_object_with_constrained_permission(self):
            initial_count = self._get_queryset().count()

            # Assign constrained permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": str(uuid.uuid4())},  # Match a non-existent pk (i.e., deny all)
                actions=["add"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET with object-level permission
            self.assertHttpStatus(self.client.get(self._get_url("add")), 200)

            # Try to create an object (not permitted)
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.form_data),
            }
            self.assertHttpStatus(self.client.post(**request), 200)
            self.assertEqual(initial_count, self._get_queryset().count())  # Check that no object was created

            # Update the ObjectPermission to allow creation
            obj_perm.constraints = {"pk__isnull": False}
            obj_perm.save()

            # Try to create an object (permitted)
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.form_data),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertEqual(initial_count + 1, self._get_queryset().count())
            # order_by() is no supported by django TreeNode,
            # So we directly retrieve the instance by "slug".
            if isinstance(self._get_queryset().first(), TreeNode):
                filter_by = self.slug_source if getattr(self, "slug_source", None) else "name"
                instance = self._get_queryset().get(**{filter_by: self.form_data.get(filter_by)})
                self.assertInstanceEqual(instance, self.form_data)
            else:
                if hasattr(self.model, "last_updated"):
                    self.assertInstanceEqual(self._get_queryset().order_by("last_updated").last(), self.form_data)
                else:
                    self.assertInstanceEqual(self._get_queryset().last(), self.form_data)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_extra_feature_form_fields_present(self):
            model_class = self.model
            model_form = lookup.get_form_for_model(model_class)
            fields = model_form.base_fields
            if isinstance(model_class, CustomFieldModel):
                self.assertTrue(issubclass(CustomFieldModelFormMixin, model_form))
            if isinstance(model_class, RelationshipModel):
                self.assertTrue(issubclass(RelationshipModelFormMixin, model_form))
            if isinstance(model_class, NotesMixin):
                self.assertIsNotNone(fields.get("object_note"))
            if isinstance(model_class, PrimaryModel):
                self.assertIsNotNone(fields.get("tags"))

    class EditObjectViewTestCase(ModelViewTestCase):
        """
        Edit a single existing instance.

        :update_data: Data to be used when updating the first existing object, fall back to form_data if not provided.
        :form_data: Fall back to this data if update_data is not provided, for backward compatibility.
        """

        form_data = {}
        update_data = {}
        expected_edit_form_buttons = [
            '<button type="submit" name="_update" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Update</button>',
        ]
        expected_create_form_buttons = [
            '<button type="submit" name="_create" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create</button>',
            '<button type="submit" name="_addanother" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create and Add Another</button>',
        ]

        def test_edit_object_without_permission(self):
            instance = self._get_queryset().first()

            # Try GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("edit", instance)), [403, 404])

            # Try POST without permission
            update_data = self.update_data or self.form_data
            request = {
                "path": self._get_url("edit", instance),
                "data": utils.post_data(update_data),
            }
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), [403, 404])

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_edit_object_with_permission(self):
            instance = self._get_queryset().first()

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            # Try GET with model-level permission
            response = self.client.get(self._get_url("edit", instance))
            self.assertHttpStatus(response, 200)
            # The response content should contain the expected form buttons
            for button in self.expected_edit_form_buttons:
                self.assertBodyContains(response, button, html=True)

            # The response content should not contain the unexpected form buttons
            for button in self.expected_create_form_buttons:
                self.assertNotContains(response, button, html=True)

            # Try POST with model-level permission
            update_data = self.update_data or self.form_data
            request = {
                "path": self._get_url("edit", instance),
                "data": utils.post_data(update_data),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertInstanceEqual(self._get_queryset().get(pk=instance.pk), update_data)

            if hasattr(self.model, "to_objectchange"):
                # Verify ObjectChange creation
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_UPDATE)
                # Validate if detail view exists
                validate = URLValidator()
                try:
                    detail_url = instance.get_absolute_url()
                    validate(detail_url)
                    response = self.client.get(detail_url)
                    self.assertBodyContains(response, f"{detail_url}#advanced")
                    self.assertBodyContains(response, "<td>Last Updated By</td>", html=True)
                    self.assertBodyContains(response, f"<td>{self.user.username}</td>", html=True)
                except (AttributeError, ValidationError):
                    # Instance does not have a valid detail view, do nothing here.
                    pass

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_edit_object_with_constrained_permission(self):
            instance1, instance2 = self._get_queryset().all()[:2]

            # Assign constrained permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": instance1.pk},
                actions=["change"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET with a permitted object
            self.assertHttpStatus(self.client.get(self._get_url("edit", instance1)), 200)

            # Try GET with a non-permitted object
            self.assertHttpStatus(self.client.get(self._get_url("edit", instance2)), 404)

            # Try to edit a permitted object
            update_data = self.update_data or self.form_data
            request = {
                "path": self._get_url("edit", instance1),
                "data": utils.post_data(update_data),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertInstanceEqual(self._get_queryset().get(pk=instance1.pk), update_data)

            # Try to edit a non-permitted object
            request = {
                "path": self._get_url("edit", instance2),
                "data": utils.post_data(update_data),
            }
            self.assertHttpStatus(self.client.post(**request), 404)

    class DeleteObjectViewTestCase(ModelViewTestCase):
        """
        Delete a single instance.
        """

        def get_deletable_object(self):
            """
            Get an instance that can be deleted.

            For some models this may just be any random object, but when we have FKs with `on_delete=models.PROTECT`
            (as is often the case) we need to find or create an instance that doesn't have such entanglements.
            """
            instance = utils.get_deletable_objects(self.model, self._get_queryset()).first()
            if instance is None:
                self.fail("Couldn't find a single deletable object!")
            return instance

        def test_delete_object_without_permission(self):
            instance = self.get_deletable_object()

            # Try GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("delete", instance)), [403, 404])

            # Try POST without permission
            request = {
                "path": self._get_url("delete", instance),
                "data": utils.post_data({"confirm": True}),
            }
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), [403, 404])

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_delete_object_with_permission(self):
            instance = self.get_deletable_object()
            instance_note_pk_list = []
            assigned_object_type = ContentType.objects.get_for_model(self.model)
            if hasattr(self.model, "notes") and isinstance(instance.notes, extras_querysets.NotesQuerySet):
                notes = (
                    extras_models.Note(
                        assigned_object_type=assigned_object_type, assigned_object_id=instance.id, note="hello 1"
                    ),
                    extras_models.Note(
                        assigned_object_type=assigned_object_type, assigned_object_id=instance.id, note="hello 2"
                    ),
                    extras_models.Note(
                        assigned_object_type=assigned_object_type, assigned_object_id=instance.id, note="hello 3"
                    ),
                )
                for note in notes:
                    note.validated_save()
                    instance_note_pk_list.append(note.pk)

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            # Try GET with model-level permission
            self.assertHttpStatus(self.client.get(self._get_url("delete", instance)), 200)

            # Try POST with model-level permission
            request = {
                "path": self._get_url("delete", instance),
                "data": utils.post_data({"confirm": True}),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            with self.assertRaises(ObjectDoesNotExist):
                self._get_queryset().get(pk=instance.pk)

            if hasattr(self.model, "to_objectchange"):
                # Verify ObjectChange creation
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_DELETE)

            if hasattr(self.model, "notes") and isinstance(instance.notes, extras_querysets.NotesQuerySet):
                # Verify Notes deletion
                with self.assertRaises(ObjectDoesNotExist):
                    extras_models.Note.objects.get(assigned_object_id=instance.pk)

                note_objectchanges = extras_models.ObjectChange.objects.filter(
                    changed_object_id__in=instance_note_pk_list
                )
                self.assertEqual(note_objectchanges.count(), 3)
                for object_change in note_objectchanges:
                    self.assertEqual(object_change.action, extras_choices.ObjectChangeActionChoices.ACTION_DELETE)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_delete_object_with_permission_and_xwwwformurlencoded(self):
            instance = self.get_deletable_object()

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            # Try GET with model-level permission
            self.assertHttpStatus(self.client.get(self._get_url("delete", instance)), 200)

            # Try POST with model-level permission
            request = {
                "path": self._get_url("delete", instance),
                "data": urlencode({"confirm": True}),
                "content_type": "application/x-www-form-urlencoded",
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            with self.assertRaises(ObjectDoesNotExist):
                self._get_queryset().get(pk=instance.pk)

            if hasattr(self.model, "to_objectchange"):
                # Verify ObjectChange creation
                objectchanges = lookup.get_changes_for_model(instance)
                self.assertEqual(objectchanges[0].action, extras_choices.ObjectChangeActionChoices.ACTION_DELETE)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_delete_object_with_constrained_permission(self):
            instance1 = self.get_deletable_object()
            instance2 = self._get_queryset().exclude(pk=instance1.pk)[0]

            # Assign object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": instance1.pk},
                actions=["delete"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET with a permitted object
            self.assertHttpStatus(self.client.get(self._get_url("delete", instance1)), 200)

            # Try GET with a non-permitted object
            self.assertHttpStatus(self.client.get(self._get_url("delete", instance2)), 404)

            # Try to delete a permitted object
            request = {
                "path": self._get_url("delete", instance1),
                "data": utils.post_data({"confirm": True}),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            with self.assertRaises(ObjectDoesNotExist):
                self._get_queryset().get(pk=instance1.pk)

            # Try to delete a non-permitted object
            # Note that in the case of tree models, deleting instance1 above may have cascade-deleted to instance2,
            # so to be safe, we need to get another object instance that definitely exists:
            instance3 = self._get_queryset().first()
            request = {
                "path": self._get_url("delete", instance3),
                "data": utils.post_data({"confirm": True}),
            }
            self.assertHttpStatus(self.client.post(**request), 404)
            self.assertTrue(self._get_queryset().filter(pk=instance3.pk).exists())

    class ListObjectsViewTestCase(ModelViewTestCase):
        """
        Retrieve multiple instances.
        """

        filterset = None
        filter_on_field = "name"
        sort_on_field = "tags"

        def get_filterset(self):
            return self.filterset or lookup.get_filterset_for_model(self.model)

        # Helper methods to be overriden by special cases.
        # See ConsoleConnectionsTestCase, InterfaceConnectionsTestCase and PowerConnectionsTestCase
        def get_list_url(self):
            return reverse(helpers.validated_viewname(self.model, "list"))

        def get_title(self):
            return helpers.bettertitle(self.model._meta.verbose_name_plural)

        def get_list_view(self):
            return lookup.get_view_for_model(self.model, view_type="List")

        def get_display_verbose_name_plural(self):
            """
            Verbose-plural name asserted in display strings rendered by the list view (the
            example-app banner, the "No X found" empty state, etc.).

            Defaults to `self.model._meta.verbose_name_plural`. Override on test cases where the
            list view's underlying queryset is over a different model than `self.model` (e.g. a
            view that adapts CablePath rows for an Interface-shaped surface).
            """
            return self.model._meta.verbose_name_plural

        def get_instance_display_text_content(self, instance):
            """
            Strings expected to appear as HTML element text content for `instance`.

            These are matched with `>\\s*STRING\\s*<` to ensure they appear *inside* a tag, not as
            part of an attribute value or URL — useful for short / generic display names where a
            plain substring match would risk false positives.

            Defaults to `instance.name` if it has one. Override on test cases where the rendered
            table shows display text from a related object (e.g. a CablePath-backed view that
            displays origin / destination interface names).
            """
            return [instance.name] if hasattr(instance, "name") else []

        def get_instance_display_strings(self, instance):
            """
            Strings expected to appear anywhere in the rendered list-view content for `instance`.

            Matched with a plain substring check — appropriate for unambiguous values like absolute
            URLs. For short / generic display text, use `get_instance_display_text_content` instead
            so the strict-regex check avoids false positives.

            Defaults to `instance.get_absolute_url()` if it has one. Override on test cases where
            the rendered table links related objects (e.g. a CablePath-backed view that displays
            origin / destination interface URLs).
            """
            strings = []
            with contextlib.suppress(AttributeError):
                strings.append(instance.get_absolute_url())
            return strings

        def test_list_view_has_filter_form(self):
            view = self.get_list_view()
            if hasattr(view, "filterset_form"):  # ObjectListView
                self.assertIsNotNone(view.filterset_form, "List view lacks a FilterForm")
            if hasattr(view, "filterset_form_class"):  # ObjectListViewMixin
                self.assertIsNotNone(view.filterset_form_class, "List viewset lacks a FilterForm")

        def test_table_with_indentation_is_removed_on_filter_or_sort(self):
            # TODO: see updated implementation in nautobot.ipam.tests.test_views.PrefixTestCase, generalize it here
            self.user.is_superuser = True
            self.user.save()

            if not issubclass(self.model, (TreeModel)):
                self.skipTest("Skipping Non TreeModels")

            with self.subTest("Assert indentation is present"):
                response = self.client.get(f"{self._get_url('list')}", headers={"HX-Request": "true"})
                self.assertBodyContains(response, '<i class="mdi mdi-circle-small"></i>', html=True)

            with self.subTest("Assert indentation is removed on filter"):
                queryset = (
                    self._get_queryset().filter(parent__isnull=False).values_list(self.filter_on_field, flat=True)[:5]
                )
                filter_values = "&".join([f"{self.filter_on_field}={instance_value}" for instance_value in queryset])
                response = self.client.get(f"{self._get_url('list')}?{filter_values}", headers={"HX-Request": "true"})
                response_body = response.content.decode(response.charset)
                self.assertNotIn('<i class="mdi mdi-circle-small"></i>', response_body)

            with self.subTest("Assert indentation is removed on sort"):
                response = self.client.get(
                    f"{self._get_url('list')}?sort={self.sort_on_field}", headers={"HX-Request": "true"}
                )
                response_body = response.content.decode(response.charset)
                self.assertNotIn('<i class="mdi mdi-circle-small"></i>', response_body)

        def test_model_properties_as_table_columns_are_not_orderable(self):
            """
            Check for table columns that each sortable columns works.
            """
            if not self.__class__.__module__.startswith("nautobot."):
                # TODO: Enable this once we have fixed any issues with apps that would fail this test.
                # For now, we want to be able to run this test in core without it being a problem to apps.
                self.skipTest("Skipping: currently only runs in nautobot core test suite.")
            # Add model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")

            view = self.get_list_view()
            table_class = getattr(view, "table_class", getattr(view, "table", None))
            if not table_class:
                self.skipTest(
                    f"Skipping test since {view.__class__.__name__} does not have a table or table_class defined."
                )

            queryset = self._get_queryset()
            table = table_class(queryset)
            column_names = list(table.base_columns.keys())
            # We need to make sure all columns are shown, as some of the logic only works when the column is actually present
            self.user.set_config(f"tables.{table_class.__name__}.columns", column_names, commit=True)
            for name in column_names:
                column = table.base_columns[name]
                with self.subTest(column_name=name):
                    if hasattr(column, "orderable") and column.orderable is False:
                        continue
                    if name in ["actions", "pk"]:
                        continue
                    try:
                        response = self.client.get(self._get_url("list") + f"?sort={name}")
                    except Exception as error:
                        print(f"Exception while sorting column `{name}`: {error}")
                        traceback.print_exc()
                        raise  # re-raise so the test still fails
                    self.assertHttpStatus(
                        response, 200, msg=f"Column `{name}` on Table `{table_class.__name__}` does not sort properly."
                    )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_list_objects_anonymous(self):
            # Make the request as an unauthenticated user
            self.client.logout()
            response = self.client.get(self._get_url("list"))
            self.assertHttpStatus(response, 200)
            # TODO: all this is doing is checking that a login link appears somewhere on the page (i.e. in the nav).
            response_body = response.content.decode(response.charset)
            self.assertIn("/login/?next=" + self._get_url("list"), response_body, msg=response_body)

        def test_list_objects_anonymous_with_exempt_permission_for_one_view_only(self):
            # Make the request as an unauthenticated user
            self.client.logout()

            with override_settings(EXEMPT_VIEW_PERMISSIONS=[self.model._meta.label_lower]):
                # Test if AnonymousUser can properly render the whole list view
                response = self.client.get(self._get_url("list"))
                self.assertHttpStatus(response, 200)

                # Test if AnonymousUser can properly render the table contents via HTMX
                response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
                self.assertHttpStatus(response, 200)
                # There should be some rows
                content = response.content.decode(response.charset)
                self.assertRegex(content, r'class="[^"]*?even[^"]*?"')
                self.assertRegex(content, r'class="[^"]*?odd[^"]*?"')

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_list_objects_filtered(self):
            queryset = self._get_queryset()
            has_name = any(f.name == "name" for f in queryset.model._meta.get_fields())
            if has_name:
                queryset = queryset.exclude(name="")
            instance1, instance2 = queryset[:2]
            if hasattr(instance1, "name") and instance1.name == instance2.name:
                instance2.name += "X"
                instance2.save()

            # Non-HTMX request should succeed
            response = self.client.get(f"{self._get_url('list')}?id={instance1.pk}")
            self.assertHttpStatus(response, 200)

            # HTMX request should succeed and retrieve the filtered table
            response = self.client.get(f"{self._get_url('list')}?id={instance1.pk}", headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            content = response.content.decode(response.charset)
            # There should be only one row in the table
            self.assertEqual(content.count("<tr "), 1)
            for s in self.get_instance_display_text_content(instance1):
                self.assertRegex(content, r">\s*" + re.escape(escape(s)) + r"\s*<", msg=content)
            for s in self.get_instance_display_strings(instance1):
                self.assertIn(s, content, msg=content)
            for s in self.get_instance_display_text_content(instance2):
                self.assertNotRegex(content, r">\s*" + re.escape(escape(s)) + r"\s*<", msg=content)
            for s in self.get_instance_display_strings(instance2):
                self.assertNotIn(s, content, msg=content)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"], STRICT_FILTERING=True)
        def test_list_objects_unknown_filter_strict_filtering(self):
            """Verify that with STRICT_FILTERING, an unknown filter results in an error message and no matches."""
            response = self.client.get(
                f"{self._get_url('list')}?ice_cream_flavor=chocolate", headers={"HX-Request": "true"}
            )
            # Note: If this breaks, update `test_filter_form_fields_are_working` as well
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(response, "Unknown filter field")
            # There should be no table rows displayed except for the empty results row
            self.assertBodyContains(response, f"No {self.get_display_verbose_name_plural()} found")

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"], STRICT_FILTERING=False)
        def test_list_objects_unknown_filter_no_strict_filtering(self):
            """Verify that without STRICT_FILTERING, an unknown filter is ignored."""
            queryset = self._get_queryset()
            has_name = any(f.name == "name" for f in queryset.model._meta.get_fields())
            if has_name:
                queryset = queryset.exclude(name="")
            instance1, instance2 = queryset[:2]
            if hasattr(instance1, "name") and instance1.name == instance2.name:
                instance2.name += "X"
                instance2.save()

            # Non-HTMX request should contain appropriate page structure
            with self.assertLogs("nautobot.core.filters") as cm:
                response = self.client.get(f"{self._get_url('list')}?ice_cream_flavor=chocolate")
            filterset = self.get_filterset()
            if not filterset:
                self.fail(
                    f"Couldn't find filterset for model {self.model}. The FilterSet class is expected to be in the "
                    "filters module within the application associated with the model and its name is expected to be "
                    f"{self.model.__name__}FilterSet."
                )
            self.assertEqual(
                cm.output,
                [
                    f'WARNING:nautobot.core.filters:{filterset.__name__}: Unknown filter field "ice_cream_flavor"',
                ],
            )
            self.assertHttpStatus(response, 200)
            content = utils.extract_page_body(response.content.decode(response.charset))
            self.assertNotIn("Unknown filter field", content, msg=content)

            # HTMX request should contain the table contents
            with self.assertLogs("nautobot.core.filters") as cm:
                response = self.client.get(
                    f"{self._get_url('list')}?ice_cream_flavor=chocolate", headers={"HX-Request": "true"}
                )
            self.assertEqual(
                cm.output,
                [
                    f'WARNING:nautobot.core.filters:{filterset.__name__}: Unknown filter field "ice_cream_flavor"',
                ],
            )
            self.assertHttpStatus(response, 200)
            content = response.content.decode(response.charset)
            self.assertNotIn("Unknown filter field", content, msg=content)
            # There should be at least two rows in the table
            self.assertGreaterEqual(content.count("<tr "), 2)
            for instance in (instance1, instance2):
                for s in self.get_instance_display_text_content(instance):
                    self.assertRegex(content, r">\s*" + re.escape(escape(s)) + r"\s*<", msg=content)
                for s in self.get_instance_display_strings(instance):
                    self.assertIn(s, content, msg=content)

        def test_filter_form_fields_are_working(self):
            """
            Check that each field in the NautobotFilterForm works with a valid value.
            """
            if not self.__class__.__module__.startswith("nautobot."):
                # TODO: Enable this once we have fixed any issues with apps that would fail this test.
                # For now, we want to be able to run this test in core without it being a problem to apps.
                self.skipTest("Skipping: currently only runs in nautobot core test suite.")
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")

            view = self.get_list_view()
            filter_form_class = getattr(view, "filterset_form_class", getattr(view, "filterset_form", None))
            if not filter_form_class:
                self.skipTest(
                    f"Skipping test since {view.__class__.__name__} does not have a filterset_form_class or filterset_form defined."
                )

            messages = []
            messages.append(f"Testing {filter_form_class.__name__} on {self.model.__name__}")

            # Get the filterset class so we can compare to the FilterForm fields for a match
            filterset_class = self.get_filterset()

            if not filterset_class:
                messages.append(f"No filterset found for model {self.model}")
                self.fail("\n".join(messages))

            for field_name, form_field in filter_form_class().fields.items():
                if field_name.startswith(("cr_", "cf_", "cpf_")):
                    continue
                value = None
                filter_field = None
                if not filterset_class.base_filters.get(field_name):
                    messages.append(
                        f"{filter_form_class.__name__} field `{field_name}` does not have a corresponding filter on {filterset_class.__name__}."
                    )
                    self.fail("\n".join(messages))
                filter_field = filterset_class.base_filters[field_name]
                messages.append(f"Testing FormFilter field `{field_name}` and type `{form_field.__class__.__name__}")

                if hasattr(form_field, "choices") and form_field.choices:
                    # This logic could result in a "flaky" test if the first value is valid, but subsequent values are not.
                    # Flatten grouped choices and skip group labels
                    def iter_choices(choices):
                        for c in choices:
                            if isinstance(c[1], (list, tuple)):
                                # This is a group: c[1] is a list of (value, label)
                                yield from c[1]
                            else:
                                yield c

                    valid_choices = [c[0] for c in iter_choices(form_field.choices) if c[0] is not None]
                    # Skip if no valid choices (only None or empty), this is a gap in the testing
                    if not valid_choices:
                        continue
                    value = valid_choices[0]

                elif type(form_field) in [django_forms.CharField, django_forms.TypedChoiceField]:
                    value = "test-name"
                    if type(filter_field) in [MACAddressFilter, MultiValueMACAddressFilter]:
                        value = "aa:bb:cc:dd:ee:ff"
                elif type(form_field) in [django_forms.IntegerField, django_forms.ModelChoiceField, NumericArrayField]:
                    value = 1
                elif type(form_field) in [django_forms.BooleanField]:
                    value = True
                elif type(form_field) in [django_forms.DateField, NullableDateField]:
                    value = "2026-01-01"
                elif type(form_field) in [django_forms.DateTimeField]:
                    value = "2026-01-01T00:00:00"
                elif type(form_field) in [django_forms.ModelMultipleChoiceField, DynamicModelMultipleChoiceField]:
                    # Use the first valid choice from the queryset, if available
                    queryset = getattr(form_field, "queryset", None)
                    value = None
                    if queryset is not None and queryset.exists():
                        value = queryset.first().pk
                    else:
                        # We currently do not cover use cases where the queryset is empty, this is a gap in the testing
                        continue
                elif type(form_field) in [django_forms.NullBooleanField]:
                    value = True
                elif type(form_field) in [django_forms.URLField]:
                    value = "https://example.com"
                elif type(form_field) in [MultiValueCharField, TagFilterField]:
                    value = "test-tag"
                else:
                    # Unsupported type, if missing a case above add it to the elif block with appropriate test value.
                    messages.append(f"Field `{field_name}` has an unsupported type `{form_field.__class__.__name__}`.")
                    self.fail("\n".join(messages))

                url = f"{self._get_url('list')}?{field_name}={value!s}"

                messages.append(f"Testing URL: {url}")
                try:
                    response = self.client.get(url)
                except Exception:
                    self.fail("\n".join(messages))
                self.assertHttpStatus(response, 200, msg="\n".join(messages))
                self.assertNotContains(response, "Invalid filters were specified", msg_prefix="\n".join(messages))

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_without_permission(self):
            # Try GET without permission
            with utils.disable_warnings("django.request"):
                response = self.client.get(self._get_url("list"))
                self.assertHttpStatus(response, 403)
                response_body = response.content.decode(response.charset)
                self.assertNotIn("/login/", response_body, msg=response_body)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_with_permission(self):
            # Add model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")

            # Try GET with model-level permission
            response = self.client.get(self._get_url("list"))
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))

            # Check if title is rendered correctly
            title = self.get_title()
            favorite_button = render_to_string("buttons/favorite.html", {"request": response.wsgi_request})
            expected_title = (
                '<h1 class="d-flex fs-2 gap-8 lh-sm py-6">'
                '<img alt="" class="align-self-start flex-grow-0 flex-shrink-0 my-n4" src="/static/img/nautobot_chevron.svg" style="width: 1.5rem;" />'
                f"{title}{favorite_button}</h1>"
            )
            self.assertBodyContains(response, expected_title, html=True)

            with self.subTest("Assert import button is absent due to user permissions"):
                self.assertNotIn('id="import-button"', response_body)

            if "example_app" in settings.PLUGINS:
                with self.subTest("Assert example-app banner is present"):
                    self.assertIn(
                        f"<div>You are viewing a table of {self.get_display_verbose_name_plural()}</div>",
                        response_body,
                    )

            return response

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_objects_with_constrained_permission(self):
            queryset = self._get_queryset()
            has_name = any(f.name == "name" for f in queryset.model._meta.get_fields())
            if has_name:
                queryset = queryset.exclude(name="")
            instance1, instance2 = queryset[:2]
            if hasattr(self.model, "name") and instance1.name == instance2.name:
                instance2.name += "X"
                instance2.save()

            # Add object-level permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": instance1.pk},
                actions=["view", "add"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
            self.add_permissions("extras.run_job")

            # Try GET with object-level permission
            # HTMX request for the table content should succeed and contain relevant contents
            response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            content = response.content.decode(response.charset)
            if hasattr(self.model, "name"):
                self.assertRegex(content, r">\s*" + re.escape(escape(instance1.name)) + r"\s*<", msg=content)
                self.assertNotRegex(content, r">\s*" + re.escape(escape(instance2.name)) + r"\s*<", msg=content)
            elif hasattr(self.model, "get_absolute_url"):
                self.assertIn(instance1.get_absolute_url(), content, msg=content)
                self.assertNotIn(instance2.get_absolute_url(), content, msg=content)

            # Non-HTMX request for the page structure should also succeed and contain relevant contents
            response = self.client.get(self._get_url("list"))
            self.assertHttpStatus(response, 200)
            content = utils.extract_page_body(response.content.decode(response.charset))
            view = self.get_list_view()
            if (
                view
                and "import" in (getattr(view, "action_buttons", None) or ())
                and extras_utils.FeatureQuery("import").includes(self.model)
            ):
                # Check if import button is present due to user permissions
                self.assertIn('id="import-button"', content)
            else:
                # Import not supported, no button should be present
                self.assertNotIn('id="import-button"', content)

        @skipIf(
            "example_app" not in settings.PLUGINS,
            "example_app not in settings.PLUGINS",
        )
        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_list_view_app_banner(self):
            """
            If example app is installed, check if the app banner is rendered correctly in ObjectListView.
            """
            # Add model-level permission
            obj_perm = users_models.ObjectPermission(name="Test permission", actions=["view"])
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Try GET with model-level permission
            response = self.client.get(self._get_url("list"))

            # Check app banner is rendered correctly
            self.assertBodyContains(
                response,
                f"<div>You are viewing a table of {self.get_display_verbose_name_plural()}</div>",
                html=True,
            )

    class CreateMultipleObjectsViewTestCase(ModelViewTestCase):
        """
        Create multiple instances using a single form. Expects the creation of three new instances by default.

        :bulk_create_count: The number of objects expected to be created (default: 3).
        :bulk_create_data: A dictionary of data to be used for bulk object creation.
        """

        bulk_create_count = 3
        bulk_create_data = {}
        # Field on the parent form where the invalid-create scenario is expected to surface.
        # Override per test case if the model's create form does not have a `label_pattern` field.
        expected_invalid_create_form_field = "label_pattern"
        # Field on the parent form where the invalid-component scenario is expected to surface,
        # and a substring expected within at least one error on that field.
        expected_invalid_component_form_field = "label_pattern"
        expected_invalid_component_form_error = "Ensure this value has at most 255 characters"

        def get_invalid_bulk_create_data(self):
            data = self.bulk_create_data.copy()
            data[self.expected_invalid_create_form_field] = "Mismatch [1-2]"
            return data

        def get_invalid_component_bulk_create_data(self):
            data = self.bulk_create_data.copy()
            # Keep name_pattern unchanged so its expansion count still matches any related
            # fields the parent form cross-validates (e.g. rear_port_set, position_pattern).
            # Reuse the same range in label_pattern with a too-long prefix so each generated
            # label fails the child form's max-length validation on the `label` field.
            name_pattern = data.get("name_pattern", "")
            range_match = re.search(r"\[[^\]]+\]", name_pattern)
            too_long = "X" * 300
            if range_match:
                data[self.expected_invalid_component_form_field] = too_long + range_match.group(0)
            else:
                data[self.expected_invalid_component_form_field] = too_long
            return data

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_multiple_objects_get_form(self):
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            url = self._get_url("add")
            initial_params = {}
            for field_name in ("device", "module", "virtual_machine", "device_type", "module_type"):
                value = self.bulk_create_data.get(field_name)
                if value not in (None, ""):
                    initial_params[field_name] = value

            if initial_params:
                url = f"{url}?{urlencode(initial_params)}"

            response = self.client.get(url)
            self.assertHttpStatus(response, 200)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_multiple_objects_with_invalid_create_form(self):
            initial_count = self._get_queryset().count()

            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            response = self.client.post(self._get_url("add"), utils.post_data(self.get_invalid_bulk_create_data()))
            self.assertHttpStatus(response, 200)
            self.assertEqual(self._get_queryset().count(), initial_count)
            self.assertIn(self.expected_invalid_create_form_field, response.context["form"].errors)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_multiple_objects_with_invalid_component_form(self):
            initial_count = self._get_queryset().count()

            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            response = self.client.post(
                self._get_url("add"), utils.post_data(self.get_invalid_component_bulk_create_data())
            )
            self.assertHttpStatus(response, 200)
            self.assertEqual(self._get_queryset().count(), initial_count)
            form_errors = response.context["form"].errors
            field = self.expected_invalid_component_form_field
            self.assertIn(field, form_errors)
            self.assertTrue(
                any(self.expected_invalid_component_form_error in error for error in form_errors[field]),
                f"Expected substring {self.expected_invalid_component_form_error!r} not found in "
                f"{field} errors: {form_errors[field]!r}",
            )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_create_multiple_objects_without_permission(self):
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.bulk_create_data),
            }

            # Try POST without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), 403)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_create_multiple_objects_with_permission(self):
            initial_count = self._get_queryset().count()
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.bulk_create_data),
            }

            # Assign non-constrained permission
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            # Bulk create objects
            response = self.client.post(**request)
            self.assertHttpStatus(response, 302)
            self.assertEqual(initial_count + self.bulk_create_count, self._get_queryset().count())
            matching_count = 0
            for instance in self._get_queryset().all():
                try:
                    self.assertInstanceEqual(instance, self.bulk_create_data)
                    matching_count += 1
                except AssertionError:
                    pass
            self.assertEqual(matching_count, self.bulk_create_count)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_create_multiple_objects_with_constrained_permission(self):
            initial_count = self._get_queryset().count()
            request = {
                "path": self._get_url("add"),
                "data": utils.post_data(self.bulk_create_data),
            }

            # Assign constrained permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                actions=["add"],
                constraints={"pk": uuid.uuid4()},  # Match a non-existent pk (i.e., deny all)
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Attempt to make the request with unmet constraints
            self.assertHttpStatus(self.client.post(**request), 200)
            self.assertEqual(self._get_queryset().count(), initial_count)

            # Update the ObjectPermission to allow creation
            obj_perm.constraints = {"pk__isnull": False}  # Set constraint to allow all
            obj_perm.save()

            response = self.client.post(**request)
            self.assertHttpStatus(response, 302)
            self.assertEqual(initial_count + self.bulk_create_count, self._get_queryset().count())

            matching_count = 0
            for instance in self._get_queryset().all():
                try:
                    self.assertInstanceEqual(instance, self.bulk_create_data)
                    matching_count += 1
                except AssertionError:
                    pass
            self.assertEqual(matching_count, self.bulk_create_count)

    class BulkEditObjectsViewTestCase(ModelViewTestCase):
        """
        Edit multiple instances.

        :bulk_edit_data: A dictionary of data to be used when bulk editing a set of objects. This data should differ
                         from that used for initial object creation within setUpTestData().
        """

        bulk_edit_data = {}

        def validate_object_data_after_bulk_edit(self, pk_list):
            for instance in self._get_queryset().filter(pk__in=pk_list):
                self.assertInstanceEqual(instance, self.bulk_edit_data)

        def validate_redirect_to_job_result(self, response):
            # Get the last Bulk Edit Objects JobResult created
            job_result = JobResult.objects.filter(name="Bulk Edit Objects").first()
            self.assertIsNotNone(job_result, "No JobResult was created - likely the bulk_edit_data is invalid!")
            # Assert redirect to Job Results
            self.assertRedirects(
                response,
                reverse("extras:jobresult", args=[job_result.pk]),
                status_code=302,
                target_status_code=200,
            )

        def test_bulk_edit_objects_without_permission(self):
            pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }

            # Try POST without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(self._get_url("bulk_edit"), data), 403)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_edit_objects_with_permission(self):
            pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }

            # Append the form data to the request
            data.update(utils.post_data(self.bulk_edit_data))

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            with mock.patch.object(JobResult, "enqueue_job", wraps=JobResult.enqueue_job) as mock_enqueue_job:
                response = self.client.post(self._get_url("bulk_edit"), data)
                self.validate_redirect_to_job_result(response)
                mock_enqueue_job.assert_called()

                # Verify that the provided self.bulk_edit_data was passed through correctly to the job.
                # The below is a bit gross because of multiple layers of data encoding and decoding involved. Sorry!
                job_form = BulkEditObjects.as_form(
                    BulkEditObjects.deserialize_data(mock_enqueue_job.call_args.kwargs["job_kwargs"])
                )
                job_form.is_valid()
                job_kwargs = job_form.cleaned_data

                bulk_edit_form_class = lookup.get_form_for_model(self.model, form_prefix="BulkEdit")
                bulk_edit_form = bulk_edit_form_class(self.model, job_kwargs["form_data"])
                bulk_edit_form.is_valid()
                passed_bulk_edit_data = bulk_edit_form.cleaned_data

                for key, value in self.bulk_edit_data.items():
                    with self.subTest(key=key):
                        if isinstance(passed_bulk_edit_data.get(key), Model):
                            self.assertEqual(passed_bulk_edit_data.get(key).pk, value)
                        elif isinstance(passed_bulk_edit_data.get(key), QuerySet):
                            self.assertEqual(
                                sorted(passed_bulk_edit_data.get(key).values_list("pk", flat=True)), sorted(value)
                            )
                        else:
                            self.assertIn(key, bulk_edit_form.fields)
                            self.assertEqual(passed_bulk_edit_data.get(key), bulk_edit_form.fields[key].clean(value))

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_edit_objects_nullable_fields(self):
            """Assert that "set null" fields on the bulk-edit form are correctly passed through to the job."""
            bulk_edit_form_class = lookup.get_form_for_model(self.model, form_prefix="BulkEdit")
            bulk_edit_form = bulk_edit_form_class(self.model)
            if not getattr(bulk_edit_form, "nullable_fields", ()):
                self.skipTest(f"no nullable fields on {bulk_edit_form_class}")

            for field_name in bulk_edit_form.nullable_fields:
                with self.subTest(field_name=field_name):
                    if field_name.startswith("cf_"):
                        # TODO check whether customfield is nullable
                        continue
                    if field_name.startswith("cr_"):
                        # TODO check whether relationship is required
                        continue
                    model_field = self.model._meta.get_field(field_name)
                    if isinstance(model_field, ManyToManyField):
                        # always nullable
                        continue
                    self.assertTrue(model_field.null or model_field.blank)

            pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
                "_nullify": list(bulk_edit_form.nullable_fields),
            }

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            with mock.patch.object(JobResult, "enqueue_job", wraps=JobResult.enqueue_job) as mock_enqueue_job:
                response = self.client.post(self._get_url("bulk_edit"), data)
                self.validate_redirect_to_job_result(response)
                mock_enqueue_job.assert_called()

                self.assertEqual(
                    mock_enqueue_job.call_args.kwargs["job_kwargs"]["form_data"].get("_nullify"), data["_nullify"]
                )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_edit_form_contains_all_pks(self):
            # We are testing the intermediary step of all bulk_edit.
            # i.e. "_all" passed in the form.
            pk_list = self._get_queryset().values_list("pk", flat=True)
            selected_data = {
                "_all": "on",
            }
            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            # Try POST with model-level permission
            response = self.client.post(self._get_url("bulk_edit"), selected_data)
            # Expect a 200 status cause we are only rendering the bulk edit table.
            # after pressing Edit Selected button.
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))
            # Assert the table which shows all the selected objects is not part of the html body in edit all case
            self.assertNotIn('<table class="table table-hover nb-table-headings">', response_body)
            # Check if all the pks are passed into the BulkEditForm/BulkUpdateForm
            for pk in pk_list:
                self.assertNotIn(str(pk), response_body)
            self.assertInHTML(
                '<input type="hidden" name="_all" value="True" class="form-control" id="id__all">',
                response_body,
            )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_edit_form_contains_all_filtered(self):
            # We are testing the intermediary step of bulk editing all filtered objects.
            # i.e. "_all" passed in the form and filter using query params.
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            pk_iter = iter(self._get_queryset().values_list("pk", flat=True))
            try:
                first_pk = next(pk_iter)
                second_pk = next(pk_iter)
                third_pk = next(pk_iter)
            except StopIteration:
                self.fail(f"Test requires at least three instances of {self.model._meta.model_name} to be defined.")

            post_data = utils.post_data(self.bulk_edit_data)

            # Open bulk update form with first two objects
            selected_data = {
                "_all": "on",
                **post_data,
            }
            query_string = urlencode({"id": (first_pk, second_pk)}, doseq=True)
            response = self.client.post(f"{self._get_url('bulk_edit')}?{query_string}", selected_data)
            # Expect a 200 status cause we are only rendering the bulk edit table after pressing Edit Selected button.
            self.assertHttpStatus(response, 200)
            # The favorite star renders the page URL, filtered pks and all, so it is dropped before the check below.
            favorite_button = render_to_string("buttons/favorite.html", {"request": response.wsgi_request})
            response_body = utils.extract_page_body(response.content.decode(response.charset)).replace(
                favorite_button, ""
            )
            # Check if all pks is not part of the html.
            self.assertNotIn(str(first_pk), response_body)
            self.assertNotIn(str(second_pk), response_body)
            self.assertNotIn(str(third_pk), response_body)
            self.assertIn("Editing 2 ", response_body)
            self.assertInHTML(
                '<input type="hidden" name="_all" value="True" class="form-control" id="id__all">',
                response_body,
            )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_edit_objects_with_constrained_permission(self):
            # Select some objects that are *not* already set to match the first value in self.bulk_edit_data or null.
            # We have to exclude null cases because Django filter()/exclude() doesn't like `__in=[None]` as a case.
            attr_name = next(iter(self.bulk_edit_data.keys()))
            objects = (
                self._get_queryset()
                .exclude(**{attr_name: self.bulk_edit_data[attr_name]})
                .exclude(**{f"{attr_name}__isnull": True})
            )[:3]
            self.assertEqual(objects.count(), 3)
            pk_list = list(objects.values_list("pk", flat=True))

            # Define a permission that permits the above objects, but will not permit them after updating them.
            field = self.model._meta.get_field(attr_name)
            values = [field.value_from_object(obj) for obj in objects]

            # Assign constrained permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={f"{attr_name}__in": values},
                actions=["change"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Build form data
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }
            data.update(utils.post_data(self.bulk_edit_data))

            with mock.patch.object(JobResult, "enqueue_job", wraps=JobResult.enqueue_job) as mock_enqueue_job:
                # Attempt to bulk edit permitted objects into a non-permitted state
                response = self.client.post(self._get_url("bulk_edit"), data)
                # NOTE: There is no way of testing constrained failure as bulk edit is a system Job;
                # and can only be tested by checking JobLogs.
                self.validate_redirect_to_job_result(response)
                mock_enqueue_job.assert_called()

    class BulkDeleteObjectsViewTestCase(ModelViewTestCase):
        """
        Delete multiple instances.
        """

        def get_deletable_object_pks(self):
            """
            Get a list of PKs corresponding to objects that can be safely bulk-deleted.

            For some models this may just be any random objects, but when we have FKs with `on_delete=models.PROTECT`
            (as is often the case) we need to find or create an instance that doesn't have such entanglements.
            """
            return utils.get_deletable_objects(self.model, self._get_queryset()).values_list("pk", flat=True)[:3]

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_delete_objects_without_permission(self):
            pk_list = self.get_deletable_object_pks()
            data = {
                "pk": pk_list,
                "confirm": True,
                "_confirm": True,  # Form button
            }

            # Try POST without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(self._get_url("bulk_delete"), data), 403)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_delete_objects_with_permission(self):
            pk_list = self.get_deletable_object_pks()
            data = {
                "pk": pk_list,
                "confirm": True,
                "_confirm": True,  # Form button
            }

            # Assign unconstrained permission
            self.add_permissions(
                f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}", "extras.view_jobresult"
            )

            response = self.client.post(self._get_url("bulk_delete"), data)
            job_result = JobResult.objects.filter(name="Bulk Delete Objects").first()
            self.assertIsNotNone(job_result)
            self.assertRedirects(
                response,
                reverse("extras:jobresult", args=[job_result.pk]),
                status_code=302,
                target_status_code=200,
            )

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_delete_form_contains_all_objects(self):
            # We are testing the intermediary step of bulk_delete all objects.
            # i.e. "_all" passed in the form.
            selected_data = {
                "confirm": True,
                "_all": "on",
            }

            # Assign unconstrained permission
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            # Try POST with the selected data first. Emulating selecting all -> pressing Delete Selected button.
            response = self.client.post(self._get_url("bulk_delete"), selected_data)
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))
            # Assert the table which shows all the selected objects is not part of the html body in delete all case
            self.assertNotIn('<table class="table table-hover nb-table-headings">', response_body)
            # Assert none of the hidden input fields for each of the pks that would be deleted is part of the html body
            for pk in self._get_queryset().values_list("pk", flat=True):
                self.assertNotIn(str(pk), response_body)
            self.assertInHTML('<input type="hidden" name="_all" value="true" />', response_body)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_delete_form_contains_all_filtered(self):
            # We are testing the intermediary step of bulk_delete all with additional filter.
            # i.e. "_all" passed in the form and filter using query params.
            self.add_permissions(f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}")

            pk_iter = iter(self._get_queryset().values_list("pk", flat=True))
            try:
                first_pk = next(pk_iter)
                second_pk = next(pk_iter)
                third_pk = next(pk_iter)
            except StopIteration:
                self.fail(f"Test requires at least three instances of {self.model._meta.model_name} to be defined.")

            # Open bulk delete form with first two objects
            selected_data = {
                "pk": third_pk,  # This is ignored when filtering with "_all"
                "_all": "on",
            }
            query_string = urlencode({"id": (first_pk, second_pk)}, doseq=True)
            response = self.client.post(f"{self._get_url('bulk_delete')}?{query_string}", selected_data)
            # Expect a 200 status cause we are only rendering the bulk delete table after pressing Delete Selected button.
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))
            self.assertIn("<strong>Warning:</strong> The following operation will delete 2 ", response_body)
            self.assertInHTML('<input type="hidden" name="_all" value="true" />', response_body)

        @mock.patch.object(JobResult, "enqueue_job")
        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_delete_objects_with_constrained_permission(self, mock_enqueue_job):
            pk_list = list(self.get_deletable_object_pks())
            data = {
                "pk": pk_list,
                "confirm": True,
                "_confirm": True,  # Form button
            }

            # Assign constrained permission
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"pk": str(uuid.uuid4())},  # Match a non-existent pk (i.e., deny all)
                actions=["delete"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            job_model = BulkDeleteObjects().job_model
            job_result = JobResult.objects.create(
                name=job_model.name,
                job_model=job_model,
                user=self.user,
            )
            mock_enqueue_job.return_value = job_result

            # Attempt to bulk delete non-permitted objects; the constraint denies all, so nothing is deleted.
            self.assertHttpStatus(self.client.post(self._get_url("bulk_delete"), data), 302)
            mock_enqueue_job.assert_not_called()

            # Update permission constraints
            obj_perm.constraints = {"pk__isnull": False}  # Match a non-existent pk (i.e., allow all)
            obj_perm.save()

            # User would be redirected to Job Result therefore user needs to have permission to view Job Result
            self.add_permissions("extras.view_jobresult")
            response = self.client.post(self._get_url("bulk_delete"), data)
            mock_enqueue_job.assert_called_once()
            job_kwargs = mock_enqueue_job.call_args.kwargs["job_kwargs"]
            self.assertEqual(job_kwargs.get("pk_list", []), [str(pk) for pk in pk_list])

            self.assertRedirects(
                response,
                reverse("extras:jobresult", args=[job_result.pk]),
                status_code=302,
                target_status_code=200,
            )

        @mock.patch.object(JobResult, "enqueue_job")
        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_delete_form_excludes_objects_without_permission(self, mock_enqueue_job):
            """
            Check that the bulk delete confirmation page leaves out a selected object that the user cannot delete.

            Submitting the hidden `pk` inputs that the confirmation page renders must delete only the permitted object.
            """
            permitted_pk = str(self.get_deletable_object_pks()[0])
            # The test never deletes the denied object, so it does not have to come from get_deletable_object_pks(),
            # which returns only objects that no protected foreign key refers to.
            denied_pk = self._get_queryset().exclude(pk=permitted_pk).values_list("pk", flat=True).first()
            self.assertIsNotNone(denied_pk, f"Test requires at least two instances of {self.model._meta.model_name}.")
            pk_list = [permitted_pk, str(denied_pk)]

            self.add_permissions(
                f"{self.model._meta.app_label}.delete_{self.model._meta.model_name}", constraints={"pk": permitted_pk}
            )
            self.add_permissions("extras.view_jobresult")

            job_model = BulkDeleteObjects().job_model
            job_result = JobResult.objects.create(name=job_model.name, job_model=job_model, user=self.user)
            mock_enqueue_job.return_value = job_result

            # Press "Delete Selected" with every object selected.
            response = self.client.post(self._get_url("bulk_delete"), {"pk": pk_list})
            self.assertHttpStatus(response, 200)
            hidden_pks = re.findall(r'<input type="hidden" name="pk" value="([^"]+)"', response.content.decode())
            self.assertEqual(hidden_pks, [permitted_pk])

            # Submitting the confirmation with the denied object still selected fails form validation,
            # and the page displays the validation errors.
            response = self.client.post(
                self._get_url("bulk_delete"), {"pk": pk_list, "confirm": True, "_confirm": True}
            )
            self.assertHttpStatus(response, 200)
            self.assertIn('id="bulk-deletion-errors"', response.content.decode())
            mock_enqueue_job.assert_not_called()

            # Press "Delete these objects", posting the hidden inputs the confirmation page rendered.
            data = {"pk": hidden_pks, "confirm": True, "_confirm": True}
            response = self.client.post(self._get_url("bulk_delete"), data)
            mock_enqueue_job.assert_called_once()
            self.assertEqual(mock_enqueue_job.call_args.kwargs["job_kwargs"].get("pk_list"), [permitted_pk])
            self.assertRedirects(
                response,
                reverse("extras:jobresult", args=[job_result.pk]),
                status_code=302,
                target_status_code=200,
            )

    class BulkRenameObjectsViewTestCase(ModelViewTestCase):
        """
        Rename multiple instances.

        Works with both old-style BulkRenameView and new ObjectBulkRenameViewMixin (NautobotUIViewSet).
        """

        rename_data = {
            "find": "^(.*)$",
            "replace": "\\1X",  # Append an X to the original value
            "use_regex": True,
        }
        # Generally optional, used in legacy `test_bulk_rename` test for device-component models only.
        selected_objects: Optional[list[Model]] = None
        selected_objects_parent_name: Optional[str] = None

        def test_bulk_rename_objects_without_permission(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }
            data.update(self.rename_data)

            # Test GET without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("bulk_rename")), 403)

            # Try POST without permission
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(self._get_url("bulk_rename"), data), 403)

        def get_invalid_bulk_rename_form_data(self, pk_list):
            return {
                "pk": pk_list,
                "_preview": True,
                "find": "(",
                "replace": self.rename_data["replace"],
                "use_regex": self.rename_data["use_regex"],
            }

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_objects_with_no_valid_selection(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            verbose_name_plural = self.model._meta.verbose_name_plural

            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            for values in ([], [str(uuid.uuid4())]):
                response = self.client.post(
                    self._get_url("bulk_rename"),
                    {"pk": values, "_apply": True, **self.rename_data},
                    follow=True,
                    headers={"HX-Request": "true"},
                )
                self.assertBodyContains(response, f"No valid {verbose_name_plural} were selected.")

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_objects_with_invalid_form(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            pk_list = list(self._get_queryset().values_list("pk", flat=True)[:3])

            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            response = self.client.post(self._get_url("bulk_rename"), self.get_invalid_bulk_rename_form_data(pk_list))
            self.assertHttpStatus(response, 200)
            self.assertIn("find", response.context["form"].errors)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_objects_with_invalid_regex_group_reference(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            objects = list(self._get_queryset().all()[:3])
            pk_list = [obj.pk for obj in objects]
            data = {
                "pk": pk_list,
                "_preview": True,
                "find": self.rename_data["find"],
                "replace": "\\2",
                "use_regex": True,
            }
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            response = self.client.post(self._get_url("bulk_rename"), data)
            self.assertHttpStatus(response, 200)
            self.assertIn("replace", response.context["form"].errors)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_objects_with_permission(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            objects = list(self._get_queryset().exclude(name="")[:3])
            pk_list = [obj.pk for obj in objects]
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }
            data.update(self.rename_data)

            # Assign model-level permission
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            # Try POST with model-level permission
            original_names = {obj.pk: obj.name for obj in objects}
            self.assertHttpStatus(self.client.post(self._get_url("bulk_rename"), data, follow=True), 200)
            for instance in self._get_queryset().filter(pk__in=pk_list):
                expected_name = original_names[instance.pk] + "X"
                self.assertEqual(instance.name, expected_name)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_objects_with_constrained_permission(self):
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            objects = list(self._get_queryset().exclude(name="")[:3])
            pk_list = [obj.pk for obj in objects]
            data = {
                "pk": pk_list,
                "_apply": True,  # Form button
            }
            data.update(self.rename_data)

            # Constraint: only allow changing objects whose name is in the original set.
            # After renaming (appending "X"), the new names won't match, triggering a permissions violation.
            original_names = [obj.name for obj in objects]
            obj_perm = users_models.ObjectPermission(
                name="Test permission",
                constraints={"name__in": original_names},
                actions=["change"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

            # Attempt to bulk rename permitted objects into a non-permitted state
            response = self.client.post(self._get_url("bulk_rename"), data, follow=True)
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(response, "object-level permissions violation")

            # Update permission constraints to allow all objects
            obj_perm.constraints = {"pk__gt": 0}
            obj_perm.save()

            # Capture names as they are now (may or may not have been renamed above depending on model)
            names_before = {obj.pk: obj.name for obj in self._get_queryset().filter(pk__in=pk_list)}

            # Bulk rename permitted objects
            response = self.client.post(self._get_url("bulk_rename"), data, follow=True)
            self.assertHttpStatus(response, 200)
            for instance in self._get_queryset().filter(pk__in=pk_list):
                expected_name = names_before[instance.pk] + "X"
                self.assertEqual(instance.name, expected_name)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_form_excludes_objects_without_permission(self):
            """
            Check that the bulk rename form leaves out a selected object that the user cannot change.

            Submitting the hidden `pk` inputs that the form renders must rename only the permitted object.
            """
            try:
                url = self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            view = lookup.get_view_for_model(self.model)
            if view is None or not issubclass(view, ObjectBulkRenameViewMixin):
                self.skipTest(
                    f"{self.model.__name__} bulk_rename is served by the legacy BulkRenameView, "
                    "whose form validates `pk` against the unrestricted queryset."
                )
            permitted, denied = list(self._get_queryset().exclude(name="")[:2])
            permitted_name, denied_name = permitted.name, denied.name
            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                constraints={"pk": str(permitted.pk)},
            )

            # Press "Rename Selected" with both objects selected.
            response = self.client.post(url, {"pk": [permitted.pk, denied.pk]})
            self.assertHttpStatus(response, 200)
            hidden_pks = re.findall(r'<input type="hidden" name="pk" value="([^"]+)"', response.content.decode())
            self.assertEqual(hidden_pks, [str(permitted.pk)])

            # Previewing with the denied object still selected fails form validation,
            # and the page displays the validation errors.
            response = self.client.post(url, {"pk": [permitted.pk, denied.pk], "_preview": True, **self.rename_data})
            self.assertHttpStatus(response, 200)
            self.assertIn('id="bulk-rename-errors"', response.content.decode())

            # Press "Apply", posting the hidden `pk` inputs that the form rendered.
            response = self.client.post(url, {"pk": hidden_pks, "_apply": True, **self.rename_data})
            self.assertHttpStatus(response, 302)
            permitted.refresh_from_db()
            denied.refresh_from_db()
            self.assertEqual(permitted.name, f"{permitted_name}X")
            self.assertEqual(denied.name, denied_name)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename(self):
            """Legacy test, originally specific to DeviceComponentViewTestCase."""
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            objects = self.selected_objects or self._get_queryset()
            pk_list = [obj.pk for obj in objects]
            # Apply button not yet clicked
            data = {"pk": pk_list}
            data.update(self.rename_data)
            verbose_name_plural = self.model._meta.verbose_name_plural

            if self.selected_objects_parent_name:
                with self.subTest("Assert parent name in HTML"):
                    response = self.client.post(self._get_url("bulk_rename"), data)
                    message = (
                        f"Renaming {len(objects)} {helpers.bettertitle(verbose_name_plural)} "
                        f"on {self.selected_objects_parent_name}"
                    )
                    self.assertBodyContains(response, message)

            with self.subTest("Assert update successfully"):
                data["_apply"] = True  # Form Apply button
                response = self.client.post(self._get_url("bulk_rename"), data)
                self.assertHttpStatus(response, 302)
                queryset = self._get_queryset().filter(pk__in=pk_list)
                for instance in objects:
                    self.assertEqual(queryset.get(pk=instance.pk).name, f"{instance.name}X")

            with self.subTest("Assert if no valid objects selected return with error"):
                for values in ([], [str(uuid.uuid4())]):
                    data["pk"] = values
                    response = self.client.post(
                        self._get_url("bulk_rename"), data, follow=True, headers={"HX-Request": "true"}
                    )
                    expected_message = f"No valid {verbose_name_plural} were selected."
                    self.assertBodyContains(response, expected_message)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_regex_redos_protection(self):
            """A pattern with nested quantifiers must not stall the worker in `re.sub`.

            The view passes the user-supplied `find` regex to `re.sub()` against each
            selected object's `.name`. With a name engineered to *almost* match the
            pattern, classic ReDoS regexes like `(a+)+$` trigger catastrophic
            backtracking and the request hangs indefinitely.

            We bound the request with `signal.SIGALRM` — a protected view rejects the
            pattern up front and returns promptly; an unprotected view stalls inside
            `re.sub` and the alarm fires, failing the test loudly.
            """
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")

            obj = self._get_queryset().first()
            if obj is None:
                self.fail(f"No {self.model.__name__} instances available")
            original_name = obj.name

            # Engineer a name that triggers exponential backtracking on the alternation pattern below:
            # the trailing `X` forces the engine to fail end-anchor matching, and the wide alternation
            # of identical branches `(a|a|a|a|a)+` defeats common engine optimizations — the matcher
            # must enumerate every partition of the leading `a`s before declaring no match. Without
            # protection this stalls the worker; the timeout-based protection should reject promptly.
            redos_payload = "a" * 20 + "X"  # RouteTarget in particular has `name = CharField(max_length=21)`
            obj.name = redos_payload
            try:
                obj.save()
            except Exception:
                self.fail(f"{self.model.__name__} does not accept the ReDoS test payload as a name")

            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")

            data = {
                "pk": [obj.pk],
                "_apply": True,
                "find": "(a|a|a|a|a)+$",  # Wide alternation — engine must enumerate every partition
                "replace": "Y",
                "use_regex": True,
            }

            timeout_seconds = 5  # be a bit generous here to avoid spurious failures in CI.

            def _alarm(_signum, _frame):
                self.fail(
                    f"BulkRenameView for {self.model.__name__} did not respond within "
                    f"{timeout_seconds}s; likely catastrophic backtracking on `(a+)+$` (ReDoS)."
                )

            previous_handler = signal.signal(signal.SIGALRM, _alarm)
            try:
                signal.alarm(timeout_seconds)
                response = self.client.post(self._get_url("bulk_rename"), data)
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous_handler)

            # Should return 200 (form re-rendered with error), not hang or 500.
            self.assertHttpStatus(response, 200)

            # Name must be unchanged — the malicious regex must never have been applied.
            obj.refresh_from_db()
            self.assertEqual(obj.name, redos_payload)

            # The user-facing form error should explain the timeout.
            self.assertBodyContains(response, "catastrophic backtracking")

            # Restore the original name so subsequent tests using this fixture aren't disturbed.
            obj.name = original_name
            obj.save()

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_rename_plain_string_replace(self):
            """POST with use_regex=False should do a plain string find/replace."""
            try:
                self._get_url("bulk_rename")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_rename route")
            objects = list(self._get_queryset().exclude(name="")[:1])
            pk_list = [obj.pk for obj in objects]
            original_name = objects[0].name
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")
            # Use the same regex-based rename_data pattern but with use_regex=False and a literal find
            # that matches part of the name. Use first char as find target for broad compatibility.
            first_char = original_name[0]
            data = {
                "pk": pk_list,
                "_preview": True,
                "find": first_char,
                "replace": first_char,
                "use_regex": False,
            }
            response = self.client.post(self._get_url("bulk_rename"), data)
            self.assertHttpStatus(response, 200)
            # Preview should show the name unchanged (same find/replace)
            objects[0].refresh_from_db()
            self.assertEqual(objects[0].name, original_name)

    class BulkDisconnectObjectsViewTestCase(ModelViewTestCase):
        """
        Bulk disconnect cables from selected cabled components.

        Required class attributes on the consuming TestCase:
            cabled_objects: list of >=2 instances of self.model whose `.cable` is set.
            uncabled_object: optional instance with `.cable is None` for skip-path coverage.

        The three behavior-only tests (form-error flash, constrained component/cable perm) skip
        automatically for models still served by the legacy `BulkDisconnectView` CBV — detection
        is done at runtime via `_bulk_disconnect_uses_new_mixin()` (see below). A model picks up
        the strict-behavior coverage as soon as its `UIViewSet` inherits from
        `ComponentBulkDisconnectViewMixin`; no per-test-class opt-in required.
        """

        cabled_objects: list = []
        uncabled_object = None

        def _bulk_disconnect_uses_new_mixin(self):
            """True iff the model's UIViewSet inherits from `ComponentBulkDisconnectViewMixin`."""
            view = lookup.get_view_for_model(self.model)
            return view is not None and issubclass(view, ComponentBulkDisconnectViewMixin)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
        def test_bulk_disconnect_objects_without_permission(self):
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            if not self.cabled_objects:
                self.skipTest("This test requires self.cabled_objects")
            pk_list = [obj.pk for obj in self.cabled_objects]
            data = {"pk": pk_list, "_confirm": True, "confirm": True}
            with utils.disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(self._get_url("bulk_disconnect"), data), 403)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_confirmation_page_renders(self):
            """First POST (no _confirm) renders the confirmation page listing the selected components."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            self.assertTrue(
                self.cabled_objects,
                f"{type(self).__name__} supports bulk_disconnect but did not define self.cabled_objects",
            )
            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                "dcim.change_cable",
            )
            pk_list = [obj.pk for obj in self.cabled_objects]
            response = self.client.post(self._get_url("bulk_disconnect"), {"pk": pk_list})
            self.assertHttpStatus(response, 200)
            body = utils.extract_page_body(response.content.decode(response.charset))
            for obj in self.cabled_objects:
                self.assertIn(str(obj.pk), body)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_objects_with_permission(self):
            """_confirm + valid form -> components detached, cables preserved, redirect to return_url."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            self.assertTrue(
                self.cabled_objects,
                f"{type(self).__name__} supports bulk_disconnect but did not define self.cabled_objects",
            )
            from nautobot.dcim.models import Cable

            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                "dcim.change_cable",
            )
            pk_list = [obj.pk for obj in self.cabled_objects]
            cable_pks = [obj.cable_id for obj in self.cabled_objects]

            data = {"pk": pk_list, "_confirm": True, "confirm": True}
            response = self.client.post(self._get_url("bulk_disconnect"), data)
            self.assertHttpStatus(response, 302)

            # Components still exist but are no longer cabled
            self.assertEqual(self._get_queryset().filter(pk__in=pk_list).count(), len(pk_list))
            for obj in self._get_queryset().filter(pk__in=pk_list):
                self.assertIsNone(obj.cable)
            # The cables themselves are preserved (disconnect_termination removes the termination row only)
            self.assertEqual(Cable.objects.filter(pk__in=cable_pks).count(), len(cable_pks))

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_skips_uncabled_selections(self):
            """Selecting one cabled + one uncabled disconnects only the cabled one (silent skip)."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            self.assertTrue(
                self.cabled_objects,
                f"{type(self).__name__} supports bulk_disconnect but did not define self.cabled_objects",
            )
            self.assertIsNotNone(
                self.uncabled_object,
                f"{type(self).__name__} supports bulk_disconnect but did not define self.uncabled_object",
            )
            from nautobot.dcim.models import Cable

            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                "dcim.change_cable",
            )
            cabled = self.cabled_objects[0]
            cable_pk = cabled.cable_id

            data = {
                "pk": [cabled.pk, self.uncabled_object.pk],
                "_confirm": True,
                "confirm": True,
            }
            response = self.client.post(self._get_url("bulk_disconnect"), data)
            self.assertHttpStatus(response, 302)

            # The cabled component is detached but the cable itself is preserved
            cabled.refresh_from_db()
            self.assertIsNone(cabled.cable)
            self.assertTrue(Cable.objects.filter(pk=cable_pk).exists())
            # Uncabled object is untouched and still uncabled
            self.uncabled_object.refresh_from_db()
            self.assertIsNone(self.uncabled_object.cable)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_invalid_form_rerenders(self):
            """_confirm with no pks -> form_invalid path."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            if not self._bulk_disconnect_uses_new_mixin():
                self.skipTest(
                    f"{self.model.__name__} bulk_disconnect is served by the legacy BulkDisconnectView, "
                    "which does not flash form errors via messages."
                )
            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                "dcim.change_cable",
            )
            data = {"_confirm": True, "confirm": True}  # no pk
            response = self.client.post(self._get_url("bulk_disconnect"), data)
            # form_invalid returns a Response that NautobotHTMLRenderer turns into 200 with form errors
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))
            # The empty `pk` field should surface a "required" error from the ConfirmationForm
            self.assertIn("This field is required.", response_body)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_with_constrained_component_permission(self):
            """Selecting a component outside the user's component change-perm constraint -> no objects disconnected (atomic)."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            if not self._bulk_disconnect_uses_new_mixin():
                self.skipTest(
                    f"{self.model.__name__} bulk_disconnect is served by the legacy BulkDisconnectView; "
                    "the form-invalid 200 response on constrained PKs is only emitted by ComponentBulkDisconnectViewMixin."
                )
            self.assertTrue(
                self.cabled_objects and len(self.cabled_objects) >= 2,
                f"{type(self).__name__} supports bulk_disconnect but did not define at least 2 self.cabled_objects",
            )
            from nautobot.dcim.models import Cable

            allowed, forbidden = self.cabled_objects[0], self.cabled_objects[1]
            allowed_cable_pk, forbidden_cable_pk = allowed.cable_id, forbidden.cable_id

            # Constrained change perm on the component model: only `allowed` is accessible.
            obj_perm = users_models.ObjectPermission(
                name="constrained_component_change",
                constraints={"pk": str(allowed.pk)},
                actions=["change"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
            # Unconstrained Cable change perm so the only barrier is the component constraint.
            self.add_permissions("dcim.change_cable")

            data = {"pk": [allowed.pk, forbidden.pk], "_confirm": True, "confirm": True}
            response = self.client.post(self._get_url("bulk_disconnect"), data)
            # ModelMultipleChoiceField rejects `forbidden.pk` because it's outside the restricted queryset.
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))
            self.assertIn("Select a valid choice.", response_body)

            # Atomic: neither component has been disconnected.
            self.assertTrue(Cable.objects.filter(pk__in=[allowed_cable_pk, forbidden_cable_pk]).count() == 2)
            allowed.refresh_from_db()
            forbidden.refresh_from_db()
            self.assertIsNotNone(allowed.cable)
            self.assertIsNotNone(forbidden.cable)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_form_excludes_objects_without_permission(self):
            """
            Check that the bulk disconnect confirmation page leaves out a selected component that the user cannot change.

            Submitting the hidden `pk` inputs that the confirmation page renders must disconnect only the permitted
            component.
            """
            try:
                url = self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            if not self._bulk_disconnect_uses_new_mixin():
                self.skipTest(
                    f"{self.model.__name__} bulk_disconnect is served by the legacy BulkDisconnectView, "
                    "whose form validates `pk` against the unrestricted queryset."
                )
            self.assertTrue(
                self.cabled_objects and len(self.cabled_objects) >= 2,
                f"{type(self).__name__} supports bulk_disconnect but did not define at least 2 self.cabled_objects",
            )
            permitted, denied = self.cabled_objects[0], self.cabled_objects[1]
            self.add_permissions(
                f"{self.model._meta.app_label}.change_{self.model._meta.model_name}",
                constraints={"pk": str(permitted.pk)},
            )
            self.add_permissions("dcim.change_cable")

            # Press "Disconnect Selected" with both components selected.
            response = self.client.post(url, {"pk": [permitted.pk, denied.pk]})
            self.assertHttpStatus(response, 200)
            hidden_pks = re.findall(r'<input type="hidden" name="pk" value="([^"]+)"', response.content.decode())
            self.assertEqual(hidden_pks, [str(permitted.pk)])

            # Press the confirmation button, posting the hidden `pk` inputs that the confirmation page rendered.
            response = self.client.post(url, {"pk": hidden_pks, "_confirm": True, "confirm": True})
            self.assertHttpStatus(response, 302)
            permitted.refresh_from_db()
            denied.refresh_from_db()
            self.assertIsNone(permitted.cable)
            self.assertIsNotNone(denied.cable)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_disconnect_with_constrained_cable_permission(self):
            """Selecting a component whose cable is outside the user's Cable change-perm constraint -> no objects disconnected (atomic)."""
            try:
                self._get_url("bulk_disconnect")
            except NoReverseMatch:
                self.skipTest(f"{self.model.__name__} does not have a bulk_disconnect route")
            if not self._bulk_disconnect_uses_new_mixin():
                self.skipTest(
                    f"{self.model.__name__} bulk_disconnect is served by the legacy BulkDisconnectView, "
                    "which does not enforce per-cable change permission."
                )
            self.assertTrue(
                self.cabled_objects and len(self.cabled_objects) >= 2,
                f"{type(self).__name__} supports bulk_disconnect but did not define at least 2 self.cabled_objects",
            )
            from nautobot.dcim.models import Cable

            allowed, forbidden = self.cabled_objects[0], self.cabled_objects[1]
            allowed_cable_pk, forbidden_cable_pk = allowed.cable_id, forbidden.cable_id
            self.assertNotEqual(allowed_cable_pk, forbidden_cable_pk, "Test fixture must use two distinct cables")

            # Unconstrained component change perm; constrained Cable change perm.
            self.add_permissions(f"{self.model._meta.app_label}.change_{self.model._meta.model_name}")
            obj_perm = users_models.ObjectPermission(
                name="constrained_cable_change",
                constraints={"pk": str(allowed_cable_pk)},
                actions=["change"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(Cable))

            data = {"pk": [allowed.pk, forbidden.pk], "_confirm": True, "confirm": True}
            response = self.client.post(self._get_url("bulk_disconnect"), data)
            # The mixin's post-loop `Cable.objects.restrict(user, "change")` check raises
            # `ObjectDoesNotExist` inside the transaction, rolling back both disconnects;
            # the redirect happens regardless and an error message is flashed to the user.
            self.assertHttpStatus(response, 302)

            # Atomic: both cables still exist and both components are still cabled.
            self.assertEqual(Cable.objects.filter(pk__in=[allowed_cable_pk, forbidden_cable_pk]).count(), 2)
            allowed.refresh_from_db()
            forbidden.refresh_from_db()
            self.assertIsNotNone(allowed.cable)
            self.assertIsNotNone(forbidden.cable)

    class PrimaryObjectViewTestCase(
        GetObjectViewTestCase,
        GetObjectChangelogViewTestCase,
        GetObjectNotesViewTestCase,
        GetObjectOverviewViewTestCase,
        CreateObjectViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        ListObjectsViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkRenameObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        TestCase suitable for testing all standard View functions for primary objects
        """

        maxDiff = None

    class OrganizationalObjectViewTestCase(
        GetObjectViewTestCase,
        GetObjectChangelogViewTestCase,
        GetObjectNotesViewTestCase,
        GetObjectOverviewViewTestCase,
        CreateObjectViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        ListObjectsViewTestCase,
        BulkRenameObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        TestCase suitable for all organizational objects
        """

        maxDiff = None

    class DeviceComponentTemplateViewTestCase(
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        CreateMultipleObjectsViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkRenameObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        TestCase suitable for testing device component template models (ConsolePortTemplates, InterfaceTemplates, etc.)
        """

        maxDiff = None

    class DeviceComponentViewTestCase(
        GetObjectViewTestCase,
        GetObjectChangelogViewTestCase,
        GetObjectNotesViewTestCase,
        GetObjectOverviewViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        ListObjectsViewTestCase,
        CreateMultipleObjectsViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkRenameObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
        BulkDisconnectObjectsViewTestCase,
    ):
        """
        TestCase suitable for testing device component models (ConsolePorts, Interfaces, etc.)
        """

        maxDiff = None
        bulk_add_data = None
        """Used for bulk-add (distinct from bulk-create) view testing; self.bulk_create_data will be used if unset."""

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_bulk_add_component(self):
            """Test bulk-adding this component to devices/virtual-machines."""
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            initial_count = self._get_queryset().count()

            data = (self.bulk_add_data or self.bulk_create_data).copy()

            # Load the device-bulk-add or virtualmachine-bulk-add form
            if "device" in data:
                url = reverse(f"dcim:device_bulk_add_{self.model._meta.model_name}")
                request = {
                    "path": url,
                    "data": utils.post_data({"pk": data["device"]}),
                }
            else:
                url = reverse(f"virtualization:virtualmachine_bulk_add_{self.model._meta.model_name}")
                request = {
                    "path": url,
                    "data": utils.post_data({"pk": data["virtual_machine"]}),
                }
            parent_model = resolve(url).func.view_class.parent_model
            self.add_permissions(f"{parent_model._meta.app_label}.change_{parent_model._meta.model_name}")
            self.assertHttpStatus(self.client.post(**request), 200)

            # Post to the device-bulk-add or virtualmachine-bulk-add form to create records
            if "device" in data:
                data["pk"] = data.pop("device")
            else:
                data["pk"] = data.pop("virtual_machine")
            data["_create"] = ""
            request["data"] = utils.post_data(data)
            self.assertHttpStatus(self.client.post(**request), 302)

            updated_count = self._get_queryset().count()
            self.assertEqual(updated_count, initial_count + self.bulk_create_count)

            matching_count = 0
            for instance in self._get_queryset().all():
                try:
                    self.assertInstanceEqual(instance, (self.bulk_add_data or self.bulk_create_data))
                    matching_count += 1
                except AssertionError:
                    pass
            self.assertEqual(matching_count, self.bulk_create_count)

        def test_bulk_add_component_with_constrained_parent_permission(self):
            """Bulk-adding components must not expose or modify parent objects the user is not permitted to select."""
            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            model_name = self.model._meta.model_name
            urls = []
            for url_name in (
                f"dcim:device_bulk_add_{model_name}",
                f"dcim:module_bulk_add_{model_name}",
                f"virtualization:virtualmachine_bulk_add_{model_name}",
            ):
                try:
                    urls.append(reverse(url_name))
                except NoReverseMatch:
                    continue
            if not urls:
                self.skipTest(f"No bulk-add view exists for {self.model._meta.verbose_name_plural}")

            for url in urls:
                with self.subTest(url=url):
                    self._test_bulk_add_component_with_constrained_parent_permission(url)

        def _test_bulk_add_component_with_constrained_parent_permission(self, url):
            view_func = resolve(url).func
            if hasattr(view_func, "cls"):
                # NautobotUIViewSet action, e.g. `ModuleUIViewSet.bulk_add_consoleport`
                parent_model = view_func.cls.queryset.model
                action = view_func.initkwargs.get("custom_view_base_action") or "view"
            else:
                # `generic.BulkComponentCreateView` subclass, which selects parents the user can change
                parent_model = view_func.view_class.parent_model
                action = "change"

            data = (self.bulk_add_data or self.bulk_create_data).copy()
            parent_pks = [
                data.pop(field)
                for field in ("device", "module", "parent_device", "parent_module", "virtual_machine")
                if field in data
            ]

            # Prefer the parent from the test data, which is known to accept these components without name conflicts
            permitted_parent = (
                parent_model.objects.filter(pk__in=parent_pks).first() or parent_model.objects.order_by("pk").first()
            )
            hidden_parent = parent_model.objects.exclude(pk=permitted_parent.pk).first()
            self.assertIsNotNone(
                hidden_parent, f"At least two {parent_model._meta.verbose_name_plural} are required for this test"
            )

            obj_perm = users_models.ObjectPermission(
                name=f"Test {action} permission for {parent_model._meta.verbose_name_plural}",
                constraints={"pk": permitted_parent.pk},
                actions=[action],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(ContentType.objects.get_for_model(parent_model))

            # Only the parent's selection permission is constrained; all other related objects are viewable
            exempt_view_permissions = [
                f"{model._meta.app_label}.{model._meta.model_name}"
                for model in apps.get_models()
                if model is not parent_model or action != "view"
            ]
            with override_settings(EXEMPT_VIEW_PERMISSIONS=exempt_view_permissions):
                # Selecting "all" parents must only include permitted parents in the rendered form
                response = self.client.post(url, data={"_all": "1"})
                self.assertHttpStatus(response, 200)
                content = response.content.decode(response.charset)
                self.assertIn(str(permitted_parent.pk), content)
                self.assertNotIn(str(hidden_parent.pk), content)

                initial_count = self._get_queryset().count()
                request_data = utils.post_data(data)
                request_data["_create"] = ""

                # Creating components on a non-permitted parent must fail, alone or mixed with a permitted parent
                for pk_list in ([hidden_parent.pk], [permitted_parent.pk, hidden_parent.pk]):
                    with self.subTest(pk_list=pk_list):
                        response = self.client.post(url, data={**request_data, "pk": pk_list})
                        self.assertIn(response.status_code, (200, 302))
                        self.assertEqual(self._get_queryset().count(), initial_count)

                # The permitted parent on its own succeeds, so the rejections above are due to permissions
                response = self.client.post(url, data={**request_data, "pk": [permitted_parent.pk]})
                self.assertHttpStatus(response, 302)
                self.assertEqual(self._get_queryset().count(), initial_count + self.bulk_create_count)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_create_components_with_required_custom_field(self):
            """A required custom field must be carried through to each component created via the add form (#9047)."""
            custom_field = extras_models.CustomField.objects.create(
                type=extras_choices.CustomFieldTypeChoices.TYPE_TEXT,
                label="Mandatory Component Field",
                required=True,
            )
            custom_field.content_types.set([ContentType.objects.get_for_model(self.model)])

            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            data = self.bulk_create_data.copy()
            data[custom_field.add_prefix_to_cf_key()] = "expected value"
            initial_pks = set(self._get_queryset().values_list("pk", flat=True))

            response = self.client.post(self._get_url("add"), data=utils.post_data(data))
            self.assertHttpStatus(response, 302)

            new_objects = self._get_queryset().exclude(pk__in=initial_pks)
            self.assertEqual(new_objects.count(), self.bulk_create_count)
            for instance in new_objects:
                self.assertEqual(instance.cf[custom_field.key], "expected value")

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_modular_component_create_form_fields(self):
            """Test that the modular component create form has the expected fields."""
            if self.model._meta.label_lower == "virtualization.vminterface":
                self.skipTest("Not applicable to VMInterface")
            expected_labels = ["Description", "Device"]
            if issubclass(self.model, ModularComponentModel):
                expected_labels.append("Module")

            self.add_permissions(f"{self.model._meta.app_label}.add_{self.model._meta.model_name}")

            response = self.client.get(self._get_url("add"))
            self.assertHttpStatus(response, 200)
            response_body = utils.extract_page_body(response.content.decode(response.charset))

            for label in expected_labels:
                # Regex used here as Module Bays have "Required device" rather than just "Device"
                pattern = rf"<label[^>]*>[^<]*{label}[^<]*</label>"
                self.assertRegex(response_body, re.compile(pattern, flags=re.IGNORECASE))
