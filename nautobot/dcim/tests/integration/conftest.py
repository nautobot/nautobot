"""DCIM Playwright fixtures: thin named fixtures over the shared `create_object` factory.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
Fixtures here decide which objects a DCIM test starts from.
"""

# pytest injects fixtures by parameter name, so a fixture that consumes another one
# deliberately shadows it; pylint reads that as redefinition.
# pylint: disable=redefined-outer-name

import pytest

from nautobot.dcim.tests.integration.pages.devices_page import DevicesPage
from nautobot.playwright.bulk_edit_page import BulkEditPage
from nautobot.playwright.helpers import unique_name


@pytest.fixture
def device_bulk_edit_form(auth_page, base_url, created_device):
    """The bulk edit form for `created_device`, opened from the device list filtered by its device type."""
    devices = DevicesPage(auth_page, base_url)
    devices.navigate(device_type=created_device["device_type"]["id"])
    devices.select_row(created_device["device"]["name"])
    devices.click_edit_selected()
    form = BulkEditPage(auth_page, base_url)
    form.expect_bulk_edit_count(1)
    return form


@pytest.fixture
def created_pdu(create_object, created_device):
    """created_device plus a power port and a power outlet. The Power Utilization panel renders only for a device with both."""
    device_id = created_device["device"]["id"]
    # The panel's first column header is "Input", so a port with that name would pass on the header alone.
    power_port = create_object("dcim/power-ports/", device=device_id, name="Inlet A")
    power_outlet = create_object("dcim/power-outlets/", device=device_id, name="Outlet A", power_port=power_port["id"])
    return {**created_device, "power_port": power_port, "power_outlet": power_outlet}


@pytest.fixture
def created_cable_endpoints(create_object, status_for, created_device):
    """Create two devices for the cable connect form, the first with three interfaces and the second with one.

    The B-side Device dropdown lists only devices that have interfaces, so the second device needs an
    interface to appear in it.
    """
    device_1 = created_device["device"]
    device_2 = create_object(
        "dcim/devices/",
        name=unique_name(),
        location=created_device["location"]["id"],
        device_type=created_device["device_type"]["id"],
        role=created_device["role"]["id"],
        status=created_device["status"]["id"],
    )
    status = status_for("dcim.interface")["id"]
    device_1_interfaces = [
        create_object("dcim/interfaces/", device=device_1["id"], name=name, type="1000base-t", status=status)
        for name in ("Interface 1", "Interface 2", "Interface 3")
    ]
    create_object("dcim/interfaces/", device=device_2["id"], name="Interface A", type="1000base-t", status=status)
    return {"device_1": device_1, "device_2": device_2, "device_1_interfaces": device_1_interfaces}
