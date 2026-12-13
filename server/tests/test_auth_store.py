"""Tests for the auth store, the token primitives and the mailer.

No database and no network: MySQLStore is tested against a patched
live_data.run_mysql, and the mailer against a patched smtplib.
"""

import ast
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import auth
import auth_store
import live_data
import mail


class TokenTests(unittest.TestCase):
    def test_new_token_is_random_and_long(self):
        one = auth.new_token()
        two = auth.new_token()
        self.assertNotEqual(one, two)
        self.assertGreaterEqual(len(one), 40)

    def test_hash_is_sha256_hex(self):
        self.assertEqual(len(auth.hash_token("x")), 64)
        self.assertEqual(auth.hash_token("x"), auth.hash_token("x"))
        self.assertNotEqual(auth.hash_token("x"), auth.hash_token("y"))

    def test_tokens_match(self):
        self.assertTrue(auth.tokens_match("abc", "abc"))
        self.assertFalse(auth.tokens_match("abc", "abd"))
        self.assertFalse(auth.tokens_match("", "abc"))

    def test_valid_email(self):
        self.assertTrue(auth.valid_email("a@b.c"))
        self.assertTrue(auth.valid_email(" Chair@Example.org "))
        self.assertFalse(auth.valid_email(""))
        self.assertFalse(auth.valid_email("a b@c.d"))
        self.assertFalse(auth.valid_email("a@b"))
        self.assertFalse(auth.valid_email("a@@b.c"))
        self.assertFalse(auth.valid_email("@b.c"))


class RoleTests(unittest.TestCase):
    """The levels are the page's Working-as identifiers, plus admin."""

    def test_ids_match_the_working_as_dropdown(self):
        # roleOptionsHtml in the page: A, then one id per track, then FC, FAM.
        self.assertEqual(
            [level for level, _label in auth_store.ROLES],
            ["A", "T", "P", "R", "J", "F", "M", "AD", "FC", "FAM", "admin"],
        )

    def test_every_offered_level_is_valid(self):
        for level, _label in auth_store.ROLES:
            self.assertTrue(auth_store.valid_level(level))
            self.assertTrue(auth_store.assignable(level))

    def test_the_retired_level_is_valid_but_not_offered(self):
        self.assertTrue(auth_store.valid_level("user"))
        self.assertFalse(auth_store.assignable("user"))

    def test_nothing_else_is_offered(self):
        self.assertFalse(auth_store.assignable("root"))
        self.assertFalse(auth_store.assignable(""))
        self.assertFalse(auth_store.assignable(None))
        self.assertFalse(auth_store.valid_level("root"))

    def test_admin_and_program_chair_may_manage_users(self):
        self.assertTrue(auth_store.may_admin("admin"))
        self.assertTrue(auth_store.may_admin("A"))
        for level in ("T", "P", "R", "J", "F", "M", "FC", "FAM", "user", "", None):
            self.assertFalse(auth_store.may_admin(level), level)

    def test_labels_are_never_empty(self):
        for level, label in auth_store.ROLES:
            self.assertEqual(auth_store.role_label(level), label)
            self.assertTrue(label.strip())
        self.assertEqual(
            auth_store.role_label("user"), "retired shared-password level"
        )
        self.assertEqual(auth_store.role_label("root"), "root")


