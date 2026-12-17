from datetime import datetime, timedelta, timezone
import os
import shutil
import tempfile
from unittest import expectedFailure, mock
import uuid
from zoneinfo import ZoneInfo

from constance.models import Constance
from django import forms as django_forms
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import ProtectedError
from django.db.models.deletion import Collector
from django.db.utils import IntegrityError
from django.test import override_settings, tag
from django.urls import reverse
from django.utils.timezone import get_default_timezone, now
from django_celery_beat.tzcrontab import TzAwareCrontab
from git import GitCommandError
from jinja2.exceptions import SecurityError, TemplateAssertionError, TemplateSyntaxError
import time_machine

from nautobot.circuits.models import CircuitType
from nautobot.core.celery.schedulers import NautobotScheduleEntry
from nautobot.core.choices import ColorChoices
from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.core.forms import CommentField, JSONField as JSONFormField
from nautobot.core.forms.fields import LaxURLField, NullableDateField
from nautobot.core.testing import get_job_class_and_model, TestCase
from nautobot.core.testing.models import ModelTestCases
from nautobot.dcim.models import (
    Device,
    DeviceFamily,
    DeviceType,
    Location,
    LocationType,
    Manufacturer,
    Platform,
)
from nautobot.extras.choices import (
    ApprovalWorkflowStateChoices,
    DynamicGroupTypeChoices,
    JobExecutionType,
    JobQueueTypeChoices,
    JobResultStatusChoices,
    LogLevelChoices,
    MetadataTypeDataTypeChoices,
    ObjectChangeActionChoices,
    ObjectChangeEventContextChoices,
    ScheduledJobStateChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
    TemplateContextSourceChoices,
)
from nautobot.extras.constants import (
    JOB_LOG_MAX_ABSOLUTE_URL_LENGTH,
    JOB_LOG_MAX_GROUPING_LENGTH,
    JOB_LOG_MAX_LOG_OBJECT_LENGTH,
    JOB_OVERRIDABLE_FIELDS,
    JOB_RUNTIME_STATISTICS_MINIMUM_SAMPLES,
    JOB_RUNTIME_STATISTICS_SAMPLE_SIZE,
)
from nautobot.extras.context_managers import web_request_context
from nautobot.extras.datasources.registry import get_datasource_contents
from nautobot.extras.jobs import get_job
from nautobot.extras.models import (
    ApprovalWorkflow,
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    ApprovalWorkflowStageResponse,
    ArchivedObjectChange,
    ComputedField,
    ConfigContext,
    ConfigContextSchema,
    Contact,
    DynamicGroup,
    ExportTemplate,
    ExternalIntegration,
    FileAttachment,
    FileProxy,
    GitRepository,
    Job as JobModel,
    JobConsoleEntry,
    JobLogEntry,
    JobQueue,
    JobResult,
    MetadataChoice,
    MetadataType,
    ObjectChange,
    ObjectMetadata,
    Role,
    SavedView,
    ScheduledJob,
    ScheduledJobs,
    Secret,
    SecretsGroup,
    SecretsGroupAssociation,
    StaticGroupAssociation,
    Status,
    Tag,
    Team,
    Webhook,
)
from nautobot.extras.registry import registry
from nautobot.extras.secrets.exceptions import SecretParametersError, SecretProviderError, SecretValueNotFoundError
from nautobot.extras.tests.git_helper import create_and_populate_git_repository
from nautobot.ipam.models import IPAddress
from nautobot.tenancy.models import Tenant
from nautobot.users.models import Token
from nautobot.virtualization.models import (
    Cluster,
    ClusterGroup,
    ClusterType,
    VirtualMachine,
)

User = get_user_model()


class ApprovalWorkflowTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the ApprovalWorkflow model class.
    """

    model = ApprovalWorkflow

    @classmethod
    def setUpTestData(cls):
        # Prepare the test data
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        cls.approver_group_1 = Group.objects.create(name="Approver Group 1")
        cls.approver_group_2 = Group.objects.create(name="Approver Group 2")
        cls.approver_group_3 = Group.objects.create(name="Approver Group 3")
        cls.users = (
            User.objects.create(username="User 1", is_active=True),
            User.objects.create(username="User 2", is_active=True),
            User.objects.create(username="User 3", is_active=True, is_superuser=True),
            User.objects.create(username="User 4", is_active=True),
            User.objects.create(username="User 5", is_active=True),
        )
        job_model = JobModel.objects.get_for_class_path("pass_job.TestPassJob")
        cls.scheduled_job = ScheduledJob.objects.create(
            name="Test Pass Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=cls.users[0],
            start_time=now(),
        )
        cls.approver_group_1.user_set.set([cls.users[0]])
        cls.approver_group_2.user_set.set([cls.users[1], cls.users[2]])
        cls.approver_group_3.user_set.set([cls.users[3], cls.users[4]])

        # Create an Approval Workflow Definition
        cls.approval_workflow_definition = ApprovalWorkflowDefinition.objects.create(
            name="Approval Workflow with Three Stages",
            model_content_type=cls.scheduledjob_ct,
            weight=1,
        )
        # Create three stages of the Approval Workflow Definition
        cls.approval_workflow_stage_definition_1 = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=100,
            name="Approval Workflow Stage Definition 1",
            min_approvers=1,
            denial_message="Stage 1 Denial Message",
            approver_group=cls.approver_group_1,
        )
        cls.approval_workflow_stage_definition_2 = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=200,
            name="Approval Workflow Stage Definition 2",
            min_approvers=2,
            denial_message="Stage 2 Denial Message",
            approver_group=cls.approver_group_2,
        )
        cls.approval_workflow_stage_definition_3 = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=300,
            name="Approval Workflow Stage Definition 3",
            min_approvers=2,
            denial_message="Stage 3 Denial Message",
            approver_group=cls.approver_group_3,
        )

        # Create an Approval Workflow
        cls.approval_workflow = ApprovalWorkflow.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            object_under_review_content_type=cls.scheduledjob_ct,
            object_under_review_object_id=cls.scheduled_job.pk,
            current_state=ApprovalWorkflowStateChoices.PENDING,
        )
        # Create three Approval Workflow Stage Instances
        cls.approval_workflow_stage_1 = ApprovalWorkflowStage.objects.create(
            approval_workflow=cls.approval_workflow,
            approval_workflow_stage_definition=cls.approval_workflow_stage_definition_1,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_2 = ApprovalWorkflowStage.objects.create(
            approval_workflow=cls.approval_workflow,
            approval_workflow_stage_definition=cls.approval_workflow_stage_definition_2,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_3 = ApprovalWorkflowStage.objects.create(
            approval_workflow=cls.approval_workflow,
            approval_workflow_stage_definition=cls.approval_workflow_stage_definition_3,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        # Create five Approval Workflow Stage Instance Response
        cls.approval_workflow_stage_1_response_1 = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=cls.approval_workflow_stage_1,
            user=cls.users[0],
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_2_response_1 = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=cls.approval_workflow_stage_2,
            user=cls.users[1],
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_2_response_2 = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=cls.approval_workflow_stage_2,
            user=cls.users[2],
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_3_response_1 = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=cls.approval_workflow_stage_3,
            user=cls.users[3],
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        cls.approval_workflow_stage_3_response_2 = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=cls.approval_workflow_stage_3,
            user=cls.users[4],
            state=ApprovalWorkflowStateChoices.PENDING,
        )

    def test_active_stage_property(self):
        """
        Test the active_stage property of the ApprovalWorkflow model.
        """
        # Test that the active stage is the one with the lowest sequence when all stages are pending
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_1)
        # Test that the active stage is the second stage when the first stage is approved
        self.approval_workflow_stage_1_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_1_response_1.save()
        self.assertEqual(self.approval_workflow_stage_1.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIsNotNone(self.approval_workflow_stage_1.decision_date)
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_2)
        # Test that the active stage remains the second stage when the second stage is denied
        self.approval_workflow_stage_2_response_1.state = ApprovalWorkflowStateChoices.DENIED
        self.approval_workflow_stage_2_response_1.save()
        self.assertEqual(self.approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.DENIED)
        self.assertIsNotNone(self.approval_workflow_stage_2.decision_date)
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_2)
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.DENIED)

    def test_approval_workflow_workflow_all_stages_are_approved(self):
        """
        Test the logic when all stage instances of an approval workflow are approved.
        """
        # One user approves the first stage
        self.approval_workflow_stage_1_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_1_response_1.save()
        # Minimum approvers for the first stage is 1, so the stage should be approved
        self.assertEqual(self.approval_workflow_stage_1.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIsNotNone(self.approval_workflow_stage_1.decision_date)
        # Approval Workflow Instance should still be pending, stage 2 and stage 3 are not approved yet
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)
        # The active stage should be the second stage now
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_2)

        # Two users approved the second stage
        self.approval_workflow_stage_2_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_2_response_1.save()
        self.approval_workflow_stage_2_response_2.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_2_response_2.save()
        # Minimum approvers for the second stage is 2, so the stage should be approved
        self.assertEqual(self.approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIsNotNone(self.approval_workflow_stage_2.decision_date)
        # Approval Workflow Instance should still be pending, stage 3 is not approved yet
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)
        # The active stage should be the third stage now
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_3)

        # Two users approved the third stage
        self.approval_workflow_stage_3_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_3_response_1.save()
        self.approval_workflow_stage_3_response_2.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_3_response_2.save()
        # Minimum approvers for the third stage is 2, so the stage should be approved
        self.assertEqual(self.approval_workflow_stage_3.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIsNotNone(self.approval_workflow_stage_3.decision_date)
        # Approval Workflow Instance should be approved since all stages are approved
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.APPROVED)
        # No more stages to approve, so the active stage is now None
        # and its decision date is updated because a terminal state has been reached
        self.assertEqual(self.approval_workflow.active_stage, None)
        self.assertIsNotNone(self.approval_workflow.decision_date)

    def test_approval_workflow_one_stage_is_denied(self):
        """
        Test the logic when one of the stages of an approval workflow is denied.
        """
        # One user approves the first stage
        self.approval_workflow_stage_1_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_1_response_1.save()
        # Minimum approvers for the first stage is 1, so the stage should be approved
        self.assertEqual(self.approval_workflow_stage_1.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIsNotNone(self.approval_workflow_stage_1.decision_date)
        # Approval Workflow Instance should still be pending
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)
        # The active stage should be the second stage now
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_2)

        # One user approved the second stage while another user denies it
        self.approval_workflow_stage_2_response_1.state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflow_stage_2_response_1.save()
        self.approval_workflow_stage_2_response_2.state = ApprovalWorkflowStateChoices.DENIED
        self.approval_workflow_stage_2_response_2.save()
        # One user denies the stage, so the stage should be denied
        self.assertEqual(self.approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.DENIED)
        self.assertIsNotNone(self.approval_workflow_stage_2.decision_date)
        # Approval Workflow Instance should be denied since one stage is denied
        # and its decision date is updated because a terminal state has been reached
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.DENIED)
        self.assertIsNotNone(self.approval_workflow.decision_date)
        # The active stage should remain the second stage that is denied
        self.assertEqual(self.approval_workflow.active_stage, self.approval_workflow_stage_2)

    def test_approval_workflow_and_approval_workflow_definition_contenttype_mismatch(self):
        # Create a Approval Workflow
        scheduled_job_ct = ContentType.objects.get_for_model(ScheduledJob)
        approval_workflow_definition = ApprovalWorkflowDefinition.objects.create(
            name="Scheduled Job Approval Workflow",
            model_content_type=scheduled_job_ct,
            weight=2,
        )
        approval_workflow = ApprovalWorkflow(
            approval_workflow_definition=approval_workflow_definition,
            object_under_review_content_type=ContentType.objects.get_for_model(JobModel),
            object_under_review_object_id=JobModel.objects.last().pk,
        )

        with self.assertRaises(ValidationError) as cm:
            approval_workflow.save()

        self.assertIn(
            f"The content type {approval_workflow.object_under_review_content_type} of "
            f"the object under review does not match the content type {approval_workflow_definition.model_content_type} of the approval workflow definition.",
            str(cm.exception),
        )

    def test_is_canceled(self):
        with self.subTest("return False if Approval is not canceled"):
            for state in [
                ApprovalWorkflowStateChoices.PENDING,
                ApprovalWorkflowStateChoices.APPROVED,
                ApprovalWorkflowStateChoices.DENIED,
            ]:
                self.approval_workflow.current_state = state
                self.approval_workflow.save()
                self.assertFalse(self.approval_workflow.is_canceled)

        with self.subTest("return True if Approval is canceled"):
            self.approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
            self.approval_workflow.save()
            self.assertTrue(self.approval_workflow.is_canceled)

    def test_is_active(self):
        with self.subTest("return False if Approval is not in pending state"):
            for state in [
                ApprovalWorkflowStateChoices.APPROVED,
                ApprovalWorkflowStateChoices.DENIED,
                ApprovalWorkflowStateChoices.CANCELED,
            ]:
                self.approval_workflow.current_state = state
                self.approval_workflow.save()
                self.assertFalse(self.approval_workflow.is_active)

        with self.subTest("return True if Approval is in pending state"):
            self.approval_workflow.current_state = ApprovalWorkflowStateChoices.PENDING
            self.approval_workflow.save()
            self.assertTrue(self.approval_workflow.is_active)

    @mock.patch("nautobot.extras.models.jobs.ScheduledJob.on_workflow_canceled")
    def test_cancel_approval_workflow_for_scheduledjob(self, mock_on_workflow_canceled):
        # check if all stages are in pending state
        self.assertEqual(
            self.approval_workflow.approval_workflow_stages.count(),
            self.approval_workflow.approval_workflow_stages.filter(state=ApprovalWorkflowStateChoices.PENDING).count(),
        )
        # save number of resposnes before cancel action
        responses_count = ApprovalWorkflowStageResponse.objects.filter(
            approval_workflow_stage__approval_workflow=self.approval_workflow
        ).count()

        # do cancel approval workflow
        self.approval_workflow.cancel(user=self.users[0])
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.CANCELED)
        mock_on_workflow_canceled.assert_called_once_with(self.approval_workflow)

        # check if cancel action doesn't change anything in ApprovalWorkfloStages and ApprovalWorkflowStageResponse
        self.assertEqual(
            self.approval_workflow.approval_workflow_stages.count(),
            self.approval_workflow.approval_workflow_stages.filter(state=ApprovalWorkflowStateChoices.CANCELED).count(),
        )
        self.assertEqual(
            responses_count,
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage__approval_workflow=self.approval_workflow
            ).count(),
        )

    @mock.patch("nautobot.extras.models.jobs.ScheduledJob.on_workflow_canceled")
    def test_cancel_approval_workflow_for_scheduledjob_with_approved_stage(self, mock_on_workflow_canceled):
        done_state = ApprovalWorkflowStateChoices.APPROVED
        # check if all stages are in pending state
        self.assertEqual(
            self.approval_workflow.approval_workflow_stages.count(),
            self.approval_workflow.approval_workflow_stages.filter(state=ApprovalWorkflowStateChoices.PENDING).count(),
        )
        pending_stage = self.approval_workflow.active_stage
        pending_stage.state = done_state
        pending_stage.save()
        # check if 2 stages are in pending state
        self.assertEqual(
            2,
            self.approval_workflow.approval_workflow_stages.filter(state=ApprovalWorkflowStateChoices.PENDING).count(),
        )
        # check if 1 stages are in approved state
        self.assertEqual(1, self.approval_workflow.approval_workflow_stages.filter(state=done_state).count())
        # save number of resposnes before cancel action
        responses_count = ApprovalWorkflowStageResponse.objects.filter(
            approval_workflow_stage__approval_workflow=self.approval_workflow
        ).count()

        # do cancel approval workflow
        self.approval_workflow.cancel(user=self.users[0], comments="Cancel this.")
        self.assertEqual(self.approval_workflow.current_state, ApprovalWorkflowStateChoices.CANCELED)
        mock_on_workflow_canceled.assert_called_once_with(self.approval_workflow)

        # check if 2 stages are in canceled state
        self.assertEqual(
            2,
            self.approval_workflow.approval_workflow_stages.filter(state=ApprovalWorkflowStateChoices.CANCELED).count(),
        )
        # check if 1 stages are in approved state
        self.assertEqual(1, self.approval_workflow.approval_workflow_stages.filter(state=done_state).count())
        # check if cancel action add one ApprovalWorkflowStageResponse
        self.assertEqual(
            responses_count + 1,
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage__approval_workflow=self.approval_workflow
            ).count(),
        )
        self.assertTrue(
            ApprovalWorkflowStageResponse.objects.filter(user=self.users[0], comments="Cancel this.").exists(),
        )


class ArchivedObjectChangeTest(ModelTestCases.BaseModelTestCase):
    model = ArchivedObjectChange

    @expectedFailure
    def test_get_docs_url(self):
        """Docs are not yet added for this model."""
        super().test_get_docs_url()

    def test_related_changes_methods_return_none_when_no_relevant_records(self):
        oldest = ArchivedObjectChange.objects.last()
        self.assertIsNotNone(oldest)
        self.assertIsNone(oldest.get_prev_change())
        newest = ArchivedObjectChange.objects.first()
        self.assertIsNotNone(newest)
        self.assertIsNone(newest.get_next_change())

    def test_related_changes_methods_work_correctly(self):
        center = ArchivedObjectChange.objects.filter(action=ObjectChangeActionChoices.ACTION_UPDATE).last()
        related = []
        for offset in (timedelta(seconds=-2), timedelta(seconds=-1), timedelta(seconds=1), timedelta(seconds=2)):
            related.append(
                ArchivedObjectChange.objects.create(
                    time=center.time + offset,
                    user_name=center.user_name,
                    request_id=uuid.uuid4(),
                    action=ObjectChangeActionChoices.ACTION_UPDATE,
                    changed_object_type_id=center.changed_object_type_id,
                    changed_object_id=center.changed_object_id,
                    object_repr="Related change",
                    object_data=None,
                    object_data_v2=center.object_data,
                )
            )

        # Unfiltered by user
        self.assertEqual(related[0].get_next_change(), related[1])
        self.assertEqual(related[1].get_prev_change(), related[0])
        self.assertEqual(related[1].get_next_change(), center)
        self.assertEqual(center.get_prev_change(), related[1])
        self.assertEqual(center.get_next_change(), related[2])
        self.assertEqual(related[2].get_prev_change(), center)
        self.assertEqual(related[2].get_next_change(), related[3])
        self.assertEqual(related[3].get_prev_change(), related[2])

        # Filtered by user
        self.user = User.objects.create_user(username="nautobotuser")
        self.add_permissions(
            "extras.view_archivedobjectchange", constraints={"pk__in": [related[0].pk, center.pk, related[3].pk]}
        )
        self.assertEqual(related[0].get_next_change(user=self.user), center)
        self.assertEqual(center.get_prev_change(user=self.user), related[0])
        self.assertEqual(center.get_next_change(user=self.user), related[3])
        self.assertEqual(related[3].get_prev_change(user=self.user), center)

    def test_diff_methods_work(self):
        created = ArchivedObjectChange.objects.filter(action=ObjectChangeActionChoices.ACTION_CREATE).last()
        self.assertIsNotNone(created)
        snapshots = created.get_snapshots()
        self.assertIsNone(snapshots["prechange"])
        self.assertIsNotNone(snapshots["postchange"])
        self.assertIsNotNone(snapshots["differences"])

        deleted = ArchivedObjectChange.objects.filter(action=ObjectChangeActionChoices.ACTION_DELETE).first()
        self.assertIsNotNone(deleted)
        snapshots = deleted.get_snapshots()
        self.assertIsNotNone(snapshots["prechange"])
        self.assertIsNone(snapshots["postchange"])
        self.assertIsNotNone(snapshots["differences"])


class ComputedFieldTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `ComputedField` Model
    """

    model = ComputedField

    def setUp(self):
        self.good_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="good_computed_field",
            label="Good Computed Field",
            template="{{ obj.name }} is awesome!",
            fallback_value="This template has errored",
            weight=100,
        )
        self.bad_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="bad_computed_field",
            label="Bad Computed Field",
            template="{{ not_in_context | not_a_filter }} is horrible!",
            fallback_value="An error occurred while rendering this template.",
            weight=50,
        )
        self.evil_computed_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Secret),
            key="evil_computed_field",
            label="Evil Computed Field",
            template="{{ obj.get_value() }}",
            weight=666,
        )
        self.blank_fallback_value = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="blank_fallback_value",
            label="Blank Fallback Value",
            template="{{ obj.location }}",
            weight=50,
        )
        self.location1 = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        self.secret = Secret.objects.create(
            name="Environment Variable Secret",
            provider="environment-variable",
            parameters={"variable": "NAUTOBOT_ROOT"},
        )
        self.secrets_group = SecretsGroup.objects.create(name="Group of Secrets")
        SecretsGroupAssociation.objects.create(
            secrets_group=self.secrets_group,
            secret=self.secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )

        # Template strings for validation testing (cannot be saved due to syntax errors)
        self.invalid_template_unclosed_bracket = "{{ obj.name }"
        self.invalid_template_unknown_tag = "{% unknowntag %}{{ obj.name }}{% endunknowntag %}"

    def test_render_method(self):
        rendered_value = self.good_computed_field.render(context={"obj": self.location1})
        self.assertEqual(rendered_value, f"{self.location1.name} is awesome!")

    def test_render_method_undefined_error(self):
        rendered_value = self.blank_fallback_value.render(context={"obj": self.location1})
        self.assertEqual(rendered_value, "")

    def test_render_method_bad_template(self):
        rendered_value = self.bad_computed_field.render(context={"obj": self.location1})
        self.assertEqual(rendered_value, self.bad_computed_field.fallback_value)

    def test_render_method_evil_template(self):
        rendered_value = self.evil_computed_field.render(context={"obj": self.secret})
        self.assertEqual(rendered_value, "")
        self.evil_computed_field.template = "{{ obj.secrets_groups.first().get_secret_value('Generic', 'secret') }}"
        rendered_value = self.evil_computed_field.render(context={"obj": self.secret})
        self.assertEqual(rendered_value, "")

    def test_render_method_blocks_sandbox_escape_gadgets(self):
        """Integration regression for GHSA-2v7j-x3g6-qj94: the sandbox-escape gadgets are blocked end to end.

        Exercises the full ComputedField.render() path (not just render_jinja2), which swallows the
        SecurityError and returns fallback_value, proving no DB contents are rendered.
        """
        fallback = "BLOCKED"
        gadget_field = ComputedField.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            key="sandbox_escape_gadget",
            label="Sandbox Escape Gadget",
            fallback_value=fallback,
            weight=51,
        )
        for template in [
            # QuerySet.extra() raw-SQL injection. Harmless `SELECT 1`: extra() is refused at attribute
            # access before any SQL runs, so this asserts the block without being a drop-in exploit.
            "{{ obj.status.content_types.all().extra(select={'zz': '(SELECT 1)'}).values('zz')[:1]|list }}",
            # ContentType.model_class() pivot to an arbitrary model's unrestricted manager.
            "{{ obj.status.content_types.all().first().model_class().objects.count() }}",
            # ContentType.get_all_objects_for_this_type() pivot (bypasses the model-class guard).
            "{{ obj.status.content_types.all().first().get_all_objects_for_this_type().count() }}",
        ]:
            with self.subTest(template=template):
                gadget_field.template = template
                self.assertEqual(gadget_field.render(context={"obj": self.location1}), fallback)

    def test_clean_invalid_serialized_type(self):
        cpf = ComputedField(
            label="Test",
            key="test",
            template="{{obj}}",
            content_type=ContentType.objects.create(app_label="nosuchapp", model="nosuchmodel"),
            context_source=TemplateContextSourceChoices.SERIALIZED,
        )
        with self.assertRaisesRegex(ValidationError, "Could not resolve the model"):
            cpf.clean()

        cpf.content_type = ContentType.objects.get_for_model(Constance)
        with self.assertRaisesRegex(ValidationError, "No REST API serializer found"):
            cpf.clean()

    def test_check_if_key_is_graphql_safe(self):
        """
        Check the GraphQL validation method on CustomField Key Attribute.
        """
        # Check if it catches the cpf.key starting with a digit.
        cpf1 = ComputedField(
            label="Test 1",
            key="12_test_1",
            template="{{obj}}",
            content_type=ContentType.objects.get_for_model(Device),
        )
        with self.assertRaises(ValidationError) as error:
            cpf1.save()
        self.assertIn(
            "This key is not Python/GraphQL safe. Please do not start the key with a digit and do not use hyphens or whitespace",
            str(error.exception),
        )
        # Check if it catches the cpf.key with whitespace.
        cpf1.key = "test 1"
        with self.assertRaises(ValidationError) as error:
            cpf1.save()
        self.assertIn(
            "This key is not Python/GraphQL safe. Please do not start the key with a digit and do not use hyphens or whitespace",
            str(error.exception),
        )
        # Check if it catches the cpf.key with hyphens.
        cpf1.key = "test-1-computed-field"
        with self.assertRaises(ValidationError) as error:
            cpf1.save()
        self.assertIn(
            "This key is not Python/GraphQL safe. Please do not start the key with a digit and do not use hyphens or whitespace",
            str(error.exception),
        )
        # Check if it catches the cpf.key with special characters
        cpf1.key = "test_1_computed_f)(&d"
        with self.assertRaises(ValidationError) as error:
            cpf1.save()
        self.assertIn(
            "This key is not Python/GraphQL safe. Please do not start the key with a digit and do not use hyphens or whitespace",
            str(error.exception),
        )

    def test_template_validation_invalid_syntax(self):
        """
        Test that ComputedField with invalid Jinja2 template syntax raises ValidationError.
        """
        # Invalid template with syntax error - unclosed bracket
        invalid_computed_field = ComputedField(
            label="Invalid Template Test",
            key="invalid_template_test",
            template=self.invalid_template_unclosed_bracket,
            content_type=ContentType.objects.get_for_model(Device),
        )

        with self.assertRaises(ValidationError) as context:
            invalid_computed_field.full_clean()

        # Check that the error message contains template-specific information
        error_dict = context.exception.error_dict
        self.assertIn("template", error_dict)
        self.assertIn("Template syntax error", str(error_dict["template"][0]))
        self.assertIn("line", str(error_dict["template"][0]))

    def test_template_validation_invalid_tag(self):
        """
        Test that ComputedField with invalid Jinja2 tag raises ValidationError.
        """
        # Invalid template with unknown tag
        invalid_computed_field = ComputedField(
            label="Invalid Tag Test",
            key="invalid_tag_test",
            template=self.invalid_template_unknown_tag,
            content_type=ContentType.objects.get_for_model(Device),
        )

        with self.assertRaises(ValidationError) as context:
            invalid_computed_field.full_clean()

        # Check that the error message contains template-specific information
        error_dict = context.exception.error_dict
        self.assertIn("template", error_dict)
        self.assertIn("Template syntax error", str(error_dict["template"][0]))

    def test_bulk_create_valid_templates(self):
        """Test that bulk_create works with valid templates."""
        valid_fields = [
            ComputedField(
                label="Bulk Test 1",
                key="bulk_test_1",
                template="{{ obj.name }} - Test 1",
                content_type=ContentType.objects.get_for_model(Device),
            ),
            ComputedField(
                label="Bulk Test 2",
                key="bulk_test_2",
                template="{{ obj.id }} - Test 2",
                content_type=ContentType.objects.get_for_model(Device),
            ),
        ]

        # Should not raise ValidationError
        created_fields = ComputedField.objects.bulk_create(valid_fields)
        self.assertEqual(len(created_fields), 2)

    def test_bulk_create_invalid_templates(self):
        """Test that bulk_create fails with invalid templates and reports all errors."""
        invalid_fields = [
            ComputedField(
                label="Invalid Test 1",
                key="invalid_test_1",
                template=self.invalid_template_unclosed_bracket,
                content_type=ContentType.objects.get_for_model(Device),
            ),
            ComputedField(
                label="Invalid Test 2",
                key="invalid_test_2",
                template=self.invalid_template_unknown_tag,
                content_type=ContentType.objects.get_for_model(Device),
            ),
        ]

        with self.assertRaises(ValidationError) as context:
            ComputedField.objects.bulk_create(invalid_fields)

        # Check that both errors are reported
        error_message = str(context.exception)
        self.assertIn("Template validation failed", error_message)
        self.assertIn("Invalid Test 1", error_message)
        self.assertIn("Invalid Test 2", error_message)

    def test_bulk_update_template_field(self):
        """Test that bulk_update validates templates when template field is updated."""
        # Create valid objects first
        valid_fields = [
            ComputedField(
                label="Update Test 1",
                key="update_test_1",
                template="{{ obj.name }}",
                content_type=ContentType.objects.get_for_model(Device),
            ),
            ComputedField(
                label="Update Test 2",
                key="update_test_2",
                template="{{ obj.id }}",
                content_type=ContentType.objects.get_for_model(Device),
            ),
        ]
        created_fields = ComputedField.objects.bulk_create(valid_fields)

        # Update with invalid templates
        for field in created_fields:
            field.template = self.invalid_template_unclosed_bracket

        with self.assertRaises(ValidationError) as context:
            ComputedField.objects.bulk_update(created_fields, ["template"])

        # Check that validation error occurred
        error_message = str(context.exception)
        self.assertIn("Template validation failed", error_message)
        self.assertIn("Update Test 1", error_message)
        self.assertIn("Update Test 2", error_message)

    def test_bulk_update_non_template_field(self):
        """Test that bulk_update skips template validation when template field is not updated."""
        # Create a field with invalid template (bypassing validation for this test)
        field = ComputedField(
            label="Non-template Update Test",
            key="non_template_update_test",
            template="{{ obj.name }}",  # Start with valid template
            content_type=ContentType.objects.get_for_model(Device),
        )
        field.save()

        # Manually set invalid template (simulating existing invalid data)
        ComputedField.objects.filter(pk=field.pk).update(template=self.invalid_template_unclosed_bracket)
        field.refresh_from_db()

        # Update only the label field - should not trigger template validation
        field.label = "Updated Label"
        try:
            ComputedField.objects.bulk_update([field], ["label"])
        except ValidationError:
            self.fail("bulk_update should not validate templates when template field is not being updated")

    def test_bulk_create_mixed_valid_invalid(self):
        """Test that bulk_create fails when mixing valid and invalid templates."""
        mixed_fields = [
            ComputedField(
                label="Valid Mixed Test",
                key="valid_mixed_test",
                template="{{ obj.name }} - Valid",
                content_type=ContentType.objects.get_for_model(Device),
            ),
            ComputedField(
                label="Invalid Mixed Test",
                key="invalid_mixed_test",
                template=self.invalid_template_unclosed_bracket,
                content_type=ContentType.objects.get_for_model(Device),
            ),
        ]

        with self.assertRaises(ValidationError) as context:
            ComputedField.objects.bulk_create(mixed_fields)

        # Check that the invalid object is reported but valid one is not
        error_message = str(context.exception)
        self.assertIn("Template validation failed", error_message)
        self.assertIn("Invalid Mixed Test", error_message)
        # Valid object should not appear in error message
        self.assertNotIn("Valid Mixed Test", error_message)

        # Verify no objects were created (all-or-nothing behavior)
        self.assertFalse(ComputedField.objects.filter(key="valid_mixed_test").exists())
        self.assertFalse(ComputedField.objects.filter(key="invalid_mixed_test").exists())

    def test_bulk_update_mixed_valid_invalid(self):
        """Test that bulk_update fails when mixing valid and invalid template updates."""
        # Create valid objects first
        valid_fields = [
            ComputedField(
                label="Valid Update Mixed",
                key="valid_update_mixed",
                template="{{ obj.name }}",
                content_type=ContentType.objects.get_for_model(Device),
            ),
            ComputedField(
                label="Invalid Update Mixed",
                key="invalid_update_mixed",
                template="{{ obj.id }}",
                content_type=ContentType.objects.get_for_model(Device),
            ),
        ]
        created_fields = ComputedField.objects.bulk_create(valid_fields)

        # Update: one with valid template, one with invalid
        created_fields[0].template = "{{ obj.name }} - Updated Valid"  # Valid
        created_fields[1].template = self.invalid_template_unclosed_bracket  # Invalid

        with self.assertRaises(ValidationError) as context:
            ComputedField.objects.bulk_update(created_fields, ["template"])

        # Check that only the invalid object is reported
        error_message = str(context.exception)
        self.assertIn("Template validation failed", error_message)
        self.assertIn("Invalid Update Mixed", error_message)
        # Valid object should not appear in error message
        self.assertNotIn("Valid Update Mixed", error_message)

        # Verify templates were not updated (all-or-nothing behavior)
        created_fields[0].refresh_from_db()
        created_fields[1].refresh_from_db()
        self.assertEqual(created_fields[0].template, "{{ obj.name }}")  # Original template
        self.assertEqual(created_fields[1].template, "{{ obj.id }}")  # Original template


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class ComputedFieldContextSourceTest(TestCase):
    """Tests for the `context_source` and `context_depth` of a `ComputedField`."""

    def setUp(self):
        super().setUp()
        self.location = Location.objects.first()
        self.location_ct = ContentType.objects.get_for_model(Location)

    def test_clean_validates_context_depth(self):
        requires_serialized = "A context depth greater than 0 requires the serialized context source."
        too_deep = "The context depth may not be greater than 1."
        for context_source, context_depth, errors in (
            (TemplateContextSourceChoices.INSECURE, 1, [requires_serialized]),
            (TemplateContextSourceChoices.SERIALIZED, 2, [too_deep]),
            (TemplateContextSourceChoices.INSECURE, 2, [requires_serialized, too_deep]),
            (TemplateContextSourceChoices.SERIALIZED, 1, []),
        ):
            with self.subTest(context_source=context_source, context_depth=context_depth):
                computed_field = ComputedField(
                    content_type=self.location_ct,
                    label="Depth Test",
                    template="{{ obj.name }}",
                    context_source=context_source,
                    context_depth=context_depth,
                )
                if not errors:
                    computed_field.clean()
                else:
                    with self.assertRaises(ValidationError) as context:
                        computed_field.clean()
                    self.assertEqual(context.exception.message_dict, {"context_depth": errors})

    def test_render_passes_object_as_context_source_selects(self):
        computed_field = ComputedField.objects.create(
            content_type=self.location_ct, label="Is Mapping", template="{{ obj is mapping }}|{{ obj.name }}"
        )
        self.assertEqual(computed_field.render({"obj": self.location}), f"False|{self.location.name}")

        computed_field.context_source = TemplateContextSourceChoices.SERIALIZED
        computed_field.validated_save()
        self.assertEqual(computed_field.render({"obj": self.location}), f"True|{self.location.name}")

    def test_serialized_render_applies_user_permissions_to_related_objects(self):
        computed_field = ComputedField.objects.create(
            content_type=self.location_ct,
            label="Status Name",
            template="{{ obj.status.name }}",
            context_source=TemplateContextSourceChoices.SERIALIZED,
            context_depth=1,
        )
        with self.subTest("no user"):
            self.assertEqual(computed_field.render({"obj": self.location}), "")
        with self.subTest("user without permission to view the status"):
            self.assertEqual(computed_field.render({"obj": self.location}, user=self.user), "")
        with self.subTest("user with permission to view the status"):
            self.add_permissions("extras.view_status")
            # A new instance, as the permission backend caches each user's permissions on the instance.
            user = get_user_model().objects.get(pk=self.user.pk)
            self.assertEqual(computed_field.render({"obj": self.location}, user=user), self.location.status.name)

    def test_rest_api_renders_computed_fields_for_requesting_user(self):
        ComputedField.objects.create(
            content_type=self.location_ct,
            key="status_name",
            label="Status Name",
            template="{{ obj.status.name }}",
            context_source=TemplateContextSourceChoices.SERIALIZED,
            context_depth=1,
        )
        self.add_permissions("dcim.view_location")
        url = reverse("dcim-api:location-detail", kwargs={"pk": self.location.pk}) + "?include=computed_fields"

        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertEqual(response.json()["computed_fields"]["status_name"], "")

        self.add_permissions("extras.view_status")
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertEqual(response.json()["computed_fields"]["status_name"], self.location.status.name)


