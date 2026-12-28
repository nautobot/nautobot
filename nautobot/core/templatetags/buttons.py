import json

from django import template
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.models import CharField
from django.template import TemplateDoesNotExist
from django.template.loader import select_template
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join

from nautobot.core.templatetags.helpers import bettertitle
from nautobot.core.templatetags.perms import can_add, can_change, can_delete
from nautobot.core.utils import lookup
from nautobot.core.utils.requests import convert_querydict_to_dict
from nautobot.core.views import utils as views_utils
from nautobot.extras import models as extras_models
from nautobot.extras.registry import registry

register = template.Library()


#
# Instance buttons
#


@register.simple_tag()
def action_url(instance, action):
    """
    URL to the <action> view for the instance.

    Helper to `edit_button`, `delete_button` and `consolidated_detail_view_action_buttons` tags,
    but can be used separately if needed.

    Args:
        instance (BaseModel): Model record.
        action (str): Action (add/edit/delete) to link to.
    """
    viewname = lookup.get_route_for_model(instance, action)
    if action == "add":
        try:
            return reverse(viewname)
        except NoReverseMatch:
            return None

    # We try different lookups to get a valid reverse url
    lookup_keys = ["pk", "slug", "key"]

    for lookup_key in lookup_keys:
        if hasattr(instance, lookup_key):
            kwargs = {lookup_key: getattr(instance, lookup_key)}
            try:
                return reverse(viewname, kwargs=kwargs)
            except NoReverseMatch:
                continue

    return None


@register.inclusion_tag("buttons/clone.html")
def clone_button(instance):
    url = action_url(instance, "add")
    if not url:
        return {"url": None}

    # Populate cloned field values
    param_string = views_utils.prepare_cloned_fields(instance)
    if param_string:
        url = f"{url}?{param_string}"

    return {
        "url": url,
    }


@register.inclusion_tag("buttons/edit.html")
def edit_button(instance, use_pk=False, key="slug"):
    """
    Render a button to edit a model instance.

    Args:
        instance (BaseModel): Model record.
        use_pk (bool): Used for backwards compatibility, no-op in this function.
        key (str): Used for backwards compatibility, no-op in this function.
    """
    return {"url": action_url(instance, "edit")}


@register.inclusion_tag("buttons/delete.html")
def delete_button(instance, use_pk=False, key="slug"):
    """
    Render a button to delete a model instance.

    Args:
        instance (BaseModel): Model record.
        use_pk (bool): Used for backwards compatibility, no-op in this function.
        key (str): Used for backwards compatibility, no-op in this function.
    """
    return {"url": action_url(instance, "delete")}


#
# Copy button
#


@register.inclusion_tag("buttons/copy.html")
def copy_button(target=None, text=None, label="Copy", size=None, css_class=None):
    """Render a reusable hover "copy to clipboard" button.

    Renders the standard Nautobot hover-copy button markup (see the v2->v3 migration guide,
    "Hover Copy Buttons"). The button is hidden until its immediate parent is hovered and copies
    to the clipboard via ClipboardJS, which is initialized globally in `nautobot.js`.

    Provide exactly one of `target` or `text`:

    Args:
        target (str, optional): CSS selector (e.g. `"#my_value_id"`) of the element whose text content
            should be copied. Maps to ClipboardJS's `data-clipboard-target`.
        text (str, optional): A literal string to copy. Maps to ClipboardJS's `data-clipboard-text`.
        label (str, optional): Accessible label / tooltip text for the button. Defaults to "Copy".
        size (str, optional): Bootstrap-style size suffix (e.g. `"sm"`, `"xs"`) applied as `btn-{size}`.
        css_class (str, optional): Additional CSS class(es) to append to the button.
    """
    return {
        "target": target,
        "text": text,
        "label": label,
        "size": size,
        "css_class": css_class,
    }


#
# List buttons
#


@register.inclusion_tag("buttons/add.html")
def add_button(url, verbose_name=None, list_element=False):
    """Display an Add Button/List Element on the page.

    This allows an Add Button to either be displayed on a page or within a Button Group.
    Args:
        url (str): URL for the object's create page.
        verbose_name (str, optional): Append the verbose_name to the button text.
        list_element (bool, optional): Render as a <li> element instead of a button. Defaults to False.
    """
    try:
        url = reverse(url)
    except NoReverseMatch:
        return {"add_url": None, "list_element": list_element, "verbose_name": verbose_name}

    return {
        "add_url": url,
        "list_element": list_element,
        "verbose_name": verbose_name,
    }


