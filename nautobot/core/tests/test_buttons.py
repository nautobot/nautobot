from contextlib import ExitStack
import json
from unittest.mock import patch

from django.core.exceptions import FieldDoesNotExist
from django.db.models import CharField
from django.template import Context, Template
from django.test import RequestFactory

from nautobot.core.templatetags.buttons import bulk_action_trigger_attrs, consolidate_bulk_action_buttons
from nautobot.core.testing import TestCase
from nautobot.dcim.models import Device


class ConsolidateBulkActionButtonsTest(TestCase):
    """Tests for the consolidate_bulk_action_buttons templatetag."""

    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.user.is_superuser = True
        self.user.save()

    def _model_patches(self, has_rename, is_dg_associable):
        """Vary what the tag reads from the model, which a real model class answers one way only."""
        get_field = patch.object(
            Device._meta,
            "get_field",
            return_value=CharField() if has_rename else None,
            side_effect=None if has_rename else FieldDoesNotExist,
        )
        associable = patch.object(Device, "is_dynamic_group_associable_model", is_dg_associable)
        return get_field, associable

    def _make_context(self, has_rename=True, is_dg_associable=True, has_edit=True, has_delete=True):
        """Build a minimal template context for the templatetag."""
        request = self.factory.get("/")

        return {
            "request": request,
            "model": Device,
            "user": self.user,
            "bulk_edit_url": "dcim:device_bulk_edit" if has_edit else "",
            "bulk_delete_url": "dcim:device_bulk_delete" if has_delete else "",
            "bulk_rename_url": "dcim:device_bulk_rename" if has_rename else "",
            "permissions": {
                "change": has_edit,
                "delete": has_delete,
            },
        }

    def _get_buttons_html(self, **kwargs):
        """Call the templatetag and return the joined HTML of all buttons."""
        return "".join(str(b) for b in self._get_buttons_list(**kwargs))

    def _get_buttons_list(self, has_rename=True, is_dg_associable=True, **kwargs):
        """Call the templatetag and return the raw button list."""
        context = self._make_context(has_rename=has_rename, is_dg_associable=is_dg_associable, **kwargs)
        with ExitStack() as stack:
            for model_patch in self._model_patches(has_rename, is_dg_associable):
                stack.enter_context(model_patch)
            return consolidate_bulk_action_buttons(context)["bulk_action_buttons"]

    def test_all_four_buttons(self):
        """Edit + Delete + StaticGroup + Rename → split dropdown with all items."""
        html = self._get_buttons_html(has_rename=True, is_dg_associable=True, has_edit=True, has_delete=True)
        self.assertIn("Edit Selected", html)
        self.assertIn("Delete Selected", html)
        self.assertIn("Update Group Assignment", html)
        self.assertIn("Rename Selected", html)
        self.assertIn("dropdown-toggle", html)
        self.assertIn("dropdown-divider", html)

    def test_edit_delete_rename_no_static_group(self):
        """Edit + Delete + Rename → split dropdown, divider between delete and rename."""
        html = self._get_buttons_html(has_rename=True, is_dg_associable=False, has_edit=True, has_delete=True)
        self.assertIn("Edit Selected", html)
        self.assertIn("Delete Selected", html)
        self.assertIn("Rename Selected", html)
        self.assertNotIn("Update Group Assignment", html)
        self.assertIn("dropdown-toggle", html)
        self.assertIn("dropdown-divider", html)

    def test_edit_delete_static_group_no_name(self):
        """Edit + Delete + StaticGroup (no name) → split dropdown, divider, no rename."""
        html = self._get_buttons_html(has_rename=False, is_dg_associable=True, has_edit=True, has_delete=True)
        self.assertIn("Edit Selected", html)
        self.assertIn("Delete Selected", html)
        self.assertIn("Update Group Assignment", html)
        self.assertNotIn("Rename Selected", html)
        self.assertIn("dropdown-toggle", html)
        self.assertIn("dropdown-divider", html)

    def test_edit_delete_only(self):
        """Edit + Delete → split dropdown, no divider (no non-destructive items after delete)."""
        html = self._get_buttons_html(has_rename=False, is_dg_associable=False, has_edit=True, has_delete=True)
        self.assertIn("Edit Selected", html)
        self.assertIn("Delete Selected", html)
        self.assertNotIn("Rename Selected", html)
        self.assertNotIn("Update Group Assignment", html)
        self.assertIn("dropdown-toggle", html)
        self.assertNotIn("dropdown-divider", html)

    def test_edit_only(self):
        """Edit only → standalone button, no dropdown."""
        html = self._get_buttons_html(has_rename=False, is_dg_associable=False, has_edit=True, has_delete=False)
        self.assertIn("Edit Selected", html)
        self.assertNotIn("Delete Selected", html)
        self.assertNotIn("dropdown-toggle", html)
        self.assertNotIn("dropdown-divider", html)

    def test_delete_only(self):
        """Delete only → standalone button, no dropdown."""
        html = self._get_buttons_html(has_rename=False, is_dg_associable=False, has_edit=False, has_delete=True)
        self.assertIn("Delete Selected", html)
        self.assertNotIn("Edit Selected", html)
        self.assertNotIn("dropdown-toggle", html)

    def test_delete_static_group_no_edit(self):
        """Delete + StaticGroup (no edit/change perm) → 'Bulk Actions' dropdown."""
        html = self._get_buttons_html(has_rename=False, is_dg_associable=True, has_edit=False, has_delete=True)
        self.assertIn("Bulk Actions", html)
        self.assertIn("Delete Selected", html)
        self.assertIn("Update Group Assignment", html)
        self.assertNotIn("Edit Selected", html)
        self.assertNotIn("Rename Selected", html)
        self.assertIn("dropdown-divider", html)

    def test_no_buttons(self):
        """No permissions → empty list."""
        buttons = self._get_buttons_list(has_rename=False, is_dg_associable=False, has_edit=False, has_delete=False)
        self.assertEqual(buttons, [])

    def _get_button_order(self, buttons):
        """Extract the order of button labels from the rendered button list."""
        labels = []
        for html in (str(b) for b in buttons):
            if "Edit Selected" in html:
                labels.append("Edit")
            elif "Delete Selected" in html:
                labels.append("Delete")
            elif "Update Group Assignment" in html:
                labels.append("StaticGroup")
            elif "Rename Selected" in html:
                labels.append("Rename")
            elif "dropdown-divider" in html:
                labels.append("Divider")
            elif "Bulk Actions" in html:
                labels.append("BulkActions")
        return labels

    def test_order_all_four_buttons(self):
        """Dropup order: Edit (primary) → Delete → Divider → StaticGroup → Rename (closest to Edit)."""
        buttons = self._get_buttons_list(has_rename=True, is_dg_associable=True, has_edit=True, has_delete=True)
        self.assertEqual(self._get_button_order(buttons), ["Edit", "Delete", "Divider", "StaticGroup", "Rename"])

    def test_order_edit_delete_rename(self):
        """Dropup order: Edit → Delete → Divider → Rename."""
        buttons = self._get_buttons_list(has_rename=True, is_dg_associable=False, has_edit=True, has_delete=True)
        self.assertEqual(self._get_button_order(buttons), ["Edit", "Delete", "Divider", "Rename"])

    def test_order_edit_delete_static_group(self):
        """Dropup order: Edit → Delete → Divider → StaticGroup."""
        buttons = self._get_buttons_list(has_rename=False, is_dg_associable=True, has_edit=True, has_delete=True)
        self.assertEqual(self._get_button_order(buttons), ["Edit", "Delete", "Divider", "StaticGroup"])

    def test_order_delete_static_group_no_edit(self):
        """Dropup order: BulkActions → Delete → Divider → StaticGroup."""
        buttons = self._get_buttons_list(has_rename=False, is_dg_associable=True, has_edit=False, has_delete=True)
        self.assertEqual(self._get_button_order(buttons), ["BulkActions", "Delete", "Divider", "StaticGroup"])


