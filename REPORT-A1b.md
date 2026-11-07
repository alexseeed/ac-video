# REPORT A1b: Korrekturen am Abmahner-Wächter

## Geändert

- `ops/abmahner/abmahner_waechter.py`: Impressum-Abgleich mit Wortgrenzen
  (Titel entfernt, ≥2 Namensteile; Firmenkern als Wortfolge, kurze Kerne nur
  mit Rechtsform daneben); Plattform-Subdomains (wixsite, jimdo, weebly,
  blogspot, webnode, business.site, godaddysites, cal.meetergo.com) nie als
  belegte Domain und nie als Treffer (eine Stelle); Freemail-Mail sperrt
  Kandidatensuche; Agentur-Sperre per `AGENCY_PY_CMD` + `suppress_pg.py`
  (stdin-Skript, argv-Payload, parametrisiert); Dry-Run bewegt nie den Cursor;
  `_ac_delete` erst Mux/GIF, dann DB; Queue speichert `videoUrl`, `verify`
  HEADet Pitchlane-Link (ohne Link nur Suche); `queue-report` wertet 404 als
  erledigt, nach 5 Fehlern `failed` + einmal Alarm, Protokoll `gelöscht` /
  `fehlgeschlagen`, keine Doppelzeilen; Cursor als UTC-Datetime sortiert und
  verglichen; Alarm-Drossel je Schritt inkl. `verify`; Unklar-Dedup je
  normalisierter Partei; `tick` = run + verify; Backup-Quelle `mode=ro`;
  kein doppeltes „offizielle Website von“.
- `ops/abmahner/suppress_pg.py` (neu): Container-Skript mit `psycopg`.
- `ops/abmahner/air/pitchlane_delete.mjs`: ssh per Leerzeichen in argv,
  `execFile` ohne Shell, Signal-Abbruch ist Fehler, nach `/json/new` max.
  30 s auf Pitchlane-Origin + `complete` warten, Tab auch ohne
  `webSocketDebuggerUrl` schließen.
- `ops/abmahner/deploy/abmahner-waechter.service`: `ExecStart=… tick`.
- `ops/abmahner/README.md`: `tick`, `AGENCY_PY_CMD`, `suppress_pg.py`,
  Node-Testaufruf.
- Tests: 21 neue Python-Tests, 4 neue Node-Tests (alle erst rot, dann grün).

## Tests

- `python3 -m unittest discover -s ops/abmahner/test`: 42/42 grün.
- `node --test ops/abmahner/test/pitchlane_delete.test.mjs`: 10/10 grün.
- Repo-Suite `DATA_ROOT_DIR=$(mktemp -d) npm test`: 142/142 grün.

## Ungeprüft

- Echte Close-/Gemini-/Instantly-/Pitchlane-/Mux-Antworten (nur Fakes).
- Echter CDP-Lauf gegen Chrome + Dashboard; systemd-Timer/LaunchAgent;
  `AGENCY_PY_CMD`-Pfad gegen echte DB (nur Fake-Skripte).
- Altfälle-Fixture weiter grün, aber keine neuen Realfälle gegengeprüft.

## Restrisiken

- Gemini-Fehlklassifikation kann weiter falsch sperren/löschen (Protokoll +
  Backup mitigieren); PDF-Anhänge ungelesen (`shortcut` im Code).
- `verify`-HEAD auf Pitchlane-Links könnte bei Bot-Schutz fälschlich
  auffallen; dann Handprüfung per Alarm.
- Protokollstatus jetzt `gelöscht` (mit ö) statt `geloescht`; Auswertungen
  mit altem String anpassen.

## Schritte für den Controller

1. `/opt/abmahner-waechter/` um `suppress_pg.py` ergänzen, Service-Unit mit
   `tick` übernehmen, `AGENCY_PY_CMD` statt `AGENCY_PSQL_CMD` setzen
   (z. B. `docker exec -i agency-anreicherung-api python3`).
2. Einmal `tick --dry-run --since <alt>` prüfen, dann Timer laufen lassen.
3. Air-Job aktualisieren (`ABMAHNER_SSH` als einfacher Befehl mit Leerzeichen).

## Nachtrag A1c: rechtliche Sperre siegt + `sperren`-Befehl

- `suppress_pg.py`: `ON CONFLICT (email_normalized)` /
  `(normalized_domain) DO UPDATE` setzt weiche Quellen (`blacklist_sync`,
  `close_blacklist_webhook`, `pitchlane_existing`, …) auf
  `legal_abmahnung_auto` hoch und hängt den Abmahn-Beleg per
  `raw || jsonb_build_object('abmahnung', EXCLUDED.raw)` an (Mails mit
  `updated_at=now()`); bestehende `legal_*` bleiben per
  `WHERE source NOT LIKE 'legal\_%'` unverändert. Stdout: eine Zeile
  `{"inserted":n,"upgraded":n,"unchanged":n}` via
  `RETURNING (xmax = 0)`, ohne Werte.
- `abmahner_waechter.py`: `agency_suppress` gibt die Zählung als Dict
  zurück (`None` bei altem Container-Skript ohne Ausgabe, tolerant gegen
  kaputtes stdout); neuer Befehl `sperren --datei <json> [--dry-run]`
  für `{"eindeutig": [...]}` oder reine Liste aus
  `{"partei","mails","domains","beleg"}` — gleiche Sperre wie `run`
  (`_sperren`: Instantly + Agentur-DB), gleiche Filter (Freemail nie als
  Domain, Ausschlüsse, Plattform-Subdomains), kein Löschen, kein Alarm
  außer bei Fehler (Exit 1), `--dry-run` zeigt nur Anzahlen.
- Tests: 17 neu (7 `test_suppress_pg.py`, 10 Wächter), erst rot, dann
  grün: `python3 -m unittest discover -s ops/abmahner/test` 59/59,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: `suppress_pg.py` auf dem Server ersetzen, dann einmal
  `sperren --datei abmahner-liste.json --dry-run` prüfen und ohne
  `--dry-run` nachtragen. Ungeprüft: echtes Postgres-Verhalten des
  Upserts (nur Fake-`psycopg`); Restrisiko: wiederholte Sperre
  überschreibt `raw.abmahnung` (nur der jüngste Beleg bleibt).

## Nachtrag A1d: Befunde aus dem ersten Live-Trockenlauf (06.11.)

- `_http_json` setzt bei `body` jetzt `Content-Type: application/json`
  (außer der Aufrufer gibt einen eigenen an) — fixt Gemini-HTTP-400;
  betrifft alle POSTs (Gemini, Instantly).