@register.inclusion_tag("buttons/import.html")
def import_button(url):  # 3.0 TODO: remove, unused
    """Deprecated - use job_import_button instead."""
    return {
        "import_url": url,
    }


@register.simple_tag
def job_import_url(content_type):
    """
    URL to the run view for the Import Objects system job, prefilled with the given content-type.

    For templates that link to the full-page import form; `job_import_button` instead opens that same job's
    form in a modal.
    """
    try:
        import_url = reverse("extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ImportObjects"})
        import_url += f"?content_type={content_type.id}"
    except NoReverseMatch:
        import_url = None
    return import_url


def render_tag_attrs(attrs_dict):
    """Converts tag attributes from a dictionary to a string format suitable for HTML rendering."""
    return format_html_join(" ", '{}="{}"', list(attrs_dict.items()))


LEGACY_BULK_ACTION_NAMES = {"core.bulk_delete_objects": "_delete", "core.bulk_edit_objects": "_edit"}
JOB_INPUTS_NEVER_SHOWN = ("pk_list", "form_data")
JOB_INPUTS_IGNORED_WHEN_SOME_SELECTED = ("delete_all", "edit_all", "saved_view_id")
PAGE_SOURCED_JOB_INPUTS = {
    "pk_list": "window.nb.checkbox.getSelectedPks()",
    "delete_all": "window.nb.checkbox.areAllSelected()",
    "edit_all": "window.nb.checkbox.areAllSelected()",
}


def _has_custom_bulk_update_template(model):
    """Whether this model ships its own full-page bulk edit template, which the generic modal cannot render."""
    try:
        select_template([f"{model._meta.app_label}/{model._meta.model_name}_bulk_update.html"])
    except TemplateDoesNotExist:
        return False
    return True


def _disabled_trigger_attrs(button_id, title):
    attrs = {
        "disabled": "true",
        # Store permanent disabled state in a separate attribute, otherwise the `#select_all` handler could enable it.
        "data-nb-keep-disabled": "true",
        "title": title,
    }
    if button_id in LEGACY_BULK_ACTION_NAMES:
        attrs["name"] = LEGACY_BULK_ACTION_NAMES[button_id]
    return attrs


def bulk_action_trigger_attrs(context, model, button_id):
    """Build the attributes that open a bulk action job modal for the current selection.

    The `fixed_fields` of the registered button list the inputs that the Job takes. The browser computes
    the inputs that describe the selection (`pk_list`, `delete_all`, `edit_all`) when the user clicks the
    button. This function computes the inputs that describe the list view (`content_type`,
    `filter_query_params`, `saved_view_id`). Inputs that the Job ignores for the current selection are
    left out of the form and out of the request.
    """
    button = registry["job_modal_buttons"].get(button_id)
    request = context["request"]
    if button is None:
        return _disabled_trigger_attrs(button_id, "This action is not available.")
    saved_view_id = request.GET.get("saved_view", "")
    trigger = button.build_trigger_context(
        user=context["user"],
        extra_hx_vals={
            "content_type": str(ContentType.objects.get_for_model(model).pk),
            "filter_query_params": json.dumps(convert_querydict_to_dict(request.GET)),
            "saved_view_id": saved_view_id,
        },
    )
    if trigger["disabled"]:
        return _disabled_trigger_attrs(button_id, trigger["disabled_title"])

    hx_vals_entries = ["..." + json.dumps(trigger["hx_vals"])]
    for field, js_expression in PAGE_SOURCED_JOB_INPUTS.items():
        if field in button.fixed_fields:
            hx_vals_entries.append(f"{field}: {js_expression}")

    # There are two ways to exclude fields from job modal forms - either as hidden, with the field visually hidden from
    # the form but its value still included in `hx-vals` and submitted, or by completely omitting them, hence not only
    # hiding them, but not including in the submit request at all. The other two branches are "some", when
    # only selected PKs apply, and "all", when all items matching filter query params and/or saved view apply.
    never_shown = [field for field in button.fixed_fields if field in JOB_INPUTS_NEVER_SHOWN]
    hidden_when_some = list(never_shown)
    omitted_when_all = list(never_shown)
    omitted_when_some = [field for field in button.fixed_fields if field in JOB_INPUTS_IGNORED_WHEN_SOME_SELECTED]
    # When only some rows are selected, those rows are what gets deleted, so `saved_view_id` is always
    # omitted. When all are selected, the saved view decides what "all" covers, so it is kept unless
    # there is no saved view.
    if not saved_view_id and "saved_view_id" in button.fixed_fields:
        omitted_when_all.append("saved_view_id")
    if not request.GET and "filter_query_params" in button.fixed_fields:
        omitted_when_all.append("filter_query_params")
        omitted_when_some.append("filter_query_params")
    elif "filter_query_params" in button.fixed_fields:
        hidden_when_some.append("filter_query_params")
    hx_vals_entries.append(f"hidden_fields: window.nb.checkbox.areAllSelected() ? [] : {json.dumps(hidden_when_some)}")
    hx_vals_entries.append(
        f"omitted_fields: window.nb.checkbox.areAllSelected() "
        f"? {json.dumps(omitted_when_all)} : {json.dumps(omitted_when_some)}"
    )

    attrs = {
        "data-bs-toggle": "modal",
        "data-bs-target": "#nautobot-generic-modal",
        "hx-post": trigger["url"],
        "hx-target": "#modal-content-container",
        "hx-swap": "innerHTML",
        "hx-vals": "javascript:{" + ", ".join(hx_vals_entries) + "}",
    }
    if button_id in LEGACY_BULK_ACTION_NAMES:
        attrs["name"] = LEGACY_BULK_ACTION_NAMES[button_id]
    return attrs


