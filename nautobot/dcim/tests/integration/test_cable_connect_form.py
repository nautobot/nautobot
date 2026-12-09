"""Cable create form, reached from an interface's Connect action."""

import pytest

from nautobot.dcim.tests.integration.pages.cable_create_page import CableCreatePage


class CableConnectFormTestCase:
    """The B-side fields of the cable form for an interface."""

    @pytest.mark.behavioral
    def test_js_functionality(self, auth_page, base_url, created_cable_endpoints):
        """The B side leaves out the A-side interface, and changing the B-side device clears the B-side interface."""
        interface_1, interface_2, _ = created_cable_endpoints["device_1_interfaces"]
        form = CableCreatePage(auth_page, base_url)
        form.navigate_from_interface(interface_1["id"])

        form.pick_b_device(created_cable_endpoints["device_1"])
        form.open_b_terminations()
        # Interface 1 is the A side, so it is not a B-side choice.
        form.expect_dropdown_options(["Interface 2", "Interface 3"])
        form.close_dropdown()

        form.pick_b_termination("Interface 2")
        form.expect_b_termination(interface_2)

        form.pick_b_device(created_cable_endpoints["device_2"])
        form.expect_no_b_termination("Interface 2")