- `crm_activities(skip, limit, since)` filtert serverseitig per
  `date_created__gt=<Cursor bzw. --since>` und liefert
  `(Aktivitäten, has_more)`; `run` blättert nach `has_more` statt nach
  Seitenlänge (1000er-Deckel umgangen, clientseitiger Zeitfilter bleibt).
- `run` schreibt bei Fehlern in jedem Modus
  `Abmahner-Wächter: <Schritt>: <Fehler>` auf stderr (ohne Werte und
  Schlüssel); Echtbetrieb alarmiert weiter gedrosselt wie bisher.
- Tests: 8 neu (erst rot, dann grün):
  `python3 -m unittest discover -s ops/abmahner/test` 67/67,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: nichts zu tun außer neu deployen; nächster
  `--dry-run` zeigt Fehlerursachen direkt auf stderr.

## Nachtrag A1e: Netz-Ausreißer stoppen den Lauf nicht mehr (06.11.)

- `_http_json` versucht Zeitüberschreitung/Verbindungsfehler, HTTP 429
  und 5xx bis zu 3-mal (Pause 2 s / 6 s, in Tests per `_sleep`
  ersetzt); andere 4xx sofort zurück. Gemini-Aufrufe mit 120 s
  Zeitlimit, alle anderen weiter 30 s.
- Neue `StepError(RuntimeError)` mit `.step`; alle `Clients`-Methoden
  werfen sie (Netzfehler via `_http_step`, Statusfehler direkt);
  `_error_step` nimmt `.step`, sonst Heuristik wie bisher, sonst
  `unbekannt` (Netz-`OSError` ohne Schritt → `unbekannt`, Datei/DB
  weiter `ac_delete`). Live-Befund Timeout→`ac_delete` damit behoben.
- `http_get`/`http_head` unverändert fehlertolerant (Timeout = kein
  Beleg, kein Abbruch).
- Tests: 9 neu (erst rot, dann grün):
  `python3 -m unittest discover -s ops/abmahner/test` 76/76,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: nur deployen. Ungeprüft: echte 429/5xx/Timeout-Antworten
  der Anbieter (nur lokale Server + Mocks).

## Nachtrag A1f: Gift-Aktivität blockiert den Wächter nicht mehr (06.11.)

- Neue Zustandstabelle
  `activity_failures(activity_id, count, last_step, last_at)`:
  scheitert eine Aktivität im Echtbetrieb, Zähler +1, Lauf endet wie
  bisher (Exit ≠ 0, Cursor steht, gedrosselter Schritt-Alarm). Ab dem
  3. gescheiterten Lauf derselben Aktivität: genau einmal
  `ops-alert` „Abmahner-Wächter: Aktivität \<id> (\<datum>, Betreff
  \<max. 80 Zeichen>) lässt sich nicht auswerten (\<schritt>). Bitte
  von Hand prüfen.“, Aktivität als `übersprungen` markiert, Cursor
  läuft darüber hinaus, Lauf geht weiter (Exit 0, wenn der Rest
  gelingt). Für die übersprungene Aktivität wird nichts gesperrt
  oder gelöscht; der Einmal-Alarm steht vor dem Zähler-Commit, damit
  ein gescheiterter Alarm im nächsten Lauf wiederholt wird.
- `--dry-run` läuft bei Aktivitätsfehlern weiter: Eintrag mit
  `status: fehler` (`id`, `date`, `schritt`) in der Ergebnisdatei,
  Exit 0 nach Schreiben; kein Zähler, kein Alarm. CRM-Fehler
  brechen den Dry-Run weiter mit Exit 1 ab.
- stderr bei Aktivitätsfehlern jetzt
  `Abmahner-Wächter: <schritt>: Aktivität <id>: <fehler>`
  (A1d-Test an den neuen Vertrag angepasst).
- `gemini_classify`: `generationConfig.thinkingConfig.thinkingBudget
  = 0`, Text auf 8.000 Zeichen gekürzt, Betreff (erste Zeile, steht
  in `activity_text` vorn) immer vollständig.
- Tests: 3 neu (erst rot, dann grün):
  `python3 -m unittest discover -s ops/abmahner/test` 79/79,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: nur deployen (neue Tabelle entsteht von selbst).
  Ungeprüft: echte `thinkingBudget`-Wirkung auf Latenz/Qualität;
  Langzeitverhalten des Zählers (Erfolgsfall räumt alte Zeilen
  nicht ab — unschädlich, da der Cursor darüber hinausläuft).
  Restrisiko: Abmahner-Hinweis in einer übersprungenen Aktivität
  bleibt bis zur Handprüfung unwirksam (Alarm nennt id/Datum).

## Nachtrag A1g: Meldungen nach der neuen Benachrichtigungsregel (06.11.)

- `Clients.alert(text, handlung=False)`: mit `handlung=True` wird
  `[OPS_ALERT_BIN, "--handlung", text]` aufgerufen, sonst wie bisher
  ohne Flag. Neue Env `OPS_ALERT_HANDLUNG` (Standard `0`): solange
  `0`, wird auch bei `handlung=True` ohne Flag gesendet (die alte
  `ops-alert`-Fassung kennt das Flag nicht); ab `1` mit Flag.
- Nur zwei Handlungsmeldungen (`handlung=True`), als ganze Sätze ohne
  IDs und Fachbegriffe, mit Link `KANZLEI_LEAD_URL` (Standard
  `https://app.agentur-consulting.de/crm/leads/<KANZLEI_LEAD_ID>`):
  unklarer Abmahner („Neue Abmahnung von …“, einmal je Partei, mit
  Kandidat / „eine dieser Websites: a, b“ / „Bitte nenne mir die
  Website von …“) und nicht auswertbare Aktivität („Eine Nachricht
  der Kanzlei vom TT.MM.JJJJ („Betreff, max. 60 Zeichen“) …“, einmal
  beim 3. Fehlschlag). Alle anderen Meldungen (technische Fehler,
  `verify`-Abweichungen, Pitchlane-Fehler) bleiben ohne Flag im
  Journal, Drosselung wie bisher.
- A1f-Test an den neuen Gift-Satz angepasst (fester Beispieltext).
- Tests: 6 neu (erst rot, dann grün):
  `python3 -m unittest discover -s ops/abmahner/test` 85/85,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: deployen; `OPS_ALERT_HANDLUNG=1` erst setzen, wenn die
  neue `ops-alert`-Fassung mit `--handlung` installiert ist (sonst
  scheitert der Aufruf). Ungeprüft: echte neue `ops-alert`-Fassung
  (nur Fake-Binär). Restrisiko: bei mehreren Parteien in einer
  Aktivität nennt der Satz alle kommagetrennt.

## Nachtrag A1h: Wächter fällt nie still aus (06.11.)

