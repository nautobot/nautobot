import logging
import re
from textwrap import dedent

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.text import slugify
import django_tables2 as tables
from django_tables2.utils import Accessor
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError as JSONSchemaValidationError

from nautobot.core.tables import (
    ApprovalButtonsColumn,
    BaseTable,
    BooleanColumn,
    ButtonsColumn,
    ChoiceFieldColumn,
    ColorColumn,
    ColoredLabelColumn,
    ContentTypesColumn,
    LinkedCountColumn,
    TagColumn,
    ToggleColumn,
)
from nautobot.core.templatetags.helpers import HTML_NONE, render_boolean, render_json, render_markdown
from nautobot.tenancy.tables import TenantColumn

from .choices import JobResultStatusChoices, TemplateContextSourceChoices
from .models import (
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
    GitRepository,
    GraphQLQuery,
    ImageAttachment,
    Job as JobModel,
    JobButton,
    JobHook,
    JobLogEntry,
    JobQueue,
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
    TaggedItem,
    Team,
    Webhook,
)
from .registry import registry
from .utils import resolve_object_urls

logger = logging.getLogger(__name__)

APPROVAL_WORKFLOW_OBJECT = """
{% if record.object_under_review and record.object_under_review.get_absolute_url %}
    <a href="{{ record.object_under_review.get_absolute_url }}">{{ record.object_under_review }}</a>
{% else %}
    {{ record.object_under_review }}
{% endif %}
"""

ARCHIVEDJOBRESULT_BUTTONS = """
{% if perms.extras.view_archivedjoblogentry %}
    <li>
        <a href="{% url 'extras-api:archivedjoblogentry-list' %}?job_result={{ record.pk }}&format=csv" class="dropdown-item text-success">
            <span class="mdi mdi-database-export" aria-hidden="true"></span>
            Export Logs
        </a>
    </li>
{% endif %}
{% if perms.extras.view_archivedjobconsoleentry and record.console_log %}
    <li>
        <a href="{% url 'extras:archivedjobresult_export_job_console_entries' pk=record.pk %}" class="dropdown-item text-success">
            <span class="mdi mdi-database-export" aria-hidden="true"></span>
            Export Console Logs
        </a>
    </li>
{% endif %}
"""

ARCHIVEDOBJECTCHANGE_REQUEST_ID = """
<a href="{% url 'extras:archivedobjectchange_list' %}?request_id={{ value }}">{{ value }}</a>
"""

ASSIGNED_OBJECT = """
{% load helpers %}
{{ record.assigned_object|hyperlinked_object }}
"""

CONTACT_OR_TEAM_ICON = """
{% if record.contact %}
<i class="mdi mdi-account" title="Contact"></i>
{% else %}
<i class="mdi mdi-account-group" title="Team"></i>
{% endif %}
"""

CONTACT_OR_TEAM = """
{% load helpers %}
{{ record.contact_or_team|hyperlinked_object:"name"}}
"""

PHONE = """
{% load helpers %}
{{ value|hyperlinked_phone_number }}
"""

EMAIL = """
{% load helpers %}
{{ value|hyperlinked_email }}
"""

TAGGED_ITEM = """
{% load helpers %}
{{ value|hyperlinked_object }}
"""

GITREPOSITORY_PROVIDES = """
<span class="text-nowrap">
{% for entry in datasource_contents %}
<span style="display: inline-block" title="{{ entry.name|title }}"
class="badge bg-{% if entry.content_identifier in record.provided_contents %}success{% else %}secondary{% endif %}">
<i class="mdi {{ entry.icon }}"></i></span>
{% endfor %}
</span>
"""

GITREPOSITORY_BUTTONS = """
<li>
    <form action="{% url 'extras:gitrepository_sync' pk=record.pk %}" method="post">
        {% csrf_token %}
        <button class="dropdown-item sync-repository{% if perms.extras.change_gitrepository %} text-primary"{% else %}" disabled{% endif %} type="submit">
            <span class="mdi mdi-source-branch-sync" aria-hidden="true"></span>
            Sync
        </button>
    </form>
</li>
"""

IMAGEATTACHMENT_NAME = """
<span class="mdi mdi-file-image"></span>
<a class="image-preview" href="{{ record.image.url }}" target="_blank">{{ record }}</a>
"""

IMAGEATTACHMENT_SIZE = """{{ value|filesizeformat }}"""

JOB_BUTTONS = """
<li><a href="{% url 'extras:jobresult_list' %}?job_model={{ record.name | urlencode }}" class="dropdown-item"><span class="mdi mdi-format-list-bulleted" aria-hidden="true"></span>Job Results</a></li>
"""

JOB_RESULT_BUTTONS = """
{% load helpers perms %}
{% if perms.extras.run_job %}
    {% if record.job_model and record.task_kwargs %}
        <li>
            <a href="{% url 'extras:job_run' pk=record.job_model.pk %}?kwargs_from_job_result={{ record.pk }}" class="dropdown-item text-success">
                <span class="mdi mdi-repeat" aria-hidden="true"></span>
                Re-run job with same arguments
            </a>
        </li>
    {% elif record.job_model is not None %}
        <li>
            <a href="{% url 'extras:job_run' pk=record.job_model.pk %}" class="dropdown-item text-primary">
                <span class="mdi mdi-play" aria-hidden="true"></span>
                Run job
            </a>
        </li>
    {% else %}
        <li>
            <a class="dropdown-item disabled" aria-disabled="true">
                <span class="mdi mdi-repeat-off" aria-hidden="true"></span>
                Job is not available, cannot be re-run
            </a>
        </li>
    {% endif %}
{% endif %}
{% if record.is_unready_state %}
    {% if record.user == request.user or perms.extras.cancel_job %}
        <li>
            <a href="{% url 'extras:jobresult_cancel_job' pk=record.pk %}" class="dropdown-item text-danger">
                <span class="mdi mdi-close-circle" aria-hidden="true"></span>
                Cancel Job
            </a>
        </li>
    {% endif %}
{% elif request.user|can_delete:record and perms.extras.delete_jobresult %}
    <li>
        <a href="{% url 'extras:jobresult_delete' pk=record.pk %}?return_url={{ request.path }}" class="dropdown-item text-danger">
            <span class="mdi mdi-trash-can-outline" aria-hidden="true"></span>
            Delete job result
        </a>
    </li>
{% endif %}
{% if perms.extras.view_joblogentry %}
    <li>
        <a href="{% url 'extras-api:joblogentry-list' %}?job_result={{ record.pk }}&format=csv" class="dropdown-item text-success">
            <span class="mdi mdi-database-export" aria-hidden="true"></span>
            Export Logs
        </a>
    </li>
{% endif %}
{% if perms.extras.view_jobconsoleentry and record.console_log %}
    <li>
        <a href="{% url 'extras:jobresult_export_job_console_entries' pk=record.pk %}" class="dropdown-item text-success">
            <span class="mdi mdi-database-export" aria-hidden="true"></span>
            Export Console Logs
        </a>
    </li>
{% endif %}
"""

SCHEDULED_JOB_BUTTONS = """
<li><a href="{% url 'extras:jobresult_list' %}?scheduled_job={{ record.name | urlencode }}" class="dropdown-item"><span class="mdi mdi-format-list-bulleted" aria-hidden="true"></span>Job Results</a></li>
"""

