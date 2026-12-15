"""Page object for the add and edit forms that list the software images of the selected software version."""

from playwright.sync_api import expect

from nautobot.playwright.object_form_page import ObjectFormPage


class SoftwareImageSummaryFormPage(ObjectFormPage):
    """An add or edit form that lists the selected software version's images below the Software Version field."""

    _SUMMARY = "#software_version_image_description"
    # The form script fills the summary and adds these links in the same API callback.
    # A visible link means the summary text is complete.
    _IMAGE_LINK = "#software_version_image_list a"
    # Each name in the test data contains a `<b>` element with this class.
    # The summary contains that element only if it inserted a name as HTML instead of as text.
    _NAME_MARKUP = f"{_SUMMARY} .ncsat-marker"

    def expect_software_image_summary_to_show_as_text(self, *names):
        """Assert (auto-retrying) that the software image summary shows each of *names* as text, not as HTML."""
        expect(self.page.locator(self._IMAGE_LINK).first).to_be_visible()
        summary = self.page.locator(self._SUMMARY)
        for name in names:
            expect(summary).to_contain_text(name)
        expect(self.page.locator(self._NAME_MARKUP)).to_have_count(0)