class ConfigContextTest(ModelTestCases.BaseModelTestCase):
    """
    These test cases deal with the weighting, ordering, and deep merge logic of config context data.

    It also ensures the various config context querysets are consistent.
    """

    model = ConfigContext

    @classmethod
    def setUpTestData(cls):
        cls.manufacturer = Manufacturer.objects.first()
        cls.devicefamily = DeviceFamily.objects.create(name="Device Family 1")
        cls.devicetype = DeviceType.objects.create(
            manufacturer=cls.manufacturer, model="Device Type 1", device_family=cls.devicefamily
        )
        cls.devicerole = Role.objects.get_for_model(Device).first()
        root_location_type = LocationType.objects.create(name="Root Location Type")
        parent_location_type = LocationType.objects.create(name="Parent Location Type", parent=root_location_type)
        location_type = LocationType.objects.create(name="Location Type 1", parent=parent_location_type)
        location_status = Status.objects.get_for_model(Location).first()
        cls.root_location = Location.objects.create(
            name="Root Location", location_type=root_location_type, status=location_status
        )
        cls.parent_location = Location.objects.create(
            name="Parent Location", location_type=parent_location_type, status=location_status, parent=cls.root_location
        )
        cls.location = Location.objects.create(
            name="Location 1", location_type=location_type, status=location_status, parent=cls.parent_location
        )
        cls.platform = Platform.objects.first()
        cls.tenant = Tenant.objects.first()
        cls.tenantgroup = cls.tenant.tenant_group
        cls.child_tenant = Tenant.objects.filter(tenant_group__isnull=False, tenant_group__parent__isnull=False).first()
        cls.parent_tenantgroup = cls.child_tenant.tenant_group.parent
        cls.child_tenantgroup = cls.child_tenant.tenant_group
        cls.tag, cls.tag2 = Tag.objects.get_for_model(Device)[:2]
        cls.dynamic_groups = DynamicGroup.objects.create(
            name="Dynamic Group",
            content_type=ContentType.objects.get_for_model(Device),
            filter={"name": ["Device 1", "Device 2"]},
        )
        cls.dynamic_group_2 = DynamicGroup.objects.create(
            name="Dynamic Group 2",
            content_type=ContentType.objects.get_for_model(Device),
            filter={"name": ["Device 2"]},
        )
        cls.vm_dynamic_group = DynamicGroup.objects.create(
            name="VM Dynamic Group",
            content_type=ContentType.objects.get_for_model(VirtualMachine),
            filter={"name": ["VM 1"]},
        )

        cls.device_status = Status.objects.get_for_model(Device).first()
        cls.device = Device.objects.create(
            name="Device 1",
            device_type=cls.devicetype,
            role=cls.devicerole,
            location=cls.location,
            status=cls.device_status,
        )

        ConfigContext.objects.create(name="context 1", weight=100, data={"a": 123, "b": 456, "c": 777})

    def test_higher_weight_wins(self):
        ConfigContext.objects.create(name="context 2", weight=99, data={"a": 123, "b": 456, "c": 789})

        expected_data = {"a": 123, "b": 456, "c": 777}
        self.assertEqual(self.device.get_config_context(), expected_data)

    def test_name_ordering_after_weight(self):
        ConfigContext.objects.create(name="context 2", weight=100, data={"a": 123, "b": 456, "c": 789})

        expected_data = {"a": 123, "b": 456, "c": 789}
        self.assertEqual(self.device.get_config_context(), expected_data)

    def test_name_uniqueness(self):
        """
        Verify that two ConfigContexts cannot share the same name (GitHub issue #431).
        """
        with self.assertRaises(ValidationError):
            duplicate_context = ConfigContext(name="context 1", weight=200, data={"c": 666})
            duplicate_context.validated_save()

        # If a different context is owned by a GitRepository, it's still considered a duplicate as of 2.0
        repo = GitRepository(
            name="Test Git Repository",
            slug="test_git_repo",
            remote_url="http://localhost/git.git",
        )
        repo.validated_save()

        with self.assertRaises(ValidationError):
            nonduplicate_context = ConfigContext(name="context 1", weight=300, data={"a": "22"}, owner=repo)
            nonduplicate_context.validated_save()

    def test_annotation_same_as_get_for_object(self):
        """
        This test incorporates features from all of the above tests cases to ensure
        the annotate_config_context_data() and get_for_object() queryset methods are the same.
        """
        ConfigContext.objects.create(name="context 2", weight=99, data={"a": 123, "b": 456, "c": 789})
        ConfigContext.objects.create(name="context 3", weight=98, data={"d": 1})
        ConfigContext.objects.create(name="context 4", weight=98, data={"d": 2})

        annotated_queryset = Device.objects.filter(name=self.device.name).annotate_config_context_data()
        self.assertEqual(self.device.get_config_context(), annotated_queryset[0].get_config_context())

    def test_annotation_same_as_get_for_object_device_relations(self):
        location_context = ConfigContext.objects.create(name="location", weight=100, data={"location": 1})
        location_context.locations.add(self.location)
        platform_context = ConfigContext.objects.create(name="platform", weight=100, data={"platform": 1})
        platform_context.platforms.add(self.platform)
        tenant_group_context = ConfigContext.objects.create(name="tenant group", weight=100, data={"tenant_group": 1})
        tenant_group_context.tenant_groups.add(self.tenantgroup)
        tenant_context = ConfigContext.objects.create(name="tenant", weight=100, data={"tenant": 1})
        tenant_context.tenants.add(self.tenant)
        tag_context = ConfigContext.objects.create(name="tag", weight=100, data={"tag": 1})
        tag_context.tags.add(self.tag)
        dynamic_group_context = ConfigContext.objects.create(
            name="dynamic group", weight=100, data={"dynamic_group": 1}
        )
        dynamic_group_context.dynamic_groups.add(self.dynamic_groups)
        cluster_group = ClusterGroup.objects.create(name="Cluster Group")
        cluster_group_context = ConfigContext.objects.create(
            name="cluster group", weight=100, data={"cluster_group": 1}
        )
        cluster_group_context.cluster_groups.add(cluster_group)
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(
            name="Cluster",
            cluster_group=cluster_group,
            cluster_type=cluster_type,
            location=self.location,
            tenant=self.tenant,
        )
        cluster_context = ConfigContext.objects.create(name="cluster", weight=100, data={"cluster": 1})
        cluster_context.clusters.add(cluster)

        device = Device.objects.create(
            name="Device 2",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )
        device.tags.add(self.tag)
        device.clusters.add(cluster)

        annotated_queryset = Device.objects.filter(name=device.name).annotate_config_context_data()
        device_context = device.get_config_context()
        self.assertEqual(device_context, annotated_queryset[0].get_config_context())
        for key in [
            "location",
            "platform",
            "tenant_group",
            "tenant",
            "tag",
            "dynamic_group",
            "cluster_group",
            "cluster",
        ]:
            self.assertIn(key, device_context)
        # Add a device type constraint that does not match the device in question to the location config context
        # And make sure that location_context is not applied to it anymore.
        no_match_device_type = DeviceType.objects.exclude(pk=self.devicetype.pk).first()
        location_context.device_types.add(no_match_device_type)
        device_context = device.get_config_context()
        self.assertNotIn("location", device_context)

    def test_annotation_same_as_get_for_object_device_relations_in_child_locations(self):
        location_context = ConfigContext.objects.create(name="root-location", weight=100, data={"location-1": 1})
        location_context.locations.add(self.root_location)
        location_context = ConfigContext.objects.create(name="parent-location", weight=100, data={"location-2": 2})
        location_context.locations.add(self.parent_location)
        location_context = ConfigContext.objects.create(name="location", weight=100, data={"location-3": 3})
        location_context.locations.add(self.location)
        device = Device.objects.create(
            name="Child Location Device",
            location=self.location,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )

        device_context = device.get_config_context()
        annotated_queryset = Device.objects.filter(name=device.name).annotate_config_context_data()
        self.assertEqual(device_context, annotated_queryset[0].get_config_context())

        for key in ["location-1", "location-2", "location-3"]:
            self.assertIn(key, device_context)

    def test_annotation_same_as_get_for_object_device_relations_in_child_tenant_groups(self):
        tenant_group_context = ConfigContext.objects.create(
            name="parent_tenant_group", weight=100, data={"parent-group-1": 1}
        )
        tenant_group_context.tenant_groups.add(self.parent_tenantgroup)
        tenant_group_context = ConfigContext.objects.create(
            name="child_tenant_group", weight=100, data={"child-group-1": 2}
        )
        tenant_group_context.tenant_groups.add(self.child_tenantgroup)
        tenant_context = ConfigContext.objects.create(name="child_tenant", weight=100, data={"child-tenant-1": 3})
        tenant_context.tenants.add(self.child_tenant)
        device = Device.objects.create(
            name="Child Tenant Device",
            location=self.location,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
            tenant=self.child_tenant,
        )

        device_context = device.get_config_context()
        annotated_queryset = Device.objects.filter(name=device.name).annotate_config_context_data()
        self.assertEqual(device_context, annotated_queryset[0].get_config_context())

        for key in ["parent-group-1", "child-group-1", "child-tenant-1"]:
            self.assertIn(key, device_context)

    def test_annotation_same_as_get_for_object_virtualmachine_relations(self):
        location_context = ConfigContext.objects.create(name="location", weight=100, data={"location": 1})
        location_context.locations.add(self.location)
        platform_context = ConfigContext.objects.create(name="platform", weight=100, data={"platform": 1})
        platform_context.platforms.add(self.platform)
        tenant_group_context = ConfigContext.objects.create(name="tenant group", weight=100, data={"tenant_group": 1})
        tenant_group_context.tenant_groups.add(self.tenantgroup)
        tenant_context = ConfigContext.objects.create(name="tenant", weight=100, data={"tenant": 1})
        tenant_context.tenants.add(self.tenant)
        tag_context = ConfigContext.objects.create(name="tag", weight=100, data={"tag": 1})
        tag_context.tags.add(self.tag)
        cluster_group = ClusterGroup.objects.create(name="Cluster Group")
        cluster_group_context = ConfigContext.objects.create(
            name="cluster group", weight=100, data={"cluster_group": 1}
        )
        cluster_group_context.cluster_groups.add(cluster_group)
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(
            name="Cluster",
            cluster_group=cluster_group,
            cluster_type=cluster_type,
            location=self.location,
            tenant=self.tenant,
        )
        cluster_context = ConfigContext.objects.create(name="cluster", weight=100, data={"cluster": 1})
        cluster_context.clusters.add(cluster)
        dynamic_group_context = ConfigContext.objects.create(
            name="vm dynamic group", weight=100, data={"vm_dynamic_group": 1}
        )
        dynamic_group_context.dynamic_groups.add(self.vm_dynamic_group)

        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        virtual_machine = VirtualMachine.objects.create(
            name="VM 1",
            cluster=cluster,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=vm_status,
        )
        virtual_machine.tags.add(self.tag)

        annotated_queryset = VirtualMachine.objects.filter(name=virtual_machine.name).annotate_config_context_data()
        vm_context = virtual_machine.get_config_context()

        self.assertEqual(vm_context, annotated_queryset[0].get_config_context())
        for key in [
            "location",
            "platform",
            "tenant_group",
            "tenant",
            "tag",
            "cluster_group",
            "cluster",
            "vm_dynamic_group",
        ]:
            self.assertIn(key, vm_context)
        # Add a platform constraint that does not match the device in question to the location config context
        # And make sure that location_context is not applied to it anymore.
        no_match_platform = Platform.objects.exclude(pk=self.platform.pk).first()
        location_context.platforms.add(no_match_platform)
        device_context = virtual_machine.get_config_context()
        self.assertNotIn("location", device_context)

    def test_annotation_same_as_get_for_object_virtualmachine_relations_in_child_locations(self):
        location_context = ConfigContext.objects.create(name="root-location", weight=100, data={"location-1": 1})
        location_context.locations.add(self.root_location)
        location_context = ConfigContext.objects.create(name="parent-location", weight=100, data={"location-2": 2})
        location_context.locations.add(self.parent_location)
        location_context = ConfigContext.objects.create(name="location", weight=100, data={"location-3": 3})
        location_context.locations.add(self.location)
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        cluster_group = ClusterGroup.objects.create(name="Cluster Group")
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(
            name="Cluster",
            cluster_group=cluster_group,
            cluster_type=cluster_type,
            location=self.location,
        )
        virtual_machine = VirtualMachine.objects.create(
            name="Child Location VM",
            cluster=cluster,
            role=self.devicerole,
            status=vm_status,
        )

        annotated_queryset = VirtualMachine.objects.filter(name=virtual_machine.name).annotate_config_context_data()
        vm_context = virtual_machine.get_config_context()

        self.assertEqual(vm_context, annotated_queryset[0].get_config_context())

        for key in [
            "location-1",
            "location-2",
            "location-3",
        ]:
            self.assertIn(key, vm_context)

    def test_annotation_same_as_get_for_object_virtualmachine_relations_in_child_tenant_groups(self):
        tenant_group_context = ConfigContext.objects.create(
            name="parent_tenant_group", weight=100, data={"parent-group-1": 1}
        )
        tenant_group_context.tenant_groups.add(self.parent_tenantgroup)
        tenant_group_context = ConfigContext.objects.create(
            name="child_tenant_group", weight=200, data={"child-group-1": 2}
        )
        tenant_group_context.tenant_groups.add(self.child_tenantgroup)
        tenant_context = ConfigContext.objects.create(name="child_tenant", weight=300, data={"child-tenant-1": 3})
        tenant_context.tenants.add(self.child_tenant)
        vm_status = Status.objects.get_for_model(VirtualMachine).first()
        cluster_group = ClusterGroup.objects.create(name="Cluster Group")
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(
            name="Cluster",
            cluster_group=cluster_group,
            cluster_type=cluster_type,
            location=self.location,
        )
        virtual_machine = VirtualMachine.objects.create(
            name="Child Tenant VM",
            cluster=cluster,
            role=self.devicerole,
            status=vm_status,
            tenant=self.child_tenant,
        )

        annotated_queryset = VirtualMachine.objects.filter(name=virtual_machine.name).annotate_config_context_data()
        vm_context = virtual_machine.get_config_context()

        self.assertEqual(vm_context, annotated_queryset[0].get_config_context())

        for key in [
            "parent-group-1",
            "child-group-1",
            "child-tenant-1",
        ]:
            self.assertIn(key, vm_context)

    def test_multiple_tags_return_distinct_objects(self):
        """
        Tagged items use a generic relationship, which results in duplicate rows being returned when queried.
        This is combatted by by appending distinct() to the config context querysets. This test creates a config
        context assigned to two tags and ensures objects related by those same two tags result in only a single
        config context record being returned.

        See https://github.com/netbox-community/netbox/issues/5314
        """
        tag_context = ConfigContext.objects.create(name="tag", weight=100, data={"tag": 1})
        tag_context.tags.add(self.tag)
        tag_context.tags.add(self.tag2)

        device = Device.objects.create(
            name="Device 3",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )
        device.tags.add(self.tag)
        device.tags.add(self.tag2)

        annotated_queryset = Device.objects.filter(name=device.name).annotate_config_context_data()
        self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 2)  # including one from setUp()
        self.assertEqual(device.get_config_context(), annotated_queryset[0].get_config_context())

    def test_multiple_tags_return_distinct_objects_with_seperate_config_contexts(self):
        """
        Tagged items use a generic relationship, which results in duplicate rows being returned when queried.
        This is combatted by by appending distinct() to the config context querysets. This test creates two config
        contexts assigned to two different tags and ensures objects related by those same two tags result in both
        config context records being returned.

        This test case is seperate from the above in that it deals with multiple config context objects in play.

        See https://github.com/netbox-community/netbox/issues/5387
        """
        tag_context_1 = ConfigContext.objects.create(name="tag-1", weight=100, data={"tag": 1})
        tag_context_1.tags.add(self.tag)
        tag_context_2 = ConfigContext.objects.create(name="tag-2", weight=100, data={"tag": 1})
        tag_context_2.tags.add(self.tag2)

        device = Device.objects.create(
            name="Device 3",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )
        device.tags.add(self.tag)
        device.tags.add(self.tag2)

        annotated_queryset = Device.objects.filter(name=device.name).annotate_config_context_data()
        self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 3)  # including one from setUp()
        self.assertEqual(device.get_config_context(), annotated_queryset[0].get_config_context())

    @override_settings(CONFIG_CONTEXT_DYNAMIC_GROUPS_ENABLED=True)
    def test_dynamic_group_assignment_uniqueness(self):
        """
        Assert that a Device in a given Dynamic Group with a Config Context associated to it
        does not have a Config Context applied that is associated to another Dynamic Group that
        the device is not a member of.
        """

        device2 = Device.objects.create(
            name="Device 2",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )
        dynamic_group_context = ConfigContext.objects.create(
            name="dynamic context 1", weight=100, data={"dynamic_group": "dynamic context 1"}
        )
        dynamic_group_context_2 = ConfigContext.objects.create(
            name="dynamic context 2", weight=100, data={"dynamic_group": "dynamic context 2"}
        )
        dynamic_group_context.dynamic_groups.add(self.dynamic_groups)
        dynamic_group_context_2.dynamic_groups.add(self.dynamic_group_2)

        # Refresh caches
        self.dynamic_groups.update_cached_members()
        self.dynamic_group_2.update_cached_members()

        self.assertIn("dynamic context 1", self.device.get_config_context().values())
        self.assertNotIn("dynamic context 2", self.device.get_config_context().values())
        self.assertIn("dynamic context 2", device2.get_config_context().values())
        self.assertNotIn("dynamic context 1", device2.get_config_context().values())

    def test_multiple_clusters_and_cluster_groups(self):
        """
        Device-to-cluster is a many-to-many relationship since Nautobot 3.0. Make sure things work as expected here.
        """
        cluster_group_1 = ClusterGroup.objects.create(name="Cluster Group 1")
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster_1 = Cluster.objects.create(
            name="Cluster 1",
            cluster_group=cluster_group_1,
            cluster_type=cluster_type,
            location=self.location,
        )
        cluster_group_2 = ClusterGroup.objects.create(name="Cluster Group 2")
        cluster_2 = Cluster.objects.create(
            name="Cluster 2",
            cluster_group=cluster_group_2,
            cluster_type=cluster_type,
            location=self.location,
        )
        cluster_context_1 = ConfigContext.objects.create(name="cluster_1", weight=100, data={"cluster_1": 1})
        cluster_context_1.clusters.add(cluster_1)
        cluster_context_2 = ConfigContext.objects.create(name="cluster_2", weight=200, data={"cluster_2": 2})
        cluster_context_2.clusters.add(cluster_2)
        cluster_context_12 = ConfigContext.objects.create(name="cluster_12", weight=300, data={"cluster_12": [1, 2]})
        cluster_context_12.clusters.add(cluster_1)
        cluster_context_12.clusters.add(cluster_2)
        cluster_group_context_1 = ConfigContext.objects.create(
            name="cluster_group_1", weight=1100, data={"cluster_group_1": 1}
        )
        cluster_group_context_1.cluster_groups.add(cluster_group_1)
        cluster_group_context_2 = ConfigContext.objects.create(
            name="cluster_group_2", weight=1200, data={"cluster_group_2": 2}
        )
        cluster_group_context_2.cluster_groups.add(cluster_group_2)
        cluster_group_context_12 = ConfigContext.objects.create(
            name="cluster_group_12", weight=1300, data={"cluster_group_12": [1, 2]}
        )
        cluster_group_context_12.cluster_groups.add(cluster_group_1)
        cluster_group_context_12.cluster_groups.add(cluster_group_2)

        device = Device.objects.create(
            name="Device Clusters",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=self.devicetype,
        )

        with self.subTest("Device in single cluster"):
            device.clusters.add(cluster_1)

            self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 5)  # including one from setUp()
            context = device.get_config_context()
            self.assertIn("cluster_1", context.keys())
            self.assertNotIn("cluster_2", context.keys())
            self.assertIn("cluster_12", context.keys())
            self.assertIn("cluster_group_1", context.keys())
            self.assertNotIn("cluster_group_2", context.keys())
            self.assertIn("cluster_group_12", context.keys())

        with self.subTest("Device in multiple clusters"):
            device.clusters.add(cluster_2)

            self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 7)  # including one from setUp()
            context = device.get_config_context()
            self.assertIn("cluster_1", context.keys())
            self.assertIn("cluster_2", context.keys())
            self.assertIn("cluster_12", context.keys())
            self.assertIn("cluster_group_1", context.keys())
            self.assertIn("cluster_group_2", context.keys())
            self.assertIn("cluster_group_12", context.keys())

        with self.subTest("Device in single cluster again"):
            device.clusters.remove(cluster_1)

            self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 5)  # including one from setUp()
            context = device.get_config_context()
            self.assertNotIn("cluster_1", context.keys())
            self.assertIn("cluster_2", context.keys())
            self.assertIn("cluster_12", context.keys())
            self.assertNotIn("cluster_group_1", context.keys())
            self.assertIn("cluster_group_2", context.keys())
            self.assertIn("cluster_group_12", context.keys())

        with self.subTest("Device in no clusters"):
            device.clusters.remove(cluster_2)

            self.assertEqual(ConfigContext.objects.get_for_object(device).count(), 1)  # including one from setUp()
            context = device.get_config_context()
            self.assertNotIn("cluster_1", context.keys())
            self.assertNotIn("cluster_2", context.keys())
            self.assertNotIn("cluster_12", context.keys())
            self.assertNotIn("cluster_group_1", context.keys())
            self.assertNotIn("cluster_group_2", context.keys())
            self.assertNotIn("cluster_group_12", context.keys())

    def test_device_family_context(self):
        """
        A config context assigned to the device's DeviceFamily is included in get_config_context().
        """

        # Create a Family-level context
        cc_family = ConfigContext.objects.create(
            name="Device Family 1",
            weight=100,
            data={
                "device_family": "Device Family 1",
            },
        )
        cc_family.device_families.add(self.devicefamily)
        ctx1 = self.device.get_config_context()

        # Create a second device for a negative test and verify that it does NOT receive the family context
        device_type2 = DeviceType.objects.create(manufacturer=self.manufacturer, model="Device Type2")
        device2 = Device.objects.create(
            name="Device 2",
            location=self.location,
            tenant=self.tenant,
            platform=self.platform,
            role=self.devicerole,
            status=self.device_status,
            device_type=device_type2,
        )
        ctx2 = device2.get_config_context()

        self.assertEqual(ctx1.get("device_family"), "Device Family 1")
        self.assertEqual(ctx2.get("device_family"), None)

    def test_get_for_object_inheritance(self):
        """
        Verify that get_for_object handles models inheriting from Device.
        """

        # We use an existing device but mock its model_name to something else, to emulate inheritance.
        with mock.patch.object(self.device._meta, "model_name", "proxy_device"):
            self.assertEqual(self.device._meta.model_name, "proxy_device")
            contexts = ConfigContext.objects.get_for_object(self.device)
            self.assertEqual(contexts.count(), 1)

    def test_annotate_config_context_data_inheritance(self):
        """
        Verify that annotate_config_context_data() works for models inheriting from Device.
        """

        # Mock the model_name at the class level to prove issubclass() is used.
        with mock.patch.object(Device._meta, "model_name", "proxy_device"):
            annotated_device = Device.objects.filter(pk=self.device.pk).annotate_config_context_data().first()
            self.assertEqual(self.device.get_config_context(), annotated_device.get_config_context())


