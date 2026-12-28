"""Tasks for use with Invoke.

(c) 2020-2024 Network To Code
Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at
  http://www.apache.org/licenses/LICENSE-2.0
Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
"""

import concurrent.futures
import fcntl
from functools import partial
import json
import os
import platform
import re
import shlex
import shutil
import struct
import sys
import termios
import time

from invoke import Collection, task as invoke_task, terminals
from invoke.exceptions import Exit, Failure
import invoke.runners

try:
    from PIL import Image

    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False

try:
    import yaml

    HAS_PYYAML = True
except ImportError:
    HAS_PYYAML = False

try:
    # Override built-in print function with rich's pretty-printer function, if available
    from rich import print  # pylint: disable=redefined-builtin
    from rich.console import Console
    from rich.markup import escape

    console = Console()

    HAS_RICH = True
except ModuleNotFoundError:
    HAS_RICH = False


if sys.version_info >= (3, 14):

    def _bytes_to_read(input_) -> int:
        """
        Return how many bytes are waiting on `input_`, reading `FIONREAD` into a buffer sized for a C `int` (4 bytes).

        Baseline `invoke` passes only a 2-byte buffer here, which Python 3.14 and later rejects as a buffer overflow.
        https://github.com/pyinvoke/invoke/issues/1070 documents this, but is not yet fixed in any upstream release.
        Once that's resolved, we can remove this patch.
        """
        if terminals.isatty(input_) and terminals.has_fileno(input_):
            # Original code:
            # fionread = fcntl.ioctl(input_, termios.FIONREAD, b"  ")
            # return int(struct.unpack("h", fionread)[0])
            # Corrected code:
            fionread = fcntl.ioctl(input_, termios.FIONREAD, struct.pack("i", 0))
            return struct.unpack("i", fionread)[0]
        return 1

    # Apply the patched method
    invoke.runners.bytes_to_read = _bytes_to_read


# Base directory path from this file.
BASE_DIR = os.path.join(os.path.dirname(__file__))


def is_truthy(arg):
    """
    Convert "truthy" strings into Booleans.

    Examples:
        >>> is_truthy('yes')
        True

    Args:
        arg (str): Truthy string (True values are y, yes, t, true, on and 1; false values are n, no,
        f, false, off and 0. Raises ValueError if val is anything else.
    """
    if isinstance(arg, bool):
        return arg

    val = str(arg).lower()
    if val in ("y", "yes", "t", "true", "on", "1"):
        return True
    elif val in ("n", "no", "f", "false", "off", "0"):
        return False
    else:
        raise ValueError(f"Invalid truthy value: `{arg}`")


ORIGINAL_COMPOSE_FILES = [
    "docker-compose.yml",
    "docker-compose.postgres.yml",
    "docker-compose.dev.yml",
]

# Use pyinvoke configuration for default values, see http://docs.pyinvoke.org/en/stable/concepts/configuration.html
# Variables may be overwritten in invoke.yml or by the environment variables INVOKE_NAUTOBOT_xxx
namespace = Collection("nautobot")
namespace.configure(
    {
        "nautobot": {
            "project_name": "nautobot",  # extended automatically with Nautobot major/minor ver, see docker_compose()
            "python_ver": "3.14",
            "postgres_ver": "15",
            "local": False,
            "ephemeral_ports": False,
            "compose_dir": os.path.join(BASE_DIR, "development/"),
            "compose_files": ORIGINAL_COMPOSE_FILES.copy(),
            # Image names to use when building from "main" branch
            "docker_image_names_main": [
                # Production containers - not containing development tools
                "networktocode/nautobot",
                "ghcr.io/nautobot/nautobot",
                # Development containers - include development tools like linters
                "networktocode/nautobot-dev",
                "ghcr.io/nautobot/nautobot-dev",
            ],
        }
    }
)


def task(function=None, *args, **kwargs):
    """Task decorator to override the default Invoke task decorator."""

    def task_wrapper(function=None):
        """Wrapper around invoke.task to add the task to the namespace as well."""
        if args or kwargs:
            task_func = invoke_task(*args, **kwargs)(function)
        else:
            task_func = invoke_task(function)
        namespace.add_task(task_func)
        return task_func

    if function:
        # The decorator was called with no arguments
        return task_wrapper(function)
    # The decorator was called with arguments
    return task_wrapper


def print_command(command, env=None):
    r"""
    >>> command = "docker buildx build . --platform linux/amd64 --target final --load -f ./docker/Dockerfile --build-arg PYTHON_VER=3.14 -t networktocode/nautobot-py3.14:local --no-cache"
    >>> print_command(command)
    docker buildx build . \
        --platform linux/amd64 \
        --target final \
        --load \
        -f ./docker/Dockerfile \
        --build-arg PYTHON_VER=3.14 \
        -t networktocode/nautobot-py3.14:local \
        --no-cache
    >>> env = {"PYTHON_VER": "3.14"}
    >>> print_command(command, env=env)
    PYTHON_VER=3.14 \
    docker buildx build . \
        --platform linux/amd64 \
        --target final \
        --load \
        -f ./docker/Dockerfile \
        --build-arg PYTHON_VER=3.14 \
        -t networktocode/nautobot-py3.14:local \
        --no-cache
    """
    # Everywhere we have a `--foo`, a `-f`, a `--foo bar`, or a `-f bar`, wrap to a new line
    formatted_command = re.sub(r"\s+(--?\w+(\s+[^-]\S*)?)", r" \\\n    \1", command)
    formatted_env = ""
    if env:
        formatted_env = " \\\n".join(f"{var}={value}" for var, value in env.items()) + " \\\n"
    if HAS_RICH:
        console.print(f"[dim]{escape(formatted_env)}{escape(formatted_command)}[/dim]", soft_wrap=True)
    else:
        print(f"{formatted_env}{formatted_command}")


def get_nautobot_major_minor_version(context):
    command = r"""grep '^version = ' pyproject.toml | sed -E 's/version = "([0-9]+\.[0-9]+).*"/\1/'"""
    return context.run(command, hide=True).stdout.strip()


