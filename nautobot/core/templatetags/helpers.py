from collections.abc import Iterable
import datetime
from importlib import resources
import json
import logging
import re
from typing import Literal
from urllib.parse import parse_qs, quote_plus
import uuid

from django import template
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import AnonymousUser
from django.contrib.staticfiles.finders import find
from django.template.defaultfilters import stringfilter
from django.templatetags.static import static, StaticNode
from django.urls import NoReverseMatch, reverse
from django.utils.formats import date_format
from django.utils.html import escape, format_html, format_html_join, strip_tags
from django.utils.safestring import mark_safe, SafeData
from django.utils.text import normalize_newlines, slugify as django_slugify
from django.utils.translation import gettext as _
from django_jinja import library
from jinja2.exceptions import SecurityError
from markdown import markdown
import yaml

from nautobot.apps.config import get_app_settings_or_config
from nautobot.core import forms
from nautobot.core.choices import NautobotEditionChoices
from nautobot.core.constants import NAUTOBOT_STATIC_ASSETS, PAGINATE_COUNT_DEFAULT
from nautobot.core.models.validators import url_scheme_is_allowed
from nautobot.core.templating import deny_sensitive_field_attribute, is_template_denied_object
from nautobot.core.utils import color, config, data, deprecation, logging as nautobot_logging, lookup
from nautobot.core.utils.requests import add_nautobot_version_query_param_to_url

HTML_TRUE = mark_safe('<span class="text-success"><i class="mdi mdi-check-bold" title="Yes"></i></span>')
HTML_FALSE = mark_safe('<span class="text-danger"><i class="mdi mdi-close-thick" title="No"></i></span>')
HTML_NONE = mark_safe('<span class="text-secondary">&mdash;</span>')

DEFAULT_SUPPORT_MESSAGE = (
    "If further assistance is required, please join the `#nautobot` channel "
    "on [Network to Code's Slack community](https://slack.networktocode.com/) and post your question."
)

register = template.Library()


logger = logging.getLogger(__name__)


#
# Filters
#


@register.filter()
def hyperlinked_object(value, field="display"):
    """Render and link to a Django model instance, if any, or render a placeholder if not.

    Uses the specified object field if available, otherwise uses the string representation of the object.
    If the object defines `get_absolute_url()` this will be used to hyperlink the displayed object;
    additionally if there is an `object.description` this will be used as the title of the hyperlink.

    Args:
        value (Union[django.db.models.Model, None]): Instance of a Django model or None.
        field (Optional[str]): Name of the field to use for the display value. Defaults to "display".

    Returns:
        (str): String representation of the value (hyperlinked if it defines get_absolute_url()) or a placeholder.

    Examples:
        >>> hyperlinked_object(device)
        '<a href="/dcim/devices/3faafe8c-bdd6-4317-88dc-f791e6988caa/">Device 1</a>'
        >>> hyperlinked_object(device_role)
        '<a href="/dcim/device-roles/router/" title="Devices that are routers, not switches">Router</a>'
        >>> hyperlinked_object(None)
        '<span class="text-secondary">&mdash;</span>'
        >>> hyperlinked_object("Hello")
        'Hello'
        >>> hyperlinked_object(location)
        '<a href="/dcim/locations/leaf/">Root → Intermediate → Leaf</a>'
        >>> hyperlinked_object(location, "name")
        '<a href="/dcim/locations/leaf/">Leaf</a>'
    """
    return _build_hyperlink(value, field)


@library.filter(name="hyperlinked_object")
def _jinja_hyperlinked_object(value, field="display"):
    """The `hyperlinked_object` filter as user-authored Jinja templates see it.

    Detail panels, tables and Django templates may display a related object of any app, but a user-authored
    template may not display an object of an app it cannot reach.
    """
    return _build_hyperlink(value, field, deny_template_denied_objects=True)


@library.filter()
@register.filter()
def hyperlinked_email(value):
    """Render an email address as a `mailto:` hyperlink."""
    if not value:
        return placeholder(value)
    return format_html('<a href="mailto:{}">{}</a>', value, value)


@library.filter()
@register.filter()
def hyperlinked_phone_number(value):
    """Render a phone number as a `tel:` hyperlink."""
    if not value:
        return placeholder(value)
    return format_html('<a href="tel:{}">{}</a>', value, value)


@library.filter()
@register.filter()
def placeholder(value):
    """Render a muted placeholder if value is falsey, else render the value.

    Args:
        value (any): Input value, can be any variable.

    Returns:
        (str): Placeholder in HTML, or the string representation of the value.

    Example:
        >>> placeholder("")
        '<span class="text-secondary">&mdash;</span>'
        >>> placeholder("hello")
        "hello"
    """
    if value:
        return value
    return HTML_NONE


@library.filter()
@register.filter()
def pre_tag(value, format_empty_value=True):
    """Render a value within `<pre></pre>` tags to enable formatting.

    Args:
        value (any): Input value, can be any variable.
        format_empty_value (bool): Whether format empty value or render placeholder.

    Returns:
        (str): Value wrapped in `<pre></pre>` tags or placeholder if None or format_empty_values=False and empty

    Example:
        >>> pre_tag("")
        '<pre></pre>'
        >>> pre_tag("hello")
        '<pre>hello</pre>'
        >>> pre_tag("", format_empty_value=False)
        '<span class="text-secondary">&mdash;</span>'
    """
    if format_empty_value and value is not None:
        return format_html("<pre>{}</pre>", value)
    elif value:
        return format_html("<pre>{}</pre>", value)

    return HTML_NONE


@register.filter(is_safe=True, needs_autoescape=True)
@stringfilter
def linebreaksbr_exclude_pre(value, autoescape=True):
    """Convert newlines to `<br>` like Django's `linebreaksbr`, excluding newlines inside `<pre>` blocks.

    Syntax highlighting of a `<pre><code>` block reads only its text content, so a `<br>` there is discarded
    and the block collapses onto one line. Newlines inside `<pre>` already render as line breaks.

    Example:
        >>> linebreaksbr_exclude_pre(mark_safe("a\\nb<pre>{\\n}</pre>"))
        'a<br>b<pre>{\\n}</pre>'
    """
    autoescape = autoescape and not isinstance(value, SafeData)
    value = normalize_newlines(value)
    if autoescape:
        value = escape(value)
    # re.split() with a capturing group puts the `<pre>` blocks at the odd indices
    parts = re.split(r"(<pre\b.*?</pre>)", value, flags=re.DOTALL | re.IGNORECASE)
    return mark_safe(  # ruff: ignore[suspicious-mark-safe-usage]  # value was escaped above unless already safe
        "".join(part if index % 2 else part.replace("\n", "<br>") for index, part in enumerate(parts))
    )


@library.filter()
@register.filter()
def add_html_id(element_str, id_str):
    """Add an HTML `id="..."` attribute to the given HTML element string.

    Args:
        element_str (str): String describing an HTML element.
        id_str (str): String to add as the `id` attribute of the element_str.

    Returns:
        (str): HTML string with added `id`.

    Example:
        >>> add_html_id("<div></div>", "my-div")
        '<div id="my-div"></div>'
        >>> add_html_id('<a href="..." title="...">Hello!</a>', "my-a")
        '<a id="my-a" href="..." title="...">Hello!</a>'
    """
    match = re.match(r"^(.*?<\w+) ?(.*)$", element_str, flags=re.DOTALL)
    if not match:
        return element_str
    return mark_safe(match.group(1) + format_html(' id="{}" ', id_str) + match.group(2))  # ruff: ignore[suspicious-mark-safe-usage]


