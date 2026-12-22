import logging

from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.validators import UniqueTogetherValidator
from timezone_field.rest_framework import TimeZoneSerializerField

from nautobot.core.api import (
    BaseModelSerializer,
    ChoiceField,
    ContentTypeField,
    CustomFieldModelSerializerMixin,
    NautobotModelSerializer,
    NotesSerializerMixin,
    RelationshipModelSerializerMixin,
    ValidatedModelSerializer,
)
from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.api.fields import GroupField
from nautobot.core.api.serializers import PolymorphicProxySerializer
from nautobot.core.api.utils import (
    get_nested_serializer_depth,
    nested_serializers_for_models,
    return_nested_serializer_data_based_on_depth,
)
from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.core.models.utils import get_all_concrete_models
from nautobot.dcim.api.serializers import (
    DeviceSerializer,
    LocationSerializer,
    RackSerializer,
)
from nautobot.extras import choices, models
from nautobot.extras.api.mixins import (
    TaggedModelSerializerMixin,
)
from nautobot.extras.choices import (
    ComputedFieldTypeChoices,
    CustomFieldFilterLogicChoices,
    CustomFieldTypeChoices,
    JobExecutionType,
    JobResultStatusChoices,
    ObjectChangeActionChoices,
    ScheduledJobStateChoices,
)
from nautobot.extras.conditions.forms import messages_for_fields_not_offered
from nautobot.extras.datasources import get_datasource_content_choices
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
    CustomFieldChoice,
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
    JobButton,
    JobHook,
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
from nautobot.extras.models.fields import CONDITIONS_HELP_TEXT
from nautobot.extras.models.mixins import NotesMixin
from nautobot.extras.utils import (
    ChangeLoggedModelsQuery,
    FeatureQuery,
    RoleModelsQuery,
    TaggableClassesQuery,
    user_can_replace_global_default_saved_view,
)
from nautobot.users.api.serializers import UserSerializer

from .fields import MultipleChoiceJSONField

#
# Mixins and Base Classes
#

logger = logging.getLogger(__name__)

#
# Approval Workflows
#


class ApprovalWorkflowDefinitionSerializer(NautobotModelSerializer):
    """ApprovalWorkflowDefinition Serializer."""

    model_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("approval_workflows").get_query()).order_by(
            "app_label", "model"
        ),
    )

    class Meta:
        """Meta attributes."""

        model = ApprovalWorkflowDefinition
        fields = "__all__"


class ApprovalWorkflowStageDefinitionSerializer(NautobotModelSerializer):
    """ApprovalWorkflowStageDefinition Serializer."""

    approver_group = GroupField(
        queryset=Group.objects.all(),
        help_text="The group that will be assigned to approve this stage.",
    )

    class Meta:
        """Meta attributes."""

        model = ApprovalWorkflowStageDefinition
        fields = "__all__"


class ApprovalWorkflowSerializer(NautobotModelSerializer):
    """ApprovalWorkflow Serializer."""

    object_under_review_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("approval_workflows").get_query()).order_by(
            "app_label", "model"
        ),
    )
    decision_date = serializers.DateTimeField(read_only=True, allow_null=True)

    class Meta:
        """Meta attributes."""

        model = ApprovalWorkflow
        fields = "__all__"
        # The workflow state must only be derived from its stages (or the cancel action).
        read_only_fields = ["current_state"]


class ApprovalWorkflowStageResponseSerializer(ValidatedModelSerializer):
    """Nested read representer for ApprovalWorkflowStageResponse; not exposed as its own endpoint."""

    user = serializers.SerializerMethodField()

    @extend_schema_field(UserSerializer)
    def get_user(self, obj):
        if obj.user is None:
            return None
        try:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.user, "user")
        except SerializerNotFound:
            return None

    class Meta:
        """Meta attributes."""

        model = ApprovalWorkflowStageResponse
        fields = [
            "id",
            "user",
            "comments",
            "state",
            "last_updated",
        ]
        read_only_fields = ["user", "state"]


class ApprovalWorkflowStageSerializer(NautobotModelSerializer):
    """ApprovalWorkflowStage Serializer."""

    decision_date = serializers.DateTimeField(read_only=True, allow_null=True)
    responses = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(ApprovalWorkflowStageResponseSerializer(many=True))
    def get_responses(self, obj):
        """Read-only nested responses, filtered by `view` permission like the UI panel."""
        request = self.context.get("request")
        if request is None:
            return None
        queryset = ApprovalWorkflowStageResponse.objects.filter(approval_workflow_stage=obj).restrict(
            request.user, "view"
        )
        return ApprovalWorkflowStageResponseSerializer(queryset, many=True, context=self.context).data

    def validate(self, attrs):
        """Prevent moving an existing stage to a different workflow or stage definition."""
        if self.instance is not None:
            for field_name in ("approval_workflow", "approval_workflow_stage_definition"):
                if field_name in attrs and attrs[field_name] != getattr(self.instance, field_name):
                    raise serializers.ValidationError({field_name: "This field cannot be changed once set."})
        return super().validate(attrs)

    class Meta:
        """Meta attributes."""

        model = ApprovalWorkflowStage
        fields = "__all__"
        # The stage state must only be derived from approval responses (see the approve/deny actions).
        read_only_fields = ["state"]


