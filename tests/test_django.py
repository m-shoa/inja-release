"""Tests of the Django parts: views, settings, commands and the release notice.

Run with the package's test runner:

    python runtests.py
"""

from datetime import timedelta
from io import StringIO
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import path, resolve, reverse
from django.utils import timezone

from inja_release import environment
from inja_release import notice as notice_module
from inja_release.context_processors import notice as notice_context
from inja_release.deployment import django_views
from inja_release.deployment.core import DeploymentStatus, STATUS_TOKEN_HEADER, prepare_data_dir
from inja_release.deployment.django_config import _is_management_command, deployment_config
from inja_release.management.commands._release_common import release_config
from inja_release.models import NoticeSeen, UpdateHistory, UpdateLog, UpdateSettings
from inja_release.services import UpdateCheckError, UpdateError, UpdateService
from inja_release.views import apply_update
from tests.test_deployment import GitProjectMixin

SECRET = "test-secret-value"


class ProjectDirMixin:
    """Points BASE_DIR at a fresh folder with only the given .env values."""

    environment = {"GITHUB_WEBHOOK_SECRET": SECRET}

    def setUp(self):
        super().setUp()
        self._project = tempfile.TemporaryDirectory()
        self.project = Path(self._project.name)
        self._base_dir = patch.object(settings, "BASE_DIR", self.project)
        self._base_dir.start()
        cleared = {key: "" for key in os.environ if key.startswith("INJA_RELEASE_")}
        self._env = patch.dict(os.environ, {**cleared, **self.environment})
        self._env.start()
        for key in cleared:
            os.environ.pop(key, None)

    def tearDown(self):
        self._env.stop()
        self._base_dir.stop()
        self._project.cleanup()
        super().tearDown()