@register.simple_tag(takes_context=True)
def bulk_action_trigger(context, model, button_id):
    """Render the attributes that open a bulk action job modal, for use on a button in a template."""
    return render_tag_attrs(bulk_action_trigger_attrs(context, model, button_id))


@register.inclusion_tag("buttons/consolidated_bulk_action_buttons.html", takes_context=True)
def consolidate_bulk_action_buttons(context):
    """
    Generates a list of action buttons for bulk operations (edit, rename, disconnect, update group assignment, delete) based on the
    model capabilities and user permissions.

    Context must include the following keys:
        request (HttpRequest): The HTTP request object.
        model (Model): The model class for the list view.
        user (User): The current user.
        bulk_edit_url (str): The URL for the bulk edit action.
        bulk_delete_url (str): The URL for the bulk delete action.
        bulk_rename_url (str, optional): The URL for the bulk rename action.
        bulk_disconnect_url (str, optional): The URL for the bulk disconnect action (cabled-component models only).
        permissions (dict): A dictionary of specific permissions for the view.
    """

    model = context["model"]
    query_string = ""
    if hasattr(context["request"], "GET") and context["request"].GET:
        query_string = "?" + context["request"].GET.urlencode()

    # 1. Build ordered list of button descriptors — dropup renders bottom-to-top,
    #    so list order is: edit (primary), delete (furthest from Edit), non-destructive, rename (closest to Edit)
    button_defs = []

    if context["bulk_edit_url"] and context["permissions"]["change"]:
        if _has_custom_bulk_update_template(model):
            edit_attrs = {"type": "submit", "formaction": reverse(context["bulk_edit_url"]) + query_string}
        else:
            edit_attrs = {**bulk_action_trigger_attrs(context, model, "core.bulk_edit_objects"), "type": "button"}
        button_defs.append(
            {
                "label": "Edit Selected",
                "icon": "mdi mdi-pencil",
                "btn_class": "btn btn-sm btn-warning",
                "attrs": edit_attrs,
                "primary": True,
            }
        )

    if context["bulk_delete_url"] and context["permissions"]["delete"]:
        button_defs.append(
            {
                "label": "Delete Selected",
                "icon": "mdi mdi-trash-can-outline",
                "btn_class": "btn btn-sm btn-danger",
                "dropdown_class": "dropdown-item text-danger",
                "attrs": {**bulk_action_trigger_attrs(context, model, "core.bulk_delete_objects"), "type": "button"},
                "divider_after": True,
            }
        )

    if context.get("bulk_disconnect_url") and context["permissions"]["change"]:
        button_defs.append(
            {
                "label": "Disconnect Selected",
                "icon": "mdi mdi-ethernet-cable-off",
                "btn_class": "btn btn-sm btn-danger",
                "dropdown_class": "dropdown-item",
                "attrs": {
                    "type": "submit",
                    "name": "_disconnect",
                    "formaction": reverse(context["bulk_disconnect_url"]) + query_string,
                },
            }
        )

    if getattr(model, "is_dynamic_group_associable_model", False) and context["user"].has_perms(
        ["extras.add_staticgroupassociation"]
    ):
        button_defs.append(
            {
                "label": "Update Group Assignment",
                "icon": "mdi mdi-group",
                "btn_class": "btn btn-sm btn-primary",
                "dropdown_class": "dropdown-item",
                "dropdown_icon": "mdi mdi-group text-secondary",
                "attrs": {
                    "type": "button",
                    "id": "update_dynamic_groups_for_selected",
                    "data-bs-toggle": "modal",
                    "data-bs-target": "#dynamic_group_assignment_modal",
                    "data-objects": "selected",
                },
            }
        )

    has_name_field = False
    if model:
        try:
            field = model._meta.get_field("name")
            has_name_field = isinstance(field, CharField) and field.editable
        except FieldDoesNotExist:
            pass
    if context.get("bulk_rename_url") and context["permissions"]["change"] and has_name_field:
        button_defs.append(
            {
                "label": "Rename Selected",
                "icon": "mdi mdi-rename",
                "btn_class": "btn btn-sm btn-warning",
                "dropdown_class": "dropdown-item",
                "attrs": {"type": "submit", "formaction": reverse(context["bulk_rename_url"]) + query_string},
            }
        )

    if not button_defs:
        return {"bulk_action_buttons": []}

    # 2. Render — single button standalone, multiple as dropdown
    is_dropdown = len(button_defs) > 1
    has_primary = button_defs[0].get("primary", False)

    button_fragment = """
        <button {attrs}>
            <span class="{icon}" aria-hidden="true"></span> {label}
        </button>
    """
    buttons = []

    for index, btn in enumerate(button_defs):
        is_primary = btn.get("primary", False)

        if is_primary:
            rendered = format_html(
                button_fragment,
                label=btn["label"],
                attrs=render_tag_attrs({"class": btn["btn_class"], **btn["attrs"]}),
                icon=btn["icon"],
            )
            if is_dropdown:
                rendered += format_html(
                    """
                    <button type="button" data-bs-toggle="dropdown" class="{} dropdown-toggle" aria-haspopup="true">
                        <span class="visually-hidden">Toggle Dropdown</span>
                        <span class="mdi mdi-chevron-down"></span>
                    </button>
                    """,
                    btn["btn_class"],
                )
        elif is_dropdown:
            css_class = btn.get("dropdown_class", btn["btn_class"])
            icon = btn.get("dropdown_icon", btn["icon"])
            rendered = format_html(
                "<li>{}</li>",
                format_html(
                    button_fragment,
                    label=btn["label"],
                    attrs=render_tag_attrs({"class": css_class, **btn["attrs"]}),
                    icon=icon,
                ),
            )
        else:
            rendered = format_html(
                button_fragment,
                label=btn["label"],
                attrs=render_tag_attrs({"class": btn["btn_class"], **btn["attrs"]}),
                icon=btn["icon"],
            )
        buttons.append(rendered)

        # Divider after destructive actions if non-destructive items follow
        if is_dropdown and btn.get("divider_after") and index < len(button_defs) - 1:
            buttons.append(format_html('<li class="dropdown-divider"></li>'))

    # If dropdown but no primary button, prepend a generic "Bulk Actions" toggle
    if is_dropdown and not has_primary:
        buttons.insert(
            0,
            format_html(
                """
                <button type="button" class="btn btn-sm btn-primary dropdown-toggle" data-bs-toggle="dropdown" aria-haspopup="true">
                    Bulk Actions
                    <span class="mdi mdi-chevron-down" aria-hidden="true"></span>
                </button>
                """
            ),
        )

    return {"bulk_action_buttons": buttons}


