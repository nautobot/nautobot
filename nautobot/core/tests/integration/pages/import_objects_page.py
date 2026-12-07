"""Page object for the Import Objects system job, opened from an object list view.

A list view's Actions dropdown has an "Import from file" button. The button loads the
ImportObjects job form into the generic modal over HTMX. The modal links to the full-page
job form, which is the only place the table of importable fields is rendered. The table is
filled in by JavaScript each time the content type changes.

    LocationsPage(auth_page, base_url).navigate()
    import_page = ImportObjectsPage(auth_page, base_url)
    import_page.open_full_form()
    import_page.expect_field("shipping_address")
"""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


def _css_string(value):
    """Return *value* as a double-quoted CSS string, for use inside an attribute selector."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\a ")
    return f'"{escaped}"'


class ImportObjectsPage(BasePage):
    """The Import Objects modal on a list view, and the full-page form it links to."""

    # Rendered on a list view for a user who may add or change its objects.
    _ACTIONS_DROPDOWN = "#actions-dropdown"
    _IMPORT_BUTTON = "#import-button"
    # In the modal, below the content type field. Its query string carries the modal's content type.
    _FULL_FORM_LINK = "#import-full-form-link"
    # The content type field's Select2 widget. With allowClear, Select2 4.0 renders the clear "x"
    # inside the selection, and clearing an option also opens the dropdown.
    _CONTENT_TYPE_FIELD = "content_type"
    _CONTENT_TYPE_CLEAR = "#select2-id_content_type-container .select2-selection__clear"
    # Select2 marks both the widget and its dropdown with --open, so match the dropdown itself.
    _OPEN_DROPDOWN = ".select2-container--open .select2-dropdown"
    # The script hides the table when no content type is selected, but leaves the old rows in the tbody.
    _FIELDS_TABLE = "#csv-fields-table"
    _FIELD_ROWS = "#csv-fields-tbody > tr"
    _FIELD_NAME_CELL = "td:first-child code"
    _FIELD_DESCRIPTION_CELL = "td:nth-child(5)"
    # Each field with choices has a button that opens a modal whose id is "<field name>_choices".
    _CHOICES_BUTTON = "button[data-bs-target={target}]"
    _CHOICES_MODAL = "[id={id}]"

    # -------------------------------------------------------------------------
    # Opening the form
    # -------------------------------------------------------------------------

    def open_import_modal(self):
        """Open the list view's Actions dropdown, click "Import from file", and wait for the modal's form to load.

        The modal fades in, and the form inside it arrives over HTMX after the click, so wait for the
        full-page form link to be visible rather than reading it once.
        """
        self.page.locator(self._ACTIONS_DROPDOWN).click()
        self.open_modal(self._IMPORT_BUTTON, self._GENERIC_MODAL)
        expect(self.full_form_link()).to_be_visible()

    def full_form_link(self):
        """Locator for the modal's link to the full-page Import Objects form."""
        return self.page.locator(self._GENERIC_MODAL).locator(self._FULL_FORM_LINK)

    def open_full_form(self):
        """Open the import modal, follow its link to the full-page form, and wait for the field table to fill in.

        Call this from an object list view. The full-page form keeps the list's content type selected.
        """
        self.open_import_modal()
        self._click_and_wait_for_navigation(self._FULL_FORM_LINK)
        expect(self.page.locator(self._FIELDS_TABLE)).to_be_visible()

    # -------------------------------------------------------------------------
    # Content type
    # -------------------------------------------------------------------------

    def clear_content_type(self):
        """Clear the content type field with its Select2 "x", then close the dropdown that Select2 opens on clear.

        Closing the dropdown leaves the field in the same state as before any click, so
        `select_content_type` can open it again with the shared Select2 helper.
        """
        self.page.locator(self._CONTENT_TYPE_CLEAR).click()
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
        """Assert (auto-retrying) that the field table shows the field *name*, and that its description contains *description* if given.

        The description is compared as text, so markup in *description* matches only when the page shows it literally.
        """
        row = self.field_row(name)
        expect(row).to_be_visible()
        if description is not None:
            expect(row.locator(self._FIELD_DESCRIPTION_CELL)).to_contain_text(description)

    def expect_no_field(self, name):
        """Assert (auto-retrying) that the field table does not show the field *name*.

        The script hides the table instead of removing its rows, so this asserts the row is not visible,
        which also passes when the row is gone.
        """
        expect(self.field_row(name)).not_to_be_visible()

    def open_field_choices(self, name):
        """Click the choices button of the field *name* and wait until its choices modal has finished opening.

        Returns the choices modal locator.
        """
        modal_id = f"{name}_choices"
        modal = self._CHOICES_MODAL.format(id=_css_string(modal_id))
        self.open_modal(self._CHOICES_BUTTON.format(target=_css_string(f"#{modal_id}")), modal)
        return self.page.locator(modal)

    def expect_no_element_with_class(self, class_name):
        """Assert (auto-retrying) that no element on the page has the class *class_name*.

        Proves that user text containing `class="<class_name>"` was inserted as text, not parsed as HTML.
        """
        expect(self.page.locator(f".{class_name}")).to_have_count(0)
