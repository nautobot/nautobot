"""Classes and utilities for defining an object detail view through a NautobotUIViewSet."""

import contextlib
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import hashlib
import json
import logging
from operator import attrgetter
from typing import Callable
from urllib.parse import urlencode
import uuid

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist, ValidationError
from django.db import models
from django.db.models import CharField, JSONField, Q, URLField
from django.db.models.constants import LOOKUP_SEP
from django.db.models.fields.related import ManyToManyField
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.template import Context, TemplateDoesNotExist
from django.template.defaultfilters import date as format_date, truncatechars
from django.template.loader import render_to_string, select_template
from django.template.loader_tags import BlockNode
from django.templatetags.l10n import localize
from django.urls import NoReverseMatch, resolve, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django_tables2 import RequestConfig

from nautobot.core.choices import ButtonColorChoices
from nautobot.core.models.tree_queries import TreeModel
from nautobot.core.tables import BaseTable
from nautobot.core.templatetags.helpers import (
    badge,
    bettertitle,
    HTML_NONE,
    hyperlinked_field,
    hyperlinked_object,
    hyperlinked_object_with_color,
    placeholder,
    render_ancestor_hierarchy,
    render_boolean,
    render_content_types,
    render_json,
    render_markdown,
    slugify,
    table_config_form,
    validated_viewname,
)
from nautobot.core.ui.choices import LayoutChoices, SectionChoices
from nautobot.core.ui.echarts import EChartsBase
from nautobot.core.ui.utils import render_component_template
from nautobot.core.utils.lookup import get_filterset_for_model, get_route_for_model, get_view_for_model
from nautobot.core.utils.permissions import get_permission_for_model
from nautobot.core.views.paginator import EnhancedPaginator, get_paginate_count
from nautobot.core.views.utils import get_bulk_queryset_from_view, get_obj_from_context
from nautobot.data_validation.tables import DataComplianceTable
from nautobot.dcim.models import Rack
from nautobot.extras.choices import CustomFieldTypeChoices, JobExecutionType
from nautobot.extras.models import Job
from nautobot.extras.registry import registry
from nautobot.extras.tables import AssociatedContactsTable, DynamicGroupTable, ObjectMetadataTable
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster

logger = logging.getLogger(__name__)


class ObjectDetailContent:
    """
    Base class for UI framework definition of the contents of an Object Detail (Object Retrieve) page.

    This currently defines the tabs and their panel contents, but does NOT describe the page title, breadcrumbs, etc.

    Basic usage for a `NautobotUIViewSet` looks like:

    ```py
    from nautobot.apps.ui import ObjectDetailContent, ObjectFieldsPanel, SectionChoices


    class MyModelUIViewSet(NautobotUIViewSet):
        queryset = MyModel.objects.all()
        object_detail_content = ObjectDetailContent(
            panels=[ObjectFieldsPanel(section=SectionChoices.LEFT_HALF, weight=100, fields="__all__")],
        )
    ```

    A legacy `ObjectView` can similarly define its own `object_detail_content` attribute as well.
    """

    layout = LayoutChoices.DEFAULT
    panels = ()
    _extra_buttons = ()
    extra_tabs = ()

    def __init__(self, *, panels=None, layout=None, extra_buttons=None, extra_tabs=None):
        """
        Create an ObjectDetailContent with a "main" tab and all standard "extras" tabs (advanced, contacts, etc.).

        Args:
            panels (list): List of `Panel` instances to include in this layout by default. Standard `extras` Panels
                (custom fields, relationships, etc.) do not need to be specified as they will be automatically included.
            layout (str): One of the `LayoutChoices` values, indicating the layout of the "main" tab for this view.
            extra_buttons (list): Optional list of `Button` instances. Standard detail-view "actions" dropdown
                (clone, edit, delete) does not need to be specified as it will be automatically included.
            extra_tabs (list): Optional list of `Tab` instances. Standard `extras` Tabs (advanced, contacts,
                dynamic-groups, metadata, etc.) do not need to be specified as they will be automatically included.
        """
        if layout is not None:
            self.layout = layout
        if panels is not None:
            self.panels = panels
        if extra_buttons is not None:
            self.extra_buttons = extra_buttons
        if extra_tabs is not None:
            self.extra_tabs = extra_tabs
        tabs = [
            _ObjectDetailMainTab(
                layout=self.layout,
                panels=self.panels,
            ),
            # Inject "standard" extra tabs
            _ObjectDetailAdvancedTab(),
            _ObjectDetailContactsTab(),
            _ObjectDetailGroupsTab(),
            _ObjectDetailMetadataTab(),
            _ObjectDetailDataComplianceTab(),
        ]
        tabs.extend(self.extra_tabs)
        self.tabs = tabs

    @property
    def extra_buttons(self):
        """The extra buttons defined for this detail view, ordered by their `weight`."""
        return sorted(self._extra_buttons, key=lambda button: button.weight)

    @extra_buttons.setter
    def extra_buttons(self, value):
        self._extra_buttons = value

    @property
    def tabs(self):
        """The tabs defined for this detail view, ordered by their `weight`."""
        return sorted(self._tabs, key=lambda tab: tab.weight)

    @tabs.setter
    def tabs(self, value):
        self._tabs = value

    def components(self):
        """Iterator over all components associated with this ObjectDetailContent."""
        for tab in self.tabs:
            yield tab
            yield from tab.components()
        yield from self.extra_buttons

    def get_component_by_id(self, component_id):
        """Lookup method for retrieving a single specific Component belonging to this ObjectDetailContent."""
        for component in self.components():
            if component.component_id == component_id:
                return component
        return None


def get_overview_panel(object_detail_content, context=None):
    """Return the panel an overview is built from, or None.

    Structurally, that is the first `ObjectFieldsPanel` in the left half of the main tab. Given a context, the panel
    is returned only if its `should_render(context)` is True.
    """
    if object_detail_content is None:
        return None

    main_tab = next((tab for tab in object_detail_content.tabs if tab.tab_id == "main"), None)
    if main_tab is None:
        return None

    panel = next(
        (
            panel
            for panel in main_tab.panels_for_section(SectionChoices.LEFT_HALF)
            if isinstance(panel, ObjectFieldsPanel)
        ),
        None,
    )
    if panel is not None and context is not None and not panel.should_render(context):
        return None

    return panel


class Component:
    """Common base class for individually-renderable components (tabs, panels, buttons, etc.)."""

    required_permissions = ()
    weight = None
    component_id = None
    deferred_render = False
    placeholder_template_path = "components/htmx/component_placeholder.html"

    def __init__(self, **kwargs):
        """Initialize common Component properties.

        Keyword Args:
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
            component_id (str, optional): A unique-across-all-Components-in-a-given-ObjectDetailContent identifier.
                If not specified (typically the case), an ID will be generated by deterministically hashing
                appropriate instance/class attributes. This does mean that if for some reason you need to use
                *the exact same component kwargs* more than once in a given ObjectDetailContent, you *should* provide
                an explicit ID for at least one of the otherwise-identical Components. This also means that Components
                that are declared and used identically across different ObjectDetailContent *should* generally receive
                the same autogenerated ID.
            deferred_render (bool, optional): If set to True, this component will initially render only a placeholder,
                to be populated asynchronously by a separate HTMX request to render this component by itself.
            placeholder_template_path (str, optional): Path to a HTML template to render in the `deferred_render=True`
                case as the placeholder for this component.
        """
        for name, value in kwargs.items():
            if not hasattr(self, name):
                raise TypeError(f"invalid argument: {name}")
            setattr(self, name, value)
        if self.weight is None:
            raise TypeError("weight is required")
        if self.component_id is None:
            self.component_id = self._generate_component_id()

    def __repr__(self):
        return f"<{self.__class__.__name__} {self.component_id}>"

    def _generate_component_id(self):
        """Generate a deterministic ID based on an MD5 hash of the JSON representation of suitable attributes."""

        def filter_dict(dict_):
            filtered_dict = {}
            for key, value in dict_.items():
                if not isinstance(key, (str, int, bool)) and key is not None:
                    continue
                if key == "component_id" or (isinstance(key, str) and key.startswith("_")):
                    continue
                if isinstance(value, (str, int, bool)) or value is None:
                    filtered_dict[key] = value
                elif isinstance(value, (list, tuple)):
                    filtered_dict[key] = filter_list(value)
                elif isinstance(value, dict):
                    filtered_dict[key] = filter_dict(value)
            return filtered_dict

        def filter_list(list_):
            filtered_list = []
            for item in list_:
                if isinstance(item, (str, int, bool)) or item is None:
                    filtered_list.append(item)
                elif isinstance(item, (list, tuple)):
                    filtered_list.append(filter_list(item))
                elif isinstance(item, dict):
                    filtered_list.append(filter_dict(item))
            return filtered_list

        d = {"__class__": self.__class__.__name__}
        d.update(filter_dict(self.__class__.__dict__))
        d.update(filter_dict(self.__dict__))
        # logger.info("Filtered __dict__ -> %s", d)

        json_d = json.dumps(d, ensure_ascii=False, sort_keys=True, indent=None)
        # logger.info("JSONified -> %s", json_d)

        hexdigest = hashlib.md5(json_d.encode("utf-8")).digest().hex()  # ruff: ignore[hashlib-insecure-hash-function]
        # logger.info("Hashed %s -> %s", self, hexdigest)
        return hexdigest

    def should_render(self, context: Context):
        """
        Check whether this component should be rendered at all.

        This API is designed to provide "short-circuit" logic for skipping what otherwise might be expensive rendering.
        In general most Components may also return an empty string when actually rendered, which is typically also a
        means to specify that they do not need to be rendered, but may be more expensive to derive.

        The default implementation here checks for `self.required_permissions` if any.

        Returns:
            (bool): `True` (default) if this component should be rendered.
        """
        if self.required_permissions:
            return context["request"].user.has_perms(self.required_permissions)
        return True

    def should_render_deferred(self, context: Context):
        """Check whether this component should render a quick placeholder to be later populated via HTMX."""
        return self.deferred_render and (
            not context["request"].headers.get("HX-Request", False)
            or self.component_id != context["request"].GET.get("component_id")
        )

    def render(self, context: Context):
        """
        Render this component to HTML.

        Note that not all Components are fully or solely rendered by their `render()` method alone, for example,
        a Tab has a separate "label" that must be rendered by calling its `render_label_wrapper()` API instead.

        Returns:
            (str): HTML fragment, normally generated by a call(s) to `format_html()` or `format_html_join()`.
        """
        return ""

    def get_extra_context(self, context: Context):
        """
        Provide additional data to include in the rendering context, based on the configuration of this component.

        Returns:
            (dict): Additional context data.
        """
        return {
            "component": self,
        }


class Button(Component):
    """Base class for UI framework definition of a single button within an Object Detail (Object Retrieve) page."""

    attributes = None
    color = ButtonColorChoices.DEFAULT
    context_object_key = None
    icon = None
    javascript_template_path = None
    label = None
    link_includes_pk = True
    link_name = None
    placeholder_template_path = "components/button/button_placeholder.html"
    render_on_tab_id = ("main",)
    size = None
    template_path = "components/button/default.html"

    def __init__(self, **kwargs):
        """
        Initialize a Button component.

        Keyword Args:
            label (str): The text of this button, not including any icon.
            color (ButtonColorChoices, optional): The color (class) of this button.
            link_name (str, optional): View name to link to, for example "dcim:locationtype_retrieve".
                This link will be reversed and will automatically include the current object's PK as a parameter to the
                `reverse()` call when the button is rendered. For more complex link construction, you can subclass this
                and override the `get_link()` method.
            context_object_key (str, optional): The key in the render context that will contain the linked object.
            icon (str, optional): Material Design Icons icon, to include on the button, for example `"mdi-plus-bold"`.
            template_path (str, optional): Template to render for this button. Defaults to "components/button/default.html".
            javascript_template_path (str, optional): JavaScript template to render and include with this button.
                Does not need to include the wrapping `<script>...</script>` tags as those will be added automatically.
            attributes (dict, optional): Additional HTML attributes and their values to attach to the button.
            size (str, optional): The size of the button (e.g. `xs` or `sm`), used to apply a Bootstrap-style sizing.
            render_on_tab_id (str | list[str], optional): The tab(s) that this button should appear on. May be set to "__all__" to
                render on all tabs. Defaults to ["main"].
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.label is None:
            raise TypeError("label is required")

    def get_link(self, context: Context):
        """
        Get the hyperlink URL (if any) for this button.

        Defaults to reversing `self.link_name` with `pk: obj.pk` as a kwarg, but subclasses may override this for
        more advanced link construction.
        """
        if self.link_name and self.link_includes_pk:
            obj = get_obj_from_context(context, self.context_object_key)
            if not obj:
                logger.warning("Button %s has no object to link to", self.label)
                return None
            return reverse(self.link_name, kwargs={"pk": obj.pk})
        elif self.link_name:
            return reverse(self.link_name)
        return None

    def get_extra_context(self, context: Context):
        """Add the relevant attributes of this Button to the context."""
        return {
            **super().get_extra_context(context),
            "link": self.get_link(context),
            "label": self.label,
            "color": self.color,
            "icon": self.icon,
            "attributes": self.attributes,
            "size": self.size,
        }

    def render(self, context: Context):
        """Render this button to HTML, possibly including any associated JavaScript."""
        if not self.should_render(context):
            return ""

        if self.should_render_deferred(context):
            return render_component_template(self.placeholder_template_path, context, component=self)

        with context.update(self.get_extra_context(context)):
            button = render_component_template(self.template_path, context)
            if self.javascript_template_path:
                button += format_html(
                    "<script>{}</script>", render_component_template(self.javascript_template_path, context)
                )
        return button


class DropdownButton(Button):
    """A Button that has one or more other buttons as `children`, which it renders into a dropdown menu."""

    children: list[Button] = ()
    template_path = "components/button/dropdown.html"

    def __init__(self, **kwargs):
        """Initialize a DropdownButton component.

        Keyword Args:
            children (list[Button]): Elements of the dropdown menu associated to this DropdownButton.
            label (str): The text of this button, not including any icon.
            color (ButtonColorChoices, optional): The color (class) of this button.
            link_name (str, optional): View name to link to, for example "dcim:locationtype_retrieve".
                This link will be reversed and will automatically include the current object's PK as a parameter to the
                `reverse()` call when the button is rendered. For more complex link construction, you can subclass this
                and override the `get_link()` method.
            context_object_key (str, optional): The key in the render context that will contain the linked object.
            icon (str, optional): Material Design Icons icon, to include on the button, for example `"mdi-plus-bold"`.
            template_path (str, optional): Template to render for this button. Defaults to "components/button/dropdown.html".
            javascript_template_path (str, optional): JavaScript template to render and include with this button.
                Does not need to include the wrapping `<script>...</script>` tags as those will be added automatically.
            attributes (dict, optional): Additional HTML attributes and their values to attach to the button.
            size (str, optional): The size of the button (e.g. `xs` or `sm`), used to apply a Bootstrap-style sizing.
            render_on_tab_id (str | list[str], optional): The tab(s) that this button should appear on. May be set to "__all__" to
                render on all tabs. Defaults to ["main"].
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if not self.children:
            raise TypeError("children is required")

    def get_extra_context(self, context: Context):
        """Add the children of this DropdownButton to the other Button context."""
        return {
            **super().get_extra_context(context),
            "children": [child.get_extra_context(context) for child in self.children if child.should_render(context)],
        }