def docker_compose(context, command, **kwargs):
    """Helper function for running a specific docker compose command with all appropriate parameters and environment.

    Args:
        context (obj): Used to run specific commands
        command (str): Command string to append to the "docker compose ..." command, such as "build", "up", etc.
        **kwargs: Passed through to the context.run() call.
    """
    if is_truthy(context.nautobot.local):
        raise Exit("docker_compose task called but context specifies local, i.e. not to use docker compose")

    NAUTOBOT_VER = get_nautobot_major_minor_version(context)
    project_name = (
        "development"
        if context.nautobot.project_name == "development"
        else f"{context.nautobot.project_name}-{NAUTOBOT_VER.replace('.', '-')}"
    )
    compose_command_tokens = [
        "docker compose",
        f'--project-name "{project_name}"',
        f'--project-directory "{context.nautobot.compose_dir}"',
    ]

    for compose_file in context.nautobot.compose_files:
        if compose_file == "docker-compose.postgres.yml":
            compose_file = f"docker-compose.postgres.{context.nautobot.postgres_ver}.yml"
        compose_file_path = os.path.join(context.nautobot.compose_dir, compose_file)
        compose_command_tokens.append(f'-f "{compose_file_path}"')

    # Determine which ports mapping strategy to use
    if context.nautobot.ephemeral_ports and context.nautobot.compose_files == ORIGINAL_COMPOSE_FILES:
        compose_command_tokens.append(
            f'-f "{os.path.join(context.nautobot.compose_dir, "docker-compose.ephemeral-ports.yml")}"'
        )

    compose_command_tokens.append(command)

    # If `service` was passed as a kwarg, add it to the end.
    service = kwargs.pop("service", None)
    if service is not None:
        compose_command_tokens.append(service)

    if "hide" not in kwargs:
        print(f'Running docker compose command "{command}"')
    compose_command = " ".join(compose_command_tokens)
    env = kwargs.pop("env", {})
    env.update(
        {
            "NAUTOBOT_VER": NAUTOBOT_VER,
            "POSTGRES_VER": context.nautobot.postgres_ver,
            "PYTHON_VER": context.nautobot.python_ver,
        }
    )
    if "hide" not in kwargs:
        print_command(compose_command, env=env)
    return context.run(compose_command, env=env, **kwargs)


def run_command(context, command, service="nautobot", command_env=None, **kwargs):
    """Wrapper to run a command locally or inside the provided container."""
    if is_truthy(context.nautobot.local):
        env = kwargs.pop("env", {})
        env.update(command_env or {})
        if "hide" not in kwargs:
            print_command(command, env=env)
        return context.run(command, pty=True, env=env, **kwargs)
    else:
        # Check if Nautobot is running; no need to start another Nautobot container to run a command
        docker_compose_status = "ps --services --filter status=running"
        results = docker_compose(context, docker_compose_status, hide="out")

        root = kwargs.pop("root", False)
        cmd_env = ""
        if command_env:
            for key, value in command_env.items():
                cmd_env += f'--env "{key}={value}" '

        if service in results.stdout:
            compose_command = f"exec {'--user=root ' if root else ''}{cmd_env}{service} {command}"
        else:
            # Explicitly set the container name to allow network access by calling "nautobot:<port>"
            compose_command = (
                f"run {'--user=root ' if root else ''}--rm "
                f"{cmd_env}--name '{service}' --entrypoint '{command}' {service}"
            )

        return docker_compose(context, compose_command, pty=True, **kwargs)


# ------------------------------------------------------------------------------
# ENVIRONMENT
# ------------------------------------------------------------------------------
@task(
    help={
        "branch": "Branch name to switch to",
        "create": "If specified, create the branch as a new branch",
        "parent": "If specified with --create, use the given parent branch as baseline instead of the current branch",
    }
)
def branch(context, *, branch=None, create=False, parent=None):  # pylint: disable=redefined-outer-name
    """Switch to a different Git branch, creating it if requested."""
    if not branch:
        raise Exit("No branch specified, use --branch option")

    if not context.nautobot.local:
        # Stop current containers as the new branch may have a different project name
        # TODO: could we detect whether the new branch has the same base branch as current and skip this if so?
        stop(context)

    if create:
        if parent is not None:
            command = f"git checkout '{parent}' && git pull"
            print_command(command)
            context.run(command, pty=True)
        command = f"git checkout -b '{branch}'"
        print_command(command)
        context.run(command, pty=True)
    else:
        command = f"git checkout '{branch}'"
        print_command(command)
        context.run(command, pty=True)


# ------------------------------------------------------------------------------
# BUILD
# ------------------------------------------------------------------------------
@task(
    help={
        "force_rm": "Always remove intermediate containers.",
        "cache": "Whether to use Docker's cache when building the image. (Default: enabled)",
        "poetry_parallel": "Enable/disable poetry to install packages in parallel. (Default: True)",
        "pull": "Whether to pull Docker images when building the image. (Default: disabled)",
        "service": "If specified, only build these services; can be provided multiple times (i.e. -s nautobot -s celery_worker).",
    },
    iterable=["service"],
)
def build(context, force_rm=False, cache=True, poetry_parallel=True, pull=False, service=None):
    """Build Nautobot docker image."""
    command = f"build --build-arg PYTHON_VER={context.nautobot.python_ver}"

    if not cache:
        command += " --no-cache"
    if force_rm:
        command += " --force-rm"
    if poetry_parallel:
        command += " --build-arg POETRY_INSTALLER_PARALLEL=true"
    if pull:
        command += " --pull"

    service = " ".join(service) if service else None
    print(f"Building {service or 'all services'} with Python {context.nautobot.python_ver}...")

    docker_compose(context, command, service=service, env={"DOCKER_BUILDKIT": "1", "COMPOSE_DOCKER_CLI_BUILD": "1"})


@task(
    help={
        "poetry_parallel": "Enable/disable poetry to install packages in parallel. (Default: True)",
    }
)
def build_dependencies(context, poetry_parallel=True):
    # Determine preferred/default target architecture
    output = context.run("docker buildx inspect default", env={"PYTHON_VER": context.nautobot.python_ver}, hide=True)
    result = re.search(r"Platforms: ([^,\n]+)", output.stdout)

    build_kwargs = {
        "dependencies_base_branch": "local",
        "poetry_parallel": poetry_parallel,
        "tag": f"ghcr.io/nautobot/nautobot-dependencies:local-py{context.nautobot.python_ver}",
        "target": "dependencies",
    }

    if len(result.groups()) < 1:
        print("Failed to identify platform building for, falling back to default.")

    else:
        build_kwargs["platforms"] = result.group(1)

    buildx(context, **build_kwargs)


