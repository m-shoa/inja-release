from django.core.management.base import BaseCommand, CommandError

from inja_release.release import ReleaseError, publish_release

from ._release_common import release_config


class Command(BaseCommand):
    help = (
        "Publish a release: update the version on the development branch, "
        "merge it into the production branch and create the release tag."
    )

    def add_arguments(self, parser):
        parser.add_argument("version", help="Version to release, for example 1.4.2.")
        parser.add_argument(
            "-m",
            "--message",
            help='Commit message (default: "Bump version to <tag>").',
        )

    def handle(self, *args, **options):
        try:
            publish_release(
                release_config(),
                options["version"],
                self.stdout.write,
                message=options["message"],
            )
        except ReleaseError as exc:
            raise CommandError(str(exc)) from exc
