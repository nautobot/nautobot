"""Jinja2 environment used to render user-authored templates.

Nautobot renders user-authored Jinja2 templates (Custom Links, Computed Fields, Export Templates,
Webhooks, Job Buttons, Secret parameters, data validation rules, etc.) with a live model instance
in the template context. The stock `jinja2.sandbox.SandboxedEnvironment` only blocks
underscore/dunder attributes and callables marked `alters_data`/`@unsafe`, which leaves the
Django ORM's chain from a model instance to a raw database cursor reachable. It also enforces its
`is_safe_callable` check only for calls compiled to `environment.call()`, not for calls made
directly through `Context.call()`.

This environment also denies access to any field a model declares in `sensitive_fields`, as an
attribute, as a value read by name through a model or field method, as a named queryset projection,
as a queryset lookup, and as a projection that names no fields at all, which is narrowed to the model's
non-sensitive fields.

Third-party apps do not declare `sensitive_fields`, and some of them store credentials, so a template may reach only
the models of Nautobot's own apps, of installed Apps, of Django's `auth` and `contenttypes`, and of any app an
administrator lists in `settings.TEMPLATE_ALLOWED_APP_LABELS`. The models of every other app are refused
outright: as an instance, as a manager or queryset, and as a step in a queryset lookup path.

The methods of a user object that operate on its stored password hash, listed in `USER_PASSWORD_METHOD_ATTRS`, are
refused both as attributes and as calls, however the bound method reaches the template.

To prevent templates from executing arbitrary SQL with database-level privileges, we block access
to Python modules and app configs, limit the Jinja `meta` filter to the attributes that name a model,
and refuse any query expression containing author-supplied SQL.
"""

from functools import partial
from types import ModuleType

from django.apps.config import AppConfig
from django.apps.registry import Apps
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.utils import CursorDebugWrapper, CursorWrapper
from django.db.models import Field, Model, Q
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import BaseExpression, RawSQL
from django.db.models.manager import BaseManager, Manager
from django.db.models.options import Options
from django.db.models.query import QuerySet, RawQuerySet
from django.db.models.sql.compiler import SQLCompiler
from django.db.models.sql.query import Query
from django.db.utils import ConnectionHandler
from jinja2.exceptions import SecurityError
from jinja2.runtime import Context
from jinja2.sandbox import SandboxedEnvironment

from nautobot.core.exceptions import SensitiveFieldError
from nautobot.core.models.sensitive_fields import (
    check_lookup_path,
    get_sensitive_field_names,
    is_possibly_sensitive_field_name,
    NO_NARROWING,
    non_sensitive_field_names,
    SENSITIVE_FIELD_ALIAS_PREFIX,
)

# Types that templates must not introspect. Attribute access is denied both on these objects and on any
# value resolving to them.
# Excludes BaseManager and QuerySet, as these are commonly and legitimately used in templates.
DANGEROUS_TYPES = (
    Query,
    SQLCompiler,
    BaseDatabaseWrapper,
    CursorWrapper,
    CursorDebugWrapper,
    Options,
    Apps,
    ConnectionHandler,
    RawQuerySet,
    ModuleType,
    AppConfig,
)

# Allowed read/navigation methods for Django's Manager/QuerySet in templates.
# Only attributes listed here are permitted for stock classes.
# Custom (non-stock) methods remain subject to alters_data and DANGEROUS_TYPES above.
MANAGER_QUERYSET_SAFE_STOCK_ATTRS = frozenset(
    {
        "aggregate",
        "alias",
        "all",
        "annotate",
        "contains",
        "count",
        "dates",
        "datetimes",
        "defer",
        "difference",
        "distinct",
        "earliest",
        "exclude",
        "exists",
        "explain",
        "filter",
        "first",
        "get",
        "intersection",
        "iterator",
        "last",
        "latest",
        "none",
        "only",
        "order_by",
        "ordered",
        "prefetch_related",
        "reverse",
        "select_related",
        "union",
        "values",
        "values_list",
    }
)

STOCK_MANAGER_QUERYSET_ATTRS = frozenset(dir(QuerySet)) | frozenset(dir(BaseManager)) | frozenset(dir(Manager))

