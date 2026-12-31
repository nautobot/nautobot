"""Page object for the Circuits list view (/circuits/circuits/)."""

from nautobot.playwright.list_page import ListPage


class CircuitsPage(ListPage):
    """The Circuits list view. List, filter-drawer and bulk-selection behavior comes from ListPage."""

    LIST_PATH = "/circuits/circuits/"
