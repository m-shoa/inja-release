"""Upgrading from inja_update, the package's former name.

The migration takes over the old tables, old INJA_UPDATE_* settings are still
read, and the old data folder is moved.
"""

import os
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch
import warnings

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from inja_release import environment
from inja_release.deployment.core import FileLock
from inja_release.deployment.django_config import deployment_config
from inja_release.initializer import initialize_project
from inja_release.models import NoticeSeen, UpdateHistory, UpdateLog, UpdateSettings

APP = "inja_release"
OLD_APP = "inja_update"
# Model, its old table and its old content type model.
OLD_NAMES = [
    (UpdateHistory, "inja_update_updatehistory", "updatehistory"),
    (UpdateSettings, "inja_update_updatesettings", "updatesettings"),
    (UpdateLog, "inja_update_updatelog", "updatelog"),
    (NoticeSeen, "inja_update_releasenoticeseen", "releasenoticeseen"),
]


class MigrationTests(TransactionTestCase):
    """The first migration creates the tables, or takes over the inja_update ones."""

    def setUp(self):
        super().setUp()
        self.addCleanup(self.migrate)

    def migrate(self):
        executor = MigrationExecutor(connection)
        executor.migrate([(APP, executor.loader.graph.leaf_nodes(APP)[0][1])])

    def make_old_install(self):
        """Turn the app into what inja_update left: old tables, rows, names and records."""
        user = get_user_model().objects.create_user("alice")
        history = UpdateHistory.objects.create(version="1.0.0", created_by=user)
        UpdateLog.objects.create(update_history=history, step="download", status="completed")
        NoticeSeen.objects.create(user=user, version="3.2.0")
        notice_type = ContentType.objects.get_for_model(NoticeSeen)
        content_type_ids = {}
        with connection.schema_editor() as editor:
            for model, old_table, _old_model in OLD_NAMES:
                editor.alter_db_table(model, model._meta.db_table, old_table)
        for model, _old_table, old_model in OLD_NAMES:
            content_type = ContentType.objects.get_for_model(model)
            content_type_ids[model] = content_type.pk
            ContentType.objects.filter(pk=content_type.pk).update(app_label=OLD_APP, model=old_model)
        for permission in Permission.objects.filter(content_type=notice_type):
            permission.codename = permission.codename.replace("_noticeseen", "_releasenoticeseen")
            permission.save()
        recorder = MigrationRecorder(connection)
        recorder.migration_qs.filter(app=APP).delete()
        recorder.record_applied(OLD_APP, "0001_initial")
        recorder.record_applied(OLD_APP, "0002_releasenoticeseen")
        group = Group.objects.create(name="notice readers")
        group.permissions.add(Permission.objects.get(codename="view_releasenoticeseen"))
        ContentType.objects.clear_cache()
        return user, history, content_type_ids

    def test_fresh_install_creates_the_tables(self):
        """Without old tables the migration creates the new ones."""
        tables = connection.introspection.table_names()
        for model, old_table, _old_model in OLD_NAMES:
            self.assertIn(model._meta.db_table, tables)
            self.assertNotIn(old_table, tables)

    def test_old_install_keeps_rows_and_permissions(self):
        """Old tables are renamed with their rows; content types and group permissions keep their ids."""
        user, history, content_type_ids = self.make_old_install()

        self.migrate()

        tables = connection.introspection.table_names()
        for model, old_table, _old_model in OLD_NAMES:
            self.assertIn(model._meta.db_table, tables)
            self.assertNotIn(old_table, tables)
            self.assertEqual(ContentType.objects.get_for_model(model).pk, content_type_ids[model])
        self.assertEqual(UpdateHistory.objects.get().pk, history.pk)
        self.assertEqual(UpdateLog.objects.get().update_history, history)
        self.assertEqual(NoticeSeen.objects.get(user=user).version, "3.2.0")
        self.assertFalse(ContentType.objects.filter(app_label=OLD_APP).exists())
        self.assertEqual(
            list(Group.objects.get(name="notice readers").permissions.values_list("codename", flat=True)),
            ["view_noticeseen"],
        )
        recorder = MigrationRecorder(connection)
        self.assertFalse(recorder.migration_qs.filter(app=OLD_APP).exists())
        self.assertTrue(recorder.migration_qs.filter(app=APP, name="0001_initial").exists())