class FormButton(Button):
    form_id: str = None
    link_name: str = None
    render_on_tab_id = "__all__"
    template_path = "components/button/formbutton.html"

    def __init__(self, **kwargs):
        """
        Initialize a FormButton instance.

        Keyword Args:
            link_name (str): View name to link to, for example "dcim:locationtype_retrieve".
                This link will be reversed and will automatically include the current object's PK as a parameter to the
                `reverse()` call when the button is rendered. For more complex link construction, you can subclass this
                and override the `get_link()` method.
            form_id (str): The ID of the form to submit when this button is clicked.
            label (str): The text of this button, not including any icon.
            color (ButtonColorChoices, optional): The color (class) of this button.
            context_object_key (str, optional): The key in the render context that will contain the linked object.
            icon (str, optional): Material Design Icons icon, to include on the button, for example `"mdi-plus-bold"`.
            template_path (str, optional): Template to render for this button. Defaults to "components/button/formbutton.html".
            javascript_template_path (str, optional): JavaScript template to render and include with this button.
                Does not need to include the wrapping `<script>...</script>` tags as those will be added automatically.
            attributes (dict, optional): Additional HTML attributes and their values to attach to the button.
            size (str, optional): The size of the button (e.g. `xs` or `sm`), used to apply a Bootstrap-style sizing.
            render_on_tab_id (str | list[str], optional): The tab(s) that this button should appear on. May be set to "__all__" to
                render on all tabs. Defaults to "__all__".
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)

        if self.link_name is None:
            raise TypeError("FormButton requires a 'link_name'.")

        if self.form_id is None:
            raise TypeError("FormButton requires 'form_id'.")

    def get_extra_context(self, context: Context):
        return {
            **super().get_extra_context(context),
            "form_id": self.form_id,
        }


class PostButton(Button):
    """A Button that submits a POST request to the link URL."""

    template_path = "components/button/postbutton.html"


class ExtraDetailViewActionButton(Button):
    action: str = None
    deferred_render = False  # TODO: deferred rendering of ExtraDetailViewActionButtons is not currently implemented
    label: str | Callable = None
    permission_check: Callable = None
    template_path = "components/button/extradetailviewactionbutton.html"

    def __init__(self, **kwargs):
        """Represents an extra action button for detail views.

        Keyword Args:
            action (str): The action name (used for URL routing and button ID)
            permission_check (callable): callable to check if button should render
            label (str or callable): Optional custom label (if None, uses "Action ObjectName")
            color (ButtonColorChoices, optional): The color (class) of this button.
            link_name (str): View name to link to action, for example "extras:approvalworkflow_cancel".
                This link will be reversed and will automatically include the current object's PK as a parameter to the
                `reverse()` call when the button is rendered.
            context_object_key (str, optional): The key in the render context that will contain the linked object.
            icon (str, optional): Material Design Icons icon, to include on the button, for example `"mdi-plus-bold"`.
            template_path (str, optional): Template to render for this button. Defaults to "components/button/extradetailviewactionbutton.html".
            javascript_template_path (str, optional): JavaScript template to render and include with this button.
                Does not need to include the wrapping `<script>...</script>` tags as those will be added automatically.
            attributes (dict, optional): Additional HTML attributes and their values to attach to the button.
            size (str, optional): The size of the button (e.g. `xs` or `sm`), used to apply a Bootstrap-style sizing.
            render_on_tab_id (str | list[str], optional): The tab(s) that this button should appear on. May be set to "__all__" to
                render on all tabs. Defaults to ["main"].
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        if kwargs.get("label", None) is None:
            kwargs["label"] = self.render_label
        super().__init__(**kwargs)
        if self.action is None:
            raise TypeError("action is required")
        if self.link_name is None:
            raise TypeError("link_name is required")
        if self.permission_check is None:
            raise TypeError("permission_check is required")
        if not callable(self.permission_check):
            raise TypeError(f"permission_check must be callable, got {type(self.permission_check).__name__}")

    def should_render(self, context: Context) -> bool:
        """Check if button should be rendered based on permissions."""
        obj = get_obj_from_context(context, self.context_object_key)
        return bool(self.get_link(context) and self.permission_check(context["user"], obj))  # pylint: disable=not-callable

    def render_label(self, context: Context) -> str:
        """Generate button label."""
        return f"{bettertitle(self.action)} {bettertitle(context['verbose_name'])}"

    def render(self, context: Context):
        """Render the dropdown item button HTML."""
        if not self.should_render(context):
            return ""

        with context.update(self.get_extra_context(context)):
            button = render_component_template(self.template_path, context)

        return button

    def get_extra_context(self, context: Context):
        """Add the label of ExtraDetailViewActionButton to the other Button context."""
        return {
            **super().get_extra_context(context),
            "label": self.label(context) if callable(self.label) else self.label,  # pylint: disable=not-callable
        }


class Tab(Component):
    """Base class for UI framework definition of a single tabbed pane within an Object Detail (Object Retrieve) page."""

    content_wrapper_template_path = "components/tab/content_wrapper.html"
    deferred_render = False  # TODO: deferred rendering of Tabs is not presently implemented/supported
    label = None
    label_wrapper_template_path = "components/tab/label_wrapper.html"
    layout = LayoutChoices.DEFAULT
    panels = ()
    tab_id = None

    def __init__(self, **kwargs):
        """Initialize a Tab component.

        Keyword Args:
            tab_id (str): HTML ID for the tab content element, used to link the tab label and its content together.
            label (str): User-facing label to display for this tab.
            panels (tuple, optional): Set of `Panel` components to potentially display within this tab.
            layout (str, optional): One of the [LayoutChoices](./ui.md#nautobot.apps.ui.LayoutChoices) values, describing the layout of panels within this tab.
            label_wrapper_template_path (str, optional): Template path to use for rendering the tab label to HTML.
            content_wrapper_template_path (str, optional): Template path to use for rendering the tab contents to HTML.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.tab_id is None:
            raise TypeError("tab_id is required")
        if self.label is None:
            raise TypeError("label is required")

    def components(self):
        """Iterator over all Panels (and their contained Components, if any) associated with this Tab."""
        for panel in self.panels:
            yield panel
            if hasattr(panel, "components"):
                yield from panel.components()

    LAYOUT_TEMPLATE_PATHS = {
        LayoutChoices.TWO_OVER_ONE: "components/layout/two_over_one.html",
        LayoutChoices.ONE_OVER_TWO: "components/layout/one_over_two.html",
    }

    WEIGHT_MAIN_TAB = 100
    WEIGHT_ADVANCED_TAB = 200
    WEIGHT_CONTACTS_TAB = 300
    WEIGHT_GROUPS_TAB = 400
    WEIGHT_METADATA_TAB = 500
    WEIGHT_DATACOMPLIANCE_TAB = 600
    WEIGHT_NOTES_TAB = 700  # reserved, not yet using this framework
    WEIGHT_CHANGELOG_TAB = 800  # reserved, not yet using this framework

    def panels_for_section(self, section):
        """
        Get the subset of this tab's panels that apply to the given layout section, ordered by their `weight`.

        Args:
            section (str): One of `SectionChoices`.

        Returns:
            (list[Panel]): Sorted list of Panel instances.
        """
        return sorted((panel for panel in self.panels if panel.section == section), key=lambda panel: panel.weight)

    def render_label_wrapper(self, context: Context):
        """
        Render the tab's label (as opposed to its contents) and wrapping HTML elements.

        In most cases you should not need to override this method; override `render_label()` instead.
        """
        if not self.should_render(context):
            return ""

        return render_component_template(
            self.label_wrapper_template_path,
            context,
            tab_id=self.tab_id,
            label=self.render_label(context),
            **self.get_extra_context(context),
        )

    def render_label(self, context: Context):
        """
        Render the tab's label text in a form suitable for display to the user.

        Defaults to just returning `self.label`, but may be overridden if context-specific formatting is needed.
        """
        return self.label

    def should_render_content(self, context: Context):
        """
        Only render a main-view Tab if the active request is for the main object view rather than a separate action.
        """
        if not self.should_render(context):
            return False

        request = context["request"]
        obj = get_obj_from_context(context)
        return request.path == obj.get_absolute_url()

    def render(self, context: Context):
        """Render the tab's contents (layout and panels) to HTML."""
        # Check should_render_content first as it's generally a cheaper calculation than should_render checking perms
        if not self.should_render_content(context) or not self.should_render(context):
            return ""

        with context.update(
            {
                "tab_id": self.tab_id,
                "label": self.render_label(context),
                "include_plugin_content": self.tab_id == "main",
                "include_timestamps_and_buttons": self.tab_id == "main",
                "left_half_panels": self.panels_for_section(SectionChoices.LEFT_HALF),
                "right_half_panels": self.panels_for_section(SectionChoices.RIGHT_HALF),
                "full_width_panels": self.panels_for_section(SectionChoices.FULL_WIDTH),
                **self.get_extra_context(context),
            }
        ):
            tab_content = render_component_template(self.LAYOUT_TEMPLATE_PATHS[self.layout], context)
            return render_component_template(self.content_wrapper_template_path, context, tab_content=tab_content)


class DistinctViewTab(Tab):
    """
    A Tab that doesn't render inline on the same page, but instead links to a distinct view of its own when clicked.

    Keyword Args:
        url_name (str): The name of the URL pattern to link to, which will be reversed to generate the URL.
        related_object_attribute (str, optional): The name of the related object attribute to count for the tab label.
        hide_if_empty (bool, optional): Do not render this tab if the related_object_attribute is an empty queryset.
        tab_id (str): HTML ID for the tab content element, used to link the tab label and its content together.
        label (str): User-facing label to display for this tab.
        panels (tuple, optional): Set of `Panel` components to potentially display within this tab.
        layout (str, optional): One of the [LayoutChoices](./ui.md#nautobot.apps.ui.LayoutChoices) values, describing the layout of panels within this tab.
        label_wrapper_template_path (str, optional): Template path to use for rendering the tab label to HTML.
        content_wrapper_template_path (str, optional): Template path to use for rendering the tab contents to HTML.
        weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
            rendered "first", usually towards the top left of the page.
        required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
            The component will only be rendered if the user has these permissions.
    """

    hide_if_empty = False
    label_wrapper_template_path = "components/tab/label_wrapper_distinct_view.html"
    related_object_attribute = ""
    url_name = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.url_name is None:
            raise TypeError("url_name is required")

    def get_extra_context(self, context: Context):
        if self.url_name:
            url = reverse(self.url_name, kwargs={"pk": get_obj_from_context(context).pk})
        else:
            url = None

        return {
            **super().get_extra_context(context),
            "url": url,
        }

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False

        self.related_object_count = None
        obj = get_obj_from_context(context)
        if not self.related_object_attribute:
            pass
        elif not hasattr(obj, self.related_object_attribute):
            logger.warning(
                f"{obj} does not have a related attribute {self.related_object_attribute} to count for tab label."
            )
        else:
            try:
                self.related_object_count = getattr(obj, self.related_object_attribute).count()
            except AttributeError:
                # Not a warning log, as there are cases where this is expected.
                logger.debug(
                    f"{obj}'s attribute {self.related_object_attribute} is not a related manager to count for tab label."
                )
            if self.hide_if_empty and not self.related_object_count:
                return False
        url_match = None
        if not self.required_permissions:  # only check if permissions werent specified explicitly
            try:
                url_match = resolve(self.get_extra_context(context)["url"])
            except Exception:  # Getting extra context might not work
                url_match = None
        if url_match:
            view_func = url_match.func
            view_instance = None
            request = context["request"]
            # Check via view_class if available
            if callable(getattr(view_func, "view_class", None)):
                view_instance = view_func.view_class()
            # If nothing was found using the view class, check using @action methods
            else:
                view_instance = view_func.cls(request=request, **view_func.initkwargs)
            try:
                extra_permissions = getattr(view_instance, "get_required_permission", lambda: None)()
            except Exception:  # view_instance.get_required_permission() can fail
                extra_permissions = None
            if extra_permissions:
                if isinstance(extra_permissions, str):
                    extra_permissions = [extra_permissions]
                if not request.user.has_perms(extra_permissions):
                    return False
        return True

    def should_render_content(self, context: Context):
        """
        A DistinctViewTab should only render its content if the view in question is active.
        """
        if not self.should_render(context):
            return False

        with context.update(self.get_extra_context(context)):
            request = context["request"]
            return request.path == context["url"]

    def render_label(self, context: Context):
        if not self.related_object_attribute or not self.related_object_count:
            return super().render_label(context)

        return format_html(
            "{} {}",
            self.label,
            render_to_string("utilities/templatetags/badge.html", badge(self.related_object_count, True)),
        )


