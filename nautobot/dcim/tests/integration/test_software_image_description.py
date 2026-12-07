"""The software image summary on the Device, Inventory Item and Virtual Machine edit forms."""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import pytest

from nautobot.dcim.tests.integration.pages.device_create_page import DeviceCreatePage
from nautobot.dcim.tests.integration.pages.inventory_item_form_page import InventoryItemFormPage
from nautobot.playwright.helpers import unique_name
from nautobot.virtualization.tests.integration.pages.virtual_machine_form_page import VirtualMachineFormPage

DEVICE_TYPE_MARKER = '<b class="ncsat-marker">device type</b>'
SOFTWARE_VERSION_MARKER = '<b class="ncsat-marker">software version</b>'


@pytest.fixture
def created_marked_software_version(create_object, status_for, created_location, created_role, created_manufacturer):
    """A software version whose alias is HTML, and a device, an inventory item and a virtual machine that use it.

    The device's device type also has HTML as its model.
    """
    unique = unique_name()
    platform = create_object("dcim/platforms/", name=f"{unique}-platform")
    software_version = create_object(
        "dcim/software-versions/",
        platform=platform["id"],
        version="1.0.0",
        alias=SOFTWARE_VERSION_MARKER,
        status=status_for("dcim.softwareversion")["id"],
    )
    # The Device form names the device type only when it shows a default image that is mapped to no device type.
    create_object(
        "dcim/software-image-files/",
        software_version=software_version["id"],
        image_file_name="software-image.bin",
        default_image=True,
        status=status_for("dcim.softwareimagefile")["id"],
    )
    device_type = create_object("dcim/device-types/", model=DEVICE_TYPE_MARKER, manufacturer=created_manufacturer["id"])
    device = create_object(
        "dcim/devices/",
        name=f"{unique}-device",
        location=created_location["id"],
        device_type=device_type["id"],
        role=created_role["id"],
        status=status_for("dcim.device")["id"],
        software_version=software_version["id"],
    )
    inventory_item = create_object(
        "dcim/inventory-items/",
        device=device["id"],
        name=f"{unique}-inventory-item",
        software_version=software_version["id"],
    )
    cluster_type = create_object("virtualization/cluster-types/", name=f"{unique}-cluster-type")
    cluster = create_object("virtualization/clusters/", name=f"{unique}-cluster", cluster_type=cluster_type["id"])
    virtual_machine = create_object(
        "virtualization/virtual-machines/",
        name=f"{unique}-virtual-machine",
        cluster=cluster["id"],
        status=status_for("virtualization.virtualmachine")["id"],
        software_version=software_version["id"],
    )
    return {"device": device, "inventory_item": inventory_item, "virtual_machine": virtual_machine}


class SoftwareImageDescriptionTestCase:
    """The software image summary on the edit forms shows device type and software version names as text."""

    @pytest.mark.behavioral
    def test_device_edit_form_renders_names_as_text(self, auth_page, base_url, created_marked_software_version):
        """The Device edit form shows the software version and device type names as text, not as HTML."""
        form = DeviceCreatePage(auth_page, base_url)
        form.navigate_to_edit(created_marked_software_version["device"]["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER, DEVICE_TYPE_MARKER)

    @pytest.mark.behavioral
    def test_inventory_item_edit_form_renders_names_as_text(self, auth_page, base_url, created_marked_software_version):
        """The Inventory Item edit form shows the software version name as text, not as HTML."""
        form = InventoryItemFormPage(auth_page, base_url)
        form.navigate_to_edit(created_marked_software_version["inventory_item"]["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER)

    @pytest.mark.behavioral
    def test_virtual_machine_edit_form_renders_names_as_text(
        self, auth_page, base_url, created_marked_software_version
    ):
        """The Virtual Machine edit form shows the software version name as text, not as HTML."""
        form = VirtualMachineFormPage(auth_page, base_url)
        form.navigate_to_edit(created_marked_software_version["virtual_machine"]["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER)
