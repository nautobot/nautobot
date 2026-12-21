Added `context_source` and `context_depth` fields to Computed Fields. With the new "serialized" context source, a computed field's template receives the data that the REST API returns for the object, rather than the model instance, and related objects are limited to what the user viewing the value is permitted to view.
Added system check `nautobot.core.W009`, which reports records that still use the deprecated "insecure" template context source.
Added `get_template_safe_serialized_data()` to `nautobot.apps.api`, for Apps that render user-authored templates with the data of their objects.
