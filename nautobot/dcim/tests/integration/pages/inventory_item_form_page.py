"""Page object for the Inventory Item add and edit forms."""

from nautobot.dcim.tests.integration.pages.software_image_summary_form_page import SoftwareImageSummaryFormPage


class InventoryItemFormPage(SoftwareImageSummaryFormPage):
    """The Inventory Item add and edit forms."""

    ADD_PATH = "/dcim/inventory-items/add/"
    EDIT_PATH = "/dcim/inventory-items/{pk}/edit/"
