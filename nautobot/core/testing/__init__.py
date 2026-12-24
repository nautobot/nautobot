import collections
from contextlib import contextmanager
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import tag, TransactionTestCase as _TransactionTestCase

from nautobot.core.testing.api import APITestCase, APIViewTestCases
from nautobot.core.testing.filters import FilterTestCases
from nautobot.core.testing.jobs import JobTestCases
from nautobot.core.testing.mixins import NautobotTestCaseMixin, NautobotTestClient
from nautobot.core.testing.utils import (
    AssertNoRepeatedQueries,
    create_test_user,
    disable_warnings,
    extract_form_failures,
    extract_page_body,
    get_deletable_objects,
    post_data,
)
from nautobot.core.testing.views import ModelTestCase, ModelViewTestCase, TestCase, ViewTestCases
from nautobot.extras.jobs import get_job
from nautobot.extras.models import Job, JobResult

__all__ = (
    "APITestCase",
    "APIViewTestCases",
    "AssertNoRepeatedQueries",
    "FilterTestCases",
    "JobClassInfo",
    "JobTestCases",
    "ModelTestCase",
    "ModelViewTestCase",
    "NautobotTestCaseMixin",
    "NautobotTestClient",
    "TestCase",
    "ViewTestCases",
    "create_job_result_and_run_job",
    "create_test_user",
    "disable_warnings",
    "extract_form_failures",
    "extract_page_body",
    "get_deletable_objects",
    "get_job_class_and_model",
    "post_data",
    "run_job_for_testing",
)

# Use the proper swappable User model
User = get_user_model()


def run_job_for_testing(
    job, username="test-user", profile=False, console_log=False, celery_kwargs=None, job_kwargs=None, **extra_kwargs
):
    """
    Provide a common interface to run Nautobot jobs as part of unit tests.

    Args:
        job (Job): Job model instance (not Job class) to run
        username (str): Username of existing or to-be-created User account to own the JobResult.
        profile (bool): Whether to profile the job execution.
        console_log (bool): Whether to enable console logging.
        celery_kwargs (dict): Dictionary of kwargs to pass as **kwargs to `apply()` when job is run.
        job_kwargs (dict): keyword args passed to the job task

    Keyword Args:
        **extra_kwargs (any): Deprecated way of passing keyword arguments directly. If `job_kwargs`
            is not provided, these values will be used instead and a warning
            will be logged. Will be removed in a future version.

    Returns:
        (JobResult): representing the executed job
    """
    if job_kwargs is None:
        if not extra_kwargs:
            raise ValueError("`job_kwargs` has to be defined.")

        print(
            "Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"
        )
        job_kwargs = extra_kwargs

    # Enable the job if it wasn't enabled before
    if not job.enabled:
        job.enabled = True
        job.validated_save()

    user_instance, _ = User.objects.get_or_create(
        username=username, defaults={"is_superuser": True, "password": "password"}
    )
    if job.job_class is not None:
        # Convert querysets and model instances to primary keys, the same way the job form view and REST API do.
        job_kwargs = job.job_class.serialize_data(job_kwargs)
    # Run the job synchronously in the current thread as if it were being executed by a worker
    # TODO: in Nautobot core testing, we set `CELERY_TASK_ALWAYS_EAGER = True`, so we *could* use enqueue_job() instead,
    #       but switching now would be a potentially breaking change for apps...
    job_result = JobResult.execute_job(
        job_model=job,
        user=user_instance,
        profile=profile,
        console_log=console_log,
        job_kwargs=job_kwargs,
        celery_kwargs=celery_kwargs,
    )
    return job_result


def _split_runner_and_job_kwargs(kwargs):
    """
    Split a flat kwargs dict into runner-level kwargs and job-level kwargs.

    Keys matching `run_job_for_testing`'s own parameters (username, profile,
    console_log, celery_kwargs, job_kwargs) are treated as runner kwargs.
    Everything else is bundled into job_kwargs and merged with any explicit
    job_kwargs the caller already provided. Explicit job_kwargs win on conflict.

    `job_kwargs` is always set in the result, defaulting to `{}` if no
    job-level parameters were provided.

    Returns a single dict suitable for `run_job_for_testing(**result)`.
    """
    runner_param_names = {"username", "profile", "console_log", "celery_kwargs", "job_kwargs"}
    runner_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in runner_param_names}

    job_kwargs = dict(kwargs)
    job_kwargs.update(runner_kwargs.pop("job_kwargs", None) or {})
    runner_kwargs["job_kwargs"] = job_kwargs

    return runner_kwargs


def create_job_result_and_run_job(module, name, source="local", *args, **kwargs):
    """Test helper function to call get_job_class_and_model() then call run_job_for_testing()."""
    _job_class, job_model = get_job_class_and_model(module, name, source)
    runner_kwargs = _split_runner_and_job_kwargs(kwargs)
    job_result = run_job_for_testing(job=job_model, **runner_kwargs)
    job_result.refresh_from_db()
    return job_result


# Return value of `get_job_class_and_model()`.
JobClassInfo = collections.namedtuple("JobClassInfo", "job_class job_model")


def get_job_class_and_model(module, name, source="local"):
    """
    Test helper function to look up a job class and job model and ensure the latter is enabled.

    Args:
        module (str): Job module name
        name (str): Job class name
        source (str): Job grouping (default: "local")

    Returns:
        (JobClassInfo): Named 2-tuple of (job_class, job_model)
    """
    job_class = get_job(f"{module}.{name}")
    try:
        job_model = Job.objects.get(module_name=module, job_class_name=name)
    except Job.DoesNotExist as err:
        raise RuntimeError(
            f"Job database record for {module}.{name} not found. Known jobs are: {list(Job.objects.all())}"
        ) from err
    job_model.enabled = True
    job_model.validated_save()
    return JobClassInfo(job_class, job_model)


@tag("unit")
class TransactionTestCase(NautobotTestCaseMixin, _TransactionTestCase):
    """
    Base test case class using the TransactionTestCase for unit testing
    """

    # 'job_logs' is a proxy connection to the same (default) database that's used exclusively for Job logging
    databases = ("default", "job_logs")

    def setUp(self):
        """Provide a clean, post-migration state before each test case.

        django.test.TransactionTestCase truncates the database after each test runs. We need at least the default
        statuses present in the database in order to run tests."""
        super().setUp()
        self.setUpNautobot(client=True, populate_status=True)


class CelerySubprocessTestCase(TransactionTestCase):
    """
    A base class for testing Celery tasks (E2E) that spawn subprocesses.
    Ensures that subprocesses receive environment variables pointing to
    a test database.
    """

    @contextmanager
    def celery_subprocess_env(self, **extra_env):
        """
        A context manager that injects a test environment into subprocesses.
        It allows to optionally add additional variables via **extra_env.
        """
        test_db_name = connection.settings_dict["NAME"]

        env_overrides = {
            "NAUTOBOT_DB_NAME": test_db_name,
        }

        # Optionall set additional extra_env
        env_overrides.update(extra_env)

        with mock.patch.dict(os.environ, env_overrides):
            yield
