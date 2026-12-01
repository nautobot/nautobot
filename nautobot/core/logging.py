"""Logging helpers for Nautobot.

Intentionally stdlib-only: this module is imported from `nautobot.core.settings` while the `LOGGING`
dict is being built (before `django.setup()`), so it must not import Django, the OpenTelemetry SDK, or
anything heavy.
"""

from contextlib import contextmanager
import contextvars
import logging
import threading

# Attributes that `opentelemetry.instrumentation.logging.LoggingInstrumentor(inject_trace_context=True)`
# adds to each log record, with the same "no active span" sentinels the instrumentor itself uses. See
# `OtelTraceContextFilter` for why we default them defensively.
_OTEL_RECORD_ATTRS = (
    ("otelTraceID", "0"),
    ("otelSpanID", "0"),
    ("otelTraceSampled", False),
    ("otelServiceName", ""),
)

# Suffix appended to the default console formatters to surface the trace/span IDs. Kept here (rather
# than in settings.py) as the single source of truth for `enable_otel_log_correlation()`.
_OTEL_LOG_SUFFIX = " [trace_id=%(otelTraceID)s span_id=%(otelSpanID)s]"
# Marker in the default `normal`/`verbose` formats that the suffix is inserted immediately before, so
# the trace/span IDs land at the end of the header line rather than after the message body.
_OTEL_LOG_SUFFIX_ANCHOR = " :\n  %(message)s"
# The formatters/handlers Nautobot defines in its default LOGGING config. `enable_otel_log_correlation`
# only ever touches these by name, and only in the shipped LOGGING dict itself (see its identity gate).
_OTEL_DEFAULT_FORMATTERS = ("normal", "verbose")
_OTEL_DEFAULT_HANDLERS = ("normal_console", "verbose_console")
_OTEL_TRACE_CONTEXT_FILTER = "otel_trace_context"


def enable_otel_log_correlation(logging_config):
    """Augment Nautobot's default LOGGING dict in place to surface OpenTelemetry trace/span IDs.

    Called from `nautobot.core.cli._preprocess_settings` *after* the resolved config is known (so a
    `OTEL_PYTHON_DJANGO_INSTRUMENT`/`OTEL_PYTHON_LOG_CORRELATION` set in `nautobot_config.py` is honored,
    not just the env-var defaults baked into the LOGGING dict at settings-import time).

    No-op unless `logging_config` *is* `nautobot.core.settings.LOGGING`. Because `nautobot_config.py`
    does `from nautobot.core.settings import *`, an operator who leaves `LOGGING` alone still holds that
    exact object, while *any* customization -- reassigning `LOGGING` to a new dict, even one that merely
    tweaks a level -- rebinds the name and so is left entirely untouched. Identity rather than equality:
    this function mutates in place, so an equality check would accept a pre-mutation copy of the defaults
    and reject it afterwards. Operators with a custom `LOGGING` surface the IDs via their own formatters
    (see `OTEL_PYTHON_LOG_CORRELATION` in settings.py).

    Idempotent: appending an already-present suffix or filter is skipped, so repeat calls are safe.
    """
    # Imported lazily: this module is imported *from* nautobot.core.settings while LOGGING is being
    # built, so a module-level import would be circular.
    from nautobot.core import settings as core_settings

    if logging_config is not getattr(core_settings, "LOGGING", None):
        return

    formatters = logging_config.get("formatters", {})
    for name in _OTEL_DEFAULT_FORMATTERS:
        formatter = formatters.get(name)
        if not formatter:
            continue
        fmt = formatter.get("format", "")
        if "%(otelTraceID)s" in fmt or _OTEL_LOG_SUFFIX_ANCHOR not in fmt:
            continue
        formatter["format"] = fmt.replace(_OTEL_LOG_SUFFIX_ANCHOR, _OTEL_LOG_SUFFIX + _OTEL_LOG_SUFFIX_ANCHOR, 1)

    logging_config.setdefault("filters", {}).setdefault(
        _OTEL_TRACE_CONTEXT_FILTER, {"()": "nautobot.core.logging.OtelTraceContextFilter"}
    )

    handlers = logging_config.get("handlers", {})
    for name in _OTEL_DEFAULT_HANDLERS:
        handler = handlers.get(name)
        if handler is None:
            continue
        handler_filters = handler.setdefault("filters", [])
        if _OTEL_TRACE_CONTEXT_FILTER not in handler_filters:
            handler_filters.append(_OTEL_TRACE_CONTEXT_FILTER)


