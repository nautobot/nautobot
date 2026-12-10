import datetime
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
from unittest import mock
import uuid

from constance.test import override_config
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.db.utils import InterfaceError, OperationalError
from django.test import override_settings, tag
from django.test.client import RequestFactory
from django.utils import timezone
import kubernetes.client
from kubernetes.client.exceptions import ApiException

from nautobot.core.forms import restrict_form_fields
from nautobot.core.testing import (
    CelerySubprocessTestCase,
    create_job_result_and_run_job,
    get_job_class_and_model,
    TestCase,
    TransactionTestCase,
)
from nautobot.core.utils.lookup import get_changes_for_model
from nautobot.dcim.models import Device, Location, LocationType
from nautobot.extras import models
from nautobot.extras.choices import (
    JobExecutionType,
    JobQueueTypeChoices,
    JobResultStatusChoices,
    LogLevelChoices,
    ObjectChangeEventContextChoices,
)
from nautobot.extras.context_managers import change_logging, JobHookChangeContext, web_request_context
from nautobot.extras.jobs import (
    BaseJob,
    BooleanVar,
    DryRunVar,
    enqueue_job_hooks,
    get_job,
    get_jobs,
    run_console_log_job_and_return_job_result,
    run_job,
)
from nautobot.extras.jobs_cancel import (
    CancelFactory,
    CeleryStrategy,
    JobAlreadyTerminal,
    JobLiveness,
    K8sStrategy,
    UnknownStrategy,
)
from nautobot.extras.models import Job, JobQueue, JobResult
from nautobot.extras.models.jobs import JOB_LOGS, JobLogEntry
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission, User


class ValidateDataBooleanDefaultTest(TestCase):
    """`validate_data()` restores a BooleanVar's declared default when the caller omits the key.

    A bound Django BooleanField cleans an absent key to False rather than to its `initial`, because an
    unchecked HTML checkbox submits nothing. A JSON API body carries no such convention, so without this
    an API caller silently gets the opposite of the job's declared default.
    """

    class BooleanDefaultsJob(BaseJob):
        on_by_default = BooleanVar(default=True)
        off_by_default = BooleanVar(default=False)
        undeclared = BooleanVar()
        dryrun = DryRunVar()

        def run(self):  # pylint: disable=arguments-differ
            pass

    def test_omitted_boolean_takes_its_declared_default(self):
        cleaned_data = self.BooleanDefaultsJob.validate_data({})
        self.assertTrue(cleaned_data["on_by_default"])
        self.assertFalse(cleaned_data["off_by_default"])
        self.assertFalse(cleaned_data["undeclared"])

    def test_explicit_false_is_not_overridden(self):
        """An explicit False must survive -- otherwise a deliberately-cleared checkbox is re-asserted."""
        cleaned_data = self.BooleanDefaultsJob.validate_data({"on_by_default": False})
        self.assertFalse(cleaned_data["on_by_default"])

    def test_explicit_true_is_preserved(self):
        cleaned_data = self.BooleanDefaultsJob.validate_data({"undeclared": True})
        self.assertTrue(cleaned_data["undeclared"])

    def test_dryrun_is_excluded_from_the_fill(self):
        """DryRunVar is excluded, dryrun being able to waive a Job's approval requirement.

        Asserted against the fill rather than against `validate_data`'s output: `DryRunVar.__init__`
        forces `default=False`, so including it would contribute `{"dryrun": False}` and clean to the
        same False either way. The exclusion is only observable here.
        """
        job = self.BooleanDefaultsJob
        defaults = job._omitted_boolean_var_defaults({}, job._get_vars())
        self.assertNotIn("dryrun", defaults)
        # ... and the fill is otherwise working, so that absence means something
        self.assertIn("on_by_default", defaults)


