"""End-to-end tests for the WSGI routing, auth and data endpoints.

No database and no network are used: the live-data functions are patched.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import app
import auth
import auth_store
import grid_store
import live_data


class AppTests(unittest.TestCase):
    PASSWORD = "correct horse battery"
    PASSWORD_2 = "second horse battery"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = self.temp.name
        os.environ["PROGRAM_HOME"] = self.home
        os.makedirs(os.path.join(self.home, "web"))
        with open(os.path.join(self.home, "web", "index.html"), "w") as stream:
            stream.write("<html><body>page</body></html>")
        with open(os.path.join(self.home, "web", "config.json"), "w") as stream:
            stream.write('{"format":"config.json v1"}')
        with open(os.path.join(self.home, "web", "user-guide.html"), "w") as stream:
            stream.write("<html><body><h1>Track Chair Guide</h1></body></html>")
        with open(os.path.join(self.home, "config.json"), "w") as stream:
            json.dump(
                {
                    "password_hash": auth.hash_password(self.PASSWORD),
                    "password_hash_2": auth.hash_password(self.PASSWORD_2),
                    "cookie_secret": "s" * 64,
                    "year": 2027,
                    "years": [2027, 2026],
                    "apply_env": "production",
                    "schedule_env": "production",
                    # D2: the email link is the real route.  The shared password
                    # stays on so the rest of the suite can sign in.
                    "password_login": True,
                    "mail_delivery": "log",
                    # The store is open to every chair in these tests; the
                    # admin-only experiment is tested on its own below.
                    "store_writes": "all",
                    "login_url_base": "https://apply.neffa.org/program.py",
                    "session_days": 30,
                },
                stream,
            )
        app.STORE = auth_store.MemoryStore()
        app.GRID_STORE = grid_store.MemoryGridStore()
        # The real table after auth_schema.sql: Lynn is the Program Chair and
        # Pace is admin, so both reach the authorized-email page.
        app.STORE.put_user("program@neffa.org", "A")
        app.STORE.put_user("pace.willisson@gmail.com", "admin")
        # The shared committee password signs in as this read-only account at
        # the old level, so an unmigrated row still has a test.
        app.STORE.put_user("anonymous", "user")
        _status, _headers, self.cookie = self.login()
        _status, _headers, body = self.call("GET", "/api/v1/me", cookie=self.cookie)
        self.csrf = json.loads(body.decode("utf-8"))["csrf"]

    def tearDown(self):
        app.STORE = None
        app.GRID_STORE = None
        os.environ.pop("PROGRAM_HOME", None)
        self.temp.cleanup()

    # ------------------------------------------------------------------ helpers

    def call(
        self,
        method="GET",
        path="/",
        query="",
        form=None,
        cookie="",
        script="/program.py",
        json_body=None,
        origin="",
        token="",
        authorization="",
        csrf=None,
        role="",
        if_match="",
    ):
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            content_type = "application/json"
        elif form is not None:
            body = urlencode(form, doseq=True).encode("utf-8")
            content_type = "application/x-www-form-urlencoded"
        else:
            body = b""
            content_type = ""
        values = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "SCRIPT_NAME": script,
            "QUERY_STRING": query,
            "CONTENT_LENGTH": str(len(body)),
            "CONTENT_TYPE": content_type,
            "HTTP_COOKIE": cookie,
            "HTTP_ORIGIN": origin,
            "HTTP_X_NEFFA_TOKEN": token,
            "HTTP_X_NEFFA_CSRF": getattr(self, "csrf", "") if csrf is None else csrf,
            "HTTP_AUTHORIZATION": authorization,
            "HTTP_X_NEFFA_ROLE": role,
            "HTTP_IF_MATCH": if_match,
            "HTTPS": "on",
            "wsgi.url_scheme": "https",
            "SERVER_NAME": "apply.neffa.org",
            "SERVER_PORT": "443",
            "wsgi.input": io.BytesIO(body),
        }
        environ = dict(values)
        setup_testing_defaults(environ)
        environ.update(values)
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = headers

        result = app.application(environ, start_response)
        return captured["status"], captured["headers"], b"".join(result)

    def header(self, headers, name):
        for key, value in headers:
            if key.lower() == name.lower():
                return value
        return ""

    def cookie_value(self, headers, name="neffa_program"):
        for key, value in headers:
            if key.lower() == "set-cookie" and value.startswith(name + "="):
                return value.split(";", 1)[0]
        return ""

    def login(self, password=None, form_extra=None):
        form = {"password": password or self.PASSWORD}
        if form_extra:
            form.update(form_extra)
        status, headers, _ = self.call("POST", "/login", form=form)
        cookie = self.cookie_value(headers)
        return status, headers, cookie

    def admin_session(self):
        """A fresh admin session and its CSRF token, for the admin page."""
        session = app.STORE.create_session("pace.willisson@gmail.com", "admin")
        return "neffa_program=" + session["token"], session["csrf"]

    def chair_session(self, level="A", email="program@neffa.org"):
        """A session at a Working-as level (A, T, P, ...), as the page defines."""
        session = app.STORE.create_session(email, level)
        return "neffa_program=" + session["token"], session["csrf"]

    # -------------------------------------------------------------------- tests

    def test_health_needs_no_login(self):
        status, _, body = self.call("GET", "/health")
        self.assertEqual(status, "200 OK")
        self.assertEqual(body, b"ok")

    def test_root_redirects_to_login(self):
        status, headers, _ = self.call()
        self.assertEqual(status, "302 Found")
        self.assertTrue(self.header(headers, "Location").startswith("/program.py/login"))

    def test_login_page(self):
        status, _, body = self.call(path="/login")
        self.assertEqual(status, "200 OK")
        self.assertIn(b'name="email"', body)
        self.assertIn(b'name="password"', body)

    def test_password_login_page_is_still_available(self):
        status, _, body = self.call(path="/login", query="password=1")
        self.assertEqual(status, "200 OK")
        self.assertIn(b'name="password"', body)

    def test_login_failure(self):
        status, _, body = self.call("POST", "/login", form={"password": "wrong"})
        self.assertEqual(status, "401 Unauthorized")
        self.assertIn(b"did not match", body)

    def test_shared_password_signs_in_as_the_anon_account(self):
        status, _, body = self.call("GET", "/api/v1/me", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(me["email"], "anonymous")
        self.assertEqual(me["level"], "user")

    def test_shared_password_is_not_admin(self):
        status, _, _ = self.call("GET", "/admin/users", cookie=self.cookie)
        self.assertEqual(status, "403 Forbidden")

    def test_shared_password_refused_when_the_anon_row_is_gone(self):
        app.STORE.delete_user("anonymous")
        status, _, body = self.call(
            "POST", "/login", form={"password": self.PASSWORD}
        )
        self.assertEqual(status, "503 Service Unavailable")
        self.assertIn(b"not set up", body)

    def test_login_success_and_page(self):
        self.assertTrue(self.cookie.startswith("neffa_program="))
        status, _, body = self.call(cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"page", body)

    def test_guide_is_served_beside_the_page(self):
        status, headers, body = self.call("GET", "/user-guide.html", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"Track Chair Guide", body)
        self.assertEqual(self.header(headers, "Content-Type"), "text/html; charset=utf-8")
        self.assertIn(b'id="neffa-user"', body)

    def test_guide_sends_a_stranger_to_the_login(self):
        status, headers, _ = self.call("GET", "/user-guide.html")
        self.assertEqual(status, "302 Found")
        location = self.header(headers, "Location")
        self.assertTrue(location.startswith("/program.py/login"), location)
        self.assertIn("next=/program.py/user-guide.html", location)

    def test_missing_guide_is_not_found(self):
        os.unlink(os.path.join(self.home, "web", "user-guide.html"))
        status, _, _ = self.call("GET", "/user-guide.html", cookie=self.cookie)
        self.assertEqual(status, "404 Not Found")

    def test_digests_are_served_when_the_build_made_them(self):
        status, _, _ = self.call("GET", "/digests.html", cookie=self.cookie)
        self.assertEqual(status, "404 Not Found")
        with open(os.path.join(self.home, "web", "digests.html"), "w") as stream:
            stream.write("<html><body><h1>Weekly digests</h1></body></html>")
        status, _, body = self.call("GET", "/digests.html", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"Weekly digests", body)

    def test_page_has_the_account_menu(self):
        status, _, body = self.call(cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        text = body.decode("utf-8")
        self.assertIn('id="neffa-user"', text)
        self.assertIn('href="/program.py/logout"', text)
        self.assertIn("Logout", text)
        self.assertIn('title="anonymous"', text)
        self.assertNotIn("Authorized emails", text)
        self.assertNotIn("/program.py/admin/users", text)

    def test_page_has_the_admin_link_for_an_admin(self):
        cookie, _ = self.admin_session()
        status, _, body = self.call(cookie=cookie)
        self.assertEqual(status, "200 OK")
        text = body.decode("utf-8")
        self.assertIn('href="/program.py/admin/users"', text)
        self.assertIn("Authorized emails", text)
        self.assertIn("Logout", text)

    def test_admin_link_is_inside_the_account_menu(self):
        cookie, _ = self.admin_session()
        _, _, body = self.call(cookie=cookie)
        text = body.decode("utf-8")
        menu = text[text.index('id="neffa-user"'):]
        menu = menu[: menu.index("</div>")]
        self.assertIn("/program.py/admin/users", menu)
        self.assertIn("/program.py/logout", menu)

    def test_page_has_the_admin_link_for_the_program_chair(self):
        # Lynn's role is "A", not "admin"; the rights are the same.
        cookie, _ = self.chair_session("A")
        status, _, body = self.call(cookie=cookie)
        self.assertEqual(status, "200 OK")
        text = body.decode("utf-8")
        self.assertIn('href="/program.py/admin/users"', text)
        self.assertIn("Authorized emails", text)

    def test_page_has_no_admin_link_for_a_track_chair(self):
        cookie, _ = self.chair_session("T", "contra@example.org")
        _, _, body = self.call(cookie=cookie)
        text = body.decode("utf-8")
        self.assertNotIn("/program.py/admin/users", text)
        self.assertIn("Logout", text)

    def test_logout_clears_cookie(self):
        status, headers, _ = self.call(path="/logout", cookie=self.cookie)
        self.assertEqual(status, "302 Found")
        cookie = self.cookie_value(headers)
        self.assertTrue(cookie)
        self.assertIn("Max-Age=0", self.header(headers, "Set-Cookie"))

    def test_data_needs_login(self):
        status, _, _ = self.call(path="/data/config.json")
        self.assertEqual(status, "401 Unauthorized")

    def test_config_data(self):
        status, _, body = self.call(path="/data/config.json", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"config.json v1", body)

    def test_performers_data(self):
        data = live_data.DataFile(
            body=b"1\tA\t\tPC\n",
            content_type="text/tab-separated-values; charset=utf-8",
            last_modified=1700000000,
            version="v1",
            source="live",
        )
        with mock.patch.object(live_data, "get_performers", return_value=data):
            status, headers, body = self.call(path="/data/Performers.csv", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertEqual(body, b"1\tA\t\tPC\n")
        self.assertEqual(self.header(headers, "X-Data-Source"), "live")
        self.assertTrue(self.header(headers, "Last-Modified"))

    def test_applications_data(self):
        data = live_data.DataFile(
            body=b"BLANK,evid\n,T1a\n",
            content_type="text/csv; charset=utf-8",
            last_modified=1700000000,
            version="v1",
            source="cache",
        )
        with mock.patch.object(live_data, "get_applications", return_value=data):
            status, _, body = self.call(
                path="/data/Applications-2027.csv", cookie=self.cookie
            )
        self.assertEqual(status, "200 OK")
        self.assertIn(b"T1a", body)

    def test_stale_cache_is_marked(self):
        data = live_data.DataFile(
            body=b"1\tA\t\t\n",
            content_type="text/tab-separated-values; charset=utf-8",
            last_modified=1700000000,
            version="v1",
            source="stale",
        )
        with mock.patch.object(live_data, "get_members", return_value=data):
            status, headers, _ = self.call(path="/data/Members.csv", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertEqual(self.header(headers, "X-Data-Stale"), "1")

    def test_data_error_is_503(self):
        with mock.patch.object(
            live_data, "get_performers", side_effect=live_data.DataError("no")
        ):
            status, _, _ = self.call(path="/data/Performers.csv", cookie=self.cookie)
        self.assertEqual(status, "503 Service Unavailable")

    def test_unsupported_is_501(self):
        with mock.patch.object(
            live_data, "get_applications", side_effect=live_data.Unsupported("not yet")
        ):
            status, _, _ = self.call(
                path="/data/Applications-2027.csv", cookie=self.cookie
            )
        self.assertEqual(status, "501 Not Implemented")

    def test_unknown_data_is_404(self):
        status, _, _ = self.call(path="/data/Nope.csv", cookie=self.cookie)
        self.assertEqual(status, "404 Not Found")

    def test_path_traversal_is_404(self):
        status, _, _ = self.call(
            path="/data/..%2F..%2Fetc%2Fpasswd", cookie=self.cookie
        )
        self.assertEqual(status, "404 Not Found")

    def test_version(self):
        with mock.patch.object(
            live_data, "version_snapshot", return_value={"year": 2027}
        ):
            status, _, body = self.call(path="/version", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        self.assertEqual(json.loads(body.decode("utf-8")), {"year": 2027})

    def test_env_query_sets_cookie_and_redirects(self):
        status, headers, _ = self.call(
            path="/", query="year=2026&apply=test&schedule=test", cookie=self.cookie
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(self.header(headers, "Location"), "/program.py/")
        self.assertIn("neffa_program_env=", self.header(headers, "Set-Cookie"))

    def test_login_does_not_set_workspace(self):
        status, headers, _ = self.login(
            form_extra={"year": "2026", "apply": "test", "schedule": "test"}
        )
        self.assertEqual(status, "302 Found")
        cookies = [value for key, value in headers if key.lower() == "set-cookie"]
        self.assertFalse(any("neffa_program_env=" in value for value in cookies))

    def test_login_accepts_the_second_password(self):
        status, headers, cookie = self.login(password=self.PASSWORD_2)
        self.assertEqual(status, "302 Found")
        self.assertTrue(cookie)

    # ------------------------------------------------------------------ json api

    def api_login(self):
        status, _, body = self.call(
            "POST", "/api/v1/login", json_body={"password": self.PASSWORD}
        )
        self.assertEqual(status, "200 OK")
        return json.loads(body.decode("utf-8"))

    def test_api_login_returns_token_and_user(self):
        data = self.api_login()
        self.assertTrue(data["token"])
        self.assertTrue(data["csrf"])
        self.assertEqual(data["user"]["email"], "anonymous")
        self.assertEqual(data["user"]["level"], "user")
        self.assertGreater(data["expiresIn"], 0)

    def test_api_login_wrong_password(self):
        status, _, body = self.call(
            "POST", "/api/v1/login", json_body={"password": "wrong"}
        )
        self.assertEqual(status, "401 Unauthorized")
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "invalid_password")

    def test_api_me_with_x_neffa_token(self):
        token = self.api_login()["token"]
        status, _, body = self.call("GET", "/api/v1/me", token=token)
        self.assertEqual(status, "200 OK")
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(me["email"], "anonymous")
        self.assertEqual(me["level"], "user")
        self.assertTrue(me["csrf"])
        self.assertEqual(me["year"], 2027)
        self.assertEqual(me["apply"], "production")
        self.assertEqual(me["schedule"], "production")

    def test_api_me_with_authorization_bearer(self):
        token = self.api_login()["token"]
        status, _, _ = self.call(
            "GET", "/api/v1/me", authorization="Bearer " + token
        )
        self.assertEqual(status, "200 OK")

    def test_api_me_without_token(self):
        status, _, body = self.call("GET", "/api/v1/me")
        self.assertEqual(status, "401 Unauthorized")
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "not_signed_in")

    def test_api_me_query_selects_workspace(self):
        token = self.api_login()["token"]
        status, _, body = self.call(
            "GET",
            "/api/v1/me",
            query="year=2026&apply=test&schedule=test",
            token=token,
        )
        self.assertEqual(status, "200 OK")
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(me["year"], 2026)
        self.assertEqual(me["apply"], "test")
        self.assertEqual(me["schedule"], "test")

    def test_cors_preflight_for_dev_origin(self):
        status, headers, _ = self.call(
            "OPTIONS", "/api/v1/me", origin="http://localhost:18411"
        )
        self.assertEqual(status, "204 No Content")
        self.assertEqual(
            self.header(headers, "Access-Control-Allow-Origin"),
            "http://localhost:18411",
        )
        self.assertIn(
            "X-Neffa-Token", self.header(headers, "Access-Control-Allow-Headers")
        )

    def test_cors_disallowed_origin_gets_no_allow_header(self):
        status, headers, _ = self.call(
            "OPTIONS", "/api/v1/me", origin="http://evil.example"
        )
        self.assertEqual(status, "204 No Content")
        self.assertEqual(self.header(headers, "Access-Control-Allow-Origin"), "")

    def test_cors_on_authenticated_me(self):
        token = self.api_login()["token"]
        status, headers, _ = self.call(
            "GET",
            "/api/v1/me",
            token=token,
            origin="http://localhost:18411",
        )
        self.assertEqual(status, "200 OK")
        self.assertEqual(
            self.header(headers, "Access-Control-Allow-Origin"),
            "http://localhost:18411",
        )

    def test_api_login_accepts_the_second_password(self):
        status, _, body = self.call(
            "POST", "/api/v1/login", json_body={"password": self.PASSWORD_2}
        )
        self.assertEqual(status, "200 OK")
        self.assertTrue(json.loads(body.decode("utf-8"))["token"])

    def test_api_login_does_not_set_workspace(self):
        status, headers, _ = self.call(
            "POST", "/api/v1/login", json_body={"password": self.PASSWORD}
        )
        self.assertEqual(status, "200 OK")
        cookies = [value for key, value in headers if key.lower() == "set-cookie"]
        self.assertFalse(any("neffa_program_env=" in value for value in cookies))

    # ------------------------------------------------------------------ settings

    def test_settings_requires_login(self):
        status, headers, _ = self.call("GET", "/settings")
        self.assertEqual(status, "302 Found")
        self.assertIn("/program.py/login", self.header(headers, "Location"))
        self.assertIn("next=/program.py/settings", self.header(headers, "Location"))

    def test_settings_page(self):
        status, _, body = self.call("GET", "/settings", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        text = body.decode("utf-8")
        self.assertIn("Scheduler settings", text)
        self.assertIn('name="year"', text)
        self.assertIn('name="apply"', text)
        self.assertIn('name="schedule"', text)

    def test_settings_saves_workspace(self):
        status, headers, _ = self.call(
            "POST",
            "/settings",
            form={"year": "2026", "apply": "test", "schedule": "test"},
            cookie=self.cookie,
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(
            self.header(headers, "Location"), "/program.py/settings?saved=1"
        )
        env_cookie = self.cookie_value(headers, "neffa_program_env")
        self.assertTrue(env_cookie)
        status, _, body = self.call(
            "GET",
            "/api/v1/settings",
            cookie=self.cookie + "; " + env_cookie,
        )
        self.assertEqual(status, "200 OK")
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["year"], 2026)
        self.assertEqual(data["apply"], "test")
        self.assertEqual(data["schedule"], "test")

    def test_api_settings_get(self):
        status, _, body = self.call("GET", "/api/v1/settings", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["year"], 2027)
        self.assertIn(2026, data["years"])

    def test_api_settings_put(self):
        status, headers, body = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026, "apply": "test", "schedule": "test"},
            cookie=self.cookie,
        )
        self.assertEqual(status, "200 OK")
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["year"], 2026)
        self.assertEqual(data["apply"], "test")
        self.assertTrue(self.cookie_value(headers, "neffa_program_env"))

    def test_api_settings_requires_login(self):
        status, _, body = self.call("GET", "/api/v1/settings")
        self.assertEqual(status, "401 Unauthorized")
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "not_signed_in")

    # ----------------------------------------------------------------- api page

    def test_apitest_needs_login(self):
        status, headers, _ = self.call("GET", "/apitest")
        self.assertEqual(status, "302 Found")
        location = self.header(headers, "Location")
        self.assertIn("/program.py/login", location)
        self.assertIn("next=/program.py/apitest", location)

    def test_apitest_page_is_served_with_base(self):
        status, _, body = self.call("GET", "/apitest", cookie=self.cookie)
        self.assertEqual(status, "200 OK")
        text = body.decode("utf-8")
        self.assertIn("NEFFA API test", text)
        self.assertIn('const BASE = "/program.py"', text)
        self.assertIn("/api/v1/login", text)
        self.assertIn("/data/Webgrid-2026.tsv", text)

    def test_apitest_can_be_disabled(self):
        path = os.path.join(self.home, "config.json")
        with open(path) as stream:
            cfg = json.load(stream)
        cfg["apitest"] = False
        with open(path, "w") as stream:
            json.dump(cfg, stream)
        status, _, _ = self.call("GET", "/apitest", cookie=self.cookie)
        self.assertEqual(status, "404 Not Found")

    def test_login_next_returns_to_apitest(self):
        status, _, body = self.call(
            "GET", "/login", query="next=/program.py/apitest"
        )
        self.assertEqual(status, "200 OK")
        self.assertIn(b'value="/program.py/apitest"', body)
        status, headers, _ = self.call(
            "POST",
            "/login",
            form={"password": self.PASSWORD, "next": "/program.py/apitest"},
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(self.header(headers, "Location"), "/program.py/apitest")

    def test_login_next_rejects_external_url(self):
        status, headers, _ = self.call(
            "POST",
            "/login",
            form={"password": self.PASSWORD, "next": "https://evil.example/"},
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(self.header(headers, "Location"), "/program.py/")

    # ------------------------------------------------------------ email links

    def test_email_login_link_round_trip(self):
        app.STORE.put_user("chair@example.org", "user")
        captured = {}

        def fake_send(cfg, to_email, link):
            captured["email"] = to_email
            captured["link"] = link

        with mock.patch.object(app.mail, "send_login_link", fake_send):
            status, _, body = self.call(
                "POST", "/login", form={"email": "Chair@Example.org"}
            )
        self.assertEqual(status, "200 OK")
        self.assertIn(b"sign-in link", body)
        self.assertEqual(captured["email"], "chair@example.org")
        self.assertIn("token=", captured["link"])
        # With log delivery, the link is shown in the notice box.
        self.assertIn(b"Development mode", body)
        self.assertIn(captured["link"].encode("utf-8"), body)

        token = captured["link"].split("token=", 1)[1]
        status, headers, _ = self.call("GET", "/login", query="token=" + token)
        self.assertEqual(status, "302 Found")
        cookie = self.cookie_value(headers)
        self.assertTrue(cookie)

        status, _, body = self.call("GET", "/api/v1/me", cookie=cookie)
        self.assertEqual(status, "200 OK")
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(me["email"], "chair@example.org")
        self.assertEqual(me["level"], "user")

        # A link works once.
        status, _, _ = self.call("GET", "/login", query="token=" + token)
        self.assertEqual(status, "401 Unauthorized")

    def test_email_login_unknown_address_is_quiet(self):
        with mock.patch.object(app.mail, "send_login_link") as send:
            status, _, body = self.call(
                "POST", "/login", form={"email": "nobody@example.org"}
            )
        self.assertEqual(status, "200 OK")
        self.assertIn(b"If that address is on the list", body)
        send.assert_not_called()

    def test_email_login_rate_limited_in_smtp_mode(self):
        path = os.path.join(self.home, "config.json")
        with open(path) as stream:
            cfg = json.load(stream)
        cfg["mail_delivery"] = "smtp"
        with open(path, "w") as stream:
            json.dump(cfg, stream)
        app.STORE.put_user("chair@example.org", "user")
        with mock.patch.object(app.mail, "send_login_link") as send:
            self.call("POST", "/login", form={"email": "chair@example.org"})
            self.call("POST", "/login", form={"email": "chair@example.org"})
        self.assertEqual(send.call_count, 1)

    def test_email_login_log_mode_is_not_throttled(self):
        # No email is sent, so the cooldown that stops mail spam is skipped and
        # every request shows a fresh link in the notice box.
        app.STORE.put_user("chair@example.org", "user")
        with mock.patch.object(app.mail, "send_login_link") as send:
            _status, _, body_one = self.call(
                "POST", "/login", form={"email": "chair@example.org"}
            )
            _status, _, body_two = self.call(
                "POST", "/login", form={"email": "chair@example.org"}
            )
        self.assertEqual(send.call_count, 2)
        self.assertIn(b"Open the sign-in link", body_one)
        self.assertIn(b"Open the sign-in link", body_two)

    def test_email_login_link_is_not_shown_in_smtp_mode(self):
        path = os.path.join(self.home, "config.json")
        with open(path) as stream:
            cfg = json.load(stream)
        cfg["mail_delivery"] = "smtp"
        with open(path, "w") as stream:
            json.dump(cfg, stream)
        app.STORE.put_user("chair@example.org", "user")
        with mock.patch.object(app.mail, "send_login_link") as send:
            status, _, body = self.call(
                "POST", "/login", form={"email": "chair@example.org"}
            )
        self.assertEqual(status, "200 OK")
        self.assertIn(b"If that address is on the list", body)
        self.assertNotIn(b"Open the sign-in link", body)
        send.assert_called_once()

    # -------------------------------------------------------------- CSRF gate

    def test_csrf_missing_is_refused(self):
        status, _, body = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            csrf="",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "csrf_failed")

    def test_csrf_wrong_is_refused(self):
        status, _, body = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            csrf="not-the-token",
        )
        self.assertEqual(status, "403 Forbidden")

    def test_csrf_right_is_accepted(self):
        status, _, _ = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
        )
        self.assertEqual(status, "200 OK")

    def test_form_post_needs_csrf(self):
        status, headers, _ = self.call(
            "POST",
            "/settings",
            form={"year": "2026"},
            cookie=self.cookie,
            csrf="",
        )
        self.assertEqual(status, "403 Forbidden")

    def test_form_post_with_csrf_succeeds(self):
        status, _, _ = self.call(
            "POST",
            "/settings",
            form={"year": "2026", "csrf": self.csrf},
            cookie=self.cookie,
        )
        self.assertEqual(status, "302 Found")

    def test_origin_from_another_site_is_refused(self):
        status, _, body = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            origin="https://evil.example",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "origin_refused")

    def test_allowed_origin_is_accepted(self):
        status, _, _ = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            origin="http://localhost:18411",
        )
        self.assertEqual(status, "200 OK")

    def test_origin_is_normalized_for_case_and_trailing_slash(self):
        status, _, _ = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            origin="HTTP://LOCALHOST:18411/",
        )
        self.assertEqual(status, "200 OK")

    def test_ai_local_origin_is_accepted(self):
        status, _, _ = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            origin="http://ai.local:18411",
        )
        self.assertEqual(status, "200 OK")

    def test_null_origin_is_treated_as_absent(self):
        # Chromium sends Origin: null on a form POST from a no-referrer page.
        status, _, _ = self.call(
            "PUT",
            "/api/v1/settings",
            json_body={"year": 2026},
            cookie=self.cookie,
            origin="null",
        )
        self.assertEqual(status, "200 OK")

    def test_login_post_with_null_origin_is_accepted(self):
        status, headers, _ = self.call(
            "POST",
            "/login",
            form={"password": self.PASSWORD},
            origin="null",
        )
        self.assertEqual(status, "302 Found")
        self.assertTrue(self.cookie_value(headers))

    def test_login_post_from_a_foreign_origin_is_refused(self):
        status, _, body = self.call(
            "POST",
            "/login",
            form={"password": self.PASSWORD},
            origin="https://evil.example",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn(b"another site", body)

    # ------------------------------------------------------------- grid store

    def chair_with_roles(self, roles=("T",), main=None):
        main = main or roles[0]
        app.STORE.put_roles("chair@example.org", list(roles), main)
        return self.chair_session(main, "chair@example.org")

    def created_event(self, cookie, csrf, **fields):
        body = {
            "day": "S",
            "hallId": "h-01",
            "start": 870,
            "length": 60,
            "evids": ["T297b"],
            "tmpId": 1000041,
        }
        body.update(fields)
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body=body,
            cookie=cookie,
            csrf=csrf,
            role=fields.pop("_role", "T"),
        )
        self.assertEqual(status, "201 Created", raw)
        return json.loads(raw.decode("utf-8"))

    def set_store_mode(self, mode):
        path = os.path.join(self.home, "config.json")
        with open(path) as stream:
            cfg = json.load(stream)
        cfg["store_writes"] = mode
        with open(path, "w") as stream:
            json.dump(cfg, stream)

    def test_me_says_whether_the_store_is_open(self):
        _, _, raw = self.call("GET", "/api/v1/me", cookie=self.cookie)
        me = json.loads(raw.decode("utf-8"))
        # The shared password signs in read-only, so it may not write.
        self.assertEqual(me["store"], {"enabled": True, "writable": False})
        cookie, _ = self.chair_with_roles()
        _, _, raw = self.call("GET", "/api/v1/me", cookie=cookie)
        me = json.loads(raw.decode("utf-8"))
        self.assertEqual(me["store"], {"enabled": True, "writable": True})
        cookie, _ = self.chair_session("A")
        _, _, raw = self.call("GET", "/api/v1/me", cookie=cookie)
        self.assertEqual(
            json.loads(raw.decode("utf-8"))["store"], {"enabled": True, "writable": True}
        )

    def test_the_experiment_mode_keeps_chairs_out(self):
        self.set_store_mode("admin")
        cookie, csrf = self.chair_with_roles()
        _, _, raw = self.call("GET", "/api/v1/me", cookie=cookie)
        self.assertEqual(
            json.loads(raw.decode("utf-8"))["store"], {"enabled": True, "writable": False}
        )
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
            role="T",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn("store_closed", raw.decode("utf-8"))

    def test_the_program_chair_may_write_in_the_experiment_mode(self):
        self.set_store_mode("admin")
        cookie, csrf = self.chair_session("A")
        self.created_event(cookie, csrf, _role="A")

    def test_the_store_can_be_closed(self):
        self.set_store_mode("off")
        cookie, csrf = self.chair_session("A")
        _, _, raw = self.call("GET", "/api/v1/me", cookie=cookie)
        self.assertEqual(
            json.loads(raw.decode("utf-8"))["store"], {"enabled": False, "writable": False}
        )
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
            role="A",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn("store_closed", raw.decode("utf-8"))

    def test_grid_needs_login(self):
        status, _, _ = self.call("GET", "/api/v1/grid")
        self.assertEqual(status, "401 Unauthorized")

    def test_event_create_and_grid_read(self):
        cookie, csrf = self.chair_with_roles()
        created = self.created_event(cookie, csrf)
        self.assertEqual(created["tmpId"], 1000041)
        self.assertEqual(created["version"], 1)
        status, _, raw = self.call(
            "GET", "/api/v1/grid", query="year=2027&test=0", cookie=cookie
        )
        self.assertEqual(status, "200 OK")
        grid = json.loads(raw.decode("utf-8"))
        self.assertEqual(grid["seq"], 1)
        self.assertEqual(len(grid["events"]), 1)
        row = grid["events"][0]
        self.assertEqual(row["id"], created["id"])
        self.assertEqual(row["hallId"], "h-01")
        self.assertEqual(row["evids"], ["T297b"])
        self.assertEqual(row["version"], 1)

    def test_a_what_if_copy_keeps_wi_and_del_in_the_store(self):
        cookie, csrf = self.chair_with_roles()
        self.created_event(cookie, csrf, **{"wi": "T1282d+T441b", "del": True})
        _, _, raw = self.call(
            "GET", "/api/v1/grid", query="year=2027&test=0", cookie=cookie
        )
        row = json.loads(raw.decode("utf-8"))["events"][0]
        self.assertEqual(row["wi"], "T1282d+T441b")
        self.assertTrue(row["del"])

    def test_a_patch_takes_the_version_and_a_stale_one_is_refused(self):
        cookie, csrf = self.chair_with_roles()
        created = self.created_event(cookie, csrf)
        status, _, raw = self.call(
            "PATCH",
            "/api/v1/events/%d" % created["id"],
            json_body={"start": 900},
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="1",
        )
        self.assertEqual(status, "200 OK", raw)
        self.assertEqual(json.loads(raw.decode("utf-8"))["version"], 2)
        status, _, raw = self.call(
            "PATCH",
            "/api/v1/events/%d" % created["id"],
            json_body={"start": 930},
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="1",
        )
        self.assertEqual(status, "409 Conflict")
        self.assertIn("version_conflict", raw.decode("utf-8"))

    def test_a_write_that_changes_nothing_is_a_no_op(self):
        cookie, csrf = self.chair_with_roles()
        created = self.created_event(cookie, csrf)
        self.call(
            "PATCH",
            "/api/v1/events/%d" % created["id"],
            json_body={"start": 900},
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="1",
        )
        # Same start, stale If-Match: no row change, no audit row, version 2.
        status, _, raw = self.call(
            "PATCH",
            "/api/v1/events/%d" % created["id"],
            json_body={"start": 900},
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="1",
        )
        self.assertEqual(status, "200 OK", raw)
        self.assertEqual(json.loads(raw.decode("utf-8"))["version"], 2)
        _, _, raw = self.call(
            "GET", "/api/v1/grid", query="year=2027&test=0", cookie=cookie
        )
        self.assertEqual(json.loads(raw.decode("utf-8"))["seq"], 2)

    def test_delete_is_a_tombstone_and_restore_brings_it_back(self):
        cookie, csrf = self.chair_with_roles()
        created = self.created_event(cookie, csrf)
        status, _, _ = self.call(
            "DELETE",
            "/api/v1/events/%d" % created["id"],
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="1",
        )
        self.assertEqual(status, "204 No Content")
        _, _, raw = self.call(
            "GET", "/api/v1/grid", query="year=2027&test=0", cookie=cookie
        )
        self.assertEqual(json.loads(raw.decode("utf-8"))["events"], [])
        status, _, raw = self.call(
            "POST",
            "/api/v1/events/%d/restore" % created["id"],
            json_body={},
            cookie=cookie,
            csrf=csrf,
            role="T",
            if_match="2",
        )
        self.assertEqual(status, "200 OK", raw)
        self.assertEqual(json.loads(raw.decode("utf-8"))["version"], 3)

    def test_a_read_only_role_cannot_write(self):
        cookie, csrf = self.chair_with_roles()
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
            role="FC",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn("read_only", raw.decode("utf-8"))

    def test_a_role_the_person_does_not_hold_is_refused(self):
        cookie, csrf = self.chair_with_roles()
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
            role="P",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn("role_not_held", raw.decode("utf-8"))

    def test_a_write_needs_the_role_header(self):
        cookie, csrf = self.chair_with_roles()
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "400 Bad Request")

    def test_an_event_is_checked(self):
        cookie, csrf = self.chair_with_roles()
        for body in (
            {"day": "X", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            {"day": "S", "hallId": "h-01", "start": "morning", "length": 60, "evids": ["T297b"]},
            {"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": []},
            {"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["a", "b", "c"]},
        ):
            status, _, _ = self.call(
                "POST", "/api/v1/events", json_body=body, cookie=cookie, csrf=csrf, role="T"
            )
            self.assertEqual(status, "422 Unprocessable Entity", body)

    def test_the_hall_must_be_in_the_settings(self):
        with open(os.path.join(self.home, "web", "config.json"), "w") as stream:
            stream.write(
                '{"format":"config.json v1","halls":[{"id":"h-01","name":"Trade Center West"}]}'
            )
        cookie, csrf = self.chair_with_roles()
        status, _, _ = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-99", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf=csrf,
            role="T",
        )
        self.assertEqual(status, "422 Unprocessable Entity")
        self.created_event(cookie, csrf, hallId="h-01")

    def test_a_grid_write_needs_the_csrf_token(self):
        cookie, csrf = self.chair_with_roles()
        status, _, raw = self.call(
            "POST",
            "/api/v1/events",
            json_body={"day": "S", "hallId": "h-01", "start": 870, "length": 60, "evids": ["T297b"]},
            cookie=cookie,
            csrf="wrong",
            role="T",
        )
        self.assertEqual(status, "403 Forbidden")
        self.assertIn("csrf_failed", raw.decode("utf-8"))

    # ----------------------------------------------------------------- admin

    def test_admin_page_lists_and_adds_users(self):
        cookie, csrf = self.admin_session()
        status, _, body = self.call("GET", "/admin/users", cookie=cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"program@neffa.org", body)
        self.assertIn(b"<h1>Authorized emails</h1>", body)
        self.assertIn(b"<title>Authorized emails</title>", body)
        status, _, _ = self.call(
            "POST",
            "/admin/users",
            form={"email": "new@example.org", "roles": ["T"], "main": "T"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "302 Found")
        user = app.STORE.get_user("new@example.org")
        self.assertEqual(user["level"], "T")
        self.assertEqual(user["roles"], ["T", "FC"])

    def test_me_returns_the_person_roles_with_the_main_first(self):
        app.STORE.put_roles("diane@example.org", ["P", "AD"], "AD")
        cookie, _ = self.chair_session("AD", "diane@example.org")
        status, _, body = self.call("GET", "/api/v1/me", cookie=cookie)
        self.assertEqual(status, "200 OK")
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(me["level"], "AD")
        self.assertEqual(me["roles"], ["AD", "P", "FC"])

    def test_me_returns_every_role_for_the_program_chair(self):
        cookie, _ = self.chair_session("A")
        _, _, body = self.call("GET", "/api/v1/me", cookie=cookie)
        me = json.loads(body.decode("utf-8"))
        self.assertEqual(
            me["roles"], [level for level, _label in auth_store.ROLES]
        )

    def test_admin_page_marks_the_roles_and_the_main_one(self):
        app.STORE.put_roles("diane@example.org", ["P", "AD"], "AD")
        cookie, _ = self.admin_session()
        _, _, body = self.call("GET", "/admin/users", cookie=cookie)
        text = body.decode("utf-8")
        self.assertIn("name='roles' value='AD' checked", text)
        self.assertIn("name='roles' value='P' checked", text)
        self.assertIn("<option value='AD' selected>", text)

    def test_admin_page_saves_roles_and_the_main_role(self):
        app.STORE.put_roles("diane@example.org", ["P"], "P")
        cookie, csrf = self.admin_session()
        status, _, _ = self.call(
            "POST",
            "/admin/users",
            form={"email": "diane@example.org", "roles": ["T", "AD"], "main": "AD"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "302 Found")
        user = app.STORE.get_user("diane@example.org")
        self.assertEqual(user["level"], "AD")
        self.assertEqual(user["roles"], ["T", "AD", "FC"])

    def test_changing_the_roles_signs_that_user_out(self):
        app.STORE.put_roles("diane@example.org", ["P"], "P")
        old = app.STORE.create_session("diane@example.org", "P")
        cookie, csrf = self.admin_session()
        self.call(
            "POST",
            "/admin/users",
            form={"email": "diane@example.org", "roles": ["J"], "main": "J"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertIsNone(app.STORE.get_session(old["token"]))

    def test_admin_page_removes_a_user(self):
        app.STORE.put_user("gone@example.org", "T")
        cookie, csrf = self.admin_session()
        status, _, _ = self.call(
            "POST",
            "/admin/users",
            form={"email": "gone@example.org", "action": "remove"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "302 Found")
        self.assertIsNone(app.STORE.get_user("gone@example.org"))

    def test_admin_page_needs_admin(self):
        app.STORE.put_user("chair@example.org", "T")
        cookie, _ = self.chair_session("T", "chair@example.org")
        status, _, _ = self.call("GET", "/admin/users", cookie=cookie)
        self.assertEqual(status, "403 Forbidden")

    def test_program_chair_has_the_same_rights_as_admin(self):
        cookie, csrf = self.chair_session("A")
        status, _, body = self.call("GET", "/admin/users", cookie=cookie)
        self.assertEqual(status, "200 OK")
        self.assertIn(b"program@neffa.org", body)
        status, _, _ = self.call(
            "POST",
            "/admin/users",
            form={"email": "chair@example.org", "level": "P"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(app.STORE.get_user("chair@example.org")["level"], "P")

    def test_admin_page_has_a_role_checkbox_for_every_role(self):
        cookie, _ = self.admin_session()
        _, _, body = self.call("GET", "/admin/users", cookie=cookie)
        text = body.decode("utf-8")
        # Three users and the add form, each with a checkbox per role.
        self.assertEqual(text.count("name='roles'"), 4 * len(auth_store.ROLES))
        self.assertEqual(
            text.count("name='main'") + text.count('name="main"'), 4
        )
        for level, _label in auth_store.ROLES:
            self.assertIn("value='%s'" % level, text)
        # Lynn's row starts on her own role, not on the first option.
        self.assertIn("<option value='A' selected>", text)

    def test_old_user_level_is_shown_but_not_offered(self):
        cookie, _ = self.admin_session()
        _, _, body = self.call("GET", "/admin/users", cookie=cookie)
        text = body.decode("utf-8")
        # The row keeps the old level as its main role, but no role
        # checkbox offers it, so saving the row means choosing a real role.
        self.assertIn("<code>user</code>", text)
        self.assertIn("<option value='user' selected>", text)
        self.assertNotIn("name='roles' value='user'", text)

    def test_changing_a_role_is_saved(self):
        app.STORE.put_user("chair@example.org", "T")
        cookie, csrf = self.admin_session()
        status, _, _ = self.call(
            "POST",
            "/admin/users",
            form={"email": "chair@example.org", "level": "FAM", "action": "save"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertEqual(status, "302 Found")
        self.assertEqual(app.STORE.get_user("chair@example.org")["level"], "FAM")

    def test_a_role_change_signs_that_user_out(self):
        app.STORE.put_user("chair@example.org", "T")
        old = app.STORE.create_session("chair@example.org", "T")
        cookie, csrf = self.admin_session()
        self.call(
            "POST",
            "/admin/users",
            form={"email": "chair@example.org", "level": "FC", "action": "save"},
            cookie=cookie,
            csrf=csrf,
        )
        self.assertIsNone(app.STORE.get_session(old["token"]))

    def test_a_role_must_be_chosen(self):
        cookie, csrf = self.admin_session()
        for form in (
            {"email": "new@example.org"},
            {"email": "new@example.org", "roles": [], "main": ""},
            {"email": "new@example.org", "level": "user"},
            {"email": "new@example.org", "level": "root"},
            {"email": "new@example.org", "roles": ["AD"], "main": "AD"},
            {"email": "new@example.org", "roles": ["T"], "main": "P"},
        ):
            status, _, body = self.call(
                "POST", "/admin/users", form=form, cookie=cookie, csrf=csrf
            )
            self.assertEqual(status, "400 Bad Request", form)
            self.assertIn(b"role", body.lower())
        self.assertIsNone(app.STORE.get_user("new@example.org"))

    def test_api_logout_ends_the_session(self):
        status, headers, _ = self.call(
            "POST", "/api/v1/logout", cookie=self.cookie
        )
        self.assertEqual(status, "204 No Content")
        self.assertIn("Max-Age=0", self.header(headers, "Set-Cookie"))
        status, _, _ = self.call("GET", "/api/v1/me", cookie=self.cookie)
        self.assertEqual(status, "401 Unauthorized")


if __name__ == "__main__":
    unittest.main()