#
# Computed Fields
#


class ComputedFieldSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("custom_fields").get_query()).order_by("app_label", "model"),
    )
    output_type = ChoiceField(choices=ComputedFieldTypeChoices, required=False)

    class Meta:
        model = ComputedField
        fields = "__all__"


#
# Condition presets
#


class ConditionPresetParameterChoiceSerializer(serializers.Serializer):
    """One value a `choice` preset parameter accepts."""

    value = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)


class ConditionPresetParameterSerializer(serializers.Serializer):
    """One parameter a condition preset takes from the user."""

    name = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    kind = serializers.CharField(read_only=True)
    required = serializers.BooleanField(read_only=True)
    multiple = serializers.BooleanField(read_only=True)
    help_text = serializers.CharField(read_only=True)
    choices = ConditionPresetParameterChoiceSerializer(many=True, read_only=True, required=False)


class ConditionPresetSerializer(serializers.Serializer):
    """Serializer used for responses from the condition preset catalog endpoint."""

    preset = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True)
    parameters = ConditionPresetParameterSerializer(many=True, read_only=True)
    example = serializers.JSONField(read_only=True, required=False)


#
# Conditions
#


CONDITION_ROW_SCHEMA = {
    "oneOf": [
        {
            "type": "object",
            "required": ["type", "preset"],
            "properties": {
                "type": {"type": "string", "enum": ["preset"]},
                "preset": {"type": "string", "description": "A `preset` key from `/api/extras/condition-presets/`."},
                "values": {"type": "object", "description": "One entry per parameter the preset declares."},
                "negate": {"type": "boolean", "default": False},
            },
        },
        {
            "type": "object",
            "required": ["type", "source"],
            "properties": {
                "type": {"type": "string", "enum": ["expression"]},
                "source": {"type": "string", "description": "A bare Jinja2 expression, not a template."},
                "negate": {"type": "boolean", "default": False},
            },
        },
    ],
}


@extend_schema_field({"type": "array", "items": CONDITION_ROW_SCHEMA})
class ConditionsSerializerField(serializers.JSONField):
    """Describes the stored rows for the schema. The model field is what validates them."""


#
# Config contexts
#


class ConfigContextSerializer(ValidatedModelSerializer, TaggedModelSerializerMixin, NotesSerializerMixin):
    owner_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("config_context_owners").get_query()),
        required=False,
        allow_null=True,
        default=None,
    )
    owner = serializers.SerializerMethodField(read_only=True)

    # Conditional enablement of dynamic groups filtering
    @property
    def fields(self):
        fields = super().fields
        if not settings.CONFIG_CONTEXT_DYNAMIC_GROUPS_ENABLED:
            fields.pop("dynamic_groups", None)
        return fields

    class Meta:
        model = ConfigContext
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ConfigContextOwner",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("config_context_owners").list_subclasses()),
            allow_null=True,
        )
    )
    def get_owner(self, obj):
        if obj.owner is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.owner, "owner")


#
# Config context Schemas
#


class ConfigContextSchemaSerializer(NautobotModelSerializer):
    owner_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("config_context_owners").get_query()),
        required=False,
        allow_null=True,
        default=None,
    )
    owner = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ConfigContextSchema
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ConfigContextSchemaOwner",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("config_context_owners").list_subclasses()),
            allow_null=True,
        )
    )
    def get_owner(self, obj):
        if obj.owner is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.owner, "owner")


#
# Contacts
#


class ContactSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = Contact
        fields = "__all__"
        # https://www.django-rest-framework.org/api-guide/validators/#optional-fields
        validators = []
        extra_kwargs = {
            "email": {"default": ""},
            "phone": {"default": ""},
            "teams": {"required": False},
        }

    def get_field_names(self, declared_fields, info):
        """Add reverse M2M for teams to the fields for this serializer."""
        field_names = list(super().get_field_names(declared_fields, info))
        self.extend_field_names(field_names, "teams")
        return field_names

    def validate(self, attrs):
        local_attrs = attrs.copy()
        local_attrs.pop("teams", None)
        validator = UniqueTogetherValidator(queryset=Contact.objects.all(), fields=("name", "phone", "email"))
        validator(local_attrs, self)
        super().validate(local_attrs)
        return attrs


