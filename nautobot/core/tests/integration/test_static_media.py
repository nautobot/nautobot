"""The "Static Media Failure" banner, which a page shows when one of its static files does not load."""

import re

from playwright.sync_api import expect
import pytest

from nautobot.playwright.base_page import BasePage
from nautobot.playwright.home_page import HomePage

# The home page, the REST API root, GraphiQL, the REST API docs and the admin site. Each has its own template.
PAGES = (
    "/",
    "/api/",
    "/graphql/",
    "/api/docs/",
    "/admin/",
)


class StaticMediaFailureTestCase:
    """A page shows the "Static Media Failure" banner only when one of its static files does not load."""

    @pytest.mark.parametrize("path", PAGES)
    def test_for_static_media_failure(self, auth_page, base_url, path):
        """The page opens without a redirect, and all its static files load."""
        response = auth_page.goto(path)
        assert response.status == 200, f"Expected 200 from {path}, got {response.status}"
        # GraphiQL can add a fragment to the URL.
        expect(auth_page).to_have_url(re.compile(rf"^{re.escape(base_url + path)}(#.*)?$"))
        BasePage(auth_page, base_url).expect_no_static_media_failure()

    @pytest.mark.behavioral
    def test_banner_shown_when_static_file_fails(self, auth_page, base_url):
        """The home page shows the banner when one of its stylesheets does not load."""
        home = HomePage(auth_page, base_url)
        home.fail_static_file("dist/css/materialdesignicons.css")
        home.navigate()
        home.expect_static_media_failure()
