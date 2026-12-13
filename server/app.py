"""WSGI application for the NEFFA Scheduler.

Routes (the trampoline is at /program.py, so SCRIPT_NAME is /program.py):

    /                       the prototype page
    /user-guide.html        the track chair guide, beside the page
    /digests.html           the weekly digests page, when it is installed
    /login                  email form; POST sends a sign-in link
    /login?token=...        the link; it starts a session
    /logout                 end this browser's session
    /admin/users            add, change and remove users (admin or Program Chair)
    /settings               year and test/production choice
    /apitest                developer API console
    /api/v1/login           password -> session (development fallback)
    /api/v1/me              email, level, CSRF token, workspace
    /api/v1/settings        workspace choice as JSON
    /data/                  a listing of the available data files
    /data/config.json       settings for the prototype
    /data/Applications-N.csv  live applications for year N
    /data/Performers.csv    live performer list
    /data/Members.csv       live group memberships
    /data/Webgrid-2026.tsv  last year's published grid, if present
    /data/Webgrid-2027.tsv  this year's grid, if present
    /version                small JSON the page can poll
    /health                 "ok", no login, no data

Authentication is by email (D2): the address must be in p_users, a single-use
link goes out through the same SMTP path as the PHP mailer, and the browser
keeps a 30-day server-side session.  Every unsafe request must repeat the
session's CSRF token.  The shared committee password remains as a development
fallback behind the password_login setting.  See auth.py and auth_store.py.
Data files are cached in PROGRAM_HOME/cache and rebuilt only when the source
version changes (see live_data.py).
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import traceback
from email.utils import formatdate
from pathlib import Path
from string import Template
from urllib.parse import parse_qs, quote, unquote, urlsplit
from wsgiref.handlers import CGIHandler

import auth
import auth_store
import grid_store
import live_data
import mail
import settings

DATA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
APPLICATIONS_NAME = re.compile(r"^Applications-(\d{4})\.csv$")
MAX_FORM_BYTES = 8192

# The tests replace this with an auth_store.MemoryStore, so no database is
# touched.
STORE = None

UNSAFE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
CSRF_EXEMPT = ("/login", "/api/v1/login")

# The grid store, replaced by a MemoryGridStore in the tests.
GRID_STORE = None
EVENT_PATH = re.compile(r"^/api/v1/events(?:/(\d+))?(/restore)?/?$")
# The old "user" level is what the shared password signed in as before the
# chair roles; the password itself stays until every chair has an account.
READ_ONLY_ROLES = ("FC", "FAM", "user")

# HTML files that sit beside the page and are served the same way.  The build
# writes the user guide (PLAT-24) and the weekly digests (PLAT-15) there; the
# page links to them with a relative address.
DOC_PAGES = ("user-guide.html", "digests.html")


def _store(cfg):
    if STORE is not None:
        return STORE
    return auth_store.for_config(cfg)

# same-origin, not no-referrer: Chromium sends Origin: null on a form POST
# from a page served with no-referrer, which would trip the origin check for
# every browser sign-in.  Cross-origin requests get no Referer either way.
SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
)


# --------------------------------------------------------------------- responses

def _bytes(body) -> bytes:
    return body if isinstance(body, bytes) else str(body).encode("utf-8")


def _response(start_response, status, body, content_type, headers=None):
    payload = _bytes(body)
    all_headers = list(SECURITY_HEADERS)
    if headers:
        all_headers.extend(headers)
    all_headers.append(("Content-Type", content_type))
    all_headers.append(("Content-Length", str(len(payload))))
    start_response(status, all_headers)
    return [payload]


def _text(start_response, status, message, headers=None):
    return _response(
        start_response,
        status,
        message,
        "text/plain; charset=utf-8",
        [("Cache-Control", "no-store")] + list(headers or []),
    )


def _html(start_response, status, body, headers=None):
    return _response(
        start_response,
        status,
        body,
        "text/html; charset=utf-8",
        [("Cache-Control", "no-store")] + list(headers or []),
    )


def _redirect(start_response, location, cookies=None):
    headers = [("Location", location), ("Cache-Control", "no-store")]
    for cookie in cookies or []:
        headers.append(("Set-Cookie", cookie))
    return _response(
        start_response, "302 Found", b"", "text/plain; charset=utf-8", headers
    )


def _json_response(start_response, status, payload, headers=None):
    return _response(
        start_response,
        status,
        json.dumps(payload, indent=2),
        "application/json; charset=utf-8",
        [("Cache-Control", "no-store")] + list(headers or []),
    )


def _cors_headers(environ, cfg):
    """Allow the development frontend origin, and only that origin.

    Production calls are same-origin and send no Origin header, so they get no
    CORS headers.  The development frontend at localhost:18411 sends Origin and
    an X-Neffa-Token or Authorization header.
    """
    origin = environ.get("HTTP_ORIGIN", "")
    if not origin:
        return []
    allowed = (cfg or {}).get("allowed_origins") or []
    if origin not in allowed:
        return [("Vary", "Origin")]
    return [
        ("Access-Control-Allow-Origin", origin),
        ("Vary", "Origin"),
        ("Access-Control-Allow-Credentials", "true"),
    ]


# --------------------------------------------------------------- request helpers

def _query(environ) -> dict:
    return parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True)


def _read_form_values(environ) -> dict:
    """Every value of every field; a form may repeat a name, as roles does."""
    if "neffa.form_values" in environ:
        return environ["neffa.form_values"]
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0 or length > MAX_FORM_BYTES:
        environ["neffa.form_values"] = {}
        return {}
    raw = environ["wsgi.input"].read(length)
    try:
        values = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        values = {}
    environ["neffa.form_values"] = values
    return values


def _read_form(environ) -> dict:
    # The CSRF guard and the handler may both want the form; read it once.
    if "neffa.form" in environ:
        return environ["neffa.form"]
    values = _read_form_values(environ)
    form = {key: item[0] for key, item in values.items() if item}
    environ["neffa.form"] = form
    return form


def _json_body(environ) -> dict:
    """Read a JSON object body, or form fields as a fallback."""
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0 or length > MAX_FORM_BYTES:
        return {}
    raw = environ["wsgi.input"].read(length)
    content_type = environ.get("CONTENT_TYPE", "").lower()
    if "application/json" in content_type:
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    try:
        values = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        return {}
    return {key: item[0] for key, item in values.items() if item}


def _first(values: dict, name: str, default: str = "") -> str:
    value = values.get(name, default)
    if isinstance(value, list):
        return value[0] if value else default
    return value if value is not None else default


def _script(environ) -> str:
    return environ.get("SCRIPT_NAME", "") or ""


def _base_path(environ) -> str:
    script = _script(environ)
    return (script + "/") if script else "/"


def _cookie_path(environ) -> str:
    return _script(environ) or "/"


# ------------------------------------------------------------------------ config

def _load_config_or_error(start_response):
    try:
        return settings.load_config(), None
    except settings.ConfigError as exc:
        live_data.log("config error: %s" % exc)
        return None, _text(
            start_response,
            "500 Internal Server Error",
            "The scheduler is not configured yet. " + str(exc),
        )


# -------------------------------------------------------------------------- auth

def _request_token(environ, cfg) -> str:
    """The session token from the cookie, or from a header for the dev frontend.

    Apache may strip Authorization from CGI, so X-Neffa-Token is the reliable
    header.  Both are accepted; the cookie wins when both are present.
    """
    cookies = auth.parse_cookies(environ.get("HTTP_COOKIE"))
    token = cookies.get(cfg["cookie_name"], "")
    if token:
        return token
    header = environ.get("HTTP_X_NEFFA_TOKEN", "") or environ.get("HTTP_AUTHORIZATION", "")
    header = (header or "").strip()
    if header.lower().startswith("bearer "):
        header = header[7:].strip()
    return header


def _current_session(environ, cfg) -> dict | None:
    """The session row behind the cookie or header, or None."""
    token = _request_token(environ, cfg)
    if not token:
        return None
    try:
        return _store(cfg).get_session(token)
    except auth_store.StoreError as exc:
        live_data.log("session lookup failed: %s" % exc)
        return None


def _is_authenticated(environ, cfg) -> bool:
    return _current_session(environ, cfg) is not None


# ---------------------------------------------------------------------- CSRF

def _normalize_origin(value) -> str:
    """scheme://host:port, lowercased, with the default port filled in.

    This makes http://AI:18411/ and http://ai:18411 the same origin, and fills
    in :80 or :443 when the port is omitted.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not scheme or not host:
        return ""
    try:
        port = parts.port
    except ValueError:
        return ""
    if port is None:
        port = 443 if scheme == "https" else 80
    return "%s://%s:%d" % (scheme, host, port)