OBJECTCHANGE_OBJECT = """
{% if record.changed_object and record.changed_object.get_absolute_url %}
    <a href="{{ record.changed_object.get_absolute_url }}">{{ record.object_repr }}</a>
{% else %}
    {{ record.object_repr }}
{% endif %}
"""

OBJECTCHANGE_REQUEST_ID = """
<a href="{% url 'extras:objectchange_list' %}?request_id={{ value }}">{{ value }}</a>
"""

MEMBERS_COUNT = """
{% load helpers %}
{% with urlname=record.model|validated_viewname:"list" %}
{% if urlname %}
    <a href="{% url urlname %}?dynamic_groups={{ record.name }}">{{ record.members_count }}</a>
{% else %}
    {{ record.members_count }}
{% endif %}
{% endwith %}
"""

# TODO: Webhook content_types in table order_by
WEBHOOK_CONTENT_TYPES = """
{{ value.all|join:", "|truncatewords:15 }}
"""

SCHEDULED_JOB_APPROVAL_QUEUE_BUTTONS = """
<div class="dropdown">
    <button class="btn dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false">
        <span class="mdi mdi-dots-vertical" aria-hidden="true"></span>
        <span class="visually-hidden">Toggle Dropdown</span>
    </button>
    <ul class="dropdown-menu dropdown-menu-end">
        <li>
            <button
                type="button"
                onClick="handleDetailPostAction('{% url 'extras:scheduledjob_approval_request_view' pk=record.pk %}', '_dry_run')"
                class="dropdown-item{% if perms.extras.run_job and record.job_model.supports_dryrun %} text-primary"{% else %}" disabled{% endif %}
            >
                <span class="mdi mdi-play" aria-hidden="true"></span>
                Dry Run
            </button>
        </li>
        <li>
            <button
                type="button"
                onClick="handleDetailPostAction('{% url 'extras:scheduledjob_approval_request_view' pk=record.pk %}', '_approve')"
                class="dropdown-item{% if perms.extras.run_job %} text-success"{% else %}" disabled{% endif %}
            >
                <span class="mdi mdi-check" aria-hidden="true"></span>
                Approve
            </button>
        </li>
        <li>
            <button
                type="button"
                onClick="handleDetailPostAction('{% url 'extras:scheduledjob_approval_request_view' pk=record.pk %}', '_deny')"
                class="dropdown-item{% if perms.extras.run_job %} text-danger"{% else %}" disabled{% endif %}
            >
                <span class="mdi mdi-close" aria-hidden="true"></span>
                Deny
            </button>
        </li>
    </ul>
</div>
"""

#
# Approval Workflow
#


