#!/usr/bin/env python3
"""Abmahner-Wächter: neue Abmahner beim Kanzlei-Lead erkennen, sperren, Videos löschen.

Nur Standardbibliothek. Schlüsselwerte werden nie ausgegeben, geloggt oder
protokolliert. Aufruf: run [--dry-run] [--since ISO] | queue-export |
queue-report | verify | tick | totmann | sperren --datei <json> [--dry-run] |
known-import --datei <json> | air-login-fehlt.
Nahtstellen für Tests: run(), queue_export(), queue_report(), verify(),
tick(), totmann(), sperren(), known_import() mit injizierten Clients;
SQLite-Dateien echt.
"""
import base64
import contextlib
import csv
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

REQUIRED_RUN = ["CRM_API_BASE", "CRM_API_KEY", "KANZLEI_LEAD_ID", "KANZLEI_LEAD_URL", "GEMINI_API_KEY",
                "INSTANTLY_API_KEY", "PITCHLANE_API_KEY", "MUX_TOKEN_ID",
                "MUX_TOKEN_SECRET", "AC_VIDEO_DB", "AC_VIDEO_GIF_DIR",
                "AGENCY_PY_CMD", "LEADCORE_PSQL_CMD",
                "OWN_DOMAINS"]
DEFAULTS = {"GEMINI_MODEL": "gemini-3.8-flash",
            "AC_VIDEO_PUBLIC_BASE": "https://videos.agentur-consulting.de",
            "STATE_DIR": "/var/lib/abmahner-waechter",
            "OPS_ALERT_BIN": "/usr/local/sbin/ops-alert",
            "OPS_ALERT_HANDLUNG": "0"}
OWN_DOMAINS = ("agentur-consulting.de", "kunden-auf-knopfdruck.de")
OWN_PREFIXES = ("agenturconsulting-", "heeg")
OWN_IMPRESSUM_MARKEN = ("heeg consulting", "agentur consulting")
DOMAIN_OWNER_TTL = timedelta(days=7)
SENDER_STAND_TTL = timedelta(hours=24)
EXCLUDED_DOMAINS = {"cyfire.de", "palebridge.com", "clpr.eu", "anwalt-kg.de",
                    "gr-anwalt.de", "rashp.de", "kanzlei51.de", "rechtsanwalt.co.at",
                    "meinanwalt.nrw", "inkasso.media", "debtist.de", "mediafinanz.de",
                    "copecart.com", "qonto.com", "instagram.com", "google.com",
                    "kp-recht.de"}
EXCLUDED_RE = re.compile(r"(^|[.-])(ra|rae|rechtsanw\w*|anwalt\w*|anwaelte|anwaltskanzlei\w*|kanzlei\w*|inkasso\w*|justiz|gericht\w*|notar\w*)([.-]|$)")
RECHTSBERUF_RE = re.compile(r"(?<![a-z0-9])(rechtsanwaltskammer|rechtsanwaltsgesellschaft|rechtsanwaltin|rechtsanwalte|"
                            r"rechtsanwalt|anwaltskanzlei|kanzlei|notar|inkasso|"
                            r"zugelassen bei)(?![a-z0-9])")
RECHTSPORTALE = frozenset({"jurawelt.com", "anwalt.de", "juraforum.de", "frag-einen-anwalt.de",
                           "kanzleien.de", "rechtsanwalt.com", "haufe.de", "lto.de"})
BEHOERDEN_ENDUNGEN = frozenset({"gv.at", "gov", "bund.de", "admin.ch", "europa.eu",
                               "bundesnetzagentur.de", "bsi.bund.de"})
BEHOERDEN_LABELS = frozenset({"gov", "justiz"})
ERKENNUNG_SCHRITTE = {"crm", "gemini", "instantly_search"}
FREEMAIL = {"gmail.com", "googlemail.com", "gmx.de", "gmx.net", "gmx.at", "gmx.ch",
            "web.de", "t-online.de", "hotmail.de", "hotmail.com", "outlook.de",
            "outlook.com", "live.de", "live.com", "yahoo.de", "yahoo.com",
            "icloud.com", "me.com", "mac.com", "aol.de", "aol.com", "proton.me",
            "protonmail.com", "posteo.de", "mailbox.org", "freenet.de", "arcor.de",
            "bluewin.ch", "gmx.li", "chello.at", "email.de"}
PLATFORM_HOSTS = {"cal.meetergo.com"}
PLATFORM_RE = re.compile(r"wixsite|jimdo|weebly|blogspot|webnode|business\.site|godaddysites|wordpress\.com|typepad")
TITLE_TOKENS = {"dr", "prof", "herr", "frau", "dipl", "ing", "mba", "ll", "m",
                "llm", "mag", "med", "rer", "nat", "phil", "jur", "h", "c",
                "doc", "doktor", "professor", "diplom", "master", "bachelor",
                "bsc", "msc", "ma", "ba"}
WIR_MARKEN = ("heeg", "agentur consulting", "alexander heeg",
              "melina schneider", "alla ghazaryan")
LEGAL_TOKENS = {"gmbh", "ug", "ek", "e", "k", "gbr", "ohg", "kg", "ag",
                "haftungsbeschränkt", "haftungsbeschraenkt"}
FIRMENWORTE = frozenset({"consulting", "marketing", "media", "digital", "agentur", "agency",
                         "design", "webdesign", "services", "service", "solutions", "software",
                         "studio", "studios", "recruiting", "personal", "management",
                         "production", "produktion", "verlag", "group", "gruppe", "systems",
                         "it", "gmbh", "ug", "heeg", "alexander"})
_FIRMENKENNWORTE = frozenset({"consulting", "marketing", "media", "digital", "agentur", "agency",
                              "design", "webdesign", "services", "service", "solutions", "software",
                              "studio", "studios", "recruiting", "personal", "management",
                              "production", "produktion", "verlag", "group", "gruppe", "systems",
                              "it"})
LEGAL_FORMS = re.compile(r"\b(gmbh|ug|e\.k\.|ek|haftungsbeschr.nkt|gbr|ohg|kg|ag|gmbh\s*&\s*co\.?\s*kg)\b", re.I)
RELEVANT_ARTEN = {"abmahnung", "unterlassung_werbung", "schadensersatz_spam"}
MAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
ABMAHN_GMAIL_SENDER = ("cyfire.de", "datenschutz.cyfire.de", "kp-recht.de",
                       "palebridge.com", "clpr.eu", "anwalt-kg.de", "gr-anwalt.de",
                       "rashp.de", "kanzlei51.de", "rechtsanwalt.co.at", "meinanwalt.nrw")
ABMAHN_GMAIL_TERMS = ("Abmahnung", "Unterlassung", "Unterlassungserklärung", "UWG",
                      "Rechtsanwaltliche Vertretung", "Aktenzeichen")
ABMAHN_GMAIL_QUERY = "{" + " ".join(
    [f"from:{d}" for d in ABMAHN_GMAIL_SENDER]
    + [f'"{t}"' if " " in t else t for t in ABMAHN_GMAIL_TERMS]) + "}"
ABMAHN_GMAIL_LOKAL_RE = re.compile(r"CY-\d+|\./\.|§\s*7\s*UWG", re.I)
GMAIL_PAUSE = 0.5
GMAIL_RETRY_PAUSE = 5
GMAIL_POSTFAECHER_DEFAULT = ("support", "alexander")
GMAIL_PFAD_RE = re.compile(r"messages\?q=.+|messages/[\w-]+(\?format=full|/attachments/[\w-]+)")
PLZ_RE = re.compile(r"(?<![0-9])[0-9]{5}(?![0-9])")
CLAIM_TIMEOUT = timedelta(hours=2)
PITCHLANE_STALE_AFTER = timedelta(hours=6)
ALERT_THROTTLE = timedelta(hours=1)
TOTMANN_STUNDEN_DEFAULT = 2.5
TOTMANN_TEXT = ("Der Abmahner-Wächter auf dem Server läuft seit über zwei Stunden nicht mehr. "
                "Neue Abmahner werden gerade nicht automatisch gesperrt und ihre Videos nicht gelöscht. "
                "Bitte schreib im Master-Chat: „Abmahner-Wächter prüfen“.")
AIR_TEXT = ("Auf dem Air konnten seit über sechs Stunden keine Pitchlane-Videos von Abmahnern gelöscht werden. "
            "Bitte öffne auf dem MacBook Air Chrome und melde dich bei Pitchlane an: https://app.pitchlane.com")
VERIFY_TOTMANN_TEXT = ("Der Abmahner-Wächter konnte seit über 26 Stunden nicht mehr prüfen, "
                       "ob Sperren und Löschungen noch bestehen. "
                       "Bitte schreib im Master-Chat: „Abmahner-Wächter prüfen“.")
INSTANTLY_FEHLT_TEXT = ("Ein gesperrter Abmahner fehlte auf der Instantly-Sperrliste "
                        "und wurde wieder eingetragen.")
AIR_LOGIN_FEHLT_TEXT = ("Pitchlane ist auf dem MacBook Air abgemeldet. Bitte öffne dort Chrome "
                        "und melde dich an: https://app.pitchlane.com")
AIR_CHROME_FEHLT_TEXT = ("Chrome ist auf dem MacBook Air nicht geöffnet. Bitte öffne Chrome, "
                         "damit Videos von Abmahnern gelöscht werden können.")
PITCHLANE_MANUELL_PREFIX = ("Ein Pitchlane-Video eines Abmahners ließ sich nicht automatisch löschen. "
                              "Bitte lösche es von Hand: ")


def air_login_fehlt(cfg, clients):
    del cfg
    clients.alert(AIR_LOGIN_FEHLT_TEXT, handlung=True)
    return 0


def air_chrome_fehlt(cfg, clients):
    del cfg
    clients.alert(AIR_CHROME_FEHLT_TEXT, handlung=True)
    return 0
HTTP_FETCH_BUDGET = 25  # Gesamtfrist je Impressum-Abruf (http_get/http_head) in Sekunden
HTTP_FETCH_MAX_BYTES = 800000  # höchstens 800 KB je Impressum-Abruf, Rest wird abgeschnitten
HTTP_JSON_MAX_BYTES = 20000000  # höchstens 20 MB je _http_json-Versuch
HTTP_JSON_BUDGET_EXTRA = 10  # Gesamtfrist je _http_json-Versuch = timeout + 10 s
ATTACHMENT_MAX_PDFS = 5  # höchstens 5 PDFs je Aktivität
ATTACHMENT_MAX_BYTES = 5 * 1024 * 1024  # je höchstens 5 MB


def _now():
    return datetime.now(timezone.utc)


def _parse_time(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None  # kein Datum → Aufrufer werten als unbekannt (Floor/kein Stempel)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def load_config(env, need):
    """cfg-Dict aus Env; (None, name) wenn eine Pflichtvariable fehlt."""
    cfg = dict(DEFAULTS)
    for key, value in env.items():
        if isinstance(value, str):
            cfg[key] = value
    for name in need:
        if not cfg.get(name):
            return None, name
    feeders = cfg.get("FEEDER_STATE_DBS", "")
    cfg["FEEDER_STATE_DBS"] = [p.strip() for p in feeders.split(",") if p.strip()] \
        if isinstance(feeders, str) else list(feeders or [])
    return cfg, None


def open_state(state_dir):
    os.makedirs(state_dir, exist_ok=True)
    con = sqlite3.connect(os.path.join(state_dir, "state.sqlite"))
    con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    con.execute("""CREATE TABLE IF NOT EXISTS pitchlane_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, video TEXT UNIQUE NOT NULL,
        campaign TEXT NOT NULL, short_id TEXT, party TEXT, reason TEXT, value TEXT,
        status TEXT NOT NULL DEFAULT 'open', attempts INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, claimed_at TEXT, done_at TEXT, verified_at TEXT,
        last_error TEXT, video_url TEXT)""")
    cols = {row[1] for row in con.execute("PRAGMA table_info(pitchlane_queue)").fetchall()}
    if "video_url" not in cols:
        con.execute("ALTER TABLE pitchlane_queue ADD COLUMN video_url TEXT")
    con.execute("CREATE TABLE IF NOT EXISTS alerted_cases(case_key TEXT PRIMARY KEY, alerted_at TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS alert_throttle(kind TEXT PRIMARY KEY, last_at INTEGER NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS activity_failures(activity_id TEXT PRIMARY KEY, count INTEGER NOT NULL, last_step TEXT, last_at TEXT)")
    con.execute("""CREATE TABLE IF NOT EXISTS pending_blocks(
        partei TEXT NOT NULL, mails_json TEXT NOT NULL, domains_json TEXT NOT NULL,
        beleg TEXT NOT NULL, activity_id TEXT NOT NULL, first_at TEXT NOT NULL,
        last_error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
        UNIQUE(partei, activity_id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS pending_video_search(
        partei TEXT NOT NULL, mails_json TEXT NOT NULL, domains_json TEXT NOT NULL,
        beleg TEXT NOT NULL, activity_id TEXT NOT NULL, first_at TEXT NOT NULL,
        last_error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
        UNIQUE(partei, activity_id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS unklar_fragen(
        party_key TEXT PRIMARY KEY, text TEXT NOT NULL,
        first_at TEXT NOT NULL, last_at TEXT NOT NULL)""")
    con.execute("CREATE TABLE IF NOT EXISTS processed_activities(activity_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS domain_owner_cache(domain TEXT PRIMARY KEY, is_own INTEGER NOT NULL, rolle TEXT NOT NULL DEFAULT '', checked_at TEXT NOT NULL)")
    if "rolle" not in {row[1] for row in con.execute("PRAGMA table_info(domain_owner_cache)").fetchall()}:
        con.execute("ALTER TABLE domain_owner_cache ADD COLUMN rolle TEXT NOT NULL DEFAULT ''")
    con.execute("CREATE TABLE IF NOT EXISTS known_parties(norm_partei TEXT PRIMARY KEY, mails_json TEXT NOT NULL, domains_json TEXT NOT NULL, quelle TEXT NOT NULL, since TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS zweitdomain_cache(d TEXT NOT NULL, z TEXT NOT NULL, is_zweit INTEGER NOT NULL, checked_at TEXT NOT NULL, PRIMARY KEY(d,z))")
    con.execute("CREATE TABLE IF NOT EXISTS verdacht_geprueft(schluessel TEXT PRIMARY KEY, ergebnis TEXT NOT NULL, geprueft_at TEXT NOT NULL, fall_json TEXT)")
    if "fall_json" not in {row[1] for row in con.execute("PRAGMA table_info(verdacht_geprueft)").fetchall()}:
        con.execute("ALTER TABLE verdacht_geprueft ADD COLUMN fall_json TEXT")
    con.execute("""CREATE TABLE IF NOT EXISTS ausgeschlossene_domains(
        norm_partei TEXT NOT NULL, domain TEXT NOT NULL,
        grund TEXT NOT NULL DEFAULT '', since TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(norm_partei, domain))""")
    if con.execute("SELECT value FROM meta WHERE key='a1jj_zweit_cache_streng'").fetchone() is None:
        con.execute("DELETE FROM zweitdomain_cache")  # lockere Altergebnisse verwerfen
        con.execute("INSERT INTO meta(key,value) VALUES('a1jj_zweit_cache_streng','1')")
    con.commit()
    return con


def get_cursor(con):
    row = con.execute("SELECT value FROM meta WHERE key='cursor'").fetchone()
    return row[0] if row else None


def set_cursor(con, value):
    con.execute("INSERT INTO meta(key,value) VALUES('cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
    con.commit()


def _meta_get(con, key):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _meta_set(con, key, value):
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
    con.commit()


def _mark_success(con):
    _meta_set(con, "last_success_at", _iso(_now()))


RETRY_PAUSES = (2, 6)


def _sleep(seconds):
    time.sleep(seconds)


class StepError(RuntimeError):
    """Clients-Fehler mit Schritt für _error_step; enthält nie Werte/Schlüssel."""

    def __init__(self, step, message):
        super().__init__(message)
        self.step = step


def _read_bounded(resp, deadline, limit, block=1):
    """Höchstens limit Bytes in kleinen Blöcken; TimeoutError bei Fristablauf.

    Kleine Blöcke, damit ein langsam tröpfelnder Server den Abruf nicht über
    die Frist hinaus festhält (ein einziges read(limit) wartet bis limit).
    """
    out = bytearray()
    while len(out) < limit:
        if time.monotonic() >= deadline:
            raise TimeoutError("Gesamtfrist überschritten")
        chunk = resp.read(min(block, limit - len(out)))
        if not chunk:
            break
        out += chunk
    return bytes(out)


def _http_json(method, url, headers=None, body=None, timeout=30, budget=None):
    data = json.dumps(body).encode() if body is not None else None
    merged = dict(headers or {})
    if data is not None and not any(k.lower() == "content-type" for k in merged):
        merged["Content-Type"] = "application/json"
    if not any(k.lower() == "user-agent" for k in merged):
        merged["User-Agent"] = "abmahner-waechter/1.0"  # Cloudflare (Instantly) blockt Python-urllib mit 1010
    req = urllib.request.Request(url, data=data, method=method, headers=merged)
    if budget is None:
        budget = timeout + HTTP_JSON_BUDGET_EXTRA
    last = None
    for attempt in range(3):
        deadline = time.monotonic() + budget
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                length = resp.getheader("Content-Length")
                if length is not None and length.isdigit() and int(length) > HTTP_JSON_MAX_BYTES:
                    raise TimeoutError("Antwort größer als 20 MB")
                raw = _read_bounded(resp, deadline, HTTP_JSON_MAX_BYTES + 1)
                if len(raw) > HTTP_JSON_MAX_BYTES:
                    raise TimeoutError("Antwort größer als 20 MB")
                text = raw.decode("utf-8", "replace")
                return resp.status, json.loads(text) if text else None
        except urllib.error.HTTPError as err:
            try:
                payload = json.loads(_read_bounded(err, deadline, HTTP_JSON_MAX_BYTES + 1).decode("utf-8", "replace") or "null")
            except ValueError:
                payload = None  # Fehlerbody kein JSON → nur der Status zählt weiter
            if err.code != 429 and not 500 <= (err.code or 0) <= 599:
                return err.code, payload
            last = (err.code, payload)
        except OSError as err:
            last = err
        if attempt < 2:
            _sleep(RETRY_PAUSES[attempt])
    if isinstance(last, tuple):
        return last
    raise last


def _http_step(step, method, url, headers=None, body=None, timeout=30):
    try:
        return _http_json(method, url, headers, body, timeout)
    except Exception as err:
        raise StepError(step, f"Anfrage scheiterte: {err}") from err


def _crm_req(cfg, path):
    base = cfg["CRM_API_BASE"].rstrip("/")
    token = base64.b64encode((cfg["CRM_API_KEY"] + ":").encode()).decode()
    return f"{base}{path}", {"Authorization": f"Basic {token}"}


def _bl_wert(eintrag):
    return eintrag.get("bl_value") or eintrag.get("value") if isinstance(eintrag, dict) else eintrag


class Clients:
    """Echte äußere Grenzen; in Tests durch Fakes ersetzt."""

    def __init__(self, cfg):
        self.cfg = cfg

    def crm_activities(self, skip, limit=100, since=None):
        path = f"/activity/?lead_id={urllib.parse.quote(self.cfg['KANZLEI_LEAD_ID'])}"
        if since is not None:
            path += f"&date_created__gt={urllib.parse.quote(since)}"
        path += f"&_limit={limit}&_skip={skip}"
        url, headers = _crm_req(self.cfg, path)
        status, data = _http_step("crm", "GET", url, headers)
        if status != 200 or not isinstance(data, dict):
            raise StepError("crm", f"CRM-Aktivitäten: HTTP {status}")
        return data.get("data") or [], bool(data.get("has_more"))

    def crm_lead_search(self, query):
        url, headers = _crm_req(self.cfg, f"/lead/?query={urllib.parse.quote(query)}")
        status, data = _http_step("crm", "GET", url, headers)
        if status != 200 or not isinstance(data, dict):
            raise StepError("crm", f"CRM-Leadsuche: HTTP {status}")
        return data.get("data", [])

    def crm_legal_block(self, kind, value, source):
        url, headers = _crm_req(self.cfg, "/legal_block/")
        status, data = _http_step("crm_sperre", "POST", url, headers,
                                  {"kind": kind, "value": value, "source": source},
                                  timeout=120)
        if status != 200:
            raise StepError("crm_sperre", f"CRM-Sperre: HTTP {status}")
        return data

    def crm_legal_blocks(self, kind, value):
        query = (f"/legal_block/?kind={urllib.parse.quote(kind, safe='')}"
                 f"&value={urllib.parse.quote(str(value), safe='')}")
        url, headers = _crm_req(self.cfg, query)
        status, data = _http_step("crm_sperre", "GET", url, headers, timeout=120)
        if status != 200:
            raise StepError("crm_sperre", f"CRM-Sperre: HTTP {status}")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("data", "items", "entries", "results", "blocks"):
                if isinstance(data.get(key), list):
                    return data[key]
        raise StepError("crm_sperre", "CRM-Read-back: Antwort ungültig")

    def crm_lead_add_note(self, lead_id, text):
        url, headers = _crm_req(self.cfg, "/activity/note/")
        status, _ = _http_step("crm_sperre", "POST", url, headers,
                               {"lead_id": lead_id, "body_text": text})
        if status not in (200, 201):
            raise StepError("crm_sperre", f"CRM-Notiz: HTTP {status}")

    def crm_lead_notes(self, lead_id):
        out, skip = [], 0
        while True:
            url, headers = _crm_req(self.cfg, f"/activity/note/?lead_id={urllib.parse.quote(str(lead_id))}"
                                    f"&_limit=100&_skip={skip}")
            status, data = _http_step("crm_sperre", "GET", url, headers)
            if status != 200 or not isinstance(data, dict):
                raise StepError("crm_sperre", f"CRM-Notizen: HTTP {status}")
            seite = data.get("data") or []
            out.extend(seite)
            if not data.get("has_more") or not seite:
                break
            skip += len(seite)
        return out

    def crm_attachment(self, activity_id, index):
        """PDF-Anhang als Bytes; Vorlage CRM_ATTACHMENT_URL mit {activity_id}/{index}."""
        template = (self.cfg.get("CRM_ATTACHMENT_URL") or "").strip()
        if "{activity_id}" not in template or "{index}" not in template:
            raise StepError("crm", "CRM-Anhang: Vorlage fehlt")
        url = template.replace("{activity_id}", urllib.parse.quote(str(activity_id), safe=""))
        url = url.replace("{index}", str(index))
        token = base64.b64encode((self.cfg["CRM_API_KEY"] + ":").encode()).decode()
        req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
        deadline = time.monotonic() + 30
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return _read_bounded(resp, deadline, ATTACHMENT_MAX_BYTES + 1, 65536)
        except StepError:
            raise
        except Exception as err:
            raise StepError("crm", f"CRM-Anhang scheiterte: {err}") from err

    def gmail_proxy(self, postfach, path):
        """n8n-Proxy für Gmail: ein Versuch ohne Retry, liefert (statusCode, body)."""
        if not GMAIL_PFAD_RE.fullmatch(path or ""):
            raise ValueError(f"Gmail-Pfad nicht erlaubt: {path}")
        data = json.dumps({"postfach": postfach, "path": path}).encode()
        req = urllib.request.Request(
            self.cfg["GMAIL_PROXY_URL"], data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "X-Waechter-Key": self.cfg["GMAIL_PROXY_KEY"],
                     "User-Agent": "abmahner-waechter/1.0"})
        deadline = time.monotonic() + 40
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = _read_bounded(resp, deadline, HTTP_JSON_MAX_BYTES + 1, 65536)
                payload = json.loads(raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as err:
            raise StepError("gmail", f"Gmail-Proxy: HTTP {err.code}") from err
        except OSError as err:
            raise StepError("gmail", f"Gmail-Proxy nicht erreichbar: {err}") from err
        except ValueError as err:
            raise StepError("gmail", f"Gmail-Proxy: Antwort ungültig: {err}") from err
        if not isinstance(payload, dict):
            raise StepError("gmail", "Gmail-Proxy: Antwort ungültig")
        return payload.get("statusCode"), payload.get("body")

    def gemini_classify(self, text):
        person = {"type": "OBJECT", "properties": {
            "name": {"type": "STRING"}, "firma": {"type": "STRING"},
            "mails": {"type": "ARRAY", "items": {"type": "STRING"}},
            "domains": {"type": "ARRAY", "items": {"type": "STRING"}},
            "rolle": {"type": "STRING", "enum": ["abmahner", "anwalt", "inkasso", "gericht",
                                                 "dienstleister", "kunde", "wir"]}}}
        fall = {"type": "OBJECT", "properties": {
            "art": {"type": "STRING", "enum": ["abmahnung", "unterlassung_werbung",
                                               "schadensersatz_spam", "dsgvo_auskunft",
                                               "rueckforderung", "forderung_von_uns", "sonstiges"]},
            "personen": {"type": "ARRAY", "items": person}}}
        schema = {"type": "OBJECT", "properties": {"faelle": {"type": "ARRAY", "items": fall}}}
        head, sep, tail = text.partition("\n")
        room = 8000 - len(head) - len(sep)
        clipped = head + sep + (tail[:room] if room > 0 else "")
        prompt = ("Ordne den Kanzlei-Text unten als JSON ein (Schema: faelle[].{art, personen[].{name,firma,mails,domains,rolle}}). "
                  "art aus abmahnung|unterlassung_werbung|schadensersatz_spam|dsgvo_auskunft|rueckforderung|forderung_von_uns|sonstiges. "
                  "rolle aus abmahner|anwalt|inkasso|gericht|dienstleister|kunde|wir. Nur JSON antworten.\n\n" + clipped)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.cfg['GEMINI_MODEL']}:generateContent"
        status, data = _http_step("gemini", "POST", url, {"x-goog-api-key": self.cfg["GEMINI_API_KEY"]},
                                  {"contents": [{"parts": [{"text": prompt}]}],
                                   "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                                        "temperature": 0,
                                                        "thinkingConfig": {"thinkingBudget": 0}}},
                                  timeout=120)
        if status != 200:
            raise StepError("gemini", f"Gemini: HTTP {status}")
        try:
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)
            assert isinstance(parsed.get("faelle"), list)
            return parsed
        except (KeyError, IndexError, ValueError, AssertionError):
            raise StepError("gemini", "Gemini-Antwort ungültig")

    def gemini_ground_domains(self, query):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.cfg['GEMINI_MODEL']}:generateContent"
        status, data = _http_step("gemini", "POST", url, {"x-goog-api-key": self.cfg["GEMINI_API_KEY"]},
                                  {"contents": [{"parts": [{"text": f"Offizielle Website von {query}. Antworte nur mit der Domain, sonst nichts."}]}],
                                   "tools": [{"google_search": {}}]}, timeout=120)
        if status != 200:
            raise StepError("gemini", f"Gemini-Suche: HTTP {status}")
        try:
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError):
            raise StepError("gemini", "Gemini-Antwort ungültig")
        found = re.findall(r"(?:https?://)?(?:www\.)?([A-Za-z0-9.-]+\.[A-Za-z]{2,})", raw)
        return [d.lower() for d in found[:3]]

    def http_get(self, url, timeout=HTTP_FETCH_BUDGET):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 abmahner-waechter"})
        try:
            deadline = time.monotonic() + timeout
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
                if ctype and ctype not in ("text/html", "text/plain"):
                    return ""  # z.B. PDF: kein Impressum-Beleg
                return _read_bounded(resp, deadline, HTTP_FETCH_MAX_BYTES).decode("utf-8", "ignore")
        except Exception:
            return ""  # nur Impressum-Abruf: Fehler heißt „kein Beleg", nie Abbruch

    def http_head(self, url, timeout=HTTP_FETCH_BUDGET):
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "abmahner-check bot"})
        try:
            start = time.monotonic()
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if time.monotonic() - start > timeout:
                    return None  # über der Gesamtfrist: wie Netzfehler werten
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code  # Status ist Datum: Aufrufer vergleichen gegen 404
        except Exception:
            return None  # Netzfehler: Aufrufer werten None als Fehler (ungleich 404)

    def http_final_url(self, url, timeout=HTTP_FETCH_BUDGET):
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0 abmahner-waechter"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.geturl() or url
        except Exception:
            return url  # nur Zweitdomain-Abgleich: Fehler heißt „kein Beleg", nie Abbruch

    def instantly_block(self, value):
        status, data = _http_step("instantly", "POST", "https://api.instantly.ai/api/v2/block-lists-entries",
                                  {"Authorization": f"Bearer {self.cfg['INSTANTLY_API_KEY']}"},
                                  {"bl_value": value})
        if status in (200, 201, 204, 409):
            pass
        elif status == 400 and "exist" in json.dumps(data).lower():
            pass
        else:
            raise StepError("instantly", f"Instantly-Sperre: HTTP {status}")
        if not self.instantly_has(value):
            raise StepError("instantly", "Instantly-Read-back: Wert fehlt")

    def _instantly_entries(self, search=None):
        """Alle Blocklist-Einträge (paginiert); search schränkt serverseitig ein."""
        out = []
        starting_after = None
        for _ in range(5000):
            url = "https://api.instantly.ai/api/v2/block-lists-entries?limit=100"
            if search:
                url += "&search=" + urllib.parse.quote(search)
            if starting_after:
                url += "&starting_after=" + urllib.parse.quote(starting_after)
            status, data = _http_step("instantly", "GET", url,
                                      {"Authorization": f"Bearer {self.cfg['INSTANTLY_API_KEY']}"})
            if status != 200:
                raise StepError("instantly", f"Instantly-Blocklist: HTTP {status}")
            if isinstance(data, list):
                eintraege, naechster = data, None
            else:
                eintraege = (data or {}).get("items") or (data or {}).get("data") or \
                    (data or {}).get("entries") or []
                naechster = (data or {}).get("next_starting_after")
            if not eintraege:
                break
            out.extend(eintraege)
            if not naechster:
                break
            starting_after = naechster
        else:
            raise StepError("instantly", "Instantly-Blocklist: zu viele Seiten")
        return out

    def instantly_has(self, value):
        ziel = str(value).strip().lower()
        for eintrag in self._instantly_entries(search=str(value)):
            if str(_bl_wert(eintrag) or "").strip().lower() == ziel:
                return True
        return False

    def instantly_blocklist(self):
        werte = []
        for eintrag in self._instantly_entries():
            kandidat = _bl_wert(eintrag)
            if kandidat:
                werte.append(str(kandidat))
        return werte

    def instantly_search_leads(self, query):
        status, data = _http_step("instantly_search", "POST",
                                  "https://api.instantly.ai/api/v2/leads/list",
                                  {"Authorization": f"Bearer {self.cfg['INSTANTLY_API_KEY']}"},
                                  {"search": query, "limit": 50})
        if status != 200:
            raise StepError("instantly_search", f"Instantly-Suche: HTTP {status}")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            treffer = data.get("data") or data.get("leads") or []
            return treffer if isinstance(treffer, list) else []
        return []

    def instantly_accounts(self):
        """Sendekonten-Mails, paginiert über starting_after (nur email-Feld weiter)."""
        out = []
        starting_after = None
        for _ in range(5000):
            url = "https://api.instantly.ai/api/v2/accounts?limit=100"
            if starting_after:
                url += "&starting_after=" + urllib.parse.quote(starting_after)
            status, data = _http_step("instantly", "GET", url,
                                      {"Authorization": f"Bearer {self.cfg['INSTANTLY_API_KEY']}"})
            if status != 200:
                raise StepError("instantly", f"Instantly-Konten: HTTP {status}")
            if isinstance(data, list):
                konten, naechster = data, None
            else:
                konten = (data or {}).get("items") or (data or {}).get("data") or \
                    (data or {}).get("accounts") or []
                naechster = (data or {}).get("next_starting_after")
            if not konten:
                break
            for konto in konten:
                mail = konto.get("email") if isinstance(konto, dict) else None
                if mail:
                    out.append(str(mail))
            if not naechster:
                break
            starting_after = naechster
        else:
            raise StepError("instantly", "Instantly-Konten: zu viele Seiten")
        return out

    def pitchlane_campaigns(self):
        status, data = _http_step("pitchlane_search", "GET", "https://api.pitchlane.com/api/public/v1/campaigns",
                                  {"x-api-key": self.cfg["PITCHLANE_API_KEY"]})
        if status != 200 or not isinstance(data, list):
            raise StepError("pitchlane_search", f"Pitchlane-Kampagnen: HTTP {status}")
        return data

    def pitchlane_search(self, campaign_id, query, offset=0, limit=100):
        url = (f"https://api.pitchlane.com/api/public/v1/campaigns/{campaign_id}/videos"
               f"?search={urllib.parse.quote(query)}&limit={limit}&offset={offset}")
        status, data = _http_step("pitchlane_search", "GET", url, {"x-api-key": self.cfg["PITCHLANE_API_KEY"]})
        if status != 200 or not isinstance(data, dict):
            raise StepError("pitchlane_search", f"Pitchlane-Suche: HTTP {status}")
        return data

    def mux_delete(self, asset_id):
        token = base64.b64encode(f"{self.cfg['MUX_TOKEN_ID']}:{self.cfg['MUX_TOKEN_SECRET']}".encode()).decode()
        status, _ = _http_step("mux", "DELETE", f"https://api.mux.com/video/v1/assets/{asset_id}",
                               {"Authorization": f"Basic {token}"})
        return status

    def alert(self, text, handlung=False):
        argv = [self.cfg["OPS_ALERT_BIN"]]
        if handlung and str(self.cfg.get("OPS_ALERT_HANDLUNG", "0")) == "1":
            argv.append("--handlung")
        argv.append(text)
        proc = subprocess.run(argv)
        if proc.returncode != 0:
            raise RuntimeError(f"ops-alert scheiterte mit Code {proc.returncode}")

    def agency_suppress(self, kind, value, raw):
        cmd = self.cfg.get("AGENCY_PY_CMD")
        if not cmd:
            return
        payload = json.dumps({"kind": kind, "value": value, "raw": raw}, ensure_ascii=False)
        argv = shlex.split(cmd) + ["-", payload]
        src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suppress_pg.py")
        with open(src_path, "rb") as handle:
            script = handle.read()
        try:
            proc = subprocess.run(argv, input=script, capture_output=True)
        except OSError:
            raise StepError("agency_db", "Agentur-DB-Sperre scheiterte")
        if proc.returncode != 0:
            erste = (proc.stderr or b"").decode("utf-8", "replace").splitlines()
            if erste:
                print(f"abmahner-waechter: {erste[0][:200]}", file=sys.stderr)
            raise StepError("agency_db", "Agentur-DB-Sperre scheiterte")
        try:
            data = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
        except ValueError:
            return None  # altes Container-Skript ohne Zählung: Sperre gilt (Exit 0), Zahl fehlt
        if not isinstance(data, dict):
            return None
        counts = {key: data.get(key) for key in ("inserted", "upgraded", "unchanged")}
        if any(not isinstance(v, int) or isinstance(v, bool) for v in counts.values()):
            return None
        return counts

    psql_suppress = agency_suppress

    def leadcore_suppress(self, kind, value):
        """DFY-Sperre in LeadCore; Klartext-Mail nie übergeben, nur sha256."""
        cmd = self.cfg.get("LEADCORE_PSQL_CMD")
        if not cmd:
            raise StepError("leadcore", "LEADCORE_PSQL_CMD fehlt")
        if kind == "email":
            var = ("h", hashlib.sha256(str(value).strip().lower().encode()).hexdigest())
            insert = ("INSERT INTO leadcore.suppression(id, client_id, email_hash, reason, created_by)"
                      " VALUES (gen_random_uuid(), NULL, :'h', 'legal_abmahnung', 'abmahner-waechter')"
                      " ON CONFLICT (email_hash) WHERE client_id IS NULL DO NOTHING")
            check = "SELECT 1 FROM leadcore.suppression WHERE client_id IS NULL AND email_hash=:'h'"
        elif kind == "domain":
            var = ("d", str(value).strip().lower())
            insert = ("INSERT INTO leadcore.suppression_domains(id, client_id, domain, reason, source, created_by)"
                      " VALUES (gen_random_uuid(), NULL, :'d', 'legal_abmahnung', 'manual', 'abmahner-waechter')"
                      " ON CONFLICT (domain) WHERE client_id IS NULL DO NOTHING")
            check = "SELECT 1 FROM leadcore.suppression_domains WHERE client_id IS NULL AND domain=:'d'"
        else:
            raise StepError("leadcore", "Unbekannte Sperrart")
        argv = shlex.split(cmd) + ["-v", f"{var[0]}={var[1]}"]
        try:
            proc = subprocess.run(argv, input=(insert + ";\n" + check + ";\n").encode(),
                                  capture_output=True)
        except OSError:
            raise StepError("leadcore", "LeadCore-Sperre scheiterte")
        if proc.returncode != 0:
            raise StepError("leadcore", "LeadCore-Sperre scheiterte")
        zeilen = (proc.stdout or b"").decode("utf-8", "replace").splitlines()
        if not any(z.strip() == "1" for z in zeilen):
            raise StepError("leadcore", "LeadCore-Read-back: Zeile fehlt")

    def agency_legal_values(self):
        cmd = self.cfg.get("AGENCY_PY_CMD")
        if not cmd:
            raise StepError("agency_db", "AGENCY_PY_CMD fehlt")
        payload = json.dumps({"kind": "list_legal"})
        argv = shlex.split(cmd) + ["-", payload]
        src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suppress_pg.py")
        with open(src_path, "rb") as handle:
            script = handle.read()
        try:
            proc = subprocess.run(argv, input=script, capture_output=True)
        except OSError:
            raise StepError("agency_db", "Agentur-DB-Lesen scheiterte")
        if proc.returncode != 0:
            raise StepError("agency_db", "Agentur-DB-Lesen scheiterte")
        try:
            data = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
            mails = data.get("emails")
            domains = data.get("domains")
            assert isinstance(mails, list) and isinstance(domains, list)
        except (ValueError, AttributeError, AssertionError):
            raise StepError("agency_db", "Agentur-DB-Antwort ungültig")
        return {"emails": [str(v) for v in mails], "domains": [str(v) for v in domains]}