def _allowed_origins(environ, cfg) -> set:
    values = list(cfg.get("allowed_origins") or [])
    scheme = "https" if auth.is_https(environ) else "http"
    host = environ.get("HTTP_HOST", "")
    server = environ.get("SERVER_NAME", "")
    port = environ.get("SERVER_PORT", "")
    if host:
        values.append("%s://%s" % (scheme, host))
        if ":" not in host and port:
            values.append("%s://%s:%s" % (scheme, host, port))
    if server:
        values.append(
            "%s://%s:%s"
            % (scheme, server, port or (443 if scheme == "https" else 80))
        )
    return {key for key in (_normalize_origin(v) for v in values) if key}


def _request_origin(environ) -> str | None:
    """The normalized Origin (or Referer origin), or None when there is neither.

    A present but unusable value (Origin: null, a bad URL) normalizes to "" and
    is not in the allowed set, so it is refused rather than treated as absent.
    """
    origin = (environ.get("HTTP_ORIGIN") or "").strip()
    if origin:
        return _normalize_origin(origin)
    referer = (environ.get("HTTP_REFERER") or "").strip()
    if referer:
        parts = urlsplit(referer)
        if parts.scheme and parts.netloc:
            return _normalize_origin("%s://%s" % (parts.scheme, parts.netloc))
    return None


def _origin_ok(environ, cfg) -> bool:
    """An unsafe request from a browser must not come from a foreign origin.

    An absent Origin (a command-line client or a test) and an unattributed
    ``Origin: null`` are both allowed: Chromium sends null for a same-origin
    form submit from a page with ``Referrer-Policy: no-referrer``, and the null
    origin says "unknown", not "another site".  A real foreign origin is still
    refused.  The CSRF token is the primary defense for writes; for the two
    sign-in entry points the credential is the password or the emailed link.
    """
    origin = _request_origin(environ)
    if not origin:
        return True
    return origin in _allowed_origins(environ, cfg)


def _csrf_from(environ) -> str:
    header = environ.get("HTTP_X_NEFFA_CSRF", "")
    if header:
        return header
    return _read_form(environ).get("csrf", "")


def _forbidden(start_response, path, error, message):
    if path.startswith("/api/"):
        return _json_response(start_response, "403 Forbidden", {"error": error})
    return _text(start_response, "403 Forbidden", message)


def _env_state(environ, cfg) -> dict:
    state = {
        "year": cfg["year"],
        "apply": cfg["apply_env"],
        "schedule": cfg["schedule_env"],
    }
    raw = auth.parse_cookies(environ.get("HTTP_COOKIE")).get(cfg["env_cookie_name"])
    if raw:
        try:
            stored = json.loads(raw)
        except (TypeError, ValueError):
            stored = None
        if isinstance(stored, dict):
            for key in state:
                if key in stored:
                    state[key] = stored[key]
    return _validated_env(state, cfg)


def _validated_env(state: dict, cfg: dict) -> dict:
    try:
        year = int(state.get("year", cfg["year"]))
    except (TypeError, ValueError):
        year = cfg["year"]
    if year not in cfg["years"]:
        year = cfg["year"]
    apply_env = str(state.get("apply", cfg["apply_env"]))
    if apply_env not in settings.APPLY_ENVS:
        apply_env = cfg["apply_env"]
    schedule_env = str(state.get("schedule", cfg["schedule_env"]))
    if schedule_env not in settings.SCHEDULE_ENVS:
        schedule_env = cfg["schedule_env"]
    return {"year": year, "apply": apply_env, "schedule": schedule_env}


def _apply_env_values(state: dict, values: dict, cfg: dict) -> tuple[dict, bool]:
    """Apply year/apply/schedule values from a query or form.  Return changed."""
    new = dict(state)
    changed = False
    if "year" in values:
        try:
            year = int(_first(values, "year"))
        except (TypeError, ValueError):
            year = None
        if year in cfg["years"] and year != new["year"]:
            new["year"] = year
            changed = True
    for key, allowed in (
        ("apply", settings.APPLY_ENVS),
        ("schedule", settings.SCHEDULE_ENVS),
    ):
        if key in values:
            value = _first(values, key)
            if value in allowed and value != new[key]:
                new[key] = value
                changed = True
    return new, changed


def _env_cookie(environ, cfg, state) -> str:
    return auth.make_cookie(
        cfg["env_cookie_name"],
        json.dumps(state, separators=(",", ":")),
        path=_cookie_path(environ),
        max_age=30 * 24 * 3600,
        secure=auth.is_https(environ),
    )


def _safe_next(value, environ) -> str:
    """Only allow a next path inside this app, to avoid an open redirect."""
    base = _base_path(environ)
    path = str(value or "").strip()
    if not path or not path.startswith(base):
        return base
    if path.startswith("//") or "\\" in path or ".." in path:
        return base
    return path


def _password_hashes(cfg) -> list:
    return [cfg.get("password_hash"), cfg.get("password_hash_2")]


def _login_cookie(environ, cfg, token):
    """The session cookie: a random id, HttpOnly, Secure, SameSite=Lax."""
    return auth.make_cookie(
        cfg["cookie_name"],
        token,
        path=_cookie_path(environ),
        max_age=int(cfg["session_days"] * 24 * 3600),
        secure=auth.is_https(environ),
    )


def _start_session(environ, start_response, cfg, email, level, next_path):
    session = _store(cfg).create_session(email, level)
    try:
        _store(cfg).touch_user(email)
    except auth_store.StoreError:
        pass
    live_data.log("sign-in ok")
    return _redirect(
        start_response, next_path, [_login_cookie(environ, cfg, session["token"])]
    )


