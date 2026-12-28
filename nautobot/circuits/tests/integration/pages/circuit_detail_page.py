"""Page object for the Circuit detail view (/circuits/circuits/<pk>/)."""

from nautobot.playwright.detail_page import DetailPage


class CircuitDetailPage(DetailPage):
    """The Circuit detail view, with its Circuit panel and one Termination panel per side."""

    DETAIL_PATH = "/circuits/circuits/{pk}/"
    VERBOSE_NAME = "Circuit"

    # The Add button in the header of the "Termination - <side> Side" panel. It renders only while that side has no
    # termination, and its URL is the only place on the page that names the side.
    _ADD_TERMINATION_BUTTON = "a[href$='/terminations/add/?term_side={side}']"

    @staticmethod
    def termination_panel_title(side):
        """Return the title of the Termination panel for *side* ("A" or "Z")."""
        return f"Termination - {side} Side"

    def click_add_termination(self, side):
        """Click the Add button of the Termination panel for *side* ("A" or "Z") and wait for the add form to load."""
        self.click_and_wait_for_navigation(self._ADD_TERMINATION_BUTTON.format(side=side))
