"""Shared page object for the page that confirms the deletion of one object."""

from nautobot.playwright.base_page import BasePage


class ObjectDeletePage(BasePage):
    """The confirmation page that the Delete button on a detail view opens."""

    _CONFIRM = "button[name='_confirm']"

    def confirm_delete(self):
        """Click Confirm and wait for the redirect to the model's list view."""
        self._click_and_wait_for_navigation(self._CONFIRM)