class Panel(Component):
    """Base class for defining an individual display panel within a Layout within a Tab.

    Keyword Args:
        label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
        css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
        section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
        body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
        collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
            the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
        body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
        header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
            if any, not including its label if any.
        footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
        template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
        body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
            (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
        weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
            rendered "first", usually towards the top left of the page.
        required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
            The component will only be rendered if the user has these permissions.
    """

    WEIGHT_COMMENTS_PANEL = 200
    WEIGHT_CUSTOM_FIELDS_PANEL = 300
    WEIGHT_COMPUTED_FIELDS_PANEL = 400
    WEIGHT_RELATIONSHIPS_PANEL = 500
    WEIGHT_TAGS_PANEL = 600

    body_content_template_path = None
    body_id = None
    body_wrapper_template_path = "components/panel/body_wrapper_generic.html"
    collapsed = False
    css_class = "default"
    footer_content_template_path = None
    header_extra_content_template_path = None
    label = None
    placeholder_template_path = "components/panel/panel_placeholder.html"
    section = SectionChoices.FULL_WIDTH
    template_path = "components/panel/panel.html"

    def render(self, context: Context):
        """
        Render the panel as a whole.

        Default implementation calls `render_label()`, `render_header_extra_content()`, `render_body()`,
        and `render_footer_extra_content()`, then wraps them all into the templated defined by `self.template_path`.

        Typically you'll override one or more of the aforementioned methods in a subclass, rather than replacing this
        entire method as a whole.
        """
        if not self.should_render(context):
            return ""

        if not self.body_id:
            self.body_id = self._get_body_id(context)

        if self.should_render_deferred(context):
            return render_component_template(self.placeholder_template_path, context, component=self)

        with context.update(self.get_extra_context(context)):
            return render_component_template(
                self.template_path,
                context,
                label=self.render_label(context),
                css_class=self.css_class,
                header_extra_content=self.render_header_extra_content(context),
                body=self.render_body(context),
                footer_content=self.render_footer_content(context),
                body_id=self.body_id,
                collapsed=self.collapsed,
            )

    def _get_body_id(self, context: Context):
        """Retrieve the `body_id` attribute to the rendered components, used for the collapsible panel feature."""
        if self.body_id:
            return self.body_id
        if self.label:
            return slugify(self.label)

        return self.component_id

    def render_label(self, context: Context):
        """Render the label of this panel, if any."""
        if self.label is None:
            return ""
        return self.label.upper()

    def render_header_extra_content(self, context: Context):
        """
        Render any additional (non-label) content to include in this panel's header.

        Default implementation renders the template from `self.header_extra_content_template_path` if any.
        """
        if self.header_extra_content_template_path:
            return render_component_template(self.header_extra_content_template_path, context)
        return ""

    def render_body(self, context: Context):
        """
        Render the panel body *including its HTML wrapper element(s)*.

        Default implementation calls `render_body_content()` and wraps that in the template defined at
        `self.body_wrapper_template_path`.

        Normally you won't want to override this method in a subclass, instead overriding `render_body_content()`.
        """
        return render_component_template(
            self.body_wrapper_template_path,
            context,
            body_id=self.body_id,
            body_content=self.render_body_content(context),
            collapsed=self.collapsed,
        )

    def render_body_content(self, context: Context):
        """
        Render the content to include in this panel's body.

        Default implementation renders the template from `self.body_content_template_path` if any.
        """
        if self.body_content_template_path:
            return render_component_template(self.body_content_template_path, context)
        return ""

    def render_footer_content(self, context: Context):
        """
        Render any non-default content to include in this panel's footer.

        Default implementation renders the template from `self.footer_content_template_path` if any.
        """
        if self.footer_content_template_path:
            return render_component_template(self.footer_content_template_path, context)
        return ""