class JobTest(TestCase):
    """
    Test job features that don't require a transaction test case.
    """

    def test_as_form_no_job_model(self):
        """Job.as_form() test with no corresponding job_model (https://github.com/nautobot/nautobot/issues/6773)."""
        form = BaseJob.as_form()
        self.assertSequenceEqual(list(form.fields.keys()), [])

    def test_field_default(self):
        """
        Job test with field that is a default value that is falsey.
        https://github.com/nautobot/nautobot/issues/2039
        """
        module = "field_default"
        name = "TestFieldDefault"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form()
        self.assertInHTML(
            """<tr><th><label for="id_var_int">Var int:</label></th><td>
<input type="number" name="var_int" value="0" max="3600" class="form-control" required aria-describedby="id_var_int_helptext" id="id_var_int">
<br><span class="helptext" id="id_var_int_helptext">Test default of 0 Falsey</span></td></tr>
<tr><th><label for="id_var_int_no_default">Var int no default:</label></th> <td>
<input type="number" name="var_int_no_default" max="3600" class="form-control" aria-describedby="id_var_int_no_default_helptext" id="id_var_int_no_default">
<br><span class="helptext" id="id_var_int_no_default_helptext">Test default without default</span></td></tr>""",
            form.as_table(),
        )

    def test_field_order(self):
        """
        Job test with field order.
        """
        module = "field_order"
        name = "TestFieldOrder"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["var1", "var2", "var23"])

    def test_no_field_order(self):
        """
        Job test without field_order.
        """
        module = "no_field_order"
        name = "TestNoFieldOrder"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["var23", "var2"])

    def test_no_field_order_inherited_variable(self):
        """
        Job test without field_order with a variable inherited from the base class
        """
        module = "no_field_order"
        name = "TestDefaultFieldOrderWithInheritance"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form()
        self.assertSequenceEqual(
            list(form.fields.keys()),
            ["testvar1", "b_testvar2", "a_testvar3"],
        )

    def test_dryrun_default(self):
        """Test that dryrun_default is reflected in job form."""
        module = "dry_run"
        name = "TestDryRun"
        job_class, job_model = get_job_class_and_model(module, name)

        # not overridden on job model, initial form field value should match job class
        job_model.dryrun_default_override = False
        job_model.save()
        form = job_class.as_form()
        self.assertEqual(form.fields["dryrun"].initial, job_class.dryrun_default)

        # overridden on job model, initial form field value should match job model
        job_model.dryrun_default_override = True
        job_model.dryrun_default = not job_class.dryrun_default
        job_model.save()
        form = job_class.as_form()
        self.assertEqual(form.fields["dryrun"].initial, job_model.dryrun_default)

    def test_job_task_queues_setter(self):
        """Test the task_queues property setter on Job."""
        module = "dry_run"
        name = "TestDryRun"
        _, job_model = get_job_class_and_model(module, name)

        invalid_queue = "Invalid job Queue"
        with self.assertRaises(ValidationError) as cm:
            job_model.task_queues = [invalid_queue]
            job_model.validated_save()
        self.assertIn(f"Job Queue {invalid_queue} does not exist in the database.", str(cm.exception))

    def test_job_class_job_queues(self):
        """
        Test job form with custom task queues defined on the job class
        """
        module = "task_queues"
        name = "TestWorkerQueues"
        job_class, job_model = get_job_class_and_model(module, name)
        jq_1, _ = models.JobQueue.objects.get_or_create(
            name="celery", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        jq_2, _ = models.JobQueue.objects.get_or_create(
            name="irrelevant", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        job_model.job_queues.set([jq_1, jq_2])
        form = job_class.as_execution_form()
        self.assertQuerySetEqual(
            form.fields["_job_queue"].queryset,
            models.JobQueue.objects.filter(jobs=job_model),
        )

    def test_supports_dryrun(self):
        """
        Test job class supports_dryrun field and job model supports_dryrun field
        """

        module = "dry_run"
        name = "TestDryRun"
        job_class, job_model = get_job_class_and_model(module, name)
        self.assertTrue(job_class.supports_dryrun)
        self.assertTrue(job_model.supports_dryrun)

        module = "pass_job"
        name = "TestPassJob"
        job_class, job_model = get_job_class_and_model(module, name)
        self.assertFalse(job_class.supports_dryrun)
        self.assertFalse(job_model.supports_dryrun)

    def test_as_form_approval_view_disables_all_fields(self):
        """
        approval_view=True should disable all fields in the execution form.
        """
        module = "ipaddress_vars"
        name = "TestIPAddresses"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form(approval_view=True)
        for field_name, field in form.fields.items():
            self.assertTrue(field.disabled, msg=f"Field '{field_name}' should be disabled in approval view")

    def test_as_form_approval_view_false_fields_enabled(self):
        """
        approval_view=False (default) should leave all fields enabled.
        """
        module = "ipaddress_vars"
        name = "TestIPAddresses"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_form(approval_view=False)
        for field_name, field in form.fields.items():
            self.assertFalse(field.disabled, msg=f"Field '{field_name}' should not be disabled")

    def test_submodule_in_jobs_root(self):
        """
        Test that a subdirectory/submodule in JOBS_ROOT can contain Jobs.
        """
        job_class, job_model = get_job_class_and_model("jobs_module.jobs_submodule.jobs", "ChildJob")
        self.assertIsNotNone(job_class)
        self.assertIsNotNone(job_model)

    def test_relative_import_among_files_in_jobs_root(self):
        """
        Test that a module in JOBS_ROOT can import from other modules in JOBS_ROOT.
        """
        job_class, job_model = get_job_class_and_model("relative_import", "TestReallyPass")
        self.assertIsNotNone(job_class)
        self.assertIsNotNone(job_model)

    def test_get_jobs_from_jobs_root(self):
        """
        Test that get_jobs() correctly loads jobs from JOBS_ROOT as its contents change.
        """
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                with override_settings(JOBS_ROOT=temp_dir):
                    # Create a new Job and make sure it's discovered correctly
                    with open(os.path.join(temp_dir, "my_jobs.py"), "w") as fd:
                        fd.write(
                            """\
from nautobot.apps.jobs import Job, register_jobs
class MyJob(Job):
    def run(self):
        pass
register_jobs(MyJob)
"""
                        )
                    jobs_data = get_jobs(reload=True)
                    self.assertIn("my_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyJob"))
                    # Also make sure some representative previous JOBS_ROOT jobs aren't still around:
                    self.assertNotIn("dry_run.TestDryRun", jobs_data.keys())
                    self.assertNotIn("pass_job.TestPassJob", jobs_data.keys())

                    # Create a second Job in the same module
                    with open(os.path.join(temp_dir, "my_jobs.py"), "a") as fd:
                        fd.write(
                            """
class MyOtherJob(MyJob):
    pass
register_jobs(MyOtherJob)
"""
                        )
                    jobs_data = get_jobs(reload=True)
                    self.assertIn("my_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyJob"))
                    self.assertIn("my_jobs.MyOtherJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyOtherJob"))

                    # Create a third Job in another module
                    with open(os.path.join(temp_dir, "their_jobs.py"), "w") as fd:
                        fd.write(
                            """
from nautobot.apps.jobs import Job, register_jobs

class MyJob(Job):
    def run(self):
        pass
register_jobs(MyJob)
"""
                        )
                    jobs_data = get_jobs(reload=True)
                    self.assertIn("my_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyJob"))
                    self.assertIn("my_jobs.MyOtherJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyOtherJob"))
                    self.assertIn("their_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("their_jobs.MyJob"))
                    self.assertNotEqual(get_job("my_jobs.MyJob"), get_job("their_jobs.MyJob"))

                    # Delete a module
                    os.remove(os.path.join(temp_dir, "their_jobs.py"))
                    jobs_data = get_jobs(reload=True)
                    self.assertIn("my_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyJob"))
                    self.assertIn("my_jobs.MyOtherJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyOtherJob"))
                    self.assertNotIn("their_jobs", jobs_data.keys())
                    self.assertIsNone(get_job("their_jobs.MyJob"))

                    # Create a module with an inauspicious name
                    with open(os.path.join(temp_dir, "traceback.py"), "w") as fd:
                        fd.write(
                            """
from nautobot.apps.jobs import Job, register_jobs

class BadJob(Job):
    def run(self):
        raise RuntimeError("You ran a bad job!")
register_jobs(BadJob)
"""
                        )
                    jobs_data = get_jobs(reload=True)
                    self.assertIn("my_jobs.MyJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyJob"))
                    self.assertIn("my_jobs.MyOtherJob", jobs_data.keys())
                    self.assertIsNotNone(get_job("my_jobs.MyOtherJob"))
                    # Since `traceback` conflicts with a system module, it should not get loaded
                    self.assertNotIn("traceback.BadJob", jobs_data.keys())
                    self.assertIsNone(get_job("traceback.BadJob"))

                    # TODO: testing with subdirectories/submodules under JOBS_ROOT...
        finally:
            # Clean up back to normal behavior
            get_jobs(reload=True)

    def test_concurrent_import_jobs(self):
        """
        Test that concurrent calls to import_jobs() don't raise KeyError.

        Regression test for https://github.com/nautobot/nautobot/issues/8614
        """
        import threading

        from nautobot.core.celery import import_jobs

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                with override_settings(JOBS_ROOT=temp_dir):
                    # Create a job file so there's something to flush/reload
                    with open(os.path.join(temp_dir, "concurrent_test_jobs.py"), "w") as fd:
                        fd.write(
                            """\
from nautobot.apps.jobs import Job, register_jobs
class ConcurrentTestJob(Job):
    def run(self):
        pass
register_jobs(ConcurrentTestJob)
"""
                        )
                    # Initial load
                    get_jobs(reload=True)
                    self.assertIn("concurrent_test_jobs.ConcurrentTestJob", get_jobs().keys())

                    errors = []
                    num_threads = 4
                    barrier = threading.Barrier(num_threads)

                    def call_import_jobs():
                        try:
                            barrier.wait(timeout=5)
                            import_jobs()
                        except Exception as e:
                            errors.append(e)

                    threads = [threading.Thread(target=call_import_jobs) for _ in range(num_threads)]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(timeout=30)

                    self.assertEqual(errors, [], f"Concurrent import_jobs() raised exceptions: {errors}")
        finally:
            # Clean up back to normal behavior
            get_jobs(reload=True)

    @tag("example_app")
    def test_app_dynamic_jobs(self):
        """
        Test that get_job() correctly reloads dynamic jobs when `NautobotAppConfig.provides_dynamic_jobs` is True.
        """
        with mock.patch("nautobot.extras.jobs.get_jobs", autospec=True) as mock_get_jobs:
            # example_app_with_view_override provides dynamic jobs
            get_job("example_app_with_view_override.jobs.ExampleHiddenJob", reload=True)
            mock_get_jobs.assert_called_once_with(reload=True)
            mock_get_jobs.reset_mock()
            # example_app does NOT provide dynamic jobs
            get_job("example_app.jobs.ExampleEverythingJob", reload=True)
            mock_get_jobs.assert_called_once_with(reload=False)

    def test_as_execution_form_no_job_model(self):
        """Job.as_execution_form() test with no corresponding job_model (https://github.com/nautobot/nautobot/issues/6773)."""
        form = BaseJob.as_execution_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["_profile", "_console_log", "_job_queue"])

    def test_as_execution_form_base_fields(self):
        """
        as_execution_form() should always return the same base fields regardless of job-specific
        variables or field_order - job data fields never bleed into the execution form.
        """
        for module, name in [
            ("field_order", "TestFieldOrder"),
            ("no_field_order", "TestNoFieldOrder"),
            ("pass_job", "TestPassJob"),
        ]:
            with self.subTest(job=f"{module}.{name}"):
                job_class = get_job(f"{module}.{name}")
                form = job_class.as_execution_form()
                self.assertIn("_profile", form.fields)
                self.assertIn("_console_log", form.fields)
                self.assertIn("_job_queue", form.fields)

    def test_as_execution_form_console_log_initial_reflects_job_class(self):
        """
        _console_log initial value should match job class console_log_default attribute
        when console_log_default_override is False on the job model.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class, job_model = get_job_class_and_model(module, name)

        job_model.console_log_default_override = False
        job_model.save()
        form = job_class.as_execution_form()
        self.assertEqual(form.fields["_console_log"].initial, job_class.console_log_default)

    def test_as_execution_form_console_log_initial_reflects_job_model_override(self):
        """
        _console_log initial value should match job_model.console_log_default when console_log_default_override is True.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class, job_model = get_job_class_and_model(module, name)

        job_model.console_log_default_override = True
        job_model.console_log_default = not job_class.console_log_default
        job_model.save()
        form = job_class.as_execution_form()
        self.assertEqual(form.fields["_console_log"].initial, job_model.console_log_default)

    def test_as_execution_form_job_queue_initial_is_default_queue(self):
        """
        _job_queue initial value should be set to job_model.default_job_queue.pk.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class, job_model = get_job_class_and_model(module, name)
        form = job_class.as_execution_form()
        self.assertEqual(form.fields["_job_queue"].initial, job_model.default_job_queue.pk)

    def test_as_execution_form_singleton_has_ignore_lock_field(self):
        """
        Singleton jobs should have _ignore_singleton_lock field in execution form.
        """
        module = "singleton"
        name = "TestSingletonJob"
        job_class, _ = get_job_class_and_model(module, name)
        self.assertTrue(job_class.is_singleton)
        form = job_class.as_execution_form()
        self.assertIn("_ignore_singleton_lock", form.fields)

    def test_as_execution_form_non_singleton_has_no_ignore_lock_field(self):
        """
        Non-singleton jobs should NOT have _ignore_singleton_lock field in execution form.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class, _ = get_job_class_and_model(module, name)
        self.assertFalse(job_class.is_singleton)
        form = job_class.as_execution_form()
        self.assertNotIn("_ignore_singleton_lock", form.fields)

    @override_settings(DEBUG=False)
    def test_as_execution_form_profile_hidden_when_not_debug(self):
        """
        _profile field should use HiddenInput widget when DEBUG=False.
        """
        from django import forms as django_forms

        module = "pass_job"
        name = "TestPassJob"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_execution_form()
        self.assertIsInstance(form.fields["_profile"].widget, django_forms.HiddenInput)

    @override_settings(DEBUG=True)
    def test_as_execution_form_profile_visible_when_debug(self):
        """
        _profile field should NOT use HiddenInput widget when DEBUG=True.
        """
        from django import forms as django_forms

        module = "pass_job"
        name = "TestPassJob"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_execution_form()
        self.assertNotIsInstance(form.fields["_profile"].widget, django_forms.HiddenInput)

    def test_as_execution_form_approval_view_disables_all_fields(self):
        """
        approval_view=True should disable all fields in the execution form.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_execution_form(approval_view=True)
        for field_name, field in form.fields.items():
            self.assertTrue(field.disabled, msg=f"Field '{field_name}' should be disabled in approval view")

    def test_as_execution_form_approval_view_false_fields_enabled(self):
        """
        approval_view=False (default) should leave all fields enabled.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_execution_form(approval_view=False)
        for field_name, field in form.fields.items():
            self.assertFalse(field.disabled, msg=f"Field '{field_name}' should not be disabled")

    def test_as_execution_form_valid_with_post_data(self):
        """
        as_execution_form() should validate correctly when given valid POST data.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_class, job_model = get_job_class_and_model(module, name)
        post_data = {
            "_profile": False,
            "_console_log": False,
            "_job_queue": str(job_model.default_job_queue.pk),
        }
        form = job_class.as_execution_form(data=post_data)
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")

    def test_as_execution_form_does_not_contain_job_data_fields(self):
        """
        Job-specific variable fields must never appear in the execution form,
        even for jobs that define many variables.
        """
        module = "ipaddress_vars"
        name = "TestIPAddresses"
        job_class = get_job(f"{module}.{name}")
        form = job_class.as_execution_form()
        fields = {name: var.as_field() for name, var in job_class._get_vars().items()}
        self.assertNotEqual(fields, {})
        self.assertFalse(any(name in form.fields for name in fields))


class JobTransactionTest(TransactionTestCase):
    """
    Test job features that require a transaction test case.
    """

    databases = ("default", "job_logs")
    maxDiff = None

    def setUp(self):
        super().setUp()

        # Initialize fake request that will be required to execute Webhooks (in jobs.)
        self.request = RequestFactory().request(SERVER_NAME="WebRequestContext")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

    def test_bulk_delete_system_jobs_fail(self):
        system_job_queryset = Job.objects.filter(module_name__startswith="nautobot.")
        pk_list = [str(pk) for pk in system_job_queryset.values_list("pk", flat=True)[:3]]
        initial_count = Job.objects.all().count()
        self.add_permissions("extras.delete_job")
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs.bulk_actions",
            "BulkDeleteObjects",
            content_type=ContentType.objects.get_for_model(Job).id,
            delete_all=False,
            filter_query_params={},
            pk_list=pk_list,
            username=self.user.username,
        )
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        error_log = JobLogEntry.objects.get(job_result=job_result, log_level=LogLevelChoices.LOG_ERROR)
        self.assertIn(
            f"Unable to delete Job {system_job_queryset.first()}. System Job cannot be deleted", error_log.message
        )
        self.assertEqual(initial_count, Job.objects.all().count())

    def test_job_bulk_edit_default_queue_stays_default_after_one_field_update(self):
        self.add_permissions("extras.change_job", "extras.view_job")
        job_class_to_test = "TestPassJob"
        job_description = "default job queue test"
        job_to_test = Job.objects.get(job_class_name=job_class_to_test)
        queryset = Job.objects.filter(installed=True, hidden=False, job_class_name=job_class_to_test)
        default_job_queue = job_to_test.default_job_queue
        pk_list = list(queryset.values_list("pk", flat=True))

        job_ct = ContentType.objects.get_for_model(Job)
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs.bulk_actions",
            "BulkEditObjects",
            content_type=job_ct.id,
            edit_all=False,
            pk_list=pk_list,
            filter_query_params={},
            form_data={
                "pk": pk_list,
                "description": job_description,
            },
            username=self.user.username,
        )
        self.assertJobResultStatus(job_result)
        self.assertEqual(Job.objects.filter(description=job_description).count(), queryset.count())
        warnings_errors = JobLogEntry.objects.filter(
            job_result=job_result, log_level__in=[LogLevelChoices.LOG_WARNING, LogLevelChoices.LOG_ERROR]
        )
        self.assertFalse(warnings_errors.exists(), warnings_errors.values_list("message", flat=True))
        instance = Job.objects.get(job_class_name=job_class_to_test)
        self.assertEqual(instance.description, job_description)
        self.assertEqual(instance.default_job_queue, default_job_queue)

    def test_job_bulk_edit_preserve_job_queues_after_one_field_update(self):
        self.add_permissions("extras.change_job", "extras.view_job")
        job_class_to_test = "TestPassJob"
        job_description = "job queues test"
        job_to_test = Job.objects.get(job_class_name=job_class_to_test)

        # Simulate 3 job queues set
        job_queues = JobQueue.objects.all()[:3]
        job_to_test.job_queues.set(job_queues)
        job_to_test.job_queues.add(job_to_test.default_job_queue)
        job_to_test.job_queues_override = True
        job_to_test.save()

        expected_job_queues = list(job_to_test.job_queues.values_list("pk", flat=True))

        queryset = Job.objects.filter(installed=True, hidden=False, job_class_name=job_class_to_test)
        pk_list = list(queryset.values_list("pk", flat=True))

        job_ct = ContentType.objects.get_for_model(Job)
        job_result = create_job_result_and_run_job(
            "nautobot.core.jobs.bulk_actions",
            "BulkEditObjects",
            content_type=job_ct.id,
            edit_all=False,
            pk_list=pk_list,
            filter_query_params={},
            form_data={
                "pk": pk_list,
                "description": job_description,
            },
            username=self.user.username,
        )
        self.assertJobResultStatus(job_result)
        self.assertEqual(Job.objects.filter(description=job_description).count(), queryset.count())
        warnings_errors = JobLogEntry.objects.filter(
            job_result=job_result, log_level__in=[LogLevelChoices.LOG_WARNING, LogLevelChoices.LOG_ERROR]
        )
        self.assertFalse(warnings_errors.exists(), warnings_errors.values_list("message", flat=True))

        instance = Job.objects.get(job_class_name=job_class_to_test)
        self.assertEqual(instance.description, job_description)
        self.assertQuerySetEqual(instance.job_queues.all(), JobQueue.objects.filter(pk__in=expected_job_queues))

    def test_job_hard_time_limit_less_than_soft_time_limit(self):
        """
        Job test which produces a warning log message because the time_limit is less than the soft_time_limit.
        """
        module = "soft_time_limit_greater_than_time_limit"
        name = "TestSoftTimeLimitGreaterThanHardTimeLimit"
        job_result = create_job_result_and_run_job(module, name)
        log_warning = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_WARNING, grouping="initialization"
        ).first()
        self.assertEqual(
            log_warning.message,
            "The hard time limit of 5.0 seconds is less than "
            "or equal to the soft time limit of 10.0 seconds. "
            "This job will fail silently after 5.0 seconds.",
        )

    def test_job_run_logs_source_version(self):
        """The "Running job" log entry at the start of each job run includes the job's source version."""
        module = "pass_job"
        name = "TestPassJob"
        job_result = create_job_result_and_run_job(module, name)
        self.assertTrue(
            models.JobLogEntry.objects.filter(
                job_result=job_result,
                log_level=LogLevelChoices.LOG_INFO,
                grouping="initialization",
                # pass_job is a JOBS_ROOT-style job, so no version information is available
                message="Running job (source version: unknown)",
            ).exists()
        )

        # With a resolvable source version (e.g. a Git-repository-provided job), the version itself is logged
        with mock.patch.object(models.Job, "source_version", new_callable=mock.PropertyMock) as mock_source_version:
            mock_source_version.return_value = "0123456789abcdef0123456789abcdef01234567"
            job_result = create_job_result_and_run_job(module, name)
        self.assertTrue(
            models.JobLogEntry.objects.filter(
                job_result=job_result,
                log_level=LogLevelChoices.LOG_INFO,
                grouping="initialization",
                message="Running job (source version: 0123456789abcdef0123456789abcdef01234567)",
            ).exists()
        )

    def test_job_pass(self):
        """
        Job test with pass result.
        """
        module = "pass_job"
        name = "TestPassJob"
        job_result = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result)
        self.assertEqual(job_result.result, True)
        logs = job_result.job_log_entries
        self.assertGreater(logs.count(), 0)
        try:
            logs.get(message="before_start() was called as expected")
            logs.get(message="Success")
            logs.get(message="on_success() was called as expected")
            logs.get(message="after_return() was called as expected")
        except models.JobLogEntry.DoesNotExist:
            for log in logs.all():
                print(log.message)
            print(job_result.traceback)
            raise

    def test_synchronous_enqueue_job_sets_started_before_run(self):
        """
        When enqueue_job is called with synchronous=True (e.g. runjob --local or Kubernetes job pod),
        JobResult status and date_started must be set to STARTED before run_job.apply() executes,
        so the UI shows "Running" instead of "Pending" until the job completes.
        """
        import nautobot.extras.jobs as jobs_module

        real_run_job = jobs_module.run_job
        with mock.patch("nautobot.extras.jobs.run_job") as mock_run_job:

            def apply_wrapper(*args, **kwargs):
                task_id = kwargs.get("task_id")
                if task_id is not None:
                    job_result = models.JobResult.objects.get(pk=task_id)
                    self.assertEqual(
                        job_result.status,
                        JobResultStatusChoices.STATUS_STARTED,
                        "JobResult should be STARTED before run_job.apply() when running synchronously",
                    )
                    self.assertIsNotNone(
                        job_result.date_started,
                        "date_started should be set before run_job.apply() when running synchronously",
                    )
                return real_run_job.apply(*args, **kwargs)

            mock_run_job.apply = apply_wrapper
            job_result = create_job_result_and_run_job("pass_job", "TestPassJob")
            self.assertJobResultStatus(job_result)

    def test_job_result_manager_censor_sensitive_variables(self):
        """
        Job test with JobResult Censored Sensitive Variables.
        """
        module = "has_sensitive_variables"
        name = "TestHasSensitiveVariables"
        # This function create_job_result_and_run_job and the subsequent functions' arguments are very messy
        job_result = create_job_result_and_run_job(module, name, "local", 1, 2, "3", kwarg_1=1, kwarg_2="2")
        self.assertJobResultStatus(job_result)
        self.assertEqual(job_result.task_args, [])
        self.assertEqual(job_result.task_kwargs, {})

    def test_job_fail(self):
        """
        Job test with fail result.
        """
        module = "fail"
        for name in ["TestFailJob", "TestFailInBeforeStart", "TestFailCleanly", "TestFailCleanlyInBeforeStart"]:
            with self.subTest(job=name):
                job_result = create_job_result_and_run_job(module, name)
                self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
                logs = job_result.job_log_entries
                self.assertGreater(logs.count(), 0)
                try:
                    logs.get(message="before_start() was called as expected")
                    logs.get(message="I'm a test job that fails!")
                    logs.get(message="on_failure() was called as expected")
                    logs.get(message="after_return() was called as expected")
                except models.JobLogEntry.DoesNotExist:
                    for log in logs.all():
                        print(log.message)
                    print(job_result.traceback)
                    raise

    def test_job_fail_with_sanitization(self):
        """
        Job test with fail result that is sanitized.
        """
        module = "fail"
        name = "TestFailWithSanitization"
        job_result = create_job_result_and_run_job(module, name)
        json_result = json.dumps(job_result.result)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertIn("(redacted)@github.com", json_result)
        self.assertNotIn("abc123@github.com", json_result)
        self.assertIn("(redacted)@github.com", job_result.traceback)
        self.assertNotIn("abc123@github.com", job_result.traceback)

    def test_atomic_transaction_decorator_job_pass(self):
        """
        Job with @transaction.atomic decorator test with pass result.
        """
        module = "atomic_transaction"
        name = "TestAtomicDecorator"
        job_result = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result)
        # Ensure DB transaction was not aborted
        self.assertTrue(models.Status.objects.filter(name="Test database atomic rollback 1").exists())
        # Ensure the correct job log messages were saved
        job_logs = models.JobLogEntry.objects.filter(job_result=job_result).values_list("message", flat=True)
        self.assertEqual(len(job_logs), 3, job_logs)
        self.assertIn("Running job (source version: unknown)", job_logs)
        self.assertIn("Job succeeded.", job_logs)
        self.assertIn("Job completed", job_logs)
        self.assertNotIn("Job failed, all database changes have been rolled back.", job_logs)

    def test_atomic_transaction_decorator_job_pass_with_console_log(self):
        """
        Job with @transaction.atomic decorator test with pass result and console log enabled.
        """
        module = "atomic_transaction"
        name = "TestAtomicDecorator"
        job_result = create_job_result_and_run_job(module, name, console_log=True)
        self.assertJobResultStatus(job_result)
        # Ensure DB transaction was not aborted
        self.assertTrue(models.Status.objects.filter(name="Test database atomic rollback 1").exists())
        # Ensure the correct job console text were saved
        job_console_logs = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list("text", flat=True)
        self.assertEqual(len(job_console_logs), 3, job_console_logs)
        self.assertIn("Running job (source version: unknown)", job_console_logs)
        self.assertIn("Job succeeded.", job_console_logs)
        self.assertIn("Job completed", job_console_logs)
        self.assertNotIn("Job failed, all database changes have been rolled back.", job_console_logs)

    def test_atomic_transaction_context_manager_job_pass(self):
        """
        Job with `with transaction.atomic()` context manager test with pass result.
        """
        module = "atomic_transaction"
        name = "TestAtomicContextManager"
        job_result = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result)
        # Ensure DB transaction was not aborted
        self.assertTrue(models.Status.objects.filter(name="Test database atomic rollback 2").exists())
        # Ensure the correct job log messages were saved
        job_logs = models.JobLogEntry.objects.filter(job_result=job_result).values_list("message", flat=True)
        self.assertEqual(len(job_logs), 3, job_logs)
        self.assertIn("Running job (source version: unknown)", job_logs)
        self.assertIn("Job succeeded.", job_logs)
        self.assertIn("Job completed", job_logs)
        self.assertNotIn("Job failed, all database changes have been rolled back.", job_logs)

    def test_atomic_transaction_context_manager_job_pass_with_console_log(self):
        """
        Job with `with transaction.atomic()` context manager test with pass result and console log enabled.
        """
        module = "atomic_transaction"
        name = "TestAtomicContextManager"
        job_result = create_job_result_and_run_job(module, name, console_log=True)
        self.assertJobResultStatus(job_result)
        # Ensure DB transaction was not aborted
        self.assertTrue(models.Status.objects.filter(name="Test database atomic rollback 2").exists())
        # Ensure the correct job console text were saved
        job_console_logs = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list("text", flat=True)
        self.assertEqual(len(job_console_logs), 3, job_console_logs)
        self.assertIn("Running job (source version: unknown)", job_console_logs)
        self.assertIn("Job succeeded.", job_console_logs)
        self.assertIn("Job completed", job_console_logs)
        self.assertNotIn("Job failed, all database changes have been rolled back.", job_console_logs)

    def test_atomic_transaction_decorator_job_fail(self):
        """
        Job with @transaction.atomic decorator test with fail result.
        """
        module = "atomic_transaction"
        name = "TestAtomicDecorator"
        job_result = create_job_result_and_run_job(module, name, should_fail=True)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        # Ensure DB transaction was aborted
        self.assertFalse(models.Status.objects.filter(name="Test database atomic rollback 1").exists())
        # Ensure the correct job log messages were saved
        job_logs = models.JobLogEntry.objects.filter(job_result=job_result).values_list("message", flat=True)
        self.assertEqual(len(job_logs), 2, job_logs)
        self.assertIn("Running job (source version: unknown)", job_logs)
        self.assertIn("Job failed, all database changes have been rolled back.", job_logs)
        self.assertNotIn("Job succeeded.", job_logs)

    def test_atomic_transaction_decorator_job_fail_with_console_log(self):
        """
        Job with @transaction.atomic decorator test with fail result and console log enabled.
        """
        module = "atomic_transaction"
        name = "TestAtomicDecorator"
        job_result = create_job_result_and_run_job(module, name, should_fail=True, console_log=True)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        # Ensure DB transaction was aborted
        self.assertFalse(models.Status.objects.filter(name="Test database atomic rollback 1").exists())
        # Ensure the correct job console text were saved
        job_console_logs = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list("text", flat=True)
        self.assertEqual(len(job_console_logs), 2, job_console_logs)
        self.assertIn("Running job (source version: unknown)", job_console_logs)
        self.assertIn("Job failed, all database changes have been rolled back.", job_console_logs)
        self.assertNotIn("Job succeeded.", job_console_logs)

    def test_atomic_transaction_context_manager_job_fail(self):
        """
        Job with `with transaction.atomic()` context manager test with fail result.
        """
        module = "atomic_transaction"
        name = "TestAtomicContextManager"
        job_result = create_job_result_and_run_job(module, name, should_fail=True)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        # Ensure DB transaction was aborted
        self.assertFalse(models.Status.objects.filter(name="Test database atomic rollback 2").exists())
        # Ensure the correct job log messages were saved
        job_logs = models.JobLogEntry.objects.filter(job_result=job_result).values_list("message", flat=True)
        self.assertEqual(len(job_logs), 2, job_logs)
        self.assertIn("Running job (source version: unknown)", job_logs)
        self.assertIn("Job failed, all database changes have been rolled back.", job_logs)
        self.assertNotIn("Job succeeded.", job_logs)

    def test_atomic_transaction_context_manager_job_fail_with_console_log(self):
        """
        Job with `with transaction.atomic()` context manager test with fail result and console log enabled.
        """
        module = "atomic_transaction"
        name = "TestAtomicContextManager"
        job_result = create_job_result_and_run_job(module, name, should_fail=True, console_log=True)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        # Ensure DB transaction was aborted
        self.assertFalse(models.Status.objects.filter(name="Test database atomic rollback 2").exists())
        # Ensure the correct job console text were saved
        job_console_logs = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list("text", flat=True)
        self.assertEqual(len(job_console_logs), 2, job_console_logs)
        self.assertIn("Running job (source version: unknown)", job_console_logs)
        self.assertIn("Job failed, all database changes have been rolled back.", job_console_logs)
        self.assertNotIn("Job succeeded.", job_console_logs)

    def test_ip_address_vars(self):
        """
        Test that IPAddress variable fields behave as expected.

        This test case exercises the following types for both IPv4 and IPv6:

        - IPAddressVar
        - IPAddressWithMaskVar
        - IPNetworkVar
        """
        module = "ipaddress_vars"
        name = "TestIPAddresses"
        job_class, _job_model = get_job_class_and_model(module, name)

        # Fill out the form
        form_data = {
            "ipv4_address": "1.2.3.4",
            "ipv4_with_mask": "1.2.3.4/32",
            "ipv4_network": "1.2.3.0/24",
            "ipv6_address": "2001:db8::1",
            "ipv6_with_mask": "2001:db8::1/64",
            "ipv6_network": "2001:db8::/64",
        }
        form = job_class.as_form(form_data)
        self.assertTrue(form.is_valid())

        # Prepare the job data
        data = job_class.serialize_data(form.cleaned_data)
        # Need to pass a mock request object as execute_webhooks will be called with the creation of the objects.
        job_result = create_job_result_and_run_job(module, name, **data)

        log_info = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, grouping="run"
        ).first()

        job_result_data = json.loads(log_info.log_object) if log_info.log_object else None

        # Assert stuff
        self.assertJobResultStatus(job_result)
        self.assertEqual(form_data, job_result_data)

    @override_settings(
        SANITIZER_PATTERNS=((re.compile(r"(secret is )\S+"), r"\1{replacement}"),),
    )
    def test_log_redaction(self):
        """
        Test that an attempt is made at log redaction.
        """
        module = "log_redaction"
        name = "TestLogRedaction"
        job_result = create_job_result_and_run_job(module, name)

        logs = models.JobLogEntry.objects.filter(job_result=job_result, grouping="run")
        self.assertGreater(logs.count(), 0)
        for log in logs:
            if log.message != "Job completed":
                self.assertEqual(log.message, "The secret is (redacted)")

    @override_settings(
        SANITIZER_PATTERNS=((re.compile(r"(secret is )\S+"), r"\1{replacement}"),),
    )
    def test_console_log_redaction(self):
        """
        Test that an attempt is made at console log redaction.
        """
        module = "log_redaction"
        name = "TestLogRedaction"
        job_result = create_job_result_and_run_job(module, name, console_log=True)

        console_logs = models.JobConsoleEntry.objects.filter(job_result=job_result)
        for console_log in console_logs:
            if "The secret is" in console_log.text:
                self.assertEqual(console_log.text, "The secret is (redacted)")

    def test_log_skip_db_logging(self):
        """
        Test that an attempt is made at log redaction.
        """
        module = "log_skip_db_logging"
        name = "TestLogSkipDBLogging"
        job_result = create_job_result_and_run_job(module, name)

        logs = job_result.job_log_entries
        self.assertGreater(logs.count(), 0)
        self.assertFalse(logs.filter(message="I should NOT be logged to the database").exists())
        self.assertTrue(logs.filter(message="I should be logged to the database").exists())

    def test_log_counts_by_level(self):
        """
        Test that related JobLogEntry counts are stored for JobResult list summary.
        """
        module = "log_counts_by_level"
        name = "TestLogCountsByLevel"
        job_result = create_job_result_and_run_job(module, name)

        self.assertGreater(job_result.job_log_entries.count(), 0)
        self.assertIsNotNone(job_result.debug_log_count)
        self.assertEqual(job_result.debug_log_count, 0)
        self.assertIsNotNone(job_result.success_log_count)
        self.assertEqual(job_result.success_log_count, 1)
        self.assertIsNotNone(job_result.info_log_count)
        self.assertEqual(job_result.info_log_count, 3)
        self.assertIsNotNone(job_result.warning_log_count)
        self.assertEqual(job_result.warning_log_count, 2)
        self.assertIsNotNone(job_result.error_log_count)
        self.assertEqual(job_result.error_log_count, 3)

    def _capture_task_log_records(self):
        """Attach a handler to the `celery.task` logger (the parent of all Job loggers) and return its records."""
        records = []

        class CaptureHandler(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = CaptureHandler()
        task_logger = logging.getLogger("celery.task")
        task_logger.addHandler(handler)
        self.addCleanup(task_logger.removeHandler, handler)
        return records

    def assert_no_job_log_context(self):
        """Assert that a log record created now (outside any Job) carries no Job log context attributes."""
        record = logging.getLogRecordFactory()("test", logging.INFO, __file__, 0, "outside a job", (), None)
        self.assertFalse(hasattr(record, "job_class_path"))
        self.assertFalse(hasattr(record, "job_result_id"))

    def test_job_log_context_tags_log_records(self):
        """
        Test that log records created while a Job runs carry its class path and JobResult ID, from any logger.
        """
        records = self._capture_task_log_records()

        job_result = create_job_result_and_run_job("pass_job", "TestPassJob")
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)

        by_message = {record.getMessage(): record for record in records}
        expected_messages = [
            # Logged by Nautobot through `job.logger` in _prepare_job(), before before_start() is called.
            next(message for message in by_message if message.startswith("Running job")),
            # Logged by the Job through its module-level `get_task_logger(__name__)` logger, not `self.logger`.
            "Success",
            # Logged by Nautobot in _cleanup_job(), after the Job has returned.
            "Job completed",
        ]
        for message in expected_messages:
            with self.subTest(message=message):
                self.assertEqual(by_message[message].job_class_path, "pass_job.TestPassJob")
                self.assertEqual(by_message[message].job_result_id, str(job_result.id))

        self.assert_no_job_log_context()

    def test_job_log_context_reset_after_job_failure(self):
        """
        Test that a Job raising an exception still tags its log records and doesn't leak its context afterward.
        """
        records = self._capture_task_log_records()

        job_result = create_job_result_and_run_job("fail", "TestFailJob")
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)

        record = next(record for record in records if record.getMessage() == "I'm a test job that fails!")
        self.assertEqual(record.job_class_path, "fail.TestFailJob")
        self.assertEqual(record.job_result_id, str(job_result.id))

        self.assert_no_job_log_context()

    def test_job_log_context_distinguishes_jobs(self):
        """
        Test that consecutive Jobs each tag their own log records with their own class path and JobResult ID.
        """
        records = self._capture_task_log_records()

        pass_result = create_job_result_and_run_job("pass_job", "TestPassJob")
        fail_result = create_job_result_and_run_job("fail", "TestFailJob")

        tagged = {
            (record.job_class_path, record.job_result_id) for record in records if hasattr(record, "job_class_path")
        }
        self.assertEqual(
            tagged,
            {("pass_job.TestPassJob", str(pass_result.id)), ("fail.TestFailJob", str(fail_result.id))},
        )

    def test_object_vars(self):
        """
        Test that Object variable fields behave as expected.
        """
        module = "object_vars"
        name = "TestObjectVars"

        # Prepare the job data
        device_ct = ContentType.objects.get_for_model(Device)
        role = models.Role.objects.create(name="Device Role")
        role.content_types.add(device_ct)
        data = {
            "role": {"name": role.name},
            "roles": [role.pk],
        }
        job_result = create_job_result_and_run_job(module, name, **data)

        info_log = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, grouping="run"
        ).first()

        # Assert stuff
        self.assertJobResultStatus(job_result)
        self.assertEqual(info_log.log_object, "")
        self.assertEqual(info_log.message, f"Role: {role.name}")
        self.assertEqual(job_result.result, "Nice Roles!")

    def test_object_vars_with_model_instances(self):
        """Test that a job runs with a model instance for its ObjectVar and a queryset for its MultiObjectVar."""
        module = "object_vars"
        name = "TestObjectVars"

        device_ct = ContentType.objects.get_for_model(Device)
        role = models.Role.objects.create(name="Device Role")
        role.content_types.add(device_ct)
        job_result = create_job_result_and_run_job(
            module, name, role=role, roles=models.Role.objects.filter(pk=role.pk)
        )

        info_log = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, grouping="run"
        ).first()

        self.assertJobResultStatus(job_result)
        self.assertEqual(info_log.message, f"Role: {role.name}")
        self.assertEqual(job_result.result, "Nice Roles!")

    def test_optional_object_var(self):
        """
        Test that an optional Object variable field behaves as expected.
        """
        module = "object_var_optional"
        name = "TestOptionalObjectVar"
        data = {"location": None}
        job_result = create_job_result_and_run_job(module, name, **data)

        info_log = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_INFO, grouping="run"
        ).first()

        # Assert stuff
        self.assertJobResultStatus(job_result)
        self.assertEqual(info_log.log_object, "")
        self.assertEqual(info_log.message, "The Location if any that the user provided.")
        self.assertEqual(job_result.result, "Nice Location (or not)!")

    def test_required_object_var(self):
        """
        Test that a required Object variable field behaves as expected.
        """
        module = "object_var_required"
        name = "TestRequiredObjectVar"
        data = {"location": None}
        job_result = create_job_result_and_run_job(module, name, **data)

        # Assert stuff
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertIn("location is a required field", job_result.traceback)

    def test_job_latest_result_property(self):
        """
        Job test to see if the latest_result property is indeed returning the most recent job result
        """
        module = "pass_job"
        name = "TestPassJob"
        job_result_1 = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result_1)
        job_result_2 = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result_2)
        _job_class, job_model = get_job_class_and_model(module, name)
        self.assertGreaterEqual(job_model.job_results.count(), 2)
        latest_job_result = job_model.latest_result
        self.assertEqual(job_result_2.date_done, latest_job_result.date_done)

    def test_job_profiling(self):
        module = "profiling"
        name = "TestProfilingJob"

        job_result = create_job_result_and_run_job(module, name, profile=True)

        self.assertJobResultStatus(job_result)

        # Profiling data is available as a downloadable FileProxy linked to the JobResult
        job_result.refresh_from_db()
        self.assertEqual(job_result.files.count(), 1)
        file_proxy = job_result.files.first()
        self.assertEqual(file_proxy.name, f"nautobot-jobresult-{job_result.id}.pstats")
        self.assertGreater(len(file_proxy.file.read()), 0)

    def test_job_singleton(self):
        module = "singleton"
        name = "TestSingletonJob"

        job_class, _ = get_job_class_and_model(module, name, "local")
        self.assertTrue(job_class.is_singleton)
        cache.set(job_class.singleton_cache_key, 1)
        try:
            failed_job_result = create_job_result_and_run_job(module, name)

            self.assertEqual(
                failed_job_result.status,
                JobResultStatusChoices.STATUS_FAILURE,
                msg="Duplicate singleton job didn't error.",
            )
        finally:
            # Clean up after ourselves
            cache.delete(job_class.singleton_cache_key)

    def test_job_ignore_singleton(self):
        module = "singleton"
        name = "TestSingletonJob"

        job_class, _ = get_job_class_and_model(module, name, "local")
        self.assertTrue(job_class.is_singleton)
        cache.set(job_class.singleton_cache_key, 1)
        try:
            passed_job_result = create_job_result_and_run_job(
                module, name, celery_kwargs={"nautobot_job_ignore_singleton_lock": True}
            )

            self.assertEqual(
                passed_job_result.status,
                JobResultStatusChoices.STATUS_SUCCESS,
                msg="Duplicate singleton job didn't succeed with nautobot_job_ignore_singleton_lock=True.",
            )
            # Singleton cache key should be cleared when the job completes
            self.assertIsNone(cache.get(job_class.singleton_cache_key, None))
        finally:
            # Clean up after ourselves, just in case
            cache.delete(job_class.singleton_cache_key)

    @mock.patch("nautobot.extras.context_managers.enqueue_webhooks")
    def test_job_fires_webhooks(self, mock_enqueue_webhooks):
        module = "atomic_transaction"
        name = "TestAtomicDecorator"

        status_ct = ContentType.objects.get_for_model(models.Status)
        webhook = models.Webhook.objects.create(name="Test Webhook", type_create=True, payload_url="http://localhost/")
        webhook.content_types.set([status_ct])

        job_result = create_job_result_and_run_job(module, name)
        self.assertJobResultStatus(job_result)

        mock_enqueue_webhooks.assert_called_once()