@task(
    help={
        "cache": "Whether to use Docker's cache when building the image. (Default: enabled)",
        "cache_dir": "Directory to use for caching buildx output. (Default: current directory)",
        "platforms": "Comma-separated list of strings for which to build. (Default: linux/amd64)",
        "tag": "Tags to be applied to the built image. (Default: depends on the --target)",
        "target": "Build target from the Dockerfile. (Default: dev)",
        "poetry_parallel": "Enable/disable poetry to install packages in parallel. (Default: False)",
    }
)
def buildx(
    context,
    cache=False,
    cache_dir="",
    platforms="linux/amd64",
    tag=None,
    target="dev",
    poetry_parallel=False,
):
    """Build Nautobot docker image using the experimental buildx docker functionality (multi-arch capability)."""
    print(f"Building Nautobot {target} target with Python {context.nautobot.python_ver} for {platforms}...")
    if tag is None:
        if target == "dev":
            pass
        if target == "final-dev":
            tag = f"networktocode/nautobot-dev-py{context.nautobot.python_ver}:local"
        elif target == "final":
            tag = f"networktocode/nautobot-py{context.nautobot.python_ver}:local"
        else:
            print(f"Not sure what should be the standard tag for target {target}, will not tag.")
    command_tokens = [
        "docker buildx build .",
        f"--platform {platforms}",
        f"--target {target}",
        "--load",
        "-f ./docker/Dockerfile",
        f"--build-arg PYTHON_VER={context.nautobot.python_ver}",
    ]
    if tag is not None:
        command_tokens.append(f"-t {tag}")
    if not cache:
        command_tokens.append("--no-cache")
    else:
        command_tokens += [
            f"--cache-to type=local,dest={cache_dir}/{context.nautobot.python_ver}",
            f"--cache-from type=local,src={cache_dir}/{context.nautobot.python_ver}",
        ]
    if poetry_parallel:
        command_tokens.append("--build-arg POETRY_INSTALLER_PARALLEL=true")

    command = " ".join(command_tokens)
    env = {"PYTHON_VER": context.nautobot.python_ver}

    print_command(command, env=env)
    context.run(command, env=env)


def get_nautobot_version():
    """Directly parse `pyproject.toml` and extract the version."""
    with open("pyproject.toml", "r") as fh:
        content = fh.read()

    version_match = re.findall(r"version = \"(.*)\"\n", content)
    return version_match[0]


def get_dependency_version(dependency_name):
    """Get the version of a given direct dependency from `pyproject.toml`."""
    with open("pyproject.toml", "r") as fh:
        content = fh.read()

    version_match = re.search(rf'^{dependency_name} = .*"[~^]?([0-9.]+)"', content, flags=re.MULTILINE)
    return version_match.group(1)


@task
def dump_service_ports_to_disk(context):
    """Useful for downstream utilities without direct docker access to determine ports.

    This function will sometimes be called asynchronously while containers are still
    firing up, hence the `attempt` loop.
    """
    service_ports = {}

    for _attempt in range(4):  # pylint: disable=unused-variable
        result = docker_compose(context, "ps --format json", hide=True)

        for line in result.stdout.splitlines():
            try:
                service_def = json.loads(line)
                service_name = re.search(
                    r"com\.docker\.compose\.service=(?P<service>\w+)", service_def["Labels"]
                ).group("service")

                ports_found = {}
                for port in service_def["Publishers"]:
                    if port.get("PublishedPort", 0):
                        ports_found[port["TargetPort"]] = port["PublishedPort"]

                if ports_found:
                    service_ports[service_name] = ports_found
            except (json.decoder.JSONDecodeError, AttributeError, IndexError, KeyError):
                continue

        # Confirm required services are started
        if set(["nautobot", "celery_worker"]).issubset(service_ports.keys()):
            break

        time.sleep(15)

    with open(".service_ports.json", "w") as f:
        json.dump(service_ports, f, indent=4)


@task(
    help={
        "branch": "Source branch used to push.",
        "commit": "Commit hash used to tag the image.",
        "datestamp": "Datestamp used to tag the develop image.",
    }
)
def docker_push(context, branch, commit="", datestamp=""):  # pylint: disable=redefined-outer-name
    """Tags and pushes docker images to the appropriate repos, intended for release use only.

    Before running this command, you **must** be on the `main` branch and **must** have run
    the appropriate set of `invoke buildx` commands. Refer to the developer release-checklist docs for details.
    """
    nautobot_version = get_nautobot_version()

    docker_image_tags_main = [
        f"stable-py{context.nautobot.python_ver}",
        f"{nautobot_version}-py{context.nautobot.python_ver}",
    ]

    if context.nautobot.python_ver == "3.12":
        docker_image_tags_main += ["stable", f"{nautobot_version}"]
    if branch == "main":
        docker_image_names = context.nautobot.docker_image_names_main
        docker_image_tags = docker_image_tags_main
    else:
        raise Exit(f"Unknown Branch ({branch}) Specified", 1)

    for image_name in docker_image_names:
        for image_tag in docker_image_tags:
            if image_name.endswith("-dev"):
                # Use the development image as the basis for this tag and push
                local_image = f"networktocode/nautobot-dev-py{context.nautobot.python_ver}:local"
            else:
                # Use the production image as the basis for this tag and push
                local_image = f"networktocode/nautobot-py{context.nautobot.python_ver}:local"
            new_image = f"{image_name}:{image_tag}"
            tag_command = f"docker tag {local_image} {new_image}"
            push_command = f"docker push {new_image}"
            print(f"Tagging {local_image} as {new_image}")
            context.run(tag_command)
            print(f"Pushing {new_image}")
            context.run(push_command)

    print("\nThe following Images have been pushed:\n")
    for image_name in docker_image_names:
        for image_tag in docker_image_tags:
            new_image = f"{image_name}:{image_tag}"
            print(new_image)


# ------------------------------------------------------------------------------
# START / STOP / DEBUG
# ------------------------------------------------------------------------------
def _parse_env_kwargs(env) -> dict:
    """Parse a list of 'KEY=VALUE' strings into a dict.

    Args:
        env: None, or an iterable of 'KEY=VALUE' strings (as produced by invoke's
            iterable=['env'] CLI argument).

    Returns:
        dict mapping keys to values; empty dict if env is falsy.
    """
    if not env:
        return {}
    result = {}
    for item in env:
        if "=" not in item:
            raise Exit(f"Invalid --env value {item!r}; expected KEY=VALUE.")
        key, value = item.split("=", 1)
        result[key] = value
    return result


@task(
    help={
        "service": "If specified, only affect the specified service(s); can be provided multiple times (i.e. -s nautobot -s celery_worker).",
        "env": "Environment variable in KEY=VALUE format; can be provided multiple times (i.e. -e FOO=bar -e BAZ=qux).",
    },
    iterable=["service", "env"],
)
def debug(context, service=None, env=None):
    """Start all services, or specified service(s) and their dependencies, in debug mode."""
    service = " ".join(service) if service else ""
    dict_env = _parse_env_kwargs(env)
    print(f"Starting {service or 'all services'} in debug mode...")
    with concurrent.futures.ThreadPoolExecutor() as executor:
        executor.submit(dump_service_ports_to_disk, context)
        docker_compose(context, "up", service=service, env=dict_env)


