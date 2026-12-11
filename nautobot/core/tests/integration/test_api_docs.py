"""The REST API documentation page (/api/docs/), rendered by Swagger UI."""

import pytest

from nautobot.core.tests.integration.pages.api_docs_page import ApiDocsPage


class SwaggerUITestCase:
    """Tests that send requests to REST API endpoints from the API docs page."""

    @pytest.mark.behavioral
    def test_location_list_endpoint_returns_200(self, auth_page, base_url):
        """Sending a request to the location list endpoint from the API docs page returns status 200."""
        api_docs = ApiDocsPage(auth_page, base_url)
        api_docs.navigate()

        api_docs.filter_endpoints("/dcim/locations/")
        api_docs.try_out_operation("dcim", "dcim_locations_list")
        api_docs.expect_response_status("dcim", "dcim_locations_list", "200")
