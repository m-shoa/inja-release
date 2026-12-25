"""
Models for update system.

This module contains models for managing automatic and manual updates
of the application.
"""

from django.core.validators import URLValidator
from django.db import models
from django.conf import settings



class UpdateSettings(models.Model):
    """
    Settings for update system.
    
    This model stores the configuration for the update system.
    It should be a singleton (only one instance).
    
    Attributes:
        update_mode (str): Update mode ('automatic' or 'manual')
        auto_update_enabled (bool): Whether automatic updates are enabled
        check_interval (int): Interval in minutes to check for updates
        last_check (datetime): Last time updates were checked
        update_url (str): URL to fetch update JSON file
        current_version (str): Current version of the system
        latest_version (str): Latest available version
        update_available (bool): Whether an update is available
        updated_by (User): User who last updated the settings
    """
    
    UPDATE_MODE_CHOICES = [
        ('automatic', 'اتوماتیک'),
        ('manual', 'دستی'),
    ]
    
    update_mode = models.CharField(
        max_length=20,
        choices=UPDATE_MODE_CHOICES,
        default='manual',
        verbose_name='حالت بروزرسانی',
        help_text='حالت بروزرسانی: اتوماتیک یا دستی'
    )
    
    auto_update_enabled = models.BooleanField(
        default=False,
        verbose_name='بروزرسانی خودکار فعال',
        help_text='آیا بروزرسانی خودکار فعال است؟'
    )
    
    check_interval = models.IntegerField(
        default=60,
        verbose_name='فاصله بررسی (دقیقه)',
        help_text='فاصله زمانی بررسی بروزرسانی به دقیقه (مثلاً 60 = هر ساعت)'
    )
    
    last_check = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='آخرین بررسی',
        help_text='زمان آخرین بررسی بروزرسانی'
    )
    
    update_url = models.URLField(
        max_length=500,
        blank=True,
        validators=[URLValidator(schemes=['https'])],
        verbose_name='آدرس بروزرسانی',
        help_text='URL فایل JSON بروزرسانی (فقط https)'
    )
    
    current_version = models.CharField(
        max_length=50,
        default='1.0.0',
        verbose_name='نسخه فعلی',
        help_text='نسخه فعلی سیستم'
    )
    
    latest_version = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='آخرین نسخه',
        help_text='آخرین نسخه موجود'
    )
    
    update_available = models.BooleanField(
        default=False,
        verbose_name='بروزرسانی موجود',
        help_text='آیا بروزرسانی موجود است؟'
    )
    
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_update_settings',
        verbose_name='به‌روزرسانی شده توسط',
        help_text='کاربری که آخرین بار تنظیمات را به‌روزرسانی کرده است'
    )
    
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='تاریخ ایجاد'
    )
    
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name='تاریخ به‌روزرسانی'
    )
    
    class Meta:
        verbose_name = 'تنظیمات بروزرسانی'
        verbose_name_plural = 'تنظیمات بروزرسانی'
    
    def __str__(self):
        return f"تنظیمات بروزرسانی - نسخه فعلی: {self.current_version}"
    
    @classmethod
    def get_settings(cls):
        """
        Get or create the singleton UpdateSettings instance.
        
        Returns:
            UpdateSettings: The settings instance
        """
        settings, created = cls.objects.get_or_create(
            pk=1,
            defaults={
                'update_mode': 'manual',
                'auto_update_enabled': False,
                'check_interval': 60,
                'current_version': '1.0.0',
            }
        )
        return settings


