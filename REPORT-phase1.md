# REPORT Phase 1 · ac-video

Stand: 15.10.2026. Implementierung nach Ponytail (full), auf Branch `phase1`, ohne Commit, Push, Branchwechsel oder Deployment. Die Spec wurde vollständig gelesen, danach die genannten Integrations-/Pitchlane-/Mux-Fakten, Schemafixtures und Render-Benchmarks.

## Ergebnis

Gebaut sind ein Node-22-/TypeScript-Server mit SQLite/WAL, alle 13 öffentlichen Pitchlane-Operationen, zehn Webhooktrigger, unverändertes Originalzeilen-Echo einschließlich DFY-Feldern, idempotente Imports und Dedupe, Worker-Leases, persistente Webhook-Outbox, sichere Landingpages, Beacon-Tracking und lokale Render-/Betriebs-CLI. Dazu kommt der belegte Legacy-Videolisten-Endpunkt. Laufzeitabhängigkeiten: `better-sqlite3` und `playwright`; HTTP, Kryptografie, Prozesse und Tests verwenden Node-Standardfunktionen.

- [API und Zustellung](src/server.ts), [SQLite und Payloads](src/store.ts): zeitkonstante API-Key-Prüfung; Rootarrays/-objekte nach Vertrag; 30-Minuten-Leases mit zusätzlichem Lease-Token und maximal drei Versuchen; globale und kampagnengebundene Hooks; persistierte Payloads und Zustelllease, 10-s-Timeout, keine Redirects, nur 2xx erfolgreich, Wiederholung nach 1/5/30 min/2/12 h, anschließend `dead`.
- [Landingpage](src/landing.ts): HTML-Escaping, noindex, gepinnter Mux-Player, Poster, CTA, optional Calendly, Rechtslinks, responsive Darstellung und sichtbarer Tastaturfokus. Domainbindung über Host; nur signierte JS-Beacons zählen, Botfilter aus Datei, 30-Minuten-Dedupe und FIRST-Ereignisse einmal je Video. Interner Cookie-Modus zählt nicht.
- [Renderer](src/render.ts), [Worker](src/worker.ts), [CLI](src/cli.ts): Vorlagen-/Assethashcache für AAC und statische Segmente; gemeinsame Screenshot-Deadline, CMP-CSS ohne Klicks, Vollseitenbild bis 8000 px, gleiche URL pro Lead einmal; runde Bubble; identische VideoToolbox-Parameter und IDR-Anfänge; Concat ohne Neukodierung; Video-/Audio-Kontinuitätsprüfung; Mux Direct Upload Basic/1080p/public und persistente Wiederaufnahme.
- `campaign push`, `campaign render-test`, `worker once`, `worker run` und `webhooks list` sind ausführbar über [bin/](bin/). Lokaler Start, sämtliche Env-Variablen und Datenfluss stehen in [README.md](README.md).

Daten, Caches, temporäre Browserprofile, Repositorykopien, Logs und Renderausgaben liegen ausschließlich unter `/Volumes/Untitled/Codex/pitchlane-clone-20261015/data`. Vor Mutationen wird die Datenroot-Grenze einschließlich Symlinks geprüft. Assets verbleiben auf dem Air; der Campaign-Push überträgt nur JSON und gemessene Videodauer.

## Abschließende Prüfung

| Ausgeführt | Ergebnis |
|---|---|
| `npm test` | **28 Tests bestanden**, 0 fehlgeschlagen, 0 übersprungen; 8,998 s |
| `npm run compat` | **PASS**, vier Server-Payloads und anonymisiertes Original-A2-Sample durch vorhandene Empfängerparser |
| `npm run check` | **PASS**, TypeScript ohne Fehler |
| `campaign render-test <lokale Fixture> --website http://127.0.0.1:<port>` | **PASS**, tatsächlicher CLI-Prozess aus dem Offline-Akzeptanzhelfer |
| `tsx scripts/landing-acceptance.ts` | **PASS**, Desktop 1440 px und Mobil 390 px, kein horizontaler Überlauf, Tastaturfokus, zwei JS-Views/ein FIRST_VIEWED |
| `git diff --check` | **PASS** |