class JobFileUploadTest(TransactionTestCase):
    """Test a job that uploads/deletes files."""

    databases = ("default", "job_logs")

    def setUp(self):
        super().setUp()

        self.file_contents = b"I am content.\n"
        self.test_file = SimpleUploadedFile(name="test_file.txt", content=self.file_contents)

        # Initialize fake request that will be required to execute Webhooks (in jobs.)
        self.request = RequestFactory().request(SERVER_NAME="WebRequestContext")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

    def test_run_job_pass(self):
        """Test that file upload succeeds; job SUCCEEDS; and files are deleted."""
        module = "file_upload_pass"
        name = "TestFileUploadPass"
        job_class, _job_model = get_job_class_and_model(module, name)

        # Serialize the file to FileProxy
        data = {"file": self.test_file}
        form = job_class.as_form(files=data)
        self.assertTrue(form.is_valid())
        serialized_data = job_class.serialize_data(form.cleaned_data)

        # Assert that the file was serialized to a FileProxy
        self.assertTrue(isinstance(serialized_data["file"], uuid.UUID))
        self.assertEqual(serialized_data["file"], models.FileProxy.objects.latest().pk)
        self.assertEqual(models.FileProxy.objects.count(), 1)

        # Run the job
        job_result = create_job_result_and_run_job(module, name, **serialized_data)

        warning_log = models.JobLogEntry.objects.filter(
            job_result=job_result, log_level=LogLevelChoices.LOG_WARNING, grouping="run"
        ).first()

        # Assert that file contents were correctly read
        self.assertEqual(warning_log.message, f"File contents: {self.file_contents}")  # "File contents: ..."

        # Assert that FileProxy was cleaned up
        self.assertEqual(models.FileProxy.objects.count(), 0)

    def test_run_job_fail(self):
        """Test that file upload succeeds; job FAILS; files deleted."""
        module = "file_upload_fail"
        name = "TestFileUploadFail"
        job_class, _job_model = get_job_class_and_model(module, name)

        # Serialize the file to FileProxy
        data = {"file": self.test_file}
        form = job_class.as_form(files=data)
        self.assertTrue(form.is_valid())
        serialized_data = job_class.serialize_data(form.cleaned_data)

        # Assert that the file was serialized to a FileProxy
        self.assertTrue(isinstance(serialized_data["file"], uuid.UUID))
        self.assertEqual(serialized_data["file"], models.FileProxy.objects.latest().pk)
        self.assertEqual(models.FileProxy.objects.count(), 1)

        # Run the job
        job_result = create_job_result_and_run_job(module, name, **serialized_data)
        self.assertIsNotNone(job_result.traceback)
        # TODO(jathan): If there are more use-cases for asserting class comparison for errors raised
        # by Jobs, factor this into a test case method.
        self.assertIn(job_class.exception.__name__, job_result.traceback)

        # Assert that file contents were correctly read
        self.assertEqual(
            models.JobLogEntry.objects.filter(
                job_result=job_result, log_level=LogLevelChoices.LOG_WARNING, grouping="run"
            )
            .first()
            .message,
            f"File contents: {self.file_contents}",
        )

        # Assert that FileProxy was cleaned up
        self.assertEqual(models.FileProxy.objects.count(), 0)


