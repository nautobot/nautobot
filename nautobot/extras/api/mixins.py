import logging

from nautobot.core.api import (
    BaseModelSerializer,
)

logger = logging.getLogger(__name__)


class TaggedModelSerializerMixin(BaseModelSerializer):
    class Meta:
        additional_fields = ["tags"]

    def get_field_names(self, declared_fields, info):
        """Remove "tags" from nested serializers."""
        fields = list(super().get_field_names(declared_fields, info))
        if self.is_nested and "tags" in fields:
            fields.remove("tags")
        return fields

    def create(self, validated_data):
        tags = validated_data.pop("tags", None)
        instance = super().create(validated_data)

        if tags is not None:
            return self._save_tags(instance, tags)
        return instance

    def update(self, instance, validated_data):
        tags = validated_data.pop("tags", None)

        # Cache tags on instance for change logging
        instance._tags = tags or []

        instance = super().update(instance, validated_data)

        if tags is not None:
            return self._save_tags(instance, tags)
        return instance

    def _save_tags(self, instance, tags):
        if tags:
            instance.tags.set(tags)
        else:
            instance.tags.clear()

        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if self._is_csv_request() and data.get("tags"):
            # Export tag names for CSV
            data["tags"] = list(instance.tags.values_list("name", flat=True))
        return data
