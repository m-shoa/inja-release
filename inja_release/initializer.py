"""Initialize Inja Release in a Django project."""

import ast
import os
from pathlib import Path

from .environment import NEW_PREFIX, OLD_PREFIX, ENV_ASSIGNMENT, write_env_values


ENV_DEFAULTS = (
    # GitHub webhook
    ("GITHUB_WEBHOOK_SECRET", ""),
    ("INJA_RELEASE_WEBHOOK_PATH", "api/github-deploy-webhook/"),
    # Project and Git
    ("INJA_RELEASE_PROJECT_DIR", "."),
    ("INJA_RELEASE_BRANCH", "main"),
    ("INJA_RELEASE_DEVELOPMENT_BRANCH", "dev"),
    ("INJA_RELEASE_REMOTE", "origin"),
    # How deployments run
    ("INJA_RELEASE_RUNNER", "thread"),
    ("INJA_RELEASE_PYTHON_EXECUTABLE", ""),
    ("INJA_RELEASE_MANAGE_PY", "manage.py"),
    ("INJA_RELEASE_REQUIREMENTS_FILE", "requirements.txt"),
    ("INJA_RELEASE_PACKAGES_DIRECTORY", "packages"),
    ("INJA_RELEASE_RUN_MIGRATIONS", "true"),
    ("INJA_RELEASE_DB_BACKUP", "true"),
    ("INJA_RELEASE_DB_BACKUP_KEEP", "5"),
    ("INJA_RELEASE_COLLECT_STATIC", "true"),
    ("INJA_RELEASE_EXTRA_MANAGE_COMMANDS", ""),
    ("INJA_RELEASE_RESTART_METHOD", "file"),
    ("INJA_RELEASE_RESTART_FILE", "tmp/restart.txt"),
    ("INJA_RELEASE_RESTART_COMMAND", ""),
    ("INJA_RELEASE_COMMAND_TIMEOUT", "600"),
    # Health check and automatic rollback
    ("INJA_RELEASE_HEALTH_CHECK_URL", ""),
    ("INJA_RELEASE_HEALTH_CHECK_TIMEOUT", "30"),
    ("INJA_RELEASE_HEALTH_CHECK_ATTEMPTS", "5"),
    ("INJA_RELEASE_HEALTH_CHECK_INTERVAL", "1"),
    ("INJA_RELEASE_AUTO_ROLLBACK", "safe"),
    # Data folder: state, logs and backups
    ("INJA_RELEASE_DATA_DIR", "inja_release_data"),
    ("INJA_RELEASE_LOG_KEEP", "50"),
    # Releases (development machine)
    ("INJA_RELEASE_TAG_PREFIX", "v"),
    ("INJA_RELEASE_VERSION_FILE", ""),
    ("INJA_RELEASE_VERSION_VARIABLE", "APP_VERSION"),
    ("INJA_RELEASE_CHANGELOG_JSON", "changelog.json"),
    ("INJA_RELEASE_CHANGELOG_FILE", "CHANGELOG.md"),
    # Legacy update service
    ("INJA_RELEASE_LEGACY_ENABLED", "false"),
)
_LEGACY_ENV_NAMES = {
    "INJA_RELEASE_BRANCH": "DEPLOYMENT_BRANCH",
    "INJA_RELEASE_REMOTE": "DEPLOYMENT_REMOTE",
    "INJA_RELEASE_COMMAND_TIMEOUT": "DEPLOYMENT_COMMAND_TIMEOUT",
}
_URLCONF_IMPORT = (
    "from django.urls import include as _inja_release_include, "
    "path as _inja_release_path"
)
_URLCONF_ROUTE = (
    '_inja_release_path("", '
    '_inja_release_include("inja_release.deployment.urls")),'
)


class InitializationError(RuntimeError):
    """Raised when a project cannot be initialized safely."""


def _read_text(path):
    with path.open("r", encoding="utf-8", newline="") as file:
        return file.read()


