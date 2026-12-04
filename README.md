# ac-video · Phase 4

Lokaler Renderer und selbst betriebene Pitchlane-kompatible API mit SQLite, Landingpages, Beacon-Tracking und persistenter Webhook-Outbox. Node 22.23+, ffmpeg/ffprobe mit `h264_videotoolbox` und vorhandenes Chromium sind auf dem Worker erforderlich. Der vorbereitete Servercontainer benötigt nur Node und SQLite. Es wurde nichts deployt; Vorbereitung und spätere Schritte stehen in [DEPLOYMENT.md](DEPLOYMENT.md).

## Lokal starten

```sh
npm ci
export DATA_ROOT_DIR=/Volumes/Untitled/Codex/pitchlane-clone-20261015/data/phase4
export DATA_DIR="$DATA_ROOT_DIR/server"
export PUBLIC_BASE_URL=http://127.0.0.1:3000
export API_KEYS=local-development-api-key
export WORKER_TOKEN=local-development-worker-token
export INTERNAL_VIEW_TOKEN=local-development-preview-token
export PREVIEW_SECRET=local-development-independent-hmac-secret
export DISPATCH_ENABLED=1
npm start
```

Die obigen Werte sind ausschließlich lokale Beispiele. Die Anwendung lädt keine `.env` und liest keine Secretdateien. `API_KEYS` ist eine Kommaliste; Header `X-Api-Key` wird zeitkonstant geprüft. Der Server lauscht standardmäßig auf `127.0.0.1:3000`; `HOST` und `PORT` überschreiben dies. Datenverzeichnisse müssen innerhalb des oben angegebenen Datenroots liegen; Symlink-Ausbrüche werden verworfen. Für den späteren Container setzt Compose `DATA_ROOT_DIR=/opt/ac-video/data`. SQLite läuft mit WAL und Foreign Keys. `GET /healthz` prüft den lokalen SQLite-Zugriff.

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

`campaign.json` entspricht [SPEC-phase1.md](../SPEC-phase1.md). Es kann `priority` (ganze Zahl 0–10, höher wird zuerst gerendert) und `landing.headHtml` (rohes Kopf-HTML wie ein Facebook-Pixel, nur auf der öffentlichen Seite aktiv) enthalten. Assets liegen relativ dazu auf dem Air. Die Verzeichnisnamen unter `CAMPAIGNS_DIR` müssen den Kampagnen-IDs entsprechen. `campaign push` prüft vorhandene Assets, relative Pfade, Basisvideo mit Video-/Audiostream, lückenlose Seiten, framegenaue Grenzen und Landing-URLs und überträgt nur Vorlage und gemessene Dauer an `PUT /admin/campaigns/:id` (Bearer `WORKER_TOKEN`). Weder Video noch Bilder werden auf den API-Server geladen. Bei Änderungen Vorlage erneut pushen; der Worker verweigert abweichende lokale Vorlagen.

## Konfiguration

