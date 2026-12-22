"""View that records the release notice as seen."""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from .notice import mark_seen


@login_required
@require_POST
def notice_seen(request):
    version = mark_seen(request.user)
    return JsonResponse({"status": "ok", "version": version})
