"""
Utilities and primitives for the `nautobot-server` CLI command.
"""

import argparse
from copy import deepcopy
import importlib.util
import logging
import os
from pathlib import Path
import sys

import django
from django.core.management import CommandError, CommandParser, execute_from_command_line
from django.core.management.utils import get_random_secret_key
from jinja2 import BaseLoader, Environment

from nautobot.core.events import load_event_brokers
from nautobot.core.settings_funcs import is_truthy
from nautobot.extras.plugins.utils import load_plugins

CONFIG_TEMPLATE = str(Path(__file__).parent.parent / "templates" / "nautobot_config.py.j2")

DESCRIPTION = """
Nautobot server management utility.

Type '%(prog)s help' to display a list of included sub-commands.

Type '%(prog)s init' to generate a new configuration.
"""

USAGE = """%(prog)s --help
       %(prog)s --version
       %(prog)s init [--disable-installation-metrics] [CONFIG_PATH]
       %(prog)s help [SUBCOMMAND]
       %(prog)s [-c CONFIG_PATH] SUBCOMMAND ..."""


logger = logging.getLogger(__name__)


def ensure_storage_directories_exist(settings_module):
    """Ensure that the various storage directories needed by Django and by Nautobot itself exist on the filesystem."""
    os.makedirs(settings_module.GIT_ROOT, exist_ok=True)
    os.makedirs(settings_module.JOBS_ROOT, exist_ok=True)
    os.makedirs(settings_module.MEDIA_ROOT, exist_ok=True)
    os.makedirs(os.path.join(settings_module.MEDIA_ROOT, "devicetype-images"), exist_ok=True)
    os.makedirs(os.path.join(settings_module.MEDIA_ROOT, "image-attachments"), exist_ok=True)
    os.makedirs(settings_module.STATIC_ROOT, exist_ok=True)


def _preprocess_settings(settings_module, config_path):
    """
    After loading nautobot_config.py and nautobot.core.settings, but before starting Django, modify the settings module.

    - Set settings_module.SETTINGS_PATH for ease of reference
    - Handle `EXTRA_*` settings
    - Create Nautobot storage directories if they don't already exist
    - Change database backends to django-prometheus if appropriate
    - Set up 'job_logs' database mirror
    - Load plugins based on settings_module.PLUGINS (may affect INSTALLED_APPS, MIDDLEWARE, and CONSTANCE_CONFIG)
    - Load event brokers based on settings_module.EVENT_BROKERS
    - Surface OTEL trace/span IDs in the default LOGGING when OpenTelemetry log correlation is enabled
    - Surface the running Job's class path in the default LOGGING
    """
    settings_module.SETTINGS_PATH = config_path

    # Any setting that starts with EXTRA_ and matches a setting that is a list or tuple
    # will automatically append the values to the current setting.
    # "It might make sense to make this less magical"
    extras = {}
    for setting in dir(settings_module):
        if setting == setting.upper() and setting.startswith("EXTRA_"):
            base_setting = setting[6:]
            if isinstance(getattr(settings_module, base_setting), (list, tuple)):
                extras[base_setting] = getattr(settings_module, setting)
    for base_setting, extra_values in extras.items():
        base_value = getattr(settings_module, base_setting)
        setattr(settings_module, base_setting, base_value + type(base_value)(extra_values))

    #
    # Storage directories
    #
    ensure_storage_directories_exist(settings_module)

    #
    # Databases
    #

    # If metrics are enabled and postgres is the backend, set the driver to the
    # one provided by django-prometheus.
    if settings_module.METRICS_ENABLED:
        # Avoid modifying nautobot.core.settings.DATABASES by accident!
        settings_module.DATABASES = deepcopy(settings_module.DATABASES)

        if "postgres" in settings_module.DATABASES["default"]["ENGINE"]:
            settings_module.DATABASES["default"]["ENGINE"] = "django_prometheus.db.backends.postgresql"
        elif "mysql" in settings_module.DATABASES["default"]["ENGINE"]:
            settings_module.DATABASES["default"]["ENGINE"] = "django_prometheus.db.backends.mysql"

    # Create secondary db connection for job logging. This still writes to the default db, but because it's a separate
    # connection, it allows allows us to "escape" from transaction.atomic() and ensure that job log entries are saved
    # to the database even when the rest of the job transaction is rolled back.
    settings_module.DATABASES["job_logs"] = deepcopy(settings_module.DATABASES["default"])
    # When running unit tests, treat it as a mirror of the default test DB, not a separate test DB of its own
    settings_module.DATABASES["job_logs"]["TEST"] = {"MIRROR": "default"}

    #
    # Plugins
    #

    # Process the plugins and manipulate the specified config settings that are
    # passed in.
    load_plugins(settings_module)

    #
    # Event Broker
    #

    load_event_brokers(settings_module.EVENT_BROKERS)

    #
    # OpenTelemetry log correlation
    #

    # Surface the OTEL trace/span IDs in the default console logs when correlation is enabled. Done here
    # -- after the config is fully loaded, before django.setup() applies dictConfig -- so it honors the
    # *resolved* settings (which may be overridden in nautobot_config.py), not just the env-var defaults
    # baked into LOGGING at settings-import time. The helper itself no-ops unless LOGGING is still the
    # exact dict Nautobot ships, so any operator customization of LOGGING is left alone; likewise a no-op
    # for the TESTING config.
    if (
        not getattr(settings_module, "TESTING", False)
        and getattr(settings_module, "OTEL_PYTHON_DJANGO_INSTRUMENT", False)
        and getattr(settings_module, "OTEL_PYTHON_LOG_CORRELATION", False)
    ):
        from nautobot.core.logging import enable_otel_log_correlation

        enable_otel_log_correlation(settings_module.LOGGING)

    #
    # Job log context
    #

    # Surface the running Job's class path in the default console logs. Runs after the OTEL block above so
    # that, when both apply, a Job's header line reads `... [trace_id=... span_id=...] [job_class_path=... job_result_id=...] :`. Like the OTEL
    # helper, a no-op unless LOGGING is still the exact dict Nautobot ships.
    if not getattr(settings_module, "TESTING", False):
        from nautobot.core.logging import enable_job_log_context

        enable_job_log_context(settings_module.LOGGING)