class OtelTraceContextFilter(logging.Filter):
    """Guarantee the OpenTelemetry trace-context attributes exist on every record.

    When `OTEL_PYTHON_LOG_CORRELATION` is enabled, Nautobot's default formatters reference
    `%(otelTraceID)s` / `%(otelSpanID)s`. Those attributes are populated by the OpenTelemetry logging
    instrumentor's record factory, but only for records created *after* `instrument()` runs and only in
    processes where instrumentation is active. A record that reaches these formatters without the
    attributes (e.g. emitted during early startup before instrumentation, or constructed directly by a
    third-party library) would otherwise raise `ValueError: Formatting field not found in record`.

    This filter fills in the standard "no active span" sentinels (`"0"` trace/span IDs) for any missing
    attribute, so formatting never fails, while leaving real injected values untouched. It is attached
    to the default handlers only when correlation is enabled.
    """

    def filter(self, record):
        for attr, default in _OTEL_RECORD_ATTRS:
            if not hasattr(record, attr):
                setattr(record, attr, default)
        return True


#
# Job log context
#

# Names of the log record attributes that identify the Job class path and JobResult ID.
# Defined once here and used by both the record factory (which sets them) and `JobLogContextFilter`
# (which defaults them).
JOB_CLASS_PATH_RECORD_ATTR = "job_class_path"
JOB_RESULT_ID_RECORD_ATTR = "job_result_id"

# Name of the log record attribute that `JobLogContextFilter` sets to
# `" [job_class_path=<class path> job_result_id=<JobResult ID>]"` for records created while a Job is running and
# to `""` for all others, so a format can show the Job only when there is one.
JOB_LOG_SUFFIX_RECORD_ATTR = "job_log_suffix"

# Placeholder inserted into the header line of the default console formatters.
_JOB_LOG_SUFFIX = f"%({JOB_LOG_SUFFIX_RECORD_ATTR})s"
_JOB_LOG_CONTEXT_FILTER = "job_log_context"

# Holds a dict of {attribute name: value} while a Job runs in the current context; None otherwise.
_job_log_context = contextvars.ContextVar("nautobot_job_log_context", default=None)

# True once this process's LogRecord factory has been wrapped by `install_job_log_record_factory()`.
_job_record_factory_installed = False
_job_record_factory_lock = threading.Lock()


def install_job_log_record_factory():
    """Wrap the current LogRecord factory so records created while a Job runs carry the Job's identity.

    Idempotent per process (forked children inherit the installed factory along with the flag). The new
    factory chains onto whatever factory is already installed, such as the one OpenTelemetry's
    `LoggingInstrumentor` installs to inject `otelTraceID`, so the two compose in either order.

    Note that `LoggingInstrumentor.uninstrument()` restores the factory it saw at instrumentation time,
    which drops this one if it was installed afterward.
    """
    global _job_record_factory_installed
    with _job_record_factory_lock:
        if _job_record_factory_installed:
            return

        previous_factory = logging.getLogRecordFactory()

        def job_log_record_factory(*args, **kwargs):
            record = previous_factory(*args, **kwargs)
            context = _job_log_context.get()
            if context:
                for attr, value in context.items():
                    setattr(record, attr, value)
            return record

        logging.setLogRecordFactory(job_log_record_factory)
        _job_record_factory_installed = True


@contextmanager
def job_log_context(job_class_path, job_result_id):
    """Tag every log record created inside this block with the running Job's class path and JobResult ID.

    Applies to records from *any* logger, not just the Job's own `self.logger`, so log messages from helper
    modules and libraries that a Job calls are tagged as well. Threads started inside the block do not
    inherit the context unless they are run via `contextvars.copy_context().run(...)`.

    While inside the block, passing `extra={"job_class_path": ...}` (or `job_result_id`) to a logging call
    raises `KeyError`, since the standard library refuses to overwrite an attribute already on the record.

    Args:
        job_class_path (str): The running Job's class path, e.g. `my_app.jobs.MyJob`.
        job_result_id (str | uuid.UUID): The ID of the JobResult for this run.
    """
    # Imported lazily: this module is imported from nautobot.core.settings while LOGGING is being built,
    # so it must stay stdlib-only at import time.
    import structlog

    install_job_log_record_factory()
    context = {
        JOB_CLASS_PATH_RECORD_ATTR: job_class_path,
        JOB_RESULT_ID_RECORD_ATTR: str(job_result_id),
    }
    token = _job_log_context.set(context)
    try:
        # `setup_structlog_logging()` renders stdlib records through a foreign_pre_chain that includes
        # `merge_contextvars` but not `ExtraAdder`, so bind the values into structlog's context as well, or
        # structlog output would omit them.
        with structlog.contextvars.bound_contextvars(**context):
            yield
    finally:
        _job_log_context.reset(token)