def _email_login_page(
    environ,
    start_response,
    cfg,
    next_path,
    *,
    error="",
    notice="",
    notice_link="",
    status="200 OK",
):
    page = auth.email_login_page(
        script=_script(environ),
        next_path=next_path,
        error=error,
        notice=notice,
        notice_link=notice_link,
        password_link=bool(cfg.get("password_login")),
        shared_email=str(cfg.get("legacy_email") or ""),
    )
    return _html(start_response, status, page)


def _password_page(
    environ, start_response, cfg, next_path, *, error="", status="401 Unauthorized"
):
    page = auth.login_page(
        script=_script(environ),
        next_path=next_path,
        error=error,
    )
    return _html(start_response, status, page)


def _handle_login(environ, start_response, cfg, method: str, query: dict):
    """D2: email a sign-in link, or accept the development committee password."""
    next_path = _safe_next(_first(query, "next"), environ)

    if method == "GET":
        if _current_session(environ, cfg):
            return _redirect(start_response, next_path)
        token = _first(query, "token")
        if token:
            try:
                email = _store(cfg).consume_login_link(token)
            except auth_store.StoreError:
                email = None
            if not email:
                return _email_login_page(
                    environ,
                    start_response,
                    cfg,
                    next_path,
                    error="That sign-in link has expired or was already used.",
                    status="401 Unauthorized",
                )
            try:
                user = _store(cfg).get_user(email)
            except auth_store.StoreError:
                user = None
            if not user:
                return _email_login_page(
                    environ,
                    start_response,
                    cfg,
                    next_path,
                    error="That address is no longer allowed to sign in.",
                    status="401 Unauthorized",
                )
            try:
                return _start_session(
                    environ,
                    start_response,
                    cfg,
                    user["email"],
                    user["level"],
                    _base_path(environ),
                )
            except auth_store.StoreError:
                return _email_login_page(
                    environ,
                    start_response,
                    cfg,
                    next_path,
                    error="The scheduler is not available right now.",
                    status="503 Service Unavailable",
                )
        if bool(cfg.get("password_login")) and _first(query, "password") == "1":
            return _password_page(
                environ, start_response, cfg, next_path, status="200 OK"
            )
        return _email_login_page(environ, start_response, cfg, next_path)

    if method != "POST":
        return _text(start_response, "405 Method Not Allowed", "Use GET or POST.")

    form = _read_form(environ)
    next_path = _safe_next(form.get("next"), environ)

    # Development fallback: the shared committee password.
    password = form.get("password", "")
    if password:
        if not cfg.get("password_login"):
            live_data.log("password sign-in refused (disabled)")
            return _email_login_page(
                environ,
                start_response,
                cfg,
                next_path,
                error="Password sign-in is turned off. Use the email link.",
                status="403 Forbidden",
            )
        if not auth.verify_any_password(password, _password_hashes(cfg)):
            live_data.log("password sign-in failed")
            return _password_page(
                environ,
                start_response,
                cfg,
                next_path,
                error="That password did not match.",
            )
        try:
            user = _store(cfg).get_user(
                str(cfg.get("legacy_email") or "anonymous")
            )
        except auth_store.StoreError:
            user = None
        if not user:
            live_data.log("shared password account missing")
            return _password_page(
                environ,
                start_response,
                cfg,
                next_path,
                error="The shared password account is not set up.",
                status="503 Service Unavailable",
            )
        return _start_session(
            environ,
            start_response,
            cfg,
            user["email"],
            user["level"],
            next_path,
        )

    # The email link.  The answer is the same whether or not the address is on
    # the list, so the page cannot be used to find out who is.
    email = auth_store.normalize_email(form.get("email"))
    notice = "If that address is on the list, a sign-in link has been sent."
    notice_link = ""
    if auth.valid_email(email):
        try:
            user = _store(cfg).get_user(email)
            # Log delivery sends nothing, so the per-address cooldown (which
            # exists to stop mail spam) is not needed on the development host.
            fresh = (
                cfg.get("mail_delivery") == "log"
                or not _store(cfg).recent_login_link(email)
            )
            if user and fresh:
                token = _store(cfg).create_login_link(email)
                base = cfg.get("login_url_base") or _base_path(environ).rstrip("/")
                link = "%s/login?token=%s" % (base, quote(token))
                mail.send_login_link(cfg, email, link)
                if cfg.get("mail_delivery") == "log":
                    # Development: no mail goes out, so show the link here.
                    notice = "Development mode: no email is sent."
                    notice_link = link
        except (auth_store.StoreError, mail.MailError) as exc:
            live_data.log("sign-in link failed: %s" % exc)
    return _email_login_page(
        environ,
        start_response,
        cfg,
        next_path,
        notice=notice,
        notice_link=notice_link,
    )


def _handle_logout(environ, start_response, cfg):
    token = _request_token(environ, cfg)
    if token:
        try:
            _store(cfg).delete_session(token)
        except auth_store.StoreError:
            pass
    cookie = auth.make_cookie(
        cfg["cookie_name"],
        "",
        path=_cookie_path(environ),
        max_age=0,
        secure=auth.is_https(environ),
    )
    live_data.log("signed out")
    return _redirect(start_response, _base_path(environ) + "login", [cookie])


def _handle_api_logout(environ, start_response, cfg):
    token = _request_token(environ, cfg)
    if token:
        try:
            _store(cfg).delete_session(token)
        except auth_store.StoreError:
            pass
    cookie = auth.make_cookie(
        cfg["cookie_name"],
        "",
        path=_cookie_path(environ),
        max_age=0,
        secure=auth.is_https(environ),
    )
    live_data.log("signed out")
    return _response(
        start_response,
        "204 No Content",
        b"",
        "text/plain; charset=utf-8",
        [("Set-Cookie", cookie), ("Cache-Control", "no-store")],
    )


# ---------------------------------------------------------------------- json api

def _handle_api_login(environ, start_response, cfg, method: str):
    """The development frontend's password sign-in.  Off by default."""
    if method != "POST":
        return _json_response(
            start_response, "405 Method Not Allowed", {"error": "method_not_allowed"}
        )
    if not cfg.get("password_login"):
        return _json_response(
            start_response, "403 Forbidden", {"error": "password_login_disabled"}
        )
    body = _json_body(environ)
    password = str(body.get("password", ""))
    if not auth.verify_any_password(password, _password_hashes(cfg)):
        live_data.log("api sign-in failed")
        return _json_response(
            start_response, "401 Unauthorized", {"error": "invalid_password"}
        )

    email = str(cfg.get("legacy_email") or "anonymous")
    try:
        user = _store(cfg).get_user(email)
        if not user:
            return _json_response(
                start_response,
                "503 Service Unavailable",
                {"error": "shared_account_missing"},
            )
        session = _store(cfg).create_session(user["email"], user["level"])
    except auth_store.StoreError:
        return _json_response(
            start_response, "503 Service Unavailable", {"error": "store_unavailable"}
        )
    cookie = _login_cookie(environ, cfg, session["token"])
    live_data.log("api sign-in ok")
    return _json_response(
        start_response,
        "200 OK",
        {
            "token": session["token"],
            "csrf": session["csrf"],
            "user": {"email": user["email"], "level": user["level"]},
            "expiresIn": int(cfg["session_days"] * 24 * 3600),
        },
        [("Set-Cookie", cookie)],
    )