class JobFileOutputTest(TransactionTestCase):
    """Test a job that outputs files."""

    databases = ("default", "job_logs")

    def test_output_file_to_database(self):
        module = "file_output"
        name = "FileOutputJob"
        data = {"lines": 3}
        with tempfile.TemporaryDirectory(dir=settings.MEDIA_ROOT) as tempdir, override_settings(MEDIA_ROOT=tempdir):
            job_result = create_job_result_and_run_job(module, name, **data)

            self.assertJobResultStatus(job_result)
            # JobResult should have one attached file
            self.assertEqual(1, job_result.files.count())
            self.assertEqual(job_result.files.first().name, "output.txt")
            self.assertEqual(job_result.files.first().file.read().decode("utf-8"), "Hello World!\n" * 3)
            # File shouldn't exist on filesystem
            self.assertFalse(Path(settings.MEDIA_ROOT, "files", "output.txt").exists())
            self.assertFalse(Path(settings.MEDIA_ROOT, "files", f"{job_result.files.first().pk}-output.txt").exists())
            # File should exist in DB
            # `filename` value is weird, see https://github.com/victor-o-silva/db_file_storage/issues/22
            models.FileAttachment.objects.get(filename="extras.FileAttachment/bytes/filename/mimetype/output.txt")

            # Make sure cleanup is successful
            job_result.delete()
            with self.assertRaises(models.FileProxy.DoesNotExist):
                models.FileProxy.objects.get(name="output.txt")
            with self.assertRaises(models.FileAttachment.DoesNotExist):
                models.FileAttachment.objects.get(filename="extras.FileAttachment/bytes/filename/mimetype/output.txt")

    def test_output_file_from_file_object(self):
        """`create_file()` accepts a file object, read from its start, and enforces the size limit on it."""
        data = {"lines": 3, "use_file_object": True}
        job_result = create_job_result_and_run_job("file_output", "FileOutputJob", **data)
        self.assertJobResultStatus(job_result)
        self.assertEqual(1, job_result.files.count())
        self.assertEqual(job_result.files.first().file.read().decode("utf-8"), "Hello World!\n" * 3)

        with override_config(JOB_CREATE_FILE_MAX_SIZE=len("Hello world!\n" * 3) - 1):
            job_result = create_job_result_and_run_job("file_output", "FileOutputJob", **data)
            self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
            self.assertIn("ValueError", job_result.traceback)
            self.assertEqual(0, job_result.files.count())

    # It would be great to also test the output-to-filesystem case when using FileSystemStorage; unfortunately with
    # FileField(storage=callable), the callable gets evaluated only at declaration time, not at usage/runtime,
    # so override_settings(STORAGES["nautobotjobfiles"]["BACKEND"]) doesn't work the way you'd hope it would.

    def test_output_file_too_large(self):
        module = "file_output"
        name = "FileOutputJob"
        data = {"lines": 1}

        # Exactly JOB_CREATE_FILE_MAX_SIZE bytes should be okay:
        with override_config(JOB_CREATE_FILE_MAX_SIZE=len("Hello world!\n")):
            job_result = create_job_result_and_run_job(module, name, **data)
            self.assertJobResultStatus(job_result)
            self.assertEqual(1, job_result.files.count())
            self.assertEqual(job_result.files.first().name, "output.txt")
            self.assertEqual(job_result.files.first().file.read().decode("utf-8"), "Hello World!\n")

        # Even one byte over is too much:
        with override_config(JOB_CREATE_FILE_MAX_SIZE=len("Hello world!\n") - 1):
            job_result = create_job_result_and_run_job(module, name, **data)
            self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
            self.assertIn("ValueError", job_result.traceback)
            self.assertEqual(0, job_result.files.count())

        # settings takes precedence over constance config
        with override_config(JOB_CREATE_FILE_MAX_SIZE=10 << 20):
            with override_settings(JOB_CREATE_FILE_MAX_SIZE=len("Hello world!\n") - 1):
                job_result = create_job_result_and_run_job(module, name, **data)
                self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
                self.assertIn("ValueError", job_result.traceback)
                self.assertEqual(0, job_result.files.count())


class RunJobManagementCommandTest(TransactionTestCase):
    """Test cases for the `nautobot-server runjob` management command."""

    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def run_command(self, *args):
        out = StringIO()
        err = StringIO()
        call_command("runjob", *args, stdout=out, stderr=err, data={})

        return (out.getvalue(), err.getvalue())

    def test_runjob_nochange_successful(self):
        """Basic success-path test for Jobs that don't modify the Nautobot database."""
        module = "pass_job"
        name = "TestPassJob"
        _job_class, job_model = get_job_class_and_model(module, name)

        out, err = self.run_command("--local", "--no-color", "--username", self.user.username, job_model.class_path)
        self.assertIn(f"Running {job_model.class_path}...", out)
        self.assertIn("run: 0 debug, 1 info, 0 success, 0 warning, 0 failure, 0 error, 0 critical", out)
        self.assertIn("info: Success", out)
        self.assertIn(f"{job_model.class_path}: SUCCESS", out)
        self.assertEqual("", err)

    def test_runjob_wrong_username(self):
        """A job when run with a nonexistent username, is rejected."""
        module = "modify_db"
        name = "TestModifyDB"
        _job_class, job_model = get_job_class_and_model(module, name)
        with self.assertRaises(CommandError):
            self.run_command("--username", "nosuchuser", job_model.class_path)

    def test_runjob_db_change(self):
        """A job that changes the DB, successfully updates the DB."""
        module = "modify_db"
        name = "TestModifyDB"
        _job_class, job_model = get_job_class_and_model(module, name)

        out, err = self.run_command("--local", "--no-color", "--username", self.user.username, job_model.class_path)
        self.assertIn(f"Running {job_model.class_path}...", out)
        # Changed job to actually log data. Can't display empty results if no logs were created.
        self.assertIn("run: 0 debug, 1 info, 0 success, 0 warning, 0 failure, 0 error, 0 critical", out)
        self.assertIn(f"{job_model.class_path}: SUCCESS", out)
        self.assertEqual("", err)

        success_log = models.JobLogEntry.objects.filter(
            log_level=LogLevelChoices.LOG_INFO, message="Status created successfully."
        )
        self.assertTrue(success_log.exists())
        self.assertEqual(success_log.count(), 1)

        status = models.Status.objects.get(name="Test Status")
        self.assertEqual(status.name, "Test Status")

    @mock.patch("nautobot.extras.models.JobResult.enqueue_job")
    def test_runjob_enqueue_called(self, mock_enqueue):
        """Ensure enqueue_job is called with correct arguments when --local is NOT used."""
        module = "pass_job"
        name = "TestPassJob"
        _job_class, job_model = get_job_class_and_model(module, name)

        job_result = models.JobResult.objects.create(
            name=job_model.name,
            job_model=job_model,
            user=self.user,
            status=JobResultStatusChoices.STATUS_SUCCESS,
        )

        mock_enqueue.return_value = job_result

        self.run_command(
            "--no-color",
            "--username",
            self.user.username,
            job_model.class_path,
        )

        mock_enqueue.assert_called_once_with(
            job_model,
            self.user,
            profile=False,
            job_kwargs={},  # because default "--data" = "{}"
        )


class JobLocationCustomFieldTest(TransactionTestCase):
    """Test a job that creates a location and a custom field."""

    databases = ("default", "job_logs")

    def setUp(self):
        super().setUp()

        self.request = RequestFactory().request(SERVER_NAME="WebRequestContext")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

    def test_run(self):
        module = "location_with_custom_field"
        name = "TestCreateLocationWithCustomField"
        job_result = create_job_result_and_run_job(module, name)
        job_result.refresh_from_db()

        self.assertJobResultStatus(job_result)

        # Test location with a value for custom_field
        location_1 = Location.objects.filter(name="Test Location One")
        self.assertEqual(location_1.count(), 1)
        location_1 = location_1.first()
        self.assertEqual(models.CustomField.objects.filter(label="cf1").count(), 1)
        self.assertIn("cf1", location_1.cf)
        self.assertEqual(location_1.cf["cf1"], "some-value")

        # Test location with default value for custom field
        location_2 = Location.objects.filter(name="Test Location Two")
        self.assertEqual(location_2.count(), 1)
        location_2 = location_2.first()
        self.assertIn("cf1", location_2.cf)
        self.assertEqual(location_2.cf["cf1"], "-")


class JobButtonReceiverTest(TestCase):
    """
    Test job button receiver features that don't require a transaction test case.
    """

    def test_form_field(self):
        module = "job_button_receiver"
        name = "TestJobButtonReceiverSimple"
        job_class, _job_model = get_job_class_and_model(module, name)
        form = job_class.as_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["object_pk", "object_model_name"])

    def test_execution_form_field(self):
        module = "job_button_receiver"
        name = "TestJobButtonReceiverSimple"
        job_class, _ = get_job_class_and_model(module, name)
        execution_form = job_class.as_execution_form()
        self.assertSequenceEqual(list(execution_form.fields.keys()), ["_profile", "_console_log", "_job_queue"])

    def test_hidden(self):
        module = "job_button_receiver"
        name = "TestJobButtonReceiverSimple"
        _job_class, job_model = get_job_class_and_model(module, name)
        self.assertFalse(job_model.hidden)

    def test_is_job_button(self):
        with self.subTest(expected=False):
            module = "pass_job"
            name = "TestPassJob"
            _job_class, job_model = get_job_class_and_model(module, name)
            self.assertFalse(job_model.is_job_button_receiver)

        with self.subTest(expected=True):
            module = "job_button_receiver"
            name = "TestJobButtonReceiverSimple"
            _job_class, job_model = get_job_class_and_model(module, name)
            self.assertTrue(job_model.is_job_button_receiver)


class JobObjectVarPermissionTest(TestCase):
    """Object variables accept only objects that the user submitting the job may view."""

    def setUp(self):
        super().setUp()
        self.job_class, _ = get_job_class_and_model("object_vars", "TestObjectVars")
        self.visible_role = models.Role.objects.create(name="Visible Role")
        self.hidden_role = models.Role.objects.create(name="Hidden Role")
        self.add_permissions("extras.view_role", constraints={"name": "Visible Role"})
        self.user = User.objects.get(pk=self.user.pk)  # Discard the permission cache

    def test_viewable_objects_are_accepted(self):
        for role in (self.visible_role.pk, {"name": "Visible Role"}):
            with self.subTest(role=role):
                data = self.job_class.validate_data({"role": role, "roles": [self.visible_role.pk]}, user=self.user)
                self.assertEqual(data["role"], self.visible_role)
                self.assertQuerySetEqual(data["roles"], [self.visible_role])

    def test_unviewable_object_is_reported_as_nonexistent(self):
        def error_for(role_pk):
            with self.assertRaises(ValidationError) as context:
                self.job_class.validate_data({"role": role_pk, "roles": [self.visible_role.pk]}, user=self.user)
            return str(context.exception).replace(str(role_pk), "X")

        self.assertEqual(error_for(self.hidden_role.pk), error_for(uuid.uuid4()))
        with self.assertRaises(ValidationError):
            self.job_class.validate_data(
                {"role": {"name": "Hidden Role"}, "roles": [self.visible_role.pk]}, user=self.user
            )

    def test_unviewable_objects_are_refused(self):
        with self.assertRaises(ValidationError):
            self.job_class.validate_data(
                {"role": self.visible_role.pk, "roles": [self.visible_role.pk, self.hidden_role.pk]}, user=self.user
            )

    def test_form_offers_only_viewable_objects(self):
        """As the Job form is restricted by the views that render it."""
        form = self.job_class.as_form()
        restrict_form_fields(form, self.user)
        test_roles = [self.visible_role.pk, self.hidden_role.pk]
        for field_name in ("role", "roles"):
            with self.subTest(field_name=field_name):
                queryset = form.fields[field_name].queryset.filter(pk__in=test_roles)
                self.assertQuerySetEqual(queryset, [self.visible_role])

    def test_no_user_is_unrestricted(self):
        """Without a user, as when a queued job runs, objects are resolved as they were validated on submission."""
        data = self.job_class.deserialize_data({"role": self.hidden_role.pk, "roles": [self.hidden_role.pk]})
        self.assertEqual(data["role"], self.hidden_role)

    def test_unviewable_objects_are_reported_as_nonexistent(self):
        def error_for(role_pk):
            with self.assertRaises(ValidationError) as context:
                self.job_class.deserialize_data(
                    {"role": self.visible_role.pk, "roles": [self.visible_role.pk, role_pk]}, user=self.user
                )
            return str(context.exception).replace(str(role_pk), "X")

        self.assertEqual(error_for(self.hidden_role.pk), error_for(uuid.uuid4()))

    def test_repeated_and_differently_typed_pks(self):
        """The same object, given more than once or as both a string and a UUID, is still only one object."""
        data = self.job_class.deserialize_data(
            {"role": self.visible_role.pk, "roles": [self.visible_role.pk, str(self.visible_role.pk)]}, user=self.user
        )
        self.assertQuerySetEqual(data["roles"], [self.visible_role])

    def test_lookup_through_unviewable_related_object(self):
        """An object given by its attributes may only be matched through related objects that the user may view."""
        job_class, _ = get_job_class_and_model("object_var_required", "TestRequiredObjectVar")
        location_type = LocationType.objects.create(name="Object Var Location Type")
        tenant = Tenant.objects.create(name="Hidden Tenant", description="Hidden description")
        location = Location.objects.create(
            name="Object Var Location",
            location_type=location_type,
            status=models.Status.objects.get_for_model(Location).first(),
            tenant=tenant,
        )
        self.add_permissions("dcim.view_location")
        user = User.objects.get(pk=self.user.pk)  # Discard the permission cache
        lookup = {"location": {"name": location.name, "tenant__description": "Hidden description"}}
        with self.assertRaises(ValidationError):
            job_class.deserialize_data(lookup, user=user)

        self.add_permissions("tenancy.view_tenant")
        user = User.objects.get(pk=self.user.pk)  # Discard the permission cache
        self.assertEqual(job_class.deserialize_data(lookup, user=user)["location"], location)


