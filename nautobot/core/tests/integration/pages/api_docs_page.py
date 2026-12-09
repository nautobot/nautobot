"""Page object for the REST API documentation page (/api/docs/), rendered by Swagger UI."""

from playwright.sync_api import expect

from nautobot.playwright.base_page import BasePage


class ApiDocsPage(BasePage):
    """The Swagger UI page that lists the REST API endpoints and can send requests to them."""

    PATH = "/api/docs/"

    # Swagger UI renders the filter box only after the API schema has loaded.
    _FILTER_INPUT = "input.operation-filter-input"
    # Swagger UI gives each endpoint block the id "operations-<tag>-<operation id>".
    _OPERATION = "#operations-{tag}-{operation_id}"
    # Clicking this summary line expands or collapses the endpoint block.
    _OPERATION_SUMMARY = ".opblock-summary-control"
    # The status code of the response to the request sent with Execute. The header row
    # has a "Code" cell with the same class, so look only in the table body.
    _RESPONSE_STATUS = ".live-responses-table tbody .response-col_status"
    # The full API schema is large and took about 25 seconds to load on a local Nautobot 3.3 stack.
    _SCHEMA_LOAD_TIMEOUT = 60_000
    # In CI, Swagger UI took longer than the default 5 seconds to show the response after Execute.
    _RESPONSE_TIMEOUT = 30_000

    def navigate(self):
        """Go to the API docs page and wait until the API schema has loaded."""
        self._goto(self.PATH)
        expect(self.page.locator(self._FILTER_INPUT)).to_be_visible(timeout=self._SCHEMA_LOAD_TIMEOUT)

    def filter_endpoints(self, text):
        """Fill the filter box with *text*, so only the endpoints whose tag or path contains it are listed."""
        self.page.locator(self._FILTER_INPUT).fill(text)

    def operation(self, tag, operation_id):
        """Locator for the endpoint block with this *tag* and *operation_id*, e.g. "dcim" and "dcim_locations_list"."""
        return self.page.locator(self._OPERATION.format(tag=tag, operation_id=operation_id))

    def try_out_operation(self, tag, operation_id):
        """Expand the endpoint block, click "Try it out", and then click "Execute" to send the request."""
        operation = self.operation(tag, operation_id)
        operation.locator(self._OPERATION_SUMMARY).click()
        operation.get_by_role("button", name="Try it out").click()
        operation.get_by_role("button", name="Execute").click()

    def expect_response_status(self, tag, operation_id, status):
        """Assert that the response to the request sent from the endpoint block has status *status*.

        Playwright retries the check until the status cell contains *status* or `_RESPONSE_TIMEOUT` ends.
        """
        expect(self.operation(tag, operation_id).locator(self._RESPONSE_STATUS)).to_have_text(
            status, timeout=self._RESPONSE_TIMEOUT
        )