- Erfolgsstempel: jeder vollständig erfolgreiche `run` (Echtbetrieb,
  Exit 0) setzt `meta.last_success_at` (UTC); Dry-Run stempelt nie.
  Ein Fund ohne bestätigte Sperre bleibt Fehler (Exit ≠ 0, Cursor
  steht) — galt schon, jetzt zusätzlich per Test festgeschrieben.
- Kein `except …: pass` mehr im Python-Code (per Test verboten):
  GIF-fehlt→`suppress` mit Warum (wie Mux-404 Erfolg); Alarm- und
  Protokollfehler in `sperren`/`queue-report`/`tick` gehen nach
  stderr (Journal) statt ins Nichts; jede tolerierte Stelle trägt
  einen Warum-Kommentar. `gemini_ground_domains` wirft bei
  ungültiger Antwort jetzt `StepError` statt `[]`.
- Neuer Befehl `totmann` (braucht nur `STATE_DIR`): `last_success_at`
  älter als `TOTMANN_STUNDEN` (Standard 2,5) oder fehlend →
  `ops-alert --handlung` mit dem Totmann-Satz, Exit 1; sonst Exit 0
  ohne Meldung. Erstbetrieb: ohne Stempel erst Alarm, wenn
  `meta.installed_at` (setzt der erste `tick`, nie Dry-Run) älter
  als die Grenze ist.
- `verify`: Pitchlane-Auftrag älter als 6 h (statt 24 h) →
  Air-Handlungssatz, ungedrosselt (Drossel 1×/24 h übernimmt
  `ops-alert`), keine Entwarnung. Wiedergefundene Videos bleiben
  technisch + gedrosselt wie bisher.
- systemd: Haupt-Unit mit `OnFailure=…-totmann.service`; neue
  `…-totmann.service` (`totmann`, `OnFailure=…-notfall.service`) und
  `…-totmann.timer` (`OnCalendar=*:30`); neue
  `…-notfall.service` ohne Python (direkt `ops-alert --handlung`
  mit demselben Totmann-Text, bytegleich geprüft).
- CRM-Sperre vorbereitet, Standard aus: `CRM_BLOCK_STATUS_ID` leer =
  aus; gesetzt sucht `_sperren` je eindeutigem Abmahner Leads per
  `GET /lead/?query=email:"<mail>"` bzw. Domain und setzt per
  `PUT /lead/<id>/ {"status_id": …}`; Fehler = Lauf-Fehler, der
  Kanzlei-Lead wird nie angefasst (id-Vergleich, Duplikate
  entdoppelt).
- Tests: 17 neu (erst rot, dann grün), 2 an den neuen Vertrag
  angepasst (stale→Air-Satz, Drossel nur noch für technische
  Probleme):
  `python3 -m unittest discover -s ops/abmahner/test` 102/102,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: Skript + alle vier Units deployen, beide Timer enablen;
  `TOTMANN_STUNDEN` nur bei Bedarf setzen; `CRM_BLOCK_STATUS_ID`
  vorerst leer lassen. Ungeprüft: echte Timer/`OnFailure`-Kette,
  echte 24-h-Drossel in `ops-alert`, echte CRM-Suche/`PUT`
  (nur Fakes). Restrisiken: Domain-Suche ohne URL-Filter kann
  fachfremde Leads treffen (vor dem Einschalten prüfen); bei
  kaputtem `ops-alert` selbst hilft nur externes Monitoring.

## Nachtrag A1i: Harte Fristen, damit kein Abruf den Wächter festhält (06.11.)

- Befund: Trockenlauf hing ~3 h in `http_get` (Impressum-Abruf) an
  einer einzigen tröpfelnden Verbindung; `urlopen(timeout=20)`
  begrenzt nur einzelne Socket-Operationen, kein langsames
  Weitertröpfeln.
- `http_get`/`http_head`: Gesamtfrist je Abruf (Standard 25 s,
  `HTTP_FETCH_BUDGET`, in Tests klein einstellbar); Lesen in kleinen
  Blöcken mit Zeitprüfung, Abbruch → „kein Beleg“ (`""` bzw.
  `None`) wie bisher. Höchstens 800 KB (`HTTP_FETCH_MAX_BYTES`),
  Rest wird abgeschnitten. Nur `text/html`/`text/plain`/fehlender
  Content-Type werden gelesen, alles andere (z. B. PDF) sofort
  „kein Beleg“.
- `_http_json`: Gesamtfrist je Versuch (Standard `timeout + 10 s`,
  `HTTP_JSON_BUDGET_EXTRA`, per `budget=` einstellbar), Größenlimit
  20 MB (`HTTP_JSON_MAX_BYTES`, Content-Length-Vorprüfung plus
  Zählung beim Lesen); Überschreitung zählt wie Zeitüberschreitung
  (`TimeoutError`, Retry bis 3 Versuche bleibt). Fehlerbodys
  werden begrenzt mitgelesen.
- systemd-Backstop: `TimeoutStartSec=50min` (Haupt-Unit) bzw.
  `5min` (Totmann-Unit); Abbruch → Fehler → `OnFailure`-Kette.
  Hinweis: nicht `RuntimeMaxSec` (aus dem Auftragstext) — das
  greift bei `Type=oneshot` nicht für die Startphase, nur
  `TimeoutStartSec` begrenzt dort den Lauf.
- Fake `_Resp` in den Tests ehrt jetzt den Datei-Vertrag
  (größenbeachtendes `read`, `getheader`); keine Testaussage
  geändert.
- Tests: 6 neu (erst rot, dann grün, lokale 127.0.0.1-Server):
  `python3 -m unittest discover -s ops/abmahner/test` 108/108,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 10/10.
- Controller: Skript + beide Units deployen (`systemctl daemon-reload`
  nicht vergessen). Ungeprüft: echte `TimeoutStartSec`-Kette,
  Verhalten an echten tröpfelnden Servern (nur lokale Fakes).
  Restrisiko: ein Server, der schon die Antwortköpfe ewig
  tröpfelt, hält noch `urlopen` selbst fest — fängt nur der
  systemd-Backstop (50 min); Leseschleife und Größenlimits
  decken alles ab Antwortbeginn ab.

## Nachtrag A1j: Befunde der unabhängigen Prüfung (06.11.)

Quelle: Workflow-Prüfung (5 Prüfer + 5 Skeptiker), Abschnitte
„Zuständig: ac-video“. Umsetzung vertikal je Punkt (TDD: erst rot, dann
grün), ein Commit je Punkt (`c7f1f39`…`072309a` auf
`muse/abmahner-waechter`).

- P1 Sperren vor Video-Suche: `_sperren` läuft je belegter Partei vor
  `find_ac_hits`/`find_pitchlane_hits`; Pitchlane-Ausfall verhindert die
  Sperre nicht mehr.
