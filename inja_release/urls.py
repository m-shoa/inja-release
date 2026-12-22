"""URLs of the release notice and, when enabled, the legacy update service.

Include them once in the root urls.py, under any prefix::

    path("inja-release/", include("inja_release.urls")),
"""

from django.conf import settings
from django.urls import path

from .environment import env_bool, load_environment
from .notice_views import notice_seen

load_environment(getattr(settings, "BASE_DIR", None))

app_name = "inja_release"
urlpatterns = [
    path("notice/seen/", notice_seen, name="notice_seen"),
]

if env_bool("INJA_RELEASE_LEGACY_ENABLED", False):
    from . import views

    urlpatterns.extend(
        [
            path("check/", views.check_updates, name="check"),
            path("apply/", views.apply_update, name="apply"),
            path("history/", views.update_history, name="history"),
        ]
    )
