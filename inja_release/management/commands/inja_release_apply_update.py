"""
Management command to apply an update.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from inja_release.environment import env_bool, load_environment


class Command(BaseCommand):
    """
    اعمال بروزرسانی.
    
    این command یک بروزرسانی را اعمال می‌کند.
    
    Usage:
        python manage.py inja_release_apply_update 1.1.0
        python manage.py inja_release_apply_update 1.1.0 --user admin
    """
    help = 'اعمال بروزرسانی'
    
    def add_arguments(self, parser):
        parser.add_argument(
            'version',
            type=str,
            help='نسخه بروزرسانی برای اعمال',
        )
        parser.add_argument(
            '--user',
            type=str,
            help='نام کاربری برای ثبت در تاریخچه',
        )
    
    def handle(self, *args, **options):
        """اجرای اعمال بروزرسانی."""
        load_environment(getattr(settings, "BASE_DIR", None))
        if not env_bool("INJA_RELEASE_LEGACY_ENABLED", False):
            raise CommandError(
                'سرویس قدیمی دریافت و اعمال به‌روزرسانی غیرفعال است.'
            )

        from inja_release.services import UpdateError, UpdateService

        version = options['version']
        username = options.get('user')
        
        user = None
        if username:
            user_model = get_user_model()
            try:
                user = user_model.objects.get(username=username)
            except user_model.DoesNotExist:
                self.stdout.write(
                    self.style.WARNING(f"کاربر {username} یافت نشد. بدون کاربر ادامه می‌دهیم.")
                )
        
        update_service = UpdateService()
        
        try:
            self.stdout.write(f"شروع اعمال بروزرسانی {version}...")
            
            update_history = update_service.apply_update(version, user=user)
            
            self.stdout.write(
                self.style.SUCCESS(
                    f"بروزرسانی {version} با موفقیت اعمال شد"
                )
            )
            self.stdout.write(f"شناسه تاریخچه: {update_history.id}")
            
        except UpdateError as e:
            self.stdout.write(
                self.style.ERROR(f"خطا در اعمال بروزرسانی: {str(e)}")
            )
        except Exception as e:
            self.stdout.write(
                self.style.ERROR(f"خطای غیرمنتظره: {str(e)}")
            )