def activity_text(activity):
    """Betreff, Text, Notiz, Anhang-Dateinamen (ohne PDF-Inhalt; dafür _voll_text)."""
    parts = [str(activity.get("subject") or ""), str(activity.get("body_text") or ""),
             str(activity.get("body") or ""), str(activity.get("note") or ""),
             str(activity.get("text") or "")]
    for att in activity.get("attachments") or []:
        if isinstance(att, dict) and att.get("filename"):
            parts.append(str(att["filename"]))
    return "\n".join(p for p in parts if p)


def _pdftotext(pdf_bytes):
    """PDF-Text per pdftotext; "" mit Journalzeile ohne das Werkzeug."""
    try:
        proc = subprocess.run(["pdftotext", "-layout", "-", "-"],
                              input=bytes(pdf_bytes), capture_output=True, timeout=60)
    except FileNotFoundError:
        print("abmahner-waechter: Anhang ohne Text: pdftotext fehlt", file=sys.stderr)
        return ""
    except Exception as err:
        print(f"abmahner-waechter: Anhang ohne Text: pdftotext: {err}", file=sys.stderr)
        return ""
    if proc.returncode != 0:
        print("abmahner-waechter: Anhang ohne Text: pdftotext scheiterte", file=sys.stderr)
        return ""
    return (proc.stdout or b"").decode("utf-8", "replace")


def _anhang_texte(cfg, clients, activity):
    """PDF-Anhangtexte (höchstens 5, je 5 MB); Fehler heißt ohne Anhang weiter."""
    anhaenge = activity.get("attachments") or []
    pdf_idx = [i for i, att in enumerate(anhaenge)
               if isinstance(att, dict)
               and (str(att.get("filename") or "").lower().endswith(".pdf")
                    or "pdf" in str(att.get("content_type") or "").lower())][:ATTACHMENT_MAX_PDFS]
    if not pdf_idx:
        return ""
    vorlage = (cfg.get("CRM_ATTACHMENT_URL") or "").strip()
    if "{activity_id}" not in vorlage or "{index}" not in vorlage:
        print("abmahner-waechter: Anhang übersprungen: CRM_ATTACHMENT_URL fehlt",
              file=sys.stderr)
        return ""
    hole = getattr(clients, "crm_attachment", None)
    if not callable(hole):
        print("abmahner-waechter: Anhang übersprungen: kein Abrufweg", file=sys.stderr)
        return ""
    act_id = activity.get("id")
    if not act_id:
        print("abmahner-waechter: Anhang übersprungen: ohne Aktivitäts-ID", file=sys.stderr)
        return ""
    texte = []
    for idx in pdf_idx:
        try:
            data = hole(act_id, idx)
        except Exception as err:
            print(f"abmahner-waechter: Anhang {idx} von {act_id} übersprungen: {err}",
                  file=sys.stderr)
            continue
        if not isinstance(data, (bytes, bytearray)) or not data:
            continue
        if len(data) > ATTACHMENT_MAX_BYTES:
            print(f"abmahner-waechter: Anhang {idx} von {act_id} übersprungen: größer als 5 MB",
                  file=sys.stderr)
            continue
        text = _pdftotext(bytes(data))
        if text.strip():
            texte.append(text.strip())
    return "\n".join(texte)


def _voll_text(cfg, clients, activity):
    """Aktivitätstext plus PDF-Anhangtexte."""
    base = activity_text(activity)
    pdf = _anhang_texte(cfg, clients, activity)
    return base + ("\n" + pdf if pdf else "")


def _norm_domain(value):
    if not value or not isinstance(value, str):
        return ""
    domain = value.strip().lower().rstrip(".")
    if "@" in domain:
        domain = domain.rsplit("@", 1)[1]
    if "://" in domain:
        domain = urllib.parse.urlsplit(domain).hostname or ""
    else:
        domain = domain.split("/")[0].split("?")[0].split(":")[0]
    domain = domain.strip().lower().rstrip(".")
    if domain.startswith("www."):
        domain = domain[4:]
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}", domain):
        return ""
    return domain


def _own_set(cfg):
    eigene = set(OWN_DOMAINS)
    extra = (cfg or {}).get("OWN_DOMAINS") or ""
    if isinstance(extra, str):
        for teil in extra.split(","):
            dom = _norm_domain(teil)
            if dom:
                eigene.add(dom)
    return eigene


def _sender_env(cfg):
    """OWN_SENDER_DOMAINS aus der Env als Domain-Menge."""
    extra = (cfg or {}).get("OWN_SENDER_DOMAINS") or ""
    if not isinstance(extra, str):
        return set()
    return {_norm_domain(t) for t in extra.split(",")} - {""}


def _sender_stand(cfg, clients, con):
    """(Sende-Domains, hat_Stand) aus Instantly-Konten, höchstens 1×/24h neu.

    Fehler: gespeicherten Stand nutzen mit Journalzeile, kein Abbruch; der
    Zeitstempel gilt auch dann, damit ein Ausfall nicht je Domain neu abruft.
    """
    if con is None:
        return set(), False
    try:
        daten = json.loads(_meta_get(con, "own_sender_domains") or "null")
        stand = {d for d in daten if isinstance(d, str)} if isinstance(daten, list) else set()
        hat = isinstance(daten, list)
    except ValueError:
        stand, hat = set(), False
    stamp = _parse_time(_meta_get(con, "own_sender_domains_at"))
    if stamp is not None and _now() - stamp < SENDER_STAND_TTL:
        return stand, hat
    hole = getattr(clients, "instantly_accounts", None) if clients is not None else None
    if not callable(hole):
        return stand, hat
    try:
        konten = hole()
    except Exception:
        _meta_set(con, "own_sender_domains_at", _iso(_now()))
        if hat:
            print("abmahner-waechter: Sendedomains-Abruf scheiterte, gespeicherter Stand genutzt",
                  file=sys.stderr)
        else:
            print("abmahner-waechter: Sendedomains-Abruf scheiterte, nur feste Listen",
                  file=sys.stderr)
        return stand, hat
    neu = set()
    for konto in konten or []:
        mail = konto.get("email") if isinstance(konto, dict) else konto
        dom = _norm_domain(str(mail or ""))
        if dom:
            neu.add(dom)
    _meta_set(con, "own_sender_domains", json.dumps(sorted(neu)))
    _meta_set(con, "own_sender_domains_at", _iso(_now()))
    return neu, True


def _own_domain(domain, cfg=None, clients=None, con=None):
    eigene = _own_set(cfg)
    if domain in eigene or domain.startswith(OWN_PREFIXES) or \
            any(domain == d or domain.endswith("." + d) for d in eigene):
        return True
    sender = _sender_env(cfg)
    if domain in sender or any(domain.endswith("." + s) for s in sender):
        return True
    if con is None:
        return False
    stand, _ = _sender_stand(cfg, clients, con)
    return domain in stand or any(domain.endswith("." + s) for s in stand)


def _excluded_domain(domain, cfg=None, clients=None, con=None):
    if domain in EXCLUDED_DOMAINS or _own_domain(domain, cfg, clients, con):
        return True
    if EXCLUDED_RE.search(domain):
        return True
    if BEHOERDEN_LABELS & set(domain.split(".")):
        return True
    return any(domain == d or domain.endswith("." + d)
               for d in EXCLUDED_DOMAINS | RECHTSPORTALE | BEHOERDEN_ENDUNGEN)


def _domain_usable(domain, cfg=None):
    return bool(domain) and domain not in FREEMAIL and not _excluded_domain(domain, cfg)


def _clean_mails(values, cfg=None, clients=None, con=None):
    mails = []
    for raw in values or []:
        mail = str(raw or "").strip().lower()
        if not MAIL_RE.match(mail):
            continue
        domain = mail.rsplit("@", 1)[1]
        if domain in FREEMAIL:
            if mail not in mails:
                mails.append(mail)
            continue
        if _domain_verworfen(cfg, clients, domain, con):
            continue
        if mail not in mails:
            mails.append(mail)
    return mails


def _strip_tags(html_text):
    import html as _html
    no_script = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_text or "")
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", no_script))).strip()


def _firma_core(firma):
    core = LEGAL_FORMS.sub(" ", firma or "").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-zäöüß0-9 ]", " ", core)).strip()


def _firma_core_feeder(firma):
    """Feeder-Kern: _firma_core ohne Rest-Rechtsform am Ende (nur Kandidatenabgleich)."""
    tokens = _firma_core(firma).split()
    while tokens and tokens[-1] in LEGAL_TOKENS:
        tokens.pop()  # Rest-Rechtsform (z.B. „e. K.“ → „e k“) hängt am Ende
    return " ".join(tokens)


def _words(text):
    return [w for w in re.split(r"[^a-zäöüß0-9]+", (text or "").lower()) if w]


def _contains_sequence(haystack, needle):
    if not needle or len(needle) > len(haystack):
        return False
    return any(haystack[i:i + len(needle)] == needle for i in range(len(haystack) - len(needle) + 1))


def _firma_kern_trifft(firma, text_words, core=None):
    """Firmenkern in Wortliste: Folge ab 2 Wörtern, Einwortkern nur mit Rechtsform daneben."""
    core_words = (core if core is not None else _firma_core(firma)).split()
    if not core_words:
        return False
    if len(core_words) >= 2:
        return _contains_sequence(text_words, core_words)
    sole = core_words[0]
    if len(sole) <= 1:
        return False  # Einzelbuchstaben sind nie Kernwörter
    firma_words = _words(firma)
    erlaubt = {w for w in firma_words if w in LEGAL_TOKENS and len(w) > 1}
    ek_folge = _contains_sequence(firma_words, ["e", "k"])
    rueckfall = False
    if not erlaubt and not ek_folge:
        erlaubt = {w for w in LEGAL_TOKENS if len(w) > 1}
        rueckfall = True  # Firma ohne Rechtsform: alle Formen, dazu „e k“ im Text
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
        if (ek_folge or rueckfall) and text_words[i + 1:i + 3] == ["e", "k"]:
            return True  # „e“/„k“ zählen nur als Folge „e k“ nach dem Kernwort
    return False


def _anschrift_norm(text):
    """Anschriftvergleich: klein, ohne Satzzeichen, ein Leerzeichen."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-zäöüß0-9 ]", " ", (text or "").lower())).strip()


def _is_platform_host(host):
    host = (host or "").lower()
    return host in PLATFORM_HOSTS or bool(host and PLATFORM_RE.search(host))


def _impressum_match(page_text, name, firma):
    text_words = _words(_strip_tags(page_text))
    if not text_words:
        return False
    if _firma_kern_trifft(firma, text_words):
        return True
    wordset = set(text_words)
    name_tokens = [t for t in _words(name) if t not in TITLE_TOKENS and len(t) > 1]
    if len(name_tokens) >= 2 and name_tokens[0] in wordset and name_tokens[-1] in wordset:
        return True
    return False


def _impressum_match_alt(page_text, name, firma):
    """Impressum-Beleg des alten Wegs: Stand b9ec1fa, eingefroren (A1bb).

    Nur für Parteien ohne belegte Domain. Hier nichts „verbessern“;
    jede Abweichung bricht die b9ec1fa-Parität des alten Wegs.
    """
    text_words = _words(_strip_tags(page_text))
    if not text_words:
        return False
    wordset = set(text_words)
    core = _firma_core(firma)
    core_words = core.split()
    if core_words:
        if len(core_words) >= 2:
            if _contains_sequence(text_words, core_words):
                return True
        else:
            firma_words = _words(firma)
            legal_here = {w for w in firma_words if w in LEGAL_TOKENS}
            erlaubt = legal_here or LEGAL_TOKENS  # Einwortkern: Rechtsform muss danebenstehen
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
    name_tokens = [t for t in _words(name) if t not in TITLE_TOKENS and len(t) > 1]
    if len(name_tokens) >= 2 and name_tokens[0] in wordset and name_tokens[-1] in wordset:
        return True
    return False


def _impressum_urls(home_html, domain):
    links = [m for m in re.findall(r"""href=["']([^"']+)["']""", home_html or "")
             if re.search(r"impressum|imprint|legal", m, re.I)]
    urls = []
    for link in links[:3]:
        if link.startswith("http"):
            urls.append(link)
        else:
            urls.append(f"https://{domain}/{link.lstrip('/')}")
    urls += [f"https://{domain}/impressum", f"https://{domain}/imprint"]
    return urls


def _impressum_seiten_urls(clients, domain):
    """Startseite und (URL, nicht-leere Impressum-Seite) einer Domain."""
    home = clients.http_get(f"https://{domain}") or clients.http_get(f"http://{domain}")
    fund = []
    for url in _impressum_urls(home, domain):
        page = clients.http_get(url)
        if page:
            fund.append((url, page))
    return home, fund


def _impressum_seiten(clients, domain):
    """Startseite und nicht-leere Impressum-Seiten einer Domain."""
    home, fund = _impressum_seiten_urls(clients, domain)
    return home, [page for _, page in fund]


def impressum_belegt(clients, domain, name, firma):
    _, seiten = _impressum_seiten(clients, domain)
    return any(_impressum_match(page, name, firma) for page in seiten)


def _impressum_sinnvoll(page_text, name, firma):
    """Schwacher Treffer: Impressum nennt wenigstens Nachnamen oder Firmenwort."""
    wordset = set(_words(_strip_tags(page_text)))
    if not wordset:
        return False
    name_tokens = [t for t in _words(name) if t not in TITLE_TOKENS and len(t) > 1]
    if name_tokens and name_tokens[-1] in wordset:
        return True
    return any(len(w) > 1 and w not in LEGAL_TOKENS and w in wordset
               for w in _firma_core(firma).split())


def _eigener_impressum_text(text):
    gefaltet = (text or "").lower().replace("-", " ")
    return any(marke in gefaltet for marke in OWN_IMPRESSUM_MARKEN)


def _rechtsberuf_impressum(page_text):
    """True, wenn der Betreiber-Block einen Rechtsberuf nennt (A1rr)."""
    block = _betreiber_block(page_text)
    if block is None:
        return False
    return RECHTSBERUF_RE.search(_falte("\n".join(block))) is not None


def _domain_rolle(cfg, clients, domain, con=None):
    """Domain-Rolle per Liste oder Impressum ('eigen'/'recht'/''), 7 Tage gecacht."""
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        if _own_domain(domain, cfg, clients, conn):
            return "eigen"
        row = conn.execute("SELECT is_own, rolle, checked_at FROM domain_owner_cache WHERE domain=?",
                           (domain,)).fetchone()
        if row:
            stamp = _parse_time(row[2])
            if stamp is not None and _now() - stamp < DOMAIN_OWNER_TTL:
                return "eigen" if row[0] else (row[1] or "")
        home, seiten = _impressum_seiten(clients, domain)
        eigen = any(_eigener_impressum_text(t) for t in ([home] if home else []) + seiten)
        rolle = "eigen" if eigen else ("recht" if any(_rechtsberuf_impressum(p) for p in seiten) else "")
        conn.execute("INSERT INTO domain_owner_cache(domain,is_own,rolle,checked_at) VALUES(?,?,?,?)"
                     " ON CONFLICT(domain) DO UPDATE SET is_own=excluded.is_own,"
                     " rolle=excluded.rolle, checked_at=excluded.checked_at",
                     (domain, 1 if eigen else 0, rolle, _iso(_now())))
        conn.commit()
        return rolle
    finally:
        if con is None:
            conn.close()


def _ist_eigene_domain(cfg, clients, domain, con=None):
    """Eigene Domain: Liste/Env oder Impressum nennt uns; 7 Tage gecacht."""
    return _domain_rolle(cfg, clients, domain, con) == "eigen"


def _domain_verworfen(cfg, clients, domain, con=None):
    """True, wenn die Domain nie Beleg sein darf (Liste/Label/Impressum-Rolle)."""
    if not domain or domain in FREEMAIL:
        return True
    if _excluded_domain(domain, cfg, clients, con):
        return True
    if clients is None:
        return False
    return bool(_domain_rolle(cfg, clients, domain, con))


MAIL_FIND_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SCHREIBEN_AN_DIE_RE = re.compile(
    r"an\s+die\s+E-?Mail-Adresse\s+([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.I)
SCHREIBEN_AN_MEINE_RE = re.compile(
    r"an\s+meine\b.{0,80}?E-?Mail-Adresse\b.{0,80}?"
    r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.I | re.S)
SCHREIBEN_SIGNATUR_RE = re.compile(
    r"([A-ZÄÖÜ][^,]{1,80}?)\s*,\s*([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
    r"\s*,\s*([^,]{2,80}?)\s*,\s*(\d{5})\s*,\s*([A-Za-zÄÖÜäöüß][A-Za-zäöüß.\- ]{1,40})")
ZWEIT_MAX = 5


def _kontakt_urls(home_html, domain):
    links = [m for m in re.findall(r"""href=["']([^"']+)["']""", home_html or "")
             if re.search(r"kontakt|contact", m, re.I)]
    urls = []
    for link in links[:1]:
        if link.startswith("http"):
            urls.append(link)
        else:
            urls.append(f"https://{domain}/{link.lstrip('/')}")
    urls += [f"https://{domain}/kontakt", f"https://{domain}/contact"]
    return urls


def _mails_im_text(text):
    mails = []
    for treffer in MAIL_FIND_RE.findall(text or ""):
        mail = treffer.lower()
        if mail not in mails:
            mails.append(mail)
    return mails


def _http_final(clients, url):
    fn = getattr(clients, "http_final_url", None)
    if not callable(fn):
        return url
    try:
        return fn(url) or url
    except Exception:
        return url


def _zweit_cache_lesen(con, d, z):
    row = con.execute("SELECT is_zweit, checked_at FROM zweitdomain_cache WHERE d=? AND z=?",
                      (d, z)).fetchone()
    if not row:
        return None
    stamp = _parse_time(row[1])
    if stamp is None or _now() - stamp >= DOMAIN_OWNER_TTL:
        return None
    return bool(row[0])


def _zweit_cache_schreiben(con, d, z, is_zweit):
    con.execute("INSERT INTO zweitdomain_cache(d,z,is_zweit,checked_at) VALUES(?,?,?,?)"
                " ON CONFLICT(d,z) DO UPDATE SET is_zweit=excluded.is_zweit,"
                " checked_at=excluded.checked_at",
                (d, z, 1 if is_zweit else 0, _iso(_now())))
    con.commit()


def _ist_zweitdomain(cfg, clients, d, z, name, firma, d_finale, con):
    """Zweitdomain-Beleg (7-Tage-Cache): streng wie die Zusatzsuche oder gleiche Impressum-URL."""
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        cached = _zweit_cache_lesen(conn, d, z)
        if cached is not None:
            return cached
        _, fund = _impressum_seiten_urls(clients, z)
        seiten = [page for _, page in fund]
        if any(_alt_a_regel(seite, name, firma) for seite in seiten):
            belegt_seiten = _impressum_seiten(clients, d)[1]
            schluessel = set()
            for adresse in _feeder_adressen(cfg, {d}):
                schluessel |= _anschrift_schluessel(adresse)
            if _zusatz_zweitmerkmal(z, seiten, name, firma, {d}, belegt_seiten, schluessel):
                _zweit_cache_schreiben(conn, d, z, True)
                return True
        if d_finale and any(_http_final(clients, url) in d_finale for url, _ in fund):
            _zweit_cache_schreiben(conn, d, z, True)
            return True
        _zweit_cache_schreiben(conn, d, z, False)
        return False
    finally:
        if con is None:
            conn.close()


def _zweit_quellseiten(clients, domain):
    """Start-, erste Impressum- und erste Kontaktseite (max. 3) plus Impressum-Final-URLs."""
    home = clients.http_get(f"https://{domain}") or clients.http_get(f"http://{domain}")
    seiten = [home] if home else []
    finale = set()
    for url in _impressum_urls(home, domain):
        page = clients.http_get(url)
        if page:
            seiten.append(page)
            finale.add(_http_final(clients, url))
            break
    for url in _kontakt_urls(home, domain):
        if len(seiten) >= 3:
            break
        page = clients.http_get(url)
        if page:
            seiten.append(page)
            break
    return seiten[:3], finale


def _zweitdomains_finden(cfg, clients, record, con=None):
    """Belegte Zweitdomains [(Z, mails, D)] und Frage-Kandidaten [(Z, D)] eines Records."""
    name, firma = record.get("name") or "", record.get("firma") or ""
    belegt = set(record.get("domains") or [])
    eigene_mails = set(record.get("mails") or [])
    ausgeschlossen = _ausgeschlossene_menge(cfg, con, _norm_party(record))
    zweit, fragen, gesehen = [], [], set()
    for d in record.get("domains") or []:
        seiten, finale = _zweit_quellseiten(clients, d)
        gruppen = {}
        for mail in _mails_im_text(" ".join(seiten)):
            z = _norm_domain(mail.rsplit("@", 1)[1])
            if not z or z == d:
                continue
            gruppen.setdefault(z, [])
            if mail not in eigene_mails and mail not in gruppen[z]:
                gruppen[z].append(mail)
        for z, mails in gruppen.items():
            if z in gesehen or z in belegt or z in ausgeschlossen:
                continue
            gesehen.add(z)
            if z in FREEMAIL or _is_platform_host(z):
                continue
            if _domain_verworfen(cfg, clients, z, con):
                continue  # eigen/recht/ausgeschlossen: weder Sperre noch Frage
            if len(zweit) >= ZWEIT_MAX:
                fragen.append((z, d))
            elif _ist_zweitdomain(cfg, clients, d, z, name, firma, finale, con):
                zweit.append((z, mails, d))
            else:
                fragen.append((z, d))
    return zweit, fragen


def _zweit_frage_text(cfg, partei, z, activity_id=None):
    return (f"Auf der Website von {partei} steht auch {z}. "
            f"Gehört diese Website ebenfalls zu {partei}? "
            f"Bitte antworte im Chat mit Ja oder Nein: {_frage_link(cfg, activity_id)}")


def _crm_such_anfrage(query):
    """Abfrage-Sonderzeichen entfernen (Volltext-Vorfilter, Exaktheit prüft das Impressum)."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s.\-&]", " ", query or "")).strip()