@task(
    help={
        "service": "If specified, only affect the specified service(s); can be provided multiple times (i.e. -s nautobot -s celery_worker).",
        "env": "Environment variable in KEY=VALUE format; can be provided multiple times (i.e. -e FOO=bar -e BAZ=qux).",
    },
    iterable=["service", "env"],
)
def start(context, service=None, env=None):
    """Start all services, or specified service(s) and their dependencies, in detached mode."""
    service = " ".join(service) if service else ""
    dict_env = _parse_env_kwargs(env)
    print(f"Starting {service or 'all services'} in detached mode...")
    docker_compose(context, "up --detach", service=service, env=dict_env)
    dump_service_ports_to_disk(context)


@task(
    help={
        "service": "If specified, only affect the specified service(s); can be provided multiple times (i.e. -s nautobot -s celery_worker).",
        "env": "Environment variable in KEY=VALUE format; can be provided multiple times (i.e. -e FOO=bar -e BAZ=qux).",
    },
    iterable=["service", "env"],
)
def restart(context, service=None, env=None):
    """Gracefully restart specified or all services."""
    service = " ".join(service) if service else ""
    dict_env = _parse_env_kwargs(env)
    print(f"Restarting {service or 'all services'}...")
    docker_compose(context, "restart", service=service, env=dict_env)


@task(
    help={
        "service": "If specified, only affect the specified service(s); can be provided multiple times (i.e. -s nautobot -s celery_worker)."
    },
    iterable=["service"],
)
def stop(context, service=None):
    """Stop specified or all services, if service is not specified, remove all containers."""
    service = " ".join(service) if service else ""
    print(f"Stopping {service or 'all services'}...")
    if not service:
        docker_compose(context, "--profile '*' down --remove-orphans")
    else:
        docker_compose(context, "stop", service=service)


@task
def destroy(context):
    """Destroy all containers and volumes."""
    print("Destroying Nautobot...")
    docker_compose(context, "down --volumes --remove-orphans")


@task(help={"workspace_launch": "Relaunch vscode using workspace file? Defaults to True."})
def vscode(context, workspace_launch=True):
    """Visual Studio Code specific environment helpers.

    workspace_launch: This will re-launch VSCode using the workspace file/settings. Has no
    affect if user is already in the workspace.
    """
    if not HAS_PYYAML:
        raise Exit("You must install pyyaml ('pip install --user pyyaml') to use this command.")

    # Setup PYTHON version if using docker dev containers
    env_file_path = os.path.join(BASE_DIR, "development/.env")
    try:
        with open(env_file_path, "r") as env_file_obj:
            lines = env_file_obj.readlines()
    except FileNotFoundError:
        lines = []
    finally:
        cleaned_lines = [
            og_line for og_line in lines if not re.match(r"^(NAUTOBOT_VER|POSTGRES_VER|PYTHON_VER)=", og_line)
        ]
        cleaned_lines.append(f"NAUTOBOT_VER={get_nautobot_major_minor_version(context)}")
        cleaned_lines.append(f"POSTGRES_VER={context.nautobot.postgres_ver}")
        cleaned_lines.append(f"PYTHON_VER={context.nautobot.python_ver}")
        with open(env_file_path, "w") as env_file_obj:
            env_file_obj.write("\n".join(cleaned_lines))

    # Start nautobot services with debugpy enabled
    try:
        with open("invoke.yml", "r") as f:
            invoke_settings = yaml.safe_load(f)
    except FileNotFoundError:
        invoke_settings = {"nautobot": {}}

    # Dont clobber someones existing compose_files settings arrangement
    # But otherwise, make sure docker compose has the debugpy settings
    if not invoke_settings.get("nautobot", {}).get("compose_files", None):
        invoke_settings["nautobot"]["compose_files"] = [
            f"docker-compose.{pattern}yml" for pattern in ["", "postgres.", "dev.", "vscode-rdb."]
        ]

        with open("invoke.yml", "w") as f:
            yaml.dump(invoke_settings, f)

    if workspace_launch:
        command = "code nautobot.code-workspace"
        context.run(command, env={"PYTHON_VER": context.nautobot.python_ver})


@task(
    help={
        "service": "If specified, only display logs for the specified service(s) (default: all); can be provided multiple times (i.e. -s nautobot -s celery_worker)",
        "follow": "Flag to follow logs (default: False)",
        "tail": "Tail N number of lines (default: all)",
    },
    iterable=["service"],
)
def logs(context, service=None, follow=False, tail=0):
    """View the logs of all docker compose services or a specified subset."""
    command = "logs"

    if follow:
        command += " --follow"
    if tail:
        command += f" --tail={tail}"

    service = " ".join(service) if service else None
    docker_compose(context, command, service=service)


# ------------------------------------------------------------------------------
# ACTIONS
# ------------------------------------------------------------------------------
@task(
    help={
        "quiet": "Suppress verbose output on launch",
        "print_sql": "Enable printing of all executed SQL statements",
        "command": "Python code to execute non-interactively, instead of launching an interactive shell",
    }
)
def nbshell(context, quiet=False, print_sql=False, command=None):
    """Launch an interactive Nautobot shell, or run a single Python command non-interactively."""
    cmd = "nautobot-server nbshell"

    if quiet:
        cmd += " --quiet"
    if print_sql:
        cmd += " --print-sql"
    if command:
        cmd += f" --command {shlex.quote(command)}"

    run_command(context, cmd)


@task(
    help={
        "service": "Name of the service to shell into",
        "root": "Launch shell as root",
        "command": "Run this one-off command in the container instead of launching an interactive shell.",
    }
)
def cli(context, service="nautobot", root=False, command=""):
    """Launch a bash shell inside the running Nautobot (or other) Docker container, or run a one-off command with `-c`."""
    context.nautobot.local = False
    cmd = command or "bash"

    run_command(context, cmd, service=service, root=root)


@task(
    help={
        "user": "Name of the superuser to create. (Default: admin)",
    }
)
def createsuperuser(context, user="admin"):
    """Create a new Nautobot superuser account (default: "admin"), will prompt for password."""
    command = f"nautobot-server createsuperuser --username {user}"

    run_command(context, command)


@task(help={"name": "Use this name for migration file(s). If unspecified, a name will be generated."})
def makemigrations(context, name=""):
    """Perform makemigrations operation in Django."""
    command = "nautobot-server makemigrations"

    if name:
        command += f" --name {name}"

    run_command(context, command)