class JobButtonReceiverTransactionTest(TransactionTestCase):
    """
    Test job button receiver features that require a transaction test case.
    """

    def setUp(self):
        super().setUp()

        # Initialize fake request that will be required to run jobs
        self.request = RequestFactory().request(SERVER_NAME="WebRequestContext")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

        self.location_type = LocationType.objects.create(name="Test Root Type 2")
        status = models.Status.objects.get_for_model(Location).first()
        self.location = Location.objects.create(
            name="Test Job Button Location 1", location_type=self.location_type, status=status
        )
        content_type = ContentType.objects.get_for_model(Location)
        self.data = {
            "object_pk": self.location.pk,
            "object_model_name": f"{content_type.app_label}.{content_type.model}",
        }

    def add_job_button(self, name, model, enabled=True):
        """Add a button for the job button receiver `name` to objects of `model`."""
        _job_class, job_model = get_job_class_and_model("job_button_receiver", name)
        job_button = models.JobButton.objects.create(name=f"{name} Button", text="Run", job=job_model, enabled=enabled)
        job_button.content_types.add(ContentType.objects.get_for_model(model))

    def test_missing_receive_job_button_method(self):
        module = "job_button_receiver"
        name = "TestJobButtonReceiverFail"
        self.add_job_button(name, Location)
        job_result = create_job_result_and_run_job(module, name, **self.data)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)

    def test_receive_job_button(self):
        self.add_job_button("TestJobButtonReceiverSimple", Location)
        job_result = create_job_result_and_run_job("job_button_receiver", "TestJobButtonReceiverSimple", **self.data)
        self.assertJobResultStatus(job_result)

    def test_object_of_a_type_no_button_applies_to(self):
        """The object must be of a type that one of the job's buttons applies to, as its inputs may be crafted."""
        self.add_job_button("TestJobButtonReceiverSimple", Device)
        job_result = create_job_result_and_run_job("job_button_receiver", "TestJobButtonReceiverSimple", **self.data)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result,
                log_level=LogLevelChoices.LOG_ERROR,
                message="No enabled job button for this job applies to dcim.location objects",
            ).exists()
        )

    def test_disabled_button_does_not_apply(self):
        """A disabled button isn't offered in the UI, so it doesn't permit the job to act on objects of its type."""
        self.add_job_button("TestJobButtonReceiverSimple", Location, enabled=False)
        job_result = create_job_result_and_run_job("job_button_receiver", "TestJobButtonReceiverSimple", **self.data)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result,
                log_level=LogLevelChoices.LOG_ERROR,
                message="No enabled job button for this job applies to dcim.location objects",
            ).exists()
        )

    def test_unviewable_object_is_reported_as_nonexistent(self):
        """The object must be one the user running the job may view, and is otherwise reported as not found."""
        self.add_job_button("TestJobButtonReceiverSimple", Location)
        user = User.objects.create(username="job-button-user")

        def error_for(object_pk):
            job_result = create_job_result_and_run_job(
                "job_button_receiver",
                "TestJobButtonReceiverSimple",
                username=user.username,
                **{**self.data, "object_pk": object_pk},
            )
            self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)
            error_log = JobLogEntry.objects.get(job_result=job_result, log_level=LogLevelChoices.LOG_ERROR)
            return error_log.message.replace(str(object_pk), "X")

        nonexistent_error = error_for(uuid.uuid4())
        self.assertEqual(error_for(self.location.pk), nonexistent_error)
        self.assertEqual(error_for("not-a-uuid"), nonexistent_error)


class JobHookReceiverTest(TestCase):
    """
    Test job hook receiver features that don't require a transaction test case.
    """

    def test_form_field(self):
        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        job_class, _job_model = get_job_class_and_model(module, name)
        form = job_class.as_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["object_change"])

    def test_execution_form_field(self):
        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        job_class, _ = get_job_class_and_model(module, name)
        form = job_class.as_execution_form()
        self.assertSequenceEqual(list(form.fields.keys()), ["_profile", "_console_log", "_job_queue"])

    def test_hidden(self):
        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        _job_class, job_model = get_job_class_and_model(module, name)
        self.assertFalse(job_model.hidden)

    def test_is_job_hook(self):
        with self.subTest(expected=False):
            module = "pass_job"
            name = "TestPassJob"
            _job_class, job_model = get_job_class_and_model(module, name)
            self.assertFalse(job_model.is_job_hook_receiver)

        with self.subTest(expected=True):
            module = "job_hook_receiver"
            name = "TestJobHookReceiverLog"
            _job_class, job_model = get_job_class_and_model(module, name)
            self.assertTrue(job_model.is_job_hook_receiver)


class JobHookReceiverTransactionTest(TransactionTestCase):
    """
    Test job hook receiver features that require a transaction test case.
    """

    def setUp(self):
        super().setUp()

        # Initialize fake request that will be required to run jobs
        self.request = RequestFactory().request(SERVER_NAME="WebRequestContext")
        self.request.id = uuid.uuid4()
        self.request.user = self.user

        # generate an ObjectChange by creating a new location
        with web_request_context(self.user):
            location_type = LocationType.objects.create(name="Test Root Type 1")
            status = models.Status.objects.get_for_model(Location).first()
            location = Location(name="Test Location 1", location_type=location_type, status=status)
            location.save()
        location.refresh_from_db()
        oc = get_changes_for_model(location).first()
        self.data = {"object_change": oc.id}

    def test_object_change_context(self):
        module = "job_hook_receiver"
        name = "TestJobHookReceiverChange"
        job_result = create_job_result_and_run_job(module, name, **self.data)
        test_location = Location.objects.get(name="test_jhr")
        oc = get_changes_for_model(test_location).first()
        self.assertEqual(oc.change_context, ObjectChangeEventContextChoices.CONTEXT_JOB_HOOK)
        self.assertIsNotNone(job_result.user)
        self.assertEqual(oc.user_id, job_result.user.pk)

    def test_missing_receive_job_hook_method(self):
        module = "job_hook_receiver"
        name = "TestJobHookReceiverFail"
        job_result = create_job_result_and_run_job(module, name, **self.data)
        self.assertJobResultStatus(job_result, JobResultStatusChoices.STATUS_FAILURE)


class JobHookTest(TestCase):
    """
    Test job hook features that don't require a transaction test case.
    """

    def setUp(self):
        super().setUp()

        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        self.job_class, self.job_model = get_job_class_and_model(module, name)
        job_hook = models.JobHook(
            name="JobHookTest",
            type_create=True,
            job=self.job_model,
        )
        obj_type = ContentType.objects.get_for_model(Location)
        self.location_type = LocationType.objects.create(name="Test Root Type 2")
        job_hook.save()
        job_hook.content_types.set([obj_type])

    @mock.patch.object(models.JobResult, "enqueue_job")
    def test_enqueue_job_hook_skipped(self, mock_enqueue_job):
        change_context = JobHookChangeContext(user=self.user)
        status = models.Status.objects.get_for_model(Location).first()
        with change_logging(change_context):
            Location.objects.create(name="Test Job Hook Location 2", location_type=self.location_type, status=status)

        self.assertFalse(mock_enqueue_job.called)

    def _condition_job_hook(self, conditions):
        """Put `conditions` on the job hook `setUp` created."""
        job_hook = models.JobHook.objects.get(name="JobHookTest")
        job_hook.conditions = conditions
        job_hook.save()

    def _create_location(self, name):
        status = models.Status.objects.get_for_model(Location).first()
        with web_request_context(user=self.user):
            Location.objects.create(name=name, location_type=self.location_type, status=status)

    @mock.patch.object(models.JobResult, "enqueue_job")
    def test_enqueue_job_hook_enqueues_when_the_conditions_pass(self, mock_enqueue_job):
        self.add_permissions("extras.run_job")
        self._condition_job_hook([{"type": "expression", "source": "data.name == 'Conditioned Location'"}])

        self._create_location("Conditioned Location")

        mock_enqueue_job.assert_called_once()

    @mock.patch.object(models.JobResult, "enqueue_job")
    def test_enqueue_job_hook_stays_quiet_when_the_conditions_do_not_pass(self, mock_enqueue_job):
        self.add_permissions("extras.run_job")
        self._condition_job_hook([{"type": "expression", "source": "data.name == 'somewhere else'"}])

        self._create_location("Conditioned Location")

        mock_enqueue_job.assert_not_called()

    @mock.patch.object(models.JobResult, "enqueue_job")
    def test_conditions_are_checked_when_no_gate_is_given(self, mock_enqueue_job):
        self.add_permissions("extras.run_job")
        self._create_location("Conditioned Location")
        change = get_changes_for_model(Location).first()

        self._condition_job_hook([{"type": "expression", "source": "data.name == 'Conditioned Location'"}])
        mock_enqueue_job.reset_mock()
        enqueue_job_hooks(change, may_reload_jobs=False)
        mock_enqueue_job.assert_called_once()

        self._condition_job_hook([{"type": "expression", "source": "data.name == 'elsewhere'"}])
        mock_enqueue_job.reset_mock()
        enqueue_job_hooks(change, may_reload_jobs=False)
        mock_enqueue_job.assert_not_called()

    @mock.patch("nautobot.extras.jobs.get_jobs")
    def test_job_code_is_not_reloaded_when_no_conditions_pass(self, mock_get_jobs):
        """A reload reads every job module on disk, and nothing here is about to be run."""
        self.add_permissions("extras.run_job")
        self._condition_job_hook([{"type": "expression", "source": "data.name == 'somewhere else'"}])

        self._create_location("Conditioned Location")

        mock_get_jobs.assert_not_called()


class JobHookTransactionTest(TransactionTestCase):  # TODO: BaseModelTestCase mixin?
    """
    Test job hook features that require a transaction test case.
    """

    def setUp(self):
        super().setUp()
        # Because of TransactionTestCase, and its clearing and repopulation of the database between tests,
        # the `change_logged_models_queryset` cache of ContentTypes becomes invalid.
        # We need to explicitly clear it here to have tests pass.
        # This is not a problem during normal operation of Nautobot because content-types don't normally get deleted
        # and recreated while Nautobot is running.
        cache.delete("nautobot.extras.utils.change_logged_models_queryset")

        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        self.job_class, self.job_model = get_job_class_and_model(module, name)
        self.assertIsNotNone(self.job_class)
        self.assertIsNotNone(self.job_model)
        self.job_hook = models.JobHook(
            name="JobHookTest",
            type_create=True,
            type_update=True,
            job=self.job_model,
        )
        obj_type = ContentType.objects.get_for_model(Location)
        self.location_type = LocationType.objects.create(name="Test Root Type 2")
        self.job_hook.save()
        self.job_hook.content_types.set([obj_type])

    def test_job_hook_dispatch_requires_run_permission(self):
        """Job Hook can't run job for user without run permission."""

        self.job_model.enabled = True
        self.job_model.save()

        self.assertFalse(self.user.has_perm("extras.run_job"))
        self.assertFalse(Job.objects.restrict(self.user, "run").filter(pk=self.job_model.pk).exists())

        # edit matching object doesn't run a job, because permission is missing
        with self.assertLogs("nautobot.extras.jobs", level="WARNING") as logs:
            with web_request_context(user=self.user):
                status = models.Status.objects.get_for_model(Location).first()
                Location.objects.create(
                    name="Test Run-Gap Location",
                    location_type=self.location_type,
                    status=status,
                )

        ran = models.JobResult.objects.filter(job_model=self.job_model).exists()
        self.assertFalse(ran, "security: Job Hook was run for user without run permissions")
        self.assertTrue(
            any(
                f"JobHook {self.job_hook} did not run: user {self.user} lacks permission to run Job {self.job_model}"
                in message
                for message in logs.output
            )
        )

    def test_enqueue_job_hook(self):
        self.add_permissions("extras.run_job")
        with web_request_context(user=self.user):
            status = models.Status.objects.get_for_model(Location).first()
            Location.objects.create(name="Test Job Hook Location 1", location_type=self.location_type, status=status)
        job_result = models.JobResult.objects.filter(job_model=self.job_model).first()
        self.assertIsNotNone(job_result)
        expected_log_messages = [
            ("info", "Running job (source version: unknown)"),
            ("info", f"change: DCIM | location Test Job Hook Location 1 created by {self.user.username}"),
            ("info", "action: create"),
            ("info", f"jobresult.user: {self.user.username}"),
            ("info", "Test Job Hook Location 1"),
            ("success", "Job completed"),
        ]
        log_messages = models.JobLogEntry.objects.filter(job_result=job_result).values_list("log_level", "message")
        self.assertSequenceEqual(log_messages, expected_log_messages)

    def test_enqueue_job_hook_m2m(self):
        """
        Ensure that a change that's only M2M still triggers a JobHook.

        https://github.com/nautobot/nautobot/issues/4327
        """
        status = models.Status.objects.get_for_model(Location).first()
        loc = Location.objects.create(name="Test Job Hook Location 1", location_type=self.location_type, status=status)
        models.ObjectChange.objects.all().delete()
        tag_instance = models.Tag.objects.create(name="A Test Tag")
        tag_instance.content_types.add(ContentType.objects.get_for_model(Location))
        self.add_permissions("extras.run_job")
        with web_request_context(user=self.user):
            loc.tags.add(tag_instance)
        job_result = models.JobResult.objects.filter(job_model=self.job_model).first()
        self.assertIsNotNone(job_result)
        expected_log_messages = [
            ("info", "Running job (source version: unknown)"),
            ("info", f"change: DCIM | location Test Job Hook Location 1 updated by {self.user.username}"),
            ("info", "action: update"),
            ("info", f"jobresult.user: {self.user.username}"),
            ("info", "Test Job Hook Location 1"),
            ("success", "Job completed"),
        ]
        log_messages = models.JobLogEntry.objects.filter(job_result=job_result).values_list("log_level", "message")
        self.assertSequenceEqual(log_messages, expected_log_messages)

    def test_job_hook_object_level_run_permission_mismatch_does_not_run(self):
        """Object-level run permission that does NOT cover this Job must not let the hook fire."""
        self.job_model.enabled = True
        self.job_model.save()

        obj_perm = ObjectPermission(
            name="Run only pass_job",
            actions=["run"],
            constraints={"module_name": "pass_job"},
        )
        obj_perm.save()
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))
        obj_perm.users.add(self.user)

        self.assertTrue(self.user.has_perm("extras.run_job"))
        self.assertFalse(Job.objects.restrict(self.user, "run").filter(pk=self.job_model.pk).exists())

        with web_request_context(user=self.user):
            status = models.Status.objects.get_for_model(Location).first()
            Location.objects.create(
                name="Test Object-Level Mismatch Location",
                location_type=self.location_type,
                status=status,
            )

        ran = models.JobResult.objects.filter(job_model=self.job_model).exists()
        self.assertFalse(
            ran,
            "security: Job Hook ran despite object-level run permission excluding this Job",
        )

    def test_job_hook_object_level_run_permission_match_runs(self):
        """Object-level run permission that DOES cover this Job lets the hook fire normally."""
        self.job_model.enabled = True
        self.job_model.save()

        obj_perm = ObjectPermission(
            name="Run job_hook_receiver jobs",
            actions=["run"],
            constraints={"module_name": "job_hook_receiver"},
        )
        obj_perm.save()
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))
        obj_perm.users.add(self.user)

        self.assertTrue(Job.objects.restrict(self.user, "run").filter(pk=self.job_model.pk).exists())

        with web_request_context(user=self.user):
            status = models.Status.objects.get_for_model(Location).first()
            Location.objects.create(
                name="Test Object-Level Match Location",
                location_type=self.location_type,
                status=status,
            )

        job_result = models.JobResult.objects.filter(job_model=self.job_model).first()
        self.assertIsNotNone(
            job_result,
            "Job Hook should run when object-level run permission covers this Job",
        )
        self.assertEqual(job_result.user_id, self.user.pk)


