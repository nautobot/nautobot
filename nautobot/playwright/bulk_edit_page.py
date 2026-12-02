"""Shared page object for the bulk edit form.

Edit Selected and Edit All open this form from any list view, at the list's path plus
`edit/`. The form has no URL of its own to open directly, because it needs the selection
that the list posts to it.
"""

import re

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class BulkEditPage(BasePage):
    """The bulk edit form for the objects selected on a list view."""

    # The bulk edit form lists the selected ids as hidden pk inputs.
    _BULK_EDIT_PKS = "form input[type='hidden'][name='pk']"
    _BULK_EDIT_APPLY = "button[name='_apply']"

    def expect_bulk_edit_count(self, count):
        """Assert (auto-retrying) that the bulk edit form's heading states it edits *count* objects."""
        expect(self.page.locator("h1", has_text=re.compile(rf"\bEditing {count} "))).to_have_count(1)

    def get_bulk_edit_pks(self) -> list:
        """IDs of the objects the bulk edit form will submit, read from its hidden pk inputs. Reads once, with no retry."""
        return [pk.get_attribute("value") for pk in self.page.locator(self._BULK_EDIT_PKS).all()]

    def _bulk_edit_dropdown(self, name):
        """Locator for the Select2 widget that renders the bulk edit form's dropdown field *name*."""
        return self.page.locator(f"select#id_{name} + span.select2-container")

    def expect_bulk_edit_dropdown(self, name):
        """Assert (auto-retrying) that the Select2 widget for the dropdown field *name* is shown."""
        expect(self._bulk_edit_dropdown(name)).to_be_visible()

    def expect_no_bulk_edit_dropdown(self, name):
        """Assert (auto-retrying) that the Select2 widget for the dropdown field *name* is hidden."""
        expect(self._bulk_edit_dropdown(name)).to_be_hidden()

    def expect_bulk_edit_dropdown_unset(self, name):
        """Assert (auto-retrying) that the dropdown field *name* shows its "—" placeholder, which renders only while nothing is selected."""
        expect(self._bulk_edit_dropdown(name).locator(".select2-selection__placeholder")).to_have_text("—")

    def set_null(self, name):
        """Check the Set null box of the bulk edit form's field *name*."""
        self.page.locator(f"#id_{name}_nullify").check()

    def apply_bulk_edit(self) -> str:
        """Submit the form and return the job result ID as soon as the browser starts loading the job result page."""
        self.page.locator(self._BULK_EDIT_APPLY).click()
        return self._wait_for_job_result_redirect("Apply")
