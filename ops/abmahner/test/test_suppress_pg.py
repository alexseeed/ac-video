#!/usr/bin/env python3
"""Tests für ops/abmahner/suppress_pg.py. psycopg ist gefälscht (drei
DB-Ergebnisse), Aufruf und stdout sind echt."""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

REC = {}


class _FakeCursor:
    def execute(self, sql, params=None):
        REC.setdefault("statements", []).append(sql)
        REC["sql"] = sql
        REC["params"] = params

    def fetchone(self):
        return REC["row"]

    def fetchall(self):
        return REC["rows"].pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeConn:
    def cursor(self):
        return _FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakePsycopg:
    @staticmethod
    def connect(dsn):
        if REC.get("boom"):
            raise RuntimeError("secret-wert@example.com im Treiber")
        REC["dsn"] = dsn
        return _FakeConn()


sys.modules["psycopg"] = _FakePsycopg
import suppress_pg


def run_pg(kind, value, raw, row):
    REC.clear()
    REC["row"] = row
    payload = json.dumps({"kind": kind, "value": value, "raw": raw})
    out, err = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", ["suppress_pg.py", payload]), \
            patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://fake/db"}), \
            redirect_stdout(out), redirect_stderr(err):
        code = suppress_pg.main()
    return code, out.getvalue(), err.getvalue()


class Upsert(unittest.TestCase):
    def test_mail_neu_inserted(self):
        code, out, _ = run_pg("email", "Neu@Firma-Soft.example", '{"partei":"S"}', (True,))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"inserted": 1, "upgraded": 0, "unchanged": 0})
        self.assertNotIn("Firma-Soft.example", out)
        self.assertIn("ON CONFLICT (email_normalized) DO UPDATE", REC["sql"])
        self.assertIn("%s::jsonb", REC["sql"])
        self.assertIn("NOT LIKE", REC["sql"])
        self.assertEqual(REC["params"], ("Neu@Firma-Soft.example", '{"partei":"S"}'))
        self.assertNotIn("email_normalized,", REC["sql"])  # generierte Spalte, nie schreiben

    def test_mail_weich_upgraded(self):
        code, out, _ = run_pg("email", "weich@firma-soft.example", '{"partei":"S"}', (False,))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"inserted": 0, "upgraded": 1, "unchanged": 0})
        self.assertIn("updated_at=now()", REC["sql"])
        self.assertIn("jsonb_build_object('abmahnung',EXCLUDED.raw)", REC["sql"])

    def test_mail_legal_unchanged(self):
        code, out, _ = run_pg("email", "hart@firma-legal.example", '{"partei":"L"}', None)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"inserted": 0, "upgraded": 0, "unchanged": 1})

    def test_domain_weich_upgraded_ohne_updated_at(self):
        code, out, _ = run_pg("domain", "Firma-Soft.example", '{"partei":"S"}', (False,))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"inserted": 0, "upgraded": 1, "unchanged": 0})
        self.assertIn("ON CONFLICT (normalized_domain) DO UPDATE", REC["sql"])
        self.assertNotIn("updated_at", REC["sql"])

    def test_domain_legal_unchanged(self):
        code, out, _ = run_pg("domain", "firma-legal.example", '{"partei":"L"}', None)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"inserted": 0, "upgraded": 0, "unchanged": 1})

    def test_ungueltig_ohne_db(self):
        REC.clear()
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["suppress_pg.py", "kaputt"]), \
                patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://fake/db"}), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(suppress_pg.main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn("dsn", REC)

    def test_db_fehler_nennt_keine_werte(self):
        REC.clear()
        REC["boom"] = True
        out, err = io.StringIO(), io.StringIO()
        payload = json.dumps({"kind": "email", "value": "secret-wert@example.com", "raw": "{}"})
        with patch.object(sys, "argv", ["suppress_pg.py", payload]), \
                patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://fake/db"}), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                self.assertEqual(suppress_pg.main(), 1)
            finally:
                REC.pop("boom", None)
        self.assertNotIn("secret-wert@example.com", err.getvalue())
        self.assertEqual(out.getvalue(), "")


class ListLegal(unittest.TestCase):
    def test_listet_nur_legal_quellen(self):
        REC.clear()
        REC["rows"] = [[("Hart@Firma-Legal.example",)], [("firma-legal.example",)]]
        out, err = io.StringIO(), io.StringIO()
        payload = json.dumps({"kind": "list_legal"})
        with patch.object(sys, "argv", ["suppress_pg.py", payload]), \
                patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://fake/db"}), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(suppress_pg.main(), 0)
        self.assertEqual(json.loads(out.getvalue()),
                         {"emails": ["Hart@Firma-Legal.example"], "domains": ["firma-legal.example"]})
        self.assertEqual(err.getvalue(), "")
        text = " ".join(REC["statements"])
        self.assertIn("suppressed_emails", text)
        self.assertIn("suppressed_domains", text)
        self.assertIn("legal", text)


if __name__ == "__main__":
    unittest.main()