class ApprovalWorkflowDefinitionTable(BaseTable):
    """Table for ApprovalWorkflowDefinitionTable list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    actions = ButtonsColumn(ApprovalWorkflowDefinition)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowDefinition
        fields = (
            "pk",
            "name",
            "model_content_type",
        )
        default_columns = (
            "pk",
            "name",
            "model_content_type",
            "actions",
        )


class ApprovalWorkflowStageDefinitionTable(BaseTable):
    """Table for ApprovalWorkflowStageDefinition list view."""

    pk = ToggleColumn()
    approval_workflow_definition = tables.Column(linkify=True)
    name = tables.Column(linkify=True)
    actions = ButtonsColumn(ApprovalWorkflowStageDefinition)

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStageDefinition
        fields = (
            "pk",
            "approval_workflow_definition",
            "sequence",
            "name",
            "min_approvers",
            "denial_message",
            "approver_group",
        )
        default_columns = (
            "pk",
            "approval_workflow_definition",
            "sequence",
            "name",
            "min_approvers",
            "denial_message",
            "approver_group",
            "actions",
        )


class ApprovalWorkflowTable(BaseTable):
    """Table for ApprovalWorkflow list view."""

    pk = ToggleColumn()
    approval_workflow_definition = tables.Column(linkify=True)
    object_under_review_content_type = tables.Column(verbose_name="Object Type Under Review")
    object_under_review = tables.TemplateColumn(
        template_code=APPROVAL_WORKFLOW_OBJECT,
        verbose_name="Object Under Review",
        order_by=["object_under_review_content_type", "object_under_review_object_id"],
    )
    user = tables.TemplateColumn(
        template_code="{% if record.user %}{{record.user}}{% else %}{{ record.user_name }}{% endif %}",
        verbose_name="User",
    )
    current_state = ChoiceFieldColumn()
    actions = ApprovalButtonsColumn(ApprovalWorkflow, buttons=("detail", "changelog"))

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflow
        fields = (
            "pk",
            "object_under_review_content_type",
            "object_under_review",
            "user",
            "current_state",
            "approval_workflow_definition",
        )
        default_columns = (
            "pk",
            "object_under_review_content_type",
            "object_under_review",
            "user",
            "current_state",
            "approval_workflow_definition",
            "actions",
        )


class ApprovalChoiceFieldColumn(ChoiceFieldColumn):
    """
    Render a ChoiceField value just like ChoiceFieldColumn, but only if the record should be rendered.
    Otherwise, render a muted dash.
    """

    def render(self, *, record, bound_column, value):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        if record.should_render_state:
            return super().render(record=record, bound_column=bound_column, value=value)
        return HTML_NONE


class ApprovalWorkflowStageTable(BaseTable):
    """Table for ApprovalWorkflowStage list view."""

    pk = ToggleColumn()
    approval_workflow = tables.Column(linkify=True)
    approval_workflow_stage_definition = tables.Column(linkify=True)
    actions_needed = tables.TemplateColumn(
        template_code="""
        {% if record.remaining_approvals == 1 %}
            {{ record.remaining_approvals }} more approval needed
        {% elif record.remaining_approvals == 0 %}
            <span class="text-secondary">&mdash;</span>
        {% else %}
            {{ record.remaining_approvals }} more approvals needed
        {% endif %}
        """,
        orderable=False,
        verbose_name="Actions Needed",
    )
    state = ApprovalChoiceFieldColumn()
    actions = ApprovalButtonsColumn(
        ApprovalWorkflowStage, buttons=("detail", "changelog", "comment", "approve", "deny")
    )

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStage
        fields = (
            "pk",
            "approval_workflow",
            "approval_workflow_stage_definition",
            "actions_needed",
            "state",
            "decision_date",
        )
        default_columns = (
            "pk",
            "approval_workflow",
            "approval_workflow_stage_definition",
            "actions_needed",
            "state",
            "decision_date",
            "actions",
        )


class ApproverDashboardTable(ApprovalWorkflowStageTable):
    """
    ApprovalWorkflowStageTable modified for the approver dashboard.
    """

    pk = ToggleColumn()
    approval_workflow = tables.TemplateColumn(
        template_code="<a href={{record.approval_workflow.get_absolute_url}}>{{ record.approval_workflow.approval_workflow_definition.name }}</a>",
        verbose_name="Workflow",
    )
    approval_workflow_stage = tables.TemplateColumn(
        template_code="<a href={{record.approval_workflow.get_absolute_url}}>{{ record.approval_workflow_stage_definition.name }}</a>",
        verbose_name="Current Stage",
    )
    approval_workflow__object_under_review_content_type = tables.Column(verbose_name="Object Type Under Review")
    object_under_review = tables.TemplateColumn(
        template_code="<a href={{record.approval_workflow.object_under_review.get_absolute_url }}>{{ record.approval_workflow.object_under_review }}</a>",
        verbose_name="Object Under Review",
        order_by=[
            "approval_workflow__object_under_review_content_type",
            "approval_workflow__object_under_review_object_id",
        ],
    )
    actions = ApprovalButtonsColumn(ApprovalWorkflowStage, buttons=("approve", "comment", "deny"))

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStage
        fields = (
            "pk",
            "approval_workflow__object_under_review_content_type",
            "object_under_review",
            "approval_workflow",
            "approval_workflow_stage",
            "actions_needed",
            "state",
            "decision_date",
        )
        default_columns = (
            "pk",
            "approval_workflow__object_under_review_content_type",
            "object_under_review",
            "approval_workflow",
            "approval_workflow_stage",
            "actions_needed",
            "state",
            "actions",
        )


class RelatedApprovalWorkflowStageTable(ApprovalWorkflowStageTable):
    """
    ApprovalWorkflowStageTable used in the detail view of ApprovalWorkflow detail view.
    """

    approval_workflow_stage = tables.TemplateColumn(
        template_code="<a href={{record.get_absolute_url}}>{{ record.approval_workflow_stage_definition.name }}</a>",
        verbose_name="Stage",
    )
    actions = ApprovalButtonsColumn(ApprovalWorkflowStage, buttons=("approve", "comment", "deny"))

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStage
        fields = (
            "pk",
            "approval_workflow",
            "approval_workflow_stage",
            "actions_needed",
            "state",
            "decision_date",
        )
        default_columns = (
            "pk",
            "approval_workflow",
            "approval_workflow_stage",
            "actions_needed",
            "state",
            "decision_date",
            "actions",
        )


class ApprovalWorkflowStageResponseTable(BaseTable):
    """Table for ApprovalWorkflowStageResponse list view."""

    pk = ToggleColumn()
    state = ChoiceFieldColumn()

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStageResponse
        fields = (
            "pk",
            "approval_workflow_stage",
            "user",
            "comments",
            "state",
        )
        default_columns = (
            "pk",
            "approval_workflow_stage",
            "user",
            "comments",
            "state",
        )

    def render_comments(self, value):
        return render_markdown(value)


class RelatedApprovalWorkflowStageResponseTable(ApprovalWorkflowStageResponseTable):
    """Table for ApprovalWorkflowStageResponse list view."""

    approval_workflow_stage = tables.TemplateColumn(
        template_code="<a href={{record.approval_workflow_stage.get_absolute_url}}>{{ record.approval_workflow_stage.approval_workflow_stage_definition.name }}</a>",
        verbose_name="Stage",
    )

    class Meta(BaseTable.Meta):
        """Meta attributes."""

        model = ApprovalWorkflowStageResponse
        fields = (
            "pk",
            "approval_workflow_stage",
            "user",
            "comments",
            "state",
        )
        default_columns = (
            "pk",
            "approval_workflow_stage",
            "user",
            "comments",
            "state",
            "actions",
        )


def render_template_context_source(context_source):
    """
    Render a Bootstrap-style label for a `TemplateContextSourceChoices` value, with a warning for the insecure source.

    Args:
        context_source (str): The context source (e.g., "insecure", "serialized").

    Returns:
        str: Safe HTML string for a styled label.
    """
    label = TemplateContextSourceChoices.as_dict().get(context_source, f"{context_source} (unrecognized)")
    if context_source == TemplateContextSourceChoices.INSECURE:
        return format_html(
            '<span class="badge bg-warning" title="{}"><span aria-hidden="true" class="mdi mdi-alert me-4"></span>{}'
            "</span>",
            "This template receives model instances and is rendered without applying object permissions, so it can "
            "show data that the user is not permitted to view. Switch to the serialized context source.",
            label,
        )
    return format_html('<span class="badge bg-success">{}</span>', label)


class TemplateContextSourceColumn(tables.Column):
    """Display a `context_source` value with `render_template_context_source()`."""

    def render(self, *, record, bound_column):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        # The `value` that django-tables2 passes for a field with choices is the display label, not the stored value.
        return render_template_context_source(getattr(record, bound_column.name))


class ComputedFieldTable(BaseTable):
    pk = ToggleColumn()
    label = tables.Column(linkify=True)
    context_source = TemplateContextSourceColumn()
    actions = ButtonsColumn(ComputedField)

    class Meta(BaseTable.Meta):
        model = ComputedField
        fields = (
            "pk",
            "label",
            "key",
            "content_type",
            "description",
            "weight",
            "context_source",
            "context_depth",
            "actions",
        )
        default_columns = (
            "pk",
            "label",
            "key",
            "content_type",
            "description",
            "context_source",
            "actions",
        )


class ConfigContextTable(BaseTable):
    pk = ToggleColumn()
    name = tables.LinkColumn()
    owner = tables.LinkColumn(order_by=["owner_content_type", "owner_object_id"])
    is_active = BooleanColumn(verbose_name="Active")
    actions = ButtonsColumn(ConfigContext)

    class Meta(BaseTable.Meta):
        model = ConfigContext
        fields = (
            "pk",
            "name",
            "owner",
            "weight",
            "is_active",
            "description",
            "locations",
            "roles",
            "platforms",
            "cluster_groups",
            "clusters",
            "tenant_groups",
            "tenants",
            "dynamic_groups",
            "actions",
        )
        default_columns = ("pk", "name", "weight", "is_active", "description")


class ConfigContextSchemaTable(BaseTable):
    pk = ToggleColumn()
    name = tables.LinkColumn()
    owner = tables.LinkColumn(order_by=["owner_content_type", "owner_object_id"])
    actions = ButtonsColumn(ConfigContextSchema)

    class Meta(BaseTable.Meta):
        model = ConfigContextSchema
        fields = (
            "pk",
            "name",
            "owner",
            "description",
            "actions",
        )
        default_columns = ("pk", "name", "description", "actions")


class ConfigContextSchemaValidationStateColumn(tables.Column):
    """
    Custom column that validates an instance's context data against a config context schema
    """

    def __init__(self, validator, data_field, *args, **kwargs):
        kwargs.setdefault("orderable", False)
        kwargs.setdefault("accessor", None)
        kwargs.setdefault("exclude_from_export", True)
        kwargs.setdefault("empty_values", ())

        super().__init__(*args, **kwargs)

        self.validator = validator
        self.data_field = data_field

    def render(self, *, record):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        data = getattr(record, self.data_field, None)

        validator = self.validator
        # only call validate if this is a real validator
        if not isinstance(validator, Draft7Validator):
            return render_boolean(False) + format_html('<span class="text-danger"> {}</span>', "No schema available")

        try:
            validator.validate(data)

        except JSONSchemaValidationError as e:
            return render_boolean(False) + format_html('<span class="text-danger"> {}</span>', e.message)
        return render_boolean(True)


class ContactTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    phone = tables.TemplateColumn(PHONE)
    tags = TagColumn(url_name="extras:contact_list")
    actions = ButtonsColumn(Contact)

    class Meta(BaseTable.Meta):
        model = Contact
        fields = (
            "pk",
            "name",
            "phone",
            "email",
            "address",
            "comments",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "phone",
            "email",
            "tags",
            "actions",
        )


class CustomFieldTable(BaseTable):
    pk = ToggleColumn()
    label = tables.Column(linkify=True)
    content_types = ContentTypesColumn(truncate_words=15)
    required = BooleanColumn()

    class Meta(BaseTable.Meta):
        model = CustomField
        fields = (
            "pk",
            "label",
            "key",
            "content_types",
            "type",
            "description",
            "required",
            "default",
            "weight",
        )
        default_columns = (
            "pk",
            "label",
            "key",
            "content_types",
            "type",
            "required",
            "weight",
        )

    def render_description(self, record):
        if record.description:
            return render_markdown(record.description)
        return self.default


class CustomLinkTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    new_window = BooleanColumn()

    class Meta(BaseTable.Meta):
        model = CustomLink
        fields = (
            "pk",
            "name",
            "content_type",
            "text",
            "target_url",
            "weight",
            "group_name",
            "button_class",
            "new_window",
        )
        default_columns = (
            "pk",
            "name",
            "content_type",
            "group_name",
            "weight",
        )


class DynamicGroupTable(BaseTable):
    """Base table for displaying dynamic groups in list view."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    members = tables.Column(accessor="count", verbose_name="Group Members", orderable=False)
    tenant = TenantColumn()
    tags = TagColumn(url_name="extras:dynamicgroup_list")
    actions = ButtonsColumn(DynamicGroup)

    class Meta(BaseTable.Meta):  # pylint: disable=too-few-public-methods
        model = DynamicGroup
        fields = (
            "pk",
            "name",
            "description",
            "content_type",
            "group_type",
            "members",
            "tenant",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "description",
            "content_type",
            "members",
            "actions",
        )

    def render_members(self, value, record):
        """Provide a filtered URL to the group members (if any)."""
        # Only linkify if there are members.
        if not value:
            return value
        return format_html('<a href="{}">{}</a>', record.get_group_members_url(), value)


