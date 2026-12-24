"""Location bulk edit and bulk delete."""

from nautobot.dcim.tests.integration.pages.locations_page import LocationsPage
from nautobot.playwright import bulk_operations


class LocationBulkOperationsTestCase(bulk_operations.BulkOperationsTestCase):
    """Location bulk edit and bulk delete, through the shared bulk operations tests."""

    list_page_class = LocationsPage
    model_base_viewname = "dcim:location"
    model_edit_data = {"description": "Test description"}
    model_filter_by = {"location_type": "{prefix}-location-type-2"}

    def setup_items(self, create_object, status_for, prefix):
        """Create five locations: three of one location type, and two of the location type that model_filter_by selects."""
        other_location_type, filtered_location_type = [
            create_object("dcim/location-types/", name=f"{prefix}-location-type-{index}") for index in (1, 2)
        ]
        location_status = status_for("dcim.location")["id"]
        for index in (1, 2, 3):
            create_object(
                "dcim/locations/",
                name=f"{prefix}-location-{index}",
                location_type=other_location_type["id"],
                status=location_status,
            )
        for index in (4, 5):
            create_object(
                "dcim/locations/",
                name=f"{prefix}-location-{index}",
                location_type=filtered_location_type["id"],
                status=location_status,
            )
