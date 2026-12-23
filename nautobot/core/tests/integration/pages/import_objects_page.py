"""Page object for the full-page Import Objects job form, opened from a list view's import modal."""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class ImportObjectsPage(BasePage):
    """The full-page Import Objects job form, and the link to it in a list view's import modal."""

    # The link is in the modal, below the content type field.
    # Its query string includes the content type from the modal's form.
    _FULL_FORM_LINK = "#import-full-form-link"
    # The script in `system_jobs/import_objects.html` hides the table when no content type is selected,
    # but leaves the old rows in the tbody.
    _FIELDS_TABLE = "#csv-fields-table"
    _FIELD_ROWS = "#csv-fields-tbody > tr"
    _FIELD_NAME_CELL = "td:first-child code"
    # Each field with choices has a button that opens a modal whose id is "<field name>_choices".
    _CHOICES_BUTTON = "button[data-bs-target='#{name}_choices']"
    _CHOICES_MODAL = "#{name}_choices"

    # -------------------------------------------------------------------------
    # Opening the form
    # -------------------------------------------------------------------------

    def open_full_form(self):
        """Click the import modal's link to the full-page form, and wait for the field table."""
        link = f"{self._GENERIC_MODAL} {self._FULL_FORM_LINK}"
        # The form inside the modal loads over HTMX after the modal opens.
        expect(self.page.locator(link)).to_be_visible()
        self.click_and_wait_for_navigation(link)
        expect(self.page.locator(self._FIELDS_TABLE)).to_be_visible()

    # -------------------------------------------------------------------------
    # Field table
    # -------------------------------------------------------------------------

    def _fields_table_row(self, name):
        """Return the locator of the fields table row for the importable field named exactly *name*."""
        name_cell = self.page.locator(self._FIELD_NAME_CELL).get_by_text(name, exact=True)
        return self.page.locator(self._FIELD_ROWS).filter(has=name_cell)

    def expect_fields_table_row(self, name, description=None):
        """Assert (auto-retrying) that the fields table shows a row for the field *name*, and that the row contains *description* if given."""
        row = self._fields_table_row(name)
        expect(row).to_be_visible()
        if description is not None:
            expect(row).to_contain_text(description)

    def expect_no_fields_table_row(self, name):
        """Assert (auto-retrying) that the fields table does not show a row for the field *name*."""
        # The script hides the table but keeps its rows, so check that the row is not visible, not that it is gone.
        expect(self._fields_table_row(name)).not_to_be_visible()

    def open_fields_table_row_choices(self, name):
        """Click the choices button of the field *name*, wait until its choices modal has opened, and return the modal locator."""
        modal = self._CHOICES_MODAL.format(name=name)
        self.open_modal(self._CHOICES_BUTTON.format(name=name), modal)
        return self.page.locator(modal)

    def expect_no_element_with_class_in_fields_table_row(self, name, class_name):
        """Assert (auto-retrying) that the field *name*'s row has no element with the class *class_name*.

        The row contains the field's choices modal, so this assertion also checks the modal.
        """
        row = self._fields_table_row(name)
        # A count of 0 also passes for a row that is not there, so check that the row is there first.
        expect(row).to_have_count(1)
        expect(row.locator(f".{class_name}")).to_have_count(0)