@task
def showmigrations(context):
    """Perform showmigrations operation in Django."""
    command = "nautobot-server showmigrations"

    run_command(context, command)


@task
def migrate(context):
    """Perform migrate operation in Django."""
    command = "nautobot-server migrate"

    run_command(context, command)


@task(help={})
def post_upgrade(context):
    """
    Performs Nautobot common post-upgrade operations using a single entrypoint.

    This will run the following management commands with default settings, in order:

    - migrate
    - clear_cache
    - trace_paths
    - collectstatic
    - remove_stale_contenttypes
    - clearsessions
    - send_installation_metrics
    - refresh_content_type_cache
    - refresh_dynamic_group_member_caches
    """
    command = "nautobot-server post_upgrade"

    run_command(context, command)


@task(
    help={
        "filepath": "Path to the file to create or overwrite",
        "format": "Output serialization format for dumped data. (Choices: json, xml, yaml)",
        "model": "Model to include, such as 'dcim.device', repeat as needed",
    },
    iterable=["model"],
)
def dumpdata(context, format="json", model=None, filepath=None):  # pylint: disable=redefined-builtin
    """Dump data from database to db_output file."""
    if not filepath:
        filepath = f"db_output.{format}"
    command_tokens = [
        "nautobot-server dumpdata",
        f"--indent 2 --format {format} --natural-foreign --natural-primary",
        f"--output {filepath}",
    ]
    if model is not None:
        command_tokens += [" ".join(model)]
    run_command(context, " \\\n    ".join(command_tokens))


@task(help={"filepath": "Name and path of file to load."})
def loaddata(context, filepath="db_output.json"):
    """Load data from file."""
    command = f"nautobot-server loaddata {filepath}"
    run_command(context, command)


@task(help={"command": "npm command to be executed, e.g. `ci`, `install`, `remove`, `update`, etc."})
def npm(context, command):
    """Execute any given npm command inside `ui` directory."""
    run_command(context, f"npm --prefix nautobot/ui {command}", service="ui_build")


@task(help={"watch": "Spawn a continuous process to watch source files and trigger re-build when they are changed."})
def ui_build(context, watch=False):
    """Build Nautobot UI from source."""
    command = "run build"
    if watch:
        command += ":watch"
    npm(context, command)


@task
def ui_code_check(context):
    """Check Nautobot UI source code style and formatting."""
    command = "run code:check"
    npm(context, command)


@task
def ui_code_format(context):
    """Format Nautobot UI source code."""
    command = "run code:format"
    npm(context, command)


@task()
def build_and_check_docs(context):
    """Build docs for use within Nautobot."""
    build_nautobot_docs(context)
    build_example_app_docs(context)


def build_nautobot_docs(context):
    "Build Nautobot docs."
    command = "mkdocs build"
    run_command(context, command)


def build_example_app_docs(context):
    """Build Example App docs."""
    command = "mkdocs build"
    if is_truthy(context.nautobot.local):
        local_command = f"cd examples/example_app && {command}"
        print_command(local_command)
        context.run(local_command, pty=True)
    else:
        docker_command = f"run --rm --workdir='/source/examples/example_app' --entrypoint '{command}' nautobot"
        docker_compose(context, docker_command, pty=True)


@task(
    help={
        "version": "Nautobot version number to associate with the release notes.",
        "date": "Date of the release (default: today).",
        "keep": "Keep existing change fragment files. Useful for testing. (default: False).",
    }
)
def generate_release_notes(context, version="", date="", keep=False):  # pylint: disable=redefined-outer-name
    """Generate Release Notes using Towncrier."""
    command = "poetry run towncrier build"
    if not version:
        version = context.run("poetry version --short", hide=True).stdout.strip()
    command += f" --version {version}"
    if date:
        command += f" --date {date}"
    command += " --keep" if keep else " --yes"

    # N/A for Nautobot core; we create `nautobot/docs/release-notes/version-X.Y.md` for new X.Y versions in advance
    # version_major_minor = ".".join(version.split(".")[:2])
    # context.run(f"poetry run python scripts/ensure_release_notes.py --version {version_major_minor}")

    # Due to issues with git repo ownership in the containers, this must always run locally.
    context.run(command)


def task_navigate_to_service_port(context, service: str, internal_port: str, proto: str = "http", creds: str = ""):
    """Navigate to the default system application for a specified uri."""
    nautobot_raw_uri = docker_compose(context, f"port {service} {internal_port}").stdout.rstrip()
    # nautobot_raw_uri = docker_compose(context, "port nautobot 8080", hide=True).stdout.rstrip()
    nautobot_url = f"{proto}://{creds}{nautobot_raw_uri}".replace("0.0.0.0", "127.0.0.1")  # ruff: ignore[hardcoded-bind-all-interfaces]

    if platform.system().lower() == "darwin":
        open_cmd = "open"
    else:
        open_cmd = "xdg-open"
    try:
        context.run(f"{open_cmd} {nautobot_url}", hide="err")
    except Failure:
        print(f"Unable to open browser. {service} interface available at {nautobot_url}")


@task
def open_nautobot_web(context):
    """Navigate to the Nautobot interface in your web browser."""
    task_navigate_to_service_port(context, "nautobot", "8080")


@task
def open_docs_web(context):
    """Navigate to the mkdocs interface in your web browser."""
    task_navigate_to_service_port(context, "mkdocs", "8001")


@task
def open_selenium_vnc(context):
    """Navigate to the selenium VNC browser view."""
    task_navigate_to_service_port(context, "selenium", "5900", proto="vnc", creds=":secret@")


# ------------------------------------------------------------------------------
# TESTS AND LINTING
# ------------------------------------------------------------------------------

PYTHON_LINT_TARGETS = ["development/", "examples/", "nautobot/", "scripts/", "tasks.py"]


@task(
    help={
        "jobs": "Number of parallel processes to split into (default 1, use 0 to autodetect available CPU count)."
        "Use with caution, as we've seen occasional false positives when running with values other than 1.",
        "recursive": "Must be set if target is a directory rather than a module or file name",
        "target": "Module or file or directory to inspect, repeatable",
        "verbose": "Output additional information verbosely",
    },
    iterable=["target"],
)
def pylint(context, jobs=1, recursive=False, target=None, verbose=False):
    """Perform static analysis of Nautobot code."""
    # The Playwright test code imports pytest and playwright, which only the optional playwright group installs.
    if run_command(context, 'python -c "import playwright, pytest"', warn=True, hide=True).failed:
        raise Exit("pylint needs pytest and playwright. Install them with `poetry install --with playwright`.")

    command = "pylint "
    if verbose:
        command += "--verbose "
    if jobs != 1:
        command += f"--jobs={jobs} "
    if not target:
        # Lint everything
        target = PYTHON_LINT_TARGETS
        recursive = True

    if recursive:
        command += "--recursive=y "
    command += " ".join(target)
    run_command(context, command)


