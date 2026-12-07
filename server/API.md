# DRAFT: Program server API

**DRAFT.** This file was a guess when it was first written on 2026-11-21. It is
rewritten here on 2026-12-03, after the chair roles, the v0.2.0 page and the
user guide went live, and it still mixes three different kinds of statement:

| Kind | Marked as | Trust it for |
| --- | --- | --- |
| Built and running on ai and apply.neffa.org | **(implemented)** | what the server does today |
| Decided, not built yet | **(decided)** | what will be built, not the shapes |
| Invented to show a coherent picture | **(guess)** | the shape only: paths, payloads, columns |

The paths, payloads, table columns and error shapes of the write API are still
invented.  The auth design, the role names, the database choice and the pages
beside the page are decided, and the sections about them are accurate.

**What changed since the first guess**

- Access levels are no longer `admin` and `user`.  They are the page's own
  Working-as ids, plus `admin`; `A` (Program Chair) and `admin` have the same
  rights over the account list.  `user` is retired.
- The page can learn the signed-in role from `/api/v1/me`.  The fetch shape and
  the locking rules are **(decided)**, the details are being settled.
- The server now serves the guide and the digest page beside the page, behind
  the same sign-in.  They are HTML, not JSON, but they are part of this surface.
- The server uses one database account, not a read-only one.  Its writes are
  confined to three `p_` tables and a test asserts it.
- The page's data loader and its notices are written down here, because the
  `/data/` responses are a contract the page depends on.

Base URL:

```
https://apply.neffa.org/program.py/api/v1
```

The development server runs the same app under Apache at
`http://ai:18411/program.py/api/v1`.  CORS allows the origins in
`allowed_origins` in the runtime `config.json`.

## Who calls this

| Caller | Signs in with | Notes |
| --- | --- | --- |
| The page (booking canvas) | HttpOnly session cookie | Sends `X-Neffa-CSRF` on every write |
| The Settings page | The same cookie | HTML, not JSON |
| The authorized-email page | The same cookie, `admin` or `A` | Add an address, change a role, remove one |
| The API console at `/program.py/apitest` | The same cookie, or a token | One form per endpoint |
| Scripts and the test suite | `Authorization: Bearer` or `X-Neffa-Token` | Apache CGI may strip `Authorization` |

## Accounts and sign-in (implemented, D2)

One table in the apply database, beside `json` and `vars`:

```sql
create table p_users (
  email        varchar(255) not null primary key,
  access_level varchar(16)  not null default 'FC',
  last_activity timestamp   null,
  created      timestamp    not null default current_timestamp
);
```

`access_level` holds one role id.  The ids are the page's own Working-as values
(`roleOptionsHtml` in `src/view/toolbar-lists.js`), so a sign-in role and a
Working-as role mean the same thing:

| id | Label | Rights |
| --- | --- | --- |
| `A` | Program Chair (all tracks) | the whole page, and the account list |
| `T` `P` `R` `J` `F` `M` | the six track chairs | the page only |
| `AD` | All Dance chair (owns Contra & square, Couple dance, International & more) | the page only |
| `FC` | All Tracks (read-only) | the page, read-only |
| `FAM` | Family chair (read-only, all tracks) | the page, read-only |
| `admin` | system role, no Working-as view | the account list; the page starts as `A` |

`p_users` is seeded with `program@neffa.org` (`A`), `pace.willisson@gmail.com`
(`admin`) and the shared read-only account `anonymous` (`FC`).  The retired
level `user` is still accepted on an old row so a restored dump cannot break a
sign-in, but it is never offered.

`GET /program.py/login` is a small Python page: an email box and a Login
button, with the shared committee password form below it while the accounts are
introduced.  The shared password signs in as `anonymous` (`FC`), so it cannot
reach the authorized-email page.

```
POST /program.py/login
email=chair@example.org

200 HTML: "If that address is on the list, a sign-in link has been sent."
```

The same answer comes back for an address that is not in `p_users`, so the page
does not reveal who is on the list.  No mail is sent for an unknown address.

For a known address the server mails a link:

```
https://apply.neffa.org/program.py/login?token=<random>
```

