from copy import deepcopy
import logging as stdlib_logging
from unittest import mock

import structlog

from nautobot.core import logging as core_logging, settings as core_settings, testing
from nautobot.core.logging import (
    enable_job_log_context,
    enable_otel_log_correlation,
    install_job_log_record_factory,
    job_log_context,
    JobLogContextFilter,
)
from nautobot.core.tests.test_opentelemetry import _default_logging_config
from nautobot.core.utils import logging


class LoggingUtilitiesTest(testing.TestCase):
    DIRTY_CLEAN = (
        # should match first default pattern
        ("http://user:password@localhost", "http://(redacted)@localhost"),
        ("HTTPS://:password@EXAMPLE.COM", "HTTPS://(redacted)@EXAMPLE.COM"),
        # should match second default pattern
        ("username myusername, password mypassword", "username (redacted) password (redacted)"),
        ("Username: me Password: you", "Username: (redacted) Password: (redacted)"),
        ("My username is someuser", "My username is (redacted)"),
        ("My password is: supersecret!123", "My password is: (redacted)"),
        # both patterns need to be applied together
        (
            "I use username FOO and password BAR to log in as https://FOO:BAR@example.com",
            "I use username (redacted) and password (redacted) to log in as https://(redacted)@example.com",
        ),
        ("Password is1234", "Password (redacted)"),
        ("Password: is1234", "Password: (redacted)"),
        ("Password is: is1234", "Password is: (redacted)"),
        ("Password is is1234", "Password is (redacted)"),
        ("secret is: is1234", "secret is: (redacted)"),
        ("secret is is1234", "secret is (redacted)"),
        ("secrets is: is1234", "secrets is: (redacted)"),
        ("secrets is is1234", "secrets is (redacted)"),
        ('{"username": "is1234"}', '{"username": (redacted)'),
        ('{"password": "is1234"}', '{"password": (redacted)'),
        ('{"secret": "is1234"}', '{"secret": (redacted)'),
        ('{"secrets": "is1234"}', '{"secrets": (redacted)'),
        # sanitize bytestrings too
        ("password: is1234".encode("utf-8"), "password: (redacted)".encode("utf-8")),
        # and lists
        (
            ["username: myusername", "password: is1234".encode("utf-8")],
            ["username: (redacted)", "password: (redacted)".encode("utf-8")],
        ),
        # and tuples, and nested data
        (
            ("username: myusername", ["password: is1234"]),
            ("username: (redacted)", ["password: (redacted)"]),
        ),
    )

    def test_sanitize_default_coverage(self):
        """Test that the default sanitizer patterns cover a variety of cases."""
        for dirty, clean in self.DIRTY_CLEAN:
            self.assertEqual(logging.sanitize(dirty), clean)

    def test_sanitize_idempotent(self):
        """Test that sanitizing the same string repeatedly doesn't cascade oddly."""
        for dirty, clean in self.DIRTY_CLEAN:
            self.assertEqual(logging.sanitize(logging.sanitize(dirty)), clean)

    def test_sanitize_invalid_replacement(self):
        """Test that the replacement string can't contain backreferences."""
        with self.assertRaises(RuntimeError):
            logging.sanitize("password: is1234", replacement=r" actually \1")
        with self.assertRaises(RuntimeError):
            logging.sanitize("password: is1234", replacement=r" actually \g<1>")


def _make_record(msg="message", name="nautobot.test", **extra):
    """Create a LogRecord through the currently installed record factory, as a logger would."""
    return stdlib_logging.getLogger(name).makeRecord(name, stdlib_logging.INFO, __file__, 0, msg, (), None, extra=extra)