Die Tests decken Schemafixtures und Antwortformen, HTTP-Authentifizierung/Validierung, Import-Idempotenz und Dedupe, alle zehn Payloads mit DFY-Feldern und exaktem Thumbnail-HTML, Tracking/Bots/internen Modus, globalen/Kampagnen-Scope, Retryplan/Maskierung, Lease-Ablauf und Neustart, Fake-Mux-Drosselung, unklare Uploadanlage, Fehlerisolation sowie echten Server-Claim bis Worker-Complete ab. Eine lokale 9500-px-Seite wird als 1920×8000 aufgenommen; ein Kontrollausschnitt aus y=7000 zeigt Seiteninhalt. Der zuvor entdeckte stehende Hintergrund ist korrigiert und der letzte Renderlauf zeigt tatsächliches Scrollen.

Vollständige Logs: [npm test](../data/test-output.txt), [compat](../data/compat-output.txt), [TypeScript](../data/check-output.txt), [Render-CLI](../data/acceptance-cli.log), [Landing-Prüfung](../data/landing-acceptance/report.json). Die vollständige `npm test`-Ausgabe steht zusätzlich unten.

## Rendernachweis

Synthetische Basisaufnahme: 12 s `testsrc2` plus 440-Hz-Ton; Pages 0–4 s Website, 4–8 s Bild, 8–12 s Website. Die Website ist ein lokaler HTTP-Fake, die CMP-Schicht wird ausgeblendet.

**Renderzeit: 5.403 s** einschließlich Vorlagen-/Cacheprüfung, Websiteaufnahme, Compositing, Concat und ffprobe; Fixtureerzeugung und spätere PNG-Extraktion sind darin nicht enthalten. Dies ist ein einzelner Lauf mit vorhandenem Cache, keine Serien-Durchsatzmessung. Ausgabe: 12,000 s, 1920×1080, 30 fps, 360 Frames, H.264/YUV420p und ein AAC-Audiostream. Frame-PTS, Audiopakete, Dauer und IDR bei 0/4/8 s sind geprüft; drei Kontrollbilder wurden visuell geprüft.

[MP4](../data/render-tests/render-acceptance-1792064218924/video.mp4) · [Messmanifest](../data/render-tests/render-acceptance-1792064218924/render-test.json) · [Kontrolle des unteren Vollseitenbereichs](../data/scroll-bottom-check.png)

| Segment | Kontrollbild |
|---|---|
| Website, t=2 s | [segment-1.png](../data/render-tests/render-acceptance-1792064218924/segment-1.png) |
| Bild, t=6 s | [segment-2.png](../data/render-tests/render-acceptance-1792064218924/segment-2.png) |
| Website, t=10 s | [segment-3.png](../data/render-tests/render-acceptance-1792064218924/segment-3.png) |

![Website mit runder Bubble](../data/render-tests/render-acceptance-1792064218924/segment-1.png)

![Statisches Bild mit runder Bubble](../data/render-tests/render-acceptance-1792064218924/segment-2.png)

![Zweite Websitepage mit runder Bubble](../data/render-tests/render-acceptance-1792064218924/segment-3.png)

## Landingpage-Screenshots

[Desktop, 1440×1000](../data/landing-acceptance/desktop.png) · [Mobil, 390×844](../data/landing-acceptance/mobile.png)

![Mobile Landingpage](../data/landing-acceptance/mobile.png)

Die Screenshots zeigen das echte Server-HTML mit einem lokalen Fake für Mux-Player/Poster. Externe Browseranfragen werden abgefangen; echtes CDN, Playback und Calendly wurden nicht aufgerufen. Native Playersteuerung, CTA und Rechtslinks sind sichtbar; die mobile Ansicht und der CTA-Tastaturfokus wurden geprüft. Ein vollständiger Screenreader-Test ist nicht erfolgt.

## Kompatibilitäts-Harness