sent through the same SMTP path as the PHP mailer, with a Python mail module
instead of PHPMailer.  The database stores only the token's SHA-256; the link is
single use and expires in 15 minutes.  One link per address per minute in
production; on ai, `mail_delivery: "log"` sends no mail and skips the wait.

```
GET /program.py/login?token=...
302 Set-Cookie: neffa_program=<session id>; HttpOnly; Secure; SameSite=Lax; Max-Age=2592000
    Location: /program.py/          (or the ?next= path, if one was given)
```

The cookie holds a random session id; the database stores only its SHA-256.  The
email, role, CSRF token and expiry live in `p_sessions`.  A browser with the
cookie never has to sign in again for 30 days.  The same person may sign in on
several browsers at once: each has its own session.  Signing out deletes that
one session row and clears that browser's cookie; the others keep working.

Deleting a user, or changing their role, deletes their sessions, so the change
takes effect at once rather than when the cookie expires.

```
POST /api/v1/logout
204, Set-Cookie: neffa_program=; Max-Age=0
```

```
GET /api/v1/me
200 {"email": "chair@example.org", "level": "T", "csrf": "…",
     "year": 2027, "apply": "production", "schedule": "production",
     "expiresAt": 1790000000}
401 {"error": "not_signed_in"}
```

`level` is the role id above.  `year`, `apply` and `schedule` may be given as
query parameters for a one-off read; the normal way to change them is `PUT
/api/v1/settings`.  `last_activity` is updated when the person signs in.  The
shared password has a separate JSON entry point:

```
POST /api/v1/login      {"password": "..."}
200 {"token": "…", "csrf": "…",
     "user": {"email": "anonymous", "level": "FC"}, "expiresIn": 2592000}
401 {"error": "invalid_password"}
403 {"error": "password_login_disabled"}
```

Send the session id on later calls as `X-Neffa-Token: <session id>` or
`Authorization: Bearer <session id>`.  The page uses the HttpOnly cookie instead
and needs no header.

**CSRF.** Every session has a random CSRF token, returned by `/api/v1/me` and
embedded in every HTML form.  Every unsafe request (`POST`, `PUT`, `PATCH`,
`DELETE`) must repeat it in `X-Neffa-CSRF` or in a `csrf` form field; a missing
or wrong value is `403 {"error": "csrf_failed"}`.  The two sign-in entry points
(`/login` and `/api/v1/login`) are exempt because there is no session yet, but
they still get the origin check.

**Origin check.** An unsafe request that carries a real `Origin` (or `Referer`)
must name one of `allowed_origins` or the request's own host; anything else is
`403 {"error": "origin_refused"}`.  A request with no `Origin` (a script or the
test suite) is allowed, and so is `Origin: null`: Chromium sends null on a
same-origin form POST from a page with `Referrer-Policy: no-referrer`, so null
means "unattributed", not "another site".  The CSRF token is the primary
defense and this is the second.

### The page reading the signed-in role (decided, details open)

The page starts on the role in its Working-as dropdown and lets a chair change
it.  It should instead start on the signed-in person's role:

- The page fetches `api/v1/me` relative to itself (that resolves to
  `/program.py/api/v1/me`) and reads `level`.
- If the endpoint is missing, answers 401, or does not answer, the page behaves
  exactly as it does today: no notice, free dropdown, its usual starting role.
  It also runs on a server with no such API, so this path must stay silent.
- Track chairs (`T P R J F M`) and `AD` get their role preselected and locked.
  `A`, `FC` and `FAM` get it preselected and may still switch; `admin` starts
  as `A` and may switch.
- If the session's role is not in the page's track list (a track removed from
  `config.json`), the page starts on `A` and says so rather than guessing.
- The lock is presentation, not enforcement.  Until the write API lands, the
  server does not check track ownership; the page's own rules still decide what
  may be edited.

Open, to settle with Lynn: whether `AD` locks (leaning yes), whether `FC` and
`FAM` stay free, and whether the page fetches `/api/v1/me` or the server writes
the role into the page (`window.__SESSION_ROLE__`).  The fetch is the agreed
direction.

