"""The software image summary on the Virtual Machine edit form."""

import pytest

from nautobot.virtualization.tests.integration.pages.virtual_machine_form_page import VirtualMachineFormPage


class SoftwareImageDescriptionTestCase:
    """The software image summary on the edit form shows the software version name as text."""

    @pytest.mark.behavioral
    def test_virtual_machine_edit_form_renders_names_as_text(
        self,
        auth_page,
        base_url,
        created_software_version_with_html_alias,
        created_virtual_machine_with_html_software_version,
    ):
        """The Virtual Machine edit form shows the software version name as text, not as HTML."""
        form = VirtualMachineFormPage(auth_page, base_url)
        form.navigate_to_edit(created_virtual_machine_with_html_software_version["id"])
        form.expect_software_image_summary_to_show_as_text(created_software_version_with_html_alias["alias"])