class DataTablePanel(Panel):
    """
    A panel that renders a table generated directly from a list of dicts, without using a django_tables2 Table class.
    """

    body_content_template_path = "components/panel/body_content_data_table.html"
    body_wrapper_template_path = "components/panel/body_wrapper_table.html"
    column_headers = None
    columns = None
    context_column_headers_key = None
    context_columns_key = None
    context_data_key = None

    def __init__(self, **kwargs):
        """
        Instantiate a DataTablePanel.

        Keyword Args:
            context_data_key (str): The key in the render context that stores the data used to populate the table.
            columns (list, optional): Ordered list of data keys used to order the columns of the rendered table.
                Mutually exclusive with `context_columns_key`.
                If neither are specified, the keys of the first dict in the data will be used.
            context_columns_key (str, optional): The key in the render context that stores the columns list, if any.
                Mutually exclusive with `columns`.
                If neither are specified, the keys of the first dict in the data will be used.
            column_headers (list, optional): List of column header labels, in the same order as `columns` data.
                Mutually exclusive with `context_column_headers_key`.
            context_column_headers_key (str, optional): The key in the render context that stores the column headers.
                Mutually exclusive with `column_headers`.
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.context_data_key is None:
            raise TypeError("context_data_key is required")
        if self.columns and self.context_columns_key:
            raise ValueError("You can only specify one of `columns` or `context_columns_key`.")
        if self.column_headers and self.context_column_headers_key:
            raise ValueError("You can only specify one of `column_headers` or `context_column_headers_key`.")

    def get_columns(self, context: Context):
        if self.columns:
            return self.columns
        if self.context_columns_key:
            return context.get(self.context_columns_key)
        return list(context.get(self.context_data_key)[0].keys())

    def get_column_headers(self, context: Context):
        if self.column_headers:
            return self.column_headers
        if self.context_column_headers_key:
            return context.get(self.context_column_headers_key)
        return []

    def get_extra_context(self, context: Context):
        return {
            **super().get_extra_context(context),
            "data": context.get(self.context_data_key),
            "columns": self.get_columns(context),
            "column_headers": self.get_column_headers(context),
        }


class ConnectionPanel(Panel):
    """
    Panel rendering the cable/connection detail of a `CableTermination` (its cable, all cable peers,
    and all connected endpoints), correctly handling multi-termination ("breakout") cables.

    Renders the shared `dcim/inc/connection_body.html` fragment with `object` set to the termination,
    so the same markup is used here and in the legacy object-retrieve detail templates.
    """

    body_content_template_path = "dcim/inc/connection_body.html"

    def __init__(self, *, trace_url_name, context_object_key="object", require_location=False, **kwargs):
        """
        Instantiate a ConnectionPanel.

        Keyword Args:
            trace_url_name (str): The trace view name for this termination type
                (e.g. 'dcim:interface_trace', 'circuits:circuittermination_trace').
            context_object_key (str): The render-context key holding the termination to render.
                Defaults to "object" (the detail-view object); set to e.g. "circuit_termination_a"
                when the page object is not itself the termination.
            require_location (bool): If True, the panel is hidden when the termination has no
                `location` (matches the legacy circuit-termination behavior).
        """
        self.trace_url_name = trace_url_name
        self.context_object_key = context_object_key
        self.require_location = require_location
        kwargs.setdefault("label", "Connections")
        super().__init__(**kwargs)

    def should_render(self, context: Context):
        termination = context.get(self.context_object_key)
        if termination is None:
            return False
        if self.require_location and getattr(termination, "location", None) is None:
            return False
        return getattr(termination, "is_connectable", True)

    def render_body_content(self, context: Context):
        termination = context.get(self.context_object_key)
        return render_component_template(
            self.body_content_template_path,
            context,
            object=termination,
            trace_url_name=self.trace_url_name,
        )


class ObjectsTablePanel(Panel):
    """A panel that renders a Table of objects (typically related objects, rather than the "main" object of a view).
    Has built-in pagination support and "Add" button at bottom of the Table.

    It renders the django-tables2 classes with Nautobot additions. You can pass the instance of Table Class
    already configured in context and set the `context_table_key` or pass a Table Class to `__init__` via `table_class`.

    When `table_class` is set, you need to pass `table_filter` or `table_attribute` for fetching data purpose.

    Data fetching can be optimized by using `select_related_fields`, `prefetch_related_fields`.

    How Table is displayed can be changed by using `include_columns`, `exclude_columns`, `table_title`,
    `hide_hierarchy_ui`, `related_field_name` or `enable_bulk_actions`.

    Please check the Args list for further details.
    """

    add_button_route = "default"
    add_permissions = ()
    body_content_template_path = "components/panel/body_content_objects_table.html"
    body_wrapper_template_path = "components/panel/body_wrapper_table.html"
    context_table_key = None
    distinct = False
    enable_bulk_actions = False
    enable_related_link = True
    exclude_columns = ()
    footer_buttons = ()
    footer_content_template_path = "components/panel/footer_content_table.html"
    form_id = None
    header_extra_content_template_path = "components/panel/header_extra_content_table.html"
    hide_hierarchy_ui = False
    include_columns = ()
    include_paginator = False
    list_url_extra_params = None
    max_display_count = None
    order_by_fields = ()
    paginate = True
    prefetch_related_fields = ()
    related_field_name = None
    related_list_url_name = None
    row_overviews_visibility = BaseTable.RowOverviewsVisibility.TABLE_DEFAULT
    select_related_fields = ()
    show_table_config_button = True
    tab_id = None
    table_attribute = None
    extra_columns = None
    table_class = None
    table_filter = None
    # TODO: Is `table_title` redundant with the base Panel's `label`
    table_title = None

    def __init__(self, **kwargs):
        """Instantiate an ObjectsTable panel.

        Keyword Args:
            context_table_key (str): The key in the render context that will contain an already-populated-and-configured
                Table (`BaseTable`) instance. Mutually exclusive with `table_class`, `table_filter`, `table_attribute`.
            table_class (obj): The table class that will be instantiated and rendered e.g. CircuitTable, DeviceTable.
                Mutually exclusive with `context_table_key`.
            table_filter (str, list, optional): The filter(s) to apply to the queryset to initialize the table class.
                For example, in a LocationType detail view, for an ObjectsTablePanel of related Locations, this would
                be `location_type`, because `Location.objects.filter(location_type=obj)` gives the desired queryset.
                Mutually exclusive with `table_attribute`.
                For example, in ProviderNetwork detail view, for an ObjectsTablePanel of related Circuits, this would
                be `["circuit_termination_a__provider_network", "circuit_termination_z__provider_network"]` because
                `Circuit.objects.filter(Q(circuit_termination_a__provider_network=instance)
                | Q(circuit_termination_z__provider_network=instance))` gives the desired queryset.
            table_attribute (str, optional): The attribute of the detail view instance that contains the queryset to
                initialize the table class. e.g. `dynamic_groups`.
                Mutually exclusive with `table_filter`.
            extra_columns (list, optional): Extra columns to pass through to the table constructor.
            distinct (bool, optional): If True, apply `.distinct()` to the table queryset.
            select_related_fields (list, optional): list of fields to pass to table queryset's `select_related` method.
            prefetch_related_fields (list, optional): list of fields to pass to table queryset's `prefetch_related`
                method.
            order_by_fields (list, optional): list of fields to order the table queryset by.
            max_display_count (int, optional):  Maximum number of items to display in the table.
                If None, defaults to the `get_paginate_count()` (which is user's preference or a global setting).
            paginate (bool, optional): If False, do not attach a paginator to the table and render all rows
                (or up to `max_display_count` if provided). Defaults to True.
            show_table_config_button (bool, optional): If False, do not allow user configuration of the table.
                Defaults to True.
            row_overviews_visibility (BaseTable.RowOverviewsVisibility, optional): If `HIDE`, omit the per-row
                button that expands the row to reveal the object's overview. Defaults to `TABLE_DEFAULT`, which
                leaves the decision to the table.
            table_title (str, optional): The title to display in the panel heading for the table.
                If None, defaults to the plural verbose name of the table model.
            include_columns (list, optional): A list of field names to include in the table display.
            exclude_columns (list, optional): A list of field names to exclude from the table display.
            add_button_route (str, optional): The route used to generate the "add" button URL. Defaults to "default",
                which uses the default table's model `add` route.
            add_permissions (list, optional): A list of permissions required for the "add" button to be displayed.
                If not provided, permissions are determined by default based on the model.
            hide_hierarchy_ui (bool, optional): Don't display hierarchy-based indentation of tree models in this table
            related_field_name (str, optional): The name of the filter/form field for the related model that links back
                to the base model. Defaults to the same as `table_filter` if unset. Used to populate URLs.
            related_list_url_name (str, optional): The URL used to generate the list button URL for the related model.
                If not provided, the default table's model `list` route is used.
                This can be useful when the related model is a many-to-many relationship with a custom through table.
            enable_related_link (bool, optional): If True, the badge on the related model will be a link to the related model list view.
                When False, the badge will still show the count of the related model, but will not be a link.
            enable_bulk_actions (bool, optional): Show the pk toggle columns on the table if the user has the
                appropriate permissions.
            tab_id (str, optional): The ID of the tab this panel belongs to. Used to append to a `return_url` when
                users navigate away from the tab and redirect them back to the correct one.
            footer_buttons (list, optional): A list of Button or FormButton components to render in the panel footer.
                These buttons typically perform actions like bulk delete, edit, or custom form submission.
            form_id (str, optional): A unique ID for this table's form; used to set the `data-form-id` attribute on each `FormButton`.
            include_paginator (bool, optional): If True, renders a paginator in the panel footer.
            list_url_extra_params (dict, optional): Additional query parameters to include in the `list_route`,
                allowing customization beyond the default filter by `related_field_name`.
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.context_table_key and any(
            [
                self.table_class,
                self.table_filter,
                self.table_attribute,
                self.extra_columns,
                self.distinct,
                self.select_related_fields,
                self.prefetch_related_fields,
                self.order_by_fields,
                self.hide_hierarchy_ui,
            ]
        ):
            raise ValueError(
                "context_table_key cannot be combined with any of the args that are used to dynamically construct the "
                "table (table_class, table_filter, table_attribute, distinct, select_related_fields, "
                "prefetch_related_fields, order_by_fields, hide_hierarchy_ui)."
            )
        if not (self.context_table_key or self.table_class):
            raise ValueError("Either `context_table_key` or `table_class` must be specified.")  # pragma: no cover
        if self.table_filter and self.table_attribute:
            raise ValueError("You can only specify either `table_filter` or `table_attribute`")
        # A subclass that overrides `get_table_data_queryset()` supplies its own data source and so
        # does not require `table_filter`/`table_attribute`.
        overrides_table_data_queryset = (
            type(self).get_table_data_queryset is not ObjectsTablePanel.get_table_data_queryset
        )
        if self.table_class and not (self.table_filter or self.table_attribute or overrides_table_data_queryset):
            raise ValueError(
                "You must specify either `table_filter` or `table_attribute`, or override `get_table_data_queryset()`"
            )
        if self.table_attribute and not self.related_field_name:
            raise ValueError("You must provide a `related_field_name` when specifying `table_attribute`")

    def components(self):
        """Iterator over all contained Components, if any, associated with this Panel."""
        if self.footer_buttons:
            yield from self.footer_buttons

    def _get_tab_return_url_suffix(self, obj):
        """Return the URL suffix (relative to `obj`'s detail URL) for `self.tab_id`'s tab.

        The suffix is resolved from the matching tab's declared `url_name`, not from an assumption that
        `tab_id` matches a view action method name. Falls back to the legacy `?tab=` query format when the
        tab cannot be resolved to a distinct-view URL.
        """
        view = get_view_for_model(obj._meta.model)
        content = getattr(view, "object_detail_content", None)
        if content is not None:
            for tab in content.tabs:
                if tab.tab_id == self.tab_id and isinstance(tab, DistinctViewTab) and tab.url_name:
                    try:
                        tab_url = reverse(tab.url_name, kwargs={"pk": obj.pk})
                    except NoReverseMatch:
                        break
                    base_url = obj.get_absolute_url()
                    if tab_url.startswith(base_url):
                        return tab_url[len(base_url) :]
                    break
        return f"?tab={self.tab_id}"

    def _get_table_add_url(self, context: Context):
        """Generate the URL for the "Add" button in the table panel.

        This method determines the URL for adding a new object to the table. It checks if the user has
        the necessary permissions and creates the appropriate URL based on the specified add button route.
        """
        obj = get_obj_from_context(context)
        body_content_table_add_url = None
        request = context["request"]

        if self.related_field_name:
            related_field_name = self.related_field_name
        elif isinstance(self.table_filter, str):
            related_field_name = self.table_filter
        else:
            related_field_name = obj._meta.model_name

        return_url = context.get("return_url", obj.get_absolute_url())
        if self.tab_id:
            return_url += self._get_tab_return_url_suffix(obj)

        if self.add_button_route is not None:
            add_permissions = self.add_permissions
            if not add_permissions:
                body_content_table_class = self.table_class or context[self.context_table_key].__class__
                body_content_table_model = body_content_table_class.Meta.model
                add_permissions = [get_permission_for_model(body_content_table_model, "add")]

            if self.add_button_route == "default":
                if request.user.has_perms(add_permissions):
                    try:
                        add_route = reverse(get_route_for_model(body_content_table_model, "add"))
                        body_content_table_add_url = (
                            f"{add_route}?{related_field_name}={obj.pk}&return_url={return_url}"
                        )
                    except NoReverseMatch:
                        logger.warning("add route for `body_content_table_model` not found")
            else:
                if request.user.has_perms(add_permissions):
                    add_route = reverse(self.add_button_route)
                    body_content_table_add_url = f"{add_route}?{related_field_name}={obj.pk}&return_url={return_url}"

        return body_content_table_add_url

    def get_table_config_form_context(self, context: Context):
        """
        Get the context for the given table config form but do not actually render it yet.

        This allows for the `render_table_config_forms` templatetag to intelligently discard duplicate forms
        in the case where a single view has multiple instances of the same table (e.g. Prefix detail view).
        """
        if not self.should_render(context):
            return None
        if not self.show_table_config_button:
            return None
        context = self.get_extra_context(context)
        return table_config_form(context["body_content_table"])

    def render_table_config_form(self, context: Context):
        """Unused in core at this time, replaced by get_table_config_form_context()."""
        if not self.should_render(context):
            return ""
        if not self.show_table_config_button:
            return ""
        context = self.get_extra_context(context)
        return render_to_string(
            "utilities/templatetags/table_config_form.html", table_config_form(context["body_content_table"])
        )

    def get_table_data_queryset(self, instance, request):
        """Return the base queryset used to populate this panel's table.

        This is the queryset *before* `.restrict()`, `select_related`, `prefetch_related`, `order_by`,
        and `distinct` are applied by `get_extra_context()`. The default implementation derives it from
        `table_attribute` or `table_filter`. Override this to source the table's data differently (for
        example, from a relationship that isn't expressible as a simple `table_filter`).

        Args:
            instance (Model): The detail-view object that this panel belongs to.
            request (Request): The current request.

        Returns:
            (QuerySet): The base queryset of `self.table_class.Meta.model` objects to display.
        """
        body_content_table_model = self.table_class.Meta.model
        if self.table_attribute:
            return getattr(instance, self.table_attribute)
        if isinstance(self.table_filter, str):
            table_filters = [self.table_filter]
        elif isinstance(self.table_filter, list):
            table_filters = self.table_filter
        else:
            table_filters = []
        query = Q()
        for table_filter in table_filters:
            query = query | Q(**{table_filter: instance})
        return body_content_table_model.objects.filter(query)

    def get_extra_context(self, context: Context):
        """Add additional context for rendering the table panel.

        This method processes the table data, configures pagination, and generates URLs
        for listing and adding objects. It also handles field inclusion/exclusion and
        displays the appropriate table title if provided.
        """
        request = context["request"]
        if self.context_table_key:
            body_content_table = context.get(self.context_table_key)
            body_content_table_model = body_content_table.Meta.model
        else:
            body_content_table_class = self.table_class
            body_content_table_model = body_content_table_class.Meta.model
            instance = get_obj_from_context(context)

            body_content_table_queryset = self.get_table_data_queryset(instance, request)
            body_content_table_queryset = body_content_table_queryset.restrict(request.user, "view")
            if self.select_related_fields:
                body_content_table_queryset = body_content_table_queryset.select_related(*self.select_related_fields)
            if self.prefetch_related_fields:
                body_content_table_queryset = body_content_table_queryset.prefetch_related(
                    *self.prefetch_related_fields
                )
            if self.order_by_fields:
                body_content_table_queryset = body_content_table_queryset.order_by(*self.order_by_fields)
            if self.distinct:
                body_content_table_queryset = body_content_table_queryset.distinct()
            table_kwargs = {
                "hide_hierarchy_ui": self.hide_hierarchy_ui,
                "user": request.user,
                "configurable": self.show_table_config_button,
                "row_overviews_visibility": self.row_overviews_visibility,
            }
            if self.extra_columns is not None:
                table_kwargs["extra_columns"] = self.extra_columns
            body_content_table = body_content_table_class(body_content_table_queryset, **table_kwargs)  # pylint: disable=not-callable
            if self.tab_id and "actions" in body_content_table.columns:
                return_url_extra = self._get_tab_return_url_suffix(instance)
                body_content_table.columns["actions"].column.extra_context["return_url_extra"] = return_url_extra

        if self.exclude_columns:
            for column in body_content_table.columns:
                if column.name in self.exclude_columns:
                    body_content_table.columns.hide(column.name)

        if self.include_columns:
            for column in self.include_columns:
                if column not in body_content_table.columns.columns:
                    raise ValueError(f"You are specifying a non-existent column `{column}`")
                body_content_table.columns.show(column)

        # Enable bulk action toggle if the user has appropriate permissions
        user = request.user
        if self.enable_bulk_actions and (
            user.has_perm(get_permission_for_model(body_content_table_model, "delete"))
            or user.has_perm(get_permission_for_model(body_content_table_model, "change"))
        ):
            body_content_table.columns.show("pk")

        more_queryset_count = 0
        body_content_table.request = request
        if self.paginate:
            per_page = self.max_display_count if self.max_display_count is not None else get_paginate_count(request)
            paginate = {"paginator_class": EnhancedPaginator, "per_page": per_page}
            RequestConfig(request, paginate).configure(body_content_table)
            try:
                more_queryset_count = max(body_content_table.data.data.count() - per_page, 0)
            except TypeError:
                more_queryset_count = max(len(body_content_table.data.data) - per_page, 0)
        elif self.max_display_count is not None:
            # If not paginating but a cap is desired, slice the table's data source.
            try:
                more_queryset_count = max(body_content_table.data.data.count() - self.max_display_count, 0)
                body_content_table.data.data = body_content_table.data.data[: self.max_display_count]
            except TypeError:
                # Non-queryset iterable; fall back to list slicing
                more_queryset_count = max(len(body_content_table.data.data) - self.max_display_count, 0)
                body_content_table.data.data = list(body_content_table.data.data)[: self.max_display_count]

        obj = get_obj_from_context(context)
        body_content_table_model = body_content_table.Meta.model

        related_field_name = self.related_field_name or self.table_filter or obj._meta.model_name

        body_content_table_list_url = None
        body_content_table_add_url = self._get_table_add_url(context)
        table_title = self.table_title or body_content_table_model._meta.verbose_name_plural

        if self.enable_related_link:
            list_url = self.related_list_url_name or getattr(self.table_class, "list_url", None)
            if not list_url:
                list_url = get_route_for_model(body_content_table_model, "list")

            try:
                list_route = reverse(list_url)
            except NoReverseMatch:
                logger.warning(
                    f"Unable to determine a valid list URL for ObjectsTablePanel `{table_title}`"
                    f" related to `{body_content_table_model.__name__}` with `{list_url}`."
                    " If the related object is using a through table, consider setting the `related_list_url_name`"
                    " parameter or disabling the related link via 'enable_related_link=False'."
                )
                list_route = None

            if list_route:
                query_params = {related_field_name: obj.pk}
                if isinstance(self.list_url_extra_params, dict):
                    query_params.update(self.list_url_extra_params)
                body_content_table_list_url = f"{list_route}?{urlencode(query_params)}"

        return {
            **super().get_extra_context(context),
            "body_content_table": body_content_table,
            "body_content_table_add_url": body_content_table_add_url,
            "body_content_table_list_url": body_content_table_list_url,
            "body_content_table_verbose_name": body_content_table_model._meta.verbose_name,
            "body_content_table_verbose_name_plural": table_title,
            "footer_buttons": self.footer_buttons,
            "form_id": self.form_id,
            "more_queryset_count": more_queryset_count,
            "include_paginator": self.include_paginator,
            "show_table_config_button": self.show_table_config_button,  # unused now in core but kept for compatibility
        }


class ConnectedEndpointsPanel(ObjectsTablePanel):
    """Panel listing the connected endpoints *of a single type* reachable from a `PathEndpoint`.

    Sources its table data from the termination's `CablePaths` (one per breakout lane for a breakout
    cable), keeping only the resolved destinations whose model matches this panel's `table_class`, so
    that multi-termination ("breakout") cables show *every* connected endpoint of that type. Declare
    one panel per compatible endpoint type; each renders nothing when there are no connected endpoints
    of its type.
    """

    def __init__(self, **kwargs):
        """Instantiate a ConnectedEndpointsPanel.

        Keyword Args:
            table_class (obj): The list table for the endpoint type to display, e.g. `InterfaceTable`.

        See `ObjectsTablePanel` for additional supported keyword arguments.
        """
        # Connected endpoints have no natural "list all" route or "add" action from this context.
        kwargs.setdefault("enable_related_link", False)
        kwargs.setdefault("add_button_route", None)
        super().__init__(**kwargs)

    def _connected_endpoints_queryset(self, termination):
        """Queryset of this panel's endpoint type that are connected to `termination` via its CablePaths."""
        model = self.table_class.Meta.model
        cable_paths = getattr(termination, "cable_paths", None)
        if cable_paths is None:
            return model.objects.none()
        destination_type = ContentType.objects.get_for_model(model)
        destination_ids = cable_paths.filter(destination_type=destination_type).values_list("destination_id", flat=True)
        return model.objects.filter(pk__in=destination_ids)

    def get_table_data_queryset(self, instance, request):
        return self._connected_endpoints_queryset(instance)

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        termination = get_obj_from_context(context)
        return termination is not None and self._connected_endpoints_queryset(termination).exists()


class KeyValueTablePanel(Panel):
    """A panel that displays a two-column table of keys and values, as seen in most object detail views."""

    body_wrapper_template_path = "components/panel/body_wrapper_key_value_table.html"
    context_data_key = "data"
    data = None
    hide_if_unset = ()
    key_transforms = {}
    value_transforms = {}

    def __init__(self, **kwargs):
        """
        Instantiate a KeyValueTablePanel.

        Keyword Args:
            data (dict): The dictionary of key/value data to display in this panel.
                May be `None` if it will be derived dynamically by `get_data()` or from `context_data_key` instead.
            context_data_key (str): The render context key that will contain the data, if `data` wasn't provided.
            hide_if_unset (list, optional): Keys that should be omitted from the display entirely if they have a falsey value,
                instead of displaying the usual em-dash placeholder text.
            value_transforms (dict, optional): Dictionary of `{key: [list of transform functions]}`, used to specify custom
                rendering of specific key values without needing to implement a new subclass for this purpose.
                Many of the `templatetags.helpers` functions are suitable for this purpose; examples:

                - `[render_markdown, placeholder]` - render the given text as Markdown, or render a placeholder if blank
                - `[humanize_speed, placeholder]` - convert the given kbps value to Mbps or Gbps for display
            key_transforms (dict, optional): A mapping of original field names to custom display names to be used when rendering keys
                For example: {'content_types': 'Content Type'}.
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.data and self.context_data_key != "data":
            raise ValueError("The data and context_data_key parameters are mutually exclusive")

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        return bool(self.get_data(context))

    def get_data(self, context: Context):
        """
        Get the data for this panel, by default from `self.data` or the key `"data"` in the provided context.

        Subclasses may need to override this method if the derivation of the data is more involved.

        Returns:
            (dict): Key/value dictionary to be rendered in this panel.
        """
        return self.data or context[self.context_data_key]

    def render_key(self, key, value, context: Context):
        """
        Render the provided key in human-readable form.

        The default implementation simply replaces underscores with spaces and title-cases it with `bettertitle()`.
        """
        return bettertitle(key.replace("_", " "))

    def queryset_list_url_filter(self, key, value, context: Context):
        """
        Get a filter parameter to use when hyperlinking queryset data to an object list URL to provide filtering.

        Returns:
            (str): A URL parameter string of the form `"filter=value"`, or `""` if none is known.

        The default implementation returns `""`, which means "no appropriate filter parameter is known,
        do not hyperlink the queryset text." Subclasses may wish to override this to provide appropriate intelligence.

        Examples:
            - For a queryset of VRFs in a Location detail view for instance `aaf814ef-2ef6-463e-9440-54f6514afe0e`,
              this might return the string `"locations=aaf814ef-2ef6-463e-9440-54f6514afe0e"`, resulting in the
              hyperlinked URL `/ipam/vrfs/?locations=aaf814ef-2ef6-463e-9440-54f6514afe0e`
            - For a queryset of Devices associated to Circuit Termination `4182ce87-0f90-450e-a682-9af5992b4bb7`
              by a Relationship with key `termination_to_devices`, this might return the string
              `"cr_termination_to_devices__source=4182ce87-0f90-450e-a682-9af5992b4bb7"`, resulting in the hyperlinked
              URL `/dcim/devices/?cr_termination_to_device__source=4182ce87-0f90-450e-a682-9af5992b4bb7`
        """
        return ""

    def render_value(self, key, value, context) -> str:
        """
        Render the provided value in human-readable form.

        Returns:
            (str): String or HTML representation of the given value. May return `""` to indicate that this value
                should be skipped entirely, i.e. not displayed in the table at all.
                May return `placeholder(value)` to display a consistent placeholder representation of any unset value.

        Behavior is influenced by:

        - `self.value_transforms` - if it has an entry for the given `key`, then the given functions provided there
          will be used to render the `value`, in place of any default processing and rendering for this data type.
        - `self.hide_if_unset` - any key in this list, if having a corresponding value of `None`, will be omitted from
          the display (returning `""` instead of a placeholder).

        There is a lot of "intelligence" built in to this method to handle various data types, including:
        - Instances of `TreeModel` will display the full path from root to node (using `render_ancestor_hierarchy()`)
        - Instances of `Status`, `Role` and similar models will be represented as an appropriately-colored hyperlinked
          badge (using `hyperlinked_object_with_color()`)
        - Instances of `Tenant` will be hyperlinked and will also display their hyperlinked `TenantGroup` if any
        - Instances of other models will be hyperlinked (using `hyperlinked_object()`)
        - Model QuerySets will render the first several objects in the QuerySet (as above), and if more objects are
          present, and `self.queryset_list_url_filter()` returns an appropriate filter string, will render the link to
          the filtered list view of that model.
        - Etc.
        """
        display = value
        if key in self.value_transforms:
            for transform in self.value_transforms[key]:
                display = transform(display)

        elif value is None:
            if key in self.hide_if_unset:
                display = ""
            else:
                display = placeholder(value)

        elif isinstance(value, bool):
            return render_boolean(value)

        elif isinstance(value, TreeModel):
            display = render_ancestor_hierarchy(value)

        elif isinstance(value, models.Model):
            if hasattr(value, "color"):
                display = hyperlinked_object_with_color(value)
            elif isinstance(value, Cluster) and value.cluster_group is not None:
                display = format_html("{} / {}", hyperlinked_object(value.cluster_group), hyperlinked_object(value))
            elif isinstance(value, Rack) and value.rack_group is not None:
                display = format_html("{} / {}", hyperlinked_object(value.rack_group), hyperlinked_object(value))
            elif isinstance(value, Tenant) and value.tenant_group is not None:
                display = format_html("{} / {}", hyperlinked_object(value.tenant_group), hyperlinked_object(value))
            # TODO: render location hierarchy for Location objects
            else:
                display = hyperlinked_object(value)

        elif isinstance(value, models.QuerySet):
            if not value.exists():
                display = placeholder(None)
            else:
                # Link to the filtered list, and display up to 3 records individually as a list
                count = value.count()
                model = value.model

                # If we can find the list URL and the appropriate filter parameter for this listing, wrap the above
                # in an appropriate hyperlink:
                list_url = None
                list_url_filter = self.queryset_list_url_filter(key, value, context)
                list_url_name = validated_viewname(model, "list")
                if list_url_filter and list_url_name:
                    list_url = f"{reverse(list_url_name)}?{list_url_filter}"

                display = format_html_join(
                    ", ", "{}", ([self.render_value(key, record, context)] for record in value[:3])
                )
                if count > 3:
                    if list_url:
                        display += format_html(
                            ', and <a href="{}">{} other {}</a>',
                            list_url,
                            count - 3,
                            model._meta.verbose_name if count - 3 == 1 else model._meta.verbose_name_plural,
                        )
                    else:
                        display += format_html(
                            ", and {} other {}",
                            count - 3,
                            model._meta.verbose_name if count - 3 == 1 else model._meta.verbose_name_plural,
                        )
        else:
            display = placeholder(localize(value))

        # TODO: apply additional smart formatting such as JSON/Markdown rendering, etc.
        return display

    def render_body_content(self, context: Context):
        """Render key-value pairs as table rows, using `render_key()` and `render_value()` methods as applicable."""
        data = self.get_data(context)

        if not data:
            return format_html('<tr><td colspan="2">{}</td></tr>', placeholder(data))

        result = format_html("")
        panel_label = slugify(self.label or "")
        for key, value in data.items():
            key_display = self.render_key(key, value, context)

            if value_display := self.render_value(key, value, context):
                if value_display is HTML_NONE:
                    value_tag = value_display
                else:
                    # key might not be globally unique in a page, but is unique to a panel;
                    # Hence we add the panel label to make it globally unique to the page
                    value_id = f"{panel_label}_value_{slugify(key)}"
                    copy_button = render_to_string("buttons/copy.html", {"target": f"#{value_id}", "label": "Copy"})
                    value_tag = format_html(
                        '<span><span id="{value_id}">{value}</span>{copy_button}</span>',
                        value_id=value_id,
                        value=value_display,
                        copy_button=copy_button,
                    )
                result += format_html("<tr><td>{key}</td><td>{value}</td></tr>", key=key_display, value=value_tag)

        return result


class EChartsPanel(Panel):
    """A panel that renders ECharts charts using the supplied ECharts class."""

    body_wrapper_template_path = "components/echarts.html"
    chart_class = EChartsBase
    chart_container_id = None
    chart_height = "32rem"
    chart_kwargs = {}
    chart_width = "100%"
    required_permissions = ()

    def __init__(
        self,
        *,
        chart_class=None,
        chart_kwargs=None,
        chart_width=None,
        chart_height=None,
        chart_container_id=None,
        body_wrapper_template_path=None,
        **kwargs,
    ):
        """
        Initialize an ECharts panel.

        Keyword Args:
            chart_class (class): ECharts class, defaults to EChartsBase.
            chart_kwargs (dict): Kwargs to pass to EChartsBase constructor.
            chart_width (str, optional): CSS width for the chart container. Defaults to "100%".
            chart_height (str, optional): CSS height for the chart container. Defaults to "32rem".
            chart_container_id (str): Custom HTML ID for the chart container. If None, auto-generated.
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        # TODO: Switch to letting these fall through to Component init after https://github.com/nautobot/nautobot/pull/8533
        if chart_class is not None:
            self.chart_class = chart_class
        if chart_kwargs is not None:
            self.chart_kwargs = chart_kwargs
        if chart_width is not None:
            self.chart_width = chart_width
        if chart_height is not None:
            self.chart_height = chart_height
        if chart_container_id is not None:
            self.chart_container_id = chart_container_id
        if body_wrapper_template_path is not None:
            self.body_wrapper_template_path = body_wrapper_template_path
        self.body_id = (
            self.chart_container_id
            or f"{slugify('echart-' + self.chart_kwargs.get('header', ''))}-{uuid.uuid4().hex[:8]}"
        )
        super().__init__(body_wrapper_template_path=self.body_wrapper_template_path, body_id=self.body_id, **kwargs)

        self.chart = self.chart_class(**self.chart_kwargs)

    def get_extra_context(self, context: Context):
        """Add chart-specific context variables."""
        chart_config = self.chart.get_config(context=context)
        return {
            **super().get_extra_context(context),
            "chart": self.chart,
            "chart_config": chart_config,
            "chart_width": self.chart_width,
            "chart_height": self.chart_height,
            "chart_container_id": self.body_id,
        }


class ObjectFieldsPanel(KeyValueTablePanel):
    """A panel that renders a table of object instance attributes and their values."""

    additional_fields = ()
    context_object_key = None
    data = None
    exclude_fields = ()
    fields = "__all__"
    ignore_nonexistent_fields = False

    def __init__(self, **kwargs):
        """
        Instantiate an ObjectFieldsPanel.

        Keyword Args:
            fields (str, list): The ordered list of fields to display, or `"__all__"` to display fields automatically.
                Note that ManyToMany fields and reverse relations are **not** included in `"__all__"` at this time, nor
                are any hidden fields, nor the specially handled `id`, `created`, `last_updated` fields on most models.
                When a list is specified, it may include model `@property` attributes and nested lookups (if desired) in
                addition to concrete model fields; when using `fields="__all__"`, such additional attributes and lookups
                may be specified with the `additional_fields` parameter.
            additional_fields (list): Only relevant if `fields == "__all__"`, in which case it can specify additional
                non-default fields to include such as reverse relations, `@property` attributes, nested lookups, etc.
            exclude_fields (list): Only relevant if `fields == "__all__"`, in which case it excludes the given fields.
            context_object_key (str): The key in the render context that will contain the object to derive fields from.
            ignore_nonexistent_fields (bool): If True, `fields` is permitted to include field names that don't actually
                exist on the provided object; otherwise an exception will be raised at render time.
            label (str): If omitted, the provided object's `verbose_name` will be rendered as the label
                (see `render_label()`).
            hide_if_unset (list, optional): Keys that should be omitted from the display entirely if they have a falsey value,
                instead of displaying the usual em-dash placeholder text.
            value_transforms (dict, optional): Dictionary of `{key: [list of transform functions]}`, used to specify custom
                rendering of specific key values without needing to implement a new subclass for this purpose.
                Many of the `templatetags.helpers` functions are suitable for this purpose; examples:

                - `[render_markdown, placeholder]` - render the given text as Markdown, or render a placeholder if blank
                - `[humanize_speed, placeholder]` - convert the given kbps value to Mbps or Gbps for display
            key_transforms (dict, optional): A mapping of original field names to custom display names to be used when rendering keys
                For example: {'content_types': 'Content Type'}.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.additional_fields and self.fields != "__all__":
            raise ValueError("additional_fields may only be used in combination with fields='__all__'")
        if self.exclude_fields and self.fields != "__all__":
            raise ValueError("exclude_fields may only be used in combination with fields='__all__'")

    def render_label(self, context: Context):
        """Default to rendering the provided object's `verbose_name` if no more specific `label` was defined."""
        if self.label is None:
            return get_obj_from_context(context, self.context_object_key)._meta.verbose_name.upper()
        return super().render_label(context)

    def render_value(self, key, value, context: Context):
        obj = get_obj_from_context(context, self.context_object_key)
        # TODO: handle nested keys, e.g. device_type__device_family
        try:
            field_instance = obj._meta.get_field(key)
        except FieldDoesNotExist:
            field_instance = None

        if key in self.value_transforms:
            display = value
            for transform in self.value_transforms[key]:
                display = transform(display)
            return display

        if key == "_hierarchy":
            return render_ancestor_hierarchy(value)

        if isinstance(field_instance, URLField):
            return hyperlinked_field(value)

        if isinstance(field_instance, JSONField):
            return format_html("<pre>{}</pre>", render_json(value))

        if isinstance(field_instance, ManyToManyField):
            if field_instance.related_model == ContentType:
                return render_content_types(value)
            # TODO: this would be nice but it's probably too error-prone in general:
            # return render_m2m(
            #     value.all(),
            #     (
            #         reverse(get_route_for_model(field_instance.related_model, "list")) + "?" +
            #         obj._meta.verbose_name_plural.lower().replace(" ", "_") + "=" + str(obj.pk)
            #     ),
            #     key,
            # )

        if isinstance(field_instance, CharField) and hasattr(obj, f"get_{key}_display"):
            # For example, Secret.provider -> Secret.get_provider_display()
            # Note that we *don't* want to do this for models with a StatusField and its `get_status_display()`
            return super().render_value(key, getattr(obj, f"get_{key}_display")(), context)

        if isinstance(value, datetime):
            if timezone.is_naive(value):
                value = timezone.make_aware(value, timezone.get_default_timezone())
            return format_date(timezone.localtime(value), "DATETIME_FORMAT")

        if isinstance(value, date):
            return format_date(value, "DATE_FORMAT")

        return super().render_value(key, value, context)

    def get_data(self, context: Context):
        """
        Load data from the object provided in the render context based on the given set of `fields`.

        Returns:
            (dict): Key-value pairs corresponding to the object's fields, or `{}` if no object is present.
        """
        fields = self.fields
        instance = get_obj_from_context(context, self.context_object_key)

        if instance is None:
            return {}

        if fields == "__all__":
            # Derive the list of fields from the instance, skipping certain fields by default.
            # TODO 4.0: also skip fields in the model's `sensitive_fields`?
            fields = []
            for field in instance._meta.get_fields():
                if field.hidden or field.name.startswith("_"):
                    continue
                if field.name in ("id", "created", "last_updated", "tags", "comments"):
                    # Handled elsewhere in the detail view
                    continue
                if field.is_relation and field.one_to_many:
                    # Reverse relations should be handled by ObjectsTablePanel
                    continue
                if field.is_relation and field.many_to_many and field.related_model != ContentType:
                    # Many-to-many relations should be handled by ObjectsTablePanel, *except* for ContentTypes, where
                    # we keep the historic pattern of just rendering them as a list since there's no need for a table
                    continue
                fields.append(field.name)
            # TODO: apply a default ordering "smarter" than declaration order? Alphabetical? By field type?
            # TODO: allow model to specify an alternative field ordering?

        fields += self.additional_fields

        data = {}

        if isinstance(instance, TreeModel) and (self.fields == "__all__" or "_hierarchy" in self.fields):
            # using `_hierarchy` with the prepended `_` to try to archive a unique name, in cases where a model might have hierarchy field.
            data["_hierarchy"] = instance

        for field_name in fields:
            if field_name in self.exclude_fields:
                continue
            try:
                field_value = instance
                # Handle nested lookups, e.g. device_type__device_family
                for token in field_name.split(LOOKUP_SEP):
                    try:
                        field_value = getattr(field_value, token)
                        if field_value is None:
                            break
                    except ObjectDoesNotExist:
                        field_value = None
                        break
            except AttributeError:
                if self.ignore_nonexistent_fields:
                    continue
                raise

            data[field_name] = field_value

        # Ensuring the `name` field is displayed first, if present.
        if "name" in data:
            data = {"name": data["name"], **{k: v for k, v in data.items() if k != "name"}}

        return data

    def render_key(self, key, value, context: Context):
        """Render the `verbose_name` of the model field whose name corresponds to the given key, if applicable."""

        if key in self.key_transforms:
            return self.key_transforms[key]

        instance = get_obj_from_context(context, self.context_object_key)

        if instance is not None:
            try:
                field = instance._meta.get_field(key)
                return bettertitle(field.verbose_name)
            # Not all fields have a verbose name, ManyToOneRel for example.
            except (FieldDoesNotExist, AttributeError):
                pass

        return super().render_key(key, value, context)


class GroupedKeyValueTablePanel(KeyValueTablePanel):
    """
    A KeyValueTablePanel that displays its data within collapsible accordion groupings, such as object custom fields.

    Expects data in the form `{grouping1: {key1: value1, key2: value2, ...}, grouping2: {...}, ...}`.

    The special grouping `""` may be used to indicate top-level key/value pairs that don't belong to a group.
    """

    body_id = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.body_id is None:
            raise TypeError("body_id is required")

    def render_header_extra_content(self, context: Context):
        """Add a "Collapse All Groups" button to the header."""
        return format_html(
            """
            <button
                aria-expanded="true"
                class="btn btn-primary btn-sm float-end"
                data-nb-target="[class^=&quot;collapseme-{body_id}-&quot;]"
                data-nb-toggle="collapse-all"
                type="button"
            >
                Collapse All Groups
            </button>
            """,
            body_id=self.body_id,
        )

    def render_body_content(self, context: Context):
        """Render groups of key-value pairs to HTML."""
        data = self.get_data(context)

        if not data:
            return format_html('<tr><td colspan="2">{}</td></tr>', placeholder(data))

        result = format_html("")
        counter = 0
        for grouping, entry in data.items():
            counter += 1
            if grouping:
                result += render_component_template(
                    "components/panel/grouping_toggle.html",
                    context,
                    grouping=grouping,
                    body_id=self.body_id,
                    counter=counter,
                )
            for key, value in entry.items():
                key_display = self.render_key(key, value, context)
                value_display = self.render_value(key, value, context)
                if value_display:
                    # TODO: add a copy button on hover to all display items
                    result += format_html(
                        '<tr class="collapseme-{body_id}-{counter} collapse show nb-transition-none">'
                        "<td>{key}</td><td>{value}</td></tr>",
                        counter=counter,
                        body_id=self.body_id,
                        key=key_display,
                        value=value_display,
                    )

        return result


class BaseTextPanel(Panel):
    """A panel that renders a single value as text, Markdown, JSON, or YAML.

    Keyword Args:
        render_as (RenderOptions): One of BaseTextPanel.RenderOptions to define rendering function.
        render_placeholder (bool): Whether to render placeholder text if given value is "falsy".
        body_content_template_path (str, optional): The path of the template to use for the body content.
            Can be overridden for custom use cases.
        label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
        css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
        section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
        body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
        collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
            the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
        header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
            if any, not including its label if any.
        footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
        template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
        body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
            (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
        weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
            rendered "first", usually towards the top left of the page.
        required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
            The component will only be rendered if the user has these permissions.
    """

    class RenderOptions(Enum):
        """Options available for text panels for different type of rendering a given input.

        Attributes:
            PLAINTEXT (str): Plain text format (value: "plaintext").
            JSON (str): Dict will be dumped into JSON and pretty-formatted (value: "json").
            YAML (str): Dict will be displayed as pretty-formatted yaml (value: "yaml")
            MARKDOWN (str): Markdown format (value: "markdown").
            CODE (str): Code format. Just wraps content within <pre> tags (value: "code").
            HYPERLINKED_OBJECT (str): Attempts to render the value as a hyperlink to the related object.
        """

        PLAINTEXT = "plaintext"
        JSON = "json"
        YAML = "yaml"
        MARKDOWN = "markdown"
        CODE = "code"
        HYPERLINKED_OBJECT = "hyperlinked_object"

    body_content_template_path = "components/panel/body_content_text.html"
    render_as = RenderOptions.MARKDOWN
    render_placeholder = True

    def render_body_content(self, context: Context):
        value = self.get_value(context)

        if not value and self.render_placeholder:
            return HTML_NONE

        if self.body_content_template_path:
            return render_component_template(
                self.body_content_template_path, context, render_as=self.render_as.value, value=value
            )
        return value

    def get_value(self, context: Context):
        raise NotImplementedError


class ObjectTextPanel(BaseTextPanel):
    """
    Panel that renders text, Markdown, JSON or YAML from the given field on the given object in the context.

    Keyword Args:
        object_field (str): The name of the object field to be rendered. None by default.
        render_as (RenderOptions): One of BaseTextPanel.RenderOptions to define rendering function.
        render_placeholder (bool): Whether to render placeholder text if given value is "falsy".
        body_content_template_path (str, optional): The path of the template to use for the body content.
            Can be overridden for custom use cases.
        label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
        css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
        section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
        body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
        collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
            the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
        header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
            if any, not including its label if any.
        footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
        template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
        body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
            (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
        weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
            rendered "first", usually towards the top left of the page.
        required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
            The component will only be rendered if the user has these permissions.
    """

    object_field = None

    def get_value(self, context: Context):
        obj = get_obj_from_context(context)
        if not obj:
            return ""
        return getattr(obj, self.object_field, "")


class TextPanel(BaseTextPanel):
    """Panel that renders text, Markdown, JSON or YAML from the given value in the context.

    Keyword Args:
        context_field (str, optional): source field from context with value for `TextPanel`. Defaults to "text".
        render_as (RenderOptions): One of BaseTextPanel.RenderOptions to define rendering function.
        render_placeholder (bool): Whether to render placeholder text if given value is "falsy".
        body_content_template_path (str, optional): The path of the template to use for the body content.
            Can be overridden for custom use cases.
        label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
        css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
        section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
        body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
        collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
            the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
        header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
            if any, not including its label if any.
        footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
        template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
        body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
            (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
        weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
            rendered "first", usually towards the top left of the page.
        required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
            The component will only be rendered if the user has these permissions.
    """

    context_field = "text"

    def get_value(self, context: Context):
        return context.get(self.context_field, "")


class StatsPanel(Panel):
    body_content_template_path = "components/panel/stats_panel_body.html"
    filter_name = None
    related_models = ()

    def __init__(self, **kwargs):
        """
        Instantiate a `StatsPanel`.

        Keyword Args:
            filter_name (str): a valid query filter append to the anchor tag for each stat button. e.g. the `tenant`
                query parameter in the url `/circuits/circuits/?tenant=f4b48e9d-56fc-4090-afa5-dcbe69775b13`.
            related_models (str, optional): a list of model classes and/or tuples of (model_class, query_string).
                e.g. `[Device, Prefix, (Circuit, "circuit_terminations__location__in")]`
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.filter_name is None:
            raise TypeError("filter_name is required")

    def should_render(self, context: Context):
        """Always should render this panel as the permission is reinforced in python with .restrict(request.user, "view")"""
        return True

    def render_body_content(self, context: Context):
        """
        Transform self.related_models to a dictionary with key, value pairs as follows:
        {
            <related_object_model_class_1>: [related_object_model_class_list_url_1, related_object_count_1, related_object_title_1],
            <related_object_model_class_2>: [related_object_model_class_list_url_2, related_object_count_2, related_object_title_2],
            <related_object_model_class_3>: [related_object_model_class_list_url_3, related_object_count_3, related_object_title_3],
            ...
        }
        """
        instance = get_obj_from_context(context)
        request = context["request"]
        if isinstance(instance, TreeModel):
            self.filter_pks = instance.cacheable_descendants_pks(include_self=True, restrict_to_user=request.user)
        else:
            self.filter_pks = [instance.pk]

        if self.body_content_template_path:
            stats = {}
            if not self.related_models:
                return ""
            for related_field in self.related_models:
                if isinstance(related_field, tuple):
                    related_object_model_class, query = related_field
                else:
                    related_object_model_class, query = related_field, f"{self.filter_name}__in"
                filter_dict = {query: self.filter_pks}
                qs = related_object_model_class.objects.restrict(request.user, "view").filter(**filter_dict)
                if len(self.filter_pks) > 1:
                    qs = qs.distinct()
                related_object_count = qs.count()
                related_object_model_class_meta = related_object_model_class._meta
                related_object_list_url = validated_viewname(related_object_model_class, "list")
                related_object_title = bettertitle(related_object_model_class_meta.verbose_name_plural)
                value = [related_object_list_url, related_object_count, related_object_title]
                stats[related_object_model_class] = value
                related_object_model_filterset = get_filterset_for_model(related_object_model_class)
                if self.filter_name not in related_object_model_filterset.base_filters:
                    raise FieldDoesNotExist(
                        f"{self.filter_name} is not a valid filter field for {related_object_model_class_meta.verbose_name}"
                    )

            return render_component_template(
                self.body_content_template_path, context, stats=stats, filter_name=self.filter_name
            )
        return ""


class AsyncStatsPanel(Panel):
    api_url_name = None
    body_content_template_path = "components/panel/async_stats_panel_body.html"

    def __init__(self, **kwargs):
        """
        Instantiate an `AsyncStatsPanel`.

        This *appears* like a regular `StatsPanel`, but (to improve UI performance and UX in cases where the stats
        tabulation may be time-consuming) makes a separate AJAX call to the given `api_url_name` to retrieve the stats,
        and populates the panel client-side with the response.

        Keyword Args:
            api_url_name (str): The API URL to call, e.g. `"dcim-api:location_stats"`. This API is expected to return,
                at minimum, a list of dicts, where each child dict has keys `title`, `count`, and `ui_url`.
                Refer to `StatsSerializer` and `LocationViewSet.stats` for an example implementation.
            label (str, optional): Label to display for this panel. If an empty string, the panel will have no label.
            css_class (str, optional): Panel variant to render as, e.g. "default", "warning", "info".
            section (str, optional): One of the [`SectionChoices`](./ui.md#nautobot.apps.ui.SectionChoices) values, indicating the layout section this Panel belongs to.
            body_id (str, optional): HTML element `id` to attach to the rendered body wrapper of the panel.
            collapsed (bool, optional): If True, the panel body will be initially rendered in its collapsed state
                the user can still expand it by clicking the panel header. Defaults to False (initially expanded).
            body_content_template_path (str, optional): Template path to render the content contained *within* the panel body.
            header_extra_content_template_path (str, optional): Template path to render extra content into the panel header,
                if any, not including its label if any.
            footer_content_template_path (str, optional): Template path to render content into the panel footer, if any.
            template_path (str, optional): Template path to render the Panel as a whole. Generally you won't override this.
            body_wrapper_template_path (str, optional): Template path to render the panel body, including both its "wrapper"
                (a `div` or `table`) as well as its contents. Generally you won't override this as a user.
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        if self.api_url_name is None:
            raise TypeError("api_url_name is required")

    def should_render(self, context: Context):
        """Always render this panel."""
        return True

    def get_extra_context(self, context: Context):
        return {
            **super().get_extra_context(context),
            "api_url": reverse(self.api_url_name, kwargs={"pk": get_obj_from_context(context).pk}),
            "body_id": self.body_id,
        }


class _ObjectCustomFieldsPanel(GroupedKeyValueTablePanel):
    """A panel that renders a table of object custom fields."""

    advanced_ui = False
    body_id = ""
    label = "Custom Fields"
    section = SectionChoices.LEFT_HALF
    weight = Panel.WEIGHT_CUSTOM_FIELDS_PANEL

    def __init__(self, **kwargs):
        """Instantiate an `_ObjectCustomFieldsPanel`.

        Keyword Args:
            advanced_ui (bool): Whether this is on the "main" tab (False) or the "advanced" tab (True)
            weight (int, optional): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page. Defaults to 300.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        self.body_id = f"custom_fields_{self.advanced_ui}"

    def should_render(self, context: Context):
        """Render only if any custom fields are present."""
        obj = get_obj_from_context(context)
        if not hasattr(obj, "get_custom_field_groupings"):
            return False
        self.custom_field_data = obj.get_custom_field_groupings(advanced_ui=self.advanced_ui)
        return bool(self.custom_field_data) and super().should_render(context)

    def get_data(self, context: Context):
        """Remap the response from `get_custom_field_groupings()` to a nested dict as expected by the parent class."""
        data = {}
        for grouping, entries in self.custom_field_data.items():
            data[grouping] = {entry[0]: entry[1] for entry in entries}
        return data

    def render_key(self, key, value, context: Context):
        """Render the custom field's description as well as its label."""
        return format_html('<span title="{}">{}</span>', key.description, key)

    def render_value(self, key, value, context: Context):
        """Render a given custom field value appropriately depending on what type of custom field it is."""
        # TODO: this logic could be unified with CustomFieldColumn.render()?
        cf = key
        if cf.type == CustomFieldTypeChoices.TYPE_BOOLEAN:
            return render_boolean(value)
        elif cf.type == CustomFieldTypeChoices.TYPE_URL and value:
            return format_html('<a href="{}">{}</a>', value, truncatechars(value, 70))
        elif cf.type == CustomFieldTypeChoices.TYPE_MULTISELECT and value:
            return format_html_join(", ", "{}", ([v] for v in value))
        elif cf.type == CustomFieldTypeChoices.TYPE_MARKDOWN and value:
            return render_markdown(value)
        elif cf.type == CustomFieldTypeChoices.TYPE_JSON and value is not None:
            return format_html(
                """<p>
                    <button class="btn btn-sm btn-primary" type="button" data-bs-toggle="collapse"
                            data-bs-target="#cf_{field_key}" aria-expanded="false" aria-controls="cf_{field_key}">
                        Show/Hide
                    </button>
                </p>
                <pre class="collapse" id="cf_{field_key}">{rendered_value}</pre>""",
                field_key=cf.key,
                rendered_value=render_json(value),
            )
        elif value or value == 0:
            return format_html("{}", value)
        elif cf.required:
            return format_html('<span class="text-warning">Not defined</span>')
        return placeholder(value)


class _ObjectComputedFieldsPanel(GroupedKeyValueTablePanel):
    """A panel that renders a table of object computed field values."""

    advanced_ui = False
    body_id = ""
    label = "Computed Fields"
    section = SectionChoices.LEFT_HALF
    weight = Panel.WEIGHT_COMPUTED_FIELDS_PANEL

    def __init__(self, **kwargs):
        """Instantiate this panel.

        Keyword Args:
            advanced_ui (bool): Whether this is on the "main" tab (False) or the "advanced" tab (True)
            weight (int, optional): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page. Defaults to 400.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions.
        """
        super().__init__(**kwargs)
        self.body_id = f"computed_fields_{self.advanced_ui}"

    def should_render(self, context: Context):
        """Render only if any relevant computed fields are defined."""
        obj = get_obj_from_context(context)
        if not hasattr(obj, "get_computed_fields_grouping"):
            return False
        self.computed_fields_data = obj.get_computed_fields_grouping(advanced_ui=self.advanced_ui)
        return bool(self.computed_fields_data) and super().should_render(context)

    def get_data(self, context: Context):
        """Remap `get_computed_fields_grouping()` to the nested dict format expected by the base class."""
        data = {}
        for grouping, entries in self.computed_fields_data.items():
            data[grouping] = {entry[0]: entry[1] for entry in entries}
        return data

    def render_key(self, key, value, context: Context):
        """Render the computed field's description as well as its label."""
        return format_html('<span title="{}">{}</span>', key.description, key)

    def render_value(self, key, value, context: Context):
        """Render a given computed field value appropriately depending on what output type the computed field has."""
        # TODO: this logic could be unified with ComputedFieldColumn.render()?
        cf = key
        if cf.output_type == CustomFieldTypeChoices.TYPE_MARKDOWN and value:
            return render_markdown(value)
        return super().render_value(key, value, context)


class _ObjectRelationshipsPanel(KeyValueTablePanel):
    """A panel that renders a table of object "custom" relationships."""

    advanced_ui = False
    label = "Relationships"
    section = SectionChoices.LEFT_HALF
    weight = Panel.WEIGHT_RELATIONSHIPS_PANEL

    def should_render(self, context: Context):
        """Render only if any relevant relationships are defined."""
        obj = get_obj_from_context(context)
        if not hasattr(obj, "get_relationships_with_related_objects"):
            return False
        self.relationships_data = obj.get_relationships_with_related_objects(
            advanced_ui=self.advanced_ui, include_hidden=False
        )
        return bool(
            self.relationships_data["source"]
            or self.relationships_data["destination"]
            or self.relationships_data["peer"]
        ) and super().should_render(context)

    def get_data(self, context: Context):
        """Remap `get_relationships_with_related_objects()` to the flat dict format expected by the base class."""
        data = {}
        for side, relationships in self.relationships_data.items():
            for relationship, value in relationships.items():
                key = (relationship, side)
                data[key] = value

        return data

    def render_key(self, key, value, context: Context):
        """Render the relationship's label and key as well as the related-objects label."""
        relationship, side = key
        return format_html(
            '<span title="{} ({})">{}</span>',
            relationship.label,
            relationship.key,
            bettertitle(relationship.get_label(side)),
        )

    def queryset_list_url_filter(self, key, value, context: Context):
        """Filter the list URL based on the given relationship key and side."""
        relationship, side = key
        obj = get_obj_from_context(context)
        return f"cr_{relationship.key}__{side}={obj.pk}"


class _ObjectTagsPanel(Panel):
    """Panel displaying an object's tags as a space-separated list of color-coded tag names."""

    body_content_template_path = "components/panel/body_content_tags.html"
    label = "Tags"
    section = SectionChoices.LEFT_HALF
    weight = Panel.WEIGHT_TAGS_PANEL

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        return hasattr(get_obj_from_context(context), "tags")

    def get_extra_context(self, context: Context):
        obj = get_obj_from_context(context)
        return {
            **super().get_extra_context(context),
            "tags": obj.tags.all(),
            "list_url_name": validated_viewname(obj, "list"),
        }


class _ObjectCommentPanel(ObjectTextPanel):
    """Panel displaying an object's comments as a Markdown formatted panel."""

    label = "Comments"
    object_field = "comments"
    section = SectionChoices.LEFT_HALF
    weight = Panel.WEIGHT_COMMENTS_PANEL

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        return hasattr(get_obj_from_context(context), "comments")


class _ObjectDetailMainTab(Tab):
    """Base class for a main display tab containing an overview of object fields and similar data."""

    label = ""  # see render_label()
    panels = ()
    tab_id = "main"
    weight = Tab.WEIGHT_MAIN_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.panels = list(self.panels)
        # Inject standard panels (custom fields, relationships, tags, etc.) as appropriate
        self.panels.append(_ObjectCommentPanel())
        self.panels.append(_ObjectCustomFieldsPanel())
        self.panels.append(_ObjectComputedFieldsPanel())
        self.panels.append(_ObjectRelationshipsPanel())
        self.panels.append(_ObjectTagsPanel())

    def render_label(self, context: Context):
        """Use the `verbose_name` of the given instance's Model as the tab label by default."""
        return bettertitle(get_obj_from_context(context)._meta.verbose_name)


class _ObjectDataProvenancePanel(ObjectFieldsPanel):
    """Built-in class for a Panel displaying data provenance information on the Advanced tab."""

    fields = ("created", "last_updated", "created_by", "last_updated_by", "api_url")
    ignore_nonexistent_fields = True
    label = "Data Provenance"
    section = SectionChoices.LEFT_HALF
    weight = 150

    def get_data(self, context: Context):
        data = super().get_data(context)
        # 3.0 TODO: instead of passing these around as context variables, just call
        # `get_created_and_last_updated_usernames_for_model(context[self.context_object_key])` right here?
        data["created_by"] = context["created_by"]
        data["last_updated_by"] = context["last_updated_by"]
        with contextlib.suppress(AttributeError):
            data["api_url"] = get_obj_from_context(context, self.context_object_key).get_absolute_url(api=True)
        return data

    def render_key(self, key, value, context: Context):
        if key == "api_url":
            return "View in API Browser"
        return super().render_key(key, value, context)

    def render_value(self, key, value, context: Context):
        if key == "api_url":
            return format_html('<a href="{}" target="_blank"><span class="mdi mdi-open-in-new"></span></a>', value)
        return super().render_value(key, value, context)


class _ObjectDetailAdvancedTab(Tab):
    """Built-in class for a Tab displaying "advanced" information such as PKs and data provenance."""

    label = "Advanced"
    tab_id = "advanced"
    weight = Tab.WEIGHT_ADVANCED_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.panels:
            self.panels = (
                ObjectFieldsPanel(
                    label="Object Details",
                    section=SectionChoices.LEFT_HALF,
                    weight=100,
                    fields=["id", "natural_slug", "slug"],
                    ignore_nonexistent_fields=True,
                ),
                _ObjectDataProvenancePanel(),
                _ObjectCustomFieldsPanel(advanced_ui=True),
                _ObjectComputedFieldsPanel(advanced_ui=True),
                _ObjectRelationshipsPanel(advanced_ui=True),
            )


class _ObjectDetailContactsTab(Tab):
    """Built-in class for a Tab displaying information about contact/team associations."""

    label = "Contacts"
    tab_id = "contacts"
    weight = Tab.WEIGHT_CONTACTS_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.panels:
            self.panels = (
                ObjectsTablePanel(
                    weight=100,
                    table_class=AssociatedContactsTable,
                    table_attribute="associated_contacts",
                    related_field_name="assigned_object_id",
                    order_by_fields=["role__name"],
                    enable_bulk_actions=True,
                    max_display_count=100,  # since there isn't a separate list view for ContactAssociations!
                    # TODO: we should provide a standard reusable component template for bulk-actions in the footer
                    footer_content_template_path="components/panel/footer_contacts_table.html",
                    enable_related_link=False,
                    table_title="Contacts/Teams",
                ),
            )

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        return getattr(get_obj_from_context(context), "is_contact_associable_model", False)

    def render_label(self, context: Context):
        return format_html(
            "{} {}",
            self.label,
            render_to_string(
                "utilities/templatetags/badge.html",
                badge(get_obj_from_context(context).associated_contacts.count(), True),
            ),
        )


class _ObjectDetailDataComplianceTab(DistinctViewTab):
    """Built-in class for a Tab displaying information about data compliance."""

    label = "Data Compliance"
    tab_id = "data_compliance"
    url_name = ""
    weight = Tab.WEIGHT_DATACOMPLIANCE_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.panels:
            self.panels = (
                ObjectsTablePanel(
                    weight=100,
                    table_class=DataComplianceTable,
                    table_attribute="associated_data_compliance",
                    related_field_name="object_id",
                    table_title="Data Compliance",
                    add_button_route=None,
                    include_paginator=True,
                ),
            )

    def get_extra_context(self, context: Context):
        return {
            **super().get_extra_context(context),
            "url": get_obj_from_context(context).get_data_compliance_url(),
        }

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        obj = get_obj_from_context(context)
        if getattr(obj, "is_data_compliance_model", False):
            if obj.get_data_compliance_url() is not None:
                return obj.associated_data_compliance.exists()
            logger.warning("Missing data-compliance URL for %r", obj)
        return False


class DynamicGroupsTextPanel(BaseTextPanel):
    """Panel displaying a note about caching of dynamic groups."""

    css_class = "warning"
    label = "Dynamic Group caching"
    render_as = BaseTextPanel.RenderOptions.MARKDOWN

    def get_value(self, context):
        dg_list_url = reverse("extras:dynamicgroup_list")
        job_run_url = reverse(
            "extras:job_run_by_class_path",
            kwargs={"class_path": "nautobot.core.jobs.groups.RefreshDynamicGroupCaches"},
        )
        return (
            "Dynamic group membership is cached for performance reasons, "
            "therefore this page may not always be up-to-date.\n\n"
            "You can refresh the membership of any specific group by accessing it from the list below or from the "
            f'[Dynamic Groups list view]({dg_list_url}) and clicking the "Refresh Members" button.\n\n'
            "You can also refresh the membership of **all** groups by running the "
            f"[Refresh Dynamic Group Caches job]({job_run_url})."
        )


@dataclass
class _ObjectDetailGroupsTab(Tab):
    """Built-in class for a Tab displaying information about associated dynamic groups."""

    label = "Dynamic Groups"
    required_permissions = ("extras.view_dynamicgroup",)
    tab_id = "dynamic_groups"
    weight = Tab.WEIGHT_GROUPS_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.panels:
            self.panels = (
                DynamicGroupsTextPanel(weight=100),
                ObjectsTablePanel(
                    weight=200,
                    table_class=DynamicGroupTable,
                    table_attribute="dynamic_groups",
                    exclude_columns=["content_type"],
                    add_button_route=None,
                    related_field_name="member_id",
                ),
            )

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        obj = get_obj_from_context(context)
        return getattr(obj, "is_dynamic_group_associable_model", False) and obj.dynamic_groups.exists()

    def render_label(self, context: Context):
        return format_html(
            "{} {}",
            self.label,
            render_to_string(
                "utilities/templatetags/badge.html", badge(get_obj_from_context(context).dynamic_groups.count(), True)
            ),
        )


class _ObjectMetadataTablePanel(ObjectsTablePanel):
    """Custom table panel for ObjectMetadata that includes assigned_object_type in the add URL."""

    def _get_table_add_url(self, context: Context):
        url = super()._get_table_add_url(context)
        if url:
            obj = get_obj_from_context(context)
            content_type = ContentType.objects.get_for_model(obj)
            url += f"&assigned_object_type={content_type.pk}"
        return url


@dataclass
class _ObjectDetailMetadataTab(Tab):
    """Built-in class for a Tab displaying information about associated object metadata."""

    label = "Object Metadata"
    required_permissions = ("extras.view_objectmetadata",)
    tab_id = "object_metadata"
    weight = Tab.WEIGHT_METADATA_TAB

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.panels:
            self.panels = (
                _ObjectMetadataTablePanel(
                    weight=100,
                    table_class=ObjectMetadataTable,
                    table_attribute="associated_object_metadata",
                    order_by_fields=["metadata_type", "scoped_fields"],
                    exclude_columns=["assigned_object"],
                    related_field_name="assigned_object_id",
                    table_title="Object Metadata",
                ),
            )

    def should_render(self, context: Context):
        if not super().should_render(context):
            return False
        obj = get_obj_from_context(context)
        return getattr(obj, "is_metadata_associable_model", False)

    def render_label(self, context: Context):
        return format_html(
            "{} {}",
            self.label,
            render_to_string(
                "utilities/templatetags/badge.html",
                badge(get_obj_from_context(context).associated_object_metadata.count(), True),
            ),
        )


def resolve_attr(obj, dotted_path: str):
    """Resolve nested attributes on a Django model instance using a Django-style double underscore path (e.g. 'location__location_type__name').

    Args:
        obj: The Django model instance.
        dotted_path (str): The dotted path to the attribute using '__' for
            nested relationships or foreign keys.

    Returns:
        str | None: The value of the nested attribute, or None if any attribute in the path does not exist.
    """
    try:
        value = attrgetter(dotted_path.replace("__", "."))(obj)
        return str(value) if value is not None else None
    except (AttributeError, ObjectDoesNotExist):
        return None


class _JobModalButton(Button):
    """A Button that opens a modal dialog for running a Job. Experimental — subject to change without deprecation.

    If a `button_id` is provided, the instance is registered in `registry["job_modal_buttons"]` at init time.
    The `button_id` travels through HTMX POST data so the view can look up the instance and call
    `get_redirect_button()` to optionally render a redirect button in the third modal page's footer.

    To add a redirect button, a `button_id` must be defined, and either pass a `redirect_button_callback`
    or subclass and override `get_redirect_button()`.
    """

    class_path = None
    advanced_fields = ()
    # Fields whose values the launching context already supplies. The modal does not render these fields.
    # `advanced_fields` only moves a field into the collapsed Advanced Settings section; these fields are
    # removed from the form.
    hidden_fields = ()
    # Fields the launching context decides, and so are not the user's to change once the modal is open.
    # Only ever applied in the modal, and only to a field the trigger actually supplied a value for; the
    # Job's own form leaves them editable, that form having no launching context behind it.
    fixed_fields = ()
    initial_field_mapping = {}
    run_button_label = "Run Job Now"
    job_result_key = None
    refresh_on_close_if_done = False
    redirect_button_callback = None
    button_id = ""
    enable_scheduling = False
    # Set to `True` when the related Job should skip the check that the user has `extras.run_job`.
    skip_run_job_permission = False

    def __init__(self, **kwargs):
        """
        Initialize a _JobModalButton component.

        Keyword Args:
            class_path (str): The Python class path of the Job to run, e.g. "nautobot.core.jobs.ValidateModelData".
            label (str): The text of this button, not including any icon.
            color (ButtonColorChoices, optional): The color (class) of this button.
            advanced_fields (tuple, optional): A tuple of job fields to only render on the Advanced Settings section of the Modal.
            hidden_fields (tuple, optional): A tuple of job fields that the modal does not render. The
                form's `hx-vals` contains their values instead. Use this for inputs that the launching
                context fully determines and that the user has no reason to see. Use `advanced_fields`
                instead for a field the user must still be able to reach. Requires `button_id` to be set:
                the view keeps only the requested fields that appear in the `hidden_fields` or
                `fixed_fields` of the registered button.
            fixed_fields (tuple, optional): A tuple of job fields that the launching context decides, and
                that the modal therefore renders as disabled. Their values are carried in the form's
                `hx-vals` so that submitting still sends them, a disabled input submitting nothing.
            initial_field_mapping (dict, optional): Map object attributes (using dunder notation) to the Job form field for initial data.
                For example, `{"location": "location__name"}` would pre-populate the `location` field on the
                Job form with the value of `obj.location.name` from the object in context.
            context_object_key (str, optional): The key in the render context that will contain the linked object.
            run_button_label (str, optional): The text to display on the button that submits the Job form within the modal. Defaults to "Run Job Now".
            job_result_key (str, optional): The dictionary key used to extract specific display data from the JobResult.result field.
                If JobResult.result is a dictionary, this key determines which value is shown in the Job Result modal.
                If the result is a primitive type (string, integer, or float), this key is ignored and the full value
                is displayed directly.
            refresh_on_close_if_done (bool, optional): If True, if the modal is dismissed after the Job is run to
                completion (whether successful or not), a refresh of the page will be automatically triggered.
            button_id (str, optional): A globally unique identifier for this button instance. Used as the registry key.
                Required when using redirect_button_callback.
                Use your app name as a prefix to avoid collisions, e.g. `"my_app.take_snapshot"`.
            enable_scheduling (bool, optional): If True, renders the job schedule form inside the modal,
                allowing the job to be scheduled for future or recurring execution in addition to immediate
                execution. Requires button_id to be set, since the view resolves this setting from the
                registered component (never from request data). Jobs with `has_sensitive_variables = True`
                cannot be scheduled regardless of this flag. Defaults to `False` (immediate-only, backward
                compatible).
            redirect_button_callback (callable, optional): A callback that returns a redirect button dict for the
                modal footer after the job completes. Requires button_id to be set.
                Signature: `callback(job_result, request) -> dict`.
                The dict should have keys `url`, `label`, `color`, and optionally `extra_classes`.
                Return an empty dict to render no button.
            icon (str, optional): Material Design Icons icon, to include on the button, for example `"mdi-plus-bold"`.
            template_path (str, optional): Template to render for this button (not the modal). Defaults to "components/button/default.html".
            javascript_template_path (str, optional): JavaScript template to render and include with this button.
                Does not need to include the wrapping `<script>...</script>` tags as those will be added automatically.
            attributes (dict, optional): Additional HTML attributes and their values to attach to the button.
            size (str, optional): The size of the button (e.g. `xs` or `sm`), used to apply a Bootstrap-style sizing.
            render_on_tab_id (str | list[str], optional): The tab(s) that this button should appear on. May be set to "__all__" to
                render on all tabs. Defaults to ["main"].
            weight (int): A relative weighting of this Component relative to its peers. Typically lower weights will be
                rendered "first", usually towards the top left of the page.
            required_permissions (list, optional): Permissions such as `["dcim.add_consoleport"]`.
                The component will only be rendered if the user has these permissions, so these are also
                what the Job behind it needs in order to run and finish successfully.

            Example:
                _JobModalButton(
                    label="Validate Device Location Data",
                    weight=200,
                    class_path="myapp.jobs.ValidateLocationData",
                    initial_field_mapping={"location": "location__name"},
                    advanced_fields=("verbose", "skip_related_objects"),
                    required_permissions=["dcim.view_location"],
                    run_button_label="Run Validation",
                    button_id="my_app.take_snapshot",
                    redirect_button_callback=lambda job_result, request: {
                        "url": f"/plugins/my-app/results/?job={job_result.pk}",
                        "label": "View Results",
                        "color": "success",
                    },
                )
        """
        super().__init__(**kwargs)
        if self.class_path is None:
            raise TypeError("class_path is required")
        if self.redirect_button_callback and not self.button_id:
            raise ValueError("A globally unique button_id is required when defining a redirect_button_callback.")
        if self.enable_scheduling and not self.button_id:
            raise ValueError("A globally unique button_id is required when enable_scheduling is True.")

        if self.button_id:
            if self.button_id in registry["job_modal_buttons"]:
                raise ValueError(f"{self.button_id} must be globally unique")
            registry["job_modal_buttons"][self.button_id] = self

    def get_redirect_button(self, job_result, request, **kwargs):
        """Optionally provide a redirect button on the final page of the modal after the job has completed.

        If a `redirect_button_callback` was provided at init time, it is called. Otherwise,
        subclasses can override this method directly.

        Args:
            job_result (JobResult): The completed JobResult instance.
            request (HttpRequest): The HTMX request for the final page of the job modal.
            **kwargs: Reserved for future use.

        Returns:
            dict: A dictionary with keys `url`, `label`, `color`, and optionally `attributes`,
                or a empty dict to render no button.
        """
        if self.redirect_button_callback is not None:
            return self.redirect_button_callback(job_result, request, **kwargs)
        return {}

    def get_link(self, context):
        """Override the default `get_link()` behavior since this button opens a modal."""
        return None

    def get_run_button_label(self, request):
        """Return the text for the button that submits the Job form in the modal.

        Args:
            request (HttpRequest): The request that opens the modal. It contains the inputs that the trigger posted.

        Returns:
            (str): `self.run_button_label`, unless a subclass computes a label from the user's selection.
        """
        return self.run_button_label

    def get_required_permissions(self, request):
        """Return the permissions that the user must have to open and submit this Job modal."""
        if self.skip_run_job_permission:
            return []
        return ["extras.run_job"]

    def build_trigger_context(self, user=None, obj=None, extra_hx_vals=None, render_form=True):
        """Compute the HTMX wiring for a trigger that opens this Job's modal.

        Shared by `get_extra_context` (component-rendered buttons) and the list-view `export_button` and
        `job_import_button` template tags (hand-placed dropdown triggers), so the run-view URL, base hx-vals
        keys, and disabled logic live in one place rather than being duplicated per trigger.

        Args:
            user: The requesting user, used to gate the disabled state. `None` is treated as
                unauthenticated and skips the object-level restriction (matching the prior behavior).
            obj: The object in context, used to resolve `initial_field_mapping` values. May be `None`.
            extra_hx_vals (dict, optional): Additional hx-vals merged on top of the base set (e.g. the
                export/import `content_type`, `query_string`, `export_fields`).
            render_form (bool): Whether the trigger opens the Job's form, which is the usual case. Pass
                False for a trigger that carries every input it needs and so runs the Job straight away,
                landing on the progress-and-result page of the modal -- what a single-click action does.
                The Job is then run on a POST, so such a trigger must not be a bare link.

        Returns:
            dict: ``{"url", "hx_vals" (dict), "disabled" (bool), "disabled_title" (str)}``.
        """
        # TODO: Potentially refactor to use values from the instance using component_id instead of passing as hx_vals.
        hx_vals = {
            field_name: resolve_attr(obj, model_field) for field_name, model_field in self.initial_field_mapping.items()
        }
        if render_form:
            # Omitted rather than falsified for a direct run: the run view tests this key for truthiness,
            # where the string "False" that hx-vals would send is as true as any other.
            hx_vals["render_job_form"] = True
        else:
            hx_vals["job_form_modal"] = True
            hx_vals["_schedule_type"] = JobExecutionType.TYPE_IMMEDIATELY
        hx_vals["job_modal_button"] = self.button_id
        if not self.button_id:
            # Without a `button_id`, the button is not in the registry, so the run view cannot ask it for the label.
            # Send the label in hx-vals instead; the run view uses that value.
            hx_vals["run_button_label"] = self.run_button_label
        hx_vals["advanced_fields"] = self.advanced_fields
        hx_vals["hidden_fields"] = self.hidden_fields
        hx_vals["job_result_key"] = self.job_result_key
        hx_vals["refresh_on_close_if_done"] = self.refresh_on_close_if_done
        if extra_hx_vals:
            hx_vals.update(extra_hx_vals)

        # If the user doesn't have permission to the Job, or the Job doesn't exist, or the job is disabled,
        # the trigger is disabled.
        disabled = False
        disabled_title = ""
        try:
            jobs = Job.objects
            if user is not None and not self.skip_run_job_permission:
                jobs = jobs.restrict(user, "run")
            job = jobs.get_for_class_path(self.class_path)
            if not job.enabled:
                disabled = True
                disabled_title = "Job is not enabled."
        except Job.DoesNotExist:
            disabled = True
            disabled_title = "You do not have permission to run this Job."

        return {
            "url": reverse("extras:job_run_by_class_path", kwargs={"class_path": self.class_path}),
            "hx_vals": hx_vals,
            "disabled": disabled,
            "disabled_title": disabled_title,
        }

    def get_extra_context(self, context: Context):
        """Add necessary htmx attributes to the button."""
        obj = get_obj_from_context(context, self.context_object_key)
        base_context = super().get_extra_context(context)
        user = None
        if "request" in context and context["request"].user is not None:
            user = context["request"].user
        trigger = self.build_trigger_context(user=user, obj=obj)

        raw_attrs = base_context.get("attributes")
        attributes = {} if raw_attrs is None else raw_attrs.copy()

        attributes.update(
            {
                "data-bs-toggle": "modal",
                "data-bs-target": "#nautobot-generic-modal",
                "hx-target": "#modal-content-container",
                "hx-post": trigger["url"],
                "hx-vals": json.dumps(trigger["hx_vals"]),
                "hx-swap": "innerHTML",
            }
        )
        if trigger["disabled"]:
            attributes["disabled"] = "disabled"
            attributes["title"] = trigger["disabled_title"]
            attributes["aria-disabled"] = "true"
            attributes["tabindex"] = "-1"
        base_context["attributes"] = attributes
        return base_context


class ExportObjectListModalButton(_JobModalButton):
    """Registry entry for the list-view Export job modal.

    This button is not rendered directly (the list-view Actions dropdown hand-wires the HTMX trigger via
    the `export_button` template tag); it exists in the registry so that the job-result modal can offer a
    file-download action once the `ExportObjectList` job completes.
    """

    class_path = "nautobot.core.jobs.ExportObjectList"
    button_id = "core.export_object_list"
    enable_scheduling = False
    # `query_string` describes the launching view and is filled in from it, so it is plumbing rather than
    # something to answer. `export_template` has an action of its own per template in the same menu that
    # opens this dialog, which exports with it directly. Both stay reachable under Advanced Settings.
    advanced_fields = ("query_string", "export_template")
    # Which objects are being exported is what the list view was showing; picking a different type here
    # would export something the user never asked about. The Job's own form still offers the choice.
    fixed_fields = ("content_type",)

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Export to file")
        kwargs.setdefault("weight", 100)
        super().__init__(**kwargs)

    def get_redirect_button(self, job_result, request, **kwargs):
        """Offer a download button for the exported file once the job has succeeded."""
        from nautobot.extras.choices import JobResultStatusChoices
        from nautobot.extras.views import file_proxy_download_url

        if job_result.status != JobResultStatusChoices.STATUS_SUCCESS:
            return {}
        file_proxy = job_result.files.first()
        url = file_proxy_download_url(file_proxy)
        if not url:
            return {}
        return {
            "url": url,
            "label": f"Download {file_proxy.name}",
            "color": "success",
            # `download` only applies to a same-origin URL, which is what the database and local-filesystem
            # job-file backends produce. A remote backend (S3 and the like) hands back a URL on its own
            # origin, where the browser ignores `download` and simply follows the link -- so open that in a
            # new tab rather than navigating the page the modal is sitting on away to the file.
            "attributes": {"download": file_proxy.name, "target": "_blank", "rel": "noopener"},
        }


class ImportObjectsModalButton(_JobModalButton):
    """Registry entry for the list-view Import job modal (ImportObjects).

    Not rendered directly (the Actions dropdown hand-wires the HTMX trigger via the `job_import_button`
    template tag); it exists in the registry so the job-result modal can resolve it. The import produces
    no file, so no download button is offered — the result modal shows the created/updated/unchanged
    summary (and the list refreshes on close via the trigger's `refresh_on_close_if_done`).
    """

    class_path = "nautobot.core.jobs.ImportObjects"
    button_id = "core.import_objects"
    enable_scheduling = False
    # Refresh the list on modal close so newly created/updated objects appear.
    refresh_on_close_if_done = True
    # Which objects are being imported is what the list view was showing; picking a different type here
    # would import something the user never asked about. The Job's own form still offers the choice.
    fixed_fields = ("content_type",)

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Import from file")
        kwargs.setdefault("weight", 100)
        super().__init__(**kwargs)


class BulkDeleteObjectsModalButton(_JobModalButton):
    """Registry entry for the list-view bulk delete job modal (BulkDeleteObjects).

    Not rendered directly: the bulk actions dropdown and the select-all banner build their own
    descriptors and take the HTMX wiring from `build_trigger_context()`. Every input the Job takes
    describes the launching view rather than anything the user answers, so the modal renders the ones
    that apply as disabled and leaves out the rest.
    """

    class_path = "nautobot.core.jobs.bulk_actions.BulkDeleteObjects"
    button_id = "core.bulk_delete_objects"
    run_button_label = "Delete"
    enable_scheduling = False
    refresh_on_close_if_done = True
    advanced_fields = ("delete_all", "filter_query_params", "saved_view_id")
    fixed_fields = ("content_type", "pk_list", "delete_all", "filter_query_params", "saved_view_id")
    skip_run_job_permission = True

    def get_run_button_label(self, request):
        """Return a label that states how many objects of which type the Job would delete.

        The count uses `get_bulk_queryset_from_view()`, the same function that the Job uses to select the objects.

        Args:
            request (HttpRequest): The request that opens the modal. It contains the selection that the
                trigger posted.

        Returns:
            (str): A label that states the count and the model, or `run_button_label` when the posted
                selection cannot be resolved to a queryset. The label is only cosmetic, so a payload that
                the Job would reject returns the static label instead of raising an exception.
        """
        try:
            content_type = ContentType.objects.get(pk=request.POST["content_type"])
            queryset = get_bulk_queryset_from_view(
                user=request.user,
                content_type=content_type,
                filter_query_params=json.loads(request.POST.get("filter_query_params") or "{}"),
                pk_list=json.loads(request.POST.get("pk_list") or "[]"),
                saved_view_id=request.POST.get("saved_view_id") or None,
                action="delete",
                is_all=request.POST.get("delete_all") == "true",
            )
            count = queryset.count()
            model_meta = content_type.model_class()._meta
        except (AttributeError, KeyError, ObjectDoesNotExist, RuntimeError, TypeError, ValidationError, ValueError):
            logger.warning("Could not derive a bulk delete label from the posted selection", exc_info=True)
            return self.run_button_label
        if count == 1:
            return f"Delete this {model_meta.verbose_name}"
        return f"Delete these {count} {model_meta.verbose_name_plural}"

    def get_required_permissions(self, request):
        model = get_object_or_404(ContentType, pk=request.POST.get("content_type")).model_class()
        if model is None:
            raise Http404
        return [get_permission_for_model(model, "delete")]

    def get_modal_warning(self, request):
        """Return the warning that the bulk delete confirmation page showed for this model, if it has one."""
        try:
            content_type = ContentType.objects.get(pk=request.POST["content_type"])
            model_meta = content_type.model_class()._meta
            template = select_template([f"{model_meta.app_label}/{model_meta.model_name}_bulk_destroy.html"])
        except (AttributeError, KeyError, ObjectDoesNotExist, TemplateDoesNotExist, ValueError):
            return ""
        for node in template.template.nodelist.get_nodes_by_type(BlockNode):
            if node.name == "message_extra":
                context = Context({"obj_type_plural": model_meta.verbose_name_plural})
                with context.bind_template(template.template):
                    return node.render(context)
        return ""

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Delete Selected")
        kwargs.setdefault("weight", 100)
        super().__init__(**kwargs)


class BulkEditObjectsModalButton(_JobModalButton):
    """Registry entry for the list-view bulk edit job modal (BulkEditObjects).

    Not rendered directly: the bulk actions dropdown builds its own descriptor and takes the HTMX wiring
    from `build_trigger_context()`. The fields the user fills in come from the per-model bulk edit form
    that `BulkEditObjects.as_form()` attaches, not from the Job variables, which describe the launching
    view and are therefore fixed, hidden or omitted.
    """

    class_path = "nautobot.core.jobs.bulk_actions.BulkEditObjects"
    button_id = "core.bulk_edit_objects"
    run_button_label = "Apply"
    enable_scheduling = False
    refresh_on_close_if_done = True
    advanced_fields = ("edit_all", "filter_query_params", "saved_view_id")
    fixed_fields = ("content_type", "form_data", "pk_list", "edit_all", "filter_query_params", "saved_view_id")
    skip_run_job_permission = True

    def get_required_permissions(self, request):
        model = get_object_or_404(ContentType, pk=request.POST.get("content_type")).model_class()
        if model is None:
            raise Http404
        return [get_permission_for_model(model, "change")]

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Edit Selected")
        kwargs.setdefault("weight", 90)
        super().__init__(**kwargs)