class ContactAssociationSerializer(NautobotModelSerializer):
    associated_object_type = ContentTypeField(queryset=ContentType.objects.filter(FeatureQuery("contacts").get_query()))

    class Meta:
        model = ContactAssociation
        fields = "__all__"
        validators = []
        extra_kwargs = {
            "contact": {"required": False},
            "team": {"required": False},
        }

    def validate(self, attrs):
        # Validate uniqueness of (associated object, associated object type, contact/team, role)
        unique_together_fields = None

        if attrs.get("contact") and attrs.get("role"):
            unique_together_fields = (
                "associated_object_type",
                "associated_object_id",
                "contact",
                "role",
            )
        elif attrs.get("team") and attrs.get("role"):
            unique_together_fields = (
                "associated_object_type",
                "associated_object_id",
                "team",
                "role",
            )

        if unique_together_fields is not None:
            validator = UniqueTogetherValidator(
                queryset=ContactAssociation.objects.all(),
                fields=unique_together_fields,
            )
            validator(attrs, self)

        super().validate(attrs)

        return attrs


#
# ContentTypes
#


class ContentTypeSerializer(BaseModelSerializer):
    id = serializers.IntegerField(read_only=True)
    url = serializers.HyperlinkedIdentityField(view_name="extras-api:contenttype-detail")
    display = serializers.SerializerMethodField()

    class Meta:
        model = ContentType
        fields = "__all__"

    @extend_schema_field(serializers.CharField)
    def get_display(self, instance):
        return instance.app_labeled_name


#
# Custom fields
#


class CustomFieldSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    content_types = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("custom_fields").get_query()),
        many=True,
    )
    type = ChoiceField(choices=CustomFieldTypeChoices)
    filter_logic = ChoiceField(choices=CustomFieldFilterLogicChoices, required=False)
    label = serializers.CharField(max_length=50, required=True)

    class Meta:
        model = CustomField
        fields = "__all__"
        extra_kwargs = {
            "scope_filter": {"read_only": False, "required": False},
        }


class CustomFieldChoiceSerializer(ValidatedModelSerializer):
    class Meta:
        model = CustomFieldChoice
        fields = "__all__"


#
# Custom Links
#


class CustomLinkSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("custom_links").get_query()).order_by("app_label", "model"),
    )

    class Meta:
        model = CustomLink
        fields = "__all__"


#
# Dynamic Groups
#


class DynamicGroupMembershipSerializer(ValidatedModelSerializer):
    class Meta:
        model = DynamicGroupMembership
        fields = "__all__"


class DynamicGroupSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("dynamic_groups").get_query()).order_by("app_label", "model"),
    )

    class Meta:
        model = DynamicGroup
        fields = "__all__"
        extra_kwargs = {
            "children": {"source": "dynamic_group_memberships", "read_only": True},
            "filter": {"read_only": False, "required": False},
        }


class SavedViewSerializer(ValidatedModelSerializer):
    class Meta:
        model = SavedView
        fields = "__all__"
        extra_kwargs = {"owner": {"read_only": True}}

    def to_internal_value(self, data):
        ret = super().to_internal_value(data)
        request = self.context.get("request", None)
        user = getattr(request, "user", None)
        # `owner` is read-only, so DRF drops it; supply it here on creation.
        if self.instance is None and user is not None and user.is_authenticated:
            ret["owner"] = user
        return ret

    def create(self, validated_data):
        user = getattr(self.context.get("request", None), "user", None)
        with transaction.atomic():
            instance = super().create(validated_data)
            # A global default applies to every user, so the new Saved View must match the user's change permission
            # constraints, which the API also requires of an update. The check needs the saved row, so it runs after
            # the save. Raising here rolls back the new Saved View and the cleared flag on the previous global default.
            if (
                instance.is_global_default
                and user is not None
                and not user.has_perm("extras.change_savedview", instance)
            ):
                raise serializers.ValidationError(
                    {
                        "is_global_default": "This Saved View does not match your change permission constraints, so it "
                        "cannot be the global default."
                    }
                )
        return instance

    def validate(self, attrs):
        # Read the saved values before `super().validate()`, which copies `attrs` onto `self.instance`.
        becomes_global_default = attrs.get("is_global_default", False) and not getattr(
            self.instance, "is_global_default", False
        )
        view_name = attrs.get("view", getattr(self.instance, "view", None))
        attrs = super().validate(attrs)
        user = getattr(self.context.get("request", None), "user", None)
        if user is not None and becomes_global_default:
            if not user_can_replace_global_default_saved_view(user, view_name, self.instance):
                raise serializers.ValidationError(
                    {
                        "is_global_default": "You do not have permission to change the current global default "
                        "Saved View for this view."
                    }
                )
        return attrs

    def validate_view(self, value):
        if self.instance is not None and value != self.instance.view:
            raise serializers.ValidationError(
                "The `view` of an existing saved view cannot be changed; create a new saved view instead."
            )
        return value

    def validate_is_global_default(self, value):
        """Require extras.change_savedview to change the global default, which affects every user."""
        request = self.context.get("request", None)
        user = getattr(request, "user", None)
        if user is None:
            # No request to check permissions against, as when a Job or data migration uses this serializer directly.
            return value
        current = self.instance.is_global_default if self.instance is not None else False
        # Compare against the current value so that re-submitting an unchanged flag (as a PUT or the UI edit
        # form always does) does not require the permission.
        if value != current and not user.has_perms(["extras.change_savedview"]):
            raise serializers.ValidationError(
                "You do not have the required permission to change the global default Saved View."
            )
        return value