def _crm_candidates(clients, name, firma, cfg=None):
    found = []
    for query in dict.fromkeys(q for q in (firma, name) if q):
        sauber = _crm_such_anfrage(query)
        if not sauber:
            continue
        try:
            treffer = clients.crm_lead_search(sauber) or []
        except Exception as err:
            if _error_step(err) == "crm" and "HTTP 400" in str(err):
                continue  # eine kaputte Kandidaten-Anfrage: nur diese Quelle leer
            raise
        for lead in treffer:
            if not isinstance(lead, dict):
                continue
            for key in ("url", "website"):
                domain = _norm_domain(lead.get(key) or "")
                if _domain_usable(domain, cfg):
                    found.append((domain, "CRM-Lead"))
            for mail in _clean_mails(lead.get("emails") or lead.get("contact_emails") or [], cfg):
                domain = _norm_domain(mail.rsplit("@", 1)[1])
                if _domain_usable(domain, cfg):
                    found.append((domain, "CRM-Lead"))
    return found


def _nadel_trifft(nadel, text):
    if len(nadel) < 5 or " " not in nadel:
        return re.search(r"(?<![a-zäöüß0-9])" + re.escape(nadel) + r"(?![a-zäöüß0-9])", text) is not None
    return nadel in text


def _feeder_adressen(cfg, domains):
    """Normalisierte Anschriften mit PLZ belegter Domains aus deren Feeder-Zeilen."""
    dbs = cfg.get("FEEDER_STATE_DBS") or []
    if not dbs or not domains:
        return set()
    adressen = set()
    for path in dbs:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as err:
            raise RuntimeError(f"Feeder-DB {path} nicht lesbar: {err}")
        try:
            for domain in domains:
                try:
                    rows = con.execute("SELECT company_json FROM candidates"
                                       " WHERE lower(domain) IN (?,?)",
                                       (domain, "www." + domain)).fetchall()
                except sqlite3.Error as err:
                    raise RuntimeError(f"Feeder-DB {path}: {err}")
                for (blob,) in rows:
                    try:
                        data = json.loads(blob or "{}")
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    for key in ("imprint_adresse", "address"):
                        norm = _anschrift_norm(data.get(key))
                        if norm and PLZ_RE.search(norm):
                            adressen.add(norm)
        finally:
            con.close()
    return adressen


_PERSON_TRENNER = re.compile(
    r"(?i)\s*(?:[;/&+|·—•\n\r]+|(?<![a-zäöüß])und(?![a-zäöüß])|(?<=\s)[–-](?=\s))\s*")


def _person_worte(text):
    """Wörter für den Personenabgleich: klein, Bindestrich bleibt im Wort."""
    normiert = ((text or "").lower().replace("\xad", "")
                .replace("\u2010", "-").replace("\u2011", "-"))
    worte = []
    for stueck in re.split(r"[^a-zäöüß0-9–-]+", normiert):
        wort = stueck.replace("–", "-").strip("-")
        if wort:
            worte.append(wort)
    return worte


_STRICT_TITEL = {t for t in TITLE_TOKENS if len(t) > 1} | {"herrn"}
_TITEL_PUNKT = re.compile(r"(?i)(?<![a-zäöüß0-9])("
                          + "|".join(sorted(_STRICT_TITEL, key=len, reverse=True))
                          + r")\.")


def _ohne_titel(worte):
    """Strenger Weg: nur mehrbuchstabige Titel fallen weg; „LL.M.“ bleibt Titel."""
    out, i = [], 0
    while i < len(worte):
        if worte[i] == "ll" and worte[i + 1:i + 2] == ["m"]:
            i += 2
            continue
        if len(worte[i]) > 1 and worte[i] in _STRICT_TITEL:
            i += 1
            continue
        out.append(worte[i])
        i += 1
    return out


_ROLLEN = {"geschäftsführer", "geschäftsführerin", "geschäftsführung",
           "geschäftsführend", "geschäftsführende", "geschäftsführender",
           "gesellschafter", "gesellschafterin", "vorständin", "inh",
           "inhaber", "inhaberin", "vertreten", "durch", "verantwortlich",
           "verantwortliche", "verantwortlicher", "gf", "ceo", "gründer",
           "gründerin", "vorstand", "visdp", "isdp",
           "seiteninhaber", "seiteninhaberin", "vertretungsberechtigt",
           "vertretungsberechtigte", "vertretungsberechtigter"}


_GENDER_SEP = re.compile(r"(?i)\b("
                           + "|".join(sorted(_ROLLEN, key=len, reverse=True))
                           + r")([:/])(?=in\b)")


def _ohne_gender_sep(text):
    """Gender-: oder / nach Rollenwort wird Leerzeichen, damit kein Split trennt."""
    return _GENDER_SEP.sub(r"\1 ", text or "")


def _ohne_rollen(worte):
    """Strenger Weg: Rollenwörter fallen weg, „V.i.S.d.P.“ als Buchstabenfolge auch."""
    gefiltert = [wort for i, wort in enumerate(worte)
                 if wort not in _ROLLEN
                 and not (wort == "in" and i > 0 and worte[i - 1] in _ROLLEN)
                 and not (wort in _LABEL_PERSON and i > 0
                          and worte[i - 1].startswith("vertretungsberechtigt"))]
    out, i = [], 0
    while i < len(gefiltert):
        rest = gefiltert[i:i + 5]
        if rest == ["v", "i", "s", "d", "p"]:
            i += 5
        elif rest[:4] == ["i", "s", "d", "p"]:
            i += 4
        else:
            out.append(gefiltert[i])
            i += 1
    return out


def _ohne_titel_rollen(worte):
    return _ohne_rollen(_ohne_titel(worte))


def _name_worte(name):
    """Namenswörter der Partei ohne Titel und Rollen; „Nach, Vor“ wird zu „Vor Nach“."""
    text = name or ""
    if text.count(",") == 1:
        links, _, rechts = text.partition(",")
        if links.strip() and rechts.strip():
            text = rechts + " " + links
    return _ohne_titel_rollen(_person_worte(text))


def _name_bereit(name):
    """Namenswörter der Partei oder None, wenn zu kurz für den strengen Weg."""
    n = _name_worte(name)
    if sum(1 for wort in n if len(wort) > 1) < 2:
        return None  # Nachname allein reicht nie
    return n


def _gruppe_trifft(gruppe, n):
    """Eine Personengruppe trifft nur bei genauer Übereinstimmung (Kommaform zählt)."""
    if "," in gruppe:
        teile = gruppe.split(",")
        if len(teile) == 2:
            links = _ohne_titel_rollen(_person_worte(teile[0]))
            rechts = _ohne_titel_rollen(_person_worte(teile[1]))
            if len(links) == 1:
                return rechts + links == n  # Kommaform ist eine Person
            return links == n or rechts == n
        worte = [_ohne_titel_rollen(_person_worte(t)) for t in teile]
        return any(t == n for i, t in enumerate(worte) if i == 0 or len(worte[i - 1]) != 1)
    return _ohne_titel_rollen(_person_worte(gruppe)) == n


def _person_trifft(feld, name):
    """Strenger Personenabgleich der Zusatzsuche: ein Segment entspricht genau dem Namen.

    Titel und Rollenwörter fallen weg, Bindestrich-Namen bleiben ein Wort. Auch die
    Kommaform „Nachname, Vorname …“ trifft nur genau diesen Namen. Im Zweifel kein Treffer.
    """
    n = _name_bereit(name)
    if n is None:
        return False
    return any(_gruppe_trifft(gruppe, n)
               for gruppe in _PERSON_TRENNER.split(_ohne_gender_sep(feld)))


_AGENTUR_SEP_RE = re.compile(r":|\bby\b|\bvon\b|\bdurch\b")
_AGENTUR_PHRASE_RE = re.compile(r"\b(made|powered|website|webseite|homepage|site)\s+by\b")
_AGENTUR_STAMM_RE = re.compile(
    r"(?<![a-zäöüß0-9])(?:web\s?-?|internet\s?-?|online\s?-?|homepage\s?-?|website\s?-?|webseite\s?-?)?"
    r"(?:design|gestaltung|programmierung|umsetzung|umgesetzt|realisation|realisierung|realisiert"
    r"|erstellt|erstellung|entwicklung|entwickelt|agentur|made|powered)(?![a-zäöüß0-9])")
_AGENTUR_REST_RE = re.compile(r"^[\s.,;:!?|/()\-–—\"“”„'’]*$")
_HEAD_OPEN_RE = re.compile(r"(?i)<h[1-6](\s[^>]*)?>")
_TELEFON_RE = re.compile(r"(?:\+49|0049|0)[\d\s\-/()]{6,}\d")
_AZ_RE = re.compile(r"(?i)\b(az|aktenzeichen)\.?[\d\s/\-.]*\d")
_HAUSNR_PLZ_RE = re.compile(r"(\d+)\s?([a-z]?)[\s,;:|·\-–—/]*(\d{5})(?![0-9])")
_SATZZEICHEN_RE = re.compile(r"[.,;:!?()\[\]{}<>\"'“”„‚‘»«–—/\n]+")
_PLZ_ORT_RE = re.compile(r"(\d{5})\s+([a-zäöüß][a-zäöüß\-]*)")
_BETREIBER_TRENN_RE = re.compile(r"(?i)(<br[^>]*>|</?(?:p|div|li|h1|h2|h3|h4|h5|h6|tr|td|th|dt|dd|section|address|nav)[^>]*>)")
_H_CLOSE_RE = re.compile(r"(?i)</h[1-6]\s*>")
_LI_OPEN_RE = re.compile(r"(?i)<li(\s[^>]*)?>")
_LI_CLOSE_RE = re.compile(r"(?i)</li\s*>")
_NAV_OPEN_RE = re.compile(r"(?i)<nav(\s[^>]*)?>")
_NAV_CLOSE_RE = re.compile(r"(?i)</nav\s*>")
_MENUE_A_RE = re.compile(r"(?is)^\s*<a(?:\s[^>]*)?>.*?</a\s*>\s*$")
_MENUE_A_TAG_RE = re.compile(r"(?i)<a(?:\s|>)")
_REINE_START_WORTE = frozenset({"angaben", "gem", "gemaess", "gemäß", "tmg", "ddg", "mstv", "ecg"})
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style).*?</\1>")
_MAIN_RE = re.compile(r"(?is)<main[^>]*>(.*?)</main>")
_BODY_RE = re.compile(r"(?is)<body[^>]*>(.*?)</body>")
_NAV_HF_RE = re.compile(r"(?is)<(?:nav|header|footer)[^>]*>.*?</(?:nav|header|footer)>")
_PLZ4_ORT_RE = re.compile(r"(?<![0-9])[0-9]{4}(?![0-9])\s+[A-Za-zÄÖÜäöüß][A-Za-zäöüß\-]*")
_ANFANG_STRIP_RE = re.compile(r"^[\s.,;:!?|/()\[\]{}\-–—\"“”„'’‹›«»·•*+©]+")
_TELEFON_LABEL_RE = re.compile(r"(?i)^(telefon|tel|fon|mobil|fax)\b")
_MAIL_LABEL_RE = re.compile(r"(?i)^(e\s?-?\s?mail|mail)\b")
_WEB_LABEL_RE = re.compile(r"(?i)^(web|internet|www)\b")
_REGISTER_START_RE = re.compile(r"(?i)^(handelsregister|registereintrag|registergericht|"
                                r"registernummer|amtsgericht|register|hrb|hra)\b")
_UST_START_RE = re.compile(r"(?i)^(umsatzsteuer|steuernummer|ust)\b")
_ROLLE_START_RE = re.compile(r"(?i)^(vertretungsberechtigt\w*|geschäftsführ\w*|"
                             r"geschaeftsfuehr\w*|inhaber\w*|vorst(?:and|änd|aend)\w*|"
                             r"vertreten\s+durch\b)")
_AGENTUR_MARKE_RE = re.compile(
    r"(?<![a-zäöüß0-9])(?:web\s?-?|internet\s?-?|online\s?-?|homepage\s?-?|website\s?-?|webseite\s?-?)?"
    r"(?:design|gestaltung|programmierung|umsetzung|umgesetzt|realisation|realisierung|realisiert"
    r"|erstellt|erstellung|entwicklung|entwickelt|agentur|made|powered|webmaster"
    r"|gestalt|programm|betreu|realisier)")
_AGENTUR_LABEL_SEP_RE = re.compile(r":|\bby\b|\bvon\b")


def _ist_agentur_label(text):
    """Agentur-Label: Marke am Ende des Label-Teils (vor „:“, „by“, „von“, „durch“).

    Firmennamen mit Rechtsform („Webdesign Muster e.K.“) und Sachüberschriften
    ohne Label-Form („Umsetzung der Informationspflichten“) zählen nie.
    """
    text = (text or "").lower()
    if not text.strip():
        return False
    if _AGENTUR_PHRASE_RE.search(text):
        return True  # „Website by …“ ist immer ein Nachweis
    label = _AGENTUR_SEP_RE.split(text, maxsplit=1)[0]
    for treffer in _AGENTUR_STAMM_RE.finditer(label):
        if _AGENTUR_REST_RE.match(label[treffer.end():]):
            worte = _words(label)
            if any(len(wort) > 1 and wort in LEGAL_TOKENS for wort in worte):
                return False  # Firmenname mit Rechtsform
            if _contains_sequence(worte, ["e", "k"]):
                return False
            return True
    return False


def _betreiber_zeilen(page_html):
    """[(Text, HTML, Marken)] des Hauptinhalts: <main>, sonst <body> ohne nav/header/footer.

    Marken: „h“ = in h1–h6, „li“ = in <li>, „nav“ = in <nav>.
    """
    import html as _html
    roh = _SCRIPT_STYLE_RE.sub(" ", page_html or "")
    treffer = _MAIN_RE.search(roh)
    if treffer:
        inhalt = treffer.group(1)
    else:
        body = _BODY_RE.search(roh)
        inhalt = body.group(1) if body else roh
        inhalt = _NAV_HF_RE.sub(" ", inhalt)
    out = []
    h_offen = li_offen = nav_offen = False
    for pos, stueck in enumerate(_BETREIBER_TRENN_RE.split(inhalt)):
        if pos % 2 == 1:  # Trenn-Tag: nur Marken pflegen
            tag = stueck or ""
            if _HEAD_OPEN_RE.match(tag):
                h_offen = True
            elif _H_CLOSE_RE.match(tag):
                h_offen = False
            elif _LI_OPEN_RE.match(tag):
                li_offen = True
            elif _LI_CLOSE_RE.match(tag):
                li_offen = False
            elif _NAV_OPEN_RE.match(tag):
                nav_offen = True
            elif _NAV_CLOSE_RE.match(tag):
                nav_offen = False
            continue
        for zeile_html in re.split(r"\r?\n", stueck or ""):
            text = re.sub(r"\s+", " ", _html.unescape(
                re.sub(r"<[^>]+>", " ", zeile_html or ""))).strip()
            if not text:
                # Leerzeilen-Ersatz wie &nbsp; bleibt als Stoppzeile sichtbar;
                # wirklich leere Tags (<p></p>) fallen weg.
                if not re.sub(r"<[^>]+>", "", zeile_html or "").strip():
                    continue
                text = ""
            marken = set()
            if h_offen:
                marken.add("h")
            if li_offen:
                marken.add("li")
            if nav_offen:
                marken.add("nav")
            out.append((text, zeile_html or "", marken))
    return out


def _ist_block_start(text):
    low = (text or "").lower()
    if "impressum" in low or "anbieterkennzeichnung" in low:
        return True
    if "angaben" in low and ("gem" in low or "§" in low):
        return ("§" in low or " 5" in low or "tmg" in low or "ddg" in low
                or "mstv" in low or "ecg" in low)
    return False


def _ist_plz_zeile(text):
    if PLZ_RE.search(text or ""):
        return True
    if "©" in (text or "") or "copyright" in (text or "").lower():
        return False  # Jahreszahl im Footer ist keine AT/CH-PLZ
    match = _PLZ4_ORT_RE.search(text or "")
    if not match:
        return False
    ort = match.group(0).split(None, 1)[1] if " " in match.group(0).strip() else ""
    return len(ort.strip(" -–—.,;:!?")) > 1


def _ist_reine_startzeile(text):
    """Start-Marker als alleiniger Zeilentext („Impressum:“, „Angaben gemäß § 5 TMG“)."""
    reiter = re.sub(r"^[^a-zäöüß0-9§]+|[^a-zäöüß0-9§]+$", "", (text or "").strip().lower())
    if reiter in ("impressum", "anbieterkennzeichnung"):
        return True
    if not reiter.startswith("angaben") or not _ist_block_start(reiter):
        return False
    return set(re.findall(r"[a-zäöüß]+", reiter)) <= _REINE_START_WORTE


def _ist_menue_link(html, marken):
    """Menü-Link: Zeile ist ein <a> oder steht in <li>/<nav>."""
    if "li" in marken or "nav" in marken:
        return True
    h = html or ""
    return len(_MENUE_A_TAG_RE.findall(h)) == 1 and _MENUE_A_RE.match(h) is not None


def _zeilen_anfang(text):
    """Zeilenanfang kleingeschrieben, ohne führende Satzzeichen und Leerraum."""
    return _ANFANG_STRIP_RE.sub("", (text or "").strip().lower())


def _ist_telefon_zeile(text):
    anfang = _zeilen_anfang(text)
    if _TELEFON_LABEL_RE.match(anfang):
        return True
    if anfang[:1].isdigit() or anfang.startswith("("):
        return _TELEFON_RE.search(text or "") is not None
    return False


def _ist_mail_zeile(text):
    anfang = _zeilen_anfang(text)
    if _MAIL_LABEL_RE.match(anfang):
        return True
    erster = anfang.split(None, 1)[0] if anfang.split() else ""
    return "@" in erster and "." in erster.split("@", 1)[1]


def _ist_web_zeile(text):
    anfang = _zeilen_anfang(text)
    if _WEB_LABEL_RE.match(anfang):
        return True
    return anfang.startswith(("http://", "https://", "www."))


def _ist_register_zeile(text):
    return _REGISTER_START_RE.match(_zeilen_anfang(text)) is not None


def _ist_ust_zeile(text):
    return _UST_START_RE.match(_zeilen_anfang(text)) is not None


_LAENDER = frozenset({"deutschland", "österreich", "oesterreich", "schweiz",
                      "germany", "austria", "switzerland", "liechtenstein",
                      "luxemburg"})


def _ist_laender_zeile(text):
    """Länderzeile: nur Ländername, ohne Satzzeichen am Rand (A1nn)."""
    s = re.sub(r"^[^a-zäöüß]+|[^a-zäöüß]+$", "",
               (text or "").strip().lower())
    return s in _LAENDER


def _ist_kontakt_label(text):
    """Reines Kontakt-Label („Kontakt“, „Kontaktdaten“, auch mit „:“, A1nn)."""
    s = _ANFANG_STRIP_RE.sub("", (text or "").strip().lower())
    return s.rstrip(":").strip() in ("kontakt", "kontaktdaten")


def _ist_rollen_zeile(text):
    return _ROLLE_START_RE.match(_zeilen_anfang(text)) is not None


_LABEL_ARTIKEL = frozenset({"der", "die", "das", "den", "dem", "des",
                           "ein", "eine", "einer", "einem", "einen", "eines"})
_LABEL_PERSON = frozenset({"person", "personen", "en"})
_LABEL_ROLLENSTAEMME = ("vertretungsberechtigt", "geschäftsführ",
                        "geschaeftsfuehr", "inhaber", "vorstand",
                        "vorständ", "vorstaend", "vertreten", "durch")


def _ist_rollen_label_ohne_namen(text):
    """Rollenzeile ohne Namen danach („Vertreten durch:“, „Inhaber“, A1nn auch mit Artikel/Rolle/Person)."""
    anfang = _zeilen_anfang(text)
    match = _ROLLE_START_RE.match(anfang)
    if not match:
        return False
    for wort in _words(anfang[match.end():]):
        if wort in _LABEL_ARTIKEL or wort in _LABEL_PERSON:
            continue
        if wort.startswith(_LABEL_ROLLENSTAEMME):
            continue
        return False
    return True


def _hat_agentur_marke(text):
    """Agentur-Marke im Label-Teil vor dem ersten „:“, „von“ oder „by“.

    Alte Stämme (endverankert, mit Rechtsform-Ausschluss) oder neue Stämme
    per Suche im Label. Ohne Label-Form (kein Trenner) nur die alte Prüfung,
    damit Sachüberschriften wie „Umsetzung der Informationspflichten“ nie zählen.
    """
    low = (text or "").lower()
    if not low.strip():
        return False
    if _ist_agentur_label(low):
        return True
    if not _AGENTUR_LABEL_SEP_RE.search(low):
        return False
    label = _AGENTUR_LABEL_SEP_RE.split(low, maxsplit=1)[0]
    if not _AGENTUR_MARKE_RE.search(label):
        return False
    worte = _words(label)
    if any(len(wort) > 1 and wort in LEGAL_TOKENS for wort in worte):
        return False
    return not _contains_sequence(worte, ["e", "k"])


_AGENTUR_REIN_SPLIT_RE = re.compile(r"\s*(?:&|/|\+|,|:|\bund\b|\bby\b|\bvon\b)\s*")
_AGENTUR_REIN_STAMM_RE = re.compile(
    r"^(?:web\s?-?|internet\s?-?|online\s?-?|homepage\s?-?|website\s?-?|webseite\s?-?)?"
    r"(?:design|gestaltung|programmierung|umsetzung|umgesetzt|realisation|realisierung|realisiert"
    r"|erstellt|erstellung|entwicklung|entwickelt|agentur|made|powered|webmaster"
    r"|gestalt\w*|programm\w*|betreu\w*|realisier\w*|hosting|hoster|host)$")


def _ist_reines_agentur_label(text):
    """Reines Agentur-Label: alle Teile Stämme oder Verbinder (A1nn, A1oo: Hosting)."""
    low = (text or "").lower()
    if not low.strip():
        return False
    teile = [t for t in _AGENTUR_REIN_SPLIT_RE.split(low) if t.strip()]
    if not teile:
        return False
    geprueft = 0
    for teil in teile:
        sauber = re.sub(r"^[^a-zäöüß0-9]+|[^a-zäöüß0-9]+$", "", teil.strip())
        if not sauber:
            continue
        geprueft += 1
        if not _AGENTUR_REIN_STAMM_RE.match(sauber):
            return False
    return geprueft > 0


def _hat_agentur_marke_vor_plz(text):
    """Vor der PLZ verwirft nur reines Label oder Label-Form mit Stamm (A1nn, A1oo: Hosting)."""
    low = (text or "").lower()
    if not low.strip():
        return False
    if _AGENTUR_LABEL_SEP_RE.search(low):
        return _hat_agentur_marke(text) or _ist_reines_agentur_label(text)
    return _ist_reines_agentur_label(text)


def _ist_namens_zeile(text):
    """Reine Namenszeile nach einem Rollen-Label ohne Namen."""
    if not text or ":" in text or re.search(r"[0-9]", text):
        return False
    worte = _words(text)
    if not 2 <= len(worte) <= 5:
        return False
    return not _hat_agentur_marke(text)


def _ist_erlaubte_folgezeile(text, nach_rollen_label):
    """Positivliste nach der PLZ (A1mm, A1nn: Kontakt-Label)."""
    if not (text or "").strip():
        return False
    if _ist_telefon_zeile(text) or _ist_mail_zeile(text) or _ist_web_zeile(text):
        return True
    if _ist_register_zeile(text) or _ist_ust_zeile(text):
        return True
    if _ist_kontakt_label(text):
        return True
    if _ist_rollen_zeile(text):
        return True
    return bool(nach_rollen_label) and _ist_namens_zeile(text)


def _ist_echte_startzeile(zeilen, i):
    text, html, marken = zeilen[i]
    return (_ist_block_start(text)
            and ("h" in marken or _ist_reine_startzeile(text))
            and not _ist_menue_link(html, marken))


def _betreiber_span(page_html):
    """(Zeilen, Start, PLZ-Index, Ende-exklusiv) oder None ohne PLZ-Zeile."""
    zeilen = _betreiber_zeilen(page_html)
    if not zeilen:
        return None
    texte = [t for t, _, _ in zeilen]
    plz0 = next((i for i, t in enumerate(texte) if _ist_plz_zeile(t)), None)
    if plz0 is None:
        return None
    # Dienstleister zwischen h1 und h2: echte „Angaben gemäß …“-Zeile nach
    # der ersten PLZ startet den Block neu (Befund 5), höchstens 15 Zeilen danach (A1nn).
    neu = next((j for j in range(plz0 + 1, min(plz0 + 16, len(texte)))
                if "angaben" in (texte[j] or "").lower() and _ist_echte_startzeile(zeilen, j)), None)
    if neu is not None:
        plz = next((j for j in range(neu, len(texte)) if _ist_plz_zeile(texte[j])), None)
        if plz is None:
            return None
        start = neu
    else:
        echte = [i for i in range(plz0) if _ist_echte_startzeile(zeilen, i)]
        if echte:
            start, plz = echte[-1], plz0
        else:
            erste = next((i for i, t in enumerate(texte)
                          if _ist_block_start(t)
                          and not _ist_menue_link(zeilen[i][1], zeilen[i][2])), None)
            if erste is None:
                start, plz = 0, plz0
            else:
                start = erste
                plz = next((j for j in range(start, len(texte)) if _ist_plz_zeile(texte[j])), None)
                if plz is None:
                    return None
    ende = min(plz + 11, len(texte))
    nach_label = _ist_rollen_label_ohne_namen(texte[plz])
    namen = 0
    for i in range(plz + 1, ende):
        if i == plz + 1 and _ist_laender_zeile(texte[i]):
            nach_label, namen = False, 0  # Länderzeile nur direkt nach der PLZ
            continue
        if not _ist_erlaubte_folgezeile(texte[i], nach_label and namen < 3):
            ende = i
            break
        if _ist_rollen_label_ohne_namen(texte[i]):
            nach_label, namen = True, 0
        elif nach_label and namen < 3 and _ist_namens_zeile(texte[i]):
            namen += 1  # bis zu 3 Namenszeilen hintereinander
        else:
            nach_label, namen = False, 0
    return zeilen, start, plz, ende


def _betreiber_block(page_html):
    """Betreiber-Block als Textzeilen oder None (A1mm, A1nn).

    Nach der PLZ gilt die Positivliste (Telefon, Mail, Web, Register, USt,
    Kontakt-Label, Länderzeile direkt danach, Rolle per Stamm, bis 3 Namen),
    höchstens bis PLZ + 10. Vor der PLZ verwirft nur ein reines Agentur-Label,
    ab der PLZ jede Agentur-Marke im Label (None). Ohne PLZ kein Block.
    """
    span = _betreiber_span(page_html)
    if span is None:
        return None
    zeilen, start, plz, ende = span
    for i in range(start, ende):
        t = zeilen[i][0]
        if i < plz:
            if _hat_agentur_marke_vor_plz(t):
                return None
        elif _hat_agentur_marke(t):
            return None
    return [t for t, _, _ in zeilen[start:ende]]


