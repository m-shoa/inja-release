"""Shared helpers for the server-side management commands.

Django does not list modules whose names start with an underscore as
commands, so this file is only a helper.
"""

from django.core.management.base import CommandError

from inja_release.deployment.core import DeploymentError, DeploymentStatus
from inja_release.deployment.django_config import deployment_service, webhook_secret


def service():
    if not webhook_secret():
        raise CommandError(
            "GITHUB_WEBHOOK_SECRET is empty. Set it in the project's .env file."
        )
    try:
        return deployment_service()
    except (ValueError, DeploymentError) as exc:
        raise CommandError(f"Invalid Inja Release setting: {exc}") from exc


def short(revision):
    return revision[:12] if revision else "-"


def describe(status: DeploymentStatus, data_dir) -> list:
    """Human-readable lines for one deployment."""

    lines = [
        f"Delivery:   {status.delivery_id} ({status.source}, pusher: {status.pusher or 'unknown'})",
        f"State:      {status.state}",
        f"Commit:     {short(status.previous_revision)} -> "
        f"{short(status.deployed_revision or status.target_revision)}",
        f"Queued:     {status.queued_at or '-'}",
        f"Started:    {status.started_at or '-'}",
        f"Finished:   {status.finished_at or '-'}",
    ]
    if status.dependencies_installed:
        lines.append("Pip:        dependencies installed")
    if status.migrations_applied:
        lines.append(f"Migrations: {', '.join(status.migrations_applied)}")
    if status.backup_file:
        lines.append(f"Backup:     {status.backup_file}")
    if status.rolled_back_to:
        lines.append(f"Rolled back to {short(status.rolled_back_to)}")
    if status.error:
        lines.append(f"Error:      {status.error}")
    if status.log_file:
        lines.append(f"Log:        {data_dir / status.log_file}")
    return lines
