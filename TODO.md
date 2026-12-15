# TODO — prepare for the 2028 festival (do in summer 2027)

Notes from the November 2026 dev cleanup. Items are roughly in priority order.

## Email flood limit

The limit is in `save.php:159-168`: count of `email_history` rows per address
`where year(sent) = year(curdate())`, with `$email_limit = 11`. So it resets on
January 1, not at the start of the festival season.

Decision, November 2026: clear the whole table by hand (`delete from
email_history`) so applicants in the categories that are still open get normal
confirmation mail for the rest of the season. The counting and reset questions
below are still open.

- [ ] Decide the reset boundary. January–February confirmation/access-code mail
      for the 2027 festival counts against calendar 2027, so addresses can enter
      the September 2027 window with a partly-used budget. In the 2026 data,
      16 applicant addresses were at the limit on calendar-year counts but only
      7 on September-onward counts. Consider `sent >= '2027-09-01'` (or a
      `fest_year` column) instead of `year(sent)`.
- [ ] Decide whether admin mail should count. `confirm.php`, `rejection.php` and
      `email.php` call `send_email()` without `no_history`, so they consume the
      applicant's budget; only `singletons.php` sets `no_history = 1`.
- [ ] Log suppressions. A suppressed application currently leaves no record
      beyond the `thanks.php?email_suppressed=1` page.
- [ ] Review the limit (11). Check who hit it during the 2027 season and whether
      bands / group coordinators filing several applications need more.
- [ ] Before the window opens, confirm the counter really is zeroed for the new
      calendar year, and that the SMTP credentials in `vars` still work.

## Roster data (neffa_pdb)

- [ ] Refresh `neffa_idx.json` in the aux dir (`./mkindex`) from neffa_pdb.
- [ ] Put `neffadb_passwd` in the aux dir (in place on ai as of Nov 2026, but
      needed on every new dev box). The `pace` branch reads it at load
      (`app.php:14-15`) for the performer DB used by performer/notify/requests
      pages. `pdb` uses `--login-path=pdb` for the same database.

## Security: the PHP side (do at a convenient time, before next season)

The Python program server now has server-side sessions and a CSRF token (see
`server/auth.py`, `server/auth_store.py`, `server/auth_schema.sql`). The old PHP
app still has no effective CSRF defense and no safe session cookie flags. This
one is not tied to the summer; do it when there is a quiet hour.

- [ ] Make `csrf_safe()` real. `psite.php:200` refuses any `insert`/`update`/
      `delete` unless `csrf_safe()` was called, but `$csrf_safe` is never set and
      `csrf_safe()` is not defined anywhere in `~/psite` or `~/apply`, so the
      tripwire never fires.
      - Set `$csrf_safe = 0` at request start (in `app.php`, after `pstart`).
      - Generate a per-session token at login, keep it in `$_SESSION`, and define
        `csrf_safe()` to compare the posted `csrf` field (or an `X-CSRF` header)
        in constant time; set `$csrf_safe = 1` on success, `fatal()` otherwise.
      - Print the hidden field in every form; add one helper so a new form
        cannot forget it.
- [ ] Stop state-changing GETs. `confirm.php`'s form has no `method` (it GETs
      `send_email=1&app_id=…`), `admin.php` reads `$_REQUEST` for `set_year`,
      `refresh_idx` and the filters, and `notify.php` posts a GET form to
      `rejection.php`. Make every write a POST and refuse a GET in the handler.
- [ ] Fix the session cookie flags. The live cookie is
      `Set-Cookie: PHPSESSID=…; path=/` — no `HttpOnly`, no `SameSite`, no
      `Secure`; `session.cookie_httponly` and `session.cookie_samesite` are empty
      in php.ini. Set `session_set_cookie_params(['httponly' => true,
      'secure' => true, 'samesite' => 'Lax'])` before `session_start()`.
- [ ] Regenerate the session id at login (`session_regenerate_id(true)`) and
      destroy the server-side session row at logout.
- [ ] Add an `Origin`/`Referer` check for writes as a second gate.
- [ ] Test it: a POST without the token is refused, a GET cannot change data,
      and the cookie carries the three flags.

## Login transition (program server)

- [ ] When every chair has an email account in `p_users`, set
      `password_login: false` in the program `config.json` so the shared
      password no longer signs in.  The `anonymous` row can stay or be removed.
- [ ] The shared password signs in as `anonymous` at the read-only `FC` level,
      so it cannot reach `/program.py/admin/users`.  It stays on until every
      chair has created an account; only then turn `password_login` off.
- [ ] A schema change goes out in this order: the code first, then
      `server/auth_schema.sql`.  The old code refuses to start a session at a
      level it does not know, so a row updated before the deploy turns that
      person's sign-in into a 500.  (The chair-role migration went out this way
      on production on 2026-12-02: `program@neffa.org` is now `A` and
      `anonymous` is `FC`.)
- [x] Roles are a set per person (2026-12-06, see `API.md`): `p_user_roles`,
      `p_users.access_level` as the main role, the authorized-email page with a
      checkbox per role and a main-role choice, and `/api/v1/me` returning
      `level` and `roles`.  `AD` only with a dance track role, `FC` with every
      chair role, and a role or main-role change deletes that person's
      sessions.  **Deploy order for this change is schema first, then code.**
- [ ] The page builds Working as from `/api/v1/me`'s `roles`, starts on the
      main role, and offers every role to `A` and `admin`; it falls back to
      today's behaviour when the endpoint is missing or answers 401.
- [ ] Nothing stops a Program Chair or admin from removing the last admin row
      or demoting themselves; `p_users` is recoverable from the dump.
- [ ] Read the release's `release-note.txt` before installing it: it names the
      commit, the file sizes, any change to `src/config.json`, and any change
      to the Working-as ids.  Keep the login roles and the served config in
      step with it.
