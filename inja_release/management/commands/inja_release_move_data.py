from dataclasses import replace
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from inja_release.deployment.core import DeploymentError, move_data_dir
from inja_release.deployment.django_config import (
    base_dir,
    check_served_folders,
    deployment_config,
)
from inja_release.environment import setting_source, write_env_values

SETTING = "INJA_RELEASE_DATA_DIR"


class Command(BaseCommand):
    help = (
        "Move the data folder (queue, state, logs and database backups) to a "
        "new or empty folder and set INJA_RELEASE_DATA_DIR in .env."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "path",
            help="The new data folder: an absolute path, or relative to the project folder.",
        )

    def handle(self, *args, **options):
        try:
            config = deployment_config()
            # The same checks as the INJA_RELEASE_DATA_DIR setting.
            target = Path(replace(config, data_dir=options["path"]).data_dir)
            check_served_folders(target)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        source = Path(config.data_dir)
        if target == source:
            raise CommandError(f"The data folder is already {target}.")

        if source.is_dir():
            try:
                move_data_dir(source, target)
            except DeploymentError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"Moved {source} to {target}.")
        else:
            self.stdout.write(
                f"Nothing to move: {source} does not exist. Set {SETTING}={target} "
                "in .env and restart the application."
            )

        self.stdout.write(self._update_env(target))
        self.stdout.write(
            "Restart the application (and the worker, if INJA_RELEASE_RUNNER=external)."
        )

    def _update_env(self, target):
        if setting_source(SETTING) == "process":
            return (
                f"{SETTING} comes from the process environment, which overrides "
                f".env; set it to {target} there (for example in the systemd unit)."
            )
        env_path = base_dir() / ".env"
        created = not env_path.exists()
        try:
            write_env_values(env_path, {SETTING: str(target)})
        except OSError as exc:
            raise CommandError(
                f"Could not update {env_path}: {exc}. Set {SETTING}={target} yourself."
            ) from exc
        verb = "Created" if created else "Updated"
        return f"{verb} {env_path}: {SETTING}={target}"
