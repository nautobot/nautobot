from datetime import datetime, timedelta, timezone as dt_timezone
from http import HTTPStatus
import json
import re
from unittest import mock
import urllib.parse
import uuid

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models import Count, Q
from django.test import override_settings, RequestFactory, tag
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape, format_html

from nautobot.circuits.models import Circuit
from nautobot.core.choices import ColorChoices
from nautobot.core.models.fields import slugify_dashes_to_underscores
from nautobot.core.templatetags.helpers import bettertitle, HTML_NONE
from nautobot.core.testing import (
    extract_form_failures,
    extract_page_body,
    ModelViewTestCase,
    TestCase,
    ViewTestCases,
)
from nautobot.core.testing.utils import extract_page_title, get_deletable_objects, post_data
from nautobot.core.ui.object_detail import _JobModalButton
from nautobot.core.utils.data import render_jinja2
from nautobot.core.utils.permissions import get_permission_for_model
from nautobot.dcim.choices import InterfaceDuplexChoices, InterfaceModeChoices, InterfaceTypeChoices
from nautobot.dcim.models import (
    ConsolePort,
    Device,
    DeviceFamily,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras import views
from nautobot.extras.choices import (
    ApprovalWorkflowStateChoices,
    ComputedFieldTypeChoices,
    CustomFieldTypeChoices,
    DynamicGroupOperatorChoices,
    DynamicGroupTypeChoices,
    JobExecutionType,
    JobQueueTypeChoices,
    JobResultStatusChoices,
    LogLevelChoices,
    MetadataTypeDataTypeChoices,
    ObjectChangeActionChoices,
    ScheduledJobStateChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
    WebhookHttpMethodChoices,
)
from nautobot.extras.constants import HTTP_CONTENT_TYPE_JSON, JOB_OVERRIDABLE_FIELDS
from nautobot.extras.jobs_cancel import CeleryStrategy, JobLiveness
from nautobot.extras.models import (
    ApprovalWorkflow,
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    ApprovalWorkflowStageResponse,
    ArchivedJobConsoleEntry,
    ArchivedJobLogEntry,
    ArchivedJobResult,
    ArchivedObjectChange,
    ComputedField,
    ConfigContext,
    ConfigContextSchema,
    Contact,
    ContactAssociation,
    CustomField,
    CustomFieldChoice,
    CustomLink,
    DynamicGroup,
    DynamicGroupMembership,
    ExportTemplate,
    ExternalIntegration,
    FileProxy,
    GitRepository,
    GraphQLQuery,
    Job,
    JobButton,
    JobConsoleEntry,
    JobHook,
    JobLogEntry,
    JobQueue,
    JobResult,
    MetadataType,
    Note,
    ObjectChange,
    ObjectMetadata,
    Relationship,
    RelationshipAssociation,
    Role,
    SavedView,
    ScheduledJob,
    Secret,
    SecretsGroup,
    SecretsGroupAssociation,
    StaticGroupAssociation,
    Status,
    Tag,
    Team,
    UserSavedViewAssociation,
    Webhook,
)
from nautobot.extras.registry import registry
from nautobot.extras.templatetags.custom_links import (
    DISABLED_DROPDOWN_LINK,
    DISABLED_LINK_BUTTON,
    DROPDOWN_DIVIDER,
    DROPDOWN_GROUP,
    DROPDOWN_TRIGGER,
)
from nautobot.extras.templatetags.job_buttons import NO_CONFIRM_BUTTON
from nautobot.extras.tests.constants import BIG_GRAPHQL_DEVICE_QUERY
from nautobot.extras.tests.test_jobs import get_job_class_and_model
from nautobot.extras.utils import get_pending_approval_workflow_stages, RoleModelsQuery, TaggableClassesQuery
from nautobot.extras.views import ScheduledJobUIViewSet
from nautobot.ipam.models import IPAddress, IPAddressRange, Prefix, VLAN, VLANGroup, VRF
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission

# Use the proper swappable User model
User = get_user_model()


class ApprovalWorkflowDefinitionViewTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.GetObjectNotesViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    # This is almost like ViewTestCases.PrimaryObjectViewTestCase, but without BulkEditObjectsViewTestCase,
    # because ApprovalWorkflowDefinition doesn't have any fields that support bulk editing.
    # Currently, `model_content_type` only accepts one content type: ScheduledJob.
):
    """Test the ApprovalWorkflowDefinition views."""

    model = ApprovalWorkflowDefinition

    @classmethod
    def setUpTestData(cls):
        """Set up test data."""
        super().setUpTestData()
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        cls.approver_group = Group.objects.create(name="Test Approver Group")
        for i in range(5):
            ApprovalWorkflowDefinition.objects.create(
                name=f"Test Approval Workflow {i}",
                model_content_type=cls.scheduledjob_ct,
                weight=i,
                model_constraints={"job_model__name": "NoSuchJob"},
            )

        cls.form_data = {
            "name": "Test Approval Workflow Definition 5",
            "model_content_type": cls.scheduledjob_ct.pk,
            "model_constraints": '{"job_model__name": "Bulk Delete Objects"}',
            "weight": 5,
            # These are the "management_form" fields required by the dynamic CustomFieldChoice formsets.
            "approval_workflow_stage_definitions-TOTAL_FORMS": "1",  # Set to 1 because at least one approval workflow stage is required
            "approval_workflow_stage_definitions-INITIAL_FORMS": "0",
            "approval_workflow_stage_definitions-MIN_NUM_FORMS": "1",
            "approval_workflow_stage_definitions-MAX_NUM_FORMS": "1000",
            # At least one valid stage
            "approval_workflow_stage_definitions-0-sequence": "1",
            "approval_workflow_stage_definitions-0-name": "Test Stage 1",
            "approval_workflow_stage_definitions-0-min_approvers": "1",
            "approval_workflow_stage_definitions-0-denial_message": "",
            "approval_workflow_stage_definitions-0-approver_group": str(cls.approver_group.pk),
            "approval_workflow_stage_definitions-0-DELETE": "",
        }

    def test_create_object_without_stages_fails(self):
        """Creating an ApprovalWorkflowDefinition without stages should fail validation."""
        self.add_permissions("extras.add_approvalworkflowdefinition")

        form_data_no_stages = {
            "name": "Test Approval Workflow No Stages",
            "model_content_type": self.scheduledjob_ct.pk,
            "model_constraints": '{"job_model__name": "Bulk Delete Objects"}',
            "weight": 10,
            "approval_workflow_stage_definitions-TOTAL_FORMS": "1",
            "approval_workflow_stage_definitions-INITIAL_FORMS": "0",
            "approval_workflow_stage_definitions-MIN_NUM_FORMS": "1",
            "approval_workflow_stage_definitions-MAX_NUM_FORMS": "1000",
            # All stage fields empty - no stage submitted
            "approval_workflow_stage_definitions-0-sequence": "",
            "approval_workflow_stage_definitions-0-name": "",
            "approval_workflow_stage_definitions-0-min_approvers": "",
            "approval_workflow_stage_definitions-0-denial_message": "",
            "approval_workflow_stage_definitions-0-approver_group": "",
            "approval_workflow_stage_definitions-0-DELETE": "",
        }

        response = self.client.post(self._get_url("add"), data=post_data(form_data_no_stages))

        # Should re-render the form (200)
        self.assertHttpStatus(response, 200)
        # no new approval workflow definition was created
        self.assertFalse(self._get_queryset().filter(name="Test Approval Workflow No Stages").exists())
        self.assertContains(response, "At least one Approval Workflow Stage Definition is required.")

    def test_edit_object_deleting_all_stages_fails(self):
        """Editing an ApprovalWorkflowDefinition by deleting all stages should fail validation."""
        self.add_permissions("extras.change_approvalworkflowdefinition")

        # Create an instance with one stage to edit
        instance = ApprovalWorkflowDefinition.objects.create(
            name="Workflow To Edit",
            model_content_type=self.scheduledjob_ct,
            weight=99,
            model_constraints={},
        )
        stage = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=instance,
            sequence=1,
            name="Only Stage",
            min_approvers=1,
            approver_group=self.approver_group,
        )

        form_data_delete_stage = {
            "name": instance.name,
            "model_content_type": self.scheduledjob_ct.pk,
            "model_constraints": "{}",
            "weight": 99,
            "approval_workflow_stage_definitions-TOTAL_FORMS": "1",
            "approval_workflow_stage_definitions-INITIAL_FORMS": "1",
            "approval_workflow_stage_definitions-MIN_NUM_FORMS": "1",
            "approval_workflow_stage_definitions-MAX_NUM_FORMS": "1000",
            # Existing stage marked for deletion
            "approval_workflow_stage_definitions-0-id": str(stage.pk),
            "approval_workflow_stage_definitions-0-approval_workflow_definition": str(instance.pk),
            "approval_workflow_stage_definitions-0-sequence": "1",
            "approval_workflow_stage_definitions-0-name": "Only Stage",
            "approval_workflow_stage_definitions-0-min_approvers": "1",
            "approval_workflow_stage_definitions-0-denial_message": "",
            "approval_workflow_stage_definitions-0-approver_group": str(self.approver_group.pk),
            "approval_workflow_stage_definitions-0-DELETE": "on",  # marked for deletion
        }

        response = self.client.post(
            self._get_url("edit", instance),
            data=post_data(form_data_delete_stage),
        )

        # Should re-render the form (200)
        self.assertHttpStatus(response, 200)
        # Stage should still exist in the DB
        self.assertTrue(ApprovalWorkflowStageDefinition.objects.filter(pk=stage.pk).exists())
        self.assertContains(response, "At least one Approval Workflow Stage Definition is required.")

    def test_edit_object_deleting_pending_stages_fails(self):
        """Editing an ApprovalWorkflowDefinition by deleting pending stages should fail validation."""
        self.add_permissions("extras.change_approvalworkflowdefinition")

        instance = ApprovalWorkflowDefinition.objects.create(
            name="Workflow To Edit",
            model_content_type=self.scheduledjob_ct,
            weight=99,
            model_constraints={},
        )
        stage1_definition = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=instance,
            sequence=1,
            name="Stage 1",
            min_approvers=1,
            approver_group=self.approver_group,
        )
        stage2_definition = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=instance,
            sequence=2,
            name="Stage 2",
            min_approvers=1,
            approver_group=self.approver_group,
        )
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        ScheduledJob.objects.create(
            name="TessPassJob Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=timezone.now(),
        )  # creating this schedule job automatically created pending workflow

        form_data_delete_stage = {
            "name": instance.name,
            "model_content_type": self.scheduledjob_ct.pk,
            "model_constraints": "{}",
            "weight": 99,
            "approval_workflow_stage_definitions-TOTAL_FORMS": "2",
            "approval_workflow_stage_definitions-INITIAL_FORMS": "2",
            "approval_workflow_stage_definitions-MIN_NUM_FORMS": "1",
            "approval_workflow_stage_definitions-MAX_NUM_FORMS": "1000",
            # Existing stage marked for deletion
            "approval_workflow_stage_definitions-0-id": str(stage1_definition.pk),
            "approval_workflow_stage_definitions-0-approval_workflow_definition": str(instance.pk),
            "approval_workflow_stage_definitions-0-sequence": "1",
            "approval_workflow_stage_definitions-0-name": "Stage 1",
            "approval_workflow_stage_definitions-0-min_approvers": "1",
            "approval_workflow_stage_definitions-0-denial_message": "",
            "approval_workflow_stage_definitions-0-approver_group": str(self.approver_group.pk),
            "approval_workflow_stage_definitions-0-DELETE": "",
            "approval_workflow_stage_definitions-1-id": str(stage2_definition.pk),
            "approval_workflow_stage_definitions-1-approval_workflow_definition": str(instance.pk),
            "approval_workflow_stage_definitions-1-sequence": "2",
            "approval_workflow_stage_definitions-1-name": "Stage 2",
            "approval_workflow_stage_definitions-1-min_approvers": "1",
            "approval_workflow_stage_definitions-1-denial_message": "",
            "approval_workflow_stage_definitions-1-approver_group": str(self.approver_group.pk),
            "approval_workflow_stage_definitions-1-DELETE": "on",  # marked for deletion
        }

        response = self.client.post(
            self._get_url("edit", instance),
            data=post_data(form_data_delete_stage),
        )

        # Should re-render the form (200)
        self.assertHttpStatus(response, 200)
        # Stage should still exist in the DB
        self.assertTrue(ApprovalWorkflowStageDefinition.objects.filter(pk=stage2_definition.pk).exists())
        self.assertContains(response, "Cannot delete Approval Workflow Stage Definition(s)")
        self.assertContains(
            response, f"<a href='{instance.get_absolute_url()}'>Workflows</a> including this definition. "
        )

    def test_delete_object_blocked_when_pending_workflow_exists(self):
        """Deleting ApprovalWorkflowDefinition should fail if pending workflows exist."""
        self.add_permissions("extras.delete_approvalworkflowdefinition")

        instance = ApprovalWorkflowDefinition.objects.create(
            name="Workflow To Delete",
            model_content_type=self.scheduledjob_ct,
            weight=99,
            model_constraints={},
        )
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        ScheduledJob.objects.create(
            name="TessPassJob Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=timezone.now(),
        )
        request = {
            "path": self._get_url("delete", instance),
            "data": post_data({"confirm": True}),
        }
        response = self.client.post(**request, follow=True)

        # Delete should be blocked
        self.assertHttpStatus(response, 200)

        # Object should still exist
        self.assertTrue(ApprovalWorkflowDefinition.objects.filter(pk=instance.pk).exists())

        self.assertContains(response, "Cannot delete Approval Workflow Definition")
        self.assertContains(response, instance.name)
        self.assertContains(response, f"<a href='{instance.get_absolute_url()}'>Workflows</a> using this definition. ")

    def test_bulk_delete_blocked_when_pending_workflow_exists(self):
        """Bulk delete should fail when pending workflows exist."""
        self.add_permissions("extras.delete_approvalworkflowdefinition")

        instance = ApprovalWorkflowDefinition.objects.create(
            name="Workflow To Delete",
            model_content_type=self.scheduledjob_ct,
            weight=99,
            model_constraints={},
        )
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        ScheduledJob.objects.create(
            name="TessPassJob Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=timezone.now(),
        )
        response = self.client.post(
            self._get_url("bulk_delete"),
            data={"pk": [instance.pk]},
        )

        self.assertHttpStatus(response, 200)

        self.assertTrue(ApprovalWorkflowDefinition.objects.filter(pk=instance.pk).exists())


class ApprovalWorkflowStageDefinitionViewTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    """Test the ApprovalWorkflowStageDefinition views."""

    model = ApprovalWorkflowStageDefinition

    @classmethod
    def setUpTestData(cls):
        """Set up test data."""
        super().setUpTestData()
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        cls.approval_workflow_definition = ApprovalWorkflowDefinition.objects.create(
            name="Test Approval Workflow Definition 1",
            model_content_type=cls.scheduledjob_ct,
            weight=10,
            model_constraints={"job_model__name": "NoSuchJob"},
        )
        cls.approver_group = Group.objects.create(name="Test Group 1")
        cls.updated_approver_group = Group.objects.create(name="Test Group 2")
        # Deletable objects
        ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=100,
            name="Test Approval Workflow 1 Stage 1 Definition",
            min_approvers=2,
            denial_message="Stage 1 Denial Message",
            approver_group=cls.approver_group,
        )
        ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=200,
            name="Test Approval Workflow 1 Stage 2 Definition",
            min_approvers=3,
            denial_message="Stage 2 Denial Message",
            approver_group=cls.approver_group,
        )
        ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=300,
            name="Test Approval Workflow 1 Stage 3 Definition",
            min_approvers=4,
            denial_message="Stage 3 Denial Message",
            approver_group=cls.updated_approver_group,
        )
        ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=400,
            name="Test Approval Workflow 1 Stage 4 Definition",
            min_approvers=4,
            denial_message="Stage 4 Denial Message",
            approver_group=cls.updated_approver_group,
        )
        ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=cls.approval_workflow_definition,
            sequence=500,
            name="Test Approval Workflow 1 Stage 5 Definition",
            min_approvers=4,
            denial_message="Stage 5 Denial Message",
            approver_group=cls.updated_approver_group,
        )

        cls.form_data = {
            "approval_workflow_definition": cls.approval_workflow_definition.pk,
            "sequence": 600,
            "name": "Approval Workflow Stage 1 Definition",
            "min_approvers": 2,
            "denial_message": "Stage 1 is denied",
            "approver_group": cls.approver_group.pk,
        }

        cls.update_data = {
            "approval_workflow_definition": cls.approval_workflow_definition.pk,
            "sequence": 700,
            "name": "Updated approval workflow stage 1",
            "min_approvers": 3,
            "denial_message": "updated message",
            "approver_group": cls.updated_approver_group.pk,
        }

        cls.bulk_edit_data = {
            "sequence": 800,
            "min_approvers": 5,
            "denial_message": "updated denial message",
        }

    def setUp(self):
        super().setUp()
        # `form_data` and `update_data` reference approver groups, which `EXEMPT_VIEW_PERMISSIONS = ["*"]` does not make
        # viewable
        self.add_permissions("auth.view_group")

    def test_delete_stage_definition_blocked_when_pending_workflow_exists(self):
        """Deleting stage definition should fail if pending workflows exist."""
        self.add_permissions("extras.delete_approvalworkflowstagedefinition")

        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        job_model.name = "NoSuchJob"  # to match to existing definition and create approval workflow
        job_model.save()
        scheduled_job = ScheduledJob.objects.create(
            name="TessPassJob Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=timezone.now(),
        )
        self.assertEqual(scheduled_job.associated_approval_workflows.count(), 1)
        stage_definition = ApprovalWorkflowStageDefinition.objects.first()
        request = {
            "path": self._get_url("delete", stage_definition),
            "data": post_data({"confirm": True}),
        }
        response = self.client.post(**request)

        self.assertHttpStatus(response, 200)

        self.assertTrue(ApprovalWorkflowStageDefinition.objects.filter(pk=stage_definition.pk).exists())

        self.assertContains(response, "Cannot delete Approval Workflow Stage Definition")
        self.assertContains(response, stage_definition.name)

    def test_bulk_delete_stage_definition_blocked_when_pending_workflow_stages_exists(self):
        """Bulk delete should fail when pending workflow stages exist."""
        self.add_permissions("extras.delete_approvalworkflowstagedefinition")

        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        job_model.name = "NoSuchJob"  # to match to existing definition and create approval workflow
        job_model.save()
        scheduled_job = ScheduledJob.objects.create(
            name="TessPassJob Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=self.user,
            start_time=timezone.now(),
        )
        self.assertEqual(scheduled_job.associated_approval_workflows.count(), 1)
        stage_definition = ApprovalWorkflowStageDefinition.objects.first()

        response = self.client.post(
            self._get_url("bulk_delete"),
            data={"pk": [stage_definition.pk]},
        )

        self.assertHttpStatus(response, 200)

        self.assertTrue(ApprovalWorkflowStageDefinition.objects.filter(pk=stage_definition.pk).exists())


class ApprovalWorkflowViewTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.GetObjectNotesViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """Test the ApprovalWorkflow views."""

    model = ApprovalWorkflow

    @classmethod
    def setUpTestData(cls):
        """Set up test data."""
        super().setUpTestData()
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        user = User.objects.first()
        cls.scheduled_jobs = [
            ScheduledJob.objects.create(
                name=f"TessPassJob Scheduled Job {i}",
                task="pass_job.TestPassJob",
                job_model=job_model,
                interval=JobExecutionType.TYPE_IMMEDIATELY,
                user=user,
                start_time=timezone.now(),
            )
            for i in range(7)
        ]
        approval_workflow_definitions = [
            ApprovalWorkflowDefinition.objects.create(
                name=f"Test Approval Workflow {i}",
                model_content_type=cls.scheduledjob_ct,
                weight=i,
                model_constraints={"job_model__name": "NoSuchJob"},
            )
            for i in range(5)
        ]
        cls.approval_workflows = [
            ApprovalWorkflow.objects.create(
                approval_workflow_definition=approval_workflow_definitions[i],
                object_under_review_content_type=cls.scheduledjob_ct,
                object_under_review_object_id=cls.scheduled_jobs[i].pk,
                current_state=ApprovalWorkflowStateChoices.PENDING,
            )
            for i in range(5)
        ]

        cls.form_data = {
            "approval_workflow_definition": approval_workflow_definitions[3].pk,
            "object_under_review_content_type": cls.scheduledjob_ct.pk,
            "object_under_review_object_id": cls.scheduled_jobs[5].pk,
            "current_state": ApprovalWorkflowStateChoices.PENDING,
        }

        cls.update_data = {
            "approval_workflow_definition": approval_workflow_definitions[3].pk,
            "object_under_review_content_type": cls.scheduledjob_ct.pk,
            "object_under_review_object_id": cls.scheduled_jobs[6].pk,
            "current_state": ApprovalWorkflowStateChoices.APPROVED,
        }

        cls.bulk_edit_data = {
            "current_state": ApprovalWorkflowStateChoices.DENIED,
        }

    def test_render_action_cancel_in_approval_workflow_view(self):
        """Test a view called ApprovalWorkflowUIViewSet."""
        with self.subTest("Test Stage view when Approval Workflow is OPEN and superuser"):
            approval_workflow = self.approval_workflows[0]
            self.user.is_superuser = True
            self.user.save()

            url = reverse("extras:approvalworkflow", args=[approval_workflow.pk])
            response = self.client.get(url, follow=True)
            self.assertHttpStatus(response, 200)
            action_dropdown = '<button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="btn btn-warning rounded-end">Actions <span aria-hidden="true" class="mdi mdi-chevron-down"></span></button>'
            cancel_dropdown_item = f"""
            <a href="/extras/approval-workflows/{approval_workflow.pk}/cancel/" class="dropdown-item">
                <span class="mdi mdi mdi-cancel" aria-hidden="true"></span>
                Cancel Approval Workflow
            </a>
            """
            self.assertContains(response, action_dropdown, html=True)
            self.assertContains(response, cancel_dropdown_item, html=True)

        with self.subTest("Test Stage view when Approval Workflow is OPEN and submitter"):
            approval_workflow = self.approval_workflows[0]
            approval_workflow.user = self.user
            approval_workflow.save()
            self.add_permissions("extras.view_approvalworkflow")

            url = reverse("extras:approvalworkflow", args=[approval_workflow.pk])
            response = self.client.get(url, follow=True)
            self.assertHttpStatus(response, 200)
            action_dropdown = '<button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="btn btn-warning rounded-end">Actions <span aria-hidden="true" class="mdi mdi-chevron-down"></span></button>'
            cancel_dropdown_item = f"""
            <a href="/extras/approval-workflows/{approval_workflow.pk}/cancel/" class="dropdown-item">
                <span class="mdi mdi mdi-cancel" aria-hidden="true"></span>
                Cancel Approval Workflow
            </a>
            """
            self.assertContains(response, action_dropdown, html=True)
            self.assertContains(response, cancel_dropdown_item, html=True)

        with self.subTest("Test Stage view when Approval Workflow is OPEN and not superuser/submitter"):
            approval_workflow = self.approval_workflows[0]
            approval_workflow.user = None
            approval_workflow.save()
            self.user.is_superuser = False
            self.user.save()
            self.add_permissions("extras.view_approvalworkflow")

            url = reverse("extras:approvalworkflow", args=[approval_workflow.pk])
            response = self.client.get(url, follow=True)
            self.assertHttpStatus(response, 200)
            action_dropdown = '<button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="btn btn-warning rounded-end">Actions <span aria-hidden="true" class="mdi mdi-chevron-down"></span></button>'
            cancel_dropdown_item = f"""
            <a href="/extras/approval-workflows/{approval_workflow.pk}/cancel/" class="dropdown-item">
                <span class="mdi mdi mdi-cancel" aria-hidden="true"></span>
                Cancel Approval Workflow
            </a>
            """
            self.assertContains(response, action_dropdown, html=True)
            # cancel dropdown item should not display
            self.assertNotContains(response, cancel_dropdown_item, html=True)

        with self.subTest("Test Stage view when Approval Workflow is CANCELED"):
            approval_workflow = self.approval_workflows[0]
            approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
            approval_workflow.save()
            self.user.is_superuser = True
            self.user.save()

            url = reverse("extras:approvalworkflow", args=[approval_workflow.pk])
            response = self.client.get(url, follow=True)
            self.assertHttpStatus(response, 200)
            action_dropdown = '<button type="button" id="actions-dropdown" data-bs-toggle="dropdown" class="btn btn-warning rounded-end">Actions <span aria-hidden="true" class="mdi mdi-chevron-down"></span></button>'
            cancel_dropdown_item = f"""
            <a href="/extras/approval-workflows/{approval_workflow.pk}/cancel/" class="dropdown-item">
                <span class="mdi mdi mdi-cancel" aria-hidden="true"></span>
                Cancel Approval Workflow
            </a>
            """
            self.assertContains(response, action_dropdown, html=True)
            self.assertNotContains(response, cancel_dropdown_item, html=True)

    def test_cancel_workflow_endpoint_permission_denied(self):
        """User cannot cancel if not submitter and workflow is active."""
        approval_workflow = self.approval_workflows[0]

        # Make sure workflow is active
        self.assertTrue(approval_workflow.is_active)
        # Make sure user is not a submitter
        self.assertNotEqual(self.user, approval_workflow.user)
        # Make sure user is not a superuser
        self.assertFalse(self.user.is_superuser)

        url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
        response = self.client.get(url, follow=True)

        self.assertHttpStatus(response, 403)

    def test_cancel_workflow_endpoint_not_permitted_cancel(self):
        """User cannot cancel if not submitter and workflow is active."""
        approval_workflow = self.approval_workflows[0]

        # Make sure workflow is active
        self.assertTrue(approval_workflow.is_active)
        # Make sure user is not a submitter
        self.assertNotEqual(self.user, approval_workflow.user)
        # Make sure user is not a superuser
        self.assertFalse(self.user.is_superuser)
        self.add_permissions("extras.view_approvalworkflow")

        url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
        response = self.client.get(url, follow=True)

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(
            response,
            "You are not permitted to cancel this workflow. This workflow can be only canceled by submitter.",
        )

    def test_cancel_workflow_finished(self):
        """Cannot cancel a finished (inactive) workflow."""
        approval_workflow = self.approval_workflows[0]

        # set user as submitter
        approval_workflow.user = self.user
        approval_workflow.current_state = ApprovalWorkflowStateChoices.APPROVED
        approval_workflow.save()

        self.add_permissions("extras.view_approvalworkflow")

        url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
        response = self.client.get(url, follow=True)

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Can not cancel finished approval workflow.")

    def test_cancel_workflow_get(self):
        """GET cancel view renders confirmation form."""
        approval_workflow = self.approval_workflows[0]
        # set user as submitter
        approval_workflow.user = self.user
        approval_workflow.save()
        self.add_permissions("extras.view_approvalworkflow")

        with self.subTest("without existing commens"):
            url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
            response = self.client.get(url)

            self.assertHttpStatus(response, 200)
            self.assertTemplateUsed(response, "extras/approval_workflow/cancel.html")
            self.assertBodyContains(response, "Are you sure you want to cancel")
            self.assertBodyContains(response, "Comments")
            # text area is empty
            expected_comment_area = '<textarea name="comments" cols="40" rows="10" class="form-control" aria-describedby="id_comments_helptext" id="id_comments"></textarea>'
            self.assertContains(response, expected_comment_area, html=True)

        with self.subTest("with existing comments"):
            # everything is needed to add a comment to Approval workflow ...
            approver_groups = Group.objects.create(name="Test Group")
            approval_workflow_stage_definition = ApprovalWorkflowStageDefinition.objects.create(
                approval_workflow_definition=approval_workflow.approval_workflow_definition,
                sequence=100,
                name="Test Approval Workflow Stage Definition",
                min_approvers=1,
                denial_message="Stage Denial Message",
                approver_group=approver_groups,
            )
            approval_workflow_stage = ApprovalWorkflowStage.objects.create(
                approval_workflow=approval_workflow,
                approval_workflow_stage_definition=approval_workflow_stage_definition,
                state=ApprovalWorkflowStateChoices.PENDING,
            )
            ApprovalWorkflowStageResponse.objects.create(
                approval_workflow_stage=approval_workflow_stage,
                user=self.user,
                comments="new comment",
                state=ApprovalWorkflowStateChoices.COMMENT,
            )
            url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
            response = self.client.get(url)

            self.assertHttpStatus(response, 200)
            self.assertTemplateUsed(response, "extras/approval_workflow/cancel.html")
            self.assertBodyContains(response, "Are you sure you want to cancel")
            self.assertBodyContains(response, "Comments")
            # text area is not empty
            expected_comment_area = '<textarea name="comments" cols="40" rows="10" class="form-control" aria-describedby="id_comments_helptext" id="id_comments">new comment</textarea>'
            self.assertContains(response, expected_comment_area, html=True)

    def test_cancel_workflow_post(self):
        """POST cancel successfully cancels workflow."""
        approval_workflow = self.approval_workflows[0]
        approval_workflow.user = self.user
        approval_workflow.save()
        self.add_permissions("extras.view_approvalworkflow")

        # add one stage to Approval workflow
        approver_groups = Group.objects.create(name="Test Group")
        approval_workflow_stage_definition = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=approval_workflow.approval_workflow_definition,
            sequence=100,
            name="Test Approval Workflow Stage Definition",
            min_approvers=1,
            denial_message="Stage Denial Message",
            approver_group=approver_groups,
        )
        ApprovalWorkflowStage.objects.create(
            approval_workflow=approval_workflow,
            approval_workflow_stage_definition=approval_workflow_stage_definition,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        with self.subTest("without existing response"):
            url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
            request = {
                "path": url,
                "data": post_data({"comments": "Cancel this workflow"}),
            }

            response = self.client.post(**request, follow=True)

            self.assertHttpStatus(response, 200)

            approval_workflow.refresh_from_db()
            self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.CANCELED)

            self.assertTrue(
                ApprovalWorkflowStageResponse.objects.filter(
                    user=self.user, state=ApprovalWorkflowStateChoices.CANCELED, comments="Cancel this workflow"
                ).exists()
            )

            self.assertBodyContains(response, f"You canceled {approval_workflow}.")

    def test_cancel_workflow_post_updates_existing_response(self):
        approval_workflow = self.approval_workflows[0]
        approval_workflow.user = self.user
        approval_workflow.save()
        self.add_permissions("extras.view_approvalworkflow")

        # add one stage to Approval workflow
        approver_groups = Group.objects.create(name="Test Group")
        approval_workflow_stage_definition = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=approval_workflow.approval_workflow_definition,
            sequence=100,
            name="Test Approval Workflow Stage Definition",
            min_approvers=1,
            denial_message="Stage Denial Message",
            approver_group=approver_groups,
        )
        ApprovalWorkflowStage.objects.create(
            approval_workflow=approval_workflow,
            approval_workflow_stage_definition=approval_workflow_stage_definition,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        existing_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow.active_stage,
            user=self.user,
            comments="old comment",
            state=ApprovalWorkflowStateChoices.COMMENT,
        )
        url = reverse("extras:approvalworkflow_cancel", args=[approval_workflow.pk])
        request = {
            "path": url,
            "data": post_data({"comments": "updated cancel comment"}),
        }

        response = self.client.post(**request, follow=True)

        self.assertHttpStatus(response, 200)

        self.assertEqual(
            existing_response,
            ApprovalWorkflowStageResponse.objects.get(
                user=self.user, state=ApprovalWorkflowStateChoices.CANCELED, comments="updated cancel comment"
            ),
        )


@override_settings(EXEMPT_VIEW_PERMISSIONS=[])
class ObjectApprovalWorkflowViewRestrictionTestCase(TestCase):
    """Regression tests for object-level permission enforcement on the object approval-workflow tab."""

    def setUp(self):
        super().setUp()
        scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        self.scheduled_job = ScheduledJob.objects.create(
            name="Approval Tab Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=User.objects.first(),
            start_time=timezone.now(),
        )
        workflow_definition = ApprovalWorkflowDefinition.objects.create(
            name="Approval Tab Workflow",
            model_content_type=scheduledjob_ct,
            weight=0,
            model_constraints={"job_model__name": "NoSuchJob"},
        )
        self.workflow = ApprovalWorkflow.objects.create(
            approval_workflow_definition=workflow_definition,
            object_under_review_content_type=scheduledjob_ct,
            object_under_review_object_id=self.scheduled_job.pk,
            current_state=ApprovalWorkflowStateChoices.PENDING,
        )
        stage_definition = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=workflow_definition,
            sequence=100,
            name="Approval Tab Stage",
            min_approvers=1,
            denial_message="denied",
            approver_group=Group.objects.create(name="Approval Tab Approvers"),
        )
        stage = ApprovalWorkflowStage.objects.create(
            approval_workflow=self.workflow,
            approval_workflow_stage_definition=stage_definition,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=stage,
            user=User.objects.first(),
            comments="confidential decision",
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        self.url = reverse("extras:scheduledjob_approvalworkflow", kwargs={"pk": self.scheduled_job.pk})

    def test_related_tables_restricted_without_stage_response_permissions(self):
        """A user who may view the job and workflow, but not the stages/responses, sees empty related tables."""
        self.add_permissions("extras.view_scheduledjob", "extras.view_approvalworkflow")
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        self.assertEqual(len(response.context["stage_table"].rows), 0)
        self.assertEqual(len(response.context["response_table"].rows), 0)

    def test_related_tables_visible_with_full_permissions(self):
        """With view permission on every related model, the tables are populated."""
        self.add_permissions(
            "extras.view_scheduledjob",
            "extras.view_approvalworkflow",
            "extras.view_approvalworkflowstage",
            "extras.view_approvalworkflowstageresponse",
        )
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        self.assertEqual(len(response.context["stage_table"].rows), 1)
        self.assertEqual(len(response.context["response_table"].rows), 1)

    def test_without_view_approvalworkflow_permission_is_not_found(self):
        """A user who may view the job but lacks view_approvalworkflow cannot reach the approval tab."""
        self.add_permissions("extras.view_scheduledjob")
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 404)


class ApprovalWorkflowStageViewTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.GetObjectNotesViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """Test the ApprovalWorkflowStage views."""

    model = ApprovalWorkflowStage

    @classmethod
    def setUpTestData(cls):
        """Set up test data."""
        super().setUpTestData()
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        user = User.objects.first()
        cls.scheduled_jobs = [
            ScheduledJob.objects.create(
                name=f"TessPassJob Scheduled Job {i}",
                task="pass_job.TestPassJob",
                job_model=job_model,
                interval=JobExecutionType.TYPE_IMMEDIATELY,
                user=user,
                start_time=timezone.now(),
            )
            for i in range(6)
        ]
        cls.approver_groups = [Group.objects.create(name=f"Test Group {i}") for i in range(3)]
        cls.approval_workflow_definitions = [
            ApprovalWorkflowDefinition.objects.create(
                name=f"Test Approval Workflow {i}",
                model_content_type=cls.scheduledjob_ct,
                weight=i,
                model_constraints={"job_model__name": "NoSuchJob"},
            )
            for i in range(5)
        ]
        cls.approval_workflow_stage_definitions = []
        for approval_workflow_definition in cls.approval_workflow_definitions:
            for i in range(3):
                cls.approval_workflow_stage_definitions.append(
                    ApprovalWorkflowStageDefinition.objects.create(
                        approval_workflow_definition=approval_workflow_definition,
                        sequence=i * 100,
                        name=f"Test Approval Workflow Stage {i} Definition",
                        min_approvers=i + 1,
                        denial_message=f"Stage {i} Denial Message",
                        approver_group=cls.approver_groups[i],
                    )
                )
        cls.approval_workflows = [
            ApprovalWorkflow.objects.create(
                approval_workflow_definition=cls.approval_workflow_definitions[i],
                object_under_review_content_type=cls.scheduledjob_ct,
                object_under_review_object_id=cls.scheduled_jobs[i].pk,
                current_state=ApprovalWorkflowStateChoices.PENDING,
            )
            for i in range(5)
        ]
        for i, approval_workflow in enumerate(cls.approval_workflows[:2]):
            for j in range(3):
                ApprovalWorkflowStage.objects.create(
                    approval_workflow=approval_workflow,
                    approval_workflow_stage_definition=cls.approval_workflow_stage_definitions[i * 3 + j],
                    state=ApprovalWorkflowStateChoices.PENDING,
                )

        cls.form_data = {
            "approval_workflow": cls.approval_workflows[2].pk,
            "approval_workflow_stage_definition": cls.approval_workflow_stage_definitions[6].pk,
            "state": ApprovalWorkflowStateChoices.PENDING,
        }

        cls.bulk_edit_data = {
            "state": ApprovalWorkflowStateChoices.DENIED,
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approver_dashboard(self):
        """Test the approval dashboard endpoint."""
        self.client.force_login(self.user)
        self.add_permissions("extras.view_approvalworkflowstage")

        # Try GET with model-level permission
        url = reverse("extras:approver_dashboard")
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "extras/approval_dashboard.html")
        self.assertBodyContains(response, "My Approvals")  # Assert the dashboard title is present
        # Initial full-page load should not render the queued messages directly (placeholder only)
        self.assertNotContains(
            response,
            "You are viewing a dashboard of approval workflow stages that are pending for your approval.",
        )
        stages = get_pending_approval_workflow_stages(self.user, ApprovalWorkflowStage.objects.all())
        for stage in stages:
            self.assertBodyContains(response, str(stage.pk))  # Assert the stage uuid is present in the response

        # HTMX table request renders the list_view_table template with header_messages banner
        hx_response = self.client.get(url, headers={"HX-Request": "true"})
        self.assertHttpStatus(hx_response, 200)
        self.assertTemplateUsed(hx_response, "components/htmx/list_view_table.html")
        self.assertBodyContains(
            hx_response,
            "You are viewing a dashboard of approval workflow stages that are pending for your approval.",
        )

        # Subsequent HTMX requests (e.g. pagination or sorting) do not re-add the banner
        hx_page_response = self.client.get(url + "?page=1", headers={"HX-Request": "true"})
        self.assertHttpStatus(hx_page_response, 200)
        self.assertNotContains(
            hx_page_response,
            "You are viewing a dashboard of approval workflow stages that are pending for your approval.",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approvee_dashboard(self):
        """Test the approval dashboard endpoint."""
        self.client.force_login(self.user)
        self.add_permissions("extras.view_approvalworkflowstage")

        # Try GET with model-level permission
        url = reverse("extras:approvee_dashboard")
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "extras/approval_dashboard.html")
        self.assertBodyContains(response, "My Requests")  # Assert the dashboard title is present
        # Initial full-page load should not render the queued messages directly (placeholder only)
        self.assertNotContains(
            response,
            "You are viewing a dashboard of approval workflows that are requested by you.",
        )
        stages = ApprovalWorkflow.objects.filter(user=self.user)
        for stage in stages:
            self.assertBodyContains(response, str(stage.pk))  # Assert the stage uuid is present in the response

        # HTMX table request renders the list_view_table template with header_messages banner
        hx_response = self.client.get(url, headers={"HX-Request": "true"})
        self.assertHttpStatus(hx_response, 200)
        self.assertTemplateUsed(hx_response, "components/htmx/list_view_table.html")
        self.assertBodyContains(
            hx_response,
            "You are viewing a dashboard of approval workflows that are requested by you.",
        )

        # Subsequent HTMX requests do not re-add the banner
        hx_page_response = self.client.get(url + "?page=1", headers={"HX-Request": "true"})
        self.assertHttpStatus(hx_page_response, 200)
        self.assertNotContains(
            hx_page_response,
            "You are viewing a dashboard of approval workflows that are requested by you.",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_endpoint(self):
        """Test the approve endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        self.client.force_login(self.user)
        self.add_permissions(
            "extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage", "extras.change_scheduledjob"
        )

        # Try GET with model-level permission but not belonging to the approver group
        url = reverse("extras:approvalworkflowstage_approve", args=[approval_workflow_stage.pk])
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "You are not permitted to approve this")

        # Try GET with belonging to the approver group
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        response = self.client.get(url)
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, '<div class="card border-success">')  # Assert the success panel is present

        # Try POST with model-level permission but not belonging to the approver group
        request = {
            "path": url,
            "data": post_data({"comments": "Approved!"}),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "You are not permitted to approve this")

        # Try POST with belonging to the approver group
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        response = self.client.post(**request, follow=True, headers={"HX-Request": "true"})
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        # New response should be created
        new_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(new_response.comments, "Approved!")
        self.assertBodyContains(
            response, f"You approved {approval_workflow_stage}."
        )  # Assert the approval message is present

        # Check approval work flow stage detail view
        url = reverse("extras:approvalworkflowstage", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Approval Date")  # Assert the approval date is present

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_and_deny_require_change_permission_on_the_object_under_review(self):
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        object_under_review = approval_workflow_stage.approval_workflow.object_under_review
        other_scheduled_job = ScheduledJob.objects.exclude(pk=object_under_review.pk).first()
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")
        self.add_permissions("extras.change_scheduledjob", constraints={"pk": str(other_scheduled_job.pk)})
        responses = ApprovalWorkflowStageResponse.objects.filter(approval_workflow_stage=approval_workflow_stage)

        for action in ("approve", "deny"):
            url = reverse(f"extras:approvalworkflowstage_{action}", args=[approval_workflow_stage.pk])
            with self.subTest(action=action, method="GET"):
                response = self.client.get(url, follow=True)
                self.assertBodyContains(
                    response,
                    "You do not have the extras.change_scheduledjob permission on the scheduled job under review.",
                )
            with self.subTest(action=action, method="POST"):
                response = self.client.post(url, data=post_data({"comments": "Decided"}), follow=True)
                self.assertBodyContains(
                    response,
                    "You do not have the extras.change_scheduledjob permission on the scheduled job under review.",
                )
                self.assertFalse(responses.exists())

        self.remove_permissions("extras.change_scheduledjob")
        self.add_permissions("extras.change_scheduledjob", constraints={"pk": str(object_under_review.pk)})
        url = reverse("extras:approvalworkflowstage_approve", args=[approval_workflow_stage.pk])
        self.client.post(url, data=post_data({"comments": "Approved"}), follow=True)
        self.assertTrue(responses.filter(state=ApprovalWorkflowStateChoices.APPROVED).exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_stage_with_existing_comment_endpoint(self):
        """Test the approve stage with existing comment endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        new_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow_stage,
            user=self.user,
            comments="existing comment",
            state=ApprovalWorkflowStateChoices.COMMENT,
        )
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.client.force_login(self.user)
        self.add_permissions(
            "extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage", "extras.change_scheduledjob"
        )

        # Try GET with model-level permission
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        url = reverse("extras:approvalworkflowstage_approve", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, '<div class="card border-success">')  # Assert the success panel is present
        self.assertBodyContains(response, "existing comment")

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data({"comments": "Approved!"}),
        }
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        response = self.client.post(**request, follow=True)
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        # Response should be updated
        new_response.refresh_from_db()
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(new_response.comments, "Approved!")

    def test_approve_canceled_approval_workflow(self):
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        approval_workflow_stage.approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
        approval_workflow_stage.approval_workflow.save()
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        url = reverse("extras:approvalworkflowstage_approve", args=[approval_workflow_stage.pk])
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Can not approve canceled approval workflow.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_endpoint(self):
        """Test the deny endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        self.add_permissions(
            "extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage", "extras.change_scheduledjob"
        )

        # Try GET with model-level permission but not belonging to the approver group
        url = reverse("extras:approvalworkflowstage_deny", args=[approval_workflow_stage.pk])
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "You are not permitted to deny this")

        # Try GET with belonging to the approver group
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        response = self.client.get(url)
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, '<div class="card border-danger">')  # Assert the danger panel is present

        # Try POST with model-level permission but not belonging to the approver group
        request = {
            "path": url,
            "data": post_data({"comments": "Denied!"}),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "You are not permitted to deny this")

        # Try POST with belonging to the approver group
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        response = self.client.post(**request, follow=True, headers={"HX-Request": "true"})
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        # New response should be created
        new_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.DENIED)
        self.assertEqual(new_response.comments, "Denied!")
        self.assertBodyContains(
            response, f"You denied {approval_workflow_stage}."
        )  # Assert the denial message is present

        # Check approval work flow stage detail view
        url = reverse("extras:approvalworkflowstage", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Denial Date")  # Assert the denial date is present

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_stage_with_existing_comment_endpoint(self):
        """Test the deny stage with existing comment endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        new_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow_stage,
            user=self.user,
            comments="existing comment",
            state=ApprovalWorkflowStateChoices.COMMENT,
        )
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.client.force_login(self.user)
        self.add_permissions(
            "extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage", "extras.change_scheduledjob"
        )

        # Try GET with model-level permission
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        url = reverse("extras:approvalworkflowstage_deny", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, '<div class="card border-danger">')  # Assert the danger panel is present
        self.assertBodyContains(response, "existing comment")

        # Try POST with model-level permission
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        request = {
            "path": url,
            "data": post_data({"comments": "Denied!"}),
        }
        response = self.client.post(**request, follow=True, headers={"HX-Request": "true"})
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.remove(self.user)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        # Response should be updated
        new_response.refresh_from_db()
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.DENIED)
        self.assertEqual(new_response.comments, "Denied!")
        self.assertBodyContains(
            response, f"You denied {approval_workflow_stage}."
        )  # Assert the denial message is present

    def test_deny_canceled_approval_workflow(self):
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        approval_workflow_stage.approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
        approval_workflow_stage.approval_workflow.save()
        approval_workflow_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        url = reverse("extras:approvalworkflowstage_deny", args=[approval_workflow_stage.pk])
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Can not deny canceled approval workflow.")

    def test_approve_or_deny_later_stage_before_earlier_stage_is_decided(self):
        approval_workflow = self.approval_workflows[0]
        first_stage, later_stage = approval_workflow.approval_workflow_stages.order_by(
            "approval_workflow_stage_definition__sequence"
        )[:2]
        later_stage.approval_workflow_stage_definition.approver_group.user_set.add(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        for action in ("approve", "deny"):
            url = reverse(f"extras:approvalworkflowstage_{action}", args=[later_stage.pk])
            for method in ("get", "post"):
                with self.subTest(action=action, method=method):
                    if method == "get":
                        response = self.client.get(url, follow=True)
                    else:
                        response = self.client.post(url, data=post_data({"comments": "Out of order"}), follow=True)
                    self.assertHttpStatus(response, 200)
                    self.assertBodyContains(response, f"Can not {action} a stage that is not active.")

        self.assertFalse(ApprovalWorkflowStageResponse.objects.filter(approval_workflow_stage=later_stage).exists())
        later_stage.refresh_from_db()
        self.assertEqual(later_stage.state, ApprovalWorkflowStateChoices.PENDING)
        first_stage.refresh_from_db()
        self.assertEqual(first_stage.state, ApprovalWorkflowStateChoices.PENDING)
        approval_workflow.refresh_from_db()
        self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_comment_endpoint(self):
        """Test the comment endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        self.client.force_login(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        # Try GET with model-level permission
        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        expected_object_button = '<button type="submit" name="_confirm" class="btn btn-info"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Comment</button>'
        self.assertContains(response, expected_object_button, html=True)  # Assert button Comment
        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data({"comments": "It is just a comment"}),
        }
        response = self.client.post(**request, follow=True, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        # New response should be created
        new_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.COMMENT)
        self.assertEqual(new_response.comments, "It is just a comment")
        self.assertBodyContains(
            response, f"You commented {approval_workflow_stage}."
        )  # Assert the comment message is present

        # Try GET again in form should be previous message
        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "It is just a comment")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_comment_endpoint(self):
        """Test the edit comment endpoint."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        # create new response with a comment
        new_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow_stage,
            user=self.user,
            comments="existing comment",
            state=ApprovalWorkflowStateChoices.COMMENT,
        )
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.client.force_login(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        # Try GET again in form should be previous message
        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, new_response.comments)

        request = {
            "path": url,
            "data": post_data({"comments": "Edit existing comment"}),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        edited_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        self.assertEqual(edited_response.state, ApprovalWorkflowStateChoices.COMMENT)
        self.assertEqual(edited_response.comments, "Edit existing comment")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_add_new_comment_from_different_user(self):
        """Test the add comment if different user add it."""
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        # create new response with a comment
        second_user = User.objects.last()
        ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow_stage,
            user=second_user,
            comments="existing comment",
            state=ApprovalWorkflowStateChoices.COMMENT,
        )
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=second_user
            ).count(),
            1,
        )
        self.client.force_login(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        # Try GET again in form should be previous message
        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        expected_object_comment = '<textarea name="comments" cols="40" rows="10" class="form-control" aria-describedby="id_comments_helptext" id="id_comments"></textarea>'
        self.assertContains(response, expected_object_comment, html=True)  # Assert empty textarea

        request = {
            "path": url,
            "data": post_data({"comments": "New comment"}),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertEqual(ApprovalWorkflowStageResponse.objects.all().count(), 2)

        old_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=second_user
        )
        self.assertEqual(old_response.state, ApprovalWorkflowStateChoices.COMMENT)
        self.assertEqual(old_response.comments, "existing comment")
        new_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        self.assertEqual(new_response.state, ApprovalWorkflowStateChoices.COMMENT)
        self.assertEqual(new_response.comments, "New comment")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_add_comment_to_pending_approval(self):
        """
        Test editing or adding a comment in the approval stage that already has one approval,
        but needs two. Only edit the comment don't change the state from APPROVED to COMMENT.
        """
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        # check min_approver to 2
        approval_workflow_stage.approval_workflow_stage_definition.min_approvers = 2
        approval_workflow_stage.approval_workflow_stage_definition.save()
        # create new response with a comment
        new_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=approval_workflow_stage,
            user=self.user,
            comments="approved comment",
            state=ApprovalWorkflowStateChoices.APPROVED,
        )
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        self.client.force_login(self.user)
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        # Try GET again in form should be previous message
        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, new_response.comments)

        request = {
            "path": url,
            "data": post_data({"comments": "Edit approved comment"}),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        approval_workflow_stage.refresh_from_db()
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=approval_workflow_stage, user=self.user
            ).count(),
            1,
        )
        edited_response = ApprovalWorkflowStageResponse.objects.get(
            approval_workflow_stage=approval_workflow_stage, user=self.user
        )
        # assert state is still APPROVED
        self.assertEqual(edited_response.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(edited_response.comments, "Edit approved comment")

    def test_comment_canceled_approval_workflow(self):
        approval_workflow_stage = ApprovalWorkflowStage.objects.first()
        approval_workflow_stage.approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
        approval_workflow_stage.approval_workflow.save()
        self.add_permissions("extras.change_approvalworkflowstage", "extras.view_approvalworkflowstage")

        url = reverse("extras:approvalworkflowstage_comment", args=[approval_workflow_stage.pk])
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Can not comment canceled approval workflow.")

    def test_responses_panel_visible_only_with_view_permission(self):
        """The stage detail Responses panel is gated by object-level `view` on ApprovalWorkflowStageResponse."""
        stage = ApprovalWorkflowStage.objects.first()
        marker = "Panel-visible response comment"
        ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=stage,
            user=self.user,
            state=ApprovalWorkflowStateChoices.COMMENT,
            comments=marker,
        )
        self.client.force_login(self.user)
        url = reverse("extras:approvalworkflowstage", args=[stage.pk])

        with self.subTest("without view_approvalworkflowstageresponse -> panel empty"):
            self.add_permissions("extras.view_approvalworkflowstage")
            response = self.client.get(url)
            self.assertHttpStatus(response, 200)
            self.assertNotContains(response, marker)

        with self.subTest("with view_approvalworkflowstageresponse -> response shown"):
            self.add_permissions("extras.view_approvalworkflowstageresponse")
            response = self.client.get(url)
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(response, marker)