def _betreiber_block_html(page_html):
    """HTML der Block-Zeilen für Mail-/Link-Merkmale oder None."""
    span = _betreiber_span(page_html)
    if span is None:
        return None
    zeilen, start, plz, ende = span
    for i in range(start, ende):
        t = zeilen[i][0]
        if i < plz:
            if _hat_agentur_marke_vor_plz(t):
                return None
        elif _hat_agentur_marke(t):
            return None
    return "\n".join(h for _, h, _ in zeilen[start:ende])


def _ohne_ust(zeilen):
    """Blockzeilen ohne USt-, Kontakt- und Länderzeilen (gehören zum Block, nie zum Merkmal)."""
    return [z for z in (zeilen or [])
            if not _ist_ust_zeile(z) and not _ist_kontakt_label(z) and not _ist_laender_zeile(z)]


def _block_firma_ort(seiten):
    """(Firma, Ort) aus dem ersten Betreiber-Block oder ("","")."""
    for seite in seiten:
        block = _betreiber_block(seite)
        if not block:
            continue
        firma = ""
        for zeile in block:
            s = (zeile or "").strip()
            if not s:
                continue
            low = s.lower()
            if "impressum" in low or "anbieterkennzeichnung" in low:
                continue
            if low.startswith("angaben") and _ist_block_start(s):
                continue
            if _ist_plz_zeile(s):
                break
            if _ist_telefon_zeile(s) or _ist_mail_zeile(s) or _ist_web_zeile(s) \
                    or _ist_register_zeile(s) or _ist_ust_zeile(s) or _ist_kontakt_label(s):
                continue
            if any(ch.isdigit() for ch in s) and not LEGAL_FORMS.search(s):
                continue  # Straße ohne Rechtsform: keine Firma
            firma = s[:60]
            break
        ort = ""
        for zeile in block:
            treffer = re.search(r"\d{5}\s+([A-Za-zÄÖÜäöüß][A-Za-zäöüß.\- ]{0,30})",
                                zeile or "")
            if treffer:
                ort = treffer.group(1).strip().rstrip(",;.").split(",")[0].strip()
                ort = " ".join(ort.split()[:3])[:30]
                break
        if firma or ort:
            return firma, ort
    return "", ""


def _anschrift_schluessel(text):
    """Anschrift-Schlüssel „straße … nummer plz“ aus Text (alle Straßenwörter)."""
    roh = _strip_tags(text) if "<" in (text or "") else (text or "")
    roh = (roh or "").lower()
    roh = re.sub(r"(?<=[a-zäöüß])\.(?=\s*\d)", "", roh)  # „Musterstr. 9“ wie „Musterstr 9“
    out = set()
    for treffer in _HAUSNR_PLZ_RE.finditer(roh):
        nummer = treffer.group(1) + treffer.group(2)
        stueck = _SATZZEICHEN_RE.split(roh[:treffer.start()])[-1]
        worte = [wort for wort in stueck.split() if wort]
        if not worte:
            continue
        out.add(f"{' '.join(worte)} {nummer} {treffer.group(3)}")
    return out


def _plz_ort_schluessel(text):
    """PLZ-Ort-Schlüssel „plz ort“ aus Text."""
    roh = _strip_tags(text) if "<" in (text or "") else (text or "")
    return {f"{plz} {ort}" for plz, ort in _PLZ_ORT_RE.findall(_anschrift_norm(roh))
            if len(ort) > 1}


def _telefon_norm(roh):
    """Telefon: nur Ziffern, +49/0049 → 0, mindestens 8 Ziffern."""
    text = (roh or "").strip()
    if text.startswith("+49"):
        text = "0" + text[3:]
    elif text.startswith("0049"):
        text = "0" + text[4:]
    ziffern = re.sub(r"\D", "", text)
    return ziffern if len(ziffern) >= 8 else ""


def _telefone_im_text(text):
    roh = _strip_tags(text) if "<" in (text or "") else (text or "")
    roh = _AZ_RE.sub(" ", roh or "")  # Aktenzeichen („Az. 0815/2026“) ist kein Telefon
    return {norm for norm in (_telefon_norm(m.group(0)) for m in _TELEFON_RE.finditer(roh or ""))
            if norm}


def _mail_domains(text):
    out = set()
    for mail in _mails_im_text(text):
        dom = _norm_domain(mail.rsplit("@", 1)[1])
        if dom:
            out.add(dom)
    return out


def _link_hosts(html_text):
    return {host for host in (_host_of(m) for m in
                              re.findall(r"""href=["']([^"']+)["']""", html_text or "", re.I))
            if host}


def _impressum_match_zusatz(page_text, name, firma):
    """Impressum-Beleg der Zusatzsuche: Firmenkern oder Name je Satzteil exakt (nur Betreiber-Block)."""
    block = _betreiber_block(page_text)
    if not block:
        return False
    text = "\n".join(_ohne_ust(block))
    if _firma_kern_trifft(firma, _words(text)):
        return True
    n = _name_bereit(name)
    if n is None:
        return False
    for zeile in text.split("\n"):
        satz = re.sub(r"(?<!\w)([A-Za-zÄÖÜäöüß])\.", r"\1", zeile)
        satz = _TITEL_PUNKT.sub(r"\1 ", _ohne_gender_sep(satz))
        if any(_gruppe_trifft(g, n) for stueck in re.split(r"[.:;]", satz)
               for g in _PERSON_TRENNER.split(stueck)):
            return True
    return False


_ALT_ROLLEN = {"inhaber", "inhaberin", "inh", "geschäftsführer",
               "geschäftsführerin", "gf", "vorstand", "vorständin",
               "seiteninhaber", "seiteninhaberin", "verantwortlich",
               "verantwortliche", "verantwortlicher", "visdp", "isdp",
               "vertretungsberechtigt", "vertretungsberechtigte",
               "vertretungsberechtigter"}


def _alt_rolle_in_stueck(stueck):
    """Alter Weg: eine der Pflicht-Rollen steht im selben Satzteil."""
    worte = _person_worte(stueck)
    if any(wort in _ALT_ROLLEN for wort in worte):
        return True
    if _contains_sequence(worte, ["vertreten", "durch"]):
        return True
    return any(worte[i:i + 5] == ["v", "i", "s", "d", "p"]
               or worte[i:i + 4] == ["i", "s", "d", "p"]
               for i in range(len(worte)))


def _alt_rolle_name_trifft(seite, name):
    """Alter Weg a): exakter Name mit Rolle im selben Satzteil."""
    if _name_bereit(name) is None:
        return False
    roh = re.sub(r"(?is)<(script|style).*?</\1>", " ", seite or "")
    for zeile in re.split(r"<[^>]*>|\n", roh):
        satz = re.sub(r"(?<!\w)([A-Za-zÄÖÜäöüß])\.", r"\1", _strip_tags(zeile))
        satz = re.sub(r"(?i)\b(inh|gf)\.", r"\1 ", satz)  # „Inh.“/„Gf.“ klebt nicht
        satz = _TITEL_PUNKT.sub(r"\1 ", _ohne_gender_sep(satz))
        # kein „:“ als Trenner: der Doppelpunkt leitet den Namen ein („Rolle: Name“)
        for stueck in re.split(r"[.;]", satz):
            if _alt_rolle_in_stueck(stueck) and _person_trifft(stueck, name):
                return True
    return False


def _alt_a_regel(seite, name, firma):
    """Alter Weg a): „firma“/„person“ nur aus dem Betreiber-Block, sonst „“."""
    block = _betreiber_block(seite)
    if not block:
        return ""
    text = "\n".join(_ohne_ust(block))
    if _firma_kern_trifft(firma, _words(text)):
        return "firma"
    if _alt_rolle_name_trifft(text, name):
        return "person"
    span = _betreiber_span(seite)
    if span is None:
        return ""
    zeilen, start, plz, ende = span
    if _ist_echte_startzeile(zeilen, start):  # A1pp Form A: Name in erster Zeile
        for i in range(start + 1, plz):
            erste = zeilen[i][0]
            if not (erste or "").strip():
                continue
            worte = _person_worte(erste)
            if (_person_trifft(erste, name)
                    and _ohne_rollen(worte) == worte):  # nur Satzzeichen und Titel
                return "person"
            break  # nur die erste Zeile zählt, c/o danach ist egal
    for i in range(start, ende):  # A1pp Form B: Name nach Rollen-Label
        if not _ist_rollen_label_ohne_namen(zeilen[i][0]):
            continue
        for k in range(1, 4):
            j = i + k
            if j >= ende or not _ist_namens_zeile(zeilen[j][0]):
                break
            if _person_trifft(zeilen[j][0], name):
                return "person"
    return ""


def _block_merkmale(seite, name, firma, mit_rolle):
    """(Anschrift, Telefone, Mail-Domains, Links) aus dem Treffer-Block oder leer."""
    block = _betreiber_block(seite)
    if not block:
        return set(), set(), set(), set()
    if mit_rolle:
        if not _alt_a_regel(seite, name, firma):
            return set(), set(), set(), set()
    elif not _impressum_match_zusatz(seite, name, firma):
        return set(), set(), set(), set()
    text = "\n".join(_ohne_ust(block))
    html = _betreiber_block_html(seite) or text
    return (_anschrift_schluessel(text), _telefone_im_text(text),
            _mail_domains(html), _link_hosts(html))


def _alt_merkmale(seiten, name, firma):
    """(Anschrift, PLZ-Ort, Telefone) aus den Treffer-Blöcken der Seiten."""
    anschrift, plz_ort, telefone = set(), set(), set()
    for seite in seiten:
        if not _alt_a_regel(seite, name, firma):
            continue
        block = _betreiber_block(seite)
        if not block:
            continue
        text = "\n".join(_ohne_ust(block))
        anschrift |= _anschrift_schluessel(text)
        plz_ort |= _plz_ort_schluessel(text)
        telefone |= _telefone_im_text(text)
    return anschrift, plz_ort, telefone


def _hat_alt_verdacht(con, norm):
    """True, wenn für die Partei ein Alt-Verdacht in der Wiedervorlage liegt."""
    entflohen = norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return con.execute("SELECT 1 FROM verdacht_geprueft WHERE schluessel LIKE ? ESCAPE '\\'",
                       (entflohen + "||%",)).fetchone() is not None


def _alt_verdacht_merken(cfg, con, norm, partei, domain, regel):
    """Alter Weg ohne b): Verdacht mit Rohdaten als kein_beleg (A1y-Wiedervorlage)."""
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        schluessel = f"{norm}||{domain}"
        if conn.execute("SELECT 1 FROM verdacht_geprueft WHERE schluessel=?",
                        (schluessel,)).fetchone():
            return
        roh = _verdacht_fall_json(partei, "", domain, regel, _iso(_now()),
                                  _verdacht_snapshot(conn, norm))
        conn.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at,fall_json)"
                     " VALUES(?,?,?,?)", (schluessel, "kein_beleg", _iso(_now()), roh))
        conn.commit()
    finally:
        if con is None:
            conn.close()


def _feeder_candidates_alt(cfg, name, firma):
    """Feeder-Kandidaten des alten Wegs: Stand b9ec1fa, eingefroren (A1bb).

    Nur für Parteien ohne belegte Domain. Hier nichts „verbessern“;
    jede Abweichung bricht die b9ec1fa-Parität des alten Wegs.
    """
    dbs = cfg.get("FEEDER_STATE_DBS") or []
    if not dbs:
        return []
    nadeln = []
    for kandidat in [(name or "").strip().lower(), _firma_core(firma)]:
        if kandidat and kandidat not in nadeln:
            nadeln.append(kandidat)
    for wort in _words(f"{name} {_firma_core(firma)}"):
        if len(wort) >= 2 and wort not in nadeln:
            nadeln.append(wort)
    if not nadeln:
        return []
    found, gesehen = [], set()
    for path in dbs:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as err:
            raise RuntimeError(f"Feeder-DB {path} nicht lesbar: {err}")
        try:
            for nadel in nadeln:
                muster = "%" + nadel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                try:
                    rows = con.execute("SELECT domain, company_json, lead_json FROM candidates"
                                       " WHERE company_json LIKE ? ESCAPE '\\' OR lead_json LIKE ? ESCAPE '\\'"
                                       " LIMIT 200", (muster, muster)).fetchall()
                except sqlite3.Error as err:
                    raise RuntimeError(f"Feeder-DB {path}: {err}")
                for domain, company_json, lead_json in rows:
                    blobs = f"{company_json or ''}\n{lead_json or ''}".lower()
                    if not _nadel_trifft(nadel, blobs):
                        continue
                    fields = ""
                    for blob in (company_json, lead_json):
                        try:
                            data = json.loads(blob or "{}")
                        except ValueError:
                            continue  # kaputte Feeder-Zeile: nur diese Kandidatenprüfung entfällt
                        if isinstance(data, dict):
                            fields += " ".join(str(data.get(k) or "") for k in
                                               ("imprint_geschaeftsfuehrer", "company_name", "email_final")).lower() + " "
                    if fields.strip() and not _nadel_trifft(nadel, fields):
                        continue
                    norm = _norm_domain(domain or "")
                    if _domain_usable(norm, cfg) and norm not in gesehen:
                        gesehen.add(norm)
                        found.append((norm, "Feeder-DB"))
                        if len(found) >= 10:
                            return found
        finally:
            con.close()
    return found


def _feeder_candidates(cfg, name, firma, domains=None):
    if not domains:
        return _feeder_candidates_alt(cfg, name, firma)  # alter Weg: Stand b9ec1fa
    dbs = cfg.get("FEEDER_STATE_DBS") or []
    if not dbs:
        return []
    fkern = _firma_core_feeder(firma)
    nadeln = []
    for kandidat in [(name or "").strip().lower(), fkern]:
        if kandidat and kandidat not in nadeln:
            nadeln.append(kandidat)
    for wort in _words(f"{name} {fkern}"):
        if len(wort) >= 2 and wort not in nadeln:
            nadeln.append(wort)
    if not nadeln:
        return []
    name_tokens = [t for t in _words(name) if t not in TITLE_TOKENS and len(t) > 1]
    nach = name_tokens[-1] if name_tokens else None
    kernworte = {w for w in fkern.split() if len(w) > 1 and w not in LEGAL_TOKENS}
    belegt_adressen = _feeder_adressen(cfg, domains) if domains else set()
    found, gesehen = [], set()
    for path in dbs:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as err:
            raise RuntimeError(f"Feeder-DB {path} nicht lesbar: {err}")
        try:
            for nadel in nadeln:
                muster = "%" + nadel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                try:
                    rows = con.execute("SELECT domain, company_json, lead_json FROM candidates"
                                       " WHERE company_json LIKE ? ESCAPE '\\' OR lead_json LIKE ? ESCAPE '\\'"
                                       " LIMIT 200", (muster, muster)).fetchall()
                except sqlite3.Error as err:
                    raise RuntimeError(f"Feeder-DB {path}: {err}")
                for domain, company_json, lead_json in rows:
                    norm = _norm_domain(domain or "")
                    if not _domain_usable(norm, cfg) or norm in gesehen:
                        continue
                    try:
                        company = json.loads(company_json or "{}")
                    except ValueError:
                        company = {}
                    try:
                        lead = json.loads(lead_json or "{}")
                    except ValueError:
                        lead = {}
                    if not isinstance(company, dict):
                        company = {}
                    if not isinstance(lead, dict):
                        lead = {}
                    vorname = str(lead.get("first_name") or "")
                    nachname = str(lead.get("last_name") or "")
                    gf = str(company.get("imprint_geschaeftsfuehrer") or "")
                    rv = str(company.get("imprint_rechtlicher_verantwortlicher") or "")
                    firma_c = str(company.get("company_name") or "")
                    firma_l = str(lead.get("company_name") or "")
                    treffer = False
                    if _person_trifft(f"{vorname} {nachname}", name):
                        treffer = True  # a) Lead-Name
                    if not treffer:
                        for text in (gf, rv):
                            if _person_trifft(text, name):
                                treffer = True  # a) Geschäftsführer/Verantwortlicher
                                break
                    if not treffer and fkern:
                        for text in (firma_c, firma_l, rv):
                            if _firma_kern_trifft(firma, _words(text), fkern):
                                treffer = True  # b) Firmenkern
                                break
                    if not treffer and belegt_adressen:
                        eigen = {_anschrift_norm(company.get(k)) for k in ("imprint_adresse", "address")}
                        eigen = {a for a in eigen if a and PLZ_RE.search(a)}
                        if eigen & belegt_adressen:
                            alle = set(_words(" ".join(
                                [vorname, nachname, gf, rv, firma_c, firma_l])))
                            if (nach and nach in alle) or (kernworte & alle):
                                treffer = True  # c) Anschrift plus Nachname/Firmenwort
                    if not treffer:
                        continue
                    gesehen.add(norm)
                    found.append((norm, "Feeder-DB"))
                    if len(found) >= 10:
                        return found
        finally:
            con.close()
    return found


def _instantly_candidates(clients, name, firma, cfg=None):
    found = []
    for query in dict.fromkeys(q for q in (firma, name) if q):
        for lead in clients.instantly_search_leads(query) or []:
            if not isinstance(lead, dict):
                continue
            mail = str(lead.get("email") or "").strip().lower()
            if MAIL_RE.match(mail):
                domain = _norm_domain(mail.rsplit("@", 1)[1])
                if _domain_usable(domain, cfg):
                    found.append((domain, "Instantly"))
            host = _norm_domain(lead.get("website") or "")
            if _domain_usable(host, cfg):
                found.append((host, "Instantly"))
    return found


def _bekannt_tokens(text):
    """Vergleichs-Tokens: ohne Klammern/Rechtsformen/Titel, gefaltet, „Nachname, Vorname“ gedreht."""
    ohne_klammern = re.sub(r"\([^)]*\)", " ", text or "")
    if "," in ohne_klammern:
        links, _, rechts = ohne_klammern.partition(",")
        worte_links, worte_rechts = links.split(), rechts.split()
        if worte_links and worte_rechts:
            # nur der Nachname wandert hinter den Vornamenteil
            ohne_klammern = " ".join(worte_links[:-1] + worte_rechts + worte_links[-1:])
    gefaltet = _falte(LEGAL_FORMS.sub(" ", ohne_klammern))
    tokens = []
    for wort in _words(gefaltet):
        if len(wort) > 1 and wort in TITLE_TOKENS:
            continue  # Titel; Einzelbuchstaben (Initialen) bleiben
        tokens.append(wort)
    return tokens


def _bekannt_schluessel(zeilen):
    schluessel = []
    for norm, mails, domains in zeilen:
        if norm == "unbekannt":
            continue
        kandidaten = _bekannt_tokens(norm)
        if kandidaten:
            schluessel.append((kandidaten, mails, domains, norm))
    return schluessel


def _bekannt_treffer(tokens, zeilen):
    """Genau eine bekannte Partei: voller Schlüssel enthalten (a) oder Nachname (+Vorname) eindeutig (b).

    Treffer als [(mails_json, domains_json, norm_partei)] für den Ausschluss-Filter.
    """
    if not tokens:
        return []
    schluessel = _bekannt_schluessel(zeilen)
    voll = list(dict.fromkeys((m, d, n) for k, m, d, n in schluessel
                              if _contains_sequence(tokens, k)))
    if len(voll) == 1:
        return voll
    if len(voll) > 1:
        return []  # mehrdeutig
    nachname = tokens[-1]
    vorname = tokens[-2] if len(tokens) > 1 else None
    parteien, kandidat = set(), None
    for k, m, d, n in schluessel:
        if nachname not in k:
            continue
        parteien.add((m, d, n))
        if vorname is None or len(vorname) == 1 or vorname in k:
            kandidat = (m, d, n)
    if len(parteien) == 1 and kandidat is not None:
        return [kandidat]
    return []


def _ausgeschlossen_fuer(conn, norm):
    """Ausgeschlossene Domains einer Partei (normiert, leere Menge ohne Norm)."""
    if not norm:
        return set()
    return {_norm_domain(row[0]) for row in conn.execute(
        "SELECT domain FROM ausgeschlossene_domains WHERE norm_partei=?", (norm,)).fetchall()}


def _ausgeschlossene_menge(cfg, con, norm):
    """Wie _ausgeschlossen_fuer, öffnet den State bei con=None selbst."""
    if con is not None:
        return _ausgeschlossen_fuer(con, norm)
    conn = open_state(cfg["STATE_DIR"])
    try:
        return _ausgeschlossen_fuer(conn, norm)
    finally:
        conn.close()


def _ohne_ausgeschlossene(mails, domains, raus):
    """Mails/Domains ohne ausgeschlossene (Mails auf solchen Domains entfallen)."""
    if not raus:
        return list(mails or []), list(domains or [])
    domains = [d for d in (domains or []) if _norm_domain(d) not in raus]
    mails = [m for m in (mails or [])
             if "@" not in str(m) or _norm_domain(str(m).rsplit("@", 1)[1]) not in raus]
    return mails, domains


def _bekannte_werte(cfg, name, firma, con=None, clients=None):
    """Belegte Werte bekannter Parteien (a/b-Abgleich über Firma und Name) plus Treffer-Kennzeichen."""
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        zeilen = conn.execute("SELECT norm_partei, mails_json, domains_json FROM known_parties").fetchall()
        mails, domains, gefunden = [], [], False
        for text in (firma, name):
            for treffer_m, treffer_d, treffer_n in _bekannt_treffer(_bekannt_tokens(text), zeilen):
                gefunden = True
                treffer_mails, treffer_domains = _ohne_ausgeschlossene(
                    json.loads(treffer_m), json.loads(treffer_d),
                    _ausgeschlossen_fuer(conn, treffer_n))
                mails += treffer_mails
                domains += treffer_domains
        mails = _clean_mails(mails, cfg, clients, conn)
        domains = [d for d in dict.fromkeys(_norm_domain(d) for d in domains)
                   if not _domain_verworfen(cfg, clients, d, conn)]
        return mails, domains, gefunden
    finally:
        if con is None:
            conn.close()


def _bekannt_speichern(con, norm, mails, domains, quelle):
    """Merkt belegte Werte; wiederholte Sperren vereinen sich."""
    if not norm or norm == "unbekannt":
        return
    mails, domains = _ohne_ausgeschlossene(mails, domains, _ausgeschlossen_fuer(con, norm))
    row = con.execute("SELECT mails_json, domains_json FROM known_parties WHERE norm_partei=?",
                      (norm,)).fetchone()
    alte_m, alte_d = (json.loads(row[0]), json.loads(row[1])) if row else ([], [])
    neu_m = sorted(set(alte_m) | set(mails or []))
    neu_d = sorted(set(alte_d) | set(domains or []))
    if row:
        con.execute("UPDATE known_parties SET mails_json=?, domains_json=? WHERE norm_partei=?",
                    (json.dumps(neu_m), json.dumps(neu_d), norm))
    else:
        con.execute("INSERT INTO known_parties(norm_partei,mails_json,domains_json,quelle,since)"
                    " VALUES(?,?,?,?,?)",
                    (norm, json.dumps(neu_m), json.dumps(neu_d), quelle, _iso(_now())))
    con.commit()


def _zusatz_zweitmerkmal(kandidat, seiten, name, firma, belegt, belegt_seiten, feeder_a):
    """Zweites Merkmal a–e der Zusatzsuche: True heißt sperren (nur Betreiber-Blöcke)."""
    kand_a, kand_t, kand_m, kand_l = set(), set(), set(), set()
    for page in seiten:
        a, t, m, l = _block_merkmale(page, name, firma, False)
        kand_a |= a
        kand_t |= t
        kand_m |= m
        kand_l |= l
    bel_a, bel_t, bel_m, bel_l = set(), set(), set(), set()
    for page in belegt_seiten:
        a, t, m, l = _block_merkmale(page, name, firma, False)
        bel_a |= a
        bel_t |= t
        bel_m |= m
        bel_l |= l
    if kand_a & (bel_a | feeder_a):  # a) gleiche Anschrift
        return True
    if kand_t & bel_t:  # b) gleiche Telefonnummer
        return True
    if kand_m & set(belegt) or kandidat in bel_m:  # c) gleiche Mail-Domain
        return True
    if any(h == d or h.endswith("." + d) for h in kand_l for d in belegt):  # d) Link
        return True
    if any(h == kandidat or h.endswith("." + kandidat) for h in bel_l):
        return True
    if firma and _firma_core(firma).strip():  # e) Firmenkern in beiden Betreiber-Blöcken
        def _kern_in_block(p):
            block = _betreiber_block(p)
            return bool(block) and _firma_kern_trifft(firma, _words("\n".join(_ohne_ust(block))))
        if any(_kern_in_block(p) for p in seiten) and any(_kern_in_block(p) for p in belegt_seiten):
            return True
    return False


def _belegt_kontext(cfg, clients, belegt, name, firma, beleg_text):
    """(Impressum-Seiten, Anschrift-Schlüssel) belegter Domains fürs zweite Merkmal."""
    gefundene = []
    for stamm in sorted(belegt):
        gefundene += _impressum_seiten(clients, stamm)[1]
    schluessel = set()
    for adresse in _feeder_adressen(cfg, belegt):
        schluessel |= _anschrift_schluessel(adresse)
    schluessel |= _beleg_merkmale(beleg_text, name, firma)[0]
    return gefundene, schluessel


def _bekannt_neues(cfg, clients, con, activity, text, person, record, schreiben_mails):
    """(neue Mails, geprüfte neue Domains) einer bekannten Partei aus dem Schreiben.

    Schreiben-Mails (A1tt) immer, sonstige neue Mails nur mit Betreff-Stichwort;
    Urheber-Betreff sperrt nie. Neue Domains nur mit Name/Firmenkern im
    Betreiber-Block plus zweitem Merkmal wie im Zusatzweg.
    """
    name, firma = record.get("name") or "", record.get("firma") or ""
    if _urheber_betreff(activity):
        return [], []
    bek_mails, bek_domains, _ = _bekannte_werte(cfg, name, firma, con, clients)
    neu = set(record.get("mails") or []) - set(bek_mails)
    neu_mails = sorted((neu & set(schreiben_mails))
                       | (neu if _auto_schluessel(activity) else set()))
    kandidaten = []
    for dom in [_norm_domain(m.rsplit("@", 1)[1]) for m in neu_mails] \
            + [_norm_domain(d) for d in person.get("domains") or []]:
        if dom and dom not in bek_domains and dom not in kandidaten:
            kandidaten.append(dom)
    if not kandidaten:
        return neu_mails, []
    raus = _ausgeschlossene_menge(cfg, con, _norm_party(record))
    kontext, ok = None, []
    for dom in kandidaten:
        if dom in raus or _is_platform_host(dom) \
                or _domain_verworfen(cfg, clients, dom, con):
            continue
        _, seiten = _impressum_seiten(clients, dom)
        partei = _party(record)
        if not any(_impressum_match_zusatz(p, name, firma) for p in seiten):
            print(f"abmahner-waechter: bekannte Partei {partei}: {dom}"
                  " ohne Namen im Betreiber-Block", file=sys.stderr)
            continue
        if kontext is None:
            kontext = _belegt_kontext(cfg, clients, bek_domains, name, firma, text)
        if not _zusatz_zweitmerkmal(dom, seiten, name, firma, bek_domains, *kontext):
            print(f"abmahner-waechter: bekannte Partei {partei}: {dom}"
                  " ohne zweites Merkmal", file=sys.stderr)
            continue
        ok.append(dom)
    return neu_mails, sorted(ok)


def _ab_partei(stueck, worte):
    """Stück ab dem ersten Parteiwort (Kanzlei-Anschrift davor zählt nicht)."""
    low = (stueck or "").lower()
    pos = None
    for wort in worte or []:
        if len(wort) <= 1:
            continue
        match = re.search(r"(?<![a-zäöüß0-9])" + re.escape(wort) + r"(?![a-zäöüß0-9])", low)
        if match and (pos is None or match.start() < pos):
            pos = match.start()
    return stueck[pos:] if pos is not None else stueck


def _beleg_merkmale(beleg_text, name, firma):
    """(Anschrift-Schlüssel, Telefone) nur aus Beleg-Zeilen mit Name oder Firma.

    Kanzlei-Briefkopf, eigene Anschrift und Aktenzeichen zählen nicht. Im
    Treffer-Satz zählt nur das Stück ab dem Parteinamen (A1kk B7).
    """
    n = [wort for wort in _name_worte(name) if len(wort) > 1]
    fkern = _firma_core_feeder(firma) if firma else ""
    kernworte = (_firma_core(firma).split() + fkern.split()) if firma else []
    anschrift, telefone = set(), set()
    # Satzende nur vor Großbuchstaben und nie nach Initialen („e.K.“, „Max M. Muster“).
    for stueck in re.split(r"\n|(?<!\b[A-ZÄÖÜ])[.!?]+(?=\s+[A-ZÄÖÜ])", beleg_text or ""):
        worte = _words(stueck)
        if not worte:
            continue
        if any(marke in stueck.lower() for marke in WIR_MARKEN):
            continue
        if firma and (_firma_kern_trifft(firma, worte)
                      or (fkern and _firma_kern_trifft(firma, worte, fkern))):
            relevant = _ab_partei(stueck, kernworte)
        elif n and all(wort in set(_person_worte(stueck)) for wort in n):
            relevant = _ab_partei(stueck, n)
        else:
            continue
        anschrift |= _anschrift_schluessel(relevant)
        anschrift |= _plz_ort_schluessel(relevant)
        telefone |= _telefone_im_text(relevant)
    return anschrift, telefone


