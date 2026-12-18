"""Build the data passed to a user-authored Jinja2 template in the `serialized` context mode.

In this mode, a template sees an object as its REST API serializer data, not as a model instance, so that it can
reach only the data that the REST API would show to the same user. The data contains only dicts, lists and
a fixed set of value types (see `ALLOWED_VALUE_TYPES`); a template cannot reach the ORM from any of them.
"""

from collections.abc import Mapping
import datetime
import decimal
import logging
import uuid

from django.contrib.auth.models import AnonymousUser
from django.db.models import QuerySet
import netaddr
from rest_framework import serializers
from rest_framework.relations import HyperlinkedIdentityField, HyperlinkedRelatedField, ManyRelatedField

from nautobot.core.api.exceptions import SerializerNotFound
from nautobot.core.api.utils import get_serializer_for_model
from nautobot.core.utils.requests import mock_wsgi_request
from nautobot.ipam.api.fields import IPAddressFieldSerializer, IPFieldSerializer

logger = logging.getLogger(__name__)

# Serializer fields whose string representation is converted back to a Python value with the field's own
# `to_internal_value()`, so that template filters that expect those values (such as `date`) keep working.
# Add a field class here only if its `to_internal_value()` cannot query the database. The `to_internal_value()` of a
# related field does query the database.
NATIVE_VALUE_FIELD_CLASSES = (
    serializers.DateField,
    serializers.DateTimeField,
    serializers.DecimalField,
    serializers.DurationField,
    serializers.TimeField,
    serializers.UUIDField,
    IPAddressFieldSerializer,
    IPFieldSerializer,
)

# The exact types that a value in the template context may have; subclasses are not accepted.
# Any other value is replaced with its string form.
ALLOWED_VALUE_TYPES = frozenset(
    {
        bool,
        datetime.date,
        datetime.datetime,
        datetime.time,
        datetime.timedelta,
        decimal.Decimal,
        float,
        int,
        netaddr.IPAddress,
        netaddr.IPNetwork,
        str,
        type(None),
        uuid.UUID,
    }
)

# Serializer fields that contain a REST API URL. Templates use the `url()` function to link to an object instead.
URL_FIELD_NAMES = frozenset({"url", "notes_url"})


def get_template_safe_serialized_data(instance_or_queryset, *, user=None, depth=0):
    """
    Return the REST API serializer data for an object, or for each object in a queryset, for use in a template.

    The data is what the REST API would return to `user` for a GET with `?depth=<depth>`, except that:

    - The `url` and `notes_url` fields are removed, from the object and from every related object.
    - Dates, times, decimals, UUIDs and IP addresses are Python values (such as `datetime` and `netaddr.IPNetwork`),
      not strings. Values inside a field that the serializer computes with a method, such as a generic foreign key,
      remain strings.
    - Opt-in fields, such as `computed_fields` and `config_context`, are never included.

    A related object that `user` is not permitted to view is reduced to its `id`, `object_type` and `display`, as in
    the REST API. The objects themselves are not checked, so the caller must pass only objects that `user` can view.

    Args:
        instance_or_queryset (Model, QuerySet): The object, or queryset of objects, to serialize.
        user (User): The user whose permissions apply to related objects. If `None`, the permissions of an anonymous
            user apply.
        depth (int): How many levels of related objects to include in full.

    Returns:
        (dict, list): The object's data, or a list of each object's data in the queryset's order.
            May be empty if no serializer representation could be found.
    """
    many = isinstance(instance_or_queryset, QuerySet)
    model = instance_or_queryset.model if many else type(instance_or_queryset)
    try:
        serializer_class = get_serializer_for_model(model)
    except SerializerNotFound:
        logger.exception("Asked to provide serialized data for %s, which has no known serializer", model.__name__)
        return [] if many else {}
    # A new request, not the current one, so that query parameters such as `?include=computed_fields` cannot change
    # the fields. Rendering a computed field must never serialize computed fields, as that would render it again.
    request = mock_wsgi_request(user=user if user is not None else AnonymousUser())
    # The serializers build absolute URLs, and `HttpRequest.get_host()` raises `DisallowedHost` for a host that is not
    # in `ALLOWED_HOSTS`. This request's host is a fixed value, not client input, and the URLs are removed from the
    # data, so the check does not apply.
    request.get_host = lambda: request.META["SERVER_NAME"]
    serializer = serializer_class(instance_or_queryset, many=many, context={"request": request, "depth": depth})
    return _to_plain_data(_restore_field_value(serializer, serializer.data))


def _restore_field_value(field, value):
    """Return `value`, as represented by `field`, with native values restored and URLs removed."""
    if value is None:
        return None
    if isinstance(field, serializers.ListSerializer):
        return [_restore_field_value(field.child, item) for item in value]
    if isinstance(field, ManyRelatedField):
        return [_restore_field_value(field.child_relation, item) for item in value]
    if isinstance(field, serializers.Serializer):
        return _restore_object(field.fields, value)
    if isinstance(field, HyperlinkedRelatedField) and isinstance(value, Mapping):
        # A related object in its brief form: {id, object_type, url}.
        return {key: item for key, item in value.items() if key not in URL_FIELD_NAMES}
    if isinstance(field, NATIVE_VALUE_FIELD_CLASSES) and isinstance(value, str):
        try:
            return field.to_internal_value(value)
        except serializers.ValidationError:
            return value
    if isinstance(field, serializers.SerializerMethodField):
        return _remove_object_urls(value)
    return value


def _restore_object(fields, data):
    """Return an object's serializer data with each field's value restored, and with its URL fields removed."""
    restored = {}
    for key, value in data.items():
        field = fields.get(key)
        if key in URL_FIELD_NAMES or isinstance(field, HyperlinkedIdentityField):
            continue
        restored[key] = value if field is None else _restore_field_value(field, value)
    return restored


def _remove_object_urls(value):
    """Remove the URL fields from every serialized object in a value that a serializer method computed."""
    if isinstance(value, Mapping):
        is_object = "object_type" in value
        return {
            key: _remove_object_urls(item) for key, item in value.items() if not (is_object and key in URL_FIELD_NAMES)
        }
    if isinstance(value, (list, tuple)):
        return [_remove_object_urls(item) for item in value]
    return value


def _to_plain_data(value):
    """Return `value` as plain dicts and lists that contain only values of the types in `ALLOWED_VALUE_TYPES`."""
    if type(value) in ALLOWED_VALUE_TYPES:
        return value
    if isinstance(value, Mapping):
        return {_to_plain_str(key): _to_plain_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_to_plain_data(item) for item in value]
    return _to_plain_str(value)


def _to_plain_str(value):
    """Return the string form of `value` as an exact `str`."""
    # `str()` can return a subclass, such as a `SafeString`, which would bypass autoescaping in the template.
    # Joining a one-item list always returns an exact `str`.
    return "".join([str(value)])