class RemoveScheduledJobManagementCommandTestCase(TestCase):
    def test_remove_stale_scheduled_jobs(self):
        for i in range(1, 7):
            models.ScheduledJob.objects.create(
                name=f"test{i}",
                task="pass_job.TestPassJob",
                interval=JobExecutionType.TYPE_FUTURE,
                user=self.user,
                start_time=timezone.now() - datetime.timedelta(days=i * 30),
                one_off=i % 2 == 0,  # True / False
            )

        models.ScheduledJob.objects.create(
            name="test7",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_DAILY,
            user=self.user,
            start_time=timezone.now() - datetime.timedelta(days=180),
        )

        out = StringIO()
        call_command("remove_stale_scheduled_jobs", 32, stdout=out)
        self.assertEqual(models.ScheduledJob.objects.count(), 2)
        self.assertIn("Stale scheduled jobs deleted successfully", out.getvalue())
        self.assertTrue(models.ScheduledJob.objects.filter(name="test7").exists())
        self.assertTrue(models.ScheduledJob.objects.filter(name="test1").exists())
        for i in range(2, 7):
            self.assertFalse(models.ScheduledJob.objects.filter(name=f"test{i}").exists())


class ScheduledJobIntervalTestCase(TestCase):
    """Test scheduled job intervals"""

    # cron schedule day_of_week starts on Sunday (Sunday = 0)
    cron_days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    # datetime weekday starts on Monday (Sunday = 6)
    datetime_days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    def test_weekly_interval(self):
        start_time = timezone.now() + datetime.timedelta(days=6)
        scheduled_job = models.ScheduledJob.objects.create(
            name="weekly_interval",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_WEEKLY,
            user=self.user,
            start_time=start_time,
        )

        requested_weekday = self.datetime_days[start_time.weekday()]
        schedule_day_of_week = next(iter(scheduled_job.schedule.day_of_week))
        scheduled_job_weekday = self.cron_days[schedule_day_of_week]
        self.assertEqual(scheduled_job_weekday, requested_weekday)


class JobResultEnqueueJobCase(TransactionTestCase):
    """Test JobResult.enqueue_job behavior"""

    def setUp(self):
        super().setUp()
        self.job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")

    @mock.patch("nautobot.extras.models.jobs.run_kubernetes_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_console_log_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_job")
    def test_console_log_true_uses_console_log_task(
        self,
        mock_run_job,
        mock_console_log_task,
        mock_kubernetes_job,
    ):
        job_kwargs = {"foo": "bar"}
        job_result = JobResult.enqueue_job(
            job_model=self.job_model,
            user=self.user,
            synchronous=False,
            console_log=True,
            **job_kwargs,
        )

        mock_kubernetes_job.assert_not_called()
        mock_console_log_task.apply_async.assert_called_once()
        mock_run_job.apply_async.assert_not_called()

        job_result.refresh_from_db()
        self.assertEqual(job_result.celery_kwargs.get("nautobot_job_console_log"), True)

    @mock.patch("nautobot.extras.models.jobs.run_kubernetes_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_console_log_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_job")
    def test_console_log_false_uses_run_job_task(self, mock_run_job, mock_console_log_task, mock_kubernetes_job):
        job_kwargs = {"foo": "bar"}

        job_result = JobResult.enqueue_job(
            job_model=self.job_model,
            user=self.user,
            synchronous=False,
            console_log=False,
            **job_kwargs,
        )

        mock_kubernetes_job.assert_not_called()
        mock_console_log_task.apply_async.assert_not_called()
        mock_run_job.apply_async.assert_called_once()

        job_result.refresh_from_db()
        # when console log is false job_result is not updated before run task
        self.assertEqual(job_result.task_kwargs, {})
        self.assertEqual(job_result.celery_kwargs.get("nautobot_job_console_log"), False)

    @mock.patch("nautobot.extras.models.jobs.run_kubernetes_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_console_log_job_and_return_job_result")
    @mock.patch("nautobot.extras.jobs.run_job")
    def test_console_log_with_kubernetes_queue_uses_kubernetes_task_with_celery_kwargs(
        self,
        mock_run_job,
        mock_console_log_task,
        mock_kubernetes_job,
    ):
        job_kwargs = {"foo": "bar"}
        kubernetes_queue = JobQueue.objects.create(
            name="Empty Job Queue 1",
            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
        )
        for console_log in (True, False):
            with self.subTest(console_log=console_log):
                mock_kubernetes_job.reset_mock()
                mock_run_job.reset_mock()
                mock_console_log_task.reset_mock()

                mock_kubernetes_job.return_value = mock.MagicMock()
                JobResult.enqueue_job(
                    job_model=self.job_model,
                    user=self.user,
                    synchronous=False,
                    console_log=console_log,
                    job_queue=kubernetes_queue,
                    **job_kwargs,
                )

                mock_kubernetes_job.assert_called_once()
                mock_run_job.apply_async.assert_not_called()
                mock_console_log_task.apply_async.assert_not_called()

                call_args = mock_kubernetes_job.call_args
                actual_job_result_arg = call_args[0][0]  # first positional arg
                self.assertEqual(actual_job_result_arg.celery_kwargs.get("nautobot_job_console_log"), console_log)


class RunConsoleLogJobTestCase(CelerySubprocessTestCase):
    """Test run_console_log_job_and_return_job_result E2E"""

    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

        self.job_queue = JobQueue.objects.create(name="uniquequeue", queue_type=JobQueueTypeChoices.TYPE_CELERY)

    def _prepare_job_result(self, class_path: str) -> JobResult:
        """Helper method to prepare Job and JobResult."""
        job = Job.objects.get_for_class_path(class_path)
        job.enabled = True
        job.save()

        job_result = JobResult.objects.create(
            job_model=job,
            user=self.user,
            name=job.class_path,
            status=JobResultStatusChoices.STATUS_PENDING,
        )

        job_result.celery_kwargs = JobResult._build_celery_kwargs(
            job_model=job,
            user=self.user,
            task_queue=self.job_queue.name,
            console_log=True,
        )
        job_result.save()
        return job_result

    def test_task_runs_job_console_log_execute_e2e(self):
        job_result = self._prepare_job_result("pass_job.TestPassJob")
        with self.celery_subprocess_env():
            run_console_log_job_and_return_job_result.apply(task_id=str(job_result.pk))

        # subprocess finish task, so we have to refresh database to have new result
        job_result.refresh_from_db()

        # check job_result
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
        self.assertIsNone(job_result.traceback)

        # Check console entries
        job_console_entries = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list(
            "text", flat=True
        )
        expected_logs = [
            "Running job (source version: unknown)",  # from _prepare_job
            "before_start() was called as expected",  # from TestPassJob
            "Success",  # from TestPassJob
            "on_success() was called as expected",  # from TestPassJob
            "after_return() was called as expected",  # from TestPassJob
            "Job completed",  # from _cleanup_job
        ]
        for log in expected_logs:
            self.assertIn(log, job_console_entries)

    def test_fail_task_runs_job_console_log_execute_e2e(self):
        job_result = self._prepare_job_result("fail.TestFailJob")
        with self.celery_subprocess_env():
            run_console_log_job_and_return_job_result.apply(task_id=str(job_result.pk))

        # subprocess finish task, so we have to refresh database to have new result
        job_result.refresh_from_db()

        # check job_result
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertIsNotNone(job_result.traceback)
        self.assertIn("Test failure", job_result.traceback)

        # Check console entries
        job_console_entries = models.JobConsoleEntry.objects.filter(job_result=job_result).values_list(
            "text", flat=True
        )

        expected_logs = [
            "Running job (source version: unknown)",  # from _prepare_job
            "before_start() was called as expected",  # from TestFailJob
            "I'm a test job that fails!",  # from TestFailJob
            "on_failure() was called as expected",  # from TestFailJob
            "after_return() was called as expected",  # from TestFailJob
        ]
        for log in expected_logs:
            self.assertIn(log, job_console_entries)


class RunJobWithJobResultManagementCommandTestCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        job_model.enabled = True
        job_model.save()
        self.job_result = JobResult.objects.create(
            job_model=job_model,
            user=self.user,
            name=job_model.class_path,
            date_done=timezone.now(),
            celery_kwargs={"nautobot_job_console_log": True},
            status=JobResultStatusChoices.STATUS_PENDING,
        )

    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.JobConsoleLogExecutor")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.JobResult.execute_job")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.report_job_status")
    def test_console_log_executor_is_used(
        self,
        mock_report_job_status,
        mock_execute_job,
        mock_executor_console_log,
    ):
        """Command should use JobConsoleLogExecutor when console logging is enabled."""
        data = '{"foo": "bar"}'
        call_command(
            "runjob_with_job_result",
            str(self.job_result.pk),
            "--data",
            data,
        )

        mock_executor_console_log.assert_called_once_with(
            job_result_pk=str(self.job_result.pk), job_kwargs=json.loads(data)
        )
        mock_executor_console_log.return_value.execute.assert_called_once()
        mock_report_job_status.assert_called_once()
        mock_execute_job.assert_not_called()

    def test_console_log_executor_is_used_without_data_options(
        self,
    ):
        """Command should raise an error when data is not defined"""

        with self.assertRaises(CommandError) as err:
            call_command(
                "runjob_with_job_result",
                str(self.job_result.pk),
            )

        self.assertEqual(str(err.exception), "Invalid job data: None. Job data has to be defined.")

    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.JobConsoleLogExecutor")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.call_command")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.report_job_status")
    def test_console_log_executor_is_not_used(
        self,
        mock_report_job_status,
        mock_call_command,
        mock_executor_console_log,
    ):
        """Command should not use JobConsoleLogExecutor when console logging is disabled."""
        self.job_result.celery_kwargs = {}
        self.job_result.save()

        data = '{"foo": "bar"}'
        call_command(
            "runjob_with_job_result",
            str(self.job_result.pk),
            "--data",
            data,
        )

        mock_call_command.assert_called_once_with(
            "execute_job_result", str(self.job_result.pk), profile=False, data=data, stdout=mock.ANY
        )
        mock_executor_console_log.assert_not_called()
        mock_report_job_status.assert_called_once()

    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.JobConsoleLogExecutor")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.report_job_status")
    def test_only_unfinished_job_results_are_run(self, mock_report_job_status, mock_executor_console_log):
        """Command should run PENDING or STARTED job results and refuse job results that already finished."""
        cases = [
            {"status": JobResultStatusChoices.STATUS_PENDING, "runs": True},
            {"status": JobResultStatusChoices.STATUS_STARTED, "runs": True},
            {"status": JobResultStatusChoices.STATUS_SUCCESS, "runs": False},
            {"status": JobResultStatusChoices.STATUS_FAILURE, "runs": False},
            {"status": JobResultStatusChoices.STATUS_REVOKED, "runs": False},
        ]
        for case in cases:
            with self.subTest(**case):
                mock_executor_console_log.reset_mock()
                self.job_result.status = case["status"]
                self.job_result.save()

                if case["runs"]:
                    call_command("runjob_with_job_result", str(self.job_result.pk), "--data", "{}")
                    mock_executor_console_log.return_value.execute.assert_called_once()
                else:
                    with self.assertRaises(CommandError) as err:
                        call_command("runjob_with_job_result", str(self.job_result.pk), "--data", "{}")
                    self.assertIn(f"invalid status {case['status']}", str(err.exception))
                    mock_executor_console_log.assert_not_called()

    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.JobConsoleLogExecutor")
    @mock.patch("nautobot.extras.management.commands.runjob_with_job_result.report_job_status")
    def test_retry_warning_is_logged_only_for_started_job_result(
        self, mock_report_job_status, mock_executor_console_log
    ):
        """Command should log a retry warning when resuming a STARTED job result, and not for a PENDING one."""
        for status, expected_warnings in (
            (JobResultStatusChoices.STATUS_PENDING, 0),
            (JobResultStatusChoices.STATUS_STARTED, 1),
        ):
            with self.subTest(status=status):
                JobLogEntry.objects.filter(job_result=self.job_result).delete()
                self.job_result.status = status
                self.job_result.save()

                call_command("runjob_with_job_result", str(self.job_result.pk), "--data", "{}")

                self.assertEqual(
                    JobLogEntry.objects.filter(
                        job_result=self.job_result,
                        log_level=LogLevelChoices.LOG_WARNING,
                        grouping="initialization",
                    ).count(),
                    expected_warnings,
                )


class ExecuteJobResultManagementCommandTestCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()
        self.job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        self.job_model.enabled = True
        self.job_model.save()
        self.job_result = JobResult.objects.create(
            job_model=self.job_model,
            user=self.user,
            name=self.job_model.class_path,
            celery_kwargs={"nautobot_job_profile": False},
            status=JobResultStatusChoices.STATUS_PENDING,
        )

    def test_invalid_job_result_pk_raises_error(self):
        """Command should raise CommandError when JobResult UUID does not exist."""
        invalid_id = "00000000-0000-0000-0000-000000000000"
        with self.assertRaises(CommandError) as err:
            call_command("execute_job_result", invalid_id)
        self.assertEqual(str(err.exception), f"Job result with pk {invalid_id} not found.")

    def test_missing_celery_kwargs_raises_error(self):
        """Command should raise CommandError when celery_kwargs is not set on the JobResult."""
        self.job_result.celery_kwargs = {}
        self.job_result.save()

        with self.assertRaises(CommandError) as err:
            call_command("execute_job_result", str(self.job_result.pk))
        self.assertEqual(
            str(err.exception), f"Job result with pk {self.job_result.pk} does not have `celery_kwargs` defined."
        )

    def test_invalid_json_data_raises_error(self):
        """Command should raise CommandError when --data is not valid JSON."""
        with self.assertRaises(CommandError) as err:
            call_command("execute_job_result", str(self.job_result.pk), data="not-valid-json")
        self.assertIn("Invalid JSON data:", str(err.exception))

    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    def test_data_option_no_skip_validate_job_and_job_data(
        self,
        mock_sync,
        mock_run_job,
        mock_validate,
    ):
        """Command should use --data and check it using validate_job_and_job_data when --data is provided."""
        data = '{"foo": "bar"}'
        call_command(
            "execute_job_result",
            str(self.job_result.pk),
            data=data,
        )

        mock_validate.assert_called_once_with(mock.ANY, self.user, self.job_model.class_path, data)
        mock_run_job.apply.assert_called_once()

    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    def test_no_data_option_calls_validate_job_and_job_data(
        self,
        mock_sync,
        mock_run_job,
        mock_validate,
    ):
        """Command should call validate_job_and_job_data with task_kwargs when --data is not provided."""
        self.job_result.task_kwargs = {"baz": "qux"}
        self.job_result.save()
        mock_validate.return_value = self.job_result.task_kwargs

        call_command(
            "execute_job_result",
            str(self.job_result.pk),
        )

        mock_validate.assert_called_once_with(
            mock.ANY, self.user, self.job_model.class_path, self.job_result.task_kwargs
        )
        mock_run_job.apply.assert_called_once()

    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data", return_value={})
    def test_successful_execution_sets_date_started(self, mock_validate, mock_sync, mock_run_job):
        """Command should stamp date_started on the JobResult before executing."""
        call_command("execute_job_result", str(self.job_result.pk))

        self.job_result.refresh_from_db()
        self.assertIsNotNone(self.job_result.date_started)

    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data", return_value={})
    def test_job_result_is_started_while_job_runs(self, mock_validate, mock_sync, mock_run_job):
        """JobResult should be in STARTED status while the job runs, whether it was PENDING or already STARTED."""
        eager_result = mock.MagicMock()
        eager_result.failed.return_value = False
        status_during_run = []

        def record_status(*args, **kwargs):
            status_during_run.append(JobResult.objects.get(pk=self.job_result.pk).status)
            return eager_result

        mock_run_job.apply.side_effect = record_status

        for initial_status in (JobResultStatusChoices.STATUS_PENDING, JobResultStatusChoices.STATUS_STARTED):
            with self.subTest(initial_status=initial_status):
                status_during_run.clear()
                self.job_result.status = initial_status
                self.job_result.save()

                call_command("execute_job_result", str(self.job_result.pk))

                self.assertEqual(status_during_run, [JobResultStatusChoices.STATUS_STARTED])

    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data", return_value={})
    def test_sync_eager_result_is_called(self, mock_validate, mock_sync, mock_run_job):
        """Command should sync the eager result back to the JobResult after execution."""
        call_command("execute_job_result", str(self.job_result.pk))

        mock_sync.assert_called_once()
        first_arg = mock_sync.call_args[0][0]
        self.assertEqual(first_arg.pk, self.job_result.pk)

    @mock.patch("nautobot.extras.management.commands.execute_job_result.handle_eager_result_failure")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.run_job")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.JobResult._sync_eager_result_to_job_result")
    @mock.patch("nautobot.extras.management.commands.execute_job_result.validate_job_and_job_data", return_value={})
    def test_handle_eager_result_failure_called_only_when_failed_and_console_log_enabled(
        self, mock_validate, mock_sync, mock_run_job, mock_handle_failure
    ):
        """handle_eager_result_failure should only be called when both eager result failed and nautobot_job_console_log is True."""
        cases = [
            {"failed": True, "nautobot_job_console_log": True, "expected_called": True},
            {"failed": True, "nautobot_job_console_log": False, "expected_called": False},
            {"failed": False, "nautobot_job_console_log": True, "expected_called": False},
            {"failed": False, "nautobot_job_console_log": False, "expected_called": False},
        ]

        for case in cases:
            with self.subTest(**case):
                mock_handle_failure.reset_mock()

                self.job_result.celery_kwargs = {
                    "nautobot_job_profile": False,
                    "nautobot_job_console_log": case["nautobot_job_console_log"],
                }
                self.job_result.save()

                eager_result = mock.MagicMock()
                eager_result.failed.return_value = case["failed"]
                mock_run_job.apply.return_value = eager_result

                call_command("execute_job_result", str(self.job_result.pk))

                if case["expected_called"]:
                    mock_handle_failure.assert_called_once()
                else:
                    mock_handle_failure.assert_not_called()