class RoleSetTests(unittest.TestCase):
    """Several roles per person, with one main role (decided 2026-12-06)."""

    def test_a_chair_role_comes_with_fc(self):
        self.assertEqual(auth_store.clean_roles(["T"]), ["T", "FC"])
        self.assertEqual(auth_store.clean_roles(["T", "AD"]), ["T", "AD", "FC"])

    def test_a_program_chair_or_admin_does_not(self):
        self.assertEqual(auth_store.clean_roles(["A"]), ["A"])
        self.assertEqual(auth_store.clean_roles(["admin"]), ["admin"])
        self.assertEqual(auth_store.clean_roles(["FC"]), ["FC"])

    def test_ad_needs_a_dance_track_role(self):
        with self.assertRaises(ValueError):
            auth_store.clean_roles(["AD"])
        with self.assertRaises(ValueError):
            auth_store.clean_roles(["AD", "J"])
        self.assertEqual(auth_store.clean_roles(["P", "AD"]), ["P", "AD", "FC"])

    def test_a_person_needs_a_role(self):
        for roles in ([], None, [""]):
            with self.assertRaises(ValueError):
                auth_store.clean_roles(roles)

    def test_an_unknown_role_is_refused(self):
        with self.assertRaises(ValueError):
            auth_store.clean_roles(["root"])

    def test_the_retired_level_cannot_be_combined(self):
        self.assertEqual(auth_store.clean_roles(["user"]), ["user"])
        self.assertEqual(auth_store.clean_roles(["user", "T"]), ["T", "FC"])

    def test_the_main_role_is_one_of_the_roles(self):
        self.assertEqual(auth_store.clean_main(["P", "AD"], "AD"), "AD")
        self.assertEqual(auth_store.clean_main(["P", "AD"], ""), "P")
        with self.assertRaises(ValueError):
            auth_store.clean_main(["P", "AD"], "T")

    def test_the_memory_store_keeps_the_roles(self):
        store = auth_store.MemoryStore()
        store.put_roles("diane@example.org", ["P", "AD"], "AD")
        user = store.get_user("diane@example.org")
        self.assertEqual(user["level"], "AD")
        self.assertEqual(user["roles"], ["P", "AD", "FC"])
        self.assertEqual(store.roles_for("diane@example.org"), ["P", "AD", "FC"])
        self.assertIsNone(store.get_user("nobody@example.org"))

    def test_a_single_role_put_still_works(self):
        store = auth_store.MemoryStore()
        store.put_user("chair@example.org", "T")
        self.assertEqual(store.get_user("chair@example.org")["level"], "T")
        self.assertEqual(store.get_user("chair@example.org")["roles"], ["T", "FC"])


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = auth_store.MemoryStore()

    def test_users(self):
        self.store.put_user("Chair@Example.org", "user")
        user = self.store.get_user("chair@example.org")
        self.assertEqual(user["level"], "user")
        self.assertEqual([u["email"] for u in self.store.list_users()], ["chair@example.org"])
        self.store.put_user("chair@example.org", "admin")
        self.assertEqual(self.store.get_user("chair@example.org")["level"], "admin")
        self.store.delete_user("chair@example.org")
        self.assertIsNone(self.store.get_user("chair@example.org"))

    def test_bad_level_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.put_user("a@b.c", "root")

    def test_login_link_is_single_use(self):
        self.store.put_user("a@b.c", "user")
        token = self.store.create_login_link("a@b.c", now=1000)
        self.assertEqual(self.store.consume_login_link(token, now=1001), "a@b.c")
        self.assertIsNone(self.store.consume_login_link(token, now=1002))

    def test_login_link_expires(self):
        token = self.store.create_login_link("a@b.c", now=1000, ttl=60)
        self.assertIsNone(self.store.consume_login_link(token, now=1061))

    def test_login_link_rate_limit(self):
        self.store.create_login_link("a@b.c", now=1000)
        self.assertTrue(self.store.recent_login_link("a@b.c", now=1030))
        self.assertFalse(self.store.recent_login_link("a@b.c", now=1061))

    def test_session_round_trip(self):
        session = self.store.create_session("a@b.c", "user", now=1000)
        found = self.store.get_session(session["token"], now=1001)
        self.assertEqual(found["email"], "a@b.c")
        self.assertEqual(found["level"], "user")
        self.assertEqual(found["csrf"], session["csrf"])

    def test_session_expires(self):
        session = self.store.create_session("a@b.c", "user", now=1000, ttl=60)
        self.assertIsNone(self.store.get_session(session["token"], now=1061))

    def test_session_delete_and_delete_all_for_user(self):
        one = self.store.create_session("a@b.c", "user")
        two = self.store.create_session("a@b.c", "user")
        self.store.delete_session(one["token"])
        self.assertIsNone(self.store.get_session(one["token"]))
        self.store.delete_user_sessions("a@b.c")
        self.assertIsNone(self.store.get_session(two["token"]))

    def test_deleting_a_user_drops_sessions(self):
        self.store.put_user("a@b.c", "user")
        session = self.store.create_session("a@b.c", "user")
        self.store.delete_user("a@b.c")
        self.assertIsNone(self.store.get_session(session["token"]))