def _session_roles(cfg, session) -> list:
    """What the page may offer in Working as (decided 2026-12-06).

    The person's own roles, main role first; every role for A and admin.
    """
    if auth_store.may_admin(session["level"]):
        return [role for role, _label in auth_store.ROLES]
    try:
        user = _store(cfg).get_user(session["email"])
    except auth_store.StoreError:
        user = None
    roles = list(user["roles"]) if user else [session["level"]]
    if session["level"] in roles:
        roles.remove(session["level"])
        roles.insert(0, session["level"])
    return roles


def _handle_api_me(environ, start_response, cfg):
    """Who am I, and which workspace is this browser using?"""
    session = _current_session(environ, cfg)
    if not session:
        return _json_response(
            start_response, "401 Unauthorized", {"error": "not_signed_in"}
        )
    state = _env_state(environ, cfg)
    state, _ = _apply_env_values(state, _query(environ), cfg)
    return _json_response(
        start_response,
        "200 OK",
        {
            "email": session["email"],
            "level": session["level"],
            "roles": _session_roles(cfg, session),
            "store": _store_flags(cfg, session),
            "csrf": session["csrf"],
            "year": state["year"],
            "apply": state["apply"],
            "schedule": state["schedule"],
            "expiresAt": session["expires"],
        },
    )


# ------------------------------------------------------------------ grid store

def _grid_store(cfg):
    if GRID_STORE is not None:
        return GRID_STORE
    return grid_store.for_config(cfg)


def _hall_ids(cfg):
    """The halls in the served config, or None when the file leaves them out.

    A short config.json keeps the page's built-in halls, which the server cannot
    read, so an id of the right shape is accepted then.
    """
    try:
        data = json.loads(Path(cfg["web_config"]).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None
    halls = data.get("halls") if isinstance(data, dict) else None
    if not isinstance(halls, list) or not halls:
        return None
    ids = set()
    for hall in halls:
        if isinstance(hall, dict) and (hall.get("id") or hall.get("name")):
            ids.add(hall.get("id") or hall.get("name"))
    return ids or None


def _check_hall(cfg, body):
    hall = body.get("hallId")
    if not hall:
        return
    ids = _hall_ids(cfg)
    if ids is not None and hall not in ids:
        raise grid_store.Invalid("that hall is not in the settings.")


def _grid_place(environ, cfg):
    values = _query(environ)
    try:
        year = int(_first(values, "year", str(cfg["year"])))
    except (TypeError, ValueError):
        raise grid_store.Invalid("year must be a whole number.")
    if year not in cfg["years"]:
        raise grid_store.Invalid("that year is not in the settings.")
    test = 1 if str(_first(values, "test", "0")).lower() in ("1", "test", "true") else 0
    return year, test


def _store_flags(cfg, session):
    """Whether the shared store is open, and whether this person may write."""
    mode = cfg.get("store_writes") or "admin"
    level = session["level"] if session else ""
    may_admin = auth_store.may_admin(level)
    read_only = level in READ_ONLY_ROLES
    return {
        "enabled": mode != "off",
        "writable": mode != "off"
        and not read_only
        and (mode == "all" or may_admin),
    }


def _grid_write_session(environ, cfg, start_response):
    """The session and the role, or the response that refuses the write."""
    session = _current_session(environ, cfg)
    if not session:
        return None, None, _json_response(
            start_response, "401 Unauthorized", {"error": "not_signed_in"}
        )
    flags = _store_flags(cfg, session)
    if not flags["enabled"]:
        return None, None, _json_response(
            start_response,
            "403 Forbidden",
            {"error": "store_closed", "message": "The shared grid is closed."},
        )
    if not flags["writable"]:
        return None, None, _json_response(
            start_response,
            "403 Forbidden",
            {
                "error": "store_closed",
                "message": "The shared grid is not open to chairs yet.",
            },
        )
    role = (environ.get("HTTP_X_NEFFA_ROLE") or "").strip()
    if not role:
        return None, None, _json_response(
            start_response,
            "400 Bad Request",
            {"error": "bad_request", "message": "Send X-Neffa-Role."},
        )
    if not auth_store.assignable(role):
        return None, None, _json_response(
            start_response,
            "403 Forbidden",
            {"error": "role_not_held", "message": "That is not a role you hold."},
        )
    if role in READ_ONLY_ROLES:
        return None, None, _json_response(
            start_response,
            "403 Forbidden",
            {"error": "read_only", "message": "This account is read-only."},
        )
    if not auth_store.may_admin(session["level"]):
        try:
            user = _store(cfg).get_user(session["email"])
        except auth_store.StoreError:
            return None, None, _json_response(
                start_response,
                "503 Service Unavailable",
                {"error": "store_unavailable"},
            )
        if not user or role not in user["roles"]:
            return None, None, _json_response(
                start_response,
                "403 Forbidden",
                {"error": "role_not_held", "message": "That is not a role you hold."},
            )
    return session, role, None


def _expect_version(environ, body):
    raw = str(environ.get("HTTP_IF_MATCH") or "").strip().strip('"')
    if not raw and isinstance(body, dict):
        raw = body.get("version", "")
    if raw in ("", None):
        raise grid_store.Invalid("a version is required; send If-Match.")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise grid_store.Invalid("If-Match must be a whole number.")


def _grid_store_refused(start_response, exc):
    if isinstance(exc, grid_store.Invalid):
        return _json_response(
            start_response,
            "422 Unprocessable Entity",
            {"error": "invalid", "message": exc.message},
        )
    if isinstance(exc, grid_store.NotFound):
        return _json_response(
            start_response, "404 Not Found", {"error": "not_found"}
        )
    if isinstance(exc, grid_store.Conflict):
        return _json_response(
            start_response,
            "409 Conflict",
            {
                "error": "version_conflict",
                "message": "Someone else changed this event.",
                "row": exc.row,
            },
        )
    return _json_response(
        start_response, "503 Service Unavailable", {"error": "store_unavailable"}
    )


def _handle_grid(environ, start_response, cfg, method):
    """The year's work in one read."""
    if method != "GET":
        return _text(start_response, "405 Method Not Allowed", "Use GET.")
    try:
        year, test = _grid_place(environ, cfg)
        data = _grid_store(cfg).grid(year, test)
    except grid_store.Invalid as exc:
        return _grid_store_refused(start_response, exc)
    except auth_store.StoreError as exc:
        live_data.log("grid read failed: %s" % exc)
        return _grid_store_refused(start_response, exc)
    return _json_response(start_response, "200 OK", data)


def _handle_events(environ, start_response, cfg, method):
    """Create, change, remove or restore one event."""
    match = EVENT_PATH.match(environ.get("PATH_INFO", "") or "")
    if not match:
        return _text(start_response, "404 Not Found", "Not found.")
    event_id = int(match.group(1)) if match.group(1) else None
    restoring = bool(match.group(2))
    body = _json_body(environ)
    session, role, refused = _grid_write_session(environ, cfg, start_response)
    if refused is not None:
        return refused
    try:
        _check_hall(cfg, body)
        if method == "POST" and event_id is None:
            year, test = _grid_place(environ, cfg)
            result = _grid_store(cfg).create_event(
                year, test, body, session["email"], role, body.get("tmpId")
            )
            return _json_response(start_response, "201 Created", result)
        if method == "POST" and restoring:
            expect = _expect_version(environ, body)
            return _json_response(
                start_response,
                "200 OK",
                _grid_store(cfg).restore_event(
                    event_id, expect, session["email"], role
                ),
            )
        if method == "PATCH" and event_id is not None:
            expect = _expect_version(environ, body)
            return _json_response(
                start_response,
                "200 OK",
                _grid_store(cfg).patch_event(event_id, body, expect, session["email"], role),
            )
        if method == "DELETE" and event_id is not None:
            expect = _expect_version(environ, body)
            _grid_store(cfg).delete_event(event_id, expect, session["email"], role)
            return _response(
                start_response,
                "204 No Content",
                b"",
                "application/json; charset=utf-8",
                [("Cache-Control", "no-store")],
            )
        return _text(start_response, "405 Method Not Allowed", "Use POST, PATCH or DELETE.")
    except (grid_store.Invalid, grid_store.NotFound, grid_store.Conflict) as exc:
        return _grid_store_refused(start_response, exc)
    except auth_store.StoreError as exc:
        live_data.log("grid write failed: %s" % exc)
        return _grid_store_refused(start_response, exc)


# -------------------------------------------------------------------- admin

def _role_options(current=None, *, placeholder=False) -> str:
    """The role picker: the page's Working-as roles, then admin.

    A row whose level is the old "user" keeps a selected option of its own,
    so the table never claims a role the database does not hold.
    """
    e = html.escape
    options = []
    if placeholder:
        options.append("<option value='' selected disabled>Choose a role</option>")
    known = False
    for level, label in auth_store.ROLES:
        selected = " selected" if level == current else ""
        known = known or level == current
        options.append(
            "<option value='%s'%s>%s &middot; %s</option>"
            % (e(level), selected, e(level), e(label))
        )
    if current and not known:
        options.append(
            "<option value='%s' selected>%s &middot; %s</option>"
            % (e(current), e(current), e(auth_store.role_label(current)))
        )
    return "".join(options)


def _role_checks(roles, main, who) -> str:
    """A checkbox per role, with the main role marked."""
    e = html.escape
    boxes = []
    for level, label in auth_store.ROLES:
        checked = " checked" if level in roles else ""
        boxes.append(
            "<label><input type='checkbox' name='roles' value='%s'%s>"
            "<code>%s</code> %s</label>"
            % (e(level), checked, e(level), e(label))
        )
    return "<div class='roles' role='group' aria-label='Roles for %s'>%s</div>" % (
        e(who),
        "".join(boxes),
    )


def _role_cell(user) -> str:
    e = html.escape
    others = [role for role in user.get("roles") or [] if role != user["level"]]
    tail = ""
    if others:
        tail = " <span class='mut'>&middot; %s</span>" % e(", ".join(others))
    return "<code>%s</code> <span class='mut'>(main)</span>%s" % (
        e(user["level"]),
        tail,
    )


def _admin_page(
    environ, start_response, cfg, session, users, *, error="", status="200 OK"
):
    """The user list and the add/remove forms.  Every form carries the CSRF."""
    e = html.escape
    base = e(_base_path(environ))
    csrf = e(session["csrf"])
    rows = []
    for user in users:
        email = e(user["email"])
        rows.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>"
            "<form method='post' action='%sadmin/users'>"
            "<input type='hidden' name='csrf' value='%s'>"
            "<input type='hidden' name='email' value='%s'>"
            "%s"
            "<label class='main'>Main <select name='main'>%s</select></label>"
            "<button type='submit' name='action' value='save'>Save</button>"
            "<button type='submit' name='action' value='remove'"
            " class='remove'>Remove</button></form></td></tr>"
            % (
                email,
                _role_cell(user),
                e(user["last_activity"] or ""),
                base,
                csrf,
                email,
                _role_checks(user.get("roles") or [user["level"]], user["level"], email),
                _role_options(user["level"]),
            )
        )
    error_html = "<p class='error' role='alert'>%s</p>" % e(error) if error else ""
    page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Authorized emails</title>
