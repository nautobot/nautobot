from datetime import datetime, timedelta
import tempfile
from unittest import mock, skip
from urllib.parse import urlencode
import uuid
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings, tag
from django.urls import reverse
from django.utils.timezone import make_aware, now
from rest_framework import status
from rest_framework.request import Request as DRFRequest
from rest_framework.test import APIRequestFactory, force_authenticate

from nautobot.core.choices import ColorChoices
from nautobot.core.models.fields import slugify_dashes_to_underscores
from nautobot.core.testing import APITestCase, APIViewTestCases, AssertNoRepeatedQueries
from nautobot.core.testing.utils import disable_warnings, get_deletable_objects
from nautobot.core.utils.lookup import get_route_for_model
from nautobot.core.utils.permissions import get_permission_for_model
from nautobot.dcim.models import (
    Controller,
    ControllerManagedDeviceGroup,
    Device,
    DeviceType,
    Location,
    LocationType,
    Manufacturer,
    Rack,
    RackGroup,
)
from nautobot.dcim.tests import test_views
from nautobot.extras.api.serializers import (
    ArchivedJobResultSerializer,
    ArchivedObjectChangeSerializer,
    ConfigContextSerializer,
    JobResultSerializer,
    ObjectChangeSerializer,
    RelationshipAssociationSerializer,
    SavedViewSerializer,
)
from nautobot.extras.choices import (
    ApprovalWorkflowStateChoices,
    DynamicGroupOperatorChoices,
    DynamicGroupTypeChoices,
    JobExecutionType,
    JobQueueTypeChoices,
    JobResultStatusChoices,
    LogLevelChoices,
    MetadataTypeDataTypeChoices,
    ObjectChangeActionChoices,
    ObjectChangeEventContextChoices,
    RelationshipTypeChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
    WebhookHttpMethodChoices,
)
from nautobot.extras.jobs import get_job
from nautobot.extras.jobs_cancel import CeleryStrategy, JobLiveness
from nautobot.extras.models import (
    ApprovalWorkflow,
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    ApprovalWorkflowStageResponse,
    ArchivedJobLogEntry,
    ArchivedJobResult,
    ArchivedObjectChange,
    ComputedField,
    ConfigContext,
    ConfigContextSchema,
    Contact,
    ContactAssociation,
    CustomField,
    CustomLink,
    DynamicGroup,
    DynamicGroupMembership,
    ExportTemplate,
    ExternalIntegration,
    FileProxy,
    GitRepository,
    GraphQLQuery,
    ImageAttachment,
    Job,
    JobLogEntry,
    JobQueue,
    JobQueueAssignment,
    JobResult,
    MetadataChoice,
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
from nautobot.extras.models.jobs import JobButton, JobHook
from nautobot.extras.registry import registry
from nautobot.extras.tests.constants import BIG_GRAPHQL_DEVICE_QUERY
from nautobot.extras.tests.test_relationships import RequiredRelationshipTestMixin
from nautobot.extras.utils import TaggableClassesQuery
from nautobot.ipam.models import IPAddress, IPAddressRange, Prefix, VLAN, VLANGroup
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission, Token

User = get_user_model()


class AppTest(APITestCase):
    def test_root(self):
        url = reverse("extras-api:api-root")
        response = self.client.get(f"{url}?format=api", **self.header)

        self.assertEqual(response.status_code, 200)


class ApprovalWorkflowTest(APIViewTestCases.GetObjectViewTestCase, APIViewTestCases.ListObjectsViewTestCase):
    model = ApprovalWorkflow

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create(username="user1", is_active=True)
        cls.approver_group_1 = Group.objects.create(name="Approver Group 1")
        cls.job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        cls.job_model.enabled = True
        cls.job_model.save()

        cls.scheduled_jobs = [
            ScheduledJob.objects.create(
                name=f"TessPassJob Scheduled Job {i}",
                task="pass_job.TestPassJob",
                job_model=cls.job_model,
                interval=JobExecutionType.TYPE_IMMEDIATELY,
                user=cls.user,
                start_time=now(),
            )
            for i in range(4)
        ]
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)

        cls.approval_workflow_definitions = [
            ApprovalWorkflowDefinition.objects.create(
                name=f"Test Approval Workflow {i}", model_content_type=cls.scheduledjob_ct, weight=i
            )
            for i in range(4)
        ]
        cls.approval_workflows = [
            ApprovalWorkflow.objects.create(
                approval_workflow_definition=cls.approval_workflow_definitions[i],
                object_under_review_content_type=cls.scheduledjob_ct,
                object_under_review_object_id=cls.scheduled_jobs[i].pk,
                current_state=ApprovalWorkflowStateChoices.PENDING,
            )
            for i in range(4)
        ]

    def test_cancel_workflow_anonymous(self):
        url = reverse(
            "extras-api:approvalworkflow-cancel",
            kwargs={"pk": self.approval_workflows[0].pk},
        )

        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn(
            "Authentication credentials were not provided",
            response.data["detail"],
        )

    def test_cancel_without_permissions(self):
        url = reverse(
            "extras-api:approvalworkflow-cancel",
            kwargs={"pk": self.approval_workflows[0].pk},
        )
        response = self.client.post(url, **self.header)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn(response.data["detail"], "You do not have permission to perform this action.")

    def test_cancel_not_submitter(self):
        self.add_permissions("extras.view_approvalworkflow")

        url = reverse(
            "extras-api:approvalworkflow-cancel",
            kwargs={"pk": self.approval_workflows[0].pk},
        )
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            response.data["detail"],
            "You are not permitted to cancel this workflow. This workflow can be only canceled by submitter.",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_current_state_cannot_be_modified_via_workflow_endpoint(self):
        workflow = self.approval_workflows[0]
        self.add_permissions("extras.change_approvalworkflow")
        url = reverse("extras-api:approvalworkflow-detail", kwargs={"pk": workflow.pk})

        response = self.client.patch(
            url, data={"current_state": ApprovalWorkflowStateChoices.APPROVED}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        workflow.refresh_from_db()
        self.assertEqual(workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

    def test_cancel_finished_workflow(self):
        self.add_permissions("extras.view_approvalworkflow")
        self.approval_workflows[0].current_state = ApprovalWorkflowStateChoices.APPROVED
        self.approval_workflows[0].save()

        self.assertFalse(self.approval_workflows[0].is_active)
        url = reverse(
            "extras-api:approvalworkflow-cancel",
            kwargs={"pk": self.approval_workflows[0].pk},
        )

        response = self.client.post(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data["detail"],
            "Can't cancel finished approval workflow.",
        )

    def test_cancel_workflow_success(self):
        self.add_permissions("extras.view_approvalworkflow")

        approval_workflow_stage_definitions = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=self.approval_workflow_definitions[0],
            sequence=1,
            name="Test Approval Workflow Cancel",
            min_approvers=1,
            denial_message="Stage Denial Message",
            approver_group=self.approver_group_1,
        )
        ApprovalWorkflowStage.objects.create(
            approval_workflow=self.approval_workflows[0],
            approval_workflow_stage_definition=approval_workflow_stage_definitions,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        url = reverse(
            "extras-api:approvalworkflow-cancel",
            kwargs={"pk": self.approval_workflows[0].pk},
        )
        # user it's not a part of approver group, but still can cancel approval workflow
        self.assertFalse(self.approver_group_1.user_set.filter(id=self.user.id).exists())
        # set self.user as submitter ApprovalWorkflow
        self.approval_workflows[0].user = self.user
        self.approval_workflows[0].save()

        response = self.client.post(url, data={"comments": "Cancel it"}, format="json", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)

        self.assertEqual(response.data["id"], str(self.approval_workflows[0].id))
        self.assertTrue(ApprovalWorkflowStageResponse.objects.filter(user=self.user, comments="Cancel it").exists())


class ApprovalWorkflowStageTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
):
    model = ApprovalWorkflowStage

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create(username="user1", is_active=True)
        cls.approver_group_1 = Group.objects.create(name="Approver Group 1")
        cls.job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        cls.job_model.enabled = True
        cls.job_model.save()

        cls.scheduled_jobs = [
            ScheduledJob.objects.create(
                name=f"TessPassJob Scheduled Job {i}",
                task="pass_job.TestPassJob",
                job_model=cls.job_model,
                interval=JobExecutionType.TYPE_IMMEDIATELY,
                user=cls.user,
                start_time=now(),
            )
            for i in range(4)
        ]
        cls.scheduledjob_ct = ContentType.objects.get_for_model(ScheduledJob)

        cls.approval_workflow_definitions = [
            ApprovalWorkflowDefinition.objects.create(
                name=f"Test Approval Workflow {i}", model_content_type=cls.scheduledjob_ct, weight=i
            )
            for i in range(4)
        ]
        cls.approval_workflows = [
            ApprovalWorkflow.objects.create(
                approval_workflow_definition=cls.approval_workflow_definitions[i],
                object_under_review_content_type=cls.scheduledjob_ct,
                object_under_review_object_id=cls.scheduled_jobs[i].pk,
                current_state=ApprovalWorkflowStateChoices.PENDING,
            )
            for i in range(4)
        ]
        cls.approval_workflow_stage_definitions = [
            ApprovalWorkflowStageDefinition.objects.create(
                approval_workflow_definition=cls.approval_workflow_definitions[i],
                sequence=i * 100,
                name=f"Test Approval Workflow Stage {i} Definition",
                min_approvers=1,
                denial_message="Stage Denial Message",
                approver_group=cls.approver_group_1,
            )
            for i in range(3)
        ]
        cls.approval_workflow_stages = [
            ApprovalWorkflowStage.objects.create(
                approval_workflow=cls.approval_workflows[i],
                approval_workflow_stage_definition=cls.approval_workflow_stage_definitions[i],
                state=ApprovalWorkflowStateChoices.PENDING,
            )
            for i in range(3)
        ]

        cls.approval_workflow_content_type_cases = [
            {
                "content_type": "ScheduledJob",
                "object": cls.scheduled_jobs[0],
                "workflow": cls.approval_workflows[0],
                "stage": cls.approval_workflow_stages[0],
            }
        ]

    def _test_workflow_stage_action_anonymous(self, action):
        for case in self.approval_workflow_content_type_cases:
            with self.subTest(case=case["content_type"], action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                response = self.client.post(url)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn(response.data["detail"], "'Authentication credentials were not provided.'")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_anonymous(self):
        self._test_workflow_stage_action_anonymous("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_anonymous(self):
        self._test_workflow_stage_action_anonymous("deny")

    def _test_approval_workflow_stage_action_without_permission(self, action):
        for case in self.approval_workflow_content_type_cases:
            with self.subTest(case=case["content_type"], action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                with disable_warnings("django.request"):
                    response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn(response.data["detail"], "You do not have permission to perform this action.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_without_permission(self):
        self._test_approval_workflow_stage_action_without_permission("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_without_permission(self):
        self._test_approval_workflow_stage_action_without_permission("deny")

    def _test_approval_workflow_stage_action_without_approvalworkflow_permission(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions(f"extras.change_{content_type.lower()}")
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn(response.data["detail"], "You do not have permission to perform this action.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_without_approvalworkflow_permission(self):
        self._test_approval_workflow_stage_action_without_approvalworkflow_permission("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_without_approvalworkflow_permission(self):
        self._test_approval_workflow_stage_action_without_approvalworkflow_permission("deny")

    def _test_approval_workflow_stage_action_without_change_content_type_permission(self, action):
        for case in self.approval_workflow_content_type_cases:
            with self.subTest(case=case["content_type"], action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage")
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertEqual(
                    response.data["detail"],
                    "You do not have the extras.change_scheduledjob permission on the scheduled job under review.",
                )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_without_change_content_type_permission(self):
        self._test_approval_workflow_stage_action_without_change_content_type_permission("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_without_change_content_type_permission(self):
        self._test_approval_workflow_stage_action_without_change_content_type_permission("deny")

    def _test_approval_workflow_stage_action_without_approver_group_membership(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertIn(response.data["detail"], "You do not have permission to approve this stage.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_without_approver_group_membership(self):
        self._test_approval_workflow_stage_action_without_approver_group_membership("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_without_approver_group_membership(self):
        self._test_approval_workflow_stage_action_without_approver_group_membership("deny")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def _test_approval_workflow_stage_with_dismatch_constraints(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions(
                    "extras.change_approvalworkflowstage",
                    f"extras.change_{content_type.lower()}",
                    constraints={"pk": self.approval_workflow_stages[1].pk},
                )
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_with_dismatch_contraints(self):
        self._test_approval_workflow_stage_with_dismatch_constraints("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_with_dismatch_contraints(self):
        self._test_approval_workflow_stage_with_dismatch_constraints("deny")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def _test_approval_workflow_stage_with_match_constraints(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions(
                    "extras.change_approvalworkflowstage",
                    constraints={"pk": case["stage"].pk},
                )
                self.add_permissions(f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_with_match_contraints(self):
        self._test_approval_workflow_stage_with_match_constraints("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_with_match_contraints(self):
        self._test_approval_workflow_stage_with_match_constraints("deny")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def _test_approval_workflow_stage_with_dismatch_content_type_constraints(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions(
                    "extras.change_approvalworkflowstage",
                    f"extras.change_{content_type.lower()}",
                    constraints={"approval_workflow__object_under_review_object_id": self.scheduled_jobs[1].pk},
                )
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_with_dismatch_content_type_contraints(self):
        self._test_approval_workflow_stage_with_dismatch_content_type_constraints("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_with_dismatch_content_type_contraints(self):
        self._test_approval_workflow_stage_with_dismatch_content_type_constraints("deny")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def _test_approval_workflow_stage_with_match_content_type_constraints(self, action):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type, action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": case["stage"].pk})
                self.add_permissions(
                    "extras.change_approvalworkflowstage",
                    constraints={"approval_workflow__object_under_review_object_id": self.scheduled_jobs[0].pk},
                )
                self.add_permissions(f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_with_match_content_type_contraints(self):
        self._test_approval_workflow_stage_with_match_content_type_constraints("approve")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_with_match_content_type_contraints(self):
        self._test_approval_workflow_stage_with_match_content_type_constraints("deny")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_and_deny_require_change_permission_on_the_object_under_review(self):
        stage = self.approval_workflow_stages[0]
        responses = ApprovalWorkflowStageResponse.objects.filter(approval_workflow_stage=stage)
        self.add_permissions("extras.change_approvalworkflowstage")
        self.add_permissions("extras.change_scheduledjob", constraints={"pk": str(self.scheduled_jobs[1].pk)})
        self.user.groups.add(self.approver_group_1)

        for action in ("approve", "deny"):
            with self.subTest(action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": stage.pk})
                self.assertHttpStatus(self.client.post(url, **self.header), status.HTTP_403_FORBIDDEN)
                self.assertFalse(responses.exists())

        self.remove_permissions("extras.change_scheduledjob")
        self.add_permissions("extras.change_scheduledjob", constraints={"pk": str(self.scheduled_jobs[0].pk)})
        url = reverse("extras-api:approvalworkflowstage-approve", kwargs={"pk": stage.pk})
        self.assertHttpStatus(self.client.post(url, **self.header), status.HTTP_200_OK)
        self.assertTrue(responses.filter(state=ApprovalWorkflowStateChoices.APPROVED).exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_in_approval_workflow_with_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-approve", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)

                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.first().comments, "")
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.APPROVED)
                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.APPROVED)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertEqual(scheduled_job.decision_date, approval_workflow.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_approval_workflow_stage_in_approval_workflow_with_more_than_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-approve", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)

                approval_workflow_stage_definition_2 = ApprovalWorkflowStageDefinition.objects.create(
                    approval_workflow_definition=approval_workflow.approval_workflow_definition,
                    sequence=200,
                    name="Approval Workflow Stage Definition 2",
                    min_approvers=1,
                    denial_message="Stage 2 Denial Message",
                    approver_group=self.approver_group_1,
                )
                approval_workflow_stage_2 = ApprovalWorkflowStage.objects.create(
                    approval_workflow=approval_workflow,
                    approval_workflow_stage_definition=approval_workflow_stage_definition_2,
                    state=ApprovalWorkflowStateChoices.PENDING,
                )
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.APPROVED)
                self.assertEqual(approval_workflow_stage_2.approval_workflow_stage_responses.count(), 0)
                self.assertEqual(approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.PENDING)

                # approval workflow should still be in pending state because user already approve 1 stage but are 2
                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertIsNone(scheduled_job.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_with_comment_approval_workflow_stage_in_approval_workflow_with_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-approve", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)

                data = {"comments": "LGTM"}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(
                    approval_workflow_stage.approval_workflow_stage_responses.first().comments, data["comments"]
                )
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.APPROVED)
                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.APPROVED)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertEqual(scheduled_job.decision_date, approval_workflow.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_in_approval_workflow_with_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-deny", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.first().comments, "")
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.DENIED)
                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.DENIED)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertEqual(scheduled_job.decision_date, approval_workflow.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_approval_workflow_stage_in_approval_workflow_with_more_than_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-deny", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)

                approval_workflow_stage_definition_2 = ApprovalWorkflowStageDefinition.objects.create(
                    approval_workflow_definition=approval_workflow.approval_workflow_definition,
                    sequence=200,
                    name="Approval Workflow Stage Definition 2",
                    min_approvers=1,
                    denial_message="Stage 2 Denial Message",
                    approver_group=self.approver_group_1,
                )
                approval_workflow_stage_2 = ApprovalWorkflowStage.objects.create(
                    approval_workflow=approval_workflow,
                    approval_workflow_stage_definition=approval_workflow_stage_definition_2,
                    state=ApprovalWorkflowStateChoices.PENDING,
                )
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.DENIED)
                self.assertEqual(approval_workflow_stage_2.approval_workflow_stage_responses.count(), 0)
                self.assertEqual(approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.PENDING)

                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.DENIED)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertEqual(scheduled_job.decision_date, approval_workflow.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approve_or_deny_later_stage_before_earlier_stage_is_decided(self):
        approval_workflow = self.approval_workflows[0]
        approval_workflow_stage_1 = self.approval_workflow_stages[0]
        approval_workflow_stage_definition_2 = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=approval_workflow.approval_workflow_definition,
            sequence=200,
            name="Approval Workflow Stage Definition 2",
            min_approvers=1,
            denial_message="Stage 2 Denial Message",
            approver_group=self.approver_group_1,
        )
        approval_workflow_stage_2 = ApprovalWorkflowStage.objects.create(
            approval_workflow=approval_workflow,
            approval_workflow_stage_definition=approval_workflow_stage_definition_2,
            state=ApprovalWorkflowStateChoices.PENDING,
        )
        self.add_permissions("extras.change_approvalworkflowstage", "extras.change_scheduledjob")
        self.user.groups.add(self.approver_group_1)

        for action in ("approve", "deny"):
            with self.subTest(action=action):
                url = reverse(f"extras-api:approvalworkflowstage-{action}", kwargs={"pk": approval_workflow_stage_2.pk})
                response = self.client.post(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], "Approval workflow stage is not active.")

        approval_workflow_stage_2.refresh_from_db()
        self.assertEqual(approval_workflow_stage_2.approval_workflow_stage_responses.count(), 0)
        self.assertEqual(approval_workflow_stage_2.state, ApprovalWorkflowStateChoices.PENDING)
        approval_workflow_stage_1.refresh_from_db()
        self.assertEqual(approval_workflow_stage_1.state, ApprovalWorkflowStateChoices.PENDING)
        approval_workflow.refresh_from_db()
        self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_with_approval_workflow_stage_in_approval_workflow_with_one_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow_stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-deny", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                data = {"comments": "Denied comment"}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                approval_workflow.refresh_from_db()
                approval_workflow_stage.refresh_from_db()
                self.assertEqual(approval_workflow_stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(
                    approval_workflow_stage.approval_workflow_stage_responses.first().comments, data["comments"]
                )
                self.assertEqual(approval_workflow_stage.state, ApprovalWorkflowStateChoices.DENIED)
                self.assertEqual(approval_workflow.current_state, ApprovalWorkflowStateChoices.DENIED)

                scheduled_job = case["object"]
                scheduled_job.refresh_from_db()
                self.assertEqual(scheduled_job.decision_date, approval_workflow.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_action_canceled_approval_workflow(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
                approval_workflow.save()
                self.assertTrue(approval_workflow.is_canceled)
                url = reverse("extras-api:approvalworkflowstage-approve", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                data = {"comments": "Approve comment"}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], "You can't approve canceled approval workflow.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_deny_canceled_approval_workflow(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                approval_workflow = case["workflow"]
                approval_workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
                approval_workflow.save()
                self.assertTrue(approval_workflow.is_canceled)
                url = reverse("extras-api:approvalworkflowstage-deny", kwargs={"pk": case["stage"].pk})
                self.add_permissions("extras.change_approvalworkflowstage", f"extras.change_{content_type.lower()}")
                self.user.groups.add(self.approver_group_1)
                data = {"comments": "Denied comment"}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], "You can't deny canceled approval workflow.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_comment_without_permission(self):
        for case in self.approval_workflow_content_type_cases:
            with self.subTest(case=case["content_type"]):
                stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                data = {"comments": "Test comment without permission."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_add_comment_missing_or_empty(self):
        for case in self.approval_workflow_content_type_cases:
            with self.subTest(case=case["content_type"]):
                stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")

                # Try both missing and empty comment values
                for payload in [{}, {"comments": ""}]:
                    response = self.client.post(url, data=payload, format="json", **self.header)
                    self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                    self.assertIn("detail", response.data)
                    self.assertEqual(response.data["detail"], "Comment cannot be empty.")
                    self.assertEqual(stage.approval_workflow_stage_responses.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_add_comment_to_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")
                # remove user from approver group
                self.user.groups.remove(self.approver_group_1)

                data = {"comments": "This is a test comment."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                stage.refresh_from_db()
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 1)

                response_obj = stage.approval_workflow_stage_responses.first()
                self.assertEqual(response_obj.comments, "This is a test comment.")
                self.assertEqual(response_obj.user, self.user)
                self.assertEqual(response_obj.state, ApprovalWorkflowStateChoices.COMMENT)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_edit_comment(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                stage = case["stage"]
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")
                # Ensure user is not in approver group (just commenting)
                self.user.groups.remove(self.approver_group_1)
                ApprovalWorkflowStageResponse.objects.create(
                    approval_workflow_stage=stage, user=self.user, state=stage.state, comments="First comment"
                )
                data = {"comments": "This is a test comment."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                stage.refresh_from_db()
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(stage.approval_workflow_stage_responses.first().comments, "This is a test comment.")

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_not_allow_add_comment_to_approved_denied_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                stage = case["stage"]
                # set state to approved so we can ensure comments *do not* work.
                stage.state = ApprovalWorkflowStateChoices.APPROVED
                stage.save()
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")

                data = {"comments": "This is a test comment."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(
                    response.data["detail"],
                    f"This stage is in {stage.state} state. Can't comment approved or denied stage.",
                )

                stage.refresh_from_db()
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_not_allow_add_comment_to_canceled_approval_workflow(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                stage = case["stage"]
                workflow = case["workflow"]
                # set state to approved so we can ensure comments *do not* work.
                workflow.current_state = ApprovalWorkflowStateChoices.CANCELED
                workflow.save()
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")

                data = {"comments": "This is a test comment."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], "You can't comment canceled approval workflow.")

                stage.refresh_from_db()
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 0)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_state_unchanged_when_comment_added_to_approved_stage(self):
        for case in self.approval_workflow_content_type_cases:
            content_type = case["content_type"]
            with self.subTest(case=content_type):
                stage = case["stage"]
                # set min 2 approvers
                stage.approval_workflow_stage_definition.min_approvers = 2
                stage.approval_workflow_stage_definition.save()
                url = reverse("extras-api:approvalworkflowstage-comment", kwargs={"pk": stage.pk})
                self.add_permissions("extras.change_approvalworkflowstage")

                ApprovalWorkflowStageResponse.objects.create(
                    approval_workflow_stage=stage,
                    user=self.user,
                    state=ApprovalWorkflowStateChoices.APPROVED,
                    comments="Approved comment",
                )

                data = {"comments": "Edit approved comment."}
                response = self.client.post(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)

                stage.refresh_from_db()
                self.assertEqual(stage.approval_workflow_stage_responses.count(), 1)
                self.assertEqual(stage.approval_workflow_stage_responses.first().comments, "Edit approved comment.")
                self.assertEqual(
                    stage.approval_workflow_stage_responses.first().state, ApprovalWorkflowStateChoices.APPROVED
                )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_approval_workflow_stage_pending_my_approvals(self):
        base_url = reverse("extras-api:approvalworkflowstage-list")
        self.add_permissions(
            "extras.view_approvalworkflowstage",
        )
        self.user.groups.add(self.approver_group_1)

        # Set all stages as approved except for the first one.
        for stage in ApprovalWorkflowStage.objects.all():
            if stage.approval_workflow != self.approval_workflows[0]:
                ApprovalWorkflowStageResponse.objects.create(
                    approval_workflow_stage=stage, user=self.user, state=ApprovalWorkflowStateChoices.APPROVED
                )
                stage.state = ApprovalWorkflowStateChoices.APPROVED
                stage.save()

        self.assertEqual(ApprovalWorkflowStage.objects.filter(state=ApprovalWorkflowStateChoices.APPROVED).count(), 2)

        # Create 1 pending stage, but in different approver group
        approver_group_2 = Group.objects.create(name="Approver Group 2")
        approval_workflow_stage_definition_approver_group_2 = ApprovalWorkflowStageDefinition.objects.create(
            approval_workflow_definition=self.approval_workflow_definitions[3],
            sequence=100,
            name="Test Approval Workflow Stage 1 Definition",
            min_approvers=1,
            denial_message="Stage Denial Message",
            approver_group=approver_group_2,
        )
        ApprovalWorkflowStage.objects.create(
            approval_workflow=self.approval_workflows[3],
            approval_workflow_stage_definition=approval_workflow_stage_definition_approver_group_2,
            state=ApprovalWorkflowStateChoices.PENDING,
        )

        # user is approver in 2 approval workflows, but second one is approved
        self.assertTrue(self.approval_workflow_stage_definitions[1].approver_group in self.user.groups.all())
        # user is not an approver
        self.assertTrue(
            approval_workflow_stage_definition_approver_group_2.approver_group not in self.user.groups.all()
        )

        test_cases = [
            ("true", 1),  # Should list pending approvals for specific user in this case 1
            ("false", 2),  # Should list done approvals for specific user
            (None, 4),  # Should return all visible stages (no filter applied)
        ]

        for param_value, expected_count in test_cases:
            with self.subTest(pending_my_approvals=param_value):
                if param_value is not None:
                    query_params = urlencode({"pending_my_approvals": param_value})
                    url = f"{base_url}?{query_params}"
                else:
                    url = base_url  # no filter param

                response = self.client.get(url, **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(len(response.data["results"]), expected_count)

                if param_value == "true":
                    # Confirm correct object is returned
                    self.assertEqual(response.data["results"][0]["id"], str(self.approval_workflow_stages[0].id))

    def test_responses_visible_only_with_view_permission(self):
        """Nested responses are gated by object-level `view` on ApprovalWorkflowStageResponse (UI parity)."""
        stage = self.approval_workflow_stages[0]
        ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=stage,
            user=self.user,
            state=ApprovalWorkflowStateChoices.COMMENT,
            comments="A response",
        )
        url = reverse("extras-api:approvalworkflowstage-detail", kwargs={"pk": stage.pk})

        with self.subTest("without view_approvalworkflowstageresponse responses hidden"):
            self.add_permissions("extras.view_approvalworkflowstage")
            response = self.client.get(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["responses"], [])

        with self.subTest("with view_approvalworkflowstageresponse responses visible"):
            self.add_permissions("extras.view_approvalworkflowstageresponse")
            response = self.client.get(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(len(response.data["responses"]), 1)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_responses_cannot_be_modified_via_stage_endpoint(self):
        """PATCH on the stage must not create/modify responses (the `responses` field is read-only)."""
        stage = self.approval_workflow_stages[0]
        self.add_permissions("extras.change_approvalworkflowstage")
        before = stage.approval_workflow_stage_responses.count()

        data = {
            "responses": [
                {
                    "approval_workflow_stage": str(stage.pk),
                    "user": str(self.user.pk),
                    "state": ApprovalWorkflowStateChoices.APPROVED,
                    "comments": "Injected",
                }
            ]
        }
        url = reverse("extras-api:approvalworkflowstage-detail", kwargs={"pk": stage.pk})
        response = self.client.patch(url, data=data, format="json", **self.header)

        # PATCH itself may succeed (it just ignores `responses`), but nothing may be written.
        self.assertHttpStatus(response, status.HTTP_200_OK)
        stage.refresh_from_db()
        self.assertEqual(stage.approval_workflow_stage_responses.count(), before)
        self.assertFalse(
            stage.approval_workflow_stage_responses.filter(state=ApprovalWorkflowStateChoices.APPROVED).exists()
        )
        # And the stage state must not have advanced.
        self.assertEqual(stage.state, ApprovalWorkflowStateChoices.PENDING)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_state_cannot_be_modified_via_stage_endpoint(self):
        """PATCH on the stage must not change its state; only approve/deny responses may do so."""
        stage = self.approval_workflow_stages[0]
        scheduled_job = self.scheduled_jobs[0]
        self.add_permissions("extras.change_approvalworkflowstage", "extras.change_scheduledjob")
        url = reverse("extras-api:approvalworkflowstage-detail", kwargs={"pk": stage.pk})

        for state in (ApprovalWorkflowStateChoices.APPROVED, ApprovalWorkflowStateChoices.DENIED):
            with self.subTest(state=state):
                response = self.client.patch(url, data={"state": state}, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(response.data["state"], ApprovalWorkflowStateChoices.PENDING)
                stage.refresh_from_db()
                self.assertEqual(stage.state, ApprovalWorkflowStateChoices.PENDING)
                self.assertIsNone(stage.decision_date)

        stage.approval_workflow.refresh_from_db()
        self.assertEqual(stage.approval_workflow.current_state, ApprovalWorkflowStateChoices.PENDING)
        scheduled_job.refresh_from_db()
        self.assertIsNone(scheduled_job.decision_date)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_stage_cannot_be_moved_to_another_workflow(self):
        """PATCH on the stage must not re-parent it to a different workflow or stage definition."""
        stage = self.approval_workflow_stages[0]
        self.add_permissions("extras.change_approvalworkflowstage")
        url = reverse("extras-api:approvalworkflowstage-detail", kwargs={"pk": stage.pk})

        for field_name, value in (
            ("approval_workflow", self.approval_workflows[3].pk),
            ("approval_workflow_stage_definition", self.approval_workflow_stage_definitions[1].pk),
        ):
            with self.subTest(field_name=field_name):
                response = self.client.patch(url, data={field_name: str(value)}, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field_name, response.data)

        stage.refresh_from_db()
        self.assertEqual(stage.approval_workflow, self.approval_workflows[0])
        self.assertEqual(stage.approval_workflow_stage_definition, self.approval_workflow_stage_definitions[0])

    def test_nested_response_user_has_correct_object_type(self):
        """Regression: nested response `user` must carry its own object_type (users.user), not the parent's."""
        stage = self.approval_workflow_stages[0]
        ApprovalWorkflowStageResponse.objects.create(
            approval_workflow_stage=stage,
            user=self.user,
            state=ApprovalWorkflowStateChoices.COMMENT,
            comments="A response",
        )
        self.add_permissions("extras.view_approvalworkflowstage", "extras.view_approvalworkflowstageresponse")

        url = reverse("extras-api:approvalworkflowstage-detail", kwargs={"pk": stage.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        self.assertEqual(len(response.data["responses"]), 1)
        nested_user = response.data["responses"][0]["user"]
        self.assertEqual(nested_user["object_type"], "users.user")
        self.assertEqual(nested_user["id"], self.user.pk)


#
# Archived log models
#


class ArchivedJobLogEntryTest(APIViewTestCases.GetObjectViewTestCase, APIViewTestCases.ListObjectsViewTestCase):
    model = ArchivedJobLogEntry


class ArchivedJobResultTest(APIViewTestCases.GetObjectViewTestCase, APIViewTestCases.ListObjectsViewTestCase):
    model = ArchivedJobResult


class ArchivedObjectChangeTest(APIViewTestCases.GetObjectViewTestCase, APIViewTestCases.ListObjectsViewTestCase):
    model = ArchivedObjectChange


class ArchivedAliasFieldTest(APITestCase):
    def test_archived_object_change_exposes_every_object_change_field_name(self):
        self.assertEqual(set(ObjectChangeSerializer().fields) - set(ArchivedObjectChangeSerializer().fields), set())

    def test_archived_object_change_aliases_the_demoted_user_identifier(self):
        archived_object_change = ArchivedObjectChange.objects.create(
            id=uuid.uuid4(),
            time=now(),
            user_id=uuid.uuid4(),
            user_name="archived-user",
            request_id=uuid.uuid4(),
            action=ObjectChangeActionChoices.ACTION_UPDATE,
            changed_object_type_id=ContentType.objects.get_for_model(Location).pk,
            changed_object_id=uuid.uuid4(),
            change_context=ObjectChangeEventContextChoices.CONTEXT_ORM,
            object_repr="an archived location",
            object_data={},
            object_data_v2={},
        )
        self.add_permissions("extras.view_archivedobjectchange")
        url = reverse("extras-api:archivedobjectchange-detail", kwargs={"pk": archived_object_change.pk})

        response = self.client.get(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["user"], {"id": str(archived_object_change.user_id)})
        self.assertEqual(response.data["user_id"], str(archived_object_change.user_id))

    def test_archived_job_result_exposes_every_job_result_field_name_apart_from_files(self):
        self.assertEqual(set(JobResultSerializer().fields) - set(ArchivedJobResultSerializer().fields), {"files"})

    def test_archived_job_result_aliases_the_demoted_identifiers(self):
        archived_job_result = ArchivedJobResult.objects.create(
            id=uuid.uuid4(),
            job_model_id=uuid.uuid4(),
            name="an archived job result",
            date_created=now(),
            user_id=uuid.uuid4(),
            user_name="archived-user",
            status=JobResultStatusChoices.STATUS_SUCCESS,
        )
        self.add_permissions("extras.view_archivedjobresult")
        url = reverse("extras-api:archivedjobresult-detail", kwargs={"pk": archived_job_result.pk})

        response = self.client.get(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["job_model"], {"id": str(archived_job_result.job_model_id)})
        self.assertEqual(response.data["job_model_id"], str(archived_job_result.job_model_id))
        self.assertEqual(response.data["user"], {"id": str(archived_job_result.user_id)})
        self.assertEqual(response.data["user_id"], str(archived_job_result.user_id))
        self.assertIsNone(response.data["scheduled_job"])
        self.assertIsNone(response.data["canceled_by"])


#
#  Computed Fields
#


class ComputedFieldTest(APIViewTestCases.APIViewTestCase):
    model = ComputedField
    choices_fields = ["content_type", "output_type"]
    create_data = [
        {
            "content_type": "dcim.location",
            "label": "Computed Field 4",
            "template": "{{ obj.name }}",
            "fallback_value": "error",
        },
        {
            "content_type": "dcim.location",
            "label": "Computed Field 5",
            "template": "{{ obj.name }}",
            "fallback_value": "error",
        },
        {
            "content_type": "dcim.location",
            "label": "Computed Field 6",
            "template": "{{ obj.name }}",
        },
        {
            "content_type": "dcim.location",
            "label": "Computed Field 7",
            "template": "{{ obj.name }}",
            "fallback_value": "error",
        },
    ]
    update_data = {
        "content_type": "dcim.location",
        "key": "cf1",
        "label": "My Computed Field",
    }
    bulk_update_data = {
        "description": "New description",
    }
    slug_source = "label"
    slugify_function = staticmethod(slugify_dashes_to_underscores)

    @classmethod
    def setUpTestData(cls):
        location_ct = ContentType.objects.get_for_model(Location)

        ComputedField.objects.create(
            key="cf1",
            label="Computed Field One",
            template="{{ obj.name }}",
            fallback_value="error",
            content_type=location_ct,
        )
        ComputedField.objects.create(
            key="cf2",
            label="Computed Field Two",
            template="{{ obj.name }}",
            fallback_value="error",
            content_type=location_ct,
        )
        ComputedField.objects.create(
            key="cf3",
            label="Computed Field Three",
            template="{{ obj.name }}",
            fallback_value="error",
            content_type=location_ct,
        )

        cls.location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

    def test_computed_field_include(self):
        """Test that explicitly including a computed field behaves as expected."""
        self.add_permissions("dcim.view_location")
        url = reverse("dcim-api:location-detail", kwargs={"pk": self.location.pk})

        # First get the object without computed fields.
        response = self.client.get(url, **self.header)
        self.assertNotIn("computed_fields", response.json())

        # Now get it with computed fields.
        params = {"include": "computed_fields"}
        response = self.client.get(url, data=params, **self.header)
        self.assertIn("computed_fields", response.json())


class ConfigContextTest(APIViewTestCases.APIViewTestCase):
    model = ConfigContext
    bulk_update_data = {
        "description": "New description",
    }
    choices_fields = ["owner_content_type"]

    @classmethod
    def setUpTestData(cls):
        ConfigContext.objects.create(name="Config Context 1", weight=100, data={"foo": 123})
        ConfigContext.objects.create(name="Config Context 2", weight=200, data={"bar": 456})
        ConfigContext.objects.create(name="Config Context 3", weight=300, data={"baz": 789})
        cls.create_data = [
            {
                "name": "Config Context 4",
                "data": {"more_foo": True},
                "tags": [tag.pk for tag in Tag.objects.get_for_model(Device)],
            },
            {
                "name": "Config Context 5",
                "data": {"more_bar": False},
            },
            {
                "name": "Config Context 6",
                "data": {"more_baz": None},
            },
        ]

    def test_render_configcontext_for_object(self):
        """
        Test rendering config context data for a device.
        """
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        devicestatus = Status.objects.get_for_model(Device).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        device = Device.objects.create(
            name="Device 1", device_type=devicetype, role=devicerole, status=devicestatus, location=location
        )

        # Test default config contexts (created at test setup)
        rendered_context = device.get_config_context()
        self.assertEqual(rendered_context["foo"], 123)
        self.assertEqual(rendered_context["bar"], 456)
        self.assertEqual(rendered_context["baz"], 789)

        # Test API response as well
        self.add_permissions("dcim.view_device")
        device_url = reverse("dcim-api:device-detail", kwargs={"pk": device.pk})
        response = self.client.get(device_url + "?include=config_context", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("config_context", response.data)
        self.assertEqual(response.data["config_context"], {"foo": 123, "bar": 456, "baz": 789}, response.data)

        # Add another context specific to the location
        configcontext4 = ConfigContext(name="Config Context 4", data={"location_data": "ABC"})
        configcontext4.save()
        configcontext4.locations.add(location)
        rendered_context = device.get_config_context()
        self.assertEqual(rendered_context["location_data"], "ABC")
        response = self.client.get(device_url + "?include=config_context", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("config_context", response.data)
        self.assertEqual(response.data["config_context"]["location_data"], "ABC", response.data["config_context"])

        # Override one of the default contexts
        configcontext5 = ConfigContext(name="Config Context 5", weight=2000, data={"foo": 999})
        configcontext5.save()
        configcontext5.locations.add(location)
        rendered_context = device.get_config_context()
        self.assertEqual(rendered_context["foo"], 999)
        response = self.client.get(device_url + "?include=config_context", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("config_context", response.data)
        self.assertEqual(response.data["config_context"]["foo"], 999, response.data["config_context"])

        # Add a context which does NOT match our device and ensure it does not apply
        location2 = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).last()
        configcontext6 = ConfigContext(name="Config Context 6", weight=2000, data={"bar": 999})
        configcontext6.save()
        configcontext6.locations.add(location2)
        rendered_context = device.get_config_context()
        self.assertEqual(rendered_context["bar"], 456)
        response = self.client.get(device_url + "?include=config_context", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("config_context", response.data)
        self.assertEqual(response.data["config_context"]["bar"], 456, response.data["config_context"])

    def test_schema_validation_pass(self):
        """
        Given a config context schema
        And a config context that conforms to that schema
        Assert that the config context passes schema validation via full_clean()
        """
        schema = ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "string"}}}
        )
        self.add_permissions("extras.add_configcontext", "extras.view_configcontextschema")

        data = {
            "name": "Config Context with schema",
            "weight": 100,
            "data": {"foo": "bar"},
            "config_context_schema": str(schema.pk),
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["config_context_schema"]["url"], self.absolute_api_url(schema))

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

        data = {
            "name": "Config Context with bad schema",
            "weight": 100,
            "data": {"foo": "bar"},
            "config_context_schema": str(schema.pk),
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    @override_settings(CONFIG_CONTEXT_DYNAMIC_GROUPS_ENABLED=True)
    def test_with_dynamic_groups_enabled(self):
        """Asserts that `ConfigContextSerializer.dynamic_group` is present when feature flag is enabled."""
        serializer = ConfigContextSerializer()
        self.assertIn("dynamic_groups", serializer.fields)

    @override_settings(CONFIG_CONTEXT_DYNAMIC_GROUPS_ENABLED=False)
    def test_without_dynamic_groups_enabled(self):
        """Asserts that `ConfigContextSerializer.dynamic_group` is NOT present the when feature flag is disabled."""
        serializer = ConfigContextSerializer()
        self.assertNotIn("dynamic_groups", serializer.fields)


class ConfigContextSchemaTest(APIViewTestCases.APIViewTestCase):
    model = ConfigContextSchema
    create_data = [
        {
            "name": "Schema 4",
            "data_schema": {"type": "object", "properties": {"foo": {"type": "string"}}},
        },
        {
            "name": "Schema 5",
            "data_schema": {"type": "object", "properties": {"bar": {"type": "string"}}},
        },
        {
            "name": "Schema 6",
            "data_schema": {"type": "object", "properties": {"buz": {"type": "string"}}},
        },
        {
            "name": "Schema 7",
            "data_schema": {"type": "object", "properties": {"buz": {"type": "string"}}},
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }
    choices_fields = ["owner_content_type"]

    @classmethod
    def setUpTestData(cls):
        ConfigContextSchema.objects.create(
            name="Schema 1", data_schema={"type": "object", "properties": {"foo": {"type": "string"}}}
        )
        ConfigContextSchema.objects.create(
            name="Schema 2", data_schema={"type": "object", "properties": {"bar": {"type": "string"}}}
        )
        ConfigContextSchema.objects.create(
            name="Schema 3", data_schema={"type": "object", "properties": {"baz": {"type": "string"}}}
        )


class ConditionPresetsTest(APITestCase):
    """The catalog a client reads to build condition rows, for whichever action carries them."""

    def setUp(self):
        super().setUp()
        self.url = reverse("extras-api:condition-preset-list")

    def test_catalog_is_served(self):
        """The catalog is a registry rather than a queryset, so it comes back as a plain list, in key order."""
        response = self.client.get(self.url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIsInstance(response.data, list)
        self.assertEqual(
            [preset["preset"] for preset in response.data],
            ["field_changed", "field_compare", "field_transition", "user_is"],
        )

    def test_catalog_describes_each_parameter(self):
        """Without the parameter schema a client cannot tell what to fill in, or with what."""
        response = self.client.get(self.url, **self.header)

        field_compare = next(preset for preset in response.data if preset["preset"] == "field_compare")
        self.assertEqual(
            [parameter["name"] for parameter in field_compare["parameters"]],
            ["field", "operator", "value"],
        )
        operator = field_compare["parameters"][1]
        self.assertEqual(operator["kind"], "choice")
        self.assertTrue(operator["required"])
        self.assertIn("gt", [choice["value"] for choice in operator["choices"]])

    def test_catalog_carries_a_worked_example_per_preset(self):
        """The parameter schema says what goes in `values`; the example says what wraps it."""
        response = self.client.get(self.url, **self.header)

        for preset in response.data:
            with self.subTest(preset=preset["preset"]):
                self.assertEqual(preset["example"]["type"], "preset")
                self.assertEqual(preset["example"]["preset"], preset["preset"])
                self.assertEqual(
                    set(preset["example"]["values"]),
                    {parameter["name"] for parameter in preset["parameters"]},
                )

    def test_catalog_needs_only_authentication(self):
        """It describes what this installation can do, not any object, so no model permission gates it."""
        self.assertHttpStatus(self.client.get(self.url, **self.header), status.HTTP_200_OK)
        self.assertHttpStatus(self.client.get(self.url), status.HTTP_403_FORBIDDEN)


class ContentTypeTest(APITestCase):
    """
    ContentTypeViewSet does not have permission checks,
    So It should be accessible with or without permission override
    e.g. @override_settings(EXEMPT_VIEW_PERMISSIONS=["contenttypes.contenttype"])
    """

    def test_list_objects_with_or_without_permission(self):
        contenttype_count = ContentType.objects.count()

        response = self.client.get(reverse("extras-api:contenttype-list"), **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], contenttype_count)

    def test_get_object_with_or_without_permission(self):
        contenttype = ContentType.objects.first()

        url = reverse("extras-api:contenttype-detail", kwargs={"pk": contenttype.pk})
        self.assertHttpStatus(self.client.get(url, **self.header), status.HTTP_200_OK)


#
#  Contacts
#


class ContactTest(APIViewTestCases.APIViewTestCase):
    model = Contact
    bulk_update_data = {
        "address": "Carnegie Hall, New York, NY",
    }
    validation_excluded_fields = [
        "teams",  # M2M field, excluded by default
    ]

    @classmethod
    def setUpTestData(cls):
        # Contacts associated with ObjectMetadata objects are protected, create some deletable contacts
        Contact.objects.create(name="Deletable contact 1")
        Contact.objects.create(name="Deletable contact 2")
        Contact.objects.create(name="Deletable contact 3")

        cls.create_data = [
            {
                "name": "Contact 1",
                "phone": "555-0121",
                "email": "contact1@example.com",
                "teams": [Team.objects.first().pk, Team.objects.last().pk],
            },
            {
                "name": "Contact 2",
                "phone": "555-0122",
                "email": "contact2@example.com",
                "address": "Bowser's Castle, Staten Island, NY",
            },
            {
                "name": "Contact 3",
                "phone": "555-0123",
            },
            {
                "name": "Contact 4",
                "email": "contact4@example.com",
            },
        ]


class ContactAssociationTestCase(APIViewTestCases.APIViewTestCase):
    model = ContactAssociation
    create_data = []
    choices_fields = ["associated_object_type"]

    @classmethod
    def setUpTestData(cls):
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        ip_addresses = IPAddress.objects.all()
        devices = Device.objects.all()
        ContactAssociation.objects.create(
            contact=Contact.objects.first(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[0].pk,
            role=roles[0],
            status=statuses[0],
        )
        ContactAssociation.objects.create(
            contact=Contact.objects.last(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[1].pk,
            role=roles[1],
            status=statuses[1],
        )
        ContactAssociation.objects.create(
            team=Team.objects.first(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[2].pk,
            role=roles[1],
            status=statuses[0],
        )
        ContactAssociation.objects.create(
            team=Team.objects.last(),
            associated_object_type=ContentType.objects.get_for_model(IPAddress),
            associated_object_id=ip_addresses[3].pk,
            role=roles[2],
            status=statuses[1],
        )
        cls.create_data = [
            {
                "contact": Contact.objects.first().pk,
                "team": None,
                "associated_object_type": "ipam.ipaddress",
                "associated_object_id": ip_addresses[4].pk,
                "role": roles[3].pk,
                "status": statuses[0].pk,
            },
            {
                "contact": Contact.objects.last().pk,
                "team": None,
                "associated_object_type": "dcim.device",
                "associated_object_id": devices[0].pk,
                "role": roles[3].pk,
                "status": statuses[0].pk,
            },
            {
                "contact": None,
                "team": Team.objects.first().pk,
                "associated_object_type": "ipam.ipaddress",
                "associated_object_id": ip_addresses[5].pk,
                "role": roles[3].pk,
                "status": statuses[2].pk,
            },
            {
                "contact": None,
                "team": Team.objects.last().pk,
                "associated_object_type": "dcim.device",
                "associated_object_id": devices[1].pk,
                "role": roles[3].pk,
                "status": statuses[0].pk,
            },
        ]
        cls.bulk_update_data = {
            "role": roles[4].pk,
            "status": statuses[1].pk,
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_contact_name(self):
        """Test that a ContactAssociation can be created by referencing a Contact by name (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        contact = Contact.objects.create(name="Issue 6111 Test Contact", phone="555-6111", email="test6111@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "contact": contact.name,
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["contact"]["id"], contact.pk)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_team_name(self):
        """Test that a ContactAssociation can be created by referencing a Team by name (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        team = Team.objects.create(name="Issue 6111 Test Team", phone="555-6111", email="team6111@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "team": team.name,
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["team"]["id"], team.pk)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_duplicate_contact_name_only(self):
        """Test that creating a ContactAssociation with only a duplicated Contact name fails gracefully (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        Contact.objects.create(name="Duplicate Contact", phone="555-0001", email="dup1@example.com")
        Contact.objects.create(name="Duplicate Contact", phone="555-0002", email="dup2@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "contact": "Duplicate Contact",
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("contact", response.data)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_duplicate_contact_with_attrs(self):
        """Test that a ContactAssociation can be created with a duplicated Contact name when disambiguating attributes are provided (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        contact = Contact.objects.create(name="Duplicate Contact", phone="555-0001", email="dup1@example.com")
        Contact.objects.create(name="Duplicate Contact", phone="555-0002", email="dup2@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "contact": {"name": "Duplicate Contact", "phone": "555-0001", "email": "dup1@example.com"},
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["contact"]["id"], contact.pk)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_duplicate_team_name_only(self):
        """Test that creating a ContactAssociation with only a duplicated Team name fails gracefully (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        Team.objects.create(name="Duplicate Team", phone="555-0001", email="dup1@example.com")
        Team.objects.create(name="Duplicate Team", phone="555-0002", email="dup2@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "team": "Duplicate Team",
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("team", response.data)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_contact_association_by_duplicate_team_with_attrs(self):
        """Test that a ContactAssociation can be created with a duplicated Team name when disambiguating attributes are provided (issue #6111)."""
        self.add_permissions("extras.add_contactassociation")
        team = Team.objects.create(name="Duplicate Team", phone="555-0001", email="dup1@example.com")
        Team.objects.create(name="Duplicate Team", phone="555-0002", email="dup2@example.com")
        roles = Role.objects.get_for_model(ContactAssociation)
        statuses = Status.objects.get_for_model(ContactAssociation)
        device = Device.objects.first()
        data = {
            "team": {"name": "Duplicate Team", "phone": "555-0001", "email": "dup1@example.com"},
            "associated_object_type": "dcim.device",
            "associated_object_id": str(device.pk),
            "role": roles[0].pk,
            "status": statuses[0].pk,
        }
        response = self.client.post(reverse("extras-api:contactassociation-list"), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["team"]["id"], team.pk)


class CreatedUpdatedFilterTest(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.location1 = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        cls.rackgroup1 = RackGroup.objects.create(location=cls.location1, name="Test Rack Group 1")
        cls.rackrole1 = Role.objects.get_for_model(Rack).first()
        cls.rackstatus1 = Status.objects.get_for_model(Rack).first()
        cls.rack1 = Rack.objects.create(
            location=cls.location1,
            rack_group=cls.rackgroup1,
            role=cls.rackrole1,
            status=cls.rackstatus1,
            name="Test Rack 1",
            u_height=42,
        )
        cls.rack2 = Rack.objects.create(
            location=cls.location1,
            rack_group=cls.rackgroup1,
            role=cls.rackrole1,
            status=cls.rackstatus1,
            name="Test Rack 2",
            u_height=42,
        )

        # change the created and last_updated of one
        Rack.objects.filter(pk=cls.rack2.pk).update(
            created=make_aware(datetime(2001, 2, 3, 0, 1, 2, 3)),
            last_updated=make_aware(datetime(2001, 2, 3, 1, 2, 3, 4)),
        )

    def test_get_rack_created(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")
        response = self.client.get(f"{url}?created=2001-02-03%2000:01:02.000003", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack2.pk))

    def test_get_rack_created_gte(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")

        response = self.client.get(f"{url}?created__gte=2001-02-04", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack1.pk))

        response = self.client.get(f"{url}?created__gte=2001-02-03%2000:01:03", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack1.pk))

    def test_get_rack_created_lte(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")

        response = self.client.get(f"{url}?created__lte=2001-02-04", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack2.pk))

        response = self.client.get(f"{url}?created__lte=2001-02-03%2000:01:03", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack2.pk))

    def test_get_rack_last_updated(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")
        response = self.client.get(f"{url}?last_updated=2001-02-03%2001:02:03.000004", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack2.pk))

    def test_get_rack_last_updated_gte(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")
        response = self.client.get(f"{url}?last_updated__gte=2001-02-04%2001:02:03.000004", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack1.pk))

    def test_get_rack_last_updated_lte(self):
        self.add_permissions("dcim.view_rack")
        url = reverse("dcim-api:rack-list")
        response = self.client.get(f"{url}?last_updated__lte=2001-02-04%2001:02:03.000004", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], str(self.rack2.pk))


class CustomFieldTest(APIViewTestCases.APIViewTestCase):
    """Tests for the CustomField REST API."""

    model = CustomField
    create_data = [
        {
            "content_types": ["dcim.location"],
            "label": "Custom Field 4",
            "key": "custom_field_4",
            "type": "date",
            "weight": 100,
            "scope_filter": {"name": "test"},
        },
        {
            "content_types": ["dcim.location", "dcim.device"],
            "label": "Custom Field 5",
            "key": "custom_field_5",
            "type": "url",
            "default": "http://example.com",
            "weight": 200,
        },
        {
            "content_types": ["dcim.location"],
            "label": "Custom Field 6",
            "key": "custom_field_6",
            "type": "select",
            "description": "A select custom field",
            "weight": 300,
        },
    ]
    update_data = {
        "content_types": ["dcim.location"],
        "description": "New description",
        "label": "Non-unique label",
    }
    bulk_update_data = {
        "description": "New description",
    }
    choices_fields = ["filter_logic", "type"]

    @classmethod
    def setUpTestData(cls):
        location_ct = ContentType.objects.get_for_model(Location)

        custom_fields = (
            CustomField(key="cf1", label="Custom Field 1", type="text", scope_filter={"name": "79431"}),
            CustomField(key="cf2", label="Custom Field 2", type="integer"),
            CustomField(key="cf3", label="Custom Field 3", type="boolean"),
        )
        for cf in custom_fields:
            cf.validated_save()
            cf.content_types.add(location_ct)

    def test_create_object_required_fields(self):
        """For this API version, `label` and `key` are required fields."""
        self.add_permissions("extras.add_customfield")

        incomplete_data = {
            "content_types": ["dcim.location"],
            "type": "date",
        }

        response = self.client.post(self._get_list_url(), incomplete_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.maxDiff = None
        self.assertEqual(
            response.data,
            # Since we are setting blank=True on the key field, we only need to check
            # error messages from the label field.
            {"label": ["This field is required."]},
        )

    def test_custom_field_is_always_visible(self):
        """
        By design custom field scope filter should be applied only on UI.
        This test is checking this behavior: if custom field will be still visible on API response,
        even if not match the custom field scope filter.
        """
        self.add_permissions("dcim.view_location")
        # scope filter is set to some number so it shouldn't match any of test Location
        # but just in case, we're excluding anything that contains that number
        location = Location.objects.exclude(name__icontains="79431").first()
        url = self._get_detail_url(location)

        response = self.client.get(url, **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIsInstance(response.data, dict)
        # cf1 should be always visible in API response
        self.assertIn("cf1", response.data["custom_fields"])


class CustomLinkTest(APIViewTestCases.APIViewTestCase):
    model = CustomLink
    create_data = [
        {
            "content_type": "dcim.location",
            "name": "api-test-4",
            "text": "API customlink text 4",
            "target_url": "http://api-test-4.com/test4",
            "weight": 100,
            "new_window": False,
        },
        {
            "content_type": "dcim.location",
            "name": "api-test-5",
            "text": "API customlink text 5",
            "target_url": "http://api-test-5.com/test5",
            "weight": 100,
            "new_window": False,
        },
        {
            "content_type": "dcim.location",
            "name": "api-test-6",
            "text": "API customlink text 6",
            "target_url": "http://api-test-6.com/test6",
            "weight": 100,
            "new_window": False,
        },
    ]
    choices_fields = ["button_class", "content_type"]

    @classmethod
    def setUpTestData(cls):
        obj_type = ContentType.objects.get_for_model(Location)

        CustomLink.objects.create(
            content_type=obj_type,
            name="api-test-1",
            text="API customlink text 1",
            target_url="http://api-test-1.com/test1",
            weight=100,
            new_window=False,
        )
        CustomLink.objects.create(
            content_type=obj_type,
            name="api-test-2",
            text="API customlink text 2",
            target_url="http://api-test-2.com/test2",
            weight=100,
            new_window=False,
        )
        CustomLink.objects.create(
            content_type=obj_type,
            name="api-test-3",
            text="API customlink text 3",
            target_url="http://api-test-3.com/test3",
            weight=100,
            new_window=False,
        )


class DynamicGroupTestMixin:
    """Mixin for Dynamic Group test cases to re-use the same set of common fixtures."""

    @classmethod
    def setUpTestData(cls):
        # Create the objects required for devices.
        location_type = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        locations = (
            Location.objects.create(name="Location 1", location_type=location_type, status=location_status),
            Location.objects.create(name="Location 2", location_type=location_type, status=location_status),
            Location.objects.create(name="Location 3", location_type=location_type, status=location_status),
        )

        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(
            manufacturer=manufacturer,
            model="device Type 1",
        )
        device_role = Role.objects.get_for_model(Device).first()
        statuses = Status.objects.get_for_model(Device)
        Device.objects.create(
            name="device-location-1",
            status=statuses[0],
            role=device_role,
            device_type=device_type,
            location=locations[0],
        )
        Device.objects.create(
            name="device-location-2",
            status=statuses[0],
            role=device_role,
            device_type=device_type,
            location=locations[1],
        )
        Device.objects.create(
            name="device-location-3",
            status=statuses[1],
            role=device_role,
            device_type=device_type,
            location=locations[2],
        )

        # Then the DynamicGroups.
        cls.content_type = ContentType.objects.get_for_model(Device)
        cls.groups = [
            DynamicGroup.objects.create(
                name="API DynamicGroup 1",
                content_type=cls.content_type,
                filter={"status": [statuses[0].name]},
            ),
            DynamicGroup.objects.create(
                name="API DynamicGroup 2",
                content_type=cls.content_type,
                filter={"status": [statuses[0].name]},
            ),
            DynamicGroup.objects.create(
                name="API DynamicGroup 3",
                content_type=cls.content_type,
                filter={"location": [f"{locations[2].name}"]},
            ),
        ]


class DynamicGroupTest(DynamicGroupTestMixin, APIViewTestCases.APIViewTestCase):
    model = DynamicGroup
    choices_fields = ["content_type", "group_type"]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.create_data = [
            {
                "name": "API DynamicGroup 4",
                "content_type": "dcim.device",
                "filter": {"location": ["Location 1"]},
                "tags": [tag.pk for tag in Tag.objects.get_for_model(DynamicGroup)],
                "tenant": Tenant.objects.first().pk,
            },
            {
                "name": "API DynamicGroup 5",
                "content_type": "dcim.device",
                "group_type": "dynamic-filter",
                "filter": {"has_interfaces": False},
            },
            {
                "name": "API DynamicGroup 6",
                "content_type": "dcim.device",
                "filter": {"location": ["Location 2"]},
            },
            {
                "name": "API DynamicGroup 7",
                "content_type": "dcim.device",
                "group_type": "static",
            },
        ]
        cls.update_data = {
            "name": "A new name",
            "tags": [],
            "tenant": Tenant.objects.last().pk,
            "description": "a new description",
        }

    def test_changing_content_type_not_allowed(self):
        self.add_permissions("extras.change_dynamicgroup")
        data = {
            "content_type": "circuits.circuittermination",
        }
        response = self.client.patch(self._get_detail_url(self.groups[0]), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_get_members(self):
        """Test that the `/members/` API endpoint returns what is expected."""
        self.add_permissions("extras.view_dynamicgroup")
        instance = DynamicGroup.objects.filter(static_group_associations__isnull=False).distinct().first()
        self.add_permissions(get_permission_for_model(instance.content_type.model_class(), "view"))
        member_count = instance.members.count()
        url = reverse("extras-api:dynamicgroup-members", kwargs={"pk": instance.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(member_count, len(response.json()["results"]))

    def test_get_members_with_constrained_permission(self):
        """Test that the `/members/` API endpoint enforces permissions on the member model."""
        self.add_permissions("extras.view_dynamicgroup")
        instance = DynamicGroup.objects.filter(static_group_associations__isnull=False).distinct().first()
        obj1 = instance.members.first()
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk__in": [obj1.pk]},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(instance.content_type)

        url = reverse("extras-api:dynamicgroup-members", kwargs={"pk": instance.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["id"], str(obj1.pk))

    def test_get_members_with_depth(self):
        """Test that the `/members/` API endpoint respects the `depth` query parameter."""
        self.add_permissions("extras.view_dynamicgroup")
        instance = DynamicGroup.objects.filter(static_group_associations__isnull=False).distinct().first()
        self.add_permissions(get_permission_for_model(instance.content_type.model_class(), "view"))
        self.add_permissions("dcim.view_devicetype")
        url = reverse("extras-api:dynamicgroup-members", kwargs={"pk": instance.pk})

        # At default depth (0), nested foreign keys only have brief representations (id, object_type, url)
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        results = response.json()["results"]
        self.assertGreater(len(results), 0)
        self.assertNotIn("model", results[0]["device_type"])

        # At depth=1, nested foreign keys are expanded to nested serializer data
        response_depth = self.client.get(f"{url}?depth=1", **self.header)
        self.assertHttpStatus(response_depth, status.HTTP_200_OK)
        results_depth = response_depth.json()["results"]
        self.assertIn("model", results_depth[0]["device_type"])

        # Invalid depth returns HTTP 400
        response_invalid = self.client.get(f"{url}?depth=11", **self.header)
        self.assertHttpStatus(response_invalid, status.HTTP_400_BAD_REQUEST)


class DynamicGroupMembershipTest(DynamicGroupTestMixin, APIViewTestCases.APIViewTestCase):
    model = DynamicGroupMembership
    choices_fields = ["operator"]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        parent = DynamicGroup.objects.create(
            name="parent",
            content_type=cls.content_type,
            filter={},
        )
        parent2 = DynamicGroup.objects.create(
            name="parent2",
            content_type=cls.content_type,
            filter={},
        )
        group1, group2, group3 = cls.groups

        DynamicGroupMembership.objects.create(
            parent_group=parent,
            group=group1,
            operator=DynamicGroupOperatorChoices.OPERATOR_INTERSECTION,
            weight=10,
        )
        DynamicGroupMembership.objects.create(
            parent_group=parent,
            group=group2,
            operator=DynamicGroupOperatorChoices.OPERATOR_UNION,
            weight=20,
        )
        DynamicGroupMembership.objects.create(
            parent_group=parent,
            group=group3,
            operator=DynamicGroupOperatorChoices.OPERATOR_DIFFERENCE,
            weight=30,
        )

        cls.create_data = [
            {
                "parent_group": parent2.pk,
                "group": group1.pk,
                "operator": DynamicGroupOperatorChoices.OPERATOR_INTERSECTION,
                "weight": 10,
            },
            {
                "parent_group": parent2.pk,
                "group": group2.pk,
                "operator": DynamicGroupOperatorChoices.OPERATOR_UNION,
                "weight": 20,
            },
            {
                "parent_group": parent2.pk,
                "group": group3.pk,
                "operator": DynamicGroupOperatorChoices.OPERATOR_DIFFERENCE,
                "weight": 30,
            },
        ]

    # TODO: Either improve test base or or write a more specific test for this model.
    @skip("DynamicGroupMembership has a `name` property but it's the Group name and not exposed on the API")
    def test_list_objects_ascending_ordered(self):
        pass

    @skip("DynamicGroupMembership has a `name` property but it's the Group name and not exposed on the API")
    def test_list_objects_descending_ordered(self):
        pass


class ExportTemplateTest(APIViewTestCases.APIViewTestCase):
    model = ExportTemplate
    create_data = [
        {
            "content_type": "dcim.device",
            "name": "Test Export Template 4",
            "template_code": "{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        },
        {
            "content_type": "dcim.device",
            "name": "Test Export Template 5",
            "template_code": "{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        },
        {
            "content_type": "dcim.device",
            "name": "Test Export Template 6",
            "template_code": "{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        },
    ]
    bulk_update_data = {
        "description": "New description",
    }
    choices_fields = ["owner_content_type", "content_type"]

    @classmethod
    def setUpTestData(cls):
        ct = ContentType.objects.get_for_model(Device)

        ExportTemplate.objects.create(
            content_type=ct,
            name="Export Template 1",
            template_code="{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        )
        ExportTemplate.objects.create(
            content_type=ct,
            name="Export Template 2",
            template_code="{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        )
        ExportTemplate.objects.create(
            content_type=ct,
            name="Export Template 3",
            template_code="{% for obj in queryset %}{{ obj.name }}\n{% endfor %}",
        )


class ExternalIntegrationTest(APIViewTestCases.APIViewTestCase):
    model = ExternalIntegration
    create_data = [
        {
            "name": "Test External Integration 1",
            "remote_url": "ssh://example.com/test1/",
            "verify_ssl": False,
            "timeout": 5,
            "extra_config": "{'foo': 'bar'}",
            "http_method": WebhookHttpMethodChoices.METHOD_DELETE,
            "headers": "{'header': 'fake header'}",
            "ca_file_path": "/this/is/a/file/path",
        },
        {
            "name": "Test External Integration 2",
            "remote_url": "http://example.com/test2/",
            "http_method": WebhookHttpMethodChoices.METHOD_POST,
        },
        {
            "name": "Test External Integration 3",
            "remote_url": "https://example.com/test3/",
            "verify_ssl": True,
            "timeout": 30,
            "extra_config": "{'foo': ['bat', 'baz']}",
            "headers": "{'new_header': 'fake header'}",
            "ca_file_path": "/this/is/a/new/file/path",
        },
    ]
    bulk_update_data = {"timeout": 10, "verify_ssl": True, "extra_config": r"{}"}
    choices_fields = ["http_method"]


class FileProxyTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
):
    model = FileProxy

    @classmethod
    def setUpTestData(cls):
        job = Job.objects.first()
        job_results = (
            JobResult.objects.create(
                job_model=job,
                name=job.class_path,
                date_done=now(),
                status=JobResultStatusChoices.STATUS_SUCCESS,
            ),
            JobResult.objects.create(
                job_model=job,
                name=job.class_path,
                date_done=now(),
                status=JobResultStatusChoices.STATUS_SUCCESS,
            ),
            JobResult.objects.create(
                job_model=job,
                name=job.class_path,
                date_done=now(),
                status=JobResultStatusChoices.STATUS_SUCCESS,
            ),
        )
        cls.file_proxies = []
        for i, job_result in enumerate(job_results):
            file = SimpleUploadedFile(name=f"Output {i}.txt", content=f"Content {i}\n".encode("utf-8"))
            file_proxy = FileProxy.objects.create(name=file.name, file=file, job_result=job_result)
            cls.file_proxies.append(file_proxy)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_download_file_without_permission(self):
        """Test `download` action without permission."""
        url = reverse("extras-api:fileproxy-download", kwargs={"pk": self.file_proxies[0].pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_download_file_with_permission(self):
        """Test `download` action with permission."""
        obj_perm = ObjectPermission(
            name="Test permission", constraints={"pk": self.file_proxies[0].pk}, actions=["view"]
        )
        obj_perm.validated_save()
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
        obj_perm.users.add(self.user)

        # FileProxy permitted by permission
        url = reverse("extras-api:fileproxy-download", kwargs={"pk": self.file_proxies[0].pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        content = b"".join(data for data in response)
        self.assertEqual(content.decode("utf-8"), "Content 0\n")

        # FileProxy not permitted by permission
        url = reverse("extras-api:fileproxy-download", kwargs={"pk": self.file_proxies[1].pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)


class GitRepositoryTest(APIViewTestCases.APIViewTestCase):
    model = GitRepository
    bulk_update_data = {
        "branch": "develop",
    }
    choices_fields = ["provided_contents"]
    slug_source = "name"
    slugify_function = staticmethod(slugify_dashes_to_underscores)

    @classmethod
    def setUpTestData(cls):
        secrets_groups = (
            SecretsGroup.objects.create(name="Secrets Group 1"),
            SecretsGroup.objects.create(name="Secrets Group 2"),
        )

        cls.repos = (
            GitRepository(
                name="Repo 1",
                slug="repo_1",
                remote_url="https://example.com/repo1.git",
                secrets_group=secrets_groups[0],
            ),
            GitRepository(
                name="Repo 2",
                slug="repo_2",
                remote_url="https://example.com/repo2.git",
                secrets_group=secrets_groups[0],
            ),
            GitRepository(name="Repo 3", slug="repo_3", remote_url="https://example.com/repo3.git"),
        )
        for repo in cls.repos:
            repo.save()

        cls.create_data = [
            {
                "name": "New Git Repository 1",
                "slug": "new_git_repository_1",
                "remote_url": "https://example.com/newrepo1.git",
                "secrets_group": secrets_groups[1].pk,
                "provided_contents": ["extras.configcontext", "extras.exporttemplate"],
            },
            {
                "name": "New Git Repository 2",
                "slug": "new_git_repository_2",
                "remote_url": "https://example.com/newrepo2.git",
                "secrets_group": secrets_groups[1].pk,
            },
            {
                "name": "New Git Repository 3",
                "slug": "new_git_repository_3",
                "remote_url": "https://example.com/newrepo3.git",
                "secrets_group": secrets_groups[1].pk,
            },
            {
                "name": "New Git Repository 4",
                "remote_url": "https://example.com/newrepo3.git",
                "secrets_group": secrets_groups[1].pk,
            },
        ]

        # slug is enforced non-editable in clean because we want it to be providable by the user on creation
        # but not modified afterward
        cls.update_data = {
            "name": "A Different Repo Name",
            "remote_url": "https://example.com/fake.git",
        }

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_git_sync_no_celery_worker(self, mock_get_worker_count):
        """Git sync cannot be triggered if Celery is not running."""
        mock_get_worker_count.return_value = 0
        self.add_permissions("extras.change_gitrepository")
        url = reverse("extras-api:gitrepository-sync", kwargs={"pk": self.repos[0].id})
        response = self.client.post(url, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(
            response.data["detail"], "Unable to process request: No celery workers running on queue default."
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_git_sync_nonexistent_repo(self, mock_get_worker_count):
        """Git sync request handles case of a nonexistent repository."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.change_gitrepository")
        url = reverse("extras-api:gitrepository-sync", kwargs={"pk": "11111111-1111-1111-1111-111111111111"})
        response = self.client.post(url, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_git_sync_without_permissions(self, mock_get_worker_count):
        """Git sync request verifies user permissions."""
        mock_get_worker_count.return_value = 1
        url = reverse("extras-api:gitrepository-sync", kwargs={"pk": self.repos[0].id})
        response = self.client.post(url, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1)
    def test_run_git_sync_with_permissions(self, _):
        """Git sync request can be submitted successfully."""
        self.add_permissions("extras.change_gitrepository")
        url = reverse("extras-api:gitrepository-sync", kwargs={"pk": self.repos[0].id})
        response = self.client.post(url, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("message", response.data)
        self.assertIn("job_result", response.data)
        self.assertEqual(response.data["message"], f"Repository {self.repos[0].name} sync job added to queue.")
        self.assertIsInstance(response.data["job_result"], dict)

    @tag("example_app")
    def test_create_with_app_provided_contents(self):
        """Test that `provided_contents` published by an App works."""
        self.add_permissions("extras.add_gitrepository")
        self.add_permissions("extras.change_gitrepository")
        url = self._get_list_url()
        data = {
            "name": "app_test",
            "slug": "app_test",
            "remote_url": "https://localhost/app-test",
            "provided_contents": ["example_app.textfile"],
        }
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(list(response.data["provided_contents"]), data["provided_contents"])

    def test_current_head_is_read_only(self):
        """`current_head` is set by the sync job and must not be writable via the REST API."""
        self.add_permissions("extras.add_gitrepository")
        self.add_permissions("extras.change_gitrepository")
        bogus_sha = "0000000000000000000000000000000000000000"

        # Create: any client-supplied `current_head` should be ignored.
        create_url = self._get_list_url()
        create_data = {
            "name": "read_only_head_create",
            "slug": "read_only_head_create",
            "remote_url": "https://example.com/read_only_head_create.git",
            "current_head": bogus_sha,
        }
        response = self.client.post(create_url, create_data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        created = GitRepository.objects.get(slug="read_only_head_create")
        self.assertEqual(created.current_head, "")
        self.assertNotEqual(response.data["current_head"], bogus_sha)

        # Update: PATCHing `current_head` should not modify the stored value.
        repo = self.repos[0]
        original_head = repo.current_head
        detail_url = self._get_detail_url(repo)
        response = self.client.patch(detail_url, {"current_head": bogus_sha}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        repo.refresh_from_db()
        self.assertEqual(repo.current_head, original_head)
        self.assertNotEqual(response.data["current_head"], bogus_sha)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.datasources.git.get_worker_count", return_value=1)
    def test_run_git_sync_with_constrained_permission(self, _):
        """Git sync returns 404 when the user's change permission doesn't cover the object."""
        # Grant change permission constrained to repos[1] only
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"pk": self.repos[1].pk},
            actions=["change"],
        )
        obj_perm.validated_save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        with mock.patch.object(GitRepository, "sync") as mock_sync:
            # Object outside the constraint: 404, and nothing enqueued
            url = reverse("extras-api:gitrepository-sync", kwargs={"pk": self.repos[0].id})
            response = self.client.post(url, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
            mock_sync.assert_not_called()

            # Object inside the constraint: succeeds
            mock_sync.return_value = JobResult.objects.create(name="git-repository-sync", user=self.user)
            url = reverse("extras-api:gitrepository-sync", kwargs={"pk": self.repos[1].id})
            response = self.client.post(url, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertIn("job_result", response.data)
            mock_sync.assert_called_once_with(user=self.user)


class GraphQLQueryTest(APIViewTestCases.APIViewTestCase):
    model = GraphQLQuery
    create_data = [
        {
            "name": "graphql-query-4",
            "query": "{ query: locations {name} }",
        },
        {
            "name": "graphql-query-5",
            "query": '{ devices(role: "edge") { id, name, role { name } } }',
        },
        {
            "name": "Graphql Query 6",
            "query": '{ devices(role: "edge") { id, name, role { name } } }',
        },
    ]

    choices_fields = ["owner_content_type"]

    @classmethod
    def setUpTestData(cls):
        cls.graphqlqueries = (
            GraphQLQuery(
                name="graphql-query-1",
                query="{ locations {name} }",
            ),
            GraphQLQuery(
                name="graphql-query-2",
                query='{ devices(role: "edge") { id, name, role { name } } }',
            ),
            GraphQLQuery(
                name="graphql-query-3",
                query=BIG_GRAPHQL_DEVICE_QUERY,
            ),
        )

        for query in cls.graphqlqueries:
            query.full_clean()
            query.save()

    def test_run_saved_query(self):
        """Exercise the /run/ API endpoint."""
        self.add_permissions("extras.add_graphqlquery")
        self.add_permissions("extras.change_graphqlquery")
        self.add_permissions("extras.view_graphqlquery")

        url = reverse("extras-api:graphqlquery-run", kwargs={"pk": self.graphqlqueries[0].pk})
        response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual({"data": {"locations": []}, "errors": None}, response.data)

        url = reverse("extras-api:graphqlquery-run", kwargs={"pk": self.graphqlqueries[2].pk})
        response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual({"data": {"devices": []}, "errors": None}, response.data)


# TODO(Glenn): Standardize to APIViewTestCase (needs create & update tests)
class ImageAttachmentTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
    APIViewTestCases.DeleteObjectViewTestCase,
):
    model = ImageAttachment
    choices_fields = ["content_type"]

    @classmethod
    def _png_bytes(cls):
        """Return the bytes of a minimal valid 1x1 PNG, generated via Pillow so it always validates."""
        from io import BytesIO

        from PIL import Image

        buf = BytesIO()
        Image.new("RGBA", (1, 1)).save(buf, format="PNG")
        return buf.getvalue()

    @classmethod
    def setUpTestData(cls):
        ct = ContentType.objects.get_for_model(Location)

        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()

        # These fixtures exist for GET/LIST/DELETE coverage and use placeholder image paths so they
        # don't write to media storage. Tests that PATCH or otherwise round-trip through the API
        # should create their own ImageAttachment via SimpleUploadedFile so the underlying file
        # actually exists on disk.
        ImageAttachment.objects.create(
            content_type=ct,
            object_id=location.pk,
            name="Image Attachment 1",
            image="http://example.com/image1.png",
            image_height=100,
            image_width=100,
        )
        ImageAttachment.objects.create(
            content_type=ct,
            object_id=location.pk,
            name="Image Attachment 2",
            image="http://example.com/image2.png",
            image_height=100,
            image_width=100,
        )
        ImageAttachment.objects.create(
            content_type=ct,
            object_id=location.pk,
            name="Image Attachment 3",
            image="http://example.com/image3.png",
            image_height=100,
            image_width=100,
        )

    def _create_real_image_attachment(self, *, name, location):
        """Create an ImageAttachment whose underlying file is actually written to media storage."""
        return ImageAttachment.objects.create(
            content_type=ContentType.objects.get_for_model(Location),
            object_id=location.pk,
            name=name,
            image=SimpleUploadedFile(name=f"{name}.png", content=self._png_bytes(), content_type="image/png"),
        )

    # TODO: Unskip after resolving #2908, #2909
    @skip("DRF's built-in OrderingFilter triggering natural key attribute error in our base")
    def test_list_objects_ascending_ordered(self):
        pass

    @skip("DRF's built-in OrderingFilter triggering natural key attribute error in our base")
    def test_list_objects_descending_ordered(self):
        pass

    def test_create_enforces_view_permission_on_parent(self):
        """The GFK validation block must enforce view permission on the parent object on create."""
        location_ct = ContentType.objects.get_for_model(Location)
        campus_lt = LocationType.objects.get(name="Campus")
        permitted, forbidden = Location.objects.filter(location_type=campus_lt)[:2]
        self.add_permissions("extras.add_imageattachment")
        obj_perm = ObjectPermission(
            name="View permitted location only",
            constraints={"pk": str(permitted.pk)},
            actions=["view"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(location_ct)

        with self.subTest("Viewable parent succeeds"):
            response = self.client.post(
                self._get_list_url(),
                data={
                    "content_type": "dcim.location",
                    "object_id": str(permitted.pk),
                    "name": "Permitted attachment",
                    "image": SimpleUploadedFile(name="img.png", content=self._png_bytes(), content_type="image/png"),
                },
                format="multipart",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_201_CREATED)

        with self.subTest("Non-viewable parent is rejected"):
            response = self.client.post(
                self._get_list_url(),
                data={
                    "content_type": "dcim.location",
                    "object_id": str(forbidden.pk),
                    "name": "Forbidden attachment",
                    "image": SimpleUploadedFile(name="img.png", content=self._png_bytes(), content_type="image/png"),
                },
                format="multipart",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIn("object_id", response.data)
            self.assertFalse(ImageAttachment.objects.filter(name="Forbidden attachment").exists())

    def test_partial_update_skips_gfk_validation_when_unchanged(self):
        """A PATCH that doesn't touch content_type or object_id must not require parent view permission."""
        campus_lt = LocationType.objects.get(name="Campus")
        location = Location.objects.filter(location_type=campus_lt).first()
        instance = self._create_real_image_attachment(name="To be renamed", location=location)
        # Note: deliberately NOT granting any view permission on the parent Location.
        self.add_permissions("extras.view_imageattachment", "extras.change_imageattachment")

        response = self.client.patch(
            self._get_detail_url(instance),
            {"name": "Renamed via PATCH"},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertEqual(instance.name, "Renamed via PATCH")

    def test_partial_update_changing_object_id_enforces_view_permission(self):
        """A PATCH that changes only object_id must validate the new target against parent view permission."""
        location_ct = ContentType.objects.get_for_model(Location)
        campus_lt = LocationType.objects.get(name="Campus")
        original_location = Location.objects.filter(location_type=campus_lt).first()
        instance = self._create_real_image_attachment(name="Re-targetable", location=original_location)
        # Pick another campus location not already used by the attachment.
        other = Location.objects.filter(location_type=campus_lt).exclude(pk=instance.object_id).first()
        self.add_permissions("extras.view_imageattachment", "extras.change_imageattachment")

        with self.subTest("Re-target to a viewable Location succeeds"):
            obj_perm = ObjectPermission(
                name="View both locations",
                constraints={"pk__in": [str(instance.object_id), str(other.pk)]},
                actions=["view"],
            )
            obj_perm.save()
            obj_perm.users.add(self.user)
            obj_perm.object_types.add(location_ct)

            response = self.client.patch(
                self._get_detail_url(instance),
                {"object_id": str(other.pk)},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            instance.refresh_from_db()
            self.assertEqual(instance.object_id, other.pk)

        with self.subTest("Re-target to a non-viewable Location is rejected"):
            # Tighten the permission so `other` is no longer viewable; instance is still viewable.
            obj_perm.constraints = {"pk": str(instance.object_id)}
            obj_perm.save()
            # Find a third Location the user can't see.
            third = (
                Location.objects.filter(location_type=campus_lt).exclude(pk__in=[instance.object_id, other.pk]).first()
            )
            self.assertIsNotNone(third, "Test fixture needs a third Campus Location")

            response = self.client.patch(
                self._get_detail_url(instance),
                {"object_id": str(third.pk)},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertIn("object_id", response.data)
            instance.refresh_from_db()
            self.assertNotEqual(instance.object_id, third.pk)


class JobTest(
    # note no CreateObjectViewTestCase - we do not support user creation of Job records
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
    APIViewTestCases.UpdateObjectViewTestCase,
    APIViewTestCases.DeleteObjectViewTestCase,
    APIViewTestCases.NotesURLViewTestCase,
):
    """Test cases for the Jobs REST API."""

    model = Job
    choices_fields = None

    def setUp(self):
        super().setUp()
        self.default_job_name = "api_test_job.APITestJob"
        self.job_class = get_job(self.default_job_name)
        self.assertIsNotNone(self.job_class)
        self.job_model = Job.objects.get_for_class_path(self.default_job_name)
        self.job_model.enabled = True
        self.job_model.validated_save()

        device_role = Role.objects.get_for_model(Device).first()
        self.job_proper_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": device_role.pk,
        }
        # `var4` is an object variable, which only accepts objects the user may view
        self.add_permissions("extras.view_role")

    @classmethod
    def setUpTestData(cls):
        cls.update_data = {
            # source, module_name, job_class_name, installed are NOT editable
            "grouping_override": True,
            "grouping": "Overridden grouping",
            "name_override": True,
            "name": "Overridden name",
            "description_override": True,
            "description": "This is an overridden description.",
            "enabled": True,
            "dryrun_default_override": True,
            "dryrun_default": True,
            "hidden_override": True,
            "hidden": True,
            "soft_time_limit_override": True,
            "soft_time_limit": 350.1,
            "time_limit_override": True,
            "time_limit": 650,
            "has_sensitive_variables": False,
            "has_sensitive_variables_override": True,
        }
        cls.bulk_update_data = {
            "enabled": True,
            "has_sensitive_variables": False,
            "has_sensitive_variables_override": True,
        }

    run_success_response_status = status.HTTP_201_CREATED

    def get_run_url(self, class_path="api_test_job.APITestJob"):
        job_model = Job.objects.get_for_class_path(class_path)
        return reverse("extras-api:job-run", kwargs={"pk": job_model.pk})

    def get_deletable_object(self):
        """
        Get an instance that can be deleted.
        Exclude system jobs
        """
        # filter out the system jobs:
        queryset = self._get_queryset().exclude(module_name__startswith="nautobot.")
        instance = get_deletable_objects(self.model, queryset).first()
        if instance is None:
            self.fail("Couldn't find a single deletable object!")
        return instance

    def get_deletable_object_pks(self):
        """
        Get a list of PKs corresponding to jobs that can be safely bulk-deleted.
        Exclude system jobs
        """
        queryset = self._get_queryset().exclude(module_name__startswith="nautobot.")
        instances = get_deletable_objects(self.model, queryset).values_list("pk", flat=True)[:3]
        if len(instances) < 3:
            self.fail(f"Couldn't find 3 deletable objects, only found {len(instances)}!")
        return instances

    def test_delete_system_jobs_fail(self):
        self.add_permissions("extras.delete_job")
        instance = self._get_queryset().filter(module_name__startswith="nautobot.").first()
        job_name = instance.name
        url = self._get_detail_url(instance)
        self.client.delete(url, **self.header)
        # assert Job still exists
        self.assertTrue(self._get_queryset().filter(name=job_name).exists())
        self.user.is_superuser = True
        self.client.delete(url, **self.header)
        # assert Job still exists
        self.assertTrue(self._get_queryset().filter(name=job_name).exists())

    def test_list_jobs_avoids_job_queues_n_plus_one(self):
        """Serializing the jobs list must not query each Job's queues separately."""
        self.add_permissions("extras.view_job")
        self.assertGreater(Job.objects.count(), 10)
        url = reverse("extras-api:job-list")
        with AssertNoRepeatedQueries(self, threshold=10):
            response = self.client.get(f"{url}?limit=0", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_get_job_variables(self):
        """Test the job/<pk>/variables API endpoint."""
        self.add_permissions("extras.view_job")
        route = get_route_for_model(self.model, "variables", api=True)
        response = self.client.get(reverse(route, kwargs={"pk": self.job_model.pk}), **self.header)
        self.assertEqual(4, len(response.data))  # 4 variables, in order
        self.assertEqual(response.data[0], {"name": "var1", "type": "StringVar", "required": True})
        self.assertEqual(response.data[1], {"name": "var2", "type": "IntegerVar", "required": True})
        self.assertEqual(response.data[2], {"name": "var3", "type": "BooleanVar", "required": False})
        self.assertEqual(
            response.data[3],
            {"name": "var4", "type": "ObjectVar", "required": True, "model": "extras.role"},
        )

    def test_get_job_variables_by_name(self):
        """Test the job/<name>/variables API endpoint."""
        self.add_permissions("extras.view_job")
        route = get_route_for_model(self.model, "variables", api=True)
        response = self.client.get(reverse(route, kwargs={"name": self.job_model.name}), **self.header)
        self.assertEqual(4, len(response.data))  # 4 variables, in order
        self.assertEqual(response.data[0], {"name": "var1", "type": "StringVar", "required": True})
        self.assertEqual(response.data[1], {"name": "var2", "type": "IntegerVar", "required": True})
        self.assertEqual(response.data[2], {"name": "var3", "type": "BooleanVar", "required": False})
        self.assertEqual(
            response.data[3],
            {"name": "var4", "type": "ObjectVar", "required": True, "model": "extras.role"},
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_run_job_anonymous_not_permitted(self):
        """The run_job endpoint should NOT allow anonymous users to submit jobs."""
        url = self.get_run_url()
        with disable_warnings("django.request"):
            response = self.client.post(url)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_without_permission(self, mock_get_worker_count):
        """Job run request enforces user permissions."""
        mock_get_worker_count.return_value = 1
        url = self.get_run_url()
        with disable_warnings("django.request"):
            response = self.client.post(url, {}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_object_permissions(self, mock_get_worker_count):
        """The run_job endpoint should enforce object-level permissions."""
        mock_get_worker_count.return_value = 1
        obj_perm = ObjectPermission(
            name="Test permission",
            constraints={"module_name__in": ["pass_job", "fail"]},
            actions=["run"],
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))

        # Try post to unpermitted job
        url = self.get_run_url()
        with disable_warnings("django.request"):
            response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)

        # Try post to permitted job
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        job_model.enabled = True
        job_model.validated_save()
        url = self.get_run_url("pass_job.TestPassJob")
        response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_not_enabled(self, mock_get_worker_count):
        """Job run request enforces the Job.enabled flag."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_model = Job.objects.get_for_class_path(self.default_job_name)
        job_model.enabled = False
        job_model.save()

        url = self.get_run_url()
        with disable_warnings("django.request"):
            response = self.client.post(url, {}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_not_installed(self, mock_get_worker_count):
        """Job run request enforces the Job.installed flag."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_model = Job(
            module_name="uninstalled_module",
            job_class_name="NoSuchJob",
            grouping="Uninstalled Module",
            name="No such job",
            installed=False,
            enabled=True,
            default_job_queue=JobQueue.objects.get(name="default", queue_type=JobQueueTypeChoices.TYPE_CELERY),
        )
        job_model.validated_save()

        url = self.get_run_url("uninstalled_module.NoSuchJob")
        with disable_warnings("django.request"):
            response = self.client.post(url, {}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_405_METHOD_NOT_ALLOWED)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_no_worker(self, mock_get_worker_count):
        """Job run cannot be requested if Celery is not running."""
        mock_get_worker_count.return_value = 0
        self.add_permissions("extras.run_job")
        class_path = "api_test_job.APITestJob"
        job_model = Job.objects.get_for_class_path(class_path)
        # Make sure no queues are associated with it so it is using the celery default queue.
        # And the error message is deterministic on line 1573
        job_model.job_queues.set([])
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": device_role.pk,
        }

        data = {
            "data": job_data,
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(
            response.data["detail"],
            f"Unable to process request: No celery workers running on queue {job_model.default_job_queue.name}.",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_object_var(self, mock_get_worker_count):
        """Job run requests can reference objects by their primary keys."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": device_role.pk,
        }

        data = {
            "data": job_data,
            "schedule": {
                "name": "test",
                "interval": "future",
                "start_time": str(now() + timedelta(minutes=1)),
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        schedule = ScheduledJob.objects.last()
        self.assertEqual(schedule.kwargs["var4"], str(device_role.pk))

        self.assertIn("scheduled_job", response.data)
        self.assertIn("job_result", response.data)
        self.assertEqual(response.data["scheduled_job"]["id"], str(schedule.pk))
        self.assertEqual(response.data["scheduled_job"]["url"], self.absolute_api_url(schedule))
        self.assertEqual(response.data["scheduled_job"]["name"], schedule.name)
        # Python < 3.11 doesn't understand the datetime string "2023-04-27T18:33:16.017865Z",
        # but it *does* understand the string "2023-04-27T18:33:17.330836+00:00"
        self.assertEqual(
            datetime.fromisoformat(response.data["scheduled_job"]["start_time"].replace("Z", "+00:00")),
            schedule.start_time,
        )
        self.assertEqual(response.data["scheduled_job"]["interval"], schedule.interval)
        self.assertIsNone(response.data["job_result"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_object_var_no_schedule(self, mock_get_worker_count):
        """
        Run a job with `approval_required` without providing a schedule.

        Assert an immediate schedule that enforces it.
        """
        ApprovalWorkflowDefinition.objects.create(
            name="Test Approval Workflow Definition 1",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        # Do the stuff.
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": device_role.pk,
        }

        data = {
            "data": job_data,
            # schedule is omitted
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Assert that a JobResult for this job was NOT created.
        self.assertFalse(JobResult.objects.filter(name=self.job_model.name).exists())

        # Assert that we have an immediate ScheduledJob and that it matches the job_model.
        schedule = ScheduledJob.objects.last()
        self.assertIsNotNone(schedule)
        self.assertEqual(schedule.interval, JobExecutionType.TYPE_FUTURE)
        self.assertTrue(schedule.approval_required)
        self.assertEqual(schedule.kwargs["var4"], str(device_role.pk))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    @mock.patch("nautobot.extras.models.jobs.JobResult.enqueue_job")
    def test_run_job_filtered_approval(self, mock_enqueue_job, mock_get_worker_count):
        """
        Run a job with a defined approval workflow whose filter should or should not include it.
        """
        workflow = ApprovalWorkflowDefinition(
            name="Test Approval Workflow Definition 1",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
            model_constraints={"job_model__job_class_name": "APITestJob"},
        )
        workflow.validated_save()

        # Do the stuff.
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": device_role.pk,
        }

        data = {
            "data": job_data,
            # schedule is omitted
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Assert that a JobResult for this job was NOT created.
        self.assertFalse(JobResult.objects.filter(name=self.job_model.name).exists())

        # Assert that we have an immediate ScheduledJob and that it matches the job_model.
        schedule = ScheduledJob.objects.last()
        self.assertIsNotNone(schedule)
        self.assertEqual(schedule.interval, JobExecutionType.TYPE_FUTURE)
        self.assertTrue(schedule.approval_required)
        self.assertEqual(schedule.kwargs["var4"], str(device_role.pk))
        mock_enqueue_job.assert_not_called()

        # Change the workflow definition so that it no longer applies to this job model
        workflow.model_constraints = {"job_model__job_class_name__istartswith": "SomeOtherJob"}
        workflow.validated_save()

        mock_enqueue_job.return_value = None
        deserialized_data = self.job_class.deserialize_data(job_data)
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)
        expected_enqueue_job_args = (self.job_model, self.user)
        expected_enqueue_job_kwargs = {
            "job_queue": self.job_model.default_job_queue,
            "job_kwargs": self.job_class.serialize_data(deserialized_data),
        }
        mock_enqueue_job.assert_called_with(*expected_enqueue_job_args, **expected_enqueue_job_kwargs)
        # No new scheduled job should be created
        self.assertEqual(schedule, ScheduledJob.objects.last())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    @mock.patch("nautobot.extras.models.jobs.JobResult.enqueue_job")
    def test_run_job_object_var_lookup(self, mock_enqueue_job, mock_get_worker_count):
        """Job run requests can reference objects by their attributes."""
        mock_get_worker_count.return_value = 1
        mock_enqueue_job.return_value = None
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": {"name": device_role.name},
        }

        # This handles things like ObjectVar fields looked up by non-UUID
        # Jobs are executed with deserialized data
        deserialized_data = self.job_class.deserialize_data(job_data)
        self.job_model.job_queues.set([])

        self.assertEqual(
            deserialized_data,
            {"var1": "FooBar", "var2": 123, "var3": False, "var4": device_role},
        )

        url = self.get_run_url()
        response = self.client.post(url, {"data": job_data}, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Ensure the enqueue_job args deserialize to the same as originally inputted
        expected_enqueue_job_args = (self.job_model, self.user)
        expected_enqueue_job_kwargs = {
            "job_queue": self.job_model.default_job_queue,
            "job_kwargs": self.job_class.serialize_data(deserialized_data),
        }
        mock_enqueue_job.assert_called_with(*expected_enqueue_job_args, **expected_enqueue_job_kwargs)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_response_job_result(self, mock_get_worker_count):
        """Test job run response contains nested job result."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": {"name": device_role.name},
        }

        url = self.get_run_url()
        response = self.client.post(url, {"data": job_data}, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        job_result = JobResult.objects.filter(name=self.job_model.name).latest()

        self.assertIn("scheduled_job", response.data)
        self.assertIn("job_result", response.data)
        self.assertIsNone(response.data["scheduled_job"])
        data_job_result = response.data["job_result"]
        expected_data_job_result = JobResultSerializer(job_result, context={"request": response.wsgi_request}).data
        self.assertEqual(data_job_result, expected_data_job_result)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_with_both_task_queue_and_job_queue_specified(self, mock_get_worker_count):
        """Test job run response contains nested job result."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        device_role = Role.objects.get_for_model(Device).first()
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var4": {"name": device_role.name},
        }

        url = self.get_run_url()
        response = self.client.post(
            url,
            {
                "data": job_data,
                "task_queue": "default",
                "job_queue": "default",
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            "task_queue and job_queue are both specified. Please specify only one or another.", str(response.content)
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_file_data_commit(self, mock_get_worker_count):
        """Job run requests can reference objects by their attributes."""

        test_file = SimpleUploadedFile(name="test_file.txt", content=b"I am content.\n")

        job_model = Job.objects.get_for_class_path("field_order.TestFieldOrder")
        job_model.enabled = True
        job_model.validated_save()

        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_data = {
            "var2": "Ground control to Major Tom",
            "var23": "Commencing countdown, engines on",
            "var1": test_file,
        }

        url = self.get_run_url(class_path="field_order.TestFieldOrder")
        response = self.client.post(url, data=job_data, **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_file_data_only(self, mock_get_worker_count):
        """Job run requests can reference objects by their attributes."""

        test_file = SimpleUploadedFile(name="test_file.txt", content=b"I am content.\n")

        job_model = Job.objects.get_for_class_path("field_order.TestFieldOrder")
        job_model.enabled = True
        job_model.validated_save()

        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_data = {
            "var2": "Ground control to Major Tom",
            "var23": "Commencing countdown, engines on",
            "var1": test_file,
        }

        url = self.get_run_url(class_path="field_order.TestFieldOrder")
        response = self.client.post(url, data=job_data, **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_file_data_schedule(self, mock_get_worker_count):
        """Job run requests can reference objects by their attributes."""

        test_file = SimpleUploadedFile(name="test_file.txt", content=b"I am content.\n")

        job_model = Job.objects.get_for_class_path("field_order.TestFieldOrder")
        job_model.enabled = True
        job_model.validated_save()

        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_data = {
            "var2": "Ground control to Major Tom",
            "var23": "Commencing countdown, engines on",
            "var1": test_file,
            "_schedule_start_time": str(now() + timedelta(minutes=1)),
            "_schedule_interval": "future",
            "_schedule_name": "test",
        }

        url = self.get_run_url(class_path="field_order.TestFieldOrder")
        response = self.client.post(url, data=job_data, **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_future(self, mock_get_worker_count):
        """In addition to the base test case provided by JobAPIRunTestMixin, also verify the JSON response data."""
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "schedule": {
                "start_time": str(now() + timedelta(minutes=1)),
                "interval": "future",
                "name": "test",
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        schedule = ScheduledJob.objects.last()
        self.assertIn("scheduled_job", response.data)
        self.assertIn("job_result", response.data)
        self.assertEqual(response.data["scheduled_job"]["id"], str(schedule.pk))
        self.assertEqual(response.data["scheduled_job"]["url"], self.absolute_api_url(schedule))
        self.assertEqual(response.data["scheduled_job"]["name"], schedule.name)
        # Python < 3.11 doesn't understand the datetime string "2023-04-27T18:33:16.017865Z",
        # but it *does* understand the string "2023-04-27T18:33:17.330836+00:00"
        self.assertEqual(
            datetime.fromisoformat(response.data["scheduled_job"]["start_time"].replace("Z", "+00:00")),
            schedule.start_time,
        )
        self.assertEqual(response.data["scheduled_job"]["interval"], schedule.interval)
        self.assertIsNone(response.data["job_result"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_a_job_with_sensitive_variables_for_future(self, mock_get_worker_count):
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_model = Job.objects.get(job_class_name="TestHasSensitiveVariables")
        job_model.enabled = True
        job_model.validated_save()

        url = reverse("extras-api:job-run", kwargs={"pk": job_model.pk})
        data = {
            "data": {},
            "schedule": {
                "start_time": str(now() + timedelta(minutes=1)),
                "interval": "future",
                "name": "test",
            },
        }

        # url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data["schedule"]["interval"][0],
            "Unable to schedule job: Job may have sensitive input variables",
        )

    @tag("example_app")
    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_a_job_with_sensitive_variables_when_approval_workflow_defined(self, mock_get_worker_count):
        ApprovalWorkflowDefinition.objects.create(
            name="Test Approval Workflow Definition 1",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")

        job_model = Job.objects.get(job_class_name="ExampleJob")
        job_model.enabled = True
        job_model.has_sensitive_variables = True
        job_model.save()

        url = reverse("extras-api:job-run", kwargs={"pk": job_model.pk})
        data = {
            "data": {"some_json_data": {"var1": "x"}},
            "schedule": {
                "interval": "immediately",
                "name": "test",
            },
        }

        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data[0],
            "Unable to run or schedule job: "
            "This job is flagged as possibly having sensitive variables but also has an applicable approval workflow definition."
            "Modify or remove the approval workflow definition or modify the job to set `has_sensitive_variables` to False.",
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count", return_value=1)
    def test_run_a_job_with_sensitive_variables_immediately(self, _):
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "schedule": {
                "interval": "immediately",
                "name": "test",
            },
        }
        self.job_model.has_sensitive_variables = True
        self.job_model.has_sensitive_variables_override = True
        self.job_model.validated_save()

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        job_result = JobResult.objects.get(name=self.job_model.name)
        self.assertEqual(job_result.task_kwargs, {})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_future_past(self, mock_get_worker_count):
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "schedule": {
                "start_time": str(now() - timedelta(minutes=1)),
                "interval": "future",
                "name": "test",
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_interval(self, mock_get_worker_count):
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "schedule": {
                "start_time": str(now() + timedelta(minutes=1)),
                "interval": "hourly",
                "name": "test",
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        schedule = ScheduledJob.objects.last()

        self.assertIn("scheduled_job", response.data)
        self.assertIn("job_result", response.data)
        self.assertEqual(response.data["scheduled_job"]["id"], str(schedule.pk))
        self.assertEqual(response.data["scheduled_job"]["url"], self.absolute_api_url(schedule))
        self.assertEqual(response.data["scheduled_job"]["name"], schedule.name)
        # Python < 3.11 doesn't understand the datetime string "2023-04-27T18:33:16.017865Z",
        # but it *does* understand the string "2023-04-27T18:33:17.330836+00:00"
        self.assertEqual(
            datetime.fromisoformat(response.data["scheduled_job"]["start_time"].replace("Z", "+00:00")),
            schedule.start_time,
        )
        self.assertEqual(response.data["scheduled_job"]["interval"], schedule.interval)
        self.assertIsNone(response.data["job_result"])

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_job_with_invalid_data(self):
        self.add_permissions("extras.run_job")

        data = {
            "data": "invalid",
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {"errors": ["Job data needs to be a dict"]})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_job_with_wrong_data(self):
        self.add_permissions("extras.run_job")
        job_data = {
            "var1": "FooBar",
            "var2": 123,
            "var3": False,
            "var5": "wrong",
        }

        data = {
            "data": job_data,
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {"errors": {"var5": ["Job data contained an unknown property"]}})

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_job_with_unviewable_object(self):
        """An object variable can't be given an object the user may not view, which is reported as nonexistent."""
        self.add_permissions("extras.run_job")
        self.remove_permissions("extras.view_role")
        hidden_role = Role.objects.create(name="Hidden Job Role")
        self.add_permissions("extras.view_role", constraints={"name": "Visible Job Role"})
        url = self.get_run_url()

        def errors_for(role_pk):
            data = {"data": {**self.job_proper_data, "var4": str(role_pk)}}
            response = self.client.post(url, data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            return response.data

        self.assertEqual(errors_for(hidden_role.pk), errors_for(uuid.uuid4()))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_job_with_missing_data(self):
        self.add_permissions("extras.run_job")

        job_data = {
            "var1": "FooBar",
            "var3": False,
        }

        data = {
            "data": job_data,
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data, {"errors": {"var2": ["This field is required."], "var4": ["This field is required."]}}
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_run_job_with_invalid_task_queue(self):
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "task_queue": "invalid",
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data,
            {"task_queue": ['"invalid" is not a valid choice.']},
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count", return_value=1)
    def test_run_job_with_valid_task_queue(self, _):
        self.add_permissions("extras.run_job")
        d = Role.objects.get_for_model(Device).first()
        data = {
            "data": {"var1": "x", "var2": 1, "var3": False, "var4": d.pk},
            "task_queue": settings.CELERY_TASK_DEFAULT_QUEUE,
        }
        jq, _ = JobQueue.objects.get_or_create(
            name=settings.CELERY_TASK_DEFAULT_QUEUE, defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        self.job_model.job_queues.set([jq])
        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    @mock.patch("nautobot.extras.api.views.get_worker_count", return_value=1)
    def test_run_job_with_default_queue_with_empty_job_model_job_queues(self, _):
        self.add_permissions("extras.run_job")
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        data = {
            "task_queue": job_model.default_job_queue.name,
        }

        job_model.job_queues.set([])
        job_model.enabled = True
        job_model.validated_save()
        url = self.get_run_url("pass_job.TestPassJob")
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_job_with_approval_workflow_defined_triggers_approval_workflow(self, mock_get_worker_count):
        """Test that jobs with approval workflow definition for both immediate and scheduled execution triggers approval workflow."""
        ApprovalWorkflowDefinition.objects.create(
            name="Test Approval Workflow Definition 1",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        url = self.get_run_url()

        # Test scenarios
        test_cases = [
            {
                "name": "immediate_execution",
                "data": {
                    "data": self.job_proper_data,
                    # schedule is omitted - should create immediate schedule
                },
                "expected_interval": JobExecutionType.TYPE_FUTURE,
                "expected_name": None,
            },
            {
                "name": "scheduled_execution",
                "data": {
                    "data": self.job_proper_data,
                    "schedule": {
                        "interval": JobExecutionType.TYPE_FUTURE,
                        "name": "test_scheduled_job",
                        "start_time": (now() + timedelta(minutes=1)).isoformat(),
                    },
                },
                "expected_interval": JobExecutionType.TYPE_FUTURE,
                "expected_name": "test_scheduled_job",
            },
        ]

        for test_case in test_cases:
            with self.subTest(execution_type=test_case["name"]):
                # Clear any existing scheduled jobs from previous subtest
                ScheduledJob.objects.all().delete()
                JobResult.objects.filter(name=self.job_model.name).delete()

                response = self.client.post(url, test_case["data"], format="json", **self.header)
                self.assertHttpStatus(response, self.run_success_response_status)

                # Assert that a JobResult was NOT created (job is pending approval)
                self.assertFalse(JobResult.objects.filter(name=self.job_model.name).exists())

                # Assert that a ScheduledJob was created and has approval workflow
                scheduled_job = ScheduledJob.objects.last()
                self.assertIsNotNone(scheduled_job)
                self.assertEqual(scheduled_job.interval, test_case["expected_interval"])

                if test_case["expected_name"]:
                    self.assertEqual(scheduled_job.name, test_case["expected_name"])

                self.assertTrue(scheduled_job.associated_approval_workflows.exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    @mock.patch("nautobot.extras.models.jobs.JobResult.enqueue_job")
    def test_run_job_string_dryrun_does_not_bypass_approval(self, mock_enqueue_job, mock_get_worker_count):
        """A string `dryrun` value must not bypass a required approval workflow.

        The approval gate must consult the validated (cleaned) value: a raw string such as
        "false" is truthy and, if read directly from the request, would skip approval entirely.
        """
        ApprovalWorkflowDefinition.objects.create(
            name="Dryrun Bypass Workflow",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )
        dryrun_job_model = Job.objects.get_for_class_path("dry_run.TestDryRun")
        dryrun_job_model.enabled = True
        # An approval workflow cannot coexist with sensitive variables; force this off for the test.
        dryrun_job_model.has_sensitive_variables_override = True
        dryrun_job_model.has_sensitive_variables = False
        dryrun_job_model.validated_save()

        mock_get_worker_count.return_value = 1
        mock_enqueue_job.return_value = JobResult.objects.create(name="dryrun-approval-guard", user=self.user)
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        url = self.get_run_url(class_path="dry_run.TestDryRun")

        # "false" is a truthy string; the cleaned DryRunVar value is False, so approval still applies.
        response = self.client.post(url, {"data": {"dryrun": "false"}}, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # The job must be held for approval, not enqueued for immediate execution.
        mock_enqueue_job.assert_not_called()
        scheduled_job = ScheduledJob.objects.filter(job_model=dryrun_job_model).last()
        self.assertIsNotNone(scheduled_job)
        self.assertTrue(scheduled_job.associated_approval_workflows.exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_immediate_job_with_no_approval_workflow_defined(self, mock_get_worker_count):
        """
        Run an immediate job with no approval workflow defined.
        Should succeed and execute immediately.
        """
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_jobresult")

        data = {
            "data": self.job_proper_data,
            # schedule is omitted - should create immediate schedule
        }

        count_scheduled_job = ScheduledJob.objects.count()

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Assert no ScheduledJob was created (job ran immediately)
        self.assertEqual(ScheduledJob.objects.count(), count_scheduled_job)

        # Assert JobResult was created
        result = JobResult.objects.latest()
        self.assertEqual(result.name, self.job_model.name)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_scheduled_job_triggers_approval_workflow_if_defined(self, mock_get_worker_count):
        """
        Run a scheduled job with approval workflow defined.
        Should trigger approval workflow for scheduled jobs.
        """
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        ApprovalWorkflowDefinition.objects.create(
            name="Approval Definition",
            model_content_type=ContentType.objects.get_for_model(ScheduledJob),
            weight=0,
        )

        start_time = now() + timedelta(minutes=1)
        data = {
            "data": self.job_proper_data,
            "schedule": {
                "interval": JobExecutionType.TYPE_FUTURE,
                "name": "test_scheduled_job",
                "start_time": start_time.isoformat(),
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Assert that a ScheduledJob was created and has approval workflow
        scheduled_job = ScheduledJob.objects.last()
        self.assertIsNotNone(scheduled_job)
        self.assertEqual(scheduled_job.interval, JobExecutionType.TYPE_FUTURE)
        self.assertEqual(scheduled_job.name, "test_scheduled_job")
        self.assertTrue(scheduled_job.associated_approval_workflows.exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    @mock.patch("nautobot.extras.api.views.get_worker_count")
    def test_run_scheduled_job_with_no_approval_workflow_defined(self, mock_get_worker_count):
        """
        Run a scheduled job with no approval workflow defined.
        Should succeed and create scheduled job without approval workflow.
        """
        mock_get_worker_count.return_value = 1
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob")

        start_time = now() + timedelta(minutes=1)
        data = {
            "data": self.job_proper_data,
            "schedule": {
                "interval": JobExecutionType.TYPE_FUTURE,
                "name": "test_scheduled_job",
                "start_time": start_time.isoformat(),
            },
        }

        url = self.get_run_url()
        response = self.client.post(url, data, format="json", **self.header)
        self.assertHttpStatus(response, self.run_success_response_status)

        # Assert that a ScheduledJob was created without approval workflow
        scheduled_job = ScheduledJob.objects.last()
        self.assertIsNotNone(scheduled_job)
        self.assertEqual(scheduled_job.interval, JobExecutionType.TYPE_FUTURE)
        self.assertEqual(scheduled_job.name, "test_scheduled_job")
        self.assertFalse(scheduled_job.associated_approval_workflows.exists())

    # TODO: Either improve test base or or write a more specific test for this model.
    @skip("Job has a `name` property but grouping is also used to sort Jobs")
    def test_list_objects_ascending_ordered(self):
        pass

    @skip("Job has a `name` property but grouping is also used to sort Jobs")
    def test_list_objects_descending_ordered(self):
        pass


class JobHookTest(APIViewTestCases.APIViewTestCase):
    model = JobHook
    choices_fields = []
    update_data = {
        "name": "Overridden name",
        "enabled": False,
        "type_create": True,
        "type_update": True,
        "type_delete": False,
    }
    bulk_update_data = {
        "enabled": False,
        "type_create": True,
        "type_update": True,
        "type_delete": False,
    }

    @classmethod
    def setUpTestData(cls):
        jhr_log = Job.objects.get(job_class_name="TestJobHookReceiverLog")
        jhr_log.enabled = True
        jhr_log.save()
        jhr_change = Job.objects.get(job_class_name="TestJobHookReceiverChange")
        jhr_change.enabled = True
        jhr_change.save()
        jhr_fail = Job.objects.get(job_class_name="TestJobHookReceiverFail")
        jhr_fail.enabled = True
        jhr_fail.save()

        cls.create_data = [
            {
                "name": "JobHook4",
                "content_types": ["dcim.consoleport"],
                "type_delete": True,
                "job": jhr_log.pk,
                "enabled": False,
                "conditions": [{"type": "expression", "source": "data.name", "negate": False}],
            },
            {
                "name": "JobHook5",
                "content_types": ["dcim.consoleport"],
                "type_delete": True,
                "job": jhr_change.pk,
                "enabled": False,
            },
            {
                "name": "JobHook6",
                "content_types": ["dcim.consoleport"],
                "type_delete": True,
                "job": jhr_fail.pk,
                "enabled": False,
            },
        ]
        cls.job_hooks = (
            JobHook(
                name="JobHook1",
                job=jhr_log,
                type_create=True,
                type_delete=True,
                conditions=[{"type": "preset", "preset": "field_changed", "values": {"field": "model"}}],
            ),
            JobHook(
                name="JobHook2",
                job=jhr_change,
                type_create=True,
                type_delete=True,
            ),
            JobHook(
                name="JobHook3",
                job=jhr_fail,
                type_create=True,
                type_delete=True,
            ),
        )

        obj_type = ContentType.objects.get_for_model(DeviceType)

        for job_hook in cls.job_hooks:
            job_hook.save()
            job_hook.content_types.set([obj_type])

    def test_job_hooks_like_an_existing_job_hook_are_saved(self):
        """`JobHook1` is on DCIM | device type, create and delete, `TestJobHookReceiverLog`."""
        self.add_permissions("extras.add_jobhook", "extras.change_jobhook", "extras.view_job")
        job_hook_receiver_log = Job.objects.get(job_class_name="TestJobHookReceiverLog")
        cases = [
            (
                "different content type",
                {"name": "JobHook7", "content_types": ["dcim.consoleport"], "type_create": True},
            ),
            (
                "different action",
                {"name": "JobHook8", "content_types": ["dcim.devicetype"], "type_update": True},
            ),
            (
                "same content type, same job and a common action",
                {"name": "JobHook9", "content_types": ["dcim.devicetype"], "type_delete": True},
            ),
        ]
        for label, data in cases:
            with self.subTest(label):
                response = self.client.post(
                    self._get_list_url(), {**data, "job": job_hook_receiver_log.pk}, format="json", **self.header
                )
                self.assertHttpStatus(response, status.HTTP_201_CREATED)

        with self.subTest("PATCH to the same job and a common action"):
            job_hook2 = JobHook.objects.get(name="JobHook2")
            data = {"job": job_hook_receiver_log.pk}
            response = self.client.patch(self._get_detail_url(job_hook2), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)


class JobButtonTest(APIViewTestCases.APIViewTestCase):
    model = JobButton
    choices_fields = ["button_class"]

    @classmethod
    def setUpTestData(cls):
        jbr_simple = Job.objects.get(job_class_name="TestJobButtonReceiverSimple")
        jbr_simple.enabled = True
        jbr_simple.save()
        jbr_complex = Job.objects.get(job_class_name="TestJobButtonReceiverComplex")
        jbr_complex.enabled = True
        jbr_complex.save()

        cls.create_data = [
            {
                "name": "JobButton4",
                "text": "JobButton4",
                "content_types": ["dcim.location"],
                "job": jbr_simple.pk,
            },
            {
                "name": "JobButton5",
                "text": "JobButton5",
                "content_types": ["circuits.circuit"],
                "job": jbr_complex.pk,
            },
        ]
        location_type = ContentType.objects.get_for_model(Location)
        device_type = ContentType.objects.get_for_model(Device)

        location_jb = JobButton(
            name="api-test-location",
            text="API job button location text",
            job=jbr_simple,
            weight=100,
            confirmation=True,
        )
        location_jb.save()
        location_jb.content_types.set([location_type])

        device_jb = JobButton.objects.create(
            name="api-test-device",
            text="API job button device text",
            job=jbr_simple,
            weight=100,
            confirmation=True,
        )
        device_jb.save()
        device_jb.content_types.set([device_type])

        complex_jb = JobButton.objects.create(
            name="api-test-complex",
            text="API job button complex text",
            job=jbr_complex,
            weight=100,
            confirmation=True,
        )
        complex_jb.save()
        complex_jb.content_types.set([device_type, location_type])


class JobResultTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
    APIViewTestCases.DeleteObjectViewTestCase,
):
    model = JobResult

    @classmethod
    def setUpTestData(cls):
        jobs = Job.objects.all()[:2]

        JobResult.objects.create(
            job_model=jobs[0],
            name=jobs[0].class_path,
            date_done=now(),
            user=None,
            status=JobResultStatusChoices.STATUS_SUCCESS,
            task_kwargs={},
            scheduled_job=None,
        )
        JobResult.objects.create(
            job_model=None,
            name="deleted_module.deleted_job",
            date_done=now(),
            user=None,
            status=JobResultStatusChoices.STATUS_SUCCESS,
            task_kwargs={"repository_pk": uuid.uuid4()},
            scheduled_job=None,
        )
        JobResult.objects.create(
            job_model=jobs[1],
            name=jobs[1].class_path,
            date_done=None,
            user=None,
            status=JobResultStatusChoices.STATUS_PENDING,
            task_kwargs={"data": {"device": uuid.uuid4(), "multichoices": ["red", "green"], "checkbox": False}},
            scheduled_job=None,
        )
        cls.pending_job_result = JobResult.objects.filter(
            status=JobResultStatusChoices.STATUS_PENDING, job_model__isnull=False
        ).first()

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

    def test_post_cancel_already_finished_returns_409(self):
        """A finished job cannot be canceled."""
        job_result = JobResult.objects.filter(status=JobResultStatusChoices.STATUS_SUCCESS).first()
        job_result.user = self.user
        job_result.save()

        self.add_permissions(
            "extras.view_jobresult",
        )
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("already finished", response.data["detail"].lower())

    def test_get_cancel_already_finished(self):
        """A finished job cannot be canceled: POST returns 409, GET returns a NOOP preview."""
        job_result = JobResult.objects.filter(status=JobResultStatusChoices.STATUS_SUCCESS).first()
        job_result.user = self.user
        job_result.save()

        self.add_permissions(
            "extras.view_jobresult",
        )
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": job_result.pk})

        response = self.client.get(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["job_status"], JobResultStatusChoices.STATUS_SUCCESS)
        self.assertNotIn("irreversible", response.data)
        self.assertIn("message", response.data)
        self.assertIn("timestamp", response.data)

    def test_cancel_non_owner_without_cancel_job_permission_denied(self):
        """A non-owner without cancel_job cannot cancel someone else's job."""
        other = User.objects.create_user(username="other-owner")
        job_result = JobResult.objects.filter(status=JobResultStatusChoices.STATUS_PENDING).first()
        job_result.user = other
        job_result.save()

        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_cancel_non_owner_with_dismatch_constrained_cancel_job_permission_denied(self):
        """A non-owner whose cancel_job is constrained to a different Job is denied."""
        other = User.objects.create_user(username="dismatch-owner")
        other_job = Job.objects.exclude(pk=self.pending_job_result.job_model.pk).first()
        self.pending_job_result.user = other
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult")
        self.add_permissions("extras.cancel_job", constraints={"pk": str(other_job.pk)})

        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_cancel_orphaned_result_non_owner_without_cancel_job_denied(self):
        """When job_model is None, a non-owner without cancel_job is still denied."""
        other = User.objects.create_user(username="orphan-non-owner-noperm")
        orphan = JobResult.objects.create(
            job_model=None,
            name="deleted_module.deleted_job_pending2",
            user=other,
            status=JobResultStatusChoices.STATUS_PENDING,
        )
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": orphan.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_cancel_without_view_jobresult_permission_denied(self):
        """Without view_jobresult the endpoint is not reachable, even for the submitter."""
        self.pending_job_result.user = self.user
        self.pending_job_result.save()
        # deliberately no permissions added
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    @mock.patch.object(JobResult, "log")
    def test_cancel_unsupported_queue_type_should_abandon_job(self, mock_job_log):
        """Unsuporrted queue type should abandon job."""
        self.pending_job_result.user = self.user
        self.pending_job_result.save()
        self.add_permissions(
            "extras.view_jobresult",
        )
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.pending_job_result.refresh_from_db()
        self.assertEqual(self.pending_job_result.status, "REVOKED")

        mock_job_log.assert_called_once_with(
            f"Abandoned job {self.pending_job_result.pk} by {self.user}",
            level_choice=LogLevelChoices.LOG_FAILURE,
            grouping="canceling",
        )

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", return_value={"error": None})
    def test_cancel_get_returns_terminate_preview(self, mock_cancel, mock_liveness):
        """GET returns the cancel TERMINATE preview payload and does not invoke cancel."""
        self.pending_job_result.user = self.user
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})

        response = self.client.get(url, **self.header)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["job_status"], "RUNNING")
        mock_cancel.assert_not_called()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.NOT_RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", return_value={"error": None})
    def test_cancel_get_returns_reap_preview(self, mock_cancel, mock_liveness):
        """GET returns the cancel REAP preview payload and does not invoke cancel."""
        self.pending_job_result.user = self.user
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})

        response = self.client.get(url, **self.header)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["job_status"], "NOT RUNNING")
        mock_cancel.assert_not_called()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_submitter_without_cancel_job_permission_can_cancel(self, mock_cancel, mock_liveness):
        """The submitter can cancel their own job without holding cancel_job (submitter bypass)."""
        self.pending_job_result.user = self.user
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult")

        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(self.pending_job_result.pk))
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_non_owner_with_unconstrained_cancel_job_permission_can_cancel(self, mock_cancel, mock_liveness):
        """A non-owner with unconstrained cancel_job can cancel."""
        other = User.objects.create_user(username="some-other-owner")
        self.pending_job_result.user = other
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")

        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(self.pending_job_result.pk))
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_non_owner_with_matching_constrained_cancel_job_permission(self, mock_cancel, mock_liveness):
        """A non-owner with cancel_job constrained to this result's Job can cancel."""
        other = User.objects.create_user(username="constrained-owner")
        self.pending_job_result.user = other
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult")
        self.add_permissions("extras.cancel_job", constraints={"pk": str(self.pending_job_result.job_model.pk)})

        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(self.pending_job_result.pk))
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", return_value={"error": "Cancel failed: worker not responding."})
    def test_cancel_strategy_error_returns_500(self, mock_cancel, mock_liveness):
        """When the cancel strategy returns an error, the endpoint returns 500 with the error detail."""
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.user = self.user
        self.pending_job_result.save()
        self.add_permissions(
            "extras.view_jobresult",
        )
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})
        response = self.client.post(url, **self.header)

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(response.data["detail"], "Cancel failed: worker not responding.")
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_no_action_termination_path)
    def test_cancel_status_not_flipped_returns_409(self, mock_cancel, mock_liveness):
        """If the strategy reports success but the job didn't end up REVOKED, return 409."""
        self.pending_job_result.celery_kwargs = {"nautobot_job_queue_type": "celery"}
        self.pending_job_result.save()
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": self.pending_job_result.pk})

        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn(response.data["detail"], "Job finished before it could be canceled. No action was taken.")
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_orphaned_result_submitter_can_cancel(self, mock_cancel, mock_liveness):
        """When job_model is None (Job deleted/uninstalled), the submitter can still cancel."""
        orphan = JobResult.objects.create(
            job_model=None,
            name="deleted_module.deleted_job_pending",
            user=self.user,
            status=JobResultStatusChoices.STATUS_PENDING,
            celery_kwargs={"nautobot_job_queue_type": "celery"},
        )
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": orphan.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_cancel.assert_called_once()

    @mock.patch.object(CeleryStrategy, "liveness", return_value=JobLiveness.RUNNING)
    @mock.patch.object(CeleryStrategy, "cancel", side_effect=_fake_cancel_success_termination_path)
    def test_cancel_orphaned_result_non_owner_with_cancel_job_can_cancel(self, mock_cancel, mock_liveness):
        """When job_model is None, a non-owner with cancel_job can cancel."""
        other = User.objects.create_user(username="orphan-non-owner")
        orphan = JobResult.objects.create(
            job_model=None,
            name="deleted_module.deleted_job_pending2",
            user=other,
            status=JobResultStatusChoices.STATUS_PENDING,
            celery_kwargs={"nautobot_job_queue_type": "celery"},
        )
        self.add_permissions("extras.view_jobresult", "extras.cancel_job")
        url = reverse("extras-api:jobresult-cancel", kwargs={"pk": orphan.pk})
        response = self.client.post(url, **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_cancel.assert_called_once()


class JobLogEntryTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
):
    model = JobLogEntry
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        cls.job_result = JobResult.objects.create(name="test")

        for log_level in ("debug", "info", "success", "warning"):
            JobLogEntry.objects.create(
                log_level=log_level,
                grouping="run",
                job_result=cls.job_result,
                message=f"I am a {log_level} log.",
            )

    def test_list_job_logs_from_job_results_detail(self):
        """Test `logs` endpoint from `JobResult` detail."""
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")
        url = reverse("extras-api:jobresult-logs", kwargs={"pk": self.job_result.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.json()), JobLogEntry.objects.filter(job_result=self.job_result).count())

    def test_list_job_logs_from_job_results_detail_without_joblogentry_permission(self):
        """A user with `view_jobresult` but no `view_joblogentry` must not be able to read job logs."""
        self.add_permissions("extras.view_jobresult")
        url = reverse("extras-api:jobresult-logs", kwargs={"pk": self.job_result.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    def test_list_job_logs_from_job_results_detail_respects_constraints(self):
        """A constrained `view_joblogentry` permission must filter the logs returned by the `logs` endpoint."""
        self.add_permissions("extras.view_jobresult")
        self.add_permissions("extras.view_joblogentry", constraints={"log_level": LogLevelChoices.LOG_WARNING})
        url = reverse("extras-api:jobresult-logs", kwargs={"pk": self.job_result.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual([entry["log_level"] for entry in response.json()], [LogLevelChoices.LOG_WARNING])

    def test_job_logs_from_job_results_detail_allows_head_and_options(self):
        """DRF routes HEAD and OPTIONS to this action, so its perms_map must cover them."""
        self.add_permissions("extras.view_jobresult", "extras.view_joblogentry")
        url = reverse("extras-api:jobresult-logs", kwargs={"pk": self.job_result.pk})
        self.assertHttpStatus(self.client.head(url, **self.header), status.HTTP_200_OK)
        self.assertHttpStatus(self.client.options(url, **self.header), status.HTTP_200_OK)


class JobQueueTestCase(APIViewTestCases.APIViewTestCase):
    model = JobQueue
    choices_fields = ["queue_type"]

    def setUp(self):
        super().setUp()
        self.create_data = [
            {
                "name": "Test API Job Queue 1",
                "queue_type": JobQueueTypeChoices.TYPE_CELERY,
                "description": "Job Queue 1 for API Testing",
                "tenant": Tenant.objects.first().pk,
            },
            {
                "name": "Test API Job Queue 2",
                "queue_type": JobQueueTypeChoices.TYPE_KUBERNETES,
                "description": "Job Queue 2 for API Testing",
                "tenant": Tenant.objects.first().pk,
            },
            {
                "name": "Test API Job Queue 3",
                "queue_type": JobQueueTypeChoices.TYPE_CELERY,
                "description": "Job Queue 3 for API Testing",
                "tenant": Tenant.objects.last().pk,
                "tags": [tag.pk for tag in Tag.objects.get_for_model(JobQueue)],
            },
        ]


class JobQueueAssignmentTestCase(APIViewTestCases.APIViewTestCase):
    model = JobQueueAssignment

    def setUp(self):
        super().setUp()
        jobs = Job.objects.all()[:3]
        job_queues = JobQueue.objects.all()[:3]
        JobQueueAssignment.objects.all().delete()
        JobQueueAssignment.objects.create(job=jobs[0], job_queue=job_queues[0])
        JobQueueAssignment.objects.create(job=jobs[1], job_queue=job_queues[1])
        JobQueueAssignment.objects.create(job=jobs[2], job_queue=job_queues[2])
        self.create_data = [
            {
                "job": jobs[0].pk,
                "job_queue": job_queues[1].pk,
            },
            {
                "job": jobs[1].pk,
                "job_queue": job_queues[2].pk,
            },
            {
                "job": jobs[0].pk,
                "job_queue": job_queues[2].pk,
            },
        ]


class SavedViewTest(APIViewTestCases.APIViewTestCase):
    model = SavedView
    update_data = {
        "name": "Renamed Saved View",
        "is_shared": True,
    }
    bulk_update_data = {"is_shared": False}

    def setUp(self):
        super().setUp()
        # The factory-generated SavedViews belong to arbitrary other users, but the generic test cases pick their
        # subject objects from an unscoped queryset while the API scopes writes to the requesting user's own views.
        # Replace them with views owned by self.user; the cross-user test cases below build their own fixtures.
        SavedView.objects.all().delete()
        self.saved_views = [
            SavedView.objects.create(
                owner=self.user,
                name=f"My Saved View {i}",
                view=view,
                is_shared=bool(i % 2),
            )
            for i, view in enumerate(
                ["circuits:circuit_list", "dcim:device_list", "dcim:location_list", "ipam:prefix_list"]
            )
        ]
        self.create_data = [
            {
                "name": "Saved View 1",
                "view": "circuits:circuit_list",
                "config": {
                    "filter_params": {"circuit_type": ["#047c4c", "#06cc23"], "status": ["Active", "Decommissioned"]}
                },
                "is_global_default": False,
                "is_shared": True,
            },
            {
                "name": "Saved View 2",
                "view": "dcim:device_list",
                "config": {
                    "filter_params": {
                        "location": ["Campus-01", "Building-02", "Aisle-06"],
                        "role": ["PossibleDangerous", "NervousDangerous"],
                        "status": ["Active", "ExtremeOriginal"],
                    }
                },
                "is_global_default": False,
                "is_shared": False,
            },
            {
                "name": "Saved View 3",
                "view": "dcim:location_list",
                "config": {
                    "filter_params": {
                        "location_type": ["Campus", "Building", "Elevator"],
                        "parent": ["Campus-01", "Building-02"],
                        "q": "building-02",
                    },
                    "pagination_count": 50,
                    "sort_order": [],
                    "table_config": {
                        "LocationTable": {
                            "columns": ["name", "status", "location_type", "description", "parent", "tenant"]
                        }
                    },
                },
                "is_global_default": False,
                "is_shared": True,
            },
        ]

    def test_create_rejects_invalid_config(self):
        self.add_permissions("extras.add_savedview")
        url = self._get_list_url()
        for config in [{"pagination_count": {"a": 1}}, {"pagination_count": "abc"}, {"pagination_count": 1.5}, [1, 2]]:
            with self.subTest(config=config):
                data = {"name": "Invalid Saved View", "view": "dcim:location_list", "config": config}
                response = self.client.post(url, data, format="json", **self.header)
                self.assertHttpStatus(response, 400)
                self.assertIn("config", response.data)
        self.assertFalse(SavedView.objects.filter(name="Invalid Saved View").exists())

    def test_create_stores_normalized_pagination_count(self):
        """A numeric `pagination_count` is saved as an integer, not as the string or float that was submitted."""
        self.add_permissions("extras.add_savedview")
        url = self._get_list_url()
        for value in ["50", 50.0]:
            with self.subTest(pagination_count=value):
                name = f"Normalized {value!r}"
                data = {"name": name, "view": "dcim:location_list", "config": {"pagination_count": value}}
                response = self.client.post(url, data, format="json", **self.header)
                self.assertHttpStatus(response, 201)
                stored = SavedView.objects.get(name=name).config["pagination_count"]
                self.assertEqual(stored, 50)
                self.assertIs(type(stored), int)

    def _other_user_saved_view(self, **kwargs):
        """
        Create a SavedView owned by some other user.

        Deliberately called per-test rather than from setUp(), so as not to perturb the object counts and
        ordering that the generic test cases depend on.
        """
        other_user = User.objects.create_user(username=f"other-savedview-user-{uuid.uuid4()}")
        kwargs.setdefault("name", "Other User Saved View")
        kwargs.setdefault("view", "dcim:rack_list")
        return SavedView.objects.create(owner=other_user, **kwargs)

    #
    # Writable fields should match those the UI exposes: `owner` is never writable and `view` is create-only.
    #

    def test_create_object_owner_is_always_requesting_user(self):
        self.add_permissions("extras.add_savedview")
        response = self.client.post(self._get_list_url(), self.create_data[0], format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(SavedView.objects.get(pk=response.data["id"]).owner, self.user)

    def test_create_object_owner_is_ignored(self):
        other_user = User.objects.create_user(username="savedview-owner-spoof-target")
        self.add_permissions("extras.add_savedview")
        data = {**self.create_data[0], "owner": str(other_user.pk)}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(SavedView.objects.get(pk=response.data["id"]).owner, self.user)
        self.assertFalse(SavedView.objects.filter(owner=other_user).exists())

    def test_update_owner_is_ignored(self):
        other_user = User.objects.create_user(username="savedview-owner-transfer-target")
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        response = self.client.patch(
            self._get_detail_url(instance), {"owner": str(other_user.pk)}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertEqual(instance.owner, self.user)

    def test_update_view_is_rejected(self):
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        response = self.client.patch(
            self._get_detail_url(instance), {"view": "dcim:rack_list"}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("view", response.data)
        instance.refresh_from_db()
        self.assertEqual(instance.view, "circuits:circuit_list")

    def test_update_view_to_same_value_is_permitted(self):
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        response = self.client.patch(
            self._get_detail_url(instance), {"view": instance.view}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_create_duplicate_name_returns_400(self):
        """Making `owner` read-only drops DRF's UniqueTogetherValidator; model validation must still catch this."""
        self.add_permissions("extras.add_savedview")
        instance = self.saved_views[0]
        data = {"name": instance.name, "view": instance.view}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(SavedView.objects.filter(name=instance.name, view=instance.view).count(), 1)

    def test_options_owner_is_read_only(self):
        self.user.is_superuser = True
        self.user.save()
        response = self.client.options(self._get_list_url(), **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertTrue(response.data["actions"]["POST"]["owner"]["read_only"])
        self.assertFalse(response.data["actions"]["POST"]["owner"]["required"])

    #
    # Changing the global default view affects every user, so it requires extras.change_savedview.
    #

    def test_create_global_default_without_change_permission_is_rejected(self):
        self.add_permissions("extras.add_savedview")
        data = {**self.create_data[0], "is_global_default": True}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("global default", str(response.data["is_global_default"]).lower())
        self.assertFalse(SavedView.objects.filter(is_global_default=True).exists())

    def test_create_global_default_with_change_permission(self):
        self.add_permissions("extras.add_savedview", "extras.change_savedview")
        data = {**self.create_data[0], "is_global_default": True, "is_shared": False}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        instance = SavedView.objects.get(pk=response.data["id"])
        self.assertTrue(instance.is_global_default)
        # A global default view is implicitly shared with all users.
        self.assertTrue(instance.is_shared)

    def test_create_global_default_honors_change_permission_constraints(self):
        current_default = self.saved_views[0]
        current_default.name = "Team default"
        current_default.is_global_default = True
        current_default.validated_save()
        self.add_permissions("extras.add_savedview")
        self.add_permissions("extras.change_savedview", constraints={"name__startswith": "Team"})

        # The current default is inside the constraint, so the first case fails only on the new Saved View.
        for name, expected_status in (
            ("My default", status.HTTP_400_BAD_REQUEST),
            ("Team replacement", status.HTTP_201_CREATED),
        ):
            with self.subTest(name=name):
                data = {"name": name, "view": current_default.view, "config": {}, "is_global_default": True}
                response = self.client.post(self._get_list_url(), data, format="json", **self.header)
                self.assertHttpStatus(response, expected_status)
                created = expected_status == status.HTTP_201_CREATED
                self.assertEqual(SavedView.objects.filter(name=name, is_global_default=True).exists(), created)
                current_default.refresh_from_db()
                self.assertEqual(current_default.is_global_default, not created)

    def test_setting_global_default_requires_change_permission_on_the_current_default(self):
        current_default = SavedView.objects.create(
            owner=User.objects.create(username="Default owner"),
            name="Admin default",
            view="circuits:circuit_list",
            is_global_default=True,
        )
        own_view = self.saved_views[0]
        self.add_permissions("extras.add_savedview")
        self.add_permissions("extras.change_savedview", constraints={"owner": "$user"})

        with self.subTest("create"):
            data = {"name": "My default", "view": current_default.view, "config": {}, "is_global_default": True}
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertFalse(SavedView.objects.filter(name="My default").exists())

        with self.subTest("update"):
            response = self.client.patch(
                self._get_detail_url(own_view), {"is_global_default": True}, format="json", **self.header
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            own_view.refresh_from_db()
            self.assertFalse(own_view.is_global_default)

        current_default.refresh_from_db()
        self.assertTrue(current_default.is_global_default)

    def test_set_global_default_with_change_permission(self):
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        response = self.client.patch(
            self._get_detail_url(instance), {"is_global_default": True}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertTrue(instance.is_global_default)
        self.assertTrue(instance.is_shared)

    def test_unset_global_default_requires_change_permission(self):
        """Unsetting the global default is a system-wide behavior change too, so it is gated in both directions."""
        instance = self.saved_views[0]
        instance.is_global_default = True
        instance.save()
        # Without extras.change_savedview the request is rejected by the permission class before the serializer.
        self.add_permissions("extras.view_savedview")
        response = self.client.patch(
            self._get_detail_url(instance), {"is_global_default": False}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        instance.refresh_from_db()
        self.assertTrue(instance.is_global_default)

    def test_unset_global_default_with_change_permission(self):
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        instance.is_global_default = True
        instance.save()
        response = self.client.patch(
            self._get_detail_url(instance), {"is_global_default": False}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertFalse(instance.is_global_default)

    def test_serializer_global_default_denied_for_anonymous_user(self):
        """An unauthenticated request holds no permissions, so it must not be able to set the global default."""
        request = APIRequestFactory().patch("/")
        request.user = AnonymousUser()
        serializer = SavedViewSerializer(
            self.saved_views[0], data={"is_global_default": True}, partial=True, context={"request": request}
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("is_global_default", serializer.errors)

    def test_serializer_global_default_permitted_without_a_request(self):
        """Programmatic use (a Job or data migration) has no request to check permissions against."""
        serializer = SavedViewSerializer(
            self.saved_views[0], data={"is_global_default": True}, partial=True, context={"request": None}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_patch_unrelated_field_on_own_global_default_view(self):
        """Re-submitting an unchanged is_global_default must not trip the permission gate."""
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        instance.is_global_default = True
        instance.save()
        response = self.client.patch(
            self._get_detail_url(instance),
            {"name": "Renamed Global Default", "is_global_default": True},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertEqual(instance.name, "Renamed Global Default")
        self.assertTrue(instance.is_global_default)

    #
    # Managing other users' saved views is permitted by the standard object permissions, as in the UI.
    #

    def test_update_other_user_saved_view_with_change_permission(self):
        self.add_permissions("extras.change_savedview", "extras.view_savedview")
        for is_shared in (False, True):
            with self.subTest(is_shared=is_shared):
                instance = self._other_user_saved_view(name=f"Other User View {is_shared}", is_shared=is_shared)
                response = self.client.patch(
                    self._get_detail_url(instance), {"name": f"Moderated {is_shared}"}, format="json", **self.header
                )
                self.assertHttpStatus(response, status.HTTP_200_OK)
                instance.refresh_from_db()
                self.assertEqual(instance.name, f"Moderated {is_shared}")
                # The moderated view still belongs to its original owner.
                self.assertNotEqual(instance.owner, self.user)

    def test_update_other_user_is_shared_with_change_permission(self):
        self.add_permissions("extras.change_savedview", "extras.view_savedview")
        instance = self._other_user_saved_view(is_shared=False)
        response = self.client.patch(self._get_detail_url(instance), {"is_shared": True}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertTrue(instance.is_shared)

    def test_delete_other_user_saved_view_with_delete_permission(self):
        self.add_permissions("extras.delete_savedview", "extras.view_savedview")
        instance = self._other_user_saved_view()
        response = self.client.delete(self._get_detail_url(instance), **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertFalse(SavedView.objects.filter(pk=instance.pk).exists())

    def test_update_other_user_saved_view_with_owner_constrained_permission(self):
        """An administrator can restrict a user to their own saved views with an ObjectPermission constraint."""
        self.add_permissions("extras.change_savedview", constraints={"owner": "$user"})
        instance = self._other_user_saved_view(name="Constrained Target")
        response = self.client.patch(self._get_detail_url(instance), {"name": "hacked"}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        instance.refresh_from_db()
        self.assertEqual(instance.name, "Constrained Target")
        # The same user can still modify their own saved views.
        own = self.saved_views[0]
        response = self.client.patch(self._get_detail_url(own), {"name": "Renamed Own"}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_bulk_update_objects_across_owners(self):
        self.add_permissions("extras.change_savedview")
        other = self._other_user_saved_view(is_shared=True)
        own = self.saved_views[:2]
        data = [{"id": str(sv.pk), "is_shared": False} for sv in [*own, other]]
        response = self.client.patch(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(len(response.data), len(own) + 1)
        for saved_view in [*own, other]:
            saved_view.refresh_from_db()
            self.assertFalse(saved_view.is_shared)

    def test_bulk_delete_objects_across_owners(self):
        self.add_permissions("extras.delete_savedview")
        other = self._other_user_saved_view()
        own = self.saved_views[:2]
        data = [{"id": str(sv.pk)} for sv in [*own, other]]
        response = self.client.delete(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertFalse(SavedView.objects.filter(pk__in=[other.pk, *[sv.pk for sv in own]]).exists())

    def test_bulk_update_cannot_change_owner_or_view(self):
        other_user = User.objects.create_user(username="savedview-bulk-owner-target")
        self.add_permissions("extras.change_savedview")
        instance = self.saved_views[0]
        # `owner` is read-only, so it is ignored rather than rejected.
        response = self.client.patch(
            self._get_list_url(),
            [{"id": str(instance.pk), "owner": str(other_user.pk)}],
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertEqual(instance.owner, self.user)
        # `view` is create-only, so changing it is rejected.
        response = self.client.patch(
            self._get_list_url(),
            [{"id": str(instance.pk), "view": "dcim:rack_list"}],
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        instance.refresh_from_db()
        self.assertEqual(instance.view, "circuits:circuit_list")

    def test_superuser_can_manage_other_users_saved_views(self):
        self.user.is_superuser = True
        self.user.save()
        instance = self._other_user_saved_view(is_shared=False)
        self.assertHttpStatus(self.client.get(self._get_detail_url(instance), **self.header), status.HTTP_200_OK)
        response = self.client.patch(
            self._get_detail_url(instance),
            {"is_shared": True, "is_global_default": True},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertTrue(instance.is_global_default)
        # Not even a superuser can reassign ownership through the REST API.
        response = self.client.patch(
            self._get_detail_url(instance), {"owner": str(self.user.pk)}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        instance.refresh_from_db()
        self.assertNotEqual(instance.owner, self.user)

    #
    # set-default action
    #

    def _get_set_default_url(self, instance):
        return reverse("extras-api:savedview-set-default", kwargs={"pk": instance.pk})

    def test_set_default_requires_no_savedview_permission(self):
        instance = self.saved_views[0]
        response = self.client.post(self._get_set_default_url(instance), **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertTrue(
            UserSavedViewAssociation.objects.filter(
                user=self.user, saved_view=instance, view_name=instance.view
            ).exists()
        )

    def test_set_default_other_users_shared_view(self):
        instance = self._other_user_saved_view(is_shared=True)
        response = self.client.post(self._get_set_default_url(instance), **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertTrue(UserSavedViewAssociation.objects.filter(user=self.user, saved_view=instance).exists())

    def test_set_default_other_users_private_view(self):
        """A Saved View URL can be handed directly to another user; matches the UI's set-default behavior."""
        instance = self._other_user_saved_view(is_shared=False)
        response = self.client.post(self._get_set_default_url(instance), **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertTrue(UserSavedViewAssociation.objects.filter(user=self.user, saved_view=instance).exists())

    def test_set_default_replaces_existing_pin(self):
        first = self.saved_views[0]
        second = SavedView.objects.create(owner=self.user, name="Another Circuits View", view=first.view)
        self.assertHttpStatus(
            self.client.post(self._get_set_default_url(first), **self.header), status.HTTP_201_CREATED
        )
        self.assertHttpStatus(
            self.client.post(self._get_set_default_url(second), **self.header), status.HTTP_201_CREATED
        )
        associations = UserSavedViewAssociation.objects.filter(user=self.user, view_name=first.view)
        self.assertEqual(associations.count(), 1)
        self.assertEqual(associations.first().saved_view, second)

    def test_clear_default(self):
        instance = self.saved_views[0]
        self.assertHttpStatus(
            self.client.post(self._get_set_default_url(instance), **self.header), status.HTTP_201_CREATED
        )
        response = self.client.delete(self._get_set_default_url(instance), **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertFalse(UserSavedViewAssociation.objects.filter(user=self.user, view_name=instance.view).exists())

    def test_set_default_anonymous(self):
        self.client.logout()
        response = self.client.post(self._get_set_default_url(self.saved_views[0]))
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

    def test_set_default_read_only_token(self):
        read_only_token = Token.objects.create(user=self.user, write_enabled=False)
        response = self.client.post(
            self._get_set_default_url(self.saved_views[0]),
            HTTP_AUTHORIZATION=f"Token {read_only_token.key}",
        )
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)


class UserSavedViewAssociationTest(APIViewTestCases.APIViewTestCase):
    model = UserSavedViewAssociation

    def setUp(self):
        super().setUp()
        # The factory-generated pins belong to arbitrary users and consume the (user, view_name) unique pairs
        # this test class needs, so replace them with a deterministic set.
        UserSavedViewAssociation.objects.all().delete()
        # SavedView is in EXEMPT_EXCLUDE_MODELS, so resolving the `saved_view` foreign key requires a real
        # `extras.view_savedview` permission even under EXEMPT_VIEW_PERMISSIONS=["*"].
        self.add_permissions("extras.view_savedview")
        # unique_together = [["user", "view_name"]], so each pin needs a SavedView with a distinct `view`.
        self.saved_views = [
            SavedView.objects.create(owner=self.user, name="Association Test View", view=view)
            for view in [
                "circuits:circuit_list",
                "dcim:device_list",
                "dcim:location_list",
                "dcim:rack_list",
                "ipam:prefix_list",
                "ipam:vlan_list",
            ]
        ]
        for saved_view in self.saved_views[:3]:
            UserSavedViewAssociation.objects.create(user=self.user, saved_view=saved_view, view_name=saved_view.view)
        self.create_data = [
            {"user": self.user.pk, "saved_view": saved_view.pk, "view_name": saved_view.view}
            for saved_view in self.saved_views[3:]
        ]

    def test_get_object_depth_1_constrained_permission(self):
        # This test asserts that a nested object the user cannot view is downgraded to brief form, so the
        # class-wide extras.view_savedview grant from setUp() has to be dropped for it to be meaningful.
        self.remove_permissions("extras.view_savedview")
        super().test_get_object_depth_1_constrained_permission()

    def test_list_objects_depth_1_constrained_permission(self):
        self.remove_permissions("extras.view_savedview")
        super().test_list_objects_depth_1_constrained_permission()

    def test_creating_invalid_user_to_saved_view(self):
        # Add object-level permission
        saved_view = self.saved_views[0]
        duplicate_user_to_savedview_create_data = {
            "user": self.user.pk,
            "saved_view": saved_view.pk,
            "view_name": saved_view.view,
        }
        self.add_permissions("extras.add_usersavedviewassociation", "users.view_user", "extras.view_savedview")
        response = self.client.post(
            self._get_list_url(), duplicate_user_to_savedview_create_data, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("User saved view association with this User and View name already exists.", str(response.content))

    def test_endpoints_are_deprecated(self):
        """These endpoints are superseded by the saved-views/<uuid>/set-default/ action; see TODO for 4.0."""
        response = self.client.get(reverse("schema"), {"format": "json"}, **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        paths = response.json()["paths"]
        for path, methods in [
            ("/extras/user-saved-view-associations/", ["get", "post", "put", "patch", "delete"]),
            ("/extras/user-saved-view-associations/{id}/", ["get", "put", "patch", "delete"]),
        ]:
            for method in methods:
                with self.subTest(path=path, method=method):
                    self.assertTrue(paths[path][method]["deprecated"])
        # The replacement endpoint is of course not deprecated.
        self.assertNotIn("deprecated", paths["/extras/saved-views/{id}/set-default/"]["post"])


class ScheduledJobTest(
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
    APIViewTestCases.DeleteObjectViewTestCase,
):
    model = ScheduledJob
    choices_fields = []

    @classmethod
    def setUpTestData(cls):
        user = User.objects.create(username="user1", is_active=True)
        job_model = Job.objects.get_for_class_path("pass_job.TestPassJob")
        ScheduledJob.objects.create(
            name="test1",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=user,
            start_time=now(),
        )
        ScheduledJob.objects.create(
            name="test2",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_DAILY,
            user=user,
            start_time=datetime(2020, 1, 23, 12, 34, 56, tzinfo=ZoneInfo("America/New_York")),
            time_zone=ZoneInfo("America/New_York"),
        )
        ScheduledJob.objects.create(
            name="test3",
            task="pass_job.TestPassJob",
            job_model=job_model,
            interval=JobExecutionType.TYPE_CUSTOM,
            crontab="34 12 * * *",
            enabled=False,
            user=user,
            start_time=now(),
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_dry_run_requires_permission_to_view_the_scheduled_job(self):
        """A scheduled job the user may not view can't be dry-run, and is reported as nonexistent."""
        job_model = Job.objects.get_for_class_path("dry_run.TestDryRun")
        job_model.enabled = True
        job_model.validated_save()
        owner = User.objects.create(username="scheduled-job-owner")
        scheduled_jobs = {
            name: ScheduledJob.objects.create(
                name=name,
                task="dry_run.TestDryRun",
                job_model=job_model,
                interval=JobExecutionType.TYPE_FUTURE,
                user=owner,
                start_time=now() + timedelta(days=1),
            )
            for name in ("Visible Scheduled Job", "Hidden Scheduled Job")
        }
        self.add_permissions("extras.run_job")
        self.add_permissions("extras.view_scheduledjob", constraints={"name": "Visible Scheduled Job"})

        def dry_run(name):
            url = reverse("extras-api:scheduledjob-dry-run", kwargs={"pk": scheduled_jobs[name].pk})
            return self.client.post(url, format="json", **self.header)

        self.assertHttpStatus(dry_run("Hidden Scheduled Job"), status.HTTP_404_NOT_FOUND)
        self.assertHttpStatus(dry_run("Visible Scheduled Job"), status.HTTP_200_OK)

    def test_dry_run_uses_current_job_queue_name(self):
        """Dry-run uses the scheduled job's JobQueue, not a stale queue name stored in `celery_kwargs`."""
        job_model = Job.objects.get_for_class_path("dry_run.TestDryRun")
        job_model.enabled = True
        job_model.validated_save()
        job_queue = JobQueue.objects.create(name="renamed-queue", queue_type=JobQueueTypeChoices.TYPE_CELERY)
        scheduled_job = ScheduledJob.objects.create(
            name="Stale Queue Scheduled Job",
            task="dry_run.TestDryRun",
            job_model=job_model,
            interval=JobExecutionType.TYPE_FUTURE,
            user=self.user,
            start_time=now() + timedelta(days=1),
            job_queue=job_queue,
            celery_kwargs={"queue": "original-queue", "nautobot_job_queue_type": JobQueueTypeChoices.TYPE_CELERY},
        )
        self.add_permissions("extras.run_job", "extras.view_scheduledjob")

        url = reverse("extras-api:scheduledjob-dry-run", kwargs={"pk": scheduled_job.pk})
        response = self.client.post(url, format="json", **self.header)

        self.assertHttpStatus(response, status.HTTP_200_OK)
        job_result = JobResult.objects.get(pk=response.data["id"])
        self.assertEqual(job_result.celery_kwargs["queue"], "renamed-queue")


class MetadataTypeTest(APIViewTestCases.APIViewTestCase):
    model = MetadataType
    choices_fields = ["data_type"]
    create_data = [
        {
            "name": "System of Record",
            "description": "The SoR that this record or field originates from",
            "data_type": MetadataTypeDataTypeChoices.TYPE_TEXT,
            "content_types": ["dcim.device", "dcim.interface", "ipam.ipaddress"],
        },
        {
            "name": "Last Synced",
            "description": "The last time this record or field was synced from the SoR",
            "data_type": MetadataTypeDataTypeChoices.TYPE_DATETIME,
            "content_types": ["dcim.device", "dcim.interface", "ipam.ipaddress"],
        },
        {
            "name": "Data Owner",
            "data_type": MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM,
            "content_types": ["extras.customfield"],
        },
    ]
    update_data = {
        "name": "Something new",
        "description": "A new name for existing metadata.",
        "content_types": ["dcim.interface", "ipam.vrf"],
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


class MetadataChoiceTest(APIViewTestCases.APIViewTestCase):
    model = MetadataChoice

    update_data = {
        "value": "Something new",
        "weight": 0,
    }

    @classmethod
    def setUpTestData(cls):
        mdts = [
            MetadataType.objects.create(name="SoR", data_type=MetadataTypeDataTypeChoices.TYPE_SELECT),
            MetadataType.objects.create(name="Colors", data_type=MetadataTypeDataTypeChoices.TYPE_MULTISELECT),
        ]

        cls.create_data = [
            {
                "metadata_type": mdts[0].pk,
                "value": "ServiceNow",
                "weight": 200,
            },
            {
                "metadata_type": mdts[0].pk,
                "value": "IPFabric",
            },
            {
                "metadata_type": mdts[1].pk,
                "value": "red",
                "weight": 250,
            },
            {
                "metadata_type": mdts[1].pk,
                "value": "green",
                "weight": 250,
            },
        ]


class ObjectMetadataTest(APIViewTestCases.APIViewTestCase):
    model = ObjectMetadata
    choices_fields = ["assigned_object_type"]
    # ObjectMetadata records created for SoftwareImageFile records will contain a `hashing_algorithm` key;
    # presence of strings like "md5" and "sha256" in the API response for ObjectMetadatas is therefore *not* a failure
    VERBOTEN_STRINGS = ("password",)

    @classmethod
    def setUpTestData(cls):
        # Delete existing metadata objects to avoid conflicts with generate_test_data randomness.
        ObjectMetadata.objects.all().delete()
        mdts = [
            MetadataType.objects.create(name="Location Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT),
            MetadataType.objects.create(name="Device Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_TEXT),
            MetadataType.objects.create(
                name="Contact/Team Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM
            ),
        ]
        mdts[0].content_types.set(list(ContentType.objects.values_list("pk", flat=True)))
        mdts[1].content_types.set(list(ContentType.objects.values_list("pk", flat=True)))
        mdts[2].content_types.set(list(ContentType.objects.values_list("pk", flat=True)))
        ObjectMetadata.objects.create(
            metadata_type=mdts[0],
            value="Hey",
            scoped_fields=["parent", "status"],
            assigned_object_type=ContentType.objects.get_for_model(IPAddress),
            assigned_object_id=IPAddress.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        ObjectMetadata.objects.create(
            metadata_type=mdts[0],
            value="Hello",
            scoped_fields=["namespace"],
            assigned_object_type=ContentType.objects.get_for_model(Prefix),
            assigned_object_id=Prefix.objects.filter(associated_object_metadata__isnull=True).first().pk,
        )
        ObjectMetadata.objects.create(
            metadata_type=mdts[2],
            contact=Contact.objects.first(),
            scoped_fields=["status"],
            assigned_object_type=ContentType.objects.get_for_model(Prefix),
            assigned_object_id=Prefix.objects.filter(associated_object_metadata__isnull=True).last().pk,
        )
        cls.create_data = [
            {
                "metadata_type": mdts[0].pk,
                "scoped_fields": ["location_type"],
                "value": "random words",
                "assigned_object_type": "dcim.location",
                "assigned_object_id": Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
            },
            {
                "metadata_type": mdts[1].pk,
                "scoped_fields": ["name"],
                "value": "random words",
                "assigned_object_type": "dcim.location",
                "assigned_object_id": Location.objects.filter(associated_object_metadata__isnull=True).first().pk,
            },
            {
                "metadata_type": mdts[2].pk,
                "scoped_fields": [],
                "contact": Contact.objects.first().pk,
                "assigned_object_type": "dcim.device",
                "assigned_object_id": Device.objects.filter(associated_object_metadata__isnull=True).first().pk,
            },
            {
                "metadata_type": mdts[2].pk,
                "scoped_fields": ["interfaces"],
                "team": Team.objects.first().pk,
                "assigned_object_type": "dcim.device",
                "assigned_object_id": Device.objects.filter(associated_object_metadata__isnull=True).last().pk,
            },
        ]
        cls.update_data = {
            "scoped_fields": ["pk"],
        }

    def get_deletable_object(self):
        # TODO: CSV round-trip doesn't work for empty scoped_fields values at present. :-(
        instance = get_deletable_objects(self.model, self._get_queryset().exclude(scoped_fields=[])).first()
        if instance is None:
            self.fail("Couldn't find a single deletable object with non-empty scoped_fields")
        return instance

    def _constrain_permission_to_ipaddress_metadata(self, *actions):
        """Grant `actions` on ObjectMetadata, constrained to metadata assigned to IPAddresses."""
        obj_perm = ObjectPermission(
            name="ObjectMetadata for IPAddresses only",
            actions=list(actions),
            constraints={"assigned_object_type__model": "ipaddress"},
        )
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(ObjectMetadata))

    def _ipaddress_and_prefix_metadata(self):
        ipaddress_metadata = self._get_queryset().get(assigned_object_type=ContentType.objects.get_for_model(IPAddress))
        prefix_metadata = (
            self._get_queryset()
            .filter(assigned_object_type=ContentType.objects.get_for_model(Prefix))
            .exclude(scoped_fields=[])
            .first()
        )
        self.assertIsNotNone(prefix_metadata, "Fixture requires ObjectMetadata assigned to a Prefix")
        return ipaddress_metadata, prefix_metadata

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_create_enforces_view_permission_on_assigned_object(self):
        """Creating metadata requires view permission on the assigned object, unlike updating or deleting it."""
        metadata_type = MetadataType.objects.get(name="Location Metadata Type")
        location = Location.objects.filter(associated_object_metadata__isnull=True).first()
        data = {
            "metadata_type": metadata_type.pk,
            "scoped_fields": ["comments"],
            "value": "created without parent view permission",
            "assigned_object_type": "dcim.location",
            "assigned_object_id": str(location.pk),
        }
        self.add_permissions("extras.add_objectmetadata", "extras.view_metadatatype")
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("assigned_object_id", response.data)

        self.add_permissions("dcim.view_location")
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_create_url_value_with_disallowed_scheme_is_rejected(self):
        """The REST API applies the same URL scheme allow-list as the UI form."""
        metadata_type = MetadataType.objects.create(
            name="URL Metadata Type", data_type=MetadataTypeDataTypeChoices.TYPE_URL
        )
        metadata_type.content_types.set([ContentType.objects.get_for_model(Location)])
        location = Location.objects.filter(associated_object_metadata__isnull=True).first()
        data = {
            "metadata_type": metadata_type.pk,
            "scoped_fields": ["comments"],
            "value": "javascript:alert(1)",
            "assigned_object_type": "dcim.location",
            "assigned_object_id": str(location.pk),
        }
        self.add_permissions("extras.add_objectmetadata")
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ObjectMetadata.objects.filter(metadata_type=metadata_type).exists())

        data["value"] = "https://example.com/runbook"
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_update_and_delete_do_not_require_view_permission_on_assigned_object(self):
        """Testing that update and delete do not require view permission on the assigned object."""
        ipaddress_metadata, prefix_metadata = self._ipaddress_and_prefix_metadata()
        self.add_permissions("extras.change_objectmetadata", "extras.delete_objectmetadata")

        response = self.client.patch(
            self._get_detail_url(ipaddress_metadata), {"scoped_fields": ["pk"]}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)

        response = self.client.delete(self._get_detail_url(prefix_metadata), **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_update_object_with_content_type_constrained_permission(self):
        ipaddress_metadata, prefix_metadata = self._ipaddress_and_prefix_metadata()
        self._constrain_permission_to_ipaddress_metadata("change")

        # In scope: permitted.
        response = self.client.patch(
            self._get_detail_url(ipaddress_metadata), {"scoped_fields": ["pk"]}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        ipaddress_metadata.refresh_from_db()
        self.assertEqual(ipaddress_metadata.scoped_fields, ["pk"])

        # Out of scope: indistinguishable from a nonexistent record, and left untouched.
        original_scoped_fields = prefix_metadata.scoped_fields
        response = self.client.patch(
            self._get_detail_url(prefix_metadata), {"scoped_fields": ["pk"]}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        prefix_metadata.refresh_from_db()
        self.assertEqual(prefix_metadata.scoped_fields, original_scoped_fields)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_delete_object_with_content_type_constrained_permission(self):
        ipaddress_metadata, prefix_metadata = self._ipaddress_and_prefix_metadata()
        self._constrain_permission_to_ipaddress_metadata("delete")

        response = self.client.delete(self._get_detail_url(prefix_metadata), **self.header)
        self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
        self.assertTrue(self._get_queryset().filter(pk=prefix_metadata.pk).exists())

        response = self.client.delete(self._get_detail_url(ipaddress_metadata), **self.header)
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertFalse(self._get_queryset().filter(pk=ipaddress_metadata.pk).exists())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_update_cannot_move_object_outside_constrained_permission(self):
        """A constrained user may not reassign metadata to a content type outside their constraint."""
        ipaddress_metadata, _ = self._ipaddress_and_prefix_metadata()
        self._constrain_permission_to_ipaddress_metadata("change")
        # Grant view on the new target so the GenericForeignKey validation itself passes; the constraint on
        # the `change` permission is what must reject this.
        self.add_permissions("ipam.view_prefix")
        prefix = Prefix.objects.filter(associated_object_metadata__isnull=True).first()

        response = self.client.patch(
            self._get_detail_url(ipaddress_metadata),
            {"assigned_object_type": "ipam.prefix", "assigned_object_id": str(prefix.pk)},
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)
        ipaddress_metadata.refresh_from_db()
        self.assertEqual(ipaddress_metadata.assigned_object_type, ContentType.objects.get_for_model(IPAddress))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_bulk_delete_with_constrained_permission_skips_out_of_scope(self):
        """Bulk delete silently skips records outside the constraint rather than failing the request."""
        ipaddress_metadata, prefix_metadata = self._ipaddress_and_prefix_metadata()
        self._constrain_permission_to_ipaddress_metadata("delete")

        response = self.client.delete(
            self._get_list_url(),
            [{"id": str(ipaddress_metadata.pk)}, {"id": str(prefix_metadata.pk)}],
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_204_NO_CONTENT)
        self.assertFalse(self._get_queryset().filter(pk=ipaddress_metadata.pk).exists())
        self.assertTrue(self._get_queryset().filter(pk=prefix_metadata.pk).exists())


class NoteTest(APIViewTestCases.APIViewTestCase):
    model = Note
    choices_fields = ["assigned_object_type"]

    @classmethod
    def setUpTestData(cls):
        cls.location1 = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        location2 = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).last()
        cls.location_ct = ContentType.objects.get_for_model(Location)
        user1 = User.objects.create(username="user1", is_active=True)
        user2 = User.objects.create(username="user2", is_active=True)

        cls.create_data = [
            {
                "note": "This is a test.",
                "assigned_object_id": cls.location1.pk,
                "assigned_object_type": "dcim.location",
            },
            {
                "note": "This is a test.",
                "assigned_object_id": location2.pk,
                "assigned_object_type": "dcim.location",
            },
            {
                "note": "This is a note on location 1.",
                "assigned_object_id": cls.location1.pk,
                "assigned_object_type": "dcim.location",
            },
        ]
        cls.bulk_update_data = {
            "note": "Bulk change.",
        }
        Note.objects.create(
            note="location has been placed on maintenance.",
            user=user1,
            assigned_object_type=cls.location_ct,
            assigned_object_id=cls.location1.pk,
        )
        Note.objects.create(
            note="location maintenance has ended.",
            user=user1,
            assigned_object_type=cls.location_ct,
            assigned_object_id=cls.location1.pk,
        )
        Note.objects.create(
            note="location is under duress.",
            user=user2,
            assigned_object_type=cls.location_ct,
            assigned_object_id=location2.pk,
        )

    def get_deletable_object(self):
        """
        Users only create self-authored notes via the REST API; test_recreate_object_csv needs self.user as author.
        """
        return Note.objects.create(
            note="Delete me!",
            user=self.user,
            assigned_object_type=self.location_ct,
            assigned_object_id=self.location1.pk,
        )

    def test_get_put_round_trip(self):
        # The round-tripped note is another user's, whom `EXEMPT_VIEW_PERMISSIONS = ["*"]` does not make viewable
        self.add_permissions("users.view_user")
        super().test_get_put_round_trip()


class ObjectChangeTest(APIViewTestCases.GetObjectViewTestCase, APIViewTestCases.ListObjectsViewTestCase):
    model = ObjectChange

    # ObjectChange records created for SoftwareImageFile records will contain a `hashing_algorithm` key;
    # presence of strings like "md5" and "sha256" in the API response for ObjectChanges is therefore *not* a failure
    VERBOTEN_STRINGS = ("password",)

    @classmethod
    def setUpTestData(cls):
        cc = ConfigContext.objects.create(name="Config Context 1", weight=100, data={"foo": 123})
        cc_oc = cc.to_objectchange(ObjectChangeActionChoices.ACTION_CREATE)
        cc_oc.request_id = uuid.uuid4()
        cc_oc.change_context = ObjectChangeEventContextChoices.CONTEXT_WEB
        cc_oc.change_context_detail = "extras:configcontext_edit"
        cc_oc.validated_save()

        location_oc = Location.objects.first().to_objectchange(ObjectChangeActionChoices.ACTION_UPDATE)
        location_oc.request_id = uuid.uuid4()
        location_oc.change_context = ObjectChangeEventContextChoices.CONTEXT_ORM
        location_oc.validated_save()

        git_oc = ObjectChange.objects.create(
            user=None,
            user_name="deleted",
            request_id=cc_oc.request_id,
            action=ObjectChangeActionChoices.ACTION_DELETE,
            changed_object_type=ContentType.objects.get_for_model(GitRepository),
            changed_object_id=uuid.UUID("7af2e8d5-6d53-4b79-b488-60448aaaa9e8"),
            change_context=ObjectChangeEventContextChoices.CONTEXT_WEB,
            change_context_detail="extras:gitrepository_delete",
            related_object=cc_oc.changed_object,
            object_repr="demo-git-datasource 2",
            object_data={
                "name": "demo-git-datasource 2",
                "slug": "demo_git_datasource_2",
                "tags": [],
                "branch": "main",
                "created": "2023-06-07T12:49:34.309Z",
                "remote_url": "https://github.com/nautobot/demo-git-datasource.git",
                "current_head": "94e88b76e87ccf1fdf48995d72ede86db4623d60",
                "last_updated": "2023-06-07T12:49:36.368Z",
                "custom_fields": {},
                "secrets_group": None,
                "provided_contents": ["extras.configcontext", "extras.configcontextschema", "extras.exporttemplate"],
            },
            object_data_v2={
                "id": "7af2e8d5-6d53-4b79-b488-60448aaaa9e8",
                "url": "/api/extras/git-repositories/7af2e8d5-6d53-4b79-b488-60448aaaa9e8/",
                "name": "demo-git-datasource 2",
                "slug": "demo_git_datasource_2",
                "branch": "main",
                "created": "2023-06-07T12:49:34.309312Z",
                "display": "demo-git-datasource 2",
                "notes_url": "/api/extras/git-repositories/7af2e8d5-6d53-4b79-b488-60448aaaa9e8/notes/",
                "remote_url": "https://github.com/nautobot/demo-git-datasource.git",
                "object_type": "extras.gitrepository",
                "current_head": "94e88b76e87ccf1fdf48995d72ede86db4623d60",
                "last_updated": "2023-06-07T12:49:36.368627Z",
                "custom_fields": {},
                "secrets_group": None,
                "natural_key_slug": "demo-git-datasource+2",
                "provided_contents": ["extras.configcontextschema", "extras.configcontext", "extras.exporttemplate"],
            },
        )
        git_oc.validated_save()


class RelationshipTest(APIViewTestCases.APIViewTestCase, RequiredRelationshipTestMixin):
    model = Relationship

    create_data = [
        {
            "label": "Device VLANs",
            "key": "device_vlans",
            "type": "many-to-many",
            "source_type": "ipam.vlan",
            "destination_type": "dcim.device",
        },
        {
            "label": "Primary VLAN",
            "key": "primary_vlan",
            "type": "one-to-many",
            "source_type": "ipam.vlan",
            "destination_type": "dcim.device",
        },
        {
            "label": "Primary Interface",
            "key": "primary_interface",
            "type": "one-to-one",
            "source_type": "dcim.device",
            "source_label": "primary interface",
            "destination_type": "dcim.interface",
            "destination_hidden": True,
        },
        {
            "label": "Relationship 1",
            "type": "one-to-one",
            "source_type": "dcim.device",
            "source_label": "primary interface",
            "destination_type": "dcim.interface",
            "destination_hidden": True,
        },
    ]

    bulk_update_data = {
        "source_filter": {"name": ["some-name"]},
    }
    choices_fields = ["destination_type", "source_type", "type", "required_on"]

    @classmethod
    def setUpTestData(cls):
        location_type = ContentType.objects.get_for_model(Location)
        device_type = ContentType.objects.get_for_model(Device)

        cls.relationships = (
            Relationship(
                label="Related locations",
                key="related_locations",
                type="symmetric-many-to-many",
                source_type=location_type,
                destination_type=location_type,
            ),
            Relationship(
                label="Unrelated locations",
                key="unrelated_locations",
                type="many-to-many",
                source_type=location_type,
                source_label="Other locations (from source side)",
                destination_type=location_type,
                destination_label="Other locations (from destination side)",
            ),
            Relationship(
                label="Devices found elsewhere",
                key="devices_elsewhere",
                type="many-to-many",
                source_type=location_type,
                destination_type=device_type,
            ),
        )
        for relationship in cls.relationships:
            relationship.validated_save()
        cls.lt = LocationType.objects.get(name="Campus")
        location_status = Status.objects.get_for_model(Location).first()
        cls.location = Location.objects.create(name="Location 1", status=location_status, location_type=cls.lt)

    def test_get_all_relationships_on_location(self):
        """Verify that all relationships are accurately represented when requested."""
        self.add_permissions("dcim.view_location")
        response = self.client.get(
            reverse("dcim-api:location-detail", kwargs={"pk": self.location.pk}) + "?include=relationships",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("relationships", response.data)
        self.assertIsInstance(response.data["relationships"], dict)
        self.maxDiff = None
        self.assertEqual(
            {
                self.relationships[0].key: {
                    "id": str(self.relationships[0].pk),
                    "url": self.absolute_api_url(self.relationships[0]),
                    "label": self.relationships[0].label,
                    "type": self.relationships[0].type,
                    "peer": {
                        "label": "locations",
                        "object_type": "dcim.location",
                        "objects": [],
                    },
                },
                self.relationships[1].key: {
                    "id": str(self.relationships[1].pk),
                    "url": self.absolute_api_url(self.relationships[1]),
                    "label": self.relationships[1].label,
                    "type": self.relationships[1].type,
                    "destination": {
                        "label": self.relationships[1].source_label,  # yes -- it's a bit confusing
                        "object_type": "dcim.location",
                        "objects": [],
                    },
                    "source": {
                        "label": self.relationships[1].destination_label,  # yes -- it's a bit confusing
                        "object_type": "dcim.location",
                        "objects": [],
                    },
                },
                self.relationships[2].key: {
                    "id": str(self.relationships[2].pk),
                    "url": self.absolute_api_url(self.relationships[2]),
                    "label": self.relationships[2].label,
                    "type": self.relationships[2].type,
                    "destination": {
                        "label": "devices",
                        "object_type": "dcim.device",
                        "objects": [],
                    },
                },
            },
            response.data["relationships"],
        )

    def test_populate_relationship_associations_on_location_create(self):
        """Verify that relationship associations can be populated at instance creation time."""
        location_type = LocationType.objects.get(name="Campus")
        existing_location_1 = Location.objects.create(
            name="Existing Location 1",
            status=Status.objects.get_for_model(Location).first(),
            location_type=location_type,
        )
        existing_location_2 = Location.objects.create(
            name="Existing Location 2",
            status=Status.objects.get_for_model(Location).first(),
            location_type=location_type,
        )
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(
            manufacturer=manufacturer,
            model="device Type 1",
        )
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        existing_device_1 = Device.objects.create(
            name="existing-device-location-1",
            status=device_status,
            role=device_role,
            device_type=device_type,
            location=existing_location_1,
        )
        existing_device_2 = Device.objects.create(
            name="existing-device-location-2",
            status=device_status,
            role=device_role,
            device_type=device_type,
            location=existing_location_2,
        )

        self.add_permissions(
            "dcim.view_location",
            "dcim.view_locationtype",
            "dcim.view_device",
            "dcim.add_location",
            "extras.view_relationship",
            "extras.add_relationshipassociation",
            "extras.view_status",
        )
        response = self.client.post(
            reverse("dcim-api:location-list"),
            data={
                "name": "New location",
                "status": Status.objects.get_for_model(Location).first().pk,
                "location_type": location_type.pk,
                "relationships": {
                    self.relationships[0].key: {
                        "peer": {
                            "objects": [str(existing_location_1.pk)],
                        },
                    },
                    self.relationships[1].key: {
                        "source": {
                            "objects": [str(existing_location_2.pk)],
                        },
                    },
                    self.relationships[2].key: {
                        "destination": {
                            "objects": [
                                {"name": "existing-device-location-1"},
                                {"name": "existing-device-location-2"},
                            ],
                        },
                    },
                },
            },
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        new_location_id = response.data["id"]
        # Peer case - don't distinguish source/destination
        self.assertTrue(
            RelationshipAssociation.objects.filter(
                relationship=self.relationships[0],
                source_type=self.relationships[0].source_type,
                source_id__in=[existing_location_1.pk, new_location_id],
                destination_type=self.relationships[0].destination_type,
                destination_id__in=[existing_location_1.pk, new_location_id],
            ).exists()
        )
        self.assertTrue(
            RelationshipAssociation.objects.filter(
                relationship=self.relationships[1],
                source_type=self.relationships[1].source_type,
                source_id=existing_location_2.pk,
                destination_type=self.relationships[1].destination_type,
                destination_id=new_location_id,
            ).exists()
        )
        self.assertTrue(
            RelationshipAssociation.objects.filter(
                relationship=self.relationships[2],
                source_type=self.relationships[2].source_type,
                source_id=new_location_id,
                destination_type=self.relationships[2].destination_type,
                destination_id=existing_device_1.pk,
            ).exists()
        )
        self.assertTrue(
            RelationshipAssociation.objects.filter(
                relationship=self.relationships[2],
                source_type=self.relationships[2].source_type,
                source_id=new_location_id,
                destination_type=self.relationships[2].destination_type,
                destination_id=existing_device_2.pk,
            ).exists()
        )

    def test_invalid_relationship_association_on_location_create_or_update(self):
        """An association that fails model validation is reported as a 400 error with its validation message."""
        relationship = Relationship(
            label="Parent campus",
            key="parent_campus",
            type=RelationshipTypeChoices.TYPE_ONE_TO_MANY,
            source_type=ContentType.objects.get_for_model(Location),
            destination_type=ContentType.objects.get_for_model(Location),
        )
        relationship.validated_save()
        location_status = Status.objects.get_for_model(Location).first()
        existing_source = Location.objects.create(
            name="Existing source location", status=location_status, location_type=self.lt
        )
        other_location = Location.objects.create(
            name="Other source location", status=location_status, location_type=self.lt
        )
        # A one-to-many relationship permits only one source per destination.
        RelationshipAssociation.objects.create(
            relationship=relationship,
            source_type=relationship.source_type,
            source_id=existing_source.pk,
            destination_type=relationship.destination_type,
            destination_id=self.location.pk,
        )
        relationships_data = {relationship.key: {"destination": {"objects": [str(self.location.pk)]}}}

        self.add_permissions(
            "dcim.view_location",
            "dcim.add_location",
            "dcim.change_location",
            "dcim.view_locationtype",
            "extras.view_relationship",
            "extras.add_relationshipassociation",
            "extras.view_status",
        )
        for method, url, data in (
            (
                self.client.post,
                reverse("dcim-api:location-list"),
                {
                    "name": "New location",
                    "status": location_status.pk,
                    "location_type": self.lt.pk,
                    "relationships": relationships_data,
                },
            ),
            (
                self.client.patch,
                reverse("dcim-api:location-detail", kwargs={"pk": other_location.pk}),
                {"relationships": relationships_data},
            ),
        ):
            with self.subTest(method=method.__name__):
                response = method(url, data=data, format="json", **self.header)
                self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(
                    response.data,
                    {
                        "relationships": [
                            f"Unable to create more than one {relationship} association to {self.location} (destination)"
                        ]
                    },
                )

    def test_required_relationships(self):
        """
        1. Try creating an object when no required target object exists
        2. Try creating an object without specifying required target object(s)
        3. Try creating an object when all required data is present
        4. Test various bulk create/edit scenarios
        """

        # Delete existing factory generated objects that may interfere with this test
        IPAddress.objects.all().delete()
        IPAddressRange.objects.all().delete()
        Prefix.objects.update(parent=None)
        Prefix.objects.all().delete()
        ControllerManagedDeviceGroup.objects.all().delete()
        VLAN.objects.all().delete()

        # Parameterized tests (for creating and updating single objects):
        self.required_relationships_test(interact_with="api")

        # 4. Bulk create/edit tests:

        # VLAN endpoint to POST, PATCH and PUT multiple objects to:
        vlan_list_endpoint = reverse(get_route_for_model(VLAN, "list", api=True))

        def send_bulk_data(http_method, data):
            return getattr(self.client, http_method)(
                vlan_list_endpoint,
                data=data,
                format="json",
                **self.header,
            )

        device_status = Status.objects.get_for_model(Device).first()
        vlan_groups = VLANGroup.objects.all()[:2]

        # Try deleting all devices and then creating 2 VLANs (fails):
        Controller.objects.filter(controller_device__isnull=False).delete()
        Device.objects.all().delete()
        response = send_bulk_data(
            "post",
            data=[
                {"vid": "7", "name": "7", "status": device_status.pk, "vlan_group": vlan_groups[0].pk},
                {"vid": "8", "name": "8", "status": device_status.pk, "vlan_group": vlan_groups[1].pk},
            ],
        )
        self.assertHttpStatus(response, 400)
        self.assertEqual(
            {
                "relationships": {
                    "vlans_devices_m2m": [
                        (
                            "VLANs require at least one device, but no devices exist yet. "
                            "Create a device by posting to /api/dcim/devices/"
                        ),
                        'You need to specify ["relationships"]["vlans_devices_m2m"]["source"]["objects"].',
                    ]
                }
            },
            response.json(),
        )

        # Create test device for association
        device_for_association = test_views.create_test_device("VLAN Required Device")
        required_relationship_json = {"vlans_devices_m2m": {"source": {"objects": [str(device_for_association.id)]}}}
        expected_error_json = {
            "relationships": {
                "vlans_devices_m2m": [
                    'You need to specify ["relationships"]["vlans_devices_m2m"]["source"]["objects"].'
                ]
            }
        }

        # Test POST, PATCH and PUT
        for method in ["post", "patch", "put"]:
            if method == "post":
                vlan1_json_data = {
                    "vid": "13",
                    "name": "1",
                    "status": device_status.pk,
                    "vlan_group": vlan_groups[0].pk,
                }
                vlan2_json_data = {
                    "vid": "22",
                    "name": "2",
                    "status": device_status.pk,
                    "vlan_group": vlan_groups[1].pk,
                }
            else:
                vlan1 = VLAN.objects.create(name="test_required_relationships1", vid=1, status=device_status)
                vlan2 = VLAN.objects.create(name="test_required_relationships2", vid=2, status=device_status)
                vlan1_json_data = {"status": device_status.pk, "id": str(vlan1.id)}
                # Add required fields for PUT method:
                if method == "put":
                    vlan1_json_data.update({"vid": "4", "name": vlan1.name})

                vlan2_json_data = {"status": device_status.pk, "id": str(vlan2.id)}
                # Add required fields for PUT method:
                if method == "put":
                    vlan2_json_data.update({"vid": "5", "name": vlan2.name})

            # Try method without specifying required relationships for either vlan1 or vlan2 (fails)
            json_data = [vlan1_json_data, vlan2_json_data]
            response = send_bulk_data(method, json_data)
            self.assertHttpStatus(response, 400)
            self.assertEqual(response.json(), expected_error_json)

            # Try method specifying required relationships for just vlan1 (fails)
            vlan1_json_data["relationships"] = required_relationship_json
            json_data = [vlan1_json_data, vlan2_json_data]
            response = send_bulk_data(method, json_data)
            self.assertHttpStatus(response, 400)
            self.assertEqual(response.json(), expected_error_json)

            # Try method specifying required relationships for both vlan1 and vlan2 (succeeds)
            vlan2_json_data["relationships"] = required_relationship_json
            json_data = [vlan1_json_data, vlan2_json_data]
            response = send_bulk_data(method, json_data)
            if method == "post":
                self.assertHttpStatus(response, 201)
            else:
                self.assertHttpStatus(response, 200)

            # Check the relationship associations were actually created
            for vlan in response.json():
                associated_device = vlan["relationships"]["vlans_devices_m2m"]["source"]["objects"][0]
                self.assertEqual(str(device_for_association.id), associated_device["id"])


class RelationshipAssociationTest(APIViewTestCases.APIViewTestCase):
    model = RelationshipAssociation
    choices_fields = ["destination_type", "source_type"]

    @classmethod
    def setUpTestData(cls):
        cls.location_type = ContentType.objects.get_for_model(Location)
        cls.device_type = ContentType.objects.get_for_model(Device)
        cls.location_status = Status.objects.get_for_model(Location).first()

        cls.relationship = Relationship(
            label="Devices found elsewhere",
            key="elsewhere_devices",
            type="many-to-many",
            source_type=cls.location_type,
            destination_type=cls.device_type,
        )
        cls.relationship.validated_save()
        cls.lt = LocationType.objects.get(name="Campus")
        cls.locations = (
            Location.objects.create(name="Empty Location", status=cls.location_status, location_type=cls.lt),
            Location.objects.create(name="Occupied Location", status=cls.location_status, location_type=cls.lt),
            Location.objects.create(name="Another Empty Location", status=cls.location_status, location_type=cls.lt),
        )
        manufacturer = Manufacturer.objects.first()
        devicetype = DeviceType.objects.create(manufacturer=manufacturer, model="Device Type 1")
        devicerole = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        cls.devices = [
            Device.objects.create(
                name=f"Device {num}",
                device_type=devicetype,
                role=devicerole,
                location=cls.locations[1],
                status=device_status,
            )
            for num in range(1, 5)
        ]

        cls.associations = (
            RelationshipAssociation(
                relationship=cls.relationship,
                source_type=cls.location_type,
                source_id=cls.locations[0].pk,
                destination_type=cls.device_type,
                destination_id=cls.devices[0].pk,
            ),
            RelationshipAssociation(
                relationship=cls.relationship,
                source_type=cls.location_type,
                source_id=cls.locations[0].pk,
                destination_type=cls.device_type,
                destination_id=cls.devices[1].pk,
            ),
            RelationshipAssociation(
                relationship=cls.relationship,
                source_type=cls.location_type,
                source_id=cls.locations[0].pk,
                destination_type=cls.device_type,
                destination_id=cls.devices[2].pk,
            ),
        )
        for association in cls.associations:
            association.validated_save()

        cls.create_data = [
            {
                "relationship": cls.relationship.pk,
                "source_type": "dcim.location",
                "source_id": cls.locations[2].pk,
                "destination_type": "dcim.device",
                "destination_id": cls.devices[0].pk,
            },
            {
                "relationship": cls.relationship.pk,
                "source_type": "dcim.location",
                "source_id": cls.locations[2].pk,
                "destination_type": "dcim.device",
                "destination_id": cls.devices[1].pk,
            },
            {
                "relationship": cls.relationship.pk,
                "source_type": "dcim.location",
                "source_id": cls.locations[2].pk,
                "destination_type": "dcim.device",
                "destination_id": cls.devices[2].pk,
            },
        ]

    def test_create_invalid_relationship_association(self):
        """Test creation of invalid relationship association restricted by destination/source filter."""

        relationship = Relationship.objects.create(
            label="Device to location Rel 1",
            key="device_to_location_rel_1",
            source_type=self.device_type,
            source_filter={"name": [self.devices[0].name]},
            destination_type=self.location_type,
            destination_label="Primary Rack",
            type=RelationshipTypeChoices.TYPE_ONE_TO_ONE,
            destination_filter={"name": [self.locations[0].name]},
        )

        associations = [
            (
                "destination",  # side
                self.locations[2].name,  # field name with an error
                {
                    "relationship": relationship.pk,
                    "source_type": "dcim.device",
                    "source_id": self.devices[0].pk,
                    "destination_type": "dcim.location",
                    "destination_id": self.locations[2].pk,
                },
            ),
            (
                "source",  # side
                self.devices[1].name,  # field name with an error
                {
                    "relationship": relationship.pk,
                    "source_type": "dcim.device",
                    "source_id": self.devices[1].pk,
                    "destination_type": "dcim.location",
                    "destination_id": self.locations[0].pk,
                },
            ),
        ]

        self.add_permissions(
            "extras.add_relationshipassociation", "dcim.view_device", "dcim.view_location", "extras.view_relationship"
        )

        for side, field_error_name, data in associations:
            response = self.client.post(self._get_list_url(), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                response.data[side],
                [f"{field_error_name} violates {relationship.label} {side}_filter restriction"],
            )

    def test_model_clean_method_is_called(self):
        """Validate RelationshipAssociation clean method is called"""

        # source_type is Device, but the relationship requires source_type=Location, which is what
        # we expect the model's clean() to flag. source_id must reference a real Device so the
        # serializer-level GFK existence check passes and model.clean() actually runs.
        data = {
            "relationship": self.relationship.pk,
            "source_type": "dcim.device",
            "source_id": self.devices[1].pk,
            "destination_type": "dcim.device",
            "destination_id": self.devices[2].pk,
        }

        self.add_permissions(
            "extras.add_relationshipassociation", "extras.view_relationship", "dcim.view_device", "dcim.view_location"
        )

        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.data["source_type"], [f"source_type has a different value than defined in {self.relationship}"]
        )

    def test_get_association_data_on_location(self):
        """
        Check that `include=relationships` query parameter on a model endpoint includes relationships/associations.
        """
        # dcim.view_device is required in addition to dcim.view_location because the relationship's
        # destination objects (Devices) are related objects traversed at depth=1; without permission to
        # view them they would be downgraded to their brief {id, object_type, url} representation.
        self.add_permissions("dcim.view_location", "dcim.view_device")
        response = self.client.get(
            reverse("dcim-api:location-detail", kwargs={"pk": self.locations[0].pk})
            + "?include=relationships"
            + "&depth=1",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIn("relationships", response.data)
        self.assertIsInstance(response.data["relationships"], dict)
        # Ensure consistent ordering
        response.data["relationships"][self.relationship.key]["destination"]["objects"].sort(key=lambda v: v["name"])
        self.maxDiff = None
        relationship_data = response.data["relationships"][self.relationship.key]
        self.assertEqual(relationship_data["id"], str(self.relationship.pk))
        self.assertEqual(relationship_data["url"], self.absolute_api_url(self.relationship))
        self.assertEqual(relationship_data["label"], self.relationship.label)
        self.assertEqual(relationship_data["type"], "many-to-many")
        self.assertEqual(relationship_data["destination"]["label"], "devices")
        self.assertEqual(relationship_data["destination"]["object_type"], "dcim.device")

        objects = response.data["relationships"][self.relationship.key]["destination"]["objects"]
        for i, obj in enumerate(objects):
            self.assertEqual(obj["id"], str(self.devices[i].pk))
            self.assertEqual(obj["url"], self.absolute_api_url(self.devices[i]))
            self.assertEqual(
                obj["display"],
                self.devices[i].display,
            )
            self.assertEqual(
                obj["name"],
                self.devices[i].name,
            )

    def test_update_association_data_on_location(self):
        """
        Check that relationship-associations can be updated via the 'relationships' field.
        """
        self.add_permissions(
            "dcim.view_device",
            "dcim.view_location",
            "dcim.change_location",
            "extras.view_relationship",
            "extras.view_relationshipassociation",
            "extras.add_relationshipassociation",
            "extras.delete_relationshipassociation",
        )
        initial_response = self.client.get(
            reverse("dcim-api:location-detail", kwargs={"pk": self.locations[0].pk}) + "?include=relationships",
            **self.header,
        )
        self.assertHttpStatus(initial_response, status.HTTP_200_OK)

        url = reverse("dcim-api:location-detail", kwargs={"pk": self.locations[0].pk})

        with self.subTest("Round-trip of same relationships data is a no-op"):
            response = self.client.patch(
                url,
                {"relationships": initial_response.data["relationships"]},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(3, RelationshipAssociation.objects.filter(relationship=self.relationship).count())
            for association in self.associations:
                self.assertTrue(RelationshipAssociation.objects.filter(pk=association.pk).exists())

        with self.subTest("Omitting relationships data entirely is valid"):
            response = self.client.patch(
                url,
                {},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(3, RelationshipAssociation.objects.filter(relationship=self.relationship).count())
            for association in self.associations:
                self.assertTrue(RelationshipAssociation.objects.filter(pk=association.pk).exists())

        with self.subTest("Error handling: nonexistent relationship"):
            response = self.client.patch(
                url,
                {"relationships": {"nonexistent-relationship": {"peer": {"objects": []}}}},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                str(response.data["relationships"][0]),
                '"nonexistent-relationship" is not a relationship on dcim.Location',
            )
            self.assertEqual(3, RelationshipAssociation.objects.filter(relationship=self.relationship).count())
            for association in self.associations:
                self.assertTrue(RelationshipAssociation.objects.filter(pk=association.pk).exists())

        with self.subTest("Error handling: wrong relationship"):
            Relationship.objects.create(
                label="Device-to-Device",
                key="device_to_device",
                source_type=self.device_type,
                destination_type=self.device_type,
                type=RelationshipTypeChoices.TYPE_ONE_TO_ONE,
            )
            response = self.client.patch(
                url,
                {"relationships": {"device_to_device": {"peer": {"objects": []}}}},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                str(response.data["relationships"][0]), '"device_to_device" is not a relationship on dcim.Location'
            )
            self.assertEqual(3, RelationshipAssociation.objects.filter(relationship=self.relationship).count())
            for association in self.associations:
                self.assertTrue(RelationshipAssociation.objects.filter(pk=association.pk).exists())

        with self.subTest("Error handling: wrong relationship side"):
            response = self.client.patch(
                url,
                {"relationships": {self.relationship.key: {"source": {"objects": []}}}},
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(
                str(response.data["relationships"][0]),
                '"source" is not a valid side for "Devices found elsewhere" on dcim.Location',
            )
            self.assertEqual(3, RelationshipAssociation.objects.filter(relationship=self.relationship).count())
            for association in self.associations:
                self.assertTrue(RelationshipAssociation.objects.filter(pk=association.pk).exists())

        with self.subTest("Valid data: create/no-op/delete on RelationshipAssociations"):
            response = self.client.patch(
                url,
                {
                    "relationships": {
                        self.relationship.key: {
                            "destination": {
                                "objects": [
                                    # remove devices[0] by omission
                                    str(self.devices[1].pk),  # existing device identified by PK
                                    {"name": self.devices[2].name},  # existing device identified by attributes
                                    {"id": self.devices[3].pk},  # new device association
                                ]
                            }
                        }
                    },
                },
                format="json",
                **self.header,
            )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            # Removed association
            self.assertFalse(RelationshipAssociation.objects.filter(pk=self.associations[0].pk).exists())
            # Unchanged associations
            self.assertTrue(RelationshipAssociation.objects.filter(pk=self.associations[1].pk).exists())
            self.assertTrue(RelationshipAssociation.objects.filter(pk=self.associations[2].pk).exists())
            # Created association
            self.assertTrue(RelationshipAssociation.objects.filter(destination_id=self.devices[3].pk).exists())


class GenericForeignKeyValidationTest(APITestCase):
    """
    Unit-level coverage of the GenericForeignKey enforcement in
    `ValidatedModelSerializer.validate()`.

    Uses `RelationshipAssociationSerializer` as the test target because it has multiple GFKs
    (source and destination) and no custom `validate()` override that would interfere with the
    code path under test.
    """

    @classmethod
    def setUpTestData(cls):
        cls.location_type = ContentType.objects.get_for_model(Location)
        cls.device_type_ct = ContentType.objects.get_for_model(Device)
        cls.location_status = Status.objects.get_for_model(Location).first()

        cls.relationship = Relationship.objects.create(
            label="GFK Validation Many-to-Many",
            key="gfk_validation_m2m",
            type=RelationshipTypeChoices.TYPE_MANY_TO_MANY,
            source_type=cls.location_type,
            destination_type=cls.device_type_ct,
        )

        lt = LocationType.objects.get(name="Campus")
        cls.locations = [
            Location.objects.create(name=f"GFK Loc {n}", status=cls.location_status, location_type=lt) for n in range(3)
        ]
        manufacturer = Manufacturer.objects.first()
        device_type = DeviceType.objects.create(manufacturer=manufacturer, model="GFK DT")
        device_role = Role.objects.get_for_model(Device).first()
        device_status = Status.objects.get_for_model(Device).first()
        cls.devices = [
            Device.objects.create(
                name=f"GFK Dev {n}",
                device_type=device_type,
                role=device_role,
                location=cls.locations[0],
                status=device_status,
            )
            for n in range(3)
        ]

        # An existing association used as the `instance` for partial-update tests
        cls.existing = RelationshipAssociation.objects.create(
            relationship=cls.relationship,
            source_type=cls.location_type,
            source_id=cls.locations[0].pk,
            destination_type=cls.device_type_ct,
            destination_id=cls.devices[0].pk,
        )

    def _request_context(self):
        factory = APIRequestFactory()
        raw = factory.post("/")
        force_authenticate(raw, user=self.user)
        drf_request = DRFRequest(raw)
        drf_request.user = self.user
        return {"request": drf_request}

    def test_create_with_viewable_targets_passes_validation(self):
        """A creation whose source and destination GFK targets are both viewable is accepted."""
        self.add_permissions("extras.view_relationship", "dcim.view_location", "dcim.view_device")
        serializer = RelationshipAssociationSerializer(
            data={
                "relationship": str(self.relationship.pk),
                "source_type": "dcim.location",
                "source_id": str(self.locations[1].pk),
                "destination_type": "dcim.device",
                "destination_id": str(self.devices[1].pk),
            },
            context=self._request_context(),
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_create_rejects_non_viewable_source(self):
        """A creation referencing a non-viewable source GFK target is rejected with an error on the fk_field."""
        self.add_permissions("extras.view_relationship", "dcim.view_device")
        # User can view all Devices but only one specific Location (which we won't reference)
        self.add_permissions("dcim.view_location", constraints={"pk__in": [str(self.locations[0].pk)]})
        serializer = RelationshipAssociationSerializer(
            data={
                "relationship": str(self.relationship.pk),
                "source_type": "dcim.location",
                "source_id": str(self.locations[2].pk),
                "destination_type": "dcim.device",
                "destination_id": str(self.devices[1].pk),
            },
            context=self._request_context(),
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("source_id", serializer.errors)

    def test_partial_update_falls_back_to_instance_for_unchanged_ct_field(self):
        """
        On a partial update that changes only the `fk_field` of a GFK pair, the validator falls back
        to `self.instance` for the unchanged `ct_field` and validates the new target accordingly.
        """
        # Existing association points at devices[0]; partial update redirects to devices[1].
        self.add_permissions("dcim.view_location", constraints={"pk__in": [str(self.locations[0].pk)]})
        self.add_permissions(
            "dcim.view_device",
            constraints={"pk__in": [str(self.devices[0].pk), str(self.devices[1].pk)]},
        )
        serializer = RelationshipAssociationSerializer(
            instance=self.existing,
            data={"destination_id": str(self.devices[1].pk)},
            partial=True,
            context=self._request_context(),
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_partial_update_rejects_unviewable_new_fk_target(self):
        """A partial update changing only `fk_field` to a non-viewable target is rejected."""
        # User can view the existing target only; the new candidate (devices[2]) is hidden.
        self.add_permissions("dcim.view_location", constraints={"pk__in": [str(self.locations[0].pk)]})
        self.add_permissions("dcim.view_device", constraints={"pk__in": [str(self.devices[0].pk)]})
        serializer = RelationshipAssociationSerializer(
            instance=self.existing,
            data={"destination_id": str(self.devices[2].pk)},
            partial=True,
            context=self._request_context(),
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("destination_id", serializer.errors)


class SecretTest(APIViewTestCases.APIViewTestCase):
    model = Secret
    bulk_update_data = {}

    create_data = [
        {
            "name": "NAPALM Username",
            "provider": "environment-variable",
            "description": "Username for all NAPALM devices",
            "parameters": {
                "variable": "NAPALM_USERNAME",
            },
        },
        {
            "name": "NAPALM Password",
            "provider": "environment-variable",
            "parameters": {
                "variable": "NAPALM_PASSWORD",
            },
        },
        {
            "name": "GitHub Token for My Repository",
            "provider": "text-file",
            "parameters": {
                "path": "/github-tokens/user/myusername.txt",
            },
        },
    ]

    @classmethod
    def setUpTestData(cls):
        secrets = (
            Secret(
                name="api-test-1",
                provider="environment-variable",
                parameters={"variable": "API_TEST_1"},
            ),
            Secret(
                name="api-test-2",
                provider="environment-variable",
                parameters={"variable": "API_TEST_2"},
            ),
            Secret(
                name="api-test-3",
                provider="environment-variable",
                parameters={"variable": "API_TEST_3"},
            ),
        )

        for secret in secrets:
            secret.validated_save()

    def test_secret_check(self):
        """
        Ensure that we can check the validity of a secret.
        """

        with self.subTest("Secret is not accessible"):
            test_secret = Secret.objects.create(
                name="secret-check-test-not-accessible",
                provider="text-file",
                parameters={"path": "/tmp/does-not-matter"},  # ruff: ignore[hardcoded-temp-file]  # false positive
            )
            response = self.client.get(reverse("extras-api:secret-check", kwargs={"pk": test_secret.pk}), **self.header)
            self.assertHttpStatus(response, status.HTTP_403_FORBIDDEN)

        self.add_permissions("extras.view_secret")

        with self.subTest("Secret check successful"):
            with tempfile.NamedTemporaryFile() as secret_file:
                secret_file.write(b"HELLO WORLD")
                test_secret = Secret.objects.create(
                    name="secret-check-test-accessible",
                    provider="text-file",
                    parameters={"path": secret_file.name},
                )
                response = self.client.get(
                    reverse("extras-api:secret-check", kwargs={"pk": test_secret.pk}), **self.header
                )
                self.assertHttpStatus(response, status.HTTP_200_OK)
                self.assertEqual(response.data["result"], True)

        with self.subTest("Secret check failed"):
            test_secret = Secret.objects.create(
                name="secret-check-test-failed",
                provider="text-file",
                parameters={"path": "/tmp/does-not-exist"},  # ruff: ignore[hardcoded-temp-file]  # false positive
            )
            response = self.client.get(reverse("extras-api:secret-check", kwargs={"pk": test_secret.pk}), **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["result"], False)
            self.assertIn("not found", response.data["message"])

        with self.subTest("Secret check failed with an error the provider did not anticipate"):
            provider = registry["secrets_providers"]["text-file"]
            with mock.patch.object(provider, "get_value_for_secret", side_effect=RuntimeError("internal detail")):
                response = self.client.get(
                    reverse("extras-api:secret-check", kwargs={"pk": test_secret.pk}), **self.header
                )
            self.assertHttpStatus(response, status.HTTP_200_OK)
            self.assertEqual(response.data["result"], False)
            self.assertIn("RuntimeError raised while retrieving the secret value", response.data["message"])
            self.assertNotIn("internal detail", response.data["message"])


class SecretsGroupTest(APIViewTestCases.APIViewTestCase):
    model = SecretsGroup
    bulk_update_data = {}

    @classmethod
    def setUpTestData(cls):
        secrets = (
            Secret.objects.create(
                name="secret-1", provider="environment-variable", parameters={"variable": "SOME_VAR"}
            ),
            Secret.objects.create(
                name="secret-2", provider="environment-variable", parameters={"variable": "ANOTHER_VAR"}
            ),
        )

        secrets_groups = (
            SecretsGroup.objects.create(name="Group A"),
            SecretsGroup.objects.create(name="Group B"),
            SecretsGroup.objects.create(name="Group C", description="Some group"),
        )

        SecretsGroupAssociation.objects.create(
            secret=secrets[0],
            secrets_group=secrets_groups[0],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )
        SecretsGroupAssociation.objects.create(
            secret=secrets[1],
            secrets_group=secrets_groups[1],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )

        cls.create_data = [
            {
                "name": "Secrets Group 1",
                "description": "First Secrets Group",
            },
            {
                "name": "Secrets Group 2",
                "description": "Second Secrets Group",
            },
            {
                "name": "Secrets Group 3",
                "description": "Third Secrets Group",
            },
        ]


class SecretsGroupAssociationTest(APIViewTestCases.APIViewTestCase):
    model = SecretsGroupAssociation
    bulk_update_data = {}
    choices_fields = ["access_type", "secret_type"]

    @classmethod
    def setUpTestData(cls):
        secrets = (
            Secret.objects.create(
                name="secret-1", provider="environment-variable", parameters={"variable": "SOME_VAR"}
            ),
            Secret.objects.create(
                name="secret-2", provider="environment-variable", parameters={"variable": "ANOTHER_VAR"}
            ),
            Secret.objects.create(
                name="secret-3", provider="environment-variable", parameters={"variable": "YET_ANOTHER"}
            ),
        )

        secrets_groups = (
            SecretsGroup.objects.create(name="Group A"),
            SecretsGroup.objects.create(name="Group B"),
            SecretsGroup.objects.create(name="Group C", description="Some group"),
        )

        SecretsGroupAssociation.objects.create(
            secret=secrets[0],
            secrets_group=secrets_groups[0],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )
        SecretsGroupAssociation.objects.create(
            secret=secrets[1],
            secrets_group=secrets_groups[1],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )
        SecretsGroupAssociation.objects.create(
            secret=secrets[2],
            secrets_group=secrets_groups[2],
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )

        cls.create_data = [
            {
                "secrets_group": secrets_groups[0].pk,
                "access_type": SecretsGroupAccessTypeChoices.TYPE_SSH,
                "secret_type": SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                "secret": secrets[0].pk,
            },
            {
                "secrets_group": secrets_groups[1].pk,
                "access_type": SecretsGroupAccessTypeChoices.TYPE_SSH,
                "secret_type": SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                "secret": secrets[1].pk,
            },
            {
                "secrets_group": secrets_groups[2].pk,
                "access_type": SecretsGroupAccessTypeChoices.TYPE_SSH,
                "secret_type": SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                "secret": secrets[2].pk,
            },
        ]


class StaticGroupAssociationTest(APIViewTestCases.APIViewTestCase):
    model = StaticGroupAssociation
    choices_fields = ["associated_object_type"]

    # StaticGroupAssociation records created for SoftwareImageFile records will contain a `hashing_algorithm` key;
    # presence of strings like "md5" and "sha256" in the API response for StaticGroupAssociation is *not* a failure
    VERBOTEN_STRINGS = ("password",)

    @classmethod
    def setUpTestData(cls):
        cls.dg1 = DynamicGroup.objects.create(
            name="Locations",
            content_type=ContentType.objects.get_for_model(Location),
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        cls.dg2 = DynamicGroup.objects.create(
            name="Devices",
            content_type=ContentType.objects.get_for_model(Device),
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        cls.dg3 = DynamicGroup.objects.create(
            name="VLANs",
            content_type=ContentType.objects.get_for_model(VLAN),
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        location_pks = list(Location.objects.values_list("pk", flat=True)[:4])
        device_pks = list(Device.objects.values_list("pk", flat=True)[:4])
        StaticGroupAssociation.objects.create(
            dynamic_group=cls.dg1,
            associated_object_type=ContentType.objects.get_for_model(Location),
            associated_object_id=location_pks[0],
        )
        StaticGroupAssociation.objects.create(
            dynamic_group=cls.dg1,
            associated_object_type=ContentType.objects.get_for_model(Location),
            associated_object_id=location_pks[1],
        )
        StaticGroupAssociation.objects.create(
            dynamic_group=cls.dg2,
            associated_object_type=ContentType.objects.get_for_model(Device),
            associated_object_id=device_pks[0],
        )

        cls.create_data = [
            {
                "dynamic_group": cls.dg1.pk,
                "associated_object_type": "dcim.location",
                "associated_object_id": location_pks[2],
            },
            {
                "dynamic_group": cls.dg1.pk,
                "associated_object_type": "dcim.location",
                "associated_object_id": location_pks[3],
            },
            {
                "dynamic_group": cls.dg2.pk,
                "associated_object_type": "dcim.device",
                "associated_object_id": device_pks[2],
            },
            {
                "dynamic_group": cls.dg2.pk,
                "associated_object_type": "dcim.device",
                "associated_object_id": device_pks[3],
            },
        ]
        # Although StaticGroupAssociation REST API supports bulk-updates, the `test_bulk_update_objects` generic test
        # wants to update 3 distinct records with a *shared* set of `bulk_update_data` and doesn't provide a pattern for
        # providing different data for each updated record. This doesn't really work for StaticGroupAssociation
        # since a "realistic" bulk-update would have a different `associated_object` for each row.
        cls.bulk_update_data = {}

    def test_content_type_mismatch(self):
        self.add_permissions("extras.add_staticgroupassociation")
        data = {
            "dynamic_group": self.dg1.pk,
            "associated_object_type": "ipam.ipaddress",
            "associated_object_id": IPAddress.objects.first().pk,
        }
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_list_omits_hidden_by_default(self):
        """Test that the list view defaults to omitting associations of non-static groups."""
        sga1 = StaticGroupAssociation.all_objects.filter(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga1)
        sga2 = StaticGroupAssociation.all_objects.exclude(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga2)

        self.add_permissions("extras.view_staticgroupassociation")
        response = self.client.get(self._get_list_url(), **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIsInstance(response.data, dict)
        self.assertIn("results", response.data)
        found_sga1 = False
        found_sga2 = False
        for record in response.data["results"]:
            if record["id"] == str(sga1.id):
                found_sga1 = True
            elif record["id"] == str(sga2.id):
                found_sga2 = True
        self.assertTrue(found_sga1)
        self.assertFalse(found_sga2)

    def test_list_hidden_with_filter(self):
        """Test that the list view can show hidden associations with the appropriate filter."""
        sga1 = StaticGroupAssociation.all_objects.exclude(
            dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
        ).first()
        self.assertIsNotNone(sga1)

        self.add_permissions("extras.view_staticgroupassociation")
        response = self.client.get(f"{self._get_list_url()}?dynamic_group={sga1.dynamic_group.pk}", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertIsInstance(response.data, dict)
        self.assertIn("results", response.data)
        found_sga1 = False
        for record in response.data["results"]:
            if record["id"] == str(sga1.id):
                found_sga1 = True
        self.assertTrue(found_sga1)

    def test_dynamic_group_filter_honors_view_constraints(self):
        permitted_sga = StaticGroupAssociation.objects.filter(dynamic_group=self.dg1).first()
        self.add_permissions("extras.view_staticgroupassociation", constraints={"pk": str(permitted_sga.pk)})

        response = self.client.get(f"{self._get_list_url()}?dynamic_group={self.dg1.pk}", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual([record["id"] for record in response.data["results"]], [str(permitted_sga.pk)])

    def test_changes_to_hidden_groups_not_permitted(self):
        """Test that the REST API cannot create/update/delete hidden associations."""
        self.add_permissions(
            "extras.view_staticgroupassociation",
            "extras.add_staticgroupassociation",
            "extras.delete_staticgroupassociation",
            "extras.change_staticgroupassociation",
        )

        with self.subTest("create hidden association"):
            dg = DynamicGroup.objects.exclude(group_type=DynamicGroupTypeChoices.TYPE_STATIC).first()
            self.assertIsNotNone(dg)
            create_data = {
                "dynamic_group": str(dg.pk),
                "associated_object_type": f"{dg.content_type.app_label}.{dg.content_type.model}",
                "associated_object_id": "00000000-0000-0000-0000-000000000000",
            }
            response = self.client.post(
                f"{self._get_list_url()}?dynamic_group={dg.pk}", create_data, format="json", **self.header
            )
            self.assertHttpStatus(response, [status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN])

        with self.subTest("update hidden association"):
            sga = StaticGroupAssociation.all_objects.exclude(
                dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
            ).first()
            self.assertIsNotNone(sga)
            url = self._get_detail_url(sga) + f"?dynamic_group={sga.dynamic_group.pk}"
            update_data = {"associated_object_id": "00000000-0000-0000-0000-000000000000"}
            response = self.client.patch(url, update_data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
            sga.refresh_from_db()
            self.assertNotEqual(sga.associated_object_id, "00000000-0000-0000-0000-000000000000")

        with self.subTest("delete hidden association"):
            sga = StaticGroupAssociation.all_objects.exclude(
                dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC
            ).first()
            self.assertIsNotNone(sga)
            url = self._get_detail_url(sga) + f"?dynamic_group={sga.dynamic_group.pk}"
            response = self.client.delete(url, **self.header)
            self.assertHttpStatus(response, status.HTTP_404_NOT_FOUND)
            self.assertTrue(StaticGroupAssociation.all_objects.filter(pk=sga.pk).exists())


class StatusTest(APIViewTestCases.APIViewTestCase):
    model = Status
    bulk_update_data = {
        "color": "000000",
    }

    create_data = [
        {
            "name": "Pizza",
            "color": "0000ff",
            "content_types": ["dcim.device", "dcim.rack"],
        },
        {
            "name": "Oysters",
            "color": "00ff00",
            "content_types": ["ipam.ipaddress", "ipam.prefix"],
        },
        {
            "name": "Bad combinations",
            "color": "ff0000",
            "content_types": ["dcim.device"],
        },
        {
            "name": "Status 1",
            "color": "ff0000",
            "content_types": ["dcim.device"],
        },
    ]


class TagTest(APIViewTestCases.APIViewTestCase):
    model = Tag
    create_data = [
        {"name": "Tag 4", "content_types": [Location._meta.label_lower]},
        {"name": "Tag 5", "content_types": [Location._meta.label_lower]},
        {"name": "Tag 6", "content_types": [Location._meta.label_lower]},
    ]

    @classmethod
    def setUpTestData(cls):
        cls.update_data = {
            "name": "A new tag name",
            "content_types": [f"{ct.app_label}.{ct.model}" for ct in TaggableClassesQuery().as_queryset()],
        }
        cls.bulk_update_data = {
            "content_types": [f"{ct.app_label}.{ct.model}" for ct in TaggableClassesQuery().as_queryset()]
        }

    def test_create_tags_with_invalid_content_types(self):
        self.add_permissions("extras.add_tag")

        # Manufacturer is an OrganizationalModel, not a PrimaryModel, and therefore does not support tags
        data = {**self.create_data[0], "content_types": [Manufacturer._meta.label_lower]}
        response = self.client.post(self._get_list_url(), data, format="json", **self.header)

        tags = Tag.objects.filter(name=data["name"])
        self.assertHttpStatus(response, 400)
        self.assertFalse(tags.exists())
        self.assertIn(f"Invalid content type: {Manufacturer._meta.label_lower}", response.data["content_types"])

    def test_create_tags_without_content_types(self):
        self.add_permissions("extras.add_tag")
        data = {
            "name": "Tag 8",
        }

        response = self.client.post(self._get_list_url(), data, format="json", **self.header)
        self.assertHttpStatus(response, 400)
        self.assertEqual(str(response.data["content_types"][0]), "This field is required.")

    def test_update_tags_remove_content_type(self):
        """Test removing a tag content_type that is been tagged to a model"""
        self.add_permissions("extras.change_tag")

        tag_1 = Tag.objects.filter(content_types=ContentType.objects.get_for_model(Location)).first()
        location = Location.objects.filter(location_type=LocationType.objects.get(name="Campus")).first()
        location.tags.add(tag_1)

        tag_content_types = list(tag_1.content_types.all())
        tag_content_types.remove(ContentType.objects.get_for_model(Location))

        url = self._get_detail_url(tag_1)
        data = {"content_types": [f"{ct.app_label}.{ct.model}" for ct in tag_content_types]}

        response = self.client.patch(url, data, format="json", **self.header)
        self.assertHttpStatus(response, 400)
        self.assertEqual(
            str(response.data["content_types"][0]), "Unable to remove dcim.location. Dependent objects were found."
        )

    def test_update_tag_content_type_unchanged(self):
        """Test updating a tag without changing its content-types."""
        self.add_permissions("extras.change_tag")

        tag_instance = Tag.objects.exclude(content_types=ContentType.objects.get_for_model(Location)).first()
        tag_content_types = list(tag_instance.content_types.all())
        url = self._get_detail_url(tag_instance)
        data = {"color": ColorChoices.COLOR_LIME}

        response = self.client.patch(url, data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(response.data["color"], ColorChoices.COLOR_LIME)
        self.assertEqual(
            sorted(response.data["content_types"]), sorted([f"{ct.app_label}.{ct.model}" for ct in tag_content_types])
        )

        tag_instance.refresh_from_db()
        self.assertEqual(tag_instance.color, ColorChoices.COLOR_LIME)
        self.assertEqual(list(tag_instance.content_types.all()), tag_content_types)


#
# Team
#


class TeamTest(APIViewTestCases.APIViewTestCase):
    model = Team
    bulk_update_data = {
        "address": "Carnegie Hall, New York, NY",
    }
    validation_excluded_fields = [
        "contacts",  # M2M field, excluded by default
    ]

    @classmethod
    def setUpTestData(cls):
        # Teams associated with ObjectMetadata objects are protected, create some deletable teams
        Team.objects.create(name="Deletable team 1")
        Team.objects.create(name="Deletable team 2")
        Team.objects.create(name="Deletable team 3")

        cls.create_data = [
            {
                "name": "Team 1",
                "phone": "555-0121",
                "email": "team1@example.com",
                "contacts": [Contact.objects.first().pk, Contact.objects.last().pk],
            },
            {
                "name": "Team 2",
                "phone": "555-0122",
                "email": "team2@example.com",
                "address": "Bowser's Castle, Staten Island, NY",
            },
            {
                "name": "Team 3",
                "phone": "555-0123",
            },
            {
                "name": "Team 4",
                "email": "team4@example.com",
                "address": "Rainbow Bridge, Central NJ",
            },
        ]


class WebhookTest(APIViewTestCases.APIViewTestCase):
    model = Webhook
    create_data = [
        {
            "content_types": ["dcim.consoleport"],
            "name": "api-test-4",
            "type_create": True,
            "payload_url": "http://example.com/test4",
            "http_method": "POST",
            "http_content_type": "application/json",
            "ssl_verification": True,
            "conditions": [{"type": "expression", "source": "data.name", "negate": False}],
        },
        {
            "content_types": ["dcim.consoleport"],
            "name": "api-test-5",
            "type_update": True,
            "payload_url": "http://example.com/test5",
            "http_method": "POST",
            "http_content_type": "application/json",
            "ssl_verification": True,
        },
        {
            "content_types": ["dcim.consoleport"],
            "name": "api-test-6",
            "type_delete": True,
            "payload_url": "http://example.com/test6",
            "http_method": "POST",
            "http_content_type": "application/json",
            "ssl_verification": True,
        },
    ]
    choices_fields = ["http_method"]

    @classmethod
    def setUpTestData(cls):
        cls.webhooks = (
            Webhook(
                name="api-test-1",
                type_create=True,
                payload_url="http://example.com/test1",
                http_method="POST",
                http_content_type="application/json",
                ssl_verification=True,
                conditions=[{"type": "preset", "preset": "field_changed", "values": {"field": "model"}}],
            ),
            Webhook(
                name="api-test-2",
                type_update=True,
                payload_url="http://example.com/test2",
                http_method="POST",
                http_content_type="application/json",
                ssl_verification=True,
            ),
            Webhook(
                name="api-test-3",
                type_delete=True,
                payload_url="http://example.com/test3",
                http_method="POST",
                http_content_type="application/json",
                ssl_verification=True,
            ),
        )

        obj_type = ContentType.objects.get_for_model(DeviceType)

        for webhook in cls.webhooks:
            webhook.save()
            webhook.content_types.set([obj_type])

    conditions = [
        {
            "type": "preset",
            "preset": "field_compare",
            "values": {"field": "display", "operator": "contains", "value": "console"},
            "negate": False,
        },
        {"type": "expression", "source": "data.name", "negate": True},
    ]

    def _webhook_data(self, name, **kwargs):
        """A creation payload shaped like `create_data`, with a name and URL of its own."""
        return {
            **self.create_data[0],
            "name": name,
            "payload_url": f"http://example.com/{name}",
            "conditions": [],
            **kwargs,
        }

    def test_create_with_conditions(self):
        """`conditions` is writable, and is returned and stored exactly as it was sent."""
        self.add_permissions("extras.add_webhook")
        response = self.client.post(
            self._get_list_url(),
            self._webhook_data("api-test-conditions", conditions=self.conditions),
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(response.data["conditions"], self.conditions)
        self.assertEqual(Webhook.objects.get(name="api-test-conditions").conditions, self.conditions)

    def test_create_without_conditions_stores_an_empty_list(self):
        """Leaving the field out means the webhook fires on every change of its object types."""
        self.add_permissions("extras.add_webhook")
        response = self.client.post(
            self._get_list_url(),
            self._webhook_data("api-test-no-conditions"),
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(Webhook.objects.get(name="api-test-no-conditions").conditions, [])

    def test_create_with_a_bad_condition_is_refused_and_the_error_points_at_the_row(self):
        self.add_permissions("extras.add_webhook")
        conditions = [self.conditions[0], {"type": "preset", "preset": "no_such_preset"}]
        response = self.client.post(
            self._get_list_url(),
            self._webhook_data("api-test-bad-condition", conditions=conditions),
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Condition 2: ", str(response.data["conditions"][0]))
        self.assertIn("no_such_preset", str(response.data["conditions"][0]))
        self.assertFalse(Webhook.objects.filter(name="api-test-bad-condition").exists())

    def test_create_with_a_field_not_offered_is_refused(self):
        """The editor would show that field as `—`, so the API refuses it as the form does."""
        self.add_permissions("extras.add_webhook")
        conditions = [{"type": "preset", "preset": "field_changed", "values": {"field": "mtu"}, "negate": False}]
        response = self.client.post(
            self._get_list_url(),
            self._webhook_data("api-test-field-not-offered", conditions=conditions),
            format="json",
            **self.header,
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            [str(message) for message in response.data["conditions"]],
            [
                "Condition 1: Preset `field_changed`. "
                "Parameter `field` names `mtu`, "
                "which is not a field that can be referenced in a condition for the chosen content types."
            ],
        )

    def test_patching_content_types_alone_checks_the_stored_conditions(self):
        """Without `conditions` in the request, the stored ones are checked against the new content types."""
        self.add_permissions("extras.change_webhook")
        webhook = self.webhooks[0]
        webhook.conditions = [
            {"type": "preset", "preset": "field_changed", "values": {"field": "model"}, "negate": False}
        ]
        webhook.save()

        response = self.client.patch(
            self._get_detail_url(webhook), {"content_types": ["dcim.consoleport"]}, format="json", **self.header
        )
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            "names `model`, which is not a field that can be referenced in a condition for the chosen content types",
            str(response.data["conditions"]),
        )

    def test_patching_any_field_checks_the_stored_conditions(self):
        """A partial update without the conditions is still refused while they cannot be referenced, as in the form."""
        self.add_permissions("extras.change_webhook")
        webhook = self.webhooks[0]
        webhook.conditions = [
            {"type": "preset", "preset": "field_changed", "values": {"field": "mtu"}, "negate": False}
        ]
        webhook.save()

        response = self.client.patch(self._get_detail_url(webhook), {"enabled": False}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertIn("names `mtu`", str(response.data["conditions"]))
        webhook.refresh_from_db()
        self.assertTrue(webhook.enabled)

    def test_patching_another_field_leaves_conditions_alone(self):
        """A PATCH that never mentions `conditions` must not clear what is already stored."""
        self.add_permissions("extras.change_webhook")
        webhook = self.webhooks[0]
        webhook.conditions = self.conditions
        webhook.save()

        response = self.client.patch(self._get_detail_url(webhook), {"enabled": False}, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)
        webhook.refresh_from_db()
        self.assertEqual(webhook.conditions, self.conditions)

    def test_webhooks_like_an_existing_webhook_are_saved(self):
        """`api-test-1` is on DCIM | device type, create, http://example.com/test1."""
        self.add_permissions("extras.add_webhook", "extras.change_webhook")
        existing_webhook = self.webhooks[0]
        request_settings = {
            "payload_url": existing_webhook.payload_url,
            "http_method": existing_webhook.http_method,
            "http_content_type": existing_webhook.http_content_type,
            "ssl_verification": existing_webhook.ssl_verification,
        }
        cases = [
            (
                "different content type",
                {"name": "api-test-7", "content_types": ["dcim.consoleport"], "type_create": True},
            ),
            (
                "different action",
                {"name": "api-test-8", "content_types": ["dcim.devicetype"], "type_update": True},
            ),
            (
                "same content type, same URL and a common action",
                {"name": "api-test-9", "content_types": ["dcim.devicetype"], "type_create": True, "type_update": True},
            ),
        ]
        for label, data in cases:
            with self.subTest(label):
                response = self.client.post(
                    self._get_list_url(), {**request_settings, **data}, format="json", **self.header
                )
                self.assertHttpStatus(response, status.HTTP_201_CREATED)

        with self.subTest("PATCH to the same URL and a common action"):
            data = {"payload_url": existing_webhook.payload_url, "type_create": True}
            response = self.client.patch(self._get_detail_url(self.webhooks[1]), data, format="json", **self.header)
            self.assertHttpStatus(response, status.HTTP_200_OK)

    def test_patch_webhooks(self):
        self.add_permissions("extras.change_webhook")

        instance = Webhook.objects.create(
            name="api-test-4",
            type_update=True,
            payload_url=self.webhooks[1].payload_url,
            http_method="POST",
            http_content_type="application/json",
            ssl_verification=True,
        )
        instance.content_types.set([ContentType.objects.get_for_model(DeviceType)])

        data = {"type_delete": True}
        response = self.client.patch(self._get_detail_url(self.webhooks[2]), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        data = {"content_types": ["dcim.device"]}
        response = self.client.patch(self._get_detail_url(self.webhooks[2]), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)

        data = {"payload_url": "http://example.com/test4"}
        response = self.client.patch(self._get_detail_url(self.webhooks[2]), data, format="json", **self.header)
        self.assertHttpStatus(response, status.HTTP_200_OK)


class RoleTest(APIViewTestCases.APIViewTestCase):
    model = Role
    bulk_update_data = {
        "color": "000000",
    }

    create_data = [
        {
            "name": "Role 1",
            "color": "0000ff",
            "content_types": ["dcim.device", "dcim.rack"],
        },
        {
            "name": "Role 2",
            "color": "0000ff",
            "content_types": ["dcim.rack"],
        },
        {
            "name": "Role 3",
            "color": "0000ff",
            "content_types": ["ipam.ipaddress", "ipam.vlan"],
        },
    ]