class SqlTextTests(unittest.TestCase):
    def test_hex_literal(self):
        self.assertEqual(auth_store.sql_text("a@b.c"), "X'6140622e63'")

    def test_quote_is_not_special(self):
        # A quote in the value would end a string literal; it cannot here.
        self.assertEqual(auth_store.sql_text("a' OR 1=1 --"), "X'6127204f5220313d31202d2d'")


class MySQLStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = auth_store.MySQLStore({"mysql_db": "x"})

    def test_get_user_uses_a_hex_literal(self):
        rows = [["a@b.c", "admin", "2026-11-22 10:00:00"]]
        with mock.patch.object(live_data, "run_mysql", return_value=rows) as run:
            user = self.store.get_user("A@B.C")
        self.assertEqual(user["level"], "admin")
        self.assertIn("X'6140622e63'", run.call_args[0][0])

    def test_get_user_missing(self):
        with mock.patch.object(live_data, "run_mysql", return_value=[]):
            self.assertIsNone(self.store.get_user("a@b.c"))

    def test_put_user_rejects_bad_level(self):
        with self.assertRaises(ValueError):
            self.store.put_user("a@b.c", "root")

    def test_put_user_accepts_a_chair_level(self):
        with mock.patch.object(live_data, "run_mysql", return_value=[]) as run:
            self.store.put_user("a@b.c", "T")
        sql = " ".join(call[0][0] for call in run.call_args_list)
        self.assertIn("X'6140622e63'", sql)
        self.assertIn("'T'", sql)
        self.assertIn("p_user_roles", sql)

    def test_put_user_sql(self):
        with mock.patch.object(live_data, "run_mysql", return_value=[]) as run:
            self.store.put_user("a@b.c", "admin")
        sql = " ".join(call[0][0] for call in run.call_args_list)
        self.assertIn("X'6140622e63'", sql)
        self.assertIn("on duplicate key update", sql)
        self.assertIn("'admin'", sql)
        self.assertIn("insert ignore into p_user_roles", sql)

    def test_consume_login_link(self):
        token = "the-token"
        with mock.patch.object(
            live_data, "run_mysql", return_value=[["a@b.c"], ["1"]]
        ) as run:
            self.assertEqual(self.store.consume_login_link(token, now=1000), "a@b.c")
        self.assertIn(auth.hash_token(token), run.call_args[0][0])

    def test_consume_used_link(self):
        with mock.patch.object(
            live_data, "run_mysql", return_value=[["a@b.c"], ["0"]]
        ):
            self.assertIsNone(self.store.consume_login_link("t", now=1000))

    def test_get_session(self):
        rows = [["a@b.c", "admin", "csrf", "9999999999"]]
        with mock.patch.object(live_data, "run_mysql", return_value=rows):
            found = self.store.get_session("raw", now=1000)
        self.assertEqual(found["email"], "a@b.c")
        self.assertEqual(found["csrf"], "csrf")

    def test_get_session_expired(self):
        rows = [["a@b.c", "admin", "csrf", "1000"]]
        with mock.patch.object(live_data, "run_mysql", return_value=rows):
            self.assertIsNone(self.store.get_session("raw", now=2000))

    def test_create_session_stores_only_the_hash(self):
        with mock.patch.object(live_data, "run_mysql", return_value=[]) as run:
            session = self.store.create_session("a@b.c", "user", now=1000)
        sql = "\n".join(str(call[0][0]) for call in run.call_args_list)
        self.assertIn(auth.hash_token(session["token"]), sql)
        self.assertNotIn(session["token"], sql)
        self.assertIn(session["csrf"], sql)

    def test_store_error_is_plain(self):
        with mock.patch.object(
            live_data, "run_mysql", side_effect=live_data.DataError("no")
        ):
            with self.assertRaises(auth_store.StoreError):
                self.store.list_users()


