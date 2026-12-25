"""Release preparation, publishing and rollback for a Git-based project.

These functions run on the developer's machine. They replace the former
``scripts/*.sh`` files and keep the same order of operations:

* ``prepare``  shows commits since the latest release tag and drafts a
  ``changelog.json`` entry.
* ``publish_release`` updates the version on the development branch, merges it
  into the production branch, and tags the release.
* ``rollback`` makes the production branch match an earlier release tag
  exactly, while the development branch keeps its code.

Git is always run without a shell. This module has no Django dependency.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

from .changelog import (
    Changelog,
    ChangelogError,
    FORMAT_VERSION,
    dump_changelog,
    draft_release,
    load_changelog,
    next_versions,
    parse_version,
    render_markdown,
    validate_changelog,
)


Output = Callable[[str], None]
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SAFE_PREFIX = re.compile(r"^[A-Za-z0-9._/-]*$")
_SAFE_VARIABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ReleaseError(Exception):
    """Raised when a release step cannot be completed safely."""


@dataclass(frozen=True)
class ReleaseConfig:
    project_dir: Path
    version_file: str
    remote: str = "origin"
    development_branch: str = "dev"
    production_branch: str = "main"
    tag_prefix: str = "v"
    version_variable: str = "APP_VERSION"
    changelog_json: str = "changelog.json"
    # Generated Markdown file; None or "" writes no file.
    changelog_file: Optional[str] = "CHANGELOG.md"

    def __post_init__(self) -> None:
        project_dir = Path(self.project_dir).expanduser().resolve()
        if not project_dir.is_dir():
            raise ReleaseError(f"Project directory {project_dir} does not exist")
        object.__setattr__(self, "project_dir", project_dir)
        for name in ("remote", "development_branch", "production_branch"):
            if not _SAFE_NAME.fullmatch(getattr(self, name)):
                raise ReleaseError(f"{name} contains unsupported characters")
        if self.development_branch == self.production_branch:
            raise ReleaseError(
                "The development and production branches must be different"
            )
        if not _SAFE_PREFIX.fullmatch(self.tag_prefix):
            raise ReleaseError("tag_prefix contains unsupported characters")
        if not _SAFE_VARIABLE.fullmatch(self.version_variable):
            raise ReleaseError("version_variable must be a Python variable name")
        for name in ("version_file", "changelog_json"):
            self.path(getattr(self, name))
        if self.changelog_file:
            self.path(self.changelog_file)

    def path(self, relative: str) -> Path:
        candidate = Path(relative)
        if candidate.is_absolute() or ".." in candidate.parts or not relative:
            raise ReleaseError(
                f"{relative!r} must be a path inside the project directory"
            )
        return self.project_dir / candidate

    def tag(self, version: str) -> str:
        return f"{self.tag_prefix}{version}"


class _Git:
    def __init__(self, config: ReleaseConfig):
        self.config = config

    def _run(self, args: Tuple[str, ...]) -> "subprocess.CompletedProcess[str]":
        try:
            return subprocess.run(
                ["git", *args],
                cwd=str(self.config.project_dir),
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise ReleaseError(f"Git could not be started: {exc}") from exc

    def __call__(self, *args: str) -> str:
        result = self._run(args)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise ReleaseError(f"git {' '.join(args)} failed:\n{detail}")
        return result.stdout

    def succeeds(self, *args: str) -> bool:
        return self._run(args).returncode == 0

    def is_ignored(self, path: str) -> bool:
        """Whether ``git add`` would refuse ``path``; tracked files are accepted."""

        args = ("check-ignore", "-q", "--", path)
        result = self._run(args)
        if result.returncode not in (0, 1):
            raise ReleaseError(f"git {' '.join(args)} failed:\n{result.stderr.strip()}")
        return result.returncode == 0

    def ensure_clean(self) -> None:
        if self("status", "--porcelain").strip():
            raise ReleaseError(
                "You have uncommitted changes. Commit or stash them first, "
                "then run the command again."
            )

    def local_tag_exists(self, tag: str) -> bool:
        return self.succeeds("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")

    def remote_tag_exists(self, tag: str) -> bool:
        return bool(
            self("ls-remote", "--tags", self.config.remote, f"refs/tags/{tag}").strip()
        )


# ---------------------------------------------------------------------------
# Version file
# ---------------------------------------------------------------------------

def _version_pattern(variable: str) -> "re.Pattern[str]":
    return re.compile(
        r"^([ \t]*" + re.escape(variable) + r"[ \t]*=[ \t]*)(['\"])(.*?)\2",
        re.MULTILINE,
    )


def read_version(config: ReleaseConfig) -> str:
    path = config.path(config.version_file)
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError(f"Could not read the version file {path}: {exc}") from exc
    match = _version_pattern(config.version_variable).search(content)
    if not match:
        raise ReleaseError(
            f"{config.version_variable} was not found in {config.version_file}"
        )
    return match.group(3)


def write_version(config: ReleaseConfig, version: str) -> None:
    path = config.path(config.version_file)
    content = path.read_text(encoding="utf-8")
    updated, count = _version_pattern(config.version_variable).subn(
        lambda match: match.group(1) + json.dumps(version),
        content,
        count=1,
    )
    if count == 0:
        raise ReleaseError(
            f"{config.version_variable} was not found in {config.version_file}"
        )
    path.write_text(updated, encoding="utf-8")


# ---------------------------------------------------------------------------
# Tags and commits
# ---------------------------------------------------------------------------

def latest_release_tag(config: ReleaseConfig) -> Optional[Tuple[str, str]]:
    """Return ``(tag, version)`` of the highest release tag, if any."""

    git = _Git(config)
    best: Optional[Tuple[Tuple[int, int, int], str, str]] = None
    for tag in git("tag", "--list", f"{config.tag_prefix}*").splitlines():
        tag = tag.strip()
        version = tag[len(config.tag_prefix):]
        try:
            parsed = parse_version(version)
        except ChangelogError:
            continue
        if best is None or parsed > best[0]:
            best = (parsed, tag, version)
    return (best[1], best[2]) if best else None


def commits_since(config: ReleaseConfig, tag: Optional[str]) -> List[Tuple[str, str]]:
    git = _Git(config)
    args = ["log", "--no-merges", "--format=%h%x09%s"]
    args.append(f"{tag}..HEAD" if tag else "--max-count=20")
    commits = []
    for line in git(*args).splitlines():
        short_id, _, subject = line.partition("\t")
        if short_id:
            commits.append((short_id, subject))
    return commits


def is_migration_file(path: str) -> bool:
    parts = Path(path).parts
    return (
        "migrations" in parts[:-1]
        and path.endswith(".py")
        and parts[-1] != "__init__.py"
    )


def _changed_migrations(git: _Git, old: str, new: str) -> List[str]:
    changed = git("diff", "--name-only", old, new, "--").splitlines()
    return [path for path in changed if is_migration_file(path)]


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------

def prepare(
    config: ReleaseConfig,
    out: Output,
    version: Optional[str] = None,
    write: bool = False,
) -> Dict[str, object]:
    """Show commits since the latest tag and a draft changelog entry."""

    current = read_version(config)
    latest = latest_release_tag(config)
    base = current
    if latest and parse_version(latest[1]) > parse_version(current):
        base = latest[1]
    suggestions = next_versions(base)
    draft_version = version or suggestions["patch"]
    parse_version(draft_version)
    commits = commits_since(config, latest[0] if latest else None)
    draft = draft_release(draft_version, (subject for _, subject in commits))

    out(f"Current version: {current}"
        + (f"  (latest tag: {latest[0]})" if latest else "  (no release tag yet)"))
    out("Suggested next:  "
        + " · ".join(f"{value} ({kind})" for kind, value in suggestions.items()))
    out("")
    if latest:
        out(f"Commits since {latest[0]}:")
    else:
        out("Latest commits (no release tag found):")
    if commits:
        for short_id, subject in commits:
            out(f"  {short_id}  {subject}")
    else:
        out("  (none)")
    out("")

    if write:
        _insert_draft(config, draft)
        out(f"Added a draft entry for {draft_version} to the top of "
            f"{config.changelog_json}. Edit its date, title and texts before "
            "releasing.")
    else:
        out(f"Draft entry for {config.changelog_json}:")
        out(json.dumps(draft, ensure_ascii=False, indent=4))
    return {"current": current, "suggestions": suggestions, "draft": draft}


def _insert_draft(config: ReleaseConfig, draft: Dict[str, object]) -> None:
    path = config.path(config.changelog_json)
    if path.exists():
        try:
            changelog = load_changelog(path)
        except ChangelogError as exc:
            raise ReleaseError(str(exc)) from exc
        data = changelog.as_json_data()
    else:
        data = {"format": FORMAT_VERSION, "releases": []}
    latest = data["releases"][0] if data["releases"] else None
    if latest and parse_version(latest["version"]) >= parse_version(draft["version"]):
        raise ReleaseError(
            f"{config.changelog_json} already has an entry for "
            f"{latest['version']}; edit it instead of adding a new draft"
        )
    data["releases"].insert(0, draft)
    try:
        changelog = validate_changelog(data)
    except ChangelogError as exc:
        raise ReleaseError(str(exc)) from exc
    path.write_text(dump_changelog(changelog), encoding="utf-8")


# ---------------------------------------------------------------------------
# release
# ---------------------------------------------------------------------------

def check_release(config: ReleaseConfig, version: str) -> Changelog:
    """Validate everything a release needs before anything is changed."""

    try:
        parse_version(version)
        changelog = load_changelog(config.path(config.changelog_json))
    except ChangelogError as exc:
        raise ReleaseError(str(exc)) from exc

    latest_entry = changelog.latest
    if latest_entry is None or latest_entry["version"] != version:
        found = latest_entry["version"] if latest_entry else "no entries"
        raise ReleaseError(
            f"The first release in {config.changelog_json} must be {version} "
            f"(found {found}). Add the entry first, for example with "
            "manage.py inja_release_prepare --write."
        )
    if not latest_entry.get("title", "").strip():
        raise ReleaseError(f"Release {version} in {config.changelog_json} needs a title")
    if not latest_entry.get("changes"):
        raise ReleaseError(
            f"Release {version} in {config.changelog_json} has no changes"
        )

    current = read_version(config)
    if parse_version(version) < parse_version(current):
        raise ReleaseError(
            f"{version} is lower than the project version {current}"
        )
    latest = latest_release_tag(config)
    if latest and parse_version(version) <= parse_version(latest[1]):
        raise ReleaseError(
            f"{version} must be higher than the latest release {latest[1]}"
        )
    git = _Git(config)
    tag = config.tag(version)
    if git.local_tag_exists(tag) or git.remote_tag_exists(tag):
        raise ReleaseError(f"Tag {tag} already exists")
    for path in (config.version_file, config.changelog_json, config.changelog_file):
        if path and git.is_ignored(path):
            hint = "Add an exception for it in .gitignore"
            if path == config.changelog_file:
                hint += (
                    ", or set INJA_RELEASE_CHANGELOG_FILE to an empty value to skip it"
                )
            raise ReleaseError(
                f"{path} is ignored by git, so the release cannot commit it. {hint}."
            )
    return changelog


def publish_release(
    config: ReleaseConfig,
    version: str,
    out: Output,
    message: Optional[str] = None,
) -> None:
    """Publish ``version``: update files on dev, merge to production, tag."""

    git = _Git(config)
    remote = config.remote
    dev = config.development_branch
    main = config.production_branch
    tag = config.tag(version)
    try:
        parse_version(version)
    except ChangelogError as exc:
        raise ReleaseError(str(exc)) from exc

    git.ensure_clean()
    out(f"Starting release {tag}")

    out(f"1. Updating {dev} from {remote}")
    git("checkout", dev)
    git("pull", remote, dev)

    out("2. Checking version, changelog and tags")
    changelog = check_release(config, version)

    files = [config.version_file, config.changelog_json]
    if config.changelog_file:
        files.append(config.changelog_file)
        out(f"3. Writing version {version} and {config.changelog_file}")
    else:
        out(f"3. Writing version {version}")
    write_version(config, version)
    if config.changelog_file:
        config.path(config.changelog_file).write_text(
            render_markdown(changelog), encoding="utf-8"
        )
    git("add", "--", *files)
    if not git.succeeds("diff", "--cached", "--quiet"):
        git("commit", "-m", message or f"Bump version to {tag}")
    git("push", remote, dev)

    out(f"4. Merging {dev} into {main}")
    git("checkout", main)
    git("pull", remote, main)
    old_head = git("rev-parse", "HEAD").strip()
    git("merge", "--no-edit", dev)
    new_head = git("rev-parse", "HEAD").strip()
    git("push", remote, main)

    out(f"5. Creating tag {tag}")
    git("tag", "-a", tag, "-m", f"Release version {version}")
    git("push", remote, tag)

    git("checkout", dev)
    out("")
    out(f"Release {tag} is published. Pushing {main} starts the server "
        "deployment through the GitHub webhook.")

    migrations = _changed_migrations(git, old_head, new_head)
    if migrations:
        out("")
        out("This release contains database migrations:")
        for path in migrations:
            out(f"  {path}")
        out("Check the deployment status on the server once it finishes.")


# ---------------------------------------------------------------------------
# rollback
# ---------------------------------------------------------------------------

def rollback(
    config: ReleaseConfig,
    version: str,
    out: Output,
    confirm: Callable[[str], bool],
    accept_migrations: bool = False,
) -> None:
    """Make the production branch match an earlier release tag exactly."""

    git = _Git(config)
    remote = config.remote
    dev = config.development_branch
    main = config.production_branch
    tag = config.tag(version)

    if not git.local_tag_exists(tag):
        available = [
            line for line in git(
                "tag", "--list", f"{config.tag_prefix}*", "--sort=-creatordate"
            ).splitlines()[:5]
        ]
        raise ReleaseError(
            f"Tag {tag} does not exist. Latest tags: "
            + (", ".join(available) or "none")
        )
    git.ensure_clean()

    git("checkout", main)
    git("pull", remote, main)

    migrations = _changed_migrations(git, tag, "HEAD")
    if migrations and not accept_migrations:
        raise ReleaseError(
            f"These migrations were added or changed after {tag}:\n"
            + "\n".join(f"  {path}" for path in migrations)
            + "\nRolling back the code does not roll back the database. "
            "Review them, then run the command again with --accept-migrations."
        )

    if not confirm(f"Roll back {main} to {tag}?"):
        git("checkout", dev)
        out("Rollback cancelled.")
        return

    out(f"1. Restoring every file on {main} to {tag}")
    git("restore", f"--source={tag}", "--staged", "--worktree", "--", ":/")
    if git.succeeds("diff", "--cached", "--quiet"):
        git("checkout", dev)
        out(f"{main} already matches {tag}; nothing to roll back.")
        return
    git("commit", "-m", f"Rollback production to {tag}")
    git("push", remote, main)

    out(f"2. Recording the rollback on {dev} without changing its code")
    git("checkout", dev)
    git("pull", remote, dev)
    git("merge", "--no-edit", "-s", "ours", main)
    git("push", remote, dev)

    out("")
    out(f"{main} now matches {tag}. The server deploys it through the webhook.")
    out(f"{dev} keeps your latest code so you can fix the problem there.")
    if migrations:
        out("")
        out("The database still has the newer migrations applied. Restore a "
            "database backup on the server if the older code cannot use it.")
