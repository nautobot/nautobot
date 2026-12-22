"""Shared pytest fixture surface for the Playwright test suite.

Registered once, via `pytest_plugins` in the repository-root `conftest.py`. Per-app
`tests/integration/conftest.py` files build thin named fixtures on top of
`create_object`. The fixtures that more than one app needs (a location tree, a location,
a manufacturer, a device type, a role and a device) are defined here. Run
`pytest --fixtures nautobot/<app>/tests/integration` to list every available fixture
with its location.

The target instance is configured entirely by environment variables, so the same suite
runs against any Nautobot it can reach over HTTP. The defaults match the
development-style bootstrap that both local runs and the CI job use: an instance at
`http://localhost:8080` with the `admin`/`admin` superuser and the well-known
development API token.

- `NAUTOBOT_PLAYWRIGHT_URL`
- `NAUTOBOT_PLAYWRIGHT_USERNAME` / `NAUTOBOT_PLAYWRIGHT_PASSWORD`
- `NAUTOBOT_PLAYWRIGHT_API_TOKEN`
"""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import os
import time
from uuid import uuid4

from celery.states import READY_STATES
import pytest

from nautobot.playwright.accessibility import get_axe_core_source
from nautobot.playwright.helpers import log_in, LoginError, unique_name

PLAYWRIGHT_DEFAULT_URL = "http://localhost:8080"
# The defaults below match the documented development-instance bootstrap
# (createsuperuser admin/admin plus the well-known dev API token); they are
# never valid against a real deployment.
PLAYWRIGHT_DEFAULT_USERNAME = "admin"
PLAYWRIGHT_DEFAULT_PASSWORD = "admin"  # ruff: ignore[hardcoded-password-string]
PLAYWRIGHT_DEFAULT_API_TOKEN = "0123456789abcdef0123456789abcdef01234567"  # ruff: ignore[hardcoded-password-string]

# Sent on every browser context; the development config reads it and leaves the debug toolbar off.
DISABLE_DEBUG_TOOLBAR_HEADERS = {"X-Disable-Debug-Toolbar": "1"}


@pytest.fixture(scope="session")
def base_url(pytestconfig):
    """Root URL of the Nautobot instance under test.

    Deliberately shadows pytest-base-url's fixture of the same name so pytest-playwright
    picks up our resolution order: `--base-url` (pytest-base-url, bundled with
    pytest-playwright) wins if given; otherwise `NAUTOBOT_PLAYWRIGHT_URL`, defaulting to the
    local development-style instance.
    """
    from_cli = pytestconfig.getoption("base_url", default=None)
    return (from_cli or os.getenv("NAUTOBOT_PLAYWRIGHT_URL") or PLAYWRIGHT_DEFAULT_URL).rstrip("/")


@pytest.fixture(scope="session")
def auth_state_path(browser, base_url, tmp_path_factory):
    """Log in through the UI once per session and return the saved storage-state file.

    Every browser context created afterwards (see `browser_context_args`) starts
    from this state, so tests never repeat the login flow.
    """
    username = os.getenv("NAUTOBOT_PLAYWRIGHT_USERNAME", PLAYWRIGHT_DEFAULT_USERNAME)
    password = os.getenv("NAUTOBOT_PLAYWRIGHT_PASSWORD", PLAYWRIGHT_DEFAULT_PASSWORD)
    state_file = tmp_path_factory.mktemp("auth") / "session.json"
    context = browser.new_context(base_url=base_url, extra_http_headers=DISABLE_DEBUG_TOOLBAR_HEADERS)
    page = context.new_page()
    try:
        log_in(page, username, password)
    except LoginError as exc:
        pytest.fail(
            f"Playwright login failed against {base_url}: {exc} "
            "Check NAUTOBOT_PLAYWRIGHT_USERNAME/NAUTOBOT_PLAYWRIGHT_PASSWORD and that the instance is up."
        )
    context.storage_state(path=str(state_file))
    context.close()
    return state_file


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, base_url, auth_state_path):
    """Inject the session login state and base URL into every browser context.

    pytest-playwright's standard `page` fixture then starts authenticated, and CLI
    flags such as `--headed`, `--slowmo`, `--screenshot`, and `--tracing` keep
    working with no extra wiring.
    """
    headers = {**browser_context_args.get("extra_http_headers", {}), **DISABLE_DEBUG_TOOLBAR_HEADERS}
    return {
        **browser_context_args,
        "base_url": base_url,
        "storage_state": str(auth_state_path),
        "extra_http_headers": headers,
    }


