from functools import partial
import json
import logging
from typing import Any, Dict, Optional
from urllib.parse import parse_qs

from django import forms as django_forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.forms import CheckboxInput
from django.forms.utils import pretty_name
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import urlencode
from django.template.loader import get_template, render_to_string, TemplateDoesNotExist
from django.urls import reverse
from django.urls.exceptions import NoReverseMatch
from django.utils.cache import patch_vary_headers
from django.utils.dateparse import parse_datetime
from django.utils.encoding import iri_to_uri
from django.utils.formats import date_format
from django.utils.html import format_html, format_html_join
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import get_current_timezone, localtime, now
from django.views.generic import View
from django_tables2 import RequestConfig
from jsonschema import SchemaError
from jsonschema.validators import Draft7Validator
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.choices import ButtonActionColorChoices
from nautobot.core.constants import PAGINATE_COUNT_DEFAULT
from nautobot.core.exceptions import CeleryWorkerNotRunningException, FilterSetFieldNotFound
from nautobot.core.forms import ApprovalForm, restrict_form_fields
from nautobot.core.forms.forms import DynamicFilterFormSet
from nautobot.core.models.querysets import count_related
from nautobot.core.models.utils import pretty_print_query
from nautobot.core.templatetags import helpers
from nautobot.core.templatetags.helpers import bettertitle
from nautobot.core.templatetags.perms import can_cancel, can_change
from nautobot.core.ui import object_detail
from nautobot.core.ui.breadcrumbs import (
    BaseBreadcrumbItem,
    Breadcrumbs,
    context_object_attr,
    InstanceParentBreadcrumbItem,
    ModelBreadcrumbItem,
    ViewNameBreadcrumbItem,
)
from nautobot.core.ui.choices import SectionChoices
from nautobot.core.ui.titles import Titles
from nautobot.core.utils.config import get_settings_or_config
from nautobot.core.utils.data import coerce_paginate_count
from nautobot.core.utils.deprecation import warn_deprecated_at_caller
from nautobot.core.utils.lookup import (
    get_filterset_for_model,
    get_form_for_model,
    get_model_for_view_name,
    get_route_for_model,
    get_table_class_string_from_view_name,
    get_table_for_model,
)
from nautobot.core.utils.requests import (
    is_single_choice_field,
    normalize_querydict,
)
from nautobot.core.views import generic, viewsets
from nautobot.core.views.mixins import (
    ObjectBulkCreateViewMixin,
    ObjectBulkDestroyViewMixin,
    ObjectBulkUpdateViewMixin,
    ObjectChangeLogViewMixin,
    ObjectDataComplianceViewMixin,
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectEditViewMixin,
    ObjectListViewMixin,
    ObjectNotesViewMixin,
)
from nautobot.core.views.paginator import EnhancedPaginator, get_paginate_count
from nautobot.core.views.utils import (
    check_filter_for_display,
    common_detail_view_context,
    get_obj_from_context,
    prepare_cloned_fields,
)
from nautobot.core.views.viewsets import NautobotUIViewSet
from nautobot.dcim.models import Controller, Device, Interface, Module, Rack, VirtualDeviceContext
from nautobot.dcim.tables import (
    ControllerTable,
    DeviceTable,
    InterfaceTable,
    ModuleTable,
    RackTable,
    VirtualDeviceContextTable,
)
from nautobot.extras.conditions.forms import ConditionRowForm, errors_by_row_and_control
from nautobot.extras.conditions.model_fields import addressable_fields
from nautobot.extras.constants import PENDING_WORKFLOWS_ERROR_CODE
from nautobot.extras.context_managers import deferred_change_logging_for_bulk_operation
from nautobot.extras.jobs_cancel import CancelFactory, user_can_cancel_job_result
from nautobot.extras.templatetags.approvals import render_approval_workflow_state
from nautobot.extras.utils import (
    fixup_filterset_query_params,
    get_base_template,
    get_kubernetes_job_manifest,
    get_pending_approval_workflow_stages,
    get_worker_count,
)
from nautobot.ipam.models import IPAddress, IPAddressRange, Prefix, VLAN
from nautobot.ipam.tables import IPAddressRangeTable, IPAddressTable, PrefixTable, VLANTable
from nautobot.virtualization.models import VirtualMachine, VMInterface
from nautobot.virtualization.tables import VirtualMachineTable, VMInterfaceTable
from nautobot.vpn.models import VPN, VPNProfile, VPNTunnel, VPNTunnelEndpoint
from nautobot.vpn.tables import VPNProfileTable, VPNTable, VPNTunnelEndpointTable, VPNTunnelTable

from . import filters, forms, jobs_ui, tables
from .api import serializers
from .choices import (
    ApprovalWorkflowStateChoices,
    CustomFieldTypeChoices,
    DynamicGroupTypeChoices,
    JobExecutionType,
    JobQueueTypeChoices,
    JobResultStatusChoices,
    MetadataTypeDataTypeChoices,
    ScheduledJobStateChoices,
)
from .datasources import (
    get_datasource_contents,
    get_git_repository_for_sync,
)
from .jobs import get_job
from .models import (
    ApprovalWorkflow,
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    ApprovalWorkflowStageResponse,
    ArchivedJobConsoleEntry,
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
    ExportTemplate,
    ExternalIntegration,
    GitRepository,
    GraphQLQuery,
    ImageAttachment,
    Job as JobModel,
    JobButton,
    JobConsoleEntry,
    JobHook,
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
    StaticGroupAssociation,
    Status,
    Tag,
    TaggedItem,
    Team,
    UserSavedViewAssociation,
    Webhook,
)
from .registry import registry

logger = logging.getLogger(__name__)


def render_jobresult_status(status):
    """
    Render a Bootstrap-style label for a JobResult (or ArchivedJobResult) status.

    Args:
        status (str): The job result status (e.g., "FAILURE", "PENDING", etc.).

    Returns:
        str: Safe HTML string for a styled label with a fixed ID so tests work.
    """
    mapping = {
        "FAILURE": ("bg-danger", "Failed"),
        "REVOKED": ("bg-danger", "Revoked"),
        "IGNORED": ("bg-danger", "Ignored"),
        "REJECTED": ("bg-danger", "Rejected"),
        "PENDING": ("bg-body-secondary border", "Pending"),
        "STARTED": ("bg-warning", "Running"),
        "SUCCESS": ("bg-success", "Completed"),
        "RECEIVED": ("bg-warning", "Received"),
        "RETRY": ("bg-warning", "Retry"),
    }

    css_class, text = mapping.get(status, ("bg-body-secondary border", f"{status} (unrecognized)"))
    return format_html(
        '<span id="pending-result-label"><span class="badge {}">{}</span></span>',
        css_class,
        text,
    )


def render_jobresult_cancel_type(cancel_type):
    """
    Render a Bootstrap-style label for a JobCancelType.

    Args:
        cancel_type (str): The job result cancel type (e.g., "terminated", "reaped", etc.).

    Returns:
        str: Safe HTML string for a styled label with a fixed ID so tests work.
    """
    mapping = {
        "terminated": ("bg-danger", "Terminated"),
        "reaped": ("bg-warning", "Reaped"),
        "abandoned": ("bg-body-secondary border", "Abandoned"),
    }

    css_class, text = mapping.get(cancel_type, ("bg-body-secondary border", f"{cancel_type} (unrecognized)"))
    return format_html(
        '<span id="cancel-type-label"><span class="badge {}">{}</span></span>',
        css_class,
        text,
    )


class JobResultButton(object_detail.Button):
    """Custom Button that supports callable link_name and hides invalid buttons."""

    def get_link(self, context):
        """Resolve the link for this button."""
        if callable(self.link_name):
            return self.link_name(context)  # pylint: disable=not-callable
        return None

    def render(self, context):
        """Render only if a valid link exists."""
        if not self.get_link(context):
            return ""  # Hide button if no link is resolvable
        return super().render(context)


class JobResultCancelPanel(object_detail.ObjectFieldsPanel):
    def should_render(self, context):
        return context["object"].status == JobResultStatusChoices.STATUS_REVOKED


#
# Approval Workflows
#


class ApprovalWorkflowDefinitionUIViewSet(NautobotUIViewSet):
    """ViewSet for ApprovalWorkflowDefinition."""

    bulk_update_form_class = forms.ApprovalWorkflowDefinitionBulkEditForm
    filterset_class = filters.ApprovalWorkflowDefinitionFilterSet
    filterset_form_class = forms.ApprovalWorkflowDefinitionFilterForm
    form_class = forms.ApprovalWorkflowDefinitionForm
    queryset = ApprovalWorkflowDefinition.objects.all()
    serializer_class = serializers.ApprovalWorkflowDefinitionSerializer
    table_class = tables.ApprovalWorkflowDefinitionTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                table_class=tables.ApprovalWorkflowStageDefinitionTable,
                table_filter="approval_workflow_definition",
                section=SectionChoices.RIGHT_HALF,
                exclude_columns=["approval_workflow_definition", "actions"],
                add_button_route=None,
                table_title="Stages",
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                table_class=tables.ApprovalWorkflowTable,
                table_filter="approval_workflow_definition",
                section=SectionChoices.FULL_WIDTH,
                exclude_columns=["object_under_review_content_type", "approval_workflow_definition"],
                add_button_route=None,
                table_title="Workflows",
            ),
        ],
    )

    def get_extra_context(self, request, instance):
        ctx = super().get_extra_context(request, instance)
        if self.action in ("create", "update"):
            if request.POST:
                ctx["stages"] = forms.ApprovalWorkflowStageDefinitionFormSet(data=request.POST, instance=instance)
            else:
                ctx["stages"] = forms.ApprovalWorkflowStageDefinitionFormSet(instance=instance)

        return ctx

    def form_save(self, form, **kwargs):
        obj = super().form_save(form, **kwargs)

        # Process the formset for stages
        ctx = self.get_extra_context(self.request, obj)
        stages = ctx["stages"]
        if stages.is_valid():
            stages.save()
        else:
            non_form_errors = stages.non_form_errors()
            # this error comming from https://docs.djangoproject.com/en/6.0/topics/forms/formsets/#validate-min
            if "Please submit at least 1 form." in non_form_errors:
                raise ValidationError("At least one Approval Workflow Stage Definition is required.")
            raise ValidationError(stages.errors)

        return obj

    def _handle_validation_error(self, e):
        """
        Override to handle ValidationError raised during delete operations
        from pre_delete signals (e.g. pending workflows).

        Catches ValidationError with specific error code (PENDING_WORKFLOWS_ERROR_CODE)
        raised by signals.
        Displays formatted HTML error message with link to the object's workflow.
        For other errors, delegates to parent implementation.
        """
        if isinstance(e, ValidationError) and e.code == PENDING_WORKFLOWS_ERROR_CODE:
            if self.action == "update":
                cannot_delete_msg = format_html(
                    "Cannot delete Approval Workflow Stage Definition(s). "
                    "There are still pending Approval <a href='{}'>Workflows</a> including this definition. "
                    "You must approve or cancel those workflows before deleting this definition.",
                    self.obj.get_absolute_url(),
                )
            else:
                cannot_delete_msg = format_html(
                    "Cannot delete Approval Workflow Definition '{}'. "
                    "There are still pending Approval <a href='{}'>Workflows</a> using this definition. "
                    "You must approve or cancel those workflows before deleting this definition.",
                    self.obj.name,
                    self.obj.get_absolute_url(),
                )
            messages.error(self.request, cannot_delete_msg)
            self.has_error = True
        else:
            super()._handle_validation_error(e)


class ApprovalWorkflowStageDefinitionUIViewSet(NautobotUIViewSet):
    """ViewSet for ApprovalWorkflowStageDefinition."""

    bulk_update_form_class = forms.ApprovalWorkflowStageDefinitionBulkEditForm
    filterset_class = filters.ApprovalWorkflowStageDefinitionFilterSet
    filterset_form_class = forms.ApprovalWorkflowStageDefinitionFilterForm
    form_class = forms.ApprovalWorkflowStageDefinitionForm
    queryset = ApprovalWorkflowStageDefinition.objects.all()
    serializer_class = serializers.ApprovalWorkflowStageDefinitionSerializer
    table_class = tables.ApprovalWorkflowStageDefinitionTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
            ),
        ],
    )


class ApprovalWorkflowUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
    ObjectNotesViewMixin,
):
    """ViewSet for ApprovalWorkflow."""

    filterset_class = filters.ApprovalWorkflowFilterSet
    filterset_form_class = forms.ApprovalWorkflowFilterForm
    queryset = ApprovalWorkflow.objects.all()
    serializer_class = serializers.ApprovalWorkflowSerializer
    table_class = tables.ApprovalWorkflowTable
    action_buttons = ()

    class ApprovalWorkflowPanel(object_detail.ObjectFieldsPanel):
        def __init__(self, **kwargs):
            super().__init__(
                fields=(
                    "approval_workflow_definition",
                    "object_under_review",
                    "current_state",
                    "decision_date",
                    "user",
                ),
                value_transforms={
                    "current_state": [render_approval_workflow_state],
                },
                hide_if_unset=("decision_date"),
                **kwargs,
            )

        def render_key(self, key, value, context):
            obj = get_obj_from_context(context)

            if key == "object_under_review":
                return helpers.bettertitle(obj.object_under_review_content_type.model_class()._meta.verbose_name)
            if key == "user":
                return "Requesting User"
            if key == "decision_date":
                if obj.current_state == ApprovalWorkflowStateChoices.APPROVED:
                    return "Approval Date"
                elif obj.current_state == ApprovalWorkflowStateChoices.DENIED:
                    return "Denial Date"

            return super().render_key(key, value, context)

        def render_value(self, key, value, context):
            obj = get_obj_from_context(context)
            if key == "user":
                if not obj.user:
                    return obj.user_name

            return super().render_value(key, value, context)

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            ApprovalWorkflowPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                table_title="Stages",
                table_class=tables.RelatedApprovalWorkflowStageTable,
                table_filter="approval_workflow",
                section=SectionChoices.RIGHT_HALF,
                exclude_columns=["approval_workflow"],
                add_button_route=None,
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                table_title="Responses",
                table_class=tables.RelatedApprovalWorkflowStageResponseTable,
                table_filter="approval_workflow_stage__approval_workflow",
                section=SectionChoices.FULL_WIDTH,
                exclude_columns=["approval_workflow"],
                add_button_route=None,
                enable_related_link=False,
            ),
        ],
    )
    extra_detail_view_action_buttons = [
        object_detail.ExtraDetailViewActionButton(
            action="cancel",
            icon="mdi mdi-cancel",
            permission_check=can_cancel,
            link_name="extras:approvalworkflow_cancel",
            weight=100,
        )
    ]

    @action(
        detail=True,
        url_path="cancel",
        methods=["get", "post"],
        custom_view_base_action="view",
    )
    def cancel(self, request, *args, **kwargs):
        instance = self.get_object()
        if not can_cancel(request.user, instance) and instance.is_active:
            messages.error(
                request,
                "You are not permitted to cancel this workflow. This workflow can be only canceled by submitter.",
            )
            return redirect(self.get_return_url(request, instance))

        if not instance.is_active:
            messages.error(request, "Can not cancel finished approval workflow.")
            return redirect(self.get_return_url(request, instance))

        if request.method == "GET":
            if existing_response := ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=instance.active_stage, user=request.user
            ).first():
                form = ApprovalForm(initial={"comments": existing_response.comments})
            else:
                form = ApprovalForm()

            template_name = "extras/approval_workflow/cancel.html"
            return render(
                request,
                template_name,
                {
                    "obj": instance,
                    "object_under_review": instance.object_under_review,
                    "form": form,
                    "return_url": self.get_return_url(request, instance),
                },
            )

        instance.cancel(user=request.user, comments=request.data.get("comments"))
        instance.refresh_from_db()
        messages.success(request, f"You canceled {instance}.")
        return redirect(self.get_return_url(request, instance))


class ApprovalWorkflowStageUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
    ObjectNotesViewMixin,
):
    """ViewSet for ApprovalWorkflowStage."""

    filterset_class = filters.ApprovalWorkflowStageFilterSet
    filterset_form_class = forms.ApprovalWorkflowStageFilterForm
    queryset = ApprovalWorkflowStage.objects.all()
    serializer_class = serializers.ApprovalWorkflowStageSerializer
    table_class = tables.ApprovalWorkflowStageTable
    action_buttons = ()

    class ApprovalWorkflowStagePanel(object_detail.ObjectFieldsPanel):
        def __init__(self, **kwargs):
            super().__init__(
                fields=(
                    "approval_workflow",
                    "state",
                    "decision_date",
                    "approver_group",
                    "min_approvers",
                ),
                value_transforms={
                    "state": [render_approval_workflow_state],
                },
                hide_if_unset=("decision_date"),
                ignore_nonexistent_fields=True,
                **kwargs,
            )

        def render_key(self, key, value, context):
            obj = get_obj_from_context(context)

            if key == "approval_workflow":
                return "Approval Workflow"
            if key == "decision_date":
                if obj.state == ApprovalWorkflowStateChoices.APPROVED:
                    return "Approval Date"
                elif obj.state == ApprovalWorkflowStateChoices.DENIED:
                    return "Denial Date"
            if key == "min_approvers":
                return "Minimum Number of Approvers Needed"

            return super().render_key(key, value, context)

        def render_value(self, key, value, context):
            if key == "approver_group":
                user_html = format_html(
                    "<span>{}</span><ul>{}</ul>",
                    value,
                    format_html_join("\n", "<li>{}</li>", ((user,) for user in value.user_set.all())),
                )
                return user_html

            return super().render_value(key, value, context)

        def get_data(self, context):
            obj = get_obj_from_context(context)
            data = super().get_data(context)
            data["approver_group"] = obj.approval_workflow_stage_definition.approver_group
            data["min_approvers"] = obj.approval_workflow_stage_definition.min_approvers
            return data

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            ApprovalWorkflowStagePanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                table_class=tables.ApprovalWorkflowStageResponseTable,
                table_filter="approval_workflow_stage",
                section=SectionChoices.FULL_WIDTH,
                exclude_columns=["approval_workflow_stage"],
                table_title="Responses",
                enable_related_link=False,
            ),
        ],
    )

    @action(
        detail=True,
        url_path="approve",
        methods=["get", "post"],
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.view_approvalworkflowstage"],
    )
    def approve(self, request, *args, **kwargs):
        """
        Approve the approval workflow stage response.
        """
        instance = self.get_object()

        if not (
            request.user.is_superuser
            or instance.approval_workflow_stage_definition.approver_group.user_set.filter(id=request.user.id).exists()
        ):
            messages.error(request, "You are not permitted to approve this workflow stage.")
            return redirect(self.get_return_url(request, instance))

        if instance.approval_workflow.is_canceled:
            messages.error(request, "Can not approve canceled approval workflow.")
            return redirect(self.get_return_url(request, instance))

        if request.method == "GET":
            if existing_response := ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=instance, user=request.user
            ).first():
                form = ApprovalForm(initial={"comments": existing_response.comments})
            else:
                form = ApprovalForm()

            object_under_review = instance.approval_workflow.object_under_review
            template_name = getattr(object_under_review, "get_approval_template", lambda: None)()
            if not template_name:
                template_name = "extras/approval_workflow/approve.html"

            return render(
                request,
                template_name,
                {
                    "obj": instance,
                    "object_under_review": instance.approval_workflow.object_under_review,
                    "form": form,
                    "obj_type": ApprovalWorkflowStage._meta.verbose_name,
                    "return_url": self.get_return_url(request, instance),
                    "card_class": "success",
                    "button_class": "success",
                },
            )

        approval_workflow_stage_response, _ = ApprovalWorkflowStageResponse.objects.get_or_create(
            approval_workflow_stage=instance, user=request.user
        )
        approval_workflow_stage_response.comments = request.data.get("comments")
        approval_workflow_stage_response.state = ApprovalWorkflowStateChoices.APPROVED
        approval_workflow_stage_response.save()
        instance.refresh_from_db()
        messages.success(request, f"You approved {instance}.")
        return redirect(self.get_return_url(request))

    @action(
        detail=True,
        url_path="deny",
        methods=["get", "post"],
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.view_approvalworkflowstage"],
    )
    def deny(self, request, *args, **kwargs):
        """
        Deny the approval workflow stage response.
        """
        instance = self.get_object()

        if not (
            request.user.is_superuser
            or instance.approval_workflow_stage_definition.approver_group.user_set.filter(id=request.user.id).exists()
        ):
            messages.error(request, "You are not permitted to deny this workflow stage.")
            return redirect(self.get_return_url(request, instance))

        if instance.approval_workflow.is_canceled:
            messages.error(request, "Can not deny canceled approval workflow.")
            return redirect(self.get_return_url(request, instance))

        if request.method == "GET":
            if existing_response := ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=instance, user=request.user
            ).first():
                form = ApprovalForm(initial={"comments": existing_response.comments})
            else:
                form = ApprovalForm()

            return render(
                request,
                "extras/approval_workflow/deny.html",
                {
                    "obj": instance,
                    "object_under_review": instance.approval_workflow.object_under_review,
                    "form": form,
                    "obj_type": ApprovalWorkflowStage._meta.verbose_name,
                    "return_url": self.get_return_url(request, instance),
                },
            )

        approval_workflow_stage_response, _ = ApprovalWorkflowStageResponse.objects.get_or_create(
            approval_workflow_stage=instance, user=request.user
        )
        approval_workflow_stage_response.comments = request.data.get("comments")
        approval_workflow_stage_response.state = ApprovalWorkflowStateChoices.DENIED
        approval_workflow_stage_response.save()
        instance.refresh_from_db()
        messages.success(request, f"You denied {instance}.")
        return redirect(self.get_return_url(request))

    @action(
        detail=True,
        url_path="comment",
        methods=["get", "post"],
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.view_approvalworkflowstage"],
    )
    def comment(self, request, *args, **kwargs):
        """
        Comment the approval workflow stage response.
        """
        instance = self.get_object()

        if not instance.is_not_done_stage:
            messages.error(
                request, f"This stage is in {instance.state} state. Can't comment on an approved or denied stage."
            )
            return redirect(self.get_return_url(request, instance))

        # We don't enforce approver-group/superuser check here, anyone can comment, not just an approver.
        if instance.approval_workflow.is_canceled:
            messages.error(request, "Can not comment canceled approval workflow.")
            return redirect(self.get_return_url(request, instance))

        if request.method == "GET":
            if existing_response := ApprovalWorkflowStageResponse.objects.filter(
                approval_workflow_stage=instance, user=request.user
            ).first():
                form = ApprovalForm(initial={"comments": existing_response.comments})
            else:
                form = ApprovalForm()

            template_name = "extras/approval_workflow/comment.html"

            return render(
                request,
                template_name,
                {
                    "obj": instance,
                    "object_under_review": instance.approval_workflow.object_under_review,
                    "form": form,
                    "obj_type": ApprovalWorkflowStage._meta.verbose_name,
                    "return_url": self.get_return_url(request, instance),
                },
            )

        approval_workflow_stage_response, _ = ApprovalWorkflowStageResponse.objects.get_or_create(
            approval_workflow_stage=instance, user=request.user
        )
        approval_workflow_stage_response.comments = request.data.get("comments")
        # we don't want to change a state if is approved, denied or canceled
        if approval_workflow_stage_response.state == ApprovalWorkflowStateChoices.PENDING:
            approval_workflow_stage_response.state = ApprovalWorkflowStateChoices.COMMENT
        approval_workflow_stage_response.save()
        instance.refresh_from_db()
        messages.success(request, f"You commented {instance}.")
        return redirect(self.get_return_url(request))


