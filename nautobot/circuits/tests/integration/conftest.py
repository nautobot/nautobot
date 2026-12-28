"""Circuits Playwright fixtures: thin named fixtures over the shared `create_object` factory.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
Fixtures here decide which objects a circuits test starts from.
"""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import pytest

from nautobot.core.tests.integration import conftest as core_conftest
from nautobot.extras.tests.integration import conftest as extras_conftest
from nautobot.playwright.helpers import unique_name

# pytest finds a fixture by its name in this module, so these make the core and extras fixtures available to circuits
# tests.
created_grouped_tenant = core_conftest.created_grouped_tenant
update_object = extras_conftest.update_object


@pytest.fixture
def created_provider(create_object):
    """A provider created for this test."""
    return create_object("circuits/providers/", name=f"{unique_name()}-provider")


@pytest.fixture
def created_circuit_type(create_object):
    """A circuit type created for this test."""
    return create_object("circuits/circuit-types/", name=f"{unique_name()}-circuit-type")


@pytest.fixture
def circuit_status(status_for):
    """An existing status that is valid for circuits. The test does not own it, so teardown does not delete it."""
    return status_for("circuits.circuit")


@pytest.fixture
def created_circuit(create_object, created_provider, created_circuit_type, circuit_status):
    """A circuit created for this test, from created_provider, created_circuit_type and circuit_status."""
    return create_object(
        "circuits/circuits/",
        cid=f"{unique_name()}-circuit",
        provider=created_provider["id"],
        circuit_type=created_circuit_type["id"],
        status=circuit_status["id"],
    )


@pytest.fixture
def created_termination_location(created_location, update_object):
    """created_location, with its location type changed to also allow circuit terminations.

    The location type of `created_location` allows only devices, and a circuit termination's location must allow
    circuit terminations. The location type was created for this test, so the change ends with the test.
    """
    update_object(
        "dcim/location-types/",
        created_location["location_type"]["id"],
        content_types=["dcim.device", "circuits.circuittermination"],
    )
    return created_location