@task(
    help={
        "fix": "Automatically apply formatting and linting recommendations. May not be able to fix all linting issues.",
        "target": "File or directory to inspect, repeatable (default: all files in the project will be inspected)",
        "output_format": "For CI purposes, can be ignored otherwise.",
        "diff": "Display any problems ruff finds",
    },
    iterable=["target"],
)
def ruff(context, fix=False, diff=False, target=None, output_format="concise"):
    """Run ruff to perform code formatting and linting."""
    if not target:
        target = PYTHON_LINT_TARGETS

    command = "ruff format "
    if not fix:
        command += "--check "
        if diff:
            command += "--diff "
    command += " ".join(target)
    format_result = run_command(context, command, warn=True)

    command = "ruff check "
    if fix:
        command += "--fix "
    elif diff:
        command += "--diff "
    command += f"--output-format {output_format} "
    command += " ".join(target)
    lint_result = run_command(context, command, warn=True)

    if not (format_result and lint_result):
        if not fix:
            raise Exit("'ruff format' and/or 'ruff check' failed; you may want to run 'invoke ruff --fix'", code=1)
        raise Exit("'ruff format` and/or 'ruff check' failed; please see above for specifics", code=1)
    print("ruff successful!")


@task
def yamllint(context):
    """Run yamllint to validate formatting applies to YAML standards."""
    # TODO: enable for directories other than nautobot/docs and fix all warnings
    command = "yamllint nautobot/docs nautobot/core/settings.yaml --format standard"
    run_command(context, command)


@task
def serve_docs(context):
    """Runs local instance of mkdocs serve on port 8001 (ctrl-c to stop)."""
    if is_truthy(context.nautobot.local):
        run_command(context, "mkdocs serve --livereload")
    else:
        start(context, service=["mkdocs"])


class PNGNotOptimized(Exception):
    """Exception raised by _optimize_png() and _convert_png_to_webp() if a non-optimized PNG file is not fixable."""


def _optimize_png(directory, filename, fix):
    """Check/optimize a PNG file (alpha channel stripped if not needed, converted to indexed color if possible)."""
    filepath = os.path.join(directory, filename)
    img = Image.open(filepath)
    if img.format != "PNG":
        raise PNGNotOptimized(f"{filepath} isn't actually a PNG file!")

    if img.mode == "RGBA":  # 24-bit color with alpha channel
        # Does it actually *use* the alpha channel for transparency?
        extrema = img.getextrema()
        # Is the minimum [0] alpha [3] value for any pixel in the image less than full opacity (255)?
        if extrema[3][0] == 255:
            # no actual transparency, we can strip the alpha channel and convert it to indexed mode
            if not fix:
                raise PNGNotOptimized(f"{filepath} has an unnecessary alpha channel.")
            # Note that converting directly from RGBA to P mode will always use a "web-safe" palette,
            # rather than an appropriately adaptive palette. Hence why we do it in two steps.
            img = img.convert(mode="RGB")
            img = img.convert(mode="P", palette=Image.Palette.ADAPTIVE)
            img.save(filepath, optimize=True)
            print(f"Optimized {filepath}")
    elif img.mode == "RGB":
        if not fix:
            raise PNGNotOptimized(f"{filepath} is not indexed color mode.")
        img = img.convert(mode="P", palette=Image.Palette.ADAPTIVE)
        img.save(filepath, optimize=True)
        print(f"Optimized {filepath}")


def _convert_png_to_webp(directory, filename, fix):
    """Convert a PNG file to optimized lossless WebP."""
    filepath = os.path.join(directory, filename)
    img = Image.open(filepath)
    if img.format != "PNG":
        raise PNGNotOptimized(f"{filepath} isn't actually a PNG file!")

    if not fix:
        raise PNGNotOptimized(f"{filepath} is a PNG but should be converted to WebP.")

    webp_filepath = os.path.splitext(filepath)[0] + ".webp"
    img.save(
        webp_filepath,
        lossless=True,
        quality=100,  # 0-100, higher value is slower but "more effort"
        method=6,  # 0-6, higher value is slower but "better"
    )
    os.unlink(filepath)
    print(f"Converted {filepath} to {webp_filepath}")


@task(iterable=["path"])
def compress_images(context, path=None, fix=False):
    """Check whether included images are well-optimized, and optionally compress them if desirable."""
    if not HAS_PILLOW:
        raise Exit("Pillow (PIL) must be installed, perhaps you need to use 'poetry run invoke'?")

    if not path:
        path = ["nautobot", "examples"]

    unoptimized = 0
    for root_dir in path:
        for root, dirnames, filenames in os.walk(root_dir):
            if "node_modules" in dirnames:
                dirnames.remove("node_modules")
            if "dist" in dirnames:
                dirnames.remove("dist")
            for filename in [f for f in filenames if f.endswith(".png")]:
                try:
                    if "nautobot/docs" in root:
                        _convert_png_to_webp(root, filename, fix)
                    else:
                        _optimize_png(root, filename, fix)
                except PNGNotOptimized as err:
                    print(err.args[0])
                    unoptimized += 1

    if unoptimized > 0:
        raise Exit(f"Found {unoptimized} image files that are not optimized", code=1)


@task
def hadolint(context):
    """Check Dockerfile for hadolint compliance and other style issues."""
    command = "hadolint docker/Dockerfile"
    run_command(context, command)


@task
def markdownlint(context, fix=False):
    """Lint Markdown files."""
    if fix:
        # Disable md044 (proper-names) only while fixing: its fixer over-applies
        # proper-name capitalization to URLs, link/image targets, icons, etc.
        command = "pymarkdown --disable-rules md044 fix --recurse changes examples nautobot/docs *.md"
        run_command(context, command)
    # fix mode doesn't scan/report issues it can't fix, so always run scan even after fixing
    command = "pymarkdown scan --recurse changes examples nautobot/docs *.md"
    run_command(context, command)


@task(help={"fix": "Automatically apply linting recommendations. May not be able to fix all linting issues."})
def eslint(context, fix=False):
    """Run ESLint to perform JavaScript code linting. Optionally, make an attempt to fix found issues with `--fix` flag."""
    command = "run eslint"
    if fix:
        command += ":fix"
    npm(context, command)


