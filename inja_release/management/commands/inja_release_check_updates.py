"""
Management command to check for updates.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from inja_release.environment import env_bool, load_environment


class Command(BaseCommand):
    """
    بررسی بروزرسانی‌های موجود.
    
    این command فایل JSON را خوانده و بروزرسانی‌های
    موجود را بررسی می‌کند.
    
    Usage:
        python manage.py inja_release_check_updates
        python manage.py inja_release_check_updates --force
    """
    help = 'بررسی بروزرسانی‌های موجود'
    
    def add_arguments(self, parser):
        parser.add_argument(
            '--force',
            action='store_true',
            help='اجرای اجباری حتی اگر زمان چک نرسیده باشد',
        )
    
    def handle(self, *args, **options):
        """اجرای بررسی بروزرسانی."""
        load_environment(getattr(settings, "BASE_DIR", None))
        if not env_bool("INJA_RELEASE_LEGACY_ENABLED", False):
            raise CommandError(
                'سرویس قدیمی دریافت و اعمال به‌روزرسانی غیرفعال است.'
            )

        from inja_release.services import UpdateCheckError, UpdateService

        update_service = UpdateService()
        
        try:
            result = update_service.check_for_updates(force=options['force'])
            
            if result['update_available']:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"بروزرسانی {result['latest_version']} موجود است"
                    )
                )
                self.stdout.write(
                    f"نسخه فعلی: {result['current_version']}"
                )
            else:
                self.stdout.write(
                    self.style.SUCCESS("سیستم به‌روز است")
                )
                self.stdout.write(
                    f"نسخه فعلی: {result['current_version']}"
                )
                
        except UpdateCheckError as e:
            self.stdout.write(
                self.style.ERROR(f"خطا در بررسی بروزرسانی: {str(e)}")
            )
        except Exception as e:
            self.stdout.write(
                self.style.ERROR(f"خطای غیرمنتظره: {str(e)}")
            )
