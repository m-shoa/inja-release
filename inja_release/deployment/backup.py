"""Database backups taken before migrations run.

The database engine is read from Django's ``DATABASES`` entry:

* MySQL and MariaDB: ``mysqldump --single-transaction``, compressed with gzip.
* PostgreSQL: ``pg_dump --format=custom`` (already compressed).
* SQLite: Python's built-in online backup API.

Passwords never appear on a command line: MySQL reads them from a temporary
option file with mode 0600, PostgreSQL from the ``PGPASSWORD`` environment
variable of the child process only.
"""

from __future__ import annotations

from datetime import datetime
import gzip
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from typing import Any, Callable, List, Mapping, Optional


class BackupError(Exception):
    """Raised when the database could not be backed up."""


Log = Callable[[str], None]


def database_engine(database: Optional[Mapping[str, Any]]) -> str:
    """Return ``mysql``, ``postgresql``, ``sqlite`` or the raw engine name."""

    engine = str((database or {}).get("ENGINE") or "")
    if "mysql" in engine:
        return "mysql"
    if "postgresql" in engine or "postgis" in engine:
        return "postgresql"
    if "sqlite" in engine or "spatialite" in engine:
        return "sqlite"
    return engine


def backup_tool(database: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Return the dump program for the engine, or None when none is needed."""

    engine = database_engine(database)
    if engine == "mysql":
        return shutil.which("mysqldump") or shutil.which("mariadb-dump")
    if engine == "postgresql":
        return shutil.which("pg_dump")
    return None


def backup_database(
    database: Optional[Mapping[str, Any]],
    backups_dir: Path,
    label: str,
    timeout: int,
    log: Log,
) -> Path:
    """Back up the database and return the path of the new backup file."""

    if not database:
        raise BackupError("No database is configured in DATABASES['default']")
    engine = database_engine(database)
    backups_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backups_dir, 0o700)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = _safe_name(str(database.get("NAME") or "database"))
    base = f"{stamp}-{_safe_name(label)}-{name}"

    if engine == "mysql":
        target = backups_dir / f"{base}.sql.gz"
        writer = _backup_mysql
    elif engine == "postgresql":
        target = backups_dir / f"{base}.dump"
        writer = _backup_postgresql
    elif engine == "sqlite":
        target = backups_dir / f"{base}.sqlite3"
        writer = _backup_sqlite
    else:
        raise BackupError(
            f"Automatic backup does not support the database engine {engine!r}. "
            "Back up the database yourself and set INJA_RELEASE_DB_BACKUP=false."
        )

    partial = target.with_name(target.name + ".partial")
    try:
        writer(database, partial, timeout, log)
        os.chmod(partial, 0o600)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return target


def prune_backups(backups_dir: Path, keep: int) -> List[Path]:
    """Delete all but the newest ``keep`` backups and return the deleted paths."""

    if keep <= 0 or not backups_dir.is_dir():
        return []
    files = [
        path
        for path in backups_dir.iterdir()
        if path.is_file()
        and not path.name.startswith(".")
        and not path.name.endswith(".partial")
    ]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    removed = files[keep:]
    for path in removed:
        path.unlink(missing_ok=True)
    return removed


def _safe_name(value: str) -> str:
    value = Path(value).name
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in value)
    return cleaned.strip("._") or "database"


def _option_value(value: Any) -> str:
    text = str(value)
    if any(ch in text for ch in "\n\r"):
        raise BackupError("Database settings must not contain line breaks")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _backup_mysql(database, target: Path, timeout: int, log: Log) -> None:
    program = shutil.which("mysqldump") or shutil.which("mariadb-dump")
    if not program:
        raise BackupError(
            "mysqldump (or mariadb-dump) was not found on PATH. Install the "
            "MySQL client tools or set INJA_RELEASE_DB_BACKUP=false."
        )
    name = database.get("NAME")
    if not name:
        raise BackupError("DATABASES['default']['NAME'] is empty")
    options = database.get("OPTIONS") or {}

    lines = ["[client]"]
    if database.get("USER"):
        lines.append(f"user={_option_value(database['USER'])}")
    if database.get("PASSWORD"):
        lines.append(f"password={_option_value(database['PASSWORD'])}")
    host = str(database.get("HOST") or "")
    if host.startswith("/"):
        lines.append(f"socket={_option_value(host)}")
    elif host:
        lines.append(f"host={_option_value(host)}")
    if database.get("PORT"):
        lines.append(f"port={int(database['PORT'])}")
    if options.get("unix_socket"):
        lines.append(f"socket={_option_value(options['unix_socket'])}")

    defaults_file = options.get("read_default_file")
    temporary = None
    if len(lines) == 1 and defaults_file:
        extra_file = str(defaults_file)
    else:
        descriptor, temporary = tempfile.mkstemp(
            prefix=".mysql-", suffix=".cnf", dir=str(target.parent)
        )
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        extra_file = temporary

    # --defaults-extra-file must be the first option.
    command = [
        program,
        f"--defaults-extra-file={extra_file}",
        "--single-transaction",
        "--routines",
        "--triggers",
        # Shared hosts rarely grant the PROCESS privilege tablespaces need.
        "--no-tablespaces",
        str(name),
    ]
    log(f"Back up the MySQL database {name} with {Path(program).name}")
    try:
        _stream_to_gzip(command, target, timeout, os.environ.copy())
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def _backup_postgresql(database, target: Path, timeout: int, log: Log) -> None:
    program = shutil.which("pg_dump")
    if not program:
        raise BackupError(
            "pg_dump was not found on PATH. Install the PostgreSQL client "
            "tools or set INJA_RELEASE_DB_BACKUP=false."
        )
    name = database.get("NAME")
    if not name:
        raise BackupError("DATABASES['default']['NAME'] is empty")
    command = [program, "--format=custom", "--no-password", f"--file={target}"]
    if database.get("HOST"):
        command.append(f"--host={database['HOST']}")
    if database.get("PORT"):
        command.append(f"--port={int(database['PORT'])}")
    if database.get("USER"):
        command.append(f"--username={database['USER']}")
    command.append(str(name))
    env = os.environ.copy()
    if database.get("PASSWORD"):
        env["PGPASSWORD"] = str(database["PASSWORD"])
    log(f"Back up the PostgreSQL database {name} with pg_dump")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackupError("pg_dump timed out") from exc
    except OSError as exc:
        raise BackupError(f"pg_dump could not be started: {exc}") from exc
    if result.returncode:
        raise BackupError(
            f"pg_dump failed with exit code {result.returncode}: "
            f"{result.stderr.strip()[-2000:]}"
        )


def _backup_sqlite(database, target: Path, timeout: int, log: Log) -> None:
    name = str(database.get("NAME") or "")
    if not name or name == ":memory:" or name.startswith("file::memory:"):
        raise BackupError("An in-memory SQLite database cannot be backed up")
    source_path = Path(name)
    if not source_path.is_file():
        # Django creates the file on the first migrate: nothing to back up yet.
        log(f"The SQLite database {source_path.name} does not exist yet; nothing to back up")
        sqlite3.connect(str(target)).close()
        return
    log(f"Back up the SQLite database {source_path.name}")
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True, timeout=timeout)
    try:
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
        finally:
            destination.close()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite backup failed: {exc}") from exc
    finally:
        source.close()


def _stream_to_gzip(command, target: Path, timeout: int, env) -> None:
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=errors,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except OSError as exc:
            raise BackupError(f"{Path(command[0]).name} could not be started: {exc}") from exc
        timer = threading.Timer(timeout, process.kill)
        timer.start()
        try:
            with gzip.open(target, "wb") as output:
                shutil.copyfileobj(process.stdout, output, 1024 * 1024)
            returncode = process.wait()
        finally:
            timer.cancel()
            if process.stdout:
                process.stdout.close()
        if returncode:
            errors.seek(0)
            message = errors.read().decode("utf-8", "replace").strip()[-2000:]
            if returncode < 0:
                message = f"timed out after {timeout} seconds. {message}".strip()
            raise BackupError(
                f"{Path(command[0]).name} failed with exit code {returncode}: {message}"
            )
