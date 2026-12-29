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
    # Bootstrap adds "show" when a row has finished expanding, and removes it as soon as the row starts to collapse.
    # A row has "collapsing" during either change, and Bootstrap ignores a click on the row's toggle during that time.
    _ROWS_EXPANDED = f"{_ROWS}.show"
    _ROWS_NOT_EXPANDED = f"{_ROWS}:not(.show)"
    _ROWS_NOT_COLLAPSED = f"{_ROWS}:is(.show, .collapsing)"
    _GROUP_TOGGLE = "[data-bs-toggle='collapse'][data-bs-target*='collapseme-']"

    def __init__(self, page_object, root, button):
        """Bind to the *root* locator that contains the grouped rows, and to the *button* locator that controls them."""
        self.page_object = page_object
        self.root = root
        self.button = button

    # -------------------------------------------------------------------------
    # Actions
    # -------------------------------------------------------------------------

    def collapse_all(self):
        """Click the button while its text is "Collapse All Groups"."""
        self.button.filter(has_text=self.COLLAPSE_ALL_TEXT).click()

    def expand_all(self):
        """Click the button while its text is "Expand All Groups"."""
        self.button.filter(has_text=self.EXPAND_ALL_TEXT).click()

    def expand_first_group(self):
        """Click the toggle of the first group, which must be collapsed, and wait until the browser has saved the new state."""
        self.root.locator(self._GROUP_TOGGLE).first.click()
        expect(self._first_group_rows().and_(self.root.locator(self._ROWS_NOT_EXPANDED))).to_have_count(0)
        # collapse.js saves the state in an animation frame that it requests when the rows finish expanding. A frame
        # requested after that runs after the save.
        self.page_object.page.evaluate("() => new Promise((resolve) => requestAnimationFrame(() => resolve()))")

    # -------------------------------------------------------------------------
    # Checks
    # -------------------------------------------------------------------------

    def _first_group_rows(self):
        """Locator for the rows of the first group."""
        return self.root.locator(self.root.locator(self._GROUP_TOGGLE).first.get_attribute("data-bs-target"))

    def expect_all_expanded(self):
        """Assert (auto-retrying) that the table has grouped rows and every one is expanded."""
        expect(self.root.locator(self._ROWS).first).to_be_visible()
        expect(self.root.locator(self._ROWS_NOT_EXPANDED)).to_have_count(0)

    def expect_all_collapsed(self):
        """Assert (auto-retrying) that the table has grouped rows and every one has finished collapsing."""
        expect(self.root.locator(self._ROWS)).not_to_have_count(0)
        expect(self.root.locator(self._ROWS_NOT_COLLAPSED)).to_have_count(0)
        expect(self.root.locator(self._ROWS).first).to_be_hidden()

    def expect_only_first_group_expanded(self):
        """Assert (auto-retrying) that the first group is expanded and the table has other groups, all collapsed."""
        first_group_rows = self._first_group_rows()
        expect(first_group_rows.first).to_be_visible()
        expect(self.root.locator(self._ROWS_EXPANDED)).to_have_count(first_group_rows.count())
        expect(self.root.locator(self._ROWS_NOT_EXPANDED)).not_to_have_count(0)

    def expect_button_text(self, text):
        """Assert (auto-retrying) that the button's text is exactly *text*."""
        expect(self.button).to_have_text(text)
