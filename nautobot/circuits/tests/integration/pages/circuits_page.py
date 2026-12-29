"""Page object for the Circuits list view (/circuits/circuits/)."""

from nautobot.playwright.list_page import ListPage


class CircuitsPage(ListPage):
    """The Circuits list view. List, filter-drawer and bulk-selection behavior comes from ListPage."""

    LIST_PATH = "/circuits/circuits/"

    # The circuit ID column links to the circuit's detail view.
    _CIRCUIT_LINK = "{rows} a:text-is('{cid}')"

    def filter_by_circuit_type(self, circuit_type_name):
        """Open the filter drawer and filter the list by the circuit type named *circuit_type_name*."""
        self.open_filter_drawer()
        self.pick_filter_value("circuit_type", circuit_type_name)
        self.apply_filters()

    def open_circuit(self, cid):
        """Click the link of the circuit whose circuit ID is *cid* and wait for its detail view to load."""
        self.click_and_wait_for_navigation(self._CIRCUIT_LINK.format(rows=self._DATA_ROWS, cid=cid))
