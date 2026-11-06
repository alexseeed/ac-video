# R2: Alarm bei verlorenem Zuschauer-Signal — Bericht

## Umsetzung

`deploy/ac-video-waechter.py` meldet je neuem Fall genau einmal:

- **Outbox:** Steigt `outbox.rejected + outbox.dead` aus der `ops`-Antwort gegenüber
  dem gespeicherten Stand (`outboxLost`), meldet der Wächter
  `ac-video: {n} Zuschauer-Signal(e) nicht zugestellt …` mit `n` = Anstieg.
  Sinkende Summen (Aufbewahrung) werden still übernommen; bei unerreichbarem
  Server bleibt der Stand unverändert.
- **Bridge-Warteschlange:** Zählt `status IN ('dead','halted')` in `bridge_queue`
  aus `AC_VIDEO_VIEWER_QUEUE_DB` (Standard
  `/var/lib/agency-anreicherung/private/okt30k/viewer-crm-state/october_bridge_state.sqlite3`,
  nur lesend per `file:…?mode=ro`). Steigt die Summe gegenüber dem Stand
  (`bridgeDead`/`bridgeHalted`), meldet er
  `View-Bridge: {n} Zuschauer-Ereignis(se) nicht an n8n/Close weitergeleitet ({status}) …`
  mit `n` = Anstieg und `{status}` = gestiegene Status (`dead`, `halted` oder `dead, halted`).
  Fehlende/nicht lesbare DB wird still übersprungen.
- **Erster Lauf** je Zähler speichert nur den Stand (kein Alarm für die 3 bekannten Probe-Fälle).

Technik: neue reine Funktion `decide_viewer(outbox_lost, bridge, state)` neben dem
unveränderten `decide()`; Datei-/Netzzugriff nur in `main()`/`read_bridge_counts()`.
`main()` versendet bis zu zwei Meldungen und speichert erst danach (Versandfehler →
Exit 1, Zustand bleibt). `DEPLOYMENT.md` dokumentiert die neuen Meldungen und die Env-Variable.

## Geänderte Dateien

- `deploy/ac-video-waechter.py`, `test/waechter.test.ts`, `DEPLOYMENT.md`

## Prüfung

- `test/waechter.test.ts`: 19/19 grün (12 bestehende + 7 neue: Erstlauf, Anstieg einmalig,
  kein Re-Alarm, Absinken still, unerreichbar lässt Stand, Bridge-Anstieg mit Status,
  fehlende DB, Stillstand + Zuschauer im selben Lauf).
- Vollsuite: 141/142 — einziger Fehler `retry-release plist …` in
  `test/retry-release.test.ts`, auch ohne meine Änderung reproduzierbar (R1-Plist enthält
  `/ac-video-worker/app/…`, Test erwartet `/ac-video-worker/deploy/…`). Unangetastet gelassen.
- `npx tsc --noEmit -p .` grün.

## Ungeprüft / Restrisiken

- Nur gegen Fixture-DB und Fake-`ops` getestet; echte Bridge-DB und echte `ops`-Summen
  auf dem Server stehen aus.
- Beschädigte Bridge-DB (fehlende Tabelle, korrupt) wird wie eine fehlende DB still
  übersprungen — dann entgeht ein Anstieg unbemerkt.
- Verschiebt sich nur die Zusammensetzung (z. B. `dead` +1, `halted` −1 bei gleicher Summe),
  meldet der Wächter nichts, weil nur die Summe verglichen wird.