- P2 Sperrfehler nie aufgeben: neue Tabellen `pending_blocks` und
  `pending_video_search`; jeder `run` arbeitet sie zuerst ab. Solange
  `pending_blocks` nicht leer ist: kein `last_success_at`, Exit ≠ 0.
  Gift-Logik (3 Läufe → überspringen) nur noch für Erkennungsfehler
  (CRM-Lesen, Gemini, Instantly-Suche); Sperr-/Löschfehler rücken den
  Cursor vor und werden über Pending erneut versucht. Eintrag älter
  als 2 h → Handlungsmeldung „Abmahner-Sperre prüfen“.
- P3 Mehrere Abmahner: jede belegte Partei einzeln sperren, nur
  unbelegte als Frage; Fragen in `unklar_fragen`, täglich wiederholt
  (gleicher Text), Schlüssel je normalisierter Partei.
- P4 Cursor mit Überlappung: lesen ab Cursor − 24 h, Duplikate über
  `processed_activities`, Cursor nie über jetzt.
- P5 CRM-Sperre exakt: Treffer nur bei exakter Mail, exakter
  Mail-Domain oder exaktem Host von `lead.url` (Volltext nur
  Kandidaten); je Treffer `PUT` (Status + optional `CRM_LEGAL_FIELD`),
  ANWALTSFALL-Notiz nur wenn keine da, danach Read-back per GET.
  `CRM_BLOCK_STATUS_ID` und `AGENCY_PY_CMD` sind Pflicht
  (`REQUIRED_RUN`), Kanzlei-Lead nie angefasst. CRM-Schreibfehler
  laufen als Schritt `crm_sperre` (nie Gift).
- P6 Bestätigung: Instantly-Read-back per GET nach jedem POST;
  erste `suppress_pg`-stderr-Zeile ins Journal; `verify` prüft 1×/Tag
  alle `legal_%`-Werte gegen die volle Instantly-Blockliste und trägt
  Fehlende nach (Handlung nur wenn etwas fehlte). `failed` und
  Verify-Abweichungen sind Handlungsmeldungen, `failed` zählt in der
  6-h-Prüfung, Stale-Check läuft vor der Verify-Schleife, eigener
  Stempel `meta.verify_success_at`, `totmann` meldet auch bei
  Verify-Stempel älter als 26 h (eigener Satz).
- P7 Gemini robuster: `enum` für `art`/`rolle`, Normalisierung vor dem
  Vergleich; Rückfallnetz (Stichwort/PDF, einmal je Nachricht, nur
  wenn gar keine Abmahner-Person erkannt wurde). README berichtigt.
- P8 Ausschlüsse nur an Domain-Label-/Wortgrenzen (feste Liste
  bleibt); Feeder-Suche per SQL-`LIKE` mit `LIMIT 200`, kurze
  Nadeln/Einzelwörter nur als ganzes Wort, max. 10 Kandidaten;
  Instantly-`leads/list` als zusätzliche Kandidatenquelle (nur
  lesend, Fehler = Erkennungsfehler).
- P9 LeadCore-Sperre: `LEADCORE_PSQL_CMD` (Pflicht), Mails nur als
  sha256-Hash, Werte als psql-Variablen, SQL per stdin, Read-back
  `SELECT 1`; `sperren --datei` schreibt LeadCore mit.
- P10 Air-Login: bei leerer Queue höchstens 1×/24 h Token-Check im
  eigenen Tab (Stempeldatei auf dem Air), bei fehlendem/abgelaufenem
  Token `air-login-fehlt` → Handlungsmeldung; Tab immer zu, Token nie
  ausgegeben. Neuer CLI-Befehl `air-login-fehlt`.
- Doku: README (Ablauf, Pflicht-Env, Tabellen, Meldungen, was
  ignoriert wird) nachgetragen. Units unverändert (Fristen bleiben
  `TimeoutStartSec`).
- Tests: je Punkt rot/grün an bestehenden Nahtstellen; 9 alte Tests
  an den neuen Vertrag angepasst (Reihenfolge, Pending statt
  Cursor-Stehen, Exakt-Treffer, Handlungs- statt Journalmeldungen,
  `alt-09` → `rueckfall` wegen „Keine Abmahnung“ im Text).
  `python3 -m unittest discover -s ops/abmahner/test` 152/152,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 13/13.
- Controller: Skript + `suppress_pg.py` + Air-Job deployen; Env um
  `CRM_BLOCK_STATUS_ID` (Blacklist-Status), `AGENCY_PY_CMD`,
  `LEADCORE_PSQL_CMD` und optional `CRM_LEGAL_FIELD` ergänzen; keine
  Unit-Änderung nötig. Ungeprüft: echte CRM-Suche/PUT/GET/Notiz
  (Formate `notes`, `email:"@domain"`), echte Instantly-Antwortformen
  (GET/POST/`leads/list`), echtes LeadCore-Schema, echter Auth0-Token-
  Aufbau (`expiresAt`), echte 24-h-Drossel, echte Timer-Kette.
  Restrisiken: Schadensersatz-/Unterlassungs-Fälle ohne Personen
  landen im Rückfallnetz (einmalige Frage); Video-Suchfehler nach
  bestätigter Sperre sind nur Journal + Pending (kein Totmann);
  `failed`-Videos brauchen Handlöschung; Anwaltskanzleien in eigener
  Sache bleiben ausgenommen.

## Nachtrag A1k: Fehlgriffe aus dem Live-Trockenlauf (06.11.)

Quelle: Trockenlauf über 231 Kanzlei-Aktivitäten seit 01.09.
(`SPEC-A1k-trockenlauf.md`). Umsetzung vertikal je Punkt (TDD: erst
rot, dann grün), ein Commit auf `muse/abmahner-waechter`.

- P1 Zwei-Schlüssel-Regel: Automatisch gesperrt/gelöscht wird nur,
  wenn Gemini die Partei als `abmahner` in
  `abmahnung|unterlassung_werbung|schadensersatz_spam` einstuft
  **und** Betreff/Text/Anhangnamen ein Stichwort enthalten
  (`ZWEI_SCHLUESSEL_RE` auf gefaltetem Text: `abmahn|unterlass|`
  `unzulässig… (E-Mail-)Werbung|Werbe-E-Mail|spam|Zustellung einer`
  `Nachricht|rechtsanwaltliche Vertretung|zedent|Entschädigung`
  `wegen|Sperrliste|Werbewiderspruch`). Fehlt das Stichwort, wird
  die belegte Partei wie unklar gefragt (gleicher Handlungstext,
  täglich wiederholt); Status `unklar`. Das Rückfallnetz
  (`RUECKFALL_RE`) bleibt unverändert.