class UserSavedViewAssociationSerializer(ValidatedModelSerializer):
    class Meta:
        model = UserSavedViewAssociation
        fields = "__all__"
        validators = []


class StaticGroupAssociationSerializer(NautobotModelSerializer):
    associated_object_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("dynamic_groups").get_query()).order_by("app_label", "model"),
    )
    associated_object = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = StaticGroupAssociation
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="DynamicGroupAssociatedObject",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("dynamic_groups").list_subclasses()),
        )
    )
    def get_associated_object(self, obj):
        if obj.associated_object is None:
            return None
        try:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(
                self, depth, obj, obj.associated_object, "associated_object"
            )
        except SerializerNotFound:
            return None


#
# Export templates
#


# TODO: export-templates don't support custom-fields, is this omission intentional?
class ExportTemplateSerializer(RelationshipModelSerializerMixin, ValidatedModelSerializer, NotesSerializerMixin):
    content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("export_templates").get_query()),
    )
    owner_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("export_template_owners").get_query()),
        required=False,
        allow_null=True,
        default=None,
    )
    owner = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ExportTemplate
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ExportTemplateOwner",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("export_template_owners").list_subclasses()),
            allow_null=True,
        )
    )
    def get_owner(self, obj):
        if obj.owner is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.owner, "owner")


#
# External integrations
#


class ExternalIntegrationSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = ExternalIntegration
        fields = "__all__"


#
# File proxies
#


class FileProxySerializer(BaseModelSerializer):
    class Meta:
        model = FileProxy
        exclude = ["file"]


#
# Git repositories
#


class GitRepositorySerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    """Git repositories defined as a data source."""

    provided_contents = MultipleChoiceJSONField(
        choices=lambda: get_datasource_content_choices("extras.gitrepository"),
        allow_blank=True,
        required=False,
    )

    class Meta:
        model = GitRepository
        fields = "__all__"
        read_only_fields = ["current_head"]


#
# GraphQL Queries
#


class GraphQLQuerySerializer(ValidatedModelSerializer, NotesSerializerMixin):
    variables = serializers.DictField(read_only=True)
    owner_content_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("graphql_query_owners").get_query()),
        required=False,
        allow_null=True,
        default=None,
    )
    owner = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = GraphQLQuery
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="GraphQLQueryOwner",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("graphql_query_owners").list_subclasses()),
            allow_null=True,
        )
    )
    def get_owner(self, obj):
        if obj.owner is None:
            return None
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.owner, "owner")


class GraphQLQueryInputSerializer(serializers.Serializer):
    variables = serializers.DictField(allow_null=True, default={})


class GraphQLQueryOutputSerializer(serializers.Serializer):
    data = serializers.DictField(default={})
    errors = serializers.ListField(default=None)


#
# Image attachments
#


class ImageAttachmentSerializer(ValidatedModelSerializer):
    content_type = ContentTypeField(
        queryset=ContentType.objects.filter(app_label="dcim", model__in=["device", "location", "rack"])
    )

    class Meta:
        model = ImageAttachment
        fields = "__all__"
        # image_height and image_width are auto-populated from the uploaded image via the ImageField's
        # height_field/width_field declaration on the model, so clients must not supply them.
        read_only_fields = ["image_height", "image_width"]

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ImageAttachmentParent",
            resource_type_field_name="object_type",
            serializers=[
                DeviceSerializer,
                LocationSerializer,
                RackSerializer,
            ],
        )
    )
    def get_parent(self, obj):
        depth = get_nested_serializer_depth(self)
        return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.parent, "parent")


#
# Jobs
#


class JobSerializer(NautobotModelSerializer, TaggedModelSerializerMixin):
    # task_queues and task_queues_override are added to maintain backward compatibility with versions pre v2.4.
    task_queues = serializers.ListField(child=serializers.CharField(), read_only=True, required=False)
    task_queues_override = serializers.BooleanField(read_only=True, required=False)

    class Meta:
        model = Job
        fields = "__all__"


class JobQueueSerializer(NautobotModelSerializer, TaggedModelSerializerMixin):
    class Meta:
        model = JobQueue
        fields = "__all__"


class JobQueueAssignmentSerializer(ValidatedModelSerializer):
    class Meta:
        model = JobQueueAssignment
        fields = "__all__"