@library.filter()
@register.filter()
def render_boolean(value):
    """Render HTML from a computed boolean value.

    Args:
        value (any): Input value, can be any variable.
            A truthy value (for example non-empty string / True / non-zero number) is considered True.
            A falsey value other than None (for example "" or 0 or False) is considered False.
            A value of None is considered neither True nor False.

    Returns:
        (str): HTML
            '<span class="text-success"><i class="mdi mdi-check-bold" title="Yes"></i></span>' if True value
            - or -
            '<span class="text-secondary">&mdash;</span>' if None value
            - or -
            '<span class="text-danger"><i class="mdi mdi-close-thick" title="No"></i></span>' if False value

    Examples:
        >>> render_boolean(None)
        '<span class="text-secondary">&mdash;</span>'
        >>> render_boolean(True or "arbitrary string" or 1)
        '<span class="text-success"><i class="mdi mdi-check-bold" title="Yes"></i></span>'
        >>> render_boolean(False or "" or 0)
        '<span class="text-danger"><i class="mdi mdi-close-thick" title="No"></i></span>'
    """
    if value is None:
        return HTML_NONE
    if bool(value):
        return HTML_TRUE
    return HTML_FALSE


@library.filter()
@register.filter(is_safe=True)
def render_markdown(value):
    """
    Render text as Markdown

    Example:
        {{ text | render_markdown }}
    """
    # Gracefully handle null values
    if value is None:
        value = ""

    # Render Markdown
    html = markdown(value, extensions=["fenced_code", "tables"])

    # Sanitize rendered HTML
    html = nautobot_logging.clean_html(html)
    html = f"""<div class="nb-markdown">{html}</div>"""

    return mark_safe(html)  # ruff: ignore[suspicious-mark-safe-usage]  # OK here since we sanitized the string earlier


@library.filter()
@register.filter()
def render_json(value, syntax_highlight=True, pretty_print=False):
    """
    Render a dictionary as formatted JSON.

    Unless `syntax_highlight=False` is specified, the returned string will be wrapped in a
    `<code class="language-json>` HTML tag to flag it for syntax highlighting by highlight.js.

    Args:
        value (any): Input value, can be any variable.
        syntax_highlight (bool): Whether to highlight the JSON syntax or not.
        pretty_print (bool): Wraps rendered and highlighted JSON in <pre> tag for better code display.

    Returns:
        (str): HTML
            '<code class="language-json">{"json_key": "json_value"}</code>' if only syntax_highlight is True
            - or -
            '<pre><code class="language-json">{"json_key": "json_value"}</code></pre>' if both syntax_highlight and pretty_print are True
            - or -
            '{"json_key": "json_value"}' if only pretty_print is True (both syntax_highlight and pretty_print must be True for pretty print)

    Examples:
        >>> render_json({"key": "value"})
        '<code class="language-json">{"key": "value"}</code>'
        >>> render_json({"key": "value"}, syntax_highlight=False)
        '{"key": "value"}'
        >>> render_json({"key": "value"}, pretty_print=True)
        '<pre><code class="language-json">{"key": "value"}</code></pre>'
        >>> render_json({"key": "value"}, syntax_highlight=False, pretty_print=True)
        '{"key": "value"}'
    """
    rendered_json = json.dumps(value, indent=4, sort_keys=True, ensure_ascii=False)
    if syntax_highlight:
        html_string = '<code class="language-json">{}</code>'
        if pretty_print:
            html_string = "<pre>" + html_string + "</pre>"
        return format_html(html_string, rendered_json)

    return rendered_json


@library.filter()
@register.filter()
def render_yaml(value, syntax_highlight=True):
    """
    Render a dictionary as formatted YAML.

    Unless `syntax_highlight=False` is specified, the returned string will be wrapped in a
    `<code class="language-yaml>` HTML tag to flag it for syntax highlighting by highlight.js.
    """
    rendered_yaml = yaml.dump(json.loads(json.dumps(value, ensure_ascii=False)), allow_unicode=True)
    if syntax_highlight:
        return format_html('<code class="language-yaml">{}</code>', rendered_yaml)
    return rendered_yaml


@register.filter()
def meta(obj, attr):
    """
    Return the specified Meta attribute of a model (Django template filter). This is needed because Django does not
    permit templates to access attributes which begin with an underscore (e.g. _meta).

    Args:
        obj (models.Model): Class or Instance of a Django Model
        attr (str): name of the attribute to access

    Returns:
        (any): return the value of the attribute
    """
    return getattr(obj._meta, attr, "")


# The `_meta` attributes the Jinja `meta` filter will return: plain strings that identify the model. Everything else on
# `_meta` holds or leads to ORM machinery (managers, fields, the app registry), so it is refused outright rather than
# screened value by value.
JINJA_META_ATTRS = frozenset(
    {
        "app_label",
        "label",
        "label_lower",
        "model_name",
        "object_name",
        "verbose_name",
        "verbose_name_plural",
    }
)


# Using name="meta" allows us to define the same filter as above in both places with different function names.
# TODO 4.0: consider removing the `meta` filter from Jinja entirely, leaving it a Django-only filter.
@library.filter(name="meta")
def meta_jinja(obj, attr):
    """Return one of a model's identifying Meta attributes, such as `app_label` or `verbose_name` (Jinja template filter).

    Unlike the Django template filter, this Jinja variant returns only the attributes in `JINJA_META_ATTRS`, since
    user-authored templates must not reach the rest of `_meta`.

    Args:
        obj (models.Model): Class or Instance of a Django Model
        attr (str): name of the attribute to access

    Returns:
        (str): the value of the attribute
    """
    if attr not in JINJA_META_ATTRS:
        raise SecurityError(
            f"_meta.{attr} cannot be accessed from a template; only {', '.join(sorted(JINJA_META_ATTRS))} are available."
        )
    return meta(obj, attr)


@library.filter()
@register.filter()
def viewname(model, action):
    """
    Return the view name for the given model and action. Does not perform any validation.

    Args:
        model (models.Model): Class or Instance of a Django Model
        action (str): name of the action in the viewname

    Returns:
        (str): return the name of the view for the model/action provided.
    Examples:
        >>> viewname(Device, "list")
        "dcim:device_list"
    """
    return lookup.get_route_for_model(model, action)


@library.filter()
@register.filter()
def validated_viewname(model, action):
    """
    Return the view name for the given model and action if valid, or None if invalid.

    Args:
        model (models.Model): Class or Instance of a Django Model
        action (str): name of the action in the viewname

    Returns:
        (Union[str, None]): return the name of the view for the model/action provided if valid, or None if invalid.
    """
    viewname_str = lookup.get_route_for_model(model, action)

    try:
        # Validate and return the view name. We don't return the actual URL yet because many of the templates
        # are written to pass a name to {% url %}.
        reverse(viewname_str)
        return viewname_str
    except NoReverseMatch:
        return None


