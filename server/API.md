# DRAFT: Program server API

**DRAFT.** First written as a guess on 2026-11-21, rewritten on 2026-12-03 after
the chair roles went live, and updated twice on 2026-12-06: first with the
decisions taken with Lynn, then after her AI's second note (`api-needs-2.md`).  Three kinds of statement remain, marked throughout:

| Kind | Marked as | Trust it for |
| --- | --- | --- |
| Built and running on ai and apply.neffa.org | **(implemented)** | what the server does today |
| Agreed, not built yet | **(decided)** | what will be built and how it behaves |
| Invented to fill the gaps | **(guess)** | field names, long column lists, later endpoints |

The write API is now **decided**: event by event, ids assigned by the server,
one version per row, tombstones, one audit row per write, and a shared store
that starts empty and holds the page's whole saved work except comments and
view settings.  The field names, table columns and some error codes are still
drafts.

**Decisions of 2026-12-06** (with Lynn, for the first write increment)

1. The page sends a temporary id on create and the server maps it: the answer
   carries both the new id and the temporary one, so the page rewrites its own
   references once.
2. Every event row carries a version; a save names the version it read and a
   stale save is refused with the current row in the answer.
3. A write is refused for a missing session or a read-only role, and for
   nothing else: track scope and the page's three refusals stay in the page.
4. The shared store starts empty.  Nothing in a browser is imported.
5. The page loads the year's work once when it opens and writes through on
   every change; another chair's work appears on reload.  Polling comes later.
6. Removing an event leaves a tombstone, so the page's Undo revives the same id.
7. The server checks shape and that the hall exists in the served
   `config.json`; it checks no schedule rule.
8. One audit row per write, and its row number is the change sequence.
9. A person may hold several roles; `AD` is only ever added to a dance track
   role, never alone, and every chair role is held with `FC`, so the All Tracks
   (read-only) view stays available (PLAT-03).
10. Each person has a main role, chosen on the authorized-email page, and a
    sign-in always starts there: the page stops restoring the last role.
11. `A` and `admin` may work as any role; everyone else sees only their own.
12. A write says which role it was made as; the server checks that role is one
    the person holds and records it.
13. The first increment stores the whole saved grid object: events, tags,
    pairs, overrides, Not This Year marks and workflow state.
14. Overrides, marks, the workflow state and the review list save one item at
    a time, and tags and pairs save one row per item.
15. A batch call writes several events and overrides at once, all or none, so
    the Dance Performance lining-up, an Undo, or a change with the overrides it
    voids is one request.
16. An event is never deleted because its application changed; it keeps its
    row and the review list holds its id.  Put back removes the id from the
    list, and Clear deletes those events and empties the list in one batch.
17. The track rule, the cut locks and the Program Chair-only stages stay in the
    page for this increment; a direct write could get round them, and the audit
    names whoever does.
18. The cut waits for versions: until then the page disables it, so no cut's
    snapshot is taken without the versions table.
19. A write that would leave a row exactly as it is succeeds as a no-op: 200
    with the current version and no audit row, even when its `If-Match` is
    stale.  The page changes some state on its own at load and at redraw, and
    every open browser must not fight over it.

**Corrections from Lynn's AI** (her repo, `docs/correspondence/api-needs.md`,
2026-12-06)

- Placeholders are grid rows (`kind: placeholder`), not a matching slot list;
  the pair list is separate.  The old `p_match_slots` plan is dropped.
- Tags and pairs need a home; the first increment now gives them one.
- "Nothing blocks a save" has three exceptions in the page: the Dance
  Performance block placement and two Not This Year cases (SIDE-04).  They
  stay in the page for now.
- The role-to-track rule must not be copied: the server reads the tracks from
  the `config.json` it already serves.
- The page is a module script served from a web address (ADR-004), not a single
  self-contained file.

**From the second note** (her repo, `docs/correspondence/api-needs-2.md`, the
same evening)

- The page saves whole objects after every change, so write-through needs a
  page piece that diffs the grid before and after; that is the next page PR.