class ConfigContextSchemaTestCase(ModelTestCases.BaseModelTestCase):
    """
    Tests for the ConfigContextSchema model
    """

    model = ConfigContextSchema

    def setUp(self):
        context_data = {"a": 123, "b": "456", "c": "10.7.7.7"}

        # Schemas
        self.schema_validation_pass = ConfigContextSchema.objects.create(
            name="schema-pass",
            data_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "string"},
                    "c": {"type": "string", "format": "ipv4"},
                },
            },
        )
        self.schemas_validation_fail = (
            ConfigContextSchema.objects.create(
                name="schema fail (wrong properties)",
                data_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"foo": {"type": "string"}},
                },
            ),
            ConfigContextSchema.objects.create(
                name="schema fail (wrong type)",
                data_schema={"type": "object", "properties": {"b": {"type": "integer"}}},
            ),
            ConfigContextSchema.objects.create(
                name="schema fail (wrong format)",
                data_schema={"type": "object", "properties": {"b": {"type": "string", "format": "ipv4"}}},
            ),
        )

        # ConfigContext
        self.config_context = ConfigContext.objects.create(name="context 1", weight=101, data=context_data)

        # Device
        status = Status.objects.get_for_model(Device).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(model="device_type", manufacturer=manufacturer)
        device_role = Role.objects.get_for_model(Device).first()
        self.device = Device.objects.create(
            name="device",
            location=location,
            device_type=device_type,
            role=device_role,
            status=status,
            local_config_context_data=context_data,
        )

        # Virtual Machine
        cluster_type = ClusterType.objects.create(name="Cluster Type 1")
        cluster = Cluster.objects.create(name="cluster", cluster_type=cluster_type)
        self.virtual_machine = VirtualMachine.objects.create(
            name="virtual_machine", cluster=cluster, status=status, local_config_context_data=context_data
        )

    def test_existing_config_context_valid_schema_applied(self):
        """
        Given an existing config context object
        And a config context schema object with a json schema
        And the config context context data is valid for the schema
        Assert calling clean on the config context object DOES NOT raise a ValidationError
        """
        self.config_context.config_context_schema = self.schema_validation_pass

        try:
            self.config_context.full_clean()
        except ValidationError:
            self.fail("self.config_context.full_clean() raised ValidationError unexpectedly!")

    def test_existing_config_context_invalid_schema_applied(self):
        """
        Given an existing config context object
        And a config context schema object with a json schema
        And the config context context data is NOT valid for the schema
        Assert calling clean on the config context object DOES raise a ValidationError
        """
        for schema in self.schemas_validation_fail:
            self.config_context.config_context_schema = schema

            with self.assertRaises(ValidationError):
                self.config_context.full_clean()

    def test_existing_config_context_with_no_schema_applied(self):
        """
        Given an existing config context object
        And no schema has been set on the config context object
        Assert calling clean on the config context object DOES NOT raise a ValidationError
        """
        try:
            self.config_context.full_clean()
        except ValidationError:
            self.fail("self.config_context.full_clean() raised ValidationError unexpectedly!")

    def test_existing_device_valid_schema_applied(self):
        """
        Given an existing device object with local_config_context_data
        And a config context schema object with a json schema
        And the device local_config_context_data is valid for the schema
        Assert calling clean on the device object DOES NOT raise a ValidationError
        """
        self.device.local_config_context_schema = self.schema_validation_pass

        try:
            self.device.full_clean()
        except ValidationError:
            self.fail("self.device.full_clean() raised ValidationError unexpectedly!")

    def test_existing_device_invalid_schema_applied(self):
        """
        Given an existing device object with local_config_context_data
        And a config context schema object with a json schema
        And the device local_config_context_data is NOT valid for the schema
        Assert calling clean on the device object DOES raise a ValidationError
        """
        for schema in self.schemas_validation_fail:
            self.device.local_config_context_schema = schema

            with self.assertRaises(ValidationError):
                self.device.full_clean()

    def test_existing_device_with_no_schema_applied(self):
        """
        Given an existing device object
        And no schema has been set on the device object
        Assert calling clean on the device object DOES NOT raise a ValidationError
        """
        try:
            self.device.full_clean()
        except ValidationError:
            self.fail("self.config_context.full_clean() raised ValidationError unexpectedly!")

    def test_existing_virtual_machine_valid_schema_applied(self):
        """
        Given an existing virtual machine object with local_config_context_data
        And a config context schema object with a json schema
        And the virtual machine local_config_context_data is valid for the schema
        Assert calling clean on the virtual machine object DOES NOT raise a ValidationError
        """
        self.virtual_machine.local_config_context_schema = self.schema_validation_pass

        try:
            self.virtual_machine.full_clean()
        except ValidationError:
            self.fail("self.virtual_machine.full_clean() raised ValidationError unexpectedly!")

    def test_existing_virtual_machine_invalid_schema_applied(self):
        """
        Given an existing virtual machine object with local_config_context_data
        And a config context schema object with a json schema
        And the virtual machine local_config_context_data is NOT valid for the schema
        Assert calling clean on the virtual machine object DOES raise a ValidationError
        """
        for schema in self.schemas_validation_fail:
            self.virtual_machine.local_config_context_schema = schema

            with self.assertRaises(ValidationError):
                self.virtual_machine.full_clean()

    def test_existing_virtual_machine_with_no_schema_applied(self):
        """
        Given an existing virtual machine object
        And no schema has been set on the virtual machine object
        Assert calling clean on the virtual machine object DOES NOT raise a ValidationError
        """
        try:
            self.virtual_machine.full_clean()
        except ValidationError:
            self.fail("self.config_context.full_clean() raised ValidationError unexpectedly!")

    def test_invalid_json_schema_is_not_allowed(self):
        """
        Given a config context schema object
        With an invalid JSON schema
        Assert calling clean on the config context schema object raises a ValidationError
        """
        invalid_schema = ConfigContextSchema(
            name="invalid", data_schema={"properties": {"this": "is not a valid json schema"}}
        )

        with self.assertRaises(ValidationError):
            invalid_schema.full_clean()

    def test_json_schema_must_be_an_object(self):
        """
        Given a config context schema object
        With a JSON schema of type object
        Assert calling clean on the config context schema object raises a ValidationError
        """
        invalid_schema = ConfigContextSchema(name="invalid", data_schema=["not an object"])

        with self.assertRaises(ValidationError):
            invalid_schema.full_clean()

    def test_json_schema_must_have_type_set_to_object(self):
        """
        Given a config context schema object
        With a JSON schema with type set to integer
        Assert calling clean on the config context schema object raises a ValidationError
        """
        invalid_schema = ConfigContextSchema(
            name="invalid", data_schema={"type": "integer", "properties": {"a": {"type": "string"}}}
        )

        with self.assertRaises(ValidationError):
            invalid_schema.full_clean()

    def test_json_schema_must_have_type_present(self):
        """
        Given a config context schema object
        With a JSON schema with type not present
        Assert calling clean on the config context schema object raises a ValidationError
        """
        invalid_schema = ConfigContextSchema(name="invalid", data_schema={"properties": {"a": {"type": "string"}}})

        with self.assertRaises(ValidationError):
            invalid_schema.full_clean()

    def test_json_schema_must_have_properties_present(self):
        """
        Given a config context schema object
        With a JSON schema with properties not present
        Assert calling clean on the config context schema object raises a ValidationError
        """
        invalid_schema = ConfigContextSchema(name="invalid", data_schema={"type": "object"})

        with self.assertRaises(ValidationError):
            invalid_schema.full_clean()


class ExportTemplateTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the ExportTemplate model class.
    """

    model = ExportTemplate

    def setUp(self):
        self.device_ct = ContentType.objects.get_for_model(Device)
        ExportTemplate.objects.create(
            content_type=self.device_ct, name="Export Template 1", template_code="hello world"
        )

    def test_render_blocks_sandbox_escape_gadgets(self):
        """Integration regression for GHSA-2v7j-x3g6-qj94 via the ExportTemplate.render() path.

        ExportTemplate injects a live `queryset` into the render context and propagates render errors
        (unlike ComputedField, which swallows them), so a sandbox-escape gadget must raise.
        """
        for template_code in [
            # QuerySet.extra() raw-SQL injection, reached directly off the injected queryset.
            "{{ queryset.extra(select={'z': '(SELECT 1)'}) | list }}",
            # Data-mutating manager method must be refused on the queryset path too.
            "{{ queryset.update(name='pwned') }}",
        ]:
            with self.subTest(template_code=template_code):
                gadget_template = ExportTemplate(
                    content_type=self.device_ct,
                    name="Sandbox Escape Export Template",
                    template_code=template_code,
                )
                with self.assertRaises(SecurityError):
                    gadget_template.render(Device.objects.all())

    def test_render_narrows_a_bare_projection_on_a_model_with_sensitive_fields(self):
        """Integration regression for GHSA-5q66-3x3p-rxmh via the ExportTemplate.render() path.

        A projection naming no fields selects every concrete column, so the sandbox narrows it to the
        model's non-sensitive fields rather than letting the declared sensitive ones through.
        """
        user = User.objects.create_user(username="export-template-bare-projection")
        token = Token.objects.create(user=user, description="export template regression")
        export_template = ExportTemplate(
            content_type=ContentType.objects.get_for_model(Token),
            name="Bare Projection Export Template",
            template_code="{{ queryset.values() | list }}",
        )
        rendered = export_template.render(Token.objects.filter(user=user))
        self.assertNotIn(token.key, rendered)
        self.assertIn(token.description, rendered)

    def test_name_contenttype_uniqueness(self):
        """
        The pair of (name, content_type) must be unique for an ExportTemplate.

        See GitHub issue #431.
        """
        with self.assertRaises(ValidationError):
            duplicate_template = ExportTemplate(
                content_type=self.device_ct, name="Export Template 1", template_code="foo"
            )
            duplicate_template.validated_save()

        # A differently owned ExportTemplate may not have the same name as of 2.0.
        repo = GitRepository(
            name="Test Git Repository",
            slug="test_git_repo",
            remote_url="http://localhost/git.git",
        )
        repo.validated_save()

        with self.assertRaises(ValidationError):
            nonduplicate_template = ExportTemplate(
                content_type=self.device_ct, name="Export Template 1", owner=repo, template_code="bar"
            )
            nonduplicate_template.validated_save()


class ExternalIntegrationTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the ExternalIntegration model class.
    """

    model = ExternalIntegration

    def test_remote_url_validation(self):
        with self.assertRaises(ValidationError):
            ei = ExternalIntegration(
                name="Test Integration",
                remote_url="foo://localhost",
            )
            ei.validated_save()

        ei.remote_url = "http://some-local-host"
        ei.validated_save()

    def test_timeout_validation(self):
        with self.assertRaises(ValidationError):
            ei = ExternalIntegration(
                name="Test Integration",
                remote_url="http://localhost",
                timeout=-1,
            )
            ei.validated_save()

        ei.timeout = 0
        ei.validated_save()
        ei.timeout = 65536
        ei.validated_save()

    def test_render_extra_config(self):
        ei_with_extra_config = ExternalIntegration.objects.filter(extra_config__isnull=False)
        ei_without_extra_config = ExternalIntegration.objects.filter(extra_config__isnull=True)
        ei = ei_with_extra_config.first()
        self.assertEqual(
            ei.render_extra_config({}),
            ei.extra_config,
        )
        self.assertEqual(
            ei_without_extra_config.first().render_extra_config({}),
            {},
        )
        # Data gets substituted correctly
        ei.extra_config = {"config": "{{ data }}"}
        ei.save()
        context = {"data": "extra_config_data"}
        self.assertEqual(ei.render_extra_config(context), {"config": "extra_config_data"})
        # Invalid template tag
        ei.extra_config = {"context": "{% foo %}"}
        ei.save()
        with self.assertRaises(TemplateSyntaxError):
            ei.render_extra_config({})
        # Invalid template helper
        ei.extra_config = "{{ data | notvalid }}"
        ei.save()
        with self.assertRaises(TemplateAssertionError):
            ei.render_extra_config({})

    def test_render_headers(self):
        ei_with_headers = ExternalIntegration.objects.filter(headers__isnull=False)
        ei_without_headers = ExternalIntegration.objects.filter(headers__isnull=True)
        ei = ei_with_headers.first()
        self.assertEqual(
            ei.render_headers({}),
            ei.headers,
        )
        self.assertEqual(
            ei_without_headers.first().render_headers({}),
            {},
        )
        # Data gets substituted correctly
        ei.headers = {"headers": "{{ data }}"}
        ei.save()
        context = {"data": "headers_data"}
        self.assertEqual(ei.render_headers(context), {"headers": "headers_data"})
        # Invalid template tag
        ei.headers = {"context": "{% foo %}"}
        ei.save()
        with self.assertRaises(TemplateSyntaxError):
            ei.render_headers({})
        # Invalid template helper
        ei.headers = "{{ data | notvalid }}"
        ei.save()
        with self.assertRaises(TemplateAssertionError):
            ei.render_headers({})


