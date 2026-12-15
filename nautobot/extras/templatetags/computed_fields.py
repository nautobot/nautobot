from django import template
from django.contrib.contenttypes.models import ContentType
from django.utils.html import format_html_join

from nautobot.extras.models import ComputedField

register = template.Library()


@register.simple_tag(takes_context=True)
def has_computed_fields(context, obj):
    """
    Return a boolean value indicating if an object's content type has associated computed fields.
    """
    content_type = ContentType.objects.get_for_model(obj)
    return ComputedField.objects.filter(content_type=content_type).exists()


@register.simple_tag(takes_context=True)
def computed_fields_grouping(context, obj, advanced_ui=None):
    """
    Return `obj.get_computed_fields_grouping()`, rendered for the requesting user, or `{}` if `obj` has none.
    """
    if not hasattr(obj, "get_computed_fields_grouping"):
        return {}
    return obj.get_computed_fields_grouping(advanced_ui=advanced_ui, user=getattr(context.get("request"), "user", None))


@register.simple_tag(takes_context=True)
def computed_fields(context, obj, advanced_ui=None):
    """
    Render a table row for each computed field of the given object, with the value rendered for the requesting user.

    If `advanced_ui` is True or False, render only the computed fields whose `advanced_ui` attribute has that value.
    """
    fields = obj.get_computed_fields(
        label_as_key=True, advanced_ui=advanced_ui, user=getattr(context.get("request"), "user", None)
    )
    return format_html_join(
        "\n",
        '<tr><td><span title="{}">{}</span></td><td>{}</td></tr>',
        ((label, label, value) for label, value in fields.items()),
    )
