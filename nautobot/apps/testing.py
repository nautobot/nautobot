"""Utilities for apps to implement test automation."""

from typing import TYPE_CHECKING

from nautobot.core.testing import (
    AssertNoRepeatedQueries,
    create_job_result_and_run_job,
    get_job_class_and_model,
    run_job_for_testing,
    TransactionTestCase,
)
from nautobot.core.testing.api import APITestCase, APITransactionTestCase, APIViewTestCases
from nautobot.core.testing.filters import FilterTestCases
from nautobot.core.testing.forms import FormTestCases
from nautobot.core.testing.jobs import JobTestCases
from nautobot.core.testing.migrations import NautobotDataMigrationTest
from nautobot.core.testing.mixins import NautobotTestCaseMixin, NautobotTestClient
from nautobot.core.testing.models import ModelTestCases
from nautobot.core.testing.schema import OpenAPISchemaTestCases
from nautobot.core.testing.utils import (
    create_test_user,
    disable_warnings,
    extract_form_failures,
    extract_page_body,
    generate_random_device_asset_tag_of_specified_size,
    get_deletable_objects,
    post_data,
)
from nautobot.core.testing.views import ModelTestCase, ModelViewTestCase, TestCase, ViewTestCases

# The following imports from nautobot.core.testing.integration are lazy-loaded below because they depend on
# having selenium and splinter installed, which is not guaranteed in non-developer environments outside of type-checks.
if TYPE_CHECKING:
    from nautobot.core.testing.integration import (
        BulkOperationsMixin,
        BulkOperationsTestCases,
        ObjectDetailsMixin,
        ObjectsListMixin,
        SeleniumTestCase,
    )

_INTEGRATION_NAMES = frozenset(
    {
        "BulkOperationsMixin",
        "BulkOperationsTestCases",
        "ObjectDetailsMixin",
        "ObjectsListMixin",
        "SeleniumTestCase",
    }
)


def __getattr__(name):
    """Lazy-import (PEP 562) of selenium-backed integration test helpers."""
    if name in _INTEGRATION_NAMES:
        import nautobot.core.testing.integration

        value = getattr(nautobot.core.testing.integration, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(__all__)


__all__ = (
    "APITestCase",
    "APITransactionTestCase",
    "APIViewTestCases",
    "AssertNoRepeatedQueries",
    "BulkOperationsMixin",
    "BulkOperationsTestCases",
    "FilterTestCases",
    "FormTestCases",
    "JobTestCases",
    "ModelTestCase",
    "ModelTestCases",
    "ModelViewTestCase",
    "NautobotDataMigrationTest",
    "NautobotTestCaseMixin",
    "NautobotTestClient",
    "ObjectDetailsMixin",
    "ObjectsListMixin",
    "OpenAPISchemaTestCases",
    "SeleniumTestCase",
    "TestCase",
    "TransactionTestCase",
    "ViewTestCases",
    "create_job_result_and_run_job",
    "create_test_user",
    "disable_warnings",
    "extract_form_failures",
    "extract_page_body",
    "generate_random_device_asset_tag_of_specified_size",
    "get_deletable_objects",
    "get_job_class_and_model",
    "post_data",
    "run_job_for_testing",
)
