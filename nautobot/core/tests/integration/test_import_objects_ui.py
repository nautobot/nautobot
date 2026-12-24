"""The Import Objects system job's UI, opened from the Locations list view."""

from playwright.sync_api import expect
import pytest

from nautobot.core.tests.integration.pages.import_objects_page import ImportObjectsPage
from nautobot.dcim.tests.integration.pages.locations_page import LocationsPage


class ImportObjectsUITestCase:
    """The full-page Import Objects form lists the importable fields of the selected content type."""

    @pytest.mark.behavioral
    def test_import_objects_ui_population(self, auth_page, base_url):
        """The table shows Location fields, hides them when the content type is cleared, then shows another type's fields."""
        locations = LocationsPage(auth_page, base_url)
        locations.navigate()
        locations.open_import_modal()
        import_page = ImportObjectsPage(auth_page, base_url)
        import_page.open_full_form()

        import_page.expect_fields_table_row("shipping_address")
        import_page.expect_fields_table_row("facility", description="Local facility ID or description")

        import_page.clear_select2_field("content_type")
        import_page.expect_no_fields_table_row("shipping_address")
        import_page.expect_no_fields_table_row("facility")

        import_page.select2_filter_pick(
            "content_type", search="circuit termination", pick_text="Circuits | circuit termination"
        )
        import_page.expect_fields_table_row(
            "upstream_speed", description="Upstream speed, if different from port speed"
        )
        import_page.expect_no_fields_table_row("shipping_address")

    @pytest.mark.behavioral
    def test_import_objects_ui_custom_field_label_and_choices_rendered_as_text(
        self, auth_page, base_url, created_html_select_custom_field
    ):
        """A custom field's label and choice values that contain HTML are shown as literal text, not rendered."""
        custom_field = created_html_select_custom_field["custom_field"]
        choice = created_html_select_custom_field["choice"]
        field_name = f"cf_{custom_field['key']}"
        locations = LocationsPage(auth_page, base_url)
        locations.navigate()
        locations.open_import_modal()
        import_page = ImportObjectsPage(auth_page, base_url)
        import_page.open_full_form()

        import_page.expect_fields_table_row(field_name, description=custom_field["label"])
        choices = import_page.open_fields_table_row_choices(field_name)
        expect(choices).to_contain_text(choice["value"])
        import_page.expect_no_element_with_class_in_fields_table_row(
            field_name, created_html_select_custom_field["marker"]
        )