class DynamicGroupMembershipTable(DynamicGroupTable):
    """Hybrid table for displaying info for both group and membership."""

    description = tables.Column(accessor="group__description")
    members = tables.Column(accessor="group__count", verbose_name="Group Members", orderable=False)

    class Meta(BaseTable.Meta):
        model = DynamicGroupMembership
        fields = (
            "pk",
            "operator",
            "name",
            "weight",
            "members",
            "description",
        )
        exclude = ("content_type", "actions", "group_type")


DESCENDANTS_LINK = """
{% load helpers %}
{% for node, depth in descendants_tree.items %}
    {% if record.pk == node %}
        {% for i in depth|as_range %}
            {% if not forloop.first %}
            <i class="mdi mdi-circle-small"></i>
            {% endif %}
        {% endfor %}
    {% endif %}
{% endfor %}
<a href="{{ record.get_absolute_url }}">{{ record.name }}</a>
"""


OPERATOR_LINK = """
{% load helpers %}
{% for node, depth in descendants_tree.items %}
    {% if record.pk == node %}
        {% for i in depth|as_range %}
            {% if not forloop.first %}
            <i class="mdi mdi-circle-small"></i>
            {% endif %}
        {% endfor %}
    {% endif %}
{% endfor %}
{{ record.get_operator_display }}
"""


class NestedDynamicGroupDescendantsTable(DynamicGroupMembershipTable):
    """
    Subclass of DynamicGroupMembershipTable used in detail views to show parenting hierarchy with dots.
    """

    operator = tables.TemplateColumn(template_code=OPERATOR_LINK)
    name = tables.TemplateColumn(template_code=DESCENDANTS_LINK)

    class Meta(DynamicGroupMembershipTable.Meta):
        pass


ANCESTORS_LINK = """
{% load helpers %}
{% for node in ancestors_tree %}
    {% if node.name == record.name %}
        {% for i in node.depth|as_range %}
            {% if not forloop.first %}
            <i class="mdi mdi-circle-small"></i>
            {% endif %}
        {% endfor %}
    {% endif %}
{% endfor %}
<a href="{{ record.get_absolute_url }}">{{ record.name }}</a>
"""


class NestedDynamicGroupAncestorsTable(DynamicGroupTable):
    """
    Subclass of DynamicGroupTable used in detail views to show parenting hierarchy with dots.
    """

    name = tables.TemplateColumn(template_code=ANCESTORS_LINK)
    actions = ButtonsColumn(DynamicGroup, pk_field="pk", buttons=("edit",))

    class Meta(DynamicGroupTable.Meta):
        fields = ["name", "members", "description", "actions"]
        exclude = ["content_type"]


class SavedViewTable(BaseTable):
    name = tables.Column(linkify=True)
    actions = ButtonsColumn(SavedView)
    is_global_default = BooleanColumn()
    is_shared = BooleanColumn()

    class Meta(BaseTable.Meta):
        model = SavedView
        fields = (
            "name",
            "owner",
            "view",
            "config",
            "is_global_default",
            "is_shared",
            "actions",
        )
        default_columns = (
            "name",
            "owner",
            "view",
            "is_global_default",
            "actions",
        )

    def render_config(self, record):
        if record.config:
            return render_json(record.config, pretty_print=True)
        return self.default


class StaticGroupAssociationTable(BaseTable):
    """Table for list view of `StaticGroupAssociation` objects."""

    pk = ToggleColumn()
    dynamic_group = tables.Column(linkify=True)
    associated_object = tables.Column(
        linkify=True, verbose_name="Associated Object", order_by=["associated_object_type", "associated_object_id"]
    )
    actions = ButtonsColumn(StaticGroupAssociation, buttons=["changelog", "delete"])

    class Meta(BaseTable.Meta):
        model = StaticGroupAssociation
        fields = ["pk", "dynamic_group", "associated_object", "actions"]
        default_columns = ["pk", "dynamic_group", "associated_object", "actions"]


class ExportTemplateTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    owner = tables.LinkColumn(order_by=["owner_content_type", "owner_object_id"])

    class Meta(BaseTable.Meta):
        model = ExportTemplate
        fields = (
            "pk",
            "owner",
            "content_type",
            "name",
            "description",
            "mime_type",
            "file_extension",
        )
        default_columns = (
            "pk",
            "name",
            "content_type",
            "file_extension",
        )


class ExternalIntegrationTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    remote_url = tables.Column()
    http_method = tables.Column()
    secrets_group = tables.Column(linkify=True)
    ca_file_path = tables.Column()
    tags = TagColumn(url_name="extras:externalintegration_list")

    class Meta(BaseTable.Meta):
        model = ExternalIntegration
        fields = (
            "pk",
            "name",
            "remote_url",
            "http_method",
            "secrets_group",
            "verify_ssl",
            "timeout",
            "ca_file_path",
            "tags",
        )
        default_columns = (
            "pk",
            "name",
            "remote_url",
            "http_method",
            "secrets_group",
            "verify_ssl",
            "timeout",
            "tags",
        )