def enable_job_log_context(logging_config):
    """Augment Nautobot's default LOGGING dict in place to surface the running Job's class path.

    Adds `%(job_log_suffix)s` to the header line of the default `normal`/`verbose` formatters and attaches
    `JobLogContextFilter` to the default console handlers. Lines logged while a Job runs gain
    ` [job_class_path=<class path> job_result_id=<JobResult ID>]`; all other lines are unchanged.

    As with `enable_otel_log_correlation()`, this is a no-op unless `logging_config` *is*
    `nautobot.core.settings.LOGGING`; operators with a custom `LOGGING` add the Job attributes and the
    filter to their own configuration. Idempotent.
    """
    # Imported lazily: this module is imported *from* nautobot.core.settings while LOGGING is being
    # built, so a module-level import would be circular.
    from nautobot.core import settings as core_settings

    if logging_config is not getattr(core_settings, "LOGGING", None):
        return

    formatters = logging_config.get("formatters", {})
    for name in _OTEL_DEFAULT_FORMATTERS:
        formatter = formatters.get(name)
        if not formatter:
            continue
        fmt = formatter.get("format", "")
        if _JOB_LOG_SUFFIX in fmt or _OTEL_LOG_SUFFIX_ANCHOR not in fmt:
            continue
        formatter["format"] = fmt.replace(_OTEL_LOG_SUFFIX_ANCHOR, _JOB_LOG_SUFFIX + _OTEL_LOG_SUFFIX_ANCHOR, 1)

    logging_config.setdefault("filters", {}).setdefault(
        _JOB_LOG_CONTEXT_FILTER, {"()": "nautobot.core.logging.JobLogContextFilter"}
    )

    handlers = logging_config.get("handlers", {})
    for name in _OTEL_DEFAULT_HANDLERS:
        handler = handlers.get(name)
        if handler is None:
            continue
        handler_filters = handler.setdefault("filters", [])
        if _JOB_LOG_CONTEXT_FILTER not in handler_filters:
            handler_filters.append(_JOB_LOG_CONTEXT_FILTER)


# Default value for each Job log record attribute, used by `JobLogContextFilter`.
#
# The record factory only adds these attributes to records created while a Job is running. Any other
# record (logged outside a Job, or before the factory was installed) lacks them, and a formatter that
# references `%(job_class_path)s` or `%(job_result_id)s` would fail on it. The filter sets each missing
# attribute to the default below so those records format cleanly.
_JOB_LOG_RECORD_ATTRS = (
    (JOB_CLASS_PATH_RECORD_ATTR, ""),
    (JOB_RESULT_ID_RECORD_ATTR, ""),
)


class JobLogContextFilter(logging.Filter):
    """Guarantee the Job log context attributes exist on every record.

    The record factory installed by `install_job_log_record_factory()` only sets `job_class_path` and
    `job_result_id` on records created while a Job is running. A formatter that references them would
    otherwise raise `ValueError: Formatting field not found in record` for every other record (web
    requests, Celery internals, worker startup). This filter fills in the defaults from
    `_JOB_LOG_RECORD_ATTRS` for any missing attribute, leaving real values untouched.

    It also sets `job_log_suffix` to `" [job_class_path=<class path> job_result_id=<JobResult ID>]"` when the record has a Job class
    path and to `""` otherwise, so a format using `%(job_log_suffix)s` renders lines logged outside a Job unchanged.
    """

    def filter(self, record):
        for attr, default in _JOB_LOG_RECORD_ATTRS:
            if not hasattr(record, attr):
                setattr(record, attr, default)
        job_class_path = getattr(record, JOB_CLASS_PATH_RECORD_ATTR)
        suffix = ""
        if job_class_path:
            job_result_id = getattr(record, JOB_RESULT_ID_RECORD_ATTR)
            suffix = f" [{JOB_CLASS_PATH_RECORD_ATTR}={job_class_path} {JOB_RESULT_ID_RECORD_ATTR}={job_result_id}]"
        setattr(record, JOB_LOG_SUFFIX_RECORD_ATTR, suffix)
        return True