## Documents beside the page (implemented)

Both are HTML, served from the page's own folder, behind the same sign-in, with
the account menu added before the last `</body>`:

```
GET /program.py/user-guide.html      the track chair guide
GET /program.py/digests.html         the weekly digests, when the build made them
```

A missing file is `404 Not found.`.  An unsigned visitor is redirected to
`/program.py/login?next=<path>` and comes back to the document.  `next` must be
a path inside the app; external URLs are ignored, and a fragment is dropped.

The page's help popup links to `user-guide.html` and `digests.html` with a
relative address, which is why they must sit beside `index.html`.

## Authorized emails (implemented, D2)

```
GET  /program.py/admin/users            HTML list, admin or A
POST /program.py/admin/users            email, level, action=add|save|remove, csrf
```

The page lists every address with its role and a role picker on each row; the
add form requires a role.  `admin` and `A` reach it; every other role gets
`403`.  Adding an address lets it sign in.  Removing one stops new sign-ins,
deletes its sessions and its pending sign-in links.  Changing a role deletes
that person's sessions, so the change lands at once.

The role picker offers the ids above, never the retired `user`; a row that
already holds `user` keeps it selectable so the page does not claim a role the
database does not have.

## Workspace settings (implemented)

```
GET  /program.py/settings           HTML form, login required
POST /program.py/settings           year, apply, schedule
GET  /api/v1/settings               current values + choices
PUT  /api/v1/settings               JSON {year, apply, schedule}
```

`apply` is `production` or `test` (the test applications are not built yet);
`schedule` is `production` or `test`.  The choice is stored in the
`neffa_program_env` cookie for the browser.  Login never touches it.

## Read-only inputs (implemented, the page's contract)

Applications, performers, members, the 2026 grid and the 2027 grid are inputs.
The server never writes them (SYNC-01, SYNC-20, SYNC-27, SYNC-31).  Contact
details never leave the server (SYNC-04, SYNC-16).

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/data/Applications-2027.csv` | live applications, contact details removed |
| GET | `/data/Performers.csv` | live performers |
| GET | `/data/Members.csv` | live memberships |
| GET | `/data/config.json` | the page's settings: halls (with stable ids), days, rules, tracks |
| GET | `/data/Webgrid-2026.tsv` | immutable 2026 history |
| GET | `/data/Webgrid-2027.tsv` | in-flight grid, replaced whole by an export |
| GET | `/data/` | a listing with a link per available file |
| GET | `/version` | source versions and dates |
| GET | `/health` | `ok`, no login |

What the page expects of these responses, in order, because it depends on each:

- It tries `data/<name>` and then `/data/<name>` for a fixed list of names,
  then reads the folder listing and tries any `.csv` or `.tsv` link in it.  A
  404 for a name it probes is normal and silent.
- A response whose `Content-Type` is `text/html` is treated as "not a data
  file", so a server that answers a missing file with its home page does not
  feed the page HTML.
- `401` means the sign-in ended: the page shows "your sign-in has ended" with a
  link to `/program.py/login?next=<pathname>`.
- `503` means the live source is down: "not available right now".
- `501` means the kind of data is not built (test applications).
- `X-Data-Stale: 1` means an older copy was served, and the page says so.
- `Last-Modified` on the newest file becomes the page's "Data as of".
- The page is a single built HTML file with no build step at runtime; it saves
  its work in the browser (`neffa_grid_proto_v2`) until the write API exists.

`/data/config.json` is the page's settings file, and the server serves its own
copy: `web/config.json` under the program home (`PROGRAM_HOME`), small and
deliberately not the full built-in copy.  A release that changes `src/config.json` must be mirrored
by hand until the release note makes the diff easy to apply.

## Developer console (implemented)

```
GET /program.py/apitest
```

An authenticated HTML page with one editable form per endpoint, a token box and
a response panel.  Set `"apitest": false` in `config.json` to hide it.  It is a
small hand-written page rather than Swagger/OpenAPI, which would add a runtime
dependency and a build step.

## Database and schema (implemented, D3)

- The write store is the apply MySQL database.  New tables use the `p_` prefix:
  `p_users`, `p_login_tokens`, `p_sessions`, and the rest in the data model
  below.
- The auth tables are in `server/auth_schema.sql`.  Run it on the production
  database, then it arrives on ai with the next restored dump.
- Schema changes are plain `CREATE TABLE` / `ALTER TABLE` statements written as
  a change needs them; there is no migration tool and no schema version table.
  **Order matters:** deploy the code first, then the schema.  The old code
  refuses to start a session at a level it does not know.
- The existing backup and restore is unchanged: the nightly `mysqldump` and S3
  copy pick up `p_` tables like any other table.
- The server uses the application's own database account, not a second one.
  It is an extension of the apply application and runs as the same Unix user,
  so a narrower MySQL user would not be a boundary: the PHP credentials are
  readable from the same files.  The compensating controls are that the auth
  code names only `p_users`, `p_login_tokens` and `p_sessions` (asserted by
  `AuthTableScopeTests`), every request value reaches SQL as a hex literal, and
  the database is dumped nightly.
- The database and its contents are Pace's responsibility.

## Status

Implemented today:

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/program.py/login` | send a sign-in link |
| GET | `/program.py/login?token=` | complete the link, start a session |
| POST | `/program.py/login` (password) | shared password → `anonymous`, `FC` |
| POST | `/api/v1/login` | the same as JSON (development fallback) |
| POST | `/api/v1/logout` | end this browser's session |
| GET | `/api/v1/me` | email, role, CSRF token, workspace |
| GET/POST | `/program.py/admin/users` | list, add, change a role, remove (`admin` or `A`) |
| GET/POST | `/program.py/settings` | year and environments, HTML |
| GET/PUT | `/api/v1/settings` | the same as JSON |
| GET | `/program.py/` | the page |
| GET | `/program.py/user-guide.html` | the guide |
| GET | `/program.py/digests.html` | the digests, when installed |
| GET | `/data/…` | the read-only inputs above |
| GET | `/version`, `/health` | version and liveness |
| GET | `/program.py/apitest` | the developer console |