@pytest.fixture
def auth_page(page):
    """pytest-playwright's standard `page` fixture, under a name that marks intent.

    Authentication comes from `browser_context_args`, which starts every context
    from the session login state; this alias adds no check of its own. It exists so
    a test signature signals "this test assumes a logged-in session" to the reader.
    """
    return page


@pytest.fixture(scope="session")
def api(playwright, base_url):
    """Token-authenticated `APIRequestContext` against the instance under test.

    The REST ground truth for behavioral assertions and the transport for test-data
    setup. Keeping data setup on the REST API (rather than the ORM) keeps the suite
    black-box: it needs a URL and a token, not a database connection.
    """
    token = os.getenv("NAUTOBOT_PLAYWRIGHT_API_TOKEN", PLAYWRIGHT_DEFAULT_API_TOKEN)
    context = playwright.request.new_context(
        base_url=base_url,
        extra_http_headers={"Authorization": f"Token {token}", "Accept": "application/json"},
    )
    yield context
    context.dispose()


@pytest.fixture(scope="session")
def status_for(api):
    """Callable returning the API record of a Status valid for content_type.

    Nearly every `created_*` fixture needs a status; results are cached per content
    type for the session.
    """
    cache = {}

    def _lookup(content_type):
        if content_type not in cache:
            response = api.get("/api/extras/statuses/", params={"content_types": content_type, "limit": 1})
            if not response.ok:
                pytest.fail(f"Status lookup for {content_type} returned {response.status}: {response.text()}")
            results = response.json()["results"]
            if not results:
                pytest.fail(f"No status exists for content type {content_type}")
            cache[content_type] = results[0]
        return cache[content_type]

    return _lookup


@pytest.fixture
def create_object(api):
    """Parameterized factory: create a REST object owned by this test, deleted on teardown.

    The single factory behind every per-app `created_*` fixture:

        parent = create_object("dcim/locations/", name=name, location_type=lt["id"], status=status_id)

    For an object the test creates through the UI, call `track` before the UI action.
    Teardown deletes every object matching the filters:

        create_object.track("dcim/devices/", name=name)

    Objects are deleted in the reverse of the order they were created or tracked. A 404 is expected and
    ignored, since a child may already have been removed by a parent's cascade delete.
    Any other failing status is collected and reported once every delete has been
    attempted, so a server error during cleanup is visible without leaking the records
    that had not been deleted yet.
    """
    created = []

    def _create(endpoint, **fields):
        response = api.post(f"/api/{endpoint}", data=fields)
        if not response.ok:
            pytest.fail(f"POST /api/{endpoint} returned {response.status}: {response.text()}")
        record = response.json()
        created.append((endpoint, record["id"]))
        return record

    def _track(endpoint, **filters):
        if not filters:
            pytest.fail(
                f"create_object.track({endpoint!r}) needs at least one filter, or teardown deletes every record."
            )
        created.append((endpoint, filters))

    _create.track = _track
    yield _create

    failures = []
    # Each entry is a created object's id or a tracked object's filters.
    for endpoint, target in reversed(created):
        if isinstance(target, dict):
            response = api.get(f"/api/{endpoint}", params=target)
            if not response.ok:
                failures.append(f"GET /api/{endpoint} returned {response.status}: {response.text()[:200]}")
                continue
            pks = [record["id"] for record in response.json()["results"]]
        else:
            pks = [target]
        for pk in pks:
            response = api.delete(f"/api/{endpoint}{pk}/")
            if not response.ok and response.status != 404:
                failures.append(f"DELETE /api/{endpoint}{pk}/ returned {response.status}: {response.text()[:200]}")
    if failures:
        pytest.fail("Test data teardown failed:\n" + "\n".join(failures))