- P2 Behörden und Rechtsportale nie als Abmahner-Domain: neue
  Listen `BEHOERDEN_ENDUNGEN` (`gv.at`, `gov`, `bund.de`,
  `admin.ch`, `europa.eu`, `bundesnetzagentur.de`, `bsi.bund.de`),
  Label-Prüfung `gov`/`justiz` (deckt auch `gov.uk`-Formen ab) und
  feste Liste `RECHTSPORTALE` (8 Domains, u. a. `jurawelt.com`,
  `lto.de`) — eine Stelle: `_excluded_domain`, gilt damit für
  Mails, Domains, Kandidaten und Nachtrag-Sperren.
- P3 `www.` wird in `_norm_domain` entfernt (eine Stelle);
  Mail-Domains laufen dort ebenfalls durch (`prove_person`,
  CRM-/Instantly-Kandidaten, CRM-Exakt-Treffer); Duplikate fallen
  über die bestehenden Mengen/`seen`-Prüfungen weg.
- P4 Konsistenz je Partei: folgt aus P1 + vorhandenem
  Partei-Schlüssel — dieselbe normalisierte Partei wird je Lauf
  höchstens einmal gefragt (`unklar_fragen`, 24-h-Drossel), auch
  wenn sie in einer Nachricht Beleg hat und in einer anderen
  nicht.
- README (Ablauf, Ausschlussliste) an den neuen Vertrag
  angepasst; ein alter Test (`thread-1`) bekam ein Stichwort im
  Fixture-Text (Zweck: Cursor-Überlappung, unverändert).
- Tests: 5 neue (`A1kTrockenlauf`, echte Trockenlauf-Fälle,
  Personen anonymisiert): Pilotprojekt fragt statt sperrt,
  `fb.gv.at` nie gesperrt (trotz Impressum-Beleg), `jurawelt.com`
  nicht mitgesperrt, `www.` entdoppelt, gleiche Partei fragt
  einmal.
  `python3 -m unittest discover -s ops/abmahner/test` 157/157,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 13/13.
- Controller: Skript deployen, keine Env-/Unit-Änderung.
  Ungeprüft: echter Trockenlauf über die 231 Aktivitäten (erwartet:
  Pilotprojekt/Behörde/Portal-Fälle werden Fragen statt Sperren),
  echte Schreibweisen der Stichwörter (z. B. „Sperr-Liste“,
  „Werbe-Widerspruch“ mit Bindestrich treffen nicht). Restrisiko:
  echte Abmahnung ohne Stichwort im Text (nur im PDF) wird nur
  gefragt statt gesperrt — gewollt (lieber eine Frage zu viel).

## A1l Review-Befunde (35c1c0c → HEAD)

Schwer: Mehrparteien-Pending (alle belegten Parteien zuerst in
`pending_blocks` + `pending_video_search`, eine Transaktion; Drain stellt
Video-Suche sicher), Sperr-CRM als `crm_sperre` (nie Gift), Instantly mit
`starting_after`/`next_starting_after` (kein `page`), Notizen via
`GET /activity/note/?lead_id=…` (kein `notes` im Lead), Rechtsfeld flach
(`custom.cf_…`), Air-Token-Check mit Reload + 30-s-Warte + 401→Loginmeldung,
Chrome-zu→`air-chrome-fehlt`, Frage-Retry bei Alertfehler (unklar + Rückfall
über `unklar_fragen`), `sperren` mit Pflicht-Env wie `run`.
Falsche Sperren: Deckel 10 Kandidaten gesamt (CRM→Feeder→Instantly→Websuche),
Rechtsberufe-Regex je Label (ra/rae/rechtsanw…/anwalt…/kanzlei…/inkasso…/
justiz/gericht…/notar…), Aktivitäts-ID nie im Gemini/Stichwort-Text.
Meldungen: Instantly-Lücke nur Journal, Pitchlane-Handsatz ohne IDs/Codes
(failed + verify), `quittieren --partei/--video` (Claude nach Chat-Antwort),
`KANZLEI_LEAD_URL` Pflicht ohne Fallback.
Aufräumen: `_crm_req`, `_bl_wert`, `_ausstand`, gemeinsame Stichwortliste;
`__pycache__`/`*.pyc` aus Git + `.gitignore`.
Tests: `python3 -m unittest discover -s ops/abmahner/test` 179/179,
`node --test ops/abmahner/test/pitchlane_delete.test.mjs` 17/17.
Ungeprüft: Live-Formate (Instantly-Paging, Notiz-API, flaches Rechtsfeld,
Auth0-`expiresAt`/Refresh) nur per Fake belegt; echter Reload/401/Chrome-zu
auf dem Air; echte Quittier-Läufe. Restrisiko: <60-s-Token löst Reload auch
bei gesundem Refresh aus (einmalig, dann Löschung).

## A1m Fehlgriffe aus Trockenlauf 6 + Live-Lauf (a1ccd61 → HEAD)

Je Befund erst roter Regressionstest mit dem echten Fall, dann die
kleinste Korrektur (TDD, 10 Commits, nur Stdlib).
- Wir nie Abmahner: Name/Firma mit `heeg`, `agentur consulting`
  (Bindestrich = Leerzeichen), `alexander heeg`, `melina schneider`,
  `alla ghazaryan` gilt als `wir`; Personen ohne Name und Firma
  verworfen — in `_relevant_persons` und als Guard in `prove_person`
  (Abmahntext-Domains bleiben reine Kandidaten mit nicht-leerem,
  nicht-eigenem Namen).
- Eigene Domains hart aus: `OWN_DOMAINS`-Env (kommagetrennt,
  Pflicht für run/tick/sperren/known-import) plus feste Liste (neu:
  `kunden-auf-knopfdruck.de`, auch Subdomains); Kandidaten, deren
  Impressum Heeg/Agentur Consulting nennt, gelten als eigen
  (7-Tage-Cache `domain_owner_cache`) — nie Beleg, nie Frage.
  Eigene Mail-Domains gehören ins Env (kein Impressums-Abruf im
  Mail-Pfad; der exakte URL-Zähler-Test bleibt grün).
- Gemini deterministisch: `generationConfig.temperature = 0`
  (neben thinkingBudget 0).
- Bekannte Abmahner zuerst: `known_parties` (norm_partei, Mails,
  Domains, Quelle, seit), gefüllt aus jeder erfolgreichen Sperre
  (run, Pending-Drain, Nachtrag) plus einmalig per
  `known-import --datei <json>`; Treffer (Partei- oder Alias-Norm)
  übernimmt die Werte ohne Kandidatensuche und Frage.
- Rückfallnetz ruhig: Frage nur bei Zwei-Schlüssel-Stichwort und
  ohne Stoppwort im Betreff (`rückforderung|forderung|mahnbescheid|
  rechnung|zahlung|vergleich|insolvenz|trustpilot`) und ohne bekannte
  Partei im Betreff; PDF allein fragt nicht mehr (`RUECKFALL_RE`
  entfernt).