Not built yet, in rough order:

| Area | Paths | Status |
| --- | --- | --- |
| The page reading the role | `GET /api/v1/me` | agreed, building |
| Workspace save | `GET/PUT /api/v1/workspace` | next |
| Comments | `/api/v1/comments` | after the save |
| Versions | `/api/v1/versions` | after the save |
| Changes polling | `GET /api/v1/changes` | after the save |
| Uploads | `POST /api/v1/uploads/{name}` | later |
| Rejection release and writeback | `/api/v1/rejections/release` | early 2027 |

## Concurrency (guess; CONC-01 to CONC-04, CMT-19)

Every stored row has:

```json
{"version": 3, "updatedAt": "2026-12-03T14:02:11Z", "updatedBy": "chair@example.org"}
```

- A **write names the version it read**: `If-Match: "3"`, or `baseVersion` in
  the body.  A stale write is refused:

  ```
  PATCH /api/v1/events/41
  If-Match: "3"
  {"start": 930}

  200 {"version": 4, "updatedAt": "2026-12-03T14:05:02Z"}
  409 {"error": "version_conflict", "message": "Someone else changed this event.",
       "event": {"id": 41, "version": 4, "start": 900, "...": "current row"}}
  ```

- Each event, slot, mark and comment saves on its own, so two chairs on
  different events never overwrite each other (CONC-01).
- A refused save costs nothing: the page offers Refresh, which re-reads the row
  (CONC-02).
- Other people's changes arrive by polling:

  ```
  GET /api/v1/changes?since=1841&year=2027
  200 {"seq": 1845, "changes": [
        {"seq": 1842, "entity": "event", "id": 41, "op": "update",
         "version": 4, "at": "2026-12-03T14:05:02Z"},
        {"seq": 1843, "entity": "comment", "id": "c-9", "op": "create"}]}
  ```

  The page owns the timer; there is no WebSocket and no standing connection.
- Server time orders comments (CMT-19).
- Every write appends one row to the audit table (CONC-04), with actor, time,
  entity, before and after.  Applicant data never goes in the log.