`VIDEO_RENDERED`, `VIDEO_VIEWED`, `VIDEO_FIRST_VIEWED` und `VIDEO_FINISHED` stammen aus dem tatsächlichen Store mit realistischer DFY-Importzeile. Originalzeile, `variables` und `_backupVariables` erhalten alle Importfelder. Agency extrahiert Mail, echte Videokampagne/-ID, Landinglink, Render-Thumbnail und DFY-Bindung; Cockpit extrahiert Trigger/Mail/Kampagnen-/Video-ID/Zeit; n8n extrahiert Viewerlink und CRM-/Clay-Nutzdaten. Nicht vom jeweiligen Parser gelesene Felder werden nicht als dessen Extraktion behauptet.

Agency und Cockpit wurden ohne `.env*`, Dependencies, Secretdateien und Symlinks nach `data/compat/` kopiert; Quellen blieben unverändert. Agency-Funktionen werden als exakte AST-isolierte Extraktionspräfixe vor Settings-/DB-/Provider-Aufrufen ausgeführt. Cockpit verwendet den vorhandenen Parser; n8n unverändertes jsCode via `node:vm`. Empfängersubprozesse laufen mit `env -i`, ausschließlich lokalem `TMPDIR` und geprüftem OS-Netzwerkverbot (`sandbox-exec deny network*`). Kein Konfigurationsloader wird importiert.

[Harnessbericht mit Quellhashes und Einzelresultaten](../data/compat/report.json) · [Server-Payloads](../data/compat/run-WTagAi/server-payloads.json)

Beweisgrenze des ursprünglichen A2-Samples: Es enthält nur `_backupVariables` und `video._id`, weshalb der unveränderte Cockpit-Parser dort Mail und Video-ID als NULL ausgibt. Der Harness prüft diese tatsächliche Grenze; neue Payloads liefern zusätzlich `variables` und `id` und werden vollständig zugeordnet.

Die öffentliche OpenAPI wurde ausschließlich unter dem erlaubten Swagger-Endpunkt gelesen und als bereinigte Fixture abgelegt; SHA-256 der Originalantwort entspricht der Research-Datei: `a8d831473a5c100a398221c1820cc9b0c33a63a13f1616f6f1e208dcf39207ce`.

## Abweichungen und begründete Entscheidungen

1. Webhook-POST/PUT-Antworten lassen Ziel-URLs aus, obwohl das öffentliche Schema sie nennt. Grund: Die strengere Spec erlaubt unmaskierte Zielwerte ausschließlich beim authentifizierten GET. DELETE liefert 204.
2. `videoFileUrl` ist HLS statt zusätzlicher statischer MP4-Rendition; die Spec erlaubt diese Wahl ausdrücklich. Thumbnail-URL und HTML bleiben im vorgegebenen Format.
3. Zusätzlich zu den 13 öffentlichen Operationen existieren die im Integrationsvertrag belegte Videoliste und Legacy-Query-Authentifizierung. Dies bedient vorhandene Aufrufer ohne private App-API-Nachbauten.
4. Bei widersprüchlichen Renderflags hat `queueAllVideosForRender` Vorrang. Batchduplikate erzeugen keine neuen Renderjobs; `upserted` bleibt dafür 0. Einzelvideo-Upserts aktualisieren denselben Datensatz ohne erneutes Rendern fertiger Videos. Nichtstringige Importtitel bleiben unverändert im Originalecho und nutzen für die Anzeige das Kampagnentemplate.
5. Unklare Mux-Create-Ausgänge ohne sichtbaren Passthrough-Treffer bleiben mit `mux_create_ambiguous` gesperrt. Ein `shortcut:`-Kommentar dokumentiert diese Grenze: Ohne belegte atomare Anbieter-Idempotenz wird kein möglicherweise doppelter kostenpflichtiger Upload erzeugt. Späterer Anbieterabgleich kann manuell erforderlich sein.
6. Vollständige native Bytegleichheit zu unbekannten Pitchlane-Ereignissen ist mit den vorhandenen Fixtures nicht beweisbar. Geprüft sind die vertraglich belegten Feldwerte, Verschachtelung, Originalecho, exaktes Thumbnail-HTML und tatsächlichen Empfängerparser. Nicht belegte Vendor-Felder werden nicht als verifiziert behauptet.

