# Abmahner-Wächter

Stündlicher Server-Job plus 15-Minuten-Air-Job. Liest neue Aktivitäten beim
Kanzlei-Lead im CRM, erkennt Abmahner per Gemini, belegt Mail/Domain,
sperrt eindeutige Fälle hart (Instantly, optional Agentur-DB), löscht ihre
ac-video-Videos direkt und ihre Pitchlane-Videos über eine Warteschlange.
Technisches geht per `ops-alert` nur ins Journal; nur zwei
Handlungsmeldungen erreichen Menschen (siehe Meldungen).

## Dateien

- `abmahner_waechter.py` – Server-Job, nur Python-Stdlib. CLI: `run
  [--dry-run] [--since ISO]`, `queue-export`, `queue-report` (JSON auf
  stdin), `verify`, `tick` (run, dann verify, Exit ≠ 0 wenn eins scheitert),
  `sperren --datei <json> [--dry-run]` (Nachtrag aus `{"eindeutig": [...]}`).
- `suppress_pg.py` – läuft im Container `agency-anreicherung-api` (dortiges
  `psycopg` + `SUPABASE_DB_URL`), parametrisierte Agentur-Sperre.
- `air/pitchlane_delete.mjs` – Air-Job, nur Node-eingebaut. Holt die
  Warteschlange per ssh (ohne Shell, argv), wartet auf Pitchlane-Origin +
  `readyState`, löscht im eigenen Chrome-Tab je Video einzeln per
  `DELETE /api/videos/<id>`, meldet zurück.
- `air/com.agentur-consulting.abmahner-pitchlane.plist` – LaunchAgent-Vorlage
  (15 Min, nur Vorlage, nicht installiert).
- `deploy/abmahner-waechter.service`, `deploy/abmahner-waechter.timer` –
  systemd, stündlich, `tick`.
- `test/` – `test_abmahner_waechter.py` (unittest), `pitchlane_delete.test.mjs`
  (`node --test`), Fixtures unter `test/fixtures/` (anonymisiert, `.example`).

## Env (`/etc/abmahner-waechter.env`, 0600, setzt der Controller)

Pflicht für `run`: `CRM_API_BASE`, `CRM_API_KEY`, `KANZLEI_LEAD_ID`,
`GEMINI_API_KEY`, `INSTANTLY_API_KEY`, `PITCHLANE_API_KEY`, `MUX_TOKEN_ID`,
`MUX_TOKEN_SECRET`, `AC_VIDEO_DB`, `AC_VIDEO_GIF_DIR`. Optional:
`GEMINI_MODEL` (Standard `gemini-3.8-flash`), `AC_VIDEO_PUBLIC_BASE`,
`FEEDER_STATE_DBS` (kommagetrennt, nur lesend), `AGENCY_PY_CMD` (z. B.
`docker exec -i agency-anreicherung-api python3`),
`STATE_DIR` (Standard `/var/lib/abmahner-waechter`), `OPS_ALERT_BIN`.
Air-Job: `ABMAHNER_SSH` (ssh-Basisbefehl bis zum Skript), `ABMAHNER_CDP`
(Standard `http://127.0.0.1:9222`). Fehlt eine Pflichtvariable: Exit 1 mit
Namen, nie Werten.

## Betrieb

1. Skripte nach `/opt/abmahner-waechter/` (`abmahner_waechter.py`,
   `suppress_pg.py`), Units nach `/etc/systemd/system/`,
   `systemctl daemon-reload`, Timer enablen.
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
  Hauptdomain und nie als belegte Domain; Freemail-Domains werden nie als
  Domain gesperrt/gesucht (bei Freemail-Mail nur die Mail, keine Kandidaten).
- `tick` läuft im Timer: `verify` läuft auch, wenn `run` scheitert.
- Pitchlane-404 beim Löschen gilt als erledigt (danach `verify` per Suche);
  nach 5 Fehlern Status `failed` mit einmaligem Alarm, kein weiterer Export.
- `verify` prüft erledigte Pitchlane-Löschungen per Suche + HEAD auf den
  gespeicherten Pitchlane-Link (nur HEAD, kein Viewer-Ereignis).

## Meldungen

Regel: In „Benachrichtigungen“ landet nur, wozu ein Mensch konkret etwas
tun muss — einmal, als normaler deutscher Satz mit dem konkreten Schritt
und einem Link. Alles Technische (Fehler, `verify`-Abweichungen,
Pitchlane-Fehler) geht per `ops-alert` ohne Flag nur ins Journal,
Drosselung wie bisher.

Nur diese zwei Meldungen gehen mit `ops-alert --handlung "<Satz>"` an
Menschen (`ops-alert` lässt denselben Text höchstens 1× je 24 h durch):

- Unklarer Abmahner (einmal je Partei): „Neue Abmahnung von \<Partei>:
  Ich finde keine eindeutige Website. Bitte prüfe, ob \<Kandidat> zu
  \<Partei> gehört, und antworte im Chat mit Ja oder Nein: \<Link>“
  (mehrere Kandidaten: „eine dieser Websites: a, b“; ohne Kandidat:
  „Bitte nenne mir die Website von \<Partei>“).
- Nicht auswertbare Aktivität (einmal, beim 3. Fehlschlag): „Eine
  Nachricht der Kanzlei vom \<TT.MM.JJJJ> („\<Betreff, max. 60
  Zeichen>“) konnte ich nicht auswerten. Bitte prüfe, ob darin eine
  neue Abmahnung steht: \<Link>“.

Link: `KANZLEI_LEAD_URL`, Standard
`https://app.agentur-consulting.de/crm/leads/<KANZLEI_LEAD_ID>`.
`OPS_ALERT_HANDLUNG` (Standard `0`): solange `0`, sendet auch
`handlung=True` ohne Flag (die alte `ops-alert`-Fassung kennt das Flag
nicht); ab `1` mit Flag. Erst auf `1` stellen, wenn die neue
`ops-alert`-Fassung installiert ist.

## Tests

`python3 -m unittest discover -s ops/abmahner/test` und
`node --test ops/abmahner/test/pitchlane_delete.test.mjs`.
