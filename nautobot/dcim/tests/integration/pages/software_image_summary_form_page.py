"""Shared page object for the add and edit forms that list the software images of the selected software version.

Subclasses set ADD_PATH and EDIT_PATH:

    class InventoryItemFormPage(SoftwareImageSummaryFormPage):
        ADD_PATH = "/dcim/inventory-items/add/"
        EDIT_PATH = "/dcim/inventory-items/{pk}/edit/"
"""

from playwright.sync_api import expect

from nautobot.playwright.object_form_page import ObjectFormPage


class SoftwareImageSummaryFormPage(ObjectFormPage):
    """An add or edit form that lists the selected software version's images below the Software Version field."""

    EDIT_PATH = ""  # REQUIRED in subclass, e.g. "/dcim/devices/{pk}/edit/"

    _SUMMARY = "#software_version_image_description"
    # The form script adds one link per image after the API responds. Until then the list has only a placeholder item.
    _IMAGE_LINK = "#software_version_image_list a"
    # The test data puts this class on a `<b>` element inside each name.
    # The element exists only if the summary inserted a name as HTML.
    _NAME_MARKUP = f"{_SUMMARY} .ncsat-marker"

    def __init__(self, page, base_url):
        """Fail fast on a subclass that forgot to set `EDIT_PATH`."""
        if not self.EDIT_PATH:
            raise ValueError(f"{type(self).__name__} must set EDIT_PATH (e.g. '/dcim/devices/{{pk}}/edit/').")
        super().__init__(page, base_url)

    def navigate_to_edit(self, pk):
        """Go to the edit form of the object *pk*."""
        self._goto(self.EDIT_PATH.format(pk=pk))

    def expect_software_image_summary_to_show_as_text(self, *names):
        """Assert (auto-retrying) that the software image summary shows each of *names* as text, not as HTML."""
        expect(self.page.locator(self._IMAGE_LINK).first).to_be_visible()
        summary = self.page.locator(self._SUMMARY)
        for name in names:
            expect(summary).to_contain_text(name)
        expect(self.page.locator(self._NAME_MARKUP)).to_have_count(0)
