"""Tests for the grid store: the memory implementation and the SQL it builds.

No database and no network: MySQLGridStore is tested against a patched
live_data.run_mysql.
"""

import os
import sys
import unittest
from unittest import mock

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import auth_store
import grid_store
import live_data


EVENT = {
    "day": "S",
    "hallId": "h-01",
    "start": 870,
    "length": 60,
    "evids": ["T297b"],
}


class CleanEventTests(unittest.TestCase):
    def test_a_whole_event(self):
        clean = grid_store.clean_event(dict(EVENT), partial=False)
        self.assertEqual(clean["day"], "S")
        self.assertEqual(clean["evids"], ["T297b"])

    def test_missing_fields_are_refused(self):
        for field in ("day", "hallId", "start", "length", "evids"):
            body = dict(EVENT)
            body.pop(field)
            with self.assertRaises(grid_store.Invalid, msg=field):
                grid_store.clean_event(body, partial=False)

    def test_a_patch_may_hold_one_field(self):
        self.assertEqual(grid_store.clean_event({"start": 900}, partial=True), {"start": 900})

    def test_bad_values_are_refused(self):
        for field, value in (
            ("day", "X"),
            ("hallId", "not a hall"),
            ("start", "morning"),
            ("length", 0),
            ("evids", []),
            ("evids", ["a", "b", "c"]),
            ("na", "wrong"),
            ("note", "x" * 201),
            ("lk", "yes"),
        ):
            body = dict(EVENT)
            body[field] = value
            with self.assertRaises(grid_store.Invalid, msg=field):
                grid_store.clean_event(body, partial=False)

    def test_wi_and_del_are_carried(self):
        clean = grid_store.clean_event(dict(EVENT, **{"wi": "T1282d+T441b", "del": True}), partial=False)
        self.assertEqual(clean["wi"], "T1282d+T441b")
        self.assertEqual(clean["del"], 1)
        absent = grid_store.clean_event(dict(EVENT), partial=False)
        self.assertNotIn("wi", absent)
        self.assertNotIn("del", absent)

    def test_bad_wi_and_del_are_refused(self):
        with self.assertRaises(grid_store.Invalid):
            grid_store.clean_event(dict(EVENT, wi=12), partial=False)
        with self.assertRaises(grid_store.Invalid):
            grid_store.clean_event(dict(EVENT, **{"del": "yes"}), partial=False)

    def test_the_placeholder_kinds(self):
        for kind in ("", "ph", "set", "strike", "jam"):
            body = dict(EVENT, na=kind)
            self.assertEqual(grid_store.clean_event(body, partial=False)["na"], kind)


class MemoryGridTests(unittest.TestCase):
    def setUp(self):
        self.store = grid_store.MemoryGridStore()

    def create(self, **fields):
        body = dict(EVENT, **fields)
        return self.store.create_event(2027, 0, body, "chair@example.org", "T", 1000041)

    def test_create_and_read(self):
        created = self.create()
        self.assertEqual(created["tmpId"], 1000041)
        self.assertEqual(created["version"], 1)
        grid = self.store.grid(2027, 0)
        self.assertEqual(grid["seq"], 1)
        self.assertEqual(len(grid["events"]), 1)
        self.assertEqual(grid["events"][0]["hallId"], "h-01")

    def test_another_year_is_not_sent(self):
        self.create()
        self.assertEqual(self.store.grid(2026, 0)["events"], [])

    def test_summer_letter_and_kind(self):
        created = self.store.create_event(
            2027, 0, dict(EVENT, na="ph", evids=["T"]), "chair@example.org", "T", 7
        )
        row = self.store.grid(2027, 0)["events"][0]
        self.assertEqual(row["na"], "ph")
        self.assertEqual(row["version"], 1)
        self.assertEqual(created["id"], row["id"])

    def test_a_what_if_copy_keeps_wi_and_del(self):
        self.create(**{"wi": "T1282d+T441b", "del": True})
        row = self.store.grid(2027, 0)["events"][0]
        self.assertEqual(row["wi"], "T1282d+T441b")
        self.assertTrue(row["del"])
        plain = self.create()
        fields = {
            key: value
            for key, value in self.store.grid(2027, 0)["events"][1].items()
            if key in ("wi", "del")
        }
        self.assertEqual(fields, {})
        self.assertEqual(plain["version"], 1)

    def test_a_patch_can_clear_del_and_wi(self):
        created = self.create(**{"wi": "T1282d+T441b", "del": True})
        self.store.patch_event(
            created["id"], {"del": False, "wi": ""}, 1, "chair@example.org", "T"
        )
        row = self.store.grid(2027, 0)["events"][0]
        self.assertNotIn("del", row)
        self.assertNotIn("wi", row)

    def test_a_patch_bumps_the_version_and_the_sequence(self):
        created = self.create()
        result = self.store.patch_event(created["id"], {"start": 900}, 1, "chair@example.org", "T")
        self.assertEqual(result["version"], 2)
        self.assertEqual(self.store.grid(2027, 0)["seq"], 2)
        self.assertEqual(self.store.grid(2027, 0)["events"][0]["start"], 900)

    def test_a_stale_patch_is_refused_with_the_row(self):
        created = self.create()
        self.store.patch_event(created["id"], {"start": 900}, 1, "chair@example.org", "T")
        with self.assertRaises(grid_store.Conflict) as caught:
            self.store.patch_event(created["id"], {"start": 930}, 1, "chair@example.org", "T")
        self.assertEqual(caught.exception.row["version"], 2)
        self.assertEqual(caught.exception.row["start"], 900)

    def test_a_write_that_changes_nothing_keeps_the_version_and_the_sequence(self):
        created = self.create()
        result = self.store.patch_event(created["id"], {"start": 870}, 99, "chair@example.org", "T")
        self.assertEqual(result["version"], 1)
        self.assertEqual(self.store.grid(2027, 0)["seq"], 1)

    def test_delete_and_restore(self):
        created = self.create()
        self.store.delete_event(created["id"], 1, "chair@example.org", "T")
        self.assertEqual(self.store.grid(2027, 0)["events"], [])
        self.store.restore_event(created["id"], 2, "chair@example.org", "T")
        self.assertEqual(len(self.store.grid(2027, 0)["events"]), 1)
        self.assertEqual(self.store.grid(2027, 0)["events"][0]["version"], 3)

    def test_a_deleted_row_cannot_be_patched(self):
        created = self.create()
        self.store.delete_event(created["id"], 1, "chair@example.org", "T")
        with self.assertRaises(grid_store.Conflict):
            self.store.patch_event(created["id"], {"start": 900}, 2, "chair@example.org", "T")

    def test_an_unknown_event_is_not_found(self):
        with self.assertRaises(grid_store.NotFound):
            self.store.patch_event(999, {"start": 900}, 1, "chair@example.org", "T")

    def test_the_audit_row_says_who_and_which_role(self):
        created = self.create()
        self.store.patch_event(created["id"], {"start": 900}, 1, "chair@example.org", "T")
        last = self.store.audit[-1]
        self.assertEqual(last["by"], "chair@example.org")
        self.assertEqual(last["role"], "T")
        self.assertEqual(last["op"], "patch")
        self.assertEqual(last["before"]["start"], 870)
        self.assertEqual(last["after"]["start"], 900)