def _such_anfrage(name, firma, beleg_text="", cfg=None):
    """Websuch-Anfrage: Name plus Firma, PLZ/Ort und Mail-Domain aus dem Schreiben."""
    teile = []
    n, f = (name or "").strip(), (firma or "").strip()
    if n and f:
        if f.lower() in n.lower():
            teile.append(n)
        elif n.lower() in f.lower():
            teile.append(f)
        else:
            teile.extend([n, f])
    elif f:
        teile.append(f)
    elif n:
        teile.append(n)
    for schluessel in sorted(_plz_ort_schluessel(beleg_text))[:2]:
        if schluessel and schluessel not in teile:
            teile.append(schluessel)
    for mail in _mails_im_text(beleg_text):
        dom = _norm_domain(mail.rsplit("@", 1)[1])
        if dom and dom not in FREEMAIL and not _excluded_domain(dom, cfg) \
                and dom not in teile:
            teile.append(dom)
            break
    return " ".join(teile)


def prove_person(cfg, clients, person, con=None, beleg_text="", dry_run=False):
    """Belegte Mails/Domains einer Gemini-Person plus Kandidaten-Nachweis."""
    name, firma = person.get("name") or "", person.get("firma") or ""
    if (not name.strip() and not firma.strip()) or _ist_wir(name, firma):
        return {"name": name, "firma": firma, "mails": [], "domains": [],
                "candidates": [], "bekannt": False}
    norm_partei = _norm_party(person)
    ausgeschlossen = _ausgeschlossene_menge(cfg, con, norm_partei)
    mails = _clean_mails(person.get("mails"), cfg, clients, con)
    bekannt_mails, bekannt_domains, bekannt = _bekannte_werte(cfg, name, firma, con, clients)
    if bekannt:
        mails = sorted(set(mails) | set(bekannt_mails))
        _, domains = _ohne_ausgeschlossene([], bekannt_domains, ausgeschlossen)
        domains = set(domains)
        for mail in mails:
            dom = _norm_domain(mail.rsplit("@", 1)[1])
            if not _domain_verworfen(cfg, clients, dom, con):
                domains.add(dom)
        return {"name": name, "firma": firma, "mails": mails,
                "domains": sorted(domains), "candidates": [], "bekannt": True}
    domains = set()
    for mail in mails:
        dom = _norm_domain(mail.rsplit("@", 1)[1])
        if not _domain_verworfen(cfg, clients, dom, con):
            domains.add(dom)
    hat_freemail = any(m.rsplit("@", 1)[1] in FREEMAIL for m in mails)
    crm_mails, crm_domains = _crm_lead_kontakte(cfg, clients, con, name, firma, mails, domains)
    mails += [m for m in crm_mails if m not in mails]
    domains |= crm_domains
    if hat_freemail:
        return {"name": name, "firma": firma, "mails": mails,
                "domains": sorted(domains), "candidates": [], "bekannt": False}
    candidates = []
    for raw in person.get("domains") or []:
        norm = _norm_domain(raw)
        if (_domain_usable(norm, cfg) and norm not in domains
                and norm not in ausgeschlossen and not _is_platform_host(norm)):
            candidates.append((norm, "Abmahntext"))
    if not domains:
        gesammelt, gesehen_cap = [], {d for d, _ in candidates}
        def nimm(paare):
            for dom, src in paare:
                if len(gesammelt) >= 10:
                    break
                if dom in gesehen_cap or dom in domains or dom in ausgeschlossen:
                    continue
                gesehen_cap.add(dom)
                gesammelt.append((dom, src))
        nimm([(d, q) for d, q in _crm_candidates(clients, name, firma, cfg) if not _is_platform_host(d)])
        if len(gesammelt) < 10:
            nimm([(d, q) for d, q in _feeder_candidates(cfg, name, firma) if not _is_platform_host(d)])
        if len(gesammelt) < 10:
            nimm([(d, q) for d, q in _instantly_candidates(clients, name, firma, cfg) if not _is_platform_host(d)])
        if len(gesammelt) < 10:
            query = _such_anfrage(name, firma, beleg_text, cfg)
            if query:
                paare = []
                for raw in clients.gemini_ground_domains(query) or []:
                    norm = _norm_domain(raw)
                    if _domain_usable(norm, cfg) and not _is_platform_host(norm):
                        paare.append((norm, "Websuche"))
                nimm(paare)
        candidates += gesammelt
        alt_weg, zusatz_domains = True, set()
    else:
        gesehen_cap = {d for d, _ in candidates} | set(domains)
        extra = []
        try:
            zusatz = _feeder_candidates(cfg, name, firma, domains)
        except Exception as err:
            print(f"abmahner-waechter: Feeder-Zusatzsuche übersprungen: {err}", file=sys.stderr)
            zusatz = []
        for dom, src in zusatz:
            if (len(extra) >= 10 or dom in gesehen_cap
                    or dom in ausgeschlossen or _is_platform_host(dom)):
                continue
            gesehen_cap.add(dom)
            extra.append((dom, src))  # A1x: nur Feeder, kein CRM/Instantly/Web
        candidates += extra
        alt_weg, zusatz_domains = False, {d for d, _ in extra}
    seen, checked = set(), []
    belegt = set(domains)
    belegt_cache = None  # (Impressum-Seiten, Feeder-Anschriften) je Partei, einmal abgerufen
    alt = []  # alter Weg: [(domain, quelle, seiten, regel, anschrift, telefone)]
    for domain, quelle in candidates:
        if domain in seen or domain in domains or _is_platform_host(domain):
            continue
        seen.add(domain)
        if _domain_verworfen(cfg, clients, domain, con):
            continue  # eigene oder Rechtsberufs-Domain: nie Beleg, nie Frage
        _, seiten = _impressum_seiten(clients, domain)
        if alt_weg:
            regel = ""
            for seite in seiten:
                regel = _alt_a_regel(seite, name, firma)
                if regel:
                    break
            anschrift, plz, telefone = _alt_merkmale(seiten, name, firma) \
                if regel else (set(), set(), set())
            alt.append((domain, quelle, seiten, regel, anschrift, plz, telefone))
            continue
        elif domain in zusatz_domains:
            treffer = any(_impressum_match_zusatz(page, name, firma) for page in seiten)
            art = "Zusatz"
        else:  # Abmahntext-Domain: streng mit zweitem Merkmal wie die Zusatzsuche
            treffer = any(_alt_a_regel(seite, name, firma) for seite in seiten)
            art = "Abmahntext"
        if not treffer:
            ok = False
        else:
            if belegt_cache is None:
                belegt_cache = _belegt_kontext(cfg, clients, belegt, name, firma, beleg_text)
            ok = _zusatz_zweitmerkmal(domain, seiten, name, firma, belegt, *belegt_cache)
            if not ok:
                print(f"abmahner-waechter: {art}-Verdacht ohne zweites Merkmal: "
                      f"{_norm_party({'name': name, 'firma': firma})} {domain}",
                      file=sys.stderr)
        sinnvoll = ok or any(_impressum_sinnvoll(page, name, firma) for page in seiten)
        checked.append({"domain": domain, "quelle": quelle, "belegt": ok, "sinnvoll": sinnvoll})
        if ok:
            domains.add(domain)
    if alt_weg:
        beleg_a, beleg_t = _beleg_merkmale(beleg_text, name, firma)
        for i, (domain, quelle, seiten, regel, anschrift, plz, telefone) in enumerate(alt):
            ok = bool(regel) and bool(
                (anschrift & beleg_a) or (plz & beleg_a) or (telefone & beleg_t)
                or (not beleg_a and any((anschrift & a) or (telefone & t)
                                        for j, (_, _, _, r, a, _p, t) in enumerate(alt)
                                        if j != i and r)))
            if regel and not ok:
                print("abmahner-waechter: Alt-Verdacht ohne zweites Merkmal: "
                      f"{norm_partei} {domain}", file=sys.stderr)
                if not dry_run:
                    _alt_verdacht_merken(cfg, con, norm_partei, _party(person),
                                         domain, regel)
            sinnvoll = ok or any(_impressum_sinnvoll(page, name, firma) for page in seiten)
            firma_b, ort_b = _block_firma_ort(seiten) if sinnvoll else ("", "")
            checked.append({"domain": domain, "quelle": quelle, "belegt": ok,
                            "sinnvoll": sinnvoll, "firma": firma_b, "ort": ort_b})
            if ok:
                domains.add(domain)
    return {"name": name, "firma": firma, "mails": mails,
            "domains": sorted(domains), "candidates": checked, "bekannt": False}


def _falte(text):
    return (text or "").lower().replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "ss")


def _norm_enum(wert):
    return re.sub(r"[^a-z0-9]+", "_", _falte(wert) if isinstance(wert, str) else "").strip("_")


def _ist_wir(name, firma):
    """Eigene Firma/Mitarbeiter (Bindestrich zählt als Leerzeichen)."""
    text = f"{name or ''} {firma or ''}".lower().replace("-", " ")
    return any(marke in text for marke in WIR_MARKEN)


def _relevant_persons(result):
    persons = []
    for fall in result.get("faelle") or []:
        if not isinstance(fall, dict) or _norm_enum(fall.get("art")) not in RELEVANT_ARTEN:
            continue
        for person in fall.get("personen") or []:
            if not isinstance(person, dict) or _norm_enum(person.get("rolle")) != "abmahner":
                continue
            name = (person.get("name") or "").strip()
            firma = (person.get("firma") or "").strip()
            if (not name and not firma) or _ist_wir(name, firma):
                continue  # wir sind nie Abmahner; Namenlose verworfen
            persons.append(person)
    merged = []
    for person in persons:
        key = ((person.get("name") or "").strip().lower(), (person.get("firma") or "").strip().lower())
        target = next((m for m in merged if m[0] == key), None)
        if target is None:
            merged.append((key, {"name": person.get("name") or "", "firma": person.get("firma") or "",
                                 "mails": list(person.get("mails") or []),
                                 "domains": list(person.get("domains") or [])}))
        else:
            for field in ("mails", "domains"):
                for value in person.get(field) or []:
                    if value not in target[1][field]:
                        target[1][field].append(value)
    return [m[1] for m in merged]


def _party(record):
    return record.get("firma") or record.get("name") or "Unbekannt"


def _host_of(value):
    if not isinstance(value, str) or "@" in value or " " in value.strip():
        return ""
    text = value.strip()
    if "." not in text:
        return ""
    try:
        host = urllib.parse.urlsplit(text if "://" in text else "//" + text).hostname or ""
    except ValueError:
        return ""  # kein Host parsbar → kein Treffer
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _host_match(host, domain):
    if not host or not domain or "." not in host:
        return False
    if _is_platform_host(host):
        return False
    if host == domain:
        return True
    return host.endswith("." + domain)


def _row_strings(*rows):
    out = []
    for row in rows:
        if isinstance(row, dict):
            out.extend(v for v in row.values() if isinstance(v, str))
        elif isinstance(row, str):
            out.append(row)
    return out


def _match_values(strings, mails, domains):
    mailset = {m.lower() for m in mails}
    for text in strings:
        if text.strip().lower() in mailset:
            return ("mail", text.strip().lower())
    for text in strings:
        host = _host_of(text)
        if not host:
            continue
        for domain in domains:
            if _host_match(host, domain):
                return ("domain", domain)
    return None


def find_ac_hits(cfg, mails, domains):
    if not mails and not domains:
        return []
    con = sqlite3.connect(f"file:{cfg['AC_VIDEO_DB']}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT id, short_id, campaign_id, data FROM videos").fetchall()
    finally:
        con.close()
    hits = []
    for vid, short, camp, data in rows:
        try:
            doc = json.loads(data or "{}")
        except ValueError:
            continue  # kaputte Video-Zeile: nur dieser Treffervergleich entfällt
        match = _match_values(_row_strings(doc.get("variables"), doc.get("originalRow")), mails, domains)
        if match:
            hits.append({"system": "ac-video", "campaign": camp, "video": vid, "shortId": short,
                         "reason": match[0], "value": match[1],
                         "link": f"{cfg['AC_VIDEO_PUBLIC_BASE']}/video/{short}",
                         "muxAssetId": doc.get("muxAssetId")})
    return hits


def find_pitchlane_hits(cfg, clients, mails, domains):
    del cfg
    terms = list(dict.fromkeys([*domains, *mails]))
    if not terms:
        return []
    hits, seen = [], set()
    for camp in clients.pitchlane_campaigns() or []:
        cid = (camp.get("id") or camp.get("_id")) if isinstance(camp, dict) else None
        if not cid:
            continue
        for term in terms:
            offset = 0
            while True:
                page = clients.pitchlane_search(cid, term, offset)
                videos = page.get("videos") or []
                for video in videos:
                    vid = video.get("id")
                    if not vid or vid in seen:
                        continue
                    match = _match_values(_row_strings(video.get("variables"), video.get("originalRow"),
                                                       video.get("overrideRow")), mails, domains)
                    if match:
                        seen.add(vid)
                        hits.append({"system": "pitchlane", "campaign": cid, "video": vid,
                                     "shortId": video.get("shortId"), "reason": match[0], "value": match[1],
                                     "status": video.get("renderingStatus"),
                                     "link": video.get("videoUrl") or ""})
                count = page.get("count", len(videos)) or 0
                offset += len(videos)
                if not videos or offset >= count:
                    break
    return hits


PROTOKOLL_FIELDS = ["zeit", "partei", "grund", "wert", "system", "kampagne",
                    "video_id", "short_id", "status", "link"]


def _protokoll_append(state_dir, row):
    path = os.path.join(state_dir, "protokoll.csv")
    new = not os.path.exists(path)
    if not new:
        with open(path, encoding="utf-8", newline="") as handle:
            for existing in csv.DictReader(handle):
                if existing.get("system") == row.get("system") and existing.get("video_id") == row.get("video_id"):
                    return
    with open(path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=PROTOKOLL_FIELDS)
        if new:
            writer.writeheader()
        writer.writerow(row)