class JobLogsDBConnectionTest(TransactionTestCase):
    databases = {"default", JOB_LOGS}

    def test_closed_connection_recovery(self):
        """Test the job logs DB connection is recovered from the errors at the driver layer."""
        conn = connections[JOB_LOGS]

        # Ensure a job logs connection is open
        conn.ensure_connection()
        self.assertTrue(conn.is_usable())

        jobs = Job.objects.all()[:2]
        job_result = JobResult.objects.create(
            name="irrelevant",
            job_model=jobs[0],
            date_done=timezone.now(),
            user=None,
            status=JobResultStatusChoices.STATUS_SUCCESS,
            task_kwargs={},
            scheduled_job=None,
        )

        # Forcefully close the connection through the underlying driver.
        conn.connection.close()
        self.assertFalse(conn.is_usable())

        # Attempt a log message write. The connection should automatically recover.
        try:
            job_result.log("Hello")
        except (InterfaceError, OperationalError) as ex:
            self.fail(f"Job Logs DB Connection regression error. Caused by exception: {ex}")

        # Confirm the log entry was created
        log = JobLogEntry.objects.get(job_result=job_result)
        self.assertEqual("Hello", log.message)
        self.assertEqual(LogLevelChoices.LOG_INFO, log.log_level)
        self.assertEqual("main", log.grouping)
        self.assertEqual("", log.log_object)
        self.assertEqual("", log.absolute_url)

        # Set connection close_at time to 30s from now to make sure CONN_MAX_AGE time is not getting in the way
        conn.close_at = time.monotonic() + 30
        # This closes connections that had reported errors. Here, we're validating that the connection is NOT closed.
        conn.close_if_unusable_or_obsolete()
        self.assertTrue(conn.is_usable())

    def test_close_if_unusable_or_obsolete(self):
        """Test the job logs DB connection is refreshed when the connection's CONN_MAX_AGE is exceeded."""
        conn = connections[JOB_LOGS]

        # Ensure the DB connection is open
        conn.ensure_connection()
        self.assertTrue(conn.is_usable())

        # Set close at_time to now, combined with time.sleep this will force the connection expiration.
        conn.close_at = time.monotonic() - 1
        original_conn_close_at = conn.close_at

        jobs = Job.objects.all()[:2]
        job_result = JobResult.objects.create(
            name="irrelevant",
            job_model=jobs[0],
            date_done=timezone.now(),
            user=None,
            status=JobResultStatusChoices.STATUS_SUCCESS,
            task_kwargs={},
            scheduled_job=None,
        )

        # Confirm the log entry was created. This should also trigger the connection refresh confirming CONN_MAX_AGE is honored.
        job_result.log("Hello")
        log = JobLogEntry.objects.get(job_result=job_result)
        self.assertEqual("Hello", log.message)
        self.assertEqual(LogLevelChoices.LOG_INFO, log.log_level)
        self.assertEqual("main", log.grouping)
        self.assertEqual("", log.log_object)
        self.assertEqual("", log.absolute_url)

        # If the connection was reopened, a new close at value should be present.
        new_conn_close_at = conn.close_at
        self.assertGreater(new_conn_close_at, original_conn_close_at)


class _JobCancelTestBase(TransactionTestCase):
    """Shared scaffolding for cancel strategy tests.

    Not run on its own. Subclasses set `strategy_class` and inherit:
        - a configured `self.strategy` via setUp
        - `_make_job_result(status)` for building test JobResults
    """

    strategy_class = None

    def setUp(self):
        if self.strategy_class is None:
            self.skipTest("Base class, not runnable on its own")
        super().setUp()
        # strategy_class is set by subclasses; setUp skips the base class.
        self.strategy = self.strategy_class()  # pylint: disable=not-callable
        self.job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")

    def _make_job_result(self, status):
        return JobResult.objects.create(
            job_model=self.job_model,
            user=self.user,
            name=self.job_model.class_path,
            status=status,
        )


