"""Shared tests for a "Collapse All Groups" button and the groups it controls.

A subclass defines a `groups` fixture that opens the page under test and returns its
`CollapsibleGroups`:

    class DeviceCustomFieldsCollapseTestCase(collapse_all_button.CollapseAllButtonTestCase):
        @pytest.fixture
        def groups(self, auth_page, base_url, created_device_with_grouped_fields):
            detail = DeviceDetailPage(auth_page, base_url)
            detail.navigate(created_device_with_grouped_fields["device"]["id"])
            return detail.collapsible_groups("main", "Custom Fields")

The page must have at least two groups. The page saves in localStorage whether each group is
collapsed or expanded. Every test starts in a new browser context, which has its own
localStorage, so no test starts with groups that an earlier test collapsed.
"""

import pytest


@pytest.mark.behavioral
class CollapseAllButtonTestCase:
    """Collapsing and expanding every group with one button, the button's text, and the state after a reload."""

    # pytest does not collect a class whose __test__ is False. __init_subclass__ sets it back to True on each
    # subclass, so pytest also collects a subclass whose name does not end in "TestCase".
    __test__ = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.__test__ = True

    def test_default_groups_are_fully_expanded(self, groups):
        """Every group is expanded the first time a user opens the page."""
        groups.expect_all_expanded()

    def test_default_collapse_all_button_text_is_collapse_all_groups(self, groups):
        """The button's text is "Collapse All Groups" the first time a user opens the page."""
        groups.expect_button_text(groups.COLLAPSE_ALL_TEXT)

    def test_collapse_all_button_collapses_all(self, groups):
        """Clicking "Collapse All Groups" collapses every group."""
        groups.expect_all_expanded()

        groups.collapse_all()

        groups.expect_all_collapsed()

    def test_expand_all_button_expands_all(self, groups):
        """Clicking "Expand All Groups" expands every group."""
        groups.expect_all_expanded()
        groups.collapse_all()
        groups.expect_all_collapsed()

        groups.expand_all()

        groups.expect_all_expanded()

    def test_collapse_all_button_changes_text_to_expand_all_groups_string_after_all_groups_are_collapsed(self, groups):
        """The button's text changes to "Expand All Groups" once every group is collapsed."""
        groups.expect_all_expanded()
        groups.collapse_all()
        groups.expect_all_collapsed()

        groups.expect_button_text(groups.EXPAND_ALL_TEXT)

    def test_collapse_state_persists_after_revisit_to_page(self, groups):
        """After a reload, the groups are still collapsed, or still expanded, as the user left them."""
        groups.expect_all_expanded()

        # The button's text changes right after the browser saves the state, so check the text before each reload.
        groups.collapse_all()
        groups.expect_all_collapsed()
        groups.expect_button_text(groups.EXPAND_ALL_TEXT)
        groups.page_object.reload()
        groups.expect_all_collapsed()

        groups.expand_all()
        groups.expect_all_expanded()
        groups.expect_button_text(groups.COLLAPSE_ALL_TEXT)
        groups.page_object.reload()
        groups.expect_all_expanded()

    def test_collapse_all_from_mixed_state_collapses_every_group(self, groups):
        """Clicking "Collapse All Groups" collapses every group, even when only the first group is expanded after a reload."""
        groups.collapse_all()
        groups.expect_all_collapsed()
        groups.expand_first_group()
        groups.expect_only_first_group_expanded()
        groups.page_object.reload()
        groups.expect_only_first_group_expanded()

        groups.collapse_all()

        groups.expect_all_collapsed()
