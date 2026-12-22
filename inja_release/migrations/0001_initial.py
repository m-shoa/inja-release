# The package was called "inja_update" before. Its migrations created the
# same tables under that app label. AdoptLegacyTable takes over each old
# table, with its rows, instead of creating an empty one, so upgrading needs
# only "migrate".

import django.db.models.deletion
from django.conf import settings
from django.db import connections, migrations, models
from django.db.migrations.recorder import MigrationRecorder

OLD_APP = "inja_update"
NEW_APP = "inja_release"


class AdoptLegacyTable(migrations.CreateModel):
    """CreateModel that renames the model's old inja_update table instead, if it exists."""

    def __init__(self, *args, old_model, **kwargs):
        self.old_model = old_model
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, args, kwargs = super().deconstruct()
        kwargs["old_model"] = self.old_model
        return name, args, kwargs

    @property
    def old_table(self):
        return f"{OLD_APP}_{self.old_model}"

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        model = to_state.apps.get_model(app_label, self.name)
        connection = schema_editor.connection
        if not self.allow_migrate_model(connection.alias, model):
            return
        if self.old_table not in connection.introspection.table_names():
            super().database_forwards(app_label, schema_editor, from_state, to_state)
            return
        schema_editor.alter_db_table(model, self.old_table, model._meta.db_table)
        move_bookkeeping(from_state.apps, connection.alias, self.old_model, self.name_lower)

    def describe(self):
        return f"Take over table {self.old_table} if it exists, otherwise create {self.name}"


