# Program server API, version 1

Base URL:

```
https://apply.neffa.org/program.py/api/v1
```

The development server on `ai.local` runs the same app under Apache at
`http://ai:18411/program.py/api/v1`.  A direct `server/app.py` on 18412 is
optional.  CORS allows the origins in `allowed_origins` in the runtime
`config.json`.

## Authentication (D2)

Accounts live in the apply database (`p_users`; see `README.md` and
`auth_schema.sql`).  The normal sign-in is an email link.  The shared committee
password is the interim way in (`password_login`, on by default); it signs in as
the read-only `anonymous` account.

Each account has one role.  The roles are the page's own "Working as" values
(`A` Program Chair, `T P R J F M` the track chairs, `AD` the All Dance chair,
`FC` and `FAM` read-only), plus `admin`.  `admin` and `A` may both edit the account list; nothing else in
the API differs between them yet.  A role is the string in `level`.

```
POST /program.py/login              email=... (form)
200 HTML: "If that address is on the list, a sign-in link has been sent."
GET  /program.py/login?token=...    the link; sets the session cookie
```

The email goes out through the same SMTP path as the PHP mailer.  The link is
single use and lasts 15 minutes; only its SHA-256 is stored.  A link starts a
30-day server-side session: the cookie holds a random session id, and the email,
level, CSRF token and expiry live in `p_sessions`.

Shared committee password (interim):

```
POST /api/v1/login
Content-Type: application/json

{"password": "..."}

200 {"token": "<session id>", "csrf": "…",
     "user": {"email": "anonymous", "level": "FC"},
     "expiresIn": 2592000}
401 {"error": "invalid_password"}
403 {"error": "password_login_disabled"}
```

The password signs in as `anonymous` at the read-only `FC` level; the
authorized-email page needs an email account.

Login does **not** set the festival year or test/production choice.  That is
under `/settings`.

Send the session id on later calls as either header:

```
X-Neffa-Token: <session id>
Authorization: Bearer <session id>
```

The production page uses the HttpOnly cookie instead and needs no header.
`X-Neffa-Token` is the reliable header under Apache CGI, which may strip
`Authorization`.

```
GET /api/v1/me
200 {"email": "chair@example.org", "level": "T", "csrf": "…",
     "year": 2027, "apply": "production", "schedule": "production",
     "expiresAt": 1790000000}
401 {"error": "not_signed_in"}
```

**CSRF.** Every session has a CSRF token, returned by `/me` and embedded in the
HTML forms.  Every unsafe request (`POST`, `PUT`, `PATCH`, `DELETE`) must send it
in `X-Neffa-CSRF` or a `csrf` form field; missing or wrong is
`403 {"error": "csrf_failed"}`.  The two sign-in entry points are exempt from
the token (there is no session yet) but still get the origin check: an unsafe
request from another origin is `403 {"error": "origin_refused"}`.

```
POST /api/v1/logout
204, Set-Cookie: neffa_program=; Max-Age=0
```

Logout deletes this browser's session row only; other browsers stay signed in.

`year`, `apply` and `schedule` may still be given as query parameters on `/me`
for a one-off read.  The normal way to change them for a session is `PUT
/api/v1/settings` or the Settings page.

## Workspace settings

```
GET  /program.py/settings           HTML form, login required
POST /program.py/settings           year, apply, schedule
GET  /api/v1/settings               current values + choices
PUT  /api/v1/settings               JSON {year, apply, schedule}
```

`apply` is `production` or `test` (the latter is not implemented yet);
`schedule` is `production` or `test`.  The choice is stored in the
`neffa_program_env` cookie for the browser, and returned by the JSON API for
the development frontend.  Login never touches it.

## Implemented

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/login` | password → session (development fallback only) |
| POST | `/api/v1/logout` | end this browser's session |
| GET | `/api/v1/me` | email, level, CSRF token, selected year/environments |
| GET/POST | `/program.py/admin/users` | add, change, remove users (admin or `A`) |
| GET | `/api/v1/settings` | current workspace choices |
| PUT | `/api/v1/settings` | change year/apply/schedule (needs CSRF) |
| GET | `/program.py/settings` | HTML settings form (needs CSRF to save) |
| GET | `/health` | `ok`, no login |
| GET | `/data/Applications-YYYY.csv` | live applications (read-only) |
| GET | `/data/Performers.csv` | live performers |
| GET | `/data/Members.csv` | live memberships |
| GET | `/data/config.json` | halls, days, tracks |
| GET | `/data/Webgrid-2026.tsv` | immutable 2026 history |
| GET | `/version` | source versions and dates |

## Developer API console

```
GET /program.py/apitest
```

An authenticated HTML page with one editable form per endpoint, a token box, and
a response panel.  It is for the single superuser now; a separate developer
role can gate it later.  Set `"apitest": false` in `config.json` to hide it.
It is deliberately a small hand-written page rather than Swagger/OpenAPI, which
would add a runtime dependency and a build step.

The login page honours `?next=` for a path inside the app, so
`/program.py/apitest` returns there after sign-in.  External URLs are ignored.

## Planned next: workspace save

One superuser first; the frontend sends the whole mutable state and the server
diffs and journals it.  See the data briefing for the full shapes.

```
GET /api/v1/workspace?year=2027&schedule=production
PUT /api/v1/workspace?year=2027&schedule=production
```

```
GET → {
  "version": 12, "year": 2027, "schedule": "production",
  "events": [{"id": 41, "day": "S", "hall": 0, "start": 870, "length": 60,
              "evids": ["T297b"], "kind": "event", "version": 3}],
  "overrides": [{"eventId": 41, "rule": "CC-01", "subjectHash": "...",
                 "reason": "...", "by": "Program Chair", "crossTrack": false}],
  "workflow": {"state": "dance_wip", "flagged": []},
  "selection": {"T297b": {"priority": "S", "status": "shortlisted",
                          "rejectionReason": null}},
  "requests": [], "matching": {"slots": [], "next": 1, "pick": "T"},
  "reviewed": {"asOf": "...", "seen": {}}
}

PUT → {"baseVersion": 12, "events": [...], "overrides": [...],
       "workflow": {...}, "selection": {...}, "requests": [...],
       "matching": {...}, "reviewed": {...}}
200 {"version": 13, "savedAt": "..."}
409 {"error": "version_conflict", "version": 14}
```

Planned supporting resources:

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/v1/comments` | event/slot threads; `parentId` for replies |
| POST | `/api/v1/comments/{id}/resolve` | mark a debate resolved |
| GET | `/api/v1/versions` | saved snapshots, metadata |
| POST | `/api/v1/versions` | save the current workspace with a note |
| POST | `/api/v1/versions/{id}/restore` | restore, with an automatic backup |
| GET | `/api/v1/changes?since=N` | poll for changes after a sequence number |
| GET | `/api/v1/history/{type}/{id}` | all changes to one element |
| GET | `/webgrid.tsv` | generated output for the current workspace |

## Rules

- Applications, performers, members and `Webgrid-2026.tsv` are read-only inputs.
- The schedule, selection, versions, overrides, comments and journal are the
  new stored data.
- Conflicts and counts are computed, never stored.
- Every write records an entry in `program_change`: who, what, when, before/after.
- `year` and `test_flag` are part of the key for all new scheduling data.
- No local copy of the new data: the server is the store.
