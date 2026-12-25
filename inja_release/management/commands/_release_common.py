"""Shared setup for the release management commands.

Django does not list modules whose names start with an underscore as
commands, so this file is only a helper.
"""

from pathlib import Path
import sys

from django.conf import settings
from django.core.management.base import CommandError

from inja_release.environment import env_value, load_environment, optional_env_value
from inja_release.release import ReleaseConfig, ReleaseError


def project_dir() -> Path:
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd())).expanduser()
    load_environment(base_dir)
    directory = Path(env_value("INJA_RELEASE_PROJECT_DIR", ".")).expanduser()
    if not directory.is_absolute():
        directory = base_dir / directory
    return directory.resolve()


def _default_version_file(root: Path) -> str:
    module = sys.modules.get(settings.SETTINGS_MODULE)
    module_file = getattr(module, "__file__", None)
    if not module_file:
        raise CommandError(
            "Could not find the settings file. Set INJA_RELEASE_VERSION_FILE "
            "to the file that contains the version."
        )
    try:
        return str(Path(module_file).resolve().relative_to(root))
    except ValueError:
        raise CommandError(
            "The settings file is outside the project directory. Set "
            "INJA_RELEASE_VERSION_FILE to the file that contains the version."
        ) from None


def release_config() -> ReleaseConfig:
    root = project_dir()
    version_file = env_value("INJA_RELEASE_VERSION_FILE", "") or _default_version_file(root)
    try:
        return ReleaseConfig(
            project_dir=root,
            version_file=version_file,
            remote=env_value("INJA_RELEASE_REMOTE", "origin"),
            development_branch=env_value("INJA_RELEASE_DEVELOPMENT_BRANCH", "dev"),
            production_branch=env_value("INJA_RELEASE_BRANCH", "main"),
            tag_prefix=env_value("INJA_RELEASE_TAG_PREFIX", "v"),
            version_variable=env_value("INJA_RELEASE_VERSION_VARIABLE", "APP_VERSION"),
            changelog_json=env_value("INJA_RELEASE_CHANGELOG_JSON", "changelog.json"),
            changelog_file=optional_env_value(
                "INJA_RELEASE_CHANGELOG_FILE", "CHANGELOG.md"
            ),
        )
    except ReleaseError as exc:
        raise CommandError(str(exc)) from exc
