"""Users, sign-in links and sessions for the program server (D2, D3).

Two implementations of the same small interface:

* ``MemoryStore`` keeps everything in dictionaries.  The tests use it; there is
  no database and no network.
* ``MySQLStore`` talks to the apply database through ``live_data.run_mysql``,
  the mysql client and its login path.  Every value that came from a request is
  written as a hex literal (``X'...'``), so no request text reaches the SQL as
  syntax.

The cookie holds a random session id; the database holds only its SHA-256.  The
CSRF token is random per session, lives in the session row, and every unsafe
request must repeat it.  A sign-in link is random, single use and short lived,
and only its hash is stored.
"""

from __future__ import annotations

import time

import auth
import live_data

SESSION_SECONDS = 30 * 24 * 3600     # a signed-in browser lasts 30 days
LOGIN_LINK_SECONDS = 15 * 60         # a sign-in link lasts 15 minutes
LOGIN_LINK_COOLDOWN = 60             # one link per address per minute

# Access levels.  The identifiers are the page's own "Working as" values
# (roleOptionsHtml in src/view/toolbar-lists.js), so a sign-in role means the
# same thing as a Working-as role:
#
#   A     Program Chair (all tracks)
#   T P R J F M   the six track chairs
#   AD    All Dance chair (owns Contra & square, Couple dance, International)
#   FC    All Tracks (read-only)
#   FAM   Family chair (read-only, all tracks)
#
# "admin" is the system role that also edits this list.  "user" is the level the
# shared committee password signed in as before the chair roles; it is still
# accepted on an old row so a restored dump cannot break a sign-in, and it is
# never offered.  The password itself stays (password_login) until every chair
# has an account.
ROLES = (
    ("A", "Program Chair (all tracks)"),
    ("T", "Contra & square chair"),
    ("P", "Couple dance chair"),
    ("R", "International & more chair"),
    ("J", "Ritual dance chair"),
    ("F", "Dance performance chair"),
    ("M", "Folk music & song chair"),
    ("AD", "All Dance chair"),
    ("FC", "All Tracks (read-only)"),
    ("FAM", "Family chair (read-only, all tracks)"),
    ("admin", "full access, edits this list"),
)
LEVELS = tuple(level for level, _label in ROLES) + ("user",)
ADMIN_LEVELS = ("admin", "A")        # both edit p_users

_LEVEL_ERROR = "access level must be one of " + ", ".join(LEVELS)


class StoreError(RuntimeError):
    """The store could not answer.  The caller shows a plain message."""


def normalize_email(value) -> str:
    return str(value or "").strip().lower()


def valid_level(value) -> bool:
    return value in LEVELS


def may_admin(level) -> bool:
    """The Program Chair and admin keep the same rights over p_users."""
    return level in ADMIN_LEVELS


def assignable(level) -> bool:
    """A level the admin page offers.  The old "user" is not one."""
    return any(level_id == level for level_id, _label in ROLES)


def role_label(level) -> str:
    """The page's wording for an access level, for the admin page."""
    for level_id, label in ROLES:
        if level_id == level:
            return label
    if level == "user":
        return "old shared-password level"
    return str(level)


def sql_text(value) -> str:
    """A MySQL hex literal for an arbitrary string: injection-proof."""
    return "X'%s'" % str(value).encode("utf-8").hex()


def _user(email, level, last_activity, roles=None):
    return {
        "email": email,
        "level": level,
        "last_activity": last_activity,
        "roles": list(roles) if roles else [level],
    }


DANCE_ROLES = ("T", "P", "R")
CHAIR_ROLES = ("T", "P", "R", "J", "F", "M", "AD")


def clean_roles(values):
    """A person's roles, checked and put in a stable order.

    Every chair role comes with FC, so the All Tracks (read-only) view stays
    available (PLAT-03); the All Dance role only ever comes with a dance track
    role.
    """
    roles = []
    for value in values or []:
        role = str(value or "").strip()
        if not role:
            continue
        if not valid_level(role):
            raise ValueError("a role must be one of " + ", ".join(LEVELS))
        if role not in roles:
            roles.append(role)
    if not roles:
        raise ValueError("a person needs at least one role")
    if "AD" in roles and not any(role in DANCE_ROLES for role in roles):
        raise ValueError("the All Dance role needs a dance track role beside it")
    if any(role in CHAIR_ROLES for role in roles) and "FC" not in roles:
        roles.append("FC")
    if "user" in roles and len(roles) > 1:
        # The old level cannot be combined with a real role.
        roles = [role for role in roles if role != "user"]
    return roles


def clean_main(roles, main=None):
    """The main role: one of the person's roles, the first when not given."""
    main = str(main or "").strip()
    if not main:
        return roles[0]
    if main not in roles:
        raise ValueError("the main role must be one of the person's roles")
    return main


