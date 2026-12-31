"""Shared bulk edit and bulk delete tests for any model's list view.

A subclass specifies the model in class attributes and creates its records in
`setup_items`:

    class DeviceBulkOperationsTestCase(bulk_operations.BulkOperationsTestCase):
        list_page_class = DevicesPage
        model_base_viewname = "dcim:device"
        model_edit_data = {"serial": "Test serial"}
        model_filter_by = {"location": "{prefix}-location-2"}

        def setup_items(self, create_object, status_for, prefix):
            ...

The tests run against a shared instance, so every list view they open is searched for a
unique prefix (`?q=<prefix>`) that is in every record's name.
"""

import pytest

from nautobot.playwright.bulk_delete_page import BulkDeletePage
from nautobot.playwright.bulk_edit_page import BulkEditPage
from nautobot.playwright.helpers import unique_name
from nautobot.playwright.job_result_page import JobResultPage
from nautobot.playwright.list_page import ListPage


# restore_page_size: the tests that set `per_page` save that page size to the user's config.
# require_celery_worker: fourteen tests start a job, which runs only on a Celery worker.
@pytest.mark.usefixtures("restore_page_size", "require_celery_worker")
@pytest.mark.behavioral
class BulkOperationsTestCase:
    """Bulk edit and bulk delete of one, all, filtered, and cross-page selections."""

    # pytest does not collect a class whose __test__ is False. __init_subclass__ sets it back to True on each subclass.
    __test__ = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.__test__ = True

    # The model's list page object, e.g. DevicesPage. Its list_url_path is the list view's path, and
    # the same path under /api/ is the REST endpoint.
    list_page_class: type[ListPage]
    # The model's base view name, e.g. "dcim:device". model_plural takes the model name after the colon,
    # replaces each underscore with a space, and adds "s", which gives the plural that the list view's messages show.
    model_base_viewname: str
    # Text fields and values to set on the bulk edit form. assert_edited_count also passes them to
    # the REST API as a filter, to count the records that the bulk edit changed.
    model_edit_data: dict
    # The filter drawer fields, and the option to pick in each field, that select the "filtered" records.
    # _setup also passes each field and value to the REST API as a filter, so the filter drawer and the
    # REST API must both accept the value.
    # "{prefix}" in a value is replaced with the prefix that _setup passes to setup_items.
    model_filter_by: dict
    # How many records setup_items creates in all, and how many of them model_filter_by selects.
    model_expected_counts = {
        "all": 5,
        "filtered": 2,
    }
    # The plural that the list view's messages print, when it is not the model name plus "s",
    # e.g. "IP addresses".
    override_model_plural = None

    def setup_items(self, create_object, status_for, prefix):
        """Create the records under test, each with *prefix* in a name that the list view's search matches."""
        raise NotImplementedError

    @property
    def model_plural(self) -> str:
        """The plural in the list view's messages. It is override_model_plural when set, otherwise the model name plus "s"."""
        if self.override_model_plural is None:
            return f"{self.model_base_viewname.split(':')[1].replace('_', ' ')}s"
        return self.override_model_plural

    @pytest.fixture(autouse=True)
    def _setup(self, auth_page, base_url, create_object, status_for, api_count, wait_for_job_result):
        """Create this test's records, check their counts, and open the list view searched for them."""
        self.list_page = self.list_page_class(auth_page, base_url)
        self.prefix = unique_name()
        self.endpoint = self.list_page.list_url_path.lstrip("/")
        self.filter_by = {field: value.format(prefix=self.prefix) for field, value in self.model_filter_by.items()}
        self.api_count = api_count
        self.wait_for_job_result = wait_for_job_result

        self.setup_items(create_object, status_for, self.prefix)
        self.expected_counts = dict(self.model_expected_counts)
        for scope, filters in (("all", {}), ("filtered", self.filter_by)):
            actual = api_count(self.endpoint, q=self.prefix, **filters)
            if actual != self.expected_counts[scope]:
                pytest.fail(
                    f"setup_items left {actual} {scope} records matching {self.prefix!r}, "
                    f"expected {self.expected_counts[scope]}. Check model_expected_counts."
                )

        self.bulk_edit_page = BulkEditPage(auth_page, base_url)
        self.bulk_delete_page = BulkDeletePage(auth_page, base_url)
        self.job_result_page = JobResultPage(auth_page, base_url)
        self.go_to_model_list_page()
        # expect_row_count(0) after a delete also passes when the row selector matches nothing, so check here that it matches rows.
        self.list_page.expect_row_count(self.expected_counts["all"])

    def go_to_model_list_page(self, **params):
        """Open the list view searched for this test's prefix, so that it shows only this test's records."""
        self.list_page.navigate(q=self.prefix, **params)

    def apply_filter(self):
        """Pick each model_filter_by option in the filter drawer and apply them.

        The drawer copies `per_page` from the current URL into the filtered list's URL, so the
        filtered list keeps the page size that the test opened the list with.
        """
        self.list_page.open_filter_drawer()
        for field, value in self.filter_by.items():
            self.list_page.pick_filter_value(field, value, exact=False)
        self.list_page.apply_filters()

    def select_rows_on_first_of_many_pages(self) -> list:
        """Open the list with two records per page, check the header checkbox, and return the IDs of the two records on the page."""
        page_size = 2
        if self.expected_counts["all"] <= page_size:
            pytest.fail(f"setup_items must create more than {page_size} records, so that the list has a second page.")
        self.go_to_model_list_page(per_page=page_size)
        self.list_page.expect_row_count(page_size)
        page_pks = self.list_page.get_data_row_pks()
        self.list_page.select_all_rows()
        return page_pks

    def edit_and_apply(self):
        """Fill in model_edit_data on the bulk edit form, submit it, and wait for the job to finish."""
        for field_name, field_value in self.model_edit_data.items():
            self.bulk_edit_page.fill_input(field_name, field_value)
        job_result = self.wait_for_job_result(self.bulk_edit_page.apply_bulk_edit())
        status = job_result["status"]["value"]
        assert status == "SUCCESS", f"The bulk edit job ended as {status}"
        self.job_result_page.expect_job_description("Bulk edit objects.")
        self.job_result_page.expect_status("Completed")

    def confirm_delete(self):
        """Confirm the bulk delete and wait for the job to finish."""
        job_result = self.wait_for_job_result(self.bulk_delete_page.confirm_bulk_delete())
        status = job_result["status"]["value"]
        assert status == "SUCCESS", f"The bulk delete job ended as {status}"
        self.job_result_page.expect_job_description("Bulk delete objects.")
        self.job_result_page.expect_status("Completed")

    def assert_edited_count(self, expected, **filters):
        """Assert that *expected* of this test's records that match *filters* now have the values in model_edit_data."""
        actual = self.api_count(self.endpoint, q=self.prefix, **filters, **self.model_edit_data)
        assert actual == expected, f"{actual} {self.model_plural} have {self.model_edit_data}, expected {expected}"

    def assert_remaining_count(self, expected, **filters):
        """Assert that *expected* of this test's records that match *filters* are left after a bulk delete."""
        actual = self.api_count(self.endpoint, q=self.prefix, **filters)
        assert actual == expected, f"{actual} {self.model_plural} are left, expected {expected}"

    # -------------------------------------------------------------------------
    # Bulk edit
    # -------------------------------------------------------------------------

    def test_bulk_edit_require_selection(self):
        """Clicking Edit Selected with no rows selected leaves the browser on the list view and displays a message that nothing was selected."""
        self.list_page.click_edit_selected()

        self.list_page.expect_on_list()
        self.list_page.expect_flash_message(f"No {self.model_plural} were selected")

    def test_bulk_edit_all_items_on_current_page(self):
        """Editing every row on the page edits every record."""
        self.list_page.select_all_rows()
        self.list_page.click_edit_selected()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(self.expected_counts["all"])

        self.edit_and_apply()

        self.assert_edited_count(self.expected_counts["all"])

    def test_bulk_edit_current_page_only(self):
        """Checking the header checkbox on a list with several pages edits the records on the open page, and no other."""
        page_pks = self.select_rows_on_first_of_many_pages()
        self.list_page.click_edit_selected()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(len(page_pks))
        form_pks = self.bulk_edit_page.get_bulk_edit_pks()
        assert sorted(form_pks) == sorted(page_pks), f"The form edits {form_pks}, but the page listed {page_pks}"

        self.edit_and_apply()

        self.assert_edited_count(len(page_pks))
        for pk in page_pks:
            self.assert_edited_count(1, id=pk)

    def test_bulk_edit_one_item(self):
        """Editing one selected row edits exactly one record."""
        self.list_page.select_first_row()
        self.list_page.click_edit_selected()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(1)

        self.edit_and_apply()

        self.assert_edited_count(1)

    def test_bulk_edit_all_items_from_all_pages(self):
        """Clicking Edit All on a list that shows one record per page edits the records on every page."""
        self.go_to_model_list_page(per_page=1)
        self.list_page.select_all_matching(self.expected_counts["all"])
        self.list_page.click_edit_all()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(self.expected_counts["all"])

        self.edit_and_apply()

        self.assert_edited_count(self.expected_counts["all"])

    def test_bulk_edit_all_filtered_items(self):
        """Editing every row of a filtered list edits every record the filter selects, and no other."""
        self.apply_filter()
        self.list_page.expect_row_count(self.expected_counts["filtered"])

        self.list_page.select_all_rows()
        self.list_page.click_edit_selected()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(self.expected_counts["filtered"])

        self.edit_and_apply()

        self.assert_edited_count(self.expected_counts["filtered"])
        self.assert_edited_count(self.expected_counts["filtered"], **self.filter_by)

    def test_bulk_edit_one_filtered_item(self):
        """Editing one row of a filtered list edits exactly one record, which the filter selects."""
        self.apply_filter()
        self.list_page.expect_row_count(self.expected_counts["filtered"])

        self.list_page.select_first_row()
        self.list_page.click_edit_selected()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(1)

        self.edit_and_apply()

        self.assert_edited_count(1)
        self.assert_edited_count(1, **self.filter_by)

    def test_bulk_edit_all_filtered_items_from_all_pages(self):
        """Clicking Edit All on a filtered list that shows one record per page edits every record the filter selects, and no other."""
        self.go_to_model_list_page(per_page=1)
        self.apply_filter()

        self.list_page.select_all_matching(self.expected_counts["filtered"])
        self.list_page.click_edit_all()
        self.bulk_edit_page.expect_url_contains(f"{self.list_page.list_url_path}edit/")
        self.bulk_edit_page.expect_bulk_edit_count(self.expected_counts["filtered"])

        self.edit_and_apply()

        self.assert_edited_count(self.expected_counts["filtered"])
        self.assert_edited_count(self.expected_counts["filtered"], **self.filter_by)

    # -------------------------------------------------------------------------
    # Bulk delete
    # -------------------------------------------------------------------------
    # Each test checks the count on the confirmation page before it confirms. If the selection
    # includes records that this test did not create, the test fails before it deletes them.

    def test_bulk_delete_require_selection(self):
        """Clicking Delete Selected with no rows selected leaves the browser on the list view and displays a message that nothing was selected."""
        self.list_page.click_delete_selected()

        self.list_page.expect_on_list()
        self.list_page.expect_flash_message(f"No {self.model_plural} were selected for deletion.")

    def test_bulk_delete_all_items_on_current_page(self):
        """Deleting every row on the page deletes every record."""
        self.list_page.select_all_rows()
        self.list_page.click_delete_selected()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(self.expected_counts["all"])

        self.confirm_delete()
        self.assert_remaining_count(0)

        self.go_to_model_list_page()
        self.list_page.expect_row_count(0)

    def test_bulk_delete_current_page_only(self):
        """Checking the header checkbox on a list with several pages deletes the records on the open page, and no other."""
        page_pks = self.select_rows_on_first_of_many_pages()
        self.list_page.click_delete_selected()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(len(page_pks))
        form_pks = self.bulk_delete_page.get_bulk_delete_pks()
        assert sorted(form_pks) == sorted(page_pks), f"The form deletes {form_pks}, but the page listed {page_pks}"

        self.confirm_delete()
        self.assert_remaining_count(self.expected_counts["all"] - len(page_pks))
        for pk in page_pks:
            self.assert_remaining_count(0, id=pk)

        # The `per_page=2` request above saved a page size of 2 to the user's config, so a list opened
        # without `per_page` would show two records. Ask for a page size that fits all of this test's records.
        self.go_to_model_list_page(per_page=self.expected_counts["all"])
        self.list_page.expect_row_count(self.expected_counts["all"] - len(page_pks))

    def test_bulk_delete_one_item(self):
        """Deleting one selected row deletes exactly one record."""
        self.list_page.select_first_row()
        self.list_page.click_delete_selected()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(1)

        self.confirm_delete()
        self.assert_remaining_count(self.expected_counts["all"] - 1)

        self.go_to_model_list_page()
        self.list_page.expect_row_count(self.expected_counts["all"] - 1)

    def test_bulk_delete_all_items_from_all_pages(self):
        """Clicking Delete All on a list that shows one record per page deletes the records on every page."""
        self.go_to_model_list_page(per_page=1)
        self.list_page.select_all_matching(self.expected_counts["all"])
        self.list_page.click_delete_all()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(self.expected_counts["all"])

        self.confirm_delete()
        self.assert_remaining_count(0)

        self.go_to_model_list_page()
        self.list_page.expect_row_count(0)

    def test_bulk_delete_all_filtered_items(self):
        """Deleting every row of a filtered list deletes every record the filter selects, and no other."""
        self.apply_filter()
        self.list_page.expect_row_count(self.expected_counts["filtered"])

        self.list_page.select_all_rows()
        self.list_page.click_delete_selected()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(self.expected_counts["filtered"])

        self.confirm_delete()
        self.assert_remaining_count(self.expected_counts["all"] - self.expected_counts["filtered"])
        self.assert_remaining_count(0, **self.filter_by)

        self.go_to_model_list_page()
        self.list_page.expect_row_count(self.expected_counts["all"] - self.expected_counts["filtered"])

    def test_bulk_delete_one_filtered_items(self):
        """Deleting one row of a filtered list deletes exactly one record, which the filter selects."""
        self.apply_filter()
        self.list_page.expect_row_count(self.expected_counts["filtered"])

        self.list_page.select_first_row()
        self.list_page.click_delete_selected()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(1)

        self.confirm_delete()
        self.assert_remaining_count(self.expected_counts["all"] - 1)
        self.assert_remaining_count(self.expected_counts["filtered"] - 1, **self.filter_by)

        self.go_to_model_list_page()
        self.list_page.expect_row_count(self.expected_counts["all"] - 1)

    def test_bulk_delete_all_filtered_items_from_all_pages(self):
        """Clicking Delete All on a filtered list that shows one record per page deletes every record the filter selects, and no other."""
        self.go_to_model_list_page(per_page=1)
        self.apply_filter()

        self.list_page.select_all_matching(self.expected_counts["filtered"])
        self.list_page.click_delete_all()
        self.bulk_delete_page.expect_url_contains(f"{self.list_page.list_url_path}delete/")
        self.bulk_delete_page.expect_bulk_delete_count(self.expected_counts["filtered"])

        self.confirm_delete()
        self.assert_remaining_count(self.expected_counts["all"] - self.expected_counts["filtered"])
        self.assert_remaining_count(0, **self.filter_by)

        # The `per_page=1` request above saved a page size of 1 to the user's config, so a list opened
        # without `per_page` would show one record. Ask for a page size that fits all of this test's records.
        self.go_to_model_list_page(per_page=self.expected_counts["all"])
        self.list_page.expect_row_count(self.expected_counts["all"] - self.expected_counts["filtered"])

        # Filter again and assert that all the filtered records were deleted.
        self.apply_filter()
        self.list_page.expect_row_count(0)
