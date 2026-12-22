"""Build the deployment configuration from Django settings and the .env file."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import shlex
import sys
from typing import Optional

from django.conf import settings

from ..environment import (
    env_bool,
    env_int,
    env_value,
    load_environment,
    optional_env_value,
)
from .core import DeploymentConfig, FileLock, GitHubDeploymentService


logger = logging.getLogger("inja_release.deployment")

DEFAULT_DATA_DIR = "inja_release_data"
# The default data folder under the package's former name.
OLD_DATA_DIR = "inja_update_data"


def base_dir() -> Path:
    return Path(getattr(settings, "BASE_DIR", Path.cwd())).expanduser()


def webhook_secret() -> str:
    load_environment(base_dir())
    return env_value("GITHUB_WEBHOOK_SECRET", "")


def _env_float(name: str, default: float) -> float:
    value = env_value(name, "")
    if not value:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _env_choice(name: str, default: str) -> str:
    return env_value(name, default).lower()


def _env_list(name: str) -> tuple:
    value = env_value(name, "")
    return tuple(item.strip() for item in value.split(",") if item.strip())


def project_dir() -> Path:
    root = base_dir()
    load_environment(root)
    directory = Path(env_value("INJA_RELEASE_PROJECT_DIR", ".")).expanduser()
    if not directory.is_absolute():
        directory = root / directory
    return directory.resolve()


def _restart_method() -> str:
    method = env_value("INJA_RELEASE_RESTART_METHOD", "")
    if method:
        return method.lower()
    # An empty INJA_RELEASE_RESTART_FILE used to mean "do not restart".
    if "INJA_RELEASE_RESTART_FILE" in os.environ and not os.environ[
        "INJA_RELEASE_RESTART_FILE"
    ].strip():
        return "none"
    return "file"


def deployment_config() -> DeploymentConfig:
    """Read every INJA_RELEASE_* setting. Raises ValueError for a bad value."""

    root = project_dir()
    databases = getattr(settings, "DATABASES", {}) or {}
    config = DeploymentConfig(
        project_dir=root,
        webhook_secret=webhook_secret(),
        branch=env_value("INJA_RELEASE_BRANCH", "main"),
        remote=env_value("INJA_RELEASE_REMOTE", "origin"),
        python_executable=env_value("INJA_RELEASE_PYTHON_EXECUTABLE", sys.executable),
        manage_py=env_value("INJA_RELEASE_MANAGE_PY", "manage.py"),
        requirements_file=optional_env_value(
            "INJA_RELEASE_REQUIREMENTS_FILE", "requirements.txt"
        ),
        packages_directory=optional_env_value(
            "INJA_RELEASE_PACKAGES_DIRECTORY", "packages"
        ),
        run_migrations=env_bool("INJA_RELEASE_RUN_MIGRATIONS", True),
        collect_static=env_bool("INJA_RELEASE_COLLECT_STATIC", True),
        extra_manage_commands=_env_list("INJA_RELEASE_EXTRA_MANAGE_COMMANDS"),
        restart_method=_restart_method(),
        restart_file=env_value("INJA_RELEASE_RESTART_FILE", "tmp/restart.txt"),
        restart_command=tuple(shlex.split(env_value("INJA_RELEASE_RESTART_COMMAND", ""))),
        runner=_env_choice("INJA_RELEASE_RUNNER", "thread"),
        data_dir=_data_dir(root),
        log_keep=env_int("INJA_RELEASE_LOG_KEEP", 50),
        command_timeout=env_int("INJA_RELEASE_COMMAND_TIMEOUT", 600),
        health_check_url=optional_env_value("INJA_RELEASE_HEALTH_CHECK_URL", None),
        health_check_timeout=env_int("INJA_RELEASE_HEALTH_CHECK_TIMEOUT", 30),
        health_check_attempts=env_int("INJA_RELEASE_HEALTH_CHECK_ATTEMPTS", 5),
        health_check_interval=_env_float("INJA_RELEASE_HEALTH_CHECK_INTERVAL", 1.0),
        auto_rollback=_env_choice("INJA_RELEASE_AUTO_ROLLBACK", "safe"),
        db_backup=env_bool("INJA_RELEASE_DB_BACKUP", True),
        db_backup_keep=env_int("INJA_RELEASE_DB_BACKUP_KEEP", 5),
        database=databases.get("default"),
    )
    check_served_folders(Path(config.data_dir))
    return config


def check_served_folders(data_dir: Path) -> None:
    """Refuse a data folder inside or above a folder the web server serves.

    nginx serves these folders directly, where .htaccess has no effect, and
    collectstatic copies STATICFILES_DIRS into STATIC_ROOT.
    """

    served = [
        ("STATIC_ROOT", getattr(settings, "STATIC_ROOT", None)),
        ("MEDIA_ROOT", getattr(settings, "MEDIA_ROOT", None)),
    ]
    for entry in getattr(settings, "STATICFILES_DIRS", None) or ():
        # An entry is a path or a (prefix, path) pair.
        path = entry[1] if isinstance(entry, (list, tuple)) else entry
        served.append(("STATICFILES_DIRS", path))
    for name, path in served:
        if not path:
            continue
        folder = Path(path).expanduser().resolve()
        if data_dir == folder or folder in data_dir.parents or data_dir in folder.parents:
            raise ValueError(
                "INJA_RELEASE_DATA_DIR must not be inside or above a folder the "
                f"web server serves ({name}): {data_dir}"
            )


def _data_dir(root: Path) -> str:
    """The data folder; renames the default folder of the former name once.

    It is moved only while no process holds its locks, and before any state
    is read, so a deployment that the upgrade interrupted is finished in the
    new folder. While a lock is held, the old folder is used as it is.
    """

    value = env_value("INJA_RELEASE_DATA_DIR", DEFAULT_DATA_DIR)
    old, new = root / OLD_DATA_DIR, root / DEFAULT_DATA_DIR
    if value != DEFAULT_DATA_DIR or not old.is_dir() or new.exists():
        return value
    locks = [FileLock(old / "state" / name) for name in ("deploy.lock", "state.lock")]
    held = []
    try:
        for lock in locks:
            if not lock.acquire(blocking=False):
                return OLD_DATA_DIR
            held.append(lock)
        try:
            os.rename(old, new)
        except OSError:
            # Another process may have moved it first.
            if not new.exists():
                raise
        else:
            logger.info("inja_release: moved %s to %s", old, new)
    finally:
        for lock in held:
            lock.release()
    return value


def deployment_service() -> GitHubDeploymentService:
    return GitHubDeploymentService(deployment_config())


def _is_management_command(argv: Optional[list] = None) -> bool:
    """Whether this process is a manage.py command other than runserver."""

    argv = sys.argv if argv is None else argv
    if not argv:
        return False
    program = Path(argv[0]).name
    if program not in {"manage.py", "django-admin", "django-admin.py", "__main__.py"}:
        return False
    return len(argv) < 2 or argv[1] != "runserver"


def resume_in_background() -> None:
    """Finish an interrupted deployment when a web process starts.

    With the thread runner, the restart at the end of a deployment may kill
    the process running it. The first process that starts afterwards calls
    this from ``AppConfig.ready()`` and completes the health check and the
    final result. With the external runner the worker does this instead.

    Never raises: a configuration problem must not stop the site.
    """

    if _is_management_command():
        return
    try:
        if not webhook_secret():
            return
        if _env_choice("INJA_RELEASE_RUNNER", "thread") != "thread":
            return
        service = deployment_service()
        if service.has_pending_work():
            # The previous process may still be finishing its health check.
            service.kick(wait_for_lock=service.config.restart_wait)
    except Exception:
        logger.warning("inja_release: could not check for interrupted deployments", exc_info=True)
