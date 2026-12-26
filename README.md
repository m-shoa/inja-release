# Inja Release

Release, deploy and announce new versions of a Django project.

- **Release** (development machine): `inja_release_deploy` checks the release
  notes, sets the version, merges the development branch into the production
  branch, tags it and pushes.
- **Deploy** (server): a signed GitHub webhook fetches the exact commit,
  installs changed dependencies, backs up the database before migrations,
  runs `migrate` and `collectstatic`, restarts the application, checks that
  the site works and rolls back when that is safe.
- **Announce** (users): signed-in users see the release notes they have not
  seen yet.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/images/release-flow-dark.svg">
  <img src=".github/images/release-flow-light.svg" alt="Deployment flow: release, signed webhook, database backup, migrate and restart, health check, and rollback if the check fails and it is safe">
</picture>

Everything runs through `manage.py`; every setting lives in the project's
`.env` file.

<img src=".github/images/release-demo.svg" width="100%" alt="Terminal demo: inja_release_prepare drafts the 1.4.0 changelog entry, inja_release_deploy publishes v1.4.0, and the server backs up the database, migrates and reports that the deployment succeeded">

## Contents

[Requirements](#requirements) ·
[Installation](#installation) ·
[Server setup](#server-setup) ·
[Runners](#runners) ·
[What a deployment does](#what-a-deployment-does) ·
[Restart](#restart) ·
[Health check and rollback](#health-check-and-rollback) ·
[Database backups](#database-backups) ·
[Following deployments](#following-deployments) ·
[Deploying without the webhook](#deploying-without-the-webhook) ·
[Releasing a version](#releasing-a-version) ·
[Release notice window](#release-notice-window) ·
[Commands](#commands) ·
[Settings](#settings) ·
[Troubleshooting](#troubleshooting) ·
[Legacy remote updater](#legacy-remote-updater) ·
[Upgrading from inja_update](#upgrading-from-inja_update) ·
[Author](#author) ·
[Development](#development)

## Requirements

- Django 5.2 (LTS) or 6.x, Python 3.10 or later.
- Linux or macOS on the server (POSIX file locks).
- Git on the server, with a working copy that can fetch from GitHub (deploy
  key or access token).
- For backups: `mysqldump` or `mariadb-dump` (MySQL, MariaDB), `pg_dump`
  (PostgreSQL). SQLite needs nothing.

## Installation

On the development machine, from the project root:

**1. Install the package.** Add one of these lines to the project's
`requirements.txt` (the server installs from it too) and run
`pip install -r requirements.txt`.

The wheel from the release page (recommended: ready to install, nothing is
built on the server):

```text
inja-release @ https://github.com/m-shoa/inja-release/releases/download/v1.0.1/inja_release-1.0.1-py3-none-any.whl
```

Or the source code of the tag, which `pip` builds first:

```text
inja-release @ https://github.com/m-shoa/inja-release/archive/refs/tags/v1.0.1.zip
```

To upgrade later, change the version in the line; the wheel's address has it
twice. All versions are on the
[releases page](https://github.com/m-shoa/inja-release/releases).

**2. Add the app** `"inja_release"` to `INSTALLED_APPS`.

**3. Add the settings and the webhook route:**

```bash
python manage.py inja_release_init
```

It adds every missing `INJA_RELEASE_*` setting and `GITHUB_WEBHOOK_SECRET` at
the end of `.env`, and the webhook route to the root `urls.py`. Existing values
and every other line stay as they were, so it is safe to run again.

You do not need to edit `urls.py` yourself. The command writes this into the
first `urlpatterns` list (it needs a literal `ROOT_URLCONF` and a list-based
`urlpatterns`):

```python
from django.urls import include as _inja_release_include, path as _inja_release_path
urlpatterns = [
    _inja_release_path("", _inja_release_include("inja_release.deployment.urls")),
    # ... your routes
]
```

If the route is already there, it is left alone. To add it by hand, use
`path("", include("inja_release.deployment.urls"))`. With `i18n_patterns`, keep
it in a plain `urlpatterns` list: under a language prefix GitHub's `POST` would
be redirected and fail.

**4. Create the tables:** `python manage.py migrate`.

**5. Check these settings in `.env`.** The other defaults usually fit; all of
them are listed under [Settings](#settings).

| Where | Setting | Change it when |
| --- | --- | --- |
| development | `INJA_RELEASE_VERSION_FILE` | the version is not in the Django settings file, for example `version.py` |
| development | `INJA_RELEASE_VERSION_VARIABLE` | the variable is not `APP_VERSION`, for example `__version__` |
| development | `INJA_RELEASE_DEVELOPMENT_BRANCH` | the development branch is not `dev` |
| both | `INJA_RELEASE_BRANCH` | the production branch is not `main` |
| server | `GITHUB_WEBHOOK_SECRET` | always: set a secret |
| server | `INJA_RELEASE_PYTHON_EXECUTABLE` | the site runs in cPanel or another virtual environment |
| server | `INJA_RELEASE_RUNNER` | you want `external` instead of `thread`, see [Runners](#runners) |
| server | `INJA_RELEASE_RESTART_METHOD` | touching `tmp/restart.txt` does not restart the site, see [Restart](#restart) |
| server | `INJA_RELEASE_HEALTH_CHECK_URL` | after the first successful deployment: a page that must answer `2xx` |

**6. Optional: the release notice window.** Releases and deployments work
without it; only the window is missing. It needs three lines, see
[Release notice window](#release-notice-window).

Commit these changes, but not `.env`, and bring them to the server as you do
now: the server needs the package before it can deploy. `.env` is not in Git,
so run `inja_release_init` and `migrate` once on the server too, then continue
with the server setup.

## Server setup

Once, in the server's working copy:

1. **Check out the production branch** (`INJA_RELEASE_BRANCH`, `main` by
   default), with no changes to tracked files. Deployments fast-forward it.
2. **Set the webhook secret** in `.env`:
   `GITHUB_WEBHOOK_SECRET=<python -c "import secrets; print(secrets.token_hex(32))">`.
3. **Python:** `INJA_RELEASE_PYTHON_EXECUTABLE` runs `pip` and `manage.py`.
   Empty means the Python that runs the site. On cPanel set it to the
   virtual environment shown in *Setup Python App*, for example
   `/home/<user>/virtualenv/<app>/3.12/bin/python`.
4. **Choose a runner** ([Runners](#runners)) and restart the application so
   it reads `.env` (Passenger: `touch tmp/restart.txt`).
5. **Check:** `python manage.py inja_release_check_setup` checks the secret,
   every setting, the branch, local changes, the remote, `manage.py`, the
   Python, the data folder, the restart method, the backup tool, the health
   check URL and the webhook route. Fix every `[FAIL]`; `[WARN]` does not
   block. `--offline` skips the two network checks.
6. **Add the webhook** in GitHub, *Settings → Webhooks → Add webhook*:

   | Field | Value |
   | --- | --- |
   | Payload URL | `https://<domain>/api/github-deploy-webhook` (the path `inja_release_check_setup` prints; a trailing slash also works) |
   | Content type | `application/json` (the other type gets `400`) |
   | Secret | the value of `GITHUB_WEBHOOK_SECRET` |
   | SSL verification | enabled |
   | Events | *Just the push event* |

   GitHub sends a `ping` first; the answer `200` with `"status": "ignored"`
   proves the URL and the secret. Pushes to other branches are ignored.

**First test:** leave `INJA_RELEASE_HEALTH_CHECK_URL` empty, push to `main` (or
[release a version](#releasing-a-version)). *Recent Deliveries* in GitHub
should show `202` with `"status": "queued"`; a minute later
`python manage.py inja_release_status` should show `succeeded`.

## Runners

`INJA_RELEASE_RUNNER` decides which process runs a deployment:

| | `thread` (default) | `external` |
| --- | --- | --- |
| Who deploys | a thread in the web process that got the webhook | `manage.py inja_release_worker`, from cron or a service |
| Extra setup | none | a cron job or a service |
| Starts | at once | at the next worker run |
| Best for | shared hosting, trying it out | production |

Both use the same queue and lock, so a deployment never runs twice at once.
With `thread`, the restart may kill the process that deploys: the deployment
is saved as `restarting` first, and the first new web process waits for the
old one to exit, then runs the health check and records the result.

**External runner with cron.** Run the worker once by hand
(`... inja_release_worker --once -v 2`; it prints nothing when idle), then add
this job every minute (cPanel: *Cron Jobs → Once Per Minute*):

```cron
* * * * * cd /home/<user>/<project> && /home/<user>/virtualenv/<app>/3.12/bin/python manage.py inja_release_worker --once >> inja_release_data/cron.log 2>&1
```

A run that finds another deployment in progress exits, so runs never overlap.
`inja_release_check_setup` shows when the worker last ran; startup errors
(such as a wrong Python path) end up in `cron.log`.

**External runner as a service.** Without `--once` the worker keeps running,
checks the queue every 5 seconds (`--interval`) and stops cleanly on
`SIGTERM`. A systemd unit:

```ini
[Unit]
Description=Inja Release deployment worker
After=network-online.target

[Service]
User=deploy
WorkingDirectory=/srv/myproject
ExecStart=/srv/myproject/.venv/bin/python manage.py inja_release_worker
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

The service keeps the package code it started with: restart it after a
release that upgrades `inja_release`. Cron needs nothing, each run starts fresh.

## What a deployment does

Steps run in this order; the first failure stops the deployment.

| # | Step | Runs when |
| --- | --- | --- |
| 1 | `git fetch` and fast-forward to the pushed commit | always |
| 2 | `pip install -r requirements.txt` | the requirements file or the packages folder changed |
| 3 | Database backup | migrations are pending and `INJA_RELEASE_DB_BACKUP` is on |
| 4 | `migrate --noinput` | migrations are pending |
| 5 | `collectstatic --noinput` | `INJA_RELEASE_COLLECT_STATIC` is on |
| 6 | Extra `manage.py` commands | `INJA_RELEASE_EXTRA_MANAGE_COMMANDS` lists any |
| 7 | Restart | always, with `INJA_RELEASE_RESTART_METHOD` |
| 8 | Health check | `INJA_RELEASE_HEALTH_CHECK_URL` is set |

Commands run without a shell; their output goes to the deployment's log with
secrets removed. `INJA_RELEASE_EXTRA_MANAGE_COMMANDS` takes comma-separated
`manage.py` command names only (`compilemessages,clearsessions`); arguments
and other programs are refused.

| State | Meaning |
| --- | --- |
| `queued` | waiting to run |
| `running` | steps 1–6 running |
| `restarting` | restart requested; result after the health check |
| `succeeded` | deployed |
| `unchanged` | commit already checked out; nothing done |
| `superseded` | a newer commit was already deployed; nothing done |
| `rolled_back` | failed and the previous code was restored |
| `failed` | failed and not rolled back; read the error and the log |

A delivery runs only once, whatever GitHub redelivers, except a `failed` one:
redelivering it runs it again from the code it had checked out.

## Restart

| `INJA_RELEASE_RESTART_METHOD` | Action | For |
| --- | --- | --- |
| `file` (default) | touches `INJA_RELEASE_RESTART_FILE` (`tmp/restart.txt`) | Passenger (cPanel, Plesk), uWSGI `touch-reload` |
| `command` | runs `INJA_RELEASE_RESTART_COMMAND` | systemd, supervisor, Gunicorn |
| `none` | nothing | development, special setups |

```dotenv
INJA_RELEASE_RESTART_COMMAND=sudo systemctl restart gunicorn
INJA_RELEASE_RESTART_COMMAND=supervisorctl restart myproject
INJA_RELEASE_RESTART_COMMAND=pkill -HUP -f "gunicorn: master"
```

The command is split like a shell would, but no shell runs it: pipes, `&&`
and variables do not work. If it needs `sudo`, allow exactly that command
without a password in `sudoers`.

## Health check and rollback

Set `INJA_RELEASE_HEALTH_CHECK_URL` to a page that answers `200` without
logging in (the login page, or a health view). After the restart it is
requested up to `INJA_RELEASE_HEALTH_CHECK_ATTEMPTS` times, following
redirects; the first `2xx` means `succeeded`, none means failed.

With `INJA_RELEASE_AUTO_ROLLBACK=safe` (default) a failed deployment, including
a step that fails before the restart such as `collectstatic`, is rolled back
**only when it ran no migrations**: old code on a migrated database can break
in ways a health check does not see. The rollback resets the code to the
previous commit (`git reset --keep`), reinstalls dependencies and reruns
`collectstatic` if this deployment had done so, restarts, checks the health
URL again, records `rolled_back` and blocks the commit. `off` never rolls
back.

A blocked commit is never deployed again automatically. Push a fix, or deploy
it on purpose with `inja_release_apply --commit <full-sha> --force`.

A failed deployment that ran migrations stays `failed`. To go back, restore
the [backup](#database-backups) and run
`inja_release_rollback <version> --accept-migrations` on your development
machine.

## Database backups

When migrations are pending the database is backed up first; if the backup
fails, `migrate` does not run. The engine comes from `DATABASES["default"]`:

| Engine | Tool | File |
| --- | --- | --- |
| MySQL, MariaDB | `mysqldump --single-transaction --routines --triggers --no-tablespaces` | `.sql.gz` |
| PostgreSQL | `pg_dump --format=custom` | `.dump` |
| SQLite | Python's online backup | `.sqlite3` |

Other engines get a clear error: set `INJA_RELEASE_DB_BACKUP=false` and back up
yourself. The password never appears on a command line or in a log (a
temporary `0600` option file for MySQL, `PGPASSWORD` for PostgreSQL).

Backups are kept in `inja_release_data/backups/`, the newest
`INJA_RELEASE_DB_BACKUP_KEEP` (5); the name holds the date, the commit and the
database. To restore:

```bash
gunzip < inja_release_data/backups/<file>.sql.gz | mysql -u <user> -p <database>
pg_restore --clean --if-exists --no-owner -d <database> inja_release_data/backups/<file>.dump
cp inja_release_data/backups/<file>.sqlite3 <db.sqlite3>   # stop the application first
```

## Following deployments

```bash
python manage.py inja_release_status                 # last 10 (--limit N)
python manage.py inja_release_status <delivery-id>   # one deployment
python manage.py inja_release_status <delivery-id> --log
```

The delivery id is the *GUID* in GitHub's *Recent Deliveries*. From anywhere:

```bash
curl -H "X-Inja-Release-Token: <GITHUB_WEBHOOK_SECRET>" \
  https://example.com/api/github-deploy-webhook/status/<delivery-id>/
```

A wrong token and an unknown delivery both get `404`. GitHub shows `202` while
a deployment is queued, running or restarting, `200` when it had already
finished, `500` for `failed` or `rolled_back`. The `inja_release.deployment`
logger gets one line at the start and one at the end of each deployment.

**Data folder.** Everything the package writes is in `inja_release_data/` in the
project root. `INJA_RELEASE_DATA_DIR` puts it elsewhere: an absolute path, or a
path inside the project:

```text
inja_release_data/
├── .gitignore   "*": Git ignores the folder; the project's .gitignore is never edited
├── .htaccess    denies web access on Apache and LiteSpeed
├── backups/     database backups
├── logs/        one log per deployment
└── state/       queue, deployment records, locks
```

Folders have mode `0700`. The newest `INJA_RELEASE_LOG_KEEP` (50) logs and
records are kept. A record holds the delivery id, who pushed, the commits
before and after, changed files, whether dependencies were installed,
migrations applied, the backup file, start and end times, the result and the
log file.

The setting is refused (`inja_release_check_setup` shows why) when the folder
would break the project or be reachable from the web:

- the project folder itself or one of its parents (`/srv/app` or `/srv` for
  the project `/srv/app`); any other place outside the project is fine, such
  as `/var/lib/app/data`;
- an existing folder that holds other files and is not a data folder, such as
  `templates` or `/etc`;
- inside or above `STATIC_ROOT`, `MEDIA_ROOT` or a `STATICFILES_DIRS` entry:
  nginx serves these directly, where `.htaccess` has no effect;
- inside `.git`.

Paths are compared after symbolic links are resolved.

**Moving the data folder.** Move it only with the command, never by editing the
setting alone, so nothing is lost:

```bash
python manage.py inja_release_move_data /var/lib/app/inja_release_data
```

The new folder must be new or empty and pass the checks above. The command does not wait:
it refuses while a deployment is queued or running. It moves
everything (with a copy when the new folder is on another disk; the old folder
is removed only after the copy is complete), then sets
`INJA_RELEASE_DATA_DIR` in `.env`: only the value of its line changes (the last
one, if the name is there twice), or the line is added at the end; every other
line, the file's mode and its owner stay as they were. A missing `.env` is
created. When the setting comes from
the process environment (a systemd unit, a control panel, Docker), which wins
over `.env`, it tells you to change it there instead. Then restart the
application, and the worker with `INJA_RELEASE_RUNNER=external`.

Run it when no push is on the way and restart right after: until the restart,
the running application still uses the old path, and a webhook arriving in
between creates the old folder again.

Logs never hold secrets: the webhook secret, the database password, every
environment variable whose name contains `SECRET`, `PASSWORD`, `PASSWD`,
`TOKEN` or `KEY`, and credentials in URLs are replaced with `***`.

## Deploying without the webhook

`inja_release_apply` deploys at once, in the current process, with the same
steps, lock and records:

```bash
python manage.py inja_release_apply                      # latest commit of the branch
python manage.py inja_release_apply --commit <full-sha>  # one exact commit
```

It exits with an error if the deployment failed or was rolled back. Use it by
hand, when the webhook cannot reach the server, or from CI over SSH:

```yaml
name: Deploy
on:
  push:
    branches: [main]
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: appleboy/ssh-action@v1
        with:
          host: ${{ secrets.DEPLOY_HOST }}
          username: ${{ secrets.DEPLOY_USER }}
          key: ${{ secrets.DEPLOY_SSH_KEY }}
          script: |
            cd /srv/myproject
            .venv/bin/python manage.py inja_release_apply --commit ${{ github.sha }}
```

Use either this or the webhook, not both (the second would end `unchanged`).

## Releasing a version

On the development machine, from the project root, with a clean working tree.

**1. Describe the release** in `changelog.json`, newest first:

```json
{
    "format": 1,
    "labels": {"title": "Changelog", "version": "Version", "new": "Added", "improved": "Changed", "fixed": "Fixed"},
    "releases": [
        {
            "version": "1.4.0",
            "date": "2026-12-15",
            "title": "Customer acceptance",
            "show_popup": true,
            "changes": [{"type": "new", "text": "Customers can accept repair estimates."}]
        }
    ]
}
```

Versions are `MAJOR.MINOR.PATCH`; `type` is `new`, `improved` or `fixed`.
`labels` is optional (English defaults above) and gives the headings of
`CHANGELOG.md` and the notice window, in your users' language.
`"show_popup": false` keeps a release out of the window.

`python manage.py inja_release_prepare [version]` prints the current version,
suggested next versions, the commits since the latest tag and a draft entry
(`Add…` → `new`, `Fix…` → `fixed`, the rest `improved`; merges and
`Bump version` skipped). `--write` puts the draft at the top of
`changelog.json`, creating the file if it does not exist; then rewrite the
entry for users. A new file has no `labels`: add them if your users do not read
English.

**2. Publish:** commit `changelog.json` on the development branch and run
`python manage.py inja_release_deploy 1.4.0 [-m message]`. Before changing
anything it checks that the first entry is `1.4.0` with a title and a change,
that `1.4.0` is above the latest tag and not below the project version, and
that tag `v1.4.0` exists neither locally nor on the remote. It then updates
the development branch, writes the version into the settings file,
regenerates `CHANGELOG.md`, commits and pushes, merges into the production
branch and pushes (which deploys through the webhook), pushes tag `v1.4.0`,
switches back and lists the release's migrations.

**3. Roll back:** `python manage.py inja_release_rollback 1.3.2 [--yes]` makes
the production branch match tag `v1.3.2` exactly (files added later are
removed), commits and pushes it, so the server deploys it. History is not
rewritten. The development branch keeps its code: the rollback is merged into
it with the `ours` strategy. Only tracked files change; media, `.env` and
other ignored files are never touched. The database is not rolled back: if
migrations were added after the target, the command lists them and stops;
restore a backup if needed and rerun with `--accept-migrations`.

`scripts/*.sh` are the former shell versions, kept for reference only.

## Release notice window

Each signed-in user sees, in one window, the notes of the releases with
`"show_popup": true` they have not seen, newest first; closing it marks the
newest as seen. Accounts created after installation start with the current
release seen; older accounts see the latest release once. If `changelog.json`
is missing or invalid, nothing is shown and one warning is logged.

To turn it on, add the context processor
`"inja_release.context_processors.notice"` to `TEMPLATES` in
`settings.py`, the URLs to the root `urls.py` (any prefix), and the template
before `</body>` in your base template:

```python
path("inja-release/", include("inja_release.urls")),
```

```django
{% include "inja_release/notice.html" %}
```

The default window is plain HTML and CSS. To restyle it, create
`templates/inja_release/notice.html` in your project (copy the
package's as a start). It receives `inja_release_notice`:

| Key | Content |
| --- | --- |
| `releases` | unseen releases, newest first: `version`, `title`, `date`, `changes` (`type`, `text`) |
| `labels` | `title`, `version`, `new`, `improved`, `fixed` |
| `seen_url` | `POST` here, with the CSRF token, when the window closes |

## Commands

All run with `python manage.py <command>`; add `--help` for the options.

| Command | Where | What it does |
|---|---|---|
| `inja_release_init` | server | adds the missing settings to `.env` and the webhook route |
| `inja_release_check_setup` | server | checks settings, Git, data folder, restart, backup and health check |
| `inja_release_apply [--commit SHA]` | server | deploys now, without the webhook |
| `inja_release_status [ID] [--log]` | server | recent deployments, or one with its log |
| `inja_release_worker [--once]` | server | runs queued deployments (`INJA_RELEASE_RUNNER=external`) |
| `inja_release_move_data PATH` | server | moves the data folder and sets `INJA_RELEASE_DATA_DIR` in `.env` |
| `inja_release_prepare` | development | commits since the last release and a draft `changelog.json` entry |
| `inja_release_deploy` | development | updates the version, merges into production and tags the release |
| `inja_release_rollback` | development | makes the production branch match an earlier release tag |

The legacy updater's commands are under
[Legacy remote updater](#legacy-remote-updater).

## Settings

Read from `.env` (or the environment). Paths are relative to the project
folder unless absolute. Web processes read `.env` when they start, so restart
after changing it; `manage.py` commands read it every time.

| Variable | Default | Purpose |
| --- | --- | --- |
| `GITHUB_WEBHOOK_SECRET` | required | webhook secret; also the status URL token |
| `INJA_RELEASE_WEBHOOK_PATH` | `api/github-deploy-webhook/` | webhook path (with or without trailing slash) |
| `INJA_RELEASE_PROJECT_DIR` | `.` | working copy to deploy, relative to `BASE_DIR` |
| `INJA_RELEASE_BRANCH` | `main` | the only branch that deploys |
| `INJA_RELEASE_REMOTE` | `origin` | remote to fetch from |
| `INJA_RELEASE_RUNNER` | `thread` | `thread` or `external` |
| `INJA_RELEASE_PYTHON_EXECUTABLE` | running Python | Python for `pip` and `manage.py` |
| `INJA_RELEASE_MANAGE_PY` | `manage.py` | path of `manage.py` |
| `INJA_RELEASE_REQUIREMENTS_FILE` | `requirements.txt` | installed when changed; empty turns installs off |
| `INJA_RELEASE_PACKAGES_DIRECTORY` | `packages` | a change inside also triggers the install; empty turns off |
| `INJA_RELEASE_RUN_MIGRATIONS` | `true` | run `migrate` when pending |
| `INJA_RELEASE_DB_BACKUP` | `true` | back up before migrations |
| `INJA_RELEASE_DB_BACKUP_KEEP` | `5` | backups kept |
| `INJA_RELEASE_COLLECT_STATIC` | `true` | run `collectstatic` |
| `INJA_RELEASE_EXTRA_MANAGE_COMMANDS` | empty | `manage.py` command names after `collectstatic` |
| `INJA_RELEASE_RESTART_METHOD` | `file` | `file`, `command` or `none` |
| `INJA_RELEASE_RESTART_FILE` | `tmp/restart.txt` | file touched by `file` |
| `INJA_RELEASE_RESTART_COMMAND` | empty | command run by `command` |
| `INJA_RELEASE_COMMAND_TIMEOUT` | `600` | seconds per command and backup |
| `INJA_RELEASE_HEALTH_CHECK_URL` | empty (off) | page that must answer `2xx` |
| `INJA_RELEASE_HEALTH_CHECK_ATTEMPTS` | `5` | attempts before failing |
| `INJA_RELEASE_HEALTH_CHECK_INTERVAL` | `1` | seconds between attempts |
| `INJA_RELEASE_HEALTH_CHECK_TIMEOUT` | `30` | seconds per attempt |
| `INJA_RELEASE_AUTO_ROLLBACK` | `safe` | `safe` or `off` |
| `INJA_RELEASE_DATA_DIR` | `inja_release_data` | state, logs and backups; change it with `inja_release_move_data` |
| `INJA_RELEASE_LOG_KEEP` | `50` | logs and records kept |
| `INJA_RELEASE_DEVELOPMENT_BRANCH` | `dev` | development branch (releases) |
| `INJA_RELEASE_TAG_PREFIX` | `v` | release tag prefix |
| `INJA_RELEASE_VERSION_FILE` | Django settings file | Python file holding the version |
| `INJA_RELEASE_VERSION_VARIABLE` | `APP_VERSION` | quoted variable in that file |
| `INJA_RELEASE_CHANGELOG_JSON` | `changelog.json` | release notes, also read by the window |
| `INJA_RELEASE_CHANGELOG_FILE` | `CHANGELOG.md` | generated Markdown changelog; empty value: no Markdown file is written |
| `INJA_RELEASE_LEGACY_ENABLED` | `false` | turns the legacy updater on |

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `403` "Invalid webhook signature" | secrets in GitHub and `.env` differ; fix, restart, *Redeliver* |
| `400` "Invalid webhook JSON" | content type is not `application/json`; change it, *Redeliver* |
| `403` "Webhook secret is not configured" | `GITHUB_WEBHOOK_SECRET` empty for the web process; set it, restart |
| `404` | route missing or path differs; `inja_release_check_setup` prints the path |
| `200` "ignored" | push to another branch, or `ping`; nothing to fix |
| stays `queued` (external) | worker not running; check cron and `inja_release_data/cron.log` |
| stays `restarting` (thread) | no new web process yet; open a page, ask the status URL, or run `inja_release_worker --once` |
| "Fetch the configured branch failed" | server cannot read the repository; test the key or token with `git fetch` |
| "Move to the requested commit failed" | branch diverged or tracked files edited on the server; `git status`, never commit there |
| "Database backup failed" | dump tool missing or user lacks rights; read the log, run `inja_release_check_setup` |
| "was rolled back automatically before" | commit blocked; push a fix or `inja_release_apply --commit <sha> --force` |
| "Another deployment is already running" | wait, then `inja_release_status` |

The full story of any deployment: `inja_release_status <delivery-id> --log`.

## Legacy remote updater

The earlier URL-based updater (models, admin pages, commands) is kept but off
and separate from webhook deployments. To turn it on:

```bash
pip install "inja-release[legacy] @ https://github.com/m-shoa/inja-release/releases/download/v1.0.1/inja_release-1.0.1-py3-none-any.whl"   # adds requests
```

Set `INJA_RELEASE_LEGACY_ENABLED=true`. Its routes join `inja_release.urls`; its
commands are `inja_release_check_updates [--force]` and
`inja_release_apply_update <version> [--user <name>]`.

The update URL (`UpdateSettings.update_url`) returns JSON like this:

```json
{
  "latest_version": "1.1.0",
  "update_available": true,
  "updates": [
    {
      "version": "1.1.0",
      "changes": [
        {
          "type": "file",
          "action": "update",
          "path": "shop/views.py",
          "download_url": "https://example.com/1.1.0/views.py",
          "sha256": "<sha256 of the file>",
          "backup": true
        },
        {"type": "folder", "action": "create", "path": "media/shop"},
        {"type": "script", "file": "after_update.py"},
        {"type": "migration", "app": "shop"}
      ]
    }
  ]
}
```

- The update URL and every `download_url` must be `https://`, redirects included.
- A file with a `download_url` needs its `sha256` (`shasum -a 256 <file>`);
  without a match nothing is written.
- Paths are relative to `BASE_DIR` and stay inside it; scripts are relative to
  `updates/scripts/`. Absolute paths, `..` and links that lead outside are
  refused.
- `POST …/apply/` needs a staff user and a CSRF token.
- `GET …/check/` (staff only) also saves the result of the check in
  `UpdateSettings`; it applies nothing.

## Upgrading from inja_update

The package used to be called `inja_update`. To upgrade a project:

1. Replace the package in the requirements with `inja-release`.
2. Rename in the project: `"inja_update"` → `"inja_release"` in
   `INSTALLED_APPS`; `inja_update.context_processors.release_notice` →
   `inja_release.context_processors.notice`; `inja_update.deployment.urls` and
   `inja_update.urls` → `inja_release.…`; the template include
   `inja_update/release_notice.html` → `inja_release/notice.html`.
3. An overridden notice template moves to
   `templates/inja_release/notice.html` and reads `inja_release_notice`.
4. Run `migrate`. It takes over the old tables with their rows, content types
   and permissions (`*_releasenoticeseen` becomes `*_noticeseen`).

Commands are renamed: `inja_update_release` → `inja_release_deploy`,
`inja_update_deploy` → `inja_release_apply`, and every other
`inja_update_<name>` → `inja_release_<name>`; update cron jobs and services.
`INJA_UPDATE_*` settings are still read, with a warning, until you rename them
to `INJA_RELEASE_*`. The default data folder `inja_update_data/` is renamed to
`inja_release_data/` the first time no deployment is using it (not when a data
folder is set explicitly). The status header is now `X-Inja-Release-Token`.

## Author

Mostafa Shoa — <mostafa.shoa@gmail.com>

Questions and bug reports: GitHub issues. Security problems: please report
them privately (GitHub › Security › Report a vulnerability) or by email, not
in a public issue.

## Development

From the repository root:

```bash
python runtests.py          # add -v 0 for a quiet run
```

Tests use real Git repositories in temporary folders and an in-memory SQLite
database; they need only Git. CI (`.github/workflows/ci.yml`) builds the
wheel, checks its contents and runs the tests against the installed wheel on
Python 3.10–3.13 with Django 5.2 and 6.0.
