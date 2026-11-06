#!/usr/bin/env python3
"""Abmahner-Wächter: neue Abmahner beim Kanzlei-Lead erkennen, sperren, Videos löschen.

Nur Standardbibliothek. Schlüsselwerte werden nie ausgegeben, geloggt oder
protokolliert. Aufruf: run [--dry-run] [--since ISO] | queue-export |
queue-report | verify. Nahtstellen für Tests: run(), queue_export(),
queue_report(), verify() mit injizierten Clients; SQLite-Dateien sind echt.
"""
import base64
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

REQUIRED_RUN = ["CRM_API_BASE", "CRM_API_KEY", "KANZLEI_LEAD_ID", "GEMINI_API_KEY",
                "INSTANTLY_API_KEY", "PITCHLANE_API_KEY", "MUX_TOKEN_ID",
                "MUX_TOKEN_SECRET", "AC_VIDEO_DB", "AC_VIDEO_GIF_DIR"]
DEFAULTS = {"GEMINI_MODEL": "gemini-3.8-flash",
            "AC_VIDEO_PUBLIC_BASE": "https://videos.agentur-consulting.de",
            "STATE_DIR": "/var/lib/abmahner-waechter",
            "OPS_ALERT_BIN": "/usr/local/sbin/ops-alert"}
OWN_DOMAINS = ("agentur-consulting.de",)
OWN_PREFIXES = ("agenturconsulting-", "heeg")
EXCLUDED_DOMAINS = {"cyfire.de", "palebridge.com", "clpr.eu", "anwalt-kg.de",
                    "gr-anwalt.de", "rashp.de", "kanzlei51.de", "rechtsanwalt.co.at",
                    "meinanwalt.nrw", "inkasso.media", "debtist.de", "mediafinanz.de",
                    "copecart.com", "qonto.com", "instagram.com", "google.com",
                    "kp-recht.de"}
EXCLUDED_RE = re.compile(r"anwalt|recht|kanzlei|inkasso|justiz|gericht|debtist|mediafinanz")
FREEMAIL = {"gmail.com", "googlemail.com", "gmx.de", "gmx.net", "gmx.at", "gmx.ch",
            "web.de", "t-online.de", "hotmail.de", "hotmail.com", "outlook.de",
            "outlook.com", "live.de", "live.com", "yahoo.de", "yahoo.com",
            "icloud.com", "me.com", "mac.com", "aol.de", "aol.com", "proton.me",
            "protonmail.com", "posteo.de", "mailbox.org", "freenet.de", "arcor.de",
            "bluewin.ch", "gmx.li", "chello.at"}
PLATFORM_HOSTS = {"cal.meetergo.com"}
PLATFORM_RE = re.compile(r"wixsite|jimdo|weebly|wordpress\.com|blogspot|typepad")
LEGAL_FORMS = re.compile(r"\b(gmbh|ug|e\.k\.|ek|haftungsbeschr.nkt|gbr|ohg|kg|ag|gmbh\s*&\s*co\.?\s*kg)\b", re.I)
RELEVANT_ARTEN = {"abmahnung", "unterlassung_werbung", "schadensersatz_spam"}
MAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
CLAIM_TIMEOUT = timedelta(hours=2)
STALE_AFTER = timedelta(hours=24)
ALERT_THROTTLE = timedelta(hours=1)


def _now():
    return datetime.now(timezone.utc)