- [ ] After adding any file under `server/` (or anywhere in this repo), run
      `python3 -m pytest tests/test_file_permissions.py`; the DSH tools create
      mode 600, which Apache (`www-data`) cannot read.

## Shared store, first increment (decided 2026-12-06)

The full decision list is at the top of `server/API.md`.  The order to build it:

- [x] Role sets and the main role (done 2026-12-13; schema first, then code).
- [x] The experiment switch (2026-12-13): `store_writes` in the program
      `config.json` is `"admin"`, so only `A` and `admin` may write to the
      store; `/api/v1/me` carries `store: {enabled, writable}` so the page can
      show its shared control only to people who may use it; a chair's write is
      `403 store_closed`.  Chairs' browser saves are untouched.  Production has
      neither the schema nor this code yet.
- [x] `wi` and `del` on event rows (2026-12-14, Lynn's question): the
      what-if copy's key and its deleted-official flag are carried and returned
      only when set.  `p_events` has the two columns; the dev database was
      altered in place (production too once the code is pushed).
- [x] Events are in the store (2026-12-13): `p_events` and `p_audit` from
      `server/grid_schema.sql`, with `GET /api/v1/grid`, create, patch,
      tombstone and restore, the no-op rule, the role header and the audit
      sequence.  Applied on ai only; production waits for the flag work.
- [ ] The companions next, on the same table: `p_overrides` (the page's whole
      row, keyed by the warning key, with `by`/`acc` as roles and `cross`,
      `notified`, `pc`), `p_marks`, `p_workflow` (stage and flagged),
      `p_review` (the set-aside event ids), `p_tags` (one row per evid) plus
      `p_tag_added`, `p_pairs` (one row per pair), and `p_audit` (one row per
      write; its number is the change sequence).
- [ ] `GET /api/v1/grid` returns the seq and the pieces, every row whole plus
      the derived `apmap`; the page loads it once and writes through on every
      change.  No polling yet.  `POST /api/v1/events/batch` writes several
      events and overrides all-or-none, for the Dance Performance lining-up,
      Undo of a multi-event step, Clear, and a change with the overrides it
      voids.
- [ ] Validation is shape plus a hall id from the served `config.json`; no
      schedule rule, no track rule, no lock and no stage rule.  Writes carry
      `X-Neffa-Role`, which the server checks against the person's roles and
      records.
- [ ] An event whose application changes is never deleted; the review list
      holds its id, Put back removes the id, and Clear deletes those events and
      empties the list in one batch.
- [ ] A write that would change nothing is a no-op: 200, the current version,
      no audit row, even with a stale `If-Match`.  Every open browser re-sends
      state it changes on its own at load, and they must not fight over it.
- [ ] The cut is disabled until versions are stored, so a lock and its snapshot
      arrive together.
- [ ] The page needs a diff-and-save layer before any of this can write
      through: the page saves whole objects today and does not know which item
      changed.  Lynn's page PR comes first, against a stub server.
- [ ] Override writes carry the page's whole row: `POST /overrides` with
      `by`/`acc`/`cross`/`evs`/`notified`/`pc`, and an accept is a `PATCH`
      carrying the new `acc`, `pc` and `notified`, because the server does not
      hold the track rule.  `key` is unique per year and test.
- [ ] Later increments: polling on `seq`, comments (fields to match
      `neffa_comments_v1`), priority marks and selection, versions and the cut,
      uploads, exports, change requests, the rejection release.

## Database account (program server)

- [ ] Write the short note to Seth and Josh on why the program server keeps one
      database account.  Points: the Python server is an extension of apply and
      runs in the same Unix account, so a second MySQL user would not be a
      boundary (the PHP credentials are readable from the same files, by the
      same `www-data`); the ADR-003 line "read-only at the database level"
      should be reworded rather than met; the compensating control is that the
      auth code names only `p_users`, `p_login_tokens` and `p_sessions`, which
      `AuthTableScopeTests` asserts, every value reaches SQL as a hex literal,
      and the database is dumped.  Ask whether they want it as an amendment to
      ADR-003 or a note in the minutes.

## Environment / deployment

- [ ] PHP 8.5 on Ubuntu 26.04: `new DateTimeZone("US/Eastern")` (`app.php:18`)
      fatals unless `tzdata-legacy` is installed — PHP reads the system tz
      database, and the `US/*` links moved out of `tzdata`. Either install
      `tzdata-legacy` on every server (done on ai in Nov 2026) or switch the
      code to `America/New_York`.
- [ ] `app.php` requires `../PHPMailer/src`; make sure it is present on deploy
      (the dev box uses a symlink to the `libphp-phpmailer` package).
- [ ] Run `psite mkschema` after deploying a new branch. It added
      `notify.record_ok` here, which is in `schema` but unused by the code.
- [ ] psite is retiring. Known quirks, deliberately not fixed:
      `psite_session()` reads `$options` without `global $options;` (DB sessions
      never register), and `putsess()`/`clrsess()` don't fall back to
      `plain_port` when `ssl_port` is absent.

## Test before the season

- [ ] New application end-to-end, then admin login, CSV download, confirm and
      rejection emails.
- [ ] Email-limit test with a throwaway address (submit 12 times).
- [ ] Check the application-window dates in `app.php` (`mmdd_to_timestamp`
      calls) against the 2028 calendar.
- [ ] Backup/restore drill: `psite do-cron`, S3 sync, `psite restore`.

## Housekeeping

- [ ] `./reset` (`delete from notify`) if notify rows should not carry over.
- [ ] Review `email_history` growth and decide whether to prune old rows.
- [ ] Refresh `~/latest.gz` from production before doing dev work on next
      season's data.