- Several actions change many events at once (a cut, the Dance Performance
  lining-up, Undo, Clear, Restore): hence the batch call, decision 15.
- An event carries more than the draft had: `lk`, `l`, `fam`, `o` and `ap` are
  carried unchanged, and `na` keeps the placeholder or block kind.
- An override is keyed by the warning's key, an opaque string, with `evs`,
  `by` and `acc` as roles and `cross`, `notified` and `pc` beside them.
- The workflow is two rows: the stage with the flagged list, and the review
  list, which changes on its own.
- The role ids and the page's Working-as list already agree; only the list's
  source changes.

**From the third note** (her repo, `docs/correspondence/api-needs-3.md`, the
same evening)

- `ap` is a list of app ids in evid order (`["12668"]`), not an object; the
  grid-wide `apmap` is derived, not stored per event.
- The server cannot build an override from a key and a reason: the page works
  out `by`, `acc`, `cross` and `notified`, so it sends the whole override, and
  an accept is a `PATCH` carrying `acc`, `pc` and `notified`.
- A temporary id is a positive whole number, never a string: warning keys
  separate their parts with `-`, `.`, `/` and `:`.
- The review list holds ids only; Clear deletes those events and empties the
  list in one batch.
- Pairs come back in the order they were made, and a pair posted the other way
  round is a no-op.
- A write that changes nothing is a no-op even with a stale `If-Match`, because
  every open browser re-sends some state it changed on its own.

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
| The page (booking canvas) | HttpOnly session cookie | Sends `X-Neffa-CSRF` and `X-Neffa-Role` on every write |
| The Settings page | The same cookie | HTML, not JSON |
| The authorized-email page | The same cookie, `admin` or `A` | Add an address, choose its roles and its main role, remove one |
| The API console at `/program.py/apitest` | The same cookie, or a token | One form per endpoint |
| Scripts and the test suite | `Authorization: Bearer` or `X-Neffa-Token` | Apache CGI may strip `Authorization` |

## Accounts and sign-in (implemented, D2)

Two tables in the apply database, both in use now.

```sql
create table p_users (
  email        varchar(255) not null primary key,
  access_level varchar(16)  not null default 'FC',   -- the main role
  last_activity timestamp   null,
  created      timestamp    not null default current_timestamp
);

create table p_user_roles (
  email varchar(255) not null,
  role  varchar(16)  not null,
  primary key (email, role)
);
```

A person holds one or more roles, and their **main role** is one of them.  The
main role is the role they start on; it is also the level a session records.
Every row has at least one role there, and the main role is one of them.  A
database restored from before the role set gets one row per person the first
time `server/auth_schema.sql` runs after it.

The role ids are the page's own Working-as values (`roleOptionsHtml` in
`src/view/toolbar-lists.js`), so a sign-in role and a Working-as role mean the
same thing:

| id | Label | Usually held with | Rights |
| --- | --- | --- | --- |
| `A` | Program Chair (all tracks) | alone | the whole page, every role, and the account list |
| `T` `P` `R` `J` `F` `M` | the six track chairs | one or more, `FC` always, `AD` optional | the page |
| `AD` | All Dance chair (owns Contra & square, Couple dance, International & more) | only with a dance track role | the page, all three dance tracks |
| `FC` | All Tracks (read-only) | every chair role | the page, read-only |
| `FAM` | Family chair (read-only, all tracks) | alone | the page, read-only |
| `admin` | system role, no Working-as view | alone | every role, and the account list |

"Usually" is descriptive, not enforced by the server: the account page offers
the checkboxes and the store keeps whatever is chosen, with one rule it does
enforce, that the main role is one of the roles held.

So Diane, the Couple dance chair with the All Dance role, holds `{P, AD, FC}`.
She starts as `P`, sees P's applications and events, and may switch to `AD` to
work on all three dance tracks, or to `FC` to look at everything read-only.