- Unklar-Frage: höchstens 3 Kandidaten, nur mit Nachnamen- oder
  Firmenwort-Treffer im Impressum, sonst Website-Variante.
- Air-Idle-Check: nach `complete` 5 s warten, Token lesen,
  abgelaufen → Reload + bis 30 s erneut prüfen, erst dann
  `air-login-fehlt` (gleiche `tokenOk`-Regel wie vor dem Löschen).
- CRM-Kandidatensuche: Anfrage von Sonderzeichen gesäubert;
  HTTP-400 einer Quelle leert nur sie; Sperrpfad-400 bleibt
  `crm_sperre`-Fehler mit Pending.
- Abnahme: `test/fixtures/dryrun6_regression.json` (6 Fälle:
  Chrometrix/eigene Domain, Reiner/sinnlose Kandidaten,
  hela.com/dds-produktion.de ohne Namensnennung, Behörde, Portal,
  namenloser Abmahner) — keine eigene/Behörden-/Portal-Domain je
  belegt; Rot auf a1ccd61 belegt (`eindeutig` für die eigene Domain),
  grün auf HEAD.
- Tests: `python3 -m unittest discover -s ops/abmahner/test` 203/203,
  `node --test ops/abmahner/test/pitchlane_delete.test.mjs` 18/18.
  Drei alte Tests an den Spec angepasst (PDF fragt nicht, zwei
  Phrasen-Fixtures mit Nachnamen-Treffer).
- Controller: Skript + Air-Job deployen, `OWN_DOMAINS` in
  `/etc/abmahner-waechter.env` setzen (Pflicht, sonst Exit 1),
  einmal `known-import --datei` mit den belegten Sperren füttern.
  Ungeprüft: echte Trockenlauf-6-Wiederholung, echte
  Gemini-Determiniertheit bei Röller-Texten, echter Idle-Reload auf
  dem Air, echte CRM-400-Anfrage. Restrisiko: unbekannte eigene
  Domain ohne Env-Eintrag und ohne Heeg/Agentur-Impressum wird nicht
  erkannt; Stoppwort im Betreff unterdrückt die Rückfallfrage auch
  bei echter Abmahnung im Thread (gewollt: lieber still als
  sinnlos — unklare Personen fragen weiterhin).

## A1o Befunde aus Trockenlauf 7 (db31627 → HEAD)

- Befund 1 (falsche Sperre): „Fwd: Pilotprojekt
  (erfolgsbasiert)“ sperrte eine Geschäftspartner-Domain,
  „Unser Zeichen: 26/08196“ (Urheberhinweis „unerlaubte
  Verwendung geschützter Materialien“) zwei fremde Domains —
  das Stichwort stand jeweils nur im Text. Ab jetzt sperrt
  und löscht der Wächter nur noch automatisch, wenn das
  Rechtsanspruchs-Stichwort im Betreffkern steht (ohne
  AW:/WG:/Re:/Fwd:-Ketten); sonst höchstens Frage.
  Urheber-Hinweise (geschützter Materialien, Urheberrecht,
  Bildrechte, Lizenz) sind auch im Betreff nie automatisch.
- Befund 2 (bekannte Abmahner nicht erkannt): „Name
  (Firma)“-Einträge trafen weder volle Namen noch
  „Nachname, Vorname“, Titel- oder Nur-Nachname-Betreffe —
  Rückfallnetz und Unklar fragten unnötig. Neue
  Normalisierung (ohne Klammern/Rechtsformen/Titel,
  gefaltet, Nachname gedreht) für `known_parties`,
  Betreff und Gemini-Namen; Treffer bei vollem
  Schlüssel (a) oder eindeutigem Nachnamen mit passendem
  oder fehlendem Vornamen (b), mehrdeutig heißt kein
  Treffer. Gilt für `prove_person` und Rückfallnetz;
  bekannte Parteien lösen keine Unklar-Frage mehr aus
  (Status `ignoriert` statt Sperre ohne Betreff-Stichwort).
- Zwei alte Tests an den neuen Vertrag angepasst:
  `alt-03` („Unser Zeichen: …“, Stichwort nur im Text)
  ist jetzt `unklar` statt `eindeutig` (Erwartung und
  Fixture); A1jCursor-Thread trägt ein Betreff-Stichwort,
  damit er weiter „verarbeitet“ belegt. `quittieren`
  löst übergangsweise auch vor-A1o-Schlüssel.
- Tests: `python3 -m unittest discover -s
  ops/abmahner/test` 222/222 (10 neue A1o-Tests, rot auf
  HEAD belegt), `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs` 18/18.
  Controller: kein Re-Import nötig (alte Schlüssel
  treffen weiterhin; doppelte Zeilen gleicher Werte
  zählen als eine Partei). Ungeprüft: echte
  Trockenlauf-7-Wiederholung mit den Live-Daten.
  Restrisiko: Nur-Nachname in langem Betrefftext kann
  wegen Positionsstrenge weiter fragen (sichere
  Richtung); Firmenname aus Klammerzusatz („Name
  (Firma)“) trifft allein nicht; ue-Umschrift
  („Krueger“) faltet nicht auf „Krüger“.

## A1p Befunde aus Trockenlauf 8 (23ad9a3 → HEAD)

- Befund 1 (falsche Sperre über Ortsnamen): „Re:
  Sperrliste: Homburg Marketing GmbH“ belegte neben
  `homburg-marketing.de` auch `koi-homburg.de` und
  `wolf-webentwicklung.de`, deren Impressum nur das
  Wort „Homburg“ nennt. Zwei Korrekturen: (a) Einwort-
  Firmenkern zählt nur noch mit Rechtsform direkt
  daneben (unabhängig von der Wortlänge; ohne Form
  in der Angabe zählt jede Rechtsform); Mehrwortkerne
  weiter als ganze Wortfolge. (b) Steht im Betreff
  ein Firmenname mit Rechtsform, ersetzt er Geminis
  Kurzform derselben Firma für Beleg und Partei-
  Schlüssel — nur wenn die Kurzform darin enthalten
  ist und die Betreff-Firma nicht die eigene (sonst
  würde „Budow ./. Heeg Consulting GmbH“ den
  Abmahner neutralisieren).