class GitRepositoryTable(BaseTable):
    pk = ToggleColumn()
    name = tables.LinkColumn()
    remote_url = tables.Column(verbose_name="Remote URL")
    secrets_group = tables.Column(linkify=True)
    last_sync_time = tables.DateTimeColumn(empty_values=(), short=True, verbose_name="Sync Time", orderable=False)

    last_sync_user = tables.Column(empty_values=(), verbose_name="Sync By", orderable=False)

    class JobResultColumn(tables.TemplateColumn):
        def render(self, record, table, value, bound_column, **kwargs):
            if hasattr(table, "context"):
                if str(record.pk) in table.context.get("job_results", {}):
                    table.context.update({"result": table.context["job_results"][str(record.pk)]})
                else:
                    table.context.update({"result": None})
            return super().render(record, table, value, bound_column, **kwargs)

    last_sync_status = JobResultColumn(
        template_name="extras/inc/job_label.html", verbose_name="Sync Status", orderable=False
    )
    provides = tables.TemplateColumn(GITREPOSITORY_PROVIDES, orderable=False)
    actions = ButtonsColumn(GitRepository, prepend_template=GITREPOSITORY_BUTTONS)

    class Meta(BaseTable.Meta):
        model = GitRepository
        fields = (
            "pk",
            "name",
            "slug",
            "remote_url",
            "branch",
            "secrets_group",
            "provides",
            "last_sync_time",
            "last_sync_user",
            "last_sync_status",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "remote_url",
            "branch",
            "provides",
            "last_sync_status",
            "actions",
        )

    def render_last_sync_time(self, record):
        if hasattr(self, "context"):
            if str(record.pk) in self.context.get("job_results", {}):
                return self.context["job_results"][str(record.pk)].date_done
        return self.default

    def render_last_sync_user(self, record):
        if hasattr(self, "context"):
            if str(record.pk) in self.context.get("job_results", {}):
                user = self.context["job_results"][str(record.pk)].user
                return user
        return self.default


class GitRepositoryBulkTable(BaseTable):
    pk = ToggleColumn()
    name = tables.LinkColumn()
    remote_url = tables.Column(verbose_name="Remote URL")
    secrets_group = tables.Column(linkify=True)
    provides = tables.TemplateColumn(GITREPOSITORY_PROVIDES)

    class Meta(BaseTable.Meta):
        model = GitRepository
        fields = (
            "pk",
            "name",
            "remote_url",
            "branch",
            "secrets_group",
            "provides",
        )


class GraphQLQueryTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)

    class Meta(BaseTable.Meta):
        model = GraphQLQuery
        fields = (
            "pk",
            "name",
        )


class ImageAttachmentTable(BaseTable):
    pk = ToggleColumn()
    name = tables.TemplateColumn(template_code=IMAGEATTACHMENT_NAME, verbose_name="Name")
    size = tables.TemplateColumn(template_code=IMAGEATTACHMENT_SIZE)
    created = tables.DateTimeColumn()
    actions = ButtonsColumn(ImageAttachment, buttons=("edit", "delete"))

    class Meta(BaseTable.Meta):
        model = ImageAttachment
        fields = ("pk", "name", "size", "created", "actions")
        orderable = False


def log_object_link(value, record):
    return record.absolute_url or None


def log_entry_color_css(record):
    if record.log_level.lower() in ("failure", "error", "critical"):
        return "table-danger"
    return "table-" + record.log_level.lower()


class JobTable(BaseTable):
    pk = ToggleColumn()
    # grouping is used to, well, group the Jobs, so it isn't a column of its own.
    name = tables.Column(
        attrs={"a": {"class": "job_run d-inline-flex gap-2 align-items-start", "title": "Run/Schedule"}},
        linkify=lambda record, table: table.get_row_url(record),
    )
    source_version = tables.Column(orderable=False)
    installed = BooleanColumn()
    enabled = BooleanColumn()
    has_sensitive_variables = BooleanColumn()
    console_log_default = BooleanColumn()
    description = tables.Column(accessor="description_first_line")
    dryrun_default = BooleanColumn()
    hidden = BooleanColumn()
    read_only = BooleanColumn()
    is_job_hook_receiver = BooleanColumn()
    is_job_button_receiver = BooleanColumn()
    supports_dryrun = BooleanColumn()
    soft_time_limit = tables.Column()
    time_limit = tables.Column()
    default_job_queue = tables.Column(linkify=True)
    job_queues_count = LinkedCountColumn(
        viewname="extras:jobqueue_list", url_params={"jobs": "pk"}, verbose_name="Job Queues"
    )
    last_run = tables.TemplateColumn(
        accessor="latest_result",
        template_code="""
            {% if value %}
                {{ value.date_created|date:"SHORT_DATETIME_FORMAT" }} by {{ value.user }}
            {% else %}
                <span class="text-secondary">Never</span>
            {% endif %}
        """,
        linkify=lambda value: value.get_absolute_url() if value else None,
    )
    last_status = tables.TemplateColumn(
        template_code="{% include 'extras/inc/job_label.html' with result=record.latest_result %}",
    )
    tags = TagColumn(url_name="extras:job_list")
    actions = ButtonsColumn(JobModel, prepend_template=JOB_BUTTONS)

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        self._runnable_ids = None
        row_attrs = dict(kwargs.pop("row_attrs", None) or {})
        row_attrs.update(
            {
                "class": lambda record: (
                    f"collapseme-{slugify(record.grouping)} collapse show nb-transition-none"
                    + (" disabled" if not self.get_row_url(record) else "")
                ),
                "aria-disabled": lambda record: "true" if not self.get_row_url(record) else None,
                "style": lambda record: (
                    "--bs-table-color: var(--bs-secondary-color);" if not self.get_row_url(record) else None
                ),
            }
        )
        super().__init__(*args, user=user, row_attrs=row_attrs, **kwargs)

    def before_render(self, request):
        super().before_render(request)
        if self.user != request.user:
            self.user = request.user
            self._runnable_ids = None

    def get_row_url(self, record):
        """Use the same Run/Schedule destination and object permissions in every Job table."""
        if not record.runnable or self.user is None:
            return None
        if self._runnable_ids is None:
            self._runnable_ids = set(
                JobModel.objects.restrict(self.user, "run")
                .filter(pk__in=[job.pk for job in self.data.data])
                .values_list("pk", flat=True)
            )
        if record.pk in self._runnable_ids:
            return reverse("extras:job_run", kwargs={"pk": record.pk})
        return None

    def render_description(self, value, record):
        return format_html(
            '<div class="nb-rendered-markdown{}">{}</div>',
            " text-body-secondary" if not self.get_row_url(record) else "",
            render_markdown(value),
        )

    def render_name(self, value, record):
        runnable = bool(self.get_row_url(record))
        return format_html(
            '<span class="d-inline-flex column-gap-10 align-items-start{}" style="{}">'
            '<span class="btn btn-primary btn-sm p-2 rounded-circle flex-shrink-0{}" aria-hidden="true">'
            '<span class="mdi mdi-play"></span></span>{}</span>',
            "" if runnable else " text-body-secondary",
            "" if runnable else "cursor: not-allowed",
            "" if runnable else " disabled",
            value,
        )

    def render_source_version(self, value):
        """Abbreviate Git commit hashes to their familiar short form, with the full hash as hover text."""
        if re.fullmatch(r"[0-9a-fA-F]{20,}", value):
            return format_html('<span title="{}">{}</span>', value, value[:7])
        return value

    class Meta(BaseTable.Meta):
        model = JobModel
        orderable = False
        fields = (
            "pk",
            "name",
            "source_version",
            "installed",
            "enabled",
            "has_sensitive_variables",
            "console_log_default",
            "description",
            "dryrun_default",
            "hidden",
            "read_only",
            "is_job_hook_receiver",
            "is_job_button_receiver",
            "supports_dryrun",
            "soft_time_limit",
            "time_limit",
            "default_job_queue",
            "job_queues_count",
            "last_run",
            "last_status",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "enabled",
            "description",
            "last_run",
            "last_status",
            "actions",
        )


