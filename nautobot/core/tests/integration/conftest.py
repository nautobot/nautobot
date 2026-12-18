"""Core Playwright fixtures.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
"""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import pytest

from nautobot.playwright.helpers import unique_name


@pytest.fixture
def created_grouped_tenant(create_object):
    """A tenant group with one tenant in it, plus a tenant outside it, all created for this test.

    A search by the tenant group should list the tenant in the group and leave out the tenant outside it.
    """
    group = create_object("tenancy/tenant-groups/", name=unique_name())
    tenant = create_object("tenancy/tenants/", name=unique_name(), tenant_group=group["id"])
    other = create_object("tenancy/tenants/", name=unique_name())
    return {"group": group, "tenant": tenant, "other": other}


@pytest.fixture
def created_html_select_custom_field(create_object):
    """A select custom field on locations, created for this test, whose label and one choice contain HTML markup.

    The markup has the class `import-objects-marker`, so a page that parsed it as HTML would contain an
    element with that class.
    """
    marker = "import-objects-marker"
    custom_field = create_object(
        "extras/custom-fields/",
        type="select",
        # The key must be a valid GraphQL name, so the name's dashes become underscores.
        key=unique_name().replace("-", "_").lower(),
        label=f'<b class="{marker}">Marker Label</b>',
        content_types=["dcim.location"],
    )
    choice = create_object(
        "extras/custom-field-choices/",
        custom_field=custom_field["id"],
        value=f'<b class="{marker}">Marker Choice</b>',
    )
    return {"custom_field": custom_field, "choice": choice, "marker": marker}


@pytest.fixture
def default_homepage_layout(api):
    """Reset the session user's home page layout to the default layout, and restore the saved layout on teardown.

    Writing `null` to `homepage_layout.panels` makes the home view render the default layout, with every
    panel expanded. The API token and the browser login must belong to the same user.
    """

    def _set_panels(panels):
        response = api.patch("/api/users/config/", data={"homepage_layout": {"panels": panels}})
        if not response.ok:
            pytest.fail(f"PATCH /api/users/config/ returned {response.status}: {response.text()}")

    response = api.get("/api/users/config/")
    if not response.ok:
        pytest.fail(f"GET /api/users/config/ returned {response.status}: {response.text()}")
    saved = (response.json().get("homepage_layout") or {}).get("panels")

    _set_panels(None)
    yield
    _set_panels(saved)


@pytest.fixture
def user_favorites(api):
    """Callable that sets the session user's navbar favorites. The original list is restored on teardown.

    Favorites are one JSON list in `/api/users/config/`, not REST records, so there is no
    per-record delete. The API token and the browser login must be the same user.
    """

    def _patch(favorites):
        response = api.patch("/api/users/config/", data={"navbar_favorites": favorites})
        if not response.ok:
            pytest.fail(f"PATCH /api/users/config/ returned {response.status}: {response.text()}")

    response = api.get("/api/users/config/")
    if not response.ok:
        pytest.fail(f"GET /api/users/config/ returned {response.status}: {response.text()}")
    original = response.json().get("navbar_favorites", [])

    yield lambda *favorites: _patch(list(favorites))

    _patch(original)