@library.filter()
@register.filter()
def validated_api_viewname(model, action):
    """
    Return the API view name for the given model and action if valid, or None if invalid.

    Args:
        model (models.Model): Class or Instance of a Django Model
        action (str): name of the action in the viewname

    Returns:
        (Union[str, None]): return the name of the API view for the model/action provided if valid, or None if invalid.
    """
    viewname_str = lookup.get_route_for_model(model, action, api=True)

    try:
        # Validate and return the view name. We don't return the actual URL yet because many of the templates
        # are written to pass a name to {% url %}.
        if action == "detail":
            # Detail views require an argument, so we'll pass a dummy value just for validation
            reverse(viewname_str, args=["00000000-0000-0000-0000-000000000000"])
        else:
            reverse(viewname_str)
        return viewname_str
    except NoReverseMatch:
        return None


@library.filter()
@register.filter()
def bettertitle(value):
    """
    Alternative to the builtin title(); capitalizes words without replacing letters that are already uppercase.

    Args:
        value (str): string to convert to Title Case

    Returns:
        (str): string in Title format

    Example:
        >>> bettertitle("IP address")
        "IP Address"
    """
    return " ".join([w[0].upper() + w[1:] for w in value.split()])


@library.filter()
@register.filter()
def humanize_duration(value):
    """
    Humanize a `datetime.timedelta` at a readable granularity. Examples:

        timedelta(milliseconds=340) => "<1s"
        timedelta(seconds=9) => "9s"
        timedelta(seconds=192) => "3m 12s"
        timedelta(seconds=31300) => "8h 41m"
        timedelta(days=1, seconds=10800) => "1d 3h"
    """
    if value is None:
        return ""

    total_seconds = int(value.total_seconds())
    if total_seconds < 1:
        return "<1s"
    if total_seconds < 60:
        return f"{total_seconds}s"

    minutes, seconds = divmod(total_seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"

    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"

    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


@library.filter()
@register.filter()
def humanize_speed(speed):
    """
    Humanize speeds given in Kbps. Examples:

        1544 => "1.544 Mbps"
        100000 => "100 Mbps"
        10000000 => "10 Gbps"
        1000000000 => "1 Tbps"
        1600000000 => "1.6 Tbps"
        10000000000 => "10 Tbps"
    """
    if not speed:
        return ""

    if speed >= 1000000000:
        return f"{speed / 1000000000:g} Tbps"
    elif speed >= 1000000:
        return f"{speed / 1000000:g} Gbps"
    elif speed >= 1000:
        return f"{speed / 1000:g} Mbps"
    else:
        return f"{speed} Kbps"


@library.filter()
@register.filter()
def tzoffset(value):
    """
    Returns the hour offset of a given time zone using the current time.
    """
    return datetime.datetime.now(value).strftime("%z")


@library.filter()
@register.filter()
def fgcolor(value):
    """
    Return the ideal foreground color (black or white) given an arbitrary background color in RRGGBB format.

    Args:
        value (str): Color in RRGGBB format, with or without #

    Returns:
        (str): ideal foreground color, either black (#000000) or white (#ffffff)

    Example:
        >>> fgcolor("#999999")
        "#000000"
    """
    value = value.lower().strip("#")
    if not re.match("^[0-9a-f]{6}$", value):
        return ""
    return f"#{color.foreground_color(value)}"


@library.filter()
@register.filter()
def multiply(x, y):
    """Return x * y."""
    if x is None or y is None:
        return None
    return x * y


@library.filter()
@register.filter()
def divide(x, y):
    """Return x/y (rounded).

    Args:
        x (int or float): dividend number
        y (int or float): divisor number

    Returns:
        (int): x/y (rounded)

    Examples:
        >>> divide(10, 3)
        3
    """
    if x is None or y is None:
        return None
    return round(x / y)


@library.filter()
@register.filter()
def percentage(x, y):
    """Return x/y as a percentage.

    Args:
        x (int or float): dividend number
        y (int or float): divisor number

    Returns:
        (int): x/y as a percentage

    Examples:
        >>> percentage(2, 10)
        20

    """
    if x is None or y is None:
        return None
    return round(x / y * 100)


@library.filter()
@register.filter()
def get_docs_url(model):
    """Return the documentation URL for the specified model, if it can be found/predicted.

    - Core models, as of 2.0, are usually at `docs/user-guide/core-data-model/{app_label}/{model_name}.html`.
        - Models in the `extras` app are usually at `docs/user-guide/platform-functionality/{model_name}.html`.
    - Apps (plugins) are expected to be documented within their package at
      ``docs/models/{model_name}.html`` and are served dynamically through
      the ``AppDocsView`` endpoint (``/docs/<app_name>/<path>``).

    Any model can define a `documentation_static_path` class attribute if it needs to override the above expectations.

    If a file doesn't exist at the expected static path, this will return None.

    Args:
        model (models.Model): Instance of a Django model

    Returns:
        (Union[str, None]): static URL for the documentation of the object or None if not found.

    Example:
        >>> get_docs_url(location_instance)
        "static/docs/user-guide/core-data-model/dcim/location.html"
        >>> get_docs_url(virtual_server_instance)
        "static/docs/user-guide/core-data-model/load-balancers/virtualserver.html"
        >>> get_docs_url(example_model)
        "/docs/example-app/models/examplemodel.html"
    """
    if hasattr(model, "documentation_static_path"):
        path = model.documentation_static_path
    elif model._meta.app_label in settings.PLUGINS:
        app_label = model._meta.app_label
        app_config = apps.get_app_config(app_label)
        app_base_url = getattr(app_config, "base_url", None) or app_config.label
        path = f"models/{model._meta.model_name}.html"
        # Check that the file actually exists inside the app's docs folder
        try:
            base_dir = resources.files(app_label) / "docs"
            file_path = base_dir / path
            if file_path.is_file():
                return reverse("docs_file", kwargs={"app_base_url": app_base_url, "path": path})
        except ModuleNotFoundError:
            pass
        logger.debug("No documentation found for %s (expected at %s)", type(model), path)
        # define path to try to get static
        path = f"{model._meta.app_label}/docs/models/{model._meta.model_name}.html"
    elif model._meta.app_label == "extras":
        path = f"docs/user-guide/platform-functionality/{model._meta.model_name}.html"
    else:
        path = (
            f"docs/user-guide/core-data-model/{model._meta.app_label.replace('_', '-')}/{model._meta.model_name}.html"
        )

    # Check to see if documentation exists in any of the static paths.
    if find(path):
        return static(path)
    logger.debug("No documentation found for %s (expected to find it at %s)", type(model), path)
    return None


@library.filter()
@register.filter()
def has_perm(user, permission: str):
    """Simple wrapper for `user.has_perm()` - True if the user has the specific permission, else False."""
    return user.has_perm(permission)


@library.filter()
@register.filter()
def has_perms(user, permissions_list):
    """
    Return True if the user has *all* permissions in the list.
    """
    return user.has_perms(permissions_list)


@library.filter()
@register.filter()
def has_one_or_more_perms(user, permissions_list):
    """
    Return True if the user has *at least one* permissions in the list.
    """

    for permission in permissions_list:
        if user.has_perm(permission):
            return True
    return False


@library.filter()
@register.filter()
def split(string, sep=","):
    """Split a string by the given value (default: comma)

    Args:
        string (str): string to split into a list
        sep (str default=,): separator to look for in the string

    Returns:
        (list[str]): List of string, if the separator wasn't found, list of 1
    """
    return string.split(sep)


@library.filter()
@register.filter()
def as_range(n):
    """Return a range of n items.

    Args:
        n (int, str): Number of element in the range

    Returns:
        (Union[list, Range]): range function from o to the value provided. Returns an empty list if n is not valid.

    Example:
        {% for i in record.ancestors.count|as_range %}
            <i class="mdi mdi-circle-small"></i>
        {% endfor %}
    """
    try:
        int(n)
    except (TypeError, ValueError):
        return []
    return range(int(n))


@library.filter()
@register.filter()
def meters_to_feet(n):
    """Convert a length from meters to feet.

    Args:
        n (int, float, str): Number of meters to convert

    Returns:
        (float): Value in feet
    """
    return float(n) * 3.28084


@library.filter()
@register.filter()
def get_item(d, key):
    """Access a specific item/key in a dictionary

    Args:
        d (dict): dictionary containing the data to access
        key (str): name of the item/key to access

    Returns:
        (any): Value of the item in the dictionary provided

    Example:
        >>> get_item(data, key)
        "value"
        >>> get_item({}, "hello")
        None
        >>> get_item("hello", "some_key")
        None
    """
    if not isinstance(d, dict):
        return None
    return d.get(key)


@register.filter()
def settings_or_config(key, app_name=None):
    """Get a value from Django settings/Constance, or from an app's `PLUGINS_CONFIG` (Django template filter).

    Passing `app_name` returns a value from that app's `PLUGINS_CONFIG`. This is supported only in the
    Django template filter, which is usable from trusted server-side HTML templates.
    For core settings/config, only non-sensitive allowlisted values may be read;
    requesting any other setting is treated as though it does not exist.
    """
    if app_name:
        return get_app_settings_or_config(app_name, key)
    if not config.is_template_exposable_setting(key):
        # Treat a non-exposable setting as though it does not exist.
        raise AttributeError(key)
    return config.get_settings_or_config(key)


# Using name="settings_or_config" allows us to define the same filter as above in both places with different function names.
# This is for backwards compatibility with existing Jinja2 templates that may legitimately use the "settings_or_config" filter.
@library.filter(name="settings_or_config")
def settings_or_config_jinja(key, app_name=None):
    """Get a value from Django settings or Constance configuration (Jinja template filter).

    Unlike the Django template filter, this Jinja variant does not support the `app_name` argument:
    user-authored templates must not be able to read arbitrary app `PLUGINS_CONFIG` values, which may
    contain secrets. Only non-sensitive allowlisted settings and Constance configuration may be read.
    """
    if app_name is not None:
        raise ValueError("The 'settings_or_config' filter does not support the 'app_name' argument in Jinja templates.")
    return settings_or_config(key)


@library.filter()
@register.filter()
def quote_string(value):
    """Add literal quote characters around the provided value if it's a string."""
    if isinstance(value, str):
        return f'"{value}"'
    return value


@library.filter()
def slugify(value):
    """Return a slugified version of the value."""
    return django_slugify(value)


@library.filter()
@register.filter()
def render_uptime(seconds):
    """Format a value in seconds to a human readable value.

    Example:
        >>> render_uptime(1024768)
        "11 days 20 hours 39 minutes"
    """
    try:
        seconds = int(seconds)
    except ValueError:
        return placeholder(seconds)
    delta = datetime.timedelta(seconds=seconds)
    uptime_hours = delta.seconds // 3600
    uptime_minutes = delta.seconds // 60 % 60
    return format_html(
        "{} {} {} {} {} {}",
        delta.days,
        "days" if delta.days != 1 else "day",
        uptime_hours,
        "hours" if uptime_hours != 1 else "hour",
        uptime_minutes,
        "minutes" if uptime_minutes != 1 else "minute",
    )


@library.filter()
@register.filter()
def dbm(value):
    """Display value as dBm."""
    return f"{value} dBm" if value else placeholder(value)


@library.filter()
@register.filter()
def hyperlinked_field(value, hyperlink=None):
    """Render a value as a hyperlink, or as plain text if the link's scheme is not in `ALLOWED_URL_SCHEMES`."""
    if not value:
        return placeholder(value)
    hyperlink = hyperlink or value
    if not url_scheme_is_allowed(hyperlink):
        return escape(value)
    return format_html('<a href="{}">{}</a>', hyperlink, value)


@library.filter()
@register.filter()
def render_content_types(value):
    """Render sorted by model and app_label ContentTypes value"""
    if not value.exists():
        return HTML_NONE
    output = format_html("<ul>")
    sorted_value = value.order_by("app_label", "model")
    for content_type in sorted_value:
        output += format_html("<li>{content_type}</li>", content_type=content_type)
    output += format_html("</ul>")

    return output


@library.filter()
@register.filter()
def render_ancestor_hierarchy(value):
    """Renders a nested HTML list representing the hierarchy of ancestors for a given object, with an optional location type."""

    if not value or not hasattr(value, "ancestors"):
        return HTML_NONE

    result = format_html('<ul class="nb-tree-hierarchy">')
    append_to_result = format_html("</ul>")

    for ancestor in value.ancestors():
        nestable_tag = format_html('<span title="nestable">↺</span>' if getattr(ancestor, "nestable", False) else "")

        if getattr(ancestor, "location_type", None):
            location_type = hyperlinked_object(ancestor.location_type, "name")
            location_type = format_html("({})", location_type) if location_type else ""
            result += format_html(
                "<li>{value} {location_type} {nestable_tag}<ul>",
                value=hyperlinked_object(ancestor, "name"),
                location_type=location_type,
                nestable_tag=nestable_tag,
            )
        else:
            result += format_html(
                "<li>{value} {nestable_tag} <ul>",
                value=hyperlinked_object(ancestor, "name"),
                nestable_tag=nestable_tag,
            )
        append_to_result = format_html("</ul></li>") + append_to_result

    nestable_tag = format_html('<span title="nestable">↺</span>') if getattr(value, "nestable", False) else ""

    if getattr(value, "location_type", None):
        location_type = hyperlinked_object(value.location_type, "name")
        location_type = format_html("({})", location_type) if location_type else ""
        result += format_html(
            "<li><strong>{value} {location_type} {nestable_tag}</strong></li>",
            value=hyperlinked_object(value, "name"),
            location_type=location_type,
            nestable_tag=nestable_tag,
        )

    else:
        result += format_html(
            "<li><strong>{value} {nestable_tag}</strong></li>",
            value=hyperlinked_object(value, "name"),
            nestable_tag=nestable_tag,
        )
    result += append_to_result

    return result


@library.filter()
@register.filter()
def render_address(address):
    if address:
        map_link = format_html(
            '<a href="https://maps.google.com/?q={}" target="_blank" class="btn btn-primary btn-xs">'
            '<i class="mdi mdi-map-marker"></i> Map it</a>',
            quote_plus(address),
        )
        address = format_html_join("", "{}<br>", ((line,) for line in address.split("\n")))
        return format_html('<div class="float-end d-print-none">{}</div>{}', map_link, address)
    return HTML_NONE


@register.filter()
def render_m2m(queryset, full_listing_link, verbose_name_plural, max_visible=5):
    total_count = queryset.count()
    display_count = min(total_count, max_visible)
    if not display_count:
        return HTML_NONE

    items = [hyperlinked_object(record) for record in queryset[:display_count]]

    remaining = total_count - display_count
    if remaining > 0:
        link = format_html('<a href="{}">... View {} more {}</a>', full_listing_link, remaining, verbose_name_plural)
        items.append(link)

    return format_html_join("", "<div>{}</div>", ((item,) for item in items)) if items else HTML_NONE


@library.filter()
@register.filter()
def render_button_class(value):
    """
    Render a string as a styled HTML button using Bootstrap classes.

    Args:
        value (str): A string representing the button class (e.g., 'primary').

    Returns:
        (str): HTML string for a button with the given class.

    Example:
        >>> render_button_class("primary")
        '<button class="btn btn-primary">primary</button>'
    """
    if value:
        base = value.split()[0]
        return format_html(
            '<button class="btn btn-{}">{}</button>',
            base.lower() if base.lower() != "default" else "secondary",
            base.capitalize(),
        )
    return ""


def render_job_run_link(value):
    """
    Render the job as a hyperlink to its 'run' view using the class_path.

    Args:
        value (Job): The job object.

    Returns:
        (str): HTML anchor tag linking to the job's run view.
    """
    if hasattr(value, "class_path"):
        url = reverse("extras:job_run_by_class_path", kwargs={"class_path": value.class_path})
        return format_html('<a href="{}">{}</a>', url, value)
    return str(value)


@library.filter()
@register.filter()
def label_list(value, suffix=""):
    """Render a list of values with optional suffix (like 'MHz') as span labels."""
    if not value:
        return HTML_NONE
    return format_html_join(
        " ",
        '<span class="badge bg-secondary">{0}{1}</span>',
        ((item, suffix) for item in value),
    )


@library.filter()
@register.filter()
def format_timezone(time_zone):
    """
    Return a human-readable representation of a time zone including:
      - Time zone name and UTC offset on the first line
      - Local date and time on the next line (in smaller font)
    """
    if not time_zone:
        return HTML_NONE

    now = datetime.datetime.now(time_zone)

    # Locale-aware formatting (respects USE_L10N + active locale)
    local_time = date_format(now, format="DATETIME_FORMAT", use_l10n=True)

    result = f"{time_zone} (UTC {now.strftime('%z')})<br><small>{_('Local time')}: {local_time}</small>"
    return format_html(result)


#
# Tags
#


@register.simple_tag()
def get_attr(obj, attr, default=None):
    return getattr(obj, attr, default)


def _base_querystring(request, **kwargs):
    querydict = request.GET.copy()
    for k, v in kwargs.items():
        if v is not None:
            querydict[k] = str(v)
        elif k in querydict:
            querydict.pop(k)
    query_string = querydict.urlencode(safe="/")
    if query_string:
        return "?" + query_string
    else:
        return ""


# TODO: Remove this tag in Nautobot 3.0.


@register.simple_tag()
@deprecation.method_deprecated(
    "Leverage `legacy_querystring` instead of `querystring` if this templatetag is required. In Nautobot 3.0, "
    "`querystring` will be removed in preparation for Django 5.2 in which there is a built-in querystring tag "
    "that operates differently. You may find that `django_querystring` is more appropriate for your use case "
    "and is a replica of Django 5.2's `querystring` templatetag."
)
def querystring(request, **kwargs):
    return _base_querystring(request, **kwargs)


@register.simple_tag()
def legacy_querystring(request, **kwargs):
    return _base_querystring(request, **kwargs)


# Note: This is vendored from Django 5.2
@register.simple_tag(name="django_querystring", takes_context=True)
def django_querystring(context, query_dict=None, **kwargs):
    """
    Add, remove, and change parameters of a ``QueryDict`` and return the result
    as a query string. If the ``query_dict`` argument is not provided, default
    to ``request.GET``.

    For example::

        {% django_querystring foo=3 %}

    To remove a key::

        {% django_querystring foo=None %}

    To use with pagination::

        {% django_querystring page=page_obj.next_page_number %}

    A custom ``QueryDict`` can also be used::

        {% django_querystring my_query_dict foo=3 %}
    """
    if query_dict is None:
        query_dict = context["request"].GET
    params = query_dict.copy()
    for key, value in kwargs.items():
        if value is None:
            if key in params:
                del params[key]
        elif isinstance(value, Iterable) and not isinstance(value, str):
            params.setlist(key, value)
        else:
            params[key] = value
    if not params and not query_dict:
        return ""
    query_string = params.urlencode()
    return f"?{query_string}"


@register.simple_tag()
def table_config_button(table, table_name=None, extra_classes="", disabled=False):
    if table_name is None:
        table_name = table.__class__.__name__
    html_template = """<button
            type="button"
            class="btn border-0 float-end rounded-0 text-end text-secondary {}"
            data-nb-toggle="drawer"
            data-nb-target="#{}_config"
            {}
            title="Configure table"
            aria-controls="{}_config"
            aria-expanded="false"
        >
            <span class="mdi mdi-cog" aria-hidden="true"></span>
            <span class="visually-hidden">Configure</span>
        </button>"""
    return format_html(html_template, extra_classes, table_name, "disabled" if disabled else "", table_name)


@register.simple_tag()
def searchable_fields_for_content_type(content_type):
    """Return the fields searchable via the list-view search bar for the given ContentType's model.

    Returns `None` if `content_type` is falsy, its model can't be resolved, or the model's FilterSet does
    not define a `q` `SearchFilter`. Used to render the search bar help tooltip.
    """
    if not content_type:
        return None
    model = content_type.model_class()
    if model is None:
        return None
    return lookup.get_searchable_fields_for_model(model)


@register.inclusion_tag("utilities/templatetags/utilization_graph.html")
def utilization_graph(utilization_data, warning_threshold=75, danger_threshold=90):
    """Wrapper for a horizontal bar graph indicating a percentage of utilization from a tuple of data.

    Takes the utilization_data that is a namedtuple with numerator and denominator field names and passes them into
    the utilization_graph_raw_data to handle the generation graph data.

    Args:
        utilization_data (UtilizationData): Namedtuple with numerator and denominator keys
        warning_threshold (int, optional): Warning Threshold Value. Defaults to 75.
        danger_threshold (int, optional): Danger Threshold Value. Defaults to 90.

    Returns:
        (dict): Dictionary with utilization, warning threshold, danger threshold, utilization count, and total count for
                display
    """
    # See https://github.com/nautobot/nautobot/issues/1169
    # If `get_utilization()` threw an exception, utilization_data will be an empty string
    # rather than a UtilizationData instance. Avoid a potentially confusing exception in that case.
    if not isinstance(utilization_data, data.UtilizationData):
        return {}
    return utilization_graph_raw_data(
        numerator=utilization_data.numerator,
        denominator=utilization_data.denominator,
        warning_threshold=warning_threshold,
        danger_threshold=danger_threshold,
    )


@register.inclusion_tag("utilities/templatetags/utilization_graph.html")
def utilization_graph_raw_data(numerator, denominator, warning_threshold=75, danger_threshold=90):
    """Display a horizontal bar graph indicating a percentage of utilization.

    Args:
        numerator (int): Numerator for creating a percentage
        denominator (int): Denominator for creating a percentage
        warning_threshold (int, optional): Warning Threshold Value. Defaults to 75.
        danger_threshold (int, optional): Danger Threshold Value. Defaults to 90.

    Returns:
        (dict): Dictionary with utilization, warning threshold, danger threshold, utilization count, and total count for
                display
    """
    # Check for possible division by zero error
    if denominator == 0:
        utilization = 0
    else:
        utilization = int(float(numerator) / denominator * 100)

    return {
        "utilization": utilization,
        "warning_threshold": warning_threshold,
        "danger_threshold": danger_threshold,
        "utilization_count": numerator,
        "total_count": denominator,
    }


@register.inclusion_tag("utilities/templatetags/tag.html")
def tag(tag, url_name=None):  # pylint: disable=redefined-outer-name
    """
    Display a tag, optionally linked to a filtered list of objects.
    """
    return {
        "tag": tag,
        "url_name": url_name,
    }


@register.inclusion_tag("utilities/templatetags/badge.html")
def badge(value, show_empty=False):
    """
    Display the specified number as a badge.
    """
    return {
        "value": value,
        "show_empty": show_empty,
    }


@register.inclusion_tag("utilities/templatetags/table_config_form.html")
def table_config_form(table, table_name=None):
    return {
        "table_name": table_name or table.__class__.__name__,
        "table_config_form": forms.TableConfigForm(table=table),
    }


@register.inclusion_tag("utilities/templatetags/filter_form_drawer.html")
def filter_form_drawer(
    filter_form,
    dynamic_filter_form,
    model_plural_name,
    filter_params,
    filter_form_name="FilterForm",
    dynamic_filter_form_name="DynamicFilterForm",
):
    return {
        "model_plural_name": model_plural_name,
        "filter_form": filter_form,
        "filter_form_name": filter_form_name,
        "filter_params": filter_params,
        "dynamic_filter_form": dynamic_filter_form,
        "dynamic_filter_form_name": dynamic_filter_form_name,
    }


@register.inclusion_tag("utilities/templatetags/saved_view_modal.html")
def saved_view_modal(
    params,
    view,
    model,
    request,
):
    from nautobot.extras.forms import SavedViewModalForm
    from nautobot.extras.utils import fixup_filterset_query_params, get_saved_view_or_none

    sort_order = []
    per_page = None
    table_changes_pending = False
    all_filters_removed = False
    current_saved_view = None
    current_saved_view_pk = None
    non_filter_params = [
        "all_filters_removed",
        "page",
        "per_page",
        "sort",
        "saved_view",
        "table_changes_pending",
        "clear_view",
    ]
    param_dict = {}
    filters_applied = fixup_filterset_query_params(parse_qs(params), view, non_filter_params)

    view_class = lookup.get_view_for_model(model, "List")
    table_name = None
    if hasattr(view_class, "table"):
        table_name = view_class.table.__name__
    if hasattr(view_class, "table_class"):
        table_name = view_class.table_class.__name__

    for param in non_filter_params:
        if param == "saved_view":
            current_saved_view_pk = filters_applied.pop(param, None)
            if current_saved_view_pk:
                current_saved_view_pk = current_saved_view_pk[0]
                current_saved_view = get_saved_view_or_none(current_saved_view_pk)
                if current_saved_view is None:
                    messages.error(request, f"Saved view {current_saved_view_pk} not found")

        elif param == "table_changes_pending":
            table_changes_pending = filters_applied.pop(param, False)
        elif param == "all_filters_removed":
            all_filters_removed = filters_applied.pop(param, False)
        elif param == "per_page":
            per_page = filters_applied.pop(param, None)
        elif param == "sort":
            sort_order = filters_applied.pop(param, [])
        elif param == "clear_view":
            filters_applied.pop(param, False)

    if filters_applied:
        param_dict["filter_params"] = filters_applied
    else:
        if (current_saved_view is not None and all_filters_removed) or (current_saved_view is None):
            # user removed all the filters in a saved view
            param_dict["filter_params"] = {}
        elif current_saved_view is not None:
            # user did not make any changes to the saved view filter params
            param_dict["filter_params"] = current_saved_view.config.get("filter_params", {})

    if current_saved_view is not None and not table_changes_pending:
        # user did not make any changes to the saved view table config
        view_table_config = current_saved_view.config.get("table_config", {}).get(f"{table_name}", None)
        if view_table_config is not None:
            param_dict["table_config"] = view_table_config.get("columns", [])
        view_table_order = current_saved_view.config.get("table_order", {}).get(f"{table_name}", None)
        if view_table_order is not None:
            param_dict["table_order"] = view_table_order.get("columns_order", [])
    else:
        # display default user display
        if request.user is not None and not isinstance(request.user, AnonymousUser):
            param_dict["table_config"] = request.user.get_config(f"tables.{table_name}.columns")
            param_dict["table_order"] = request.user.get_config(f"tables.{table_name}.columns_order")
    # If both are not available, do not display table_config

    if per_page:
        # user made changes to saved view pagination count
        param_dict["per_page"] = per_page
    elif current_saved_view is not None and not per_page:
        # no changes made, display current saved view pagination count
        param_dict["per_page"] = current_saved_view.config.get(
            "pagination_count", config.get_settings_or_config("PAGINATE_COUNT", fallback=PAGINATE_COUNT_DEFAULT)
        )
    else:
        # display default pagination count
        param_dict["per_page"] = config.get_settings_or_config("PAGINATE_COUNT", fallback=PAGINATE_COUNT_DEFAULT)

    if sort_order:
        # user made changes to saved view sort order
        param_dict["sort_order"] = sort_order
    elif current_saved_view is not None and not sort_order:
        # no changes made, display current saved view sort order
        param_dict["sort_order"] = current_saved_view.config.get("sort_order", [])
    else:
        # no sorting applied
        param_dict["sort_order"] = []

    param_dict = json.dumps(param_dict, indent=4, sort_keys=True, ensure_ascii=False)
    return {
        "form": SavedViewModalForm(),
        "params": params,
        "param_dict": param_dict,
        "view": view,
    }


@register.inclusion_tag("utilities/templatetags/dynamic_group_assignment_modal.html")
def dynamic_group_assignment_modal(request, content_type):
    from nautobot.extras.forms import DynamicGroupBulkAssignForm

    return {
        "request": request,
        "form": DynamicGroupBulkAssignForm(model=content_type.model_class()),
    }


@register.inclusion_tag("utilities/templatetags/modal_form_as_dialog.html")
def modal_form_as_dialog(form, editing=False, form_name=None, obj=None, obj_type=None):
    """Generate a form in a modal view.

    Create an overlaying modal view which holds a Django form.

    Inside of the template the template tag needs to be used with the correct inputs. A button will
    also need to be create to open and close the modal. See below for an example:

    ```
    {% modal_form_as_dialog form editing=False form_name="CreateDevice" obj=obj obj_type="Device" %}
    <a class="btn btn-primary" data-toggle="modal" data-target="#CreateDevice_form" title="Query Form">Create Device</a>
    ```
    Args:
        form (django.form.Forms): Django form object.
        editing (bool, optional): Is the form creating or editing an object? Defaults to False for create.
        form_name ([type], optional): Name of form. Defaults to None. If None get name from class name.
        obj (django.model.Object, optional): If editing an existing model object, the object needs to be passed in. Defaults to None.
        obj_type (string, optional): Used in title of form to display object type. Defaults to None.

    Returns:
        (dict): Passed in values used to render HTML.
    """
    return {
        "editing": editing,
        "form": form,
        "form_action_url": form.get_action_url(),
        "form_name": form_name or form.__class__.__name__,
        "obj": obj,
        "obj_type": obj_type,
    }


@register.inclusion_tag("utilities/templatetags/advanced_filter_indicator.html")
def advanced_filter_indicator(basic_filter_form, filter_params):
    """
    Display Advanced filter indicator if there are filters applied which are not visible in Basic filter form.
    """
    is_visible = False
    if basic_filter_form and filter_params:
        basic_filter_form_field_names = [field.name for field in basic_filter_form.visible_fields()]
        for filter_param in filter_params:
            if filter_param["name"] not in basic_filter_form_field_names or filter_param["name"] == "q":
                is_visible = True
                break
    return {"is_visible": is_visible}


@register.inclusion_tag("utilities/templatetags/toast.html")
def toast(
    content,
    autohide=None,
    buttons=None,
    delay=5000,
    dismissible=True,
    html_id=None,
    icon=None,
    status=None,
    title="",
):
    """Render a toast notification.

    It is recommended to append toasts to the `#toast-messages` container, which is how the notifications created
    using the Django messages framework behave. This toast container is out-of-the-box marked as the page's live
    region, and automatically shows and dismisses toasts via `messages.js` frontend scripting.

    All markup-bearing arguments (`buttons`, `content`, `icon`, `title`) are rendered with Django autoescaping, so
    plain strings are escaped and only `SafeString` values are treated as HTML. Preferably, build them with
    `format_html` in Python.

    Args:
        content (str): Toast body. Escaped unless it is a `SafeString`.
        autohide (Optional[bool]): Whether the toast dismisses itself after `delay`. Defaults to `True`, except
            when `buttons` are given, so toasts requiring a response are not dismissed before they can be acted on.
        buttons (Optional[str]): Markup for the toast footer, typically call-to-action buttons. Escaped unless it
            is a `SafeString`.
        delay (int): Milliseconds before an autohiding toast dismisses itself. Defaults to `5000`.
        dismissible (bool): Whether to render a close button. Defaults to `True`.
        html_id (Optional[str]): HTML `id` of the toast. Generated if not given.
        icon (Optional[str]): Markup for the toast header icon. Escaped unless it is a `SafeString`.
            Defaults to an icon derived from `status`.
        status (Optional[str]): Contextual status: one of `danger`, `info`, `primary`, `secondary`, `success`,
            or `warning`. Selects both the toast styling and the default `icon`.
        title (str): Toast header text. Escaped unless it is a `SafeString`.

    Returns:
        (dict): Template context for `utilities/templatetags/toast.html`.

    Example:
        {% toast content="Device created." status="success" title="Success" %}
    """
    if autohide is None:
        autohide = not buttons

    if not html_id:
        html_id = f"toast_{uuid.uuid4()}"

    if not icon:
        if status == "primary":
            icon = format_html(
                """
                    <img
                        aria-hidden="true"
                        alt=""
                        class="flex-grow-0 flex-shrink-0 my-n2"
                        src="{}"
                        style="width: 1.25rem;"
                    >
                """,
                static("img/nautobot_chevron.svg"),
            )
        else:
            mdi = {
                "danger": "mdi-alert-circle-outline",
                "info": "mdi-information-outline",
                "success": "mdi-check-circle-outline",
                "warning": "mdi-alert-outline",
            }.get(status, "mdi-lightbulb-on-outline")
            icon = format_html('<span aria-hidden="true" class="mdi {}"></span>', mdi)

    return {
        "autohide": autohide,
        "buttons": buttons,
        "content": content,
        "delay": delay,
        "dismissible": dismissible,
        "html_id": html_id,
        "icon": icon,
        "status": status,
        "title": title,
    }


@register.simple_tag
def custom_branding_or_static(branding_asset, static_asset=None):
    """
    Return the URL of an asset, honoring the following precedence:

    1. Custom branding configured via `settings.BRANDING_FILEPATHS` (relative to MEDIA_ROOT/MEDIA_URL).
    2. The static asset for the active Nautobot edition, falling back to the "community" asset for any
       branding key the edition does not override.
    3. The caller-provided `static_asset`, used as a backup for branding keys not defined for any edition.
    """
    if settings.BRANDING_FILEPATHS.get(branding_asset):
        url = f"{settings.MEDIA_URL}{settings.BRANDING_FILEPATHS.get(branding_asset)}"

    # TODO(4.0): Remove. Honor a custom `icon_32` for the navbar (the pre-`navbar_icon` key) for back-compatibility.
    elif branding_asset == "navbar_icon" and settings.BRANDING_FILEPATHS.get("icon_32"):
        url = f"{settings.MEDIA_URL}{settings.BRANDING_FILEPATHS.get('icon_32')}"
    else:
        nautobot_edition_for_asset = config.get_nautobot_edition()
        assets_for_edition = NAUTOBOT_STATIC_ASSETS.get(
            nautobot_edition_for_asset, NAUTOBOT_STATIC_ASSETS[NautobotEditionChoices.DEFAULT]
        )
        # TODO(4.0): Remove the `static_asset` parameter and this backup. It is retained only for
        # backward compatibility with callers of the previous two-argument signature; the edition map is
        # now the source of stock asset defaults.
        # The edition asset wins for known keys; `static_asset` is the backup for anything else.
        static_asset = assets_for_edition.get(branding_asset, static_asset)
        url = StaticNode.handle_simple(static_asset)
    return add_nautobot_version_query_param_to_url(url)


@register.simple_tag
def support_message():
    """
    Return the configured support message (if any) or else the default.
    """
    try:
        message = config.get_settings_or_config("SUPPORT_MESSAGE")
    except AttributeError:
        message = ""
    if not message:
        message = DEFAULT_SUPPORT_MESSAGE
    return render_markdown(message)


@register.simple_tag
def versioned_static(file_path):
    """Returns a versioned static file URL with a query parameter containing the version number."""
    url = static(file_path)
    return add_nautobot_version_query_param_to_url(url)


@register.simple_tag
def tree_hierarchy_ui_representation(tree_depth, hide_hierarchy_ui, base_depth=0):
    """Generates a visual representation of a tree record hierarchy using dots.

    Args:
        tree_depth (range): A range representing the depth of the tree nodes.
        hide_hierarchy_ui (bool): Indicates whether to hide the hierarchy UI.
        base_depth (int, optional): Starting depth (number of dots to skip rendering).

    Returns:
        (str): A string containing dots (representing hierarchy levels) if `hide_hierarchy_ui` is False,
             otherwise an empty string.
    """
    if hide_hierarchy_ui or tree_depth == 0:
        return ""
    if isinstance(base_depth, int):  # may be an empty string
        tree_depth = tree_depth[base_depth:]
    ui_representation = " ".join(['<i class="mdi mdi-circle-small"></i>' for _ in tree_depth])
    return mark_safe(ui_representation)  # ruff: ignore[suspicious-mark-safe-usage]  # OK here since its just the `i` tag


@library.filter()
@register.filter()
def hyperlinked_object_with_color(obj):
    """Render the display view of an object."""
    if obj:
        content = f'<span class="badge" style="color: {fgcolor(obj.color)}; background-color: #{obj.color}">{hyperlinked_object(obj)}</span>'
        return format_html(content)
    return HTML_NONE


@register.filter()
def queryset_to_pks(obj):
    """Return all object UUIDs as a string separated by `,`"""
    result = list(obj.values_list("pk", flat=True)) if obj else []
    result = [str(entry) for entry in result]
    return ",".join(result)


@register.filter()
def hyperlinked_object_target_new_tab(value, field="display"):
    """Render and link to a Django model instance, if any, or render a placeholder if not.

    Similar to the hyperlinked_object filter, but passes attributes needed to open the link in new tab.

    Uses the specified object field if available, otherwise uses the string representation of the object.
    If the object defines `get_absolute_url()` this will be used to hyperlink the displayed object;
    additionally if there is an `object.description` this will be used as the title of the hyperlink.

    Args:
        value (Union[django.db.models.Model, None]): Instance of a Django model or None.
        field (Optional[str]): Name of the field to use for the display value. Defaults to "display".

    Returns:
        (str): String representation of the value (hyperlinked if it defines get_absolute_url()) or a placeholder.

    Examples:
        >>> hyperlinked_object_target_new_tab(device)
        '<a href="/dcim/devices/3faafe8c-bdd6-4317-88dc-f791e6988caa/" target="_blank" rel="noreferrer">Device 1</a>'
        >>> hyperlinked_object_target_new_tab(device_role)
        '<a href="/dcim/device-roles/router/" title="Devices that are routers, not switches" target="_blank" rel="noreferrer">Router</a>'
        >>> hyperlinked_object_target_new_tab(None)
        '<span class="text-secondary">&mdash;</span>'
        >>> hyperlinked_object_target_new_tab("Hello")
        'Hello'
        >>> hyperlinked_object_target_new_tab(location)
        '<a href="/dcim/locations/leaf/" target="_blank" rel="noreferrer">Root → Intermediate → Leaf</a>'
        >>> hyperlinked_object_target_new_tab(location, "name")
        '<a href="/dcim/locations/leaf/" target="_blank" rel="noreferrer">Leaf</a>'
    """
    return _build_hyperlink(value, field, target="_blank", rel="noreferrer")


@library.filter(name="hyperlinked_object_target_new_tab")
def _jinja_hyperlinked_object_target_new_tab(value, field="display"):
    """The `hyperlinked_object_target_new_tab` filter as user-authored Jinja templates see it.

    See `_jinja_hyperlinked_object()` for why it differs from the Django filter.
    """
    return _build_hyperlink(value, field, target="_blank", rel="noreferrer", deny_template_denied_objects=True)


@register.filter()
def get_object_link(value):
    """Function to retrieve just absolute url to the given model instance.

    Args:
        value (Union[django.db.models.Model, None]): Instance of a Django model or None.

    Returns:
        (str): url to the object if it defines get_absolute_url(), empty string otherwise.
    """
    if value is None:
        return ""

    if hasattr(value, "get_absolute_url"):
        return value.get_absolute_url()

    return ""


def _build_hyperlink(value, field="", target="", rel="", deny_template_denied_objects=False):
    """Internal function used by filters to build hyperlinks.

    Args:
        value (Union[django.db.models.Model, None]): Instance of a Django model or None.
        field (Optional[str]): Name of the field to use for the display value. Defaults to "display".
        target (Optional[str]): Location to open the linked document.  Defaults to "" which is _self.
        rel (Optional[str]): Relationship between current document and linked document. Defaults to "".
        deny_template_denied_objects (Optional[bool]): Refuse to display an object of an app that user-authored
            templates cannot reach, as `value` or as the attribute named by `field`. Defaults to False.

    Returns:
        (str): String representation of the value (hyperlinked if it defines get_absolute_url()) or a placeholder.
    """
    if value is None:
        return placeholder(value)

    # `field` comes from the template, and is read here rather than through the sandbox's attribute hook,
    # so the same refusals of private attributes and sensitive fields have to be applied explicitly.
    if field.startswith("_"):
        raise SecurityError(f"{field} is a private attribute and cannot be accessed from a template.")
    if deny_template_denied_objects and is_template_denied_object(value):
        raise SecurityError(f"{type(value).__name__} objects cannot be accessed from a template.")
    deny_sensitive_field_attribute(value, field)

    attributes = {}
    display = getattr(value, field) if hasattr(value, field) else str(value)
    if deny_template_denied_objects and is_template_denied_object(display):
        raise SecurityError(f"{field} refers to an object that cannot be accessed from a template.")
    if hasattr(value, "get_absolute_url"):
        try:
            attributes["href"] = value.get_absolute_url()
            if hasattr(value, "description") and value.description:
                attributes["title"] = value.description
            if target:
                attributes["target"] = target
            if rel:
                attributes["rel"] = rel
            return format_html("<a {}>{}</a>", format_html_join(" ", '{}="{}"', attributes.items()), display)
        except AttributeError:
            pass
    return format_html("{}", display)


@register.simple_tag(takes_context=True)
def saved_view_title(context, mode: Literal["html", "plain"] = "html"):
    """
    Creates a formatted title that includes saved view information.
    Usage: <h1>{{ title }}{% saved_view_title "html" %}</h1>
    """
    new_changes_not_applied = context.get("new_changes_not_applied", False)
    current_saved_view = context.get("current_saved_view")

    if not current_saved_view:
        return ""

    if new_changes_not_applied:
        title = format_html(' — <i title="Pending changes not saved">{}</i>', current_saved_view.name)
    else:
        title = format_html(" — {}", current_saved_view.name)

    if mode == "plain":
        return strip_tags(title)

    return title


@register.inclusion_tag("echarts/echarts.html")
def render_echart(chart, chart_config, chart_container_id, chart_width="100%", chart_height="32rem"):
    """
    Render ECharts chart with provided chart object and config.
    """
    return {
        "chart": chart,
        "chart_config": chart_config,
        "chart_width": chart_width,
        "chart_height": chart_height,
        "chart_container_id": chart_container_id,
    }


# https://www.djangosnippets.org/snippets/545/
@register.tag(name="captureas")
def do_captureas(parser, token):
    try:
        _, args = token.contents.split(None, 1)
    except ValueError as err:
        raise template.TemplateSyntaxError("'captureas' node requires a variable name.") from err
    nodelist = parser.parse(("endcaptureas",))
    parser.delete_first_token()
    return CaptureasNode(nodelist, args)


class CaptureasNode(template.Node):
    def __init__(self, nodelist, varname):
        self.nodelist = nodelist
        self.varname = varname

    def render(self, context):
        output = self.nodelist.render(context)
        output = output.strip()
        context[self.varname] = mark_safe(output)  # ruff: ignore[suspicious-mark-safe-usage]  # we already rendered it, so it's 'safe' now?
        return ""
