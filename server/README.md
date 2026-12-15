# NEFFA Scheduler: server

The user-facing name is **NEFFA Scheduler**: what a chair reads says Scheduler.
The code, the URL (`/program.py/`) and the address `program@neffa.org` keep
their names, and so do the tables and settings.

This is the Python server that puts the program committee's booking canvas on
`apply.neffa.org`, backed by live data.  The canvas is still the prototype and
still saves a chair's grid in their browser.  This server replaces the
prototype's snapshot of applications with the live `apply_neffa_org` data and
the live performer list.

It is deliberately small: Python 3.12, the standard library, and the
pre-installed `MySQLdb`.  No pip, no framework, no long-running process.

## Public URL

```
https://apply.neffa.org/program.py/
```

`program.py` at the site root is a trampoline; every real file is in
`server/`.  Apache must never serve `server/`; the `.htaccess` there returns
403.  Do not remove it.

The JSON contract for Lynn's AI is in [`API.md`](API.md).

## What it serves

| URL | What |
| --- | --- |
| `/program.py/` | the built prototype page, with no embedded data |
| `/program.py/user-guide.html` | the track chair guide, built with the page |
| `/program.py/digests.html` | the weekly digests, when the build made them |
| `/program.py/login` | the email sign-in form; `?token=` completes a link |
| `/program.py/api/v1/login` | password → session (development fallback only) |
| `/program.py/api/v1/me` | email, main role, roles, CSRF token and selected workspace |
| `/program.py/api/v1/grid` | the year's stored work: events, their sequence number |
| `/program.py/admin/users` | add or remove an address, choose its roles and its main role (admin or Program Chair) |
| `/program.py/settings` | festival year and test/production choice |
| `/program.py/api/v1/settings` | JSON version of the same |
| `/program.py/apitest` | developer API console (login required) |
| `/program.py/data/config.json` | halls, days and tracks for the page |
| `/program.py/data/Applications-2027.csv` | live applications, contact details removed |
| `/program.py/data/Performers.csv` | live performer list |
| `/program.py/data/Members.csv` | live group memberships |
| `/program.py/data/Webgrid-2026.tsv` | last year's published grid, if present |
| `/program.py/data/Webgrid-2027.tsv` | this year's grid, if present |
| `/program.py/version` | small JSON for a future auto-refresh |
| `/program.py/health` | `ok`, for a quick check |

The page finds `data/` beside itself, so the relative URL works without a
`<base>` tag.  `Data as of` in the page title comes from the `Last-Modified`
header of the newest data file.

## The shared store (D3, first increment)

The store is a new set of `p_` tables in the apply database; `grid_schema.sql`
creates them.  The first cut holds the events and their audit rows:

```
GET  /api/v1/grid?year=2027&test=0     the events, the seq, empty companions
POST /api/v1/events                    create; the page sends a temporary id
PATCH /api/v1/events/{id}              If-Match names the version read
DELETE /api/v1/events/{id}             a tombstone; the row stays
POST /api/v1/events/{id}/restore       bring a tombstone back
```

Every write carries `X-Neffa-Role` and must name a role the person holds; `FC`
and `FAM` may not write.  A write that would change nothing is a no-op: it
returns the current version and writes no audit row, which is what keeps every
open browser from fighting over the state it changes on its own at load.  A
stale `If-Match` on a real change is `409` with the current row.  Every real
write leaves one `p_audit` row, and the audit number is the `seq` the page
reads; that is the sequence polling will use later.

**While the store is an experiment**, `store_writes` in the program
`config.json` says who may write: `"off"` (nobody), `"admin"` (the default: only
`A` and `admin`) or `"all"` (every chair).  `/api/v1/me` carries
`store: {"enabled": ..., "writable": ...}`, so the page can hide its shared
button for anyone who may not use it, and a chair's write is
`403 {"error": "store_closed"}` rather than a silent failure.  Chairs keep
saving in their browser exactly as they do now; nothing about their work
changes while this is `"admin"`.

Event rows carry the page's extra fields unchanged: `na`, `lk`, `l`, `fam`,
`o`, `ap`, and the what-if copy's `wi` and `del` (SYNC-19, added 2026-12-14).

The companions (overrides, marks, workflow, review, tags, pairs) and the batch
call come next, as `API.md` describes.  The page does not call any of this yet.

## Auth (D2)

Accounts live in the apply database, not in `config.json`.  The schema is in
[`auth_schema.sql`](auth_schema.sql); run it once:

```
mysql apply-pace < server/auth_schema.sql
```

It creates `p_users`, `p_login_tokens` and `p_sessions`, and seeds Lynn's
Program Chair account (`program@neffa.org`), the admin account
(`pace.willisson@gmail.com`) and the shared read-only account `anonymous`.