| Variable | Bedeutung / Standard |
|---|---|
| `DATA_DIR` | Optionales Unterverzeichnis des erlaubten Datenroots; Standard ist der konfigurierte `DATA_ROOT_DIR` |
| `DATA_ROOT_DIR` | Erlaubter Datenroot; Standard `/Volumes/Untitled/Codex/pitchlane-clone-20261015/data`, Phase-4-Beispiele setzen ausdrücklich dessen Unterverzeichnis `phase4`; im Container `/opt/ac-video/data` |
| `PUBLIC_BASE_URL` | Öffentlicher Origin einschließlich Port; erforderlich für Server |
| `API_KEYS` | Gültige API-Keys, Kommaliste |
| `WORKER_TOKEN` | Bearer-Authentifizierung für Worker und Campaign-Push |
| `INTERNAL_VIEW_TOKEN` | Globale trackingfreie Betriebsvorschau; nicht an Plattformnutzer geben |
| `PREVIEW_SECRET` | Eigenes erforderliches HMAC-Secret nur im Server für zehn Minuten gültige, videogebundene Vorschau-Links; Rotation widerruft alle Tickets |
| `DISPATCH_ENABLED` | Standard aktiviert; exakt `0` pausiert neue Webhook-Zustellungen ohne Versuchsverbrauch, Outbox bleibt erhalten |
| `WEBHOOK_DNS_TIMEOUT_MS` | DNS-Timeout je Webhook-Zustellung, Standard 5000 ms; strikte ganze Zahl 100–60000, sonst Startfehler |
| `HOST`, `PORT` | Server-Bindung, Standard `127.0.0.1`, `3000` |
| `SERVER_URL` | API-Server-Origin für CLI/Worker, ohne `/api/public/v1` |
| `CAMPAIGNS_DIR` | Lokale Vorlagen und Assets, Unterordner je ID |
| `MUX_TOKEN_ID`, `MUX_TOKEN_SECRET` | Ausschließlich Worker, HTTP Basic Auth |
| `RENDER_PARALLEL`, `SCREENSHOT_PARALLEL`, `UPLOAD_PARALLEL` | Standard 2 / 3 / 3 |
| `SCREENSHOT_TIMEOUT_MS` | Gemeinsame Deadline für Navigation, Lazy-Scroll und Aufnahme, Standard 45000 ms; positive ganze Zahl |
| `AMAZON_MIN_INTERVAL_MS` | Mindestabstand zwischen Amazon-Navigationen je Rechner, Standard 60000 ms |
| `WORKER_BATCH_SIZE` | Maximale aktive Jobs im Dauerbetrieb, bei `once` Jobs pro Durchlauf; Standard 8 |
| `KEEP_OUTPUT` | `1` behält lokale MP4s, ansonsten nach Verarbeitung löschen |
| `CHROMIUM_EXECUTABLE` | Optionaler vorhandener Chromium-Pfad; auf macOS wird vorhandener Headless-Shell-Cache erkannt |
| `MUX_BASE_URL` | Nur für lokale Fake-Mux-Tests; Standard `https://api.mux.com` |

Temporäre Browserprofile, npm-Cache, SQLite, Screenshots, Rendercache, Ausgaben und Mux-Ledger liegen unter `DATA_DIR` bzw. dem Phase-1-Datenroot. Es wird kein Browser heruntergeladen. `node_modules` enthält die installierten Programmbibliotheken im Repo.

## Datenfluss und API

