"""Page object for the Inventory Item add and edit forms."""

from nautobot.dcim.tests.integration.pages.software_image_summary_mixin import SoftwareImageSummaryMixin
from nautobot.playwright.object_form_page import ObjectFormPage


class InventoryItemFormPage(SoftwareImageSummaryMixin, ObjectFormPage):
    """The Inventory Item add and edit forms."""

    ADD_PATH = "/dcim/inventory-items/add/"
    EDIT_PATH = "/dcim/inventory-items/{pk}/edit/"
