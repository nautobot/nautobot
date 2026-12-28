"""Base page object for the Playwright test suite.

Every page object extends `BasePage`. Selectors live in page objects, never in
test files, so a markup change is a one-file fix; test bodies read as user intent
(`locations.filter_by_parent(name)`) rather than selector plumbing.
"""

import re

from playwright.sync_api import expect, Page, TimeoutError as PlaywrightTimeoutError

from nautobot.playwright.helpers import method_deprecated_in_favor_of


class BasePage:
    """Shared low-level behavior for all page objects."""

    # htmx adds the htmx-request class to the requesting element (or its
    # hx-indicator target) while a fragment request is in flight; it is the only
    # in-page loading indicator core renders.
    _LOADING_INDICATOR = ".htmx-request"
    # A text field renders as an input or, for longer text such as JSON, a textarea.
    _TEXT_FIELD = "input[name='{field_name}'], textarea[name='{field_name}']"
    # The URL of a job result page. A form that starts a job, such as bulk edit, bulk delete or the job run form, redirects to it.
    _JOB_RESULT_URL = re.compile(r"/extras/job-results/(?P<pk>[0-9a-f-]{36})/")
    # One per panel header. A panel's own label renders uppercased ("MANAGEMENT"), a table's title does not.
    # A page object whose panels use another title element overrides this.
    PANEL_TITLE = ".card > .card-header strong"
    # Match "card" as a whole class. `contains(@class, 'card')` also matches the nearer card-header div.
    _ENCLOSING_CARD = "xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' card ')][1]"
    # One element per message. A toast stays in the DOM after it hides, so check visibility, not presence.
    _FLASH_MESSAGES = "#header_messages .alert, #toast-messages .toast"
    # The page title star marks itself as the button tracking the current URL, so it needs no structural scoping.
    _FAVORITE_STAR = "[data-nb-favorite-current]"
    # One anchor per entry in the sidenav favorites flyout, whose `href` is the favorited link.
    _FAVORITE_ENTRY = ".nb-sidenav-favorites-container li a"
    _NAV = "nav#sidenav"
    # The sidenav has one `li[data-section-name]` per tab. Every sidenav lookup starts from this element, because the
    # Favorites flyout uses the same group and link classes but has no `data-section-name`. A tab, group or item that
    # the user may not view is not in the DOM.
    _NAV_TAB = f"{_NAV} li[data-section-name]"
    _NAV_TAB_BUTTON = ":scope > button.nb-sidenav-list-item"
    # Every flyout is in the DOM from page load and is hidden until its tab is clicked.
    _NAV_FLYOUT = ":scope > div.nb-sidenav-flyout"
    # A flyout has one <ul> per group. Each <ul> contains the group's label, followed by the group's item links.
    _NAV_GROUP = ":scope > div.nb-sidenav-flyout > ul"
    _NAV_GROUP_LABEL = "li.nb-sidenav-link-group"
    _NAV_ITEM_LINK = "a.nb-sidenav-link"
    # The star is `visibility: hidden` unless `#header` is hovered or has focus.
    _HEADER = "#header"
    # The one modal every page includes; the favorite form is loaded into it over HTMX.
    _GENERIC_MODAL = "#nautobot-generic-modal"
    # The open Select2 dropdown. Select2 adds the select2-container--open class to the widget and to the
    # container around its dropdown. Only the second contains a .select2-dropdown element.
    _OPEN_DROPDOWN = ".select2-container--open .select2-dropdown"
    # `initializeSelect2` sets allowClear by default, so Select2 renders this "x" in a field that has a value.
    _SELECT2_CLEAR = "select[name='{field_name}'] + span.select2-container .select2-selection__clear"
    # Options and the "No results found" message in the open Select2 dropdown. The message
    # `li` also has the option class, so count options by their text.
    _OPEN_DROPDOWN_OPTIONS = ".select2-container--open .select2-results__option:not([role='group'])"
    _OPEN_DROPDOWN_MESSAGE = ".select2-container--open .select2-results__message"
    # A related field is a hidden <select>. Select2 shows the selected option's text in the container next to it.
    _RELATED_FIELD = "select[name='{field_name}']"
    _RELATED_FIELD_SELECTION = "select[name='{field_name}'] + span.select2-container .select2-selection__rendered"
    # The footer renders the theme button only for a logged-in user.
    _THEME_MODAL_BUTTON = "#btn-theme-modal"
    _THEME_MODAL = "#theme_modal"
    # These three are matched inside `theme_modal()`. Each choice is a <dt> name and a <dd> button.
    _THEME_CHOICE_NAMES = "dl dt"
    _THEME_CHOICE_BUTTON = "button[data-nb-theme]"
    _THEME_MODAL_CANCEL = "#dismiss-modal-theme"
    # Bootstrap adds a backdrop to <body> while a modal is open.
    _MODAL_BACKDROP = ".modal-backdrop"

    def __init__(self, page: Page, base_url: str):
        """Bind the page object to a Playwright *page* and the instance *base_url*."""
        self.page = page
        self.base_url = base_url.rstrip("/")

    def _goto(self, path):
        """Navigate to `base_url + path` and wait for the page to settle."""
        self.page.goto(f"{self.base_url}{path}")
        self.wait_for_load()

    def wait_for_load(self, timeout=15_000):
        """Wait for the load event and for any loading overlay to disappear.

        Uses "load" rather than "networkidle": Nautobot is server-rendered, so the DOM
        is complete at load, and pages with polling or open Select2 AJAX connections
        never reach networkidle at all. On a list view, the `.htmx-request` wait also
        waits for the table rows, because htmx starts that request before the load event.
        """
        self.page.wait_for_load_state("load", timeout=timeout)
        # state="hidden" is satisfied by an indicator that finishes and detaches (or
        # never existed), so no exception handling is needed for the happy paths. An
        # indicator still visible at the timeout is a genuinely stuck page and the
        # TimeoutError should propagate rather than surface later as a confusing
        # assertion failure.
        indicator = self.page.locator(self._LOADING_INDICATOR)
        if indicator.count() > 0:
            indicator.first.wait_for(state="hidden", timeout=timeout)

    def current_url(self) -> str:
        """Return the browser's current URL (a settled-state read; assert via expect_url_*)."""
        return self.page.url

    def expect_url_contains(self, fragment):
        """Assert (auto-retrying) that the URL contains *fragment*."""
        expect(self.page).to_have_url(re.compile(re.escape(fragment)))

    def expect_url_lacks(self, fragment):
        """Assert (auto-retrying) that the URL does not contain *fragment*."""
        expect(self.page).not_to_have_url(re.compile(re.escape(fragment)))

    def expect_flash_message(self, text):
        """Assert (auto-retrying) that a visible flash message contains *text*."""
        expect(self.page.locator(self._FLASH_MESSAGES).filter(has_text=text)).to_be_visible()

    def fill_input(self, field_name, value):
        """Type *value* into the text input or textarea named *field_name*."""
        self.page.locator(self._TEXT_FIELD.format(field_name=field_name)).fill(value)

    def wait_for_job_result_redirect(self, button_label) -> str:
        """Wait for the redirect to a job result page after a click on *button_label*, and return the job result's ID."""
        try:
            self.page.wait_for_url(self._JOB_RESULT_URL, wait_until="commit")
        except PlaywrightTimeoutError:
            raise AssertionError(
                f"{button_label} did not redirect to a job result. Page is at {self.page.url}"
            ) from None
        return self._JOB_RESULT_URL.search(self.page.url).group("pk")

    def go_back(self):
        """Navigate browser history back one step and wait for the page to settle."""
        self.page.go_back()
        self.wait_for_load()

    def click_and_wait_for_navigation(self, selector, timeout=15_000):
        """Click the first element that matches *selector* and wait for the navigation that the click starts.

        The framenavigated listener is registered before the click, so the navigation
        cannot be missed however fast it commits; a plain wait_for_load_state after the
        click can resolve against the OLD document's already-complete load state.
        """
        with self.page.expect_event("framenavigated", timeout=timeout):
            self.page.locator(selector).first.click()
        self.wait_for_load(timeout=timeout)

    @method_deprecated_in_favor_of(click_and_wait_for_navigation)
    def _click_and_wait_for_navigation(self, selector, timeout=15_000):
        """Deprecated. Call `click_and_wait_for_navigation` instead."""
        self.click_and_wait_for_navigation(selector, timeout=timeout)

    # -------------------------------------------------------------------------
    # Select2 fields
    # -------------------------------------------------------------------------

    def select2_filter_search(self, field_name, search="", within=None):
        """Click the Select2 field named *field_name* and type *search* into its search box.

        The dropdown stays open, so the caller can then assert on its options or click one of them. Pass *within* to
        find the field only inside that locator. Use it for a form in a modal when the page behind the modal has
        fields with the same names.
        """
        root = within or self.page
        root.locator(f"select[name='{field_name}'] + span.select2-container").first.click()
        # Scope to the open dropdown: list views keep every filter field's Select2 search
        # input in the DOM simultaneously, so an unscoped .first picks the wrong field.
        search_input = self.page.locator(".select2-container--open .select2-search__field").first
        search_input.wait_for(state="visible", timeout=8_000)
        search_input.fill(search)

    def expect_filter_option_count(self, text, count):
        """Assert (auto-retrying) that the open dropdown has exactly *count* options containing *text*."""
        expect(self.page.locator(self._OPEN_DROPDOWN_OPTIONS).filter(has_text=text)).to_have_count(count)

    def expect_filter_options(self, names):
        """Assert (auto-retrying) that the open dropdown lists exactly *names*, in order."""
        expect(self.page.locator(self._OPEN_DROPDOWN_OPTIONS)).to_have_text(names)

    def expect_no_filter_options(self):
        """Assert (auto-retrying) that the open dropdown shows "No results found"."""
        expect(self.page.locator(self._OPEN_DROPDOWN_MESSAGE)).to_have_text("No results found")

    def select2_filter_pick(self, field_name, search="", pick_text=None, exact=True, within=None):
        """Type-and-pick in an API-backed Select2 field, addressed by field *name*.

        Filter fields and create/edit form fields use the `nautobot-select2-api` pattern.
        The widget renders a `<span class="select2-container">` next to the hidden
        `<select>`. Options load via AJAX from the REST API, so `select_option()` cannot see
        them; the reliable gesture is click the container, type into the open dropdown's
        search field, then click the matching result.

        Args:
            field_name (str): The `name` attribute of the underlying `<select>`.
            search (str): Text typed into the dropdown's search box to narrow the options.
            pick_text (str): Visible text of the option to click; first option if None.
            exact (bool): Exact text match for *pick_text*. Pass False for fields whose
                options render an ancestry path (e.g. locations: "Parent → Child"), where
                an exact match on the bare name would never hit.
            within (Locator): Find the field only inside this locator, e.g. a modal. The open
                dropdown is searched on the whole page, because only one is open at a time.
        """
        self.select2_filter_search(field_name, search, within=within)
        if pick_text is not None:
            # Wait for the target text itself, not just any option: AJAX-backed results
            # flicker (Searching → empty → populated) and a generic wait can resolve
            # during the empty window.
            option = self.page.locator(".select2-dropdown").get_by_text(pick_text, exact=exact).first
        else:
            option = self.page.locator(".select2-results__option:not(:has-text('Searching'))").first
        option.wait_for(state="visible", timeout=10_000)
        option.click()

    def expect_related(self, field_name, record):
        """Assert (auto-retrying) that the field *field_name* selects the API *record* and shows its `display` text."""
        expect(self.page.locator(self._RELATED_FIELD.format(field_name=field_name))).to_have_value(record["id"])
        # The rendered selection also contains the clear button's "×", so check that it contains the text.
        expect(self.page.locator(self._RELATED_FIELD_SELECTION.format(field_name=field_name))).to_contain_text(
            record["display"]
        )

    def pick_related(self, field_name, record, search=None):
        """Pick the API *record* in the Select2 field *field_name* by its `display` text.

        Pass *search* when the API search does not match the `display` text.
        """
        self.select2_filter_pick(field_name, search=search or record["display"], pick_text=record["display"])

    def _select2_field(self, field_name):
        """Return the Select2 widget that a form renders for the dropdown field *field_name*."""
        return self.page.locator(f"select#id_{field_name} + span.select2-container")

    def expect_select2_field(self, field_name):
        """Assert (auto-retrying) that the Select2 widget for the dropdown field *field_name* is shown."""
        expect(self._select2_field(field_name)).to_be_visible()

    def expect_select2_field_hidden(self, field_name):
        """Assert (auto-retrying) that the Select2 widget for the dropdown field *field_name* is present but hidden."""
        widget = self._select2_field(field_name)
        expect(widget).to_have_count(1)
        expect(widget).to_be_hidden()

    def expect_select2_field_unset(self, field_name):
        """Assert (auto-retrying) that the dropdown field *field_name* shows its placeholder, which Select2 renders only while nothing is selected."""
        expect(self._select2_field(field_name).locator(".select2-selection__placeholder")).to_be_visible()

    def pick_choice(self, field_name, text):
        """Pick the option labelled *text* in the Select2 field *field_name*, whose options are fixed choices."""
        self.select2_filter_pick(field_name, search=text, pick_text=text)

    def close_select2_dropdown(self):
        """Close the open Select2 dropdown with Escape and wait until it is closed. In a modal, Escape also closes the modal."""
        expect(self.page.locator(self._OPEN_DROPDOWN)).to_have_count(1)
        self.page.keyboard.press("Escape")
        expect(self.page.locator(self._OPEN_DROPDOWN)).to_have_count(0)

    def clear_select2_field(self, field_name):
        """Click the clear "x" of the Select2 field *field_name*, then close the dropdown that Select2 opens on clear."""
        self.page.locator(self._SELECT2_CLEAR.format(field_name=field_name)).click()
        # Close the dropdown so that the caller can use `select2_filter_search` next. That method clicks the widget to
        # open the dropdown, but if the dropdown is already open, the click closes it.
        self.close_select2_dropdown()

    # -------------------------------------------------------------------------
    # Favorites
    # -------------------------------------------------------------------------

    def reveal_favorite_star(self):
        """Hover the header, without which the page title star is not actionable."""
        self.page.locator(self._HEADER).hover()

    def favorite_star(self, label):
        """Locator for the page title star, named *label*, e.g. "Add to Favorites"."""
        return self.page.locator(f'{self._FAVORITE_STAR}[aria-label="{label}"]')

    def favorite_entries(self, path):
        """Locator for the sidenav favorites flyout entries pointing at *path*."""
        return self.page.locator(f'{self._FAVORITE_ENTRY}[href="{path}"]')

    def favorite_modal(self):
        """Locator for the modal the favorite form opens in."""
        return self.page.locator(self._GENERIC_MODAL)

    def favorite_modal_field(self, name):
        """Locator for the favorite form input named *name*, `link` or `name`."""
        return self.favorite_modal().locator(f'input[name="{name}"]')

    def submit_favorite_modal(self):
        """Submit the favorite form."""
        self.favorite_modal().locator('button[type="submit"]').click()

    # -------------------------------------------------------------------------
    # Sidenav
    # -------------------------------------------------------------------------

    def _nav_tab(self, tab_name):
        """Locator for the sidenav tab named *tab_name*."""
        return self.page.locator(f'{self._NAV_TAB}[data-section-name="{tab_name}"]')

    def expect_nav_tab(self, tab_name):
        """Assert (auto-retrying) that the sidenav has exactly one tab named *tab_name*."""
        expect(self._nav_tab(tab_name)).to_have_count(1)

    def expect_no_nav_tab(self, tab_name):
        """Assert (auto-retrying) that the sidenav is on the page and has no tab named *tab_name*."""
        expect(self.page.locator(self._NAV)).to_have_count(1)
        expect(self._nav_tab(tab_name)).to_have_count(0)

    def expand_nav_tab(self, tab_name):
        """Open the flyout of sidenav tab *tab_name*, unless it is already open, and wait until it is displayed.

        The button toggles, so clicking an open tab would close it.
        """
        if not self._is_nav_tab_expanded(tab_name):
            self._nav_tab(tab_name).locator(self._NAV_TAB_BUTTON).click()
        self.expect_nav_tab_expanded(tab_name)

    def collapse_nav_tab(self, tab_name):
        """Close the flyout of sidenav tab *tab_name*, unless it is already closed, and wait until it is hidden."""
        if self._is_nav_tab_expanded(tab_name):
            self._nav_tab(tab_name).locator(self._NAV_TAB_BUTTON).click()
        self.expect_nav_tab_collapsed(tab_name)

    def _is_nav_tab_expanded(self, tab_name):
        """Return True if the flyout of sidenav tab *tab_name* is open.

        Read the tab button's `aria-expanded` attribute once, without retrying.

        Only `expand_nav_tab()` and `collapse_nav_tab()` call it, to decide whether to click. Tests assert the
        state with `expect_nav_tab_expanded()` or `expect_nav_tab_collapsed()`, which retry.
        """
        return self._nav_tab(tab_name).locator(self._NAV_TAB_BUTTON).get_attribute("aria-expanded") == "true"

    def expect_nav_tab_expanded(self, tab_name):
        """Assert (auto-retrying) that the flyout of sidenav tab *tab_name* is open and displayed."""
        tab = self._nav_tab(tab_name)
        expect(tab.locator(self._NAV_TAB_BUTTON)).to_have_attribute("aria-expanded", "true")
        expect(tab.locator(self._NAV_FLYOUT)).to_be_visible()

    def expect_nav_tab_collapsed(self, tab_name):
        """Assert (auto-retrying) that the flyout of sidenav tab *tab_name* is closed and not displayed."""
        tab = self._nav_tab(tab_name)
        expect(tab.locator(self._NAV_TAB_BUTTON)).to_have_attribute("aria-expanded", "false")
        expect(tab.locator(self._NAV_FLYOUT)).to_be_hidden()

    def _nav_group(self, tab_name, group_name):
        """Locator for the <ul> of the group labeled exactly *group_name* in sidenav tab *tab_name*.

        Group names are not unique across tabs ("Metadata" is in both Organization and Extensibility),
        so a group is always looked up within its tab.
        """
        label = self.page.locator(self._NAV_GROUP_LABEL).and_(self.page.get_by_text(group_name, exact=True))
        return self._nav_tab(tab_name).locator(self._NAV_GROUP).filter(has=label)

    def expect_nav_group(self, tab_name, group_name):
        """Assert (auto-retrying) that sidenav tab *tab_name* has exactly one group labeled *group_name*."""
        expect(self._nav_group(tab_name, group_name)).to_have_count(1)

    def nav_item_link(self, tab_name, group_name, item_name):
        """Locator for the link labeled exactly *item_name* in group *group_name* of sidenav tab *tab_name*.

        The locator matches the link even while the tab's flyout is closed, but the link can be clicked only
        after `expand_nav_tab()`.
        """
        links = self._nav_group(tab_name, group_name).locator(self._NAV_ITEM_LINK)
        return links.and_(self.page.get_by_text(item_name, exact=True))

    def expect_nav_item(self, tab_name, group_name, item_name):
        """Assert (auto-retrying) that group *group_name* of sidenav tab *tab_name* has exactly one *item_name* link."""
        expect(self.nav_item_link(tab_name, group_name, item_name)).to_have_count(1)

    # -------------------------------------------------------------------------
    # Modals
    # -------------------------------------------------------------------------

    def open_modal(self, opener, modal):
        """Click the *opener* selector and wait until the Bootstrap modal that matches *modal* has finished opening."""
        # Bootstrap ignores a hide request while a modal is still opening. Bootstrap moves focus into the modal when
        # opening finishes, so a Cancel click after this wait closes the modal. A modal with `data-bs-focus="false"`
        # never gets focus, and this wait times out on it.
        self.page.locator(opener).click()
        expect(self.page.locator(f"{modal}:focus-within")).to_be_visible()

    def close_modal(self, closer, modal):
        """Click the *closer* selector and wait until the Bootstrap modal that matches *modal* has finished hiding."""
        # Bootstrap ignores a request to open the modal again until its hide transition sets `display: none`.
        self.page.locator(closer).click()
        expect(self.page.locator(modal)).to_be_hidden()

    # -------------------------------------------------------------------------
    # Theme modal
    # -------------------------------------------------------------------------

    def theme_modal(self):
        """Locator for the theme modal."""
        return self.page.locator(self._THEME_MODAL)

    def open_theme_modal(self):
        """Click the theme button in the footer and wait until the theme modal has finished opening."""
        self.open_modal(self._THEME_MODAL_BUTTON, self._THEME_MODAL)

    def cancel_theme_modal(self):
        """Click the theme modal's Cancel button and wait until the modal has finished hiding."""
        self.close_modal(f"{self._THEME_MODAL} {self._THEME_MODAL_CANCEL}", self._THEME_MODAL)

    def expect_theme_modal_open(self):
        """Assert (auto-retrying) that the page has one theme modal and it is open, with a backdrop."""
        expect(self.theme_modal()).to_have_count(1)
        expect(self.theme_modal()).to_be_visible()
        expect(self.page.locator(self._MODAL_BACKDROP)).to_have_count(1)

    def expect_theme_modal_closed(self):
        """Assert (auto-retrying) that the page has one theme modal and it is closed, with no backdrop."""
        expect(self.theme_modal()).to_have_count(1)
        expect(self.theme_modal()).to_be_hidden()
        expect(self.page.locator(self._MODAL_BACKDROP)).to_have_count(0)

    def expect_theme_choices(self, names):
        """Assert (auto-retrying) that the theme modal lists exactly *names*, in order."""
        expect(self.theme_modal().locator(self._THEME_CHOICE_NAMES)).to_have_text(names)

    def expect_selected_theme(self, theme):
        """Assert (auto-retrying) that only the *theme* button (`light`, `dark` or `system`) is highlighted."""
        for class_name in ("border", "border-primary"):
            highlighted = self.theme_modal().locator(f"{self._THEME_CHOICE_BUTTON}.{class_name}")
            expect(highlighted).to_have_count(1)
            expect(highlighted).to_have_attribute("data-nb-theme", theme)

    # -------------------------------------------------------------------------
    # Panels
    # -------------------------------------------------------------------------

    def panel(self, title, within=None):
        """Locator for the panel card titled *title*, matched without regard to case, optionally only inside the *within* locator."""
        root = within or self.page
        heading = root.locator(self.PANEL_TITLE).filter(
            has_text=re.compile(rf"^\s*{re.escape(title)}\s*$", re.IGNORECASE)
        )
        return heading.locator(self._ENCLOSING_CARD)

    def expect_panel(self, title):
        """Assert (auto-retrying) that exactly one panel on the page is titled *title*."""
        expect(self.panel(title)).to_have_count(1)

    def expect_no_panel(self, title):
        """Assert (auto-retrying) that no panel on the page is titled *title*."""
        expect(self.panel(title)).to_have_count(0)

    def expect_panel_to_contain(self, title, text):
        """Assert (auto-retrying) that the panel titled *title* shows *text*, scoped to that one card."""
        expect(self.panel(title)).to_contain_text(text)

    def expect_panel_field(self, title, key, value):
        """Assert (auto-retrying) that in panel *title*, the row whose first cell is *key* shows *value* in its second cell."""
        key_cell = self.page.locator("td:first-child").filter(has_text=re.compile(rf"^\s*{re.escape(key)}\s*$"))
        row = self.panel(title).locator("tr").filter(has=key_cell)
        expect(row.locator("td").nth(1)).to_contain_text(value)

    def expect_panel_cell(self, title, text):
        """Assert (auto-retrying) that the panel titled *title* has a table cell whose text is exactly *text*."""
        expect(self.panel(title).get_by_role("cell", name=text, exact=True).first).to_be_visible()

    def expect_no_panel_cell(self, title, text):
        """Assert (auto-retrying) that the panel titled *title* exists and has no table cell whose text is exactly *text*.

        The check includes hidden cells, so it also works while the panel is collapsed.
        """
        panel = self.panel(title)
        expect(panel).to_have_count(1)
        expect(panel.get_by_role("cell", name=text, exact=True, include_hidden=True)).to_have_count(0)