class DjangoViewTests(ProjectDirMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()

    def post_push(self, body=None, signature=None):
        body = body or json.dumps(
            {"ref": "refs/heads/main", "after": "a" * 40}
        ).encode()
        if signature is None:
            signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        return self.factory.post(
            "/webhook",
            data=body,
            content_type="application/json",
            HTTP_X_GITHUB_EVENT="push",
            HTTP_X_GITHUB_DELIVERY="delivery-1",
            HTTP_X_HUB_SIGNATURE_256=f"sha256={signature}",
        )

    def test_queued_delivery_returns_202_with_its_state(self):
        queued = DeploymentStatus(delivery_id="delivery-1", state="queued")
        with patch.object(django_views, "_deployment_service") as service:
            service.return_value.handle_webhook.return_value = queued
            response = django_views.github_webhook(self.post_push())

        self.assertEqual(response.status_code, 202)
        self.assertEqual(json.loads(response.content)["status"], "queued")

    def test_webhook_is_routed_with_and_without_trailing_slash(self):
        for path in ("/api/github-deploy-webhook", "/api/github-deploy-webhook/"):
            with self.subTest(path=path):
                self.assertIs(resolve(path).func, django_views.github_webhook)

    def test_url_names_reverse_to_the_webhook_paths(self):
        self.assertEqual(reverse("inja_release_webhook"), "/api/github-deploy-webhook")
        self.assertEqual(
            reverse("inja_release_deployment_status", args=["delivery-1"]),
            "/api/github-deploy-webhook/status/delivery-1/",
        )

    def test_invalid_signature_is_forbidden(self):
        response = django_views.github_webhook(self.post_push(signature="0" * 64))

        self.assertEqual(response.status_code, 403)

    def test_status_requires_token(self):
        request = self.factory.get("/status/delivery-1/")

        response = django_views.deployment_status(request, "delivery-1")

        self.assertEqual(response.status_code, 404)

    def test_status_with_token_reports_delivery(self):
        status = DeploymentStatus(delivery_id="delivery-1", state="succeeded")
        request = self.factory.get(
            "/status/delivery-1/",
            **{"HTTP_" + STATUS_TOKEN_HEADER.upper().replace("-", "_"): SECRET},
        )
        with patch.object(django_views, "_deployment_service") as service:
            service.return_value.deployment_status.return_value = status
            response = django_views.deployment_status(request, "delivery-1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["status"], "succeeded")


class SettingsTests(ProjectDirMixin, SimpleTestCase):
    def test_reads_every_setting(self):
        with patch.dict(
            os.environ,
            {
                "INJA_RELEASE_RUNNER": "external",
                "INJA_RELEASE_MANAGE_PY": "src/manage.py",
                "INJA_RELEASE_EXTRA_MANAGE_COMMANDS": "compilemessages, clearsessions",
                "INJA_RELEASE_RESTART_METHOD": "command",
                "INJA_RELEASE_RESTART_COMMAND": "sudo systemctl restart 'my app'",
                "INJA_RELEASE_DATA_DIR": "private/data",
                "INJA_RELEASE_LOG_KEEP": "20",
                "INJA_RELEASE_HEALTH_CHECK_URL": "https://example.invalid/health/",
                "INJA_RELEASE_HEALTH_CHECK_ATTEMPTS": "3",
                "INJA_RELEASE_HEALTH_CHECK_INTERVAL": "2.5",
                "INJA_RELEASE_AUTO_ROLLBACK": "off",
                "INJA_RELEASE_DB_BACKUP": "false",
                "INJA_RELEASE_DB_BACKUP_KEEP": "3",
            },
        ):
            config = deployment_config()

        self.assertEqual(config.runner, "external")
        self.assertEqual(config.manage_py, "src/manage.py")
        self.assertEqual(config.extra_manage_commands, ("compilemessages", "clearsessions"))
        self.assertEqual(config.restart_command, ("sudo", "systemctl", "restart", "my app"))
        self.assertEqual(config.data_dir, self.project.resolve() / "private" / "data")
        self.assertEqual(config.log_keep, 20)
        self.assertEqual(config.health_check_url, "https://example.invalid/health/")
        self.assertEqual(config.health_check_attempts, 3)
        self.assertEqual(config.health_check_interval, 2.5)
        self.assertEqual(config.auto_rollback, "off")
        self.assertFalse(config.db_backup)
        self.assertEqual(config.db_backup_keep, 3)
        self.assertEqual(config.database["ENGINE"], "django.db.backends.sqlite3")

    def test_defaults(self):
        config = deployment_config()

        self.assertEqual(config.runner, "thread")
        self.assertEqual(config.restart_method, "file")
        self.assertEqual(config.restart_file, "tmp/restart.txt")
        self.assertEqual(config.data_dir, self.project.resolve() / "inja_release_data")
        self.assertEqual(config.auto_rollback, "safe")
        self.assertTrue(config.db_backup)

    def test_rejects_arbitrary_extra_commands(self):
        with patch.dict(os.environ, {"INJA_RELEASE_EXTRA_MANAGE_COMMANDS": "rm -rf /"}):
            with self.assertRaisesRegex(ValueError, "command names"):
                deployment_config()

    def test_config_repr_hides_secrets(self):
        config = deployment_config()

        self.assertNotIn(SECRET, repr(config))
        self.assertNotIn("database", repr(config))

    def test_refuses_a_data_folder_the_web_server_serves(self):
        """Inside or above STATIC_ROOT, MEDIA_ROOT or a STATICFILES_DIRS entry."""
        static = self.project / "static"
        cases = [
            ({"STATIC_ROOT": str(self.project / "staticfiles")}, "staticfiles/data", "STATIC_ROOT"),
            ({"STATIC_ROOT": str(self.project / "public" / "static")}, "public", "STATIC_ROOT"),
            ({"MEDIA_ROOT": str(self.project / "media")}, "media/data", "MEDIA_ROOT"),
            ({"STATICFILES_DIRS": [str(static)]}, "static", "STATICFILES_DIRS"),
            ({"STATICFILES_DIRS": [("vendor", str(static))]}, "static/inja", "STATICFILES_DIRS"),
        ]
        for overrides, data_dir, name in cases:
            with self.subTest(name=name, data_dir=data_dir):
                with override_settings(**overrides):
                    with patch.dict(os.environ, {"INJA_RELEASE_DATA_DIR": data_dir}):
                        with self.assertRaisesRegex(ValueError, rf"web server serves \({name}\)"):
                            deployment_config()

    def test_accepts_a_data_folder_beside_the_served_folders(self):
        """An empty MEDIA_ROOT, Django's default, is not a served folder."""
        with override_settings(
            STATIC_ROOT=str(self.project / "staticfiles"),
            MEDIA_ROOT="",
            STATICFILES_DIRS=[("vendor", str(self.project / "static"))],
        ):
            config = deployment_config()

        self.assertEqual(config.data_dir, self.project.resolve() / "inja_release_data")

    def test_background_resume_skips_management_commands(self):
        self.assertTrue(_is_management_command(["manage.py", "migrate"]))
        self.assertFalse(_is_management_command(["manage.py", "runserver"]))
        self.assertFalse(_is_management_command(["/usr/bin/passenger_wsgi.py"]))


class ReleaseConfigTests(ProjectDirMixin, SimpleTestCase):
    environment = {"INJA_RELEASE_VERSION_FILE": "version.py"}

    def test_markdown_changelog_is_written_by_default(self):
        self.assertEqual(release_config().changelog_file, "CHANGELOG.md")

    def test_empty_changelog_file_turns_the_markdown_changelog_off(self):
        with patch.dict(os.environ, {"INJA_RELEASE_CHANGELOG_FILE": ""}):
            self.assertIsNone(release_config().changelog_file)


class CommandTests(GitProjectMixin, SimpleTestCase):
    """The server commands, run against a real Git working copy."""

    def setUp(self):
        super().setUp()
        self._base_dir = patch.object(settings, "BASE_DIR", self.server)
        self._base_dir.start()
        self._secret = patch.dict(
            os.environ,
            {
                "GITHUB_WEBHOOK_SECRET": SECRET,
                "INJA_RELEASE_REQUIREMENTS_FILE": "",
                "INJA_RELEASE_PACKAGES_DIRECTORY": "",
                "INJA_RELEASE_RUN_MIGRATIONS": "false",
                "INJA_RELEASE_COLLECT_STATIC": "false",
            },
        )
        self._secret.start()

    def tearDown(self):
        self._secret.stop()
        self._base_dir.stop()
        super().tearDown()

    def run_command(self, *args):
        output = StringIO()
        call_command(*args, stdout=output, stderr=StringIO())
        return output.getvalue()

    def test_deploy_status_and_worker(self):
        target = self.commit("app.py", "VERSION = 2\n", "Second", push=True)

        output = self.run_command("inja_release_apply")

        self.assertIn("State:      succeeded", output)
        self.assertEqual(self.server_head(), target)
        listing = self.run_command("inja_release_status")
        self.assertIn("succeeded", listing)
        self.assertIn(target[:12], listing)

        newer = self.commit("app.py", "VERSION = 3\n", "Third", push=True)
        with patch.dict(os.environ, {"INJA_RELEASE_RUNNER": "external"}):
            self.deliver(self.service(runner="external"), newer, "queued-one")
            self.run_command("inja_release_worker", "--once")
            details = self.run_command("inja_release_status", "queued-one", "--log")
        self.assertIn("State:      succeeded", details)
        self.assertIn("Result: succeeded", details)
        self.assertEqual(self.server_head(), newer)

    def test_deploy_reports_failure(self):
        with self.assertRaisesRegex(CommandError, "full 40-character"):
            self.run_command("inja_release_apply", "--commit", "abc")

    def test_check_setup(self):
        with patch.dict(os.environ, {"INJA_RELEASE_DB_BACKUP": "false"}):
            output = StringIO()
            try:
                call_command(
                    "inja_release_check_setup", "--offline", stdout=output, no_color=True
                )
            except CommandError:
                pass
        text = output.getvalue()
        self.assertIn("[ OK ] Checked out branch: main", text)
        self.assertIn("[ OK ] Data folder:", text)
        self.assertIn("[ OK ] Webhook URL path: /api/github-deploy-webhook", text)


class MoveDataCommandTests(ProjectDirMixin, SimpleTestCase):
    """inja_release_move_data moves the folder, then sets INJA_RELEASE_DATA_DIR in .env."""

    def setUp(self):
        super().setUp()
        self._sources = patch.object(environment, "_from_dotenv", set())
        self._sources.start()
        self.addCleanup(self._sources.stop)
        self._outside = tempfile.TemporaryDirectory()
        self.addCleanup(self._outside.cleanup)
        self.root = self.project.resolve()
        self.source = self.root / "inja_release_data"
        self.target = Path(self._outside.name).resolve() / "data"
        self.env_path = self.project / ".env"

    def make_source(self):
        prepare_data_dir(self.source)
        (self.source / "state" / "queue.json").write_text("[]", encoding="utf-8")

    def run_command(self, *args):
        output = StringIO()
        call_command("inja_release_move_data", *args, stdout=output, stderr=StringIO())
        return output.getvalue()

    def test_moves_and_updates_env(self):
        """Only the value changes; the other lines and the \\r\\n endings stay as they were."""
        self.env_path.write_bytes(
            b"DEBUG=false\r\nINJA_RELEASE_DATA_DIR=inja_release_data\r\nOTHER=1\r\n"
        )
        self.make_source()

        output = self.run_command(str(self.target))

        self.assertFalse(self.source.exists())
        self.assertTrue((self.target / "state" / "queue.json").is_file())
        self.assertEqual(
            output.splitlines(),
            [
                f"Moved {self.source} to {self.target}.",
                f"Updated {self.env_path}: INJA_RELEASE_DATA_DIR={self.target}",
                "Restart the application (and the worker, if INJA_RELEASE_RUNNER=external).",
            ],
        )
        self.assertEqual(
            self.env_path.read_bytes(),
            f"DEBUG=false\r\nINJA_RELEASE_DATA_DIR={self.target}\r\nOTHER=1\r\n".encode(),
        )
        self.assertEqual(deployment_config().data_dir, self.target)

    def test_creates_a_missing_env_file(self):
        self.make_source()

        output = self.run_command(str(self.target))

        self.assertIn(f"Created {self.env_path}: INJA_RELEASE_DATA_DIR={self.target}", output)
        self.assertEqual(self.env_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"), f"INJA_RELEASE_DATA_DIR={self.target}\n"
        )

    def test_relative_path_is_inside_the_project(self):
        self.make_source()

        output = self.run_command("private/data")

        self.assertIn(f"Moved {self.source} to {self.root / 'private' / 'data'}.", output)

    def test_setting_from_the_process_environment_is_not_written(self):
        os.environ["INJA_RELEASE_DATA_DIR"] = "inja_release_data"
        self.make_source()

        output = self.run_command(str(self.target))

        self.assertIn("comes from the process environment", output)
        self.assertIn(f"set it to {self.target} there", output)
        self.assertFalse(self.env_path.exists())
        self.assertTrue(self.target.is_dir())

    def test_env_symlink_is_refused_and_the_folder_stays_moved(self):
        real_env = Path(self._outside.name) / "real.env"
        real_env.write_text("DEBUG=false\n", encoding="utf-8")
        self.env_path.symlink_to(real_env)
        self.make_source()

        with self.assertRaisesRegex(CommandError, "Could not update .*symbolic link"):
            self.run_command(str(self.target))

        self.assertTrue((self.target / "state" / "queue.json").is_file())
        self.assertFalse(self.source.exists())
        self.assertEqual(real_env.read_text(encoding="utf-8"), "DEBUG=false\n")

    def test_nothing_to_move_still_sets_env(self):
        output = self.run_command(str(self.target))

        self.assertIn(f"Nothing to move: {self.source} does not exist.", output)
        self.assertIn(f"INJA_RELEASE_DATA_DIR={self.target}", self.env_path.read_text(encoding="utf-8"))
        self.assertFalse(self.target.exists())

    def test_refuses_unsafe_or_busy_targets(self):
        self.make_source()
        (self.root / "templates").mkdir()
        (self.root / "templates" / "base.html").write_text("x", encoding="utf-8")
        cases = [
            (str(self.root), "not the project folder"),
            (str(self.root.parent), "one of its parents"),
            ("templates", "already holds other files"),
            (".git/data", "inside the .git folder"),
            ("inja_release_data", "already"),
        ]
        for path, message in cases:
            with self.subTest(path=path):
                with self.assertRaisesRegex(CommandError, message):
                    self.run_command(path)
        with override_settings(MEDIA_ROOT=str(self.root / "media")):
            with self.assertRaisesRegex(CommandError, r"web server serves \(MEDIA_ROOT\)"):
                self.run_command("media/data")
        (self.source / "state" / "queue.json").write_text('["delivery-1"]', encoding="utf-8")
        with self.assertRaisesRegex(CommandError, "queued or running"):
            self.run_command(str(self.target))

        self.assertTrue(self.source.is_dir())
        self.assertFalse(self.target.exists())
        self.assertFalse(self.env_path.exists())


class EnvironmentFileTests(ProjectDirMixin, SimpleTestCase):
    """setting_source and write_env_values."""

    def setUp(self):
        super().setUp()
        self._sources = patch.object(environment, "_from_dotenv", set())
        self._sources.start()
        self.addCleanup(self._sources.stop)
        self.env_path = self.project / ".env"

    def test_setting_source(self):
        self.env_path.write_text("INJA_RELEASE_BRANCH=dev\n", encoding="utf-8")
        os.environ["INJA_RELEASE_RUNNER"] = "external"

        environment.load_environment(self.project)

        self.assertEqual(environment.setting_source("INJA_RELEASE_BRANCH"), "dotenv")
        self.assertEqual(environment.setting_source("INJA_RELEASE_RUNNER"), "process")
        self.assertIsNone(environment.setting_source("INJA_RELEASE_DATA_DIR"))

    def test_appends_a_missing_name(self):
        """A last line without a line ending gets one first."""
        self.env_path.write_text("DEBUG=false", encoding="utf-8")
        os.chmod(self.env_path, 0o640)

        environment.write_env_values(self.env_path, {"INJA_RELEASE_DATA_DIR": "/data"})

        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"), "DEBUG=false\nINJA_RELEASE_DATA_DIR=/data\n"
        )
        self.assertEqual(self.env_path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(os.environ["INJA_RELEASE_DATA_DIR"], "/data")
        self.assertEqual(environment.setting_source("INJA_RELEASE_DATA_DIR"), "dotenv")

    def test_changes_only_the_value_of_the_line_that_counts(self):
        """With the name twice, the last line is the one python-dotenv reads."""
        self.env_path.write_text(
            "# INJA_RELEASE_DATA_DIR=comment\nINJA_RELEASE_DATA_DIR=a\nX=1\n"
            "export INJA_RELEASE_DATA_DIR = b\n",
            encoding="utf-8",
        )
        os.chmod(self.env_path, 0o640)

        environment.write_env_values(self.env_path, {"INJA_RELEASE_DATA_DIR": "/data"})

        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "# INJA_RELEASE_DATA_DIR=comment\nINJA_RELEASE_DATA_DIR=a\nX=1\n"
            "export INJA_RELEASE_DATA_DIR = /data\n",
        )
        self.assertEqual(self.env_path.stat().st_mode & 0o777, 0o640)
        self.assertFalse((self.project / ".env.tmp").exists())
        os.environ.pop("INJA_RELEASE_DATA_DIR")
        environment.load_environment(self.project)
        self.assertEqual(os.environ["INJA_RELEASE_DATA_DIR"], "/data")

    def test_sets_several_values_at_once(self):
        """Present names change in place; missing ones follow the header at the end."""
        self.env_path.write_text("DEBUG=false\nINJA_RELEASE_BRANCH=main\n", encoding="utf-8")
        os.environ["INJA_RELEASE_RUNNER"] = "thread"  # from the process

        environment.write_env_values(
            self.env_path,
            {"INJA_RELEASE_BRANCH": "prod", "INJA_RELEASE_LOG_KEEP": "9", "INJA_RELEASE_RUNNER": "external"},
            header="# Inja Release configuration",
        )

        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "DEBUG=false\nINJA_RELEASE_BRANCH=prod\n\n# Inja Release configuration\n"
            "INJA_RELEASE_LOG_KEEP=9\nINJA_RELEASE_RUNNER=external\n",
        )
        self.assertEqual(os.environ["INJA_RELEASE_BRANCH"], "prod")
        # The process environment keeps winning in this process too.
        self.assertEqual(os.environ["INJA_RELEASE_RUNNER"], "thread")

    def test_failed_write_leaves_the_file_as_it_was(self):
        content = "INJA_RELEASE_DATA_DIR=a\n"
        self.env_path.write_text(content, encoding="utf-8")

        with patch("inja_release.environment.os.replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                environment.write_env_values(self.env_path, {"INJA_RELEASE_DATA_DIR": "/data"})

        self.assertEqual(self.env_path.read_text(encoding="utf-8"), content)
        self.assertFalse((self.project / ".env.tmp").exists())


class ReleaseNoticeTests(ProjectDirMixin, TestCase):
    environment = {}

    def setUp(self):
        super().setUp()
        notice_module._cache["key"] = None
        self.write_changelog(
            [
                {"version": "1.2.0", "title": "Newest", "show_popup": True,
                 "changes": [{"type": "new", "text": "Reports"}]},
                {"version": "1.1.0", "title": "Quiet", "show_popup": False,
                 "changes": [{"type": "fixed", "text": "Typo"}]},
                {"version": "1.0.0", "title": "First", "show_popup": True,
                 "changes": [{"type": "improved", "text": "Speed"}]},
            ]
        )
        self.factory = RequestFactory()

    def write_changelog(self, releases):
        data = {"format": 1, "labels": {"title": "What is new"}, "releases": releases}
        (self.project / "changelog.json").write_text(json.dumps(data), encoding="utf-8")
        notice_module._cache["key"] = None

    def context_for(self, user):
        request = self.factory.get("/")
        request.user = user
        return notice_context(request)

    def make_user(self, name="user"):
        return get_user_model().objects.create_user(name, password="x")

    def test_new_user_sees_nothing(self):
        user = self.make_user()

        self.assertEqual(NoticeSeen.objects.get(user=user).version, "1.2.0")
        self.assertEqual(self.context_for(user), {})

    def test_user_without_a_record_sees_the_latest_release_once(self):
        user = self.make_user()
        NoticeSeen.objects.all().delete()

        notice = self.context_for(user)["inja_release_notice"]

        self.assertEqual([r["version"] for r in notice["releases"]], ["1.2.0"])
        self.assertEqual(notice["labels"]["title"], "What is new")
        self.assertEqual(notice["seen_url"], "/inja-release/notice/seen/")

    def test_all_unseen_popup_releases_newest_first(self):
        user = self.make_user()
        NoticeSeen.objects.filter(user=user).update(version="0.9.0")

        notice = self.context_for(user)["inja_release_notice"]

        self.assertEqual([r["version"] for r in notice["releases"]], ["1.2.0", "1.0.0"])

    def test_seen_view_records_the_latest_release(self):
        user = self.make_user()
        NoticeSeen.objects.filter(user=user).update(version="1.0.0")
        self.client.force_login(user)

        response = self.client.post("/inja-release/notice/seen/")

        self.assertEqual(response.json()["version"], "1.2.0")
        self.assertEqual(NoticeSeen.objects.get(user=user).version, "1.2.0")
        self.assertEqual(self.context_for(user), {})

    def test_missing_or_invalid_changelog_shows_nothing(self):
        user = self.make_user()
        NoticeSeen.objects.all().delete()
        (self.project / "changelog.json").write_text("{broken", encoding="utf-8")
        notice_module._cache["key"] = None

        with self.assertLogs("inja_release.notice", "WARNING"):
            self.assertEqual(self.context_for(user), {})
        (self.project / "changelog.json").unlink()
        notice_module._cache["key"] = None
        self.assertEqual(self.context_for(user), {})

    def test_default_template_renders_the_releases(self):
        user = self.make_user()
        NoticeSeen.objects.filter(user=user).update(version="0.9.0")
        context = self.context_for(user)

        html = render_to_string("inja_release/notice.html", context)

        self.assertIn("What is new", html)
        self.assertIn("1.2.0", html)
        self.assertIn("1.0.0", html)
        self.assertNotIn("Quiet", html)
        # escapejs writes "-" as \u002D inside the script.
        self.assertIn("/inja\\u002Drelease/notice/seen/", html)
        self.assertEqual(render_to_string("inja_release/notice.html", {}).strip(), "")


class UpdateServiceCheckIntervalTests(TestCase):
    """check_for_updates honours check_interval before calling the update URL."""

    def setUp(self):
        self.now = timezone.now()
        self.settings = UpdateSettings.get_settings()
        self.settings.update_url = "https://updates.example.com/latest.json"
        self.settings.check_interval = 60
        self.settings.latest_version = "1.0.0"
        self.settings.save()

    def check(self, minutes_ago):
        self.settings.last_check = self.now - timedelta(minutes=minutes_ago)
        self.settings.save()
        return UpdateService().check_for_updates(force=False)

    def test_recent_check_returns_saved_result_without_request(self):
        """A check inside the interval returns the saved values and sends nothing."""
        with patch("inja_release.services.requests.get") as get:
            result = self.check(minutes_ago=5)
        get.assert_not_called()
        self.assertEqual(result["latest_version"], "1.0.0")
        self.assertEqual(result["updates"], [])

    def test_old_check_calls_update_url(self):
        """A check after the interval asks the update URL again."""
        with patch("inja_release.services.requests.get", side_effect=RuntimeError("network")) as get:
            try:
                self.check(minutes_ago=120)
            except Exception:
                pass
        get.assert_called_once()


@override_settings(ROOT_URLCONF=(path("apply/", apply_update),))
class LegacyApplyCsrfTests(TestCase):
    """The legacy apply view needs a CSRF token."""

    def setUp(self):
        user = get_user_model().objects.create_user("staff", password="x", is_staff=True)
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(user)

    def post(self, **headers):
        with patch("inja_release.views.UpdateService") as service:
            service.return_value.apply_update.return_value = Mock(id=1)
            response = self.client.post(
                "/apply/", '{"version": "1.1.0"}', content_type="text/plain", headers=headers
            )
        return response, service.return_value.apply_update

    def test_post_without_token_is_refused(self):
        """A staff session alone gets 403 and nothing is applied."""
        response, apply = self.post()
        self.assertEqual(response.status_code, 403)
        apply.assert_not_called()

    def test_post_with_token_is_applied(self):
        """The same request with a valid token reaches the service."""
        token = "a" * 32
        self.client.cookies["csrftoken"] = token
        response, apply = self.post(**{"X-CSRFToken": token})
        self.assertEqual(response.status_code, 200)
        apply.assert_called_once()


class LegacyChangeMixin(ProjectDirMixin):
    """Applies single changes of a legacy update to a temporary project."""

    def setUp(self):
        super().setUp()
        self.history = UpdateHistory.objects.create(
            version="1.1.0", update_type="manual", status="in_progress", started_at=timezone.now()
        )

    def apply(self, **change):
        UpdateService()._apply_change(change, self.history)

    def assert_refused(self, message, **change):
        with self.assertRaisesMessage(UpdateError, message):
            self.apply(**change)
        log = UpdateLog.objects.latest("id")
        self.assertEqual(log.status, "error")
        self.assertIn(message, log.message)


class LegacyPathTests(LegacyChangeMixin, TestCase):
    """Paths of the update JSON stay inside the project."""

    def setUp(self):
        super().setUp()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.outside = Path(outside.name)
        (self.outside / "keep.py").write_text("raise SystemExit(1)")
        (self.project / "link").symlink_to(self.outside)
        scripts = self.project / "updates" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "link").symlink_to(self.outside)
        (self.project / "manage.py").write_text("")

    def bad_paths(self):
        up = f"../{self.outside.name}"
        return [str(self.outside), up, f"a/../{up}", "link", "link/keep.py", ".", "", None]

    def test_folder_change_outside_is_refused(self):
        """Neither create nor delete reaches a folder outside the project."""
        for action in ("create", "delete"):
            for path_ in self.bad_paths():
                with self.subTest(action=action, path=path_):
                    self.assert_refused(
                        "Path is outside the project", type="folder", action=action, path=path_
                    )
        self.assertTrue((self.outside / "keep.py").exists())
        self.assertTrue((self.project / "manage.py").exists())

    def test_file_change_outside_is_refused(self):
        """Update and delete are refused before any download."""
        for action in ("update", "delete"):
            for path_ in self.bad_paths():
                with (
                    self.subTest(action=action, path=path_),
                    patch("inja_release.services.requests.get") as get,
                ):
                    self.assert_refused(
                        "Path is outside the project",
                        type="file", action=action, path=path_, download_url="https://e.com/x",
                    )
                    get.assert_not_called()
        self.assertTrue((self.outside / "keep.py").exists())

    def test_script_outside_scripts_folder_is_refused(self):
        """Only files under updates/scripts run."""
        with patch("inja_release.services.subprocess.run") as run:
            for path_ in [*self.bad_paths(), "../../manage.py"]:
                with self.subTest(path=path_):
                    self.assert_refused("Path is outside the project", type="script", file=path_)
        run.assert_not_called()

    def test_paths_inside_work(self):
        """Folders are created and deleted, files deleted and scripts run inside the project."""
        self.apply(type="folder", action="create", path="media/new")
        self.assertTrue((self.project / "media" / "new").is_dir())
        self.apply(type="folder", action="delete", path="media", backup=True)
        self.assertFalse((self.project / "media").exists())
        self.apply(type="file", action="delete", path="manage.py", backup=True)
        self.assertFalse((self.project / "manage.py").exists())
        (self.project / "updates" / "scripts" / "ok.py").write_text("open('done', 'w').close()")
        self.apply(type="script", file="ok.py")
        self.assertTrue((self.project / "done").exists())

    def test_missing_script_is_reported(self):
        """A script that does not exist is logged as an error."""
        with self.assertRaises(FileNotFoundError):
            self.apply(type="script", file="none.py")
        self.assertEqual(UpdateLog.objects.latest("id").status, "error")


