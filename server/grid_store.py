"""The shared grid store (decided 2026-12-06).

One row set per year and test.  This first cut holds the events, their audit
rows and the sequence number; the companions (overrides, marks, workflow,
review, tags and pairs) arrive next.  The two implementations answer the same
interface, so the tests run without a database.

Every write leaves one row in ``p_audit``: who, as which role, what, when, and
the row before and after.  The audit row's number is the change sequence the
page gets back from ``GET /api/v1/grid``.
"""

from __future__ import annotations

import json
import re

import auth_store
import live_data

DAY_LETTERS = ("F", "S", "U")
PLACEHOLDER_KINDS = ("", "ph", "set", "strike", "jam")
HALL_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,15}$")
MAX_NOTE = 200
MAX_EVIDS = 2


class GridError(RuntimeError):
    """The store refused the request, and the page can say why."""


class Invalid(GridError):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class NotFound(GridError):
    def __init__(self):
        super().__init__("not_found")


class Conflict(GridError):
    """A stale version; the current row travels with the answer."""

    def __init__(self, row):
        super().__init__("version_conflict")
        self.row = row


# ------------------------------------------------------------------ validation

def _whole(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        raise Invalid("%s must be a whole number." % name)
    if value < low or value > high:
        raise Invalid("%s must be between %d and %d." % (name, low, high))
    return value


def _flag(value):
    if value in (0, 1, False, True):
        return 1 if value else 0
    raise Invalid("a flag must be true or false.")


def _text(value, name, limit):
    if not isinstance(value, str):
        raise Invalid("%s must be text." % name)
    value = value.strip()
    if len(value) > limit:
        raise Invalid("%s is too long." % name)
    return value


def _evid_list(value, name):
    if not isinstance(value, list):
        raise Invalid("%s must be a list of evids." % name)
    if len(value) > MAX_EVIDS:
        raise Invalid("%s holds at most two evids." % name)
    out = []
    for item in value:
        out.append(_text(item, name, 16))
    if not out or not out[0]:
        raise Invalid("%s needs at least one evid." % name)
    return out


def clean_event(body, *, partial):
    """The fields a write may change, checked; unknown fields are ignored."""
    if not isinstance(body, dict):
        raise Invalid("the body must be a JSON object.")
    out = {}
    for name, kind in (
        ("day", "day"),
        ("hallId", "hall"),
        ("start", "start"),
        ("length", "length"),
        ("evids", "evids"),
        ("na", "na"),
        ("note", "note"),
        ("lk", "flag"),
        ("l", "links"),
        ("fam", "flag"),
        ("o", "order"),
        ("ap", "apps"),
        ("wi", "whatif"),
        ("del", "flag"),
    ):
        if name not in body:
            if partial or kind in ("na", "note", "flag", "links", "order", "apps", "whatif"):
                continue
            if kind == "evids":
                raise Invalid("an event needs evids.")
            raise Invalid("an event needs %s." % name)
        value = body[name]
        if kind == "day":
            if value not in DAY_LETTERS:
                raise Invalid('day must be "F", "S" or "U".')
            out["day"] = value
        elif kind == "hall":
            if not isinstance(value, str) or not HALL_ID.match(value):
                raise Invalid("hallId must be a hall id such as h-01.")
            out["hallId"] = value
        elif kind == "start":
            out["start"] = _whole(value, "start", 0, 24 * 60)
        elif kind == "length":
            out["length"] = _whole(value, "length", 1, 600)
        elif kind == "evids":
            out["evids"] = _evid_list(value, "evids")
        elif kind == "na":
            if value in (None, ""):
                out["na"] = ""
            elif isinstance(value, str) and value in PLACEHOLDER_KINDS:
                out["na"] = value
            else:
                raise Invalid('na must be "", "ph", "set", "strike" or "jam".')
        elif kind == "note":
            out["note"] = _text(value, "note", MAX_NOTE) if value is not None else ""
        elif kind == "flag":
            out["del" if name == "del" else ("lk" if name == "lk" else "fam")] = _flag(value)
        elif kind == "links":
            out["l"] = _evid_list(value, "l") if value else []
        elif kind == "order":
            out["o"] = None if value is None else _whole(value, "o", 0, 999)
        elif kind == "apps":
            if value is None:
                out["ap"] = []
            elif not isinstance(value, list):
                raise Invalid("ap must be a list of app ids.")
            else:
                out["ap"] = [_text(item, "ap", 16) for item in value]
        elif kind == "whatif":
            out["wi"] = _text(value, "wi", 64) if value is not None else ""
    return out


def check_event(event):
    """The whole row must make sense, not only the fields just written."""
    if event.get("day") not in DAY_LETTERS:
        raise Invalid('day must be "F", "S" or "U".')
    if not HALL_ID.match(str(event.get("hallId") or "")):
        raise Invalid("hallId must be a hall id such as h-01.")
    _whole(event.get("start"), "start", 0, 24 * 60)
    _whole(event.get("length"), "length", 1, 600)
    if not event.get("evids"):
        raise Invalid("an event needs evids.")


def _same(before, after):
    keys = _event_keys()
    return all(before.get(key) == after.get(key) for key in keys)


def _event_row(row):
    """A stored row as the API returns it.

    wi and del are the what-if copy's fields (SYNC-19): the key of the official
    event the copy stands for, and true on a copy that stands for a deleted
    official event.  They are sent only when set, as the page keeps them.
    """
    out = {
        "id": row["id"],
        "year": row["year"],
        "test": row["test"],
        "day": row["day"],
        "hallId": row["hallId"],
        "start": row["start"],
        "length": row["length"],
        "evids": row["evids"],
        "na": row["na"],
        "note": row["note"],
        "lk": row["lk"],
        "l": row["l"],
        "fam": row["fam"],
        "o": row["o"],
        "ap": row["ap"],
        "version": row["version"],
        "deleted": row["deleted"],
        "updatedAt": row["updatedAt"],
        "updatedBy": row["updatedBy"],
        "updatedRole": row["updatedRole"],
    }
    if row.get("wi"):
        out["wi"] = row["wi"]
    if row.get("del"):
        out["del"] = True
    return out


# ---------------------------------------------------------------------- memory

class MemoryGridStore:
    """The same interface as MySQLGridStore, with no database.  For tests."""

    def __init__(self):
        self.events = {}
        self.audit = []
        self.next_id = 1
        self.next_seq = 1

    def grid(self, year, test):
        rows = [
            _event_row(row)
            for row in self.events.values()
            if row["year"] == year and row["test"] == test and not row["deleted"]
        ]
        return {
            "seq": self.next_seq - 1,
            "events": rows,
            "overrides": [],
            "marks": {},
            "workflow": {"stage": 0, "stv": 4, "flagged": [], "version": 0},
            "review": {"ids": [], "version": 0},
            "tags": {"added": [], "by": {}},
            "pairs": [],
            "apmap": {},
        }

    def _audit(self, year, test, actor, role, entity, entity_id, op, before, after):
        self.audit.append(
            {
                "seq": self.next_seq,
                "year": year,
                "test": test,
                "by": actor,
                "role": role,
                "entity": entity,
                "id": entity_id,
                "op": op,
                "before": before,
                "after": after,
            }
        )
        self.next_seq += 1

    def _find(self, event_id):
        row = self.events.get(event_id)
        if row is None:
            raise NotFound()
        return row

    def create_event(self, year, test, body, actor, role, tmp_id):
        fields = clean_event(body, partial=False)
        event = {
            "id": self.next_id,
            "year": year,
            "test": test,
            "na": "",
            "note": "",
            "lk": 0,
            "l": [],
            "fam": 0,
            "o": None,
            "ap": [],
            "wi": "",
            "del": 0,
            **fields,
            "version": 1,
            "deleted": 0,
            "updatedAt": "now",
            "updatedBy": actor,
            "updatedRole": role,
        }
        check_event(event)
        self.events[self.next_id] = event
        self._audit(year, test, actor, role, "event", self.next_id, "create", None, _event_row(event))
        self.next_id += 1
        return {"id": event["id"], "tmpId": tmp_id, "version": 1}

    def patch_event(self, event_id, body, expect, actor, role):
        row = self._find(event_id)
        if row["deleted"]:
            raise Conflict(_event_row(row))
        fields = clean_event(body, partial=True)
        merged = {**{key: row[key] for key in _event_keys()}, **fields}
        if _same(row, merged):
            # Nothing to change: a no-op even when the page's version is stale.
            return {"version": row["version"]}
        if row["version"] != expect:
            raise Conflict(_event_row(row))
        before = dict(row)
        check_event(merged)
        row.update(fields)
        row["version"] += 1
        row["updatedBy"], row["updatedRole"], row["updatedAt"] = actor, role, "now"
        self._audit(row["year"], row["test"], actor, role, "event", event_id, "patch", _event_row(before), _event_row(row))
        return {"version": row["version"]}

    def delete_event(self, event_id, expect, actor, role):
        row = self._find(event_id)
        if row["deleted"] or row["version"] != expect:
            raise Conflict(_event_row(row))
        before = _event_row(row)
        row["deleted"] = 1
        row["version"] += 1
        row["updatedBy"], row["updatedRole"], row["updatedAt"] = actor, role, "now"
        self._audit(row["year"], row["test"], actor, role, "event", event_id, "delete", before, _event_row(row))
        return None

    def restore_event(self, event_id, expect, actor, role):
        row = self._find(event_id)
        if not row["deleted"] or row["version"] != expect:
            raise Conflict(_event_row(row))
        before = _event_row(row)
        row["deleted"] = 0
        row["version"] += 1
        row["updatedBy"], row["updatedRole"], row["updatedAt"] = actor, role, "now"
        self._audit(row["year"], row["test"], actor, role, "event", event_id, "restore", before, _event_row(row))
        return {"version": row["version"]}


def _event_keys():
    return (
        "day", "hallId", "start", "length", "evids", "na", "note",
        "lk", "l", "fam", "o", "ap", "wi", "del",
    )


# ----------------------------------------------------------------------- mysql

class MySQLGridStore:
    """The apply database, one statement per call through the mysql client."""

    def __init__(self, cfg):
        self.cfg = cfg

    def _rows(self, sql):
        try:
            return live_data.run_mysql(sql, self.cfg)
        except live_data.DataError as exc:
            raise auth_store.StoreError(str(exc)) from exc

    def _seq(self):
        rows = self._rows("select coalesce(max(seq), 0) from p_audit")
        try:
            return int(rows[0][0])
        except (IndexError, ValueError):
            return 0

    def grid(self, year, test):
        rows = self._rows(
            "select id, year, test, day, hall_id, start, length, evids, na, note, "
            "lk, l, fam, o, ap, version, deleted, updated_at, updated_by, updated_role, "
            "wi, del from p_events where year = %d and test = %d and deleted = 0 "
            "order by id" % (year, test)
        )
        events = []
        for r in rows:
            if len(r) < 20:
                continue
            events.append(
                _event_row(
                    {
                        "id": int(r[0]),
                        "year": int(r[1]),
                        "test": int(r[2]),
                        "day": r[3],
                        "hallId": r[4],
                        "start": int(r[5]),
                        "length": int(r[6]),
                        "evids": json.loads(r[7] or "[]"),
                        "na": r[8] or "",
                        "note": r[9] or "",
                        "lk": int(r[10] or 0),
                        "l": json.loads(r[11] or "[]"),
                        "fam": int(r[12] or 0),
                        "o": int(r[13]) if r[13] not in ("", "NULL", None) else None,
                        "ap": json.loads(r[14] or "[]"),
                        "version": int(r[15]),
                        "deleted": int(r[16]),
                        "updatedAt": r[17],
                        "updatedBy": r[18],
                        "updatedRole": r[19],
                        "wi": r[20] if len(r) > 20 else "",
                        "del": int(r[21]) if len(r) > 21 and r[21] not in ("", "NULL", None) else 0,
                    }
                )
            )
        return {
            "seq": self._seq(),
            "events": events,
            "overrides": [],
            "marks": {},
            "workflow": {"stage": 0, "stv": 4, "flagged": [], "version": 0},
            "review": {"ids": [], "version": 0},
            "tags": {"added": [], "by": {}},
            "pairs": [],
            "apmap": {},
        }

    def _row(self, event_id):
        rows = self._rows(
            "select id, year, test, day, hall_id, start, length, evids, na, note, "
            "lk, l, fam, o, ap, version, deleted, updated_at, updated_by, updated_role, "
            "wi, del from p_events where id = %d" % event_id
        )
        if not rows or len(rows[0]) < 20:
            raise NotFound()
        r = rows[0]
        return {
            "id": int(r[0]),
            "year": int(r[1]),
            "test": int(r[2]),
            "day": r[3],
            "hallId": r[4],
            "start": int(r[5]),
            "length": int(r[6]),
            "evids": json.loads(r[7] or "[]"),
            "na": r[8] or "",
            "note": r[9] or "",
            "lk": int(r[10] or 0),
            "l": json.loads(r[11] or "[]"),
            "fam": int(r[12] or 0),
            "o": int(r[13]) if r[13] not in ("", "NULL", None) else None,
            "ap": json.loads(r[14] or "[]"),
            "version": int(r[15]),
            "deleted": int(r[16]),
            "updatedAt": r[17],
            "updatedBy": r[18],
            "updatedRole": r[19],
            "wi": r[20] if len(r) > 20 else "",
            "del": int(r[21]) if len(r) > 21 and r[21] not in ("", "NULL", None) else 0,
        }

    def _audit(self, year, test, actor, role, entity, entity_id, op, before, after):
        self._rows(
            "insert into p_audit "
            "(year, test, by_email, role, entity, entity_id, op, before_json, after_json) "
            "values (%d, %d, %s, %s, %s, %s, %s, %s, %s)"
            % (
                year,
                test,
                auth_store.sql_text(actor),
                auth_store.sql_text(role),
                auth_store.sql_text(entity),
                auth_store.sql_text(str(entity_id)),
                auth_store.sql_text(op),
                auth_store.sql_text(json.dumps(before) if before is not None else ""),
                auth_store.sql_text(json.dumps(after) if after is not None else ""),
            )
        )

    def create_event(self, year, test, body, actor, role, tmp_id):
        fields = clean_event(body, partial=False)
        event = {
            "na": "",
            "note": "",
            "lk": 0,
            "l": [],
            "fam": 0,
            "o": None,
            "ap": [],
            "wi": "",
            "del": 0,
            **fields,
        }
        check_event(event)
        rows = self._rows(
            "insert into p_events "
            "(year, test, day, hall_id, start, length, evids, na, note, lk, l, fam, o, ap, "
            "wi, del, updated_by, updated_role) "
            "values (%d, %d, %s, %s, %d, %d, %s, %s, %s, %d, %s, %d, %s, %s, %s, %d, %s, %s); "
            "select last_insert_id();"
            % (
                year,
                test,
                auth_store.sql_text(event["day"]),
                auth_store.sql_text(event["hallId"]),
                event["start"],
                event["length"],
                auth_store.sql_text(json.dumps(event["evids"])),
                auth_store.sql_text(event["na"]),
                auth_store.sql_text(event["note"]),
                event["lk"],
                auth_store.sql_text(json.dumps(event["l"])),
                event["fam"],
                "null" if event["o"] is None else int(event["o"]),
                auth_store.sql_text(json.dumps(event["ap"])),
                auth_store.sql_text(event["wi"]),
                event["del"],
                auth_store.sql_text(actor),
                auth_store.sql_text(role),
            )
        )
        try:
            event_id = int(rows[-1][0])
        except (IndexError, ValueError):
            raise auth_store.StoreError("the insert returned no id")
        created = self._row(event_id)
        self._audit(year, test, actor, role, "event", event_id, "create", None, _event_row(created))
        return {"id": event_id, "tmpId": tmp_id, "version": 1}

    def patch_event(self, event_id, body, expect, actor, role):
        row = self._row(event_id)
        if row["deleted"]:
            raise Conflict(_event_row(row))
        fields = clean_event(body, partial=True)
        merged = {**{key: row[key] for key in _event_keys()}, **fields}
        if _same(row, merged):
            # Nothing to change: a no-op even when the page's version is stale.
            return {"version": row["version"]}
        if row["version"] != expect:
            raise Conflict(_event_row(row))
        check_event(merged)
        before = _event_row(row)
        rows = self._rows(
            "update p_events set day = %s, hall_id = %s, start = %d, length = %d, "
            "evids = %s, na = %s, note = %s, lk = %d, l = %s, fam = %d, o = %s, ap = %s, "
            "wi = %s, del = %d, "
            "version = version + 1, updated_by = %s, updated_role = %s "
            "where id = %d and version = %d; select row_count();"
            % (
                auth_store.sql_text(merged["day"]),
                auth_store.sql_text(merged["hallId"]),
                merged["start"],
                merged["length"],
                auth_store.sql_text(json.dumps(merged["evids"])),
                auth_store.sql_text(merged["na"]),
                auth_store.sql_text(merged["note"]),
                merged["lk"],
                auth_store.sql_text(json.dumps(merged["l"])),
                merged["fam"],
                "null" if merged["o"] is None else int(merged["o"]),
                auth_store.sql_text(json.dumps(merged["ap"])),
                auth_store.sql_text(merged["wi"]),
                merged["del"],
                auth_store.sql_text(actor),
                auth_store.sql_text(role),
                event_id,
                expect,
            )
        )
        try:
            changed = int(rows[-1][0]) if rows else 0
        except (IndexError, ValueError):
            changed = 0
        if changed != 1:
            raise Conflict(_event_row(self._row(event_id)))
        after = self._row(event_id)
        self._audit(row["year"], row["test"], actor, role, "event", event_id, "patch", before, _event_row(after))
        return {"version": after["version"]}

    def _set_deleted(self, event_id, expect, deleted, actor, role, op):
        row = self._row(event_id)
        if bool(row["deleted"]) == bool(deleted) or row["version"] != expect:
            raise Conflict(_event_row(row))
        before = _event_row(row)
        rows = self._rows(
            "update p_events set deleted = %d, version = version + 1, "
            "updated_by = %s, updated_role = %s where id = %d and version = %d; "
            "select row_count();"
            % (1 if deleted else 0, auth_store.sql_text(actor), auth_store.sql_text(role), event_id, expect)
        )
        try:
            changed = int(rows[-1][0]) if rows else 0
        except (IndexError, ValueError):
            changed = 0
        if changed != 1:
            raise Conflict(_event_row(self._row(event_id)))
        after = self._row(event_id)
        self._audit(row["year"], row["test"], actor, role, "event", event_id, op, before, _event_row(after))
        return None if deleted else {"version": after["version"]}

    def delete_event(self, event_id, expect, actor, role):
        return self._set_deleted(event_id, expect, True, actor, role, "delete")

    def restore_event(self, event_id, expect, actor, role):
        return self._set_deleted(event_id, expect, False, actor, role, "restore")


def for_config(cfg):
    if cfg.get("grid_test_memory"):
        return MemoryGridStore()
    return MySQLGridStore(cfg)
