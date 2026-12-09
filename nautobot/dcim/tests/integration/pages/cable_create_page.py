"""Page object for the Cable create form (/dcim/cables/add/).

The `<port>_connect` URLs, such as /dcim/interfaces/<pk>/connect/interface/, redirect into this form with
the A side already filled in from the query string.
"""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class CableCreatePage(BasePage):
    """The Cable create form, reached from an interface's Connect action."""

    ADD_PATH = "/dcim/cables/add/"
    INTERFACE_CONNECT_PATH = "/dcim/interfaces/{pk}/connect/interface/"

    # Each lane side has a parent field (the Device) and a termination field (the Interface), named by side
    # and connector number. A plain cable has one connector on each side.
    _B_PARENT_FIELD = "b_conn_1_parent"
    _B_TERMINATION_FIELD = "b_conn_1_termination"
    _SELECT = "select[name='{field_name}']"
    # Select2 shows the selected option's text here, next to the hidden <select>.
    _RENDERED_SELECTION = "select[name='{field_name}'] + span.select2-container .select2-selection__rendered"

    def navigate_from_interface(self, interface_id):
        """Open the Connect form of the interface *interface_id* and wait for the cable form it redirects to."""
        self._goto(self.INTERFACE_CONNECT_PATH.format(pk=interface_id))
        self.expect_url_contains(self.ADD_PATH)
        expect(self.page.locator(self._SELECT.format(field_name=self._B_TERMINATION_FIELD))).to_be_attached()

    def pick_b_device(self, device):
        """Pick the API *device* record as the B-side parent."""
        self.select2_filter_pick(self._B_PARENT_FIELD, search=device["name"], pick_text=device["name"])

    def open_b_terminations(self):
        """Open the B-side termination dropdown with an empty search, so it lists every choice."""
        self.select2_filter_search(self._B_TERMINATION_FIELD)

    def close_dropdown(self):
        """Close the open Select2 dropdown with Escape and wait until it has closed."""
        self.page.keyboard.press("Escape")
        expect(self.page.locator(".select2-container--open")).to_have_count(0)

    def pick_b_termination(self, name):
        """Pick the interface named *name* as the B-side termination."""
        self.select2_filter_pick(self._B_TERMINATION_FIELD, search=name, pick_text=name)

    def expect_dropdown_options(self, names):
        """Assert (auto-retrying) that the open dropdown lists exactly *names*, in order."""
        expect(self.page.locator(self._OPEN_DROPDOWN_OPTIONS)).to_have_text(names)

    def expect_b_termination(self, interface):
        """Assert (auto-retrying) that the API *interface* record is the selected B-side termination."""
        expect(self.page.locator(self._SELECT.format(field_name=self._B_TERMINATION_FIELD))).to_have_value(
            interface["id"]
        )
        # The rendered selection can also hold the clear button's "×", so match by containment.
        expect(
            self.page.locator(self._RENDERED_SELECTION.format(field_name=self._B_TERMINATION_FIELD))
        ).to_contain_text(interface["name"])

    def expect_no_b_termination(self, cleared_name):
        """Assert (auto-retrying) that no B-side termination is selected and *cleared_name* is no longer shown."""
        expect(self.page.locator(self._SELECT.format(field_name=self._B_TERMINATION_FIELD))).to_have_value("")
        expect(
            self.page.locator(self._RENDERED_SELECTION.format(field_name=self._B_TERMINATION_FIELD))
        ).not_to_contain_text(cleared_name)
