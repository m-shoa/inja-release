"""GitHub webhook validation, deployment queue and deployment pipeline.

This module is plain Python. The Django integration (reading settings, views
and management commands) lives in ``django_config.py``, ``django_views.py``
and ``management/commands``.

A deployment runs these steps in a fixed order:

1. fetch the branch and fast-forward to the exact commit
2. install dependencies if their files changed
3. back up the database if migrations are pending
4. ``migrate``
5. ``collectstatic``
6. extra ``manage.py`` commands
7. restart the application
8. health check, then a safe automatic rollback if it fails

State, logs and backups are kept in one data folder (``inja_release_data/``
by default), so a restart that kills the process loses nothing.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
import logging
import errno
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .backup import BackupError, backup_database, prune_backups
from .redaction import Redactor


logger = logging.getLogger("inja_release.deployment")

RUNNERS = ("thread", "external")
RESTART_METHODS = ("file", "command", "none")
AUTO_ROLLBACK_MODES = ("safe", "off")
STATUS_TOKEN_HEADER = "X-Inja-Release-Token"

ACTIVE_STATES = frozenset({"queued", "running", "restarting"})
FINAL_STATES = frozenset(
    {"succeeded", "unchanged", "superseded", "rolled_back", "failed"}
)
# A failed delivery runs again when GitHub redelivers it; these never do.
_NOT_RETRIED = frozenset({"succeeded", "unchanged", "superseded", "rolled_back"})
_MAX_RESUME_ATTEMPTS = 3
_MAX_WEBHOOK_BODY_SIZE = 1024 * 1024
_SAFE_GIT_REF = re.compile(r"^[A-Za-z0-9._/-]+$")
_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_DELIVERY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MANAGE_COMMAND = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_HTACCESS = """\
# Created by inja_release: this folder holds deployment state, logs and
# database backups and must never be served.
<IfModule mod_authz_core.c>
    Require all denied
</IfModule>
<IfModule !mod_authz_core.c>
    Order allow,deny
    Deny from all