- Befund 2 (Rückfall-Fragen zu bekannten
  Abmahnern): Betreffe mit Nur-Nachname („Budow“,
  „Röller, Noah“, „Dr. Kay Stankov“ u. a.) fragten,
  weil der (b)-Abgleich nur das letzte Betreff-Wort
  prüfte (A1o-Restrisiko). Jetzt gilt ein Betreff-
  Wort (≥ 4 Buchstaben), das genau einem bekannten
  Nachnamen entspricht, als bekannte Partei — keine
  Rückfall- und keine Unklar-Frage; mehrdeutige
  Nachnamen fragen weiter. Bekannte Werte werden bei
  Betreff-Stichwort gesperrt wie bisher (Test).
  Unterdrückte Unklar-Fälle bleiben im Dry-Run als
  `unklar` sichtbar (nur die Frage entfällt).
- Tests: 8 neu (`A1pBekannterNachname`,
  `A1pHomburg`, erst rot, dann grün):
  `python3 -m unittest discover -s ops/abmahner/test`
  230/230, `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs` 18/18.
  Controller: nichts zu tun (kein Re-Import nötig).
  Ungeprüft: echte Trockenlauf-8-Wiederholung mit
  den Live-Daten. Restrisiko: Kurznachnamen (< 4,
  z. B. „Neu“) fragen weiter (gewollt); Betreff-Wort
  trifft auch Firmen-Schlusswort („Consulting“),
  Eindeutigkeit schützt nur vor Mehrdeutigkeit, nicht
  vor Zufallswörtern.

## A1q Befunde aus Trockenlauf 9 (45d4a33 → HEAD)

- Befund 1 (Anwaltsdomain belegt): „AW:
  Unvollständige Abmahnung - Seiten 4 bis 6 fehlen“
  belegte `certalege.eu` (Kanzlei CERTA LEGE,
  gegnerischer Anwalt) als eindeutig — das
  Domain-Label-Muster kennt diesen Namen nicht. Jetzt
  trägt jede Kandidaten- und Abmahntext-Domain eine
  Rolle aus einer Stelle (`_domain_rolle`, wie
  bisher Eigen-Domain): Nennt das (gefaltete)
  Impressum `Rechtsanwalt|Rechtsanwältin|…|Kanzlei|…
  |Notar|Inkasso|zugelassen bei` (Wortgrenzen), gilt
  sie als Rechtsberufs-Domain und wird wie eine
  eigene übersprungen — nie Beleg, nie Frage, also
  auch nie Sperre und nie Löschung. Die Rolle steht
  7 Tage in `domain_owner_cache` (neue Spalte
  `rolle`: `recht`; Alt-DBs per ALTER migriert);
  `_ist_eigene_domain` delegiert dorthin.
- Befund 2 (Firmen-Schlusswort als Nachname):
  `_nachname_im_betreff` nahm `k[-1]` jedes
  Schlüssels, auch „consulting“ aus Firmen — fast
  jeder Kanzlei-Betreff enthält „Heeg Consulting
  GmbH“. Jetzt zählen nur Personen-Schlüssel
  (mind. 2 Wörter, kein Rechtsformrest, Schlusswort
  nicht in der Firmenwortliste); Firmenwörter und
  eigene Namensteile sind nie Nachname, und die
  Betreff-Tokens werden vorher um „Heeg Consulting
  GmbH“ bereinigt. „Chrometrix Consulting GmbH“
  allein fragt wieder; „Budow“ schweigt weiter.
- Tests: 3 neu (`A1qRechtsberufDomain`,
  `A1qPersonenNachname`, beide Befunde erst rot,
  Guard grün): `python3 -m unittest discover -s
  ops/abmahner/test` 233/233, `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs` 18/18.
  Controller: kein Re-Import nötig; vor-A1q-
  Cache-Zeilen ohne Rolle gelten bis TTL-Ablauf —
  bei Bedarf `DELETE FROM domain_owner_cache
  WHERE domain='certalege.eu'`. Ungeprüft: echte
  Trockenlauf-9-Wiederholung mit den Live-Daten.
  Restrisiko: Mails an Rechtsberufs-Domains ohne
  Label-Treffer belegen weiter (kein Impressum-
  Abruf je Mail); Nachtrag-Sperre prüft keine
  Impressum-Rolle (manuell geprüfter Pfad);
  ae-Umschrift („Rechtsanwaelte“) faltet nicht;
  Firmenwortliste endlich (sichere Richtung: fragt
  eher).

## A1r Rollenprüfung auch für Mail-Domains (Trockenlauf 10) (ff2377c → HEAD)

- Befund: „AW: Unvollständige Abmahnung - Seiten 4
  bis 6 fehlen“ belegte `certalege.eu` (Kanzlei
  CERTA LEGE) weiter als eindeutig — Gemini
  lieferte `henkel@certalege.eu` als Abmahner-Mail,
  Mail-Domains belegten direkt ohne die
  Impressum-Rollenprüfung (lief nur für
  Kandidaten-Domains).
- Fix an der gemeinsamen Ursache: neue Stelle
  `_domain_verworfen` (Env-/feste Listen,
  Label-Muster via `_excluded_domain`,
  Impressum-Rolle `eigen`/`recht` via
  `_domain_rolle` mit 7-Tage-Cache). Jede Domain
  aus Mail, Abmahntext, Kandidat oder
  `known_parties` läuft hindurch (`_clean_mails`,
  `_bekannte_werte`, Kandidaten-Schleife,
  `_sperren_filter`). Rolle `eigen`/`recht` →
  Domain und alle Mails dieser Domain verworfen
  (nie Beleg, nie Sperre, nie Löschung).
  Freemail-Mails bleiben gültig (keine
  Domainprüfung, keine Kandidatensuche).
- `sperren --datei` und `known-import` (jetzt
  mit Clients) wenden dieselbe Prüfung an;
  verworfene Werte nur als Anzahl auf stderr
  (`N Werte verworfen`, keine Werte).
  `known-import` ohne Clients bleibt
  listen-basiert (Altaufrufe/Tests).
- Tests: 5 neu (`A1rMailDomainRolle`, erst rot:
  2 FAIL + 1 ERROR, 2 Gegenproben grün):
  Anwalts-Mail nicht belegt (Cache `recht`),
  normale Firmenmail belegt, Env-eigene Mail
  verworfen ohne Abruf, sperren/known-import
  verwerfen + melden Anzahl ohne Werte. Zwei
  alte Tests isoliert (Cache vorbefüllt, Zweck
  unverändert): A1e-Timeout-Zähler,
  A1m-bekannt-ohne-Suche.
  `python3 -m unittest discover -s
  ops/abmahner/test` 238/238, `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs`
  18/18. Controller: nichts zu tun (kein
  Re-Import; alte Cache-Zeilen gelten bis TTL;
  Nachtrag mit eigen/recht-Werten meldet Anzahl
  auf stderr). Ungeprüft: echte
  Trockenlauf-10-Wiederholung. Restrisiko:
  Erstkontakt je Mail-Domain löst
  Impressum-Abrufe aus (dann 7 Tage Cache);
  ae-Umschrift faltet weiter nicht;
  ungültige Importwerte zählen in der Anzahl
  mit.