def _literal_string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _find_settings_module(manage_file):
    try:
        tree = ast.parse(manage_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        raise InitializationError("Could not read the project's manage.py") from exc

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "setdefault" or len(node.args) < 2:
            continue
        if _literal_string(node.args[0]) == "DJANGO_SETTINGS_MODULE":
            module = _literal_string(node.args[1])
            if module:
                return module
    raise InitializationError(
        "Could not detect DJANGO_SETTINGS_MODULE in manage.py"
    )


def _module_file(project_root, module):
    module_path = project_root.joinpath(*module.split("."))
    for candidate in (
        module_path.with_suffix(".py"),
        module_path / "__init__.py",
    ):
        if candidate.is_file():
            return candidate
    raise InitializationError(f"Could not locate Python module {module}")


def _root_urlconf_module(settings_file):
    search_files = [settings_file]
    search_dir = settings_file.parent
    if settings_file.name == "__init__.py":
        search_files.extend(
            path for path in sorted(search_dir.rglob("*.py"))
            if path != settings_file
        )

    modules = set()
    for path in search_files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if any(
                isinstance(target, ast.Name) and target.id == "ROOT_URLCONF"
                for target in targets
            ):
                value = _literal_string(node.value)
                if value:
                    modules.add(value)

    if len(modules) != 1:
        raise InitializationError(
            "Could not uniquely detect ROOT_URLCONF in the project's settings"
        )
    return modules.pop()


def _find_urlconf(project_root):
    manage_file = project_root / "manage.py"
    if not manage_file.is_file():
        raise InitializationError(
            "Run init from a Django project root containing manage.py"
        )
    settings_module = _find_settings_module(manage_file)
    settings_file = _module_file(project_root, settings_module)
    urlconf_module = _root_urlconf_module(settings_file)
    return _module_file(project_root, urlconf_module)


def _is_urlpatterns_assignment(target):
    return isinstance(target, ast.Name) and target.id == "urlpatterns"


def _add_urlconf_route(urlconf_file):
    source = _read_text(urlconf_file)
    if "inja_release.deployment.urls" in source:
        return source, False

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise InitializationError(
            f"Could not parse {urlconf_file.name}"
        ) from exc

    list_node = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            _is_urlpatterns_assignment(target) for target in node.targets
        ):
            if isinstance(node.value, ast.List):
                list_node = node.value
                break
        if (
            isinstance(node, ast.AnnAssign)
            and _is_urlpatterns_assignment(node.target)
            and isinstance(node.value, ast.List)
        ):
            list_node = node.value
            break
    if list_node is None:
        raise InitializationError(
            "Could not find a list-based urlpatterns in the root URL file"
        )

    lines = source.splitlines(keepends=True)
    line_index = list_node.lineno - 1
    line = lines[line_index]
    opening_bracket = list_node.col_offset
    remainder = line[opening_bracket + 1 :].strip()
    if remainder and not remainder.startswith("#") and remainder != "]":
        raise InitializationError(
            "Please put urlpatterns on multiple lines before running init"
        )

    newline = "\r\n" if "\r\n" in source else "\n"
    indent = line[: len(line) - len(line.lstrip())] + "    "
    if remainder == "]":
        lines[line_index] = line[: opening_bracket + 1] + newline
        lines.insert(line_index + 1, indent + _URLCONF_ROUTE + newline)
        lines.insert(line_index + 2, indent[:-4] + "]" + newline)
    else:
        lines.insert(line_index + 1, indent + _URLCONF_ROUTE + newline)
    lines.insert(line_index, _URLCONF_IMPORT + newline)

    updated = "".join(lines)
    try:
        ast.parse(updated)
    except SyntaxError as exc:
        raise InitializationError(
            "Could not safely add the webhook route to the root URL file"
        ) from exc
    return updated, True


def _former_value(name, default, present_values):
    """The value of a setting under a former name, from .env or the environment."""

    former_names = [_LEGACY_ENV_NAMES.get(name, "")]
    if name.startswith(NEW_PREFIX):
        # The package's own former prefix wins over the older names.
        former_names.insert(0, OLD_PREFIX + name[len(NEW_PREFIX):])
    for former in former_names:
        if former in present_values:
            return present_values[former]
        if former in os.environ:
            return os.environ[former]
    return default


def _append_missing_environment(path):
    if path.is_symlink():
        raise InitializationError(
            "Refusing to edit a symbolic link for the project's .env file"
        )
    existing = _read_text(path) if path.exists() else ""
    present_values = {}
    for line in existing.splitlines():
        match = ENV_ASSIGNMENT.match(line)
        if match:
            # The last line for a name wins, as in python-dotenv.
            present_values[match.group(1)] = line[match.end() :]
    missing = [
        (name, _former_value(name, value, present_values))
        for name, value in ENV_DEFAULTS
        if name not in present_values
    ]
    if not missing:
        return 0
    write_env_values(path, dict(missing), header="# Inja Release configuration")
    return len(missing)


def initialize_project(project_root=None):
    root = Path(project_root or Path.cwd()).expanduser().resolve()
    urlconf_file = _find_urlconf(root)
    if urlconf_file.is_symlink():
        raise InitializationError(
            "Refusing to edit a symbolic link for the root URL configuration"
        )
    updated_urlconf, route_added = _add_urlconf_route(urlconf_file)

    env_path = root / ".env"
    added_variables = _append_missing_environment(env_path)
    if route_added:
        with urlconf_file.open("w", encoding="utf-8", newline="") as file:
            file.write(updated_urlconf)

    return {
        "environment_file": env_path,
        "added_variables": added_variables,
        "urlconf_file": urlconf_file,
        "route_added": route_added,
    }
