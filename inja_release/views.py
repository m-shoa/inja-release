"""
API views for update system.
"""

import json
from django.http import JsonResponse
from django.contrib.admin.views.decorators import staff_member_required
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt

from .services import UpdateService, UpdateCheckError, UpdateError
from .models import UpdateHistory


@staff_member_required
@require_http_methods(["GET"])
def check_updates(request):
    """
    بررسی بروزرسانی‌های موجود.
    
    GET /api/updates/check/
    """
    update_service = UpdateService()
    force = request.GET.get('force', 'false').lower() == 'true'
    
    try:
        result = update_service.check_for_updates(force=force)
        return JsonResponse(result, status=200)
    except UpdateCheckError as e:
        return JsonResponse(
            {'error': str(e)},
            status=400
        )


@staff_member_required
@require_http_methods(["POST"])
@csrf_exempt
def apply_update(request):
    """
    اعمال بروزرسانی.
    
    POST /api/updates/apply/
    Body: {"version": "1.1.0"}
    """
    try:
        data = json.loads(request.body)
        version = data.get('version')
    except json.JSONDecodeError:
        return JsonResponse(
            {'error': 'Invalid JSON'},
            status=400
        )
    
    if not version:
        return JsonResponse(
            {'error': 'نسخه بروزرسانی مشخص نشده است'},
            status=400
        )
    
    update_service = UpdateService()
    
    try:
        update_history = update_service.apply_update(version, user=request.user)
        return JsonResponse(
            {
                'status': 'success',
                'update_history_id': update_history.id,
                'message': 'بروزرسانی با موفقیت انجام شد'
            },
            status=200
        )
    except UpdateError as e:
        return JsonResponse(
            {'error': str(e)},
            status=400
        )


@staff_member_required
@require_http_methods(["GET"])
def update_history(request):
    """
    مشاهده تاریخچه بروزرسانی‌ها.
    
    GET /api/updates/history/
    """
    histories = UpdateHistory.objects.all()[:50]  # Last 50 updates
    
    results = []
    for history in histories:
        results.append({
            'id': history.id,
            'version': history.version,
            'update_type': history.get_update_type_display(),
            'status': history.get_status_display(),
            'started_at': history.started_at.isoformat() if history.started_at else None,
            'completed_at': history.completed_at.isoformat() if history.completed_at else None,
            'error_message': history.error_message,
            'created_by': history.created_by.username if history.created_by else None,
        })
    
    return JsonResponse({'results': results}, status=200)