class MailTests(unittest.TestCase):
    def test_log_mode_sends_nothing(self):
        with mock.patch.object(live_data, "log") as log:
            mail.send_login_link(
                {"mail_delivery": "log"}, "a@b.c", "https://apply.neffa.org/x"
            )
        log.assert_called_once()

    def test_credentials_from_vars(self):
        with mock.patch.object(
            live_data, "run_mysql", return_value=[["user pass"]]
        ) as run:
            self.assertEqual(mail.smtp_credentials({}), ("user", "pass"))
        self.assertIn("smtp_cred", run.call_args[0][0])

    def test_missing_credentials(self):
        with mock.patch.object(live_data, "run_mysql", return_value=[]):
            with self.assertRaises(mail.MailError):
                mail.smtp_credentials({})

    def test_smtp_path(self):
        cfg = {
            "mail_delivery": "smtp",
            "smtp_host": "smtp.example",
            "smtp_port": 587,
            "smtp_from": "program@neffa.org",
        }
        smtp = mock.MagicMock()
        smtp.__enter__.return_value = smtp
        with mock.patch.object(
            mail, "smtp_credentials", return_value=("user", "pass")
        ), mock.patch.object(mail.smtplib, "SMTP", return_value=smtp):
            mail.send_login_link(cfg, "a@b.c", "https://apply.neffa.org/x")
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("user", "pass")
        message = smtp.send_message.call_args[0][0]
        self.assertEqual(message["To"], "a@b.c")
        self.assertIn("https://apply.neffa.org/x", message.get_content())

    def test_smtp_failure_is_logged_with_the_server_reason(self):
        cfg = {"mail_delivery": "smtp"}
        smtp = mock.MagicMock()
        smtp.__enter__.return_value = smtp
        smtp.send_message.side_effect = mail.smtplib.SMTPDataError(
            554, b"Access denied: ses:SendRawEmail"
        )
        with mock.patch.object(
            mail, "smtp_credentials", return_value=("user", "pass")
        ), mock.patch.object(
            mail.smtplib, "SMTP", return_value=smtp
        ), mock.patch.object(live_data, "log") as log:
            with self.assertRaises(mail.MailError):
                mail.send_login_link(cfg, "a@b.c", "https://apply.neffa.org/x")
        logged = " ".join(str(call) for call in log.call_args_list)
        self.assertIn("SMTPDataError", logged)
        self.assertIn("554", logged)
        self.assertIn("Access denied", logged)

SQL_VERB = re.compile(r"\b(?:select|insert|update|delete)\b", re.I)
TABLE_REF = re.compile(
    r"\b(?:from|into)\s+`?([A-Za-z_][A-Za-z0-9_]*)"
    r"|\bupdate\s+`?([A-Za-z_][A-Za-z0-9_]*)\s+set\b",
    re.I,
)


class AuthTableScopeTests(unittest.TestCase):
    """The auth code names no table but its own three.

    The program server writes p_users, p_user_roles, p_login_tokens and
    p_sessions, so the
    "read-only at the database level" note in ADR-003 cannot be met by choosing
    a narrower MySQL account: the same account also runs the PHP application.
    This test is the checkable part of the rule that replaces it.
    """

    def tables_named(self, path):
        """Every table a module names in a string that reads like SQL."""
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        docstrings = set()
        for node in ast.walk(tree):
            if not isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                continue
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(getattr(body[0], "value", None), ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
        names = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstrings or not SQL_VERB.search(node.value):
                continue
            for from_name, update_name in TABLE_REF.findall(node.value):
                names.add(from_name or update_name)
        return names

    def test_the_store_names_only_the_p_tables(self):
        self.assertEqual(
            self.tables_named(auth_store.__file__),
            {"p_users", "p_user_roles", "p_login_tokens", "p_sessions"},
        )

    def test_the_request_handlers_build_no_sql(self):
        # Every write goes through auth_store.py; app.py only calls it.
        self.assertEqual(self.tables_named(os.path.join(SERVER_DIR, "app.py")), set())

    def test_the_scan_finds_a_table_from_another_database(self):
        # The scan reads statements, so a table added to one is not missed.
        with tempfile.NamedTemporaryFile(
            "w", suffix=".py", delete=False, encoding="utf-8"
        ) as stream:
            stream.write('SQL = "select id from json where id = 1"\n')
            path = stream.name
        try:
            self.assertEqual(self.tables_named(path), {"json"})
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
