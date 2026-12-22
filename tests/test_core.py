import hashlib
import hmac
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from inja_release.deployment.core import (
    DeploymentConfig,
    GitHubDeploymentService,
    WebhookAuthenticationError,
    WebhookIgnored,
    WebhookPayloadError,
    validate_github_push,
)
from inja_release.initializer import initialize_project


class GitHubWebhookValidationTests(unittest.TestCase):
    secret = "test-secret"
    payload = json.dumps(
        {"ref": "refs/heads/main", "after": "a" * 40}
    ).encode("utf-8")

    def headers(self, body=None, event="push"):
        body = self.payload if body is None else body
        signature = hmac.new(
            self.secret.encode("utf-8"), body, hashlib.sha256
        ).hexdigest()
        return {
            "X-Hub-Signature-256": f"sha256={signature}",
            "X-GitHub-Event": event,
        }

    def test_accepts_signed_push_to_configured_branch(self):
        result = validate_github_push(
            self.headers(), self.payload, self.secret, "main"
        )

        self.assertEqual(result["ref"], "refs/heads/main")

    def test_rejects_invalid_signature(self):
        headers = self.headers()
        headers["X-Hub-Signature-256"] = "sha256=invalid"

        with self.assertRaises(WebhookAuthenticationError):
            validate_github_push(headers, self.payload, self.secret, "main")

    def test_ignores_other_events_and_branches(self):
        with self.assertRaises(WebhookIgnored):
            validate_github_push(
                self.headers(event="issues"), self.payload, self.secret, "main"
            )

        other_branch = json.dumps(
            {"ref": "refs/heads/dev", "after": "b" * 40}
        ).encode("utf-8")
        with self.assertRaises(WebhookIgnored):
            validate_github_push(
                self.headers(body=other_branch),
                other_branch,
                self.secret,
                "main",
            )

    def test_rejects_invalid_json(self):
        body = b"{invalid"
        with self.assertRaises(WebhookPayloadError):
            validate_github_push(
                self.headers(body=body), body, self.secret, "main"
            )

    def test_rejects_oversized_payload(self):
        body = b"x" * (1024 * 1024 + 1)
        with self.assertRaises(WebhookPayloadError):
            validate_github_push(
                self.headers(body=body), body, self.secret, "main"
            )


class ProjectInitializerTests(unittest.TestCase):
    def test_init_preserves_env_values_and_adds_url_route_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            settings_dir = project / "sample_project"
            settings_dir.mkdir()
            (project / "manage.py").write_text(
                "import os\n"
                "os.environ.setdefault("
                "'DJANGO_SETTINGS_MODULE', 'sample_project.settings')\n",
                encoding="utf-8",
            )
            settings_file = settings_dir / "settings.py"
            settings_file.write_text(
                "ROOT_URLCONF = 'sample_project.urls'\n",
                encoding="utf-8",
            )
            urls_file = settings_dir / "urls.py"
            original_urls = (
                "from django.urls import path\n"
                "urlpatterns = [\n"
                "    path('health/', health_check),\n"
                "]\n"
            )
            urls_file.write_text(original_urls, encoding="utf-8")
            env_file = project / ".env"
            env_file.write_text(
                "GITHUB_WEBHOOK_SECRET=keep-this-secret\n"
                "INJA_RELEASE_BRANCH=release\n"
                "DEPLOYMENT_REMOTE=old-remote\n"
                "OTHER_SETTING=keep-this-too\n",
                encoding="utf-8",
            )

            # init also sets what it writes in os.environ; keep it out of other tests.
            with patch.dict("os.environ", {}, clear=False):
                first_result = initialize_project(project)
                initialized_env = env_file.read_text(encoding="utf-8")
                initialized_urls = urls_file.read_text(encoding="utf-8")
                second_result = initialize_project(project)

            # 33 settings, minus the two the .env file already has.
            self.assertEqual(first_result["added_variables"], 31)
            self.assertTrue(first_result["route_added"])
            self.assertIn(
                "GITHUB_WEBHOOK_SECRET=keep-this-secret", initialized_env
            )
            self.assertIn("INJA_RELEASE_BRANCH=release", initialized_env)
            self.assertIn("INJA_RELEASE_REMOTE=old-remote", initialized_env)
            self.assertIn("OTHER_SETTING=keep-this-too", initialized_env)
            self.assertIn(
                "inja_release.deployment.urls",
                initialized_urls,
            )
            self.assertEqual(second_result["added_variables"], 0)
            self.assertFalse(second_result["route_added"])
            self.assertEqual(
                urls_file.read_text(encoding="utf-8"),
                initialized_urls,
            )
            self.assertEqual(
                settings_file.read_text(encoding="utf-8"),
                "ROOT_URLCONF = 'sample_project.urls'\n",
            )


    def test_init_keeps_the_env_file_as_it_was(self):
        """Lines, \\r\\n endings and the mode stay; a repeated name uses its last line."""
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "manage.py").write_text(
                "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'site_settings')\n",
                encoding="utf-8",
            )
            (project / "site_settings.py").write_text("ROOT_URLCONF = 'site_urls'\n", encoding="utf-8")
            (project / "site_urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
            env_file = project / ".env"
            original = b"SECRET_KEY=x\r\nDEPLOYMENT_REMOTE=first\r\nDEPLOYMENT_REMOTE=last"
            env_file.write_bytes(original)
            env_file.chmod(0o640)

            with patch.dict("os.environ", {}, clear=False):
                initialize_project(project)

            content = env_file.read_bytes()
            self.assertTrue(content.startswith(original + b"\r\n\r\n# Inja Release configuration\r\n"))
            self.assertNotIn(b"\n", content.replace(b"\r\n", b""))
            self.assertIn(b"\r\nINJA_RELEASE_REMOTE=last\r\n", content)
            self.assertEqual(content.count(b"INJA_RELEASE_REMOTE="), 1)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o640)


