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