def _parse_time(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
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
        last_error TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS alerted_cases(case_key TEXT PRIMARY KEY, alerted_at TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS alert_throttle(kind TEXT PRIMARY KEY, last_at INTEGER NOT NULL)")
    con.commit()
    return con


def get_cursor(con):
    row = con.execute("SELECT value FROM meta WHERE key='cursor'").fetchone()
    return row[0] if row else None


def set_cursor(con, value):
    con.execute("INSERT INTO meta(key,value) VALUES('cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
    con.commit()


def _http_json(method, url, headers=None, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8", "replace") or "null")
        except ValueError:
            return err.code, None


class Clients:
    """Echte äußere Grenzen; in Tests durch Fakes ersetzt."""

    def __init__(self, cfg):
        self.cfg = cfg

    def crm_activities(self, skip, limit=100):
        base = self.cfg["CRM_API_BASE"].rstrip("/")
        url = f"{base}/activity/?lead_id={urllib.parse.quote(self.cfg['KANZLEI_LEAD_ID'])}&_limit={limit}&_skip={skip}"
        token = base64.b64encode((self.cfg["CRM_API_KEY"] + ":").encode()).decode()
        status, data = _http_json("GET", url, {"Authorization": f"Basic {token}"})
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"CRM-Aktivitäten: HTTP {status}")
        return data.get("data", [])

    def crm_lead_search(self, query):
        base = self.cfg["CRM_API_BASE"].rstrip("/")
        url = f"{base}/lead/?query={urllib.parse.quote(query)}"
        token = base64.b64encode((self.cfg["CRM_API_KEY"] + ":").encode()).decode()
        status, data = _http_json("GET", url, {"Authorization": f"Basic {token}"})
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"CRM-Leadsuche: HTTP {status}")
        return data.get("data", [])

    def gemini_classify(self, text):
        person = {"type": "OBJECT", "properties": {
            "name": {"type": "STRING"}, "firma": {"type": "STRING"},
            "mails": {"type": "ARRAY", "items": {"type": "STRING"}},
            "domains": {"type": "ARRAY", "items": {"type": "STRING"}},
            "rolle": {"type": "STRING"}}}
        fall = {"type": "OBJECT", "properties": {
            "art": {"type": "STRING"},
            "personen": {"type": "ARRAY", "items": person}}}
        schema = {"type": "OBJECT", "properties": {"faelle": {"type": "ARRAY", "items": fall}}}
        prompt = ("Ordne den Kanzlei-Text unten als JSON ein (Schema: faelle[].{art, personen[].{name,firma,mails,domains,rolle}}). "
                  "art aus abmahnung|unterlassung_werbung|schadensersatz_spam|dsgvo_auskunft|rueckforderung|forderung_von_uns|sonstiges. "
                  "rolle aus abmahner|anwalt|inkasso|gericht|dienstleister|kunde|wir. Nur JSON antworten.\n\n" + text[:12000])
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.cfg['GEMINI_MODEL']}:generateContent"
        status, data = _http_json("POST", url, {"x-goog-api-key": self.cfg["GEMINI_API_KEY"]},
                                  {"contents": [{"parts": [{"text": prompt}]}],
                                   "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema}})
        if status != 200:
            raise RuntimeError(f"Gemini: HTTP {status}")
        try:
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)
            assert isinstance(parsed.get("faelle"), list)
            return parsed
        except (KeyError, IndexError, ValueError, AssertionError):
            raise RuntimeError("Gemini-Antwort ungültig")

    def gemini_ground_domains(self, query):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.cfg['GEMINI_MODEL']}:generateContent"
        status, data = _http_json("POST", url, {"x-goog-api-key": self.cfg["GEMINI_API_KEY"]},
                                  {"contents": [{"parts": [{"text": f"Offizielle Website von {query}. Antworte nur mit der Domain, sonst nichts."}]}],
                                   "tools": [{"google_search": {}}]})
        if status != 200:
            raise RuntimeError(f"Gemini-Suche: HTTP {status}")
        try:
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError):
            return []
        found = re.findall(r"(?:https?://)?(?:www\.)?([A-Za-z0-9.-]+\.[A-Za-z]{2,})", raw)
        return [d.lower() for d in found[:3]]

    def http_get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 abmahner-waechter"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read(800000).decode("utf-8", "ignore")
        except Exception:
            return ""

    def http_head(self, url):
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "abmahner-check bot"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code
        except Exception:
            return None

    def instantly_block(self, value):
        status, data = _http_json("POST", "https://api.instantly.ai/api/v2/block-lists-entries",
                                  {"Authorization": f"Bearer {self.cfg['INSTANTLY_API_KEY']}"},
                                  {"bl_value": value})
        if status in (200, 201, 204, 409):
            return
        if status == 400 and "exist" in json.dumps(data).lower():
            return
        raise RuntimeError(f"Instantly-Sperre: HTTP {status}")

    def pitchlane_campaigns(self):
        status, data = _http_json("GET", "https://api.pitchlane.com/api/public/v1/campaigns",
                                  {"x-api-key": self.cfg["PITCHLANE_API_KEY"]})
        if status != 200 or not isinstance(data, list):
            raise RuntimeError(f"Pitchlane-Kampagnen: HTTP {status}")
        return data

    def pitchlane_search(self, campaign_id, query, offset=0, limit=100):
        url = (f"https://api.pitchlane.com/api/public/v1/campaigns/{campaign_id}/videos"
               f"?search={urllib.parse.quote(query)}&limit={limit}&offset={offset}")
        status, data = _http_json("GET", url, {"x-api-key": self.cfg["PITCHLANE_API_KEY"]})
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"Pitchlane-Suche: HTTP {status}")
        return data

    def mux_delete(self, asset_id):
        token = base64.b64encode(f"{self.cfg['MUX_TOKEN_ID']}:{self.cfg['MUX_TOKEN_SECRET']}".encode()).decode()
        status, _ = _http_json("DELETE", f"https://api.mux.com/video/v1/assets/{asset_id}",
                               {"Authorization": f"Basic {token}"})
        return status

    def alert(self, text):
        proc = subprocess.run([self.cfg["OPS_ALERT_BIN"], text])
        if proc.returncode != 0:
            raise RuntimeError(f"ops-alert scheiterte mit Code {proc.returncode}")

    def psql_suppress(self, kind, value, raw):
        cmd = self.cfg.get("AGENCY_PSQL_CMD")
        if not cmd:
            return
        if isinstance(cmd, str):
            cmd = [cmd]
        if kind == "email":
            sql = ("INSERT INTO suppressed_emails(email,email_normalized,source,raw) "
                   "VALUES(:'email',lower(:'email'),'legal_abmahnung_auto',:'raw') ON CONFLICT DO NOTHING")
            args = ["-v", f"email={value}", "-v", f"raw={raw}", "-c", sql]
        else:
            sql = ("INSERT INTO suppressed_domains(normalized_domain,source,raw) "
                   "VALUES(lower(:'domain'),'legal_abmahnung_auto',:'raw') ON CONFLICT DO NOTHING")
            args = ["-v", f"domain={value}", "-v", f"raw={raw}", "-c", sql]
        proc = subprocess.run(list(cmd) + args, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"psql-Sperre: Code {proc.returncode}")


