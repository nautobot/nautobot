import json

from django.contrib.contenttypes.models import ContentType
from drf_spectacular.utils import extend_schema_field
from rest_framework.exceptions import ValidationError
from rest_framework.fields import Field

from nautobot.extras.models import CustomField

#
# Custom fields
#


class CustomFieldDefaultValues:
    """
    Return a dictionary of all CustomFields assigned to the parent model and their default values.
    """

    requires_context = True

    def __call__(self, serializer_field):
        self.model = serializer_field.parent.Meta.model

        # Retrieve the CustomFields for the parent model
        content_type = ContentType.objects.get_for_model(self.model)
        fields = CustomField.objects.filter(content_types=content_type)

        # Populate the default value for each CustomField
        value = {}
        for field in fields:
            key = field.key
            if field.default is not None:
                value[key] = field.default
            else:
                value[key] = None

        return value


@extend_schema_field(
    {
        "type": "object",
        "description": (
            "Custom field data for this object, keyed by each applicable Custom Field's `key`. "
            "Value types vary with the custom field's type (text, integer, boolean, date, URL, "
            "JSON, select, multi-select); undefined values are `null`. On write, the payload is "
            "merged with existing values (PATCH-style: keys omitted from the payload are left "
            "untouched), and keys that do not correspond to a defined custom field are ignored."
        ),
        "additionalProperties": {"nullable": True},
    }
)
class CustomFieldsDataField(Field):
    @property
    def custom_field_keys(self):
        return CustomField.objects.keys_for_model(self.parent.Meta.model)

    @property
    def custom_field_labels(self):
        """Each custom field's human-readable label, by key."""
        return {
            custom_field.key: custom_field.label
            for custom_field in CustomField.objects.get_for_model(self.parent.Meta.model, get_queryset=False)
        }

    def to_representation(self, value):
        return {key: value.get(key) for key in self.custom_field_keys}

    def to_internal_value(self, data):
        """Support updates to individual fields on an existing instance without needing to provide the entire dict."""

        if isinstance(data, str):
            if not data.strip():
                data = {}
            else:
                try:
                    data = json.loads(data)
                except json.JSONDecodeError as exc:
                    raise ValidationError("Value must be valid JSON encoding an object.") from exc
        if data is not None and not isinstance(data, dict):
            raise ValidationError("Expected a dictionary of custom field values.")

        # Discard any entries in data that do not align with actual CustomFields - this matches the REST API behavior
        # for top-level serializer fields that do not exist or are not writable
        custom_field_keys = self.custom_field_keys
        data = {key: value for key, value in data.items() if key in custom_field_keys}

        # If updating an existing instance, start with existing _custom_field_data
        if self.parent.instance:
            data = {**self.parent.instance._custom_field_data, **data}

        return data