class FileProxyTest(ModelTestCases.BaseModelTestCase):
    model = FileProxy

    def setUp(self):
        self.test_file = SimpleUploadedFile(name="test_file.txt", content=b"I am content.\n")
        self.fp = FileProxy.objects.create(name=self.test_file.name, file=self.test_file)

    @expectedFailure
    def test_get_docs_url(self):
        """Not a user-facing model, so no get_docs_url() return value is expected."""
        super().test_get_docs_url()

    def test_create_file_proxy(self):
        """Test creation of `FileProxy` object."""

        # Now refresh it and make sure it was saved and retrieved correctly.
        self.fp.refresh_from_db()
        self.test_file.seek(0)  # Reset cursor since it was previously read
        self.assertEqual(self.fp.name, self.test_file.name)
        self.assertEqual(self.fp.file.read(), self.test_file.read())

    def test_delete_file_proxy(self):
        """Test deletion of `FileProxy` object."""
        # Assert counts before delete
        self.assertEqual(FileProxy.objects.count(), 1)
        self.assertEqual(FileAttachment.objects.count(), 1)

        # Assert counts after delete
        self.fp.delete()
        self.assertEqual(FileProxy.objects.count(), 0)
        self.assertEqual(FileAttachment.objects.count(), 0)

    def test_natural_key_symmetry(self):
        """Test FileAttachment as well as FileProxy."""
        super().test_natural_key_symmetry()
        instance = FileAttachment.objects.first()
        self.assertIsNotNone(instance)
        self.assertIsNotNone(instance.natural_key())
        self.assertEqual(FileAttachment.objects.get_by_natural_key(*instance.natural_key()), instance)


class GitRepositoryTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the GitRepository model class.
    """

    model = GitRepository

    def setUp(self):
        self.repo = GitRepository(
            name="Test Git Repository",
            slug="test_git_repo",
            remote_url="http://localhost/git.git",
        )
        self.repo.validated_save()

    def test_filesystem_path(self):
        self.assertEqual(self.repo.filesystem_path, os.path.join(settings.GIT_ROOT, self.repo.slug))

    def test_slug_no_change(self):
        """Confirm that a slug cannot be changed after creation."""
        self.repo.slug = "a_different_slug"
        with self.assertRaises(ValidationError):
            self.repo.validated_save()

    def test_no_module_clobbering(self):
        """Confirm that a slug that shadows an existing Python module is safely rejected."""
        repo = GitRepository(name=":sus:", slug="nautobot", remote_url="http://localhost/git.git")
        with self.assertRaises(ValidationError) as handler:
            repo.validated_save()
        self.assertIn("Please choose a different slug", str(handler.exception))

        repo.slug = "sys"
        with self.assertRaises(ValidationError) as handler:
            repo.validated_save()
        self.assertIn("Please choose a different slug", str(handler.exception))

        # How about part of the stdlib that we don't normally load?
        repo.slug = "tkinter"
        with self.assertRaises(ValidationError) as handler:
            repo.validated_save()
        self.assertIn("Please choose a different slug", str(handler.exception))

    def test_remote_url_hostname(self):
        """Confirm that a bare hostname (no domain name) can be used for a remote URL."""
        self.repo.remote_url = "http://some-private-host/example.git"
        self.repo.validated_save()

    def test_clean_rejects_invalid_branch(self):
        """`clean()` rejects branch values that are empty, contain whitespace, or start with '-'."""
        for bad_value in ("", " main", "main\n", "--orphan"):
            with self.subTest(branch=bad_value):
                self.repo.branch = bad_value
                with self.assertRaises(ValidationError) as handler:
                    self.repo.validated_save()
                self.assertIn("branch", handler.exception.message_dict)

    def test_clean_rejects_invalid_current_head(self):
        """`clean()` rejects non-empty `current_head` values that aren't valid hex commit identifiers."""
        for bad_value in ("--detach", "deadbeef-not-hex", "abc", "z" * 40):
            with self.subTest(current_head=bad_value):
                self.repo.current_head = bad_value
                with self.assertRaises(ValidationError) as handler:
                    self.repo.validated_save()
                self.assertIn("current_head", handler.exception.message_dict)

    def test_clean_accepts_empty_current_head(self):
        """Empty `current_head` is the default for un-synced repos and must remain accepted."""
        self.repo.current_head = ""
        self.repo.validated_save()

    def test_clone_to_directory_rejects_invalid_inputs_without_tempdir_leak(self):
        """`clone_to_directory()` must validate `branch`/`head` before creating its temp dir.

        Otherwise an option-shaped or whitespace-containing value would only fail inside
        `GitRepo`, by which point the empty temp dir has already been created and orphaned.
        """
        target_dir = tempfile.mkdtemp()
        try:
            cases = [
                {"branch": "--upload-pack=evil"},
                {"branch": " main"},
                {"head": "--detach"},
                {"head": "ref\nname"},
            ]
            for kwargs in cases:
                with self.subTest(**kwargs):
                    with self.assertRaises(ValueError):
                        self.repo.clone_to_directory(path=target_dir, **kwargs)
                    self.assertEqual(os.listdir(target_dir), [])
        finally:
            shutil.rmtree(target_dir, ignore_errors=True)

    def test_clone_to_directory_context_manager(self):
        """Confirm that the clone_to_directory_context() context manager method works as expected."""
        try:
            specified_path = tempfile.mkdtemp()
            self.tempdir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
            create_and_populate_git_repository(self.tempdir.name, divergent_branch="divergent-branch")
            self.repo_slug = "new_git_repo"
            self.repo = GitRepository(
                name="New Git Repository",
                slug=self.repo_slug,
                remote_url="file://"
                + self.tempdir.name,  # file:// URLs aren't permitted normally, but very useful here!
                branch="main",
                # Provide everything we know we can provide
                provided_contents=[
                    entry.content_identifier for entry in get_datasource_contents("extras.gitrepository")
                ],
            )
            self.repo.save()
            with self.subTest("Clone a repository with no path argument provided"):
                with self.repo.clone_to_directory_context() as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(tempfile.gettempdir()))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with a path argument provided"):
                with self.repo.clone_to_directory_context(path=specified_path) as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with the branch argument provided"):
                with self.repo.clone_to_directory_context(path=specified_path, branch="main") as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with non-default branch provided"):
                with self.repo.clone_to_directory_context(path=specified_path, branch="empty-repo") as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    # empty-repo should contain no files
                    self.assertFalse(os.path.exists(path + "/config_context_schemas"))
                    self.assertFalse(os.path.exists(path + "/config_contexts"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with divergent branch provided"):
                with self.repo.clone_to_directory_context(path=specified_path, branch="divergent-branch") as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with the head argument provided"):
                with self.repo.clone_to_directory_context(path=specified_path, head="valid-files") as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/schema-1.yaml"))
                    self.assertTrue(os.path.exists(path + "/config_contexts/context.yaml"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with depth argument provided"):
                with self.repo.clone_to_directory_context(path=specified_path, depth=1) as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and valid head arguments provided"):
                with self.repo.clone_to_directory_context(
                    path=specified_path, depth=1, head="divergent-branch-tag"
                ) as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and invalid head arguments provided"):
                with self.assertRaisesRegex(GitCommandError, "malformed object name valid-files"):
                    # Shallow copy a repo should only have the latest commit
                    with self.repo.clone_to_directory_context(path=specified_path, depth=1, head="valid-files") as path:
                        pass

            with self.subTest("Clone a shallow repository with depth and valid branch arguments provided"):
                with self.repo.clone_to_directory_context(path=specified_path, depth=1, branch="main") as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and divergent branch arguments provided"):
                with self.repo.clone_to_directory_context(
                    path=specified_path, depth=1, branch="divergent-branch"
                ) as path:
                    # assert that the temporary directory was created in the expected location i.e. /tmp/
                    self.assertTrue(path.startswith(specified_path))
                    self.assertTrue(os.path.exists(path))
                    self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                    self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                # Temp directory is cleaned up after the context manager exits
                self.assertFalse(os.path.exists(path))

            with self.subTest("Assert a GitCommandError is raised when an invalid commit hash is provided"):
                with self.assertRaisesRegex(GitCommandError, "malformed object name non-existent"):
                    with self.repo.clone_to_directory_context(path=specified_path, head="non-existent") as path:
                        pass

            with self.subTest("Assert a value error is raised when branch and head are both provided"):
                with self.assertRaisesRegex(ValueError, "Cannot specify both branch and head"):
                    with self.repo.clone_to_directory_context(branch="main", head="valid-files") as path:
                        pass
        finally:
            shutil.rmtree(specified_path, ignore_errors=True)
            shutil.rmtree(self.tempdir.name, ignore_errors=True)

    def test_clone_to_directory_helper_methods(self):
        """Confirm that the clone_to_directory()/cleanup_cloned_directory() methods work as expected."""
        try:
            specified_path = tempfile.mkdtemp()
            self.tempdir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
            create_and_populate_git_repository(self.tempdir.name, divergent_branch="divergent-branch")
            self.repo_slug = "new_git_repo"
            self.repo = GitRepository(
                name="New Git Repository",
                slug=self.repo_slug,
                remote_url="file://"
                + self.tempdir.name,  # file:// URLs aren't permitted normally, but very useful here!
                branch="main",
                # Provide everything we know we can provide
                provided_contents=[
                    entry.content_identifier for entry in get_datasource_contents("extras.gitrepository")
                ],
            )
            self.repo.save()
            with self.subTest("Clone a repository with no path argument provided"):
                path = self.repo.clone_to_directory()
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(tempfile.gettempdir()))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with a path argument provided"):
                path = self.repo.clone_to_directory(path=specified_path)
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with the branch argument provided"):
                path = self.repo.clone_to_directory(path=specified_path, branch="main")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with non-default branch provided"):
                path = self.repo.clone_to_directory(path=specified_path, branch="empty-repo")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertFalse(os.path.exists(path + "/config_context_schemas"))
                self.assertFalse(os.path.exists(path + "/config_contexts"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with divergent branch provided"):
                path = self.repo.clone_to_directory(path=specified_path, branch="divergent-branch")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas"))
                self.assertTrue(os.path.exists(path + "/config_contexts"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with the head argument provided"):
                path = self.repo.clone_to_directory(path=specified_path, head="valid-files")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/schema-1.yaml"))
                self.assertTrue(os.path.exists(path + "/config_contexts/context.yaml"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a repository with depth argument provided"):
                path = self.repo.clone_to_directory(path=specified_path, depth=1)
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and valid head arguments provided"):
                path = self.repo.clone_to_directory(path=specified_path, depth=1, head="divergent-branch-tag")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and invalid head arguments provided"):
                with self.assertRaisesRegex(GitCommandError, "malformed object name valid-files"):
                    # Shallow copy a repo should only have the latest commit
                    path = self.repo.clone_to_directory(path=specified_path, depth=1, head="valid-files")
                    self.repo.cleanup_cloned_directory(path)
                    self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and valid branch arguments provided"):
                path = self.repo.clone_to_directory(path=specified_path, depth=1, branch="main")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Clone a shallow repository with depth and divergent branch arguments provided"):
                path = self.repo.clone_to_directory(path=specified_path, depth=1, branch="divergent-branch")
                # assert that the temporary directory was created in the expected location i.e. /tmp/
                self.assertTrue(path.startswith(specified_path))
                self.assertTrue(os.path.exists(path))
                self.assertTrue(os.path.exists(path + "/config_context_schemas/badschema1.json"))
                self.assertTrue(os.path.exists(path + "/config_contexts/badcontext2.json"))
                self.repo.cleanup_cloned_directory(path)
                self.assertFalse(os.path.exists(path))

            with self.subTest("Assert a GitCommandError is raised when an invalid commit hash is provided"):
                with self.assertRaisesRegex(GitCommandError, "malformed object name non-existent"):
                    self.repo.clone_to_directory(path=specified_path, head="non-existent")

            with self.subTest("Assert a ValuError is raised when branch and head are both provided"):
                with self.assertRaisesRegex(ValueError, "Cannot specify both branch and head"):
                    self.repo.clone_to_directory(branch="main", head="valid-files")
        finally:
            shutil.rmtree(specified_path, ignore_errors=True)
            shutil.rmtree(self.tempdir.name, ignore_errors=True)


@tag("example_app")
class JobModelTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `Job` model class.
    """

    model = JobModel

    @classmethod
    def setUpTestData(cls):
        # JobModel instances are automatically instantiated at startup, so we just need to look them up.
        cls.local_job = JobModel.objects.get(job_class_name="TestPassJob")
        cls.job_containing_sensitive_variables = JobModel.objects.get(job_class_name="TestHasSensitiveVariables")
        cls.app_job = JobModel.objects.get(job_class_name="ExampleJob")

    @staticmethod
    def _add_job_result(
        job, seconds, status=JobResultStatusChoices.STATUS_SUCCESS, started=True, done=True, age=timedelta(hours=1)
    ):
        started_at = now() - age
        result = JobResult.objects.create(job_model=job, name=job.name, status=status)
        JobResult.objects.filter(pk=result.pk).update(
            date_started=started_at if started else None,
            date_done=started_at + timedelta(seconds=seconds) if done else None,
        )

    def test_runtime_statistics_requires_minimum_samples(self):
        job = self.app_job
        self.assertIsNone(job.runtime_statistics)

        for _ in range(JOB_RUNTIME_STATISTICS_MINIMUM_SAMPLES - 1):
            self._add_job_result(job, 10)
        self.assertIsNone(job.runtime_statistics)

        self._add_job_result(job, 10)
        self.assertIsNotNone(job.runtime_statistics)

    def test_runtime_statistics_values(self):
        job = self.app_job
        for seconds in (10, 20, 30):
            self._add_job_result(job, seconds)

        stats = job.runtime_statistics
        self.assertEqual(stats["sample_size"], 3)
        self.assertEqual(stats["median"], timedelta(seconds=20))
        self.assertEqual(stats["p90"], timedelta(seconds=28))
        self.assertEqual(stats["longest"], timedelta(seconds=30))

    def test_runtime_statistics_p90_is_below_the_longest_run(self):
        job = self.app_job
        for seconds in range(10, 110, 10):
            self._add_job_result(job, seconds)

        stats = job.runtime_statistics
        self.assertEqual(stats["sample_size"], 10)
        self.assertEqual(stats["p90"], timedelta(seconds=91))
        self.assertLess(stats["p90"], stats["longest"])

    def test_runtime_statistics_varies_flag(self):
        job = self.app_job
        for seconds in (10, 20, 30):
            self._add_job_result(job, seconds)
        self.assertFalse(job.runtime_statistics["varies"])

        self._add_job_result(job, 600)
        self.assertTrue(job.runtime_statistics["varies"])

    def test_runtime_statistics_ignores_incomplete_runs(self):
        job = self.app_job
        for seconds in (10, 20, 30):
            self._add_job_result(job, seconds)

        self._add_job_result(job, 9999, status=JobResultStatusChoices.STATUS_FAILURE)
        self._add_job_result(job, 9999, started=False)
        self._add_job_result(job, 9999, done=False)

        stats = job.runtime_statistics
        self.assertEqual(stats["sample_size"], 3)
        self.assertEqual(stats["longest"], timedelta(seconds=30))

    def test_runtime_statistics_sample_size_is_capped(self):
        job = self.app_job
        self._add_job_result(job, 9999, age=timedelta(days=1))
        for _ in range(JOB_RUNTIME_STATISTICS_SAMPLE_SIZE + 10):
            self._add_job_result(job, 10)

        stats = job.runtime_statistics
        self.assertEqual(stats["sample_size"], JOB_RUNTIME_STATISTICS_SAMPLE_SIZE)
        self.assertEqual(stats["longest"], timedelta(seconds=10))

    def test_job_class(self):
        from example_app.jobs import ExampleJob

        self.assertIsNotNone(self.local_job.job_class)
        self.assertEqual(self.local_job.job_class.description, "Validate job import")

        self.assertIsNotNone(self.app_job.job_class)
        self.assertEqual(self.app_job.job_class, ExampleJob)

    def test_class_path(self):
        self.assertEqual(self.local_job.class_path, "pass_job.TestPassJob")
        self.assertIsNotNone(self.local_job.job_class)
        self.assertEqual(self.local_job.class_path, self.local_job.job_class.class_path)

        self.assertEqual(self.app_job.class_path, "example_app.jobs.ExampleJob")
        self.assertEqual(self.app_job.class_path, self.app_job.job_class.class_path)

    def test_source_version_system_job(self):
        system_job = JobModel.objects.get(job_class_name="ExportObjectList")
        self.assertEqual(system_job.source_version, settings.VERSION)

    def test_source_version_app_job(self):
        expected = apps.get_app_config("example_app").version
        # Guard against a vacuous pass if example_app ever stops declaring a version
        self.assertNotEqual(expected, "")
        self.assertEqual(self.app_job.source_version, expected)

    def test_source_version_jobs_root_job(self):
        self.assertEqual(self.local_job.source_version, "")

    def test_source_version_git_job(self):
        repo = GitRepository(
            name="Source Version Test Repo",
            slug="source_version_test_repo",
            remote_url="http://localhost/git.git",
            current_head="0123456789abcdef0123456789abcdef01234567",
        )
        repo.validated_save()
        # A fresh instance so that the git_repository cached_property hasn't been populated yet;
        # module_name is only changed in memory as source_version reads nothing else from the record.
        job = JobModel.objects.get(pk=self.local_job.pk)
        job.module_name = f"{repo.slug}.jobs.my_job"
        self.assertEqual(job.source_version, repo.current_head)

    def test_source_version_app_precedence_over_git_repository(self):
        # A GitRepository slug shadowing an installed module is rejected by clean()
        # (see GitRepositoryTest.test_no_module_clobbering), so bypass validation with save()
        # to simulate legacy data and prove that the App source takes precedence.
        repo = GitRepository(
            name="Shadowing Repo",
            slug="example_app",
            remote_url="http://localhost/git.git",
            current_head="0123456789abcdef0123456789abcdef01234567",
        )
        repo.save()
        self.assertEqual(self.app_job.source_version, apps.get_app_config("example_app").version)

    def test_latest_result(self):
        self.assertEqual(self.local_job.latest_result, self.local_job.job_results.only("status").first())
        self.assertEqual(self.app_job.latest_result, self.app_job.job_results.only("status").first())

    def test_latest_result_returns_most_recent_job_result(self):
        older = JobResult.objects.create(job_model=self.local_job, name=self.local_job.name)
        newer = JobResult.objects.create(job_model=self.local_job, name=self.local_job.name)
        JobResult.objects.filter(pk=older.pk).update(date_created=now() - timedelta(days=1))
        JobResult.objects.filter(pk=newer.pk).update(date_created=now())
        job = JobModel.objects.get(pk=self.local_job.pk)
        self.assertEqual(job.latest_result.pk, newer.pk)

    def test_latest_result_without_job_results_queries_once(self):
        self.local_job.job_results.all().delete()
        job = JobModel.objects.get(pk=self.local_job.pk)
        with self.assertNumQueries(1):
            self.assertIsNone(job.latest_result)
            self.assertIsNone(job.latest_result)

    def test_defaults(self):
        """Verify that defaults for discovered JobModel instances are as expected."""
        for job_model in JobModel.objects.all():
            with self.subTest(class_path=job_model.class_path):
                try:
                    self.assertTrue(job_model.installed)
                    # System jobs should be enabled by default, all others are disabled by default
                    if job_model.module_name.startswith("nautobot."):
                        self.assertTrue(job_model.enabled)
                    else:
                        self.assertFalse(job_model.enabled)
                    self.assertIsNotNone(job_model.job_class)
                    for field_name in JOB_OVERRIDABLE_FIELDS:
                        if field_name == "name" and "duplicate_name" in job_model.job_class.__module__:
                            pass  # name field for test_duplicate_name jobs tested in test_duplicate_job_name below
                        else:
                            self.assertFalse(
                                getattr(job_model, f"{field_name}_override"),
                                (field_name, getattr(job_model, field_name), getattr(job_model.job_class, field_name)),
                            )
                            self.assertEqual(
                                getattr(job_model, field_name),
                                getattr(job_model.job_class, field_name),
                                field_name,
                            )
                    if not job_model.job_queues_override:
                        self.assertEqual(
                            sorted(job_model.task_queues),
                            sorted(job_model.job_class.task_queues) or [settings.CELERY_TASK_DEFAULT_QUEUE],
                        )
                except AssertionError:
                    print(list(JobModel.objects.all()))
                    print(registry["jobs"])
                    raise

    def test_duplicate_job_name(self):
        self.assertTrue(JobModel.objects.filter(name="TestDuplicateNameNoMeta").exists())
        self.assertTrue(JobModel.objects.filter(name="TestDuplicateNameNoMeta (2)").exists())
        self.assertTrue(JobModel.objects.filter(name="This name is not unique.").exists())
        self.assertTrue(JobModel.objects.filter(name="This name is not unique. (2)").exists())

    def test_clean_overrides(self):
        """Verify that cleaning resets non-overridden fields to their appropriate default values."""

        overridden_attrs = {
            "grouping": "Overridden Grouping",
            "name": "Overridden Name",
            "description": "Overridden Description",
            "dryrun_default": not self.job_containing_sensitive_variables.dryrun_default,
            "hidden": not self.job_containing_sensitive_variables.hidden,
            "has_sensitive_variables": not self.job_containing_sensitive_variables.has_sensitive_variables,
            "soft_time_limit": 350,
            "time_limit": 650,
        }

        # Override values to non-defaults and ensure they are preserved
        for field_name, value in overridden_attrs.items():
            setattr(self.job_containing_sensitive_variables, field_name, value)
            setattr(self.job_containing_sensitive_variables, f"{field_name}_override", True)
        self.job_containing_sensitive_variables.validated_save()
        self.job_containing_sensitive_variables.refresh_from_db()
        for field_name, value in overridden_attrs.items():
            self.assertEqual(getattr(self.job_containing_sensitive_variables, field_name), value)
            self.assertTrue(getattr(self.job_containing_sensitive_variables, f"{field_name}_override"))

        # Clear the "*_override" flags and ensure that cleaning resets the corresponding fields to non-overriden values
        for field_name in overridden_attrs:
            setattr(self.job_containing_sensitive_variables, f"{field_name}_override", False)
        self.job_containing_sensitive_variables.validated_save()
        self.job_containing_sensitive_variables.refresh_from_db()
        self.assertIsNotNone(self.job_containing_sensitive_variables.job_class)
        for field_name in overridden_attrs:
            self.assertEqual(
                getattr(self.job_containing_sensitive_variables, field_name),
                getattr(self.job_containing_sensitive_variables.job_class, field_name),
            )
            self.assertFalse(getattr(self.job_containing_sensitive_variables, f"{field_name}_override"))

    def test_clean_input_validation(self):
        """Verify that cleaning enforces validation of potentially unsanitized user input."""
        with self.assertRaises(ValidationError) as handler:
            JobModel(
                module_name="too_long_of_a_module_name.too_long_of_a_module_name.too_long_of_a_module_name.too_long_of_a_module_name.too_long_of_a_module_name",
                job_class_name="JobClass",
                grouping="grouping",
                name="name",
            ).clean()
        self.assertIn("Module name", str(handler.exception))

        with self.assertRaises(ValidationError) as handler:
            JobModel(
                module_name="module_name",
                job_class_name="ThisIsARidiculouslyLongJobClassNameWhoWouldEverDoSuchAnUtterlyRidiculousThingButBetterSafeThanSorrySinceWeAreDealingWithUserInputHere",
                grouping="grouping",
                name="name",
            ).clean()
        self.assertIn("Job class name", str(handler.exception))

        with self.assertRaises(ValidationError) as handler:
            JobModel(
                module_name="module_name",
                job_class_name="JobClassName",
                grouping="OK now this is just ridiculous. Why would you ever want to deal with typing in 255+ characters of grouping information and have to copy-paste it to the other jobs in the same grouping or risk dealing with typos when typing out such a ridiculously long grouping string? Still, once again, better safe than sorry!",
                name="name",
            ).clean()
        self.assertIn("Grouping", str(handler.exception))

        with self.assertRaises(ValidationError) as handler:
            JobModel(
                module_name="module_name",
                job_class_name="JobClassName",
                grouping="grouping",
                name="Similarly, let us hope that no one really wants to specify a job name that is over 100 characters long, it would be a pain to type at the very least and it won't look good in the UI either",
            ).clean()
        self.assertIn("Name", str(handler.exception))

    def test_default_job_queue_always_included_in_job_queues(self):
        default_job_queue = JobQueue.objects.first()
        job_queues = list(JobQueue.objects.exclude(pk=default_job_queue.pk))[:3]

        job = JobModel.objects.first()
        job.default_job_queue = default_job_queue
        job.save()
        job.job_queues.set(job_queues)

        self.assertTrue(job.job_queues.filter(pk=default_job_queue.pk).exists())


class JobQueueTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `JobQueue` model class.
    """

    model = JobQueue

    def test_job_queue_name_rejects_path_traversal(self):
        """Job queue name cannot contain '..' or path separators for any queue type."""
        for queue_type in (JobQueueTypeChoices.TYPE_CELERY, JobQueueTypeChoices.TYPE_KUBERNETES):
            with self.subTest(queue_type=queue_type, name="contains .."):
                job_queue = JobQueue(
                    name="../../etc",
                    queue_type=queue_type,
                )
                with self.assertRaises(ValidationError) as cm:
                    job_queue.full_clean()
                self.assertIn("name", cm.exception.message_dict)

            with self.subTest(queue_type=queue_type, name="contains slash"):
                job_queue = JobQueue(
                    name="My/Job/Queue",
                    queue_type=queue_type,
                )
                with self.assertRaises(ValidationError) as cm:
                    job_queue.full_clean()
                self.assertIn("name", cm.exception.message_dict)

            with self.subTest(queue_type=queue_type, name="valid name passes"):
                job_queue = JobQueue(
                    name="valid-queue-name",
                    queue_type=queue_type,
                )
                job_queue.full_clean()


class MetadataChoiceTest(ModelTestCases.BaseModelTestCase):
    model = MetadataChoice

    def test_immutable_metadata_type(self):
        instance1 = MetadataChoice.objects.first()
        instance2 = MetadataChoice.objects.exclude(metadata_type=instance1.metadata_type).first()
        self.assertIsNotNone(instance2)
        with self.assertRaises(ValidationError):
            instance1.metadata_type = instance2.metadata_type
            instance1.validated_save()

    def test_wrong_metadata_type(self):
        with self.assertRaises(ValidationError):
            instance = MetadataChoice(
                metadata_type=MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_TEXT).first(),
                value="Hello",
                weight=100,
            )
            self.assertIsNotNone(instance.metadata_type)
            instance.validated_save()


class MetadataTypeTest(ModelTestCases.BaseModelTestCase):
    model = MetadataType

    def test_immutable_data_type(self):
        instance = MetadataType.objects.exclude(data_type=MetadataTypeDataTypeChoices.TYPE_TEXT).first()
        with self.assertRaises(ValidationError):
            instance.data_type = MetadataTypeDataTypeChoices.TYPE_TEXT
            instance.validated_save()

    def test_to_form_field_contact_team_returns_none(self):
        """CONTACT_TEAM data_type has no `_value` input — `to_form_field` must return None
        so callers can branch on absence rather than receiving a no-op widget."""

        mt = MetadataType.objects.create(
            name="MT contact-team", data_type=MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM
        )
        self.assertIsNone(mt.to_form_field())
        self.assertNotIsInstance(mt.to_form_field(), django_forms.Field)

    def test_to_form_field_integer_returns_integer_field(self):
        mt = MetadataType.objects.create(name="MT int", data_type=MetadataTypeDataTypeChoices.TYPE_INTEGER)
        field = mt.to_form_field(initial=42)
        self.assertIs(type(field), django_forms.IntegerField)
        self.assertEqual(field.initial, 42)
        self.assertFalse(field.required)

    def test_to_form_field_float_returns_float_field(self):
        mt = MetadataType.objects.create(name="MT float", data_type=MetadataTypeDataTypeChoices.TYPE_FLOAT)
        field = mt.to_form_field(initial=1.5)
        self.assertIs(type(field), django_forms.FloatField)
        self.assertEqual(field.initial, 1.5)

    def test_to_form_field_boolean_returns_nullboolean_field(self):
        mt = MetadataType.objects.create(name="MT bool", data_type=MetadataTypeDataTypeChoices.TYPE_BOOLEAN)
        field = mt.to_form_field(initial=False)
        self.assertIs(type(field), django_forms.NullBooleanField)
        widget_choices = dict(field.widget.choices)
        self.assertIn(None, widget_choices)
        self.assertIn(True, widget_choices)
        self.assertIn(False, widget_choices)

    def test_to_form_field_date_returns_nullable_date_field(self):
        mt = MetadataType.objects.create(name="MT date", data_type=MetadataTypeDataTypeChoices.TYPE_DATE)
        field = mt.to_form_field()
        self.assertIs(type(field), NullableDateField)

    def test_to_form_field_datetime_returns_datetime_field(self):
        mt = MetadataType.objects.create(name="MT datetime", data_type=MetadataTypeDataTypeChoices.TYPE_DATETIME)
        field = mt.to_form_field()
        self.assertIs(type(field), django_forms.DateTimeField)

    def test_to_form_field_url_returns_lax_url_field(self):
        mt = MetadataType.objects.create(name="MT url", data_type=MetadataTypeDataTypeChoices.TYPE_URL)
        field = mt.to_form_field()
        self.assertIs(type(field), LaxURLField)

    def test_to_form_field_text_returns_charfield_with_max_length(self):
        mt = MetadataType.objects.create(name="MT text", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)
        field = mt.to_form_field(initial="hello")
        self.assertIs(type(field), django_forms.CharField)
        self.assertEqual(field.max_length, CHARFIELD_MAX_LENGTH)
        self.assertEqual(field.initial, "hello")

    def test_to_form_field_markdown_returns_comment_field(self):
        mt = MetadataType.objects.create(name="MT md", data_type=MetadataTypeDataTypeChoices.TYPE_MARKDOWN)
        field = mt.to_form_field()
        self.assertIs(type(field), CommentField)

    def test_to_form_field_select_returns_choice_field_with_choices(self):
        mt = MetadataType.objects.create(name="MT select", data_type=MetadataTypeDataTypeChoices.TYPE_SELECT)
        MetadataChoice.objects.create(metadata_type=mt, value="alpha")
        MetadataChoice.objects.create(metadata_type=mt, value="beta")

        field = mt.to_form_field()
        self.assertIs(type(field), django_forms.ChoiceField)
        choice_values = [value for value, _ in field.choices]
        self.assertIn("alpha", choice_values)
        self.assertIn("beta", choice_values)

    def test_to_form_field_multiselect_returns_multiple_choice_field(self):
        mt = MetadataType.objects.create(name="MT multiselect", data_type=MetadataTypeDataTypeChoices.TYPE_MULTISELECT)
        MetadataChoice.objects.create(metadata_type=mt, value="x")
        MetadataChoice.objects.create(metadata_type=mt, value="y")

        field = mt.to_form_field()
        self.assertIs(type(field), django_forms.MultipleChoiceField)
        choice_values = [value for value, _ in field.choices]
        self.assertEqual(set(choice_values), {"x", "y"})

    def test_to_form_field_json_falls_back_to_jsonformfield(self):
        mt = MetadataType.objects.create(name="MT json", data_type=MetadataTypeDataTypeChoices.TYPE_JSON)
        field = mt.to_form_field()
        self.assertIs(type(field), JSONFormField)

    def test_to_form_field_applies_form_control(self):
        """The returned field's widget always carries Bootstrap's `form-control` class so callers
        don't need to re-apply it after late-stage swaps (e.g. in `ObjectMetadataForm._adapt_value_field`
        or the HTMX `value_widget` endpoint)."""
        for data_type in (
            MetadataTypeDataTypeChoices.TYPE_TEXT,
            MetadataTypeDataTypeChoices.TYPE_INTEGER,
            MetadataTypeDataTypeChoices.TYPE_BOOLEAN,
            MetadataTypeDataTypeChoices.TYPE_DATE,
            MetadataTypeDataTypeChoices.TYPE_URL,
            MetadataTypeDataTypeChoices.TYPE_JSON,
        ):
            with self.subTest(data_type=data_type):
                mt = MetadataType.objects.create(name=f"MT FC {data_type}", data_type=data_type)
                field = mt.to_form_field()
                self.assertIn("form-control", field.widget.attrs.get("class", ""))


class ObjectChangeTest(ModelTestCases.BaseModelTestCase):
    model = ObjectChange

    @classmethod
    def setUpTestData(cls):
        location_oc = Location.objects.first().to_objectchange(ObjectChangeActionChoices.ACTION_UPDATE)
        location_oc.request_id = uuid.uuid4()
        location_oc.change_context = ObjectChangeEventContextChoices.CONTEXT_ORM
        location_oc.validated_save()

    def test_log(self):
        """Test that logs are rendered correctly."""
        jobs = JobModel.objects.all()[:2]
        job_result = JobResult.objects.create(
            name="irrelevant",
            job_model=jobs[0],
            date_done=now(),
            user=None,
            status=JobResultStatusChoices.STATUS_SUCCESS,
            task_kwargs={},
            scheduled_job=None,
        )
        job_result.use_job_logs_db = False

        # Most basic usage
        job_result.log("Hello")
        log = JobLogEntry.objects.get(job_result=job_result)
        self.assertEqual("Hello", log.message)
        self.assertEqual(LogLevelChoices.LOG_INFO, log.log_level)
        self.assertEqual("main", log.grouping)
        self.assertEqual("", log.log_object)
        self.assertEqual("", log.absolute_url)

        # Advanced usage
        obj = CircuitType.objects.create(name="Advance CT")
        job_result.log("Hi", obj=obj, level_choice=LogLevelChoices.LOG_WARNING, grouping="other")
        log = JobLogEntry.objects.get(job_result=job_result, message="Hi", log_object=obj)
        self.assertEqual("Hi", log.message)
        self.assertEqual(LogLevelChoices.LOG_WARNING, log.log_level)
        self.assertEqual("other", log.grouping)
        self.assertEqual(str(obj), log.log_object)
        self.assertEqual(obj.get_absolute_url(), log.absolute_url)

        # Length constraints
        class MockObject1:
            def __str__(self):
                return "a" * (JOB_LOG_MAX_LOG_OBJECT_LENGTH * 2)

            def get_absolute_url(self):
                return "b" * (JOB_LOG_MAX_ABSOLUTE_URL_LENGTH * 2)

        obj = MockObject1()
        job_result.log("Hi 1", obj=obj, grouping="c" * JOB_LOG_MAX_GROUPING_LENGTH * 2)
        log = JobLogEntry.objects.get(
            job_result=job_result, message="Hi 1", log_object="a" * JOB_LOG_MAX_LOG_OBJECT_LENGTH
        )
        self.assertEqual("Hi 1", log.message)
        self.assertEqual("a" * JOB_LOG_MAX_LOG_OBJECT_LENGTH, log.log_object)
        self.assertEqual("c" * JOB_LOG_MAX_GROUPING_LENGTH, log.grouping)
        self.assertEqual("b" * JOB_LOG_MAX_ABSOLUTE_URL_LENGTH, log.absolute_url)

        # Error handling
        class MockObject2(MockObject1):
            def get_absolute_url(self):
                raise NotImplementedError()

        obj = MockObject2()
        job_result.log("Hi 2", obj=obj)
        log = JobLogEntry.objects.get(job_result=job_result, message="Hi 2")
        self.assertEqual("Hi 2", log.message)
        self.assertEqual("a" * JOB_LOG_MAX_LOG_OBJECT_LENGTH, log.log_object)
        self.assertEqual("", log.absolute_url)


class ObjectMetadataTest(ModelTestCases.BaseModelTestCase):
    model = ObjectMetadata

    def test_immutable_metadata_type(self):
        instance1 = ObjectMetadata.objects.first()
        instance2 = ObjectMetadata.objects.exclude(metadata_type=instance1.metadata_type).first()
        self.assertIsNotNone(instance2)
        with self.assertRaises(ValidationError):
            instance1.metadata_type = instance2.metadata_type
            instance1.validated_save()

    def test_invalid_assigned_object_type_not_allowed(self):
        type_location = MetadataType.objects.create(
            name="Location Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT
        )
        type_location.content_types.add(ContentType.objects.get_for_model(Location))
        with self.assertRaises(ValidationError):
            obj_metadata = ObjectMetadata.objects.create(
                metadata_type=type_location,
                value="Invalid assigned object type",
                scoped_fields=["status"],
                assigned_object_type=ContentType.objects.get_for_model(IPAddress),
                assigned_object_id=Contact.objects.filter(associated_object_metadata__isnull=True).first().pk,
            )
            obj_metadata.validated_save()

    def test_contact_team_mutual_exclusive(self):
        type_contact_team = MetadataType.objects.create(
            name="TCT", data_type=MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM
        )
        type_contact_team.content_types.add(ContentType.objects.get_for_model(Contact))
        type_contact_team.content_types.add(ContentType.objects.get_for_model(Team))
        instance1 = ObjectMetadata(
            metadata_type=type_contact_team,
            contact=Contact.objects.first(),
            team=Team.objects.first(),
            scoped_fields=["address"],
            assigned_object_type=ContentType.objects.get_for_model(Contact),
            assigned_object_id=Contact.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        instance2 = ObjectMetadata(
            metadata_type=type_contact_team,
            contact=None,
            team=None,
            scoped_fields=["phone"],
            assigned_object_type=ContentType.objects.get_for_model(Contact),
            assigned_object_id=Contact.objects.filter(associated_object_metadata__isnull=True).last().pk,
        )
        instance3 = ObjectMetadata(
            metadata_type=type_contact_team,
            contact=Contact.objects.first(),
            team=None,
            scoped_fields=["email"],
            assigned_object_type=ContentType.objects.get_for_model(Team),
            assigned_object_id=Team.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        with self.assertRaises(ValidationError):
            instance1.validated_save()

        with self.assertRaises(ValidationError):
            instance2.validated_save()

        with self.assertRaises(ValidationError):
            instance3.value = "Value should be empty"
            instance3.validated_save()

    def test_text_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        text_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_TEXT).first()
        text_metadata_type.content_types.add(obj_type)

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=text_metadata_type,
            value="Some text value",
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.save()

        # Assign a disallowed value (list) to obj_metadata
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = ["I", "am", "a", "list"]
            obj_metadata.validated_save()
        self.assertIn("Value must be a string", str(context.exception))

        # Assign another disallowed value (int) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = 2
            obj_metadata.validated_save()
        self.assertIn("Value must be a string", str(context.exception))

        # Assign another disallowed value (bool) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = True
            obj_metadata.validated_save()
        self.assertIn("Value must be a string", str(context.exception))
        obj_metadata.delete()

    def test_integer_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        int_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_INTEGER).first()
        int_metadata_type.content_types.add(obj_type)
        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=int_metadata_type,
            value=15,
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        # Assign another disallowed value (str) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "I am not an integer"
            obj_metadata.validated_save()
        self.assertIn("Value must be an integer", str(context.exception))
        # Assign another disallowed value (str of a float) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "2.0"
            obj_metadata.validated_save()
        self.assertIn("Value must be an integer", str(context.exception))

        obj_metadata.value = 2.0
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 2)
        obj_metadata.value = 15.0
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15)
        obj_metadata.value = 15.2
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15)
        obj_metadata.value = 15
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15)
        obj_metadata.value = "15"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15)

        # TODO add validation_minimum/validation_maximum tests
        obj_metadata.delete()

    def test_float_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        float_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_FLOAT).first()
        float_metadata_type.content_types.add(obj_type)
        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=float_metadata_type,
            value=15.245,
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        # Assign another disallowed value (str) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "I am not a float"
            obj_metadata.validated_save()
        self.assertIn("Value must be a float", str(context.exception))

        # Assign another disallowed value (int) to the first Location
        obj_metadata.value = 2
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 2.0)
        obj_metadata.value = 15
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15.0)
        obj_metadata.value = 15.2
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15.2)
        obj_metadata.value = "3"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 3.0)
        obj_metadata.value = "15.2"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, 15.2)

        # TODO add validation_minimum/validation_maximum tests
        obj_metadata.delete()

    def test_boolean_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        bool_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_BOOLEAN).first()
        bool_metadata_type.content_types.add(obj_type)

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=bool_metadata_type,
            value=False,
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        # Assign a disallowed value (list) to obj_metadata
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = ["I", "am", "a", "list"]
            obj_metadata.validated_save()
        self.assertIn("Value must be true or false.", str(context.exception))

        # Assign another disallowed value (str) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "I am not an integer"
            obj_metadata.validated_save()
        self.assertIn("Value must be true or false.", str(context.exception))

        # Assign another disallowed value (int) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = 2
            obj_metadata.validated_save()
        self.assertIn("Value must be true or false.", str(context.exception))
        obj_metadata.delete()

    def test_date_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        date_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_DATE).first()
        date_metadata_type.content_types.add(obj_type)

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=date_metadata_type,
            value="1994-01-01",
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        # Assign a disallowed value (invalidly formatted date) to obj_metadata
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "01/01/1994"
            obj_metadata.validated_save()
        self.assertIn("Date values must be in the format YYYY-MM-DD.", str(context.exception))

        # Assign another disallowed value (str) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "I am not an integer"
            obj_metadata.validated_save()
        self.assertIn("Date values must be in the format YYYY-MM-DD.", str(context.exception))

        # Assign another disallowed value (int) to the first Location
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = 2
            obj_metadata.validated_save()
        self.assertIn("Value must be a date or str object.", str(context.exception))
        # TODO add validation_minimum/validation_maximum tests
        obj_metadata.delete()

    def test_datetime_field_value(self):
        obj_type = ContentType.objects.get_for_model(Location)
        datetime_metadata_type = MetadataType.objects.filter(
            data_type=MetadataTypeDataTypeChoices.TYPE_DATETIME
        ).first()
        datetime_metadata_type.content_types.add(obj_type)

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=datetime_metadata_type,
            value="2024-06-27T17:58:47-0500",
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        # Test valid formats of datetime value
        acceptable_datetime_formats = [
            "YYYY-MM-DDTHH:MM:SS",
            "YYYY-MM-DDTHH:MM:SS(+,-)zzzz",
            "YYYY-MM-DDTHH:MM:SS(+,-)zz:zz",
        ]
        obj_metadata.value = "2024-06-27T17:58:47"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2024-06-27T17:58:47+0000")
        obj_metadata.value = "2024-06-27T17:58:47+0500"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2024-06-27T17:58:47+0500")
        obj_metadata.value = "2024-06-27T17:58:47+05:00"
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2024-06-27T17:58:47+05:00")
        obj_metadata.value = datetime(2020, 11, 1, 1)
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2020-11-01T01:00:00+00:00")
        obj_metadata.value = datetime(2020, 11, 1, 1, 35, 22)
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2020-11-01T01:35:22+00:00")
        obj_metadata.value = datetime(2020, 11, 1, 1, 35, 22, tzinfo=timezone(timedelta(hours=3)))
        obj_metadata.validated_save()
        self.assertEqual(obj_metadata.value, "2020-11-01T01:35:22+03:00")

        error_message = f"Datetime values must be in the following formats {acceptable_datetime_formats}"
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "01/01/1994"
            obj_metadata.validated_save()
        self.assertIn(error_message, str(context.exception))
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "2024-06-27 17:58:47+0000"
            obj_metadata.validated_save()
        self.assertIn(error_message, str(context.exception))

        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "I am not an integer"
            obj_metadata.validated_save()
        self.assertIn(error_message, str(context.exception))

        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = 2
            obj_metadata.validated_save()
        self.assertIn("Value must be a datetime or str object", str(context.exception))

        # TODO add validation_minimum/validation_maximum tests
        obj_metadata.delete()

    def test_select_field(self):
        obj_type = ContentType.objects.get_for_model(Location)
        select_metadata_type = MetadataType.objects.filter(data_type=MetadataTypeDataTypeChoices.TYPE_SELECT).first()
        select_metadata_type.content_types.add(obj_type)

        MetadataChoice.objects.create(metadata_type=select_metadata_type, value="Option A")
        MetadataChoice.objects.create(metadata_type=select_metadata_type, value="Option B")
        MetadataChoice.objects.create(metadata_type=select_metadata_type, value="Option C")

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=select_metadata_type,
            value="Option A",
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = "Not valid option"
            obj_metadata.validated_save()
        self.assertIn("Invalid choice (Not valid option)", str(context.exception))

    def test_multi_select_field(self):
        obj_type = ContentType.objects.get_for_model(Location)
        multi_select_metadata_type = MetadataType.objects.filter(
            data_type=MetadataTypeDataTypeChoices.TYPE_MULTISELECT
        ).first()
        multi_select_metadata_type.content_types.add(obj_type)

        MetadataChoice.objects.create(metadata_type=multi_select_metadata_type, value="Option A")
        MetadataChoice.objects.create(metadata_type=multi_select_metadata_type, value="Option B")
        MetadataChoice.objects.create(metadata_type=multi_select_metadata_type, value="Option C")

        # Create an ObjectMetadata
        obj_metadata = ObjectMetadata.objects.create(
            metadata_type=multi_select_metadata_type,
            value=["Option A"],
            scoped_fields=["status", "parent"],
            assigned_object_type=obj_type,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        obj_metadata.validated_save()

        invalid_options = ["Not A valid option", "NOT A VALID OPTION"]
        with self.assertRaises(ValidationError) as context:
            obj_metadata.value = invalid_options
            obj_metadata.validated_save()
        self.assertIn(f"Invalid choice(s) ({invalid_options})", str(context.exception))

    def test_no_scoped_fields_overlap(self):
        """
        Test that overlapping scoped_fields of ObjectMetadata with same metadata_type/assigned_object is not allowed.
        """
        ip = IPAddress.objects.filter(associated_object_metadata__isnull=True).first()
        ObjectMetadata.objects.create(
            metadata_type=MetadataType.objects.first(),
            contact=Contact.objects.first(),
            scoped_fields=["host", "mask_length", "type", "role", "status"],
            assigned_object_type=ContentType.objects.get_for_model(IPAddress),
            assigned_object_id=ip.pk,
        )
        instance2 = ObjectMetadata.objects.create(
            metadata_type=MetadataType.objects.first(),
            contact=Contact.objects.first(),
            scoped_fields=[],  # permitted for now because we skipped calling clean()/validated_save()
            assigned_object_type=ContentType.objects.get_for_model(IPAddress),
            assigned_object_id=ip.pk,
        )
        with self.assertRaises(ValidationError):
            # try scope all fields
            instance2.scoped_fields = []
            instance2.validated_save()

        with self.assertRaises(ValidationError):
            instance2.scoped_fields = ["host", "mask_length"]
            instance2.validated_save()

        with self.assertRaises(ValidationError):
            instance2.scoped_fields = ["role", "status", "type"]
            instance2.validated_save()

    def _make_om(self, data_type, value=None, *, contact=None, team=None):
        """Helper to build an ObjectMetadata for a fresh MetadataType of the given data_type."""
        location_ct = ContentType.objects.get_for_model(Location)
        mt = MetadataType.objects.create(name=f"GVD {data_type}", data_type=data_type)
        mt.content_types.set([location_ct])
        # Use a Location not already metadata-targeted to keep the helper independent.
        loc = Location.objects.filter(associated_object_metadata__isnull=True).first()
        return ObjectMetadata(
            metadata_type=mt,
            _value=value,
            contact=contact,
            team=team,
            scoped_fields=["name"],
            assigned_object_type=location_ct,
            assigned_object_id=loc.pk,
        )

    def test_get_value_display_text_returns_plain_value(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_TEXT, value="hello")
        self.assertEqual(om.get_value_display(), "hello")

    def test_get_value_display_integer_returns_plain_value(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_INTEGER, value=42)
        self.assertEqual(om.get_value_display(), 42)

    def test_get_value_display_boolean_renders_html_icon(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_BOOLEAN, value=True)
        # render_boolean(True) emits the check-bold span; render_boolean(False) emits close-thick.
        self.assertIn("mdi-check-bold", om.get_value_display())
        om._value = False
        self.assertIn("mdi-close-thick", om.get_value_display())

    def test_get_value_display_url_returns_linkified_anchor(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_URL, value="https://example.com")
        rendered = om.get_value_display()
        self.assertIn('href="https://example.com"', rendered)
        self.assertIn(">https://example.com<", rendered)

    def test_get_value_display_markdown_renders_html(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_MARKDOWN, value="**bold**")
        rendered = om.get_value_display()
        self.assertIn("<strong>bold</strong>", rendered)

    def test_get_value_display_json_pretty_prints(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_JSON, value={"key": "val"})
        rendered = om.get_value_display()
        self.assertIn("language-json", rendered)
        self.assertIn("key", rendered)

    def test_get_value_display_multiselect_joins_with_commas(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_MULTISELECT, value=["red", "blue"])
        self.assertEqual(om.get_value_display(), "red, blue")

    def test_get_value_display_contact_team_returns_linkified_contact(self):
        contact = Contact.objects.first()
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM, contact=contact)
        rendered = om.get_value_display()
        self.assertIn(contact.get_absolute_url(), rendered)
        self.assertIn(str(contact), rendered)

    def test_get_value_display_contact_team_returns_linkified_team(self):
        team = Team.objects.first()
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM, team=team)
        rendered = om.get_value_display()
        self.assertIn(team.get_absolute_url(), rendered)
        self.assertIn(str(team), rendered)

    def test_get_value_display_contact_team_returns_none_when_neither_set(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM)
        self.assertIsNone(om.get_value_display())

    def test_get_value_display_returns_none_when_value_is_none(self):
        om = self._make_om(MetadataTypeDataTypeChoices.TYPE_TEXT, value=None)
        self.assertIsNone(om.get_value_display())


