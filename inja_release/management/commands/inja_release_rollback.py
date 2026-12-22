from django.core.management.base import BaseCommand, CommandError

from inja_release.release import ReleaseError, rollback

from ._release_common import release_config


class Command(BaseCommand):
    help = (
        "Make the production branch match an earlier release tag exactly. "
        "The development branch keeps its code."
    )

    def add_arguments(self, parser):
        parser.add_argument("version", help="Release to return to, for example 1.4.1.")
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Do not ask for confirmation.",
        )
        parser.add_argument(
            "--accept-migrations",
            action="store_true",
            help="Continue even if migrations were added after that release.",
        )

    def handle(self, *args, **options):
        def confirm(question):
            if options["yes"]:
                return True
            answer = input(f"{question} [y/N]: ")
            return answer.strip().lower() in {"y", "yes"}

        try:
            rollback(
                release_config(),
                options["version"],
                self.stdout.write,
                confirm=confirm,
                accept_migrations=options["accept_migrations"],
            )
        except ReleaseError as exc:
            raise CommandError(str(exc)) from exc
