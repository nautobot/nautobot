"""Circuit bulk edit and bulk delete."""

from nautobot.circuits.tests.integration.pages.circuits_page import CircuitsPage
from nautobot.playwright import bulk_operations


class CircuitBulkOperationsTestCase(bulk_operations.BulkOperationsTestCase):
    """Circuit bulk edit and bulk delete, through the shared bulk operations tests."""

    list_page_class = CircuitsPage
    model_base_viewname = "circuits:circuit"
    model_edit_data = {"commit_rate": "750"}
    model_filter_by = {"circuit_type": "{prefix}-circuit-type-2"}

    def setup_items(self, create_object, status_for, prefix):
        """Create five circuits: three of one circuit type, and two of the circuit type that model_filter_by selects."""
        provider = create_object("circuits/providers/", name=f"{prefix}-provider")
        other_circuit_type, filtered_circuit_type = [
            create_object("circuits/circuit-types/", name=f"{prefix}-circuit-type-{index}") for index in (1, 2)
        ]
        circuit_status = status_for("circuits.circuit")["id"]
        for index in (1, 2, 3):
            create_object(
                "circuits/circuits/",
                cid=f"{prefix}-circuit-{index}",
                provider=provider["id"],
                circuit_type=other_circuit_type["id"],
                status=circuit_status,
            )
        for index in (4, 5):
            create_object(
                "circuits/circuits/",
                cid=f"{prefix}-circuit-{index}",
                provider=provider["id"],
                circuit_type=filtered_circuit_type["id"],
                status=circuit_status,
            )