## Ungeprüft und verbleibende Risiken

Keine Secretdateien, Desktopkeys, fremden `.env` oder Schlüsselbund gelesen; keine echten Mux-/Pitchlane-Dienstaufrufe außer dem ausdrücklich erlaubten öffentlichen Swagger, keine echten Videoseiten oder Webhookziele aufgerufen. Keine fremden Repos geändert, kein DNS/Deployment und kein Commit/Push.

Ungeprüft bleiben echter Mux-Upload/Basic-Bildqualität/CDN-Player, Calendly, VPS/Traefik/TLS, Langzeitlast und fremde Websites/CMPs. Oktober-Handler, W5 und direkte Clay-/Zapier-Konfigurationen fehlen lokal; vollständige Produktionsparität bleibt dort offen. Retryzustellungen können bei Empfängern ohne eigene Dedupe Seiteneffekte wiederholen. Webseitenanimationen und dynamisches Nachladen werden durch Screenshot-Scroll nur begrenzt abgebildet. Mux-Passthrough ist ein Wiederaufnahme-Lookup und kein belegter atomarer Idempotenzschlüssel; unklare Uploadanlagen werden deshalb angehalten.

## Vollständige Ausgabe: npm test

```text

> ac-video@0.1.0 test
> tsx --test test/*.test.ts

TAP version 13
# Subtest: campaign schema matches research fixture exactly; invalid timeline, asset, URL and CSS rejected
ok 1 - campaign schema matches research fixture exactly; invalid timeline, asset, URL and CSS rejected
  ---
  duration_ms: 6.370708
  type: 'test'
  ...
# Subtest: IDs are cryptographic alphabet-safe; HTTP validation and escaping preserve boundaries
ok 2 - IDs are cryptographic alphabet-safe; HTTP validation and escaping preserve boundaries
  ---
  duration_ms: 50.306667
  type: 'test'
  ...
# Subtest: HTTP API auth, shapes, headers, invalid JSON and authenticated webhook disclosure
ok 3 - HTTP API auth, shapes, headers, invalid JSON and authenticated webhook disclosure
  ---
  duration_ms: 558.76675
  type: 'test'
  ...
# Subtest: Landing HTML escapes variables, enforces host, redirects fixed thumbnails; GET never tracks
ok 4 - Landing HTML escapes variables, enforces host, redirects fixed thumbnails; GET never tracks
  ---
  duration_ms: 137.475916
  type: 'test'
  ...
# Subtest: Only valid human beacons track, FIRST once; dedupe 30m and internal cookie
ok 5 - Only valid human beacons track, FIRST once; dedupe 30m and internal cookie
  ---
  duration_ms: 100.900333
  type: 'test'
  ...
# Subtest: Outbox sends persisted JSON, rejects redirects, retries without exposing token
ok 6 - Outbox sends persisted JSON, rejects redirects, retries without exposing token
  ---
  duration_ms: 48.584041
  type: 'test'
  ...
# Subtest: campaign and schema API shapes match the captured Pitchlane fixture
ok 7 - campaign and schema API shapes match the captured Pitchlane fixture
  ---
  duration_ms: 128.716292
  type: 'test'
  ...
# Subtest: imports preserve open lead fields, map URLs, are idempotent and deduplicate across imports
ok 8 - imports preserve open lead fields, map URLs, are idempotent and deduplicate across imports
  ---
  duration_ms: 21.733375
  type: 'test'
  ...
# Subtest: single video validates variables and updates a duplicate without rerendering it
ok 9 - single video validates variables and updates a duplicate without rerendering it
  ---
  duration_ms: 13.575375
  type: 'test'
  ...
# Subtest: queue flags are explicit and queueAllVideosForRender has priority over renderTestVideo
ok 10 - queue flags are explicit and queueAllVideosForRender has priority over renderTestVideo
  ---
  duration_ms: 16.371125
  type: 'test'
  ...
# Subtest: leases expire after 30 minutes, reject stale workers and stop after three attempts
ok 11 - leases expire after 30 minutes, reject stale workers and stop after three attempts
  ---
  duration_ms: 19.47
  type: 'test'
  ...
# Subtest: completion is durable and idempotent for an acknowledged lease
ok 12 - completion is durable and idempotent for an acknowledged lease
  ---
  duration_ms: 149.147542
  type: 'test'
  ...
# Subtest: all ten triggers have canonical nested fields and unchanged routing data
ok 13 - all ten triggers have canonical nested fields and unchanged routing data
  ---
  duration_ms: 230.170041
  type: 'test'
  ...
# Subtest: tracking deduplicates viewed and started for 30 minutes and first triggers once per video
ok 14 - tracking deduplicates viewed and started for 30 minutes and first triggers once per video
  ---
  duration_ms: 217.543875
  type: 'test'
  ...
# Subtest: webhook subscription shapes, scoped target selection, durable delivery lease and retry schedule
ok 15 - webhook subscription shapes, scoped target selection, durable delivery lease and retry schedule
  ---
  duration_ms: 74.976708
  type: 'test'
  ...
# Subtest: non-string import titles use campaign text while the original value is preserved
ok 16 - non-string import titles use campaign text while the original value is preserved
  ---
  duration_ms: 9.339417
  type: 'test'
  ...
# Subtest: encoder and frame boundaries are identical for cached and personalized segments
ok 17 - encoder and frame boundaries are identical for cached and personalized segments
  ---
  duration_ms: 2.676375
  type: 'test'
  ...
# Subtest: semaphore bounds concurrency and one failed task leaves other tasks runnable
ok 18 - semaphore bounds concurrency and one failed task leaves other tasks runnable
  ---
  duration_ms: 33.895334
  type: 'test'
  ...
# Subtest: asset paths and output data root prevent directory and symlink escapes
ok 19 - asset paths and output data root prevent directory and symlink escapes
  ---
  duration_ms: 62.643125
  type: 'test'
  ...
# Subtest: website capture has one deadline across navigation and screenshot work
ok 20 - website capture has one deadline across navigation and screenshot work
  ---
  duration_ms: 2618.004875
  type: 'test'
  ...
# Subtest: website capture includes full body scroll height and caps the image at 8000 pixels
ok 21 - website capture includes full body scroll height and caps the image at 8000 pixels
  ---
  duration_ms: 1498.71725
  type: 'test'
  ...
# Subtest: fake Mux direct upload uses basic/public/passthrough and restart reuses ready asset
ok 22 - fake Mux direct upload uses basic/public/passthrough and restart reuses ready asset
  ---
  duration_ms: 171.276334
  type: 'test'
  ...
# Subtest: restart after create/ledger crash locates passthrough without another upload POST
ok 23 - restart after create/ledger crash locates passthrough without another upload POST
  ---
  duration_ms: 40.875542
  type: 'test'
  ...
# Subtest: fake Mux retries throttle independently and rejects redirects
ok 24 - fake Mux retries throttle independently and rejects redirects
  ---
  duration_ms: 28.408084
  type: 'test'
  ...
# Subtest: ambiguous upload create is never repeated when passthrough has no visible match
ok 25 - ambiguous upload create is never repeated when passthrough has no visible match
  ---
  duration_ms: 21.636292
  type: 'test'
  ...
# Subtest: terminal Mux upload ledger is reset so next worker attempt can create a replacement
ok 26 - terminal Mux upload ledger is reset so next worker attempt can create a replacement
  ---
  duration_ms: 15.230917
  type: 'test'
  ...
# Subtest: worker once keeps other jobs alive, passes lease token, resumes before rendering
ok 27 - worker once keeps other jobs alive, passes lease token, resumes before rendering
  ---
  duration_ms: 12.692708
  type: 'test'
  ...
# Subtest: real server claimed campaign metadata remains compatible with local assets and Worker completion
ok 28 - real server claimed campaign metadata remains compatible with local assets and Worker completion
  ---
  duration_ms: 1132.998708
  type: 'test'
  ...
1..28
# tests 28
# suites 0
# pass 28
# fail 0
# cancelled 0
# skipped 0
# todo 0
# duration_ms 8997.849167
```
