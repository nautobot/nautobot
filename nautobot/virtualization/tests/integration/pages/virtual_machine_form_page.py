"""Page object for the Virtual Machine add and edit forms."""

from nautobot.dcim.tests.integration.pages.software_image_summary_form_page import SoftwareImageSummaryFormPage


class VirtualMachineFormPage(SoftwareImageSummaryFormPage):
    """The Virtual Machine add and edit forms."""

    ADD_PATH = "/virtualization/virtual-machines/add/"
    EDIT_PATH = "/virtualization/virtual-machines/{pk}/edit/"