</IfModule>
"""


class DeploymentError(Exception):
    """Raised when a configured deployment step fails."""


class WebhookAuthenticationError(Exception):
    """Raised when a webhook does not have a valid signature."""


class WebhookPayloadError(Exception):
    """Raised when a signed webhook has an invalid payload."""


class WebhookIgnored(Exception):
    """Raised when a valid webhook is not a push to the configured branch."""


@dataclass(frozen=True)
class DeploymentConfig:
    """Deployment configuration, independent of any web framework."""

    project_dir: Union[str, Path]
    webhook_secret: str = field(repr=False)
    branch: str = "main"
    remote: str = "origin"
    python_executable: str = sys.executable
    manage_py: str = "manage.py"
    requirements_file: Optional[str] = "requirements.txt"
    packages_directory: Optional[str] = "packages"
    run_migrations: bool = True
    collect_static: bool = True
    extra_manage_commands: Tuple[str, ...] = ()
    restart_method: str = "file"
    restart_file: Optional[str] = "tmp/restart.txt"
    restart_command: Tuple[str, ...] = ()
    runner: str = "thread"
    data_dir: Union[str, Path] = "inja_release_data"
    log_keep: int = 50
    command_timeout: int = 600
    health_check_url: Optional[str] = None
    health_check_timeout: int = 30
    health_check_attempts: int = 5
    health_check_interval: float = 1.0
    auto_rollback: str = "safe"
    db_backup: bool = True
    db_backup_keep: int = 5
    # Django's DATABASES["default"]; kept out of repr because of the password.
    database: Optional[Mapping[str, Any]] = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        project_dir = Path(self.project_dir).expanduser().resolve()
        if not project_dir.is_dir():
            raise ValueError("project_dir must be an existing directory")
        object.__setattr__(self, "project_dir", project_dir)

        if not self.webhook_secret:
            raise ValueError("webhook_secret must not be empty")
        if not _SAFE_GIT_REF.fullmatch(self.branch) or self.branch.startswith("-"):
            raise ValueError("branch contains unsupported characters")
        if (
            not self.remote
            or self.remote.startswith("-")
            or any(character.isspace() for character in self.remote)
        ):
            raise ValueError("remote must be a non-empty remote name or URL")
        if not self.manage_py:
            raise ValueError("manage_py must not be empty")
        for field_name in (
            "manage_py",
            "requirements_file",
            "packages_directory",
            "restart_file",
        ):
            value = getattr(self, field_name)
            if value is None:
                continue
            configured_path = Path(value)
            if configured_path.is_absolute() or ".." in configured_path.parts:
                raise ValueError(f"{field_name} must stay inside project_dir")

        commands = tuple(self.extra_manage_commands or ())
        for command in commands:
            if not _MANAGE_COMMAND.fullmatch(command):
                raise ValueError(
                    "extra_manage_commands may only contain manage.py command "
                    f"names, not {command!r}"
                )
        object.__setattr__(self, "extra_manage_commands", commands)

        if self.restart_method not in RESTART_METHODS:
            raise ValueError(
                f"restart_method must be one of: {', '.join(RESTART_METHODS)}"
            )
        object.__setattr__(self, "restart_command", tuple(self.restart_command or ()))
        if self.restart_method == "file" and not self.restart_file:
            raise ValueError("restart_method 'file' needs a restart file")
        if self.restart_method == "command" and not self.restart_command:
            raise ValueError("restart_method 'command' needs a restart command")
        if self.runner not in RUNNERS:
            raise ValueError(f"runner must be one of: {', '.join(RUNNERS)}")
        if self.auto_rollback not in AUTO_ROLLBACK_MODES:
            raise ValueError(
                f"auto_rollback must be one of: {', '.join(AUTO_ROLLBACK_MODES)}"
            )

        data_dir = Path(self.data_dir).expanduser()
        if not data_dir.is_absolute():
            if ".." in data_dir.parts or not data_dir.parts:
                raise ValueError("a relative data_dir must stay inside project_dir")
            data_dir = project_dir / data_dir
        data_dir = data_dir.resolve()
        check_data_dir_path(data_dir, project_dir)
        object.__setattr__(self, "data_dir", data_dir)

        for name in ("command_timeout", "health_check_timeout", "health_check_attempts"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.health_check_interval < 0:
            raise ValueError("health_check_interval must not be negative")
        if self.log_keep < 1:
            raise ValueError("log_keep must be at least 1")
        if self.db_backup_keep < 1:
            raise ValueError("db_backup_keep must be at least 1")

        health_check_url = self.health_check_url
        if health_check_url is not None:
            health_check_url = str(health_check_url).strip()
        if not health_check_url:
            object.__setattr__(self, "health_check_url", None)
        else:
            parsed = urllib.parse.urlparse(health_check_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("health_check_url must be an http(s) URL")
            object.__setattr__(self, "health_check_url", health_check_url)

    @property
    def restart_wait(self) -> float:
        """Longest time one health check may take, plus a margin."""

        per_attempt = self.health_check_timeout + self.health_check_interval
        return self.health_check_attempts * per_attempt + 30


@dataclass(frozen=True)
class DeploymentStatus:
    """Everything recorded about one deployment, saved as one JSON file."""

    delivery_id: str
    state: str
    source: str = "webhook"
    pusher: Optional[str] = None
    force: bool = False
    target_revision: Optional[str] = None
    previous_revision: Optional[str] = None
    deployed_revision: Optional[str] = None
    changed_files: Tuple[str, ...] = ()
    dependencies_installed: bool = False
    backup_file: Optional[str] = None
    migrations_started: bool = False
    migrations_applied: Tuple[str, ...] = ()
    static_collected: bool = False
    rolled_back_to: Optional[str] = None
    resume_attempts: int = 0
    log_file: Optional[str] = None
    error: Optional[str] = None
    queued_at: Optional[str] = None
    started_at: Optional[str] = None
    restart_requested_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: Optional[str] = None

    @property
    def is_final(self) -> bool:
        return self.state in FINAL_STATES

    def as_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["changed_files"] = list(self.changed_files)
        data["migrations_applied"] = list(self.migrations_applied)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], fallback_id: str) -> "DeploymentStatus":
        known = {item.name for item in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        values["delivery_id"] = str(values.get("delivery_id") or fallback_id)
        values["state"] = str(values.get("state") or "failed")
        for name in ("changed_files", "migrations_applied"):
            items = values.get(name) or []
            values[name] = (
                tuple(str(item) for item in items) if isinstance(items, list) else ()
            )
        values["resume_attempts"] = int(values.get("resume_attempts") or 0)
        return cls(**values)


def webhook_response_status(state: str) -> int:
    """HTTP status for a webhook delivery after it has been validated."""

    if state in ACTIVE_STATES:
        return 202
    if state in {"failed", "rolled_back"}:
        return 500
    return 200


def status_token_is_valid(provided: Optional[str], secret: str) -> bool:
    """Return whether a status request presented the configured secret."""

    if not provided or not secret:
        return False
    try:
        return hmac.compare_digest(provided, secret)
    except (TypeError, ValueError):
        return False


def _header(headers: Mapping[str, str], name: str) -> Optional[str]:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def normalize_commit_id(value: object) -> str:
    """Return a lower-case full commit SHA or raise WebhookPayloadError."""

    if not isinstance(value, str):
        raise WebhookPayloadError("Webhook payload is missing a commit id")
    commit_id = value.strip().lower()
    if not _COMMIT_SHA.fullmatch(commit_id):
        raise WebhookPayloadError("Webhook payload is missing a commit id")
    if set(commit_id) == {"0"}:
        raise WebhookIgnored("Branch deletion is not a deployment")
    return commit_id


def validate_github_push(
    headers: Mapping[str, str],
    body: bytes,
    webhook_secret: str,
    branch: str,
) -> Dict[str, Any]:
    """Authenticate and validate a push webhook for the configured branch."""

    if not webhook_secret:
        raise WebhookAuthenticationError("Webhook secret is not configured")
    if len(body) > _MAX_WEBHOOK_BODY_SIZE:
        raise WebhookPayloadError("Webhook payload is too large")

    signature = _header(headers, "X-Hub-Signature-256")
    if not signature:
        raise WebhookAuthenticationError("Missing webhook signature")

    expected = "sha256=" + hmac.new(
        webhook_secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise WebhookAuthenticationError("Invalid webhook signature")

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebhookPayloadError("Invalid webhook JSON") from exc

    if not isinstance(payload, dict):
        raise WebhookPayloadError("Webhook payload must be a JSON object")

    event = _header(headers, "X-GitHub-Event")
    if event != "push":
        raise WebhookIgnored("Webhook event is not a push")

    if payload.get("ref") != f"refs/heads/{branch}":
        raise WebhookIgnored("Push is not for the configured branch")
    if payload.get("deleted") is True:
        raise WebhookIgnored("Branch deletion is not a deployment")

    return payload


def _pusher_name(payload: Mapping[str, Any]) -> Optional[str]:
    pusher = payload.get("pusher")
    if isinstance(pusher, dict) and isinstance(pusher.get("name"), str):
        return pusher["name"][:100]
    sender = payload.get("sender")
    if isinstance(sender, dict) and isinstance(sender.get("login"), str):
        return sender["login"][:100]
    return None


class FileLock:
    """Exclusive lock backed by an open file, shared across processes.

    The operating system releases it when the process dies, so a restart that
    kills a deployment never leaves a stale lock behind.
    """

    def __init__(self, path: Path, prepare: Optional[Callable[[], None]] = None):
        self.path = path
        # Creates the lock's folder; by default a plain mkdir.
        self.prepare = prepare
        self._local = threading.local()

    def acquire(self, blocking: bool = True) -> bool:
        if getattr(self._local, "file", None) is not None:
            raise DeploymentError("Deployment lock is already held by this thread")
        if self.prepare is not None:
            self.prepare()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = fcntl.LOCK_EX
        if not blocking:
            flags |= fcntl.LOCK_NB
        handle = self.path.open("a+")
        try:
            fcntl.flock(handle.fileno(), flags)
        except OSError:
            handle.close()
            return False
        self._local.file = handle
        return True

    def release(self) -> None:
        handle = getattr(self._local, "file", None)
        if handle is None:
            return
        self._local.file = None
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def is_data_dir(path: Path) -> bool:
    """Whether the folder was made by prepare_data_dir."""

    guard = path / ".gitignore"
    try:
        return guard.read_text(encoding="utf-8").strip() == "*" and (path / "state").is_dir()
    except OSError:
        return False


def check_data_dir_path(data_dir: Path, project_dir: Path) -> None:
    """Refuse a data folder that would break the project. Both paths are resolved.

    Raises ValueError when the folder is the project folder or one of its
    parents, an existing folder that holds other files, or inside .git.
    """

    if data_dir == project_dir or data_dir in project_dir.parents:
        raise ValueError(
            "INJA_RELEASE_DATA_DIR must be its own folder, not the project "
            f"folder or one of its parents: {data_dir}"
        )
    git_dir = project_dir / ".git"
    if data_dir == git_dir or git_dir in data_dir.parents:
        raise ValueError(f"INJA_RELEASE_DATA_DIR must not be inside the .git folder: {data_dir}")
    if data_dir.is_dir() and any(data_dir.iterdir()) and not is_data_dir(data_dir):
        raise ValueError(
            f"INJA_RELEASE_DATA_DIR points to a folder that already holds other files: {data_dir}"
        )


def prepare_data_dir(data_dir: Path) -> None:
    """Create the data folder with private permissions and its guard files.

    The folder carries its own .gitignore, so the project's .gitignore is
    never edited on the server, and an .htaccess that denies web access.
    """

    data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    guards = {".gitignore": "*\n", ".htaccess": _HTACCESS}
    for name, content in guards.items():
        path = data_dir / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")
    for name in ("state", "state/deliveries", "logs", "backups"):
        directory = data_dir / name
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)


class GitHubDeploymentService:
    """Queue GitHub push deliveries and run the deployment pipeline."""

    def __init__(self, config: DeploymentConfig):
        self.config = config
        self.data_dir = Path(config.data_dir)
        # The folder is created before the first lock, so a process that only
        # looks for work (such as a development server) creates nothing.
        self._data_dir_ready = False
        self.state_dir = self.data_dir / "state"
        self.logs_dir = self.data_dir / "logs"
        self.backups_dir = self.data_dir / "backups"
        self._deliveries_dir = self.state_dir / "deliveries"
        self._queue_path = self.state_dir / "queue.json"
        self._blocked_path = self.state_dir / "rolled_back_commits.json"
        self._deploy_lock = FileLock(self.state_dir / "deploy.lock", self._prepare_data_dir)
        self._state_lock = FileLock(self.state_dir / "state.lock", self._prepare_data_dir)
        database = config.database or {}
        self.redact = Redactor([config.webhook_secret, database.get("PASSWORD")])
        self._local = threading.local()

    # ----------------------------------------------------------------- queue

    def handle_webhook(
        self, headers: Mapping[str, str], body: bytes
    ) -> DeploymentStatus:
        """Validate a delivery, queue it, and return without waiting for it."""

        payload = validate_github_push(
            headers,
            body,
            self.config.webhook_secret,
            self.config.branch,
        )
        delivery_id = _header(headers, "X-GitHub-Delivery")
        if not delivery_id or not _DELIVERY_ID.fullmatch(delivery_id):
            raise WebhookPayloadError("Missing or invalid webhook delivery id")
        target_revision = normalize_commit_id(payload.get("after"))
        return self.enqueue(
            delivery_id, target_revision, pusher=_pusher_name(payload)
        )

    def enqueue(
        self,
        delivery_id: str,
        target_revision: Optional[str],
        *,
        source: str = "webhook",
        pusher: Optional[str] = None,
        force: bool = False,
    ) -> DeploymentStatus:
        """Queue one delivery unless it already finished or is in progress.

        With the thread runner the deployment starts right away in a
        background thread; with the external runner it waits for
        ``manage.py inja_release_worker``.
        """

        if not _DELIVERY_ID.fullmatch(delivery_id):
            raise WebhookPayloadError("Missing or invalid webhook delivery id")
        if target_revision is not None:
            target_revision = normalize_commit_id(target_revision)
        with self._state_guard():
            current = self._read_status_unlocked(delivery_id)
            if current and (
                current.state in _NOT_RETRIED or current.state in ACTIVE_STATES
            ):
                status = current
                queued = False
            else:
                # Retrying a failure that left the new code checked out: keep
                # the old starting point so the remaining steps run again.
                baseline = None
                if (
                    current
                    and current.deployed_revision
                    and current.previous_revision
                    and current.deployed_revision != current.previous_revision
                    and not current.rolled_back_to
                ):
                    baseline = current.previous_revision
                now = _timestamp()
                status = DeploymentStatus(
                    delivery_id=delivery_id,
                    state="queued",
                    source=source,
                    pusher=pusher,
                    force=force,
                    target_revision=target_revision,
                    previous_revision=baseline,
                    queued_at=now,
                    updated_at=now,
                )
                self._write_status_unlocked(status)
                self._enqueue_unlocked(delivery_id)
                queued = True
        if queued:
            logger.info(
                "inja_release: queued delivery %s for commit %s (pusher: %s)",
                delivery_id,
                target_revision or "latest",
                pusher or "unknown",
            )
        if self.config.runner == "thread" and (queued or status.state in ACTIVE_STATES):
            self.kick()
        return status

    def deployment_status(self, delivery_id: str) -> Optional[DeploymentStatus]:
        if not _DELIVERY_ID.fullmatch(delivery_id):
            return None
        with self._state_guard():
            return self._read_status_unlocked(delivery_id)

    def recent_statuses(self, limit: int = 10) -> List[DeploymentStatus]:
        """Return the most recent deliveries, newest first."""

        with self._state_guard():
            statuses = self._all_statuses_unlocked()
        statuses.sort(key=_sort_key, reverse=True)
        return statuses[:limit]

    def _prepare_data_dir(self) -> None:
        if not self._data_dir_ready:
            prepare_data_dir(self.data_dir)
            self._data_dir_ready = True

    def has_pending_work(self) -> bool:
        if not self.data_dir.exists():
            return False
        with self._state_guard():
            return _pending_work_unlocked(self.state_dir)

    def wait_until_idle(self, timeout: float = 30) -> bool:
        """Wait until the queue is empty and no deployment holds the lock."""

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.has_pending_work() and not self._deploy_lock_is_held():
                return True
            time.sleep(0.02)
        return False

    # ---------------------------------------------------------------- runners

    def kick(self, wait_for_lock: float = 0.0) -> None:
        """Process the queue in a background thread (the thread runner)."""

        threading.Thread(
            target=self._thread_main,
            args=(wait_for_lock,),
            name="inja-release-apply",
            daemon=True,
        ).start()

    def _thread_main(self, wait_for_lock: float) -> None:
        try:
            if self.run_pending(wait_for_lock=wait_for_lock) and self._queue_nonempty():
                # A delivery queued while this thread was finishing found the
                # lock taken; pick it up now.
                self.kick()
        except Exception:
            logger.exception("inja_release: background deployment failed")

    def run_pending(self, wait_for_lock: float = 0.0) -> bool:
        """Finish interrupted deployments, then run every queued delivery.

        Returns False without doing anything when another process holds the
        deployment lock. Used by the thread runner and by
        ``manage.py inja_release_worker``.
        """

        if not self._acquire_deploy_lock(wait_for_lock):
            return False
        try:
            self._recover_interrupted()
            while True:
                status = self._pop_next()
                if status is None:
                    break
                self._execute(status)
        finally:
            self._deploy_lock.release()
        return True

    def deploy(
        self,
        target_revision: Optional[str] = None,
        *,
        force: bool = False,
        pusher: Optional[str] = None,
    ) -> DeploymentStatus:
        """Deploy now, in this process, and return the final status.

        Used by ``manage.py inja_release_apply``. Without a target the latest
        commit of the configured branch is deployed.
        """

        if target_revision is not None:
            target_revision = normalize_commit_id(target_revision)
        if not self._deploy_lock.acquire(blocking=False):
            raise DeploymentError("Another deployment is already running")
        try:
            self._recover_interrupted()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            now = _timestamp()
            status = DeploymentStatus(
                delivery_id=f"manual-{stamp}-{secrets.token_hex(3)}",
                state="running",
                source="command",
                pusher=pusher,
                force=force,
                target_revision=target_revision,
                queued_at=now,
                started_at=now,
                updated_at=now,
            )
            with self._state_guard():
                self._write_status_unlocked(status)
            return self._execute(status)
        finally:
            self._deploy_lock.release()

    def _acquire_deploy_lock(self, wait_for_lock: float) -> bool:
        deadline = time.monotonic() + max(wait_for_lock, 0)
        while True:
            if self._deploy_lock.acquire(blocking=False):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(1)

    # ---------------------------------------------------------------- recover

    def _recover_interrupted(self) -> None:
        """Pick up deployments whose process died. Requires the deploy lock.

        While this process holds the deploy lock no other deployment can be
        running, so a ``running`` or ``restarting`` record is an orphan: the
        process that owned it was killed, usually by the restart itself.
        """

        with self._state_guard():
            orphans = [
                status
                for status in self._all_statuses_unlocked()
                if status.state in {"running", "restarting"}
            ]
        for status in sorted(orphans, key=lambda item: item.started_at or ""):
            status = self._save(replace(status, resume_attempts=status.resume_attempts + 1))
            with self._deployment_log(status) as status:
                if status.resume_attempts > _MAX_RESUME_ATTEMPTS:
                    self._log("The deployment was interrupted too many times; giving up")
                    self._finish(
                        status,
                        "failed",
                        error="The deployment was interrupted too many times",
                    )
                elif status.state == "restarting":
                    self._log("Resuming after the application restart")
                    try:
                        self._verify_after_restart(status)
                    except DeploymentError as exc:
                        self._handle_failure(status, exc)
                else:
                    self._log("The deployment was interrupted; running it again")
                    with self._state_guard():
                        queue = self._read_queue_unlocked()
                        if status.delivery_id not in queue:
                            queue.insert(0, status.delivery_id)
                        self._write_queue_unlocked(queue)
                        self._write_status_unlocked(
                            replace(status, state="queued", updated_at=_timestamp())
                        )

    def _pop_next(self) -> Optional[DeploymentStatus]:
        with self._state_guard():
            while True:
                queue = self._read_queue_unlocked()
                if not queue:
                    return None
                delivery_id = queue.pop(0)
                self._write_queue_unlocked(queue)
                status = self._read_status_unlocked(delivery_id)
                if status is None or status.state != "queued":
                    continue
                running = replace(
                    status,
                    state="running",
                    started_at=status.started_at or _timestamp(),
                    updated_at=_timestamp(),
                )
                self._write_status_unlocked(running)
                return running

    # --------------------------------------------------------------- pipeline

    def _execute(self, status: DeploymentStatus) -> DeploymentStatus:
        with self._deployment_log(status) as status:
            logger.info(
                "inja_release: deployment %s started (commit %s, log %s)",
                status.delivery_id,
                status.target_revision or "latest",
                status.log_file,
            )
            try:
                status = self._pipeline(status)
            except DeploymentError as exc:
                status = self._handle_failure(self._reload(status), exc)
            except Exception as exc:
                logger.exception("inja_release: unexpected deployment error")
                status = self._handle_failure(
                    self._reload(status), DeploymentError(f"Unexpected error: {exc}")
                )
        self._prune()
        return status

    def _pipeline(self, status: DeploymentStatus) -> DeploymentStatus:
        config = self.config
        head = self._head()
        # A resumed or retried run keeps the revision it started from, so the
        # steps that depend on the changed files still run.
        status = self._save(
            replace(status, previous_revision=status.previous_revision or head)
        )
        previous = status.previous_revision
        self._log(f"Revision before this deployment: {previous}")

        # 1. Fetch and move to the exact commit.
        self._run(
            ["git", "fetch", "--", config.remote, config.branch],
            "Fetch the configured branch",
        )
        target = status.target_revision
        if target is None:
            fetched = self._run(
                ["git", "rev-parse", "FETCH_HEAD"], "Read the fetched revision"
            ).strip().lower()
            if not _COMMIT_SHA.fullmatch(fetched):
                raise DeploymentError(
                    "Could not read the fetched revision of the configured branch"
                )
            target = fetched
            status = self._save(replace(status, target_revision=target))
        self._run(
            ["git", "cat-file", "-e", f"{target}^{{commit}}"],
            "Verify the requested commit is available",
        )
        if not status.force and target in self._blocked_commits():
            raise DeploymentError(
                f"Commit {target[:12]} was rolled back automatically before. "
                "Push a fix, or deploy it on purpose with: "
                f"manage.py inja_release_apply --commit {target} --force"
            )

        if head == target and previous == target:
            self._log("The requested commit is already checked out")
            return self._finish(status, "unchanged", deployed_revision=target)
        if head != target:
            if self._is_ancestor(target, head):
                self._log("The checked out revision already contains the requested commit")
                return self._finish(status, "superseded", deployed_revision=head)
            self._run(
                ["git", "merge", "--ff-only", target], "Move to the requested commit"
            )
            if self._head() != target:
                raise DeploymentError(
                    "The checked out revision does not match the requested commit"
                )
        changed_output = self._run(
            ["git", "diff", "--name-only", previous, target], "List the changed files"
        )
        changed_files = tuple(
            line.strip() for line in changed_output.splitlines() if line.strip()
        )
        status = self._save(
            replace(status, deployed_revision=target, changed_files=changed_files)
        )

        # 2. Dependencies.
        if self._dependencies_changed(changed_files):
            self._install_dependencies()
            status = self._save(replace(status, dependencies_installed=True))
        else:
            self._log("Dependency files did not change; pip install is skipped")

        # 3. Backup and 4. migrate.
        if config.run_migrations:
            pending = self._pending_migrations()
            if pending:
                self._log(f"Pending migrations: {', '.join(pending)}")
                if config.db_backup:
                    status = self._backup(status)
                else:
                    self._log("Database backup is turned off (INJA_RELEASE_DB_BACKUP)")
                status = self._save(replace(status, migrations_started=True))
                self._manage(["migrate", "--noinput"], "Apply database migrations")
                status = self._save(replace(status, migrations_applied=tuple(pending)))
            else:
                self._log("No pending migrations; backup and migrate are skipped")

        # 5. Static files.
        if config.collect_static:
            self._manage(["collectstatic", "--noinput"], "Collect static files")
            status = self._save(replace(status, static_collected=True))

        # 6. Extra manage.py commands.
        for command in config.extra_manage_commands:
            self._manage([command], f"Run manage.py {command}")

        # 7. Restart. The state is saved first, so a restart that kills this
        # process does not lose it: the next process finishes the job.
        status = self._save(
            replace(status, state="restarting", restart_requested_at=_timestamp())
        )
        self._restart()

        # 8. Health check.
        return self._verify_after_restart(status)

    def _verify_after_restart(self, status: DeploymentStatus) -> DeploymentStatus:
        if not self.config.health_check_url:
            self._log("No health check URL is configured; the site is not checked")
            return self._finish(status, "succeeded")
        self._check_health()
        return self._finish(status, "succeeded")

    def _handle_failure(
        self, status: DeploymentStatus, exc: DeploymentError
    ) -> DeploymentStatus:
        error = self.redact(str(exc))
        self._log(f"Deployment failed: {error}")
        code_changed = bool(
            status.deployed_revision
            and status.previous_revision
            and status.deployed_revision != status.previous_revision
        )
        reason = self._rollback_refusal(status)
        if reason is None:
            try:
                return self._roll_back(status, error)
            except DeploymentError as rollback_exc:
                detail = self.redact(str(rollback_exc))
                self._log(f"Automatic rollback failed: {detail}")
                error += f". The automatic rollback also failed: {detail}"
        elif code_changed:
            self._log(f"No automatic rollback: {reason}")
            error += f". Not rolled back automatically: {reason}"
        return self._finish(status, "failed", error=error)

    def _rollback_refusal(self, status: DeploymentStatus) -> Optional[str]:
        """Return why a safe rollback is not possible, or None when it is."""

        if not (
            status.deployed_revision
            and status.previous_revision
            and status.deployed_revision != status.previous_revision
        ):
            return "the code was not changed"
        if self.config.auto_rollback != "safe":
            return "INJA_RELEASE_AUTO_ROLLBACK is off"
        if status.migrations_started:
            return (
                "database migrations ran, and the old code on a migrated database "
                "is not safe. Restore the backup and roll back by hand if needed"
            )
        return None

    def _roll_back(self, status: DeploymentStatus, error: str) -> DeploymentStatus:
        previous = status.previous_revision
        self._log(f"Rolling back automatically to {previous}")
        self._run(["git", "reset", "--keep", previous], "Restore the previous code")
        if status.dependencies_installed:
            self._install_dependencies()
        if status.static_collected:
            self._manage(["collectstatic", "--noinput"], "Collect static files again")
        self._block_commit(status.target_revision)
        # Saved before the restart, which may kill this process.
        status = self._finish(status, "rolled_back", error=error, rolled_back_to=previous)
        try:
            self._restart()
        except DeploymentError as exc:
            self._log(f"Restart after the rollback failed: {exc}")
            return self._save(
                replace(status, error=f"{error}. Restart after the rollback failed: {exc}")
            )
        if self.config.health_check_url:
            try:
                self._check_health()
            except DeploymentError:
                self._log("The site is still unhealthy after the rollback; check it by hand")
        return status

    def _finish(self, status: DeploymentStatus, state: str, **changes: Any) -> DeploymentStatus:
        status = self._save(replace(status, state=state, finished_at=_timestamp(), **changes))
        self._log(f"Result: {state}")
        log = logger.warning if state in {"failed", "rolled_back"} else logger.info
        log(
            "inja_release: deployment %s finished: %s (%s -> %s)%s",
            status.delivery_id,
            state,
            (status.previous_revision or "?")[:12],
            (status.deployed_revision or status.target_revision or "?")[:12],
            f": {status.error}" if status.error else "",
        )
        return status

    # ------------------------------------------------------------------ steps

    def _install_dependencies(self) -> None:
        requirements_file = self.config.requirements_file
        if not requirements_file:
            raise DeploymentError(
                "Dependency files changed but no requirements file is configured"
            )
        self._run(
            [self.config.python_executable, "-m", "pip", "install", "-r", requirements_file],
            "Install dependencies",
        )

    def _pending_migrations(self) -> List[str]:
        output = self._manage(
            ["showmigrations", "--plan"], "List pending migrations", log_output=False
        )
        return [line[3:].strip() for line in output.splitlines() if line.startswith("[ ]")]

    def _backup(self, status: DeploymentStatus) -> DeploymentStatus:
        label = (status.target_revision or "unknown")[:12]
        try:
            path = backup_database(
                self.config.database,
                self.backups_dir,
                label,
                self.config.command_timeout,
                self._log,
            )
        except BackupError as exc:
            raise DeploymentError(
                f"Database backup failed, so migrate did not run: {exc}"
            ) from exc
        self._log(f"Database backup written to {path}")
        for removed in prune_backups(self.backups_dir, self.config.db_backup_keep):
            self._log(f"Removed the old backup {removed.name}")
        return self._save(replace(status, backup_file=str(path)))

    def _restart(self) -> None:
        method = self.config.restart_method
        if method == "none":
            self._log("Restart method is none: restart the application yourself")
            return
        if method == "file":
            restart_file = self._project_path(self.config.restart_file)
            restart_file.parent.mkdir(parents=True, exist_ok=True)
            restart_file.touch()
            os.utime(restart_file, None)
            self._log(f"Restart signal written to {self.config.restart_file}")
            return
        self._run(list(self.config.restart_command), "Restart the application")

    def _check_health(self) -> None:
        url = self.config.health_check_url
        attempts = self.config.health_check_attempts
        for attempt in range(1, attempts + 1):
            try:
                request = urllib.request.Request(
                    url, method="GET", headers={"User-Agent": "inja-release-health-check"}
                )
                with urllib.request.urlopen(
                    request, timeout=self.config.health_check_timeout
                ) as response:
                    if 200 <= response.status < 300:
                        self._log(f"Health check succeeded on attempt {attempt}")
                        return
                    reason = f"HTTP {response.status}"
            except urllib.error.HTTPError as exc:
                reason = f"HTTP {exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = str(getattr(exc, "reason", exc))
            self._log(f"Health check attempt {attempt} of {attempts} failed: {reason}")
            if attempt < attempts:
                time.sleep(self.config.health_check_interval)
        raise DeploymentError("Health check failed")

    def _manage(self, arguments: Sequence[str], description: str, log_output: bool = True) -> str:
        return self._run(
            [self.config.python_executable, self.config.manage_py, *arguments],
            description,
            log_output=log_output,
        )

    def _head(self) -> str:
        return self._run(
            ["git", "rev-parse", "HEAD"], "Read the current revision"
        ).strip().lower()

    def _is_ancestor(self, ancestor: str, descendant: str) -> bool:
        result = self._subprocess(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            "Compare revisions",
        )
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        raise DeploymentError(
            f"Compare revisions failed with exit code {result.returncode}"
        )

    def _dependencies_changed(self, changed_files: Tuple[str, ...]) -> bool:
        requirements_file = self.config.requirements_file
        packages_directory = self.config.packages_directory
        for changed_file in changed_files:
            normalized = changed_file.replace("\\", "/")
            if normalized.startswith("./"):
                normalized = normalized[2:]
            if requirements_file and normalized == requirements_file.replace("\\", "/"):
                return True
            if packages_directory:
                prefix = packages_directory.replace("\\", "/").rstrip("/") + "/"
                if normalized.startswith(prefix):
                    return True
        return False

    def _project_path(self, path: Union[str, Path]) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.config.project_dir / candidate
        candidate = candidate.resolve()
        try:
            candidate.relative_to(self.config.project_dir)
        except ValueError as exc:
            raise DeploymentError("Configured file path is outside project_dir") from exc
        return candidate

    def _subprocess(self, command: list, description: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [str(part) for part in command],
                cwd=str(self.config.project_dir),
                capture_output=True,
                text=True,
                timeout=self.config.command_timeout,
                check=False,
                env=_command_env(),
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise DeploymentError(f"{description} timed out") from exc
        except OSError as exc:
            raise DeploymentError(f"{description} could not be started: {exc}") from exc

    def _run(self, command: list, description: str, log_output: bool = True) -> str:
        self._log(f"{description}: {shlex.join([str(part) for part in command])}")
        result = self._subprocess(command, description)
        output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
        if output and (log_output or result.returncode):
            self._log(output)
        if result.returncode:
            raise DeploymentError(f"{description} failed with exit code {result.returncode}")
        return result.stdout

    # ------------------------------------------------------------------- logs

    @contextmanager
    def _deployment_log(self, status: DeploymentStatus) -> Iterator[DeploymentStatus]:
        """Send this thread's log lines to the delivery's own log file."""

        if not status.log_file:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            status = self._save(
                replace(status, log_file=f"logs/{stamp}-{status.delivery_id}.log")
            )
        path = self.data_dir / status.log_file
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        is_new = os.fstat(descriptor).st_size == 0
        stream = os.fdopen(descriptor, "a", encoding="utf-8")
        previous = getattr(self._local, "stream", None)
        self._local.stream = stream
        try:
            if is_new:
                self._log(
                    f"Deployment {status.delivery_id} (source: {status.source}, "
                    f"pusher: {status.pusher or 'unknown'}, "
                    f"commit: {status.target_revision or 'latest'})"
                )
            yield status
        finally:
            self._local.stream = previous
            stream.close()

    def _log(self, message: str) -> None:
        message = self.redact(message)
        stream = getattr(self._local, "stream", None)
        if stream is None:
            logger.info("inja_release: %s", message)
            return
        timestamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        for line in message.splitlines() or [""]:
            stream.write(f"[{timestamp}] {line}\n")
        stream.flush()

    def _prune(self) -> None:
        """Keep the newest ``log_keep`` finished deliveries and their logs."""

        keep = self.config.log_keep
        with self._state_guard():
            statuses = self._all_statuses_unlocked()
            finished = sorted(
                (status for status in statuses if status.is_final),
                key=_sort_key,
                reverse=True,
            )
            kept_logs = {
                status.log_file
                for status in statuses
                if status.log_file and status.state in ACTIVE_STATES
            }
            kept_logs.update(status.log_file for status in finished[:keep] if status.log_file)
            for status in finished[keep:]:
                self._status_path(status.delivery_id).unlink(missing_ok=True)
        for path in self.logs_dir.glob("*.log"):
            if f"logs/{path.name}" not in kept_logs:
                path.unlink(missing_ok=True)

    # ------------------------------------------------------------------ state

    def _save(self, status: DeploymentStatus) -> DeploymentStatus:
        status = replace(status, updated_at=_timestamp())
        with self._state_guard():
            self._write_status_unlocked(status)
        return status

    def _reload(self, status: DeploymentStatus) -> DeploymentStatus:
        with self._state_guard():
            return self._read_status_unlocked(status.delivery_id) or status

    def _blocked_commits(self) -> List[str]:
        with self._state_guard():
            return self._read_json_list(self._blocked_path)

    def _block_commit(self, commit: Optional[str]) -> None:
        if not commit:
            return
        with self._state_guard():
            blocked = [item for item in self._read_json_list(self._blocked_path) if item != commit]
            blocked.insert(0, commit)
            _atomic_write(self._blocked_path, json.dumps(blocked[:50]))

    def _deploy_lock_is_held(self) -> bool:
        if not self._deploy_lock.acquire(blocking=False):
            return True
        self._deploy_lock.release()
        return False

    def _queue_nonempty(self) -> bool:
        with self._state_guard():
            return bool(self._read_queue_unlocked())

    def _all_statuses_unlocked(self) -> List[DeploymentStatus]:
        statuses = []
        if self._deliveries_dir.is_dir():
            for path in self._deliveries_dir.glob("*.json"):
                status = self._read_status_file(path)
                if status is not None:
                    statuses.append(status)
        return statuses

    def _enqueue_unlocked(self, delivery_id: str) -> None:
        queue = self._read_queue_unlocked()
        if delivery_id not in queue:
            queue.append(delivery_id)
        self._write_queue_unlocked(queue)

    @staticmethod
    def _read_json_list(path: Path) -> list:
        if not path.is_file():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeploymentError(f"{path.name} is unreadable") from exc
        if not isinstance(payload, list) or not all(isinstance(item, str) for item in payload):
            raise DeploymentError(f"{path.name} is unreadable")
        return payload

    def _read_queue_unlocked(self) -> list:
        return self._read_json_list(self._queue_path)

    def _write_queue_unlocked(self, queue: list) -> None:
        _atomic_write(self._queue_path, json.dumps(queue))

    def _status_path(self, delivery_id: str) -> Path:
        return self._deliveries_dir / f"{delivery_id}.json"

    def _read_status_unlocked(self, delivery_id: str) -> Optional[DeploymentStatus]:
        return self._read_status_file(self._status_path(delivery_id))

    @staticmethod
    def _read_status_file(path: Path) -> Optional[DeploymentStatus]:
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeploymentError(f"Deployment status {path.name} is unreadable") from exc
        if not isinstance(payload, dict):
            raise DeploymentError(f"Deployment status {path.name} is unreadable")
        return DeploymentStatus.from_dict(payload, path.stem)

    def _write_status_unlocked(self, status: DeploymentStatus) -> None:
        _atomic_write(
            self._status_path(status.delivery_id),
            json.dumps(status.as_dict(), indent=2),
        )

    @contextmanager
    def _state_guard(self) -> Iterator[None]:
        if not self._state_lock.acquire(blocking=True):
            raise DeploymentError("Could not lock deployment state")
        try:
            yield
        finally:
            self._state_lock.release()


def _pending_work_unlocked(state_dir: Path) -> bool:
    """Whether a deployment is queued, running or restarting. Needs state.lock."""

    if GitHubDeploymentService._read_json_list(state_dir / "queue.json"):
        return True
    for path in (state_dir / "deliveries").glob("*.json"):
        status = GitHubDeploymentService._read_status_file(path)
        if status is not None and status.state in {"running", "restarting"}:
            return True
    return False


def move_data_dir(source: Path, target: Path) -> None:
    """Move the data folder with everything in it to an empty or new folder.

    Both paths are resolved, and the target already passed the data folder
    checks. Holds both locks of the source for the whole move, and refuses
    while a deployment is queued or running. The source is removed only
    after the target is complete. Raises DeploymentError.
    """

    if source == target:
        raise DeploymentError(f"The data folder is already {target}.")
    if not source.is_dir():
        raise DeploymentError(f"Nothing to move: {source} does not exist.")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise DeploymentError(
            f"{target} already exists and is not empty; choose an empty or new folder."
        )
    busy = "A deployment is queued or running; try again when it finishes."
    held = []
    try:
        for name in ("deploy.lock", "state.lock"):
            lock = FileLock(source / "state" / name)
            if not lock.acquire(blocking=False):
                raise DeploymentError(busy)
            held.append(lock)
        if _pending_work_unlocked(source / "state"):
            raise DeploymentError(busy)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            # On POSIX a folder may replace an empty folder.
            os.rename(source, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise DeploymentError(f"Could not move the data folder: {exc}") from exc
            _copy_data_dir(source, target)
    finally:
        for lock in held:
            lock.release()
    prepare_data_dir(target)
    logger.info("inja_release: moved %s to %s", source, target)


def _copy_data_dir(source: Path, target: Path) -> None:
    """Move between two disks: copy beside the target, rename, then delete the source."""

    partial = target.with_name(target.name + ".partial")
    if partial.exists():
        raise DeploymentError(f"Could not move the data folder: {partial} already exists")
    try:
        # copy2 keeps the 0o600 and 0o700 permissions.
        shutil.copytree(source, partial, symlinks=True)
        os.rename(partial, target)
    except OSError as exc:
        shutil.rmtree(partial, ignore_errors=True)
        raise DeploymentError(f"Could not move the data folder: {exc}") from exc
    shutil.rmtree(source)


def _sort_key(status: DeploymentStatus) -> str:
    return status.queued_at or status.started_at or status.updated_at or ""


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _command_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(
        str(temporary),
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
