"""Tests for changelog handling and the release, prepare and rollback tools."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from inja_release.changelog import (
    ChangelogError,
    draft_release,
    guess_change_type,
    next_versions,
    render_markdown,
    validate_changelog,
)
from inja_release.release import (
    ReleaseConfig,
    ReleaseError,
    is_migration_file,
    prepare,
    publish_release,
    rollback,
)


GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test User",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test User",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def changelog_data(*releases, labels=None):
    data = {"format": 1, "releases": list(releases)}
    if labels is not None:
        data["labels"] = labels
    return data


def release_entry(version, title="Title", changes=None, show_popup=True):
    return {
        "version": version,
        "date": "2026-01-01",
        "title": title,
        "show_popup": show_popup,
        "changes": changes if changes is not None else [
            {"type": "new", "text": f"Feature {version}"}
        ],
    }


class ChangelogTests(unittest.TestCase):
    def test_accepts_valid_file_and_merges_default_labels(self):
        changelog = validate_changelog(
            changelog_data(
                release_entry("1.1.0"),
                release_entry("1.0.0"),
                labels={"new": "ویژگی‌های جدید"},
            )
        )

        self.assertEqual(changelog.latest["version"], "1.1.0")
        self.assertEqual(changelog.labels["new"], "ویژگی‌های جدید")
        self.assertEqual(changelog.labels["fixed"], "Fixed")

    def test_rejects_old_list_format(self):
        with self.assertRaisesRegex(ChangelogError, "JSON object"):
            validate_changelog([release_entry("1.0.0")])

    def test_rejects_unsorted_or_duplicate_versions(self):
        for releases in (
            [release_entry("1.0.0"), release_entry("1.1.0")],
            [release_entry("1.0.0"), release_entry("1.0.0")],
        ):
            with self.assertRaisesRegex(ChangelogError, "newest first"):
                validate_changelog(changelog_data(*releases))

    def test_rejects_unknown_change_type_and_empty_text(self):
        for change in ({"type": "other", "text": "x"}, {"type": "new", "text": " "}):
            with self.assertRaises(ChangelogError):
                validate_changelog(
                    changelog_data(release_entry("1.0.0", changes=[change]))
                )

    def test_rejects_invalid_version(self):
        with self.assertRaisesRegex(ChangelogError, "MAJOR.MINOR.PATCH"):
            validate_changelog(changelog_data(release_entry("1.0")))

    def test_markdown_uses_labels_from_file(self):
        changelog = validate_changelog(
            changelog_data(
                release_entry(
                    "1.0.0",
                    changes=[
                        {"type": "fixed", "text": "Bug"},
                        {"type": "new", "text": "Feature"},
                    ],
                ),
                labels={"title": "تاریخچه", "version": "نسخه", "fixed": "رفع خطا"},
            )
        )

        markdown = render_markdown(changelog)

        self.assertTrue(markdown.startswith("# تاریخچه\n"))
        self.assertIn("## نسخه 1.0.0 (2026-01-01) - Title", markdown)
        self.assertLess(markdown.index("### Added"), markdown.index("### رفع خطا"))

    def test_draft_guesses_types_and_skips_release_commits(self):
        draft = draft_release(
            "1.2.0",
            ["Add reports", "Fix login", "Refactor views", "Bump version to v1.1.0"],
        )

        self.assertEqual(
            [(change["type"], change["text"]) for change in draft["changes"]],
            [("new", "Add reports"), ("fixed", "Fix login"), ("improved", "Refactor views")],
        )
        self.assertEqual(guess_change_type("feat: x"), "new")

    def test_next_versions(self):
        self.assertEqual(
            next_versions("3.0.6"),
            {"patch": "3.0.7", "minor": "3.1.0", "major": "4.0.0"},
        )

    def test_detects_migration_files(self):
        self.assertTrue(is_migration_file("apps/shop/migrations/0002_price.py"))
        self.assertFalse(is_migration_file("apps/shop/migrations/__init__.py"))
        self.assertFalse(is_migration_file("apps/shop/models.py"))


class GitProjectTestCase(unittest.TestCase):
    """Creates a project with a bare remote, a dev and a main branch."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        root = Path(self._temp.name)
        self.remote = root / "remote.git"
        self.project = root / "project"
        self.project.mkdir()
        self._env_backup = {key: os.environ.get(key) for key in GIT_ENV}
        os.environ.update(GIT_ENV)

        self.git_raw("init", "--bare", str(self.remote), cwd=root)
        self.git("init", "-b", "main")
        (self.project / "config").mkdir()
        self.settings = self.project / "config" / "settings.py"
        self.settings.write_text('APP_VERSION = "1.0.0"\n', encoding="utf-8")
        self.write_changelog(release_entry("1.0.0"))
        self.git("add", ".")
        self.git("commit", "-m", "Initial")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "main")
        self.git("tag", "-a", "v1.0.0", "-m", "Release 1.0.0")
        self.git("push", "origin", "v1.0.0")
        self.git("checkout", "-b", "dev")
        self.git("push", "-u", "origin", "dev")

        self.config = ReleaseConfig(
            project_dir=self.project,
            version_file="config/settings.py",
        )
        self.output = []

    def tearDown(self):
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._temp.cleanup()

    def git_raw(self, *args, cwd):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, text=True, capture_output=True
        ).stdout

    def git(self, *args):
        return self.git_raw(*args, cwd=self.project)

    def write_changelog(self, *releases):
        (self.project / "changelog.json").write_text(
            json.dumps(changelog_data(*releases), ensure_ascii=False),
            encoding="utf-8",
        )

    def commit_file(self, name, content, message):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", message)

    def release(self, version):
        publish_release(self.config, version, self.output.append)


