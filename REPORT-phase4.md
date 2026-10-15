# Phase 4 – Payload-Parität und Betriebssicherheit

Stand: 15.10.2026. Umsetzung auf Branch `phase4`, ohne Commit, Push, Branchwechsel oder Deployment. Arbeitsdaten und finale Prüfprotokolle liegen unter `../data/phase4/`.

## Vorgehen und Quellen

Nach [Ponytail full](https://github.com/dietrichgebert/ponytail/blob/main/skills/ponytail/SKILL.md): zuerst Spec, Pflichtlektüre, betroffenen Code, Aufrufer, Tests, Fixtures und Konfiguration gelesen; vorhandene Store-/Worker-/CLI-Pfade erweitert, keine neue Abhängigkeit installiert. Implementierung und unabhängige Prüfungen wurden auf Payloads, Worker/Mux sowie Compat/Betrieb verteilt.

Gelesen: [SPEC-phase4](../SPEC-phase4.md), [Cutover v1, Abschnitte 2/3](../research/cutover/cutover-plan.md), [Cutover v2](../research/cutover/cutover-plan-v2.md), alle 18 anonymisierten nativen JSON-Captures, lokales OpenAPI-Fixture und [Mux-Kostenrecherche](../research/mux.md). `research/export_capture.py` wurde ausschließlich gelesen und niemals ausgeführt. Keine Secrets oder produktiven Dienste verwendet. Öffentliche Mux-Dokumentation wurde gelesen: [Static MP4](https://www.mux.com/docs/guides/enable-static-mp4-renditions), [Direct Upload](https://www.mux.com/docs/api-reference/video/direct-uploads/create-direct-upload), [Static-Rendition-Anlage](https://www.mux.com/docs/api-reference/video/assets/create-asset-static-rendition).

## A – Payloads und Medien

- CREATED/RENDERED verwenden `{video,rawVideo,event,eventAt}`. Die öffentliche Projektion verwendet `id` und alle zehn Medienfelder; CREATED setzt sie ausdrücklich auf `null`. Die Rohdokumente enthalten exakt die belegte Schlüsselstruktur ohne zusätzliche `triggeredWebhooks` bei diesen beiden Ereignissen.
- VIEWED/FIRST_VIEWED/STARTED/FIRST_STARTED behalten `{video,viewedAt,eventAt,viewerUrl,event}` mit `_id` und Rohdaten. `triggeredWebhooks` enthält native einmalige Triggernamen aus früheren Ereignissen, keine Hook-IDs oder wiederkehrenden Zuschauertrigger. Der Snapshot entsteht vor dem aktuellen FIRST-Trigger. Die Anonymisierungsfunktion bestätigt die beiden nativen Namen exakt; Speicherung nur bei passenden Hookregistrierungen ist aus den Captures und der Registrierungsliste abgeleitet.
- Lead-Schema-Importe behalten die vollständige unveränderte Zeile in `originalRow`, aber veröffentlichen nur Kampagnenschemavariablen in `_backupVariables`, ohne `variables`. Explizite Einzelanlagevariablen werden gesondert erhalten. Interne Leadprojektion und Dedupe behalten sämtliche bisherigen Daten. API-Einzelanlagen verwenden `importId: 'API import'` und `importSource: 'API'`.
- `overrideRow` wird aus dem Lead-Schema-Mapping gebildet; `originalRowIndex` wird ausschließlich aus einem expliziten Wert übernommen, andernfalls `null`. Kein technischer Batch-Index. Queuezeit, tatsächliche Capturezeit, Renderzeit, Status und Dauer werden gespeichert. Cachetreffer behalten die Capturezeit. PNG-Storagepfad und Thumbnailroute enden auf `.png`; Storagewerte verweisen auf tatsächlich bediente Medienressourcen.
- Uploads fordern `static_renditions: [{resolution:'highest'}]` an. `complete` erfolgt erst nach Asset- und MP4-Dateistatus `ready`; die gespeicherte URL verwendet den dokumentierten MP4-Dateinamen. Der Server lehnt HLS, MP4-URLs mit abweichender Playback-ID, Pfadtraversal und ungültige Aufnahmezeiten ab.
- `mux backfill-mp4` beziehungsweise `npm run mux -- backfill-mp4` liest fertige Assets ohne MP4, fordert die Rendition an, wartet und aktualisiert den Server über Worker-Auth. Wiederaufnahme vermeidet erneute Videoanlagen und Renderereignisse. Eine persistierte Anlageabsicht verhindert blinde Wiederholungen bei unklarem API-Ergebnis.
- Alle drei Captures jedes der sechs belegten Trigger werden rekursiv auf Schlüssel, Verschachtelung, Typen sowie fehlend/null verglichen. Einzige ausdrücklich erlaubte Engine-Ausnahmen im Test: `temporalRunId`, `temporalWorkflowId`, `recordingOutputs`, `renderingState.workflowId`, `renderingState.runId`.
- Compat prüft den vollständigen echten DFY-Renderhandler einschließlich Routingbindung und PATCH-Helfern mit synthetischen HTTP-Antworten und isoliertem Schreibschutz. `originalRow` bleibt für DFY und Agency-CSV nutzbar; n8n verarbeitet die DFY-Importvariablen nicht als CRM-Interessenten.

Nicht nativ belegt: `VIDEO_FINISHED`, `VIDEO_FIRST_FINISHED`, `VIDEO_UNRENDERABLE`, `VIDEO_RENDERED_FULLY`. FINISHED/FIRST_FINISHED folgen der Trackingform, UNRENDERABLE der Rohform ohne Zuschauerzeit, RENDERED_FULLY der RENDERED-Projektion. Diese Verträge sind offline geprüft; native Anbieterparität wird dafür nicht behauptet.

## B – Betrieb

- Zustellung: 60 Sekunden HTTP-Timeout, 90 Sekunden Outbox-Lock. 4xx außer 408/429 werden dauerhaft `rejected`; HTTP-Status bleibt gespeichert. 5xx, Transport, 408/429 behalten Backoff und anschließendes `dead`. Eine fehlerhafte Body-Bereinigung überschreibt einen bekannten HTTP-Status nicht.
- `DISPATCH_ENABLED=0` verhindert neue Zustellungen und Outbox-Claims ohne Versuchsverbrauch. Pending und Payloads bleiben erhalten. Bereits laufende Requests können abschließen.
- `POST /api/platform/v1/webhooks/:id/requeue`: gewählte `dead`/`rejected` innerhalb inklusiver UTC-Ereigniszeitgrenzen werden `pending`, `attempts=0`, sofort fällig; Antwort `{count}`. Payload und Ereigniszeit bleiben unverändert.
- Umgebungsfehler vor dem Rendern führen zu authentifiziertem `release`, zurückgenommenem Claimversuch, unverändertem `queued` und 60 Sekunden Claimpause mit sicherem Logeintrag. Fehlender Kampagnenordner ist gegen echten lokalen Server/Store geprüft.
- `POST /api/platform/v1/campaigns/:id/videos/:videoId/cancel`: ausschließlich `created`/`queued` ohne aktive Lease, idempotent, kein Event. `cancelled` zählt separat in Listen, Kampagnenzählern und Statistik und nicht als `failed`.
- `GET /api/platform/v1/ops`: Queuezahlen und älteste created/queued-Zeit, dauerhafte Worker-Claim-/Complete-Zeiten, Outbox pending/dead/rejected und älteste Pending-Zeit, Dispatchzustand; keine Ziele oder Payloads. Auth- und Kampagnengrenzen bleiben erhalten.
- SQLite-Migrationen erhalten ausstehende Payloads und bereits vorhandene HTTP-Statuswerte. Regressionstests prüfen den Bestandsschutz und Foreign Keys.

README, DEPLOYMENT, Beispielkonfiguration und Compose dokumentieren die Betriebsfunktionen und reichen `DISPATCH_ENABLED` an den Server weiter. Der MP4-Kostenhinweis stammt aus der datierten Mux-Recherche: zusätzlicher Rendition-Speicher und Delivery; kein kostenpflichtiger Dienst wurde aufgerufen.

## C – Abschlussprüfungen

Laufzeit: Node **22.23.2**, passend zum bereits vorhandenen SQLite-Modul. Für die Befehle wurden `PATH=/Users/alexanderheeg/.local/bin:$PATH`, `DATA_ROOT_DIR=/Volumes/Untitled/Codex/pitchlane-clone-20261015/data/phase4`, `TMPDIR=$DATA_ROOT_DIR/tmp` und `npm_config_cache=$DATA_ROOT_DIR/npm-cache` gesetzt. Keine Abhängigkeiten wurden neu gebaut.

| Befehl | Ergebnis | Vollständige Ausgabe |
|---|---|---|
| `npm test`, Abschlusslauf 1 | **93/93 grün**, Exit 0; 220,46 s; 0 übersprungen | [Log](../data/phase4/logs/npm-test-verified-1.log) |
| `npm test`, Abschlusslauf 2 | **93/93 grün**, Exit 0; 151,49 s; 0 übersprungen | [Log](../data/phase4/logs/npm-test-verified-2.log) |
| `npm run compat` | **PASS**, Exit 0; echter DFY-Handler mit Mockwrites, Agency-CSV, 4 erzeugte Trigger, 18 native Captures und A2-Sample | [Log](../data/phase4/logs/npm-compat-final.log), [Compat-Bericht](../data/phase4/compat/report.json) |
| `npm run check` | **PASS**, `tsc --noEmit`, Exit 0 | [Log](../data/phase4/logs/npm-check-final.log) |

Auszüge der beiden finalen `npm test`-Ausgaben:

```text
Lauf 1
1..85
# tests 93
# suites 0
# pass 93
# fail 0
# cancelled 0
# skipped 0
# todo 0
# duration_ms 220461.886542

Lauf 2
1..85
# tests 93
# suites 0
# pass 93
# fail 0
# cancelled 0
# skipped 0
# todo 0
# duration_ms 151494.473917
```

`npm run compat` meldet:

```text
compat: PASS — DFY render callback with mocked writes + actual public video list through Agency CSV export + 4 server-generated triggers + 18 native captures + observed A2 sample through unchanged recipient parsers; DFY PII remains outside backup variables
```

`npm run check` endete mit Exit 0 ohne TypeScript-Fehler:

```text
> ac-video@0.1.0 check
> tsc --noEmit
```

Nach dem ersten grünen Abschlusslauf wurden die geprüften Quellen nicht mehr geändert; anschließend liefen der zweite Gesamttest, Compat und TypeScript auf demselben Stand. `git diff --check` ist sauber. Der Branch bleibt `phase4`; sämtliche Änderungen sind uncommittet.

Zusätzlich gezielt grün: 19 Storetests einschließlich aller nativen Triggerlisten; 29 API-/Betriebstests vor den letzten Regressionsergänzungen; echte Serverprüfung für fehlende Capture-Metadaten; Cache-/Frozen-Capturezeiten; Backfill nach unklarem Mux-POST mit verzögerter Sichtbarkeit und wiederholtem CLI-Aufruf.

Frühere Diagnosefehler wurden behoben: Shell-Node 26 passte nicht zur vorhandenen SQLite-ABI; ein Fake-Mux-JSON-Fixture hatte eine fehlende Klammer; abgeleitete TypeScript-Rückgabetypen waren zu eng. Ein Gesamtlauf zeigte zudem die zeitabhängige strikte Acht-Sekunden-Annahme im Playback-Smoke. Der Helfer wartet jetzt zusätzlich auf acht tatsächlich abgespielte Mediensekunden, statt nur auf acht Sekunden Wandzeit. Die Wiedergabeprüfung wurde damit verstärkt. Der letzte native Abgleich korrigierte die zuvor fälschlich gespeicherten Hook-IDs zu Triggernamen und prüft jetzt auch deren konkrete Werte und FIRST-Reihenfolge.

## Abweichungen, bewusste Grenzen und ungeprüfte Punkte

- Die Spec wurde einschließlich voller Payload-Parität umgesetzt; die kleinere Payload-Ausnahme des früheren v2-Piloten wurde entsprechend dem expliziten Phase-4-Auftrag nicht übernommen. Hook-URLs, Tokens, Kampagnen-IDs und Reservierungs-/Dedupe-Schlüssel erhielten keine Herkunftsmarker oder Anbieterkennung.
- Fremde Engine-Interna werden nicht erfunden. IDs, eigene Origins, Mux-Medienressourcen und Zeitwerte sind Werte des eigenen Systems; anonymisierte Fixture-Werte werden nicht als fremde Identitäten übernommen.
- Historische Datensätze ohne explizite Variablenherkunft lassen sich nicht sicher rekonstruieren: die öffentliche Projektion verwendet den sicheren Schema-Fallback (`shortcut` im Code). Bereits gespeicherte Eventpayloads werden weder durch diesen Fallback noch durch MP4-Backfill umgeschrieben.
- Alte laufende Uploads ohne Capture-Sidecar brauchen manuellen Abgleich (`worker_missing_capture_time`); sie werden ohne Versuchsverbrauch freigegeben und bleiben `queued`. Frozen-Screenshots ohne Capture-Metadaten verwenden die Abschlusszeit der gespeicherten Datei. Unaufgelöste Rendition-Anlageabsichten bleiben bis zum Abgleich erhalten. Alte Hook-IDs werden nur anhand noch vorhandener Zustellhistorie in Triggernamen überführt; ohne diese Historie wird keine Vergangenheit erfunden. Diese Grenzen sind im Code beziehungsweise DEPLOYMENT dokumentiert.
- Keine echten Mux-Uploads, CDN-/MP4-Downloads, produktiven Empfängerwirkungen, Deployments, Containerstarts, DNS-/TLS-Änderungen oder produktiven Dauerlastläufe geprüft. Die erlaubten Mux-Aufrufe liefen ausschließlich gegen lokale Fake-Server. Native Belege für die vier oben genannten Trigger fehlen weiterhin.
- Webhooks bleiben mindestens einmal zustellbar; Requeue kann Empfängerwirkungen wiederholen. Bereits ausgelöste Wirkungen und laufende Jobs müssen bei einem späteren Anbieterrollback abgeglichen werden.

## Nachtrag Einzelanlage

`POST /api/public/v1/campaigns/:id/videos` trennt gemäß lokalem OpenAPI-Fixture die Metafelder `originalData`, `originalRow`, `originalRowIndex` und `originalUid` von internen und expliziten Videovariablen sowie öffentlichen `variables`/`_backupVariables`. `originalUid` bleibt separat gespeichert und indexiert; Dedupe funktioniert auch mit Lead-Schema-Mapping und zwischen Einzelanlage und Bulk-Import. Die öffentliche Projektion filtert Metafelder ebenfalls aus älteren expliziten Variablen, ohne gespeicherte Eventpayloads umzuschreiben.

`originalRow` hat Vorrang vor dem Alias `originalData`: JSON-Objektstrings werden als Objekt gespeichert, alle anderen Strings unverändert erhalten, auch bei ungültigem JSON. Ohne beide bleibt die bisherige Originalzeile erhalten. Nur explizite Integer werden als `originalRowIndex` übernommen, sonst `null`; Bulk-Indizes bleiben unverändert. Regressionstests prüfen den vorgegebenen HTTP-Fall, gespeicherte CREATED-Payloads, öffentliche Liste und weitere Payloadprojektionen, Dedupe-Updates, Alias-/String-/Indexfälle und Bulk-Kompatibilität. Vorhandene Phase-4-Arbeit blieb erhalten; keine Secrets, produktiven Dienste, Commits, Pushes oder Deployments.

Abschlussprüfungen auf dem finalen Quellstand: [`npm test`](../data/phase4/single-video-addendum-jgat26cu/npm-test.log) **96/96 grün**, keine übersprungenen Tests, 560,98 s; [`npm run compat`](../data/phase4/single-video-addendum-jgat26cu/npm-compat.log) **PASS** einschließlich aller 18 nativen Captures; [`npm run check`](../data/phase4/single-video-addendum-jgat26cu/npm-check.log) **PASS**. Alle drei Befehle mit Exit 0; unabhängige Diff-Durchsicht ohne wesentliche Befunde. Ungeprüft bleiben wie vorgegeben produktive Dienste; ältere gespeicherte Eventpayloads werden nicht migriert.