def https_response(content=b"", url="https://example.com/x", history=()):
    """A requests response double."""
    return Mock(
        content=content, url=url, history=list(history), json=lambda: json.loads(content)
    )


class LegacyHttpsTests(LegacyChangeMixin, TestCase):
    """The update JSON and its files are only read over https."""

    def test_update_url_field_accepts_only_https(self):
        """The model refuses http and accepts https."""
        update_settings = UpdateSettings.get_settings()
        update_settings.update_url = "http://example.com/latest.json"
        with self.assertRaises(ValidationError) as raised:
            update_settings.clean_fields()
        self.assertEqual(list(raised.exception.message_dict), ["update_url"])
        update_settings.update_url = "https://example.com/latest.json"
        update_settings.clean_fields()

    def test_saved_http_update_url_is_refused(self):
        """An http address saved before this rule is refused when used."""
        UpdateSettings.get_settings()
        UpdateSettings.objects.update(update_url="http://example.com/latest.json")
        message = "Only https URLs are allowed: http://example.com/latest.json"
        with patch("inja_release.services.requests.get") as get:
            with self.assertRaisesMessage(UpdateCheckError, message):
                UpdateService().check_for_updates(force=True)
            with self.assertRaisesMessage(UpdateError, message):
                UpdateService().apply_update("1.1.0")
        get.assert_not_called()

    def test_http_download_is_refused(self):
        """An http download_url is refused without a request."""
        with patch("inja_release.services.requests.get") as get:
            self.assert_refused(
                "Only https URLs are allowed: http://example.com/x",
                type="file", path="a.py", sha256="0" * 64, download_url="http://example.com/x",
            )
        get.assert_not_called()
        self.assertFalse((self.project / "a.py").exists())

    def test_redirect_through_http_is_refused(self):
        """A redirect that passes through http is refused, even if it ends on https."""
        step = Mock(url="http://example.com/x")
        for response in (https_response(url=step.url), https_response(history=[step])):
            with self.subTest(url=response.url), patch(
                "inja_release.services.requests.get", return_value=response
            ):
                self.assert_refused(
                    "Only https URLs are allowed",
                    type="file", path="a.py", sha256=hashlib.sha256(b"").hexdigest(),
                    download_url="https://example.com/x",
                )
        self.assertFalse((self.project / "a.py").exists())