class JobLogContextTest(testing.TestCase):
    """Tests for job_log_context(), its LogRecord factory, and JobLogContextFilter."""

    def setUp(self):
        super().setUp()
        # The LogRecord factory is process-global: restore whatever was installed once each test is done, and make
        # each test install the Job factory afresh rather than relying on an earlier test (or Job run) having done so.
        self.addCleanup(stdlib_logging.setLogRecordFactory, stdlib_logging.getLogRecordFactory())
        patcher = mock.patch.object(core_logging, "_job_record_factory_installed", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_records_tagged_inside_context(self):
        """Records from any logger created inside the context carry the Job's class path and JobResult ID."""
        with job_log_context("my_app.jobs.module.MyJob", "11111111-2222-3333-4444-555555555555"):
            job_record = _make_record(name="my_app.jobs.module")
            helper_record = _make_record(name="my_app.helpers")

        for record in (job_record, helper_record):
            with self.subTest(logger=record.name):
                self.assertEqual(record.job_class_path, "my_app.jobs.module.MyJob")
                self.assertEqual(record.job_result_id, "11111111-2222-3333-4444-555555555555")

    def test_records_untagged_outside_context(self):
        """Records created before or after the context carry no Job attributes, including after an exception."""
        install_job_log_record_factory()
        before = _make_record()
        with job_log_context("my_app.jobs.MyJob", "abc"):
            pass
        after = _make_record()

        def run_failing_job():
            with job_log_context("my_app.jobs.MyJob", "abc"):
                raise RuntimeError("Job failed")

        self.assertRaises(RuntimeError, run_failing_job)
        after_exception = _make_record()

        for record in (before, after, after_exception):
            self.assertFalse(hasattr(record, "job_class_path"))
            self.assertFalse(hasattr(record, "job_result_id"))

    def test_nested_context_restores_outer(self):
        """Leaving a nested context restores the outer Job's values rather than clearing them."""
        with job_log_context("my_app.jobs.Outer", "outer-id"):
            with job_log_context("my_app.jobs.Inner", "inner-id"):
                inner = _make_record()
            outer = _make_record()

        self.assertEqual((inner.job_class_path, inner.job_result_id), ("my_app.jobs.Inner", "inner-id"))
        self.assertEqual((outer.job_class_path, outer.job_result_id), ("my_app.jobs.Outer", "outer-id"))

    def test_job_result_id_is_stringified(self):
        """A UUID JobResult ID is stored as a string so formatters and exporters handle it uniformly."""
        job_result_id = mock.sentinel.job_result_id
        with job_log_context("my_app.jobs.MyJob", job_result_id):
            record = _make_record()
        self.assertEqual(record.job_result_id, str(job_result_id))

    def test_install_is_idempotent(self):
        """Installing the factory twice must not wrap it twice."""
        install_job_log_record_factory()
        factory = stdlib_logging.getLogRecordFactory()
        install_job_log_record_factory()
        self.assertIs(stdlib_logging.getLogRecordFactory(), factory)

    def test_factory_chains_onto_existing_factory(self):
        """The Job factory composes with a previously installed factory, such as OpenTelemetry's."""
        previous_factory = stdlib_logging.getLogRecordFactory()

        def otel_like_factory(*args, **kwargs):
            record = previous_factory(*args, **kwargs)
            record.otelTraceID = "abc123"
            return record

        stdlib_logging.setLogRecordFactory(otel_like_factory)
        with job_log_context("my_app.jobs.MyJob", "abc"):
            record = _make_record()

        self.assertEqual(record.otelTraceID, "abc123")
        self.assertEqual(record.job_class_path, "my_app.jobs.MyJob")

    def test_existing_extra_preserved(self):
        """Other `extra` values passed to a logging call (e.g. grouping/object) are unaffected."""
        with job_log_context("my_app.jobs.MyJob", "abc"):
            record = _make_record(grouping="sync", object="device-1")
        self.assertEqual(record.grouping, "sync")
        self.assertEqual(record.object, "device-1")
        self.assertEqual(record.job_class_path, "my_app.jobs.MyJob")

    def test_extra_with_same_name_raises(self):
        """Documents that passing a Job attribute name in `extra` inside a Job raises, per the stdlib."""
        with job_log_context("my_app.jobs.MyJob", "abc"):
            with self.assertRaises(KeyError):
                _make_record(job_class_path="something-else")

    def test_structlog_contextvars_bound(self):
        """The values are bound into structlog's context for the duration of the block only."""
        with job_log_context("my_app.jobs.MyJob", "abc"):
            bound = structlog.contextvars.get_contextvars()
        self.assertEqual(bound.get("job_class_path"), "my_app.jobs.MyJob")
        self.assertEqual(bound.get("job_result_id"), "abc")
        self.assertNotIn("job_class_path", structlog.contextvars.get_contextvars())
        self.assertNotIn("job_result_id", structlog.contextvars.get_contextvars())

    def test_filter_defaults_missing_attributes(self):
        """JobLogContextFilter fills in defaults, so a formatter referencing the attributes doesn't fail."""
        formatter = stdlib_logging.Formatter("%(message)s [job=%(job_class_path)s result=%(job_result_id)s]")
        record = _make_record("outside a job")

        self.assertTrue(JobLogContextFilter().filter(record))
        self.assertEqual(formatter.format(record), "outside a job [job= result=]")

    def test_filter_keeps_real_values(self):
        """JobLogContextFilter must not overwrite values set by the record factory."""
        with job_log_context("my_app.jobs.MyJob", "abc"):
            record = _make_record()
        JobLogContextFilter().filter(record)
        self.assertEqual(record.job_class_path, "my_app.jobs.MyJob")
        self.assertEqual(record.job_result_id, "abc")

    def test_filter_sets_job_log_suffix(self):
        """`job_log_suffix` names the Job for records created inside a Job and is empty for all others."""
        with job_log_context("my_app.jobs.MyJob", "abc"):
            job_record = _make_record()
        other_record = _make_record()

        for record, expected in (
            (job_record, " [job_class_path=my_app.jobs.MyJob job_result_id=abc]"),
            (other_record, ""),
        ):
            with self.subTest(expected=expected):
                JobLogContextFilter().filter(record)
                self.assertEqual(record.job_log_suffix, expected)


class EnableJobLogContextTest(testing.TestCase):
    """Tests for enable_job_log_context(), which surfaces the Job class path in Nautobot's default LOGGING."""

    def _shipped_default_config(self):
        """A default-shaped LOGGING dict installed as `nautobot.core.settings.LOGGING` for this test.

        `enable_job_log_context()` no-ops unless handed the exact dict Nautobot ships, so the fixture must *be* that
        object. Patching is undone on test exit.
        """
        config = _default_logging_config()
        patcher = mock.patch.object(core_settings, "LOGGING", config)
        patcher.start()
        self.addCleanup(patcher.stop)
        return config

    def test_adds_suffix_and_filter(self):
        config = self._shipped_default_config()
        enable_job_log_context(config)

        for formatter in ("normal", "verbose"):
            fmt = config["formatters"][formatter]["format"]
            # The suffix must end the header line, directly before the message body.
            self.assertIn("%(job_log_suffix)s :\n  %(message)s", fmt)
        self.assertEqual(config["filters"]["job_log_context"], {"()": "nautobot.core.logging.JobLogContextFilter"})
        for handler in ("normal_console", "verbose_console"):
            self.assertIn("job_log_context", config["handlers"][handler]["filters"])

    def test_skips_default_formatters_and_handlers_removed_in_place(self):
        """An operator who deletes a default formatter or handler from the shipped LOGGING dict keeps the rest augmented."""
        config = self._shipped_default_config()
        del config["formatters"]["verbose"]
        del config["handlers"]["verbose_console"]

        enable_job_log_context(config)

        self.assertIn("%(job_log_suffix)s :\n  %(message)s", config["formatters"]["normal"]["format"])
        self.assertIn("job_log_context", config["handlers"]["normal_console"]["filters"])
        self.assertNotIn("verbose", config["formatters"])
        self.assertNotIn("verbose_console", config["handlers"])

    def test_is_idempotent(self):
        config = self._shipped_default_config()
        enable_job_log_context(config)
        once = deepcopy(config)
        enable_job_log_context(config)
        self.assertEqual(config, once)

    def test_composes_with_otel_suffix(self):
        """With OTEL correlation also enabled, a Job's header reads `... [trace_id=... span_id=...] [job_class_path=...] :`."""
        config = self._shipped_default_config()
        enable_otel_log_correlation(config)
        enable_job_log_context(config)

        fmt = config["formatters"]["normal"]["format"]
        self.assertLess(fmt.index("%(otelTraceID)s"), fmt.index("%(job_log_suffix)s"))
        self.assertLess(fmt.index("%(job_log_suffix)s"), fmt.index("%(message)s"))
        self.assertEqual(config["handlers"]["normal_console"]["filters"], ["otel_trace_context", "job_log_context"])

    def test_default_formatter_renders_job_only_inside_job(self):
        """The augmented default format names the Job on lines logged inside one and leaves other lines unchanged."""
        config = self._shipped_default_config()
        enable_job_log_context(config)
        formatter = stdlib_logging.Formatter(config["formatters"]["normal"]["format"])
        with job_log_context("my_app.jobs.MyJob", "abc"):
            job_record = _make_record("hello", name="my_app.jobs")
        other_record = _make_record("hello", name="nautobot.core")

        for record, expected in (
            (job_record, "my_app.jobs [job_class_path=my_app.jobs.MyJob job_result_id=abc] :\n  hello"),
            (other_record, "nautobot.core :\n  hello"),
        ):
            with self.subTest(logger=record.name):
                JobLogContextFilter().filter(record)
                self.assertIn(expected, formatter.format(record))

    def test_reassigned_logging_is_untouched(self):
        """An operator LOGGING dict that is not the shipped object is left alone, even if it uses Nautobot's names."""
        self._shipped_default_config()
        operator_config = _default_logging_config()
        before = deepcopy(operator_config)

        enable_job_log_context(operator_config)
        self.assertEqual(operator_config, before)