def activity_text(activity):
    """Betreff, Text, Notiz, Anhang-Dateinamen. shortcut: PDF-Anhänge werden nicht
    ausgelesen (kein pdftotext auf dem Server), nachrüsten wenn Abmahner nur im PDF stehen."""
    parts = [str(activity.get("subject") or ""), str(activity.get("body_text") or ""),
             str(activity.get("body") or ""), str(activity.get("note") or ""),
             str(activity.get("text") or "")]
    for att in activity.get("attachments") or []:
        if isinstance(att, dict) and att.get("filename"):
            parts.append(str(att["filename"]))
    parts.append(str(activity.get("id") or ""))
    return "\n".join(p for p in parts if p)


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
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}", domain):
        return ""
    return domain


def _own_domain(domain):
    return domain in OWN_DOMAINS or domain.startswith(OWN_PREFIXES) or \
        any(domain == d or domain.endswith("." + d) for d in OWN_DOMAINS)


def _excluded_domain(domain):
    if domain in EXCLUDED_DOMAINS or _own_domain(domain):
        return True
    if EXCLUDED_RE.search(domain):
        return True
    return any(domain == d or domain.endswith("." + d) for d in EXCLUDED_DOMAINS)


def _domain_usable(domain):
    return bool(domain) and domain not in FREEMAIL and not _excluded_domain(domain)


def _clean_mails(values):
    mails = []
    for raw in values or []:
        mail = str(raw or "").strip().lower()
        if not MAIL_RE.match(mail):
            continue
        if _excluded_domain(mail.rsplit("@", 1)[1]):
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