class ArchivedJobResultTestCase(ViewTestCases.GetObjectViewTestCase, ViewTestCases.ListObjectsViewTestCase):
    model = ArchivedJobResult

    def test_get_joblogentrytable_anonymous(self):
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": ArchivedJobResult.objects.first().pk})
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_get_joblogentrytable_without_permission(self):
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": ArchivedJobResult.objects.first().pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_get_joblogentrytable_with_permission(self):
        instance = ArchivedJobResult.objects.filter(job_log_entries__isnull=False).first()
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjoblogentry")
        response = self.client.get(url)
        self.assertBodyContains(response, instance.job_log_entries.first().message)

    def test_get_joblogentrytable_with_filter_q(self):
        """Test that the q parameter filters log entries by message."""
        instance = ArchivedJobResult.objects.filter(job_log_entries__isnull=False).first()
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjoblogentry")

        # Matching filter
        response = self.client.get(url, {"q": instance.job_log_entries.first().message})
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, instance.job_log_entries.first().message)

        # Non-matching filter
        response = self.client.get(url, {"q": "nonexistent-message-xyz"})
        self.assertHttpStatus(response, 200)
        response_content = response.content.decode(response.charset)
        self.assertNotIn(instance.job_log_entries.first().message, response_content)

    def test_htmx_joblogentrytable_completed_job(self):
        """Test HTMX request for a completed job does not include the poller."""
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": ArchivedJobResult.objects.first().pk})
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjoblogentry")

        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertHttpStatus(response, 200)
        response_content = response.content.decode(response.charset)
        self.assertNotIn("log-table-poller", response_content)

    def _get_advanced_tab_panel(self, label):
        """Return the Advanced-tab panel with the given label from the ArchivedJobResult detail view definition."""
        content = views.ArchivedJobResultUIViewSet.object_detail_content
        advanced_tab = next(tab for tab in content.tabs if tab.label == "Advanced")
        return next(panel for panel in advanced_tab.panels if panel.label == label)

    def test_advanced_tab_panels_do_not_poll_when_job_complete(self):
        """Worker and Traceback panels should stop polling once the job has reached a terminal state (#9208)."""
        self.add_permissions("extras.view_archivedjobresult")
        url = ArchivedJobResult.objects.first().get_absolute_url()

        for label in ("Worker", "Traceback"):
            with self.subTest(panel=label):
                panel = self._get_advanced_tab_panel(label)
                response = self.client.get(url, {"component_id": panel.component_id}, HTTP_HX_REQUEST="true")
                self.assertHttpStatus(response, 200)
                content = response.content.decode(response.charset)
                self.assertNotIn('hx-trigger="every 3s"', content)

    def test_joblogentrytable_vary_header(self):
        """Test that Vary header includes HX-Request for proper caching."""
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": ArchivedJobResult.objects.first().pk})
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjoblogentry")

        # Regular request
        response = self.client.get(url)
        self.assertIn("HX-Request", response.get("Vary", ""))

        # HTMX request
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertIn("HX-Request", response.get("Vary", ""))

    def test_get_joblogentrytable_with_constrained_permission(self):
        """Test that constrained permissions filter log entries correctly."""
        instance = ArchivedJobResult.objects.annotate(jl_count=Count("job_log_entries")).filter(jl_count__gte=2).first()
        url = reverse("extras:archivedjobresult_log-table", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult")

        # Create constrained permission that allows viewing only the first entry
        obj_perm = ObjectPermission(name="View limited log entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(ArchivedJobLogEntry))
        # Add constraint to only show first entry
        obj_perm.constraints = {"id__in": [instance.job_log_entries.first().id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should see allowed entry
        self.assertBodyContains(response, instance.job_log_entries.first().message)
        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn(instance.job_log_entries.last().message, response_raw_content)

    # TODO test with constrained permissions on ArchivedJobResult records

    def test_get_console_entries_anonymous(self):
        """Test that anonymous users are redirected to login."""
        url = reverse(
            "extras:archivedjobresult_job_console_entries", kwargs={"pk": ArchivedJobResult.objects.first().pk}
        )
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_get_console_entries_without_permission(self):
        """Test that users without permission get 403."""
        url = reverse(
            "extras:archivedjobresult_job_console_entries", kwargs={"pk": ArchivedJobResult.objects.first().pk}
        )
        self.add_permissions("extras.view_archivedjobresult")
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_get_console_entries_with_constrained_permission(self):
        """Test that constrained permissions filter console entries correctly."""
        instance = (
            ArchivedJobResult.objects.annotate(jc_count=Count("job_console_entries")).filter(jc_count__gte=2).first()
        )
        url = reverse("extras:archivedjobresult_job_console_entries", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult")

        # Create constrained permission that allows viewing only the first entry
        obj_perm = ObjectPermission(name="View limited console entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(ArchivedJobConsoleEntry))
        # Add constraint to only show first entry
        obj_perm.constraints = {"id__in": [instance.job_console_entries.first().id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should see allowed entries
        self.assertBodyContains(response, instance.job_console_entries.first().text)
        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn(instance.job_console_entries.last().text, response_raw_content)

    def test_get_console_entries_with_permission(self):
        """Test full page load for completed job (no polling)."""
        instance = (
            ArchivedJobResult.objects.annotate(jc_count=Count("job_console_entries")).filter(jc_count__gte=2).first()
        )
        url = reverse("extras:archivedjobresult_job_console_entries", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjobconsoleentry")
        response = self.client.get(url)

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, instance.job_console_entries.first().text)
        self.assertBodyContains(response, instance.job_console_entries.last().text)
        # Should NOT show polling message for completed jobs
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn("updating every 2 seconds...", response_raw_content)
        self.assertNotIn("htmx-poller", response_raw_content)

    def test_export_job_console_entries_anonymous(self):
        """Test that anonymous users are redirected to login."""
        url = reverse(
            "extras:archivedjobresult_export_job_console_entries", kwargs={"pk": ArchivedJobResult.objects.first().pk}
        )
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_export_job_console_entries_without_permission(self):
        """Test that users without permission get 403."""
        url = reverse(
            "extras:archivedjobresult_export_job_console_entries", kwargs={"pk": ArchivedJobResult.objects.first().pk}
        )
        self.add_permissions("extras.view_archivedjobresult")
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_export_job_console_entries_with_permission(self):
        """Test that a user with permission can download the console entries as a text file."""
        url = reverse(
            "extras:archivedjobresult_export_job_console_entries", kwargs={"pk": ArchivedJobResult.objects.first().pk}
        )
        self.add_permissions("extras.view_archivedjobresult", "extras.view_archivedjobconsoleentry")
        response = self.client.get(url)

        self.assertHttpStatus(response, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        filename = (
            f"{settings.BRANDING_PREPENDED_FILENAME}job_console_entries_{ArchivedJobResult.objects.first().pk}.txt"
        )
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="{filename}"')

    def test_export_job_console_entries_with_constrained_permission(self):
        """Test that constrained permissions filter console entries correctly."""
        instance = (
            ArchivedJobResult.objects.annotate(jc_count=Count("job_console_entries")).filter(jc_count__gte=2).first()
        )
        url = reverse("extras:archivedjobresult_export_job_console_entries", kwargs={"pk": instance.pk})
        self.add_permissions("extras.view_archivedjobresult")

        # Create constrained permission that allows viewing only the first entry
        obj_perm = ObjectPermission(name="View limited console entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(ArchivedJobConsoleEntry))
        # Add constraint to only show first entry
        obj_perm.constraints = {"id__in": [instance.job_console_entries.first().id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn(instance.job_console_entries.last().text, response_raw_content)
        # Should see allowed entries
        self.assertIn(instance.job_console_entries.first().text, response_raw_content)


class ArchivedObjectChangeTestCase(ViewTestCases.GetObjectViewTestCase, ViewTestCases.ListObjectsViewTestCase):
    model = ArchivedObjectChange

    @override_settings(PAGINATE_COUNT=50)
    def test_list_objects_linkifies_changed_objects_efficiently(self):
        self.add_permissions("extras.view_archivedobjectchange")

        # Create 20 ArchivedObjectChanges for one Location, and 20 more for distinct Statuses (sharing a content-type)
        location = Location.objects.first()
        for i in range(20):
            oc = location.to_objectchange("update")
            oc.request_id = uuid.uuid4()
            oc.save()
            ArchivedObjectChange.from_object_change(oc).save()
            oc = Status.objects.all()[i].to_objectchange("update")
            oc.request_id = uuid.uuid4()
            oc.save()
            ArchivedObjectChange.from_object_change(oc).save()

        # Get the table and assert that the number of queries is not N+1
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        response_body = response.content.decode(response.charset)
        self.assertLess(len(captured), settings.PAGINATE_COUNT)

        # Assert that object URLs are included:
        at_least_one_url = False
        for record in response.context["table"].data.data[: settings.PAGINATE_COUNT]:
            changed_obj = None
            if record.changed_object_type:
                changed_obj = (
                    record.changed_object_type.model_class()._base_manager.filter(pk=record.changed_object_id).first()
                )
            if changed_obj is not None:
                try:
                    self.assertIn(changed_obj.get_absolute_url(), response_body)
                    at_least_one_url = True
                except AttributeError:
                    continue
        self.assertTrue(at_least_one_url, "No changed-object URLs were present in the table?")

    def test_diff_panel_loads_diff_viewer(self):
        """Make sure the JS code needed to initialize the diff view rendering is present in the page."""
        instance = self._get_queryset().first()
        self.add_permissions(f"{self.model._meta.app_label}.view_{self.model._meta.model_name}")
        body = self.client.get(instance.get_absolute_url()).content.decode()
        self.assertIn("js/editor.js", body)


class ComputedFieldTestCase(
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = ComputedField
    slug_source = "label"
    slugify_function = staticmethod(slugify_dashes_to_underscores)

    @classmethod
    def setUpTestData(cls):
        obj_type = ContentType.objects.get_for_model(Location)
        obj_type_1 = ContentType.objects.get_for_model(Interface)

        computed_fields = (
            ComputedField(
                content_type=obj_type,
                label="Computed Field One",
                key="computed_field_one",
                template="Location name is {{ obj.name }}",
                fallback_value="Template error",
                weight=100,
            ),
            ComputedField(
                content_type=obj_type,
                key="computed_field_two",
                label="Computed Field Two",
                template="Location name is {{ obj.name }}",
                fallback_value="Template error",
                weight=100,
            ),
            ComputedField(
                content_type=obj_type,
                key="computed_field_three",
                label="Computed Field Three",
                template="Location name is {{ obj.name }}",
                weight=100,
            ),
            ComputedField(
                content_type=obj_type,
                label="Computed Field Five",
                template="Location name is {{ obj.name }}",
                fallback_value="Template error",
                weight=100,
            ),
        )
        cls.location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        cls.location1 = Location(name="NYC", location_type=cls.location_type, status=status)
        cls.location1.save()

        for cf in computed_fields:
            cf.save()

        cls.form_data = {
            "content_type": obj_type.pk,
            "output_type": ComputedFieldTypeChoices.TYPE_TEXT,
            "key": "computed_field_four",
            "label": "Computed Field Four",
            "template": "{{ obj.name }} is the best Location!",
            "fallback_value": ":skull_emoji:",
            "weight": 100,
        }
        cls.bulk_edit_data = {
            "content_type": obj_type_1.pk,
            "label": "Updated Label",
            "description": "Bulk updated description",
            "grouping": "General Info",
            "fallback_value": "Fallback from bulk edit",
            "weight": 50,
            "advanced_ui": True,
        }

        cls.slug_test_object = "Computed Field Five"


class ComputedFieldRenderingTestCase(TestCase):
    """Tests for the inclusion of ComputedFields, distinct from tests of the ComputedField views themselves."""

    user_permissions = ["dcim.view_locationtype"]

    def setUp(self):
        super().setUp()
        self.computedfield = ComputedField(
            content_type=ContentType.objects.get_for_model(LocationType),
            key="test",
            label="Computed Field",
            template="FOO {{ obj.name }} BAR",
            fallback_value="Fallback Value",
            weight=100,
        )
        self.computedfield.validated_save()
        self.location_type = LocationType.objects.get(name="Campus")

    def test_view_object_with_computed_field(self):
        """Ensure that the computed field template is rendered."""
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(f"FOO {self.location_type.name} BAR", content, content)

    def test_view_object_with_computed_field_fallback_value(self):
        """Ensure that the fallback_value is rendered if the template fails to render."""
        # Make the template invalid to demonstrate the fallback value
        self.computedfield.template = "FOO {{ obj | invalid_filter }}"
        self.computedfield.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn("Fallback Value", content, content)

    def test_view_object_with_computed_field_unsafe_template(self):
        """Ensure that computed field templates can't be used as an XSS vector."""
        self.computedfield.template = '<script>alert("Hello world!"</script>'
        self.computedfield.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)

    def test_view_object_with_computed_field_unsafe_fallback_value(self):
        """Ensure that computed field fallback values can't be used as an XSS vector."""
        self.computedfield.template = "FOO {{ obj | invalid_filter }}"
        self.computedfield.fallback_value = '<script>alert("Hello world!"</script>'
        self.computedfield.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)


# TODO: Change base class to PrimaryObjectViewTestCase
# Blocked by absence of standard create/edit, bulk create views
class ConfigContextTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = ConfigContext

    @classmethod
    def setUpTestData(cls):
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        # Create three ConfigContexts
        for i in range(1, 4):
            configcontext = ConfigContext(name=f"Config Context {i}", data={"foo": i})
            configcontext.save()
            configcontext.locations.add(location)

        cls.form_data = {
            "name": "Config Context X",
            "weight": 200,
            "description": "A new config context",
            "is_active": True,
            "regions": [],
            "locations": [location.pk],
            "roles": [],
            "device_families": [DeviceFamily.objects.first().pk],
            "device_types": [],
            "platforms": [],
            "tenant_groups": [],
            "tenants": [],
            "tags": [],
            "data": '{"foo": 123}',
        }

        cls.bulk_edit_data = {
            "weight": 300,
            "is_active": False,
            "description": "New description",
        }

    def test_schema_validation_pass(self):
        """
        Given a config context schema
        And a config context that conforms to that schema
        Assert that the config context passes schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "string"}}}
        )
        self.add_permissions("extras.add_configcontext")
        self.add_permissions("extras.view_configcontextschema")

        form_data = {
            "name": "Config Context with schema",
            "weight": 200,
            "description": "A new config context",
            "is_active": True,
            "regions": [],
            "locations": [],
            "roles": [],
            "device_families": [],
            "device_types": [],
            "platforms": [],
            "tenant_groups": [],
            "tenants": [],
            "tags": [],
            "data": '{"foo": "bar"}',
            "config_context_schema": schema.pk,
        }

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(
            self._get_queryset().get(name="Config Context with schema").config_context_schema.pk, schema.pk
        )

    def test_schema_validation_fails(self):
        """
        Given a config context schema
        And a config context that *does not* conform to that schema
        Assert that the config context fails schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "integer"}}}
        )
        self.add_permissions("extras.add_configcontext")
        self.add_permissions("extras.view_configcontextschema")

        form_data = {
            "name": "Config Context with bad schema",
            "weight": 200,
            "description": "A new config context",
            "is_active": True,
            "regions": [],
            "locations": [],
            "roles": [],
            "device_families": [],
            "device_types": [],
            "platforms": [],
            "tenant_groups": [],
            "tenants": [],
            "tags": [],
            "data": '{"foo": "bar"}',
            "config_context_schema": schema.pk,
        }

        # Try POST with model-level permission
        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 200)
        self.assertEqual(self._get_queryset().filter(name="Config Context with schema").count(), 0)

    def test_assignment_panel_lists_tags(self):
        """The Assignment panel on the detail page must show the config context's tags."""
        assignment_tag = Tag.objects.create(name="Assignment Panel Tag")
        config_context = ConfigContext.objects.create(name="Tagged Config Context", data={"foo": "bar"})
        config_context.tags.add(assignment_tag)

        self.add_permissions("extras.view_configcontext")
        response = self.client.get(config_context.get_absolute_url(), follow=True)
        self.assertHttpStatus(response, 200)

        content = extract_page_body(response.content.decode(response.charset))
        tags_cell = content[content.index('id="assignment_value_tags"') :]
        self.assertIn(assignment_tag.name, tags_cell.split("</td>")[0])
        self.assertEqual(content.count(assignment_tag.name), 1)


class ConfigContextSchemaTestCase(ViewTestCases.OrganizationalObjectViewTestCase):
    model = ConfigContextSchema

    @classmethod
    def setUpTestData(cls):
        # Create three ConfigContextSchema records
        ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "string"}}}
        )
        ConfigContextSchema.objects.create(
            name="Schema 2", data_schema={"type": "object", "properties": {"bar": {"type": "string"}}}
        )
        ConfigContextSchema.objects.create(
            name="Schema 3", data_schema={"type": "object", "properties": {"baz": {"type": "string"}}}
        )
        ConfigContextSchema.objects.create(
            name="Schema 4", data_schema={"type": "object", "properties": {"baz": {"type": "string"}}}
        )

        cls.form_data = {
            "name": "Schema X",
            "data_schema": '{"type": "object","properties": {"baz": {"type": "string"}}}',  # Intentionally misformatted (missing space) to ensure proper formatting on output
        }

        cls.bulk_edit_data = {
            "description": "New description",
        }

    def _get_validation_url(self, instance):
        return reverse("extras:configcontextschema_validation", kwargs={"pk": instance.pk})

    def test_validation_action_without_permission(self):
        instance = self._get_queryset().first()
        response = self.client.get(self._get_validation_url(instance))
        self.assertHttpStatus(response, [403, 404])

    def test_validation_action_with_permission(self):
        instance = self._get_queryset().first()
        self.add_permissions("extras.view_configcontextschema")
        response = self.client.get(self._get_validation_url(instance))
        self.assertHttpStatus(response, 200)
        self.assertIn("text/html", response["Content-Type"])
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("Config Contexts", response_body)
        self.assertIn("Devices", response_body)
        self.assertIn("Virtual Machines", response_body)
        self.assertIn("Validation state", response_body)

    def test_validation_action_with_constrained_permission(self):
        instance1, instance2 = self._get_queryset().all()[:2]
        obj_perm = ObjectPermission(
            name="View ConfigContextSchema",
            constraints={"pk": instance1.pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        response = self.client.get(self._get_validation_url(instance1))
        self.assertHttpStatus(response, 200)
        self.assertIn("text/html", response["Content-Type"])
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("Config Contexts", response_body)
        self.assertIn("Validation state", response_body)
        response = self.client.get(self._get_validation_url(instance2))
        self.assertHttpStatus(response, 404)

    def test_validation_action_with_invalid_schema_renders_no_schema_available(self):
        instance = ConfigContextSchema.objects.create(
            name="Invalid Schema",
            data_schema={"type": 123},
        )
        self.add_permissions("extras.view_configcontextschema")

        response = self.client.get(self._get_validation_url(instance))

        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("Validation state", response_body)
        self.assertIn("No schema available", response_body)


class ContactTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Contact

    @classmethod
    def setUpTestData(cls):
        # Contacts associated with ObjectMetadata objects are protected, create some deletable contacts
        Contact.objects.create(name="Deletable contact 1")
        Contact.objects.create(name="Deletable contact 2")
        Contact.objects.create(name="Deletable contact 3")

        cls.form_data = {
            "name": "new contact",
            "phone": "555-0121",
            "email": "new-contact@example.com",
            "address": "Rainbow Road, Ramus NJ",
        }
        cls.bulk_edit_data = {"address": "Carnegie Hall, New York, NY", "phone": "555-0125"}

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_new_contact_and_assign_contact_to_object(self):
        initial_contact_count = Contact.objects.count()
        initial_contact_association_count = ContactAssociation.objects.count()
        self.add_permissions("extras.add_contact")
        self.add_permissions("extras.add_contactassociation")

        # Try GET with model-level permission
        url = reverse("extras:object_contact_add")
        self.assertHttpStatus(self.client.get(url), 200)
        contact_associated_circuit = Circuit.objects.first()
        self.form_data["associated_object_type"] = ContentType.objects.get_for_model(Circuit).pk
        self.form_data["associated_object_id"] = contact_associated_circuit.pk
        self.form_data["role"] = Role.objects.get_for_model(ContactAssociation).first().pk
        self.form_data["status"] = Status.objects.get_for_model(ContactAssociation).first().pk

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data(self.form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_contact_count + 1, Contact.objects.count())
        self.assertEqual(initial_contact_association_count + 1, ContactAssociation.objects.count())
        contact = Contact.objects.get(name="new contact", phone="555-0121")
        self.assertEqual(contact.name, "new contact")
        self.assertEqual(contact.phone, "555-0121")
        self.assertEqual(contact.email, "new-contact@example.com")
        self.assertEqual(contact.address, "Rainbow Road, Ramus NJ")
        contact_association = ContactAssociation.objects.get(contact=contact)
        self.assertEqual(contact_association.associated_object_type.pk, self.form_data["associated_object_type"])
        self.assertEqual(contact_association.associated_object_id, self.form_data["associated_object_id"])
        self.assertEqual(contact_association.role.pk, self.form_data["role"])
        self.assertEqual(contact_association.status.pk, self.form_data["status"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_new_contact_add_another(self):
        """With `_addanother`, creating and assigning a contact redirects back to the form, keeping the query string
        that identifies the object to assign the next contact to."""
        self.add_permissions("extras.add_contact", "extras.add_contactassociation")
        circuit = Circuit.objects.first()
        circuit_type = ContentType.objects.get_for_model(Circuit)
        url = (
            f"{reverse('extras:object_contact_add')}"
            f"?associated_object_type={circuit_type.pk}&associated_object_id={circuit.pk}"
        )
        data = {
            **self.form_data,
            "associated_object_type": circuit_type.pk,
            "associated_object_id": circuit.pk,
            "role": Role.objects.get_for_model(ContactAssociation).first().pk,
            "status": Status.objects.get_for_model(ContactAssociation).first().pk,
            "_addanother": "",
        }
        response = self.client.post(url, data=post_data(data))
        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, url)
        self.assertTrue(
            ContactAssociation.objects.filter(contact__name="new contact", associated_object_id=circuit.pk).exists()
        )

    def test_new_contact_and_new_team_forms_check_the_new_contact_association(self):
        permitted_circuit, hidden_circuit = Circuit.objects.all()[:2]
        contact_association_type = ContentType.objects.get_for_model(ContactAssociation)
        role = Role.objects.create(name="Permitted contact role")
        other_role = Role.objects.create(name="Other contact role")
        role.content_types.add(contact_association_type)
        other_role.content_types.add(contact_association_type)
        non_contact_role = Role.objects.create(name="Role without contact associations")
        association_data = {
            "associated_object_type": ContentType.objects.get_for_model(Circuit).pk,
            "role": role.pk,
            "status": Status.objects.get_for_model(ContactAssociation).first().pk,
        }
        new_object_forms = (
            ("extras:object_contact_add", "extras.add_contact", Contact, "contact", self.form_data),
            ("extras:object_team_add", "extras.add_team", Team, "team", {"name": "New team"}),
        )

        def post(url, form_data, circuit, **overrides):
            data = {**form_data, **association_data, "associated_object_id": circuit.pk, **overrides}
            return self.client.post(url, data=post_data(data))

        for url_name, add_permission, model, association_field, form_data in new_object_forms:
            ObjectPermission.objects.all().delete()
            self.add_permissions(add_permission, "extras.view_role", "extras.view_status")
            self.add_permissions("circuits.view_circuit", constraints={"pk": str(permitted_circuit.pk)})
            url = reverse(url_name)
            created = model.objects.filter(name=form_data["name"])

            with self.subTest(url_name, case="without extras.add_contactassociation"):
                self.assertHttpStatus(post(url, form_data, permitted_circuit), 200)
                self.assertFalse(created.exists())

            self.add_permissions("extras.add_contactassociation", constraints={"role": str(other_role.pk)})
            with self.subTest(url_name, case="association outside the add permission constraints"):
                self.assertHttpStatus(post(url, form_data, permitted_circuit), 200)
                self.assertFalse(created.exists())

            self.remove_permissions("extras.add_contactassociation")
            self.add_permissions("extras.add_contactassociation")
            with self.subTest(url_name, case="associated object that the user cannot view"):
                self.assertHttpStatus(post(url, form_data, hidden_circuit), 200)
                self.assertFalse(created.exists())

            with self.subTest(url_name, case="content type that cannot have contacts"):
                content_type = ContentType.objects.get_for_model(ContentType).pk
                self.assertHttpStatus(post(url, form_data, permitted_circuit, associated_object_type=content_type), 200)
                self.assertFalse(created.exists())

            with self.subTest(url_name, case="role that is not valid for contact associations"):
                self.assertHttpStatus(post(url, form_data, permitted_circuit, role=non_contact_role.pk), 200)
                self.assertFalse(created.exists())

            with self.subTest(url_name, case="validation error on a field that the form does not have"):
                error = ValidationError({association_field: "Rejected by a custom validator."})
                with mock.patch.object(ContactAssociation, "clean", side_effect=error):
                    response = post(url, form_data, permitted_circuit)
                self.assertBodyContains(response, "Rejected by a custom validator.")
                self.assertFalse(created.exists())

            with self.subTest(url_name, case="permitted"):
                self.assertHttpStatus(post(url, form_data, permitted_circuit), 302)
                self.assertTrue(
                    ContactAssociation.objects.filter(
                        **{f"{association_field}__in": created}, associated_object_id=permitted_circuit.pk
                    ).exists()
                )


class ContactAssociationTestCase(
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
):
    model = ContactAssociation

    @classmethod
    def setUpTestData(cls):
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        ip_addresses = IPAddress.objects.all()
        cls.form_data = {
            "contact": Contact.objects.first().pk,
            "team": None,
            "associated_object_type": ContentType.objects.get_for_model(Circuit).pk,
            "associated_object_id": Circuit.objects.first().pk,
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        cls.bulk_edit_data = {
            "role": roles[1].pk,
            "status": statuses[1].pk,
        }
        ContactAssociation.objects.create(
            contact=Contact.objects.first(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[0].pk,
            role=roles[2],
            status=statuses[1],
        )
        ContactAssociation.objects.create(
            contact=Contact.objects.last(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[1].pk,
            role=roles[1],
            status=statuses[2],
        )
        ContactAssociation.objects.create(
            team=Team.objects.first(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[2].pk,
            role=roles[0],
            status=statuses[0],
        )
        ContactAssociation.objects.create(
            team=Team.objects.last(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[3].pk,
            role=roles[0],
            status=statuses[1],
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_assign_existing_contact_to_object(self):
        contact = Contact.objects.first()
        initial_contact_association_count = ContactAssociation.objects.count()
        self.add_permissions("extras.add_contact")
        self.add_permissions("extras.add_contactassociation")

        # Try GET with model-level permission
        url = reverse("extras:object_contact_team_assign")
        self.assertHttpStatus(self.client.get(url), 200)
        contact_associated_circuit = Circuit.objects.first()
        self.form_data["associated_object_type"] = ContentType.objects.get_for_model(Circuit).pk
        self.form_data["associated_object_id"] = contact_associated_circuit.pk
        self.form_data["role"] = Role.objects.get_for_model(ContactAssociation).first().pk
        self.form_data["status"] = Status.objects.get_for_model(ContactAssociation).first().pk

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data(self.form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_contact_association_count + 1, ContactAssociation.objects.count())
        self.assertEqual(contact.pk, self.form_data["contact"])
        contact_association = ContactAssociation.objects.get(
            contact=contact, associated_object_id=contact_associated_circuit.pk
        )
        self.assertEqual(contact_association.associated_object_type.pk, self.form_data["associated_object_type"])
        self.assertEqual(contact_association.associated_object_id, self.form_data["associated_object_id"])
        self.assertEqual(contact_association.role.pk, self.form_data["role"])
        self.assertEqual(contact_association.status.pk, self.form_data["status"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_assign_existing_team_to_object(self):
        team = Team.objects.first()
        initial_contact_association_count = ContactAssociation.objects.count()
        self.add_permissions("extras.add_team")
        self.add_permissions("extras.add_contactassociation")

        # Try GET with model-level permission
        url = reverse("extras:object_contact_team_assign")
        self.assertHttpStatus(self.client.get(url), 200)
        contact_associated_circuit = Circuit.objects.first()
        self.form_data["team"] = team.pk
        self.form_data["contact"] = None
        self.form_data["associated_object_type"] = ContentType.objects.get_for_model(Circuit).pk
        self.form_data["associated_object_id"] = contact_associated_circuit.pk
        self.form_data["role"] = Role.objects.get_for_model(ContactAssociation).first().pk
        self.form_data["status"] = Status.objects.get_for_model(ContactAssociation).first().pk

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data(self.form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_contact_association_count + 1, ContactAssociation.objects.count())
        self.assertEqual(team.pk, self.form_data["team"])
        contact_association = ContactAssociation.objects.get(
            team=team, associated_object_id=contact_associated_circuit.pk
        )
        self.assertEqual(contact_association.associated_object_type.pk, self.form_data["associated_object_type"])
        self.assertEqual(contact_association.associated_object_id, self.form_data["associated_object_id"])
        self.assertEqual(contact_association.role.pk, self.form_data["role"])
        self.assertEqual(contact_association.status.pk, self.form_data["status"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_assign_contact_or_team_with_custom_field(self):
        """Test that custom fields on ContactAssociation can be filled in when assigning a contact or team."""
        custom_field = CustomField.objects.create(
            key="contact_association_field",
            label="Contact Association Field",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            required=True,
        )
        custom_field.content_types.set([ContentType.objects.get_for_model(ContactAssociation)])
        self.add_permissions("extras.add_contactassociation")

        url = reverse("extras:object_contact_team_assign")
        self.assertBodyContains(self.client.get(url), 'name="cf_contact_association_field"')

        data = {**self.form_data, "cf_contact_association_field": "Some value"}
        self.assertHttpStatus(self.client.post(url, data=post_data(data)), 302)
        self.assertTrue(
            ContactAssociation.objects.filter(_custom_field_data__contact_association_field="Some value").exists()
        )


class CustomLinkTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = CustomLink

    @classmethod
    def setUpTestData(cls):
        obj_type = ContentType.objects.get_for_model(Location)
        obj_type1 = ContentType.objects.get_for_model(Interface)

        customlinks = (
            CustomLink(
                content_type=obj_type,
                name="customlink-1",
                text="customlink text 1",
                target_url="http://customlink1.com",
                weight=100,
                button_class="default",
                new_window=False,
            ),
            CustomLink(
                content_type=obj_type,
                name="customlink-2",
                text="customlink text 2",
                target_url="http://customlink2.com",
                weight=100,
                button_class="default",
                new_window=False,
            ),
            CustomLink(
                content_type=obj_type,
                name="customlink-3",
                text="customlink text 3",
                target_url="http://customlink3.com",
                weight=100,
                button_class="default",
                new_window=False,
            ),
        )

        for link in customlinks:
            link.save()

        cls.form_data = {
            "content_type": obj_type.pk,
            "name": "customlink-4",
            "text": "customlink text 4",
            "target_url": "http://customlink4.com",
            "weight": 100,
            "button_class": "default",
            "new_window": False,
        }
        cls.bulk_edit_data = {
            "content_type": obj_type1.pk,
            "weight": 200,
            "button_class": "success",
            "new_window": True,
            "text": "Updated customlink text",
            "target_url": "http://bulk-edit-link.com",
        }


class CustomFieldTestCase(
    # No NotesViewTestCase, at least for now
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = CustomField
    slugify_function = staticmethod(slugify_dashes_to_underscores)

    @classmethod
    def setUpTestData(cls):
        ipaddress_ct = ContentType.objects.get_for_model(IPAddress)
        prefix_ct = ContentType.objects.get_for_model(Prefix)
        device_ct = ContentType.objects.get_for_model(Device)
        obj_type = ContentType.objects.get_for_model(Location)

        custom_fields = [
            CustomField(
                type=CustomFieldTypeChoices.TYPE_BOOLEAN,
                label="Custom Field Boolean Type",
                default="",
            ),
            CustomField(
                type=CustomFieldTypeChoices.TYPE_TEXT,
                label="Custom Field Text",
                default="",
            ),
            CustomField(
                type=CustomFieldTypeChoices.TYPE_INTEGER,
                label="Custom Field Integer",
                default="",
            ),
            CustomField(
                type=CustomFieldTypeChoices.TYPE_TEXT,
                # https://github.com/nautobot/nautobot/issues/1962
                label="Custom field? With special / unusual characters!",
                default="",
            ),
        ]

        cls.slug_test_object = "Custom Field Integer"

        for custom_field in custom_fields:
            custom_field.validated_save()
            custom_field.content_types.set([obj_type, device_ct])

        cls.form_data = {
            "content_types": [obj_type.pk],
            "type": CustomFieldTypeChoices.TYPE_BOOLEAN,  # type is mandatory but cannot be changed once set.
            "key": "custom_field_boolean_type",  # key is mandatory but cannot be changed once set.
            "label": "Custom Field Boolean",
            "default": None,
            "filter_logic": "loose",
            "weight": 100,
            # These are the "management_form" fields required by the dynamic CustomFieldChoice formsets.
            "custom_field_choices-TOTAL_FORMS": "0",  # Set to 0 so validation succeeds until we need it
            "custom_field_choices-INITIAL_FORMS": "1",
            "custom_field_choices-MIN_NUM_FORMS": "0",
            "custom_field_choices-MAX_NUM_FORMS": "1000",
        }

        cls.bulk_edit_data = {
            "grouping": "Updated Grouping",
            "description": "Updated description for testing bulk edit.",
            "required": True,
            "filter_logic": "loose",
            "weight": 200,
            "advanced_ui": True,
            "add_content_types": [ipaddress_ct.pk, prefix_ct.pk],
            "remove_content_types": [device_ct.pk],
        }

    def test_customfield_description_rendered_as_markdown(self):
        """The description field is rendered as Markdown on the CustomField detail view."""
        self.add_permissions("extras.view_customfield")
        custom_field = CustomField.objects.create(
            key="markdown_description_cf",
            label="Markdown Description CF",
            type=CustomFieldTypeChoices.TYPE_TEXT,
            description="**bold description**",
        )
        response = self.client.get(custom_field.get_absolute_url())
        self.assertBodyContains(response, "<strong>bold description</strong>", html=True)

    def test_create_object_without_permission(self):
        # Can't have two CustomFields with the same "key"
        self.form_data = self.form_data.copy()
        self.form_data["key"] = "custom_field_boolean_2"
        super().test_create_object_without_permission()

    def test_create_object_with_permission(self):
        # Can't have two CustomFields with the same "key"
        self.form_data = self.form_data.copy()
        self.form_data["key"] = "custom_field_boolean_2"
        super().test_create_object_with_permission()

    def test_create_object_with_constrained_permission(self):
        # Can't have two CustomFields with the same "key"
        self.form_data = self.form_data.copy()
        self.form_data["key"] = "custom_field_boolean_2"
        super().test_create_object_with_constrained_permission()

    def test_create_custom_field_with_choices(self):
        """Ensure a select-type CustomField can be created with multiple valid choices.."""
        self.add_permissions("extras.add_customfield", "extras.view_customfield")

        content_type = ContentType.objects.get_for_model(Location)

        form_data = {
            "content_types": [content_type.pk],
            "type": CustomFieldTypeChoices.TYPE_SELECT,
            "key": "select_with_choices",
            "label": "Select Field with Choices",
            "default": "",
            "filter_logic": "loose",
            "weight": 100,
            "custom_field_choices-TOTAL_FORMS": "2",
            "custom_field_choices-INITIAL_FORMS": "0",
            "custom_field_choices-MIN_NUM_FORMS": "0",
            "custom_field_choices-MAX_NUM_FORMS": "1000",
            "custom_field_choices-0-value": "Option A",
            "custom_field_choices-0-weight": "100",
            "custom_field_choices-1-value": "Option B",
            "custom_field_choices-1-weight": "200",
        }

        response = self.client.post(reverse("extras:customfield_add"), data=form_data, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(CustomField.objects.filter(key="select_with_choices").exists())

        field = CustomField.objects.get(key="select_with_choices")
        self.assertEqual(field.custom_field_choices.count(), 2)
        self.assertSetEqual(
            set(field.custom_field_choices.values_list("value", flat=True)),
            {"Option A", "Option B"},
        )

    def test_update_select_custom_field_add_choice(self):
        """Test that submitting the edit form with both existing and new choices
        results in the new choice being saved correctly."""
        self.add_permissions("extras.change_customfield", "extras.view_customfield")

        content_type = ContentType.objects.get_for_model(Location)
        field = CustomField.objects.create(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="Editable Select Field",
            key="editable_select_field",
        )
        field.content_types.set([content_type])

        # Added initial choice
        initial_choice = CustomFieldChoice.objects.create(
            custom_field=field,
            value="Initial Option",
            weight=100,
        )

        url = reverse("extras:customfield_edit", args=[field.pk])
        form_data = {
            "content_types": [content_type.pk],
            "type": field.type,
            "key": field.key,
            "label": field.label,
            "default": "",
            "filter_logic": "loose",
            "weight": 100,
            "custom_field_choices-TOTAL_FORMS": "2",
            "custom_field_choices-INITIAL_FORMS": "1",
            "custom_field_choices-MIN_NUM_FORMS": "0",
            "custom_field_choices-MAX_NUM_FORMS": "1000",
            "custom_field_choices-0-id": initial_choice.pk,
            "custom_field_choices-0-value": "Initial Option",
            "custom_field_choices-0-weight": "100",
            "custom_field_choices-1-value": "New Option",
            "custom_field_choices-1-weight": "200",
        }

        response = self.client.post(url, data=form_data, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(field.custom_field_choices.count(), 2)
        self.assertTrue(field.custom_field_choices.filter(value="New Option").exists())

    def test_update_select_custom_field_remove_choice(self):
        """Test removing a choice from a select field."""
        self.add_permissions("extras.change_customfield", "extras.view_customfield")

        content_type = ContentType.objects.get_for_model(Location)
        field = CustomField.objects.create(
            type=CustomFieldTypeChoices.TYPE_SELECT,
            label="Deletable Select Field",
            key="deletable_select_field",
        )
        field.content_types.set([content_type])

        choice = CustomFieldChoice.objects.create(
            custom_field=field,
            value="Choice To Delete",
            weight=100,
        )

        url = reverse("extras:customfield_edit", args=[field.pk])
        form_data = {
            "content_types": [content_type.pk],
            "type": field.type,
            "key": field.key,
            "label": field.label,
            "default": "",
            "filter_logic": "loose",
            "weight": 100,
            "custom_field_choices-TOTAL_FORMS": "1",
            "custom_field_choices-INITIAL_FORMS": "1",
            "custom_field_choices-MIN_NUM_FORMS": "0",
            "custom_field_choices-MAX_NUM_FORMS": "1000",
            "custom_field_choices-0-id": choice.pk,
            "custom_field_choices-0-value": choice.value,
            "custom_field_choices-0-weight": choice.weight,
            "custom_field_choices-0-DELETE": "on",
        }

        response = self.client.post(url, data=form_data, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(field.custom_field_choices.count(), 0)

    def test_create_custom_field_with_invalid_choice_data(self):
        """Ensure invalid choice formset blocks saving."""
        self.add_permissions("extras.add_customfield", "extras.view_customfield")

        content_type = ContentType.objects.get_for_model(Location)

        form_data = {
            "content_types": [content_type.pk],
            "type": CustomFieldTypeChoices.TYPE_SELECT,
            "key": "invalid_choice_field",
            "label": "Field with Invalid Choice",
            "default": "",
            "filter_logic": "loose",
            "weight": 100,
            "custom_field_choices-TOTAL_FORMS": "1",
            "custom_field_choices-INITIAL_FORMS": "0",
            "custom_field_choices-MIN_NUM_FORMS": "0",
            "custom_field_choices-MAX_NUM_FORMS": "1000",
            # Invalid: missing weight, empty value
            "custom_field_choices-0-value": "",
        }

        response = self.client.post(reverse("extras:customfield_add"), data=form_data)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(CustomField.objects.filter(key="invalid_choice_field").exists())
        self.assertFormSetError(
            response.context["choices"], form_index=0, field="value", errors=["This field is required."]
        )
        self.assertFormSetError(
            response.context["choices"], form_index=0, field="weight", errors=["This field is required."]
        )

    def test_custom_field_update_form_render_scope_filter_section_properly(self):
        self.add_permissions("extras.change_customfield", "extras.view_customfield")

        content_type = ContentType.objects.get_for_model(Location)
        cf = CustomField.objects.create(
            label="Test CF",
            type=CustomFieldTypeChoices.TYPE_TEXT,
        )
        cf.content_types.set([content_type])

        url = reverse("extras:customfield_edit", args=[cf.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        self.assertInHTML('<select name="scope-location_type"', response_content)
        self.assertInHTML('<select name="scope-parent"', response_content)

        cf.required = True
        cf.save()

        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        self.assertInHTML("Scope filter can be set only for non-required custom fields.", response_content)
        self.assertNotIn('<select name="scope-location_type"', response_content)
        self.assertNotIn('<select name="scope-parent"', response_content)

    def test_scope_filter_fields_without_content_type(self):
        self.add_permissions("extras.change_customfield")
        url = reverse("extras:customfield_scope_filter_fields")

        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        self.assertInHTML("Please select content types first to load scope filter available fields.", response_content)

    def test_scope_filter_fields_with_invalid_content_type(self):
        self.add_permissions("extras.change_customfield")
        url = reverse("extras:customfield_scope_filter_fields")

        response = self.client.get(url, {"content_type": 999})

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        self.assertInHTML("Please select content types first to load scope filter available fields.", response_content)
        self.assertNotIn('<select name="scope-location_type"', response_content)
        self.assertNotIn('<select name="scope-parent"', response_content)

    def test_scope_filter_fields_with_valid_content_type(self):
        self.add_permissions("extras.change_customfield")
        content_type = ContentType.objects.get_for_model(Location)

        url = reverse("extras:customfield_scope_filter_fields") + f"?content_types={content_type.pk}"
        response = self.client.get(url)

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        # Check if tabs are present
        self.assertIn("Basic", response_content)
        self.assertIn("Advanced", response_content)
        # Check example select are present
        self.assertInHTML('<select name="scope-location_type"', response_content)
        self.assertInHTML('<select name="scope-parent"', response_content)

    def test_scope_filter_fields_when_field_is_required(self):
        self.add_permissions("extras.change_customfield")
        url = reverse("extras:customfield_scope_filter_fields")

        response = self.client.get(url, {"content_type": 999, "required": "on"})

        self.assertEqual(response.status_code, HTTPStatus.OK)

        response_content = response.content.decode(response.charset)
        self.assertIn("nb-scope-filter-form-container", response_content)
        self.assertInHTML("Scope filter can be set only for non-required custom fields.", response_content)
        self.assertNotIn('<select name="scope-location_type"', response_content)
        self.assertNotIn('<select name="scope-parent"', response_content)


class CustomLinkRenderingTestCase(TestCase):
    """Tests for the inclusion of CustomLinks, distinct from tests of the CustomLink views themselves."""

    user_permissions = ["dcim.view_location"]

    @classmethod
    def setUpTestData(cls):
        cls.content_type = ContentType.objects.get_for_model(Location)
        location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        cls.location = Location(name="Test Location", location_type=location_type, status=status)
        cls.location.save()

    def test_view_object_with_single_custom_link(self):
        customlink = CustomLink(
            content_type=self.content_type,
            name="Test",
            text="FOO {{ obj.name }} BAR",
            target_url="http://example.com/?location={{ obj.name }}",
            new_window=True,
        )
        customlink.save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(f"FOO {self.location.name} BAR", content, content)
        self.assertInHTML(
            f'<a href="http://example.com/?location={self.location.name}" target="_blank" class="btn btn-secondary">'
            f'<span aria-hidden="true" class="mdi mdi-link-variant me-4"></span>FOO {self.location.name} BAR</a>',
            content,
        )

    def test_view_object_with_single_grouped_custom_link(self):
        customlink = CustomLink(
            content_type=self.content_type,
            name="Test",
            text="Link 1",
            target_url="http://example.com/1",
            group_name="Group 1",
            button_class="primary",
            new_window=False,
        )
        customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="primary", text="Group 1"), content)
        self.assertInHTML('<li><a class="dropdown-item" href="http://example.com/1">Link 1</a></li>', content)

    def test_view_object_with_single_custom_link_group(self):
        for index, button_class in enumerate(["primary", "danger"], start=1):
            customlink = CustomLink(
                content_type=self.content_type,
                name=f"Test {index}",
                text=f"Link {index}",
                target_url=f"http://example.com/{index}",
                group_name="Group 1",
                button_class=button_class,
                new_window=False,
            )
            customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="primary", text="Group 1"), content)
        self.assertInHTML('<li><a class="dropdown-item" href="http://example.com/1">Link 1</a></li>', content)
        self.assertInHTML('<li><a class="dropdown-item" href="http://example.com/2">Link 2</a></li>', content)

    def test_view_object_with_multiple_custom_links(self):
        for index, button_class in enumerate(["primary", "default"], start=1):
            customlink = CustomLink(
                content_type=self.content_type,
                name=f"Test {index}",
                text=f"Link {index}",
                target_url=f"http://example.com/{index}",
                button_class=button_class,
                new_window=False,
            )
            customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="secondary", text="Links"), content)
        self.assertInHTML(
            '<li><a class="dropdown-item text-primary" href="http://example.com/1">Link 1</a></li>', content
        )
        self.assertInHTML('<li><a class="dropdown-item" href="http://example.com/2">Link 2</a></li>', content)

    def test_view_object_with_multiple_custom_link_groups(self):
        for index, button_class in enumerate(["primary", "default"], start=1):
            customlink = CustomLink(
                content_type=self.content_type,
                name=f"Test {index}",
                text=f"Link {index}",
                target_url=f"http://example.com/{index}",
                group_name=f"Group {index}",
                button_class=button_class,
                new_window=False,
            )
            customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="secondary", text="Links"), content)
        self.assertInHTML(DROPDOWN_GROUP.format(text="Group 1", links=""), content)
        self.assertInHTML(
            '<li><a class="dropdown-item ps-24 text-primary" href="http://example.com/1">Link 1</a></li>', content
        )
        self.assertInHTML(DROPDOWN_DIVIDER + DROPDOWN_GROUP.format(text="Group 2", links=""), content)
        self.assertInHTML(DROPDOWN_DIVIDER, content, count=1)
        self.assertInHTML('<li><a class="dropdown-item ps-24" href="http://example.com/2">Link 2</a></li>', content)

    def test_view_object_with_grouped_and_ungrouped_custom_links(self):
        for index, group_name in enumerate(["", "Group 1"], start=1):
            customlink = CustomLink(
                content_type=self.content_type,
                name=f"Test {index}",
                text=f"Link {index}",
                target_url=f"http://example.com/{index}",
                group_name=group_name,
                button_class="danger",
                new_window=False,
            )
            customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="secondary", text="Links"), content)
        self.assertInHTML(
            '<li><a class="dropdown-item text-danger" href="http://example.com/1">Link 1</a></li>', content
        )
        self.assertInHTML(DROPDOWN_DIVIDER + DROPDOWN_GROUP.format(text="Group 1", links=""), content)
        self.assertInHTML(
            '<li><a class="dropdown-item ps-24 text-danger" href="http://example.com/2">Link 2</a></li>', content
        )

    def test_view_object_with_single_failing_custom_link(self):
        customlink = CustomLink(
            content_type=self.content_type,
            name="Test",
            text="{{ 1 / 0 }}",
            target_url="http://example.com/",
            new_window=False,
        )
        customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DISABLED_LINK_BUTTON.format(css_class="", title="division by zero", text="Test"), content)

    def test_view_object_with_multiple_custom_links_one_failing(self):
        for index, text in enumerate(["Link 1", "{{ 1 / 0 }}"], start=1):
            customlink = CustomLink(
                content_type=self.content_type,
                name=f"Test {index}",
                text=text,
                target_url=f"http://example.com/{index}",
                new_window=False,
            )
            customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(DROPDOWN_TRIGGER.format(css_class="secondary", text="Links"), content)
        self.assertInHTML('<li><a class="dropdown-item" href="http://example.com/1">Link 1</a></li>', content)
        self.assertInHTML(DISABLED_DROPDOWN_LINK.format(css_class="", title="division by zero", text="Test 2"), content)

    def test_view_object_with_unsafe_custom_link_text(self):
        """Ensure that custom links can't be used as a vector for injecting scripts or breaking HTML."""
        customlink = CustomLink(
            content_type=self.content_type,
            name="Test",
            text='<script>alert("Hello world!")</script>',
            target_url="http://example.com/?location=None",
            new_window=False,
        )
        customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)
        self.assertIn(format_html('<a href="{}"', customlink.target_url), content, content)

    def test_view_object_with_unsafe_custom_link_url(self):
        """Ensure that custom links can't be used as a vector for injecting scripts or breaking HTML."""
        customlink = CustomLink(
            content_type=self.content_type,
            name="Test",
            text="Hello",
            target_url='"><script>alert("Hello world!")</script><a href="',
            new_window=False,
        )
        customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)
        self.assertIn(format_html('<a href="{}"', customlink.target_url), content, content)

    def test_view_object_with_unsafe_custom_link_name(self):
        """Ensure that custom links can't be used as a vector for injecting scripts or breaking HTML."""
        customlink = CustomLink(
            content_type=self.content_type,
            name='<script>alert("Hello World")</script>',
            text="Hello",
            target_url="http://example.com/?location={{ obj.name ",  # intentionally bad jinja2 to trigger error case
            new_window=False,
        )
        customlink.validated_save()

        response = self.client.get(self.location.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)

    def test_custom_link_url_scheme_enforcement(self):
        """A target URL that renders to a script-executing scheme must not reach the link href."""
        content_type = ContentType.objects.get_for_model(Location)
        location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        location = Location(name="Test Location", location_type=location_type, status=status)
        location.save()

        for target_url, needle, group_name in [
            ("javascript:alert('xss')", "javascript:alert", ""),
            ("  javascript:alert('xss')", "javascript:alert", ""),
            ("data:text/html,<script>alert('xss')</script>", "data:text/html", ""),
            ("javascript:alert('xss')", "javascript:alert", "Links"),
        ]:
            with self.subTest(target_url=target_url, group_name=group_name):
                CustomLink.objects.all().delete()
                CustomLink.objects.create(
                    content_type=content_type,
                    name="Test",
                    text="Hello",
                    target_url=target_url,
                    group_name=group_name,
                    new_window=False,
                )
                response = self.client.get(location.get_absolute_url(), follow=True)
                self.assertEqual(response.status_code, 200)
                content = extract_page_body(response.content.decode(response.charset))
                self.assertNotIn(needle, content, content)
                self.assertIn("disallowed scheme", content, content)

        CustomLink.objects.all().delete()
        CustomLink.objects.create(
            content_type=content_type, name="Test", text="Hello", target_url="/dcim/locations/", new_window=False
        )
        response = self.client.get(location.get_absolute_url(), follow=True)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn('href="/dcim/locations/"', content, content)
        self.assertNotIn("disallowed scheme", content, content)

    def test_custom_link_render_error_has_tooltip(self):
        """A custom link that fails to render shows its error in a tooltip on a wrapper around the disabled button."""
        content_type = ContentType.objects.get_for_model(Location)
        location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        location = Location.objects.create(name="Test Location", location_type=location_type, status=status)
        with self.assertRaises(Exception) as cm:
            render_jinja2("{{ obj | bar }}", {"obj": location})
        error = escape(str(cm.exception))

        icon = '<span aria-hidden="true" class="mdi mdi-alert me-4"></span>Broken'
        for group_name, wrapper_class, link_class, link_body in [
            ("", "d-inline-block", "btn btn-secondary disabled", icon),
            ("Links", "d-block", "disabled dropdown-item", f'<span class="text-secondary">{icon}</span>'),
        ]:
            with self.subTest(group_name=group_name):
                CustomLink.objects.all().delete()
                CustomLink.objects.create(
                    content_type=content_type,
                    name="Broken",
                    text="{{ obj | bar }}",
                    target_url="/dcim/locations/",
                    group_name=group_name,
                    new_window=False,
                )
                response = self.client.get(location.get_absolute_url(), follow=True)
                self.assertBodyContains(
                    response,
                    f'<span class="{wrapper_class}" tabindex="0" data-bs-toggle="tooltip" data-bs-title="{error}">'
                    f'<a aria-disabled="true" class="{link_class}">{link_body}</a></span>',
                    html=True,
                )


class CustomFieldRenderingTestCase(TestCase):
    """Tests for the rendering of custom field values on object detail views."""

    user_permissions = ["dcim.view_location"]

    @classmethod
    def setUpTestData(cls):
        cls.cf_url = CustomField.objects.create(type=CustomFieldTypeChoices.TYPE_URL, label="Doc Link")
        cls.cf_url.content_types.set([ContentType.objects.get_for_model(Location)])
        location_type = LocationType.objects.get(name="Campus")
        status = Status.objects.get_for_model(Location).first()
        cls.location = Location.objects.create(name="CF Render Location", location_type=location_type, status=status)

    def test_url_custom_field_renders_link(self):
        self.location._custom_field_data[self.cf_url.key] = "https://example.com/docs"
        self.location.validated_save()
        response = self.client.get(self.location.get_absolute_url())
        self.assertBodyContains(response, '<a href="https://example.com/docs">https://example.com/docs</a>', html=True)

    def test_url_custom_field_with_disallowed_scheme_renders_text(self):
        """A stored URL value whose scheme is not allowed (e.g. saved before validation existed) is not a link."""
        self.location._custom_field_data[self.cf_url.key] = "javascript:alert('cf-xss')"
        self.location.save()  # bypass validation to simulate a pre-existing value
        response = self.client.get(self.location.get_absolute_url())
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn("javascript:alert(&#x27;cf-xss&#x27;)", content, content)
        self.assertNotIn('href="javascript:', content, content)


class DynamicGroupTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    # NOTE: This isn't using `ViewTestCases.PrimaryObjectViewTestCase` because bulk-import/edit
    # views for DynamicGroup do not make sense at this time, primarily because `content_type` is
    # immutable after create.
):
    model = DynamicGroup

    @classmethod
    def setUpTestData(cls):
        content_type = ContentType.objects.get_for_model(Device)

        # DynamicGroup objects to test.
        cls.dynamic_groups = [
            DynamicGroup.objects.create(name="DG 1", content_type=content_type),
            DynamicGroup.objects.create(name="DG 2", content_type=content_type),
            DynamicGroup.objects.create(name="DG 3", content_type=content_type),
        ]

        cls.form_data = {
            "name": "new_dynamic_group",
            "description": "I am a new dynamic group object.",
            "content_type": content_type.pk,
            "group_type": DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
            "tenant": Tenant.objects.first().pk,
            "tags": [t.pk for t in Tag.objects.get_for_model(DynamicGroup)],
            # Management form fields required for the dynamic formset
            "dynamic_group_memberships-TOTAL_FORMS": "0",
            "dynamic_group_memberships-INITIAL_FORMS": "1",
            "dynamic_group_memberships-MIN_NUM_FORMS": "0",
            "dynamic_group_memberships-MAX_NUM_FORMS": "1000",
        }
        cls.bulk_edit_data = {
            "description": "This is a very detailed new description",
            "tenant": Tenant.objects.last().pk,
        }

    def _get_queryset(self):
        return super()._get_queryset().filter(group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER)  # TODO

    def _add_group_permissions(self, instance):
        self.add_permissions(
            "extras.view_dynamicgroup",
            get_permission_for_model(instance.content_type.model_class(), "view"),
        )

    def _assert_members_tab_indicator(self, response_body, expected_count):
        self.assertIn('aria-controls="members"', response_body)
        self.assertIn("Members", response_body)
        if expected_count > 0:
            self.assertRegex(
                response_body,
                re.compile(
                    rf'aria-controls="members".*?Members\s*<span[^>]*badge[^>]*>\s*{expected_count}\s*</span>',
                    re.DOTALL,
                ),
            )

    def create_dynamic_group(self):
        location_ct = ContentType.objects.get_for_model(Location)

        dynamic_set_root = DynamicGroup.objects.create(
            name="DG Root Set",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_SET,
        )
        dynamic_filter = DynamicGroup.objects.create(
            name="DG Dynamic Filter",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
            filter={"name": ["Location 1"]},
        )
        dynamic_set = DynamicGroup.objects.create(
            name="DG Dynamic Set",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_SET,
        )
        dynamic_set_child_a = DynamicGroup.objects.create(
            name="DG Dynamic Set Child A",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
            filter={"name": ["Location 1"]},
        )
        dynamic_set_child_b = DynamicGroup.objects.create(
            name="DG Dynamic Set Child B",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
            filter={"name": ["Location 3"]},
        )
        static_group = DynamicGroup.objects.create(
            name="DG Static",
            content_type=location_ct,
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        static_group.add_members(Location.objects.filter(name__in=["Location 1", "Location 3"]))

        DynamicGroupMembership.objects.create(
            parent_group=dynamic_set_root,
            group=dynamic_filter,
            weight=10,
            operator=DynamicGroupOperatorChoices.OPERATOR_UNION,
        )
        DynamicGroupMembership.objects.create(
            parent_group=dynamic_set_root,
            group=dynamic_set,
            weight=20,
            operator=DynamicGroupOperatorChoices.OPERATOR_UNION,
        )
        DynamicGroupMembership.objects.create(
            parent_group=dynamic_set,
            group=dynamic_set_child_a,
            weight=10,
            operator=DynamicGroupOperatorChoices.OPERATOR_UNION,
        )
        DynamicGroupMembership.objects.create(
            parent_group=dynamic_set,
            group=dynamic_set_child_b,
            weight=20,
            operator=DynamicGroupOperatorChoices.OPERATOR_UNION,
        )

        for group in [dynamic_filter, dynamic_set_child_a, dynamic_set_child_b, dynamic_set]:
            group.update_cached_members()

        return dynamic_filter, dynamic_set, static_group

    def test_dynamic_filter(self):
        dynamic_filter, _, _ = self.create_dynamic_group()
        self._add_group_permissions(dynamic_filter)

        response = self.client.get(dynamic_filter.get_absolute_url())
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))

        self.assertIn("Ancestors", response_body)
        self.assertRegex(
            response_body,
            re.compile(rf"\?ancestors={dynamic_filter.pk}[^>]*>\s*1\s*<", re.DOTALL),
        )
        self.assertIn("Descendants", response_body)
        self.assertRegex(
            response_body,
            re.compile(rf"\?descendants={dynamic_filter.pk}[^>]*>\s*0\s*<", re.DOTALL),
        )
        self._assert_members_tab_indicator(response_body, dynamic_filter.count)
        self.assertIn("Filter", response_body)
        self.assertRegex(
            response_body,
            re.compile(
                r'<pre><code class="language-json">\{\s*&quot;name&quot;:\s*\[\s*&quot;Location 1&quot;\s*\]\s*\}</code></pre>',
                re.DOTALL,
            ),
        )

    def test_dynamic_set(self):
        _, dynamic_set, _ = self.create_dynamic_group()
        self._add_group_permissions(dynamic_set)

        response = self.client.get(dynamic_set.get_absolute_url())
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))

        self.assertIn("Ancestors", response_body)
        self.assertRegex(
            response_body,
            re.compile(rf"\?ancestors={dynamic_set.pk}[^>]*>\s*1\s*<", re.DOTALL),
        )
        self.assertIn("Descendants", response_body)
        self.assertRegex(
            response_body,
            re.compile(rf"\?descendants={dynamic_set.pk}[^>]*>\s*2\s*<", re.DOTALL),
        )
        self._assert_members_tab_indicator(response_body, dynamic_set.count)
        self.assertIn("FILTER QUERY LOGIC", response_body)
        self.assertIn("This is a raw representation of the underlying filter", response_body)
        self.assertRegex(
            response_body,
            re.compile(
                r"<pre>\(\s*name=&#x27;Location 1&#x27; OR name=&#x27;Location 3&#x27;\s*\)</pre>",
                re.DOTALL,
            ),
        )

    def test_static(self):
        _, _, static_group = self.create_dynamic_group()
        self._add_group_permissions(static_group)

        response = self.client.get(static_group.get_absolute_url())
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))

        self._assert_members_tab_indicator(response_body, static_group.count)
        self.assertNotIn("Ancestors", response_body)
        self.assertNotIn("Descendants", response_body)

        # Member content lives on the separate "Members" tab
        members_url = reverse("extras:dynamicgroup_members", kwargs={"pk": static_group.pk})
        members_response = self.client.get(members_url)
        self.assertHttpStatus(members_response, 200)
        members_body = extract_page_body(members_response.content.decode(members_response.charset))
        self.assertIn("You can bulk-add and bulk-remove members of this group from the", members_body)
        self.assertNotIn("Dynamic group membership is cached for performance reasons", members_body)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_members_tab_action_return_url(self):
        """Edit/delete actions on the Members tab return to the Members tab, not the group's detail page (#9117)."""
        static_group = DynamicGroup.objects.create(
            name="DG Members Return URL",
            content_type=ContentType.objects.get_for_model(Location),
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        static_group.add_members(Location.objects.all()[:2])
        self.add_permissions("dcim.change_location", "dcim.delete_location")

        group_url = static_group.get_absolute_url()
        members_url = reverse("extras:dynamicgroup_members", kwargs={"pk": static_group.pk})
        response = self.client.get(members_url)
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))

        self.assertIn(f"/edit/?return_url={members_url}", body)
        self.assertIn(f"/delete/?return_url={members_url}", body)
        self.assertNotIn(f'return_url={group_url}"', body)

    @override_settings(PAGINATE_COUNT=1)
    def test_get_object_dynamic_set_descendants_view_more(self):
        _, dynamic_set, _ = self.create_dynamic_group()
        self._add_group_permissions(dynamic_set)

        response = self.client.get(dynamic_set.get_absolute_url())
        self.assertHttpStatus(response, 200)
        response_data = extract_page_body(response.content.decode(response.charset))
        view_more_url = reverse("extras:dynamicgroup_list") + f"?descendants={dynamic_set.pk}"
        view_more_link = (
            f'<a href="{view_more_url}"><span class="mdi mdi-dots-horizontal" aria-hidden="true"></span>'
            "View 1 more Descendants</a>"
        )
        self.assertInHTML(view_more_link, response_data)

    def test_get_object_with_permission(self):
        location_ct = ContentType.objects.get_for_model(Location)
        instance = self._get_queryset().exclude(content_type=location_ct).first()
        # Add view permissions for the group's members:
        self.add_permissions(
            get_permission_for_model(instance.content_type.model_class(), "view"), "extras.view_dynamicgroup"
        )

        response = self.client.get(instance.get_absolute_url())
        self.assertHttpStatus(response, 200)

        # Check that the "members" table on the Members tab includes all appropriate member objects
        members_url = reverse("extras:dynamicgroup_members", kwargs={"pk": instance.pk})
        response = self.client.get(members_url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        for member in instance.members:
            self.assertIn(str(member.pk), response_body)

        # Test accessing DynamicGroup detail view with a different content type, more specifically, TreeModel
        # https://github.com/nautobot/nautobot/issues/6806
        tree_model_dg = DynamicGroup.objects.create(name="DG 4", content_type=location_ct)
        # Add view permissions for the group's members:
        self.add_permissions(get_permission_for_model(tree_model_dg.content_type.model_class(), "view"))
        response = self.client.get(tree_model_dg.get_absolute_url())
        self.assertHttpStatus(response, 200)
        # Check that the "members" table on the Members tab includes all appropriate member objects
        members_url = reverse("extras:dynamicgroup_members", kwargs={"pk": tree_model_dg.pk})
        response = self.client.get(members_url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        for member in tree_model_dg.members:
            self.assertIn(str(member.pk), response_body)

    def test_get_object_with_constrained_permission(self):
        instance = self._get_queryset().first()
        # Add view permission for one of the group's members but not the others:
        member1, member2 = instance.members[:2]
        obj_perm = ObjectPermission(
            name="Members permission",
            constraints={"pk": member1.pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(instance.content_type)

        super().test_get_object_with_constrained_permission()

        # Check that the "members" table on the Members tab includes all permitted member objects
        members_url = reverse("extras:dynamicgroup_members", kwargs={"pk": instance.pk})
        response = self.client.get(members_url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn(str(member1.pk), response_body)
        self.assertNotIn(str(member2.pk), response_body)

    def test_get_object_dynamic_groups_anonymous(self):
        url = reverse("dcim:device_dynamicgroups", kwargs={"pk": Device.objects.first().pk})
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_get_object_dynamic_groups_without_permission(self):
        url = reverse("dcim:device_dynamicgroups", kwargs={"pk": Device.objects.first().pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_get_object_dynamic_groups_with_permission(self):
        url = reverse("dcim:device_dynamicgroups", kwargs={"pk": Device.objects.first().pk})
        self.add_permissions("dcim.view_device", "extras.view_dynamicgroup")
        response = self.client.get(url)
        self.assertBodyContains(response, "DG 1")
        self.assertBodyContains(response, "DG 2")
        self.assertBodyContains(response, "DG 3")

    def test_get_object_dynamic_groups_with_constrained_permission(self):
        obj_perm = ObjectPermission(
            name="View a device",
            constraints={"pk": Device.objects.first().pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Device))
        obj_perm_2 = ObjectPermission(
            name="View a Dynamic Group",
            constraints={"pk": self.dynamic_groups[0].pk},
            actions=["view"],
        )
        obj_perm_2.save()
        obj_perm_2.users.add(self.user)
        obj_perm_2.object_types.add(ContentType.objects.get_for_model(DynamicGroup))

        url = reverse("dcim:device_dynamicgroups", kwargs={"pk": Device.objects.first().pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("DG 1", response_body, msg=response_body)
        self.assertNotIn("DG 2", response_body, msg=response_body)
        self.assertNotIn("DG 3", response_body, msg=response_body)

        url = reverse("dcim:device_dynamicgroups", kwargs={"pk": Device.objects.last().pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 404)

    def test_edit_object_with_permission(self):
        instance = self._get_queryset().first()
        self.form_data["content_type"] = instance.content_type.pk  # Content-type is not editable after creation
        super().test_edit_object_with_permission()

    def test_edit_object_with_constrained_permission(self):
        instance = self._get_queryset().first()
        self.form_data["content_type"] = instance.content_type.pk  # Content-type is not editable after creation
        super().test_edit_object_with_constrained_permission()

    def test_edit_object_with_content_type_ipam_prefix(self):
        """Assert bug fix #6526: `Error when defining Dynamic Group of Prefixes using `present_in_vrf_id` filter`"""
        content_type = ContentType.objects.get_for_model(Prefix)
        instance = DynamicGroup.objects.create(name="DG Ipam|Prefix", content_type=content_type)
        vrf_instance = VRF.objects.first()
        data = self.form_data.copy()
        data.update(
            {
                "name": "DG Ipam|Prefix",
                "content_type": content_type.pk,
                "filter-present_in_vrf_id": vrf_instance.id,
                "tenant": None,
                "tags": [],
            }
        )
        self.add_permissions("extras.change_dynamicgroup")
        request = {
            "path": self._get_url("edit", instance),
            "data": post_data(data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        instance.refresh_from_db()
        self.assertEqual(instance.filter["present_in_vrf_id"], str(vrf_instance.id))

    def test_edit_object_with_content_type_dcim_interface(self):
        """Assert bug fix #8319: `Fixed the creation of Interface Dynamic Groups by 802.1Q Mode and Tagged/Untagged VLANs.`"""
        # Use unique VIDs so the filter round-trip doesn't collide with seeded VLANs in the full test suite.
        max_vid = max(VLAN.objects.values_list("vid", flat=True), default=0)
        vlan1 = VLAN.objects.create(name="VLAN 1", vid=max_vid + 1, status=Status.objects.first())
        vlan2 = VLAN.objects.create(name="VLAN 2", vid=max_vid + 2, status=Status.objects.first())
        # Create an interface with the specified filter values
        interface = Interface.objects.create(
            name="Test Interface",
            device=Device.objects.first(),
            type=InterfaceTypeChoices.TYPE_1GE_FIXED,
            mode=InterfaceModeChoices.MODE_TAGGED,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
            status=Status.objects.first(),
            untagged_vlan=vlan2,
        )
        interface.tagged_vlans.add(vlan1)
        interface.validated_save()
        # Create a dynamic group with the specified filter values
        content_type = ContentType.objects.get_for_model(Interface)
        instance = DynamicGroup.objects.create(name="DG DCIM|Interface", content_type=content_type)
        data = self.form_data.copy()
        data.update(
            {
                "name": "DG DCIM|Interface",
                "content_type": content_type.pk,
                "filter-mode": [InterfaceModeChoices.MODE_TAGGED],
                "filter-duplex": [InterfaceDuplexChoices.DUPLEX_FULL],
                "filter-tagged_vlans": [vlan1.pk],
                "filter-untagged_vlan": [vlan2.pk],
                "tenant": None,
                "tags": [],
            }
        )
        self.add_permissions("extras.change_dynamicgroup")
        request = {
            "path": self._get_url("edit", instance),
            "data": post_data(data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        instance.refresh_from_db()
        self.assertEqual(instance.filter["mode"], [InterfaceModeChoices.MODE_TAGGED])
        self.assertEqual(instance.filter["duplex"], [InterfaceDuplexChoices.DUPLEX_FULL])
        self.assertEqual(instance.filter["tagged_vlans"], [str(vlan1.pk)])
        self.assertEqual(instance.filter["untagged_vlan"], [str(vlan2.pk)])

        # Check that the members of the dynamic group are correctly calculated
        # We expect a queryset of Interface objects with the specified filter values
        filtered_qs = Interface.objects.filter(
            mode=InterfaceModeChoices.MODE_TAGGED,
            duplex=InterfaceDuplexChoices.DUPLEX_FULL,
            tagged_vlans=vlan1,
            untagged_vlan=vlan2,
        ).distinct()

        group_members = instance.update_cached_members()
        # The interface queryset and the group members should match
        self.assertQuerysetEqualAndNotEmpty(
            group_members,
            filtered_qs,
            msg=f"DynamicGroup members mismatch.\nExpected: {list(filtered_qs.values_list('pk', flat=True))}\nReturned: {list(group_members.values_list('pk', flat=True))}",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_saved_filter(self):
        """Test that editing a filter works using the edit view."""
        self.add_permissions("extras.add_dynamicgroup", "extras.change_dynamicgroup")

        # Create the object first.
        data = self.form_data.copy()
        request = {
            "path": self._get_url("add"),
            "data": post_data(data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)

        # Now update it.
        instance = self._get_queryset().get(name=data["name"])
        data["filter-serial"] = ["abc123"]
        request = {
            "path": self._get_url("edit", instance),
            "data": post_data(data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)

        instance.refresh_from_db()
        self.assertEqual(instance.filter, {"serial": data["filter-serial"]})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_filter_by_content_type(self):
        """
        Test that filtering by `content_type` in the UI succeeds.

        This is a regression test for https://github.com/nautobot/nautobot/issues/3612
        """
        path = self._get_url("list")
        response = self.client.get(path + "?content_type=dcim.device")
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_bulk_assign_successful(self):
        location_ct = ContentType.objects.get_for_model(Location)
        group_1 = DynamicGroup.objects.create(
            content_type=location_ct, name="Group 1", group_type=DynamicGroupTypeChoices.TYPE_STATIC
        )
        group_2 = DynamicGroup.objects.create(
            content_type=location_ct, name="Group 2", group_type=DynamicGroupTypeChoices.TYPE_STATIC
        )
        group_2.add_members(Location.objects.filter(name__startswith="Root"))

        self.add_permissions(
            "extras.add_staticgroupassociation", "extras.delete_staticgroupassociation", "extras.add_dynamicgroup"
        )

        url = reverse("extras:dynamicgroup_bulk_assign")
        request = {
            "path": url,
            "data": post_data(
                {
                    "content_type": location_ct.pk,
                    "pk": list(Location.objects.filter(parent__isnull=True).values_list("pk", flat=True)),
                    "create_and_assign_to_new_group_name": "Root Locations",
                    "add_to_groups": [group_1.pk],
                    "remove_from_groups": [group_2.pk],
                }
            ),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        new_group = DynamicGroup.objects.get(name="Root Locations")
        self.assertEqual(new_group.content_type, location_ct)
        self.assertEqual(new_group.group_type, DynamicGroupTypeChoices.TYPE_STATIC)
        self.assertQuerySetEqualAndNotEmpty(Location.objects.filter(parent__isnull=True), new_group.members)
        self.assertQuerySetEqualAndNotEmpty(Location.objects.filter(parent__isnull=True), group_1.members)
        self.assertQuerySetEqualAndNotEmpty(
            Location.objects.filter(name__startswith="Root").exclude(parent__isnull=True), group_2.members
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_bulk_assign_non_static_groups_forbidden(self):
        location_ct = ContentType.objects.get_for_model(Location)
        group_1 = DynamicGroup.objects.create(content_type=location_ct, name="Group 1")
        group_2 = DynamicGroup.objects.create(
            content_type=location_ct, name="Group 2", group_type=DynamicGroupTypeChoices.TYPE_DYNAMIC_SET
        )

        self.add_permissions(
            "extras.add_staticgroupassociation", "extras.delete_staticgroupassociation", "extras.add_dynamicgroup"
        )

        url = reverse("extras:dynamicgroup_bulk_assign")
        request = {
            "path": url,
            "data": post_data(
                {
                    "content_type": location_ct.pk,
                    "pk": list(Location.objects.filter(parent__isnull=True).distinct().values_list("pk", flat=True)),
                    "add_to_groups": [group_1.pk],
                },
            ),
        }
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        # TODO check for specific form validation error?

        del request["data"]["add_to_groups"]
        request["data"]["remove_from_groups"] = [group_2.pk]
        response = self.client.post(**request, follow=True)
        self.assertHttpStatus(response, 200)
        # TODO check for specific form validation error?

    def test_bulk_assign_all_only_assigns_objects_the_user_can_view(self):
        location_ct = ContentType.objects.get_for_model(Location)
        permitted_location = Location.objects.first()
        group = DynamicGroup.objects.create(
            content_type=location_ct, name="Bulk Assign All", group_type=DynamicGroupTypeChoices.TYPE_STATIC
        )
        self.add_permissions("extras.add_dynamicgroup", "extras.view_dynamicgroup", "extras.add_staticgroupassociation")
        self.add_permissions("dcim.view_location", constraints={"pk": str(permitted_location.pk)})

        data = post_data({"content_type": location_ct.pk, "add_to_groups": [group.pk], "_all": "true"})
        self.client.post(reverse("extras:dynamicgroup_bulk_assign"), data=data)
        self.assertQuerySetEqual(group.members, [permitted_location])

    # TODO: more negative tests for bulk assign - missing global permissions, `add` constraints on static group
    # associations and dynamic groups, invalid data, etc.


class ExportTemplateTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = ExportTemplate

    @classmethod
    def setUpTestData(cls):
        obj_type = ContentType.objects.get_for_model(Location)
        obj_type_1 = ContentType.objects.get_for_model(Interface)

        templates = (
            ExportTemplate(
                name="template-1",
                template_code="template-1 test1",
                content_type=obj_type,
            ),
            ExportTemplate(
                name="template-2",
                template_code="template-2 test2",
                content_type=obj_type,
            ),
            ExportTemplate(
                name="template-3",
                template_code="template-3 test3",
                content_type=obj_type,
            ),
        )

        for template in templates:
            template.save()

        cls.form_data = {
            "name": "template-4",
            "content_type": obj_type.pk,
            "template_code": "template-4 test4",
        }
        cls.bulk_edit_data = {
            "content_type": obj_type_1.pk,
            "description": "Updated template description",
            "mime_type": "application/json",
            "file_extension": "json",
        }


class ExternalIntegrationTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = ExternalIntegration
    bulk_edit_data = {"timeout": 10, "verify_ssl": True, "extra_config": '{"baz": "quux"}', "headers": '{"a": "b"}'}
    form_data = {
        "name": "Test External Integration",
        "remote_url": "https://example.com/test1/",
        "verify_ssl": False,
        "secrets_group": None,
        "timeout": 10,
        "extra_config": '{"foo": "bar"}',
        "http_method": WebhookHttpMethodChoices.METHOD_GET,
        "headers": '{"header": "fake header"}',
        "ca_file_path": "this/is/a/file/path",
    }


class GitRepositoryTestCase(
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    model = GitRepository
    slugify_function = staticmethod(slugify_dashes_to_underscores)
    expected_edit_form_buttons = [
        '<button type="submit" name="_dryrun_update" class="btn btn-warning"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Update & Dry Run</button>',
        '<button type="submit" name="_update" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Update & Sync</button>',
    ]
    expected_create_form_buttons = [
        '<button type="submit" name="_dryrun_create" class="btn btn-info"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create & Dry Run</button>',
        '<button type="submit" name="_create" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create & Sync</button>',
        '<button type="submit" name="_addanother" class="btn btn-primary"><span aria-hidden="true" class="mdi mdi-check me-4"></span><!---->Create and Add Another</button>',
    ]

    @classmethod
    def setUpTestData(cls):
        secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
        )

        # Create four GitRepository records
        repos = (
            GitRepository(name="Repo 1", slug="repo_1", remote_url="https://example.com/repo1.git"),
            GitRepository(name="Repo 2", slug="repo_2", remote_url="https://some-local-host/repo2.git"),
            GitRepository(name="Repo 3", slug="repo_3", remote_url="https://example.com/repo3.git"),
            GitRepository(name="Repo 4", remote_url="https://example.com/repo4.git", secrets_group=secrets_groups[0]),
        )
        for repo in repos:
            repo.validated_save()

        cls.form_data = {
            "name": "A new Git repository",
            "slug": "a_new_git_repository",
            "remote_url": "http://another-local-host/a_new_git_repository.git",
            "branch": "develop",
            "_token": "1234567890abcdef1234567890abcdef",
            "secrets_group": secrets_groups[1].pk,
            "provided_contents": [
                "extras.configcontext",
                "extras.job",
                "extras.exporttemplate",
            ],
        }

        cls.slug_source = "name"
        cls.slug_test_object = "Repo 4"

    def test_edit_object_with_permission(self):
        instance = self._get_queryset().first()
        form_data = self.form_data.copy()
        form_data["slug"] = instance.slug  # Slug is not editable
        self.form_data = form_data
        super().test_edit_object_with_permission()

    def test_edit_object_with_constrained_permission(self):
        instance = self._get_queryset().first()
        form_data = self.form_data.copy()
        form_data["slug"] = instance.slug  # Slug is not editable
        self.form_data = form_data
        super().test_edit_object_with_constrained_permission()

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_view_when_no_sync_job_result_exists(self):
        instance = self._get_queryset().first()
        response = self.client.get(reverse("extras:gitrepository_result", kwargs={"pk": instance.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result"], {})

    def test_post_sync_repo_anonymous(self):
        self.client.logout()
        url = reverse("extras:gitrepository_sync", kwargs={"pk": self._get_queryset().first().pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_post_sync_repo_without_permission(self):
        url = reverse("extras:gitrepository_sync", kwargs={"pk": self._get_queryset().first().pk})
        response = self.client.post(url)
        self.assertHttpStatus(response, [403, 404])

    # TODO: mock/stub out `enqueue_pull_git_repository_and_refresh_data` and test successful POST with permissions

    def test_post_dryrun_repo_anonymous(self):
        self.client.logout()
        url = reverse("extras:gitrepository_dryrun", kwargs={"pk": self._get_queryset().first().pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_post_dryrun_repo_without_permission(self):
        url = reverse("extras:gitrepository_dryrun", kwargs={"pk": self._get_queryset().first().pk})
        response = self.client.post(url)
        self.assertHttpStatus(response, [403, 404])

    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1)
    def test_git_repository_custom_actions(self, _):
        """GitRepository custom actions redirect instead of returning 403/404."""
        instance = self._get_queryset().first()
        for action_name, dry_run in [("dryrun", True), ("sync", False)]:
            with self.subTest(action=action_name):
                url = reverse(f"extras:gitrepository_{action_name}", kwargs={"pk": instance.pk})
                # Without permissions, should get 403
                response = self.client.post(url)
                self.assertHttpStatus(response, 403)

                # With permissions, should redirect to job result
                self.add_permissions("extras.change_gitrepository")
                self.add_permissions("extras.view_gitrepository")
                with mock.patch.object(GitRepository, "sync") as mock_sync:
                    job_result = JobResult.objects.create(name=f"git-repository-{action_name}", user=self.user)
                    mock_sync.return_value = job_result
                    response = self.client.post(url)
                    self.assertRedirects(
                        response,
                        reverse("extras:gitrepository_result", kwargs={"pk": instance.pk}),
                        fetch_redirect_response=False,
                    )
                    mock_sync.assert_called_once_with(user=self.user, dry_run=dry_run)
                self.remove_permissions("extras.change_gitrepository")
                self.remove_permissions("extras.view_gitrepository")

    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1)
    def test_git_repository_custom_actions_with_constrained_permission(self, _):
        """Sync/dry-run return 404 when the user's change permission doesn't cover the object."""
        instance1, instance2 = self._get_queryset().all()[:2]

        # Grant change permission constrained to instance2 only
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": instance2.pk},
            actions=["change"],
        )
        obj_perm.validated_save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        for action_name, dry_run in [("dryrun", True), ("sync", False)]:
            with self.subTest(action=action_name):
                with mock.patch.object(GitRepository, "sync") as mock_sync:
                    # Object outside the constraint: 404, and nothing enqueued
                    url = reverse(f"extras:gitrepository_{action_name}", kwargs={"pk": instance1.pk})
                    response = self.client.post(url)
                    self.assertHttpStatus(response, 404)
                    mock_sync.assert_not_called()

                    # Object inside the constraint: succeeds
                    mock_sync.return_value = JobResult.objects.create(
                        name=f"git-repository-{action_name}", user=self.user
                    )
                    url = reverse(f"extras:gitrepository_{action_name}", kwargs={"pk": instance2.pk})
                    response = self.client.post(url)
                    self.assertRedirects(
                        response,
                        reverse("extras:gitrepository_result", kwargs={"pk": instance2.pk}),
                        fetch_redirect_response=False,
                    )
                    mock_sync.assert_called_once_with(user=self.user, dry_run=dry_run)

    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=0)
    def test_git_repository_custom_actions_no_celery_worker(self, _):
        """Sync/dry-run redirect to the repository detail page with an error message if no worker is running."""
        self.add_permissions("extras.change_gitrepository")
        self.add_permissions("extras.view_gitrepository")
        instance = self._get_queryset().first()

        for action_name in ["dryrun", "sync"]:
            with self.subTest(action=action_name):
                with mock.patch.object(GitRepository, "sync") as mock_sync:
                    url = reverse(f"extras:gitrepository_{action_name}", kwargs={"pk": instance.pk})
                    response = self.client.post(url, follow=True)
                    self.assertHttpStatus(response, 200)
                    self.assertRedirects(response, instance.get_absolute_url())
                    # No job should have been enqueued
                    mock_sync.assert_not_called()
                    # An error message should have been queued for display
                    message = next(iter(response.context["messages"]))
                    self.assertEqual(str(message), "Unable to run job: Celery worker process not running.")

    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1)
    def test_git_repository_custom_actions_nonexistent_repo(self, _):
        """Sync/dry-run return 404 for a nonexistent repository."""
        self.add_permissions("extras.change_gitrepository")

        for action_name in ["dryrun", "sync"]:
            with self.subTest(action=action_name):
                with mock.patch.object(GitRepository, "sync") as mock_sync:
                    url = reverse(
                        f"extras:gitrepository_{action_name}",
                        kwargs={"pk": "11111111-1111-1111-1111-111111111111"},
                    )
                    response = self.client.post(url)
                    self.assertHttpStatus(response, 404)
                    mock_sync.assert_not_called()

    def test_check_and_call_git_repository_function_backwards_compat(self):
        """The deprecated `check_and_call_git_repository_function` helper still works for downstream callers."""
        instance = self._get_queryset().first()
        request = RequestFactory().post(reverse("extras:gitrepository_sync", kwargs={"pk": instance.pk}))
        request.user = self.user

        # Without permission -> 403, provided function not called
        mock_func = mock.Mock()
        with self.assertWarns(DeprecationWarning):
            response = views.check_and_call_git_repository_function(request, instance.pk, mock_func)
        self.assertEqual(response.status_code, 403)
        mock_func.assert_not_called()

        # With permission and an available worker -> provided function called with (repository, user), then redirect
        self.add_permissions("extras.change_gitrepository")
        # Re-fetch the user so the permission cache reflects the newly-added permission.
        request.user = User.objects.get(pk=self.user.pk)
        mock_func = mock.Mock()
        with mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1):
            with self.assertWarns(DeprecationWarning):
                response = views.check_and_call_git_repository_function(request, instance.pk, mock_func)
        self.assertEqual(response.status_code, 302)
        mock_func.assert_called_once_with(instance, request.user)


class MetadataTypeTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = MetadataType
    bulk_edit_data = {"description": "A new description"}

    def setUp(self):
        super().setUp()
        self.form_data = {
            "name": "New Metadata Type",
            "description": "A new type of metadata",
            "data_type": MetadataTypeDataTypeChoices.TYPE_DATETIME,
            "content_types": [
                ContentType.objects.get_for_model(Device).pk,
                ContentType.objects.get_for_model(ContactAssociation).pk,
            ],
            "choices-TOTAL_FORMS": "0",
            "choices-INITIAL_FORMS": "5",
            "choices-MIN_NUM_FORMS": "0",
            "choices-MAX_NUM_FORMS": "1000",
        }

    def get_deletable_object(self):
        return MetadataType.objects.create(name="Delete Me", data_type=MetadataTypeDataTypeChoices.TYPE_SELECT)

    def get_deletable_object_pks(self):
        mdts = [
            MetadataType.objects.create(name="SoR", data_type=MetadataTypeDataTypeChoices.TYPE_SELECT),
            MetadataType.objects.create(name="Colors", data_type=MetadataTypeDataTypeChoices.TYPE_MULTISELECT),
            MetadataType.objects.create(
                name="Location Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_SELECT
            ),
        ]
        return [mdt.pk for mdt in mdts]

    def test_edit_object_with_constrained_permission(self):
        # Can't change data_type once set
        self.form_data["data_type"] = self.model.objects.first().data_type
        return super().test_edit_object_with_constrained_permission()

    def test_edit_object_with_permission(self):
        # Can't change data_type once set
        self.form_data["data_type"] = self.model.objects.first().data_type
        return super().test_edit_object_with_permission()

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_value_widget_renders_text_input_for_text_metadata_type(self):
        """`value_widget` detail action returns a CharField-backed widget for TYPE_TEXT."""
        text_mdt = MetadataType.objects.create(
            name="Text MDT for value widget", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT
        )
        response = self.client.get(
            reverse("extras:metadatatype_value_widget", kwargs={"pk": text_mdt.pk}),
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        # TYPE_TEXT renders an <input type="text"> with the field name `value`.
        self.assertIn('name="value"', content)
        # Help text mentions the resolved metadata type's display name.
        self.assertIn(str(text_mdt), content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_value_widget_escapes_metadata_type_name_in_help_text(self):
        """Markup in the metadata type name is rendered as text in the value field help text."""
        mdt = MetadataType.objects.create(name="<em>Marked</em> MDT", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)
        response = self.client.get(
            reverse("extras:metadatatype_value_widget", kwargs={"pk": mdt.pk}),
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn("&lt;em&gt;Marked&lt;/em&gt; MDT", content)
        self.assertNotIn("<em>", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_value_widget_returns_empty_for_contact_team_metadata_type(self):
        """For CONTACT_TEAM types, `MetadataType.to_form_field` returns None, so the value
        widget endpoint renders an empty fragment (no input). HTMX swaps in nothing, removing
        any prior value input."""
        contact_team_mdt = MetadataType.objects.create(
            name="Contact/Team MDT for value widget", data_type=MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM
        )
        response = self.client.get(
            reverse("extras:metadatatype_value_widget", kwargs={"pk": contact_team_mdt.pk}),
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset).strip()
        self.assertNotIn('name="value"', content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_value_widget_returns_404_for_nonexistent_metadata_type(self):
        """As a detail action, an unknown metadata-type pk resolves via get_object() → 404."""
        response = self.client.get(
            reverse("extras:metadatatype_value_widget", kwargs={"pk": "00000000-0000-0000-0000-000000000000"}),
            headers={"HX-Request": "true"},
        )
        self.assertHttpStatus(response, 404)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_value_widget_without_permission(self):
        """A user lacking `extras.view_metadatatype` is denied the value-widget detail action."""
        mdt = MetadataType.objects.create(name="No-perm", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)
        url = reverse("extras:metadatatype_value_widget", kwargs={"pk": mdt.pk})
        self.assertHttpStatus(self.client.get(url, HTTP_HX_REQUEST="true"), 403, msg=url)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_value_widget_with_permission(self):
        """With `extras.view_metadatatype`, the value widget renders for the metadata type."""
        self.add_permissions("extras.view_metadatatype")
        mdt = MetadataType.objects.create(name="View-perm", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)
        url = reverse("extras:metadatatype_value_widget", kwargs={"pk": mdt.pk})
        self.assertBodyContains(self.client.get(url, HTTP_HX_REQUEST="true"), 'name="value"')

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_value_widget_with_constrained_permission(self):
        """A constrained view permission renders the permitted type's widget but 404s others."""
        permitted_mdt = MetadataType.objects.create(name="Permitted", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)
        other_mdt = MetadataType.objects.create(name="Forbidden", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT)

        obj_perm = ObjectPermission(
            name="Constrained metadata type view",
            constraints={"pk": permitted_mdt.pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(MetadataType))

        permitted_url = reverse("extras:metadatatype_value_widget", kwargs={"pk": permitted_mdt.pk})
        self.assertBodyContains(self.client.get(permitted_url, HTTP_HX_REQUEST="true"), 'name="value"')

        other_url = reverse("extras:metadatatype_value_widget", kwargs={"pk": other_mdt.pk})
        self.assertHttpStatus(self.client.get(other_url, HTTP_HX_REQUEST="true"), 404, msg=other_url)


class NoteTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
):
    model = Note

    @classmethod
    def setUpTestData(cls):
        content_type = ContentType.objects.get_for_model(Location)
        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        user = User.objects.first()

        # Notes Objects to test
        Note.objects.create(
            note="Location has been placed on maintenance.",
            user=user,
            assigned_object_type=content_type,
            assigned_object_id=cls.location.pk,
        )
        Note.objects.create(
            note="Location maintenance has ended.",
            user=user,
            assigned_object_type=content_type,
            assigned_object_id=cls.location.pk,
        )
        Note.objects.create(
            note="Location is under duress.",
            user=user,
            assigned_object_type=content_type,
            assigned_object_id=cls.location.pk,
        )

        cls.form_data = {
            "note": "This is Location note.",
            "assigned_object_type": content_type.pk,
            "assigned_object_id": cls.location.pk,
        }
        cls.expected_object_note = '<textarea name="object_note" cols="40" rows="10" class="form-control" aria-describedby="id_object_note_helptext" id="id_object_note"></textarea>'

    def test_note_on_bulk_update_perms(self):
        self.add_permissions("dcim.add_location", "extras.add_note")
        response = self.client.get(reverse("dcim:location_add"))
        self.assertContains(response, self.expected_object_note, html=True)

    def test_note_on_bulk_update_no_perms(self):
        self.add_permissions("dcim.add_location")
        response = self.client.get(reverse("dcim:location_add"))
        self.assertNotContains(response, self.expected_object_note, html=True)

    def test_note_on_create_edit_perms(self):
        self.add_permissions("dcim.change_location", "extras.add_note")
        response = self.client.post(reverse("dcim:location_bulk_edit"), data={"pk": self.location.pk})
        self.assertContains(response, self.expected_object_note, html=True)

    def test_note_on_create_edit_no_perms(self):
        self.add_permissions("dcim.change_location")
        response = self.client.post(reverse("dcim:location_bulk_edit"), data={"pk": self.location.pk})
        self.assertNotContains(response, self.expected_object_note, html=True)

    def test_object_notes_tab_lists_only_viewable_notes(self):
        permitted_note = Note.objects.get(note="Location has been placed on maintenance.")
        hidden_note = Note.objects.get(note="Location is under duress.")
        self.add_permissions("dcim.view_location")
        self.add_permissions("extras.view_note", constraints={"pk": str(permitted_note.pk)})

        response = self.client.get(reverse("dcim:location_notes", kwargs={"pk": self.location.pk}))
        self.assertBodyContains(response, permitted_note.note)
        self.assertNotContains(response, hidden_note.note)
        # The badge on the tab shows the number of notes that the user can view, not the total.
        self.assertContains(response, 'Notes<span class="badge bg-primary">1</span>')


class SavedViewTest(ModelViewTestCase):
    """
    Tests for Saved Views
    """

    model = SavedView

    def get_view_url_for_saved_view(self, saved_view=None, action="detail"):
        """
        Since saved view detail url redirects, we need to manually construct its detail url
        to test the content of its response.
        """
        url = ""

        if action == "detail" and saved_view:
            url = reverse(saved_view.view) + f"?saved_view={saved_view.pk}"
        elif action == "edit" and saved_view:
            url = saved_view.get_absolute_url() + "update-config/"
        elif action == "create":
            url = reverse("extras:savedview_add")

        return url

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_get_object_anonymous(self):
        # Make the request as an unauthenticated user
        self.client.logout()
        instance = self._get_queryset().first()
        response = self.client.get(instance.get_absolute_url(), follow=True)
        self.assertHttpStatus(response, 200)
        # This view should redirect to /login/?next={saved_view's absolute url}
        self.assertRedirects(response, f"/login/?next={instance.get_absolute_url()}")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_object_without_permission(self):
        instance = self._get_queryset().first()
        view = instance.view
        app_label = view.split(":")[0]
        model_name = view.split(":")[1].split("_")[0]
        # SavedView detail view should only require the model's view permission
        self.add_permissions(f"{app_label}.view_{model_name}")

        # Try GET with model-level permission
        response = self.client.get(instance.get_absolute_url(), follow=True)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_object_with_permission(self):
        instance = self._get_queryset().first()
        view = instance.view
        app_label = view.split(":")[0]
        model_name = view.split(":")[1].split("_")[0]
        # Add model-level permission
        self.add_permissions("extras.view_savedview")
        self.add_permissions(f"{app_label}.view_{model_name}")

        # Try GET with model-level permission
        # SavedView detail view should redirect to the View from which it is derived
        response = self.client.get(instance.get_absolute_url(), follow=True)
        self.assertBodyContains(response, escape(instance.name))

        query_strings = ["&table_changes_pending=true", "&per_page=1234", "&status=active", "&sort=name"]
        for string in query_strings:
            view_url = self.get_view_url_for_saved_view(instance) + string
            response = self.client.get(view_url)
            # Assert that the star sign is rendered on the page since there are unsaved changes
            self.assertBodyContains(response, '<i title="Pending changes not saved">')

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_object_with_constrained_permission(self):
        instance1, instance2 = self._get_queryset().all()[:2]

        # Add object-level permission
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": instance1.pk},
            actions=["view", "add", "change", "delete"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
        app_label = instance1.view.split(":")[0]
        model_name = instance1.view.split(":")[1].split("_")[0]
        self.add_permissions(f"{app_label}.view_{model_name}")

        # Try GET to permitted object
        self.assertHttpStatus(self.client.get(instance1.get_absolute_url()), 302)

        # Try GET to non-permitted object
        # Should be able to get to any SavedView instance as long as the user has "{app_label}.view_{model_name}" permission
        app_label = instance2.view.split(":")[0]
        model_name = instance2.view.split(":")[1].split("_")[0]
        self.add_permissions(f"{app_label}.view_{model_name}")
        self.assertHttpStatus(self.client.get(instance2.get_absolute_url()), 302)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_update_saved_view_as_different_user(self):
        instance = self._get_queryset().first()
        update_query_strings = ["per_page=12", "&status=active", "&name=new_name_filter", "&sort=name"]
        update_url = self.get_view_url_for_saved_view(instance, "edit") + "?" + "".join(update_query_strings)
        different_user = User.objects.create(username="User 1", is_active=True)
        # Try update the saved view with a different user from the owner of the saved view
        self.client.force_login(different_user)
        response = self.client.get(update_url, follow=True, headers={"HX-Request": "true"})
        self.assertBodyContains(
            response,
            f"You do not have the required permission to modify this Saved View owned by {instance.owner}",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_update_saved_view_as_owner(self):
        view_name = "dcim:location_list"
        instance = SavedView.objects.create(
            name="Location Saved View",
            owner=self.user,
            view=view_name,
            is_global_default=True,
        )

        update_query_strings = ["per_page=12", "&status=active", "&name=new_name_filter", "&sort=name"]
        update_url = self.get_view_url_for_saved_view(instance, "edit") + "?" + "".join(update_query_strings)
        # Try update the saved view with the same user as the owner of the saved view
        instance.owner.is_active = True
        instance.owner.save()
        self.client.force_login(instance.owner)
        response = self.client.get(update_url)
        self.assertHttpStatus(response, 302)
        instance.refresh_from_db()
        self.assertEqual(instance.config["pagination_count"], 12)
        self.assertEqual(instance.config["filter_params"]["status"], ["active"])
        self.assertEqual(instance.config["filter_params"]["name"], ["new_name_filter"])
        self.assertEqual(instance.config["sort_order"], ["name"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"], PAGINATE_COUNT=50)
    def test_create_saved_view_pagination_count_from_derived_view(self):
        """Without `per_page`, copy a valid `pagination_count` from the derived view, else use `PAGINATE_COUNT`."""
        view_name = "dcim:location_list"
        self.add_permissions("dcim.view_location")
        create_url = self.get_view_url_for_saved_view(action="create")
        # `sort`, a filter, and `table_changes_pending` keep the create view from reading other keys of the
        # derived view's `config`, so that only the `pagination_count` handling is exercised.
        base_params = "&status=active&sort=name&table_changes_pending=true"
        cases = [
            ("valid", {"pagination_count": 25}, 25),
            ("missing", {}, 50),
            ("malformed", {"pagination_count": {"a": 1}}, 50),
            ("non-dict config", [1, 2], 50),
        ]
        for label, derived_config, expected in cases:
            with self.subTest(label):
                # `objects.create()` skips `clean()`, simulating malformed data already in the database.
                derived = SavedView.objects.create(
                    owner=self.user, name=f"Derived {label}", view=view_name, config=derived_config
                )
                name = f"New from {label}"
                data = post_data({"name": name, "view": view_name, "params": f"saved_view={derived.pk}{base_params}"})
                self.assertHttpStatus(self.client.post(create_url, data), 302)
                self.assertEqual(SavedView.objects.get(name=name).config["pagination_count"], expected)

        with self.subTest("no derived view"):
            data = post_data({"name": "New without derived", "view": view_name, "params": base_params.lstrip("&")})
            self.assertHttpStatus(self.client.post(create_url, data), 302)
            self.assertEqual(SavedView.objects.get(name="New without derived").config["pagination_count"], 50)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_delete_saved_view_as_different_user(self):
        instance = self._get_queryset().first()
        instance.config = {
            "filter_params": {
                "location_type": ["Campus", "Building", "Floor", "Elevator"],
                "tenant": ["Krause, Welch and Fuentes"],
            },
            "table_config": {"LocationTable": {"columns": ["name", "status", "location_type", "tags"]}},
        }
        instance.validated_save()
        delete_url = reverse("extras:savedview_delete", kwargs={"pk": instance.pk})
        different_user = User.objects.create(username="User 2", is_active=True)
        # Try delete the saved view with a different user from the owner of the saved view
        self.client.force_login(different_user)
        response = self.client.post(delete_url, follow=True, headers={"HX-Request": "true"})
        self.assertBodyContains(
            response,
            f"You do not have the required permission to delete this Saved View owned by {instance.owner}",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_delete_saved_view_as_owner(self):
        instance = self._get_queryset().first()
        instance.config = {
            "filter_params": {
                "location_type": ["Campus", "Building", "Floor", "Elevator"],
                "tenant": ["Krause, Welch and Fuentes"],
            },
            "table_config": {"LocationTable": {"columns": ["name", "status", "location_type", "tags"]}},
        }
        instance.validated_save()
        delete_url = reverse("extras:savedview_delete", kwargs={"pk": instance.pk})
        # Delete functionality should work even without "extras.delete_savedview" permissions
        # if the saved view belongs to the user.
        instance.owner.is_active = True
        instance.owner.save()
        self.client.force_login(instance.owner)
        response = self.client.post(delete_url, follow=True)
        self.assertBodyContains(response, "Are you sure you want to delete saved view")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_saved_view(self):
        instance = self._get_queryset().first()
        # User should be able to create saved view with only "{app_label}.view_{model_name}" permission
        # self.add_permissions("extras.add_savedview")
        view = instance.view
        app_label = view.split(":")[0]
        model_name = view.split(":")[1].split("_")[0]
        self.add_permissions(f"{app_label}.view_{model_name}")
        create_query_strings = [
            f"saved_view={instance.pk}",
            "&per_page=12",
            "&status=active",
            "&name=new_name_filter",
            "&sort=name",
        ]
        create_url = self.get_view_url_for_saved_view(instance, "create")
        request = {
            "path": create_url,
            "data": post_data(
                {"name": "New Test View", "view": f"{instance.view}", "params": "".join(create_query_strings)}
            ),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        instance = SavedView.objects.get(name="New Test View")
        self.assertEqual(instance.config["pagination_count"], 12)
        self.assertEqual(instance.config["filter_params"]["status"], ["active"])
        self.assertEqual(instance.config["filter_params"]["name"], ["new_name_filter"])
        self.assertEqual(instance.config["sort_order"], ["name"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_is_global_default(self):
        view_name = "dcim:location_list"
        SavedView.objects.create(
            name="Global Location Default View",
            owner=self.user,
            view=view_name,
            is_global_default=True,
        )
        response = self.client.get(reverse(view_name), follow=True)
        # Assert that Location List View got redirected to Saved View set as global default
        self.assertBodyContains(
            response,
            '<span aria-hidden="true" class="mdi mdi-check"></span>Global Location Default View<span class="mdi mdi-earth ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Global default" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
            html=True,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_user_default(self):
        view_name = "dcim:location_list"
        sv = SavedView.objects.create(
            name="User Location Default View",
            owner=self.user,
            view=view_name,
            is_global_default=True,
        )
        UserSavedViewAssociation.objects.create(user=self.user, saved_view=sv, view_name=sv.view)
        response = self.client.get(reverse(view_name), follow=True)
        # Assert that Location List View got redirected to Saved View set as user default
        self.assertBodyContains(
            response,
            '<span aria-hidden="true" class="mdi mdi-check"></span>User Location Default View<span class="mdi mdi-star ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Your default" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
            html=True,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_user_default_precedes_global_default(self):
        view_name = "dcim:location_list"
        SavedView.objects.create(
            name="Global Location Default View",
            owner=self.user,
            view=view_name,
            is_global_default=True,
        )
        sv = SavedView.objects.create(
            name="User Location Default View",
            owner=self.user,
            view=view_name,
        )
        UserSavedViewAssociation.objects.create(user=self.user, saved_view=sv, view_name=sv.view)
        response = self.client.get(reverse(view_name), follow=True)
        # Assert that Location List View got redirected to Saved View set as user default
        self.assertBodyContains(
            response,
            '<span aria-hidden="true" class="mdi mdi-check"></span>User Location Default View<span class="mdi mdi-star ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Your default" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
            html=True,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_filtered_view_precedes_global_default(self):
        view_name = "dcim:location_list"
        # Global saved view that will show Floor type locations only.
        SavedView.objects.create(
            name="Global Location Default View",
            owner=self.user,
            view=view_name,
            is_global_default=True,
            config={
                "filter_params": {
                    "location_type": ["Floor"],
                }
            },
        )
        response = self.client.get(reverse(view_name) + "?location_type=Campus", follow=True)
        # Assert that the user is not redirected to the global default view
        # But instead redirected to the filtered view
        self.assertNotIn(
            '<span aria-hidden="true" class="mdi mdi-check"></span>Global Location Default View<span class="mdi mdi-earth ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Global default" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
            extract_page_body(response.content.decode(response.charset)),
        )

        # Floor type locations (Floor-<number>) should not be visible in the response
        self.assertNotIn(
            "Floor-",
            extract_page_body(response.content.decode(response.charset)),
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_filtered_view_precedes_user_default(self):
        view_name = "dcim:location_list"
        # User saved view that will show Floor type locations only.
        sv = SavedView.objects.create(
            name="User Location Default View",
            owner=self.user,
            view=view_name,
            config={
                "filter_params": {
                    "location_type": ["Floor"],
                }
            },
        )
        UserSavedViewAssociation.objects.create(user=self.user, saved_view=sv, view_name=sv.view)
        response = self.client.get(reverse(view_name) + "?location_type=Campus", follow=True)
        # Assert that the user is not redirected to the user default view
        # But instead redirected to the filtered view
        self.assertNotIn(
            '<span aria-hidden="true" class="mdi mdi-check"></span>User Location Default View<span class="mdi mdi-star ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Your default" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
            extract_page_body(response.content.decode(response.charset)),
        )
        # Floor type locations (Floor-<number>) should not be visible in the response
        self.assertNotIn(
            "Floor-",
            extract_page_body(response.content.decode(response.charset)),
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_is_shared(self):
        view_name = "dcim:location_list"
        new_user = User.objects.create(username="Different User", is_active=True)
        sv_shared = SavedView.objects.create(
            name="Shared Location Saved View",
            owner=new_user,
            view=view_name,
        )
        sv_not_shared = SavedView.objects.create(
            name="Private Location Saved View",
            owner=new_user,
            view=view_name,
            is_shared=False,
        )
        app_label = view_name.split(":")[0]
        model_name = view_name.split(":")[1].split("_")[0]
        self.add_permissions(f"{app_label}.view_{model_name}")
        response = self.client.get(reverse(view_name), follow=True)
        # Assert that Location List View got redirected to Saved View set as user default
        self.assertHttpStatus(response, 200)
        response_body = extract_page_body(response.content.decode(response.charset))
        self.assertIn(str(sv_shared.pk), response_body, msg=response_body)
        self.assertNotIn(str(sv_not_shared.pk), response_body, msg=response_body)

    @tag("example_app")
    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_saved_views_contain_boolean_filter_params(self):
        """
        Test the entire Save View workflow from creating a Saved View to rendering the View with boolean filter parameters.
        """
        with self.subTest("Create job Saved View with boolean filter parameters"):
            view_name = "extras:job_list"
            app_label = view_name.split(":")[0]
            model_name = view_name.split(":")[1].split("_")[0]
            self.add_permissions(f"{app_label}.view_{model_name}")
            create_query_strings = [
                "&hidden=True",
            ]
            create_url = self.get_view_url_for_saved_view(action="create")
            sv_name = "Hidden Jobs"
            request = {
                "path": create_url,
                "data": post_data({"name": sv_name, "view": f"{view_name}", "params": "".join(create_query_strings)}),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            instance = SavedView.objects.get(name=sv_name)
            hidden_job = Job.objects.get(name="Example hidden job")
            hidden_job.description = "I should not show in the UI!"
            hidden_job.save()
            self.assertEqual(instance.config["filter_params"]["hidden"], "True")
            # Assert that Job List View rendered with the boolean filter parameter without error
            response = self.client.get(
                reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True, headers={"HX-Request": "true"}
            )
            self.assertHttpStatus(response, 200)
            response_body = extract_page_body(response.content.decode(response.charset))
            self.assertIn(str(instance.pk), response_body, msg=response_body)
            # This is the description
            self.assertBodyContains(response, "I should not show in the UI!", html=True)

            response = self.client.get(reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True)
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(
                response, f'<span aria-hidden="true" class="mdi mdi-check"></span>{sv_name}', html=True
            )

        with self.subTest("Create device Saved View with boolean filter parameters"):
            view_name = "dcim:device_list"
            app_label = view_name.split(":")[0]
            model_name = view_name.split(":")[1].split("_")[0]
            self.add_permissions(f"{app_label}.view_{model_name}")
            create_query_strings = [
                "&per_page=12",
                "&has_primary_ip=True",
                "&sort=name",
            ]
            create_url = self.get_view_url_for_saved_view(action="create")
            sv_name = "Devices with primary ips"
            request = {
                "path": create_url,
                "data": post_data({"name": sv_name, "view": f"{view_name}", "params": "".join(create_query_strings)}),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            instance = SavedView.objects.get(name=sv_name)
            self.assertEqual(instance.config["pagination_count"], 12)
            self.assertEqual(instance.config["filter_params"]["has_primary_ip"], "True")
            self.assertEqual(instance.config["sort_order"], ["name"])
            response = self.client.get(
                reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True, headers={"HX-Request": "true"}
            )
            # Assert that Job List View rendered with the boolean filter parameter without error
            self.assertHttpStatus(response, 200)
            response_body = extract_page_body(response.content.decode(response.charset))
            self.assertIn(str(instance.pk), response_body, msg=response_body)
            response = self.client.get(reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True)
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(
                response, f'<span aria-hidden="true" class="mdi mdi-check"></span>{sv_name}', html=True
            )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_update_saved_view_contain_boolean_filter_params(self):
        with self.subTest("Update job Saved View with boolean filter parameters"):
            view_name = "extras:job_list"
            sv_name = "Non-hidden jobs"
            instance = SavedView.objects.create(
                name=sv_name,
                owner=self.user,
                view=view_name,
            )
            update_query_strings = ["hidden=False"]
            update_url = self.get_view_url_for_saved_view(instance, "edit") + "?" + "".join(update_query_strings)
            # Try update the saved view with the same user as the owner of the saved view
            instance.owner.is_active = True
            instance.owner.save()
            self.client.force_login(instance.owner)
            response = self.client.get(update_url)
            self.assertHttpStatus(response, 302)
            instance.refresh_from_db()
            self.assertEqual(instance.config["filter_params"]["hidden"], "False")
            response = self.client.get(
                reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True, headers={"HX-Request": "true"}
            )
            # Assert that Job List View rendered with the boolean filter parameter without error
            self.assertHttpStatus(response, 200)
            response_body = extract_page_body(response.content.decode(response.charset))
            self.assertNotIn("Example hidden job", response_body, msg=response_body)
            response = self.client.get(reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True)
            self.assertBodyContains(
                response,
                f'<span aria-hidden="true" class="mdi mdi-check"></span>{sv_name}<span class="mdi mdi-account-group ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Shared" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
                html=True,
            )

        with self.subTest("Update device Saved View with boolean filter parameters"):
            view_name = "dcim:device_list"
            sv_name = "Devices with no primary ips"
            instance = SavedView.objects.create(
                name=sv_name,
                owner=self.user,
                view=view_name,
            )
            update_query_strings = ["has_primary_ip=False"]
            update_url = self.get_view_url_for_saved_view(instance, "edit") + "?" + "".join(update_query_strings)
            # Try update the saved view with the same user as the owner of the saved view
            instance.owner.is_active = True
            instance.owner.save()
            self.client.force_login(instance.owner)
            response = self.client.get(update_url)
            self.assertHttpStatus(response, 302)
            instance.refresh_from_db()
            self.assertEqual(instance.config["filter_params"]["has_primary_ip"], "False")
            response = self.client.get(reverse(view_name) + "?saved_view=" + str(instance.pk), follow=True)
            # Assert that Job List View rendered with the boolean filter parameter without error
            self.assertHttpStatus(response, 200)
            self.assertBodyContains(
                response,
                f'<span aria-hidden="true" class="mdi mdi-check"></span>{sv_name}<span class="mdi mdi-account-group ms-auto" aria-hidden="true" data-bs-toggle="tooltip" data-bs-title="Shared" data-bs-fallback-placements="[&quot;top&quot;]"></span>',
                html=True,
            )

    #
    # Saved View edit form (extras:savedview_edit), as distinct from the update-config action tested above.
    #

    def get_edit_form_url(self, saved_view):
        return reverse("extras:savedview_edit", kwargs={"pk": saved_view.pk})

    def _other_user_saved_view(self, **kwargs):
        other_user = User.objects.create(username=f"savedview-owner-{uuid.uuid4()}", is_active=True)
        kwargs.setdefault("name", "Other User Saved View")
        kwargs.setdefault("view", "dcim:location_list")
        return SavedView.objects.create(owner=other_user, **kwargs)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_form_other_users_saved_view_as_different_user(self):
        instance = self._other_user_saved_view(is_shared=False)
        different_user = User.objects.create(username="Edit Form User 1", is_active=True)
        self.client.force_login(different_user)
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": "hacked", "is_shared": True, "is_global_default": True}),
            follow=True,
            headers={"HX-Request": "true"},
        )
        self.assertBodyContains(
            response,
            f"You do not have the required permission to modify this Saved View owned by {instance.owner}",
        )
        instance.refresh_from_db()
        self.assertEqual(instance.name, "Other User Saved View")
        self.assertFalse(instance.is_shared)
        self.assertFalse(instance.is_global_default)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_form_get_other_users_saved_view(self):
        """The edit form should not even be rendered for a user who is not permitted to submit it."""
        instance = self._other_user_saved_view(is_shared=False)
        different_user = User.objects.create(username="Edit Form User 2", is_active=True)
        self.client.force_login(different_user)
        response = self.client.get(self.get_edit_form_url(instance), follow=True, headers={"HX-Request": "true"})
        self.assertBodyContains(
            response,
            f"You do not have the required permission to modify this Saved View owned by {instance.owner}",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_form_other_users_saved_view_with_change_permission(self):
        """extras.change_savedview still permits moderating other users' saved views in the UI."""
        instance = self._other_user_saved_view(is_shared=True)
        self.add_permissions("extras.change_savedview")
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": "Moderated Name", "is_shared": True}),
        )
        self.assertHttpStatus(response, 302)
        instance.refresh_from_db()
        self.assertEqual(instance.name, "Moderated Name")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_moderating_other_users_saved_views_honors_permission_constraints(self):
        permitted_view = self._other_user_saved_view(name="Permitted Saved View", is_shared=True)
        forbidden_view = self._other_user_saved_view(
            name="Forbidden Saved View", view="ipam:prefix_list", is_shared=True
        )
        self.add_permissions(
            "extras.change_savedview", "extras.delete_savedview", constraints={"view": "dcim:location_list"}
        )

        for saved_view, permitted in ((forbidden_view, False), (permitted_view, True)):
            with self.subTest(saved_view=saved_view.name):
                new_name = f"{saved_view.name} Renamed"
                self.client.post(
                    self.get_edit_form_url(saved_view), data=post_data({"name": new_name, "is_shared": True})
                )
                self.client.get(
                    reverse("extras:savedview_update_config", kwargs={"pk": saved_view.pk}), {"per_page": 12}
                )
                saved_view.refresh_from_db()
                self.assertEqual(saved_view.name == new_name, permitted)
                self.assertEqual(saved_view.config.get("pagination_count") == 12, permitted)

                self.client.post(reverse("extras:savedview_delete", kwargs={"pk": saved_view.pk}), {"confirm": True})
                self.assertEqual(SavedView.objects.filter(pk=saved_view.pk).exists(), not permitted)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_set_global_default_as_owner_without_change_permission(self):
        instance = SavedView.objects.create(owner=self.user, name="My Own View", view="dcim:location_list")
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": instance.name, "is_shared": True, "is_global_default": True}),
            follow=True,
            headers={"HX-Request": "true"},
        )
        self.assertBodyContains(
            response, "You do not have the required permission to change the global default Saved View."
        )
        instance.refresh_from_db()
        self.assertFalse(instance.is_global_default)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_set_global_default_as_owner_with_change_permission(self):
        instance = SavedView.objects.create(owner=self.user, name="My Own View", view="dcim:location_list")
        self.add_permissions("extras.change_savedview")
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": instance.name, "is_global_default": True}),
        )
        self.assertHttpStatus(response, 302)
        instance.refresh_from_db()
        self.assertTrue(instance.is_global_default)
        self.assertTrue(instance.is_shared)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_set_global_default_requires_change_permission_on_the_current_default(self):
        current_default = SavedView.objects.create(
            owner=User.objects.create(username="Default owner"),
            name="Admin default",
            view="dcim:location_list",
            is_global_default=True,
        )
        instance = SavedView.objects.create(owner=self.user, name="My Own View", view="dcim:location_list")
        self.add_permissions("extras.change_savedview", constraints={"owner": "$user"})
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": instance.name, "is_global_default": True}),
            follow=True,
            headers={"HX-Request": "true"},
        )
        instance.refresh_from_db()
        self.assertFalse(instance.is_global_default)
        current_default.refresh_from_db()
        self.assertTrue(current_default.is_global_default)
        self.assertBodyContains(
            response, "You do not have permission to change the current global default Saved View for this view."
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_rename_own_global_default_view_without_change_permission(self):
        """An unchanged is_global_default must not trip the permission gate."""
        instance = SavedView.objects.create(
            owner=self.user, name="My Global Default", view="dcim:location_list", is_global_default=True
        )
        response = self.client.post(
            self.get_edit_form_url(instance),
            data=post_data({"name": "My Renamed Global Default", "is_shared": True, "is_global_default": True}),
        )
        self.assertHttpStatus(response, 302)
        instance.refresh_from_db()
        self.assertEqual(instance.name, "My Renamed Global Default")
        self.assertTrue(instance.is_global_default)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_list_view_with_other_users_private_saved_view_param(self):
        """
        A `?saved_view=<uuid>` link applies regardless of ownership or `is_shared`.

        This is a known side effect of the parameter rather than a designed sharing mechanism; it is not a
        documented feature. If it is ever closed, this test should be updated deliberately.
        """
        # Create our own Locations and filter down to one of them, rather than asserting against ambient test
        # data whose volume and pagination make presence on the first page of results unpredictable.
        location_status = Status.objects.get_for_model(Location).first()
        if location_status is None:
            location_status = Status.objects.create(name="Saved View Link Status")
            location_status.content_types.add(ContentType.objects.get_for_model(Location))
        location_type = LocationType.objects.create(name="Saved View Link Location Type")
        included = Location.objects.create(
            name="Saved View Link Location Included", location_type=location_type, status=location_status
        )
        excluded = Location.objects.create(
            name="Saved View Link Location Excluded", location_type=location_type, status=location_status
        )
        instance = self._other_user_saved_view(is_shared=False, config={"filter_params": {"name": [included.name]}})
        different_user = User.objects.create(username="Saved View Link User", is_active=True)
        self.client.force_login(different_user)
        response = self.client.get(reverse("dcim:location_list") + f"?saved_view={instance.pk}", follow=True)
        # The saved view's filter params were applied, narrowing the list to the single matching Location.
        self.assertBodyContains(response, included.name)
        self.assertNotIn(excluded.name, extract_page_body(response.content.decode(response.charset)))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_list_view_with_invalid_saved_view_param(self):
        for saved_view_param in [str(uuid.uuid4()), "not-a-uuid"]:
            with self.subTest(saved_view=saved_view_param):
                response = self.client.get(
                    reverse("dcim:location_list") + f"?saved_view={saved_view_param}", follow=True
                )
                self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_unknown_saved_view_returns_404(self):
        """Every Saved View action that looks up its object by pk should 404 rather than error on an unknown pk."""
        unknown_pk = uuid.uuid4()
        for url_name in [
            "extras:savedview_edit",
            "extras:savedview_delete",
            "extras:savedview_set_default",
            "extras:savedview_update_config",
        ]:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name, kwargs={"pk": unknown_pk}))
                self.assertHttpStatus(response, 404)


# Not a full-fledged PrimaryObjectViewTestCase as there's no BulkEditView for Secrets
class SecretTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = Secret

    @classmethod
    def setUpTestData(cls):
        secrets = (
            Secret(
                name="View Test 1",
                provider="environment-variable",
                parameters={"variable": "VIEW_TEST_1"},
                tags=[t.pk for t in Tag.objects.get_for_model(Secret)],
            ),
            Secret(
                name="View Test 2",
                provider="environment-variable",
                parameters={"variable": "VIEW_TEST_2"},
            ),
            Secret(
                name="View Test 3",
                provider="environment-variable",
                parameters={"variable": "VIEW_TEST_3"},
            ),
        )

        for secret in secrets:
            secret.validated_save()

        cls.form_data = {
            "name": "View Test 4",
            "provider": "environment-variable",
            "parameters": '{"variable": "VIEW_TEST_4"}',
        }


class SecretsGroupTestCase(
    ViewTestCases.OrganizationalObjectViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = SecretsGroup
    custom_test_permissions = [
        "extras.view_secret",
        "extras.add_secretsgroup",
        "extras.view_secretsgroup",
        "extras.add_secretsgroupassociation",
        "extras.change_secretsgroupassociation",
    ]

    @classmethod
    def setUpTestData(cls):
        secrets_groups = (
            SecretsGroup.objects.create(name="Group 1", description="First Group"),
            SecretsGroup.objects.create(name="Group 2"),
            SecretsGroup.objects.create(name="Group 3"),
        )

        secrets = (
            Secret.objects.create(name="secret 1", provider="text-file", parameters={"path": "/tmp"}),  # ruff: ignore[hardcoded-temp-file]  # false positive
            Secret.objects.create(name="secret 2", provider="text-file", parameters={"path": "/tmp"}),  # ruff: ignore[hardcoded-temp-file]  # false positive
            Secret.objects.create(name="secret 3", provider="text-file", parameters={"path": "/tmp"}),  # ruff: ignore[hardcoded-temp-file]  # false positive
        )

        SecretsGroupAssociation.objects.create(
            secrets_group=secrets_groups[0],
            secret=secrets[0],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
        )
        SecretsGroupAssociation.objects.create(
            secrets_group=secrets_groups[0],
            secret=secrets[1],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        )
        SecretsGroupAssociation.objects.create(
            secrets_group=secrets_groups[1],
            secret=secrets[1],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        )

        cls.form_data = {
            "name": "Group 4",
            "description": "Some description",
            # Management form fields required for the dynamic Secret formset
            "secrets_group_associations-TOTAL_FORMS": "0",
            "secrets_group_associations-INITIAL_FORMS": "1",
            "secrets_group_associations-MIN_NUM_FORMS": "0",
            "secrets_group_associations-MAX_NUM_FORMS": "1000",
        }
        cls.bulk_edit_data = {
            "description": "This is a very detailed new description",
        }

    def test_create_group_with_valid_secret_association(self):
        """Test that a SecretsGroup with a valid Secret association saves correctly via the formset."""
        self.add_permissions(*self.custom_test_permissions)
        # Create a secret to associate
        secret = Secret.objects.create(
            name="AWS_Secret",
            provider="text-file",
            parameters={"path": "/tmp"},  # ruff: ignore[hardcoded-temp-file]  # false positive
        )

        form_data = {
            "name": "test",
            "description": "test bulk edits",
            "secrets_group_associations-TOTAL_FORMS": "1",
            "secrets_group_associations-INITIAL_FORMS": "0",
            "secrets_group_associations-MIN_NUM_FORMS": "0",
            "secrets_group_associations-MAX_NUM_FORMS": "1000",
            "secrets_group_associations-0-secret": secret.pk,
            "secrets_group_associations-0-access_type": SecretsGroupAccessTypeChoices.TYPE_HTTP,
            "secrets_group_associations-0-secret_type": SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        }

        # Submit the form to the "add SecretsGroup" view
        response = self.client.post(reverse("extras:secretsgroup_add"), data=form_data, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(SecretsGroup.objects.filter(name="test").exists())

        # Checks that the association was created correctly
        group = SecretsGroup.objects.get(name="test")
        self.assertEqual(group.secrets_group_associations.count(), 1)

        association = group.secrets_group_associations.first()
        self.assertEqual(association.secret, secret)
        self.assertEqual(association.access_type, SecretsGroupAccessTypeChoices.TYPE_HTTP)
        self.assertEqual(association.secret_type, SecretsGroupSecretTypeChoices.TYPE_PASSWORD)

    def test_create_group_with_invalid_secret_association(self):
        """Test that invalid Secret association formset raises validation error and does not save."""
        self.add_permissions(*self.custom_test_permissions)
        url = reverse("extras:secretsgroup_add")

        form_data = {
            "name": "Invalid Secrets Group",
            "description": "Missing required fields",
            "secrets_group_associations-TOTAL_FORMS": "1",
            "secrets_group_associations-INITIAL_FORMS": "0",
            "secrets_group_associations-MIN_NUM_FORMS": "0",
            "secrets_group_associations-MAX_NUM_FORMS": "1000",
            "secrets_group_associations-0-secret": "",  # invalid
            "secrets_group_associations-0-access_type": SecretsGroupAccessTypeChoices.TYPE_HTTP,
            "secrets_group_associations-0-secret_type": "",  # invalid
        }

        response = self.client.post(url, data=form_data)

        self.assertEqual(response.status_code, 200)

        # Checks that no new SecretsGroup was created
        self.assertFalse(SecretsGroup.objects.filter(name="Invalid Secrets Group").exists())

        # Checks that formset errors are raised in the context
        self.assertFormSetError(
            response.context["secrets"], form_index=0, field="secret", errors=["This field is required."]
        )

    def test_create_group_with_deleted_secret_fails_cleanly(self):
        """
        Creating a SecretsGroup with a deleted Secret should fail with a formset error.
        """
        self.add_permissions(*self.custom_test_permissions)

        secret = Secret.objects.create(name="TempSecret", provider="text-file", parameters={"path": "/tmp"})  # ruff: ignore[hardcoded-temp-file]  # false positive
        secret_pk = secret.pk
        secret.delete()

        form_data = {
            "name": "Test Group",
            "description": "This should not be created",
            "secrets_group_associations-TOTAL_FORMS": "1",
            "secrets_group_associations-INITIAL_FORMS": "0",
            "secrets_group_associations-MIN_NUM_FORMS": "0",
            "secrets_group_associations-MAX_NUM_FORMS": "1000",
            "secrets_group_associations-0-secret": secret_pk,
            "secrets_group_associations-0-access_type": SecretsGroupAccessTypeChoices.TYPE_HTTP,
            "secrets_group_associations-0-secret_type": SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        }

        response = self.client.post(reverse("extras:secretsgroup_add"), data=form_data)
        self.assertEqual(response.status_code, 200)

        self.assertFormSetError(
            response.context["secrets"],
            form_index=0,
            field="secret",
            errors=["Select a valid choice. That choice is not one of the available choices."],
        )
        self.assertFalse(SecretsGroup.objects.filter(name="Test Group").exists())


class GraphQLQueriesTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    model = GraphQLQuery

    @classmethod
    def setUpTestData(cls):
        graphqlqueries = (
            GraphQLQuery(
                name="graphql-query-1",
                query="{ query: locations {name} }",
            ),
            GraphQLQuery(
                name="graphql-query-2",
                query='{ devices(role: "edge") { id, name, device_role { name } } }',
            ),
            GraphQLQuery(
                name="graphql-query-3",
                query=BIG_GRAPHQL_DEVICE_QUERY,
            ),
            GraphQLQuery(
                name="Graphql Query 5",
                query='{ devices(role: "edge") { id, name, device_role { name } } }',
            ),
        )

        for query in graphqlqueries:
            query.full_clean()
            query.save()

        cls.form_data = {
            "name": "graphql-query-4",
            "query": "{query: locations {name}}",
        }


#
# Jobs, Scheduling, and Approvals
#


class ScheduledJobTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = ScheduledJob

    @classmethod
    def setUpTestData(cls):
        user = User.objects.create(username="user1", is_active=True)
        ScheduledJob.objects.create(
            name="test1",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=user,
            start_time=timezone.now(),
        )
        ScheduledJob.objects.create(
            name="test2",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_DAILY,
            user=user,
            start_time=timezone.now(),
        )
        ScheduledJob.objects.create(
            name="test3",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_CUSTOM,
            user=user,
            start_time=timezone.now(),
            crontab="15 10 * * *",
        )

    def test_non_valid_crontab_syntax(self):
        self.add_permissions("extras.view_scheduledjob")

        def scheduled_job_factory(name, crontab):
            ScheduledJob.objects.create(
                enabled=True,
                name=name,
                task="pass_job.TestPassJob",
                interval=JobExecutionType.TYPE_CUSTOM,
                user=self.user,
                start_time=timezone.now(),
                crontab=crontab,
            )

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test5", None)

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test6", "")

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test7", "not_enough_values_to_unpack")

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test8", "one too many values to unpack")

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test9", "-1 * * * *")

        with self.assertRaises(ValidationError):
            scheduled_job_factory("test10", "invalid literal * * *")

    def test_valid_crontab_syntax(self):
        self.add_permissions("extras.view_scheduledjob")

        ScheduledJob.objects.create(
            enabled=True,
            name="test11",
            task="pass_job.TestPassJob",
            interval=JobExecutionType.TYPE_CUSTOM,
            user=self.user,
            start_time=timezone.now(),
            crontab="*/15 9,17 3 * 1-5",
        )

        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        self.assertIn("test11", extract_page_body(response.content.decode(response.charset)))

    def _make_scheduled_job(self, name, **kwargs):
        defaults = {
            "task": "pass_job.TestPassJob",
            "interval": JobExecutionType.TYPE_DAILY,
            "user": self.user,
            "start_time": timezone.now(),
            "job_model": Job.objects.get(name="TestPassJob"),
        }
        defaults.update(kwargs)
        return ScheduledJob.objects.create(name=name, **defaults)

    def test_detail_view_shows_banner_when_user_is_null(self):
        self.add_permissions("extras.view_scheduledjob")
        sj = self._make_scheduled_job("banner_null_user", user=None)

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("user that scheduled this job has been removed", body)

    def test_detail_view_no_banner_when_user_is_present(self):
        self.add_permissions("extras.view_scheduledjob")
        sj = self._make_scheduled_job("banner_with_user")

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("user that scheduled this job has been removed", body)

    def test_detail_view_renders_custom_interval_with_crontab(self):
        """The Scheduling panel appends the crontab expression for custom-interval schedules."""
        self.add_permissions("extras.view_scheduledjob")
        sj = self._make_scheduled_job(
            "custom_interval_detail",
            interval=JobExecutionType.TYPE_CUSTOM,
            crontab="*/15 9,17 3 * 1-5",
        )

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertIn(f"{JobExecutionType.TYPE_CUSTOM} (*/15 9,17 3 * 1-5)", body)

    def test_detail_view_renders_datetime_in_non_default_timezone(self):
        """When the schedule's time zone differs from the server default, both renderings are shown."""
        self.add_permissions("extras.view_scheduledjob")
        start_time = timezone.make_aware(datetime(2021, 6, 15, 18, 30))
        sj = self._make_scheduled_job("non_default_tz_detail", time_zone="America/New_York", start_time=start_time)

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        # The schedule's zone name is only emitted when it differs from the server default.
        self.assertIn("America/New_York", body)
        expected_local = date_format(start_time.astimezone(sj.time_zone), "SHORT_DATETIME_FORMAT")
        self.assertIn(expected_local, body)

    def test_user_inputs_panel_render_value(self):
        """UserInputsPanel renders values as inline code, and renders a placeholder for unset values."""
        panel = ScheduledJobUIViewSet.UserInputsPanel(weight=100)
        self.assertEqual(panel.render_value("var_a", "some-value", {}), format_html("<code>{}</code>", "some-value"))
        self.assertEqual(panel.render_value("var_b", None, {}), HTML_NONE)

    def test_render_state_falls_back_for_unknown_state(self):
        """render_state renders a neutral, title-cased badge for any state outside the known set."""
        rendered = ScheduledJobUIViewSet.render_state("some_future_state")
        self.assertEqual(
            rendered,
            format_html('<span class="badge bg-body-secondary border">{}</span>', bettertitle("some_future_state")),
        )

    def test_detail_view_shows_assume_ownership_button_with_perms(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        other_user = User.objects.create(username="other_owner_button_visible", is_active=True)
        sj = self._make_scheduled_job("assume_button_with_perm", user=other_user)

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("Assume Ownership", body)

    def test_detail_view_hides_assume_ownership_button_when_already_owner(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        sj = self._make_scheduled_job("assume_button_already_owner")  # owned by self.user

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("Assume Ownership", body)

    def test_detail_view_hides_assume_ownership_button_without_run_job_perm(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob")
        other_user = User.objects.create(username="other_owner_no_run", is_active=True)
        sj = self._make_scheduled_job("assume_button_no_run", user=other_user)

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("Assume Ownership", body)

    def test_detail_view_hides_assume_ownership_button_without_change_perm(self):
        self.add_permissions("extras.view_scheduledjob", "extras.run_job")
        other_user = User.objects.create(username="other_owner_no_change", is_active=True)
        sj = self._make_scheduled_job("assume_button_no_change", user=other_user)

        response = self.client.get(sj.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("Assume Ownership", body)

    def test_assume_ownership_succeeds_with_required_perms(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        other_user = User.objects.create(username="prior_owner", is_active=True)
        sj = self._make_scheduled_job("assume_other_owner", user=other_user, enabled=False)
        sj.state = ScheduledJobStateChoices.ERRORED
        sj.save()

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertTrue(sj.enabled)
        self.assertEqual(sj.state, ScheduledJobStateChoices.ACTIVE)

    def test_assume_ownership_recovers_schedule_when_user_is_null(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        sj = self._make_scheduled_job("assume_null_owner", user=None, enabled=False)
        sj.state = ScheduledJobStateChoices.ERRORED
        sj.save()

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertTrue(sj.enabled)
        self.assertEqual(sj.state, ScheduledJobStateChoices.ACTIVE)

    def test_assume_ownership_forbidden_without_run_job_perm(self):
        self.add_permissions("extras.change_scheduledjob")
        other_user = User.objects.create(username="prior_owner_no_run", is_active=True)
        sj = self._make_scheduled_job("assume_forbidden_no_run", user=other_user)

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, other_user.id)  # unchanged

    def test_assume_ownership_forbidden_without_change_perm(self):
        self.add_permissions("extras.view_scheduledjob", "extras.run_job")
        other_user = User.objects.create(username="prior_owner_no_change", is_active=True)
        sj = self._make_scheduled_job("assume_forbidden_no_change", user=other_user)

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, other_user.id)

    def test_assume_ownership_no_op_when_already_owner(self):
        """A direct POST while already owning the schedule short-circuits without modification."""
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        sj = self._make_scheduled_job("assume_already_owner_post", enabled=False)
        sj.state = ScheduledJobStateChoices.ERRORED
        sj.save()

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        # State must NOT have been mutated since the requester already owns it.
        sj.refresh_from_db()
        self.assertFalse(sj.enabled)
        self.assertEqual(sj.state, ScheduledJobStateChoices.ERRORED)

    def test_assume_ownership_rejected_without_run_perm_on_specific_job(self):
        """A user with extras.run_job at the model level but no per-Job run constraint match is rejected."""
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob")
        # Grant `run` on a constraint that does NOT match the schedule's job_model.
        obj_perm = ObjectPermission.objects.create(
            name="run only fail jobs",
            actions=["run"],
            constraints={"name": "TestFailJob"},
        )
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))

        other_user = User.objects.create(username="other_owner_no_run_for_job", is_active=True)
        sj = self._make_scheduled_job("assume_no_run_specific_job", user=other_user)

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        self.assertIn("do not have permission to run the job", body)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, other_user.id)  # unchanged

    def _make_pending_scheduled_job(self, name, *, prior_owner, stage_specs):
        sj = self._make_scheduled_job(name, user=prior_owner, enabled=False)
        sj.state = ScheduledJobStateChoices.PENDING
        sj.save()

        approver_group = Group.objects.create(name=f"approvers_{name}")
        workflow_definition = ApprovalWorkflowDefinition.objects.create(
            name=f"workflow_def_{name}",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
        )
        workflow = ApprovalWorkflow.objects.create(
            approval_workflow_definition=workflow_definition,
            object_under_review_content_type=ContentType.objects.get_for_model(ScheduledJob),
            object_under_review_object_id=sj.pk,
            current_state=ApprovalWorkflowStateChoices.PENDING,
            user=prior_owner,
        )
        stages = []
        for index, (stage_state, approved_usernames) in enumerate(stage_specs, start=1):
            stage_definition = ApprovalWorkflowStageDefinition.objects.create(
                approval_workflow_definition=workflow_definition,
                sequence=index,
                name=f"stage_{index}_{name}",
                min_approvers=len(approved_usernames) + 2,
                approver_group=approver_group,
            )
            stage = ApprovalWorkflowStage.objects.create(
                approval_workflow=workflow,
                approval_workflow_stage_definition=stage_definition,
                state=stage_state,
            )
            for username in approved_usernames:
                approver = User.objects.create(username=username, is_active=True)
                ApprovalWorkflowStageResponse.objects.create(
                    approval_workflow_stage=stage,
                    user=approver,
                    state=ApprovalWorkflowStateChoices.APPROVED,
                    comments="LGTM",
                )
            stages.append(stage)
        return sj, workflow, stages

    def test_assume_ownership_pending_transfers_owner_only_and_preserves_approvals(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        prior_owner = User.objects.create(username="prior_owner_pending_handoff", is_active=True)
        sj, workflow, stages = self._make_pending_scheduled_job(
            "assume_pending_handoff",
            prior_owner=prior_owner,
            stage_specs=[(ApprovalWorkflowStateChoices.PENDING, ["approver_pending_handoff"])],
        )
        active_stage = stages[0]

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertEqual(sj.state, ScheduledJobStateChoices.PENDING)
        self.assertFalse(sj.enabled)

        workflow.refresh_from_db()
        self.assertEqual(workflow.user_id, prior_owner.id)
        self.assertEqual(workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

        active_stage.refresh_from_db()
        self.assertEqual(active_stage.state, ApprovalWorkflowStateChoices.PENDING)
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=active_stage,
                state=ApprovalWorkflowStateChoices.APPROVED,
            ).count(),
            1,
        )
        self.assertFalse(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=active_stage,
                user=self.user,
            ).exists()
        )

    def test_assume_ownership_pending_when_both_users_are_approvers(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        prior_owner = User.objects.create(username="prior_owner_pending_in_group", is_active=True)
        sj, workflow, stages = self._make_pending_scheduled_job(
            "assume_pending_in_group",
            prior_owner=prior_owner,
            stage_specs=[(ApprovalWorkflowStateChoices.PENDING, ["approver_pending_in_group"])],
        )
        active_stage = stages[0]
        approver_group = active_stage.approval_workflow_stage_definition.approver_group
        approver_group.user_set.add(prior_owner, self.user)

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertEqual(sj.state, ScheduledJobStateChoices.PENDING)
        self.assertFalse(sj.enabled)

        workflow.refresh_from_db()
        self.assertEqual(workflow.user_id, prior_owner.id)
        self.assertEqual(workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

        active_stage.refresh_from_db()
        self.assertEqual(active_stage.state, ApprovalWorkflowStateChoices.PENDING)
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=active_stage,
                state=ApprovalWorkflowStateChoices.APPROVED,
            ).count(),
            1,
        )
        self.assertFalse(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=active_stage,
                user=self.user,
            ).exists()
        )

    def test_assume_ownership_pending_preserves_prior_approval_from_new_owner(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        prior_owner = User.objects.create(username="prior_owner_pending_self_approved", is_active=True)
        sj, workflow, stages = self._make_pending_scheduled_job(
            "assume_pending_self_approved",
            prior_owner=prior_owner,
            stage_specs=[(ApprovalWorkflowStateChoices.PENDING, ["other_approver_pending_self_approved"])],
        )
        active_stage = stages[0]
        approver_group = active_stage.approval_workflow_stage_definition.approver_group
        approver_group.user_set.add(prior_owner, self.user)
        self_user_response = ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=active_stage,
            user=self.user,
            state=ApprovalWorkflowStateChoices.APPROVED,
            comments="LGTM from future owner",
        )

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertEqual(sj.state, ScheduledJobStateChoices.PENDING)
        self.assertFalse(sj.enabled)

        workflow.refresh_from_db()
        self.assertEqual(workflow.user_id, prior_owner.id)
        self.assertEqual(workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

        active_stage.refresh_from_db()
        self.assertEqual(active_stage.state, ApprovalWorkflowStateChoices.PENDING)
        self.assertEqual(
            ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=active_stage,
                state=ApprovalWorkflowStateChoices.APPROVED,
            ).count(),
            2,
        )
        self_user_response.refresh_from_db()
        self.assertEqual(self_user_response.state, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(self_user_response.comments, "LGTM from future owner")

    def _assert_assume_ownership_transfers_owner_only(self, state, prior_owner_username, schedule_name):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        prior_owner = User.objects.create(username=prior_owner_username, is_active=True)
        sj = self._make_scheduled_job(schedule_name, user=prior_owner, enabled=False)
        sj.state = state
        sj.save()

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertEqual(sj.state, state)
        self.assertFalse(sj.enabled)

    def test_assume_ownership_denied_transfers_owner_only(self):
        self._assert_assume_ownership_transfers_owner_only(
            ScheduledJobStateChoices.DENIED, "prior_owner_denied_handoff", "assume_denied_handoff"
        )

    def test_assume_ownership_canceled_transfers_owner_only(self):
        self._assert_assume_ownership_transfers_owner_only(
            ScheduledJobStateChoices.CANCELED, "prior_owner_canceled_handoff", "assume_canceled_handoff"
        )

    def test_assume_ownership_completed_transfers_owner_only(self):
        self._assert_assume_ownership_transfers_owner_only(
            ScheduledJobStateChoices.COMPLETED, "prior_owner_completed_handoff", "assume_completed_handoff"
        )

    def test_assume_ownership_active_transfers_owner_only(self):
        self.add_permissions("extras.view_scheduledjob", "extras.change_scheduledjob", "extras.run_job")
        prior_owner = User.objects.create(username="prior_owner_active_handoff", is_active=True)
        sj = self._make_scheduled_job("assume_active_handoff", user=prior_owner, enabled=True)
        self.assertEqual(sj.state, ScheduledJobStateChoices.ACTIVE)
        self.assertTrue(sj.enabled)

        url = reverse("extras:scheduledjob_assume_ownership", kwargs={"pk": sj.pk})
        response = self.client.post(url, follow=True)
        self.assertHttpStatus(response, 200)

        sj.refresh_from_db()
        self.assertEqual(sj.user_id, self.user.id)
        self.assertEqual(sj.state, ScheduledJobStateChoices.ACTIVE)
        self.assertTrue(sj.enabled)


class JobQueueTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = JobQueue

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "Test Job Queue",
            "queue_type": JobQueueTypeChoices.TYPE_CELERY,
            "description": "This is a very detailed description",
            "tenant": Tenant.objects.first().pk,
            "tags": [t.pk for t in Tag.objects.get_for_model(JobQueue)],
        }
        cls.bulk_edit_data = {
            "queue_type": JobQueueTypeChoices.TYPE_KUBERNETES,
            "description": "This is a very detailed new description",
            "tenant": Tenant.objects.last().pk,
            # TODO add tests for add_tags/remove_tags fields in TagsBulkEditFormMixin
        }


class JobResultTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = JobResult

    @classmethod
    def setUpTestData(cls):
        job_model_pass = Job.objects.get_for_class_path("pass_job.TestPassJob")
        job_model_failed = Job.objects.get_for_class_path("fail.TestFailJob")
        JobResult.objects.create(
            name="pass_job.TestPassJob", celery_kwargs={"nautobot_job_queue_type": "celery"}, job_model=job_model_pass
        )
        JobResult.objects.create(
            name="fail.TestFailJob", celery_kwargs={"nautobot_job_queue_type": "celery"}, job_model=job_model_failed
        )
        JobLogEntry.objects.create(
            log_level=LogLevelChoices.LOG_INFO,
            job_result=JobResult.objects.first(),
            grouping="run",
            message="This is a test",
        )
        cls.job_result_pending = JobResult.objects.filter(
            status=JobResultStatusChoices.STATUS_PENDING, job_model__isnull=False
        ).first()
        cls.console_entry_1 = JobConsoleEntry.objects.create(
            job_result=cls.job_result_pending, timestamp=timezone.now(), text="Starting job execution..."
        )
        cls.log_entry_1 = JobLogEntry.objects.create(
            log_level=LogLevelChoices.LOG_INFO,
            job_result=cls.job_result_pending,
            grouping="run",
            message="Starting job execution...",
        )
        cls.console_entry_2 = JobConsoleEntry.objects.create(
            job_result=cls.job_result_pending, timestamp=timezone.now(), text="Processing data..."
        )
        cls.log_entry_2 = JobLogEntry.objects.create(
            log_level=LogLevelChoices.LOG_INFO,
            job_result=cls.job_result_pending,
            grouping="run",
            message="Processing data...",
        )
        cls.console_entry_3 = JobConsoleEntry.objects.create(
            job_result=cls.job_result_pending,
            timestamp=timezone.now(),
            text="Restricted entry - requires special permission",
        )
        cls.log_entry_3 = JobLogEntry.objects.create(
            log_level=LogLevelChoices.LOG_INFO,
            job_result=cls.job_result_pending,
            grouping="run",
            message="Restricted entry - requires special permission",
        )
        cls.job_result_completed = JobResult.objects.filter(
            status=JobResultStatusChoices.STATUS_SUCCESS, job_model__isnull=False
        ).first()
        JobConsoleEntry.objects.create(
            job_result=cls.job_result_completed, timestamp=timezone.now(), text="Job completed successfully"
        )

        file = SimpleUploadedFile(name="output.txt", content="Content\n".encode("utf-8"))
        FileProxy.objects.create(name=file.name, file=file, job_result=JobResult.objects.first())

    @staticmethod
    def _fake_cancel_success_termination_path(job_result, user):
        """Simulate a successful cancel by flipping the job to REVOKED.

        Stand-in for `CeleryStrategy.cancel` in tests of the TERMINATE path,
        where the real code relies on Celery's async catchup to set the
        REVOKED status. Writes the status synchronously so the view's
        post-cancel check sees the expected terminal state.
        """
        job_result.status = JobResultStatusChoices.STATUS_REVOKED
        job_result.save(update_fields=["status"])
        return {"job_result": job_result, "error": None, "canceled": True}

    @staticmethod
    def _fake_cancel_no_action_termination_path(job_result, user):
        """Simulate a cancel that lost the race to natural completion.

        Stand-in for `CeleryStrategy.cancel` in tests where the job finishes
        between the view's pre-check and the strategy call. Leaves the job
        in a non-REVOKED terminal state (COMPLETED) so the view's post-cancel
        check trips and returns 409.
        """
        job_result.status = JobResultStatusChoices.STATUS_SUCCESS
        job_result.save(update_fields=["status"])
        return {"job_result": job_result, "error": None, "canceled": False}

    def test_get_object_with_permission(self):
        instance = self._get_queryset().first()
        # Add model-level permission
        self.add_permissions("extras.view_jobresult")

        # Try GET with model-level permission
        response = self.client.get(instance.get_absolute_url())
        self.assertHttpStatus(response, 200)

        # Unlike most models, the JobResult detail page title is derived from the
        # associated Job (e.g. "TestFailJob") rather than from str(instance)
        # ("fail.TestFailJob"), so the base class assertion on str(instance) does
        # not apply. Assert on the job-derived title actually rendered instead.
        expected_title = escape(instance.job_model.name)
        self.assertInHTML(expected_title, extract_page_title(response.content.decode(response.charset)))

    def test_get_joblogentrytable_anonymous(self):
        url = reverse("extras:jobresult_log-table", kwargs={"pk": JobResult.objects.first().pk})
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_get_joblogentrytable_without_permission(self):
        url = reverse("extras:jobresult_log-table", kwargs={"pk": JobResult.objects.first().pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_get_joblogentrytable_with_permission(self):
        url = reverse("extras:jobresult_log-table", kwargs={"pk": JobResult.objects.first().pk})
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")
        response = self.client.get(url)
        self.assertBodyContains(response, "This is a test")

    def test_get_joblogentrytable_with_filter_q(self):
        """Test that the q parameter filters log entries by message."""
        url = reverse("extras:jobresult_log-table", kwargs={"pk": JobResult.objects.first().pk})
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")

        # Matching filter
        response = self.client.get(url, {"q": "This is a test"})
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "This is a test")

        # Non-matching filter
        response = self.client.get(url, {"q": "nonexistent-message-xyz"})
        self.assertHttpStatus(response, 200)
        response_content = response.content.decode(response.charset)
        self.assertNotIn("This is a test", response_content)

    def test_htmx_joblogentrytable_pending_job(self):
        """Test HTMX request for a pending job renders partial template."""
        url = reverse("extras:jobresult_log-table", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")

        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertHttpStatus(response, 200)
        # Pending job should include the poller
        self.assertBodyContains(response, "log-table-poller")

    def test_htmx_joblogentrytable_completed_job(self):
        """Test HTMX request for a completed job does not include the poller."""
        url = reverse("extras:jobresult_log-table", kwargs={"pk": self.job_result_completed.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")

        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertHttpStatus(response, 200)
        response_content = response.content.decode(response.charset)
        self.assertNotIn("log-table-poller", response_content)

    def _get_advanced_tab_panel(self, label):
        """Return the Advanced-tab panel with the given label from the JobResult detail view definition."""
        content = views.JobResultUIViewSet.object_detail_content
        advanced_tab = next(tab for tab in content.tabs if tab.label == "Advanced")
        return next(panel for panel in advanced_tab.panels if panel.label == label)

    def test_advanced_tab_panels_poll_while_job_pending(self):
        """Worker and Traceback panels should self-poll (hx-trigger) while the job is not yet finished (#9208)."""
        self.add_permissions("extras.view_jobresult")
        url = self.job_result_pending.get_absolute_url()

        for label in ("Worker", "Traceback"):
            with self.subTest(panel=label):
                panel = self._get_advanced_tab_panel(label)
                response = self.client.get(url, {"component_id": panel.component_id}, HTTP_HX_REQUEST="true")
                self.assertHttpStatus(response, 200)
                content = response.content.decode(response.charset)
                self.assertIn('hx-trigger="every 3s"', content)

    def test_advanced_tab_panels_do_not_poll_when_job_complete(self):
        """Worker and Traceback panels should stop polling once the job has reached a terminal state (#9208)."""
        self.add_permissions("extras.view_jobresult")
        url = self.job_result_completed.get_absolute_url()

        for label in ("Worker", "Traceback"):
            with self.subTest(panel=label):
                panel = self._get_advanced_tab_panel(label)
                response = self.client.get(url, {"component_id": panel.component_id}, HTTP_HX_REQUEST="true")
                self.assertHttpStatus(response, 200)
                content = response.content.decode(response.charset)
                self.assertNotIn('hx-trigger="every 3s"', content)

    def test_joblogentrytable_vary_header(self):
        """Test that Vary header includes HX-Request for proper caching."""
        url = reverse("extras:jobresult_log-table", kwargs={"pk": JobResult.objects.first().pk})
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")

        # Regular request
        response = self.client.get(url)
        self.assertIn("HX-Request", response.get("Vary", ""))

        # HTMX request
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertIn("HX-Request", response.get("Vary", ""))

    def test_get_joblogentrytable_with_constrained_permission(self):
        """Test that constrained permissions filter log entries correctly."""
        url = reverse("extras:jobresult_log-table", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")

        # Create constrained permission that only allows viewing first 2 entries
        obj_perm = ObjectPermission(name="View limited log entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(JobLogEntry))
        # Add constraint to only show first 2 entries
        obj_perm.constraints = {"id__in": [self.log_entry_1.id, self.log_entry_2.id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should see allowed entries
        self.assertBodyContains(response, "Starting job execution...")
        self.assertBodyContains(response, "Processing data...")
        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn("Restricted entry - requires special permission", response_raw_content)

    # TODO test with constrained permissions on JobResult records

    def test_get_console_entries_anonymous(self):
        """Test that anonymous users are redirected to login."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_get_console_entries_without_permission(self):
        """Test that users without permission get 403."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_get_console_entries_with_permission(self):
        """Test full page load with permission shows console log page."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")
        response = self.client.get(url)

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Console Log")
        self.assertBodyContains(response, "Starting job execution...")
        self.assertBodyContains(response, "Processing data...")
        # Should show polling message for pending jobs
        self.assertBodyContains(response, "updating every 2 seconds...")
        self.assertBodyContains(response, "htmx-poller")

    def test_get_console_entries_with_constrained_permission(self):
        """Test that constrained permissions filter console entries correctly."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")

        # Create constrained permission that only allows viewing first 2 entries
        obj_perm = ObjectPermission(name="View limited console entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(JobConsoleEntry))
        # Add constraint to only show first 2 entries
        obj_perm.constraints = {"id__in": [self.console_entry_1.id, self.console_entry_2.id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should see allowed entries
        self.assertBodyContains(response, "Starting job execution...")
        self.assertBodyContains(response, "Processing data...")
        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn("Restricted entry - requires special permission", response_raw_content)

    def test_get_console_entries_completed_job(self):
        """Test full page load for completed job (no polling)."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_completed.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")
        response = self.client.get(url)

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Console Log")
        self.assertBodyContains(response, "Job completed successfully")
        # Should NOT show polling message for completed jobs
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn("updating every 2 seconds...", response_raw_content)
        self.assertNotIn("htmx-poller", response_raw_content)

    def test_htmx_poll_without_permission(self):
        """Test HTMX polling without permission."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertHttpStatus(response, 403)

    def test_htmx_poll_no_new_entries_pending_job(self):
        """Test HTMX polling with no new entries for pending job returns 204."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        # Use timestamp of last entry
        last_timestamp = self.console_entry_3.timestamp.isoformat()
        response = self.client.get(url, {"last_timestamp": last_timestamp}, HTTP_HX_REQUEST="true")

        self.assertHttpStatus(response, 204)

    def test_htmx_poll_with_new_entries(self):
        """Test HTMX polling returns new console entries as HTML."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        # Use timestamp before last entry
        old_timestamp = self.console_entry_1.timestamp.isoformat()

        response = self.client.get(url, {"last_timestamp": old_timestamp}, HTTP_HX_REQUEST="true")

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Processing data...")
        self.assertBodyContains(response, "console-lines-wrapper")
        # Should include job status update
        self.assertBodyContains(response, 'id="job-status"')

    def test_htmx_poll_completed_job_with_new_entries(self):
        """Test HTMX polling for completed job includes completion elements."""
        # Update job to completed status
        self.job_result_pending.status = JobResultStatusChoices.STATUS_SUCCESS
        self.job_result_pending.save()

        # Create a new entry after the existing ones
        JobConsoleEntry.objects.create(
            job_result=self.job_result_pending, timestamp=timezone.now(), text="Final cleanup complete"
        )

        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        old_timestamp = self.console_entry_2.timestamp.isoformat()

        response = self.client.get(url, {"last_timestamp": old_timestamp}, HTTP_HX_REQUEST="true")

        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "Final cleanup complete")
        # Should include elements for deletion (job-status-message, htmx-poller)
        self.assertBodyContains(response, 'id="job-status-message"')
        self.assertBodyContains(response, 'id="htmx-poller"')

    def test_htmx_poll_invalid_timestamp(self):
        """Test HTMX polling with invalid timestamp format."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        response = self.client.get(url, {"last_timestamp": "invalid-timestamp"}, HTTP_HX_REQUEST="true")

        self.assertHttpStatus(response, 400)

    def test_htmx_poll_no_timestamp_parameter(self):
        """Test HTMX polling without timestamp parameter."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        response = self.client.get(url, HTTP_HX_REQUEST="true")

        # Should return 204 for pending job with no new entries
        self.assertHttpStatus(response, 204)

    def test_response_vary_header(self):
        """Test that Vary header includes HX-Request for proper caching."""
        url = reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        # Test regular request
        response = self.client.get(url)
        self.assertIn("HX-Request", response.get("Vary", ""))

        # Test HTMX request
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertIn("HX-Request", response.get("Vary", ""))

    def test_export_job_console_entries_anonymous(self):
        """Test that anonymous users are redirected to login."""
        url = reverse("extras:jobresult_export_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.client.logout()
        response = self.client.get(url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={url}")

    def test_export_job_console_entries_without_permission(self):
        """Test that users without permission get 403."""
        url = reverse("extras:jobresult_export_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")
        response = self.client.get(url)
        self.assertHttpStatus(response, [403, 404])

    def test_export_job_console_entries_with_permission(self):
        """Test that a user with permission can download the console entries as a text file."""
        url = reverse("extras:jobresult_export_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")
        response = self.client.get(url)

        self.assertHttpStatus(response, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        filename = f"{settings.BRANDING_PREPENDED_FILENAME}job_console_entries_{self.job_result_pending.pk}.txt"
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="{filename}"')
        lines = response.content.decode().splitlines()
        self.assertEqual(len(lines), 3)
        ts1 = self.console_entry_1.timestamp.strftime("%H:%M:%S.%f")[:12]  # trim to ms
        self.assertEqual(lines[0], f"[{ts1}] {self.console_entry_1.text.strip()}")
        ts2 = self.console_entry_2.timestamp.strftime("%H:%M:%S.%f")[:12]  # trim to ms
        self.assertEqual(lines[1], f"[{ts2}] {self.console_entry_2.text.strip()}")
        ts3 = self.console_entry_3.timestamp.strftime("%H:%M:%S.%f")[:12]  # trim to ms
        self.assertEqual(lines[2], f"[{ts3}] {self.console_entry_3.text.strip()}")

    def test_export_job_console_entries_uses_user_timezone(self):
        """Exported timestamps are rendered in the user's timezone, matching the Console Log tab."""
        entry = JobConsoleEntry.objects.create(job_result=self.job_result_pending, text="Running job")
        # `timestamp` is `auto_now_add`, so it can only be set to a fixed value via a queryset update
        JobConsoleEntry.objects.filter(pk=entry.pk).update(
            timestamp=datetime(2026, 11, 5, 6, 5, 8, 449000, tzinfo=dt_timezone.utc)
        )
        self.user.set_config("timezone", "Asia/Singapore", commit=True)
        self.add_permissions("extras.view_jobresult", "extras.view_jobconsoleentry")

        ui_response = self.client.get(
            reverse("extras:jobresult_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        )
        export_response = self.client.get(
            reverse("extras:jobresult_export_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        )

        self.assertHttpStatus(ui_response, 200)
        self.assertHttpStatus(export_response, 200)
        # 06:05:08.449 UTC is 14:05:08.449 in Asia/Singapore (UTC+8)
        self.assertIn("[14:05:08.449] Running job", export_response.content.decode().splitlines())
        self.assertBodyContains(ui_response, "<span>[14:05:08.449]</span>")

    def test_export_job_console_entries_with_constrained_permission(self):
        """Test that constrained permissions filter console entries correctly."""
        url = reverse("extras:jobresult_export_job_console_entries", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")

        # Create constrained permission that only allows viewing first 2 entries
        obj_perm = ObjectPermission(name="View limited console entries", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(JobConsoleEntry))
        # Add constraint to only show first 2 entries
        obj_perm.constraints = {"id__in": [self.console_entry_1.id, self.console_entry_2.id]}
        obj_perm.save()

        response = self.client.get(url)

        # Should NOT see restricted entry
        response_raw_content = response.content.decode(response.charset)
        self.assertNotIn("Restricted entry - requires special permission", response_raw_content)
        # Should see allowed entries
        self.assertIn("Starting job execution...", response_raw_content)
        self.assertIn("Processing data...", response_raw_content)

    def test_jobresult_modal_refresh_on_close_preserved_in_polling_hx_vals(self):
        """Pending job: `refresh_on_close_if_done` must be preserved in the polling `hx-vals`."""
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras:jobresult_modal", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.post(
            url,
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn('hx-trigger="every 2s"', content)
        # Marker is only set once the job is done.
        self.assertNotIn('data-nb-refresh-on-close="true"', content)

    def test_jobresult_modal_refresh_on_close_sets_marker_when_done(self):
        """Completed job: `refresh_on_close_if_done=true` must render the DOM marker used to trigger reload."""
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras:jobresult_modal", kwargs={"pk": self.job_result_completed.pk})
        response = self.client.post(
            url,
            data={
                "refresh_on_close_if_done": "true",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        # No polling once the job is done.
        self.assertNotIn('hx-trigger="every 2s"', content)

    def test_jobresult_modal_refresh_on_close_default_false(self):
        """Without the query parameter, neither the polling `hx-vals` nor the DOM marker should opt in to reload."""
        self.add_permissions("extras.view_jobresult")
        pending_url = reverse("extras:jobresult_modal", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.post(
            pending_url,
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertNotIn('data-nb-refresh-on-close="true"', content)

        completed_url = reverse("extras:jobresult_modal", kwargs={"pk": self.job_result_completed.pk})
        response = self.client.post(
            completed_url,
            HTTP_HX_REQUEST="true",
        )
        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertNotIn('data-nb-refresh-on-close="true"', content)

    def test_cancel_job_get_anonymous_redirects_to_login(self):
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.client.logout()
        response = self.client.get(cancel_url, follow=True)
        self.assertHttpStatus(response, 200)
        self.assertRedirects(response, f"/login/?next={cancel_url}")

    def test_cancel_job_get_without_permission(self):
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.get(cancel_url)
        self.assertHttpStatus(response, [403, 404])

    def test_cancel_job_get_without_cancel_job_permission_redirects_with_message(self):
        """User has view perm but no cancel_job - redirect with error message."""
        self.add_permissions("extras.view_jobresult")
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})

        response = self.client.get(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("You do not have permission to cancel this job." in m for m in messages_list))

    def test_cancel_job_post_without_cancel_job_permission_redirects_with_message(self):
        """POST without cancel_job - redirect with error, strategy never invoked."""
        self.add_permissions("extras.view_jobresult")
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("You do not have permission to cancel this job." in m for m in messages_list))

    def test_cancel_job_non_owner_with_dismatch_constraint_denied(self):
        """A non-owner whose cancel_job is constrained to a different Job is denied."""
        other = User.objects.create_user(username="dismatch-owner")
        other_job = Job.objects.exclude(pk=self.job_result_pending.job_model.pk).first()
        self.job_result_pending.user = other
        self.job_result_pending.save()
        self.add_permissions("extras.view_jobresult")
        self.add_permissions("extras.cancel_job", constraints={"pk": str(other_job.pk)})
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("You do not have permission to cancel this job." in m for m in messages_list))

    def test_cancel_job_orphaned_result_non_owner_without_cancel_job_denied(self):
        """When job_model is None, a non-owner without cancel_job is still denied (strategy never invoked)."""
        other = User.objects.create_user(username="orphan-non-owner-noperm")
        orphan = JobResult.objects.create(
            name="deleted_module.deleted_job2",
            job_model=None,
            user=other,
            status=JobResultStatusChoices.STATUS_PENDING,
            celery_kwargs={"nautobot_job_queue_type": "celery"},
        )
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": orphan.pk})
        self.add_permissions("extras.view_jobresult")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, orphan.get_absolute_url())
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("You do not have permission to cancel this job." in m for m in messages_list))

    @mock.patch.object(CeleryStrategy, "cancel")
    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    def test_cancel_job_get_renders_confirmation_for_running_job(self, mock_liveness, mock_cancel):
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.save()
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.get(cancel_url)

        self.assertHttpStatus(response, 200)
        self.assertTemplateUsed(response, "extras/job_cancel.html")
        self.assertEqual(response.context["object"], self.job_result_pending)
        self.assertTrue(response.context["job_liveness_state"])
        self.assertEqual(
            response.context["return_url"],
            self.job_result_pending.get_absolute_url(),
        )
        mock_liveness.assert_called_once_with(self.job_result_pending)
        mock_cancel.assert_not_called()

    @mock.patch.object(CeleryStrategy, "cancel")
    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.NOT_RUNNING)
    def test_cancel_job_get_renders_confirmation_for_dead_worker(self, mock_liveness, mock_cancel):
        """`job_liveness_state=JobLiveness.NOT_RUNNING` is the 'reap' branch — confirmation page still shown."""
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.save()
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.get(cancel_url)

        self.assertHttpStatus(response, 200)
        self.assertEqual(response.context["job_liveness_state"], JobLiveness.NOT_RUNNING)
        mock_cancel.assert_not_called()

    @mock.patch.object(CeleryStrategy, "cancel")
    @mock.patch.object(CeleryStrategy, "liveness")
    def test_cancel_job_get_already_finished_redirects(self, mock_liveness, mock_cancel):
        self.job_result_completed.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_completed.save()
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_completed.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.get(cancel_url)

        self.assertRedirects(response, self.job_result_completed.get_absolute_url())
        mock_liveness.assert_not_called()
        mock_cancel.assert_not_called()

        messages_list = list(get_messages(response.wsgi_request))
        self.assertTrue(
            any("already finished" in str(m).lower() for m in messages_list),
            f"Expected an info message about the job being finished, got: {messages_list}",
        )

    def test_cancel_job_post_without_permission(self):
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.post(cancel_url)
        self.assertHttpStatus(response, [403, 404])

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_job_post_success(self, mock_cancel, mock_liveness):
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.save()
        mock_cancel.return_value = {
            "job_result": self.job_result_pending,
            "error": None,
        }

        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        mock_cancel.assert_called_once_with(self.job_result_pending, user=self.user)

        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            any("Job canceled." in m for m in messages_list),
            f"Expected a success message, got: {messages_list}",
        )

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_job_post_success_when_user_owner_without_permission(self, mock_cancel, mock_liveness):
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.user = self.user
        self.job_result_pending.save()
        mock_cancel.return_value = {
            "job_result": self.job_result_pending,
            "error": None,
        }

        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        mock_cancel.assert_called_once_with(self.job_result_pending, user=self.user)

        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            any("Job canceled." in m for m in messages_list),
            f"Expected a success message, got: {messages_list}",
        )

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel")
    def test_cancel_job_post_strategy_returns_error(self, mock_cancel, mock_liveness):
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.save()
        error_message = "Broker is unreachable; could not cancel."
        mock_cancel.return_value = {
            "job_result": self.job_result_pending,
            "error": error_message,
        }

        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        mock_cancel.assert_called_once_with(self.job_result_pending, user=self.user)

        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn(error_message, messages_list)

    @mock.patch.object(CeleryStrategy, "cancel")
    @mock.patch.object(CeleryStrategy, "liveness")
    def test_cancel_job_post_already_finished_does_not_invoke_strategy(self, mock_liveness, mock_cancel):
        self.job_result_completed.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_completed.save()
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_completed.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_completed.get_absolute_url())
        mock_liveness.assert_not_called()
        mock_cancel.assert_not_called()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_no_action_termination_path)
    def test_cancel_status_not_changed_returns_409(self, mock_cancel, mock_liveness):
        """If the strategy reports success but the job didn't end up REVOKED returns info."""
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.save()
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        mock_cancel.assert_called_once_with(self.job_result_pending, user=self.user)

        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            any("Job finished before it could be canceled. No action was taken." in m for m in messages_list)
        )

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_job_post_non_owner_with_matching_constraint(self, mock_cancel, mock_liveness):
        """A non-owner with cancel_job constrained to this result's Job can cancel."""
        other = User.objects.create_user(username="constrained-owner")
        self.job_result_pending.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.job_result_pending.user = other
        self.job_result_pending.save()
        mock_cancel.return_value = {"job_result": self.job_result_pending, "error": None}
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        self.add_permissions("extras.view_jobresult")
        self.add_permissions("extras.cancel_job", constraints={"pk": str(self.job_result_pending.job_model.pk)})

        response = self.client.post(cancel_url)

        self.assertRedirects(response, self.job_result_pending.get_absolute_url())
        mock_cancel.assert_called_once_with(self.job_result_pending, user=self.user)
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("Job canceled." in m for m in messages_list))

    @mock.patch.object(JobResult, "log")
    def test_cancel_unsupported_queue_type_should_abandon_job(self, mock_job_log):
        """Unsuporrted queue type should abandon job."""
        self.job_result_pending.celery_kwargs = {}
        self.job_result_pending.save()
        self.add_permissions(
            "extras.view_jobresult",
            "extras.cancel_job",
        )
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": self.job_result_pending.pk})
        response = self.client.post(cancel_url)
        self.assertRedirects(response, self.job_result_pending.get_absolute_url())

        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("Job canceled." in m for m in messages_list))
        mock_job_log.assert_called_once_with(
            f"Abandoned job {self.job_result_pending.pk} by {self.user}",
            level_choice=LogLevelChoices.LOG_FAILURE,
            grouping="canceling",
        )

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_job_orphaned_result_non_owner_with_cancel_job_can_cancel(self, mock_cancel, mock_liveness):
        """When the associated Job is gone (job_model=None), a non-owner with cancel_job can still cancel."""
        other = User.objects.create_user(username="orphan-non-owner")
        orphan = JobResult.objects.create(
            name="deleted_module.deleted_job",
            job_model=None,
            user=other,
            status=JobResultStatusChoices.STATUS_PENDING,
            celery_kwargs={"nautobot_job_queue_type": "celery"},
        )
        mock_cancel.return_value = {"job_result": orphan, "error": None}
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": orphan.pk})
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, orphan.get_absolute_url())
        mock_cancel.assert_called_once_with(orphan, user=self.user)
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("Job canceled." in m for m in messages_list))

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_job_orphaned_result_submitter_can_cancel(self, mock_cancel, mock_liveness):
        """The submitter can cancel their own orphaned result (job_model=None) without cancel_job."""
        orphan = JobResult.objects.create(
            name="deleted_module.deleted_job_submitter",
            job_model=None,
            user=self.user,
            status=JobResultStatusChoices.STATUS_PENDING,
            celery_kwargs={"nautobot_job_queue_type": "celery"},
        )
        mock_cancel.return_value = {"job_result": orphan, "error": None}
        cancel_url = reverse("extras:jobresult_cancel_job", kwargs={"pk": orphan.pk})
        self.add_permissions("extras.view_jobresult")

        response = self.client.post(cancel_url)

        self.assertRedirects(response, orphan.get_absolute_url())
        mock_cancel.assert_called_once_with(orphan, user=self.user)
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("Job canceled." in m for m in messages_list))


class JobTestCase(
    # note no CreateObjectViewTestCase - we do not support user creation of Job records
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    """
    The Job view test cases.
    """

    model = Job

    def _get_queryset(self):
        """Don't include hidden Jobs or non-installed Jobs, as they won't appear in the UI by default."""
        return self.model.objects.filter(installed=True, hidden=False)

    @classmethod
    def setUpTestData(cls):
        # Job model objects are automatically created during database migrations

        # But we do need to make sure the ones we're testing are flagged appropriately
        cls.test_pass = Job.objects.get(job_class_name="TestPassJob")
        default_job_queue = JobQueue.objects.get(name="default", queue_type=JobQueueTypeChoices.TYPE_CELERY)
        cls.test_pass.default_job_queue = default_job_queue
        cls.test_pass.enabled = True
        cls.test_pass.save()

        cls.run_urls = (
            # Legacy URL (job class path based)
            reverse("extras:job_run_by_class_path", kwargs={"class_path": cls.test_pass.class_path}),
            # Current URL (job model pk based)
            reverse("extras:job_run", kwargs={"pk": cls.test_pass.pk}),
        )

        cls.test_dryrun = Job.objects.get(job_class_name="TestDryRun")
        cls.test_dryrun.enabled = True
        cls.test_dryrun.has_sensitive_variables = False
        cls.test_dryrun.save()

        cls.run_urls_dryrun = (
            # Legacy URL (job class path based)
            reverse("extras:job_run_by_class_path", kwargs={"class_path": cls.test_dryrun.class_path}),
            # Current URL (job model pk based)
            reverse("extras:job_run", kwargs={"pk": cls.test_dryrun.pk}),
        )

        cls.test_required_args = Job.objects.get(job_class_name="TestRequired")
        cls.test_required_args.enabled = True
        cls.test_pass.default_job_queue = default_job_queue
        cls.test_required_args.save()

        cls.extra_run_urls = (
            # Legacy URL (job class path based)
            reverse("extras:job_run_by_class_path", kwargs={"class_path": cls.test_required_args.class_path}),
            # Current URL (job model pk based)
            reverse("extras:job_run", kwargs={"pk": cls.test_required_args.pk}),
        )

        # Create an entry for a non-installed Job as well
        cls.test_not_installed = Job(
            module_name="nonexistent",
            job_class_name="NoSuchJob",
            grouping="Nonexistent Jobs",
            name="No such job",
            enabled=True,
            installed=False,
        )
        cls.test_not_installed.default_job_queue = default_job_queue
        cls.test_not_installed.validated_save()

        cls.data_run_immediately = {
            "_schedule_type": "immediately",
        }
        job_queues = JobQueue.objects.all()[:3]
        pk_list = [queue.pk for queue in job_queues]
        pk_list += [default_job_queue.pk]
        job_queues = JobQueue.objects.filter(pk__in=pk_list)
        cls.form_data = {
            "enabled": True,
            "grouping_override": True,
            "grouping": "Overridden Grouping",
            "name_override": True,
            "name": "Overridden Name",
            "description_override": True,
            "description": "This is an overridden description of a job.",
            "dryrun_default_override": True,
            "dryrun_default": True,
            "hidden_override": True,
            "hidden": False,
            "soft_time_limit_override": True,
            "soft_time_limit": 350,
            "time_limit_override": True,
            "time_limit": 650,
            "has_sensitive_variables": False,
            "has_sensitive_variables_override": True,
            "job_queues": [queue.pk for queue in job_queues],
            "job_queues_override": True,
            "default_job_queue": default_job_queue.pk,
        }
        # This form is emulating the non-conventional JobBulkEditForm
        cls.bulk_edit_data = {
            "enabled": True,
            "clear_grouping_override": True,
            "grouping": "",
            "clear_description_override": False,
            "description": "Overridden Description",
            "clear_dryrun_default_override": False,
            "dryrun_default": "",
            "clear_hidden_override": True,
            "hidden": False,
            "clear_soft_time_limit_override": False,
            "soft_time_limit": 350,
            "clear_time_limit_override": True,
            "time_limit": "",
            "has_sensitive_variables": False,
            "clear_has_sensitive_variables_override": False,
            "job_queues": [queue.pk for queue in job_queues],
            "clear_job_queues_override": False,
            "clear_default_job_queue_override": False,
            "default_job_queue": default_job_queue.pk,
        }

    def get_deletable_object(self):
        """
        Get an instance that can be deleted.
        Exclude system jobs
        """
        # filter out the system jobs:
        queryset = self._get_queryset().exclude(module_name__startswith="nautobot.")
        return get_deletable_objects(self.model, queryset).first()

    def get_deletable_object_pks(self):
        """
        Get a list of PKs corresponding to jobs that can be safely bulk-deleted.
        Excluding system jobs
        """
        queryset = self._get_queryset().exclude(module_name__startswith="nautobot.")
        return get_deletable_objects(self.model, queryset).values_list("pk", flat=True)[:3]

    def test_job_detail_source_version(self):
        """The Job detail view renders the Job's source_version in the Source Code panel."""
        self.add_permissions("extras.view_job")
        instance = Job.objects.get(job_class_name="ExampleJob")
        response = self.client.get(instance.get_absolute_url())
        self.assertBodyContains(response, apps.get_app_config("example_app").version)

    def _override_time_limits(self, instance):
        instance.soft_time_limit_override = True
        instance.soft_time_limit = 350
        instance.time_limit_override = True
        instance.time_limit = 650
        instance.save()

    def test_job_detail_overridden_time_limits_loads_unregistered_job_class(self):
        """A JOBS_ROOT Job not yet imported by this process is reloaded so its defaults render."""
        self.add_permissions("extras.view_job")
        instance = self.test_pass
        self._override_time_limits(instance)
        with mock.patch.dict(registry["jobs"]):
            registry["jobs"].pop(instance.class_path)
            response = self.client.get(instance.get_absolute_url())
            self.assertIn(instance.class_path, registry["jobs"])

        self.assertBodyContains(response, "seconds (system default)")
        self.assertNotIn("default is unknown", response.content.decode(response.charset))

    def test_job_detail_overridden_time_limits_without_job_class(self):
        """Overridden time limits render as unknown, rather than a 500, when the Job class can't be loaded."""
        self.add_permissions("extras.view_job")
        instance = self.test_pass
        self._override_time_limits(instance)
        with mock.patch.dict(registry["jobs"]), mock.patch("nautobot.extras.jobs.import_jobs"):
            registry["jobs"].pop(instance.class_path)
            response = self.client.get(instance.get_absolute_url())

        self.assertBodyContains(response, "overridden; default is unknown")

    def test_job_detail_overridden_field_not_installed(self):
        """An overridden field on a non-installed Job states once that its default is unknown."""
        self.add_permissions("extras.view_job")
        instance = self.test_not_installed
        self._override_time_limits(instance)

        response = self.client.get(instance.get_absolute_url())

        self.assertBodyContains(response, "overridden; default is unknown (not currently installed)")

    def test_delete_system_jobs_fail(self):
        instance = self._get_queryset().filter(module_name__startswith="nautobot.").first()
        job_name = instance.name
        request = {
            "path": self._get_url("delete", instance),
            "data": post_data({"confirm": True}),
        }

        # Try delete with delete job permission
        self.add_permissions("extras.delete_job")
        response = self.client.post(**request, follow=True)
        self.assertBodyContains(
            response, f"Unable to delete Job {instance}. System Job cannot be deleted", status_code=403
        )
        # assert Job still exists
        self.assertTrue(self._get_queryset().filter(name=job_name).exists())

        # Try delete as a superuser
        self.user.is_superuser = True
        response = self.client.post(**request, follow=True)
        self.assertBodyContains(
            response, f"Unable to delete Job {instance}. System Job cannot be deleted", status_code=403
        )
        # assert Job still exists
        self.assertTrue(self._get_queryset().filter(name=job_name).exists())

    def validate_job_data_after_bulk_edit(self, pk_list, old_data):
        # Name is bulk-editable
        overridable_fields = [field for field in JOB_OVERRIDABLE_FIELDS if field != "name"]
        for instance in self._get_queryset().filter(pk__in=pk_list):
            self.assertEqual(instance.enabled, True)
            job_class = instance.job_class
            if job_class is not None:
                for overridable_field in overridable_fields:
                    # clear_override_field is obtained from adding "clear_" to the front and "_override" to the back of overridable_field
                    # e.g grouping -> clear_grouping_override
                    clear_override_field = "clear_" + overridable_field + "_override"
                    # override_field is obtained from adding "_override" to the back of overridable_field
                    # e.g grouping -> grouping_override
                    override_field = overridable_field + "_override"
                    reset_override = self.bulk_edit_data.get(clear_override_field, False)
                    if overridable_field == "task_queues":
                        override_value = self.bulk_edit_data.get(overridable_field).split(",")
                    else:
                        override_value = self.bulk_edit_data.get(overridable_field)
                    # if clear_override is true, assert that values are reverted back to default values
                    if reset_override is True:
                        self.assertEqual(getattr(instance, overridable_field), getattr(job_class, overridable_field))
                        self.assertEqual(getattr(instance, override_field), False)
                    # if clear_override is false, assert that job attribute is set to the new value from the form
                    elif reset_override is False and (override_value is False or override_value):
                        self.assertEqual(getattr(instance, overridable_field), override_value)
                        self.assertEqual(getattr(instance, override_field), True)
                    # if clear_override is false and no new value is entered, assert that value of the job is unchanged
                    else:
                        self.assertEqual(getattr(instance, overridable_field), old_data[instance.pk][overridable_field])
                        self.assertEqual(getattr(instance, override_field), old_data[instance.pk][overridable_field])
                # Special case for task queues/job queues
                override_value = self.bulk_edit_data.get("job_queues")
                self.assertEqual(list(instance.job_queues.values_list("pk", flat=True)), override_value)
                self.assertEqual(instance.job_queues_override, True)

    def validate_object_data_after_bulk_edit(self, pk_list):
        instances = self._get_queryset().filter(pk__in=pk_list)
        overridable_fields = [field for field in JOB_OVERRIDABLE_FIELDS if field != "name"]
        old_data = {}
        for instance in instances:
            old_data[instance.pk] = {}
            job_class = instance.job_class
            if job_class is not None:
                for field in overridable_fields:
                    old_data[instance.pk][field] = getattr(job_class, field)
        self.validate_job_data_after_bulk_edit(pk_list, old_data)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_create_not_supported(self):
        self.add_permissions("extras.add_job")
        self.assertHttpStatus(self.client.get(self._get_url("add")), 404)

    #
    # Additional test cases for the "job" (legacy run) and "job_run" (updated run) views follow
    #

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_run_without_permission(self):
        for run_url in self.run_urls:
            self.assertHttpStatus(self.client.get(run_url), 403, msg=run_url)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_run_without_permission_modal(self):
        for run_url in self.run_urls:
            response = self.client.get(run_url, HTTP_HX_REQUEST="true")
            self.assertHttpStatus(response, 403, msg=run_url)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_run_with_permission(self):
        """
        Get view with appropriate global permissions.

        Note that this view is conditional on run_job permission, not view_job permission,
        so EXEMPT_VIEW_PERMISSIONS=["*"] does NOT apply here.
        """
        self.add_permissions("extras.run_job")
        for run_url in self.run_urls:
            response = self.client.get(run_url)
            self.assertBodyContains(response, "TestPassJob")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_run_with_permission_modal(self):
        """
        Get view with appropriate global permissions.

        Note that this view is conditional on run_job permission, not view_job permission,
        so EXEMPT_VIEW_PERMISSIONS=["*"] does NOT apply here.
        """
        self.add_permissions("extras.run_job")

        for run_url in self.run_urls:
            response = self.client.post(
                run_url,
                data={
                    "render_job_form": True,
                },
                HTTP_HX_REQUEST="true",
            )
            self.assertBodyContains(response, "TestPassJob")
            self.assertBodyContains(response, "Show Advanced Settings")
            self.assertBodyContains(response, "Run Job Now")
            self.assertIn("HX-Request", response.get("Vary", ""))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_get_run_with_constrained_permission(self):
        """Get view with appropriate object-based permissions."""
        obj_perm = ObjectPermission(
            name="Job permission",
            constraints={"module_name": self.test_pass.module_name},
            actions=["run"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))

        # Try GET with a permitted object
        for run_url in self.run_urls:
            self.assertHttpStatus(self.client.get(run_url), 200, msg=run_url)

        # Try GET with a non-permitted object
        for run_url in self.extra_run_urls:
            self.assertHttpStatus(self.client.get(run_url), 404, msg=run_url)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_without_permission(self):
        for run_url in self.run_urls:
            self.assertHttpStatus(self.client.post(run_url), 403, msg=run_url)

    def test_run_missing_schedule(self):
        self.add_permissions("extras.run_job")

        for run_url in self.run_urls:
            response = self.client.post(run_url)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(errors, ["_schedule_type: This field is required."])

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=0)
    def test_run_now_no_worker(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        for run_url in self.run_urls:
            response = self.client.post(run_url, self.data_run_immediately, follow=True)

            result = JobResult.objects.latest()
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))
            self.assertBodyContains(response, "No celery workers found")

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        for run_url in self.run_urls:
            response = self.client.post(run_url, self.data_run_immediately)

            result = JobResult.objects.latest()
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_modal(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        for run_url in self.run_urls:
            response = self.client.post(
                run_url, self.data_run_immediately, headers={"HX-Request": "true", "HX-Trigger": "job-form-modal"}
            )

            self.assertHttpStatus(response, 200)
            content = response.content.decode(response.charset)
            result = JobResult.objects.latest()
            self.assertIn(str(result.pk), content)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_modal_requested_by_payload(self, _):
        """A caller that never opened the form can still ask for the modal, by saying so in the payload.

        The modal's own submit identifies itself by the id of the form making the request. A single-click
        action -- an Export Template row in a list view's menu, say -- carries every input the Job needs
        and so posts from a button of its own, which no `HX-Trigger` would identify; it sets
        `job_form_modal` instead, and wants the same progress-and-result modal back.
        """
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        for run_url in self.run_urls:
            response = self.client.post(
                run_url,
                data={**self.data_run_immediately, "job_form_modal": True},
                headers={"HX-Request": "true"},
            )

            self.assertHttpStatus(response, 200)
            content = response.content.decode(response.charset)
            result = JobResult.objects.latest()
            self.assertIn(str(result.pk), content)
            self.assertIn("Job Status", content)  # the result modal, not a redirect or the form

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_render_job_form_modal_scheduling_resolved_from_registered_button(self):
        """The schedule form is rendered based on the registered _JobModalButton, never the POST payload."""
        self.add_permissions("extras.run_job")

        button = _JobModalButton(
            weight=100,
            label="Schedule Job",
            class_path=self.test_pass.class_path,
            button_id="test_render_modal_scheduling_button",
            enable_scheduling=True,
        )
        self.addCleanup(lambda: registry["job_modal_buttons"].pop(button.button_id, None))

        for run_url in self.run_urls:
            # The registered button enables scheduling even though the POST payload doesn't set enable_scheduling.
            response = self.client.post(
                run_url,
                data={"render_job_form": True, "job_modal_button": button.button_id},
                HTTP_HX_REQUEST="true",
            )
            self.assertHttpStatus(response, 200, msg=run_url)
            content = response.content.decode(response.charset)
            self.assertIn("id__schedule_type", content, msg=run_url)
            self.assertIn("Schedule name", content, msg=run_url)

            # A raw enable_scheduling POST value with no registered button must NOT render the schedule form.
            response = self.client.post(
                run_url,
                data={"render_job_form": True, "enable_scheduling": "true"},
                HTTP_HX_REQUEST="true",
            )
            self.assertHttpStatus(response, 200, msg=run_url)
            content = response.content.decode(response.charset)
            self.assertNotIn("id__schedule_type", content, msg=run_url)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_schedule_job_via_modal_closes_modal_and_queues_message(self, _):
        """Submitting a future-scheduled job via the HTMX modal closes the modal and queues a success message."""
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        start_time = timezone.now() + timedelta(minutes=5)
        data = {
            "_schedule_type": "future",
            "_schedule_name": "modal-scheduled-test",
            "_schedule_start_time": str(start_time),
            "enable_scheduling": "true",
        }

        for i, run_url in enumerate(self.run_urls):
            data["_schedule_name"] = f"modal-scheduled-test-{i}"
            response = self.client.post(
                run_url,
                data,
                headers={"HX-Request": "true", "HX-Trigger": "job-form-modal"},
            )
            self.assertHttpStatus(response, 200, msg=run_url)
            content = response.content.decode(response.charset)
            # The response should close the modal and refresh the header messages (not a redirect).
            self.assertIn("refreshMessages", content, msg=run_url)
            # A ScheduledJob record must have been created.
            self.assertTrue(
                ScheduledJob.objects.filter(name=data["_schedule_name"]).exists(),
                msg=run_url,
            )
            # The queued success message is rendered into the header messages on refresh.
            messages_response = self.client.get(reverse("messages"), headers={"HX-Request": "true"})
            messages_content = messages_response.content.decode(messages_response.charset)
            self.assertIn("successfully scheduled", messages_content, msg=run_url)
            self.assertIn("View Scheduled Job", messages_content, msg=run_url)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_approval_workflow_via_modal_closes_modal_and_queues_message(self, _):
        """Submitting a job that requires approval via the HTMX modal closes the modal and queues a success message."""
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition Modal",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
            model_constraints={"job_model__name": self.test_pass.name},
        )
        data = {
            "_schedule_type": "immediately",
            "enable_scheduling": "true",
        }

        for run_url in self.run_urls:
            response = self.client.post(
                run_url,
                data,
                headers={"HX-Request": "true", "HX-Trigger": "job-form-modal"},
            )
            self.assertHttpStatus(response, 200, msg=run_url)
            content = response.content.decode(response.charset)
            # The response should close the modal and refresh the header messages (not a redirect).
            self.assertIn("refreshMessages", content, msg=run_url)
            # The queued success message is rendered into the header messages on refresh.
            messages_response = self.client.get(reverse("messages"), headers={"HX-Request": "true"})
            messages_content = messages_response.content.decode(messages_response.charset)
            self.assertIn("submitted for approval", messages_content, msg=run_url)
            self.assertIn("View Approval Request", messages_content, msg=run_url)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_constrained_permissions(self, _):
        obj_perm = ObjectPermission(
            name="Job permission",
            constraints={"module_name": self.test_pass.module_name},
            actions=["run"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))

        self.add_permissions("extras.view_jobresult")

        # Try POST with a permitted object
        for run_url in self.run_urls:
            response = self.client.post(run_url, self.data_run_immediately)

            result = JobResult.objects.latest()
            self.assertIsNotNone(result, msg=run_url)
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))

        # Try POST with a non-permitted object
        for run_url in self.extra_run_urls:
            self.assertHttpStatus(self.client.post(run_url, self.data_run_immediately), 404, msg=run_url)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_not_installed(self, _):
        self.add_permissions("extras.run_job")

        for run_url in (
            reverse("extras:job_run_by_class_path", kwargs={"class_path": self.test_not_installed.class_path}),
            reverse("extras:job_run", kwargs={"pk": self.test_not_installed.pk}),
        ):
            response = self.client.post(run_url, self.data_run_immediately)
            self.assertBodyContains(response, "Job is not presently installed")

            self.assertFalse(JobResult.objects.filter(name=self.test_not_installed.name).exists())

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_not_enabled(self, _):
        self.add_permissions("extras.run_job")

        for run_url in (
            reverse("extras:job_run_by_class_path", kwargs={"class_path": "fail.TestFailJob"}),
            reverse("extras:job_run", kwargs={"pk": Job.objects.get(job_class_name="TestFailJob").pk}),
        ):
            response = self.client.post(run_url, self.data_run_immediately)
            self.assertBodyContains(response, "Job is not enabled to be run")
            self.assertFalse(JobResult.objects.filter(name="fail.TestFailJob").exists())

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    @mock.patch("nautobot.extras.views.ScheduledJob.create_schedule")
    def test_schedule_job_validation_error_shows_on_page(self, mock_create_schedule, _):
        """A ValidationError raised while scheduling is surfaced on the page instead of raising a 500."""
        mock_create_schedule.side_effect = ValidationError("Invalid schedule parameters")
        self.add_permissions("extras.run_job")

        start_time = timezone.now() + timedelta(minutes=5)
        data = {
            "_schedule_type": "future",
            "_schedule_name": "validation-error-test",
            "_schedule_start_time": str(start_time),
        }

        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)
            self.assertBodyContains(response, "Unable to run or schedule job: Invalid schedule parameters")
            self.assertFalse(ScheduledJob.objects.filter(name="validation-error-test").exists(), msg=run_url)

    def test_run_now_missing_args(self):
        self.add_permissions("extras.run_job")

        for run_url in self.extra_run_urls:
            response = self.client.post(run_url, self.data_run_immediately)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(errors, ["var: This field is required."])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_now_with_unviewable_object_var(self, _):
        """An object variable can't be given an object the user may not view, though the form can be crafted to."""
        job_model = Job.objects.get_for_class_path("object_vars.TestObjectVars")
        job_model.enabled = True
        job_model.validated_save()
        visible_role = Role.objects.create(name="Visible Job Role")
        hidden_role = Role.objects.create(name="Hidden Job Role")
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_role", constraints={"name": visible_role.name})

        data = {**self.data_run_immediately, "role": hidden_role.pk, "roles": [visible_role.pk]}
        job_result_count = JobResult.objects.filter(job_model=job_model).count()
        response = self.client.post(reverse("extras:job_run", kwargs={"pk": job_model.pk}), data)
        self.assertHttpStatus(response, 200)
        errors = extract_form_failures(response.content.decode(response.charset))
        self.assertEqual(errors, ["role: Select a valid choice. That choice is not one of the available choices."])
        self.assertEqual(JobResult.objects.filter(job_model=job_model).count(), job_result_count)

    def test_run_object_vars_embedded_search_only_outside_modal(self):
        """Object variables get an embedded-search button, never an embedded-create one, and neither in a Job modal."""
        job_model = Job.objects.get_for_class_path("object_vars.TestObjectVars")
        job_model.enabled = True
        job_model.validated_save()
        # Embedded create would otherwise render, since the user is allowed to create the related objects.
        self.add_permissions("extras.run_job", "extras.add_role")
        run_url = reverse("extras:job_run", kwargs={"pk": job_model.pk})
        search_button = f'hx-get="{reverse("search_content_type", kwargs={"content_type": "extras.role"})}'
        create_button = f'hx-get="{reverse("extras:role_add")}'
        htmx_modal_headers = {"HX-Request": "true", "HX-Trigger": "job-form-modal"}

        # Each submission lacks the required `role`, so the view re-renders the form rather than running the Job.
        cases = (
            ("job form page", lambda: self.client.get(run_url), True),
            ("job form page with errors", lambda: self.client.post(run_url, self.data_run_immediately), True),
            (
                "job modal",
                lambda: self.client.post(run_url, {"render_job_form": True}, headers=htmx_modal_headers),
                False,
            ),
            (
                "job modal with errors",
                lambda: self.client.post(
                    run_url, {**self.data_run_immediately, "job_form_modal": True}, headers=htmx_modal_headers
                ),
                False,
            ),
        )
        for label, get_response, expect_search in cases:
            with self.subTest(label):
                response = get_response()
                self.assertHttpStatus(response, 200)
                content = response.content.decode(response.charset)
                self.assertEqual(content.count(search_button), 2 if expect_search else 0)
                self.assertNotIn(create_button, content)
                if expect_search:
                    # The modal that the search button opens.
                    self.assertIn('id="embedded_action_modal"', content)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    @mock.patch("nautobot.extras.models.mixins.ApprovableModelMixin.begin_approval_workflow")
    def test_immediate_job_run_with_args_no_trigger_approval(self, mock_begin_approval_workflow, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        data = {
            "_schedule_type": "immediately",
            "var": "12",
        }

        for run_url in self.extra_run_urls:
            response = self.client.post(run_url, data)

            result = JobResult.objects.latest()
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))

    def test_rerun_job(self):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        job_queue = JobQueue.objects.create(name="uniquequeue", queue_type=JobQueueTypeChoices.TYPE_CELERY)
        job_celery_kwargs = {
            "nautobot_job_job_model_id": self.test_required_args.id,
            "nautobot_job_profile": True,
            "nautobot_job_ignore_singleton_lock": True,
            "nautobot_job_console_log": True,
            "nautobot_job_user_id": self.user.id,
            "queue": job_queue.name,
        }
        self.test_required_args.job_queues.set([job_queue])
        self.test_required_args.is_singleton_override = True
        self.test_required_args.has_sensitive_variables_override = True
        self.test_required_args.is_singleton = True
        self.test_required_args.has_sensitive_variables = False
        self.test_required_args.validated_save()
        previous_result = JobResult.objects.create(
            job_model=self.test_required_args,
            user=self.user,
            task_kwargs={"var": "456"},
            celery_kwargs=job_celery_kwargs,
        )

        run_url = reverse("extras:job_run", kwargs={"pk": self.test_required_args.pk})
        response = self.client.get(f"{run_url}?kwargs_from_job_result={previous_result.pk!s}")
        content = extract_page_body(response.content.decode(response.charset))
        self.assertInHTML(f'<option value="{job_queue.pk}" selected>{job_queue}</option>', content)
        self.assertInHTML(
            '<input type="text" name="var" value="456" class="form-control" required id="id_var">',
            content,
        )
        self.assertInHTML('<input type="hidden" name="_profile" value="True" id="id__profile">', content)
        self.assertInHTML(
            '<input type="checkbox" name="_ignore_singleton_lock" class="form-check-input" aria-describedby="id__ignore_singleton_lock_helptext" id="id__ignore_singleton_lock" checked>',
            content,
        )
        self.assertInHTML(
            (
                '<input type="checkbox" name="_console_log" '
                'class="form-check-input" '
                'aria-describedby="id__console_log_helptext" '
                'id="id__console_log" checked>'
            ),
            content,
        )

    def test_rerun_prefill_requires_view_permission_on_job_result(self):
        other_user = User.objects.create(username="Rerun Prefill Owner", is_active=True)
        permitted_result = JobResult.objects.create(
            job_model=self.test_required_args, user=self.user, task_kwargs={"var": "permitted-input"}
        )
        hidden_result = JobResult.objects.create(
            job_model=self.test_required_args, user=other_user, task_kwargs={"var": "hidden-input"}
        )
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult", constraints={"pk": str(permitted_result.pk)})
        run_url = reverse("extras:job_run", kwargs={"pk": self.test_required_args.pk})

        for job_result, prefilled_value, permitted in (
            (hidden_result, "hidden-input", False),
            (permitted_result, "permitted-input", True),
        ):
            with self.subTest(job_result=prefilled_value):
                response = self.client.get(f"{run_url}?kwargs_from_job_result={job_result.pk}")
                self.assertHttpStatus(response, 200)
                self.assertEqual(prefilled_value in response.content.decode(response.charset), permitted)

    def test_rerun_job_restores_queue_for_all_queue_types(self):
        """Verify rerun restores selected queue regardless of queue type."""

        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        run_url = reverse(
            "extras:job_run",
            kwargs={"pk": self.test_required_args.pk},
        )

        self.test_required_args.is_singleton_override = True
        self.test_required_args.has_sensitive_variables_override = True
        self.test_required_args.is_singleton = True
        self.test_required_args.has_sensitive_variables = False
        self.test_required_args.validated_save()

        for queue_type in JobQueueTypeChoices.values():
            with self.subTest(queue_type=queue_type):
                job_queue = JobQueue.objects.create(
                    name=f"queue-{queue_type}",
                    queue_type=queue_type,
                )

                self.test_required_args.job_queues.set([job_queue])

                previous_result = JobResult.objects.create(
                    job_model=self.test_required_args,
                    user=self.user,
                    task_kwargs={"var": "456"},
                    celery_kwargs={
                        "queue": job_queue.name,
                    },
                )

                response = self.client.get(f"{run_url}?kwargs_from_job_result={previous_result.pk!s}")

                self.assertEqual(response.status_code, 200)

                content = extract_page_body(response.content.decode(response.charset))

                self.assertInHTML(
                    f'<option value="{job_queue.pk}" selected>{job_queue}</option>',
                    content,
                )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_later_missing_name(self, _):
        self.add_permissions("extras.run_job")

        data = {
            "_schedule_type": "future",
        }

        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(errors, ["_schedule_name: Please provide a name for the job schedule."])

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_later_missing_date(self, _):
        self.add_permissions("extras.run_job")

        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
        }

        for i, run_url in enumerate(self.run_urls):
            data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(
                errors,
                [
                    "_schedule_start_time: Please enter a valid date and time greater than or equal to the current date and time."
                ],
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_later_date_passed(self, _):
        self.add_permissions("extras.run_job")

        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(timezone.now() - timedelta(minutes=1)),
        }

        for i, run_url in enumerate(self.run_urls):
            data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(
                errors,
                [
                    "_schedule_start_time: Please enter a valid date and time greater than or equal to the current date and time."
                ],
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    @mock.patch("nautobot.extras.models.mixins.ApprovableModelMixin.begin_approval_workflow")
    def test_run_later_triggers_approval_workflow(self, mock_begin_approval_workflow, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        start_time = timezone.now() + timedelta(minutes=1)
        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(start_time),
        }

        for i, run_url in enumerate(self.run_urls):
            data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            self.assertRedirects(response, reverse("extras:scheduledjob_list"))

            scheduled = ScheduledJob.objects.get(name=f"test {i}")
            self.assertEqual(scheduled.start_time, start_time)
        mock_begin_approval_workflow.assert_called()

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_job_with_sensitive_variables_for_future(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        self.test_pass.has_sensitive_variables = True
        self.test_pass.has_sensitive_variables_override = True
        self.test_pass.validated_save()

        start_time = timezone.now() + timedelta(minutes=1)
        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(start_time),
        }
        for i, run_url in enumerate(self.run_urls):
            data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            self.assertBodyContains(response, "Unable to schedule job: Job may have sensitive input variables.")

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_job_with_invalid_task_queue(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        self.test_pass.task_queues = []
        self.test_pass.job_queues_override = True
        self.test_pass.validated_save()
        job_queue = JobQueue.objects.create(name="invalid", queue_type=JobQueueTypeChoices.TYPE_CELERY)
        data = {
            "_schedule_type": "immediately",
            "_job_queue": job_queue.pk,
        }

        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)

            errors = extract_form_failures(response.content.decode(response.charset))
            self.assertEqual(
                errors,
                ["_job_queue: Select a valid choice. That choice is not one of the available choices."],
            )

    @mock.patch("nautobot.extras.views.get_kubernetes_job_manifest", return_value=None)
    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_job_kubernetes_queue_no_manifest(self, _, __):
        """POST run with Kubernetes queue selected but no manifest shows error and does not run."""
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        k8s_queue = JobQueue.objects.create(
            name="k8s-no-manifest",
            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
        )
        self.test_pass.job_queues.add(k8s_queue)
        initial_result_count = JobResult.objects.count()
        data = {
            "_schedule_type": "immediately",
            "_job_queue": k8s_queue.pk,
        }

        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            self.assertHttpStatus(response, 200, msg=run_url)
            self.assertBodyContains(response, "Unable to retrieve a Kubernetes job manifest for this job queue.")

        self.assertEqual(JobResult.objects.count(), initial_result_count)

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_job_with_sensitive_variables_and_approval_workflow_defined(self, _):
        ApprovalWorkflowDefinition.objects.create(
            name="Test Approval Workflow Definition 1",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        self.test_pass.has_sensitive_variables = True
        self.test_pass.save()

        data = {
            "_schedule_type": "immediately",
        }
        for run_url in self.run_urls:
            # Assert error message shows after post
            response = self.client.post(run_url, data)
            self.assertBodyContains(
                response,
                "Unable to run or schedule job: "
                "This job is flagged as possibly having sensitive variables but also has an applicable approval workflow definition."
                "Modify or remove the approval workflow definition or modify the job to set `has_sensitive_variables` to False.",
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_immediate_job_triggers_approval_workflow_if_defined(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")
        self.add_permissions("extras.view_approvalworkflow")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )
        data = {
            "_schedule_type": "immediately",
        }
        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertEqual(scheduled_job.interval, JobExecutionType.TYPE_FUTURE)
            self.assertRedirects(
                response,
                reverse("extras:scheduledjob_approvalworkflow", args=[scheduled_job.pk]),
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_scheduled_job_triggers_approval_workflow_if_defined(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")
        self.add_permissions("extras.view_approvalworkflow")

        workflow = ApprovalWorkflowDefinition(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
            model_constraints={"job_model__name": self.test_pass.name},
        )
        workflow.validated_save()
        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(timezone.now() + timedelta(minutes=1)),
        }

        for i, run_url in enumerate(self.run_urls):
            with self.subTest(run_url=run_url):
                if "_schedule_name" in data:
                    data["_schedule_name"] = f"test {i}"
                response = self.client.post(run_url, data)
                scheduled_job = ScheduledJob.objects.last()
                self.assertRedirects(
                    response,
                    reverse("extras:scheduledjob_approvalworkflow", args=[scheduled_job.pk]),
                )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_scheduled_job_with_no_approval_workflow_defined(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(timezone.now() + timedelta(minutes=1)),
        }

        for i, run_url in enumerate(self.run_urls):
            if "_schedule_name" in data:
                data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertRedirects(response, reverse("extras:scheduledjob_list"))
            self.assertFalse(scheduled_job.associated_approval_workflows.exists())

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_immediate_job_with_no_approval_workflow_definded(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        data = {
            "_schedule_type": "immediately",
        }

        for run_url in self.run_urls:
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertIsNone(scheduled_job)
            result = JobResult.objects.latest()
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_dryrun_immediate_job_with_approval_workflow_definded(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        data = {
            "_schedule_type": "immediately",
            "dryrun": True,
        }
        for run_url in self.run_urls_dryrun:
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertIsNone(scheduled_job)
            result = JobResult.objects.latest()
            self.assertRedirects(response, reverse("extras:jobresult", kwargs={"pk": result.pk}))

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_dryrun_job_with_sensitive_variables_and_approval_workflow_defined(self, _):
        self.test_dryrun.has_sensitive_variables = True
        self.test_dryrun.save()

        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        data = {
            "_schedule_type": "immediately",
            "dryrun": True,
        }

        for run_url in self.run_urls_dryrun:
            # Assert error message shows after post
            response = self.client.post(run_url, data)
            self.assertBodyContains(
                response,
                "Unable to run or schedule job: "
                "This job is flagged as possibly having sensitive variables but also has an applicable approval workflow definition."
                "Modify or remove the approval workflow definition or modify the job to set `has_sensitive_variables` to False.",
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_dryrun_schedule_job_with_approval_workflow_definded(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")
        self.add_permissions("extras.view_approvalworkflow")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )
        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(timezone.now() + timedelta(minutes=1)),
            "dryrun": True,
        }

        for i, run_url in enumerate(self.run_urls_dryrun):
            if "_schedule_name" in data:
                data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertRedirects(
                response,
                reverse("extras:scheduledjob_approvalworkflow", args=[scheduled_job.pk]),
            )

    @mock.patch("nautobot.extras.views.get_worker_count", return_value=1)
    def test_run_dryrun_schedule_job_with_no_approval_workflow_definded(self, _):
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        data = {
            "_schedule_type": "future",
            "_schedule_name": "test",
            "_schedule_start_time": str(timezone.now() + timedelta(minutes=1)),
            "dryrun": True,
        }

        for i, run_url in enumerate(self.run_urls_dryrun):
            if "_schedule_name" in data:
                data["_schedule_name"] = f"test {i}"
            response = self.client.post(run_url, data)
            scheduled_job = ScheduledJob.objects.last()
            self.assertRedirects(response, reverse("extras:scheduledjob_list"))
            self.assertFalse(scheduled_job.associated_approval_workflows.exists())

    def test_job_object_change_log_view(self):
        """Assert Job change log view displays appropriate header"""
        instance = self.test_pass
        self.add_permissions("extras.view_objectchange", "extras.view_job")
        response = self.client.get(instance.get_changelog_url())
        self.assertBodyContains(response, f"{instance}")
        changelog_table = '<thead><tr><th scope="col">Time</th><th scope="col">User name</th><th scope="col">Action</th><th scope="col">Type</th><th scope="col">Object</th><th scope="col">Request ID</th></tr></thead>'
        self.assertBodyContains(response, changelog_table, html=True)


class JobButtonTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    model = JobButton

    @classmethod
    def setUpTestData(cls):
        jbr_simple = Job.objects.get(job_class_name="TestJobButtonReceiverSimple")
        jbr_simple.enabled = True
        jbr_simple.save()
        jbr_complex = Job.objects.get(job_class_name="TestJobButtonReceiverComplex")
        jbr_complex.enabled = True
        jbr_complex.save()

        job_buttons = (
            JobButton.objects.create(
                name="JobButton1",
                text="JobButton1",
                job=jbr_simple,
                confirmation=True,
            ),
            JobButton.objects.create(
                name="JobButton2",
                text="JobButton2",
                job=jbr_simple,
                confirmation=False,
            ),
            JobButton.objects.create(
                name="JobButton3",
                text="JobButton3",
                job=jbr_complex,
                confirmation=True,
                weight=50,
            ),
        )

        location_ct = ContentType.objects.get_for_model(Location)
        for jb in job_buttons:
            jb.content_types.set([location_ct])

        cls.form_data = {
            "content_types": [location_ct.pk],
            "name": "jobbutton-4",
            "text": "jobbutton text 4",
            "job": jbr_complex.pk,
            "weight": 100,
            "button_class": "default",
            "confirmation": False,
        }


class JobButtonRenderingTestCase(TestCase):
    """Tests for the rendering of JobButtons, distinct from tests of the JobButton views themselves."""

    user_permissions = ["dcim.view_locationtype"]

    def setUp(self):
        super().setUp()
        self.job = Job.objects.get(job_class_name="TestJobButtonReceiverSimple")
        self.job.enabled = True
        self.job.save()

        self.job_button_1 = JobButton(
            name="JobButton 1",
            text="JobButton {{ obj.name }}",
            job=self.job,
            confirmation=False,
        )
        self.job_button_1.validated_save()
        self.job_button_1.content_types.add(ContentType.objects.get_for_model(LocationType))

        job_2 = Job.objects.get(job_class_name="TestJobButtonReceiverComplex")
        job_2.enabled = True
        job_2.save()

        self.job_button_2 = JobButton(
            name="JobButton 2",
            text="Click me!",
            job=job_2,
            confirmation=False,
        )
        self.job_button_2.validated_save()
        self.job_button_2.content_types.add(ContentType.objects.get_for_model(LocationType))

        self.location_type = LocationType.objects.get(name="Campus")

    def test_view_object_with_job_button(self):
        """Ensure that the job button is rendered."""
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertBodyContains(response, f"JobButton {self.location_type.name}")
        self.assertBodyContains(response, "Click me!")

    def test_task_queue_hidden_input_is_present(self):
        """
        Ensure that the job button passes the job's default job queue as a hidden form input, not its first job queue.
        """
        for queue in ["overriden_queue", "default", "priority"]:
            JobQueue.objects.get_or_create(name=queue, defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY})
        self.job.job_queues_override = True
        self.job.task_queues = ["overriden_queue", "default", "priority"]
        self.job.default_job_queue_override = True
        self.job.default_job_queue = JobQueue.objects.get(name="priority")
        self.job.save()
        # The default job queue must not be the first of the job's queues, or this test can't tell them apart.
        self.assertNotEqual(self.job.job_queues.first(), self.job.default_job_queue)

        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(
            f'<input type="hidden" name="_job_queue" value="{self.job.default_job_queue.pk}">', content, content
        )

    def test_view_object_with_unsafe_text(self):
        """Ensure that JobButton text can't be used as a vector for XSS."""
        self.job_button_1.text = '<script>alert("Hello world!")</script>'
        self.job_button_1.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)

        # Make sure grouped rendering is safe too
        self.job_button_1.group_name = '<script>alert("Goodbye")</script>'
        self.job_button_1.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)

    def test_job_button_render_error_has_tooltip(self):
        """A job button that fails to render shows its error in a tooltip on a wrapper around the disabled button."""
        self.job_button_1.text = "{{ obj | bar }}"
        self.job_button_1.validated_save()
        with self.assertRaises(Exception) as cm:
            render_jinja2(self.job_button_1.text, {"obj": self.location_type})
        error = escape(str(cm.exception))

        for group_name, wrapper_class, button_class in [
            ("", "d-inline-block", "btn btn-secondary disabled"),
            ("Jobs", "d-block", "btn btn-link dropdown-item disabled"),
        ]:
            with self.subTest(group_name=group_name):
                self.job_button_1.group_name = group_name
                self.job_button_1.validated_save()
                response = self.client.get(self.location_type.get_absolute_url(), follow=True)
                self.assertBodyContains(
                    response,
                    f'<span class="{wrapper_class}" tabindex="0" data-bs-toggle="tooltip" data-bs-title="{error}">'
                    f'<a aria-disabled="true" class="{button_class}">'
                    f'<span class="mdi mdi-alert"></span> {self.job_button_1.name}</a></span>',
                    html=True,
                )

    def test_view_object_with_unsafe_name(self):
        """Ensure that JobButton names can't be used as a vector for XSS."""
        self.job_button_1.text = "JobButton {{ obj"
        self.job_button_1.name = '<script>alert("Yo")</script>'
        self.job_button_1.validated_save()
        response = self.client.get(self.location_type.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn("<script>alert", content, content)
        self.assertIn("&lt;script&gt;alert", content, content)

    def test_render_constrained_run_permissions(self):
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": self.job_button_1.job.pk},
            actions=["run"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))

        with self.subTest("Ungrouped buttons"):
            response = self.client.get(self.location_type.get_absolute_url(), follow=True)
            self.assertEqual(response.status_code, 200)
            content = extract_page_body(response.content.decode(response.charset))
            self.assertInHTML(
                NO_CONFIRM_BUTTON.format(
                    button_id=self.job_button_1.pk,
                    button_text=f"JobButton {self.location_type.name}",
                    button_class=self.job_button_1.button_class_css_class,
                    disabled="",
                    menu_item="",
                ),
                content,
            )
            self.assertInHTML(
                NO_CONFIRM_BUTTON.format(
                    button_id=self.job_button_2.pk,
                    button_text="Click me!",
                    button_class=self.job_button_2.button_class_css_class,
                    disabled="disabled",
                    menu_item="",
                ),
                content,
            )

        with self.subTest("Grouped buttons"):
            self.job_button_1.group_name = "Grouping"
            self.job_button_1.validated_save()
            self.job_button_2.group_name = "Grouping"
            self.job_button_2.validated_save()

            response = self.client.get(self.location_type.get_absolute_url(), follow=True)
            self.assertEqual(response.status_code, 200)
            content = extract_page_body(response.content.decode(response.charset))
            self.assertInHTML(
                "<li>"
                + NO_CONFIRM_BUTTON.format(
                    button_id=self.job_button_1.pk,
                    button_text=f"JobButton {self.location_type.name}",
                    button_class="link",
                    disabled="",
                    menu_item="dropdown-item",
                )
                + "</li>",
                content,
            )
            self.assertInHTML(
                "<li>"
                + NO_CONFIRM_BUTTON.format(
                    button_id=self.job_button_2.pk,
                    button_text="Click me!",
                    button_class="link",
                    disabled="disabled",
                    menu_item="dropdown-item",
                )
                + "</li>",
                content,
            )


@tag("example_app")
class JobCustomTemplateTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Job model objects are automatically created during database migrations

        # But we do need to make sure the ones we're testing are flagged appropriately
        cls.example_job = Job.objects.get(job_class_name="ExampleCustomFormJob")
        cls.example_job.enabled = True
        cls.example_job.save()

        cls.run_url = reverse("extras:job_run", kwargs={"pk": cls.example_job.pk})

    def test_rendering_custom_template(self):
        self.assertIsNotNone(self.example_job.job_class)
        obj_perm = ObjectPermission(name="Test permission", actions=["view", "run"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))
        with self.assertTemplateUsed("example_app/custom_job_form.html"):
            self.client.get(self.run_url)


class JobHookTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = JobHook

    @classmethod
    def setUpTestData(cls):
        # Get valid job from registered job modules
        module = "job_hook_receiver"
        name = "TestJobHookReceiverLog"
        _job_class, job = get_job_class_and_model(module, name)

        # Create content type for Job Hooks
        obj_type = ContentType.objects.get_for_model(ConsolePort)
        device_ct = ContentType.objects.get_for_model(Device)
        ipaddress_ct = ContentType.objects.get_for_model(IPAddress)
        prefix_ct = ContentType.objects.get_for_model(Prefix)

        # Create JobHook instances
        cls.job_hooks = (
            JobHook(
                name="jobhook-1",
                enabled=True,
                job=job,
                type_create=True,
            ),
            JobHook(
                name="jobhook-2",
                enabled=True,
                job=job,
                type_update=True,
            ),
            JobHook(
                name="jobhook-3",
                enabled=True,
                job=job,
                type_delete=True,
            ),
        )

        for job_hook in cls.job_hooks:
            job_hook.save()
            job_hook.content_types.set([obj_type])  # Set after save

        # Form data for create test
        cls.form_data = {
            "name": "jobhook-4",
            "content_types": [device_ct.pk],  # Use int PK
            "enabled": True,
            "type_create": True,
            "type_update": False,
            "type_delete": False,
            "job": job.pk,
        }

        # Bulk edit data
        cls.bulk_edit_data = {
            "enabled": False,
            "type_create": True,  # Make sure these change values
            "type_update": True,
            "type_delete": True,
            "add_content_types": [ipaddress_ct.pk, prefix_ct.pk],
            "remove_content_types": [device_ct.pk],
        }

    def test_a_job_hook_naming_a_field_not_offered_is_refused(self):
        self.add_permissions("extras.add_jobhook", "extras.view_job")
        refused = {"type": "preset", "preset": "field_changed", "values": {"field": "unknown_field"}, "negate": False}
        data = {**post_data(self.form_data), "conditions": json.dumps([refused])}
        response = self.client.post(self._get_url("add"), data=data)
        self.assertHttpStatus(response, 200)
        self.assertIn(
            "Condition 1: Preset `field_changed`. Parameter `field` names `unknown_field`, "
            "which is not a field that can be referenced in a condition for the chosen content types.",
            extract_page_body(response.content.decode(response.charset)),
        )
        self.assertFalse(self._get_queryset().filter(name="jobhook-4").exists())


# TODO: Convert to StandardTestCases.Views
class ObjectChangeTestCase(TestCase):
    user_permissions = ("extras.view_objectchange",)

    @classmethod
    def setUpTestData(cls):
        location_type = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        location = Location(name="Location 1", location_type=location_type, status=location_status)
        location.save()

        # Create three ObjectChanges
        user = User.objects.create_user(username="testuser2")
        for _ in range(1, 4):
            oc = location.to_objectchange(action=ObjectChangeActionChoices.ACTION_UPDATE)
            oc.user = user
            oc.request_id = uuid.uuid4()
            oc.save()

    def test_objectchange_list(self):
        url = reverse("extras:objectchange_list")
        params = {
            "user": User.objects.first().pk,
        }

        response = self.client.get(f"{url}?{urllib.parse.urlencode(params)}")
        self.assertHttpStatus(response, 200)

    def test_objectchange_list_filtered_by_time(self):
        """The filter form must render when bound to multi-value filter params such as `time__lte`."""
        url = reverse("extras:objectchange_list")
        saved_view = SavedView.objects.create(
            name="Object Changes Before 2099",
            owner=self.user,
            view="extras:objectchange_list",
            config={"filter_params": {"time__lte": ["2099-01-01 12:00:00"]}},
        )
        for params in (
            {"time__lte": "2099-01-01 12:00:00"},
            {"time__gte": "2000-01-01 12:00:00", "time__lte": "2099-01-01 12:00:00"},
            {"time_before": "2099-01-01 12:00:00"},
            {"saved_view": saved_view.pk},
        ):
            with self.subTest(params=params):
                response = self.client.get(f"{url}?{urllib.parse.urlencode(params)}")
                self.assertHttpStatus(response, 200)
                self.assertTrue(response.context["filter_form"].is_valid(), response.context["filter_form"].errors)

    def test_objectchange(self):
        objectchange = ObjectChange.objects.first()
        response = self.client.get(objectchange.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        # Both the `object_data` and `object_data_v2` panels are rendered, initially collapsed.
        for label, body_id in (("OBJECT DATA", "object-data"), ("OBJECT DATA V2", "object-data-v2")):
            self.assertIn(label, content)
            self.assertIn(f'<div class="collapse" id="{body_id}">', content)

    def test_objectchange_without_legacy_snapshot_omits_the_object_data_panel(self):
        """A record written with `CHANGELOG_LEGACY_OBJECT_DATA` off has only the v2 snapshot to show."""
        objectchange = ObjectChange.objects.first()
        objectchange.object_data = None
        objectchange.save()

        response = self.client.get(objectchange.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertNotIn('id="object-data"', content)
        self.assertIn('<div class="collapse" id="object-data-v2">', content)

    def test_objectchange_without_v2_snapshot_omits_the_object_data_v2_panel(self):
        """A record written before Nautobot 1.3 has only the legacy snapshot to show."""
        objectchange = ObjectChange.objects.first()
        objectchange.object_data_v2 = None
        objectchange.save()

        response = self.client.get(objectchange.get_absolute_url())
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn('<div class="collapse" id="object-data">', content)
        self.assertNotIn('id="object-data-v2"', content)


class ObjectMetadataTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    model = ObjectMetadata

    @classmethod
    def setUpTestData(cls):
        text_mdt = MetadataType.objects.create(
            name="Test Text Metadata Type",
            data_type=MetadataTypeDataTypeChoices.TYPE_TEXT,
        )
        text_mdt.content_types.set(ContentType.objects.all())

        contact_team_mdt = MetadataType.objects.create(
            name="Test Contact Or Team Metadata Type",
            data_type=MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM,
        )
        contact_team_mdt.content_types.set(ContentType.objects.all())

        location_ct = ContentType.objects.get_for_model(Location)
        prefix_ct = ContentType.objects.get_for_model(Prefix)
        device_ct = ContentType.objects.get_for_model(Device)
        ip_ct = ContentType.objects.get_for_model(IPAddress)

        ObjectMetadata.objects.create(
            metadata_type=text_mdt,
            _value="text value 1",
            scoped_fields=["name"],
            assigned_object_type=location_ct,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        ObjectMetadata.objects.create(
            metadata_type=text_mdt,
            _value="text value 2",
            scoped_fields=["description"],
            assigned_object_type=prefix_ct,
            assigned_object_id=Prefix.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        ObjectMetadata.objects.create(
            metadata_type=text_mdt,
            _value="text value 3",
            scoped_fields=["name"],
            assigned_object_type=device_ct,
            assigned_object_id=Device.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        ObjectMetadata.objects.create(
            metadata_type=text_mdt,
            _value="text value 4",
            scoped_fields=["type"],
            assigned_object_type=ip_ct,
            assigned_object_id=IPAddress.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )

        cls.contact_team_instance_with_contact = ObjectMetadata.objects.create(
            metadata_type=contact_team_mdt,
            contact=Contact.objects.first(),
            scoped_fields=["name"],
            assigned_object_type=location_ct,
            assigned_object_id=Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        cls.contact_team_instance_with_team = ObjectMetadata.objects.create(
            metadata_type=contact_team_mdt,
            team=Team.objects.first(),
            scoped_fields=["description"],
            assigned_object_type=prefix_ct,
            assigned_object_id=Prefix.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )

        target_location = Location.objects.filter(associated_object_metadata__isnull=True).last()
        cls.form_data = {
            "metadata_type": text_mdt.pk,
            "contact": None,
            "team": None,
            "assigned_object_type": location_ct.pk,
            "assigned_object_id": target_location.pk,
            "scoped_fields": "time_zone",
            "value": "new test value",
        }
        # The create view requires assigned_object_type / assigned_object_id query params on GET
        # (entry must come from the parent object's Metadata tab); stash them for test overrides.
        cls._create_url_query = f"assigned_object_type={location_ct.pk}&assigned_object_id={target_location.pk}"
        cls.update_data = {
            "scoped_fields": "status",
            "value": "updated test value",
        }
        cls.text_mdt = text_mdt
        cls.contact_team_mdt = contact_team_mdt

    def _get_queryset(self):
        return super()._get_queryset().filter(metadata_type=self.text_mdt)

    def _get_url(self, action, instance=None):
        url = super()._get_url(action, instance=instance)
        if action == "add":
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{self._create_url_query}"
        return url

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_value_column_in_list_view_rendered_correctly(self):
        instance1 = self.contact_team_instance_with_contact
        instance2 = self.contact_team_instance_with_team

        list_url = self._get_url("list") + f"?metadata_type={self.contact_team_mdt.pk}"
        response = self.client.get(list_url, headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(instance1.contact.get_absolute_url(), content, msg=content)
        self.assertIn(instance2.team.get_absolute_url(), content, msg=content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_list_objects_with_constrained_permission(self):
        instance1 = self._get_queryset().first()
        instance2 = self._get_queryset().filter(~Q(assigned_object_id=instance1.assigned_object_id)).first()

        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": instance1.pk},
            actions=["view", "add"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(instance1.assigned_object.get_absolute_url(), content, msg=content)
        self.assertNotIn(instance2.assigned_object.get_absolute_url(), content, msg=content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_view_redirects_without_query_params(self):
        """The create view requires `assigned_object_type` + `assigned_object_id` in the URL
        query string (entry is from the parent object's Metadata tab). Without them, GET should
        redirect to the list view rather than rendering a form the user can't actually use."""
        self.add_permissions("extras.add_objectmetadata")
        response = self.client.get(reverse("extras:objectmetadata_add"))
        self.assertRedirects(response, reverse("extras:objectmetadata_list"), fetch_redirect_response=False)
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            any("parent object's detail view" in m for m in messages_list),
            f"Expected redirect warning, got: {messages_list}",
        )

    def test_create_view_redirects_when_query_params_do_not_resolve(self):
        self.add_permissions("extras.add_objectmetadata")
        location_ct = ContentType.objects.get_for_model(Location)
        bogus_uuid = "00000000-0000-0000-0000-000000000000"
        nonexistent_ct_pk = str(ContentType.objects.order_by("-pk").first().pk + 9999)
        for case_name, params in [
            ("nonexistent content type", {"assigned_object_type": nonexistent_ct_pk, "assigned_object_id": bogus_uuid}),
            ("non-numeric content type", {"assigned_object_type": "not-a-number", "assigned_object_id": bogus_uuid}),
            (
                "valid CT but nonexistent object",
                {"assigned_object_type": str(location_ct.pk), "assigned_object_id": bogus_uuid},
            ),
            (
                "malformed UUID for object id",
                {"assigned_object_type": str(location_ct.pk), "assigned_object_id": "ppp"},
            ),
        ]:
            with self.subTest(case=case_name):
                with self.assertLogs("nautobot.extras.views", level="DEBUG") as captured_logs:
                    response = self.client.get(reverse("extras:objectmetadata_add"), data=params)
                self.assertRedirects(response, reverse("extras:objectmetadata_list"), fetch_redirect_response=False)
                messages_list = [str(m) for m in get_messages(response.wsgi_request)]
                self.assertTrue(
                    any("does not exist" in m for m in messages_list),
                    f"[{case_name}] expected does-not-exist warning, got: {messages_list}",
                )
                self.assertTrue(
                    any("could not resolve assigned object" in log for log in captured_logs.output),
                    f"[{case_name}] expected debug log entry, got: {captured_logs.output}",
                )

    def test_create_view_honors_return_url_on_validation_failure(self):
        self.add_permissions("extras.add_objectmetadata")
        location_ct = ContentType.objects.get_for_model(Location)
        return_url = "/dcim/devices/"  # any safe local URL
        response = self.client.get(
            reverse("extras:objectmetadata_add"),
            data={
                "assigned_object_type": str(location_ct.pk),
                "assigned_object_id": "ppp",  # malformed UUID
                "return_url": return_url,
            },
        )
        self.assertRedirects(response, return_url, fetch_redirect_response=False)

    def test_object_metadata_fields_panel_delegates_value_rendering_to_model(self):
        """The panel's render_value override delegates `_value` rendering to
        ObjectMetadata.get_value_display() so URL/Markdown/JSON/etc. produce type-appropriate output
        (per-type rendering itself is unit-tested on the model)."""
        from django.template import Context

        from nautobot.extras.views import _ObjectMetadataFieldsPanel

        panel = _ObjectMetadataFieldsPanel(
            weight=100,
            fields=["metadata_type", "_value"],
        )
        text_instance = self._get_queryset().first()
        context = Context({"object": text_instance})
        self.assertEqual(
            panel.render_value("_value", text_instance._value, context),
            text_instance.get_value_display(),
        )

    def test_object_metadata_fields_panel_hide_if_unset_drops_irrelevant_rows(self):
        """`_value`, `contact`, and `team` are listed in `hide_if_unset` on the configured panel.

        This is what makes the detail view drop the meaningless row depending on data_type:
        - For CONTACT_TEAM records, `_value` is always None and gets hidden.
        - For all other types, `contact`/`team` are always None and get hidden.
        """
        from nautobot.extras.views import ObjectMetadataUIViewSet

        panel = ObjectMetadataUIViewSet.object_detail_content.panels[0]
        self.assertIn("_value", panel.hide_if_unset)
        self.assertIn("contact", panel.hide_if_unset)
        self.assertIn("team", panel.hide_if_unset)


class RelationshipTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Relationship
    slug_source = "label"
    slugify_function = staticmethod(slugify_dashes_to_underscores)

    @classmethod
    def setUpTestData(cls):
        interface_type = ContentType.objects.get_for_model(Interface)
        device_type = ContentType.objects.get_for_model(Device)
        vlan_type = ContentType.objects.get_for_model(VLAN)
        status = Status.objects.get_for_model(Interface).first()

        Relationship(
            label="Device VLANs",
            key="device_vlans",
            type="many-to-many",
            source_type=device_type,
            destination_type=vlan_type,
        ).validated_save()
        Relationship(
            label="Primary VLAN",
            key="primary_vlan",
            type="one-to-many",
            source_type=vlan_type,
            destination_type=device_type,
        ).validated_save()
        Relationship(
            label="Primary Interface",
            type="one-to-one",
            source_type=device_type,
            destination_type=interface_type,
        ).validated_save()

        cls.form_data = {
            "label": "VLAN-to-Interface",
            "key": "vlan_to_interface",
            "type": "many-to-many",
            "source_type": vlan_type.pk,
            "source_label": "Interfaces",
            "source_hidden": False,
            "source_filter": '{"status": ["' + status.name + '"]}',
            "destination_type": interface_type.pk,
            "destination_label": "VLANs",
            "destination_hidden": True,
            "destination_filter": None,
        }
        cls.bulk_edit_data = {
            "description": "This is a relationship between VLANs and Interfaces.",
            "type": "many-to-many",
            "source_type": vlan_type.pk,
            "source_label": "Interfaces",
            "source_hidden": False,
            "source_filter": '{"status": ["' + status.name + '"]}',
            "destination_type": interface_type.pk,
            "destination_label": "VLANs",
            "destination_hidden": True,
            "destination_filter": None,
            "advanced_ui": True,
        }

        cls.slug_test_object = "Primary Interface"


class RelationshipAssociationTestCase(
    # TODO? ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    # TODO? ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    # TODO? ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    model = RelationshipAssociation

    @classmethod
    def setUpTestData(cls):
        device_type = ContentType.objects.get_for_model(Device)
        vlan_type = ContentType.objects.get_for_model(VLAN)

        # Since RelationshipAssociation.get_absolute_url() is actually the Relationship's URL,
        # we want to have separate Relationships as well to allow distinguishing between them.
        relationship_1 = Relationship(
            label="Device VLANs 1",
            key="device_vlans_1",
            type="many-to-many",
            source_type=device_type,
            destination_type=vlan_type,
        )
        relationship_2 = Relationship(
            label="Device VLANs 2",
            key="device_vlans_2",
            type="many-to-many",
            source_type=device_type,
            destination_type=vlan_type,
        )
        relationship_3 = Relationship(
            label="Device VLANs 3",
            key="device_vlans_3",
            type="many-to-many",
            source_type=device_type,
            destination_type=vlan_type,
        )
        cls.relationship = relationship_1
        relationship_1.validated_save()
        relationship_2.validated_save()
        relationship_3.validated_save()
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        location = Location.objects.first()
        devices = (
            Device.objects.create(
                name="Device 1", device_type=devicetype, role=devicerole, location=location, status=devicestatus
            ),
            Device.objects.create(
                name="Device 2", device_type=devicetype, role=devicerole, location=location, status=devicestatus
            ),
            Device.objects.create(
                name="Device 3", device_type=devicetype, role=devicerole, location=location, status=devicestatus
            ),
        )
        vlan_status = Status.objects.get_for_model(VLAN).first()
        vlan_group = VLANGroup.objects.create(name="Test VLANGroup 1")
        vlans = (
            VLAN.objects.create(vid=1, name="VLAN 1", status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(vid=2, name="VLAN 2", status=vlan_status, vlan_group=vlan_group),
            VLAN.objects.create(vid=3, name="VLAN 3", status=vlan_status, vlan_group=vlan_group),
        )

        RelationshipAssociation(
            relationship=relationship_1,
            source_type=device_type,
            source_id=devices[0].pk,
            destination_type=vlan_type,
            destination_id=vlans[0].pk,
        ).validated_save()
        RelationshipAssociation(
            relationship=relationship_2,
            source_type=device_type,
            source_id=devices[1].pk,
            destination_type=vlan_type,
            destination_id=vlans[1].pk,
        ).validated_save()
        RelationshipAssociation(
            relationship=relationship_3,
            source_type=device_type,
            source_id=devices[2].pk,
            destination_type=vlan_type,
            destination_id=vlans[2].pk,
        ).validated_save()

    def test_list_objects_with_constrained_permission(self):
        instance1, instance2 = RelationshipAssociation.objects.all()[:2]

        # Add object-level permission
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": instance1.pk},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))
        self.assertIn(instance1.source.name, content, msg=content)
        self.assertIn(instance1.destination.name, content, msg=content)
        self.assertNotIn(instance2.source.name, content, msg=content)
        self.assertNotIn(instance2.destination.name, content, msg=content)

    def test_get_object_with_advanced_relationships(self):
        device_type = ContentType.objects.get_for_model(Device)
        vlan_type = ContentType.objects.get_for_model(VLAN)
        Relationship.objects.create(
            label="Device VLANs 4",
            key="device_vlans_4",
            type="one-to-many",
            source_type=device_type,
            source_label="Device VLANs Advanced",
            destination_type=vlan_type,
            destination_label="VLANs",
            advanced_ui=True,
        )
        Relationship.objects.create(
            label="Device VLANs 5",
            key="device_vlans_5",
            type="one-to-many",
            source_type=device_type,
            source_label="Device VLANs Main",
            destination_type=vlan_type,
            destination_label="VLANs",
            advanced_ui=False,
        )

        device = Device.objects.first()
        # Add model-level permission
        self.add_permissions(f"{Device._meta.app_label}.view_{Device._meta.model_name}")
        # Try GET the main tab
        response = self.client.get(device.get_absolute_url())
        response_content = extract_page_body(response.content.decode(response.charset))
        # The relationship's source label should be in the advanced tab since advance_ui=True
        # a.k.a its index should be greater than the index of the advanced tab
        self.assertGreater(response_content.find("Device VLANs Advanced"), response_content.find('id="advanced"'))
        # The relationship's source label should not be in the advanced tab since advance_ui=False
        # a.k.a its index should be smaller than the index of the advanced tab
        self.assertGreater(response_content.find('id="advanced"'), response_content.find("Device VLANs Main"))


class StaticGroupAssociationTestCase(
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
):
    model = StaticGroupAssociation

    def test_list_objects_omits_hidden_by_default(self):
        """The list view should not by default include associations for hidden groups."""
        sga1 = StaticGroupAssociation.all_objects.filter(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga1)
        sga2 = StaticGroupAssociation.all_objects.exclude(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga2)

        self.add_permissions("extras.view_staticgroupassociation")
        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertHttpStatus(response, 200)
        content = extract_page_body(response.content.decode(response.charset))

        self.assertIn(sga1.get_absolute_url(), content, msg=content)
        self.assertNotIn(sga2.get_absolute_url(), content, msg=content)

    def test_list_objects_can_explicitly_include_hidden(self):
        """The list view can include hidden groups' associations with the correct query parameter."""
        sga1 = StaticGroupAssociation.all_objects.exclude(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga1)

        self.add_permissions("extras.view_staticgroupassociation")
        response = self.client.get(
            f"{self._get_url('list')}?dynamic_group={sga1.dynamic_group.pk}", headers={"HX-Request": "true"}
        )
        self.assertBodyContains(response, sga1.get_absolute_url())


class StatusTestCase(
    # TODO? ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = Status

    @classmethod
    def setUpTestData(cls):
        # Status objects to test.
        device_ct = ContentType.objects.get_for_model(Device)
        circuit_ct = ContentType.objects.get_for_model(Circuit)
        interface_ct = ContentType.objects.get_for_model(Interface)

        cls.form_data = {
            "name": "new_status",
            "description": "I am a new status object.",
            "color": "ffcc00",
            "content_types": [device_ct.pk],
        }

        cls.bulk_edit_data = {
            "color": "000000",
            "add_content_types": [interface_ct.pk, circuit_ct.pk],
            "remove_content_types": [device_ct.pk],
        }


class TeamTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Team

    @classmethod
    def setUpTestData(cls):
        # Teams associated with ObjectMetadata objects are protected, create some deletable teams
        Team.objects.create(name="Deletable team 1")
        Team.objects.create(name="Deletable team 2")
        Team.objects.create(name="Deletable team 3")

        cls.form_data = {
            "name": "new team",
            "phone": "555-0122",
            "email": "new-team@example.com",
            "address": "Rainbow Road, Ramus NJ",
        }
        cls.bulk_edit_data = {"address": "Carnegie Hall, New York, NY"}

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_new_team_and_assign_team_to_object(self):
        initial_team_count = Team.objects.count()
        initial_team_association_count = ContactAssociation.objects.count()
        self.add_permissions("extras.add_team")
        self.add_permissions("extras.add_contactassociation")

        # Try GET with model-level permission
        url = reverse("extras:object_team_add")
        self.assertHttpStatus(self.client.get(url), 200)
        team_associated_circuit = Circuit.objects.first()
        self.form_data["associated_object_type"] = ContentType.objects.get_for_model(Circuit).pk
        self.form_data["associated_object_id"] = team_associated_circuit.pk
        self.form_data["role"] = Role.objects.get_for_model(ContactAssociation).first().pk
        self.form_data["status"] = Status.objects.get_for_model(ContactAssociation).first().pk

        # Try POST with model-level permission
        request = {
            "path": url,
            "data": post_data(self.form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)
        self.assertEqual(initial_team_count + 1, Team.objects.count())
        self.assertEqual(initial_team_association_count + 1, ContactAssociation.objects.count())
        team = Team.objects.get(name="new team", phone="555-0122")
        self.assertEqual(team.name, "new team")
        self.assertEqual(team.phone, "555-0122")
        self.assertEqual(team.email, "new-team@example.com")
        self.assertEqual(team.address, "Rainbow Road, Ramus NJ")
        contact_association = ContactAssociation.objects.get(team=team)
        self.assertEqual(contact_association.associated_object_type.pk, self.form_data["associated_object_type"])
        self.assertEqual(contact_association.associated_object_id, self.form_data["associated_object_id"])
        self.assertEqual(contact_association.role.pk, self.form_data["role"])
        self.assertEqual(contact_association.status.pk, self.form_data["status"])


class TagTestCase(ViewTestCases.OrganizationalObjectViewTestCase):
    model = Tag

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "Tag X",
            "color": "c0c0c0",
            "comments": "Some comments",
            "content_types": [ct.id for ct in TaggableClassesQuery().as_queryset()],
        }

        cls.bulk_edit_data = {
            "color": "00ff00",
        }

    def test_create_tags_with_content_types(self):
        self.add_permissions("extras.add_tag")
        location_content_type = ContentType.objects.get_for_model(Location)

        form_data = {
            **self.form_data,
            "content_types": [location_content_type.id],
        }

        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }
        self.assertHttpStatus(self.client.post(**request), 302)

        tag_object = Tag.objects.filter(name=self.form_data["name"])
        self.assertTrue(tag_object.exists())
        self.assertEqual(tag_object[0].content_types.first(), location_content_type)

    def test_create_tags_with_invalid_content_types(self):
        self.add_permissions("extras.add_tag")
        manufacturer_content_type = ContentType.objects.get_for_model(Manufacturer)

        form_data = {
            **self.form_data,
            "content_types": [manufacturer_content_type.id],
        }

        request = {
            "path": self._get_url("add"),
            "data": post_data(form_data),
        }

        response = self.client.post(**request)
        tag_object = Tag.objects.filter(name=self.form_data["name"])
        self.assertFalse(tag_object.exists())
        self.assertBodyContains(response, "content_types: Select a valid choice")

    def test_update_tags_remove_content_type(self):
        """Test removing a tag content_type that is been tagged to a model"""
        self.add_permissions("extras.change_tag")

        tag_1 = Tag.objects.get_for_model(Location).first()
        location = Location.objects.first()
        location.tags.add(tag_1)

        form_data = {
            "name": tag_1.name,
            "color": "c0c0c0",
            "content_types": [ContentType.objects.get_for_model(Device).id],
        }

        request = {
            "path": self._get_url("edit", tag_1),
            "data": post_data(form_data),
        }

        response = self.client.post(**request)
        self.assertHttpStatus(
            response, 200, ["content_types: Unable to remove dcim.location. Dependent objects were found."]
        )


class WebhookTestCase(
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = Webhook

    @classmethod
    def setUpTestData(cls):
        webhooks = (
            Webhook(
                name="webhook-1",
                enabled=True,
                type_create=True,
                payload_url="http://test-url.com/test-1",
                http_content_type=HTTP_CONTENT_TYPE_JSON,
            ),
            Webhook(
                name="webhook-2",
                enabled=True,
                type_update=True,
                payload_url="http://test-url.com/test-2",
                http_content_type=HTTP_CONTENT_TYPE_JSON,
            ),
            Webhook(
                name="webhook-3",
                enabled=True,
                type_delete=True,
                payload_url="http://test-url.com/test-3",
                http_content_type=HTTP_CONTENT_TYPE_JSON,
            ),
        )

        obj_type = ContentType.objects.get_for_model(ConsolePort)
        device_ct = ContentType.objects.get_for_model(Device)
        ipaddress_ct = ContentType.objects.get_for_model(IPAddress)
        prefix_ct = ContentType.objects.get_for_model(Prefix)

        for webhook in webhooks:
            webhook.save()
            webhook.content_types.set([obj_type])

        cls.form_data = {
            "name": "webhook-4",
            "content_types": [obj_type.pk],
            "enabled": True,
            "type_create": True,
            "payload_url": "http://test-url.com/test-4",
            "http_method": "POST",
            "http_content_type": "application/json",
        }
        cls.bulk_edit_data = {
            "enabled": False,
            "type_create": True,
            "type_update": True,
            "type_delete": False,
            "payload_url": "http://test-url.com/test-4",
            "http_method": "POST",
            "http_content_type": "application/json",
            "additional_headers": "Authorization: Token abc123\nX-Custom-Header: ExampleValue",
            "body_template": '{"event": "{{ event }}", "data": {{ data | tojson }}}',
            "secret": "my-secret-key",
            "ssl_verification": True,
            "ca_file_path": "/etc/ssl/certs/ca-certificates.crt",
            "add_content_types": [ipaddress_ct.pk, prefix_ct.pk],
            "remove_content_types": [device_ct.pk],
        }
        cls.condition = {
            "type": "preset",
            "preset": "field_compare",
            "values": {"field": "name", "operator": "contains", "value": "console"},
            "negate": False,
        }

    def form_data_with(self, conditions, **overrides):
        """`conditions` is a JSON textarea, so it is posted as text rather than through `post_data`."""
        return {**post_data(self.form_data), "conditions": json.dumps(conditions), **overrides}

    def test_a_webhook_is_created_with_the_conditions_that_were_typed(self):
        self.add_permissions("extras.add_webhook")
        response = self.client.post(self._get_url("add"), data=self.form_data_with([self.condition]))
        self.assertHttpStatus(response, 302)
        self.assertEqual(self._get_queryset().get(name="webhook-4").conditions, [self.condition])

    def test_a_webhook_is_created_with_no_conditions_when_none_were_typed(self):
        """An empty list means the webhook fires for every change of its object types."""
        self.add_permissions("extras.add_webhook")
        self.client.post(self._get_url("add"), data=self.form_data_with([]))
        self.assertEqual(self._get_queryset().get(name="webhook-4").conditions, [])

    def test_the_conditions_of_a_webhook_can_be_changed(self):
        self.add_permissions("extras.change_webhook")
        instance = self._get_queryset().first()
        instance.conditions = [self.condition]
        instance.validated_save()
        changed = {**self.condition, "negate": True}
        response = self.client.post(
            self._get_url("edit", instance), data=self.form_data_with([changed], name=instance.name)
        )
        self.assertHttpStatus(response, 302)
        instance.refresh_from_db()
        self.assertEqual(instance.conditions, [changed])

    def test_a_webhook_naming_an_unknown_preset_is_refused(self):
        """`validate_conditions` names the row, because the reader has no row in front of them."""
        self.add_permissions("extras.add_webhook")
        refused = {"type": "preset", "preset": "no_such_preset", "values": {}}
        response = self.client.post(self._get_url("add"), data=self.form_data_with([refused]))
        self.assertHttpStatus(response, 200)
        self.assertIn(
            "Condition 1: Unknown condition preset `no_such_preset`.",
            extract_page_body(response.content.decode(response.charset)),
        )
        self.assertFalse(self._get_queryset().filter(name="webhook-4").exists())

    def test_a_webhook_naming_a_field_not_offered_is_refused(self):
        """The editor shows such a field as `—`, so the save says why rather than storing what no row can show."""
        self.add_permissions("extras.add_webhook")
        refused = {"type": "preset", "preset": "field_changed", "values": {"field": "unknown_field"}, "negate": False}
        response = self.client.post(self._get_url("add"), data=self.form_data_with([refused]))
        self.assertHttpStatus(response, 200)
        self.assertIn(
            "Condition 1: Preset `field_changed`. Parameter `field` names `unknown_field`, "
            "which is not a field that can be referenced in a condition for the chosen content types.",
            extract_page_body(response.content.decode(response.charset)),
        )
        self.assertFalse(self._get_queryset().filter(name="webhook-4").exists())

    def test_the_detail_view_shows_the_stored_conditions(self):
        """The panel renders the field as JSON, so what is read back is what was stored."""
        self.add_permissions("extras.view_webhook")
        instance = self._get_queryset().first()
        instance.conditions = [self.condition]
        instance.validated_save()
        response = self.client.get(instance.get_absolute_url())
        self.assertHttpStatus(response, 200)
        body = extract_page_body(response.content.decode(response.charset))
        for shown in ("field_compare", "contains", "console"):
            with self.subTest(shown):
                self.assertIn(shown, body)


class RoleTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = Role

    @classmethod
    def setUpTestData(cls):
        # Role objects to test.
        device_ct = ContentType.objects.get_for_model(Device)
        ipaddress_ct = ContentType.objects.get_for_model(IPAddress)
        ipaddressrange_ct = ContentType.objects.get_for_model(IPAddressRange)
        prefix_ct = ContentType.objects.get_for_model(Prefix)

        cls.form_data = {
            "name": "New Role",
            "description": "I am a new role object.",
            "color": ColorChoices.COLOR_GREY,
            "content_types": [device_ct.pk],
        }

        cls.bulk_edit_data = {
            "color": "000000",
            "description": "I used to be a new role object.",
            "weight": 255,
            "add_content_types": [ipaddress_ct.pk, prefix_ct.pk, ipaddressrange_ct.pk],
            "remove_content_types": [device_ct.pk],
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_view_with_content_types(self):
        """
        Check that the expected panel headings are rendered and unexpected panel headings are not rendered
        """
        eligible_ct_model_classes = RoleModelsQuery().list_subclasses()
        for instance in self._get_queryset().all():
            response = self.client.get(instance.get_absolute_url())
            response_body = extract_page_body(response.content.decode(response.charset))
            role_content_types = instance.content_types.all()
            for model_class in eligible_ct_model_classes:
                verbose_name_plural = model_class._meta.verbose_name_plural
                content_type = ContentType.objects.get_for_model(model_class)
                result = " ".join(bettertitle(elem) for elem in verbose_name_plural.split())
                # Assert tables are correctly rendered
                if content_type not in role_content_types:
                    if result == "Contact Associations":
                        # AssociationContact Table in the contact tab should be there.
                        self.assertInHTML(f"<strong>{result}</strong>", response_body)
                        # ContactAssociationTable related to this role instances in the main tab should not be there.
                        self.assertNotIn(
                            f'<strong>{result}</strong>\n            </div>\n            \n\n\n\n    <table class="table table-hover nb-table-headings">',
                            response_body,
                        )
                    else:
                        self.assertNotIn(f"<strong>{result}</strong>", response_body)
                else:
                    self.assertInHTML(f"<strong>{result}</strong>", response_body)