## A1s CRM-Sperre über POST /legal_block/ (d10eb7b → HEAD)

- Neue Route (live seit 07.11.): je ein
  `POST {CRM_API_BASE}/legal_block/` pro
  belegter Mail (`kind=email`) und Domain
  (`kind=domain`), Body strikt
  `{"kind","value","source"}` mit
  `source="abmahner-waechter <TT.MM.JJJJ>"`,
  Basic Auth, Timeout 120 s. Danach ein
  `GET /legal_block/` als Read-back (einmal
  je Sperre, für alle Werte der Partei):
  fehlt ein Wert (klein, mit passendem
  `kind`), Fehler `crm_sperre` → Pending wie
  bisher. Trigger setzt Status + Felder.
- Filter in `_crm_sperren` (defensiv,
  zusätzlich zum Beleg): Freemail-Domains
  nie als `domain`; Rolle `eigen`/`recht`
  via `_domain_verworfen` nie an die Route;
  Freemail-Mails als `email` erlaubt.
  `sperren --datei` nutzt dieselbe Route.
- Entfallen: `CRM_BLOCK_STATUS_ID` (aus
  `REQUIRED_RUN`), Status-`PUT`,
  `crm_lead_set_status`/`crm_lead_get`,
  `CRM_LEGAL_FIELD`/`_feld_wert`; `sperren`
  braucht immer `CRM_API_BASE`/`CRM_API_KEY`.
  ANWALTSFALL-Notiz nur noch wenn
  `CRM_ANWALTSFALL_NOTIZ=1` (sonst keine;
  Prüfung/Dedup wie bisher, Kanzlei-Lead
  nie). README angepasst.
- Tests: 8 neu (`A1sLegalBlock`, erst rot:
  1 FAIL, dann grün): POST-Body exakt ohne
  Zusatzfelder, Timeout/Auth/GET-Vertrag,
  400/403 → Fehler + Pending, Read-back
  fehlt → Pending, Freemail/eigen/recht nie
  gesendet, Idempotenz (2. Lauf 200, kein
  Fehler), `sperren --datei`, keine Notiz
  ohne Opt-in. Alt-Tests angepasst (Notiz
  nur mit Opt-in, Sperrschritt/400 über
  Route, Timeout-Zähler +3 Aufrufe,
  Pflicht-Envs ohne Status-ID) bzw.
  entfernt (PUT/Exakt/Flachfeld, 7 Fälle).
  `python3 -m unittest discover -s
  ops/abmahner/test` 239/239, `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs`
  18/18. Controller: `CRM_BLOCK_STATUS_ID`
  und `CRM_LEGAL_FIELD` aus dem Env
  entfernen (ungenutzt); nur bei Wunsch
  `CRM_ANWALTSFALL_NOTIZ=1`. Ungeprüft:
  Live-Route (keine Netzaufrufe), echte
  400/403/Read-back gegen Live-CRM.
  Restrisiko: GET einmal je Partei (nicht
  je Tick mit N Parteien — sonst Batch
  nötig); POST-Retry bei Timeout bis
  3×120 s; GET ohne Paginierung; Route
  sperrt global (Kanzlei-Ausschluss nur in
  der Notiz-Suche).

## A1u Zweitdomains mitsperren + A1t-Merge (8cdd86e → HEAD)

- Zuerst `muse/abmahner-air-a1t` (eb5e48e, nur
  `air/pitchlane_delete.mjs` + Test: `expiresAt` auf oberster Ebene)
  in `muse/abmahner-waechter` gemergt (8cdd86e, konfliktfrei).
- Nach dem Erstbeleg jeder Abmahner-Domain D: Start-,
  erste Impressum- und erste Kontaktseite (max. 3, Fristen wie
  bisher) nach Mail-Adressen scannen. Jede andere Mail-Domain Z
  (nicht Freemail/Plattform, nicht per `_domain_verworfen`
  eigen/recht/ausgeschlossen) ist Zweitdomain, wenn ihr Impressum
  (gleiche `_impressum_match`-Logik) Name/Firma nennt oder ihre
  Impressum-Final-URL (`Clients.http_final_url`, HEAD mit
  Redirect-Folge, Fake-fallback Request-URL) mit Ds
  Impressum-Final-URL übereinstimmt. Belegte Z (max. 5 je Partei)
  plus ihre Mails erweitern den Record vor Pending/Sperre:
  alle Ziele inkl. `POST /legal_block/`, Video-Suche/Löschung,
  Protokoll- und Queue-Grund „Zweitdomain von D“, danach auch in
  `known_parties`. Sonst je Partei+Z einmal die Handlungsfrage
  „Auf der Website von <Partei> steht auch <Z>. Gehört diese
  Website ebenfalls zu <Partei>? Bitte antworte im Chat mit Ja
  oder Nein: <Link>“ (24-h-Dedup wie unklar, `quittieren
  --partei` räumt mit ab). Entscheidung je (D,Z) 7 Tage in
  `zweitdomain_cache` (neue Tabelle in `open_state`).
- Bekannte Parteien bleiben abruffrei (kein Scan; Zweitdomains
  kamen beim Erstbeleg mit und sind danach selbst bekannt).
- Tests: 6 neu (`A1uZweitdomains`, erst rot: 4 FAIL + 1 ERROR,
  Negativkontrolle grün): Reiner-Echtfall (`alexreiner.de` +
  Mail gesperrt, Video gelöscht mit Protokoll-Grund, kein Alarm,
  Cache-Zeile), Webdesigner-Footer fragt exakt einmal (keine
  Sperre, Quittieren räumt), eigen/recht-Footer ignoriert,
  gleiche Impressum-URL ohne Namensmatch sperrt, Cap 5 (6.
  fragt), Cache ohne Neuabruf. 1 Alt-Test isoliert
  (A1e-Timeout-Zähler: +4 Scan-Abrufe mit Timeout 25, Zweck
  unverändert). `python3 -m unittest discover -s
  ops/abmahner/test` 245/245, `node --test
  ops/abmahner/test/pitchlane_delete.test.mjs` 22/22.
  Controller: nichts zu tun (neue Tabelle entsteht von selbst).
  Ungeprüft: Live-Weiterleitung `alexreiner.de` →
  Reiner-Impressum (nur Fake-Final-URL getestet), echte
  HEAD-Final-URLs je Server. Restrisiko: später neu auftauchende
  Zweitdomains bekannter Parteien werden nicht erkannt (nur
  Erstbeleg scannt); Namensmatch folgt der bestehenden strengen
  Impressum-Logik (Zweifelsfall → Frage statt Sperre).