def _impressum_match(page_text, name, firma):
    text = re.sub(r"\s+", " ", re.sub(r"[^a-zäöüß0-9 ]", " ", _strip_tags(page_text).lower())).strip()
    core = _firma_core(firma)
    if core and len(core) >= 3 and core in text:
        return True
    tokens = [t for t in re.split(r"[^a-zäöüß]+", (name or "").lower()) if len(t) > 1]
    if len(tokens) >= 2 and tokens[0] in text and tokens[-1] in text:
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


def impressum_belegt(clients, domain, name, firma):
    home = clients.http_get(f"https://{domain}") or clients.http_get(f"http://{domain}")
    for url in _impressum_urls(home, domain):
        page = clients.http_get(url)
        if page and _impressum_match(page, name, firma):
            return True
    return False


def _crm_candidates(clients, name, firma):
    found = []
    for query in dict.fromkeys(q for q in (firma, name) if q):
        for lead in clients.crm_lead_search(query) or []:
            if not isinstance(lead, dict):
                continue
            for key in ("url", "website"):
                domain = _norm_domain(lead.get(key) or "")
                if _domain_usable(domain):
                    found.append((domain, "CRM-Lead"))
            for mail in _clean_mails(lead.get("emails") or lead.get("contact_emails") or []):
                domain = mail.rsplit("@", 1)[1]
                if _domain_usable(domain):
                    found.append((domain, "CRM-Lead"))
    return found


def _feeder_candidates(cfg, name, firma):
    needles = [n.lower() for n in (name, _firma_core(firma)) if n and len(n) >= 3]
    if not needles:
        return []
    found = []
    for path in cfg.get("FEEDER_STATE_DBS") or []:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as err:
            raise RuntimeError(f"Feeder-DB {path} nicht lesbar: {err}")
        try:
            try:
                rows = con.execute("SELECT domain, company_json, lead_json FROM candidates").fetchall()
            except sqlite3.Error as err:
                raise RuntimeError(f"Feeder-DB {path}: {err}")
        finally:
            con.close()
        for domain, company_json, lead_json in rows:
            blobs = f"{company_json or ''}\n{lead_json or ''}".lower()
            if not any(n in blobs for n in needles):
                continue
            fields = ""
            for blob in (company_json, lead_json):
                try:
                    data = json.loads(blob or "{}")
                except ValueError:
                    continue
                if isinstance(data, dict):
                    fields += " ".join(str(data.get(k) or "") for k in
                                       ("imprint_geschaeftsfuehrer", "company_name", "email_final")).lower() + " "
            if fields.strip() and not any(n in fields for n in needles):
                continue
            norm = _norm_domain(domain or "")
            if _domain_usable(norm):
                found.append((norm, "Feeder-DB"))
    return found


def prove_person(cfg, clients, person):
    """Belegte Mails/Domains einer Gemini-Person plus Kandidaten-Nachweis."""
    name, firma = person.get("name") or "", person.get("firma") or ""
    mails = _clean_mails(person.get("mails"))
    domains = {m.rsplit("@", 1)[1] for m in mails if _domain_usable(m.rsplit("@", 1)[1])}
    candidates = []
    for raw in person.get("domains") or []:
        norm = _norm_domain(raw)
        if _domain_usable(norm) and norm not in domains:
            candidates.append((norm, "Abmahntext"))
    if not domains:
        candidates += _crm_candidates(clients, name, firma)
        candidates += _feeder_candidates(cfg, name, firma)
        query = firma or name
        if query:
            for raw in clients.gemini_ground_domains(f"offizielle Website von {query}") or []:
                norm = _norm_domain(raw)
                if _domain_usable(norm):
                    candidates.append((norm, "Websuche"))
    seen, checked = set(), []
    for domain, quelle in candidates:
        if domain in seen or domain in domains:
            continue
        seen.add(domain)
        ok = impressum_belegt(clients, domain, name, firma)
        checked.append({"domain": domain, "quelle": quelle, "belegt": ok})
        if ok:
            domains.add(domain)
    return {"name": name, "firma": firma, "mails": mails,
            "domains": sorted(domains), "candidates": checked}