def _protokoll_set(state_dir, system, video_id, status):
    path = os.path.join(state_dir, "protokoll.csv")
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if row["system"] == system and row["video_id"] == video_id:
            row["status"] = status
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=PROTOKOLL_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def _ensure_backup(cfg, ctx):
    if ctx.get("backup_done"):
        return
    dest_dir = os.path.join(os.path.dirname(os.path.abspath(cfg["AC_VIDEO_DB"])), "backups")
    os.makedirs(dest_dir, exist_ok=True)
    stamp = _now().strftime("%Y%m%dT%H%M%S")
    dest = os.path.join(dest_dir, f"ac-video-{stamp}-vor-abmahner-auto.sqlite")
    src = sqlite3.connect(f"file:{cfg['AC_VIDEO_DB']}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    ctx["backup_done"] = True


def _ac_delete(cfg, clients, hit):
    if hit.get("muxAssetId"):
        status = clients.mux_delete(hit["muxAssetId"])
        if status not in (204, 404):
            raise StepError("mux", f"Mux-Löschung: HTTP {status}")
    with contextlib.suppress(FileNotFoundError):  # GIF schon weg (Wiederholung): wie Mux-404 Erfolg
        os.remove(os.path.join(cfg["AC_VIDEO_GIF_DIR"], hit["shortId"] + ".gif"))
    con = sqlite3.connect(cfg["AC_VIDEO_DB"])
    try:
        con.execute("DELETE FROM outbox WHERE event_id IN (SELECT id FROM events WHERE video_id=?)", (hit["video"],))
        con.execute("DELETE FROM events WHERE video_id=?", (hit["video"],))
        con.execute("DELETE FROM video_identifiers WHERE video_id=?", (hit["video"],))
        con.execute("DELETE FROM videos WHERE id=?", (hit["video"],))
        con.commit()
    finally:
        con.close()
    head = clients.http_head(f"{cfg['AC_VIDEO_PUBLIC_BASE']}/video/{hit['shortId']}")
    if head != 404:
        raise RuntimeError(f"ac-video-Link liefert HEAD {head} statt 404")


def _crm_kontakt_mails(lead):
    gefunden = []

    def ziehen(obj):
        if not isinstance(obj, dict):
            return
        for key in ("emails", "contact_emails", "email_addresses"):
            wert = obj.get(key)
            if isinstance(wert, str):
                wert = [wert]
            if isinstance(wert, list):
                for eintrag in wert:
                    if isinstance(eintrag, str) and eintrag.strip():
                        gefunden.append(eintrag.strip().lower())
        direkt = obj.get("email")
        if isinstance(direkt, str) and direkt.strip():
            gefunden.append(direkt.strip().lower())

    ziehen(lead)
    kontakte = lead.get("contacts")
    if isinstance(kontakte, list):
        for kontakt in kontakte:
            ziehen(kontakt)
    return gefunden


def _crm_treffer_exakt(lead, mails, domains):
    kontakt = _crm_kontakt_mails(lead)
    if any(m in mails for m in kontakt):
        return True
    if any(_norm_domain(m.rsplit("@", 1)[1]) in domains for m in kontakt if "@" in m):
        return True
    for key in ("url", "website"):
        host = _host_of(lead.get(key) or "")
        if host and host in domains:
            return True
    return False


def _crm_lead_kontakte(cfg, clients, con, name, firma, mails, domains):
    """Kontakt-Mails/Domains des exakten CRM-Leads der Partei (A1uu-3).

    Suche über Name bzw. Mail; exakt heißt Kontakt-Mail, Mail-Domain oder
    Website des Leads trifft die belegten Werte. Domains nur bei Name im
    Betreiber-Block oder belegter Mail-Domain; Freemail nur als Mail, eigene
    Domains nie.
    """
    if clients is None or (not mails and not domains):
        return [], set()
    mailset = {m.lower() for m in mails}
    domainset = set(domains)
    abfragen = []
    for roh in (firma, name):
        if roh:
            sauber = _crm_such_anfrage(roh)
            if sauber and sauber not in abfragen:
                abfragen.append(sauber)
    abfragen += [f'email:"{m}"' for m in mails if f'email:"{m}"' not in abfragen]
    kanzlei = str((cfg or {}).get("KANZLEI_LEAD_ID") or "")
    neu_m, neu_d, gesehen = [], set(), set()
    for abfrage in abfragen:
        try:
            treffer = clients.crm_lead_search(abfrage) or []
        except Exception as err:
            if _error_step(err) == "crm" and "HTTP 400" in str(err):
                continue  # wie _crm_candidates: nur diese Quelle leer
            raise
        for lead in treffer:
            if not isinstance(lead, dict):
                continue
            lid = str(lead.get("id") or "")
            if (lid and lid in gesehen) or (lid and lid == kanzlei):
                continue
            if not _crm_treffer_exakt(lead, mailset, domainset):
                continue
            if lid:
                gesehen.add(lid)
            for mail in _clean_mails(_crm_kontakt_mails(lead), cfg, clients, con):
                if mail not in mails and mail not in neu_m:
                    neu_m.append(mail)
                dom = _norm_domain(mail.rsplit("@", 1)[1])
                if not dom or dom in FREEMAIL or dom in domains or dom in neu_d:
                    continue
                if _domain_verworfen(cfg, clients, dom, con):
                    continue
                seiten = _impressum_seiten(clients, dom)[1]
                if any(_alt_a_regel(seite, name, firma) for seite in seiten):
                    neu_d.add(dom)
    return neu_m, neu_d


def _abmahn_datum(beleg):
    dt = _parse_time(beleg) or _now()
    return dt.strftime("%d.%m.%Y")


def _anwaltsfall_notiz_da(notizen):
    if not isinstance(notizen, list):
        return False
    for eintrag in notizen:
        if isinstance(eintrag, dict):
            text = " ".join(str(eintrag.get(k) or "") for k in ("note", "body_text", "text", "body"))
        else:
            text = str(eintrag or "")
        if "ANWALTSFALL" in text:
            return True
    return False


def _crm_notizen(cfg, clients, activity, mails, domains):
    """Optionale ANWALTSFALL-Notiz je exakt getroffenem Lead (nur wenn Env=1)."""
    kanzlei = str(cfg.get("KANZLEI_LEAD_ID") or "")
    mailset = {m.lower() for m in mails}
    domainset = set(domains)
    abfragen = [f'email:"{m}"' for m in mails]
    abfragen += [f'email:"@{d}"' for d in domains]
    abfragen += list(domains)
    datum = _abmahn_datum(activity.get("date_created"))
    gesehen = set()
    for abfrage in abfragen:
        try:
            treffer = clients.crm_lead_search(abfrage) or []
        except Exception as err:
            if _error_step(err) == "crm":
                raise StepError("crm_sperre", str(err)) from err
            raise
        for lead in treffer:
            if not isinstance(lead, dict):
                continue  # kaputte Lead-Zeile: nur diese Notiz entfällt
            lid = str(lead.get("id") or "")
            if not lid or lid == kanzlei or lid in gesehen:
                continue
            if not _crm_treffer_exakt(lead, mailset, domainset):
                continue
            gesehen.add(lid)
            if not _anwaltsfall_notiz_da(clients.crm_lead_notes(lid)):
                clients.crm_lead_add_note(
                    lid, f"⚖️ ANWALTSFALL – DAUERHAFT AUF BLACKLIST (Abmahnung {datum}, automatisch)")


def _crm_sperren(cfg, clients, activity, record, con=None):
    """Je ein POST /legal_block/ pro Mail/Domain, danach je Wert ein gefilterter GET-Read-back.

    Freemail-Domains und Rolle eigen/recht gehen nie an die Route (gleiche
    Prüfung wie überall); Freemail-Mails als kind=email bleiben erlaubt.
    """
    mails = []
    for raw in record.get("mails") or []:
        mail = str(raw or "").strip().lower()
        if not mail or "@" not in mail or mail in mails:
            continue
        dom = mail.rsplit("@", 1)[1]
        if dom not in FREEMAIL and _domain_verworfen(cfg, clients, dom, con):
            continue
        mails.append(mail)
    domains = []
    for raw in record.get("domains") or []:
        domain = str(raw or "").strip().lower()
        if not domain or domain in domains or domain in FREEMAIL:
            continue
        if _domain_verworfen(cfg, clients, domain, con):
            continue
        domains.append(domain)
    quelle = f"abmahner-waechter {_abmahn_datum(activity.get('date_created'))}"
    gesendet = []
    for mail in mails:
        clients.crm_legal_block("email", mail, quelle)
        gesendet.append(("email", mail))
    for domain in domains:
        clients.crm_legal_block("domain", domain, quelle)
        gesendet.append(("domain", domain))
    for kind, wert in gesendet:
        eintraege = clients.crm_legal_blocks(kind, wert) or []
        if isinstance(eintraege, dict):
            for key in ("data", "items", "entries", "results", "blocks"):
                if isinstance(eintraege.get(key), list):
                    eintraege = eintraege[key]
                    break
            else:
                eintraege = []
        gefunden = any(isinstance(e, dict) and str(e.get("kind") or "") == kind
                       and str(e.get("value") or "").strip().lower() == wert.lower()
                       for e in eintraege)
        if not gefunden:
            raise StepError("crm_sperre", "CRM-Read-back: Wert fehlt")
    if str(cfg.get("CRM_ANWALTSFALL_NOTIZ") or "") == "1" and (mails or domains):
        _crm_notizen(cfg, clients, activity, mails, domains)


def _sperren(cfg, clients, activity, record, con=None):
    raw = json.dumps({"partei": _party(record), "datum": activity.get("date_created")}, ensure_ascii=False)
    suppress = getattr(clients, "agency_suppress", None) or clients.psql_suppress
    for mail in record["mails"]:
        clients.instantly_block(mail)
        suppress("email", mail, raw)
        clients.leadcore_suppress("email", mail)
    for domain in record["domains"]:
        clients.instantly_block(domain)
        suppress("domain", domain, raw)
        clients.leadcore_suppress("domain", domain)
    _crm_sperren(cfg, clients, activity, record, con)


def _sperren_filter(entry, cfg=None, clients=None, con=None):
    mails = _clean_mails(entry.get("mails") if isinstance(entry.get("mails"), list) else [],
                         cfg, clients, con)
    domains = []
    raw_domains = entry.get("domains") if isinstance(entry.get("domains"), list) else []
    for raw in raw_domains:
        domain = _norm_domain(raw)
        if not _domain_verworfen(cfg, clients, domain, con) \
                and not _is_platform_host(domain) and domain not in domains:
            domains.append(domain)
    return mails, domains


def _rohe_werte(entry):
    mails = entry.get("mails") if isinstance(entry.get("mails"), list) else []
    domains = entry.get("domains") if isinstance(entry.get("domains"), list) else []
    return len(mails) + len(domains)


def sperren(cfg, clients, path, dry_run=False):
    """Nachtrag-Sperre aus Datei: {"eindeutig": [...]} oder [...]; Einträge
    wie {"partei": ..., "mails": [...], "domains": [...], "beleg": ...}."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        print("abmahner-waechter: Sperrdatei ungültig", file=sys.stderr)
        return 2
    entries = data.get("eindeutig") if isinstance(data, dict) else data
    if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
        print("abmahner-waechter: Sperrdatei ungültig", file=sys.stderr)
        return 2
    jobs, verworfen = [], 0
    for e in entries:
        mails, domains = _sperren_filter(e, cfg, clients, None)
        verworfen += _rohe_werte(e) - len(mails) - len(domains)
        jobs.append((e.get("partei") or "Unbekannt", e.get("beleg") or "", mails, domains))
    if verworfen:
        print(f"abmahner-waechter: {verworfen} Werte verworfen", file=sys.stderr)
    if dry_run:
        print(json.dumps({"eintraege": len(jobs), "mails": sum(len(m) for _, _, m, _ in jobs),
                          "domains": sum(len(d) for _, _, _, d in jobs)}))
        return 0
    con = open_state(cfg["STATE_DIR"])
    try:
        for partei, beleg, mails, domains in jobs:
            try:
                _sperren(cfg, clients, {"date_created": beleg},
                         {"firma": partei, "name": "", "mails": mails, "domains": domains}, con)
            except Exception as err:
                try:
                    clients.alert(f"Abmahner-Wächter: Nachtrag-Sperre scheiterte bei {partei}: {err}")
                except Exception as alarm_err:  # Alarmfehler nicht still: ins Journal, Exit bleibt 1
                    print(f"abmahner-waechter: Alarm scheiterte: {alarm_err}", file=sys.stderr)
                print(f"abmahner-waechter: Sperre scheiterte bei {partei}", file=sys.stderr)
                return 1
            _bekannt_speichern(con, _norm_party({"firma": partei}), mails, domains, "sperre")
        return 0
    finally:
        con.close()


def known_import(cfg, path, clients=None, con=None):
    """Einmal-Import bekannter Abmahner; Format wie sperren --datei."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        print("abmahner-waechter: Importdatei ungültig", file=sys.stderr)
        return 2
    entries = data.get("eindeutig") if isinstance(data, dict) else data
    if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
        print("abmahner-waechter: Importdatei ungültig", file=sys.stderr)
        return 2
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        count, verworfen = 0, 0
        for entry in entries:
            partei = entry.get("partei") or "Unbekannt"
            mails, domains = _sperren_filter(entry, cfg, clients, conn)
            verworfen += _rohe_werte(entry) - len(mails) - len(domains)
            if not mails and not domains:
                continue
            _bekannt_speichern(conn, _norm_party({"firma": partei}), mails, domains, "import")
            count += 1
    finally:
        if con is None:
            conn.close()
    if verworfen:
        print(f"abmahner-waechter: {verworfen} Werte verworfen", file=sys.stderr)
    print(json.dumps({"parteien": count}))
    return 0


def _alerted(con, key):
    return con.execute("SELECT 1 FROM alerted_cases WHERE case_key=?", (key,)).fetchone() is not None


def _mark_alerted(con, key):
    con.execute("INSERT OR IGNORE INTO alerted_cases(case_key,alerted_at) VALUES(?,?)", (key, _iso(_now())))
    con.commit()


def _processed(con, activity_id):
    if not activity_id:
        return False
    return con.execute("SELECT 1 FROM processed_activities WHERE activity_id=?",
                       (activity_id,)).fetchone() is not None


def _mark_processed(con, activity_id):
    if not activity_id:
        return
    con.execute("INSERT OR IGNORE INTO processed_activities(activity_id,processed_at) VALUES(?,?)",
                (activity_id, _iso(_now())))
    con.commit()


def _ist_gmail_id(activity_id):
    return isinstance(activity_id, str) and activity_id.startswith("gmail:")


def _betreff_norm(subject):
    return re.sub(r"\s+", " ", _betreff_kern(subject or "").lower()).strip()


def _nachricht_id(activity):
    for key in ("message_id", "message-id", "Message-ID", "rfc822_message_id"):
        wert = activity.get(key)
        if isinstance(wert, str) and wert.strip():
            return wert.strip().lower()
    headers = activity.get("headers")
    if isinstance(headers, dict):
        for key, wert in headers.items():
            if str(key).lower() == "message-id" and isinstance(wert, str) and wert.strip():
                return wert.strip().lower()
    return ""


def _doppelt_verarbeitet(con, activity):
    """True, wenn derselbe Inhalt schon auf der anderen Seite (CRM/Gmail) verarbeitet ist."""
    fremd = "crm" if _ist_gmail_id(activity.get("id")) else "gmail"
    mid = _nachricht_id(activity)
    if mid and _processed(con, f"{fremd}-mid:{mid}"):
        return True
    norm = _betreff_norm(activity.get("subject"))
    dt = _parse_time(activity.get("date_created"))
    if norm and dt:
        tag = dt.astimezone(timezone.utc).date()
        for delta in (-1, 0, 1):
            if _processed(con, f"{fremd}-sub:{norm}|{(tag + timedelta(days=delta)).isoformat()}"):
                return True
    return False


def _mark_verarbeitet(con, activity):
    """ID plus Gegen-Schlüssel (Betreff/Tag, Message-ID) für den CRM/Gmail-Abgleich."""
    _mark_processed(con, activity.get("id"))
    richtung = "gmail" if _ist_gmail_id(activity.get("id")) else "crm"
    norm = _betreff_norm(activity.get("subject"))
    dt = _parse_time(activity.get("date_created"))
    if norm and dt:
        _mark_processed(con, f"{richtung}-sub:{norm}|{dt.astimezone(timezone.utc).date().isoformat()}")
    mid = _nachricht_id(activity)
    if mid:
        _mark_processed(con, f"{richtung}-mid:{mid}")


def _stand_merken_gmail(gmail_stand, activity):
    """Gmail-Datum je Postfach merken (letzter = jüngster, die Liste ist sortiert)."""
    teile = (activity.get("id") or "").split(":")
    box = teile[1] if len(teile) > 2 else ""
    if not box:
        return
    datum = activity.get("date_created")
    alt = gmail_stand.get(box, (None, None))[1]
    gmail_stand[box] = (datum, _parse_time(datum) or alt)


def _gmail_wiedervorlage(con, box):
    """Nochmals zu holende Gmail-IDs des Postfachs (meta, JSON-Liste)."""
    try:
        roh = json.loads(_meta_get(con, f"gmail_wiedervorlage_{box}") or "[]")
    except (ValueError, TypeError):
        return []
    return [m for m in roh if isinstance(m, str) and m] if isinstance(roh, list) else []


def _gmail_cursor_vor(con, box, quelle_iso, stand):
    """Gmail-Cursor vorrücken (nie zurück, nie in die Zukunft, nie über die Wiedervorlage)."""
    if _gmail_wiedervorlage(con, box):
        # Übersprungene stehen noch aus: Suchfenster halten, nächster Tick holt erneut.
        if _meta_get(con, f"gmail_cursor_{box}") is None and quelle_iso is not None:
            _meta_set(con, f"gmail_cursor_{box}", quelle_iso)
        return
    quelle_dt = _parse_time(quelle_iso)
    datum, dt = stand or (None, None)
    neu, neu_dt = (datum, dt) if dt and (quelle_dt is None or dt > quelle_dt) else (quelle_iso, quelle_dt)
    if neu_dt and neu_dt > _now():
        neu, neu_dt = _iso(_now()), _now()
    if neu is None:
        return
    alt = _meta_get(con, f"gmail_cursor_{box}")
    alt_dt = _parse_time(alt) if alt else None
    if alt is None or (neu_dt and (alt_dt is None or neu_dt > alt_dt)):
        _meta_set(con, f"gmail_cursor_{box}", neu)


def _failure_count(con, activity_id):
    row = con.execute("SELECT count FROM activity_failures WHERE activity_id=?", (activity_id,)).fetchone()
    return row[0] if row else 0


def _failure_bump(con, activity_id, count, step):
    con.execute("INSERT INTO activity_failures(activity_id,count,last_step,last_at) VALUES(?,?,?,?) ON CONFLICT(activity_id) DO UPDATE SET count=excluded.count, last_step=excluded.last_step, last_at=excluded.last_at",
                (activity_id, count, step, _iso(_now())))
    con.commit()


def _throttled_alert(con, clients, kind, text):
    row = con.execute("SELECT last_at FROM alert_throttle WHERE kind=?", (kind,)).fetchone()
    now = int(_now().timestamp())
    if row and now - row[0] < ALERT_THROTTLE.total_seconds():
        return
    clients.alert(text)
    con.execute("INSERT INTO alert_throttle(kind,last_at) VALUES(?,?) ON CONFLICT(kind) DO UPDATE SET last_at=excluded.last_at", (kind, now))
    con.commit()


def _norm_party(record):
    raw = record.get("firma") or record.get("name") or ""
    return " ".join(_bekannt_tokens(raw)) or "unbekannt"


def _error_step(err):
    step = getattr(err, "step", None)
    if isinstance(step, str) and step:
        return step
    msg = str(err).lower()
    if "crm" in msg or "feeder" in msg or "close" in msg:
        return "crm"
    if "gemini" in msg:
        return "gemini"
    if "instantly" in msg:
        return "instantly"
    if "leadcore" in msg:
        return "leadcore"
    if "agentur" in msg or "psql" in msg or "suppress" in msg or "supabase" in msg:
        return "agency_db"
    if "pitchlane" in msg:
        return "pitchlane_search"
    if "mux" in msg:
        return "mux"
    if "head" in msg:
        return "head"
    if "ac-video" in msg or "backup" in msg or "gif" in msg or "protokoll" in msg:
        return "ac_delete"
    if isinstance(err, sqlite3.Error):
        return "ac_delete"
    if isinstance(err, OSError) and not isinstance(err, (TimeoutError, ConnectionError, urllib.error.URLError)):
        return "ac_delete"
    return "unbekannt"


def _kanzlei_link(cfg, activity_id=None):
    base = cfg["KANZLEI_LEAD_URL"]
    if activity_id:
        return f"{base}#activity-{activity_id}"
    return base


def _frage_link(cfg, activity_id):
    """Fragen-Link: Gmail-Nachricht oder Kanzlei-Aktivität."""
    if _ist_gmail_id(activity_id):
        teile = activity_id.split(":", 2)
        if len(teile) == 3 and teile[1] and teile[2]:
            box = urllib.parse.quote(teile[1], safe="")
            mid = urllib.parse.quote(teile[2], safe="")
            return f"https://mail.google.com/mail/u/{box}@agentur-consulting.de/#all/{mid}"
    return _kanzlei_link(cfg, activity_id)


def _kandidat_label(domain, kandidat):
    """Domain mit Firma und Ort aus dem Betreiber-Block, soweit bekannt."""
    firma = ((kandidat or {}).get("firma") or "").strip()
    ort = ((kandidat or {}).get("ort") or "").strip()
    if firma and ort:
        return f"{domain} ({firma}, {ort})"
    if firma:
        return f"{domain} ({firma})"
    if ort:
        return f"{domain} ({ort})"
    return domain


def _unklar_text(cfg, records, activity_id=None):
    parteien = ", ".join(_party(r) for r in records) or "Unbekannt"
    labels = []
    for r in records:
        for c in (r.get("candidates") or []):
            if c.get("sinnvoll") and c["domain"] not in [d for d, _ in labels]:
                labels.append((c["domain"], _kandidat_label(c["domain"], c)))
                if len(labels) >= 3:
                    break
        if len(labels) >= 3:
            break
    texte = [label for _, label in labels]
    kopf = f"Neue Abmahnung von {parteien}: Ich finde keine eindeutige Website. "
    link = _frage_link(cfg, activity_id)
    if len(texte) == 1:
        return kopf + (f"Bitte prüfe, ob {texte[0]} zu {parteien} gehört, "
                       f"und antworte im Chat mit Ja oder Nein: {link}")
    if texte:
        return kopf + (f"Bitte prüfe, ob eine dieser Websites: {', '.join(texte)} "
                       f"zu {parteien} gehört, und antworte im Chat mit Ja oder Nein: {link}")
    return kopf + f"Bitte nenne mir die Website von {parteien}: {link}"


def _gift_text(cfg, activity):
    dt = _parse_time(activity.get("date_created"))
    datum = dt.strftime("%d.%m.%Y") if dt else str(activity.get("date_created") or "?")
    betreff = str(activity.get("subject") or "").strip()[:60]
    wann = f"vom {datum} („{betreff}“)" if betreff else f"vom {datum}"
    return (f"Eine Nachricht der Kanzlei {wann} konnte ich nicht auswerten. "
            f"Bitte prüfe, ob darin eine neue Abmahnung steht: "
            f"{_frage_link(cfg, activity.get('id'))}")


_STICHWORTE_GEMEINSAM = ["abmahn", "spam", "zustellung einer nachricht",
                           "rechtsanwaltliche vertretung"]
ZWEI_SCHLUESSEL_RE = re.compile("|".join(_STICHWORTE_GEMEINSAM + [
    "unterlass", r"unzulassig\w* (e-mail-)?werbung", r"werbe-?e-?mail",
    "zedent", "entschadigung wegen", "sperrliste", "werbewiderspruch"]))
RUECKFALL_STOPP_RE = re.compile("ruckforderung|rueckforderung|forderung|mahnbescheid|"
                                "rechnung|zahlung|vergleich|insolvenz|trustpilot")
_BETREFF_PRAEFIX_RE = re.compile(r"^(?:\s*(?:aw|wg|re|fwd)\s*:|\s*!\s*eilt\s*!)+", re.I)
_URHEBER_RE = re.compile("geschutzter materialien|urheberrecht|bildrechte|lizenz")


def _zwei_schluessel(text):
    """Zweiter Schlüssel: Stichwort im (gefalteten) Aktivitätstext."""
    return ZWEI_SCHLUESSEL_RE.search(_falte(text)) is not None


def _betreff_kern(subject):
    """Betreff ohne AW:/WG:/Re:/Fwd:-Ketten."""
    return _BETREFF_PRAEFIX_RE.sub("", str(subject or "")).strip()


_BETREFF_FIRMA_RE = re.compile(
    r"((?:[A-ZÄÖÜ][\wäöüß\-]*|&)(?:\s+(?:[A-ZÄÖÜ][\wäöüß\-]*|&)){0,4}"
    r"\s+(?i:GmbH|UG|e\.K\.?|EK|GbR|OHG|KG|AG))(?![\wäöüß])")


def _firma_im_betreff(subject):
    """Firmenname mit Rechtsform aus dem Betreff (erste nicht-eigene)."""
    for treffer in _BETREFF_FIRMA_RE.finditer(subject or ""):
        kandidat = treffer.group(1)
        if kandidat and not _ist_wir("", kandidat):
            return kandidat
    return ""


BETREFF_PARTEI_RE = re.compile(
    r"^[^,]+,\s*Heeg\s+Consulting\s+GmbH\s*\./\.\s*([^,]+?),\s*(.+)$", re.I)
KANZLEI_BETREFF_RE = re.compile(
    r"^[^,]+,\s*Heeg\s+Consulting\s+GmbH\s*\./\.\s*(.+)$", re.I)
KANZLEI_ABMAHN_RE = re.compile(
    r"Unterlassung|Abmahnung|\bUWG\b|Werbe[\s\-]*E?[\s\-]*Mail|Schadensersatz"
    r"|\bDSGVO\b|Art(?:ikel)?\.?\s*82", re.I)
BETREFF_REST_STOPP = frozenset({"unterlassung", "u", "a", "ua", "u.a", "wg", "wegen",
                                "forderung"})
_NAME_ORT = frozenset({"berlin", "hamburg", "muenchen", "koeln", "frankfurt"})
_NAME_FIRMA_EXTRA_RE = re.compile(r"\b(ltd|limited|mbh)\b", re.I)


def _name_drehen(roh):
    """„Nachname, Vornamen Rest“ → „Vornamen Nachname“, sonst Teil vor dem Komma.

    Vornamen: 1–3 Wörter, nur Buchstaben/Bindestrich. Firma, Ort oder
    Anschrift nach dem Komma: nicht drehen.
    """
    s = (roh or "").strip()
    if "," not in s:
        return s
    nachname, _, rest = s.partition(",")
    nachname = nachname.strip()
    if len(nachname) < 2 or any(ch.isdigit() for ch in nachname):
        return nachname
    low = nachname.lower()
    if not (low.startswith(("von ", "van ", "de ", "der ")) or nachname[:1].isupper()):
        return nachname
    if LEGAL_FORMS.search(nachname) or _NAME_FIRMA_EXTRA_RE.search(nachname) \
            or _ist_firmenname(nachname):
        return nachname
    vornamen = []
    for wort in rest.split(",", 1)[0].split():
        sauber = wort.strip(".,;:!?()\"'“”„")
        klein = sauber.lower()
        if not klein:
            continue
        if klein in BETREFF_REST_STOPP or klein.startswith(("unterlass", "forderung")) \
                or any(ch.isdigit() for ch in klein) or _falte(klein) in _NAME_ORT:
            break
        vornamen.append(sauber)
    if not 1 <= len(vornamen) <= 3:
        return nachname
    for wort in vornamen:
        if len(wort) < 2 or not wort[:1].isupper() \
                or not all(ch.isalpha() or ch == "-" for ch in wort):
            return nachname
    return f"{' '.join(vornamen)} {nachname}"


def _partei_aus_betreff(subject):
    """Gegner aus Kanzlei-Betreff „AZ, Heeg Consulting GmbH ./. Nach, Vor Rest“."""
    treffer = BETREFF_PARTEI_RE.match(_betreff_kern(subject))
    if not treffer:
        return ""
    nachname = treffer.group(1).strip()
    rest = treffer.group(2).strip()
    gedreht = _name_drehen(f"{nachname}, {rest}")
    if gedreht != nachname:
        return gedreht
    if LEGAL_FORMS.search(nachname) or _NAME_FIRMA_EXTRA_RE.search(nachname) \
            or _ist_firmenname(nachname):
        return nachname
    return ""


def _kanzlei_ohne_abmahnung(subject, text):
    """True bei Kanzlei-Betreff ohne Abmahn-Merkmal (Forderung, Behörde …)."""
    if not KANZLEI_BETREFF_RE.match(_betreff_kern(subject)):
        return False
    return KANZLEI_ABMAHN_RE.search(f"{subject or ''}\n{text or ''}") is None


BEHOERDEN_BETREFF_RE = re.compile(
    r"beho?rde|finanzamt|\bamt\b|gericht(?!lich)|fernmelde|republik")


def _behoerden_betreff(subject):
    """True bei Behörde im Betreffkern (immer ignorieren, auch mit Abmahn-Merkmal)."""
    return BEHOERDEN_BETREFF_RE.search(_falte(_betreff_kern(subject))) is not None


def _betreff_firma_anwenden(subject, persons):
    """Betreff-Firmenname ersetzt Geminis Kurzform derselben Firma (Beleg und Schlüssel)."""
    firma = _firma_im_betreff(subject)
    if not firma:
        return
    voll = set(_firma_core(firma).split())
    for person in persons:
        kurz = set(_firma_core(person.get("firma")).split())
        if kurz and kurz <= voll:
            person["firma"] = firma


def _eigene_absender_domain(domain, cfg=None, clients=None, con=None):
    """True für unsere Sende-Domains (Stand, feste Listen, sonst Heuristik)."""
    d = (domain or "").strip().lower()
    if not d:
        return False
    feste = _own_set(cfg) | _sender_env(cfg)
    if d in feste or any(d.endswith("." + s) for s in feste):
        return True
    stand, hat = _sender_stand(cfg, clients, con)
    if d in stand or any(d.endswith("." + s) for s in stand):
        return True
    if hat:
        return False  # mit Instantly-Stand keine Heuristik mehr
    norm = re.sub(r"[^a-z0-9]+", " ", d)
    # shortcut: Heuristik statt vollständiger Absenderliste (wächst laufend);
    # bei Treffer auf Gegner-Domain Exact-Liste OWN_SENDER_DOMAINS pflegen.
    return "heeg" in norm.split() or "agentur consulting" in norm \
        or "agenturconsulting" in norm.replace(" ", "")


def _absender_im_satz(text, pos):
    """True, wenn vor pos im selben Satz eine Absenderangabe steht."""
    anfang = max([text.rfind(c, 0, pos) for c in ".!?\n"]) + 1
    seg = text[anfang:pos].lower()
    return "absender" in seg or "von der adresse" in seg or "von:" in seg


def _schreiben_mails(text, cfg=None, clients=None, con=None):
    """Belegte Mails aus dem Schreiben als [(mail, name|None)] (ohne Absenderadressen)."""
    text = text or ""
    gefunden = []

    def nimm(pos, mail, name=None):
        mail = mail.lower()
        if any(mail == m for m, _ in gefunden):
            return
        if _absender_im_satz(text, pos):
            return  # Absenderadresse im selben Satz genannt: nie Beleg
        if _eigene_absender_domain(mail.rsplit("@", 1)[1], cfg, clients, con):
            return
        gefunden.append((mail, name))

    for muster in (SCHREIBEN_AN_DIE_RE, SCHREIBEN_AN_MEINE_RE):
        for treffer in muster.finditer(text):
            nimm(treffer.start(1), treffer.group(1))
    for treffer in SCHREIBEN_SIGNATUR_RE.finditer(text):
        name, mail, strasse = treffer.group(1), treffer.group(2), treffer.group(3)
        zeilen = [z.strip().rstrip(",").strip() for z in name.splitlines()]
        name = next((z for z in reversed(zeilen) if z), name.strip())
        if not any(ch.isdigit() for ch in strasse):
            continue  # Straße ohne Hausnummer: keine Unterschrift
        worte = [t for t in _words(name) if len(t) > 1 and t not in TITLE_TOKENS]
        if len(worte) < 2:
            continue  # Name zu kurz
        nimm(treffer.start(2), mail, name)
    return gefunden


def _schreiben_mails_anwenden(text, persons, cfg=None, clients=None, con=None):
    """Schreiben-Mails an die Partei hängen (Unterschrift nur bei Namensmatch)."""
    belege = _schreiben_mails(text, cfg, clients, con)
    if not belege or not persons:
        return
    for mail, name in belege:
        if name:
            schluessel = _bekannt_tokens(name)
            ziele = [p for p in persons
                     if schluessel and schluessel == _bekannt_tokens(p.get("name") or "")]
            if not ziele and len(persons) == 1:
                ziele = persons
        else:
            ziele = persons if len(persons) == 1 else []
        for ziel in ziele:
            if mail not in (ziel.get("mails") or []):
                ziel.setdefault("mails", []).append(mail)


MANDANT_RE = re.compile(r"(?im)^[^\n]*\bMandant(?:in)?\s*:\s*([^\n]+)")
MANDANT_AUFTRAG_RE = re.compile(
    r"(?i)im\s+Auftrag\s+und\s+Namen\s+unseres\s+Mandanten\s*,\s*([^\n]+)")
MANDANT_VERTRETUNG_RE = re.compile(
    r"(?i)Rechtsanwaltliche\s+Vertretung\s*:\s*(.+?)\s*\./\.")


def _mandant_sauber(roh):
    """Mandantenname aus dem Textfund oder "" (zu kurz, Kanzlei, wir)."""
    s = (roh or "").strip().rstrip(".").strip()
    if " ./. " in s:
        s = s.split(" ./. ", 1)[0].strip()
    s = _name_drehen(s)  # Kommaform drehen, sonst Teil vor dem Komma
    s = s.rstrip(".").strip()
    if not s or len(s) > 80:
        return ""
    if RECHTSBERUF_RE.search(_falte(s)) or _ist_wir(s, s):
        return ""
    if len([t for t in _words(s) if len(t) > 1 and t not in TITLE_TOKENS]) < 2 \
            and not LEGAL_FORMS.search(s):
        return ""
    return s


def _mandant_aus_text(text):
    """Mandant aus Mandant:/Auftrag/Vertretung oder ""."""
    for muster in (MANDANT_VERTRETUNG_RE, MANDANT_AUFTRAG_RE, MANDANT_RE):
        treffer = muster.search(text or "")
        if treffer:
            sauber = _mandant_sauber(treffer.group(1))
            if sauber:
                return sauber
    return ""


def _ist_kanzlei_person(person):
    """True, wenn die Auswertungs-Partei eine Kanzlei ist (nie sperren/fragen)."""
    name = person.get("name") or ""
    firma = person.get("firma") or ""
    gefaltet = _falte(f"{name} {firma}")
    if RECHTSBERUF_RE.search(gefaltet) or "rechtsanwaltsgesellschaft" in gefaltet:
        return True
    for feld in (name.strip().lower(), firma.strip().lower()):
        if feld.startswith("datenschutz ") or feld.startswith("datenschutz:"):
            return True
    for raw in list(person.get("mails") or []) + list(person.get("domains") or []):
        dom = _norm_domain(raw.rsplit("@", 1)[1] if "@" in str(raw) else raw)
        if dom and any(dom == d or dom.endswith("." + d) for d in EXCLUDED_DOMAINS):
            return True
    return False


def _kanzlei_ersetzen(persons, text):
    """Kanzlei-Parteien durch den Mandanten ersetzen, sonst streichen."""
    out = []
    for p in persons:
        if not _ist_kanzlei_person(p):
            out.append(p)
            continue
        mandant = _mandant_aus_text(text)
        if not mandant:
            continue
        if LEGAL_FORMS.search(mandant):
            out.append({"name": "", "firma": mandant, "mails": [], "domains": []})
        else:
            out.append({"name": mandant, "firma": "", "mails": [], "domains": []})
    return out


KANZLEI_AZ_RE = re.compile(r"CY-\d+", re.I)


def _kanzlei_vorlage(activity, text):
    """Kanzlei-Absender plus Vorlage-Merkmal (Mandant/Vertretung/Auftrag/CY-AZ)?"""
    if not _kanzlei_absender((activity or {}).get("from")):
        return False
    return bool(_mandant_aus_text(text)) or bool(KANZLEI_AZ_RE.search(text or ""))


def _mandant_voran(persons, mandant):
    """Feste Regel: Mandant steht als Partei vorn; gleiche Partei nur einmal."""
    neu = {"name": "", "firma": mandant, "mails": [], "domains": []} \
        if LEGAL_FORMS.search(mandant) else \
        {"name": mandant, "firma": "", "mails": [], "domains": []}
    if any(_norm_party(p) == _norm_party(neu) for p in persons):
        return persons
    return [neu] + persons


def _urheber_betreff(activity):
    """True bei Urheber-Hinweis im Betreffkern (sperrt nie)."""
    kern = _falte(_betreff_kern(activity.get("subject")))
    return _URHEBER_RE.search(kern) is not None


def _auto_schluessel(activity):
    """Auto-Sperre nur bei Stichwort im Betreffkern; Urheber-Hinweis nie."""
    if _urheber_betreff(activity):
        return False
    kern = _falte(_betreff_kern(activity.get("subject")))
    return ZWEI_SCHLUESSEL_RE.search(kern) is not None


def _braucht_website_frage(record, schreiben_mails):
    """Sofort gesperrte Schreiben-Mail-Partei mit unklarer Website (A1uu-2)."""
    if record.get("bekannt") or not (schreiben_mails & set(record.get("mails") or [])):
        return False
    return any(c.get("sinnvoll") and not c.get("belegt")
               for c in record.get("candidates") or [])


def _nachname_im_betreff(tokens, zeilen):
    """True, wenn ein Betreff-Wort genau ein bekannter Personen-Nachname ist (≥4, eindeutig)."""
    stop = FIRMENWORTE | set(_bekannt_tokens("Heeg Consulting GmbH"))
    schluessel = [(k, m, d) for k, m, d, _n in _bekannt_schluessel(zeilen)
                  if len(k) >= 2 and not (set(k) & LEGAL_TOKENS) and k[-1] not in FIRMENWORTE]
    for wort in set(tokens):
        if len(wort) < 4 or wort in stop:
            continue
        parteien = {(m, d) for k, m, d in schluessel if k[-1] == wort}
        if len(parteien) == 1:
            return True
    return False


def _bekannte_partei_im_betreff(cfg, betreff, con=None):
    """True, wenn genau eine bekannte Partei zum Betreff passt (a/b-Abgleich, Nachname)."""
    if cfg is None:
        return False
    tokens = _bekannt_tokens(betreff)
    if not tokens:
        return False
    conn = con if con is not None else open_state(cfg["STATE_DIR"])
    try:
        zeilen = conn.execute("SELECT norm_partei, mails_json, domains_json FROM known_parties").fetchall()
    finally:
        if con is None:
            conn.close()
    return bool(_bekannt_treffer(tokens, zeilen)) or _nachname_im_betreff(tokens, zeilen)


def _rueckfall_anlass(activity, cfg=None, con=None, voll_text=None, vorlage=False):
    """Frage nur bei Stichwort, ohne Stoppwort und ohne bekannte Partei."""
    if not (vorlage or _zwei_schluessel(voll_text if voll_text is not None else activity_text(activity))):
        return False
    betreff = _falte(str(activity.get("subject") or ""))
    if RUECKFALL_STOPP_RE.search(betreff):
        return False
    return not _bekannte_partei_im_betreff(cfg, str(activity.get("subject") or ""), con)


def _rueckfall_text(cfg, activity):
    dt = _parse_time(activity.get("date_created"))
    datum = dt.strftime("%d.%m.%Y") if dt else str(activity.get("date_created") or "?")
    betreff = str(activity.get("subject") or "").strip()
    return (f"In einer Nachricht der Kanzlei vom {datum} („{betreff}“) könnte eine Abmahnung stehen, "
            f"ich finde aber keinen Abmahner. Bitte prüfe sie und nenne mir Name und Website: "
            f"{_frage_link(cfg, activity.get('id'))}")


def _sperre_fehlt_text(partei):
    return (f"Abmahner {partei} ist erkannt, aber noch nicht überall gesperrt. "
            "Bitte schreib im Master-Chat: „Abmahner-Sperre prüfen“.")


def _pending_put(con, tabelle, partei, mails, domains, beleg, activity_id):
    con.execute(f"INSERT OR IGNORE INTO {tabelle}"
                "(partei, mails_json, domains_json, beleg, activity_id, first_at, attempts)"
                " VALUES(?,?,?,?,?,?,0)",
                (partei, json.dumps(mails), json.dumps(domains), beleg,
                 activity_id, _iso(_now())))
    con.commit()


def _pending_fail(con, tabelle, partei, activity_id, err):
    con.execute(f"UPDATE {tabelle} SET attempts=attempts+1, last_error=? WHERE partei=? AND activity_id=?",
                (str(err)[:200], partei, activity_id))
    con.commit()


def _pending_done(con, tabelle, partei, activity_id):
    con.execute(f"DELETE FROM {tabelle} WHERE partei=? AND activity_id=?", (partei, activity_id))
    con.commit()


def _ausstand(con, clients, tabelle, partei, activity_id, err, aktion, drossel):
    _pending_fail(con, tabelle, partei, activity_id, err)
    print(f"Abmahner-Wächter: {_error_step(err)}: {aktion} {partei} ausstehend: {err}",
          file=sys.stderr)
    _throttled_alert(con, clients, drossel,
                     f"Abmahner-Wächter: {aktion} {partei} ausstehend: {err}")


def _video_suchen(cfg, clients, record):
    return (find_ac_hits(cfg, record["mails"], record["domains"]),
            find_pitchlane_hits(cfg, clients, record["mails"], record["domains"]))


def _video_ausfuehren(cfg, clients, con, ctx, record, ac_hits, pl_hits):
    zweit = record.get("zweit") or {}

    def grund(hit):
        d = zweit.get(hit["value"])
        return f"Zweitdomain von {d}" if d else hit["reason"]

    for hit in ac_hits:
        _protokoll_append(cfg["STATE_DIR"], {"zeit": _iso(_now()), "partei": _party(record),
                                             "grund": grund(hit), "wert": hit["value"], "system": "ac-video",
                                             "kampagne": hit["campaign"], "video_id": hit["video"],
                                             "short_id": hit["shortId"], "status": "beauftragt",
                                             "link": hit["link"]})
        _ensure_backup(cfg, ctx)
        _ac_delete(cfg, clients, hit)
        _protokoll_set(cfg["STATE_DIR"], "ac-video", hit["video"], "gelöscht")
    for hit in pl_hits:
        _protokoll_append(cfg["STATE_DIR"], {"zeit": _iso(_now()), "partei": _party(record),
                                             "grund": grund(hit), "wert": hit["value"], "system": "pitchlane",
                                             "kampagne": hit["campaign"], "video_id": hit["video"],
                                             "short_id": hit["shortId"] or "", "status": "beauftragt",
                                             "link": hit["link"]})
        con.execute("""INSERT OR IGNORE INTO pitchlane_queue
            (video,campaign,short_id,party,reason,value,status,created_at,video_url)
            VALUES(?,?,?,?,?,?,'open',?,?)""",
                    (hit["video"], hit["campaign"], hit["shortId"], _party(record),
                     grund(hit), hit["value"], _iso(_now()), hit["link"] or None))
    con.commit()


def _video_phase(cfg, clients, con, ctx, record):
    ac_hits, pl_hits = _video_suchen(cfg, clients, record)
    _video_ausfuehren(cfg, clients, con, ctx, record, ac_hits, pl_hits)
    return ac_hits, pl_hits


def _drain_pending_blocks(cfg, clients, con):
    rows = con.execute("SELECT partei, mails_json, domains_json, beleg, activity_id, first_at"
                       " FROM pending_blocks ORDER BY first_at").fetchall()
    for partei, mails_json, domains_json, beleg, activity_id, first_at in rows:
        record = {"firma": partei, "name": "", "mails": json.loads(mails_json),
                  "domains": json.loads(domains_json)}
        try:
            _sperren(cfg, clients, {"date_created": beleg}, record, con)
        except Exception as err:
            _ausstand(con, clients, "pending_blocks", partei, activity_id, err,
                      "Sperre", "pending_block")
            first = _parse_time(first_at)
            if first is not None and _now() - first > timedelta(hours=2):
                clients.alert(_sperre_fehlt_text(partei), handlung=True)
            continue
        _bekannt_speichern(con, _norm_party(record),
                           record["mails"], record["domains"], "sperre")
        con.execute("INSERT OR IGNORE INTO pending_video_search"
                    "(partei, mails_json, domains_json, beleg, activity_id, first_at, attempts)"
                    " VALUES(?,?,?,?,?,?,0)",
                    (partei, mails_json, domains_json, beleg, activity_id, first_at))
        con.commit()
        _pending_done(con, "pending_blocks", partei, activity_id)


def _drain_pending_video(cfg, clients, con, ctx):
    rows = con.execute("SELECT partei, mails_json, domains_json, beleg, activity_id"
                       " FROM pending_video_search ORDER BY first_at").fetchall()
    for partei, mails_json, domains_json, beleg, activity_id in rows:
        del beleg
        record = {"firma": partei, "name": "", "mails": json.loads(mails_json),
                  "domains": json.loads(domains_json)}
        try:
            _video_phase(cfg, clients, con, ctx, record)
        except Exception as err:
            _ausstand(con, clients, "pending_video_search", partei, activity_id, err,
                      "Video-Suche", "pending_video")
            continue
        _pending_done(con, "pending_video_search", partei, activity_id)


def _frage_faellig(con, key):
    row = con.execute("SELECT last_at FROM unklar_fragen WHERE party_key=?", (key,)).fetchone()
    if not row:
        return True
    last = _parse_time(row[0])
    return last is None or _now() - last > timedelta(hours=24)


def _frage_stellen(con, clients, keys, text):
    stamp = _iso(_now())
    for key in keys:
        con.execute("INSERT INTO unklar_fragen(party_key,text,first_at,last_at) VALUES(?,?,?,?)"
                    " ON CONFLICT(party_key) DO UPDATE SET text=excluded.text, last_at=excluded.last_at",
                    (key, text, stamp, stamp))
    con.commit()
    try:
        clients.alert(text, handlung=True)
    except Exception as err:
        alt = _iso(_now() - timedelta(hours=25))
        for key in keys:
            con.execute("UPDATE unklar_fragen SET last_at=? WHERE party_key=?", (alt, key))
        con.commit()
        print(f"abmahner-waechter: Frage-Versand scheiterte, bleibt offen: {err}", file=sys.stderr)


def _drain_unklar_fragen(clients, con):
    rows = con.execute("SELECT party_key, text, last_at FROM unklar_fragen ORDER BY last_at").fetchall()
    seen, failed = set(), set()
    for key, text, last_at in rows:
        if text in failed:
            continue
        last = _parse_time(last_at)
        if last is not None and _now() - last <= timedelta(hours=24):
            continue
        if text not in seen:
            seen.add(text)
            try:
                clients.alert(text, handlung=True)
            except Exception as err:
                failed.add(text)
                print(f"abmahner-waechter: Frage-Versand scheiterte, bleibt offen: {err}", file=sys.stderr)
                continue
        if key.startswith("rueckfall:"):
            con.execute("DELETE FROM unklar_fragen WHERE party_key=?", (key,))
            con.execute("INSERT OR IGNORE INTO alerted_cases(case_key,alerted_at) VALUES(?,?)",
                        (key, _iso(_now())))
        else:
            con.execute("UPDATE unklar_fragen SET last_at=? WHERE party_key=?", (_iso(_now()), key))
    con.commit()


class _GmailAbbruch(Exception):
    """Proxy-Fehler einer Box: der Aufrufer journaliert, der Cursor bleibt, weiter."""


def _gmail_boxen(cfg):
    roh = (cfg.get("GMAIL_POSTFAECHER") or "").strip()
    if not roh:
        return list(GMAIL_POSTFAECHER_DEFAULT)
    return [b.strip() for b in roh.split(",") if b.strip()]


def _gmail_quelle(cfg, con, box, since):
    """(after-Datum, quelle_iso): --since, Cursor, GMAIL_START oder 7 Tage zurück."""
    quelle = _parse_time(since)
    if quelle is None:
        quelle = _parse_time(_meta_get(con, f"gmail_cursor_{box}"))
    if quelle is None:
        quelle = _parse_time((cfg.get("GMAIL_START") or "").strip() or None)
    if quelle is None:
        quelle = _now() - timedelta(days=7)
    return quelle, _iso(quelle)


def _gmail_b64(data):
    """Base64url ohne Padding (Gmail-Format) nach Bytes; b"" bei Fehlern."""
    try:
        s = "".join(str(data or "").split())
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (ValueError, TypeError):
        return b""


def _gmail_teile(payload):
    """Alle MIME-Teile tiefenweise (Payload selbst zuerst)."""
    stapel = [payload or {}]
    while stapel:
        teil = stapel.pop(0)
        yield teil
        stapel += [p for p in teil.get("parts") or [] if isinstance(p, dict)]


def _gmail_text(payload):
    """Mail-Text: text/plain bevorzugt, sonst HTML gestrippt."""
    html = ""
    for teil in _gmail_teile(payload):
        typ = str(teil.get("mimeType") or "").lower()
        daten = (teil.get("body") or {}).get("data")
        if typ == "text/plain" and daten:
            return _gmail_b64(daten).decode("utf-8", "replace")
        if typ == "text/html" and daten and not html:
            html = _gmail_b64(daten).decode("utf-8", "replace")
    return _strip_tags(html) if html else ""


def _kanzlei_absender(from_wert):
    """True, wenn die Absender-Domain eine Kanzlei-Domain ist."""
    treffer = MAIL_FIND_RE.search(from_wert or "")
    dom = _norm_domain(treffer.group(0)) if treffer else ""
    if not dom:
        return False
    if any(dom == d or dom.endswith("." + d) for d in ABMAHN_GMAIL_SENDER):
        return True
    return EXCLUDED_RE.search(dom) is not None


def _gmail_treffer(from_wert, betreff, text):
    """Lokaler Filter: Kanzlei-Absender plus CY-AZ, Gegenstrich oder § 7 UWG."""
    return _kanzlei_absender(from_wert) and \
        ABMAHN_GMAIL_LOKAL_RE.search(f"{betreff or ''}\n{text or ''}") is not None


def _gmail_aktivitaet(box, body):
    """Volle Gmail-Nachricht als Aktivitäts-Dict für die vorhandene Auswertung."""
    payload = body.get("payload") or {}
    headers = {}
    for eintrag in payload.get("headers") or []:
        if isinstance(eintrag, dict) and eintrag.get("name"):
            headers.setdefault(str(eintrag["name"]).lower(), str(eintrag.get("value") or ""))
    try:
        datum = _iso(datetime.fromtimestamp(int(body.get("internalDate")) / 1000,
                                           tz=timezone.utc))
    except (TypeError, ValueError):
        datum = _iso(_now())
    return {"id": f"gmail:{box}:{body.get('id')}", "subject": headers.get("subject", ""),
            "body_text": _gmail_text(payload), "date_created": datum,
            "from": headers.get("from", ""), "message_id": headers.get("message-id", "")}


def _gmail_abruf(hole, box, pfad):
    """(status, body) oder _GmailAbbruch bei Transportfehlern."""
    try:
        return hole(box, pfad)
    except (ValueError, AssertionError):
        raise
    except Exception as err:
        raise _GmailAbbruch(err) from err


def _gmail_retrybar(status):
    """True bei 403, 429 oder 5xx (Gmail meldet so auch Ratenbegrenzung)."""
    return status == 403 or status == 429 \
        or (isinstance(status, int) and 500 <= status <= 599)


def _gmail_pdf_texte(hole, box, mid, payload):
    """PDF-Anhangtexte einer Nachricht (tolerant je Anhang, wie _anhang_texte)."""
    ids = []
    for teil in _gmail_teile(payload):
        if len(ids) >= ATTACHMENT_MAX_PDFS:
            break
        typ = str(teil.get("mimeType") or "").lower()
        aid = (teil.get("body") or {}).get("attachmentId")
        if aid and (str(teil.get("filename") or "").lower().endswith(".pdf")
                    or "pdf" in typ):
            ids.append(aid)
    texte = []
    for aid in ids:
        _sleep(GMAIL_PAUSE)
        try:
            status, body = hole(box, f"messages/{mid}/attachments/{aid}")
        except Exception as err:
            print(f"abmahner-waechter: Gmail-Anhang {mid}/{aid} übersprungen: {err}",
                  file=sys.stderr)
            continue
        if status != 200 or not isinstance(body, dict):
            print(f"abmahner-waechter: Gmail-Anhang {mid}/{aid}: Proxy meldete {status}",
                  file=sys.stderr)
            continue
        data = _gmail_b64((body or {}).get("data"))
        if not data or len(data) > ATTACHMENT_MAX_BYTES:
            continue  # leer oder größer als 5 MB: ohne Anhang weiter
        text = _pdftotext(data)
        if text.strip():
            texte.append(text.strip())
    return "".join("\n" + t for t in texte)


def _gmail_box_lesen(cfg, hole, con, box, since, dry_run):
    """([Aktivitäten], quelle_iso); nur die Suche bricht die Box ab (A1uu-2)."""
    quelle, quelle_iso = _gmail_quelle(cfg, con, box, since)
    tag = (quelle - timedelta(days=1)).astimezone(timezone.utc).strftime("%Y/%m/%d")
    frage = f"after:{tag} {ABMAHN_GMAIL_QUERY}"
    # shortcut: Wiedervorlage ohne Verfall; dauerhaft scheiternde Mails halten
    # den Cursor (Journal zeigt sie je Tick), bis der Abruf wieder gelingt.
    vorlage = set(_gmail_wiedervorlage(con, box))
    aktiv, token, seiten = [], None, 0
    erste = True

    def pause():
        nonlocal erste
        if not erste:
            _sleep(GMAIL_PAUSE)
        erste = False

    def voll_holen(mid):
        """Volle Nachricht oder None (ein Retry bei 403/429/5xx)."""
        pause()
        try:
            status, voll = _gmail_abruf(hole, box, f"messages/{mid}?format=full")
        except _GmailAbbruch:
            status, voll = None, None
        if _gmail_retrybar(status) or status is None:
            _sleep(GMAIL_RETRY_PAUSE)
            try:
                status, voll = _gmail_abruf(hole, box, f"messages/{mid}?format=full")
            except _GmailAbbruch:
                status, voll = None, None
        if status == 200 and isinstance(voll, dict):
            vorlage.discard(mid)
            return voll
        if status == 404:
            print(f"abmahner-waechter: Gmail {box}: Nachricht {mid} fehlt (404)",
                  file=sys.stderr)
            vorlage.discard(mid)
            if not dry_run:
                _mark_processed(con, f"gmail:{box}:{mid}")
            return None
        print(f"abmahner-waechter: Gmail {box}: Nachricht {mid} übersprungen: "
              f"Proxy meldete {status}", file=sys.stderr)
        vorlage.add(mid)
        return None

    def aufnehmen(mid, voll):
        mail = _gmail_aktivitaet(box, voll)
        if _doppelt_verarbeitet(con, mail):
            if not dry_run:
                _mark_verarbeitet(con, mail)
            return
        if not _gmail_treffer(mail.get("from"), mail.get("subject"),
                              mail.get("body_text")):
            if not dry_run:
                _mark_processed(con, f"gmail:{box}:{mid}")
            return
        mail["body_text"] += _gmail_pdf_texte(hole, box, mid, voll.get("payload") or {})
        aktiv.append(mail)

    geholt = set()
    for mid in sorted(vorlage):
        geholt.add(mid)
        if _processed(con, f"gmail:{box}:{mid}"):
            vorlage.discard(mid)
            continue
        voll = voll_holen(mid)
        if voll is not None:
            aufnehmen(mid, voll)
    while True:
        pfad = f"messages?q={urllib.parse.quote(frage)}&maxResults=50"
        if token:
            pfad += f"&pageToken={urllib.parse.quote(token)}"
        pause()
        status, body = _gmail_abruf(hole, box, pfad)
        if status != 200 or not isinstance(body, dict):
            raise _GmailAbbruch(f"Proxy meldete {status}")
        for eintrag in body.get("messages") or []:
            mid = eintrag.get("id") if isinstance(eintrag, dict) else None
            if not mid or mid in geholt:
                continue
            geholt.add(mid)
            if _processed(con, f"gmail:{box}:{mid}"):
                vorlage.discard(mid)
                continue
            voll = voll_holen(mid)
            if voll is not None:
                aufnehmen(mid, voll)
        token = body.get("nextPageToken")
        seiten += 1
        if not token or seiten >= 100:
            break
    if not dry_run:
        _meta_set(con, f"gmail_wiedervorlage_{box}", json.dumps(sorted(vorlage)))
    return aktiv, quelle_iso


def _gmail_aktivitaeten(cfg, clients, con, since, dry_run):
    """(Aktivitäten, quellen): je Postfach suchen, Treffer holen; Fehler je Box ins Journal."""
    if not (cfg.get("GMAIL_PROXY_URL") or "").strip() \
            or not (cfg.get("GMAIL_PROXY_KEY") or "").strip():
        return [], {}
    hole = getattr(clients, "gmail_proxy", None)
    if not callable(hole):
        print("abmahner-waechter: Gmail übersprungen: kein Abrufweg", file=sys.stderr)
        return [], {}
    aktiv, quellen = [], {}
    for box in _gmail_boxen(cfg):
        try:
            gefunden, quelle_iso = _gmail_box_lesen(cfg, hole, con, box, since, dry_run)
        except _GmailAbbruch as err:
            print(f"abmahner-waechter: Gmail {box}: {err}", file=sys.stderr)
            continue  # Cursor bleibt stehen, Tick läuft weiter
        aktiv += gefunden
        quellen[box] = quelle_iso
    return aktiv, quellen


def process_activity(cfg, clients, con, activity, dry_run, findings, ctx=None):
    """Eine Aktivität einordnen, belegen und handeln; liefert den Status."""
    ctx = {} if ctx is None else ctx
    text = _voll_text(cfg, clients, activity)
    base = {"id": activity.get("id"), "subject": activity.get("subject"),
            "date": activity.get("date_created")}
    if _behoerden_betreff(activity.get("subject")):
        print(f"abmahner-waechter: Behörden-Betreff ignoriert: {activity.get('id')}",
              file=sys.stderr)
        findings.append({**base, "status": "ignoriert", "mails": [], "domains": []})
        return "ignoriert"
    vorlage = _kanzlei_vorlage(activity, text)
    mandant = _mandant_aus_text(text) if vorlage else ""
    if not vorlage and _kanzlei_ohne_abmahnung(activity.get("subject"), text):
        print(f"abmahner-waechter: Kanzlei-Betreff ohne Abmahn-Merkmal: {activity.get('id')}",
              file=sys.stderr)
        findings.append({**base, "status": "ignoriert", "mails": [], "domains": []})
        return "ignoriert"
    result = clients.gemini_classify(text)
    if not isinstance(result, dict) or not isinstance(result.get("faelle"), list):
        raise RuntimeError("Gemini-Antwort ungültig")
    persons = _relevant_persons(result)
    _betreff_firma_anwenden(activity.get("subject"), persons)
    persons = _kanzlei_ersetzen(persons, text)
    if mandant:
        persons = _mandant_voran(persons, mandant)
    if not persons:
        partei = _partei_aus_betreff(activity.get("subject"))
        if partei:
            persons = [{"name": partei, "firma": "", "mails": [], "domains": []}]
    _schreiben_mails_anwenden(text, persons, cfg, clients, con)
    if not persons:
        anlass = _rueckfall_anlass(activity, cfg, con, text, vorlage=vorlage)
        if anlass and not dry_run:
            key = f"rueckfall:{activity.get('id')}"
            if not _alerted(con, key):
                text = _rueckfall_text(cfg, activity)
                try:
                    clients.alert(text, handlung=True)
                except Exception as err:
                    alt = _iso(_now() - timedelta(hours=25))
                    con.execute("INSERT INTO unklar_fragen(party_key,text,first_at,last_at) VALUES(?,?,?,?)"
                                " ON CONFLICT(party_key) DO UPDATE SET text=excluded.text, last_at=excluded.last_at",
                                (key, text, _iso(_now()), alt))
                    con.commit()
                    print(f"abmahner-waechter: Frage-Versand scheiterte, bleibt offen: {err}", file=sys.stderr)
                else:
                    _mark_alerted(con, key)
        findings.append({**base, "status": "rueckfall" if anlass else "ignoriert",
                         "mails": [], "domains": []})
        return "rueckfall" if anlass else "ignoriert"
    records = [prove_person(cfg, clients, p, con, beleg_text=text, dry_run=dry_run)
               for p in persons]
    proven = [r for r in records if not r.get("bekannt") and (r["mails"] or r["domains"])]
    offen = [r for r in records if not r.get("bekannt") and not (r["mails"] or r["domains"])]
    bekannte = [(p, r) for p, r in zip(persons, records) if r.get("bekannt")]
    schreiben_mails = {m for m, _ in _schreiben_mails(text, cfg, clients, con)}
    nachfrage = []
    if proven and not _auto_schluessel(activity):
        if _urheber_betreff(activity):
            offen = proven + offen  # Urheber-Hinweis: höchstens fragen
            proven = []
        else:  # A1uu-2: Schreiben-Mails sofort sperren, Rest höchstens fragen
            sofort = [r for r in proven if schreiben_mails & set(r["mails"])]
            offen = [r for r in proven if not (schreiben_mails & set(r["mails"]))] + offen
            proven = sofort
    for person, record in bekannte:  # A1uu-5: nur Neues aus dem Schreiben sperren
        neu_mails, neu_domains = _bekannt_neues(
            cfg, clients, con, activity, text, person, record, schreiben_mails)
        if neu_mails or neu_domains:
            proven.append({"name": record.get("name") or "", "firma": record.get("firma") or "",
                           "mails": neu_mails, "domains": neu_domains,
                           "candidates": [], "bekannt": True})
        else:
            print(f"abmahner-waechter: bekannte Partei {_party(record)}: nichts Neues",
                  file=sys.stderr)
    if proven:
        beleg = str(activity.get("date_created") or "")
        act_id = str(activity.get("id") or "")
        for record in proven:
            if record.get("bekannt"):
                continue  # bekannt: keine Zweitdomains, nie eine Rückfrage
            zweit, fragen = _zweitdomains_finden(cfg, clients, record, con)
            herkunft = record.setdefault("zweit", {})
            for z, mails, d in zweit:
                if z not in record["domains"]:
                    record["domains"].append(z)
                herkunft.setdefault(z, d)
                for mail in mails:
                    if mail not in record["mails"]:
                        record["mails"].append(mail)
                    herkunft.setdefault(mail, d)
            record["domains"] = sorted(record["domains"])
            if fragen and not dry_run:
                partei = _party(record)
                norm = _norm_party(record)
                for z, _ in fragen:
                    key = f"zweit:{norm}:{z}"
                    if _frage_faellig(con, key):
                        _frage_stellen(con, clients, [key],
                                       _zweit_frage_text(cfg, partei, z,
                                                         activity.get("id")))
        if not dry_run:
            stamp = _iso(_now())
            for record in proven:
                partei = _party(record)
                for tabelle in ("pending_blocks", "pending_video_search"):
                    con.execute(f"INSERT OR IGNORE INTO {tabelle}"
                                "(partei, mails_json, domains_json, beleg, activity_id, first_at, attempts)"
                                " VALUES(?,?,?,?,?,?,0)",
                                (partei, json.dumps(record["mails"]), json.dumps(record["domains"]),
                                 beleg, act_id, stamp))
            con.commit()
            for record in proven:
                partei = _party(record)
                try:
                    _sperren(cfg, clients, activity, record, con)
                except Exception as err:
                    _pending_fail(con, "pending_blocks", partei, act_id, err)
                    raise
                _bekannt_speichern(con, _norm_party(record),
                                   record["mails"], record["domains"], "sperre")
                _pending_done(con, "pending_blocks", partei, act_id)
        hits = []
        for record in proven:
            partei = _party(record)
            try:
                ac_hits, pl_hits = _video_suchen(cfg, clients, record)
            except Exception as err:
                if dry_run:
                    raise
                _pending_fail(con, "pending_video_search", partei, act_id, err)
                print(f"Abmahner-Wächter: {_error_step(err)}: Video-Suche {partei} ausstehend: {err}",
                      file=sys.stderr)
                _throttled_alert(con, clients, _error_step(err),
                                 f"Abmahner-Wächter: Video-Suche {partei} ausstehend: {err}")
                continue
            hits += ac_hits + pl_hits
            if not dry_run:
                try:
                    _video_ausfuehren(cfg, clients, con, ctx, record, ac_hits, pl_hits)
                except Exception as err:
                    _pending_fail(con, "pending_video_search", partei, act_id, err)
                    raise
                _pending_done(con, "pending_video_search", partei, act_id)
        parteien = [_party(r) for r in proven]
        findings.append({**base, "status": "eindeutig",
                         "partei": parteien[0] if len(parteien) == 1 else ", ".join(parteien),
                         "parteien": parteien,
                         "mails": sorted({m for r in proven for m in r["mails"]}),
                         "domains": sorted({d for r in proven for d in r["domains"]}),
                         "hits": [{k: h[k] for k in ("system", "campaign", "video", "shortId",
                                                     "reason", "value", "link")} for h in hits]})
        nachfrage = [r for r in proven if _braucht_website_frage(r, schreiben_mails)]
        if not offen and not nachfrage:
            return "eindeutig"
    fraglich = [r for r in offen if not r.get("bekannt")]
    zu_fragen = [r for r in fraglich
                 if not (proven and _hat_alt_verdacht(con, _norm_party(r)))]
    frage_records = list(zu_fragen)
    if frage_records and _bekannte_partei_im_betreff(cfg, activity.get("subject"), con):
        frage_records = []
    if frage_records and (proven or any(r.get("bekannt") for r in records)):
        for r in frage_records:
            print(f"abmahner-waechter: weitere Partei ohne Beleg: {_party(r)}",
                  file=sys.stderr)
        fraglich = [r for r in fraglich if r not in frage_records]
        frage_records = []
    frage_records += nachfrage
    if frage_records and not dry_run:
        keys = [f"unklar:{_norm_party(r)}" for r in frage_records]
        if any(_frage_faellig(con, key) for key in keys):
            _frage_stellen(con, clients, keys,
                           _unklar_text(cfg, frage_records, activity.get("id")))
    alle_fraglich = fraglich + nachfrage
    if alle_fraglich:
        findings.append({**base, "status": "unklar",
                         "parteien": [_party(r) for r in alle_fraglich],
                         "mails": sorted({m for r in alle_fraglich for m in r["mails"]}),
                         "domains": sorted({d for r in alle_fraglich for d in r["domains"]}),
                         "candidates": [c for r in alle_fraglich for c in r["candidates"]]})
        return "unklar"
    if proven:
        return "eindeutig"
    if offen:
        findings.append({**base, "status": "ignoriert",
                         "parteien": [_party(r) for r in offen],
                         "mails": sorted({m for r in offen for m in r["mails"]}),
                         "domains": sorted({d for r in offen for d in r["domains"]})})
        return "ignoriert"
    stille = [r for r in records if r.get("bekannt")]
    if stille:  # A1uu-5: nur bekannte Parteien ohne Neues
        findings.append({**base, "status": "ignoriert",
                         "parteien": [_party(r) for r in stille],
                         "mails": sorted({m for r in stille for m in r["mails"]}),
                         "domains": sorted({d for r in stille for d in r["domains"]})})
        return "ignoriert"
    return "eindeutig"


def run(cfg, clients, dry_run=False, since=None):
    con = open_state(cfg["STATE_DIR"])
    try:
        _sender_stand(cfg, clients, con)  # Sendedomains: höchstens 1×/24h aus Instantly
        if not dry_run:
            _drain_pending_blocks(cfg, clients, con)
            _drain_pending_video(cfg, clients, con, {})
            _drain_unklar_fragen(clients, con)
        bound = since or get_cursor(con)
        if bound is None:
            if dry_run:
                return 0
            set_cursor(con, _iso(_now()))
            _mark_success(con)
            return 0
        bound_dt = _parse_time(bound)
        fetch_dt = (bound_dt - timedelta(hours=24)) if bound_dt else None
        fetch_since = _iso(fetch_dt) if fetch_dt else bound
        activities = []
        skip = 0
        while True:
            try:
                page, has_more = clients.crm_activities(skip, since=fetch_since)
            except Exception as err:
                print(f"Abmahner-Wächter: crm: {err}", file=sys.stderr)
                if not dry_run:
                    _throttled_alert(con, clients, "crm",
                                     f"Abmahner-Wächter: Fehler bei CRM-Aktivitäten: {err}")
                return 1
            activities.extend(page or [])
            if not has_more or not page:
                break
            skip += len(page)
        gmail_aktiv, gmail_quellen = _gmail_aktivitaeten(cfg, clients, con, since, dry_run)
        floor = datetime.min.replace(tzinfo=timezone.utc)
        crm_frisch = [a for a in activities
                      if (_parse_time(a.get("date_created")) or floor) > (fetch_dt or floor)]
        fresh = sorted(crm_frisch + gmail_aktiv,
                       key=lambda a: _parse_time(a.get("date_created")) or floor)
        findings = []
        advanced = None
        advanced_dt = None
        gmail_stand = {}
        abgebrochen = False
        ctx = {}
        for activity in fresh:
            if not dry_run and (_processed(con, activity.get("id"))
                                or _doppelt_verarbeitet(con, activity)):
                continue
            try:
                process_activity(cfg, clients, con, activity, dry_run, findings, ctx)
            except Exception as err:
                step = _error_step(err)
                print(f"Abmahner-Wächter: {step}: Aktivität {activity.get('id')}: {err}", file=sys.stderr)
                if dry_run:
                    findings.append({"id": activity.get("id"), "subject": activity.get("subject"),
                                     "date": activity.get("date_created"), "status": "fehler",
                                     "schritt": step})
                    continue
                if step not in ERKENNUNG_SCHRITTE:
                    # Sperr-/Löschfehler: nie überspringen, pending-Tabellen versuchen erneut
                    _throttled_alert(con, clients, step,
                                     f"Abmahner-Wächter: Fehler bei Aktivität {activity.get('id')} ({activity.get('date_created')}): {err}")
                    _mark_verarbeitet(con, activity)
                    if _ist_gmail_id(activity.get("id")):
                        _stand_merken_gmail(gmail_stand, activity)
                    else:
                        advanced = activity.get("date_created")
                        advanced_dt = _parse_time(advanced) or advanced_dt
                    abgebrochen = True
                    break
                count = _failure_count(con, activity.get("id")) + 1
                if count >= 3:
                    if count == 3:
                        clients.alert(_gift_text(cfg, activity), handlung=True)
                    _failure_bump(con, activity.get("id"), count, step)
                    findings.append({"id": activity.get("id"), "subject": activity.get("subject"),
                                     "date": activity.get("date_created"), "status": "übersprungen",
                                     "schritt": step})
                    _mark_verarbeitet(con, activity)
                    if _ist_gmail_id(activity.get("id")):
                        _stand_merken_gmail(gmail_stand, activity)
                    else:
                        advanced = activity.get("date_created")
                        advanced_dt = _parse_time(advanced) or advanced_dt
                    continue
                _failure_bump(con, activity.get("id"), count, step)
                _throttled_alert(con, clients, step,
                                 f"Abmahner-Wächter: Fehler bei Aktivität {activity.get('id')} ({activity.get('date_created')}): {err}")
                return 1
            if not dry_run:
                _mark_verarbeitet(con, activity)
            if _ist_gmail_id(activity.get("id")):
                _stand_merken_gmail(gmail_stand, activity)
            else:
                advanced = activity.get("date_created")
                advanced_dt = _parse_time(advanced) or advanced_dt
        if dry_run:
            stamp = _now().strftime("%Y%m%dT%H%M%S")
            with open(os.path.join(cfg["STATE_DIR"], f"dryrun-{stamp}.json"), "w", encoding="utf-8") as fh:
                json.dump({"ts": stamp, "since": bound, "activities": findings}, fh, ensure_ascii=False, indent=1)
            return 0
        if advanced:
            jetzt = _now()
            if advanced_dt and advanced_dt > jetzt:
                advanced, advanced_dt = _iso(jetzt), jetzt
            old = get_cursor(con)
            old_dt = _parse_time(old) if old else None
            if old is None or (advanced_dt and (old_dt is None or advanced_dt > old_dt)):
                set_cursor(con, advanced)
        for box, quelle_iso in gmail_quellen.items():
            _gmail_cursor_vor(con, box, quelle_iso, gmail_stand.get(box))
        if abgebrochen:
            return 1
        if con.execute("SELECT COUNT(*) FROM pending_blocks").fetchone()[0]:
            return 1
        _mark_success(con)
        return 0
    finally:
        con.close()


def queue_export(cfg, clients):
    del clients
    con = open_state(cfg["STATE_DIR"])
    try:
        cutoff = _iso(_now() - CLAIM_TIMEOUT)
        rows = con.execute("""SELECT id, video, campaign, short_id FROM pitchlane_queue
            WHERE status IN ('open','error') OR (status='claimed' AND (claimed_at IS NULL OR claimed_at < ?))
            ORDER BY id""", (cutoff,)).fetchall()
        stamp = _iso(_now())
        for row in rows:
            con.execute("UPDATE pitchlane_queue SET status='claimed', claimed_at=? WHERE id=?", (stamp, row[0]))
        con.commit()
        print(json.dumps([{"id": r[0], "video": r[1], "campaign": r[2], "shortId": r[3]} for r in rows]))
        return 0
    finally:
        con.close()


def queue_report(cfg, clients, payload):
    if not isinstance(payload, list):
        raise RuntimeError("queue-report braucht eine JSON-Liste")
    con = open_state(cfg["STATE_DIR"])
    try:
        for entry in payload:
            if not isinstance(entry, dict) or entry.get("id") is None:
                continue
            row = con.execute("SELECT video, status, attempts, party, video_url FROM pitchlane_queue WHERE id=?",
                              (entry["id"],)).fetchone()
            if not row:
                continue
            video, _old_status, attempts, party, video_url = row
            if entry.get("status") in (200, 404):
                con.execute("UPDATE pitchlane_queue SET status='done', done_at=?, last_error=NULL WHERE id=?",
                            (_iso(_now()), entry["id"]))
                try:
                    _protokoll_set(cfg["STATE_DIR"], "pitchlane", video, "gelöscht")
                except FileNotFoundError:  # Queue-Stand zählt, fehlendes Protokoll ins Journal
                    print(f"abmahner-waechter: Protokoll fehlt für {video}", file=sys.stderr)
            else:
                tries = (attempts or 0) + 1
                if tries >= 5:
                    con.execute("""UPDATE pitchlane_queue SET status='failed', attempts=?,
                        last_error=? WHERE id=?""",
                                (tries, str(entry.get("body") or "")[:200], entry["id"]))
                    try:
                        _protokoll_set(cfg["STATE_DIR"], "pitchlane", video, "fehlgeschlagen")
                    except FileNotFoundError:  # Queue-Stand zählt, fehlendes Protokoll ins Journal
                        print(f"abmahner-waechter: Protokoll fehlt für {video}", file=sys.stderr)
                    link = video_url or "https://app.pitchlane.com"
                    try:
                        clients.alert(PITCHLANE_MANUELL_PREFIX + link, handlung=True)
                    except Exception as alarm_err:  # Alarmfehler nicht still: ins Journal
                        print(f"abmahner-waechter: Alarm scheiterte: {alarm_err}", file=sys.stderr)
                else:
                    con.execute("""UPDATE pitchlane_queue SET status='error', attempts=?,
                        last_error=? WHERE id=?""",
                                (tries, str(entry.get("body") or "")[:200], entry["id"]))
        con.commit()
        return 0
    finally:
        con.close()


def _pitchlane_still_there(clients, campaign, term, video_id):
    offset = 0
    while True:
        page = clients.pitchlane_search(campaign, term, offset)
        videos = page.get("videos") or []
        if any(v.get("id") == video_id for v in videos):
            return True
        count = page.get("count", len(videos)) or 0
        offset += len(videos)
        if not videos or offset >= count:
            return False


def _instantly_recheck(clients, con):
    last = _parse_time(_meta_get(con, "instantly_recheck_at"))
    if last is not None and _now() - last <= timedelta(hours=24):
        return
    wanted = clients.agency_legal_values()
    mails = wanted.get("emails") or []
    domains = wanted.get("domains") or []
    have = {str(v).strip().lower() for v in (clients.instantly_blocklist() or [])}
    missing = [str(v).strip().lower() for v in list(mails) + list(domains)
               if v and str(v).strip().lower() not in have]
    for wert in missing:
        clients.instantly_block(wert)
    if missing:
        clients.alert(INSTANTLY_FEHLT_TEXT)
    _meta_set(con, "instantly_recheck_at", _iso(_now()))


def verify(cfg, clients):
    con = open_state(cfg["STATE_DIR"])
    try:
        stale_cutoff = _iso(_now() - PITCHLANE_STALE_AFTER)
        stale = con.execute("SELECT COUNT(*) FROM pitchlane_queue WHERE status NOT IN ('done') AND created_at < ?",
                            (stale_cutoff,)).fetchone()[0]
        rc = 0
        if stale:
            clients.alert(AIR_TEXT, handlung=True)  # ungedrosselt: ops-alert lässt gleichen Text 1×/24 h durch
            rc = 1
        problems = []
        for vid, video, campaign, short, value, video_url in con.execute(
                "SELECT id, video, campaign, short_id, value, video_url FROM pitchlane_queue WHERE status='done' AND verified_at IS NULL ORDER BY id").fetchall():
            term = value or short or ""
            try:
                found = _pitchlane_still_there(clients, campaign, term, video) if term else False
            except Exception as err:
                _throttled_alert(con, clients, "verify",
                                 f"Abmahner-Wächter: Verify scheiterte bei {video}: {err}")
                return 1
            head = clients.http_head(video_url) if video_url else 404
            if found or head != 404:
                problems.append(video_url or "https://app.pitchlane.com")
            else:
                con.execute("UPDATE pitchlane_queue SET verified_at=? WHERE id=?", (_iso(_now()), vid))
                try:
                    _protokoll_set(cfg["STATE_DIR"], "pitchlane", video, "gelöscht")
                except FileNotFoundError:
                    print(f"abmahner-waechter: Protokoll fehlt für {video}", file=sys.stderr)
                except OSError as err:
                    print(f"abmahner-waechter: Protokoll-Update scheiterte: {err}", file=sys.stderr)
        con.commit()
        if problems:
            clients.alert(PITCHLANE_MANUELL_PREFIX + ", ".join(problems), handlung=True)
            rc = 1
        try:
            _instantly_recheck(clients, con)
        except Exception as err:
            _throttled_alert(con, clients, "verify",
                             f"Abmahner-Wächter: Instantly-Nachprüfung scheiterte: {err}")
            return 1
        _meta_set(con, "verify_success_at", _iso(_now()))
        return rc
    finally:
        con.close()


def _totmann_stunden(cfg):
    try:
        return float(cfg.get("TOTMANN_STUNDEN", TOTMANN_STUNDEN_DEFAULT))
    except (TypeError, ValueError):
        return TOTMANN_STUNDEN_DEFAULT  # ungültiger Wert → Standard statt Crash, Schutz bleibt an


def totmann(cfg, clients):
    con = open_state(cfg["STATE_DIR"])
    try:
        grenze = timedelta(hours=_totmann_stunden(cfg))
        letzter = _parse_time(_meta_get(con, "last_success_at"))
        if letzter is None:
            installiert = _parse_time(_meta_get(con, "installed_at"))
            if installiert is None or _now() - installiert <= grenze:
                return 0  # Erstbetrieb: Timer läuft noch keine TOTMANN_STUNDEN
            clients.alert(TOTMANN_TEXT, handlung=True)
            return 1
        if _now() - letzter > grenze:
            clients.alert(TOTMANN_TEXT, handlung=True)
            return 1
        verify = _parse_time(_meta_get(con, "verify_success_at"))
        if verify is None:
            installiert = _parse_time(_meta_get(con, "installed_at"))
            if installiert is not None and _now() - installiert > timedelta(hours=26):
                clients.alert(VERIFY_TOTMANN_TEXT, handlung=True)
                return 1
            return 0
        if _now() - verify > timedelta(hours=26):
            clients.alert(VERIFY_TOTMANN_TEXT, handlung=True)
            return 1
        return 0
    finally:
        con.close()


def _parteien_export(cfg, dry_run=False):
    """Schreibt known_parties atomar nach PARTEIEN_EXPORT_DIR/parteien.json."""
    if dry_run:
        return 0
    export_dir = (cfg.get("PARTEIEN_EXPORT_DIR") or "").strip()
    if not export_dir:
        return 0
    try:
        con = open_state(cfg["STATE_DIR"])
        try:
            rows = con.execute("SELECT norm_partei, mails_json, domains_json, quelle, since"
                               " FROM known_parties ORDER BY norm_partei").fetchall()
            gefiltert = []
            for norm, mails_j, domains_j, quelle, since in rows:
                mails, domains = _ohne_ausgeschlossene(
                    json.loads(mails_j), json.loads(domains_j),
                    _ausgeschlossen_fuer(con, norm))
                gefiltert.append({"partei": norm, "mails": mails, "domains": domains,
                                  "quelle": quelle, "since": since})
        finally:
            con.close()
        payload = {"stand": _iso(_now()), "parteien": gefiltert}
        if not os.path.exists(export_dir):
            os.makedirs(export_dir, mode=0o755)
            os.chmod(export_dir, 0o755)
        path = os.path.join(export_dir, "parteien.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        return 0
    except Exception as err:
        print(f"abmahner-waechter: Parteien-Export scheiterte: {err}", file=sys.stderr)
        try:
            tmp_path = os.path.join(export_dir, "parteien.json.tmp")
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as cleanup_err:
            print(f"abmahner-waechter: Export-Tmp blieb liegen: {cleanup_err}",
                  file=sys.stderr)
        return 1


VERDACHT_MAX = 50
VERDACHT_REGELN = frozenset({"person", "firma", "anschrift"})
VERDACHT_WIEDER_TAGE = 7


def _verdacht_log_key(norm, email_n, domain_n):
    digest = hashlib.sha256(email_n.encode()).hexdigest()[:12] if email_n else "-"
    return f"{norm}|{digest}|{domain_n}"


def _verdacht_snapshot(con, norm):
    row = con.execute("SELECT domains_json FROM known_parties WHERE norm_partei=?", (norm,)).fetchone()
    return json.loads(row[0]) if row else []


def _verdacht_fall_json(partei, email, domain, regel, zeit, domains, wieder=None):
    """Rohdaten plus Prüfsignale (domains: bekannte Domains beim Check für b, wieder: letzte Wiedervorlage)."""
    return json.dumps({"partei": partei, "email": email, "domain": domain, "regel": regel,
                       "zeit": zeit, "domains": list(domains or []), "wieder": wieder},
                      ensure_ascii=False)


def _verdacht_faellig(con, ergebnis, geprueft_at, fall):
    """Wiedervorlage: nur kein_beleg/unbekannte_partei mit Rohdaten, höchstens eine je Tag;
    fällig bei Alter ab 7 Tagen (a) oder bekannter Partei/neuen Domains (b)."""
    if ergebnis not in ("kein_beleg", "unbekannte_partei") or not isinstance(fall, dict):
        return False
    wieder = _parse_time(fall.get("wieder"))
    if wieder is not None and wieder.date() == _now().date():
        return False
    stamp = _parse_time(geprueft_at)
    if stamp is None or _now() - stamp >= timedelta(days=VERDACHT_WIEDER_TAGE):
        return True
    norm = _norm_party({"firma": fall.get("partei") or ""})
    row = con.execute("SELECT domains_json FROM known_parties WHERE norm_partei=?", (norm,)).fetchone()
    if ergebnis == "unbekannte_partei":
        return row is not None
    if row is None:
        return False
    alt = set(fall.get("domains") or [])
    return any(d not in alt for d in json.loads(row[0]))


def _verdacht_fehler(con, schluessel, log_key, err):
    """Zählt einen Verdachts-Fehlversuch; True, sobald er als `fehler` gilt (3. Versuch)."""
    key = f"verdacht:{schluessel}"
    count = _failure_count(con, key) + 1
    _failure_bump(con, key, count, _error_step(err))
    print(f"abmahner-waechter: Verdacht {log_key} Fehler ({count}): {err}", file=sys.stderr)
    return count >= 3


def _ist_firmenname(text):
    """Firma anhand Rechtsform oder Firmenwort (Verdacht regel=anschrift)."""
    worte = _words(text)
    if any(len(wort) > 1 and wort in LEGAL_TOKENS for wort in worte):
        return True
    if _contains_sequence(worte, ["e", "k"]):
        return True
    return any(wort in _FIRMENKENNWORTE for wort in worte)


def _verdacht_belegt(cfg, clients, con, norm, roh, bekannte_domains, domain, regel):
    """Strenger Verdachts-Beleg: Name mit Rolle bzw. Firmenkern plus zweites Merkmal."""
    _, seiten = _impressum_seiten(clients, domain)
    roh = roh or norm
    if regel == "person":
        name, firma = roh, ""
    elif regel == "firma":
        name, firma = "", roh
    elif _ist_firmenname(roh):
        name, firma = "", roh
    else:  # anschrift mit Person: Rollenprüfung
        name, firma = roh, ""
    if not any(_alt_a_regel(seite, name, firma) for seite in seiten):
        return False
    _, ohne_raus = _ohne_ausgeschlossene([], bekannte_domains or [],
                                         _ausgeschlossen_fuer(con, norm))
    belegt = {_norm_domain(d) for d in ohne_raus} - {"", domain}
    if not belegt:
        return False
    belegt_seiten = []
    for stamm in sorted(belegt):
        belegt_seiten += _impressum_seiten(clients, stamm)[1]
    feeder_a = set()
    for adresse in _feeder_adressen(cfg, belegt):
        feeder_a |= _anschrift_schluessel(adresse)
    return _zusatz_zweitmerkmal(domain, seiten, name, firma, belegt, belegt_seiten, feeder_a)


def _verdacht_pruefen(cfg, clients, con, norm, email_raw, domain_raw, regel, zeit, roh=""):
    row = con.execute("SELECT mails_json, domains_json FROM known_parties"
                      " WHERE norm_partei=?", (norm,)).fetchone()
    if not row:
        return "unbekannte_partei", None
    bekannte_d = json.loads(row[1])
    d1 = _norm_domain(domain_raw)
    if d1 in FREEMAIL:
        d1 = ""
    d2 = _norm_domain(email_raw)
    if d2 in FREEMAIL:
        d2 = ""
    domain = d1 or d2 or ""
    if (not domain or _is_platform_host(domain)
            or _domain_verworfen(cfg, clients, domain, con)
            or domain in _ausgeschlossen_fuer(con, norm)):
        return "verworfen", None
    if not _verdacht_belegt(cfg, clients, con, norm, roh or norm, bekannte_d, domain, regel):
        return "kein_beleg", None
    mails = []
    if email_raw:
        for mail in _clean_mails([email_raw], cfg, clients, con):
            mail_dom = _norm_domain(mail.rsplit("@", 1)[1])
            if mail_dom in FREEMAIL:
                if regel == "person":
                    mails = [mail]
            elif mail_dom == domain or mail_dom in bekannte_d:
                mails = [mail]
    return "gesperrt", ([*mails], [domain], zeit)


def _verdacht_tick(cfg, clients, dry_run=False):
    if dry_run:
        return 0
    export_dir = (cfg.get("PARTEIEN_EXPORT_DIR") or "").strip()
    if not export_dir:
        return 0
    path = os.path.join(export_dir, "abmahner-verdacht.jsonl")
    if not os.path.exists(path):
        return 0
    if str(cfg.get("VERDACHT_VERARBEITEN") or "") != "1":  # Hotfix 2, 15.11.: Verdacht nur mit Schalter
        print(f"abmahner-waechter: Verdacht pausiert, {os.path.getsize(path)} Byte warten", file=sys.stderr)
        return 0
    con = open_state(cfg["STATE_DIR"])
    try:
        try:
            offset = int(_meta_get(con, "verdacht_offset") or 0)
        except ValueError:
            offset = 0
        if os.path.getsize(path) < offset:
            offset = 0
        neu, kaputt, geprüft = offset, 0, 0
        sperre_da = False
        fehler_stop = False
        with open(path, "rb") as fh:
            fh.seek(offset)
            while geprüft < VERDACHT_MAX:
                start = fh.tell()
                raw = fh.readline()
                if not raw:
                    neu = start
                    break
                end = fh.tell()
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    kaputt += 1
                    neu = end
                    continue
                if not text.strip():
                    neu = end
                    continue
                try:
                    fall = json.loads(text)
                except ValueError:
                    kaputt += 1
                    neu = end
                    continue
                if not isinstance(fall, dict) or fall.get("regel") not in VERDACHT_REGELN:
                    kaputt += 1
                    neu = end
                    continue
                partei_raw = str(fall.get("partei") or "")
                email_raw = str(fall.get("email") or "")
                domain_raw = str(fall.get("domain") or "")
                norm = _norm_party({"firma": partei_raw})
                email_n = email_raw.strip().lower()
                domain_n = _norm_domain(domain_raw)
                schluessel = f"{norm}|{email_n}|{domain_n}"
                log_key = _verdacht_log_key(norm, email_n, domain_n)
                if con.execute("SELECT 1 FROM verdacht_geprueft WHERE schluessel=?",
                               (schluessel,)).fetchone():
                    neu = end
                    continue
                zeit = str(fall.get("zeit") or _iso(_now()))
                roh = _verdacht_fall_json(partei_raw, email_raw, domain_raw, fall["regel"],
                                          zeit, _verdacht_snapshot(con, norm))
                try:
                    ergebnis, sperr = _verdacht_pruefen(cfg, clients, con, norm, email_raw,
                                                       domain_raw, fall["regel"], zeit, partei_raw)
                except Exception as err:
                    if _verdacht_fehler(con, schluessel, log_key, err):
                        con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at,fall_json)"
                                    " VALUES(?,?,?,?)", (schluessel, "fehler", _iso(_now()), roh))
                        con.commit()
                        print(f"abmahner-waechter: Verdacht {log_key} fehler", file=sys.stderr)
                        neu = end
                        geprüft += 1
                        continue
                    neu = start
                    fehler_stop = True
                    break
                con.execute("INSERT INTO verdacht_geprueft(schluessel,ergebnis,geprueft_at,fall_json)"
                            " VALUES(?,?,?,?)", (schluessel, ergebnis, _iso(_now()), roh))
                con.commit()
                print(f"abmahner-waechter: Verdacht {log_key} {ergebnis}", file=sys.stderr)
                if ergebnis == "gesperrt":
                    mails, domains, beleg = sperr
                    _pending_put(con, "pending_blocks", norm, mails, domains, beleg,
                                 f"verdacht:{schluessel}")
                    sperre_da = True
                neu = end
                geprüft += 1
        _meta_set(con, "verdacht_offset", str(neu))
        if not fehler_stop:
            alte = con.execute("SELECT schluessel, ergebnis, geprueft_at, fall_json FROM verdacht_geprueft"
                               " WHERE ergebnis IN ('kein_beleg','unbekannte_partei')"
                               " ORDER BY geprueft_at, schluessel").fetchall()
            for schluessel, alt_ergebnis, geprueft_at, fall_json in alte:
                if geprüft >= VERDACHT_MAX:
                    break
                try:
                    fall = json.loads(fall_json) if fall_json else None
                except ValueError:
                    fall = None  # kaputte Rohdaten: wie Altzeilen ohne Rohdaten überspringen
                if not _verdacht_faellig(con, alt_ergebnis, geprueft_at, fall):
                    continue
                norm = _norm_party({"firma": fall.get("partei") or ""})
                email_raw = str(fall.get("email") or "")
                domain_raw = str(fall.get("domain") or "")
                log_key = _verdacht_log_key(norm, email_raw.strip().lower(), _norm_domain(domain_raw))
                zeit = str(fall.get("zeit") or _iso(_now()))
                try:
                    ergebnis, sperr = _verdacht_pruefen(cfg, clients, con, norm, email_raw,
                                                       domain_raw, fall.get("regel"), zeit,
                                                       str(fall.get("partei") or ""))
                except Exception as err:
                    if _verdacht_fehler(con, schluessel, log_key, err):
                        con.execute("UPDATE verdacht_geprueft SET ergebnis='fehler', geprueft_at=?"
                                    " WHERE schluessel=?", (_iso(_now()), schluessel))
                        con.commit()
                        print(f"abmahner-waechter: Verdacht {log_key} fehler", file=sys.stderr)
                    geprüft += 1  # auch Fehlversuche zählen in den Deckel
                    continue
                roh = _verdacht_fall_json(str(fall.get("partei") or ""), email_raw, domain_raw,
                                          fall.get("regel"), zeit, _verdacht_snapshot(con, norm),
                                          _iso(_now()))
                con.execute("UPDATE verdacht_geprueft SET ergebnis=?, geprueft_at=?, fall_json=?"
                            " WHERE schluessel=?", (ergebnis, _iso(_now()), roh, schluessel))
                con.commit()
                print(f"abmahner-waechter: Verdacht {log_key} {ergebnis}", file=sys.stderr)
                if ergebnis == "gesperrt":
                    mails, domains, beleg = sperr
                    _pending_put(con, "pending_blocks", norm, mails, domains, beleg,
                                 f"verdacht:{schluessel}")
                    sperre_da = True
                geprüft += 1
        if kaputt:
            print(f"abmahner-waechter: {kaputt} kaputte Verdachtszeilen übersprungen",
                  file=sys.stderr)
        if sperre_da:
            _drain_pending_blocks(cfg, clients, con)
            _drain_pending_video(cfg, clients, con, {})
        return 0
    finally:
        con.close()


