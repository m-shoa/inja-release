from django.core.management.base import BaseCommand, CommandError

from inja_release.deployment.core import (
    DeploymentError,
    WebhookIgnored,
    WebhookPayloadError,
)

from ._deploy_common import describe, service


class Command(BaseCommand):
    help = (
        "Deploy now, in this process: the latest commit of the configured "
        "branch, or the commit given with --commit. Runs the same steps as "
        "the webhook. Use it on a VPS (for example from a GitHub Actions SSH "
        "step), by hand, or when the webhook is not available."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            help="Full commit SHA to deploy (default: the latest commit of the branch).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Deploy a commit even though it was rolled back automatically before.",
        )

    def handle(self, *args, **options):
        deployer = service()
        try:
            status = deployer.deploy(options["commit"], force=options["force"], pusher="manage.py")
        except (WebhookPayloadError, WebhookIgnored):
            raise CommandError("--commit must be a full 40-character commit SHA") from None
        except DeploymentError as exc:
            raise CommandError(str(exc)) from exc

        for line in describe(status, deployer.data_dir):
            self.stdout.write(line)
        if status.state in {"failed", "rolled_back"}:
            raise CommandError(f"Deployment {status.state}. See the log above.")
        self.stdout.write(self.style.SUCCESS(f"Deployment {status.state}."))