Sign-in is by email: `/program.py/login` shows an email box, the link goes out
through the same SMTP credentials as the PHP mailer (`vars.smtp_cred`), and the
link starts a 30-day server-side session.  The cookie holds a random session id;
the level, CSRF token and expiry live in `p_sessions`.  Every write repeats the
session's CSRF token in `X-Neffa-CSRF` (or a `csrf` form field), and an unsafe
request from another origin is refused.

Config keys (all optional; defaults shown):

| Key | Default | Meaning |
| --- | --- | --- |
| `password_login` | `true` | the interim shared committee password (signs in as `anonymous`, read-only) |
| `session_days` | `30` | how long a browser stays signed in |
| `mail_delivery` | `"smtp"` | `"log"` writes the link to the server log instead |
| `smtp_host` | `email-smtp.us-east-1.amazonaws.com` | the PHP mailer's host |
| `smtp_port` | `587` | |
| `smtp_from` | `program@neffa.org` | |
| `login_url_base` | `https://apply.neffa.org/program.py` | the base of the emailed link |

On the development host, `mail_delivery: "log"` and
`login_url_base: "http://ai:18411/program.py"` let you sign in without sending
mail: the login page shows the link in its notice box, and it is also written to
Apache's error log.

The shared committee password is back for the transition.  It is on by default
(`password_login`), the login page shows it under the email form, and it signs
in as the `anonymous` account at the read-only `FC` level; the authorized-email
page needs an email account.  The form is also at `/login?password=1`, and the
JSON API at `POST /api/v1/login`, using the two password hashes in `config.json`.
Set `password_login` to false once every chair has an email account.

The served page carries a small account menu in the top-right corner (a
head-and-shoulders icon).  Its Logout ends only this program session; the PHP
application's own session cookie is separate and is not touched.

## Where the data comes from

- **Applications:** the old app's own exporter,
  `download.php?direct_download=<key>&download_csv=1&year=YYYY`.  Using the
  old exporter keeps the 95-column format exactly right.  The download key is
  read from `vars` on the server and never sent to the browser.
- **Performers and members:** `neffa_pdb` on
  `neffaprog.neffa.dreamhosters.com`, using the read-only `pace_willisson`
  account whose password is in `~/aux/neffadb_passwd`.
- **Settings:** `~/program/web/config.json`, copied from the prototype's
  `src/config.json`.
- **Grids:** the 2026 history is bundled at `server/data/Webgrid-2026.tsv`
  (copied from `~/aux/webgrid.tsv` on apply.neffa.org).  The 2027 production
  grid, if needed, is a manual export in `~/program/schedule/`.

Nothing is cached for an hour.  Each data request does one cheap version query:

```
applications: SELECT COUNT(*), MAX(ts), MAX(app_id) FROM json WHERE ...
performers:   SELECT COUNT(*), MAX(updated) FROM performers
members:      SELECT COUNT(*), MAX(updated) FROM members
```

The `json` table is append-only, so any application save changes the count.
If the version is unchanged, the cached file is served.  If it changed, the
file is rebuilt.  The cache lives in `~/program/cache/` and can be deleted at
any time.

## Runtime layout

Everything mutable is outside the web root:

```
~/program/
  config.json      config, two fallback password hashes, a cookie secret (0600)
  cache/           generated data, mode 0700, safe to delete
  schedule/        Webgrid-2026.tsv, Webgrid-2027.tsv, Webgrid-2027-test.tsv
  web/
    index.html     the prototype built with `node tools/build.js --no-data`
    config.json    copied from the prototype's src/config.json
```

The repository contains only code: `program.py` and `server/`.

## First-time setup

On `apply.neffa.org`, as `neffapace`:

```bash
mkdir -p ~/program/{cache,schedule,web}

# Build the page on the machine that has the prototype repo, then copy these
# two files to ~/program/web/ on the server:
#   node tools/build.js --no-data
#   dist/deploy/index.html   -> ~/program/web/index.html
#   src/config.json          -> ~/program/web/config.json

python3 ~/apply.neffa.org/server/tools/set_password.py

# The account tables, and the two seeded admins (see Auth (D2)):
mysql apply-pace < ~/apply.neffa.org/server/auth_schema.sql
```

Then open `https://apply.neffa.org/program.py/`.

The password is only the development fallback now; the normal sign-in is the
email link.  There are **two independent password slots**, so one person can
change theirs without locking the other out.  Set slot 1 first, then slot 2 if
needed:

```bash
python3 ~/apply.neffa.org/server/tools/set_password.py --slot 1
python3 ~/apply.neffa.org/server/tools/set_password.py --slot 2
```

Each run asks twice and writes one scrypt hash.  The cookie secret is kept, so
existing sessions survive a password change; add `--rotate-sessions` to sign
everyone out.  Production config stays mode 600; the Apache dev runtime needs
`--mode 644`.

## Choosing the year and environment

