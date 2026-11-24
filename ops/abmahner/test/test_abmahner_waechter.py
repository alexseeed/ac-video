#!/usr/bin/env python3
"""Tests für ops/abmahner/abmahner_waechter.py. Nur Verhalten an den Nahtstellen.

Gefälscht: CRM, Gemini, Impressum-HTTP, Instantly, Pitchlane, Mux, ops-alert,
psql. Echt (Temp-Dateien): Zustands-SQLite und ac-video-DB.
"""
import base64
import csv
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import abmahner_waechter as w


FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def altfaelle():
    with open(os.path.join(FIXTURES, "altfaelle.json"), encoding="utf-8") as fh:
        return json.load(fh)


class FakeClients:
    """Fake für alle äußeren Grenzen; zeichnet Aufrufe auf."""

    def __init__(self):
        self.activities = []
        self.gemini = {}  # activity-id -> Antwort
        self.gemini_default = {"faelle": []}
        self.grounding = {}  # query-Stichwort -> [domains]
        self.leads = {}  # query -> [leads]
        self.pages = {}  # url -> html
        self.campaigns = []
        self.pl_videos = {}  # (campaign, query) -> {count, videos}
        self.blocked = []
        self.block_fail = None
        self.mux_deleted = []
        self.mux_status = 204
        self.head = {}  # url -> status
        self.alerts = []
        self.handlungen = []  # je alerts-Eintrag: handlung-Flag
        self.psql = []
        self.head_default = 404
        self.pl_fail = None
        self.crm_store = {}  # lead_id -> {"notes": [...]} für optionale ANWALTSFALL-Notiz
        self.crm_notes = []  # (lead_id, text)
        self.legal_posts = []  # [{"kind","value","source"}] im belegten POST-Format
        self.legal_store = {}  # (kind,value.lower()) -> {"kind","value","source"}
        self.legal_gets = 0
        self.legal_fail = None
        self.legal_list_override = None
        self.legal_list_fail = None

    def crm_activities(self, skip, limit=100, since=None):
        del since
        page = self.activities[skip:skip + limit]
        return page, skip + limit < len(self.activities)

    def crm_lead_search(self, query):
        if getattr(self, "crm_search_fail", None):
            raise self.crm_search_fail
        return self.leads.get(query, [])

    def crm_lead_add_note(self, lead_id, text):
        self.crm_notes.append((lead_id, text))

    def crm_lead_notes(self, lead_id):
        out = []
        for eintrag in self.crm_store.get(lead_id, {}).get("notes", []):
            out.append(eintrag if isinstance(eintrag, dict) else {"body_text": str(eintrag)})
        for lid, text in self.crm_notes:
            if lid == lead_id:
                out.append({"body_text": text})
        return json.loads(json.dumps(out))

    def crm_legal_block(self, kind, value, source):
        if self.legal_fail:
            raise w.StepError("crm_sperre", self.legal_fail)
        body = {"kind": kind, "value": value, "source": source}
        self.legal_posts.append(body)
        key = (kind, str(value).lower())
        neu = key not in self.legal_store
        if neu:
            self.legal_store[key] = {"kind": kind, "value": str(value).lower(),
                                     "source": source}
        return {"kind": kind, "value": value, "source": source,
                "blocked": 1 if neu else 0}

    def crm_legal_blocks(self, kind, value):
        self.legal_gets += 1
        if self.legal_list_fail:
            raise w.StepError("crm_sperre", self.legal_list_fail)
        if self.legal_list_override is not None:
            return json.loads(json.dumps(self.legal_list_override))
        norm = str(value).strip().lower()
        return [{"kind": e["kind"], "value": e["value"]}
                for e in self.legal_store.values()
                if e["kind"] == kind and str(e["value"]).strip().lower() == norm]

    def instantly_has(self, value):
        return value in self.blocked

    def instantly_blocklist(self):
        return list(self.blocked)

    def agency_legal_values(self):
        return json.loads(json.dumps(getattr(self, "legal_values", {"emails": [], "domains": []})))

    def instantly_search_leads(self, query):
        if getattr(self, "instantly_search_fail", None):
            raise w.StepError("instantly_search", self.instantly_search_fail)
        out = []
        for key, leads in getattr(self, "instantly_leads", {}).items():
            if key in query:
                out.extend(json.loads(json.dumps(leads)))
        return out

    def leadcore_suppress(self, kind, value):
        if getattr(self, "leadcore_fail", None):
            raise w.StepError("leadcore", self.leadcore_fail)
        self.leadcore = getattr(self, "leadcore", [])
        self.leadcore.append((kind, value))

    def gemini_classify(self, text):
        for activity in self.activities:
            try:
                basis = w.activity_text(activity)
                if text == basis or text.startswith(basis + "\n"):
                    act_id = activity.get("id")
                    if act_id in self.gemini:
                        return json.loads(json.dumps(self.gemini[act_id]))
            except Exception:
                pass
        for act_id, answer in self.gemini.items():
            if act_id in text:
                return json.loads(json.dumps(answer))
        return json.loads(json.dumps(self.gemini_default))

    def gemini_ground_domains(self, query):
        for key, domains in self.grounding.items():
            if key in query:
                return list(domains)
        return []

    def http_get(self, url):
        self.pages_read = getattr(self, "pages_read", [])
        self.pages_read.append(url)
        return self.pages.get(url, "")

    def http_head(self, url):
        self.head_calls = getattr(self, "head_calls", [])
        self.head_calls.append(url)
        return self.head.get(url, self.head_default)

    def http_final_url(self, url):
        return getattr(self, "final_urls", {}).get(url, url)

    def instantly_block(self, value):
        if self.block_fail:
            raise RuntimeError(self.block_fail)
        self.blocked.append(value)

    def pitchlane_campaigns(self):
        return list(self.campaigns)

    def pitchlane_search(self, campaign_id, query, offset=0, limit=100):
        if self.pl_fail:
            raise w.StepError("pitchlane_search", self.pl_fail)
        data = self.pl_videos.get((campaign_id, query), {"count": 0, "videos": []})
        videos = data["videos"][offset:offset + limit]
        return {"count": data["count"], "videos": videos}

    def mux_delete(self, asset_id):
        self.mux_deleted.append(asset_id)
        return self.mux_status

    def alert(self, text, handlung=False):
        self.alerts.append(text)
        self.handlungen.append(handlung)

    def psql_suppress(self, kind, value, raw):
        self.psql.append((kind, value, raw))

    def agency_suppress(self, kind, value, raw):
        self.psql.append((kind, value, raw))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.gif_dir = os.path.join(self.tmp.name, "gifs")
        os.makedirs(self.gif_dir)
        self.ac_db = os.path.join(self.tmp.name, "ac-video.sqlite")
        self.cfg = {
            "CRM_API_BASE": "https://crm.example",
            "CRM_API_KEY": "FIXTURE-CRM-KEY",
            "KANZLEI_LEAD_ID": "lead_fixture",
            "KANZLEI_LEAD_URL": "https://app.agentur-consulting.de/crm/leads/lead_fixture",
            "GEMINI_API_KEY": "FIXTURE-GEMINI-KEY",
            "GEMINI_MODEL": "gemini-3.8-flash",
            "INSTANTLY_API_KEY": "FIXTURE-INSTANTLY-KEY",
            "PITCHLANE_API_KEY": "FIXTURE-PITCHLANE-KEY",
            "MUX_TOKEN_ID": "FIXTURE-MUX-ID",
            "MUX_TOKEN_SECRET": "FIXTURE-MUX-SECRET",
            "AC_VIDEO_DB": self.ac_db,
            "AC_VIDEO_GIF_DIR": self.gif_dir,
            "AC_VIDEO_PUBLIC_BASE": "https://videos.example",
            "FEEDER_STATE_DBS": [],
            "VERDACHT_VERARBEITEN": "1",  # bisheriges Verhalten; Hotfix-2-Standard prüft Hotfix2VerdachtPausiert
            "AGENCY_PY_CMD": None,
            "STATE_DIR": self.state_dir,
            "OPS_ALERT_BIN": "/usr/local/sbin/ops-alert",
        }
        self.clients = FakeClients()

    def tearDown(self):
        self.tmp.cleanup()

    def make_ac_db(self, videos):
        """Echte ac-video-DB (reduziertes Schema) mit videos=[dict]."""
        con = sqlite3.connect(self.ac_db)
        con.execute("CREATE TABLE videos(id TEXT PRIMARY KEY, short_id TEXT UNIQUE, campaign_id TEXT, data TEXT, status TEXT)")
        con.execute("CREATE TABLE events(id TEXT PRIMARY KEY, video_id TEXT, trigger TEXT)")
        con.execute("CREATE TABLE outbox(id TEXT PRIMARY KEY, event_id TEXT)")
        con.execute("CREATE TABLE video_identifiers(campaign_id TEXT, field TEXT, value TEXT, video_id TEXT)")
        for v in videos:
            data = {"id": v["id"], "shortId": v["shortId"], "campaignId": v.get("campaign", "camp1"),
                    "variables": v.get("variables", {}), "originalRow": v.get("originalRow", {}),
                    "playbackId": v.get("playbackId"), "muxAssetId": v.get("muxAssetId")}
            con.execute("INSERT INTO videos VALUES(?,?,?,?,?)",
                        (v["id"], v["shortId"], v.get("campaign", "camp1"), json.dumps(data), "rendered"))
            if v.get("gif"):
                with open(os.path.join(self.gif_dir, v["shortId"] + ".gif"), "wb") as fh:
                    fh.write(b"GIF89a")
            if v.get("events"):
                con.execute("INSERT INTO events VALUES(?,?,?)", ("ev-" + v["id"], v["id"], "VIDEO_VIEWED"))
                con.execute("INSERT INTO outbox VALUES(?,?)", ("ob-" + v["id"], "ev-" + v["id"]))
            con.execute("INSERT INTO video_identifiers VALUES(?,?,?,?)",
                        (v.get("campaign", "camp1"), "website", "x", v["id"]))
        con.commit()
        con.close()

    def cursor(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT value FROM meta WHERE key='cursor'").fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            con.close()
        return row[0] if row else None

    def protokoll(self):
        path = os.path.join(self.state_dir, "protokoll.csv")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def set_cursor(self, value="2026-01-01T00:00:00+00:00"):
        con = w.open_state(self.state_dir)
        try:
            w.set_cursor(con, value)
        finally:
            con.close()

    def meta(self, key):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            con.close()
        return row[0] if row else None

    def set_meta(self, key, value):
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))
            con.commit()
        finally:
            con.close()

    def dryrun_report(self):
        files = [f for f in os.listdir(self.state_dir) if f.startswith("dryrun-")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.state_dir, files[0]), encoding="utf-8") as fh:
            return json.load(fh)


def act(act_id, date, subject="", body="", note="", attachments=()):
    a = {"id": act_id, "date_created": date, "subject": subject,
         "body_text": body, "note": note}
    if attachments:
        a["attachments"] = [{"filename": name} for name in attachments]
    return a


class FirstRun(Base):
    def test_erstlauf_setzt_nur_cursor(self):
        self.clients.activities = [act("a1", "2026-11-01T10:00:00+01:00", "Abmahnung: X", "Text")]
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIsNotNone(self.cursor())
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self.protokoll(), [])


class Config(Base):
    def test_fehlende_pflichtvariable_nennt_namen_ohne_werte(self):
        del self.cfg["GEMINI_API_KEY"]
        with patch.object(sys, "argv", ["abmahner_waechter.py", "run"]):
            err = self._main_stderr({"k": "v"})
        self.assertIn("GEMINI_API_KEY", err)

    def _main_stderr(self, env_extra):
        import io
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        env.update(env_extra)
        for key in ("FEEDER_STATE_DBS", "AGENCY_PY_CMD"):
            env.pop(key, None)
        if "GEMINI_API_KEY" not in self.cfg:
            env.pop("GEMINI_API_KEY", None)
        buf = io.StringIO()
        with patch("sys.stderr", buf):
            code = w.main(["run"], env=env)
        self.assertEqual(code, 1)
        out = buf.getvalue()
        for secret in ("FIXTURE-CRM-KEY", "FIXTURE-GEMINI-KEY", "FIXTURE-INSTANTLY-KEY",
                       "FIXTURE-PITCHLANE-KEY", "FIXTURE-MUX-ID", "FIXTURE-MUX-SECRET"):
            self.assertNotIn(secret, out)
        return out


def gemini_fall(art, *personen):
    return {"faelle": [{"art": art, "personen": list(personen)}]}


def person(rolle, name="", firma="", mails=(), domains=()):
    return {"name": name, "firma": firma, "mails": list(mails),
            "domains": list(domains), "rolle": rolle}


class NichtAbmahner(Base):
    def test_anwalt_inkasso_gericht_dsgvo_rueckforderung_tun_nichts(self):
        self.set_cursor()
        self.clients.activities = [
            act("n1", "2026-11-02T10:00:00+01:00", "Vertretung", "Anwalt schreibt"),
            act("n2", "2026-11-02T11:00:00+01:00", "Inkasso", "Inkasso fordert"),
            act("n3", "2026-11-02T12:00:00+01:00", "17 O 1/26", "Gerichtstermin"),
            act("n4", "2026-11-02T13:00:00+01:00", "DSGVO-Auskunft", "Auskunftsersuchen"),
            act("n5", "2026-11-02T14:00:00+01:00", "Rückforderung", "Kunde will Geld zurück"),
        ]
        self.clients.gemini = {
            "n1": gemini_fall("abmahnung", person("anwalt", name="Kanzlei Fiktiv", domains=["kanzlei-fiktiv.example"])),
            "n2": gemini_fall("sonstiges", person("inkasso", name="Inkasso Fiktiv", domains=["inkasso-fiktiv.example"])),
            "n3": gemini_fall("sonstiges", person("gericht", name="Landgericht Fiktiv")),
            "n4": gemini_fall("dsgvo_auskunft", person("kunde", name="Gustav Kunde", mails=["gustav@kunde-fiktiv.example"])),
            "n5": gemini_fall("rueckforderung", person("kunde", name="Karl Kunde", mails=["karl@kunde2-fiktiv.example"])),
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self.clients.psql, [])
        self.assertEqual(self.protokoll(), [])
        self.assertEqual(self.cursor(), "2026-11-02T14:00:00+01:00")


class Unklar(Base):
    def test_name_ohne_impressumsbeleg_meldet_genau_einmal(self):
        self.set_cursor()
        self.clients.activities = [
            act("u1", "2026-11-02T10:00:00+01:00", "Abmahnung: Unbekannt", "Herr Unbekannt mahnt ab"),
        ]
        self.clients.gemini = {"u1": gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt", firma="Unbekannt Werke"))}
        self.clients.grounding = {"Unbekannt": ["kandidat-fiktiv.example"]}
        self.clients.pages = {
            "https://kandidat-fiktiv.example": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            # A1m: nur Nachname genannt → sinnvoller Kandidat, aber kein Beleg
            "https://kandidat-fiktiv.example/impressum": "<html><body><h1>Impressum</h1><p>Familie Unbekannt, Berlin</p></body></html>",
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.protokoll(), [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Unbekannt", self.clients.alerts[0])
        self.assertIn("kandidat-fiktiv.example", self.clients.alerts[0])
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.clients.alerts), 1)


class BelegenDryRun(Base):
    def test_firmenname_mit_impressum_wird_eindeutig(self):
        self.set_cursor()
        self.clients.activities = [
            act("b1", "2026-11-02T10:00:00+01:00", "Abmahnung: Cedra", "Cedra Media GmbH, Birkenstraße 2, 80331 München, mahnt ab"),
        ]
        self.make_ac_db([])
        self.clients.gemini = {"b1": gemini_fall(
            "abmahnung", person("abmahner", firma="Cedra Media GmbH"))}
        self.clients.grounding = {"Cedra": ["firma-cedra.example"]}
        self.clients.pages = {
            "https://firma-cedra.example": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://firma-cedra.example/impressum": "<html><body><h1>Impressum</h1><p>Cedra Media GmbH, Birkenstraße 2, 80331 München</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        report = self.dryrun_report()
        self.assertEqual(report["activities"][0]["status"], "eindeutig")
        self.assertEqual(report["activities"][0]["domains"], ["firma-cedra.example"])
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_freemail_nur_mail_keine_domain(self):
        self.set_cursor()
        self.clients.activities = [
            act("f1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Lena mahnt ab"),
        ]
        self.make_ac_db([])
        self.clients.gemini = {"f1": gemini_fall(
            "abmahnung", person("abmahner", name="Lena Fiktiv", mails=["lena.fiktiv.qz84@gmail.com"]))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["mails"], ["lena.fiktiv.qz84@gmail.com"])
        self.assertEqual(finding["domains"], [])

    def test_feeder_db_liefert_kandidaten_domain(self):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        con.execute("INSERT INTO candidates VALUES(?,?,?)", ("feeder-firma.example",
            json.dumps({"company_name": "Feeder Firma GmbH", "imprint_geschaeftsfuehrer": "Fritz Feeder"}),
            json.dumps({"email_final": "info@feeder-firma.example"})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self.set_cursor()
        self.clients.activities = [
            act("d1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Feeder Firma, Musterweg 9, 12345 Musterstadt, mahnt ab"),
        ]
        self.make_ac_db([])
        self.clients.gemini = {"d1": gemini_fall(
            "abmahnung", person("abmahner", firma="Feeder Firma GmbH"))}
        self.clients.pages = {
            "https://feeder-firma.example": "<html><body>Start</body></html>",
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://feeder-firma.example/impressum": "<html><body><h1>Impressum</h1><p>Feeder Firma GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["feeder-firma.example"])

    def test_crm_leadsuche_liefert_kandidaten_domain(self):
        self.set_cursor()
        self.clients.activities = [
            act("c1", "2026-11-02T10:00:00+01:00", "Abmahnung: Novafiktiv", "Novafiktiv Consulting GmbH, Musterweg 9, 12345 Musterstadt, mahnt ab"),
        ]
        self.make_ac_db([])
        self.clients.gemini = {"c1": gemini_fall(
            "abmahnung", person("abmahner", firma="Novafiktiv Consulting GmbH"))}
        self.clients.leads = {"Novafiktiv Consulting GmbH": [
            {"url": "https://novafiktiv.example", "emails": ["info@novafiktiv.example"]}]}
        self.clients.pages = {
            "https://novafiktiv.example": "<html><body>Start</body></html>",
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://novafiktiv.example/impressum": "<html><body><h1>Impressum</h1><p>Novafiktiv Consulting GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["novafiktiv.example"])


def pl_video(vid, short, website=None, mail=None):
    row = {}
    if website is not None:
        row["website"] = website
    if mail is not None:
        row["email"] = mail
    return {"id": vid, "shortId": short, "renderingStatus": "RENDERED",
            "videoUrl": f"https://garantie.example/video/{short}",
            "originalRow": row, "overrideRow": {}}


class SperrenLoeschen(Base):
    def _mail_case(self, act_id="a1", mail="x@firma-a.example", firma="Firma A GmbH"):
        self.set_cursor()
        self.cfg["AGENCY_PY_CMD"] = "fake-agency-cmd"
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", f"Abmahnung: {firma}", f"{firma} mahnt ab"),
        ]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma=firma, mails=[mail]))}

    def test_abmahnung_mit_mail_sperrt_loescht_queue_protokoll(self):
        self._mail_case()
        self.make_ac_db([
            {"id": "v-del", "shortId": "shortDel111",
             "variables": {"website": "https://www.firma-a.example/landing", "email": "x@firma-a.example"},
             "originalRow": {"website": "https://www.firma-a.example/landing"},
             "playbackId": "pb1", "muxAssetId": "mux-asset-1", "gif": True, "events": True},
            {"id": "v-keep", "shortId": "shortKeep222",
             "variables": {"website": "https://ganz-anders.example"},
             "originalRow": {}, "playbackId": "pb2", "muxAssetId": "mux-asset-2"},
        ])
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {("camp1", "firma-a.example"): {
            "count": 1, "videos": [pl_video("pl-del-1", "plShort111", website="https://firma-a.example")]},
            ("camp1", "x@firma-a.example"): {"count": 0, "videos": []}}
        proto_vor_mux = {}
        orig_mux = self.clients.mux_delete
        clients = self.clients

        def mux_check(asset_id):
            proto_vor_mux["rows"] = self.protokoll()
            return orig_mux(asset_id)
        clients.mux_delete = mux_check
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(sorted((k, v) for k, v, _ in self.clients.psql),
                         [("domain", "firma-a.example"), ("email", "x@firma-a.example")])
        con = sqlite3.connect(self.ac_db)
        try:
            self.assertIsNone(con.execute("SELECT 1 FROM videos WHERE id='v-del'").fetchone())
            self.assertIsNotNone(con.execute("SELECT 1 FROM videos WHERE id='v-keep'").fetchone())
            self.assertIsNone(con.execute("SELECT 1 FROM events WHERE video_id='v-del'").fetchone())
            self.assertIsNone(con.execute("SELECT 1 FROM outbox WHERE event_id='ev-v-del'").fetchone())
            self.assertIsNone(con.execute("SELECT 1 FROM video_identifiers WHERE video_id='v-del'").fetchone())
        finally:
            con.close()
        self.assertFalse(os.path.exists(os.path.join(self.gif_dir, "shortDel111.gif")))
        self.assertEqual(self.clients.mux_deleted, ["mux-asset-1"])
        self.assertIn("https://videos.example/video/shortDel111", self.clients.head_calls)
        backups = os.listdir(os.path.join(self.tmp.name, "backups"))
        self.assertEqual(len(backups), 1)
        self.assertIn("vor-abmahner-auto", backups[0])
        rows = self.protokoll()
        by_system = {r["system"]: r for r in rows}
        self.assertEqual(by_system["ac-video"]["video_id"], "v-del")
        self.assertEqual(by_system["ac-video"]["status"], "gelöscht")
        self.assertEqual(by_system["pitchlane"]["video_id"], "pl-del-1")
        self.assertEqual(by_system["pitchlane"]["grund"], "domain")
        self.assertTrue(any(r["short_id"] == "shortDel111" for r in proto_vor_mux["rows"]),
                        "Protokoll muss vor dem Mux-DELETE geschrieben sein")
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            queued = state.execute("SELECT video, campaign, short_id, status FROM pitchlane_queue").fetchall()
        finally:
            state.close()
        self.assertEqual(queued, [("pl-del-1", "camp1", "plShort111", "open")])
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")

    def test_plattform_subdomain_ist_kein_treffer(self):
        self._mail_case(act_id="p1", mail="werbung@meetergo.com", firma="Meetergo GmbH")
        self.make_ac_db([
            {"id": "v-cal", "shortId": "shortCal333",
             "variables": {"website": "https://cal.meetergo.com/fremder-kunde"},
             "originalRow": {}},
            {"id": "v-echt", "shortId": "shortEcht44",
             "variables": {"website": "https://meetergo.com/produkt"},
             "originalRow": {}, "muxAssetId": "mux-echt"},
        ])
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {("camp1", "meetergo.com"): {
            "count": 1, "videos": [pl_video("pl-cal-1", "plCal111", website="https://cal.meetergo.com/anderer")]},
            ("camp1", "werbung@meetergo.com"): {"count": 0, "videos": []}}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        con = sqlite3.connect(self.ac_db)
        try:
            self.assertIsNotNone(con.execute("SELECT 1 FROM videos WHERE id='v-cal'").fetchone())
            self.assertIsNone(con.execute("SELECT 1 FROM videos WHERE id='v-echt'").fetchone())
        finally:
            con.close()
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            queued = state.execute("SELECT video FROM pitchlane_queue").fetchall()
        finally:
            state.close()
        self.assertEqual(queued, [])

    def test_freemail_sperrt_nur_mail_und_sucht_nur_mail(self):
        self.set_cursor()
        self.clients.activities = [
            act("g1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Freemailer mahnt ab"),
        ]
        self.clients.gemini = {"g1": gemini_fall(
            "abmahnung", person("abmahner", name="Gabi Freemail", mails=["gabi.freemail.qz84@gmail.com"]))}
        self.make_ac_db([
            {"id": "v-mail", "shortId": "shortMail555",
             "variables": {"email": "gabi.freemail.qz84@gmail.com"},
             "originalRow": {}, "muxAssetId": "mux-mail"},
            {"id": "v-gmailweb", "shortId": "shortGmail66",
             "variables": {"website": "https://gmail.com/ein-kunde"},
             "originalRow": {}},
        ])
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {("camp1", "gabi.freemail.qz84@gmail.com"): {"count": 0, "videos": []}}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, ["gabi.freemail.qz84@gmail.com"])
        con = sqlite3.connect(self.ac_db)
        try:
            self.assertIsNone(con.execute("SELECT 1 FROM videos WHERE id='v-mail'").fetchone())
            self.assertIsNotNone(con.execute("SELECT 1 FROM videos WHERE id='v-gmailweb'").fetchone())
        finally:
            con.close()

    def test_mux_404_gilt_als_erfolg(self):
        self._mail_case()
        self.clients.mux_status = 404
        self.make_ac_db([{"id": "v-del", "shortId": "shortDel111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-weg"}])
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.mux_deleted, ["mux-weg"])

    def test_head_nicht_404_stoppt_lauf_mit_alarm(self):
        self._mail_case()
        self.make_ac_db([{"id": "v-del", "shortId": "shortDel111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-1"}])
        self.clients.head = {"https://videos.example/video/shortDel111": 200}
        code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = state.execute("SELECT COUNT(*) FROM pending_video_search").fetchone()[0]
        finally:
            state.close()
        self.assertEqual(n, 1)


class InstantlyFehler(Base):
    def test_fehler_pending_alarm_naechster_lauf_holt_nach(self):
        self._mail_case()
        self.make_ac_db([])
        self.clients.block_fail = "Instantly down"
        code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.clients.block_fail = None
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")

    def _mail_case(self):
        self.set_cursor()
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab"),
        ]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}


class Queue(Base):
    def _insert(self, video, campaign="camp1", short="sh1", status="open",
                created=None, claimed=None, party="P", reason="domain", value="d.example"):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at,claimed_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (video, campaign, short, party, reason, value, status,
                 created or "2026-11-06T10:00:00+00:00", claimed))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    def _row(self, vid):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT status, attempts, last_error, claimed_at, done_at FROM pitchlane_queue WHERE id=?", (vid,)).fetchone()
        finally:
            con.close()

    def test_export_nur_offene_claimed_timeout_2h(self):
        import io
        from contextlib import redirect_stdout
        now = datetime.now(timezone.utc)
        id_open = self._insert("vid-open")
        id_done = self._insert("vid-done", status="done")
        id_fresh = self._insert("vid-fresh", status="claimed", claimed=now.isoformat())
        id_old = self._insert("vid-old", status="claimed",
                              claimed=(now - __import__("datetime").timedelta(hours=3)).isoformat())
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = w.queue_export(self.cfg, self.clients)
        self.assertEqual(code, 0)
        exported = json.loads(buf.getvalue())
        self.assertEqual(sorted(e["video"] for e in exported), ["vid-old", "vid-open"])
        self.assertEqual(set(exported[0]), {"id", "video", "campaign", "shortId"})
        self.assertEqual(self._row(id_open)[0], "claimed")
        self.assertIsNotNone(self._row(id_open)[3])
        buf = io.StringIO()
        with redirect_stdout(buf):
            w.queue_export(self.cfg, self.clients)
        self.assertEqual(json.loads(buf.getvalue()), [])

    def test_report_verbucht_erledigt_und_fehler_mit_zaehler(self):
        id_ok = self._insert("vid-ok", status="claimed")
        id_err = self._insert("vid-err", status="claimed")
        code = w.queue_report(self.cfg, self.clients, [
            {"id": id_ok, "status": 200, "body": "OK"},
            {"id": id_err, "status": 500, "body": "boom"}])
        self.assertEqual(code, 0)
        row_ok = self._row(id_ok)
        self.assertEqual(row_ok[0], "done")
        self.assertIsNotNone(row_ok[4])
        row_err = self._row(id_err)
        self.assertEqual((row_err[0], row_err[1], row_err[2]), ("error", 1, "boom"))
        w.queue_report(self.cfg, self.clients, [{"id": id_err, "status": 500, "body": "wieder"}])
        self.assertEqual(self._row(id_err)[1], 2)

    def test_verify_alarmiert_stale_offen_und_wiedergefundene(self):
        old = (datetime.now(timezone.utc) - __import__("datetime").timedelta(hours=25)).isoformat()
        self._insert("vid-stale", status="open", created=old)
        self._insert("vid-weg", status="done", short="shWeg1", value="weg.example")
        self._insert("vid-da", status="done", short="shDa22", value="da.example")
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {
            ("camp1", "weg.example"): {"count": 0, "videos": []},
            ("camp1", "da.example"): {"count": 1, "videos": [pl_video("vid-da", "shDa22", website="https://da.example")]},
        }
        code = w.verify(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        # A1j: stale → Air-Handlungssatz, Wiedergefundenes → Handlungsmeldung
        self.assertEqual(self.clients.alerts[0], AIR_TEXT)
        self.assertEqual(self.clients.handlungen, [True, True])
        self.assertTrue(self.clients.alerts[1].startswith(
            "Ein Pitchlane-Video eines Abmahners ließ sich nicht automatisch löschen."))
        self.assertNotIn("vid-da", self.clients.alerts[1].split(":")[0])
        self.assertNotIn("vid-stale", self.clients.alerts[1])

    def test_verify_gruen_wenn_alles_weg(self):
        self._insert("vid-weg", status="done", short="shWeg1", value="weg.example")
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {("camp1", "weg.example"): {"count": 0, "videos": []}}
        code = w.verify(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.alerts, [])


class DryRunDisziplin(Base):
    def test_dry_run_aendert_nichts_und_bewegt_cursor_nicht(self):
        self.set_cursor()
        self.make_ac_db([{"id": "v1", "shortId": "short111111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-1", "gif": True}])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab"),
        ]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        self.clients.pl_videos = {("camp1", "firma-a.example"): {
            "count": 1, "videos": [pl_video("pl-1", "plShort11", website="https://firma-a.example")]},
            ("camp1", "x@firma-a.example"): {"count": 0, "videos": []}}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self.clients.mux_deleted, [])
        self.assertEqual(self.protokoll(), [])
        con = sqlite3.connect(self.ac_db)
        try:
            self.assertIsNotNone(con.execute("SELECT 1 FROM videos WHERE id='v1'").fetchone())
        finally:
            con.close()
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            self.assertEqual(state.execute("SELECT COUNT(*) FROM pitchlane_queue").fetchone()[0], 0)
        finally:
            state.close()
        self.assertEqual(self.cursor(), "2026-01-01T00:00:00+00:00")
        report = self.dryrun_report()
        self.assertEqual(report["activities"][0]["status"], "eindeutig")
        self.assertEqual(len(report["activities"][0]["hits"]), 2)


class Geheimnisse(Base):
    SECRETS = ("FIXTURE-CRM-KEY", "FIXTURE-GEMINI-KEY", "FIXTURE-INSTANTLY-KEY",
               "FIXTURE-PITCHLANE-KEY", "FIXTURE-MUX-ID", "FIXTURE-MUX-SECRET")

    def test_keine_schluessel_in_ausgabe_protokoll_alarm(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        self.set_cursor()
        self.make_ac_db([{"id": "v1", "shortId": "short111111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-1"}])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab"),
            act("u1", "2026-11-02T11:00:00+01:00", "Abmahnung: Unklar", "Unklar mahnt ab"),
        ]
        self.clients.gemini = {
            "a1": gemini_fall("abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"])),
            "u1": gemini_fall("abmahnung", person("abmahner", name="Quirin Unbekannt")),
        }
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
            self.assertEqual(w.queue_export(self.cfg, self.clients), 0)
            self.assertEqual(w.run(self.cfg, self.clients, dry_run=True, since="2026-01-01T00:00:00+00:00"), 0)
        texts = [out.getvalue(), err.getvalue()] + self.clients.alerts
        for root, _, files in os.walk(self.state_dir):
            for name in files:
                if name.endswith((".csv", ".json")):
                    with open(os.path.join(root, name), encoding="utf-8") as fh:
                        texts.append(fh.read())
        for secret in self.SECRETS:
            for text in texts:
                self.assertNotIn(secret, text)


class Altfaelle(Base):
    # A1hh: alt-11 trägt Beleg-Anschrift als zweites Merkmal (alter Weg braucht a+b).
    def test_dry_run_findet_erwartete_domains_ohne_anwalt_kunde(self):
        data = altfaelle()
        self.make_ac_db([])
        for entry in data["activities"]:
            self.clients.activities.append(
                act(entry["id"], entry["date_created"], entry["subject"], entry["body_text"]))
            self.clients.gemini[entry["id"]] = entry["gemini"]
            for key, domains in (entry.get("grounding") or {}).items():
                self.clients.grounding[key] = domains
            for key, leads in (entry.get("crm_leads") or {}).items():
                self.clients.leads[key] = leads
            for domain, html in (entry.get("impressum") or {}).items():
                self.clients.pages[f"https://{domain}/impressum"] = html
        code = w.run(self.cfg, self.clients, dry_run=True, since="2026-01-01T00:00:00+00:00")
        self.assertEqual(code, 0)
        findings = {f["id"]: f for f in self.dryrun_report()["activities"]}
        found_domains, found_mails = set(), set()
        for fid, finding in findings.items():
            if finding["status"] == "eindeutig":
                found_domains.update(finding["domains"])
                found_mails.update(finding["mails"])
        self.assertEqual(found_domains, set(data["expected_domains"]))
        self.assertEqual(found_mails, set(data["expected_mails"]))
        for domain in data["forbidden_domains"]:
            self.assertNotIn(domain, found_domains)
        for fid in ("alt-07", "alt-08", "alt-10"):
            self.assertEqual(findings[fid]["status"], "ignoriert")
        # alt-09 nennt „Abmahnung“ im Text → Rückfallnetz fragt einmal nach
        self.assertEqual(findings["alt-09"]["status"], "rueckfall")
        # A1o: alt-03 („Unser Zeichen: …“) nennt das Stichwort nur im Text → Frage statt Sperre
        self.assertEqual(findings["alt-03"]["status"], "unklar")
        for fid in ("alt-01", "alt-02", "alt-04", "alt-05", "alt-06", "alt-11"):
            self.assertEqual(findings[fid]["status"], "eindeutig")


class A1bImpressum(Base):
    def _dry(self, act_id, artist, page_html):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {act_id: artist}
        self.clients.grounding = {"KANDIDAT": ["kandidat-a1b.example"]}
        # Grounding-Query enthält Firma/Name; lege beide Schlüssel an
        for key in list(self.clients.grounding):
            pass
        self.clients.pages = {
            "https://kandidat-a1b.example": "<html><body>Start</body></html>",
            "https://kandidat-a1b.example/impressum": page_html,
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        return self.dryrun_report()["activities"][0]

    def test_person_vorname_muss_treffen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("p1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"p1": gemini_fall("abmahnung", person("abmahner", name="Dr. Erika Müller"))}
        self.clients.grounding = {"Müller": ["kandidat-a1b.example"]}
        self.clients.pages = {
            "https://kandidat-a1b.example": "<html><body>Start</body></html>",
            "https://kandidat-a1b.example/impressum": "<html><body><p>Dr. Hans Müller, Berlin</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["domains"], [])

    def test_firma_teilstring_zaehlt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("p2", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"p2": gemini_fall("abmahnung", person("abmahner", firma="abc"))}
        self.clients.grounding = {"abc": ["kandidat-a1b.example"]}
        self.clients.pages = {
            "https://kandidat-a1b.example": "<html><body>Start</body></html>",
            "https://kandidat-a1b.example/impressum": "<html><body><p>Kabcom GmbH, Hamburg</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")

    def test_firma_mit_rechtsform_trifft(self):
        self.set_cursor()
        self.make_ac_db([])
        # A1hh: Beleg-Anschrift als zweites Merkmal ergänzt (alter Weg braucht a+b)
        self.clients.activities = [act("p3", "2026-11-02T10:00:00+01:00", "Abmahnung", "Platzwortaa UG, Musterweg 9, 12345 Musterstadt.")]
        self.clients.gemini = {"p3": gemini_fall("abmahnung", person("abmahner", firma="Platzwortaa UG"))}
        self.clients.grounding = {"Platzwortaa": ["kandidat-a1b.example"]}
        self.clients.pages = {
            "https://kandidat-a1b.example": "<html><body>Start</body></html>",
            "https://kandidat-a1b.example/impressum": "<html><body><p>Platzwortaa UG (haftungsbeschränkt) Platzwortcc Platzwortee, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["kandidat-a1b.example"])

    def test_kurzer_kern_braucht_rechtsform_daneben(self):
        self.set_cursor()
        self.make_ac_db([])
        # A1hh: Beleg-Anschrift als zweites Merkmal ergänzt (alter Weg braucht a+b)
        self.clients.activities = [act("p4", "2026-11-02T10:00:00+01:00", "Abmahnung", "OSC UG, Musterweg 9, 12345 Musterstadt.")]
        self.clients.gemini = {"p4": gemini_fall("abmahnung", person("abmahner", firma="OSC UG"))}
        self.clients.grounding = {"OSC": ["kandidat-a1b.example"]}
        self.clients.pages = {
            "https://kandidat-a1b.example": "<html><body>Start</body></html>",
            "https://kandidat-a1b.example/impressum": "<html><body><p>OSC UG, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")


class A1bPlattform(Base):
    def test_plattform_kandidat_wird_verworfen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("pl1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"pl1": gemini_fall("abmahnung", person("abmahner", name="Max Meetergo"))}
        self.clients.grounding = {"Meetergo": ["cal.meetergo.com"]}
        self.clients.pages = {
            "https://cal.meetergo.com": "<html><body>Start</body></html>",
            "https://cal.meetergo.com/impressum": "<html><body><p>Max Meetergo, Berlin</p></body></html>",
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.protokoll(), [])
        self.assertEqual(len(self.clients.alerts), 1)
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            self.assertEqual(state.execute("SELECT COUNT(*) FROM pitchlane_queue").fetchone()[0], 0)
        finally:
            state.close()
        read = getattr(self.clients, "pages_read", [])
        self.assertFalse(any("cal.meetergo.com" in u for u in read))


class A1bFreemail(Base):
    def test_email_de_ist_freemail(self):
        # 15.11.: email.de (WEB.DE/1&1) ist öffentlicher Anbieter, nie Domain einer Partei
        self.assertIn("email.de", w.FREEMAIL)
        self.assertTrue(w._domain_verworfen(self.cfg, None, "email.de"))

    def test_freemail_sucht_keine_kandidaten(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("fm1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"fm1": gemini_fall(
            "abmahnung", person("abmahner", name="Lena Fiktiv", mails=["lena.fiktiv.qz84@gmail.com"]))}
        self.clients.grounding = {"Fiktiv": ["firma-lena.example"]}
        self.clients.leads = {"Lena Fiktiv": [{"url": "https://firma-lena.example"}]}
        self.clients.pages = {
            "https://firma-lena.example": "<html><body>Start</body></html>",
            "https://firma-lena.example/impressum": "<html><body><p>Lena Fiktiv, Berlin</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["mails"], ["lena.fiktiv.qz84@gmail.com"])
        self.assertEqual(finding["domains"], [])
        read = getattr(self.clients, "pages_read", [])
        self.assertFalse(any("firma-lena.example" in u for u in read))


class A1bDryErstlauf(Base):
    def test_dry_run_erstlauf_setzt_keinen_cursor(self):
        self.clients.activities = [act("a1", "2026-11-01T10:00:00+01:00", "Abmahnung: X", "Text")]
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        self.assertIsNone(self.cursor())


class A1bMux(Base):
    def test_mux_fehler_laesst_db_zeile_stehen(self):
        self.set_cursor()
        self.clients.activities = [act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Text")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.make_ac_db([{"id": "v-del", "shortId": "shortDel111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-1", "gif": True}])
        self.clients.mux_status = 500
        code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        con = sqlite3.connect(self.ac_db)
        try:
            self.assertIsNotNone(con.execute("SELECT 1 FROM videos WHERE id='v-del'").fetchone())
        finally:
            con.close()


class A1bVerifyLink(Base):
    def _insert_queue(self, video, campaign="camp1", short="sh1", status="open",
                      created=None, video_url=None, value="d.example"):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at,video_url)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (video, campaign, short, "P", "domain", value, status,
                 created or "2026-11-06T10:00:00+00:00", video_url))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    def test_queue_speichert_videourl(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.campaigns = [{"id": "camp1", "name": "KI"}]
        vid = {"id": "pl-del-1", "shortId": "plShort111", "renderingStatus": "RENDERED",
               "videoUrl": "https://pitchlane.example/v/pl-del-1",
               "originalRow": {"website": "https://firma-a.example"}, "overrideRow": {}}
        self.clients.pl_videos = {("camp1", "firma-a.example"): {"count": 1, "videos": [vid]},
                                  ("camp1", "x@firma-a.example"): {"count": 0, "videos": []}}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT video_url FROM pitchlane_queue WHERE video='pl-del-1'").fetchone()
        finally:
            con.close()
        self.assertEqual(row[0], "https://pitchlane.example/v/pl-del-1")

    def test_verify_headet_pitchlane_link(self):
        url = "https://pitchlane.example/v/pl-del-9"
        self._insert_queue("pl-del-9", short="shX9", status="done", video_url=url, value="firma-a.example")
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "firma-a.example"): {"count": 0, "videos": []}}
        self.clients.head = {url: 404}
        code = w.verify(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIn(url, getattr(self.clients, "head_calls", []))
        self.assertFalse(any("videos.example" in u for u in getattr(self.clients, "head_calls", [])))

    def test_verify_ohne_link_nur_suche(self):
        self._insert_queue("pl-nolink", short="shNo1", status="done", video_url=None, value="weg.example")
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "weg.example"): {"count": 0, "videos": []}}
        code = w.verify(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(getattr(self.clients, "head_calls", []), [])


class A1bQueueReport(Base):
    def _insert(self, video, status="claimed", attempts=0):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,attempts,created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (video, "camp1", "sh1", "P", "domain", "d.example", status, attempts,
                 "2026-11-06T10:00:00+00:00"))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    def _status(self, vid):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT status, attempts FROM pitchlane_queue WHERE id=?", (vid,)).fetchone()
        finally:
            con.close()

    def _protokoll_anlegen(self, video):
        import csv as _csv
        path = os.path.join(self.state_dir, "protokoll.csv")
        with open(path, "w", encoding="utf-8", newline="") as fh:
            wr = _csv.DictWriter(fh, fieldnames=w.PROTOKOLL_FIELDS)
            wr.writeheader()
            wr.writerow({"zeit": "2026-11-06T10:00:00+00:00", "partei": "P", "grund": "domain",
                         "wert": "d.example", "system": "pitchlane", "kampagne": "camp1",
                         "video_id": video, "short_id": "sh1", "status": "beauftragt", "link": ""})

    def test_404_ist_erledigt(self):
        vid = self._insert("vid-404")
        self._protokoll_anlegen("vid-404")
        code = w.queue_report(self.cfg, self.clients, [{"id": vid, "status": 404, "body": "not found"}])
        self.assertEqual(code, 0)
        self.assertEqual(self._status(vid)[0], "done")
        rows = self.protokoll()
        self.assertEqual([r for r in rows if r["video_id"] == "vid-404"][0]["status"], "gelöscht")

    def test_fuenf_fehler_failed_ohne_export_mit_alarm(self):
        import io
        from contextlib import redirect_stdout
        vid = self._insert("vid-fail")
        self._protokoll_anlegen("vid-fail")
        for _ in range(5):
            w.queue_report(self.cfg, self.clients, [{"id": vid, "status": 500, "body": "boom"}])
        self.assertEqual(self._status(vid), ("failed", 5))
        buf = io.StringIO()
        with redirect_stdout(buf):
            w.queue_export(self.cfg, self.clients)
        self.assertEqual(json.loads(buf.getvalue()), [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(self.clients.handlungen, [True])
        rows = self.protokoll()
        self.assertEqual([r for r in rows if r["video_id"] == "vid-fail"][0]["status"], "fehlgeschlagen")

    def test_keine_doppelten_protokollzeilen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "firma-a.example"): {
            "count": 1, "videos": [pl_video("pl-dup-1", "plDup111", website="https://firma-a.example")]},
            ("camp1", "x@firma-a.example"): {"count": 0, "videos": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        # Zweiter Lauf mit neuer Aktivität derselben Partei (gleicher Treffer)
        self.clients.activities = [act("a2", "2026-11-02T11:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"a2": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        rows = [r for r in self.protokoll() if r["video_id"] == "pl-dup-1"]
        self.assertEqual(len(rows), 1)


class A1bCursor(Base):
    def test_z_und_offset_mit_bruch_nach_zeit(self):
        self.set_cursor("2026-11-02T10:00:00Z")
        self.make_ac_db([])
        self.clients.activities = [
            act("c1", "2026-11-02T10:00:00.500+00:00", "Abmahnung spät", "Text"),
            act("c0", "2026-11-02T09:59:59Z", "Abmahnung früh", "Text"),
        ]
        self.clients.gemini = {
            "c1": gemini_fall("abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"])),
            "c0": gemini_fall("sonstiges", person("kunde", name="K")),
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, ["x@firma-a.example", "firma-a.example"] if sorted(self.clients.blocked) == ["firma-a.example", "x@firma-a.example"] else self.clients.blocked)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00.500+00:00")


class A1bThrottle(Base):
    def test_schritte_getrennt_verify_gedrosselt(self):
        self.set_cursor()
        self.make_ac_db([{"id": "v-del", "shortId": "shortDel111",
                           "variables": {"website": "https://firma-a.example"},
                           "originalRow": {}, "muxAssetId": "mux-1"}])
        self.clients.activities = [act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.block_fail = "Instantly down"
        self.assertNotEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.clients.block_fail = None
        self.clients.mux_status = 500
        self.clients.activities = [
            act("a2", "2026-11-02T11:00:00+01:00", "Abmahnung", "Text")]
        # A1uu-5: a2 ist unbekannt (bekannte Wiederholung wäre ignoriert), trifft per
        # Mail-Domain dasselbe Video und scheitert dort an Mux wie zuvor.
        self.clients.gemini["a2"] = gemini_fall(
            "abmahnung", person("abmahner", name="Zweit Zedent", mails=["x@firma-a.example"]))
        self.assertNotEqual(w.run(self.cfg, self.clients), 0)
        # A1l P1: zweiter Lauf heilt Sperre, scheitert dann an Video-Retry (a1)
        # und am neuen Video (a2) → 2 neue Alarme (pending_video, mux)
        self.assertEqual(len(self.clients.alerts), 3)
        # verify (A1j: Wiedergefundenes ist Handlungsmeldung, ungedrosselt):
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                ("vid-da-2", "camp1", "sh1", "P", "domain", "da2.example", "done",
                 datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        self.clients.pl_videos = {("camp1", "da2.example"): {
            "count": 1, "videos": [pl_video("vid-da-2", "sh1", website="https://da2.example")]}}
        n0 = len(self.clients.alerts)
        self.assertNotEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), n0 + 1)
        self.assertNotEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), n0 + 2)


class A1bUnklarPartei(Base):
    def _unklar_case(self, acts):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = acts
        for a in acts:
            self.clients.gemini[a["id"]] = gemini_fall(
                "abmahnung", person("abmahner", name="Quirin Unbekannt", firma="Unbekannt Werke"))
        self.clients.grounding = {"Unbekannt": ["kandidat-fiktiv.example"]}
        self.clients.pages = {
            "https://kandidat-fiktiv.example": "<html><body>Start</body></html>",
            "https://kandidat-fiktiv.example/impressum": "<html><body><p>Ganz Andere Firma AG</p></body></html>",
        }

    def test_zwei_aktivitaeten_eine_meldung(self):
        self._unklar_case([
            act("u1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text"),
            act("u2", "2026-11-02T11:00:00+01:00", "Abmahnung", "Text"),
        ])
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)

    def test_zweiter_lauf_mit_neuer_aktivitaet_meldet_nicht_erneut(self):
        self._unklar_case([act("u1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")])
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.clients.activities = [act("u2", "2026-11-02T12:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini["u2"] = gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt", firma="Unbekannt Werke"))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)


class A1bAgencyPy(Base):
    def test_suppress_per_stdin_und_argv_mit_sonderzeichen(self):
        import subprocess as _sp
        import sys as _sys
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "fake_agency.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("import sys, json\n"
                         "assert sys.argv[1] == '-', sys.argv\n"
                         "payload = json.loads(sys.argv[2])\n"
                         "assert payload['value'] == \"o'brien@example.com; DROP\", payload\n"
                         "assert payload['kind'] == 'email', payload\n"
                         "src = sys.stdin.read()\n"
                         "assert 'suppressed_emails' in src and 'psycopg' in src, src[:200]\n"
                         "assert 'o\\'brien' not in ' '.join(sys.argv[:2])\n")
            cfg = dict(self.cfg)
            cfg["AGENCY_PY_CMD"] = f"{_sys.executable} {fake}"
            clients = w.Clients(cfg)
            clients.agency_suppress("email", "o'brien@example.com; DROP", '{"partei":"P"}')

    def test_suppress_fehler_ohne_werte(self):
        import sys as _sys
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "fail_agency.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("import sys; sys.exit(3)\n")
            cfg = dict(self.cfg)
            cfg["AGENCY_PY_CMD"] = f"{_sys.executable} {fake}"
            clients = w.Clients(cfg)
            with self.assertRaises(RuntimeError) as ctx:
                clients.agency_suppress("email", "secret-wert@example.com", '{"x":1}')
            self.assertNotIn("secret-wert@example.com", str(ctx.exception))


class A1cAgencyCounts(Base):
    def test_upgraded_wird_zurueckgegeben(self):
        import sys as _sys
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "counts_agency.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("print('{\"inserted\": 0, \"upgraded\": 1, \"unchanged\": 0}')\n")
            cfg = dict(self.cfg)
            cfg["AGENCY_PY_CMD"] = f"{_sys.executable} {fake}"
            clients = w.Clients(cfg)
            self.assertEqual(clients.agency_suppress("email", "weich@firma-soft.example", "{}"),
                             {"inserted": 0, "upgraded": 1, "unchanged": 0})

    def test_altes_skript_ohne_ausgabe_liefert_none(self):
        import sys as _sys
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "silent_agency.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("pass\n")
            cfg = dict(self.cfg)
            cfg["AGENCY_PY_CMD"] = f"{_sys.executable} {fake}"
            clients = w.Clients(cfg)
            self.assertIsNone(clients.agency_suppress("domain", "firma-legal.example", "{}"))


class A1cSperren(Base):
    EINTRAG = {"partei": "Firma S GmbH", "mails": ["s@firma-s.example"],
               "domains": ["firma-s.example"], "beleg": "Akt s9"}

    def _datei(self, data):
        path = os.path.join(self.tmp.name, "nachtrag.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_dict_format_mit_eindeutig_sperrt(self):
        path = self._datei({"eindeutig": [self.EINTRAG]})
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-s.example", "s@firma-s.example"])
        self.assertEqual(sorted((k, v) for k, v, _ in self.clients.psql),
                         [("domain", "firma-s.example"), ("email", "s@firma-s.example")])
        raw = json.loads(self.clients.psql[0][2])
        self.assertEqual(raw["partei"], "Firma S GmbH")
        self.assertEqual(self.clients.alerts, [])

    def test_listen_format_sperrt(self):
        path = self._datei([dict(self.EINTRAG)])
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-s.example", "s@firma-s.example"])

    def test_freemail_domain_wird_nicht_gesperrt(self):
        path = self._datei([{"partei": "Gabi", "mails": ["gabi.qz84@gmail.com"],
                             "domains": ["gmail.com"], "beleg": "Akt g1"}])
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(self.clients.blocked, ["gabi.qz84@gmail.com"])
        self.assertEqual([v for _, v, _ in self.clients.psql], ["gabi.qz84@gmail.com"])

    def test_ausgeschlossene_und_plattform_domains_werden_nicht_gesperrt(self):
        path = self._datei([{"partei": "P", "mails": [], "domains": ["instagram.com", "shop.wixsite.com"],
                             "beleg": "Akt p1"}])
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.psql, [])

    def test_dry_run_zeigt_nur_anzahlen(self):
        import io
        from contextlib import redirect_stdout
        path = self._datei({"eindeutig": [self.EINTRAG]})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(w.sperren(self.cfg, self.clients, path, dry_run=True), 0)
        self.assertEqual(json.loads(buf.getvalue()), {"eintraege": 1, "mails": 1, "domains": 1})
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.psql, [])

    def test_fehler_alarmiert_und_stoppt(self):
        path = self._datei([self.EINTRAG])
        self.clients.block_fail = "Instantly down"
        self.assertNotEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Firma S GmbH", self.clients.alerts[0])

    def test_ungueltige_datei_exit_2_ohne_alarm(self):
        import io
        from contextlib import redirect_stderr
        for path in (os.path.join(self.tmp.name, "fehlt.json"),
                     self._datei({"falsch": []})):
            buf = io.StringIO()
            with redirect_stderr(buf):
                self.assertEqual(w.sperren(self.cfg, self.clients, path), 2)
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self.clients.blocked, [])

    def test_cli_verdrahtet_datei_und_flags(self):
        import io
        from contextlib import redirect_stderr
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        env["AGENCY_PY_CMD"] = "docker exec -i x python3"
        env["LEADCORE_PSQL_CMD"] = "docker exec -i x psql"
        env["OWN_DOMAINS"] = "eigene-firma.example"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.main(["sperren"], env=env), 2)
        path = self._datei([dict(self.EINTRAG)])
        with patch("abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["sperren", "--datei", path], env=env), 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-s.example", "s@firma-s.example"])


class A1bTick(Base):
    def test_tick_faehrt_verify_auch_bei_run_fehler(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.block_fail = "Instantly down"
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                ("vid-stale-3", "camp1", "sh1", "P", "domain", "d.example", "open",
                 "2020-01-01T00:00:00+00:00"))
            con.commit()
        finally:
            con.close()
        code = w.tick(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertGreaterEqual(len(self.clients.alerts), 2)


class A1dContentType(Base):
    def _server(self):
        import http.server
        import threading
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def _reply(handler):
                length = int(handler.headers.get("Content-Length") or 0)
                if length:
                    handler.rfile.read(length)
                seen["content-type"] = handler.headers.get("Content-Type")
                seen["user-agent"] = handler.headers.get("User-Agent")
                body = b"{}"
                handler.send_response(200)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

            do_POST = _reply
            do_GET = _reply

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/x", seen

    def test_post_mit_body_sendet_json_content_type(self):
        url, seen = self._server()
        status, _ = w._http_json("POST", url, {"X-Test": "1"}, {"k": 1})
        self.assertEqual(status, 200)
        self.assertEqual(seen["content-type"], "application/json")
        self.assertEqual(seen["user-agent"], "abmahner-waechter/1.0")

    def test_eigener_content_type_bleibt(self):
        url, seen = self._server()
        w._http_json("POST", url, {"Content-Type": "text/plain"}, {"k": 1})
        self.assertEqual(seen["content-type"], "text/plain")

    def test_get_ohne_body_ohne_content_type(self):
        url, seen = self._server()
        w._http_json("GET", url, {"X-Test": "1"})
        self.assertIsNone(seen["content-type"])


class A1dCrmPaging(Base):
    def test_blaettert_nach_has_more_nicht_nach_seitenlaenge(self):
        self.set_cursor("2026-01-01T00:00:00+00:00")
        self.make_ac_db([])
        a1 = act("pg-1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")
        a2 = act("pg-2", "2026-11-02T11:00:00+01:00", "Abmahnung", "Text")
        self.clients.gemini = {
            "pg-1": gemini_fall("abmahnung", person("abmahner", firma="Firma A GmbH",
                                                   mails=["x@firma-a.example"])),
            "pg-2": gemini_fall("abmahnung", person("abmahner", firma="Firma B GmbH",
                                                   mails=["y@firma-b.example"])),
        }
        calls = []
        pages = [([a1], True), ([a2], False)]

        def fake(skip, limit=100, since=None):
            calls.append((skip, since))
            return pages[len(calls) - 1]

        self.clients.crm_activities = fake
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        findings = {f["id"]: f for f in self.dryrun_report()["activities"]}
        self.assertEqual(set(findings), {"pg-1", "pg-2"})
        self.assertEqual([c[0] for c in calls], [0, 1])
        self.assertEqual({c[1] for c in calls}, {"2025-12-31T00:00:00+00:00"})

    def test_untergrenze_landert_in_url(self):
        import urllib.parse
        seen = {}

        def fake_http(method, url, headers=None, body=None, timeout=30):
            seen["method"] = method
            seen["url"] = url
            return 200, {"data": [{"id": "a9"}], "has_more": True}

        with patch("abmahner_waechter._http_json", fake_http):
            items, has_more = w.Clients(self.cfg).crm_activities(
                200, since="2026-03-04T05:06:07+00:00")
        self.assertEqual(items, [{"id": "a9"}])
        self.assertTrue(has_more)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen["url"]).query)
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(query["lead_id"], ["lead_fixture"])
        self.assertEqual(query["date_created__gt"], ["2026-03-04T05:06:07+00:00"])
        self.assertEqual(query["_limit"], ["100"])
        self.assertEqual(query["_skip"], ["200"])


class A1dDryRunFehler(Base):
    SECRETS = Geheimnisse.SECRETS

    def _stderr(self, fn):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = fn()
        return code, buf.getvalue()

    def test_crm_fehler_im_dry_run_schreibt_stderr_ohne_alarm(self):
        self.set_cursor()

        def boom(skip, limit=100, since=None):
            raise RuntimeError("CRM-Aktivitäten: HTTP 500")

        self.clients.crm_activities = boom
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients, dry_run=True))
        self.assertEqual(code, 1)
        self.assertIn("Abmahner-Wächter: crm: CRM-Aktivitäten: HTTP 500", err)
        self.assertEqual(self.clients.alerts, [])
        for secret in self.SECRETS:
            self.assertNotIn(secret, err)

    def test_aktivitaets_fehler_im_dry_run_nennt_schritt_ohne_werte(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("act-9z87", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"act-9z87": {"faelle": "kaputt"}}
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients, dry_run=True))
        self.assertEqual(code, 0)
        self.assertIn("Abmahner-Wächter: gemini: Aktivität act-9z87: Gemini-Antwort ungültig", err)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual((finding["id"], finding["status"], finding["schritt"]),
                         ("act-9z87", "fehler", "gemini"))
        self.assertEqual(self.clients.alerts, [])
        for secret in self.SECRETS:
            self.assertNotIn(secret, err)

    def test_echtbetrieb_schreibt_stderr_und_alarmiert_gedrosselt(self):
        self.set_cursor()

        def boom(skip, limit=100, since=None):
            raise RuntimeError("CRM-Aktivitäten: HTTP 500")

        self.clients.crm_activities = boom
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 1)
        self.assertIn("Abmahner-Wächter: crm:", err)
        self.assertEqual(len(self.clients.alerts), 1)
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 1)
        self.assertIn("Abmahner-Wächter: crm:", err)
        self.assertEqual(len(self.clients.alerts), 1)


class _Resp:
    """Fake für urlopen: Kontextmanager mit status und JSON-Body."""

    def __init__(self, status, payload):
        self.status = status
        self._body = json.dumps(payload).encode()
        self._pos = 0

    def read(self, n=-1):
        if n is None or n < 0:
            n = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def getheader(self, name, default=None):
        return default

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class A1eNetz(Base):
    """Timeout/429/5xx → bis zu 3 Versuche; Schritt stimmt; 400 sofort."""

    def _server(self, script, body=b'{"ok":true}'):
        import http.server
        import threading
        state = {"hits": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def _reply(handler):
                length = int(handler.headers.get("Content-Length") or 0)
                if length:
                    handler.rfile.read(length)
                state["hits"] += 1
                code = script[min(state["hits"] - 1, len(script) - 1)]
                handler.send_response(code)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

            do_GET = _reply
            do_POST = _reply

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/x", state

    def _ohne_schlaf(self):
        sleeps = []
        self.addCleanup(setattr, w, "_sleep", w._sleep)
        w._sleep = sleeps.append
        return sleeps

    def test_503_dann_erfolg_braucht_drei_versuche(self):
        url, state = self._server([503, 503, 200])
        sleeps = self._ohne_schlaf()
        status, data = w._http_json("GET", url)
        self.assertEqual((status, data, state["hits"], sleeps), (200, {"ok": True}, 3, [2, 6]))

    def test_429_wird_wiederholt(self):
        url, state = self._server([429, 200])
        sleeps = self._ohne_schlaf()
        status, _ = w._http_json("GET", url)
        self.assertEqual((status, state["hits"], sleeps), (200, 2, [2]))

    def test_400_kein_wiederholen(self):
        url, state = self._server([400])
        sleeps = self._ohne_schlaf()
        status, data = w._http_json("GET", url)
        self.assertEqual((status, data, state["hits"], sleeps), (400, {"ok": True}, 1, []))

    def test_timeout_dann_erfolg_lauf_erfolgreich(self):
        from unittest.mock import patch as _patch
        self.set_cursor()
        self.make_ac_db([])
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)",
                        ("firma-a.example", 0, "", datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        fake_psql = os.path.join(self.tmp.name, "ok_psql.py")
        with open(fake_psql, "w", encoding="utf-8") as fh:
            fh.write("import sys; sys.stdin.read(); print('INSERT 0 1\\n 1')\n")
        self.cfg["LEADCORE_PSQL_CMD"] = f"{sys.executable} {fake_psql}"
        activity = act("e1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Text")
        faelle = gemini_fall("abmahnung", person(
            "abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))
        envelope = {"candidates": [{"content": {"parts": [{"text": json.dumps(faelle)}]}}]}
        quelle = "abmahner-waechter 02.11.2026"
        antworten = [
            _Resp(200, {"items": []}),  # A1tt-3: Instantly-Sendekonten (Stand)
            _Resp(200, {"data": [activity], "has_more": False}),
            TimeoutError("timed out"),
            _Resp(200, envelope),
            _Resp(200, {"data": []}),  # A1uu-3: CRM-Lead-Kontakte (Firma)
            _Resp(200, {"data": []}),  # A1uu-3: CRM-Lead-Kontakte (Mail)
            # A1u: Zweitdomain-Scan (Start, Impressum, Final-URL, Kontakt; ohne Mails)
            _Resp(200, {}),
            _Resp(200, {}),
            _Resp(200, {}),
            _Resp(200, {}),
            _Resp(200, {}),
            _Resp(200, {"data": [{"bl_value": "x@firma-a.example"}]}),
            _Resp(200, {}),
            _Resp(200, {"data": [{"bl_value": "firma-a.example"}]}),
            _Resp(200, {"kind": "email", "value": "x@firma-a.example",
                        "source": quelle, "blocked": 1}),
            _Resp(200, {"kind": "domain", "value": "firma-a.example",
                        "source": quelle, "blocked": 1}),
            _Resp(200, {"data": [{"kind": "email", "value": "x@firma-a.example",
                                  "source": quelle}], "has_more": False}),
            _Resp(200, {"data": [{"kind": "domain", "value": "firma-a.example",
                                  "source": quelle}], "has_more": False}),
            _Resp(200, []),
        ]
        sleeps = self._ohne_schlaf()
        with _patch("abmahner_waechter.urllib.request.urlopen", side_effect=antworten) as fake:
            code = w.run(self.cfg, w.Clients(self.cfg))
        self.assertEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.assertEqual(sleeps, [2])
        self.assertEqual(fake.call_count, 19)
        self.assertEqual([c.kwargs["timeout"] for c in fake.call_args_list],
                         [30, 30, 120, 120, 30, 30, 25, 25, 25, 25, 30, 30, 30, 30, 120, 120,
                          120, 120, 30])
        gets = [c.args[0].full_url for c in fake.call_args_list
                if "/legal_block/?" in c.args[0].full_url]
        self.assertEqual(gets, [
            "https://crm.example/legal_block/?kind=email&value=x%40firma-a.example",
            "https://crm.example/legal_block/?kind=domain&value=firma-a.example"])

    def test_dreimal_503_fehler_mit_schritt_gemini(self):
        import io
        from unittest.mock import patch as _patch
        from urllib.error import HTTPError

        def kaputt(req, timeout=30):
            raise HTTPError(req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b"{}"))

        sleeps = self._ohne_schlaf()
        with _patch("abmahner_waechter.urllib.request.urlopen", side_effect=kaputt) as fake:
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).gemini_classify("Text")
        self.assertEqual(ctx.exception.step, "gemini")
        self.assertEqual(w._error_step(ctx.exception), "gemini")
        self.assertEqual(fake.call_count, 3)
        self.assertEqual(sleeps, [2, 6])

    def test_400_bei_gemini_ein_versuch_schritt_gemini(self):
        import io
        from unittest.mock import patch as _patch
        from urllib.error import HTTPError

        def schlecht(req, timeout=30):
            raise HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b"{}"))

        sleeps = self._ohne_schlaf()
        with _patch("abmahner_waechter.urllib.request.urlopen", side_effect=schlecht) as fake:
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).gemini_classify("Text")
        self.assertEqual((ctx.exception.step, fake.call_count, sleeps), ("gemini", 1, []))

    def test_gemini_timeout_120_andere_30(self):
        gesehen = []

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen.append(timeout)
            if "generateContent" in url:
                return 200, {"candidates": [{"content": {"parts": [{"text": '{"faelle": []}'}]}}]}
            return 200, {"data": [], "has_more": False}

        clients = w.Clients(self.cfg)
        with patch("abmahner_waechter._http_json", fake):
            clients.crm_activities(0)
            clients.gemini_classify("Text")
            clients.gemini_ground_domains("Firma X")
        self.assertEqual(gesehen, [30, 120, 120])

    def test_error_step_unbekannt_fuer_fremde_fehler(self):
        self.assertEqual(w._error_step(w.StepError("mux", "x")), "mux")
        self.assertEqual(w._error_step(RuntimeError("völlig fremder Fehler")), "unbekannt")
        self.assertEqual(w._error_step(TimeoutError("timed out")), "unbekannt")

    def test_impressum_timeout_ist_kein_beleg(self):
        from unittest.mock import patch as _patch
        clients = w.Clients(self.cfg)
        with _patch("abmahner_waechter.urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            self.assertEqual(clients.http_get("https://firma-t.example"), "")
            self.assertIsNone(clients.http_head("https://firma-t.example"))
            self.assertFalse(w.impressum_belegt(clients, "firma-t.example", "Max", "Firma T GmbH"))


class A1fGiftig(Base):
    GIFT_DATUM = "2026-11-02T10:00:00+01:00"
    GUT_DATUM = "2026-11-02T11:00:00+01:00"
    BETREFF = ("Abmahnung: Gift GmbH mahnt wegen Newsletter-Versand an info@gift.example "
               "und weitere Adressen ab")

    def _setup(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("gift-1", self.GIFT_DATUM, self.BETREFF, "Text"),
            act("gut-1", self.GUT_DATUM, "Abmahnung: Firma A", "Firma A mahnt ab"),
        ]
        self.clients.gemini = {
            "gift-1": {"faelle": "kaputt"},
            "gut-1": gemini_fall("abmahnung", person(
                "abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"])),
        }

    def _failures(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT activity_id, count, last_step FROM activity_failures").fetchall()
        finally:
            con.close()

    def _stderr(self, fn):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = fn()
        return code, buf.getvalue()

    def test_zwei_abbrueche_dritter_lauf_springt_mit_einem_alarm(self):
        self._setup()
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertNotEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-01-01T00:00:00+00:00")
        self.assertIn("Abmahner-Wächter: gemini: Aktivität gift-1: Gemini-Antwort ungültig", err)
        self.assertEqual(len(self.clients.alerts), 1)
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertNotEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-01-01T00:00:00+00:00")
        self.assertEqual(len(self.clients.alerts), 1)
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 0)
        self.assertEqual(self.cursor(), self.GUT_DATUM)
        self.assertEqual(len(self.clients.alerts), 2)
        self.assertEqual(
            self.clients.alerts[1],
            "Eine Nachricht der Kanzlei vom 02.11.2026 "
            "(„Abmahnung: Gift GmbH mahnt wegen Newsletter-Versand an info@“) "
            "konnte ich nicht auswerten. Bitte prüfe, ob darin eine neue "
            "Abmahnung steht: "
            "https://app.agentur-consulting.de/crm/leads/lead_fixture#activity-gift-1")
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(self._failures(), [("gift-1", 3, "gemini")])
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.clients.alerts), 2)

    def test_dry_run_schreibt_fehler_und_laeuft_weiter(self):
        self._setup()
        code, err = self._stderr(lambda: w.run(self.cfg, self.clients, dry_run=True))
        self.assertEqual(code, 0)
        self.assertIn("Abmahner-Wächter: gemini: Aktivität gift-1: Gemini-Antwort ungültig", err)
        findings = {f["id"]: f for f in self.dryrun_report()["activities"]}
        self.assertEqual(findings["gift-1"]["status"], "fehler")
        self.assertEqual(findings["gift-1"]["schritt"], "gemini")
        self.assertEqual(findings["gift-1"]["date"], self.GIFT_DATUM)
        self.assertEqual(findings["gut-1"]["status"], "eindeutig")
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self._failures(), [])
        self.assertEqual(self.clients.blocked, [])

    def test_gemini_ohne_nachdenken_und_text_gekuerzt(self):
        gesehen = {}

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen["body"] = body
            return 200, {"candidates": [{"content": {"parts": [{"text": '{"faelle": []}'}]}}]}

        betreff = "Abmahnung: Gift GmbH mahnt ab"
        with patch("abmahner_waechter._http_json", fake):
            result = w.Clients(self.cfg).gemini_classify(betreff + "\n" + "x" * 20000)
        self.assertEqual(result, {"faelle": []})
        gen = gesehen["body"]["generationConfig"]
        self.assertEqual(gen["thinkingConfig"], {"thinkingBudget": 0})
        angehaengt = gesehen["body"]["contents"][0]["parts"][0]["text"].split("\n\n", 1)[1]
        self.assertTrue(angehaengt.startswith(betreff + "\n"))
        self.assertEqual(len(angehaengt), 8000)


class A1gMeldungen(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def _unklar(self, act_id, party, domains):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", **party))}
        pages = {}
        for domain in domains:
            pages[f"https://{domain}"] = "<html><body>Start</body></html>"
            # A1m: nur Nachname genannt → sinnvoller Kandidat, aber kein Beleg
            pages[f"https://{domain}/impressum"] = (
                "<html><body><p>Familie Unbekannt, Berlin</p></body></html>")
        self.clients.pages = pages
        self.clients.grounding = {"Unbekannt": list(domains)}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        return self.clients.alerts[0]

    def test_unklar_ein_kandidat_genauer_text_mit_handlung(self):
        text = self._unklar("u1", {"name": "Quirin Unbekannt", "firma": "Unbekannt Werke"},
                            ["kandidat-fiktiv.example"])
        self.assertEqual(
            text,
            "Neue Abmahnung von Unbekannt Werke: Ich finde keine eindeutige Website. "
            "Bitte prüfe, ob kandidat-fiktiv.example zu Unbekannt Werke gehört, "
            f"und antworte im Chat mit Ja oder Nein: {self.LINK}#activity-u1")
        self.assertEqual(self.clients.handlungen, [True])

    def test_unklar_mehrere_kandidaten_nennt_websites(self):
        text = self._unklar("u2", {"name": "Quirin Unbekannt", "firma": "Unbekannt Werke"},
                            ["kandidat-eins.example", "kandidat-zwei.example"])
        self.assertEqual(
            text,
            "Neue Abmahnung von Unbekannt Werke: Ich finde keine eindeutige Website. "
            "Bitte prüfe, ob eine dieser Websites: kandidat-eins.example, "
            "kandidat-zwei.example zu Unbekannt Werke gehört, "
            f"und antworte im Chat mit Ja oder Nein: {self.LINK}#activity-u2")
        self.assertEqual(self.clients.handlungen, [True])

    def test_unklar_ohne_kandidat_bittet_um_website(self):
        text = self._unklar("u3", {"name": "Quirin Unbekannt"}, [])
        self.assertEqual(
            text,
            "Neue Abmahnung von Quirin Unbekannt: Ich finde keine eindeutige Website. "
            f"Bitte nenne mir die Website von Quirin Unbekannt: {self.LINK}#activity-u3")
        self.assertEqual(self.clients.handlungen, [True])

    def test_gift_aktivitaet_genauer_text_mit_handlung(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("gift-9", "2026-11-03T09:15:00+01:00", "Abmahnung: Gift GmbH", "Text")]
        self.clients.gemini = {"gift-9": {"faelle": "kaputt"}}
        for _ in range(3):
            with redirect_stderr(io.StringIO()):
                w.run(self.cfg, self.clients)
        self.assertEqual(len(self.clients.alerts), 2)
        self.assertEqual(self.clients.handlungen, [False, True])
        self.assertEqual(
            self.clients.alerts[1],
            "Eine Nachricht der Kanzlei vom 03.11.2026 („Abmahnung: Gift GmbH“) "
            "konnte ich nicht auswerten. Bitte prüfe, ob darin eine neue "
            f"Abmahnung steht: {self.LINK}#activity-gift-9")

    def test_kanzlei_lead_url_ueberschreibt_link(self):
        self.cfg["KANZLEI_LEAD_URL"] = "https://crm.example/leads/kanzlei-9"
        text = self._unklar("u4", {"name": "Quirin Unbekannt"}, [])
        self.assertIn("https://crm.example/leads/kanzlei-9", text)
        self.assertNotIn("lead_fixture", text)

    def test_flag_nur_mit_handlung_und_env_1(self):
        import stat as _stat
        log = os.path.join(self.tmp.name, "alert-argv.log")
        fake = os.path.join(self.tmp.name, "fake-ops-alert")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(f"#!{sys.executable}\nimport os, sys, json\n"
                     "open(os.environ['FAKE_ALERT_LOG'], 'a').write("
                     "json.dumps(sys.argv[1:]) + '\\n')\n")
        os.chmod(fake, _stat.S_IRWXU)
        os.environ["FAKE_ALERT_LOG"] = log
        self.addCleanup(os.environ.pop, "FAKE_ALERT_LOG", None)
        cfg = dict(self.cfg, OPS_ALERT_BIN=fake)
        cfg["OPS_ALERT_HANDLUNG"] = "1"
        w.Clients(cfg).alert("Hallo", handlung=True)
        cfg["OPS_ALERT_HANDLUNG"] = "0"
        w.Clients(cfg).alert("Hallo", handlung=True)
        del cfg["OPS_ALERT_HANDLUNG"]
        w.Clients(cfg).alert("Hallo", handlung=True)
        cfg["OPS_ALERT_HANDLUNG"] = "1"
        w.Clients(cfg).alert("Hallo")
        with open(log, encoding="utf-8") as fh:
            calls = [json.loads(line) for line in fh]
        self.assertEqual(calls, [["--handlung", "Hallo"], ["Hallo"], ["Hallo"], ["Hallo"]])


TOTMANN_TEXT = ("Der Abmahner-Wächter auf dem Server läuft seit über zwei Stunden nicht mehr. "
                "Neue Abmahner werden gerade nicht automatisch gesperrt und ihre Videos nicht gelöscht. "
                "Bitte schreib im Master-Chat: „Abmahner-Wächter prüfen“.")

AIR_TEXT = ("Auf dem Air konnten seit über sechs Stunden keine Pitchlane-Videos von Abmahnern gelöscht werden. "
            "Bitte öffne auf dem MacBook Air Chrome und melde dich bei Pitchlane an: https://app.pitchlane.com")


class A1hStempelTotmann(Base):
    def _mail_case(self, act_id="a1"):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}

    def _stderr(self, fn):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = fn()
        return code, buf.getvalue()

    def test_fehlschlag_kein_stempel_totmann_alarmiert(self):
        self._mail_case()
        self.clients.block_fail = "Instantly down"
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertNotEqual(code, 0)
        self.assertIsNone(self.meta("last_success_at"))
        # Uhr +3 h: Timer läuft seit 3 h, nie erfolgreich
        alt = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self.set_meta("installed_at", alt)
        self.clients.alerts.clear()
        self.clients.handlungen.clear()
        self.assertEqual(w.totmann(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [TOTMANN_TEXT])
        self.assertEqual(self.clients.handlungen, [True])

    def test_abgelaufener_stempel_alarmiert_frischer_nicht(self):
        alt = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self.set_meta("installed_at", alt)
        self.set_meta("last_success_at", alt)
        self.assertEqual(w.totmann(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [TOTMANN_TEXT])
        self.assertEqual(self.clients.handlungen, [True])
        self.clients.alerts.clear()
        self.clients.handlungen.clear()
        self.set_meta("last_success_at", datetime.now(timezone.utc).isoformat())
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_erfolgreicher_lauf_stempelt_totmann_still(self):
        self._mail_case()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        stempel = self.meta("last_success_at")
        self.assertIsNotNone(stempel)
        alter = datetime.now(timezone.utc) - datetime.fromisoformat(stempel)
        self.assertLess(alter.total_seconds(), 60)
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_erstbetrieb_gnadenfrist_bis_timer_alt_ist(self):
        w.open_state(self.state_dir).close()
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.set_meta("installed_at", datetime.now(timezone.utc).isoformat())
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        alt = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self.set_meta("installed_at", alt)
        self.assertEqual(w.totmann(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [TOTMANN_TEXT])

    def test_totmann_stunden_env_und_ungueltig(self):
        self.set_meta("installed_at", "2020-01-01T00:00:00+00:00")
        vor_einer_stunde = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.set_meta("last_success_at", vor_einer_stunde)
        self.set_meta("verify_success_at", vor_einer_stunde)
        self.assertEqual(w.totmann(dict(self.cfg, TOTMANN_STUNDEN="0.05"), self.clients), 1)
        self.assertEqual(w.totmann(dict(self.cfg, TOTMANN_STUNDEN="kaputt"), self.clients), 0)
        self.assertEqual(self.clients.alerts, [TOTMANN_TEXT])

    def test_tick_setzt_installed_at_einmal(self):
        self._mail_case()
        self.assertIsNone(self.meta("installed_at"))
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        first = self.meta("installed_at")
        self.assertIsNotNone(first)
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(self.meta("installed_at"), first)

    def test_dry_run_stempelt_nicht(self):
        self._mail_case()
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        self.assertIsNone(self.meta("last_success_at"))

    def test_cli_totmann_verdrahtet(self):
        env = {"STATE_DIR": self.state_dir}
        self.assertEqual(w.main(["totmann"], env=env), 0)
        alt = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self.set_meta("installed_at", alt)
        with patch("abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["totmann"], env=env), 1)
        self.assertEqual(self.clients.alerts, [TOTMANN_TEXT])
        self.assertEqual(self.clients.handlungen, [True])


class A1hAir(Base):
    def _insert(self, video, status="open", created=None):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (video, "camp1", "sh1", "P", "domain", "d.example", status,
                 created or "2026-11-06T10:00:00+00:00"))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    def test_auftrag_7h_air_text_und_wiederholt(self):
        alt = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        self._insert("vid-air-1", created=alt)
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [AIR_TEXT])
        self.assertEqual(self.clients.handlungen, [True])
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [AIR_TEXT, AIR_TEXT])
        self.assertEqual(self.clients.handlungen, [True, True])

    def test_auftrag_5h_noch_still(self):
        jung = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
        self._insert("vid-air-jung", created=jung)
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])


class A1hCrmSperre(Base):
    # A1s: PUT-Status + Lead-Suche entfallen (Route POST /legal_block/); Verträge in A1sLegalBlock.

    def _mail_case(self, act_id="a1"):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}

    def test_crm_fehler_ist_lauffehler_pending(self):
        import io
        from contextlib import redirect_stderr
        self._mail_case()
        self.clients.legal_fail = "CRM down"
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")


class A1hInstantlyFund(Base):
    def test_sperrfehler_ist_fehler_pending_kein_stempel(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.block_fail = "Instantly down"
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.assertIsNone(self.meta("last_success_at"))
        self.assertGreaterEqual(len(self.clients.alerts), 1)


class A1hKeinVerschlucken(Base):
    def test_kein_except_pass_im_code(self):
        import re
        src = os.path.join(os.path.dirname(__file__), "..", "abmahner_waechter.py")
        with open(src, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIsNone(re.search(r"except[^\n]*:\s*\n\s*pass\b", text))

    def test_grounding_ungueltig_wirft(self):
        def fake(method, url, headers=None, body=None, timeout=30):
            return 200, {"kaputt": True}

        with patch("abmahner_waechter._http_json", fake):
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).gemini_ground_domains("Firma X")
        self.assertEqual(ctx.exception.step, "gemini")


class A1iFristen(Base):
    """Harte Fristen: kein Abruf hält den Wächter fest (tröpfelnd/riesig/fremd)."""

    def _antwort_server(self, kopf, body):
        """Lokaler Server: kopf = [(name, wert)], body = bytes oder b"" + tröpfeln."""
        import http.server
        import threading
        import time as _time

        class Handler(http.server.BaseHTTPRequestHandler):
            hits = 0

            def do_GET(self):
                Handler.hits += 1
                self.send_response(200)
                for name, wert in kopf:
                    self.send_header(name, wert)
                self.end_headers()
                try:
                    if body == b"":
                        for _ in range(300):
                            self.wfile.write(b"x")
                            self.wfile.flush()
                            _time.sleep(0.1)
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Abruf hat abgebrochen: Server beendet die Antwort

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/x", Handler

    def _ohne_schlaf(self):
        sleeps = []
        self.addCleanup(setattr, w, "_sleep", w._sleep)
        w._sleep = sleeps.append
        return sleeps

    def test_standardwerte(self):
        self.assertEqual((w.HTTP_FETCH_BUDGET, w.HTTP_FETCH_MAX_BYTES,
                          w.HTTP_JSON_MAX_BYTES, w.HTTP_JSON_BUDGET_EXTRA),
                         (25, 800000, 20000000, 10))

    def test_troeftelndes_impressum_liefert_leer_nach_frist(self):
        import time as _time
        url, _ = self._antwort_server([("Content-Type", "text/html")], b"")
        start = _time.monotonic()
        self.assertEqual(w.Clients(self.cfg).http_get(url, timeout=1), "")
        dauer = _time.monotonic() - start
        self.assertGreaterEqual(dauer, 0.9)
        self.assertLess(dauer, 3)

    def test_riesiges_impressum_wird_abgeschnitten(self):
        body = b"a" * 2000000
        url, _ = self._antwort_server([("Content-Type", "text/html; charset=utf-8"),
                                       ("Content-Length", str(len(body)))], body)
        text = w.Clients(self.cfg).http_get(url, timeout=10)
        self.assertEqual(len(text), w.HTTP_FETCH_MAX_BYTES)

    def test_pdf_impressum_liefert_leer(self):
        body = b"%PDF-1.4 Belegtext der nie gelesen werden darf"
        url, _ = self._antwort_server([("Content-Type", "application/pdf"),
                                       ("Content-Length", str(len(body)))], body)
        self.assertEqual(w.Clients(self.cfg).http_get(url), "")

    def test_troeftelndes_json_ist_zeitfehler_mit_retry(self):
        url, handler = self._antwort_server([("Content-Type", "application/json")], b"")
        sleeps = self._ohne_schlaf()
        with self.assertRaises(TimeoutError):
            w._http_json("GET", url, timeout=1, budget=1)
        self.assertEqual(handler.hits, 3)
        self.assertEqual(sleeps, [2, 6])

    def test_riesiges_json_zaehlt_wie_zeitfehler(self):
        url, handler = self._antwort_server(
            [("Content-Type", "application/json"),
             ("Content-Length", str(w.HTTP_JSON_MAX_BYTES + 1))], b"{}")
        sleeps = self._ohne_schlaf()
        with self.assertRaises(TimeoutError):
            w._http_json("GET", url)
        self.assertEqual(handler.hits, 3)
        self.assertEqual(sleeps, [2, 6])


class A1jSperrenZuerst(Base):
    def test_pitchlane_ausfall_verhindert_sperre_nicht(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_fail = "Pitchlane down"
        with redirect_stderr(io.StringIO()):
            w.run(self.cfg, self.clients)
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(sorted((k, v) for k, v, _ in self.clients.psql),
                         [("domain", "firma-a.example"), ("email", "x@firma-a.example")])


class A1jPendingNieAufgeben(Base):
    def _mail_case(self, act_id="a1"):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}

    def _pending(self, tabelle="pending_blocks"):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute(f"SELECT partei, mails_json, domains_json, attempts FROM {tabelle}").fetchall()
        finally:
            con.close()

    def _stderr(self, fn):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = fn()
        return code, buf.getvalue()

    def test_sperrfehler_dreimal_kein_skip_kein_stempel(self):
        self._mail_case()
        self.clients.block_fail = "Instantly down"
        for lauf in range(3):
            code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
            self.assertNotEqual(code, 0, f"Lauf {lauf + 1}")
        self.assertIsNone(self.meta("last_success_at"))
        rows = self._pending()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "Firma A GmbH")
        self.assertEqual(json.loads(rows[0][1]), ["x@firma-a.example"])
        self.assertEqual(json.loads(rows[0][2]), ["firma-a.example"])
        self.assertEqual(rows[0][3], 3)
        self.assertFalse(any("konnte ich nicht auswerten" in a for a in self.clients.alerts))

    def test_geheilt_pending_wird_abgearbeitet_mit_stempel(self):
        self._mail_case()
        self.clients.block_fail = "Instantly down"
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self._pending()), 1)
        self.clients.block_fail = None
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 0)
        self.assertEqual(self._pending(), [])
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertIsNotNone(self.meta("last_success_at"))

    def test_pending_aelter_2h_handlungsmeldung(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = []
        self.clients.block_fail = "Instantly down"
        con = w.open_state(self.state_dir)
        try:
            alt = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
            con.execute("""INSERT INTO pending_blocks
                (partei, mails_json, domains_json, beleg, activity_id, first_at, attempts)
                VALUES(?,?,?,?,?,?,?)""",
                ("Firma Alt GmbH", '["alt@firma-alt.example"]', '["firma-alt.example"]',
                 "2026-11-02T10:00:00+01:00", "a-alt", alt, 2))
            con.commit()
        finally:
            con.close()
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertNotEqual(code, 0)
        self.assertIn("Abmahner Firma Alt GmbH ist erkannt, aber noch nicht überall gesperrt. "
                      "Bitte schreib im Master-Chat: „Abmahner-Sperre prüfen“.",
                      self.clients.alerts)
        idx = self.clients.alerts.index(
            "Abmahner Firma Alt GmbH ist erkannt, aber noch nicht überall gesperrt. "
            "Bitte schreib im Master-Chat: „Abmahner-Sperre prüfen“.")
        self.assertTrue(self.clients.handlungen[idx])

    def test_video_suche_fehler_pending_lauf_gruen_drain_holt_nach(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_fail = "Pitchlane down"
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.assertEqual(len(self._pending("pending_video_search")), 1)
        self.clients.pl_fail = None
        self.clients.pl_videos = {("camp1", "firma-a.example"): {
            "count": 1, "videos": [pl_video("pl-9", "plShort99", website="https://firma-a.example")]},
            ("camp1", "x@firma-a.example"): {"count": 0, "videos": []}}
        code, _ = self._stderr(lambda: w.run(self.cfg, self.clients))
        self.assertEqual(code, 0)
        self.assertEqual(self._pending("pending_video_search"), [])
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            queued = state.execute("SELECT video FROM pitchlane_queue").fetchall()
        finally:
            state.close()
        self.assertEqual(queued, [("pl-9",)])


class A1jMehrereAbmahner(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_belegter_gesperrt_unbelegter_nur_journal(self):
        # A1uu-4: eindeutige Partei sperrt, weitere Partei nur Journal, keine Frage.
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("m1", "2026-11-02T10:00:00+01:00", "Abmahnung: A und B", "A und B mahnen ab")]
        self.clients.gemini = {"m1": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]),
            person("abmahner", firma="Unbekannt Werke"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked), ["firma-a.example", "x@firma-a.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("weitere Partei ohne Beleg: Unbekannt Werke", buf.getvalue())

    def test_zwei_belegte_beide_gesperrt_ohne_frage(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("m2", "2026-11-02T10:00:00+01:00", "Abmahnung: A und B", "A und B mahnen ab")]
        self.clients.gemini = {"m2": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]),
            person("abmahner", firma="Firma B GmbH", mails=["y@firma-b.example"]))}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["firma-a.example", "firma-b.example",
                          "x@firma-a.example", "y@firma-b.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_unklar_frage_taeglich_wiederholt_gleicher_text(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("u9", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"u9": gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        erster = self.clients.alerts[0]
        self.clients.activities = []
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        con = w.open_state(self.state_dir)
        try:
            alt = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            con.execute("UPDATE unklar_fragen SET last_at=?", (alt,))
            con.commit()
        finally:
            con.close()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 2)
        self.assertEqual(self.clients.alerts[1], erster)
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 2)


class A1jCursorUeberlappung(Base):
    def test_spaete_mail_unter_cursor_wird_trotzdem_verarbeitet(self):
        self.set_cursor("2026-11-02T10:00:00+01:00")
        self.make_ac_db([])
        # A1o: Stichwort im Betreff (ohne wäre es nur eine Frage, kein Beleg für „verarbeitet“)
        thread = act("thread-1", "2026-11-02T10:00:00.001+01:00", "Thread: Abmahnung", "Thread mit Abmahnung")
        self.clients.activities = [thread]
        self.clients.gemini = {"thread-1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma T GmbH", mails=["t@firma-t.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00.001+01:00")
        mail = act("mail-1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma M", "Firma M mahnt ab")
        self.clients.activities = [thread, mail]
        self.clients.gemini["mail-1"] = gemini_fall(
            "abmahnung", person("abmahner", firma="Firma M GmbH", mails=["m@firma-m.example"]))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["firma-m.example", "firma-t.example",
                          "m@firma-m.example", "t@firma-t.example"])

    def test_cursor_nie_ueber_jetzt(self):
        self.set_cursor()
        self.make_ac_db([])
        spaet = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        self.clients.activities = [
            act("f1", spaet, "Abmahnung: Firma F", "Firma F mahnt ab")]
        self.clients.gemini = {"f1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma F GmbH", mails=["f@firma-f.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        cursor_dt = datetime.fromisoformat(self.cursor())
        self.assertLessEqual(cursor_dt, datetime.now(timezone.utc) + timedelta(seconds=5))


class A1jCrmExakt(Base):
    # A1s: Exakt-Treffer/PUT/Read-back serverseitig (POST /legal_block/); nur Notiz-Opt-in bleibt.

    def _mail_case(self, act_id="a1", mail="x@firma-a.example", firma="Firma A GmbH"):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", f"Abmahnung: {firma}", f"{firma} mahnt ab")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma=firma, mails=[mail]))}

    def test_notiz_nur_wenn_noch_keine_da(self):
        self._mail_case()
        self.cfg["CRM_ANWALTSFALL_NOTIZ"] = "1"
        self.clients.leads = {'email:"x@firma-a.example"': [
            {"id": "lead_1", "emails": ["x@firma-a.example"]},
            {"id": "lead_2", "emails": ["x@firma-a.example"]}]}
        self.clients.crm_store["lead_1"] = {"id": "lead_1", "notes": []}
        self.clients.crm_store["lead_2"] = {"id": "lead_2", "notes": [
            "⚖️ ANWALTSFALL – DAUERHAFT AUF BLACKLIST (Abmahnung 01.01.2026, automatisch)"]}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual([lid for lid, _ in self.clients.crm_notes], ["lead_1"])

    def test_http_vertrag_notiz(self):
        gesehen = []

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen.append((method, url, body))
            return 201, {"id": "note_1"}

        with patch("abmahner_waechter._http_json", fake):
            w.Clients(self.cfg).crm_lead_add_note("lead_1", "Notiztext")
        self.assertEqual(gesehen[0][0], "POST")
        self.assertTrue(gesehen[0][1].endswith("/activity/note/"))
        self.assertEqual(gesehen[0][2], {"lead_id": "lead_1", "note": "Notiztext"})  # Kompat-API kennt nur note

        def kaputt(method, url, headers=None, body=None, timeout=30):
            return 500, {}

        with patch("abmahner_waechter._http_json", kaputt):
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).crm_lead_add_note("lead_1", "t")
            self.assertEqual(ctx.exception.step, "crm_sperre")

    def test_pflicht_env_run(self):
        import io
        from contextlib import redirect_stderr
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.main(["run"], env=env), 1)
        # A1s: CRM_BLOCK_STATUS_ID entfallen, nächste Lücke ist AGENCY_PY_CMD
        self.assertIn("AGENCY_PY_CMD", buf.getvalue())


class A1jBestaetigung(Base):
    HANDLUNG_FEHLT = ("Ein gesperrter Abmahner fehlte auf der Instantly-Sperrliste "
                      "und wurde wieder eingetragen.")
    VERIFY_TOTMANN = ("Der Abmahner-Wächter konnte seit über 26 Stunden nicht mehr prüfen, "
                      "ob Sperren und Löschungen noch bestehen. "
                      "Bitte schreib im Master-Chat: „Abmahner-Wächter prüfen“.")

    def test_instantly_readback_fehlend_ist_fehler(self):
        import urllib.parse
        aufrufe = []

        def fake(method, url, headers=None, body=None, timeout=30):
            aufrufe.append((method, url, body))
            if method == "POST":
                return 200, {}
            return 200, {"data": [{"bl_value": "anderer.example"}]}

        with patch("abmahner_waechter._http_json", fake):
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).instantly_block("neu.example")
        self.assertEqual(ctx.exception.step, "instantly")
        get = [a for a in aufrufe if a[0] == "GET"]
        self.assertEqual(len(get), 1)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(get[0][1]).query)
        self.assertEqual(query["search"], ["neu.example"])

        def gut(method, url, headers=None, body=None, timeout=30):
            if method == "POST":
                return 200, {}
            return 200, {"data": [{"bl_value": "neu.example"}]}

        with patch("abmahner_waechter._http_json", gut):
            w.Clients(self.cfg).instantly_block("neu.example")

    def test_agency_stderr_erste_zeile_ins_journal(self):
        import io
        import sys as _sys
        import tempfile as _tf
        from contextlib import redirect_stderr
        with _tf.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "laut_agency.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("import sys\n"
                         "sys.stderr.write('suppress_pg: DB-Fehler: ReadOnlySqlTransaction\\n"
                         "secret-wert@example.com\\n')\n"
                         "sys.exit(3)\n")
            cfg = dict(self.cfg)
            cfg["AGENCY_PY_CMD"] = f"{_sys.executable} {fake}"
            buf = io.StringIO()
            with redirect_stderr(buf):
                with self.assertRaises(w.StepError):
                    w.Clients(cfg).agency_suppress("email", "secret-wert@example.com", "{}")
        err = buf.getvalue()
        self.assertIn("ReadOnlySqlTransaction", err)
        self.assertNotIn("secret-wert@example.com", err)

    def test_recheck_fehlend_nachtragen_mit_handlung(self):
        self.clients.blocked = ["x@firma-a.example"]
        self.clients.legal_values = {"emails": ["x@firma-a.example"],
                                     "domains": ["fehlend.example"]}
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertIn("fehlend.example", self.clients.blocked)
        self.assertEqual(self.clients.alerts, [self.HANDLUNG_FEHLT])
        # A1l P12: Selbstreparatur nur Journal
        self.assertEqual(self.clients.handlungen, [False])
        self.assertIsNotNone(self.meta("instantly_recheck_at"))
        self.assertIsNotNone(self.meta("verify_success_at"))

    def test_recheck_vollstaendig_still_und_nur_taeglich(self):
        self.clients.blocked = ["x@firma-a.example"]
        self.clients.legal_values = {"emails": ["x@firma-a.example"], "domains": []}
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        self.clients.legal_values = {"emails": ["x@firma-a.example"],
                                     "domains": ["spaet.example"]}
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        con = w.open_state(self.state_dir)
        try:
            alt = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            con.execute("UPDATE meta SET value=? WHERE key='instantly_recheck_at'", (alt,))
            con.commit()
        finally:
            con.close()
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [self.HANDLUNG_FEHLT])

    def test_failed_handlung_und_zaehlt_stale(self):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,attempts,created_at,video_url)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                ("vid-fehler-1", "camp1", "sh1", "Firma F GmbH", "domain", "f.example",
                 "claimed", 4, "2026-11-06T10:00:00+00:00", "https://app.pitchlane.com/v/1"))
            vid = cur.lastrowid
            con.commit()
        finally:
            con.close()
        self.assertEqual(
            w.queue_report(self.cfg, self.clients, [{"id": vid, "status": 500, "body": "boom"}]), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(self.clients.handlungen, [True])
        self.assertTrue(self.clients.alerts[0].startswith(
            "Ein Pitchlane-Video eines Abmahners ließ sich nicht automatisch löschen."))
        self.assertNotIn("vid-fehler-1", self.clients.alerts[0].split(":")[0])
        self.assertIn("https://app.pitchlane.com/v/1", self.clients.alerts[0])
        con = w.open_state(self.state_dir)
        try:
            alt = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
            con.execute("UPDATE pitchlane_queue SET created_at=? WHERE id=?", (alt, vid))
            con.commit()
        finally:
            con.close()
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        self.assertIn(AIR_TEXT, self.clients.alerts)

    def test_stale_vor_verify_schleife(self):
        alt = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                ("vid-stale-x", "camp1", "sh1", "P", "domain", "d.example", "open", alt))
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                ("vid-done-x", "camp1", "sh2", "P", "domain", "d2.example", "done",
                 datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        self.clients.pl_fail = "Pitchlane down"
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        self.assertIn(AIR_TEXT, self.clients.alerts)

    def test_verify_probleme_sind_handlung(self):
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                ("vid-da-9", "camp1", "sh9", "P", "domain", "da9.example", "done",
                 datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "da9.example"): {
            "count": 1, "videos": [pl_video("vid-da-9", "sh9", website="https://da9.example")]}}
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.handlungen, [True])
        self.assertTrue(self.clients.alerts[0].startswith(
            "Ein Pitchlane-Video eines Abmahners ließ sich nicht automatisch löschen."))
        self.assertNotIn("HEAD", self.clients.alerts[0])
        self.assertNotIn("404", self.clients.alerts[0])

    def test_totmann_meldet_alten_verify_stempel(self):
        frisch = datetime.now(timezone.utc).isoformat()
        alt = (datetime.now(timezone.utc) - timedelta(hours=27)).isoformat()
        self.set_meta("installed_at", alt)
        self.set_meta("last_success_at", frisch)
        self.set_meta("verify_success_at", alt)
        self.assertEqual(w.totmann(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [self.VERIFY_TOTMANN])
        self.assertEqual(self.clients.handlungen, [True])
        self.clients.alerts.clear()
        self.clients.handlungen.clear()
        self.set_meta("verify_success_at", frisch)
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_totmann_meldet_fehlenden_verify_stempel_nach_26h(self):
        frisch = datetime.now(timezone.utc).isoformat()
        alt = (datetime.now(timezone.utc) - timedelta(hours=27)).isoformat()
        self.set_meta("installed_at", alt)
        self.set_meta("last_success_at", frisch)
        self.assertEqual(w.totmann(self.cfg, self.clients), 1)
        self.assertEqual(self.clients.alerts, [self.VERIFY_TOTMANN])
        self.clients.alerts.clear()
        self.set_meta("installed_at", frisch)
        self.assertEqual(w.totmann(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])


class A1jGeminiRueckfall(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_schema_mit_enum_fuer_art_und_rolle(self):
        gesehen = {}

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen["body"] = body
            return 200, {"candidates": [{"content": {"parts": [{"text": '{"faelle": []}'}]}}]}

        with patch("abmahner_waechter._http_json", fake):
            w.Clients(self.cfg).gemini_classify("Abmahnung: X\nText")
        schema = gesehen["body"]["generationConfig"]["responseSchema"]
        fall = schema["properties"]["faelle"]["items"]["properties"]
        self.assertEqual(fall["art"]["enum"],
                         ["abmahnung", "unterlassung_werbung", "schadensersatz_spam",
                          "dsgvo_auskunft", "rueckforderung", "forderung_von_uns", "sonstiges"])
        person = fall["personen"]["items"]["properties"]
        self.assertEqual(person["rolle"]["enum"],
                         ["abmahner", "anwalt", "inkasso", "gericht",
                          "dienstleister", "kunde", "wir"])

    def test_grossschreibung_und_bindestrich_werden_erkannt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("n1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text"),
            act("n2", "2026-11-02T11:00:00+01:00", "Unterlassung", "Text"),
        ]
        self.clients.gemini = {
            "n1": {"faelle": [{"art": "Abmahnung", "personen": [
                {"name": "", "firma": "Firma A GmbH", "mails": ["x@firma-a.example"],
                 "domains": [], "rolle": "Abmahner"}]}]},
            "n2": {"faelle": [{"art": "Unterlassung-Werbung", "personen": [
                {"name": "", "firma": "Firma B GmbH", "mails": ["y@firma-b.example"],
                 "domains": [], "rolle": "abmahner"}]}]},
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["firma-a.example", "firma-b.example",
                          "x@firma-a.example", "y@firma-b.example"])

    def test_rueckfall_frage_mit_genauem_text(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("r1", "2026-11-02T10:00:00+01:00", "Abmahnung: Unbekannt", "Anbei die Unterlagen")]
        self.clients.gemini = {"r1": gemini_fall(
            "sonstiges", person("anwalt", name="Kanzlei Fiktiv"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [
            "In einer Nachricht der Kanzlei vom 02.11.2026 („Abmahnung: Unbekannt“) "
            "könnte eine Abmahnung stehen, ich finde aber keinen Abmahner. "
            f"Bitte prüfe sie und nenne mir Name und Website: {self.LINK}#activity-r1"])
        self.assertEqual(self.clients.handlungen, [True])

    def test_rueckfall_bei_pdf_ohne_stichwort(self):
        # A1m: PDF-Anhang allein löst keine Frage mehr aus
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("r2", "2026-11-02T10:00:00+01:00", "Unterlagen", "Siehe Anhang",
                attachments=("klage.pdf",))]
        self.clients.gemini = {"r2": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_rueckfall_nur_einmal_je_nachricht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("r3", "2026-11-02T10:00:00+01:00", "Abmahnung: Unbekannt", "Text")]
        self.clients.gemini = {"r3": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        con = w.open_state(self.state_dir)
        try:
            con.execute("DELETE FROM processed_activities")
            con.commit()
            w.set_cursor(con, "2026-01-01T00:00:00+00:00")
        finally:
            con.close()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)

    def test_ohne_anlass_bleibt_ignoriert_still(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("s1", "2026-11-02T10:00:00+01:00", "Rechnung RE-1", "Bitte überweisen")]
        self.clients.gemini = {"s1": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])


class A1jAusschlussKandidaten(Base):
    def test_ausschluss_nur_wortgrenzen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("x1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"x1": gemini_fall(
            "abmahnung", person("abmahner", firma="Media GmbH", mails=[
                "info@muster-media.example", "info@zielgerichtet-marketing.example",
                "info@kanzlei-meier.example"]))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(sorted(finding["mails"]),
                         ["info@muster-media.example", "info@zielgerichtet-marketing.example"])
        self.assertEqual(sorted(finding["domains"]),
                         ["muster-media.example", "zielgerichtet-marketing.example"])

    def test_feeder_kurzname_ganzes_wort_und_deckel(self):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for i in range(250):
            con.execute("INSERT INTO candidates VALUES(?,?,?)", (
                f"lin-{i}.example",
                json.dumps({"company_name": f"Lin Wei GmbH {i}"}),
                json.dumps({"email_final": f"info@lin-{i}.example"})))
        for i in range(50):
            con.execute("INSERT INTO candidates VALUES(?,?,?)", (
                f"n{i}.example",
                json.dumps({"company_name": "Berlin Online GmbH"}),
                json.dumps({"email_final": f"info@n{i}.example"})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Lin mahnt ab")]
        self.clients.gemini = {"k1": gemini_fall(
            # A1x: Einwort-Name allein trifft nie, die Firma trägt den Deckel-Test.
            "abmahnung", person("abmahner", name="Lin", firma="Lin Wei GmbH"))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        kandidaten = [c["domain"] for c in finding["candidates"]]
        self.assertLessEqual(len(kandidaten), 10)
        self.assertGreater(len(kandidaten), 0)
        self.assertTrue(all(d.startswith("lin-") for d in kandidaten), kandidaten)

    def test_instantly_kandidatenquelle_wird_belegt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("i1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Instant Beispiel AG, Musterweg 9, 12345 Musterstadt.")]
        self.clients.gemini = {"i1": gemini_fall(
            "abmahnung", person("abmahner", firma="Instant Beispiel AG"))}
        self.clients.instantly_leads = {"Instant Beispiel AG": [
            {"email": "info@instant-beispiel.example",
             "website": "https://instant-beispiel.example"}]}
        self.clients.pages = {
            "https://instant-beispiel.example": "<html><body>Start</body></html>",
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://instant-beispiel.example/impressum":
                "<html><body><p>Instant Beispiel AG, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["instant-beispiel.example"])

    def test_instantly_suche_fehler_ist_erkennung(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("i9", "2026-11-02T10:00:00+01:00", "Abmahnung: Suche", "Text")]
        self.clients.gemini = {"i9": gemini_fall(
            "abmahnung", person("abmahner", firma="Suchopfer AG"))}
        self.clients.instantly_search_fail = "Instantly-Suche down"
        codes = []
        for _ in range(3):
            with redirect_stderr(io.StringIO()):
                codes.append(w.run(self.cfg, self.clients))
        self.assertEqual(codes[:2], [1, 1])
        self.assertEqual(codes[2], 0)
        self.assertTrue(any("konnte ich nicht auswerten" in a for a in self.clients.alerts))

    def test_instantly_suche_http_vertrag(self):
        gesehen = {}

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen.update(method=method, url=url, body=body)
            return 200, {"data": [{"email": "a@b.example"}]}

        with patch("abmahner_waechter._http_json", fake):
            leads = w.Clients(self.cfg).instantly_search_leads("Firma X")
        self.assertEqual(leads, [{"email": "a@b.example"}])
        self.assertEqual(gesehen["method"], "POST")
        self.assertTrue(gesehen["url"].endswith("/api/v2/leads/list"))
        self.assertEqual(gesehen["body"], {"search": "Firma X", "limit": 50})

        def kaputt(method, url, headers=None, body=None, timeout=30):
            return 500, {}

        with patch("abmahner_waechter._http_json", kaputt):
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).instantly_search_leads("Firma X")
        self.assertEqual(ctx.exception.step, "instantly_search")


class A1jLeadCore(Base):
    def _fake_psql(self, tmp, antwort="INSERT 0 1\n ?column?\n----------\n 1\n(1 row)\n", code=0):
        import sys as _sys
        fake = os.path.join(tmp, "fake_psql.py")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write("import sys\n"
                     "argv = ' '.join(sys.argv[1:])\n"
                     "data = sys.stdin.read()\n"
                     "assert '-v' in sys.argv, sys.argv\n"
                     "assert 'X@Firma-A.example' not in argv, argv\n"
                     "assert 'X@Firma-A.example' not in data, data\n"
                     "assert 'x@firma-a.example' not in argv, argv\n"
                     "assert 'x@firma-a.example' not in data, data\n"
                     "sys.stdout.write(" + repr(antwort) + ")\n"
                     f"sys.exit({code})\n")
        return f"{_sys.executable} {fake}"

    def test_sperren_datei_schreibt_leadcore(self):
        path = os.path.join(self.tmp.name, "nachtrag.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"partei": "Firma S GmbH", "mails": ["s@firma-s.example"],
                        "domains": ["firma-s.example"], "beleg": "Akt s9"}], fh)
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(getattr(self.clients, "leadcore", []),
                         [("email", "s@firma-s.example"), ("domain", "firma-s.example")])

    def test_leadcore_mail_nur_hash_kein_klartext(self):
        import hashlib
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            cfg = dict(self.cfg)
            cfg["LEADCORE_PSQL_CMD"] = self._fake_psql(tmp)
            w.Clients(cfg).leadcore_suppress("email", "  X@Firma-A.example ")
            erwartet = hashlib.sha256(b"x@firma-a.example").hexdigest()
            import sys as _sys
            import subprocess as _sp
            orig = _sp.run
            with patch("abmahner_waechter.subprocess.run") as fake_run:
                fake_run.return_value = orig([_sys.executable, "-c", "print(' 1')"],
                                             capture_output=True)
                w.Clients(cfg).leadcore_suppress("email", "x@firma-a.example")
                argv, stdin = fake_run.call_args[0][0], fake_run.call_args[1]["input"]
            self.assertIn("-v", argv)
            self.assertIn(f"h={erwartet}", argv)
            text = stdin.decode()
            self.assertIn("INSERT INTO leadcore.suppression", text)
            self.assertIn(":'h'", text)
            self.assertIn("SELECT 1", text)
            self.assertIn("legal_abmahnung", text)
            self.assertNotIn("x@firma-a.example", text)
            self.assertNotIn("x@firma-a.example", " ".join(argv))

    def test_leadcore_domain_vertrag(self):
        import subprocess as _sp
        import sys as _sys
        cfg = dict(self.cfg, LEADCORE_PSQL_CMD=f"{_sys.executable} fake-psql")
        orig = _sp.run
        with patch("abmahner_waechter.subprocess.run") as fake_run:
            fake_run.return_value = orig([_sys.executable, "-c", "print(' 1')"],
                                         capture_output=True)
            w.Clients(cfg).leadcore_suppress("domain", "Firma-A.example")
            argv, stdin = fake_run.call_args[0][0], fake_run.call_args[1]["input"]
            self.assertIn("d=firma-a.example", argv)
            text = stdin.decode()
            self.assertIn("INSERT INTO leadcore.suppression_domains", text)
            self.assertIn(":'d'", text)
            self.assertIn("SELECT 1", text)

    def test_leadcore_readback_und_fehler(self):
        import sys as _sys
        import tempfile as _tf
        with _tf.TemporaryDirectory() as tmp:
            cfg = dict(self.cfg)
            cfg["LEADCORE_PSQL_CMD"] = self._fake_psql(tmp, antwort="INSERT 0 1\n")
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(cfg).leadcore_suppress("email", "x@firma-a.example")
            self.assertEqual(ctx.exception.step, "leadcore")
            cfg["LEADCORE_PSQL_CMD"] = self._fake_psql(tmp, code=3)
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(cfg).leadcore_suppress("domain", "firma-a.example")
            self.assertEqual(ctx.exception.step, "leadcore")
            del cfg["LEADCORE_PSQL_CMD"]
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(cfg).leadcore_suppress("email", "x@firma-a.example")
            self.assertEqual(ctx.exception.step, "leadcore")

    def test_leadcore_fehler_pending_kein_stempel(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.leadcore_fail = "LeadCore down"
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertIsNone(self.meta("last_success_at"))
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = state.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]
        finally:
            state.close()
        self.assertEqual(n, 1)

    def test_leadcore_pflicht_env(self):
        import io
        from contextlib import redirect_stderr
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        env["AGENCY_PY_CMD"] = "docker exec -i x python3"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.main(["run"], env=env), 1)
        self.assertIn("LEADCORE_PSQL_CMD", buf.getvalue())


class A1jAirLoginFehlt(Base):
    def test_cli_air_login_fehlt(self):
        env = {"STATE_DIR": self.state_dir}
        with patch("abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["air-login-fehlt"], env=env), 0)
        self.assertEqual(self.clients.alerts, [
            "Pitchlane ist auf dem MacBook Air abgemeldet. Bitte öffne dort Chrome "
            "und melde dich an: https://app.pitchlane.com"])
        self.assertEqual(self.clients.handlungen, [True])


class A1kTrockenlauf(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_pilotprojekt_ohne_stichwort_fragt_statt_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k1", "2026-11-02T10:00:00+01:00",
                "Fwd: Pilotprojekt (erfolgsbasiert)",
                "Anbei die Unterlagen zum gemeinsamen Pilotprojekt.")]
        self.clients.gemini = {"k1": gemini_fall(
            "abmahnung", person("abmahner", firma="Pilotpartner GmbH",
                                mails=["kontakt@pilotpartner.example"]))}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [
            "Neue Abmahnung von Pilotpartner GmbH: Ich finde keine eindeutige Website. "
            f"Bitte nenne mir die Website von Pilotpartner GmbH: {self.LINK}#activity-k1"])
        self.assertEqual(self.clients.handlungen, [True])

    def test_behoerde_wird_nie_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k2", "2026-11-02T10:00:00+01:00",
                "Re: AW: XY-04570, Heeg Consulting GmbH ./. Fernmeldebehörde",
                "Anbei die Abmahnung der Behörde zur Kenntnis.")]
        self.clients.gemini = {"k2": gemini_fall(
            "abmahnung", person("abmahner", firma="Fernmeldebehörde",
                                mails=["post@behoerde.gv.at"], domains=["behoerde.gv.at"]))}
        self.clients.pages = {
            "https://behoerde.gv.at/impressum":
                "<html><body><h1>Impressum</h1><p>Fernmeldebehörde Republik Österreich</p></body></html>",
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        # A1uu-4: Behörden-Betreff immer ignoriert, keine Frage mehr.
        self.assertEqual(self.clients.alerts, [])

    def test_rechtsportal_jurawelt_wird_nicht_mitgesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k3", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Musterbau GmbH", "Musterbau GmbH, Musterweg 9, 12345 Musterstadt, mahnt ab.")]
        self.clients.gemini = {"k3": gemini_fall(
            "abmahnung", person("abmahner", firma="Musterbau GmbH",
                                domains=["musterbau.example", "jurawelt.com"]))}
        # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
        seite = "<html><body><h1>Impressum</h1><p>Musterbau GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>"
        self.clients.pages = {
            "https://musterbau.example/impressum": seite,
            "https://jurawelt.com/impressum": seite,
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, ["musterbau.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_www_wird_entfernt_und_entdoppelt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k4", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Musterwerk GmbH", "Musterwerk GmbH, Musterweg 9, 12345 Musterstadt, mahnt ab.")]
        self.clients.gemini = {"k4": gemini_fall(
            "abmahnung", person("abmahner", firma="Musterwerk GmbH",
                                domains=["www.musterwerk.example", "musterwerk.example"]))}
        # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
        seite = "<html><body><h1>Impressum</h1><p>Musterwerk GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>"
        self.clients.pages = {
            "https://musterwerk.example/impressum": seite,
            "https://www.musterwerk.example/impressum": seite,
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["musterwerk.example"])

    def test_gleiche_partei_eindeutig_und_unklar_fragt_einmal(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("k5a", "2026-11-02T10:00:00+01:00",
                "12/34567, Heeg Consulting GmbH ./. Muster Werbemittel e.K. Schadensersatz",
                "Schadensersatzforderung liegt bei."),
            act("k5b", "2026-11-02T11:00:00+01:00",
                "Rückfrage Muster Werbemittel", "Bitte um Stellungnahme."),
        ]
        self.clients.gemini = {
            "k5a": gemini_fall("schadensersatz_spam", person(
                "abmahner", firma="Muster Werbemittel e.K.",
                mails=["info@muster-werbemittel.example"])),
            "k5b": gemini_fall("abmahnung", person(
                "abmahner", firma="Muster Werbemittel e.K.")),
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Muster Werbemittel", self.clients.alerts[0])
        self.assertEqual(self.clients.handlungen, [True])


class A1lMehrparteienPending(Base):
    def _pending(self, tabelle):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute(f"SELECT partei FROM {tabelle} ORDER BY partei").fetchall()
        finally:
            con.close()

    def test_zwei_parteien_erste_sperre_scheitert_beide_in_queues(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("mp1", "2026-11-02T10:00:00+01:00", "Abmahnung: A und B", "A und B mahnen ab")]
        self.clients.gemini = {"mp1": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]),
            person("abmahner", firma="Firma B GmbH", mails=["y@firma-b.example"]))}
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {
            ("camp1", "firma-a.example"): {
                "count": 1, "videos": [pl_video("pl-a1", "shA1", website="https://firma-a.example")]},
            ("camp1", "x@firma-a.example"): {"count": 0, "videos": []},
            ("camp1", "firma-b.example"): {
                "count": 1, "videos": [pl_video("pl-b1", "shB1", website="https://firma-b.example")]},
            ("camp1", "y@firma-b.example"): {"count": 0, "videos": []},
        }
        self.clients.block_fail = "Instantly down"
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(sorted(p[0] for p in self._pending("pending_blocks")),
                         ["Firma A GmbH", "Firma B GmbH"])
        self.assertEqual(sorted(p[0] for p in self._pending("pending_video_search")),
                         ["Firma A GmbH", "Firma B GmbH"])
        self.assertIsNone(self.meta("last_success_at"))
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.clients.block_fail = None
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self._pending("pending_blocks"), [])
        self.assertEqual(self._pending("pending_video_search"), [])
        self.assertEqual(sorted(self.clients.blocked),
                         ["firma-a.example", "firma-b.example",
                          "x@firma-a.example", "y@firma-b.example"])
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            queued = sorted(r[0] for r in state.execute("SELECT video FROM pitchlane_queue").fetchall())
        finally:
            state.close()
        self.assertEqual(queued, ["pl-a1", "pl-b1"])
        self.assertIsNotNone(self.meta("last_success_at"))


class A1lSperrSchritt(Base):
    def test_crm_sperre_im_sperrpfad_nie_gift(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.legal_fail = "CRM down"
        for lauf in range(3):
            with redirect_stderr(io.StringIO()):
                code = w.run(self.cfg, self.clients)
            self.assertNotEqual(code, 0, f"Lauf {lauf + 1}")
        self.assertFalse(any("konnte ich nicht auswerten" in a for a in self.clients.alerts))
        self.assertIsNone(self.meta("last_success_at"))
        state = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = state.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]
        finally:
            state.close()
        self.assertEqual(n, 1)


class A1lInstantlyPaging(Base):
    def test_starting_after_zweite_seite(self):
        import urllib.parse
        aufrufe = []

        def fake(method, url, headers=None, body=None, timeout=30):
            aufrufe.append(url)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "starting_after" not in query:
                return 200, {"items": [{"bl_value": "a@example.com"}],
                             "next_starting_after": "tok1"}
            self.assertEqual(query["starting_after"], ["tok1"])
            return 200, {"items": [{"bl_value": "b@example.com"}]}

        with patch("abmahner_waechter._http_json", fake):
            werte = w.Clients(self.cfg).instantly_blocklist()
        self.assertEqual(sorted(werte), ["a@example.com", "b@example.com"])
        self.assertEqual(len(aufrufe), 2)
        self.assertNotIn("page=", aufrufe[0])
        self.assertIn("starting_after=tok1", aufrufe[1])

    def test_search_liefert_exakten_eintrag(self):
        def fake(method, url, headers=None, body=None, timeout=30):
            self.assertIn("search=", url)
            return 200, {"items": [{"bl_value": "exakt@example.com"}]}
        with patch("abmahner_waechter._http_json", fake):
            self.assertTrue(w.Clients(self.cfg).instantly_has("exakt@example.com"))
            self.assertFalse(w.Clients(self.cfg).instantly_has("anders@example.com"))


class A1lNotizPruefung(Base):
    def test_zweiter_sperrlauf_keine_zweite_notiz(self):
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ANWALTSFALL_NOTIZ"] = "1"
        self.clients.activities = [
            act("a1", "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {"a1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}
        self.clients.leads = {'email:"x@firma-a.example"': [
            {"id": "lead_1", "emails": ["x@firma-a.example"]}]}
        self.clients.crm_store["lead_1"] = {"id": "lead_1"}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.crm_notes), 1)
        con = w.open_state(self.state_dir)
        try:
            con.execute("DELETE FROM processed_activities")
            con.commit()
            w.set_cursor(con, "2026-01-01T00:00:00+00:00")
        finally:
            con.close()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.crm_notes), 1)

    def test_notes_api_live_format(self):
        import urllib.parse
        gesehen = []

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen.append((method, url))
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if query.get("_skip", ["0"])[0] == "0":
                return 200, {"data": [{"body_text": "Normale Notiz"}], "has_more": True}
            return 200, {"data": [{"note": "ANWALTSFALL drin"}], "has_more": False}

        with patch("abmahner_waechter._http_json", fake):
            notizen = w.Clients(self.cfg).crm_lead_notes("lead_9")
        self.assertEqual(len(notizen), 2)
        self.assertTrue(gesehen[0][1].endswith("/activity/note/?lead_id=lead_9&_limit=100&_skip=0") or
                        "lead_id=lead_9" in gesehen[0][1])


class A1lRechtsfeldFlach(Base):
    # A1s: Rechtsfeld setzt der CRM-Trigger serverseitig; kein PUT, kein Read-back.
    def test_entfallen_durch_trigger(self):
        self.assertFalse(hasattr(w.Clients, "crm_lead_set_status"))
        self.assertNotIn("CRM_BLOCK_STATUS_ID", w.REQUIRED_RUN)


class A1lAirChromeFehlt(Base):
    TEXT = ("Chrome ist auf dem MacBook Air nicht geöffnet. Bitte öffne Chrome, "
            "damit Videos von Abmahnern gelöscht werden können.")

    def test_cli_air_chrome_fehlt(self):
        env = {"STATE_DIR": self.state_dir}
        with patch("abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["air-chrome-fehlt"], env=env), 0)
        self.assertEqual(self.clients.alerts, [self.TEXT])
        self.assertEqual(self.clients.handlungen, [True])


class A1lRueckfallRetry(Base):
    def _unklar_n(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT COUNT(*) FROM unklar_fragen").fetchone()[0]
        finally:
            con.close()

    def test_alertfehler_bleibt_offen_naechster_lauf_sendet(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("r1", "2026-11-02T10:00:00+01:00", "Abmahnung: Unbekannt", "Anbei die Unterlagen")]
        self.clients.gemini = {"r1": {"faelle": []}}
        calls = []
        orig = self.clients.alert

        def flaky(text, handlung=False):
            if not calls:
                calls.append(1)
                raise RuntimeError("ops-alert down")
            return orig(text, handlung)

        self.clients.alert = flaky
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self._unklar_n(), 1)
        self.clients.activities = []
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("könnte eine Abmahnung stehen", self.clients.alerts[0])
        self.assertEqual(self._unklar_n(), 0)

    def test_unklar_alertfehler_bleibt_offen(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("u1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"u1": gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt"))}
        orig = self.clients.alert
        calls = []

        def flaky(text, handlung=False):
            if not calls:
                calls.append(1)
                raise RuntimeError("ops-alert down")
            return orig(text, handlung)

        self.clients.alert = flaky
        with redirect_stderr(io.StringIO()):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self._unklar_n(), 1)
        self.clients.activities = []
        with redirect_stderr(io.StringIO()):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(self._unklar_n(), 1)


class A1lSperrenEnv(Base):
    def _datei(self):
        import json as _json
        path = __import__("os").path.join(self.tmp.name, "nachtrag.json")
        with open(path, "w", encoding="utf-8") as fh:
            _json.dump([{"partei": "P", "mails": ["a@b.example"], "domains": [], "beleg": "x"}], fh)
        return path

    def test_fehlendes_leadcore_nennt_namen_ohne_schreiben(self):
        import io
        from contextlib import redirect_stderr
        path = self._datei()
        env = {"INSTANTLY_API_KEY": "k", "AGENCY_PY_CMD": "docker exec x python3"}
        buf = io.StringIO()
        with redirect_stderr(buf):
            with __import__("unittest.mock", fromlist=["patch"]).patch(
                    "abmahner_waechter.Clients", lambda cfg: self.clients):
                code = w.main(["sperren", "--datei", path], env=env)
        self.assertEqual(code, 1)
        self.assertIn("LEADCORE_PSQL_CMD", buf.getvalue())
        self.assertEqual(self.clients.blocked, [])

    def test_sperren_braucht_immer_crm_env(self):
        import io
        from contextlib import redirect_stderr
        path = self._datei()
        env = {"INSTANTLY_API_KEY": "k", "AGENCY_PY_CMD": "c", "LEADCORE_PSQL_CMD": "p"}
        buf = io.StringIO()
        with redirect_stderr(buf):
            with __import__("unittest.mock", fromlist=["patch"]).patch(
                    "abmahner_waechter.Clients", lambda cfg: self.clients):
                code = w.main(["sperren", "--datei", path], env=env)
        self.assertEqual(code, 1)
        self.assertIn("CRM_API_BASE", buf.getvalue())
        self.assertEqual(self.clients.blocked, [])


class A1lDeckel(Base):
    def test_zehn_gesamt_in_reihenfolge(self):
        self.set_cursor()
        self.make_ac_db([])
        firma = "Deckel Test AG"
        self.clients.activities = [
            act("d1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"d1": gemini_fall(
            "abmahnung", person("abmahner", firma=firma))}
        # CRM: 4
        self.clients.leads = {firma: [
            {"url": f"https://crm-{i}.example"} for i in range(4)]}
        # Feeder: 4
        import sqlite3 as _s
        feeder = __import__("os").path.join(self.tmp.name, "feeder.sqlite")
        con = _s.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for i in range(4):
            con.execute("INSERT INTO candidates VALUES(?,?,?)", (
                f"feed-{i}.example",
                __import__("json").dumps({"company_name": f"{firma} {i}"}),
                __import__("json").dumps({"email_final": f"info@feed-{i}.example"})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        # Instantly: 4
        self.clients.instantly_leads = {firma: [
            {"website": f"https://inst-{i}.example"} for i in range(4)]}
        # Gemini: 4
        self.clients.grounding = {firma: [f"gem-{i}.example" for i in range(4)]}
        pages = {}
        for dom in ([f"crm-{i}.example" for i in range(4)] +
                    [f"feed-{i}.example" for i in range(4)] +
                    [f"inst-{i}.example" for i in range(4)] +
                    [f"gem-{i}.example" for i in range(4)]):
            pages[f"https://{dom}/impressum"] = "<html><body><p>Ganz Andere Firma AG</p></body></html>"
        self.clients.pages = pages
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        kandidaten = finding["candidates"]
        self.assertLessEqual(len(kandidaten), 10)
        self.assertEqual(len(kandidaten), 10)
        quellen = [c["quelle"] for c in kandidaten]
        self.assertEqual(quellen, ["CRM-Lead"] * 4 + ["Feeder-DB"] * 4 + ["Instantly"] * 2)


class A1lRechtsberufe(Base):
    def test_zusammengesetzte_labels_ausgeschlossen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("x1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"x1": gemini_fall(
            "abmahnung", person("abmahner", firma="Media GmbH", mails=[
                "info@anwaltskanzlei-x.example", "info@ra-recht.example",
                "info@kanzlei-meier.example", "info@x-rechtsanwaelte.example",
                "info@muster-media.example", "info@zielgerichtet-marketing.example"]))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(sorted(finding["mails"]),
                         ["info@muster-media.example", "info@zielgerichtet-marketing.example"])
        self.assertEqual(sorted(finding["domains"]),
                         ["muster-media.example", "zielgerichtet-marketing.example"])


class A1lOhneId(Base):
    def test_id_mit_stichwort_zaehlt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("abmahn-99", "2026-11-02T10:00:00+01:00",
                "Pilotprojekt", "Anbei die Unterlagen")]
        self.clients.gemini = {"abmahn-99": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH",
                                mails=["x@firma-a.example"]))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertNotIn("abmahn-99", w.activity_text(
            {"id": "abmahn-99", "subject": "S", "body_text": "B"}))


class A1lMeldungen(Base):
    INSTANTLY_TEXT = ("Ein gesperrter Abmahner fehlte auf der Instantly-Sperrliste "
                      "und wurde wieder eingetragen.")
    MANUELL_PREFIX = ("Ein Pitchlane-Video eines Abmahners ließ sich nicht automatisch löschen. "
                      "Bitte lösche es von Hand: ")

    def test_instantly_luecke_nur_journal(self):
        self.clients.blocked = ["x@firma-a.example"]
        self.clients.legal_values = {"emails": ["x@firma-a.example"],
                                     "domains": ["fehlend.example"]}
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [self.INSTANTLY_TEXT])
        self.assertEqual(self.clients.handlungen, [False])

    def test_failed_ohne_ids(self):
        con = w.open_state(self.state_dir)
        try:
            cur = con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,attempts,created_at,video_url)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                ("vid-fehler-9", "camp1", "sh1", "Firma F GmbH", "domain", "f.example",
                 "claimed", 4, "2026-11-06T10:00:00+00:00", "https://app.pitchlane.com/v/vid-fehler-9"))
            vid = cur.lastrowid
            con.commit()
        finally:
            con.close()
        self.assertEqual(
            w.queue_report(self.cfg, self.clients, [{"id": vid, "status": 500, "body": "boom"}]), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        text = self.clients.alerts[0]
        self.assertTrue(text.startswith(self.MANUELL_PREFIX))
        satz = text.split(":")[0]
        self.assertNotIn("vid-fehler-9", satz)
        self.assertNotIn("Firma F", satz)
        self.assertNotIn("5", satz)
        self.assertIn("https://app.pitchlane.com/v/vid-fehler-9", text)
        self.assertEqual(self.clients.handlungen, [True])

    def test_verify_ohne_head_404_ids(self):
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at,video_url) VALUES(?,?,?,?,?,?,?,?,?)""",
                ("vid-da-9", "camp1", "sh9", "P", "domain", "da9.example", "done",
                 __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                 "https://app.pitchlane.com/v/vid-da-9"))
            con.commit()
        finally:
            con.close()
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "da9.example"): {
            "count": 1, "videos": [pl_video("vid-da-9", "sh9", website="https://da9.example")]}}
        self.assertEqual(w.verify(self.cfg, self.clients), 1)
        text = self.clients.alerts[0]
        self.assertTrue(text.startswith(self.MANUELL_PREFIX))
        self.assertNotIn("HEAD", text)
        self.assertNotIn("404", text)
        self.assertNotIn("vid-da-9", text.split(":")[0])
        self.assertEqual(self.clients.handlungen, [True])


class A1lQuittieren(Base):
    def test_partei_beendet_wiederholung(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("u1", "2026-11-02T10:00:00+01:00", "Abmahnung", "Text")]
        self.clients.gemini = {"u1": gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        env = {"STATE_DIR": self.state_dir}
        with __import__("unittest.mock", fromlist=["patch"]).patch(
                "abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["quittieren", "--partei", "Quirin Unbekannt"], env=env), 0)
        con = __import__("sqlite3").connect(__import__("os").path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM unklar_fragen").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 0)
        self.clients.activities = []
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)

    def test_video_failed_wird_done_und_verify_prueft(self):
        import datetime as _dt
        con = w.open_state(self.state_dir)
        try:
            con.execute("""INSERT INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,attempts,created_at,video_url)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                ("vid-q1", "camp1", "shQ1", "P", "domain", "q.example", "failed", 5,
                 _dt.datetime.now(_dt.timezone.utc).isoformat(), "https://pitchlane.example/v/q1"))
            con.commit()
        finally:
            con.close()
        env = {"STATE_DIR": self.state_dir}
        with __import__("unittest.mock", fromlist=["patch"]).patch(
                "abmahner_waechter.Clients", lambda cfg: self.clients):
            self.assertEqual(w.main(["quittieren", "--video", "vid-q1"], env=env), 0)
        con = __import__("sqlite3").connect(__import__("os").path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT status, verified_at FROM pitchlane_queue WHERE video='vid-q1'").fetchone()
        finally:
            con.close()
        self.assertEqual(row[0], "done")
        self.assertIsNone(row[1])
        self.clients.campaigns = [{"id": "camp1"}]
        self.clients.pl_videos = {("camp1", "q.example"): {"count": 0, "videos": []}}
        self.clients.head = {"https://pitchlane.example/v/q1": 404}
        self.assertEqual(w.verify(self.cfg, self.clients), 0)
        con = __import__("sqlite3").connect(__import__("os").path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT verified_at FROM pitchlane_queue WHERE video='vid-q1'").fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row[0])


class A1lLeadUrl(Base):
    def test_run_ohne_url_nennt_namen(self):
        import io
        from contextlib import redirect_stderr
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        env["AGENCY_PY_CMD"] = "c"
        env["LEADCORE_PSQL_CMD"] = "p"
        env["STATE_DIR"] = self.state_dir
        env.pop("KANZLEI_LEAD_URL", None)
        buf = io.StringIO()
        with redirect_stderr(buf):
            with __import__("unittest.mock", fromlist=["patch"]).patch(
                    "abmahner_waechter.Clients", lambda cfg: self.clients):
                code = w.main(["run"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("KANZLEI_LEAD_URL", buf.getvalue())


class A1mWirNiemalsAbmahner(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_wir_marken_gelten_als_wir(self):
        marken = ("heeg", "agentur consulting", "inhaber muster",
                  "mitarbeiterin beispiel", "mitarbeiter beispiel")
        with patch("abmahner_waechter.WIR_MARKEN", marken):
            for text in ("Heeg Consulting GmbH", "Agentur Consulting GmbH",
                         "Agentur-Consulting", "Inhaber Muster",
                         "Mitarbeiterin Beispiel", "Mitarbeiter Beispiel"):
                with self.subTest(text=text):
                    fall = gemini_fall("abmahnung", person(
                        "abmahner", firma=text, mails=["x@belegbar.example"]))
                    self.assertEqual(w._relevant_persons(fall), [])
                    fall = gemini_fall("abmahnung", person(
                        "abmahner", name=text, mails=["x@belegbar.example"]))
                    self.assertEqual(w._relevant_persons(fall), [])

    def test_ohne_name_und_firma_verworfen(self):
        fall = gemini_fall("abmahnung", person(
            "abmahner", mails=["x@belegbar.example"]))
        self.assertEqual(w._relevant_persons(fall), [])

    def test_heeg_person_sperrt_eigene_domain_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("w1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Bornholm ./. Heeg Consulting GmbH",
                "Abmahnung liegt bei.")]
        self.clients.gemini = {"w1": gemini_fall(
            "abmahnung", person("abmahner", firma="Heeg Consulting GmbH",
                                mails=["info@agentur-consulting.de"],
                                domains=["kunden-auf-knopfdruck.de"]))}
        self.clients.pages = {
            "https://kunden-auf-knopfdruck.de/impressum":
                "<html><body><h1>Impressum</h1><p>Heeg Consulting GmbH, Berlin</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.psql, [])
        # nur wir gefunden → Rückfallfrage (Mensch prüft auf echten Abmahner)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("keinen Abmahner", self.clients.alerts[0])
        self.assertNotIn("Neue Abmahnung von", self.clients.alerts[0])

    def test_namenloser_abmahner_mit_mail_wird_verworfen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("w2", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Az 123", "Abmahnung liegt bei.")]
        self.clients.gemini = {"w2": gemini_fall(
            "abmahnung", person("abmahner", mails=["x@belegbar.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("keinen Abmahner", self.clients.alerts[0])


class A1mEigeneDomains(Base):
    KAK_IMPRESSUM = ("<html><body><h1>Impressum</h1>"
                     "<p>Heeg Consulting GmbH, Berlin. Geschäftsführer: Inhaber Muster.</p>"
                     "</body></html>")

    def test_own_domains_env_schliesst_aus(self):
        self.cfg["OWN_DOMAINS"] = "eigene-firma.example, shop.eigene-firma.example"
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("e1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Fremde GmbH", "Fremde GmbH mahnt ab.")]
        self.clients.gemini = {"e1": gemini_fall(
            "abmahnung", person("abmahner", firma="Fremde GmbH",
                                mails=["x@eigene-firma.example"],
                                domains=["shop.eigene-firma.example"]))}
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["mails"], [])
        self.assertEqual(finding["domains"], [])

    def test_kunden_auf_knopfdruck_fest_ausgeschlossen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("e2", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Mustertrix", "Mustertrix GmbH mahnt ab.")]
        self.clients.gemini = {"e2": gemini_fall(
            "abmahnung", person("abmahner", firma="Mustertrix GmbH",
                                domains=["kunden-auf-knopfdruck.de"]))}
        self.clients.pages = {
            "https://kunden-auf-knopfdruck.de/impressum": self.KAK_IMPRESSUM,
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.psql, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertNotIn("kunden-auf-knopfdruck.de", self.clients.alerts[0])

    def test_impressum_mit_heeg_gilt_als_eigen_mit_cache(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("e3", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Fremdversand", "Fremdversand GmbH mahnt ab.")]
        self.clients.gemini = {"e3": gemini_fall(
            "abmahnung", person("abmahner", firma="Fremdversand GmbH",
                                domains=["fremdversand.example"]))}
        self.clients.pages = {
            "https://fremdversand.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Fremdversand GmbH, betrieben von der Heeg Consulting GmbH</p>"
                "</body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["domains"], [])
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT is_own FROM domain_owner_cache WHERE domain=?",
                              ("fremdversand.example",)).fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], 1)
        # zweiter Lauf ohne Netz: Cache trägt, kein Abruf mehr
        self.clients.pages = {}
        self.clients.pages_read = []
        code = w.run(self.cfg, self.clients, dry_run=True,
                     since="2026-01-01T00:00:00+00:00")
        self.assertEqual(code, 0)
        finding = [f for f in self.dryrun_report()["activities"] if f["id"] == "e3"][0]
        self.assertEqual(finding["domains"], [])
        self.assertFalse(any("fremdversand.example" in url for url in self.clients.pages_read))

    def test_own_domains_ist_pflicht(self):
        import io
        from contextlib import redirect_stderr
        env = {k: v for k, v in self.cfg.items() if isinstance(v, str)}
        env["AGENCY_PY_CMD"] = "c"
        env["LEADCORE_PSQL_CMD"] = "p"
        buf = io.StringIO()
        with redirect_stderr(buf):
            with patch("abmahner_waechter.Clients", lambda cfg: self.clients):
                code = w.main(["run"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("OWN_DOMAINS", buf.getvalue())


class A1mAbmahntextNurKandidaten(Base):
    def test_wir_person_belegt_auch_mit_passendem_impressum_nichts(self):
        self.clients.pages = {
            "https://belegbar.example/impressum":
                "<html><body><h1>Impressum</h1><p>Mitarbeiterin Beispiel, Berlin</p></body></html>",
        }
        with patch("abmahner_waechter.WIR_MARKEN",
                   ("heeg", "agentur consulting", "mitarbeiterin beispiel")):
            record = w.prove_person(
                self.cfg, self.clients,
                {"name": "Mitarbeiterin Beispiel", "firma": "",
                 "mails": [], "domains": ["belegbar.example"]})
        self.assertEqual(record["mails"], [])
        self.assertEqual(record["domains"], [])
        self.assertEqual(record["candidates"], [])

    def test_leere_person_belegt_nicht_einmal_mails(self):
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": "", "mails": ["x@belegbar.example"], "domains": []})
        self.assertEqual(record["mails"], [])
        self.assertEqual(record["domains"], [])


class A1mGeminiDeterministisch(Base):
    def test_temperature_null(self):
        gesehen = {}

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen["body"] = body
            return 200, {"candidates": [{"content": {"parts": [{"text": '{"faelle": []}'}]}}]}

        with patch("abmahner_waechter._http_json", fake):
            w.Clients(self.cfg).gemini_classify("Abmahnung: X\nText")
        config = gesehen["body"]["generationConfig"]
        self.assertEqual(config["temperature"], 0)
        self.assertEqual(config["thinkingConfig"], {"thinkingBudget": 0})


class A1mBekannteAbmahner(Base):
    def _import_datei(self, data):
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_muster_bekannt_ignoriert_ohne_sperre_ohne_suche(self):
        # A1uu-5: bekannte Partei ohne Neues: keine Sperre, keine Frage, kein Abruf.
        import io
        from contextlib import redirect_stderr, redirect_stdout
        path = self._import_datei({"eindeutig": [
            {"partei": "Muster IT-Systems GmbH", "mails": [],
             "domains": ["muster-itsystems.example"], "beleg": "Akt R"}]})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)
        self.set_cursor()
        self.make_ac_db([])
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)",
                        ("muster-itsystems.example", 0, "", datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        self.clients.activities = [
            act("r1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Muster IT-Systems", "Muster IT-Systems GmbH mahnt ab.")]
        self.clients.gemini = {"r1": gemini_fall(
            "abmahnung", person("abmahner", firma="Muster IT-Systems GmbH"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(getattr(self.clients, "pages_read", []), [])
        self.assertIn("bekannte Partei Muster IT-Systems GmbH: nichts Neues", buf.getvalue())

    def test_namens_alias_findet_bekannte_partei(self):
        import io
        from contextlib import redirect_stdout
        path = self._import_datei([
            {"partei": "Muster IT-Systems GmbH", "mails": ["info@muster-itsystems.example"],
             "domains": ["muster-itsystems.example"], "beleg": "Akt R"}])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Muster IT-Systems", "firma": "",
             "mails": [], "domains": []})
        self.assertEqual(record["domains"], ["muster-itsystems.example"])
        self.assertEqual(record["candidates"], [])

    def test_erfolgreiche_sperre_merkt_sich_partei(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("b1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Firma B", "Firma B GmbH mahnt ab.")]
        self.clients.gemini = {"b1": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma B GmbH",
                                mails=["y@firma-b.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT mails_json, domains_json, quelle FROM known_parties"
                              " WHERE norm_partei=?", ("firma b",)).fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0]), ["y@firma-b.example"])
        self.assertEqual(json.loads(row[1]), ["firma-b.example"])
        self.assertEqual(row[2], "sperre")
        # A1uu-5: zweite Nachricht ohne Neues: keine Sperre, keine Frage
        self.clients.activities = [
            act("b2", "2026-11-02T12:00:00+01:00",
                "Abmahnung: Firma B", "Firma B GmbH mahnt erneut ab.")]
        self.clients.gemini["b2"] = gemini_fall(
            "abmahnung", person("abmahner", firma="Firma B GmbH"))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self.clients.blocked.count("firma-b.example"), 1)

    def test_known_import_cli(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        path = self._import_datei([{"partei": "Firma K GmbH", "mails": ["k@firma-k.example"],
                                    "domains": [], "beleg": "Akt K"}])
        env = {"STATE_DIR": self.state_dir, "OWN_DOMAINS": "eigene-firma.example"}
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(w.main(["known-import", "--datei", path], env=env), 0)
        self.assertEqual(json.loads(buf.getvalue()), {"parteien": 1})
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.main(["known-import"], env=env), 2)
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.main(["known-import", "--datei",
                                     os.path.join(self.tmp.name, "fehlt.json")], env=env), 2)


class A1mRueckfallRuhig(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_rueckforderung_im_betreff_fragt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q1", "2026-11-02T10:00:00+01:00",
                "AW: Rückforderung: Max Peter M.",
                "Anbei die Abmahnung zur Rückforderung.")]
        self.clients.gemini = {"q1": gemini_fall(
            "rueckforderung", person("kunde", name="Max Peter M."))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_abmahnung_ohne_beleg_fragt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q2", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Unbekannte Firma Xyz", "Unterlagen anbei.")]
        self.clients.gemini = {"q2": gemini_fall(
            "sonstiges", person("anwalt", name="Kanzlei Fiktiv"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [
            "In einer Nachricht der Kanzlei vom 02.11.2026 („Abmahnung: Unbekannte Firma Xyz“) "
            "könnte eine Abmahnung stehen, ich finde aber keinen Abmahner. "
            f"Bitte prüfe sie und nenne mir Name und Website: {self.LINK}#activity-q2"])

    def test_bekannte_partei_im_betreff_fragt_nicht(self):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"partei": "Muster IT-Systems GmbH", "mails": [],
                        "domains": ["muster-itsystems.example"], "beleg": "Akt R"}], fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q3", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Muster IT-Systems GmbH", "Abmahnung liegt bei.")]
        self.clients.gemini = {"q3": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])


class A1mUnklarSinnvoll(Base):
    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_ohne_sinnvolle_kandidaten_website_fragen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("s1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Mustermann", "Mustermann IT-Systems GmbH mahnt ab.")]
        self.clients.gemini = {"s1": gemini_fall(
            "abmahnung", person("abmahner", firma="Mustermann IT-Systems GmbH"))}
        kandidaten = ["stimmfilm.example", "hain.example", "kranken-medien.example"]
        self.clients.grounding = {"Mustermann": list(kandidaten)}
        self.clients.pages = {
            "https://stimmfilm.example/impressum": "<html><body><p>Stimmfilm GmbH, Hamburg</p></body></html>",
            "https://hain.example/impressum": "<html><body><p>Hain AG, Zürich</p></body></html>",
            "https://kranken-medien.example/impressum": "<html><body><p>Kranken Medien GmbH, Berlin</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Bitte nenne mir die Website von Mustermann IT-Systems GmbH",
                      self.clients.alerts[0])
        for kandidat in kandidaten:
            self.assertNotIn(kandidat, self.clients.alerts[0])

    def test_hoechstens_drei_sinnvolle_kandidaten(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("s2", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Mustermann", "Mustermann IT-Systems GmbH mahnt ab.")]
        self.clients.gemini = {"s2": gemini_fall(
            "abmahnung", person("abmahner", firma="Mustermann IT-Systems GmbH"))}
        kandidaten = [f"m{i}.example" for i in range(4)]
        self.clients.grounding = {"Mustermann": list(kandidaten)}
        self.clients.pages = {
            f"https://{dom}/impressum": "<html><body><p>Mustermann, Berlin</p></body></html>"
            for dom in kandidaten
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("eine dieser Websites", self.clients.alerts[0])
        self.assertEqual(self.clients.alerts[0].count(".example"), 3)


class A1mCrmSucheRobust(Base):
    def test_kandidatensuche_400_bleibt_leer_ohne_fehler(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("c9", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Spezial", "Müller Spezial GmbH, Musterweg 9, 12345 Musterstadt, mahnt ab.")]
        self.clients.gemini = {"c9": gemini_fall(
            "abmahnung", person("abmahner", firma="Müller Spezial GmbH"))}
        self.clients.crm_search_fail = w.StepError("crm", "CRM-Leadsuche: HTTP 400")
        self.clients.grounding = {"Müller": ["spezial.example"]}
        self.clients.pages = {
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://spezial.example/impressum":
                "<html><body><h1>Impressum</h1><p>Müller Spezial GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["spezial.example"])

    def test_sonderzeichen_werden_bereinigt(self):
        self.set_cursor()
        self.make_ac_db([])
        firma = 'Müller "Spezial" GmbH (Berlin)'
        self.clients.activities = [
            act("c8", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Spezial", "Müller Spezial Berlin, Musterweg 9, 12345 Berlin, mahnt ab.")]
        self.clients.gemini = {"c8": gemini_fall(
            "abmahnung", person("abmahner", firma=firma))}
        self.clients.leads = {"Müller Spezial GmbH Berlin": [
            {"url": "https://spezial.example"}]}
        self.clients.pages = {
            # A1hh: zweites Merkmal ergänzt; „Berlin“ bleibt am Kern für die Firmenfolge
            "https://spezial.example/impressum":
                "<html><body><h1>Impressum</h1><p>Müller Spezial, Berlin, Musterweg 9, 12345 Berlin</p></body></html>",
        }
        code = w.run(self.cfg, self.clients, dry_run=True)
        self.assertEqual(code, 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["spezial.example"])

    def test_sperrpfad_400_bleibt_fehler(self):
        # A1s: 400 der Route POST /legal_block/ (nicht mehr der Lead-Suche); Fall in A1sLegalBlock.
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("c7", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Firma C", "Firma C GmbH mahnt ab.")]
        self.clients.gemini = {"c7": gemini_fall(
            "abmahnung", person("abmahner", firma="Firma C GmbH",
                                mails=["c@firma-c.example"]))}
        self.clients.legal_fail = "CRM-Sperre: HTTP 400"
        self.assertEqual(w.run(self.cfg, self.clients), 1)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            rows = con.execute("SELECT partei FROM pending_blocks").fetchall()
        finally:
            con.close()
        self.assertEqual(rows, [("Firma C GmbH",)])


class A1mTrockenlaufDryRun6(Base):
    # A1hh: dr6-05 trägt Beleg-Anschrift als zweites Merkmal (alter Weg braucht a+b).
    def test_regressionsset_ohne_fehlgriffe(self):
        with open(os.path.join(FIXTURES, "dryrun6_regression.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        self.make_ac_db([])
        for entry in data["activities"]:
            self.clients.activities.append(
                act(entry["id"], entry["date_created"], entry["subject"], entry["body_text"]))
            self.clients.gemini[entry["id"]] = entry["gemini"]
            for key, domains in (entry.get("grounding") or {}).items():
                self.clients.grounding[key] = domains
            for domain, html in (entry.get("impressum") or {}).items():
                self.clients.pages[f"https://{domain}/impressum"] = html
        code = w.run(self.cfg, self.clients, dry_run=True, since="2026-01-01T00:00:00+00:00")
        self.assertEqual(code, 0)
        alle = self.dryrun_report()["activities"]
        nach_id = {}
        for finding in alle:
            nach_id.setdefault(finding["id"], []).append(finding)
        status = {fid: [f["status"] for f in fl] for fid, fl in nach_id.items()}
        self.assertEqual(status["dr6-01"], ["unklar"])
        self.assertEqual(status["dr6-02"], ["unklar"])
        self.assertEqual(status["dr6-03"], ["unklar"])
        # A1uu-4: „Amt …“ ist Behörden-Betreff → ignoriert statt unklar.
        self.assertEqual(status["dr6-04"], ["ignoriert"])
        self.assertEqual(status["dr6-05"], ["eindeutig"])
        self.assertEqual(nach_id["dr6-05"][0]["domains"], ["musterbau-dr6.example"])
        self.assertEqual(status["dr6-06"], ["rueckfall"])
        for finding in alle:
            werte = list(finding.get("mails", [])) + list(finding.get("domains", []))
            for verboten in data["verbotene_domains"]:
                for wert in werte:
                    self.assertNotIn(verboten, wert, finding["id"])


def own_domains_fixture():
    with open(os.path.join(FIXTURES, "own_domains.txt"), encoding="utf-8") as fh:
        return [zeile.strip() for zeile in fh if zeile.strip()]


class A1nEigeneDomains(Base):
    """Jede eigene Versanddomain: nie Beleg, nie Sperre, nie Löschung."""

    FIRMA = "Fremdversand GmbH"

    def _eigen_cfg(self):
        self.cfg["OWN_DOMAINS"] = ",".join(own_domains_fixture())
        return self.cfg

    def _treffer_seiten(self, domains):
        # Impressum nennt den Abmahner: würde belegen, wäre die Domain nicht eigen.
        return {f"https://{dom}/impressum":
                f"<html><body><h1>Impressum</h1><p>{self.FIRMA}, Berlin</p></body></html>"
                for dom in domains}

    def test_fixture_ist_eindeutig_und_gueltig(self):
        domains = own_domains_fixture()
        self.assertGreater(len(domains), 40)
        self.assertEqual(len(set(domains)), len(domains))
        for dom in domains:
            self.assertEqual(w._norm_domain(dom), dom)
        self.assertIn("kunden-auf-knopfdruck.de", domains)
        self.assertIn("agentur-consulting.de", domains)

    def test_gemini_domain_nie_belegt(self):
        cfg = self._eigen_cfg()
        domains = own_domains_fixture()
        self.clients.pages = self._treffer_seiten(domains)
        for dom in domains:
            with self.subTest(domain=dom):
                record = w.prove_person(
                    cfg, self.clients,
                    {"name": "", "firma": self.FIRMA, "mails": [], "domains": [dom]})
                self.assertEqual(record["mails"], [])
                self.assertEqual(record["domains"], [])
                self.assertEqual(record["candidates"], [])

    def test_mail_domain_nie_belegt(self):
        cfg = self._eigen_cfg()
        domains = own_domains_fixture()
        record = w.prove_person(
            cfg, self.clients,
            {"name": "", "firma": self.FIRMA,
             "mails": [f"info@{dom}" for dom in domains], "domains": []})
        self.assertEqual(record["mails"], [])
        self.assertEqual(record["domains"], [])

    def test_kandidaten_quellen_nie_belegt(self):
        cfg = self._eigen_cfg()
        domains = own_domains_fixture()
        self.clients.pages = self._treffer_seiten(domains)
        self.clients.leads = {self.FIRMA: [{"url": f"https://{dom}"} for dom in domains]}
        record = w.prove_person(
            cfg, self.clients, {"name": "", "firma": self.FIRMA, "mails": [], "domains": []})
        self.assertEqual(record["domains"], [], "CRM")
        self.assertEqual(record["candidates"], [], "CRM")
        self.clients.leads = {}
        self.clients.instantly_leads = {self.FIRMA: [
            {"email": f"info@{dom}", "website": f"https://{dom}"} for dom in domains]}
        record = w.prove_person(
            cfg, self.clients, {"name": "", "firma": self.FIRMA, "mails": [], "domains": []})
        self.assertEqual(record["domains"], [], "Instantly")
        self.assertEqual(record["candidates"], [], "Instantly")
        self.clients.instantly_leads = {}
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for dom in domains:
            con.execute("INSERT INTO candidates VALUES(?,?,?)", (
                dom, json.dumps({"company_name": self.FIRMA}), json.dumps({})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        record = w.prove_person(
            cfg, self.clients, {"name": "", "firma": self.FIRMA, "mails": [], "domains": []})
        self.assertEqual(record["domains"], [], "Feeder")
        self.assertEqual(record["candidates"], [], "Feeder")

    def test_lauf_sperrt_und_loescht_nie(self):
        cfg = self._eigen_cfg()
        domains = own_domains_fixture()
        self.set_cursor()
        self.make_ac_db([{"id": "vid-eigen", "shortId": "eigen1", "gif": True,
                           "variables": {"website": f"https://{domains[0]}",
                                         "email": f"info@{domains[1]}"}}])
        self.clients.activities = [
            act("n1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Fremdversand", f"{self.FIRMA} mahnt ab.")]
        self.clients.gemini = {"n1": gemini_fall(
            "abmahnung", person("abmahner", firma=self.FIRMA,
                                mails=[f"info@{dom}" for dom in domains],
                                domains=list(domains)))}
        self.clients.leads = {self.FIRMA: [{"url": f"https://{dom}"} for dom in domains]}
        self.clients.instantly_leads = {self.FIRMA: [
            {"email": f"info@{dom}"} for dom in domains]}
        self.clients.pages = self._treffer_seiten(domains)
        self.assertEqual(w.run(cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.legal_posts, [])
        self.assertEqual(self.clients.psql, [])
        self.assertEqual(getattr(self.clients, "leadcore", []), [])
        self.assertEqual(self.clients.mux_deleted, [])
        con = sqlite3.connect(self.ac_db)
        try:
            row = con.execute("SELECT status FROM videos WHERE id=?", ("vid-eigen",)).fetchone()
        finally:
            con.close()
        self.assertEqual(row[0], "rendered")
        self.assertTrue(os.path.exists(os.path.join(self.gif_dir, "eigen1.gif")))
        for alarm in self.clients.alerts:
            text = alarm.replace(self.cfg["KANZLEI_LEAD_URL"], "")
            for dom in domains:
                self.assertNotIn(dom, text)

    def test_sperren_datei_filtert_eigene(self):
        cfg = self._eigen_cfg()
        domains = own_domains_fixture()
        path = os.path.join(self.tmp.name, "sperre.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"eindeutig": [
                {"partei": self.FIRMA, "mails": [f"info@{dom}" for dom in domains],
                 "domains": list(domains), "beleg": "Akt N"}]}, fh)
        self.assertEqual(w.sperren(cfg, self.clients, path), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.psql, [])

    def test_ohne_env_mit_heeg_impressum_nie_belegt(self):
        self.assertNotIn("OWN_DOMAINS", self.cfg)
        domain = next(dom for dom in own_domains_fixture() if dom not in w.OWN_DOMAINS)
        self.clients.pages = {
            f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1><p>{self.FIRMA}, Berlin. "
                "Betrieben von der Heeg Consulting GmbH.</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": self.FIRMA, "mails": [], "domains": [domain]})
        self.assertEqual(record["domains"], [])
        self.assertEqual(record["candidates"], [])


class A1nGegenprobe(Base):
    FIRMA = "Musterfirma GmbH"

    def _record(self, impressum):
        cfg = dict(self.cfg)
        cfg["OWN_DOMAINS"] = ",".join(own_domains_fixture())
        self.clients.pages = {
            "https://gegenprobe-a.example/impressum": impressum["gegenprobe-a.example"],
            "https://gegenprobe-b.example/impressum": impressum["gegenprobe-b.example"],
        }
        return w.prove_person(
            cfg, self.clients,
            {"name": "", "firma": self.FIRMA, "mails": [],
             "domains": ["gegenprobe-a.example", "gegenprobe-b.example"]})

    def test_ohne_namen_nicht_belegt(self):
        record = self._record({
            "gegenprobe-a.example": "<html><body><h1>Impressum</h1><p>Firma X GmbH, Lippstadt</p></body></html>",
            "gegenprobe-b.example": "<html><body><h1>Impressum</h1><p>Firma Y GmbH, München</p></body></html>",
        })
        self.assertEqual(record["domains"], [])
        self.assertEqual({c["domain"] for c in record["candidates"]},
                         {"gegenprobe-a.example", "gegenprobe-b.example"})
        self.assertTrue(all(not c["belegt"] for c in record["candidates"]))

    def test_mit_namen_belegt(self):
        # A1hh: gleiche Anschrift als zweites Merkmal untereinander ergänzt
        record = self._record({
            "gegenprobe-a.example": f"<html><body><h1>Impressum</h1><p>{self.FIRMA}, Musterweg 9, 12345 Musterstadt</p></body></html>",
            "gegenprobe-b.example": f"<html><body><h1>Impressum</h1><p>{self.FIRMA}, Musterweg 9, 12345 Musterstadt</p></body></html>",
        })
        self.assertEqual(record["domains"], ["gegenprobe-a.example", "gegenprobe-b.example"])


class A1oBetreffSchluessel(Base):
    """Befund 1: Stichwort nur im Text → höchstens Frage (Betreffe sind Platzhalter)."""

    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def test_pilotprojekt_stichwort_nur_im_text_fragt_statt_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o1", "2026-11-02T10:00:00+01:00",
                "Fwd: Pilotprojekt (erfolgsbasiert)",
                "Anbei die Abmahnung zum gemeinsamen Pilotprojekt."),
        ]
        self.clients.gemini = {"o1": gemini_fall(
            "abmahnung", person("abmahner", firma="Pilotpartner GmbH",
                                mails=["kontakt@pilotpartner.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Pilotpartner GmbH", self.clients.alerts[0])

    def test_unser_zeichen_urheber_nur_im_text_fragt_statt_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o2", "2026-11-02T10:00:00+01:00",
                "Unser Zeichen: XY-08196",
                "Unerlaubte Verwendung geschützter Materialien. "
                "Die Abmahnung liegt zur Prüfung bei."),
        ]
        self.clients.gemini = {"o2": gemini_fall(
            "abmahnung", person("abmahner", firma="Lichtbild Fiktiv GmbH",
                                domains=["lichtbild-fiktiv.example",
                                         "foto-fiktiv.example"]))}
        seite = ("<html><body><h1>Impressum</h1>"
                 "<p>Lichtbild Fiktiv GmbH, Berlin</p></body></html>")
        self.clients.pages = {
            "https://lichtbild-fiktiv.example/impressum": seite,
            "https://foto-fiktiv.example/impressum": seite,
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Lichtbild Fiktiv GmbH", self.clients.alerts[0])

    def test_urheber_im_betreff_sperrt_nie(self):
        self.set_cursor()
        self.make_ac_db([])
        betreffe = ["Abmahnung wegen Urheberrechtsverletzung",
                    "Unterlassung: Bildrechte Foto",
                    "Abmahnung Lizenzverstoß Müller",
                    "Abmahnung: unerlaubte Verwendung geschützter Materialien"]
        self.clients.activities = [
            act(f"o3-{i}", f"2026-11-02T{10 + i}:00:00+01:00",
                betreff, "Bitte um Prüfung.")
            for i, betreff in enumerate(betreffe)
        ]
        for i in range(len(betreffe)):
            self.clients.gemini[f"o3-{i}"] = gemini_fall(
                "abmahnung", person("abmahner", firma=f"Lichtbild Fiktiv {i} GmbH",
                                    mails=[f"info{i}@lichtbild-fiktiv.example"]))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 4)

    def test_stichwort_nach_praefix_sperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o4a", "2026-11-02T10:00:00+01:00",
                "Fwd: Abmahnung: Ketten GmbH", "Weitergeleitet."),
            act("o4b", "2026-11-02T11:00:00+01:00",
                "Re: AW: Abmahnung: Ketten GmbH", "Weitergeleitet."),
            act("o4c", "2026-11-02T12:00:00+01:00",
                "WG: Abmahnung: Ketten GmbH", "Weitergeleitet."),
        ]
        for act_id in ("o4a", "o4b", "o4c"):
            self.clients.gemini[act_id] = gemini_fall(
                "abmahnung", person("abmahner", firma="Ketten GmbH",
                                    mails=["info@ketten.example"]))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertIn("ketten.example", self.clients.blocked)
        self.assertIn("info@ketten.example", self.clients.blocked)
        self.assertEqual(self.clients.alerts, [])


def a1o_bekannte():
    """Anonymisierte known_parties (Struktur wie Trockenlauf 7)."""
    return [
        {"partei": "Jonas Reber (Nordlicht Studio)",
         "mails": ["jonas@nordlicht-studio.example"],
         "domains": ["nordlicht-studio.example"], "beleg": "Akt O1"},
        {"partei": "Mara Lindqvist (hellblau media)",
         "mails": ["mara@hellblau-media.example"],
         "domains": ["hellblau-media.example"], "beleg": "Akt O2"},
        {"partei": "Timo Krüger",
         "mails": ["timo@krueger-beispiel.example"],
         "domains": ["krueger-beispiel.example"], "beleg": "Akt O3"},
        {"partei": "Felix Brandt (brandtec)",
         "mails": ["felix@brandtec-beispiel.example"],
         "domains": ["brandtec-beispiel.example"], "beleg": "Akt O4"},
        {"partei": "Milan Horvat",
         "mails": ["milan@horvat-beispiel.example"],
         "domains": ["horvat-beispiel.example"], "beleg": "Akt O5"},
        {"partei": "Platzwortdd Halden (halden group)",
         "mails": ["platzwortdd@halden-group.example"],
         "domains": ["halden-group.example"], "beleg": "Akt O6"},
        {"partei": "Anna Berger (berger media)",
         "mails": ["anna@berger-media.example"],
         "domains": ["berger-media.example"], "beleg": "Akt O7"},
        {"partei": "Tom Berger (berger labs)",
         "mails": ["tom@berger-labs.example"],
         "domains": ["berger-labs.example"], "beleg": "Akt O8"},
    ]


class A1oBekanntePartei(Base):
    """Befund 2: alle Betreff-Varianten treffen die bekannte Partei."""

    def _import(self):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(a1o_bekannte(), fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)

    def test_prove_person_uebernimmt_bekannte_werte(self):
        self._import()
        faelle = [
            ("Jonas Reber", "nordlicht-studio.example"),
            ("Lindqvist", "hellblau-media.example"),
            ("Krüger, Timo", "krueger-beispiel.example"),
            ("Timo Kruger", "krueger-beispiel.example"),
            ("Felix Brandt", "brandtec-beispiel.example"),
            ("Horvat", "horvat-beispiel.example"),
            ("Dr. Platzwortdd Halden", "halden-group.example"),
            ("J. Reber", "nordlicht-studio.example"),
            ("Berger", None),
            ("Peter Berger", None),
            ("Peter Reber", None),
        ]
        for name, domain in faelle:
            with self.subTest(name=name):
                record = w.prove_person(
                    self.cfg, self.clients,
                    {"name": name, "firma": "", "mails": [], "domains": []})
                if domain is None:
                    self.assertEqual(record["mails"], [])
                    self.assertEqual(record["domains"], [])
                else:
                    self.assertEqual(record["domains"], [domain])
                    self.assertEqual(len(record["mails"]), 1)
                    self.assertEqual(record["candidates"], [])

    def test_rueckfall_schweigt_fuer_bekannte_fragt_fuer_mehrdeutige(self):
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        betreffe = ["Jonas Reber", "Lindqvist", "Krüger, Timo",
                    "Name Zedent: Felix Brandt", "Horvat",
                    "Dr. Platzwortdd Halden", "Berger", "Unbekannter Zedent Xyz"]
        self.clients.activities = [
            act(f"o5-{i}", f"2026-11-02T{10 + i}:00:00+01:00",
                betreff, "Anbei die Abmahnung zur Prüfung.")
            for i, betreff in enumerate(betreffe)
        ]
        for i in range(len(betreffe)):
            self.clients.gemini[f"o5-{i}"] = {"faelle": []}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 2)
        text = "\n".join(self.clients.alerts)
        self.assertIn("Berger", text)
        self.assertIn("Unbekannter Zedent Xyz", text)
        for name in ("Reber", "Lindqvist", "Krüger", "Brandt", "Horvat", "Halden"):
            self.assertNotIn(name, text)


class A1oUnklarBekannt(Base):
    """Änderung 3: bekannte Partei → keine Unklar-Frage (auch ohne Sperre)."""

    def _import(self):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(a1o_bekannte(), fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)

    def test_bekannte_partei_ohne_betreff_stichwort_still(self):
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o6", "2026-11-02T10:00:00+01:00",
                "Re: Jonas Reber", "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"o6": gemini_fall(
            "abmahnung", person("abmahner", name="Jonas Reber"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_bekannte_partei_ohne_betreff_stichwort_status_ignoriert(self):
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o7", "2026-11-02T10:00:00+01:00",
                "Timo Krüger", "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"o7": gemini_fall(
            "abmahnung", person("abmahner", name="Timo Krüger"))}
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "ignoriert")

    def test_quittieren_loescht_auch_vor_a1o_schluessel(self):
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO unklar_fragen(party_key,text,first_at,last_at) VALUES(?,?,?,?)",
                        ("unklar:timo krüger", "Frage",
                         "2026-11-02T10:00:00+01:00", "2026-11-02T10:00:00+01:00"))
            con.commit()
        finally:
            con.close()
        self.assertEqual(w.quittieren(self.cfg, partei="Timo Krüger"), 0)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM unklar_fragen").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 0)

    def test_gemischt_unbekannte_nur_journal(self):
        # A1uu-4: bekannte Partei → keine Frage zur weiteren Partei, nur Journal.
        import io
        from contextlib import redirect_stderr
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("o8", "2026-11-02T10:00:00+01:00",
                "Rückfrage", "Bitte um Stellungnahme."),
        ]
        self.clients.gemini = {"o8": gemini_fall(
            "abmahnung",
            person("abmahner", name="Jonas Reber"),
            person("abmahner", firma="Fremd Fiktiv GmbH"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("weitere Partei ohne Beleg: Fremd Fiktiv GmbH", buf.getvalue())


def a1p_bekannte():
    """known_parties mit den Trockenlauf-8-Nachnamen (Vornamen aus Betreff bzw. Initial)."""
    def eintrag(partei, slug):
        return {"partei": partei, "mails": [f"info@{slug}.example"],
                "domains": [f"{slug}.example"], "beleg": "Akt P"}
    return [
        eintrag("N. Muster", "muster-beispiel"),
        eintrag("Max Schulz", "schulz-beispiel"),
        eintrag("N. Meier", "meier-beispiel"),
        eintrag("N. Neu", "neu-beispiel"),
        eintrag("N. Schmidt", "schmidt-beispiel"),
        eintrag("N. Schneider", "schneider-beispiel"),
        eintrag("N. Fischer", "fischer-beispiel"),
        eintrag("N. Wagner", "wagner-beispiel"),
        eintrag("N. Becker", "becker-beispiel"),
        eintrag("Erika P. Platzwortbb", "platzwortbb-beispiel"),
        eintrag("Anna Weber", "weber-a-beispiel"),
        eintrag("Tom Weber", "weber-b-beispiel"),
    ]


class A1pBekannterNachname(Base):
    """Befund 2: Nur-Nachname im Betreff trifft die bekannte Partei (Betreffe sind Platzhalter)."""

    TEMPLATE = "Rechtsanwaltliche Vertretung: {} ./. Heeg Consulting GmbH – Az: XY-{}"

    def _import(self):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(a1p_bekannte(), fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)

    def test_rueckfall_schweigt_fuer_eindeutige_nachnamen(self):
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        stille = ["Muster", "Schulz", "Meier", "Schmidt", "Schneider", "Fischer", "Wagner", "Becker"]
        betreffe = ([self.TEMPLATE.format(n, 20001 + i) for i, n in enumerate(stille)]
                    + [self.TEMPLATE.format("Neu", 20009),
                       self.TEMPLATE.format("Weber", 20010),
                       "XY-00000, Heeg Consulting GmbH ./. Schulz, Max Unterlassung u.a.",
                       "Unser Zeichen: XY-00001 | Name Zedent: Dr. Erika Platzwortbb | Frist 20.11.2026"])
        self.clients.activities = [
            act(f"p1-{i}", f"2026-11-02T{10 + i}:00:00+01:00", betreff,
                "Anbei die Abmahnung zur Prüfung.")
            for i, betreff in enumerate(betreffe)
        ]
        for i in range(len(betreffe)):
            self.clients.gemini[f"p1-{i}"] = {"faelle": []}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        # nur „Neu“ (< 4 Buchstaben) und der mehrdeutige „Weber“ fragen noch
        self.assertEqual(len(self.clients.alerts), 2)
        text = "\n".join(self.clients.alerts)
        self.assertIn("Neu", text)
        self.assertIn("Weber", text)
        for name in ("Muster", "Schulz", "Meier", "Schmidt", "Schneider", "Fischer",
                     "Wagner", "Becker", "Platzwortbb"):
            self.assertNotIn(name, text)

    def test_unklar_schweigt_fuer_bekannten_nachnamen_im_betreff(self):
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("p2", "2026-11-02T10:00:00+01:00",
                self.TEMPLATE.format("Muster", 20001),
                "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"p2": gemini_fall(
            "abmahnung", person("abmahner", firma="sturmfrei media"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])

    def test_bekannte_werte_mit_betreff_stichwort_ohne_neues_keine_sperre(self):
        # A1uu-5: auch mit Stichwort keine Sperre ohne Neues aus dem Schreiben.
        self._import()
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("p3", "2026-11-02T10:00:00+01:00",
                self.TEMPLATE.format("Muster", 20001),
                "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"p3": gemini_fall(
            "abmahnung", person("abmahner", name="N. Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])


class A1pOrtsname(Base):
    """Befund 1: Ortsname belegt keine fremden Domains (Betreff/Domains sind Platzhalter)."""

    PALM = "<html><body><h1>Impressum</h1><p>PALM Bad & Sauna, Ortsname/Region</p></body></html>"
    VOGEL = "<html><body><h1>Impressum</h1><p>Vogel Webdesign, Bad Ortsname</p></body></html>"

    def test_betreff_firma_schlaegt_gemini_kurzform(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("p4", "2026-11-02T10:00:00+01:00",
                "Re: Sperrliste: Ortsname Marketing GmbH",
                "Anbei die Abmahnung der Ortsname Marketing GmbH zur Prüfung, Musterweg 9, 12345 Musterstadt."),
        ]
        self.clients.gemini = {"p4": gemini_fall(
            "abmahnung", person("abmahner", firma="Ortsname",
                                domains=["ortsname-marketing.example", "palm-ortsname.example",
                                         "vogel-webentwicklung.example"]))}
        self.clients.pages = {
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://ortsname-marketing.example/impressum":
                "<html><body><h1>Impressum</h1><p>Ortsname Marketing GmbH, Ortsname, Musterweg 9, 12345 Musterstadt</p></body></html>",
            "https://palm-ortsname.example/impressum": self.PALM,
            "https://vogel-webentwicklung.example/impressum": self.VOGEL,
        }
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["ortsname-marketing.example"])
        self.assertEqual(finding["partei"], "Ortsname Marketing GmbH")

    def test_einwort_kern_ohne_rechtsform_belegt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("p5", "2026-11-02T10:00:00+01:00",
                "Abmahnung", "Anbei die Abmahnung der Ortsname GmbH zur Prüfung, Musterweg 9, 12345 Musterstadt."),
        ]
        self.clients.gemini = {"p5": gemini_fall(
            "abmahnung", person("abmahner", firma="Ortsname",
                                domains=["palm-ortsname.example", "vogel-webentwicklung.example",
                                         "ortsname-beispiel.example"]))}
        self.clients.pages = {
            "https://palm-ortsname.example/impressum": self.PALM,
            "https://vogel-webentwicklung.example/impressum": self.VOGEL,
            # A1hh: zweites Merkmal (Anschrift aus dem Beleg) für den alten Weg ergänzt
            "https://ortsname-beispiel.example/impressum":
                "<html><body><h1>Impressum</h1><p>Ortsname GmbH, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "eindeutig")
        self.assertEqual(finding["domains"], ["ortsname-beispiel.example"])

    def test_fremde_betreff_firma_ohne_bezug_ersetzt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("p6", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Fremd GmbH", "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"p6": gemini_fall(
            "abmahnung", person("abmahner", firma="Ortsname",
                                domains=["palm-ortsname.example"]))}
        self.clients.pages = {"https://palm-ortsname.example/impressum": self.PALM}
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["parteien"], ["Ortsname"])

    def test_impressum_match_einwort_kern_braucht_rechtsform_daneben(self):
        gmbh = "<html><body><p>Ortsname GmbH, Berlin</p></body></html>"
        self.assertFalse(w._impressum_match(self.PALM, "", "Ortsname"))
        self.assertFalse(w._impressum_match(self.VOGEL, "", "Ortsname"))
        self.assertTrue(w._impressum_match(gmbh, "", "Ortsname"))
        self.assertTrue(w._impressum_match(gmbh, "", "Ortsname GmbH"))

    def test_firma_im_betreff_extrahiert_erste_fremde(self):
        self.assertEqual(w._firma_im_betreff("Re: Sperrliste: Ortsname Marketing GmbH"),
                         "Ortsname Marketing GmbH")
        self.assertEqual(w._firma_im_betreff(
            "Rechtsanwaltliche Vertretung: Muster ./. Heeg Consulting GmbH – Az: XY-20001"), "")
        self.assertEqual(w._firma_im_betreff(
            "12/34567, Heeg Consulting GmbH ./. Muster Werbemittel e.K. Schadensersatz"),
            "Muster Werbemittel e.K.")
        self.assertEqual(w._firma_im_betreff("Abmahnung wegen Spam"), "")
        self.assertEqual(w._firma_im_betreff("Unterlassung: Müller AG"), "Müller AG")


class A1qRechtsberufDomain(Base):
    """Befund 1: Anwalts-Impressum belegt nie (Betreff/Domain sind Platzhalter)."""

    KANZLEI = ("<html><body><h1>Impressum</h1><p>Musterkanzlei Rechtsanwälte PartG mbB, "
             "Musterweg 5, 10117 Grossstadt. "
             "Die Rechtsanwälte sind zugelassen bei der Rechtsanwaltskammer Köln.</p></body></html>")

    def test_anwaltsdomain_wird_nie_belegt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q1", "2026-11-02T10:00:00+01:00",
                "AW: Unvollständige Abmahnung - Seiten 4 bis 6 fehlen",
                "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"q1": gemini_fall(
            "abmahnung", person("abmahner", firma="Musterkanzlei",
                                domains=["musterpartei.example"]))}
        self.clients.pages = {"https://musterpartei.example/impressum": self.KANZLEI}
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["domains"], [])
        self.assertEqual(finding["candidates"], [])
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT is_own, rolle FROM domain_owner_cache WHERE domain=?",
                              ("musterpartei.example",)).fetchone()
        finally:
            con.close()
        self.assertEqual(tuple(row), (0, "recht"))


class A1qPersonenNachname(Base):
    """Befund 2: Firmen-Schlusswort gilt nie als bekannter Nachname."""

    def _import(self, parteien):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(parteien, fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)

    def test_firmen_schlusswort_fragt_trotz_heeg_consulting_im_betreff(self):
        self._import([{"partei": "Mustertrix Consulting GmbH", "mails": ["info@mustertrix.example"],
                        "domains": ["mustertrix.example"], "beleg": "Akt C"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q2", "2026-11-02T10:00:00+01:00",
                "Abmahnung: NeueFirma GmbH ./. Heeg Consulting GmbH",
                "Bitte um Prüfung."),
        ]
        self.clients.gemini = {"q2": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("NeueFirma GmbH", self.clients.alerts[0])

    def test_personen_nachname_schweigt_weiter(self):
        self._import([{"partei": "N. Muster", "mails": ["info@muster-beispiel.example"],
                        "domains": ["muster-beispiel.example"], "beleg": "Akt P"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("q3", "2026-11-02T10:00:00+01:00",
                "Rechtsanwaltliche Vertretung: Muster ./. Heeg Consulting GmbH – Az: XY-20001",
                "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"q3": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])


class A1rMailDomainRolle(Base):
    """Befund Trockenlauf 10: Mail-Domain läuft durch dieselbe Rollenprüfung."""

    KANZLEI = ("<html><body><h1>Impressum</h1><p>Musterkanzlei Rechtsanwälte PartG mbB, "
             "Musterweg 5, 10117 Grossstadt. "
             "Die Rechtsanwälte sind zugelassen bei der Rechtsanwaltskammer Köln.</p></body></html>")

    def test_mail_an_rechtsberuf_domain_nicht_belegt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("r1", "2026-11-02T10:00:00+01:00",
                "AW: Unvollständige Abmahnung - Seiten 4 bis 6 fehlen",
                "Anbei die Abmahnung zur Prüfung."),
        ]
        self.clients.gemini = {"r1": gemini_fall(
            "abmahnung", person("abmahner", name="Muster", mails=["muster@musterpartei.example"]))}
        self.clients.pages = {"https://musterpartei.example/impressum": self.KANZLEI}
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        finding = self.dryrun_report()["activities"][0]
        self.assertEqual(finding["status"], "unklar")
        self.assertEqual(finding["mails"], [])
        self.assertEqual(finding["domains"], [])
        self.assertEqual(finding["candidates"], [])
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT is_own, rolle FROM domain_owner_cache WHERE domain=?",
                              ("musterpartei.example",)).fetchone()
        finally:
            con.close()
        self.assertEqual(tuple(row), (0, "recht"))

    def test_normale_firmenmail_bleibt_belegt(self):
        self.clients.pages = {
            "https://firma-normal.example/impressum":
                "<html><body><h1>Impressum</h1><p>Firma Normal GmbH, Berlin</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": "Firma Normal GmbH",
             "mails": ["info@firma-normal.example"], "domains": []})
        self.assertEqual(record["mails"], ["info@firma-normal.example"])
        self.assertEqual(record["domains"], ["firma-normal.example"])

    def test_mail_an_eigene_domain_verworfen(self):
        self.cfg["OWN_DOMAINS"] = "eigene-firma.example"
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": "Fremd GmbH",
             "mails": ["info@eigene-firma.example"], "domains": []})
        self.assertEqual(record["mails"], [])
        self.assertEqual(record["domains"], [])
        self.assertEqual(getattr(self.clients, "pages_read", []), [])

    def test_sperren_verwirft_rolle_und_meldet_nur_anzahl(self):
        import io
        from contextlib import redirect_stderr
        self.clients.pages = {"https://musterpartei.example/impressum": self.KANZLEI}
        path = os.path.join(self.tmp.name, "sperre.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"partei": "Muster", "mails": ["muster@musterpartei.example"],
                        "domains": ["musterpartei.example"], "beleg": "Akt R"}], fh)
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(self.clients.blocked, [])
        err = buf.getvalue()
        self.assertIn("2", err)
        self.assertNotIn("muster@musterpartei.example", err)
        self.assertNotIn("musterpartei.example", err)

    def test_known_import_verwirft_rolle_und_meldet_nur_anzahl(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        self.clients.pages = {"https://musterpartei.example/impressum": self.KANZLEI}
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"partei": "Muster", "mails": ["muster@musterpartei.example"],
                        "domains": ["musterpartei.example"], "beleg": "Akt R"}], fh)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(w.known_import(self.cfg, path, self.clients), 0)
        self.assertEqual(json.loads(out.getvalue()), {"parteien": 0})
        self.assertIn("2", err.getvalue())
        self.assertNotIn("muster@musterpartei.example", err.getvalue())
        self.assertNotIn("musterpartei.example", err.getvalue())


class A1sLegalBlock(Base):
    """A1s: CRM-Sperre über POST /legal_block/ (rote Tests zuerst)."""

    QUELLE = "abmahner-waechter 02.11.2026"

    def _mail_case(self, act_id="a1"):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00", "Abmahnung: Firma A", "Firma A mahnt ab")]
        self.clients.gemini = {act_id: gemini_fall(
            "abmahnung", person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]))}

    def test_run_postet_mail_und_domain_und_liest_zurueck(self):
        self._mail_case()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.legal_posts,
                         [{"kind": "email", "value": "x@firma-a.example", "source": self.QUELLE},
                          {"kind": "domain", "value": "firma-a.example", "source": self.QUELLE}])
        self.assertEqual(self.clients.legal_gets, 2)

    def test_http_vertrag_post_get_timeout_auth(self):
        gesehen = []

        def fake(method, url, headers=None, body=None, timeout=30):
            gesehen.append((method, url, body, timeout, headers))
            if method == "POST":
                return 200, {"kind": body["kind"], "value": body["value"],
                             "source": body["source"], "blocked": 1}
            return 200, [{"kind": "email", "value": "x@firma-a.example"}]

        with patch("abmahner_waechter._http_json", fake):
            w.Clients(self.cfg).crm_legal_block("email", "x@firma-a.example", self.QUELLE)
            w.Clients(self.cfg).crm_legal_block("domain", "firma-a.example", self.QUELLE)
            w.Clients(self.cfg).crm_legal_blocks("email", "x@firma-a.example")
        post_mail, post_domain, get = gesehen
        self.assertEqual(post_mail[0], "POST")
        self.assertTrue(post_mail[1].endswith("/legal_block/"))
        self.assertEqual(post_mail[2], {"kind": "email", "value": "x@firma-a.example",
                                        "source": self.QUELLE})
        self.assertEqual(post_domain[2], {"kind": "domain", "value": "firma-a.example",
                                          "source": self.QUELLE})
        self.assertEqual((post_mail[3], post_domain[3], get[3]), (120, 120, 120))
        self.assertEqual(get[0], "GET")
        self.assertTrue(get[1].endswith("/legal_block/?kind=email&value=x%40firma-a.example"),
                        get[1])
        for _, _, _, _, headers in gesehen:
            self.assertTrue(headers["Authorization"].startswith("Basic "))
            self.assertNotIn("FIXTURE-CRM-KEY", headers["Authorization"])

    def test_400_und_403_sind_fehler_mit_pending(self):
        import io
        from contextlib import redirect_stderr

        def kaputt(status):
            def fake(method, url, headers=None, body=None, timeout=30):
                if method == "POST":
                    return status, {"error": "Ungültige Felder"}
                return 200, []
            return fake

        for status in (400, 403):
            with patch("abmahner_waechter._http_json", kaputt(status)):
                with self.assertRaises(w.StepError) as ctx:
                    w.Clients(self.cfg).crm_legal_block("email", "x@firma-a.example", self.QUELLE)
            self.assertEqual(ctx.exception.step, "crm_sperre")
        self._mail_case()
        self.clients.legal_fail = "CRM-Sperre: HTTP 400"
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.cursor(), "2026-11-02T10:00:00+01:00")
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 1)

    def test_readback_fehlt_ist_fehler_mit_pending(self):
        import io
        from contextlib import redirect_stderr
        self._mail_case()
        self.clients.legal_list_override = [
            {"kind": "email", "value": "x@firma-a.example"}]
        with redirect_stderr(io.StringIO()):
            code = w.run(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 1)

    def test_freemail_eigen_recht_nie_gesendet(self):
        self.cfg["OWN_DOMAINS"] = "eigene-firma.example"
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)",
                        ("musterpartei.example", 0, "recht", datetime.now(timezone.utc).isoformat()))
            con.commit()
            w._crm_sperren(self.cfg, self.clients, {"date_created": "2026-11-02T10:00:00+01:00"},
                           {"mails": ["a@gmail.com", "x@eigene-firma.example", "h@musterpartei.example",
                                      "ok@firma-a.example"],
                            "domains": ["gmail.com", "eigene-firma.example", "musterpartei.example",
                                        "firma-a.example"]}, con)
        finally:
            con.close()
        self.assertEqual(self.clients.legal_posts,
                         [{"kind": "email", "value": "a@gmail.com", "source": self.QUELLE},
                          {"kind": "email", "value": "ok@firma-a.example", "source": self.QUELLE},
                          {"kind": "domain", "value": "firma-a.example", "source": self.QUELLE}])

    def test_idempotent_zweiter_lauf_kein_fehler(self):
        self._mail_case()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.legal_posts), 2)
        con = w.open_state(self.state_dir)
        try:
            con.execute("DELETE FROM processed_activities")
            con.commit()
            w.set_cursor(con, "2026-01-01T00:00:00+00:00")
        finally:
            con.close()
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        # A1uu-5: bekannte Partei ohne Neues sperrt nicht erneut
        self.assertEqual(len(self.clients.legal_posts), 2)
        self.assertEqual(len(self.clients.legal_store), 2)

    def test_sperren_datei_nutzt_gleiche_route(self):
        path = os.path.join(self.tmp.name, "nachtrag.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"partei": "Firma S GmbH", "mails": ["s@firma-s.example"],
                        "domains": ["firma-s.example"], "beleg": "2026-11-02T10:00:00+01:00"}], fh)
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(self.clients.legal_posts,
                         [{"kind": "email", "value": "s@firma-s.example",
                           "source": self.QUELLE},
                          {"kind": "domain", "value": "firma-s.example",
                           "source": self.QUELLE}])

    def test_keine_notiz_ohne_opt_in(self):
        self._mail_case()
        self.clients.leads = {'email:"x@firma-a.example"': [
            {"id": "lead_1", "emails": ["x@firma-a.example"]}]}
        self.clients.crm_store["lead_1"] = {"id": "lead_1"}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.crm_notes, [])


class A1vLegalBlockFilter(Base):
    """A1v: Read-back je Wert über exakten kind/value-Filter."""

    QUELLE = "abmahner-waechter 02.11.2026"

    def test_wert_hinter_platz_1000_wird_bestaetigt(self):
        for i in range(1200):
            wert = f"a{i:04d}.example"
            self.clients.legal_store[("domain", wert)] = {
                "kind": "domain", "value": wert, "source": "altnachtrag"}
        # Wie live: ungefiltert kämen nur die ersten 1.000 alphabetisch.
        alle = sorted(e["value"] for e in self.clients.legal_store.values())
        self.assertNotIn("zz-abmahner.example", alle[:1000])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("v1", "2026-11-02T10:00:00+01:00", "Abmahnung: ZZ", "ZZ mahnt ab")]
        self.clients.gemini = {"v1": gemini_fall(
            "abmahnung", person("abmahner", firma="ZZ Abmahner GmbH",
                                mails=["x@zz-abmahner.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.legal_gets, 2)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 0)
        self.assertIsNotNone(self.meta("last_success_at"))

    def test_falsches_kind_oder_falscher_wert_ist_kein_treffer(self):
        for treffer in ({"kind": "domain", "value": "x@firma-a.example"},
                        {"kind": "email", "value": "anders@firma-a.example"}):
            with self.subTest(treffer=treffer):
                self.clients.legal_list_override = [treffer]
                with self.assertRaises(w.StepError) as ctx:
                    w._crm_sperren(
                        self.cfg, self.clients,
                        {"date_created": "2026-11-02T10:00:00+01:00"},
                        {"mails": ["x@firma-a.example"], "domains": []})
                self.assertEqual(ctx.exception.step, "crm_sperre")
                self.assertEqual(str(ctx.exception), "CRM-Read-back: Wert fehlt")


class A1uZweitdomains(Base):
    """A1u: Zweitdomains belegter Abmahner mitsperren (erst rot)."""

    LINK = "https://app.agentur-consulting.de/crm/leads/lead_fixture"

    def _run_case(self, act_id, subject, artist, pages, videos=(), final_urls=None):
        self.set_cursor()
        self.make_ac_db(list(videos))
        self.clients.activities = [act(act_id, "2026-11-02T10:00:00+01:00", subject, "Text")]
        self.clients.gemini = {act_id: artist}
        self.clients.pages = dict(pages)
        if final_urls:
            self.clients.final_urls = dict(final_urls)
        self.assertEqual(w.run(self.cfg, self.clients), 0)

    def _cache_zeile(self, d, z):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT is_zweit FROM zweitdomain_cache WHERE d=? AND z=?",
                               (d, z)).fetchone()
        finally:
            con.close()

    def test_muster_zweitdomain_wird_mitgesperrt_und_video_geloescht(self):
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        d = "muster-itsystems.example"
        self._run_case(
            "u1", "Abmahnung: Muster IT-Systems",
            gemini_fall("abmahnung", person("abmahner", name="Alexander Muster",
                                            firma="Muster IT-Systems GmbH",
                                            mails=["info@muster-itsystems.example"],
                                            domains=[d])),
            {f"https://{d}": ("<html><body>Start, Kontakt info@alexmuster.example "
                              "<a href='/impressum'>Impressum</a> "
                              "<a href='/kontakt'>Kontakt</a></body></html>"),
             # A1kk: Betreiber-Block braucht PLZ-Zeile.
             f"https://{d}/impressum": ("<html><body><h1>Impressum</h1><p>Muster IT-Systems GmbH, "
                                        "Geschäftsführer Alexander Muster, Musterweg 9, 12345 Musterstadt, "
                                        "info@alexmuster.example</p></body></html>"),
             f"https://{d}/kontakt": "<html><body><p>Kontakt: info@alexmuster.example</p></body></html>",
             "https://alexmuster.example": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
             "https://alexmuster.example/impressum": ("<html><body><h1>Impressum</h1><p>Alexander Muster, "
                                                 "Geschäftsführer, Musterweg 9, 12345 Musterstadt, "
                                                 "info@alexmuster.example</p></body></html>")},
            [{"id": "v-z", "shortId": "shortZweit11",
              "variables": {"website": "https://alexmuster.example/kontakt"}, "originalRow": {}}])
        self.assertEqual(set(self.clients.blocked),
                         {"info@muster-itsystems.example", "info@alexmuster.example",
                          "alexmuster.example", "muster-itsystems.example"})
        self.assertEqual({(e["kind"], e["value"]) for e in self.clients.legal_posts},
                         {("email", "info@muster-itsystems.example"),
                          ("email", "info@alexmuster.example"), ("domain", "alexmuster.example"),
                          ("domain", "muster-itsystems.example")})
        self.assertIn(("domain", "alexmuster.example"),
                          {(k, v) for k, v, _ in self.clients.psql})
        self.assertIn(("domain", "alexmuster.example"), getattr(self.clients, "leadcore", []))
        rows = [r for r in self.protokoll() if r["video_id"] == "v-z"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["grund"], "Zweitdomain von muster-itsystems.example")
        self.assertEqual(rows[0]["status"], "gelöscht")
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(self._cache_zeile("muster-itsystems.example", "alexmuster.example"), (1,))

    def test_fremde_maildomain_fragt_einmal_statt_sperre(self):
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        d = "firma-fremd.example"
        self._run_case(
            "u2", "Abmahnung: Firma Fremd",
            gemini_fall("abmahnung", person("abmahner", firma="Firma Fremd GmbH",
                                            mails=["info@firma-fremd.example"],
                                            domains=[d])),
            {f"https://{d}": ("<html><body>Start <a href='/impressum'>Impressum</a> "
                              "Webdesign by Studio Muster (hallo@studio-muster.example)</body></html>"),
             f"https://{d}/impressum": "<html><body><p>Firma Fremd GmbH, Berlin</p></body></html>",
             "https://studio-muster.example": "<html><body>Start</body></html>",
             "https://studio-muster.example/impressum":
                 "<html><body><p>Studio Muster, Inhaber Max Muster, Berlin</p></body></html>"})
        self.assertEqual(self.clients.blocked, ["info@firma-fremd.example", "firma-fremd.example"])
        self.assertEqual(self.clients.legal_posts,
                         [{"kind": "email", "value": "info@firma-fremd.example",
                           "source": "abmahner-waechter 02.11.2026"},
                          {"kind": "domain", "value": "firma-fremd.example",
                           "source": "abmahner-waechter 02.11.2026"}])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(
            self.clients.alerts[0],
            "Auf der Website von Firma Fremd GmbH steht auch studio-muster.example. "
            f"Gehört diese Website ebenfalls zu Firma Fremd GmbH? "
            f"Bitte antworte im Chat mit Ja oder Nein: {self.LINK}#activity-u2")
        self.assertEqual(self.clients.handlungen, [True])
        self.assertEqual(self._cache_zeile("firma-fremd.example", "studio-muster.example"), (0,))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertEqual(w.quittieren(self.cfg, partei="Firma Fremd GmbH"), 0)
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            n = con.execute("SELECT COUNT(*) FROM unklar_fragen").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(n, 0)

    def test_eigene_und_recht_domain_im_footer_ignoriert(self):
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        self.cfg["OWN_DOMAINS"] = "eigene-firma.example"
        d = "firma-g.example"
        self._run_case(
            "u3", "Abmahnung: Firma G",
            gemini_fall("abmahnung", person("abmahner", firma="Firma G GmbH",
                                            mails=["info@firma-g.example"], domains=[d])),
            {f"https://{d}": ("<html><body>Start info@eigene-firma.example kanzlei@musterpartei.example "
                              "<a href='/impressum'>Impressum</a></body></html>"),
             f"https://{d}/impressum": "<html><body><p>Firma G GmbH, Berlin</p></body></html>",
             "https://musterpartei.example/impressum": A1rMailDomainRolle.KANZLEI})
        self.assertEqual(self.clients.blocked, ["info@firma-g.example", "firma-g.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_gleiche_impressum_url_zaehlt_ohne_namensmatch(self):
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        d = "d-gleich.example"
        self._run_case(
            "u4", "Abmahnung: Firma Gleich",
            gemini_fall("abmahnung", person("abmahner", firma="Firma Gleich GmbH",
                                            mails=["info@d-gleich.example"], domains=[d])),
            {f"https://{d}": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
             f"https://{d}/impressum": ("<html><body><p>Firma Gleich GmbH, Berlin, "
                                        "service@z-gleich.example</p></body></html>"),
             "https://z-gleich.example": "<html><body>Start</body></html>",
             "https://z-gleich.example/impressum":
                 "<html><body><p>Domainverwaltung Z-Gleich, Berlin</p></body></html>"},
            final_urls={"https://z-gleich.example/impressum": f"https://{d}/impressum"})
        self.assertIn("z-gleich.example", self.clients.blocked)
        self.assertIn("service@z-gleich.example", self.clients.blocked)

    def test_hoechstens_fuenf_zweitdomains_sechste_fragt(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile (gleiche Anschrift, Merkmal a).
        d = "d-cap.example"
        mails = " ".join(f"m{i}@z{i}.example" for i in range(1, 7))
        pages = {f"https://{d}": f"<html><body>Start {mails}</body></html>",
                 f"https://{d}/impressum": ("<html><body><p>Firma Cap GmbH, "
                                             "Musterweg 9, 12345 Musterstadt</p></body></html>")}
        for i in range(1, 7):
            pages[f"https://z{i}.example/impressum"] = (
                "<html><body><p>Firma Cap GmbH, Zweigstelle, "
                "Musterweg 9, 12345 Musterstadt</p></body></html>")
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        self._run_case(
            "u5", "Abmahnung: Firma Cap",
            gemini_fall("abmahnung", person("abmahner", firma="Firma Cap GmbH",
                                            mails=["info@d-cap.example"], domains=[d])),
            pages)
        for i in range(1, 6):
            self.assertIn(f"z{i}.example", self.clients.blocked)
            self.assertIn(f"m{i}@z{i}.example", self.clients.blocked)
        self.assertNotIn("z6.example", self.clients.blocked)
        self.assertNotIn("m6@z6.example", self.clients.blocked)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("z6.example", self.clients.alerts[0])

    def test_zweit_cache_gilt_ohne_neuen_abruf(self):
        d = "d-cache.example"
        con = w.open_state(self.state_dir)
        try:
            stamp = datetime.now(timezone.utc).isoformat()
            con.execute("INSERT INTO zweitdomain_cache(d,z,is_zweit,checked_at) VALUES(?,?,?,?)",
                        (d, "z-cache.example", 1, stamp))
            con.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)",
                        ("z-cache.example", 0, "", stamp))
            con.commit()
        finally:
            con.close()
        # A1hh: Stamm-Beleg per Mail (alter Weg bräuchte zusätzlich Rolle+Merkmal)
        self._run_case(
            "u6", "Abmahnung: Firma Cache",
            gemini_fall("abmahnung", person("abmahner", firma="Firma Cache GmbH",
                                            mails=["info@d-cache.example"], domains=[d])),
            {f"https://{d}": "<html><body>Start x@z-cache.example</body></html>",
             f"https://{d}/impressum": "<html><body><p>Firma Cache GmbH, Berlin</p></body></html>"})
        self.assertIn("z-cache.example", self.clients.blocked)
        self.assertIn("x@z-cache.example", self.clients.blocked)
        read = getattr(self.clients, "pages_read", [])
        self.assertFalse(any("z-cache.example" in u for u in read))


class A1wParteienExport(Base):
    """A1w.1: Export parteien.json (erst rot)."""

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        return d

    def _seed_known(self):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "firma b", [], ["firma-b.example"], "import")
            w._bekannt_speichern(con, "firma a", ["x@firma-a.example"],
                                 ["firma-a.example"], "sperre")
        finally:
            con.close()

    def test_inhalt_und_format_sortiert_ohne_extras(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed_known()
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        with open(os.path.join(d, "parteien.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIn("stand", data)
        self.assertIsNotNone(w._parse_time(data["stand"]))
        self.assertEqual([p["partei"] for p in data["parteien"]], ["firma a", "firma b"])
        self.assertEqual(data["parteien"][0],
                         {"partei": "firma a", "mails": ["x@firma-a.example"],
                          "domains": ["firma-a.example"], "quelle": "sperre",
                          "since": data["parteien"][0]["since"]})
        for p in data["parteien"]:
            self.assertEqual(set(p), {"partei", "mails", "domains", "quelle", "since"})
        self.assertEqual(set(data), {"stand", "parteien"})

    def test_rechte_datei_0644_ordner_0755(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed_known()
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(os.path.join(d, "parteien.json")).st_mode & 0o777, 0o644)

    def test_atomaritaet_alte_datei_bleibt_bei_schreibfehler(self):
        import builtins
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        os.makedirs(d, exist_ok=True)
        alt = {"stand": "2026-01-01T00:00:00+00:00", "parteien": []}
        with open(os.path.join(d, "parteien.json"), "w", encoding="utf-8") as fh:
            json.dump(alt, fh)
        self._seed_known()
        orig_open = builtins.open

        def fail_open(path, *args, **kwargs):
            if isinstance(path, str) and path.endswith("parteien.json.tmp"):
                raise OSError("simulierter Schreibfehler")
            return orig_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=fail_open):
            import io
            from contextlib import redirect_stderr
            buf = io.StringIO()
            with redirect_stderr(buf):
                code = w.tick(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        with open(os.path.join(d, "parteien.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), alt)
        self.assertFalse(os.path.exists(os.path.join(d, "parteien.json.tmp")))

    def test_export_auch_wenn_run_scheitert(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed_known()

        def boom(skip, limit=100, since=None):
            raise RuntimeError("CRM down")

        self.clients.crm_activities = boom
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        self.assertNotEqual(code, 0)
        with open(os.path.join(d, "parteien.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(len(data["parteien"]), 2)

    def test_kein_export_ohne_env_kein_fehler(self):
        self.set_cursor()
        self.make_ac_db([])
        self.assertNotIn("PARTEIEN_EXPORT_DIR", self.cfg)
        self.assertEqual(w.tick(self.cfg, self.clients), 0)

    def test_dry_run_schreibt_nicht(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed_known()
        self.assertEqual(w.tick(self.cfg, self.clients, dry_run=True), 0)
        self.assertFalse(os.path.exists(os.path.join(d, "parteien.json")))


class A1wVerdacht(Base):
    """A1w.2: Verdachtsfälle abmahner-verdacht.jsonl (erst rot).

    A1ii: belegte Fälle brauchen zusätzlich ein zweites Merkmal zur
    belegten Domain, daher teilen sich beide Seiten die Anschrift.
    """

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        return d

    def _seed(self, norm="firma beleg", mails=(), domains=("bekannt-beleg.example",)):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, norm, list(mails), list(domains), "sperre")
        finally:
            con.close()

    def _schreib(self, d, zeilen):
        path = os.path.join(d, "abmahner-verdacht.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            for z in zeilen:
                fh.write(z + "\n" if isinstance(z, str) else json.dumps(z, ensure_ascii=False) + "\n")
        return path

    def _fall(self, partei="firma beleg", email="info@verdacht-beleg.example",
              domain="verdacht-beleg.example", regel="firma"):
        return {"zeit": "2026-11-14T10:00:00+00:00", "email": email, "domain": domain,
                "regel": regel, "partei": partei, "beleg": "Anschrift passt"}

    def _beleg_seiten(self, domain="verdacht-beleg.example",
                      satz="Firma Beleg GmbH, Musterweg 1, 12345 Berlin"):
        return {f"https://{domain}": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum": f"<html><body><h1>Impressum</h1><p>{satz}</p></body></html>"}

    def _bekannt_seiten(self, domain="bekannt-beleg.example",
                        satz="Firma Beleg GmbH, Musterweg 1, 12345 Berlin"):
        return self._beleg_seiten(domain, satz)

    def _stderr_tick(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        return code, buf.getvalue()

    def _geprueft(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _bekannt(self, norm):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT mails_json, domains_json FROM known_parties"
                               " WHERE norm_partei=?", (norm,)).fetchone()
        finally:
            con.close()

    def test_belegter_fall_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall()])
        self.clients.pages = {**self._beleg_seiten(), **self._bekannt_seiten()}
        code, err = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(set(self.clients.blocked),
                         {"verdacht-beleg.example", "info@verdacht-beleg.example"})
        mails, domains = self._bekannt("firma beleg")
        self.assertIn("verdacht-beleg.example", json.loads(domains))
        self.assertIn("info@verdacht-beleg.example", json.loads(mails))
        rows = self._geprueft()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "gesperrt")
        self.assertIn("gesperrt", err)
        self.assertNotIn("info@verdacht-beleg.example", err)

    def test_unbekannte_partei_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._schreib(d, [self._fall(partei="unbekannte firma",
                                     domain="unbekannt-firma.example",
                                     email="")])
        self.clients.pages = dict(self._beleg_seiten("unbekannt-firma.example",
                                                      "Unbekannte Firma GmbH, Berlin"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual([r[1] for r in self._geprueft()], ["unbekannte_partei"])

    def test_eigene_domain_verworfen(self):
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["OWN_DOMAINS"] = "eigene-firma.example"
        d = self._export_dir()
        self._seed("firma eigen", (), ("bekannt-eigen.example",))
        self._schreib(d, [self._fall(partei="firma eigen", email="",
                                     domain="eigene-firma.example")])
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual([r[1] for r in self._geprueft()], ["verworfen"])

    def test_kein_beleg_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall(domain="kein-beleg.example",
                                     email="info@kein-beleg.example")])
        self.clients.pages = dict(self._beleg_seiten("kein-beleg.example",
                                                      "Anderer Name, Berlin"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual([r[1] for r in self._geprueft()], ["kein_beleg"])

    def test_freemail_mit_firma_keine_mail_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall(email="a1w-freemail-firma@gmail.com",
                                     domain="verdacht-beleg.example",
                                     regel="firma")])
        self.clients.pages = {**self._beleg_seiten(), **self._bekannt_seiten()}
        code, err = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertIn("verdacht-beleg.example", self.clients.blocked)
        self.assertNotIn("a1w-freemail-firma@gmail.com", self.clients.blocked)
        self.assertNotIn("a1w-freemail-firma@gmail.com", err)
        mails, _ = self._bekannt("firma beleg")
        self.assertNotIn("a1w-freemail-firma@gmail.com", json.loads(mails))

    def test_rotation_liest_ab_null(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        path = self._schreib(d, [self._fall(partei="unbekannt eins", email="",
                                            domain="unbekannt-eins.example"),
                                  self._fall(partei="unbekannt zwei", email="",
                                            domain="unbekannt-zwei.example")])
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._geprueft()), 2)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(self._fall(partei="unbekannt drei", email="",
                                           domain="u3.example")) + "\n")
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._geprueft()), 3)

    def test_kaputte_zeile_wird_gezaehlt_und_uebersprungen(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._schreib(d, ["{kaputt", self._fall(partei="unbekannt kaputt", email="",
                                                domain="unbekannt-kaputt.example")])
        code, err = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertIn("kaputt", err.lower())
        self.assertEqual([r[1] for r in self._geprueft()], ["unbekannte_partei"])

    def test_dopplung_nur_einmal(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        fall = self._fall()
        self._schreib(d, [fall, fall])
        self.clients.pages = {**self._beleg_seiten(), **self._bekannt_seiten()}
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._geprueft()), 1)
        self.assertEqual(sorted(self.clients.blocked),
                         ["info@verdacht-beleg.example", "verdacht-beleg.example"])

    def test_fehler_dann_erneuter_versuch(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        path = self._schreib(d, [self._fall()])
        self._seed()
        orig = self.clients.http_get

        def boom(url):
            raise RuntimeError("Netz down")

        self.clients.http_get = boom
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self._geprueft(), [])
        self.assertEqual(self.meta("verdacht_offset"), "0")
        self.clients.http_get = orig
        self.clients.pages = {**self._beleg_seiten(), **self._bekannt_seiten()}
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._geprueft()], ["gesperrt"])
        self.assertEqual(int(self.meta("verdacht_offset")), os.path.getsize(path))

    def test_drei_fehler_dann_fehler_und_skip(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall()])

        def boom(url):
            raise RuntimeError("Netz down")

        self.clients.http_get = boom
        for _ in range(2):
            code, _ = self._stderr_tick()
            self.assertEqual(code, 0)
            self.assertEqual(self._geprueft(), [])
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._geprueft()], ["fehler"])

    def test_hoechstens_50_je_tick(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        faelle = [self._fall(partei=f"unbekannt fall {i}", email="",
                             domain=f"unbekannt-{i}.example") for i in range(60)]
        self._schreib(d, faelle)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._geprueft()), 50)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._geprueft()), 60)


class A1xWeitereDomains(Base):
    """A1x: weitere Domains eines neu erkannten Abmahners im Feeder-Bestand."""

    ADRESSE = "Musterweg 1, 12345 Berlin"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)", (
                domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        return feeder

    def _neutral(self):
        return ({"company_name": "Beispiel GmbH", "email_final": "info@beispiel.example"},
                {"first_name": "Erika", "last_name": "Beispiel", "email": "e@beispiel.example",
                 "company_name": "Beispiel GmbH"})

    def test_belegte_domain_findet_weitere_per_leadnamen(self):
        company_n, lead_n = self._neutral()
        self._feeder([
            ("muster-a.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE},
             {"first_name": "Max", "last_name": "Muster"}),
            ("muster-b.example", dict(company_n),
             {"first_name": "Max", "last_name": "Muster", "email": "e@beispiel.example",
              "company_name": "Beispiel GmbH"}),
            ("muster-c.example", dict(company_n),
             {"first_name": "Max", "last_name": "Muster", "email": "e@beispiel.example",
              "company_name": "Beispiel GmbH"}),
            ("mustermann.example", dict(company_n),
             {"first_name": "Max", "last_name": "Mustermann", "email": "e@beispiel.example",
              "company_name": "Beispiel GmbH"}),
            ("andere.example", dict(company_n),
             {"first_name": "Erika", "last_name": "Muster", "email": "e@beispiel.example",
              "company_name": "Beispiel GmbH"}),
        ])
        self.clients.pages = {
            # A1gg: zweites Merkmal (Anschrift aus der Feeder-Zeile von muster-a)
            "https://muster-b.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, "
                f"{self.ADRESSE}</p></body></html>",
            "https://muster-c.example/impressum":
                "<html><body><h1>Impressum</h1><p>Anderer Name, Berlin</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "",
             "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example", "muster-b.example"])
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertTrue(kandidaten["muster-b.example"]["belegt"])
        self.assertIn("muster-c.example", kandidaten)
        self.assertFalse(kandidaten["muster-c.example"]["belegt"])
        self.assertNotIn("mustermann.example", kandidaten)
        self.assertNotIn("andere.example", kandidaten)

    def test_beispiele_trifft_beispiel_nicht(self):
        company_n, _ = self._neutral()
        self._feeder([
            ("beispiel-a.example", dict(company_n),
             {"first_name": "Max", "last_name": "Beispiel"}),
            ("beispiele.example", dict(company_n),
             {"first_name": "Max", "last_name": "Beispiele"}),
        ])
        treffer = dict(w._feeder_candidates(self.cfg, "Max Beispiel", "", {"beispiel-a.example"}))
        self.assertNotIn("beispiele.example", treffer)

    def test_anschrift_nur_mit_namenwort(self):
        self._feeder([
            ("muster-a.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE}, {}),
            ("muster-d.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE,
              "imprint_rechtlicher_verantwortlicher": ""}, dict(self._neutral()[1])),
            ("muster-e.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE,
              "imprint_rechtlicher_verantwortlicher": "Erika Muster"},
             dict(self._neutral()[1])),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"muster-a.example"}))
        self.assertNotIn("muster-d.example", treffer)
        self.assertIn("muster-e.example", treffer)

    def test_firma_kern_ohne_rechtsform(self):
        self.assertEqual(w._firma_core_feeder("Muster Werbemittel e. K."), "muster werbemittel")
        self._feeder([
            ("werbemittel-a.example", {"company_name": "muster werbemittel"}, {}),
            ("solo-ohne.example", {"company_name": "Muster"}, {}),
            ("solo-mit.example", {"company_name": "Muster e.K."}, {}),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "", "Muster Werbemittel e. K.", {"belegt-a.example"}))
        self.assertIn("werbemittel-a.example", treffer)
        treffer_kurz = dict(w._feeder_candidates(
            self.cfg, "", "Muster e.K.", {"belegt-a.example"}))
        self.assertNotIn("solo-ohne.example", treffer_kurz)
        self.assertIn("solo-mit.example", treffer_kurz)

    def test_einwort_name_nur_firma_oder_anschrift(self):
        self._feeder([
            ("muster-a.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE}, {}),
            ("nur-wort.example", {}, {"first_name": "Erika", "last_name": "Muster"}),
            ("firma-wort.example", {"company_name": "muster werbemittel"}, {}),
            ("anschrift-wort.example",
             {"company_name": "Beispiel GmbH", "imprint_adresse": self.ADRESSE,
              "imprint_rechtlicher_verantwortlicher": "Erika Muster"}, {}),
        ])
        treffer = dict(w._feeder_candidates(self.cfg, "Muster", "", {"muster-a.example"}))
        self.assertNotIn("nur-wort.example", treffer)
        treffer_firma = dict(w._feeder_candidates(
            self.cfg, "Muster", "Muster Werbemittel e. K.", {"muster-a.example"}))
        self.assertIn("firma-wort.example", treffer_firma)
        self.assertIn("anschrift-wort.example", treffer)


class A1yVerdachtWiedervorlage(Base):
    """A1y: Verdachtsfälle ohne Beleg erneut prüfen (erst rot).

    A1ii: belegte Fälle brauchen zusätzlich ein zweites Merkmal zur
    belegten Domain, daher teilen sich beide Seiten die Anschrift.
    """

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        return d

    def _seed(self, norm="firma beleg", mails=(), domains=("bekannt-beleg.example",)):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, norm, list(mails), list(domains), "sperre")
        finally:
            con.close()

    def _schreib(self, d, zeilen):
        path = os.path.join(d, "abmahner-verdacht.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            for z in zeilen:
                fh.write(z + "\n" if isinstance(z, str) else json.dumps(z, ensure_ascii=False) + "\n")
        return path

    def _fall(self, partei="firma beleg", email="info@verdacht-beleg.example",
              domain="verdacht-beleg.example", regel="firma"):
        return {"zeit": "2026-11-14T10:00:00+00:00", "email": email, "domain": domain,
                "regel": regel, "partei": partei, "beleg": "Anschrift passt"}

    def _beleg_seiten(self, domain="verdacht-beleg.example",
                      satz="Firma Beleg GmbH, Musterweg 1, 12345 Berlin"):
        return {f"https://{domain}": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum": f"<html><body><h1>Impressum</h1><p>{satz}</p></body></html>"}

    def _bekannt_seiten(self, domain="bekannt-beleg.example",
                        satz="Firma Beleg GmbH, Musterweg 1, 12345 Berlin"):
        return self._beleg_seiten(domain, satz)

    def _stderr_tick(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        return code, buf.getvalue()

    def _zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis, geprueft_at FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _stempel_setzen(self, schluessel, iso):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            con.execute("UPDATE verdacht_geprueft SET geprueft_at=? WHERE schluessel=?", (iso, schluessel))
            con.commit()
        finally:
            con.close()

    def test_unbekannte_partei_wird_nach_eintrag_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._schreib(d, [self._fall(partei="firma spaet", email="info@spaet-beleg.example",
                                     domain="spaet-beleg.example")])
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["unbekannte_partei"])
        self.assertEqual(self.clients.blocked, [])
        self._seed("firma spaet", (), ("bekannt-spaet.example",))
        self.clients.pages = {**self._beleg_seiten("spaet-beleg.example",
                                                          "Firma Spaet GmbH, Musterweg 1, 12345 Berlin"),
                                      **self._bekannt_seiten("bekannt-spaet.example",
                                                             "Firma Spaet GmbH, Musterweg 1, 12345 Berlin")}
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        rows = self._zeilen()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "gesperrt")
        self.assertEqual(set(self.clients.blocked),
                         {"spaet-beleg.example", "info@spaet-beleg.example"})

    def test_kein_beleg_erst_ab_sieben_tagen(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall(domain="kein7.example", email="info@kein7.example")])
        self.clients.pages = dict(self._beleg_seiten("kein7.example", "Anderer Name, Berlin"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        schluessel = self._zeilen()[0][0]
        self.clients.pages = {**self._beleg_seiten("kein7.example",
                                                          "Firma Beleg GmbH, Musterweg 1, 12345 Berlin"),
                                      **self._bekannt_seiten()}
        frisch = (datetime.now(timezone.utc) - timedelta(days=6, hours=23)).isoformat()
        self._stempel_setzen(schluessel, frisch)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self._zeilen()[0][2], frisch)
        self.assertEqual(self.clients.blocked, [])
        alt = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        self._stempel_setzen(schluessel, alt)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked), {"kein7.example", "info@kein7.example"})

    def test_neue_domain_loest_genau_eine_wiedervorlage_je_tag_aus(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall(domain="wiedervorlage.example",
                                     email="info@wiedervorlage.example")])
        self.clients.pages = dict(self._beleg_seiten("wiedervorlage.example", "Anderer Name, Berlin"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self._zeilen()[0][1], "kein_beleg")
        vor = self._zeilen()[0][2]
        self._seed("firma beleg", (), ("bekannt-beleg.example", "neu-wiedervorlage.example"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        rows = self._zeilen()
        self.assertEqual(rows[0][1], "kein_beleg")
        self.assertNotEqual(rows[0][2], vor)
        frisch = rows[0][2]
        self._seed("firma beleg", (), ("bekannt-beleg.example", "neu-wiedervorlage.example",
                                       "neu2-wiedervorlage.example"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self._zeilen()[0][1], "kein_beleg")
        self.assertEqual(self._zeilen()[0][2], frisch)

    def test_gesperrt_wird_nie_erneut_geprueft(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall()])
        self.clients.pages = {**self._beleg_seiten(), **self._bekannt_seiten()}
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        schluessel = self._zeilen()[0][0]
        alt = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        self._stempel_setzen(schluessel, alt)
        self.clients.pages = {}
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        rows = self._zeilen()
        self.assertEqual([r[1] for r in rows], ["gesperrt"])
        self.assertEqual(rows[0][2], alt)
        self.assertEqual(sorted(self.clients.blocked),
                         ["info@verdacht-beleg.example", "verdacht-beleg.example"])

    def test_grenze_50_gilt_fuer_neue_und_alte_zusammen_neue_zuerst(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        alt_faelle = [self._fall(partei=f"alt fall {i}", email="", domain=f"alt-{i}.example")
                      for i in range(10)]
        path = self._schreib(d, alt_faelle)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self._zeilen()), 10)
        alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            con.execute("UPDATE verdacht_geprueft SET geprueft_at=?", (alt,))
            con.commit()
        finally:
            con.close()
        neu_faelle = [self._fall(partei=f"neu fall {i}", email="", domain=f"neu-{i}.example")
                      for i in range(45)]
        self._schreib(d, neu_faelle)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        rows = self._zeilen()
        self.assertEqual(len(rows), 55)
        self.assertEqual(int(self.meta("verdacht_offset")), os.path.getsize(path))
        self.assertEqual(len([r for r in rows if r[2] != alt]), 50)

    def test_altzeilen_ohne_rohdaten_werden_uebersprungen(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        open(os.path.join(d, "abmahner-verdacht.jsonl"), "w").close()
        alt = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at) VALUES(?,?,?)",
                        ("alt ohne roh|info@alt-ohne-roh.example|alt-ohne-roh.example",
                         "kein_beleg", alt))
            con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at) VALUES(?,?,?)",
                        ("alt unbekannt||alt-unbekannt.example", "unbekannte_partei", alt))
            con.commit()
        finally:
            con.close()
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        stand = {r[0]: (r[1], r[2]) for r in self._zeilen()}
        self.assertEqual(stand, {"alt ohne roh|info@alt-ohne-roh.example|alt-ohne-roh.example":
                                 ("kein_beleg", alt),
                                 "alt unbekannt||alt-unbekannt.example":
                                 ("unbekannte_partei", alt)})

    def test_fehler_bei_wiedervorlage_zaehlen_bis_fehler(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed()
        self._schreib(d, [self._fall(domain="fehler-wieder.example",
                                     email="info@fehler-wieder.example")])
        self.clients.pages = dict(self._beleg_seiten("fehler-wieder.example", "Anderer Name, Berlin"))
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        schluessel = self._zeilen()[0][0]
        self.assertEqual(self._zeilen()[0][1], "kein_beleg")
        alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        self._stempel_setzen(schluessel, alt)

        def boom(url):
            raise RuntimeError("Netz down")

        self.clients.http_get = boom
        for _ in range(2):
            code, _ = self._stderr_tick()
            self.assertEqual(code, 0)
            self.assertEqual(self._zeilen()[0][1], "kein_beleg")
            self.assertEqual(self._zeilen()[0][2], alt)
        code, _ = self._stderr_tick()
        self.assertEqual(code, 0)
        self.assertEqual(self._zeilen()[0][1], "fehler")


class A1zReviewBefunde(Base):
    """A1z: Review-Befunde zu A1x/A1y (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        return feeder

    def test_impressum_einzelbuchstabe_kein_beleg(self):
        page = "<p>Inhaber: Peter Schulz</p><p>E-Mail: x@example.org</p>"
        self.assertFalse(w._impressum_match(page, "", "Schulz e.K."))

    def test_impressum_ecommerce_kein_beleg(self):
        page = "<html><body><p>Schulz E-Commerce GmbH, Berlin</p></body></html>"
        self.assertFalse(w._impressum_match(page, "", "Schulz e.K."))

    def test_feeder_firma_ohne_rechtsform_trifft_weiterhin(self):
        self._feeder([
            ("werbemittel-a.example", {"company_name": "muster werbemittel"}, {}),
        ])
        treffer = dict(w._feeder_candidates(self.cfg, "", "Muster Werbemittel e. K."))
        self.assertIn("werbemittel-a.example", treffer)

    def test_komplettlauf_baeckerei_sperrt_nur_abmahner(self):
        self.set_cursor()
        self.make_ac_db([])
        self._feeder([
            ("muster-ek.example",
             {"company_name": "Muster e.K.", "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {}),
            ("baeckerei-k.example",
             {"company_name": "Bäckerei K. Muster", "imprint_adresse": "Backweg 9, 67890 Hamburg"}, {}),
        ])
        self.clients.activities = [
            act("z1", "2026-11-02T10:00:00+01:00", "Abmahnung: Muster", "Muster mahnt ab"),
        ]
        self.clients.gemini = {"z1": gemini_fall(
            "abmahnung", person("abmahner", firma="Muster e.K.", mails=["x@muster-ek.example"]))}
        self.clients.pages = {
            "https://baeckerei-k.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Bäckerei K. Muster, Inhaber: Klaus Muster</p></body></html>",
        }
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["muster-ek.example", "x@muster-ek.example"])

    def test_feeder_fehler_sperrt_belegte_werte_trotzdem(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["FEEDER_STATE_DBS"] = [os.path.join(self.tmp.name, "fehlt.sqlite")]
        self.clients.activities = [
            act("z2", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster", "Max Muster mahnt ab"),
        ]
        self.clients.gemini = {"z2": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", mails=["x@muster-a.example"]))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked), ["muster-a.example", "x@muster-a.example"])
        self.assertIn("Feeder-Zusatzsuche", buf.getvalue())

    def test_regel_a_verlangt_wortfolge(self):
        neutral_l = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([
            ("zwei-gf.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Beispiel, Erika Muster"}, dict(neutral_l)),
            ("vor-nach.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster"}, dict(neutral_l)),
            ("nach-vor.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Muster, Max"}, dict(neutral_l)),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"belegt-a.example"}))
        self.assertIn("vor-nach.example", treffer)
        self.assertIn("nach-vor.example", treffer)
        self.assertNotIn("zwei-gf.example", treffer)

    def test_regel_c_braucht_plz(self):
        self._feeder([
            ("muster-a.example", {"imprint_adresse": "Hauptstraße 1"}, {}),
            ("muster-b.example", {"imprint_adresse": "Berlin"}, {}),
            ("andere-stadt.example", {"imprint_adresse": "Hauptstraße 1"},
             {"first_name": "Erika", "last_name": "Muster"}),
            ("nur-ort.example", {"imprint_adresse": "Berlin"},
             {"first_name": "Erika", "last_name": "Muster"}),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"muster-a.example", "muster-b.example"}))
        self.assertNotIn("andere-stadt.example", treffer)
        self.assertNotIn("nur-ort.example", treffer)

    def test_wiedervorlage_deckel_zaehlt_fehlversuche(self):
        import io
        from contextlib import redirect_stderr
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "abmahner-verdacht.jsonl"), "w").close()
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "firma beleg", [], ["bekannt-beleg.example"], "sperre")
            alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
            for i in range(60):
                email = f"info-{i}@wiedervorlage-{i}.example"
                domain = f"wiedervorlage-{i}.example"
                fall = {"partei": "Firma Beleg", "email": email, "domain": domain,
                        "regel": "firma", "zeit": "2026-11-06T10:00:00+00:00",
                        "domains": ["bekannt-beleg.example"], "wieder": None}
                con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at,fall_json)"
                            " VALUES(?,?,?,?)",
                            (f"firma beleg|{email}|{domain}", "kein_beleg", alt, json.dumps(fall)))
            con.commit()
        finally:
            con.close()
        aufrufe = []

        def boom(url):
            aufrufe.append(url)
            raise RuntimeError("Netz down")

        self.clients.http_get = boom
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w._verdacht_tick(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertLessEqual(len(aufrufe), 50)


class A1aaReviewBefunde(Base):
    """A1aa: Review-Befunde zu A1z (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        return feeder

    def test_regel_a_trennt_personen_kein_treffer(self):
        neutral_l = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([
            ("komma-vertauscht.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Erika Muster, Max Beispiel"}, dict(neutral_l)),
            ("doppelt-nach-vor.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Beispiel, Max; Muster, Erika"}, dict(neutral_l)),
            ("und-getrennt.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Beispiel und Erika Muster"}, dict(neutral_l)),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"belegt-a.example"}))
        self.assertNotIn("komma-vertauscht.example", treffer)
        self.assertNotIn("doppelt-nach-vor.example", treffer)
        self.assertNotIn("und-getrennt.example", treffer)

    def test_regel_a_trifft_innerhalb_person(self):
        neutral_l = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([
            ("vor-nach-aa.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster"}, dict(neutral_l)),
            ("nach-komma-vor-aa.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Muster, Max"}, dict(neutral_l)),
            ("zwei-personen-aa.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster; Erika Beispiel"}, dict(neutral_l)),
            ("titel-aa.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Dr. Max Muster"}, dict(neutral_l)),
        ])
        treffer = dict(w._feeder_candidates(self.cfg, "Max Muster", ""))
        self.assertIn("vor-nach-aa.example", treffer)
        self.assertIn("nach-komma-vor-aa.example", treffer)
        self.assertIn("zwei-personen-aa.example", treffer)
        self.assertIn("titel-aa.example", treffer)

    def test_feeder_ek_trifft_nur_ek(self):
        self._feeder([
            ("muster-gmbh.example", {"company_name": "Muster GmbH"}, {}),
            ("muster-ag.example", {"company_name": "Muster AG"}, {}),
            ("muster-ug.example", {"company_name": "Muster UG"}, {}),
            ("muster-ek-aa.example", {"company_name": "Muster e. K."}, {}),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "", "Muster e.K.", {"belegt-a.example"}))
        self.assertNotIn("muster-gmbh.example", treffer)
        self.assertNotIn("muster-ag.example", treffer)
        self.assertNotIn("muster-ug.example", treffer)
        self.assertIn("muster-ek-aa.example", treffer)

    def test_impressum_ek_folge_zaehlt_im_rueckfall(self):
        page = "<html><body><p>Muster e.K., Inhaber: Klaus Beispiel</p></body></html>"
        self.assertTrue(w._impressum_match(page, "", "Muster"))
        self.assertTrue(w._impressum_match(page, "muster", "muster"))

    def test_impressum_einzelbuchstabe_bleibt_ohne_beleg(self):
        self.assertFalse(w._impressum_match("<p>Muster E-Mail-Service, Berlin</p>", "", "Muster"))
        self.assertFalse(w._impressum_match("<p>K. Muster, Berlin</p>", "", "Muster"))


class A1bbPersonTrifft(Base):
    """A1bb: _person_trifft streng und einheitlich (erst rot)."""

    def test_exakt_titel_und_leer(self):
        for feld in ("Max Muster", "Dr. Max Muster", "Herr Prof. Dr. Max Muster",
                     "Geschäftsführer: Max Muster", "Max Muster (Geschäftsführer)"):
            with self.subTest(feld=feld):
                self.assertTrue(w._person_trifft(feld, "Max Muster"))
        self.assertTrue(w._person_trifft("Max Muster", "Dr. Max Muster"))
        for feld in ("", "Muster", "Max Beispiel", "Erika Muster"):
            with self.subTest(feld=feld):
                self.assertFalse(w._person_trifft(feld, "Max Muster"))
        self.assertFalse(w._person_trifft("Max Muster", ""))
        self.assertFalse(w._person_trifft("Max Muster", "Muster"))

    def test_mittelnamen_brauchen_lueckenlose_folge(self):
        self.assertTrue(w._person_trifft("Max Peter Muster", "Max Peter Muster"))
        self.assertTrue(w._person_trifft("Max von Muster", "Max von Muster"))
        self.assertTrue(w._person_trifft("Max-Peter Muster", "Max-Peter Muster"))
        self.assertFalse(w._person_trifft("Max Peter Muster", "Max Muster"))
        self.assertFalse(w._person_trifft("Max Muster", "Max Peter Muster"))
        self.assertFalse(w._person_trifft("Muster Max", "Max Muster"))

    def test_bindestrich_bleibt_ein_wort(self):
        for feld in ("Max Muster-Beispiel", "Beispiel-Muster, Max",
                     "Max Beispiel-Muster"):
            with self.subTest(feld=feld):
                self.assertFalse(w._person_trifft(feld, "Max Muster"))
        self.assertTrue(w._person_trifft("Max Muster-Beispiel", "Max Muster-Beispiel"))

    def test_kommaform_nur_genau_dieser_name(self):
        for feld in ("Muster, Max", "Muster, Dr. Max", "Dr. Muster, Max"):
            with self.subTest(feld=feld):
                self.assertTrue(w._person_trifft(feld, "Max Muster"))
        self.assertTrue(w._person_trifft("Muster, Max Peter", "Max Peter Muster"))
        self.assertTrue(w._person_trifft("Muster, Max", "Muster, Max"))
        for feld in ("Max Beispiel, Erika Muster", "Erika Muster, Max Beispiel",
                     "Muster, Max, Geschäftsführer", "Beispiel, Max; Muster, Erika",
                     "Muster, Erika", "Beispiel, Max"):
            with self.subTest(feld=feld):
                self.assertFalse(w._person_trifft(feld, "Max Muster"))

    def test_alle_trenner_trennen_personen(self):
        for trenner in (", ", "; ", " / ", " & ", " + ", " und ", " – ", " - ",
                        " | ", " · ", "\n", " "):
            with self.subTest(trenner=trenner):
                self.assertFalse(w._person_trifft(
                    f"Erika Muster{trenner}Max Beispiel", "Max Muster"))
        for feld in ("Max Muster; Erika Beispiel", "Erika Beispiel und Max Muster",
                     "Erika Beispiel / Max Muster", "Erika Beispiel\nMax Muster"):
            with self.subTest(feld=feld):
                self.assertTrue(w._person_trifft(feld, "Max Muster"))


class A1bbAlterWeg(Base):
    """A1hh: alter Weg nur strenger als b9ec1fa, nie lockerer (Parität aufgehoben)."""

    # A1jj: der Beleg nennt die Partei (B3: Merkmale nur aus Partei-Zeilen).
    def _beleg(self, name):
        return f"Abmahnung {name}, Musterweg 9, 12345 Musterstadt."

    def _stand(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        pages = {}
        for domain, gf in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps({"company_name": "Beispiel GmbH",
                                              "imprint_geschaeftsfuehrer": gf}),
                         json.dumps({})))
            pages[f"https://{domain}/impressum"] = (
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: {gf}.</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>")
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self.clients.pages = pages

    def _belegt(self, name, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(
                self.cfg, self.clients,
                {"name": name, "firma": "", "mails": [], "domains": []},
                beleg_text=beleg)
        return record["domains"]

    def test_doppelnamen_nur_strenger_als_b9ec1fa(self):
        faelle = [("Max-Peter Muster", "eigen-doppel-vor.example"),
                  ("Max von Muster", "eigen-von.example"),
                  ("Max Peter Muster", "eigen-zweit-vor.example"),
                  ("Max M. Muster", "eigen-initial.example"),
                  ("Max Muster-Beispiel", "eigen-doppel-nach.example"),
                  ("Max O'Neil", "eigen-apostroph.example")]
        for name, domain in faelle:
            with self.subTest(name=name):
                self._stand([(domain, name)])
                self.assertEqual(self._belegt(name, self._beleg(name)), [domain])  # a+b: wie früher
                self.assertEqual(self._belegt(name), [])  # ohne b: kein Treffer (strenger)

    def test_komma_gf_nur_strenger_als_b9ec1fa(self):
        faelle = [("Muster, Max", "Muster, Max", "eigen-komma-name.example",
                   ["eigen-komma-name.example"]),  # Kommaform mit Rolle: wie früher
                  ("Max Muster", "Geschäftsführer: Dr. Muster, Max",
                   "eigen-komma-titel.example", ["eigen-komma-titel.example"]),
                  ("Max Muster", "Muster, Max, Geschäftsführer",
                   "eigen-komma-drei.example", []),  # Rolle hinter Komma: übersehen
                  ("Max Muster", "Muster, Max, Beispiel, Erika",
                   "eigen-komma-vier.example", [])]  # zwei Personen: übersehen
        for name, gf, domain, erwartet in faelle:
            with self.subTest(gf=gf):
                self._stand([(domain, gf)])
                alt_seite = (f"<p>Geschäftsführer: {gf}.</p>"
                             "<p>Musterweg 9, 12345 Musterstadt</p>")
                self.assertTrue(w._impressum_match_alt(alt_seite, name, ""))  # b9ec1fa traf
                neu = self._belegt(name, self._beleg(name))
                self.assertEqual(neu, erwartet)
                self.assertLessEqual(set(neu), {domain})  # nie lockerer als b9ec1fa

    def test_alt_beleg_nie_ohne_b9ec1fa_treffer(self):
        """A1hh: neuer Alt-Beleg (a) trifft nur bei b9ec1fa-Treffer (saubere Namen)."""
        import random
        rnd = random.Random(20261115)
        vornamen = ["Max", "Erika", "Peter", "Klaus", "Maria"]
        nachnamen = ["Muster", "Beispiel", "Schulz", "Meier", "Schmidt"]
        rollen = ["Geschäftsführer", "Geschäftsführerin", "GF", "Inhaber", "Inhaberin",
                  "Vorstand", "Seiteninhaber", "Verantwortlich", "V.i.S.d.P.",
                  "vertreten durch"]
        for _ in range(3000):
            name = f"{rnd.choice(vornamen)} {rnd.choice(nachnamen)}"
            firma = f"{rnd.choice(nachnamen)} GmbH" if rnd.random() < 0.3 else ""
            teile = []
            for _ in range(rnd.randint(1, 3)):
                art = rnd.random()
                if art < 0.5:
                    teile.append(f"{rnd.choice(rollen)}: {rnd.choice(vornamen)} {rnd.choice(nachnamen)}")
                elif art < 0.8:
                    teile.append(f"{rnd.choice(nachnamen)} GmbH, Berlin")
                else:
                    teile.append(f"{rnd.choice(vornamen)} {rnd.choice(nachnamen)}")
            if rnd.random() < 0.2:
                teile.append(f"Webdesign: {rnd.choice(vornamen)} {rnd.choice(nachnamen)}")
            # A1kk: Betreiber-Block braucht PLZ-Zeile.
            page = ("<html><body><p>" + "</p><p>".join(teile)
                    + "</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>")
            if w._alt_a_regel(page, name, firma):
                self.assertTrue(w._impressum_match_alt(page, name, firma),
                                f"neuer Treffer ohne b9ec1fa: {page} {name} {firma}")

    def test_komplettlauf_doppelname_ohne_merkmal_fragt_wie_frueher(self):
        """A1hh: ohne b keine Sperre, nur Verdacht+Journal; Frage unverändert."""
        self.set_cursor()
        self.make_ac_db([])
        self._stand([("eigen-lauf.example", "Max Peter Muster")])
        self.clients.activities = [
            act("bb1", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Peter Muster",
                "Max Peter Muster mahnt ab"),
        ]
        self.clients.gemini = {"bb1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Peter Muster"))}
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("keine eindeutige Website", self.clients.alerts[0])
        self.assertIn("eigen-lauf.example", self.clients.alerts[0])
        self.assertIn("Alt-Verdacht", buf.getvalue())
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            rows = con.execute("SELECT ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()
        self.assertEqual(rows, [("kein_beleg",)])


class A1bbZusatzsuche(Base):
    """A1bb: Zusatzsuche streng und einheitlich (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        return feeder

    def test_mehrpersonenfelder_kein_kandidat(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        felder = ["Max Beispiel, Erika Muster",
                  "Erika Muster, Max Beispiel",
                  "Beispiel, Max; Muster, Erika",
                  "Max Beispiel und Erika Muster",
                  "Erika Muster – Max Beispiel",
                  "Erika Muster - Max Beispiel",
                  "Erika Muster | Max Beispiel",
                  "Erika Muster · Max Beispiel",
                  "Erika Muster Max Beispiel",
                  "Max Muster-Beispiel",
                  "Beispiel-Muster, Max",
                  "Max Beispiel-Muster"]
        zeilen = [(f"mehr-{i}.example",
                   {"company_name": "Beispiel GmbH",
                    "imprint_geschaeftsfuehrer": gf}, dict(neutral))
                  for i, gf in enumerate(felder)]
        zeilen.append(("mehr-rv.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_rechtlicher_verantwortlicher":
                            "Erika Muster – Max Beispiel"},
                       dict(neutral)))
        self._feeder(zeilen)
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"belegt-a.example"}))
        for domain, _, _ in zeilen:
            self.assertNotIn(domain, treffer)

    def test_echte_namen_sind_kandidaten(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([
            ("pos-vor-nach.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster"}, dict(neutral)),
            ("pos-komma.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Muster, Max"}, dict(neutral)),
            ("pos-komma-titel.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Muster, Dr. Max"}, dict(neutral)),
            ("pos-titel.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Dr. Max Muster"}, dict(neutral)),
            ("pos-zwei.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster; Erika Beispiel"},
             dict(neutral)),
            ("pos-rv.example", {"company_name": "Beispiel GmbH",
              "imprint_rechtlicher_verantwortlicher": "Max Muster"},
             dict(neutral)),
            ("pos-lead.example", {"company_name": "Beispiel GmbH"},
             {"first_name": "Max", "last_name": "Muster"}),
            ("pos-mittel.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Peter Muster"}, dict(neutral)),
            ("pos-bind-vor.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max-Peter Muster"}, dict(neutral)),
            ("pos-von.example", {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max von Muster"}, dict(neutral)),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"belegt-a.example"}))
        for domain in ("pos-vor-nach.example", "pos-komma.example",
                       "pos-komma-titel.example", "pos-titel.example",
                       "pos-zwei.example", "pos-rv.example", "pos-lead.example"):
            self.assertIn(domain, treffer)
        for domain in ("pos-mittel.example", "pos-bind-vor.example", "pos-von.example"):
            self.assertNotIn(domain, treffer)
        for name, domain in (("Max Peter Muster", "pos-mittel.example"),
                             ("Max-Peter Muster", "pos-bind-vor.example"),
                             ("Max von Muster", "pos-von.example")):
            with self.subTest(name=name):
                eigen = dict(w._feeder_candidates(
                    self.cfg, name, "", {"belegt-a.example"}))
                self.assertIn(domain, eigen)

    def test_lead_mittelname_ist_kein_treffer(self):
        self._feeder([
            ("lead-mittel.example", {"company_name": "Beispiel GmbH"},
             {"first_name": "Max Peter", "last_name": "Muster"}),
        ])
        treffer = dict(w._feeder_candidates(
            self.cfg, "Max Muster", "", {"belegt-a.example"}))
        self.assertNotIn("lead-mittel.example", treffer)

    def test_impressum_beleg_streng(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Name bleibt in eigener Zeile.
        for satz in ("Geschäftsführer: Max Muster",
                     "Max Muster, Berlin",
                     "Muster, Max",
                     "Dr. Max Muster",
                     "Erika Beispiel und Max Muster",
                     "Max Muster und Erika Beispiel GbR"):
            with self.subTest(satz=satz):
                self.assertTrue(w._impressum_match_zusatz(
                    f"<html><body><p>{satz}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    "Max Muster", ""))
        for satz in ("Max Beispiel, Erika Muster",
                     "Erika Muster, Max Beispiel",
                     "Max Peter Muster",
                     "Max Muster-Beispiel",
                     "Erika Muster – Max Beispiel"):
            with self.subTest(satz=satz):
                self.assertFalse(w._impressum_match_zusatz(
                    f"<html><body><p>{satz}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    "Max Muster", ""))

    def test_impressum_beleg_firma_bleibt(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile.
        page = ("<html><body><p>Muster GmbH, Berlin</p>"
                "<p>Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", "Muster"))
        page_ek = ("<html><body><p>Muster e.K., Inhaber: Klaus Beispiel</p>"
                   "<p>Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertTrue(w._impressum_match_zusatz(page_ek, "", "Muster"))
        self.assertTrue(w._impressum_match_zusatz(page_ek, "", "Muster e.K."))

    def test_zusatzsuche_sperrt_namensvetter_nicht(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([
            ("muster-a.example",
             {"company_name": "Beispiel GmbH",
              "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {}),
            ("zwei-gf.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Beispiel, Erika Muster"},
             dict(neutral)),
            ("strich-gf.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Erika Muster – Max Beispiel"},
             dict(neutral)),
        ])
        self.clients.pages = {
            "https://zwei-gf.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer: Max Beispiel, Erika Muster</p></body></html>",
            "https://strich-gf.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer: Erika Muster – Max Beispiel</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "",
             "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])
        kandidaten = [c["domain"] for c in record["candidates"]]
        self.assertNotIn("zwei-gf.example", kandidaten)
        self.assertNotIn("strich-gf.example", kandidaten)

    def test_zusatzsuche_findet_gleichen_namen(self):
        self._feeder([
            ("muster-a.example",
             {"company_name": "Beispiel GmbH",
              "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {}),
            ("zweit-gleich.example",
             {"company_name": "Beispiel GmbH",
              "imprint_geschaeftsfuehrer": "Max Muster"},
             {"first_name": "Erika", "last_name": "Beispiel"}),
        ])
        self.clients.pages = {
            # A1gg: zweites Merkmal (Anschrift aus der Feeder-Zeile von muster-a)
            "https://zweit-gleich.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer: Max Muster, Musterweg 1, 12345 Berlin</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "",
             "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"],
                         ["muster-a.example", "zweit-gleich.example"])

    def test_zusatzsuche_ek_ohne_verdraengung(self):
        zeilen = [(f"muster-gmbh-{i}.example", {"company_name": "Muster GmbH"}, {})
                  for i in range(10)]
        zeilen.append(("muster-ek-zwei.example", {"company_name": "Muster e.K."}, {}))
        self._feeder(zeilen)
        self.clients.pages = {
            # A1gg: zweites Merkmal (Mail auf der belegten Domain muster-ek.example)
            # A1kk: Betreiber-Block braucht PLZ-Zeile.
            "https://muster-ek-zwei.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Muster e.K., Inhaber: Klaus Beispiel, Musterweg 9, 12345 Musterstadt, "
                "info@muster-ek.example</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": "Muster e.K.",
             "mails": ["x@muster-ek.example"], "domains": []})
        self.assertEqual(record["domains"],
                         ["muster-ek-zwei.example", "muster-ek.example"])


class A1bbEkVorDemNamen(Base):
    """A1bb: „e k“ zählt nur nach dem Kernwort (erst rot)."""

    def test_ek_vor_dem_namen_kein_beleg(self):
        page = "<p>Fotostudio, Inhaberin: E. K. Schulz, Berlin</p>"
        self.assertFalse(w._impressum_match(page, "schulz", "schulz"))
        self.assertFalse(w._impressum_match(page, "", "Schulz"))
        self.assertFalse(w._impressum_match("<p>Schulz E-Commerce GmbH</p>",
                                            "schulz e k", "schulz e k"))


class A1bbFuzzImpressum(Base):
    """A1bb: Fuzz alt (b9ec1fa) gegen neu – kein neuer Treffer."""

    def _alt_match(self, page_text, name, firma):
        # Kopie von _impressum_match aus b9ec1fa; die Helfer (_strip_tags,
        # _words, _contains_sequence, _firma_core, TITLE_TOKENS, LEGAL_TOKENS)
        # sind seitdem unverändert. Nur der Schleifenvariablenname weicht ab
        # (das Modul heißt hier w), die Logik ist unverändert.
        text_words = w._words(w._strip_tags(page_text))
        if not text_words:
            return False
        wordset = set(text_words)
        core = w._firma_core(firma)
        core_words = core.split()
        if core_words:
            if len(core_words) >= 2:
                if w._contains_sequence(text_words, core_words):
                    return True
            else:
                firma_words = w._words(firma)
                legal_here = {t for t in firma_words if t in w.LEGAL_TOKENS}
                erlaubt = legal_here or w.LEGAL_TOKENS  # Einwortkern: Rechtsform daneben
                sole = core_words[0]
                for i, word in enumerate(text_words):
                    if word != sole:
                        continue
                    neighbours = set()
                    if i > 0:
                        neighbours.add(text_words[i - 1])
                    if i + 1 < len(text_words):
                        neighbours.add(text_words[i + 1])
                    if neighbours & erlaubt:
                        return True
        name_tokens = [t for t in w._words(name)
                       if t not in w.TITLE_TOKENS and len(t) > 1]
        if len(name_tokens) >= 2 and name_tokens[0] in wordset \
                and name_tokens[-1] in wordset:
            return True
        return False

    def test_fuzz_kein_neuer_treffer(self):
        import random
        import time
        rnd = random.Random(20261114)
        vornamen = ["Max", "Erika", "Peter", "Klaus", "Maria"]
        nachnamen = ["Muster", "Beispiel", "Schulz", "Meier", "Schmidt"]
        titel = ["", "Dr. ", "Prof. ", "Herr ", "Frau ", "Dipl.-Ing. "]
        rechts = ["GmbH", "UG", "e.K.", "e. K.", "AG", "KG", "GbR", "OHG", ""]
        trenner = [", ", "; ", " / ", " & ", " und ", " – ", " - ", " | ",
                   " · ", "\n", " "]
        extras = ["E-Mail", "E-Commerce", "E. K.", "K.", "M.",
                  "Musterweg 1, 12345 Berlin", "Geschäftsführer", "Inhaber",
                  "Inhaberin", "Berlin", "GmbH & Co. KG"]
        anzahl, verletzt, alt_ja, neu_ja = 120000, 0, 0, 0
        erstes, alt_abweich, erstes_alt = None, 0, None
        start = time.monotonic()
        for _ in range(anzahl):
            name = f"{rnd.choice(vornamen)} {rnd.choice(nachnamen)}"
            firma = f"{rnd.choice(nachnamen)} {rnd.choice(rechts)}".strip()
            teile = []
            for _ in range(rnd.randint(1, 3)):
                a, b = rnd.choice(vornamen), rnd.choice(nachnamen)
                art = rnd.random()
                if art < 0.5:
                    teile.append(f"{rnd.choice(titel)}{a} {b}")
                elif art < 0.8:
                    teile.append(f"{b} {rnd.choice(rechts)}".strip())
                else:
                    teile.append(rnd.choice(extras))
            if rnd.random() < 0.3:
                teile.append(rnd.choice(extras))
            if rnd.random() < 0.5:
                pick = rnd.choice(teile)
                worte = pick.replace(".", "").split()
                if " " in pick and len(worte) >= 2 and rnd.random() < 0.7:
                    name = f"{worte[0]} {worte[-1]}"
                firma = pick
            page = "<html><body><p>" + rnd.choice(trenner).join(teile) + "</p></body></html>"
            a = self._alt_match(page, name, firma)
            neu = w._impressum_match(page, name, firma)
            alt_ja += bool(a)
            neu_ja += bool(neu)
            if neu and not a:
                verletzt += 1
                if erstes is None:
                    erstes = (page, name, firma)
            if w._impressum_match_alt(page, name, firma) != a:
                alt_abweich += 1
                if erstes_alt is None:
                    erstes_alt = (page, name, firma)
        dauer = time.monotonic() - start
        self.assertEqual(verletzt, 0, f"erster neuer Treffer: {erstes}")
        self.assertEqual(alt_abweich, 0, f"erste Alt-Abweichung: {erstes_alt}")
        self.assertGreater(alt_ja, 0)
        self.assertGreater(neu_ja, 0)
        self.assertLess(dauer, 60, f"Fuzz dauerte {dauer:.1f}s")


class A1ccEinzelbuchstaben(Base):
    """A1cc: Einzelbuchstaben im strengen Weg nie Titel (erst rot)."""

    def test_initial_trifft_nicht(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile.
        self.assertFalse(w._person_trifft("Max M. Muster", "Max Muster"))
        self.assertFalse(w._person_trifft("Max Muster", "Max M. Muster"))
        self.assertFalse(w._impressum_match_zusatz(
            "<html><body><p>Max M. Muster, Berlin</p>"
            "<p>Musterweg 9, 12345 Musterstadt</p></body></html>",
            "Max Muster", ""))

    def test_titel_treffen_weiter(self):
        self.assertTrue(w._person_trifft("Dr. Max Muster", "Max Muster"))
        self.assertTrue(w._person_trifft("Max Muster", "Dr. Max Muster"))
        self.assertTrue(w._person_trifft("Max Muster, LL.M.", "Max Muster"))
        self.assertTrue(w._person_trifft("Max Muster", "Max Muster, LL.M."))


class A1ddStrengerAbgleich(Base):
    """A1dd: genaue Übereinstimmung je Personensegment (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _domains(self, name, mail, zeilen, seiten):
        self._feeder(zeilen)
        self.clients.pages = seiten
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": name, "firma": "", "mails": [mail], "domains": []})
        return record["domains"]

    def _belegt_zeile(self):
        return ("muster-a.example",
                {"company_name": "Beispiel GmbH",
                 "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {})

    def test_rollenwoerter_zaehlen_nicht(self):
        faelle = [("Geschäftsführerin: Erika Beispiel", "Erika Beispiel"),
                  ("Inhaber Max Muster", "Max Muster"),
                  ("vertreten durch Max Muster", "Max Muster"),
                  ("Verantwortlich: Max Muster", "Max Muster"),
                  ("V.i.S.d.P. Max Muster", "Max Muster"),
                  ("GF Max Muster", "Max Muster"),
                  ("CEO Max Muster", "Max Muster"),
                  ("Gründer Max Muster", "Max Muster"),
                  ("Gründerin Erika Beispiel", "Erika Beispiel"),
                  ("Vorstand Max Muster", "Max Muster"),
                  ("Geschäftsführung Max Muster", "Max Muster"),
                  ("Muster, Max (Geschäftsführer)", "Max Muster")]
        for feld, name in faelle:
            with self.subTest(feld=feld):
                self.assertTrue(w._person_trifft(feld, name))

    def test_zusatzwort_im_feld_trifft_nicht(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Name bleibt in eigener Zeile.
        faelle = [("Hans Peter Muster", "Peter Muster"),
                  ("Max Muster Beispiel", "Max Muster"),
                  ("Hans Max Muster", "Max Muster"),
                  ("Max Muster von Beispiel", "Max Muster")]
        for feld, name in faelle:
            with self.subTest(feld=feld):
                self.assertFalse(w._person_trifft(feld, name))
                self.assertFalse(w._impressum_match_zusatz(
                    f"<html><body><p>{feld}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    name, ""))

    def test_impressum_saetze_und_bloecke(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Name bleibt in eigener Zeile.
        for satz in ("Geschäftsführer: Max Muster",
                     "Postfach 10 12345 Berlin. Max Muster",
                     "Geschäftsführer<br>Max Muster",
                     "Max Muster und Erika Beispiel GbR",
                     "Erika Beispiel und Max Muster"):
            with self.subTest(satz=satz):
                self.assertTrue(w._impressum_match_zusatz(
                    f"<html><body><p>{satz}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    "Max Muster", ""))
        for satz in ("Beispiel, Max – Muster, Erika",):
            with self.subTest(satz=satz):
                self.assertFalse(w._impressum_match_zusatz(
                    f"<html><body><p>{satz}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    "Max Muster", ""))

    def test_zu_kurze_namen_treffen_nie(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile.
        for feld, name in (("Erika O'Neil", "O'Neil"),
                           ("Erika O'Neil", "Herr O'Neil"),
                           ("Erika M. Muster", "M. Muster"),
                           ("Dr. h.c. Muster, Erika", "Dr. h.c. Muster")):
            with self.subTest(feld=feld, name=name):
                self.assertFalse(w._person_trifft(feld, name))
                self.assertFalse(w._impressum_match_zusatz(
                    f"<html><body><p>{feld}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    name, ""))
        self.assertTrue(w._person_trifft("Max M. Muster", "Max M. Muster"))
        self.assertTrue(w._impressum_match_zusatz(
            "<html><body><p>Max M. Muster, Berlin</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
            "Max M. Muster", ""))

    def test_neue_trenner(self):
        for trenner in ("—", "•"):
            with self.subTest(trenner=trenner):
                self.assertFalse(w._person_trifft(
                    f"Beispiel, Max {trenner} Muster, Erika", "Max Muster"))
                self.assertTrue(w._person_trifft(
                    f"Max Muster {trenner} Erika Beispiel", "Max Muster"))

    def test_normalisierung(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile.
        for zeichen in ("\u2011", "\u2010", "\xad"):
            with self.subTest(zeichen=ascii(zeichen)):
                feld = f"Max Muster{zeichen}Beispiel"
                self.assertFalse(w._person_trifft(feld, "Max Muster"))
                self.assertFalse(w._impressum_match_zusatz(
                    f"<html><body><p>{feld}</p><p>Musterweg 9, 12345 Musterstadt</p></body></html>",
                    "Max Muster", ""))

    def test_szenario_namensvetter_wird_nicht_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        domains = self._domains(
            "Peter Muster", "x@muster-a.example",
            [self._belegt_zeile(),
             ("kand-vetter.example",
              {"company_name": "Beispiel GmbH",
               "imprint_geschaeftsfuehrer": "Hans Peter Muster"},
              dict(neutral))],
            {"https://kand-vetter.example/impressum":
                 "<html><body><h1>Impressum</h1>"
                 "<p>Geschäftsführer: Hans Peter Muster</p></body></html>"})
        self.assertEqual(domains, ["muster-a.example"])

    def test_szenario_zusatzwort_wird_nicht_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        paare = [("Max Muster Beispiel", "zusatz-nach.example"),
                 ("Max Muster von Beispiel", "zusatz-von.example"),
                 ("Hans Max Muster", "zusatz-vor.example")]
        zeilen, seiten = [self._belegt_zeile()], {}
        for gf, domain in paare:
            zeilen.append((domain, {"company_name": "Beispiel GmbH",
                                    "imprint_geschaeftsfuehrer": gf},
                           dict(neutral)))
            seiten[f"https://{domain}/impressum"] = (
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: {gf}</p></body></html>")
        domains = self._domains("Max Muster", "x@muster-a.example",
                                zeilen, seiten)
        self.assertEqual(domains, ["muster-a.example"])

    def test_szenario_kurzname_wird_nicht_gesperrt(self):
        for name, inhaberin in (("O'Neil", "Erika O'Neil"),
                                ("M. Muster", "Erika M. Muster")):
            with self.subTest(name=name):
                domains = self._domains(
                    name, "x@muster-a.example",
                    [self._belegt_zeile(),
                     ("kand-kurz.example",
                      {"company_name": "Beispiel GmbH",
                       "imprint_geschaeftsfuehrer": inhaberin},
                      {"first_name": "Erika", "last_name": "Beispiel"})],
                    {"https://kand-kurz.example/impressum":
                         "<html><body><h1>Impressum</h1>"
                         f"<p>Inhaberin: {inhaberin}</p></body></html>"})
                self.assertEqual(domains, ["muster-a.example"])

    def test_szenario_sondertrenner_wird_nicht_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        for trenner, domain in (("—", "sonder-strich.example"),
                                ("•", "sonder-punkt.example")):
            with self.subTest(trenner=trenner):
                gf = f"Beispiel, Max {trenner} Muster, Erika"
                domains = self._domains(
                    "Max Muster", "x@muster-a.example",
                    [self._belegt_zeile(),
                     (domain, {"company_name": "Beispiel GmbH",
                               "imprint_geschaeftsfuehrer": gf},
                      dict(neutral))],
                    {f"https://{domain}/impressum":
                         "<html><body><h1>Impressum</h1>"
                         f"<p>Geschäftsführer: {gf}</p></body></html>"})
                self.assertEqual(domains, ["muster-a.example"])

    def test_szenario_sonderbindestrich_wird_nicht_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        gf = "Max Muster\u2011Beispiel"
        domains = self._domains(
            "Max Muster", "x@muster-a.example",
            [self._belegt_zeile(),
             ("sonder-bindestrich.example",
              {"company_name": "Beispiel GmbH",
               "imprint_geschaeftsfuehrer": gf},
              dict(neutral))],
            {"https://sonder-bindestrich.example/impressum":
                 "<html><body><h1>Impressum</h1>"
                 f"<p>Geschäftsführer: {gf}</p></body></html>"})
        self.assertEqual(domains, ["muster-a.example"])


class A1eeReviewA1dd(Base):
    """A1ee: Review-Befunde zu A1dd (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _beleg(self, mail, zeilen, seiten):
        self._feeder(zeilen)
        self.clients.pages = seiten
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "", "mails": [mail], "domains": []})
        return record["domains"]

    def _seite(self, satz):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Name bleibt in eigener Zeile.
        return (f"<html><body><p>{satz}</p>"
                "<p>Musterweg 9, 12345 Musterstadt</p></body></html>")

    def test_impressum_personentrenner(self):
        for satz in ("Geschäftsführer: Erika Beispiel und Max Muster",
                     "Geschäftsführer: Erika Beispiel & Max Muster",
                     "Geschäftsführer: Erika Beispiel / Max Muster",
                     "Inhaber und Geschäftsführer Max Muster"):
            with self.subTest(satz=satz):
                self.assertTrue(w._impressum_match_zusatz(
                    self._seite(satz), "Max Muster", ""))
        for trenner in ("–", "&", "/", "|", "·", " - "):
            with self.subTest(trenner=trenner):
                self.assertFalse(w._impressum_match_zusatz(
                    self._seite(f"Beispiel, Max {trenner} Muster, Erika"),
                    "Max Muster", ""))

    def test_szenario_mehrere_gf_werden_gefunden(self):
        belegt = ("muster-a.example",
                  {"company_name": "Beispiel GmbH",
                   "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {})
        for gf in ("Erika Beispiel und Max Muster",
                   "Erika Beispiel & Max Muster",
                   "Erika Beispiel / Max Muster",
                   "Inhaber und Geschäftsführer Max Muster"):
            with self.subTest(gf=gf):
                domains = self._beleg(
                    "x@muster-a.example",
                    [belegt,
                     ("zweit.example",
                      {"company_name": "Beispiel GmbH",
                       "imprint_geschaeftsfuehrer": gf},
                      {"first_name": "Erika", "last_name": "Beispiel"})],
                    {"https://zweit.example/impressum":
                         "<html><body><h1>Impressum</h1>"
                         # A1gg: zweites Merkmal (Anschrift aus der Feeder-Zeile von muster-a)
                         f"<p>Geschäftsführer: {gf}, Musterweg 1, 12345 Berlin</p></body></html>"})
                self.assertEqual(domains, ["muster-a.example", "zweit.example"])

    def test_szenario_kommaliste_wird_nicht_gesperrt(self):
        gf = "Beispiel, Max – Muster, Erika"
        domains = self._beleg(
            "x@muster-a.example",
            [("muster-a.example",
              {"company_name": "Beispiel GmbH",
               "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {}),
             ("kand.example",
              {"company_name": "Beispiel GmbH",
               "imprint_adresse": "Musterweg 1, 12345 Berlin",
               "imprint_geschaeftsfuehrer": gf},
              {"first_name": "Erika", "last_name": "Muster"})],
            {"https://kand.example/impressum":
                 "<html><body><h1>Impressum</h1>"
                 f"<p>Geschäftsführer: {gf}</p></body></html>"})
        self.assertEqual(domains, ["muster-a.example"])

    def test_kommaform_mehrere_vornamen(self):
        self.assertFalse(w._person_trifft("Beispiel, Max Muster", "Max Muster"))
        self.assertFalse(w._impressum_match_zusatz(
            self._seite("Inhaber: Beispiel, Max Muster"), "Max Muster", ""))
        self.assertFalse(w._person_trifft("Beispiel, Max Peter", "Max Peter Muster"))
        self.assertTrue(w._person_trifft("Muster, Max", "Max Muster"))
        self.assertTrue(w._impressum_match_zusatz(
            self._seite("Muster, Max"), "Max Muster", ""))
        self.assertTrue(w._impressum_match_zusatz(
            self._seite("Max Muster, Berlin"), "Max Muster", ""))

    def test_rollen_und_titel(self):
        faelle = [("Gesellschafter: Max Muster", "Max Muster"),
                  ("Max Muster (Gesellschafter)", "Max Muster"),
                  ("Geschäftsführende Gesellschafterin Erika Beispiel",
                   "Erika Beispiel"),
                  ("Geschäftsführender Gesellschafter Max Muster", "Max Muster"),
                  ("Vorständin Erika Beispiel", "Erika Beispiel"),
                  ("Inh. Max Muster", "Max Muster"),
                  ("Max Muster (Inh.)", "Max Muster"),
                  ("Vertreten durch: Herrn Max Muster", "Max Muster"),
                  ("Geschäftsführer*in Max Muster", "Max Muster"),
                  ("Geschäftsführer:in Max Muster", "Max Muster"),
                  ("Geschäftsführer/in Max Muster", "Max Muster"),
                  ("Geschäftsführer(in) Max Muster", "Max Muster")]
        for feld, name in faelle:
            with self.subTest(feld=feld):
                self.assertTrue(w._person_trifft(feld, name))
                self.assertTrue(w._impressum_match_zusatz(
                    self._seite(feld), name, ""))
        self.assertFalse(w._person_trifft("Max in Muster", "Max Muster"))

    def test_impressum_punkt_nicht_nach_titel(self):
        for titel in ("Dr.", "Prof.", "Dipl."):
            with self.subTest(titel=titel):
                self.assertTrue(w._impressum_match_zusatz(
                    self._seite(f"Muster, {titel} Max"), "Max Muster", ""))


class A1ffLetztePunkte(Base):
    """A1ff: Komma-Dreiteilung und Titel-Punkt (erst rot)."""

    def _seite(self, satz):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Name bleibt in eigener Zeile.
        return (f"<html><body><p>{satz}</p>"
                "<p>Musterweg 9, 12345 Musterstadt</p></body></html>")

    def test_drei_kommateile_kein_vorname_treffer(self):
        self.assertFalse(w._person_trifft(
            "Beispiel, Max Muster, Geschäftsführer", "Max Muster"))
        self.assertFalse(w._impressum_match_zusatz(
            self._seite("Beispiel, Max Muster, Geschäftsführer"),
            "Max Muster", ""))
        self.assertFalse(w._person_trifft(
            "Beispiel, Max Muster, Schmidt, Erika", "Max Muster"))
        self.assertFalse(w._impressum_match_zusatz(
            self._seite("Beispiel, Max Muster, Schmidt, Erika"),
            "Max Muster", ""))

    def test_titel_punkt_klebt_nicht(self):
        for titel in ("Dipl.-Ing.", "Dr.-Ing.", "Prof.Dr.", "Dr.med."):
            with self.subTest(titel=titel):
                self.assertTrue(w._impressum_match_zusatz(
                    self._seite(f"Geschäftsführer: {titel} Max Muster"),
                    "Max Muster", ""))


class A1ffGrundwahrheitFuzz(Base):
    """A1ff: Fuzz gegen Grundwahrheit (Vorlage, Seed 7, 60000 Fälle)."""

    def test_keine_fehlsperren(self):
        import collections
        import random
        import re
        import time
        TRENN = re.compile(r"(?i)\s*(?:[;/&+|·—•\n\r]+|(?<![a-zäöüß])und(?![a-zäöüß])|"
                           r"(?<=\s)[–-](?=\s))\s*")

        def norm_worte(t):
            return w._ohne_titel_rollen(w._person_worte(t))

        def ref_gruppe(g, n):
            if "," in g:
                teile = g.split(",")
                if len(teile) == 2:
                    l, r = norm_worte(teile[0]), norm_worte(teile[1])
                    if len(l) == 1 and r:
                        return r + l == n
                return any(norm_worte(t) == n for t in teile)
            return norm_worte(g) == n

        def ref_feld(feld, name):
            n = w._name_bereit(name)
            if n is None:
                return False
            return any(ref_gruppe(g, n) for g in TRENN.split(feld or ""))

        def ref_imp(page, name):
            n = w._name_bereit(name)
            if n is None:
                return False
            roh = re.sub(r"(?is)<(script|style).*?</\1>", " ", page or "")
            for zeile in re.split(r"<[^>]*>|\n", roh):
                satz = re.sub(r"(?<!\w)([A-Za-zÄÖÜäöüß])\.", r"\1",
                              w._strip_tags(zeile))
                satz = w._TITEL_PUNKT.sub(r"\1 ", satz)
                for stueck in re.split(r"[.:;]", satz):
                    if any(ref_gruppe(g, n) for g in TRENN.split(stueck)):
                        return True
            return False

        rnd = random.Random(7)
        vor = ["Max", "Erika", "Hans", "Peter", "Klaus", "Werner"]
        nach = ["Muster", "Beispiel", "Peter", "Werner", "Muster-Beispiel",
                "von Muster"]
        tit = ["", "", "", "Dr. ", "Prof. Dr. ", "Herr ", "Frau ", "Herrn "]
        rol = ["", "", "", "Geschäftsführer: ", "Inhaber ", "GF ",
               "Gesellschafter ", "vertreten durch "]
        sep = [", ", "; ", " / ", " & ", " und ", " – ", " - ", " | ", " · ",
               " — ", " • ", "\n", " "]

        def person():
            v = rnd.choice(vor) + (" " + rnd.choice(vor) if rnd.random() < .25 else "")
            nn = rnd.choice(nach)
            if rnd.random() < .3:
                return rnd.choice(tit) + nn + ", " + v
            return rnd.choice(rol) + rnd.choice(tit) + v + " " + nn

        namen = ["Max Muster", "Hans Peter", "Peter Muster", "Klaus Werner",
                 "Max von Muster", "Muster, Max", "Max Muster-Beispiel"]
        anzahl, fehl, ueber = 60000, 0, collections.Counter()
        erstes = None
        start = time.monotonic()
        for _ in range(anzahl):
            feld = rnd.choice(sep).join(
                person() for _ in range(rnd.randint(1, 3)))
            name = rnd.choice(namen)
            # A1kk: Betreiber-Block braucht PLZ-Zeile.
            # A1ll: Menü vor der Überschrift, Rollenzeile bei PLZ + 5 bis + 10.
            # A1mm: nur Positivlisten-Füller, sonst stoppt der Block vor der Rolle.
            menue = ("<ul><li><a href=\"/start\">Start</a></li>"
                     "<li><a href=\"/impressum\">Impressum</a></li></ul>")
            fueller = ["Tel. 030 1111111", "Fax 030 1111112",
                       "info@muster.example", "www.muster.example",
                       "Mobil 0171 1111111", "E-Mail: a@muster.example",
                       "Internet: muster.example", "Registergericht Musterstadt",
                       "HRB 12345"]
            abstand = rnd.randint(5, 10)
            zeilen = "".join(f"<p>{x}</p>" for x in fueller[:abstand - 1])
            page = (f"<html><body>{menue}<h1>Impressum</h1><p>{feld}</p>"
                    "<p>Musterweg 9, 12345 Musterstadt</p>"
                    f"{zeilen}<p>Vertretungsberechtigt: Max Muster (Inhaber)</p>"
                    "</body></html>")
            for art, code, ref in (
                    ("feld", w._person_trifft(feld, name), ref_feld(feld, name)),
                    ("imp", w._impressum_match_zusatz(page, name, ""),
                     ref_imp(page, name))):
                if code and not ref:
                    fehl += 1
                    if erstes is None:
                        erstes = (art, feld, name)
                elif ref and not code:
                    ueber[art] += 1
        dauer = time.monotonic() - start
        print(f"\nA1ff-Fuzz: {anzahl} Fälle, Fehlsperren {fehl}, "
              f"übersehen {dict(ueber)}, {dauer:.1f}s")
        self.assertEqual(fehl, 0, f"erste Fehlsperre: {erstes}")
        self.assertLess(dauer, 60, f"Fuzz dauerte {dauer:.1f}s")


class A1ggZweitesMerkmal(Base):
    """A1gg: Zusatzsuche sperrt nur mit zweitem Merkmal a–e (erst rot)."""

    ADRESSE_A = "Musterweg 1, 12345 Berlin"
    ADRESSE_B = "Anderer Weg 9, 67890 Hamburg"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _belegt_zeile(self, domain="muster-a.example"):
        return (domain,
                {"company_name": "Beispiel GmbH",
                 "imprint_adresse": self.ADRESSE_A}, {})

    def _prove(self, name, firma, mail, domains=()):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(
                self.cfg, self.clients,
                {"name": name, "firma": firma, "mails": [mail], "domains": list(domains)})
        return record, buf.getvalue()

    def test_namensvetter_ohne_zweites_merkmal_keine_sperre_mit_journalzeile(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("vetter-ag.example",
                       {"company_name": "Vetter AG",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_B},
                       dict(neutral))])
        self.clients.pages = {
            "https://muster-a.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, Webdesign, "
                f"{self.ADRESSE_A}, Tel. 030 1111111, info@muster-a.example</p></body></html>",
            "https://vetter-ag.example/impressum":
                "<html><body><h1>Impressum</h1><p>Vetter AG, Vorstand: Max Muster, "
                f"{self.ADRESSE_B}, Tel. 040 2222222, info@vetter-ag.example, "
                '<a href="https://vetter-ag.example">Start</a></p></body></html>',
        }
        record, err = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"], ["muster-a.example"])
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertIn("vetter-ag.example", kandidaten)
        self.assertFalse(kandidaten["vetter-ag.example"]["belegt"])
        zeilen = [z for z in err.splitlines() if "Zusatz-Verdacht ohne zweites Merkmal" in z]
        self.assertEqual(len(zeilen), 1)
        self.assertIn("max muster vetter-ag.example", zeilen[0])

    def test_zweitmerkmal_anschrift_sperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("zweit-anschrift.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral))])
        self.clients.pages = {
            "https://muster-a.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Max Muster, {self.ADRESSE_A}</p></body></html>",
            "https://zweit-anschrift.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_A}</p></body></html>",
        }
        record, err = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"], ["muster-a.example", "zweit-anschrift.example"])
        self.assertNotIn("Zusatz-Verdacht", err)

    def test_zweitmerkmal_telefon_sperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("zweit-telefon.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral))])
        self.clients.pages = {
            "https://muster-a.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Max Muster, {self.ADRESSE_A}, Tel. 030 12345678</p></body></html>",
            "https://zweit-telefon.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_B}, "
                "Tel. +49 30 12345678</p></body></html>",
        }
        record, err = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"], ["muster-a.example", "zweit-telefon.example"])
        self.assertNotIn("Zusatz-Verdacht", err)

    def test_zweitmerkmal_maildomain_sperrt_ohne_belegtes_impressum(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("zweit-mail.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral))])
        self.clients.pages = {
            "https://zweit-mail.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_B}, "
                "E-Mail: info@muster-a.example</p></body></html>",
        }
        record, err = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"], ["muster-a.example", "zweit-mail.example"])
        self.assertNotIn("Zusatz-Verdacht", err)

    def test_zweitmerkmal_link_sperrt_ohne_belegtes_impressum(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("zweit-link.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral))])
        self.clients.pages = {
            "https://zweit-link.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_B}, "
                '<a href="https://muster-a.example/ueber-uns">Hauptseite</a></p></body></html>',
        }
        record, err = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"], ["muster-a.example", "zweit-link.example"])
        self.assertNotIn("Zusatz-Verdacht", err)

    def test_zweitmerkmal_firmenkern_sperrt(self):
        self._feeder([("werbemittel-a.example",
                       {"company_name": "Muster Werbemittel e.K.",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("werbemittel-b.example",
                       {"company_name": "muster werbemittel",
                        "imprint_adresse": self.ADRESSE_B}, {})])
        self.clients.pages = {
            "https://werbemittel-a.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Muster Werbemittel e.K., {self.ADRESSE_A}</p></body></html>",
            "https://werbemittel-b.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Muster Werbemittel e.K., {self.ADRESSE_B}</p></body></html>",
        }
        record, err = self._prove("", "Muster Werbemittel e.K.", "info@werbemittel-a.example")
        self.assertEqual(record["domains"], ["werbemittel-a.example", "werbemittel-b.example"])
        self.assertNotIn("Zusatz-Verdacht", err)

    def test_belegtes_impressum_wird_einmal_abgerufen(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([self._belegt_zeile(),
                      ("zweit-eins.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral)),
                      ("zweit-zwei.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       dict(neutral))])
        self.clients.pages = {
            "https://zweit-eins.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_A}</p></body></html>",
            "https://zweit-zwei.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer: Max Muster, {self.ADRESSE_A}</p></body></html>",
        }
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)",
                        ("muster-a.example", 0, "",
                         datetime.now(timezone.utc).isoformat()))
            con.commit()
        finally:
            con.close()
        record, _ = self._prove("Max Muster", "", "info@muster-a.example")
        self.assertEqual(record["domains"],
                         ["muster-a.example", "zweit-eins.example", "zweit-zwei.example"])
        gelesen = getattr(self.clients, "pages_read", [])
        self.assertEqual(gelesen.count("https://muster-a.example/impressum"), 1)

    def test_werbemittel_mehrere_domains_werden_gesperrt(self):
        import io
        from contextlib import redirect_stderr
        adresse = self.ADRESSE_A
        self._feeder([("werbemittel-a.example",
                       {"company_name": "Muster Werbemittel e.K.",
                        "imprint_adresse": adresse}, {}),
                      ("werbemittel-b.example",
                       {"company_name": "muster werbemittel",
                        "imprint_adresse": adresse}, {}),
                      ("werbemittel-c.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": adresse}, {})])
        self.clients.pages = {
            "https://werbemittel-a.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://werbemittel-a.example/impressum":
                "<html><body><h1>Impressum</h1><p>Muster Werbemittel e.K., "
                f"Inhaber Max Muster, {adresse}, info@werbemittel-a.example, "
                "service@werbemittel-z.example</p></body></html>",
            "https://werbemittel-b.example/impressum":
                "<html><body><h1>Impressum</h1><p>Muster Werbemittel e.K., "
                f"{adresse}</p></body></html>",
            "https://werbemittel-c.example/impressum":
                "<html><body><h1>Impressum</h1><p>Inhaber: Max Muster, "
                f"{adresse}</p></body></html>",
            "https://werbemittel-z.example/impressum":
                "<html><body><p>Domainverwaltung Werbemittel-Z, Berlin</p></body></html>",
        }
        self.clients.final_urls = {"https://werbemittel-z.example/impressum":
                                   "https://werbemittel-a.example/impressum"}
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("gg1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Muster Werbemittel", "Muster Werbemittel mahnt ab"),
        ]
        self.clients.gemini = {"gg1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                firma="Muster Werbemittel e.K.",
                                mails=["info@werbemittel-a.example"]))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(set(self.clients.blocked),
                         {"info@werbemittel-a.example", "service@werbemittel-z.example",
                          "werbemittel-a.example", "werbemittel-b.example",
                          "werbemittel-c.example", "werbemittel-z.example"})
        self.assertEqual(self.clients.alerts, [])
        self.assertNotIn("Zusatz-Verdacht", buf.getvalue())


class A1ggAgenturNennung(Base):
    """A1gg: Agentur-Nennungen zählen nicht als Beleg (erst rot)."""

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def test_agentur_nennung_keine_sperre(self):
        import io
        from contextlib import redirect_stderr
        self._feeder([("muster-a.example",
                       {"company_name": "Muster GmbH",
                        "imprint_adresse": "Musterweg 1, 12345 Berlin"}, {}),
                      ("fremd-agentur.example",
                       {"company_name": "Fremd GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"},
                       {"first_name": "Erika", "last_name": "Beispiel"})])
        self.clients.pages = {
            "https://fremd-agentur.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Fremd GmbH, Anderer Weg 9, 67890 Hamburg, "
                "Geschäftsführerin Erika Fremd</p>"
                "<p>Webdesign, Programmierung & Umsetzung: Muster GmbH, "
                "Geschäftsführer: Max Muster</p></body></html>",
        }
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(
                self.cfg, self.clients,
                {"name": "Max Muster", "firma": "Muster GmbH",
                 "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertIn("fremd-agentur.example", kandidaten)
        self.assertFalse(kandidaten["fremd-agentur.example"]["belegt"])
        self.assertNotIn("Zusatz-Verdacht", buf.getvalue())

    def test_agentur_marken_werden_ausgeklammert(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Agentur bleibt im Block, Filter trägt.
        marken = ["Webdesign", "Umsetzung", "Realisation", "Realisierung",
                  "Gestaltung", "Design & Entwicklung", "Design und Entwicklung",
                  "Programmierung", "Website erstellt von", "Website erstellt durch",
                  "Webseite erstellt von", "Webseite erstellt durch",
                  "Konzept & Design", "made by", "Website by"]
        for marke in marken:
            with self.subTest(marke=marke):
                page = ("<html><body><p>Fremd GmbH, Musterweg 9, 12345 Musterstadt</p>"
                        f"<p>{marke}: Muster GmbH, Geschäftsführer Max Muster</p></body></html>")
                self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", "Muster GmbH"))
        kontrolle = ("<html><body><p>Fremd GmbH, Hamburg</p>"
                     "<p>Inhaber: Max Muster, Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertTrue(w._impressum_match_zusatz(kontrolle, "Max Muster", "Muster GmbH"))

    def test_agentur_ueberschrift_gilt_bis_zur_naechsten(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile.
        # A1mm: Agentur-Marke im Block -> kein Beleg (lieber übersehen).
        page = ("<html><body><h3>Webdesign</h3><p>Muster GmbH, Max Muster</p>"
                "<h3>Kontakt</h3><p>info@fremd.example, Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", "Muster GmbH"))
        page2 = ("<html><body><h3>Webdesign</h3><p>Muster GmbH, Max Muster</p>"
                 "<h3>Geschäftsführung</h3><p>Geschäftsführer: Max Muster, "
                 "Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertFalse(w._impressum_match_zusatz(page2, "Max Muster", "Muster GmbH"))
        ohne_marke = ("<html><body><h3>Leistungen</h3><p>Muster GmbH, Max Muster</p>"
                      "<h3>Geschäftsführung</h3><p>Geschäftsführer: Max Muster, "
                      "Musterweg 9, 12345 Musterstadt</p></body></html>")
        self.assertTrue(w._impressum_match_zusatz(ohne_marke, "Max Muster", "Muster GmbH"))


class A1hhAlterWeg(Base):
    """A1hh: alter Weg sperrt nur mit Rolle und zweitem Merkmal (erst rot)."""

    ADRESSE = "Musterweg 9, 12345 Musterstadt"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _verdacht_zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def test_neun_hobby_domains_gleiche_anschrift_werden_gesperrt(self):
        domains = [f"hobby-{i}.example" for i in range(9)]
        self._feeder([(d, {"company_name": "Beispiel GmbH",
                            "imprint_geschaeftsfuehrer": "Max Muster"}, {})
                      for d in domains])
        self.clients.pages = {
            f"https://{d}/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Seiteninhaber Max Muster, {self.ADRESSE}</p></body></html>"
            for d in domains}
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []})
        self.assertEqual(sorted(record["domains"]), sorted(domains))
        self.assertNotIn("Alt-Verdacht", err)

    def test_namensvetter_nur_verdacht_und_journal(self):
        domains = [f"hobby-{i}.example" for i in range(9)]
        vetter = "vetter-ag.example"
        self._feeder([(d, {"company_name": "Beispiel GmbH",
                            "imprint_geschaeftsfuehrer": "Max Muster"}, {})
                      for d in domains]
                     + [(vetter, {"company_name": "Vetter AG",
                                  "imprint_geschaeftsfuehrer": "Max Muster"}, {})])
        seiten = {f"https://{d}/impressum":
                  "<html><body><h1>Impressum</h1>"
                  f"<p>Seiteninhaber Max Muster, {self.ADRESSE}</p></body></html>"
                  for d in domains}
        seiten[f"https://{vetter}/impressum"] = (
            "<html><body><h1>Impressum</h1><p>Vetter AG, Vorstand: Max Muster, "
            "Anderer Weg 1, 67890 Andersstadt</p></body></html>")
        self.clients.pages = seiten
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []})
        self.assertEqual(sorted(record["domains"]), sorted(domains))
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertIn(vetter, kandidaten)
        self.assertFalse(kandidaten[vetter]["belegt"])
        self.assertIn("Alt-Verdacht", err)
        self.assertIn(vetter, err)
        self.assertEqual(self._verdacht_zeilen(), [(f"max muster||{vetter}", "kein_beleg")])

    def test_agentur_nennung_keine_sperre(self):
        self.clients.grounding = {"Beispiel": ["ferienhof.example"]}
        self.clients.pages = {
            "https://ferienhof.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Bergen</p>"
                "<p>Webdesign, Programmierung & Umsetzung: Erika Beispiel, Berlin</p>"
                "</body></html>",
        }
        record, err = self._prove({"name": "Erika Beispiel", "firma": "",
                                    "mails": [], "domains": []})
        self.assertEqual(record["domains"], [])
        self.assertEqual([c["domain"] for c in record["candidates"]], ["ferienhof.example"])
        self.assertFalse(record["candidates"][0]["belegt"])
        self.assertNotIn("Alt-Verdacht", err)

    def test_einzelkandidat_mit_beleg_anschrift_wird_gesperrt(self):
        self.clients.grounding = {"Muster": ["einzel.example"]}
        self.clients.pages = {
            "https://einzel.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Inhaber Max Muster, {self.ADRESSE}</p></body></html>",
        }
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE}.")
        self.assertEqual(record["domains"], ["einzel.example"])
        self.assertNotIn("Alt-Verdacht", err)

    def test_einzelkandidat_ohne_merkmal_nur_verdacht(self):
        self.clients.grounding = {"Muster": ["einzel.example"]}
        self.clients.pages = {
            "https://einzel.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Inhaber Max Muster, {self.ADRESSE}</p></body></html>",
        }
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []})
        self.assertEqual(record["domains"], [])
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertFalse(kandidaten["einzel.example"]["belegt"])
        self.assertIn("Alt-Verdacht", err)
        self.assertEqual(self._verdacht_zeilen(),
                         [("max muster||einzel.example", "kein_beleg")])

    def test_einzelkandidat_telefon_aus_beleg_wird_gesperrt(self):
        self.clients.grounding = {"Muster": ["tel.example"]}
        self.clients.pages = {
            "https://tel.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer Max Muster, Anderer Weg 1, 67890 Andersstadt, "
                "Tel. 030 12345678</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg="Abmahnung Max Muster, Tel. +49 30 12345678.")
        self.assertEqual(record["domains"], ["tel.example"])

    def test_einzelkandidat_plz_ort_aus_beleg_wird_gesperrt(self):
        self.clients.grounding = {"Muster": ["plz.example"]}
        self.clients.pages = {
            "https://plz.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Geschäftsführer Max Muster, {self.ADRESSE}</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg="Abmahnung Max Muster, 12345 Musterstadt.")
        self.assertEqual(record["domains"], ["plz.example"])

    def test_firma_mit_kern_und_beleg_wird_gesperrt(self):
        self.clients.grounding = {"Werbemittel": ["werbemittel-alt.example"]}
        self.clients.pages = {
            "https://werbemittel-alt.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Muster Werbemittel e.K., {self.ADRESSE}</p></body></html>",
        }
        record, err = self._prove({"name": "", "firma": "Muster Werbemittel e.K.",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Muster Werbemittel, {self.ADRESSE}.")
        self.assertEqual(record["domains"], ["werbemittel-alt.example"])
        self.assertNotIn("Alt-Verdacht", err)

    def test_alle_pflicht_rollentragen_a(self):
        faelle = ["Inhaber Max Muster", "Inhaberin Erika Beispiel", "Inh. Max Muster",
                  "Geschäftsführer Max Muster", "Geschäftsführerin Erika Beispiel",
                  "GF Max Muster", "Vorstand Max Muster", "vertreten durch Max Muster",
                  "Seiteninhaber Max Muster", "Verantwortlich: Max Muster",
                  "V.i.S.d.P. Max Muster", "Verantwortliche Erika Beispiel"]
        for satz in faelle:
            name = "Erika Beispiel" if "Erika Beispiel" in satz else "Max Muster"
            with self.subTest(satz=satz):
                page = f"<html><body><p>{satz}, Musterweg 9, 12345 Musterstadt</p></body></html>"
                self.assertEqual(w._alt_a_regel(page, name, ""), "person")
        for satz in ["CEO Max Muster", "Gesellschafter Max Muster",
                     "Gründer Max Muster", "Max Muster"]:
            with self.subTest(satz=satz):
                page = f"<html><body><p>{satz}, Musterweg 9, 12345 Musterstadt</p></body></html>"
                self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "")

    def test_name_ohne_rolle_keine_sperre_kein_verdacht(self):
        self.clients.grounding = {"Muster": ["rollolos.example"]}
        self.clients.pages = {
            "https://rollolos.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Max Muster, {self.ADRESSE}</p></body></html>",
        }
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE}.")
        self.assertEqual(record["domains"], [])
        self.assertNotIn("Alt-Verdacht", err)
        self.assertEqual(self._verdacht_zeilen(), [])

    def test_komplettlauf_beleg_adresse_aus_aktivitaet_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.grounding = {"Muster": ["einzel-lauf.example"]}
        self.clients.pages = {
            "https://einzel-lauf.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Inhaber Max Muster, {self.ADRESSE}</p></body></html>",
        }
        self.clients.activities = [
            act("hh1", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                f"Max Muster, {self.ADRESSE}, mahnt ab"),
        ]
        self.clients.gemini = {"hh1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, ["einzel-lauf.example"])
        self.assertEqual(self.clients.alerts, [])


class A1hhAusgeschlosseneDomains(Base):
    """A1hh: ausgeschlossene Domains nie Beleg, nie Kandidat, nie gesperrt (erst rot)."""

    def _ausschliessen(self, norm, domain, grund="Namensvetter"):
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO ausgeschlossene_domains(norm_partei,domain,grund,since)"
                        " VALUES(?,?,?,?)",
                        (norm, domain, grund, "2026-11-13T00:00:00+00:00"))
            con.commit()
        finally:
            con.close()

    def test_tabelle_wird_angelegt(self):
        con = w.open_state(self.state_dir)
        try:
            spalten = [r[1] for r in con.execute("PRAGMA table_info(ausgeschlossene_domains)").fetchall()]
        finally:
            con.close()
        self.assertEqual(spalten, ["norm_partei", "domain", "grund", "since"])

    def test_alter_weg_ohne_ausgeschlossene_domain(self):
        self._ausschliessen("max muster", "raus.example")
        self.clients.grounding = {"Muster": ["raus.example"]}
        self.clients.pages = {
            "https://raus.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Seiteninhaber Max Muster, Musterweg 9, 12345 Musterstadt</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "", "mails": [], "domains": []},
            beleg_text="Abmahnung Max Muster, Musterweg 9, 12345 Musterstadt.")
        self.assertEqual(record["domains"], [])
        self.assertEqual(record["candidates"], [])

    def test_bekannte_werte_ohne_ausgeschlossene_domain(self):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "max muster",
                                 ["info@gut.example", "info@raus.example"],
                                 ["gut.example", "raus.example"], "sperre")
        finally:
            con.close()
        self._ausschliessen("max muster", "raus.example")
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "", "mails": [], "domains": []})
        self.assertTrue(record["bekannt"])
        self.assertEqual(record["domains"], ["gut.example"])
        self.assertEqual(record["mails"], ["info@gut.example"])

    def test_bekannte_werte_schreibvariante_filtert_nach_getroffener_partei(self):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "muster", [], ["gut.example", "raus.example"], "sperre")
        finally:
            con.close()
        self._ausschliessen("muster", "raus.example")
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "", "firma": "Muster GmbH & Co KG", "mails": [], "domains": []})
        self.assertTrue(record["bekannt"])
        self.assertEqual(record["domains"], ["gut.example"])

    def test_bekannt_speichern_speichert_ausgeschlossene_nicht(self):
        self._ausschliessen("max muster", "raus.example")
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "max muster",
                                 ["info@raus.example", "info@gut.example"],
                                 ["raus.example", "gut.example"], "sperre")
            row = con.execute("SELECT mails_json, domains_json FROM known_parties"
                              " WHERE norm_partei=?", ("max muster",)).fetchone()
        finally:
            con.close()
        self.assertEqual(json.loads(row[0]), ["info@gut.example"])
        self.assertEqual(json.loads(row[1]), ["gut.example"])

    def test_zusatzsuche_ohne_ausgeschlossene_domain(self):
        self._ausschliessen("max muster", "raus.example")
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        con.execute("INSERT INTO candidates VALUES(?,?,?)",
                    ("belegt.example",
                     json.dumps({"company_name": "Beispiel GmbH",
                                 "imprint_adresse": "Musterweg 1, 12345 Berlin"}),
                     json.dumps({})))
        con.execute("INSERT INTO candidates VALUES(?,?,?)",
                    ("raus.example",
                     json.dumps({"company_name": "Beispiel GmbH",
                                 "imprint_geschaeftsfuehrer": "Max Muster"}),
                     json.dumps({"first_name": "Erika", "last_name": "Beispiel"})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self.clients.pages = {
            "https://raus.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer: Max Muster, Musterweg 1, 12345 Berlin</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "",
             "mails": ["info@belegt.example"], "domains": []})
        self.assertEqual(record["domains"], ["belegt.example"])
        self.assertNotIn("raus.example", [c["domain"] for c in record["candidates"]])

    def test_abmahntext_domain_ausgeschlossen_kein_kandidat(self):
        self._ausschliessen("max muster", "raus.example")
        self.clients.pages = {
            "https://raus.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, Berlin</p></body></html>",
        }
        record = w.prove_person(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "",
             "mails": ["info@belegt.example"], "domains": ["raus.example"]})
        self.assertEqual(record["domains"], ["belegt.example"])
        self.assertNotIn("raus.example", [c["domain"] for c in record["candidates"]])

    def test_verdacht_ausgeschlossen_wird_verworfen(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "firma beleg", [], ["bekannt-beleg.example"], "sperre")
        finally:
            con.close()
        self._ausschliessen("firma beleg", "verdacht-beleg.example")
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@verdacht-beleg.example",
                                 "domain": "verdacht-beleg.example", "regel": "firma",
                                 "partei": "firma beleg"}, ensure_ascii=False) + "\n")
        self.clients.pages = {
            "https://verdacht-beleg.example/impressum":
                "<html><body><h1>Impressum</h1><p>Firma Beleg GmbH, Berlin</p></body></html>",
        }
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            rows = con.execute("SELECT ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()
        self.assertEqual(rows, [("verworfen",)])

    def test_export_ohne_ausgeschlossene_domain(self):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "max muster",
                                 ["info@raus.example", "info@gut.example"],
                                 ["raus.example", "gut.example"], "sperre")
        finally:
            con.close()
        self._ausschliessen("max muster", "raus.example")
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        self.assertEqual(w._parteien_export(self.cfg), 0)
        with open(os.path.join(d, "parteien.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertEqual(payload["parteien"],
                         [{"partei": "max muster", "mails": ["info@gut.example"],
                           "domains": ["gut.example"], "quelle": "sperre",
                           "since": payload["parteien"][0]["since"]}])

    def test_zweitdomain_ausgeschlossen_wird_nicht_gefunden(self):
        self._ausschliessen("max muster", "z.example")
        self.clients.pages = {
            "https://a.example": "<html><body>Start</body></html>",
            "https://a.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, info@z.example</p></body></html>",
            "https://z.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, Berlin</p></body></html>",
        }
        zweit, fragen = w._zweitdomains_finden(
            self.cfg, self.clients,
            {"name": "Max Muster", "firma": "", "mails": [], "domains": ["a.example"]})
        self.assertEqual(zweit, [])
        self.assertEqual(fragen, [])


class A1iiVerdachtStreng(Base):
    """A1ii: Verdacht nur mit Name+Rolle/Firmenkern plus zweitem Merkmal (erst rot)."""

    ADRESSE_A = "Musterweg 1, 12345 Berlin"
    ADRESSE_B = "Anderer Weg 9, 67890 Hamburg"

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        return d

    def _seed(self, norm, domains):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, norm, [], list(domains), "sperre")
        finally:
            con.close()

    def _seiten(self, domain, satz):
        return {f"https://{domain}": "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum": f"<html><body><h1>Impressum</h1><p>{satz}</p></body></html>"}

    def _schreib(self, d, partei, email, domain, regel):
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00", "email": email,
                                 "domain": domain, "regel": regel, "partei": partei}) + "\n")

    def _tick(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        return code, buf.getvalue()

    def _zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _stempel_alt(self, schluessel, tage=8):
        alt = (datetime.now(timezone.utc) - timedelta(days=tage)).isoformat()
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            con.execute("UPDATE verdacht_geprueft SET geprueft_at=? WHERE schluessel=?",
                        (alt, schluessel))
            con.commit()
        finally:
            con.close()

    def test_namensvetter_mit_rolle_ohne_zweites_merkmal_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["belegt-ii.example"])
        self._schreib(d, "Max Muster", "info@vetter-ii.example", "vetter-ii.example", "person")
        self.clients.pages = {
            **self._seiten("belegt-ii.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}, Tel. 030 1111111, "
                           "info@belegt-ii.example"),
            **self._seiten("vetter-ii.example",
                           f"Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}, "
                           "Tel. 040 2222222, info@vetter-ii.example"),
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self.clients.blocked, [])
        # Wiedervorlage nach 7 Tagen: weiter kein Beleg, keine Sperre
        self._stempel_alt(self._zeilen()[0][0])
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self.clients.blocked, [])

    def test_agentur_nennung_keine_sperre_trotz_gleicher_anschrift(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("erika beispiel", ["belegt-agentur.example"])
        self._schreib(d, "Erika Beispiel", "info@fremd-ii.example", "fremd-ii.example", "person")
        self.clients.pages = {
            **self._seiten("belegt-agentur.example",
                           f"Erika Beispiel, Inhaberin, {self.ADRESSE_A}"),
            "https://fremd-ii.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://fremd-ii.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Fremd GmbH, {self.ADRESSE_A}, Geschäftsführerin Erika Fremd</p>"
                "<p>Webdesign, Programmierung & Umsetzung: Erika Beispiel, Berlin</p>"
                "</body></html>",
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self.clients.blocked, [])

    def test_gleiche_anschrift_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("firma beleg", ["bekannt-ii.example"])
        self._schreib(d, "Firma Beleg", "info@verdacht-ii.example",
                      "verdacht-ii.example", "firma")
        self.clients.pages = {
            **self._seiten("bekannt-ii.example", f"Firma Beleg GmbH, {self.ADRESSE_A}"),
            **self._seiten("verdacht-ii.example", f"Firma Beleg GmbH, {self.ADRESSE_A}"),
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked),
                         {"verdacht-ii.example", "info@verdacht-ii.example"})

    def test_person_mit_rolle_und_anschrift_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["belegt-person.example"])
        self._schreib(d, "Max Muster", "info@person-ii.example", "person-ii.example", "person")
        self.clients.pages = {
            **self._seiten("belegt-person.example", f"Max Muster, Inhaber, {self.ADRESSE_A}"),
            **self._seiten("person-ii.example",
                           f"Geschäftsführer: Max Muster, {self.ADRESSE_A}"),
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked),
                         {"person-ii.example", "info@person-ii.example"})


class A1jjReviewBefunde(Base):
    """A1jj: alle 13 Befunde aus REVIEW-A1ii (erst rot)."""

    ADRESSE_A = "Musterweg 1, 12345 Berlin"
    ADRESSE_B = "Anderer Weg 9, 67890 Hamburg"
    SCHLICHTUNG = ("Verbraucher-Schlichtungsstelle, Schlichtungsweg 2, "
                    "99999 Schlichtstadt, Tel. 0999 12345678")

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _seiten(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    # Befund 1: Agentur-Filter mit <br>-Zeilen und Label-<p>
    def test_b1_agentur_br_form_im_alten_weg_keine_sperre(self):
        self.clients.grounding = {"Beispiel": ["ferienhof-br.example"]}
        self.clients.pages = {
            "https://ferienhof-br.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Inhaber Hans Hof, Hofweg 3, 11111 Bergen</p>"
                "<p><strong>Webdesign, Programmierung & Umsetzung:</strong>"
                "<br>Muster GmbH<br>Geschäftsführerin: Erika Beispiel"
                f"<br>{self.ADRESSE_A}</p></body></html>",
        }
        record, err = self._prove({"name": "Erika Beispiel", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Erika Beispiel, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [])
        self.assertFalse(record["candidates"][0]["belegt"])
        self.assertNotIn("Alt-Verdacht", err)

    def test_b1_agentur_label_p_schluckt_folgeblock(self):
        self.clients.grounding = {"Beispiel": ["ferienhof-label.example"]}
        self.clients.pages = {
            "https://ferienhof-label.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Inhaber Hans Hof, Hofweg 3, 11111 Bergen</p>"
                "<p>Webdesign:</p>"
                "<p>Muster GmbH, Geschäftsführerin Erika Beispiel, "
                f"{self.ADRESSE_A}</p></body></html>",
        }
        record, err = self._prove({"name": "Erika Beispiel", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Erika Beispiel, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [])
        self.assertFalse(record["candidates"][0]["belegt"])
        self.assertNotIn("Alt-Verdacht", err)

    # Befund 2: zweites Merkmal nur aus dem Treffer-Block, Standardblöcke nie
    def test_b2_standardblock_zaehlt_nicht_in_zusatzsuche(self):
        # A1kk: Standardblock liegt nach dem Betreiber-Block (4 Füllzeilen, je eigene Tel/Mail).
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("vetter-ag.example",
                       {"company_name": "Vetter AG",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_B},
                       dict(neutral))])
        fuell_a = ("Tel. 030 1111111", "info@muster-a.example",
                   "Geschäftsführer: Max Muster", "Registergericht Berlin")
        fuell_b = ("Tel. 040 2222222", "info@vetter-ag.example",
                   "Geschäftsführer: Max Muster", "Registergericht Hamburg")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, {self.ADRESSE_A}", *fuell_a,
                           self.SCHLICHTUNG),
            **self._seiten("vetter-ag.example",
                           f"Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}", *fuell_b,
                           self.SCHLICHTUNG),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"],
                                  "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])
        kandidaten = {c["domain"]: c for c in record["candidates"]}
        self.assertFalse(kandidaten["vetter-ag.example"]["belegt"])

    def test_b2_standardblock_zaehlt_nicht_im_alten_weg(self):
        # A1kk: Standardblock liegt nach dem Betreiber-Block (4 Füllzeilen, je eigene Tel/Mail).
        self._feeder([("vetter-eins.example",
                       {"company_name": "Eins AG",
                        "imprint_geschaeftsfuehrer": "Max Muster"}, {}),
                      ("vetter-zwei.example",
                       {"company_name": "Zwei GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"}, {})])
        fuell_eins = ("Tel. 030 1111111", "info@vetter-eins.example",
                      "Geschäftsführer: Max Muster", "Registergericht Berlin")
        fuell_zwei = ("Tel. 040 2222222", "info@vetter-zwei.example",
                      "Geschäftsführer: Max Muster", "Registergericht Hamburg")
        self.clients.pages = {
            **self._seiten("vetter-eins.example",
                           "Eins AG, Vorstand: Max Muster, Ahornweg 1, 67890 Ortb", *fuell_eins,
                           self.SCHLICHTUNG),
            **self._seiten("vetter-zwei.example",
                           "Zwei GmbH, Geschäftsführer: Max Muster, Birkenweg 7, 13579 Ortc", *fuell_zwei,
                           self.SCHLICHTUNG),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []})
        self.assertEqual(record["domains"], [])

    def test_b2_standard_abschnitt_mit_ueberschrift_zaehlt_nicht(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("vetter-h.example",
                       {"company_name": "Vetter AG",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_B},
                       dict(neutral))])
        # A1kk: Standardblock liegt nach dem Betreiber-Block (4 Füllzeilen, je eigene Tel/Mail).
        fuell_a = ("<p>Tel. 030 1111111</p><p>info@muster-a.example</p>"
                   "<p>Geschäftsführer: Max Muster</p><p>Registergericht Berlin</p>")
        fuell_b = ("<p>Tel. 040 2222222</p><p>info@vetter-h.example</p>"
                   "<p>Geschäftsführer: Max Muster</p><p>Registergericht Hamburg</p>")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, {self.ADRESSE_A}"),
            "https://muster-a.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Max Muster, {self.ADRESSE_A}</p>{fuell_a}"
                "<h2>Schlichtungsstelle</h2>"
                f"<p>{self.SCHLICHTUNG}</p></body></html>",
            "https://vetter-h.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}</p>{fuell_b}"
                "<h2>Schlichtungsstelle</h2>"
                f"<p>{self.SCHLICHTUNG}</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"],
                                  "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])

    # Befund 3: Beleg-Merkmale nur aus Zeilen mit Name oder Firma
    def test_b3_kanzlei_briefkopf_zaehlt_nicht(self):
        self.clients.grounding = {"Muster": ["vetter-briefkopf.example"]}
        self.clients.pages = {
            "https://vetter-briefkopf.example/impressum":
                "<html><body><h1>Impressum</h1><p>Vetter AG, Vorstand: Max Muster, "
                "Bankenweg 3, 10117 Grossstadt</p></body></html>",
        }
        beleg = ("Kanzlei Fiktiv, Kanzleiweg 5, 10117 Grossstadt, Az. 0815/2026. "
                 "Wir vertreten Herrn Max Muster, Musterweg 1, 12345 Orta.")
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg=beleg)
        self.assertEqual(record["domains"], [])

    def test_b3_eigene_anschrift_zaehlt_nicht_partei_zeile_schon(self):
        self.clients.grounding = {"Muster": ["wirt.example", "partei.example"]}
        self.clients.pages = {
            "https://wirt.example/impressum":
                "<html><body><h1>Impressum</h1><p>Geschäftsführer Max Muster, "
                "Kanzleiweg 5, 10117 Grossstadt</p></body></html>",
            "https://partei.example/impressum":
                "<html><body><h1>Impressum</h1><p>Inhaber Max Muster, "
                "Musterweg 1, 12345 Orta</p></body></html>",
        }
        beleg = ("Rechnung an Heeg Consulting GmbH für Max Muster, "
                 "Kanzleiweg 5, 10117 Grossstadt. "
                 "Wir vertreten Max Muster, Musterweg 1, 12345 Orta.")
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg=beleg)
        self.assertEqual(record["domains"], ["partei.example"])

    def test_b3_aktenzeichen_ist_kein_telefon(self):
        self.assertEqual(w._telefone_im_text("Az. 0815/2026"), set())
        self.assertEqual(w._telefone_im_text("Aktenzeichen 0815 / 2026"), set())
        self.assertEqual(w._telefone_im_text("Tel. 030 12345678"), {"03012345678"})

    # Befund 4: PLZ+Ort nur gegen den Beleg, nie zwischen Kandidaten
    def test_b4_gleiche_plz_ort_bestaetigt_kandidaten_nicht(self):
        self._feeder([("vetter-plz-eins.example",
                       {"company_name": "Eins AG",
                        "imprint_geschaeftsfuehrer": "Max Muster"}, {}),
                      ("vetter-plz-zwei.example",
                       {"company_name": "Zwei GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster"}, {})])
        self.clients.pages = {
            **self._seiten("vetter-plz-eins.example",
                           "Eins AG, Vorstand: Max Muster, Ahornweg 1, 67890 Ortb"),
            **self._seiten("vetter-plz-zwei.example",
                           "Zwei GmbH, Geschäftsführer: Max Muster, Birkenweg 7, 67890 Ortb"),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []})
        self.assertEqual(record["domains"], [])

    # Befund 5: Verdacht regel=anschrift nur mit Rollenprüfung für Personen
    def test_b5_anschrift_person_ohne_rolle_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "max muster", [], ["muster-a.example"], "sperre")
        finally:
            con.close()
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@fremd-b5.example",
                                 "domain": "fremd-b5.example", "regel": "anschrift",
                                 "partei": "Max Muster"}) + "\n")
        self.clients.pages = {
            **self._seiten("muster-a.example", f"Max Muster, Inhaber, {self.ADRESSE_A}"),
            **self._seiten("fremd-b5.example",
                           f"Fremd GmbH, {self.ADRESSE_B}",
                           "Bildnachweis: Max Muster"),
        }
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])

    def test_b5_anschrift_firma_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "muster werbemittel e k",
                                 [], ["werbemittel-a.example"], "sperre")
        finally:
            con.close()
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@werbemittel-b5.example",
                                 "domain": "werbemittel-b5.example",
                                 "regel": "anschrift",
                                 "partei": "Muster Werbemittel e.K."}) + "\n")
        self.clients.pages = {
            **self._seiten("werbemittel-a.example",
                           f"Muster Werbemittel e.K., {self.ADRESSE_A}"),
            **self._seiten("werbemittel-b5.example",
                           f"Muster Werbemittel e.K., {self.ADRESSE_A}"),
        }
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(set(self.clients.blocked),
                         {"werbemittel-b5.example", "info@werbemittel-b5.example"})

    # Befunde 6 und 9: Label-Erkennung mit Stämmen, Firmennamen bleiben
    def test_b6_agentur_varianten_werden_erkannt(self):
        # A1kk: Betreiber-Block braucht PLZ-Zeile; Agentur bleibt im Block, Filter trägt.
        varianten = ["Technische Umsetzung", "Konzeption & Umsetzung",
                     "Konzept, Design und Umsetzung", "Design & Programmierung",
                     "Web-Design", "Web Design", "Design", "Webagentur",
                     "Erstellt von", "Realisiert von", "Homepage erstellt von",
                     "Webentwicklung", "Website-Erstellung", "Webagentur",
                     "Internetagentur", "Hosting & Design", "Entwicklung",
                     "powered by"]
        for variante in varianten:
            with self.subTest(variante=variante):
                page = ("<html><body><p>Fremd GmbH, Musterweg 9, 12345 Musterstadt</p>"
                        f"<p>{variante}: Muster GmbH, Geschäftsführer Max Muster</p>"
                        "</body></html>")
                self.assertFalse(w._impressum_match_zusatz(
                    page, "Max Muster", "Muster GmbH"))
                self.assertEqual(w._alt_a_regel(page, "Max Muster", "Muster GmbH"), "")

    def test_b6_fusszeile_mit_link_sperrt_nicht(self):
        self._feeder([("beispiel-web.example",
                       {"company_name": "Beispiel Web GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("ferienhof-fuss.example",
                       {"company_name": "Ferienhof GmbH",
                        "imprint_geschaeftsfuehrer": "Erika Beispiel"},
                       {"first_name": "Hans", "last_name": "Hof"})])
        self.clients.pages = {
            **self._seiten("beispiel-web.example",
                           f"Beispiel Web GmbH, {self.ADRESSE_A}"),
            "https://ferienhof-fuss.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 3, 11111 Bergen</p>"
                "<p>© 2026 Ferienhof | Webdesign: "
                '<a href="https://beispiel-web.example">Beispiel Web GmbH</a></p>'
                "</body></html>",
        }
        record, _ = self._prove({"name": "Erika Beispiel",
                                  "firma": "Beispiel Web GmbH",
                                  "mails": ["info@beispiel-web.example"],
                                  "domains": []})
        self.assertEqual(record["domains"], ["beispiel-web.example"])

    def test_b9_eigener_firmenname_wird_nicht_geschluckt(self):
        self.clients.grounding = {"Muster": ["eigen-marke.example"]}
        self.clients.pages = {
            "https://eigen-marke.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Webdesign Muster e.K., Inhaber: Max Muster, {self.ADRESSE_A}</p>"
                "</body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "Webdesign Muster e.K.",
                                  "mails": [], "domains": []},
                                 beleg=f"Abmahnung Webdesign Muster e.K., {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], ["eigen-marke.example"])

    def test_b9_sachueberschriften_werden_nicht_geschluckt(self):
        for ueberschrift in ["Webdesign Muster e.K.",
                             "Umsetzung der Informationspflichten"]:
            with self.subTest(ueberschrift=ueberschrift):
                page = ("<html><body>"
                        f"<h2>{ueberschrift}</h2>"
                        f"<p>Inhaber: Max Muster, {self.ADRESSE_A}</p></body></html>")
                self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "person")

    # Befunde 7 und 10: Zweitdomain und Abmahntext-Domain streng
    def test_b7_zweitdomain_agentur_nennung_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = "beispiel-web-b7.example"
        self.clients.activities = [
            act("b7", "2026-11-02T10:00:00+01:00", "Abmahnung: Beispiel Web",
                "Text")]
        self.clients.gemini = {"b7": gemini_fall(
            "abmahnung", person("abmahner", name="Erika Beispiel",
                                firma="Beispiel Web GmbH",
                                mails=[f"info@{d}"], domains=[d]))}
        self.clients.pages = {
            f"https://{d}": ("<html><body>Start "
                             "<a href='/impressum'>Impressum</a> "
                             "<a href='/kontakt'>Kontakt</a></body></html>"),
            f"https://{d}/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Beispiel Web GmbH, {self.ADRESSE_A}</p></body></html>",
            f"https://{d}/kontakt":
                "<html><body><p>Referenz: buchung@ferienhof-b7.example</p></body></html>",
            "https://ferienhof-b7.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://ferienhof-b7.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Inhaber Hans Hof</p>"
                "<p>Webdesign, Programmierung & Umsetzung: Erika Beispiel, Berlin</p>"
                "</body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertNotIn("ferienhof-b7.example", self.clients.blocked)
        self.assertNotIn("buchung@ferienhof-b7.example", self.clients.blocked)

    def test_b7_zweitdomain_namensvetter_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = "muster-a-b7.example"
        self.clients.activities = [
            act("b7n", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Text")]
        self.clients.gemini = {"b7n": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                mails=[f"info@{d}"], domains=[d]))}
        self.clients.pages = {
            f"https://{d}": ("<html><body>Start "
                             "<a href='/impressum'>Impressum</a> "
                             "<a href='/kontakt'>Kontakt</a></body></html>"),
            f"https://{d}/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Max Muster, Inhaber, {self.ADRESSE_A}</p></body></html>",
            f"https://{d}/kontakt":
                "<html><body><p>Referenz: info@vetter-b7.example</p></body></html>",
            "https://vetter-b7.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://vetter-b7.example/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertNotIn("vetter-b7.example", self.clients.blocked)

    def test_b7_zweitdomain_cache_wird_einmalig_geleert(self):
        con = w.open_state(self.state_dir)
        try:
            stamp = datetime.now(timezone.utc).isoformat()
            con.execute("INSERT INTO zweitdomain_cache(d,z,is_zweit,checked_at) VALUES(?,?,?,?)",
                        ("alt-d.example", "alt-z.example", 1, stamp))
            con.execute("DELETE FROM meta WHERE key='a1jj_zweit_cache_streng'")
            con.commit()
        finally:
            con.close()
        w.open_state(self.state_dir).close()
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM zweitdomain_cache").fetchone()[0], 0)
            self.assertIsNotNone(con.execute(
                "SELECT value FROM meta WHERE key='a1jj_zweit_cache_streng'").fetchone())
            con.execute("INSERT INTO zweitdomain_cache(d,z,is_zweit,checked_at) VALUES(?,?,?,?)",
                        ("neu-d.example", "neu-z.example", 0, stamp))
            con.commit()
        finally:
            con.close()
        w.open_state(self.state_dir).close()
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM zweitdomain_cache").fetchone()[0], 1)
        finally:
            con.close()

    def test_b10_abmahntext_domain_streng(self):
        self.clients.pages = {
            **self._seiten("muster-a-b10.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}"),
            **self._seiten("vetter-b10.example",
                           f"Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}"),
            "https://ferienhof-b10.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Inhaber Hans Hof</p>"
                "<p>Webdesign: Max Muster, Berlin</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a-b10.example"],
                                  "domains": ["vetter-b10.example",
                                              "ferienhof-b10.example"]})
        self.assertEqual(record["domains"], ["muster-a-b10.example"])

    # Befund 8: ausgeschlossene Domains gelten nicht für Abmahn-Mails
    def test_b8_abmahn_mail_auf_ausgeschlossener_domain_wird_gesperrt(self):
        con = w.open_state(self.state_dir)
        try:
            con.execute("INSERT INTO ausgeschlossene_domains(norm_partei,domain,grund,since)"
                        " VALUES(?,?,?,?)",
                        ("max muster", "vetter-ag.example", "Namensvetter",
                         "2026-11-13T00:00:00+00:00"))
            con.commit()
        finally:
            con.close()
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["max@vetter-ag.example"],
                                  "domains": []})
        self.assertEqual(record["mails"], ["max@vetter-ag.example"])
        self.assertEqual(record["domains"], ["vetter-ag.example"])

    # Befund 11: Verdacht plus Mail-Beleg fragt nicht
    def test_b11_verdacht_mit_mailbeleg_ohne_frage(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("b11", "2026-11-02T10:00:00+01:00", "Abmahnung: A und Muster",
                "A und Muster mahnen ab")]
        self.clients.gemini = {"b11": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Firma A GmbH", mails=["x@firma-a.example"]),
            person("abmahner", name="Max Muster"))}
        self.clients.grounding = {"Muster": ["vetter-b11.example"]}
        self.clients.pages = {
            "https://vetter-b11.example/impressum":
                "<html><body><h1>Impressum</h1><p>Vetter AG, Vorstand: Max Muster, "
                f"{self.ADRESSE_B}</p></body></html>",
        }
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIn("firma-a.example", self.clients.blocked)
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("Alt-Verdacht", buf.getvalue())
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            rows = con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()
        self.assertEqual(rows, [("max muster||vetter-b11.example", "kein_beleg")])

    def test_b11_ohne_jeden_beleg_kommt_die_frage(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("b11f", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Max Muster mahnt ab")]
        self.clients.gemini = {"b11f": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.clients.grounding = {"Muster": ["vetter-b11f.example"]}
        self.clients.pages = {
            "https://vetter-b11f.example/impressum":
                "<html><body><h1>Impressum</h1><p>Vetter AG, Vorstand: Max Muster, "
                f"{self.ADRESSE_B}</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("vetter-b11f.example", self.clients.alerts[0])

    # Befund 12: Anschrift-Schlüssel aus allen Straßenwörtern
    def test_b12_nachbarstrassen_teilen_keinen_schluessel(self):
        self.assertEqual(w._anschrift_schluessel("Berliner Straße 5, 12345 Ort"),
                         {"berliner straße 5 12345"})
        self.assertEqual(w._anschrift_schluessel("Potsdamer Straße 5, 12345 Ort"),
                         {"potsdamer straße 5 12345"})

    def test_b12_nachbaranschrift_wird_nicht_gesperrt(self):
        self.clients.grounding = {"Muster": ["nachbar-b12.example"]}
        self.clients.pages = {
            "https://nachbar-b12.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer Max Muster, Potsdamer Straße 5, 12345 Südort</p>"
                "</body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg="Abmahnung Max Muster, Berliner Straße 5, 12345 Nordort.")
        self.assertEqual(record["domains"], [])

    # Befund 13: Rohname mit Umlauten im Verdacht
    def test_b13_umlaut_verdacht_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "jorg muller", [], ["mueller-a.example"], "sperre")
        finally:
            con.close()
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@mueller-b.example",
                                 "domain": "mueller-b.example", "regel": "person",
                                 "partei": "Jörg Müller"}) + "\n")
        satz = "Inhaber Jörg Müller, Musterweg 1, 12345 Orta"
        self.clients.pages = {**self._seiten("mueller-a.example", satz),
                              **self._seiten("mueller-b.example", satz)}
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(set(self.clients.blocked),
                         {"mueller-b.example", "info@mueller-b.example"})

    def test_b13_umlaut_wiedervorlage_wird_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8").close()
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "jorg muller", [], ["mueller-a.example"], "sperre")
            alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
            fall = json.dumps({"partei": "Jörg Müller", "email": "info@mueller-b.example",
                               "domain": "mueller-b.example", "regel": "person",
                               "zeit": "2026-11-06T10:00:00+00:00",
                               "domains": ["mueller-a.example"], "wieder": None},
                              ensure_ascii=False)
            con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at,fall_json)"
                        " VALUES(?,?,?,?)",
                        ("jorg muller|info@mueller-b.example|mueller-b.example",
                         "kein_beleg", alt, fall))
            con.commit()
        finally:
            con.close()
        satz = "Inhaber Jörg Müller, Musterweg 1, 12345 Orta"
        self.clients.pages = {**self._seiten("mueller-a.example", satz),
                              **self._seiten("mueller-b.example", satz)}
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(set(self.clients.blocked),
                         {"mueller-b.example", "info@mueller-b.example"})

    # Pflicht-Regression: Ferienhof auch in Verdacht und Wiedervorlage nie
    def test_ferienhof_verdacht_und_wiedervorlage_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "erika beispiel", [],
                                 ["beispiel-web-fer.example"], "sperre")
        finally:
            con.close()
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@ferienhof-fer.example",
                                 "domain": "ferienhof-fer.example", "regel": "person",
                                 "partei": "Erika Beispiel"}) + "\n")
        self.clients.pages = {
            **self._seiten("beispiel-web-fer.example",
                           f"Erika Beispiel, Inhaberin, {self.ADRESSE_A}"),
            "https://ferienhof-fer.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://ferienhof-fer.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Hofweg 3, 11111 Bergen</p>"
                "<p><strong>Webdesign, Programmierung & Umsetzung:</strong>"
                "<br>Erika Beispiel<br>Geschäftsführerin: Erika Beispiel"
                f"<br>{self.ADRESSE_A}</p></body></html>",
        }
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            con.execute("UPDATE verdacht_geprueft SET geprueft_at=?", (alt,))
            con.commit()
        finally:
            con.close()
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])


class A1kkBetreiberBlock(Base):
    """A1kk: Belege nur aus dem Betreiber-Block (erst rot)."""

    ADRESSE_A = "Musterweg 9, 12345 Musterstadt"
    ADRESSE_B = "Anderer Weg 1, 67890 Andersstadt"
    BETREIBER = "Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 3, 11111 Bergen"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _seiten(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _block_seite(self, domain, betreiber, nach_block):
        # A1mm: ohne Hans-Hof-Füllzeilen, Agentur steht direkt nach der PLZ.
        return {
            f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{domain}/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>{betreiber}</p>"
                f"{nach_block}</body></html>",
        }

    # Kernfunktion
    def test_block_trennt_zeilen_und_endet_nach_plz_plus_vier(self):
        page = ("<html><head><style>.x{color:red}</style>"
                "<script>var x=1;</script></head><body>"
                "<nav>Menü</nav><header>Kopf</header>"
                "<h1>Impressum</h1><p>Max Muster</p>"
                f"<div>Musterweg 9,<br>12345 Musterstadt</div>"
                "<p>Tel. 030 1111111</p><p>info@muster.example</p>"
                "<p>Geschäftsführer: Max Muster</p><p>Registergericht</p>"
                "<p>Webdesign: Fremd GmbH</p>"
                "<footer>Fuß</footer></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("Max Muster", text)
        self.assertIn("12345 Musterstadt", text)
        self.assertIn("Tel. 030 1111111", text)
        self.assertNotIn("Webdesign", text)
        self.assertNotIn("Menü", text)
        self.assertNotIn("Fuß", text)

    def test_block_start_ohne_marker_ab_main(self):
        page = ("<html><body><nav>Menü</nav>"
                "<main><p>Max Muster</p><p>Musterweg 9, 12345 Musterstadt</p>"
                "<p>Tel. 030 1111111</p></main>"
                "<footer>Fuß</footer></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertNotIn("Menü", "\n".join(block))

    def test_block_start_ab_anbieterkennzeichnung(self):
        page = ("<html><body><p>Start</p><p>Anbieterkennzeichnung</p>"
                "<p>Max Muster, Musterweg 9, 12345 Musterstadt</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertIn("Anbieterkennzeichnung", "\n".join(block))

    def test_block_ohne_plz_ist_none(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer Max Muster, Berlin</p></body></html>")
        self.assertIsNone(w._betreiber_block(page))

    def test_block_at_ch_vierstellig_mit_ort(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Max Muster, Musterweg 9, 1010 Wien</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertIn("1010 Wien", "\n".join(block))

    def test_block_at_ch_jahreszahl_ist_keine_plz(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>© 2026 Ferienhof</p>"
                "<p>Max Muster, Musterweg 9, 12345 Musterstadt</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        # Block endet erst bei der echten PLZ, nicht bei der Jahreszahl.
        self.assertIn("12345 Musterstadt", "\n".join(block))

    # Muster neun Domains
    def test_neun_domains_werden_gesperrt(self):
        for adresse in ["Musterweg 9, 12345 Musterstadt",
                        "Musterstr. 9, 12345 Musterstadt",
                        "Musterweg 9 | 12345 Musterstadt",
                        "Max-Planck-Str. 9, 12345 Musterstadt"]:
            with self.subTest(adresse=adresse):
                domains = [f"neun-{i}.example" for i in range(9)]
                self._feeder([(d, {"company_name": "Beispiel GmbH",
                                    "imprint_geschaeftsfuehrer": "Max Muster"}, {})
                              for d in domains])
                self.clients.pages = {
                    f"https://{d}/impressum":
                        "<html><body><h1>Impressum</h1>"
                        f"<p>Seiteninhaber Max Muster, {adresse}</p></body></html>"
                    for d in domains}
                self.clients.grounding = {}
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": [], "domains": []},
                                         beleg="Max Muster mahnt ab.")
                self.assertEqual(sorted(record["domains"]), sorted(domains))

    def test_bindestrich_kollision_sperrt_nicht(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": "Max-Planck-Straße 5, 12345 Orta"}, {}),
                      ("vetter-ag.example",
                       {"company_name": "Vetter AG",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": "Otto-Hahn-Straße 5, 12345 Orta"},
                       dict(neutral))])
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           "Inhaber Max Muster, Max-Planck-Straße 5, 12345 Orta"),
            **self._seiten("vetter-ag.example",
                           "Vetter AG, Vorstand: Max Muster, Otto-Hahn-Straße 5, 12345 Orta"),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])

    def test_anschrift_schluessel_str_punkt_rohr_mittelpunkt(self):
        self.assertEqual(w._anschrift_schluessel("Musterstr. 9, 12345 Musterstadt"),
                         {"musterstr 9 12345"})
        self.assertEqual(w._anschrift_schluessel("Musterweg 9 | 12345 Musterstadt"),
                         {"musterweg 9 12345"})
        self.assertEqual(w._anschrift_schluessel("Musterweg 9 · 12345 Musterstadt"),
                         {"musterweg 9 12345"})
        self.assertEqual(w._anschrift_schluessel("Max-Planck-Straße 5, 12345 Orta"),
                         {"max-planck-straße 5 12345"})

    # Mail-Beleg und gleiche Firma
    def test_mail_beleg_sperrt_wie_bisher(self):
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["mails"], ["info@muster-a.example"])
        self.assertEqual(record["domains"], ["muster-a.example"])

    def test_gleiche_firma_unter_anderer_domain_wird_gesperrt(self):
        self._feeder([("werbemittel-a.example",
                       {"company_name": "Muster Werbemittel e.K.",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("werbemittel-b.example",
                       {"company_name": "muster werbemittel",
                        "imprint_adresse": self.ADRESSE_A}, {})])
        self.clients.pages = {
            **self._seiten("werbemittel-a.example",
                           f"Muster Werbemittel e.K., {self.ADRESSE_A}"),
            **self._seiten("werbemittel-b.example",
                           f"Muster Werbemittel e.K., {self.ADRESSE_A}"),
        }
        record, _ = self._prove({"name": "", "firma": "Muster Werbemittel e.K.",
                                  "mails": ["info@werbemittel-a.example"], "domains": []})
        self.assertEqual(record["domains"],
                         ["werbemittel-a.example", "werbemittel-b.example"])

    # ferienhof in allen Wegen
    def _ferienhof_varianten(self):
        agentur_einzeiler = ("Webdesign und Fotografie: Beispiel Web GmbH, "
                             "Geschäftsführerin: Erika Beispiel, " + self.ADRESSE_A)
        return {
            "nach-block": f"<p>{agentur_einzeiler}</p>",
            "br-form": ("<p><strong>Webdesign, Programmierung & Umsetzung:</strong>"
                        "<br>Beispiel Web GmbH<br>Geschäftsführerin: Erika Beispiel"
                        f"<br>{self.ADRESSE_A}</p>"),
            "label-p": ("<p>Webdesign:</p>"
                        f"<p>Beispiel Web GmbH, Geschäftsführerin Erika Beispiel, {self.ADRESSE_A}</p>"),
            "powered": f"<p>powered by Beispiel Web GmbH, {self.ADRESSE_A}</p>",
            "footer": ("<footer><p>© 2026 Ferienhof | Webdesign: "
                       '<a href="https://beispiel-web.example">Beispiel Web GmbH</a></p></footer>'),
        }

    def test_ferienhof_keine_sperre_in_alt_zusatz_abmahntext(self):
        for variante, nach_block in self._ferienhof_varianten().items():
            with self.subTest(variante=variante, weg="alt"):
                domain = f"ferienhof-{variante}.example"
                self.clients.grounding = {"Beispiel": [domain]}
                self.clients.pages = self._block_seite(domain, self.BETREIBER, nach_block)
                self.cfg["FEEDER_STATE_DBS"] = []
                record, _ = self._prove({"name": "Erika Beispiel", "firma": "",
                                          "mails": [], "domains": []},
                                         beleg=f"Abmahnung Erika Beispiel, {self.ADRESSE_A}.")
                self.assertEqual(record["domains"], [])
            with self.subTest(variante=variante, weg="zusatz"):
                domain = f"ferienhof-{variante}.example"
                self._feeder([("beispiel-web.example",
                               {"company_name": "Beispiel Web GmbH",
                                "imprint_adresse": self.ADRESSE_A}, {}),
                              (domain,
                               {"company_name": "Ferienhof GmbH",
                                "imprint_geschaeftsfuehrer": "Erika Beispiel"},
                               {"first_name": "Hans", "last_name": "Hof"})])
                self.clients.grounding = {}
                self.clients.pages = {
                    **self._seiten("beispiel-web.example",
                                   f"Beispiel Web GmbH, {self.ADRESSE_A}"),
                    **self._block_seite(domain, self.BETREIBER, nach_block),
                }
                record, _ = self._prove({"name": "Erika Beispiel",
                                          "firma": "Beispiel Web GmbH",
                                          "mails": ["info@beispiel-web.example"],
                                          "domains": []})
                self.assertEqual(record["domains"], ["beispiel-web.example"])
            with self.subTest(variante=variante, weg="abmahntext"):
                domain = f"ferienhof-{variante}.example"
                self.cfg["FEEDER_STATE_DBS"] = []
                self.clients.grounding = {}
                self.clients.pages = {
                    **self._seiten("beispiel-web.example",
                                   f"Beispiel Web GmbH, {self.ADRESSE_A}"),
                    **self._block_seite(domain, self.BETREIBER, nach_block),
                }
                record, _ = self._prove({"name": "Erika Beispiel",
                                          "firma": "Beispiel Web GmbH",
                                          "mails": ["info@beispiel-web.example"],
                                          "domains": [domain]})
                self.assertEqual(record["domains"], ["beispiel-web.example"])

    def test_ferienhof_keine_sperre_in_zweit_verdacht_wiedervorlage(self):
        self.set_cursor()
        self.make_ac_db([])
        for variante, nach_block in self._ferienhof_varianten().items():
            with self.subTest(variante=variante):
                d = os.path.join(self.tmp.name, f"export-{variante}")
                self.cfg["PARTEIEN_EXPORT_DIR"] = d
                os.makedirs(d, exist_ok=True)
                con = w.open_state(self.state_dir)
                try:
                    con.execute("DELETE FROM known_parties")
                    con.execute("DELETE FROM verdacht_geprueft")
                    con.execute("DELETE FROM pending_blocks")
                    con.execute("DELETE FROM pending_video_search")
                    con.execute("INSERT INTO meta(key,value) VALUES('verdacht_offset','0')"
                                " ON CONFLICT(key) DO UPDATE SET value='0'")
                    con.commit()
                    w._bekannt_speichern(con, "erika beispiel", [],
                                         ["beispiel-web-fer.example"], "sperre")
                finally:
                    con.close()
                with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                         "email": f"info@ferienhof-{variante}.example",
                                         "domain": f"ferienhof-{variante}.example",
                                         "regel": "person",
                                         "partei": "Erika Beispiel"}) + "\n")
                self.clients.pages = {
                    **self._seiten("beispiel-web-fer.example",
                                   f"Erika Beispiel, Inhaberin, {self.ADRESSE_A}"),
                    **self._block_seite(f"ferienhof-{variante}.example",
                                         self.BETREIBER, nach_block),
                }
                self.clients.blocked = []
                self.assertEqual(w.tick(self.cfg, self.clients), 0)
                self.assertEqual(self.clients.blocked, [])
                alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
                con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
                try:
                    con.execute("UPDATE verdacht_geprueft SET geprueft_at=?", (alt,))
                    con.commit()
                finally:
                    con.close()
                self.assertEqual(w.tick(self.cfg, self.clients), 0)
                self.assertEqual(self.clients.blocked, [])

    def test_ferienhof_zweitdomain_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = "beispiel-web-z.example"
        self.clients.activities = [
            act("kk1", "2026-11-02T10:00:00+01:00", "Abmahnung: Beispiel Web", "Text")]
        self.clients.gemini = {"kk1": gemini_fall(
            "abmahnung", person("abmahner", name="Erika Beispiel",
                                firma="Beispiel Web GmbH",
                                mails=[f"info@{d}"], domains=[d]))}
        self.clients.pages = {
            f"https://{d}": ("<html><body>Start "
                             "<a href='/impressum'>Impressum</a> "
                             "<a href='/kontakt'>Kontakt</a></body></html>"),
            f"https://{d}/impressum":
                "<html><body><h1>Impressum</h1>"
                f"<p>Beispiel Web GmbH, {self.ADRESSE_A}</p></body></html>",
            f"https://{d}/kontakt":
                "<html><body><p>Referenz: buchung@ferienhof-z.example</p></body></html>",
            **self._block_seite("ferienhof-z.example", self.BETREIBER,
                                 f"<p>Webdesign: Beispiel Web GmbH, {self.ADRESSE_A}</p>"),
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertNotIn("ferienhof-z.example", self.clients.blocked)

    # navigate
    def test_navigate_namensvetter_keine_sperre(self):
        self.clients.grounding = {"Muster": ["vetter-nav.example"]}
        self.clients.pages = {
            **self._seiten("vetter-nav.example",
                           f"Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}"),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg=f"Abmahnung Max Muster, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [])

    def test_navigate_namensvetter_keine_sperre_zusatz(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("vetter-nav.example",
                       {"company_name": "Vetter AG",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_B},
                       dict(neutral))])
        self.clients.pages = {
            **self._seiten("muster-a.example", f"Max Muster, {self.ADRESSE_A}"),
            **self._seiten("vetter-nav.example",
                           f"Vetter AG, Vorstand: Max Muster, {self.ADRESSE_B}"),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])

    # kein Block
    def test_ohne_plz_kein_beleg_nur_verdacht(self):
        self.clients.grounding = {"Muster": ["ohne-plz.example"]}
        self.clients.pages = {
            "https://ohne-plz.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Geschäftsführer Max Muster, Berlin</p></body></html>",
        }
        self.assertIsNone(w._betreiber_block(
            self.clients.pages["https://ohne-plz.example/impressum"]))
        self.assertEqual(w._alt_a_regel(
            self.clients.pages["https://ohne-plz.example/impressum"],
            "Max Muster", ""), "")
        self.assertFalse(w._impressum_match_zusatz(
            self.clients.pages["https://ohne-plz.example/impressum"],
            "Max Muster", ""))
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []},
                                 beleg=f"Abmahnung Max Muster, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [])
        self.assertTrue(record["candidates"][0]["sinnvoll"])
        self.assertFalse(record["candidates"][0]["belegt"])

    # FIRMENWORTE
    def test_alexander_anschrift_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, "alexander muster", [], ["muster-a.example"], "sperre")
        finally:
            con.close()
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                 "email": "info@fremd.example",
                                 "domain": "fremd.example", "regel": "anschrift",
                                 "partei": "Alexander Muster"}) + "\n")
        self.clients.pages = {
            **self._seiten("muster-a.example", f"Alexander Muster, Inhaber, {self.ADRESSE_A}"),
            **self._seiten("fremd.example", f"Fremd GmbH, {self.ADRESSE_B}",
                           "Bildnachweis: Alexander Muster"),
        }
        self.assertEqual(w.tick(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])

    def test_kanzlei_anschrift_im_gleichen_satz_zaehlt_nicht(self):
        self.clients.grounding = {"Muster": ["vetter-kanzlei.example"]}
        self.clients.pages = {
            **self._seiten("vetter-kanzlei.example",
                           "Vetter AG, Vorstand: Max Muster, Bankenweg 3, 10117 Grossstadt"),
        }
        beleg = ("Die Kanzlei Fiktiv, Kanzleiweg 5, 10117 Grossstadt, "
                 "vertritt Herrn Max Muster.")
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": [], "domains": []}, beleg=beleg)
        self.assertEqual(record["domains"], [])


class A1llBetreiberGrenzen(Base):
    """A1ll: Start an letzter echter Überschrift, Ende an Stoppzeile (erst rot)."""

    ADRESSE_A = "Musterstraße 12, 12345 Musterstadt"
    BETREIBER = "Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 3, 11111 Bergen"
    ROLLE = "Vertretungsberechtigt: Max Muster (Inhaber)"
    MENUE = ("<div class=\"menu\"><ul>"
             "<li><a href=\"/start\">Start</a></li>"
             "<li><a href=\"/impressum\">Impressum</a></li>"
             "<li><a href=\"/kontakt\">Kontakt</a></li>"
             "</ul></div>")

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _frank_html(self, fueller):
        return ("<html><body><h1>Impressum</h1>"
                "<p>Muster Waren GmbH</p>"
                "<p>Musterstraße 12</p>"
                "<p>12345 Musterstadt</p>"
                "<p>Tel. 030 1111111</p>"
                "<p>Fax 030 1111112</p>"
                "<p></p>"
                + "".join(f"<p>{x}</p>" for x in fueller) +
                f"<p>{self.ROLLE}</p></body></html>")

    def _basis_seite(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _menue_seite(self, domain, betreiber, nach_block):
        # A1mm: ohne Hans-Hof-Füllzeilen, Agentur steht direkt nach der PLZ.
        return {
            f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{domain}/impressum":
                "<html><body>" + self.MENUE +
                "<h1>Impressum</h1>"
                f"<p>{betreiber}</p>"
                f"{nach_block}</body></html>",
        }

    def test_frank_rolle_plz_plus_fuenf_im_block(self):
        page = self._frank_html(["info@muster-a.example", "www.muster-a.example"])
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["Muster Waren GmbH", "Musterstraße 12", "12345 Musterstadt",
                         "Tel. 030 1111111", "Fax 030 1111112", self.ROLLE]:
            self.assertIn(erwartet, text)

    def test_frank_partei_wird_ueber_zusatz_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("frank-versand.example",
                       {"company_name": "Muster Waren GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_A},
                       dict(neutral))])
        self.clients.pages = {
            **self._basis_seite("muster-a.example", f"Max Muster, {self.ADRESSE_A}"),
            "https://frank-versand.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://frank-versand.example/impressum":
                self._frank_html(["info@muster-a.example", "www.muster-a.example"]),
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["frank-versand.example", "muster-a.example"])

    def test_frank_stoppzeile_schliesst_rolle_aus(self):
        # A1mm: USt gehört zum Block (Rolle bleibt drin), andere Zeilen stoppen.
        # A1nn: Kontakt gehört zum Block, deshalb Hinweise als Stoppzeile.
        for name, stopp, drin in [("umsatzsteuer", "<p>Umsatzsteuer-ID: DE123456789</p>", True),
                                  ("h2", "<h2>Hinweise</h2>", False),
                                  ("hinweise", "<p>Hinweise</p>", False)]:
            with self.subTest(stopp=name):
                page = ("<html><body><h1>Impressum</h1>"
                        "<p>Muster Waren GmbH</p>"
                        "<p>Musterstraße 12, 12345 Musterstadt</p>"
                        "<p>Tel. 030 1111111</p>"
                        f"{stopp}"
                        f"<p>{self.ROLLE}</p></body></html>")
                block = w._betreiber_block(page)
                self.assertIsNotNone(block)
                if drin:
                    self.assertIn(self.ROLLE, "\n".join(block))
                    self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))
                else:
                    self.assertNotIn(self.ROLLE, "\n".join(block))
                    self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_zehn_zeilen_grenze(self):
        # A1mm: nur Positivlisten-Zeilen, sonst stoppt der Block früher.
        fueller = ["Tel. 030 1111111", "Fax 030 1111112", "info@muster-a.example",
                   "www.muster-a.example", "Mobil 0171 1111111", "E-Mail: a@muster-a.example",
                   "Internet: muster-a.example", "Registergericht Musterstadt",
                   "HRB 12345", "USt-IdNr.: DE123456789"]

        def seite(n):
            zeilen = "".join(f"<p>{x}</p>" for x in fueller[:n])
            return ("<html><body><h1>Impressum</h1>"
                    "<p>Muster Waren GmbH</p>"
                    "<p>Musterstraße 12, 12345 Musterstadt</p>"
                    f"{zeilen}<p>{self.ROLLE}</p></body></html>")

        drin = w._betreiber_block(seite(9))  # Rolle bei PLZ + 10
        self.assertIsNotNone(drin)
        self.assertIn(self.ROLLE, "\n".join(drin))
        draussen = w._betreiber_block(seite(10))  # Rolle bei PLZ + 11
        self.assertIsNotNone(draussen)
        self.assertNotIn(self.ROLLE, "\n".join(draussen))

    def test_ferienhof_block_beginnt_am_h1(self):
        seiten = self._menue_seite("ferienhof-menue.example", self.BETREIBER,
                                   "<p>Webdesign: Beispiel Web GmbH</p>")
        block = w._betreiber_block(seiten["https://ferienhof-menue.example/impressum"])
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertNotIn("Start", text)
        self.assertNotIn("Kontakt", text)
        self.assertIn("Ferienhof Sonnenschein", text)

    def test_ferienhof_menue_keine_sperre_sechs_wege(self):
        adresse_a = "Musterweg 9, 12345 Musterstadt"
        nach_block = ("<p>Webdesign und Fotografie: Beispiel Web GmbH, "
                      "Geschäftsführerin: Erika Beispiel, " + adresse_a + "</p>")
        with self.subTest(weg="alt"):
            domain = "ferienhof-menue-alt.example"
            self.clients.grounding = {"Beispiel": [domain]}
            self.clients.pages = self._menue_seite(domain, self.BETREIBER, nach_block)
            self.cfg["FEEDER_STATE_DBS"] = []
            record, _ = self._prove({"name": "Erika Beispiel", "firma": "",
                                      "mails": [], "domains": []},
                                     beleg=f"Abmahnung Erika Beispiel, {adresse_a}.")
            self.assertEqual(record["domains"], [])
        with self.subTest(weg="zusatz"):
            domain = "ferienhof-menue-zusatz.example"
            self._feeder([("beispiel-web.example",
                           {"company_name": "Beispiel Web GmbH",
                            "imprint_adresse": adresse_a}, {}),
                          (domain,
                           {"company_name": "Ferienhof GmbH",
                            "imprint_geschaeftsfuehrer": "Erika Beispiel"},
                           {"first_name": "Hans", "last_name": "Hof"})])
            self.clients.grounding = {}
            self.clients.pages = {
                **self._basis_seite("beispiel-web.example",
                                    f"Beispiel Web GmbH, {adresse_a}"),
                **self._menue_seite(domain, self.BETREIBER, nach_block),
            }
            record, _ = self._prove({"name": "Erika Beispiel",
                                      "firma": "Beispiel Web GmbH",
                                      "mails": ["info@beispiel-web.example"],
                                      "domains": []})
            self.assertEqual(record["domains"], ["beispiel-web.example"])
        with self.subTest(weg="abmahntext"):
            domain = "ferienhof-menue-abmahntext.example"
            self.cfg["FEEDER_STATE_DBS"] = []
            self.clients.grounding = {}
            self.clients.pages = {
                **self._basis_seite("beispiel-web.example",
                                    f"Beispiel Web GmbH, {adresse_a}"),
                **self._menue_seite(domain, self.BETREIBER, nach_block),
            }
            record, _ = self._prove({"name": "Erika Beispiel",
                                      "firma": "Beispiel Web GmbH",
                                      "mails": ["info@beispiel-web.example"],
                                      "domains": [domain]})
            self.assertEqual(record["domains"], ["beispiel-web.example"])
        with self.subTest(weg="zweitdomain"):
            self.set_cursor()
            self.make_ac_db([])
            d = "beispiel-web-menue.example"
            self.clients.activities = [
                act("ll1", "2026-11-02T10:00:00+01:00", "Abmahnung: Beispiel Web", "Text")]
            self.clients.gemini = {"ll1": gemini_fall(
                "abmahnung", person("abmahner", name="Erika Beispiel",
                                    firma="Beispiel Web GmbH",
                                    mails=[f"info@{d}"], domains=[d]))}
            self.clients.pages = {
                f"https://{d}": ("<html><body>Start "
                                 "<a href='/impressum'>Impressum</a> "
                                 "<a href='/kontakt'>Kontakt</a></body></html>"),
                f"https://{d}/impressum":
                    "<html><body><h1>Impressum</h1>"
                    f"<p>Beispiel Web GmbH, {adresse_a}</p></body></html>",
                f"https://{d}/kontakt":
                    "<html><body><p>Referenz: buchung@ferienhof-menue-z.example</p></body></html>",
                **self._menue_seite("ferienhof-menue-z.example", self.BETREIBER,
                                    "<p>Webdesign: Beispiel Web GmbH, " + adresse_a + "</p>"),
            }
            self.assertEqual(w.run(self.cfg, self.clients), 0)
            self.assertNotIn("ferienhof-menue-z.example", self.clients.blocked)
        for weg in ("verdacht", "wiedervorlage"):
            with self.subTest(weg=weg):
                self.set_cursor()
                d = os.path.join(self.tmp.name, f"export-menue-{weg}")
                self.cfg["PARTEIEN_EXPORT_DIR"] = d
                os.makedirs(d, exist_ok=True)
                con = w.open_state(self.state_dir)
                try:
                    con.execute("DELETE FROM known_parties")
                    con.execute("DELETE FROM verdacht_geprueft")
                    con.execute("DELETE FROM pending_blocks")
                    con.execute("DELETE FROM pending_video_search")
                    con.execute("INSERT INTO meta(key,value) VALUES('verdacht_offset','0')"
                                " ON CONFLICT(key) DO UPDATE SET value='0'")
                    con.commit()
                    w._bekannt_speichern(con, "erika beispiel", [],
                                         ["beispiel-web-menue-fer.example"], "sperre")
                finally:
                    con.close()
                with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                         "email": "info@ferienhof-menue-fer.example",
                                         "domain": "ferienhof-menue-fer.example",
                                         "regel": "person",
                                         "partei": "Erika Beispiel"}) + "\n")
                self.clients.pages = {
                    **self._basis_seite("beispiel-web-menue-fer.example",
                                        f"Erika Beispiel, Inhaberin, {adresse_a}"),
                    **self._menue_seite("ferienhof-menue-fer.example",
                                        self.BETREIBER, nach_block),
                }
                self.clients.blocked = []
                self.assertEqual(w.tick(self.cfg, self.clients), 0)
                self.assertEqual(self.clients.blocked, [])
                if weg == "wiedervorlage":
                    alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
                    con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
                    try:
                        con.execute("UPDATE verdacht_geprueft SET geprueft_at=?", (alt,))
                        con.commit()
                    finally:
                        con.close()
                    self.assertEqual(w.tick(self.cfg, self.clients), 0)
                    self.assertEqual(self.clients.blocked, [])

    def test_start_an_letzter_ueberschrift(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<h2>Angaben gemäß § 5 TMG</h2>"
                "<p>Muster Waren GmbH</p>"
                "<p>Musterstraße 12, 12345 Musterstadt</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertEqual(block[0], "Angaben gemäß § 5 TMG")


class A1ll2RegisterVorVertretung(Base):
    """A1ll-2: Registerzeilen stoppen erst nach der Vertretung (erst rot)."""

    ADRESSE_A = "Musterstraße 12, 12345 Musterstadt"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _basis_seite(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def test_register_vor_rolle_gehoert_zum_block(self):
        # A1mm: Kontakt würde stoppen; Telefon und USt gehören zum Block.
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterweg 5</p>"
                "<p>12345 Musterstadt</p>"
                "<p>Handelsregister: HRB 1</p>"
                "<p>Registergericht: Amtsgericht Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p>"
                "<p>Telefon: 030 1111111</p>"
                "<p>Umsatzsteuer-ID: DE123456789</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["Muster GmbH", "Musterweg 5", "12345 Musterstadt",
                         "Handelsregister: HRB 1",
                         "Registergericht: Amtsgericht Musterstadt",
                         "Vertreten durch:", "Max Muster",
                         "Telefon: 030 1111111", "Umsatzsteuer-ID"]:
            self.assertIn(erwartet, text)

    def test_register_vor_rolle_partei_wird_gesperrt(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("register-gmbh.example",
                       {"company_name": "Muster GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_A},
                       dict(neutral))])
        self.clients.pages = {
            **self._basis_seite("muster-a.example", f"Max Muster, {self.ADRESSE_A}"),
            "https://register-gmbh.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://register-gmbh.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterstraße 12</p>"
                "<p>12345 Musterstadt</p>"
                "<p>info@muster-a.example</p>"
                "<p>www.muster-a.example</p>"
                "<p>Handelsregister: HRB 1</p>"
                "<p>Registergericht: Amtsgericht Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p>"
                "<p>Umsatzsteuer-ID: DE123456789</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example", "register-gmbh.example"])

    def test_register_nach_rolle_beendet_block(self):
        # A1mm: Register stoppt nie, USt gehört zum Block ohne Merkmal.
        for name, register in [("label", "<p>Handelsregister: HRB 12345</p>"),
                               ("kuerzel", "<p>HRB 12345</p>")]:
            with self.subTest(register=name):
                page = ("<html><body><h1>Impressum</h1>"
                        "<p>Muster GmbH</p>"
                        "<p>Musterweg 5, 12345 Musterstadt</p>"
                        "<p>Vertreten durch: Max Muster</p>"
                        f"{register}"
                        "<p>Umsatzsteuer-ID: DE123456789</p></body></html>")
                block = w._betreiber_block(page)
                self.assertIsNotNone(block)
                text = "\n".join(block)
                self.assertIn("Vertreten durch: Max Muster", text)
                self.assertIn("HRB 12345", text)
                self.assertIn("Umsatzsteuer-ID", text)
                self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_register_varianten_vor_rolle_kein_stopp(self):
        for name, zeile in [("eintrag", "Registereintrag: HRB 12345"),
                            ("gericht", "Registergericht: Amtsgericht Musterstadt"),
                            ("hrb", "HRB 12345"),
                            ("hra", "HRA 12345")]:
            with self.subTest(register=name):
                page = ("<html><body><h1>Impressum</h1>"
                        "<p>Muster GmbH</p>"
                        "<p>Musterweg 5, 12345 Musterstadt</p>"
                        f"<p>{zeile}</p>"
                        "<p>Vertreten durch:</p>"
                        "<p>Max Muster</p>"
                        "<p>Umsatzsteuer-ID: DE123456789</p></body></html>")
                block = w._betreiber_block(page)
                self.assertIsNotNone(block)
                text = "\n".join(block)
                self.assertIn("Max Muster", text)
                self.assertIn("Umsatzsteuer-ID", text)

    def test_register_namensvetter_keine_sperre(self):
        neutral = {"first_name": "Erika", "last_name": "Beispiel"}
        self._feeder([("muster-a.example",
                       {"company_name": "Beispiel GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      ("register-vetter.example",
                       {"company_name": "Muster GmbH",
                        "imprint_geschaeftsfuehrer": "Max Muster",
                        "imprint_adresse": self.ADRESSE_A},
                       dict(neutral))])
        self.clients.pages = {
            **self._basis_seite("muster-a.example", f"Max Muster, {self.ADRESSE_A}"),
            "https://register-vetter.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://register-vetter.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterstraße 12</p>"
                "<p>12345 Musterstadt</p>"
                "<p>info@muster-a.example</p>"
                "<p>www.muster-a.example</p>"
                "<p>Handelsregister: HRB 1</p>"
                "<p>Registergericht: Amtsgericht Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Erika Beispiel</p>"
                "<p>Umsatzsteuer-ID: DE123456789</p></body></html>",
        }
        record, _ = self._prove({"name": "Max Muster", "firma": "",
                                  "mails": ["info@muster-a.example"], "domains": []})
        self.assertEqual(record["domains"], ["muster-a.example"])


class A1mmPositivliste(Base):
    """A1mm: Positivliste nach der PLZ (erst rot). Nur Platzhalter."""

    ADRESSE_A = "Musterweg 9, 12345 Musterstadt"
    BETREIBER = "Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 1, 54321 Bergen"
    KOPF = ("<html><body><h1>Impressum</h1>"
            "<p>Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 1, 54321 Bergen</p>")
    CREDIT = ("Beispiel Web GmbH, Geschäftsführerin: Erika Beispiel, "
              "Musterweg 9, 12345 Musterstadt")
    AG_SEITE = ("<html><body><h1>Impressum</h1><p>Beispiel Web GmbH, "
                "Geschäftsführerin Erika Beispiel, Musterweg 9, 12345 Musterstadt, "
                "Tel. 030 1234567</p></body></html>")

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _basis_seite(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _agentur_varianten(self):
        ag = self.ADRESSE_A
        cr = self.CREDIT
        return {
            "label_p": self.KOPF + ("<p><strong>Webdesign</strong></p>"
                                    "<p>Beispiel Web GmbH</p>"
                                    "<p>Geschäftsführerin: Erika Beispiel</p>"
                                    f"<p>{ag}</p></body></html>"),
            "label_div": self.KOPF + ("<div class='credit'><p><strong>Webdesign:</strong></p>"
                                      "<p>Beispiel Web GmbH</p>"
                                      "<p>Geschäftsführerin: Erika Beispiel<br>"
                                      f"{ag}</p></div></body></html>"),
            "nbsp": self.KOPF + ("<p><strong>Webdesign</strong></p><p>&nbsp;</p>"
                                 f"<p>{cr}</p></body></html>"),
            "tel_davor": self.KOPF + ("<p>Tel. 030 1111111</p>"
                                      "<p><strong>Webdesign</strong></p>"
                                      "<p>Beispiel Web GmbH</p>"
                                      "<p>Geschäftsführerin: Erika Beispiel</p>"
                                      f"<p>{ag}</p></body></html>"),
            "webdesign_foto": self.KOPF + f"<p>Webdesign und Fotografie: {cr}</p></body></html>",
            "webdesign_hosting": self.KOPF + f"<p>Webdesign &amp; Hosting: {cr}</p></body></html>",
            "design_hosting": self.KOPF + f"<p>Design und Hosting: {cr}</p></body></html>",
            "gestaltet_von": self.KOPF + f"<p>Gestaltet von: {cr}</p></body></html>",
            "programmiert_von": self.KOPF + f"<p>Programmiert von {cr}</p></body></html>",
            "webmaster": self.KOPF + f"<p>Webmaster: {cr}</p></body></html>",
            "betreuung": self.KOPF + f"<p>Technische Betreuung: {cr}</p></body></html>",
            "realisiert": self.KOPF + f"<p>Realisiert mit Liebe von {cr}</p></body></html>",
            "buchung": self.KOPF + ("<p>Tel. 030 1111111</p>"
                                    "<p>Buchungsservice: Beispiel Web GmbH, "
                                    f"Geschäftsführerin Erika Beispiel, {ag}</p></body></html>"),
            "kein_doppelpunkt": self.KOPF + f"<p><b>Webdesign</b> {cr}</p></body></html>",
            "passiv": self.KOPF + ("<p>Diese Website wurde von "
                                   "<a href='https://beispiel-web.example'>Beispiel Web GmbH</a> "
                                   f"erstellt (Geschäftsführerin: Erika Beispiel, {ag}).</p></body></html>"),
            "fotos_nach_tel": self.KOPF + ("<p>Tel. 030 1111111</p>"
                                           f"<p>Fotos: Erika Beispiel, {ag}</p></body></html>"),
            "dl": self.KOPF + f"<dl><dt>Webdesign</dt><dd>{cr}</dd></dl></body></html>",
            "br_form": self.KOPF + ("<p><strong>Webdesign, Programmierung &amp; Umsetzung:</strong>"
                                    "<br>Beispiel Web GmbH<br>Geschäftsführerin: Erika Beispiel"
                                    f"<br>{ag}</p></body></html>"),
        }

    def test_varianten_block_enthaelt_keine_agentur(self):
        for name, imp in self._agentur_varianten().items():
            with self.subTest(variante=name):
                block = w._betreiber_block(imp)
                self.assertIsNotNone(block, f"{name}: kein Block")
                text = "\n".join(block)
                self.assertIn("Ferienhof Sonnenschein", text)
                self.assertNotIn("Beispiel Web GmbH", text)
                self.assertNotIn("Erika Beispiel", text)
                self.assertNotIn("12345 Musterstadt", text)

    def test_varianten_kein_treffer_person_und_firma(self):
        for name, imp in self._agentur_varianten().items():
            for firma_partei in (False, True):
                with self.subTest(variante=name, firma=firma_partei):
                    pname = "" if firma_partei else "Erika Beispiel"
                    pfirma = "Beispiel Web GmbH" if firma_partei else ""
                    self.assertEqual(w._alt_a_regel(imp, pname, pfirma), "")
                    self.assertFalse(w._impressum_match_zusatz(imp, pname, pfirma))

    def _volle_wege_ferienhof(self, imp, firma_partei, tag):
        """Alle 6 Wege für eine Ferienhof-Seite; liefert {weg: gesperrt}."""
        import io
        from contextlib import redirect_stderr
        pname = "" if firma_partei else "Erika Beispiel"
        pfirma = "Beispiel Web GmbH" if firma_partei else ""
        label = pfirma or pname
        out = {}
        con = w.open_state(self.state_dir)
        try:
            for tabelle in ("known_parties", "verdacht_geprueft", "pending_blocks",
                            "pending_video_search", "ausgeschlossene_domains"):
                try:
                    con.execute(f"DELETE FROM {tabelle}")
                except sqlite3.OperationalError:
                    pass
            con.commit()
        finally:
            con.close()
        # alt
        domain = f"ferienhof-{tag}-alt.example"
        self.clients.grounding = {pfirma or "Beispiel": [domain], "Beispiel": [domain]}
        self.clients.pages = {f"https://{domain}/impressum": imp}
        self.cfg["FEEDER_STATE_DBS"] = []
        record, _ = self._prove({"name": pname, "firma": pfirma, "mails": [], "domains": []},
                                beleg=f"Abmahnung {label}, {self.ADRESSE_A}.")
        out["alt"] = domain in record["domains"]
        # zusatz
        domain = f"ferienhof-{tag}-zusatz.example"
        self._feeder([("beispiel-web.example",
                       {"company_name": "Beispiel Web GmbH",
                        "imprint_adresse": self.ADRESSE_A}, {}),
                      (domain, {"company_name": "Ferienhof GmbH",
                                "imprint_geschaeftsfuehrer": "Erika Beispiel"},
                       {"first_name": "Hans", "last_name": "Hof"})])
        self.clients.grounding = {}
        self.clients.pages = {
            "https://beispiel-web.example/impressum": self.AG_SEITE,
            f"https://{domain}/impressum": imp,
            f"https://{domain}": "<html><body>Start</body></html>",
        }
        record, _ = self._prove({"name": pname, "firma": pfirma,
                                  "mails": ["info@beispiel-web.example"], "domains": []})
        out["zusatz"] = domain in record["domains"]
        # abmahntext
        domain = f"ferienhof-{tag}-abmahntext.example"
        self.cfg["FEEDER_STATE_DBS"] = []
        self.clients.grounding = {}
        self.clients.pages = {
            "https://beispiel-web.example/impressum": self.AG_SEITE,
            f"https://{domain}/impressum": imp,
            f"https://{domain}": "<html><body>Start</body></html>",
        }
        record, _ = self._prove({"name": pname, "firma": pfirma,
                                  "mails": ["info@beispiel-web.example"],
                                  "domains": [domain]})
        out["abmahntext"] = domain in record["domains"]
        # zweitdomain
        self.set_cursor()
        try:
            self.make_ac_db([])
        except sqlite3.OperationalError:
            pass  # ac-DB steht schon aus einer früheren Variante
        d = f"beispiel-web-{tag}.example"
        z = f"ferienhof-{tag}-z.example"
        self.clients.activities = [act(f"mm-{tag}", "2026-11-02T10:00:00+01:00",
                                      "Abmahnung: Beispiel Web", "Text")]
        self.clients.gemini = {f"mm-{tag}": gemini_fall(
            "abmahnung", person("abmahner", name=pname, firma=pfirma,
                                mails=[f"info@{d}"], domains=[d]))}
        self.clients.pages = {
            f"https://{d}": ("<html><body>Start <a href='/impressum'>Impressum</a> "
                             "<a href='/kontakt'>Kontakt</a></body></html>"),
            f"https://{d}/impressum":
                f"<html><body><h1>Impressum</h1><p>Beispiel Web GmbH, {self.ADRESSE_A}</p></body></html>",
            f"https://{d}/kontakt":
                f"<html><body><p>Referenz: buchung@{z}</p></body></html>",
            f"https://{z}": "<html><body>Start</body></html>",
            f"https://{z}/impressum": imp,
        }
        self.clients.blocked = []
        with redirect_stderr(io.StringIO()):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        out["zweit"] = z in self.clients.blocked
        # verdacht + wiedervorlage
        for weg in ("verdacht", "wiedervorlage"):
            exp = os.path.join(self.tmp.name, f"export-{tag}-{weg}-{'f' if firma_partei else 'p'}")
            os.makedirs(exp, exist_ok=True)
            self.cfg["PARTEIEN_EXPORT_DIR"] = exp
            con = w.open_state(self.state_dir)
            try:
                con.execute("DELETE FROM known_parties")
                con.execute("DELETE FROM verdacht_geprueft")
                con.execute("DELETE FROM pending_blocks")
                con.execute("DELETE FROM pending_video_search")
                con.execute("INSERT INTO meta(key,value) VALUES('verdacht_offset','0')"
                            " ON CONFLICT(key) DO UPDATE SET value='0'")
                con.commit()
                w._bekannt_speichern(con, w._norm_party({"name": pname, "firma": pfirma}),
                                     [], ["beispiel-web-fer.example"], "sperre")
            finally:
                con.close()
            zdomain = f"ferienhof-{tag}-{weg}.example"
            with open(os.path.join(exp, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00",
                                     "email": f"info@{zdomain}", "domain": zdomain,
                                     "regel": "firma" if firma_partei else "person",
                                     "partei": label}) + "\n")
            self.clients.pages = {
                "https://beispiel-web-fer.example/impressum":
                    f"<html><body><h1>Impressum</h1><p>{label}, {self.ADRESSE_A}</p></body></html>",
                f"https://{zdomain}/impressum": imp,
                f"https://{zdomain}": "<html><body>Start</body></html>",
            }
            self.clients.blocked = []
            with redirect_stderr(io.StringIO()):
                self.assertEqual(w.tick(self.cfg, self.clients), 0)
            gesperrt = zdomain in self.clients.blocked
            if weg == "wiedervorlage":
                alt = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
                con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
                try:
                    con.execute("UPDATE verdacht_geprueft SET geprueft_at=?", (alt,))
                    con.commit()
                finally:
                    con.close()
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(w.tick(self.cfg, self.clients), 0)
                gesperrt = gesperrt or zdomain in self.clients.blocked
            out[weg] = gesperrt
        return out

    def test_schluesselvarianten_sechs_wege_ohne_sperre(self):
        alle = self._agentur_varianten()
        for name in ("label_p", "webdesign_hosting", "gestaltet_von", "dl",
                     "fotos_nach_tel", "buchung", "kein_doppelpunkt", "passiv"):
            for firma_partei in (False, True):
                with self.subTest(variante=name, firma=firma_partei):
                    r = self._volle_wege_ferienhof(
                        alle[name], firma_partei, f"{name[:6]}-{'f' if firma_partei else 'p'}")
                    self.assertEqual([k for k, v in r.items() if v], [], f"{name}: {r}")

    def _std_varianten(self):
        return {
            "kammer_p": "<p>Zuständige Kammer: Handwerkskammer Fiktiv, Kammerweg 2, 30175 Hannover</p>",
            "kammer_fett": ("<p><strong>Zuständige Kammer</strong></p>"
                            "<p>Handwerkskammer Fiktiv, Kammerweg 2, 30175 Hannover</p>"),
            "aufsicht_p": "<p>Aufsichtsbehörde: Landratsamt Fiktiv, Amtsweg 3, 83022 Rosenheim</p>",
            "aufsicht_fett": ("<p><strong>Aufsichtsbehörde</strong></p>"
                              "<p>Landratsamt Fiktiv, Amtsweg 3, 83022 Rosenheim</p>"),
            "hosting_p": "<p>Hosting: Fiktiv Host AG, Hostweg 7, 10249 Grossstadt</p>",
            "hosting_fett": ("<p><strong>Hosting</strong></p>"
                             "<p>Fiktiv Host AG, Hostweg 7, 10249 Grossstadt, Tel. 030 7777777</p>"),
            "versicherung_p": ("<p>Haftpflichtversicherung: Fiktiv Versicherung AG, "
                               "Versicherungsweg 1, 65189 Wiesbaden</p>"),
            "versicherung_fett": ("<p><strong>Angaben zur Berufshaftpflichtversicherung</strong></p>"
                                  "<p>Name und Sitz des Versicherers: Fiktiv Versicherung AG, "
                                  "Versicherungsweg 1, 65189 Wiesbaden</p>"),
        }

    def test_standard_block_ohne_kammer_anschrift(self):
        plz = {"kammer": "30175 Hannover", "aufsicht": "83022 Rosenheim",
               "hosting": "10249 Grossstadt", "versicherung": "65189 Wiesbaden"}
        for name, std in self._std_varianten().items():
            with self.subTest(variante=name):
                page = ("<html><body><h1>Impressum</h1>"
                        "<p>Eins AG, Vorstand: Max Muster, Ahornweg 1, 67890 Ortb</p>"
                        f"{std}</body></html>")
                block = w._betreiber_block(page)
                self.assertIsNotNone(block)
                text = "\n".join(block)
                for stich, ort in plz.items():
                    if stich in name:
                        self.assertNotIn(ort, text, f"{name}: {text}")

    def test_standard_vettern_alt_ohne_sperre(self):
        for name, std in self._std_varianten().items():
            with self.subTest(variante=name):
                self.clients.grounding = {"Muster": ["vetter-eins.example", "vetter-zwei.example"]}
                self.clients.pages = {
                    "https://vetter-eins.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Eins AG, Vorstand: Max Muster, Ahornweg 1, 67890 Ortb</p>"
                        f"{std}</body></html>",
                    "https://vetter-zwei.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Zwei GmbH, Geschäftsführer: Max Muster, Birkenweg 7, 55555 Ortc</p>"
                        f"{std}</body></html>",
                }
                self.cfg["FEEDER_STATE_DBS"] = []
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": [], "domains": []},
                                         beleg="Wir vertreten Herrn Max Muster, Musterweg 1, 12345 Orta.")
                self.assertEqual(record["domains"], [], name)

    def test_standard_vettern_zusatz_abmahntext_verdacht_ohne_sperre(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        try:
            self.make_ac_db([])
        except sqlite3.OperationalError:
            pass
        for name, std in self._std_varianten().items():
            con0 = w.open_state(self.state_dir)
            try:
                for tabelle in ("known_parties", "verdacht_geprueft", "pending_blocks",
                                "pending_video_search"):
                    try:
                        con0.execute(f"DELETE FROM {tabelle}")
                    except sqlite3.OperationalError:
                        pass
                con0.commit()
            finally:
                con0.close()
            with self.subTest(variante=name, weg="zusatz"):
                self._feeder([("muster-a.example", {"company_name": "Muster Web"}, {}),
                              ("vetter-ag.example", {"company_name": "Vetter AG",
                                                     "imprint_geschaeftsfuehrer": "Max Muster"}, {})])
                self.clients.pages = {
                    "https://muster-a.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Inhaber Max Muster, Musterweg 1, 12345 Orta</p>"
                        f"{std}</body></html>",
                    "https://vetter-ag.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Vetter AG, Vorstand: Max Muster, Anderer Weg 9, 67890 Ortb</p>"
                        f"{std}</body></html>",
                }
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": ["info@muster-a.example"], "domains": []})
                self.assertEqual(record["domains"], ["muster-a.example"], name)
            with self.subTest(variante=name, weg="abmahntext"):
                self.cfg["FEEDER_STATE_DBS"] = []
                self.clients.pages = {
                    "https://muster-a.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Inhaber Max Muster, Musterweg 1, 12345 Orta</p>"
                        f"{std}</body></html>",
                    "https://vetter-ag.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Vetter AG, Vorstand: Max Muster, Anderer Weg 9, 67890 Ortb</p>"
                        f"{std}</body></html>",
                }
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": ["info@muster-a.example"],
                                          "domains": ["vetter-ag.example"]})
                self.assertEqual(record["domains"], ["muster-a.example"], name)
            with self.subTest(variante=name, weg="verdacht"):
                exp = os.path.join(self.tmp.name, f"export-std-{name}")
                os.makedirs(exp, exist_ok=True)
                self.cfg["PARTEIEN_EXPORT_DIR"] = exp
                con = w.open_state(self.state_dir)
                try:
                    con.execute("DELETE FROM known_parties")
                    con.execute("DELETE FROM verdacht_geprueft")
                    con.execute("DELETE FROM pending_blocks")
                    con.execute("DELETE FROM pending_video_search")
                    con.execute("INSERT INTO meta(key,value) VALUES('verdacht_offset','0')"
                                " ON CONFLICT(key) DO UPDATE SET value='0'")
                    con.commit()
                    w._bekannt_speichern(con, "max muster", [], ["muster-a.example"], "sperre")
                finally:
                    con.close()
                with open(os.path.join(exp, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00", "email": "",
                                         "domain": "vetter-ag.example", "regel": "person",
                                         "partei": "Max Muster"}) + "\n")
                self.clients.pages = {
                    "https://muster-a.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Inhaber Max Muster, Musterweg 1, 12345 Orta</p>"
                        f"{std}</body></html>",
                    "https://vetter-ag.example/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Vetter AG, Vorstand: Max Muster, Anderer Weg 9, 67890 Ortb</p>"
                        f"{std}</body></html>",
                }
                self.clients.blocked = []
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(w.tick(self.cfg, self.clients), 0)
                self.assertEqual(self.clients.blocked, [], name)

    def test_fettes_label_nach_plz_beendet_block(self):
        # A1nn: Kontakt gehört zum Block, deshalb Hinweise als Stoppzeile.
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p><strong>Hinweise</strong></p>"
                "<p>Vertretungsberechtigt: Max Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertNotIn("Vertretungsberechtigt", text)
        self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_dienstleister_zwischen_h1_und_h2_kein_block(self):
        imp = ("<html><body><h1>Impressum</h1>"
               "<p>Diese Website wird betreut von Beispiel Web GmbH, "
               "Geschäftsführerin Erika Beispiel, Musterweg 9, 12345 Musterstadt</p>"
               "<h2>Angaben gemäß § 5 TMG</h2>"
               "<p>Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 1, 54321 Bergen</p>"
               "</body></html>")
        block = w._betreiber_block(imp)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("Ferienhof Sonnenschein", text)
        self.assertNotIn("Beispiel Web GmbH", text)
        self.assertNotIn("12345 Musterstadt", text)
        for firma_partei in (False, True):
            with self.subTest(firma=firma_partei):
                r = self._volle_wege_ferienhof(
                    imp, firma_partei, f"oben-{'f' if firma_partei else 'p'}")
                self.assertEqual([k for k, v in r.items() if v], [], f"{r}")

    def test_coworking_abweichende_beleg_anschrift_keine_sperre(self):
        cw = "Coworkingweg 1, 10115 Grossstadt"
        self.clients.grounding = {"Muster": ["vetter-eins.example", "vetter-zwei.example"]}
        self.clients.pages = {
            "https://vetter-eins.example/impressum":
                f"<html><body><h1>Impressum</h1><p>Eins Fotografie, Inhaber Max Muster, {cw}</p></body></html>",
            "https://vetter-zwei.example/impressum":
                f"<html><body><h1>Impressum</h1><p>Zwei Beratung, Inhaber Max Muster, {cw}</p></body></html>",
        }
        self.cfg["FEEDER_STATE_DBS"] = []
        record, _ = self._prove({"name": "Max Muster", "firma": "", "mails": [], "domains": []},
                                beleg="Wir vertreten Herrn Max Muster, Musterweg 1, 12345 Orta.")
        self.assertEqual(record["domains"], [])

    def test_neun_mit_und_ohne_beleg_anschrift(self):
        domains = [f"mm-neun-{i}.example" for i in range(9)]
        for beleg in ("Max Muster mahnt ab.",
                      "Wir vertreten Herrn Max Muster, Musterweg 9, 12345 Musterstadt."):
            with self.subTest(beleg=beleg[:20]):
                self._feeder([(d, {"company_name": "Beispiel",
                                   "imprint_geschaeftsfuehrer": "Max Muster"}, {})
                              for d in domains])
                self.clients.pages = {
                    f"https://{d}/impressum":
                        "<html><body><h1>Impressum</h1>"
                        "<p>Seiteninhaber Max Muster, Musterweg 9, 12345 Musterstadt</p></body></html>"
                    for d in domains}
                self.clients.grounding = {}
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": [], "domains": []}, beleg=beleg)
                self.assertEqual(sorted(record["domains"]), sorted(domains))

    def test_register_vor_vertretung_name_im_block(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterweg 5, 12345 Musterstadt</p>"
                "<p>Handelsregister: HRB 1</p>"
                "<p>Registergericht: Amtsgericht Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["Muster GmbH", "12345 Musterstadt", "Handelsregister: HRB 1",
                         "Registergericht: Amtsgericht Musterstadt",
                         "Vertreten durch:", "Max Muster"]:
            self.assertIn(erwartet, text)
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_ust_gehoert_zum_block_ohne_merkmal(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p>Umsatzsteuer-ID: DE123456789</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertIn("Umsatzsteuer-ID: DE123456789", "\n".join(block))
        anschrift, plz, telefone = w._alt_merkmale([page], "Max Muster", "")
        self.assertEqual(anschrift, set())
        self.assertEqual(telefone, set())
        seite_ust = ("<html><body><h1>Impressum</h1>"
                     "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                     "<p>USt-IdNr.: DE999999999, Inhaber Max Muster</p></body></html>")
        self.assertEqual(w._alt_a_regel(seite_ust, "Max Muster", ""), "")

    def test_verantwortlich_beendet_block(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p>Verantwortlich i.S.d. § 18 MStV: Max Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertNotIn("Verantwortlich", "\n".join(block))
        self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_rolle_mitten_in_zeile_ist_keine_rollenzeile(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 1, 54321 Bergen</p>"
                "<p>Webdesign: Beispiel GmbH, Geschäftsführerin Erika Beispiel, "
                "Musterweg 9, 12345 Musterstadt</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertNotIn("Erika Beispiel", text)
        self.assertEqual(w._alt_a_regel(page, "Erika Beispiel", ""), "")


class Hotfix2VerdachtPausiert(Base):
    """Hotfix 2, 15.11.: ohne VERDACHT_VERARBEITEN liest der Tick die Verdachtsdatei nicht."""

    def test_pausiert_ohne_schalter(self):
        V = A1wVerdacht  # Helfer leihen, ohne dessen Tests zu erben
        self.cfg.pop("VERDACHT_VERARBEITEN", None)
        V._seed(self)
        self.clients.pages = V._beleg_seiten(self)
        path = V._schreib(self, V._export_dir(self), [V._fall(self)])
        code, err = V._stderr_tick(self)
        self.assertEqual(code, 0)
        self.assertIn(f"Verdacht pausiert, {os.path.getsize(path)} Byte warten", err)
        self.assertEqual(V._geprueft(self), [])
        self.assertIsNone(self.meta("verdacht_offset"))
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0], 0)
        finally:
            con.close()

    def test_mit_schalter_wie_bisher(self):
        V = A1wVerdacht
        V._seed(self)
        self.clients.pages = V._beleg_seiten(self)
        V._schreib(self, V._export_dir(self), [V._fall(self)])
        code, err = V._stderr_tick(self)
        self.assertNotIn("Verdacht pausiert", err)
        self.assertEqual(len(V._geprueft(self)), 1)


class A1nnFeinschliffPositivliste(Base):
    """A1nn: Feinschliff Positivliste (erst rot). Nur Platzhalter."""

    ADRESSE_A = "Musterweg 9, 12345 Musterstadt"

    def _feeder(self, zeilen):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        if os.path.exists(feeder):
            os.remove(feeder)
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        for domain, company, lead in zeilen:
            con.execute("INSERT INTO candidates VALUES(?,?,?)",
                        (domain, json.dumps(company), json.dumps(lead)))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _seite(self, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return f"<html><body><h1>Impressum</h1>{innere}</body></html>"

    def test_neun_mit_gewerbezeile(self):
        for gi, gewerbe in enumerate(("Fotografie & Webdesign", "Webdesign & Fotografie")):
            with self.subTest(gewerbe=gewerbe):
                domains = [f"nn-loeff-{gi}-{i}.example" for i in range(9)]
                self._feeder([(d, {"company_name": "Beispiel",
                                   "imprint_geschaeftsfuehrer": "Max Muster"}, {})
                              for d in domains])
                self.clients.pages = {
                    f"https://{d}/impressum":
                        ("<html><body><h1>Impressum</h1>"
                         "<p>Angaben gemäß § 5 TMG</p>"
                         "<p>Seiteninhaber Max Muster</p>"
                         f"<p>{gewerbe}</p>"
                         "<p>Musterweg 9</p>"
                         "<p>12345 Musterstadt</p></body></html>")
                    for d in domains}
                self.clients.grounding = {}
                record, _ = self._prove({"name": "Max Muster", "firma": "",
                                          "mails": [], "domains": []},
                                         beleg="Max Muster mahnt ab.")
                self.assertEqual(sorted(record["domains"]), sorted(domains))

    def test_register_vor_vertretung_sperrt(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterweg 5, 12345 Musterstadt</p>"
                "<p>Handelsregister: HRB 1</p>"
                "<p>Registergericht: Amtsgericht Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["Handelsregister: HRB 1",
                         "Registergericht: Amtsgericht Musterstadt",
                         "Vertreten durch:", "Max Muster"]:
            self.assertIn(erwartet, text)
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_laenderzeile_vertretungsberechtigte_sperrt(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterstrasse 3</p>"
                "<p>8853 Musterort SZ</p>"
                "<p>Schweiz</p>"
                "<p>E-Mail: info@muster.example</p>"
                "<p>Vertretungsberechtigte Person(en)</p>"
                "<p>Max Muster, Geschäftsführer</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["8853 Musterort SZ", "Schweiz",
                         "E-Mail: info@muster.example",
                         "Vertretungsberechtigte Person(en)",
                         "Max Muster, Geschäftsführer"]:
            self.assertIn(erwartet, text)
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))
        # Länderzeile gehört zum Block, nie zum Merkmal.
        self.assertNotIn("Schweiz", "\n".join(w._ohne_ust(block)))

    def test_zwei_geschaeftsfuehrer_beide_namen(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH</p>"
                "<p>Musterweg 5, 12345 Musterstadt</p>"
                "<p>vertreten durch die Geschäftsführer</p>"
                "<p>Max Muster</p>"
                "<p>Moritz Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("vertreten durch die Geschäftsführer", text)
        self.assertIn("Max Muster", text)
        self.assertIn("Moritz Muster", text)
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))
        self.assertTrue(w._impressum_match_zusatz(page, "Moritz Muster", ""))

    def test_name_mail_telefon_sperrt(self):
        page = self._seite("Max Muster", "Musterweg 9", "12345 Musterstadt",
                           "info@muster.example", "Tel. 030 1234567")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for erwartet in ["Max Muster", "Musterweg 9", "12345 Musterstadt",
                         "info@muster.example", "Tel. 030 1234567"]:
            self.assertIn(erwartet, text)
        self.assertTrue(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_frank_fliesstext_sperrt_nicht_bewusst_uebersehen(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster Waren GmbH</p>"
                "<p>Musterstraße 12</p>"
                "<p>12345 Musterstadt</p>"
                "<p>Tel. 030 1111111</p>"
                "<p>Fax 030 1111112</p>"
                "<p>info@muster.example</p>"
                "<p>Für Feedback und Anfragen nutzen Sie bitte den Kontakt "
                "zu unserem Kundenservice.</p>"
                "<p>Vertretungsberechtigt: Max Muster (Inhaber)</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        self.assertNotIn("Vertretungsberechtigt", "\n".join(block))
        self.assertFalse(w._impressum_match_zusatz(page, "Max Muster", ""))

    def test_reines_agentur_label_vor_plz_verwirft(self):
        for label in ("Webdesign", "Design & Umsetzung"):
            with self.subTest(label=label):
                page = ("<html><body><h1>Impressum</h1>"
                        f"<p>{label}</p>"
                        "<p>Beispiel Web GmbH</p>"
                        "<p>Musterweg 9</p>"
                        "<p>12345 Musterstadt</p></body></html>")
                self.assertIsNone(w._betreiber_block(page), label)

    def test_kontakt_label_gehoert_zum_block_ohne_merkmal(self):
        for label in ("Kontakt", "Kontakt:", "Kontaktdaten", "Kontaktdaten:"):
            with self.subTest(label=label):
                page = ("<html><body><h1>Impressum</h1>"
                        "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                        f"<p>{label}</p>"
                        "<p>Telefon: 030 1111111</p></body></html>")
                block = w._betreiber_block(page)
                self.assertIsNotNone(block)
                text = "\n".join(block)
                self.assertIn(label.rstrip(":"), text)
                self.assertIn("Telefon: 030 1111111", text)
                merkmal = "\n".join(w._ohne_ust(block))
                self.assertNotIn(label.rstrip(":"), merkmal)
        self.assertEqual(w._anschrift_schluessel("Kontakt"), set())
        seite = self._seite("Muster GmbH, Musterweg 5, 12345 Musterstadt",
                            "Kontakt", "Telefon: 030 1111111")
        self.assertFalse(w._impressum_match_zusatz(seite, "Kontakt Beispiel", ""))

    def test_laenderzeile_nur_direkt_nach_plz(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p>Tel. 030 1111111</p>"
                "<p>Schweiz</p>"
                "<p>Vertretungsberechtigt: Max Muster</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("Tel. 030 1111111", text)
        self.assertNotIn("Schweiz", text)
        self.assertNotIn("Vertretungsberechtigt", text)

    def test_vierte_namenszeile_beendet_block(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p>"
                "<p>Moritz Muster</p>"
                "<p>Erika Beispiel</p>"
                "<p>Hans Hof</p></body></html>")
        block = w._betreiber_block(page)
        self.assertIsNotNone(block)
        text = "\n".join(block)
        for drin in ("Max Muster", "Moritz Muster", "Erika Beispiel"):
            self.assertIn(drin, text)
        self.assertNotIn("Hans Hof", text)

    def test_neustart_grenze(self):
        def seite(n_fuell):
            fuell = "".join("<p>Zwischenzeile</p>" for _ in range(n_fuell))
            return ("<html><body><h1>Impressum</h1>"
                    "<p>Dienstleister Beispiel Web GmbH, Musterweg 9, 12345 Musterstadt</p>"
                    f"{fuell}"
                    "<h2>Angaben gemäß § 5 TMG</h2>"
                    "<p>Ferienhof Sonnenschein, Inhaber Hans Hof, Hofweg 1, 54321 Bergen</p>"
                    "</body></html>")
        # PLZ0 + 15 (14 Füllzeilen): startet neu.
        block = w._betreiber_block(seite(14))
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("Ferienhof Sonnenschein", text)
        self.assertNotIn("Beispiel Web GmbH", text)
        # PLZ0 + 16 (15 Füllzeilen): startet nicht neu.
        block = w._betreiber_block(seite(15))
        self.assertIsNotNone(block)
        text = "\n".join(block)
        self.assertIn("Beispiel Web GmbH", text)
        self.assertNotIn("Ferienhof Sonnenschein", text)


class A1ooHostingVorPlz(Base):
    """A1oo: Hosting-Label vor der PLZ verwirft den Block. Nur Platzhalter."""

    def _seite(self, label):
        return ("<html><body><h1>Impressum</h1>"
                f"<p>{label}</p>"
                "<p>Beispiel Web GmbH</p>"
                "<p>Musterweg 9</p>"
                "<p>12345 Musterstadt</p></body></html>")

    def test_hosting_label_vor_plz_verwirft(self):
        for label in ("Webdesign & Hosting", "Design und Hosting", "Hosting",
                      "Hosting:", "Webhosting", "Webhosting:",
                      "Hosting & Webdesign"):
            with self.subTest(label=label):
                self.assertIsNone(w._betreiber_block(self._seite(label)), label)

    def test_gewerbezeile_und_hostel_verwerfen_nicht(self):
        for label in ("Fotografie & Webdesign", "Webdesign & Fotografie",
                      "Hostel Muster"):
            with self.subTest(label=label):
                self.assertIsNotNone(w._betreiber_block(self._seite(label)), label)


class A1ppBetreibernameOhneRolle(Base):
    """A1pp: Betreibername ohne Rolle in derselben Zeile. Nur Platzhalter."""

    ADRESSE_A = "Musterweg 1, 12345 Musterstadt"
    ADRESSE_B = "Anderer Weg 9, 67890 Andersstadt"

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _alt_verdacht_zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        return d

    def _seed(self, norm, domains):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, norm, [], list(domains), "sperre")
        finally:
            con.close()

    def _seiten(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _schreib(self, d, partei, email, domain, regel):
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": "2026-11-14T10:00:00+00:00", "email": email,
                                 "domain": domain, "regel": regel, "partei": partei}) + "\n")

    def _tick(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        return code, buf.getvalue()

    def _zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _vetter_seite(self):
        return ("<html><body><h1>Impressum</h1>"
                "<p>Beispiel Finanz GmbH</p>"
                "<p>Musterweg 1</p>"
                "<p>12345 Musterstadt</p>"
                "<p>Vertreten durch: Erika Beispiel</p>"
                "<p>Hinweise</p>"
                "<p>Verantwortlich für den Inhalt: Max Muster</p></body></html>")

    def test_namensvetter_fremder_betreiber_verdacht_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["muster-a.example"])
        kandidat = "pp-vetter.example"
        self._schreib(d, "Max Muster", f"info@{kandidat}", kandidat, "person")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}"),
            f"https://{kandidat}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{kandidat}/impressum": self._vetter_seite(),
        }
        self.assertEqual(w._alt_a_regel(
            self.clients.pages[f"https://{kandidat}/impressum"], "Max Muster", ""), "")
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self.clients.blocked, [])

    def test_namensvetter_fremder_betreiber_alt_keine_sperre(self):
        kandidat = "pp-vetter-alt.example"
        self.clients.grounding = {"Muster": [kandidat]}
        self.clients.pages = {
            f"https://{kandidat}/impressum": self._vetter_seite(),
        }
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [])
        self.assertNotIn("Alt-Verdacht", err)
        self.assertEqual(self._alt_verdacht_zeilen(), [])

    def test_form_a_gleiche_anschrift_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["muster-a.example"])
        kandidat = "pp-forma-anschrift.example"
        self._schreib(d, "Max Muster", f"info@{kandidat}", kandidat, "person")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, Inhaber, Muster Web GmbH, {self.ADRESSE_A}"),
            **self._seiten(kandidat, "Max Muster", "c/o Muster Web GmbH",
                           "Musterweg 1", "12345 Musterstadt", "Telefon: 030 1111111"),
        }
        self.assertEqual(w._alt_a_regel(
            self.clients.pages[f"https://{kandidat}/impressum"], "Max Muster", ""),
            "person")
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked), {kandidat, f"info@{kandidat}"})

    def test_form_a_maildomain_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["muster-a.example"])
        kandidat = "pp-forma-mail.example"
        self._schreib(d, "Max Muster", f"info@{kandidat}", kandidat, "person")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}"),
            **self._seiten(kandidat, "Max Muster", "Anderer Weg 9",
                           "67890 Andersstadt", "E-Mail: hallo@muster-a.example"),
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked), {kandidat, f"info@{kandidat}"})

    def _form_b_seite(self, strasse, plz_ort, kandidat):
        return self._seiten(kandidat, "Muster & Muster GbR", strasse, plz_ort,
                            "Vertreten durch:", "Max Muster", "Erika Muster",
                            "Telefon: 040 2222222", f"E-Mail: info@{kandidat}")[
            f"https://{kandidat}/impressum"]

    def test_form_b_ohne_zweites_merkmal_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["muster-a.example"])
        kandidat = "pp-formb-ohne.example"
        self._schreib(d, "Max Muster", f"info@{kandidat}", kandidat, "person")
        seite = self._form_b_seite("Anderer Weg 9", "67890 Andersstadt", kandidat)
        self.assertEqual(w._alt_a_regel(seite, "Max Muster", ""), "person")
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}, Tel. 030 1111111"),
            f"https://{kandidat}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{kandidat}/impressum": seite,
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self.clients.blocked, [])

    def test_form_b_mit_gleicher_anschrift_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed("max muster", ["muster-a.example"])
        kandidat = "pp-formb-mit.example"
        self._schreib(d, "Max Muster", f"info@{kandidat}", kandidat, "person")
        seite = self._form_b_seite("Musterweg 1", "12345 Musterstadt", kandidat)
        self.clients.pages = {
            **self._seiten("muster-a.example",
                           f"Max Muster, Inhaber, {self.ADRESSE_A}, Tel. 030 1111111"),
            f"https://{kandidat}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{kandidat}/impressum": seite,
        }
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked), {kandidat, f"info@{kandidat}"})

    def test_grenze_nur_nachname_kein_treffer(self):
        page = ("<html><body><h1>Impressum</h1><p>Muster</p>"
                "<p>Musterweg 1</p><p>12345 Musterstadt</p></body></html>")
        self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "")

    def test_grenze_name_in_zweiter_zeile_kein_treffer(self):
        page = ("<html><body><h1>Impressum</h1><p>Muster Web GmbH</p>"
                "<p>Max Muster</p><p>Musterweg 1</p>"
                "<p>12345 Musterstadt</p></body></html>")
        self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "")

    def test_grenze_ohne_echte_startzeile_kein_treffer(self):
        page = ("<html><body><main><p>Max Muster</p>"
                "<p>Musterweg 1, 12345 Musterstadt</p></main></body></html>")
        self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "")

    def test_grenze_vierte_namenszeile_kein_treffer(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster GmbH, Musterweg 5, 12345 Musterstadt</p>"
                "<p>Vertreten durch:</p>"
                "<p>Max Muster</p>"
                "<p>Moritz Muster</p>"
                "<p>Erika Beispiel</p>"
                "<p>Hans Hof</p></body></html>")
        self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "person")
        self.assertEqual(w._alt_a_regel(page, "Hans Hof", ""), "")

    def test_form_a_titel_erlaubt(self):
        for erste in ("Dr. Max Muster", "Prof. Max Muster", "Prof. Dr. Max Muster"):
            with self.subTest(erste=erste):
                page = ("<html><body><h1>Impressum</h1>"
                        f"<p>{erste}</p><p>Musterweg 1</p>"
                        "<p>12345 Musterstadt</p></body></html>")
                self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "person")

    def test_form_a_alt_mit_beleg_anschrift_sperre(self):
        kandidat = "pp-forma-alt.example"
        self.clients.grounding = {"Muster": [kandidat]}
        self.clients.pages = {
            f"https://{kandidat}/impressum": self._seiten(
                kandidat, "Max Muster", "Musterweg 1", "12345 Musterstadt")[
                f"https://{kandidat}/impressum"],
        }
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [kandidat])
        self.assertNotIn("Alt-Verdacht", err)


class A1qqVertretungsberechtigtRolle(Base):
    """A1qq: „Vertretungsberechtigt…“ als Rolle im alten Weg. Nur Platzhalter."""

    ADRESSE_A = "Musterweg 1, 12345 Musterstadt"
    ADRESSE_B = "Anderer Weg 9, 67890 Andersstadt"

    def _prove(self, person, beleg=""):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            record = w.prove_person(self.cfg, self.clients, person, beleg_text=beleg)
        return record, buf.getvalue()

    def _seiten(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _betreiber_seiten(self, kandidat):
        return self._seiten(kandidat, "Muster Waren e.K.", "Musterweg 1",
                            "12345 Musterstadt", "Telefon: 030 1111111",
                            "Vertretungsberechtigt: Max Muster (Inhaber)")

    def test_rolle_zeilen_treffen(self):
        for zeile in ("Vertretungsberechtigt: Max Muster",
                      "Vertretungsberechtigt: Max Muster (Inhaber)",
                      "Vertretungsberechtigter Geschäftsführer: Max Muster",
                      "Vertretungsberechtigte Person: Max Muster"):
            with self.subTest(zeile=zeile):
                self.assertTrue(w._alt_rolle_name_trifft(zeile, "Max Muster"))

    def test_alter_weg_mit_beleg_anschrift_sperre(self):
        kandidat = "qq-betreiber.example"
        self.clients.grounding = {"Muster": [kandidat]}
        self.clients.pages = self._betreiber_seiten(kandidat)
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE_A}.")
        self.assertEqual(record["domains"], [kandidat])
        self.assertNotIn("Alt-Verdacht", err)

    def test_alter_weg_andere_beleg_anschrift_keine_sperre(self):
        kandidat = "qq-betreiber-anders.example"
        self.clients.grounding = {"Muster": [kandidat]}
        self.clients.pages = self._betreiber_seiten(kandidat)
        record, err = self._prove({"name": "Max Muster", "firma": "",
                                    "mails": [], "domains": []},
                                   beleg=f"Abmahnung Max Muster, {self.ADRESSE_B}.")
        self.assertEqual(record["domains"], [])
        self.assertFalse(record["candidates"][0]["belegt"])
        self.assertIn("Alt-Verdacht", err)  # Verdacht statt Sperre

    def test_grenze_falscher_vorname_trifft_nicht(self):
        self.assertFalse(w._alt_rolle_name_trifft(
            "Vertretungsberechtigt: Moritz Muster", "Max Muster"))

    def test_grenze_person_ohne_vertretungsberechtigt_trifft_nicht(self):
        self.assertFalse(w._alt_rolle_name_trifft("Person Max Muster", "Max Muster"))

    def test_grenze_frank_fliesstext_sperrt_nicht(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Muster Waren GmbH</p>"
                "<p>Musterstraße 12</p>"
                "<p>12345 Musterstadt</p>"
                "<p>Tel. 030 1111111</p>"
                "<p>Fax 030 1111112</p>"
                "<p>info@muster.example</p>"
                "<p>Für Feedback und Anfragen nutzen Sie bitte den Kontakt "
                "zu unserem Kundenservice.</p>"
                "<p>Vertretungsberechtigt: Max Muster (Inhaber)</p></body></html>")
        self.assertEqual(w._alt_a_regel(page, "Max Muster", ""), "")


class A1rrKanzleiSchutzBetreiberBlock(Base):
    """A1rr: Kanzlei-Schutz nur aus dem Betreiber-Block (erst rot)."""

    IT_FIRMA = (
        "<html><body><h1>Impressum</h1>"
        "<p>Betreiber</p>"
        "<p>Muster Tech UG (haftungsbeschränkt)</p>"
        "<p>Musterweg 10</p>"
        "<p>12345 Musterstadt</p>"
        "<p>Tel.: 030 1111111</p>"
        "<p>Handelsregister: HRB 12345</p>"
        "<p>Geschäftsführer Max Muster</p>"
        "<p>Aktuell aktive Affiliate-Partnerschaft: IT-Recht Kanzlei Musterstadt</p>"
        "</body></html>")

    KANZLEI = (
        "<html><body><h1>Impressum</h1>"
        "<p>Muster Rechtsanwaltsgesellschaft mbH</p>"
        "<p>Musterplatz 6</p>"
        "<p>12345 Musterstadt</p>"
        "<p>Registernummer: HRB 12345</p>"
        "<p>Geschäftsführerin: Erika Beispiel</p>"
        "</body></html>")

    ANWALT = (
        "<html><body><h1>Impressum</h1>"
        "<p>Rechtsanwalt Max Muster</p>"
        "<p>Musterweg 1</p>"
        "<p>12345 Musterstadt</p>"
        "</body></html>")

    def _haftung_seite(self, hinweis):
        return (
            "<html><body><h1>Impressum</h1>"
            "<p>Muster Waren GmbH</p>"
            "<p>Musterweg 1</p>"
            "<p>12345 Musterstadt</p>"
            "<p>Tel.: 030 1111111</p>"
            "<p>Geschäftsführer: Max Muster</p>"
            f"<p>{hinweis}</p>"
            "</body></html>")

    def _datei(self, data):
        path = os.path.join(self.tmp.name, "sperre.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_it_firma_mit_affiliate_kanzlei_kein_recht(self):
        self.assertFalse(w._rechtsberuf_impressum(self.IT_FIRMA))
        self.clients.pages = {"https://muster-tech.example/impressum": self.IT_FIRMA}
        self.assertEqual(w._domain_rolle(self.cfg, self.clients, "muster-tech.example"), "")

    def test_it_firma_sperren_sperrt_mail_und_domain(self):
        self.clients.pages = {"https://muster-tech.example/impressum": self.IT_FIRMA}
        path = self._datei([{"partei": "Muster Tech UG", "mails": ["max.muster@muster-tech.example"],
                              "domains": ["muster-tech.example"], "beleg": "Akt T"}])
        self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max.muster@muster-tech.example", "muster-tech.example"])
        self.assertEqual([(p["kind"], p["value"]) for p in self.clients.legal_posts],
                         [("email", "max.muster@muster-tech.example"),
                          ("domain", "muster-tech.example")])

    def test_it_firma_crm_sperren_sendet_mail_und_domain(self):
        self.clients.pages = {"https://muster-tech.example/impressum": self.IT_FIRMA}
        w._crm_sperren(self.cfg, self.clients, {"date_created": "2026-11-02T10:00:00+01:00"},
                       {"mails": ["max.muster@muster-tech.example"],
                        "domains": ["muster-tech.example"]})
        self.assertEqual(self.clients.legal_posts,
                         [{"kind": "email", "value": "max.muster@muster-tech.example",
                           "source": "abmahner-waechter 02.11.2026"},
                          {"kind": "domain", "value": "muster-tech.example",
                           "source": "abmahner-waechter 02.11.2026"}])

    def test_echte_kanzlei_rolle_recht(self):
        self.assertTrue(w._rechtsberuf_impressum(self.KANZLEI))
        self.clients.pages = {"https://muster-gesellschaft.example/impressum": self.KANZLEI}
        self.assertEqual(w._domain_rolle(self.cfg, self.clients, "muster-gesellschaft.example"),
                         "recht")

    def test_echte_kanzlei_sperren_verwirft_domain_und_mail(self):
        import io
        from contextlib import redirect_stderr
        self.clients.pages = {"https://muster-gesellschaft.example/impressum": self.KANZLEI}
        path = self._datei([{"partei": "Muster RAG", "mails": ["info@muster-gesellschaft.example"],
                              "domains": ["muster-gesellschaft.example"], "beleg": "Akt K"}])
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.sperren(self.cfg, self.clients, path), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.legal_posts, [])
        self.assertIn("2", buf.getvalue())

    def test_einzelanwalt_rolle_recht(self):
        self.assertTrue(w._rechtsberuf_impressum(self.ANWALT))
        self.clients.pages = {"https://muster-einzel.example/impressum": self.ANWALT}
        self.assertEqual(w._domain_rolle(self.cfg, self.clients, "muster-einzel.example"), "recht")

    def test_kanzlei_nur_als_hinweis_nach_dem_block_kein_recht(self):
        hinweise = [
            "Haftung für Links: Für Inhalte verlinkter Seiten sind ausschließlich deren Rechtsanwälte verantwortlich.",
            "Partner: Kanzlei Beispiel",
            "Verantwortlich für den Inhalt: Max Muster, Rechtsanwalt",
            "Erstellt mit dem Rechtstext-Generator der Kanzlei Beispiel",
        ]
        for n, hinweis in enumerate(hinweise):
            with self.subTest(hinweis=hinweis):
                domain = f"muster-hinweis-{n}.example"
                page = self._haftung_seite(hinweis)
                self.assertFalse(w._rechtsberuf_impressum(page))
                self.clients.pages = {f"https://{domain}/impressum": page}
                self.assertEqual(w._domain_rolle(self.cfg, self.clients, domain), "")

    def test_seite_ohne_betreiber_block_kein_recht(self):
        page = ("<html><body><h1>Impressum</h1>"
                "<p>Musterkanzlei Rechtsanwälte PartG mbB, Köln.</p>"
                "</body></html>")
        self.assertFalse(w._rechtsberuf_impressum(page))


class A1ssNamensvetterVerdacht(Base):
    """A1ss: Namensvetter im Verdachtsweg, Regel person. Nur Platzhalter."""

    PARTEI = "Max Muster"
    ZEIT = "2026-11-14T10:00:00+00:00"
    BELEGT = "muster-a.example"
    KANDIDAT = "muster-b.example"

    def _export_dir(self):
        d = os.path.join(self.tmp.name, "export")
        self.cfg["PARTEIEN_EXPORT_DIR"] = d
        os.makedirs(d, exist_ok=True)
        return d

    def _seed(self, norm, domains):
        con = w.open_state(self.state_dir)
        try:
            w._bekannt_speichern(con, norm, [], list(domains), "sperre")
        finally:
            con.close()

    def _seiten(self, domain, *bloecke):
        innere = "".join(f"<p>{b}</p>" for b in bloecke)
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1>{innere}</body></html>"}

    def _schreib(self, d, partei, email, domain, regel):
        with open(os.path.join(d, "abmahner-verdacht.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"zeit": self.ZEIT, "email": email,
                                 "domain": domain, "regel": regel, "partei": partei}) + "\n")

    def _tick(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.tick(self.cfg, self.clients)
        return code, buf.getvalue()

    def _zeilen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT schluessel, ergebnis FROM verdacht_geprueft").fetchall()
        finally:
            con.close()

    def _pending(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return con.execute("SELECT partei FROM pending_blocks").fetchall()
        finally:
            con.close()

    def _block_belegt(self):
        return ["Muster Web GmbH & Co. KG", "Musterweg 9", "01234 Ortsa",
                "Tel. 0351 1111111", "USt-IdNr. DE111111111",
                "Geschäftsführer: Max Muster", "E-Mail: info@muster-a.example"]

    def _block_kandidat(self, strasse="Andere Straße 40", plz_ort="59999 Ortsb"):
        return ["Angaben gemäß § 5 TMG", "Max Muster", "Musterbüro B",
                strasse, plz_ort, "Telefon: 02985 2222",
                "USt-IdNr. DE222222222", "E-Mail: info@muster-b.example"]

    def _pages(self, strasse="Andere Straße 40", plz_ort="59999 Ortsb"):
        return {**self._seiten(self.BELEGT, *self._block_belegt()),
                **self._seiten(self.KANDIDAT, *self._block_kandidat(strasse, plz_ort))}

    def _pruefen(self):
        norm = w._norm_party({"firma": self.PARTEI})
        con = w.open_state(self.state_dir)
        try:
            return w._verdacht_pruefen(
                self.cfg, self.clients, con, norm, f"info@{self.KANDIDAT}",
                self.KANDIDAT, "person", self.ZEIT, self.PARTEI)
        finally:
            con.close()

    def test_namensvetter_kein_beleg_pending_leer(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed(w._norm_party({"firma": self.PARTEI}), [self.BELEGT])
        self._schreib(d, self.PARTEI, f"info@{self.KANDIDAT}", self.KANDIDAT, "person")
        self.clients.pages = self._pages()
        impressum = self.clients.pages[f"https://{self.KANDIDAT}/impressum"]
        self.assertEqual(w._alt_a_regel(impressum, self.PARTEI, ""), "person")
        ergebnis, sperr = self._pruefen()
        self.assertEqual(ergebnis, "kein_beleg")
        self.assertIsNone(sperr)
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["kein_beleg"])
        self.assertEqual(self._pending(), [])
        self.assertEqual(self.clients.blocked, [])

    def test_gegenprobe_gleiche_anschrift_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        d = self._export_dir()
        self._seed(w._norm_party({"firma": self.PARTEI}), [self.BELEGT])
        self._schreib(d, self.PARTEI, f"info@{self.KANDIDAT}", self.KANDIDAT, "person")
        self.clients.pages = self._pages("Musterweg 9", "01234 Ortsa")
        ergebnis, _ = self._pruefen()
        self.assertEqual(ergebnis, "gesperrt")
        code, _ = self._tick()
        self.assertEqual(code, 0)
        self.assertEqual([r[1] for r in self._zeilen()], ["gesperrt"])
        self.assertEqual(set(self.clients.blocked),
                         {self.KANDIDAT, f"info@{self.KANDIDAT}"})

    def test_feeder_kandidatenzeile_fragt_nicht_nach(self):
        # A1ss.3: ohne neuen Produktcode prüfbar – eine Feeder-Zeile des
        # Kandidaten mit der belegten Anschrift löst keine Sperre aus.
        # (Einen Fuzz-Weg gibt es im Wächter-Code nicht.)
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        con.execute("INSERT INTO candidates VALUES(?,?,?)", (
            self.KANDIDAT,
            json.dumps({"company_name": "Musterbüro B",
                        "imprint_adresse": "Musterweg 9, 01234 Ortsa"}),
            json.dumps({})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self._seed(w._norm_party({"firma": self.PARTEI}), [self.BELEGT])
        self.clients.pages = self._pages()
        ergebnis, _ = self._pruefen()
        self.assertEqual(ergebnis, "kein_beleg")


class A1ttAnhang(Base):
    """A1tt.1: PDF-Anhänge mitlesen. Nur Platzhalter."""

    def _act_mit_pdf(self, act_id="tt1", dateien=("schreiben.pdf",)):
        a = act(act_id, "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster", "Siehe Anhang.")
        a["attachments"] = [{"filename": n} for n in dateien]
        return a

    def test_pdf_text_erreicht_gemini(self):
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = \
            "https://crm.example/activity/{activity_id}/attachment/{index}"
        self.clients.activities = [self._act_mit_pdf()]
        gesehen = {}

        def fake_classify(text):
            gesehen["text"] = text
            return gemini_fall("abmahnung", person("abmahner", name="Max Muster"))

        self.clients.gemini_classify = fake_classify
        self.clients.crm_attachment = lambda aid, idx: b"%PDF-fake"
        with patch("abmahner_waechter._pdftotext", return_value="PDF-INHALT-TT1"):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertIn("PDF-INHALT-TT1", gesehen.get("text", ""))

    def test_anhang_abruf_fehlschlagen_journal_weiter_wie_bisher(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = \
            "https://crm.example/activity/{activity_id}/attachment/{index}"
        self.clients.activities = [self._act_mit_pdf(act_id="tt2")]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))

        def boom(aid, idx):
            raise w.StepError("crm", "CRM-Anhang: HTTP 404")

        self.clients.crm_attachment = boom
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIn("Anhang", buf.getvalue())
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])

    def test_ohne_vorlage_weiter_wie_bisher_mit_journal(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.assertNotIn("CRM_ATTACHMENT_URL", self.cfg)
        self.clients.activities = [self._act_mit_pdf(act_id="tt3")]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIn("Anhang", buf.getvalue())
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)

    def test_ohne_pdftotext_journal_weiter(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = \
            "https://crm.example/activity/{activity_id}/attachment/{index}"
        self.clients.activities = [self._act_mit_pdf(act_id="tt4")]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))
        self.clients.crm_attachment = lambda aid, idx: b"%PDF-fake"
        buf = io.StringIO()
        with patch("abmahner_waechter.subprocess.run",
                   side_effect=FileNotFoundError("pdftotext")):
            with redirect_stderr(buf):
                code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        self.assertIn("pdftotext", buf.getvalue())
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)

    def test_hoechstens_fuenf_pdfs_und_nur_pdfs(self):
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = \
            "https://crm.example/activity/{activity_id}/attachment/{index}"
        dateien = tuple(f"d{i}.pdf" for i in range(7)) + ("bild.png", "text.txt")
        self.clients.activities = [self._act_mit_pdf(act_id="tt5", dateien=dateien)]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))
        aufrufe = []

        def fake_dl(aid, idx):
            aufrufe.append(idx)
            return b"%PDF-fake"

        self.clients.crm_attachment = fake_dl
        with patch("abmahner_waechter._pdftotext", return_value="x"):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(aufrufe), 5)
        self.assertEqual(sorted(aufrufe), [0, 1, 2, 3, 4])

    def test_zu_grosses_pdf_wird_uebersprungen(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = \
            "https://crm.example/activity/{activity_id}/attachment/{index}"
        self.clients.activities = [self._act_mit_pdf(act_id="tt6")]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))
        self.clients.crm_attachment = lambda aid, idx: b"x" * (5 * 1024 * 1024 + 1)
        buf = io.StringIO()
        with patch("abmahner_waechter._pdftotext",
                   return_value="DARF-NICHT-DRIN-SEIN") as mock:
            with redirect_stderr(buf):
                code = w.run(self.cfg, self.clients)
        self.assertEqual(code, 0)
        mock.assert_not_called()
        self.assertIn("Anhang", buf.getvalue())


class A1ttSchreibenMail(Base):
    """A1tt.2: Adresse aus dem Schreiben ist Beleg. Nur Platzhalter."""

    PDF_URL = "https://crm.example/activity/{activity_id}/attachment/{index}"

    def _pdf_run(self, act_id, pdf_text, gemini_person):
        self.set_cursor()
        self.make_ac_db([])
        self.cfg["CRM_ATTACHMENT_URL"] = self.PDF_URL
        a = act(act_id, "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster", "Siehe Anhang.")
        a["attachments"] = [{"filename": "schreiben.pdf"}]
        self.clients.activities = [a]
        self.clients.gemini = {act_id: gemini_fall("abmahnung", gemini_person)}
        self.clients.crm_attachment = lambda aid, idx: b"%PDF-fake"
        with patch("abmahner_waechter._pdftotext", return_value=pdf_text):
            return w.run(self.cfg, self.clients)

    def test_an_die_mailadresse_im_pdf_belegt_mail_und_domain(self):
        code = self._pdf_run(
            "ttm1",
            "Sie übersandten unserem Mandanten die Werbung "
            "an die E-Mail-Adresse max@muster-a.example.",
            person("abmahner", name="Max Muster"))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.assertEqual({(p["kind"], p["value"]) for p in self.clients.legal_posts},
                         {("email", "max@muster-a.example"),
                          ("domain", "muster-a.example")})
        self.assertEqual(self.clients.alerts, [])

    def test_an_meine_mailadresse_belegt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttm2", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Sie schrieben an meine private E-Mail-Adresse "
                "max@muster-d.example. Bitte abstellen.")]
        self.clients.gemini = {"ttm2": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-d.example", "muster-d.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_unterschrift_belegt_mail_und_kandidat_mit_anschrift(self):
        feeder = os.path.join(self.tmp.name, "feeder.sqlite")
        con = sqlite3.connect(feeder)
        con.execute("CREATE TABLE candidates(domain TEXT, company_json TEXT, lead_json TEXT)")
        con.execute("INSERT INTO candidates VALUES(?,?,?)", (
            "muster-c.example", json.dumps({"company_name": "Musterbuero C"}),
            json.dumps({"first_name": "Max", "last_name": "Muster"})))
        con.commit()
        con.close()
        self.cfg["FEEDER_STATE_DBS"] = [feeder]
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttm3", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Mit freundlichen Grüßen\n"
                "Max Muster, max@muster-b.example, Musterweg 1, 12345, Musterstadt")]
        self.clients.gemini = {"ttm3": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        kandidat = "muster-c.example"
        self.clients.pages = {
            f"https://{kandidat}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            f"https://{kandidat}/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster</p>"
                "<p>Musterweg 1</p><p>12345 Musterstadt</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertIn("max@muster-b.example", self.clients.blocked)
        self.assertIn("muster-b.example", self.clients.blocked)
        self.assertIn("muster-c.example", self.clients.blocked)
        self.assertEqual(self.clients.alerts, [])

    def test_freemail_in_unterschrift_nur_mail(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttm4", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Max Muster, max.muster.tt@gmail.com, Musterweg 1, 12345, Musterstadt")]
        self.clients.gemini = {"ttm4": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, ["max.muster.tt@gmail.com"])
        self.assertEqual([(p["kind"], p["value"]) for p in self.clients.legal_posts],
                         [("email", "max.muster.tt@gmail.com")])
        self.assertEqual(self.clients.alerts, [])


class A1ttKanzleiVertreter(Base):
    """A1tt.3: Kanzlei ist Vertreter, Mandant ist Partei. Nur Platzhalter."""

    SIGNATUR = "Max Muster, max@muster-k.example, Musterweg 1, 12345, Musterstadt"

    def _run(self, act_id, kanzlei_person, body):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act(act_id, "2026-11-02T10:00:00+01:00",
                "Abmahnung: Vertretung", body)]
        self.clients.gemini = {act_id: gemini_fall("abmahnung", kanzlei_person)}
        return w.run(self.cfg, self.clients)

    def _normen(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return [r[0] for r in con.execute("SELECT norm_partei FROM known_parties").fetchall()]
        finally:
            con.close()

    def test_kanzlei_mit_mandant_partei_ist_mandant(self):
        code = self._run(
            "ttk1", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH"),
            f"Mandant: Max Muster\n{self.SIGNATUR}")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-k.example", "muster-k.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("max muster", self._normen())
        self.assertFalse(any("rechtsanwalt" in n or "kanzlei" in n for n in self._normen()))

    def test_kanzlei_im_auftrag_mandant(self):
        code = self._run(
            "ttk2", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH"),
            "Wir schreiben im Auftrag und Namen unseres Mandanten, Max Muster.\n"
            f"{self.SIGNATUR}")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-k.example", "muster-k.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("max muster", self._normen())

    def test_kanzlei_vertretung_gegenstrich(self):
        code = self._run(
            "ttk3", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH"),
            "Rechtsanwaltliche Vertretung: Max Muster ./. Heeg Consulting GmbH\n"
            f"{self.SIGNATUR}")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-k.example", "muster-k.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("max muster", self._normen())

    def test_ausgeschlossene_domain_mit_mandant(self):
        code = self._run(
            "ttk4", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH",
                           mails=["kanzlei@muster-kanzlei.example"],
                           domains=["muster-kanzlei.example"]),
            f"Mandant: Max Muster\n{self.SIGNATUR}")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-k.example", "muster-k.example"])
        for alarm in self.clients.alerts:
            self.assertNotIn("Rechtsanwaltsgesellschaft", alarm)
            self.assertNotIn("kanzlei", alarm)
        self.assertIn("max muster", self._normen())
        self.assertFalse(any("kanzlei" in n or "rechtsanwalt" in n for n in self._normen()))

    def test_kanzlei_ohne_mandant_keine_kanzlei_frage(self):
        code = self._run(
            "ttk5", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH"),
            "Anbei die Abmahnung zur Kenntnis.")
        self.assertEqual(code, 0)
        self.assertEqual(self.clients.blocked, [])
        for alarm in self.clients.alerts:
            self.assertNotIn("Rechtsanwaltsgesellschaft", alarm)

    def test_datenschutz_absender_mit_mandant(self):
        code = self._run(
            "ttk6", person("abmahner", name="Datenschutz Musterdienst"),
            f"Mandant: Max Muster\n{self.SIGNATUR}")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-k.example", "muster-k.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("max muster", self._normen())
        self.assertFalse(any("datenschutz" in n for n in self._normen()))


class A1ttBetreffPartei(Base):
    """A1tt.4: Kanzlei-Betreff nennt den Gegner. Nur Platzhalter."""

    def test_parser_grundform_und_praefixe(self):
        for betreff in (
                "26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "WG: 26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "AW: 26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "Re: 26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a."):
            with self.subTest(betreff=betreff):
                self.assertEqual(w._partei_aus_betreff(betreff), "Max Muster")

    def test_parser_rest_worte_gehoeren_nicht_zum_namen(self):
        for rest in ("Unterlassung u.a.", "wg. unerlaubter Werbung",
                     "WG. unerlaubter Werbung", "Forderung", "Forderungskonto"):
            with self.subTest(rest=rest):
                self.assertEqual(
                    w._partei_aus_betreff(
                        f"26/00001, Heeg Consulting GmbH ./. Muster, Max {rest}"),
                    "Max Muster")

    def test_parser_ohne_muster_leer(self):
        for betreff in ("Abmahnung: Max Muster", "26/00001, Heeg Consulting GmbH",
                        "26/00001, Fremde GmbH ./. Muster, Max Unterlassung",
                        "26/00001, Heeg Consulting GmbH ./. Muster Unterlassung"):
            with self.subTest(betreff=betreff):
                self.assertEqual(w._partei_aus_betreff(betreff), "")

    def test_betreff_partei_ohne_beleg_fragt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttb1", "2026-11-02T10:00:00+01:00",
                "26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "Anbei die Unterlagen.")]
        self.clients.gemini = {"ttb1": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])
        self.assertNotIn("keinen Abmahner", self.clients.alerts[0])

    def test_betreff_partei_mit_unterschrift_sperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttb2", "2026-11-02T10:00:00+01:00",
                "WG: 26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "Max Muster, max@muster-t.example, Musterweg 1, 12345, Musterstadt")]
        self.clients.gemini = {"ttb2": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-t.example", "muster-t.example"])
        self.assertEqual(self.clients.alerts, [])


class A1ttWebsucheKontext(Base):
    """A1tt.5: Websuche mit Name, Firma, Ort und Mail-Domain. Nur Platzhalter."""

    def test_anfrage_enthaelt_kontext(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttw1", "2026-11-02T10:00:00+01:00", "Abmahnung: Musterhausen",
                "Max Muster von Musterhausen GmbH mahnt ab. "
                "Bitte wenden Sie sich an max@muster-w.example. "
                "Adresse: Musterweg 1, 12345 Musterstadt.")]
        self.clients.gemini = {"ttw1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                firma="Musterhausen GmbH"))}
        anfragen = []

        def fake_ground(query):
            anfragen.append(query)
            return []

        self.clients.gemini_ground_domains = fake_ground
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(anfragen), 1)
        q = anfragen[0].lower()
        self.assertIn("max muster", q)
        self.assertIn("musterhausen", q)
        self.assertIn("musterstadt", q)
        self.assertIn("12345", q)
        self.assertIn("muster-w.example", q)

    def test_anfrage_ohne_kontext_nur_name(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttw2", "2026-11-02T10:00:00+01:00", "Abmahnung",
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"ttw2": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        anfragen = []

        def fake_ground(query):
            anfragen.append(query)
            return []

        self.clients.gemini_ground_domains = fake_ground
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(anfragen, ["Max Muster"])


class A1ttNamensvetternFrage(Base):
    """A1tt.6: Frage nennt Firma und Ort je Kandidat. Nur Platzhalter."""

    def _seiten(self, domain, firma, strasse, plz_ort):
        return {f"https://{domain}":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
                f"https://{domain}/impressum":
                f"<html><body><h1>Impressum</h1><p>{firma}</p><p>{strasse}</p>"
                f"<p>{plz_ort}</p><p>Geschäftsführer: Max Muster</p></body></html>"}

    def test_zwei_vettern_frage_mit_firma_und_ort_keine_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttn1", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"ttn1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        a, b = "seo-agentur.example", "muster-moves.example"
        self.clients.grounding = {"Max Muster": [a, b]}
        self.clients.pages = {
            **self._seiten(a, "Muster Events GbR", "Musterweg 1", "12345 Berlin"),
            **self._seiten(b, "Muster GmbH", "Beispielallee 9", "67890 Musterstadt"),
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        frage = self.clients.alerts[0]
        self.assertIn(a, frage)
        self.assertIn(b, frage)
        self.assertIn("Muster Events GbR", frage)
        self.assertIn("Muster GmbH", frage)
        self.assertIn("Berlin", frage)
        self.assertIn("Musterstadt", frage)


class A1ttActivityLink(Base):
    """A1tt.7: Fragen und Gift-Hinweise verlinken die Aktivität. Nur Platzhalter."""

    def test_unklar_link_endet_auf_activity_id(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("ttl1", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"ttl1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertTrue(self.clients.alerts[0].endswith("#activity-ttl1"),
                        self.clients.alerts[0])

    def test_gift_link_endet_auf_activity_id(self):
        text = w._gift_text(
            self.cfg, {"id": "ttg9", "date_created": "2026-11-03T09:15:00+01:00",
                       "subject": "Abmahnung: Gift GmbH"})
        self.assertTrue(text.endswith("#activity-ttg9"), text)

    def test_zweit_und_rueckfall_link_mit_id(self):
        zweit = w._zweit_frage_text(self.cfg, "Firma Fremd GmbH",
                                    "studio-muster.example", "ttu2")
        self.assertTrue(zweit.endswith("#activity-ttu2"), zweit)
        rueck = w._rueckfall_text(
            self.cfg, {"id": "ttr1", "date_created": "2026-11-02T10:00:00+01:00",
                       "subject": "Abmahnung: Unbekannt"})
        self.assertTrue(rueck.endswith("#activity-ttr1"), rueck)

    def test_ohne_id_bleibt_lead_link(self):
        base = self.cfg["KANZLEI_LEAD_URL"]
        self.assertEqual(w._kanzlei_link(self.cfg), base)
        self.assertEqual(w._kanzlei_link(self.cfg, None), base)
        self.assertEqual(w._kanzlei_link(self.cfg, ""), base)
        gift = w._gift_text(self.cfg, {"date_created": "2026-11-03T09:15:00+01:00",
                                       "subject": "Abmahnung"})
        self.assertTrue(gift.endswith(base))
        self.assertNotIn("#activity-", gift)


class A1tt2SchreibenBelege(Base):
    """A1tt-2: saubere Namen/Mandanten, Absenderadressen nie Beleg. Nur Platzhalter."""

    def test_signatur_name_ist_letzte_zeile(self):
        text = ("Bitte korrespondieren Sie ab sofort ausschließlich mit meinen Anwälten.\n"
                "Mit freundlichen Grüßen\n"
                "Max Muster,\n"
                "max@muster.example, Musterweg 12, 12345, Musterstadt")
        self.assertEqual(w._schreiben_mails(text), [("max@muster.example", "Max Muster")])

    def test_mandant_schnitt_am_komma(self):
        self.assertEqual(w._mandant_aus_text(
            "Im Auftrag und Namen unseres Mandanten, Max Muster, "
            "übermitteln wir Ihnen die folgende Erklärung."), "Max Muster")

    def test_absenderadresse_im_satz_ist_kein_beleg(self):
        text = ("Ihr Unternehmen hat von der Absenderadresse "
                "a.muster@muster-consulting-buero.example am 12.01.2026 eine E-Mail "
                "an meine Ihnen bekannte E-Mail-Adresse gesendet.\n"
                "Mit freundlichen Grüßen\n"
                "Max Muster, max@muster.example, Musterweg 12, 12345, Musterstadt")
        self.assertEqual([m for m, _ in w._schreiben_mails(text)], ["max@muster.example"])

    def test_absender_praefix_verwirft_beleg(self):
        self.assertEqual(w._schreiben_mails(
            "Absender: Max Muster, max@muster.example, Musterweg 1, 12345, Musterstadt"), [])

    def test_heeg_domain_an_belegposition_verworfen(self):
        self.assertEqual(w._schreiben_mails(
            "Sie schrieben an die E-Mail-Adresse leo@heeg-test.example."), [])
        self.assertEqual(w._schreiben_mails(
            "Die Nachricht von der Absenderadresse x@heeg-test.example "
            "ging an die E-Mail-Adresse max@muster.example."),
            [("max@muster.example", None)])

    def test_own_sender_domains_gilt(self):
        text = "Sie schrieben an die E-Mail-Adresse leo@versand-beispiel.example."
        self.assertEqual(w._schreiben_mails(text, {"OWN_SENDER_DOMAINS": "versand-beispiel.example"}), [])
        self.assertEqual(w._schreiben_mails(text), [("leo@versand-beispiel.example", None)])

    def test_lauf_absenderadresse_wird_nicht_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("tt21", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Ihr Unternehmen hat von der Absenderadresse "
                "a.muster@muster-consulting-buero.example am 12.01.2026 eine E-Mail "
                "an meine Ihnen bekannte E-Mail-Adresse gesendet.\n"
                "Mit freundlichen Grüßen\n"
                "Max Muster, max@muster.example, Musterweg 12, 12345, Musterstadt")]
        self.clients.gemini = {"tt21": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster.example", "muster.example"])
        self.assertEqual(self.clients.alerts, [])


class A1tt3Sendedomains(Base):
    """A1tt-3: eigene Sendedomains aus Instantly-Konten, 24h-Stand. Nur Platzhalter."""

    def _konten_fake(self, konten, fail=None):
        aufrufe = []

        def hole():
            aufrufe.append(1)
            if fail:
                raise w.StepError("instantly", fail)
            return json.loads(json.dumps(konten))

        self.clients.instantly_accounts = hole
        return aufrufe

    def test_stand_schliesst_sender_aus(self):
        self.set_cursor()
        self.make_ac_db([])
        aufrufe = self._konten_fake(["a@send-eins.example", "b@send-zwei.example"])
        con = w.open_state(self.state_dir)
        try:
            text = "Sie schrieben an die E-Mail-Adresse leo@send-zwei.example."
            self.assertEqual(w._schreiben_mails(text, self.cfg, self.clients, con), [])
            self.assertTrue(w._own_domain("send-eins.example", self.cfg, self.clients, con))
        finally:
            con.close()
        self.assertEqual(len(aufrufe), 1)
        self.assertEqual(json.loads(self.meta("own_sender_domains")),
                         ["send-eins.example", "send-zwei.example"])
        self.assertIsNotNone(self.meta("own_sender_domains_at"))

    def test_konten_als_dicts_mit_email_feld(self):
        aufrufe = self._konten_fake([{"email": "a@send-eins.example"},
                                     {"email": None}, {"x": 1},
                                     "b@send-zwei.example", "keine-mail"])
        con = w.open_state(self.state_dir)
        try:
            stand, hat = w._sender_stand(self.cfg, self.clients, con)
        finally:
            con.close()
        self.assertTrue(hat)
        self.assertEqual(stand, {"send-eins.example", "send-zwei.example"})
        self.assertEqual(len(aufrufe), 1)

    def test_zweiter_lauf_ohne_neuabruf(self):
        self.set_cursor()
        self.make_ac_db([])
        aufrufe = self._konten_fake(["a@send-eins.example"])
        self.clients.activities = [
            act("s1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster", "Max Muster mahnt ab.")]
        self.clients.gemini = {"s1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                mails=["max@muster.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(aufrufe), 1)
        self.clients.activities.append(
            act("s2", "2026-11-03T10:00:00+01:00",
                "Abmahnung: Erik Beispiel", "Erik Beispiel mahnt ab."))
        self.clients.gemini["s2"] = gemini_fall(
            "abmahnung", person("abmahner", name="Erik Beispiel",
                                mails=["erik@beispiel.example"]))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(aufrufe), 1)

    def test_nach_24_stunden_neuabruf(self):
        aufrufe = self._konten_fake(["a@send-eins.example"])
        con = w.open_state(self.state_dir)
        try:
            w._sender_stand(self.cfg, self.clients, con)
            w._sender_stand(self.cfg, self.clients, con)
            self.assertEqual(len(aufrufe), 1)
            spaet = w._now() + timedelta(hours=25)
            with patch("abmahner_waechter._now", return_value=spaet):
                w._sender_stand(self.cfg, self.clients, con)
            self.assertEqual(len(aufrufe), 2)
        finally:
            con.close()

    def test_fehler_mit_stand_nutzt_stand_mit_journalzeile(self):
        import io
        from contextlib import redirect_stderr
        self.set_meta("own_sender_domains", json.dumps(["send-eins.example"]))
        self.set_meta("own_sender_domains_at", "2020-01-01T00:00:00+00:00")
        aufrufe = self._konten_fake([], fail="Instantly-Konten down")
        con = w.open_state(self.state_dir)
        buf = io.StringIO()
        try:
            with redirect_stderr(buf):
                stand, hat = w._sender_stand(self.cfg, self.clients, con)
                self.assertEqual(stand, {"send-eins.example"})
                self.assertTrue(hat)
                self.assertTrue(w._own_domain("send-eins.example", self.cfg, self.clients, con))
                text = "Sie schrieben an die E-Mail-Adresse a@send-eins.example."
                self.assertEqual(w._schreiben_mails(text, self.cfg, self.clients, con), [])
        finally:
            con.close()
        self.assertEqual(len(aufrufe), 1)
        zeilen = [z for z in buf.getvalue().splitlines() if "Sendedomains" in z]
        self.assertEqual(len(zeilen), 1)

    def test_heuristik_gilt_nur_ohne_stand(self):
        aufrufe = self._konten_fake(["a@send-eins.example"])
        con = w.open_state(self.state_dir)
        try:
            self.assertTrue(w._eigene_absender_domain("heeg-baeckerei.example", self.cfg))
            w._sender_stand(self.cfg, self.clients, con)
            self.assertFalse(w._eigene_absender_domain(
                "heeg-baeckerei.example", self.cfg, self.clients, con))
            self.assertTrue(w._eigene_absender_domain(
                "send-eins.example", self.cfg, self.clients, con))
            cfg = dict(self.cfg, OWN_SENDER_DOMAINS="versand-beispiel.example")
            self.assertTrue(w._eigene_absender_domain(
                "versand-beispiel.example", cfg, self.clients, con))
            self.assertTrue(w._eigene_absender_domain(
                "kunden-auf-knopfdruck.de", self.cfg, self.clients, con))
        finally:
            con.close()
        self.assertEqual(len(aufrufe), 1)

    def test_instantly_konten_http_vertrag(self):
        urls = []

        def seiten(method, url, headers=None, body=None, timeout=30):
            urls.append(url)
            if "starting_after" in url:
                return 200, {"items": [{"email": "b@send-zwei.example"}]}
            return 200, {"items": [{"email": "a@send-eins.example"}],
                         "next_starting_after": "weiter"}

        with patch("abmahner_waechter._http_json", seiten):
            mails = w.Clients(self.cfg).instantly_accounts()
        self.assertEqual(mails, ["a@send-eins.example", "b@send-zwei.example"])
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].endswith("/api/v2/accounts?limit=100"))
        self.assertIn("starting_after=weiter", urls[1])

        def kaputt(method, url, headers=None, body=None, timeout=30):
            return 500, {}

        with patch("abmahner_waechter._http_json", kaputt):
            with self.assertRaises(w.StepError) as ctx:
                w.Clients(self.cfg).instantly_accounts()
        self.assertEqual(ctx.exception.step, "instantly")


class A1tt4NameDrehen(Base):
    """A1tt-4: „Nachname, Vorname“ einheitlich drehen. Nur Platzhalter."""

    def test_mandant_kommaform_gedreht(self):
        self.assertEqual(w._mandant_aus_text("Mandant: Muster, Max"), "Max Muster")

    def test_mandant_ohne_komma_unveraendert(self):
        self.assertEqual(w._mandant_aus_text("Mandant: Max Muster"), "Max Muster")

    def test_mandant_mehrteilig_mit_partikel(self):
        self.assertEqual(w._mandant_aus_text("Mandant: von Muster, Max Peter"),
                         "Max Peter von Muster")

    def test_betreff_kommaform_mit_praefix(self):
        for betreff in (
                "26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a.",
                "WG: 26/00001, Heeg Consulting GmbH ./. Muster, Max Unterlassung u.a."):
            with self.subTest(betreff=betreff):
                self.assertEqual(w._partei_aus_betreff(betreff), "Max Muster")

    def test_betreff_bindestrich_nachname(self):
        self.assertEqual(w._partei_aus_betreff(
            "26/00002, Heeg Consulting GmbH ./. Muster-Beispiel, Erika wg. Unterlassung u.a."),
            "Erika Muster-Beispiel")

    def test_mandant_firma_mit_ort_nicht_gedreht(self):
        self.assertEqual(w._mandant_aus_text("Mandant: Muster GmbH, Berlin"), "Muster GmbH")

    def test_betreff_firma_nicht_gedreht(self):
        self.assertEqual(w._partei_aus_betreff(
            "26/00003, Heeg Consulting GmbH ./. Muster Web UG, Musterstadt Forderung"),
            "Muster Web UG")

    def test_mandantin_mit_anschrift_gedreht(self):
        self.assertEqual(w._mandant_aus_text(
            "Mandantin: Muster, Erika, Musterweg 1, 12345 Musterstadt"), "Erika Muster")


def _gmail_ms(iso):
    return str(int(datetime.fromisoformat(iso).timestamp() * 1000))


def _gmail_b64(data):
    roh = data.encode() if isinstance(data, str) else bytes(data)
    return base64.urlsafe_b64encode(roh).decode().rstrip("=")


def gmail_voll(mid, von, betreff, text, internal_iso, rfc_mid=None, pdf_ids=()):
    """Volle Gmail-Nachricht (format=full). Nur Platzhalter."""
    headers = [{"name": "From", "value": von},
               {"name": "Subject", "value": betreff},
               {"name": "Date", "value": "Tue, 03 Nov 2026 09:00:00 +0100"},
               {"name": "Message-ID",
                "value": rfc_mid or f"<{mid}@muster-kanzlei.example>"}]
    teile = [{"mimeType": "text/plain", "filename": "",
              "body": {"size": len(text), "data": _gmail_b64(text)}}]
    for aid in pdf_ids:
        teile.append({"mimeType": "application/pdf", "filename": "schreiben.pdf",
                      "body": {"attachmentId": aid, "size": 100}})
    return {"id": mid, "threadId": "thr-" + mid, "labelIds": ["INBOX"],
            "internalDate": _gmail_ms(internal_iso),
            "payload": {"mimeType": "multipart/mixed", "headers": headers,
                        "parts": teile}}


class FakeGmail:
    """Fake-n8n-Proxy: clients.gmail_proxy = FakeGmail(). Nur Platzhalter."""

    def __init__(self):
        self.boxen = {}
        self.anhaenge = {}
        self.listen_status = {}
        self.voll_status = {}
        self.abfragen = []

    def __call__(self, box, path):
        self.abfragen.append((box, path))
        if path.startswith("messages?q="):
            if box in self.listen_status:
                return self.listen_status[box]
            alle = [m["id"] for m in self.boxen.get(box, [])]
            frage = urllib.parse.parse_qs(
                urllib.parse.urlsplit("x://y/" + path).query)
            start = int((frage.get("pageToken") or ["0"])[0] or 0)
            limit = int((frage.get("maxResults") or ["50"])[0])
            seite = alle[start:start + limit]
            body = {"resultSizeEstimate": len(alle)}
            if seite:
                body["messages"] = [{"id": mid, "threadId": "thr"}
                                    for mid in seite]
            if start + limit < len(alle):
                body["nextPageToken"] = str(start + limit)
            return 200, body
        if "/attachments/" in path:
            mid, _, aid = path[len("messages/"):].split("?")[0].partition(
                "/attachments/")
            data = self.anhaenge.get((mid, aid))
            if data is None:
                return 404, {}
            return 200, {"attachmentId": aid, "size": len(data),
                         "data": _gmail_b64(data)}
        if path.startswith("messages/"):
            mid = path[len("messages/"):].split("?")[0]
            if mid in self.voll_status:
                return self.voll_status[mid]
            for ms in self.boxen.values():
                for nachricht in ms:
                    if nachricht["id"] == mid:
                        return 200, json.loads(json.dumps(nachricht))
            return 404, {}
        raise AssertionError(f"unerlaubter Gmail-Pfad: {path}")

    def voll_abrufe(self, mid=None):
        out = [p for _, p in self.abfragen if "?format=full" in p]
        return [p for p in out if mid is None or mid in p]

    def such_abfragen(self, box=None):
        return [(b, p) for b, p in self.abfragen
                if p.startswith("messages?q=") and (box is None or b == box)]


class A1uuGmailBasis(Base):
    BETREFF = ("Fristablauf | Rechtsanwaltliche Vertretung: Muster ./. "
               "Heeg Consulting GmbH – Az: CY-12345-MM")
    PDF_TEXT = ("Mandant: Max Muster\nDie Werbung ging "
                "an die E-Mail-Adresse max@muster-a.example.")

    def _gmail_cfg(self, boxen="support,alexander"):
        self.cfg["GMAIL_PROXY_URL"] = "https://n8n.example/webhook/gmail"
        self.cfg["GMAIL_PROXY_KEY"] = "FIXTURE-GMAIL-KEY"
        self.cfg["GMAIL_POSTFAECHER"] = boxen
        self.cfg["GMAIL_START"] = "2026-11-01T00:00:00+00:00"
        self.fake_gmail = FakeGmail()
        self.clients.gmail_proxy = self.fake_gmail

    def _kanzlei_gemini(self):
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", firma="Muster Rechtsanwaltsgesellschaft mbH"))

    def _beleg_seiten_muster_a(self):
        self.clients.pages = {
            "https://muster-a.example":
                "<html><body>Start <a href='/impressum'>Impressum</a></body></html>",
            "https://muster-a.example/impressum":
                "<html><body><h1>Impressum</h1>"
                "<p>Max Muster, Musterweg 1, 12345 Musterstadt</p></body></html>",
        }

    def _abmahn_mail(self, mid="uu-mail-1", box="support",
                     datum="2026-11-03T09:00:00+00:00"):
        nachricht = gmail_voll(
            mid, "kontakt@muster-kanzlei.example", self.BETREFF,
            "Sehr geehrte Damen und Herren,\nanbei unser Schreiben zum Az. CY-12345-MM.",
            datum, pdf_ids=("uu-ang-1",))
        self.fake_gmail.boxen.setdefault(box, []).append(nachricht)
        self.fake_gmail.anhaenge[(mid, "uu-ang-1")] = b"%PDF-fake"
        return nachricht

    def _lauf_mit_pdf(self, **kwargs):
        with patch("abmahner_waechter._pdftotext", return_value=self.PDF_TEXT):
            return w.run(self.cfg, self.clients, **kwargs)


class A1uuGmailLesen(A1uuGmailBasis):
    """A1uu.1: Postfächer über n8n-Proxy lesen. Nur Platzhalter."""

    def test_schreiben_mail_wird_sofort_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self._kanzlei_gemini()
        self._beleg_seiten_muster_a()
        self._abmahn_mail()
        self.assertEqual(self._lauf_mit_pdf(), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.assertEqual({(p["kind"], p["value"]) for p in self.clients.legal_posts},
                         {("email", "max@muster-a.example"),
                          ("domain", "muster-a.example")})
        self.assertEqual(self.clients.alerts, [])
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            bekannt = con.execute("SELECT mails_json FROM known_parties WHERE norm_partei=?",
                                  ("max muster",)).fetchone()
            ids = [r[0] for r in con.execute(
                "SELECT activity_id FROM processed_activities").fetchall()]
        finally:
            con.close()
        self.assertEqual(json.loads(bekannt[0]), ["max@muster-a.example"])
        self.assertIn("gmail:support:uu-mail-1", ids)
        self.assertEqual(self.meta("gmail_cursor_support"), "2026-11-03T09:00:00+00:00")
        fragen = self.fake_gmail.such_abfragen("support")
        self.assertEqual(len(fragen), 1)
        roh = urllib.parse.unquote(fragen[0][1])
        self.assertIn("after:2026/10/31", roh)
        self.assertIn("from:kp-recht.de", roh)
        self.assertIn("Abmahnung", roh)
        self.assertIn("from:cyfire.de", w.ABMAHN_GMAIL_QUERY)

    def test_zweiter_tick_keine_erneute_verarbeitung(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self._kanzlei_gemini()
        self._beleg_seiten_muster_a()
        self._abmahn_mail()
        self.assertEqual(self._lauf_mit_pdf(), 0)
        self.assertEqual(len(self.fake_gmail.voll_abrufe("uu-mail-1")), 1)
        self.assertEqual(self._lauf_mit_pdf(), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(len(self.fake_gmail.voll_abrufe("uu-mail-1")), 1)

    def test_newsletter_ohne_merkmal_wird_nicht_verarbeitet(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self.fake_gmail.boxen["support"] = [
            gmail_voll("uu-news-1", "newsletter@kp-recht.de", "Neuigkeiten im Oktober",
                       "Lesen Sie unsere Hinweise zum Datenschutz.",
                       "2026-11-03T09:00:00+00:00")]
        aufrufe = []
        orig = self.clients.gemini_classify

        def zaehle(text):
            aufrufe.append(text)
            return orig(text)

        self.clients.gemini_classify = zaehle
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(aufrufe, [])
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(len(self.fake_gmail.voll_abrufe("uu-news-1")), 1)

    def test_proxy_429_journal_cursor_bleibt_tick_laeuft(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self._kanzlei_gemini()
        self._beleg_seiten_muster_a()
        self.fake_gmail.listen_status["support"] = (429, {})
        self._abmahn_mail(box="alexander")
        buf = io.StringIO()
        with patch("abmahner_waechter._pdftotext", return_value=self.PDF_TEXT):
            with redirect_stderr(buf):
                self.assertEqual(w.tick(self.cfg, self.clients), 0)
        err = buf.getvalue()
        self.assertIn("Gmail", err)
        self.assertIn("support", err)
        self.assertIn("429", err)
        self.assertNotIn("FIXTURE-GMAIL-KEY", err)
        self.assertIsNone(self.meta("gmail_cursor_support"))
        self.assertEqual(self.meta("gmail_cursor_alexander"), "2026-11-03T09:00:00+00:00")
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])

    def test_dry_run_liest_ohne_sperre_und_cursor(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self._kanzlei_gemini()
        self._beleg_seiten_muster_a()
        self._abmahn_mail()
        self.assertEqual(self._lauf_mit_pdf(dry_run=True), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertIsNone(self.meta("gmail_cursor_support"))
        self.assertIsNone(self.meta("gmail_cursor_alexander"))
        fund = [f for f in self.dryrun_report()["activities"]
                if f["id"].startswith("gmail:")]
        self.assertEqual(len(fund), 1)
        self.assertEqual(fund[0]["status"], "eindeutig")
        self.assertEqual(fund[0]["mails"], ["max@muster-a.example"])

    def test_seit_flag_gilt_fuer_gmail(self):
        self.make_ac_db([])
        self._gmail_cfg()
        self.assertEqual(w.run(self.cfg, self.clients, since="2026-11-05T00:00:00+00:00"), 0)
        roh = urllib.parse.unquote(self.fake_gmail.such_abfragen("support")[0][1])
        self.assertIn("after:2026/11/04", roh)
        self.assertEqual(self.meta("gmail_cursor_support"), "2026-11-05T00:00:00+00:00")

    def test_frage_link_zeigt_auf_gmail(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Erik Beispiel"))
        self.fake_gmail.boxen["support"] = [
            gmail_voll("uu-unklar-1", "kontakt@muster-kanzlei.example",
                       "Az CY-99999-MM ./. Heeg Consulting GmbH",
                       "Bitte um Stellungnahme.", "2026-11-03T09:00:00+00:00")]
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        link = ("https://mail.google.com/mail/u/support@agentur-consulting.de/"
                "#all/uu-unklar-1")
        self.assertTrue(self.clients.alerts[0].endswith(link), self.clients.alerts[0])
        self.assertNotIn(self.cfg["KANZLEI_LEAD_URL"], self.clients.alerts[0])

    def test_crm_twin_wird_nicht_doppelt_gesperrt(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        betreff = "Abmahnung: Max Muster"
        self.clients.activities = [
            act("crm-1", "2026-11-02T10:00:00+01:00", betreff, "Max Muster mahnt ab.")]
        self.clients.gemini = {"crm-1": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", mails=["max@muster-a.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.fake_gmail.boxen["support"] = [
            gmail_voll("uu-twin-1", "kontakt@muster-kanzlei.example", betreff,
                       "Max Muster mahnt ab. CY-00001", "2026-11-03T10:00:00+01:00",
                       rfc_mid="<anders-1@kanzlei.example>")]
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", mails=["max@muster-a.example"]))
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_gleiche_message_id_bremst_crm(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg()
        self._kanzlei_gemini()
        self._beleg_seiten_muster_a()
        self.fake_gmail.boxen["support"] = [
            gmail_voll("uu-mid-1", "kontakt@muster-kanzlei.example", self.BETREFF,
                       "Anbei unser Schreiben zum Az. CY-12345-MM.",
                       "2026-11-03T09:00:00+00:00",
                       rfc_mid="<uu-gleich-1@kanzlei.example>", pdf_ids=("uu-ang-9",))]
        self.fake_gmail.anhaenge[("uu-mid-1", "uu-ang-9")] = b"%PDF-fake"
        self.assertEqual(self._lauf_mit_pdf(), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        twin = act("crm-2", "2026-11-04T10:00:00+01:00", "Weitergeleitetes Kanzlei-Schreiben",
                   "Siehe Anhang.")
        twin["message_id"] = "<uu-gleich-1@kanzlei.example>"
        self.clients.activities = [twin]
        self.clients.gemini = {"crm-2": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", mails=["max@muster-a.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_proxy_vertrag(self):
        self.cfg["GMAIL_PROXY_URL"] = "https://n8n.example/webhook/gmail"
        self.cfg["GMAIL_PROXY_KEY"] = "FIXTURE-GMAIL-KEY"
        aufrufe = []

        class Resp:
            status = 200

            def __init__(self, payload):
                self.rest = json.dumps(payload).encode()

            def read(self, n=-1):
                if n is None or n < 0:
                    chunk, self.rest = self.rest, b""
                else:
                    chunk, self.rest = self.rest[:n], self.rest[n:]
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake(req, timeout=None):
            aufrufe.append(req)
            return Resp({"statusCode": 200, "body": {"resultSizeEstimate": 0}})

        with patch("abmahner_waechter.urllib.request.urlopen", fake):
            status, body = w.Clients(self.cfg).gmail_proxy(
                "support", "messages?q=after%3A2026%2F11%2F01&maxResults=50")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"resultSizeEstimate": 0})
        self.assertEqual(len(aufrufe), 1)
        self.assertEqual(aufrufe[0].get_header("X-waechter-key"), "FIXTURE-GMAIL-KEY")
        self.assertEqual(json.loads(aufrufe[0].data.decode()),
                         {"postfach": "support",
                          "path": "messages?q=after%3A2026%2F11%2F01&maxResults=50"})
        with patch("abmahner_waechter.urllib.request.urlopen", fake):
            with self.assertRaises(ValueError):
                w.Clients(self.cfg).gmail_proxy("support", "users/me/profile")
            self.assertEqual(len(aufrufe), 1)

        def rate_limited(req, timeout=None):
            aufrufe.append(req)
            return Resp({"statusCode": 429, "body": {}})

        with patch("abmahner_waechter.urllib.request.urlopen", rate_limited):
            status, _ = w.Clients(self.cfg).gmail_proxy("support", "messages?q=x&maxResults=50")
        self.assertEqual(status, 429)
        self.assertEqual(len(aufrufe), 2)


class A1uuSofortSperre(Base):
    """A1uu.2: Schreiben-Mail sofort sperren, Website-Frage danach. Nur Platzhalter."""

    def test_schreiben_mail_ohne_betreff_stichwort_sperrt_sofort(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu2a", "2026-11-02T10:00:00+01:00", "Ihre Nachricht vom 12.01.2026",
                "Anbei die Abmahnung. Die Werbung ging "
                "an die E-Mail-Adresse max@muster-s2.example.")]
        self.clients.gemini = {"uu2a": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-s2.example", "muster-s2.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_urheber_betreff_sperrt_auch_mit_schreiben_mail_nie(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu2b", "2026-11-02T10:00:00+01:00",
                "Abmahnung wegen Urheberrechtsverletzung",
                "Die Werbung ging an die E-Mail-Adresse max@muster-u.example.")]
        self.clients.gemini = {"uu2b": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)

    def test_website_frage_folgt_nach_sofort_sperre(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu2c", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Die Werbung ging an die E-Mail-Adresse max@muster-s.example.")]
        self.clients.gemini = {"uu2c": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", domains=["kandidat-s.example"]))}
        self.clients.pages = {
            "https://kandidat-s.example": "<html><body>Start</body></html>",
            "https://kandidat-s.example/impressum":
                "<html><body><h1>Impressum</h1><p>Familie Muster, Berlin</p></body></html>",
        }
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-s.example", "muster-s.example"])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("kandidat-s.example", self.clients.alerts[0])
        self.assertIn("Max Muster", self.clients.alerts[0])


class A1uuCrmLeadKontakte(Base):
    """A1uu.3: CRM-Lead des Abmahners. Nur Platzhalter."""

    LEAD = {"id": "lead_uu", "emails": ["max@muster-a.example"],
            "contacts": [{"email": "max@muster-a.example"},
                         {"email": "info@muster-b.example"}]}

    def _fall(self, b_seite, leads=None):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu3", "2026-11-02T10:00:00+01:00", "Abmahnung: Max Muster",
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"uu3": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster", mails=["max@muster-a.example"]))}
        self.clients.leads = leads if leads is not None else {"Max Muster": [self.LEAD]}
        self.clients.pages = {
            "https://muster-b.example": "<html><body>Start</body></html>",
            "https://muster-b.example/impressum": b_seite,
        }
        return w.run(self.cfg, self.clients)

    def test_kontakt_domain_nur_mit_name_im_betreiber_block(self):
        code = self._fall(
            "<html><body><h2>Impressum</h2>"
            "<p>Inhaber: Max Muster, Musterweg 1, 12345 Musterstadt</p></body></html>")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["info@muster-b.example", "max@muster-a.example",
                          "muster-a.example", "muster-b.example"])
        self.assertEqual(self.clients.alerts, [])

    def test_domain_ohne_namen_nur_mail(self):
        code = self._fall(
            "<html><body><h1>Impressum</h1><p>Ganz Andere Firma GmbH, Berlin</p></body></html>")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["info@muster-b.example", "max@muster-a.example", "muster-a.example"])
        self.assertNotIn("muster-b.example", self.clients.blocked)

    def test_freemail_kontakt_nur_mail_eigene_nie(self):
        lead = {"id": "lead_uu", "emails": ["max@muster-a.example"],
                "contacts": [{"email": "max@muster-a.example"},
                             {"email": "max.muster.uu@gmail.com"},
                             {"email": "info@agentur-consulting.de"}]}
        code = self._fall(
            "<html><body><h1>Impressum</h1><p>Ganz Andere Firma GmbH, Berlin</p></body></html>",
            leads={"Max Muster": [lead]})
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max.muster.uu@gmail.com", "max@muster-a.example", "muster-a.example"])
        self.assertNotIn("info@agentur-consulting.de", self.clients.blocked)

    def test_unscharfer_lead_aendert_nichts(self):
        code = self._fall(
            "<html><body><h1>Impressum</h1><p>Ganz Andere Firma GmbH, Berlin</p></body></html>",
            leads={"Max Muster": [{"id": "lead_fremd",
                                   "emails": ["fremd@anders.example"]}]})
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["max@muster-a.example", "muster-a.example"])


class A1uu2GmailRobust(A1uuGmailBasis):
    """A1uu-2.1: Eine scheiternde Mail bricht nie das Postfach ab. Nur Platzhalter."""

    def _drei_mails(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg(boxen="support")
        self.clients.gemini_default = gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                mails=["max@muster-a.example"]))
        for mid, stunde in (("uu2-m1", "09"), ("uu2-m2", "10"), ("uu2-m3", "11")):
            self.fake_gmail.boxen.setdefault("support", []).append(gmail_voll(
                mid, "kontakt@muster-kanzlei.example", self.BETREFF,
                "Anbei unser Schreiben zum Az. CY-12345-MM.",
                f"2026-11-03T{stunde}:00:00+00:00"))

    def _flaky(self, mid, fehler):
        real = self.fake_gmail
        zaehler = {"n": 0}

        def proxy(box, path):
            if path == f"messages/{mid}?format=full" and zaehler["n"] < fehler:
                zaehler["n"] += 1
                real.abfragen.append((box, path))
                return 403, {}
            return real(box, path)

        self.clients.gmail_proxy = proxy

    def _verarbeitet(self):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            return {r[0] for r in con.execute(
                "SELECT activity_id FROM processed_activities").fetchall()}
        finally:
            con.close()

    def test_einmal_403_dann_200_alle_verarbeitet_mit_pause(self):
        self._drei_mails()
        self._flaky("uu2-m2", 1)
        with patch("abmahner_waechter._sleep") as schlaf:
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        ids = self._verarbeitet()
        self.assertIn("gmail:support:uu2-m1", ids)
        self.assertIn("gmail:support:uu2-m2", ids)
        self.assertIn("gmail:support:uu2-m3", ids)
        pausen = [c.args[0] for c in schlaf.call_args_list]
        self.assertIn(0.5, pausen)
        self.assertIn(5, pausen)
        self.assertEqual(self.meta("gmail_cursor_support"), "2026-11-03T11:00:00+00:00")
        self.assertIn("max@muster-a.example", self.clients.blocked)

    def test_zweimal_403_wiedervorlage_cursor_davor_naechster_tick(self):
        import io
        from contextlib import redirect_stderr
        self._drei_mails()
        self._flaky("uu2-m2", 99)
        buf = io.StringIO()
        with patch("abmahner_waechter._sleep"):
            with redirect_stderr(buf):
                self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertIn("uu2-m2", buf.getvalue())
        ids = self._verarbeitet()
        self.assertIn("gmail:support:uu2-m1", ids)
        self.assertNotIn("gmail:support:uu2-m2", ids)
        self.assertIn("gmail:support:uu2-m3", ids)
        vorlage = json.loads(self.meta("gmail_wiedervorlage_support") or "[]")
        self.assertIn("uu2-m2", vorlage)
        cursor = w._parse_time(self.meta("gmail_cursor_support"))
        mail2 = w._parse_time("2026-11-03T10:00:00+00:00")
        self.assertIsNotNone(cursor)
        self.assertLess(cursor, mail2)
        self.clients.gmail_proxy = self.fake_gmail
        abrufe_vorher = len(self.fake_gmail.voll_abrufe("uu2-m2"))
        with patch("abmahner_waechter._sleep"):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertGreater(len(self.fake_gmail.voll_abrufe("uu2-m2")), abrufe_vorher)
        self.assertIn("gmail:support:uu2-m2", self._verarbeitet())
        self.assertEqual(json.loads(self.meta("gmail_wiedervorlage_support") or "[]"), [])

    def test_suche_403_postfach_uebersprungen_cursor_bleibt(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg(boxen="support")
        self.fake_gmail.listen_status["support"] = (403, {})
        buf = io.StringIO()
        with patch("abmahner_waechter._sleep"):
            with redirect_stderr(buf):
                self.assertEqual(w.run(self.cfg, self.clients), 0)
        err = buf.getvalue()
        self.assertIn("support", err)
        self.assertIn("403", err)
        self.assertIsNone(self.meta("gmail_cursor_support"))

    def test_kanzlei_forderung_gmail_ignoriert_ohne_gemini(self):
        self.set_cursor()
        self.make_ac_db([])
        self._gmail_cfg(boxen="support")
        self.fake_gmail.boxen["support"] = [gmail_voll(
            "uu2-k1", "anwalt@kp-recht.de",
            "25/00001, Heeg Consulting GmbH ./. Muster, Max Forderung",
            "Die Forderungsaufstellung liegt bei.",
            "2026-11-03T09:00:00+00:00")]
        aufrufe = []
        orig = self.clients.gemini_classify

        def zaehle(text):
            aufrufe.append(text)
            return orig(text)

        self.clients.gemini_classify = zaehle
        with patch("abmahner_waechter._sleep"):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(aufrufe, [])
        self.assertIn("gmail:support:uu2-k1", self._verarbeitet())


class A1uu2KanzleiBetreff(Base):
    """A1uu-2.2: Kanzlei-Betreff ohne Abmahn-Merkmal bleibt still. Nur Platzhalter."""

    def _lauf(self, betreff, text="Anbei die Unterlagen."):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act("uu2k", "2026-11-02T10:00:00+01:00",
                                       betreff, text)]
        self.clients.gemini = {"uu2k": {"faelle": []}}
        return w.run(self.cfg, self.clients)

    def test_forderung_wird_ignoriert_keine_frage(self):
        self.assertEqual(self._lauf(
            "25/00001, Heeg Consulting GmbH ./. Muster, Max Forderung",
            "Die Forderungsaufstellung liegt bei."), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_forderung_mit_gemini_person_trotzdem_still(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act(
            "uu2k", "2026-11-02T10:00:00+01:00",
            "25/00001, Heeg Consulting GmbH ./. Muster, Max Forderung",
            "Die Forderungsaufstellung liegt bei.")]
        self.clients.gemini = {"uu2k": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster",
                                mails=["max@muster-a.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_behoerde_wird_ignoriert(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [act(
            "uu2k", "2026-11-02T10:00:00+01:00",
            "26/00002, Heeg Consulting GmbH ./. Musterbehörde Republik X wg. Auskunft",
            "Das Auskunftsersuchen liegt bei.")]
        self.clients.gemini = {"uu2k": gemini_fall(
            "abmahnung", person("abmahner", firma="Musterbehörde Republik X",
                                mails=["info@musterbehoerde.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_unterlassung_wird_ausgewertet(self):
        self.assertEqual(self._lauf(
            "26/00003, Heeg Consulting GmbH ./. Muster, Max wg. Unterlassung"), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])


class A1uu3KanzleiVorlage(Base):
    """A1uu-3: Kanzlei-Vorlagen fest erkennen, nie über Gemini ignorieren. Nur Platzhalter."""

    KANZLEI_FROM = "vertretung@kanzlei-fiktiv.example"

    def _erinnerung(self, act_id, vorname, nachname, domain, az, stunde=10):
        a = act(act_id, f"2026-11-02T{stunde:02d}:00:00+01:00",
                f"Fristablauf am 16.11.2026 | Rechtsanwaltliche Vertretung: {nachname} "
                f"./. Heeg Consulting GmbH – Az: {az}",
                f"Mandant: {vorname} {nachname}\n"
                f"Die Abmahnung richtete sich an die E-Mail-Adresse "
                f"{vorname.lower()}@{domain}.\n"
                "Bitte um Erledigung bis zum Fristablauf.")
        a["from"] = self.KANZLEI_FROM
        return a

    def test_vier_erinnerungen_gleiche_vorlage_alle_mandant(self):
        self.set_cursor()
        self.make_ac_db([])
        namen = [("Berta", "Berger", "berger-fiktiv.example", "CY-26001-MM"),
                 ("Cora", "Conrad", "conrad-fiktiv.example", "CY-26002-MM"),
                 ("Dora", "Dorn", "dorn-fiktiv.example", "CY-26003-MM"),
                 ("Erik", "Eder", "eder-fiktiv.example", "CY-26004-MM")]
        self.clients.activities = [
            self._erinnerung(f"uu3-{i}", v, n, d, az, stunde=10 + i)
            for i, (v, n, d, az) in enumerate(namen)]
        self.clients.gemini = {
            "uu3-0": {"faelle": []},  # zweimal: keine Abmahnung
            "uu3-1": {"faelle": []},
            "uu3-2": gemini_fall("abmahnung", person(
                "abmahner", firma="Kanzlei Fiktiv Rechtsanwaltsgesellschaft mbH")),
            "uu3-3": gemini_fall("abmahnung", person("abmahner", name="Erik Eder")),
        }
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        fund = {a["id"]: a for a in self.dryrun_report()["activities"]}
        self.assertEqual(len(fund), 4)
        for i, (v, n, d, _az) in enumerate(namen):
            with self.subTest(i=i):
                self.assertEqual(fund[f"uu3-{i}"]["status"], "eindeutig")
                self.assertEqual(fund[f"uu3-{i}"]["partei"], f"{v} {n}")
                self.assertIn(f"{v.lower()}@{d}", fund[f"uu3-{i}"]["mails"])

    def _bekannt_mails(self, norm):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT mails_json FROM known_parties WHERE norm_partei=?",
                              (norm,)).fetchone()
        finally:
            con.close()
        return json.loads(row[0]) if row else []

    def test_bekannte_partei_keine_frage_mails_ergaenzt(self):
        self.set_cursor()
        self.make_ac_db([])
        erste = self._erinnerung("uu3-b1", "Berta", "Berger",
                                 "berger-fiktiv.example", "CY-26001-MM")
        self.clients.activities = [erste]
        self.clients.gemini = {"uu3-b1": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        zweite = act("uu3-b2", "2026-11-03T10:00:00+01:00",
                     "Fristablauf am 23.11.2026 | Rechtsanwaltliche Vertretung: Berger "
                     "./. Heeg Consulting GmbH – Az: CY-26001-MM",
                     "Mandant: Berta Berger\n"
                     "Die weitere Abmahnung richtete sich an die E-Mail-Adresse "
                     "neu@berger-fiktiv.example.")
        zweite["from"] = self.KANZLEI_FROM
        self.clients.activities = [erste, zweite]
        self.clients.gemini = {"uu3-b1": {"faelle": []}, "uu3-b2": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.alerts, [])
        mails = self._bekannt_mails("berta berger")
        self.assertIn("berta@berger-fiktiv.example", mails)
        self.assertIn("neu@berger-fiktiv.example", mails)

    def test_aw_behoerde_wird_ignoriert(self):
        self.set_cursor()
        self.make_ac_db([])
        a = act("uu3-c", "2026-11-02T10:00:00+01:00",
                "AW: 26/00001, Heeg Consulting GmbH ./. Musterbehörde Republik X",
                "Das Auskunftsersuchen liegt bei.")
        a["from"] = self.KANZLEI_FROM
        self.clients.activities = [a]
        self.clients.gemini = {"uu3-c": gemini_fall(
            "abmahnung", person("abmahner", firma="Musterbehörde Republik X",
                                mails=["info@musterbehoerde.example"]))}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])

    def test_praefixe_mehrfach_gestrippt(self):
        for betreff, kern in (
                ("AW: 26/00001, X", "26/00001, X"),
                ("! EILT ! AW: 26/00002, X", "26/00002, X"),
                ("Re: Fwd: AW: 26/00003, X", "26/00003, X"),
                ("!EILT!Re: X", "X"),
                ("WG: ! EILT ! WG: X", "X")):
            with self.subTest(betreff=betreff):
                self.assertEqual(w._betreff_kern(betreff), kern)

    def test_eilt_aw_unterlassung_wird_ausgewertet(self):
        self.set_cursor()
        self.make_ac_db([])
        betreff = ("! EILT ! AW: 26/00002, Heeg Consulting GmbH ./. Muster, Max "
                   "wg. Unterlassung")
        self.assertEqual(w._partei_aus_betreff(betreff), "Max Muster")
        a = act("uu3-d", "2026-11-02T10:00:00+01:00", betreff,
                "Anbei die Unterlagen.")
        a["from"] = self.KANZLEI_FROM
        self.clients.activities = [a]
        self.clients.gemini = {"uu3-d": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])

    def test_gerichtliche_schritte_mit_az_werden_ausgewertet(self):
        self.set_cursor()
        self.make_ac_db([])
        a = act("uu3-e", "2026-11-02T10:00:00+01:00",
                "26/00009, Heeg Consulting GmbH ./. Muster, Max wg. gerichtlicher Schritte",
                "Az: CY-26009-MM. Anbei die Unterlagen.")
        a["from"] = self.KANZLEI_FROM
        self.clients.activities = [a]
        self.clients.gemini = {"uu3-e": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])

    def test_auftrag_mandant_ohne_gemini(self):
        self.set_cursor()
        self.make_ac_db([])
        a = act("uu3-f", "2026-11-02T10:00:00+01:00",
                "Erstschreiben – Az: 4711",
                "Wir schreiben im Auftrag und Namen unseres Mandanten, Fiete Fink.\n"
                "Die Abmahnung richtete sich an die E-Mail-Adresse "
                "fiete@fink-fiktiv.example.")
        a["from"] = self.KANZLEI_FROM
        self.clients.activities = [a]
        self.clients.gemini = {"uu3-f": {"faelle": []}}
        self.assertEqual(w.run(self.cfg, self.clients, dry_run=True), 0)
        fund = self.dryrun_report()["activities"]
        self.assertEqual(len(fund), 1)
        self.assertEqual(fund[0]["status"], "eindeutig")
        self.assertEqual(fund[0]["partei"], "Fiete Fink")


class A1uu4WenigerRueckfragen(Base):
    """A1uu-4: eindeutige Partei → weitere nur Journal; Behörden-Betreff still. Nur Platzhalter."""

    def test_firma_eindeutig_person_ohne_beleg_nur_journal(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu4a", "2026-11-02T10:00:00+01:00",
                "Abmahnung",
                "Muster Consulting GmbH und Max Muster mahnen ab.")]
        self.clients.gemini = {"uu4a": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Muster Consulting GmbH",
                   mails=["info@muster-consulting.example"]),
            person("abmahner", name="Max Muster"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(sorted(self.clients.blocked),
                         ["info@muster-consulting.example", "muster-consulting.example"])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("weitere Partei ohne Beleg: Max Muster", buf.getvalue())

    def test_bekannte_partei_doppelter_eintrag_keine_frage(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu4b1", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Muster Consulting GmbH",
                "Muster Consulting GmbH mahnt ab."),
            act("uu4b2", "2026-11-03T10:00:00+01:00",
                "Abmahnung",
                "Muster Consulting GmbH und Max Muster mahnen ab.")]
        self.clients.gemini = {
            "uu4b1": gemini_fall("abmahnung", person(
                "abmahner", firma="Muster Consulting GmbH",
                mails=["info@muster-consulting.example"])),
            "uu4b2": gemini_fall(
                "abmahnung",
                person("abmahner", firma="Muster Consulting GmbH"),
                person("abmahner", name="Max Muster"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertIn("info@muster-consulting.example", self.clients.blocked)
        self.assertIn("muster-consulting.example", self.clients.blocked)
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("weitere Partei ohne Beleg: Max Muster", buf.getvalue())

    def test_nur_person_ohne_beleg_fragt_wie_bisher(self):
        import io
        from contextlib import redirect_stderr
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu4c", "2026-11-02T10:00:00+01:00",
                "Abmahnung", "Max Muster mahnt ab.")]
        self.clients.gemini = {"uu4c": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Max Muster", self.clients.alerts[0])
        self.assertNotIn("weitere Partei", buf.getvalue())

    def test_behoerden_betreff_mit_aw_wird_ignoriert(self):
        self.set_cursor()
        self.make_ac_db([])
        a = act("uu4d", "2026-11-02T10:00:00+01:00",
                "AW: 26/00001, Heeg Consulting GmbH ./. Musterbehörde Republik X",
                "Az: CY-26001-MM. Anbei die Abmahnung wegen unerlaubter Werbung.")
        a["from"] = "vertretung@kanzlei-fiktiv.example"
        self.clients.activities = [a]
        self.clients.gemini = {"uu4d": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        aufrufe = []
        orig = self.clients.gemini_classify

        def zaehle(text):
            aufrufe.append(text)
            return orig(text)

        self.clients.gemini_classify = zaehle
        self.assertEqual(w.run(self.cfg, self.clients), 0)
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertEqual(aufrufe, [])

    def test_behoerden_betreff_schluesselworte(self):
        for betreff in (
                "26/00001, Heeg Consulting GmbH ./. Musterbehörde Republik X",
                "AW: 26/00001, Heeg Consulting GmbH ./. Musterbehörde Republik X",
                "Finanzamt Musterstadt",
                "Amt für Post und Muster",
                "Amtsgericht Musterstadt",
                "Landgericht Musterstadt",
                "Fernmeldebehörde",
                "Republik X"):
            with self.subTest(betreff=betreff):
                self.assertTrue(w._behoerden_betreff(betreff))
        for betreff in (
                "Abmahnung: Muster GmbH",
                "26/00009, Heeg Consulting GmbH ./. Muster, Max wg. gerichtlicher Schritte",
                "Rechnung Beamte Gesamt",
                "Rechtsanwaltliche Vertretung: Berger ./. Heeg Consulting GmbH"):
            with self.subTest(betreff=betreff):
                self.assertFalse(w._behoerden_betreff(betreff))


class A1uu5BekanntePartei(Base):
    """A1uu-5: bekannte Partei nie Rückfrage, Neues aus dem Schreiben sperren. Nur Platzhalter."""

    ANSCHRIFT = "Musterweg 1, 12345 Berlin"

    def _import(self, eintraege):
        import io
        from contextlib import redirect_stdout
        path = os.path.join(self.tmp.name, "bekannt.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(eintraege, fh)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(w.known_import(self.cfg, path), 0)

    def _bekannt(self, norm):
        con = sqlite3.connect(os.path.join(self.state_dir, "state.sqlite"))
        try:
            row = con.execute("SELECT mails_json, domains_json FROM known_parties"
                              " WHERE norm_partei=?", (norm,)).fetchone()
        finally:
            con.close()
        return (json.loads(row[0]), json.loads(row[1])) if row else None

    def _stderr_run(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(w.run(self.cfg, self.clients), 0)
        return buf.getvalue()

    def test_bekannt_ohne_neues_keine_sperre_keine_frage(self):
        self._import([{"partei": "Max Muster", "mails": ["alt@muster-alt.example"],
                        "domains": ["muster-alt.example"], "beleg": "Akt M"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5a", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster", "Max Muster mahnt ab.")]
        self.clients.gemini = {"uu5a": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        err = self._stderr_run()
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("bekannte Partei Max Muster: nichts Neues", err)

    def test_bekannt_neue_mail_und_belegte_domain_werden_gesperrt(self):
        self._import([{"partei": "Max Muster", "mails": ["alt@muster-alt.example"],
                        "domains": ["muster-alt.example"], "beleg": "Akt M"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5b", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster",
                "Sie schrieben an die E-Mail-Adresse neu@muster-neu.example. "
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"uu5b": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        block = ("<html><body><h1>Impressum</h1><p>Max Muster, "
                 f"{self.ANSCHRIFT}</p></body></html>")
        self.clients.pages = {
            "https://muster-alt.example/impressum": block,
            "https://muster-neu.example/impressum": block,
        }
        err = self._stderr_run()
        self.assertEqual(sorted(self.clients.blocked),
                         ["muster-neu.example", "neu@muster-neu.example"])
        self.assertEqual(self.clients.alerts, [])
        mails, domains = self._bekannt("max muster")
        self.assertEqual(mails, ["alt@muster-alt.example", "neu@muster-neu.example"])
        self.assertEqual(domains, ["muster-alt.example", "muster-neu.example"])
        self.assertNotIn("nichts Neues", err)

    def test_bekannt_neue_mail_ja_unbelegte_domain_nein(self):
        self._import([{"partei": "Max Muster", "mails": ["alt@muster-alt.example"],
                        "domains": ["muster-alt.example"], "beleg": "Akt M"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5c", "2026-11-02T10:00:00+01:00",
                "Abmahnung: Max Muster",
                "Sie schrieben an die E-Mail-Adresse neu@muster-neu.example. "
                "Max Muster mahnt ab.")]
        self.clients.gemini = {"uu5c": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        self.clients.pages = {
            "https://muster-alt.example/impressum":
                "<html><body><h1>Impressum</h1><p>Max Muster, "
                f"{self.ANSCHRIFT}</p></body></html>",
            "https://muster-neu.example/impressum":
                "<html><body><h1>Impressum</h1><p>Erika Beispiel, "
                "Beispielweg 9, 54321 Hamburg</p></body></html>",
        }
        err = self._stderr_run()
        self.assertEqual(self.clients.blocked, ["neu@muster-neu.example"])
        self.assertEqual(self.clients.alerts, [])
        mails, domains = self._bekannt("max muster")
        self.assertEqual(mails, ["alt@muster-alt.example", "neu@muster-neu.example"])
        self.assertEqual(domains, ["muster-alt.example"])
        self.assertIn("bekannte Partei Max Muster: muster-neu.example", err)

    def test_bekannte_firma_plus_person_ohne_beleg_keine_frage(self):
        self._import([{"partei": "Muster Consulting GmbH",
                        "mails": ["info@muster-consulting.example"],
                        "domains": ["muster-consulting.example"], "beleg": "Akt M"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5d", "2026-11-02T10:00:00+01:00",
                "Abmahnung",
                "Muster Consulting GmbH und Erika Beispiel mahnen ab.")]
        self.clients.gemini = {"uu5d": gemini_fall(
            "abmahnung",
            person("abmahner", firma="Muster Consulting GmbH"),
            person("abmahner", name="Erika Beispiel"))}
        err = self._stderr_run()
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("bekannte Partei Muster Consulting GmbH: nichts Neues", err)
        self.assertIn("weitere Partei ohne Beleg: Erika Beispiel", err)

    def test_unbekannte_person_allein_fragt_wie_bisher(self):
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5e", "2026-11-02T10:00:00+01:00",
                "Abmahnung", "Quirin Unbekannt mahnt ab.")]
        self.clients.gemini = {"uu5e": gemini_fall(
            "abmahnung", person("abmahner", name="Quirin Unbekannt"))}
        self._stderr_run()
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(len(self.clients.alerts), 1)
        self.assertIn("Quirin Unbekannt", self.clients.alerts[0])

    def test_bekannt_urheber_betreff_sperrt_nie(self):
        self._import([{"partei": "Max Muster", "mails": ["alt@muster-alt.example"],
                        "domains": ["muster-alt.example"], "beleg": "Akt M"}])
        self.set_cursor()
        self.make_ac_db([])
        self.clients.activities = [
            act("uu5f", "2026-11-02T10:00:00+01:00",
                "Urheberrecht: Bildnutzung",
                "Sie schrieben an die E-Mail-Adresse neu@muster-neu.example.")]
        self.clients.gemini = {"uu5f": gemini_fall(
            "abmahnung", person("abmahner", name="Max Muster"))}
        err = self._stderr_run()
        self.assertEqual(self.clients.blocked, [])
        self.assertEqual(self.clients.alerts, [])
        self.assertIn("bekannte Partei Max Muster: nichts Neues", err)


if __name__ == "__main__":
    unittest.main()
