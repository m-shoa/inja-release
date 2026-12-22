from django.core.management.base import BaseCommand, CommandError

from inja_release.changelog import ChangelogError
from inja_release.release import ReleaseError, prepare

from ._release_common import release_config


class Command(BaseCommand):
    help = (
        "Show the commits since the latest release tag and a draft entry "
        "for changelog.json."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "release_version",
            nargs="?",
            metavar="version",
            help="Version for the draft entry (default: the next patch version).",
        )
        parser.add_argument(
            "--write",
            action="store_true",
            help="Add the draft entry to the top of changelog.json instead of printing it.",
        )

    def handle(self, *args, **options):
        try:
            prepare(
                release_config(),
                self.stdout.write,
                version=options["release_version"],
                write=options["write"],
            )
        except (ReleaseError, ChangelogError) as exc:
            raise CommandError(str(exc)) from exc
