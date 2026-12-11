"""Shared page object for the Job Result detail view (/extras/job-results/<pk>/).

Bulk edit and bulk delete in every app redirect to this view, so this page object is in the
shared package instead of with the extras tests.
"""

from playwright.sync_api import expect

from nautobot.playwright.detail_page import DetailPage


class JobResultPage(DetailPage):
    """The Job Result detail view."""

    DETAIL_PATH = "/extras/job-results/{pk}/"
    VERBOSE_NAME = "Job Result"

    _SUMMARY_PANEL = "Summary of Results"
    # The status badge keeps this id through every refresh of the summary panel.
    _STATUS = "#pending-result-label"

    def expect_job_description(self, description):
        """Assert (auto-retrying) that the summary panel shows *description* as the Job Description."""
        self.expect_panel_field(self._SUMMARY_PANEL, "Job Description", description)

    def expect_status(self, status):
        """Assert (auto-retrying) that the status badge shows *status* (e.g. "Completed")."""
        expect(self.page.locator(self._STATUS)).to_have_text(status)