class RoleTest(ModelTestCases.BaseModelTestCase):
    """Tests for `Role` model class."""

    model = Role

    def test_get_for_models(self):
        """Test get_for_models returns a Roles for those models."""

        device_ct = ContentType.objects.get_for_model(Device)
        ipaddress_ct = ContentType.objects.get_for_model(IPAddress)

        roles = Role.objects.filter(content_types__in=[device_ct, ipaddress_ct])
        self.assertQuerySetEqualAndNotEmpty(Role.objects.get_for_models([Device, IPAddress]), roles)


class SavedViewTest(ModelTestCases.BaseModelTestCase):
    model = SavedView

    def setUp(self):
        self.user = User.objects.create_user(username="Saved View test user")
        self.sv = SavedView.objects.create(name="Saved View", owner=self.user, view="dcim:location_list")

    def test_is_global_default_saved_view_is_shared_automatically(self):
        self.sv.is_global_default = True
        self.sv.save()
        self.assertEqual(self.sv.is_shared, True)

    def test_setting_new_global_default_saved_view_unset_old_global_default_saved_view(self):
        self.old_global_sv = SavedView.objects.create(
            name="Old Global Saved View", owner=self.user, view="dcim:location_list", is_global_default=True
        )

        self.new_global_sv = SavedView.objects.create(
            name="New Global Saved View", owner=self.user, view="dcim:location_list"
        )
        self.new_global_sv.is_global_default = True
        self.new_global_sv.save()
        self.old_global_sv.refresh_from_db()
        self.assertEqual(self.new_global_sv.is_shared, True)
        self.assertEqual(self.old_global_sv.is_global_default, False)

    def test_multiple_global_default_saved_views_can_exist_for_different_views(self):
        self.device_global_sv = SavedView.objects.create(
            name="Device Global Saved View", owner=self.user, view="dcim:device_list", is_global_default=True
        )
        self.device_global_sv.save()
        self.location_global_sv = SavedView.objects.create(
            name="Location Global Saved View", owner=self.user, view="dcim:location_list", is_global_default=True
        )
        self.location_global_sv.save()
        self.ipaddress_global_sv = SavedView.objects.create(
            name="IP Address Global Saved View", owner=self.user, view="ipam:ipaddress_list", is_global_default=True
        )
        self.ipaddress_global_sv.save()
        self.assertEqual(self.device_global_sv.is_shared, True)
        self.assertEqual(self.location_global_sv.is_shared, True)
        self.assertEqual(self.ipaddress_global_sv.is_shared, True)

    def test_clean_normalizes_pagination_count_to_int(self):
        for value in [50, "50", " 50 ", 50.0]:
            with self.subTest(pagination_count=value):
                self.sv.config = {"pagination_count": value}
                self.sv.full_clean()
                self.assertEqual(self.sv.config["pagination_count"], 50)
                self.assertIs(type(self.sv.config["pagination_count"]), int)

    def test_clean_rejects_invalid_config(self):
        invalid_configs = [
            {"pagination_count": {"a": 1}},
            {"pagination_count": [1, 2]},
            {"pagination_count": "abc"},
            {"pagination_count": "1.5"},
            {"pagination_count": None},
            {"pagination_count": 0},
            {"pagination_count": -5},
            {"pagination_count": 1.5},
            {"pagination_count": True},
            [1, 2],
            "string",
        ]
        for config in invalid_configs:
            with self.subTest(config=config):
                self.sv.config = config
                with self.assertRaises(ValidationError) as cm:
                    self.sv.full_clean()
                self.assertIn("config", cm.exception.message_dict)


