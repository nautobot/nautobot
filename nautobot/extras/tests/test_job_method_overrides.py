"""Tests that fail when a core change will break an app Job that overrides a `BaseJob` method."""

import inspect

from django.test import SimpleTestCase

from nautobot.core.testing import JobTestCases
from nautobot.extras.jobs import BaseJob

# This dict has the parameters of each method that `BaseJob` defines.
# `BaseJobMethodParametersTestCase` compares it with the code.
BASE_JOB_METHOD_PARAMETERS = {
    "__call__": "(self, *args, **kwargs)",
    "__init__": "(self)",
    "__str__": "(self)",
    "_delete_file_proxies": "(self, *files_to_delete)",
    "_get_file_vars": "(cls)",
    "_get_meta_attr_and_assert_type": "(cls, attr_name, default, expected_type)",
    "_get_vars": "(cls)",
    "_load_file_from_proxy": "(pk)",
    "_omitted_boolean_var_defaults": "(cls, data, cls_vars)",
    "_save_file_to_proxy": "(uploaded_file)",
    "after_return": "(self, status, retval, task_id, args, kwargs, einfo)",
    "as_execution_form": "(cls, data=None, initial=None, approval_view=False)",
    "as_form": "(cls, data=None, files=None, initial=None, approval_view=False)",
    "as_form_class": "(cls)",
    "before_start": "(self, task_id, args, kwargs)",
    "create_file": "(self, filename, content)",
    "deserialize_data": "(cls, data, user=None)",
    "fail": "(self, msg, *args, **kwargs)",
    "load_json": "(self, filename)",
    "load_yaml": "(self, filename)",
    "on_failure": "(self, exc, task_id, args, kwargs, einfo)",
    "on_retry": "(self, exc, task_id, args, kwargs, einfo)",
    "on_success": "(self, retval, task_id, args, kwargs)",
    "prepare_job_kwargs": "(cls, job_kwargs)",
    "run": "(self, *args, **kwargs)",
    "serialize_data": "(data)",
    "validate_data": "(cls, data, files=None, user=None)",
}


class MethodOverridesJobRunTestCase(JobTestCases.JobRunTestCase):
    """Run the shared Job run tests on the test Jobs in `method_overrides.py`."""

    job_module_prefix = "method_overrides"


class BaseJobMethodParametersTestCase(SimpleTestCase):
    """Compare the methods of `BaseJob` and their parameters with `BASE_JOB_METHOD_PARAMETERS`."""

    maxDiff = None

    def test_method_parameters_match_stored_copy(self):
        """The methods of `BaseJob` and their parameters equal the stored copy."""
        current = {}
        for name, attribute in vars(BaseJob).items():
            if isinstance(attribute, (classmethod, staticmethod)):
                attribute = attribute.__func__
            if not inspect.isfunction(attribute):
                continue
            signature = inspect.signature(attribute)
            # Type annotations are left out, because a change to one does not break an override.
            parameters = [
                parameter.replace(annotation=inspect.Parameter.empty) for parameter in signature.parameters.values()
            ]
            current[name] = str(signature.replace(parameters=parameters, return_annotation=inspect.Signature.empty))

        self.assertEqual(
            current,
            BASE_JOB_METHOD_PARAMETERS,
            "The methods of BaseJob or their parameters changed. This can break an app Job that overrides a changed "
            "method. If the change is intended, update BASE_JOB_METHOD_PARAMETERS in the same pull request and add a "
            "release note that says which method changed.",
        )
