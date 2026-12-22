"""End-to-end tests of the deployment pipeline against real Git repositories.

A developer clone pushes to a bare remote and a server clone deploys. The
server's manage.py is a small fake that reports pending migrations from a
committed file, so migrations, backups and rollbacks can be tested without a
real Django project.
"""

from contextlib import contextmanager
import errno
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from inja_release.deployment.core import (
    DeploymentConfig,
    DeploymentError,
    FileLock,
    GitHubDeploymentService,
    move_data_dir,
    prepare_data_dir,
    webhook_response_status,
)


SECRET = "test-secret-value"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test User",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test User",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}

FAKE_MANAGE_PY = """\
import pathlib
import sys

here = pathlib.Path(__file__).resolve().parent
command = sys.argv[1]
if command == "showmigrations":
    pending = here / "pending_migrations.txt"
    applied = here / "applied.txt"
    done = applied.read_text().split() if applied.exists() else []
    print("[X]  app.0001_initial")
    if pending.exists():
        for name in pending.read_text().split():
            print(("[X]  " if name in done else "[ ]  ") + name)
elif command == "migrate":
    pending = here / "pending_migrations.txt"
    if pending.exists():
        (here / "applied.txt").write_text(pending.read_text())
elif command == "leak":
    print("secret=test-secret-value url=https://user:hunter22@example.com/repo.git")
elif command == "fail":
    print("this command fails")
    sys.exit(3)
else:
    print("ran " + command)
"""


class Killed(BaseException):
    """Stands in for the process being killed, usually by the restart."""


def signed_push(commit, branch="main"):
    body = json.dumps(
        {"ref": f"refs/heads/{branch}", "after": commit, "pusher": {"name": "octo"}}
    ).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, signature


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def health_server(status=200):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/health/"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def killed_at_collectstatic(times=1):
    """Kill the deployment when it reaches collectstatic, ``times`` times."""

    original = GitHubDeploymentService._manage
    remaining = [times]

    def manage(self, arguments, description, log_output=True):
        if list(arguments)[:1] == ["collectstatic"] and remaining[0] > 0:
            remaining[0] -= 1
            raise Killed()
        return original(self, arguments, description, log_output)

    with patch.object(GitHubDeploymentService, "_manage", manage):
        yield


