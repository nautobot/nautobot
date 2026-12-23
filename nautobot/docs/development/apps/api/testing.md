# Testing Apps

In general apps can be tested like other Django apps. In most cases you'll want to run your automated tests via the `nautobot-server test <app_module>` command or, if using the `coverage` Python library, `coverage run --module nautobot.core.cli test <app_module>`.

## Detecting N+1 Query Patterns

The `AssertNoRepeatedQueries` context manager helps detect N+1 query patterns in your tests. It captures all SQL queries executed within the block, normalizes them by stripping literal values to create structural templates, and fails the test if any template repeats more than the specified threshold.

```python
from nautobot.apps.testing import AssertNoRepeatedQueries


class MyTestCase(TestCase):
    def test_list_view_no_n_plus_one(self):
        with AssertNoRepeatedQueries(self, threshold=10):
            self.client.get(reverse("plugins:my_app:widget_list"))

    def test_api_no_n_plus_one(self):
        with AssertNoRepeatedQueries(self, threshold=5):
            response = self.client.get(reverse("plugins-api:my_app-api:widget-list"), **self.header)
```

**Parameters:**

- `test_case` - A `TestCase` instance (typically `self`).
- `threshold` - Maximum allowed repetitions of any single query template (default: `10`).

The context manager normalizes queries by replacing quoted string literals and `IN (...)` clauses with placeholders, so queries that differ only in their parameter values are counted together. If a violation is detected, the test fails with a message showing the offending query pattern(s), their repetition counts, and the total number of queries.

## Factories

The [`TEST_USE_FACTORIES`](../../../user-guide/administration/configuration/settings.md#test_use_factories) setting defaults to `False` when testing apps, primarily for backwards-compatibility reasons. It can prove a useful way of populating a baseline of Nautobot database data for your tests and save you the trouble of creating a large amount of baseline data yourself. We recommend adding [`factory-boy`](https://pypi.org/project/factory-boy/) to your app's development dependencies and settings `TEST_USE_FACTORIES = True` in your app's development/test `nautobot_config.py` to take advantage of this.

## Job Run Tests

+++ 3.3.3

`JobTestCases.JobRunTestCase` sends requests to the Job run view and to the REST API run endpoint, for each Job in your app. The requests make Nautobot call the methods of the Job class that build and validate its input form. A Job fails these tests when it overrides one of those methods, such as `as_form` or `deserialize_data`, and Nautobot calls the method with an argument that the override does not accept. Add one subclass to the tests of your app:

```python
from nautobot.apps.testing import JobTestCases


class JobRunTestCase(JobTestCases.JobRunTestCase):
    job_module_prefix = "my_app"
```

`job_module_prefix` is the name of the module or package that has the Jobs. The tests cover each Job that is defined in that module, or in any module inside that package. To select the Jobs another way, override `get_job_models()`. The tests are skipped when no Job is found.

Each test sends one request for each Job, in a `subTest`. None of the tests executes a Job.

| Test | Request | Passes when |
|---|---|---|
| `test_get_run_view` | `GET` to the Job run view. | The response is 200. |
| `test_post_run_view_with_empty_body` | `POST` to the Job run view with an empty body. | The response is 200, and the request does not create a `JobResult` or a `ScheduledJob`. |
| `test_post_api_run_with_empty_data` | `POST` to the REST API run endpoint with `{"data": {}}`. The test patches the Celery worker count to 0. | The response is 400 or 503, and the request does not create a `JobResult` or a `ScheduledJob`. |

## Browser Tests

Write browser tests for an app with Playwright, using the page objects and fixtures in `nautobot.playwright`. [Writing Playwright Tests](../../core/playwright-writing-tests.md) has the rules for app tests and core tests.
