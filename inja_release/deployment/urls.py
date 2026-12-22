"""Django URL configuration for the GitHub deployment webhook."""

from django.conf import settings
from django.urls import path

from ..environment import env_value, load_environment
from .django_views import deployment_status, github_webhook


load_environment(getattr(settings, "BASE_DIR", None))
webhook_path = env_value(
    "INJA_RELEASE_WEBHOOK_PATH", "api/github-deploy-webhook/"
).strip("/")
if not webhook_path:
    raise ValueError("INJA_RELEASE_WEBHOOK_PATH must not be empty")

urlpatterns = [
    # Served with and without the trailing slash: the payload URL saved in
    # GitHub may have either, and a POST cannot be redirected to the other.
    path(webhook_path, github_webhook, name="inja_release_webhook"),
    path(f"{webhook_path}/", github_webhook),
    path(
        f"{webhook_path}/status/<str:delivery_id>/",
        deployment_status,
        name="inja_release_deployment_status",
    ),
]
