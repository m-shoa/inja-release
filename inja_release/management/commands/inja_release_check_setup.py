import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from django.core.management.base import BaseCommand, CommandError
from django.urls import NoReverseMatch, reverse

from inja_release.deployment.backup import backup_tool, database_engine
from inja_release.deployment.core import DeploymentError, GitHubDeploymentService, prepare_data_dir
from inja_release.deployment.django_config import (
    deployment_config,
    project_dir,
    webhook_secret,
)

WORKER_HEARTBEAT = "state/worker_heartbeat"


class Command(BaseCommand):
    help = (
        "Check the server setup before the first deployment: settings, Git, "
        "the remote, the data folder, restart, database backup, health check "
        "and the webhook route. Exits with an error if anything must be fixed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--offline",
            action="store_true",
            help="Skip the checks that need the network (remote and health check).",
        )

    def handle(self, *args, **options):
        self.failures = 0
        self.warnings = 0
        root = project_dir()
        self.line("info", f"Project folder: {root}")

        secret = webhook_secret()
        if not secret:
            self.line("fail", "GITHUB_WEBHOOK_SECRET is empty in .env")
        elif len(secret) < 20:
            self.line("warn", "GITHUB_WEBHOOK_SECRET is short; use at least 20 random characters")
        else:
            self.line("ok", "GITHUB_WEBHOOK_SECRET is set")

        try:
            config = deployment_config() if secret else None
        except ValueError as exc:
            self.line("fail", f"Invalid setting: {exc}")
            config = None
        if config is None:
            return self.finish()
        self.line("ok", "All INJA_RELEASE_* settings are valid")

        self.check_git(config, options["offline"])
        self.check_project_files(config)
        self.check_data_dir(config)
        self.check_runner(config)
        self.check_restart(config)
        self.check_backup(config)
        self.check_health(config, options["offline"])
        self.check_route()
        self.check_leftovers(root)
        return self.finish()

    # ------------------------------------------------------------------ output

    def line(self, level, message):
        labels = {
            "ok": self.style.SUCCESS("[ OK ]"),
            "warn": self.style.WARNING("[WARN]"),
            "fail": self.style.ERROR("[FAIL]"),
            "info": "[INFO]",
        }
        if level == "fail":
            self.failures += 1
        elif level == "warn":
            self.warnings += 1
        self.stdout.write(f"{labels[level]} {message}")

    def finish(self):
        self.stdout.write("")
        summary = f"{self.failures} problem(s) to fix, {self.warnings} warning(s)."
        if self.failures:
            raise CommandError(summary)
        self.stdout.write(self.style.SUCCESS(summary))

    # ------------------------------------------------------------------ checks

    def git(self, config, *args, timeout=30):
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=str(config.project_dir),
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return None
        return result

    def check_git(self, config, offline):
        if not shutil.which("git"):
            self.line("fail", "git is not installed or not on PATH")
            return
        inside = self.git(config, "rev-parse", "--is-inside-work-tree")
        if not inside or inside.stdout.strip() != "true":
            self.line("fail", "The project folder is not a Git working copy")
            return
        branch = self.git(config, "symbolic-ref", "--short", "-q", "HEAD")
        current = branch.stdout.strip() if branch else ""
        if current != config.branch:
            self.line(
                "fail",
                f"The server is on branch {current or '(detached)'}, but "
                f"INJA_RELEASE_BRANCH is {config.branch}. Run: git checkout {config.branch}",
            )
        else:
            self.line("ok", f"Checked out branch: {current}")
        dirty = self.git(config, "status", "--porcelain", "--untracked-files=no")
        if dirty and dirty.stdout.strip():
            self.line(
                "warn",
                "Tracked files have local changes; a deployment that touches "
                "them will fail. See: git status",
            )
        else:
            self.line("ok", "No local changes to tracked files")
        if offline:
            return
        remote = self.git(config, "ls-remote", "--heads", "--", config.remote, config.branch, timeout=60)
        if remote is None:
            self.line("fail", f"git ls-remote {config.remote} timed out")
        elif remote.returncode:
            self.line(
                "fail",
                f"Cannot read the remote {config.remote}: {remote.stderr.strip()[:300]}. "
                "Check the deploy key or access token.",
            )
        elif not remote.stdout.strip():
            self.line("fail", f"The remote has no branch {config.branch}")
        else:
            self.line("ok", f"The remote {config.remote} is reachable and has {config.branch}")

    def check_project_files(self, config):
        manage = config.project_dir / config.manage_py
        if manage.is_file():
            self.line("ok", f"Found {config.manage_py}")
        else:
            self.line("fail", f"{manage} does not exist (INJA_RELEASE_MANAGE_PY)")
        python = config.python_executable
        try:
            result = subprocess.run(
                [python, "-c", "import django, sys; print(django.get_version(), sys.version.split()[0])"],
                capture_output=True,
                text=True,
                timeout=60,
                stdin=subprocess.DEVNULL,
            )
            if result.returncode:
                self.line("fail", f"{python} cannot import Django (INJA_RELEASE_PYTHON_EXECUTABLE)")
            else:
                django_version, python_version = result.stdout.split()
                self.line("ok", f"Python {python_version} with Django {django_version}: {python}")
        except (OSError, subprocess.TimeoutExpired, ValueError):
            self.line("fail", f"Cannot run {python} (INJA_RELEASE_PYTHON_EXECUTABLE)")
        if config.requirements_file:
            if (config.project_dir / config.requirements_file).is_file():
                self.line("ok", f"Found {config.requirements_file}")
            else:
                self.line("warn", f"{config.requirements_file} does not exist (INJA_RELEASE_REQUIREMENTS_FILE)")
        if config.extra_manage_commands:
            self.line("info", f"Extra commands after collectstatic: {', '.join(config.extra_manage_commands)}")

    def check_data_dir(self, config):
        try:
            prepare_data_dir(Path(config.data_dir))
            service = GitHubDeploymentService(config)
        except (OSError, DeploymentError) as exc:
            self.line("fail", f"Cannot create the data folder {config.data_dir}: {exc}")
            return
        probe = service.state_dir / ".write-test"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            self.line("fail", f"The data folder is not writable: {exc}")
            return
        self.line("ok", f"Data folder: {service.data_dir} (logs, backups, state)")
        try:
            inside = Path(service.data_dir).relative_to(config.project_dir)
        except ValueError:
            return
        ignored = self.git(config, "check-ignore", "-q", f"{inside}/logs/example.log")
        if ignored is not None and ignored.returncode not in (0,):
            self.line("warn", "Git does not ignore the data folder; its .gitignore is missing")

    def check_runner(self, config):
        if config.runner == "thread":
            self.line(
                "ok",
                "Runner: thread (deployments run inside the web process). "
                "For serious production use INJA_RELEASE_RUNNER=external",
            )
            return
        heartbeat = Path(config.data_dir) / WORKER_HEARTBEAT
        if not heartbeat.is_file():
            self.line(
                "warn",
                "Runner: external, but inja_release_worker has never run. Add the "
                "cron job or service from the README",
            )
            return
        age = time.time() - heartbeat.stat().st_mtime
        if age > 300:
            self.line("warn", f"Runner: external, but the worker last ran {int(age // 60)} minutes ago")
        else:
            self.line("ok", f"Runner: external, worker last ran {int(age)} seconds ago")

    def check_restart(self, config):
        if config.restart_method == "none":
            self.line("warn", "Restart method: none. Restart the application yourself after each deployment")
        elif config.restart_method == "file":
            target = config.project_dir / config.restart_file
            parent = target.parent
            if parent.exists() and not os.access(parent, os.W_OK):
                self.line("fail", f"Cannot write the restart file {target}")
            else:
                self.line("ok", f"Restart method: file ({config.restart_file})")
        else:
            program = config.restart_command[0]
            if shutil.which(program) or Path(program).is_file():
                self.line("ok", f"Restart method: command ({' '.join(config.restart_command)})")
            else:
                self.line("fail", f"Restart command not found: {program}")

    def check_backup(self, config):
        if not config.run_migrations:
            self.line("info", "Migrations are turned off, so no database backup is taken")
            return
        if not config.db_backup:
            self.line("warn", "Database backup before migrations is turned off (INJA_RELEASE_DB_BACKUP)")
            return
        engine = database_engine(config.database)
        if engine == "sqlite":
            self.line("ok", "Database backup: SQLite, built in")
        elif engine in {"mysql", "postgresql"}:
            tool = backup_tool(config.database)
            needed = "mysqldump" if engine == "mysql" else "pg_dump"
            if tool:
                self.line("ok", f"Database backup: {engine} with {tool} (keeps {config.db_backup_keep})")
            else:
                self.line(
                    "fail",
                    f"{needed} is not on PATH, so the backup before migrate would fail. "
                    "Install it or set INJA_RELEASE_DB_BACKUP=false",
                )
        else:
            self.line(
                "fail",
                f"No automatic backup for the database engine {engine!r}. "
                "Set INJA_RELEASE_DB_BACKUP=false and back up yourself",
            )

    def check_health(self, config, offline):
        if not config.health_check_url:
            self.line(
                "info",
                "No health check URL: deployments succeed without checking the site, "
                "and the automatic rollback only covers failed steps",
            )
            return
        rollback = "on" if config.auto_rollback == "safe" else "off"
        if offline:
            self.line("info", f"Health check: {config.health_check_url} (automatic rollback {rollback})")
            return
        try:
            request = urllib.request.Request(
                config.health_check_url, headers={"User-Agent": "inja-release-health-check"}
            )
            with urllib.request.urlopen(request, timeout=config.health_check_timeout) as response:
                status = response.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except (urllib.error.URLError, OSError) as exc:
            self.line("warn", f"Health check URL does not answer now: {exc}")
            return
        if 200 <= status < 300:
            self.line("ok", f"Health check URL answers {status} (automatic rollback {rollback})")
        else:
            self.line("warn", f"Health check URL answers {status}; a deployment would count as failed")

    def check_route(self):
        try:
            path = reverse("inja_release_webhook")
        except NoReverseMatch:
            self.line(
                "fail",
                "The webhook URL is not routed. Add "
                "path('', include('inja_release.deployment.urls')) to the root urls.py "
                "or run manage.py inja_release_init",
            )
            return
        self.line("ok", f"Webhook URL path: {path} (set https://<your-domain>{path} in GitHub)")

    def check_leftovers(self, root):
        for name in (".inja_release", "deploy.log"):
            if (root / name).exists():
                self.line(
                    "info",
                    f"{name} was used by an earlier version and is no longer needed; "
                    "you can delete it",
                )