@register.inclusion_tag("buttons/consolidated_detail_view_action_buttons.html", takes_context=True)
def consolidate_detail_view_action_buttons(context):
    """
    Generates a list of action buttons for detail view operations (edit, clone, delete) based on the
    model capabilities and user permissions.

    Context must include the following keys:
        request (HttpRequest): The HTTP request object.
        object (Model): The object in the detail view.
        user (User): The current user.
    """
    instance = context["object"]
    detail_view_action_buttons = []
    object_edit_url = action_url(instance, "edit")
    object_delete_url = action_url(instance, "delete")
    object_clone_url = action_url(instance, "add")

    render_edit_button = bool(object_edit_url and can_change(context["user"], instance))
    render_delete_button = bool(object_delete_url and can_delete(context["user"], instance))
    render_clone_button = bool(
        hasattr(instance, "clone_fields") and object_clone_url and can_add(context["user"], instance)
    )
    # Get extra action buttons from model-level lookup
    extra_action_buttons = lookup.get_extra_detail_view_action_buttons_for_model(instance._meta.model)

    detail_view_action_button_count = sum([render_edit_button, render_delete_button, render_clone_button])

    if detail_view_action_button_count == 0 and not extra_action_buttons:
        return {
            "detail_view_action_buttons": detail_view_action_buttons,
        }

    primary_button_fragment = """
        <a {attrs}>
            <span class="{icon}" aria-hidden="true"></span> {label}
        </a>
    """

    delete_button_fragment = """
        <a {attrs}>
            <span class="{icon}" aria-hidden="true"></span> {label}
        </a>
    """
    dropdown_button_classes = "btn btn-warning rounded-end"
    edit_button_classes = "btn btn-warning"
    delete_button_classes = "dropdown-item text-danger"
    clone_button_classes = "dropdown-item"
    clone_icon = "mdi mdi-plus-thick text-secondary"
    delete_button_fragment = f"<li>{delete_button_fragment}</li>"

    if render_edit_button:
        attrs = {
            "id": "edit-button",
            "class": edit_button_classes,
            "href": object_edit_url,
        }
        detail_view_action_buttons.append(
            format_html(
                primary_button_fragment,
                label=f"Edit {bettertitle(context['verbose_name'])}",
                attrs=render_tag_attrs(attrs),
                button_class=edit_button_classes,
                icon="mdi mdi-pencil",
            ),
        )
        if detail_view_action_button_count > 1:
            detail_view_action_buttons[0] += format_html(
                """
                <button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="{button_class}">
                    <span aria-hidden="true" class="mdi mdi-chevron-down"></span>
                    <span class="visually-hidden">More actions</span>
                 </button>
                """,
                button_class=dropdown_button_classes,
            )

    # Render a generic "Actions" dropdown button if the edit button is not present
    elif detail_view_action_button_count >= 1 or extra_action_buttons:
        detail_view_action_buttons.append(
            format_html(
                """
                <button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="{button_class}">
                    Actions <span aria-hidden="true" class="mdi mdi-chevron-down"></span>
                 </button>
                """,
                button_class=dropdown_button_classes,
            )
        )
    if render_clone_button:
        param_string = views_utils.prepare_cloned_fields(instance)
        if param_string:
            object_clone_url = f"{object_clone_url}?{param_string}"
        detail_view_action_buttons.append(
            format_html(
                delete_button_fragment,
                label=f"Clone {bettertitle(context['verbose_name'])}",
                attrs=render_tag_attrs(
                    {
                        "id": "clone-button",
                        "class": clone_button_classes,
                        "href": object_clone_url,
                    }
                ),
                icon=clone_icon,
                button_class=clone_button_classes,
            )
        )

    for extra_action_button in extra_action_buttons:
        rendered_action_button = extra_action_button.render(context)
        if not rendered_action_button:
            continue
        detail_view_action_buttons.append(rendered_action_button)

    # delete button should be rendered as a last one
    if render_delete_button:
        # Add a divider before the Delete button when there are multiple actions,
        # or when there are exactly two actions and Edit is not one of them.
        # If Edit is rendered, we do not create the Actions dropdown;
        # instead, we show a standalone Edit dropdown.
        if len(detail_view_action_buttons) >= 2 or (len(detail_view_action_buttons) == 2 and not render_edit_button):
            detail_view_action_buttons.append(format_html('<li class="dropdown-divider"></li>'))
        detail_view_action_buttons.append(
            format_html(
                delete_button_fragment,
                label=f"Delete {bettertitle(context['verbose_name'])}",
                attrs=render_tag_attrs(
                    {
                        "id": "delete-button",
                        "class": delete_button_classes,
                        "href": object_delete_url,
                    }
                ),
                icon="mdi mdi-trash-can-outline",
                button_class=delete_button_classes,
            )
        )

    return {
        "detail_view_action_buttons": detail_view_action_buttons,
    }


