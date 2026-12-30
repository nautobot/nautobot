"""Page object for the paginator under a list view's table."""

import re

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class Paginator(BasePage):
    """The page links and the "Go to page" input under a list view's table.

    Use it together with the page object of the list view. The paginator updates through HTMX without a page load, so
    call `expect_page` after each action before taking the next one.
    """

    _PAGINATOR = "#paginator"
    _ACTIVE_PAGE = f"{_PAGINATOR} .page-item.active"

    def _go_to_input(self):
        """Return the locator of the "Go to page" number input."""
        return self.page.locator(self._PAGINATOR).get_by_role("spinbutton", name="Go to page")

    def _link(self, name):
        """Return the locator of the paginator link with the accessible name *name*."""
        return self.page.locator(self._PAGINATOR).get_by_role("link", name=name, exact=True)

    def go_to_page_with_enter(self, number):
        """Type *number* into the "Go to page" input and press Enter."""
        self._go_to_input().fill(str(number))
        self._go_to_input().press("Enter")

    def go_to_page_with_button(self, number):
        """Type *number* into the "Go to page" input and click the button next to it."""
        self._go_to_input().fill(str(number))
        self._link("Go to page").click()

    def click_page_number(self, number):
        """Click the link to page *number*."""
        self._link(str(number)).click()

    def click_previous(self):
        """Click the Previous («) link."""
        self._link("Previous").click()

    def click_next(self):
        """Click the Next (») link."""
        self._link("Next").click()

    def expect_go_to_input(self):
        """Assert (auto-retrying) that the "Go to page" input is visible."""
        expect(self._go_to_input()).to_be_visible()

    def expect_no_go_to_input(self):
        """Assert (auto-retrying) that the paginator is visible without the "Go to page" input."""
        expect(self.page.locator(self._PAGINATOR)).to_be_visible()
        expect(self._go_to_input()).to_have_count(0)

    def expect_page(self, number):
        """Assert (auto-retrying) that page *number* is the active page and is the `page` value in the URL."""
        expect(self.page.locator(self._ACTIVE_PAGE)).to_have_text(str(number))
        # Match the whole parameter, because "page=1" is also a part of "per_page=1".
        expect(self.page).to_have_url(re.compile(rf"[?&]page={number}(&|$)"))