def tick(cfg, clients, dry_run=False, since=None):
    if not dry_run:
        con = open_state(cfg["STATE_DIR"])
        try:
            if _meta_get(con, "installed_at") is None:
                _meta_set(con, "installed_at", _iso(_now()))
        finally:
            con.close()
    try:
        rc1 = run(cfg, clients, dry_run, since)
    except Exception as err:  # run darf verify nicht verhindern; Fehler zählt über rc1
        print(f"Abmahner-Wächter: run abgebrochen: {err}", file=sys.stderr)
        rc1 = 1
    try:
        rc_v = _verdacht_tick(cfg, clients, dry_run)
    except Exception as err:
        print(f"Abmahner-Wächter: verdacht abgebrochen: {err}", file=sys.stderr)
        rc_v = 1
    try:
        rc_e = _parteien_export(cfg, dry_run)
    except Exception as err:
        print(f"Abmahner-Wächter: export abgebrochen: {err}", file=sys.stderr)
        rc_e = 1
    try:
        rc2 = verify(cfg, clients)
    except Exception as err:  # traceback nie still: ins Journal, Fehler zählt über rc2
        print(f"Abmahner-Wächter: verify abgebrochen: {err}", file=sys.stderr)
        rc2 = 1
    return 0 if rc1 == 0 and rc_v == 0 and rc_e == 0 and rc2 == 0 else 1


