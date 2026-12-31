"""Circuits Playwright fixtures: thin named fixtures over the shared `create_object` factory.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
Fixtures here decide which objects a circuits test starts from.
"""

import pytest

from nautobot.playwright.helpers import unique_name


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
    """An existing status that is valid for circuits. The test did not create it, so teardown does not delete it."""
    return status_for("circuits.circuit")
