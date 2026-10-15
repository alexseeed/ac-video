# Phase 3 · Teil A · ac-video

Stand: 15.10.2026. Teil A einschließlich Vertrag „Plattform ↔ ac-video“ und A1 umgesetzt. Grundlage: vollständige `../SPEC-phase3.md`, `../research/platform/integration-plan.md`, Ponytail full, Bestandsserver, Store, Landing, Worker, Tests, Fixtures und Aufrufer. Branch bleibt `phase3`; keine Commits, Pushes, Branchwechsel oder Deploys. Teil-B-Repo, DFY, Agency- und n8n-Quellen unverändert.

## Änderungen

- Neue servicegeschützte API unter `/api/platform/v1`: Kampagnenliste/-detail, gefilterte/paginierte Videoliste/-detail, UTC-Statistik, Preview-Ticket, Retry, Import einschließlich Dry-Run und Webhookliste/-anlage/-löschung. Jede Operation verlangt `X-Api-Key` aus `API_KEYS`, zeitkonstant geprüft; Query-Key wird hier abgelehnt. JSON und `no-store`, höchstens 2 MiB Antwort; größere Ergebnisse liefern explizit 413. Ungültige Filter und auch nicht sicher darstellbare Offsets liefern 400.
- Projektionen liefern die Vertragsfelder ohne Asset-/Workerpfade, Rohzeilen oder Lease-/Mux-Betriebsdaten. Leadwerte stammen nur aus Variablen. Detail liefert Variablen und die jüngsten 50 Events. Landing-Metadaten werden per erlaubter Feldliste und ohne URL-Query/Fragment ausgegeben; die öffentliche Landing bleibt unverändert.
- Statistik über bestehende `events JOIN videos`, inklusive UTC-Kalendertage, Standard letzte 30, maximal 366; Nulltage, Ereignisanzahl und Videos mit mindestens einem Ereignis getrennt. Videozähler sind der aktuelle Gesamtbestand, Videozeilenstatistiken gelten über die ganze Lebenszeit. VIEWED, STARTED und FINISHED werden künftig je Video/Trigger/Session 30 Minuten dedupliziert.
- Eigenes erforderliches `PREVIEW_SECRET` im Server, HMAC-Ticket exakt an die Video-ID gebunden und zehn Minuten gültig. Landing zeigt „Vorschau · Tracking deaktiviert“, ohne Beacon oder neues Cookie, auch bei vorhandenen Session-/Betriebscookies. Ungültige, fremde und abgelaufene Tickets liefern 403 ohne Tracking-Fallback. Globaler Betriebsvorschau-Token bleibt getrennt. Alle lokalen Serveraufrufer übergeben das neue Secret; `.env.example` ausschließlich um einen Platzhalter ergänzt.
- Retry erhält die Video-ID und vorhandenen Worker-/Mux-Resume-Schutz. Nur fehlgeschlagene oder noch nie eingereihte `created`-Videos werden neu eingereiht und Attempts zurückgesetzt. Aktive Leases und andere Status werden abgewiesen; Wiederholung bei `queued` bleibt idempotent.
- Import nutzt denselben v2-Validierungs-/Dedupepfad, maximal 2000 Zeilen. Dry-Run schreibt auch vorübergehend keine Videos, Imports, Events oder Outbox; gleiche Ergebnisstruktur, bestehende Import-ID liefert das gespeicherte Ergebnis. Dedupe berücksichtigt Datenbestand und vorherige akzeptierte Requestzeilen.
- Webhooks zeigen ausschließlich Origin+Pfad und `?***`, Kampagnenname sowie Zustellzähler. Letzter Fehler wird sicher als `delivery_failed` mit Zeitpunkt gespeichert. Additive transaktionale Schemaergänzung mit Übernahme bestehender Fehler aus dem Retryzeitplan; Alt-/Neuschema, Wiederöffnung und Foreign Keys getestet. Löschen erfolgt über `DELETE /api/platform/v1/webhooks?id=…`, Erfolg 204.
- A1: gerenderte öffentliche Listenzeilen enthalten wieder alle sechs Medienfelder plus vier PNG-Varianten. `.png` leitet mit festen Parametern auf ein echtes PNG-Ziel; beliebige Queryparameter werden nicht weitergereicht. Nicht gerenderte Zeilen und bestehende Event-Dokumente behalten ihren Feldvertrag.
- README/DEPLOYMENT dokumentieren Env, sämtliche Endpunkte, Rückgabeformen, Fehler-/Zeitsemantik, Service-Trust-Grenze und spätere Betriebsprüfung. Keine neue Abhängigkeit und keine bewusste Implementierungsabkürzung eingeführt.

## Ausgeführte Prüfungen

Alle Pflichtprüfungen aus Teil A wurden auf dem endgültigen Code mit Node v22.23.2 und npm 10.9.8 ausgeführt:

| Prüfung | Ergebnis | Nachweis |
|---|---|---|
| `npm test` | **78/78 grün**, 0 übersprungen, 0 fehlgeschlagen; ca. 59 s | `../data/phase3/npm-test.log` |
| `npm run compat` | **PASS**, Exit 0 | `../data/phase3/npm-compat.log`, `../data/phase3/compat/report.json` |
| `npm run check` | **PASS**, Exit 0 (`tsc --noEmit`) | `../data/phase3/npm-check.log` |
| Diffprüfung | **PASS**, kein Whitespacefehler; Secret-/Env-Inhalte aus Diffprüfung ausgeschlossen | `git diff --check -- . ':(exclude).env*'` |

21 neue Tests ergänzen die bisherigen 57: 9 HTTP-Vertragstests, 8 Storetests, 3 Previewtests, 1 A1-Medientest. Abgedeckt sind sämtliche Endpunkte einschließlich Auth/Query-Key-Abweisung, sichere Formen, Unicode-Suche, Grenzen/Pagination, Kampagnenzugehörigkeit, UTC-Mitternacht und 366 Tage, letzte 50 Events, Preview gültig/abgelaufen/fremd/manipuliert/cookiefrei, Retry-Status/Lease/Idempotenz, Dry-Run ohne `total_changes()`, Import-Replay, URL-Maskierung, Zustellfehler und Migration.

Der Compat-Harness verwendet eine tatsächliche synthetische HTTP-Antwort von `GET /api/public/v1/campaigns/:id/videos`. Die originale Agency-Exportlogik (`rendered_values`, Feldextraktion, E-Mail-Zuordnung, Ready/Pending-Schleifen) läuft AST-isoliert auf gezielt kopierten Quelldateien: **1 gerendertes Video ready, 1 ausstehendes Video pending**, Landing-/Thumbnail-HTML unverändert nutzbar. Zusätzlich bleiben vier servergenerierte Trigger, vier native Captures und das beobachtete A2-Sample durch Agency-, Cockpit- und n8n-Parser grün. Empfänger laufen mit leerer Umgebung, Python ohne Settingsimporte und macOS-Netzwerkverbot. Es werden nur fünf erforderliche Agency-/Cockpit-Parserquellen kopiert; keine vollständigen Checkouts oder Env-/Secretdateien.

Die vollständige Suite enthält weiterhin lokales echtes Rendering mit Fake-Mux, lokale Browser-/Playbackprüfungen, Worker-/Upload-Recovery, Lease- und Retentiontests. Alle generierten Daten, Screenshots, Renderausgaben, Logs, temporären Dateien und der npm-Cache liegen unter `../data/phase3/` (`DATA_ROOT_DIR`, `DATA_DIR`, `TMPDIR` und Cache entsprechend gesetzt). Pflichtläufe nutzten eine bereinigte Prozessumgebung und getrennte leere npm-Konfigurationen. Keine Secrets gelesen und keine produktiven Dienste aufgerufen.

## Grenzen und verbleibende Risiken

- Teil-B-Plattformoberfläche/-Client, echte gemeinsame Ende-zu-Ende-Integration, Core-Kundenscope und deren UI-Screenshots gehören zum parallel bearbeiteten anderen Auftrag und wurden hier weder geändert noch ausgeführt. Alle Teil-A-Vertragsantworten sind lokal geprüft; kein Live-/Deploynachweis.
- Produktive DB/Last, Docker-/Traefik-/DNS/TLS-Betrieb, echte Mux-/CDN-Wiedergabe und echte Hookempfänger wurden bewusst nicht geprüft. Vor späterem Deploy eigenes `PREVIEW_SECRET` setzen, Onlinebackup und die dokumentierten Player-/Vertragssmokes durchführen.
- Historische FINISHED-Zeilen bleiben unverändert; frühere wiederholte Abschlüsse derselben Session können historische Zahlen erhöhen. Die neue Deduplizierung gilt für neu akzeptierte Events. `uniqueVideos` zählt Videos, keine eindeutigen Personen.
- Zustellzähler beziehen sich auf aufbewahrte Outbox-Zeilen; nach 90 Tagen fallen abgeschlossene Zustellungen heraus. Letzter bekannter Fehler bleibt am Hook bestehen. Bereits persistierte Zustellungen werden durch Hooklöschung wie bisher nicht entfernt.
- Große Projektionen liefern 413; Videolisten können dann mit kleinerem `limit` abgefragt werden. Die Plattform muss den eigenen vertraglichen 2-MiB-/Timeout-/Redirectschutz weiterhin umsetzen. Der globale Servicekey ersetzt keine Nutzer-/Kundenautorisierung.
- Bekannte native Cockpit-/Agency-Viewer-Feldlücken und nicht verfügbare Oktober-/W5-/private Clay-/Zapier-Empfängerverträge bleiben im Compat-Bericht ausgewiesen; A1-Ready/Pending-Export und bestehende Render-/DFY-Extraktion sind synthetisch nachgewiesen.
