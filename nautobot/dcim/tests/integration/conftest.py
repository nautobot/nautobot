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

from nautobot.playwright.helpers import unique_name


@pytest.fixture
def created_pdu(create_object, created_device):
    """created_device plus a power port and a power outlet. The Power Utilization panel renders only for a device with both."""
    device_id = created_device["device"]["id"]
    # The panel's first column header is "Input", so a port with that name would pass on the header alone.
    power_port = create_object("dcim/power-ports/", device=device_id, name="Inlet A")
    power_outlet = create_object("dcim/power-outlets/", device=device_id, name="Outlet A", power_port=power_port["id"])
    return {**created_device, "power_port": power_port, "power_outlet": power_outlet}


@pytest.fixture
def created_cable_endpoints(create_object, status_for, created_location, created_device_type, created_role):
    """Create two devices for the cable connect form, the first with three interfaces and the second with one.

    The B-side Device dropdown lists only devices that have interfaces, so the second device needs an
    interface to appear in it.
    """
    device_status = status_for("dcim.device")["id"]
    interface_status = status_for("dcim.interface")["id"]

    def _device():
        return create_object(
            "dcim/devices/",
            name=unique_name(),
            location=created_location["id"],
            device_type=created_device_type["id"],
            role=created_role["id"],
            status=device_status,
        )

    def _interface(device, name):
        return create_object(
            "dcim/interfaces/", device=device["id"], name=name, type="1000base-t", status=interface_status
        )

    device_1 = _device()
    device_2 = _device()
    device_1_interfaces = [_interface(device_1, f"Interface {index}") for index in (1, 2, 3)]
    device_2_interface = _interface(device_2, "Interface A")
    return {
        "device_1": device_1,
        "device_2": device_2,
        "device_1_interfaces": device_1_interfaces,
        "device_2_interface": device_2_interface,
    }
