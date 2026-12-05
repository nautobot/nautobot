"""Page object for the Custom Field detail view (/extras/custom-fields/<pk>/)."""

from nautobot.playwright.detail_page import DetailPage


class CustomFieldDetailPage(DetailPage):
    """The Custom Field detail view. Adds checks of the Custom Field Choices panel to DetailPage."""

    DETAIL_PATH = "/extras/custom-fields/{pk}/"
    VERBOSE_NAME = "Custom Field"

    _CHOICES_PANEL = "Custom Field Choices"

    def expect_choice(self, value):
        """Assert (auto-retrying) that the Custom Field Choices panel lists *value*."""
        self.expect_panel_cell(self._CHOICES_PANEL, value)

    def expect_no_choice(self, value):
        """Assert (auto-retrying) that the Custom Field Choices panel does not list *value*."""
        self.expect_no_panel_cell(self._CHOICES_PANEL, value)
