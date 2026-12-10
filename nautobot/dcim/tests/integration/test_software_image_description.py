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
def created_marked_software_version(create_object, status_for):
    """A software version whose alias is HTML, with a default software image."""
    platform = create_object("dcim/platforms/", name=f"{unique_name()}-platform")
    software_version = create_object(
        "dcim/software-versions/",
        platform=platform["id"],
        version="1.0.0",
        alias=SOFTWARE_VERSION_MARKER,
        status=status_for("dcim.softwareversion")["id"],
    )
    # A default image with no device type mapping makes the Device form's summary show both names and the image link.
    create_object(
        "dcim/software-image-files/",
        software_version=software_version["id"],
        image_file_name="software-image.bin",
        default_image=True,
        status=status_for("dcim.softwareimagefile")["id"],
    )
    return software_version


@pytest.fixture
def created_marked_device(
    create_object, status_for, created_location, created_role, created_manufacturer, created_marked_software_version
):
    """A device that uses created_marked_software_version, in a device type whose model is HTML."""
    device_type = create_object("dcim/device-types/", model=DEVICE_TYPE_MARKER, manufacturer=created_manufacturer["id"])
    return create_object(
        "dcim/devices/",
        name=unique_name(),
        location=created_location["id"],
        device_type=device_type["id"],
        role=created_role["id"],
        status=status_for("dcim.device")["id"],
        software_version=created_marked_software_version["id"],
    )


@pytest.fixture
def created_marked_inventory_item(create_object, created_device, created_marked_software_version):
    """An inventory item that uses created_marked_software_version."""
    return create_object(
        "dcim/inventory-items/",
        device=created_device["device"]["id"],
        name=unique_name(),
        software_version=created_marked_software_version["id"],
    )


@pytest.fixture
def created_marked_virtual_machine(create_object, status_for, created_marked_software_version):
    """A virtual machine that uses created_marked_software_version."""
    unique = unique_name()
    cluster_type = create_object("virtualization/cluster-types/", name=f"{unique}-cluster-type")
    cluster = create_object("virtualization/clusters/", name=f"{unique}-cluster", cluster_type=cluster_type["id"])
    return create_object(
        "virtualization/virtual-machines/",
        name=f"{unique}-virtual-machine",
        cluster=cluster["id"],
        status=status_for("virtualization.virtualmachine")["id"],
        software_version=created_marked_software_version["id"],
    )


class SoftwareImageDescriptionTestCase:
    """The software image summary on the edit forms shows device type and software version names as text."""

    @pytest.mark.behavioral
    def test_device_edit_form_renders_names_as_text(self, auth_page, base_url, created_marked_device):
        """The Device edit form shows the software version and device type names as text, not as HTML."""
        form = DeviceCreatePage(auth_page, base_url)
        form.navigate_to_edit(created_marked_device["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER, DEVICE_TYPE_MARKER)

    @pytest.mark.behavioral
    def test_inventory_item_edit_form_renders_names_as_text(self, auth_page, base_url, created_marked_inventory_item):
        """The Inventory Item edit form shows the software version name as text, not as HTML."""
        form = InventoryItemFormPage(auth_page, base_url)
        form.navigate_to_edit(created_marked_inventory_item["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER)

    @pytest.mark.behavioral
    def test_virtual_machine_edit_form_renders_names_as_text(self, auth_page, base_url, created_marked_virtual_machine):
        """The Virtual Machine edit form shows the software version name as text, not as HTML."""
        form = VirtualMachineFormPage(auth_page, base_url)
        form.navigate_to_edit(created_marked_virtual_machine["id"])
        form.expect_software_image_summary_to_show_as_text(SOFTWARE_VERSION_MARKER)