def _relevant_persons(result):
    persons = []
    for fall in result.get("faelle") or []:
        if not isinstance(fall, dict) or fall.get("art") not in RELEVANT_ARTEN:
            continue
        for person in fall.get("personen") or []:
            if isinstance(person, dict) and person.get("rolle") == "abmahner":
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
        return ""
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _host_match(host, domain):
    if not host or not domain or "." not in host:
        return False
    if host == domain:
        return True
    if not host.endswith("." + domain):
        return False
    return host not in PLATFORM_HOSTS and not PLATFORM_RE.search(host)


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
            continue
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
    src = sqlite3.connect(cfg["AC_VIDEO_DB"])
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
    con = sqlite3.connect(cfg["AC_VIDEO_DB"])
    try:
        con.execute("DELETE FROM outbox WHERE event_id IN (SELECT id FROM events WHERE video_id=?)", (hit["video"],))
        con.execute("DELETE FROM events WHERE video_id=?", (hit["video"],))
        con.execute("DELETE FROM video_identifiers WHERE video_id=?", (hit["video"],))
        con.execute("DELETE FROM videos WHERE id=?", (hit["video"],))
        con.commit()
    finally:
        con.close()
    try:
        os.remove(os.path.join(cfg["AC_VIDEO_GIF_DIR"], hit["shortId"] + ".gif"))
    except FileNotFoundError:
        pass
    if hit.get("muxAssetId"):
        status = clients.mux_delete(hit["muxAssetId"])
        if status not in (204, 404):
            raise RuntimeError(f"Mux-Löschung: HTTP {status}")
    head = clients.http_head(f"{cfg['AC_VIDEO_PUBLIC_BASE']}/video/{hit['shortId']}")
    if head != 404:
        raise RuntimeError(f"ac-video-Link liefert HEAD {head} statt 404")


def _sperren(cfg, clients, activity, record):
    del cfg
    raw = json.dumps({"partei": _party(record), "datum": activity.get("date_created")}, ensure_ascii=False)
    for mail in record["mails"]:
        clients.instantly_block(mail)
        clients.psql_suppress("email", mail, raw)
    for domain in record["domains"]:
        clients.instantly_block(domain)
        clients.psql_suppress("domain", domain, raw)


def _alerted(con, key):
    return con.execute("SELECT 1 FROM alerted_cases WHERE case_key=?", (key,)).fetchone() is not None


def _mark_alerted(con, key):
    con.execute("INSERT OR IGNORE INTO alerted_cases(case_key,alerted_at) VALUES(?,?)", (key, _iso(_now())))
    con.commit()


def _throttled_alert(con, clients, kind, text):
    row = con.execute("SELECT last_at FROM alert_throttle WHERE kind=?", (kind,)).fetchone()
    now = int(_now().timestamp())
    if row and now - row[0] < ALERT_THROTTLE.total_seconds():
        return
    clients.alert(text)
    con.execute("INSERT INTO alert_throttle(kind,last_at) VALUES(?,?) ON CONFLICT(kind) DO UPDATE SET last_at=excluded.last_at", (kind, now))
    con.commit()


def _unklar_text(activity, records):
    lines = [f"Abmahner-Wächter: unklarer Fall – {', '.join(_party(r) for r in records) or 'Unbekannt'}.",
             f"Betreff: {activity.get('subject') or '-'} ({activity.get('date_created') or '-'})"]
    for record in records:
        cands = record.get("candidates") or []
        if cands:
            lines.append(f"{_party(record)}: " + "; ".join(
                f"{c['domain']} (Fundstelle {c['quelle']}, Impressum {'passt' if c['belegt'] else 'ohne Namen'})"
                for c in cands))
        else:
            lines.append(f"{_party(record)}: keine Kandidaten-Domain gefunden.")
    if records and records[0].get("candidates"):
        first = records[0]["candidates"][0]["domain"]
        lines.append(f"Vorschlag: Domain {first} passt laut Fundstelle nicht eindeutig – bitte bestätigen.")
    else:
        lines.append("Vorschlag: Partei und Domain von Hand prüfen – bitte bestätigen.")
    return " ".join(lines)


