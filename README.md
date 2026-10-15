# ac-video · Phase 1

Lokaler Renderer und selbst betriebene Pitchlane-kompatible API mit SQLite, Landingpages, Beacon-Tracking und persistenter Webhook-Outbox. Node 22.23+, ffmpeg/ffprobe mit `h264_videotoolbox` und vorhandenes Chromium erforderlich. Kein Deployment in Phase 1.

## Lokal starten

```sh
npm ci
export DATA_DIR=/Volumes/Untitled/Codex/pitchlane-clone-20261015/data
export PUBLIC_BASE_URL=http://127.0.0.1:3000
export API_KEYS=local-development-api-key
export WORKER_TOKEN=local-development-worker-token
export INTERNAL_VIEW_TOKEN=local-development-preview-token
npm start
```

Die obigen Werte sind ausschließlich lokale Beispiele. Die Anwendung lädt keine `.env` und liest keine Secretdateien. `API_KEYS` ist eine Kommaliste; Header `X-Api-Key` wird zeitkonstant geprüft. Der Server lauscht standardmäßig auf `127.0.0.1:3000`; `HOST` und `PORT` überschreiben dies. Datenverzeichnisse müssen innerhalb des oben angegebenen Phase-1-Datenroots liegen; Symlink-Ausbrüche werden verworfen. SQLite läuft mit WAL und Foreign Keys.

CLI ohne globale Installation: `PATH="$PWD/bin:$PATH"` setzen oder `./bin/campaign`, `./bin/worker`, `./bin/webhooks` verwenden. Alternativ `npm run campaign -- …` bzw. `npm run worker -- …`.

```sh
export SERVER_URL=http://127.0.0.1:3000
export CAMPAIGNS_DIR="$DATA_DIR/campaigns"
campaign push "$CAMPAIGNS_DIR/<campaign-id>"
campaign render-test "$CAMPAIGNS_DIR/<campaign-id>" --website http://127.0.0.1:8080
webhooks list
# Erst bei später ausdrücklich autorisiertem echten Mux-Betrieb:
# MUX_TOKEN_ID und MUX_TOKEN_SECRET in der Prozessumgebung bereitstellen.
# worker once  oder  worker run
```

`campaign.json` entspricht [SPEC-phase1.md](../SPEC-phase1.md). Assets liegen relativ dazu auf dem Air. Die Verzeichnisnamen unter `CAMPAIGNS_DIR` müssen den Kampagnen-IDs entsprechen. `campaign push` prüft vorhandene Assets, relative Pfade, Basisvideo mit Video-/Audiostream, lückenlose Seiten, framegenaue Grenzen und Landing-URLs und überträgt nur Vorlage und gemessene Dauer an `PUT /admin/campaigns/:id` (Bearer `WORKER_TOKEN`). Weder Video noch Bilder werden auf den API-Server geladen. Bei Änderungen Vorlage erneut pushen; der Worker verweigert abweichende lokale Vorlagen.

## Konfiguration

| Variable | Bedeutung / Standard |
|---|---|
| `DATA_DIR` | Phase-1-Datenroot, optional ein Unterverzeichnis; Standard wie oben |
| `PUBLIC_BASE_URL` | Öffentlicher Origin einschließlich Port; erforderlich für Server |
| `API_KEYS` | Gültige API-Keys, Kommaliste |
| `WORKER_TOKEN` | Bearer-Authentifizierung für Worker und Campaign-Push |
| `INTERNAL_VIEW_TOKEN` | Interne trackingfreie Vorschau |
| `HOST`, `PORT` | Server-Bindung, Standard `127.0.0.1`, `3000` |
| `SERVER_URL` | API-Server-Origin für CLI/Worker, ohne `/api/public/v1` |
| `CAMPAIGNS_DIR` | Lokale Vorlagen und Assets, Unterordner je ID |
| `MUX_TOKEN_ID`, `MUX_TOKEN_SECRET` | Ausschließlich Worker, HTTP Basic Auth |
| `RENDER_PARALLEL`, `SCREENSHOT_PARALLEL`, `UPLOAD_PARALLEL` | Standard 2 / 3 / 3 |
| `WORKER_BATCH_SIZE` | Jobs pro Claim, Standard 8 |
| `KEEP_OUTPUT` | `1` behält lokale MP4s, ansonsten nach Verarbeitung löschen |
| `CHROMIUM_EXECUTABLE` | Optionaler vorhandener Chromium-Pfad; auf macOS wird vorhandener Headless-Shell-Cache erkannt |
| `MUX_BASE_URL` | Nur für lokale Fake-Mux-Tests; Standard `https://api.mux.com` |

