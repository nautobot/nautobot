"""Page object for the Device add and edit forms."""

from nautobot.dcim.tests.integration.pages.software_image_summary_mixin import SoftwareImageSummaryMixin
from nautobot.playwright.object_form_page import ObjectFormPage


class DeviceCreatePage(SoftwareImageSummaryMixin, ObjectFormPage):
    """The Device add and edit forms."""

    ADD_PATH = "/dcim/devices/add/"
    EDIT_PATH = "/dcim/devices/{pk}/edit/"

    def fill_required_fields(self, name, location, device_type, role, status):
        """Fill the name and pick the required related records, given as API records."""
        self.fill_input("name", name)
        self.pick_related("role", role)
        # The API search does not match a device type's "<manufacturer> <model>" display text.
        self.pick_related("device_type", device_type, search=device_type["model"])
        self.pick_related("location", location)
        self.pick_related("status", status)
