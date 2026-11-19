# Abmahner-Wächter

Stündlicher Server-Job plus 15-Minuten-Air-Job. Liest neue Aktivitäten beim
Kanzlei-Lead im CRM (mit 24-h-Überlappung, entdoppelt über
`processed_activities`), erkennt Abmahner per Gemini, belegt Mail/Domain
(CRM, Feeder-DB, Instantly-Suche, Websuche, Impressum), sperrt **zuerst**
jede belegte Partei hart (Instantly, Agentur-DB, LeadCore, CRM) und sucht
**danach** erst ihre Videos: ac-video-Videos löscht er direkt,
Pitchlane-Videos über eine Warteschlange. Sperrfehler werden nie
aufgegeben (`pending_blocks`, Retry jeden Lauf); Suchfehler ebenso
(`pending_video_search`). Technisches geht per `ops-alert` nur ins
Journal; Handlungsmeldungen erreichen Menschen (siehe Meldungen). Der Job
fällt nie still aus: Totmann-Prüfung (Lauf- und Verify-Stempel) plus
Notfall-Unit (siehe Betrieb).

## Dateien

- `abmahner_waechter.py` – Server-Job, nur Python-Stdlib. CLI: `run
  [--dry-run] [--since ISO]`, `queue-export`, `queue-report` (JSON auf
  stdin), `verify`, `tick` (run, dann verify, Exit ≠ 0 wenn eins scheitert),
  `totmann` (stiller Check, nur bei Ausfall Exit 1 + Alarm),
  `sperren --datei <json> [--dry-run]` (Nachtrag aus `{"eindeutig": [...]}`),
  `known-import --datei <json>` (Einmal-Import bekannter Abmahner,
  Format wie `sperren`, zählt `{"parteien": n}`),
  `air-login-fehlt` (nur vom Air-Job: Abmelde-Meldung),
  `air-chrome-fehlt` (nur vom Air-Job: Chrome-zu-Meldung),
  `quittieren --partei "<Name>"` (offene Frage abschließen) und
  `quittieren --video <id>` (failed-Video als von Hand erledigt markieren).
- `suppress_pg.py` – läuft im Container `agency-anreicherung-api` (dortiges
  `psycopg` + `SUPABASE_DB_URL`), parametrisierte Agentur-Sperre und
  `list_legal`-Lesung für die Instantly-Nachprüfung.
- `air/pitchlane_delete.mjs` – Air-Job, nur Node-eingebaut. Holt die
  Warteschlange per ssh (ohne Shell, argv), wartet auf Pitchlane-Origin +
  `readyState`, löscht im eigenen Chrome-Tab je Video einzeln per
  `DELETE /api/videos/<id>`, meldet zurück. Vor dem Löschen prüft er das
  Dashboard-Token (`expiresAt`); abgelaufen oder < 60 s Rest → Seite neu
  laden (Refresh-Token), bis 30 s warten, erneut prüfen; weiterhin
  abgelaufen → nichts löschen, `air-login-fehlt`, Exit ≠ 0. 401 beim
  Löschen zählt nicht als Versuch, sondern meldet ebenfalls
  `air-login-fehlt`. Bei leerer Queue prüft er höchstens 1×/24 h (Stempel in
  `~/ac-video-worker/data/abmahner-pitchlane-login.json`) den
  Pitchlane-Login (Seite laden, `complete` + 5 s warten, Token lesen;
  abgelaufen → neu laden, bis 30 s erneut prüfen) und meldet
  `air-login-fehlt` erst bei weiterhin fehlendem/abgelaufenem Token,
  `air-chrome-fehlt` bei unerreichbarem Chrome (CDP).
- `air/com.agentur-consulting.abmahner-pitchlane.plist` – LaunchAgent-Vorlage
  (15 Min, nur Vorlage, nicht installiert).
- `deploy/abmahner-waechter.service`, `deploy/abmahner-waechter.timer` –
  systemd, stündlich, `tick`.
- `deploy/abmahner-waechter-totmann.service`,
  `deploy/abmahner-waechter-totmann.timer` – Totmann stündlich um :30.
- `deploy/abmahner-waechter-notfall.service` – Notfall-Alarm ohne Python
  (nur `ops-alert`), falls das Skript selbst kaputt ist.
