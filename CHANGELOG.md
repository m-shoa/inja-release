# Changelog

All notable changes to this package. Versions follow `MAJOR.MINOR.PATCH`.

## 1.0.1 — 2026-12-25

### Security
- Legacy updater: applying an update needs a CSRF token, paths stay inside the
  project, only `https://` addresses are read, and downloaded files need a
  matching `sha256`.

### Fixed
- A release stops before changing anything when git ignores a file it has to
  commit. An empty `INJA_RELEASE_CHANGELOG_FILE` writes no Markdown changelog.

### Upgrade notes
- Run `migrate`.
- Legacy updater only: add `sha256` to every file with a `download_url` in the
  update JSON, and change `http://` addresses to `https://`.

## 1.0.0 — 2026-12-22

First release as `inja-release`, a standalone package. It was developed as
`inja_update`; see *Upgrading from inja_update* in the README.

### Added
- Deployment through a signed GitHub push webhook: exact commit, dependency
  install when changed, database backup before migrations, `migrate`,
  `collectstatic`, restart, health check and safe automatic rollback.
- Two runners: `thread` (default, no setup) and `external`
  (`inja_release_worker`, for cron or a service manager).
- `inja_release_apply` to deploy on the server without the webhook, and
  `inja_release_status` and a status URL to follow deployments.
- `inja_release_init` and `inja_release_check_setup` for installation and
  server checks.
- `inja_release_move_data` moves the data folder with everything in it and
  sets `INJA_RELEASE_DATA_DIR` in `.env`. A data folder that is the project
  folder or one of its parents, an unrelated non-empty folder, inside `.git`,
  or inside or above a folder the web server serves is refused.
- Release commands for the development machine: `inja_release_prepare`,
  `inja_release_deploy` and `inja_release_rollback`, driven by
  `changelog.json`.
- Release notice window showing signed-in users the notes they have not seen.
- The legacy remote updater is kept but off by default
  (`INJA_RELEASE_LEGACY_ENABLED`); its `requests` dependency is the optional
  `legacy` extra.

### Upgrade notes (from inja_update)
- `migrate` takes over the old tables with their rows, content types and
  permissions; `*_releasenoticeseen` permissions become `*_noticeseen`.
- `INJA_UPDATE_*` settings are still read, with a warning; rename them to
  `INJA_RELEASE_*`.
- The default data folder `inja_update_data/` is renamed to
  `inja_release_data/`.
- Renamed: commands (`inja_update_release` → `inja_release_deploy`,
  `inja_update_deploy` → `inja_release_apply`), the context processor
  (`inja_release.context_processors.notice`), the notice template
  (`inja_release/notice.html`) and its context variable
  (`inja_release_notice`), and the status header (`X-Inja-Release-Token`).
- The data folder is created on first use, not when the site starts.
- Earlier internal copies wrote `.inja_update/` and `deploy.log` in the
  project root. They are no longer used and can be deleted.
