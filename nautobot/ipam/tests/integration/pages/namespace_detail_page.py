"""Page object for the Namespace detail view (/ipam/namespaces/<pk>/) and its Prefixes view."""

from nautobot.ipam.tests.integration.pages.prefix_tree_mixin import PrefixTreeMixin
from nautobot.playwright.detail_page import DetailPage


class NamespaceDetailPage(PrefixTreeMixin, DetailPage):
    """The Namespace detail view. The Prefixes tab opens a view of its own, at `PREFIXES_PATH`."""

    DETAIL_PATH = "/ipam/namespaces/{pk}/"
    VERBOSE_NAME = "Namespace"
    PREFIXES_PATH = "/ipam/namespaces/{pk}/prefixes/"