# Data-mutating / side-effecting method names denied on ANY Manager/QuerySet, stock or custom.
MANAGER_QUERYSET_WRITE_ATTRS = frozenset(
    {
        # M2M / related-manager and django-taggit mutators (not on the base QuerySet/Manager).
        "add",
        "set",
        "remove",
        "clear",
        "aadd",
        "aset",
        "aremove",
        "aclear",
        # CRUD writers (stock ones are already denied; listed so a custom manager that redefines one
        # without `alters_data` is still refused).
        "create",
        "delete",
        "update",
        "save",
        "get_or_create",
        "update_or_create",
        "bulk_create",
        "bulk_update",
        "acreate",
        "adelete",
        "aupdate",
        "aget_or_create",
        "aupdate_or_create",
        "abulk_create",
        "abulk_update",
        # Side-effecting cache flush on ContentTypeManager.
        "clear_cache",
    }
)

# ContentType instance methods that pivot to an arbitrary model's UNRESTRICTED manager.
CONTENT_TYPE_PIVOT_ATTRS = frozenset(
    {
        "model_class",
        "get_object_for_this_type",
        "get_all_objects_for_this_type",
    }
)

# The explicit opt-in API for reading a sensitive field. First-party code uses these deliberately; a
# template calling one would sidestep the sensitive-field denial entirely, so they are blocked outright.
SENSITIVE_FIELD_OPT_IN_ATTRS = frozenset(
    {
        "get_sensitive_field",
        "with_sensitive_fields",
    }
)

# Django apps whose models a template may reach.
# - `auth`: `Group` and `Permission` hold no credentials (the user model is in `users`). Reached via `User.groups`,
#   `User.user_permissions` and `ObjectPermission.groups`.
# - `contenttypes`: Nautobot models reference `ContentType` throughout (Notes, Statuses, Tags, Relationships, etc.).
#   Its pivots to other models are refused by `CONTENT_TYPE_PIVOT_ATTRS`.
TEMPLATE_ALLOWED_DJANGO_APP_LABELS = frozenset(
    {
        "auth",
        "contenttypes",
    }
)

# Methods of a user object that test a value against the stored password hash, report on it, derive a value from
# it or change it.
USER_PASSWORD_METHOD_ATTRS = frozenset(
    {
        "acheck_password",
        "check_password",
        "get_session_auth_fallback_hash",
        "get_session_auth_hash",
        "has_usable_password",
        "set_password",
        "set_unusable_password",
    }
)

# Expression classes whose constructor takes a SQL string outright.
RAW_SQL_EXPRESSION_TYPES = (RawSQL,)

# Constructor keywords that put a caller-supplied SQL format string inside an expression.
SQL_TEMPLATE_KWARGS = frozenset(
    {
        "template",
        "function",
        "arg_joiner",
    }
)

# How far to walk a nested expression tree looking for the above. Deeper than any expression a template
# can plausibly compose, and bounded so a cyclic tree cannot spin.
MAX_EXPRESSION_DEPTH = 32

# Projection methods that select every concrete column when called with no field names.
BARE_PROJECTION_ATTRS = frozenset(
    {
        "values",
        "values_list",
        "distinct_values_list",
    }
)


def is_template_allowed_model(model):
    """Return whether a template may reach `model`.

    Allowed are the models of Nautobot's own apps, of the Apps in `settings.PLUGINS`, of the Django apps in
    `TEMPLATE_ALLOWED_DJANGO_APP_LABELS`, and of the apps in `settings.TEMPLATE_ALLOWED_APP_LABELS`.
    """
    app_config = model._meta.app_config
    if app_config is None:
        # A model outside the global app registry, such as a historical model, belongs to no allowed app.
        return False
    return (
        app_config.name.startswith("nautobot.")
        or app_config.name in settings.PLUGINS
        or app_config.label in TEMPLATE_ALLOWED_DJANGO_APP_LABELS
        or app_config.label in settings.TEMPLATE_ALLOWED_APP_LABELS
    )


def is_template_denied_object(value):
    """Return whether `value` is an instance, manager or queryset of a model a template may not reach."""
    if isinstance(value, Model):
        return not is_template_allowed_model(type(value))
    if isinstance(value, (BaseManager, QuerySet)):
        model = projection_model(value)
        return model is not None and not is_template_allowed_model(model)
    return False