class ApproverDashboardView(ObjectListViewMixin):
    """
    View for the dashboard of approval workflow stages waiting for the current user to approve.
    """

    queryset = ApprovalWorkflowStage.objects.all()
    filterset_class = filters.ApprovalWorkflowStageFilterSet
    filterset_form_class = forms.ApprovalWorkflowStageFilterForm
    table_class = tables.ApproverDashboardTable
    template_name = "extras/approval_dashboard.html"
    action_buttons = ()

    def get_template_name(self):
        """
        Override the template names to use the custom dashboard template.
        """
        if self.request.headers.get("HX-Request", False):
            return super().get_template_name()
        return self.template_name

    def get_extra_context(self, request, instance):
        """
        Get the extra context for the dashboard view.
        """
        context = super().get_extra_context(request, instance)
        context["title"] = "My Approvals"
        context["approval_view"] = True
        return context

    def get_queryset(self):
        """
        Filter the queryset to only include approval workflow stages that are pending approval
        and are assigned to the current user for approval.
        """
        return get_pending_approval_workflow_stages(self.request.user, super().get_queryset())

    def list(self, request, *args, **kwargs):
        """
        Override the list method to display a helpful message regarding the page.
        """
        if not self.request.headers.get("HX-Request", False):
            messages.info(
                request,
                "You are viewing a dashboard of approval workflow stages that are pending for your approval.",
            )
        return super().list(request, *args, **kwargs)


class ApproveeDashboardView(ObjectListViewMixin):
    """
    View for the dashboard of approval workflows trigger by the current user.
    """

    queryset = ApprovalWorkflow.objects.all()
    filterset_class = filters.ApprovalWorkflowFilterSet
    filterset_form_class = forms.ApprovalWorkflowFilterForm
    table_class = tables.ApprovalWorkflowTable
    template_name = "extras/approval_dashboard.html"
    action_buttons = ()

    def get_template_name(self):
        """
        Override the template names to use the custom dashboard template.
        """
        if self.request.headers.get("HX-Request", False):
            return super().get_template_name()
        return self.template_name

    def get_extra_context(self, request, instance):
        """
        Get the extra context for the dashboard view.
        """
        context = super().get_extra_context(request, instance)
        context["title"] = "My Requests"
        return context

    def get_queryset(self):
        """
        Filter the queryset to only include workflows that triggered by the current users.
        """
        user = self.request.user
        if user.is_anonymous:
            return ApprovalWorkflow.objects.none()
        queryset = super().get_queryset()
        return queryset.filter(user=user).order_by("created")

    def list(self, request, *args, **kwargs):
        """
        Override the list method to display a helpful message regarding the page.
        """
        if not self.request.headers.get("HX-Request", False):
            messages.info(
                request,
                "You are viewing a dashboard of approval workflows that are requested by you.",
            )
        return super().list(request, *args, **kwargs)


class ObjectApprovalWorkflowView(generic.GenericView):
    """
    Present an pending approval workflow attached to a particular object.

    base_template: Specify to explicitly identify the base object detail template to render.
        If not provided, "<app>/<model>.html", "<app>/<model>_retrieve.html", or "generic/object_retrieve.html"
        will be used, as per `get_base_template()`.
    """

    base_template: Optional[str] = None

    def get(self, request, model, **kwargs):
        # Handle QuerySet restriction of parent object if needed

        if hasattr(model.objects, "restrict"):
            obj = get_object_or_404(model.objects.restrict(request.user, "view"), **kwargs)
        else:
            obj = get_object_or_404(model, **kwargs)

        # Gather all changes for this object (and its related objects)
        approval_workflow = get_object_or_404(
            ApprovalWorkflow.objects.restrict(request.user, "view"), object_under_review_object_id=obj.pk
        )
        stage_table = tables.RelatedApprovalWorkflowStageTable(
            ApprovalWorkflowStage.objects.restrict(request.user, "view").filter(approval_workflow=approval_workflow),
        )
        stage_table.columns.hide("approval_workflow")
        response_table = tables.RelatedApprovalWorkflowStageResponseTable(
            ApprovalWorkflowStageResponse.objects.restrict(request.user, "view").filter(
                approval_workflow_stage__approval_workflow=approval_workflow
            )
        )

        base_template = get_base_template(self.base_template, model)

        return render(
            request,
            "extras/object_approvalworkflow.html",
            {
                "object": obj,
                "verbose_name": helpers.bettertitle(obj._meta.verbose_name),
                "verbose_name_plural": obj._meta.verbose_name_plural,
                "cancel_route": "extras:approvalworkflow_cancel",
                "approval_workflow": approval_workflow,
                "base_template": base_template,
                "active_tab": "approval_workflow",
                "default_time_zone": get_current_timezone(),
                "stage_table": stage_table,
                "response_table": response_table,
                "view_titles": self.get_view_titles(model=obj, view_type=""),
                "breadcrumbs": self.get_breadcrumbs(model=obj, view_type=""),
                "detail": True,
                **common_detail_view_context(request, obj),
            },
        )


#
# Archived log models
#


class ArchivedJobConsoleEntriesTab(object_detail.DistinctViewTab):
    def should_render(self, context):
        if not super().should_render(context):
            return False

        if context.get("console_log_from_run", False):
            return True

        return ArchivedJobConsoleEntry.objects.filter(job_result_id=get_obj_from_context(context).id).exists()


class ArchivedJobResultUIViewSet(ObjectDetailViewMixin, ObjectListViewMixin):
    filterset_class = filters.ArchivedJobResultFilterSet
    filterset_form_class = forms.ArchivedJobResultFilterForm
    queryset = ArchivedJobResult.objects.all()
    serializer_class = serializers.ArchivedJobResultSerializer
    table_class = tables.ArchivedJobResultTable
    action_buttons = ()

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                label="Summary of Results",
                weight=100,
                fields=[
                    "name",
                    "status",
                    "date_created",
                    "date_started",
                    "user_name",
                    "result",
                ],
                value_transforms={"status": [render_jobresult_status]},
            ),
            object_detail.Panel(
                weight=200,
                section=object_detail.SectionChoices.FULL_WIDTH,
                body_content_template_path="extras/inc/archivedjoblogentry_table_filter.html",
                body_wrapper_template_path="components/panel/body_wrapper_table.html",
            ),
        ),
        extra_buttons=[
            JobResultButton(
                weight=120,
                label="Export Logs",
                color=ButtonActionColorChoices.EXPORT,
                icon="mdi-database-export",
                required_permissions=["extras.view_archivedjoblogentry"],
                link_name=lambda ctx: (
                    reverse("extras-api:archivedjoblogentry-list") + f"?job_result={ctx['object'].pk}&format=csv"
                ),
            ),
            JobResultButton(
                weight=130,
                label="Export Console Logs",
                color=ButtonActionColorChoices.EXPORT,
                icon="mdi-database-export",
                required_permissions=["extras.view_archivedjobconsoleentry"],
                render_on_tab_id=["job_console_entries"],
                link_name=lambda ctx: reverse(
                    "extras:archivedjobresult_export_job_console_entries", kwargs={"pk": ctx["object"].pk}
                ),
            ),
        ],
        extra_tabs=[
            ArchivedJobConsoleEntriesTab(
                weight=object_detail.Tab.WEIGHT_ADVANCED_TAB + 50,
                url_name="extras:archivedjobresult_job_console_entries",
                tab_id="job_console_entries",
                label="Console Log",
                layout=object_detail.LayoutChoices.ONE_OVER_TWO,
                panels=[],
                required_permissions=["extras.view_archivedjobconsoleentry"],
            )
        ],
    )

    # Attach new panel directly to the Advanced tab
    advanced_tab = next(tab for tab in object_detail_content.tabs if tab.label == "Advanced")
    advanced_tab.panels = (
        *advanced_tab.panels,
        object_detail.ObjectTextPanel(
            label="Job Keyword Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=300,
            object_field="task_kwargs",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        object_detail.ObjectTextPanel(
            label="Job Positional Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=400,
            object_field="task_args",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        object_detail.ObjectTextPanel(
            label="Job Celery Keyword Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=500,
            object_field="celery_kwargs",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        JobResultCancelPanel(
            label="Cancel Details",
            section=SectionChoices.RIGHT_HALF,
            weight=100,
            fields=[
                "date_canceled",
                "canceled_by_user_name",
                "cancel_type",
            ],
            value_transforms={
                "cancel_type": [render_jobresult_cancel_type],
            },
        ),
        object_detail.ObjectFieldsPanel(
            label="Worker",
            section=SectionChoices.RIGHT_HALF,
            weight=200,
            fields=[
                "worker",
                "task_name",
                "meta",
            ],
        ),
        object_detail.ObjectTextPanel(
            label="Traceback",
            section=SectionChoices.RIGHT_HALF,
            weight=300,
            object_field="traceback",
            render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
        ),
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        if self.action in ["retrieve", "job_console_entries"]:
            context.update(
                {
                    "result": instance,
                    "console_log_from_run": instance.celery_kwargs.get("nautobot_job_console_log", False),
                }
            )

        return context

    @action(
        detail=True,
        url_path="log-table",
        url_name="log-table",  # "log_table" would be more correct, but we're matching JobResultUIViewSet.log_table.
        custom_view_base_action="view",
    )
    def log_table(self, request, pk=None):
        """Return a rendered ArchivedJobLogEntry table for an ArchivedJobResult."""
        instance = get_object_or_404(self.queryset.restrict(request.user, "view"), pk=pk)

        filter_q = request.GET.get("q")
        if filter_q:
            queryset = instance.job_log_entries.restrict(request.user, "view").filter(
                Q(message__icontains=filter_q) | Q(log_level__icontains=filter_q)
            )
        else:
            queryset = instance.job_log_entries.restrict(request.user, "view")

        log_table = tables.ArchivedJobLogEntryTable(data=queryset, user=request.user)
        paginate = {
            "paginator_class": EnhancedPaginator,
            "per_page": get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(log_table)

        if request.headers.get("HX-Request"):
            job_is_pending = instance.status in JobResultStatusChoices.UNREADY_STATES

            context = {
                "job_result": instance,
                "job_is_pending": job_is_pending,
                "has_logs": queryset.exists(),
                "table_html": log_table.as_html(request),
                "log_table_url": request.get_full_path(),
            }
            response = render(request, "extras/inc/archivedjobresult_log_table_partial.html", context)
            patch_vary_headers(response, ["HX-Request"])
            return response

        response = HttpResponse(log_table.as_html(request))
        patch_vary_headers(response, ["HX-Request"])
        return response

    @action(
        detail=True,
        url_path="job-console-entries",
        url_name="job_console_entries",
        custom_view_base_action="view",
        custom_view_additional_permissions=["extras.view_archivedjobconsoleentry"],
    )
    def job_console_entries(self, request, pk=None):
        """
        Display the ArchivedJobConsoleEntry records for a given ArchivedJobResult.

        Unlike JobResultUIViewSet.job_console_entries this doesn't support real-time streaming,
        since an ArchivedJobResult is already completed, by definition.
        """
        job_result = self.get_object()

        # Handle HTMX polling for new log entries
        entries = ArchivedJobConsoleEntry.objects.restrict(user=request.user).filter(job_result=job_result)

        context = self.get_extra_context(request, job_result)
        context.update(
            {
                "object": job_result,
                "verbose_name": helpers.bettertitle(job_result._meta.verbose_name),
                "verbose_name_plural": job_result._meta.verbose_name_plural,
                "list_url": "extras:archivedjobresult_list",
                "entries": entries,
                "breadcrumbs": self.get_breadcrumbs(),
                "view_action": "detail",
            }
        )
        response = render(request, "extras/archivedjobresult_retrieve_console_log.html", context)

        return response

    @action(
        detail=True,
        url_path="export-job-console-entries",
        url_name="export_job_console_entries",
        custom_view_base_action="view",
        custom_view_additional_permissions=["extras.view_archivedjobconsoleentry"],
    )
    def export_job_console_entries(self, request, pk=None):
        """Export all console entries for an ArchivedJobResult as a plain-text file."""
        job_result = self.get_object()

        entries = ArchivedJobConsoleEntry.objects.restrict(user=request.user).filter(job_result=job_result)

        lines = []
        for entry in entries:
            # Format: [14:30:45.123] text
            ts = localtime(entry.timestamp).strftime("%H:%M:%S.%f")[:12]  # trim to ms
            lines.append(f"[{ts}] {entry.text.strip()}")

        content = "\n".join(lines)

        filename = f"{settings.BRANDING_PREPENDED_FILENAME}job_console_entries_{job_result.pk}.txt"
        response = HttpResponse(content, content_type="text/plain; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ObjectChangeDetailViewMixin(ObjectDetailViewMixin):
    """
    Shared base mixin for ArchivedObjectChange and ObjectChange detail views.
    """

    class ChangeObjectFieldsPanel(object_detail.ObjectFieldsPanel):
        """Render `object_repr` as the `changed_object` if no `changed_object` is identifiable."""

        def render_value(self, key, value, context):
            if key == "changed_object":
                if value and getattr(value, "get_absolute_url", None):
                    return helpers.hyperlinked_object(value)
                else:
                    obj = get_obj_from_context(context, self.context_object_key)
                    return helpers.placeholder(obj.object_repr)
            return super().render_value(key, value, context)

    class SnapshotPanel(object_detail.ObjectTextPanel):
        """Don't show snapshot panel if null, as `object_data` or `object_data_v2` can be"""

        def should_render(self, context):
            return (
                super().should_render(context) and getattr(get_obj_from_context(context), self.object_field) is not None
            )

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            ChangeObjectFieldsPanel(
                label="Change",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=(
                    "time",
                    "user_name",
                    "action",
                    "changed_object_type",
                    "changed_object",
                    "request_id",
                    "change_context",
                    "change_context_detail",
                ),
            ),
            SnapshotPanel(
                label="Object Data",
                section=SectionChoices.LEFT_HALF,
                weight=200,
                object_field="object_data",
                render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
                collapsed=True,
            ),
            SnapshotPanel(
                label="Object Data v2",
                section=SectionChoices.LEFT_HALF,
                weight=250,
                object_field="object_data_v2",
                render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
                collapsed=True,
            ),
            object_detail.TextPanel(
                label="Difference",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                render_placeholder=False,
                body_content_template_path="extras/inc/objectchange_diff_panel.html",
                header_extra_content_template_path="extras/inc/objectchange_diff_header.html",
            ),
            object_detail.ObjectsTablePanel(
                table_title="Related Changes",
                section=SectionChoices.FULL_WIDTH,
                weight=300,
                context_table_key="related_changes_table",
                header_extra_content_template_path="extras/inc/related_changes_header.html",
                footer_content_template_path=None,
            ),
        )
    )

    def get_extra_context(self, request, instance):
        """
        Add the snapshot diff, previous/next change links, and Related Changes table to the detail view context.
        """
        context = super().get_extra_context(request, instance)

        if self.action == "retrieve":
            # `related_changes` here is NOT `instance.get_related_changes()`, despite the similar names.
            # `related_changes` == others with the same `request_id`, regardless of `changed_object`.
            # `instance.get_related_changes()` == others with the same `changed_object`, regardless of `request_id`.
            related_changes = (
                self.queryset.restrict(request.user, "view")
                .filter(request_id=instance.request_id)
                .exclude(pk=instance.pk)
            )
            related_changes_table = self.table_class(data=related_changes, orderable=False)  # pylint: disable=not-callable
            paginate = {"paginator_class": EnhancedPaginator, "per_page": get_paginate_count(request)}
            RequestConfig(request, paginate).configure(related_changes_table)

            snapshots = instance.get_snapshots()

            context.update(
                {
                    "diff_added": snapshots["differences"]["added"],
                    "diff_removed": snapshots["differences"]["removed"],
                    "next_change": instance.get_next_change(request.user),
                    "prev_change": instance.get_prev_change(request.user),
                    "related_changes_table": related_changes_table,
                    "related_changes_count": related_changes.count(),
                }
            )

        return context


class ArchivedObjectChangeUIViewSet(ObjectChangeDetailViewMixin, ObjectListViewMixin):
    filterset_class = filters.ArchivedObjectChangeFilterSet
    filterset_form_class = forms.ArchivedObjectChangeFilterForm
    queryset = ArchivedObjectChange.objects.all()
    serializer_class = serializers.ArchivedObjectChangeSerializer
    table_class = tables.ArchivedObjectChangeTable
    action_buttons = ("export",)


#
# Computed Fields
#


class ComputedFieldUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ComputedFieldBulkEditForm
    filterset_class = filters.ComputedFieldFilterSet
    filterset_form_class = forms.ComputedFieldFilterForm
    form_class = forms.ComputedFieldForm
    serializer_class = serializers.ComputedFieldSerializer
    table_class = tables.ComputedFieldTable
    queryset = ComputedField.objects.all()
    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields="__all__",
                exclude_fields=["template"],
            ),
            object_detail.ObjectTextPanel(
                label="Template",
                section=SectionChoices.FULL_WIDTH,
                weight=100,
                object_field="template",
                render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
            ),
        ),
    )


#
# Config contexts
#

# TODO(Glenn): disallow (or at least warn) user from manually editing config contexts that
# have an associated owner, such as a Git repository


class ConfigContextUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ConfigContextBulkEditForm
    filterset_class = filters.ConfigContextFilterSet
    filterset_form_class = forms.ConfigContextFilterForm
    form_class = forms.ConfigContextForm
    queryset = ConfigContext.objects.all()
    serializer_class = serializers.ConfigContextSerializer
    table_class = tables.ConfigContextTable

    class AssignmentObjectFieldsPanel(object_detail.ObjectFieldsPanel):
        def render_value(self, key, value, context):
            if key == "dynamic_groups" and not settings.CONFIG_CONTEXT_DYNAMIC_GROUPS_ENABLED:
                return None
            if not value:
                return helpers.HTML_NONE

            items = []
            for val in value.all():
                rendered_val = helpers.hyperlinked_object(val)
                items.append(rendered_val)

            if not items:
                return helpers.HTML_NONE

            return format_html("<ul>{}</ul>", format_html_join("", "<li>{}</li>", ((item,) for item in items)))

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                exclude_fields=[
                    "data",
                    "owner_content_type",
                    "owner_object_id",
                ],
                hide_if_unset=[
                    "owner",
                ],
            ),
            object_detail.Panel(
                weight=100,
                section=SectionChoices.FULL_WIDTH,
                label="Data",
                header_extra_content_template_path="extras/inc/configcontext_format.html",
                body_content_template_path="extras/inc/configcontext_data.html",
            ),
            AssignmentObjectFieldsPanel(
                weight=200,
                section=SectionChoices.RIGHT_HALF,
                label="Assignment",
                fields=[
                    "locations",
                    "roles",
                    "device_types",
                    "device_families",
                    "platforms",
                    "cluster_groups",
                    "clusters",
                    "tenant_groups",
                    "tenants",
                    "device_redundancy_groups",
                    "dynamic_groups",
                ],
            ),
        )
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        # Determine user's preferred output format
        if request.GET.get("data_format") in ["json", "yaml"]:
            context["data_format"] = request.GET.get("data_format")
            if request.user.is_authenticated:
                request.user.set_config("extras.configcontext.format", context["data_format"], commit=True)
        elif request.user.is_authenticated:
            context["data_format"] = request.user.get_config("extras.configcontext.format", "json")
        else:
            context["data_format"] = "json"

        return context


class ObjectConfigContextView(generic.ObjectView):
    base_template = None
    template_name = "extras/object_configcontext.html"

    def get_extra_context(self, request, instance):
        source_contexts = ConfigContext.objects.restrict(request.user, "view").get_for_object(instance)

        # Determine user's preferred output format
        if request.GET.get("format") in ["json", "yaml"]:
            format_ = request.GET.get("format")
            if request.user.is_authenticated:
                request.user.set_config("extras.configcontext.format", format_, commit=True)
        elif request.user.is_authenticated:
            format_ = request.user.get_config("extras.configcontext.format", "json")
        else:
            format_ = "json"

        return {
            "rendered_context": instance.get_config_context(),
            "source_contexts": source_contexts,
            "format": format_,
            "base_template": self.base_template,
            "active_tab": "config-context",
        }


#
# Config context schemas
#

# TODO(Glenn): disallow (or at least warn) user from manually editing config context schemas that
# have an associated owner, such as a Git repository


class ConfigContextSchemaDataPanel(object_detail.Panel):
    def get_extra_context(self, context: Dict[str, Any]):
        extra = super().get_extra_context(context)
        obj = get_obj_from_context(context)

        extra["data"] = obj.data_schema
        extra["format"] = context.get("data_format", "json")

        return extra


class ConfigContextSchemaUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ConfigContextSchemaBulkEditForm
    filterset_class = filters.ConfigContextSchemaFilterSet
    filterset_form_class = forms.ConfigContextSchemaFilterForm
    form_class = forms.ConfigContextSchemaForm
    queryset = ConfigContextSchema.objects.all()
    serializer_class = serializers.ConfigContextSchemaSerializer
    table_class = tables.ConfigContextSchemaTable

    def get_object_detail_content(self, instance: ConfigContextSchema):
        """Dynamically construct panels with validation logic using the instance's data_schema."""

        # Shared panels used in both cases
        panels_common = (
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                exclude_fields=[
                    "data_schema",
                    "owner_content_type",
                    "owner_object_id",
                ],
                hide_if_unset=["owner"],
            ),
            ConfigContextSchemaDataPanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                label="Data Schema",
                header_extra_content_template_path="extras/inc/configcontext_format.html",
                body_content_template_path="extras/inc/json_data.html",
            ),
        )

        # Bail out early if no usable schema
        if not isinstance(instance.data_schema, dict):
            return object_detail.ObjectDetailContent(panels=panels_common)

        try:
            Draft7Validator.check_schema(instance.data_schema)
            validator = Draft7Validator(instance.data_schema)
        except SchemaError:
            validator = None

        validation_panels = []
        if validator is None:
            validation_panels.append(
                object_detail.TextPanel(
                    label="",
                    section=SectionChoices.FULL_WIDTH,
                    weight=50,
                    context_field="invalid_schema_message",
                    render_as=object_detail.TextPanel.RenderOptions.PLAINTEXT,
                )
            )
        validation_panels.extend(
            [
                object_detail.ObjectsTablePanel(
                    section=SectionChoices.FULL_WIDTH,
                    weight=100,
                    table_title="Config Contexts",
                    table_class=tables.ConfigContextTable,
                    table_filter="config_context_schema",
                    related_field_name="schema",
                    tab_id="validation",
                    add_button_route=None,
                    extra_columns=[
                        (
                            "validation_state",
                            tables.ConfigContextSchemaValidationStateColumn(validator, "data", empty_values=()),
                        ),
                    ],
                    include_columns=["validation_state", "actions"],
                ),
                object_detail.ObjectsTablePanel(
                    section=SectionChoices.FULL_WIDTH,
                    weight=200,
                    table_title="Devices",
                    table_class=DeviceTable,
                    table_filter="local_config_context_schema",
                    tab_id="validation",
                    add_button_route=None,
                    extra_columns=[
                        (
                            "validation_state",
                            tables.ConfigContextSchemaValidationStateColumn(
                                validator, "local_config_context_data", empty_values=()
                            ),
                        ),
                    ],
                    include_columns=["validation_state"],
                ),
                object_detail.ObjectsTablePanel(
                    section=SectionChoices.FULL_WIDTH,
                    weight=300,
                    table_title="Virtual Machines",
                    table_class=VirtualMachineTable,
                    table_filter="local_config_context_schema",
                    tab_id="validation",
                    add_button_route=None,
                    extra_columns=[
                        (
                            "validation_state",
                            tables.ConfigContextSchemaValidationStateColumn(
                                validator, "local_config_context_data", empty_values=()
                            ),
                        ),
                    ],
                    include_columns=["validation_state"],
                ),
            ]
        )

        extra_tabs = (
            object_detail.DistinctViewTab(
                weight=300,
                tab_id="validation",
                label="Validation",
                url_name="extras:configcontextschema_validation",
                panels=tuple(validation_panels),
            ),
        )

        return object_detail.ObjectDetailContent(
            panels=panels_common,
            extra_tabs=extra_tabs,
        )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        # Determine user's preferred output format
        if request.GET.get("data_format") in ["json", "yaml"]:
            context["data_format"] = request.GET.get("data_format")
            if request.user.is_authenticated:
                request.user.set_config("extras.configcontextschema.format", context["data_format"], commit=True)
        elif request.user.is_authenticated:
            context["data_format"] = request.user.get_config("extras.configcontextschema.format", "json")
        else:
            context["data_format"] = "json"

        if instance:
            context["object_detail_content"] = self.get_object_detail_content(instance)
            if isinstance(instance.data_schema, dict):
                try:
                    Draft7Validator.check_schema(instance.data_schema)
                except SchemaError:
                    context["invalid_schema_message"] = "No schema available"

        return context

    @action(detail=True, url_path="validation", custom_view_base_action="view")
    def validation(self, request, *args, **kwargs):
        return Response({})


#
# Contacts
#


class ContactUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ContactBulkEditForm
    filterset_class = filters.ContactFilterSet
    filterset_form_class = forms.ContactFilterForm
    form_class = forms.ContactForm
    queryset = Contact.objects.all()
    serializer_class = serializers.ContactSerializer
    table_class = tables.ContactTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                value_transforms={
                    "address": [helpers.render_address],
                    "email": [helpers.hyperlinked_email],
                    "phone": [helpers.hyperlinked_phone_number],
                },
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                table_class=tables.TeamTable,
                table_filter="contacts",
                table_title="Assigned Teams",
                exclude_columns=["actions"],
                add_button_route=None,
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                section=SectionChoices.FULL_WIDTH,
                table_class=tables.ContactAssociationTable,
                table_filter="contact",
                table_title="Contact For",
                add_button_route=None,
                enable_related_link=False,
            ),
        ),
    )


class ContactAssociationUIViewSet(
    ObjectBulkDestroyViewMixin,
    ObjectBulkUpdateViewMixin,
    ObjectDestroyViewMixin,
    ObjectEditViewMixin,
):
    bulk_update_form_class = forms.ContactAssociationBulkEditForm
    form_class = forms.ContactAssociationForm
    filterset_class = filters.ContactAssociationFilterSet
    queryset = ContactAssociation.objects.all()
    serializer_class = serializers.ContactAssociationSerializer
    table_class = tables.AssociatedContactsTable
    object_detail_content = None


class ObjectContactTeamMixin:
    """Mixin that contains a custom post() method to create a new contact/team and assign it to an existing object"""

    def post(self, request, *args, **kwargs):
        obj = self.alter_obj(self.get_object(kwargs), request, args, kwargs)
        form = self.model_form(data=request.POST, files=request.FILES, instance=obj)
        restrict_form_fields(form, request.user)

        if form.is_valid():
            logger.debug("Form validation was successful")

            try:
                with transaction.atomic():
                    object_created = not form.instance.present_in_database
                    obj = form.save()

                    # Check that the new object conforms with any assigned object-level permissions
                    self.queryset.get(pk=obj.pk)

                if hasattr(form, "save_note") and callable(form.save_note):
                    form.save_note(instance=obj, user=request.user)

                if isinstance(obj, Contact):
                    association = ContactAssociation(
                        contact=obj,
                        associated_object_type=ContentType.objects.get(id=request.POST.get("associated_object_type")),
                        associated_object_id=request.POST.get("associated_object_id"),
                        status=Status.objects.get(id=request.POST.get("status")),
                        role=Role.objects.get(id=request.POST.get("role")) if request.POST.get("role") else None,
                    )
                else:
                    association = ContactAssociation(
                        team=obj,
                        associated_object_type=ContentType.objects.get(id=request.POST.get("associated_object_type")),
                        associated_object_id=request.POST.get("associated_object_id"),
                        status=Status.objects.get(id=request.POST.get("status")),
                        role=Role.objects.get(id=request.POST.get("role")) if request.POST.get("role") else None,
                    )
                association.validated_save()
                self.successful_post(request, obj, object_created, logger)

                if "_addanother" in request.POST:
                    # If the object has clone_fields, pre-populate a new instance of the form
                    if hasattr(obj, "clone_fields"):
                        url = f"{request.path}?{prepare_cloned_fields(obj)}"
                        return redirect(url)

                    return redirect(request.get_full_path())

                return_url = form.cleaned_data.get("return_url")
                if url_has_allowed_host_and_scheme(url=return_url, allowed_hosts=request.get_host()):
                    return redirect(iri_to_uri(return_url))
                else:
                    return redirect(self.get_return_url(request, obj))

            except ObjectDoesNotExist:
                msg = "Object save failed due to object-level permissions violation"
                logger.debug(msg)
                form.add_error(None, msg)

        else:
            logger.debug("Form validation failed")

        return render(
            request,
            self.template_name,
            {
                "obj": obj,
                "obj_type": self.queryset.model._meta.verbose_name,
                "form": form,
                "return_url": self.get_return_url(request, obj),
                "editing": obj.present_in_database,
                **self.get_extra_context(request, obj),
            },
        )


class ObjectNewContactView(ObjectContactTeamMixin, generic.ObjectEditView):
    queryset = Contact.objects.all()
    model_form = forms.ObjectNewContactForm
    template_name = "extras/object_new_contact.html"


class ObjectNewTeamView(ObjectContactTeamMixin, generic.ObjectEditView):
    queryset = Team.objects.all()
    model_form = forms.ObjectNewTeamForm
    template_name = "extras/object_new_team.html"


class ObjectAssignContactOrTeamView(generic.ObjectEditView):
    queryset = ContactAssociation.objects.all()
    model_form = forms.ContactAssociationForm
    template_name = "extras/object_assign_contact_or_team.html"


#
# Custom fields
#


class CustomFieldUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.CustomFieldBulkEditForm
    queryset = CustomField.objects.all()
    serializer_class = serializers.CustomFieldSerializer
    filterset_class = filters.CustomFieldFilterSet
    filterset_form_class = forms.CustomFieldFilterForm
    form_class = forms.CustomFieldForm
    table_class = tables.CustomFieldTable
    template_name = "extras/customfield_update.html"

    class CustomFieldObjectFieldsPanel(object_detail.ObjectFieldsPanel):
        def render_value(self, key, value, context):
            obj = get_obj_from_context(context, self.context_object_key)
            _type = getattr(obj, "type", None)

            if key == "default":
                if not value:
                    return helpers.HTML_NONE
                if _type == "markdown":
                    return helpers.render_markdown(value)
                elif _type == "json":
                    return helpers.render_json(value)
                else:
                    return helpers.placeholder(value)
            return super().render_value(key, value, context)

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            CustomFieldObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                exclude_fields=["content_types", "validation_minimum", "validation_maximum", "validation_regex"],
                value_transforms={"description": [helpers.render_markdown, helpers.placeholder]},
            ),
            object_detail.DataTablePanel(
                weight=200,
                section=SectionChoices.LEFT_HALF,
                label="Custom Field Choices",
                context_data_key="choices_data",
                context_columns_key="columns",
                context_column_headers_key="header",
            ),
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                label="Assignment",
                fields=[
                    "content_types",
                ],
                key_transforms={"content_types": "Content Types"},
            ),
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.RIGHT_HALF,
                weight=200,
                label="Validation Rules",
                fields=["validation_minimum", "validation_maximum", "validation_regex"],
                value_transforms={
                    "validation_regex": [lambda val: None if val == "" else val, helpers.pre_tag],
                },
            ),
        ]
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)

        if self.action in ("create", "update"):
            context["custom_field_min_max_types"] = list(CustomFieldTypeChoices.MIN_MAX_TYPES)
            context["custom_field_regex_types"] = list(CustomFieldTypeChoices.REGEX_TYPES)

            if request.POST:
                context["choices"] = forms.CustomFieldChoiceFormSet(data=request.POST, instance=instance)

                model_class = self.get_content_type_model_class(request.POST)
                scope_filter_context = self.get_scope_filter_context(model_class, request.POST)
                context.update(**scope_filter_context)
            else:
                context["choices"] = forms.CustomFieldChoiceFormSet(instance=instance)

                if content_type := instance.content_types.first():
                    scope_filter_context = self.get_scope_filter_context(
                        content_type.model_class(), instance.scope_filter_prefixed
                    )
                    context.update(**scope_filter_context)

        if self.action == "retrieve":
            choices_data = []

            for choice in instance.custom_field_choices.all():
                choices_data.append({"value": choice.value, "weight": choice.weight})

            context["columns"] = ["value", "weight"]
            context["header"] = ["Value", "Weight"]
            context["choices_data"] = choices_data

        return context

    @staticmethod
    def get_content_type_model_class(data):
        """
        This function will validate ContentType from POST and then return proper model class
        """
        content_type_form = forms.CustomFieldContentTypesForm(data=data)
        if content_type_form.is_valid():
            if content_type_form.cleaned_data["content_types"].exists():
                content_type = content_type_form.cleaned_data["content_types"][0]
                return content_type.model_class()
            return None

        raise ValidationError(content_type_form.errors)

    def get_scope_filter_context(self, model_class, scope_filter_data=None):
        """
        Function responsible for generating context for scope filter form.

        `scope_filter_data` can be both: value from DB or plain request.POST
        """
        prefix = "scope"
        if not scope_filter_data:
            scope_filter_data = {}

        # We need to drop empty values, because some type of fields (e.g. NaturalKeyOrPKMultipleChoiceFilter) don't accept empty list or str
        # TODO: Remove this code after fix on NaturalKeyOrPKMultipleChoiceFilter and other
        scope_filter_data_filtered = scope_filter_data.copy()
        for key in list(scope_filter_data_filtered.keys()):
            if key.startswith("scope-"):
                if hasattr(scope_filter_data_filtered, "getlist"):
                    values = scope_filter_data_filtered.getlist(key)
                else:
                    values = scope_filter_data_filtered.get(key)
                if values in ("", None, [], [""], ()):
                    scope_filter_data_filtered.pop(key)

        filterset_class = get_filterset_for_model(model_class)
        filterset = filterset_class(
            data=scope_filter_data_filtered,
            queryset=model_class.objects.all(),
            prefix=prefix,
        )
        filterset_form_class = get_form_for_model(model_class, form_prefix="Filter")
        filterset_form = filterset_form_class(scope_filter_data_filtered, prefix=prefix)
        display_filter_params = [
            # To avoid input name collision between scope filter fields and standard custom field form we're prefixing all the fields
            check_filter_for_display(filterset.filters, field_name, values, prefix=prefix)
            for field_name, values in scope_filter_data_filtered.items()
            if field_name.startswith(f"{prefix}-")
        ]

        dynamic_filter_form = DynamicFilterFormSet(filterset=filterset)(form_kwargs={"filter_fields_prefix": prefix})

        return {
            "filterset": filterset,
            "filter_params": display_filter_params,
            "dynamic_filter_form": dynamic_filter_form,
            "filter_form": filterset_form,
            "content_type_selected": True,
        }

    def form_save(self, form, **kwargs):
        obj = super().form_save(form, **kwargs)

        # Process the formset for choices
        ctx = self.get_extra_context(self.request, obj)
        choices = ctx["choices"]
        if choices.is_valid():
            choices.save()
        else:
            raise ValidationError(choices.errors)

        # Process the data for scope filter
        filter_form = ctx["filterset"].form
        if filter_form.is_valid():
            obj.set_scope_filter(filter_form.cleaned_data)
            obj.save()
        else:
            raise ValidationError(filter_form.errors)

        return obj

    @action(
        detail=False,
        methods=["GET"],
        url_path="scope-filter-fields",
        url_name="scope_filter_fields",
        custom_view_base_action="change",
    )
    def scope_filter_fields_for_content_types(self, request, *args, **kwargs):
        """
        HTMX endpoint to re-render scope filter part of form on content type update.
        """
        required_checked = request.GET.get("required", None) == "on"
        context = {"required_checked": required_checked}

        model_class = self.get_content_type_model_class(request.GET)
        if model_class and not required_checked:
            context = self.get_scope_filter_context(model_class)

        # It's rendering the whole template, but due to `hx-swap-oob` in template
        # HTMX will swap only part of the page
        html = render_to_string(
            template_name=self.template_name,
            context=context,
            request=request,
        )
        return HttpResponse(html)


#
# Custom Links
#
class CustomLinkUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.CustomLinkBulkEditForm
    filterset_class = filters.CustomLinkFilterSet
    filterset_form_class = forms.CustomLinkFilterForm
    form_class = forms.CustomLinkForm
    queryset = CustomLink.objects.all()
    serializer_class = serializers.CustomLinkSerializer
    table_class = tables.CustomLinkTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                label="Custom Link",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=[
                    "content_type",
                    "name",
                    "group_name",
                    "weight",
                    "target_url",
                    "button_class",
                    "new_window",
                ],
                value_transforms={
                    "target_url": [helpers.pre_tag],
                    "button_class": [helpers.render_button_class],
                },
            ),
            object_detail.ObjectTextPanel(
                label="Text",
                section=SectionChoices.LEFT_HALF,
                weight=200,
                object_field="text",
                render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
            ),
        ]
    )


#
# Dynamic Groups
#


class DynamicGroupUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.DynamicGroupBulkEditForm
    filterset_class = filters.DynamicGroupFilterSet
    filterset_form_class = forms.DynamicGroupFilterForm
    form_class = forms.DynamicGroupForm
    queryset = DynamicGroup.objects.all()
    serializer_class = serializers.DynamicGroupSerializer
    table_class = tables.DynamicGroupTable

    class FilterBaseTextPanel(object_detail.BaseTextPanel):
        def get_value(self, context):
            obj = get_obj_from_context(context)
            if obj.group_type == DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER:
                return obj.filter
            return helpers.HTML_NONE

        def should_render(self, context):
            obj = get_obj_from_context(context)
            return obj.group_type == DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER

    class FilterQueryLogicBaseTextPanel(object_detail.BaseTextPanel):
        def should_render(self, context):
            obj = get_obj_from_context(context)
            return obj.group_type in [
                DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER,
                DynamicGroupTypeChoices.TYPE_DYNAMIC_SET,
            ]

        def get_value(self, context):
            obj = get_obj_from_context(context)
            if obj.group_type != DynamicGroupTypeChoices.TYPE_STATIC:
                return pretty_print_query(obj.generate_query())
            return helpers.HTML_NONE

        def render_body(self, context):
            obj = get_obj_from_context(context)
            body_wrapper_template_path = (
                "extras/inc/filter_query_body_wrapper.html"
                if obj.group_type == DynamicGroupTypeChoices.TYPE_DYNAMIC_SET
                else "components/panel/body_wrapper_generic.html"
            )
            return object_detail.render_component_template(
                body_wrapper_template_path,
                context,
                body_id=self.body_id,
                body_content=self.render_body_content(context),
            )

    class AncestorDescendantObjectsTablePanel(object_detail.ObjectsTablePanel):
        def should_render(self, context):
            obj = get_obj_from_context(context)
            return obj.group_type != DynamicGroupTypeChoices.TYPE_STATIC

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=["name", "description", "content_type", "group_type", "tenant"],
            ),
            FilterBaseTextPanel(
                label="Filter",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
            ),
            FilterQueryLogicBaseTextPanel(
                label="Filter Query Logic",
                section=SectionChoices.FULL_WIDTH,
                weight=100,
                render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
            ),
            AncestorDescendantObjectsTablePanel(
                weight=200,
                section=SectionChoices.FULL_WIDTH,
                context_table_key="ancestors_table",
                related_field_name="ancestors",
                table_title="Ancestors",
                add_button_route=None,
            ),
            AncestorDescendantObjectsTablePanel(
                weight=300,
                section=SectionChoices.FULL_WIDTH,
                context_table_key="descendants_table",
                related_field_name="descendants",
                table_title="Descendants",
                add_button_route=None,
                related_list_url_name="extras:dynamicgroup_list",
            ),
        ],
        extra_tabs=(
            object_detail.DistinctViewTab(
                weight=object_detail.Tab.WEIGHT_DATACOMPLIANCE_TAB + 50,
                tab_id="members",
                label="Members",
                url_name="extras:dynamicgroup_members",
                related_object_attribute="members",
            ),
        ),
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        if self.action in ("create", "update"):
            filterform_class = instance.generate_filter_form()
            if filterform_class is None:
                context["filter_form"] = None
            elif request.POST:
                context["filter_form"] = filterform_class(data=request.POST)
            else:
                initial = instance.get_initial()
                context["filter_form"] = filterform_class(initial=initial)

            formset_kwargs = {"instance": instance}
            if request.POST:
                formset_kwargs["data"] = request.POST
            context["children"] = forms.DynamicGroupMembershipFormSet(**formset_kwargs)

        elif self.action == "retrieve":
            # Descendants table
            descendants_memberships = instance.membership_tree()
            descendants_table = tables.NestedDynamicGroupDescendantsTable(
                descendants_memberships,
                orderable=False,
            )
            descendants_tree = {m.pk: m.depth for m in descendants_memberships}

            # Ancestors table
            ancestors = instance.get_ancestors()
            ancestors_table = tables.NestedDynamicGroupAncestorsTable(
                ancestors,
                orderable=False,
            )
            ancestors_tree = instance.flatten_ancestors_tree(instance.ancestors_tree())

            context.update(
                {
                    "ancestors_table": ancestors_table,
                    "ancestors_tree": ancestors_tree,
                    "descendants_table": descendants_table,
                    "descendants_tree": descendants_tree,
                }
            )

        elif self.action == "members":
            # Members tab
            context["base_template"] = get_base_template(self.base_template, instance.model)  # pylint: disable=no-member
            model = instance.model
            table_class = get_table_for_model(model)
            members = instance.members
            if table_class is not None:
                if hasattr(members, "without_tree_fields"):
                    members = members.without_tree_fields()

                members_table = table_class(
                    members.restrict(request.user, "view"),
                    orderable=False,
                    exclude=["dynamic_group_count"],
                    hide_hierarchy_ui=True,
                )
                paginate = {
                    "paginator_class": EnhancedPaginator,
                    "per_page": get_paginate_count(request),
                }
                RequestConfig(request, paginate).configure(members_table)

                if "actions" in members_table.columns:
                    members_table.columns["actions"].column.extra_context["return_url"] = ""

                if instance.group_type != DynamicGroupTypeChoices.TYPE_STATIC:
                    context["members_list_url"] = None
                else:
                    try:
                        context["members_list_url"] = reverse(get_route_for_model(instance.model, "list"))
                    except NoReverseMatch:
                        context["members_list_url"] = None
                context.update(
                    {
                        "members_verbose_name_plural": model._meta.verbose_name_plural,
                        "members_table": members_table,
                    }
                )

        return context

    @action(detail=True, url_path="members", url_name="members", custom_view_base_action="view")
    def members(self, request, pk=None):
        return Response({})

    def form_save(self, form, commit=True, **kwargs):
        obj = form.save(commit=False)
        context = self.get_extra_context(self.request, obj)

        # Save filters
        if obj.group_type == DynamicGroupTypeChoices.TYPE_DYNAMIC_FILTER:
            filter_form = context.get("filter_form")
            if not filter_form or not filter_form.is_valid():
                form.add_error(None, "Errors encountered when saving Dynamic Group associations. See below.")
                raise ValidationError("invalid dynamic group filter_form")
            try:
                obj.set_filter(filter_form.cleaned_data)
            except ValidationError as err:
                form.add_error(None, "Invalid filter detected in existing DynamicGroup filter data.")
                for msg in getattr(err, "messages", [str(err)]):
                    if msg:
                        form.add_error(None, msg)
                raise

        if commit:
            # After filters have been set, now we save the object to the database.
            obj.save(update_cached_members=False)
            # Save m2m fields, such as Tags https://docs.djangoproject.com/en/3.2/topics/forms/modelforms/#the-save-method
            form.save_m2m()

            if obj.group_type != DynamicGroupTypeChoices.TYPE_STATIC:
                messages.warning(
                    self.request,
                    "Dynamic Group membership is not automatically recalculated after creating/editing the group, "
                    'as it may take some time to complete. You can use the "Refresh Members" button when ready.',
                )

        # Process the formsets for children
        children = context.get("children")
        if children and not children.is_valid():
            form.add_error(None, "Errors encountered when saving Dynamic Group associations. See below.")
            # dedupe only non-field errors to avoid duplicates in the banner
            added_errors = set()
            for f in children.forms:
                for msg in f.non_field_errors():
                    if msg not in added_errors:
                        form.add_error(None, msg)
                        added_errors.add(msg)
            raise ValidationError("invalid DynamicGroupMembershipFormSet")

        if commit and children:
            children.save()

        return obj

    # Suppress the global top banner when ValidationError happens
    def _handle_validation_error(self, e):
        self.has_error = True

    @action(
        detail=False,
        methods=["GET", "POST"],
        url_path="assign-members",
        url_name="bulk_assign",
        custom_view_base_action="add",
        custom_view_additional_permissions=[
            "extras.add_staticgroupassociation",
        ],
    )
    def bulk_assign(self, request):
        """
        Update the static group assignments of the provided `pk_list` (or `_all`) of the given `content_type`.

        Unlike BulkEditView, this takes a single POST rather than two to perform its operation as
        there's no separate confirmation step involved.
        """
        if request.method == "GET":
            return redirect(reverse("extras:staticgroupassociation_list"))

        # TODO more error handling - content-type doesn't exist, model_class not found, filterset missing, etc.
        content_type = ContentType.objects.get(pk=request.POST.get("content_type"))
        model = content_type.model_class()
        self.default_return_url = get_route_for_model(model, "list")
        filterset_class = get_filterset_for_model(model)

        if request.POST.get("_all"):
            if filterset_class:
                pk_list = list(filterset_class(request.GET, model.objects.only("pk")).qs.values_list("pk", flat=True))
            else:
                pk_list = list(model.objects.values_list("pk", flat=True))
        else:
            pk_list = request.POST.getlist("pk")

        form = forms.DynamicGroupBulkAssignForm(model, request.POST)
        restrict_form_fields(form, request.user)

        if form.is_valid():
            logger.debug("Form validation was successful")
            try:
                with transaction.atomic():
                    add_to_groups = list(form.cleaned_data["add_to_groups"])
                    new_group_name = form.cleaned_data["create_and_assign_to_new_group_name"]
                    if new_group_name:
                        if not request.user.has_perm("extras.add_dynamicgroup"):
                            raise DynamicGroup.DoesNotExist
                        else:
                            new_group = DynamicGroup(
                                name=new_group_name,
                                content_type=content_type,
                                group_type=DynamicGroupTypeChoices.TYPE_STATIC,
                            )
                            new_group.validated_save()
                            # Check permissions
                            DynamicGroup.objects.restrict(request.user, "add").get(pk=new_group.pk)

                            add_to_groups.append(new_group)
                            msg = "Created dynamic group"
                            logger.info(f"{msg} {new_group} (PK: {new_group.pk})")
                            msg = format_html('{} <a href="{}">{}</a>', msg, new_group.get_absolute_url(), new_group)
                            messages.success(request, msg)

                    with deferred_change_logging_for_bulk_operation():
                        associations = []
                        for pk in pk_list:
                            for dynamic_group in add_to_groups:
                                association, created = StaticGroupAssociation.objects.get_or_create(
                                    dynamic_group=dynamic_group,
                                    associated_object_type_id=content_type.id,
                                    associated_object_id=pk,
                                )
                                association.validated_save()
                                associations.append(association)
                                if created:
                                    logger.debug("Created %s", association)

                        # Enforce object-level permissions
                        permitted_associations = StaticGroupAssociation.objects.restrict(request.user, "add")
                        if permitted_associations.filter(pk__in=[assoc.pk for assoc in associations]).count() != len(
                            associations
                        ):
                            raise StaticGroupAssociation.DoesNotExist

                    if associations:
                        msg = (
                            f"Added {len(pk_list)} {model._meta.verbose_name_plural} "
                            f"to {len(add_to_groups)} dynamic group(s)."
                        )
                        logger.info(msg)
                        messages.success(request, msg)

                    if form.cleaned_data["remove_from_groups"]:
                        for dynamic_group in form.cleaned_data["remove_from_groups"]:
                            (
                                StaticGroupAssociation.objects.restrict(request.user, "delete")
                                .filter(
                                    dynamic_group=dynamic_group,
                                    associated_object_type=content_type,
                                    associated_object_id__in=pk_list,
                                )
                                .delete()
                            )

                        msg = (
                            f"Removed {len(pk_list)} {model._meta.verbose_name_plural} from "
                            f"{len(form.cleaned_data['remove_from_groups'])} dynamic group(s)."
                        )
                        logger.info(msg)
                        messages.success(request, msg)
            except ValidationError as e:
                messages.error(request, e)
            except ObjectDoesNotExist:
                msg = "Static group association failed due to object-level permissions violation"
                logger.warning(msg)
                messages.error(request, msg)

        else:
            logger.debug("Form validation failed")
            messages.error(request, form.errors)

        return redirect(self.get_return_url(request))