class MemoryStore:
    """The same interface as MySQLStore, with no database.  For tests."""

    def __init__(self):
        self.users = {}
        self.links = {}
        self.sessions = {}

    # ------------------------------------------------------------------ users

    def get_user(self, email):
        email = normalize_email(email)
        row = self.users.get(email)
        return dict(row) if row else None

    def list_users(self):
        return [dict(self.users[key]) for key in sorted(self.users)]

    def put_user(self, email, level):
        """One role, which is also the main role (the pre-role-set form)."""
        return self.put_roles(email, [level], level)

    def put_roles(self, email, roles, main=None):
        email = normalize_email(email)
        if not email:
            raise ValueError("email must not be empty")
        roles = clean_roles(roles)
        main = clean_main(roles, main)
        row = self.users.get(email)
        if row is None:
            self.users[email] = _user(email, main, "", roles)
        else:
            row["level"] = main
            row["roles"] = list(roles)
        return self.get_user(email)

    def roles_for(self, email):
        user = self.get_user(email)
        return list(user["roles"]) if user else []

    def delete_user(self, email):
        email = normalize_email(email)
        self.users.pop(email, None)
        self.delete_user_sessions(email)
        for key in [k for k, v in self.links.items() if v["email"] == email]:
            self.links.pop(key, None)

    def touch_user(self, email):
        email = normalize_email(email)
        if email in self.users and not self.users[email]["last_activity"]:
            self.users[email]["last_activity"] = "now"

    # ------------------------------------------------------------ sign-in link

    def recent_login_link(self, email, now=None):
        email = normalize_email(email)
        now = time.time() if now is None else now
        return any(
            v["email"] == email and now - v["created"] < LOGIN_LINK_COOLDOWN
            for v in self.links.values()
        )

    def create_login_link(self, email, now=None, ttl=LOGIN_LINK_SECONDS):
        email = normalize_email(email)
        now = time.time() if now is None else now
        raw = auth.new_token()
        for key in [k for k, v in self.links.items() if v["email"] == email]:
            self.links.pop(key, None)
        self.links[auth.hash_token(raw)] = {
            "email": email,
            "created": now,
            "expires": now + ttl,
            "used": None,
        }
        return raw

    def consume_login_link(self, raw, now=None):
        now = time.time() if now is None else now
        row = self.links.get(auth.hash_token(raw))
        if not row or row["used"] is not None or row["expires"] <= now:
            return None
        row["used"] = now
        return row["email"]

    # --------------------------------------------------------------- sessions

    def create_session(self, email, level, now=None, ttl=SESSION_SECONDS):
        email = normalize_email(email)
        if not valid_level(level):
            raise ValueError(_LEVEL_ERROR)
        now = time.time() if now is None else now
        token = auth.new_token()
        csrf = auth.new_token()
        self.sessions[auth.hash_token(token)] = {
            "email": email,
            "level": level,
            "csrf": csrf,
            "expires": now + ttl,
            "seen": now,
        }
        return {"token": token, "csrf": csrf, "expires": now + ttl}

    def get_session(self, raw, now=None):
        now = time.time() if now is None else now
        row = self.sessions.get(auth.hash_token(raw))
        if not row or row["expires"] <= now:
            return None
        row["seen"] = now
        return {
            "email": row["email"],
            "level": row["level"],
            "csrf": row["csrf"],
            "expires": row["expires"],
        }

    def delete_session(self, raw):
        self.sessions.pop(auth.hash_token(raw), None)

    def delete_user_sessions(self, email):
        email = normalize_email(email)
        for key in [k for k, v in self.sessions.items() if v["email"] == email]:
            self.sessions.pop(key, None)