Use the settings page:

```
/program.py/settings
```

It sets the festival year, the applications environment (`production` or
`test`) and the scheduling environment.  Login only authenticates; it never
sets the workspace.  The choice is kept in the `neffa_program_env` cookie for
the browser, and `GET/PUT /api/v1/settings` exposes the same values to the
development frontend.

- `apply=production` reads `test_flag=0`; `apply=test` reads `test_flag=1`.
  **Test applications are not implemented yet**, because the old exporter has
  no parameter for the test flag.  The data model and URLs already allow it.
- `schedule=production` reads `Webgrid-2027.tsv`;
  `schedule=test` reads `Webgrid-2027-test.tsv`.  `Webgrid-2026.tsv` is the
  same in both.

The prototype frontend has no user icon yet.  The request to Lynn's AI is to add
one whose click goes to `/program.py/settings`.

## Local copy for Lynn

The server exposes the same files to a script, so a local prototype can have
the live data without CORS:

```bash
python3 server/tools/pull_live_data.py --out /path/to/program-v2-prototype/data
```

It asks for the committee password, logs in, and writes `config.json`,
`Applications-2027.csv`, `Performers.csv`, `Members.csv`, and the webgrid files
it finds.  It preserves the server's `Last-Modified` times, so `Data as of`
stays correct.  It uses only the standard library and works on Windows, macOS
and Linux.

- Windows: double-click `pull-live-data.bat` (Python 3 required).
- macOS: double-click `pull-live-data.command`.
- To set the password without a prompt for automation, put it in
  `NEFFA_PROGRAM_PASSWORD`.

To view the local copy, serve the prototype folder over HTTP (opening the file
by double-click skips the server-data lookup):

```bash
cd /path/to/program-v2-prototype
python3 -m http.server 8000
# open http://localhost:8000/
```

## Development on ai.local

The development copy uses Apache on **port 18411**, the same host and port as
the PHP dev app, with the program server under `/program.py/`:

```
http://ai:18411/program.py/
http://ai:18411/program.py/apitest
```

`psite install` rewrites `TMP.conf` and the vhost, so the dev CGI settings live
in a **separate Apache conf** that it does not touch.  The file is versioned
here as `server/dev-apache.conf`:

```bash
sudo cp server/dev-apache.conf /etc/apache2/conf-available/neffa-program-dev.conf
sudo a2enconf neffa-program-dev
sudo a2enmod cgi
sudo apache2ctl configtest && sudo systemctl reload apache2
```

It sets `AddHandler cgi-script .py`, `AcceptPathInfo On`,
`SetEnv PROGRAM_HOME /home/pace/program-web`, and denies HTTP access to
`server/`.  Re-run the `cp`/`a2enconf` only if the file changes.  `program.py`
runs as `www-data`.

The runtime is separate from `~/program-dev`:

```
~/program-web/
  config.json          mode 644 so www-data can read it
  web/index.html       the no-data prototype build
  web/config.json
  schedule/            2027 exports, if any
```

Apache's systemd sandbox makes `/home` read-only for CGI, so the cache must
live elsewhere.  Set it in `~/program-web/config.json`:

```json
{
  "mysql_login_path": "",
  "mysql_db": "apply-pace",
  "mysql_home": "/home/pace",
  "download_url": "http://localhost:18411/download.php",
  "cache_dir": "/tmp/neffa-program-cache",
  "allowed_origins": [
    "http://ai:18411", "http://k.pacew.org:18411"
  ]
}
```

Set the two passwords with the mode the Apache runtime needs:

```bash
cd ~/apply
python3 server/tools/set_password.py --config ~/program-web/config.json --slot 1 --mode 644
python3 server/tools/set_password.py --config ~/program-web/config.json --slot 2 --mode 644
```

The cookie secret is preserved, so setting one slot does not sign out sessions
using the other.  Add `--rotate-sessions` only when you want to sign everyone
out.

The empty login path makes the `mysql` client use the local account's default
socket.  The local PDB is not present; `pdb_password_file` fails, so
`/version`, `Performers.csv` and `Members.csv` return 503 locally.  Point it at
a local copy or use an SSH tunnel to `neffaprog.neffa.dreamhosters.com`.

A direct `server/app.py` on 18412 is still possible for API-only work, but the
primary dev URL is 18411.

The dev frontend signs in with:

```bash
curl -sS -X POST -H 'Content-Type: application/json' \
  -d '{"password":"..."}' http://ai:18411/program.py/api/v1/login
```

and sends the returned token as `X-Neffa-Token` (or `Authorization: Bearer`).
CORS is allowed only for the configured origins.  `GET /api/v1/me` returns
`{"email","level","roles","csrf","year","apply","schedule","expiresAt"}`.
`level` is the person's main role and `roles` the list the page may offer,
main role first: one of the page's Working-as ids (`A`, `T`, `P`, `R`, `J`,
`F`, `M`, `AD`, `FC`, `FAM`) or `admin`.  `A` and `admin` get every role.
Login does not choose a workspace; call `PUT /api/v1/settings` or use
`http://ai:18411/program.py/settings`.

