"""
Admin configuration for updates app.
"""

from django.contrib import admin
from django.db import models
from django.utils.html import format_html
from .models import UpdateSettings, UpdateHistory, UpdateLog
from .widgets import PersianDateTimeWidget, persian_date_format


@admin.register(UpdateSettings)
class UpdateSettingsAdmin(admin.ModelAdmin):
    """
    Admin interface for UpdateSettings.
    """
    list_display = [
        'current_version',
        'latest_version',
        'update_available',
        'update_mode',
        'auto_update_enabled',
        'check_interval',
        'last_check',
    ]
    
    list_filter = [
        'update_mode',
        'auto_update_enabled',
        'update_available',
    ]
    
    fieldsets = (
        ('تنظیمات بروزرسانی', {
            'fields': (
                'update_mode',
                'auto_update_enabled',
                'check_interval',
                'update_url',
            )
        }),
        ('اطلاعات نسخه', {
            'fields': (
                'current_version',
                'latest_version',
                'update_available',
                'last_check',
            )
        }),
        ('اطلاعات اضافی', {
            'fields': (
                'updated_by',
                'created_at_persian',
                'updated_at_persian',
            ),
            'classes': ('collapse',)
        }),
    )
    
    readonly_fields = [
        'created_at_persian',
        'updated_at_persian',
    ]
    
    def created_at_persian(self, obj):
        """نمایش تاریخ ایجاد به فارسی."""
        return persian_date_format(obj.created_at)
    created_at_persian.short_description = 'تاریخ ایجاد'
    
    def updated_at_persian(self, obj):
        """نمایش تاریخ به‌روزرسانی به فارسی."""
        return persian_date_format(obj.updated_at)
    updated_at_persian.short_description = 'تاریخ به‌روزرسانی'
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Override to use Persian widgets for date fields."""
        if isinstance(db_field, (models.DateTimeField, models.DateField)):
            kwargs['widget'] = PersianDateTimeWidget()
            kwargs['required'] = False
        return super().formfield_for_dbfield(db_field, request, **kwargs)
    
    def get_form(self, request, obj=None, **kwargs):
        """Override form to use Persian date widgets."""
        form = super().get_form(request, obj, **kwargs)
        
        # Set Persian widgets for date fields
        date_fields = ['created_at', 'updated_at', 'last_check']
        for field_name in date_fields:
            if field_name in form.base_fields:
                form.base_fields[field_name].widget = PersianDateTimeWidget()
        
        return form
    
    def has_add_permission(self, request):
        """Only allow one instance."""
        return not UpdateSettings.objects.exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion."""
        return False


class UpdateLogInline(admin.TabularInline):
    """Inline for UpdateLog."""
    model = UpdateLog
    extra = 0
    readonly_fields = ['step', 'status', 'message', 'details', 'created_at_persian']
    can_delete = False
    
    def created_at_persian(self, obj):
        """نمایش تاریخ ایجاد به فارسی."""
        return persian_date_format(obj.created_at)
    created_at_persian.short_description = 'تاریخ ایجاد'
    
    def has_add_permission(self, request, obj=None):
        return False