class JobHookTable(BaseTable):
    pk = ToggleColumn()
    enabled = BooleanColumn()
    name = tables.Column(linkify=True)
    content_types = tables.TemplateColumn(WEBHOOK_CONTENT_TYPES)
    job = tables.Column(linkify=True)

    class Meta(BaseTable.Meta):
        model = JobHook
        fields = (
            "pk",
            "name",
            "content_types",
            "job",
            "enabled",
            "type_create",
            "type_update",
            "type_delete",
        )
        default_columns = (
            "pk",
            "name",
            "content_types",
            "job",
            "enabled",
        )


class JobLogEntryTable(BaseTable):
    created = tables.DateTimeColumn(verbose_name="Time", format="Y-m-d H:i:s.u")
    grouping = tables.Column()
    log_level = tables.Column(
        verbose_name="Level",
        attrs={"td": {"class": "text-nowrap report-stats"}},
    )
    log_object = tables.Column(verbose_name="Object", linkify=log_object_link)
    message = tables.Column(
        attrs={"td": {"class": "nb-rendered-markdown"}},
    )

    def render_log_level(self, value):
        log_level = value.lower()
        # The css is bg-danger for failure items.
        if log_level in ["failure", "error", "critical"]:
            log_level = "danger"
        elif log_level == "debug":
            log_level = "secondary"

        return format_html('<label class="badge bg-{}">{}</label>', log_level, value)

    def render_message(self, value):
        return render_markdown(value)

    class Meta(BaseTable.Meta):
        model = JobLogEntry
        fields = ("created", "grouping", "log_level", "log_object", "message")
        default_columns = ("created", "grouping", "log_level", "log_object", "message")
        row_attrs = {
            "class": log_entry_color_css,
        }
        attrs = {
            "class": "table table-hover nb-table-headings",
            "id": "logs",
        }


class JobQueueTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    tenant = TenantColumn()
    jobs_count = LinkedCountColumn(viewname="extras:job_list", url_params={"job_queues": "pk"}, verbose_name="Jobs")

    class Meta(BaseTable.Meta):
        model = JobQueue
        fields = (
            "pk",
            "name",
            "queue_type",
            "tenant",
            "jobs_count",
            "description",
        )
        default_columns = (
            "pk",
            "name",
            "queue_type",
            "tenant",
            "jobs_count",
            "description",
        )


class JobResultTable(BaseTable):
    pk = ToggleColumn()
    job_model = tables.Column(linkify=True)
    date_created = tables.DateTimeColumn(linkify=True, short=True)
    date_started = tables.DateTimeColumn(linkify=True, short=True)
    date_done = tables.DateTimeColumn(linkify=True, short=True)
    date_canceled = tables.DateTimeColumn(linkify=True, short=True)
    status = tables.TemplateColumn(
        template_code="{% include 'extras/inc/job_label.html' with result=record %}",
    )
    summary = tables.Column(
        empty_values=(),
        verbose_name="Summary",
        orderable=False,
        attrs={"td": {"class": "text-nowrap report-stats"}},
    )
    scheduled_job = tables.Column(
        linkify=True,
        verbose_name="Scheduled Job",
    )
    duration = tables.Column(orderable=False)
    actions = ButtonsColumn(JobResult, buttons=("detail",), prepend_template=JOB_RESULT_BUTTONS)
    console_log = BooleanColumn(order_by=("celery_kwargs__nautobot_job_console_log",))
    queue_name = tables.Column(accessor="queue", verbose_name="Queue Name", order_by=("celery_kwargs__queue",))
    cancel_type = tables.TemplateColumn(
        template_code="{% include 'extras/inc/job_cancel_label.html' with result=record %}",
        verbose_name="Cancel Type",
    )

    def render_summary(self, record):
        """
        Define custom rendering for the summary column.
        """
        # The *_log_count attributes will be calculated and updated at the end of a Job run when JobResult is saved.
        # If the values are not present due to a running Job or are missing in any field, skip display.
        if record.status not in JobResultStatusChoices.READY_STATES or None in [
            record.debug_log_count,
            record.success_log_count,
            record.info_log_count,
            record.warning_log_count,
            record.error_log_count,
        ]:
            return ""

        return format_html(
            """<label class="badge bg-secondary">{}</label>
            <label class="badge bg-success">{}</label>
            <label class="badge bg-info">{}</label>
            <label class="badge bg-warning">{}</label>
            <label class="badge bg-danger">{}</label>""",
            record.debug_log_count,
            record.success_log_count,
            record.info_log_count,
            record.warning_log_count,
            record.error_log_count,
        )

    class Meta(BaseTable.Meta):
        model = JobResult
        fields = (
            "pk",
            "date_created",
            "date_started",
            "date_done",
            "date_canceled",
            "canceled_by",
            "name",
            "job_model",
            "scheduled_job",
            "duration",
            "user",
            "status",
            "summary",
            "actions",
            "console_log",
            "queue_name",
        )
        default_columns = (
            "pk",
            "date_created",
            "name",
            "job_model",
            "user",
            "status",
            "summary",
            "actions",
        )


class JobButtonTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    job = tables.Column(linkify=True)
    enabled = BooleanColumn()
    confirmation = BooleanColumn()
    content_types = ContentTypesColumn(truncate_words=15)

    class Meta(BaseTable.Meta):
        model = JobButton
        fields = (
            "pk",
            "name",
            "content_types",
            "text",
            "job",
            "enabled",
            "group_name",
            "weight",
            "button_class",
            "confirmation",
        )
        default_columns = (
            "pk",
            "name",
            "content_types",
            "group_name",
            "weight",
            "job",
            "enabled",
            "confirmation",
        )


#
# Metadata
#


class MetadataTypeTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    content_types = ContentTypesColumn(truncate_words=15)
    actions = ButtonsColumn(MetadataType)

    class Meta(BaseTable.Meta):
        model = MetadataType
        fields = (
            "pk",
            "name",
            "description",
            "content_types",
            "data_type",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "content_types",
            "data_type",
            "actions",
        )


class MetadataChoiceTable(BaseTable):
    value = tables.Column()
    weight = tables.Column()

    class Meta(BaseTable.Meta):
        model = MetadataChoice
        fields = ("value", "weight")


class ObjectMetadataTable(BaseTable):
    pk = ToggleColumn()
    # NOTE: there is no identity column in this table; this is intentional as we have no detail view for ObjectMetadata
    metadata_type = tables.Column(linkify=True)
    assigned_object = tables.TemplateColumn(
        template_code=ASSIGNED_OBJECT, verbose_name="Assigned object", orderable=False
    )
    # This is needed so that render_value method below does not skip itself
    # when metadata_type.data_type is TYPE_CONTACT_TEAM and we need it to display either contact or team
    value = tables.Column(empty_values=[], order_by=("_value",))
    actions = ButtonsColumn(ObjectMetadata)

    class Meta(BaseTable.Meta):
        model = ObjectMetadata
        fields = (
            "pk",
            "assigned_object",
            "metadata_type",
            "scoped_fields",
            "value",
            "actions",
        )
        default_columns = (
            "pk",
            "assigned_object",
            "scoped_fields",
            "value",
            "metadata_type",
            "actions",
        )

    def render_scoped_fields(self, value):
        if not value:
            return "(all fields)"
        return format_html_join(", ", "<code>{}</code>", ([v] for v in sorted(value)))

    def render_value(self, record):
        # Delegate to the model so URL/Markdown/JSON/Boolean/MultiSelect/Contact-Team rendering
        # stays consistent between the list table and the detail panel.
        display = record.get_value_display()
        return display if display is not None else record.value


