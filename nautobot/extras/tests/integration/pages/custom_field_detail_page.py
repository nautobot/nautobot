"""Page object for the Custom Field detail view (/extras/custom-fields/<pk>/)."""

from playwright.sync_api import expect

from nautobot.playwright.detail_page import DetailPage


class CustomFieldDetailPage(DetailPage):
    """The Custom Field detail view. Adds checks of the Custom Field Choices panel to DetailPage."""

    DETAIL_PATH = "/extras/custom-fields/{pk}/"
    VERBOSE_NAME = "Custom Field"

    _CHOICES_PANEL = "Custom Field Choices"
    # The panel's table has a Value column and a Weight column, and lists the choices by weight, then value.
    _CHOICE_VALUE_CELLS = "tbody tr td:first-child"

    def expect_choice(self, value):
        """Assert (auto-retrying) that the Custom Field Choices panel lists *value*."""
        self.expect_panel_cell(self._CHOICES_PANEL, value)

    def expect_choices(self, values):
        """Assert (auto-retrying) that the Value column of the Custom Field Choices panel lists exactly *values*, in that order."""
        expect(self.panel(self._CHOICES_PANEL).locator(self._CHOICE_VALUE_CELLS)).to_have_text(values)

    def expect_no_choice(self, value):
        """Assert (auto-retrying) that the Custom Field Choices panel does not list *value*."""
        self.expect_no_panel_cell(self._CHOICES_PANEL, value)