@admin.register(UpdateHistory)
class UpdateHistoryAdmin(admin.ModelAdmin):
    """
    Admin interface for UpdateHistory.
    """
    list_display = [
        'version',
        'update_type',
        'status_colored',
        'started_at_persian',
        'completed_at_persian',
        'created_by',
        'logs_count',
    ]
    
    list_filter = [
        'status',
        'update_type',
        'created_at',
    ]
    
    search_fields = [
        'version',
        'error_message',
    ]
    
    readonly_fields = [
        'version',
        'update_type',
        'status',
        'started_at_persian',
        'completed_at_persian',
        'error_message',
        'changes_applied',
        'rollback_data',
        'created_by',
        'created_at_persian',
    ]
    
    def started_at_persian(self, obj):
        """نمایش تاریخ شروع به فارسی."""
        return persian_date_format(obj.started_at)
    started_at_persian.short_description = 'تاریخ شروع'
    
    def completed_at_persian(self, obj):
        """نمایش تاریخ تکمیل به فارسی."""
        return persian_date_format(obj.completed_at)
    completed_at_persian.short_description = 'تاریخ تکمیل'
    
    def created_at_persian(self, obj):
        """نمایش تاریخ ایجاد به فارسی."""
        return persian_date_format(obj.created_at)
    created_at_persian.short_description = 'تاریخ ایجاد'
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Override to use Persian widgets for date fields."""
        if isinstance(db_field, (models.DateTimeField, models.DateField)):
            kwargs['widget'] = PersianDateTimeWidget()
            kwargs['required'] = False
        return super().formfield_for_dbfield(db_field, request, **kwargs)
    
    def get_form(self, request, obj=None, **kwargs):
        """Override form to use Persian date widgets."""
        form = super().get_form(request, obj, **kwargs)
        
        # Set Persian widgets for date fields
        date_fields = ['created_at', 'started_at', 'completed_at']
        for field_name in date_fields:
            if field_name in form.base_fields:
                form.base_fields[field_name].widget = PersianDateTimeWidget()
        
        return form
    
    fieldsets = (
        ('اطلاعات بروزرسانی', {
            'fields': (
                'version',
                'update_type',
                'status',
                'created_by',
            )
        }),
        ('زمان‌بندی', {
            'fields': (
                'started_at_persian',
                'completed_at_persian',
            )
        }),
        ('جزئیات', {
            'fields': (
                'error_message',
                'changes_applied',
                'rollback_data',
            ),
            'classes': ('collapse',)
        }),
        ('اطلاعات اضافی', {
            'fields': ('created_at_persian',),
            'classes': ('collapse',)
        }),
    )
    
    inlines = [UpdateLogInline]
    
    def status_colored(self, obj):
        """Display status with color."""
        colors = {
            'pending': 'gray',
            'in_progress': 'blue',
            'completed': 'green',
            'failed': 'red',
            'rolled_back': 'orange',
        }
        color = colors.get(obj.status, 'black')
        return format_html(
            '<span style="color: {};">{}</span>',
            color,
            obj.get_status_display()
        )
    status_colored.short_description = 'وضعیت'
    
    def logs_count(self, obj):
        """Count of logs."""
        return obj.logs.count()
    logs_count.short_description = 'تعداد لاگ‌ها'


@admin.register(UpdateLog)
class UpdateLogAdmin(admin.ModelAdmin):
    """
    Admin interface for UpdateLog.
    """
    list_display = [
        'update_history',
        'step',
        'status_colored',
        'message',
        'created_at_persian',
    ]
    
    list_filter = [
        'status',
        'created_at',
    ]
    
    search_fields = [
        'step',
        'message',
    ]
    
    readonly_fields = [
        'update_history',
        'step',
        'status',
        'message',
        'details',
        'created_at_persian',
    ]
    
    def created_at_persian(self, obj):
        """نمایش تاریخ ایجاد به فارسی."""
        return persian_date_format(obj.created_at)
    created_at_persian.short_description = 'تاریخ ایجاد'
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Override to use Persian widgets for date fields."""
        if isinstance(db_field, (models.DateTimeField, models.DateField)):
            kwargs['widget'] = PersianDateTimeWidget()
            kwargs['required'] = False
        return super().formfield_for_dbfield(db_field, request, **kwargs)
    
    def status_colored(self, obj):
        """Display status with color."""
        colors = {
            'success': 'green',
            'warning': 'orange',
            'error': 'red',
        }
        color = colors.get(obj.status, 'black')
        return format_html(
            '<span style="color: {};">{}</span>',
            color,
            obj.get_status_display()
        )
    status_colored.short_description = 'وضعیت'
    
    def has_add_permission(self, request):
        return False
    
    def has_change_permission(self, request, obj=None):
        return False