class MySQLGridTests(unittest.TestCase):
    def setUp(self):
        self.store = grid_store.MySQLGridStore({"mysql_db": "x"})
        self.rows = {
            "events": [
                [
                    "7", "2027", "0", "S", "h-01", "870", "60",
                    '["T297b"]', "", "", "0", "[]", "0", "", "[]", "1", "0",
                    "2026-12-13 22:00:00", "chair@example.org", "T",
                ]
            ],
            "audit": [["4"]],
        }

    def fake(self, sql, cfg):
        if "select coalesce(max(seq)" in sql:
            return self.rows["audit"]
        if "insert into p_events" in sql:
            return [["7"]]
        if "select id," in sql:
            return self.rows["events"]
        if "update p_events" in sql:
            return [["1"]]
        return []

    def test_grid_reads_events_and_the_sequence(self):
        with mock.patch.object(live_data, "run_mysql", side_effect=self.fake) as run:
            grid = self.store.grid(2027, 0)
        sql = " ".join(call[0][0] for call in run.call_args_list)
        self.assertIn("from p_events", sql)
        self.assertIn("wi, del", sql)
        self.assertIn("max(seq)", sql)
        self.assertEqual(grid["seq"], 4)
        self.assertEqual(grid["events"][0]["hallId"], "h-01")

    def test_create_writes_the_row_and_an_audit_row(self):
        with mock.patch.object(live_data, "run_mysql", side_effect=self.fake) as run:
            created = self.store.create_event(2027, 0, dict(EVENT), "chair@example.org", "T", 5)
        sql = " ".join(call[0][0] for call in run.call_args_list)
        self.assertIn("insert into p_events", sql)
        self.assertIn("last_insert_id", sql)
        self.assertIn("insert into p_audit", sql)
        self.assertIn("wi, del", sql)
        self.assertEqual(created, {"id": 7, "tmpId": 5, "version": 1})

    def test_patch_names_the_version_it_read(self):
        with mock.patch.object(live_data, "run_mysql", side_effect=self.fake) as run:
            self.store.patch_event(7, {"start": 900}, 1, "chair@example.org", "T")
        sql = " ".join(call[0][0] for call in run.call_args_list)
        self.assertIn("where id = 7 and version = 1", sql)
        self.assertIn("row_count()", sql)
        self.assertIn("insert into p_audit", sql)

    def test_a_stale_patch_reads_the_row_again(self):
        def stale(sql, cfg):
            if "update p_events" in sql:
                return [["0"]]
            return self.fake(sql, cfg)

        with mock.patch.object(live_data, "run_mysql", side_effect=stale):
            with self.assertRaises(grid_store.Conflict) as caught:
                self.store.patch_event(7, {"start": 900}, 6, "chair@example.org", "T")
        self.assertEqual(caught.exception.row["version"], 1)


if __name__ == "__main__":
    unittest.main()
