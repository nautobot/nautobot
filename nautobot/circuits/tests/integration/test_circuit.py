"""Creating a circuit and its terminations through the UI."""

import pytest

from nautobot.circuits.tests.integration.pages.circuit_detail_page import CircuitDetailPage
from nautobot.circuits.tests.integration.pages.circuit_form_page import CircuitFormPage
from nautobot.circuits.tests.integration.pages.circuit_termination_form_page import CircuitTerminationFormPage
from nautobot.circuits.tests.integration.pages.circuits_page import CircuitsPage
from nautobot.playwright.helpers import unique_name

CIRCUIT_PANEL = "Circuit"


class CircuitTestCase:
    """Create a circuit and its A and Z side terminations through the UI, then check the circuit's detail view."""

    @pytest.mark.behavioral
    def test_circuit_create(
        self,
        auth_page,
        base_url,
        api_count,
        create_object,
        created_provider,
        created_circuit_type,
        circuit_status,
        created_grouped_tenant,
    ):
        """A circuit created from the list view's Add form shows every value that the form was given on its detail view."""
        cid = unique_name()
        description = "My Precious Circuit"
        tenant_group = created_grouped_tenant["group"]
        tenant = created_grouped_tenant["tenant"]
        create_object.track("circuits/circuits/", cid=cid)

        circuits = CircuitsPage(auth_page, base_url)
        circuits.navigate()
        circuits.click_add()

        form = CircuitFormPage(auth_page, base_url)
        form.expect_on_add_form()
        form.pick_related("provider", created_provider)
        form.fill_input("cid", cid)
        form.pick_related("circuit_type", created_circuit_type)
        form.pick_related("status", circuit_status)
        form.fill_input("install_date", "2025-01-01")
        form.fill_input("commit_rate", "192")
        form.fill_input("description", description)
        form.pick_related("tenant_group", tenant_group)
        form.pick_related("tenant", tenant)
        circuit_pk = form.submit_and_return_pk()
        form.expect_flash_message(f"Created circuit {cid}")

        # The circuit type was created for this test, so the new circuit is the only one that matches the filter.
        circuits.navigate()
        circuits.filter_by_circuit_type(created_circuit_type["name"])
        expected = api_count("circuits/circuits/", circuit_type=created_circuit_type["id"])
        assert expected == 1, f"Expected one circuit of type {created_circuit_type['name']}, found {expected}"
        circuits.expect_row_count(expected)
        circuits.open_circuit(cid)

        detail = CircuitDetailPage(auth_page, base_url)
        detail.expect_url_contains(CircuitDetailPage.DETAIL_PATH.format(pk=circuit_pk))
        detail.expect_panel_field(CIRCUIT_PANEL, "Circuit ID", cid)
        detail.expect_panel_field(CIRCUIT_PANEL, "Status", circuit_status["name"])
        detail.expect_panel_field(CIRCUIT_PANEL, "Provider", created_provider["name"])
        detail.expect_panel_field(CIRCUIT_PANEL, "Circuit Type", created_circuit_type["name"])
        detail.expect_panel_field(CIRCUIT_PANEL, "Tenant", tenant["name"])
        detail.expect_panel_field(CIRCUIT_PANEL, "Date Installed", "Jan. 1, 2025")
        detail.expect_panel_field(CIRCUIT_PANEL, "Commit Rate (Kbps)", "192 Kbps")
        detail.expect_panel_field(CIRCUIT_PANEL, "Description", description)

    @pytest.mark.behavioral
    def test_circuit_create_termination(
        self,
        auth_page,
        base_url,
        api_count,
        create_object,
        created_provider,
        created_circuit,
        created_termination_location,
    ):
        """An A side and a Z side termination, each added from the circuit's Termination panel, show their values in that panel."""
        circuit_pk = created_circuit["id"]
        detail = CircuitDetailPage(auth_page, base_url)
        form = CircuitTerminationFormPage(auth_page, base_url)

        for side in ("A", "Z"):
            port_speed = ord(side)
            upstream_speed = ord(side) + 10
            xconnect_id = f"xconnect-id-{side}-123"
            pp_info = f"pp-info-{side}-123"
            description = f"{side}-side"
            create_object.track("circuits/circuit-terminations/", circuit=circuit_pk, term_side=side)

            detail.navigate(circuit_pk)
            detail.click_add_termination(side)
            form.expect_heading(f"{created_provider['name']} {created_circuit['cid']} - Side {side}")

            form.pick_related("location", created_termination_location)
            form.fill_input("port_speed", str(port_speed))
            form.fill_input("upstream_speed", str(upstream_speed))
            form.fill_input("xconnect_id", xconnect_id)
            form.fill_input("pp_info", pp_info)
            form.fill_input("description", description)
            form.submit()
            # Creating a termination returns to its circuit's detail view.
            detail.expect_url_contains(CircuitDetailPage.DETAIL_PATH.format(pk=circuit_pk))
            detail.expect_flash_message(f"Created circuit termination Termination {side}")
            panel = CircuitDetailPage.termination_panel_title(side)
            detail.expect_panel_field(panel, "Location", created_termination_location["name"])
            detail.expect_panel_field(panel, "Speed", f"{port_speed} Kbps")
            detail.expect_panel_field(panel, "Speed", f"{upstream_speed} Kbps")
            detail.expect_panel_field(panel, "Cross-connect ID", xconnect_id)
            detail.expect_panel_field(panel, "Patch Panel/port(s)", pp_info)
            detail.expect_panel_field(panel, "Description", description)

            terminations = api_count("circuits/circuit-terminations/", circuit=circuit_pk, term_side=side)
            assert terminations == 1, f"Expected one {side} side termination on the circuit, found {terminations}"