class ObjectDynamicGroupsView(generic.GenericView):
    """
    Present a list of dynamic groups associated to a particular object.

    Note that this isn't currently widely used, as most object detail views currently render the table inline
    rather than using this separate view. This may change in the future.

    base_template: Specify to explicitly identify the base object detail template to render.
        If not provided, "<app>/<model>.html", "<app>/<model>_retrieve.html", or "generic/object_retrieve.html"
        will be used, as per `get_base_template()`.
    """

    base_template: Optional[str] = None

    def get(self, request, model, **kwargs):
        # Handle QuerySet restriction of parent object if needed
        if hasattr(model.objects, "restrict"):
            obj = get_object_or_404(model.objects.restrict(request.user, "view"), **kwargs)
        else:
            obj = get_object_or_404(model, **kwargs)

        # Gather all dynamic groups for this object (and its related objects)
        dynamicgroups_table = tables.DynamicGroupTable(
            data=obj.dynamic_groups.restrict(request.user, "view"), orderable=False
        )
        dynamicgroups_table.columns.hide("content_type")

        # Apply the request context
        paginate = {
            "paginator_class": EnhancedPaginator,
            "per_page": get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(dynamicgroups_table)

        base_template = get_base_template(self.base_template, model)

        return render(
            request,
            "extras/object_dynamicgroups.html",
            {
                "object": obj,
                "verbose_name": obj._meta.verbose_name,
                "verbose_name_plural": obj._meta.verbose_name_plural,
                "table": dynamicgroups_table,
                "base_template": base_template,
                "active_tab": "dynamic-groups",
                "view_titles": self.get_view_titles(model=obj, view_type=""),
                "breadcrumbs": self.get_breadcrumbs(model=obj, view_type=""),
                "detail": True,
            },
        )


#
# Export Templates
#


class ExportTemplateUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ExportTemplateBulkEditForm
    filterset_class = filters.ExportTemplateFilterSet
    filterset_form_class = forms.ExportTemplateFilterForm
    form_class = forms.ExportTemplateForm
    queryset = ExportTemplate.objects.all()
    serializer_class = serializers.ExportTemplateSerializer
    table_class = tables.ExportTemplateTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                label="Details",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=["name", "owner", "description"],
            ),
            object_detail.ObjectFieldsPanel(
                label="Template",
                section=SectionChoices.LEFT_HALF,
                weight=200,
                fields=["content_type", "mime_type", "file_extension"],
            ),
            object_detail.ObjectTextPanel(
                label="Code Template",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                object_field="template_code",
                render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
            ),
        ]
    )


#
# External integrations
#


class ExternalIntegrationUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.ExternalIntegrationBulkEditForm
    filterset_class = filters.ExternalIntegrationFilterSet
    filterset_form_class = forms.ExternalIntegrationFilterForm
    form_class = forms.ExternalIntegrationForm
    queryset = ExternalIntegration.objects.select_related("secrets_group")
    serializer_class = serializers.ExternalIntegrationSerializer
    table_class = tables.ExternalIntegrationTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                # Default ordering with __all__ leaves something to be desired
                fields=[
                    "name",
                    "remote_url",
                    "http_method",
                    "headers",
                    "verify_ssl",
                    "ca_file_path",
                    "secrets_group",
                    "timeout",
                    "extra_config",
                ],
            ),
        ),
    )


#
# Git repositories
#


def git_repository_sync_view(request, pk, dry_run):
    """
    Shared UI view logic for the GitRepository `sync` and `dry-run` actions.

    Validates user permissions and Celery worker availability via
    `get_git_repository_for_sync()`, then enqueues the appropriate job
    through `GitRepository.sync()`.

    Args:
        request (HttpRequest): Request object.
        pk (UUID): GitRepository pk value.
        dry_run (bool): If True, enqueue a dry-run (diff origin and local) job
            instead of a full sync.

    Returns:
        (Union[HttpResponseForbidden,redirect]): HttpResponseForbidden if user does not have permission to run the job,
            otherwise redirect to the job result page.
    """
    try:
        repository = get_git_repository_for_sync(request, pk)
    except PermissionDenied:
        return HttpResponseForbidden()
    except CeleryWorkerNotRunningException:
        repository = get_object_or_404(GitRepository.objects.restrict(request.user, "change"), pk=pk)
        messages.error(request, "Unable to run job: Celery worker process not running.")
        return redirect(repository.get_absolute_url(), permanent=False)

    repository.sync(user=request.user, dry_run=dry_run)
    return redirect(reverse("extras:gitrepository_result", kwargs={"pk": pk}))


def check_and_call_git_repository_function(request, pk, func):
    """Helper for checking Git permissions and worker availability, then calling provided function if all is well.

    Deprecated:
        3.2.0: Use `git_repository_sync_view()` instead. This function is retained for backwards
        compatibility with downstream apps that call it directly with a custom enqueue function.

    Args:
        request (HttpRequest): request object.
        pk (UUID): GitRepository pk value.
        func (function): Enqueue git repo function, called as `func(repository, request.user)`.
    Returns:
        (Union[HttpResponseForbidden,redirect]): HttpResponseForbidden if user does not have permission to run the job,
            otherwise redirect to the job result page.
    """
    warn_deprecated_at_caller(
        "check_and_call_git_repository_function() is deprecated; use git_repository_sync_view() instead."
    )
    try:
        repository = get_git_repository_for_sync(request, pk)
    except PermissionDenied:
        return HttpResponseForbidden()
    except CeleryWorkerNotRunningException:
        repository = get_object_or_404(GitRepository.objects.restrict(request.user, "change"), pk=pk)
        messages.error(request, "Unable to run job: Celery worker process not running.")
        return redirect(repository.get_absolute_url(), permanent=False)

    func(repository, request.user)
    return redirect(reverse("extras:gitrepository_result", kwargs={"pk": pk}))


class DatasourceContentsPanel(object_detail.Panel):
    """Panel that displays the 'Provided Data Types' table for Git repositories."""

    context_object_key = None

    def __init__(self, *, context_data_key="datasource_contents", **kwargs):
        self.context_data_key = context_data_key
        kwargs.setdefault("body_wrapper_template_path", "components/panel/body_wrapper_key_value_table.html")
        super().__init__(**kwargs)

    def render_body_content(self, context):
        datasource_contents = context.get(self.context_data_key, [])
        obj = get_obj_from_context(context, self.context_object_key)

        if not datasource_contents:
            return format_html('<tr><td colspan="2">{}</td></tr>', helpers.placeholder(None))

        rows = []
        for entry in datasource_contents:
            name_cell = format_html(
                """
                <span style="display: inline-block" class="badge bg-info">
                    <span class="mdi {}"></span>
                </span>
                {}
                """,
                entry.icon,
                bettertitle(entry.name),
            )
            provided = entry.content_identifier in obj.provided_contents
            provided_cell = helpers.render_boolean(provided)
            rows.append(
                format_html(
                    "<tr><td>{}</td><td>{}</td></tr>",
                    name_cell,
                    provided_cell,
                )
            )
        return format_html("".join(rows))


class GitRepositoryObjectFieldsPanel(object_detail.ObjectFieldsPanel):
    def render_value(self, key, value, context):
        obj = get_obj_from_context(context, self.context_object_key)
        if key == "branch":
            branch_display = format_html("<code>{}</code>", value)
            if obj.current_head:
                branch_display = format_html(
                    "{} (checked out locally at commit <code>{}</code>)", branch_display, obj.current_head
                )
            else:
                branch_display = format_html("{} (not locally checked out yet)", branch_display)
            return branch_display
        return super().render_value(key, value, context)


class GitRepositoryUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.GitRepositoryBulkEditForm
    filterset_form_class = forms.GitRepositoryFilterForm
    queryset = GitRepository.objects.all()
    form_class = forms.GitRepositoryForm
    filterset_class = filters.GitRepositoryFilterSet
    serializer_class = serializers.GitRepositorySerializer
    table_class = tables.GitRepositoryTable
    view_titles = Titles(titles={"result": "{{ object.display|default:object }} - Synchronization Status"})

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            GitRepositoryObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                label="Repository Details",
                fields=["remote_url", "branch", "secrets_group"],
            ),
            DatasourceContentsPanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                label="Provided Data Types",
            ),
        ),
        extra_tabs=(
            object_detail.DistinctViewTab(
                weight=900,
                tab_id="result",
                label="Synchronization Status",
                url_name="extras:gitrepository_result",
                related_object_attribute="result",
            ),
        ),
        extra_buttons=(
            object_detail.PostButton(
                weight=100,
                color=ButtonActionColorChoices.INFO,
                link_name="extras:gitrepository_dryrun",
                label="Dry-Run",
                icon="mdi-book-refresh",
                required_permissions=["extras.change_gitrepository"],
            ),
            object_detail.PostButton(
                weight=200,
                color=ButtonActionColorChoices.RUN,
                link_name="extras:gitrepository_sync",
                label="Sync",
                icon="mdi-source-branch-sync",
                required_permissions=["extras.change_gitrepository"],
            ),
        ),
    )

    def get_extra_context(self, request, instance=None):
        context = super().get_extra_context(request, instance)
        context["datasource_contents"] = get_datasource_contents("extras.gitrepository")

        if self.action in ("list", "bulk_update", "bulk_destroy"):
            results = {
                r.task_kwargs["repository"]: r
                for r in JobResult.objects.filter(
                    task_name__startswith="nautobot.core.jobs.GitRepository",
                    task_kwargs__repository__isnull=False,
                    status__in=JobResultStatusChoices.READY_STATES,
                )
                .order_by("date_done")
                .defer("result")
            }
            context["job_results"] = results

        return context

    def form_valid(self, form):
        if hasattr(form, "instance") and form.instance is not None:
            form.instance.user = self.request.user
            form.instance.request = self.request
        return super().form_valid(form)

    def get_return_url(self, request, obj=None, default_return_url=None):
        # Only redirect to result if object exists and action is not deletion
        if request.method == "POST" and obj is not None and self.action != "destroy":
            return reverse("extras:gitrepository_result", kwargs={"pk": obj.pk})
        return super().get_return_url(request, obj=obj, default_return_url=default_return_url)

    @action(
        detail=True,
        url_path="result",
        url_name="result",
        custom_view_base_action="view",
    )
    def result(self, request, pk=None):
        instance = self.get_object()
        job_result = instance.get_latest_sync()

        context = {
            **super().get_extra_context(request, instance),
            "result": job_result or {},
            "base_template": "extras/gitrepository_retrieve.html",
            "object": instance,
            "active_tab": "result",
            "verbose_name": instance._meta.verbose_name,
        }

        return Response(
            context,
            template_name="extras/gitrepository_result.html",
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="sync",
        url_name="sync",
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.change_gitrepository"],
    )
    def sync(self, request, pk=None):
        return git_repository_sync_view(request, pk, dry_run=False)

    @action(
        detail=True,
        methods=["post"],
        url_path="dry-run",
        url_name="dryrun",
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.change_gitrepository"],
    )
    def dry_run(self, request, pk=None):
        return git_repository_sync_view(request, pk, dry_run=True)


#
# Saved GraphQL queries
#


class GraphQLQueryUIViewSet(NautobotUIViewSet):
    filterset_form_class = forms.GraphQLQueryFilterForm
    queryset = GraphQLQuery.objects.all()
    form_class = forms.GraphQLQueryForm
    filterset_class = filters.GraphQLQueryFilterSet
    serializer_class = serializers.GraphQLQuerySerializer
    table_class = tables.GraphQLQueryTable
    action_buttons = ("add", "export", "import")

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                label="Query",
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=["name", "query", "variables"],
                value_transforms={
                    "query": [lambda val: format_html('<pre><code class="language-graphql">{}</code></pre>', val)],
                    "variables": [lambda val: helpers.render_json(val, syntax_highlight=True, pretty_print=True)],
                },
            ),
            object_detail.Panel(
                weight=100,
                section=object_detail.SectionChoices.RIGHT_HALF,
                body_content_template_path="extras/inc/graphqlquery_execute.html",
                body_wrapper_template_path="components/panel/body_wrapper_table.html",
            ),
        )
    )


#
# Image attachments
#


class ImageAttachmentEditView(generic.ObjectEditView):
    """
    View for creating and editing ImageAttachments.

    Note that a URL kwargs parameter of "pk" identifies an existing ImageAttachment to edit,
    while kwargs of "object_id" or "slug" identify the parent model instance to attach an ImageAttachment to.
    """

    queryset = ImageAttachment.objects.all()
    model_form = forms.ImageAttachmentForm

    def get_object(self, kwargs):
        if "pk" in kwargs:
            return get_object_or_404(self.queryset, pk=kwargs["pk"])
        return self.queryset.model()

    def alter_obj(self, obj, request, url_args, url_kwargs):
        if not obj.present_in_database:
            # Assign the parent object based on URL kwargs
            model = url_kwargs.get("model")
            if "object_id" in url_kwargs:
                obj.parent = get_object_or_404(model, pk=url_kwargs["object_id"])
            elif "slug" in url_kwargs:
                obj.parent = get_object_or_404(model, slug=url_kwargs["slug"])
            else:
                raise RuntimeError("Neither object_id nor slug were provided?")
        return obj

    def get_return_url(self, request, obj=None, default_return_url=None):
        return obj.parent.get_absolute_url()


class ImageAttachmentDeleteView(generic.ObjectDeleteView):
    queryset = ImageAttachment.objects.all()

    def get_return_url(self, request, obj=None, default_return_url=None):
        return obj.parent.get_absolute_url()


#
# Jobs
#


class JobUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.JobBulkEditForm
    queryset = JobModel.objects.all()
    serializer_class = serializers.JobSerializer
    table_class = tables.JobTable
    # 4.0 TODO: Rename JobForm to JobDataForm and JobEditForm to JobForm.
    form_class = forms.JobEditForm
    filterset_class = filters.JobFilterSet
    filterset_form_class = forms.JobFilterForm
    action_buttons = ()
    non_filter_params = (*ObjectListViewMixin.non_filter_params, "display")
    base_template = "generic/object_retrieve.html"
    # Use "object_retrieve.html" explicitly; get_base_template() resolves to
    # "job.html" for Job models, which uses the wrong layout for changelog.

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                label="Source Code",
                fields=[
                    "module_name",
                    "job_class_name",
                    "class_path",
                    "source_version",
                    "installed",
                    "is_job_hook_receiver",
                    "is_job_button_receiver",
                ],
            ),
            jobs_ui.JobObjectFieldsPanel(
                weight=200,
                section=SectionChoices.LEFT_HALF,
                label="Job",
                fields=["grouping", "name", "description", "enabled"],
                value_transforms={
                    "description": [helpers.render_markdown],
                },
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.FULL_WIDTH,
                table_class=tables.JobResultTable,
                table_title="Job Results",
                table_filter="job_model",
                exclude_columns=["name", "job_model"],
            ),
            jobs_ui.JobObjectFieldsPanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                label="Properties",
                fields=[
                    "console_log_default",
                    "supports_dryrun",
                    "dryrun_default",
                    "read_only",
                    "hidden",
                    "has_sensitive_variables",
                    "is_singleton",
                    "soft_time_limit",
                    "time_limit",
                    "job_queues",
                    "default_job_queue",
                ],
            ),
        ],
        extra_buttons=[
            jobs_ui.JobRunScheduleButton(
                weight=100,
                link_name="extras:job_run",
                label="Run/Schedule",
                icon="mdi-play",
                color=ButtonActionColorChoices.RUN,
                required_permissions=["extras.run_job"],
            ),
        ],
    )

    def _skips_run_job_permission(self):
        """Return whether this request requires its button's permissions instead of `extras.run_job`.

        The button in the request must set `skip_run_job_permission`, and its `class_path` must match the Job
        in the URL. Otherwise, a request could send that button's ID to run a Job that requires `extras.run_job`.
        Only an authenticated user who runs the Job immediately is exempt. Scheduling requires `extras.run_job`
        because the `ScheduledJob` still exists after the request ends. Anonymous users are never exempt,
        because a button that requires no permissions would let them run the Job.
        """
        if not self.request.user.is_authenticated:
            return False
        if self.action not in ("run", "run_by_class_path"):
            return False
        schedule_type = self.request.POST.get("_schedule_type", JobExecutionType.TYPE_IMMEDIATELY)
        if schedule_type != JobExecutionType.TYPE_IMMEDIATELY:
            return False
        button = registry["job_modal_buttons"].get(self.request.POST.get("job_modal_button", ""))
        if not getattr(button, "skip_run_job_permission", False):
            return False
        class_path = self.kwargs.get("class_path")
        return class_path is not None and button.class_path == class_path

    def get_required_permission(self):
        permissions = super().get_required_permission()
        if not self._skips_run_job_permission():
            return permissions
        button = registry["job_modal_buttons"][self.request.POST["job_modal_button"]]
        return [
            permission for permission in permissions if permission != "extras.run_job"
        ] + button.get_required_permissions(self.request)

    def get_queryset(self):
        if self._skips_run_job_permission():
            # `super()` restricts by `extras.run_job`, which this Job does not need.
            return self.queryset.all()
        return super().get_queryset()

    def get_object(self):
        obj = super().get_object()
        # Edits always reload to pick up the latest Job code. The detail view reloads only when this process has
        # not imported the Job yet, since JOBS_ROOT and Git repository Jobs are not loaded at startup.
        if self.action == "update" or (self.action == "retrieve" and obj.installed and obj.job_class is None):
            get_job(obj.class_path, reload=True)
        return obj

    def alter_queryset(self, request):
        queryset = super().alter_queryset(request)
        # Default to hiding "hidden" and non-installed jobs
        filter_params = self.get_filter_params(request)
        if "hidden" not in filter_params:
            queryset = queryset.filter(hidden=False)
        if "installed" not in filter_params:
            queryset = queryset.filter(installed=True)
        return queryset

    def create(self, request, *args, **kwargs):
        """Job records are system-managed and can't be created from the UI."""
        raise Http404

    def get_extra_context(self, request, instance=None):
        context = super().get_extra_context(request, instance)

        if self.action == "list":
            # Determine user's preferred display
            if self.request.GET.get("display") in ["list", "tiles"]:
                display = self.request.GET.get("display")
                if self.request.user.is_authenticated:
                    self.request.user.set_config("extras.job.display", display, commit=True)
            elif self.request.user.is_authenticated:
                display = self.request.user.get_config("extras.job.display", "list")
            else:
                display = "list"
            context.update(
                {
                    "table_inc_template": "extras/inc/job_tiles.html"
                    if display == "tiles"
                    else "extras/inc/job_table.html",
                    "display": display,
                }
            )

        return context

    def _get_job_model_or_404(self, class_path=None, pk=None):
        """Helper function for job run actions."""
        queryset = self.get_queryset()
        if class_path:
            try:
                job_model = queryset.get_for_class_path(class_path)
            except JobModel.DoesNotExist as err:
                raise Http404 from err
        else:
            job_model = get_object_or_404(queryset, pk=pk)

        return job_model

    def _handle_approval_workflow_response(self, request, scheduled_job, return_url):
        """Handle response for jobs requiring approval workflow."""
        approval_url = reverse("extras:scheduledjob_approvalworkflow", args=[scheduled_job.pk])
        htmx_trigger = request.headers.get("HX-Trigger", None)
        if request.headers.get("HX-Request", False) and htmx_trigger == "job-form-modal":
            messages.success(
                request,
                format_html(
                    "Job '{}' successfully submitted for approval. <a href=\"{}\">View Approval Request</a>",
                    scheduled_job.name,
                    approval_url,
                ),
            )
            response = render(request, "extras/htmx/job_modal_close.html")
            patch_vary_headers(response, ["HX-Request"])
            return response
        messages.success(request, f"Job '{scheduled_job.name}' successfully submitted for approval")
        return redirect(return_url or approval_url)

    def _handle_scheduled_job_response(self, request, scheduled_job, return_url):
        """Handle response for successfully scheduled jobs."""
        htmx_trigger = request.headers.get("HX-Trigger", None)
        if request.headers.get("HX-Request", False) and htmx_trigger == "job-form-modal":
            messages.success(
                request,
                format_html(
                    "Job '{}' successfully scheduled. <a href=\"{}\">View Scheduled Job</a>",
                    scheduled_job.name,
                    scheduled_job.get_absolute_url(),
                ),
            )
            response = render(request, "extras/htmx/job_modal_close.html")
            patch_vary_headers(response, ["HX-Request"])
            return response
        messages.success(request, f"Job '{scheduled_job.name}' successfully scheduled")
        return redirect(return_url or "extras:scheduledjob_list")

    def _handle_immediate_execution(
        self,
        request,
        job_model,
        job_class,
        job_form,
        profile,
        ignore_singleton_lock,
        job_queue,
        console_log,
        return_url,
    ):
        """Handle immediate job execution."""
        job_kwargs = job_class.prepare_job_kwargs(job_form.cleaned_data)
        job_result = JobResult.enqueue_job(
            job_model,
            request.user,
            profile=profile,
            ignore_singleton_lock=ignore_singleton_lock,
            job_queue=job_queue,
            console_log=console_log,
            job_kwargs=job_class.serialize_data(job_kwargs),
        )
        # The modal's own form submit identifies itself by id; a single-click action that runs the Job
        # without ever showing the form says so in its hx-vals instead, and wants the same modal back.
        htmx_trigger = request.headers.get("HX-Trigger", None)
        wants_modal = htmx_trigger == "job-form-modal" or request.POST.get("job_form_modal")
        if self.request.headers.get("HX-Request", False) and wants_modal:
            job_modal_button_registry_id = request.POST.get("job_modal_button", "")
            job_result_key = request.POST.get("job_result_key", None)
            refresh_on_close_if_done = request.POST.get("refresh_on_close_if_done", "false")
            context = {
                "result": job_result,
                "title": job_model.name,
                "detail_value": "",
                "job_is_pending": True,
                "job_modal_button": job_modal_button_registry_id,
                "job_result_key": job_result_key,
                "refresh_on_close_if_done": refresh_on_close_if_done,
            }
            response = render(request, "extras/jobresult_modal.html", context)
            patch_vary_headers(response, ["HX-Request"])
            return response

        if return_url:
            messages.info(
                request,
                format_html(
                    'Job enqueued. <a href="{}">Click here for the results.</a>',
                    job_result.get_absolute_url(),
                ),
            )
            return redirect(return_url)
        return redirect("extras:jobresult", pk=job_result.pk)

    def _get_template_name(self, job_class, htmx_modal):
        """Determine the appropriate template to use for the job form."""
        template_name = "extras/job.html"
        if htmx_modal:
            template_name = "extras/htmx/job_form_modal.html"
            if hasattr(job_class, "htmx_template_name"):
                try:
                    get_template(job_class.htmx_template_name)
                    template_name = job_class.htmx_template_name
                except TemplateDoesNotExist as err:
                    messages.error(
                        self.request,
                        f'Unable to render requested custom HTMX job template "{job_class.htmx_template_name}": {err}',
                    )
        elif job_class is not None and job_class.template_name:
            try:
                get_template(job_class.template_name)
                template_name = job_class.template_name
            except TemplateDoesNotExist as err:
                messages.error(
                    self.request, f'Unable to render requested custom job template "{job_class.template_name}": {err}'
                )
        return template_name

    def _resolve_enable_scheduling(self, request, job_model):
        """Determine whether the job modal should render the scheduling form.

        The setting is sourced exclusively from the server-side `_JobModalButton` component, looked up from
        the registry using the `button_id` carried in the request. The request payload's `enable_scheduling`
        value is never trusted: an unregistered (or missing) `button_id` resolves to `False`. Scheduling is
        always disabled for jobs flagged with sensitive variables, regardless of the component setting.
        """
        if job_model.has_sensitive_variables:
            return False
        button_id = request.POST.get("job_modal_button", "")
        job_modal_button = registry["job_modal_buttons"].get(button_id) if button_id else None
        if job_modal_button is None:
            return False
        return bool(job_modal_button.enable_scheduling)

    def _resolve_fixed_fields(self, request):
        """The Job fields this modal's button says the launching context decides.

        Read from the registered `_JobModalButton`, never from the request, for the same reason scheduling
        is: what the payload claims about itself is not authority for what the form permits.
        """
        button_id = request.POST.get("job_modal_button", "")
        job_modal_button = registry["job_modal_buttons"].get(button_id) if button_id else None
        return getattr(job_modal_button, "fixed_fields", ())

    def _resolve_run_button_label(self, request):
        """The text for the button that submits the Job form, derived on the server when the button is registered."""
        button_id = request.POST.get("job_modal_button", "")
        job_modal_button = registry["job_modal_buttons"].get(button_id) if button_id else None
        if job_modal_button is None:
            return request.POST.get("run_button_label", "Run Job Now")
        return job_modal_button.get_run_button_label(request)

    def _resolve_modal_warning(self, request):
        """The warning text that the registered button supplies for the object the modal acts on."""
        button_id = request.POST.get("job_modal_button", "")
        job_modal_button = registry["job_modal_buttons"].get(button_id) if button_id else None
        get_modal_warning = getattr(job_modal_button, "get_modal_warning", None)
        return get_modal_warning(request) if get_modal_warning else ""

    def _resolve_declared_fields(self, request, key):
        """The Job fields the request names under `key`, narrowed to those its registered button declares."""
        button_id = request.POST.get("job_modal_button", "")
        job_modal_button = registry["job_modal_buttons"].get(button_id) if button_id else None
        declared = {
            *getattr(job_modal_button, "hidden_fields", ()),
            *getattr(job_modal_button, "fixed_fields", ()),
        }
        return [name for name in request.POST.getlist(key) if name in declared]

    def _render_response(self, request, job_model, job_class, job_form, job_execution_form, schedule_form):
        """Helper function to render the appropriate response, including handling HTMX modals."""
        htmx_request = self.request.headers.get("HX-Request", False)
        advanced_fields = ()

        if htmx_request:
            job_modal_button_registry_id = request.POST.get("job_modal_button", "")
            title = job_model.name
            run_button_label = self._resolve_run_button_label(request)
            modal_warning = self._resolve_modal_warning(request)
            can_run_job = request.user.has_perm("extras.run_job") or self._skips_run_job_permission()
            job_result_key = request.POST.get("job_result_key")
            refresh_on_close_if_done = request.POST.get("refresh_on_close_if_done", "false")
            advanced_field_names = request.POST.getlist("advanced_fields")
            hidden_field_names = self._resolve_declared_fields(request, "hidden_fields")
            omitted_field_names = self._resolve_declared_fields(request, "omitted_fields")
            advanced_field_names = [
                name
                for name in advanced_field_names
                if name not in hidden_field_names and name not in omitted_field_names
            ]
            advanced_fields = [job_form[name] for name in advanced_field_names if name in job_form.fields]
            enable_scheduling = self._resolve_enable_scheduling(request, job_model)
            template_name = self._get_template_name(job_class=job_class, htmx_modal=True)
            hx_vals_dict = {
                "job_modal_button": job_modal_button_registry_id,
                "job_form_modal": True,
                "job_result_key": job_result_key,
                "refresh_on_close_if_done": refresh_on_close_if_done,
                "advanced_fields": advanced_field_names,
                "hidden_fields": hidden_field_names,
                "omitted_fields": omitted_field_names,
            }
            if not registry["job_modal_buttons"].get(job_modal_button_registry_id):
                # The button is not in the registry, so the next request cannot look up the label there.
                # Store the label in hx-vals so that the re-rendered form sends it again.
                hx_vals_dict["run_button_label"] = run_button_label
            # When scheduling is disabled, force immediate execution by injecting _schedule_type into hx-vals.
            # When scheduling is enabled, omit it so that the form's <select> value is submitted unchanged
            # (hx-vals would override the form field with the same name if present).
            if not enable_scheduling:
                hx_vals_dict["_schedule_type"] = JobExecutionType.TYPE_IMMEDIATELY
            # Dropped from the form rather than hidden in it: `render_form` emits `form.hidden_fields`
            # whatever their widget, which would submit a second copy of a value hx-vals already carries.
            for field_name in hidden_field_names:
                if field_name in job_form.fields:
                    if field_name in request.POST:
                        hx_vals_dict[field_name] = request.POST[field_name]
                    del job_form.fields[field_name]
            # Remove each omitted field from the form and its value from hx-vals, so that the next submit
            # does not send an input that the Job ignores.
            for field_name in omitted_field_names:
                job_form.fields.pop(field_name, None)
                hx_vals_dict.pop(field_name, None)
            # Fields the launching context decided are shown but not editable here. A disabled input
            # submits nothing, so each one's value rides in hx-vals the same way, and only fields the
            # trigger actually supplied are fixed -- otherwise a modal opened without one would offer a
            # disabled, empty field that no one could fill in.
            for field_name in self._resolve_fixed_fields(request):
                if field_name in job_form.fields and request.POST.get(field_name):
                    job_form.fields[field_name].disabled = True
                    hx_vals_dict[field_name] = request.POST[field_name]
            response = render(
                request,
                template_name,
                {
                    "class_path": job_model.class_path,
                    "title": title,
                    "run_button_label": run_button_label,
                    "modal_warning": modal_warning,
                    "can_run_job": can_run_job,
                    "job_model": job_model,
                    "job_form": job_form,
                    "advanced_fields": advanced_fields,
                    "advanced_field_names": advanced_field_names,
                    "job_execution_form": job_execution_form,
                    "schedule_form": schedule_form,
                    "enable_scheduling": enable_scheduling,
                    "hx_vals": json.dumps(hx_vals_dict),
                },
            )
        else:
            template_name = self._get_template_name(job_class=job_class, htmx_modal=False)
            response = render(
                request,
                template_name,
                {
                    "job_model": job_model,
                    "job_form": job_form,
                    "job_execution_form": job_execution_form,
                    "schedule_form": schedule_form,
                },
            )
        patch_vary_headers(response, ["HX-Request"])
        return response

    def _job_run_get(self, request, class_path=None, pk=None):
        job_model = self._get_job_model_or_404(class_path=class_path, pk=pk)

        try:
            job_class = get_job(job_model.class_path, reload=True)
            if job_class is None:
                raise RuntimeError("Job code for this job is not currently installed or loadable")
            initial = normalize_querydict(request.GET, form_class=job_class.as_form_class())
            if "kwargs_from_job_result" in initial:
                job_result_pk = initial.pop("kwargs_from_job_result")
                try:
                    job_result = job_model.job_results.get(pk=job_result_pk)
                    # Allow explicitly specified arg values in request.GET to take precedence over the saved task_kwargs,
                    # for example "?kwargs_from_job_result=<UUID>&integervar=22"
                    explicit_initial = initial
                    initial = job_result.task_kwargs.copy()
                    task_queue = job_result.celery_kwargs.get("queue", None)
                    job_queue = None
                    if task_queue is not None:
                        try:
                            job_queue = JobQueue.objects.get(name=task_queue)
                        except JobQueue.DoesNotExist:
                            pass
                    initial["_job_queue"] = job_queue
                    initial["_profile"] = job_result.celery_kwargs.get("nautobot_job_profile", False)
                    initial["_ignore_singleton_lock"] = job_result.celery_kwargs.get(
                        "nautobot_job_ignore_singleton_lock", False
                    )
                    initial["_console_log"] = job_result.celery_kwargs.get("nautobot_job_console_log", False)
                    initial.update(explicit_initial)
                except JobResult.DoesNotExist:
                    messages.warning(
                        request,
                        f"JobResult {job_result_pk} not found, cannot use it to pre-populate inputs.",
                    )

            job_form = job_class.as_form(initial=initial)
            restrict_form_fields(job_form, request.user)
            job_execution_form = job_class.as_execution_form(initial=initial)

        except RuntimeError as err:
            messages.error(request, f"Unable to run or schedule '{job_model}': {err}")
            return redirect("extras:job_list")

        schedule_form = forms.JobScheduleForm(initial=initial)

        return self._render_response(request, job_model, job_class, job_form, job_execution_form, schedule_form)

    def _job_run_post(self, request, class_path=None, pk=None):
        job_model = self._get_job_model_or_404(class_path=class_path, pk=pk)

        job_class = get_job(job_model.class_path, reload=True)
        job_form = job_class.as_form(request.POST, request.FILES) if job_class is not None else None
        if job_form is not None:
            # Object variables only accept objects that the user may view
            restrict_form_fields(job_form, request.user, exclude=self._resolve_fixed_fields(request))
        job_form_is_valid = job_form is not None and job_form.is_valid()
        job_execution_form = job_class.as_execution_form(request.POST) if job_class is not None else None

        # HTMX modal: render the job form with pre-filled data instead of executing the job.
        if self.request.headers.get("HX-Request", False) and request.POST.get("render_job_form"):
            initial_form_data = normalize_querydict(request.POST, form_class=job_class.as_form_class())
            job_form = job_class.as_form(initial=initial_form_data)
            restrict_form_fields(job_form, request.user, exclude=self._resolve_fixed_fields(request))
            job_execution_form = job_class.as_execution_form(initial=initial_form_data)
            if self._resolve_enable_scheduling(request, job_model):
                schedule_form = forms.JobScheduleForm(initial=initial_form_data)
            else:
                schedule_form = None
            return self._render_response(request, job_model, job_class, job_form, job_execution_form, schedule_form)

        if job_execution_form is not None:
            job_execution_form_is_valid = job_execution_form.is_valid()
            job_queue = job_execution_form.cleaned_data.pop("_job_queue", None)
            if job_queue is None:
                job_queue = job_model.default_job_queue
            if job_queue.queue_type == JobQueueTypeChoices.TYPE_KUBERNETES and not get_kubernetes_job_manifest(
                job_queue.name
            ):
                job_execution_form.add_error(
                    "_job_queue", "Unable to retrieve a Kubernetes job manifest for this job queue."
                )
                job_execution_form_is_valid = False
        else:
            job_execution_form_is_valid = False

        schedule_form = forms.JobScheduleForm(request.POST)
        schedule_form_is_valid = schedule_form.is_valid()

        return_url = request.POST.get("_return_url")
        if return_url is not None and url_has_allowed_host_and_scheme(url=return_url, allowed_hosts=request.get_host()):
            return_url = iri_to_uri(return_url)
        else:
            return_url = None

        # Allow execution only if the job is runnable.
        if not job_model.installed or job_class is None:
            messages.error(request, "Unable to run or schedule job: Job is not presently installed.")
        elif not job_model.enabled:
            messages.error(request, "Unable to run or schedule job: Job is not enabled to be run.")
        elif (
            job_model.has_sensitive_variables
            and request.POST.get("_schedule_type") != JobExecutionType.TYPE_IMMEDIATELY
        ):
            messages.error(request, "Unable to schedule job: Job may have sensitive input variables.")
        elif job_form_is_valid and job_execution_form_is_valid and schedule_form_is_valid:
            if job_queue.queue_type == JobQueueTypeChoices.TYPE_CELERY and not get_worker_count(queue=job_queue):
                messages.warning(
                    request,
                    format_html(
                        "No celery workers found for queue {}, job may never run unless a worker is started.",
                        job_queue,
                    ),
                )

            dryrun = job_form.cleaned_data.get("dryrun", False)
            # Run the job. A new JobResult is created.
            profile = job_execution_form.cleaned_data.get("_profile")
            console_log = job_execution_form.cleaned_data.get("_console_log", False)
            ignore_singleton_lock = job_execution_form.cleaned_data.get("_ignore_singleton_lock", False)
            schedule_type = schedule_form.cleaned_data["_schedule_type"]

            try:
                with transaction.atomic():
                    scheduled_job = ScheduledJob.create_schedule(
                        job_model,
                        request.user,
                        name=schedule_form.cleaned_data.get("_schedule_name"),
                        start_time=schedule_form.cleaned_data.get("_schedule_start_time"),
                        interval=schedule_type,
                        crontab=schedule_form.cleaned_data.get("_recurrence_custom_time"),
                        job_queue=job_queue,
                        profile=profile,
                        console_log=console_log,
                        ignore_singleton_lock=ignore_singleton_lock,
                        job_kwargs=job_class.serialize_data(job_form.cleaned_data),
                    )
                    scheduled_job_has_approval_workflow = scheduled_job.has_approval_workflow_definition()
                    is_scheduled = schedule_type in JobExecutionType.SCHEDULE_CHOICES
                    if job_model.has_sensitive_variables and scheduled_job_has_approval_workflow:
                        messages.error(
                            request,
                            "Unable to run or schedule job: "
                            "This job is flagged as possibly having sensitive variables but also has an applicable approval workflow definition."
                            "Modify or remove the approval workflow definition or modify the job to set `has_sensitive_variables` to False.",
                        )
                        scheduled_job.delete()
                        del scheduled_job
                    else:
                        if dryrun and not is_scheduled:
                            # Enqueue job for immediate execution when dryrun and (no schedule, no has_sensitive_variables)
                            scheduled_job.delete()
                            del scheduled_job
                            return self._handle_immediate_execution(
                                request,
                                job_model,
                                job_class,
                                job_form,
                                profile,
                                ignore_singleton_lock,
                                job_queue,
                                console_log,
                                return_url,
                            )
                        # Step 1: Check if approval is required
                        if scheduled_job_has_approval_workflow:
                            return self._handle_approval_workflow_response(request, scheduled_job, return_url)

                        # Step 3: If approval is not required
                        if is_scheduled:
                            return self._handle_scheduled_job_response(request, scheduled_job, return_url)

                        # Step 4: Immediate execution (no schedule, no approval)
                        scheduled_job.delete()
                        del scheduled_job
                        return self._handle_immediate_execution(
                            request,
                            job_model,
                            job_class,
                            job_form,
                            profile,
                            ignore_singleton_lock,
                            job_queue,
                            console_log,
                            return_url,
                        )
            except ValidationError as e:
                messages.error(request, f"Unable to run or schedule job: {'; '.join(e.messages)}")

        if return_url:
            return redirect(return_url)
        return self._render_response(request, job_model, job_class, job_form, job_execution_form, schedule_form)

    @action(
        detail=True,
        methods=["get", "post"],
        url_path="run",
        url_name="run",
        custom_view_base_action="run",
    )
    def run(self, request, pk=None):
        """Run/schedule a Job by Job model PK."""
        if request.method == "POST":
            return self._job_run_post(request, pk=pk)
        return self._job_run_get(request, pk=pk)

    @action(
        detail=False,
        methods=["get", "post"],
        url_path=r"(?P<class_path>[^/]*\.[^/]+|[^/]+/[^/]+/[^/]+)/run",
        url_name="run_by_class_path",
        custom_view_base_action="run",
    )
    def run_by_class_path(self, request, class_path=None):
        """Run/schedule a Job by class_path (legacy route compatibility)."""
        if request.method == "POST":
            return self._job_run_post(request, class_path=class_path)
        return self._job_run_get(request, class_path=class_path)


class JobQueueUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.JobQueueBulkEditForm
    filterset_form_class = forms.JobQueueFilterForm
    queryset = JobQueue.objects.all()
    form_class = forms.JobQueueForm
    filterset_class = filters.JobQueueFilterSet
    serializer_class = serializers.JobQueueSerializer
    table_class = tables.JobQueueTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=[
                    "name",
                    "queue_type",
                    "description",
                    "tenant",
                ],
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.FULL_WIDTH,
                table_title="Assigned Jobs",
                table_class=tables.JobTable,
                table_filter="job_queues",
            ),
        )
    )


#
# Saved Views
#