1. Kampagne lokal validieren und pushen. `/campaigns`, `/schema`, `/schemas` und `/lead-schema-mapping` leiten das Website-Variablenschema aus den Pages ab. Ohne Leadmapping liefern die betreffenden Lead-Schema-Routen 404.
2. Einzelvideo oder Batch unter `/api/public/v1/campaigns/:id/videos` bzw. `/videos/import[/v2]` anlegen. Originalzeilen einschließlich unbekannter/DFY-Felder bleiben erhalten. Leadmapping ergänzt kanonische Variablen; ein gemapptes `website` belegt fehlende Website-Pages. `importId` macht wiederholte Imports idempotent, `duplicateIdentifierField` verhindert neue Videos/Renderjobs für vorhandene Werte. Feldnamen bleiben case-sensitive.
3. Worker claimt Jobs für 30 Minuten; jeder Claim zählt zunächst einen Versuch. Lokale Umgebungsfehler vor dem Rendern (fehlende/abweichende Vorlage oder Assets, nicht beschreibbares Datenverzeichnis) melden `release`, geben die Lease samt Versuch zurück und pausieren neue Claims 60 s mit sicherem Logcode. Abgelaufene Leases werden beim nächsten Claim frei, nach drei Renderfehlern ist der Job `failed`. `complete`, `fail` und `release` erfordern die ausgegebene `leaseToken`; alte Worker können keine neu geclaimten Jobs überschreiben. Wiederholtes identisches `complete` bleibt ohne doppelte Events erfolgreich.
4. Pro Vorlagen-/Assethash AAC und statische Videosegmente cachen. Personalisierte Websites einmal pro URL und Lead aufnehmen, CMP-Schichten per CSS ausblenden, Lazy Loading und Scroll-Reveals durch schrittweises Scrollen aktivieren und Seiten auf 8000 px begrenzen. Danach Animationen einfrieren und verbliebene unsichtbare Inhaltselemente sichtbar machen; Menüs, Dialoge, ausgeblendete Bereiche und feste Overlays bleiben ausgenommen. Große Sticky-Inhaltsbereiche werden für die Vollseitenaufnahme in den normalen Seitenfluss gesetzt. Fixierte Header werden isoliert vor der berechneten Seitenhintergrundfarbe aufgenommen. Navigation, Scrollen und Aufnahme teilen sich eine Deadline von standardmäßig 45 s (`SCREENSHOT_TIMEOUT_MS`). Ein Zeitlimit oder Aufnahmefehler ist `render_failed` und wird bis zu drei Versuchen neu eingereiht; DNS-/Verbindungsfehler, HTTP ≥ 400 oder fehlende Response sind `website_unreachable` und erzeugen `VIDEO_UNRENDERABLE`. Amazon-Sperrseiten (HTTP 429/503, Captcha, „Tut uns Leid“) sind `website_blocked` mit demselben Backoff, aber ohne `VIDEO_UNRENDERABLE`. Die runde Facecam hat eine weiche 2-px-Kante. Alle Segmente nutzen identische H.264-Parameter, starten mit IDR und werden ohne Neukodierung verbunden. Die Videobitrate steht je Kampagne in `output.videoBitrateKbps` (optional, ganzzahlig, 500–8000 kbit/s, Standard 4500) und fließt in den Render-Cache-Schlüssel ein. ffprobe prüft Framezahl, Frame-/Audiopaketkontinuität, IDRs und Dauer.
5. Direct Upload zu Mux: Basic, 1080p, öffentliche Playback-ID, Video-ID als `passthrough` und Static Rendition `highest`. Erst wenn Asset und MP4-Rendition `ready` sind, meldet der Worker `complete` mit echter MP4-URL und tatsächlichem Aufnahmeabschlusszeitpunkt (bei Cachetreffer dessen erhaltene Zeit). Uploadabsicht, Upload-/Asset-ID und Ergebnis werden lokal atomar gespeichert und nach Neustart wiederverwendet. Ein unklarer Create-Ausgang ohne sichtbaren Passthrough-Treffer bleibt gesperrt (`mux_create_ambiguous`), um doppelte kostenpflichtige Uploads zu verhindern; später anhand Mux abgleichen. Terminale Uploadfehler dürfen neu versucht werden.
6. `/video/:shortId` liefert escaped HTML, gepinnten `@mux/mux-player@3.13.4`, Titel und Creator unter dem Player, CTA sowie optional Calendly rechts daneben (mobil darunter). `landing` unterstützt `backgroundColor`, `textColor`, `ctaColor`, `ctaTextColor`, `creatorNameColor` als Hexfarben und `creatorName`. Nur passende `campaign.domain` wird ausgeliefert, ansonsten gilt der Origin aus `PUBLIC_BASE_URL`. GIF/JPG/PNG-Routen leiten mit festen Parametern und langem Cache zu Mux um.
7. Erst ein an die Seite und signierte Session gebundener JS-Beacon erzeugt Views. Play erzeugt STARTED, mindestens 95 % FINISHED. VIEWED/STARTED/FINISHED sind je Video, Trigger und Session 30 Minuten dedupliziert, FIRST-Ereignisse je Video einmalig. GET, bekannte Bot-UAs, fehlende/ungültige Beacons und interne Vorschau zählen nicht. `?internal=<INTERNAL_VIEW_TOKEN>` setzt ein HttpOnly-Cookie und leitet auf die URL ohne Token zurück. Plattformvorschau verwendet stattdessen `?preview=<ticket>` ohne Cookie oder Beacon.
8. Globale und kampagnengebundene Hooks referenzieren dieselbe in `events` persistierte Payload. Eine 90-s-Zustelllease verhindert paralleles Claiming derselben Outbox-Zeile; POST JSON, Timeout 60 s, keine Redirects, Erfolg ausschließlich 2xx. 4xx außer 408/429 werden mit Statuscode dauerhaft `rejected`; 5xx, Transportfehler, 408/429 und andere nicht erfolgreiche Antworten werden nach 1 / 5 / 30 min / 2 / 12 h wiederholt, nach dem sechsten Fehlschlag `dead`. `DISPATCH_ENABLED=0` stoppt neue Zustellungen ohne Versuchsverbrauch; bereits laufende Requests können abschließen. Payload und Ereigniszeit bleiben bei Retries unverändert. Queryparameter erscheinen nur bei authentifiziertem `GET /webhooks` unmaskiert; die CLI maskiert sie. Beim Start und danach täglich werden abgeschlossene Outbox-Zeilen und nicht mehr benötigte Payloads über 90 Tage bereinigt; Eventidentität, Trigger und Zeitpunkt bleiben für FIRST/Dedupe bestehen. Ausstehende Zustellungen behalten ihre Payload auch nach 90 Tagen. Bestehende Datenbanken werden transaktional migriert.

