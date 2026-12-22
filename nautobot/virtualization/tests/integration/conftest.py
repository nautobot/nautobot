"""Virtualization Playwright fixtures: thin named fixtures over the shared `create_object` factory.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
Fixtures here decide which objects a Virtualization test starts from.
"""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import pytest

from nautobot.dcim.tests.integration import conftest as dcim_conftest
from nautobot.playwright.helpers import unique_name

# pytest finds a fixture by its name in this module, so this makes the dcim fixture available to Virtualization tests.
created_software_version_with_html_alias = dcim_conftest.created_software_version_with_html_alias


@pytest.fixture
def created_virtual_machine_with_html_software_version(
    create_object, status_for, created_software_version_with_html_alias
):
    """A virtual machine that uses created_software_version_with_html_alias."""
    unique = unique_name()
    cluster_type = create_object("virtualization/cluster-types/", name=f"{unique}-cluster-type")
    cluster = create_object("virtualization/clusters/", name=f"{unique}-cluster", cluster_type=cluster_type["id"])
    return create_object(
        "virtualization/virtual-machines/",
        name=f"{unique}-virtual-machine",
        cluster=cluster["id"],
        status=status_for("virtualization.virtualmachine")["id"],
        software_version=created_software_version_with_html_alias["id"],
    )