## Events (guess; CONC-01, CONC-02, CFG-14)

A hall is always a stable id (CFG-14), never its place in the list.

```json
{"id": 41, "year": 2027, "test": 0,
 "day": "S", "hallId": "h-01", "start": 870, "length": 60,
 "evids": ["T297b"], "kind": "event",
 "note": "", "version": 3,
 "updatedAt": "2026-12-03T14:02:11Z", "updatedBy": "chair@example.org"}
```

`start` is minutes after midnight; `kind` is `event`, `placeholder` or `block`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/events?year=2027&test=0` | all rows and the current `seq` |
| GET | `/api/v1/events?since=1841` | only rows changed after that seq |
| GET | `/api/v1/events/{id}` | one row, with its version |
| POST | `/api/v1/events` | place a row; returns the new id and version |
| PATCH | `/api/v1/events/{id}` | move, resize, retitle or edit; `If-Match` |
| DELETE | `/api/v1/events/{id}` | remove; a deleted event's threads stay (CMT-05) |
| POST | `/api/v1/events/bulk` | a small batch from one chair, one transaction |

Blocks are edited through the same rows.  Conflicts are computed by the page
and never stored.

## Who may write (guess, with the roles now real)

The roles are in `p_users`; the rules below are what the write API would
enforce once it exists.  Today the page applies them in the browser.

| Actor | May change |
| --- | --- |
| `A`, `admin` | any track, and another chair's event when that chair accepts (PERM-05) |
| `AD` | Contra & square, Couple dance, International & more |
| `T` `P` `R` `J` `F` `M` | its own track |
| `FC`, `FAM` | nothing; change requests only (PERM-01, PERM-05) |
| anyone signed in | comments, marks and decisions |

A wrong-track write would be `403 {"error": "forbidden"}`.  The role to track
mapping lives in the page's `roles.js`; the server would need its own copy, or a
`p_tracks` table, before it can check this.

## Overrides and change requests (guess; CC-34, CC-35, PERM-05)

An override is a reason attached to a warning, not to an event alone: two chairs
can hold one for a cross-track pair.

```json
{"id": 9, "rule": "CC-01",
 "subject": {"type": "event", "ids": [41, 42]},
 "reason": "Same caller; the second event is a demo.",
 "state": "accepted", "submittedBy": "chair@example.org",
 "acceptedBy": "other@example.org",
 "createdAt": "...", "version": 1}
```

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/overrides?year=2027` | current overrides |
| POST | `/api/v1/overrides` | submit one (reason required) |
| POST | `/api/v1/overrides/{id}/accept` | the other track chair accepts |
| DELETE | `/api/v1/overrides/{id}` | void it; logged |
| GET | `/api/v1/requests` | change requests addressed to me |
| POST | `/api/v1/requests` | ask the owning chair for a change |
| POST | `/api/v1/requests/{id}/response` | accept, or decline with a reason |

A notification is in-app and by email (D7).  Every step is audited.

## Selection, rejections and decisions (guess; SYNC-02, REJ-01 to REJ-11)

```json
{"appId": "T297b", "track": "T",
 "priority": "book_first",
 "decision": "booked",
 "rejection": {"code": "capacity", "note": "", "by": "chair@example.org", "at": "..."},
 "reviewed": {"asOf": "2026-12-01T21:49:02Z"},
 "version": 4}
```

The seven rejection codes (REJ-02): `timing`, `capacity`, `variety`,
`repertoire`, `audience`, `incomplete`, `linked_not_selected`.  A rejection
requires a code; the note is optional and internal (REJ-01, REJ-09).

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/selection?year=2027&track=T` | marks and decisions |
| PUT | `/api/v1/applications/{appId}/selection` | priority, decision, reviewed |
| PUT | `/api/v1/applications/{appId}/rejection` | `{"code": "...", "note": "..."}` |
| DELETE | `/api/v1/applications/{appId}/rejection` | undo before release |
| GET | `/api/v1/rejections/summary` | counts by code, track, new or returning |

**Deferred to early 2027.** The release and the writeback (REJ-07, REJ-08,
REJ-10) are not part of the near-term build:

```
POST /api/v1/rejections/release
GET  /api/v1/rejections/release/status
```

## Comments (guess; CMT-01 to CMT-29)

Threads anchored to a stable id — an event, a placeholder, or a slot — never a
grid position (CMT-17).

```json
{"id": "c-9", "anchor": {"type": "event", "id": 41},
 "parentId": null, "body": "Can we move this to 3pm?",
 "mentions": ["other@example.org"], "status": "open",
 "by": "chair@example.org", "at": "2026-12-03T14:10:00Z", "edited": false}