class GitProjectMixin:
    """Creates the developer clone, the bare remote and the server clone."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self._env = patch.dict(os.environ, GIT_ENV)
        self._env.start()

        self.remote = self.root / "remote.git"
        self.developer = self.root / "developer"
        self.server = self.root / "server"
        self.git(self.root, "init", "--bare", "-b", "main", str(self.remote))
        self.git(self.root, "clone", str(self.remote), str(self.developer))
        self.git(self.developer, "checkout", "-b", "main")
        (self.developer / ".gitignore").write_text("tmp/\napplied.txt\n", encoding="utf-8")
        (self.developer / "manage.py").write_text(FAKE_MANAGE_PY, encoding="utf-8")
        self.first = self.commit("app.py", "VERSION = 1\n", "Initial")
        self.git(self.developer, "push", "-u", "origin", "main")
        self.git(self.root, "clone", str(self.remote), str(self.server))
        self.deliveries = 0

    def tearDown(self):
        self._env.stop()
        self._temp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, text=True, capture_output=True
        ).stdout.strip()

    def commit(self, name, content, message, push=False):
        (self.developer / name).write_text(content, encoding="utf-8")
        self.git(self.developer, "add", ".")
        self.git(self.developer, "commit", "-m", message)
        if push:
            self.git(self.developer, "push", "origin", "main")
        return self.git(self.developer, "rev-parse", "HEAD")

    def config(self, **overrides):
        options = {
            "project_dir": self.server,
            "webhook_secret": SECRET,
            "requirements_file": None,
            "packages_directory": None,
            "run_migrations": False,
            "collect_static": False,
        }
        options.update(overrides)
        return DeploymentConfig(**options)

    def service(self, **overrides):
        return GitHubDeploymentService(self.config(**overrides))

    def deliver(self, service, commit, delivery_id=None):
        if delivery_id is None:
            self.deliveries += 1
            delivery_id = f"delivery-{self.deliveries}"
        body, signature = signed_push(commit)
        headers = {
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": delivery_id,
            "X-Hub-Signature-256": f"sha256={signature}",
        }
        return service.handle_webhook(headers, body)

    def server_head(self):
        return self.git(self.server, "rev-parse", "HEAD")

    def log_text(self, service, status):
        return (service.data_dir / status.log_file).read_text(encoding="utf-8")


class WebhookQueueTests(GitProjectMixin, unittest.TestCase):
    def test_queues_and_deploys_exact_commit(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        self.commit("app.py", "VERSION = 3\n", "Third", push=True)
        service = self.service()

        queued = self.deliver(service, target, "first")

        self.assertIn(queued.state, {"queued", "running"})
        self.assertEqual(webhook_response_status(queued.state), 202)
        self.assertTrue(service.wait_until_idle(timeout=30))
        status = service.deployment_status("first")
        self.assertEqual(status.state, "succeeded")
        self.assertEqual(status.deployed_revision, target)
        self.assertEqual(status.previous_revision, self.first)
        self.assertEqual(status.pusher, "octo")
        self.assertIsNotNone(status.started_at)
        self.assertIsNotNone(status.finished_at)
        self.assertEqual(self.server_head(), target)
        self.assertTrue((self.server / "tmp" / "restart.txt").exists())
        self.assertIn("Result: succeeded", self.log_text(service, status))

    def test_redelivery_of_finished_delivery_does_not_deploy_again(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service()
        self.deliver(service, target, "same")
        self.assertTrue(service.wait_until_idle(timeout=30))
        restart_file = self.server / "tmp" / "restart.txt"
        restart_file.unlink()

        again = self.deliver(service, target, "same")

        self.assertEqual(again.state, "succeeded")
        self.assertTrue(service.wait_until_idle(timeout=30))
        self.assertFalse(restart_file.exists())

    def test_older_commit_is_superseded(self):
        older = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        newer = self.commit("app.py", "VERSION = 3\n", "Third", push=True)
        service = self.service()
        self.deliver(service, newer)
        self.assertTrue(service.wait_until_idle(timeout=30))

        self.deliver(service, older, "late")
        self.assertTrue(service.wait_until_idle(timeout=30))

        self.assertEqual(service.deployment_status("late").state, "superseded")
        self.assertEqual(self.server_head(), newer)

    def test_unknown_commit_fails_and_can_be_redelivered(self):
        service = self.service()
        missing = "f" * 40

        self.deliver(service, missing, "missing")
        self.assertTrue(service.wait_until_idle(timeout=30))
        self.assertEqual(service.deployment_status("missing").state, "failed")
        self.assertEqual(self.server_head(), self.first)

        retried = self.deliver(service, missing, "missing")
        self.assertIn(retried.state, {"queued", "running"})
        self.assertTrue(service.wait_until_idle(timeout=30))

    def test_external_runner_waits_for_the_worker(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(runner="external")

        queued = self.deliver(service, target, "external")

        self.assertEqual(queued.state, "queued")
        self.assertEqual(self.server_head(), self.first)
        self.assertTrue(service.run_pending())
        self.assertEqual(service.deployment_status("external").state, "succeeded")
        self.assertEqual(self.server_head(), target)

    def test_worker_skips_while_another_process_deploys(self):
        service = self.service(runner="external")
        other = self.service(runner="external")
        self.assertTrue(other._deploy_lock.acquire(blocking=False))
        try:
            self.assertFalse(service.run_pending())
            with self.assertRaisesRegex(DeploymentError, "already running"):
                service.deploy()
        finally:
            other._deploy_lock.release()


class PipelineTests(GitProjectMixin, unittest.TestCase):
    def test_direct_deploy_uses_latest_remote_commit(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)

        status = self.service().deploy()

        self.assertEqual(status.state, "succeeded")
        self.assertEqual(status.source, "command")
        self.assertEqual(self.server_head(), target)

    def test_runs_steps_in_order_with_extra_commands(self):
        self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(
            run_migrations=True,
            collect_static=True,
            extra_manage_commands=("compilemessages", "clearsessions"),
        )

        status = service.deploy()

        log = self.log_text(service, status)
        order = [
            log.index("Move to the requested commit"),
            log.index("List pending migrations"),
            log.index("Collect static files"),
            log.index("ran compilemessages"),
            log.index("ran clearsessions"),
            log.index("Restart signal written"),
        ]
        self.assertEqual(order, sorted(order))
        self.assertEqual(status.state, "succeeded")

    def test_backs_up_database_before_pending_migrations(self):
        database = self.root / "db.sqlite3"
        with sqlite3.connect(database) as connection:
            connection.execute("create table item (name text)")
            connection.execute("insert into item values ('kept')")
        self.commit("pending_migrations.txt", "app.0002_new\n", "Migration", push=True)
        service = self.service(
            run_migrations=True,
            database={"ENGINE": "django.db.backends.sqlite3", "NAME": str(database)},
        )

        status = service.deploy()

        self.assertEqual(status.state, "succeeded")
        self.assertEqual(status.migrations_applied, ("app.0002_new",))
        backup = Path(status.backup_file)
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.parent, service.backups_dir)
        with sqlite3.connect(backup) as connection:
            rows = connection.execute("select name from item").fetchall()
        self.assertEqual(rows, [("kept",)])
        log = self.log_text(service, status)
        self.assertLess(log.index("Database backup written"), log.index("Apply database migrations"))

    def test_failed_backup_stops_before_migrate(self):
        self.commit("pending_migrations.txt", "app.0002_new\n", "Migration", push=True)
        service = self.service(
            run_migrations=True,
            database={"ENGINE": "django.db.backends.oracle", "NAME": "x"},
        )

        status = service.deploy()

        self.assertEqual(status.state, "rolled_back")
        self.assertIn("Database backup failed", status.error)
        self.assertFalse((self.server / "applied.txt").exists())
        self.assertEqual(self.server_head(), self.first)

    def test_keeps_only_the_newest_backups(self):
        database = self.root / "db.sqlite3"
        sqlite3.connect(database).close()
        service = self.service(
            run_migrations=True,
            db_backup_keep=2,
            database={"ENGINE": "django.db.backends.sqlite3", "NAME": str(database)},
        )
        for number in range(3):
            self.commit(
                "pending_migrations.txt", f"app.000{number + 2}_new\n", f"M{number}", push=True
            )
            self.assertEqual(service.deploy().state, "succeeded")

        self.assertEqual(len(list(service.backups_dir.iterdir())), 2)

    def test_looking_for_work_creates_no_data_folder(self):
        """A process that only checks for pending work leaves no folder behind."""
        service = self.service()

        self.assertFalse(service.has_pending_work())
        self.assertFalse(service.data_dir.exists())

    def test_data_folder_is_private_and_ignored(self):
        """The folder is created on first use, private and ignored by Git."""
        service = self.service()
        self.assertFalse(service.data_dir.exists())
        service.recent_statuses()

        mode = stat.S_IMODE(os.stat(service.data_dir).st_mode)
        self.assertEqual(mode, 0o700)
        self.assertEqual((service.data_dir / ".gitignore").read_text(), "*\n")
        self.assertIn("Require all denied", (service.data_dir / ".htaccess").read_text())
        self.assertEqual(self.git(self.server, "status", "--porcelain"), "")

    def test_log_redacts_secrets_and_url_credentials(self):
        self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(extra_manage_commands=("leak",))

        status = service.deploy()

        log = self.log_text(service, status)
        self.assertNotIn(SECRET, log)
        self.assertNotIn("hunter22", log)
        self.assertIn("secret=***", log)
        self.assertIn("https://***@example.com/repo.git", log)

    def test_keeps_only_the_newest_logs_and_records(self):
        service = self.service(log_keep=2)
        for number in range(3):
            self.commit("app.py", f"VERSION = {number + 2}\n", f"V{number}", push=True)
            service.deploy()

        self.assertEqual(len(list(service.logs_dir.glob("*.log"))), 2)
        self.assertEqual(len(service.recent_statuses(limit=10)), 2)


class RollbackTests(GitProjectMixin, unittest.TestCase):
    def test_failed_health_check_rolls_back_and_blocks_the_commit(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(
            health_check_url=f"http://127.0.0.1:{unused_port()}/health/",
            health_check_attempts=1,
            health_check_interval=0,
            health_check_timeout=1,
        )

        self.deliver(service, target, "unhealthy")
        self.assertTrue(service.wait_until_idle(timeout=30))

        status = service.deployment_status("unhealthy")
        self.assertEqual(status.state, "rolled_back")
        self.assertEqual(status.rolled_back_to, self.first)
        self.assertIn("Health check failed", status.error)
        self.assertEqual(self.server_head(), self.first)
        self.assertEqual(webhook_response_status(status.state), 500)

        again = service.deploy(target)
        self.assertEqual(again.state, "failed")
        self.assertIn("rolled back automatically before", again.error)

        with health_server() as url:
            forced = self.service(health_check_url=url).deploy(target, force=True)
        self.assertEqual(forced.state, "succeeded")
        self.assertEqual(self.server_head(), target)

    def test_failed_step_rolls_back_without_health_check(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(extra_manage_commands=("fail",))

        status = service.deploy(target)

        self.assertEqual(status.state, "rolled_back")
        self.assertIn("Run manage.py fail failed", status.error)
        self.assertEqual(self.server_head(), self.first)

    def test_no_automatic_rollback_after_migrations(self):
        self.commit("pending_migrations.txt", "app.0002_new\n", "Migration", push=True)
        service = self.service(
            run_migrations=True,
            db_backup=False,
            extra_manage_commands=("fail",),
        )

        status = service.deploy()

        self.assertEqual(status.state, "failed")
        self.assertIn("Not rolled back automatically: database migrations ran", status.error)
        self.assertNotEqual(self.server_head(), self.first)

    def test_rollback_can_be_turned_off(self):
        self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(extra_manage_commands=("fail",), auto_rollback="off")

        status = service.deploy()

        self.assertEqual(status.state, "failed")
        self.assertNotEqual(self.server_head(), self.first)

    def test_retry_after_failure_runs_the_remaining_steps(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(extra_manage_commands=("fail",), auto_rollback="off")
        self.deliver(service, target, "retry")
        self.assertTrue(service.wait_until_idle(timeout=30))
        self.assertEqual(service.deployment_status("retry").state, "failed")

        fixed = self.service(extra_manage_commands=("check",), auto_rollback="off")
        self.deliver(fixed, target, "retry")
        self.assertTrue(fixed.wait_until_idle(timeout=30))

        status = fixed.deployment_status("retry")
        self.assertEqual(status.state, "succeeded")
        self.assertIn("ran check", self.log_text(fixed, status))


class InterruptionTests(GitProjectMixin, unittest.TestCase):
    def test_next_process_finishes_a_deployment_killed_by_the_restart(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        with health_server() as url:
            service = self.service(health_check_url=url)
            with patch.object(GitHubDeploymentService, "_check_health", side_effect=Killed):
                with self.assertRaises(Killed):
                    service.deploy(target)
            interrupted = service.recent_statuses(1)[0]
            self.assertEqual(interrupted.state, "restarting")

            self.assertTrue(self.service(health_check_url=url).run_pending())

        status = service.deployment_status(interrupted.delivery_id)
        self.assertEqual(status.state, "succeeded")
        self.assertEqual(status.resume_attempts, 1)
        self.assertEqual(self.server_head(), target)
        self.assertIn("Resuming after the application restart", self.log_text(service, status))

    def test_deployment_killed_midway_runs_again_from_its_start(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(collect_static=True)
        with killed_at_collectstatic():
            with self.assertRaises(Killed):
                service.deploy(target)
        self.assertEqual(self.server_head(), target)
        self.assertEqual(service.recent_statuses(1)[0].state, "running")

        self.assertTrue(self.service(collect_static=True).run_pending())

        status = service.recent_statuses(1)[0]
        self.assertEqual(status.state, "succeeded")
        self.assertEqual(status.previous_revision, self.first)
        log = self.log_text(service, status)
        self.assertIn("running it again", log)
        self.assertIn("Collect static files:", log)

    def test_gives_up_after_repeated_interruptions(self):
        self.commit("app.py", "VERSION = 2\n", "Second", push=True)
        service = self.service(collect_static=True)
        with killed_at_collectstatic(times=4):
            with self.assertRaises(Killed):
                service.deploy()
            for _ in range(3):
                with self.assertRaises(Killed):
                    service.run_pending()
            service.run_pending()

        status = service.recent_statuses(1)[0]
        self.assertEqual(status.state, "failed")
        self.assertIn("interrupted too many times", status.error)


class DataDirPathTests(unittest.TestCase):
    """INJA_RELEASE_DATA_DIR may never point at a folder that breaks the project."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name).resolve()
        self.project = self.root / "srv" / "app"
        (self.project / ".git").mkdir(parents=True)
        (self.project / "templates").mkdir()
        (self.project / "templates" / "base.html").write_text("x", encoding="utf-8")

    def config(self, data_dir):
        return DeploymentConfig(project_dir=self.project, webhook_secret=SECRET, data_dir=data_dir)

    def assert_refused(self, data_dir, message):
        with self.assertRaisesRegex(ValueError, message):
            self.config(data_dir)

    def test_refuses_the_project_folder(self):
        """The project folder by absolute path, or by a symbolic link, is refused."""
        self.assert_refused(str(self.project), "not the project folder")
        link = self.root / "link"
        link.symlink_to(self.project)
        self.assert_refused(str(link), "not the project folder")

    def test_refuses_a_parent_of_the_project(self):
        self.assert_refused(str(self.project.parent), "one of its parents")
        self.assert_refused("/", "one of its parents")

    def test_refuses_a_folder_with_other_files(self):
        """A relative path to templates/ would be chmod 700 and get a "*" .gitignore."""
        self.assert_refused("templates", "already holds other files")
        self.assertEqual(list((self.project / "templates").iterdir()), [self.project / "templates" / "base.html"])

    def test_refuses_a_folder_inside_git(self):
        self.assert_refused(".git/inja", "inside the .git folder")
        self.assert_refused(str(self.project / ".git"), "inside the .git folder")

    def test_accepts_safe_folders(self):
        """The default, a folder outside the project, an empty one and an existing data folder."""
        self.assertEqual(self.config("inja_release_data").data_dir, self.project / "inja_release_data")
        outside = self.root / "var" / "lib" / "app"
        self.assertEqual(self.config(str(outside)).data_dir, outside)
        sibling = self.root / "srv" / "app-data"
        self.assertEqual(self.config(str(sibling)).data_dir, sibling)
        (self.project / "empty").mkdir()
        self.assertEqual(self.config("empty").data_dir, self.project / "empty")
        existing = self.project / "existing"
        prepare_data_dir(existing)
        (existing / "logs" / "one.log").write_text("x", encoding="utf-8")
        self.assertEqual(self.config("existing").data_dir, existing)


