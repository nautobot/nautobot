"""Shared page object for detail views built with the UI component framework.

These views share one heading and the Edit button. Subclasses set DETAIL_PATH and
VERBOSE_NAME and add locators specific to their model.

    class DeviceDetailPage(DetailPage):
        DETAIL_PATH = "/dcim/devices/{pk}/"
        VERBOSE_NAME = "Device"
"""

import re

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage
from nautobot.playwright.collapsible_groups import CollapsibleGroups


class DetailPage(BasePage):
    """Navigation, heading, Edit button, tab, Relationships panel and deferred-component helpers for detail views."""

    DETAIL_PATH = ""  # REQUIRED in subclass, e.g. "/dcim/devices/{pk}/"
    VERBOSE_NAME = ""  # REQUIRED in subclass, e.g. "Device". The Edit button reads "Edit <this>".

    # The span inside the h1. Reading the h1 appends the copy button's label to the name.
    _HEADING = "#page-title #copy_title"
    _EDIT_BUTTON = "#edit-button"
    # The Delete button is always the last entry of the dropdown next to the Edit button (or of the Actions
    # dropdown, when the view has no Edit button).
    _ACTIONS_DROPDOWN = "#actions-dropdown"
    _DELETE_BUTTON = "#delete-button"
    # Removed when the deferred content swaps in. The spinner is an htmx-indicator at opacity 0,
    # which Playwright still counts as visible, so assert the count.
    _PLACEHOLDER_SPINNER = "[hx-trigger='load'][hx-select^='#component-'] .spinner-border"
    # The placeholder's follow-up request.
    _DEFERRED_COMPONENT_REQUEST = re.compile(r"[?&]component_id=")
    # Each tab's content is a pane with the tab's id. Every pane is in the DOM at once;
    # only the active one is visible.
    _TAB_PANE = "div.tab-pane#{tab_id}"
    # When the tab strip overflows, tabs.js clones the list and hides the original, so the
    # visible copy is the one a user clicks.
    _TAB_LINK = "ul[data-nb-tests-id='object-details-header-tabs-ul'] a[role='tab'][aria-controls='{tab_id}']:visible"

    # This button is in the header of each panel that groups its rows, such as Custom Fields.
    _COLLAPSE_ALL_BUTTON = "[data-nb-toggle='collapse-all']"

    def __init__(self, page, base_url):
        """Fail fast on a subclass that forgot to set `DETAIL_PATH` or `VERBOSE_NAME`."""
        if not self.DETAIL_PATH:
            raise ValueError(f"{type(self).__name__} must set DETAIL_PATH (e.g. '/dcim/devices/{{pk}}/').")
        if not self.VERBOSE_NAME:
            raise ValueError(f"{type(self).__name__} must set VERBOSE_NAME (e.g. 'Device').")
        super().__init__(page, base_url)

    # -------------------------------------------------------------------------
    # Navigation, heading and standard buttons
    # -------------------------------------------------------------------------

    def navigate(self, pk):
        """Go to the detail view of the object with primary key *pk*."""
        self._goto(self.DETAIL_PATH.format(pk=pk))

    def expect_heading(self, name):
        """Assert (auto-retrying) that the page heading is *name*."""
        expect(self.page.locator(self._HEADING)).to_have_text(name)

    def expect_edit_button(self):
        """Assert (auto-retrying) that this model's Edit button is rendered."""
        expect(self.page.locator(self._EDIT_BUTTON)).to_contain_text(f"Edit {self.VERBOSE_NAME}")

    def click_edit(self):
        """Click this model's Edit button and wait for the edit form to load."""
        self.click_and_wait_for_navigation(self._EDIT_BUTTON)

    def click_delete(self):
        """Open the actions dropdown, click Delete, and wait for the confirmation page to load."""
        self.page.locator(self._ACTIONS_DROPDOWN).click()
        self.click_and_wait_for_navigation(self._DELETE_BUTTON)

    # -------------------------------------------------------------------------
    # Tabs
    # -------------------------------------------------------------------------

    def _tab_pane(self, tab_id):
        """Locator for the content pane of the tab *tab_id*."""
        return self.page.locator(self._TAB_PANE.format(tab_id=tab_id))

    def open_tab(self, tab_id):
        """Click the header link of the tab *tab_id* and wait for its pane to show."""
        self.page.locator(self._TAB_LINK.format(tab_id=tab_id)).click()
        expect(self._tab_pane(tab_id)).to_be_visible()

    def expect_tab_to_contain(self, tab_id, text):
        """Assert (auto-retrying) that the tab *tab_id* contains *text*, and that the text is visible."""
        expect(self._tab_pane(tab_id).get_by_text(text, exact=True)).to_be_visible()

    def expect_tab_not_to_contain(self, tab_id, text):
        """Assert (auto-retrying) that the tab *tab_id* exists and does not contain *text*, even as hidden text."""
        pane = self._tab_pane(tab_id)
        expect(pane).to_have_count(1)
        expect(pane).not_to_contain_text(text)

    # -------------------------------------------------------------------------
    # Panels inside a tab
    # -------------------------------------------------------------------------

    def _tab_panel(self, tab_id, title):
        """Return the locator for the panels titled *title* inside the tab *tab_id*."""
        return self.panel(title, within=self._tab_pane(tab_id))

    def expect_tab_panel_to_contain(self, tab_id, title, text):
        """Assert (auto-retrying) that tab *tab_id* has exactly one visible panel titled *title* and that the panel contains *text*."""
        panel = self._tab_panel(tab_id, title)
        expect(panel).to_be_visible()
        expect(panel).to_contain_text(text)

    def collapsible_groups(self, tab_id, title):
        """Return the `CollapsibleGroups` of the panel titled *title* in the tab *tab_id*, e.g. "Custom Fields" in "main"."""
        panel = self._tab_panel(tab_id, title)
        return CollapsibleGroups(self, root=panel, button=panel.locator(self._COLLAPSE_ALL_BUTTON))

    # -------------------------------------------------------------------------
    # Relationships panel
    # -------------------------------------------------------------------------

    _RELATIONSHIPS_PANEL = "Relationships"

    def _relationship_rows_showing(self, tab_id, side_label, peer_name):
        """Locator for the rows of the Relationships panel in tab *tab_id* whose text contains both *side_label* and *peer_name*.

        Every relationship on the object is a row in the same panel, so the panel's
        presence alone does not show that one association is in it.
        """
        panel = self._tab_panel(tab_id, self._RELATIONSHIPS_PANEL)
        return panel.locator("tr").filter(has_text=side_label).filter(has_text=peer_name)

    def expect_relationship_peer(self, tab_id, side_label, peer_name):
        """Assert (auto-retrying) that exactly one Relationships row on tab *tab_id* shows *side_label* and *peer_name*, and that it is visible."""
        expect(self._relationship_rows_showing(tab_id, side_label, peer_name)).to_be_visible()

    def expect_no_relationship_peer(self, tab_id, side_label, peer_name):
        """Assert (auto-retrying) that the tab *tab_id* exists and no Relationships row in it shows *side_label* and *peer_name*."""
        expect(self._tab_pane(tab_id)).to_have_count(1)
        expect(self._relationship_rows_showing(tab_id, side_label, peer_name)).to_have_count(0)

    # -------------------------------------------------------------------------
    # Deferred components
    # -------------------------------------------------------------------------

    def fail_deferred_components(self, status=500):
        """Make every deferred component's follow-up request fail, so each placeholder stays on the page."""
        self.page.route(self._DEFERRED_COMPONENT_REQUEST, lambda route: route.fulfill(status=status, body=""))

    def allow_deferred_components(self):
        """Undo fail_deferred_components()."""
        self.page.unroute(self._DEFERRED_COMPONENT_REQUEST)

    def expect_deferred_placeholder_count(self, expected):
        """Assert (auto-retrying) that *expected* deferred components are still showing a placeholder."""
        expect(self.page.locator(self._PLACEHOLDER_SPINNER)).to_have_count(expected)