@override_settings(TIME_ZONE="UTC")
class ScheduledJobTest(ModelTestCases.BaseModelTestCase):
    """Tests for the `ScheduledJob` model class."""

    model = ScheduledJob

    def setUp(self):
        self.user = User.objects.create_user(username="scheduledjobuser")
        self.job_model = JobModel.objects.get(name="TestPassJob")

        self.daily_utc_job = ScheduledJob.objects.create(
            name="Daily UTC Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        self.daily_est_job = ScheduledJob.objects.create(
            name="Daily EST Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=ZoneInfo("America/New_York")),
            time_zone=ZoneInfo("America/New_York"),
        )
        self.crontab_utc_job = ScheduledJob.create_schedule(
            job_model=self.job_model,
            user=self.user,
            name="Crontab UTC Job",
            interval=JobExecutionType.TYPE_CUSTOM,
            crontab="0 17 * * *",
            job_kwargs={},
        )
        self.crontab_est_job = ScheduledJob.objects.create(
            name="Crontab EST Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            interval=JobExecutionType.TYPE_CUSTOM,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=ZoneInfo("America/New_York")),
            time_zone=ZoneInfo("America/New_York"),
            crontab="0 17 * * *",
        )
        self.one_off_utc_job = ScheduledJob.objects.create(
            name="One-off UTC Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            interval=JobExecutionType.TYPE_FUTURE,
            start_time=datetime(year=2050, month=1, day=22, hour=0, minute=0, tzinfo=ZoneInfo("UTC")),
            time_zone=ZoneInfo("UTC"),
        )
        self.one_off_est_job = ScheduledJob.create_schedule(
            job_model=self.job_model,
            user=self.user,
            name="One-off EST Job",
            interval=JobExecutionType.TYPE_FUTURE,
            start_time=datetime(year=2050, month=1, day=22, hour=0, minute=0, tzinfo=ZoneInfo("America/New_York")),
            job_kwargs={},
        )
        self.one_off_immediately_job = ScheduledJob.create_schedule(
            job_model=self.job_model,
            user=self.user,
            name="One-off IMMEDIATELY job",
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            start_time=now(),
            job_kwargs={},
        )

    def test_scheduled_job_queue_setter(self):
        """Test the queue property setter on ScheduledJob."""
        invalid_queue = "Invalid job Queue"
        with self.assertRaises(ValidationError) as cm:
            self.daily_utc_job.queue = invalid_queue
            self.daily_utc_job.validated_save()
        self.assertIn(f"Job Queue {invalid_queue} does not exist in the database.", str(cm.exception))

    def test_schedule(self):
        """Test the schedule property."""
        with self.subTest("Test TYPE_DAILY schedules"):
            daily_utc_schedule = self.daily_utc_job.schedule
            daily_est_schedule = self.daily_est_job.schedule
            self.assertIsInstance(daily_utc_schedule, TzAwareCrontab)
            self.assertIsInstance(daily_est_schedule, TzAwareCrontab)
            self.assertNotEqual(daily_utc_schedule, daily_est_schedule)
            # Crontabs are validated in test_to_cron()

        with self.subTest("Test TYPE_CUSTOM schedules"):
            crontab_utc_schedule = self.crontab_utc_job.schedule
            crontab_est_schedule = self.crontab_est_job.schedule
            self.assertIsInstance(crontab_utc_schedule, TzAwareCrontab)
            self.assertIsInstance(crontab_est_schedule, TzAwareCrontab)
            self.assertNotEqual(crontab_utc_schedule, crontab_est_schedule)
            # Crontabs are validated in test_to_cron()

        with self.subTest("Test TYPE_FUTURE schedules"):
            # TYPE_FUTURE schedules are one off, not cron tabs:
            self.assertEqual(self.one_off_utc_job.schedule.clocked_time, self.one_off_utc_job.start_time)
            self.assertEqual(self.one_off_est_job.schedule.clocked_time, self.one_off_est_job.start_time)
            self.assertEqual(
                self.one_off_est_job.schedule.clocked_time - self.one_off_utc_job.schedule.clocked_time,
                timedelta(hours=5),
            )

        with self.subTest("Test TYPE IMMEDIATELY schedules"):
            self.assertTrue(self.one_off_immediately_job.one_off)
            self.assertEqual(self.one_off_immediately_job.interval, JobExecutionType.TYPE_FUTURE)

    def test_to_cron(self):
        """Test the to_cron() method and its interaction with time zone variants."""

        with self.subTest("Test TYPE_DAILY schedule with UTC time zone and UTC schedule time zone"):
            self.daily_utc_job.refresh_from_db()
            daily_utc_schedule = self.daily_utc_job.to_cron()
            self.assertEqual(daily_utc_schedule.tz, ZoneInfo("UTC"))
            self.assertEqual(daily_utc_schedule.hour, {17})
            self.assertEqual(daily_utc_schedule.minute, {0})
            last_run = datetime(2050, 1, 21, 17, 0, tzinfo=ZoneInfo("UTC"))
            with time_machine.travel("2050-01-22 16:59 +0000"):
                is_due, _ = daily_utc_schedule.is_due(last_run_at=last_run)
                self.assertFalse(is_due)
            with time_machine.travel("2050-01-22 17:00 +0000"):
                is_due, _ = daily_utc_schedule.is_due(last_run_at=last_run)
                self.assertTrue(is_due)

        with self.subTest("Test TYPE_DAILY schedule with UTC time zone and EST schedule time zone"):
            self.daily_est_job.refresh_from_db()
            daily_est_schedule = self.daily_est_job.to_cron()
            self.assertEqual(daily_est_schedule.tz, ZoneInfo("America/New_York"))
            self.assertEqual(daily_est_schedule.hour, {17})
            self.assertEqual(daily_est_schedule.minute, {0})
            last_run = datetime(2050, 1, 21, 22, 0, tzinfo=ZoneInfo("UTC"))
            with time_machine.travel("2050-01-22 21:59 +0000"):
                is_due, _ = daily_est_schedule.is_due(last_run_at=last_run)
                self.assertFalse(is_due)
            with time_machine.travel("2050-01-22 22:00 +0000"):
                is_due, _ = daily_est_schedule.is_due(last_run_at=last_run)
                self.assertTrue(is_due)

        with self.subTest("Test TYPE_CUSTOM schedule with UTC time zone and UTC schedule time zone"):
            self.crontab_utc_job.refresh_from_db()
            crontab_utc_schedule = self.crontab_utc_job.to_cron()
            self.assertEqual(crontab_utc_schedule.tz, ZoneInfo("UTC"))
            self.assertEqual(crontab_utc_schedule.hour, {17})
            self.assertEqual(crontab_utc_schedule.minute, {0})

        with self.subTest("Test TYPE_CUSTOM schedule with UTC time zone and EST schedule time zone"):
            self.crontab_est_job.refresh_from_db()
            crontab_est_schedule = self.crontab_est_job.to_cron()
            self.assertEqual(crontab_est_schedule.tz, ZoneInfo("America/New_York"))
            self.assertEqual(crontab_est_schedule.hour, {17})
            self.assertEqual(crontab_est_schedule.minute, {0})

        with self.subTest("Test TYPE_FUTURE schedules do not map to cron"):
            with self.assertRaises(ValueError):
                self.one_off_utc_job.to_cron()
            with self.assertRaises(ValueError):
                self.one_off_est_job.to_cron()

        with override_settings(TIME_ZONE="America/New_York"):
            with self.subTest("Test TYPE_DAILY schedule with EST time zone and UTC schedule time zone"):
                self.daily_utc_job.refresh_from_db()
                daily_utc_schedule = self.daily_utc_job.to_cron()
                self.assertEqual(daily_utc_schedule.tz, ZoneInfo("UTC"))
                self.assertEqual(daily_utc_schedule.hour, {17})
                self.assertEqual(daily_utc_schedule.minute, {0})
                last_run = datetime(2050, 1, 21, 12, 0, tzinfo=ZoneInfo("America/New_York"))
                with time_machine.travel("2050-01-22 11:59 -0500"):
                    is_due, _ = daily_utc_schedule.is_due(last_run_at=last_run)
                    self.assertFalse(is_due)
                with time_machine.travel("2050-01-22 12:00 -0500"):
                    is_due, _ = daily_utc_schedule.is_due(last_run_at=last_run)
                    self.assertTrue(is_due)

            with self.subTest("Test TYPE_DAILY schedule with EST time zone and EST schedule time zone"):
                self.daily_est_job.refresh_from_db()
                daily_est_schedule = self.daily_est_job.to_cron()
                self.assertEqual(daily_est_schedule.tz, ZoneInfo("America/New_York"))
                self.assertEqual(daily_est_schedule.hour, {17})
                self.assertEqual(daily_est_schedule.minute, {0})
                last_run = datetime(2050, 1, 21, 22, 0, tzinfo=ZoneInfo("America/New_York"))
                with time_machine.travel("2050-01-22 16:59 -0500"):
                    is_due, _ = daily_est_schedule.is_due(last_run_at=last_run)
                    self.assertFalse(is_due)
                with time_machine.travel("2050-01-22 17:00 -0500"):
                    is_due, _ = daily_est_schedule.is_due(last_run_at=last_run)
                    self.assertTrue(is_due)

            with self.subTest("Test TYPE_CUSTOM schedule with EST time zone and UTC schedule time zone"):
                self.crontab_utc_job.refresh_from_db()
                crontab_utc_schedule = self.crontab_utc_job.to_cron()
                self.assertEqual(crontab_utc_schedule.tz, ZoneInfo("UTC"))
                self.assertEqual(crontab_utc_schedule.hour, {17})
                self.assertEqual(crontab_utc_schedule.minute, {0})

            with self.subTest("Test TYPE_CUSTOM schedule with EST time zone and EST schedule time zone"):
                self.crontab_est_job.refresh_from_db()
                crontab_est_schedule = self.crontab_est_job.to_cron()
                self.assertEqual(crontab_est_schedule.tz, ZoneInfo("America/New_York"))
                self.assertEqual(crontab_est_schedule.hour, {17})
                self.assertEqual(crontab_est_schedule.minute, {0})

    def test_crontab_dst(self):
        """Test that TYPE_CUSTOM behavior around DST is as expected."""
        cronjob = ScheduledJob.objects.create(
            name="DST Aware Cronjob",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            enabled=False,
            interval=JobExecutionType.TYPE_CUSTOM,
            start_time=datetime(year=2024, month=1, day=1, hour=17, minute=0, tzinfo=ZoneInfo("America/New_York")),
            crontab="0 17 * * *",  # 5 PM local time
            time_zone=ZoneInfo("America/New_York"),
        )

        # Before DST takes effect
        with self.subTest("Test UTC time zone with EST job"):
            cronjob.refresh_from_db()
            crontab = cronjob.to_cron()
            with time_machine.travel("2024-03-09 21:59 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-09 22:00 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        with self.subTest("Test EST time zone with EST job"), override_settings(TIME_ZONE="America/New_York"):
            cronjob.refresh_from_db()
            crontab = cronjob.to_cron()
            with time_machine.travel("2024-03-09 16:59 -0500"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-09 17:00 -0500"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        # Day that DST takes effect
        with self.subTest("Test UTC time zone with EDT job"):
            cronjob.refresh_from_db()
            crontab = cronjob.to_cron()
            with time_machine.travel("2024-03-10 20:59 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-10 21:00 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        with self.subTest("Test EDT time zone with EDT job"), override_settings(TIME_ZONE="America/New_York"):
            cronjob.refresh_from_db()
            crontab = cronjob.to_cron()
            with time_machine.travel("2024-03-10 16:59 -0400"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-10 17:00 -0400"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

    def test_daily_dst(self):
        """Test the interaction of TYPE_DAILY around DST."""
        daily = ScheduledJob.objects.create(
            name="Daily Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            enabled=False,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2024, month=1, day=1, hour=17, minute=0, tzinfo=ZoneInfo("America/New_York")),
            time_zone=ZoneInfo("America/New_York"),
        )

        # Before DST takes effect
        with self.subTest("Test UTC time zone with EST job"):
            daily.refresh_from_db()
            crontab = daily.to_cron()
            with time_machine.travel("2024-03-09 21:59 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-09 22:00 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        with self.subTest("Test EST time zone with EST job"), override_settings(TIME_ZONE="America/New_York"):
            daily.refresh_from_db()
            crontab = daily.to_cron()
            with time_machine.travel("2024-03-09 16:59 -0500"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-09 17:00 -0500"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 8, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        # Day that DST takes effect
        with self.subTest("Test UTC time zone with EDT job"):
            daily.refresh_from_db()
            crontab = daily.to_cron()
            with time_machine.travel("2024-03-10 20:59 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-10 21:00 +0000"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

        with self.subTest("Test EDT time zone with EDT job"), override_settings(TIME_ZONE="America/New_York"):
            daily.refresh_from_db()
            crontab = daily.to_cron()
            with time_machine.travel("2024-03-10 16:59 -0400"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertFalse(is_due)
            with time_machine.travel("2024-03-10 17:00 -0400"):
                is_due, _ = crontab.is_due(last_run_at=datetime(2024, 3, 9, 17, 0, tzinfo=ZoneInfo("America/New_York")))
                self.assertTrue(is_due)

    def test_on_workflow_initiated(self):
        """Should set status to PENDING and disable the job."""
        approval_workflow = mock.Mock()
        self.assertTrue(self.daily_utc_job.enabled)
        self.daily_utc_job.on_workflow_initiated(approval_workflow)
        self.daily_utc_job.refresh_from_db()
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.PENDING)
        self.assertTrue(self.daily_utc_job.approval_required)
        self.assertFalse(self.daily_utc_job.enabled)

    def test_on_workflow_approved(self):
        """Should set status to ACTIVE, enable the job and set decision_date."""
        decision_date = datetime(2025, 1, 1, tzinfo=ZoneInfo("UTC"))
        approval_workflow = mock.Mock()
        approval_workflow.decision_date = decision_date
        self.daily_utc_job.on_workflow_approved(approval_workflow)
        self.daily_utc_job.refresh_from_db()
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.ACTIVE)
        self.assertTrue(self.daily_utc_job.enabled)
        self.assertEqual(self.daily_utc_job.decision_date, decision_date)
        self.assertFalse(self.daily_utc_job.approval_required)

    def test_on_workflow_denied(self):
        """Should set status to DENIED, disable the job and set decision_date."""
        decision_date = datetime(2025, 1, 1, tzinfo=ZoneInfo("UTC"))
        approval_workflow = mock.Mock()
        approval_workflow.decision_date = decision_date
        self.daily_utc_job.on_workflow_denied(approval_workflow)
        self.daily_utc_job.refresh_from_db()
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.DENIED)
        self.assertFalse(self.daily_utc_job.enabled)
        self.assertEqual(self.daily_utc_job.decision_date, decision_date)
        self.assertFalse(self.daily_utc_job.approval_required)

    def test_last_run_at_not_set_on_save(self):
        """Test that save() does not set a fake last_run_at for any interval type."""
        for job, interval_type in [
            (self.daily_utc_job, JobExecutionType.TYPE_DAILY),
            (self.crontab_utc_job, JobExecutionType.TYPE_CUSTOM),
            (self.one_off_utc_job, JobExecutionType.TYPE_FUTURE),
        ]:
            with self.subTest(interval_type=interval_type):
                job.refresh_from_db()
                self.assertIsNone(job.last_run_at)

        for interval_type in [JobExecutionType.TYPE_WEEKLY, JobExecutionType.TYPE_HOURLY]:
            with self.subTest(interval_type=interval_type):
                job = ScheduledJob.objects.create(
                    name=f"{interval_type} Job",
                    task="pass_job.TestPassJob",
                    job_model=self.job_model,
                    interval=interval_type,
                    start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
                    time_zone=get_default_timezone(),
                )
                job.refresh_from_db()
                self.assertIsNone(job.last_run_at)

    def test_disabled_job_last_run_at_cleared(self):
        """Test that disabling a job clears last_run_at."""
        self.daily_utc_job.last_run_at = now()
        self.daily_utc_job.save()
        self.assertIsNotNone(self.daily_utc_job.last_run_at)
        self.daily_utc_job.enabled = False
        self.daily_utc_job.save()
        self.assertIsNone(self.daily_utc_job.last_run_at)

    def test_schedule_entry_sets_last_run_at(self):
        """Test that NautobotScheduleEntry sets last_run_at to start_time - 1 minute when model has no last_run_at."""

        for job, interval_type in [
            (self.daily_utc_job, JobExecutionType.TYPE_DAILY),
            (self.crontab_est_job, JobExecutionType.TYPE_CUSTOM),
        ]:
            with self.subTest(interval_type=interval_type):
                job.refresh_from_db()
                self.assertIsNone(job.last_run_at)
                entry = NautobotScheduleEntry(model=job)
                expected = job.start_time - timedelta(minutes=1)
                self.assertEqual(entry.last_run_at, expected)

    def test_schedule_entry_is_due_not_immediate(self):
        """Test that new scheduled jobs with last_run_at=None do not run immediately.

        Integration test verifying that NautobotScheduleEntry.is_due() (called by celery-beat
        on each tick) correctly waits for the next crontab match instead of running ASAP.
        Regression test for https://github.com/nautobot/nautobot/issues/8316
        """

        with self.subTest("TYPE_CUSTOM crontab job should not be immediately due"):
            with time_machine.travel("2050-01-22 12:00 +0000"):
                crontab_job = ScheduledJob.objects.create(
                    name="Crontab Not Due Job",
                    task="pass_job.TestPassJob",
                    job_model=self.job_model,
                    user=self.user,
                    interval=JobExecutionType.TYPE_CUSTOM,
                    start_time=datetime(year=2050, month=1, day=22, hour=11, minute=0, tzinfo=ZoneInfo("UTC")),
                    time_zone=ZoneInfo("UTC"),
                    crontab="0 17 * * *",  # 5 PM UTC — 5 hours away from "now"
                )
                self.assertIsNone(crontab_job.last_run_at)
                entry = NautobotScheduleEntry(model=crontab_job)
                is_due, next_run_delay = entry.is_due()
                self.assertFalse(is_due, "TYPE_CUSTOM job should not be immediately due")
                self.assertGreater(next_run_delay, 3600, "Next run delay should be hours away, not seconds")

        with self.subTest("TYPE_CUSTOM crontab job should be due at crontab match time"):
            with time_machine.travel("2050-01-22 17:00 +0000"):
                entry = NautobotScheduleEntry(model=crontab_job)
                is_due, _ = entry.is_due()
                self.assertTrue(is_due, "TYPE_CUSTOM job should be due when crontab matches")

        with self.subTest("TYPE_DAILY job should not be immediately due"):
            with time_machine.travel("2050-01-22 12:00 +0000"):
                daily_job = ScheduledJob.objects.create(
                    name="Daily Not Due Job",
                    task="pass_job.TestPassJob",
                    job_model=self.job_model,
                    user=self.user,
                    interval=JobExecutionType.TYPE_DAILY,
                    start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=ZoneInfo("UTC")),
                    time_zone=ZoneInfo("UTC"),
                )
                self.assertIsNone(daily_job.last_run_at)
                entry = NautobotScheduleEntry(model=daily_job)
                is_due, next_run_delay = entry.is_due()
                self.assertFalse(is_due, "TYPE_DAILY job should not be immediately due")

        with self.subTest("TYPE_DAILY job should be due at scheduled time"):
            with time_machine.travel("2050-01-23 17:00 +0000"):
                entry = NautobotScheduleEntry(model=daily_job)
                is_due, _ = entry.is_due()
                self.assertTrue(is_due, "TYPE_DAILY job should be due at its scheduled time")

    def test_custom_schedule_start_time_is_next_crontab_match(self):
        """Test that create_schedule sets start_time to the next crontab match when no start_time is provided."""
        with time_machine.travel("2050-01-22 12:00 +0000"):
            job = ScheduledJob.create_schedule(
                job_model=self.job_model,
                user=self.user,
                name="Custom No Start Time",
                interval=JobExecutionType.TYPE_CUSTOM,
                crontab="0 17 * * *",  # 5 PM daily
                job_kwargs={},
            )
            # start_time should be the next crontab match (2050-01-22 17:00 UTC), not ~now
            self.assertEqual(job.start_time.hour, 17)
            self.assertEqual(job.start_time.minute, 0)
            self.assertEqual(job.start_time.date(), datetime(2050, 1, 22).date())

    def test_custom_schedule_start_time_all_crontab_fields(self):
        """Test that create_schedule correctly computes the next match for a fully specified crontab."""
        # "5 4 3 2 1" = minute=5, hour=4, day_of_month=3, month=February, day_of_week=Monday
        # Next Feb 3 from 2050-01-22 is 2050-02-03 at 04:05 UTC
        with time_machine.travel("2050-01-22 12:00 +0000"):
            job = ScheduledJob.create_schedule(
                job_model=self.job_model,
                user=self.user,
                name="Custom All Fields",
                interval=JobExecutionType.TYPE_CUSTOM,
                crontab="5 4 3 2 1",
                job_kwargs={},
            )
            self.assertEqual(job.start_time.minute, 5)
            self.assertEqual(job.start_time.hour, 4)
            self.assertEqual(job.start_time.month, 2)
            self.assertEqual(job.start_time.day, 3)

    def test_create_schedule_uses_extra_kwargs_when_job_kwargs_none(self):
        """Ensure deprecated extra_kwargs are used when job_kwargs is None."""
        extra_kwargs = {"foo": "bar"}

        with self.assertLogs("nautobot.extras.models", level="WARNING") as log_cm:
            job = ScheduledJob.create_schedule(
                job_model=self.job_model,
                user=self.user,
                name="Deprecated kwargs fallback",
                interval=JobExecutionType.TYPE_CUSTOM,
                crontab="5 4 3 2 1",
                **extra_kwargs,
            )

        self.assertTrue(
            any(
                "Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"
                in msg
                for msg in log_cm.output
            ),
            f"Expected a warning log about the deprecated `**job_kwargs` failure, got: {log_cm.output}",
        )

        self.assertEqual(job.kwargs.get("foo"), "bar")

    def test_create_schedule_raises_when_no_kwargs_provided(self):
        """Ensure ValueError is raised if both job_kwargs and extra_kwargs are missing."""
        with self.assertRaises(ValueError) as err:
            ScheduledJob.create_schedule(
                job_model=self.job_model,
                user=self.user,
                name="Missing kwargs",
                interval=JobExecutionType.TYPE_CUSTOM,
                crontab="5 4 3 2 1",
            )
        self.assertEqual(str(err.exception), "`job_kwargs` has to be defined.")

    def test_on_workflow_canceled(self):
        """Should set status to CANCELED, disable the job and set decision_date."""
        decision_date = datetime(2025, 1, 1, tzinfo=ZoneInfo("UTC"))
        approval_workflow = mock.Mock()
        approval_workflow.decision_date = decision_date
        self.assertIsNone(self.daily_utc_job.decision_date)
        self.daily_utc_job.on_workflow_canceled(approval_workflow)
        self.daily_utc_job.refresh_from_db()
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.CANCELED)
        self.assertFalse(self.daily_utc_job.enabled)
        self.assertEqual(self.daily_utc_job.decision_date, decision_date)
        self.assertFalse(self.daily_utc_job.approval_required)

    def test_save_sets_completed_when_enabled_turned_off(self):
        """When celery beat finishes a one-off job it sets enabled=False — status should flip to COMPLETED."""
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.ACTIVE)
        self.daily_utc_job.enabled = False
        self.daily_utc_job.save()
        self.daily_utc_job.refresh_from_db()
        self.assertEqual(self.daily_utc_job.state, ScheduledJobStateChoices.COMPLETED)
        self.assertFalse(self.daily_utc_job.approval_required)

    def test_save_does_not_override_non_active_status_when_disabled(self):
        """Disabling a job that is already PENDING/DENIED/CANCELED should not overwrite the status."""
        for state in [
            ScheduledJobStateChoices.PENDING,
            ScheduledJobStateChoices.DENIED,
            ScheduledJobStateChoices.CANCELED,
        ]:
            with self.subTest(state=state):
                self.daily_utc_job.enabled = False
                self.daily_utc_job.state = state
                self.daily_utc_job.save()
                self.daily_utc_job.refresh_from_db()
                self.assertEqual(self.daily_utc_job.state, state)

    def test_schedule_entry_records_failure_when_user_is_null(self):
        """ScheduledJob with user=None should: create failed JobResult, disable, set state=ERRORED."""

        scheduled_job = ScheduledJob.objects.create(
            name="Null User Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=None,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        entry = NautobotScheduleEntry(model=scheduled_job)
        scheduled_job.refresh_from_db()
        self.assertFalse(scheduled_job.enabled)
        self.assertEqual(scheduled_job.state, ScheduledJobStateChoices.ERRORED)
        self.assertNotIn("nautobot_job_user_id", entry.options)

        job_results = JobResult.objects.filter(scheduled_job=scheduled_job)
        self.assertEqual(job_results.count(), 1)
        job_result = job_results.first()
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertIsNone(job_result.user)
        self.assertIn("originating user has been removed", job_result.traceback)
        log_entries = JobLogEntry.objects.filter(job_result=job_result)
        self.assertEqual(log_entries.count(), 1)
        self.assertEqual(log_entries.first().log_level, "error")

    def test_schedule_entry_records_failure_when_user_is_orphan_fk(self):
        """When user_id refers to a deleted user (FK orphan), behave like user=None."""

        scheduled_job = ScheduledJob.objects.create(
            name="Orphan FK Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=self.user,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        # Simulate a FK orphan: a user_id that doesn't correspond to any auth_user row.
        # We can't write the orphan to the DB on MySQL (FK enforced on UPDATE), so we
        # mutate the in-memory model instead; the schedulers code reads from the in-memory
        # model and that's the code path we want to verify.
        scheduled_job.user_id = uuid.uuid4()

        entry = NautobotScheduleEntry(model=scheduled_job)
        scheduled_job.refresh_from_db()
        self.assertIsNone(scheduled_job.user_id)
        self.assertFalse(scheduled_job.enabled)
        self.assertEqual(scheduled_job.state, ScheduledJobStateChoices.ERRORED)
        self.assertNotIn("nautobot_job_user_id", entry.options)
        self.assertEqual(JobResult.objects.filter(scheduled_job=scheduled_job).count(), 1)

    def test_schedule_entry_with_valid_user_does_not_record_failure(self):
        """Sanity check: a valid user should not trigger the failure path."""

        scheduled_job = ScheduledJob.objects.create(
            name="Valid User Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=self.user,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        entry = NautobotScheduleEntry(model=scheduled_job)
        scheduled_job.refresh_from_db()
        self.assertTrue(scheduled_job.enabled)
        self.assertEqual(entry.options["nautobot_job_user_id"], self.user.id)
        self.assertEqual(JobResult.objects.filter(scheduled_job=scheduled_job).count(), 0)

    def test_schedule_entry_missing_user_skips_jobresult_when_job_model_is_none(self):
        """If both user and job_model are missing, no JobResult is created (can't construct one without job_model)."""
        scheduled_job = ScheduledJob.objects.create(
            name="No Job Model Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=None,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        # job_model is required at the DB layer, but the in-memory mutation exercises the
        # `_record_missing_user_failure` early-return path.
        scheduled_job.job_model = None

        NautobotScheduleEntry(model=scheduled_job)

        scheduled_job.refresh_from_db()
        self.assertFalse(scheduled_job.enabled)
        self.assertEqual(JobResult.objects.filter(scheduled_job=scheduled_job).count(), 0)

    def test_schedule_entry_missing_user_swallows_jobresult_creation_failure(self):
        """A failure during JobResult/JobLogEntry creation must not crash celery beat — the schedule is still disabled."""
        scheduled_job = ScheduledJob.objects.create(
            name="JobResult Create Fails Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=None,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        with mock.patch(
            "nautobot.core.celery.schedulers.JobResult.objects.create",
            side_effect=RuntimeError("simulated bookkeeping failure"),
        ):
            # Must not propagate the exception.
            NautobotScheduleEntry(model=scheduled_job)

        scheduled_job.refresh_from_db()
        self.assertFalse(scheduled_job.enabled)
        self.assertEqual(scheduled_job.state, ScheduledJobStateChoices.ERRORED)
        self.assertEqual(JobResult.objects.filter(scheduled_job=scheduled_job).count(), 0)

    def test_apply_async_skips_dispatch_when_user_is_missing(self):
        """When the entry lacks `nautobot_job_user_id`, apply_async returns None without dispatching."""
        from nautobot.core.celery.schedulers import NautobotDatabaseScheduler

        scheduled_job = ScheduledJob.objects.create(
            name="Apply Async Skip Job",
            task="pass_job.TestPassJob",
            job_model=self.job_model,
            user=None,
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            time_zone=get_default_timezone(),
        )
        entry = NautobotScheduleEntry(model=scheduled_job)
        self.assertNotIn("nautobot_job_user_id", entry.options)

        scheduler = mock.MagicMock(spec=NautobotDatabaseScheduler)
        scheduler.app = entry.app
        result = NautobotDatabaseScheduler.apply_async(scheduler, entry, advance=False)
        self.assertIsNone(result)
        # Verify the task was never dispatched.
        scheduler.send_task.assert_not_called()

    def test_apply_async_dispatches_to_renamed_job_queue(self):
        """A JobQueue renamed after the schedule was created is used by name when the schedule fires."""
        from nautobot.core.celery.schedulers import NautobotDatabaseScheduler

        job_queue = JobQueue.objects.create(name="original-queue", queue_type=JobQueueTypeChoices.TYPE_CELERY)
        scheduled_job = ScheduledJob.create_schedule(
            job_model=self.job_model,
            user=self.user,
            name="Renamed Queue Job",
            interval=JobExecutionType.TYPE_DAILY,
            start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
            job_queue=job_queue,
            job_kwargs={},
        )
        self.assertNotIn("queue", scheduled_job.celery_kwargs)
        self.assertNotIn("nautobot_job_queue_type", scheduled_job.celery_kwargs)
        entry = NautobotScheduleEntry(model=scheduled_job)

        job_queue.name = "renamed-queue"
        job_queue.validated_save()

        scheduler = mock.MagicMock(spec=NautobotDatabaseScheduler)
        scheduler.app = mock.MagicMock()
        mock_task = scheduler.app.tasks.get.return_value
        NautobotDatabaseScheduler.apply_async(scheduler, entry, advance=False)

        self.assertEqual(mock_task.apply_async.call_args.kwargs["queue"], "renamed-queue")
        job_result = JobResult.objects.get(scheduled_job=scheduled_job)
        self.assertEqual(job_result.celery_kwargs["queue"], "renamed-queue")

    def test_schedule_changed_detects_first_schedule_on_fresh_install(self):
        """
        Regression test for https://github.com/nautobot/nautobot/issues/9864.

        On a fresh install the `ScheduledJobs` tracking row does not exist until the first
        `ScheduledJob` is saved. django-celery-beat's `schedule_changed()` compares
        `ts > (last or ts)`, which is `False` when `last` is `None`, so beat ignores the
        first schedule until it restarts. `NautobotDatabaseScheduler.schedule_changed()`
        must report the appearance of the `ScheduledJobs` row as a change.
        """
        from nautobot.core.celery.schedulers import NautobotDatabaseScheduler

        # Simulate a beat process that has been running since before the ScheduledJobs
        # row existed: `_last_timestamp` is None and no tracking row is present.
        scheduler = NautobotDatabaseScheduler.__new__(NautobotDatabaseScheduler)
        scheduler._last_timestamp = None
        ScheduledJobs.objects.all().delete()

        # `close_old_connections()` is part of beat's connection management and would
        # close the connection Django's TestCase relies on, so stub it out.
        with mock.patch("django_celery_beat.schedulers.close_old_connections"):
            # No scheduled jobs yet: nothing to report.
            self.assertFalse(NautobotDatabaseScheduler.schedule_changed(scheduler))

            # The first ScheduledJob save creates the ScheduledJobs row via post_save signal.
            ScheduledJob.objects.create(
                name="First Scheduled Job",
                task="pass_job.TestPassJob",
                job_model=self.job_model,
                interval=JobExecutionType.TYPE_DAILY,
                start_time=datetime(year=2050, month=1, day=22, hour=17, minute=0, tzinfo=get_default_timezone()),
                time_zone=get_default_timezone(),
            )
            self.assertTrue(NautobotDatabaseScheduler.schedule_changed(scheduler))

            # Once beat has recorded the timestamp, an unchanged row is no longer a change.
            self.assertFalse(NautobotDatabaseScheduler.schedule_changed(scheduler))

    # TODO uncomment when we have a way to setup the NautobotDatabaseScheduler correctly
    # @mock.patch("nautobot.extras.utils.run_kubernetes_job_and_return_job_result")
    # def test_nautobot_database_scheduler_apply_async_method(self, mock_run_kubernetes_job_and_return_job_result):
    #     jq = JobQueue.objects.create(name="kubernetes", queue_type=JobQueueTypeChoices.TYPE_KUBERNETES)
    #     sj = ScheduledJob.objects.create(
    #         name="Export Object List Hourly",
    #         task="nautobot.core.jobs.ExportObjectList",
    #         job_model=JobModel.objects.get(name="Export Object List"),
    #         interval=JobExecutionType.TYPE_HOURLY,
    #         user=User.objects.first(),
    #         approval_required=False,
    #         start_time=datetime.now(ZoneInfo("America/New_York")),
    #         time_zone=ZoneInfo("America/New_York"),
    #         job_queue=jq,
    #         kwargs='{"content_type": 1}',
    #     )
    #     jr = JobResult.objects.create(
    #         name=sj.job_model.name,
    #         job_model=sj.job_model,
    #         scheduled_job=sj,
    #         user=sj.user,
    #     )
    #     mock_run_kubernetes_job_and_return_job_result.return_value = jr
    #     entry = NautobotScheduleEntry(model=sj)
    #     scheduler = NautobotDatabaseScheduler(app=entry.app)
    #     scheduler.apply_async(entry=entry, producer=None, advance=False)
    #     Check scheduled job runs correctly with no job queue
    #     sj.job_queue = None
    #     sj.save()
    #     entry = NautobotScheduleEntry(model=sj)
    #     scheduler = NautobotDatabaseScheduler(app=entry.app)
    #     scheduler.apply_async(entry=entry, producer=None, advance=False)


class SecretTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `Secret` model class.
    """

    model = Secret

    def setUp(self):
        self.environment_secret = Secret.objects.create(
            name="Environment Variable Secret",
            provider="environment-variable",
            parameters={"variable": "NAUTOBOT_TEST_ENVIRONMENT_VARIABLE"},
        )
        self.environment_secret_templated = Secret.objects.create(
            name="Environment Variable Templated Secret",
            provider="environment-variable",
            parameters={"variable": "NAUTOBOT_TEST_{{ obj.name | upper }}"},
        )
        self.text_file_secret = Secret.objects.create(
            name="Text File Secret",
            provider="text-file",
            parameters={"path": os.path.join(tempfile.gettempdir(), "secret-file.txt")},
        )
        self.text_file_secret_templated = Secret.objects.create(
            name="Text File Templated Secret",
            provider="text-file",
            parameters={"path": os.path.join(tempfile.gettempdir(), "{{ obj.name }}", "secret-file.txt")},
        )

        self.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        self.location.name = "nyc"
        self.location.save()

    def test_environment_variable_value_not_found(self):
        """Failure to retrieve an environment variable raises an exception."""
        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_ENVIRONMENT_VARIABLE"!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_ENVIRONMENT_VARIABLE"!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_ENVIRONMENT_VARIABLE"!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret_templated.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret_templated}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_NYC"!',
        )

    def test_environment_variable_value_missing_parameters(self):
        """A mis-defined environment variable secret raises an exception on access."""
        self.environment_secret.parameters = {}

        with self.assertRaises(SecretParametersError) as handler:
            self.environment_secret.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'The "variable" parameter is mandatory!',
        )

        with self.assertRaises(SecretParametersError) as handler:
            self.environment_secret.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'The "variable" parameter is mandatory!',
        )

        with self.assertRaises(SecretParametersError) as handler:
            self.environment_secret.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.environment_secret}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'The "variable" parameter is mandatory!',
        )

    def test_environment_variable_templated_missing_object(self):
        """A templated secret requires an object for context."""
        # Since we're not using Jinja2's StrictUndefined, it just renders as an empty string if obj is omitted or None,
        # For this secret it results in a rendered value of "", which is of course not a defined environment variable.
        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret_templated.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret_templated}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_"!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret_templated.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret_templated}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable "NAUTOBOT_TEST_"!',
        )

    def test_environment_variable_templated_bad_template(self):
        """Error handling."""
        # Malformed Jinja2
        self.environment_secret_templated.parameters["variable"] = "{{ obj."
        with self.assertRaises(SecretParametersError) as handler:
            self.environment_secret_templated.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.environment_secret_templated}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            "expected name or number",
        )

        # Template references attribute not present on the provided obj
        # Since we're not using Jinja2's StrictUndefined, this just renders as an empty string
        self.environment_secret_templated.parameters["variable"] = "{{ obj.primary_ip4 }}"
        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.environment_secret_templated.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.environment_secret_templated}" '
            '(provider "EnvironmentVariableSecretsProvider"): '
            'Undefined environment variable ""!',
        )

    @mock.patch.dict(os.environ, {"NAUTOBOT_TEST_ENVIRONMENT_VARIABLE": "supersecretvalue"})
    def test_environment_variable_value_success(self):
        """Successful retrieval of an environment variable secret."""
        self.assertEqual(self.environment_secret.get_value(), "supersecretvalue")
        # It's OK to pass a context obj even if the secret in question isn't templated
        self.assertEqual(self.environment_secret.get_value(obj=self.location), "supersecretvalue")

    @mock.patch.dict(os.environ, {"NAUTOBOT_TEST_ENVIRONMENT_VARIABLE": ""})
    def test_environment_variable_value_success_empty(self):
        """Successful retrieval of an environment variable secret even if set to an empty string."""
        self.assertEqual(self.environment_secret.get_value(), "")
        # It's OK to pass a context obj even if the secret in question isn't templated
        self.assertEqual(self.environment_secret.get_value(obj=self.location), "")

    @mock.patch.dict(os.environ, {"NAUTOBOT_TEST_NYC": "lessthansecretvalue"})
    def test_environment_variable_templated_success(self):
        """Successful retrieval of a templated environment variable secret."""
        self.assertEqual(self.environment_secret_templated.get_value(obj=self.location), "lessthansecretvalue")

    def test_text_file_clean_validation(self):
        secret = Secret.objects.create(
            name="Path shenanigans",
            provider="text-file",
            parameters={"path": "relative/path/to/file"},
        )
        with self.assertRaises(ValidationError):
            secret.clean()
        secret.parameters = {"path": "/opt/nautobot/../../etc/passwd"}
        with self.assertRaises(ValidationError):
            secret.clean()

    def test_text_file_value_not_found(self):
        """Failure to retrieve a file raises an exception."""
        path = self.text_file_secret.rendered_parameters(obj=None)["path"]
        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.text_file_secret.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            f'File "{path}" not found!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.text_file_secret.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            f'File "{path}" not found!',
        )

        with self.assertRaises(SecretValueNotFoundError) as handler:
            self.text_file_secret.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretValueNotFoundError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            f'File "{path}" not found!',
        )

    def test_text_file_value_missing_parameters(self):
        """A mis-defined text file secret raises an exception."""
        self.text_file_secret.parameters = {}
        with self.assertRaises(SecretParametersError) as handler:
            self.text_file_secret.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            'The "path" parameter is mandatory!',
        )

        with self.assertRaises(SecretParametersError) as handler:
            self.text_file_secret.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            'The "path" parameter is mandatory!',
        )

        with self.assertRaises(SecretParametersError) as handler:
            self.text_file_secret.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretParametersError: Secret "{self.text_file_secret}" (provider "TextFileSecretsProvider"): '
            'The "path" parameter is mandatory!',
        )

    def test_text_file_value_success(self):
        """Successful retrieval of a text file secret."""
        with open(self.text_file_secret.parameters["path"], "w", encoding="utf8") as file_handle:
            file_handle.write("Hello world!")
        try:
            self.assertEqual(self.text_file_secret.get_value(), "Hello world!")
            # It's OK to pass a context obj even if the secret in question isn't templated
            self.assertEqual(self.text_file_secret.get_value(obj=self.location), "Hello world!")
        finally:
            os.remove(self.text_file_secret.parameters["path"])

    def test_text_file_value_stripped(self):
        """Assert that retrieval of a text file secret value is stripped."""
        with open(self.text_file_secret.parameters["path"], "w", encoding="utf8") as file_handle:
            file_handle.write(" Hello world!  \n\n")
        try:
            self.assertEqual(self.text_file_secret.get_value(), "Hello world!")
            # It's OK to pass a context obj even if the secret in question isn't templated
            self.assertEqual(self.text_file_secret.get_value(obj=self.location), "Hello world!")
        finally:
            os.remove(self.text_file_secret.parameters["path"])

    def test_text_file_value_success_empty(self):
        """Successful retrieval of a text file secret from an empty file."""
        with open(self.text_file_secret.parameters["path"], "w", encoding="utf8"):
            pass
        try:
            self.assertEqual(self.text_file_secret.get_value(), "")
            # It's OK to pass a context obj even if the secret in question isn't templated
            self.assertEqual(self.text_file_secret.get_value(obj=self.location), "")
        finally:
            os.remove(self.text_file_secret.parameters["path"])

    def test_text_file_templated_value_success(self):
        """Successful retrieval of a templated text file secret."""
        path = self.text_file_secret_templated.rendered_parameters(obj=self.location)["path"]
        if not os.path.exists(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf8") as file_handle:
            file_handle.write("Hello?")
        try:
            self.assertEqual(self.text_file_secret_templated.get_value(obj=self.location), "Hello?")
        finally:
            os.remove(path)
            os.rmdir(os.path.dirname(path))

    def test_text_file_templated_path_traversal_rejected(self):
        """A templated path that renders with `..` from the object's attributes is rejected."""
        for name in ["..", "../etc", "nyc/../.."]:
            with self.subTest(name=name):
                self.location.name = name
                with self.assertRaises(SecretParametersError) as handler:
                    self.text_file_secret_templated.get_value(obj=self.location)
                self.assertEqual(
                    str(handler.exception),
                    f'SecretParametersError: Secret "{self.text_file_secret_templated}" '
                    '(provider "TextFileSecretsProvider"): Rendered path is invalid: Illegal character sequence in path',
                )

    def test_unknown_provider(self):
        """An unknown/unsupported provider raises an exception."""
        self.environment_secret.provider = "it-is-a-mystery"
        with self.assertRaises(ValidationError) as handler:
            self.environment_secret.clean()
        self.assertEqual(
            str(handler.exception),
            "{'provider': ['No registered provider \"it-is-a-mystery\" is available']}",
        )

        with self.assertRaises(SecretProviderError) as handler:
            self.environment_secret.get_value()
        self.assertEqual(
            str(handler.exception),
            f'SecretProviderError: Secret "{self.environment_secret}" (provider "it-is-a-mystery"): '
            'No registered provider "it-is-a-mystery" is available',
        )

        with self.assertRaises(SecretProviderError) as handler:
            self.environment_secret.get_value(obj=None)
        self.assertEqual(
            str(handler.exception),
            f'SecretProviderError: Secret "{self.environment_secret}" (provider "it-is-a-mystery"): '
            'No registered provider "it-is-a-mystery" is available',
        )

        with self.assertRaises(SecretProviderError) as handler:
            self.environment_secret.get_value(obj=self.location)
        self.assertEqual(
            str(handler.exception),
            f'SecretProviderError: Secret "{self.environment_secret}" (provider "it-is-a-mystery"): '
            'No registered provider "it-is-a-mystery" is available',
        )


class SecretsGroupTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `SecretsGroup` model class.
    """

    model = SecretsGroup

    def setUp(self):
        self.secrets_group = SecretsGroup(name="Secrets Group 1")
        self.secrets_group.validated_save()

        self.environment_secret = Secret.objects.create(
            name="Environment Variable Secret",
            provider="environment-variable",
            parameters={"variable": "NAUTOBOT_TEST_ENVIRONMENT_VARIABLE"},
        )

        SecretsGroupAssociation.objects.create(
            secrets_group=self.secrets_group,
            secret=self.environment_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )

    def test_get_secret_value_no_such_type(self):
        """Looking up a secret type/access type not present in the group is an exception."""
        with self.assertRaises(SecretsGroupAssociation.DoesNotExist):
            # Access type matches but not secret type
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
            )
        with self.assertRaises(SecretsGroupAssociation.DoesNotExist):
            # Secret type matches but not access type
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_NETCONF,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
            )

    def test_get_secret_value_secret_error(self):
        """Looking up a secret may succeed but retrieving its value may fail."""
        with self.assertRaises(SecretValueNotFoundError):
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
            )
        with self.assertRaises(SecretValueNotFoundError):
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
                obj=self.environment_secret,
            )

    @mock.patch.dict(os.environ, {"NAUTOBOT_TEST_ENVIRONMENT_VARIABLE": "supersecretvalue"})
    def test_get_secret_value_success(self):
        """It's possible to successfully look up a secret and its value."""
        self.assertEqual(
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
            ),
            "supersecretvalue",
        )
        self.assertEqual(
            self.secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
                obj=self.environment_secret,
            ),
            "supersecretvalue",
        )


class StaticGroupAssociationTest(ModelTestCases.BaseModelTestCase):
    model = StaticGroupAssociation

    def test_cascade_delete_survives_concurrent_group_delete(self):
        """Deleting a member object succeeds when another request deletes its group mid-cascade."""
        device_type = DeviceType.objects.create(manufacturer=Manufacturer.objects.first(), model="Device Type 1")
        device = Device.objects.create(
            name="Device 1",
            device_type=device_type,
            role=Role.objects.get_for_model(Device).first(),
            location=Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first(),
            status=Status.objects.get_for_model(Device).first(),
        )
        # An empty filter matches every device, so saving the group caches a row for this device.
        group = DynamicGroup.objects.create(
            name="Dynamic Group 1",
            content_type=ContentType.objects.get_for_model(Device),
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
            filter={},
        )
        self.assertTrue(
            StaticGroupAssociation.all_objects.filter(dynamic_group=group, associated_object_id=device.pk).exists()
        )

        user = get_user_model().objects.create_user(username="staticgroupassociationuser")
        with web_request_context(user):
            # What `DELETE /api/dcim/devices/<pk>/` does first: collect the cascade, including the cached row.
            collector = Collector(using="default")
            collector.collect([device])
            # A second request, with its own change_id, deletes the group before the first one reaches `pre_delete`.
            with web_request_context(user, change_id=uuid.uuid4()):
                group.delete()
            # Own savepoint, so a failure here does not also break the context manager's exit query.
            with transaction.atomic():
                collector.delete()

        self.assertFalse(Device.objects.filter(pk=device.pk).exists())


class StatusTest(ModelTestCases.BaseModelTestCase):
    """
    Tests for the `Status` model class.
    """

    model = Status

    def setUp(self):
        self.status = Status.objects.create(name="New Device Status")
        self.status.content_types.add(ContentType.objects.get_for_model(Device))

        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        self.device = Device.objects.create(
            name="Device 1",
            device_type=devicetype,
            role=devicerole,
            location=location,
            status=self.status,
        )

    def test_uniqueness(self):
        with self.assertRaises(IntegrityError):
            Status.objects.create(name=self.status.name)

    def test_delete_protection(self):
        # Protected delete will fail
        with self.assertRaises(ProtectedError):
            self.status.delete()

        # Delete the device
        self.device.delete()

        # Now that it's not in use, delete will succeed.
        self.status.delete()
        self.assertEqual(self.status.pk, None)

    def test_color(self):
        # Valid color
        self.status.color = ColorChoices.COLOR_PURPLE
        self.status.full_clean()

        # Invalid color
        self.status.color = "red"
        with self.assertRaises(ValidationError):
            self.status.full_clean()

    def test_name(self):
        # Test a bunch of wackado names.
        tests = [
            "CAPSLOCK",
            "---;;a;l^^^2ZSsljk¡",
            "-42",
            "392405834ioafdjskl;ajr30894fjakl;fs___π",
        ]
        for test in tests:
            self.status.name = test
            self.status.clean()
            self.status.save()
            self.assertEqual(str(self.status), test)


class TagTest(ModelTestCases.BaseModelTestCase):
    model = Tag

    def test_create_tag_unicode(self):
        instance = Tag(name="Testing Unicode: 台灣")
        instance.save()

        self.assertEqual(instance.name, "Testing Unicode: 台灣")


class JobLogEntryTest(TestCase):  # TODO: change to BaseModelTestCase
    """
    Tests for the JobLogEntry Model.
    """

    def setUp(self):
        module = "pass_job"
        name = "TestPassJob"
        job_class = get_job(f"{module}.{name}")

        self.job_result = JobResult.objects.create(name=job_class.class_path, user=None)

    def test_log_entry_creation(self):
        log = JobLogEntry(
            log_level=LogLevelChoices.LOG_INFO,
            job_result=self.job_result,
            grouping="run",
            message="This is a test",
        )
        log.save()

        self.assertEqual(JobLogEntry.objects.filter(job_result=self.job_result).count(), 1)
        log_object = JobLogEntry.objects.filter(job_result=self.job_result).first()
        self.assertEqual(log_object.message, log.message)
        self.assertEqual(log_object.log_level, log.log_level)
        self.assertEqual(log_object.grouping, log.grouping)


class JobResultTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.job_result = JobResult.objects.create(
            name="JobResultTest",
            status=JobResultStatusChoices.STATUS_PENDING,
            result=None,
            traceback=None,
            date_done=None,
        )

    def _make_eager_result(self, **kwargs):
        """Helper to create an unsaved eager JobResult-like object."""
        defaults = {
            "status": JobResultStatusChoices.STATUS_SUCCESS,
            "result": "Default Eager Result",
            "traceback": None,
        }
        defaults.update(kwargs)
        return JobResult(**defaults)

    def test_passing_invalid_data_into_job_result(self):
        """JobResult.result was changed from TextField to JSONField in https://github.com/nautobot/nautobot/pull/4133/files.
        Assert passing json serializable and non-serializable data into JobResult.result"""

        with self.subTest("Assert Passing Valid data"):
            data = {
                "output": "valid data",
            }
            job_result = JobResult.objects.create(name="ExampleJob1", user=None, result=data)
            self.assertTrue(job_result.present_in_database)
            self.assertEqual(job_result.result, data)

        with self.subTest("Assert Passing Invalid data"):
            with self.assertRaises(TypeError) as err:
                JobResult.objects.create(name="ExampleJob2", user=None, result=lambda: 1)
            self.assertEqual(str(err.exception), "Object of type function is not JSON serializable")

    def test_get_task(self):
        """Assert bug fix for `Cannot resolve keyword 'task_id' into field` #5440"""
        data = {
            "output": "valid data",
        }
        job_result = JobResult.objects.create(name="ExampleJob1", user=None, result=data)

        self.assertEqual(JobResult.objects.get_task(job_result.pk), job_result)

    def test_build_celery_kwargs_base_fields(self):
        """_build_celery_kwargs should always include the core set of keys."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")
        task_queue = job_model.default_job_queue.name

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=task_queue,
        )

        self.assertEqual(result["nautobot_job_job_model_id"], str(job_model.id))
        self.assertEqual(result["nautobot_job_user_id"], str(self.user.id))
        self.assertEqual(result["queue"], task_queue)
        self.assertEqual(result["nautobot_job_profile"], False)
        self.assertEqual(result["nautobot_job_console_log"], False)
        self.assertEqual(result["nautobot_job_ignore_singleton_lock"], False)
        self.assertNotIn("nautobot_job_schedule_id", result)

    def test_build_celery_kwargs_with_additional_options(self):
        """_build_celery_kwargs should correctly pass through additional options."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")
        job_model.soft_time_limit = 120
        job_model.time_limit = 300
        job_model.save()

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
            profile=True,
            console_log=True,
            ignore_singleton_lock=True,
        )

        self.assertTrue(result["nautobot_job_profile"])
        self.assertTrue(result["nautobot_job_console_log"])
        self.assertTrue(result["nautobot_job_ignore_singleton_lock"])
        self.assertIn("soft_time_limit", result)
        self.assertEqual(result["soft_time_limit"], 120)
        self.assertIn("time_limit", result)
        self.assertEqual(result["time_limit"], 300)

    def test_build_celery_kwargs_with_schedule(self):
        """_build_celery_kwargs should include nautobot_job_schedule_id when a schedule is provided."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")
        schedule = ScheduledJob.objects.create(
            name="test_schedule",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=now(),
        )

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
            schedule=schedule,
        )

        self.assertIn("nautobot_job_schedule_id", result)
        self.assertEqual(result["nautobot_job_schedule_id"], schedule.id)

    def test_build_celery_kwargs_zero_time_limits_excluded(self):
        """_build_celery_kwargs should NOT include soft_time_limit/time_limit when they are 0."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")
        job_model.soft_time_limit = 0
        job_model.time_limit = 0
        job_model.save()

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
        )

        self.assertNotIn("soft_time_limit", result)
        self.assertNotIn("time_limit", result)

    def test_build_celery_kwargs_extra_celery_kwargs_are_merged(self):
        """Extra celery_kwargs should be merged into the result."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        extra = {"countdown": 60, "expires": 3600}
        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
            celery_kwargs=extra,
        )

        self.assertEqual(result["countdown"], 60)
        self.assertEqual(result["expires"], 3600)

    def test_build_celery_kwargs_extra_celery_kwargs_override_defaults(self):
        """Extra celery_kwargs can override default keys (e.g. queue), matching the existing TODO behaviour."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
            celery_kwargs={"queue": "custom_queue"},
        )

        self.assertEqual(result["queue"], "custom_queue")

    def test_build_celery_kwargs_none_celery_kwargs_is_safe(self):
        """Passing celery_kwargs=None should not raise and should not add unexpected keys."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        result = JobResult._build_celery_kwargs(
            job_model=job_model,
            user=self.user,
            task_queue=job_model.default_job_queue.name,
            celery_kwargs=None,
        )

        # Only the expected base keys should be present (plus any time limit keys if applicable)
        expected_keys = {
            "nautobot_job_job_model_id",
            "nautobot_job_profile",
            "nautobot_job_console_log",
            "nautobot_job_user_id",
            "nautobot_job_ignore_singleton_lock",
            "nautobot_job_queue_type",
            "queue",
        }
        self.assertEqual(set(result.keys()), expected_keys)

    def test_higher_precedence_status_updates_job_result(self):
        """Eager result with higher precedence should overwrite status and result."""
        eager_result = self._make_eager_result(
            status=JobResultStatusChoices.STATUS_SUCCESS,
            result="Eager Result Test1",
        )

        JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        self.job_result.refresh_from_db()
        self.assertEqual(self.job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
        self.assertEqual(self.job_result.result, "Eager Result Test1")
        self.assertIsNotNone(self.job_result.date_done)

    def test_lower_precedence_status_does_not_overwrite(self):
        """Eager result with lower precedence should not overwrite job_result and status fields."""
        self.job_result.status = JobResultStatusChoices.STATUS_SUCCESS
        self.job_result.result = "Result Higher Precedence"
        self.job_result.save()

        eager_result = self._make_eager_result(
            status=JobResultStatusChoices.STATUS_PENDING,
            result="Lower Precedence",
        )

        JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        self.job_result.refresh_from_db()
        self.assertEqual(self.job_result.status, JobResultStatusChoices.STATUS_SUCCESS)
        self.assertEqual(self.job_result.result, "Result Higher Precedence")

    def test_exception_result_copies_structured_exception(self):
        """Exception results should be converted to structured exc_type / exc_message."""
        exc = ValueError("Exception Test")

        eager_result = self._make_eager_result(
            status=JobResultStatusChoices.STATUS_FAILURE,
            result=exc,
            traceback="traceback text",
        )

        JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        self.job_result.refresh_from_db()
        self.assertEqual(self.job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertEqual(
            self.job_result.result,
            {
                "exc_type": "ValueError",
                "exc_message": "Exception Test",
            },
        )
        self.assertEqual(self.job_result.traceback, "traceback text")

    def test_non_exception_result_without_traceback(self):
        """Successful eager results should not set traceback."""
        eager_result = self._make_eager_result(
            status=JobResultStatusChoices.STATUS_SUCCESS,
            result="ok",
            traceback=None,
        )

        JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        self.job_result.refresh_from_db()
        self.assertEqual(self.job_result.result, "ok")
        self.assertIsNone(self.job_result.traceback)

    def test_date_done_is_not_overwritten_if_already_set(self):
        """Existing date_done should not be replaced."""
        existing_date = now()
        self.job_result.date_done = existing_date
        self.job_result.save()

        eager_result = self._make_eager_result()

        JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        self.job_result.refresh_from_db()
        self.assertEqual(self.job_result.date_done, existing_date)

    def test_save_is_always_called(self):
        """JobResult.save() should always be called."""
        eager_result = self._make_eager_result()

        with mock.patch.object(JobResult, "save", autospec=True) as save_mock:
            JobResult._sync_eager_result_to_job_result(self.job_result, eager_result)

        save_mock.assert_called_once()

    def test_console_log_property(self):
        """console_log property should reflect nautobot_job_console_log from celery_kwargs."""

        with self.subTest("Returns True when nautobot_job_console_log is True"):
            self.job_result.celery_kwargs = {"nautobot_job_console_log": True}
            self.assertTrue(self.job_result.console_log)

        with self.subTest("Returns False when nautobot_job_console_log is False"):
            self.job_result.celery_kwargs = {"nautobot_job_console_log": False}
            self.assertFalse(self.job_result.console_log)

        with self.subTest("Returns False when key is absent"):
            self.job_result.celery_kwargs = {}
            self.assertFalse(self.job_result.console_log)

    def test_log_creates_job_console_entry_when_console_log_enabled(self):
        """log() should create a JobConsoleEntry when nautobot_job_console_log is True."""
        self.job_result.celery_kwargs = {"nautobot_job_console_log": True}
        self.job_result.use_job_logs_db = False
        self.job_result.save()

        self.job_result.log("test message")

        self.assertEqual(JobConsoleEntry.objects.filter(job_result=self.job_result, text="test message").count(), 1)

    def test_log_does_not_create_job_console_entry_when_console_log_not_enabled(self):
        """log() should not create a JobConsoleEntry when nautobot_job_console_log is False or absent."""
        cases = [
            {"nautobot_job_console_log": False},
            {},
        ]

        for celery_kwargs in cases:
            with self.subTest(celery_kwargs=celery_kwargs):
                self.job_result.celery_kwargs = celery_kwargs
                self.job_result.use_job_logs_db = False
                self.job_result.save()

                self.job_result.log("test message")

                self.assertEqual(JobConsoleEntry.objects.filter(job_result=self.job_result).count(), 0)

    @mock.patch("nautobot.extras.models.JobResult.enqueue_job")
    def test_execute_job_uses_extra_kwargs_when_job_kwargs_none(self, mock_enqueue):
        """execute_job should fallback to extra_kwargs and log a warning when job_kwargs=None."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        with self.assertLogs("nautobot.extras.models", level="WARNING") as log_cm:
            JobResult.execute_job(
                job_model,
                self.user,
                foo="bar",
            )

        self.assertTrue(
            any(
                "Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"
                in msg
                for msg in log_cm.output
            ),
            f"Expected a warning log about the deprecated `**job_kwargs` failure, got: {log_cm.output}",
        )

        mock_enqueue.assert_called_once_with(
            job_model,
            self.user,
            foo="bar",
            job_kwargs={"foo": "bar"},
            celery_kwargs=None,
            synchronous=True,
        )

    @mock.patch("nautobot.extras.models.JobResult.enqueue_job")
    def test_execute_job_extract_celery_kwargs_is_are_in_extra_kwargs(self, mock_enqueue):
        """execute_job should extract celery_kwargs when exist in extra_kwargs when job_kwargs=None."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        with self.assertLogs("nautobot.extras.models", level="WARNING") as log_cm:
            JobResult.execute_job(job_model, self.user, foo="bar", celery_kwargs={"test": "test"})

        self.assertTrue(
            any(
                "Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"
                in msg
                for msg in log_cm.output
            ),
            f"Expected a warning log about the deprecated `**job_kwargs` failure, got: {log_cm.output}",
        )

        mock_enqueue.assert_called_once_with(
            job_model,
            self.user,
            foo="bar",
            job_kwargs={"foo": "bar"},
            celery_kwargs={"test": "test"},
            synchronous=True,
        )

    def test_execute_job_raises_when_no_kwargs(self):
        """execute_job should raise if job_kwargs=None and no extra_kwargs provided."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        with self.assertRaises(ValueError) as err:
            JobResult.execute_job(
                job_model,
                self.user,
            )

        self.assertEqual(str(err.exception), "`job_kwargs` has to be defined.")

    @mock.patch("nautobot.extras.jobs.run_job.apply")
    @mock.patch("nautobot.extras.models.JobResult._sync_eager_result_to_job_result")
    def test_enqueue_job_uses_extra_kwargs_when_job_kwargs_none(self, mock_sync, mock_run_job_apply):
        """enqueue_job should fallback to extra_kwargs and log a warning."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        with self.assertLogs("nautobot.extras.models", level="WARNING") as log_cm:
            JobResult.enqueue_job(
                job_model,
                self.user,
                foo="bar",
                synchronous=True,
            )

        self.assertTrue(
            any(
                "Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"
                in msg
                for msg in log_cm.output
            ),
            f"Expected a warning log about the deprecated `**job_kwargs` failure, got: {log_cm.output}",
        )

        job_result = JobResult.objects.first()
        mock_run_job_apply.assert_called_once_with(
            args=[job_model.class_path],
            kwargs={"foo": "bar"},
            task_id=str(job_result.id),
            **job_result.celery_kwargs,
        )
        mock_sync.assert_called_once()

    def test_enqueue_job_raises_when_no_kwargs(self):
        """enqueue_job should raise if job_kwargs=None and no extra_kwargs provided."""
        _, job_model = get_job_class_and_model("pass_job", "TestPassJob")

        with self.assertRaises(ValueError) as err:
            JobResult.enqueue_job(
                job_model,
                self.user,
            )
        self.assertEqual(str(err.exception), "`job_kwargs` has to be defined.")

    def test_queue_type_property(self):
        """queue_type property should prefer celery_kwargs and fallback to JobQueue lookup."""

        with self.subTest("Returns queue type from celery_kwargs when present"):
            self.job_result.celery_kwargs = {"nautobot_job_queue_type": "celery", "queue": "test-default"}
            self.assertEqual(self.job_result.queue_type, "celery")

        with self.subTest("Returns queue type from JobQueue lookup"):
            JobQueue.objects.create(
                name="test-celery",
                queue_type="celery",
            )
            self.job_result.celery_kwargs = {"queue": "test-celery"}
            self.assertEqual(self.job_result.queue_type, "celery")

        with self.subTest("Returns None when JobQueue does not exist"):
            self.job_result.celery_kwargs = {"queue": "does-not-exist"}
            self.assertIsNone(self.job_result.queue_type)

    def test__is_deletable_property(self):
        """_is_deletable should be False for unready results and True once the result is finished."""

        with self.subTest("Not deletable while pending"):
            self.job_result.status = JobResultStatusChoices.STATUS_PENDING
            self.job_result.save()
            self.assertFalse(self.job_result._is_deletable)

        with self.subTest("Not deletable while started"):
            self.job_result.status = JobResultStatusChoices.STATUS_STARTED
            self.job_result.save()
            self.assertFalse(self.job_result._is_deletable)

        with self.subTest("Deletable once succeeded"):
            self.job_result.status = JobResultStatusChoices.STATUS_SUCCESS
            self.job_result.save()
            self.assertTrue(self.job_result._is_deletable)

        with self.subTest("Deletable once failed"):
            self.job_result.status = JobResultStatusChoices.STATUS_FAILURE
            self.job_result.save()
            self.assertTrue(self.job_result._is_deletable)

        with self.subTest("Deletable once revoked"):
            self.job_result.status = JobResultStatusChoices.STATUS_REVOKED
            self.job_result.save()
            self.assertTrue(self.job_result._is_deletable)


class WebhookTest(ModelTestCases.BaseModelTestCase):
    model = Webhook

    def setUp(self):
        device_content_type = ContentType.objects.get_for_model(Device)
        self.url = "http://example.com/test"

        self.webhooks = [
            Webhook(
                name="webhook-1",
                enabled=True,
                type_create=True,
                type_update=True,
                type_delete=False,
                payload_url=self.url,
                http_method="POST",
                http_content_type="application/json",
            ),
            Webhook(
                name="webhook-2",
                enabled=True,
                type_create=False,
                type_update=False,
                type_delete=True,
                payload_url=self.url,
                http_method="POST",
                http_content_type="application/json",
            ),
        ]
        for webhook in self.webhooks:
            webhook.save()
            webhook.content_types.add(device_content_type)

    def test_clean_payload_url_validation(self):
        """`Webhook.clean()` surfaces SSRF policy violations against the `payload_url` field."""
        cases = [
            ("bad scheme is rejected", "ftp://example.com/", False),
            ("loopback ip literal is rejected", "http://127.0.0.1/", False),
            ("link-local ip literal is rejected", "http://169.254.169.254/", False),
            ("public url is accepted", "https://example.com/hooks/abc", True),
        ]
        for desc, payload_url, should_pass in cases:
            with self.subTest(desc):
                webhook = Webhook(name="test-webhook", type_create=True, payload_url=payload_url)
                if should_pass:
                    webhook.clean()
                else:
                    with self.assertRaises(ValidationError) as ctx:
                        webhook.clean()
                    self.assertIn("payload_url", ctx.exception.message_dict)