@task(help={"fix": "Automatically apply recommended formatting."})
def prettier(context, fix=False):
    """Run Prettier to perform JavaScript code formatting. By default only validate the formatting, optionally apply it with `--fix` flag."""
    command = "run prettier"
    if fix:
        command += ":fix"
    npm(context, command)


@task
def djhtml(context, fix=False):
    """Indent Django template files."""
    command = "djhtml nautobot/*/templates examples/*/*/templates --tabwidth 4"
    if not fix:
        command += " --check"
    run_command(context, f'bash -c "{command}"')  # needed for glob expansion


@task
def djlint(context):  # djLint auto-formatter is a beta feature at the time of implementing this task, so skip fix mode.
    """Lint and check Django template files formatting."""
    command = "djlint nautobot examples --lint"
    run_command(context, command)


@task
def check_migrations(context):
    """Check for missing migrations."""
    command = "nautobot-server --config=nautobot/core/tests/nautobot_config.py makemigrations --dry-run --check"

    run_command(context, command)


@task(
    help={
        "api_version": "Check a single specified API version only.",
    },
)
def check_schema(context, api_version=None):
    """Render the REST API schema and check for problems."""
    if api_version is not None:
        api_versions = [api_version]
    else:
        nautobot_version = get_nautobot_version()
        # logic equivalent to nautobot.core.settings REST_FRAMEWORK_ALLOWED_VERSIONS - keep them in sync!
        current_major, current_minor = [int(v) for v in nautobot_version.split(".")[:2]]
        if current_major > 3:
            raise RuntimeError(f"check_schemas version calc must be updated to handle version {current_major}")
        api_versions = ["2.1", "2.2", "2.3", "2.4"] + [
            f"{current_major}.{minor}" for minor in range(0, current_minor + 1)
        ]

    for api_vers in api_versions:
        command = f"nautobot-server spectacular --api-version {api_vers} --validate --fail-on-warn --file /dev/null"
        run_command(context, command)


@task(
    help={
        "app": "Run only one app's Playwright tests, by app label (e.g. 'dcim' runs nautobot/dcim/tests/integration).",
        "url": "Base URL of the running Nautobot instance under test (default: NAUTOBOT_PLAYWRIGHT_URL, or http://localhost:8080).",
        "username": "Login username for the instance under test (default: NAUTOBOT_PLAYWRIGHT_USERNAME, or admin).",
        "password": "Login password for the instance under test (default: NAUTOBOT_PLAYWRIGHT_PASSWORD, or admin).",
        "token": "REST API token for the instance under test (default: NAUTOBOT_PLAYWRIGHT_API_TOKEN, or the dev token).",
        "headed": "Run the browser headed (visible) instead of headless.",
        "pattern": "Only run tests whose names match the given substring (pytest -k).",
        "marker": "Only run tests carrying the given pytest mark (pytest -m), e.g. behavioral or 'not behavioral'.",
        # (this task runs on the HOST by design; see the docstring.)
    }
)
def playwright(
    context, app=None, url=None, username=None, password=None, token=None, headed=False, pattern=None, marker=None
):
    """Run the Playwright test suite against a running Nautobot instance.

    Unlike the other test tasks, playwright does not run inside the Docker development
    container. pytest runs directly on the host because the browsers are installed
    there and the suite only needs HTTP reachability to the instance under test.
    Runs pytest with plugin auto-loading disabled, only the explicitly named plugins
    load. Requires the playwright dependency group and a browser.
    `poetry install --with playwright && poetry run playwright install chromium`
    CI adds `--with-deps` to the browser install for the runner's OS packages,
    not needed on a developer machine.
    """
    # This task runs pytest on the host rather than in a container, so it needs the
    # Poetry environment. `poetry run` works whether or not a Poetry shell is active.
    if shutil.which("poetry"):
        runner = "poetry run pytest"
    else:
        raise Exit(
            "Could not find pytest or poetry. The Playwright suite needs its optional dependency group:\n"
            "  poetry install --with playwright && poetry run playwright install chromium"
        )
    # Traces and screenshots are captured only when a test fails (written under
    # test-results/). CI uploads the directory as a build artifact on failure.
    command = f"{runner} -p playwright -p base_url --tracing=retain-on-failure --screenshot=only-on-failure"
    if app:
        command += f" nautobot/{app}/tests/integration"
    if headed:
        command += " --headed"
    if pattern:
        command += f" -k {shlex.quote(pattern)}"
    if marker:
        command += f" -m {shlex.quote(marker)}"
    env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    if url:
        env["NAUTOBOT_PLAYWRIGHT_URL"] = url
    if username:
        env["NAUTOBOT_PLAYWRIGHT_USERNAME"] = username
    if password:
        env["NAUTOBOT_PLAYWRIGHT_PASSWORD"] = password
    if token:
        env["NAUTOBOT_PLAYWRIGHT_API_TOKEN"] = token
    print_command(command, env=env)
    context.run(command, env=env, pty=True)


