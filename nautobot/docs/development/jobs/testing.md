# Testing Jobs

Jobs are regular Python classes and can be tested using [Django's standard test utilities](https://docs.djangoproject.com/en/stable/topics/testing/). However, since Jobs are run through Celery and rely on specific setup (like enabling the Job in the database), Nautobot provides additional helpers to make testing easier and more realistic.

While individual methods within your Job can and should be tested in isolation, you'll likely also want to test the entire execution of the Job.

## Using `TransactionTestCase`

Nautobot provides a subclass of Django's `TransactionTestCase` that is tailored for testing Jobs. This test class ensures each test starts with a clean database and supports integration with Nautobot's Job system.

Use `nautobot.apps.testing.TransactionTestCase` instead of `django.test.TestCase`, especially when invoking full Job execution via `run_job_for_testing()`.

!!! tip "Why `TransactionTestCase`?"
    `TransactionTestCase` allows database changes to persist across the Celery task boundary when testing, which is required because Jobs are executed in a different process context.
    (Refer to the [Django documentation](https://docs.djangoproject.com/en/stable/topics/testing/tools/#provided-test-case-classes) if you're interested in the differences between these classes - `TransactionTestCase` from Nautobot is a small wrapper around Django's `TransactionTestCase`).

When using `TransactionTestCase` (whether from Django or from Nautobot) each test runs on a completely empty database. Furthermore, Nautobot requires new Jobs to be enabled before they can run. Therefore, we need to make sure the Job is enabled before each run which `run_job_for_testing` handles for us.

## Running a Job in a Test

Nautobot provides the `run_job_for_testing()` utility to simplify test execution. It handles Job registration, enables the Job if needed, and executes it with your provided input variables using the standard Celery worker system.

!!! tip "What `run_job_for_testing()` Does"
    This helper:
    - Enables the Job in the database if not already enabled
    - Executes it with the provided variables
    - Returns a `JobResult` object for inspection

A simple example of a Job test case might look like the following:

```python
from nautobot.apps.testing import run_job_for_testing, TransactionTestCase
from nautobot.extras.models import Job, JobLogEntry


class MyJobTestCase(TransactionTestCase):
    def test_my_job(self):
        # Testing of Job "MyJob" in file "my_job_file.py" in $JOBS_ROOT
        job = Job.objects.get(job_class_name="MyJob", module_name="my_job_file")
        # or, job = Job.objects.get_for_class_path("local/my_job_file/MyJob")
        job_result = run_job_for_testing(job, job_kwargs={"var1": "abc", "var2": 123})

        # Inspect the logs created by running the job
        log_entries = JobLogEntry.objects.filter(job_result=job_result)
        for log_entry in log_entries:
            self.assertEqual(log_entry.message, "...")
```

The test files should be placed under the `tests` folder in the app's directory or under `JOBS_ROOT`.

### Parameters

`run_job_for_testing()` accepts the following parameters:

| Parameter | Type | Description |
|---|---|---|
| `job` | `Job` | Job model instance (not Job class) to run. Required. |
| `username` | `str` | Username of an existing or to-be-created `User` account that owns the resulting `JobResult`. Defaults to `"test-user"`. |
| `profile` | `bool` | Whether to profile Job execution with `cProfile`. Defaults to `False`. |
| `console_log` | `bool` | Whether to enable console logging during execution. Defaults to `False`. |
| `celery_kwargs` | `dict` | Keyword arguments forwarded to Celery's `apply()` when the Job is executed. Defaults to `None`. |
| `job_kwargs` | `dict` | Keyword arguments forwarded to the Job's `run()` method. **Required** — pass `{}` if the Job takes no parameters. |

+++ 3.2.0

`job_kwargs` is now a required parameter for `run_job_for_testing()`, alongside `JobResult.enqueue_job()`, `nautobot-server execute_job`, and `ScheduledJob.create_schedule()`. Previously optional, this argument is now mandatory to ensure consistent Job configuration and avoid implicit defaults.

For Jobs that take no parameters, pass `job_kwargs={}` explicitly:

```python
    job_result = run_job_for_testing(job, job_kwargs={})
```

!!! warning "Deprecated: Passing Job parameters as loose kwargs"
    A backward-compatibility layer is in place for the previous calling style, where Job parameters were passed directly as keyword arguments to `run_job_for_testing()`:

    ```python
        # Deprecated - emits a warning
        run_job_for_testing(job, var1="abc", var2=123)
    ```

    Calls that omit `job_kwargs` or rely on this loose-kwargs style will still work temporarily but emit a `DeprecationWarning`. This fallback will be removed in a future release. Update your tests to use the explicit `job_kwargs` form:

    ```python
        # Preferred
        run_job_for_testing(job, job_kwargs={"var1": "abc", "var2": 123})
    ```

!!! tip "Running Tests"
    You can run Job tests using either Django's test runner or `pytest`, depending on your environment:

    - `nautobot-server test myapp.tests.test_jobs`
    - `pytest myapp/tests/test_jobs.py`

    If your test file lives in `JOBS_ROOT`, make sure the `JOBS_ROOT` environment variable is set.

!!! tip
    For more advanced examples refer to the Nautobot source code, specifically `nautobot/extras/tests/test_jobs.py`.

## Shared Tests for App Jobs

+++ 3.3.3

`JobTestCases.JobRunTestCase` has shared tests that an app can use on each of its Jobs. The tests send requests to the Job run view and to the REST API run endpoint, and they do not execute a Job. See [Job Run Tests](../apps/api/testing.md#job-run-tests).

## Debugging Job Performance

Debugging the performance of Nautobot Jobs can be tricky, because they are executed in the Celery worker context. In order to gain extra visibility, [cProfile](https://docs.python.org/3/library/profile.html) can be used to profile the Job execution.

The 'profile' form field on Jobs is automatically available when the `DEBUG` setting is `True`. When you select that checkbox, a profiling report in the pstats format will be attached to the Job Result and can be downloaded directly from the Job Result detail view in the GUI.

!!! note
    If you need to run this in an environment where `DEBUG` is `False`, you have the option of using `nautobot-server runjob` with the `--profile` flag. According to the docs, `cProfile` should have minimal impact on the performance of the Job; still, proceed with caution when using this in a production environment.

## Reading Profiling Reports

Profiling files are saved in the format expected by Python's `pstats` module. A full description on how to deal with the output of `cProfile` can be found in the [Instant User's Manual](https://docs.python.org/3/library/profile.html#instant-user-s-manual).

Download the `.pstats` file from the Job Result detail view and analyze it locally:

```python
import pstats

stats = pstats.Stats("/path/to/downloaded/nautobot-jobresult-<uuid>.pstats")
stats.sort_stats(pstats.SortKey.CUMULATIVE).print_stats(10)
```

This prints the 10 functions where the Job spent the most time. You can customize the sort key and output to focus on specific bottlenecks.