def deny_sensitive_field_attribute(obj, attribute):
    """Raise `SecurityError` for template access to a sensitive field, or to the API that opts in to one."""
    if not isinstance(attribute, str):
        return
    # The opt-in API is for first-party code deciding to disclose a value. A template reaching it would
    # bypass every other check here, so the methods themselves are unreachable from a template.
    if attribute in SENSITIVE_FIELD_OPT_IN_ATTRS and isinstance(obj, (Model, BaseManager, QuerySet)):
        raise SecurityError(f"{attribute}() opts in to sensitive field values and cannot be called from a template.")
    # Cheap pre-filter first: this runs for every attribute access in every rendered template, and almost
    # none of them name a field that any model has declared sensitive.
    if not is_possibly_sensitive_field_name(attribute):
        return
    if isinstance(obj, Model) and attribute in get_sensitive_field_names(type(obj)):
        raise SecurityError(
            f"{obj._meta.label}.{attribute} is a sensitive field and cannot be accessed from a template."
        )


def deny_sensitive_field_read_by_name(obj, args, kwargs):
    """Raise `SecurityError` if a call would read a sensitive field off a model instance by name.

    `Model.serializable_value()` and the `Field` methods that take an instance (`value_from_object()`,
    `value_to_string()` and so on) read the value with `getattr()` themselves, so the attribute check never
    sees it. A `Field` reads its own `attname` off whatever instance it is given, so it is the instance's model,
    not the field's, that decides whether the read is of a sensitive field.
    """
    owner = getattr(obj, "__self__", None)
    if isinstance(owner, Field):
        for value in (*args, *kwargs.values()):
            if isinstance(value, Model):
                deny_sensitive_field_attribute(value, owner.attname)
    elif isinstance(owner, Model) and getattr(obj, "__name__", None) == "serializable_value":
        deny_sensitive_field_attribute(owner, args[0] if args else kwargs.get("field_name"))


def projection_model(owner):
    """Given an `owner`, return the model whose fields would be selected in a query, or None if not applicable.

    A `Manager`'s own `model` attribute is not reliable for this, because a related manager is free to
    set it to the model it hangs off rather than the one it yields; django-taggit's does, so
    `obj.tags.model` is the tagged model while its queryset yields `Tag`. Ask the queryset, which is what
    the projection actually runs against, so the field names are checked against the right model's
    `sensitive_fields`.

    `Manager.values()`, `values_list()`, `distinct_values_list()` and similar projection methods build
    the same queryset before doing anything else, so a manager whose `get_queryset()` raises would have
    raised on the call being guarded here regardless.

    Returns:
        (type | None): The model whose columns would be projected, or None when `owner` is not a queryset
            or manager, which is the ordinary case for most calls a template makes.
    """
    if isinstance(owner, QuerySet):
        return owner.model
    if isinstance(owner, BaseManager):
        return owner.get_queryset().model
    return None


def deny_sensitive_field_arguments(obj, args, kwargs):
    """Raise `SecurityError` if a Manager/QuerySet method is called with a sensitive field's lookup path.

    Covers the routes into a sensitive value that the attribute check cannot see, because the value is
    produced or tested by the query rather than read off an instance:

    - Projection, `{{ obj.tokens.values_list('key') }}`, through positional field names.
    - Filtering, `{{ obj.tokens.filter(key__startswith='a').exists() }}`, through keyword lookups and the
      lookups inside a positional `Q`. A prefix or pattern lookup answers whether any row matches, so
      repeated lookups rebuild the value one character at a time without it ever being returned.
    - Lookups passed as a dictionary, such as django-taggit's `most_common(extra_filters=...)`.
    - A field path passed by keyword, as `dates()` and `datetimes()` allow.

    Dictionary keys are checked for every method, including the data keys of a JSON containment filter. The two
    cannot be told apart, and refusing a data key that names a sensitive field fails closed.

    Other keyword *values* are not examined: they are literals supplied by the template author, not lookup paths.

    A projection that names no fields has nothing here to inspect; `narrow_bare_projection_arguments()`
    covers that case.
    """
    model = projection_model(getattr(obj, "__self__", None))
    if model is None:
        return
    for arg in args:
        if isinstance(arg, Q):
            _deny_sensitive_q_lookups(model, arg)
        elif isinstance(arg, str):
            _deny_sensitive_lookup_path(model, arg)
    for lookup_path in kwargs:
        _deny_sensitive_lookup_path(model, lookup_path)
    field_name = kwargs.get("field_name")
    if isinstance(field_name, str):
        _deny_sensitive_lookup_path(model, field_name)
    for value in (*args, *kwargs.values()):
        if isinstance(value, dict):
            for lookup_path in value:
                if isinstance(lookup_path, str):
                    _deny_sensitive_lookup_path(model, lookup_path)


