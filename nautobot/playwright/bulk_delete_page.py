"""Shared page object for the bulk delete confirmation page.

Delete Selected and Delete All open this page from any list view, at the list's path
plus `delete/`. The page shows the selection that the list posts to it, so a test opens
it from the list and not by URL.
"""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class BulkDeletePage(BasePage):
    """The confirmation page for deleting the objects selected on a list view."""

    # The confirmation page lists the selected ids as hidden pk inputs.
    _BULK_DELETE_PKS = "form input[type='hidden'][name='pk']"
    _BULK_DELETE_CONFIRM = "button[name='_confirm'][type='submit']"
    _BULK_DELETE_WARNING = "#confirm-bulk-deletion"

    def expect_bulk_delete_count(self, count):
        """Assert (auto-retrying) that the confirmation page's warning and its confirm button both show *count* as the number of objects to delete."""
        expect(self.page.locator(self._BULK_DELETE_WARNING)).to_contain_text(
            f"The following operation will delete {count} "
        )
        expect(self.page.locator(self._BULK_DELETE_CONFIRM)).to_contain_text(f"Delete these {count} ")

    def get_bulk_delete_pks(self) -> list:
        """IDs of the objects the confirmation page will delete, read from its hidden pk inputs. Reads once, with no retry."""
        return [pk.get_attribute("value") for pk in self.page.locator(self._BULK_DELETE_PKS).all()]

    def confirm_bulk_delete(self) -> str:
        """Confirm the deletion and return the job result ID as soon as the browser starts loading the job result page."""
        self.page.locator(self._BULK_DELETE_CONFIRM).click()
        return self.wait_for_job_result_redirect("Confirm")