- `test/` – `test_abmahner_waechter.py` (unittest), `pitchlane_delete.test.mjs`
  (`node --test`), Fixtures unter `test/fixtures/` (anonymisiert, `.example`).

## Env (`/etc/abmahner-waechter.env`, 0600, setzt der Controller)

Pflicht für `run`/`tick`: `CRM_API_BASE`, `CRM_API_KEY`, `KANZLEI_LEAD_ID`,
`KANZLEI_LEAD_URL` (Link zum Kanzlei-Lead, z. B. `https://…/leads/<id>`),
`GEMINI_API_KEY`, `INSTANTLY_API_KEY`, `PITCHLANE_API_KEY`, `MUX_TOKEN_ID`,
`MUX_TOKEN_SECRET`, `AC_VIDEO_DB`, `AC_VIDEO_GIF_DIR`,
`AGENCY_PY_CMD` (z. B. `docker exec -i agency-anreicherung-api python3`),
`LEADCORE_PSQL_CMD` (z. B. `docker exec -i -u postgres leadcore-pg psql
-X -q -v ON_ERROR_STOP=1 -d leadcore`), `OWN_DOMAINS` (kommagetrennt,
eigene Domains, z. B. `agentur-consulting.de,kunden-auf-knopfdruck.de`).
Nach neuen Versanddomains aktualisieren (Quelle: Instantly-Konten).
Pflicht für `verify`:
`STATE_DIR`, `PITCHLANE_API_KEY`, `INSTANTLY_API_KEY`, `AGENCY_PY_CMD`.
Pflicht für `sperren`: `INSTANTLY_API_KEY`, `AGENCY_PY_CMD`,
`LEADCORE_PSQL_CMD`, `CRM_API_BASE`, `CRM_API_KEY`, `OWN_DOMAINS`.
Pflicht für `known-import`: `OWN_DOMAINS`.
Optional: `GEMINI_MODEL` (Standard `gemini-3.8-flash`),
`AC_VIDEO_PUBLIC_BASE`, `FEEDER_STATE_DBS` (kommagetrennt, nur lesend),
`CRM_ANWALTSFALL_NOTIZ` (`1` = ANWALTSFALL-Notiz je Lead, sonst keine —
Feld `cf_legal_block_*` ist maßgeblich),
`STATE_DIR` (Standard `/var/lib/abmahner-waechter`), `OPS_ALERT_BIN`,
`TOTMANN_STUNDEN` (Standard `2.5`),
`PARTEIEN_EXPORT_DIR` (optional, ohne Export kein Fehler; live
`/var/lib/agency-anreicherung/private/abmahner`).
Gmail-Postfächer (optional, ohne Proxy kein Fehler): `GMAIL_PROXY_URL`
(n8n-Webhook, POST `{"postfach", "path"}`), `GMAIL_PROXY_KEY` (Header
`X-Waechter-Key`), `GMAIL_POSTFAECHER` (Standard `support,alexander`),
`GMAIL_START` (ISO, Standard 7 Tage zurück; `run --since` gilt auch).
Air-Job: `ABMAHNER_SSH`
(ssh-Basisbefehl bis zum Skript), `ABMAHNER_CDP` (Standard
`http://127.0.0.1:9222`). Fehlt eine Pflichtvariable: Exit 1 mit Namen,
nie Werten.

## Betrieb

1. Skripte nach `/opt/abmahner-waechter/` (`abmahner_waechter.py`,
   `suppress_pg.py`), alle Units nach `/etc/systemd/system/`,
   `systemctl daemon-reload`, beide Timer enablen.
2. Erstlauf setzt nur den Cursor (Altfälle sind erledigt). Trockenlauf für
   alte Fälle: `run --dry-run --since 2026-01-01T00:00:00+00:00`.
3. Air: Chrome mit Remote-Debugging (`--remote-debugging-port=9222`) und
   eingeloggtem Pitchlane-Dashboard; LaunchAgent laden. Ohne Login/Chrome:
   keine Löschung, Exit ≠ 0, Aufträge werden nach 2 h neu vergeben.