class UpdateHistory(models.Model):
    """
    History of updates applied to the system.
    
    This model tracks all update attempts, their status,
    and the changes that were applied.
    
    Attributes:
        version (str): Version that was installed
        update_type (str): Type of update ('automatic' or 'manual')
        status (str): Status of the update
        started_at (datetime): When the update started
        completed_at (datetime): When the update completed
        error_message (str): Error message if update failed
        changes_applied (dict): List of changes that were applied
        rollback_data (dict): Data needed for rollback
        created_by (User): User who initiated the update
    """
    
    UPDATE_TYPE_CHOICES = [
        ('automatic', 'اتوماتیک'),
        ('manual', 'دستی'),
    ]
    
    STATUS_CHOICES = [
        ('pending', 'در انتظار'),
        ('in_progress', 'در حال انجام'),
        ('completed', 'تکمیل شده'),
        ('failed', 'ناموفق'),
        ('rolled_back', 'بازگشت داده شده'),
    ]
    
    version = models.CharField(
        max_length=50,
        verbose_name='نسخه',
        help_text='نسخه نصب شده'
    )
    
    update_type = models.CharField(
        max_length=20,
        choices=UPDATE_TYPE_CHOICES,
        default='manual',
        verbose_name='نوع بروزرسانی',
        help_text='نوع بروزرسانی: اتوماتیک یا دستی'
    )
    
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        verbose_name='وضعیت',
        help_text='وضعیت بروزرسانی'
    )
    
    started_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='شروع',
        help_text='زمان شروع بروزرسانی'
    )
    
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='پایان',
        help_text='زمان پایان بروزرسانی'
    )
    
    error_message = models.TextField(
        blank=True,
        verbose_name='پیام خطا',
        help_text='پیام خطا در صورت ناموفق بودن بروزرسانی'
    )
    
    changes_applied = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='تغییرات اعمال شده',
        help_text='لیست تغییرات اعمال شده'
    )
    
    rollback_data = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='داده‌های بازگشت',
        help_text='داده‌های لازم برای بازگشت به نسخه قبلی'
    )
    
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_updates',
        verbose_name='ایجاد شده توسط',
        help_text='کاربری که بروزرسانی را آغاز کرده است'
    )
    
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='تاریخ ایجاد'
    )
    
    class Meta:
        verbose_name = 'تاریخچه بروزرسانی'
        verbose_name_plural = 'تاریخچه بروزرسانی‌ها'
        ordering = ['-created_at']
    
    def __str__(self):
        return f"بروزرسانی {self.version} - {self.get_status_display()}"


class UpdateLog(models.Model):
    """
    Log entries for update operations.
    
    This model stores detailed logs for each step of an update process.
    
    Attributes:
        update_history (UpdateHistory): The update history this log belongs to
        step (str): Name of the step
        status (str): Status of the step ('success', 'warning', 'error')
        message (str): Log message
        details (dict): Additional details about the step
    """
    
    STATUS_CHOICES = [
        ('success', 'موفق'),
        ('warning', 'هشدار'),
        ('error', 'خطا'),
    ]
    
    update_history = models.ForeignKey(
        UpdateHistory,
        on_delete=models.CASCADE,
        related_name='logs',
        verbose_name='تاریخچه بروزرسانی',
        help_text='تاریخچه بروزرسانی مربوطه'
    )
    
    step = models.CharField(
        max_length=200,
        verbose_name='مرحله',
        help_text='نام مرحله بروزرسانی'
    )
    
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='success',
        verbose_name='وضعیت',
        help_text='وضعیت مرحله'
    )
    
    message = models.TextField(
        verbose_name='پیام',
        help_text='پیام لاگ'
    )
    
    details = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='جزئیات',
        help_text='جزئیات اضافی مرحله'
    )
    
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='تاریخ ایجاد'
    )
    
    class Meta:
        verbose_name = 'لاگ بروزرسانی'
        verbose_name_plural = 'لاگ‌های بروزرسانی'
        ordering = ['created_at']
    
    def __str__(self):
        return f"{self.step} - {self.get_status_display()}"


class NoticeSeen(models.Model):
    """The newest release a user has seen in the release notice window.

    Users created after the package was installed get a record at once, so
    they are not shown notes for releases from before they joined.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="inja_release_notice",
    )
    version = models.CharField(max_length=32)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "release notice seen"
        verbose_name_plural = "release notices seen"

    def __str__(self):
        return f"{self.user} saw {self.version}"