@pytest.fixture
def create_view_only_user(create_object):
    """Return a callable that creates a user with the `view` permission on the given object types. Teardown deletes the user.

        user = create_view_only_user("dcim.location", "circuits.circuit")
        log_in(page, user["username"], user["password"])

    The user is not staff or a superuser and belongs to no group. It gets one object permission, with the
    `view` action on exactly *object_types*. Log in as it in a test whose browser context starts logged out,
    with `@pytest.mark.browser_context_args(storage_state=None)`. The `api` fixture still authenticates as
    the admin.

    Each user gets a new random password that passes Django's password validators.
    On teardown, `create_object` deletes the permission and then the user. Deleting the user also deletes the
    user's saved config.
    """

    def _create(*object_types):
        username = unique_name()
        password = f"Pw-{uuid4().hex}-Zz9!"
        user = create_object("users/users/", username=username, password=password)
        create_object(
            "users/permissions/",
            name=username,
            object_types=list(object_types),
            actions=["view"],
            users=[user["id"]],
        )
        return {"username": username, "password": password, "user": user}

    return _create


@pytest.fixture(scope="session")
def api_count(api):
    """Callable returning the API object count for an endpoint and filter params.

    Gives filter tests an expected count from outside the UI. Checking visible rows
    proves the rows shown match the filter, not that every matching record was shown.
    Valid only while the expected results fit on one page. Keep owned test data
    small enough to guarantee that.
    """

    def _count(endpoint, **params):
        response = api.get(f"/api/{endpoint}", params={**params, "limit": 1})
        if not response.ok:
            pytest.fail(f"GET /api/{endpoint} returned {response.status}: {response.text()}")
        return response.json()["count"]

    return _count


@pytest.fixture(scope="session")
def wait_for_job_result(api):
    """Return a function that polls a job result over the API until the job finishes, and then returns the job result record.

    The function fails the test, and reports the last status it read, if the job has not finished within *timeout* seconds.
    """

    def _wait(pk, timeout=60):
        deadline = time.monotonic() + timeout
        while True:
            response = api.get(f"/api/extras/job-results/{pk}/")
            if not response.ok:
                pytest.fail(f"GET /api/extras/job-results/{pk}/ returned {response.status}: {response.text()}")
            job_result = response.json()
            status = job_result["status"]["value"]
            if status in READY_STATES:
                return job_result
            if time.monotonic() > deadline:
                pytest.fail(f"Job result {pk} was still {status} after {timeout} seconds. Is a Celery worker running?")
            # A job has no page element to wait on, so this loop polls the API until the deadline.
            time.sleep(1)

    return _wait


@pytest.fixture
def created_location_tree(create_object, status_for):
    """A location family owned by this test, in a location type of its own.

    Creates a parent with two children, plus a decoy parent with its own child, so a
    parent-filter test can assert both inclusion (the children) and exclusion (the
    decoy's child) against records this test controls, regardless of other data in the
    instance. All records use a unique `ZZZ-test-` prefixed name and are deleted on teardown.
    """
    unique = unique_name()
    status = status_for("dcim.location")["id"]
    location_type = create_object("dcim/location-types/", name=f"{unique}-type", nestable=True)
    parent = create_object("dcim/locations/", name=f"{unique}-parent", location_type=location_type["id"], status=status)
    children = [
        create_object(
            "dcim/locations/",
            name=f"{unique}-child-{index}",
            location_type=location_type["id"],
            status=status,
            parent=parent["id"],
        )
        for index in (1, 2)
    ]
    decoy = create_object("dcim/locations/", name=f"{unique}-decoy", location_type=location_type["id"], status=status)
    decoy_child = create_object(
        "dcim/locations/",
        name=f"{unique}-decoy-child",
        location_type=location_type["id"],
        status=status,
        parent=decoy["id"],
    )
    return {"parent": parent, "children": children, "decoy": decoy, "decoy_child": decoy_child}