Temporäre Browserprofile, npm-Cache, SQLite, Screenshots, Rendercache, Ausgaben und Mux-Ledger liegen unter `DATA_DIR` bzw. dem Phase-1-Datenroot. Es wird kein Browser heruntergeladen. `node_modules` enthält die installierten Programmbibliotheken im Repo.

## Datenfluss und API

1. Kampagne lokal validieren und pushen. `/campaigns`, `/schema`, `/schemas` und `/lead-schema-mapping` leiten das Website-Variablenschema aus den Pages ab. Ohne Leadmapping liefern die betreffenden Lead-Schema-Routen 404.
2. Einzelvideo oder Batch unter `/api/public/v1/campaigns/:id/videos` bzw. `/videos/import[/v2]` anlegen. Originalzeilen einschließlich unbekannter/DFY-Felder bleiben erhalten. Leadmapping ergänzt kanonische Variablen; ein gemapptes `website` belegt fehlende Website-Pages. `importId` macht wiederholte Imports idempotent, `duplicateIdentifierField` verhindert neue Videos/Renderjobs für vorhandene Werte. Feldnamen bleiben case-sensitive.
3. Worker claimt Jobs für 30 Minuten; jeder Claim zählt einen Versuch. Abgelaufene Leases werden beim nächsten Claim frei, nach drei Versuchen ist der Job `failed`. `complete` und `fail` erfordern zusätzlich die ausgegebene `leaseToken`; alte Worker können keine neu geclaimten Jobs überschreiben. Wiederholtes identisches `complete` bleibt ohne doppelte Events erfolgreich.
4. Pro Vorlagen-/Assethash AAC und statische Videosegmente cachen. Personalisierte Websites einmal pro URL und Lead aufnehmen, CMP-Schichten per CSS ausblenden, Seiten auf 8000 px begrenzen und mit runder Facecam rendern. Alle Segmente nutzen identische H.264-Parameter, starten mit IDR und werden ohne Neukodierung verbunden. ffprobe prüft Framezahl, Frame-/Audiopaketkontinuität, IDRs und Dauer.
5. Direct Upload zu Mux: Basic, 1080p, öffentliche Playback-ID und Video-ID als `passthrough`; erst `ready` wird abgeschlossen. Uploadabsicht, Upload-/Asset-ID und Ergebnis werden lokal atomar gespeichert und nach Neustart wiederverwendet. Ein unklarer Create-Ausgang ohne sichtbaren Passthrough-Treffer bleibt gesperrt (`mux_create_ambiguous`), um doppelte kostenpflichtige Uploads zu verhindern; später anhand Mux abgleichen. Terminale Uploadfehler dürfen neu versucht werden.
6. `/video/:shortId` liefert escaped HTML, gepinnten `@mux/mux-player@3.6.2`, CTA und optionale Calendly-Einbettung. Nur passende `campaign.domain` wird ausgeliefert, ansonsten gilt der Origin aus `PUBLIC_BASE_URL`. GIF/JPG-Routen leiten mit festen Parametern und langem Cache zu Mux um.
7. Erst ein an die Seite und signierte Session gebundener JS-Beacon erzeugt Views. Play erzeugt STARTED, mindestens 95 % FINISHED. VIEWED/STARTED sind je Session 30 Minuten dedupliziert, FIRST-Ereignisse je Video einmalig. GET, bekannte Bot-UAs, fehlende/ungültige Beacons und interne Vorschau zählen nicht. `?internal=<INTERNAL_VIEW_TOKEN>` setzt ein HttpOnly-Cookie und leitet auf die URL ohne Token zurück.
8. Globale und kampagnengebundene Hooks erhalten persistierte Payloads. Eine Zustelllease verhindert paralleles Claiming derselben Outbox-Zeile; POST JSON, Timeout 10 s, keine Redirects, Erfolg ausschließlich 2xx. Wiederholung nach 1 / 5 / 30 min / 2 / 12 h, nach dem sechsten Fehlschlag `dead`. Payload und Ereigniszeit bleiben bei Retries unverändert. Queryparameter erscheinen nur bei authentifiziertem `GET /webhooks` unmaskiert; die CLI maskiert sie.