@task(
    help={
        "append_coverage": "Append coverage data to .coverage, otherwise it starts clean each time.",
        "buffer": "Discard output from passing tests.",
        "pdb": "Drop into the Python debugger on test failure. Should be used with `--no-buffer` to see output.",
        "cache_test_fixtures": "Save test database to a json fixture file to re-use on subsequent tests.",
        "color": "Colorize test output.",
        "config_file": "Specify an alternative nautobot_config.py file to use for tests",
        "coverage": "Enable test code-coverage reporting. Off by default due to performance impact.",
        "exclude_tag": "Do not run tests with the specified tag (e.g. 'unit', 'integration', 'migration_test'). Can be used multiple times.",
        "failfast": "Fail as soon as a single test fails don't run the entire test suite.",
        "keepdb": "Save test database after test run for faster re-testing in combination with `--reusedb`.",
        "label": "Specify a directory or module to test instead of running all Nautobot tests.",
        "no_input": "Suppress interactive prompts (e.g. confirmation when `--no-reusedb` would destroy an existing test database).",
        "parallel": "Run tests in parallel; auto-detects the number of workers if not specified with `--parallel-workers`.",
        "parallel_workers": "Specify the number of workers to use when running tests in parallel.",
        "pattern": "Only run tests which match the given substring. Can be used multiple times.",
        "reusedb": "Reuse previously saved test database for faster re-testing in combination with `--keepdb`.",
        "skip_docs_build": "Skip (re)build of documentation before running the test.",
        "tag": "Run only tests with the specified tag (e.g. 'unit', 'integration', 'migration_test'). Can be used multiple times.",
        "verbose": "Enable verbose test output.",
    },
    iterable=["tag", "exclude_tag", "pattern"],
)
def tests(
    context,
    append_coverage=False,
    buffer=True,
    pdb=False,
    cache_test_fixtures=True,
    color=True,
    config_file="nautobot/core/tests/nautobot_config.py",
    coverage=False,
    exclude_tag=None,
    failfast=False,
    keepdb=True,
    label="nautobot",
    no_input=False,
    parallel=True,
    parallel_workers=None,
    pattern=None,
    reusedb=True,
    skip_docs_build=False,
    tag=None,
    verbose=False,
):
    """Run Nautobot automated tests."""
    if not skip_docs_build:
        # First build the docs so they are available.
        build_and_check_docs(context)

    if tag and "integration" in tag and not is_truthy(context.nautobot.local):
        # Integration tests require selenium to be up and running!
        start(context, service=["selenium"])

    if tag and "migration_test" in tag:
        # Migration tests hit the database pretty hard, so running them in parallel tends to not work out
        parallel = False

    if coverage and not append_coverage:
        run_command(context, "coverage erase")

    if parallel_workers:
        parallel_workers = int(parallel_workers)

    command_env = {}
    if coverage:
        append_arg = " --append" if append_coverage and not parallel else ""
        parallel_arg = " --parallel-mode" if parallel else ""
        command = f"coverage run{append_arg}{parallel_arg} --module nautobot.core.cli"
    else:
        command = "nautobot-server"
    command += f" --config={config_file} test {label}"
    # booleans
    if context.nautobot.get("cache_test_fixtures", cache_test_fixtures):
        command += " --cache-test-fixtures"
    if not color:
        command_env["DJANGO_COLORS"] = "nocolor"
        command_env["NO_COLOR"] = "1"
    if keepdb:
        command += " --keepdb"
    if not reusedb:
        command += " --no-reusedb"
    if no_input:
        command += " --no-input"
    if failfast:
        command += " --failfast"
    if buffer:
        command += " --buffer"
    if verbose:
        command += " --verbosity 2"
    if pdb:
        command += " --pdb"
    if parallel:
        command += " --parallel"
        if parallel_workers:
            command += f"={parallel_workers}"
    # lists
    if tag:
        for individual_tag in tag:
            command += f" --tag {individual_tag}"
    if exclude_tag:
        for individual_exclude_tag in exclude_tag:
            command += f" --exclude-tag {individual_exclude_tag}"
    for item in pattern or []:
        command += f" -k='{item}'"

    run_command(context, command, command_env=command_env)

    if coverage:
        run_command(context, "coverage combine")
        run_command(context, "coverage report --skip-covered")
        run_command(context, "coverage lcov -o lcov.info")


@task(
    help={
        "dataset": "File (.sql.tar.gz) to start from that will untar to 'nautobot.sql'",
        "db_engine": "mysql or postgres",
        "db_name": "Temporary database to create, test, and destroy",
    },
)
def migration_test(context, dataset, db_engine="postgres", db_name="nautobot_migration_test"):
    """Test database migration from a given dataset to latest Nautobot schema."""
    if is_truthy(context.nautobot.local):
        run_command(context, command=f"tar zxvf {dataset}")
    else:
        # DB must be running, else will fail with errors like:
        # dropdb: error: could not connect to database template1: could not connect to server: No such file or directory
        start(context, service=["db"])
        source_file = os.path.basename(dataset)
        docker_compose(context, f"cp '{dataset}' db:/tmp/{source_file}")
        run_command(context, command=f"tar zxvf /tmp/{source_file}", service="db")

    if db_engine == "postgres":
        common_args = "-U $NAUTOBOT_DB_USER --no-password -h localhost"
        run_command(context, command=f"sh -c 'dropdb --if-exists {common_args} {db_name}'", service="db")
        run_command(context, command=f"sh -c 'createdb {common_args} {db_name}'", service="db")
        run_command(context, command=f"sh -c 'psql {common_args} -d {db_name} -f nautobot.sql'", service="db")
    else:
        # "weird historical idiosyncrasy in MySQL where 'localhost' means a UNIX socket, and '127.0.0.1' means TCP/IP"
        base_command = "mysql --user=$NAUTOBOT_DB_USER --password=$NAUTOBOT_DB_PASSWORD --host 127.0.0.1"
        run_command(context, command=f"sh -c '{base_command} -e \"DROP DATABASE IF EXISTS {db_name};\"'", service="db")
        run_command(context, command=f"sh -c '{base_command} -e \"CREATE DATABASE {db_name};\"'", service="db")
        run_command(context, command=f"sh -c '{base_command} {db_name} < nautobot.sql'", service="db")

    if is_truthy(context.nautobot.local):
        run_command(context, command="nautobot-server migrate", env={"NAUTOBOT_DB_NAME": db_name})
    else:
        # We MUST use "docker-compose run ..." here as "docker-compose exec" doesn't support an `--env` flag.
        docker_compose(
            context,
            command=f"run --rm --env NAUTOBOT_DB_NAME={db_name} --entrypoint 'nautobot-server migrate' nautobot",
        )


@task(
    help={"fix": "Automatically apply formatting and linting recommendations where supported. May not fix all issues."}
)
def lint(context, fix=False):
    """Run all linters."""
    linters = (
        partial(hadolint, context),
        partial(markdownlint, context, fix=fix),
        partial(yamllint, context),
        partial(ruff, context, fix=fix),
        partial(pylint, context),
        partial(eslint, context, fix=fix),
        partial(prettier, context, fix=fix),
        partial(djhtml, context, fix=fix),
        partial(djlint, context),
        partial(check_migrations, context),
        partial(check_schema, context),
        partial(build_and_check_docs, context),
    )

    exception_group = []

    # Run each linter even if preceeding linter has failure
    for linter in linters:
        try:
            linter()
        except Exception as exception:
            exception_group.append((linter.func.__name__, exception))

    if len(exception_group) > 0:
        exception_messages = [
            f"----- {linter_name} -----\n" + str(exception) for linter_name, exception in exception_group
        ]
        output_string = "\n".join(exception_messages)
        print("-" * 80)
        print("Lint Errors Detected")
        print("-" * 80)
        raise Exit(output_string)


@task(help={"version": "The version number or the rule to update the version."})
def version(context, version=None):  # pylint: disable=redefined-outer-name
    """
    Show the version of Nautobot Python package or bump it when a valid bump rule is provided.

    The version number or rules are those supported by `poetry version`.
    """
    if version is None:
        version = ""

    run_command(context, f"poetry version --short {version}")
