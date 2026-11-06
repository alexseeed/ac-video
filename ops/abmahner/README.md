# Abmahner-Wächter

Stündlicher Server-Job plus 15-Minuten-Air-Job. Liest neue Aktivitäten beim
Kanzlei-Lead im CRM, erkennt Abmahner per Gemini, belegt Mail/Domain,
sperrt eindeutige Fälle hart (Instantly, optional Agentur-DB), löscht ihre
ac-video-Videos direkt und ihre Pitchlane-Videos über eine Warteschlange.
Unklares und Fehler gehen per `ops-alert` raus.

## Dateien

- `abmahner_waechter.py` – Server-Job, nur Python-Stdlib. CLI: `run
  [--dry-run] [--since ISO]`, `queue-export`, `queue-report` (JSON auf
  stdin), `verify`.
- `air/pitchlane_delete.mjs` – Air-Job, nur Node-eingebaut. Holt die
  Warteschlange per ssh, löscht im eigenen Chrome-Tab je Video einzeln per
  `DELETE /api/videos/<id>`, meldet zurück.
- `air/com.agentur-consulting.abmahner-pitchlane.plist` – LaunchAgent-Vorlage
  (15 Min, nur Vorlage, nicht installiert).
- `deploy/abmahner-waechter.service`, `deploy/abmahner-waechter.timer` –
  systemd, stündlich, `run && verify`.
- `test/` – `test_abmahner_waechter.py` (unittest), `pitchlane_delete.test.mjs`
  (`node --test`), Fixtures unter `test/fixtures/` (anonymisiert, `.example`).

## Env (`/etc/abmahner-waechter.env`, 0600, setzt der Controller)

Pflicht für `run`: `CRM_API_BASE`, `CRM_API_KEY`, `KANZLEI_LEAD_ID`,
`GEMINI_API_KEY`, `INSTANTLY_API_KEY`, `PITCHLANE_API_KEY`, `MUX_TOKEN_ID`,
`MUX_TOKEN_SECRET`, `AC_VIDEO_DB`, `AC_VIDEO_GIF_DIR`. Optional:
`GEMINI_MODEL` (Standard `gemini-3.8-flash`), `AC_VIDEO_PUBLIC_BASE`,
`FEEDER_STATE_DBS` (kommagetrennt, nur lesend), `AGENCY_PSQL_CMD`,
`STATE_DIR` (Standard `/var/lib/abmahner-waechter`), `OPS_ALERT_BIN`.
Air-Job: `ABMAHNER_SSH` (ssh-Basisbefehl bis zum Skript), `ABMAHNER_CDP`
(Standard `http://127.0.0.1:9222`). Fehlt eine Pflichtvariable: Exit 1 mit
Namen, nie Werten.

## Betrieb

1. Skript nach `/opt/abmahner-waechter/abmahner_waechter.py`, Units nach
   `/etc/systemd/system/`, `systemctl daemon-reload`, Timer enablen.
2. Erstlauf setzt nur den Cursor (Altfälle sind erledigt). Trockenlauf für
   alte Fälle: `run --dry-run --since 2026-01-01T00:00:00+00:00`.
3. Air: Chrome mit Remote-Debugging (`--remote-debugging-port=9222`) und
   eingeloggtem Pitchlane-Dashboard; LaunchAgent laden. Ohne Login/Chrome:
   keine Löschung, Exit ≠ 0, Aufträge werden nach 2 h neu vergeben.
4. Zustand: `STATE_DIR/state.sqlite` (Cursor, Queue, Alarme),
   `STATE_DIR/protokoll.csv` (jede Löschung, vor dem Löschen geschrieben),
   Backups unter `<db-ordner>/backups/`.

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
- PDF-Anhänge werden nicht gelesen (`shortcut` im Code); meldet Gemini
  nichts, bleibt der Fall unklar und geht per Alarm raus.
- `cal.meetergo.com` u. ä. Plattform-Subdomains zählen nie als Treffer der
  Hauptdomain; Freemail-Domains werden nie als Domain gesperrt/gesucht.
- `verify` läuft im Timer nach `run`; scheitert `run`, entfällt `verify`
  diese Stunde (Fehleralarm kommt trotzdem).

## Tests

`python3 -m unittest discover -s ops/abmahner/test` und im
`ops/abmahner/test/`-Ordner `node --test` (bzw. die Testdatei direkt;
`node --test <verzeichnis>/` expandiert auf diesem Node nicht).