class SavedViewUIViewSet(
    ObjectDetailViewMixin,
    ObjectChangeLogViewMixin,
    ObjectDestroyViewMixin,
    ObjectEditViewMixin,
    ObjectListViewMixin,
):
    queryset = SavedView.objects.all()
    form_class = forms.SavedViewForm
    filterset_class = filters.SavedViewFilterSet
    serializer_class = serializers.SavedViewSerializer
    table_class = tables.SavedViewTable
    action_buttons = ("export",)
    permission_classes = [
        IsAuthenticated,
    ]

    def alter_queryset(self, request):
        """
        Two scenarios we need to handle here:
        1. User can view all saved views with extras.view_savedview permission.
        2. User without the permission can only view shared savedviews and his/her own saved views.
        """
        queryset = super().alter_queryset(request)
        user = request.user
        if user.has_perms(["extras.view_savedview"]):
            saved_views = queryset.restrict(user, "view")
        else:
            shared_saved_views = queryset.filter(is_shared=True)
            user_owned_saved_views = queryset.filter(owner=user)
            saved_views = shared_saved_views | user_owned_saved_views
        return saved_views

    def get_queryset(self):
        """
        Get the list of items for this view.
        All users should be able to see saved views so we do not apply extra permissions.
        """
        return self.queryset.all()

    def check_permissions(self, request):
        """
        Override this method to not check any nautobot-specific object permissions and to only check if the user is authenticated.
        Since users with <app_label>.view_<model_name> permissions should be able to view saved views related to this model.
        And those permissions will be enforced in the related view.
        """
        for permission in self.get_permissions():
            if not permission.has_permission(request, self):
                self.permission_denied(
                    request, message=getattr(permission, "message", None), code=getattr(permission, "code", None)
                )

    def update(self, request, *args, **kwargs):
        """
        Enforce the same ownership rule as destroy() and update_saved_view_config().

        Also require `extras.change_savedview` to change whether this is the global default view, since that
        affects every user. Checked here rather than in perform_update() so that the edit form is not even
        rendered for a user who is not permitted to submit it.
        """
        sv = get_object_or_404(self.queryset.all(), pk=kwargs.get("pk"))
        can_modify_others = request.user.has_perms(["extras.change_savedview"])
        if sv.owner != request.user and not can_modify_others:
            messages.error(
                request, f"You do not have the required permission to modify this Saved View owned by {sv.owner}"
            )
            return redirect(self.get_return_url(request, obj=sv))
        # The edit form always submits the checkbox, so we parse the submitted value the same way
        # the form's BooleanField will, to prevent misreading "false" as enable.
        # This ensures the owner of the Saved View can change other fields despite lacking permission to set the global default.
        requested_global_default = CheckboxInput().value_from_datadict(request.POST, {}, "is_global_default")
        if (
            request.method == "POST"
            and bool(requested_global_default) != sv.is_global_default
            and not can_modify_others
        ):
            messages.error(request, "You do not have the required permission to change the global default Saved View.")
            return redirect(self.get_return_url(request, obj=sv))
        return super().update(request, *args, **kwargs)

    def extra_message_context(self, obj):
        """
        Context variables for this extra message.
        """
        return {"new_global_default_view": obj}

    def extra_message(self, **kwargs):
        new_global_default_view = kwargs.get("new_global_default_view")
        view_name = new_global_default_view.view
        message = ""
        if new_global_default_view.is_global_default:
            message = format_html(
                '<br>The global default saved view for "{}" is set to <a href="{}">{}</a>',
                view_name,
                new_global_default_view.get_absolute_url(),
                new_global_default_view.name,
            )
        return message

    def list(self, request, *args, **kwargs):
        if not request.user.has_perms(["extras.view_savedview"]):
            return self.handle_no_permission()
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        """
        The detail view for a saved view should the related ObjectListView with saved configurations applied
        """
        instance = self.get_object()
        list_view_url = reverse(instance.view) + f"?saved_view={instance.pk}"
        return redirect(list_view_url)

    @action(detail=True, name="Set Default", methods=["get"], url_path="set-default", url_name="set_default")
    def set_default(self, request, *args, **kwargs):
        """
        Set current saved view as the the request.user default view. Overriding the global default view if there is one.
        """
        user = request.user
        sv = get_object_or_404(self.queryset.all(), pk=kwargs.get("pk", None))
        UserSavedViewAssociation.objects.filter(user=user, view_name=sv.view).delete()
        UserSavedViewAssociation.objects.create(user=user, saved_view=sv, view_name=sv.view)
        list_view_url = sv.get_absolute_url()
        messages.success(
            request, f"Successfully set current view '{sv.name}' as the default '{sv.view}' view for user {user}"
        )
        return redirect(list_view_url)

    @action(detail=True, name="Update Config", methods=["get"], url_path="update-config", url_name="update_config")
    def update_saved_view_config(self, request, *args, **kwargs):
        """
        Extract filter_params, pagination and sort_order from request.GET and apply it to the SavedView specified
        """
        sv = get_object_or_404(self.queryset.all(), pk=kwargs.get("pk", None))
        if sv.owner == request.user or request.user.has_perms(["extras.change_savedview"]):
            pass
        else:
            messages.error(
                request, f"You do not have the required permission to modify this Saved View owned by {sv.owner}"
            )
            return redirect(self.get_return_url(request, obj=sv))
        table_changes_pending = request.GET.get("table_changes_pending", False)
        all_filters_removed = request.GET.get("all_filters_removed", False)
        pagination_count = request.GET.get("per_page", None)
        if pagination_count is not None:
            sv.config["pagination_count"] = int(pagination_count)
        sort_order = request.GET.getlist("sort", [])
        if sort_order:
            sv.config["sort_order"] = sort_order

        model = get_model_for_view_name(sv.view)
        filterset_class = get_filterset_for_model(model)
        filterset = filterset_class()
        filter_params = {}
        for key in request.GET:
            if key in self.non_filter_params:
                continue
            try:
                if is_single_choice_field(filterset, key):
                    filter_params[key] = request.GET.getlist(key)[0]
            except FilterSetFieldNotFound:
                continue
            try:
                if not is_single_choice_field(filterset, key):
                    filter_params[key] = request.GET.getlist(key)
            except FilterSetFieldNotFound:
                continue

        if filter_params:
            sv.config["filter_params"] = filter_params
        elif all_filters_removed:
            sv.config["filter_params"] = {}

        if table_changes_pending:
            table_class = get_table_class_string_from_view_name(sv.view)
            if table_class:
                if sv.config.get("table_config", None) is None:
                    sv.config["table_config"] = {}
                sv.config["table_config"][f"{table_class}"] = request.user.get_config(f"tables.{table_class}")

        sv.validated_save()
        list_view_url = sv.get_absolute_url()
        messages.success(request, f"Successfully updated current view {sv.name}")
        return redirect(list_view_url)

    def create(self, request, *args, **kwargs):
        """
        This method will extract filter_params, pagination and sort_order from request.GET
        and the name of the new SavedView from request.POST to create a new SavedView.
        """
        name = request.POST.get("name")
        view_name = request.POST.get("view")
        is_shared = request.POST.get("is_shared", False)
        if is_shared:
            is_shared = True
        params = request.POST.get("params", "")
        param_dict = fixup_filterset_query_params(parse_qs(params), view_name, self.non_filter_params)

        single_value_params = ["saved_view", "table_changes_pending", "all_filters_removed", "per_page"]
        for key in param_dict.keys():
            if key in single_value_params:
                param_dict[key] = param_dict[key][0]

        derived_view_pk = param_dict.get("saved_view", None)
        derived_instance = None
        if derived_view_pk:
            derived_instance = self.get_queryset().get(pk=derived_view_pk)
        try:
            reverse(view_name)
        except NoReverseMatch:
            messages.error(request, f"Invalid view name {view_name} specified.")
            if derived_view_pk:
                return redirect(self.get_return_url(request, obj=derived_instance))
            else:
                return redirect(self.get_return_url(request))
        table_changes_pending = param_dict.get("table_changes_pending", False)
        all_filters_removed = param_dict.get("all_filters_removed", False)
        try:
            sv = SavedView.objects.create(name=name, owner=request.user, view=view_name, is_shared=is_shared)
        except IntegrityError:
            messages.error(request, f"You already have a Saved View named '{name}' for this view '{view_name}'")
            if derived_view_pk:
                return redirect(self.get_return_url(request, obj=derived_instance))
            else:
                return redirect(reverse(view_name))
        pagination_count = param_dict.get("per_page", None)
        if not pagination_count:
            derived_count = None
            if derived_instance and isinstance(derived_instance.config, dict):
                derived_count = coerce_paginate_count(derived_instance.config.get("pagination_count", None))
            pagination_count = derived_count or get_settings_or_config(
                "PAGINATE_COUNT", fallback=PAGINATE_COUNT_DEFAULT
            )
        sv.config["pagination_count"] = int(pagination_count)
        sort_order = param_dict.get("sort", [])
        if not sort_order:
            if derived_instance:
                sort_order = derived_instance.config.get("sort_order", [])
        sv.config["sort_order"] = sort_order

        sv.config["filter_params"] = {}
        for key in param_dict:
            if key in [*self.non_filter_params, "view"]:
                continue
            sv.config["filter_params"][key] = param_dict.get(key)
        if not sv.config["filter_params"]:
            if derived_instance and all_filters_removed:
                sv.config["filter_params"] = {}
            elif derived_instance:
                sv.config["filter_params"] = derived_instance.config["filter_params"]

        table_class = get_table_class_string_from_view_name(view_name)
        sv.config["table_config"] = {}
        if table_class:
            if table_changes_pending or derived_instance is None:
                sv.config["table_config"][f"{table_class}"] = request.user.get_config(f"tables.{table_class}")
            elif derived_instance.config.get("table_config") and derived_instance.config["table_config"].get(
                f"{table_class}"
            ):
                sv.config["table_config"][f"{table_class}"] = derived_instance.config["table_config"][f"{table_class}"]
        try:
            sv.validated_save()
            list_view_url = sv.get_absolute_url()
            message = f"Successfully created new Saved View '{sv.name}'."
            messages.success(request, message)
            return redirect(list_view_url)
        except ValidationError as e:
            messages.error(request, e)
            return redirect(self.get_return_url(request))

    def destroy(self, request, *args, **kwargs):
        """
        request.GET: render the ObjectDeleteConfirmationForm which is passed to NautobotHTMLRenderer as Response.
        request.POST: call perform_destroy() which validates the form and perform the action of delete.
        Override to add more variables to Response
        """
        sv = get_object_or_404(self.queryset.all(), pk=kwargs.get("pk", None))
        if sv.owner == request.user or request.user.has_perms(["extras.delete_savedview"]):
            pass
        else:
            messages.error(
                request, f"You do not have the required permission to delete this Saved View owned by {sv.owner}"
            )
            return redirect(self.get_return_url(request, obj=sv))
        return super().destroy(request, *args, **kwargs)


class ScheduledJobUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkDestroyViewMixin,
):
    queryset = ScheduledJob.objects.all()
    filterset_class = filters.ScheduledJobFilterSet
    filterset_form_class = forms.ScheduledJobFilterForm
    serializer_class = serializers.ScheduledJobSerializer
    table_class = tables.ScheduledJobTable
    action_buttons = ()
    extra_detail_view_action_buttons = [
        object_detail.ExtraDetailViewActionButton(
            action="assume_ownership",
            label="Assume Ownership",
            icon="mdi-account-arrow-right",
            link_name="extras:scheduledjob_assume_ownership",
            template_path="components/button/post_extradetailviewactionbutton.html",
            # Hide the button when the requester is already the owner, lacks change perms,
            # or doesn't have run permission on the specific Job that this schedule runs.
            permission_check=lambda user, obj: (
                obj.user_id != user.id
                and can_change(user, obj)
                and obj.job_model is not None
                and JobModel.objects.restrict(user, "run").filter(pk=obj.job_model_id).exists()
            ),
            weight=100,
        )
    ]

    @staticmethod
    def render_state(value):
        badges = {
            ScheduledJobStateChoices.DENIED: ("bg-danger", "Approval Denied"),
            ScheduledJobStateChoices.CANCELED: ("bg-danger", "Approval Canceled"),
            ScheduledJobStateChoices.PENDING: ("bg-warning border", "Pending Approval"),
            ScheduledJobStateChoices.ACTIVE: ("bg-info", "Active"),
            ScheduledJobStateChoices.COMPLETED: ("bg-success", "Completed"),
            ScheduledJobStateChoices.ERRORED: ("bg-danger", "Errored"),
        }
        if value in badges:
            css_class, label = badges[value]
            return format_html('<span class="badge {}">{}</span>', css_class, label)
        return format_html('<span class="badge bg-body-secondary border">{}</span>', bettertitle(value))

    class ScheduledJobFieldsPanel(object_detail.ObjectFieldsPanel):
        """Object fields panel that renders the scheduled-job-specific fields with their custom formatting."""

        @staticmethod
        def _render_datetime(value, obj_tz, default_tz):
            obj_local = date_format(value.astimezone(obj_tz), "SHORT_DATETIME_FORMAT")
            if obj_tz == default_tz:
                return format_html("{}", obj_local)
            default_local = date_format(value.astimezone(default_tz), "SHORT_DATETIME_FORMAT")
            return format_html("{} {}<br>{} {}", obj_local, obj_tz, default_local, default_tz)

        def render_value(self, key, value, context):
            if key == "task":
                return format_html("<code>{}</code>", value)
            obj = get_obj_from_context(context)
            if key == "interval":
                if value == JobExecutionType.TYPE_CUSTOM and obj.crontab:
                    return format_html("{} ({})", value, obj.crontab)
                return value
            if key in ("start_time", "last_run_at"):
                if not value:
                    return helpers.HTML_NONE
                return self._render_datetime(value, obj.time_zone, context["default_time_zone"])
            return super().render_value(key, value, context)

    class UserInputsPanel(object_detail.KeyValueTablePanel):
        def should_render(self, context):
            return bool(context.get("job_class_found"))

        def get_data(self, context):
            obj = get_obj_from_context(context)
            labels = context.get("labels", {})
            return {labels.get(key, key): value for key, value in obj.kwargs.items()}

        def render_value(self, key, value, context):
            if value is None:
                return helpers.HTML_NONE
            return format_html("<code>{}</code>", value)

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            ScheduledJobFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=("name", "description", "task", "job_model", "user", "approval_required", "decision_date"),
                key_transforms={"decision_date": "Decision Date", "user": "Requester"},
            ),
            ScheduledJobFieldsPanel(
                label="Scheduling",
                weight=200,
                section=SectionChoices.LEFT_HALF,
                fields=(
                    "enabled",
                    "state",
                    "job_queue",
                    "interval",
                    "one_off",
                    "start_time",
                    "last_run_at",
                    "total_run_count",
                ),
                value_transforms={"state": [render_state]},
            ),
            UserInputsPanel(
                label="User Inputs",
                weight=100,
                section=SectionChoices.RIGHT_HALF,
            ),
            object_detail.ObjectTextPanel(
                weight=200,
                label="Celery Keyword Arguments",
                section=SectionChoices.RIGHT_HALF,
                object_field="celery_kwargs",
                render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
            ),
        )
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)

        if self.action != "retrieve" and not instance:
            return context

        # Add job class labels
        job_class = get_job(instance.task, reload=True)
        labels = {}
        if job_class is not None:
            for name, var in job_class._get_vars().items():
                field = var.as_field()
                labels[name] = field.label or pretty_name(name)
        context.update(
            {
                "labels": labels,
                "job_class_found": (job_class is not None),
                "default_time_zone": get_current_timezone(),
            }
        )

        # Add approval workflow table
        approval_workflows = instance.associated_approval_workflows.all()
        approval_workflows_count = approval_workflows.count()
        approval_workflow_table = tables.ApprovalWorkflowTable(
            data=approval_workflows,
            user=request.user,
            exclude=["object_under_review", "object_under_review_content_type"],
        )

        RequestConfig(
            request, paginate={"paginator_class": EnhancedPaginator, "per_page": get_paginate_count(request)}
        ).configure(approval_workflow_table)

        context.update(
            {
                "approval_workflows_count": approval_workflows_count,
                "approval_workflow_table": approval_workflow_table,
            }
        )

        return context

    @action(
        detail=True,
        methods=["post"],
        url_path="assume-ownership",
        url_name="assume_ownership",
        custom_view_base_action="change",
        custom_view_additional_permissions=["extras.run_job"],
    )
    def assume_ownership(self, request, pk=None):
        """Reassign this scheduled job's owner to the requesting user and re-enable it."""
        obj = self.get_object()
        if obj.user_id == request.user.id:
            messages.info(request, f"You already own scheduled job '{obj.name}'.")
            return redirect(obj.get_absolute_url())
        # Defensively confirm the requester can run this specific Job — the UI hides the
        # button in this case but a direct POST could still reach here.
        if (
            obj.job_model is None
            or not JobModel.objects.restrict(request.user, "run").filter(pk=obj.job_model_id).exists()
        ):
            messages.error(request, f"You do not have permission to run the job '{obj.job_model}'.")
            return redirect(obj.get_absolute_url())

        obj.user = request.user
        if obj.state == ScheduledJobStateChoices.ERRORED:
            obj.enabled = True
            obj.state = ScheduledJobStateChoices.ACTIVE
        obj.validated_save()
        messages.success(request, f"You are now the owner of scheduled job '{obj.name}'.")
        return redirect(obj.get_absolute_url())


#
# Conditions
#


def _addressable_fields_for(data):
    """The fields every object type named in `data` carries, for the conditions editor.

    A content type that no longer resolves is skipped and a model with no serializer yields nothing,
    because the row still has to render: an empty field select is recoverable, a swap that failed is not.
    """
    chosen = [value for value in data.getlist("content_types") if value.isdigit()]
    models = [content_type.model_class() for content_type in ContentType.objects.filter(pk__in=chosen)]
    try:
        return addressable_fields(*[model for model in models if model is not None])
    except SerializerNotFound:
        return []


class HtmxOnlyMixin:
    """Refuse a request the editor did not make.

    Both views below answer with a fragment of a page, which is meaningless on its own, so neither is
    an address to visit. HTMX sets `HX-Request` on everything it sends, `htmx.ajax` included, and the
    four views in `nautobot.core.views` that serve fragments turn away what lacks it in the same words.
    """

    def dispatch(self, request, *args, **kwargs):
        if not request.headers.get("HX-Request", False):
            return HttpResponseBadRequest("Endpoint in question supports only HTMX-made requests.")
        return super().dispatch(request, *args, **kwargs)


class ConditionRowView(LoginRequiredMixin, HtmxOnlyMixin, View):
    """One row of the conditions editor, rendered for the state the request carries.

    The editor asks for a row again whenever a choice decides what the rest of it should be: the
    condition type, the field it names, and the operator it compares with. The row's own inputs come
    back with the request, so the answer is built from the choices made so far rather than from
    anything stored.
    """

    def get(self, request):
        given = request.GET.get("index") or "0"
        index = int(given) if given.isdigit() else 0
        form = ConditionRowForm(
            request.GET,
            index=index,
            addressable=_addressable_fields_for(request.GET),
            triggered_by=request.headers.get("HX-Trigger-Name"),
        )
        return render(request, "extras/inc/conditions_row.html", {"form": form})


class ConditionRowsView(LoginRequiredMixin, HtmxOnlyMixin, View):
    """Every row of the conditions editor, drawn from the JSON the `conditions` field holds.

    The rows are a view of that field rather than a second copy of it, so they are rebuilt from it: when
    the page loads, when the JSON tab has been edited by hand, and when the watched object types change
    and with them the fields a condition may name.
    """

    def post(self, request):
        stored_rows, unreadable = self._rows_from_json(request.POST.get("conditions"))
        addressable = _addressable_fields_for(request.POST)
        # In the query string, because the body is the editor's own inputs. Only once a save was refused.
        refused = errors_by_row_and_control(stored_rows, addressable) if request.GET.get("validate") else {}
        # A form with nothing on it still offers one row, the way the other repeating forms here do.
        # That row stands for nothing stored, so it is added for rendering and never validated.
        return render(
            request,
            "extras/inc/conditions_rows.html",
            {
                "condition_rows": [
                    ConditionRowForm(index=index, addressable=addressable, row=row, errors=refused.get(index))
                    for index, row in enumerate(stored_rows or [None])
                ],
                "condition_rows_unreadable": unreadable,
            },
        )

    @staticmethod
    def _rows_from_json(conditions):
        """The stored rows, and why the field could not be read as rows at all when it could not.

        This is the coarsest of the three ways this feature reports a fault, above `row_errors`,
        which blames a row, and `errors_by_row_and_control`, which blames a control. Here there are no
        rows to blame, so the editor shows the one message in place of the rows.
        """
        try:
            stored_rows = json.loads(conditions or "[]")
        except json.JSONDecodeError as error:
            return [], f"The JSON tab does not parse: {error}."
        if not isinstance(stored_rows, list):
            return [], "The JSON tab holds something that is not a list of conditions."
        if not all(isinstance(row, dict) for row in stored_rows):
            return [], "The JSON tab holds a list, but something in it is not a condition."
        return stored_rows, None


class ConditionsViewMixin:
    """The conditions card on the edit form, and the conditions panel on the detail view."""

    main_card_excluded_fields = ["conditions"]

    def get_extra_context(self, request, instance=None):
        context = super().get_extra_context(request, instance)
        if self.action in ("create", "update"):
            context["main_card_excluded_fields"] = self.main_card_excluded_fields
        return context

    @staticmethod
    def conditions_panel(weight=200, section=SectionChoices.RIGHT_HALF):
        """The Conditions panel, for a detail view's `panels`."""
        return object_detail.ObjectTextPanel(
            label="Conditions",
            section=section,
            weight=weight,
            object_field="conditions",
            render_as=object_detail.BaseTextPanel.RenderOptions.JSON,
        )


#
# Job hooks
#


class JobHookUIViewSet(ConditionsViewMixin, NautobotUIViewSet):
    bulk_update_form_class = forms.JobHookBulkEditForm
    filterset_class = filters.JobHookFilterSet
    filterset_form_class = forms.JobHookFilterForm
    form_class = forms.JobHookForm
    serializer_class = serializers.JobHookSerializer
    table_class = tables.JobHookTable
    queryset = JobHook.objects.all()

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                exclude_fields=("conditions",),
            ),
            ConditionsViewMixin.conditions_panel(weight=100),
        )
    )


#
# JobResult
#


def file_proxy_download_url(file_proxy):
    """
    Build the download URL for a single FileProxy, respecting the configured job-files storage backend.

    Returns an empty string if the FileProxy has no underlying file.
    """
    if not file_proxy or not file_proxy.file:
        return ""
    # Pick URL depending on storage backend
    if settings.STORAGES["nautobotjobfiles"]["BACKEND"] == "db_file_storage.storage.DatabaseFileStorage":
        return f"{reverse('db_file_storage.download_file')}?name={file_proxy.file}"
    return file_proxy.file.url


def render_jobresult_files(files_manager):
    """
    Render job result files as an HTML <ul> list with download links.

    Args:
        files_manager (RelatedManager): JobResult.files manager.

    Returns:
        str: Safe HTML string containing <ul> with file links,
             or an empty string if no files exist.
    """
    if not files_manager or not files_manager.exists():
        return ""

    links = []
    for file_proxy in files_manager.all():
        href = file_proxy_download_url(file_proxy)
        if not href:
            continue

        links.append(
            format_html(
                '<li><a href="{}" download="{}">{}</a></li>',
                href,
                file_proxy.name,
                file_proxy.name,
            )
        )

    return format_html("<ul>{}</ul>", format_html_join("", "{}", ((link,) for link in links)))