class JobVariableSerializer(serializers.Serializer):
    """Serializer used for responses from the JobModelViewSet.variables() detail endpoint."""

    name = serializers.CharField(read_only=True)
    type = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True, required=False)
    help_text = serializers.CharField(read_only=True, required=False)
    default = serializers.JSONField(read_only=True, required=False)
    required = serializers.BooleanField(read_only=True, required=False)
    min_length = serializers.IntegerField(read_only=True, required=False)
    max_length = serializers.IntegerField(read_only=True, required=False)
    min_value = serializers.IntegerField(read_only=True, required=False)
    max_value = serializers.IntegerField(read_only=True, required=False)
    choices = serializers.JSONField(read_only=True, required=False)
    model = serializers.CharField(read_only=True, required=False)


#
# Scheduled Jobs
#


class ScheduledJobSerializer(BaseModelSerializer):
    # start_time = serializers.DateTimeField(format=None, required=False)
    # queue is added to maintain backward compatibility with versions pre v2.4.
    queue = serializers.CharField(read_only=True, required=False)
    time_zone = TimeZoneSerializerField(required=False)
    associated_approval_workflows = ApprovalWorkflowSerializer(many=True, read_only=True)
    state = ChoiceField(choices=ScheduledJobStateChoices, read_only=True)

    class Meta:
        model = ScheduledJob
        # Exclude database fields that are provided for parity with django-celery-beat but are otherwise unused
        exclude = [
            "clocked",
            "exchange",
            "expires",
            "expire_seconds",
            "headers",
            "priority",
            "routing_key",
            "solar",
        ]


#
# Job Results
#


class JobResultSerializer(CustomFieldModelSerializerMixin, BaseModelSerializer):
    status = ChoiceField(choices=JobResultStatusChoices, read_only=True)

    class Meta:
        model = JobResult
        fields = "__all__"
        extra_kwargs = {
            "files": {"read_only": True},
        }

    def get_field_names(self, declared_fields, info):
        """Add reverse relation to related FileProxy objects."""
        fields = list(super().get_field_names(declared_fields, info))
        self.extend_field_names(fields, "files")
        return fields


class JobRunResponseSerializer(serializers.Serializer):
    """Serializer representing responses from the JobModelViewSet.run() POST endpoint."""

    schedule = ScheduledJobSerializer(read_only=True, required=False)
    job_result = JobResultSerializer(read_only=True, required=False)


class JobResultCancelPreviewSerializer(serializers.Serializer):
    """Describes what a cancel action would do, returned by GET on the cancel endpoint."""

    message = serializers.CharField(help_text="Confirmation prompt to display to the user.")
    job_status = serializers.ChoiceField(
        choices=["RUNNING", "NOT RUNNING", "UNKNOWN", *JobResultStatusChoices.ALL_STATES],
        help_text=("For unready jobs: RUNNING, NOT RUNNING, or UNKNOWN. For ready jobs: the terminal state."),
    )
    irreversible = serializers.CharField(
        required=False, help_text="Warning that the action cannot be undone. Omitted when the job is already finished."
    )
    timestamp = serializers.DateTimeField(help_text="Server time when this preview was generated.")


#
# Job classes (fka Custom Scripts, Reports)
# 2.0 TODO: remove these if no longer needed
#


class JobClassSerializer(serializers.Serializer):
    url = serializers.HyperlinkedIdentityField(
        view_name="extras-api:job-detail",
        lookup_field="class_path",
        lookup_url_kwarg="class_path",
    )
    id = serializers.CharField(read_only=True, source="class_path")
    pk = serializers.SerializerMethodField(read_only=True)
    name = serializers.CharField(max_length=CHARFIELD_MAX_LENGTH, read_only=True)
    description = serializers.CharField(max_length=CHARFIELD_MAX_LENGTH, required=False, read_only=True)
    test_methods = serializers.ListField(child=serializers.CharField(max_length=CHARFIELD_MAX_LENGTH))
    vars = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(serializers.DictField)
    def get_vars(self, instance):
        return {k: v.__class__.__name__ for k, v in instance._get_vars().items()}

    @extend_schema_field(serializers.UUIDField(allow_null=True))
    def get_pk(self, instance):
        try:
            jobs = Job.objects
            if "request" in self.context and self.context["request"].user is not None:
                jobs = jobs.restrict(self.context["request"].user, "view")
            job_model = jobs.get_for_class_path(instance.class_path)
            return job_model.pk
        except Job.DoesNotExist:
            return None


class JobClassDetailSerializer(JobClassSerializer):
    result = JobResultSerializer(required=False)


def _reject_fields_not_offered(serializer, attrs):
    """Reject a condition whose field cannot be referenced in a condition for the content types.

    On a `PATCH`, the conditions or the content types the request leaves out come from the object.
    """
    conditions = attrs.get("conditions", getattr(serializer.instance, "conditions", None))
    if "content_types" in attrs:
        content_types = attrs["content_types"]
    else:
        content_types = serializer.instance.content_types.all() if serializer.instance is not None else None
    messages = messages_for_fields_not_offered(conditions, content_types)
    if messages:
        raise serializers.ValidationError({"conditions": messages})


