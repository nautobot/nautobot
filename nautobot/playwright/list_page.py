"""Shared page object for Nautobot object list views.

Every list view (locations, devices, prefixes, ...) renders the same table structure
and the same filter drawer, so their shared behavior lives here and a markup change is
a single edit. Subclasses set `LIST_PATH` and add only what is specific to their
model:

    class LocationsPage(ListPage):
        LIST_PATH = "/dcim/locations/"
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage
from nautobot.playwright.bulk_edit_page import BulkEditPage
from nautobot.playwright.helpers import method_deprecated_in_favor_of


class ListPage(BasePage):
    """Shared list-view behavior."""

    LIST_PATH = ""  # REQUIRED in subclass, e.g. "/dcim/locations/". It may end in a query, e.g. "?display=list".

    # Rendered by the add_button tag on every list view that has an add URL.
    _ADD_BUTTON = "#add-button"
    # The list view renders the Actions dropdown in two cases: when the view has an "Export to file" button, and
    # when the view has an "Import from file" button and the user may add or change the view's objects.
    # The "Import from file" button loads the import job form into the generic modal.
    _ACTIONS_DROPDOWN = "#actions-dropdown"
    _IMPORT_BUTTON = "#import-button"
    # The row selection checkbox; its value is the object's id.
    _PK_CHECKBOX = "input[name='pk']"
    # `generic/object_list.html` renders this around the table on every branch, with or without change
    # permission and with or without rows. The bulk-action form around it renders only with permission.
    _OBJECT_TABLE_WRAPPER = "#object_table_wrapper"
    # A data row is a body row with a pk checkbox, which excludes the empty-state row
    # rendered when a list has no results. Reference this constant, never inline it.
    _DATA_ROWS = f"table tbody tr:has({_PK_CHECKBOX})"
    # Contains the page links and the "Go to page" input only when the list has more than one page.
    _PAGINATOR = "#paginator"
    _ACTIVE_PAGE = f"{_PAGINATOR} .page-item.active"

    # The filter drawer and its dynamic-filter UI render identically on every list view.
    _FILTER_TOGGLE = "button#id__filterbtn"
    _FILTER_DRAWER = "#FilterForm_drawer"
    _FILTER_APPLY_BASIC = "#FilterForm_drawer #default-filter button[type='submit']"
    _ADVANCED_FILTER_TAB = "#FilterForm_drawer a[href='#advanced-filter']"
    _FILTER_APPLY_ADVANCED = "#FilterForm_drawer #advanced-filter button[type='submit']"
    # Each active filter field renders one outer badge (data-nb-field names the field);
    # its direct remove button clears the whole field, while each value inside carries
    # its own nested remove button.
    _FILTER_BADGE = ".nb-dynamic-filter-items span.nb-multi-badge"
    _FILTER_BADGE_REMOVE = "button.nb-dynamic-filter-remove"
    _FILTER_BADGE_VALUE_ITEM = ".nb-multi-badge-items span.badge"
    # Scoped to the filter button: other toolbar controls (e.g. saved-view state)
    # reuse the nb-btn-indicator class for their own dots.
    _FILTER_INDICATOR = "button#id__filterbtn span.nb-btn-indicator"
    # The table-configuration drawer and its toolbar button. The drawer's id is derived
    # from the table class name, so the selector finds the drawer by the form inside it.
    _TABLE_CONFIG_TOGGLE = "button[title='Configure table']"
    _TABLE_CONFIG_DRAWER = "section.nb-drawer:has(form.userconfigform)"
    _TABLE_CONFIG_SAVE = "form.userconfigform button[type='submit']"
    _TABLE_CONFIG_RESET = "form.userconfigform button[type='reset']"
    # The header checkbox that checks every row on the current page.
    _TOGGLE_ALL = "table thead input.toggle"
    # Rendered only while the list spans more than one page, and hidden with d-none until the
    # header checkbox is checked. Its own checkbox enables Edit All and Delete All, which post
    # `_all` plus the list's query string so the server rebuilds the filter over every page.
    _SELECT_ALL_BOX = "#select_all_box"
    _SELECT_ALL_CHECKBOX = "#select_all_box #select_all"
    _EDIT_ALL = "#select_all_box button[name='_edit']"
    _DELETE_ALL = "#select_all_box button[name='_delete']"
    # In the select-all box, so it is enabled only once every matching record is selected. Rendered,
    # with its modal, on every list whose model can be statically assigned to a dynamic group.
    _UPDATE_GROUP_ASSIGNMENT_FOR_ALL = "#update_dynamic_groups_for_all"
    _ASSIGNMENT_MODAL = "#dynamic_group_assignment_modal"
    _ADD_TO_GROUPS = "select[name='add_to_groups']"
    _ASSIGNMENT_APPLY = "#dynamic_group_assignment_form button[type='submit']"
    # The per-row overview toggle.
    _OVERVIEW_TOGGLE = "button.nb-overview-toggle"
    # Every overview fragment request, for routing and response waits.
    _OVERVIEW_REQUEST = re.compile(r"/overview/")

    def __init__(self, page, base_url):
        """Fail fast on a subclass that forgot to set `LIST_PATH`."""
        if not self.LIST_PATH:
            raise ValueError(f"{type(self).__name__} must set LIST_PATH (e.g. '/dcim/locations/').")
        super().__init__(page, base_url)

    # -------------------------------------------------------------------------
    # Navigation and table reads
    # -------------------------------------------------------------------------

    @property
    def list_url_path(self):
        """Return `LIST_PATH` without its query string. Build URLs and selectors under the list view from it."""
        return urlsplit(self.LIST_PATH).path

    def navigate(self, **params):
        """Go to the list view.

        Add the query *params* to the query string of `LIST_PATH`, if it has one. For example, pass a
        filter that limits the list to the records that the test created.
        """
        query = {**dict(parse_qsl(urlsplit(self.LIST_PATH).query)), **params}
        self._goto(f"{self.list_url_path}?{urlencode(query)}" if query else self.list_url_path)

    def click_add(self):
        """Click Add and wait for the add form to load."""
        self.click_and_wait_for_navigation(self._ADD_BUTTON)

    def open_import_modal(self):
        """Open the Actions dropdown, click "Import from file", and wait until the import modal has opened."""
        self.page.locator(self._ACTIONS_DROPDOWN).click()
        self.open_modal(self._IMPORT_BUTTON, self._GENERIC_MODAL)

    def object_table_wrapper(self):
        """Return the locator of the wrapper around the object table. A page without it is not an object list."""
        return self.page.locator(self._OBJECT_TABLE_WRAPPER)

    def data_row(self, index=0):
        """Locator for the data row at *index*."""
        return self.page.locator(self._DATA_ROWS).nth(index)

    def get_data_row_count(self) -> int:
        """Return the number of data rows currently rendered in the table.

        Reads once, with no retry. Good for capturing a baseline, not asserting.
        Assert with `expect_row_count`, which retries. Counts the current page only.
        """
        return self.page.locator(self._DATA_ROWS).count()

    def expect_row_count(self, expected):
        """Assert (auto-retrying) that the table shows exactly *expected* data rows."""
        expect(self.page.locator(self._DATA_ROWS)).to_have_count(expected)

    def expect_only_row(self, name):
        """Assert (auto-retrying) that the table shows one data row, and that its link text is exactly *name*."""
        self.expect_row_count(1)
        expect(self.data_row().get_by_role("link", name=name, exact=True)).to_be_visible()

    def get_table_column_headers(self) -> list:
        """Text of all column headers, empty for the columns that have none (e.g. the checkbox or overview column).

        Sortable headers embed a visually-hidden sort instruction ("activate to sort
        ascending") that innerText renders on its own line, so only the first line of
        each header is kept.
        """
        return [text.split("\n")[0].strip() for text in self.page.locator("table thead th").all_inner_texts()]

    def get_column_values_by_header(self, header_name) -> list:
        """Cell values for the column whose header text is *header_name*.

        The checkbox and overview columns have no header text but keep their place in
        `get_table_column_headers()`, so header index 0 maps to td position 1.
        Raises if the header is not present, rather than silently returning nothing.
        """
        headers = self.get_table_column_headers()
        if header_name not in headers:
            raise ValueError(f"No column headed {header_name!r} on this list view; got {headers}.")
        column_position = headers.index(header_name) + 1
        cells = self.page.locator(f"{self._DATA_ROWS} td:nth-child({column_position})")
        return [text.strip() for text in cells.all_inner_texts()]

    def _column_header(self, label):
        """Locator for the column header whose text is *label*."""
        # Sortable headers add a visually-hidden sort instruction after the label.
        text = re.compile(rf"^\s*{re.escape(label)}\s*(activate to .*)?$", re.DOTALL)
        return self.page.locator("table thead th").filter(has_text=text)

    def expect_column(self, label):
        """Assert (auto-retrying) that exactly one column in the table is headed *label*."""
        expect(self._column_header(label)).to_have_count(1)

    def expect_no_column(self, label):
        """Assert (auto-retrying) that no column in the table is headed *label*."""
        expect(self._column_header(label)).to_have_count(0)

    # -------------------------------------------------------------------------
    # Paginator. It updates through HTMX without a page load, so call `expect_page_number` after each action.
    # -------------------------------------------------------------------------

    def _go_to_page_input(self, include_hidden=False):
        """Return the locator of the "Go to page" number input."""
        return self.page.locator(self._PAGINATOR).get_by_role(
            "spinbutton", name="Go to page", include_hidden=include_hidden
        )

    def _paginator_link(self, name):
        """Return the locator of the paginator link with the accessible name *name*."""
        return self.page.locator(self._PAGINATOR).get_by_role("link", name=name, exact=True)

    def go_to_page_with_enter(self, number):
        """Type *number* into the "Go to page" input and press Enter."""
        self._go_to_page_input().fill(str(number))
        self._go_to_page_input().press("Enter")

    def go_to_page_with_button(self, number):
        """Type *number* into the "Go to page" input and click the button next to it."""
        self._go_to_page_input().fill(str(number))
        self._paginator_link("Go to page").click()

    def click_page_number(self, number):
        """Click the paginator link to page *number*."""
        self._paginator_link(str(number)).click()

    def click_previous_page(self):
        """Click the Previous («) link in the paginator."""
        self._paginator_link("Previous").click()

    def click_next_page(self):
        """Click the Next (») link in the paginator."""
        self._paginator_link("Next").click()

    def expect_go_to_page_input(self):
        """Assert (auto-retrying) that the "Go to page" input is visible."""
        expect(self._go_to_page_input()).to_be_visible()

    def expect_no_go_to_page_input(self):
        """Assert (auto-retrying) that the paginator is visible and does not contain the "Go to page" input."""
        expect(self.page.locator(self._PAGINATOR)).to_be_visible()
        expect(self._go_to_page_input(include_hidden=True)).to_have_count(0)

    def expect_page_number(self, number):
        """Assert (auto-retrying) that page *number* is the active page and is the `page` value in the URL."""
        expect(self.page.locator(self._ACTIVE_PAGE)).to_have_text(str(number))
        # Match the whole parameter, because "page=1" is also a part of "per_page=1".
        expect(self.page).to_have_url(re.compile(rf"[?&]page={number}(&|$)"))

    # -------------------------------------------------------------------------
    # Table configuration drawer
    # -------------------------------------------------------------------------

    def open_table_config(self):
        """Open the table-configuration drawer, if it is not already open.

        Saving or resetting reloads the page with the drawer kept open, and clicking
        the toolbar button again would close it, so the open state is checked first.
        """
        drawer = self.page.locator(f"{self._TABLE_CONFIG_DRAWER}.nb-drawer-open")
        if drawer.count() == 0:
            self.page.locator(self._TABLE_CONFIG_TOGGLE).click()
        expect(drawer).to_have_count(1)

    def toggle_table_column(self, column_label):
        """Flip the checkbox for the column labeled *column_label* and save the table config.

        Saving stores the choice in the user's config and reloads the page, keeping the
        current query string, so a filtered list stays filtered.
        """
        self.open_table_config()
        self.page.locator(self._TABLE_CONFIG_DRAWER).get_by_label(column_label, exact=True).click()
        self.click_and_wait_for_navigation(self._TABLE_CONFIG_SAVE)

    def reset_table_columns(self):
        """Restore the table's default columns with the drawer's Reset button.

        Reset saves an empty column list, which the table treats as the defaults, and
        reloads the page.
        """
        self.open_table_config()
        self.click_and_wait_for_navigation(self._TABLE_CONFIG_RESET)

    # -------------------------------------------------------------------------
    # Row selection, and the buttons that open the bulk edit form and the bulk delete page
    # -------------------------------------------------------------------------

    @property
    def _edit_selected(self):
        """Selector for Edit Selected. The formaction includes the active filter, and it has no name."""
        return f"button[formaction^='{self.list_url_path}edit/']:not([name])"

    @property
    def _delete_selected(self):
        """Selector for Delete Selected, an item in the dropdown next to Edit Selected.

        Delete All has the same `name`, so the selector matches only buttons in the dropdown menu.
        """
        return f".dropdown-menu button[name='_delete'][formaction^='{self.list_url_path}delete/']"

    def expect_on_list(self):
        """Assert (auto-retrying) that the browser is on the list view, with or without a query string."""
        expect(self.page).to_have_url(re.compile(rf"^{re.escape(self.base_url + self.list_url_path)}(\?.*)?$"))

    def select_row(self, name):
        """Check the pk checkbox of the data row whose link text is exactly *name*."""
        row = self.page.locator(self._DATA_ROWS).filter(has=self.page.get_by_role("link", name=name, exact=True))
        row.locator(self._PK_CHECKBOX).check()

    def select_first_row(self):
        """Check the pk checkbox of the first data row."""
        self.data_row(0).locator(self._PK_CHECKBOX).check()

    def select_all_rows(self):
        """Check the header checkbox, which checks every row on the current page."""
        self.page.locator(self._TOGGLE_ALL).check()

    def select_all_matching(self, expected):
        """Select every record matching the list's filter, on every page, and check that there are *expected* of them.

        Page links are HTMX swaps that replace the table, so rows checked on one page are
        gone on the next and cannot add up to a selection. This is the only way to select
        past the first page. The header checkbox reveals the box, and the box's checkbox
        enables its buttons. Both change one tick after the click, because the checkbox
        handler dispatches its events from a setTimeout.
        """
        self.select_all_rows()
        box = self.page.locator(self._SELECT_ALL_BOX)
        expect(box).not_to_have_class(re.compile(r"\bd-none\b"))
        expect(box.locator("label")).to_contain_text(re.compile(rf"\ball {expected} "))
        self.page.locator(self._SELECT_ALL_CHECKBOX).check()
        expect(self.page.locator(self._EDIT_ALL)).to_be_enabled()

    def assign_all_matching_to_group(self, group_name):
        """Click "Update Group Assignment for All", add the selection to the group *group_name*, and apply.

        Call `select_all_matching` first: the button is disabled until the select-all box is checked.
        """
        self.page.locator(self._UPDATE_GROUP_ASSIGNMENT_FOR_ALL).click()
        expect(self.page.locator(self._ASSIGNMENT_MODAL)).to_be_visible()
        self.page.locator(f"{self._ADD_TO_GROUPS} + span.select2-container").click()
        # Select2 sizes this multi-select's search box while the modal is still hidden, so the box
        # has no width and Playwright will not fill it. The click focuses it, so type instead.
        self.page.keyboard.type(group_name)
        self.page.locator(".select2-dropdown").get_by_text(group_name, exact=True).click()
        expect(self.page.locator(f"{self._ADD_TO_GROUPS} option:checked", has_text=group_name)).to_have_count(1)
        self.click_and_wait_for_navigation(self._ASSIGNMENT_APPLY)

    def click_edit_selected(self):
        """Click Edit Selected and wait for the bulk edit form to load."""
        self.click_and_wait_for_navigation(self._edit_selected)

    def click_edit_all(self):
        """Click Edit All in the select-all box and wait for the bulk edit form to load."""
        self.click_and_wait_for_navigation(self._EDIT_ALL)

    def click_delete_selected(self):
        """Open the dropdown next to Edit Selected, click Delete Selected, and wait for the confirmation page to load."""
        self.page.locator(f"{self._edit_selected} + button[data-bs-toggle='dropdown']").click()
        self.click_and_wait_for_navigation(self._delete_selected)

    def click_delete_all(self):
        """Click Delete All in the select-all box and wait for the confirmation page to load."""
        self.click_and_wait_for_navigation(self._DELETE_ALL)

    # -------------------------------------------------------------------------
    # Deprecated: the bulk edit form has its own page object, BulkEditPage
    # -------------------------------------------------------------------------

    @method_deprecated_in_favor_of(BulkEditPage.expect_bulk_edit_count)
    def expect_bulk_edit_count(self, count):
        """Deprecated. Call `BulkEditPage.expect_bulk_edit_count` instead."""
        BulkEditPage(self.page, self.base_url).expect_bulk_edit_count(count)

    @method_deprecated_in_favor_of(BulkEditPage.get_bulk_edit_pks)
    def get_bulk_edit_pks(self) -> list:
        """Deprecated. Call `BulkEditPage.get_bulk_edit_pks` instead."""
        return BulkEditPage(self.page, self.base_url).get_bulk_edit_pks()

    @method_deprecated_in_favor_of(BulkEditPage.apply_bulk_edit)
    def apply_bulk_edit(self) -> str:
        """Deprecated. Call `BulkEditPage.apply_bulk_edit` instead."""
        return BulkEditPage(self.page, self.base_url).apply_bulk_edit()

    # -------------------------------------------------------------------------
    # Overview rows
    # -------------------------------------------------------------------------

    def overview_toggle(self, index=0):
        """Locator for the overview toggle in the data row at *index*."""
        return self.data_row(index).locator(self._OVERVIEW_TOGGLE)

    def _overview_row_id(self, index=0) -> str:
        """The `id` of the overview row for the data row at *index*, rendered or not."""
        return self.overview_toggle(index).get_attribute("data-nb-overview-row-id", timeout=8_000)

    def toggle_overview(self, expand, index=0):
        """Click the overview toggle at *index* and wait for its row to swap in or out."""
        self.overview_toggle(index).click()
        row = self.page.locator(f"#{self._overview_row_id(index)}")
        row.wait_for(state="visible" if expand else "detached", timeout=8_000)

    def fail_overview_requests(self, status=500):
        """Make every overview request fail with *status*, for testing the error path."""
        self.page.route(self._OVERVIEW_REQUEST, lambda route: route.fulfill(status=status, body=""))

    def click_overview_toggle(self, index=0):
        """Click the toggle and wait for its overview request to get a response.

        The wait proves the click sent the request. Without it, a collapsed
        assertion afterwards passes when the click did nothing.
        """
        with self.page.expect_response(self._OVERVIEW_REQUEST):
            self.overview_toggle(index).click()

    def expect_overview(self, expanded, index=0):
        """Assert (auto-retrying) that the overview row at *index* is expanded or collapsed."""
        toggle = self.overview_toggle(index)
        row_id = self._overview_row_id(index)
        label = "Hide details for " if expanded else "Show details for "
        icon = "less" if expanded else "more"
        expect(toggle).to_have_attribute("aria-expanded", "true" if expanded else "false")
        expect(toggle).to_have_attribute("title", re.compile(f"^{label}"))
        expect(toggle.locator("span.visually-hidden")).to_have_text(re.compile(f"^{label}"))
        expect(toggle.locator(f"span.mdi.mdi-unfold-{icon}-horizontal")).to_have_count(1)
        expect(self.page.locator(f"#{row_id}")).to_have_count(1 if expanded else 0)
        if expanded:
            expect(toggle).to_have_attribute("aria-controls", row_id)
            expect(self.data_row(index).locator("xpath=following-sibling::tr[1]")).to_have_attribute("id", row_id)
        else:
            # `.*` matches any value, so the negated check passes only when aria-controls is absent.
            expect(toggle).not_to_have_attribute("aria-controls", re.compile(r".*"))

    def expect_overview_to_contain(self, text, index=0):
        """Assert (auto-retrying) that the expanded overview row at *index* shows *text*."""
        expect(self.page.locator(f"#{self._overview_row_id(index)}")).to_contain_text(text)

    def expect_no_overview_toggles(self):
        """Assert (auto-retrying) that no data row renders an overview toggle."""
        expect(self.page.locator(f"{self._DATA_ROWS} {self._OVERVIEW_TOGGLE}")).to_have_count(0)

    def expect_overview_row_spans_entire_table(self, index=0):
        """Assert the expanded overview row's cells span every column of the table."""
        cells = self.page.locator(f"#{self._overview_row_id(index)} td")
        colspans = [int(cells.nth(position).get_attribute("colspan") or 1) for position in range(cells.count())]
        columns = self.page.locator("table thead th").count()
        assert sum(colspans) == columns, f"Overview row spans {sum(colspans)} cells, table has {columns} columns"

    # -------------------------------------------------------------------------
    # Filter drawer
    # -------------------------------------------------------------------------

    def is_filter_drawer_open(self) -> bool:
        """Return True if the filter drawer is currently open (a settled-state read).

        Open state is the `nb-drawer-open` class on the drawer element. Playwright's
        `is_visible()` cannot be used here: the closed drawer sits off-canvas but
        still has a layout box, so it reads as "visible" even when closed. To *assert*
        drawer state, use `expect_filter_drawer_open`/`expect_filter_drawer_closed`.
        """
        return self.page.locator(f"{self._FILTER_DRAWER}.nb-drawer-open").count() > 0

    def expect_filter_drawer_open(self):
        """Assert (auto-retrying) that the filter drawer is open."""
        expect(self.page.locator(f"{self._FILTER_DRAWER}.nb-drawer-open")).to_have_count(1)

    def expect_filter_drawer_closed(self):
        """Assert (auto-retrying) that the filter drawer is closed.

        Retries matter especially here: a once-only "not open" check passes while the
        drawer merely hasn't opened yet.
        """
        expect(self.page.locator(f"{self._FILTER_DRAWER}.nb-drawer-open")).to_have_count(0)

    def open_filter_drawer(self):
        """Click the Filter toolbar button and wait for the drawer to open."""
        self.page.locator(self._FILTER_TOGGLE).click()
        self.expect_filter_drawer_open()

    def pick_filter_value(self, field_name, value, exact=True):
        """Pick *value* in the drawer's Select2 filter field named *field_name*.

        Pass `exact=False` for fields whose options render an ancestry path
        (e.g. location fields: "Parent → Child").
        """
        self.select2_filter_pick(field_name, search=value, pick_text=value, exact=exact)

    def apply_filters(self):
        """Submit the drawer's basic-tab filter form and wait for the filtered reload."""
        self.click_and_wait_for_navigation(self._FILTER_APPLY_BASIC)

    def open_advanced_filter_tab(self):
        """Switch the filter drawer to its Advanced tab, opening the drawer if needed."""
        if not self.is_filter_drawer_open():
            self.open_filter_drawer()
        self.page.locator(self._ADVANCED_FILTER_TAB).first.click()
        self.page.locator(self._FILTER_APPLY_ADVANCED).first.wait_for(state="visible", timeout=8_000)

    def _filter_badge(self, field_name):
        """Selector for the active-filter badge of the filter field named *field_name*.

        Always field-scoped: an instance-level default (e.g.
        LOCATION_LIST_DEFAULT_MAX_DEPTH) can add badges the test did not create, and
        an unscoped .first would then act on the wrong one.
        """
        return f"{self._FILTER_BADGE}[data-nb-field='{field_name}']"

    def remove_filter(self, field_name):
        """Click the X on *field_name*'s filter badge (Advanced tab).

        Removes that one filter field, with all its values, from the *pending* filter
        set; the list does not change until `apply_advanced_filters` commits it.
        Not to be confused with the Clear All button, which wipes every filter and
        commits immediately (navigating to `?all_filters_removed=true`).
        """
        self.page.locator(f"{self._filter_badge(field_name)} > {self._FILTER_BADGE_REMOVE}").first.click()

    def remove_filter_value(self, field_name):
        """Click the X on a single value inside *field_name*'s filter badge (Advanced tab).

        Removes one value from the *pending* filter set; the list does not change
        until `apply_advanced_filters` commits it.
        """
        self.page.locator(
            f"{self._filter_badge(field_name)} {self._FILTER_BADGE_VALUE_ITEM} {self._FILTER_BADGE_REMOVE}"
        ).first.click()

    def apply_advanced_filters(self):
        """Submit the drawer's advanced-tab filter form and wait for the reload."""
        self.click_and_wait_for_navigation(self._FILTER_APPLY_ADVANCED)

    def has_active_filter_indicator(self) -> bool:
        """Return True if the Filter button shows its active-filters indicator dot.

        A settled-state read, for capturing a baseline; to *assert* the indicator,
        use `expect_filter_indicator`.
        """
        indicator = self.page.locator(self._FILTER_INDICATOR)
        return indicator.count() > 0 and indicator.first.is_visible()

    def expect_filter_indicator(self, active):
        """Assert (auto-retrying) that the indicator dot matches *active* (True/False)."""
        if active:
            expect(self.page.locator(self._FILTER_INDICATOR).first).to_be_visible()
        else:
            # not_to_be_visible passes for absent OR present-but-hidden, matching the
            # two inactive renderings has_active_filter_indicator distinguishes.
            expect(self.page.locator(self._FILTER_INDICATOR).first).not_to_be_visible()
