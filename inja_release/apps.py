from django.apps import AppConfig
from django.conf import settings
from django.db.models.signals import post_save


class ReleaseConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "inja_release"
    verbose_name = "Inja Release"

    def ready(self):
        from .deployment.django_config import resume_in_background
        from .notice import mark_new_user

        # New users start with the current release marked as seen.
        post_save.connect(
            mark_new_user,
            sender=settings.AUTH_USER_MODEL,
            dispatch_uid="inja_release_mark_new_user",
        )
        # With the thread runner, finish a deployment that the application
        # restart interrupted. Does nothing for manage.py commands.
        resume_in_background()
