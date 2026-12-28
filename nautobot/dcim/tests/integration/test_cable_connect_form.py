"""Tests for the cable create form that opens from an interface's Connect action."""

import pytest

from nautobot.dcim.tests.integration.pages.cable_create_page import CableCreatePage


class CableConnectFormTestCase:
    """Check the B-side fields of the cable form that opens from an interface."""

    @pytest.mark.behavioral
    def test_js_functionality(self, auth_page, base_url, created_cable_endpoints):
        """The B-side termination dropdown leaves out the A-side interface.

        Changing the B-side device clears the selected B-side termination.
        """
        interface_1, interface_2, interface_3 = created_cable_endpoints["device_1_interfaces"]
        form = CableCreatePage(auth_page, base_url)
        form.navigate_from_interface(interface_1["id"])

        form.pick_b_device(created_cable_endpoints["device_1"])
        form.open_b_terminations()
        # Interface 1 is the A-side termination, so the B-side dropdown does not list it.
        form.expect_filter_options([interface_2["display"], interface_3["display"]])
        form.close_select2_dropdown()

        form.pick_b_termination(interface_2)
        form.expect_b_termination(interface_2)

        form.pick_b_device(created_cable_endpoints["device_2"])
        form.expect_no_b_termination()