class OldSettingNameTests(SimpleTestCase):
    """INJA_UPDATE_* settings are read under the new names, with a warning."""

    def setUp(self):
        patcher = patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in list(os.environ):
            if name.startswith(("INJA_UPDATE_", "INJA_RELEASE_")):
                del os.environ[name]
        patcher = patch.object(environment, "_warned_old_names", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def adopt(self):
        with self.assertLogs("inja_release", "WARNING") as logs, warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            environment.adopt_old_names()
        return logs.output

    def test_old_name_is_read_under_the_new_name(self):
        """An old setting fills the new name and the warning lists it."""
        os.environ["INJA_UPDATE_BRANCH"] = "production"

        output = self.adopt()

        self.assertEqual(os.environ["INJA_RELEASE_BRANCH"], "production")
        self.assertIn("INJA_UPDATE_BRANCH", output[0])

    def test_new_name_wins(self):
        """A setting set under both names keeps the new value."""
        os.environ["INJA_UPDATE_BRANCH"] = "old"
        os.environ["INJA_RELEASE_BRANCH"] = "new"

        self.adopt()

        self.assertEqual(os.environ["INJA_RELEASE_BRANCH"], "new")

    def test_warns_once(self):
        """The warning is given once per process."""
        os.environ["INJA_UPDATE_BRANCH"] = "production"
        self.adopt()

        with self.assertNoLogs("inja_release", "WARNING"):
            environment.adopt_old_names()

    def test_no_old_names_no_warning(self):
        """Without old names nothing is set and nothing is logged."""
        with self.assertNoLogs("inja_release", "WARNING"):
            environment.adopt_old_names()
        self.assertNotIn("INJA_RELEASE_BRANCH", os.environ)

    def test_init_writes_old_values_under_new_names(self):
        """inja_release_init copies an old value from .env instead of the default."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "site").mkdir()
            (root / "manage.py").write_text(
                "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'site.settings')\n",
                encoding="utf-8",
            )
            (root / "site" / "settings.py").write_text("ROOT_URLCONF = 'site.urls'\n", encoding="utf-8")
            (root / "site" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
            (root / ".env").write_text("INJA_UPDATE_BRANCH=production\n", encoding="utf-8")

            initialize_project(root)

            env = (root / ".env").read_text(encoding="utf-8")
        self.assertIn("INJA_RELEASE_BRANCH=production\n", env)
        self.assertIn("INJA_RELEASE_REMOTE=origin\n", env)


class OldDataFolderTests(SimpleTestCase):
    """The default data folder of the former name is moved once, when it is free."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        patcher = patch.dict(os.environ, {"GITHUB_WEBHOOK_SECRET": "x" * 32}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in list(os.environ):
            if name.startswith(("INJA_UPDATE_", "INJA_RELEASE_")):
                del os.environ[name]
        self.old = self.root / "inja_update_data"
        (self.old / "state").mkdir(parents=True)
        (self.old / ".gitignore").write_text("*\n", encoding="utf-8")
        (self.old / "state" / "queue.json").write_text("[]", encoding="utf-8")

    def config(self):
        with override_settings(BASE_DIR=self.root):
            return deployment_config()

    def test_old_folder_is_moved(self):
        """With the default setting the old folder becomes inja_release_data, with its files."""
        config = self.config()

        self.assertEqual(Path(config.data_dir), (self.root / "inja_release_data").resolve())
        self.assertFalse(self.old.exists())
        self.assertTrue((self.root / "inja_release_data" / "state" / "queue.json").exists())

    def test_folder_in_use_is_not_moved(self):
        """While a deployment holds the old folder's lock, the old folder is used as it is."""
        lock = FileLock(self.old / "state" / "deploy.lock")
        self.assertTrue(lock.acquire(blocking=False))
        self.addCleanup(lock.release)

        config = self.config()

        self.assertEqual(Path(config.data_dir), self.old.resolve())
        self.assertFalse((self.root / "inja_release_data").exists())

    def test_existing_new_folder_is_kept(self):
        """When the new folder exists, nothing is moved."""
        (self.root / "inja_release_data").mkdir()

        self.config()

        self.assertTrue(self.old.exists())

    def test_configured_folder_is_not_touched(self):
        """A data folder set in the settings is used and the old folder stays."""
        os.environ["INJA_RELEASE_DATA_DIR"] = "elsewhere"

        config = self.config()

        self.assertEqual(Path(config.data_dir), (self.root / "elsewhere").resolve())
        self.assertTrue(self.old.exists())
