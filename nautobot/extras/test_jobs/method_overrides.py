"""Jobs that override the form and input methods of `BaseJob`. An app Job can override the same methods."""

from nautobot.core.celery import register_jobs
from nautobot.extras.jobs import BooleanVar, Job, StringVar


class MethodOverridesJob(Job):
    """
    Override each form and input method of `BaseJob` with its Nautobot 3.3.0 signature and call the original.

    A core change that makes a test fail on one of these overrides will break an app Job that has the same override.
    Change a signature here only in the pull request that changes it in `BaseJob`.
    """

    @classmethod
    def _get_vars(cls):
        return super()._get_vars()

    @classmethod
    def _get_file_vars(cls):
        return super()._get_file_vars()

    @classmethod
    def as_form_class(cls):
        return super().as_form_class()

    @classmethod
    def as_form(cls, data=None, files=None, initial=None, approval_view=False):
        return super().as_form(data=data, files=files, initial=initial, approval_view=approval_view)

    @classmethod
    def as_execution_form(cls, data=None, initial=None, approval_view=False):
        return super().as_execution_form(data=data, initial=initial, approval_view=approval_view)

    @staticmethod
    def serialize_data(data):
        return Job.serialize_data(data)

    @classmethod
    def deserialize_data(cls, data, user=None):
        return super().deserialize_data(data, user=user)

    @classmethod
    def _omitted_boolean_var_defaults(cls, data, cls_vars):
        return super()._omitted_boolean_var_defaults(data, cls_vars)

    @classmethod
    def validate_data(cls, data, files=None, user=None):
        return super().validate_data(data, files=files, user=user)

    @classmethod
    def prepare_job_kwargs(cls, job_kwargs):
        return super().prepare_job_kwargs(job_kwargs)


class TestMethodOverridesRequiredVar(MethodOverridesJob):
    """A run request with no input fails validation, because `text` is required."""

    text = StringVar()

    def run(self, text):  # pylint: disable=arguments-differ
        return text


class TestMethodOverridesOptionalVar(MethodOverridesJob):
    """A run request with no input passes validation, because no variable is required."""

    flag = BooleanVar(default=True)

    def run(self, flag):  # pylint: disable=arguments-differ
        return flag


register_jobs(TestMethodOverridesRequiredVar, TestMethodOverridesOptionalVar)