class JobResultSummaryPanel(object_detail.ObjectFieldsPanel):
    def render_value(self, key, value, context):
        """Render a placeholder for certain fields if the job hasn't yet completed."""
        if key in ["duration", "result"]:
            obj = get_obj_from_context(context, self.context_object_key)
            if obj.status not in JobResultStatusChoices.READY_STATES:
                return format_html('<div class="spinner-border"><span class="visually-hidden">Loading...</span></div>')
        if key == "result" and value is None:
            return helpers.placeholder(value)  # instead of an explicitly rendered `null`
        return super().render_value(key, value, context)


class JobRunButton(JobResultButton):
    label = "Run"  # placeholder; real label comes from get_extra_context
    required_permissions = ["extras.run_job"]
    template_path = "extras/inc/jobresult_jobrunbutton.html"

    def get_link(self, context):
        obj = get_obj_from_context(context)
        if not obj.job_model:
            return None
        url = reverse("extras:job_run", kwargs={"pk": obj.job_model.pk})
        if obj.task_kwargs:
            url += f"?kwargs_from_job_result={obj.pk}"
        return url

    def get_extra_context(self, context):
        rerun = bool(get_obj_from_context(context).task_kwargs)
        return {
            **super().get_extra_context(context),
            "label": "Re-Run" if rerun else "Run",
            "color": ButtonActionColorChoices.RERUN if rerun else ButtonActionColorChoices.RUN,
            "icon": "mdi-repeat" if rerun else "mdi-play",
        }


class JobResultJobConsoleEntriesTab(object_detail.DistinctViewTab):
    def should_render(self, context):
        if not super().should_render(context):
            return False

        if context.get("console_log_from_run", False):
            return True

        obj = get_obj_from_context(context)
        if obj.job_console_entries.exists():
            return True

        return False


class JobResultUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkDestroyViewMixin,
):
    filterset_class = filters.JobResultFilterSet
    filterset_form_class = forms.JobResultFilterForm
    serializer_class = serializers.JobResultSerializer
    table_class = tables.JobResultTable
    queryset = JobResult.objects.all()
    action_buttons = ()
    breadcrumbs = Breadcrumbs(
        items={
            "detail": [
                ModelBreadcrumbItem(),
                # if result.job_model is not None
                BaseBreadcrumbItem(
                    label=context_object_attr("job_model.grouping", context_key="result"),
                    should_render=lambda c: c["result"].job_model is not None,
                ),
                InstanceParentBreadcrumbItem(
                    instance_key="result",
                    parent_key="job_model",
                    parent_lookup_key="name",
                    should_render=lambda c: c["result"].job_model is not None,
                ),
                # elif job in context
                ViewNameBreadcrumbItem(
                    view_name="extras:jobresult_list",
                    label=context_object_attr("class_path", context_key="job"),
                    reverse_query_params=lambda c: {"name": urlencode(c["job"].class_path)},
                    should_render=lambda c: c["result"].job_model is None and c["job"] is not None,
                ),
                # else
                BaseBreadcrumbItem(
                    label=context_object_attr("name", context_key="result"),
                    should_render=lambda c: c["result"].job_model is None and c["job"] is None,
                ),
            ]
        },
        detail_item_label=context_object_attr("date_created"),
    )

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            JobResultSummaryPanel(
                label="Summary of Results",
                weight=100,
                fields=[
                    "job_description",
                    "status",
                    "date_created",
                    "date_started",
                    "user",
                    "duration",
                    "result",
                    "files",
                ],
                value_transforms={
                    "status": [render_jobresult_status],
                    "files": [render_jobresult_files],
                },
                body_wrapper_template_path="extras/inc/jobresult_summary_panel.html",
            ),
            object_detail.Panel(
                weight=200,
                section=object_detail.SectionChoices.FULL_WIDTH,
                body_content_template_path="extras/inc/log_table_filter.html",
                body_wrapper_template_path="components/panel/body_wrapper_table.html",
            ),
        ],
        extra_buttons=(
            JobRunButton(weight=100),
            JobResultButton(
                weight=120,
                label="Export Logs",
                color=ButtonActionColorChoices.EXPORT,
                icon="mdi-database-export",
                required_permissions=["extras.view_joblogentry"],
                link_name=lambda ctx: (
                    reverse("extras-api:joblogentry-list") + f"?job_result={ctx['object'].pk}&format=csv"
                ),
            ),
            JobResultButton(
                weight=130,
                label="Export Console Logs",
                color=ButtonActionColorChoices.EXPORT,
                icon="mdi-database-export",
                required_permissions=["extras.view_jobconsoleentry"],
                render_on_tab_id=["job_console_entries"],
                link_name=lambda ctx: reverse(
                    "extras:jobresult_export_job_console_entries", kwargs={"pk": ctx["object"].pk}
                ),
            ),
            JobResultButton(
                weight=140,
                label="Cancel Job",
                color=ButtonActionColorChoices.DELETE,
                icon="mdi-close-circle",
                # No required_permissions: the submitter can cancel without cancel_job,
                # so there is no single permission that gates the button. The real rule
                # (submitter OR object-level cancel_job) lives in user_can_cancel_job_result,
                # enforced here for rendering and again in the view.
                link_name=lambda ctx: (
                    reverse("extras:jobresult_cancel_job", kwargs={"pk": ctx["object"].pk})
                    if (
                        ctx["object"].is_unready_state
                        and user_can_cancel_job_result(ctx["request"].user, ctx["object"])
                    )
                    else None
                ),
                template_path="extras/inc/jobresult_canceljobbutton.html",
            ),
        ),
        extra_tabs=[
            JobResultJobConsoleEntriesTab(
                weight=object_detail.Tab.WEIGHT_ADVANCED_TAB + 50,
                url_name="extras:jobresult_job_console_entries",
                tab_id="job_console_entries",
                label="Console Log",
                layout=object_detail.LayoutChoices.ONE_OVER_TWO,
                panels=[],  # rendered directly in job_console_entries view for now
                required_permissions=["extras.view_jobconsoleentry"],
            ),
        ],
    )

    # Attach new panel directly to the Advanced tab
    advanced_tab = next(tab for tab in object_detail_content.tabs if tab.label == "Advanced")
    advanced_tab.panels = (
        *advanced_tab.panels,
        object_detail.ObjectTextPanel(
            label="Job Keyword Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=300,
            object_field="task_kwargs",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        object_detail.ObjectTextPanel(
            label="Job Positional Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=400,
            object_field="task_args",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        object_detail.ObjectTextPanel(
            label="Job Celery Keyword Arguments",
            section=SectionChoices.LEFT_HALF,
            weight=500,
            object_field="celery_kwargs",
            render_as=object_detail.ObjectTextPanel.RenderOptions.JSON,
        ),
        JobResultCancelPanel(
            label="Cancel Details",
            section=SectionChoices.RIGHT_HALF,
            weight=100,
            fields=[
                "date_canceled",
                "canceled_by_user_name",
                "cancel_type",
            ],
            value_transforms={
                "cancel_type": [render_jobresult_cancel_type],
            },
        ),
        object_detail.ObjectFieldsPanel(
            label="Worker",
            section=SectionChoices.RIGHT_HALF,
            weight=200,
            fields=[
                "worker",
                "queue",
                "task_name",
                "meta",
            ],
            # Poll for updates while the job is running so worker details populate without a manual refresh.
            body_wrapper_template_path="extras/inc/jobresult_summary_panel.html",
        ),
        object_detail.ObjectTextPanel(
            label="Traceback",
            section=SectionChoices.RIGHT_HALF,
            weight=300,
            object_field="traceback",
            render_as=object_detail.ObjectTextPanel.RenderOptions.CODE,
            # Poll for updates so the traceback populates when the job finishes without a manual refresh.
            body_wrapper_template_path="extras/inc/jobresult_polling_text_panel.html",
        ),
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        if self.action in ["retrieve", "job_console_entries", "modal"]:
            job_class = None
            if instance and instance.job_model:
                job_class = instance.job_model.job_class
            context.update(
                {
                    "job": job_class,
                    "associated_record": None,
                    "result": instance,
                    "console_log_from_run": instance.celery_kwargs.get("nautobot_job_console_log", False),
                }
            )

        return context

    def get_queryset(self):
        queryset = super().get_queryset().select_related("job_model", "user")

        if not self.detail:
            queryset = queryset.defer("result", "task_args", "task_kwargs", "celery_kwargs", "traceback", "meta")

        return queryset

    @action(
        detail=True,
        url_path="log-table",
        url_name="log-table",
        custom_view_base_action="view",
    )
    def log_table(self, request, pk=None):
        """Custom action to return a rendered JobLogEntry table for a JobResult."""
        instance = get_object_or_404(self.queryset.restrict(request.user, "view"), pk=pk)

        filter_q = request.GET.get("q")
        if filter_q:
            queryset = instance.job_log_entries.restrict(request.user, "view").filter(
                Q(message__icontains=filter_q) | Q(log_level__icontains=filter_q)
            )
        else:
            queryset = instance.job_log_entries.restrict(request.user, "view")

        log_table = tables.JobLogEntryTable(data=queryset, user=request.user)
        paginate = {
            "paginator_class": EnhancedPaginator,
            "per_page": get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(log_table)

        if request.headers.get("HX-Request"):
            job_is_pending = instance.status in JobResultStatusChoices.UNREADY_STATES

            context = {
                "job_result": instance,
                "job_is_pending": job_is_pending,
                "has_logs": queryset.exists(),
                "table_html": log_table.as_html(request),
                "log_table_url": request.get_full_path(),
            }
            response = render(request, "extras/inc/jobresult_log_table_partial.html", context)
            patch_vary_headers(response, ["HX-Request"])
            return response

        response = HttpResponse(log_table.as_html(request))
        patch_vary_headers(response, ["HX-Request"])
        return response

    @action(
        detail=True,
        url_path="job-console-entries",
        url_name="job_console_entries",
        custom_view_base_action="view",
        custom_view_additional_permissions=["extras.view_jobconsoleentry"],
    )
    def job_console_entries(self, request, pk=None):
        """Display real-time console logs with live streaming for running jobs."""
        job_result = self.get_object()

        # Handle HTMX polling for new log entries
        if request.headers.get("HX-Request"):
            response = self._handle_console_poll(request, job_result)
        else:
            entries = JobConsoleEntry.objects.restrict(user=request.user).filter(job_result=job_result)

            # Get last entry timestamp for polling initialization
            last_entry = entries.last()

            context = self.get_extra_context(request, job_result)
            context.update(
                {
                    "object": job_result,
                    "verbose_name": helpers.bettertitle(job_result._meta.verbose_name),
                    "verbose_name_plural": job_result._meta.verbose_name_plural,
                    "list_url": "extras:jobresult_list",
                    "entries": entries,
                    "breadcrumbs": self.get_breadcrumbs(),
                    "view_action": "detail",
                    "job_is_pending": self._is_job_pending(job_result),
                    "last_timestamp": last_entry.timestamp.isoformat() if last_entry else now().isoformat(),
                }
            )
            response = render(request, "extras/jobresult_retrieve_console_log.html", context)

        patch_vary_headers(response, ["HX-Request"])
        return response

    def _is_job_pending(self, job_result) -> bool:
        """Check if job has finished execution."""
        return job_result.status in JobResultStatusChoices.UNREADY_STATES

    def _handle_console_poll(self, request, job_result) -> HttpResponse:
        """Handle HTMX polling request and return new log entries as HTML."""
        last_timestamp_str = request.GET.get("last_timestamp", "")
        new_entries = JobConsoleEntry.objects.none()

        # Fetch new entries since last timestamp
        if last_timestamp_str:
            try:
                last_timestamp = parse_datetime(last_timestamp_str)
                # Raise ValueError if the input is well formatted but not a valid datetime.
                # Return None if the input isn't well formatted.
                if not last_timestamp:
                    raise ValueError
            except ValueError:
                msg = "Invalid timestamp: {}"
                return HttpResponseBadRequest(format_html(msg, last_timestamp_str))

            new_entries = JobConsoleEntry.objects.restrict(user=request.user).filter(
                job_result=job_result, timestamp__gt=last_timestamp
            )

        job_is_pending = self._is_job_pending(job_result)

        if not new_entries.exists() and job_is_pending:
            return HttpResponse(status=204)

        context = {
            "entries": new_entries,
            "job_result": job_result,
            "job_is_pending": job_is_pending,
        }
        html_content = render_to_string("extras/inc/jobresult_console_log_response.html", context)

        return HttpResponse(html_content, content_type="text/html; charset=utf-8")

    @action(
        detail=True,
        url_path="export-job-console-entries",
        url_name="export_job_console_entries",
        custom_view_base_action="view",
        custom_view_additional_permissions=["extras.view_jobconsoleentry"],
    )
    def export_job_console_entries(self, request, pk=None):
        """Export all console entries for a JobResult as a plain-text file."""
        job_result = self.get_object()

        entries = JobConsoleEntry.objects.restrict(user=request.user).filter(job_result=job_result)

        lines = []
        for entry in entries:
            # Format: [14:30:45.123] text
            ts = localtime(entry.timestamp).strftime("%H:%M:%S.%f")[:12]  # trim to ms
            lines.append(f"[{ts}] {entry.text.strip()}")

        content = "\n".join(lines)

        filename = f"{settings.BRANDING_PREPENDED_FILENAME}job_console_entries_{job_result.pk}.txt"
        response = HttpResponse(content, content_type="text/plain; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @action(detail=True, custom_view_base_action="view", methods=["POST"])
    def modal(self, request, *args, **kwargs):
        """Render the job result modal content, polling while pending and showing results on completion."""
        job_result = self.get_object()
        job_modal_button_registry_id = request.POST.get("job_modal_button", "")
        title = "Run Job"
        if job_result.job_model is not None:
            title = job_result.job_model.name
        job_result_key = request.POST.get("job_result_key")
        refresh_on_close_if_done = request.POST.get("refresh_on_close_if_done", "false")
        detail_value = f"Job finished with status: {job_result.get_status_display()}"
        if job_result.result and isinstance(job_result.result, dict) and job_result_key:
            detail_value = job_result.result.get(job_result_key, job_result.result)
        elif job_result.result:
            detail_value = job_result.result
        job_is_pending = self._is_job_pending(job_result)
        context = self.get_extra_context(request, job_result)
        context.update(
            {
                "title": title,
                "detail_value": detail_value,
                "job_modal_button": job_modal_button_registry_id,
                "job_result_key": job_result_key,
                "refresh_on_close_if_done": refresh_on_close_if_done,
                "job_is_pending": job_is_pending,
            }
        )
        if not job_is_pending and job_modal_button_registry_id:
            job_modal_button = registry["job_modal_buttons"].get(job_modal_button_registry_id)
            if job_modal_button is None:
                return HttpResponseBadRequest(f"Invalid job_modal_button registry ID: '{job_modal_button_registry_id}'")
            redirect_button = job_modal_button.get_redirect_button(job_result, request)
            if redirect_button:
                missing_keys = [key for key in ("url", "label") if key not in redirect_button]
                if missing_keys:
                    logger.warning(
                        "The redirect_button with the button_id: %s is missing the required key(s) %s.",
                        job_modal_button.button_id,
                        missing_keys,
                    )
                else:
                    redirect_button.setdefault("color", "primary")
                    context["redirect_button"] = redirect_button

        return Response(
            {
                "request": request,
                **context,
            }
        )

    @action(
        detail=True,
        methods=["get", "post"],
        url_path="cancel-job",
        url_name="cancel_job",
        custom_view_base_action="view",
    )
    def cancel_job(self, request, pk=None):
        """Terminate a running or pending Job, or reap it if its worker is gone."""
        job_result = self.get_object()

        if not user_can_cancel_job_result(request.user, job_result):
            messages.error(request, "You do not have permission to cancel this job.")
            return redirect(job_result.get_absolute_url())

        strategy = CancelFactory.get_strategy(job_result.queue_type)

        if not job_result.is_unready_state:
            messages.info(request, "Job is already finished. Nothing to do.")
            return redirect(job_result.get_absolute_url())

        job_liveness_state = strategy.liveness(job_result)
        if request.method == "GET":
            return render(
                request,
                "extras/job_cancel.html",
                {
                    "object": job_result,
                    "job_liveness_state": job_liveness_state,
                    "timestamp": now(),
                    "return_url": job_result.get_absolute_url(),
                },
            )

        result = strategy.cancel(job_result, user=request.user)
        if result["error"]:
            messages.error(request, result["error"])
        else:
            if result["canceled"]:
                messages.success(request, "Job canceled.")
            else:
                messages.info(request, "Job finished before it could be canceled. No action was taken.")

        return redirect(job_result.get_absolute_url())


#
# Job Button
#


class JobButtonUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.JobButtonBulkEditForm
    filterset_class = filters.JobButtonFilterSet
    filterset_form_class = forms.JobButtonFilterForm
    form_class = forms.JobButtonForm
    queryset = JobButton.objects.all()
    serializer_class = serializers.JobButtonSerializer
    table_class = tables.JobButtonTable
    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                value_transforms={
                    "text": [helpers.pre_tag],
                    "job": [helpers.render_job_run_link],
                    "button_class": [helpers.render_button_class],
                },
            ),
        )
    )


#
# Change logging
#
class ObjectChangeUIViewSet(ObjectChangeDetailViewMixin, ObjectListViewMixin):
    filterset_class = filters.ObjectChangeFilterSet
    filterset_form_class = forms.ObjectChangeFilterForm
    queryset = ObjectChange.objects.all()
    serializer_class = serializers.ObjectChangeSerializer
    table_class = tables.ObjectChangeTable
    action_buttons = ("export",)

    # 2.0 TODO: Remove this remapping and solve it at the `BaseFilterSet` as it is addressing a breaking change.
    def get(self, request, *args, **kwargs):
        # Remappings below allow previous queries of time_before and time_after to use
        # newer methods specifying the lookup method.

        # They will only use the previous arguments if the newer ones are undefined

        if request.GET.get("time_after") and request.GET.get("time__gte") is None:
            request.GET._mutable = True
            request.GET.update({"time__gte": request.GET.get("time_after")})
            request.GET._mutable = False

        if request.GET.get("time_before") and request.GET.get("time__lte") is None:
            request.GET._mutable = True
            request.GET.update({"time__lte": request.GET.get("time_before")})
            request.GET._mutable = False

        return super().get(*args, request=request, **kwargs)


class ObjectChangeLogView(generic.GenericView):
    """
    Present a history of changes made to a particular object.

    base_template: Specify to explicitly identify the base object detail template to render.
        If not provided, "<app>/<model>.html", "<app>/<model>_retrieve.html", or "generic/object_retrieve.html"
        will be used, as per `get_base_template()`.
    """

    base_template: Optional[str] = None

    def get(self, request, model, **kwargs):
        # Handle QuerySet restriction of parent object if needed
        if hasattr(model.objects, "restrict"):
            obj = get_object_or_404(model.objects.restrict(request.user, "view"), **kwargs)
        else:
            obj = get_object_or_404(model, **kwargs)

        # Gather all changes for this object (and its related objects)
        content_type = ContentType.objects.get_for_model(model)
        objectchanges = (
            ObjectChange.objects.restrict(request.user, "view")
            .select_related("user", "changed_object_type")
            .filter(
                Q(changed_object_type=content_type, changed_object_id=obj.pk)
                | Q(related_object_type=content_type, related_object_id=obj.pk)
            )
        )
        objectchanges_table = tables.ObjectChangeTable(data=objectchanges, orderable=False)

        # Apply the request context
        paginate = {
            "paginator_class": EnhancedPaginator,
            "per_page": get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(objectchanges_table)

        base_template = get_base_template(self.base_template, model)

        return render(
            request,
            "generic/object_changelog.html",
            {
                "object": obj,
                "verbose_name": obj._meta.verbose_name,
                "verbose_name_plural": obj._meta.verbose_name_plural,
                "table": objectchanges_table,
                "base_template": base_template,
                "active_tab": "changelog",
                "breadcrumbs": self.get_breadcrumbs(obj, view_type=""),
                "view_titles": self.get_view_titles(obj, view_type=""),
                "detail": True,
                "view_action": "changelog",
            },
        )


#
# Metadata
#


class MetadataTypeUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.MetadataTypeBulkEditForm
    filterset_class = filters.MetadataTypeFilterSet
    filterset_form_class = forms.MetadataTypeFilterForm
    form_class = forms.MetadataTypeForm
    queryset = MetadataType.objects.all()
    serializer_class = serializers.MetadataTypeSerializer
    table_class = tables.MetadataTypeTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                exclude_fields=("content_types",),
            ),
            object_detail.ObjectsTablePanel(
                section=SectionChoices.LEFT_HALF,
                weight=200,
                context_table_key="choices",
                table_title="Choices",
            ),
            object_detail.ObjectFieldsPanel(
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                fields=["content_types"],
                label="Assignment",
            ),
        ),
    )

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)

        if self.action in ("create", "update"):
            if request.POST:
                context["choices"] = forms.MetadataChoiceFormSet(data=request.POST, instance=instance)
            else:
                context["choices"] = forms.MetadataChoiceFormSet(instance=instance)
        elif self.action == "retrieve":
            context["choices"] = tables.MetadataChoiceTable(instance.choices.all())

        return context

    def form_save(self, form, **kwargs):
        obj = super().form_save(form, **kwargs)

        # Process the formset for choices
        ctx = self.get_extra_context(self.request, obj)
        choices = ctx["choices"]
        if choices.is_valid():
            choices.save()
        else:
            raise ValidationError(choices.errors)

        return obj

    @action(
        detail=True,
        methods=["get"],
        url_path="value-widget",
        url_name="value_widget",
        custom_view_base_action="view",
    )
    def value_widget(self, request, *args, **kwargs):
        """
        Render the appropriate `value` input field for this metadata type.

        Called by the ObjectMetadata create form via HTMX when the user changes the metadata_type
        select, so the input adapts (date picker, choice list, etc.) without a full page reload.
        The metadata type is identified by the pk in the URL path. Returns an empty fragment for
        TYPE_CONTACT_TEAM, since those don't use `value`.
        """
        mt = self.get_object()
        field = mt.to_form_field(required=False)
        bound_field = None
        if field is not None:
            field.label = "Value"
            field.help_text = f"Value for metadata type '{mt}' ({mt.get_data_type_display()})."

            class _ValueOnlyForm(django_forms.Form):
                pass

            f = _ValueOnlyForm()
            f.fields["value"] = field
            bound_field = f["value"]
        return render(request, "inc/htmx_form_field.html", {"field": bound_field})


