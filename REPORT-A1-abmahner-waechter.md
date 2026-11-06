# REPORT A1: Abmahner-Wächter

## Aufbau

- `ops/abmahner/abmahner_waechter.py` (Python 3.12, nur Stdlib): `run`
  liest neue Close-Aktivitäten des Kanzlei-Leads, ordnet sie per Gemini ein
  (`abmahnung|unterlassung_werbung|schadensersatz_spam` + `rolle=abmahner`),
  filtert hart (eigene Domains, Anwalts-/Inkasso-/Gerichtsliste +
  `anwalt|recht|kanzlei|inkasso|justiz|gericht`, Freemail nie als Domain),
  belegt Kandidaten-Domains per Impressum (Quellen: Abmahntext, CRM-Leadsuche,
  Feeder-DBs, Gemini-Websuche). Eindeutig = genau ein Datensatz mit ≥ 1 Mail
  oder Domain. Dann: Instantly-Sperre + optional Agentur-`suppressed_*`
  (psql-Variablen, kein String-Concat), ac-video-Suche (exakter Host/Mail),
  Protokoll vor dem Löschen, ein Backup pro Lauf, Transaktion
  `outbox→events→video_identifiers→videos`, GIF weg, Mux-DELETE (204/404 ok),
  HEAD muss 404 liefern. Pitchlane-Treffer landen eindeutig je Video-ID in
  `pitchlane_queue`. Unklar → genau ein deutscher `ops-alert` pro Fall, kein
  Sperren/Löschen. Fehler → Cursor steht, Alarm max. 1×/Art/Stunde, Exit ≠ 0.
  `queue-export` (claimed, 2-h-Timeout), `queue-report` (200 = erledigt,
  sonst Fehler + Zähler), `verify` (Pitchlane-Suche leer + HEAD 404, Alarm bei
  Abweichung oder > 24 h offen). Zustand: `STATE_DIR/state.sqlite`,
  Protokoll `protokoll.csv`, Dry-Run-Berichte `dryrun-<ts>.json`.
- `ops/abmahner/air/pitchlane_delete.mjs` (Node 22, nur eingebaut): holt die
  Queue per ssh (`ABMAHNER_SSH`), öffnet einen eigenen CDP-Tab, löscht jedes
  Video einzeln per `DELETE /api/videos/<id>` im Seitenkontext (Token bleibt
  in der Seite, 250 ms Abstand, nur `Runtime.evaluate`), schließt den Tab
  immer, meldet per `queue-report`. IDs gegen
  `^[A-Za-z0-9_-]{10,40}$` geprüft; ohne Chrome/Login keine Löschung, Exit ≠ 0.
- `ops/abmahner/deploy/` (service + stündlicher Timer mit `run && verify`,
  `EnvironmentFile`), `ops/abmahner/air/*.plist` (15 Min, Vorlage, nicht
  installiert), `ops/abmahner/README.md` (Betrieb, Env, Rückweg, Fallen).

## Tests

- `python3 -m unittest discover -s ops/abmahner/test`: 21 Tests, alle grün.
  Decken alle 13 Akzeptanzkriterien ab, inkl. Trockenlauf-Abgleich gegen
  `test/fixtures/altfaelle.json` (7 Abmahnungen verschiedener Art +
  4 Nicht-Fälle, anonymisiert, `.example`; exakte Domain-/Mail-Mengen,
  keine Anwalts-/Kunden-Domains). Fakes nur an den Außengrenzen, SQLite echt.
- Air-Job: 6 Tests (`node --test` im `test/`-Ordner oder Dateipfad direkt;
  `node --test <verzeichnis>/` expandiert auf diesem Node nicht), alle grün.
- Bestehende Suite grün: `npm test` 142/142. `src/`, `deploy/`, `data/`
  unverändert, keine neuen Abhängigkeiten, keine Secrets gelesen.

## Ungeprüft

- Echte Close-/Gemini-/Instantly-/Pitchlane-/Mux-Antworten (nur Fakes; Feld-
  namen der Close-Aktivitäten können in echt abweichen und fallen dann auf
  „unklar“ + Alarm zurück, was gewollt ist).
- Echter CDP-Lauf gegen Chrome + Pitchlane-Dashboard (nur gefälschtes Ende).
- systemd-Timer und LaunchAgent (Vorlagen, nicht installiert).
- `AGENCY_PSQL_CMD`-Pfad gegen echte DB (nur Fake; SQL folgt der Spec).

## Restrisiken

- Gemini-Fehlklassifikation: falsche Eindeutigkeit löscht/sperrt fälschlich.
  Mitigiert durch harten Filter + Impressumsbeleg + Protokoll + Backup.
- PDF-Anhänge werden nicht gelesen (`shortcut` im Code); steht der Abmahner
  nur im PDF, bleibt der Fall unklar und alarmiert.
- Pitchlane-DELETE mit 404 (bereits weg) bleibt „Fehler“ und eskaliert nach
  24 h per `verify`-Alarm zur Handprüfung.
- `verify` entfällt, solange `run` in derselben Stunde scheitert (Fehleralarm
  kommt trotzdem).

## Schritte für den Controller

1. `/etc/abmahner-waechter.env` (0600) mit allen Pflichtwerten füllen
   (siehe README), Skript nach `/opt/abmahner-waechter/`, Units aktivieren.
2. Einmal `run --dry-run --since <alt>` gegen echte APIs prüfen, dann Timer
   laufen lassen (Erstlauf setzt nur den Cursor).
3. Air: Chrome mit `--remote-debugging-port=9222`, Pitchlane eingeloggt,
   `ABMAHNER_SSH` in der plist anpassen, LaunchAgent laden, Log beobachten.