class MoveDataDirTests(unittest.TestCase):
    """move_data_dir moves everything, or nothing."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name).resolve()
        self.source = self.root / "project" / "inja_release_data"
        self.target = self.root / "elsewhere" / "data"
        prepare_data_dir(self.source)
        self.files = {
            "state/queue.json": "[]",
            "logs/delivery-1.log": "log",
            "backups/db.sqlite3": "backup",
        }
        for name, content in self.files.items():
            path = self.source / name
            path.write_text(content, encoding="utf-8")
            os.chmod(path, 0o600)

    def assert_moved(self):
        self.assertFalse(self.source.exists())
        for name, content in self.files.items():
            path = self.target / name
            self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for name in ("", "state", "logs", "backups"):
            self.assertEqual(stat.S_IMODE((self.target / name).stat().st_mode), 0o700)
        self.assertEqual((self.target / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def assert_untouched(self):
        for name, content in self.files.items():
            self.assertEqual((self.source / name).read_text(encoding="utf-8"), content)

    def test_moves_everything(self):
        move_data_dir(self.source, self.target)

        self.assert_moved()

    def test_moves_into_an_empty_folder(self):
        self.target.mkdir(parents=True)

        move_data_dir(self.source, self.target)

        self.assert_moved()

    def test_moves_between_disks(self):
        """os.rename fails with EXDEV across disks; the folder is copied instead."""
        real_rename = os.rename
        calls = []

        def rename(source, target):
            calls.append(source)
            if len(calls) == 1:
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real_rename(source, target)

        with patch("inja_release.deployment.core.os.rename", side_effect=rename):
            move_data_dir(self.source, self.target)

        self.assert_moved()
        self.assertEqual(Path(calls[1]), self.target.with_name("data.partial"))
        self.assertFalse(self.target.with_name("data.partial").exists())

    def test_failed_copy_keeps_the_source(self):
        """A copy that fails halfway leaves the source as it was and no .partial folder."""
        real_copytree = shutil.copytree
        copied = []

        def copy(source, target, **kwargs):
            if copied:
                raise OSError(errno.ENOSPC, "No space left on device")
            copied.append(source)
            return shutil.copy2(source, target, **kwargs)

        def copytree(source, target, *args, **kwargs):
            # copytree calls itself for subfolders with every argument given.
            if not args:
                kwargs["copy_function"] = copy
            return real_copytree(source, target, *args, **kwargs)

        exdev = OSError(errno.EXDEV, "Invalid cross-device link")
        with patch("inja_release.deployment.core.os.rename", side_effect=[exdev]):
            with patch("inja_release.deployment.core.shutil.copytree", side_effect=copytree):
                with self.assertRaisesRegex(DeploymentError, "No space left"):
                    move_data_dir(self.source, self.target)

        self.assertEqual(len(copied), 1)
        self.assert_untouched()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.target.with_name("data.partial").exists())

    def test_refuses_while_a_deployment_holds_the_lock(self):
        lock = FileLock(self.source / "state" / "deploy.lock")
        self.assertTrue(lock.acquire(blocking=False))
        self.addCleanup(lock.release)

        with self.assertRaisesRegex(DeploymentError, "queued or running"):
            move_data_dir(self.source, self.target)

        self.assert_untouched()
        self.assertFalse(self.target.exists())

    def test_refuses_while_a_deployment_is_queued_or_restarting(self):
        (self.source / "state" / "queue.json").write_text('["delivery-1"]', encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "queued or running"):
            move_data_dir(self.source, self.target)

        (self.source / "state" / "queue.json").write_text("[]", encoding="utf-8")
        record = {"delivery_id": "delivery-2", "state": "restarting"}
        (self.source / "state" / "deliveries" / "delivery-2.json").write_text(
            json.dumps(record), encoding="utf-8"
        )
        with self.assertRaisesRegex(DeploymentError, "queued or running"):
            move_data_dir(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_refuses_a_target_that_is_not_empty(self):
        """Even another data folder: two data folders are never merged."""
        prepare_data_dir(self.target)

        with self.assertRaisesRegex(DeploymentError, "already exists and is not empty"):
            move_data_dir(self.source, self.target)

        self.assert_untouched()

    def test_refuses_the_same_folder_and_a_missing_source(self):
        with self.assertRaisesRegex(DeploymentError, "already"):
            move_data_dir(self.source, self.source)
        with self.assertRaisesRegex(DeploymentError, "Nothing to move"):
            move_data_dir(self.root / "missing", self.target)
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