class CeleryStrategyTestCase(_JobCancelTestBase):
    """End-to-end tests for `CeleryStrategy.cancel`."""

    strategy_class = CeleryStrategy

    @mock.patch("nautobot.core.celery.app.control.inspect")
    def test_liveness_returns_running_when_worker_reports_task(self, mock_inspect):
        """Worker replies with the task ID -> running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        task_id = str(job_result.pk)
        mock_inspect.return_value.query_task.return_value = {
            "worker-1@host": {task_id: ["active", {}]},
        }

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.RUNNING)
        # Regression guard: must pass the PK as a string in a list, not the model.
        mock_inspect.return_value.query_task.assert_called_once_with([task_id])

    @mock.patch("nautobot.core.celery.app.control.inspect")
    def test_liveness_returns_not_running_when_workers_reply_without_task(self, mock_inspect):
        """Workers replied, none has the task -> not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_inspect.return_value.query_task.return_value = {
            "worker-1@host": {},
            "worker-2@host": {},
        }

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.core.celery.app.control.inspect")
    def test_liveness_returns_not_running_when_query_task_returns_none(self, mock_inspect):
        """Return not running when no Celery workers respond to the query."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_inspect.return_value.query_task.return_value = None

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.core.celery.app.control.inspect")
    def test_liveness_returns_unknown_when_query_task_raises(self, mock_inspect):
        """Broker down / inspect timeout -> exception -> unknown."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_inspect.return_value.query_task.side_effect = ConnectionError("broker down")

        with self.assertLogs("nautobot.extras.jobs_cancel", level="WARNING") as log_cm:
            self.assertEqual(self.strategy.liveness(job_result), JobLiveness.UNKNOWN)

        self.assertTrue(
            any("Failed to query Celery workers" in msg for msg in log_cm.output),
            f"Expected a warning log about the inspection failure, got: {log_cm.output}",
        )
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result,
                message__contains="Failed to query Celery workers",
            ).exists()
        )

    def test_terminate_test_cancel_False(self):
        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                result = self.strategy.cancel(job_result, self.user)
                self.assertIn("canceled", result)
                self.assertFalse(result["canceled"])

    def test_factory_returns_celery_strategy_for_celery_queue(self):
        strategy = CancelFactory.get_strategy(JobQueueTypeChoices.TYPE_CELERY)
        self.assertIsInstance(strategy, CeleryStrategy)

    # ------------------------------------------------------------------ #
    # Kill path: PENDING/STARTED + worker present -> SIGKILL sent.
    # ------------------------------------------------------------------ #
    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_terminate_perform_termination_when_worker_alive(self, mock_liveness):
        # Reap path is taken naturally (no real workers in tests with
        # ALWAYS_EAGER, so is_alive() returns None.
        # Therefore we have to mock is_alive to return True
        mock_liveness.return_value = JobLiveness.RUNNING
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                self.assertIsNone(result["error"])
                job_result.refresh_from_db()
                # The status flip to REVOKED
                # happens later, when the live worker receives the signal, kills the task,
                # and writes the new state back through the result backend. Tests run
                # without a real worker, so we can verify the metadata was stamped but
                # not the eventual status transition.
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertIsNotNone(job_result.date_canceled)
                self.assertTrue(
                    any(f"Job {job_result.pk} terminated by {self.user}" in msg for msg in log_cm.output),
                    f"Expected an info log about the termination succeced, got: {log_cm.output}",
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains=f"Job {job_result.pk} terminated by {self.user}",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.perform_termination")
    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_terminate_returns_error_when_perform_termination_raises(self, mock_liveness, mock_perform_termination):
        mock_liveness.return_value = JobLiveness.RUNNING
        mock_perform_termination.side_effect = RuntimeError("cancel blew up")

        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="ERROR") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                # Returned dict carries the error string.
                self.assertEqual(result["job_result"], job_result)
                self.assertIsNotNone(result["error"])
                self.assertIn("Termination failed", result["error"])
                self.assertIn("cancel blew up", result["error"])

                # JobResult should not changed
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, status)
                self.assertIsNone(job_result.canceled_by)
                self.assertIsNone(job_result.date_canceled)

                self.assertTrue(
                    any(f"Termination failed for {job_result.pk}" in msg for msg in log_cm.output),
                    f"Expected an error log about the termination failure, got: {log_cm.output}",
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains=f"Termination failed for {job_result.pk}",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.celery_app.control.revoke")
    def test_perform_termination_skips_when_job_in_ready_state(self, mock_celery_cancel):
        """When the job is already terminal, perform_termination raises JobAlreadyTerminal
        without sending a cancel or touching the JobResult fields."""

        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with (
                    self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm,
                    self.assertRaises(JobAlreadyTerminal),
                ):
                    self.strategy.perform_termination(job_result, self.user)

                # No celery app should have been fetched.
                mock_celery_cancel.assert_not_called()

                # JobResult should be untouched.
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, status)
                self.assertIsNone(job_result.date_done)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)

                self.assertTrue(
                    any(f"Job {job_result.pk} is already in terminal state" in msg for msg in log_cm.output),
                    f"Expected an info log about no action taken, got: {log_cm.output}",
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains=f"Job {job_result.pk} is already in terminal state",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_cancel_skips_when_job_in_ready_state(self, mock_liveness):
        """`cancel()` short-circuits on ready-state jobs without consulting the backend at all."""
        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                with (
                    self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm,
                ):
                    result = self.strategy.cancel(job_result, self.user)

                mock_liveness.assert_not_called()
                self.assertEqual(result["job_result"], job_result)
                self.assertIsNone(result["error"])
                self.assertFalse(result["canceled"])

                self.assertTrue(
                    any(f"Job {job_result.pk} is already in terminal state" in msg for msg in log_cm.output),
                    f"Expected an info log about no action taken, got: {log_cm.output}",
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains=f"Job {job_result.pk} is already in terminal state",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.celery_app.control.revoke")
    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_cancel_terminate_swallows_job_already_terminal_race(self, mock_liveness, mock_celery_cancel):
        """RUNNING -> perform_termination, but the row is terminal under the lock -> no-op, no SIGKILL."""
        mock_liveness.return_value = JobLiveness.RUNNING
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                # Diverge in-memory (unready) from DB (terminal) to hit the locked re-fetch.
                JobResult.objects.filter(pk=job_result.pk).update(status=JobResultStatusChoices.STATUS_SUCCESS)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                self.assertEqual(result["job_result"], job_result)
                self.assertIsNone(result["error"])
                self.assertFalse(result["canceled"])

                # No kill signal for a job that already finished.
                mock_celery_cancel.assert_not_called()

                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)

                self.assertTrue(
                    any(f"Job {job_result.pk} is already in terminal state" in msg for msg in log_cm.output),
                    f"Expected an info log about no action taken, got: {log_cm.output}",
                )

    # ------------------------------------------------------------------ #
    # 1. Reap path: PENDING/STARTED + worker absent -> mark canceled,
    #    no SIGKILL sent.
    # ------------------------------------------------------------------ #

    @mock.patch("nautobot.extras.jobs_cancel.celery_app.control.revoke")
    def test_terminate_reaps_when_worker_not_alive(self, mock_celery_revoke):
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                mock_celery_revoke.reset_mock()
                job_result = self._make_job_result(status)
                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                # The message may still be queued in the broker, so workers must be told to skip it, but not killed.
                mock_celery_revoke.assert_called_once_with(str(job_result.pk))

                self.assertTrue(
                    any("Reaped dead job" in msg for msg in log_cm.output),
                    f"Expected an info log about 'Reaped dead job', got: {log_cm.output}",
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains="Reaped dead job",
                    ).exists()
                )
                self.assertIsNone(result["error"])
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, "REVOKED")
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertIsNotNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.celery_app.control.revoke")
    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_cancel_reap_swallows_job_already_terminal_race(self, mock_liveness, mock_celery_cancel):
        """NOT_RUNNING -> perform_reap, but the row is terminal under the lock -> no-op, no reaped payload, no revoke."""
        mock_liveness.return_value = JobLiveness.NOT_RUNNING
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                JobResult.objects.filter(pk=job_result.pk).update(status=JobResultStatusChoices.STATUS_SUCCESS)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                self.assertEqual(result["job_result"], job_result)
                self.assertIsNone(result["error"])
                self.assertFalse(result["canceled"])
                mock_celery_cancel.assert_not_called()

                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)

                self.assertTrue(
                    any(f"Job {job_result.pk} is already in terminal state" in msg for msg in log_cm.output),
                    f"Expected an info log about no action taken, got: {log_cm.output}",
                )

    def test_worker_skips_job_canceled_before_it_started(self):
        """A worker that never got the revoke broadcast must still not run a job canceled while queued."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_PENDING)
        JobResult.objects.filter(pk=job_result.pk).update(
            status=JobResultStatusChoices.STATUS_REVOKED,
            date_canceled=timezone.now(),
        )

        run_job.apply(args=[self.job_model.class_path], task_id=str(job_result.pk))

        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result, message="Job was canceled before it started, skipping execution"
            ).exists()
        )
        self.assertFalse(JobLogEntry.objects.filter(job_result=job_result, grouping="initialization").exists())

    @mock.patch("nautobot.extras.jobs_cancel.CeleryStrategy.liveness")
    def test_cancel_abandon_swallows_job_already_terminal_race(self, mock_liveness):
        """UNKNOWN -> perform_abandon, but the row is terminal under the lock -> no-op."""
        mock_liveness.return_value = JobLiveness.UNKNOWN
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                JobResult.objects.filter(pk=job_result.pk).update(status=JobResultStatusChoices.STATUS_SUCCESS)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                self.assertEqual(result["job_result"], job_result)
                self.assertIsNone(result["error"])
                self.assertFalse(result["canceled"])

                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)

                self.assertTrue(
                    any(f"Job {job_result.pk} is already in terminal state" in msg for msg in log_cm.output),
                    f"Expected an info log about no action taken, got: {log_cm.output}",
                )


class UnknownStrategyTestCase(_JobCancelTestBase):
    """Fallback strategy for queue types without a registered backend."""

    strategy_class = UnknownStrategy

    def test_unknown_liveness_always_returns_unknown(self):
        """UnknownStrategy has no backend to query, so is_alive is always False."""
        for status in (*JobResultStatusChoices.UNREADY_STATES, *JobResultStatusChoices.READY_STATES):
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                self.assertEqual(self.strategy.liveness(job_result), JobLiveness.UNKNOWN)

    def test_unknown_cancel_false_for_ready_states(self):
        """Already-terminal jobs must not be reaped."""
        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                result = self.strategy.cancel(job_result, self.user)
                self.assertIn("canceled", result)
                self.assertFalse(result["canceled"])

    def test_unknown_perform_terminate_false_always(self):
        """perform_termination return always False."""
        for status in (*JobResultStatusChoices.UNREADY_STATES, *JobResultStatusChoices.READY_STATES):
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                self.assertFalse(self.strategy.perform_termination(job_result, self.user))

    def test_unknown_perform_reap_false_always(self):
        """perform_termination return always False."""
        for status in (*JobResultStatusChoices.UNREADY_STATES, *JobResultStatusChoices.READY_STATES):
            with self.subTest(status=status):
                job_result = self._make_job_result(status)
                self.assertFalse(self.strategy.perform_reap(job_result, self.user))

    def test_factory_returns_unknown_strategy_for_unregistered_queue_type(self):
        with self.subTest("unknown-queue-type"):
            strategy = CancelFactory.get_strategy("not-a-queue-type")
            self.assertIsInstance(strategy, UnknownStrategy)
        with self.subTest("none-queue-type"):
            strategy = CancelFactory.get_strategy(None)
            self.assertIsInstance(strategy, UnknownStrategy)

    def test_unknown_cancel_reaps_unready_job(self):
        """End-to-end: canceling an unready job through UnknownStrategy reaps it."""
        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    result = self.strategy.cancel(job_result, self.user)

                self.assertIsNone(result["error"])

                job_result.refresh_from_db()
                self.assertEqual(job_result.status, "REVOKED")
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertEqual(job_result.canceled_by_user_name, self.user.username)
                self.assertIsNotNone(job_result.date_canceled)
                self.assertIsNotNone(job_result.date_done)

                self.assertTrue(
                    any("Abandoned job" in msg for msg in log_cm.output),
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains="Abandoned job",
                    ).exists()
                )


class K8sStrategyTestCase(_JobCancelTestBase):
    """End-to-end tests for `K8sStrategy.cancel`."""

    strategy_class = K8sStrategy

    def _fake_job(self, failed=None):
        """Build a minimal fake V1Job with the status fields is_alive looks at."""
        job = mock.MagicMock(spec=kubernetes.client.V1Job)
        job.status = mock.MagicMock()
        job.status.failed = failed
        return job

    def _fake_pod(self, *, running=False, waiting=False, terminated=False, no_statuses=False):
        """Build a fake V1Pod with one container in the requested state."""
        pod = mock.MagicMock(spec=kubernetes.client.V1Pod)
        pod.status = mock.MagicMock()

        if no_statuses:
            pod.status.container_statuses = None
            return pod

        state = mock.MagicMock()
        state.running = mock.MagicMock() if running else None
        state.waiting = mock.MagicMock() if waiting else None
        state.terminated = mock.MagicMock() if terminated else None

        container_status = mock.MagicMock()
        container_status.state = state
        pod.status.container_statuses = [container_status]
        return pod

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_delete_k8s_job_returns_true_on_success(self, mock_build_client, mock_batch_api_class):
        """Successful delete_namespaced_job call returns True."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_batch_api = mock.MagicMock()
        mock_batch_api_class.return_value = mock_batch_api

        self.assertTrue(self.strategy._delete_k8s_job(job_result))
        mock_batch_api.delete_namespaced_job.assert_called_once()
        self.assertEqual(
            mock_batch_api.delete_namespaced_job.call_args.kwargs["_headers"], {"Content-Type": "application/json"}
        )

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_delete_k8s_job_returns_false_on_404(self, mock_build_client, mock_batch_api_class):
        """404 from delete_namespaced_job is swallowed and returns False."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_batch_api = mock.MagicMock()
        mock_batch_api.delete_namespaced_job.side_effect = ApiException(status=404, reason="not found")
        mock_batch_api_class.return_value = mock_batch_api

        self.assertFalse(self.strategy._delete_k8s_job(job_result))

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_delete_k8s_job_propagates_non_404(self, mock_build_client, mock_batch_api_class):
        """Non-404 ApiException from delete_namespaced_job propagates."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_batch_api = mock.MagicMock()
        mock_batch_api.delete_namespaced_job.side_effect = ApiException(status=500, reason="boom")
        mock_batch_api_class.return_value = mock_batch_api

        with self.assertRaises(ApiException):
            self.strategy._delete_k8s_job(job_result)

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    def test_read_k8s_job_returns_job_on_success(self, mock_batch_api_class):
        """Returns the V1Job object on success."""
        fake_job = self._fake_job()
        mock_batch_api = mock.MagicMock()
        mock_batch_api.read_namespaced_job.return_value = fake_job
        mock_batch_api_class.return_value = mock_batch_api

        result = self.strategy._read_k8s_job(mock.MagicMock(), "job-name", "ns")

        self.assertIs(result, fake_job)
        mock_batch_api.read_namespaced_job.assert_called_once_with(name="job-name", namespace="ns")

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    def test_read_k8s_job_returns_none_on_404(self, mock_batch_api_class):
        """404 from read_namespaced_job returns None."""
        mock_batch_api = mock.MagicMock()
        mock_batch_api.read_namespaced_job.side_effect = ApiException(status=404, reason="not found")
        mock_batch_api_class.return_value = mock_batch_api

        result = self.strategy._read_k8s_job(mock.MagicMock(), "job-name", "ns")

        self.assertIsNone(result)

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.BatchV1Api")
    def test_read_k8s_job_propagates_non_404(self, mock_batch_api_class):
        """Non-404 ApiException from read_namespaced_job propagates."""
        mock_batch_api = mock.MagicMock()
        mock_batch_api.read_namespaced_job.side_effect = ApiException(status=500, reason="boom")
        mock_batch_api_class.return_value = mock_batch_api

        with self.assertRaises(ApiException):
            self.strategy._read_k8s_job(mock.MagicMock(), "job-name", "ns")

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.CoreV1Api")
    def test_read_first_pod_returns_pod_when_present(self, mock_core_api_class):
        """Returns the first pod when list_namespaced_pod has items, with correct kwargs."""
        fake_pod = self._fake_pod(running=True)
        pod_list = mock.MagicMock()
        pod_list.items = [fake_pod]
        mock_core_api = mock.MagicMock()
        mock_core_api.list_namespaced_pod.return_value = pod_list
        mock_core_api_class.return_value = mock_core_api

        result = self.strategy._read_first_pod_for_job(mock.MagicMock(), "job-name", "ns")

        self.assertIs(result, fake_pod)
        mock_core_api.list_namespaced_pod.assert_called_once_with(
            namespace="ns",
            label_selector="job-name=job-name",
            limit=1,
        )

    @mock.patch("nautobot.extras.jobs_cancel.kubernetes.client.CoreV1Api")
    def test_read_first_pod_returns_none_when_empty(self, mock_core_api_class):
        """Returns None when list_namespaced_pod returns no items."""
        pod_list = mock.MagicMock()
        pod_list.items = []
        mock_core_api = mock.MagicMock()
        mock_core_api.list_namespaced_pod.return_value = pod_list
        mock_core_api_class.return_value = mock_core_api

        result = self.strategy._read_first_pod_for_job(mock.MagicMock(), "job-name", "ns")

        self.assertIsNone(result)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_running_when_pod_container_running(self, mock_api_client, mock_read_job, mock_read_pod):
        """Job exists, not failed, pod has a running container returns running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.return_value = self._fake_pod(running=True)

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_on_404_from_pod_lookup(self, mock_api_client, mock_read_job, mock_read_pod):
        """404 raised while listing pods is treated as NOT_RUNNING by the outer except."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.side_effect = ApiException(status=404, reason="not found")

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_unknown_on_api_error_from_pod_lookup(self, mock_api_client, mock_read_job, mock_read_pod):
        """Non-404 ApiException while listing pods returns UNKNOWN and logs."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.side_effect = ApiException(status=500, reason="boom")

        with self.assertLogs("nautobot.extras.jobs_cancel", level="WARNING") as log_cm:
            self.assertEqual(self.strategy.liveness(job_result), JobLiveness.UNKNOWN)

        self.assertTrue(
            any("Kubernetes API error while checking job" in msg for msg in log_cm.output),
            f"Expected a warning log, got: {log_cm.output}",
        )
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result,
                message__contains="Kubernetes API error while checking job",
            ).exists()
        )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_job_missing(self, mock_api_client, mock_read_job):
        """_read_k8s_job returns None (404) returns False."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = None

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_job_failed(self, mock_api_client, mock_read_job):
        """K8s Job has status.failed set returns not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=1)

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_no_pod(self, mock_api_client, mock_read_job, mock_read_pod):
        """Job exists but no pod returns not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.return_value = None

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_pod_has_no_container_statuses(
        self, mock_api_client, mock_read_job, mock_read_pod
    ):
        """Pod scheduled but kubelet hasn't reported container status yet returns not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.return_value = self._fake_pod(no_statuses=True)

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_pod_waiting(self, mock_api_client, mock_read_job, mock_read_pod):
        """Pod in waiting state returns not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.return_value = self._fake_pod(waiting=True)

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_first_pod_for_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_when_pod_terminated(self, mock_api_client, mock_read_job, mock_read_pod):
        """Pod terminated (success or error) returns not running."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.return_value = self._fake_job(failed=None)
        mock_read_pod.return_value = self._fake_pod(terminated=True)

        self.assertEqual(self.strategy.liveness(job_result), JobLiveness.NOT_RUNNING)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._read_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.build_kubernetes_api_client")
    def test_liveness_returns_not_running_on_api_server_error(self, mock_api_client, mock_read_job):
        """K8s API unreachable (5xx) returns unknown, no exception."""
        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        mock_read_job.side_effect = ApiException(status=500, reason="test")

        with self.assertLogs("nautobot.extras.jobs_cancel", level="WARNING") as log_cm:
            self.assertEqual(self.strategy.liveness(job_result), JobLiveness.UNKNOWN)

        self.assertTrue(
            any("Kubernetes API error while checking job" in msg for msg in log_cm.output),
            f"Expected a warning log, got: {log_cm.output}",
        )
        self.assertTrue(
            JobLogEntry.objects.filter(
                job_result=job_result,
                message__contains="Kubernetes API error while checking job",
            ).exists()
        )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_reap_marks_canceled_when_delete_succeeds(self, mock_delete):
        """Delete returned True (job existed, deleted) reap proceeds."""
        mock_delete.return_value = True

        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                canceled = self.strategy.perform_reap(job_result, self.user)

                self.assertTrue(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertEqual(job_result.canceled_by_user_name, self.user.username)
                self.assertIsNotNone(job_result.date_done)
                self.assertIsNotNone(job_result.date_canceled)
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains="Reaped dead K8s job",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_reap_marks_canceled_when_delete_returns_404(self, mock_delete):
        """Delete returned False (404 already gone) and JobResult still unready continue reap proceeds."""
        mock_delete.return_value = False

        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                canceled = self.strategy.perform_reap(job_result, self.user)

                self.assertTrue(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertEqual(job_result.canceled_by_user_name, self.user.username)
                self.assertIsNotNone(job_result.date_done)
                self.assertIsNotNone(job_result.date_canceled)
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains="Reaped dead K8s job",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_reap_skips_when_job_already_terminal_and_404(self, mock_delete):
        """Race: K8s already deleted and JobResult moved to COMPLETED skip, preserve status."""
        mock_delete.return_value = False  # 404

        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    canceled = self.strategy.perform_reap(job_result, self.user)

                self.assertFalse(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, status)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)
                self.assertTrue(
                    any(f"Job {job_result.pk} already in terminal state" in msg for msg in log_cm.output),
                )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_reap_propagates_non_404_api_exception(self, mock_delete):
        """5xx during delete ApiException propagates to caller."""
        mock_delete.side_effect = ApiException(status=500, reason="test")

        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)

        with self.assertRaises(ApiException):
            self.strategy.perform_reap(job_result, self.user)
        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_STARTED)
        self.assertIsNone(job_result.canceled_by)
        self.assertFalse(job_result.canceled_by_user_name)
        self.assertIsNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_termination_marks_canceled_and_terminated(self, mock_delete):
        """Delete Live K8s job and set REVOKED and date_canceled stamped."""
        mock_delete.return_value = True

        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    canceled = self.strategy.perform_termination(job_result, self.user)

                self.assertTrue(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertEqual(job_result.canceled_by_user_name, self.user.username)
                self.assertIsNotNone(job_result.date_done)
                self.assertIsNotNone(job_result.date_canceled)
                self.assertTrue(
                    any(f"Job {job_result.pk} terminated by {self.user}" in msg for msg in log_cm.output),
                )
                self.assertTrue(
                    JobLogEntry.objects.filter(
                        job_result=job_result,
                        message__contains=f"Job {job_result.pk} terminated by {self.user}",
                    ).exists()
                )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_termination_proceeds_when_delete_returns_404_and_still_unready(self, mock_delete):
        """404 race but JobResult still unready terminate proceeds normally."""
        mock_delete.return_value = False

        for status in JobResultStatusChoices.UNREADY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                canceled = self.strategy.perform_termination(job_result, self.user)

                self.assertTrue(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
                self.assertEqual(job_result.canceled_by, self.user)
                self.assertEqual(job_result.canceled_by_user_name, self.user.username)
                self.assertIsNotNone(job_result.date_done)
                self.assertIsNotNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_termination_skips_when_already_terminal_and_404(self, mock_delete):
        """Race: 404 from delete and JobResult already COMPLETED skip, preserve."""
        mock_delete.return_value = False

        for status in JobResultStatusChoices.READY_STATES:
            with self.subTest(status=status):
                job_result = self._make_job_result(status)

                with self.assertLogs("nautobot.extras.jobs_cancel", level="INFO") as log_cm:
                    canceled = self.strategy.perform_termination(job_result, self.user)

                self.assertFalse(canceled)
                job_result.refresh_from_db()
                self.assertEqual(job_result.status, status)
                self.assertIsNone(job_result.canceled_by)
                self.assertFalse(job_result.canceled_by_user_name)
                self.assertIsNone(job_result.date_canceled)
                self.assertTrue(
                    any(f"Job {job_result.pk} already in terminal state" in msg for msg in log_cm.output),
                )

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    def test_perform_termination_propagates_non_404_api_exception(self, mock_delete):
        """5xx during delete ApiException propagates, JobResult untouched."""
        mock_delete.side_effect = ApiException(status=500, reason="test")

        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)

        with self.assertRaises(ApiException):
            self.strategy.perform_termination(job_result, self.user)
        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_STARTED)
        self.assertIsNone(job_result.canceled_by)
        self.assertFalse(job_result.canceled_by_user_name)
        self.assertIsNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy.liveness")
    def test_cancel_takes_reap_path(self, mock_liveness, mock_delete):
        """is_alive=True perform_reap is used, date_canceled not set."""
        mock_liveness.return_value = JobLiveness.NOT_RUNNING
        mock_delete.return_value = True

        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        result = self.strategy.cancel(job_result, self.user)

        self.assertIsNone(result["error"])
        self.assertTrue(result["canceled"])
        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
        self.assertEqual(job_result.canceled_by, self.user)
        self.assertEqual(job_result.canceled_by_user_name, self.user.username)
        self.assertIsNotNone(job_result.date_done)
        self.assertIsNotNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy.liveness")
    def test_cancel_takes_terminate_path(self, mock_liveness, mock_delete):
        """is_alive=False perform_termination is used, date_canceled set."""
        mock_liveness.return_value = JobLiveness.RUNNING
        mock_delete.return_value = True

        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)
        result = self.strategy.cancel(job_result, self.user)

        self.assertIsNone(result["error"])
        self.assertTrue(result["canceled"])
        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_REVOKED)
        self.assertEqual(job_result.canceled_by, self.user)
        self.assertEqual(job_result.canceled_by_user_name, self.user.username)
        self.assertIsNotNone(job_result.date_done)
        self.assertIsNotNone(job_result.date_canceled)

    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy._delete_k8s_job")
    @mock.patch("nautobot.extras.jobs_cancel.K8sStrategy.liveness")
    def test_cancel_returns_error_when_terminate_raises(self, mock_liveness, mock_delete):
        """Backend error during terminate cancel() catches and reports."""
        mock_liveness.return_value = JobLiveness.RUNNING
        mock_delete.side_effect = ApiException(status=500, reason="test")

        job_result = self._make_job_result(JobResultStatusChoices.STATUS_STARTED)

        with self.assertLogs("nautobot.extras.jobs_cancel", level="ERROR") as log_cm:
            result = self.strategy.cancel(job_result, self.user)

        self.assertIsNotNone(result["error"])
        self.assertFalse(result["canceled"])
        self.assertEqual(result["job_result"], job_result)
        self.assertIn("Termination failed", result["error"])

        job_result.refresh_from_db()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_STARTED)
        self.assertIsNone(job_result.canceled_by)
        self.assertFalse(job_result.canceled_by_user_name)
        self.assertIsNone(job_result.date_canceled)
        self.assertTrue(
            any(f"Termination failed for {job_result.pk}" in msg for msg in log_cm.output),
        )