def deny_per_field_model_method_arguments(obj, kwargs):
    """Raise `SecurityError` if a per-field model method is called with arguments that misuse it.

    Django and Nautobot build some methods once per field with `partialmethod`, binding the field as a keyword:
    `get_<field>_display()`, `get_next_by_<field>()`, `get_previous_by_<field>()`, and Nautobot's status
    `get_<field>_color()`. Passing a different `field` points the method at that field, and Django's
    `get_<field>_display()` returns the raw value of a field without choices. All bound keywords are refused,
    `is_next` included.

    `get_next_by_<field>()` and `get_previous_by_<field>()` pass their other keywords to `filter()`, so each is checked
    as a lookup path. `deny_sensitive_field_arguments()` misses them because they belong to an instance, not a manager
    or queryset.

    App-defined `partialmethod`s get the same checks; keywords that name no field pass.
    """
    owner = getattr(obj, "__self__", None)
    if not (isinstance(obj, partial) and isinstance(owner, Model)):
        return
    rebound = set(obj.keywords).intersection(kwargs)
    if rebound:
        raise SecurityError(
            f"{', '.join(sorted(rebound))} cannot be passed to a per-field model method from a template."
        )
    for lookup_path in kwargs:
        _deny_sensitive_lookup_path(type(owner), lookup_path)


def _deny_sensitive_q_lookups(model, q):
    """Raise `SecurityError` if any lookup in `q`, including those of nested `Q` objects, is sensitive."""
    for child in q.children:
        if isinstance(child, Q):
            _deny_sensitive_q_lookups(model, child)
        elif isinstance(child, tuple):
            _deny_sensitive_lookup_path(model, child[0])


def _deny_sensitive_lookup_path(model, lookup_path):
    """Raise `SecurityError` if `lookup_path` resolves to a sensitive field on `model` or any model it traverses."""
    # `with_sensitive_fields()` carries an opted-in value as an annotation under this prefix. The name
    # is not a model field, so the lookup-path walk below would not recognize it.
    if lookup_path.startswith(SENSITIVE_FIELD_ALIAS_PREFIX):
        raise SecurityError(f"{lookup_path} refers to a sensitive field value and cannot be used in a template.")
    _deny_disallowed_model_lookup_path(model, lookup_path)
    try:
        check_lookup_path(model, lookup_path)
    except SensitiveFieldError as exc:
        # Re-raised as SecurityError so a template author sees the sandbox's normal refusal, and so
        # that callers already handling template security failures keep working.
        raise SecurityError(str(exc)) from exc


def _deny_disallowed_model_lookup_path(model, lookup_path):
    """Raise `SecurityError` if `lookup_path` traverses a relation into a model a template may not reach.

    A filter on such a model's fields answers whether any row matches, so repeated lookups would rebuild a stored
    value one character at a time without the model ever being handed to the template.
    """
    opts = model._meta
    for part in lookup_path.lstrip("-").split(LOOKUP_SEP):
        name = opts.pk.name if part == "pk" else part
        try:
            field = opts.get_field(name)
        except FieldDoesNotExist:
            # A transform, lookup, or annotation alias rather than a field. Nothing further to resolve.
            return
        related_model = getattr(field, "related_model", None)
        if related_model is None:
            return
        if not is_template_allowed_model(related_model):
            raise SecurityError(
                f'"{lookup_path}" traverses {related_model._meta.label}, which cannot be accessed from a template.'
            )
        opts = related_model._meta


def narrow_bare_projection_arguments(obj, args):
    """Return the positional arguments to call `obj` with, narrowing a projection that names no fields.

    `values()`/`values_list()` called with no field names select every concrete column, including any the
    model declares sensitive, so for those calls the empty argument list is replaced with the model's
    non-sensitive field names. Every other call gets its arguments back unchanged.

    `deny_sensitive_field_arguments()` cannot catch this, as there is no argument for it to inspect, and
    neither can `deny_sensitive_field_attribute()`, because each row comes back as a plain dict or tuple
    rather than a model instance.

    Naming the non-sensitive fields is preferred to refusing the call outright: it is the documented
    behavior of such a projection, and it is what the ORM itself does for the same call under
    `STRICT_SENSITIVE_FIELDS`. Unlike the ORM's version this is not gated on that setting, because a
    template is untrusted input and is denied a sensitive field unconditionally.
    """
    if getattr(obj, "__name__", None) not in BARE_PROJECTION_ATTRS:
        return args
    # A call that already names fields is `deny_sensitive_field_arguments()`'s to check, not this one's.
    if any(isinstance(arg, str) for arg in args):
        return args
    model = projection_model(getattr(obj, "__self__", None))
    if model is None:
        return args
    narrowed = non_sensitive_field_names(model)
    return args if narrowed is NO_NARROWING else tuple(narrowed)