`p_users` is seeded with `program@neffa.org` (`A`), `pace.willisson@gmail.com`
(`admin`) and the shared read-only account `anonymous` (`FC`).  The shared
committee password stays until every chair has an account (`password_login`);
it signs in as `anonymous` at `FC`.  The old level `user`, which the password
signed in as before the chair roles, is still accepted on a row restored from an
older dump, and it is never offered.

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
email, main role, CSRF token and expiry live in `p_sessions`.  A browser with
the cookie never has to sign in again for 30 days.  The same person may sign in
on several browsers at once: each has its own session.  Signing out deletes that
one session row and clears that browser's cookie; the others keep working.

Deleting a user, changing their roles, or changing their main role deletes
their sessions, so the change takes effect at once rather than when the cookie
expires.

```
POST /api/v1/logout
204, Set-Cookie: neffa_program=; Max-Age=0
```

```
GET /api/v1/me
200 {"email": "diane@example.org", "level": "P", "roles": ["P", "AD", "FC"], "csrf": "…",
     "store": {"enabled": true, "writable": false},
     "year": 2027, "apply": "production", "schedule": "production",
     "expiresAt": 1790000000}
401 {"error": "not_signed_in"}
```

`level` is the main role.  `roles` is what the page may offer in Working as,
main role first: the person's own roles, or every role for `A` and `admin`
(so the page hard-codes no list).  `store` says whether the shared store is open
at all and whether this person may write: `store_writes` in the program
`config.json` is `"off"`, `"admin"` (the experiment default: `A` and `admin`) or
`"all"`.  `year`, `apply` and `schedule` may be given
as query parameters for a one-off read; the normal way to change them is `PUT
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

**Which role a write was made as (decided).** Every write carries
`X-Neffa-Role: <id>` (or a `role` field in a form).  The server checks that the
id is one the person holds — any role for `A` and `admin` — and refuses another
with `403 {"error": "role_not_held"}`.  The role goes into the audit row, so the
history says "Diane, as AD, moved this".  The server does not use it to rule on
the event's track; that stays in the page.

### What the page offers in Working as (decided)

- The dropdown lists the `roles` from `/api/v1/me`, main role first.
- The page starts on that main role.  An `admin` account starts on `A`, because
  `admin` has no Working-as view.
- If `/api/v1/me` is missing, answers 401 or does not answer, the page behaves
  exactly as it does today: no notice, its usual starting role and its usual
  list.  It also runs on a server with no such API.
- The list is the only restriction.  A locked role would add nothing: people
  cannot pick a role they do not hold, and `A` and `admin` are allowed every
  role on purpose.
- The role a chair works as is page state, not session state: a sign-in always
  starts on the main role (decision 10).  The page stops restoring the last
  role it remembered, and if it keeps one at all it must be a role the person
  holds.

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
relative address, which is why they sit beside `index.html`.

## Authorized emails (implemented, changing)

Today:

```
GET  /program.py/admin/users            HTML list, admin or A
POST /program.py/admin/users            email, level, action=add|save|remove, csrf
```

The page lists every address with its roles, a checkbox per role and a main
role on each row; the add form does the same and needs at least one role.  `admin` and `A` reach it; every other role gets
`403`.  Adding an address lets it sign in.  Removing one stops new sign-ins,
deletes its sessions and its pending sign-in links.  Changing a role deletes
that person's sessions.

The server refuses a main role the person does not hold, refuses `AD` without a
dance track role, and adds `FC` to a chair role that arrives without it.  Saving
a change deletes that person's sessions, so it takes effect at once.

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
- The page is a module script served from this address (ADR-004), so it must be
  loaded over HTTP, not opened from a file.

`/data/config.json` is the page's settings file, and the server serves its own
copy: `web/config.json` under the program home (`PROGRAM_HOME`), small and
deliberately not the full built-in copy.  The server also reads the halls and
the tracks from it: a hall id in a write must exist there, and the track ids are
the role ids used above.  A release that changes `src/config.json` arrives with
a release note that names the change, so this file can be kept in step.

## Developer console (implemented)

```
GET /program.py/apitest
```

An authenticated HTML page with one editable form per endpoint, a token box and
a response panel.  Set `"apitest": false` in `config.json` to hide it.  It is a
small hand-written page rather than Swagger/OpenAPI, which would add a runtime
dependency and a build step.

## The shared store, first increment (decided)

### What it holds

One row set per year and test (the "workspace"), covering the page's whole saved
grid object except comments and view settings:

| Piece | Page store | Saved as |
| --- | --- | --- |
| Events, placeholders, block rows | `neffa_grid_proto_v2.events` | one row each, with a version |
| Overrides | `neffa_grid_proto_v2.ov` | one row each |
| Not This Year marks | `neffa_grid_proto_v2.rej` | one row per evid |
| Workflow stage and flagged list | `neffa_grid_proto_v2.gst`, `flagged` | one row |
| Review list | `neffa_grid_proto_v2.review` | one row, the event ids |
| Tags | `neffa_tags_v1` | one row per evid, plus the added names |
| Pairs | `neffa_pairs_v1` | one row per pair |

Not in this increment: comments (`neffa_comments_v1`), the priority marks
(`p4-priority`), change requests, versions and view settings, and the cut that
would need them (decision 18).  Each keeps its own increment; the priority marks
and the selection work come with the selection endpoints.

### Loading

```
GET /api/v1/grid?year=2027&test=0
200 {"seq": 1845,
     "events": [{"id": 41, "day": "S", "hallId": "h-01", "start": 870,
                 "length": 60, "evids": ["T297b"], "na": null, "note": "",
                 "lk": 0, "l": [], "fam": false, "o": null, "ap": ["12668"],
                 "version": 3, "deleted": false}],
     "overrides": [{"id": 9, "key": "04:12", "reason": "…", "by": "T",
                    "acc": ["T"], "cross": true, "evs": [41, 42],
                    "notified": ["P"], "pc": false, "version": 1}],
     "marks": {"T297b": true},
     "workflow": {"stage": 1, "stv": 4, "flagged": [], "version": 2},
     "review": {"ids": [], "version": 1},
     "tags": {"added": ["late night"], "by": {"T297b": ["contra"]}},
     "pairs": [{"a": "T297b", "b": "T441b"}],
     "apmap": {"T297b": "12668"}}