class MySQLStore:
    """The apply database.  One small query per call through the mysql client."""

    def __init__(self, cfg):
        self.cfg = cfg

    def _rows(self, sql):
        try:
            return live_data.run_mysql(sql, self.cfg)
        except live_data.DataError as exc:
            raise StoreError(str(exc)) from exc

    # ------------------------------------------------------------------ users

    def _roles(self, email, main):
        """The person's roles, main role first, then in the page's order."""
        rows = self._rows(
            "select role from p_user_roles where email = %s"
            % sql_text(email)
        )
        found = [row[0] for row in rows if row]
        order = [role for role, _label in ROLES]
        found.sort(key=lambda role: order.index(role) if role in order else len(order))
        if main in found:
            found.remove(main)
            found.insert(0, main)
        return found or [main]

    def get_user(self, email):
        email = normalize_email(email)
        if not email:
            return None
        rows = self._rows(
            "select email, access_level, coalesce(last_activity, '') "
            "from p_users where email = %s" % sql_text(email)
        )
        if not rows or len(rows[0]) < 3:
            return None
        main = rows[0][1]
        return _user(rows[0][0], main, rows[0][2], self._roles(rows[0][0], main))

    def list_users(self):
        rows = self._rows(
            "select email, access_level, coalesce(last_activity, '') "
            "from p_users order by email"
        )
        role_rows = self._rows(
            "select email, role from p_user_roles order by email"
        )
        by_email = {}
        for row in role_rows:
            if len(row) >= 2:
                by_email.setdefault(row[0], []).append(row[1])
        order = [role for role, _label in ROLES]
        users = []
        for email, main, seen in [row[:3] for row in rows if len(row) >= 3]:
            found = sorted(
                by_email.get(email, [main]),
                key=lambda role: order.index(role) if role in order else len(order),
            )
            if main in found:
                found.remove(main)
                found.insert(0, main)
            users.append(_user(email, main, seen, found or [main]))
        return users

    def put_user(self, email, level):
        """One role, which is also the main role (the pre-role-set form)."""
        return self.put_roles(email, [level], level)

    def put_roles(self, email, roles, main=None):
        email = normalize_email(email)
        if not email:
            raise ValueError("email must not be empty")
        roles = clean_roles(roles)
        main = clean_main(roles, main)
        # One call, one transaction: the person's row and their roles always
        # change together, so a failure cannot leave half a role set behind.
        # Role ids come from the fixed list in ROLES, so they are safe quoted.
        values = ", ".join("(%s, '%s')" % (sql_text(email), role) for role in roles)
        self._rows(
            "start transaction; "
            "insert into p_users (email, access_level) values (%s, '%s') "
            "on duplicate key update access_level = '%s'; "
            "delete from p_user_roles where email = %s and role not in (%s); "
            "insert ignore into p_user_roles (email, role) values %s; "
            "commit;"
            % (
                sql_text(email),
                main,
                main,
                sql_text(email),
                ", ".join("'%s'" % role for role in roles),
                values,
            )
        )
        return self.get_user(email)

    def roles_for(self, email):
        user = self.get_user(email)
        return list(user["roles"]) if user else []

    def delete_user(self, email):
        email = normalize_email(email)
        self._rows(
            "start transaction; "
            "delete from p_users where email = %s; "
            "delete from p_user_roles where email = %s; "
            "commit;" % (sql_text(email), sql_text(email))
        )
        self.delete_user_sessions(email)
        self._rows(
            "delete from p_login_tokens where email = %s" % sql_text(email)
        )

    def touch_user(self, email):
        email = normalize_email(email)
        self._rows(
            "update p_users set last_activity = current_timestamp "
            "where email = %s" % sql_text(email)
        )

    # ------------------------------------------------------------ sign-in link

    def recent_login_link(self, email, now=None):
        email = normalize_email(email)
        rows = self._rows(
            "select count(*) from p_login_tokens where email = %s "
            "and created > (now() - interval %d second)"
            % (sql_text(email), LOGIN_LINK_COOLDOWN)
        )
        try:
            return int(rows[0][0]) > 0
        except (IndexError, ValueError):
            return False

    def create_login_link(self, email, now=None, ttl=LOGIN_LINK_SECONDS):
        email = normalize_email(email)
        now = time.time() if now is None else now
        raw = auth.new_token()
        self._rows(
            "delete from p_login_tokens where email = %s" % sql_text(email)
        )
        self._rows(
            "insert into p_login_tokens (token_hash, email, expires) "
            "values ('%s', %s, %d)"
            % (auth.hash_token(raw), sql_text(email), int(now + ttl))
        )
        return raw

    def consume_login_link(self, raw, now=None):
        now = time.time() if now is None else now
        token_hash = auth.hash_token(raw)
        rows = self._rows(
            "select email from p_login_tokens where token_hash = '%s'; "
            "update p_login_tokens set used_at = %d "
            "where token_hash = '%s' and used_at is null and expires > %d; "
            "select row_count()"
            % (token_hash, int(now), token_hash, int(now))
        )
        if not rows or len(rows[0]) < 1:
            return None
        email = rows[0][0]
        try:
            consumed = int(rows[-1][0]) == 1
        except (IndexError, ValueError):
            consumed = False
        return email if consumed else None

    # --------------------------------------------------------------- sessions

    def create_session(self, email, level, now=None, ttl=SESSION_SECONDS):
        email = normalize_email(email)
        if not valid_level(level):
            raise ValueError(_LEVEL_ERROR)
        now = time.time() if now is None else now
        token = auth.new_token()
        csrf = auth.new_token()
        expires = int(now + ttl)
        self._rows("delete from p_sessions where expires < %d" % int(now))
        self._rows(
            "insert into p_sessions "
            "(session_hash, email, access_level, csrf, expires, seen) "
            "values ('%s', %s, '%s', '%s', %d, %d)"
            % (
                auth.hash_token(token),
                sql_text(email),
                level,
                csrf,
                expires,
                int(now),
            )
        )
        return {"token": token, "csrf": csrf, "expires": expires}

    def get_session(self, raw, now=None):
        now = time.time() if now is None else now
        rows = self._rows(
            "select email, access_level, csrf, expires from p_sessions "
            "where session_hash = '%s'" % auth.hash_token(raw)
        )
        if not rows or len(rows[0]) < 4:
            return None
        email, level, csrf, expires = rows[0][:4]
        try:
            expires = int(expires)
        except ValueError:
            return None
        if expires <= now:
            return None
        return {"email": email, "level": level, "csrf": csrf, "expires": expires}

    def delete_session(self, raw):
        self._rows(
            "delete from p_sessions where session_hash = '%s'"
            % auth.hash_token(raw)
        )

    def delete_user_sessions(self, email):
        email = normalize_email(email)
        self._rows(
            "delete from p_sessions where email = %s" % sql_text(email)
        )


def for_config(cfg):
    """The store the running app should use."""
    return MySQLStore(cfg)