def deny_caller_supplied_sql(obj, args, kwargs):
    """Raise `SecurityError` if a query expression carrying caller-written SQL is built or passed to a call.

    This is a defense-in-depth check that runs before any other checks, including the ones that
    prevent a template from accessing a sensitive field.

    Allows `annotate()`, `alias()`, `aggregate()`, and `order_by()` in templates based on field references,
    but blocks any argument or expression that introduces caller-written SQL—since that code would run with
    application DB privileges and bypass field-level checks.

    Instead of class lists (which may miss new cases), this blocks known SQL-supplying keywords inside expressions,
    including recursively nested ones. Reinforces `DANGEROUS_TYPES`, preventing any template route to raw SQL.
    """
    if isinstance(obj, type) and issubclass(obj, BaseExpression):
        if issubclass(obj, RAW_SQL_EXPRESSION_TYPES):
            raise SecurityError(f"{obj.__name__} builds a query from raw SQL and cannot be used in a template.")
        supplied = SQL_TEMPLATE_KWARGS.intersection(kwargs)
        if supplied:
            raise SecurityError(
                f"{obj.__name__} cannot be given {', '.join(sorted(supplied))} from a Jinja template, "
                f"as that supplies the SQL it generates."
            )
    for value in (*args, *kwargs.values()):
        _deny_nested_caller_supplied_sql(value)


def _deny_nested_caller_supplied_sql(value, _depth=0):
    """Raise `SecurityError` if `value` is, or contains, an expression carrying caller-written SQL."""
    # Only instances (not classes) can carry or be evaluated for SQL by the ORM; exit early for classes.
    if isinstance(value, type):
        return
    if isinstance(value, RAW_SQL_EXPRESSION_TYPES):
        raise SecurityError(f"{type(value).__name__} builds a query from raw SQL and cannot be used in a template.")
    if isinstance(value, BaseExpression):
        # `extra` holds the keywords Django did not recognize, which is where a supplied SQL format string
        # lands; the instance dictionary covers one assigned directly rather than through the constructor.
        supplied = SQL_TEMPLATE_KWARGS.intersection(
            getattr(value, "extra", None) or ()
        ) | SQL_TEMPLATE_KWARGS.intersection(vars(value))
        if supplied:
            raise SecurityError(
                f"{type(value).__name__} carries {', '.join(sorted(supplied))}, which supplies the SQL it "
                f"generates, and cannot be used from a Jinja template."
            )
    # Bounded so a self-referential or pathologically nested expression cannot spin here.
    if _depth >= MAX_EXPRESSION_DEPTH or not hasattr(value, "get_source_expressions"):
        return
    for source_expression in value.get_source_expressions():
        if source_expression is not None:
            _deny_nested_caller_supplied_sql(source_expression, _depth + 1)


class NautobotSandboxedContext(Context):
    """Context that re-applies the sandbox's checks on the Context.call() path.

    This is the single enforcement point for calls. `SandboxedEnvironment.call()` ends by delegating to
    `Context.call()`, so a call compiled to the environment path arrives here too, while a call made
    directly through `Context.call()` (which stock Jinja leaves unchecked) arrives here only.
    """

    # Double-underscore parameter names mirror Jinja's Context.call so proxied kwargs can't collide.
    def call(__self, __obj, *args, **kwargs):  # pylint: disable=no-self-argument
        environment = __self.environment
        if getattr(environment, "sandboxed", False) and not environment.is_safe_callable(__obj):
            raise SecurityError(f"{__obj!r} is not safely callable")
        # Check caller-supplied SQL before arg narrowing below, so it checks the original args.
        deny_caller_supplied_sql(__obj, args, kwargs)
        deny_sensitive_field_read_by_name(__obj, args, kwargs)
        deny_sensitive_field_arguments(__obj, args, kwargs)
        deny_per_field_model_method_arguments(__obj, kwargs)
        args = narrow_bare_projection_arguments(__obj, args)
        result = super().call(__obj, *args, **kwargs)
        # The attribute check sees only what attribute access hands back. A call can return a disallowed model's
        # object too, for example `serializable_value()` reading a generic foreign key by name.
        if is_template_denied_object(result):
            raise SecurityError(f"{__obj!r} returned an object that cannot be accessed from a template.")
        return result


