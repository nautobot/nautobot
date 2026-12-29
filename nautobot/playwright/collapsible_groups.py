"""Component for a table of collapsible groups and the "Collapse All Groups" button that controls it.

    detail = DeviceDetailPage(auth_page, base_url)
    detail.navigate(pk)
    groups = detail.collapsible_groups("main", "Custom Fields")
    groups.collapse_all()
    groups.expect_all_collapsed()

The button and the saved state are described in `nautobot/ui/src/js/collapse.js`.
"""

from playwright.sync_api import expect


class CollapsibleGroups:
    """The rows of a grouped table, the toggle of each group, and the button that collapses or expands every group."""

    COLLAPSE_ALL_TEXT = "Collapse All Groups"
    EXPAND_ALL_TEXT = "Expand All Groups"

    # Every row of a group has the group's own class, e.g. "collapseme-custom_fields_False-1".
    _ROWS = "[class*='collapseme-']"
    # Bootstrap adds the class "show" when a row has finished expanding, and removes it as soon as the row starts to
    # collapse. While a row is expanding or collapsing, it has the class "collapsing", and Bootstrap ignores clicks on
    # the group's toggle.
    _ROWS_EXPANDED = f"{_ROWS}.show"
    _ROWS_NOT_EXPANDED = f"{_ROWS}:not(.show)"
    _ROWS_NOT_COLLAPSED = f"{_ROWS}:is(.show, .collapsing)"
    _GROUP_TOGGLE = "[data-bs-toggle='collapse'][data-bs-target*='collapseme-']"

    def __init__(self, page_object, root, button):
        """Store the open *page_object*, the *root* locator that contains the grouped rows, and the *button* locator."""
        self.page_object = page_object
        self._root = root
        self._button = button

    # -------------------------------------------------------------------------
    # Actions
    # -------------------------------------------------------------------------

    def collapse_all(self):
        """Wait until the button's text is "Collapse All Groups", then click the button."""
        self._button.filter(has_text=self.COLLAPSE_ALL_TEXT).click()

    def expand_all(self):
        """Wait until the button's text is "Expand All Groups", then click the button."""
        self._button.filter(has_text=self.EXPAND_ALL_TEXT).click()

    def expand_first_group(self):
        """Click the toggle of the first group, which must be collapsed, and wait until the browser has saved the new state."""
        self._root.locator(self._GROUP_TOGGLE).first.click()
        expect(self._first_group_rows().and_(self._root.locator(self._ROWS_NOT_EXPANDED))).to_have_count(0)
        # When the rows finish expanding, collapse.js calls requestAnimationFrame() with the function that saves the
        # state. The browser runs these functions in the order they were requested, so this one runs after the save.
        self.page_object.page.evaluate("() => new Promise((resolve) => requestAnimationFrame(() => resolve()))")

    # -------------------------------------------------------------------------
    # Checks
    # -------------------------------------------------------------------------

    def _first_group_rows(self):
        """Locator for the rows of the first group."""
        return self._root.locator(self._root.locator(self._GROUP_TOGGLE).first.get_attribute("data-bs-target"))

    def expect_all_expanded(self):
        """Assert (auto-retrying) that the table has grouped rows and every one is expanded."""
        expect(self._root.locator(self._ROWS).first).to_be_visible()
        expect(self._root.locator(self._ROWS_NOT_EXPANDED)).to_have_count(0)

    def expect_all_collapsed(self):
        """Assert (auto-retrying) that the table has grouped rows and every one has finished collapsing."""
        expect(self._root.locator(self._ROWS)).not_to_have_count(0)
        expect(self._root.locator(self._ROWS_NOT_COLLAPSED)).to_have_count(0)
        expect(self._root.locator(self._ROWS).first).to_be_hidden()

    def expect_only_first_group_expanded(self):
        """Assert (auto-retrying) that the first group is expanded, and that the table has other groups and they are collapsed."""
        first_group_rows = self._first_group_rows()
        expect(first_group_rows.first).to_be_visible()
        expect(self._root.locator(self._ROWS_EXPANDED)).to_have_count(first_group_rows.count())
        expect(self._root.locator(self._ROWS_NOT_EXPANDED)).not_to_have_count(0)

    def expect_button_text(self, text):
        """Assert (auto-retrying) that the button's text is exactly *text*."""
        expect(self._button).to_have_text(text)