class JobHookSerializer(NautobotModelSerializer):
    content_types = ContentTypeField(
        queryset=ChangeLoggedModelsQuery().as_queryset(),
        many=True,
    )
    conditions = ConditionsSerializerField(required=False, help_text=CONDITIONS_HELP_TEXT)

    class Meta:
        model = JobHook
        fields = "__all__"

    def validate(self, attrs):
        attrs = super().validate(attrs)
        _reject_fields_not_offered(self, attrs)
        return attrs


class JobCreationSerializer(BaseModelSerializer):
    """
    Nested serializer specifically for use with `JobInputSerializer.schedule`.

    We don't use `WritableNestedSerializer` here because this is not used to look up
    an existing `ScheduledJob`, but instead used to specify parameters for creating one.
    """

    url = serializers.HyperlinkedIdentityField(view_name="extras-api:scheduledjob-detail")
    name = serializers.CharField(max_length=CHARFIELD_MAX_LENGTH, required=False)
    start_time = serializers.DateTimeField(format=None, required=False)

    class Meta:
        model = ScheduledJob
        fields = ["url", "name", "start_time", "interval", "crontab"]

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if attrs["interval"] in choices.JobExecutionType.SCHEDULE_CHOICES:
            if "name" not in attrs:
                raise serializers.ValidationError({"name": "Please provide a name for the job schedule."})

            if ("start_time" not in attrs and attrs["interval"] != choices.JobExecutionType.TYPE_CUSTOM) or (
                "start_time" in attrs and attrs["start_time"] < models.ScheduledJob.earliest_possible_time()
            ):
                raise serializers.ValidationError(
                    {
                        "start_time": "Please enter a valid date and time greater than or equal to the current date and time."
                    }
                )

            if attrs["interval"] == choices.JobExecutionType.TYPE_CUSTOM:
                if attrs.get("crontab") is None:
                    raise serializers.ValidationError({"crontab": "Please enter a valid crontab."})
                try:
                    models.ScheduledJob.get_crontab(attrs["crontab"])
                except Exception as e:
                    raise serializers.ValidationError({"crontab": "Please enter a valid crontab."}) from e

        return attrs


class JobInputSerializer(serializers.Serializer):
    data = serializers.JSONField(required=False, default=dict)
    schedule = JobCreationSerializer(required=False)
    task_queue = serializers.CharField(required=False, allow_blank=True)
    job_queue = serializers.CharField(required=False, allow_blank=True)


class JobMultiPartInputSerializer(serializers.Serializer):
    """JobMultiPartInputSerializer is a "flattened" version of JobInputSerializer for use with multipart/form-data submissions which only accept key-value pairs"""

    _schedule_name = serializers.CharField(max_length=CHARFIELD_MAX_LENGTH, required=False)
    _schedule_start_time = serializers.DateTimeField(format=None, required=False)
    _schedule_interval = ChoiceField(choices=JobExecutionType, required=False)
    _schedule_crontab = serializers.CharField(required=False, allow_blank=True)
    _task_queue = serializers.CharField(required=False, allow_blank=True)
    _job_queue = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if "_schedule_interval" in attrs and attrs["_schedule_interval"] != JobExecutionType.TYPE_IMMEDIATELY:
            if "_schedule_name" not in attrs:
                raise serializers.ValidationError({"_schedule_name": "Please provide a name for the job schedule."})

            if (
                "_schedule_start_time" not in attrs and attrs["_schedule_interval"] != JobExecutionType.TYPE_CUSTOM
            ) or (
                "_schedule_start_time" in attrs
                and attrs["_schedule_start_time"] < ScheduledJob.earliest_possible_time()
            ):
                raise serializers.ValidationError(
                    {
                        "_schedule_start_time": "Please enter a valid date and time greater than or equal to the current date and time."
                    }
                )

            if attrs["_schedule_interval"] == JobExecutionType.TYPE_CUSTOM:
                if attrs.get("_schedule_crontab") is None:
                    raise serializers.ValidationError({"_schedule_crontab": "Please enter a valid crontab."})
                try:
                    ScheduledJob.get_crontab(attrs["_schedule_crontab"])
                except Exception as e:
                    raise serializers.ValidationError({"_schedule_crontab": "Please enter a valid crontab."}) from e

        return attrs


class JobLogEntrySerializer(BaseModelSerializer):
    class Meta:
        model = JobLogEntry
        fields = "__all__"


#
# Job Button
#


class JobButtonSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    content_types = ContentTypeField(queryset=ContentType.objects.all(), many=True)

    class Meta:
        model = JobButton
        fields = "__all__"