def load_settings(config_path):
    """Load nautobot_config.py or its equivalent into memory as a `nautobot_config` pseudo-module."""
    if not os.path.exists(config_path):
        raise FileNotFoundError(
            f"Configuration file not found at {config_path} - "
            "Please provide a valid --config-path path, or use 'nautobot-server init' to create a new configuration."
        )
    spec = importlib.util.spec_from_file_location("nautobot_config", config_path)
    settings_module = importlib.util.module_from_spec(spec)
    sys.modules["nautobot_config"] = settings_module
    spec.loader.exec_module(settings_module)
    _preprocess_settings(settings_module, config_path)


class _VerboseHelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    """Argparse Formatter that includes newlines and shows argument defaults."""


class _VersionAction(argparse.Action):
    """Print Nautobot and Django versions."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("nargs", 0)
        kwargs.setdefault("default", argparse.SUPPRESS)
        kwargs.setdefault("type", None)
        super().__init__(*args, **kwargs)

    def __call__(self, parser, namespace, values, option_string):
        from nautobot import __version__

        print(f"Nautobot version: {__version__}")
        print(f"Django version: {django.__version__}")
        print(f"Configuration file: {namespace.config_path}")
        parser.exit(0)


def _init_settings(args):
    """Create a new nautobot_config.py or equivalent."""
    config_path = os.path.expanduser(args.config_path)

    if os.path.exists(config_path):
        print(
            f"A configuration already exists at {config_path}. Please back it up and remove it, or choose another path."
        )
        sys.exit(1)

    if not sys.__stdin__.isatty():
        # Non-interactive invocation
        installation_metrics_enabled = not args.disable_installation_metrics
    elif args.disable_installation_metrics is True:
        installation_metrics_enabled = False
    else:
        # Prompt user
        installation_metrics_enabled = None
        while installation_metrics_enabled is None:
            response = input(
                "Nautobot would like to send anonymized installation metrics to the project's maintainers.\n"
                "These metrics include the installed Nautobot version, the Python version in use, an anonymous\n"
                '"deployment ID", and a list of one-way-hashed names of enabled Nautobot Apps and their versions.\n'
                "Allow Nautobot to send these metrics? [y/n]: "
            )
            try:
                installation_metrics_enabled = is_truthy(response)
            except ValueError:
                print("Please enter 'y' or 'n'.")

    if installation_metrics_enabled:
        print("Installation metrics will be sent when running 'nautobot-server post_upgrade'. Thank you!")
    else:
        print("Installation metrics will not be sent by default.")

    # Create the config
    context = {
        "installation_metrics_enabled": installation_metrics_enabled,
        "secret_key": get_random_secret_key(),
    }
    environment = Environment(loader=BaseLoader, keep_trailing_newline=True, autoescape=True)
    with open(CONFIG_TEMPLATE) as fh:
        template = environment.from_string(fh.read())
    config = template.render(**context)

    dirname = os.path.dirname(config_path)
    if dirname and not os.path.exists(dirname):
        os.makedirs(dirname)

    with open(config_path, "w") as fh:
        fh.write(config)

    print(f"Configuration file created at {config_path}")


def get_config_path():
    """Get the default Nautobot config file path based on the NAUTOBOT_CONFIG or NAUTOBOT_ROOT environment variables."""
    return os.getenv(
        "NAUTOBOT_CONFIG",
        os.path.join(
            os.getenv("NAUTOBOT_ROOT", os.path.expanduser("~/.nautobot")),
            "nautobot_config.py",
        ),
    )


def _split_cli_args(argv):
    """
    Split argv into (top_level_args, subcommand_and_args).

    Top-level options for nautobot-server:
    - `-c` / `-c<val>` is only treated as config_path if it appears BEFORE the subcommand.
      Any `-c` appearing after the subcommand belongs to the subcommand (e.g., `nautobot-server shell -c "..."`).
    - `--config`, `--config=...`, `--config-path`, `--config-path=...` are always treated as
      config_path, even if specified after the subcommand (as tasks.py does with `test ... --config=...`).
    - `--version`, `-h`, `--help` are top-level options before the subcommand.
    """
    top_level_args = []
    subcommand_and_args = []
    subcommand_found = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if not subcommand_found:
            if arg in ("-c", "--config", "--config-path"):
                top_level_args.append(arg)
                if i + 1 < len(argv):
                    top_level_args.append(argv[i + 1])
                    i += 2
                    continue
                i += 1
                continue
            if arg.startswith(("-c", "--config=", "--config-path=")):
                top_level_args.append(arg)
                i += 1
                continue
            if arg in ("--version", "-h", "--help"):
                top_level_args.append(arg)
                i += 1
                continue
            # First non-option is the subcommand
            subcommand_found = True
            subcommand_and_args.append(arg)
            i += 1
            continue

        # After the subcommand has been identified:
        # Long config options (--config, --config-path) still configure nautobot-server
        if arg in ("--config", "--config-path"):
            top_level_args.append(arg)
            if i + 1 < len(argv):
                top_level_args.append(argv[i + 1])
                i += 2
                continue
            i += 1
            continue
        if arg.startswith(("--config=", "--config-path=")):
            top_level_args.append(arg)
            i += 1
            continue

        # Everything else (including -c) belongs to the subcommand
        subcommand_and_args.append(arg)
        i += 1

    return top_level_args, subcommand_and_args


def main():
    """Run administrative tasks."""
    # 4.0 TODO: Remove this workaround when moving to Django 6.0, which supports Python 3.14's "forkserver" method.
    # https://github.com/django/django/pull/19681
    if "test" in sys.argv:
        import multiprocessing

        if multiprocessing.get_start_method() == "forkserver":
            multiprocessing.set_start_method("fork", force=True)

    # Point Django to our 'nautobot_config' pseudo-module that we'll load from the provided config path
    os.environ["DJANGO_SETTINGS_MODULE"] = "nautobot_config"

    default_config_path = get_config_path()

    # Intercept certain CLI parameters and arguments before they reach Django
    parser = CommandParser(
        description=DESCRIPTION,
        usage=USAGE,
        formatter_class=_VerboseHelpFormatter,
    )
    parser.add_argument(
        "-c",
        "--config",
        "--config-path",
        dest="config_path",
        default=default_config_path,
        help="Path to the Nautobot configuration file",
    )
    parser.add_argument("--version", action=_VersionAction, help="Show version numbers and exit")

    # Parse out the `--config` argument here and capture the rest of the CLI args
    top_level_args, unparsed_args = _split_cli_args(sys.argv[1:])
    args, _ = parser.parse_known_args(top_level_args)

    # `nautobot-server init` needs to be handled here, rather than as a Django management subcommand,
    # because Django commands need the settings to already exist and be valid, which we don't have yet at this point!
    # We also handle `nautobot-server version` just so it's consistent with `nautobot-server --version`.
    # We do *not* handle `nautobot-server help` as that will still let the user access the Django help,
    # versus `nautobot-server --help` which only shows the help for `nautobot-server` itself.
    subparsers = parser.add_subparsers(
        dest="subcommand", help="Subcommand to execute", metavar="SUBCOMMAND", required=False
    )

    init_parser = subparsers.add_parser("init", help="Initialize a new Nautobot configuration file")
    init_parser.add_argument(
        "--disable-installation-metrics",
        action="store_true",
        help="Disable sending of anonymized installation metrics for this configuration",
    )
    init_parser.add_argument("config_path", default=None, nargs="?", help="Path to write generated configuration file")
    version_parser = subparsers.add_parser("version", help="Show version numbers and exit")

    try:
        # Handle the special 'init' and 'version' subcommands
        subcommand_and_args = parser.parse_args(unparsed_args)

        if subcommand_and_args.subcommand == "init":
            # Support both "nautobot-server init CONFIG_PATH" and "nautobot-server --config-path CONFIG_PATH init"
            # In the (gross) case of "nautobot-server --config-path PATH_A init PATH_B", PATH_B will win out
            if not subcommand_and_args.config_path:
                subcommand_and_args.config_path = args.config_path
            _init_settings(subcommand_and_args)
        elif subcommand_and_args.subcommand == "version":
            subcommand_and_args.config_path = args.config_path
            _VersionAction(["version"], None)(version_parser, subcommand_and_args, [], "version")
        else:  # No subcommand specified
            parser.print_help()
        parser.exit(0)

    except CommandError as err:
        # Other Django subcommands will be reported as "invalid choice" since all our parser knows are `init`/`version`
        if "invalid choice" not in str(err):
            raise

    # If we get here, it's a regular Django management command - so load in the nautobot_config.py then hand off
    load_settings(args.config_path)

    # Read the flag from the loaded nautobot_config module (registered in sys.modules by load_settings)
    # rather than nautobot.core.settings, so an OTEL_PYTHON_DJANGO_INSTRUMENT override in nautobot_config.py
    # is honored, not just the env-var default.
    nautobot_config = sys.modules["nautobot_config"]
    if nautobot_config.OTEL_PYTHON_DJANGO_INSTRUMENT:
        from nautobot.core.cli.opentelemetry import install_exporters, instrument

        instrument()

        # instrument() installs the auto-instrumentors + tracer provider but NOT the OTLP exporters,
        # because the OTLP gRPC channel is not fork-safe (grpc's C-core would be inherited broken by
        # forked workers -> SIGSEGV). The forking servers install their exporters per process AFTER
        # fork, via their own hooks:
        #   - `start` (uWSGI): the postfork hook in nautobot.core.wsgi.
        #   - `celery`: the worker builds them post-fork via the `worker_process_init` handler, and the
        #     (non-forking) beat scheduler in-process via the `beat_init` handler -- both in
        #     nautobot.core.celery. (`celery <subcommand>` is always launched with `celery` as the
        #     Django subcommand, so its own subcommand/flags never reach this check.)
        # Every other command is single-process, so install the exporters here where in-process channel
        # creation is safe. Only do so when we are positively sure NO forking command is present:
        # checking membership anywhere in unparsed_args (rather than parsing out "the" subcommand) is
        # robust against value-bearing options preceding it (e.g. `--verbosity 2 start`), which would
        # otherwise be misread as the command and wrongly install pre-fork. The trade-off -- a command
        # taking a literal "start"/"celery" argument value would over-skip its in-process exporter -- is
        # safe: a missed export is far better than a SIGSEGV.
        _FORKING_COMMANDS = {"start", "celery"}
        if not _FORKING_COMMANDS.intersection(unparsed_args):
            install_exporters(config=nautobot_config)

    execute_from_command_line([sys.argv[0], *unparsed_args])


if __name__ == "__main__":
    main()
