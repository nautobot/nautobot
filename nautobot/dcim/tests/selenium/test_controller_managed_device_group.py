from django.urls import reverse

from nautobot.core.testing.integration import BulkOperationsMixin, SeleniumTestCase
from nautobot.extras.models import JobResult


class ControllerManagedDeviceGroupsTestCase(SeleniumTestCase, BulkOperationsMixin):
    """
    Perform set of Controller Managed Device Group tests using Selenium.
    """

    def test_controller_managed_device_groups_bulk_edit(self):
        """
        This test goes through the process of creating a Controller Managed Device Group and performing bulk edit.
        """
        self.login_as_superuser()

        # Create LocationType
        self.click_navbar_entry("Organization", "Location Types")
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:locationtype_list"))
        self.click_list_view_add_button()
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:locationtype_add"))
        self.fill_select2_multiselect_field("content_types", "DCIM | controller")
        self.fill_input("name", "Test Location Type 1")
        self.click_edit_form_create_button()

        # Create Location
        self.click_navbar_entry("Organization", "Locations")
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:location_list"))
        self.click_list_view_add_button()
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:location_add"))
        self.fill_select2_field("location_type", "Test Location Type 1")
        self.fill_select2_field("status", "")  # pick first status
        self.fill_input("name", "Test Location 1")
        self.click_edit_form_create_button()

        # Create Controller
        self.click_navbar_entry("Devices", "Controllers")
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:controller_list"))
        self.click_list_view_add_button()
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:controller_add"))
        self.fill_input("name", "Test Controller Integration Test 1")
        self.fill_select2_field("location", "Test Location 1")
        self.fill_select2_field("status", "")  # pick first status
        self.click_edit_form_create_button()

        # Create Controller Managed Device Group
        self.click_navbar_entry("Devices", "Device Groups")
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:controllermanageddevicegroup_list"))
        self.click_list_view_add_button()
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:controllermanageddevicegroup_add"))
        self.fill_input("name", "Test Controller Managed Device Group Integration Test 1")
        self.fill_select2_field("controller", "Test Controller Integration Test 1")
        self.click_edit_form_create_button()

        # Test bulk edit
        self.click_navbar_entry("Devices", "Device Groups")
        self.assertEqual(self.browser.url, self.live_server_url + reverse("dcim:controllermanageddevicegroup_list"))
        self.browser.find_by_xpath("//input[@name='pk']").click()
        self.browser.find_by_css('#bulk-action-buttons button[name="_edit"]').click()

        # Submit bulk edit form without any changes
        self.browser.find_by_css("#id__run", wait_time=5).click()
        self.assertJobStatusIsCompleted()

        self.assertIsNotNone(JobResult.objects.filter(name="Bulk Edit Objects").first())
