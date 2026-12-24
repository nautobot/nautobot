"""Page object for the Prefixes list view (/ipam/prefixes/)."""

from nautobot.ipam.tests.integration.pages.prefix_tree_mixin import PrefixTreeMixin
from nautobot.playwright.list_page import ListPage


class PrefixesPage(PrefixTreeMixin, ListPage):
    """The Prefixes list view. List, paginator and filter-drawer behavior comes from `ListPage`."""

    LIST_PATH = "/ipam/prefixes/"
