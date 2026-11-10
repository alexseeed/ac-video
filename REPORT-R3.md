# REPORT R3: Mux-Aufbewahrung 90 Tage

Branch `muse/mux-aufbewahrung`, Basis `9027abe`.
(Ersetzt den gleichnamigen Bericht zum Retry-Zwang; dessen Stand bleibt in der Git-Historie.)

## Was geändert wurde

- `src/server.ts`: `expired`-Zweig direkt nach der 404-Prüfung (unbekannte ID/fremder Host bleiben 404). Seite `GET` → 410 mit `statusPage('Dieses Video ist nicht mehr verfügbar')`, `no-store`, ohne Cookie/Beacon/Event; `HEAD` → 410 ohne Body; Thumbnails → 404.
- `src/store.ts`: `expired` als eigene Zahl in Kampagnen- (`platformCampaignRow`) und Ops-Zählung (`platformOps`) — je eine `sum`-Zeile, kein Umbau. `retry`/`cancel` lehnen `expired` bereits mit 409 ab (nur Test, kein Code).
- `test/server.test.ts`: neuer Test für 410/404/Host-404/Eventfreiheit/409/`expired`-Zählung (TDD: erst rot, dann grün).
- `test/platform-store.test.ts`, `test/platform-server.test.ts`, `test/ops.test.ts`, `test/deferred-retry.test.ts`: exakte Zählungs-Asserts um `expired: 0` ergänzt (vertraglich durch die Spec vorgegeben).
- `deploy/ac-video-aufbewahrung.py` (neu, 755, nur Standardbibliothek): löscht pro Lauf bis `--limit` (Standard 500) fällige Videos — Mux-`DELETE` (204/404 ok, sonst Fehler bei diesem Video, DB unverändert, Exit ≠ 0), GIF entfernen, dann in einer Transaktion `status='expired'` (frisch gelesenes JSON: `playbackId`/`muxAssetId`/`videoFileUrl` raus, `status`/`expiredAt` rein, Lease leer). Auswahl: `created_ms` älter als `--days` (Standard 90), Status ≠ `expired`, mit Asset oder GIF, älteste zuerst. Nie Mux-Listing, nur `muxAssetId`s aus der DB. `--dry-run` zählt ohne Creds und nennt Minuten aus `duration_sec`; sonst `MUX_TOKEN_ID`/`MUX_TOKEN_SECRET` aus Env, fehlen sie Exit 1 mit Namen. `--self-test`: 16 Prüfungen mit Fake-Mux ohne Netz (TDD: erst rot via Stub, dann grün).
- Units (neu): `ac-video-aufbewahrung.service` (oneshot, `TimeoutStartSec=1800`, `EnvironmentFile=/opt/ac-video/.env`, `OnFailure=`), `.timer` (täglich 03:40 UTC, `Persistent=true`), `-alarm.service` (`ops-alert --handlung` mit Spec-Text; `--handlung`-Vorbild ist die Abmahner-Notfall-Unit — die Wächter-Alarm-Unit hat festen Text ohne Parameter und ist nicht wiederverwendbar).
- `DEPLOYMENT.md`: Abschnitt mit Zweck, Install-Befehlen, Trockenlauf, Rückweg, Fremd-Asset-Hinweis.

## Tests

- `DATA_ROOT_DIR=<realpath tmpdir> npm test`: 143 bestanden, 0 Fehler. (Zwei Läufe davor scheiterte je einmal der lastempfindliche Chromium-Timing-Test `slow assets …` aus `test/render.test.ts` bei Load ~25 durch fremde Agenten-Läufe; unberührte Datei, isoliert 15/15 grün, kein Pfad zu dieser Änderung.)
- `npx tsc --noEmit`: sauber.
- `python3 deploy/ac-video-aufbewahrung.py --self-test`: 16 Prüfungen bestanden.

## Bewusste Entscheidungen

- Expired-Thumbnail als JSON-404 (`video_not_ready`) wie andere unfertige Videos, nicht als HTML.
- `platformStats`-Zählung (`videos`-Block) unverändert — Spec nannte nur Kampagnen-/Ops-Zählung.
- `VIDEO_STATUSES`-Filter und `renderingStatus`-Abbildung unverändert: `status=expired` filtern → 400, `renderingStatus` fehlt bei `expired` (Schlüssel entfällt statt neuer Wert ohne Vorgabe).

## Ungeprüft / Restrisiken

- Echter Timer-Lauf gegen Mux und laufende DB steht aus (nur Fake-Mux-Selbsttest); erster Produktivlauf per `--dry-run` prüfen.
- `EnvironmentFile=/opt/ac-video/.env` setzt voraus, dass die Datei dort liegt und systemd-kompatibel ist; Mux-Zugang muss dort erst ergänzt werden.
- `OnCalendar=*-*-* 03:40:00 UTC` und `--handlung`-Fassung von `ops-alert` auf dem VPS nicht verifiziert.
- Gelöschte Mux-Assets sind endgültig weg; erster Lauf holt ggf. einen Rückstand über 90 Tage alter Videos auf (begrenzt auf `--limit` je Lauf).