class CopyButtonTest(TestCase):
    """Tests for the copy_button templatetag."""

    @staticmethod
    def _render(args=""):
        return Template("{% load buttons %}{% copy_button " + args + " %}").render(Context())

    def test_target_variant(self):
        """`target` renders a data-clipboard-target attribute and the canonical hover-copy markup."""
        html = self._render('target="#uuid_copy"')
        self.assertInHTML(
            """
            <button type="button" class="btn btn-secondary nb-btn-inline-hover" data-clipboard-target="#uuid_copy">
                <span aria-hidden="true" class="mdi mdi-content-copy"></span>
                <span class="visually-hidden">Copy</span>
            </button>
            """,
            html,
        )

    def test_text_variant(self):
        """`text` renders a data-clipboard-text attribute with a literal value to copy."""
        html = self._render('text="hello world" label="Copy name"')
        self.assertInHTML(
            """
            <button type="button" class="btn btn-secondary nb-btn-inline-hover" data-clipboard-text="hello world">
                <span aria-hidden="true" class="mdi mdi-content-copy"></span>
                <span class="visually-hidden">Copy name</span>
            </button>
            """,
            html,
        )

    def test_size_and_css_class(self):
        """`size` and `css_class` are appended to the button class list."""
        html = self._render('target="#x" size="sm" css_class="my-extra"')
        self.assertIn("btn-sm", html)
        self.assertIn("my-extra", html)

    def test_no_target_or_text_renders_nothing(self):
        """Without `target` or `text`, no button is rendered."""
        self.assertNotIn("<button", self._render())


class BulkActionTriggerAttrsTest(TestCase):
    """Tests for the bulk_action_trigger_attrs templatetag helper."""

    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.user.is_superuser = True
        self.user.save()

    def _attrs(self, query_string=""):
        context = {"request": self.factory.get(f"/dcim/devices/{query_string}"), "user": self.user}
        return bulk_action_trigger_attrs(context, Device, "core.bulk_delete_objects")

    def _omitted_when_all_selected(self, query_string):
        """The job inputs the trigger drops when the user asks to act on everything."""
        omitted = self._attrs(query_string)["hx-vals"].split("omitted_fields: window.nb.checkbox.areAllSelected() ? ")[
            1
        ]
        return json.loads(omitted.split(" : ")[0])

    def test_filter_query_params_sent_when_the_query_holds_only_non_filter_params(self):
        self.assertNotIn(
            "filter_query_params",
            self._omitted_when_all_selected(
                "?saved_view=2ca0d4b4-6b4d-4f4a-9d6e-1c4d9f0b7e3a&all_filters_removed=true"
            ),
        )

    def test_filter_query_params_dropped_when_the_query_is_empty(self):
        self.assertIn("filter_query_params", self._omitted_when_all_selected(""))

    def test_trigger_keeps_the_name_the_bulk_delete_button_carried_before_the_modal(self):
        self.assertEqual(self._attrs()["name"], "_delete")
