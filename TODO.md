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
      so it cannot reach `/program.py/admin/users`; confirm that is enough for
      the pilot, then retire it.
- [ ] A schema change goes out in this order: the code first, then
      `server/auth_schema.sql`.  The old code refuses to start a session at a
      level it does not know, so a row updated before the deploy turns that
      person's sign-in into a 500.  (The chair-role migration went out this way
      on production on 2026-12-02: `program@neffa.org` is now `A` and
      `anonymous` is `FC`.)
- [ ] The page's own "Working as" dropdown is not yet tied to the login role.
      The role ids match (`A`, `T`, `P`, `R`, `J`, `F`, `M`, `FC`, `FAM`), so
      the page can preselect the session's role and stop offering the others
      once the write path lands.
- [ ] The page adds the `AD` (All Dance chair) role in v0.2.0; the login roles
      do not have it yet.  Add it to `ROLES`, the authorized-email picker and
      the docs so the two lists agree again.
- [ ] Nothing stops a Program Chair or admin from removing the last admin row
      or demoting themselves; `p_users` is recoverable from the dump.
- [ ] After adding any file under `server/` (or anywhere in this repo), run
      `python3 -m pytest tests/test_file_permissions.py`; the DSH tools create
      mode 600, which Apache (`www-data`) cannot read.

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
