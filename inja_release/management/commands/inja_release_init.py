from django.core.management.base import BaseCommand, CommandError

from inja_release.initializer import InitializationError, initialize_project

from ._release_common import project_dir


class Command(BaseCommand):
    help = (
        "Add the missing Inja Release settings to .env and the webhook route "
        "to the root URL configuration."
    )

    def handle(self, *args, **options):
        try:
            result = initialize_project(project_dir())
        except InitializationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"Added {result['added_variables']} missing variable(s) "
            f"to {result['environment_file']}."
        )
        if result["route_added"]:
            self.stdout.write(f"Added the webhook route to {result['urlconf_file']}.")
        else:
            self.stdout.write("The webhook route is already included.")