class PrepareTests(GitProjectTestCase):
    def test_prints_commits_and_draft(self):
        self.commit_file("a.py", "A = 1\n", "Add reports page")

        result = prepare(self.config, self.output.append)

        text = "\n".join(self.output)
        self.assertIn("Add reports page", text)
        self.assertIn("1.0.1 (patch)", text)
        self.assertEqual(result["draft"]["version"], "1.0.1")
        self.assertEqual(result["draft"]["changes"][0]["type"], "new")

    def test_write_adds_draft_to_top_of_changelog(self):
        self.commit_file("a.py", "A = 1\n", "Fix totals")

        prepare(self.config, self.output.append, version="1.1.0", write=True)

        data = json.loads((self.project / "changelog.json").read_text(encoding="utf-8"))
        self.assertEqual([r["version"] for r in data["releases"]], ["1.1.0", "1.0.0"])
        with self.assertRaisesRegex(ReleaseError, "already has an entry"):
            prepare(self.config, self.output.append, version="1.1.0", write=True)


class PublishReleaseTests(GitProjectTestCase):
    def test_publishes_release_to_main_with_tag(self):
        self.write_changelog(release_entry("1.1.0"), release_entry("1.0.0"))
        self.commit_file("feature.py", "FEATURE = True\n", "Add feature")
        self.git("push", "origin", "dev")

        self.release("1.1.0")

        self.assertEqual(self.git("branch", "--show-current").strip(), "dev")
        self.assertIn('APP_VERSION = "1.1.0"', self.settings.read_text(encoding="utf-8"))
        self.assertIn("Feature 1.1.0", (self.project / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertEqual(
            self.git("rev-parse", "origin/main").strip(),
            self.git("rev-parse", "v1.1.0^{commit}").strip(),
        )
        self.assertIn("v1.1.0", self.git_raw("ls-remote", "--tags", str(self.remote), cwd=self.project))

    def test_refuses_when_changelog_has_no_entry_for_version(self):
        with self.assertRaisesRegex(ReleaseError, "must be 1.1.0"):
            self.release("1.1.0")
        self.assertIn('APP_VERSION = "1.0.0"', self.settings.read_text(encoding="utf-8"))

    def test_refuses_version_not_higher_than_latest_tag(self):
        self.write_changelog(release_entry("1.0.0"))
        with self.assertRaisesRegex(ReleaseError, "higher than the latest release"):
            self.release("1.0.0")

    def test_refuses_entry_without_title(self):
        self.write_changelog(release_entry("1.1.0", title=""), release_entry("1.0.0"))
        self.commit_file("x.py", "", "Draft")
        with self.assertRaisesRegex(ReleaseError, "needs a title"):
            self.release("1.1.0")

    def test_refuses_uncommitted_changes(self):
        (self.project / "dirty.py").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ReleaseError, "uncommitted changes"):
            self.release("1.1.0")

    def prepare_release(self, gitignore=None):
        """Commit and push a 1.1.0 entry, with ``gitignore`` as .gitignore."""

        if gitignore is not None:
            (self.project / ".gitignore").write_text(gitignore, encoding="utf-8")
        self.write_changelog(release_entry("1.1.0"), release_entry("1.0.0"))
        self.commit_file("feature.py", "FEATURE = True\n", "Add feature")
        self.git("push", "origin", "dev")

    def assert_nothing_changed(self):
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertIn('APP_VERSION = "1.0.0"', self.settings.read_text(encoding="utf-8"))
        self.assertNotIn("v1.1.0", self.git("ls-remote", "--tags", "origin"))

    def test_refuses_ignored_markdown_changelog_before_any_change(self):
        self.prepare_release("*.md\n")
        with self.assertRaisesRegex(
            ReleaseError,
            "CHANGELOG.md is ignored by git.*INJA_RELEASE_CHANGELOG_FILE",
        ):
            self.release("1.1.0")
        self.assert_nothing_changed()
        self.assertFalse((self.project / "CHANGELOG.md").exists())

    def test_refuses_ignored_untracked_changelog_json(self):
        self.git("rm", "--cached", "changelog.json")
        self.prepare_release("changelog.json\n")
        with self.assertRaisesRegex(
            ReleaseError, r"changelog.json is ignored by git.*in \.gitignore\.$"
        ):
            self.release("1.1.0")
        self.assert_nothing_changed()

    def test_accepts_tracked_file_that_matches_an_ignore_pattern(self):
        self.prepare_release("changelog.json\n")
        self.release("1.1.0")
        self.assertIn("v1.1.0", self.git("ls-remote", "--tags", "origin"))

    def test_writes_no_markdown_changelog_when_turned_off(self):
        self.prepare_release("*.md\n")
        for value in (None, ""):
            with self.subTest(value=value):
                config = ReleaseConfig(
                    project_dir=self.project,
                    version_file="config/settings.py",
                    changelog_file=value,
                )
                self.assertFalse(config.changelog_file)
        publish_release(config, "1.1.0", self.output.append)
        self.assertIn("3. Writing version 1.1.0", self.output)
        self.assertFalse((self.project / "CHANGELOG.md").exists())
        self.assertIn("v1.1.0", self.git("ls-remote", "--tags", "origin"))

    def test_refuses_markdown_changelog_outside_the_project(self):
        with self.assertRaisesRegex(ReleaseError, "inside the project directory"):
            ReleaseConfig(
                project_dir=self.project,
                version_file="config/settings.py",
                changelog_file="../x.md",
            )


class RollbackTests(GitProjectTestCase):
    def setUp(self):
        super().setUp()
        self.write_changelog(release_entry("1.1.0"), release_entry("1.0.0"))
        self.commit_file("apps/shop/views.py", "VIEW = 1\n", "Add shop views")
        self.git("push", "origin", "dev")
        self.release("1.1.0")
        self.output.clear()

    def test_restores_main_exactly_and_keeps_dev_code(self):
        dev_head_files = self.git("ls-files")

        rollback(self.config, "1.0.0", self.output.append, confirm=lambda _: True)

        self.assertEqual(self.git("branch", "--show-current").strip(), "dev")
        self.assertEqual(self.git("ls-files"), dev_head_files)
        main_files = self.git("ls-tree", "-r", "--name-only", "origin/main").split()
        self.assertNotIn("apps/shop/views.py", main_files)
        self.assertEqual(
            self.git("diff", "v1.0.0", "origin/main").strip(),
            "",
        )
        self.assertEqual(
            self.git("rev-parse", "dev").strip(),
            self.git("rev-parse", "origin/dev").strip(),
        )

    def test_requires_accepting_newer_migrations(self):
        self.commit_file(
            "apps/shop/migrations/0002_price.py", "# migration\n", "Add price"
        )
        self.git("push", "origin", "dev")
        self.write_changelog(
            release_entry("1.2.0"), release_entry("1.1.0"), release_entry("1.0.0")
        )
        self.git("commit", "-am", "Changelog")
        self.git("push", "origin", "dev")
        self.release("1.2.0")

        with self.assertRaisesRegex(ReleaseError, "0002_price.py"):
            rollback(self.config, "1.1.0", self.output.append, confirm=lambda _: True)

        rollback(
            self.config,
            "1.1.0",
            self.output.append,
            confirm=lambda _: True,
            accept_migrations=True,
        )
        self.assertEqual(self.git("diff", "v1.1.0", "origin/main").strip(), "")

    def test_cancelled_rollback_changes_nothing(self):
        main_before = self.git("rev-parse", "origin/main").strip()

        rollback(self.config, "1.0.0", self.output.append, confirm=lambda _: False)

        self.assertEqual(self.git("rev-parse", "origin/main").strip(), main_before)
        self.assertIn("Rollback cancelled.", self.output)

    def test_unknown_tag_is_rejected(self):
        with self.assertRaisesRegex(ReleaseError, "does not exist"):
            rollback(self.config, "0.9.0", self.output.append, confirm=lambda _: True)


if __name__ == "__main__":
    unittest.main()