def process_activity(cfg, clients, con, activity, dry_run, findings, ctx=None):
    """Eine Aktivität einordnen, belegen und handeln; liefert den Status."""
    ctx = {} if ctx is None else ctx
    text = activity_text(activity)
    result = clients.gemini_classify(text)
    if not isinstance(result, dict) or not isinstance(result.get("faelle"), list):
        raise RuntimeError("Gemini-Antwort ungültig")
    base = {"id": activity.get("id"), "subject": activity.get("subject"),
            "date": activity.get("date_created")}
    persons = _relevant_persons(result)
    if not persons:
        findings.append({**base, "status": "ignoriert", "mails": [], "domains": []})
        return "ignoriert"
    records = [prove_person(cfg, clients, p) for p in persons]
    proven = [r for r in records if r["mails"] or r["domains"]]
    if len(records) == 1 and len(proven) == 1:
        record = proven[0]
        ac_hits = find_ac_hits(cfg, record["mails"], record["domains"])
        pl_hits = find_pitchlane_hits(cfg, clients, record["mails"], record["domains"])
        finding = {**base, "status": "eindeutig", "partei": _party(record),
                   "mails": record["mails"], "domains": record["domains"],
                   "hits": [{k: h[k] for k in ("system", "campaign", "video", "shortId", "reason", "value", "link")}
                            for h in ac_hits + pl_hits]}
        findings.append(finding)
        if dry_run:
            return "eindeutig"
        _sperren(cfg, clients, activity, record)
        for hit in ac_hits:
            _protokoll_append(cfg["STATE_DIR"], {"zeit": _iso(_now()), "partei": _party(record),
                                                 "grund": hit["reason"], "wert": hit["value"], "system": "ac-video",
                                                 "kampagne": hit["campaign"], "video_id": hit["video"],
                                                 "short_id": hit["shortId"], "status": "beauftragt",
                                                 "link": hit["link"]})
            _ensure_backup(cfg, ctx)
            _ac_delete(cfg, clients, hit)
            _protokoll_set(cfg["STATE_DIR"], "ac-video", hit["video"], "geloescht")
        for hit in pl_hits:
            _protokoll_append(cfg["STATE_DIR"], {"zeit": _iso(_now()), "partei": _party(record),
                                                 "grund": hit["reason"], "wert": hit["value"], "system": "pitchlane",
                                                 "kampagne": hit["campaign"], "video_id": hit["video"],
                                                 "short_id": hit["shortId"] or "", "status": "beauftragt",
                                                 "link": hit["link"]})
            con.execute("""INSERT OR IGNORE INTO pitchlane_queue
                (video,campaign,short_id,party,reason,value,status,created_at) VALUES(?,?,?,?,?,?,'open',?)""",
                        (hit["video"], hit["campaign"], hit["shortId"], _party(record),
                         hit["reason"], hit["value"], _iso(_now())))
        con.commit()
        return "eindeutig"
    if not dry_run:
        key = f"unklar:{activity.get('id')}"
        if not _alerted(con, key):
            clients.alert(_unklar_text(activity, records))
            _mark_alerted(con, key)
    findings.append({**base, "status": "unklar",
                     "parteien": [_party(r) for r in records],
                     "mails": sorted({m for r in records for m in r["mails"]}),
                     "domains": sorted({d for r in records for d in r["domains"]}),
                     "candidates": [c for r in records for c in r["candidates"]]})
    return "unklar"


