"""The Prefix tree in the Namespace Prefixes view and the Prefixes list, and the toast for a page size that is too large."""

# pytest injects fixtures by parameter name, so a test that uses the fixture defined in this module
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

from playwright.sync_api import expect
import pytest

from nautobot.core.constants import MAX_PAGE_SIZE_DEFAULT
from nautobot.ipam.tests.integration.pages.namespace_detail_page import NamespaceDetailPage
from nautobot.ipam.tests.integration.pages.prefixes_page import PrefixesPage
from nautobot.playwright.helpers import unique_name


@pytest.fixture
def created_prefix_hierarchy(create_object, status_for):
    """Create a new Namespace with a /16 container, a /24 container inside the /16, and a /30 network inside the /24.

    Nautobot sets each prefix's parent from the other prefixes in the same namespace. Because this namespace is new,
    no other prefix in the instance appears in the tree. Returns the namespace and the three prefixes as strings,
    parent first.
    """
    status = status_for("ipam.prefix")["id"]
    namespace = create_object("ipam/namespaces/", name=unique_name())
    parent, child, grandchild = "10.0.0.0/16", "10.0.0.0/24", "10.0.0.0/30"
    for prefix, prefix_type in ((parent, "container"), (child, "container"), (grandchild, "network")):
        create_object("ipam/prefixes/", prefix=prefix, type=prefix_type, status=status, namespace=namespace["id"])
    return {"namespace": namespace, "prefixes": [parent, child, grandchild]}


class PrefixHierarchyTest:
    """The indented Prefix tree in Prefix tables, and the warning toast for a page size above the maximum."""

    # pytest collects only classes named Test* or *TestCase. `__test__ = True` makes pytest collect this class anyway,
    # so that it can keep the name of the Selenium test that it replaces.
    __test__ = True

    @pytest.mark.behavioral
    def test_parent_child_relationship_visible_in_namespace_detail_view(
        self, auth_page, base_url, created_prefix_hierarchy
    ):
        """The Namespace Prefixes view lists each prefix below its parent, indented one level deeper."""
        namespace = created_prefix_hierarchy["namespace"]
        parent, child, grandchild = created_prefix_hierarchy["prefixes"]
        detail = NamespaceDetailPage(auth_page, base_url)
        detail.navigate(namespace["id"])
        detail.open_distinct_view_tab("prefixes")
        detail.expect_url_contains(detail.PREFIXES_PATH.format(pk=namespace["id"]))

        detail.expect_prefix_rows([parent, child, grandchild])
        detail.expect_subtree_classes(parent, [])
        detail.expect_subtree_classes(child, ["nb-subtree-next-sibling"])
        detail.expect_subtree_classes(grandchild, ["nb-subtree-ancestor-next-sibling", "nb-subtree-next-sibling"])

    @pytest.mark.behavioral
    def test_parent_child_relationship_navigable_in_list_view(self, auth_page, base_url, created_prefix_hierarchy):
        """In the Prefixes list at max_depth=1, the carets expand the tree one level at a time."""
        parent, child, grandchild = created_prefix_hierarchy["prefixes"]
        prefixes = PrefixesPage(auth_page, base_url)
        prefixes.navigate(namespace=created_prefix_hierarchy["namespace"]["id"], max_depth=1)
        prefixes.expect_prefix_rows([parent])
        prefixes.expect_subtree_collapsed(parent)

        prefixes.expand_subtree(parent)
        prefixes.expect_prefix_rows([parent, child])
        prefixes.expect_subtree_expanded(parent)
        prefixes.expect_subtree_classes(child, ["nb-subtree-next-sibling"])
        prefixes.expect_subtree_collapsed(child)

        prefixes.expand_subtree(child)
        prefixes.expect_prefix_rows([parent, child, grandchild])
        prefixes.expect_subtree_expanded(child)
        # The third span takes the place of a caret, because the /30 has no children.
        prefixes.expect_subtree_classes(
            grandchild,
            ["nb-subtree-ancestor-next-sibling", "nb-subtree-next-sibling", "nb-subtree-not-expandable"],
        )

    @pytest.mark.behavioral
    @pytest.mark.usefixtures("restore_page_size")
    def test_toast_rendering(self, auth_page, base_url, created_prefix_hierarchy):
        """A page size above the maximum shows a warning toast on every load, until the user picks a smaller size."""
        namespace = created_prefix_hierarchy["namespace"]["id"]
        warning = (
            f'Requested "per_page" is too large. No more than {MAX_PAGE_SIZE_DEFAULT} items may be displayed at a time.'
        )
        prefixes = PrefixesPage(auth_page, base_url)
        prefixes.navigate(namespace=namespace)
        expect(prefixes.data_row()).to_be_visible()
        prefixes.expect_no_toast()

        # The dropdown lists only the `PER_PAGE_DEFAULTS` sizes, so the test puts the too-large size in the URL.
        prefixes.navigate(namespace=namespace, per_page=MAX_PAGE_SIZE_DEFAULT + 1)
        prefixes.expect_toast("warning", warning)

        prefixes.reload()
        prefixes.expect_toast("warning", warning)

        prefixes.select_page_size(25)
        prefixes.reload()
        expect(prefixes.data_row()).to_be_visible()
        prefixes.expect_page_size(25)
        prefixes.expect_no_toast()