@pytest.fixture
def restore_page_size(api):
    """Put the user's saved list page size back after a test that sets `?per_page=`.

    Nautobot saves every `?per_page=` it serves to the user's config, so a test that
    forces a small page would leave every later test paging that small. The config
    endpoint deep-merges dicts, so merging the old `pagination` dict back would keep the
    forced `per_page`. Writing `null` first replaces the dict, then writing the old dict
    (empty if the user had none) replaces the `null`. It must end as a dict: Nautobot
    cannot save a page size under a `null`. Assumes the API token belongs to the user
    the browser logs in as, which the development bootstrap gives.
    """
    response = api.get("/api/users/config/")
    if not response.ok:
        pytest.fail(f"GET /api/users/config/ returned {response.status}: {response.text()}")
    saved = response.json().get("pagination") or {}

    yield

    for pagination in (None, saved):
        response = api.patch("/api/users/config/", data={"pagination": pagination})
        if not response.ok:
            pytest.fail(f"PATCH /api/users/config/ returned {response.status}: {response.text()}")


@pytest.fixture(scope="session")
def require_celery_worker(api):
    """Fail the test up front unless a Celery worker is running to execute the jobs it starts from the UI.

    Without a worker, a job such as Refresh Members or a bulk edit is queued but never runs,
    and the test would otherwise fail only after its poll times out.
    """
    response = api.get("/api/status/")
    if not response.ok:
        pytest.fail(f"GET /api/status/ returned {response.status}: {response.text()[:200]}")
    if not response.json()["celery-workers-running"]:
        pytest.fail("No Celery worker is running, so jobs started from the UI would never run.")


@pytest.fixture
def created_manufacturer(create_object):
    """A manufacturer owned by this test."""
    return create_object("dcim/manufacturers/", name=unique_name())


@pytest.fixture
def created_location(create_object, status_for):
    """A location created for this test, in a location type that allows devices."""
    unique = unique_name()
    location_type = create_object("dcim/location-types/", name=f"{unique}-location-type", content_types=["dcim.device"])
    return create_object(
        "dcim/locations/",
        name=f"{unique}-location",
        location_type=location_type["id"],
        status=status_for("dcim.location")["id"],
    )


@pytest.fixture
def created_device_type(create_object, created_manufacturer):
    """A device type created for this test."""
    return create_object("dcim/device-types/", model=f"{unique_name()}-model", manufacturer=created_manufacturer["id"])


@pytest.fixture
def created_role(create_object):
    """A role created for this test that allows devices."""
    return create_object("extras/roles/", name=f"{unique_name()}-role", content_types=["dcim.device"])


@pytest.fixture
def created_device(create_object, status_for, created_location, created_device_type, created_role):
    """A device created for this test, plus its related records, since the device record has only their ids."""
    status = status_for("dcim.device")
    device = create_object(
        "dcim/devices/",
        name=unique_name(),
        location=created_location["id"],
        device_type=created_device_type["id"],
        role=created_role["id"],
        status=status["id"],
    )
    return {
        "device": device,
        "location": created_location,
        "device_type": created_device_type,
        "role": created_role,
        "status": status,
    }


@pytest.fixture
def axe_core_on_load(context):
    """Load axe-core into every page that this test's browser context opens from here on.

    Use it in a test that scans many pages. `run_axe` loads axe-core itself when a page lacks it, but the
    Playwright trace (`--tracing=retain-on-failure` in CI) records the 570 KB source with every call that
    passes it. An init script is recorded once.
    """
    context.add_init_script(get_axe_core_source())