#
# Metadata
#


class MetadataTypeSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    content_types = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("metadata").get_query()),
        many=True,
    )

    class Meta:
        model = MetadataType
        fields = "__all__"


class MetadataChoiceSerializer(ValidatedModelSerializer):
    class Meta:
        model = MetadataChoice
        fields = "__all__"


class ObjectMetadataValueJSONField(serializers.JSONField):
    """Special class to discern between itself and serializers.JSONField in NautobotCSVParser"""


class ObjectMetadataSerializer(ValidatedModelSerializer):
    assigned_object_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("metadata").get_query()),
    )
    assigned_object = serializers.SerializerMethodField()
    value = ObjectMetadataValueJSONField(allow_null=True, required=False)
    scoped_fields = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="List of scoped fields, only direct fields on the model",
    )

    class Meta:
        model = ObjectMetadata
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ObjectMetadataAssignedObject",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(FeatureQuery("metadata").list_subclasses()),
            allow_null=True,
        )
    )
    def get_assigned_object(self, obj):
        if obj.assigned_object is None:
            return None
        try:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(
                self, depth, obj, obj.assigned_object, "assigned_object"
            )
        except SerializerNotFound:
            return None


#
# Notes
#


class NoteSerializer(ValidatedModelSerializer):
    assigned_object_type = ContentTypeField(queryset=ContentType.objects.all())
    assigned_object = serializers.SerializerMethodField()

    class Meta:
        model = Note
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="NoteAssignedObject",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(get_all_concrete_models(NotesMixin)),
            allow_null=True,
        )
    )
    def get_assigned_object(self, obj):
        if obj.assigned_object is None:
            return None
        try:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(
                self, depth, obj, obj.assigned_object, "assigned_object"
            )
        except SerializerNotFound:
            return None


class NoteInputSerializer(serializers.Serializer):
    note = serializers.CharField()


#
# Change logging
#


class ObjectChangeSerializer(BaseModelSerializer):
    action = ChoiceField(choices=ObjectChangeActionChoices, read_only=True)
    changed_object_type = ContentTypeField(read_only=True)
    related_object_type = ContentTypeField(read_only=True)
    changed_object = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ObjectChange
        fields = "__all__"

    @extend_schema_field(
        PolymorphicProxySerializer(
            component_name="ObjectChangeChangedObject",
            resource_type_field_name="object_type",
            serializers=lambda: nested_serializers_for_models(ChangeLoggedModelsQuery().list_subclasses()),
            allow_null=True,
        )
    )
    def get_changed_object(self, obj):
        """
        Serialize a nested representation of the changed object.
        """
        if obj.changed_object is None:
            return None
        try:
            depth = get_nested_serializer_depth(self)
            return return_nested_serializer_data_based_on_depth(self, depth, obj, obj.changed_object, "changed_object")
        except SerializerNotFound:
            return obj.object_repr


#
# Archived log models
#


ARCHIVED_RELATION_SCHEMA = {
    "type": "object",
    "properties": {"id": {"type": "string", "format": "uuid"}},
    "nullable": True,
}


class ArchivedObjectChangeSerializer(ObjectChangeSerializer):
    user = serializers.SerializerMethodField()

    class Meta(ObjectChangeSerializer.Meta):
        model = ArchivedObjectChange

    @extend_schema_field(ARCHIVED_RELATION_SCHEMA)
    def get_user(self, obj):
        return {"id": str(obj.user_id)} if obj.user_id else None


# This serializer does not inherit from JobResultSerializer. It's easier to start from BaseModelSerializer and add
# the needed fields than to remove the `files` field that JobResultSerializer includes but ArchivedJobResult lacks.
class ArchivedJobResultSerializer(CustomFieldModelSerializerMixin, BaseModelSerializer):
    status = ChoiceField(choices=JobResultStatusChoices, read_only=True)
    job_model = serializers.SerializerMethodField()
    user = serializers.SerializerMethodField()
    scheduled_job = serializers.SerializerMethodField()
    canceled_by = serializers.SerializerMethodField()

    class Meta:
        model = ArchivedJobResult
        fields = "__all__"

    @extend_schema_field(ARCHIVED_RELATION_SCHEMA)
    def get_job_model(self, obj):
        return {"id": str(obj.job_model_id)} if obj.job_model_id else None

    @extend_schema_field(ARCHIVED_RELATION_SCHEMA)
    def get_user(self, obj):
        return {"id": str(obj.user_id)} if obj.user_id else None

    @extend_schema_field(ARCHIVED_RELATION_SCHEMA)
    def get_scheduled_job(self, obj):
        return {"id": str(obj.scheduled_job_id)} if obj.scheduled_job_id else None

    @extend_schema_field(ARCHIVED_RELATION_SCHEMA)
    def get_canceled_by(self, obj):
        return {"id": str(obj.canceled_by_id)} if obj.canceled_by_id else None


