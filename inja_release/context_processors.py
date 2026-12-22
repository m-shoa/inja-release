"""Template context for the release notice window."""

import logging

from django.urls import NoReverseMatch, reverse

from .changelog import DEFAULT_LABELS
from .notice import current_changelog, unseen_releases


logger = logging.getLogger("inja_release.notice")


def notice(request):
    """Add ``inja_release_notice`` when the user has unseen releases.

    The value is a dict with ``releases`` (newest first), ``labels`` (from
    changelog.json) and ``seen_url`` (POST here when the window closes).
    """

    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {}
    cached = getattr(request, "_inja_release_notice", None)
    if cached is not None:
        return cached

    context = {}
    releases = unseen_releases(user)
    if releases:
        try:
            seen_url = reverse("inja_release:notice_seen")
        except NoReverseMatch:
            logger.warning(
                "inja_release: include('inja_release.urls') in the root urls.py "
                "to show the release notice"
            )
            seen_url = None
        if seen_url:
            context = {
                "inja_release_notice": {
                    "releases": releases,
                    "labels": getattr(current_changelog(), "labels", DEFAULT_LABELS),
                    "seen_url": seen_url,
                }
            }
    request._inja_release_notice = context
    return context