#
# Notes
#


class NoteTable(BaseTable):
    actions = ButtonsColumn(Note)
    created = tables.DateTimeColumn(linkify=True)
    last_updated = tables.DateTimeColumn()
    note = tables.Column()

    class Meta(BaseTable.Meta):
        model = Note
        fields = ("created", "last_updated", "note", "user_name", "actions")

    def render_note(self, value):
        return render_markdown(value)


#
# ScheduledJobs
#


class ScheduledJobTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    job_model = tables.Column(verbose_name="Job", linkify=True)
    enabled = BooleanColumn()
    state = tables.TemplateColumn(
        template_code="{% include 'extras/inc/scheduled_job_label.html' with scheduled_job=record %}",
    )
    interval = tables.Column(verbose_name="Execution Type")
    start_time = tables.DateTimeColumn(verbose_name="First Run", short=True)
    last_run_at = tables.DateTimeColumn(verbose_name="Most Recent Run", short=True)
    crontab = tables.Column()
    total_run_count = tables.Column(verbose_name="Total Run Count")
    actions = ButtonsColumn(ScheduledJob, buttons=("delete",), prepend_template=SCHEDULED_JOB_BUTTONS)
    approval_state = tables.Column(empty_values=[], orderable=False)

    def render_approval_state(self, record):
        workflow = record.associated_approval_workflows.first()
        if workflow is not None:
            return format_html('<a href="{}">{}</a>', record.get_approval_workflow_url(), workflow.current_state)
        return HTML_NONE

    class Meta(BaseTable.Meta):
        model = ScheduledJob
        fields = (
            "pk",
            "name",
            "total_run_count",
            "job_model",
            "approval_state",
            "interval",
            "start_time",
            "last_run_at",
            "crontab",
            "time_zone",
            "actions",
            "state",
        )
        default_columns = (
            "pk",
            "name",
            "job_model",
            "enabled",
            "approval_state",
            "interval",
            "last_run_at",
            "actions",
            "state",
        )


class ScheduledJobApprovalQueueTable(BaseTable):
    name = tables.LinkColumn(viewname="extras:scheduledjob_approval_request_view", args=[tables.A("pk")])
    job_model = tables.Column(verbose_name="Job", linkify=True)
    interval = tables.Column(verbose_name="Execution Type")
    start_time = tables.Column(verbose_name="Requested")
    user = tables.Column(verbose_name="Requestor")
    actions = tables.TemplateColumn(
        SCHEDULED_JOB_APPROVAL_QUEUE_BUTTONS,
        attrs={
            "td": {"class": "d-print-none text-end text-nowrap nb-actions nb-w-0"},
            "tf": {"class": "nb-w-0"},
            "th": {"class": "nb-actionable nb-w-0"},
        },
    )

    class Meta(BaseTable.Meta):
        model = ScheduledJob
        fields = ("name", "job_model", "interval", "user", "start_time", "actions")


