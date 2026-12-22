"""Read, validate and render the project's ``changelog.json`` file.

The file is a JSON object::

    {
      "format": 1,
      "labels": {"title": "...", "version": "...", "new": "...",
                 "improved": "...", "fixed": "..."},
      "releases": [
        {"version": "1.2.0", "date": "...", "title": "...",
         "show_popup": true,
         "changes": [{"type": "new", "text": "..."}]}
      ]
    }

Releases are listed newest first. This module has no Django dependency.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union


FORMAT_VERSION = 1
CHANGE_TYPES = ("new", "improved", "fixed")
DEFAULT_LABELS = {
    "title": "Changelog",
    "version": "Version",
    "new": "Added",
    "improved": "Changed",
    "fixed": "Fixed",
}

_VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_COMMIT_TYPE_PREFIXES = (
    (("add", "added", "adds", "new", "feat", "feature"), "new"),
    (("fix", "fixed", "fixes", "bugfix", "hotfix"), "fixed"),
)
_IGNORED_COMMIT = re.compile(r"^(bump version|merge |rollback production)", re.I)


class ChangelogError(ValueError):
    """Raised when the changelog file is missing or invalid."""


def parse_version(value: object) -> Tuple[int, int, int]:
    """Parse ``MAJOR.MINOR.PATCH`` into a tuple, raising ChangelogError."""

    match = _VERSION.fullmatch(str(value).strip()) if value is not None else None
    if not match:
        raise ChangelogError(
            f"Invalid version {value!r}: use MAJOR.MINOR.PATCH, for example 1.4.2"
        )
    return tuple(int(part) for part in match.groups())


def format_version(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version)


def next_versions(current: str) -> Dict[str, str]:
    """Return the next patch, minor and major versions after ``current``."""

    major, minor, patch = parse_version(current)
    return {
        "patch": format_version((major, minor, patch + 1)),
        "minor": format_version((major, minor + 1, 0)),
        "major": format_version((major + 1, 0, 0)),
    }


@dataclass(frozen=True)
class Changelog:
    format: int
    labels: Dict[str, str]
    releases: Tuple[Dict[str, Any], ...]
    raw_labels: Dict[str, str]

    @property
    def latest(self) -> Optional[Dict[str, Any]]:
        return self.releases[0] if self.releases else None

    def release(self, version: str) -> Optional[Dict[str, Any]]:
        for release in self.releases:
            if release["version"] == version:
                return release
        return None

    def as_json_data(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {"format": self.format}
        if self.raw_labels:
            data["labels"] = dict(self.raw_labels)
        data["releases"] = [dict(release) for release in self.releases]
        return data


def validate_changelog(data: object) -> Changelog:
    """Validate parsed JSON data and return a Changelog."""

    if not isinstance(data, dict):
        raise ChangelogError(
            "changelog.json must contain a JSON object with "
            '"format", "labels" and "releases"'
        )
    if data.get("format") != FORMAT_VERSION:
        raise ChangelogError(
            f'Unsupported changelog format {data.get("format")!r}: '
            f'set "format": {FORMAT_VERSION}'
        )

    raw_labels = data.get("labels", {})
    if not isinstance(raw_labels, dict):
        raise ChangelogError('"labels" must be an object')
    for key, value in raw_labels.items():
        if key not in DEFAULT_LABELS:
            raise ChangelogError(
                f'Unknown label "{key}": allowed labels are '
                + ", ".join(DEFAULT_LABELS)
            )
        if not isinstance(value, str) or not value.strip():
            raise ChangelogError(f'Label "{key}" must be a non-empty string')
    labels = {**DEFAULT_LABELS, **raw_labels}

    releases = data.get("releases")
    if not isinstance(releases, list):
        raise ChangelogError('"releases" must be a list')

    validated: List[Dict[str, Any]] = []
    previous: Optional[Tuple[int, int, int]] = None
    for index, release in enumerate(releases):
        where = f"releases[{index}]"
        if not isinstance(release, dict):
            raise ChangelogError(f"{where} must be an object")
        version = release.get("version")
        try:
            parsed = parse_version(version)
        except ChangelogError as exc:
            raise ChangelogError(f"{where}: {exc}") from None
        if previous is not None and parsed >= previous:
            raise ChangelogError(
                f"{where}: version {version} must be lower than the release "
                "above it (list releases newest first, without duplicates)"
            )
        previous = parsed

        for field in ("date", "title"):
            if field in release and not isinstance(release[field], str):
                raise ChangelogError(f"{where}: \"{field}\" must be a string")
        if "show_popup" in release and not isinstance(release["show_popup"], bool):
            raise ChangelogError(f'{where}: "show_popup" must be true or false')

        changes = release.get("changes", [])
        if not isinstance(changes, list):
            raise ChangelogError(f'{where}: "changes" must be a list')
        for change_index, change in enumerate(changes):
            change_where = f"{where}.changes[{change_index}]"
            if not isinstance(change, dict):
                raise ChangelogError(f"{change_where} must be an object")
            if change.get("type") not in CHANGE_TYPES:
                raise ChangelogError(
                    f'{change_where}: "type" must be one of '
                    + ", ".join(CHANGE_TYPES)
                )
            text = change.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ChangelogError(f'{change_where}: "text" must not be empty')
        validated.append(release)

    return Changelog(
        format=FORMAT_VERSION,
        labels=labels,
        releases=tuple(validated),
        raw_labels=dict(raw_labels),
    )


def load_changelog(path: Union[str, Path]) -> Changelog:
    """Read and validate a changelog file."""

    path = Path(path)
    if not path.is_file():
        raise ChangelogError(f"{path} was not found")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ChangelogError(
            f"{path.name} is not valid JSON (line {exc.lineno}, column {exc.colno})"
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ChangelogError(f"Could not read {path}: {exc}") from None
    return validate_changelog(data)


def dump_changelog(changelog: Changelog) -> str:
    return json.dumps(changelog.as_json_data(), ensure_ascii=False, indent=4) + "\n"


def render_markdown(changelog: Changelog) -> str:
    """Render the changelog as Markdown, using the file's own labels."""

    labels = changelog.labels
    lines = [f"# {labels['title']}", ""]
    for release in changelog.releases:
        heading = f"## {labels['version']} {release['version']}"
        if release.get("date"):
            heading += f" ({release['date']})"
        if release.get("title"):
            heading += f" - {release['title']}"
        lines.extend([heading, ""])
        for change_type in CHANGE_TYPES:
            texts = [
                change["text"].strip()
                for change in release.get("changes", [])
                if change["type"] == change_type
            ]
            if texts:
                lines.extend([f"### {labels[change_type]}", ""])
                lines.extend(f"- {text}" for text in texts)
                lines.append("")
        lines.extend(["---", ""])
    return "\n".join(lines).rstrip("\n") + "\n"


def guess_change_type(message: str) -> str:
    first_word = re.split(r"[\s:(!]", message.strip().lower(), maxsplit=1)[0]
    for prefixes, change_type in _COMMIT_TYPE_PREFIXES:
        if first_word in prefixes:
            return change_type
    return "improved"


def is_release_relevant_commit(message: str) -> bool:
    return bool(message.strip()) and not _IGNORED_COMMIT.match(message.strip())


def draft_release(version: str, commit_messages: Iterable[str]) -> Dict[str, Any]:
    """Build a draft release entry from commit subjects."""

    parse_version(version)
    return {
        "version": version,
        "date": "",
        "title": "",
        "show_popup": True,
        "changes": [
            {"type": guess_change_type(message), "text": message.strip()}
            for message in commit_messages
            if is_release_relevant_commit(message)
        ],
    }