class NautobotSandboxedEnvironment(SandboxedEnvironment):
    """SandboxedEnvironment that also blocks Django ORM/DB internals used as Server-Side Template Injection (SSTI) gadgets."""

    context_class = NautobotSandboxedContext

    def is_safe_attribute(self, obj, attr, value):
        """Deny attribute access that would expose Django ORM/DB internals to a template."""
        if not super().is_safe_attribute(obj, attr, value):
            return False
        # Block all attribute access on DB/ORM-internal types.
        if isinstance(obj, DANGEROUS_TYPES):
            return False
        # Never hand back a DB/ORM-internal object, regardless of the attribute name used to reach it
        # (e.g. `.query` -> Query, `.connection` -> BaseDatabaseWrapper).
        if isinstance(value, DANGEROUS_TYPES):
            return False
        # Deny reaching a model *class*, whether it is the object being traversed or the value handed back.
        # Templates operate on model instances, not classes.
        if isinstance(obj, type) and issubclass(obj, Model):
            return False
        if isinstance(value, type) and issubclass(value, Model):
            return False
        # Deny reaching a model of an app outside the allowlist, whether it is the object being traversed (an
        # instance handed to the template some other way) or the value handed back (e.g. a related manager).
        if is_template_denied_object(obj) or is_template_denied_object(value):
            return False
        if isinstance(obj, AbstractBaseUser) and attr in USER_PASSWORD_METHOD_ATTRS:
            return False
        # Templates only need to call a `partial`. Its wrapped function and bound arguments would let a template call
        # the function with its own arguments, bypassing `deny_per_field_model_method_arguments()`.
        if isinstance(obj, partial):
            return False
        # Deny the ContentType instance pivot methods, which return an unrestricted arbitrary-model queryset
        # without ever exposing the model class to the sandbox (so the guard above cannot catch them).
        if isinstance(obj, ContentType) and attr in CONTENT_TYPE_PIVOT_ATTRS:
            return False
        # On a Manager/QuerySet: deny data-mutating method names and then allow only vetted
        # stock read methods, denying every other stock attribute.
        # App-defined custom *read* methods are not stock attributes and pass through here.
        if isinstance(obj, (BaseManager, QuerySet)):
            if attr in MANAGER_QUERYSET_WRITE_ATTRS:
                return False
            if attr in STOCK_MANAGER_QUERYSET_ATTRS and attr not in MANAGER_QUERYSET_SAFE_STOCK_ATTRS:
                return False
        return True

    def getattr(self, obj, attribute):
        """Deny `{{ obj.sensitive_field }}` before Jinja resolves it.

        Also covers the `attr` filter, which ends by calling this rather than reading the attribute itself.
        """
        deny_sensitive_field_attribute(obj, attribute)
        return super().getattr(obj, attribute)

    def getitem(self, obj, argument):
        """Deny `{{ obj['sensitive_field'] }}`, which Jinja routes here rather than through `getattr()`.

        Also covers `map(attribute=...)`, whose attribute lookup is built on this rather than on `getattr()`.
        """
        deny_sensitive_field_attribute(obj, argument)
        return super().getitem(obj, argument)

    def is_safe_callable(self, obj):
        """Refuse to call a bound method whose owner is a Django ORM/DB internal (defense-in-depth)."""
        if not super().is_safe_callable(obj):
            return False
        if hasattr(obj, "__self__") and isinstance(obj.__self__, DANGEROUS_TYPES):
            return False
        # A bound method handed to the template directly, such as by an App's context, never passes through the
        # attribute check that refuses a disallowed model's objects.
        if is_template_denied_object(getattr(obj, "__self__", None)):
            return False
        # Checked here as well as in `is_safe_attribute()`, because a bound method can reach the template without
        # passing through the attribute check, e.g. `serializable_value()` returns one for a name that is not a field.
        if (
            isinstance(getattr(obj, "__self__", None), AbstractBaseUser)
            and getattr(obj, "__name__", None) in USER_PASSWORD_METHOD_ATTRS
        ):
            return False
        return True