def job_modal_trigger_context(context, button_id, list_element, extra_hx_vals, render_form=True):
    """Build the context for `buttons/inc/job_modal_trigger.html` from a registered job-modal button.

    Delegates to `_JobModalButton.build_trigger_context()` so the run-view URL, base hx-vals, and disabled
    logic live with the button rather than being duplicated per template tag. A `trigger_url` of None means
    "nothing to render" - the button isn't registered (e.g. an app hasn't loaded yet).

    Args:
        context (dict): current Django Template context
        button_id (str): registry key of the `_JobModalButton` this trigger opens
        list_element (bool): render as a <li> dropdown item instead of a standalone button
        extra_hx_vals (dict): job-specific hx-vals to merge on top of the button's base set
        render_form (bool): False for a trigger that runs the Job straight away rather than opening its
            form, `extra_hx_vals` then having to carry everything the Job needs.
    """
    button = registry["job_modal_buttons"].get(button_id)
    if button is None:
        return {"trigger_url": None, "list_element": list_element}
    trigger = button.build_trigger_context(
        user=getattr(context.get("request"), "user", None),
        extra_hx_vals=extra_hx_vals,
        render_form=render_form,
    )
    return {
        "trigger_url": trigger["url"],
        "trigger_hx_vals": json.dumps(trigger["hx_vals"]),
        "list_element": list_element,
        "disabled": trigger["disabled"],
        "disabled_title": trigger["disabled_title"],
    }


