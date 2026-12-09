"""Page object for the Import Objects system job, opened from an object list view.

A list view's Actions dropdown has an "Import from file" button. The button loads the
ImportObjects job form into the generic modal over HTMX. The modal links to the full-page
job form, which is the only place where the table of importable fields is rendered.
The table is filled in by JavaScript each time the content type changes.

    LocationsPage(auth_page, base_url).navigate()
    import_page = ImportObjectsPage(auth_page, base_url)
    import_page.open_full_form()
    import_page.expect_field("shipping_address")
"""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class ImportObjectsPage(BasePage):
    """The Import Objects modal on a list view, and the full-page form it links to."""

    # Rendered on a list view for a user who may add or change its objects.
    _ACTIONS_DROPDOWN = "#actions-dropdown"
    _IMPORT_BUTTON = "#import-button"
    # The link is in the modal, below the content type field.
    # Its query string includes the content type from the modal's form.
    _FULL_FORM_LINK = "#import-full-form-link"
    # The content type field's Select2 widget. With allowClear, Select2 4.0 renders the clear "x"
    # inside the selection, and clearing an option also opens the dropdown.
    _CONTENT_TYPE_FIELD = "content_type"
    _CONTENT_TYPE_CLEAR = "#select2-id_content_type-container .select2-selection__clear"
    # The script hides the table when no content type is selected, but leaves the old rows in the tbody.
    _FIELDS_TABLE = "#csv-fields-table"
    _FIELD_ROWS = "#csv-fields-tbody > tr"
    _FIELD_NAME_CELL = "td:first-child code"
    _FIELD_DESCRIPTION_CELL = "td:nth-child(5)"
    # Each field with choices has a button that opens a modal whose id is "<field name>_choices".
    _CHOICES_BUTTON = "button[data-bs-target='#{name}_choices']"
    _CHOICES_MODAL = "#{name}_choices"

    # -------------------------------------------------------------------------
    # Opening the form
    # -------------------------------------------------------------------------

    def open_import_modal(self):
        """Open the list view's Actions dropdown, click "Import from file", and wait for the modal's form to load."""
        self.page.locator(self._ACTIONS_DROPDOWN).click()
        self.open_modal(self._IMPORT_BUTTON, self._GENERIC_MODAL)
        # The form inside the modal loads over HTMX after the click.
        expect(self.full_form_link()).to_be_visible()

    def full_form_link(self):
        """Locator for the modal's link to the full-page Import Objects form."""
        return self.page.locator(self._GENERIC_MODAL).locator(self._FULL_FORM_LINK)

    def open_full_form(self):
        """From a list view, open the import modal, follow its link to the full-page form, and wait for the field table."""
        self.open_import_modal()
        self._click_and_wait_for_navigation(f"{self._GENERIC_MODAL} {self._FULL_FORM_LINK}")
        expect(self.page.locator(self._FIELDS_TABLE)).to_be_visible()

    # -------------------------------------------------------------------------
    # Content type
    # -------------------------------------------------------------------------

    def clear_content_type(self):
        """Clear the content type field with its Select2 "x", then close the dropdown that Select2 opens on clear."""
        self.page.locator(self._CONTENT_TYPE_CLEAR).click()
        # Close the dropdown so that `select_content_type` can open it again with the shared Select2 helper.
        expect(self.page.locator(self._OPEN_DROPDOWN)).to_have_count(1)
        self.page.keyboard.press("Escape")
        expect(self.page.locator(self._OPEN_DROPDOWN)).to_have_count(0)

    def select_content_type(self, search, label):
        """Type *search* into the content type field and pick the option labelled *label*, e.g. "Circuits | circuit termination"."""
        self.select2_filter_pick(self._CONTENT_TYPE_FIELD, search=search, pick_text=label)

    # -------------------------------------------------------------------------
    # Field table
    # -------------------------------------------------------------------------

    def field_row(self, name):
        """Locator for the field table row of the importable field named exactly *name*."""
        name_cell = self.page.locator(self._FIELD_NAME_CELL).get_by_text(name, exact=True)
        return self.page.locator(self._FIELD_ROWS).filter(has=name_cell)

    def expect_field(self, name, description=None):
        """Assert (auto-retrying) that the field table shows the field *name*, and that its description contains *description* if given."""
        row = self.field_row(name)
        expect(row).to_be_visible()
        if description is not None:
            expect(row.locator(self._FIELD_DESCRIPTION_CELL)).to_contain_text(description)

    def expect_no_field(self, name):
        """Assert (auto-retrying) that the field table does not show the field *name*."""
        # The script hides the table but keeps its rows, so check that the row is not visible, not that it is gone.
        expect(self.field_row(name)).not_to_be_visible()

    def open_field_choices(self, name):
        """Click the choices button of the field *name*, wait until its choices modal has opened, and return the modal locator."""
        modal = self._CHOICES_MODAL.format(name=name)
        self.open_modal(self._CHOICES_BUTTON.format(name=name), modal)
        return self.page.locator(modal)

    def expect_no_element_with_class(self, name, class_name):
        """Assert (auto-retrying) that the field *name*'s row and choices modal contain no element with the class *class_name*.

        Proves that text containing `class="<class_name>"` was inserted as text, not parsed as HTML.
        """
        row = self.field_row(name)
        modal = self.page.locator(self._CHOICES_MODAL.format(name=name))
        # A count of 0 also passes for a row or modal that is not there, so check that each one is there first.
        for container in (row, modal):
            expect(container).to_have_count(1)
            expect(container.locator(f".{class_name}")).to_have_count(0)