class DeploymentRunnerTests(unittest.TestCase):
    def test_rejects_dependency_paths_outside_project(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                DeploymentConfig(
                    project_dir=directory,
                    webhook_secret="test-secret",
                    requirements_file="../requirements.txt",
                )

    def test_installs_dependencies_only_when_dependency_paths_change(self):
        with tempfile.TemporaryDirectory() as directory:
            config = DeploymentConfig(
                project_dir=directory,
                webhook_secret="test-secret",
                restart_file="tmp/restart.txt",
            )
            service = GitHubDeploymentService(config)
            old, new = "b" * 40, "a" * 40
            outputs = iter(
                [
                    subprocess.CompletedProcess([], 0, old + "\n", ""),  # rev-parse HEAD
                    subprocess.CompletedProcess([], 0, "", ""),  # fetch
                    subprocess.CompletedProcess([], 0, new + "\n", ""),  # FETCH_HEAD
                    subprocess.CompletedProcess([], 0, "", ""),  # cat-file
                    subprocess.CompletedProcess([], 1, "", ""),  # not an ancestor
                    subprocess.CompletedProcess([], 0, "", ""),  # merge --ff-only
                    subprocess.CompletedProcess([], 0, new + "\n", ""),  # rev-parse HEAD
                    subprocess.CompletedProcess([], 0, "requirements.txt\n", ""),  # diff
                    subprocess.CompletedProcess([], 0, "", ""),  # pip
                    subprocess.CompletedProcess([], 0, "[X]  app.0001\n", ""),  # showmigrations
                    subprocess.CompletedProcess([], 0, "", ""),  # collectstatic
                ]
            )
            with patch(
                "inja_release.deployment.core.subprocess.run",
                side_effect=lambda *args, **kwargs: next(outputs),
            ) as run:
                result = service.deploy()

            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(result.state, "succeeded")
            self.assertTrue(result.dependencies_installed)
            self.assertEqual(commands[9][-2:], ["showmigrations", "--plan"])
            self.assertNotIn("migrate", [command[-2] for command in commands])
            self.assertIn("pip", commands[8])
            self.assertEqual(commands[-1][-2:], ["collectstatic", "--noinput"])
            self.assertTrue(
                all(
                    call.kwargs.get("shell") is not True
                    for call in run.call_args_list
                )
            )
            self.assertTrue(Path(directory, "tmp", "restart.txt").exists())