```

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/comments?anchor=event:41` | the threads on one anchor |
| GET | `/api/v1/comments?filter=open\|resolved\|mine\|unread\|orphaned` | the Comments list |
| POST | `/api/v1/comments` | start a thread or reply |
| PATCH | `/api/v1/comments/{id}` | edit your own; marks it edited |
| DELETE | `/api/v1/comments/{id}` | delete your own, or any as an admin |
| POST | `/api/v1/comments/{id}/resolve` | Open → Resolved |
| POST | `/api/v1/comments/{id}/reopen` | Resolved → Open |
| POST | `/api/v1/comments/{id}/read` | clear the unread marker for me |
| GET | `/api/v1/comments/unread` | counts for the grid marks and the tab |

A thread is closed only by a person (CMT-05); an event that moves keeps its
threads (CMT-06, CMT-15).  Everyone signed in sees every thread (CMT-18).  A
mention or a new comment on a track reaches the chair in the tool and by email,
through the same mail path as the sign-in link.  Comments never appear in
`webgrid.tsv`, the PDF or the public grid (CMT-29).

## Matching slots and placeholders (guess; MATCH-07, MATCH-17)

```json
{"id": "s-3", "band": "", "caller": "", "placeholder": "ECD",
 "hallId": "h-05", "start": 780, "length": 60, "kind": "slot", "version": 2}
```

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/matching/slots` | the shared slot list |
| POST | `/api/v1/matching/slots` | add a slot or placeholder |
| PATCH | `/api/v1/matching/slots/{id}` | change one; `If-Match` |
| DELETE | `/api/v1/matching/slots/{id}` | remove one |
| GET | `/api/v1/matching/pools?track=T` | the caller and band pools the page shows |

The list is shared, so every chair and every saved version sees the same
placeholders (MATCH-17).  A placeholder that becomes an event keeps its id.

## Versions (guess; VER-05)

```
GET  /api/v1/versions?year=2027
POST /api/v1/versions            {"note": "before the Thursday meeting"}
POST /api/v1/versions/{id}/restore
```

A version is an immutable snapshot of the grid, overrides, workflow, selection,
matching and comments.  Restore writes an automatic backup first, then replaces
the live rows in one transaction, and is audited.

## Audit and history (guess; CONC-04)

```
GET /api/v1/audit?entity=event&id=41&since=1841
GET /api/v1/history/event/41
GET /api/v1/history/application/T297b
```

Every row: who, what, when, before and after.  No applicant email, phone or
address in any log (SYNC-04).  Admins can export the audit as TSV.

## Uploads (guess; SYNC-21)

The Program Chair replaces one of the six data files whole, and the server
checks it before the swap (SYNC-12).

```
GET  /api/v1/uploads
POST /api/v1/uploads/{name}        one of Applications-YYYY.csv, Performers.csv,
                                   Members.csv, Webgrid-2026.tsv,
                                   Webgrid-2027.tsv, config.json
200 {"file": "Applications-2027.csv", "rows": 612,
     "added": 3, "removed": 1, "changed": 2,
     "warnings": [], "swapped": true}
422 {"error": "invalid_file", "message": "...", "details": [...]}
```

## Exports

```
GET /api/v1/export/webgrid.tsv
Content-Disposition: attachment; filename="Webgrid-2027 2026-12-03 1430 Track T.tsv"
```

Tabs, 17 fixed columns, no header, CRLF (EXP-01, EXP-05).  The name starts with
`Webgrid-2027` and adds date, time and role (EXP-10).  Comments never appear
(CMT-29).  A future `GET /api/v1/export/pdf` produces the printout (EXP-06).

## Errors

Every error is JSON with a stable `error` code and a sentence the page can show:

```json
{"error": "version_conflict", "message": "Someone else changed this event.",
 "details": {"version": 4}}