def move_bookkeeping(apps, alias, old_model, new_model):
    """Point the old app's migration rows, content type and permissions at the new app."""
    MigrationRecorder(connections[alias]).migration_qs.filter(app=OLD_APP).delete()
    try:
        ContentType = apps.get_model("contenttypes", "ContentType")
    except LookupError:
        return
    content_types = ContentType.objects.using(alias)
    old = content_types.filter(app_label=OLD_APP, model=old_model).first()
    if old is None or content_types.filter(app_label=NEW_APP, model=new_model).exists():
        return
    # The row keeps its id, so permissions, group permissions and admin log
    # entries that point at it stay linked.
    old.app_label, old.model = NEW_APP, new_model
    old.save(update_fields=["app_label", "model"])
    if old_model == new_model:
        return
    try:
        Permission = apps.get_model("auth", "Permission")
    except LookupError:
        return
    suffix = f"_{old_model}"
    for permission in Permission.objects.using(alias).filter(content_type_id=old.pk):
        if permission.codename.endswith(suffix):
            permission.codename = permission.codename[: -len(suffix)] + f"_{new_model}"
            permission.save(update_fields=["codename"])


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('contenttypes', '0002_remove_content_type_name'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        AdoptLegacyTable(
            old_model='updatehistory',
            name='UpdateHistory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.CharField(help_text='نسخه نصب شده', max_length=50, verbose_name='نسخه')),
                ('update_type', models.CharField(choices=[('automatic', 'اتوماتیک'), ('manual', 'دستی')], default='manual', help_text='نوع بروزرسانی: اتوماتیک یا دستی', max_length=20, verbose_name='نوع بروزرسانی')),
                ('status', models.CharField(choices=[('pending', 'در انتظار'), ('in_progress', 'در حال انجام'), ('completed', 'تکمیل شده'), ('failed', 'ناموفق'), ('rolled_back', 'بازگشت داده شده')], default='pending', help_text='وضعیت بروزرسانی', max_length=20, verbose_name='وضعیت')),
                ('started_at', models.DateTimeField(blank=True, help_text='زمان شروع بروزرسانی', null=True, verbose_name='شروع')),
                ('completed_at', models.DateTimeField(blank=True, help_text='زمان پایان بروزرسانی', null=True, verbose_name='پایان')),
                ('error_message', models.TextField(blank=True, help_text='پیام خطا در صورت ناموفق بودن بروزرسانی', verbose_name='پیام خطا')),
                ('changes_applied', models.JSONField(blank=True, default=dict, help_text='لیست تغییرات اعمال شده', verbose_name='تغییرات اعمال شده')),
                ('rollback_data', models.JSONField(blank=True, default=dict, help_text='داده\u200cهای لازم برای بازگشت به نسخه قبلی', verbose_name='داده\u200cهای بازگشت')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')),
                ('created_by', models.ForeignKey(blank=True, help_text='کاربری که بروزرسانی را آغاز کرده است', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='created_updates', to=settings.AUTH_USER_MODEL, verbose_name='ایجاد شده توسط')),
            ],
            options={
                'verbose_name': 'تاریخچه بروزرسانی',
                'verbose_name_plural': 'تاریخچه بروزرسانی\u200cها',
                'ordering': ['-created_at'],
            },
        ),
        AdoptLegacyTable(
            old_model='updatelog',
            name='UpdateLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('step', models.CharField(help_text='نام مرحله بروزرسانی', max_length=200, verbose_name='مرحله')),
                ('status', models.CharField(choices=[('success', 'موفق'), ('warning', 'هشدار'), ('error', 'خطا')], default='success', help_text='وضعیت مرحله', max_length=20, verbose_name='وضعیت')),
                ('message', models.TextField(help_text='پیام لاگ', verbose_name='پیام')),
                ('details', models.JSONField(blank=True, default=dict, help_text='جزئیات اضافی مرحله', verbose_name='جزئیات')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')),
                ('update_history', models.ForeignKey(help_text='تاریخچه بروزرسانی مربوطه', on_delete=django.db.models.deletion.CASCADE, related_name='logs', to='inja_release.updatehistory', verbose_name='تاریخچه بروزرسانی')),
            ],
            options={
                'verbose_name': 'لاگ بروزرسانی',
                'verbose_name_plural': 'لاگ\u200cهای بروزرسانی',
                'ordering': ['created_at'],
            },
        ),
        AdoptLegacyTable(
            old_model='updatesettings',
            name='UpdateSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('update_mode', models.CharField(choices=[('automatic', 'اتوماتیک'), ('manual', 'دستی')], default='manual', help_text='حالت بروزرسانی: اتوماتیک یا دستی', max_length=20, verbose_name='حالت بروزرسانی')),
                ('auto_update_enabled', models.BooleanField(default=False, help_text='آیا بروزرسانی خودکار فعال است؟', verbose_name='بروزرسانی خودکار فعال')),
                ('check_interval', models.IntegerField(default=60, help_text='فاصله زمانی بررسی بروزرسانی به دقیقه (مثلاً 60 = هر ساعت)', verbose_name='فاصله بررسی (دقیقه)')),
                ('last_check', models.DateTimeField(blank=True, help_text='زمان آخرین بررسی بروزرسانی', null=True, verbose_name='آخرین بررسی')),
                ('update_url', models.URLField(blank=True, help_text='URL فایل JSON بروزرسانی', max_length=500, verbose_name='آدرس بروزرسانی')),
                ('current_version', models.CharField(default='1.0.0', help_text='نسخه فعلی سیستم', max_length=50, verbose_name='نسخه فعلی')),
                ('latest_version', models.CharField(blank=True, help_text='آخرین نسخه موجود', max_length=50, verbose_name='آخرین نسخه')),
                ('update_available', models.BooleanField(default=False, help_text='آیا بروزرسانی موجود است؟', verbose_name='بروزرسانی موجود')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='تاریخ به\u200cروزرسانی')),
                ('updated_by', models.ForeignKey(blank=True, help_text='کاربری که آخرین بار تنظیمات را به\u200cروزرسانی کرده است', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='updated_update_settings', to=settings.AUTH_USER_MODEL, verbose_name='به\u200cروزرسانی شده توسط')),
            ],
            options={
                'verbose_name': 'تنظیمات بروزرسانی',
                'verbose_name_plural': 'تنظیمات بروزرسانی',
            },
        ),
        AdoptLegacyTable(
            old_model="releasenoticeseen",
            name="NoticeSeen",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.CharField(max_length=32)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="inja_release_notice",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "release notice seen",
                "verbose_name_plural": "release notices seen",
            },
        ),
    ]