Alle 13 öffentlichen Operationen und zehn Trigger sind implementiert. Zusätzlich sind `GET /campaigns/:id/videos?limit=100&offset=0` mit `count/renderedCount/videos` sowie Query-`apiKey` für belegte Legacy-Aufrufer aus dem [Integrationsvertrag](../research/integration-contract.md) vorhanden. Keine privaten App-Endpunkte werden nachgebildet. `GET /webhooks?campaignId=…` filtert nach Kampagne.

## Bewusste Unterschiede und Beweisgrenzen

- `videoFileUrl` ist die öffentliche HLS-URL `https://stream.mux.com/{playbackId}.m3u8`, keine zusätzliche MP4-Rendition. Das vermeidet deren zusätzliches Storage; die Spec erlaubt HLS. Thumbnail-HTML hat das exakt vorgegebene Format, Titel und URLs sind darin escaped.
- Webhook-POST/PUT-Antworten lassen `webhookUrl` aus, obwohl OpenAPI sie nennt: Die strengere Spec erlaubt Klartextziele nur in authentifiziertem GET. DELETE liefert 204.
- Für beide Renderflags entscheidet `queueAllVideosForRender` vor `renderTestVideo`; die Herstellerbeschreibung ist widersprüchlich. Ohne Queueflag wird kein regulärer Renderjob gestartet. Bei Duplikaten wird kein zusätzlicher Renderjob angelegt; numerische `upserted` bleibt bei Batch-Dedupe 0. Einzelvideo-Upsert aktualisiert die Daten desselben Videos ohne ein fertiges Video erneut zu rendern.
- Variablenschema umfasst die Website-Pages dieser Phase. Kein Editor, keine privaten Status-/Lead-Endpunkte und keine weiteren Pitchlane-Page-Typen. Fehler-/Statusformen außerhalb der öffentlichen OpenAPI und belegter Empfänger bleiben unbekannt. Zusätzliche Payload-Aliase bedienen bekannte Leser; eine vollständige native Bytegleichheit unbekannter Vendor-Payloads ist mangels Originalfixtures nicht beweisbar.
- Der Screenshot-Scroll bildet keine laufenden Websiteanimationen oder vollständiges dynamisches Nachladen ab. Statische URL-Inhalte werden bis zum nächsten Vorlagen-/Assethashwechsel wiederverwendet.
- Retryzustellung kann Empfängerseiteneffekte wiederholen. Oktober-Handler, W5 und direkte Clay-/Zapierziele haben keinen zugänglichen vollständigen Vertrag. Bestehende Callback-Ziele müssen später aus autorisierter Konfiguration übernommen werden; kein automatischer Import echter Ziele.
- Mux-Livequalität, echte CDN-/Player-/Calendly-Nutzung, VPS/Traefik, DNS/TLS, fremde CMPs und Dauerlast sind offline nicht verifiziert. Öffentliche Playback-IDs sind entsprechend der Spec öffentlich; die Hostprüfung schützt nur die eigene Landingpage.

## Offline prüfen

```sh
npm test
npm run compat
npm run check
node_modules/.bin/tsx scripts/render-acceptance.ts
node_modules/.bin/tsx scripts/landing-acceptance.ts
```

Der Render-Akzeptanzhelfer erzeugt eine synthetische 12-s-Aufnahme mit Ton, Bild und lokaler Website und führt den wirklichen Befehl `campaign render-test … --website http://127.0.0.1:…` aus. MP4, drei Segmentbilder und Zeitmessung landen unter `data/render-tests/`, CLI-Ausgabe unter `data/acceptance-cli.log`.

Der Landing-Helfer prüft Desktop und 390 px Mobil ohne Überlauf sowie Tastaturfokus und echte JS-Beacons. Screenshots liegen unter `data/landing-acceptance/`. Mux-Player und Poster sind dabei lokale Fakes; keine externe Medienanfrage wird durchgeführt.

`npm run compat` kopiert Agency und Cockpit ohne `.env*`, Secretdateien, Symlinks, Dependencies oder Caches nach `data/compat/`. Agency-Extraktionspräfixe werden AST-isoliert vor Konfiguration/DB/Providern ausgeführt; Cockpit nutzt den vorhandenen Parser, n8n seine unveränderten Normalizer via `node:vm`. Empfänger laufen mit `env -i`, nur lokalem `TMPDIR` und geprüftem macOS-Netzwerkverbot. Der Harness benötigt die in der Spec genannten lokalen Repos sowie macOS `sandbox-exec`. Er verändert die Quellen nicht. Ergebnis: `data/compat/report.json`.
