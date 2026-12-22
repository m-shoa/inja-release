"""Django views for the GitHub webhook and the deployment status."""

from django.http import HttpResponseForbidden, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .core import (
    ACTIVE_STATES,
    STATUS_TOKEN_HEADER,
    DeploymentError,
    WebhookAuthenticationError,
    WebhookIgnored,
    WebhookPayloadError,
    status_token_is_valid,
    webhook_response_status,
)
from .django_config import deployment_config, deployment_service, webhook_secret

__all__ = ["deployment_config", "deployment_status", "github_webhook"]


def _deployment_service():
    return deployment_service()


@csrf_exempt
@require_POST
def github_webhook(request):
    """Receive a signed GitHub push event and queue its deployment.

    The response is sent as soon as the delivery is queued; the deployment
    itself runs in the background. GitHub receives 202 for a queued or
    running deployment and 200 for one that already finished.
    """

    if not webhook_secret():
        return HttpResponseForbidden("Webhook secret is not configured.")

    try:
        status = _deployment_service().handle_webhook(request.headers, request.body)
    except WebhookAuthenticationError as exc:
        return HttpResponseForbidden(str(exc))
    except WebhookPayloadError as exc:
        return JsonResponse(
            {"status": "invalid payload", "error": str(exc)},
            status=400,
        )
    except WebhookIgnored as exc:
        return JsonResponse({"status": "ignored", "reason": str(exc)}, status=200)
    except (DeploymentError, ValueError) as exc:
        return JsonResponse(
            {"status": "deployment failed", "error": str(exc)},
            status=500,
        )

    return JsonResponse(
        {"status": status.state, "deployment": status.as_dict()},
        status=webhook_response_status(status.state),
    )


@require_GET
def deployment_status(request, delivery_id):
    """Report the state of one delivery.

    The request must send the webhook secret in the X-Inja-Release-Token
    header. Anything else gets the same 404 as an unknown delivery, so the
    endpoint does not reveal whether a delivery exists.
    """

    secret = webhook_secret()
    if not status_token_is_valid(request.headers.get(STATUS_TOKEN_HEADER), secret):
        return JsonResponse({"error": "not found"}, status=404)

    try:
        service = _deployment_service()
        status = service.deployment_status(delivery_id)
    except (DeploymentError, ValueError) as exc:
        return JsonResponse({"error": str(exc)}, status=500)
    if status is None:
        return JsonResponse({"error": "not found"}, status=404)
    if status.state in ACTIVE_STATES and service.config.runner == "thread":
        # Pick up a deployment whose process was killed by the restart.
        service.kick()
    return JsonResponse({"status": status.state, "deployment": status.as_dict()})