def _parse_run_flags(argv):
    dry_run, since = "--dry-run" in argv, None
    if "--since" in argv:
        try:
            since = argv[argv.index("--since") + 1]
        except IndexError:
            return None, None, "--since braucht ein Datum"
        if _parse_time(since) is None:
            return None, None, "--since ist kein ISO-Datum"
    return dry_run, since, None


def _parse_sperren_flags(argv):
    try:
        path = argv[argv.index("--datei") + 1]
    except (ValueError, IndexError):
        return None, "--datei fehlt"
    return path, None


def _parse_quittieren_flags(argv):
    partei = video = None
    if "--partei" in argv:
        try:
            partei = argv[argv.index("--partei") + 1]
        except IndexError:
            return None, None, "--partei braucht einen Namen"
    if "--video" in argv:
        try:
            video = argv[argv.index("--video") + 1]
        except IndexError:
            return None, None, "--video braucht eine ID"
    if bool(partei) == bool(video):
        return None, None, "--partei oder --video angeben"
    return partei, video, None


def quittieren(cfg, partei=None, video=None):
    con = open_state(cfg["STATE_DIR"])
    try:
        if partei:
            key = f"unklar:{_norm_party({'firma': partei})}"
            # A1o-Übergang: vor A1o gespeicherte Schlüssel (ungefaltet) mit löschen
            alt = LEGAL_FORMS.sub(" ", partei.lower())
            alt = "unklar:" + (" ".join(t for t in _words(alt) if t not in TITLE_TOKENS) or "unbekannt")
            cur = con.execute("DELETE FROM unklar_fragen WHERE party_key IN (?,?)", (key, alt))
            extra = con.execute("DELETE FROM unklar_fragen WHERE party_key LIKE ?",
                                (f"zweit:{_norm_party({'firma': partei})}:%",))
            con.commit()
            if cur.rowcount + extra.rowcount == 0:
                print(f"abmahner-waechter: keine offene Frage für {partei}", file=sys.stderr)
                return 1
            return 0
        cur = con.execute("UPDATE pitchlane_queue SET status='done', done_at=?, verified_at=NULL,"
                          " last_error=NULL WHERE video=? AND status='failed'",
                          (_iso(_now()), video))
        con.commit()
        if cur.rowcount == 0:
            print(f"abmahner-waechter: kein failed-Video {video}", file=sys.stderr)
            return 1
        return 0
    finally:
        con.close()


def main(argv=None, env=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    if not argv or argv[0] not in ("run", "queue-export", "queue-report", "verify", "tick", "totmann", "sperren", "known-import", "air-login-fehlt", "air-chrome-fehlt", "quittieren"):
        print("Aufruf: run [--dry-run] [--since ISO] | queue-export | queue-report | verify | tick | totmann | sperren --datei <json> [--dry-run] | known-import --datei <json> | air-login-fehlt | air-chrome-fehlt | quittieren --partei <Name> | quittieren --video <id>", file=sys.stderr)
        return 2
    command = argv[0]
    need = ["STATE_DIR"] if command in ("queue-export", "queue-report", "totmann", "air-login-fehlt", "air-chrome-fehlt", "quittieren") else REQUIRED_RUN
    if command == "verify":
        need = ["STATE_DIR", "PITCHLANE_API_KEY", "INSTANTLY_API_KEY", "AGENCY_PY_CMD"]
    if command == "sperren":
        need = ["INSTANTLY_API_KEY", "AGENCY_PY_CMD", "LEADCORE_PSQL_CMD",
                "CRM_API_BASE", "CRM_API_KEY", "OWN_DOMAINS"]
    if command == "known-import":
        need = ["OWN_DOMAINS"]
    cfg, missing = load_config(env, need)
    if missing:
        print(f"abmahner-waechter: {missing} fehlt", file=sys.stderr)
        return 1
    clients = Clients(cfg)
    if command in ("run", "tick"):
        dry_run, since, flag_err = _parse_run_flags(argv)
        if flag_err:
            print(f"abmahner-waechter: {flag_err}", file=sys.stderr)
            return 2
        if command == "run":
            return run(cfg, clients, dry_run, since)
        return tick(cfg, clients, dry_run, since)
    if command == "sperren":
        path, flag_err = _parse_sperren_flags(argv)
        if flag_err:
            print(f"abmahner-waechter: {flag_err}", file=sys.stderr)
            return 2
        return sperren(cfg, clients, path, "--dry-run" in argv)
    if command == "known-import":
        path, flag_err = _parse_sperren_flags(argv)
        if flag_err:
            print(f"abmahner-waechter: {flag_err}", file=sys.stderr)
            return 2
        return known_import(cfg, path, clients)
    if command == "totmann":
        return totmann(cfg, clients)
    if command == "air-login-fehlt":
        return air_login_fehlt(cfg, clients)
    if command == "air-chrome-fehlt":
        return air_chrome_fehlt(cfg, clients)
    if command == "quittieren":
        partei, video, flag_err = _parse_quittieren_flags(argv)
        if flag_err:
            print(f"abmahner-waechter: {flag_err}", file=sys.stderr)
            return 2
        return quittieren(cfg, partei, video)
    if command == "queue-export":
        return queue_export(cfg, clients)
    if command == "queue-report":
        try:
            payload = json.load(sys.stdin)
        except ValueError:
            print("abmahner-waechter: queue-report braucht JSON auf stdin", file=sys.stderr)
            return 2
        return queue_report(cfg, clients, payload)
    return verify(cfg, clients)


if __name__ == "__main__":
    sys.exit(main())