```

| Status | Code | When |
| --- | --- | --- |
| 400 | `bad_request` | malformed JSON or a missing field |
| 401 | `not_signed_in` | no session or an expired one |
| 403 | `forbidden` | not an admin or the Program Chair, or a wrong-track write |
| 403 | `csrf_failed` | a write without the session's CSRF token |
| 403 | `origin_refused` | a write from another site |
| 404 | `not_found` | no such row, or the year/test does not match |
| 409 | `version_conflict` | `If-Match` is stale |
| 413 | `too_large` | body over the limit |
| 422 | `invalid` | a field fails its check (role, rejection code, anchor, time) |
| 429 | `rate_limited` | sign-in links and polling |

## Rules

- Applications, performers, members and `Webgrid-2026.tsv` are read-only inputs.
- The stored data is the schedule rows, placeholders, overrides, workflow state,
  selection, rejections, comments, matching slots, versions and the audit log.
- The server does not compute conflicts, counts or warnings; the page does.
  Nothing blocks a save.
- Every write records who, what and when, with before and after (CONC-04).
- `year` and `test_flag` are part of the key for all stored scheduling data.
- The server is the store: the page keeps no copy of the new data beyond what
  it needs to draw the grid.
- A hall is named by its stable id; an event, placeholder or slot anchor is an
  id, not a position (CFG-14, CMT-17).
- The role ids are the page's Working-as ids.  A release that adds, removes or
  relabels one arrives with a `release-note.txt` line, and the login roles must
  be updated to match.

## Data model (a guess at the tables)

All new tables are in the apply MySQL database and take the `p_` prefix.

| Table | Holds |
| --- | --- |
| `p_users` | email, role id, last activity |
| `p_login_tokens` | sha256 of a sign-in token, email, expiry, used at |
| `p_sessions` | sha256 of the session id, email, role, CSRF token, expiry, seen |
| `p_events` | year, test, day, hall id, start, length, evids, kind, version |
| `p_overrides` | rule, subject, reason, state, chairs, timestamps |
| `p_workflow` | state, flagged keys, version |
| `p_marks` | app id, track, priority, decision, reviewed as-of |
| `p_rejections` | app id, code, note, by, at, released at, writeback state |
| `p_comments` | thread id, parent, anchor, body, mentions, status, edited |
| `p_comment_reads` | thread id, user email, last read |
| `p_match_slots` | slot/placeholder, hall id, start, length, version |
| `p_versions` | year, note, snapshot, created by, at |
| `p_uploads` | file name, rows, counts, by, at |
| `p_changes` | seq, entity, id, op, version, actor, before, after, at |

`p_changes` is append-only; nothing else is.

## Assumptions this guess makes, and what would change it

- The sign-in link is single use and expires in 15 minutes; only its SHA-256 is
  stored (`p_login_tokens`).  A link per address per minute.
- A session row carries the role, so deleting a user or changing a role deletes
  its sessions.  A session is honoured until it expires unless it is deleted;
  there is no sliding renewal yet.
- The shared committee password (`password_login`, on by default) is the interim
  way in.  It signs in as `anonymous` at `FC`; the authorized-email page needs
  an email account.  Turn it off once the accounts are in use.
- The page keeps computing conflicts; the server stores overrides and the
  workflow state.  No conflict endpoint is planned.
- Track-level permissions (PERM-01) are still the page's client-side role
  switch.  The roles exist in `p_users`, but the server does not check them
  against a track yet; that comes with the write API.
- Email (sign-in links, mentions, owner notices) goes out through the same SMTP
  credentials as the PHP mailer.
- The rejection release and the Application System writeback are early 2027, so
  the endpoints above them are placeholders.
- The polling interval, payload shapes and column lists are guesses; the
  decisions, the routes' intent, the role ids and the `p_` naming are not.