@register.inclusion_tag("buttons/job_import.html", takes_context=True)
def job_import_button(context, content_type, list_element=False):
    """Display an Import Button/List Element on the page.

    This allows an Import Button to either be displayed on a page or within a Button Group.
    Args:
        context (dict): current Django Template context
        content_type (ContentType | None): ContentType of the model; renders nothing if None.
        list_element (bool, optional): Render as a <li> element instead of a button. Defaults to False.
    """
    # The registered ImportObjectsModalButton lets the job-result modal resolve this trigger, and sets
    # refresh_on_close_if_done so the list refreshes on close and newly imported objects appear.
    if content_type is None:
        return {"trigger_url": None, "list_element": list_element}
    return job_modal_trigger_context(
        context, "core.import_objects", list_element, {"content_type": str(content_type.pk)}, render_form=True
    )


@register.simple_tag
def job_export_url():
    """
    URL to the run view for the Export Object List system job.

    For templates that link to the full-page export form; `export_button` instead opens that same job's
    form in a modal.
    """
    try:
        export_url = reverse(
            "extras:job_run_by_class_path", kwargs={"class_path": "nautobot.core.jobs.ExportObjectList"}
        )
    except NoReverseMatch:
        export_url = None
    return export_url


@register.inclusion_tag("buttons/export.html", takes_context=True)
def export_button(context, content_type=None, list_element=False):
    """Display an Export Button/List Element on the page.

    Args:
        context (dict): current Django Template context
        content_type (content_type, optional): Django Content Type for the model. Defaults to None.
        list_element (bool, optional): Render as a <li> element instead of a button. Defaults to False.
    """
    if content_type is None:
        return {"trigger_url": None, "list_element": list_element}

    query_string = context["request"].GET.urlencode()
    # The job's own fields (format, field selection) replace the previous per-format dropdown entries;
    # the registered ExportObjectListModalButton lets the job-result modal offer a file download once the
    # export completes.
    #
    # No field selection is seeded here. The dialog opens exporting the default columns, and its picker's "match
    # the list view" button fills in this view's columns on request -- resolved then, by the one helper
    # the Job itself uses, rather than computed on every list-view render for an export nobody may run.
    trigger = job_modal_trigger_context(
        context,
        "core.export_object_list",
        list_element,
        {"content_type": str(content_type.pk), "query_string": query_string},
    )

    # An Export Template renders its own output, so there is nothing to configure and nothing the dialog
    # could usefully ask: each one is offered as an action that exports with it there and then. Rendering
    # them costs a query per list view, which is why they are fetched here rather than kept in the dialog.
    export_templates = []
    if trigger["trigger_url"] and list_element:
        user = getattr(context.get("request"), "user", None)
        templates = extras_models.ExportTemplate.objects.filter(content_type=content_type)
        if user is not None:
            templates = templates.restrict(user, "view")
        export_templates = [
            {
                "name": export_template.name,
                "description": export_template.description,
                **job_modal_trigger_context(
                    context,
                    "core.export_object_list",
                    list_element,
                    {
                        "content_type": str(content_type.pk),
                        "query_string": query_string,
                        "export_template": str(export_template.pk),
                    },
                    render_form=False,
                ),
            }
            for export_template in templates
        ]

    return {**trigger, "export_templates": export_templates}
