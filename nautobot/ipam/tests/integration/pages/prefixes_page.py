"""Page object for the Prefixes list view (/ipam/prefixes/), and the Prefix tree that every Prefix table renders."""

from playwright.sync_api import expect

from nautobot.playwright.list_page import ListPage


class PrefixTreeMixin:
    """Prefix rows, their indent spans and their expand carets, in any table that renders `PrefixTable`."""

    # The prefix column's cell. Every Prefix row has one. Header and footer rows do not.
    _TREE_CELL = "td.nb-tree-element"
    _PREFIX_ROWS = f"table tbody tr:has({_TREE_CELL})"
    # The prefix link has the id copy_<pk>. The copy button next to the link uses that id to find the text to copy.
    _PREFIX_LINK = f"{_TREE_CELL} a[id^='copy_']"
    # The table renders one span per ancestor. In an expandable table, it also renders a placeholder span on each row
    # that has no children. tree.js then adds the nb-subtree-*-sibling classes that draw the tree lines.
    _SUBTREE_SPAN = f"{_TREE_CELL} span.nb-subtree"
    # An expandable table renders a caret button on each row that has children.
    _CARET = f"{_TREE_CELL} button.nb-subtree-expandable"
    _EXPANDED_CLASS = "nb-subtree-expanded"

    def _prefix_row(self, prefix):
        """Return the locator for the row of *prefix*."""
        return self.page.locator(self._PREFIX_ROWS).filter(has=self.page.get_by_role("link", name=prefix, exact=True))

    def _caret(self, prefix):
        """Return the locator for the expand caret in the row of *prefix*."""
        return self._prefix_row(prefix).locator(self._CARET)

    def expect_prefix_rows(self, prefixes):
        """Assert (auto-retrying) that the table shows the rows of *prefixes* and no other rows, in that order."""
        rows = self.page.locator(self._PREFIX_ROWS)
        expect(rows).to_have_count(len(prefixes))
        expect(rows.locator(self._PREFIX_LINK)).to_have_text(prefixes)

    def expect_subtree_classes(self, prefix, classes):
        """Assert (auto-retrying) that the row of *prefix* has one indent span per class in *classes*.

        The span at each position must have the class at the same position in *classes*. A span can also have other
        classes.
        """
        spans = self._prefix_row(prefix).locator(self._SUBTREE_SPAN)
        expect(spans).to_have_count(len(classes))
        for index, css_class in enumerate(classes):
            expect(spans.nth(index)).to_contain_class(css_class)

    def expand_subtree(self, prefix):
        """Click the caret in the row of *prefix* to show its child prefixes."""
        self._caret(prefix).click()

    def collapse_subtree(self, prefix):
        """Click the caret in the row of *prefix* to hide its child prefixes."""
        self._caret(prefix).click()

    def expect_subtree_expanded(self, prefix):
        """Assert (auto-retrying) that the caret in the row of *prefix* has the expanded class."""
        expect(self._caret(prefix)).to_contain_class(self._EXPANDED_CLASS)

    def expect_subtree_collapsed(self, prefix):
        """Assert (auto-retrying) that the row of *prefix* has a caret and that the caret is collapsed."""
        expect(self._caret(prefix)).to_have_count(1)
        expect(self._caret(prefix)).not_to_contain_class(self._EXPANDED_CLASS)


class PrefixesPage(PrefixTreeMixin, ListPage):
    """The Prefixes list view. List, paginator and filter-drawer behavior comes from `ListPage`."""

    LIST_PATH = "/ipam/prefixes/"