class ObjectChangeTable(BaseTable):
    time = tables.DateTimeColumn(linkify=True, short=True)
    action = ChoiceFieldColumn()
    changed_object_type = tables.Column(verbose_name="Type")
    object_repr = tables.TemplateColumn(template_code=OBJECTCHANGE_OBJECT, verbose_name="Object")
    request_id = tables.TemplateColumn(template_code=OBJECTCHANGE_REQUEST_ID, verbose_name="Request ID")

    class Meta(BaseTable.Meta):
        model = ObjectChange
        fields = (
            "time",
            "user_name",
            "action",
            "changed_object_type",
            "object_repr",
            "request_id",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only prefetch if all content types are valid
        if all(ct.model_class() is not None for ct in ContentType.objects.all()):
            self.add_conditional_prefetch("object_repr", "changed_object")
        else:
            error_message = dedent("""\
                            One or more ContentType entries in the database are invalid.
                            This will likely cause performance degradation when viewing the Object Change log.
                            An administrator can follow these steps to resolve common issues:
                             - Run `nautobot-server remove_stale_contenttypes`
                             - Run `nautobot-server migrate <app_label> zero` for any app labels which no longer exist
                             - Manually dropping tables for any models which have been removed from Nautobot or its plugins from your database
                             - Run ```
                                    from django.contrib.contenttypes.models import ContentType
                                    qs = ContentType.objects.filter(
                                        app_label__in=[
                                            "<app_label_of_removed_plugin_1>",
                                            "<app_label_of_removed_plugin_2>",
                                        ]
                                    ) | ContentType.objects.filter(model__icontains="<name_of_removed_model_1>")
                                    # Review the queryset before running delete
                                    qs.delete()
                                   ```
                            Please ensure you fully understand the implications of these actions before proceeding.
                            """)
            logger.warning(error_message)


#
# Archived log models
#


class ArchivedJobLogEntryTable(JobLogEntryTable):
    pk = None

    class Meta(JobLogEntryTable.Meta):
        model = ArchivedJobLogEntry


class ArchivedJobResultTable(JobResultTable):
    pk = None
    canceled_by = None
    job_model = None
    scheduled_job = None
    user = None
    actions = ButtonsColumn(ArchivedJobResult, buttons=("detail",), prepend_template=ARCHIVEDJOBRESULT_BUTTONS)

    class Meta(JobResultTable.Meta):
        model = ArchivedJobResult
        fields = (
            "date_created",
            "date_started",
            "date_done",
            "date_canceled",
            "name",
            "duration",
            "user_name",
            "status",
            "summary",
            "console_log",
            "queue_name",
            "actions",
        )
        default_columns = (
            "date_created",
            "name",
            "user_name",
            "status",
            "summary",
            "actions",
        )


class ArchivedChangedObjectColumn(tables.Column):
    """
    Render `object_repr`, linked to the object derived from `changed_object_type_id` and `changed_object_id`, if found.
    """

    def render(self, record, table):  # pylint: disable=arguments-differ  # tables2 varies its kwargs
        url = table.changed_object_urls.get((record.changed_object_type_id, record.changed_object_id))
        if url:
            return format_html('<a href="{}">{}</a>', url, record.object_repr)
        return record.object_repr


class ArchivedObjectChangeTable(BaseTable):
    time = tables.DateTimeColumn(linkify=True, short=True)
    action = ChoiceFieldColumn()
    # Not orderable because it isn't a real FK, so it would order by `content_type_id` instead of by ContentType order.
    changed_object_type = tables.Column(verbose_name="Type", orderable=False)
    object_repr = ArchivedChangedObjectColumn(verbose_name="Object")
    request_id = tables.TemplateColumn(template_code=ARCHIVEDOBJECTCHANGE_REQUEST_ID, verbose_name="Request ID")

    class Meta(BaseTable.Meta):
        model = ArchivedObjectChange
        fields = (
            "time",
            "user_name",
            "action",
            "changed_object_type",
            "object_repr",
            "request_id",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._changed_object_urls = None

    @property
    def changed_object_urls(self):
        """Reusable property mapping each row's (changed_object_type_id, changed_object_id) to its object URL."""
        if self._changed_object_urls is None:
            rows = self.paginated_rows
            self._changed_object_urls = resolve_object_urls(
                (record.changed_object_type_id, record.changed_object_id)
                for record in (getattr(row, "record", row) for row in rows)
            )

        return self._changed_object_urls


#
# Relationship
#


class RelationshipTable(BaseTable):
    pk = ToggleColumn()
    label = tables.Column(linkify=True)
    actions = ButtonsColumn(Relationship, buttons=("edit", "delete"))

    class Meta(BaseTable.Meta):
        model = Relationship
        fields = (
            "pk",
            "label",
            "description",
            "type",
            "source_type",
            "destination_type",
            "actions",
            "required_on",
        )


class RelationshipAssociationTable(BaseTable):
    pk = ToggleColumn()
    actions = ButtonsColumn(RelationshipAssociation, buttons=("delete",))
    relationship = tables.Column(linkify=True)

    source_type = tables.Column()
    source = tables.Column(linkify=True, orderable=False, accessor="get_source", default="unknown")

    destination_type = tables.Column()
    destination = tables.Column(linkify=True, orderable=False, accessor="get_destination", default="unknown")

    class Meta(BaseTable.Meta):
        model = RelationshipAssociation
        fields = (
            "pk",
            "relationship",
            "source_type",
            "source",
            "destination_type",
            "destination",
            "actions",
        )
        default_columns = ("pk", "relationship", "source", "destination", "actions")


#
# Role
#


class RoleTable(BaseTable):
    """Table for list view of `Role` objects."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    color = ColorColumn()
    actions = ButtonsColumn(Role)
    content_types = ContentTypesColumn(truncate_words=15)

    class Meta(BaseTable.Meta):
        model = Role
        fields = ["pk", "name", "color", "weight", "content_types", "description", "actions"]


class RoleTableMixin(BaseTable):
    """Mixin to add a `role` field to a table."""

    role = ColoredLabelColumn()


#
# Secrets
#


class SecretTable(BaseTable):
    """Table for list view of `Secret` objects."""

    pk = ToggleColumn()
    name = tables.LinkColumn()
    tags = TagColumn(url_name="extras:secret_list")
    actions = ButtonsColumn(Secret)

    class Meta(BaseTable.Meta):
        model = Secret
        fields = (
            "pk",
            "name",
            "provider",
            "description",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "provider",
            "description",
            "tags",
            "actions",
        )

    def render_provider(self, value):
        return registry["secrets_providers"][value].name if value in registry["secrets_providers"] else value


class SecretsGroupTable(BaseTable):
    """Table for list view of `SecretsGroup` objects."""

    pk = ToggleColumn()
    name = tables.LinkColumn()
    actions = ButtonsColumn(SecretsGroup)

    class Meta(BaseTable.Meta):
        model = SecretsGroup
        fields = (
            "pk",
            "name",
            "description",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "description",
            "actions",
        )


class SecretsGroupAssociationTable(BaseTable):
    secret = tables.Column(linkify=True)

    class Meta:
        model = SecretsGroupAssociation
        fields = ("access_type", "secret_type", "secret")
        default_columns = ("access_type", "secret_type", "secret")
        # Avoid extra UI clutter
        attrs = {"class": "table table-condensed"}


#
# Custom statuses
#


class StatusTable(BaseTable):
    """Table for list view of `Status` objects."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    color = ColorColumn()
    actions = ButtonsColumn(Status)
    content_types = ContentTypesColumn(truncate_words=15)

    class Meta(BaseTable.Meta):
        model = Status
        fields = ["pk", "name", "color", "content_types", "description", "actions"]


class StatusTableMixin(BaseTable):
    """Mixin to add a `status` field to a table."""

    status = ColoredLabelColumn()


class TagTable(BaseTable):
    pk = ToggleColumn()
    name = tables.LinkColumn(viewname="extras:tag", args=[Accessor("pk")])
    color = ColorColumn()
    content_types = ContentTypesColumn(truncate_words=15)
    actions = ButtonsColumn(Tag)

    class Meta(BaseTable.Meta):
        model = Tag
        fields = (
            "pk",
            "name",
            "items",
            "color",
            "content_types",
            "description",
            "actions",
        )


class TaggedItemTable(BaseTable):
    content_object = tables.TemplateColumn(template_code=TAGGED_ITEM, orderable=False, verbose_name="Object")
    content_type = tables.Column(verbose_name="Type")

    class Meta(BaseTable.Meta):
        model = TaggedItem
        fields = ("content_object", "content_type")


class TeamTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    phone = tables.TemplateColumn(PHONE)
    tags = TagColumn(url_name="extras:team_list")
    actions = ButtonsColumn(Team)

    class Meta(BaseTable.Meta):
        model = Team
        fields = (
            "pk",
            "name",
            "phone",
            "email",
            "address",
            "comments",
            "tags",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "phone",
            "email",
            "tags",
            "actions",
        )


class WebhookTable(BaseTable):
    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    content_types = tables.TemplateColumn(WEBHOOK_CONTENT_TYPES)
    enabled = BooleanColumn()
    type_create = BooleanColumn()
    type_update = BooleanColumn()
    type_delete = BooleanColumn()
    ssl_verification = BooleanColumn()
    actions = ButtonsColumn(Webhook)

    class Meta(BaseTable.Meta):
        model = Webhook
        fields = (
            "pk",
            "name",
            "content_types",
            "payload_url",
            "http_content_type",
            "http_method",
            "enabled",
            "type_create",
            "type_update",
            "type_delete",
            "ssl_verification",
            "ca_file_path",
            "actions",
        )
        default_columns = (
            "pk",
            "name",
            "content_types",
            "payload_url",
            "http_content_type",
            "enabled",
            "actions",
        )


class AssociatedContactsTable(StatusTableMixin, RoleTableMixin, BaseTable):
    pk = ToggleColumn()
    contact_type = tables.TemplateColumn(
        CONTACT_OR_TEAM_ICON,
        verbose_name="Type",
        attrs={"td": {"style": "width:20px;"}},
    )
    name = tables.TemplateColumn(CONTACT_OR_TEAM, verbose_name="Name")
    contact_or_team_phone = tables.TemplateColumn(PHONE, accessor="contact_or_team__phone", verbose_name="Phone")
    contact_or_team_email = tables.TemplateColumn(EMAIL, accessor="contact_or_team__email", verbose_name="E-Mail")
    actions = ButtonsColumn(model=ContactAssociation, buttons=("edit", "delete"))

    class Meta(BaseTable.Meta):
        model = ContactAssociation
        fields = (
            "pk",
            "contact_type",
            "name",
            "status",
            "role",
            "contact_or_team_phone",
            "contact_or_team_email",
            "actions",
        )
        default_columns = [
            "pk",
            "contact_type",
            "name",
            "status",
            "role",
            "contact_or_team_phone",
            "contact_or_team_email",
            "actions",
        ]
        orderable = False


class ContactAssociationTable(StatusTableMixin, RoleTableMixin, BaseTable):
    associated_object_type = tables.Column(verbose_name="Object Type")
    associated_object = tables.Column(
        linkify=True, verbose_name="Object", order_by=["associated_object_type", "associated_object_id"]
    )

    class Meta(BaseTable.Meta):
        model = ContactAssociation
        fields = ("role", "status", "associated_object_type", "associated_object")