class ArchivedJobLogEntrySerializer(JobLogEntrySerializer):
    class Meta(JobLogEntrySerializer.Meta):
        model = ArchivedJobLogEntry


#
# Relationship
#


class RelationshipSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    source_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("relationships").get_query()),
    )

    destination_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("relationships").get_query()),
    )

    class Meta:
        model = Relationship
        fields = "__all__"


class RelationshipAssociationSerializer(ValidatedModelSerializer):
    source_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("relationships").get_query()),
    )

    destination_type = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("relationships").get_query()),
    )

    class Meta:
        model = RelationshipAssociation
        fields = "__all__"


#
# Roles
#


class RoleSerializer(NautobotModelSerializer):
    """Serializer for `Role` objects."""

    content_types = ContentTypeField(
        queryset=RoleModelsQuery().as_queryset(),
        many=True,
    )

    class Meta:
        model = Role
        fields = "__all__"
        extra_kwargs = {
            "color": {"help_text": "RGB color in hexadecimal (e.g. 00ff00)"},
        }


#
# Secrets
#


class SecretSerializer(NautobotModelSerializer, TaggedModelSerializerMixin):
    """Serializer for `Secret` objects."""

    class Meta:
        model = Secret
        fields = "__all__"


class SecretsGroupAssociationSerializer(ValidatedModelSerializer):
    """Serializer for `SecretsGroupAssociation` objects."""

    class Meta:
        model = SecretsGroupAssociation
        fields = "__all__"


class SecretsGroupSerializer(NautobotModelSerializer):
    """Serializer for `SecretsGroup` objects."""

    class Meta:
        model = SecretsGroup
        fields = "__all__"
        # TODO: it would be **awesome** if we could create/update SecretsGroupAssociations
        # alongside creating/updating the base SecretsGroup, but since this is a ManyToManyField with
        # a `through` table, that appears very non-trivial to implement. For now we have this as a
        # read-only field; to create/update SecretsGroupAssociations you must make separate calls to the
        # api/extras/secrets-group-associations/ REST endpoint as appropriate.
        extra_kwargs = {
            "secrets": {"source": "secrets_group_associations", "read_only": True},
        }


#
# Custom statuses
#


class StatusSerializer(NautobotModelSerializer):
    """Serializer for `Status` objects."""

    content_types = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("statuses").get_query()),
        many=True,
    )

    class Meta:
        model = Status
        fields = "__all__"
        extra_kwargs = {
            "color": {"help_text": "RGB color in hexadecimal (e.g. 00ff00)"},
        }


#
# Tags
#


class TagSerializer(NautobotModelSerializer):
    tagged_items = serializers.IntegerField(read_only=True)
    content_types = ContentTypeField(
        queryset=TaggableClassesQuery().as_queryset(),
        many=True,
        required=True,
    )

    class Meta:
        model = Tag
        fields = "__all__"
        extra_kwargs = {
            "color": {"help_text": "RGB color in hexadecimal (e.g. 00ff00)"},
        }

    def validate(self, attrs):
        attrs = super().validate(attrs)

        # check if tag is assigned to any of the removed content_types
        if self.instance is not None and self.instance.present_in_database and "content_types" in attrs:
            content_types_id = [content_type.id for content_type in attrs["content_types"]]
            errors = self.instance.validate_content_types_removal(content_types_id)

            if errors:
                raise serializers.ValidationError(errors)

        return attrs


#
# Teams
#


class TeamSerializer(TaggedModelSerializerMixin, NautobotModelSerializer):
    class Meta:
        model = Team
        fields = "__all__"
        extra_kwargs = {
            "contacts": {"required": False},
            "email": {"default": ""},
            "phone": {"default": ""},
        }
        # https://www.django-rest-framework.org/api-guide/validators/#optional-fields
        validators = []

    def validate(self, attrs):
        validator = UniqueTogetherValidator(queryset=Team.objects.all(), fields=("name", "phone", "email"))
        validator(attrs, self)
        return super().validate(attrs)


#
# Webhook
#


class WebhookSerializer(ValidatedModelSerializer, NotesSerializerMixin):
    content_types = ContentTypeField(
        queryset=ContentType.objects.filter(FeatureQuery("webhooks").get_query()).order_by("app_label", "model"),
        many=True,
    )
    conditions = ConditionsSerializerField(required=False, help_text=CONDITIONS_HELP_TEXT)

    class Meta:
        model = Webhook
        fields = "__all__"

    def validate(self, attrs):
        attrs = super().validate(attrs)
        _reject_fields_not_offered(self, attrs)
        return attrs


#
# More Git repositories
#


class GitRepositorySyncResponseSerializer(serializers.Serializer):
    """Serializer representing responses from the GitRepository.sync() POST endpoint."""

    message = serializers.CharField(read_only=True)
    job_result = JobResultSerializer(read_only=True)
