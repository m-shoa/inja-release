"""Show users what changed since the last release they saw.

Add the context processor and include the template in your base layout::

    TEMPLATES[0]["OPTIONS"]["context_processors"] += [
        "inja_release.context_processors.notice",
    ]

    {% include "inja_release/notice.html" %}

Rules:

* A signed-in user sees every release newer than the one they last saw that
  has ``"show_popup": true``, newest first, in one window.
* A user created after the package was installed sees nothing at first: the
  current release is recorded as seen when the account is created.
* A user who existed before (no record yet) sees the latest release once.
* A missing or invalid changelog shows nothing; the problem is logged once.
"""

from __future__ import annotations

import logging
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.db import DatabaseError, transaction

from .changelog import Changelog, ChangelogError, load_changelog, parse_version
from .environment import env_value, load_environment


logger = logging.getLogger("inja_release.notice")
_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "changelog": None, "warned": None}


def changelog_path() -> Path:
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd())).expanduser()
    load_environment(base_dir)
    project = Path(env_value("INJA_RELEASE_PROJECT_DIR", ".")).expanduser()
    if not project.is_absolute():
        project = base_dir / project
    path = Path(env_value("INJA_RELEASE_CHANGELOG_JSON", "changelog.json")).expanduser()
    return path if path.is_absolute() else project / path


def current_changelog() -> Optional[Changelog]:
    """Return the validated changelog, re-reading it only when it changes."""

    path = changelog_path()
    try:
        stat = path.stat()
        key: Optional[Tuple] = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = (str(path), None, None)
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["changelog"]
    changelog = None
    if key[1] is None:
        problem = f"{path} was not found"
    else:
        try:
            changelog = load_changelog(path)
            problem = None
        except ChangelogError as exc:
            problem = str(exc)
    with _cache_lock:
        _cache["key"] = key
        _cache["changelog"] = changelog
        if problem and _cache["warned"] != key:
            _cache["warned"] = key
            logger.warning("inja_release: no release notice: %s", problem)
    return changelog


def _version_tuple(version: Optional[str]) -> Tuple[int, int, int]:
    try:
        return parse_version(version)
    except ChangelogError:
        return (0, 0, 0)


def _record_model():
    from .models import NoticeSeen

    return NoticeSeen


def unseen_releases(user) -> List[Dict[str, Any]]:
    """Releases with ``show_popup`` the user has not seen, newest first."""

    if not getattr(user, "is_authenticated", False):
        return []
    changelog = current_changelog()
    if changelog is None or not changelog.releases:
        return []
    try:
        record = _record_model().objects.filter(user=user).first()
    except DatabaseError:
        logger.warning("inja_release: release notice table is missing; run migrate")
        return []
    if record is None:
        latest = changelog.latest
        return [latest] if latest.get("show_popup") else []
    seen = _version_tuple(record.version)
    return [
        release
        for release in changelog.releases
        if release.get("show_popup") and _version_tuple(release["version"]) > seen
    ]


def mark_seen(user) -> Optional[str]:
    """Record the newest release as seen and return its version."""

    changelog = current_changelog()
    if changelog is None or not changelog.latest:
        return None
    version = changelog.latest["version"]
    _record_model().objects.update_or_create(user=user, defaults={"version": version})
    return version


def mark_new_user(sender, instance, created, raw=False, **kwargs) -> None:
    """``post_save`` receiver: a new user starts with the current release seen."""

    if not created or raw:
        return
    changelog = current_changelog()
    if changelog is None or not changelog.latest:
        return
    try:
        # A savepoint, so a missing table cannot break the user's creation.
        with transaction.atomic():
            _record_model().objects.get_or_create(
                user=instance, defaults={"version": changelog.latest["version"]}
            )
    except DatabaseError:
        logger.warning("inja_release: could not record the release notice for a new user")
