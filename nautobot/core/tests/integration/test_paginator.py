"""The paginator under a list view's table, tested on the Locations list view."""

import pytest

from nautobot.dcim.tests.integration.pages.locations_page import LocationsPage


@pytest.mark.usefixtures("restore_page_size")
class PaginatorTestCase:
    """The "Go to page" input and the page links.

    The tests filter the list to the two children of one parent, so one row per page gives exactly two pages.
    """

    def test_pagination_input_field(self, auth_page, base_url, created_location_tree):
        """The "Go to page" input is shown only when the list has more than one page."""
        parent = created_location_tree["parent"]
        locations = LocationsPage(auth_page, base_url)

        locations.navigate(parent=parent["id"], per_page=1)
        locations.expect_row_count(1)
        locations.expect_go_to_page_input()

        locations.navigate(parent=parent["id"], per_page=50)
        locations.expect_row_count(2)
        locations.expect_no_go_to_page_input()

    @pytest.mark.behavioral
    def test_pagination_routing(self, auth_page, base_url, created_location_tree):
        """The "Go to page" input opens the entered page, both with Enter and with the button."""
        first_child, second_child = created_location_tree["children"]
        locations = LocationsPage(auth_page, base_url)
        locations.navigate(parent=created_location_tree["parent"]["id"], per_page=1)

        locations.go_to_page_with_enter(2)
        locations.expect_page_number(2)
        locations.expect_only_location(second_child["name"])

        locations.go_to_page_with_button(1)
        locations.expect_page_number(1)
        locations.expect_only_location(first_child["name"])

    @pytest.mark.behavioral
    def test_page_links_pagination(self, auth_page, base_url, created_location_tree):
        """The page number, Previous and Next links each open the right page."""
        first_child, second_child = created_location_tree["children"]
        locations = LocationsPage(auth_page, base_url)
        locations.navigate(parent=created_location_tree["parent"]["id"], per_page=1)

        locations.click_page_number(2)
        locations.expect_page_number(2)
        locations.expect_only_location(second_child["name"])

        locations.click_previous_page()
        locations.expect_page_number(1)
        locations.expect_only_location(first_child["name"])

        locations.click_next_page()
        locations.expect_page_number(2)
        locations.expect_only_location(second_child["name"])