<style>
body { margin: 0; font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       background: #f4f1ea; color: #1d1d1b; }
main { max-width: 52rem; margin: 4vh auto; padding: 2rem; background: #fff;
       border: 1px solid #d8d2c4; border-radius: 8px; }
table { border-collapse: collapse; width: 100%%; margin: 1rem 0; }
th, td { text-align: left; padding: .45rem .6rem; border-bottom: 1px solid #e3ded2;
       vertical-align: middle; }
th { background: #f7f5f0; }
td form { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; }
.roles { display: flex; flex-direction: column; gap: .1rem; width: 100%%; margin: .2rem 0; }
.roles label { display: flex; gap: .35rem; align-items: baseline; font-size: .9rem; }
.main { display: flex; gap: .3rem; align-items: center; font-size: .9rem; }
code { font: .9em ui-monospace, SFMono-Regular, Menlo, monospace; background: #f1eee6;
       padding: 0 .25rem; border-radius: 3px; }
input[type=email] { padding: .5rem; font-size: 1rem; border: 1px solid #b9b2a2;
       border-radius: 6px; width: 20rem; }
select { padding: .4rem; font-size: .95rem; border: 1px solid #b9b2a2;
       border-radius: 6px; background: #fff; max-width: 18rem; }
button { padding: .45rem .8rem; font-size: .95rem; font-weight: 600; color: #fff;
       background: #33546b; border: 0; border-radius: 6px; cursor: pointer; }
button.remove { background: #8a1f11; }
.error { color: #8a1f11; background: #fbe9e6; border: 1px solid #e2b4ad;
       padding: .5rem .7rem; border-radius: 6px; }
.mut { color: #6b665c; font-size: .9rem; }
</style></head><body><main>
<h1>Authorized emails</h1>
<p class="mut">Signed in as %s. <a href="%slogout">Sign out</a> &middot;
<a href="%s">Back to the page</a></p>
%s
<table><thead><tr><th>Email</th><th>Roles</th><th>Last activity</th>
<th>Change roles</th></tr></thead>
<tbody>
%s
</tbody></table>
<h2>Add an email</h2>
<form method="post" action="%sadmin/users">
  <input type="hidden" name="csrf" value="%s">
  <p><label>Email <input type="email" name="email" required></label></p>
  <div class="roles">%s</div>
  <p><label>Main <select name="main">%s</select></label></p>
  <button type="submit" name="action" value="add">Save</button>
</form>
</main></body></html>""" % (
        e(session["email"]),
        base,
        base,
        error_html,
        "\n".join(rows),
        base,
        csrf,
        _role_checks([], None, "the new address"),
        _role_options("T"),
    )
    return _html(start_response, status, page)


def _admin_error(environ, start_response, cfg, session, message, status="400 Bad Request"):
    try:
        users = _store(cfg).list_users()
    except auth_store.StoreError:
        users = []
    return _admin_page(
        environ, start_response, cfg, session, users, error=message, status=status
    )


def _handle_admin_users(environ, start_response, cfg, method):
    """The Program Chair and admin: list the users, change a role, remove one."""
    session = _current_session(environ, cfg)
    if not session:
        return _redirect(start_response, _base_path(environ) + "login")
    if not auth_store.may_admin(session["level"]):
        return _text(
            start_response,
            "403 Forbidden",
            "Only an admin or the Program Chair can manage users.",
        )

    if method == "POST":
        form = _read_form(environ)
        values = _read_form_values(environ)
        email = auth_store.normalize_email(form.get("email"))
        action = form.get("action", "add")
        roles = [value for value in values.get("roles", []) if value]
        if not roles and form.get("level"):
            # An older form, or a script, names one role instead of a set.
            roles = [form["level"]]
        main = form.get("main", "")
        if action == "remove":
            try:
                _store(cfg).delete_user(email)
            except auth_store.StoreError:
                return _admin_error(
                    environ, start_response, cfg, session,
                    "The user list is not available right now.",
                    status="503 Service Unavailable",
                )
            live_data.log("user removed")
            return _redirect(start_response, _base_path(environ) + "admin/users")
        if not auth.valid_email(email):
            return _admin_error(
                environ, start_response, cfg, session,
                "Enter a valid email address.",
            )
        if not roles or any(not auth_store.assignable(role) for role in roles):
            return _admin_error(
                environ, start_response, cfg, session,
                "Choose at least one role from the list.",
            )
        try:
            before = _store(cfg).get_user(email)
            after = _store(cfg).put_roles(email, roles, main)
            if before and (
                before["roles"] != after["roles"] or before["level"] != after["level"]
            ):
                # A role change takes effect now, not when the cookie expires.
                _store(cfg).delete_user_sessions(email)
        except ValueError as exc:
            return _admin_error(environ, start_response, cfg, session, str(exc))
        except auth_store.StoreError:
            return _admin_error(
                environ, start_response, cfg, session,
                "The user list is not available right now.",
                status="503 Service Unavailable",
            )
        live_data.log("user saved")
        return _redirect(start_response, _base_path(environ) + "admin/users")

    if method != "GET":
        return _text(start_response, "405 Method Not Allowed", "Use GET or POST.")
    try:
        users = _store(cfg).list_users()
    except auth_store.StoreError:
        return _text(
            start_response,
            "503 Service Unavailable",
            "The user list is not available right now.",
        )
    return _admin_page(environ, start_response, cfg, session, users)


# ---------------------------------------------------------------------- settings

def _option_list(values, current, labels=None) -> str:
    labels = labels or {}
    out = []
    for value in values:
        selected = " selected" if str(value) == str(current) else ""
        label = labels.get(value, value)
        out.append(
            '<option value="%s"%s>%s</option>'
            % (html.escape(str(value)), selected, html.escape(str(label)))
        )
    return "".join(out)


def _serve_settings(environ, start_response, cfg, state, saved: bool):
    page = Path(__file__).resolve().parent / "settings.html"
    try:
        template = Template(page.read_text(encoding="utf-8"))
    except OSError:
        return _text(start_response, "500 Internal Server Error", "The settings page is not installed.")
    session = _current_session(environ, cfg) or {}
    env_labels = {"production": "Production", "test": "Test"}
    html_text = template.substitute(
        base=html.escape(_script(environ)),
        user=html.escape(session.get("email") or ""),
        csrf=html.escape(session.get("csrf") or ""),
        saved='<p class="ok" role="status">Saved.</p>' if saved else "",
        year_options=_option_list(sorted(cfg["years"], reverse=True), state["year"]),
        apply_options=_option_list(settings.APPLY_ENVS, state["apply"], env_labels),
        schedule_options=_option_list(settings.SCHEDULE_ENVS, state["schedule"], env_labels),
    )
    return _html(start_response, "200 OK", html_text)


def _handle_settings(environ, start_response, cfg, method: str, query: dict):
    """The workspace selector.  This is the only place login-independent settings change."""
    state = _env_state(environ, cfg)
    if method == "POST":
        form = _read_form(environ)
        state, _ = _apply_env_values(state, form, cfg)
        return _redirect(
            start_response,
            _base_path(environ) + "settings?saved=1",
            [_env_cookie(environ, cfg, state)],
        )
    if method != "GET":
        return _text(start_response, "405 Method Not Allowed", "Use GET or POST.")
    saved = _first(query, "saved") == "1"
    return _serve_settings(environ, start_response, cfg, state, saved)


def _handle_api_settings(environ, start_response, cfg, method: str):
    session = _current_session(environ, cfg)
    if not session:
        return _json_response(
            start_response, "401 Unauthorized", {"error": "not_signed_in"}
        )
    state = _env_state(environ, cfg)
    if method in ("PUT", "POST"):
        state, _ = _apply_env_values(state, _json_body(environ), cfg)
        return _json_response(
            start_response,
            "200 OK",
            {
                "year": state["year"],
                "apply": state["apply"],
                "schedule": state["schedule"],
            },
            [("Set-Cookie", _env_cookie(environ, cfg, state))],
        )
    if method == "GET":
        return _json_response(
            start_response,
            "200 OK",
            {
                "year": state["year"],
                "apply": state["apply"],
                "schedule": state["schedule"],
                "years": sorted(cfg["years"], reverse=True),
                "applyEnvs": list(settings.APPLY_ENVS),
                "scheduleEnvs": list(settings.SCHEDULE_ENVS),
            },
        )
    return _json_response(
        start_response, "405 Method Not Allowed", {"error": "method_not_allowed"}
    )


# ------------------------------------------------------------------------- pages

# The account menu is injected into the served page instead of being built into
# the prototype: the page comes from the program-v2-prototype build, and this
# keeps the menu next to the session code and alive across page rebuilds.
USER_MENU_SNIPPET = """<style>
#neffa-user{position:fixed;top:10px;right:12px;z-index:2147483000;color:#33546b;
  font:14px/1.3 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
#neffa-user button{display:block;padding:6px;border:0;border-radius:50%;background:#fff;
  color:#33546b;box-shadow:0 1px 4px #0003;cursor:pointer;line-height:0}
#neffa-user button:hover{background:#eef3f6}
#neffa-user svg{display:block;width:28px;height:28px}
#neffa-user-menu{position:absolute;top:44px;right:0;min-width:10rem;background:#fff;
  border:1px solid #d8d2c4;border-radius:8px;box-shadow:0 4px 16px #0002;
  padding:4px 0;display:none}
#neffa-user-menu.open{display:block}
#neffa-user-menu a{display:block;padding:8px 14px;color:#1d1d1b;text-decoration:none;
  white-space:nowrap}
#neffa-user-menu a:hover{background:#f2f0ea}
</style>
<div id="neffa-user">
  <button type="button" id="neffa-user-button" aria-haspopup="true"
    aria-expanded="false" aria-label="Account menu" title="__EMAIL__">
    <svg viewBox="0 0 32 32" aria-hidden="true" focusable="false" fill="none"
      stroke="currentColor" stroke-width="2.4" stroke-linecap="round">
      <circle cx="16" cy="11" r="5.2"></circle>
      <path d="M6.4 26.6c1.7-4.3 5.3-6.7 9.6-6.7s7.9 2.4 9.6 6.7"></path>
    </svg>
  </button>
  <div id="neffa-user-menu" role="menu" aria-label="Account">
    __ADMIN__<a role="menuitem" href="__LOGOUT__">Logout</a>
  </div>
</div>
<script>
(function () {
  var button = document.getElementById("neffa-user-button");
  var menu = document.getElementById("neffa-user-menu");
  if (!button || !menu) return;
  function setOpen(open) {
    menu.classList.toggle("open", open);
    button.setAttribute("aria-expanded", open ? "true" : "false");
  }
  button.addEventListener("click", function (event) {
    event.stopPropagation();
    setOpen(!menu.classList.contains("open"));
  });
  document.addEventListener("click", function () { setOpen(false); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") setOpen(false);
  });
})();
</script>
"""


def _with_user_menu(text, environ, cfg):
    """Put the account icon just before </body> in the served page."""
    session = _current_session(environ, cfg) or {}
    admin_link = ""
    if auth_store.may_admin(session.get("level")):
        admin_link = (
            '<a role="menuitem" href="%s">Authorized emails</a>\n    '
            % html.escape(_base_path(environ) + "admin/users")
        )
    snippet = USER_MENU_SNIPPET.replace("__ADMIN__", admin_link).replace(
        "__LOGOUT__", html.escape(_base_path(environ) + "logout")
    ).replace("__EMAIL__", html.escape(str(session.get("email") or "")))
    lower = text.lower()
    index = lower.rfind("</body>")
    if index < 0:
        return text + snippet
    return text[:index] + snippet + text[index:]


def _html_with_menu(path, environ, cfg):
    """The file's bytes with the account menu, or (None, None) if it is missing."""
    try:
        raw = Path(path).read_bytes()
        modified = Path(path).stat().st_mtime
    except OSError:
        return None, None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw, modified
    return _with_user_menu(text, environ, cfg).encode("utf-8"), modified


def _serve_page(start_response, cfg, environ):
    page = Path(cfg["page"])
    body, modified = _html_with_menu(page, environ, cfg)
    if body is None:
        return _text(
            start_response,
            "500 Internal Server Error",
            "The prototype page is not installed. Copy dist/deploy/index.html to %s."
            % page,
        )
    return _response(
        start_response,
        "200 OK",
        body,
        "text/html; charset=utf-8",
        [
            ("Cache-Control", "no-store"),
            ("Last-Modified", formatdate(modified, usegmt=True)),
        ],
    )


def _serve_doc(start_response, cfg, environ, name):
    """A page that sits beside the prototype page: the guide, the digests."""
    body, modified = _html_with_menu(Path(cfg["page"]).parent / name, environ, cfg)
    if body is None:
        return _text(start_response, "404 Not Found", "Not found.")
    return _response(
        start_response,
        "200 OK",
        body,
        "text/html; charset=utf-8",
        [
            ("Cache-Control", "no-store"),
            ("Last-Modified", formatdate(modified, usegmt=True)),
        ],
    )


def _serve_apitest(environ, start_response, cfg):
    """The developer's API console.  One HTML file, no build step."""
    page = Path(__file__).resolve().parent / "apitest.html"
    try:
        body = page.read_text(encoding="utf-8")
    except OSError:
        return _text(
            start_response,
            "500 Internal Server Error",
            "The API test page is not installed.",
        )
    session = _current_session(environ, cfg) or {}
    body = body.replace("__BASE__", html.escape(_script(environ)))
    body = body.replace("__CSRF__", json.dumps(session.get("csrf") or ""))
    return _response(
        start_response,
        "200 OK",
        body,
        "text/html; charset=utf-8",
        [("Cache-Control", "no-store")],
    )


def _serve_listing(start_response, cfg, state):
    names = [
        "config.json",
        "Applications-%d.csv" % state["year"],
        "Performers.csv",
        "Members.csv",
    ]
    if live_data.get_schedule(cfg, "Webgrid-2026.tsv", state["schedule"]):
        names.append("Webgrid-2026.tsv")
    if live_data.get_schedule(cfg, "Webgrid-2027.tsv", state["schedule"]):
        names.append("Webgrid-2027.tsv")
    items = "\n".join(
        '<li><a href="%s">%s</a></li>' % (quote(name), html.escape(name))
        for name in names
    )
    page = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>Scheduler data files</title></head><body>"
        "<h1>Scheduler data files</h1><ul>\n%s\n</ul></body></html>" % items
    )
    return _html(start_response, "200 OK", page)


# --------------------------------------------------------------------------- data

def _serve_data(start_response, cfg, state, name: str):
    if not DATA_NAME.match(name):
        return _text(start_response, "404 Not Found", "Not found.")

    found = None
    try:
        if name == "config.json":
            found = live_data.get_config(cfg)
        elif APPLICATIONS_NAME.match(name):
            year = int(APPLICATIONS_NAME.match(name).group(1))
            # Only the year the page asked for; the loader also probes the other
            # year, and building it would cost a download.php call for nothing.
            if year != state["year"]:
                return _text(start_response, "404 Not Found", "Not found.")
            found = live_data.get_applications(cfg, year, state["apply"])
        elif name == "Performers.csv":
            found = live_data.get_performers(cfg)
        elif name == "Members.csv":
            found = live_data.get_members(cfg)
        elif name in ("Webgrid-2026.tsv", "Webgrid-2027.tsv"):
            found = live_data.get_schedule(cfg, name, state["schedule"])
        else:
            return _text(start_response, "404 Not Found", "Not found.")
    except live_data.Unsupported as exc:
        return _text(start_response, "501 Not Implemented", str(exc))
    except live_data.DataError as exc:
        live_data.log("data error for %s: %s" % (name, exc))
        return _text(
            start_response,
            "503 Service Unavailable",
            "The live data is not available right now. Try again in a moment.",
        )

    if found is None:
        return _text(start_response, "404 Not Found", "Not found.")

    headers = [
        ("Cache-Control", "no-store"),
        ("X-Data-Source", found.source),
    ]
    if found.last_modified:
        headers.append(
            ("Last-Modified", formatdate(found.last_modified, usegmt=True))
        )
    if found.source == "stale":
        headers.append(("X-Data-Stale", "1"))
    return _response(start_response, "200 OK", found.body, found.content_type, headers)


def _serve_version(start_response, cfg, state):
    try:
        snapshot = live_data.version_snapshot(
            cfg, state["year"], state["apply"], state["schedule"]
        )
    except live_data.Unsupported as exc:
        return _text(start_response, "501 Not Implemented", str(exc))
    except live_data.DataError as exc:
        live_data.log("version error: %s" % exc)
        return _text(
            start_response,
            "503 Service Unavailable",
            "The live data is not available right now.",
        )
    return _response(
        start_response,
        "200 OK",
        json.dumps(snapshot, indent=2),
        "application/json; charset=utf-8",
        [("Cache-Control", "no-store")],
    )


# ------------------------------------------------------------------------ routing

def _handle_root(environ, start_response, cfg):
    state = _env_state(environ, cfg)
    state, changed = _apply_env_values(state, _query(environ), cfg)
    if changed:
        return _redirect(
            start_response,
            _base_path(environ),
            [_env_cookie(environ, cfg, state)],
        )
    return _serve_page(start_response, cfg, environ)


def _dispatch(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "") or "/"
    script = _script(environ)

    # /program.py (no trailing slash) would make the page's relative data/ URL
    # point at the site root, so send it to /program.py/ first.  Apache may give
    # us PATH_INFO="" or "/" for that request; REQUEST_URI settles it.
    request_uri = environ.get("REQUEST_URI", "").split("?", 1)[0]
    if script and (request_uri == script or (path == "" and not script.endswith("/"))):
        return _redirect(start_response, script + "/")

    if path == "/health":
        return _text(start_response, "200 OK", "ok")

    cfg, error = _load_config_or_error(start_response)
    if error is not None:
        return error

    session = _current_session(environ, cfg)
    authenticated = session is not None

    # CSRF: an unsafe request needs an allowed origin, and every unsafe request
    # except the two sign-in entry points needs the session's token.
    if method in UNSAFE_METHODS:
        if not _origin_ok(environ, cfg):
            live_data.log(
                "origin refused: %s %s origin=%r host=%r"
                % (
                    method,
                    path,
                    environ.get("HTTP_ORIGIN"),
                    environ.get("HTTP_HOST"),
                )
            )
            return _forbidden(
                start_response,
                path,
                "origin_refused",
                "That request came from another site.",
            )
        if path not in CSRF_EXEMPT:
            if not authenticated:
                if path.startswith("/api/"):
                    return _json_response(
                        start_response,
                        "401 Unauthorized",
                        {"error": "not_signed_in"},
                    )
                return _text(start_response, "401 Unauthorized", "Sign in first.")
            if not auth.tokens_match(_csrf_from(environ), session["csrf"]):
                live_data.log("csrf refused: %s %s" % (method, path))
                return _forbidden(
                    start_response,
                    path,
                    "csrf_failed",
                    "The form has expired. Reload the page and try again.",
                )

    if path == "/login":
        return _handle_login(environ, start_response, cfg, method, _query(environ))

    if path in ("/admin/users", "/admin/users/"):
        return _handle_admin_users(environ, start_response, cfg, method)

    if path == "/api/v1/login":
        return _handle_api_login(environ, start_response, cfg, method)

    if path == "/api/v1/logout":
        return _handle_api_logout(environ, start_response, cfg)

    if path == "/api/v1/me":
        return _handle_api_me(environ, start_response, cfg)

    if path == "/api/v1/settings":
        return _handle_api_settings(environ, start_response, cfg, method)

    if not authenticated:
        if path.startswith("/data/") or path == "/version":
            return _text(start_response, "401 Unauthorized", "Sign in first.")
        if path in ("/", "/index.html", "/apitest", "/apitest/", "/settings", "/settings/") or path.lstrip("/") in DOC_PAGES:
            # next must include SCRIPT_NAME (/program.py) or the login's
            # safe-next check will reject it.
            script = _script(environ)
            next_path = (script + path) if script else path
            return _redirect(
                start_response,
                _base_path(environ) + "login?next=" + quote(next_path),
            )
        return _text(start_response, "401 Unauthorized", "Sign in first.")

    if path == "/api/v1/grid":
        return _handle_grid(environ, start_response, cfg, method)

    if path in ("/api/v1/events", "/api/v1/events/") or path.startswith("/api/v1/events/"):
        return _handle_events(environ, start_response, cfg, method)

    if path in ("/", "/index.html"):
        return _handle_root(environ, start_response, cfg)

    if path.lstrip("/") in DOC_PAGES:
        return _serve_doc(start_response, cfg, environ, path.lstrip("/"))

    if path == "/logout":
        return _handle_logout(environ, start_response, cfg)

    if path in ("/settings", "/settings/"):
        return _handle_settings(
            environ, start_response, cfg, method, _query(environ)
        )

    if path in ("/apitest", "/apitest/"):
        if not cfg.get("apitest", True):
            return _text(start_response, "404 Not Found", "Not found.")
        return _serve_apitest(environ, start_response, cfg)

    state = _env_state(environ, cfg)

    if path in ("/data", "/data/"):
        return _serve_listing(start_response, cfg, state)

    if path.startswith("/data/"):
        name = unquote(path[len("/data/"):])
        return _serve_data(start_response, cfg, state, name)

    if path == "/version":
        return _serve_version(start_response, cfg, state)

    if path == "/env":
        state, _ = _apply_env_values(state, _query(environ), cfg)
        return _redirect(
            start_response,
            _base_path(environ),
            [_env_cookie(environ, cfg, state)],
        )

    return _text(start_response, "404 Not Found", "Not found.")


def application(environ, start_response):
    started = time.time()
    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "") or "/"

    try:
        cors_cfg = settings.load_config()
    except settings.ConfigError:
        cors_cfg = None
    cors = _cors_headers(environ, cors_cfg) if cors_cfg else []

    def with_cors(status, headers):
        start_response(status, list(headers) + cors)

    try:
        # CORS preflight for the development frontend.  It needs no login and
        # no config beyond the origin allowlist.
        if method == "OPTIONS":
            return _response(
                with_cors,
                "204 No Content",
                b"",
                "text/plain; charset=utf-8",
                [
                    (
                        "Access-Control-Allow-Methods",
                        "GET, POST, PUT, PATCH, DELETE, OPTIONS",
                    ),
                    (
                        "Access-Control-Allow-Headers",
                        "Content-Type, Authorization, X-Neffa-Token, X-Neffa-CSRF",
                    ),
                    ("Access-Control-Max-Age", "600"),
                ],
            )
        return _dispatch(environ, with_cors)
    except settings.ConfigError as exc:
        live_data.log("config error: %s" % exc)
        return _text(
            with_cors,
            "500 Internal Server Error",
            "The scheduler is not configured yet. " + str(exc),
        )
    except Exception:
        live_data.log(
            "unhandled error: "
            + traceback.format_exc().replace("\n", " | ")[:900]
        )
        return _text(
            with_cors,
            "500 Internal Server Error",
            "The scheduler had an unexpected problem.",
        )
    finally:
        live_data.log(
            "%s %s %.0fms" % (method, path, (time.time() - started) * 1000.0)
        )


def run_cgi():
    """Entry point for the program.py trampoline under Apache."""
    CGIHandler().run(application)


def main():
    """Run locally with the stdlib server, for development only."""
    from wsgiref.simple_server import make_server

    port = int(os.environ.get("PROGRAM_PORT", "8000"))
    print("Serving on http://127.0.0.1:%d/  (PROGRAM_HOME=%s)" % (port, settings.home()))
    make_server("127.0.0.1", port, application).serve_forever()


if __name__ == "__main__":
    main()
