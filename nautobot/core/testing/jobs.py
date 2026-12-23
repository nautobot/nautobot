"""Shared test cases for Jobs."""

from unittest import mock

from django.db.models import Q
from django.test import tag
from django.urls import reverse
from rest_framework import status

from nautobot.core.testing.views import TestCase
from nautobot.extras.models import Job, JobResult, ScheduledJob

__all__ = ("JobTestCases",)


@tag("unit")
class JobTestCases:
    """
    We keep any TestCases with test_* methods inside a class to prevent unittest from trying to run them.
    """

    class JobRunTestCase(TestCase):
        """
        Send the run view and REST API run requests for each Job under `job_module_prefix`.

        Each request makes core call the form and input methods of the Job class, so a Job that overrides one of them
        fails here when core calls the method in a way that the override does not accept.
        """

        job_module_prefix = None
        """
        Name of the module or package that has the Jobs to test, for example `"my_app"` or `"my_app.jobs"`.
        """

        def get_job_models(self):
            """Return the Job records to test. Override this method to select the Jobs another way."""
            in_module = Q(module_name=self.job_module_prefix) | Q(module_name__startswith=f"{self.job_module_prefix}.")
            return [job_model for job_model in Job.objects.filter(in_module) if job_model.job_class is not None]

        def setUp(self):
            super().setUp()
            self.user.is_superuser = True
            self.user.save()
            self.job_models = self.get_job_models()
            if not self.job_models:
                self.skipTest(f"No Job with loadable code was found under {self.job_module_prefix!r}.")
            for job_model in self.job_models:
                job_model.enabled = True
                job_model.validated_save()

        def _count_job_records(self, job_model):
            """Return the number of `JobResult` and `ScheduledJob` records of the given Job."""
            return (
                JobResult.objects.filter(job_model=job_model).count(),
                ScheduledJob.objects.filter(job_model=job_model).count(),
            )

        def test_get_run_view(self):
            """The run view renders the Job form and the execution form."""
            for job_model in self.job_models:
                with self.subTest(job=job_model.class_path):
                    response = self.client.get(reverse("extras:job_run", kwargs={"pk": job_model.pk}))
                    self.assertHttpStatus(response, status.HTTP_200_OK)

        def test_post_run_view_with_empty_body(self):
            """The run view binds an empty POST to the forms, renders them again and does not queue the Job."""
            for job_model in self.job_models:
                with self.subTest(job=job_model.class_path):
                    records_before = self._count_job_records(job_model)
                    # The body has no `_schedule_type`, so the schedule form is not valid.
                    response = self.client.post(reverse("extras:job_run", kwargs={"pk": job_model.pk}), data={})
                    self.assertHttpStatus(response, status.HTTP_200_OK)
                    self.assertEqual(self._count_job_records(job_model), records_before)

        @mock.patch("nautobot.extras.api.views.get_worker_count", return_value=0)
        def test_post_api_run_with_empty_data(self, _mock_get_worker_count):
            """The REST API run endpoint validates empty input and does not queue the Job."""
            for job_model in self.job_models:
                with self.subTest(job=job_model.class_path):
                    records_before = self._count_job_records(job_model)
                    response = self.client.post(
                        reverse("extras-api:job-run", kwargs={"pk": job_model.pk}), data={"data": {}}, format="json"
                    )
                    # A Job with a required input fails validation. Any other Job stops at the worker check.
                    self.assertHttpStatus(response, [status.HTTP_400_BAD_REQUEST, status.HTTP_503_SERVICE_UNAVAILABLE])
                    self.assertEqual(self._count_job_records(job_model), records_before)