def run(cfg, clients, dry_run=False, since=None):
    con = open_state(cfg["STATE_DIR"])
    try:
        bound = since or get_cursor(con)
        if bound is None:
            set_cursor(con, _iso(_now()))
            return 0
        bound_dt = _parse_time(bound)
        activities = []
        skip = 0
        while True:
            page = clients.crm_activities(skip)
            if not page:
                break
            activities.extend(page)
            if len(page) < 100:
                break
            skip += len(page)
        fresh = sorted((a for a in activities if (_parse_time(a.get("date_created")) or datetime.min.replace(tzinfo=timezone.utc)) > (bound_dt or datetime.min.replace(tzinfo=timezone.utc))),
                       key=lambda a: a.get("date_created") or "")
        findings = []
        advanced = None
        ctx = {}
        for activity in fresh:
            try:
                process_activity(cfg, clients, con, activity, dry_run, findings, ctx)
            except Exception as err:
                if not dry_run:
                    _throttled_alert(con, clients, f"fehler:{type(err).__name__}",
                                     f"Abmahner-Wächter: Fehler bei Aktivität {activity.get('id')} ({activity.get('date_created')}): {err}")
                return 1
            advanced = activity.get("date_created")
        if dry_run:
            stamp = _now().strftime("%Y%m%dT%H%M%S")
            with open(os.path.join(cfg["STATE_DIR"], f"dryrun-{stamp}.json"), "w", encoding="utf-8") as fh:
                json.dump({"ts": stamp, "since": bound, "activities": findings}, fh, ensure_ascii=False, indent=1)
            return 0
        if advanced:
            old = get_cursor(con)
            if old is None or advanced > old:
                set_cursor(con, advanced)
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
    del clients
    if not isinstance(payload, list):
        raise RuntimeError("queue-report braucht eine JSON-Liste")
    con = open_state(cfg["STATE_DIR"])
    try:
        for entry in payload:
            if not isinstance(entry, dict) or entry.get("id") is None:
                continue
            if entry.get("status") == 200:
                con.execute("UPDATE pitchlane_queue SET status='done', done_at=?, last_error=NULL WHERE id=?",
                            (_iso(_now()), entry["id"]))
            else:
                con.execute("""UPDATE pitchlane_queue SET status='error', attempts=attempts+1,
                    last_error=? WHERE id=?""", (str(entry.get("body") or "")[:200], entry["id"]))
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


def verify(cfg, clients):
    con = open_state(cfg["STATE_DIR"])
    try:
        stale_cutoff = _iso(_now() - STALE_AFTER)
        stale = con.execute("SELECT video, status, created_at FROM pitchlane_queue WHERE status != 'done' AND created_at < ? ORDER BY id",
                            (stale_cutoff,)).fetchall()
        problems = [f"{video} ({status} seit {created})" for video, status, created in stale]
        for vid, video, campaign, short, value in con.execute(
                "SELECT id, video, campaign, short_id, value FROM pitchlane_queue WHERE status='done' AND verified_at IS NULL ORDER BY id").fetchall():
            term = value or short or ""
            found = _pitchlane_still_there(clients, campaign, term, video) if term else False
            head = clients.http_head(f"{cfg['AC_VIDEO_PUBLIC_BASE']}/video/{short}") if short else 404
            if found or head != 404:
                problems.append(f"{video} (Pitchlane-Suche findet es noch)" if found else f"{video} (HEAD {head} statt 404)")
            else:
                con.execute("UPDATE pitchlane_queue SET verified_at=? WHERE id=?", (_iso(_now()), vid))
        con.commit()
        if problems:
            clients.alert("Abmahner-Wächter: Löschung unvollständig – " + "; ".join(problems))
            return 1
        return 0
    finally:
        con.close()


def main(argv=None, env=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    if not argv or argv[0] not in ("run", "queue-export", "queue-report", "verify"):
        print("Aufruf: run [--dry-run] [--since ISO] | queue-export | queue-report | verify", file=sys.stderr)
        return 2
    command = argv[0]
    need = ["STATE_DIR"] if command in ("queue-export", "queue-report") else REQUIRED_RUN
    if command == "verify":
        need = ["STATE_DIR", "PITCHLANE_API_KEY"]
    cfg, missing = load_config(env, need)
    if missing:
        print(f"abmahner-waechter: {missing} fehlt", file=sys.stderr)
        return 1
    clients = Clients(cfg)
    if command == "run":
        dry_run, since = "--dry-run" in argv, None
        if "--since" in argv:
            try:
                since = argv[argv.index("--since") + 1]
            except IndexError:
                print("abmahner-waechter: --since braucht ein Datum", file=sys.stderr)
                return 2
            if _parse_time(since) is None:
                print("abmahner-waechter: --since ist kein ISO-Datum", file=sys.stderr)
                return 2
        return run(cfg, clients, dry_run, since)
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