`worker run` füllt freie Plätze fortlaufend nach. Die Uploadparallelität begrenzt die Uploadanlage und Dateiübertragung; die Mux-Verarbeitung bis zur fertigen MP4 hält keinen Uploadplatz belegt. `once` verarbeitet genau einen Claim und wartet auf dessen Abschluss. Nach jedem Video schreibt der Worker genau eine JSON-Zeile: `video_completed` mit `captureSec`, `encodeSec`, `uploadSec`, `muxSec`, `totalSec` und `fileBytes` bzw. `video_failed` mit `reason` und `totalSec`; bei Wiederaufnahme über `resume` sind die Stufenwerte `null`. Die Zeilen enthalten keine URLs oder Personendaten. Bereits fertige Bestandsassets ohne MP4-URL lassen sich im später autorisierten Betrieb mit `npm run mux -- backfill-mp4` nachziehen; der Befehl verwendet `SERVER_URL`, `WORKER_TOKEN`, `DATA_DIR`, `MUX_TOKEN_ID` und `MUX_TOKEN_SECRET`, aktualisiert die MP4-URL ohne neue Renderereignisse und ist nach Teilfehlern fortsetzbar. Ablauf und Kostengrenze stehen in [DEPLOYMENT.md](DEPLOYMENT.md#phase-4-echte-mp4-und-bestandsnachzug).

Pages können `scroll: [[start, end, deltaPx], …]` in Sekunden relativ zum Seitenanfang enthalten. Bewegungen dürfen sich nicht überlappen; positive Pixelwerte scrollen nach unten, negative zurück. Smoothstep-Easing verbindet die gemessenen Positionen. `scroll: []` hält eine Seite statisch; ohne das Feld bleibt der bisherige gleichmäßige Vollseiten-Scroll erhalten. Bildseiten können zusätzlich `header: "kopfleiste.png"` tragen, einen relativen PNG-Pfad im Kampagnenordner; die Kopfleiste bleibt oben fixiert, während das Bild darunter scrollt, und fließt in den Render-Cache-Schlüssel ein. Die Pilotkampagne unter `DATA_DIR/campaigns/tciwZz9Kl8bSS12tOOFkg` verwendet 24 fps. Kalibrierung und Grenzen stehen in [research/calibration.md](research/calibration.md).

Alle 13 öffentlichen Operationen und zehn Trigger sind implementiert. Zusätzlich sind `GET /campaigns/:id/videos?limit=100&offset=0` mit `count/renderedCount/videos` sowie Query-`apiKey` für belegte Legacy-Aufrufer aus dem [Integrationsvertrag](../research/integration-contract.md) vorhanden. Keine privaten App-Endpunkte werden nachgebildet. `GET /webhooks?campaignId=…` filtert nach Kampagne.

## Plattformvertrag `/api/platform/v1`

Die native Plattform-App „Videos“ greift ausschließlich serverseitig mit `X-Api-Key` aus `API_KEYS` zu (zeitkonstante Prüfung, keine Query-Key-Authentifizierung). Antworten sind JSON mit `Cache-Control: no-store`. Übersteigt eine Plattformantwort 2 MiB, liefert der Server 413 mit `response_too_large`, ohne Felder abzuschneiden. Der Plattformclient verwendet den festen `AC_VIDEO_API_ORIGIN` (im Docker-Netz `root_default` geplant `http://ac-video:3000`), Timeout 10 s, `redirect: 'manual'`, maximal 2 MiB Antwort und `no-store`. Servicekeys bleiben auf vertrauenswürdigen Servern; Nutzer-, Tool- und Kundenscope prüft die Plattform vor jedem Zugriff. ac-video prüft zusätzlich die Kampagnenzugehörigkeit der Video-ID.

| Methode / Pfad relativ zu `/api/platform/v1` | Verhalten |
|---|---|
| `GET /campaigns` | Array mit `id`, `name`, `createdAt`, `domain`, `durationSec`, `pageCount`, `counts:{total,created,queued,rendering,rendered,failed,cancelled}`; keine Assetpfade |
| `GET /campaigns/:id` | Kampagnenzeile plus `oldestDeferredAt` (ältestes `deferredAt` dieser Kampagne, sonst `null`), `variableSchema`, `leadSchemaMapping`, erlaubte `landing`-Felder ohne Betriebssecrets; URL-Queries und Fragmente werden nur in dieser Projektion entfernt |
| `GET /campaigns/:id/videos?limit&offset&status&q` | `{count,videos}`; Standard 100, maximal 200, Offset ab 0; Status `created/queued/rendering/rendered/failed/cancelled`; Unicode-Suche ohne Beachtung der Großschreibung in E-Mail, Firma und Namen. `count` zählt alle gefilterten Treffer vor Pagination |
| `GET /campaigns/:id/videos/:videoId` | Einzelne Videozeile plus `variables` und letzte 50 `events:[{trigger,at}]`, neueste zuerst |
| `GET /campaigns/:id/stats?from&to` | UTC-Tagesstatistik; Datumsformat und Semantik unten |
| `POST /campaigns/:id/videos/:videoId/preview-ticket` | `{url,expiresAt}`; keine Requestdaten erforderlich, HMAC-Ticket für exakt ein Video, gültig zehn Minuten |
| `POST /campaigns/:id/videos/:videoId/retry` | `{id,status,attempts,queuedAt}`; nur `failed` oder `created` ohne vorherige Queue; `queued` ist idempotent, aktive Leases und andere Status liefern 409; Attempts werden beim Neueinreihen auf 0 gesetzt |
| `POST /campaigns/:id/videos/:videoId/cancel` | `{id,status:'cancelled'}`; nur `created/queued` ohne aktive Lease, idempotent; keine Events, kein Zählen als `failed` |
| `POST /campaigns/:id/import` | Vorhandenes Import-v2-Bodyformat mit `videos`, `importId`, `duplicateIdentifierField`, `queueAllVideosForRender`, `renderTestVideo`, `titleTemplate`; maximal 2000 Zeilen. Optional `dryRun:true` validiert und zählt identisch ohne Videos, Imports, Events oder Outbox zu schreiben |
| `GET /webhooks` | Array mit `id,trigger,campaignId,campaignName,target,createdAt,delivery`; Ziel nur Origin+Pfad, vorhandene Query als `?***`, kein Fragment; globale Kampagnenfelder sind `null` |
| `POST /webhooks` | `{trigger,webhookUrl,campaignId?}`; bestehende URL-/Triggerprüfung, idempotent nach Trigger+URL+Kampagne; Antwort ist die maskierte Listenzeile |
| `DELETE /webhooks?id=<id>` | Löschen nach ID, Erfolg 204; unbekannte ID 404, fehlende ID 400 |
| `POST /webhooks/:id/requeue` | `{states:['dead','rejected'],from,to}`; beide ISO-Zeitpunkte erforderlich, inklusive Filter nach Ereigniszeit; setzt passende Zeilen auf `pending`, `attempts=0`, `next_at=now`; Antwort `{count}` |
| `GET /ops` | `{queue:{created,queued,rendering,failed,cancelled,oldestCreatedAt,oldestQueuedAt},worker:{lastClaimAt,lastCompleteAt},outbox:{pending,dead,rejected,oldestPendingAt},dispatchEnabled}`; `sending` zählt als `pending`, fehlende Zeitpunkte `null`; keine Ziel-URLs oder Payloads |

Videozeilen enthalten `id,shortId,title,status,renderingStatus,attempts,failureReason,createdAt,queuedAt,renderedAt,email,firstName,companyName,website,videoUrl,thumbnailUrl,thumbnailEmbed,stats`. `renderingStatus` ist der großgeschriebene Status; fehlende Medien/Leadwerte/Fehlergründe sind `null`. Leadwerte stammen ausschließlich aus `variables` (mit den vorhandenen kanonischen Mappings), niemals aus `originalRow` oder weiteren Rohdaten. Nur bekannte Fehlercodes werden ausgegeben. `stats:{views,starts,finishes,firstViewedAt,lastViewedAt}` gilt über die ganze Video-Lebenszeit. Detailvariablen behalten bewusst sämtliche importierten Variablen; deren Zugriff muss die Plattform schützen.

Importantwort: `{importId,inserted,upserted,duplicates,invalidRows,variableIssues,testVideoQueued}` wie v2. Eine vorhandene `importId` gibt das gespeicherte Ergebnis zurück, auch beim Dry-Run; ein neuer Dry-Run reserviert keine ID. Dedupe prüft bestehende und im selben Request akzeptierte Zeilen. Die Standard-Dedupevariable bleibt `originalUid`; für CSV-E-Mail-Dedupe `duplicateIdentifierField:"email"` setzen. Ohne Renderflag bleiben neue Videos `created`. Retry behält dieselbe Video-ID und den vorhandenen Worker-Mux-Ledger samt Schutz vor unklaren Upload-Ausgängen.

Statistik: `from` und `to` sind inklusive UTC-Kalendertage (`YYYY-MM-DD`), Standard heute und die vorherigen 29 Tage, maximal 366 Tage. Nur `to` setzt das Ende des standardmäßigen 30-Tage-Fensters, nur `from` verwendet heute als Ende. Ungültige Daten oder umgekehrte/zu große Zeiträume liefern 400. Rückgabe: `{from,to,videos:{total,rendered,cancelled},events:{VIDEO_VIEWED,VIDEO_STARTED,VIDEO_FINISHED},uniqueVideos:{viewed,started,finished},daily:[{date,views,starts,finishes}]}`. `videos` zählt den aktuellen gesamten Kampagnenbestand; Ereigniszahlen und `uniqueVideos` gelten im Zeitfenster. `uniqueVideos` bezeichnet Videos mit mindestens einem passenden Ereignis, keine Personenreichweite. Leere Tage erscheinen mit 0. Grundlage ist ausschließlich `events JOIN videos`; FIRST- und Renderereignisse werden nicht als Views/Starts/Finishes mitgezählt. VIEWED ist ein akzeptierter Seitenbeacon, STARTED Play, FINISHED ab 95 %. Alle drei werden ab Phase 3 je Session 30 Minuten dedupliziert; historische FINISHED-Ereignisse werden nicht rückwirkend geändert. Die Payloadbereinigung nach 90 Tagen erhält Trigger/Zeit und damit Statistiken.

Preview-Links zeigen „Vorschau · Tracking deaktiviert“, erzeugen keine Events, enthalten keinen Beacon und setzen kein Cookie. Ein ungültiges, abgelaufenes oder für ein anderes Video ausgestelltes Ticket liefert 403 ohne Tracking-Fallback. Der bestehende globale `INTERNAL_VIEW_TOKEN` bleibt ausschließlich für den Betrieb. Tickets unterliegen weiterhin der Kampagnen-Hostprüfung und dem Einbettungsverbot.

`delivery:{pending,delivered,dead,rejected,lastErrorAt,lastErrorCode}` zählt die noch vorhandenen Outbox-Zeilen; `sending` zählt als `pending`. Nach der 90-Tage-Bereinigung fallen ältere abgeschlossene Zustellungen aus den Zählern. Der letzte Fehler bleibt separat am Webhook gespeichert, auch nach späterem Erfolg; die sicheren Codes lauten `delivery_failed` oder `http_<Status>` bei fachlicher Ablehnung, ohne Ziel oder Fehlerpayload. Die zwei Zusatzspalten werden beim Start additiv/transaktional angelegt; vorhandene Fehlschläge werden aus ihrem Retryzeitplan übernommen. Löschen eines Hooks verhindert neue Zustellungen; bereits persistierte Outbox-Aufträge bleiben wie im bisherigen Betrieb erhalten.

A1: Die öffentliche Pitchlane-kompatible Videoliste liefert für gerenderte Videos wieder `videoUrl`, `videoFileUrl`, `thumbnailUrl`, `thumbnailEmbed`, `thumbnailStorageUrl`, `thumbnailStorageEmbed` und `thumbnailUrlPNG/thumbnailEmbedPNG/thumbnailStorageUrlPNG/thumbnailStorageEmbedPNG`. PNG-Links verwenden echte `.png`-Thumbnailziele. Ausstehende Zeilen und bestehende Eventpayloads behalten ihren Feldvertrag. Der Agency-CSV-Export wird mit einer synthetischen tatsächlichen HTTP-Listenantwort durch seine isolierte originale Parselogik geprüft.

## Bewusste Unterschiede und Beweisgrenzen

- `videoFileUrl` enthält eine echte fertige Static-MP4-Rendition, standardmäßig `https://stream.mux.com/{playbackId}/highest.mp4`. Standard-MP4s sind laut [Kostenrecherche vom 15.10.2026](../research/mux.md#cold-storage-und-weitere-gebühren) kostenlos zu erzeugen, kosten bei 1080p Basic/Plus zusätzlich $0,00075/min/Monat je Rendition (30.000 Minuten: $22,50/Monat vor Guthaben/weiteren Effekten); Downloads verbrauchen Delivery-Minuten. Das dortige HLS-Kostenmodell enthält diesen Posten noch nicht. Thumbnail-HTML erhält das sichere bestehende Format mit escaped Titeln und URLs.
- Webhook-POST/PUT-Antworten lassen `webhookUrl` aus, obwohl OpenAPI sie nennt: Die strengere Spec erlaubt Klartextziele nur in authentifiziertem GET. DELETE liefert 204.
- Für beide Renderflags entscheidet `queueAllVideosForRender` vor `renderTestVideo`; die Herstellerbeschreibung ist widersprüchlich. Ohne Queueflag wird kein regulärer Renderjob gestartet. Bei Duplikaten wird kein zusätzlicher Renderjob angelegt; numerische `upserted` bleibt bei Batch-Dedupe 0. Einzelvideo-Upsert aktualisiert die Daten desselben Videos ohne ein fertiges Video erneut zu rendern.
- Variablenschema umfasst die Website-Pages dieser Phase. Kein Editor, keine privaten Status-/Lead-Endpunkte und keine weiteren Pitchlane-Page-Typen. CREATED/RENDERED verwenden `{video,rawVideo,event,eventAt}` mit öffentlichem `video.id`, zehn Medienfeldern (bei CREATED explizit `null`) und separatem Rohdokument. VIEWED/FIRST_VIEWED/STARTED/FIRST_STARTED verwenden `{video,viewedAt,eventAt,viewerUrl,event}` mit Rohfeld `_id` plus `id` (`id === _id`, Parität zu n8n `DFY Signale`). Bei Lead-Schema-Importen enthält `_backupVariables` nur Kampagnenschemavariablen, `variables` fehlt; unveränderte DFY-Felder bleiben in `originalRow`. Explizit übergebene Einzelanlagevariablen werden als `variables` und `_backupVariables` bewahrt. Alle 18 anonymisierten nativen Captures werden auf Schlüssel/Typen einschließlich fehlend/null verglichen; nur fremde Enginefelder sind ausdrücklich ausgenommen. FINISHED/FIRST_FINISHED/UNRENDERABLE/RENDERED_FULLY sind nicht nativ belegt; ihre nächstliegende Form wird offline geprüft, ohne Vendorparität zu behaupten.
- Screenshots bilden laufende Websiteanimationen und nach der Deadline geladene Inhalte nicht ab. Statische URL-Inhalte werden bis zum nächsten Vorlagen-/Assethashwechsel wiederverwendet.
- Retryzustellung kann Empfängerseiteneffekte wiederholen. Oktober-Handler, W5 und direkte Clay-/Zapierziele haben keinen zugänglichen vollständigen Vertrag. Bestehende Callback-Ziele müssen später aus autorisierter Konfiguration übernommen werden; kein automatischer Import echter Ziele.
- Mux-Livequalität, echte CDN-/Player-/Calendly-Nutzung, VPS/Traefik, DNS/TLS, fremde CMPs und Dauerlast sind offline nicht verifiziert. Öffentliche Playback-IDs sind entsprechend der Spec öffentlich; die Hostprüfung schützt nur die eigene Landingpage.

## Offline prüfen

```sh
npm test
npm test
npm run compat
npm run check
node_modules/.bin/tsx scripts/render-acceptance.ts
node_modules/.bin/tsx scripts/landing-acceptance.ts
```

Der Render-Akzeptanzhelfer erzeugt eine synthetische 12-s-Aufnahme mit Ton, Bild und lokaler Website und führt den wirklichen Befehl `campaign render-test … --website http://127.0.0.1:…` aus. MP4, drei Segmentbilder und Zeitmessung landen unter `data/render-tests/`, CLI-Ausgabe unter `data/acceptance-cli.log`.

Der Landing-Helfer prüft Desktop und 390 px Mobil ohne Überlauf sowie Tastaturfokus, Kalenderanordnung, interne Vorschau und echte JS-Beacons. Wenn vorhanden, verwendet er die Pilotvorlage mit lokal ersetzter Domain. Screenshots liegen unter `data/landing-phase2/`. Mux-Player, Posteranfragen und Calendly sind dabei lokale Fakes; keine externe Medienanfrage wird durchgeführt. `npm test` führt auch das lokale E2E-Skript gegen Fake-Mux und eine lokale Website aus; dabei werden ausschließlich Fake-Zugangsdaten gesetzt.

`scripts/migrate-webhooks.ts <export.json>` liest einen bereits vorhandenen `GET /webhooks`-Export und prüft die Ziele gegen `SERVER_URL` mit `API_KEY`/`API_KEYS`. Standard ist Dry-Run; nur `--apply` legt fehlende globale oder kampagnengebundene Hooks idempotent auf dem eigenen Server an. Das Skript fragt weder Pitchlane noch die Hookziele ab und maskiert die Ausgabe. Der spätere echte E2E-Lauf ist ausschließlich Aufgabe des Controllers; Voraussetzungen und Laufzeit stehen in [DEPLOYMENT.md](DEPLOYMENT.md).

`npm run compat` kopiert ausschließlich die benötigten Agency-/Cockpit-Parserquellen ohne `.env*`, Secretdateien, Symlinks, Dependencies oder Caches nach `$DATA_ROOT_DIR/compat/`. Agency-Callbackpräfixe und CSV-Export-Parselogik werden AST-isoliert ausgeführt; zusätzlich läuft der vollständige echte DFY-Renderhandler mit echten Routing-/Lead-Patch-Helfern gegen synthetische HTTP-Antworten und einen gemockten Schreibschutz. Er prüft die aktuelle Bindung und patcht ausschließlich Medien am eindeutig vorhandenen Lead, unter Erhalt dessen sonstiger Variablen. Cockpit nutzt den vorhandenen Parser, n8n seine unveränderten Normalizer via `node:vm`; DFY-PII bleibt aus Variablen fern, n8n lehnt CRM-Verarbeitung ab. Empfänger laufen mit `env -i`, nur lokalem `TMPDIR` und geprüftem macOS-Netzwerkverbot. Der Harness benötigt die lokalen Repos sowie macOS `sandbox-exec` und verändert die Quellen nicht. Für Phase 4 `DATA_ROOT_DIR=/Volumes/Untitled/Codex/pitchlane-clone-20261015/data/phase4` und `DATA_DIR`, `TMPDIR` sowie npm-Cache darunter setzen; Bericht: `data/phase4/compat/report.json`.
