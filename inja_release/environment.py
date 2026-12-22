"""Environment-variable helpers shared by Django integration points."""

import logging
import os
from pathlib import Path
import re
import warnings

from dotenv import load_dotenv

# The package was called inja_update; its settings had this prefix.
OLD_PREFIX = "INJA_UPDATE_"
NEW_PREFIX = "INJA_RELEASE_"

logger = logging.getLogger("inja_release")
_warned_old_names = False
# Names that were set from .env, not by the process environment.
_from_dotenv = set()
# One "NAME=" line of a .env file, with an optional "export ".
ENV_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*")


def load_environment(project_dir=None):
    root = Path(project_dir or Path.cwd()).expanduser()
    before = set(os.environ)
    load_dotenv(dotenv_path=root / ".env", override=False)
    adopt_old_names()
    # A name copied from an old name counts as .env too: a value written to
    # .env under the new name wins over the old name at the next start.
    _from_dotenv.update(set(os.environ) - before)


def setting_source(name):
    """Where a setting comes from: "process", "dotenv", or None when unset.

    The process environment (systemd, a control panel, Docker) wins over
    .env, so a value written to .env has no effect while it is set there.
    """

    if name not in os.environ:
        return None
    return "dotenv" if name in _from_dotenv else "process"


def write_env_values(path, values, header=None):
    """Set each ``name=value`` of ``values`` in the .env file at ``path``.

    For a name already in the file only the value of its last line changes
    (python-dotenv reads the last one); the other names are added at the
    end, after ``header`` (a comment line) when given. Every other line, the
    line endings, the file's mode and its owner stay as they were. The file
    is replaced atomically, or created with mode 0o600. Refuses a symbolic
    link. Raises OSError.
    """

    path = Path(path)
    if path.is_symlink():
        raise OSError("Refusing to edit a symbolic link for the project's .env file")
    existing = ""
    if path.exists():
        # newline="" keeps \r\n line endings as they are.
        with path.open(encoding="utf-8", newline="") as stream:
            existing = stream.read()
    newline = "\r\n" if "\r\n" in existing else "\n"
    lines = existing.splitlines(keepends=True)
    missing = dict(values)
    for index in reversed(range(len(lines))):
        match = ENV_ASSIGNMENT.match(lines[index])
        if match and match.group(1) in missing:
            line = lines[index]
            ending = line[len(line.rstrip("\r\n")):]
            # Keeps "export " and the spacing before the value.
            lines[index] = f"{line[:match.end()]}{missing.pop(match.group(1))}{ending}"
    if missing:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        if header:
            if lines:
                lines.append(newline)
            lines.append(header + newline)
        lines.extend(f"{name}={value}{newline}" for name, value in missing.items())

    if not path.exists():
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write("".join(lines))
    else:
        current = path.stat()
        temporary = path.with_name(path.name + ".tmp")
        descriptor = os.open(
            str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
                stream.write("".join(lines))
            os.chmod(temporary, current.st_mode & 0o777)
            written = temporary.stat()
            # Run as root, the new file would belong to root, and the
            # application could no longer read it.
            if (written.st_uid, written.st_gid) != (current.st_uid, current.st_gid):
                os.chown(temporary, current.st_uid, current.st_gid)
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise
    for name, value in values.items():
        # The process environment still wins over .env at the next start.
        if setting_source(name) != "process":
            os.environ[name] = value
            _from_dotenv.add(name)


def adopt_old_names():
    """Read settings still named INJA_UPDATE_* when the new name is not set.

    Warns once per process, listing the old names to rename.
    """

    global _warned_old_names
    old_names = sorted(name for name in os.environ if name.startswith(OLD_PREFIX))
    for name in old_names:
        new_name = NEW_PREFIX + name[len(OLD_PREFIX):]
        if new_name not in os.environ:
            os.environ[new_name] = os.environ[name]
    if old_names and not _warned_old_names:
        _warned_old_names = True
        message = (
            "inja_release: settings with the old INJA_UPDATE_ prefix are still "
            "read but will stop working in a later version; rename them to "
            "INJA_RELEASE_*: " + ", ".join(old_names)
        )
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        logger.warning(message)


def env_value(name, default):
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def optional_env_value(name, default):
    if name not in os.environ:
        return default
    value = os.environ[name].strip()
    return value or None


def env_bool(name, default):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default

    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def env_int(name, default):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