class LegacyChecksumTests(LegacyChangeMixin, TestCase):
    """A downloaded file is written only when its sha256 matches."""

    content = b"new"
    sha256 = hashlib.sha256(content).hexdigest()

    def setUp(self):
        super().setUp()
        self.file = self.project / "a.py"
        self.file.write_bytes(b"old")
        get = patch(
            "inja_release.services.requests.get", return_value=https_response(self.content)
        )
        self.get = get.start()
        self.addCleanup(get.stop)
        self.change = {
            "type": "file", "path": "a.py", "download_url": "https://example.com/x", "backup": True
        }

    def assert_unchanged(self):
        self.assertEqual(self.file.read_bytes(), b"old")
        self.assertFalse((self.project / "backups").exists())

    def test_missing_sha256_is_refused(self):
        """Without a checksum nothing is downloaded or changed."""
        for sha256 in (None, ""):
            with self.subTest(sha256=sha256):
                self.assert_refused("Missing sha256 for a.py", **self.change, sha256=sha256)
        self.get.assert_not_called()
        self.assert_unchanged()

    def test_wrong_sha256_is_refused(self):
        """A checksum that differs leaves the file as it was."""
        for sha256 in ("0" * 64, "junk", self.sha256[:-1], 5):
            with self.subTest(sha256=sha256):
                self.assert_refused("sha256 mismatch for a.py", **self.change, sha256=sha256)
        self.assert_unchanged()

    def test_failed_download_changes_nothing(self):
        """A download error leaves the file as it was."""
        self.get.return_value.raise_for_status.side_effect = RuntimeError("500")
        with self.assertRaises(RuntimeError):
            self.apply(**self.change, sha256=self.sha256)
        self.assert_unchanged()

    def test_matching_sha256_updates_the_file(self):
        """The file is backed up and replaced, whatever the case of the checksum."""
        self.apply(**self.change, sha256=self.sha256.upper())
        self.assertEqual(self.file.read_bytes(), b"new")
        backup = self.project / "backups" / f"update_{self.history.id}" / "a.py"
        self.assertEqual(backup.read_bytes(), b"old")