```

Every row is returned whole.  `apmap` (the app id of every evid the work uses)
is derived from the rows, not stored.

The page loads this once when it opens.  It reloads to see another chair's
work; polling comes in a later increment and will use `seq`.

### Events

```json
{"id": 41, "year": 2027, "test": 0,
 "day": "S", "hallId": "h-01", "start": 870, "length": 60,
 "evids": ["T297b"], "na": null, "note": "",
 "lk": 0, "l": [], "fam": false, "o": null, "ap": ["12668"],
 "version": 3, "deleted": false,
 "updatedAt": "2026-12-06T20:11:00Z", "updatedBy": "chair@example.org",
 "updatedRole": "T"}
```

Six fields are renamed from what the page stores (`d`, `h`, `s`, `u`, `v`,
`nt` become `day`, `hallId`, `start`, `length`, `evids`, `note`, and `rev` is
`version`).  The rest are carried unchanged, so the page's diff layer can send
and take rows almost as it holds them: `na` keeps the placeholder or block kind
(`ph`, `set`, `strike`, `jam`, or empty for an event), `lk` is `1` or `0` for a
cut's lock, `l` the linked evids, `fam` a Dance Family placeholder, `o` the
order inside a block, and `ap` the app id of each evid, in `evids` order and as
strings.

`wi` and `del` are the what-if copy's fields (SYNC-19, added 2026-12-14):
`wi` is the key of the official event the copy stands for, the official event's
evids joined with `+` (so `"T1282d+T441b"`), and `del` is `true` on a copy that
stands for a deleted official event.  The page keeps both; the store carries
them unchanged and returns them only when set, as the page does.  Without them
an edited official event would appear twice after a reload and a deleted one
would come back.

`kind` is not stored: it is derived from `na` (`ph` gives `placeholder`, `set`,
`strike` or `jam` gives `block`, anything else gives `event`).  `start` is
minutes after midnight.  A hall is always its stable id (CFG-14); a placeholder
or block row is an event like any other, which is why the matching slot list is
gone.

| Method | Path | Body / headers | Answer |
| --- | --- | --- | --- |
| POST | `/api/v1/events` | the fields above without `id`, `version`, `deleted`, with its temporary id | `201 {"id": 42, "tmpId": 1000041, "version": 1}` |
| POST | `/api/v1/events/batch` | `{"ops": [{"op": "create"\|"patch"\|"delete", …}]}` for events and overrides, each with its `If-Match` | all or none, `200 {"rows": [...]}` |
| PATCH | `/api/v1/events/{id}` | the fields to change, `If-Match: "3"` | `200 {"version": 4}` |
| DELETE | `/api/v1/events/{id}` | `If-Match: "4"` | `204`, row kept with `deleted: true`, version + 1 |
| POST | `/api/v1/events/{id}/restore` | `If-Match: "5"` | `200 {"version": 6}` |

A stale `If-Match` is `409 {"error": "version_conflict", "message": "Someone
else changed this event.", "row": {…the current row…}}`.  A write to a deleted
row is `409` too, with the row, so the page can offer refresh or restore.

The page sends a temporary id on create; the answer carries it back exactly,
and the page rewrites its Undo steps, override keys, flagged keys and comment
anchors from that one answer.  A temporary id is a positive whole number above
every server id the page has seen, never a string: warning keys separate their
parts with `-`, `.`, `/` and `:`, so a string id would be ambiguous, and the
page already uses negative ids for the official events.  The temporary id never
reaches the store.

The batch call exists for the page's multi-row actions: the Dance Performance
lining-up, Undo of a step that touched several events, Clear, and a change with
the overrides it voids.  Either every operation applies or none does, so a
half-finished step cannot exist.  A write that would leave a row exactly as it
already is succeeds as a no-op (200, the current version, no audit row) even
when its `If-Match` is stale: every open browser re-sends state it changed on
its own at load (the lining-up, a dropped override, the set-aside list), and
they must not fight over it.  The cut is not in this increment (decision 18):
the page disables it until versions are stored, so `lk` is carried for later and
no snapshot is taken without its versions table.

### Overrides

The page files an override under the warning's key, so the store does too.  The
key is an opaque string such as `"04:12"`, or a day and a length for the Dance
Performance rule, and it is not always a list of event ids.

```json
{"id": 9, "key": "04:12", "reason": "Same caller; the second event is a demo.",
 "by": "T", "acc": ["T"], "cross": true, "evs": [41, 42],
 "notified": ["P"], "pc": false, "version": 1}
```

```
POST  /api/v1/overrides        the page's whole override → 201 {"id", "version"}
PATCH /api/v1/overrides/{id}   {"acc", "pc", "notified"}, If-Match → 200 {"version"}
DELETE /api/v1/overrides/{id}  If-Match
```

The page works out `by`, `acc`, `cross` and `notified` when the override is
made, and an accept by the Program Chair covers every track in the warning
(`pc`), while an accept by the All Dance chair covers every dance track.  The
server cannot work any of that out, so the page sends the whole row and the
accept sends the new `acc`, `pc` and `notified`.  `key` is unique per year and
test: two chairs who override the same warning get a `409`, not two rows.
`by` and `acc` hold role codes, not emails; the audit row carries the email.  An
override without a reason is refused (CC-31) as a shape check.

### Marks, workflow and review

```
PUT    /api/v1/marks/{evid}   {"notThisYear": true} → 204
DELETE /api/v1/marks/{evid}   → 204
PUT    /api/v1/workflow       {"stage", "flagged"}, If-Match → 200 {"version"}
PUT    /api/v1/review         {"ids"}, If-Match → 200 {"version"}
```

A mark is a row keyed by evid; the page's `rej` object is its map.  The stage is
the page's number 0 to 3 with `stv` 4 beside it, and the flagged list travels
with it because a cut changes both.  The review list holds only the ids of the
events set aside, so nothing is stored twice: Put back removes an id, and Clear
deletes those events (tombstones) and empties the list in one batch.  An event
whose application changed is never deleted (decision 16); it keeps its row.

### Tags and pairs

One row per item, so two chairs tagging different applications never collide:

```
PUT    /api/v1/tags/added      {"names"}
PUT    /api/v1/tags/{evid}     {"tags"}
DELETE /api/v1/tags/{evid}
POST   /api/v1/pairs           {"a", "b"}
DELETE /api/v1/pairs/{a}/{b}
```

Tags are one row of chair-added names and one row per application.  The
preassigned tags stay derived from the data and are never stored.  A pair is two
evids in the order they were matched: the list comes back in the order the pairs
were made (row id), and adding `{b, a}` when `{a, b}` exists is a no-op, so the
order of the match survives.  Removing a pair works from either order.  These
rows carry no `If-Match`: the worst a stale write can do is replace one
application's tags, and the audit records it.

### What the server checks

- Shape: required fields, types, `kind` in its set, whole numbers for `start`
  and `length`, non-empty strings in `evids`, `wi` text and `del` true or
  absent, an override's `reason` present.
- The hall: `hallId` must be one in the served `config.json`.
- Nothing else.  No day-hour check, no conflict, no track rule, no lock, no
  stage rule.  The page's refusals stay in the page, and a script that writes
  directly can get round them (decision 17); the audit names whoever does.
- A batch is all or none: a bad row refuses the whole call and nothing is
  written.
- A failure is `422 {"error": "invalid", "message": "…", "fields": {...}}`.

### Audit and the sequence number

Every create, change, delete, restore, override, mark, workflow, tag or pair
write appends one row to `p_audit`: `seq`, `at`, `by` (email), `role` (the
`X-Neffa-Role` value), `entity`, `id`, `op`, `before`, `after`.  `seq` is the
audit row's number, and `GET /api/v1/grid` returns the highest one, so polling
later is a query on the same table.  Applicant names, emails and phones never
appear in a before or after value.

### Who may write

| Actor | May write |
| --- | --- |
| `A`, `admin` | anything, working as any role |
| `T` `P` `R` `J` `F` `M` (with or without `AD`) | anything the page allows; the server checks only that they are signed in and the role is one they hold |
| `FC`, `FAM`, the shared password | nothing: `403 {"error": "read_only"}` |

A chair holds `FC` as well, to look at everything read-only, so a write made
while working as `FC` is refused even though the person also holds a track
role.  The role the write names decides, not the person's fullest role.

The page still applies the track rules, the cut locks and the Program Chair-only
stages; the server does not, yet (decision 17).  When the rulebook can be shared
(the page's `roles.js` rules read against the tracks in `config.json`), a later
increment moves them to the server.  The cut itself is not available in this
increment (decision 18).

## Errors

Every error is JSON with a stable `error` code and a sentence the page can show:

```json
{"error": "version_conflict", "message": "Someone else changed this event.",
 "row": {"id": 41, "version": 4}}
```

| Status | Code | When |
| --- | --- | --- |
| 400 | `bad_request` | malformed JSON or a missing field |
| 401 | `not_signed_in` | no session or an expired one |
| 403 | `read_only` | a `FC` or `FAM` session tried to write |
| 403 | `store_closed` | the store is off, or closed to chairs during the experiment |
| 403 | `role_not_held` | `X-Neffa-Role` is not one the person holds |
| 403 | `csrf_failed` | a write without the session's CSRF token |
| 403 | `origin_refused` | a write from another site |
| 404 | `not_found` | no such row, or the year/test does not match |
| 409 | `version_conflict` | a stale `If-Match`; the answer carries the current row |
| 413 | `too_large` | body over the limit |
| 422 | `invalid` | a field fails its check (hall, kind, type) |
| 429 | `rate_limited` | sign-in links and polling |

## Status

Implemented today:

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/program.py/login` | send a sign-in link |
| GET | `/program.py/login?token=` | complete the link, start a session |
| POST | `/program.py/login` (password) | shared password → `anonymous`, `FC` |
| POST | `/api/v1/login` | the same as JSON (development fallback) |
| POST | `/api/v1/logout` | end this browser's session |
| GET | `/api/v1/me` | email, main role, `roles`, CSRF token, workspace |
| GET/POST | `/program.py/admin/users` | list, add, choose roles and the main role, remove (`admin` or `A`) |
| GET/POST | `/program.py/settings` | year and environments, HTML |
| GET/PUT | `/api/v1/settings` | the same as JSON |
| GET | `/program.py/` | the page |
| GET | `/program.py/user-guide.html` | the guide |
| GET | `/program.py/digests.html` | the digests, when installed |
| GET | `/api/v1/grid` | the year's stored events and the sequence number |
| POST | `/api/v1/events` | create an event, with its temporary id mapped back |
| PATCH/DELETE | `/api/v1/events/{id}` | change or tombstone one event, `If-Match` |
| POST | `/api/v1/events/{id}/restore` | bring a tombstone back |
| GET | `/data/…` | the read-only inputs above |
| GET | `/version`, `/health` | version and liveness |
| GET | `/program.py/apitest` | the developer console |

Built so far, in this order:

| Area | Paths | Status |
| --- | --- | --- |
| The page reading its role | `GET /api/v1/me` from the page | server half done; the page follows |
| Events | `GET /api/v1/grid`, `POST /api/v1/events`, `PATCH`/`DELETE /events/{id}`, `POST /events/{id}/restore` | built and running on ai |
| The companions | overrides, marks, workflow, review, tags, pairs | next |
| The batch call | `POST /api/v1/events/batch` | next, with the companions |
| The cut and versions | deferred together (decision 18): no cut until versions are stored |
| Polling | `GET /api/v1/changes?since=`, after the store is in use |

Later, still a guess: comments, versions (and the cut), uploads, exports, change
requests and the rejection release.

## Comments (guess, later)

The page already keeps comment threads in the browser (`neffa_comments_v1`), so
the fields here must be compared with what it stores before this is written:

```json
{"id": "t1", "on": {"evid": "T297b"}, "open": true,
 "notes": [{"id": "n1", "by": "chair@example.org", "at": "2026-12-06T20:10:00Z",
            "text": "Can we move this to 3pm?", "edited": false}]}
```

Threads anchor to an evid or to a slot (hall id, day, start and end), never to a
grid position (CMT-17).  A thread is closed only by a person (CMT-05); an event
that moves keeps its threads.  Everyone signed in sees every thread (CMT-18).
Comments never appear in `webgrid.tsv`, the PDF or the public grid (CMT-29).

```
GET  /api/v1/comments?on=evid:T297b
GET  /api/v1/comments?filter=open|resolved|mine|unread|orphaned
POST /api/v1/comments
PATCH /api/v1/comments/{id}
DELETE /api/v1/comments/{id}
POST /api/v1/comments/{id}/resolve
POST /api/v1/comments/{id}/reopen
POST /api/v1/comments/{id}/read
GET  /api/v1/comments/unread
```

## Versions, uploads, exports (guess, later)

```
GET  /api/v1/versions?year=2027
POST /api/v1/versions            {"note": "before the Thursday meeting"}
POST /api/v1/versions/{id}/restore

GET  /api/v1/uploads
POST /api/v1/uploads/{name}      one of Applications-YYYY.csv, Performers.csv,
                                 Members.csv, Webgrid-2026.tsv, Webgrid-2027.tsv,
                                 config.json
200 {"file": "Applications-2027.csv", "rows": 612, "added": 3, "removed": 1,
     "changed": 2, "warnings": [], "swapped": true}

GET  /api/v1/export/webgrid.tsv
Content-Disposition: attachment; filename="Webgrid-2027 2026-12-06 1430 Track T.tsv"
```

Tabs, 17 fixed columns, no header, CRLF (EXP-01, EXP-05); the name starts with
`Webgrid-2027` and adds date, time and role (EXP-10).  Comments never appear
(CMT-29).  A version is an immutable snapshot; restore writes a backup first.

## Rules

- Applications, performers, members and `Webgrid-2026.tsv` are read-only inputs.
- The store holds the grid, overrides, Not This Year marks, workflow state, tags
  and pairs; comments, versions and uploads follow.
- The server does not compute conflicts, counts or warnings; the page does.
- Every write records who, as which role, what and when, with before and after;
  a write that changes nothing is a no-op and records nothing.
- `year` and `test_flag` are part of the key for all stored work.
- A hall is a stable id; a placeholder is an event; a pair is two evids.
- An event is never removed because its application changed; the review list
  holds its id (decision 16).
- The cut waits for versions, so its locks and its snapshot arrive together
  (decision 18).
- The role ids are the page's Working-as ids; a release that changes them
  arrives with a `release-note.txt` line, and the login roles follow it.
- The page's saved work is the shared store's copy: a browser holds unsaved
  edits and nothing else that matters.

## Data model (a guess at the tables)

All new tables are in the apply MySQL database and take the `p_` prefix.

| Table | Holds | When |
| --- | --- | --- |
| `p_users` | email, main role, last activity | now |
| `p_user_roles` | email, role | next |
| `p_login_tokens` | sha256 of a sign-in token, email, expiry, used at | now |
| `p_sessions` | sha256 of the session id, email, main role, CSRF token, expiry, seen | now |
| `p_events` | year, test, day, hall id, start, length, evids, `na`, note, `lk`, `l`, `fam`, `o`, `ap`, `wi`, `del`, version, deleted (`kind` is derived, not stored) | built |
| `p_overrides` | key, reason, by, acc, cross, evs, notified, pc, version | next |
| `p_marks` | evid, year, test (Not This Year) | next |
| `p_workflow` | year, test, stage, stv, flagged, version | next |
| `p_review` | year, test, the ids of the set-aside events, version | next |
| `p_tags` | one row per evid with its tags | next |
| `p_tag_added` | year, test, the chair-added names | next |
| `p_pairs` | year, test, a, b (one row per pair, matched order) | next |
| `p_audit` | seq, at, by, role, entity, id, op, before, after | next |
| `p_comments` | thread, anchor, notes, open | later |
| `p_versions` | year, note, snapshot, created by, at | later |
| `p_uploads` | file name, rows, counts, by, at | later |

`p_audit` is append-only; nothing else is.

## Assumptions this draft makes, and what would change it

- The sign-in link is single use and expires in 15 minutes; only its SHA-256 is
  stored.  One link per address per minute.
- A session records the main role, so changing a person's roles or their main
  role deletes their sessions.  A session is honoured until it expires unless it
  is deleted; there is no sliding renewal yet.
- The shared committee password is the interim way in; it signs in as
  `anonymous` at `FC`.  Turn it off once every chair has an account.
- One database account serves both the PHP application and this server; the
  compensating controls are the three `p_` tables the auth code may name, the
  hex literals every value is written as, and the nightly dump.
- The page keeps the rules for which role changes which track, the cut locks
  and the Program Chair-only stages; the server checks only shape, hall, role
  and session.  Moving the rules to the server is a later increment (decision
  17).
- The cut waits for versions (decision 18), so a cut's lock and its snapshot
  always arrive together.
- A sign-in always starts on the main role, so no remembered role survives a
  reload.
- Comments stay in the browser until their increment; the priority marks and
  the selection work stay there until the selection endpoints.
- The polling interval, the note and comment field names, and the upload
  answer are guesses; the decisions above, the routes' intent, the role ids and
  the `p_` naming are not.