## Tests

No database, no network:

```bash
cd ~/apply.neffa.org
python3 -m unittest discover -s server/tests -v
python3 -m pytest tests/test_file_permissions.py -q
```

The pytest catches a file that is not readable by everyone, or executable by
the owner but not by the group and the world.  The DSH file tools create mode
600, and Apache runs the server as `www-data`, so a 600 module is an instant
500; the test fails before that happens.

## Security notes

- `server/` returns 403 by HTTP; the code is read only by the trampoline.
- `config.json` is mode 0600 and holds the password hash and cookie secret.
  Nothing secret is in git.
- The session cookie is HttpOnly, Secure, SameSite=Lax, scoped to
  `/program.py`, and holds a random session id; the database stores its SHA-256.
- Every unsafe request needs the session's CSRF token (`X-Neffa-CSRF` or a
  `csrf` form field), and a real foreign `Origin` is refused.  The two sign-in
  entry points are exempt from the token but not the origin check.  Responses
  use `Referrer-Policy: same-origin`, not `no-referrer`: Chromium sends
  `Origin: null` on a same-origin form POST from a no-referrer page.  A null
  origin is treated as unattributed and allowed; the CSRF token (or, on the
  login form, the password or emailed link) is the credential.
- `/program.py/apitest` is a developer console behind the same login.  Set
  `"apitest": false` in `config.json` to hide it; a separate developer role can
  gate it later.
- Applicant email, phone, access codes and links are blanked; contact details
  inside free text are replaced with `[contact removed]`.  Rejection text is
  reduced to the word `rejected`; the loader only needs to know the flag.
- The cache holds names and notes.  Keep `~/program/` out of the web root and
  out of any repository.
- Accounts are per email in `p_users`, with one or more roles each.  The roles are the
  page's own "Working as" values (`A` Program Chair, `T P R J F M` the track
  chairs, `AD` the All Dance chair, `FC` and `FAM` read-only), plus `admin`.
  `admin` and `A` both reach `/program.py/admin/users`, where each row has a
  checkbox per role and a main role; a change signs that person out of every
  browser.  The old level `user`, which the shared password signed in as before
  the chair roles, is still accepted on a row restored from an older dump.  The
  shared committee password is the interim way in (`password_login`, default
  on) and stays until every chair has an account; it signs in as `anonymous` at
  level `FC`, so it cannot reach the authorized-email page.
- A person holds several roles in `p_user_roles`, and the role in
  `p_users.access_level` is the main one: the role a sign-in starts on.  A
  chair role is always held with `FC`, so the read-only All Tracks view stays
  (PLAT-03), and `AD` is only ever held with a dance track role.  The page will
  build Working as from `/api/v1/me`'s `roles`: `A` and `admin` get every role,
  everyone else only their own.  `API.md` has the full decision list.
- **Deploy order for this change is the reverse of the usual one**: run
  `server/auth_schema.sql` first (it only adds `p_user_roles` and backfills
  it), then pull the code.  The old code ignores the table; the new code
  cannot start without it.

## Current limitations

- Read-only: the page still saves the grid in the browser's localStorage.
  There is no server workspace, event store, shared version, override or
  workflow state yet.
- Two password slots and one superuser role are still in `config.json` for the
  development fallback; the normal sign-in is a per-email account.  The role is
  recorded per account and shown on the authorized-email page, but the page's
  Working-as dropdown does not read it yet, so a chair can still pick another
  track.  The role-set work replaces that with a list read from
  `/api/v1/me`.
- Test applications are not implemented.
- The 2027 grid file is a manual export; 2026 history is bundled.
- The page does not poll `/version` yet; reload to see new applications.
- The account admin page is at `/program.py/admin/users`; the command-line
  password tool remains for the development fallback.

## Next steps

The server is structured so the write path can be added without rewriting the
data layer:

1. Event-by-event saving (decided 2026-12-06): `GET /api/v1/grid` loads the
   year's work once, and `POST`/`PATCH`/`DELETE` on `/api/v1/events` write one
   row at a time, with an id assigned by the server, a version per row and a
   tombstone for a removal.  Overrides, Not This Year marks, the workflow
   state, tags and pairs come with it, one item at a time.  Every write leaves
   one audit row.  The store starts empty; nothing is imported from a browser.
2. `GET /changes?since=N` polling on the audit sequence, so chairs see each
   other's edits without reloading.
3. Server-side versions and snapshots.
4. A Python rules module, with the JavaScript rules as the test oracle.
5. `webgrid.tsv` export from the stored work, with the golden-file test.