class _ObjectMetadataFieldsPanel(object_detail.ObjectFieldsPanel):
    def render_value(self, key, value, context):
        if key == "_value":
            obj = get_obj_from_context(context, self.context_object_key)
            if obj:
                return obj.get_value_display()
        return super().render_value(key, value, context)


class ObjectMetadataUIViewSet(
    ObjectListViewMixin,
    ObjectDetailViewMixin,
    ObjectDestroyViewMixin,
    ObjectEditViewMixin,
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
):
    filterset_class = filters.ObjectMetadataFilterSet
    filterset_form_class = forms.ObjectMetadataFilterForm
    queryset = ObjectMetadata.objects.all().order_by("assigned_object_type", "assigned_object_id", "scoped_fields")
    serializer_class = serializers.ObjectMetadataSerializer
    table_class = tables.ObjectMetadataTable
    create_form_class = forms.ObjectMetadataCreateForm
    update_form_class = forms.ObjectMetadataForm
    action_buttons = ("export",)

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            _ObjectMetadataFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=[
                    "metadata_type",
                    "contact",
                    "team",
                    "scoped_fields",
                    "assigned_object_type",
                    "assigned_object",
                    "_value",
                ],
                hide_if_unset=["contact", "team", "_value"],
            ),
        ),
    )

    def create(self, request, *args, **kwargs):
        # ObjectMetadata is always anchored to an existing object. Block direct navigation to
        # the bare add URL — entry must come from the parent object's Metadata tab, which
        # supplies assigned_object_type and assigned_object_id as query params.
        if request.method == "GET":
            ct_id = request.GET.get("assigned_object_type")
            obj_id = request.GET.get("assigned_object_id")
            if not (ct_id and obj_id):
                messages.warning(
                    request,
                    "Object metadata must be created from the parent object's detail view (Metadata tab).",
                )
                return redirect(self.get_return_url(request))
            try:
                ct = ContentType.objects.get(pk=ct_id)
                ct.get_object_for_this_type(pk=obj_id)
            except (ContentType.DoesNotExist, ObjectDoesNotExist, ValidationError, ValueError, TypeError) as exc:
                logger.debug(
                    "Object metadata create: could not resolve assigned object "
                    "(assigned_object_type=%r, assigned_object_id=%r): %r",
                    ct_id,
                    obj_id,
                    exc,
                )
                messages.warning(
                    request,
                    "Cannot create metadata: the requested assigned object does not exist.",
                )
                return redirect(self.get_return_url(request))
        return super().create(request, *args, **kwargs)

    def get_extra_context(self, request, instance=None):
        context = super().get_extra_context(request, instance)
        if self.action == "create":
            # Provide a {metadata_type_id: data_type} map so the create template's JS can
            # show/hide contact, team, and value based on the selected metadata_type.
            context["metadata_type_data_types"] = json.dumps(
                {str(mt.pk): mt.data_type for mt in MetadataType.objects.all()}
            )
            context["contact_team_data_type"] = MetadataTypeDataTypeChoices.TYPE_CONTACT_TEAM
        return context


#
# Notes
#


class NoteUIViewSet(
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectEditViewMixin,
    ObjectListViewMixin,
    ObjectChangeLogViewMixin,
    ObjectDataComplianceViewMixin,
):
    filterset_class = filters.NoteFilterSet
    filterset_form_class = forms.NoteFilterForm
    form_class = forms.NoteForm
    queryset = Note.objects.all()
    serializer_class = serializers.NoteSerializer
    table_class = tables.NoteTable
    action_buttons = ()
    breadcrumbs = Breadcrumbs(
        items={
            "detail": [
                ModelBreadcrumbItem(model=Note),
                ModelBreadcrumbItem(
                    model=lambda c: c["object"].assigned_object,
                    action="notes",
                    reverse_kwargs=lambda c: {"pk": c["object"].assigned_object.pk},
                    label=lambda c: c["object"].assigned_object,
                    should_render=lambda c: c["object"].assigned_object,
                ),
            ]
        }
    )

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=["user", "assigned_object_type", "assigned_object"],
            ),
            object_detail.ObjectTextPanel(
                label="Text",
                section=SectionChoices.LEFT_HALF,
                weight=200,
                object_field="note",
                render_as=object_detail.ObjectTextPanel.RenderOptions.MARKDOWN,
            ),
        ),
    )

    def form_save(self, form, commit=True, *args, **kwargs):
        """
        Save the form instance while ensuring the Note's `user` and `user_name` fields
        are correctly populated.

        Args:
            form (Form): The validated form instance to be saved.
            commit (bool): If True, save the instance to the database immediately.
            *args, **kwargs: Additional arguments to maintain compatibility with
                            the parent method signature.

        Returns:
            Note: The saved or unsaved Note instance with `user` and `user_name` set.

        Behavior:
            - Sets `user` to the currently authenticated user.
            - Sets `user_name` to the username of the authenticated user.
            - Saves the instance if `commit=True`.
        """
        # Get instance without committing to DB
        obj = super().form_save(form, commit=False, *args, **kwargs)  # ruff: ignore[star-arg-unpacking-after-keyword-arg]

        # Assign user info (only authenticated users can create notes)
        obj.user = self.request.user
        obj.user_name = self.request.user.get_username()

        # Save to DB if commit is True
        if commit:
            obj.save()

        return obj


class ObjectNotesView(generic.GenericView):
    """
    Present a list of notes associated to a particular object.

    base_template: Specify to explicitly identify the base object detail template to render.
        If not provided, "<app>/<model>.html", "<app>/<model>_retrieve.html", or "generic/object_retrieve.html"
        will be used, as per `get_base_template()`.
    """

    base_template: Optional[str] = None

    def get(self, request, model, **kwargs):
        # Handle QuerySet restriction of parent object if needed
        if hasattr(model.objects, "restrict"):
            obj = get_object_or_404(model.objects.restrict(request.user, "view"), **kwargs)
        else:
            obj = get_object_or_404(model, **kwargs)

        notes_form = forms.NoteForm(
            initial={
                "assigned_object_type": ContentType.objects.get_for_model(obj),
                "assigned_object_id": obj.pk,
            }
        )
        notes_table = tables.NoteTable(obj.notes.restrict(request.user, "view"))

        # Apply the request context
        paginate = {
            "paginator_class": EnhancedPaginator,
            "per_page": get_paginate_count(request),
        }
        RequestConfig(request, paginate).configure(notes_table)

        base_template = get_base_template(self.base_template, model)

        return render(
            request,
            "generic/object_notes.html",
            {
                "object": obj,
                "verbose_name": obj._meta.verbose_name,
                "verbose_name_plural": obj._meta.verbose_name_plural,
                "table": notes_table,
                "base_template": base_template,
                "active_tab": "notes",
                "form": notes_form,
                "breadcrumbs": self.get_breadcrumbs(obj, view_type=""),
                "view_titles": self.get_view_titles(obj, view_type=""),
                "detail": True,
                "view_action": "notes",
            },
        )


#
# Relationship
#


class RelationshipUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.RelationshipBulkEditForm
    filterset_class = filters.RelationshipFilterSet
    filterset_form_class = forms.RelationshipFilterForm
    form_class = forms.RelationshipForm
    serializer_class = serializers.RelationshipSerializer
    table_class = tables.RelationshipTable
    queryset = Relationship.objects.all()

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                label="Relationship",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields="__all__",
                exclude_fields=[
                    "source_type",
                    "source_label",
                    "source_hidden",
                    "source_filter",
                    "destination_type",
                    "destination_label",
                    "destination_hidden",
                    "destination_filter",
                ],
            ),
            object_detail.ObjectFieldsPanel(
                label="Source Attributes",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                fields=["source_type", "source_label", "source_hidden", "source_filter"],
            ),
            object_detail.ObjectFieldsPanel(
                label="Destination Attributes",
                section=SectionChoices.RIGHT_HALF,
                weight=200,
                fields=["destination_type", "destination_label", "destination_hidden", "destination_filter"],
            ),
        )
    )


class RelationshipAssociationUIViewSet(ObjectListViewMixin, ObjectDestroyViewMixin, ObjectBulkDestroyViewMixin):
    filterset_class = filters.RelationshipAssociationFilterSet
    filterset_form_class = forms.RelationshipAssociationFilterForm
    serializer_class = serializers.RelationshipAssociationSerializer
    table_class = tables.RelationshipAssociationTable
    queryset = RelationshipAssociation.objects.all()
    action_buttons = ()


#
# Roles
#


class RoleUIViewSet(viewsets.NautobotUIViewSet):
    """`Roles` UIViewSet."""

    queryset = Role.objects.all()
    bulk_update_form_class = forms.RoleBulkEditForm
    filterset_class = filters.RoleFilterSet
    filterset_form_class = forms.RoleFilterForm
    form_class = forms.RoleForm
    serializer_class = serializers.RoleSerializer
    table_class = tables.RoleTable

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        if self.action == "retrieve":
            context["content_types"] = instance.content_types.order_by("app_label", "model")

            paginate = {
                "paginator_class": EnhancedPaginator,
                "per_page": get_paginate_count(request),
            }

            if ContentType.objects.get_for_model(Device) in context["content_types"]:
                devices = instance.devices.restrict(request.user, "view")
                device_table = DeviceTable(devices)
                device_table.columns.hide("role")
                RequestConfig(request, paginate).configure(device_table)
                context["device_table"] = device_table

            if ContentType.objects.get_for_model(Interface) in context["content_types"]:
                interfaces = instance.interfaces.restrict(request.user, "view")
                interface_table = InterfaceTable(interfaces)
                interface_table.columns.hide("role")
                RequestConfig(request, paginate).configure(interface_table)
                context["interface_table"] = interface_table

            if ContentType.objects.get_for_model(Controller) in context["content_types"]:
                controllers = instance.controllers.restrict(request.user, "view")
                controller_table = ControllerTable(controllers)
                controller_table.columns.hide("role")
                RequestConfig(request, paginate).configure(controller_table)
                context["controller_table"] = controller_table

            if ContentType.objects.get_for_model(IPAddress) in context["content_types"]:
                ipaddress = instance.ip_addresses.restrict(request.user, "view").annotate(
                    interface_count=count_related(Interface, "ip_addresses"),
                    interface_parent_count=count_related(Device, "interfaces__ip_addresses", distinct=True),
                    vm_interface_count=count_related(VMInterface, "ip_addresses"),
                    vm_interface_parent_count=count_related(VirtualMachine, "interfaces__ip_addresses", distinct=True),
                )
                ipaddress_table = IPAddressTable(ipaddress)
                ipaddress_table.columns.hide("role")
                RequestConfig(request, paginate).configure(ipaddress_table)
                context["ipaddress_table"] = ipaddress_table

            if ContentType.objects.get_for_model(IPAddressRange) in context["content_types"]:
                ip_address_ranges = instance.ip_address_ranges.restrict(request.user, "view")
                ip_address_range_table = IPAddressRangeTable(ip_address_ranges)
                ip_address_range_table.columns.hide("role")
                RequestConfig(request, paginate).configure(ip_address_range_table)
                context["ip_address_range_table"] = ip_address_range_table

            if ContentType.objects.get_for_model(Prefix) in context["content_types"]:
                prefixes = instance.prefixes.restrict(request.user, "view")
                prefix_table = PrefixTable(prefixes, hide_hierarchy_ui=True)
                prefix_table.columns.hide("role")
                RequestConfig(request, paginate).configure(prefix_table)
                context["prefix_table"] = prefix_table
            if ContentType.objects.get_for_model(Rack) in context["content_types"]:
                racks = instance.racks.restrict(request.user, "view")
                rack_table = RackTable(racks)
                rack_table.columns.hide("role")
                RequestConfig(request, paginate).configure(rack_table)
                context["rack_table"] = rack_table
            if ContentType.objects.get_for_model(VirtualMachine) in context["content_types"]:
                virtual_machines = instance.virtual_machines.restrict(request.user, "view")
                virtual_machine_table = VirtualMachineTable(virtual_machines)
                virtual_machine_table.columns.hide("role")
                RequestConfig(request, paginate).configure(virtual_machine_table)
                context["virtual_machine_table"] = virtual_machine_table
            if ContentType.objects.get_for_model(VMInterface) in context["content_types"]:
                vm_interfaces = instance.vm_interfaces.restrict(request.user, "view")
                vminterface_table = VMInterfaceTable(vm_interfaces)
                vminterface_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vminterface_table)
                context["vminterface_table"] = vminterface_table
            if ContentType.objects.get_for_model(VLAN) in context["content_types"]:
                vlans = instance.vlans.restrict(request.user, "view")
                vlan_table = VLANTable(vlans)
                vlan_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vlan_table)
                context["vlan_table"] = vlan_table
            if ContentType.objects.get_for_model(Module) in context["content_types"]:
                modules = instance.modules.restrict(request.user, "view")
                module_table = ModuleTable(modules)
                module_table.columns.hide("role")
                RequestConfig(request, paginate).configure(module_table)
                context["module_table"] = module_table
            if ContentType.objects.get_for_model(VirtualDeviceContext) in context["content_types"]:
                vdcs = instance.virtual_device_contexts.restrict(request.user, "view")
                vdc_table = VirtualDeviceContextTable(vdcs)
                vdc_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vdc_table)
                context["vdc_table"] = vdc_table
            if ContentType.objects.get_for_model(VPN) in context["content_types"]:
                vpns = instance.vpns.restrict(request.user, "view")
                vpn_table = VPNTable(vpns)
                vpn_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vpn_table)
                context["vpn_table"] = vpn_table
            if ContentType.objects.get_for_model(VPNProfile) in context["content_types"]:
                vpn_profiles = instance.vpn_profiles.restrict(request.user, "view")
                vpn_profile_table = VPNProfileTable(vpn_profiles)
                vpn_profile_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vpn_profile_table)
                context["vpn_profile_table"] = vpn_profile_table
            if ContentType.objects.get_for_model(VPNTunnel) in context["content_types"]:
                vpn_tunnels = instance.vpn_tunnels.restrict(request.user, "view")
                vpn_tunnel_table = VPNTunnelTable(vpn_tunnels)
                vpn_tunnel_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vpn_tunnel_table)
                context["vpn_tunnel_table"] = vpn_tunnel_table
            if ContentType.objects.get_for_model(VPNTunnelEndpoint) in context["content_types"]:
                vpn_tunnel_endpoints = instance.vpn_tunnel_endpoints.restrict(request.user, "view")
                vpn_tunnel_endpoint_table = VPNTunnelEndpointTable(vpn_tunnel_endpoints)
                vpn_tunnel_endpoint_table.columns.hide("role")
                RequestConfig(request, paginate).configure(vpn_tunnel_endpoint_table)
                context["vpn_tunnel_endpoint_table"] = vpn_tunnel_endpoint_table
        return context


#
# Secrets
#


class SecretUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectEditViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkCreateViewMixin,  # 3.0 TODO: remove, unused
    ObjectBulkDestroyViewMixin,
    # no ObjectBulkUpdateViewMixin here yet
    ObjectChangeLogViewMixin,
    ObjectDataComplianceViewMixin,
    ObjectNotesViewMixin,
):
    queryset = Secret.objects.all()
    form_class = forms.SecretForm
    filterset_class = filters.SecretFilterSet
    filterset_form_class = forms.SecretFilterForm
    table_class = tables.SecretTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                weight=100, section=SectionChoices.LEFT_HALF, fields="__all__", exclude_fields=["parameters"]
            ),
            object_detail.KeyValueTablePanel(
                weight=200, section=SectionChoices.LEFT_HALF, label="Parameters", context_data_key="parameters"
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                table_title="Groups containing this secret",
                table_class=tables.SecretsGroupTable,
                table_attribute="secrets_groups",
                distinct=True,
                related_field_name="secrets",
                footer_content_template_path=None,
            ),
        ],
        extra_buttons=[
            object_detail.Button(
                weight=100,
                label="Check Secret",
                icon="mdi-test-tube",
                javascript_template_path="extras/secret_check.js",
                attributes={"onClick": "checkSecret()"},
            ),
        ],
    )

    def get_extra_context(self, request, instance):
        ctx = super().get_extra_context(request, instance)
        if self.action == "retrieve":
            ctx["parameters"] = instance.parameters
        return ctx


class SecretProviderParametersFormView(generic.GenericView):
    """
    Helper view to SecretView; retrieve the HTML form appropriate for entering parameters for a given SecretsProvider.
    """

    def get(self, request, provider_slug):
        provider = registry["secrets_providers"].get(provider_slug)
        if not provider:
            raise Http404
        return render(
            request,
            "extras/inc/secret_provider_parameters_form.html",
            {"form": provider.ParametersForm(initial=request.GET)},
        )


class SecretsGroupUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.SecretsGroupBulkEditForm
    filterset_class = filters.SecretsGroupFilterSet
    filterset_form_class = forms.SecretsGroupFilterForm
    form_class = forms.SecretsGroupForm
    serializer_class = serializers.SecretsGroupSerializer
    table_class = tables.SecretsGroupTable
    queryset = SecretsGroup.objects.all()

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                label="Secrets Group Details",
                fields=["description"],
                section=SectionChoices.LEFT_HALF,
                weight=100,
            ),
            object_detail.ObjectsTablePanel(
                table_class=tables.SecretsGroupAssociationTable,
                table_filter="secrets_group",
                related_field_name="secrets_groups",
                related_list_url_name="extras:secret_list",
                table_title="Secrets",
                section=SectionChoices.LEFT_HALF,
                weight=200,
            ),
        )
    )

    def get_extra_context(self, request, instance=None):
        context = super().get_extra_context(request, instance)
        if self.action in ("create", "update"):
            if request.method == "POST":
                context["secrets"] = forms.SecretsGroupAssociationFormSet(data=request.POST, instance=instance)
            else:
                context["secrets"] = forms.SecretsGroupAssociationFormSet(instance=instance)
        return context

    def form_save(self, form, **kwargs):
        obj = super().form_save(form, **kwargs)
        secrets = forms.SecretsGroupAssociationFormSet(data=self.request.POST, instance=form.instance)

        if secrets.is_valid():
            secrets.save()
        else:
            raise ValidationError(secrets.errors)

        return obj


#
# Static Groups
#


class StaticGroupAssociationUIViewSet(
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    # TODO anything else?
):
    filterset_class = filters.StaticGroupAssociationFilterSet
    filterset_form_class = forms.StaticGroupAssociationFilterForm
    queryset = StaticGroupAssociation.all_objects.all()
    serializer_class = serializers.StaticGroupAssociationSerializer
    table_class = tables.StaticGroupAssociationTable
    action_buttons = ("export",)

    def alter_queryset(self, request):
        queryset = super().alter_queryset(request)
        # Default to only showing associations for static-type groups:
        if request is None or "dynamic_group" not in request.GET:
            queryset = queryset.filter(dynamic_group__group_type=DynamicGroupTypeChoices.TYPE_STATIC)
        return queryset


#
# Custom statuses
#


class StatusUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.StatusBulkEditForm
    filterset_class = filters.StatusFilterSet
    filterset_form_class = forms.StatusFilterForm
    form_class = forms.StatusForm
    serializer_class = serializers.StatusSerializer
    table_class = tables.StatusTable
    queryset = Status.objects.all()

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(object_detail.ObjectFieldsPanel(weight=100, section=SectionChoices.LEFT_HALF, fields="__all__"),)
    )


#
# Tags
#


class TagUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.TagBulkEditForm
    filterset_class = filters.TagFilterSet
    filterset_form_class = forms.TagFilterForm
    form_class = forms.TagForm
    queryset = Tag.objects.all()
    serializer_class = serializers.TagSerializer
    table_class = tables.TagTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                table_class=tables.TaggedItemTable,
                table_title="Tagged Objects",
                table_filter="tag",
                select_related_fields=["content_type"],
                prefetch_related_fields=["content_object"],
                include_paginator=True,
                enable_related_link=False,
            ),
        ),
    )

    def alter_queryset(self, request):
        queryset = super().alter_queryset(request)

        # Only annotate for list, bulk_edit, bulk_delete views
        if self.action in ["list", "bulk_update", "bulk_destroy"]:
            queryset = queryset.annotate(items=count_related(TaggedItem, "tag"))

        return queryset


#
# Teams
#


class TeamUIViewSet(NautobotUIViewSet):
    bulk_update_form_class = forms.TeamBulkEditForm
    filterset_class = filters.TeamFilterSet
    filterset_form_class = forms.TeamFilterForm
    form_class = forms.TeamForm
    queryset = Team.objects.all()
    serializer_class = serializers.TeamSerializer
    table_class = tables.TeamTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=(
            object_detail.ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields="__all__",
                value_transforms={
                    "address": [helpers.render_address],
                    "email": [helpers.hyperlinked_email],
                    "phone": [helpers.hyperlinked_phone_number],
                },
            ),
            object_detail.ObjectsTablePanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                table_class=tables.ContactTable,
                table_filter="teams",
                table_title="Assigned Contacts",
                exclude_columns=["actions"],
                add_button_route=None,
            ),
            object_detail.ObjectsTablePanel(
                weight=200,
                section=SectionChoices.FULL_WIDTH,
                table_class=tables.ContactAssociationTable,
                table_filter="team",
                table_title="Contact For",
                add_button_route=None,
                enable_related_link=False,
            ),
        )
    )


#
# Webhooks
#


class WebhookUIViewSet(ConditionsViewMixin, NautobotUIViewSet):
    bulk_update_form_class = forms.WebhookBulkEditForm
    filterset_class = filters.WebhookFilterSet
    filterset_form_class = forms.WebhookFilterForm
    form_class = forms.WebhookForm
    queryset = Webhook.objects.all()
    serializer_class = serializers.WebhookSerializer
    table_class = tables.WebhookTable

    object_detail_content = object_detail.ObjectDetailContent(
        panels=[
            object_detail.ObjectFieldsPanel(
                label="Webhook",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=("name", "content_types", "type_create", "type_update", "type_delete", "enabled"),
            ),
            object_detail.ObjectFieldsPanel(
                label="HTTP",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=("http_method", "http_content_type", "payload_url", "additional_headers"),
                value_transforms={"additional_headers": [partial(helpers.pre_tag, format_empty_value=False)]},
            ),
            object_detail.ObjectFieldsPanel(
                label="Security",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=("secret", "ssl_verification", "ca_file_path"),
            ),
            object_detail.ObjectTextPanel(
                label="Body Template",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                object_field="body_template",
                render_as=object_detail.BaseTextPanel.RenderOptions.CODE,
            ),
            ConditionsViewMixin.conditions_panel(),
        ]
    )