4. Zustand: `STATE_DIR/state.sqlite` (Cursor, `processed_activities`,
   `pitchlane_queue`, `pending_blocks`, `pending_video_search`,
   `unklar_fragen`, `known_parties`, `domain_owner_cache` (7 Tage),
  `zweitdomain_cache` (7 Tage), `verdacht_geprueft`,
   `meta.verdacht_offset`,
   Alarme, Stempel), `STATE_DIR/protokoll.csv` (jede
   Löschung, vor dem Löschen geschrieben), Backups unter
   `<db-ordner>/backups/`. Bei gesetztem `PARTEIEN_EXPORT_DIR`:
   `parteien.json` (`{"stand", "parteien": [{partei, mails, domains,
   quelle, since}]}`, sortiert, atomar tmp+fsync+replace, 0644, Ordner
   0755, je `tick` auch bei `run`-Fehler, `--dry-run` schreibt nicht;
   Fehler → Exit ≠ 0) und `abmahner-verdacht.jsonl` (Feeder hängt
   `{"zeit", "email", "domain", "regel", "partei", "beleg"}` an; je
   `tick` höchstens 50 neue Fälle ab Offset, Rotation ab 0, kaputte
   Zeilen nur im Journal gezählt, nach 3 Netzfehlern `fehler`;
   danach fällige Altfälle erneut (`kein_beleg`/`unbekannte_partei`:
   ab 7 Tagen oder Partei inzwischen bekannt/neue Domains,
   höchstens eine Wiedervorlage je Tag und Fall, höchstens 50
   Fälle je `tick` zusammen, Altzeilen ohne Rohdaten übersprungen).

## Ablauf je Lauf (Echtbetrieb)

1. Offene `pending_blocks` abarbeiten (Retry bis zur bestätigten Sperre
   in allen Zielen; danach Video-Suche sichergestellt), dann offene
   `pending_video_search`, dann fällige `unklar_fragen` (gleicher Text,
   `ops-alert` lässt 1×/24 h durch). Scheitert ein Frage-Versand, bleibt
   die Frage offen und wird nächsten Lauf erneut versucht.
2. Aktivitäten ab Cursor − 24 h lesen (Cursor nie über jetzt),
   verarbeitete IDs überspringen. Je Aktivität: Gemini-Einordnung
   (Schema mit `enum`, Antwort normalisiert, `temperature` 0), Beleg
   je Partei, jede belegte Partei mit Stichwort im Text sofort sperren
   (mit Read-back), dann Video-Suche. Eigene Personen/Firmen (Heeg,
   Agentur Consulting, Mitarbeiter) und Personen ohne Name und Firma
   werden verworfen (nie Abmahner). Bekannte Parteien
   (`known_parties`, auch Namens-/Firmen-Alias) übernehmen ihre
   belegten Werte ohne neue Kandidatensuche; jede erfolgreiche Sperre
   merkt die Partei. Alle belegten Parteien werden zuerst in
   `pending_blocks` und `pending_video_search` eingetragen (eine
   Transaktion), dann abgearbeitet; scheitert eine Sperre, tragen die
   Queues alle Parteien und die Aktivität gilt als verarbeitet. Ohne
   Stichwort (Zwei-Schlüssel-Regel) höchstens fragen, nie sperren.
   Die Aktivitäts-ID geht nie in den Text für Gemini/Stichwort.
3. Erkennungsfehler (CRM-Lesen, Gemini, Instantly-Suche) zählen je
   Aktivität: beim 3. Fehlschlag einmal fragen und überspringen.
   Sperr-/Löschfehler werden nie übersprungen (Pending-Tabellen).
4. Solange `pending_blocks` nicht leer ist: kein `last_success_at`,
   Exit ≠ 0. `tick` fährt danach `verify`: erst 6-h-Prüfung
   (inkl. `failed`), dann erledigte Löschungen (Suche + HEAD), dann
   1×/Tag alle `legal_%`-Werte gegen die Instantly-Blockliste;
   danach `meta.verify_success_at`.

## Totmann (nie still ausfallen)

Jeder vollständig erfolgreiche `run` (Echtbetrieb, Exit 0, keine offenen
Sperren) setzt `meta.last_success_at`. `tick` setzt beim ersten Start
`meta.installed_at`. `totmann` (Timer stündlich um :30, plus `OnFailure`
der Haupt-Unit) alarmiert per `ops-alert --handlung`, wenn der letzte
Erfolg länger als `TOTMANN_STUNDEN` her ist — im Erstbetrieb erst, wenn
der Timer selbst so lange läuft — oder wenn `meta.verify_success_at`
älter als 26 h ist (bzw. nach 26 h noch nie gesetzt wurde). Schlägt
`totmann` fehl (z. B. Skript kaputt), greift per `OnFailure` die
Notfall-Unit ohne Python. Gleicher Text geht max. 1× je 24 h raus
(`ops-alert`-Drossel), täglich erneut bis zur Heilung.

## Rückweg

- Fehlalarm Sperre: Instantly-Eintrag und Agentur-`suppressed_*`-Zeile von
  Hand entfernen.
- Falsch gelöschtes ac-video: aus dem Lauf-Backup
  (`ac-video-<ts>-vor-abmahner-auto.sqlite`) restoren.
- Falsch eingereihtes Pitchlane-Video: Zeile aus `pitchlane_queue` löschen,
  bevor der Air-Job sie abholt (`claimed`-Zeilen erst nach 2 h wieder offen).
- Job anhalten: Timer stoppen reicht; `run` ist idempotent (Cursor).

## Fallen

- Der Pitchlane-API-Schlüssel kann suchen, aber nicht löschen (403). Löschen
  geht nur im Browser mit der Dashboard-Sitzung. Nie `DELETE
  /api/campaigns/<id>/videos` (löscht die ganze Kampagne).
- Im CDP nur `Runtime.evaluate` nutzen; `Fetch.enable` crasht Chrome 155+.
- Eigene Domains (feste Liste + `OWN_DOMAINS`-Env, auch Subdomains)
  sind nie Beleg, nie Sperre, nie Löschung, nie Frage. Kandidaten,
  deren Impressum Heeg/Agentur Consulting nennt, gelten ebenfalls als
  eigen (7-Tage-Cache `domain_owner_cache`). Eigene Mail-Domains
  gehören ins Env.
- PDF-Anhänge werden nicht gelesen (`shortcut` im Code); das
  Rückfallnetz fragt nur bei Stichwort (siehe „Was ignoriert wird“),
  ein PDF allein löst keine Frage aus.
- `cal.meetergo.com` u. ä. Plattform-Subdomains zählen nie als Treffer der
  Hauptdomain und nie als belegte Domain; Freemail-Domains werden nie als
  Domain gesperrt/gesucht (bei Freemail-Mail nur die Mail, keine Kandidaten).
- Ausgeschlossen (nie Sperre, nie Beleg): `EXCLUDED_DOMAINS` (exakt und als
  Subdomain) plus je Domain-Label (auch zusammengesetzt)
  `ra|rae|rechtsanw…|anwalt…|anwaelte|anwaltskanzlei…|kanzlei…|inkasso…|
  justiz|gericht…|notar…` — Teilstrings wie `albrecht-media.de` und
  `zielgerichtet-marketing.de` bleiben gültig. Dazu Behörden-Endungen (`gv.at`, `gov`, `bund.de`, `admin.ch`,
  `europa.eu`, `bundesnetzagentur.de`, `bsi.bund.de`, Label `gov`/`justiz`)
  und Rechtsportale (`RECHTSPORTALE`: u. a. `jurawelt.com`, `lto.de`).
  `www.` wird überall entfernt.
- Höchstens 10 Kandidaten-Domains je Person über CRM, Feeder-DB,
  Instantly-Suche und Websuche zusammen, in dieser Reihenfolge.
  Hat eine neue Partei schon eine belegte Domain, sucht nur noch die
  Feeder-DB (höchstens 10, Treffer nur bei Personenname lückenlos,
  Firmenkern oder Anschrift plus Namenwort); deren Impressums-Beleg
  verlangt denselben strengen Personennamen. Ohne belegte Domain
  gilt der alte Weg (Stand b9ec1fa).
  Abmahntext-Domains sind nur Kandidaten und brauchen denselben
  Impressums-Beleg. Die Frage nennt höchstens 3 Kandidaten, nur
  solche mit Nachnamen/Firmenwort im Impressum.
- CRM-Kandidatensuche säubert Anfragen (Sonderzeichen raus); ein
  HTTP-400 dieser Suche leert nur die Quelle. Im Sperrpfad bleibt
  ein 400/403 der Route ein Fehler (`crm_sperre`, Pending).
- Instantly-Blockliste blättert mit `starting_after`
  (`next_starting_after`), nicht mit `page`; `?search=` liefert den
  exakten Eintrag.
- CRM-Sperre je ein `POST /legal_block/` mit
  `{"kind":"email"|"domain","value":…,"source":"abmahner-waechter
  <TT.MM.JJJJ>"}` (Timeout 120 s), danach je Wert ein gefilterter
  `GET /legal_block/?kind=…&value=…` als Read-back (nur ein Eintrag mit
  gleichem `kind` und gleichem Wert bestätigt); ein DB-Trigger setzt
  Status und `cf_legal_block_*`.
- Anwaltsfall-Notiz nur wenn `CRM_ANWALTSFALL_NOTIZ=1` (sonst keine);
  Prüfung über `GET /activity/note/?lead_id=…`, keine zweite Notiz bei
  erneutem Sperrlauf.
- CRM-Sperre (Route und optionale Notiz-Suche) läuft als `crm_sperre`,
  nie als `crm` (keine Gift-Logik für Sperrfehler).
- `tick` läuft im Timer: `verify` läuft auch, wenn `run` scheitert.
- Pitchlane-404 beim Löschen gilt als erledigt (danach `verify` per Suche);
  nach 5 Fehlern Status `failed` mit Handlungsmeldung, kein weiterer
  Export, aber Zählung in der 6-h-Prüfung. `quittieren --video` setzt
  `failed` auf `done` zurück; `verify` prüft per Suche/HEAD und schreibt
  das Protokoll bei Bestätigung auf `gelöscht`.
- `verify` prüft erledigte Pitchlane-Löschungen per Suche + HEAD auf den
  gespeicherten Pitchlane-Link (nur HEAD, kein Viewer-Ereignis).
- CRM-Sperre trifft serverseitig exakte Kontakt-Mails bzw.
  Mail-Domains und Website-Hosts (gleich/Subdomain, Freemail nie);
  Freemail-Domains und Rolle `eigen`/`recht` gehen nie an die Route.
  Die optionale Notiz-Suche fasst den Kanzlei-Lead nie an.
- LeadCore bekommt von Mails nur den sha256-Hash (nie Klartext).

## Was ignoriert wird

Still ignoriert (`ignoriert`, Cursor rückt vor, kein Alarm): Aktivitäten
ohne Abmahner-Person (Anwalt/Inkasso/Gericht/Dienstleister/Kunde/wir,
DSGVO/Rückforderung/Forderung/Sonstiges, eigene oder namenlose
Personen) — **außer** das Rückfallnetz greift: Nur wenn die
Zwei-Schlüssel-Stichwortliste im Text trifft **und** kein Stoppwort
(`rückforderung|forderung|mahnbescheid|rechnung|zahlung|vergleich|
insolvenz|trustpilot`) im Betreff steht **und** keine bekannte Partei
im Betreff vorkommt, geht einmal die Rückfall-Frage raus (Handlung,
`rueckfall`). Ein PDF allein löst keine Frage aus. Unbelegte
Abmahner-Personen sind nie still: sie werden als unklare Frage
gestellt (täglich wiederholt).

## Meldungen

Regel: In „Benachrichtigungen“ landet nur, wozu ein Mensch konkret etwas
tun muss — als normaler deutscher Satz mit dem konkreten Schritt und
einem Link. Alles Technische (Fehler, gedrosselte Warnungen) geht per
`ops-alert` ohne Flag nur ins Journal. `ops-alert` lässt denselben Text
höchstens 1× je 24 h durch; alle Meldungen unten gehen mit
`ops-alert --handlung "<Satz>"` an Menschen:

- Unklarer Abmahner (je Partei, täglich wiederholt bis zur Antwort):
  „Neue Abmahnung von \<Partei>: Ich finde keine eindeutige Website.
  Bitte prüfe, ob \<Kandidat> zu \<Partei> gehört, und antworte im Chat
  mit Ja oder Nein: \<Link>“ (mehrere Kandidaten: „eine dieser
  Websites: a, b“, höchstens 3, nur mit Nachnamen/Firmenwort im
  Impressum; sonst: „Bitte nenne mir die Website von \<Partei>“).
- Zweitdomain-Frage (je Partei+Domain, täglich wiederholt bis zur
  Antwort): „Auf der Website von \<Partei> steht auch \<Domain>.
  Gehört diese Website ebenfalls zu \<Partei>? Bitte antworte im Chat
  mit Ja oder Nein: \<Link>“. Belegte Zweitdomains (höchstens 5 je
  Partei) werden wie normale Belege gesperrt; Videos dazu stehen im
  Protokoll mit „Zweitdomain von \<Domain>“.
- Rückfall-Frage (einmal je Nachricht): „In einer Nachricht der Kanzlei
  vom \<TT.MM.JJJJ> („\<Betreff>“) könnte eine Abmahnung stehen, ich
  finde aber keinen Abmahner. Bitte prüfe sie und nenne mir Name und
  Website: \<Link>“.
- Nicht auswertbare Aktivität (einmal, beim 3. Erkennungs-Fehlschlag):
  „Eine Nachricht der Kanzlei vom \<TT.MM.JJJJ> („\<Betreff, max. 60
  Zeichen>“) konnte ich nicht auswerten. Bitte prüfe, ob darin eine
  neue Abmahnung steht: \<Link>“.
- Sperre fehlt (Eintrag in `pending_blocks` älter als 2 h, täglich bis
  zur Heilung): „Abmahner \<Partei> ist erkannt, aber noch nicht
  überall gesperrt. Bitte schreib im Master-Chat: „Abmahner-Sperre
  prüfen“.“
- Totmann (Wächter steht, täglich bis zur Heilung): „Der
  Abmahner-Wächter auf dem Server läuft seit über zwei Stunden nicht
  mehr. Neue Abmahner werden gerade nicht automatisch gesperrt und ihre
  Videos nicht gelöscht. Bitte schreib im Master-Chat:
  „Abmahner-Wächter prüfen“.“ — sowie bei altem Verify-Stempel (> 26 h):
  „Der Abmahner-Wächter konnte seit über 26 Stunden nicht mehr prüfen,
  ob Sperren und Löschungen noch bestehen. Bitte schreib im
  Master-Chat: „Abmahner-Wächter prüfen“.“
- Air-Blockade (Pitchlane-Auftrag inkl. `failed` älter als 6 h, täglich
  bis zur Heilung, keine Entwarnung): „Auf dem Air konnten seit über
  sechs Stunden keine Pitchlane-Videos von Abmahnern gelöscht werden.
  Bitte öffne auf dem MacBook Air Chrome und melde dich bei Pitchlane
  an: https://app.pitchlane.com“.
- Air abgemeldet (Login-Check bei leerer Queue, täglich, erst nach
  5-s-Warte + Reload + erneuter Prüfung): „Pitchlane
  ist auf dem MacBook Air abgemeldet. Bitte öffne dort Chrome und melde
  dich an: https://app.pitchlane.com“.
- Gescheiterte Löschung (einmal beim 5. Fehlversuch) und unvollständige
  Löschung (`verify`, täglich bis zur Heilung): „Ein Pitchlane-Video
  eines Abmahners ließ sich nicht automatisch löschen. Bitte lösche es
  von Hand: \<Link>“ (Satz ohne IDs/Codes, Link darf ID enthalten).
- Instantly-Lücke (`verify`, nur wenn etwas fehlte, nur Journal ohne
  Handlung): „Ein gesperrter Abmahner fehlte auf der Instantly-Sperrliste
  und wurde wieder eingetragen.“
- Chrome zu (Air-Login-Prüfung, täglich): „Chrome ist auf dem MacBook Air
  nicht geöffnet. Bitte öffne Chrome, damit Videos von Abmahnern
  gelöscht werden können.“

Link: `KANZLEI_LEAD_URL` (Pflicht, kein Fallback). Quittieren führt
Claude aus, nachdem im Chat geantwortet wurde: `--partei` nach
Ja/Nein/Website-Antwort, `--video` nach bestätigter Hand-Löschung.
`OPS_ALERT_HANDLUNG` (Standard `0`): solange `0`, sendet auch
`handlung=True` ohne Flag (die alte `ops-alert`-Fassung kennt das Flag
nicht); ab `1` mit Flag. Erst auf `1` stellen, wenn die neue
`ops-alert`-Fassung installiert ist.

## Tests

`python3 -m unittest discover -s ops/abmahner/test` und
`node --test ops/abmahner/test/pitchlane_delete.test.mjs`.
