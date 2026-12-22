"""The software image summary on the Device and Inventory Item edit forms."""

import pytest

from nautobot.dcim.tests.integration.pages.device_create_page import DeviceCreatePage
from nautobot.dcim.tests.integration.pages.inventory_item_form_page import InventoryItemFormPage


class SoftwareImageDescriptionTestCase:
    """The software image summary on the edit forms shows device type and software version names as text."""

    @pytest.mark.behavioral
    def test_device_edit_form_renders_names_as_text(
        self, auth_page, base_url, created_software_version_with_html_alias, created_device_with_html_names
    ):
        """The Device edit form shows the software version and device type names as text, not as HTML."""
        form = DeviceCreatePage(auth_page, base_url)
        form.navigate_to_edit(created_device_with_html_names["device"]["id"])
        form.expect_software_image_summary_to_show_as_text(
            created_software_version_with_html_alias["alias"],
            created_device_with_html_names["device_type"]["model"],
        )

    @pytest.mark.behavioral
    def test_inventory_item_edit_form_renders_names_as_text(
        self,
        auth_page,
        base_url,
        created_software_version_with_html_alias,
        created_inventory_item_with_html_software_version,
    ):
        """The Inventory Item edit form shows the software version name as text, not as HTML."""
        form = InventoryItemFormPage(auth_page, base_url)
        form.navigate_to_edit(created_inventory_item_with_html_software_version["id"])
        form.expect_software_image_summary_to_show_as_text(created_software_version_with_html_alias["alias"])
